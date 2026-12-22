"""Plain foreground conversation; terminal input never mutates execution state."""
import asyncio
import json
import queue
import sys
import threading
import time

from nova.attachments import submit_task
from nova.core.approval import format_approval
from nova.runtime import make_controller, make_model
from nova.execution import ExecutionHost
from nova.core.types import BudgetExceeded
from nova.material_status import material_status


HELP = '''Plain text: new task when idle, non-interrupting message when running.
/task TEXT  queue a separate task (also: +task TEXT)
/steer TEXT correct the active task
/subanswer DELEGATION_ID ENVELOPE_ID TEXT  answer one child question
/answer QUESTION_ID TEXT  answer exactly that pending question
/choose QUESTION_ID OPTION_ID  select one displayed option
/approve CALL_ID  approve only the displayed call once
/deny CALL_ID     deny the displayed call without dispatch
/stop       stop and pause; does not undo effects
/continue   start a new run for the latest unfinished task; keep old queue paused
/status     show execution time, turn, pending question and queued task IDs
/details    expand the current or latest run messages and tool progress
/context    preview context size and source plan; no model request or publication
/request [latest|STEP_ID]  inspect current logical preview or saved request snapshot
/partial       read the saved context-interruption receipt and full last note
/compact [retry]  compact while idle; explicitly retry a failed attempt
/memory [health|tidy|history|undo OP_ID]  inspect health, tidy, view history, or undo a memory op
/pin [on|off]  pin/unpin current session against auto-skeletonization
/trash         show deleted sessions count and recycle bin summary
/help       show commands; //TEXT sends literal /TEXT
/exit       stop and exit; queued tasks remain saved
Ctrl+C and EOF exit; no background execution.'''


class Terminal:
    """Present chat events without changing their durable or diagnostic form."""
    def __init__(self, stream):
        self.stream = stream
        self.prompt_open = False
        self.tools = {}
        self.activity_open = False
        self.last_activity = None
        self.progress_details = []

    def write(self, text):
        if self.activity_open:
            print('\r' + ' ' * 100 + '\r', end='', file=self.stream, flush=True)
            self.activity_open = False
        if self.prompt_open:
            print(file=self.stream, flush=True)
            self.prompt_open = False
        print(text, file=self.stream, flush=True)

    def prompt(self):
        if self.stream.isatty() and not self.prompt_open:
            print('\nYou > ', end='', file=self.stream, flush=True)
            self.prompt_open = True

    def submitted(self):
        # The terminal has already echoed the input and its newline.
        self.prompt_open = False

    def welcome(self, info):
        self.write(f"\nNOVA  |  {info['model']}\n"
                   f"Workspace: {info['workspace']}\n"
                   f"Session: {info['session']}\n"
                   f"Context:   {info['context_window']:,} tokens  |  "
                   f"Approval: {info['approval_mode']}\n\n"
                   'Type a message to start. /help for all commands.\n'
                   '/status  status   /stop  stop   /exit  exit\n')

    def progress(self, event):
        # Ephemeral tool output is folded, bounded, and escaped when expanded.
        self.progress_details.append((event.run_id, event.tool_name, event.text))
        self.progress_details = self.progress_details[-200:]

    def expand_progress(self, run):
        for run_id, tool, text in self.progress_details:
            if run_id == run:
                self.write(f'  {tool} > ' + json.dumps(text, ensure_ascii=False))

    def execution(self, info):
        elapsed = int(info['elapsed_seconds'])
        minutes, seconds = divmod(elapsed, 60)
        text = f"[execution] {info['phase']} | Turn {info['turn']} | {minutes:02d}:{seconds:02d} elapsed"
        if info['phase'] == 'compacting':
            text += f" | note revision {info.get('context_revision', 0)}/{info.get('context_revision_limit', 2)}"
        key = (info['run_id'], info['phase'], info['turn'], info.get('context_revision'))
        if self.stream.isatty() and not self.prompt_open:
            print('\r' + text.ljust(100), end='', file=self.stream, flush=True)
            self.activity_open = True
        elif key != self.last_activity:
            self.write(text)
        self.last_activity = key

    def __call__(self, text):
        if text.startswith('[execution] '):
            self.execution(json.loads(text[len('[execution] '):]))
        elif text.startswith('[summary] '):
            self.write(text[len('[summary] '):])
        elif text.startswith('Assistant: '):
            self.write('\n' + text + '\n')
        elif text.startswith('[tool planned] '):
            name, _, call = text[len('[tool planned] '):].rpartition(' (')
            self.tools[call.removesuffix(')')] = name
            self.write(f'  Tool: {name}')
        elif text.startswith('[tool '):
            state, _, detail = text[len('[tool '):].partition('] ')
            call, _, effect = detail.partition(' effect=')
            name = self.tools.pop(call, call)
            suffix = f' (effect: {effect})' if effect != 'none' else ''
            self.write(f'  Tool: {name} - {state}{suffix}')
        elif text.startswith('[running] '):
            self.write('[running] Working...')
        elif text.startswith(('[completed] ', '[cancelled] ', '[failed] ')):
            label, _, detail = text.partition(' ')
            _, sep, reason = detail.partition(' — ')
            self.write(label + (f' {reason}' if sep else '') + '\n')
        elif text.startswith('[accepted '):
            label, _, _ = text.partition(']')
            self.write(label + ']')
        elif text.startswith('[session] '):
            info = json.loads(text[len('[session] '):])
            self.write(f"  Session: {info['id']}\n"
                       f"  Last run: {info['last_run_status'] or 'none'}\n"
                       f"  Queued tasks: {info['queued_count']}")
        elif text.startswith('[status] '):
            fields = dict(item.split('=', 1) for item in text[len('[status] '):].split())
            state = ('halted' if fields['halted'] == 'True' else
                     'paused' if fields['paused'] == 'True' else
                     'running' if fields['active'] != '-' else 'idle')
            self.write(f"\n[status] {state}\n  Run: {fields['active']}\n"
                       f"  Question: {fields['question']}\n  Queue: {fields['queued']}")
        elif text.startswith('[context] '):
            info = json.loads(text[len('[context] '):])
            self.write(f"  Context: {info['job_state']} | limit {info['limit']:,} tokens"
                       + (f"\n  Context error: {info['error']}" if info.get('error') else ''))
        else:
            self.write(text)


class LineInput:
    """One stdin reader for the CLI lifetime. No worker touches Controller/Store."""
    def __init__(self, stream):
        self.question_id = None
        self.lines = queue.Queue()
        self.stream = stream
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read_keys(self, get_key, write):
        """Bind on first character, not when blocking for the next line starts."""
        chars, question_id = [], None
        while not self.closed.is_set():
            char = get_key()
            if char in ('\x00', '\xe0'):
                get_key()  # Windows extended key (arrows/function keys).
                continue
            if char in ('\x03', '\x04', '\x1a'):
                self.lines.put(None)
                return
            if char in ('\r', '\n'):
                write('\n')
                self.lines.put((''.join(chars), question_id))
                chars, question_id = [], None
            elif char in ('\b', '\x7f'):
                if chars:
                    chars.pop()
                    write('\b \b')
                if not chars:
                    question_id = None
            elif char.isprintable() or char == '\t':
                if not chars:
                    question_id = self.question_id
                chars.append(char)
                write(char)

    def _read(self):
        try:
            if sys.platform == 'win32' and self.stream is sys.stdin and self.stream.isatty():
                import msvcrt
                def write(text):
                    sys.stdout.write(text)
                    sys.stdout.flush()
                self._read_keys(msvcrt.getwch, write)
                return
            while not self.closed.is_set():
                line = self.stream.readline()
                self.lines.put(None if line == '' else line.rstrip('\r\n'))
                if line == '':
                    return
        except Exception as exc:
            self.lines.put(exc)

    def close(self):
        # A terminal readline cannot portably be interrupted from another thread.
        # Daemon reader owns no state/client and ends with this foreground process.
        self.closed.set()


class Display:
    """Read committed events incrementally; never display partial model output."""
    def __init__(self, store, session, emit):
        self.store, self.session, self.emit = store, session, emit
        self.seq = store.latest_event_seq(session)

    def details(self, run):
        """Expand durable messages, including tool results and reasoning metadata."""
        for row in self.store.run_message_records(run):
            self.emit('[detail] ' + row['role'] + ': ' + row['content_json'])

    def interruption(self, payload, *, full=False):
        if payload.get('remaining'):
            self.emit('[unfinished] ' + payload['remaining'])
            self.emit('[next] ' + payload['next_step'])
        self.emit('[partial] 上下文整理未能完成，任务尚未完成；已保存 '
                  f"{payload['message_count']} 条消息、{payload['call_count']} 次工具记录。")
        if payload.get('diagnostic'):
            diagnostic = payload['diagnostic']
            fields = ('input_estimate', 'fixed_estimate', 'limit', 'target',
                      'after_estimate', 'target_overshoot', 'meter', 'meter_exact')
            summary = ', '.join(f'{key}={diagnostic[key]}' for key in fields if key in diagnostic)
            if summary:
                self.emit('[context budget] ' + summary)
        note = payload['note']
        if note:
            self.emit('[partial] 以下为上次成功整理的阶段笔记，可能过时，未经最终核验：\n'
                      + (note if full else note[:1600]))
            if not full and len(note) > 1600:
                self.emit('[partial] 笔记仅展示节选；/partial 可回读完整笔记。')
        else:
            self.emit('[partial] 尚无成功整理的笔记；原始过程可用 /details 查看。')
        self.emit('[partial] /details 查看已存过程；/compact retry 重试整理，'
                  '成功后 /continue 续接。不会自动重做工具操作。')

    def flush(self):
        from nova.presentation import split_summary
        for event in self.store.session_events(self.session, self.seq):
            self.seq = event['seq']
            payload = json.loads(event['payload_json'])
            if event['kind'] == 'message' and payload['role'] in ('assistant', 'tool'):
                row = self.store.message_at(self.session, event['seq'])
                content = json.loads(row['content_json'])
                if payload['role'] == 'assistant':
                    summaries, _ = split_summary(content['text'])
                    for summary in summaries:
                        self.emit('[summary] ' + summary)
                elif content['state'] != 'succeeded':
                    # Failures must remain visible even when successful activity is folded.
                    self.emit(f"[tool {content['state']}] {content['call_id']} effect={content['effect']}")
            elif event['kind'] == 'run_started':
                self.emit(f"[running] {event['run_id']}")
            elif event['kind'] == 'context_interrupted':
                self.interruption(payload)
            elif event['kind'] == 'run_ended':
                outcome = payload.get('outcome', {})
                if outcome.get('source') == 'model_declaration':
                    self.emit('[outcome declared] ' + json.dumps(outcome, ensure_ascii=False))
                if payload['status'] == 'completed':
                    row = self.store.last_assistant_message(event['run_id'])
                    if row:
                        _, body = split_summary(json.loads(row['content_json'])['text'])
                        if body:
                            self.emit('Assistant: ' + body)
                self.emit(f"[{payload['status']}] {event['run_id']}" +
                          (f" — {payload['reason']}" if payload.get('reason') else ''))
            elif event['kind'] == 'approval_requested':
                self.emit(format_approval(payload))
            elif event['kind'] == 'approval_closed':
                self.emit(f"[approval closed] {payload['id']}: {payload['reason']}")
            elif event['kind'] == 'question_opened':
                from nova.core.questions import format_question
                self.emit(format_question(payload))


class Conversation:
    """CLI intent routing, not a second scheduler. All calls run on the owner loop."""
    def __init__(self, store, controller, emit, *, images=(), files=()):
        self.store, self.controller, self.emit = store, controller, emit
        self.host = ExecutionHost()
        self.host.register(controller)
        self.task = None
        self.compaction = None
        self.pending_images = list(images)
        self.pending_files = list(files)
        self._next_status = 0.0
        self._status_key = None
        self.display = Display(store, controller.session, emit)

    def _send(self, text, **options):
        if self.pending_images or self.pending_files:
            receipt = submit_task(self.controller, text, self.pending_images,
                                  files=self.pending_files, **options)
            self.pending_images.clear()  # Clear only after durable input acceptance.
            self.pending_files.clear()
            return receipt
        return self.controller.send(text, **options)

    def status(self):
        c = self.controller
        queued = [i['id'] for i in self.store.inputs(c.session)
                  if i['kind'] == 'task' and i['state'] == 'queued']
        self.emit(f"[status] active={c.active or '-'} paused={c.paused} halted={c.halted} "
                  f"question={c.question['id'] if c.question else '-'} queued={','.join(queued) or '-'}")
        snapshot = c.execution_status()
        if snapshot:
            self.emit('[execution] ' + json.dumps(snapshot, ensure_ascii=False))
        summary = self.store.session_summaries(session=c.session, limit=1)[0]
        self.emit('[session] ' + json.dumps(summary, ensure_ascii=False))
        self.emit('[materials] ' + json.dumps(material_status(self.store, c.session), ensure_ascii=False))
        if c.context_manager:
            self.emit('[context] ' + json.dumps(c.context_manager.status(), ensure_ascii=False))

    def _context_run(self):
        c = self.controller
        if c.active or c.last_run:
            return c.active or c.last_run
        runs = self.store.runs(c.session)
        return runs[-1]['id'] if runs else None

    async def _compact(self, run, retry):
        manager = self.controller.context_manager
        try:
            frame = self.controller.request_frame()
            result = await manager.compact(run, frame.tools, retry=retry, prefix=frame.prefix)
        except asyncio.CancelledError:
            self.emit('[compact] cancelled; checkpoint unchanged.')
        except (BudgetExceeded, ValueError):
            self.emit('[compact] failed; inspect /status, then /compact retry.')
        else:
            self.emit('[compact] ' + json.dumps(result, ensure_ascii=False))

    async def poll(self):
        if self.compaction is not None and self.compaction.done():
            task, self.compaction = self.compaction, None
            if not task.cancelled():
                await task  # Unexpected errors, including storage errors, must surface.
        if self.task is not None and self.task.done():
            task, self.task = self.task, None
            await task  # Surface unexpected storage/programming errors; do not silently retry.
            claim = self.controller.last_claim
            if claim and claim.status in ('blocked', 'busy'):
                self.emit(f"[{claim.status}] queued tasks not executed; inspect/review before continuing.")
            if self.controller.paused or self.controller.halted:
                self.emit('[paused] queued tasks remain saved; send a new request or /continue the unfinished task.')
        bridge = self.controller.plugins.get('subagents')
        pending = {}
        if bridge and bridge.host:
            for ident in bridge.host.controllers:
                for question in bridge.host.questions(ident):
                    key = question['envelope_id']
                    pending[key] = True
                    if key not in getattr(self, '_child_questions', {}):
                        self.emit('[subagent question] ' + json.dumps(
                            {'delegation_id': ident, **question}, ensure_ascii=False))
                        self.emit(f"/subanswer {ident} {key} <answer>")
        self._child_questions = pending
        approvals = {}
        from nova.approvals import ApprovalFacade
        for item in ApprovalFacade(self.controller).pending():
            if not item['worker']:
                continue
            call_id = item['approval']['id']
            approvals[call_id] = True
            if call_id not in getattr(self, '_child_approvals', {}):
                from nova.core.approval import format_approval
                self.emit('[subagent ' + item['session'] + '] ' + format_approval(item['approval']))
        self._child_approvals = approvals
        self.display.flush()
        snapshot = self.controller.execution_status()
        if snapshot:
            key = (snapshot['run_id'], snapshot['status'], snapshot['phase'], snapshot['turn'])
            if key != self._status_key or (self.controller.active and time.monotonic() >= self._next_status):
                self.emit('[execution] ' + json.dumps(snapshot, ensure_ascii=False))
                self._next_status = time.monotonic() + 1
                self._status_key = key

    def _start(self):
        if self.task is None and not self.controller.paused and not self.controller.halted:
            self.task = self.host.start(self.controller.session)

    def _memory_store(self):
        c = self.controller
        manager = getattr(c, 'context_manager', None)
        contributions = getattr(manager, 'contributions', None)
        for contributor in getattr(contributions, 'contributors', ()):
            mem = getattr(contributor, 'memory', None)
            if mem is not None and hasattr(mem, 'health'):
                return mem
        from types import SimpleNamespace
        from nova.memory import Memory
        return Memory.for_runtime(SimpleNamespace(home=self.store.path.parent), self.store, initialize=False)

    def submit(self, line, *, question_id=None):
        """Return False only for explicit exit. Unknown commands never go to model."""
        c = self.controller
        line = line.strip()
        if not line:
            return True
        literal = line.startswith('//')
        command, _, text = line.partition(' ')
        if literal:
            line = line[1:]
            command = ''
        if command == '/subanswer':
            parts = text.split(' ', 2)
            bridge = c.plugins.get('subagents')
            if len(parts) != 3 or bridge is None or bridge.host is None:
                raise ValueError('Usage: /subanswer <delegation-id> <question-envelope-id> <answer>')
            from nova.store.sqlite import uid
            receipt = bridge.host.answer(parts[0], parts[1], parts[2], uid())
            self.emit('[subagent answer accepted] ' + json.dumps(receipt, ensure_ascii=False))
            return True
        if command == '/exit':
            if text.strip():
                raise ValueError('/exit takes no arguments')
            return False
        if self.compaction is not None and command not in ('/help', '/status', '/context', '/stop'):
            raise ValueError('Compaction in progress; use /status or /stop')
        if command == '/compact':
            if text.strip() not in ('', 'retry'):
                raise ValueError('Usage: /compact [retry]')
            if self.task is not None or c.active or c.halted:
                raise ValueError('Compaction requires an idle, healthy controller')
            manager = c.context_manager
            if manager is None or manager.builder is None:
                raise ValueError('Context note builder is disabled')
            if manager.error and text.strip() != 'retry':
                raise ValueError('Previous compaction failed; use /compact retry')
            run = self._context_run()
            if run is None:
                self.emit('[compact] no history to compact.')
            else:
                self.compaction = asyncio.create_task(self._compact(run, text.strip() == 'retry'))
                self.emit('[compact] started; /status to inspect, /stop to cancel.')
            return True
        if command == '/memory':
            parts = text.strip().split()
            sub = parts[0] if parts else ''
            if sub not in ('', 'health', 'tidy', 'history', 'undo'):
                raise ValueError('Usage: /memory [health|tidy|history|undo OP_ID]')
            mem = self._memory_store()
            workspace = self.store.workspace(c.session)
            if sub == 'history':
                if len(parts) > 2:
                    raise ValueError('Usage: /memory history [limit]')
                limit = int(parts[1]) if len(parts) == 2 else 20
                items = mem.history(limit=max(1, min(limit, 100)), workspace=workspace)
                self.emit('[memory history] ' + json.dumps(items, ensure_ascii=False))
                return True
            if sub == 'undo':
                if len(parts) != 2:
                    raise ValueError('Usage: /memory undo OP_ID')
                undone = mem.undo_operation(parts[1], workspace=workspace, actor='user')
                self.emit('[memory undo] ' + json.dumps(undone, ensure_ascii=False))
                return True
            if len(parts) > 1:
                raise ValueError('Usage: /memory [health|tidy|history|undo OP_ID]')
            health = mem.health(workspace=workspace)
            if sub in ('', 'health'):
                self.emit('[memory health] ' + json.dumps(health, ensure_ascii=False))
                return True
            if self.task is not None or c.active or c.halted:
                raise ValueError('/memory tidy requires an idle, healthy controller')
            prompt = (
                '请执行一次交互式长期记忆整理（/memory tidy）：\n'
                '1. 先用 memory_search 浏览现有记忆，并对需要核对的条目用 memory_get 读取完整正文；\n'
                '2. 重点检查重复/近重复条目、超出软目标或接近上限的冗长条目、混入通用常识/可自愈小坑/过程流水账的低信噪比内容、已过期（expired）或长期未命中（stale_unused）条目、以及置顶（pinned）条目是否足够精简；\n'
                '3. 仅对确有必要合并、精简、更新或归档的条目调用 memory_write（归档被替代条目时附 superseded_by；沿用正常审批与归档人工确认流程，不凭空编造事实，不静默批量删除）；\n'
                '4. 整理完成后简明汇报保留、更新与归档情况。\n'
                f'当前零模型健康体检快照：{json.dumps(health, ensure_ascii=False)}'
            )
            receipt = self._send(prompt)
            self.emit(f'[accepted {receipt.kind}] {receipt.input_id}')
            self._start()
            return True
        if command == '/partial':
            if text.strip():
                raise ValueError('/partial takes no arguments')
            run = self._context_run()
            payload = self.store.context_interruption(run) if run else None
            if payload:
                self.display.interruption(payload, full=True)
            else:
                self.emit('[partial] 当前任务没有上下文中断回执。')
            return True
        if command == '/details':
            if text.strip():
                raise ValueError('/details takes no arguments')
            run = self._context_run()
            if run:
                self.display.details(run)
                expand = getattr(self.emit, 'expand_progress', None)
                if expand:
                    expand(run)
            else:
                self.emit('[detail] no run yet.')
            return True
        if command == '/request':
            from nova.request_inspection import preview, recorded
            args = text.split()
            if len(args) > 1:
                raise ValueError('Usage: /request [latest|STEP_ID]')
            result = (recorded(self.store, c.session, args[0]) if args else preview(c))
            self.emit(json.dumps(result, ensure_ascii=False, indent=2))
            return True
        if command == '/pin':
            arg = text.strip().lower()
            if arg not in ('', 'on', 'off'):
                raise ValueError('Usage: /pin [on|off]')
            if arg == '':
                cur = self.store.session_info(c.session).get('pinned_at')
                pinned = cur is None
            else:
                pinned = (arg == 'on')
            self.store.pin_session(c.session, pinned=pinned)
            self.emit(f"[pin] session {'pinned (protected from auto-cleanup)' if pinned else 'unpinned'}.")
            return True
        if command == '/trash':
            if text.strip():
                raise ValueError('/trash takes no arguments')
            deleted = self.store.deleted_sessions(limit=20)
            if not deleted:
                self.emit('[trash] recycle bin is empty.')
            else:
                self.emit(f'[trash] {len(deleted)} deleted session(s) in recycle bin. Use `nova session restore <ID>` or `nova session purge --all-deleted --apply`.')
                for item in deleted[:10]:
                    mb = item.get('estimated_bytes', 0) / (1024 * 1024)
                    self.emit(f"  - {item['id'][:8]}  {item.get('title') or item['workspace']}  ({mb:.2f} MB, deleted {item['deleted_at'][:10]})")
            return True
        if command in ('/help', '/status', '/context', '/stop', '/continue'):
            if text.strip():
                raise ValueError(f'{command} takes no arguments')
            if command == '/help':
                self.emit(HELP)
            elif command == '/status':
                self.status()
            elif command == '/context':
                run = self._context_run()
                frame = c.request_frame()
                scope = 'active snapshot' if c.active else 'next-run preview'
                spec = getattr(c.model, 'spec', None)
                result = {'scope': scope, 'project_rules': frame.prefix.project_rules_info(),
                          'persona': frame.prefix.persona_info(),
                          'main_model': {'profile_id': spec.profile_id, 'model_id': spec.model_id,
                                         'source': getattr(c.model, 'binding_source', None)} if spec else None,
                          'context': 'disabled' if not c.context_manager else 'no run'}
                if c.context_manager and run is not None:
                    result['context'] = c.context_manager.preview(
                        run, frame.tools, prefix=c.request_prefix(run, frame))
                self.emit('[context preview] ' + json.dumps(result, ensure_ascii=False))
            elif command == '/stop':
                if self.compaction is not None and not self.compaction.cancelling():
                    self.compaction.cancel()
                c.stop()
                self.emit('[stopping] effects are not undone; queue paused.')
            else:
                receipt = c.continue_queue()
                self.emit(f'[accepted continuation] {receipt.input_id}')
                self._start()
            return True
        if command in ('/task', '+task'):
            receipt = self._send(text, queue=True)
        elif command == '/steer':
            receipt = self._send(text, steer=True)
        elif command in ('/approve', '/deny'):
            if len(text.split()) != 1:
                raise ValueError('Use /approve CALL_ID or /deny CALL_ID')
            from nova.approvals import ApprovalFacade
            ApprovalFacade(c).decide(text.strip(), command == '/approve')
            self.emit('[approval decision recorded] ' + text.strip())
            return True
        elif command == '/choose':
            args = text.split()
            if len(args) != 2:
                raise ValueError('Usage: /choose QUESTION_ID OPTION_ID')
            receipt = c.answer(args[0], option_id=args[1])
        elif command == '/answer':
            question_id, _, answer = text.strip().partition(' ')
            receipt = c.answer(question_id, answer)
        elif not literal and command.startswith('/'):
            raise ValueError('Unknown command; use /help or // to send a literal slash')
        elif c.question is not None and not c._stop.is_set():
            if question_id != c.question['id']:
                raise ValueError('Question pending; use /answer QUESTION_ID TEXT, /steer, or /task')
            option = next((o for o in c.question.get('options', []) if o['id'] == line), None)
            receipt = c.answer(question_id, option_id=option['id']) if option else c.answer(question_id, line)
        else:
            receipt = self._send(line)
        self.emit(f'[accepted {receipt.kind}] {receipt.input_id}')
        self._start()
        return True

    async def close(self):
        try:
            if self.compaction is not None:
                if not self.compaction.done() and not self.compaction.cancelling():
                    self.compaction.cancel()
                try:
                    await self.compaction
                except asyncio.CancelledError:
                    pass
                finally:
                    self.compaction = None
        finally:
            try:
                await self.host.aclose()
            finally:
                self.display.flush()
        self.emit('[closed] queued tasks remain saved; no background execution.')


async def chat(store, args):
    from nova.workspaces import open_session
    session = open_session(store, args)
    store.workspace(session)  # Validate explicit session before starting a reader/client.
    model = make_model(args, store=store, session=session)
    reader = None
    conversation = None
    emit = Terminal(sys.stdout)
    from nova.project.codegraph import ProjectCodeGraph
    codegraph = ProjectCodeGraph(store, args)
    try:
        controller = make_controller(store, session, model, args, on_progress=emit.progress, codegraph=codegraph)
        conversation = Conversation(store, controller, emit,
                                    images=getattr(args, 'image', ()),
                                    files=getattr(args, 'attach', ()))
        from nova.config import startup
        info = startup(store, session, args, model_spec=getattr(model, 'spec', None),
                       context_manager=controller.context_manager)
        emit.welcome(info)
        # Opening a session never auto-executes old queued work. Make saved work visible.
        summary = store.session_summaries(session=session, limit=1)[0]
        if summary['queued_count'] or summary['last_run_status'] not in (None, 'completed'):
            conversation.status()
        reader = LineInput(sys.stdin)
        while True:
            codegraph.enter(session)
            await conversation.poll()
            reader.question_id = (controller.question['id'] if controller.question
                                  and not controller.question.get('answered') else None)
            from nova.approvals import ApprovalFacade
            has_pending_approval = bool(controller.approval or ApprovalFacade(controller).pending())
            if conversation.task is None or controller.question or has_pending_approval:
                emit.prompt()
            try:
                line = reader.lines.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.02)
                continue
            emit.submitted()
            if line is None:
                break
            if isinstance(line, Exception):
                raise OSError('Terminal input failed') from line
            try:
                text, question_id = line if isinstance(line, tuple) else (line, None)
                if not conversation.submit(text, question_id=question_id):
                    break
            except (ValueError, RuntimeError) as exc:
                # Invalid user commands are recoverable; storage errors propagate.
                if controller.halted:
                    raise
                emit(f'[input error] {exc}')
            await asyncio.sleep(0)  # Allow dispatch before consuming another pasted line.
        return 0
    finally:
        await codegraph.close()
        if getattr(args, 'enable_web', False):
            from nova.tools.web import close_browser_bridge
            close_browser_bridge()
        if reader is not None:
            reader.close()
        if conversation is not None:
            await conversation.close()
        else:
            await model.aclose()
