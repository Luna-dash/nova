"""Configurable subagent scenario presets bound to fixed capability bases.

Permission boundaries always belong to the two fixed bases (`research` and `general`).
Scenarios live only in the user's trusted `config_dir`, never discovered from workspaces.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re

BASE_ROLES = ('research', 'general')
SCENARIOS_FILENAME = 'subagent_scenarios.json'
SCENARIOS_VERSION = 1
MAX_SCENARIOS_FILE_BYTES = 256 * 1024

MAX_SCENARIOS = 12
MAX_ID_LEN = 48
MAX_NAME_LEN = 40
MAX_WHEN_LEN = 160
MAX_PROMPT_LEN = 2000

_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,47}$')
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')
_ALLOWED_KEYS = frozenset({'id', 'name', 'base', 'enabled', 'when', 'prompt', 'model'})

DEFAULT_SCENARIOS: tuple[dict, ...] = (
    {
        'id': 'codebase_recon',
        'name': '目录与代码摸底',
        'base': 'research',
        'enabled': True,
        'when': '陌生目录/大模块需多轮跨文件查调用链或落点时用（已知路径单点直接查）',
        'prompt': (
            '专注广度摸底与精准定位：先用 list_files / search_text / code_navigate 铺开候选面，'
            '再只读命中片段，避免通读整文件；结论按「路径:行号 —— 事实说明」列出关键结构与依赖，'
            '未找到则交代搜过的模式与范围，不做改动也不提主观改造建议。'
        ),
        'model': None,
    },
    {
        'id': 'web_research',
        'name': '联网与资料深研',
        'base': 'research',
        'enabled': True,
        'when': '需多源联网查证、核对官方文档或横向对比外部方案时用',
        'prompt': (
            '专注资料核实与多源调研：优先用 web_search 查线索、web_fetch 核实正文（动态页面可试 mode="rendered"，整站摸底可用 web_map）；'
            '官方文档、一手源码与实测结果优先于二手转述；明确区分已证实事实（附出处 URL 或文件路径）与推断/未查到项，'
            '遇明确验证码或登录墙及时停手如实汇报，必要时用 output_read 续读超长归档内容。'
        ),
        'model': None,
    },
    {
        'id': 'independent_review',
        'name': '独立审校验收',
        'base': 'research',
        'enabled': True,
        'when': '改动或定稿后需独立视角挑错、查遗漏或对照需求验收时用',
        'prompt': (
            '保持独立审校视角，不顺从主线预设立场：直接核对原始需求、改动文件或交付产物；'
            '按「阻断 / 重要 / 建议」分级列出缺陷、逻辑漏洞与未覆盖边界，每条附精确路径行号或原文摘录；'
            '未发现问题也需说明实际核查范围，不修改文件。'
        ),
        'model': None,
    },
    {
        'id': 'scoped_delivery',
        'name': '独立实施交付',
        'base': 'general',
        'enabled': True,
        'when': '可划清文件边界的独立并行改码、批量文档或脚本分析自检时用',
        'prompt': (
            '在划定的文件与权限边界内端到端完成实施与自检：改码或写脚本后尽量运行针对性验证并核实真实输出，'
            '如实汇报改动文件、验证命令与结果、未覆盖项和阻塞；严禁越界修改未分配的文件。'
        ),
        'model': None,
    },
)


def default_scenarios() -> list[dict]:
    return [deepcopy(item) for item in DEFAULT_SCENARIOS]


def scenarios_path(config_dir) -> Path | None:
    if config_dir is None:
        return None
    return Path(config_dir) / SCENARIOS_FILENAME


def scenario_limits() -> dict:
    return {
        'max_scenarios': MAX_SCENARIOS,
        'max_id_len': MAX_ID_LEN,
        'max_name_len': MAX_NAME_LEN,
        'max_when_len': MAX_WHEN_LEN,
        'max_prompt_len': MAX_PROMPT_LEN,
    }


def validate_scenarios(items, *, available_models=None) -> list[dict]:
    if not isinstance(items, list):
        raise ValueError('scenarios must be a list')
    if len(items) > MAX_SCENARIOS:
        raise ValueError(f'At most {MAX_SCENARIOS} subagent scenarios are allowed')
    seen_ids: set[str] = set()
    allowed_models = set(available_models) if available_models is not None else None
    result: list[dict] = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise ValueError(f'Scenario #{index + 1} must be an object')
        unknown = set(raw) - _ALLOWED_KEYS
        if unknown:
            raise ValueError(f'Unknown scenario fields: {", ".join(sorted(unknown))}')
        ident = raw.get('id')
        if not isinstance(ident, str) or not _ID_RE.fullmatch(ident.strip()):
            raise ValueError(
                'Scenario id must be 1-48 lowercase ASCII letters, digits, _ or - starting with a letter/digit'
            )
        ident = ident.strip()
        if ident in seen_ids:
            raise ValueError(f'Duplicate scenario id: {ident}')
        seen_ids.add(ident)

        name = raw.get('name')
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f'Scenario {ident}: name must be nonempty text')
        name = ' '.join(_CTRL_RE.sub(' ', name).split())
        if not name:
            raise ValueError(f'Scenario {ident}: name must be nonempty text')
        if len(name) > MAX_NAME_LEN:
            raise ValueError(f'Scenario {ident}: name exceeds {MAX_NAME_LEN} chars')

        base = raw.get('base')
        if base not in BASE_ROLES:
            raise ValueError(f'Scenario {ident}: base must be research or general')

        enabled = raw.get('enabled', True)
        if type(enabled) is not bool:
            raise ValueError(f'Scenario {ident}: enabled must be a boolean')

        when = raw.get('when')
        if not isinstance(when, str) or not when.strip():
            raise ValueError(f'Scenario {ident}: when must be nonempty text')
        when = ' '.join(_CTRL_RE.sub(' ', when).split())
        if not when:
            raise ValueError(f'Scenario {ident}: when must be nonempty text')
        if len(when) > MAX_WHEN_LEN:
            raise ValueError(f'Scenario {ident}: when exceeds {MAX_WHEN_LEN} chars')

        prompt = raw.get('prompt', '')
        if not isinstance(prompt, str):
            raise ValueError(f'Scenario {ident}: prompt must be text')
        prompt = prompt.strip()
        if len(prompt) > MAX_PROMPT_LEN:
            raise ValueError(f'Scenario {ident}: prompt exceeds {MAX_PROMPT_LEN} chars')

        model = raw.get('model')
        if model is not None:
            if not isinstance(model, str):
                raise ValueError(f'Scenario {ident}: model must be a model profile id or null')
            model = model.strip() or None
        if model is not None and allowed_models is not None and model not in allowed_models:
            raise ValueError(f'Scenario {ident}: unknown model profile "{model}"')

        result.append({
            'id': ident,
            'name': name,
            'base': base,
            'enabled': enabled,
            'when': when,
            'prompt': prompt,
            'model': model,
        })
    return result


def _is_link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            return True
        st = os.lstat(path)
        return bool(getattr(st, 'st_file_attributes', 0) & 0x400)
    except OSError:
        return False


def _read_scenarios_file(path: Path) -> list[dict]:
    if _is_link_or_reparse(path):
        raise ValueError('subagent_scenarios.json must be a regular file, not a symlink')
    size = path.stat().st_size
    if size > MAX_SCENARIOS_FILE_BYTES:
        raise ValueError(f'subagent_scenarios.json exceeds {MAX_SCENARIOS_FILE_BYTES} bytes')
    raw = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(raw, dict):
        version = raw.get('version', SCENARIOS_VERSION)
        if version != SCENARIOS_VERSION:
            raise ValueError(f'Unsupported subagent_scenarios.json version: {version}')
        items = raw.get('scenarios')
    else:
        items = raw
    return validate_scenarios(items)


def load_scenarios(config_dir) -> list[dict]:
    """Load configured scenarios from config_dir, falling back to built-in defaults."""
    path = scenarios_path(config_dir)
    if path is None or (not path.exists() and not path.is_symlink()):
        return default_scenarios()
    try:
        return _read_scenarios_file(path)
    except (OSError, ValueError, TypeError):
        return default_scenarios()


def read_scenarios_state(config_dir) -> dict:
    path = scenarios_path(config_dir)
    exists = bool(path is not None and (path.exists() or path.is_symlink()))
    customized = False
    corrupted = False
    error = None
    if exists:
        try:
            scenarios = _read_scenarios_file(path)
            customized = True
        except (OSError, ValueError, TypeError) as exc:
            scenarios = default_scenarios()
            corrupted = True
            error = str(exc)
    else:
        scenarios = default_scenarios()
    return {
        'scenarios': scenarios,
        'customized': customized,
        'corrupted': corrupted,
        'error': error,
        'defaults': default_scenarios(),
        'limits': scenario_limits(),
    }


def save_scenarios(config_dir, items, *, available_models=None) -> dict:
    path = scenarios_path(config_dir)
    if path is None:
        raise ValueError('config_dir is required to save subagent scenarios')
    if _is_link_or_reparse(path):
        raise ValueError('subagent_scenarios.json must be a regular file, not a symlink')
    validated = validate_scenarios(items, available_models=available_models)
    from nova.personas import atomic_text
    payload = {'version': SCENARIOS_VERSION, 'scenarios': validated}
    atomic_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + '\n')
    return read_scenarios_state(config_dir)


def reset_scenarios(config_dir) -> dict:
    path = scenarios_path(config_dir)
    if path is not None and (path.is_file() or path.is_symlink()):
        path.unlink()
    return read_scenarios_state(config_dir)


def enabled_scenarios(scenarios, *, can_write: bool = True, has_web_research: bool = True) -> list[dict]:
    out = []
    for item in scenarios or ():
        if not item.get('enabled', True):
            continue
        if not can_write and item.get('base') == 'general':
            continue
        if not has_web_research and item.get('id') == 'web_research':
            continue
        out.append(item)
    return out


def find_scenario(scenarios, scenario_id: str | None) -> dict | None:
    if not scenario_id:
        return None
    for item in scenarios or ():
        if item.get('id') == scenario_id:
            return item
    return None


def scenario_catalog_lines(scenarios) -> tuple[str, ...]:
    lines = []
    for item in scenarios or ():
        if not item.get('enabled', True):
            continue
        lines.append(f"- {item['id']} [{item['base']}] {item['name']}：{item['when']}")
    return tuple(lines)
