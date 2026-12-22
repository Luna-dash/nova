"""Synthetic credentials only: real subprocess, approval and output boundaries."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.credential_plugin import CredentialPlugin
from nova.credential_vault import CredentialVault, VaultError
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.execution import SecretRedactor, execute_code, execution_tools
from nova.tools.output import OutputCapture
from nova.tools.registry import Registry

TOKEN = 'synthetic-credential-39f7'
PASSWORD = 'synthetic-test-password'


class CredentialExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = CredentialVault(self.root / 'synthetic.vault')
        self.vault.unlock(PASSWORD, create=True)
        self.addCleanup(self.vault.lock)
        self.card = {'name': 'example', 'title': 'Example test',
                     'website': 'https://example.com', 'endpoint': '',
                     'method': 'POST', 'enabled': False,
                     'fields': [{'name': 'api_key', 'value': TOKEN,
                                 'header': '', 'prefix': ''}]}
        self.vault.save(self.card)
        self.bindings = {'TEST_CREDENTIAL': 'credential://example/api_key'}
        self.args = {'script': "import os; print(os.environ['TEST_CREDENTIAL'])",
                     'credential_env': self.bindings}
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.tools = execution_tools(credential_vault=self.vault)
        self.tool = self.tools[0]

    def context(self, approved=True, **kwargs):
        ctx = ToolContext(self.root, asyncio.Event(), **kwargs)
        if approved:
            from dataclasses import replace
            ctx = replace(ctx, approved_preview=self.tool.preview(self.args, ctx))
        return ctx

    async def test_real_child_redacts_result_progress_and_archive(self):
        events = []
        self.args['script'] = ("import os,sys,time; s=os.environ['TEST_CREDENTIAL']; "
            "print('a'*7000); sys.stdout.write(s[:7]); sys.stdout.flush(); "
            "time.sleep(.1); print(s[7:]); print(s,file=sys.stderr)")
        ctx = self.context(call_id='synthetic-call', emit=lambda s: events.append(s) or True)
        result = await execute_code(self.args, ctx, credential_vault=self.vault,
            capture_factory=lambda cid: OutputCapture(self.store, self.session, cid))
        self.assertTrue(result.success, result.content)
        self.assertNotIn(TOKEN, json.dumps(result.content))
        self.assertNotIn(TOKEN, ''.join(events))
        self.assertIn('[REDACTED]', result.content['stderr'])
        archive = self.store.code_output(self.session, result.content['output_archive']['output_id'])
        self.assertNotIn(TOKEN, json.dumps(archive))
        self.assertIn('[REDACTED]', archive['streams']['stdout'])
        self.assertNotIn('TEST_CREDENTIAL', os.environ)

    async def test_without_human_preview_uses_current_vault(self):
        self.vault.save({**self.card, 'title': 'Changed'})
        result = await execute_code(self.args, self.context(approved=False), credential_vault=self.vault)
        self.assertTrue(result.success, result.content)
        self.assertNotIn(TOKEN, json.dumps(result.content))
        self.assertIn('[REDACTED]', result.content['stdout'])
        self.assertNotIn('TEST_CREDENTIAL', os.environ)

    async def test_stale_preview_and_locked_do_not_start(self):
        ctx = self.context()
        self.vault.save({**self.card, 'title': 'Changed'})
        result = await execute_code(self.args, ctx, credential_vault=self.vault)
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'none')
        ctx = self.context()
        self.vault.lock()
        for current in (ctx, self.context(approved=False)):
            result = await execute_code(self.args, current, credential_vault=self.vault)
            self.assertFalse(result.success)
            self.assertEqual(result.effect, 'none')

    def test_binding_validation_and_chunk_boundaries(self):
        for variable in ('PATH', 'PythonPath', 'NOVA_HOME', 'bad-name'):
            with self.assertRaises(VaultError):
                self.vault._execution_bindings({variable: 'credential://example/api_key'})
        with self.assertRaises(VaultError):
            self.vault._execution_bindings({'Key': 'credential://example/api_key',
                                            'KEY': 'credential://example/api_key'})
        for cut in range(len(TOKEN) + 1):
            r = SecretRedactor([TOKEN, TOKEN + '-long'])
            output = r.feed('prefix' + TOKEN[:cut]) + r.feed(TOKEN[cut:] + '-long!') + r.feed('', final=True)
            self.assertEqual(output, 'prefix[REDACTED]!')
        # Linear-time redaction on a 256 KB payload containing embedded secrets.
        big = ('a' * 128000) + TOKEN + ('b' * 128000) + TOKEN + '-long'
        r_big = SecretRedactor([TOKEN, TOKEN + '-long'])
        out_big = r_big.feed(big[:128010]) + r_big.feed(big[128010:]) + r_big.feed('', final=True)
        self.assertEqual(out_big, ('a' * 128000) + '[REDACTED]' + ('b' * 128000) + '[REDACTED]')

    async def test_catalog_search_is_metadata_only(self):
        catalog = next(t for t in CredentialPlugin(self.vault).tools() if t.name == 'credential_catalog')
        result = await catalog.execute({'query': 'example.com'}, self.context(False))
        self.assertEqual(len(result['cards']), 1)
        self.assertNotIn(TOKEN, json.dumps(result))
        empty = await catalog.execute({'query': 'not-found'}, self.context(False))
        self.assertEqual(empty['cards'], [])

    def controller(self, mode):
        return Controller(self.store, self.session,
            FakeModel([ModelReply(calls=[ToolCall('one', 'code_run', self.args)]), ModelReply('done')]),
            Registry(self.tools), approval_mode=mode)

    async def test_auto_and_trusted_use_without_credential_prompt(self):
        for mode in ('auto', 'trusted'):
            with self.subTest(mode=mode):
                c = self.controller(mode)
                c.send('Use the synthetic test credential')
                task = asyncio.create_task(c.drain())
                try:
                    for _ in range(500):
                        if c.approval or task.done():
                            break
                        await asyncio.sleep(.01)
                    self.assertIsNone(c.approval)
                    await asyncio.wait_for(task, 10)
                    calls = self.store.calls(c.last_run)
                    self.assertEqual(calls[0]['state'], 'succeeded', calls)
                    self.assertFalse(self.tool.needs_user_approval(self.args))
                    self.assertNotIn(TOKEN, json.dumps(calls))
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_deny_and_human_rejection_do_not_start(self):
        for mode in ('deny', 'ask'):
            c = self.controller(mode)
            c.send('Use the synthetic test credential')
            task = asyncio.create_task(c.drain())
            try:
                if mode == 'ask':
                    for _ in range(500):
                        if c.approval or task.done():
                            break
                        await asyncio.sleep(.01)
                    self.assertIsNotNone(c.approval)
                    c.decide_approval(c.approval['id'], False)
                await asyncio.wait_for(task, 10)
                call = self.store.calls(c.last_run)[0]
                self.assertEqual(call['state'], 'not_started')
                self.assertEqual(call['effect'], 'none')
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_unrelated_card_edit_preserves_approval_and_distinct_error_codes(self):
        ctx = self.context()
        # Editing an unrelated card must not invalidate approved preview for 'example'.
        self.vault.save({
            'name': 'other_service', 'title': 'Other', 'website': 'https://other.example',
            'fields': [{'name': 'api_key', 'value': 'other-secret-value-99'}],
        })
        result = await execute_code(self.args, ctx, credential_vault=self.vault)
        self.assertTrue(result.success, result.content)
        # Missing field reports credential_not_found rather than misleading vault_locked.
        missing = await execute_code(
            {'script': 'print(1)', 'credential_env': {'MISSING_KEY': 'credential://example/nope'}},
            self.context(approved=False), credential_vault=self.vault)
        self.assertFalse(missing.success)
        self.assertEqual(missing.content['code'], 'credential_not_found')
        # Locked vault reports vault_locked.
        self.vault.lock()
        locked = await execute_code(self.args, self.context(approved=False), credential_vault=self.vault)
        self.assertFalse(locked.success)
        self.assertEqual(locked.content['code'], 'vault_locked')

    async def test_non_sensitive_field_not_redacted_and_binding_touches_idle_timer(self):
        self.vault.save({
            'name': 'cloud', 'title': 'Cloud API', 'website': 'https://cloud.example',
            'fields': [
                {'name': 'account_id', 'label': 'Account ID', 'value': 'acct_public_42', 'sensitive': False},
                {'name': 'api_key', 'label': 'API Key', 'value': TOKEN, 'sensitive': True},
            ],
        })
        before = self.vault._deadline
        self.vault._deadline = before - 100
        args = {
            'script': "import os; print(os.environ['ACCT_ID'], os.environ['API_SECRET'])",
            'credential_env': {
                'ACCT_ID': 'credential://cloud/account_id',
                'API_SECRET': 'credential://cloud/api_key',
            },
        }
        result = await execute_code(args, self.context(approved=False), credential_vault=self.vault)
        self.assertTrue(result.success, result.content)
        self.assertIn('acct_public_42', result.content['stdout'])
        self.assertIn('[REDACTED]', result.content['stdout'])
        self.assertNotIn(TOKEN, result.content['stdout'])
        self.assertGreater(self.vault._deadline, before - 50)
