from pathlib import Path
import os
import tempfile
import unittest
from types import SimpleNamespace

from PIL import Image

from nova.attachments import AttachmentError, AttachmentService, read_image_tool
from nova.context.media import ProjectionPlan
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.types import ModelReply
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class ImageAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_request_does_not_accept_image(self):
        from nova.context.media import MediaProjector
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            Image.new('RGB', (2, 3)).save(Path(root) / 'pixel.png')
            service = AttachmentService(store, Path(root) / 'attachments')
            ident = service.import_image(session, 'pixel.png', workspace=root)['id']
            model = FakeModel([RuntimeError('network failed')])
            model.spec = SimpleNamespace(vision=True, parameters={})
            manager = ContextManager(store, session)
            controller = Controller(store, session, model, Registry([]),
                media=MediaProjector(service), context_manager=manager)
            try:
                controller.send('look', attachments=[ident])
                await controller.drain()
                self.assertEqual(store.accepted_image_refs(session), set())
                self.assertEqual(store.run(controller.last_run)['status'], 'failed')
            finally:
                await manager.aclose()

    async def test_unsent_and_duplicate_references(self):
        from nova.context.media import MediaProjector
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            Image.new('RGB', (2, 3)).save(Path(root) / 'pixel.png')
            service = AttachmentService(store, Path(root) / 'attachments')
            ident = service.import_image(session, 'pixel.png', workspace=root)['id']
            projector = MediaProjector(service)
            messages = [{'role': 'user', 'content': {'text': 'look', 'attachments': [
                {'artifact_id': ident, 'ref_id': 'first'},
                {'artifact_id': ident, 'ref_id': 'second'}]}}]
            for vision, budget in ((False, 10000), (True, 1000)):
                plan = projector.plan(messages, {'vision': vision}, session=session, budget=budget)
                self.assertEqual(plan.summary()['sent_image_refs'], [])
            plan = projector.plan(messages, {'vision': True}, session=session, budget=10000)
            self.assertEqual(plan.summary()['sent_image_refs'], ['first', 'second'])
            self.assertEqual(sum(ref['projection'] == 'image'
                for ref in plan.messages[0]['content']['attachments']), 1)

    async def test_acceptance_retry_reread_and_restart(self):
        from nova.context.media import MediaProjector
        from nova.core.types import ToolCall
        from nova.model.media import attachment_containers
        from nova.model.context_optimizer import ContextOptimizer

        for mode in ('off', 'compact', 'table'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root:
                database = Path(root) / 'state.db'
                with Store(database) as store:
                    session = store.create_session(root)
                    Image.new('RGB', (2, 3), 'red').save(Path(root) / 'pixel.png')
                    service = AttachmentService(store, Path(root) / 'attachments')
                    ident = service.import_image(session, 'pixel.png', workspace=root)['id']
                    # Invalid format must not consume the user image. The valid
                    # tool-call response does consume it, and explicitly rereads it.
                    model = FakeModel([
                        ModelReply(text='<｜DSML｜function_calls>'),
                        ModelReply(calls=(ToolCall('reread', 'read_image', {'artifact_id': ident}),)),
                        ModelReply(text='seen again'),
                        ModelReply(text='followup'),
                    ])
                    model.spec = SimpleNamespace(vision=True, parameters={})
                    model.context_optimizer = ContextOptimizer(mode)
                    manager = ContextManager(store, session)
                    controller = Controller(store, session, model,
                        Registry([read_image_tool(service, session)]),
                        media=MediaProjector(service), context_manager=manager)
                    try:
                        controller.send('look', attachments=[ident])
                        await controller.drain()
                        controller.send('continue')
                        await controller.drain()
                        def images(request):
                            return [ref for message in request.messages
                                    for container in attachment_containers(message)
                                    for ref in container.get('attachments', ())
                                    if ref.get('projection') == 'image']
                        self.assertEqual([len(images(r)) for r in model.requests], [1, 1, 1, 0])
                        self.assertNotEqual(images(model.requests[1])[0]['ref_id'],
                                            images(model.requests[2])[0]['ref_id'])
                        self.assertEqual(len(store.accepted_image_refs(session)), 2)
                        run = controller.last_run
                    finally:
                        await manager.aclose()
                with Store(database) as reopened:
                    refs = [ref for row in reopened.context_records(run)
                            for container in attachment_containers(row['message'])
                            for ref in container.get('attachments', ())]
                    self.assertEqual(len(refs), 2)
                    self.assertTrue(all(ref['accepted'] for ref in refs))


class ProtectedViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_unsent_attachment_is_protected(self):
        class SpyMedia:
            def __init__(self):
                self.protected = []

            def plan(self, messages, policy, *, session, budget, tools, protected, prepared):
                if prepared is not True:
                    raise AssertionError('Controller must mark its projected messages prepared')
                self.protected.append(tuple(protected))
                return ProjectionPlan(tuple(messages), 0, (), tuple(protected), (), (), policy, False)

            def materialize(self, plan, *, session):
                return plan.messages

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            service = AttachmentService(store, Path(root) / 'attachments')
            Image.new('RGB', (1, 1), 'red').save(Path(root) / 'old.png')
            Image.new('RGB', (1, 1), 'blue').save(Path(root) / 'new.png')
            old = service.import_image(session, 'old.png', workspace=root)['id']
            new = service.import_image(session, 'new.png', workspace=root)['id']
            media = SpyMedia()
            model = FakeModel([ModelReply(text='first'), ModelReply(text='second')])
            controller = Controller(store, session, model, Registry(), media=media,
                                    context_manager=ContextManager(store, session))
            controller.send('old', attachments=[old])
            await controller.drain()
            controller.send('new', attachments=[new])
            await controller.drain()
        self.assertEqual(media.protected, [(old,), (new,)])

class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.store = Store(self.root / 'state.db')
        self.session = self.store.create_session(self.workspace)
        self.service = AttachmentService(self.store, self.root / 'attachments', max_pixels=10000)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def image(self, name='pixel.png', size=(2, 3), image_format=None):
        path = self.workspace / name
        Image.new('RGB', size, (20, 40, 60)).save(path, format=image_format)
        return path

    def test_disabled_image_input_exports_only_on_materialize(self):
        from nova.context.media import MediaProjector
        from nova.core.media import index_text
        from nova.tools.workspace import Workspace
        import threading
        ident = self.service.import_image(self.session, str(self.image()), workspace=self.workspace)['id']
        projector = MediaProjector(self.service)
        messages = [{'role': 'user', 'content': {'text': 'continue',
                     'attachments': [{'artifact_id': ident}]}}]
        plan = projector.plan(messages, {'vision': False}, session=self.session, budget=10000)
        ref = plan.messages[0]['content']['attachments'][0]
        target = Path(ref['path'])
        self.assertFalse(target.exists())
        self.assertNotIn('data', ref)
        self.assertEqual(plan.summary()['sent_image_refs'], [])
        text = index_text(ref)
        self.assertEqual(text, f"[image:{ident}] name={ref['name']}; "
                         f"{ref['media_type']}; {ref['width']}x{ref['height']}; "
                         f"projection={ref['reason']}; file_path={str(target)!r}")
        projected = projector.materialize(plan, session=self.session)
        self.assertEqual(target.read_bytes(), self.image().read_bytes())
        context = SimpleNamespace(workspace=self.workspace, files_dir=None,
                                  memory_dir=None, cancelled=threading.Event())
        self.assertEqual(Workspace(context, (), threading.Event()).target(str(target)), target)
        self.assertNotIn('data', projected[0]['content']['attachments'][0])
        other = self.store.create_session(self.workspace)
        with self.assertRaises(AttachmentError):
            self.service.file_reference(other, ident)

    def test_export_rejects_changed_copy_without_overwriting(self):
        ident = self.service.import_image(self.session, str(self.image()), workspace=self.workspace)['id']
        target = Path(self.service.export_verified(self.session, ident))
        target.write_bytes(b'user modified')
        with self.assertRaisesRegex(AttachmentError, 'image_reference_changed'):
            self.service.export_verified(self.session, ident)
        self.assertEqual(target.read_bytes(), b'user modified')

    def test_export_revalidates_source_even_with_existing_copy(self):
        source = self.image()
        ident = self.service.reference_file(self.session, str(source))['id']
        self.service.export_verified(self.session, ident)
        source.write_bytes(b'changed')
        with self.assertRaises(AttachmentError):
            self.service.export_verified(self.session, ident)

    def test_cli_commands_accept_repeatable_images(self):
        from nova.app import build_parser
        parser, _ = build_parser()
        commands = {
            'run': ['run', '--config-dir', 'models.json', '--prompt', 'look'],
            'chat': ['chat', '--config-dir', 'models.json'],
        }
        for name, argv in commands.items():
            with self.subTest(command=name):
                args = parser.parse_args([*argv, '--image', 'one.png', '--image', 'two.jpg'])
                self.assertEqual(args.image, [Path('one.png'), Path('two.jpg')])

    def test_resume_rejects_new_images(self):
        from nova.app import build_parser
        parser, _ = build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(['resume', '--config-dir', 'models.json', '--session', 's',
                               '--input', 'i', '--image', 'one.png'])

    def test_cli_submission_imports_attachments_before_queueing(self):
        from nova.app import submit_task
        source = self.image()
        controller = Controller(self.store, self.session, object(), Registry(),
                                media=SimpleNamespace(attachments=self.service))
        receipt = submit_task(controller, 'look', [source])
        import json
        queued = self.store.input(self.session, receipt.input_id)
        payload = json.loads(queued['payload_json'])
        self.assertEqual(queued['state'], 'queued')
        self.assertEqual(payload['text'], 'look')
        self.assertEqual(len(payload['attachments']), 1)
        self.assertTrue(payload['attachments'][0].startswith('att_'))

    def test_chat_startup_images_bind_only_the_first_task(self):
        from nova.chat import Conversation
        source = self.image()

        class FakeController:
            def __init__(fake):
                fake.store, fake.session = self.store, self.session
                fake.media = SimpleNamespace(attachments=self.service)
                fake.question, fake.paused, fake.halted = None, True, False
                fake.calls = []

            def send(fake, text, attachments=(), **options):
                fake.calls.append((text, attachments, options))
                return SimpleNamespace(input_id=f'in_{len(fake.calls)}', kind='task')

        controller = FakeController()
        conversation = Conversation(self.store, controller, lambda text: None, images=[source])
        with self.assertRaises(ValueError):
            conversation.submit('/unknown')
        conversation.submit('first')
        conversation.submit('second')
        self.assertEqual(controller.calls[0][0], 'first')
        self.assertEqual(len(controller.calls[0][1]), 1)
        self.assertEqual(controller.calls[1], ('second', (), {}))

    def test_read_image_path_schema_is_exclusive(self):
        from nova.attachments import read_image_tool
        from nova.tools.registry import argument_error
        schema = read_image_tool(self.service, self.session).schema
        self.assertIsNone(argument_error(schema, {'path': 'pixel.png'}))
        for args in ({}, {'path': ''}, {'path': 'pixel.png', 'artifact_id': 'att_' + 'a' * 32},
                     {'path': 'pixel.png', 'extra': True}):
            self.assertIsNotNone(argument_error(schema, args), args)

    def test_read_image_path_import_and_stable_id_recall(self):
        import asyncio
        import threading
        from nova.attachments import read_image_tool
        from nova.core.types import ToolContext
        path = self.image()
        original = path.read_bytes()
        context = ToolContext(self.workspace, threading.Event())
        tool = read_image_tool(self.service, self.session)
        result = asyncio.run(tool.execute({'path': path.name}, context))
        self.assertIsInstance(result, dict)
        ident = result['attachments'][0]['artifact_id']
        again = asyncio.run(tool.execute({'path': str(path.resolve())}, context))
        self.assertEqual(again['attachments'][0]['artifact_id'], ident)
        path.write_bytes(b'changed source')
        recalled = asyncio.run(tool.execute({'artifact_id': ident}, context))
        self.assertEqual(recalled['attachments'][0]['artifact_id'], ident)
        self.assertEqual(self.service.read_verified(self.session, ident)[1], original)
        other = self.store.create_session(self.workspace)
        denied = asyncio.run(read_image_tool(self.service, other).execute(
            {'artifact_id': ident}, context))
        self.assertFalse(denied.success)

    def test_read_image_path_failures_return_tool_errors(self):
        import asyncio
        import threading
        from nova.attachments import read_image_tool
        from nova.core.types import ToolContext
        path = self.image()
        (self.workspace / 'bad.png').write_bytes(b'not an image')
        context = ToolContext(self.workspace, threading.Event())
        tool = read_image_tool(self.service, self.session)
        for name in ('../pixel.png', str(self.root / 'outside.png'), 'https://example.com/a.png',
                     'missing.png', 'bad.png', '.env', '.'):
            with self.subTest(path=name):
                result = asyncio.run(tool.execute({'path': name}, context))
                self.assertFalse(result.success)
        denied_service = AttachmentService(self.store, self.root / 'attachments',
                                           denied_paths=(path,))
        result = asyncio.run(read_image_tool(denied_service, self.session).execute(
            {'path': path.name}, context))
        self.assertFalse(result.success)

    def test_import_dedup_and_verified_read(self):
        source = self.image()
        first = self.service.import_image(self.session, 'pixel.png', workspace=self.workspace)
        second = self.service.import_image(self.session, str(source), workspace=self.workspace)
        self.assertEqual(first['id'], second['id'])
        self.assertEqual((first['width'], first['height'], first['format']), (2, 3, 'png'))
        record, data = self.service.read_verified(self.session, first['id'])
        self.assertEqual(record['name'], 'pixel.png')
        self.assertGreater(len(data), 8)
        self.assertNotIn(b'data:image', data[:100])
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM artifacts').fetchone()[0], 1)

    def test_content_not_extension_determines_format(self):
        self.image('actually.png', image_format='JPEG')
        record = self.service.import_image(self.session, 'actually.png', workspace=self.workspace)
        self.assertEqual(record['media_type'], 'image/jpeg')
        stored = self.store.attachment(self.session, record['id'])
        self.assertTrue(stored['relative_path'].endswith('.jpg'))

    def test_invalid_unsupported_and_pixel_limit(self):
        (self.workspace / 'bad.png').write_text('not an image')
        with self.assertRaisesRegex(AttachmentError, 'invalid_image'):
            self.service.import_image(self.session, 'bad.png', workspace=self.workspace)
        self.image('large.png', size=(101, 100))
        with self.assertRaisesRegex(AttachmentError, 'image_pixels_limit'):
            self.service.import_image(self.session, 'large.png', workspace=self.workspace)
        self.image('photo.bmp')
        with self.assertRaisesRegex(AttachmentError, 'unsupported_image_format'):
            self.service.import_image(self.session, 'photo.bmp', workspace=self.workspace)

    @unittest.skipUnless(os.name == 'nt', 'Windows short paths')
    def test_absolute_short_workspace_alias_keeps_path_checks(self):
        import ctypes
        import subprocess

        workspace = self.root / 'workspace with a long name'
        workspace.mkdir()
        source = workspace / 'pixel.png'
        Image.new('RGB', (2, 3)).save(source)
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(workspace), buffer, len(buffer))
        if not size or size >= len(buffer) or Path(buffer.value) == workspace:
            self.skipTest('8.3 aliases unavailable on this filesystem')
        alias = Path(buffer.value)
        session = self.store.create_session(workspace)
        first = self.service.import_image(session, str(alias / 'pixel.png'), workspace=workspace)
        second = self.service.import_image(session, str(source), workspace=alias)
        self.assertEqual(first['id'], second['id'])
        Image.new('RGB', (1, 1)).save(self.root / 'outside.png')
        with self.assertRaisesRegex(AttachmentError, 'denied_path'):
            self.service.import_image(session, str(alias / '..' / 'outside.png'), workspace=alias)
        private = workspace / '.env'
        private.mkdir()
        Image.new('RGB', (1, 1)).save(private / 'hidden.png')
        hidden = self.service.import_image(session, str(alias / '.env' / 'hidden.png'), workspace=alias)
        self.assertTrue(hidden['id'])
        outside = self.root / 'outside images'
        outside.mkdir()
        Image.new('RGB', (1, 1)).save(outside / 'outside.png')
        link = workspace / 'linked'
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, repr(result.stderr))
        try:
            with self.assertRaisesRegex(AttachmentError, 'link_denied'):
                self.service.import_image(session, str(alias / 'linked' / 'outside.png'),
                                          workspace=alias)
        finally:
            link.rmdir()

    def test_paths_are_workspace_bounded(self):
        outside = self.root / 'outside.png'
        Image.new('RGB', (1, 1)).save(outside)
        with self.assertRaisesRegex(AttachmentError, 'outside_workspace'):
            self.service.import_image(self.session, str(outside), workspace=self.workspace)
        with self.assertRaises(AttachmentError):
            self.service.import_image(self.session, '../outside.png', workspace=self.workspace)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM artifacts').fetchone()[0], 0)

    def test_tampering_and_cross_session_reads_fail(self):
        self.image()
        record = self.service.import_image(self.session, 'pixel.png', workspace=self.workspace)
        stored = self.store.attachment(self.session, record['id'])
        target = self.root / 'attachments' / stored['relative_path']
        target.write_bytes(b'changed')
        with self.assertRaises(AttachmentError):
            self.service.read_verified(self.session, record['id'])
        other = self.store.create_session(self.workspace)
        self.assertIsNone(self.store.attachment(other, record['id']))
        with self.assertRaisesRegex(AttachmentError, 'unknown_attachment'):
            self.service.read_verified(other, record['id'])


if __name__ == '__main__':
    unittest.main()
