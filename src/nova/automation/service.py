"""Desktop host plugin: schedule/observe -> durable input -> existing execution host."""
import asyncio
import copy
from datetime import datetime
import json
from pathlib import Path
import time
from typing import NamedTuple
import urllib.request

from nova.automation.observers import observe
from nova.automation.repository import Repository, TERMINAL_STATUSES
from nova.automation.triggers import count_missed, preview_due, validate

DEFAULT_MAX_CONCURRENT = 1
UNATTENDED_AUTOMATION_GUIDANCE = (
    '当前为自动无人值守任务执行，用户不在场，提问工具（ask_user）已禁用。'
    '请直接基于当前工作区与已有信息自主完成目标；遇到不确定的细节时，请采用最保守合理的假设并在最终结论中明确说明假设与结果；'
    '切勿向用户提问等待回复。若本次巡检确认无异常且无须额外提醒，可直接简洁说明或在回复中注明 [NOOP]。'
)


class RunPolicy(NamedTuple):
    """Immutable cache key and the options used to build that same controller."""

    max_steps: int
    time_budget: int
    permission_profile: str
    unattended: bool

    def apply(self, args):
        args.max_steps = self.max_steps
        args.run_timeout = self.time_budget
        args.question_timeout = min(300, self.time_budget)
        args.model_retries = 1
        args.model_retry_timeout = min(120, self.time_budget)
        args.automation_approval_mode = {'readonly': 'deny', 'trusted': 'trusted'}.get(self.permission_profile)
        args.allow_questions = not self.unattended
        args.unattended_notice = UNATTENDED_AUTOMATION_GUIDANCE if self.unattended else None


def _extract_text(raw_content):
    if raw_content is None:
        return ''
    content = raw_content
    if isinstance(raw_content, str):
        try:
            content = json.loads(raw_content)
        except Exception:
            content = raw_content
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if isinstance(content.get('text'), str):
            return content['text']
        return ''
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get('text'), str):
                parts.append(item['text'])
        return '\n'.join(p for p in parts if p)
    return ''


def _is_noop_text(text: str) -> bool:
    trimmed = (text or '').strip()
    if not trimmed:
        return True
    upper = trimmed.upper()
    return '[NOOP]' in upper or 'HEARTBEAT_OK' in upper


def _parse_iso_ts(value) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except Exception:
        return None


def _project_run_result(store, run_id, run):
    msg_row = store.db.execute(
        "SELECT content_json FROM messages WHERE run_id=? AND role='assistant' ORDER BY seq DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    raw_text = _extract_text(msg_row['content_json']) if msg_row else ''
    cleaned = ' '.join(raw_text.split())
    if not cleaned and run.get('end_reason'):
        cleaned = str(run['end_reason'])
    summary = cleaned[:400] + ('…' if len(cleaned) > 400 else '')

    start_ts = _parse_iso_ts(run.get('created_at'))
    end_row = store.db.execute(
        'SELECT created_at FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 1',
        (run_id,),
    ).fetchone()
    end_ts = _parse_iso_ts(end_row['created_at']) if end_row else None
    if start_ts is not None:
        finish = end_ts if end_ts is not None else time.time()
        duration_s = max(0.0, round(finish - start_ts, 2))
    else:
        duration_s = None

    step_rows = store.db.execute(
        'SELECT usage_json FROM steps WHERE run_id=?',
        (run_id,),
    ).fetchall()
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    reported_steps = 0
    for row in step_rows:
        if not row['usage_json']:
            continue
        try:
            u = json.loads(row['usage_json'])
        except Exception:
            continue
        if isinstance(u, dict):
            reported_steps += 1
            prompt_tokens += int(u.get('prompt_tokens') or 0)
            completion_tokens += int(u.get('completion_tokens') or 0)
            total_tokens += int(u.get('total_tokens') or (int(u.get('prompt_tokens') or 0) + int(u.get('completion_tokens') or 0)))
    usage_json = ''
    if reported_steps > 0 or step_rows:
        usage_json = json.dumps({
            'steps': len(step_rows),
            'reported_steps': reported_steps,
            'prompt_tokens': prompt_tokens,
            'completion_tokens': completion_tokens,
            'total_tokens': total_tokens,
        })
    return summary, duration_s, usage_json


def _should_notify(notify_on: str | None, status: str) -> bool:
    if not notify_on or notify_on == 'never':
        return False
    if notify_on == 'failed':
        return status in ('failed', 'interrupted', 'needs_review')
    if notify_on == 'completed':
        return status == 'completed'
    if notify_on == 'always':
        return status in ('completed', 'failed', 'interrupted', 'needs_review')
    return False


def _post_webhook_sync(url: str, payload: dict, timeout: float = 10.0) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=data,
        method='POST',
        headers={
            'Content-Type': 'application/json; charset=utf-8',
            'User-Agent': 'NOVA-Automation/1.0',
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, 'status', 200)
        resp.read(4096)
        if not (200 <= int(status) < 300):
            raise ValueError(f'Webhook returned HTTP {status}')


def _parse_delivery(raw):
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
    else:
        return {}
    if not isinstance(parsed, dict):
        return {}
    result = {}
    for ch in ('script', 'webhook', 'desktop'):
        entry = parsed.get(ch)
        if isinstance(entry, dict) and entry.get('status') in ('pending', 'done', 'failed'):
            result[ch] = {
                'status': entry['status'],
                'error': str(entry.get('error') or '')[:2000],
            }
    return result


def _serialize_instance(row, task_map):
    item = dict(row)
    raw_spec = item.get('spec')
    parsed = None
    if isinstance(raw_spec, str):
        try:
            parsed = json.loads(raw_spec)
        except Exception:
            parsed = None
    elif isinstance(raw_spec, dict):
        parsed = raw_spec
    if isinstance(parsed, dict):
        item['snapshot'] = {
            'name': parsed.get('name', ''),
            'prompt': parsed.get('prompt', ''),
            'kind': parsed.get('kind', ''),
            'mode': parsed.get('mode', ''),
            'max_steps': parsed.get('max_steps'),
            'time_budget': parsed.get('time_budget'),
            'trigger': parsed.get('trigger'),
            'model_profile': parsed.get('model_profile'),
            'model_effort': parsed.get('model_effort'),
            'session_policy': parsed.get('session_policy') or 'reuse',
            'permission_profile': parsed.get('permission_profile') or 'inherit',
            'coalesced_missed': parsed.get('coalesced_missed') or 0,
            'notify_on': parsed.get('notify_on') or 'never',
            'notify_desktop': bool(parsed.get('notify_desktop')),
            'has_webhook': bool(parsed.get('notify_webhook')),
        }
    else:
        item['snapshot'] = None
    raw_usage = item.get('usage_json')
    if isinstance(raw_usage, str) and raw_usage:
        try:
            item['usage'] = json.loads(raw_usage)
        except Exception:
            item['usage'] = None
    else:
        item['usage'] = None
    item['summary'] = item.get('summary') or ''
    item['seen'] = bool(item.get('seen', 0))
    delivery = _parse_delivery(item.get('delivery_json'))
    item['delivery'] = delivery or None
    current_task = task_map.get(item['task'])
    item['task_revision'] = current_task['revision'] if current_task else None
    item['stale'] = bool(current_task is not None and item.get('revision') != current_task['revision'])
    return item


class AutomationHost:
    id = 'automation'

    def __init__(self, bridge):
        self.bridge = bridge
        self.repo = Repository(bridge.store)
        self.loop_task = None
        self.lock = asyncio.Lock()
        self.error = ''
        self._wake = asyncio.Event()
        self._unsub = None
        self._listeners = set()
        self._notification_listeners = set()
        self._file_stat_cache = {}
        self._sessions = self.repo.tracked_sessions()
        self._has_needs_review = bool(self.repo.needs_review_instances(limit=1))
        self._has_queued = self._check_has_queued()
        raw_cap = getattr(getattr(bridge, 'args', None), 'automation_max_concurrent', DEFAULT_MAX_CONCURRENT)
        try:
            cap = int(raw_cap)
        except (TypeError, ValueError):
            cap = DEFAULT_MAX_CONCURRENT
        self.max_concurrent = max(1, min(cap, 16))

    def _check_has_queued(self) -> bool:
        return self.repo.db.execute(
            "SELECT 1 FROM automation_instances WHERE status='queued' LIMIT 1"
        ).fetchone() is not None

    def _has_active_store_run(self) -> bool:
        return self.repo.db.execute(
            "SELECT 1 FROM runs WHERE status IN ('running','waiting_user','waiting_approval','stopping') LIMIT 1"
        ).fetchone() is not None

    def _target_issue(self, session_id: str) -> str:
        try:
            info = self.bridge.store.session_info(session_id)
        except ValueError:
            return '目标已失效：专用会话不存在，任务已自动暂停'
        if info.get('deleted_at') is not None:
            return '目标已失效：专用会话已被删除，任务已自动暂停'
        workspace = info.get('workspace')
        if not workspace or not Path(workspace).is_dir():
            return f'目标已失效：工作区目录不存在（{workspace or "未知路径"}），任务已自动暂停'
        return ''

    def _serialize_task(self, task):
        item = dict(task)
        effective_model = None
        try:
            info = self.bridge.store.session_info(task['session'])
        except ValueError:
            info = None
        if info is not None and info.get('main_model_json'):
            try:
                parsed = json.loads(info['main_model_json'])
                if isinstance(parsed, dict) and parsed.get('profile_id'):
                    effective_model = {
                        'profile': parsed['profile_id'],
                        'effort': (parsed.get('spec') or {}).get('reasoning_effort'),
                    }
            except Exception:
                effective_model = None
        issue = self._target_issue(task['session'])
        item['effective_model'] = effective_model
        item['target_valid'] = not bool(issue)
        item['target_issue'] = issue
        return item

    def _resolve_task_model(self, spec):
        profile = spec.get('model_profile')
        if not profile:
            return None
        effort = spec.get('model_effort')
        cfg_dir = getattr(getattr(self.bridge, 'args', None), 'config_dir', None)
        if cfg_dir is None:
            if getattr(self.bridge, 'demo', False):
                return {'profile_id': profile, 'source': 'explicit', 'spec': {'reasoning_effort': effort}}
            raise ValueError('Model configuration directory is not available')
        from nova.bridge.session_reads import selection_spec
        return selection_spec(self.bridge, profile, effort)

    def _sync_sessions(self):
        self._sessions = self.repo.tracked_sessions()

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def subscribe_notifications(self, listener):
        self._notification_listeners.add(listener)
        return lambda: self._notification_listeners.discard(listener)

    def _notify(self, reason='updated'):
        for cb in tuple(self._listeners):
            try:
                cb(reason)
            except Exception:
                pass

    def _emit_notification(self, payload):
        for cb in tuple(self._notification_listeners):
            try:
                cb(payload)
            except Exception:
                pass

    async def _send_webhook(self, url: str, payload: dict) -> None:
        await asyncio.to_thread(_post_webhook_sync, url, payload, 10.0)

    async def _observe_file_fast(self, task, workspace):
        """Short-circuit unchanged files via in-process stat(mtime_ns, size) before spawning worker.py."""
        spec = task['spec']
        root = Path(workspace).resolve()
        path = (root / spec['path']).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Observer must be inside the task workspace')
        cache_key = (task['id'], task['revision'], str(path))
        if not path.exists():
            self._file_stat_cache.pop(cache_key, None)
            return None
        if not path.is_file():
            raise ValueError('File observer supports regular files up to 10 MiB')
        st = path.stat()
        if st.st_size > 10 * 1024 * 1024:
            raise ValueError('File observer supports regular files up to 10 MiB')
        cached = self._file_stat_cache.get(cache_key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            if self.repo.has_event_key(task['id'], task['revision'], cached[2]):
                return None
        event = await observe(
            spec,
            workspace,
            context={'task_id': task['id'], 'revision': task['revision']},
        )
        if event and isinstance(event.get('event_key'), str):
            self._file_stat_cache[cache_key] = (st.st_mtime_ns, st.st_size, event['event_key'])
        return event

    def wake(self):
        self._wake.set()

    def _on_store_event(self, session_id, _seq):
        if self._has_needs_review or self._has_queued or session_id in self._sessions:
            self.wake()

    def start(self):
        self._sync_sessions()
        if self._unsub is None:
            subscribe = getattr(self.bridge.store, 'subscribe_events', None)
            if callable(subscribe):
                self._unsub = subscribe(self._on_store_event)
        if self.loop_task is None:
            self.loop_task = asyncio.create_task(self.run())

    async def close(self):
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self.loop_task:
            self.loop_task.cancel()
            await asyncio.gather(self.loop_task, return_exceptions=True)
            self.loop_task = None

    def _next_wait(self) -> float | None:
        """Compute exact seconds until the next due automation task, or None if idle."""
        if self.repo.has_active_instances():
            return 5.0
        if self.repo.has_pending_callbacks():
            return 0.5
        row = self.repo.db.execute(
            "SELECT MIN(due) FROM automation_tasks WHERE due IS NOT NULL AND json_extract(spec, '$.enabled') = 1"
        ).fetchone()
        next_due = row[0] if row else None
        if next_due is None:
            return None
        return max(0.05, min(60.0, float(next_due) - time.time()))

    async def run(self):
        while True:
            self._wake.clear()
            try:
                await self.tick()
                self.error = ''
            except Exception as exc:
                self.error = f'{type(exc).__name__}: {exc}'[:2000]
            last_wall = time.time()
            last_mono = time.monotonic()
            wait = self._next_wait()
            if wait is None:
                await self._wake.wait()
            else:
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
            now_wall = time.time()
            now_mono = time.monotonic()
            if abs((now_wall - last_wall) - (now_mono - last_mono)) > 30.0:
                self._notify('clock_jump')

    def _instance_spec_for_input(self, session, input_id):
        if not input_id:
            return None
        row = self.repo.db.execute(
            "SELECT spec FROM automation_instances WHERE session=? AND input_id=? "
            "AND status IN ('queued','running','waiting_user','waiting_approval','stopping') LIMIT 1",
            (session, input_id),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def _active_instance_spec(self, session):
        """Resolve effective automation spec from Store's authoritative active run or next queued task."""
        store = self.bridge.store
        active_run = self.repo.db.execute(
            "SELECT id FROM runs WHERE session_id=? "
            "AND status IN ('running','waiting_user','waiting_approval','stopping') "
            "ORDER BY rowid DESC LIMIT 1",
            (session,),
        ).fetchone()
        if active_run is not None:
            task_input = self.repo.db.execute(
                "SELECT id FROM inputs WHERE run_id=? AND kind='task' AND state='applied' "
                "ORDER BY accepted_seq LIMIT 1",
                (active_run['id'],),
            ).fetchone()
            return self._instance_spec_for_input(session, task_input['id']) if task_input else None
        # Held inputs have no execution policy until explicitly released.
        return self._instance_spec_for_input(session, store.next_claimable_input_id(session))

    def run_signature(self, session, *, resume_head=None) -> RunPolicy | None:
        """Only an explicit resume can preview a held input before releasing it."""
        spec = (self._instance_spec_for_input(session, resume_head)
                if resume_head is not None else self._active_instance_spec(session))
        if spec is None:
            return None
        return RunPolicy(spec['max_steps'], spec['time_budget'],
                         spec.get('permission_profile') or 'inherit', spec.get('mode') == 'auto')

    def run_args(self, session, args):
        args = copy.copy(args)
        policy = self.run_signature(session)
        if policy is not None:
            policy.apply(args)
        return args

    def _record_settled_fresh(self, bucket, instance):
        try:
            parsed_spec = json.loads(instance['spec']) if isinstance(instance.get('spec'), str) else (instance.get('spec') or {})
        except Exception:
            return
        if parsed_spec.get('session_policy') == 'fresh':
            bucket.add((instance['task'], int(parsed_spec.get('keep_sessions') or 5)))

    def _prune_settled_fresh(self, settled_fresh_tasks):
        pruned_any = False
        for task_id, keep_sessions in settled_fresh_tasks:
            try:
                task_row = self.repo.task(task_id)
            except ValueError:
                continue
            if self.repo.prune_fresh_sessions(task_id, task_row['session'], keep=keep_sessions):
                pruned_any = True
        return pruned_any

    async def reconcile(self):
        store = self.bridge.store
        changed = False
        settled_fresh_tasks = set()
        for instance in self.repo.instances(active=True):
            if not instance['input_id']:
                continue
            item = store.input(instance['session'], instance['input_id'])
            if item['state'] in ('rejected', 'cancelled'):
                if instance['status'] != 'cancelled':
                    self.repo.update_instance(instance['id'], status='cancelled', seen=1)
                    self._record_settled_fresh(settled_fresh_tasks, instance)
                    changed = True
                continue
            if not item['run_id']:
                continue
            run = store.run(item['run_id'])
            status = run['status']
            if status == 'completed' and store.unresolved_reviews(instance['session']):
                status = 'needs_review'
            if instance['status'] != status:
                updates = {'status': status}
                if status in TERMINAL_STATUSES:
                    summary, duration_s, usage_json = _project_run_result(store, item['run_id'], run)
                    updates['summary'] = summary
                    updates['duration_s'] = duration_s
                    updates['usage_json'] = usage_json
                    if status == 'cancelled':
                        updates['seen'] = 1
                    if status != 'needs_review':
                        self._record_settled_fresh(settled_fresh_tasks, instance)
                self.repo.update_instance(instance['id'], **updates)
                changed = True
        # Transition resolved needs_review instances back to completed so they leave the actionable queue.
        remaining_needs_review = False
        for instance in self.repo.needs_review_instances():
            if not store.unresolved_reviews(instance['session']):
                self.repo.update_instance(instance['id'], status='completed')
                self._record_settled_fresh(settled_fresh_tasks, instance)
                changed = True
            else:
                remaining_needs_review = True
        if self._prune_settled_fresh(settled_fresh_tasks):
            changed = True
        self._has_needs_review = remaining_needs_review or bool(self.repo.needs_review_instances(limit=1))
        # Completed side effects are never automatically replayed.
        # Each delivery channel tracks its own status so retries only re-run unfinished channels.
        pending = self.repo.pending_callbacks(limit=20)
        for instance in pending:
            spec = json.loads(instance['spec'])
            status = instance['status']
            summary = instance.get('summary') or ''
            notify_on = spec.get('notify_on') or 'never'
            suppress_noop = bool(spec.get('suppress_noop'))
            suppressed = suppress_noop and status == 'completed' and _is_noop_text(summary)
            wants_notify = _should_notify(notify_on, status) and not suppressed
            webhook_url = spec.get('notify_webhook') if wants_notify else None
            wants_desktop = bool(spec.get('notify_desktop')) and wants_notify
            has_script = spec['kind'] == 'script'
            channels = []
            if has_script:
                channels.append('script')
            if webhook_url:
                channels.append('webhook')
            if wants_desktop:
                channels.append('desktop')
            if not channels:
                self.repo.update_instance(instance['id'], callback='done', error='')
                changed = True
                continue
            delivery = _parse_delivery(instance.get('delivery_json'))
            for ch in channels:
                delivery.setdefault(ch, {'status': 'pending', 'error': ''})
            try:
                item = store.input(instance['session'], instance['input_id']) if instance['input_id'] else None
            except Exception:
                item = None
            run_id = item['run_id'] if item else None
            errors = []
            for ch in channels:
                if delivery[ch]['status'] == 'done':
                    continue
                try:
                    if ch == 'script':
                        await observe(
                            spec,
                            store.workspace(instance['session']),
                            'on_done',
                            {
                                'instance_id': instance['id'],
                                'event_key': instance['event_key'],
                                'status': status,
                                'run_id': run_id,
                                'summary': summary,
                                'duration_s': instance.get('duration_s'),
                            },
                        )
                    elif ch == 'webhook':
                        await self._send_webhook(
                            webhook_url,
                            {
                                'event': 'automation.completed',
                                'task_id': instance['task'],
                                'task_name': spec.get('name', ''),
                                'instance_id': instance['id'],
                                'session': instance['session'],
                                'run_id': run_id,
                                'status': status,
                                'summary': summary,
                                'duration_s': instance.get('duration_s'),
                                'created': instance['created'],
                            },
                        )
                    elif ch == 'desktop':
                        self._emit_notification({
                            'reason': 'notify',
                            'task': instance['task'],
                            'instance': instance['id'],
                            'session': instance['session'],
                            'title': spec.get('name', ''),
                            'status': status,
                            'summary': summary,
                        })
                except Exception as exc:
                    msg = str(exc)[:2000]
                    delivery[ch] = {'status': 'failed', 'error': msg}
                    errors.append(f'{ch}: {msg}' if len(channels) > 1 else msg)
                    self.repo.update_instance(instance['id'], delivery_json=json.dumps(delivery))
                else:
                    delivery[ch] = {'status': 'done', 'error': ''}
                    self.repo.update_instance(instance['id'], delivery_json=json.dumps(delivery))
            if errors:
                # Do not spin forever on a broken callback/webhook; user can explicitly retry.
                self.repo.update_instance(
                    instance['id'],
                    callback='failed',
                    error='; '.join(errors)[:2000],
                    delivery_json=json.dumps(delivery),
                )
            else:
                self.repo.update_instance(
                    instance['id'],
                    callback='done',
                    error='',
                    delivery_json=json.dumps(delivery),
                )
            changed = True
        return changed

    async def tick(self, clock=None):
        async with self.lock:
            clock = time.time() if clock is None else clock
            self._sync_sessions()
            changed = bool(await self.reconcile())
            all_tasks = self.repo.tasks()
            due_tasks = []
            for task in all_tasks:
                if not task['spec'].get('enabled'):
                    continue
                issue = self._target_issue(task['session'])
                if issue:
                    if self.repo.pause_invalid(task, issue):
                        changed = True
                    continue
                if task['due'] is not None and task['due'] <= clock:
                    due_tasks.append(task)
            # Schedule pure time triggers before subprocess observers so slow scripts cannot delay normal reminders.
            due_tasks.sort(key=lambda t: 1 if t['spec']['kind'] in ('file', 'script') else 0)
            for task in due_tasks:
                # Busy policy: one outstanding instance per task; coalesce while busy and record skip once.
                active_for_task = self.repo.instances(task['id'], active=True)
                if active_for_task:
                    latest_active = max(item['created'] for item in active_for_task)
                    if task.get('last_skipped_at') is None or task['last_skipped_at'] < latest_active:
                        self.repo.record_skip(task['id'], clock, reason='overlap')
                        changed = True
                    continue
                try:
                    missed = count_missed(task['spec'], task['due'], clock)
                    if task['spec']['kind'] == 'file':
                        event = await self._observe_file_fast(task, self.bridge.store.workspace(task['session']))
                    elif task['spec']['kind'] == 'script':
                        event = await observe(task['spec'], self.bridge.store.workspace(task['session']),
                                              context={'task_id': task['id'], 'revision': task['revision']})
                    else:
                        event = {'event_key': str(task['due']), 'prompt': task['spec']['prompt']}
                    with self.bridge.store.transaction():
                        if event:
                            self.repo.emit(task, event['event_key'], event['prompt'], clock, missed=missed)
                        self.repo.advance(task, clock, missed=missed)
                    self._sync_sessions()
                    changed = True
                except Exception as exc:
                    self.repo.advance(task, clock, error=f'{type(exc).__name__}: {exc}')
                    changed = True
            # Resume durable unclaimed inputs in FIFO order under global concurrency cap
            # and Store's single-active-root-run admission gate.
            active_instances = sorted(
                self.repo.instances(active=True),
                key=lambda inst: (inst['created'], inst['id']),
            )
            running_sessions = {
                inst['session']
                for inst in active_instances
                if inst['status'] in ('running', 'stopping')
                or (inst['status'] == 'queued' and self.bridge.busy(inst['session']))
            }
            store_busy = self._has_active_store_run()
            for instance in active_instances:
                if instance['status'] != 'queued':
                    continue
                if instance['session'] in running_sessions or self.bridge.busy(instance['session']):
                    continue
                issue = self._target_issue(instance['session'])
                if issue:
                    self.repo.update_instance(instance['id'], status='failed', error=issue)
                    changed = True
                    continue
                if store_busy or len(running_sessions) >= self.max_concurrent:
                    break
                session = instance['session']
                input_id = instance['input_id']
                if not self.bridge.store.is_task_claimable(session, input_id):
                    continue
                try:
                    # Enqueue already released this task. Never fall back to a manual
                    # resume, which would also release every task held by Stop.
                    result = await self.bridge.bridge_runtime.call(
                        'sessions.resume_queue', {'session': session},
                        extras={'automation_input_id': input_id},
                    )
                    if result.get('accepted') is False:
                        continue
                    running_sessions.add(session)
                    changed = True
                except Exception as exc:
                    message = str(exc)[:2000]
                    if instance.get('error') != message:
                        self.repo.update_instance(instance['id'], error=message)
                        changed = True
            self._has_queued = self._check_has_queued()
            if changed:
                self._notify('tick')

    async def handle(self, request):
        op = request['op']
        if op == 'automation_list':
            raw_tasks = self.repo.tasks()
            tasks = [self._serialize_task(t) for t in raw_tasks]
            task_map = {t['id']: t for t in tasks}
            actionable_limit = request.get('actionable_limit', 200)
            actionable_before = request.get('actionable_before')
            actionable_before_id = request.get('actionable_before_id')
            history_limit = request.get('history_limit', 100)
            history_before = request.get('history_before')
            history_before_id = request.get('history_before_id')
            actionable_rows, actionable_total, actionable_has_more = self.repo.actionable_instances(
                limit=actionable_limit,
                before_created=actionable_before,
                before_id=actionable_before_id,
            )
            history_rows, history_has_more = self.repo.history_instances(
                limit=history_limit,
                before_created=history_before,
                before_id=history_before_id,
            )
            actionable = [_serialize_instance(r, task_map) for r in actionable_rows]
            history = [_serialize_instance(r, task_map) for r in history_rows]
            seen = set()
            combined = []
            for item in (*actionable, *history):
                if item['id'] not in seen:
                    seen.add(item['id'])
                    combined.append(item)
            return {
                'tasks': tasks,
                'instances': combined,
                'actionable': actionable,
                'actionable_total': actionable_total,
                'actionable_has_more': actionable_has_more,
                'history': history,
                'history_has_more': history_has_more,
                'max_concurrent': self.max_concurrent,
                'unseen_count': self.repo.unseen_count(),
                'error': self.error,
            }
        if op == 'automation_preview':
            count = request.get('count', 3)
            after = request.get('after')
            try:
                next_runs = preview_due(request.get('spec'), after=after, count=count)
                return {'valid': True, 'next_runs': next_runs, 'error': ''}
            except Exception as exc:
                return {'valid': False, 'next_runs': [], 'error': str(exc)}
        if op == 'automation_save':
            validated = validate(dict(request['spec']))
            model_spec = self._resolve_task_model(validated)
            existing = self.repo.task(request['task']) if request.get('task') else None
            clear_model = bool(
                existing is not None
                and existing['spec'].get('model_profile')
                and not validated.get('model_profile')
            )
            if not self.bridge.demo and validated['mode'] == 'auto':
                has_model = bool(model_spec)
                if not has_model and existing is not None:
                    has_model = bool(self.bridge.store.session_info(existing['session']).get('main_model_json'))
                if not has_model:
                    has_model = bool(self.bridge.store.session_info(request['session']).get('main_model_json'))
                if not has_model:
                    raise ValueError('Select a model in the task or source session before enabling automatic execution')
            saved = self.repo.save(
                request['session'],
                validated,
                ident=request.get('task'),
                revision=request.get('revision'),
                model_spec=model_spec,
                clear_model=clear_model,
            )
            self._sync_sessions()
            self.wake()
            self._notify('save')
            return {'task': self._serialize_task(saved)}
        if op == 'automation_enable':
            task = self.repo.task(request['task'])
            if request['enabled']:
                issue = self._target_issue(task['session'])
                if issue:
                    raise ValueError(issue)
                if task['spec']['mode'] == 'auto' and not self.bridge.demo:
                    if not self.bridge.store.session_info(task['session']).get('main_model_json'):
                        raise ValueError('Select a model in the automation session before enabling automatic execution')
            updated = self.repo.enable(request['task'], request['enabled'], request['revision'])
            self._sync_sessions()
            self.wake()
            self._notify('enable')
            return {'task': self._serialize_task(updated)}
        if op == 'automation_run_now':
            revision = request.get('revision')
            if type(revision) is not int:
                raise ValueError('revision must be an integer')
            task = self.repo.task(request['task'])
            if task['revision'] != revision:
                raise ValueError('Task changed; reload before running')
            issue = self._target_issue(task['session'])
            if issue:
                raise ValueError(issue)
            if not self.bridge.demo:
                if not self.bridge.store.session_info(task['session']).get('main_model_json'):
                    raise ValueError('Select a model in the automation session before running')
            instance_id = self.repo.run_now(request['task'], revision)
            self._sync_sessions()
            self.wake()
            self._notify('run_now')
            return {'ok': True, 'instance': instance_id}
        if op == 'automation_start':
            self.repo.start_reminder(request['instance'])
            self._sync_sessions()
            self.wake()
            self._notify('start')
            return {'ok': True}
        if op == 'automation_mark_seen':
            self.repo.mark_seen(request.get('instance'))
            self._notify('mark_seen')
            return {'ok': True, 'unseen_count': self.repo.unseen_count()}

        if op == 'automation_cancel':
            row = self.repo.db.execute('SELECT * FROM automation_instances WHERE id=?', (request['instance'],)).fetchone()
            if row is None:
                raise ValueError('Unknown automation instance')
            instance = dict(row)
            if instance['status'] not in ('reminder','queued','running','waiting_user','waiting_approval','stopping'):
                raise ValueError('Cannot cancel a terminal instance')
            if instance['input_id']:
                item = self.bridge.store.input(instance['session'], instance['input_id'])
                if item['run_id']:
                    runtime = getattr(self.bridge, 'bridge_runtime', None)
                    if runtime is not None:
                        await runtime.call('sessions.stop', {'session': instance['session']})
                    else:
                        await self.bridge.handle({'op': 'stop', 'session': instance['session']})
                    self.wake()
                    self._notify('cancel')
                    return {'ok': True}
                self.bridge.store.cancel_input(instance['session'], instance['input_id'])
            self.repo.update_instance(instance['id'], status='cancelled', seen=1)
            settled = set()
            self._record_settled_fresh(settled, instance)
            self._prune_settled_fresh(settled)
            self._sync_sessions()
            self.wake()
            self._notify('cancel')
            return {'ok': True}
        if op == 'automation_retry_callback':
            row = self.repo.db.execute('SELECT callback FROM automation_instances WHERE id=?', (request['instance'],)).fetchone()
            if row is None or row['callback'] != 'failed':
                raise ValueError('Only a failed callback can be retried')
            self.repo.update_instance(request['instance'], callback='pending')
            self.wake()
            self._notify('retry_callback')
            return {'ok': True}
        if op == 'automation_dismiss_callback':
            self.repo.dismiss_callback(request['instance'])
            self.wake()
            self._notify('dismiss_callback')
            return {'ok': True}
        if op == 'automation_delete':
            self.repo.delete(request['task'], request['revision'])
            self._sync_sessions()
            self.wake()
            self._notify('delete')
            return {'deleted': True}
        raise ValueError('Unknown automation operation')
