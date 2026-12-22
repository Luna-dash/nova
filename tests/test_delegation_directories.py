"""Durable directory binding through the real Store and worker Controller."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, ReadonlyProfile
from nova.delegation.directories import EVENT, current, update
from nova.store.sqlite import Store


class DirectoryBindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.other = self.workspace / 'other'
        self.other.mkdir()
        (self.workspace / 'value.txt').write_text('original', encoding='utf8')
        (self.other / 'value.txt').write_text('rebound', encoding='utf8')
        self.external = self.root / 'external'
        self.external.mkdir()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.parent = self.store.create_session(self.workspace)
        self.store.enqueue(self.parent, 'research')
        self.run = self.store.claim(self.parent)
        self.service = DelegationService(
            self.store, [ReadonlyProfile('research', 'fixture')],
            parent_tools=lambda session: set(READ_TOOLS) | {'file_write', 'code_run'},
            budget_scope=lambda run: 'budget:' + run)

    def create(self, spec=None, **extra):
        args = {'task': 'read value', 'profile': 'research', **extra}
        if spec is not None:
            args['directory_context'] = spec
        step = self.store.start_step(self.run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('launch', 'subagent_run', args),)), {})
        call = self.store.calls(self.run)[-1]['id']
        self.store.dispatch(call, may_have_effect=True)
        return self.service.create(origin_run_id=self.run, origin_call_id=call, **args)

    def test_omitted_context_is_bound_immediately_and_retry_preserves_revision(self):
        record = self.create()
        expected = {'workspace': str(self.workspace.resolve()), 'access_paths': [],
                    'results_dir': None, 'revision': 1}
        self.assertEqual(current(self.store, record), expected)
        retried = self.service.create(origin_run_id=self.run, origin_call_id=record['origin_call_id'],
                                      task='read value', profile='research')
        self.assertEqual(retried['id'], record['id'])
        self.assertEqual(current(self.store, retried), expected)
        changed = update(self.service, record['id'], {'workspace': 'other'}, call_id='move-default')
        self.assertEqual(changed['revision'], 2)
        self.assertEqual(changed['workspace'], str(self.other.resolve()))
        self.assertEqual(update(self.service, record['id'], {'workspace': 'other'},
                                call_id='move-default'), changed)

    def test_missing_binding_is_not_silently_reconstructed(self):
        from unittest.mock import patch
        record = self.create()
        with patch('nova.delegation.directories.current', return_value=None):
            self.assertEqual(self.store.delegation(record['id']), record)
            with self.assertRaisesRegex(ValueError, 'directory context is missing'):
                self.service.make_controller(record['id'], object())
            with self.assertRaisesRegex(ValueError, 'directory context is missing'):
                update(self.service, record['id'], {}, call_id='missing-binding')

    def test_initial_binding_status_and_transport_retry(self):
        record = self.create({'workspace': 'other'})
        value = current(self.store, record)
        self.assertEqual(value['workspace'], str(self.other.resolve()))
        self.assertEqual(self.store.workspace(record['child_session_id']), value['workspace'])
        retry = self.service.create(origin_run_id=self.run, origin_call_id=record['origin_call_id'],
                                    task='read value', profile='research',
                                    directory_context={'workspace': 'other'})
        self.assertEqual(retry['id'], record['id'])
        self.assertEqual(current(self.store, retry), value)

    def test_update_is_durable_and_call_idempotent(self):
        record = self.create()
        first = update(self.service, record['id'], {'workspace': 'other'}, call_id='update')
        again = update(self.service, record['id'], {'workspace': '.'}, call_id='update')
        self.assertEqual(first, again)
        self.assertEqual(first['revision'], 2)
        self.assertEqual(current(self.store, record), first)
        events = [e for e in self.store.session_events(record['child_session_id']) if e['kind'] == EVENT]
        self.assertEqual(len(events), 2)
        # Reconstruct the service: authority is in the journal, not a controller cache.
        self.service._check_workspace(record)

    def test_directory_binding_rolls_back_if_parent_event_fails(self):
        from unittest.mock import patch
        record = self.create()
        child = record['child_session_id']
        before = current(self.store, record)
        events = {s: self.store.session_events(s) for s in (self.parent, child)}
        value = {**before, 'workspace': str(self.other.resolve()), 'revision': 2,
                 'access_paths': [{'path': str(self.external.resolve()), 'mode': 'read'}]}
        original = self.store._event

        def fail_parent(session, run, kind, payload):
            if session == self.parent and kind == EVENT:
                raise RuntimeError('parent event failed')
            return original(session, run, kind, payload)

        with patch.object(self.store, '_event', side_effect=fail_parent):
            with self.assertRaisesRegex(RuntimeError, 'parent event failed'):
                self.store.bind_delegation_directories(record['id'], value, call_id='failed-update')
        self.assertEqual(self.store.workspace(child), before['workspace'])
        self.assertEqual(current(self.store, record), before)
        self.assertEqual(self.store.db.execute(
            'SELECT * FROM session_access WHERE session_id=?', (child,)).fetchall(), [])
        self.assertEqual({s: self.store.session_events(s) for s in events}, events)

    def test_ungranted_external_and_private_paths_are_rejected(self):
        for spec in ({'workspace': str(self.external)},
                     {'access_paths': [{'path': str(self.external), 'mode': 'read'}]},
                     {'workspace': '..'}, {'workspace': '.git'}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.create(spec)

    def test_parent_read_grant_cannot_be_promoted_to_write(self):
        self.store.grant_paths(self.parent, {str(self.external): 'read'})
        record = self.create({'access_paths': [{'path': str(self.external), 'mode': 'read'}]})
        self.assertEqual(current(self.store, record)['access_paths'],
                         [{'path': str(self.external.resolve()), 'mode': 'read'}])
        with self.assertRaises(ValueError):
            update(self.service, record['id'],
                   {'access_paths': [{'path': str(self.external), 'mode': 'write'}]}, call_id='promote')
        self.assertEqual(current(self.store, record)['revision'], 1)

    def test_parent_revocation_invalidates_inherited_binding(self):
        self.store.grant_paths(self.parent, {str(self.external): 'read'})
        record = self.create({'workspace': str(self.external)})
        self.store.db.execute('DELETE FROM session_access WHERE session_id=?', (self.parent,))
        with self.assertRaises(ValueError):
            self.service._check_workspace(record)

    def test_frozen_file_write_root_cannot_be_rebased(self):
        record = self.create(mode='file_write', write_paths=['value.txt'])
        with self.assertRaisesRegex(ValueError, 'frozen write_paths'):
            update(self.service, record['id'], {'workspace': 'other'}, call_id='rebase')
        self.assertEqual(current(self.store, record)['revision'], 1)

    def test_shared_results_retains_readonly_tool_capabilities(self):
        self.store.grant_paths(self.parent, {str(self.external): 'write'})
        record = self.create({'results_dir': str(self.external)})
        self.assertEqual(current(self.store, record)['results_dir'], str(self.external.resolve()))
        self.assertNotIn('file_write', record['effective_policy']['tools'])
        self.assertNotIn('code_run', record['effective_policy']['tools'])

    async def test_queued_call_uses_updated_directory_without_restarting_worker(self):
        record = self.create()
        requests = []
        owner = self

        class Model:
            async def generate(self, request):
                requests.append(request)
                if len(requests) == 1:
                    update(owner.service, record['id'], {'workspace': 'other'}, call_id='during-request')
                    return ModelReply(calls=(ToolCall('read', 'file_read', {'path': 'value.txt'}),))
                return ModelReply('done')

        controller = self.service.make_controller(record['id'], Model(), approval_mode='auto')
        self.store.result(record['origin_call_id'], 'succeeded', 'confirmed', {'created': True})
        self.store.finish(self.run, 'completed')
        await controller.drain()
        calls = self.store.calls(controller.last_run)
        self.assertEqual(calls[0]['state'], 'succeeded')
        self.assertIn('rebound', json.dumps(json.loads(calls[0]['result_json'])))
        self.assertEqual(len(self.store.runs(record['child_session_id'])), 1)

    async def run_worker(self, record, reply):
        replies = iter((reply, ModelReply('done')))
        class Model:
            async def generate(self, request):
                return next(replies)
        controller = self.service.make_controller(record['id'], Model(), approval_mode='auto')
        self.store.result(record['origin_call_id'], 'succeeded', 'confirmed', {'created': True})
        self.store.finish(self.run, 'completed')
        await controller.drain()
        return controller

    async def test_writable_inherits_parent_code_run_as_bounded_file_tools(self):
        self.service.parent_tools = lambda _: {'code_run'}
        self.store.grant_paths(self.parent, {str(self.external): 'write'})
        record = self.create({'results_dir': str(self.external)}, mode='writable')
        policy = record['effective_policy']
        self.assertEqual(policy['mode'], 'writable')
        self.assertNotIn('write_paths', policy)
        self.assertNotIn('code_run', policy['tools'])
        self.assertTrue({'file_write', 'file_patch'} <= set(policy['tools']))
        controller = await self.run_worker(record, ModelReply(calls=(
            ToolCall('local', 'file_write', {'path': 'new.txt', 'content': 'local result'}),
            ToolCall('shared', 'file_write', {'path': str(self.external / 'result.txt'),
                                               'content': 'shared result'}),
            ToolCall('outside', 'file_write', {'path': str(self.root / 'escape.txt'),
                                                'content': 'must not write'}),
        )))
        self.assertTrue((self.workspace / 'new.txt').exists(), str(self.store.calls(controller.last_run)))
        self.assertEqual((self.workspace / 'new.txt').read_text(), 'local result')
        self.assertEqual((self.external / 'result.txt').read_text(), 'shared result')
        self.assertFalse((self.root / 'escape.txt').exists())
        calls = self.store.calls(controller.last_run)
        self.assertEqual([c['state'] for c in calls[:2]], ['succeeded', 'succeeded'])
        self.assertNotEqual(calls[2]['state'], 'succeeded')

    async def test_readonly_results_in_read_granted_directory_starts_and_reads(self):
        (self.external / 'proof.txt').write_text('shared evidence', encoding='utf8')
        self.store.grant_paths(self.parent, {str(self.external): 'read'})
        record = self.create({'results_dir': str(self.external)})
        self.assertEqual(current(self.store, record)['access_paths'],
                         [{'path': str(self.external.resolve()), 'mode': 'read'}])
        controller = await self.run_worker(record, ModelReply(calls=(
            ToolCall('read', 'file_read', {'path': str(self.external / 'proof.txt')}),)))
        calls = self.store.calls(controller.last_run)
        self.assertEqual(calls[0]['state'], 'succeeded')
        self.assertIn('shared evidence', calls[0]['result_json'])

    def test_writable_rejects_readonly_parent_and_external_promotion(self):
        self.service.parent_tools = lambda _: set(READ_TOOLS)
        with self.assertRaises(ValueError):
            self.create(mode='writable')
        self.service.parent_tools = lambda _: {'code_run'}
        self.store.grant_paths(self.parent, {str(self.external): 'read'})
        with self.assertRaises(ValueError):
            self.create({'results_dir': str(self.external)}, mode='writable')
