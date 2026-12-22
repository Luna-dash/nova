"""Standalone deterministic memory health reporting and legacy file migration helpers.

Kept cycle-free (zero imports from ``nova.memory``): ``Memory`` passes its constants,
validated codecs, and lock-protected storage callbacks in.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import shutil
from typing import Any, Callable, Mapping, Sequence

from nova.fts import relaxed_terms


@dataclass(frozen=True, slots=True)
class HealthLimits:
    kinds: tuple[str, ...]
    body_limits: Mapping[str, int]
    soft_token_targets: Mapping[str, int]
    max_pinned_entries: int
    max_pinned_body_chars: int
    soft_pinned_token_target: int
    soft_tidy_threshold: int
    catalog_max_entries: int
    stale_unused_days: int


@dataclass(frozen=True, slots=True)
class LegacyMigrationCodec:
    id_re: re.Pattern[str]
    project_legacy_re: re.Pattern[str]
    legacy_meta_files: frozenset[str]
    backup_dir: str
    body_limits: Mapping[str, int]
    max_title_chars: int
    max_summary_chars: int
    max_tags: int
    max_tag_chars: int
    slugify_id: Callable[..., str]
    validate_entry_fields: Callable[..., dict[str, Any]]
    render_entry: Callable[[dict[str, Any], str], bytes]
    parse_entry: Callable[..., dict[str, Any]]
    is_link: Callable[[Path], bool]
    atomic_write_bytes: Callable[[Path, bytes], None]


def compute_health_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    root: Path,
    index_path: Path,
    sync_info: Mapping[str, Any],
    journal_ops: int,
    limits: HealthLimits,
    estimate_body_tokens: Callable[[str], int],
    entry_applicability: Callable[..., str],
    parse_iso_utc: Callable[[str], datetime],
    compute_salience: Callable[..., float] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the deterministic memory health report from index rows without touching SQLite or locks."""
    current_now = now or datetime.now(timezone.utc)
    stale_cutoff = current_now - timedelta(days=limits.stale_unused_days)

    active = [r for r in rows if not r['archived']]
    archived = [r for r in rows if r['archived']]
    by_kind = {k: 0 for k in limits.kinds}
    by_scope: dict[str, int] = {}
    workspaces: dict[str, str] = {}
    near_limit: list[dict[str, Any]] = []
    over_soft_target: list[dict[str, Any]] = []
    expired_entries: list[dict[str, Any]] = []
    recheck_entries: list[dict[str, Any]] = []
    stale_unused: list[dict[str, Any]] = []
    pinned_count = 0

    for r in rows:
        if r['scope'].startswith('project:') and r['workspace_name']:
            workspaces[r['scope']] = r['workspace_name']

    for r in active:
        by_kind[r['kind']] = by_kind.get(r['kind'], 0) + 1
        by_scope[r['scope']] = by_scope.get(r['scope'], 0) + 1
        body_len = len(r['body'])
        body_tokens = estimate_body_tokens(r['body'])
        if r['pinned']:
            pinned_count += 1
            limit = limits.max_pinned_body_chars
            soft_target = limits.soft_pinned_token_target
        else:
            limit = limits.body_limits[r['kind']]
            soft_target = limits.soft_token_targets[r['kind']]
        if body_len >= int(limit * 0.85):
            near_limit.append({'id': r['id'], 'chars': body_len, 'limit': limit})
        if body_tokens > soft_target:
            over_soft_target.append({
                'id': r['id'], 'tokens': body_tokens, 'target': soft_target,
                'chars': body_len, 'kind': r['kind'],
            })
        app = entry_applicability(r['validity_check'] or '', r['valid_until'] or '', now=current_now)
        if app == 'expired':
            expired_entries.append({'id': r['id'], 'title': r['title'], 'valid_until': r['valid_until']})
        elif app == 'recheck':
            recheck_entries.append({'id': r['id'], 'title': r['title'], 'validity_check': r['validity_check']})
        if not r['pinned']:
            activity = r['last_used_at'] or r['updated_at']
            try:
                if parse_iso_utc(activity) <= stale_cutoff:
                    stale_unused.append({
                        'id': r['id'], 'title': r['title'],
                        'updated_at': r['updated_at'], 'last_used_at': r['last_used_at'],
                        'hit_count': int(r['hit_count'] or 0),
                    })
            except ValueError:
                pass

    low_salience_evicted: list[dict[str, Any]] = []
    if compute_salience is not None and len(active) > limits.catalog_max_entries:
        scored = []
        for r in active:
            app = entry_applicability(r['validity_check'] or '', r['valid_until'] or '', now=current_now)
            score = compute_salience(
                kind=r['kind'],
                scope=r['scope'],
                applicability=app,
                hit_count=int(r['hit_count'] or 0),
                updated_at=r['updated_at'] or '',
                last_used_at=r['last_used_at'] or '',
                now=current_now,
            )
            scored.append((r, score))
        scored.sort(key=lambda item: (0 if item[0]['pinned'] else 1, -round(item[1], 6) if not item[0]['pinned'] else 0.0, item[0]['id']))
        for r, score in scored[limits.catalog_max_entries:]:
            low_salience_evicted.append({
                'id': r['id'],
                'title': r['title'],
                'scope': r['scope'],
                'salience': round(score, 4),
                'hit_count': int(r['hit_count'] or 0),
            })

    # Detect near-duplicate active entries by Jaccard token overlap on title+summary+tags+aliases.
    duplicates: list[dict[str, Any]] = []
    token_sets = []
    for r in active:
        toks = {
            t.casefold()
            for t in relaxed_terms(
                r['title'] + ' ' + r['summary'] + ' '
                + ' '.join(json.loads(r['tags_json'])) + ' ' + ' '.join(json.loads(r['aliases_json']))
            )
        }
        token_sets.append((r, toks))
    for i in range(len(token_sets)):
        r1, t1 = token_sets[i]
        if not t1:
            continue
        for j in range(i + 1, len(token_sets)):
            r2, t2 = token_sets[j]
            if not t2 or r1['scope'] != r2['scope']:
                continue
            overlap = len(t1 & t2) / len(t1 | t2)
            if overlap >= 0.6:
                duplicates.append({
                    'a': r1['id'], 'b': r2['id'],
                    'titles': [r1['title'], r2['title']],
                    'similarity': round(overlap, 2),
                })

    return {
        'root': str(root),
        'index_path': str(index_path),
        'active_count': len(active),
        'archived_count': len(archived),
        'pinned_count': pinned_count,
        'pinned_limit': limits.max_pinned_entries,
        'by_kind': by_kind,
        'by_scope': by_scope,
        'workspaces': workspaces,
        'soft_limit': limits.soft_tidy_threshold,
        'body_limits': dict(limits.body_limits),
        'soft_token_targets': dict(limits.soft_token_targets),
        'soft_pinned_token_target': limits.soft_pinned_token_target,
        'catalog_cap': limits.catalog_max_entries,
        'consider_tidy': len(active) > limits.soft_tidy_threshold,
        'legacy_files': sync_info['legacy_files'],
        'warnings': sync_info['warnings'],
        'near_limit': near_limit,
        'over_soft_target': over_soft_target,
        'expired_entries': expired_entries,
        'recheck_entries': recheck_entries,
        'stale_unused': stale_unused,
        'low_salience_evicted': low_salience_evicted,
        'possible_duplicates': duplicates,
        'journal_ops': journal_ops,
    }


def run_legacy_migration(
    root: Path,
    *,
    archive_dir: Path,
    now_iso: str,
    apply: bool,
    codec: LegacyMigrationCodec,
    resolve_entry_path: Callable[[str], Path],
) -> tuple[dict[str, Any], bool]:
    """Plan (and optionally apply with backup) migration of legacy L0-L3 memory files.

    Caller MUST hold ``Memory._lock`` and call ``Memory.sync()`` when the second tuple item is True.
    """
    planned: list[dict[str, Any]] = []
    legacy_paths: list[Path] = []
    skipped: list[str] = []

    used_ids = {p.stem for p in root.glob('*.md') if codec.id_re.fullmatch(p.stem)}
    if archive_dir.is_dir():
        used_ids |= {p.stem for p in archive_dir.glob('*.md') if codec.id_re.fullmatch(p.stem)}

    def add_plan(
        entry_id: str,
        kind: str,
        scope: str,
        title: str,
        summary: str,
        tags: list[str],
        basis: str,
        body: str,
        source_file: str,
    ) -> None:
        safe_id = (
            entry_id
            if codec.id_re.fullmatch(entry_id) and entry_id not in used_ids
            else codec.slugify_id(kind, title or entry_id, used_ids)
        )
        used_ids.add(safe_id)
        trimmed_body = body[:codec.body_limits[kind]]
        validated = codec.validate_entry_fields(
            entry_id=safe_id, kind=kind, scope=scope, title=title[:codec.max_title_chars],
            summary=summary[:codec.max_summary_chars], tags=tags[:codec.max_tags], basis=basis,
            body=trimmed_body, check_secrets=False,
        )
        meta = {**validated, 'updated_at': now_iso}
        raw = codec.render_entry(meta, validated['body'])
        planned.append({
            'id': safe_id, 'kind': kind, 'scope': scope,
            'title': validated['title'], 'summary': validated['summary'],
            'tags': validated['tags'], 'basis': basis,
            'source': source_file, 'bytes': len(raw), 'raw': raw,
        })

    rules_lines: list[str] = []
    insight = root / 'global_mem_insight.txt'
    if insight.is_file() and not codec.is_link(insight):
        legacy_paths.append(insight)
        in_rules = False
        for line in insight.read_text(encoding='utf-8-sig').splitlines():
            stripped = line.strip()
            if stripped.startswith('['):
                in_rules = stripped == '[RULES]'
                continue
            if in_rules and stripped:
                if any(obsolete in stripped for obsolete in ('写前读L0', '候选与审批', 'L1/L2/L3')):
                    continue
                rules_lines.append(stripped)

    global_mem = root / 'global_mem.txt'
    if global_mem.is_file() and not codec.is_link(global_mem):
        legacy_paths.append(global_mem)
        sections: dict[str, list[str]] = {}
        current_sec = None
        for line in global_mem.read_text(encoding='utf-8-sig').splitlines():
            stripped = line.strip()
            if re.fullmatch(r'\[[A-Z0-9_]+\]', stripped):
                current_sec = stripped[1:-1]
                sections.setdefault(current_sec, [])
            elif current_sec and stripped:
                sections[current_sec].append(line.rstrip())

        section_meta = {
            'ENVIRONMENT': ('fact-environment', '本机开发环境与基础工具', 'Windows/Python/pwsh/Everything/pnpm/Git/WSL/Chrome 环境事实', ['windows', 'python', 'pnpm', 'git', 'wsl']),
            'WORKSPACES': ('fact-workspaces', '本机常用项目与工作区路径', 'NOVA、DSH Desktop、AutoClaw 等目录与配置路径', ['workspaces', 'nova', 'paths']),
            'NETWORK': ('fact-network', '本机代理与 VPS SSH 网络配置', 'v2rayN 10808、la/sv/tokyo SSH 别名与跳板复核规则', ['network', 'proxy', 'ssh', 'vps']),
            'SERVICES': ('fact-services', '远程节点服务部署与归属拓扑', 'LA/Tokyo/Vercel/instabox 服务分布与更新分类', ['services', 'docker', 'tokyo', 'la']),
            'CREDENTIALS_ACCESS': ('fact-credentials-access', '凭据访问边界与云权限限制', 'SSH 私钥只引用不读正文、AWS CLI 默认权限限制', ['credentials', 'ssh', 'aws']),
        }
        for sec, lines in sections.items():
            if not lines:
                continue
            if sec == 'AGREEMENTS':
                rules_lines.extend(lines)
                continue
            body = '\n'.join(lines)
            if sec == 'WORKSPACES':
                body = body.replace('源码：`src\\nova`', '源码：`nova\\src\\nova`').replace('源码：src\\nova', '源码：nova\\src\\nova')
            if sec in section_meta:
                eid, title, summary, tags = section_meta[sec]
            else:
                eid = codec.slugify_id('fact', sec)
                title = sec.replace('_', ' ').title()
                summary = lines[0].lstrip('- ').strip()[:codec.max_summary_chars]
                tags = [sec.casefold()[:codec.max_tag_chars]]
            add_plan(eid, 'fact', 'global', title, summary, tags, 'verified', body, 'global_mem.txt')

    if rules_lines:
        deduped = list(dict.fromkeys(line.strip() for line in rules_lines if line.strip()))
        add_plan(
            'pref-core-rules', 'preference', 'global',
            '核心操作铁律与记忆约定',
            '失败先查原始状态、逐项验收、密钥只引用位置、不可逆操作先确认',
            ['rules', 'safety', 'verification'],
            'user',
            '\n'.join(deduped),
            'global_mem_insight.txt + global_mem.txt',
        )

    for meta_name in ('memory_management_sop.md', 'memory_cleanup_sop.md'):
        candidate = root / meta_name
        if candidate.is_file() and not codec.is_link(candidate):
            legacy_paths.append(candidate)
            skipped.append(meta_name)

    for path in sorted(root.glob('*.md')):
        name = path.name
        if name in codec.legacy_meta_files or codec.is_link(path):
            continue
        raw = path.read_bytes()
        try:
            codec.parse_entry(raw, expected_id=path.stem, archived=False)
            continue  # Already a valid atomic memory file.
        except ValueError:
            pass
        text = raw.decode('utf-8-sig').replace('\r\n', '\n').strip()
        if not text:
            continue
        legacy_paths.append(path)
        proj_match = codec.project_legacy_re.match(name)
        if proj_match:
            sha12, stem = proj_match.groups()
            kind, scope = 'project', f'project:{sha12}'
            eid = codec.slugify_id('project', f'{sha12}-{stem}')
        else:
            kind, scope = 'playbook', 'global'
            stem = re.sub(r'_sop$', '', path.stem)
            eid = codec.slugify_id('playbook', stem, used_ids)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        title = lines[0].lstrip('#').strip()[:codec.max_title_chars] if lines else stem
        applicable = next((ln.lstrip('-* ').strip() for ln in lines[1:]
                           if ln.lstrip('-* ').startswith('适用：')), None)
        summary_src = applicable or next(
            (ln.lstrip('-* ').strip() for ln in lines[1:] if not ln.startswith('#')), title)
        summary = summary_src[:codec.max_summary_chars]
        tags = [t for t in re.split(r'[^a-z0-9]+', stem.casefold()) if t][:codec.max_tags] or [kind]
        migrated_text = (
            text
            .replace('遵守 memory_management_sop.md 和宿主记忆工具流程',
                     '通过宿主记忆工具（memory_write）流程管理')
            .replace('按当前 NOVA 的 memory_offer / memory_commit 流程发布，候选入箱不代表正式记住；',
                     '按当前 NOVA 的 memory_write 审批流程发布；')
        )
        body = migrated_text[:codec.body_limits[kind]]
        add_plan(eid, kind, scope, title, summary, tags, 'verified', body, name)

    backup_dir = root / codec.backup_dir
    result = {
        'applied': False,
        'backup_dir': str(backup_dir),
        'legacy_files': [p.name for p in legacy_paths],
        'retired_meta_files': skipped,
        'planned': [{k: v for k, v in item.items() if k != 'raw'} for item in planned],
    }
    if not apply or not legacy_paths:
        return result, False

    if codec.is_link(backup_dir):
        raise ValueError('link_denied')
    backup_dir.mkdir(exist_ok=True)
    for src in legacy_paths:
        dst = backup_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
    for item in planned:
        target = resolve_entry_path(item['id'])
        codec.atomic_write_bytes(target, item['raw'])
    for src in legacy_paths:
        if src.exists():
            src.unlink()
    result['applied'] = True
    return result, True
