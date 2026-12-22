"""CLI selection of the sole three-file configuration directory."""
from nova.core.limits import DEFAULT_LIMITS
import sys

from nova.model.schema import MODEL_OVERRIDE_FIELDS, RUN_FIELDS, normalize_retention_config, read_layer

FIELDS = RUN_FIELDS | MODEL_OVERRIDE_FIELDS


def parse_args(parser, model_parsers, argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    aliases = {'context_notes': 'no_context_notes', 'usage': 'no_usage'}
    explicit = {aliases.get(word.split('=', 1)[0][2:].replace('-', '_'),
                            word.split('=', 1)[0][2:].replace('-', '_'))
                for word in argv if word.startswith('--')}
    args.cli_options = frozenset(explicit)
    args.config_sources = {key: 'cli' if key in explicit else 'default'
                           for key in sorted(FIELDS | {'home'}) if hasattr(args, key)}
    from nova.directories import configure
    configure(args)
    settings = args.config_dir / 'settings.toml'
    args.retention = normalize_retention_config(None)
    if settings.is_file():
        values = read_layer(settings, {'selection', 'compaction', 'fallback', 'retention', *RUN_FIELDS})
        if 'retention' in values:
            args.retention = normalize_retention_config(values['retention'])
        for key, value in values.items():
            if key not in RUN_FIELDS:
                continue
            if key in ('memory_review_interval', 'memory_review_enabled', 'memory_text_model',
                       'memory_laya_url', 'memory_laya_credential_env',
                       'memory_selector_debug', 'memory_selector_route'):
                continue  # Ignored legacy keys from removed memory selector routes.
            if key == 'session_models':
                if type(value) is not list or any(type(item) is not str for item in value):
                    raise ValueError('session_models must be an array of profile identifiers')
                continue  # UI visibility only; never a model authorization filter.
            elif key == 'context_plugins':
                from nova.model.context_optimizer import resolve_context_optimizer
                if type(value) is not list or any(type(item) is not str for item in value):
                    raise ValueError('context_plugins must be an array of plugin names')
                resolve_context_optimizer(plugins=value)
            elif key == 'tool_result_view':
                from nova.model.context_optimizer import resolve_context_optimizer
                resolve_context_optimizer(value)
            elif key == 'context_profile':
                from nova.context.contracts import resolve_context_profile
                resolve_context_profile(value)
            elif key == 'no_context_notes':
                if type(value) is not bool:
                    raise ValueError(f'{key} must be a boolean')
            else:
                import math
                default = getattr(args, key, None)
                expected = float if type(default) is float else int
                if (type(value) not in ((int, float) if expected is float else (int,))
                        or not math.isfinite(value)
                        or (key != 'context_offset' and value < 0)):
                    raise ValueError(f'{key} must be a valid number')
            if key not in explicit and hasattr(args, key):
                setattr(args, key, value)
                args.config_sources[key] = 'config'
    return args


def startup(store, session, args, *, model_spec=None, context_manager=None):
    """Safe diagnostic subset; never print environment values, endpoints or prompts."""
    from nova.capabilities import RuntimeCapabilities
    caps = RuntimeCapabilities.from_namespace(args)
    info = store.session_info(session)
    return {
        'session': session, 'workspace': info['workspace'],
        'home': str(caps.home) if caps.home is not None else None,
        'persona_id': info['persona_id'],
        'files_dir': info.get('files_dir'), 'runtime_dir': info.get('runtime_dir'),
        'config': str(getattr(args, 'config_dir', None)),
        'model': getattr(model_spec, 'model_id', None),
        'context_window': getattr(model_spec, 'context_window', getattr(args, 'context_window', 128000)),
        'max_tokens': getattr(model_spec, 'max_tokens', getattr(args, 'max_tokens', 4096)),
        'context_safety': getattr(model_spec, 'context_safety', getattr(args, 'context_safety', 2048)),
        'tool_batch_chars': getattr(args, 'tool_batch_chars', DEFAULT_LIMITS.tool_batch_chars),
        'file_read_chars': getattr(args, 'file_read_chars', DEFAULT_LIMITS.file_read_chars),
        'code_run_chars': getattr(args, 'code_run_chars', DEFAULT_LIMITS.code_run_chars),
        'tool_result_view': getattr(args, 'tool_result_view', 'off'),
        'context_plugins': list(getattr(args, 'context_plugins', None) or []),
        'file_writes': caps.enable_file_writes, 'code_run': caps.enable_code_run,
        'web': caps.enable_web,
        'gui': caps.enable_gui,
        'codegraph': caps.enable_codegraph,
        'projects': caps.enable_projects,
        'skills': caps.enable_skills,
        'approval_mode': caps.approval_mode,
        'file_scope': caps.file_scope,
        'trusted_paths': list(caps.trusted_paths),
        'sources': getattr(args, 'config_sources', {}),
        'context_budget': getattr(context_manager, 'budget_diagnostic', None),
    }
