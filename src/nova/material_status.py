"""Joint read-only context note diagnostics."""


def material_status(store, session, *, limit=50):
    checkpoint = store.context_checkpoint(session)
    return {
        'sequence_scope': 'session_events',
        'note': {k: checkpoint[k] for k in ('version', 'through_seq', 'trimmed_seq')},
        'memory': {'runs': [], 'has_more': False, 'publication': 'direct_tool'},
    }
