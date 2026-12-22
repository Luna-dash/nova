"""Offline GA incremental-log replay. No network or historical tool execution.
Store._message imports observed messages into a fresh fixture DB only; the DB
is not an execution audit or runtime migration. Fixed prefix/schema are absent.
"""
import argparse
import ast
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from nova.context.contracts import ContextBudget, complete_boundaries
from nova.context.manager import ContextManager
from nova.store.sqlite import Store

HEADER = re.compile(r'^=== (Prompt|Response) === ([^\n]+)\n', re.M)
MEMORY_TOOLS = {'update_working_checkpoint', 'start_long_term_update'}


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def extract(source, start, stop):
    raw = source.read_bytes()
    text = raw.decode('utf-8').replace('\r\n', '\n')
    heads = list(HEADER.finditer(text))
    if not 0 <= start < stop < len(heads):
        raise ValueError('Select closed zero-based [start, stop) bounds before final block')
    events, excluded, pending, seen = [], [], {}, set()
    counts = Counter()
    for index in range(start, stop):
        head = heads[index]
        body = text[head.end():heads[index + 1].start()].strip()
        obj = json.loads(body) if head[1] == 'Prompt' else ast.literal_eval(body)
        blocks = obj['content'] if isinstance(obj, dict) else obj
        if not isinstance(blocks, list):
            raise ValueError(f'Unsupported content at {index}')
        texts, calls, results = [], [], []
        for block in blocks:
            kind = block['type']
            counts[kind] += 1
            if kind == 'text':
                value = block['text']
                if value.lstrip().startswith('### [WORKING MEMORY]'):
                    excluded.append({'block': index, 'reason': 'injected_working_memory'})
                elif value.strip():
                    texts.append(value)
            elif kind == 'tool_use':
                if head[1] != 'Response' or block['id'] in seen:
                    raise ValueError(f'Invalid/duplicate call at {index}')
                seen.add(block['id'])
                pending[block['id']] = block['name']
                if block['name'] in MEMORY_TOOLS:
                    excluded.append({'block': index, 'reason': 'memory_tool'})
                else:
                    calls.append({'id': block['id'], 'name': block['name'], 'args': block['input']})
            elif kind == 'tool_result':
                name = pending.pop(block['tool_use_id'], None)
                if name is None or head[1] != 'Prompt':
                    raise ValueError(f'Unpaired result at {index}')
                if name in MEMORY_TOOLS:
                    excluded.append({'block': index, 'reason': 'memory_tool_result'})
                else:
                    results.append({'call_id': block['tool_use_id'], 'historical_output': block['content']})
            else:
                raise ValueError(f'Unsupported type {kind} at {index}')
        base = {'block': index, 'timestamp': head[2]}
        if head[1] == 'Response':
            if texts or calls:
                events.append({**base, 'role': 'assistant', 'content': {'text': '\n'.join(texts), 'calls': calls}})
        else:
            events.extend({**base, 'role': 'tool', 'content': value} for value in results)
            if texts:
                if pending:
                    raise ValueError(f'User text inside incomplete batch at {index}')
                events.append({**base, 'role': 'user', 'content': '\n'.join(texts)})
    if pending or not events or events[0]['role'] != 'user':
        raise ValueError('Unclosed tools or missing initial user')
    boundaries = complete_boundaries([{'message': e} for e in events])
    if not boundaries or boundaries[-1] != len(events):
        raise ValueError('Incomplete normalized batch')
    segment = text[heads[start].start():heads[stop].start()].encode('utf-8')
    manifest = {'source': str(source.resolve()), 'source_snapshot_sha256': sha256(raw).hexdigest(),
                'segment_sha256': sha256(segment).hexdigest(), 'start': start, 'stop': stop,
                'blocks': stop - start, 'raw_types': dict(counts), 'events': len(events),
                'excluded': excluded, 'roles': dict(Counter(e['role'] for e in events)),
                'limitations': ['Incremental log; original fixed prefix and schemas absent.',
                                'Injected memory and memory-tool pairs removed; documents may retain summaries.',
                                'Mid-session interval; no claims about earlier history.',
                                'Private fixture; keep local.']}
    return events, manifest


class PlaceholderBuilder:
    def __init__(self, output):
        self.output, self.count = output, 0

    async def build(self, job):
        self.count += 1
        dump(self.output / f'job-{self.count:03d}.json', job)
        note = ('OFFLINE STRUCTURAL PLACEHOLDER; NO SEMANTIC CLAIM. ' * 36)[:1700]
        return {'job_id': job['id'], 'note': note, 'usage': {}}


async def replay(events, output):
    output.mkdir(parents=True, exist_ok=False)
    builder = PlaceholderBuilder(output)
    with Store(output / 'fixture.db') as store:
        session = store.create_session(str(output.resolve()))
        manager = ContextManager(store, session, builder, budget=ContextBudget())
        run, current_user = None, None
        trace, publications, failures, sources = [], [], [], []
        try:
            for event in events:
                role = event['role']
                if role == 'user':
                    if run:
                        store.finish(run, 'completed')
                    current_user = event['content']
                    store.enqueue(session, current_user)
                    run = store.claim_next(session).run_id
                elif role == 'assistant':
                    before = store.context_checkpoint(session)
                    try:
                        messages = await manager.prepare(run)
                    except Exception as exc:
                        failures.append({'block': event['block'], 'type': type(exc).__name__, 'message': str(exc)})
                        break
                    after = store.context_checkpoint(session)
                    estimate = manager.meter.count(messages)
                    assert estimate < manager.budget.limit
                    assert complete_boundaries([{'message': m} for m in messages])[-1] == len(messages)
                    assert any(m['role'] == 'user' and m['content'] == current_user for m in messages)
                    trace.append({'block': event['block'], 'estimate': estimate, 'version': after['version']})
                    if after['version'] != before['version']:
                        assert before['trimmed_seq'] <= after['trimmed_seq'] <= after['through_seq']
                        publications.append({'block': event['block'], **after})
                        dump(output / f'context-{len(publications):03d}.json', messages)
                    with store.transaction():
                        store._message(session, run, role, event['content'])
                else:
                    with store.transaction():
                        store._message(session, run, role, event['content'])
                latest = store.db.execute('SELECT id,seq FROM messages WHERE run_id=? ORDER BY seq DESC LIMIT 1', (run,)).fetchone()
                sources.append({'block': event['block'], 'id': latest['id'], 'seq': latest['seq']})
                await asyncio.sleep(0)  # immediate builder, NOT a latency simulation
            if run and not failures:
                store.finish(run, 'completed')
        finally:
            await manager.aclose()
        result = {'mode': 'offline-placeholder', 'budget': vars(manager.budget),
                  'fixed_prefix': 'absent', 'tools_schema': 'absent', 'network_calls': 0,
                  'historical_tools_executed': 0, 'requests': len(trace), 'jobs': builder.count,
                  'publications': publications, 'failures': failures,
                  'max_request_estimate': max((t['estimate'] for t in trace), default=0),
                  'semantic_quality': 'not tested', 'timing_and_cost': 'not tested',
                  'database_integrity': store.db.execute('PRAGMA integrity_check').fetchone()[0]}
        dump(output / 'trace.json', trace)
        dump(output / 'source-map.json', sources)
        dump(output / 'result.json', result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--start', type=int, required=True)
    parser.add_argument('--stop', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output must be a fresh directory')
    events, manifest = extract(args.source, args.start, args.stop)
    args.output.mkdir(parents=True)
    dump(args.output / 'events.json', events)
    dump(args.output / 'manifest.json', manifest)
    result = asyncio.run(replay(events, args.output / 'replay'))
    print(json.dumps({k: v for k, v in result.items() if k != 'publications'}, ensure_ascii=False))
    if result['failures']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
