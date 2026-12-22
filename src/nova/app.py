"""Foreground diagnostic CLI. Demo is scripted, not a real AI conversation."""
from nova.delegation.settlement import recover_application
from nova.directories import state_database
import argparse
import asyncio
import json
from pathlib import Path
import sys
import queue
import threading

from nova.attachments import submit_task  # noqa: F401  (public CLI helper, re-exported)
from nova.store.sqlite import Receipt
from nova.core.controller import Controller
from nova.core.limits import DEFAULT_LIMITS
from nova.execution import ExecutionHost
from nova.model.admin import (
    catalog_for, config_from_args, list_channels, list_models,
    list_tags, output_json, refresh_channel, show_model, validate_config,
)
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.lock import HomeLock
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from nova.workspaces import open_session


def task_result(store, controller, receipt, mode):
    """Report the submitted input, never an unrelated last run or a null run lookup."""
    item = next(i for i in store.inputs(controller.session) if i['id'] == receipt.input_id)
    run = item['run_id']
    result = {'mode': mode, 'session': controller.session, 'run': run,
              'accepted': True, 'input_id': receipt.input_id, 'input_state': item['state'],
              'workspace': store.workspace(controller.session),
              'workspace_kind': store.session_info(controller.session)['workspace_kind']}
    if run is None:
        claim = controller.last_claim
        status, reason, blocking = 'queued', 'not_dispatched', []
        # A successful claim belongs to its input, not every later submission.
        # Paused drains have not attempted to claim this queued input at all.
        if controller.paused or controller.halted:
            reason = 'controller_paused' if controller.paused else 'controller_halted'
            if claim and claim.run_id and claim.input_id != receipt.input_id:
                preceding = store.run(claim.run_id)
                result['preceding_run'] = {'id': preceding['id'],
                    'status': preceding['status'], 'reason': preceding['end_reason']}
        elif claim and claim.status in ('blocked', 'busy'):
            status = claim.status
            reason = 'unresolved_effects' if status == 'blocked' else 'active_run'
            blocking = list(claim.blocking_runs)
        result.update(status=status, reason=reason,
                      blocking_runs=blocking, messages=[], calls=[])
    else:
        record = store.run(run)
        partial = store.context_interruption(run)
        if partial:
            result['partial'] = partial
        result.update(status=record['status'], reason=record['end_reason'],
                      messages=store.messages(run), calls=store.calls(run))
    return result


async def demo(store, args):
    session = open_session(store, args)

    async def echo(arguments, context):
        return {'text': arguments['text']}

    model = FakeModel([
        ModelReply(calls=(ToolCall('demo-echo', 'echo', {'text': args.prompt}),)),
        ModelReply(text='Demo complete: ' + args.prompt),
    ])
    from nova.project.rules import load_effective_rules
    from nova.prompt import assemble
    import platform
    def prompt_factory(_schemas, _guidance):
        info = store.session_info(session)
        return assemble(info['workspace'], platform.system(), project_rules=load_effective_rules(
            info['workspace'],
            info['project_rules_path'],
            (Path(args.home).resolve(),),
            workspace_kind=info.get('workspace_kind'),
            auto_discover=bool(getattr(args, 'auto_project_rules', True)),
        ))
    controller = Controller(store, session, model, Registry([Tool('echo', echo)]),
                            prompt_environment=prompt_factory)
    receipt = controller.send(args.prompt)
    await controller.drain()
    return task_result(store, controller, receipt, 'scripted_demo_not_llm')


async def live(store, args):
    """One foreground run; no background daemon and no implicit tool permissions."""
    session = open_session(store, args)
    if getattr(args, 'continue_project', False):
        if not getattr(args, 'enable_projects', False):
            raise ValueError('projects_disabled: 项目账本默认关闭，请传 --enable-projects 启用')
        from nova.project.entry import continuation_prompt
        args.prompt = continuation_prompt(store, session)
    from nova.runtime import make_controller, make_model
    model = make_model(args, store=store, session=session)
    controller = None
    host = ExecutionHost()
    from nova.project.codegraph import ProjectCodeGraph
    codegraph = ProjectCodeGraph(store, args)
    try:
        codegraph.enter(session)
        from nova.tools.progress import format_progress
        controller = make_controller(store, session, model, args, codegraph=codegraph,
            on_progress=lambda event: print(format_progress(event), file=sys.stderr, flush=True))
        host.register(controller)
        from nova.config import startup
        diagnostic = startup(store, session, args, model_spec=getattr(model, 'spec', None),
                             context_manager=controller.context_manager)
        print('[startup] ' + json.dumps(diagnostic, ensure_ascii=False), file=sys.stderr, flush=True)
        if args.command == 'resume':
            item = store.input(session, args.input)
            receipt = Receipt(item['id'], item['accepted_seq'], item['kind'])
            task = host.start(session, args.input)
        else:
            receipt = submit_task(controller, args.prompt, getattr(args, 'image', ()),
                                  files=getattr(args, 'attach', ()))
            task = host.start(session)
        try:
            answers = queue.Queue()
            shown = None
            interactive = args.interactive or sys.stdin.isatty()

            reading = False

            def read_answer():
                try:
                    line = sys.stdin.readline()
                    answers.put(line.rstrip('\r\n') if line else None)
                except Exception:
                    answers.put(None)

            while not task.done():
                # Worker approvals have no UI of their own: surface them here so they
                # are decided (or denied fast when non-interactive) instead of parking
                # until the whole delegation tree is cancelled.
                from nova.approvals import ApprovalFacade
                approvals = ApprovalFacade(controller)
                requests = approvals.pending()
                request = requests[0] if requests else None
                approval, question = request['approval'] if request else None, controller.question
                pending = approval or question
                if pending is not None:
                    if approval is not None:
                        from nova.core.approval import format_approval
                        if not interactive:
                            label = f" (worker {request['session']})" if request['worker'] else ''
                            print(f'Approval unavailable without --interactive; denied{label}.', file=sys.stderr)
                            approvals.decide(approval['id'], False)
                            pending = None
                        elif shown != approval['id']:
                            shown = approval['id']
                            if request['worker']:
                                print(f"[worker {request['session']}]", file=sys.stderr)
                            print(format_approval(approval), file=sys.stderr, flush=True)
                    elif not interactive:
                        print('Input required; use --interactive to answer: ' +
                              question['text'], file=sys.stderr)
                        controller.stop()
                        pending = None
                    elif shown != question['id']:
                        shown = question['id']
                        from nova.core.questions import format_question
                        print(format_question(question), file=sys.stderr, flush=True)
                    if interactive and pending is not None:
                        # A timed-out prompt must not leave a competing stdin reader.
                        # Reuse its outstanding read for the current prompt instead.
                        if not reading:
                            reading = True
                            threading.Thread(target=read_answer, daemon=True).start()
                        try:
                            answer = answers.get_nowait()
                        except queue.Empty:
                            pass
                        else:
                            reading = False
                            if answer is None:
                                controller.stop()
                            elif approval is not None:
                                commands = {'/approve ' + approval['id']: True,
                                            '/deny ' + approval['id']: False}
                                decision = commands.get(answer.strip())
                                if decision is None:
                                    print('Invalid approval command; use /approve or /deny with the current ID.',
                                          file=sys.stderr, flush=True)
                                else:
                                    try:
                                        approvals.decide(approval['id'], decision)
                                    except ValueError as exc:
                                        print(str(exc), file=sys.stderr, flush=True)
                            else:
                                try:
                                    if answer.startswith('/choose '):
                                        parts = answer.split()
                                        if len(parts) != 3:
                                            raise ValueError('Usage: /choose QUESTION_ID OPTION_ID')
                                        controller.answer(parts[1], option_id=parts[2])
                                    elif answer.startswith('/answer '):
                                        parts = answer.split(' ', 2)
                                        if len(parts) != 3:
                                            raise ValueError('Usage: /answer QUESTION_ID TEXT')
                                        controller.answer(parts[1], parts[2])
                                    elif answer.strip() == '/stop':
                                        controller.stop()
                                    elif answer.startswith('/steer '):
                                        controller.send(answer[7:], steer=True)
                                    else:
                                        controller.answer(question['id'], answer)
                                except ValueError as exc:
                                    print(str(exc), file=sys.stderr, flush=True)
                await asyncio.wait((task,), timeout=0.02)
            await task
        finally:
            await host.aclose()
        snapshot = getattr(model, 'snapshot', None)
        adapter = snapshot().get('adapter', 'oai_chat') if callable(snapshot) else 'oai_chat'
        return task_result(store, controller, receipt, adapter)
    finally:
        await codegraph.close()
        if getattr(args, 'enable_web', False):
            from nova.tools.web import close_browser_bridge
            close_browser_bridge()
        if controller is not None:
            await host.aclose()
        else:
            await model.aclose()


def build_parser():
    parser = argparse.ArgumentParser(description='NOVA foreground CLI: offline demo or explicit OAI Chat run', allow_abbrev=False)
    parser.add_argument('--home', type=Path, help='Legacy state directory; preserves existing database location')
    parser.add_argument('--data-dir', type=Path, help='Data root for state/configuration (default: NOVA installation directory/data)')
    parser.add_argument('--temp-dir', type=Path, help='Override task/runtime root (or NOVA_TEMP_DIR; default: <data-dir>)')
    parser.add_argument('--config-dir', type=Path, help='Directory containing channels.toml, models.toml and settings.toml')
    commands = parser.add_subparsers(dest='command', required=True)
    channels_parser = commands.add_parser('channels', help='Inspect or explicitly refresh model channels')
    channel_commands = channels_parser.add_subparsers(dest='channel_command', required=True)
    channel_list = channel_commands.add_parser('list')
    channel_list.add_argument('--config-dir', type=Path, default=argparse.SUPPRESS)
    channel_list.add_argument('--json', action='store_true')
    channel_refresh = channel_commands.add_parser('refresh')
    channel_refresh.add_argument('channel_id')
    channel_refresh.add_argument('--config-dir', type=Path, default=argparse.SUPPRESS)
    channel_refresh.add_argument('--json', action='store_true')
    models_parser = commands.add_parser('models', help='Validate and inspect model configuration/catalog')
    model_commands = models_parser.add_subparsers(dest='model_command', required=True)
    for name in ('validate', 'list', 'show'):
        command = model_commands.add_parser(name)
        command.add_argument('--config-dir', type=Path, default=argparse.SUPPRESS)
        command.add_argument('--json', action='store_true')
        if name == 'list':
            command.add_argument('--channel')
        if name == 'show':
            command.add_argument('model_id')
            command.add_argument('--purpose', choices=('main', 'compaction'), default='main')
    tags_parser = commands.add_parser('tags', help='Inspect model tags without selecting a model')
    tag_commands = tags_parser.add_subparsers(dest='tag_command', required=True)
    tag_list = tag_commands.add_parser('list')
    tag_list.add_argument('--config-dir', type=Path, default=argparse.SUPPRESS)
    tag_list.add_argument('--json', action='store_true')
    for management_parser in (channels_parser, *channel_commands.choices.values(),
                              models_parser, *model_commands.choices.values(), tags_parser, tag_list):
        management_parser.allow_abbrev = False
    demo_parser = commands.add_parser('demo', help='Run deterministic model/tool/store loop, no network')
    demo_parser.add_argument('--prompt', default='hello NOVA')
    run_parser = commands.add_parser('run', help='Run one real OAI Chat task (network/cost explicit)')
    run_input = run_parser.add_mutually_exclusive_group(required=True)
    run_input.add_argument('--prompt')
    run_input.add_argument('--continue-project', action='store_true',
                           help='Continue checked project work using current permissions')
    resume_parser = commands.add_parser('resume', help='Execute only one existing queued input; no resubmission')
    resume_parser.add_argument('--input', required=True, help='Queued task input ID from inspect')
    chat_parser = commands.add_parser('chat', help='Continuous foreground conversation; explicit session reuse')
    for workspace_parser in (demo_parser, run_parser, chat_parser):
        workspace_parser.add_argument('--project-rules', help='Explicit workspace-relative Markdown conventions for a new session')
        workspace_parser.add_argument('--no-auto-project-rules', dest='auto_project_rules', action='store_false',
                                      default=True,
                                      help='Disable automatic loading of workspace-root NOVA.md / AGENTS.md when --project-rules is omitted')
        selection = workspace_parser.add_mutually_exclusive_group()
        selection.add_argument('--workspace', type=Path, help='Optional existing project directory; omit for an independent task directory')
        selection.add_argument('--scratch', action='store_true', help='Create an independent persistent scratch directory')
    model_parsers = (run_parser, resume_parser, chat_parser)
    for model_parser in model_parsers:
        model_parser.allow_abbrev = False
        model_parser.add_argument('--project', help='Explicitly bind a project in the same workspace')
        model_parser.add_argument('--persona', help='Persona id for a new session')
        model_parser.add_argument('--main-model', help='Main model profile for a new session')
        model_parser.add_argument('--subagent-mode', choices=('off', 'auto'),
                                  help='Delegation policy: off (single-thread) or auto (enabled, default when worker model is selected)')
        model_parser.add_argument('--subagent-host-execute', action='store_true',
                                  help='Allow explicitly requested trusted worker host execution; not a sandbox')
        model_parser.add_argument('--subagent-model',
                                  help='Pin subagents (research/general) to this model profile (overrides per-scenario models)')
        model_parser.add_argument('--config-dir', type=Path, default=argparse.SUPPRESS,
                                  help='Three-file configuration directory')
        model_parser.add_argument('--tool-result-view', choices=['off', 'compact', 'table'], default='compact',
                                  help='Outbound tool-result projection: legacy JSON, compact JSON, or compact+reversible tables')
        model_parser.add_argument('--context-plugins', nargs='*', choices=['json', 'output'], default=None,
                                  help='Ordered outbound context plugins; omit values to disable')
        model_parser.add_argument('--approval-mode', choices=['trusted', 'auto', 'ask'], default='trusted',
                                  help='trusted uses zero-LLM red-line guardrails (default); '
                                       'auto skips approval for all enabled tools; ask prompts before every approval-gated tool')
        model_parser.add_argument('--file-scope', choices=['workspace', 'trusted_paths', 'full'], default='workspace',
                                  help='Native file-tool scope: workspace (default), trusted_paths, or full local machine')
        model_parser.add_argument('--trust-path', dest='trusted_paths', type=Path, action='append', default=[],
                                  help='Persistent trusted directory/file for --file-scope trusted_paths; repeatable')
        model_parser.add_argument('--enable-file-writes', action='store_true',
                                  help='Enable workspace file_write/file_patch (default: disabled)')
        execution = model_parser.add_mutually_exclusive_group()
        execution.add_argument('--enable-code-run', dest='enable_code_run', action='store_true',
                               help='Enable host Python/PowerShell execution (default); NOT sandboxed')
        execution.add_argument('--disable-code-run', dest='enable_code_run', action='store_false',
                               help='Disable host Python/PowerShell execution (native workspace tools remain available)')
        model_parser.set_defaults(enable_code_run=True)
        model_parser.add_argument('--enable-codegraph', action='store_true',
                                  help='Enable read-only navigation of an existing local CodeGraph index')
        model_parser.add_argument('--enable-projects', action='store_true',
                                  help='Enable persistent project ledger tools and bindings (default: disabled)')
        model_parser.add_argument('--enable-skills', action='store_true',
                                  help='Enable on-demand SKILL.md catalog injection (0 new tools; default: disabled)')
        model_parser.add_argument('--skills-dir', type=Path,
                                  help='Global skills directory for --enable-skills (default: <data-dir>/skills)')
        model_parser.add_argument('--enable-web', action='store_true',
                                  help='Enable GA browser scan/JavaScript tools in your logged-in browser; NOT sandboxed')
        model_parser.add_argument('--enable-gui', action='store_true',
                                  help='Enable host-process read-only Windows GUI inspection & warm RapidOCR tools')
        model_parser.add_argument('--read-path', type=Path, action='append', default=[],
                                  help='Grant a file/directory read access; repeatable, persisted per session')
        model_parser.add_argument('--write-path', type=Path, action='append', default=[],
                                  help='Grant an existing file/directory read/write access; repeatable, persisted per session')
        model_parser.add_argument('--deny-path', action='append', default=[],
                                  help='Extra blocked path (relative to workspace); repeat as needed on every invocation')
        model_parser.add_argument('--reasoning-effort', help='Choose a configured model reasoning preset')
        model_parser.add_argument('--max-tokens', type=int, default=4096)
        model_parser.add_argument('--session', required=model_parser is resume_parser, help='Reuse session history and its persisted workspace')
        model_parser.add_argument('--interactive', action='store_true', help='Read answers from stdin; automatic on a terminal')
        model_parser.add_argument('--question-timeout', type=float, default=DEFAULT_LIMITS.question_timeout)
        model_parser.add_argument('--max-steps', type=int, default=DEFAULT_LIMITS.max_steps)
        model_parser.add_argument('--timeout', type=float, default=15, help='Model connection timeout in seconds')
        model_parser.add_argument('--read-timeout', type=float, default=600, help='Model network read wait timeout in seconds')
        model_parser.add_argument('--run-timeout', type=float, default=DEFAULT_LIMITS.timeout,
                                  help='Total execution seconds; 0 disables the deadline (default)')
        model_parser.add_argument('--model-retries', type=int, default=DEFAULT_LIMITS.model_retries,
                                  help='Extra attempts per model request; 0 disables recovery')
        model_parser.add_argument('--model-retry-timeout', type=float, default=DEFAULT_LIMITS.model_retry_timeout,
                                  help='Recovery seconds after first failure, within run timeout')
        model_parser.add_argument('--tool-batch-chars', type=int, default=DEFAULT_LIMITS.tool_batch_chars,
                                  help='Shared preview characters per tool batch (metadata excluded)')
        model_parser.add_argument('--file-read-chars', type=int, default=DEFAULT_LIMITS.file_read_chars,
                                  help='Per-call file_read preview ceiling within the shared budget')
        model_parser.add_argument('--code-run-chars', type=int, default=DEFAULT_LIMITS.code_run_chars,
                                  help='Per-call code_run preview ceiling; executor safety cap still applies')
        model_parser.add_argument('--context-profile', choices=['compact', 'balanced', 'extended'], default=None,
                                  help='Legacy context preset (prefer --context-trigger)')
        model_parser.add_argument('--context-offset', type=int, default=None,
                                  help='Legacy signed token adjustment to compaction trigger')
        model_parser.add_argument('--context-prepare', type=int, default=None)
        model_parser.add_argument('--context-trigger', type=int, default=None,
                                  help='Compaction trigger token watermark (default: 80000; capped to 85%% of model capacity)')
        model_parser.add_argument('--context-target', type=int, default=None)
        model_parser.add_argument('--context-note', type=int, default=None)
        model_parser.add_argument('--context-safety', type=int, default=2048)
        model_parser.add_argument('--no-context-notes', action='store_true',
                                  help='Disable note generation, retaining context budget enforcement')
        model_parser.add_argument('--context-notes', dest='no_context_notes', action='store_false',
                                  help='Override configured no_context_notes')
        model_parser.add_argument('--note-timeout', type=float, default=90,
                                  help='Total note generation budget in seconds, including worker startup (default: 90)')
        model_parser.add_argument('--note-max-tokens', type=int,
                                  help='Optional provider generation cap; omitted by default, not the note size')
        model_parser.add_argument('--no-usage', action='store_true', help='Omit stream_options for incompatible endpoints')
        model_parser.add_argument('--usage', dest='no_usage', action='store_false', help='Override configured no_usage')
    for task_parser in (run_parser, chat_parser):
        task_parser.add_argument('--image', type=Path, action='append', default=[],
                                 help='Attach a workspace image; repeatable (chat: first submitted task)')
        task_parser.add_argument('--attach', '--file', dest='attach', type=Path, action='append', default=[],
                                 help='Attach a workspace file (image, PDF, DOCX, XLSX, MD, CSV, TXT, JSON, YAML); repeatable')
    commands.add_parser('inspect', help='Inspect sessions/runs without replay or recovery')
    request = commands.add_parser('request', help='Export a saved logical request snapshot as JSON; no replay')
    request.add_argument('--session', required=True)
    request.add_argument('--step', default='latest')
    sessions = commands.add_parser('sessions', help='Recent read-only session summaries; never recover or resume')
    sessions.add_argument('--limit', type=int, default=20, help='Maximum summaries (1-100)')
    sessions.add_argument('--workspace', type=Path, help='Filter by exact resolved workspace directory')
    cancel = commands.add_parser('cancel-input', help='Soft-cancel an unclaimed task; never undo effects')
    cancel.add_argument('--session', required=True)
    cancel.add_argument('--input', required=True)
    records = commands.add_parser('records', help='Lossless L4 archive, tiering, GC, and SQLite maintenance')
    records.add_argument(
        'action',
        choices=(
            'status', 'archive', 'verify', 'restore', 'vacuum',
            'gc-checkpoints', 'gc', 'skeletonize', 'maintain', 'clean-evals',
        ),
    )
    records.add_argument('--apply', action='store_true', help='Required for mutating maintenance actions')
    records.add_argument('--keep-steps', type=int, default=2)
    records.add_argument('--max-records', type=int, default=64)
    records.add_argument('--max-mib', type=int, default=32)
    records.add_argument('--older-than-days', type=int)
    records.add_argument('--keep-latest', type=int, default=0)
    records.add_argument('--session', action='append', default=[])
    project = commands.add_parser('project', help='Persistent project ledger; never starts a model')
    project.add_argument('action', choices=('list', 'create', 'show', 'bind'))
    project.add_argument('--workspace', type=Path)
    project.add_argument('--session')
    project.add_argument('--id')
    project.add_argument('--goal')
    project.add_argument('--criterion', action='append', default=[])
    project.add_argument('--constraints', default='')
    commands.add_parser('recover', help='Mark interrupted work for review; never retry effects')
    review = commands.add_parser('resolve-review', help='Record human verification; never replay a tool')
    review.add_argument('--session', required=True)
    review.add_argument('--run', required=True)
    review.add_argument('--note', required=True)
    personas = commands.add_parser('personas', help='Manage explicitly trusted persona text')
    pc = personas.add_subparsers(dest='persona_command', required=True)
    pc.add_parser('list')
    show = pc.add_parser('show')
    show.add_argument('id')
    put = pc.add_parser('import')
    put.add_argument('file', type=Path)
    put.add_argument('--replace', action='store_true')
    default = pc.add_parser('default')
    default.add_argument('id')
    keep = commands.add_parser('keep-workspace', help='Name and retain a scratch workspace without moving it')
    keep.add_argument('--session', required=True)
    keep.add_argument('--name', required=True)
    mem_cmd = commands.add_parser('memory', help='Inspect, check health, migrate, or undo personal memory files')
    mc = mem_cmd.add_subparsers(dest='memory_command', required=True)
    mc.add_parser('health', help='Show zero-LLM memory health diagnostics')
    mig = mc.add_parser('migrate', help='Convert legacy GA L0-L3 memory files into atomic entries')
    mig.add_argument('--apply', action='store_true', help='Apply migration after backing up legacy files')
    hist = mc.add_parser('history', help='Show recent memory journal mutations')
    hist.add_argument('--id', dest='entry_id', help='Optional entry ID filter')
    hist.add_argument('--limit', type=int, default=30, help='Maximum journal items to show')
    undo_cmd = mc.add_parser('undo', help='Atomically reverse one memory journal operation by op_id')
    undo_cmd.add_argument('op_id', help='Journal operation ID (e.g. mop_...)')
    sess_cmd = commands.add_parser('session', help='Session utilities (export, journal, pin, recycle bin, cold archive)')
    sc = sess_cmd.add_subparsers(dest='session_command', required=True)
    exp = sc.add_parser('export', help='Export one session transcript as Markdown (read-only)')
    exp.add_argument('session_id', help='Session ID to export')
    exp.add_argument('--out', type=Path, help='Optional output Markdown path (defaults to stdout)')
    jrn = sc.add_parser('journal', help='Show a zero-LLM dated work summary across recent sessions (read-only)')
    jrn.add_argument('--days', type=int, default=7, help='Lookback window in days (1-365)')
    jrn.add_argument('--workspace', type=Path, help='Optional workspace path filter')
    jrn.add_argument('--limit', type=int, default=50, help='Maximum runs to include (1-200)')
    jrn.add_argument('--format', choices=('markdown', 'json'), default='markdown', help='Output format')
    jrn.add_argument('--out', type=Path, help='Optional output path (defaults to stdout)')
    trash_cmd = sc.add_parser('trash', help='List soft-deleted sessions in the recycle bin (read-only)')
    trash_cmd.add_argument('--limit', type=int, default=200)
    pin_cmd = sc.add_parser('pin', help='Pin a session to protect it from auto-skeletonization and eviction')
    pin_cmd.add_argument('session_id', help='Session ID to pin')
    unpin_cmd = sc.add_parser('unpin', help='Unpin a session')
    unpin_cmd.add_argument('session_id', help='Session ID to unpin')
    rest_cmd = sc.add_parser('restore', help='Restore a soft-deleted session ID or cold archive .bundle.json.gz')
    rest_cmd.add_argument('target', help='Session ID or path to cold archive bundle')
    purge_cmd = sc.add_parser('purge', help='Preview or permanently purge deleted sessions (folds usage into rollups)')
    purge_cmd.add_argument('session_id', nargs='?', help='Optional session ID to purge')
    purge_cmd.add_argument('--all-deleted', action='store_true', help='Target all sessions in recycle bin')
    purge_cmd.add_argument('--older-than-days', type=int, help='Target sessions deleted at least N days ago')
    purge_cmd.add_argument('--force', action='store_true', help='Allow purging a non-soft-deleted session ID')
    purge_cmd.add_argument('--apply', action='store_true', help='Execute permanent purge')
    cold_cmd = sc.add_parser('archive-cold', help='Export session to verified .bundle.json.gz and unload from state.db')
    cold_cmd.add_argument('session_id', help='Session ID to archive')
    cold_cmd.add_argument('--apply', action='store_true', help='Execute cold archive and unload')
    for sub in commands.choices.values():
        sub.allow_abbrev = False
    return parser, model_parsers


def run_model_admin(args):
    config = config_from_args(args)
    if args.command == 'channels':
        catalog = catalog_for(args)
        if args.channel_command == 'list':
            result = list_channels(config, catalog)
        else:
            result = refresh_channel(config, catalog, args.channel_id)
    elif args.command == 'models':
        if args.model_command == 'validate':
            result = validate_config(config)
        elif args.model_command == 'list':
            result = list_models(config, catalog_for(args), args.channel)
        else:
            result = show_model(config, args.model_id, purpose=args.purpose)
    else:
        result = list_tags(config)
    print(output_json(result))
    return 0


def main(argv=None):
    parser, model_parsers = build_parser()
    from nova.config import parse_args
    try:
        args = parse_args(parser, model_parsers, argv)
    except (ValueError, OSError) as exc:
        print(f'Configuration error: {exc}', file=sys.stderr)
        return 1
    if getattr(args, 'scratch', False) and getattr(args, 'session', None):
        parser.error('--scratch creates a new session; cannot combine with --session')
    try:
        if args.command in ('channels', 'models', 'tags'):
            return run_model_admin(args)
        if args.command in ('run', 'resume', 'chat') and (args.max_steps <= 0 or args.run_timeout < 0 or args.question_timeout <= 0):
            raise ValueError('Run budgets must be positive; run timeout may be zero (disabled)')
        from contextlib import nullcontext
        db_path = state_database(args.home)
        readonly_cli = (
            args.command in ('sessions', 'inspect', 'request')
            or (args.command == 'session' and (
                args.session_command in ('export', 'journal', 'trash')
                or (args.session_command in ('purge', 'archive-cold') and not args.apply)))
            or (args.command == 'memory' and args.memory_command in ('health', 'history'))
            or (args.command == 'records' and (
                args.action in ('status', 'verify')
                or (args.action in ('archive', 'gc-checkpoints', 'gc', 'skeletonize', 'maintain', 'clean-evals') and not args.apply)))
            or (args.command == 'project' and args.action in ('list', 'show'))
            or (args.command == 'personas' and args.persona_command in ('list', 'show'))
        )
        use_ro = readonly_cli and db_path.is_file()
        lock_ctx = nullcontext() if use_ro else HomeLock(args.home)
        with lock_ctx, Store(db_path, read_only=use_ro) as store:
            if not use_ro and getattr(args, 'config_dir', None) is not None:
                from nova.model.settings import recover_pending_config_txn
                recover_pending_config_txn(args.config_dir)
            if args.command == 'memory':
                from nova.memory import Memory
                mem = Memory.for_runtime(args, store, initialize=True)
                if args.memory_command == 'migrate':
                    result = mem.migrate_legacy(apply=args.apply)
                elif args.memory_command == 'history':
                    result = {'history': mem.history(entry_id=args.entry_id, limit=args.limit)}
                elif args.memory_command == 'undo':
                    result = mem.undo_operation(args.op_id, actor='user', allow_cross_project=True)
                else:
                    result = mem.health()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            if args.command == 'session':
                if args.session_command == 'trash':
                    print(json.dumps({'deleted': store.deleted_sessions(limit=args.limit)}, ensure_ascii=False, indent=2))
                    return 0
                if args.session_command in ('pin', 'unpin'):
                    res = store.pin_session(args.session_id, pinned=(args.session_command == 'pin'))
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0
                if args.session_command == 'restore':
                    target = args.target
                    target_path = Path(target)
                    if target_path.is_file() or target.endswith('.bundle.json.gz'):
                        res = store.restore_cold_session(target_path)
                    else:
                        res = store.restore_session(target)
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0
                if args.session_command == 'purge':
                    res = store.purge_sessions(
                        [args.session_id] if args.session_id else None,
                        all_deleted=args.all_deleted,
                        older_than_deleted_days=args.older_than_days,
                        force_soft_delete_first=args.force,
                        temp_dir=getattr(args, 'temp_dir', None),
                        apply=args.apply,
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0
                if args.session_command == 'archive-cold':
                    res = store.archive_sessions_cold(
                        [args.session_id],
                        archive_dir=Path(args.data_dir) / 'archive',
                        temp_dir=getattr(args, 'temp_dir', None),
                        apply=args.apply,
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0
                if args.session_command == 'journal':
                    if args.format == 'json':
                        payload = json.dumps(
                            store.work_journal(days=args.days, workspace=args.workspace, limit=args.limit),
                            ensure_ascii=False, indent=2,
                        ) + '\n'
                    else:
                        payload = store.work_journal_markdown(
                            days=args.days, workspace=args.workspace, limit=args.limit,
                        )
                    if args.out is not None:
                        args.out.parent.mkdir(parents=True, exist_ok=True)
                        args.out.write_text(payload, encoding='utf-8')
                        print(json.dumps({
                            'out': str(args.out.resolve()),
                            'bytes': len(payload.encode('utf-8')),
                        }, ensure_ascii=False, indent=2))
                    else:
                        sys.stdout.write(payload)
                    return 0
                markdown = store.export_session_markdown(args.session_id)
                if args.out is not None:
                    args.out.parent.mkdir(parents=True, exist_ok=True)
                    args.out.write_text(markdown, encoding='utf-8')
                    print(json.dumps({
                        'session': args.session_id,
                        'out': str(args.out.resolve()),
                        'bytes': len(markdown.encode('utf-8')),
                    }, ensure_ascii=False, indent=2))
                else:
                    sys.stdout.write(markdown)
                return 0
            if args.command == 'records':
                from nova.store import archive
                from nova.store.lifecycle import clean_eval_artifacts
                if args.action == 'archive':
                    result = archive.archive(store, apply=args.apply, keep_steps=args.keep_steps,
                        max_records=args.max_records, max_bytes=args.max_mib * 1024 * 1024)
                elif args.action in ('restore', 'vacuum') and not args.apply:
                    raise ValueError('restore/vacuum requires --apply; use status/verify first')
                elif args.action == 'verify':
                    result = archive.verify(store)
                elif args.action == 'restore':
                    result = archive.verify(store, restore=True)
                elif args.action == 'vacuum':
                    result = archive.vacuum(store)
                elif args.action == 'gc-checkpoints':
                    from nova.file_checkpoints import FileCheckpoints
                    result = FileCheckpoints(store).gc_objects(
                        apply=args.apply,
                        data_dir=getattr(args, 'data_dir', None),
                    )
                elif args.action == 'gc':
                    result = store.gc_storage(
                        data_dir=getattr(args, 'data_dir', None),
                        temp_dir=getattr(args, 'temp_dir', None),
                        apply=args.apply,
                    )
                elif args.action == 'skeletonize':
                    policy = getattr(args, 'retention', {}) or {}
                    days = args.older_than_days if args.older_than_days is not None else policy.get('warm_after_days', 30)
                    result = store.skeletonize_sessions(
                        args.session or None,
                        older_than_days=days,
                        apply=args.apply,
                    )
                elif args.action == 'maintain':
                    policy = dict(getattr(args, 'retention', {}) or {})
                    if args.older_than_days is not None:
                        policy['warm_after_days'] = args.older_than_days
                    result = store.run_maintenance(
                        policy,
                        data_dir=getattr(args, 'data_dir', None),
                        temp_dir=getattr(args, 'temp_dir', None),
                        apply=args.apply,
                    )
                elif args.action == 'clean-evals':
                    result = clean_eval_artifacts(
                        args.data_dir,
                        keep_latest=args.keep_latest,
                        older_than_days=args.older_than_days or 0,
                        apply=args.apply,
                    )
                else:
                    result = archive.status(store)
                    result['lifecycle'] = store.storage_status(
                        data_dir=getattr(args, 'data_dir', None),
                        temp_dir=getattr(args, 'temp_dir', None),
                    )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
            if args.command == 'personas':
                from nova.personas import library_for
                library = library_for(store, args)
                if args.persona_command == 'list':
                    result = {'personas': library.list(), 'default': library.default_id()}
                elif args.persona_command == 'show':
                    persona = library.get(args.id)
                    result = dict(persona.info(), prompt=persona.prompt)
                elif args.persona_command == 'import':
                    result = library.put(args.file, replace=args.replace).info()
                else:
                    library.set_default(args.id)
                    result = {'default': args.id}
            elif args.command == 'chat':
                from nova.chat import chat
                recovered = recover_application(store)
                if recovered:
                    print(f'Recovered {len(recovered)} interrupted run(s); inspect review state.', flush=True)
                return asyncio.run(chat(store, args))
            elif args.command in ('demo', 'run', 'resume'):
                recovered = recover_application(store)
                result = asyncio.run(demo(store, args) if args.command == 'demo' else live(store, args))
                result['recovered_for_review'] = recovered
            elif args.command == 'sessions':
                result = {'sessions': store.session_summaries(limit=args.limit, workspace=args.workspace),
                          'read_only': True}
            elif args.command == 'keep-workspace':
                result = store.keep_workspace(args.session, args.name)
            elif args.command == 'cancel-input':
                store.cancel_input(args.session, args.input)
                item = store.input(args.session, args.input)
                result = {'session': args.session, 'input_id': args.input,
                          'input_state': item['state'], 'status': 'cancelled'}
            elif args.command == 'resolve-review':
                store.resolve_review(args.session, args.run, args.note)
                result = {'session': args.session, 'run': args.run, 'review_resolved': True}
            elif args.command == 'request':
                from nova.request_inspection import recorded
                result = recorded(store, args.session, args.step)
            elif args.command == 'project':
                from nova.project.entry import bind_project
                from nova.project.tools import project_summary
                if args.action == 'list':
                    result = store.projects(args.workspace or Path.cwd())
                elif args.action == 'create':
                    result = store.create_project(args.workspace or Path.cwd(), args.goal, args.criterion,
                        constraints=args.constraints, source='user', reason='Explicit CLI project creation')
                elif args.action == 'bind':
                    result = bind_project(store, args.session, args.id)
                elif args.session:
                    result = project_summary(store, args.session)
                else:
                    result = {'project': store.project(args.id), 'items': store.work_items(args.id)}
            elif args.command == 'recover':
                result = {'recovered_for_review': recover_application(store)}
            else:
                result = {'sessions': [dict(s, inputs=store.inputs(s['id']), runs=store.runs(s['id']), unresolved_reviews=store.unresolved_reviews(s['id'])) for s in store.sessions()]}
        if isinstance(result, dict):
            if result.get('status') == 'blocked':
                print('Task accepted and queued, not executed. Inspect blocking_runs and '
                      'resolve-review after external verification; then explicitly resume.', file=sys.stderr)
            elif result.get('status') == 'busy':
                print('Task accepted and queued, not executed: another run is active.', file=sys.stderr)
            elif result.get('status') == 'queued':
                print('Task accepted and queued, not executed. Do not resubmit; inspect '
                      'preceding_run and reason; use resume --session ID --input ID --model MODEL.', file=sys.stderr)
            elif result.get('status') == 'failed' and result.get('reason'):
                print(result['reason'], file=sys.stderr)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if args.command not in ('demo', 'run', 'resume') or (isinstance(result, dict) and result.get('status') == 'completed') else 1
    except KeyboardInterrupt:
        print('Interrupted; inspect/recover state before retrying.', file=sys.stderr)
        return 130
    except Exception as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
