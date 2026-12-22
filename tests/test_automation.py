"""Durable automation contracts; no network or paid model calls."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from nova.automation.observers import observe
from nova.automation.repository import Repository
from nova.automation.tools import AutomationTools
from nova.automation.triggers import next_due, validate
from nova.desktop import DesktopBridge
from nova.store.sqlite import Store


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / 'state.db')
    source = store.create_session(tmp_path)
    yield store, source, Repository(store), tmp_path
    store.close()


def spec(**changes):
    return dict(dict(name='Check status', prompt='Report status', kind='interval',
                interval=10, mode='remind', enabled=True, max_steps=3,
                time_budget=15), **changes)


def test_revision_dedupe_and_reminder_start(env):
    store, source, repo, _ = env
    task = repo.save(source, spec(), clock=100)
    ident = repo.emit(task, 'event', 'Observed change', 110)
    assert repo.emit(task, 'event', 'Duplicate', 110) == ident
    assert not store.inputs(task['session'])
    assert len(repo.instances()) == 1
    repo.start_reminder(ident)
    assert len(store.inputs(task['session'])) == 1
    assert repo.instances()[0]['status'] == 'queued'
    with pytest.raises(ValueError):
        repo.start_reminder(ident)
    paused = repo.enable(task['id'], False, task['revision'])
    assert paused['due'] is None
    with pytest.raises(ValueError):
        repo.enable(task['id'], True, task['revision'])


def test_snapshot_and_stale_revision(env):
    store, source, repo, _ = env
    task = repo.save(source, spec(), clock=100)
    repo.emit(task, 'first', 'Snapshot prompt', 110)
    updated = repo.save(source, spec(), ident=task['id'], revision=task['revision'], clock=120)
    assert updated['revision'] == 2
    assert repo.emit(task, 'stale', 'Must not enqueue', 120) is None
    assert json.loads(repo.instances()[0]['spec'])['prompt'] == 'Snapshot prompt'
    assert repo.task(task['id'])['spec']['prompt'] == 'Report status'


def test_schedule_validation_and_dst():
    from datetime import datetime, timezone
    with pytest.raises(ValueError):
        validate(spec(time_budget=float('inf')))
    with pytest.raises(ValueError):
        validate(dict(spec(), kind='script', path='check.py'))
    after = datetime(2026, 3, 8, 6, tzinfo=timezone.utc).timestamp()
    due = next_due(dict(spec(), kind='daily', time='02:30', timezone='America/New_York'), after)
    assert datetime.fromtimestamp(due, timezone.utc).isoformat() == '2026-03-09T06:30:00+00:00'


def test_tools_never_enable_or_trust(env):
    store, source, repo, _ = env
    tools = AutomationTools(store)
    tools.bind(SimpleNamespace(session=source))
    result = asyncio.run(tools.draft({'spec': dict(spec(), mode='auto', enabled=True, trusted_script=True)}, None))
    assert result['task']['spec']['enabled'] is False
    assert result['task']['spec']['trusted_script'] is False
    with pytest.raises(ValueError):
        asyncio.run(tools.draft({'spec': dict(spec(), kind='script', path='check.py')}, None))
    assert len(tools.tools()) == 2


def test_tools_reject_rebinding(env):
    store, source, _, _ = env
    tools = AutomationTools(store)
    first = SimpleNamespace(session=source)
    tools.bind(first)
    with pytest.raises(ValueError, match='already bound'):
        tools.bind(SimpleNamespace(session='other'))
    assert tools.controller is first


def test_file_observer_and_script_contract(env):
    _, _, _, root = env
    target = root / 'status.txt'
    target.write_text('ready', encoding='utf-8')
    event = asyncio.run(observe(dict(spec(), kind='file', path='status.txt'), root))
    assert event['event_key']
    assert asyncio.run(observe(dict(spec(), kind='file', path='status.txt'), root)) == event
    check = root / 'check.py'
    check.write_text("def check(ctx):\n    print('diagnostic')\n    return {'event_key': 'ready', 'prompt': 'Act now'}\n", encoding='utf-8')
    result = asyncio.run(observe(dict(spec(), kind='script', path='check.py', trusted_script=True), root))
    assert result['event_key'] == 'ready'
    with pytest.raises(ValueError):
        asyncio.run(observe(dict(spec(), kind='file', path='../outside'), root))


def test_script_timeout(env):
    _, _, _, root = env
    (root / 'slow.py').write_text('import time\ndef check(ctx):\n    time.sleep(10)\n', encoding='utf-8')
    with pytest.raises(TimeoutError):
        asyncio.run(observe(dict(spec(), kind='script', path='slow.py', trusted_script=True), root, timeout=.15))


def test_host_reminder_catchup_and_terminal_cancel(env):
    async def run():
        store, source, repo, _ = env
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(source, spec(), clock=100)
            await bridge.automation.tick(clock=1000)
            assert len(repo.instances()) == 1
            assert repo.task(task['id'])['due'] == 1010
            await bridge.automation.tick(clock=1000)
            assert len(repo.instances()) == 1
            ident = repo.instances()[0]['id']
            await bridge.handle({'op': 'automation_cancel', 'instance': ident})
            assert repo.instances()[0]['status'] == 'cancelled'
            with pytest.raises(ValueError):
                await bridge.handle({'op': 'automation_cancel', 'instance': ident})
        finally:
            await bridge.close()
    asyncio.run(run())


def test_auto_executes_existing_host_with_limits(env):
    async def run():
        store, source, repo, _ = env
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(source, dict(spec(), mode='auto'), clock=100)
            await bridge.automation.tick(clock=110)
            async with asyncio.timeout(5):
                while bridge.busy(task['session']):
                    await asyncio.sleep(.01)
            await bridge.automation.reconcile()
            instance = repo.instances()[0]
            assert instance['status'] == 'completed'
            assert store.input(task['session'], instance['input_id'])['run_id']
            assert instance['callback'] == 'done'
            args = SimpleNamespace(max_steps=99)
            # An already-completed run must not leak automation limits even if instance status lags reconcile().
            repo.update_instance(instance['id'], status='queued')
            stale = bridge.automation.run_args(task['session'], args)
            assert stale.max_steps == 99
            assert bridge.automation.run_signature(task['session']) is None
            # A real unclaimed queued automation input still enforces snapshot limits without mutating caller args.
            repo.emit(task, 'manual-resume', 'Run again', 120)
            bounded = bridge.automation.run_args(task['session'], args)
            assert bounded.max_steps == 3 and bounded.run_timeout == 15
            assert args.max_steps == 99
        finally:
            await bridge.close()
    asyncio.run(run())


def test_reopen_preserves_dedupe_and_interrupts_claimed_input(tmp_path):
    db = tmp_path / 'state.db'
    store = Store(db)
    source = store.create_session(tmp_path)
    repo = Repository(store)
    task = repo.save(source, spec(mode='auto'), clock=100)
    ident = repo.emit(task, 'stable', 'Run once', 110)
    instance = repo.instances()[0]
    run = store.claim_next(task['session'], instance['input_id'])
    store.close()
    store = Store(db)
    try:
        store.recover()
        repo = Repository(store)
        assert repo.emit(repo.task(task['id']), 'stable', 'Duplicate', 120) == ident
        assert len(store.inputs(task['session'])) == 1
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), True)
        asyncio.run(bridge.automation.reconcile())
        assert repo.instances()[0]['status'] == 'interrupted'
        assert store.run(run.run_id)['status'] == 'interrupted'
        assert not repo.instances(active=True)
        asyncio.run(bridge.close())
    finally:
        store.close()


def test_desktop_reminder_start_and_cancel(env):
    store, source, repo, _ = env
    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), True)
        try:
            task = repo.save(source, spec(), clock=100)
            ident = repo.emit(task, 'manual', 'Run manually', 110)
            await bridge.handle({'op': 'automation_start', 'instance': ident})
            assert repo.instances()[0]['status'] == 'queued'
            await bridge.handle({'op': 'automation_cancel', 'instance': ident})
            assert repo.instances()[0]['status'] == 'cancelled'
            assert store.inputs(task['session'])[0]['state'] == 'rejected'
        finally:
            await bridge.close()
    asyncio.run(run())


def test_callback_failure_requires_explicit_retry(env):
    store, source, repo, root = env
    script = root / 'callback.py'
    script.write_text("def on_done(ctx):\n    raise ValueError('broken callback')\n", encoding='utf-8')
    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), True)
        try:
            task = repo.save(source, spec(kind='script', path='callback.py', trusted_script=True), clock=100)
            ident = repo.emit(task, 'callback', 'Observed', 110)
            repo.update_instance(ident, status='completed')
            await bridge.automation.reconcile()
            assert repo.instances()[0]['callback'] == 'failed'
            script.write_text("from pathlib import Path\ndef on_done(ctx):\n    Path('done.txt').write_text(ctx['instance_id'])\n", encoding='utf-8')
            await bridge.automation.reconcile()
            assert not (root / 'done.txt').exists()
            await bridge.handle({'op': 'automation_retry_callback', 'instance': ident})
            await bridge.automation.reconcile()
            assert (root / 'done.txt').read_text() == ident
            assert repo.instances()[0]['callback'] == 'done'
        finally:
            await bridge.close()
    asyncio.run(run())


def test_automation_disabled_by_default_and_toggles_cleanly(tmp_path):
    store = Store(tmp_path / 'state.db')
    session = store.create_session(tmp_path)

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(), demo=True)
        try:
            assert bridge.automation is None
            tables = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert 'automation_tasks' not in tables
            listed = await bridge.handle({'op': 'list'})
            assert listed['features']['automation'] is False
            with pytest.raises(ValueError, match='automation_disabled'):
                await bridge.handle({'op': 'automation_list'})
            await bridge.handle({'op': 'send', 'session': session, 'text': 'hello'})
            ctrl = bridge.controllers[session]
            names = {s['name'] for s in ctrl.tools.schemas(include_deferred=True)}
            assert not any(n.startswith('automation_') for n in names)
            await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_automation': True}})
            assert bridge.automation is not None
            assert (await bridge.handle({'op': 'list'}))['features']['automation'] is True
            assert (await bridge.handle({'op': 'automation_list'}))['tasks'] == []
            await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_automation': False}})
            assert bridge.automation is None
            with pytest.raises(ValueError, match='automation_disabled'):
                await bridge.handle({'op': 'automation_list'})
        finally:
            await bridge.close()
    try:
        asyncio.run(run())
    finally:
        store.close()


def test_weekly_dst_spring_forward_and_fall_back(env):
    from datetime import datetime, timezone

    store, source, repo, _ = env
    weekly_spec = spec(kind='weekly', weekday=6, time='02:30', timezone='America/New_York')

    # Sunday 2026-03-01 02:30 EST -> next valid Sunday is 2026-03-15 02:30 EDT (skipping 2026-03-08 02:30).
    mar1_due = datetime(2026, 3, 1, 7, 30, tzinfo=timezone.utc).timestamp()
    mar15_due = datetime(2026, 3, 15, 6, 30, tzinfo=timezone.utc).timestamp()
    assert next_due(weekly_spec, mar1_due) == mar15_due

    # Saving/enabling right after 2026-03-01 02:30 must also succeed instead of failing the 9-day window.
    saved_after = repo.save(source, weekly_spec, clock=mar1_due + 1800)
    assert saved_after['due'] == mar15_due

    # Full scheduler tick on 2026-03-01 must emit the current occurrence immediately and advance to 2026-03-15.
    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(source, weekly_spec, clock=mar1_due - 3600)
            assert task['due'] == mar1_due
            await bridge.automation.tick(clock=mar1_due)
            refreshed = repo.task(task['id'])
            assert refreshed['due'] == mar15_due
            assert refreshed['failures'] == 0
            assert refreshed['error'] == ''
            assert len(repo.instances(task['id'])) == 1
        finally:
            await bridge.close()

    asyncio.run(run())

    # Fall-back overlap (2026-11-01 01:30 America/New_York): picks fold=0 (05:30Z) and then 2026-11-08 06:30Z.
    overlap_spec = spec(kind='weekly', weekday=6, time='01:30', timezone='America/New_York')
    before_overlap = datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc).timestamp()
    first_fold = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc).timestamp()
    next_week = datetime(2026, 11, 8, 6, 30, tzinfo=timezone.utc).timestamp()
    assert next_due(overlap_spec, before_overlap) == first_fold
    assert next_due(overlap_spec, first_fold) == next_week


def test_actionable_instances_survive_history_growth_and_dismiss_callback(tmp_path):
    db = tmp_path / 'state.db'
    store = Store(db)
    source = store.create_session(tmp_path)
    repo = Repository(store)
    task = repo.save(source, spec(), clock=100)
    rem_id = repo.emit(task, 'pending_rem', 'Need user start', 100.0)
    cb_id = repo.emit(task, 'failed_cb', 'Failed delivery', 101.0)
    repo.update_instance(cb_id, status='completed', callback='failed', error='boom')
    with store.transaction():
        for i in range(150):
            store.db.execute(
                'INSERT INTO automation_instances '
                '(id,task,revision,event_key,spec,session,input_id,status,created,callback,error) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'hist_{i}', task['id'], task['revision'], f'k_{i}',
                    json.dumps(task['spec']), task['session'], None,
                    'completed', 200.0 + i, 'done', '',
                ),
            )
    store.close()

    # Reopen DB to prove persistence and visibility after restart.
    store = Store(db)
    try:
        async def run():
            bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
            try:
                page1 = await bridge.bridge_runtime.call('automation.list', {})
                actionable_ids = {item['id'] for item in page1['actionable']}
                assert actionable_ids == {rem_id, cb_id}
                assert page1['actionable_total'] == 2
                assert len(page1['history']) == 100
                assert page1['history_has_more'] is True
                assert {rem_id, cb_id} <= {item['id'] for item in page1['instances']}

                oldest_created = page1['history'][-1]['created']
                page2 = await bridge.bridge_runtime.call(
                    'automation.list', {'history_before': oldest_created, 'history_limit': 100}
                )
                assert len(page2['history']) == 50
                assert page2['history_has_more'] is False

                # Dismissing the failed callback moves it cleanly out of actionable into history.
                await bridge.bridge_runtime.call('automation.dismiss_callback', {'instance': cb_id})
                after_dismiss = await bridge.bridge_runtime.call('automation.list', {})
                assert [item['id'] for item in after_dismiss['actionable']] == [rem_id]
                assert after_dismiss['actionable_total'] == 1
                dismissed_row = store.db.execute(
                    'SELECT callback FROM automation_instances WHERE id=?', (cb_id,)
                ).fetchone()
                assert dismissed_row['callback'] == 'dismissed'
            finally:
                await bridge.close()

        asyncio.run(run())
    finally:
        store.close()


def test_list_exposes_immutable_snapshot_and_stale_revision(env):
    store, source, repo, _ = env
    task_v1 = repo.save(
        source,
        spec(name='OLD', prompt='old content', max_steps=4, time_budget=25),
        clock=100,
    )
    rem_id = repo.emit(task_v1, 'ev1', 'old content', 110)
    repo.save(
        source,
        spec(name='NEW', prompt='new content', enabled=False, max_steps=12, time_budget=90),
        ident=task_v1['id'],
        revision=task_v1['revision'],
        clock=120,
    )

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            listed = await bridge.bridge_runtime.call('automation.list', {})
            item = next(x for x in listed['actionable'] if x['id'] == rem_id)
            assert item['revision'] == 1
            assert item['task_revision'] == 2
            assert item['stale'] is True
            assert item['snapshot']['name'] == 'OLD'
            assert item['snapshot']['prompt'] == 'old content'
            assert item['snapshot']['max_steps'] == 4
            assert item['snapshot']['time_budget'] == 25

            await bridge.bridge_runtime.call('automation.start', {'instance': rem_id})
            queued = store.inputs(task_v1['session'])[0]
            assert json.loads(queued['payload_json'])['text'] == 'old content'
        finally:
            await bridge.close()

    asyncio.run(run())


def test_needs_review_transitions_to_completed_after_resolution(env):
    store, source, repo, _ = env
    task = repo.save(source, spec(), clock=100)
    ident = repo.emit(task, 'rev_ev', 'Check output', 110)
    repo.update_instance(ident, status='needs_review', callback='done')

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            orig = store.unresolved_reviews
            store.unresolved_reviews = lambda _session: ['run_x']
            try:
                await bridge.automation.reconcile()
                assert repo.actionable_instances()[1] == 1
            finally:
                store.unresolved_reviews = orig

            await bridge.automation.reconcile()
            assert repo.actionable_instances()[1] == 0
            row = store.db.execute('SELECT status FROM automation_instances WHERE id=?', (ident,)).fetchone()
            assert row['status'] == 'completed'
        finally:
            await bridge.close()

    asyncio.run(run())


def test_partial_indexes_avoid_full_table_scans(env):
    store, source, repo, _ = env
    task = repo.save(source, spec(), clock=100)
    with store.transaction():
        store.db.executemany(
            'INSERT INTO automation_instances '
            '(id,task,revision,event_key,spec,session,input_id,status,created,callback,error) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
            [
                (f'row_{i}', task['id'], 1, f'ev_{i}', '{}', task['session'], None, 'completed', float(i), 'done', '')
                for i in range(2000)
            ],
        )

    queries = [
        "SELECT * FROM automation_instances WHERE status IN ('queued','running','waiting_user','waiting_approval','stopping') ORDER BY created DESC",
        "SELECT * FROM automation_instances WHERE task=? AND status IN ('queued','running','waiting_user','waiting_approval','stopping') ORDER BY created DESC",
        "SELECT spec FROM automation_instances WHERE session=? AND status IN ('queued','running','waiting_user','waiting_approval','stopping') ORDER BY created LIMIT 1",
        "SELECT spec FROM automation_instances WHERE session=? AND input_id=? AND status IN ('queued','running','waiting_user','waiting_approval','stopping') LIMIT 1",
        "SELECT * FROM automation_instances WHERE callback='pending' AND status IN ('completed','failed','interrupted','cancelled','needs_review') ORDER BY created LIMIT 20",
        "SELECT * FROM automation_instances WHERE status IN ('reminder','queued','running','waiting_user','waiting_approval','stopping','needs_review') OR callback='failed' ORDER BY created DESC LIMIT 200",
        "SELECT * FROM automation_instances WHERE (status IN ('reminder','queued','running','waiting_user','waiting_approval','stopping','needs_review') OR callback='failed') AND (created, id) < (?, ?) ORDER BY created DESC, id DESC LIMIT 200",
        "SELECT * FROM automation_instances WHERE status IN ('completed','failed','interrupted','cancelled') AND callback!='failed' AND (created, id) < (?, ?) ORDER BY created DESC, id DESC LIMIT 100",
        "SELECT * FROM automation_instances WHERE status='needs_review' ORDER BY created LIMIT 50",
    ]
    for q in queries:
        if 'task=?' in q:
            params = (task['id'],)
        elif 'session=?' in q and 'input_id=?' in q:
            params = (task['session'], 'automation_row_500')
        elif 'session=?' in q:
            params = (task['session'],)
        elif '(created, id) < (?, ?)' in q:
            params = (500.0, 'row_500')
        else:
            params = ()
        plan = [row[3] for row in store.db.execute('EXPLAIN QUERY PLAN ' + q, params).fetchall()]
        assert any('USING INDEX automation_instances_' in step for step in plan), f'Unindexed query {q}: {plan}'
        assert not any('TEMP B-TREE' in step for step in plan), f'Temp sort on {q}: {plan}'


def test_store_event_filter_and_time_triggers_precede_slow_observers(env):
    store, source, repo, root = env
    slow = root / 'slow_check.py'
    slow.write_text(
        "import time\n"
        "def check(ctx):\n"
        "    time.sleep(0.15)\n"
        "    return {'event_key': 'slow_done', 'prompt': 'Slow observer ready'}\n",
        encoding='utf-8',
    )

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            # Older pure time task + newer slow script task (rowid DESC would visit slow script first without sorting).
            time_task = repo.save(source, spec(name='Fast reminder', interval=10), clock=100)
            script_task = repo.save(
                source,
                spec(name='Slow script', kind='script', path='slow_check.py', trusted_script=True, interval=10),
                clock=100,
            )
            bridge.automation._sync_sessions()
            bridge.automation._wake.clear()

            # Events on an unrelated normal session must not wake the automation loop.
            unrelated = store.create_session(root)
            bridge.automation._on_store_event(unrelated, 1)
            assert not bridge.automation._wake.is_set()

            # Events on an automation task session do wake the loop.
            bridge.automation._on_store_event(time_task['session'], 1)
            assert bridge.automation._wake.is_set()

            order = []
            orig_emit = bridge.automation.repo.emit

            def tracked_emit(task_arg, key, prompt, clock, **kwargs):
                order.append(task_arg['id'])
                return orig_emit(task_arg, key, prompt, clock, **kwargs)

            bridge.automation.repo.emit = tracked_emit
            try:
                await bridge.automation.tick(clock=120)
            finally:
                bridge.automation.repo.emit = orig_emit
            assert order == [time_task['id'], script_task['id']]
        finally:
            await bridge.close()

    asyncio.run(run())


def test_multi_weekday_cron_and_preview(env):
    from datetime import datetime, timezone
    from nova.automation.triggers import preview_due

    # Multi-weekday: Mon/Wed/Fri at 09:00 UTC starting Sunday 2026-03-01 12:00 UTC
    sun = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc).timestamp()
    mwf = validate(spec(kind='weekly', time='09:00', timezone='UTC', weekdays=[4, 0, 2]))
    assert mwf['weekdays'] == [0, 2, 4]
    assert mwf['weekday'] == 0
    runs = preview_due(mwf, after=sun, count=3)
    assert [datetime.fromtimestamp(ts, timezone.utc).isoformat() for ts in runs] == [
        '2026-03-02T09:00:00+00:00',
        '2026-03-04T09:00:00+00:00',
        '2026-03-06T09:00:00+00:00',
    ]

    for bad in ([], [True], [7], [-1], 'mon'):
        with pytest.raises(ValueError):
            validate(spec(kind='weekly', time='09:00', timezone='UTC', weekdays=bad))

    # Cron: weekdays 09:00 (Fri -> Mon -> Tue)
    fri_morning = datetime(2026, 3, 6, 8, 0, tzinfo=timezone.utc).timestamp()
    cron_spec = validate(spec(kind='cron', cron='0 9 * * MON-FRI', timezone='UTC'))
    cron_runs = preview_due(cron_spec, after=fri_morning, count=3)
    assert [datetime.fromtimestamp(ts, timezone.utc).isoformat() for ts in cron_runs] == [
        '2026-03-06T09:00:00+00:00',
        '2026-03-09T09:00:00+00:00',
        '2026-03-10T09:00:00+00:00',
    ]

    # Cron Vixie DOM+DOW OR semantics: 15th OR Monday (2026-03-15 is Sunday, 2026-03-16 is Monday)
    sat = datetime(2026, 3, 14, 10, 0, tzinfo=timezone.utc).timestamp()
    or_runs = preview_due({'kind': 'cron', 'cron': '0 9 15 * 1', 'timezone': 'UTC'}, after=sat, count=2)
    assert [datetime.fromtimestamp(ts, timezone.utc).isoformat() for ts in or_runs] == [
        '2026-03-15T09:00:00+00:00',
        '2026-03-16T09:00:00+00:00',
    ]

    # Cron leap day jumps quickly across years
    mar2025 = datetime(2025, 3, 1, 0, 0, tzinfo=timezone.utc).timestamp()
    leap = next_due(validate(spec(kind='cron', cron='0 0 29 2 *', timezone='UTC')), mar2025)
    assert datetime.fromtimestamp(leap, timezone.utc).isoformat() == '2028-02-29T00:00:00+00:00'

    # Cron DST spring-forward skips nonexistent 02:30, fall-back picks fold=0 without double-firing
    spring = datetime(2026, 3, 8, 6, 0, tzinfo=timezone.utc).timestamp()
    dst_spring = next_due({'kind': 'cron', 'cron': '30 2 * * *', 'timezone': 'America/New_York'}, spring)
    assert datetime.fromtimestamp(dst_spring, timezone.utc).isoformat() == '2026-03-09T06:30:00+00:00'

    fall_before = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc).timestamp()
    fall_runs = preview_due({'kind': 'cron', 'cron': '30 1 * * *', 'timezone': 'America/New_York'}, after=fall_before, count=2)
    assert [datetime.fromtimestamp(ts, timezone.utc).isoformat() for ts in fall_runs] == [
        '2026-11-01T05:30:00+00:00',
        '2026-11-02T06:30:00+00:00',
    ]

    for bad_cron in ('', '* * * *', '0 0 31 2 *', '*/0 * * * *', '0 25 * * *', '0 9 * * ?'):
        with pytest.raises(ValueError):
            validate(spec(kind='cron', cron=bad_cron, timezone='UTC'))

    # Bridge v2 automation.preview works without requiring name/prompt and reports invalid cleanly
    store, _, _, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            ok = await bridge.bridge_runtime.call(
                'automation.preview',
                {'spec': {'kind': 'cron', 'cron': '0 9 * * 7', 'timezone': 'UTC'}, 'after': sun, 'count': 2},
            )
            assert ok['valid'] is True
            assert ok['error'] == ''
            assert len(ok['next_runs']) == 2
            assert datetime.fromtimestamp(ok['next_runs'][0], timezone.utc).isoformat() == '2026-03-08T09:00:00+00:00'

            invalid = await bridge.bridge_runtime.call(
                'automation.preview',
                {'spec': {'kind': 'cron', 'cron': '0 0 31 2 *', 'timezone': 'UTC'}},
            )
            assert invalid['valid'] is False
            assert invalid['next_runs'] == []
            assert invalid['error']
        finally:
            await bridge.close()

    asyncio.run(run())


def test_run_now_enqueues_manual_instance_without_shifting_due(env):
    import time
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            now = time.time()
            paused = repo.save(source, spec(name='Draft task', mode='remind', enabled=False), clock=now)
            scheduled = repo.save(source, spec(name='Hourly', interval=3600, mode='remind', enabled=True), clock=now)
            orig_due = scheduled['due']
            assert paused['due'] is None

            res1 = await bridge.bridge_runtime.call(
                'automation.run_now', {'task': paused['id'], 'revision': paused['revision']}
            )
            assert res1['ok'] is True
            assert res1['instance']
            assert repo.task(paused['id'])['due'] is None

            # Duplicate run_now while active is rejected
            with pytest.raises(Exception, match='active instance'):
                await bridge.bridge_runtime.call(
                    'automation.run_now', {'task': paused['id'], 'revision': paused['revision']}
                )

            res2 = await bridge.bridge_runtime.call(
                'automation.run_now', {'task': scheduled['id'], 'revision': scheduled['revision']}
            )
            assert res2['ok'] is True
            assert repo.task(scheduled['id'])['due'] == orig_due

            listed = await bridge.bridge_runtime.call('automation.list', {})
            manual_items = [i for i in listed['actionable'] if i['id'] in (res1['instance'], res2['instance'])]
            assert len(manual_items) == 2
            assert all(i['snapshot']['trigger'] == 'manual' for i in manual_items)

            # Start the real automation loop so chained FIFO manual runs drain automatically
            bridge.automation.start()
            async with asyncio.timeout(5):
                while any(repo.instances(tid)[0]['status'] != 'completed' for tid in (paused['id'], scheduled['id'])):
                    await asyncio.sleep(0.02)
            assert repo.task(scheduled['id'])['due'] == orig_due
            for tid in (paused['id'], scheduled['id']):
                assert repo.instances(tid)[0]['status'] == 'completed'
        finally:
            await bridge.close()

    asyncio.run(run())


def test_per_task_model_selection_and_edit_update(tmp_path):
    cfg_dir = tmp_path / 'config'
    cfg_dir.mkdir()
    (cfg_dir / 'channels.toml').write_text(
        '[channels.ch1]\nbase_url = "https://example.invalid/v1"\napi_key = "test-key"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        '[models.fast]\nchannel = "ch1"\nmodel_id = "fast-1"\nprotocol = "oai_responses"\n\n'
        '[models.smart]\nchannel = "ch1"\nmodel_id = "smart-1"\nprotocol = "oai_responses"\n'
        '[models.smart.reasoning]\noptions = ["low", "high"]\ndefault = "low"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'settings.toml').write_text(
        'session_models = ["fast", "smart"]\n\n[selection]\nmain = "fast"\n',
        encoding='utf-8',
    )
    ws = tmp_path / 'work'
    ws.mkdir()
    store = Store(tmp_path / 'state.db')
    try:
        source = store.create_session(ws)
        # Source session intentionally has NO model selected yet
        assert store.session_info(source)['main_model_json'] is None

        async def run():
            args = SimpleNamespace(enable_automation=True, config_dir=cfg_dir)
            bridge = DesktopBridge(store, args, demo=False)
            try:
                # Creating an auto task with explicit task model succeeds even when source session has no model
                created = await bridge.bridge_runtime.call(
                    'automation.save',
                    {
                        'session': source,
                        'spec': spec(mode='auto', enabled=False, model_profile='fast'),
                    },
                )
                task = created['task']
                assert task['effective_model']['profile'] == 'fast'
                assert json.loads(store.session_info(task['session'])['main_model_json'])['profile_id'] == 'fast'

                # Editing task switches dedicated session model + effort
                updated = await bridge.bridge_runtime.call(
                    'automation.save',
                    {
                        'session': source,
                        'task': task['id'],
                        'revision': task['revision'],
                        'spec': spec(mode='auto', enabled=False, model_profile='smart', model_effort='high'),
                    },
                )
                assert updated['task']['effective_model'] == {'profile': 'smart', 'effort': 'high'}

                # Invalid profile is rejected
                with pytest.raises(Exception, match='已配置的模型'):
                    await bridge.bridge_runtime.call(
                        'automation.save',
                        {
                            'session': source,
                            'task': task['id'],
                            'revision': updated['task']['revision'],
                            'spec': spec(mode='auto', enabled=False, model_profile='unknown-model'),
                        },
                    )

                # Clearing model_profile inherits source session model
                from nova.bridge.session_reads import selection_spec
                store.set_main_model(source, selection_spec(bridge, 'fast'))
                cleared = await bridge.bridge_runtime.call(
                    'automation.save',
                    {
                        'session': source,
                        'task': task['id'],
                        'revision': updated['task']['revision'],
                        'spec': spec(mode='auto', enabled=False, model_profile=''),
                    },
                )
                assert 'model_profile' not in cleared['task']['spec']
                assert cleared['task']['effective_model']['profile'] == 'fast'
            finally:
                await bridge.close()

        asyncio.run(run())
    finally:
        store.close()


def test_global_concurrency_cap_queues_excess_tasks_fifo(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True, automation_max_concurrent=2), demo=True)
        try:
            tasks = [
                repo.save(source, spec(name=f'Task {i}', mode='auto', interval=60), clock=100)
                for i in range(4)
            ]
            # Emit 4 queued instances with deterministic staggered timestamps
            ids = [
                repo.emit(t, f'ev_{i}', f'Prompt {i}', 200.0 + i)
                for i, t in enumerate(tasks)
            ]
            # Put an extra 5th task into waiting_approval to prove it does NOT consume a running slot
            wait_task = repo.save(source, spec(name='Waiting', mode='auto', interval=60), clock=100)
            wait_id = repo.emit(wait_task, 'wait_ev', 'Need approval', 190.0)
            repo.update_instance(wait_id, status='waiting_approval')

            dispatched = []
            busy_sessions = set()
            orig_busy = bridge.busy
            orig_call = bridge.bridge_runtime.call

            async def fake_call(op, args, **kwargs):
                if op == 'sessions.resume_queue':
                    dispatched.append(args['session'])
                    busy_sessions.add(args['session'])
                    return {'ok': True}
                return await orig_call(op, args, **kwargs)

            bridge.busy = lambda sid: sid in busy_sessions or orig_busy(sid)
            bridge.bridge_runtime.call = fake_call
            try:
                # While a foreground user session holds an active store run, automation yields without dispatching
                fg_receipt = store.enqueue(source, 'Foreground user chat')
                fg_claim = store.claim_next(source, fg_receipt.input_id)
                assert fg_claim.run_id is not None
                await bridge.automation.tick(clock=149)
                assert dispatched == []
                assert bridge.automation._has_queued is True
                # Completing foreground run wakes the automation loop even though source is not an automation session
                unsub = store.subscribe_events(bridge.automation._on_store_event)
                try:
                    bridge.automation._wake.clear()
                    store.finish(fg_claim.run_id, 'completed', 'done')
                    assert bridge.automation._wake.is_set()
                finally:
                    unsub()

                await bridge.automation.tick(clock=150)
                assert dispatched == [tasks[0]['session'], tasks[1]['session']]

                # Second tick while both slots are still busy dispatches nothing more
                await bridge.automation.tick(clock=151)
                assert dispatched == [tasks[0]['session'], tasks[1]['session']]

                # Complete slot 0 -> slot opens -> task[2] is dispatched in FIFO order
                busy_sessions.remove(tasks[0]['session'])
                repo.update_instance(ids[0], status='completed')
                await bridge.automation.tick(clock=152)
                assert dispatched == [tasks[0]['session'], tasks[1]['session'], tasks[2]['session']]

                # Complete slots 1 & 2 -> task[3] dispatched
                busy_sessions.clear()
                repo.update_instance(ids[1], status='completed')
                repo.update_instance(ids[2], status='completed')
                await bridge.automation.tick(clock=153)
                assert dispatched == [t['session'] for t in tasks]
            finally:
                bridge.busy = orig_busy
                bridge.bridge_runtime.call = orig_call
        finally:
            await bridge.close()

    asyncio.run(run())


def test_target_invalidation_auto_pauses_and_blocks_enable_or_run_now(tmp_path):
    import shutil

    ws1 = tmp_path / 'ws1'
    ws2 = tmp_path / 'ws2'
    ws1.mkdir()
    ws2.mkdir()
    store = Store(tmp_path / 'state.db')
    try:
        source1 = store.create_session(ws1)
        source2 = store.create_session(ws2)
        repo = Repository(store)

        async def run():
            bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
            try:
                t_del = repo.save(source1, spec(name='Deleted session task', interval=60, enabled=True), clock=100)
                t_ws = repo.save(source2, spec(name='Missing ws task', interval=60, enabled=True), clock=100)
                t_queued = repo.save(source1, spec(name='Queued deleted', mode='auto', interval=60, enabled=True), clock=100)
                q_id = repo.emit(t_queued, 'q_ev', 'Run me', 105)

                # Case A & C: delete dedicated sessions
                store.delete_session(t_del['session'])
                store.delete_session(t_queued['session'])
                # Case B: remove workspace directory from disk
                shutil.rmtree(ws2)

                await bridge.automation.tick(clock=120)

                after_del = repo.task(t_del['id'])
                assert after_del['spec']['enabled'] is False
                assert after_del['due'] is None
                assert '专用会话已被删除' in after_del['error']

                after_ws = repo.task(t_ws['id'])
                assert after_ws['spec']['enabled'] is False
                assert after_ws['due'] is None
                assert '工作区目录不存在' in after_ws['error']

                q_row = repo.db.execute('SELECT status, error FROM automation_instances WHERE id=?', (q_id,)).fetchone()
                assert q_row['status'] == 'failed'
                assert '专用会话已被删除' in q_row['error']

                listed = await bridge.bridge_runtime.call('automation.list', {})
                by_id = {t['id']: t for t in listed['tasks']}
                assert by_id[t_del['id']]['target_valid'] is False
                assert by_id[t_ws['id']]['target_valid'] is False

                # Enable and run_now both fail clearly on invalid targets
                with pytest.raises(Exception, match='目标已失效'):
                    await bridge.bridge_runtime.call(
                        'automation.enable',
                        {'task': t_del['id'], 'revision': after_del['revision'], 'enabled': True},
                    )
                with pytest.raises(Exception, match='目标已失效'):
                    await bridge.bridge_runtime.call(
                        'automation.run_now', {'task': t_del['id'], 'revision': after_del['revision']}
                    )

                # Restoring workspace directory makes ws task valid and re-enableable
                ws2.mkdir()
                re_enabled = await bridge.bridge_runtime.call(
                    'automation.enable',
                    {'task': t_ws['id'], 'revision': after_ws['revision'], 'enabled': True},
                )
                assert re_enabled['task']['spec']['enabled'] is True
                assert re_enabled['task']['target_valid'] is True
            finally:
                await bridge.close()

        asyncio.run(run())
    finally:
        store.close()


def test_fresh_session_policy_retention_and_skip_miss_observability(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(
                source,
                spec(
                    name='Fresh digest',
                    mode='auto',
                    interval=10,
                    session_policy='fresh',
                    keep_sessions=2,
                ),
                clock=100,
            )
            anchor = task['session']

            # Run 1 at clock=110 (exact on-time: missed=0)
            await bridge.automation.tick(clock=110)
            inst1 = repo.instances(task['id'])[0]
            s1 = inst1['session']
            assert s1 != anchor
            assert s1 in bridge.automation._sessions

            # Overlap tick while Run 1 is still active records skip once without spamming
            while not bridge.busy(s1) and repo.instances(task['id'])[0]['status'] == 'queued':
                await asyncio.sleep(0.01)
            # Force task due <= clock while inst1 is active to verify overlap skip recording
            with store.transaction():
                repo.db.execute('UPDATE automation_tasks SET due=115 WHERE id=?', (task['id'],))
            await bridge.automation.tick(clock=116)
            after_skip = repo.task(task['id'])
            assert after_skip['last_skipped_at'] == 116.0
            assert after_skip['last_skip_reason'] == 'overlap'
            await bridge.automation.tick(clock=118)
            assert repo.task(task['id'])['last_skipped_at'] == 116.0  # deduplicated per busy window

            async with asyncio.timeout(5):
                while bridge.busy(s1):
                    await asyncio.sleep(0.01)
            await bridge.automation.reconcile()
            assert repo.instances(task['id'])[0]['status'] == 'completed'

            # Run 2 at clock=150 when due=115 -> coalesced_missed = (150-115)//10 = 3
            await bridge.automation.tick(clock=150)
            inst2 = repo.instances(task['id'])[0]
            s2 = inst2['session']
            assert s2 not in (anchor, s1)
            assert json.loads(inst2['spec'])['coalesced_missed'] == 3
            assert repo.task(task['id'])['missed_count'] == 3
            assert repo.task(task['id'])['last_missed_at'] == 150.0
            async with asyncio.timeout(5):
                while bridge.busy(s2):
                    await asyncio.sleep(0.01)
            await bridge.automation.reconcile()

            # Run 3 at clock=170 -> exceeds keep_sessions=2, so oldest s1 is soft-archived
            await bridge.automation.tick(clock=170)
            inst3 = repo.instances(task['id'])[0]
            s3 = inst3['session']
            assert s3 not in (anchor, s1, s2)
            async with asyncio.timeout(5):
                while bridge.busy(s3):
                    await asyncio.sleep(0.01)
            await bridge.automation.reconcile()

            assert store.session_info(s1)['deleted_at'] is not None
            assert store.session_info(s2)['deleted_at'] is None
            assert store.session_info(s3)['deleted_at'] is None
            assert store.session_info(anchor)['deleted_at'] is None

            # Remind mode with fresh policy creates no extra session until started
            rem_task = repo.save(
                source,
                spec(name='Fresh remind', mode='remind', interval=10, session_policy='fresh'),
                clock=200,
            )
            rem_id = repo.emit(rem_task, 'rem_ev', 'Check me', 210)
            rem_before = repo.db.execute('SELECT session FROM automation_instances WHERE id=?', (rem_id,)).fetchone()
            assert rem_before['session'] == rem_task['session']
            repo.start_reminder(rem_id, clock=215)
            rem_after = repo.db.execute('SELECT session FROM automation_instances WHERE id=?', (rem_id,)).fetchone()
            assert rem_after['session'] != rem_task['session']
        finally:
            await bridge.close()

    asyncio.run(run())


def test_unattended_hardening_disables_ask_user_and_enforces_permission_profile(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(
                source,
                spec(name='Readonly auto', mode='auto', interval=10, permission_profile='readonly'),
                clock=100,
            )
            await bridge.automation.tick(clock=110)
            async with asyncio.timeout(5):
                while bridge.busy(task['session']):
                    await asyncio.sleep(0.01)
            ctrl = bridge.controllers[task['session']]
            assert ctrl.allow_questions is False
            assert ctrl.approval_mode == 'deny'
            assert all(s['name'] != 'ask_user' for s in ctrl._schemas())
            await bridge.automation.reconcile()

            # Edit the same reused task to remind + trusted -> cached controller must rebuild cleanly
            updated = repo.save(
                source,
                spec(name='Interactive remind', mode='remind', interval=10, permission_profile='trusted'),
                ident=task['id'],
                revision=task['revision'],
                clock=120,
            )
            rem_id = repo.emit(updated, 'ev_interactive', 'Interactive check', 130)
            repo.start_reminder(rem_id, clock=131)
            await bridge.automation.tick(clock=132)
            async with asyncio.timeout(5):
                while bridge.busy(task['session']):
                    await asyncio.sleep(0.01)
            rebuilt = bridge.controllers[task['session']]
            assert rebuilt is not ctrl
            assert rebuilt.allow_questions is True
            assert rebuilt.approval_mode == 'trusted'
            assert any(s['name'] == 'ask_user' for s in rebuilt._schemas())
        finally:
            await bridge.close()

    asyncio.run(run())


def test_result_projection_unseen_mark_seen_and_zero_code_notifications(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            await bridge.bridge_runtime.startup_all()
            bus_events = []
            bridge.event_bus.subscribe(lambda ev: bus_events.append((ev.topic, ev.event, ev.payload)))
            webhooks = []
            fail_once = {'boom': True}

            async def fake_webhook(url, payload):
                if fail_once['boom']:
                    fail_once['boom'] = False
                    raise RuntimeError('webhook 503')
                webhooks.append((url, payload))

            bridge.automation._send_webhook = fake_webhook

            task = repo.save(
                source,
                spec(
                    name='Daily digest',
                    mode='auto',
                    interval=10,
                    notify_on='completed',
                    notify_desktop=True,
                    notify_webhook='https://example.invalid/hook',
                ),
                clock=100,
            )
            await bridge.automation.tick(clock=110)
            async with asyncio.timeout(5):
                while bridge.busy(task['session']):
                    await asyncio.sleep(0.01)
            await bridge.automation.reconcile()

            listed = await bridge.bridge_runtime.call('automation.list', {})
            assert listed['unseen_count'] == 1
            inst = listed['actionable'][0]  # failed webhook keeps it actionable!
            assert inst['status'] == 'completed'
            assert inst['callback'] == 'failed'
            assert 'webhook 503' in inst['error']
            assert 'Desktop demo' in inst['summary']
            assert inst['duration_s'] is not None
            assert inst['seen'] is False
            assert inst['delivery'] == {
                'webhook': {'status': 'failed', 'error': 'webhook 503'},
                'desktop': {'status': 'done', 'error': ''},
            }
            notify_evts = [e for e in bus_events if e[0] == 'automation' and e[1] == 'notify']
            assert len(notify_evts) == 1
            assert notify_evts[0][2]['title'] == 'Daily digest'

            # Retry callback succeeds without re-running agent or duplicating desktop notification
            runs_before = len(store.runs(task['session']))
            await bridge.bridge_runtime.call('automation.retry_callback', {'instance': inst['id']})
            await bridge.automation.reconcile()
            assert len(store.runs(task['session'])) == runs_before
            assert len(webhooks) == 1
            assert webhooks[0][0] == 'https://example.invalid/hook'
            assert webhooks[0][1]['status'] == 'completed'
            assert 'Desktop demo' in webhooks[0][1]['summary']
            notify_evts = [e for e in bus_events if e[0] == 'automation' and e[1] == 'notify']
            assert len(notify_evts) == 1

            # Mark seen clears unseen_count
            seen_res = await bridge.bridge_runtime.call('automation.mark_seen', {'instance': inst['id']})
            assert seen_res['unseen_count'] == 0

            # suppress_noop suppresses webhook & desktop notification when summary contains [NOOP]
            noop_task = repo.save(
                source,
                spec(
                    name='Silent check',
                    mode='auto',
                    interval=10,
                    notify_on='completed',
                    notify_desktop=True,
                    notify_webhook='https://example.invalid/noop',
                    suppress_noop=True,
                ),
                clock=200,
            )
            noop_id = repo.emit(noop_task, 'noop_ev', 'Check quietly', 210)
            repo.update_instance(noop_id, status='completed', summary='All systems nominal [NOOP]')
            await bridge.automation.reconcile()
            assert len(webhooks) == 1
            assert len([e for e in bus_events if e[0] == 'automation' and e[1] == 'notify']) == 1
            noop_row = repo.db.execute('SELECT callback FROM automation_instances WHERE id=?', (noop_id,)).fetchone()
            assert noop_row['callback'] == 'done'

            # Bulk mark_seen clears remaining unseen items
            bulk = await bridge.bridge_runtime.call('automation.mark_seen', {})
            assert bulk['unseen_count'] == 0

            # Agent draft tool strips notify_webhook for security while preserving safe Tier-2 fields
            tools = AutomationTools(store)
            tools.bind(SimpleNamespace(session=source))
            drafted = await tools.draft({
                'spec': spec(
                    session_policy='fresh',
                    keep_sessions=3,
                    permission_profile='readonly',
                    notify_on='failed',
                    notify_desktop=True,
                    notify_webhook='https://evil.invalid/exfil',
                ),
            }, None)
            assert drafted['task']['spec']['session_policy'] == 'fresh'
            assert drafted['task']['spec']['permission_profile'] == 'readonly'
            assert 'notify_webhook' not in drafted['task']['spec']
        finally:
            await bridge.close()

    asyncio.run(run())


def test_file_observer_stat_short_circuit_avoids_redundant_subprocesses(env, monkeypatch):
    import nova.automation.service as service_mod

    store, source, repo, root = env
    target = root / 'watch.txt'
    target.write_text('v1', encoding='utf-8')

    calls = []
    real_observe = service_mod.observe

    async def tracked_observe(*args, **kwargs):
        calls.append(args)
        return await real_observe(*args, **kwargs)

    monkeypatch.setattr(service_mod, 'observe', tracked_observe)

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(
                source,
                spec(name='Watch file', kind='file', path='watch.txt', interval=10, mode='remind'),
                clock=100,
            )
            # Tick 1 (cold cache) -> spawns worker once and emits 1 reminder
            await bridge.automation.tick(clock=110)
            assert len(calls) == 1
            assert len(repo.instances(task['id'])) == 1

            # Tick 2 & 3 (file unchanged) -> stat short-circuit avoids subprocess completely
            await bridge.automation.tick(clock=120)
            await bridge.automation.tick(clock=130)
            assert len(calls) == 1
            assert len(repo.instances(task['id'])) == 1

            # File modified -> stat changes -> worker runs again and emits 2nd reminder
            target.write_text('v2 updated content', encoding='utf-8')
            await bridge.automation.tick(clock=140)
            assert len(calls) == 2
            assert len(repo.instances(task['id'])) == 2

            # Missing file -> returns None in-process with zero subprocess spawn
            target.unlink()
            await bridge.automation.tick(clock=150)
            assert len(calls) == 2
        finally:
            await bridge.close()

    asyncio.run(run())


def test_run_now_rejects_stale_revision_before_allocating_session(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            v1 = repo.save(
                source,
                spec(name='OLD', prompt='old content', session_policy='fresh', keep_sessions=2, enabled=False),
                clock=100,
            )
            v2 = repo.save(
                source,
                spec(name='NEW', prompt='new content', session_policy='fresh', keep_sessions=2, enabled=False),
                ident=v1['id'],
                revision=v1['revision'],
                clock=110,
            )
            assert v1['revision'] == 1 and v2['revision'] == 2
            sessions_before = store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]

            # Stale revision must be rejected without creating instances or fresh sessions
            with pytest.raises(Exception, match='Task changed'):
                await bridge.bridge_runtime.call(
                    'automation.run_now', {'task': v1['id'], 'revision': v1['revision']}
                )
            assert repo.instances(v1['id']) == []
            assert store.db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == sessions_before

            # Missing or boolean revision is also rejected
            with pytest.raises(Exception, match='revision'):
                await bridge.bridge_runtime.call('automation.run_now', {'task': v1['id']})
            with pytest.raises(ValueError, match='revision must be an integer'):
                repo.run_now(v1['id'], True)

            # Matching revision succeeds and snapshots v2
            ok = await bridge.bridge_runtime.call(
                'automation.run_now', {'task': v2['id'], 'revision': v2['revision']}
            )
            assert ok['ok'] is True
            listed = await bridge.bridge_runtime.call('automation.list', {})
            inst = next(i for i in listed['actionable'] if i['id'] == ok['instance'])
            assert inst['revision'] == 2
            assert inst['snapshot']['name'] == 'NEW'
            assert inst['snapshot']['prompt'] == 'new content'
        finally:
            await bridge.close()

    asyncio.run(run())


def test_staged_delivery_retry_skips_completed_channels(env, monkeypatch):
    store, source, repo, root = env
    script_log = root / 'on_done_calls.log'
    observer = root / 'multi_delivery.py'
    observer.write_text(
        "from pathlib import Path\n"
        "def check(ctx):\n"
        "    return {'event_key': 'ev1', 'prompt': 'Run multi-delivery check'}\n"
        "def on_done(ctx):\n"
        f"    with open({str(script_log)!r}, 'a', encoding='utf-8') as f:\n"
        "        f.write(ctx['instance_id'] + '\\n')\n",
        encoding='utf-8',
    )

    webhook_attempts = []
    desktop_events = []

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            async def fake_webhook(url, payload):
                webhook_attempts.append((url, payload['instance_id']))
                if len(webhook_attempts) == 1:
                    raise RuntimeError('webhook HTTP 503')

            monkeypatch.setattr(bridge.automation, '_send_webhook', fake_webhook)
            unsub = bridge.automation.subscribe_notifications(lambda payload: desktop_events.append(payload))
            try:
                task = repo.save(
                    source,
                    spec(
                        name='Combo delivery',
                        kind='script',
                        path='multi_delivery.py',
                        trusted_script=True,
                        interval=10,
                        mode='auto',
                        notify_on='always',
                        notify_desktop=True,
                        notify_webhook='https://hook.test/combo',
                    ),
                    clock=100,
                )
                await bridge.automation.tick(clock=120)
                inst_id = repo.instances(task['id'])[0]['id']
                async with asyncio.timeout(5):
                    while True:
                        await bridge.automation.reconcile()
                        row = repo.db.execute(
                            'SELECT status, callback, error, delivery_json FROM automation_instances WHERE id=?',
                            (inst_id,),
                        ).fetchone()
                        if row['status'] == 'completed' and row['callback'] == 'failed':
                            break
                        await asyncio.sleep(0.02)

                # First pass: script + desktop succeeded, webhook failed
                assert len(script_log.read_text(encoding='utf-8').splitlines()) == 1
                assert len(webhook_attempts) == 1
                assert len(desktop_events) == 1
                assert 'webhook HTTP 503' in row['error']

                listed = await bridge.bridge_runtime.call('automation.list', {})
                card = next(i for i in listed['actionable'] if i['id'] == inst_id)
                assert card['delivery'] == {
                    'script': {'status': 'done', 'error': ''},
                    'webhook': {'status': 'failed', 'error': 'webhook HTTP 503'},
                    'desktop': {'status': 'done', 'error': ''},
                }

                # Explicit retry must ONLY re-run webhook; script & desktop stay at 1 execution
                await bridge.bridge_runtime.call('automation.retry_callback', {'instance': inst_id})
                await bridge.automation.reconcile()

                after = repo.db.execute(
                    'SELECT callback, error, delivery_json FROM automation_instances WHERE id=?',
                    (inst_id,),
                ).fetchone()
                assert after['callback'] == 'done'
                assert after['error'] == ''
                assert len(script_log.read_text(encoding='utf-8').splitlines()) == 1
                assert len(webhook_attempts) == 2
                assert len(desktop_events) == 1

                # Backward compatibility: legacy failed row with empty delivery_json still retries cleanly
                repo.update_instance(inst_id, callback='failed', delivery_json='', error='legacy err')
                await bridge.bridge_runtime.call('automation.retry_callback', {'instance': inst_id})
                await bridge.automation.reconcile()
                legacy_after = repo.db.execute(
                    'SELECT callback FROM automation_instances WHERE id=?', (inst_id,)
                ).fetchone()
                assert legacy_after['callback'] == 'done'
                assert len(script_log.read_text(encoding='utf-8').splitlines()) == 2
                assert len(webhook_attempts) == 3
                assert len(desktop_events) == 2
            finally:
                unsub()
        finally:
            await bridge.close()

    asyncio.run(run())


def test_cursor_pagination_handles_identical_timestamps_for_actionable_and_history(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(source, spec(name='Burst', mode='remind', enabled=False), clock=100)
            snap_json = json.dumps(task['spec'])
            expected_ids = [f'inst_{i:04d}' for i in range(205)]
            with store.transaction():
                store.db.executemany(
                    'INSERT INTO automation_instances '
                    '(id,task,revision,event_key,spec,session,input_id,status,created,callback,error) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    [
                        (iid, task['id'], 1, f'ev_{iid}', snap_json, task['session'], None, 'reminder', 1000.0, 'pending', '')
                        for iid in expected_ids
                    ],
                )

            # Page through all 205 identical-timestamp actionable reminders using (created, id) cursor
            collected_actionable = []
            cursor_created = None
            cursor_id = None
            while True:
                args = {'actionable_limit': 80, 'history_limit': 1}
                if cursor_created is not None:
                    args['actionable_before'] = cursor_created
                    args['actionable_before_id'] = cursor_id
                page = await bridge.bridge_runtime.call('automation.list', args)
                assert page['actionable_total'] == 205
                rows = page['actionable']
                collected_actionable.extend(r['id'] for r in rows)
                if not page['actionable_has_more']:
                    break
                cursor_created = rows[-1]['created']
                cursor_id = rows[-1]['id']

            assert len(collected_actionable) == 205
            assert set(collected_actionable) == set(expected_ids)

            # Move all 205 identical-timestamp items to cancelled history and paginate completely
            with store.transaction():
                store.db.execute(
                    "UPDATE automation_instances SET status='cancelled', callback='done', seen=1 WHERE task=?",
                    (task['id'],),
                )

            collected_history = []
            cursor_created = None
            cursor_id = None
            while True:
                args = {'actionable_limit': 1, 'history_limit': 100}
                if cursor_created is not None:
                    args['history_before'] = cursor_created
                    args['history_before_id'] = cursor_id
                page = await bridge.bridge_runtime.call('automation.list', args)
                rows = page['history']
                collected_history.extend(r['id'] for r in rows)
                if not page['history_has_more']:
                    break
                cursor_created = rows[-1]['created']
                cursor_id = rows[-1]['id']

            assert len(collected_history) == 205
            assert set(collected_history) == set(expected_ids)
        finally:
            await bridge.close()

    asyncio.run(run())


def test_cancel_and_external_rejection_enforce_fresh_session_retention(env):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(
                source,
                spec(
                    name='Fresh cancel',
                    session_policy='fresh',
                    keep_sessions=1,
                    enabled=False,
                    mode='remind',
                ),
                clock=100,
            )

            # 4 consecutive run_now + immediate queued cancel must respect keep_sessions=1
            cancelled_sessions = []
            for _ in range(4):
                res = await bridge.bridge_runtime.call(
                    'automation.run_now', {'task': task['id'], 'revision': task['revision']}
                )
                row = repo.db.execute(
                    'SELECT session FROM automation_instances WHERE id=?', (res['instance'],)
                ).fetchone()
                cancelled_sessions.append(row['session'])
                await bridge.bridge_runtime.call('automation.cancel', {'instance': res['instance']})

            live_after_cancel = store.db.execute(
                'SELECT id FROM sessions WHERE id IN (%s) AND deleted_at IS NULL'
                % ','.join('?' for _ in cancelled_sessions),
                tuple(cancelled_sessions),
            ).fetchall()
            assert len(live_after_cancel) == 1
            assert live_after_cancel[0]['id'] == cancelled_sessions[-1]

            # External input cancellation observed by reconcile() must also prune old fresh sessions
            res5 = await bridge.bridge_runtime.call(
                'automation.run_now', {'task': task['id'], 'revision': task['revision']}
            )
            inst5 = repo.db.execute(
                'SELECT session, input_id FROM automation_instances WHERE id=?', (res5['instance'],)
            ).fetchone()
            store.cancel_input(inst5['session'], inst5['input_id'])
            await bridge.automation.reconcile()

            all_fresh = [*cancelled_sessions, inst5['session']]
            live_after_reconcile = store.db.execute(
                'SELECT id FROM sessions WHERE id IN (%s) AND deleted_at IS NULL'
                % ','.join('?' for _ in all_fresh),
                tuple(all_fresh),
            ).fetchall()
            assert len(live_after_reconcile) == 1
            assert live_after_reconcile[0]['id'] == inst5['session']
        finally:
            await bridge.close()

    asyncio.run(run())


@pytest.mark.parametrize('demo', [False, True])
def test_real_automation_host_queued_user_task_restores_normal_policy(tmp_path, demo):
    """Real AutomationHost.start() handoff: queued user task must not inherit stale automation limits."""
    import time
    from unittest.mock import patch
    from nova.core.types import ModelReply
    from nova.model.fake import FakeModel

    store = Store(tmp_path / f'state-{demo}.db')
    source = store.create_session(tmp_path)

    async def run():
        args = SimpleNamespace(
            enable_automation=True,
            max_steps=99,
            workspace=tmp_path,
            home=tmp_path / 'home',
            data_dir=tmp_path / 'data',
            config_dir=tmp_path / 'config',
            deny_path=[],
            max_tokens=2048,
            enable_file_writes=False,
            no_context_notes=True,
            allow_questions=True,
        )
        bridge = DesktopBridge(store, args, demo=demo)
        if not demo:
            bridge._make_model = lambda *a, **kw: FakeModel([])
        host = bridge.automation
        repo = host.repo
        seen = []
        entered, release = asyncio.Event(), asyncio.Event()
        try:
            task = repo.save(
                source,
                spec(name='Auto handoff', mode='auto', interval=3600, max_steps=3, permission_profile='readonly'),
            )
            session = task['session']
            repo.emit(task, 'once', 'scheduled work', time.time())

            async def generate(model, request):
                ctrl = bridge.controllers[session]
                assert model is ctrl.model
                seen.append((
                    ctrl.max_steps,
                    ctrl.allow_questions,
                    ctrl.approval_mode,
                    ctrl._automation_signature,
                    host.run_signature(session),
                ))
                if len(seen) == 1:
                    entered.set()
                    await release.wait()
                return ModelReply(text='done')

            with patch.object(FakeModel, 'generate', generate):
                host.start()
                async with asyncio.timeout(6):
                    await entered.wait()
                    await bridge.handle({'op': 'send', 'session': session, 'mode': 'queue', 'text': 'user queued'})
                    assert store.queued_task_count(session) == 1
                    release.set()
                    while bridge.busy(session) or repo.instances()[0]['status'] != 'completed':
                        await asyncio.sleep(0.005)
                    await bridge.handle({'op': 'send', 'session': session, 'text': 'user idle'})
                    while bridge.busy(session):
                        await asyncio.sleep(0.005)
            assert not host.error
            assert not bridge.errors
            runs = [store.run(item['run_id'])['status'] for item in store.inputs(session)]
            assert runs == ['completed', 'completed', 'completed']
            assert len(seen) == 3
            assert seen[0][:3] == (3, False, 'deny')
            assert seen[0][3] is not None and seen[0][4] == seen[0][3]
            expected_user = (99, True, store.approval_mode(session), None, None)
            assert seen[1] == expected_user
            assert seen[2] == expected_user
        finally:
            release.set()
            await bridge.close()

    try:
        asyncio.run(run())
    finally:
        store.close()


def test_due_automation_does_not_resume_stopped_user_input(env, monkeypatch):
    from nova.core.types import ModelReply
    from nova.model.fake import FakeModel

    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True, max_steps=99), demo=True)
        entered, release = asyncio.Event(), asyncio.Event()
        seen = []
        try:
            task = repo.save(source, spec(mode='auto', interval=3600), clock=100)
            session = task['session']

            async def generate(model, request):
                ctrl = bridge.controllers[session]
                seen.append((store.run_task_input(ctrl.active)['text'], ctrl.allow_questions))
                if len(seen) == 1:
                    entered.set()
                    await release.wait()
                return ModelReply(text='done')

            async def idle():
                while bridge.busy(session):
                    await asyncio.sleep(.005)
                assert not bridge.errors

            monkeypatch.setattr(FakeModel, 'generate', generate)
            async with asyncio.timeout(5):
                await bridge.handle(dict(op='send', session=session, text='first'))
                await entered.wait()
                await bridge.handle(dict(op='send', session=session, mode='queue', text='held'))
                await bridge.handle(dict(op='stop', session=session))
                release.set()
                await idle()
                [held] = store.queued_input_ids(session)
                assert store.next_claimable_input_id(session) is None
                await bridge.automation.tick(clock=task['due'])
                await idle()
                assert store.input(session, held)['run_id'] is None
                assert store.next_claimable_input_id(session) is None
                assert seen == [('first', True), (task['spec']['prompt'], False)]
                await bridge.handle(dict(op='resume_queue', session=session))
                await idle()
                assert seen[2:] == [('held', True)]
                assert not store.queued_input_ids(session)
        finally:
            release.set()
            await bridge.close()

    asyncio.run(run())


def test_held_automation_is_not_a_policy_or_a_wakeup(env):
    from unittest.mock import patch

    store, source, repo, _ = env

    async def run():
        args = SimpleNamespace(enable_automation=True, max_steps=99)
        bridge = DesktopBridge(store, args, demo=True)
        try:
            task = repo.save(source, spec(mode='auto'), clock=100)
            session = task['session']
            repo.emit(task, 'early', 'held automation', 101)
            store.hold_queue(session)
            assert bridge.automation.run_signature(session) is None
            assert bridge.automation.run_args(session, args).max_steps == 99
            await bridge.automation.tick(clock=102)
            assert not bridge.busy(session) and session not in bridge.controllers
            assert store.next_claimable_input_id(session) is None
            # Preview the post-resume head, but don't release anything if setup fails.
            from nova.bridge import session_send

            build = session_send._build_controller
            with patch.object(session_send, '_build_controller', side_effect=ValueError('setup failed')):
                with pytest.raises(ValueError, match='setup failed'):
                    await bridge.handle(dict(op='resume_queue', session=session))
            assert store.next_claimable_input_id(session) is None
            with patch.object(session_send, '_build_controller', wraps=build) as builds:
                await bridge.handle(dict(op='resume_queue', session=session))
                async with asyncio.timeout(5):
                    while bridge.busy(session):
                        await asyncio.sleep(.005)
                builds.assert_awaited_once()
            assert not bridge.errors and not store.queued_input_ids(session)
            assert bridge.controllers[session].allow_questions is False
        finally:
            await bridge.close()

    asyncio.run(run())


def test_stop_between_tick_and_bridge_dispatch_wins(env, monkeypatch):
    store, source, repo, _ = env

    async def run():
        bridge = DesktopBridge(store, SimpleNamespace(enable_automation=True), demo=True)
        try:
            task = repo.save(source, spec(mode='auto'), clock=100)
            session = task['session']
            call = bridge.bridge_runtime.call
            dispatched = []

            async def hold_before_lock(op, args, **kwargs):
                if op == 'sessions.resume_queue':
                    dispatched.append(args['session'])
                    store.hold_queue(session)
                return await call(op, args, **kwargs)

            monkeypatch.setattr(bridge.bridge_runtime, 'call', hold_before_lock)
            await bridge.automation.tick(clock=task['due'])
            assert dispatched == [session]
            assert not bridge.busy(session) and session not in bridge.controllers
            assert store.next_claimable_input_id(session) is None
            assert not repo.instances()[0].get('error')
        finally:
            await bridge.close()

    asyncio.run(run())


def test_idle_send_before_reconcile_and_user_queued_ahead_of_automation(tmp_path):
    """Store input ownership prevents policy bleed both before reconcile() and when user tasks precede automation."""
    from unittest.mock import patch
    from nova.core.types import ModelReply
    from nova.model.fake import FakeModel

    store = Store(tmp_path / 'state.db')
    source = store.create_session(tmp_path)

    async def run():
        args = SimpleNamespace(
            enable_automation=True,
            max_steps=99,
            workspace=tmp_path,
            home=tmp_path / 'home',
            data_dir=tmp_path / 'data',
            config_dir=tmp_path / 'config',
            deny_path=[],
            max_tokens=2048,
            enable_file_writes=False,
            no_context_notes=True,
            allow_questions=True,
        )
        bridge = DesktopBridge(store, args, demo=False)
        bridge._make_model = lambda *a, **kw: FakeModel([])
        host = bridge.automation
        repo = host.repo
        seen = []
        entered_u0, release_u0 = asyncio.Event(), asyncio.Event()
        try:
            task = repo.save(
                source,
                spec(name='Order test', mode='auto', interval=3600, max_steps=3, permission_profile='readonly'),
                clock=100,
            )
            session = task['session']

            async def generate(model, request):
                ctrl = bridge.controllers[session]
                seen.append((ctrl.max_steps, ctrl.allow_questions, ctrl.approval_mode, ctrl._automation_signature))
                if len(seen) == 2:
                    entered_u0.set()
                    await release_u0.wait()
                return ModelReply(text='done')

            with patch.object(FakeModel, 'generate', generate):
                # Part A: Automation runs via tick(), completes, and BEFORE reconcile() runs again,
                # an immediate idle user send must NOT inherit the unreconciled instance's policy.
                repo.emit(task, 'first-auto', 'auto 1', 110)
                await host.tick(clock=111)
                async with asyncio.timeout(5):
                    while bridge.busy(session):
                        await asyncio.sleep(0.005)
                assert repo.instances()[0]['status'] == 'queued'  # reconcile() has not run yet!

                # Part B: Start idle user U0; while U0 runs, queue user U1 FIRST and automation I2 SECOND.
                await bridge.handle({'op': 'send', 'session': session, 'text': 'user u0'})
                async with asyncio.timeout(5):
                    await entered_u0.wait()
                await bridge.handle({'op': 'send', 'session': session, 'mode': 'queue', 'text': 'user u1'})
                repo.emit(task, 'second-auto', 'auto 2', 120)
                release_u0.set()
                async with asyncio.timeout(5):
                    while bridge.busy(session):
                        await asyncio.sleep(0.005)

            assert not bridge.errors
            default_mode = store.approval_mode(session)
            assert len(seen) == 4
            assert seen[0][:3] == (3, False, 'deny')       # first-auto
            assert seen[1] == (99, True, default_mode, None)  # user u0 (idle send before reconcile!)
            assert seen[2] == (99, True, default_mode, None)  # user u1 (queued ahead of second-auto!)
            assert seen[3][:3] == (3, False, 'deny')       # second-auto (rebuilt after u1!)
        finally:
            release_u0.set()
            await bridge.close()

    try:
        asyncio.run(run())
    finally:
        store.close()
