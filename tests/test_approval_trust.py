"""Approval trust is host-issued per instance, never inferred from Python code."""
import asyncio
import copy
from dataclasses import replace
from pathlib import Path
import unittest

from nova.core.approval import snapshot
from nova.core.types import ToolContext
from nova.tools.files import file_tools
from nova.tools.registry import Tool
from nova.tools.trust import approval_kind, bind_approval
from nova.tools.workspace import workspace_tools


def local_read(tool):
    return approval_kind(tool) == 'workspace_read' and not tool.may_have_effect and not tool.requires_approval


class ApprovalTrustTests(unittest.TestCase):
    def reader(self):
        return next(t for t in workspace_tools() if t.name == 'file_read')

    def test_builtin_factories_issue_only_their_capability(self):
        for tool in workspace_tools():
            self.assertEqual(approval_kind(tool), 'workspace_read')
            self.assertTrue(local_read(tool))
        for tool in file_tools():
            self.assertEqual(approval_kind(tool), 'local_file')
            self.assertFalse(local_read(tool))

    def test_names_code_and_copies_do_not_confer_authority(self):
        original = self.reader()
        impostors = [replace(original), copy.copy(original), copy.deepcopy(original),
                     Tool(original.name, original.execute, schema=original.schema, may_have_effect=False)]
        async def wrapper(args, ctx):
            return await original.execute(args, ctx)
        impostors.append(replace(original, execute=wrapper))
        for tool in impostors:
            with self.subTest(tool=tool):
                self.assertIsNone(approval_kind(tool))
                self.assertFalse(local_read(tool))

    def test_wrapped_implementation_requires_explicit_rebinding(self):
        original = self.reader()

        async def wrapper(args, ctx):
            return await original.execute(args, ctx)

        wrapped = replace(original, execute=wrapper)
        self.assertFalse(local_read(wrapped))
        ctx = ToolContext(Path.cwd(), asyncio.Event())
        frozen = snapshot(wrapped, {}, ctx)
        bind_approval(wrapped, 'workspace_read')
        self.assertTrue(local_read(wrapped))
        self.assertNotEqual(frozen, snapshot(wrapped, {}, ctx))
        object.__setattr__(wrapped, 'version', '2')
        self.assertFalse(local_read(wrapped))

    def test_contract_mutation_revokes_binding(self):
        for field, value in [('execute', lambda *_: None), ('preview', lambda *_: {}),
                             ('requires_approval', True), ('may_have_effect', True),
                             ('requires_user_approval', True), ('user_approval_when', lambda _: True),
                             ('name', 'other'), ('version', '2')]:
            tool = self.reader()
            object.__setattr__(tool, field, value)
            with self.subTest(field=field):
                self.assertIsNone(approval_kind(tool))
        tool = self.reader()
        tool.schema['description'] = 'changed'
        self.assertIsNone(approval_kind(tool))

    def test_approval_snapshot_is_stable_but_copy_is_distinct(self):
        tool = Tool('custom', lambda *_: None)
        ctx = ToolContext(Path.cwd(), asyncio.Event())
        frozen = snapshot(tool, {}, ctx)
        self.assertEqual(frozen, snapshot(tool, {}, ctx))
        for clone in (replace(tool), copy.copy(tool), copy.deepcopy(tool)):
            self.assertNotEqual(frozen, snapshot(clone, {}, ctx))

    def test_approval_snapshot_changes_when_schema_or_policy_changes(self):
        tool = Tool('custom', lambda *_: None)
        ctx = ToolContext(Path.cwd(), asyncio.Event())
        frozen = snapshot(tool, {}, ctx)
        tool.schema['description'] = 'changed'
        self.assertNotEqual(frozen, snapshot(tool, {}, ctx))
        frozen = snapshot(tool, {}, ctx)
        object.__setattr__(tool, 'requires_user_approval', True)
        self.assertNotEqual(frozen, snapshot(tool, {}, ctx))
