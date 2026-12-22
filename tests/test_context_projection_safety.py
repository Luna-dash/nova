"""Regression tests for the independent whole-context audit (offline)."""
from plugin_fixture import PluginSpec
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from PIL import Image

from nova.attachments import AttachmentService
from nova.context.contracts import CharacterMeter
from nova.context.media import MediaProjector, latest_attachment_ids
from nova.core.types import BudgetExceeded, ModelRequest
from nova.model.context_optimizer import ContextOptimizer, prepare_model_request
from nova.model.media import has_images
from nova.model.oai_chat import messages_for_chat
from nova.model.oai_responses import messages_for_responses
from nova.prompt import assemble
from nova.store.sqlite import Store


def history():
    return assemble('workspace', 'test', project_rules={'text': 'Keep tests.'}).prepend([
        {'role': 'user', 'content': {'text': 'Inspect image'}},
        {'role': 'assistant', 'content': {'calls': [
            {'id': 'c1', 'name': 'read_image', 'args': {}}]}},
        {'role': 'tool', 'content': {'call_id': 'c1', 'result': {'text': 'ok'}}},
    ])


def plugin(fn, phase):
    return SimpleNamespace(name='safety-test', phase=phase, **{'transform_' + phase: fn})


class ProjectionSafetyTests(unittest.TestCase):
    def rejected(self, fn, phase='history'):
        original = history()
        prepared = ContextOptimizer('compact', plugins=[plugin(fn, phase)]).prepare(original)
        rejected_events = [e for e in prepared.report.events
                           if e.plugin == 'safety-test' and e.fallback]
        self.assertTrue(rejected_events, prepared.report.as_dict())
        event = rejected_events[0]
        self.assertEqual(event.reason, 'invalid_projection')
        self.assertEqual(messages_for_chat(prepared.messages, 'off'),
                         messages_for_chat(original, 'compact'))
        self.assertEqual(original, history())

    def test_in_place_none_is_validated_in_both_structural_phases(self):
        for phase in ('history', 'conversation'):
            for mutation in ('orphan', 'drop', 'order'):
                with self.subTest(phase=phase, mutation=mutation):
                    def mutate(ms):
                        if mutation == 'orphan':
                            if isinstance(ms[-1]['content'], dict):
                                ms[-1]['content']['call_id'] = 'orphan'
                            else:
                                ms[-1]['_nova_prepared_tool_result']['call_id'] = 'orphan'
                        elif mutation == 'drop':
                            ms.pop()
                        else:
                            ms[-2], ms[-1] = ms[-1], ms[-2]
                    self.rejected(mutate, phase)

    def test_explicit_result_before_call_or_interleaved_user_is_rejected(self):
        for phase in ('history', 'conversation'):
            self.rejected(lambda ms: ms[:-2] + [ms[-1], ms[-2]], phase)
            self.rejected(lambda ms: ms[:-1] + [{'role': 'user', 'content': {'text': 'interrupt'}}] + ms[-1:], phase)

    def test_protected_system_and_runtime_rules_cannot_be_changed(self):
        for phase in ('history', 'conversation', 'message'):
            for index in (0, 1):
                with self.subTest(phase=phase, index=index):
                    if phase == 'message':
                        def mutate(m, **kwargs):
                            if m == history()[index]:
                                m['content'] = {'text': 'replaced'}
                            return m
                    else:
                        def mutate(ms):
                            ms[index]['content'] = {'text': 'replaced'}
                            return ms
                    self.rejected(mutate, phase)
        self.rejected(lambda ms: ms[1:])
        self.rejected(lambda ms: [ms[1], ms[0]] + ms[2:])
        self.rejected(lambda ms: ms + [{'role': 'system', 'content': {'text': 'injected'}}])

    def test_valid_none_and_complete_batch_retirement_are_allowed(self):
        for phase in ('history', 'conversation'):
            def mutate(ms):
                ms[2]['content']['text'] = 'short'
            result = ContextOptimizer('compact', plugins=[plugin(mutate, phase)]).prepare(history())
            self.assertEqual(result.messages[2]['content']['text'], 'short')
            self.assertFalse(next(e for e in result.report.events if e.plugin == 'safety-test').fallback)
            retired = ContextOptimizer('compact', plugins=[plugin(lambda ms: ms[:-2], phase)]).prepare(history())
            self.assertEqual(len(retired.messages), 3)

    def test_parallel_results_can_arrive_in_reverse_order(self):
        ms = history()
        ms[-2]['content']['calls'].append({'id': 'c2', 'name': 'read_image', 'args': {}})
        ms.insert(-1, {'role': 'tool', 'content': {'call_id': 'c2', 'result': {}}})
        result = ContextOptimizer('compact').prepare(ms)
        self.assertEqual(len(result.messages), len(ms))

    def test_retained_references_cannot_mutate_prepared_snapshot(self):
        for phase in ('history', 'conversation', 'message'):
            held = []
            def remember(value, **kwargs):
                held.append(value)
                return value
            optimizer = ContextOptimizer('compact', plugins=[plugin(remember, phase)])
            request = prepare_model_request(ModelRequest('test', tuple(history()), ()), optimizer=optimizer)
            before = copy.deepcopy(request.messages)
            for value in held:
                target = value[2] if isinstance(value, list) else value
                if isinstance(target['content'], dict):
                    target['content']['text'] = 'late mutation'
            self.assertEqual(request.messages, before)


class CompressedAttachmentTests(unittest.TestCase):
    def test_real_png_survives_projection_selection_and_both_wire_formats(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            Image.new('RGB', (2, 3), 'red').save(Path(directory) / 'pixel.png')
            service = AttachmentService(store, Path(directory) / 'attachments')
            record = service.import_image(session, 'pixel.png', workspace=directory)
            ref = service.reference(session, record['id'])
            for mode in ('off', 'compact', 'table'):
                for nested in (False, True):
                    with self.subTest(mode=mode, nested=nested):
                        ms = history()
                        container = ms[-1]['content']['result'] if nested else ms[-1]['content']
                        container['attachments'] = [ref]
                        original = copy.deepcopy(ms)
                        optimizer = ContextOptimizer(mode)
                        request = prepare_model_request(ModelRequest('image', tuple(ms), ()), optimizer=optimizer)
                        # Protect the newest active-history image, including encoded tool results.
                        self.assertEqual(latest_attachment_ids(request.messages), (record['id'],))
                        projector = MediaProjector(service)
                        plan = projector.plan(request.messages, {'vision': True}, session=session,
                                              budget=100000, protected=(record['id'],))
                        self.assertEqual(plan.sent, (record['id'],))
                        self.assertFalse(has_images(plan.messages))
                        materialized = projector.materialize(plan, session=session)
                        self.assertTrue(has_images(materialized))
                        self.assertEqual(ms, original)
                        self.assertFalse(has_images(request.messages))
                        for wire, image_type in ((messages_for_chat(materialized, 'off'), 'image_url'),
                                                 (messages_for_responses(materialized, 'off'), 'input_image')):
                            parts = [p for m in wire for p in (m.get('content') if isinstance(m.get('content'), list) else [])]
                            images = [p for p in parts if p.get('type') == image_type]
                            self.assertEqual(len(images), 1)
                            url = images[0]['image_url']
                            if isinstance(url, dict):
                                url = url['url']
                            self.assertTrue(url.startswith('data:image/png;base64,iVBOR'))
                        # Planned messages have only metadata; counting must not need image bytes.
                        self.assertGreaterEqual(plan.estimate, CharacterMeter().count(plan.messages))
                        with self.assertRaises(BudgetExceeded):
                            projector.plan(request.messages, {'vision': True}, session=session,
                                           budget=1, protected=(record['id'],))
                        unsupported = projector.plan(request.messages, {'vision': False},
                                                     session=session, budget=100000)
                        self.assertEqual(unsupported.sent, ())
                        self.assertFalse(has_images(projector.materialize(unsupported, session=session)))


class ControllerProjectionSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_image_survives_controller_prepare_meter_audit_and_dispatch(self):
        import json
        from itertools import product
        from nova.attachments import read_image_tool
        from nova.context.manager import ContextManager
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.tools.registry import Registry

        for mode, source in product(('off', 'compact', 'table'), ('path', 'id')):
            with self.subTest(mode=mode, source=source), tempfile.TemporaryDirectory() as directory:
                with Store(Path(directory) / 'state.db') as store:
                    session = store.create_session(directory)
                    Image.new('RGB', (2, 3), 'red').save(Path(directory) / 'pixel.png')
                    service = AttachmentService(store, Path(directory) / 'attachments')
                    record = (service.import_image(session, 'pixel.png', workspace=directory)
                              if source == 'id' else None)
                    model = FakeModel([
                        ModelReply(calls=(ToolCall('image-call', 'read_image',
                                                  ({'artifact_id': record['id']} if record else {'path': 'pixel.png'})),)),
                        ModelReply(text='done'),
                    ])
                    model.context_optimizer = ContextOptimizer(mode)
                    model.spec = SimpleNamespace(vision=True, image_detail='low')
                    manager = ContextManager(store, session)
                    prefix = assemble(directory, 'test OS', project_rules={'text': 'keep rules'})
                    controller = Controller(store, session, model, Registry([read_image_tool(service, session)]), media=MediaProjector(service), context_manager=manager, plugins=((PluginSpec('test.feature'),)), prompt_environment=lambda _schemas, _guidance: prefix)
                    try:
                        controller.send('read the image')
                        await controller.drain()
                        run = controller.last_run
                        self.assertEqual(store.run(run)['status'], 'completed')
                        if source == 'path':
                            record = service.import_image(session, 'pixel.png', workspace=directory)
                            self.assertTrue(record['call_id'])
                        self.assertEqual(len(model.requests), 2)
                        request = model.requests[-1]
                        self.assertEqual(list(request.messages[:2]), prefix.prepend([]))
                        self.assertTrue(has_images(request.messages))
                        chat = json.dumps(messages_for_chat(request.messages, 'off'))
                        responses = json.dumps(messages_for_responses(request.messages, 'off'))
                        self.assertIn('data:image/png;base64,', chat)
                        self.assertIn('data:image/png;base64,', responses)
                        self.assertIn('image-call', chat)
                        self.assertIn('image-call', responses)
                        persistent = store.messages(run)
                        tool_message = next(m for m in persistent if m['role'] == 'tool')
                        self.assertIsInstance(tool_message['content'], dict)
                        self.assertNotIn('_nova_prepared_tool_result', json.dumps(persistent))
                        rows = store.db.execute(
                            'SELECT request_json FROM steps WHERE run_id=? ORDER BY ordinal',
                            (run,)).fetchall()
                        self.assertEqual(len(rows), 2)
                        snapshot = json.loads(rows[-1]['request_json'])
                        self.assertIn(record['id'], json.dumps(snapshot))
                        self.assertNotIn('data:image', json.dumps(snapshot))
                        self.assertNotIn('base64', json.dumps(snapshot))
                        self.assertIn(record['id'], store.sent_attachments(session))
                    finally:
                        await manager.aclose()
