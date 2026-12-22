"""Ordered context-projection plugins, outside the provider wire adapters.

The persistent history is never an input to be edited in place.  A prepared
projection is ephemeral and is used by both the request meter and the adapter.
The legacy tool-result policy remains the compatibility/encoding boundary.
"""
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import json

from nova.model.media import attachment_refs, attachment_containers, without_attachments
from nova.model.tool_result_view import resolve_tool_result_view


# Private, ephemeral metadata lets wire adapters retain tool correlation and
# attachments after the JSON child has turned content into a wire string.
PREPARED_TOOL_RESULT = '_nova_prepared_tool_result'


@dataclass(frozen=True)
class ProjectionCapabilities:
    """Facts needed by context selection; not marketing labels."""
    structural_messages: bool = False
    selection_monotonic: bool = True
    cache_stable_prefix: bool = True
    lossy: bool = False


# Unknown trusted plugins must not silently opt into search/cache guarantees.
UNKNOWN_CAPABILITIES = ProjectionCapabilities(
    structural_messages=True, selection_monotonic=False,
    cache_stable_prefix=False, lossy=True)


@dataclass(frozen=True)
class TransformResult:
    value: object
    applied: bool = True
    fallback: bool = False
    reason: str = 'projected'
    repairable: bool = False


@dataclass(frozen=True)
class ProjectionEvent:
    seq: int
    plugin: str
    applied: bool
    fallback: bool
    reason: str
    before_bytes: int
    after_bytes: int
    repairable: bool = False

    def as_dict(self):
        return {
            'seq': self.seq, 'plugin': self.plugin, 'applied': self.applied,
            'fallback': self.fallback, 'reason': self.reason,
            'before_bytes': self.before_bytes, 'after_bytes': self.after_bytes,
            'repairable': self.repairable,
        }


def _tool_metadata(message):
    from nova.model.media import attachment_refs
    content = message.get('content')
    if isinstance(content, dict) and isinstance(content.get('call_id'), str):
        return {'call_id': content['call_id'], 'attachments': attachment_refs(content)}
    metadata = message.get(PREPARED_TOOL_RESULT)
    if (isinstance(content, str) and isinstance(metadata, dict)
            and isinstance(metadata.get('call_id'), str)
            and isinstance(metadata.get('attachments'), list)):
        return metadata
    return None


def _protocol_shape(message):
    """Validate provider-neutral protocol metadata, not tool-result semantics."""
    if not isinstance(message, dict) or message.get('role') not in ('user', 'assistant', 'tool', 'system'):
        return False
    content = message.get('content')
    role = message['role']
    if role in ('user', 'system'):
        return isinstance(content, (str, dict))
    if role == 'tool':
        return _tool_metadata(message) is not None
    if not isinstance(content, dict):
        return False
    calls = content.get('calls', [])
    return isinstance(calls, list) and all(
        isinstance(call, dict) and isinstance(call.get('id'), str)
        and isinstance(call.get('name'), str) for call in calls)


def _call_signatures(messages, *, paired=True):
    calls, results, pending = {}, {}, set()
    for message in messages:
        content = message['content']
        role = message['role']
        if paired and pending and role != 'tool':
            raise ValueError('Interrupted tool call batch')
        if role == 'assistant':
            for call in content.get('calls', []):
                key = call['id']
                if key in calls:
                    raise ValueError('Duplicate tool call id')
                calls[key] = call
                pending.add(key)
        elif role == 'tool':
            metadata = _tool_metadata(message)
            if metadata is None:
                raise ValueError('Malformed tool result metadata')
            key = metadata['call_id']
            if key in results:
                raise ValueError('Duplicate tool result id')
            if paired and key not in pending:
                raise ValueError('Tool result without a pending call')
            pending.discard(key)
            results[key] = metadata['attachments']
    if paired and pending:
        raise ValueError('Unmatched tool calls/results')
    return calls, results


def _validate_history(messages):
    if not isinstance(messages, list):
        raise ValueError('Context history must be a list')
    for message in messages:
        if not _protocol_shape(message):
            raise ValueError('Invalid context protocol shape')
    return _call_signatures(messages)


def _protected_message(message):
    content = message.get('content')
    return (message.get('role') in ('system', 'runtime_notice') or
            (message.get('role') == 'user' and isinstance(content, dict) and
             'runtime_environment' in content))


def _compatible_history(before, after):
    old_calls, old_results = _validate_history(before)
    new_calls, new_results = _validate_history(after)
    prefix_end = 0
    for message in before:
        if not _protected_message(message):
            break
        prefix_end += 1
    if (before[:prefix_end] != after[:prefix_end] or
            [m for m in before if _protected_message(m)] !=
            [m for m in after if _protected_message(m)]):
        raise ValueError('Plugin changed protected instructions')
    for key, signature in new_calls.items():
        if old_calls.get(key) != signature:
            raise ValueError('Plugin changed tool call metadata')
    for key, signature in new_results.items():
        if old_results.get(key) != signature:
            raise ValueError('Plugin changed tool result metadata or attachments')


def _failure(value, *, invalid=False):
    return TransformResult(value=value, fallback=True,
                           reason='invalid_projection' if invalid else 'plugin_error',
                           repairable=True)


@dataclass(frozen=True)
class ProjectionReport:
    events: tuple = ()

    @property
    def fallback_count(self):
        return sum(event.fallback for event in self.events)

    @property
    def repairable_count(self):
        return sum(event.repairable for event in self.events)

    def as_dict(self):
        return {'events': [event.as_dict() for event in self.events],
                'fallback_count': self.fallback_count,
                'repairable_count': self.repairable_count}


@dataclass(frozen=True)
class PreparedContext:
    messages: object
    handled: bool
    report: ProjectionReport
    capabilities: ProjectionCapabilities


def _byte_size(value):
    """Diagnostic sizes must never introduce a new serialization failure."""
    try:
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8'))
    except (TypeError, ValueError, OverflowError):
        return 0


def _attachment_envelope(messages):
    """Protect attachment identity/metadata across content and history plugins.

    Payload encoding may move tool references into prepared metadata, but only
    the media planner may select, retire or materialize attachment references.
    """
    envelope = []
    for message in messages:
        refs = [ref for container in attachment_containers(message)
                for ref in container.get('attachments', ())]
        if refs:
            envelope.append((message.get('role'), message.get('tool_call_id'), refs))
    return envelope


def _result(raw, **overrides):
    if isinstance(raw, TransformResult):
        if not overrides:
            return raw
        values = dict(raw.__dict__)
        values.update(overrides)
        return TransformResult(**values)
    return TransformResult(raw, **overrides)


class JsonViewPlugin:
    """Adapt the existing off/compact/table/custom policy as one child plugin."""
    name = 'json'
    phase = 'message'
    capabilities = ProjectionCapabilities()

    def __init__(self, policy='off'):
        self.policy = resolve_tool_result_view(policy)
        self.mode = getattr(self.policy, 'mode', 'off')
        self._compact = resolve_tool_result_view('compact')

    def encode_tool_result(self, content, *, tool_name=None):
        return self.policy.encode_tool_result(content, tool_name=tool_name)

    def transform_message(self, message, *, tool_name=None):
        # Returning None means that the legacy adapter path remains authoritative.
        if self.mode == 'off' or not isinstance(message, dict) or message.get('role') != 'tool':
            return None
        content = message.get('content')
        if not isinstance(content, dict) or 'call_id' not in content:
            return None
        clean = without_attachments(content)
        encoded = self.encode_tool_result(clean, tool_name=tool_name)
        if not isinstance(encoded, str):
            raise TypeError('Tool result projection must return a string')
        fallback = False
        reason = self.mode
        if self.mode == 'table':
            compact = self._compact.encode_tool_result(clean, tool_name=tool_name)
            if len(encoded.encode('utf-8')) >= len(compact.encode('utf-8')):
                encoded = compact
                fallback = True
                reason = 'not_smaller_than_compact'
        projected = dict(message)
        projected['content'] = encoded
        projected[PREPARED_TOOL_RESULT] = {
            'call_id': content['call_id'],
            'attachments': attachment_refs(content),
            'is_failed': content.get('state') == 'failed' or bool(content.get('is_error')),
        }
        return TransformResult(projected, fallback=fallback, reason=reason,
                               repairable=fallback)


class OutputViewPlugin:
    """Pure bounded preview of previously archived tool output; no storage IO."""
    name = 'output'
    phase = 'message'
    service_requirements = frozenset({'output_capture'})
    capabilities = ProjectionCapabilities(lossy=True)

    def transform_message(self, message, *, tool_name=None):
        content = message.get('content')
        if message.get('role') != 'tool' or not isinstance(content, dict):
            return TransformResult(message, reason='not_archived_code')
        result = content.get('result')
        archive = result.get('output_archive') if isinstance(result, dict) else None
        if (not isinstance(archive, dict) or not isinstance(archive.get('output_id'), str)
                or not archive['output_id'] or archive.get('read_tool') != 'output_read'):
            return TransformResult(message, reason='no_archive')
        projected = deepcopy(message)
        target = projected['content']['result']
        changed = False
        recovery = ('archive complete; use output_read' if archive.get('complete') is True else
                    'archive partial; use output_read for saved text only; unsaved text unavailable')
        for stream in ('stdout', 'stderr', 'preview'):
            text = target.get(stream)
            if isinstance(text, str) and len(text) > 2000:
                target[stream] = text[:1200] + f'\n[... output omitted; {recovery} ...]\n' + text[-600:]
                changed = True
        if changed:
            target['output_view'] = {'preview': True, 'read_tool': 'output_read',
                                     'output_id': archive['output_id'],
                                     'notice': 'Preview is not full output. ' + recovery + '. Read/search before drawing conclusions.'}
        return TransformResult(projected, reason='archive_preview' if changed else 'already_bounded')


class ContextOptimizer:
    """One ordered projection owner shared by request generation and metering.

    ``plugins`` is an explicitly constructed sequence, never a config-import
    path.  A plugin declares ``phase='history'`` or ``phase='message'`` and a
    corresponding ``transform_*`` method. JSON is always the final message
    encoder; optional output previews run before it. History plugins remain
    an extension boundary, not an enabled feature claim.
    """

    def __init__(self, tool_result_view='off', *, enabled=True, plugins=()):
        if type(enabled) is not bool:
            raise ValueError('Context optimizer enabled must be boolean')
        self.enabled = enabled
        self.json = JsonViewPlugin(tool_result_view)
        history, message, conversation = [], [], []
        all_plugins = []
        for plugin in tuple(plugins):
            phase = getattr(plugin, 'phase', None)
            name = getattr(plugin, 'name', None)
            if phase not in ('history', 'message', 'conversation') or not isinstance(name, str) or not name:
                raise ValueError('Context plugin needs a name and history/message/conversation phase')
            if name == 'json' or any(getattr(old, 'name', None) == name
                                     for old in all_plugins):
                raise ValueError(f'Duplicate context plugin: {name}')
            method = getattr(plugin, {'history': 'transform_history',
                                      'message': 'transform_message',
                                      'conversation': 'transform_conversation'}[phase], None)
            if not callable(method):
                raise ValueError(f'Context plugin lacks its transform method: {name}')
            all_plugins.append(plugin)
            {'history': history, 'message': message,
             'conversation': conversation}[phase].append(plugin)

        selected = {plugin.name: plugin for plugin in all_plugins}
        phase_order = {'history': 0, 'message': 1, 'conversation': 2}
        execution_order = {
            plugin.name: (phase_order[plugin.phase], index)
            for phase in ('history', 'message', 'conversation')
            for index, plugin in enumerate({'history': history, 'message': message,
                                            'conversation': conversation}[phase])}
        for plugin in all_plugins:
            name = plugin.name
            requires = getattr(plugin, 'requires', ())
            conflicts = getattr(plugin, 'conflicts', ())
            for field, values in (('requires', requires), ('conflicts', conflicts)):
                if isinstance(values, str) or not isinstance(values, (tuple, list, set, frozenset)):
                    raise ValueError(f'Context plugin {name} {field} must be a sequence of names')
                if any(not isinstance(item, str) or not item for item in values):
                    raise ValueError(f'Context plugin {name} {field} must contain non-empty names')
            for required in requires:
                if required not in selected:
                    raise ValueError(f'Context plugin {name} requires {required}')
                if execution_order[required] >= execution_order[name]:
                    raise ValueError(
                        f'Context plugin {name} requires {required} before it')
            for conflict in conflicts:
                if conflict in selected:
                    raise ValueError(f'Context plugin {name} conflicts with {conflict}')
        self._history_plugins = tuple(history)
        # Conversation transforms see JSON's projection, but may not change protocol IDs.
        self._conversation_plugins = tuple(conversation)
        self._message_plugins = (*message, self.json)
        self.capabilities = self._capabilities()

    @property
    def service_requirements(self):
        """Host services requested by the enabled projection, not model modalities."""
        if not self.enabled:
            return frozenset()
        return frozenset(service for plugin in
                         (*self._history_plugins, *self._message_plugins,
                          *self._conversation_plugins)
                         for service in getattr(plugin, 'service_requirements', ()))

    @staticmethod
    def _dependency_failure(plugin, value, unavailable):
        missing = sorted(set(getattr(plugin, 'requires', ())) & unavailable)
        if missing:
            return TransformResult(value, fallback=True, repairable=True,
                                   reason='dependency_unavailable:' + ','.join(missing))
        return None

    def _capabilities(self):
        if not self.enabled:
            return ProjectionCapabilities()
        plugins = (*self._history_plugins, *self._message_plugins,
                   *self._conversation_plugins)
        capabilities = [getattr(plugin, 'capabilities', UNKNOWN_CAPABILITIES)
                        for plugin in plugins]
        return ProjectionCapabilities(
            structural_messages=any(item.structural_messages for item in capabilities),
            selection_monotonic=all(item.selection_monotonic for item in capabilities),
            cache_stable_prefix=all(item.cache_stable_prefix for item in capabilities),
            lossy=any(item.lossy for item in capabilities),
        )

    @property
    def mode(self):
        return self.json.mode if self.enabled else 'off'

    @property
    def plugin_names(self):
        return tuple(plugin.name for plugin in
                     (*self._history_plugins, *self._message_plugins,
                      *self._conversation_plugins))

    def snapshot(self):
        """Static, non-secret diagnostics; never include projected content."""
        return {
            'name': 'context_optimizer', 'version': 1, 'enabled': self.enabled,
            'mode': self.mode, 'plugins': list(self.plugin_names),
            'capabilities': {
                'structural_messages': self.capabilities.structural_messages,
                'selection_monotonic': self.capabilities.selection_monotonic,
                'cache_stable_prefix': self.capabilities.cache_stable_prefix,
                'lossy': self.capabilities.lossy,
            },
        }

    def encode_tool_result(self, content, *, tool_name=None):
        # Compatibility with the old policy interface, including custom policies.
        if not self.enabled:
            return resolve_tool_result_view('off').encode_tool_result(
                content, tool_name=tool_name)
        return self.json.encode_tool_result(content, tool_name=tool_name)

    def _event(self, events, plugin, before, outcome):
        events.append(ProjectionEvent(
            len(events), getattr(plugin, 'name', type(plugin).__name__),
            outcome.applied, outcome.fallback, outcome.reason,
            _byte_size(before), _byte_size(outcome.value), outcome.repairable))

    @staticmethod
    def _update_call_names(names, message):
        if not isinstance(message, dict) or message.get('role') != 'assistant':
            return
        content = message.get('content')
        if not isinstance(content, dict):
            return
        for call in content.get('calls', []):
            if isinstance(call, dict) and 'id' in call:
                names[call['id']] = call.get('name')

    def _history_stage(self, before, plugin):
        """Commit a candidate only after its protocol invariants are valid."""
        try:
            candidate = deepcopy(before)
            raw = (plugin.transform_conversation(candidate)
                   if plugin.phase == 'conversation'
                   else plugin.transform_history(candidate))
            outcome = TransformResult(candidate) if raw is None else _result(raw)
            if not outcome.applied:
                return TransformResult(before, applied=False, fallback=outcome.fallback,
                                       reason=outcome.reason, repairable=outcome.repairable)
            _compatible_history(before, outcome.value)
            if _attachment_envelope(before) != _attachment_envelope(outcome.value):
                raise ValueError('Attachment envelope changed')
            # The plugin may retain its candidate or returned objects.
            return _result(outcome, value=deepcopy(outcome.value))
        except ValueError:
            return _failure(before, invalid=True)
        except Exception:
            return _failure(before)

    def _message_stage(self, before, plugin, tool_name):
        try:
            candidate = deepcopy(before)
            raw = plugin.transform_message(candidate, tool_name=tool_name)
            outcome = TransformResult(candidate) if raw is None else _result(raw)
            if not outcome.applied:
                return TransformResult(before, applied=False, fallback=outcome.fallback,
                                       reason=outcome.reason, repairable=outcome.repairable)
            if not _protocol_shape(outcome.value):
                return _failure(before, invalid=True)
            if (before['role'] != outcome.value['role'] or
                    _attachment_envelope([before]) != _attachment_envelope([outcome.value]) or
                    (_protected_message(before) and before != outcome.value) or
                    _call_signatures([before], paired=False) !=
                    _call_signatures([outcome.value], paired=False)):
                return _failure(before, invalid=True)
            return _result(outcome, value=deepcopy(outcome.value))
        except Exception:
            if plugin is self.json:
                # Preserve legacy invalid-JSON/schema errors.
                raise
            return _failure(before)

    def prepare(self, messages):
        """Return a new projection, or ``handled=False`` for the exact old path."""
        active = bool(self._history_plugins or self.mode != 'off'
                      or self._conversation_plugins
                      or any(plugin.name != 'json'
                             for plugin in self._message_plugins))
        if not self.enabled or not active:
            return PreparedContext(messages, False, ProjectionReport(), self.capabilities)
        working = deepcopy(messages)
        _validate_history(working)
        events = []
        unavailable = set()
        # History plugins are reserved for future whole-conversation projections.
        for plugin in self._history_plugins:
            before = working
            outcome = (self._dependency_failure(plugin, before, unavailable)
                       or self._history_stage(before, plugin))
            working = outcome.value
            if outcome.fallback:
                unavailable.add(plugin.name)
            self._event(events, plugin, before, outcome)
        names = {}
        projected_messages = []
        message_failures = set()
        for message in working:
            local_unavailable = set(unavailable)
            self._update_call_names(names, message)
            current = message
            tool_meta = _tool_metadata(current) if current.get('role') == 'tool' else None
            tool_name = names.get(tool_meta['call_id']) if tool_meta is not None else None
            for plugin in self._message_plugins:
                before = current
                outcome = (self._dependency_failure(plugin, before, local_unavailable)
                           or self._message_stage(before, plugin, tool_name))
                current = outcome.value
                if outcome.fallback:
                    local_unavailable.add(plugin.name)
                    message_failures.add(plugin.name)
                self._event(events, plugin, before, outcome)
            projected_messages.append(current)
        unavailable.update(message_failures)
        for plugin in self._conversation_plugins:
            before = projected_messages
            outcome = (self._dependency_failure(plugin, before, unavailable)
                       or self._history_stage(before, plugin))
            projected_messages = outcome.value
            if outcome.fallback:
                unavailable.add(plugin.name)
            self._event(events, plugin, before, outcome)
        return PreparedContext(projected_messages, True, ProjectionReport(tuple(events)),
                               self.capabilities)


def prepare_model_request(request, *, context_manager=None, optimizer=None):
    """Prepare once; callers can meter, audit and send this same request."""
    if getattr(request, 'prepared_context', False):
        return request
    if context_manager is not None:
        request = context_manager.prepare_request(request)
    projection = {}
    if optimizer is not None and not callable(getattr(optimizer, 'prepare', None)):
        optimizer = resolve_context_optimizer(optimizer)
    if optimizer is not None:
        prepared = optimizer.prepare(list(request.messages))
        request = replace(request, messages=tuple(prepared.messages))
        projection = {
            'phase': 'final_request',
            'handled': prepared.handled,
            'capabilities': asdict(prepared.capabilities),
            'report': prepared.report.as_dict(),
            'events': [event.as_dict() for event in prepared.report.events],
        }
    return replace(request, prepared_context=True, context_projection=projection)


def resolve_context_optimizer(value=None, *, enabled=True, plugins=None):
    if isinstance(value, ContextOptimizer):
        return value
    if callable(getattr(value, 'prepare', None)) and callable(
            getattr(value, 'encode_tool_result', None)):
        return value
    if plugins is not None:
        if isinstance(plugins, (str, bytes)) or not isinstance(plugins, (list, tuple)):
            raise TypeError('context_plugins must be a list or tuple')
        names = tuple(plugins)
        if any(not isinstance(name, str) for name in names):
            raise TypeError('context plugin names must be strings')
        if len(set(names)) != len(names):
            raise ValueError('Duplicate context plugin')
        unknown = [name for name in names if name not in ('json', 'output')]
        if unknown:
            raise ValueError(f'Unknown context plugin: {unknown[0]}')
        if not names:
            enabled = False
        elif 'json' in names and (value is None or (isinstance(value, str) and value == 'off')):
            # Explicit JSON is an opt-in; output alone does not select JSON compaction.
            value = 'compact'
        children = tuple(OutputViewPlugin() for name in names if name == 'output')
    else:
        children = ()
    return ContextOptimizer('off' if value is None else value, enabled=enabled, plugins=children)


def prepare_projection(messages, view):
    """Bridge old adapters without making them know plugin implementations."""
    prepare = getattr(view, 'prepare', None)
    if callable(prepare):
        prepared = prepare(messages)
        if prepared.handled:
            return prepared.messages, 'off'
    return messages, view
