"""Tests for the single immutable RuntimeCapabilities assembly root."""
from dataclasses import FrozenInstanceError
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.bridge_policy import bridge_path_policy
from nova.capabilities import RuntimeCapabilities
from nova.runtime import delegation_options
from nova.store.sqlite import Store


class RuntimeCapabilitiesTest(unittest.TestCase):
    def test_defaults_and_immutability(self):
        caps = RuntimeCapabilities.from_namespace(SimpleNamespace())
        self.assertIsNone(caps.home)
        self.assertIsNone(caps.config_dir)
        self.assertEqual(caps.protected_paths, ())
        self.assertEqual(caps.native_denied_paths, ())
        self.assertEqual(caps.denied_paths, ())
        self.assertEqual(caps.file_scope, 'workspace')
        self.assertEqual(caps.trusted_paths, ())
        self.assertFalse(caps.enable_file_writes)
        self.assertTrue(caps.enable_code_run)
        self.assertFalse(caps.enable_web)
        self.assertFalse(caps.enable_gui)
        self.assertFalse(caps.enable_projects)
        self.assertFalse(caps.enable_skills)
        self.assertFalse(caps.enable_codegraph)
        self.assertFalse(caps.enable_codegraph_plugin)
        self.assertTrue(caps.enable_memory_cadence)
        self.assertFalse(caps.enable_task_memory)
        self.assertTrue(caps.auto_project_rules)
        self.assertTrue(caps.defer_tools)
        self.assertTrue(caps.allow_questions)
        self.assertEqual(caps.approval_mode, 'trusted')
        self.assertFalse(caps.subagent_host_execute)
        self.assertEqual(caps.hook_denied_tools, frozenset())
        self.assertIsNone(caps.session_models)
        self.assertIsNone(caps.run_timeout)
        self.assertIsNone(caps.unattended_notice)
        self.assertIs(RuntimeCapabilities.from_namespace(caps), caps)
        with self.assertRaises(FrozenInstanceError):
            caps.enable_web = True

    def test_path_policy_and_bridge_policy_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            cfg = root / 'config'
            args = SimpleNamespace(
                home=home,
                config_dir=cfg,
                deny_path=['secrets', root / 'extra_deny'],
                file_scope='trusted_paths',
                trusted_paths=['  ', str(root / 'shared'), ''],
            )
            caps = RuntimeCapabilities.from_namespace(args)
            self.assertEqual(caps.home, home.resolve())
            self.assertEqual(caps.config_dir, cfg.resolve())
            self.assertEqual(caps.protected_paths, (home.resolve(), cfg.resolve()))
            self.assertEqual(caps.native_denied_paths, ('secrets', root / 'extra_deny'))
            self.assertEqual(caps.denied_paths, (home.resolve(), cfg.resolve(), 'secrets', root / 'extra_deny'))
            self.assertEqual(caps.trusted_paths, (str(root / 'shared'),))

            protected, denied, scope, trusted = bridge_path_policy(args)
            self.assertEqual(protected, caps.protected_paths)
            self.assertEqual(denied, list(caps.denied_paths))
            self.assertEqual(scope, caps.file_scope)
            self.assertEqual(trusted, caps.trusted_paths)

            # Deduplicate when config_dir equals home or is omitted.
            same_caps = RuntimeCapabilities.from_namespace(SimpleNamespace(home=home))
            self.assertEqual(same_caps.config_dir, home.resolve())
            self.assertEqual(same_caps.protected_paths, (home.resolve(),))
            mem_dir = root / 'memory'
            self.assertEqual(
                same_caps.protected_paths_with(mem_dir, home),
                (home.resolve(), mem_dir.resolve()),
            )

    def test_derived_write_execute_and_history_permissions(self):
        # Default: code_run enabled, file_writes disabled, subagent_host_execute disabled.
        c0 = RuntimeCapabilities.from_namespace(SimpleNamespace())
        self.assertTrue(c0.code_run_effective)
        self.assertFalse(c0.file_writes_effective)
        self.assertTrue(c0.can_write)
        self.assertFalse(c0.can_execute)
        self.assertTrue(c0.history_cross_session_available)

        # Denying code_run via hook_denied_tools disables code_run, can_execute, and cross-session history.
        c1 = RuntimeCapabilities.from_namespace(SimpleNamespace(
            enable_code_run=True,
            enable_file_writes=True,
            subagent_host_execute=True,
            hook_denied_tools=['code_run', 'file_write'],
        ))
        self.assertFalse(c1.code_run_effective)
        self.assertTrue(c1.file_writes_effective)  # file_patch still allowed
        self.assertTrue(c1.can_write)
        self.assertFalse(c1.can_execute)
        self.assertFalse(c1.history_cross_session_available)

        # Denying both file_write and file_patch removes write capability completely.
        c2 = RuntimeCapabilities.from_namespace(SimpleNamespace(
            enable_code_run=False,
            enable_file_writes=True,
            hook_denied_tools=['file_write', 'file_patch'],
        ))
        self.assertFalse(c2.file_writes_effective)
        self.assertFalse(c2.can_write)

        # Enabling subagent_host_execute with active code_run enables can_execute.
        c3 = RuntimeCapabilities.from_namespace(SimpleNamespace(
            enable_code_run=True,
            subagent_host_execute=True,
        ))
        self.assertTrue(c3.can_execute)

    def test_timeout_validation_and_codegraph_mode_separation(self):
        for bad in (None, False, True, 0, -5, '10'):
            caps = RuntimeCapabilities.from_namespace(SimpleNamespace(run_timeout=bad))
            self.assertIsNone(caps.run_timeout, msg=f'bad timeout {bad!r} should normalize to None')
        self.assertEqual(RuntimeCapabilities.from_namespace(SimpleNamespace(run_timeout=12.5)).run_timeout, 12.5)

        cli_cg = RuntimeCapabilities.from_namespace(SimpleNamespace(enable_codegraph=True))
        self.assertTrue(cli_cg.enable_codegraph)
        self.assertFalse(cli_cg.enable_codegraph_plugin)

        desktop_cg = RuntimeCapabilities.from_namespace(SimpleNamespace(enable_codegraph_plugin=True))
        self.assertFalse(desktop_cg.enable_codegraph)
        self.assertTrue(desktop_cg.enable_codegraph_plugin)

    def test_delegation_options_consumes_capabilities(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state.db')
            try:
                session = store.create_session(str(root))
                args = SimpleNamespace(
                    home=root / 'home',
                    config_dir=root / 'config',
                    enable_code_run=True,
                    enable_file_writes=False,
                    subagent_host_execute=True,
                    hook_denied_tools=['code_run'],
                    file_scope='trusted_paths',
                    trusted_paths=[str(root / 'shared')],
                    enable_codegraph=False,
                    enable_projects=False,
                    session_models=['fast', 'strong'],
                    run_timeout=45,
                )
                sentinel_cg = object()
                opts = delegation_options(
                    store, session, SimpleNamespace(spec=None), args,
                    codegraph=sentinel_cg,
                    memory_dir=root / 'mem',
                )
                self.assertEqual(
                    opts['protected_paths'],
                    ((root / 'home').resolve(), (root / 'config').resolve(), (root / 'mem').resolve()),
                )
                self.assertEqual(opts['file_scope'], 'trusted_paths')
                self.assertEqual(opts['trusted_paths'], (str(root / 'shared'),))
                self.assertIs(opts['codegraph'], sentinel_cg)
                self.assertEqual(opts['session_models'], ('fast', 'strong'))
                self.assertEqual(opts['run_timeout'], 45)
                self.assertFalse(opts['can_write'])
                self.assertFalse(opts['can_execute'])
            finally:
                store.close()

    def test_scalar_sequence_fields_fail_closed_and_legacy_smart_normalizes(self):
        for field_name, bad in (
            ('hook_denied_tools', 'code_run'),
            ('hook_denied_tools', b'code_run'),
            ('deny_path', 'secrets'),
            ('deny_path', Path('secrets')),
            ('trusted_paths', '/shared/data'),
            ('session_models', 'fast'),
        ):
            with self.subTest(field=field_name, bad=bad), self.assertRaises(TypeError):
                RuntimeCapabilities.from_namespace(SimpleNamespace(**{field_name: bad}))

        legacy = RuntimeCapabilities.from_namespace(SimpleNamespace(
            approval_mode='smart',
            enable_memory_cadence=False,
            enable_task_memory=True,
        ))
        self.assertEqual(legacy.approval_mode, 'trusted')
        self.assertFalse(legacy.enable_memory_cadence)
        self.assertTrue(legacy.enable_task_memory)


if __name__ == '__main__':
    unittest.main()
