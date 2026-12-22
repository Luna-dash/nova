"""Composition regressions with real adapters and synthetic configuration only."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from model_fixture import write_config
from nova.runtime import make_controller, make_model
from nova.delegation.tools import configured_delegation
from nova.store.sqlite import Store


class WorkerCompositionTests(unittest.TestCase):
    def test_real_adapters_use_frozen_worker_spec_in_both_host_paths(self):
        for protocol in ('oai_chat', 'oai_responses'):
            for prebuilt in (False, True):
                with self.subTest(protocol=protocol, prebuilt=prebuilt), ExitStack() as stack:
                    root = stack.enter_context(TemporaryDirectory())
                    root = Path(root)
                    args = SimpleNamespace(home=root / 'home', config_dir=write_config(root / 'config'),
                        deny_path=[], subagent_mode='auto', subagent_model='main', no_memory=True,
                        approval_mode='auto', tool_result_view='off', enable_code_run=False,
                        memory_review_enabled=False)
                    store = Store(root / 'state.db')
                    stack.callback(store.close)
                    session = store.create_session(str(root))
                    model = make_model(args, store=store, session=session)
                    spec = replace(model.spec, protocol=protocol, context_window=32768)
                    from nova.model.adapters import make_adapter
                    from nova.delegation.tools import delegation_for_spec
                    from nova.runtime import delegation_options
                    bridge = delegation_for_spec(store, spec, **delegation_options(
                        store, session, model, args,
                        protected_paths=(args.home, args.config_dir))) if prebuilt else None
                    made = []
                    def configured(*a, **kw):
                        kw.pop('main_spec', None)
                        value = delegation_for_spec(store, spec, **kw)
                        made.append(value)
                        return value
                    with patch('nova.delegation.tools.configured_delegation',
                               side_effect=configured):
                        controller = make_controller(store, session, model, args, delegation=bridge)
                    bridge = bridge or made[0]
                    adapter = make_adapter(spec)
                    self.assertFalse(hasattr(adapter, 'spec'))
                    controller.send('research')
                    run = store.claim_next(session).run_id
                    from nova.core.types import ModelReply, ToolCall
                    step = store.start_step(run, {})
                    store.commit_reply(step, ModelReply(calls=(ToolCall('launch', 'subagent_run',
                        {'task': 'inspect'}),)), {})
                    call = store.calls(run)[-1]['id']
                    store.dispatch(call, may_have_effect=True)
                    record = bridge.service.create(origin_run_id=run, origin_call_id=call,
                        task='inspect', profile=bridge.profile.id)
                    child = bridge.service.make_controller(record['id'], adapter)
                    self.assertEqual(child.context_manager.budget.window, spec.context_window)
                    self.assertNotEqual(spec.context_window, model.spec.context_window)

    def test_enabled_optimizer_is_shared_by_worker_wire_and_meter(self):
        from nova.core.types import ModelRequest
        from nova.model.context_optimizer import prepare_model_request
        from nova.runtime import worker_context_factory
        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            config = write_config(root / 'config')
            args = SimpleNamespace(home=root / 'home', config_dir=config,
                subagent_model='main', subagent_mode='auto', enable_context_view=True,
                tool_result_view='compact', no_context_notes=True)
            store = Store(root / 'state.db')
            cleanup.callback(store.close)
            bridge = configured_delegation(args, store)
            model = bridge.model_factory()
            child = store.create_session(root)
            manager = worker_context_factory(store, SimpleNamespace(), args)(
                child, model, bridge.service.model_spec)
            self.assertIs(manager.meter.tool_result_view, model.context_optimizer)
            self.assertTrue(model.context_optimizer.enabled)
            request = ModelRequest('projection-test', [
            {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c', 'name': 'read_file', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'c', 'state': 'succeeded',
                                       'result': {'text': 'hello', 'n': 3}}}], ())
            prepared = prepare_model_request(request, optimizer=model.context_optimizer)
            self.assertTrue(prepared.prepared_context)
            self.assertEqual(manager.meter.count(request.messages),
                             manager.meter.count(prepared.messages, prepared=True))

    def test_shared_host_options_preserve_optimizer_and_execution_policy(self):
        from nova.runtime import delegation_options
        with TemporaryDirectory() as tmp, ExitStack() as cleanup:
            root = Path(tmp)
            args = SimpleNamespace(home=root / 'home', config_dir=write_config(root / 'config'),
                subagent_model='main', subagent_mode='auto', tool_result_view='compact',
                subagent_host_execute=True)
            store = Store(root / 'state.db')
            cleanup.callback(store.close)
            session = store.create_session(root)
            model = make_model(args, store=store, session=session)
            paths = (args.home, args.config_dir)
            options = delegation_options(store, session, model, args, protected_paths=paths)
            self.assertIs(options['tool_result_view'], model.context_optimizer)
            self.assertEqual(options['protected_paths'], tuple(p.resolve() for p in paths))
            self.assertTrue(options['allow_execution'])
            self.assertTrue(callable(options['context_factory']))
            self.assertIsNotNone(options['work_context'])
            bridge = configured_delegation(args, store, **options)
            worker = bridge.model_factory()
            self.assertIs(worker.context_optimizer, model.context_optimizer)
            # Shared host policy is authoritative over raw argument defaults.
            options['allow_execution'] = False
            bridge = configured_delegation(args, store, **options)
            self.assertFalse(bridge.service.allow_execution)

    def test_default_bridge_has_no_project_authority_or_schema(self):
        with ExitStack() as stack:
            root = stack.enter_context(TemporaryDirectory())
            root = Path(root)
            args = SimpleNamespace(home=root / 'home', config_dir=write_config(root / 'config'),
                                   subagent_mode='auto', subagent_model='main')
            store = Store(root / 'state.db')
            stack.callback(store.close)
            bridge = configured_delegation(args, store)
            tool = bridge.tools()[0]
            self.assertNotIn('work_attempt_id', tool.schema['properties'])
            self.assertNotIn('work_attempt_id', tool.description + ' '.join(tool.guidance))
            with self.assertRaisesRegex(ValueError, 'not configured'):
                bridge.service.work_context.prepare('forged', 'readonly')
