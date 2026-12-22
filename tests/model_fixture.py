"""Synthetic three-file configuration for tests; never uses user credentials."""
import json
from pathlib import Path


def data():
    return {'channels': {'gateway': {'base_url': 'http://localhost:12345/v1'}},
            'models': {'main': {'channel': 'gateway', 'model_id': 'main-model',
                'protocol': 'oai_chat', 'context_window': 128000,
                'max_tokens': 1024, 'parameters': {'stream_usage': False}},
                'note': {'channel': 'gateway', 'model_id': 'note-model',
                'protocol': 'oai_chat', 'context_window': 64000}},
            'selection': {'main': 'main'}}


def toml(value):
    lines = []
    def table(items, prefix=()):
        if prefix:
            lines.append('[' + '.'.join(json.dumps(key) for key in prefix) + ']')
        for key, item in items.items():
            if not isinstance(item, dict):
                lines.append(json.dumps(key) + ' = ' + json.dumps(item))
        for key, item in items.items():
            if isinstance(item, dict):
                table(item, (*prefix, key))
    table(value)
    return '\n'.join(lines) + '\n'


def write_config(root, config=None, *, key='synthetic-test-key'):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    config = data() if config is None else config
    channels = {name: {**channel, 'api_key': key}
                for name, channel in config['channels'].items()}
    layers = {'channels': {'channels': channels},
              'models': {k: v for k, v in config.items() if k in ('models', 'tags', 'defaults')},
              'settings': {k: v for k, v in config.items() if k not in ('channels', 'models', 'tags', 'defaults', 'run')}}
    layers['settings'].update(config.get('run', {}))
    for name, layer in layers.items():
        (root / (name + '.toml')).write_text(toml(layer), encoding='utf-8')
    return root


def resolved(config=None):
    from nova.model.profiles import parse_model_config
    from nova.model.resolve import resolve_model
    return resolve_model(parse_model_config(data() if config is None else config))


def cli_config(root, *, base_url='http://localhost:12345/v1', key='synthetic-test-key'):
    config = data()
    config['channels']['gateway']['base_url'] = base_url
    config['models']['main']['model_id'] = 'fixture'
    # These transport/CLI fixtures count foreground requests, not semantic review calls.
    config['memory_review_enabled'] = False
    return ('--config-dir', str(write_config(Path(root) / 'fixture-config', config, key=key)))
