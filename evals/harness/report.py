"""Aggregate trial records into a Markdown report and compare two suites."""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path


def load(suite_dir: Path):
    suite_dir = Path(suite_dir)
    meta = json.loads((suite_dir / 'suite.json').read_text(encoding='utf-8'))
    records = [json.loads(line) for line in
               (suite_dir / 'results.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
    return meta, [r for r in records if not r.get('dry_run')]


def _mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def _m(record, *path):
    value = record.get('metrics') or {}
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def summarize(records):
    """Overall and per-task aggregates; pass^k means every repeat of a task passed."""
    by_task = defaultdict(list)
    for r in records:
        by_task[r['task']].append(r)

    def agg(rows):
        prompt_vals = [v for r in rows if isinstance((v := _m(r, 'tokens', 'prompt_tokens')), (int, float))]
        cached_vals = [v for r in rows if isinstance((v := _m(r, 'tokens', 'cached_tokens')), (int, float))]
        total_prompt = sum(prompt_vals)
        total_cached = sum(cached_vals)
        cached_ratio = (total_cached / total_prompt) if total_prompt > 0 else None

        costs = [c for r in rows if isinstance((c := _m(r, 'cost', 'estimated')), (int, float))]
        passed_n = sum(1 for r in rows if r.get('passed'))
        cost_per_passed = (
            (sum(costs) / passed_n)
            if (costs and len(costs) == len(rows) and passed_n > 0) else None
        )
        unknown_vals = [u for r in rows if isinstance((u := _m(r, 'unknown_usage_attempts')), int)]

        return {
            'trials': len(rows),
            'passed_trials': passed_n,
            'pass_rate': _mean([1.0 if r.get('passed') else 0.0 for r in rows]),
            'score': _mean([r.get('score') for r in rows]),
            'steps': _mean([_m(r, 'steps') for r in rows]),
            'calls': _mean([_m(r, 'calls') for r in rows]),
            'prompt_tokens': _mean([_m(r, 'tokens', 'prompt_tokens') for r in rows]),
            'completion_tokens': _mean([_m(r, 'tokens', 'completion_tokens') for r in rows]),
            'cached_tokens': _mean([_m(r, 'tokens', 'cached_tokens') for r in rows]),
            'cached_input_ratio': cached_ratio,
            'main_tokens': _mean([_m(r, 'token_breakdown', 'main', 'total_tokens') for r in rows]),
            'delegated_tokens': _mean([_m(r, 'token_breakdown', 'delegated', 'total_tokens') for r in rows]),
            'auxiliary_tokens': _mean([_m(r, 'token_breakdown', 'auxiliary', 'total_tokens') for r in rows]),
            'compaction_attempts': _mean([_m(r, 'compaction', 'attempts') for r in rows]),
            'compaction_published': _mean([_m(r, 'compaction', 'published') for r in rows]),
            'cost': _mean([_m(r, 'cost', 'estimated') for r in rows]),
            'compaction_cost': _mean([_m(r, 'cost', 'auxiliary') for r in rows]),
            'cost_per_passed': cost_per_passed,
            'unknown_usage_attempts': sum(unknown_vals) if unknown_vals else None,
            'wall': _mean([r.get('wall_seconds') for r in rows]),
            'model_s': _mean([_m(r, 'timing', 'model') for r in rows]),
            'gate_s': _mean([_m(r, 'timing', 'gate') for r in rows]),
            'tool_s': _mean([_m(r, 'timing', 'tool') for r in rows]),
            'other_s': _mean([_m(r, 'timing', 'other') for r in rows]),
        }

    tasks = {task: dict(agg(rows), category=rows[0].get('category'),
                        all_passed=all(r.get('passed') for r in rows),
                        failed_checks=sorted({c for r in rows for c in r.get('failed_checks') or ()}),
                        errors=sorted({r['error'] for r in rows if r.get('error')}))
             for task, rows in sorted(by_task.items())}
    overall = agg(records)
    overall['pass_all_repeats'] = _mean([1.0 if t['all_passed'] else 0.0 for t in tasks.values()])
    categories = defaultdict(list)
    for r in records:
        categories[r.get('category')].append(r)
    return {'overall': overall, 'tasks': tasks,
            'categories': {c: agg(rows) for c, rows in sorted(categories.items(), key=lambda x: str(x[0]))}}


def _f(value, digits=1, pct=False):
    if value is None:
        return '—'
    if pct:
        fmt_digits = digits if isinstance(digits, int) and digits > 0 else 0
        return f'{value * 100:.{fmt_digits}f}%'
    if isinstance(value, float) and value >= 1000:
        return f'{value:,.0f}'
    return f'{value:.{digits}f}' if isinstance(value, float) else str(value)


def markdown(suite_dir: Path) -> str:
    meta, records = load(suite_dir)
    s = summarize(records)
    o = s['overall']
    git = meta.get('git', {})
    has_cost = o.get('cost') is not None
    cost_hdr = ' 估算费用 | 单成功任务费用 |' if has_cost else ''
    cost_sep = '---:|---:|' if has_cost else ''
    cost_val = f" {_f(o['cost'], 4)} | {_f(o['cost_per_passed'], 4)} |" if has_cost else ''
    lines = [
        f"# 评测报告 `{meta['suite']}`", '',
        f"- 代码：`{git.get('sha')}`{'（含未提交改动）' if git.get('dirty') else ''} {git.get('subject', '')}",
        f"- 配置：profile `{meta['profile']}` {' '.join(meta.get('profile_flags', []))}"
        + (f"；额外 `{' '.join(meta['extra_flags'])}`" if meta.get('extra_flags') else '')
        + (f"；主模型 `{meta['main_model']}`" if meta.get('main_model') else ''),
        f"- 规模：{len(s['tasks'])} 个任务 × {meta.get('repeat')} 次 = {o['trials']} 次试验", '',
        '## 总览', '',
        '| 通过率 | 全部重复通过 | 平均步数 | 输入 token | 输出 token | 缓存 token | 缓存覆盖率 |' + cost_hdr + ' 墙钟(s) | 模型(s) | 前置门控(s) | 工具(s) | 其他(s) |',
        '|---:|---:|---:|---:|---:|---:|---:|' + cost_sep + '---:|---:|---:|---:|---:|',
        f"| {_f(o['pass_rate'], 0, pct=True)} | {_f(o['pass_all_repeats'], 0, pct=True)} | {_f(o['steps'])} | "
        f"{_f(o['prompt_tokens'], 0)} | {_f(o['completion_tokens'], 0)} | {_f(o['cached_tokens'], 0)} | "
        f"{_f(o['cached_input_ratio'], 1, pct=True)} |" + cost_val + ' '
        f"{_f(o['wall'])} | {_f(o['model_s'])} | {_f(o['gate_s'])} | {_f(o['tool_s'])} | {_f(o['other_s'])} |",
    ]
    if any(o.get(k) is not None for k in ('main_tokens', 'delegated_tokens', 'auxiliary_tokens')):
        breakdown = (
            f"- 全树 token 拆分（单次均值）：主模型 `{_f(o['main_tokens'], 0)}`"
            f"，子代理 `{_f(o['delegated_tokens'], 0)}`"
            f"，压缩辅助 `{_f(o['auxiliary_tokens'], 0)}`"
        )
        if has_cost and o.get('compaction_cost') is not None:
            breakdown += f"（压缩均费 `{_f(o['compaction_cost'], 4)}`）"
        if o.get('unknown_usage_attempts') is not None:
            breakdown += f"；未知用量调用累计 `{o['unknown_usage_attempts']}` 次"
        lines += ['', breakdown]
    lines += ['', '## 分类', '', '| 类别 | 试验 | 通过率 | 步数 | 墙钟(s) |', '|---|---:|---:|---:|---:|']
    for cat, a in s['categories'].items():
        lines.append(f"| {cat} | {a['trials']} | {_f(a['pass_rate'], 0, pct=True)} | {_f(a['steps'])} | {_f(a['wall'])} |")
    lines += ['', '## 任务明细', '',
              '| 任务 | 通过率 | 得分 | 步数 | 调用 | 输入 token | 缓存率 | 压缩(发/试) | 墙钟(s) | 模型/门控/工具/其他(s) | 未通过检查 / 错误 |',
              '|---|---:|---:|---:|---:|---:|---:|---|---:|---|---|']
    for task, a in s['tasks'].items():
        issues = '; '.join([*a['failed_checks'][:4], *a['errors'][:2]])
        comp_cell = f"{_f(a['compaction_published'], 1)}/{_f(a['compaction_attempts'], 1)}"
        lines.append(
            f"| {task} | {_f(a['pass_rate'], 0, pct=True)} | {_f(a['score'], 2)} | {_f(a['steps'])} | "
            f"{_f(a['calls'])} | {_f(a['prompt_tokens'], 0)} | {_f(a['cached_input_ratio'], 1, pct=True)} | "
            f"{comp_cell} | {_f(a['wall'])} | "
            f"{_f(a['model_s'])}/{_f(a['gate_s'])}/{_f(a['tool_s'])}/{_f(a['other_s'])} | {issues or ''} |")
    approvals = defaultdict(int)
    tools = defaultdict(int)
    models = defaultdict(int)
    comp_attempts = comp_published = comp_failed = 0
    for r in records:
        for k, v in (_m(r, 'approvals') or {}).items():
            approvals[k] += v
        for k, v in (_m(r, 'tools') or {}).items():
            tools[k] += v
        for k, v in (_m(r, 'models') or {}).items():
            models[k] += v
        comp_attempts += _m(r, 'compaction', 'attempts') or 0
        comp_published += _m(r, 'compaction', 'published') or 0
        comp_failed += _m(r, 'compaction', 'failed_attempts') or 0
    sim_approvals = sum((r.get('simulated_user') or {}).get('approvals', 0) for r in records)
    sim_questions = sum((r.get('simulated_user') or {}).get('questions', 0) for r in records)
    to_results = sorted({r['task'] for r in records if r.get('delivered_to_results')})
    lines += ['', '## 工具与审批', '',
              '实际模型（步数）：' + ('，'.join(f'`{k}` {v}' for k, v in sorted(models.items(), key=lambda x: -x[1])) or '无'),
              '', f'上下文压缩：调用尝试 {comp_attempts} 次，成功发布 {comp_published} 次，失败/重试 {comp_failed} 次。',
              '', '工具调用：' + ('，'.join(f'`{k}` {v}' for k, v in sorted(tools.items(), key=lambda x: -x[1])) or '无'),
              '', '审批：' + ('，'.join(f'{k} {v}' for k, v in sorted(approvals.items())) or '无'), '',
              f"模拟用户（{meta.get('simulated_user', 'approve')}）：人工审批 {sim_approvals} 次，回答提问 {sim_questions} 次。",
              '', f"交付到会话 results 目录而非工作区的任务：{('、'.join(to_results)) or '无'}", '',
              '> 口径：token 与估算费用覆盖全执行树（主代理 steps + 子代理 steps + 压缩便签 context_note_attempt 逐次尝试，含重试与未发布候选）；'
              '缓存覆盖率按总 cached_tokens / 总 prompt_tokens 计算；无上报用量的调用记入未知用量计数而不按零成本忽略。']
    return '\n'.join(lines) + '\n'


def compare(base_dir: Path, head_dir: Path) -> str:
    bm, br = load(base_dir)
    hm, hr = load(head_dir)
    b, h = summarize(br), summarize(hr)

    def delta(key, pct=False, digits=1):
        x, y = b['overall'].get(key), h['overall'].get(key)
        if x is None or y is None:
            return f"{_f(x, digits, pct)} → {_f(y, digits, pct)}"
        diff = y - x
        rel = f' ({diff / x * 100:+.0f}%)' if x and not pct else ''
        pct_digits = digits if isinstance(digits, int) and digits > 0 else 0
        sign = f'{diff * 100:+.{pct_digits}f}pp' if pct else f'{diff:+.{digits}f}'
        return f"{_f(x, digits, pct)} → {_f(y, digits, pct)}  {sign}{rel}"

    lines = [f"# 对比 `{bm['suite']}` → `{hm['suite']}`", '',
             f"- 基线：`{bm['git'].get('sha')}` profile `{bm['profile']}`；对比：`{hm['git'].get('sha')}` profile `{hm['profile']}`",
             '', '| 指标 | 基线 → 对比 |', '|---|---|']
    metrics = [
            ('pass_rate', '通过率', True, 0), ('pass_all_repeats', '全部重复通过', True, 0),
            ('score', '平均得分', False, 2), ('steps', '平均步数', False, 1),
            ('prompt_tokens', '输入 token', False, 0), ('completion_tokens', '输出 token', False, 0),
            ('cached_input_ratio', '输入缓存覆盖率', True, 1),
            ('auxiliary_tokens', '压缩辅助 token', False, 0),
            ('wall', '墙钟(s)', False, 1), ('model_s', '模型(s)', False, 1),
            ('gate_s', '前置门控(s)', False, 1), ('tool_s', '工具(s)', False, 1), ('other_s', '其他(s)', False, 1)]
    if b['overall'].get('cost') is not None or h['overall'].get('cost') is not None:
        metrics.extend([
            ('cost', '估算费用', False, 4),
            ('compaction_cost', '压缩辅助费用', False, 4),
            ('cost_per_passed', '单成功任务费用', False, 4),
        ])
    if (b['overall'].get('unknown_usage_attempts') or 0) > 0 or (h['overall'].get('unknown_usage_attempts') or 0) > 0:
        metrics.append(('unknown_usage_attempts', '未知用量调用', False, 0))
    for key, label, pct, digits in metrics:
        lines.append(f'| {label} | {delta(key, pct, digits)} |')
    lines += ['', '| 任务 | 通过率 | 步数 | 缓存率 | 压缩发布 | 墙钟(s) |', '|---|---|---|---|---|---|']
    for task in sorted(set(b['tasks']) | set(h['tasks'])):
        x, y = b['tasks'].get(task, {}), h['tasks'].get(task, {})
        flag = ' ⚠️' if (x.get('pass_rate') or 0) > (y.get('pass_rate') or 0) else ''
        lines.append(
            f"| {task}{flag} | {_f(x.get('pass_rate'), 0, pct=True)} → {_f(y.get('pass_rate'), 0, pct=True)} | "
            f"{_f(x.get('steps'))} → {_f(y.get('steps'))} | "
            f"{_f(x.get('cached_input_ratio'), 1, pct=True)} → {_f(y.get('cached_input_ratio'), 1, pct=True)} | "
            f"{_f(x.get('compaction_published'), 1)} → {_f(y.get('compaction_published'), 1)} | "
            f"{_f(x.get('wall'))} → {_f(y.get('wall'))} |")
    lines += ['', '> 单次 smoke 的差异受模型随机性影响；结论性对比请用 `--repeat 3`。']
    return '\n'.join(lines) + '\n'
