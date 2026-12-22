"""Tests for the optional default-off Skills plugin (0 new tools, read-only global roots)."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.skills import SkillsPlugin, discover_skills, parse_skill_frontmatter
from nova.store.sqlite import Store


def _write_skill(root: Path, folder: str, content: str) -> Path:
    path = root / folder / 'SKILL.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


class SkillsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        self.data = self.root / 'data'
        self.home = self.data / 'state'
        self.home.mkdir(parents=True)
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    def _args(self, **overrides):
        base = dict(
            workspace=self.ws,
            home=self.home,
            data_dir=self.data,
            config_dir=self.data / 'config',
            deny_path=[],
            max_steps=8,
            run_timeout=10,
            question_timeout=10,
            max_tokens=1024,
            no_usage=True,
            enable_file_writes=True,
            file_scope='workspace',
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_frontmatter_parsing_variants(self):
        name, desc = parse_skill_frontmatter(
            '\ufeff---\nname: "feishu-doc"\ndescription: >-\n  Sync Feishu docs\n  via REST API.\n---\n# Body\n'
        )
        self.assertEqual(name, 'feishu-doc')
        self.assertEqual(desc, 'Sync Feishu docs via REST API.')

        name2, desc2 = parse_skill_frontmatter('# Heading\n\nFallback summary line.\nMore text.')
        self.assertIsNone(name2)
        self.assertEqual(desc2, 'Fallback summary line.')

    def test_discovery_precedence_and_exclusions(self):
        ws_skills = self.ws / '.nova' / 'skills'
        global_skills = self.data / 'skills'
        _write_skill(global_skills, 'shared', '---\nname: shared\ndescription: global copy\n---\nbody')
        _write_skill(global_skills, 'mail', '---\nname: mail\ndescription: IMAP helper\n---\nbody')
        _write_skill(global_skills, '.hidden', '---\nname: hidden\ndescription: skip\n---\nbody')
        _write_skill(ws_skills, 'shared', '---\nname: shared\ndescription: workspace override\n---\nbody')
        blocked = global_skills / 'blocked'
        _write_skill(global_skills, 'blocked', '---\nname: blocked\ndescription: denied\n---\nbody')

        entries = discover_skills(
            (('workspace', ws_skills), ('global', global_skills)),
            denied_paths=(blocked,),
        )
        by_name = {e.name: e for e in entries}
        self.assertEqual(set(by_name), {'shared', 'mail'})
        self.assertEqual(by_name['shared'].scope, 'workspace')
        self.assertEqual(by_name['shared'].description, 'workspace override')
        self.assertEqual(by_name['mail'].scope, 'global')

    async def test_controller_default_off_and_opt_in_zero_new_tools_readonly_global(self):
        global_skills = self.data / 'skills'
        skill_path = _write_skill(
            global_skills,
            'invoice-check',
            '---\nname: invoice-check\ndescription: Verify invoice totals.\n---\nSECRET_STEP_BODY_MARKER\n',
        )

        # Default OFF: no catalog text, no extra readonly access.
        ctrl_off = make_controller(self.store, self.session, FakeModel([]), self._args())
        prompt_off = ctrl_off.request_frame().prefix.prepend([])[0]['content']['text']
        self.assertNotIn('invoice-check', prompt_off)
        self.assertEqual(ctrl_off.readonly_paths, ())
        tools_off = {s['name'] for s in ctrl_off.tools.schemas(include_deferred=True)}

        # Opt-in ON: 0 new tools, catalog injected (body NOT injected), file_read works, file_write blocked.
        model = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'file_read', {'path': str(skill_path)}),)),
            ModelReply(calls=(ToolCall('c2', 'file_write', {'path': str(skill_path), 'content': 'tampered'}),)),
            ModelReply(text='done'),
        ])
        ctrl_on = make_controller(self.store, self.session, model, self._args(enable_skills=True))
        tools_on = {s['name'] for s in ctrl_on.tools.schemas(include_deferred=True)}
        self.assertEqual(tools_on, tools_off)

        prompt_on = ctrl_on.request_frame().prefix.prepend([])[0]['content']['text']
        self.assertIn('invoice-check', prompt_on)
        self.assertIn(str(skill_path), prompt_on)
        self.assertIn('Verify invoice totals.', prompt_on)
        self.assertNotIn('SECRET_STEP_BODY_MARKER', prompt_on)

        ctrl_on.send('use skill')
        await asyncio.wait_for(ctrl_on.drain(), 10)
        calls = {c['provider_call_id']: c for c in self.store.calls(ctrl_on.last_run)}
        self.assertEqual(calls['c1']['state'], 'succeeded')
        self.assertIn('SECRET_STEP_BODY_MARKER', calls['c1']['result_json'])
        self.assertEqual(calls['c2']['state'], 'failed')
        c2_result = json.loads(calls['c2']['result_json'])
        self.assertIn('denied_path', str(c2_result))
        self.assertIn('SECRET_STEP_BODY_MARKER', skill_path.read_text(encoding='utf-8'))

    def test_empty_skills_dir_adds_zero_prompt_and_zero_grants(self):
        plugin = SkillsPlugin((('global', self.data / 'skills'),))
        self.assertEqual(plugin.entries, ())
        self.assertEqual(plugin.readonly_paths, ())
        self.assertEqual(plugin.describe().prompts, ())

    async def test_desktop_feature_flag_defaults_off_and_toggles(self):
        bridge = DesktopBridge(self.store, SimpleNamespace(home=self.home), demo=True)
        try:
            self.assertFalse((await bridge.handle({'op': 'list'}))['features']['skills'])
            await bridge.handle({'op': 'save_runtime_options', 'options': {'enable_skills': True}})
            self.assertTrue((await bridge.handle({'op': 'list'}))['features']['skills'])
        finally:
            await bridge.close()


if __name__ == '__main__':
    unittest.main()
