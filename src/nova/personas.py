"""Explicit trusted persona library; never discovered from workspace files."""
from dataclasses import dataclass, asdict
import hashlib
from importlib.resources import files

BUILTIN_PERSONAS = {'xiaomajiang': 'xiaomajiang.toml'}
import json
from pathlib import Path
import re
import tomllib

from nova.atomic_io import atomic_text

DEFAULT_PROMPT = """你是全能助手，融会知识与工具完成研究、写作、编程、数据分析与事务处理。
围绕用户目标选择最直接路径：问答直答，任务在授权内主动推进，能查明不追问，不堆砌流程；表达自然简洁，结论与依据优先，遇阻说明限制。"""


def checked_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value):
        raise ValueError('Persona id must contain 1-64 ASCII letters, digits, _ or -')
    return value


@dataclass(frozen=True)
class Persona:
    id: str
    name: str
    description: str
    prompt: str
    model: str | None = None
    source: str = 'builtin'
    context_offset: int | None = None
    context_trigger: int | None = None

    def info(self):
        result = asdict(self)
        result.pop('prompt')
        result['sha256'] = hashlib.sha256(self.prompt.encode('utf-8')).hexdigest()
        return result


def parse_persona(data, source):
    if not isinstance(data, dict) or set(data) - {'id', 'name', 'description', 'prompt', 'model', 'context_offset', 'context_trigger'}:
        raise ValueError('Unknown persona fields')
    checked_id(data.get('id'))
    for key in ('name', 'prompt'):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f'Persona {key} must be nonempty text')
    if not isinstance(data.get('description', ''), str):
        raise ValueError('Persona description must be text')
    if data.get('model') is not None:
        checked_id(data['model'])
    if data.get('context_offset') is not None and type(data['context_offset']) is not int:
        raise ValueError('Persona context_offset must be an integer')
    if data.get('context_trigger') is not None and (type(data['context_trigger']) is not int or data['context_trigger'] < 4000):
        raise ValueError('Persona context_trigger must be an integer >= 4000')
    return Persona(data['id'], data['name'], data.get('description', ''),
                   data['prompt'], data.get('model'), str(source),
                   data.get('context_offset'), data.get('context_trigger'))


def read_toml(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Missing or linked persona file: {path}')
    if path.stat().st_size > 262144:
        raise ValueError('Persona file exceeds 256 KiB')
    try:
        return tomllib.loads(path.read_text(encoding='utf-8'))
    except tomllib.TOMLDecodeError:
        raise ValueError(f'Invalid persona TOML: {path}') from None


class PersonaLibrary:
    def __init__(self, home):
        self.root = Path(home).resolve() / 'personas'

    def get(self, ident):
        checked_id(ident)
        if ident == 'general':
            return Persona('general', '全能助手', '善用知识与工具完成各类任务', DEFAULT_PROMPT)
        path = self.root / (ident + '.toml')
        if ident in BUILTIN_PERSONAS and not path.exists() and not path.is_symlink():
            resource = files('nova').joinpath('persona_data', BUILTIN_PERSONAS[ident])
            record = parse_persona(tomllib.loads(resource.read_text(encoding='utf-8')), str(resource))
        else:
            record = parse_persona(read_toml(path), path)
        if record.id != ident:
            raise ValueError('Persona filename and id do not match')
        return record

    def default_id(self):
        path = self.root / 'default.toml'
        if not path.exists() and not path.is_symlink():
            return 'general'
        data = read_toml(path)
        if set(data) != {'persona'}:
            raise ValueError('Invalid default persona configuration')
        return self.get(data['persona']).id

    def list(self):
        records = [self.get(ident).info() for ident in ('general', *BUILTIN_PERSONAS)]
        for path in sorted(self.root.glob('*.toml')):
            if path.name not in ('default.toml', 'general.toml') and path.stem not in BUILTIN_PERSONAS:
                records.append(self.get(path.stem).info())
        return records

    def put(self, source, *, replace=False):
        record = parse_persona(read_toml(source), source)
        if record.id in ('general', 'default'):
            raise ValueError('Reserved persona id')
        path = self.root / (record.id + '.toml')
        if (path.exists() or path.is_symlink()) and not replace:
            raise ValueError('Persona already exists; use --replace to edit')
        values = {k: getattr(record, k) for k in ('id', 'name', 'description', 'prompt', 'model', 'context_offset', 'context_trigger')}
        text = '\n'.join(f'{k} = {json.dumps(v, ensure_ascii=False)}'
                         for k, v in values.items() if v is not None) + '\n'
        atomic_text(path, text)
        return self.get(record.id)

    def set_default(self, ident):
        self.get(ident)
        atomic_text(self.root / 'default.toml', 'persona = ' + json.dumps(ident) + '\n')


def library_for(store, args):
    return PersonaLibrary(getattr(args, 'config_dir', getattr(args, 'home', store.path.parent)))
