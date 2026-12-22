"""Host-bound, paged history tools. Historical content is not authority."""
from nova.tools.registry import Tool
from nova.tools.trust import bind_tools


def context_tools(store, session, *, cross_session=False):
    history_available = cross_session
    async def context_find(arguments, context):
        return store.context_find(session, cross_session=history_available, **arguments)

    scope_enum = ['current', 'all'] if history_available else ['current']
    find_tool = Tool('context_find', context_find, may_have_effect=False, concurrent_safe=True,
        description='Full-text search or list messages, calls, runs and delegations; follow hits with context_page or subagent_wait(view="output"). '
                    'Substring fallback runs only when the full-text index returns 0 hits (not exhaustive substring match; use exact identifiers or filter by run_id/role to list).'
                    + (' scope="all" searches across sessions.' if history_available else ''),
        schema={'type': 'object', 'properties': {
            'run_id': {'type': 'string', 'maxLength': 200},
            'tool_name': {'type': 'string', 'maxLength': 200},
            'query': {'type': 'string', 'maxLength': 200},
            'scope': {'type': 'string', 'enum': scope_enum},
            'role': {'type': 'string', 'enum': ['user', 'assistant', 'tool', 'system']},
            'cursor': {'type': 'integer', 'minimum': 0},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 50}},
            'additionalProperties': False})

    async def context_page(arguments, context):
        from nova.core.output_boundary import encoded, ENVELOPE_CHARS
        from nova.core.types import ToolResult
        page = store.context_page(session, arguments['record_id'],
                                  offset=arguments.get('offset', 0), limit=arguments.get('limit', 4000),
                                  cross_session=history_available)
        limit = getattr(context, 'output_limit', None)
        if limit is None or 'text' not in page:
            return page
        text = page['text']
        offset = min(arguments.get('offset', 0), page['total_chars'])
        lo, hi = 0, min(len(text), limit)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            candidate = {**page, 'text': text[:mid],
                         'next_offset': offset + mid, 'has_more': True}
            if (len(encoded(text[:mid])) - 2 <= limit
                    and len(encoded(candidate)) <= limit + ENVELOPE_CHARS):
                lo = mid
            else:
                hi = mid - 1
        page = {**page, 'text': text[:lo], 'next_offset': offset + lo,
                'has_more': page['has_more'] or lo < len(text)}
        return ToolResult(page, output_chars=max(len(encoded(page['text'])) - 2,
                          max(0, len(encoded(page)) - ENVELOPE_CHARS)))
    page_tool = Tool('context_page', context_page,
        may_have_effect=False, concurrent_safe=True,
        description='Read authorized history page by message ID, call_id, run_id or facts:<run_id> (defaults: offset=0, limit=4000).',
        schema={
            'type': 'object', 'properties': {
                'record_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'offset': {'type': 'integer', 'minimum': 0},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 16000}},
            'required': ['record_id'], 'additionalProperties': False},
        guidance=('按消息ID/call_id/run_id/facts:<run_id>回读'
                  + ('（支持跨会话，以 source.session_id 区分来源）' if history_available else '（仅本会话）')
                  + '；has_more=true 按 next_offset 续页拼接。',))
    return bind_tools([find_tool, page_tool], 'workspace_read')


def history_context_plugin(store, session, *, cross_session=False):
    """Self-contained history recall plugin (`context_find`, `context_page`, optional SQL guidance)."""
    from nova.core.plugins import PluginSpec, PromptContribution, ToolGroupSpec
    from nova.tools.history import HISTORY_DATABASE_GUIDANCE
    prompts = (
        (PromptContribution('history_database', HISTORY_DATABASE_GUIDANCE,
                            required_tools={'code_run', 'context_page'}),)
        if cross_session else ()
    )
    return PluginSpec(
        'history.context',
        tools=tuple(context_tools(store, session, cross_session=cross_session)),
        prompts=prompts,
        tool_groups=(
            ToolGroupSpec(
                'history',
                '搜索与分页回读会话历史及超长归档输出',
                ('context_find', 'context_page'),
            ),
        ),
    )
