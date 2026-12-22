"""Optional Git inspection must not change foreground execution semantics."""
import asyncio
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova.core.types import ToolContext
from nova.tools.execution import execution_tools


class ExecutionEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ctx = ToolContext(self.root, asyncio.Event())
        self.tool = execution_tools()[0]

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    async def run_code(self, script="print('executed')"):
        return await self.tool.execute({'script': script}, self.ctx)

    async def test_unborn_repository_executes_and_reports_unavailable_evidence(self):
        self.git('init', '-q')
        result = await self.run_code("from pathlib import Path; Path('ran').write_text('ok'); print('executed')")
        self.assertTrue(result.success)
        self.assertEqual(result.effect, 'confirmed')
        self.assertEqual((self.root / 'ran').read_text(), 'ok')
        self.assertIn('executed', result.content['stdout'])
        self.assertEqual(result.receipt['git_evidence']['before']['code'], 'git_inspection_unavailable')

    async def test_post_execution_unborn_head_preserves_result(self):
        self.git('init', '-q')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '--allow-empty', '-qm', 'initial')
        result = await self.run_code("import subprocess; print('executed'); "
                                     "subprocess.run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/unborn'], check=True)")
        self.assertTrue(result.success)
        self.assertEqual(result.effect, 'confirmed')
        self.assertIn('executed', result.content['stdout'])
        evidence = result.receipt['git_evidence']
        self.assertTrue(evidence['before']['head'])
        self.assertEqual(evidence['after']['code'], 'git_inspection_unavailable')

    async def test_inspection_errors_preserve_nonzero_exit_and_effect(self):
        for error in (ValueError('bad HEAD'), OSError('git unavailable'),
                      subprocess.TimeoutExpired('git', 15)):
            with self.subTest(error=type(error).__name__), patch('nova.project.git.snapshot', side_effect=error):
                result = await self.run_code("import sys; print('executed'); sys.exit(7)")
                self.assertFalse(result.success)
                self.assertEqual(result.effect, 'confirmed')
                self.assertEqual(result.content['exit_code'], 7)
                self.assertIn('executed', result.content['stdout'])
                self.assertEqual(result.receipt['git_evidence']['after']['code'], 'git_inspection_unavailable')

    async def test_no_repository_keeps_evidence_absent(self):
        result = await self.run_code()
        self.assertTrue(result.success)
        self.assertNotIn('git_evidence', result.receipt)
        self.assertEqual(result.receipt, {'version': 1, 'exit_code': 0})

    async def test_cancellation_is_not_downgraded(self):
        with patch('nova.project.git.snapshot', side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.run_code()
