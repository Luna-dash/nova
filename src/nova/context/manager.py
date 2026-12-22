"""Fixed owner of compaction lifecycle and publication. Plugins only propose."""
import asyncio
from copy import deepcopy
import json
import time
from uuid import uuid4

from nova.core.types import ContextBudgetExceeded
from nova.prompt import EMPTY_PREFIX
from nova.context.contracts import CharacterMeter, ContextBudget, PrefixPolicy, complete_boundaries
from nova.context.diagnostics import NoteBuildError, NoteTimeoutError, is_degraded_note
from nova.context.microcompact import (
    DEFAULT_KEEP_RECENT_BATCHES,
    MIN_PRUNE_CHARS,
    MIN_SAVED_TOKENS,
    apply_microcompaction,
    plan_microcompaction,
)
from nova.store.context import durable_source_record


# Tight ROI gate for breaking a warm KV cache with standalone micro-compaction at trigger:
# only skip full LLM compaction when micro-compaction both brings context <= 40% of
# trigger and reclaims >= 50% of trigger in fresh runway; otherwise pay ONE cache break
# directly via full compaction.
_MICROCOMPACT_ROI_CEILING_RATIO = 0.40
_MICROCOMPACT_ROI_MIN_SAVED_RATIO = 0.50


def _consume_task_exception(task):
    if not task.cancelled():
        task.exception()


def _builder_accepts_on_attempt(build_fn) -> bool:
    import inspect
    try:
        params = inspect.signature(build_fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind == inspect.Parameter.VAR_KEYWORD or p.name == 'on_attempt' for p in params)


class ContextManager:
    def __init__(self, store, session, builder=None, *, budget=None, policy=None, meter=None,
                 contributions=None, model_id=None, result_view=None, wall_clock=time.time):
        from nova.context.contributions import ContextContributions
        from nova.model.transport import resolve_result_view, result_view_mode
        self.store, self.session, self.builder = store, session, builder
        self.contributions = contributions if contributions is not None else ContextContributions(store)
        self.budget = budget or ContextBudget()
        self.policy, self.meter = policy or PrefixPolicy(), meter or CharacterMeter()
        self._wall_clock = wall_clock
        self._configured_model_id = model_id if isinstance(model_id, str) and model_id else None
        raw_view = result_view if result_view is not None else getattr(self.meter, 'tool_result_view', None)
        self._result_view_mode = (
            raw_view if isinstance(raw_view, str) and raw_view in ('off', 'compact', 'table')
            else result_view_mode(resolve_result_view(raw_view))
        )
        self.task = None
        self.job = None
        self.error = None
        self.retryable = False
        self.retries_used = 0
        self.deadline = None
        self.feedback = None
        self._frozen_checkpoint_version: int | None = None
        self._microcompact_call_ids: set[str] = set()
        self._microcompact_superseded_ids: set[str] = set()
        self._meter_scale = 1.0
        self._usage_samples = 0
        self._usage_anchor = None  # (checkpoint_version, raw_estimate, actual_prompt_tokens)
        self._last_actual_prompt_tokens = None
        self._last_cached_tokens = None
        self._cache_observed = False
        self._consecutive_cache_misses = 0
        self._last_model_id = self._configured_model_id
        self._model_switched = False
        self._last_activity_monotonic = None
        self._last_activity_epoch: float | None = None
        self.cache_ttl_seconds = None  # Auto-resolved from provider/usage when None
        self.last = {}
        self._restore_runtime_state()

    def _effective_cache_ttl(self) -> float:
        if self.cache_ttl_seconds is not None:
            return max(0.0, float(self.cache_ttl_seconds))
        meter_name = getattr(self.meter, 'name', '') or ''
        if 'anthropic' in meter_name:
            return 270.0
        if self._cache_observed:
            return 240.0
        return 0.0

    def _is_cache_cold(self) -> bool:
        """True when prefix cache is expected to be cold (idle TTL, model switch, or >=2 misses)."""
        if self._model_switched:
            return True
        ttl = self._effective_cache_ttl()
        if ttl <= 0.0 or self._last_activity_monotonic is None:
            return True
        if self._cache_observed and self._consecutive_cache_misses >= 2:
            return True
        return (time.monotonic() - self._last_activity_monotonic) >= ttl

    def _restore_runtime_state(self) -> None:
        """Restore 3-tier session context state (deterministic view, conditional calibration, TTL cache)."""
        cp_fn = getattr(self.store, 'context_checkpoint', None)
        st_fn = getattr(self.store, 'context_runtime_state', None)
        if not callable(cp_fn) or not callable(st_fn):
            return
        try:
            cp_version = cp_fn(self.session)['version']
            saved = st_fn(self.session)
        except Exception:
            return
        self._frozen_checkpoint_version = cp_version
        if not saved:
            return

        # Tier 1: Deterministic frozen microcompaction watermark (bound to checkpoint_version).
        view = saved.get('view') or {}
        if view.get('checkpoint_version') == cp_version:
            pruned = {cid for cid in (view.get('pruned_call_ids') or ()) if isinstance(cid, str) and cid}
            superseded = {cid for cid in (view.get('superseded_call_ids') or ()) if cid in pruned}
            self._microcompact_call_ids = pruned
            self._microcompact_superseded_ids = superseded

        # Tier 2: Budget calibration (bound to meter + result_view + model_id).
        cal = saved.get('calibration') or {}
        saved_cal_model = cal.get('model_id')
        cal_model_ok = (
            self._configured_model_id == saved_cal_model
            if self._configured_model_id is not None
            else True
        )
        if (cal.get('meter') == self.meter.name
                and cal.get('result_view') == self._result_view_mode
                and cal_model_ok):
            scale = cal.get('meter_scale')
            samples = cal.get('usage_samples')
            if isinstance(scale, (int, float)) and not isinstance(scale, bool) and 0.5 <= scale <= 3.0:
                self._meter_scale = float(scale)
            if type(samples) is int and samples >= 0:
                self._usage_samples = samples
            last_actual = cal.get('last_actual_prompt_tokens')
            if type(last_actual) is int and last_actual > 0:
                self._last_actual_prompt_tokens = last_actual
            anchor = cal.get('usage_anchor')
            if (isinstance(anchor, list) and len(anchor) == 3
                    and anchor[0] == cp_version
                    and type(anchor[1]) is int and anchor[1] > 0
                    and type(anchor[2]) is int and anchor[2] > 0):
                self._usage_anchor = (anchor[0], anchor[1], anchor[2])

        # Tier 3: Upstream prefix-cache warmth hint (wall-clock decay, never cross-process monotonic).
        cache = saved.get('cache') or {}
        saved_last_model = cache.get('last_model_id')
        if (self._configured_model_id is not None
                and saved_last_model is not None
                and self._configured_model_id != saved_last_model):
            self._model_switched = True
            self._last_model_id = self._configured_model_id
            return
        if self._configured_model_id is None and isinstance(saved_last_model, str) and saved_last_model:
            self._last_model_id = saved_last_model
        self._model_switched = bool(cache.get('model_switched', False))
        self._cache_observed = bool(cache.get('cache_observed', False))
        last_cached = cache.get('last_cached_tokens')
        if type(last_cached) is int and last_cached >= 0:
            self._last_cached_tokens = last_cached
        misses = cache.get('consecutive_cache_misses')
        if type(misses) is int and misses >= 0:
            self._consecutive_cache_misses = misses
        epoch = cache.get('last_activity_epoch')
        if (not self._model_switched
                and isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and epoch > 0):
            elapsed = float(self._wall_clock()) - float(epoch)
            # Negative elapsed indicates wall-clock rollback -> stay conservatively cold (None).
            if 0.0 <= elapsed <= 86400.0:
                self._last_activity_epoch = float(epoch)
                self._last_activity_monotonic = time.monotonic() - elapsed

    def _sync_checkpoint_epoch(self, cp_version: int) -> None:
        """Drop or reload Tier-1 frozen IDs if working_memory version changed externally."""
        if self._frozen_checkpoint_version == cp_version:
            return
        self._frozen_checkpoint_version = cp_version
        if self._usage_anchor is not None and self._usage_anchor[0] != cp_version:
            self._usage_anchor = None
        st_fn = getattr(self.store, 'context_runtime_state', None)
        if callable(st_fn):
            try:
                view = (st_fn(self.session).get('view') or {})
                if view.get('checkpoint_version') == cp_version:
                    pruned = {cid for cid in (view.get('pruned_call_ids') or ()) if isinstance(cid, str) and cid}
                    self._microcompact_call_ids = pruned
                    self._microcompact_superseded_ids = {
                        cid for cid in (view.get('superseded_call_ids') or ()) if cid in pruned
                    }
                    return
            except Exception:
                pass
        self._microcompact_call_ids.clear()
        self._microcompact_superseded_ids.clear()

    def _persist_runtime_state(self, *, checkpoint_version: int | None = None) -> None:
        save_fn = getattr(self.store, 'save_context_runtime_state', None)
        if not callable(save_fn) or getattr(self.store, '_read_only', False):
            return
        cp_ver = checkpoint_version
        if cp_ver is None:
            if self._frozen_checkpoint_version is not None:
                cp_ver = self._frozen_checkpoint_version
            else:
                cp_fn = getattr(self.store, 'context_checkpoint', None)
                cp_ver = cp_fn(self.session)['version'] if callable(cp_fn) else 0
        active_model = self._last_model_id or self._configured_model_id
        try:
            save_fn(self.session, {
                'view': {
                    'checkpoint_version': cp_ver,
                    'pruned_call_ids': sorted(self._microcompact_call_ids),
                    'superseded_call_ids': sorted(self._microcompact_superseded_ids & self._microcompact_call_ids),
                },
                'calibration': {
                    'meter': self.meter.name,
                    'result_view': self._result_view_mode,
                    'model_id': active_model,
                    'meter_scale': self._meter_scale,
                    'usage_samples': self._usage_samples,
                    'usage_anchor': list(self._usage_anchor) if self._usage_anchor is not None else None,
                    'last_actual_prompt_tokens': self._last_actual_prompt_tokens,
                },
                'cache': {
                    'last_activity_epoch': self._last_activity_epoch,
                    'last_model_id': active_model,
                    'model_switched': self._model_switched,
                    'cache_observed': self._cache_observed,
                    'last_cached_tokens': self._last_cached_tokens,
                    'consecutive_cache_misses': self._consecutive_cache_misses,
                },
            })
        except Exception:
            pass

    def observe_usage(self, usage, *, estimated_tokens=None, checkpoint_version=None,
                      has_ephemeral_media=False, model_id=None):
        """Calibrate token estimates against real provider usage and observe cache signals."""
        from nova.usage import normalize_usage

        self._last_activity_monotonic = time.monotonic()
        self._last_activity_epoch = float(self._wall_clock())
        if model_id:
            if self._last_model_id is not None and model_id != self._last_model_id:
                self._model_switched = True
                self._meter_scale = 1.0
                self._usage_samples = 0
                self._usage_anchor = None
                self._cache_observed = False
                self._last_cached_tokens = None
                self._consecutive_cache_misses = 0
            self._last_model_id = model_id
        norm = normalize_usage(usage)
        if not norm:
            self._persist_runtime_state(checkpoint_version=checkpoint_version)
            return
        cached = norm.get('cached_tokens')
        if isinstance(cached, int) and cached >= 0:
            self._last_cached_tokens = cached
            if cached > 0:
                self._cache_observed = True
                self._consecutive_cache_misses = 0
                self._model_switched = False
            elif self._cache_observed:
                self._consecutive_cache_misses += 1
        actual = norm.get('prompt_tokens')
        if not isinstance(actual, int) or actual <= 0:
            self._persist_runtime_state(checkpoint_version=checkpoint_version)
            return
        self._last_actual_prompt_tokens = actual
        if has_ephemeral_media:
            # Single-turn materialized images have provider-specific vision tokenization
            # and collapse to text indexes on the next turn; do not skew text calibration.
            self._persist_runtime_state(checkpoint_version=checkpoint_version)
            return
        if isinstance(estimated_tokens, int) and estimated_tokens > 0:
            ratio = max(0.5, min(2.5, actual / estimated_tokens))
            if self._usage_samples == 0:
                self._meter_scale = ratio
            else:
                self._meter_scale = 0.6 * self._meter_scale + 0.4 * ratio
            self._usage_samples += 1
            if checkpoint_version is not None:
                self._usage_anchor = (checkpoint_version, estimated_tokens, actual)
        self._persist_runtime_state(checkpoint_version=checkpoint_version)

    def calibrated_estimate(self, raw_estimate, *, checkpoint_version=None, allow_anchor=True):
        """Return usage-calibrated token estimate while remaining monotonic for prefix search."""
        raw = max(0, int(raw_estimate or 0))
        if self._usage_samples == 0 and self._meter_scale == 1.0:
            return raw
        if (allow_anchor and self._usage_anchor is not None
                and checkpoint_version is not None
                and self._usage_anchor[0] == checkpoint_version
                and raw >= self._usage_anchor[1]):
            _, anchor_est, anchor_actual = self._usage_anchor
            return anchor_actual + max(0, round((raw - anchor_est) * self._meter_scale))
        return max(0, round(raw * self._meter_scale))

    def effective_budget(self, *, window=None, output=None, safety=None):
        """Return a budget capped to a smaller active model capacity without mutating self.budget."""
        if window is None:
            return self.budget
        eff_window = max(4, int(window))
        eff_output = self.budget.output if output is None else max(1, int(output))
        eff_safety = self.budget.safety if safety is None else max(1, int(safety))
        current_cap = self.budget.window - self.budget.output - self.budget.safety
        cand_cap = eff_window - eff_output - eff_safety
        if cand_cap >= current_cap and eff_window >= self.budget.window:
            return self.budget
        if cand_cap <= 4:
            # Extremely tiny capacity cannot hold a valid ContextBudget hierarchy; return current budget
            # so ContextBudgetExceeded reports cleanly at the caller gate.
            return self.budget
        # Reserve 1 token below hard capacity so strict (< cand_cap) model preflights trigger compaction first.
        max_trigger = max(4, cand_cap - 1)
        orig_trigger = self.budget.trigger
        ceiling = min(orig_trigger, max_trigger)
        if ceiling < orig_trigger:
            new_trigger = ceiling
            new_prepare = max(3, self.budget.prepare * ceiling // orig_trigger)
            new_target = max(2, self.budget.target * ceiling // orig_trigger)
            if new_prepare >= new_trigger:
                new_prepare = max(2, new_trigger - 1)
            if new_target >= new_prepare:
                new_target = max(1, new_prepare - 1)
            new_note = min(self.budget.note, max(1, new_target - 1))
        else:
            new_trigger = self.budget.trigger
            new_prepare = self.budget.prepare
            new_target = self.budget.target
            new_note = self.budget.note
        return ContextBudget(
            prepare=new_prepare,
            trigger=new_trigger,
            target=new_target,
            note=new_note,
            window=eff_window,
            output=eff_output,
            safety=eff_safety,
        )

    def record_overflow_signal(self, raw_estimate, *, window=None, output=None, safety=None):
        """Raise calibration multiplier after provider rejects a request for context_limit."""
        self._usage_anchor = None
        if isinstance(raw_estimate, int) and raw_estimate > 0:
            eff = self.effective_budget(window=window, output=output, safety=safety)
            target_capacity = max(1, eff.window - eff.output)
            needed_scale = target_capacity / raw_estimate
            if needed_scale > self._meter_scale:
                self._meter_scale = min(3.0, max(self._meter_scale, needed_scale))
        self._persist_runtime_state()

    async def emergency_recover(self, run, tools=(), *, prefix=EMPTY_PREFIX, media_overhead=0,
                                target_window=None, target_output=None, target_safety=None):
        """Attempt one bounded local/compaction reduction after a provider context_limit error."""
        rows = self._rows(run)
        checkpoint = self.store.context_checkpoint(self.session)
        before_version = checkpoint['version']
        before_trimmed = checkpoint['trimmed_seq']
        eff_budget = self.effective_budget(window=target_window, output=target_output, safety=target_safety)
        reduced = False
        # First aggressively fold reversible tool outputs (keeping only the latest batch).
        _, pruned_ids, superseded_ids = plan_microcompaction(
            rows,
            active_run=run,
            keep_recent_batches=1,
            fold_superseded_reads=True,
            include_active_run=True,
            already_pruned=self._microcompact_call_ids,
            already_superseded=self._microcompact_superseded_ids,
        )
        if pruned_ids - self._microcompact_call_ids:
            self._microcompact_call_ids = set(pruned_ids)
            self._microcompact_superseded_ids = set(superseded_ids)
            self._frozen_checkpoint_version = before_version
            self._persist_runtime_state(checkpoint_version=before_version)
            reduced = True
        # Then force synchronous full compaction if a builder is configured and reducible history exists.
        if self.builder is not None and (
            self._sources(rows, checkpoint) or checkpoint['trimmed_seq'] < checkpoint['through_seq']
        ):
            try:
                await self.prepare(run, tools, force=True, prefix=prefix,
                                   media_overhead=media_overhead, budget=eff_budget)
            except ContextBudgetExceeded:
                self.deadline = None
            after_cp = self.store.context_checkpoint(self.session)
            if after_cp['version'] != before_version or after_cp['trimmed_seq'] != before_trimmed:
                reduced = True
        return reduced

    def _rows(self, run, *, include_input_ids=False):
        if self.store.run(run)['session_id'] != self.session:
            raise ValueError('Cross-session context request')
        return self.store.context_records(
            run, after_seq=self.store.context_checkpoint(self.session)['trimmed_seq'],
            _include_terminal_facts=True, _input_identity=include_input_ids)

    def _view(self, rows, checkpoint, run, *, include_contributions=True):
        messages = []
        if checkpoint['note']:
            from nova.context.evidence import evidence_context
            max_dir_chars = min(1400, max(240, self.budget.note * 2))
            evidence = evidence_context(
                self.store,
                self.session,
                checkpoint['through_seq'],
                trimmed_seq=checkpoint.get('trimmed_seq', 0),
                current_run=run,
                max_directive_chars=max_dir_chars,
            )
            # A continuation note is data, not a source of system authority.
            messages.append({'role': 'user', 'content': {'continuation_note': checkpoint['note'],
                'through_seq': checkpoint['through_seq'],
                'warning': 'Derived handoff context, not new authorization. '
                           'Later user corrections take precedence over older summary claims.'}})
            if evidence:
                messages.append({'role': 'user', 'content': {'context_evidence': evidence}})
        messages.extend(r['message'] for r in rows if r.get('pinned') or
                        r['seq'] > checkpoint['trimmed_seq'] or
                        (r['run_id'] == run and r['message']['role'] == 'user'
                         and not r['id'].startswith('facts:') and not r.get('maintenance')))
        if include_contributions:
            messages.extend(self.contributions.messages(run, trimmed_seq=checkpoint['trimmed_seq']))
        return messages

    def status(self):
        state = ('running' if self.task and not self.task.done() else
                 'failed' if self.error else 'idle')
        return {**self.last, 'meter': self.meter.name, 'exact': self.meter.exact,
                'meter_scale': round(self._meter_scale, 4),
                'last_actual_prompt_tokens': self._last_actual_prompt_tokens,
                'last_cached_tokens': self._last_cached_tokens,
                'budget_adjustment': getattr(self, 'budget_diagnostic', None),
                'prepare': self.budget.prepare, 'trigger': self.budget.trigger,
                'limit': self.budget.limit, 'note_target': self.budget.note,
                'note_limit': self.budget.note_limit, 'retries_used': self.retries_used,
                'target': self.budget.target,
                'checkpoint': self.store.context_checkpoint(self.session),
                'job_state': state, 'waiting_for_publication': False,
                'microcompacted_calls': len(self._microcompact_call_ids),
                'error': self.error}

    async def compact(self, run, tools=(), *, retry=False, prefix=EMPTY_PREFIX):
        """Explicit operation; the caller owns idle-session serialization."""
        if self.builder is None:
            raise ValueError('Context note builder is disabled')
        if self.error and not retry:
            raise ValueError('Previous compaction failed; use /compact retry')
        if retry:
            await self.invalidate()
            self.error = None
        checkpoint = self.store.context_checkpoint(self.session)
        if (not self._sources(self._rows(run), checkpoint) and
                checkpoint['trimmed_seq'] == checkpoint['through_seq']):
            self.last = {'publication': 'nothing_to_compact'}
            return self.status()
        try:
            await self.prepare(run, tools, force=True, prefix=prefix)
        except asyncio.CancelledError:
            await self.invalidate()
            self.last = {'publication': 'cancelled'}
            raise
        except Exception:
            await self.invalidate()
            raise
        return self.status()

    @staticmethod
    def _sources(rows, checkpoint):
        eligible = [r for r in rows if not r.get('pinned') and
                    r['seq'] > checkpoint['through_seq']]
        ends = complete_boundaries(eligible, replies_only=True)
        return deepcopy(eligible[:ends[-1]]) if ends else []

    def _selection(self, rows, checkpoint, run, tools, prefix=EMPTY_PREFIX, *, budget=None, media_overhead=0):
        eff_budget = budget or self.budget
        extra_media = max(0, int(media_overhead or 0))
        # Policy selects originals to retire, not what the builder should read.
        eligible = deepcopy([r for r in rows if r['seq'] > checkpoint['trimmed_seq']
                             and not r.get('pinned')])
        ids = {r['id'] for r in eligible}
        required = [r for r in rows if r['id'] not in ids]
        protected = [r['message'] for r in eligible
                     if r['run_id'] == run and r['message']['role'] == 'user'
                     and not r['id'].startswith('facts:') and not r.get('maintenance')]
        has_actual_note = bool(checkpoint.get('note'))
        max_candidate_trim = checkpoint['through_seq'] or (
            eligible[-1]['seq'] if eligible else checkpoint.get('trimmed_seq', 0)
        )
        planning_cp = {
            **(checkpoint if has_actual_note else {**checkpoint, 'note': ' '}),
            'trimmed_seq': max(checkpoint.get('trimmed_seq', 0), max_candidate_trim),
            'through_seq': max(checkpoint.get('through_seq', 0), max_candidate_trim),
        }
        fixed = self._view(
            required,
            planning_cp,
            run,
            include_contributions=False,
        )
        if not has_actual_note:
            for message in fixed:
                if isinstance(message.get('content'), dict) and 'continuation_note' in message['content']:
                    message['content']['continuation_note'] = ''
        owner = self
        has_contributors = bool(getattr(self.contributions, 'contributors', ()))
        eligible_index = {id(r['message']): i for i, r in enumerate(eligible)}
        contribution_cache = {}
        base_fixed_cost = owner.calibrated_estimate(
            owner.meter.count(prefix.compose(fixed + protected), tools) + extra_media,
            allow_anchor=False,
        )

        def tail_contributions(trimmed):
            if trimmed not in contribution_cache:
                contribution_cache[trimmed] = owner.contributions.messages(run, trimmed_seq=trimmed)
            return contribution_cache[trimmed]

        class RequestMeter:
            monotonic_messages = (not has_contributors
                                  and getattr(owner.meter, 'monotonic_messages', False))
            note_included = has_actual_note
            fixed_cost = base_fixed_cost

            def count(self, messages, tools_unused=()):
                tail_ids = {id(m) for m in messages}
                kept = [m for m in protected if id(m) not in tail_ids]
                if not has_contributors:
                    extra = ()
                elif not messages:
                    candidate_trimmed = eligible[-1]['seq'] if eligible else checkpoint['trimmed_seq']
                    extra = tail_contributions(candidate_trimmed)
                else:
                    first_idx = eligible_index.get(id(messages[0]), 0)
                    candidate_trimmed = (eligible[first_idx - 1]['seq']
                                         if first_idx > 0 else checkpoint['trimmed_seq'])
                    extra = tail_contributions(candidate_trimmed)
                return owner.calibrated_estimate(
                    owner.meter.count(prefix.compose(fixed + messages + kept + list(extra)), tools) + extra_media,
                    allow_anchor=False)

        selected = self.policy.select(eligible, eff_budget, RequestMeter())
        terminal_tail = bool(eligible and eligible[-1]['id'].startswith('facts:'))
        if selected and (selected != eligible[:len(selected)] or
                         (len(selected) >= len(eligible) and not terminal_tail)
                         or len(selected) not in complete_boundaries(eligible)):
            raise ValueError('Policy must retain a live suffix and retire complete batches')
        # Never retire uncovered content, even if a plugin asks to do so.
        return [r for r in selected if r['seq'] <= checkpoint['through_seq']]

    def _retirement(self, rows, checkpoint, run, tools, prefix=EMPTY_PREFIX, *, budget=None, media_overhead=0):
        eff_budget = budget or self.budget
        extra_media = max(0, int(media_overhead or 0))
        selected = self._selection(rows, checkpoint, run, tools, prefix, budget=eff_budget, media_overhead=extra_media)
        trimmed = selected[-1]['seq'] if selected else checkpoint['trimmed_seq']
        projected = {**checkpoint, 'trimmed_seq': trimmed}
        messages = prefix.compose(self._view(rows, projected, run))
        return projected, messages, self.calibrated_estimate(
            self.meter.count(messages, tools) + extra_media, allow_anchor=False)

    def _effective_target(self, rows, checkpoint, run, tools, prefix, eff_budget, media_overhead):
        """Effective post-compaction target accounting for fixed prompt + actual note."""
        runway_cap = max(eff_budget.target, int(eff_budget.trigger * 0.35))
        if runway_cap <= eff_budget.target:
            return eff_budget.target
        fixed_rows = [r for r in rows if r.get('pinned')]
        fixed_msgs = self._view(fixed_rows, checkpoint, run, include_contributions=False)
        fixed_cost = self.calibrated_estimate(
            self.meter.count(prefix.compose(fixed_msgs), tools) + max(0, int(media_overhead or 0)),
            allow_anchor=False,
        )
        return min(eff_budget.limit - 1, runway_cap, fixed_cost + eff_budget.target)

    @staticmethod
    def _retained_call_ids(rows, trimmed_seq):
        ids = set()
        for row in rows:
            if not row.get('pinned') and row.get('seq', 0) <= trimmed_seq:
                continue
            msg = row.get('message')
            if not isinstance(msg, dict):
                continue
            content = msg.get('content')
            if not isinstance(content, dict):
                continue
            if msg.get('role') == 'tool' and isinstance(content.get('call_id'), str):
                ids.add(content['call_id'])
            elif msg.get('role') == 'assistant':
                for call in content.get('calls', ()):
                    if isinstance(call, dict) and isinstance(call.get('id'), str):
                        ids.add(call['id'])
        return ids

    def _validate_candidate(self, result, job, started, *, budget=None):
        eff_budget = budget or self.budget
        if not isinstance(result, dict) or result.get('job_id') != job['id']:
            raise NoteBuildError('validation', stage='candidate', code='job_mismatch')
        note = result.get('note')
        if not isinstance(note, str) or not note.strip():
            raise NoteBuildError('validation', stage='candidate', code='empty_note')
        if is_degraded_note(note):
            raise NoteBuildError('validation', stage='candidate', retryable=True,
                                 code='degraded_note', elapsed=time.monotonic() - started)
        estimate = self.meter.count([{'role': 'user', 'content': {'text': note}}])
        metrics = dict(chars=len(note), bytes=len(note.encode('utf-8')),
                       estimate=estimate, target=eff_budget.note,
                       limit=eff_budget.note_limit)
        self.feedback = metrics
        if metrics['bytes'] > 100000 or estimate > eff_budget.note_limit:
            raise NoteBuildError('validation', stage='candidate', retryable=True,
                                 code='note_too_large', metrics=metrics,
                                 elapsed=time.monotonic() - started)
        json.dumps(result, allow_nan=False)
        return result, metrics

    async def _build_candidate_sync(self, selected, checkpoint, *, budget=None, run=None, dry_run=False):
        """Run one synchronous note build with bounded retries on retryable failures."""
        eff_budget = budget or self.budget
        if self.builder is None:
            self.error = 'No note builder configured'
            return None, None
        if not selected:
            return None, None
        active_steps = None
        if run is not None:
            try:
                from nova.tools.steps import session_run_steps
                active_steps = session_run_steps(self.store, self.session, [run]).get(run)
            except Exception:
                active_steps = None
        deadline = self.deadline if self.deadline is not None else time.monotonic() + 180
        self.deadline = deadline
        self.retries_used = 0
        self.feedback = None
        self.error = None
        self.retryable = False
        while True:
            job = {
                'id': uuid4().hex,
                'version': checkpoint['version'],
                'old_note': checkpoint['note'],
                'records': selected,
                'note_budget': eff_budget.note,
                'note_limit': eff_budget.note_limit,
                'meter': self.meter.name,
                'revision': self.retries_used,
            }
            if active_steps:
                job['active_steps'] = active_steps
            if self.feedback:
                job['revision_feedback'] = dict(self.feedback)
            self.job = job
            started = time.monotonic()
            record_attempt = None if dry_run else getattr(self.store, 'context_note_attempt', None)
            accepts_cb = callable(record_attempt) and _builder_accepts_on_attempt(self.builder.build)
            attempts_logged = 0

            def _on_attempt(attempt_payload):
                nonlocal attempts_logged
                attempts_logged += 1
                record_attempt(self.session, run, attempt_payload)

            async def _run_once(payload):
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    if accepts_cb:
                        return await self.builder.build(payload, on_attempt=_on_attempt)
                    return await self.builder.build(payload)

            self.task = asyncio.create_task(_run_once(deepcopy(job)))
            self.task.add_done_callback(_consume_task_exception)
            try:
                raw_result = await self.task
                if (not accepts_cb and callable(record_attempt) and attempts_logged == 0
                        and isinstance(raw_result, dict)
                        and any(raw_result.get(k) for k in ('usage', 'model', 'profile_id'))):
                    record_attempt(self.session, run, {
                        'job_id': job['id'],
                        'revision': self.retries_used,
                        'candidate_index': 0,
                        'profile_id': raw_result.get('profile_id'),
                        'model': raw_result.get('model'),
                        'status': 'ok',
                        'elapsed_ms': max(0, round((time.monotonic() - started) * 1000)),
                        'usage': raw_result.get('usage'),
                    })
            except asyncio.CancelledError:
                task = self.task
                self.task = None
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self.error = 'Note job cancelled'
                raise
            except Exception as exc:
                self.task = None
                if isinstance(exc, TimeoutError) and not isinstance(exc, NoteBuildError):
                    exc = NoteTimeoutError('timeout', retryable=True,
                                           elapsed=time.monotonic() - started)
                failure = exc if isinstance(exc, NoteBuildError) else NoteBuildError(
                    'validation' if isinstance(exc, (ValueError, KeyError, TypeError)) else 'worker',
                    stage='candidate')
                self.error = str(failure)
                self.retryable = failure.retryable
                self.feedback = {**(self.feedback or {}), **failure.payload()}
                self.store.context_failure(self.session, job['id'], failure.payload())
                if self.retryable and self.retries_used < 2 and time.monotonic() < deadline:
                    self.retries_used += 1
                    continue
                return None, job
            self.task = None
            try:
                candidate, metrics = self._validate_candidate(raw_result, job, started, budget=eff_budget)
            except Exception as exc:
                failure = exc if isinstance(exc, NoteBuildError) else NoteBuildError(
                    'validation' if isinstance(exc, (ValueError, KeyError, TypeError)) else 'worker',
                    stage='candidate')
                self.error = str(failure)
                self.retryable = failure.retryable
                self.feedback = {**(self.feedback or {}), **failure.payload()}
                self.store.context_failure(self.session, job['id'], failure.payload())
                if self.retryable and self.retries_used < 2 and time.monotonic() < deadline:
                    self.retries_used += 1
                    continue
                return None, job
            self.error = None
            self.retryable = False
            self.last.update(note_metrics=dict(metrics), revisions=self.retries_used,
                             note_elapsed=round(time.monotonic() - started, 3))
            return candidate, job

    def request_messages(self, run, *, include_input_ids=False):
        """Read-only current selection with any frozen micro-compaction applied."""
        checkpoint = self.store.context_checkpoint(self.session)
        self._sync_checkpoint_epoch(checkpoint['version'])
        rows = self._rows(run, include_input_ids=include_input_ids)
        if self._microcompact_call_ids:
            rows, _ = apply_microcompaction(
                rows,
                self._microcompact_call_ids,
                superseded_ids=self._microcompact_superseded_ids,
            )
        return self._view(rows, checkpoint, run)

    def preview(self, run, tools=(), *, prefix=EMPTY_PREFIX):
        """Pure diagnostic: no model call or database write."""
        rows = self._rows(run)
        checkpoint = self.store.context_checkpoint(self.session)
        self._sync_checkpoint_epoch(checkpoint['version'])
        selected = self._sources(rows, checkpoint)
        view_rows = rows
        if self._microcompact_call_ids:
            view_rows, _ = apply_microcompaction(
                rows,
                self._microcompact_call_ids,
                superseded_ids=self._microcompact_superseded_ids,
            )
        estimate = self.meter.count(prefix.compose(self._view(view_rows, checkpoint, run)), tools)
        return {'meter': self.meter.name, 'exact': self.meter.exact,
                'input_estimate': estimate, 'prepare': self.budget.prepare,
                'target': self.budget.target, 'target_reached': estimate <= self.budget.target,
                'target_overshoot': max(0, estimate - self.budget.target),
                'limit': self.budget.limit, 'checkpoint_version': checkpoint['version'],
                'covered_through_seq': checkpoint['through_seq'],
                'trimmed_seq': checkpoint['trimmed_seq'],
                'source_ids': [r['id'] for r in selected],
                'builder_enabled': self.builder is not None}

    async def prepare(self, run, tools=(), *, force=False, dry_run=False, prefix=EMPTY_PREFIX,
                      media_overhead=0, budget=None):
        had_deadline = self.deadline is not None
        try:
            return await self._prepare(run, tools, force=force, dry_run=dry_run,
                                       prefix=prefix, media_overhead=media_overhead, budget=budget)
        except Exception as exc:
            if not had_deadline:
                self.deadline = None
            # Plugin/provider errors may contain private request material.
            self.error = str(exc) if isinstance(exc, ContextBudgetExceeded) else type(exc).__name__
            self.last['publication'] = ('waiting_for_recovery' if isinstance(exc, ContextBudgetExceeded)
                                        else 'failed')
            raise

    def _measure(self, rows, checkpoint, run, tools, prefix, media_overhead, *, allow_anchor):
        messages = prefix.compose(self._view(rows, checkpoint, run))
        raw = self.meter.count(messages, tools) + max(0, int(media_overhead or 0))
        calibrated = self.calibrated_estimate(
            raw, checkpoint_version=checkpoint['version'], allow_anchor=allow_anchor)
        return messages, raw, calibrated

    async def _prepare(self, run, tools=(), *, force=False, dry_run=False, prefix=EMPTY_PREFIX,
                       media_overhead=0, budget=None):
        eff_budget = budget or self.budget
        rows = self._rows(run)
        checkpoint = self.store.context_checkpoint(self.session)
        self._sync_checkpoint_epoch(checkpoint['version'])
        # Apply any already-frozen micro-compaction watermark byte-identically.
        active_rows = rows
        already_pruned_count = 0
        if self._microcompact_call_ids:
            active_rows, already_pruned_count = apply_microcompaction(
                rows,
                self._microcompact_call_ids,
                superseded_ids=self._microcompact_superseded_ids,
            )
        messages, raw_uncalibrated, before = self._measure(
            active_rows, checkpoint, run, tools, prefix, media_overhead, allow_anchor=True)

        self.last = {'input_estimate': before, 'raw_estimate': raw_uncalibrated,
                     'meter_scale': round(self._meter_scale, 4),
                     'limit': eff_budget.limit,
                     'target': eff_budget.target, 'target_reached': before <= eff_budget.target,
                     'target_overshoot': max(0, before - eff_budget.target),
                     'publication': 'unchanged'}
        if self._last_actual_prompt_tokens is not None:
            self.last['last_actual_prompt_tokens'] = self._last_actual_prompt_tokens
        if already_pruned_count:
            self.last['microcompacted_calls'] = already_pruned_count
        fixed_estimate = self.calibrated_estimate(
            self.meter.count(prefix.compose([]), tools), allow_anchor=False)
        self.last['fixed_estimate'] = fixed_estimate
        self.last['meter'] = self.meter.name
        self.last['meter_exact'] = self.meter.exact
        if fixed_estimate >= eff_budget.limit:
            raise ContextBudgetExceeded('Fixed prompt and tools exceed context limit')

        # 1) Free opportunistic cleanup ONLY when cache is already cold (idle TTL / model switch / >=2 misses).
        if not force and before >= min(eff_budget.prepare, eff_budget.limit) and self._is_cache_cold():
            mc_rows, pruned_ids, superseded_ids = plan_microcompaction(
                rows,
                active_run=run,
                keep_recent_batches=DEFAULT_KEEP_RECENT_BATCHES,
                fold_superseded_reads=True,
                include_active_run=True,
                already_pruned=self._microcompact_call_ids,
                already_superseded=self._microcompact_superseded_ids,
            )
            if pruned_ids - self._microcompact_call_ids:
                mc_messages, mc_raw, mc_before = self._measure(
                    mc_rows, checkpoint, run, tools, prefix, media_overhead, allow_anchor=False)
                saved = before - mc_before
                cold_min_saved = min(1000, max(MIN_SAVED_TOKENS, eff_budget.target // 10))
                if saved >= cold_min_saved:
                    if not dry_run:
                        self._microcompact_call_ids = set(pruned_ids)
                        self._microcompact_superseded_ids = set(superseded_ids)
                        self._frozen_checkpoint_version = checkpoint['version']
                        self._persist_runtime_state(checkpoint_version=checkpoint['version'])
                    messages, before = mc_messages, mc_before
                    self.last.update(
                        input_estimate=mc_before, raw_estimate=mc_raw,
                        target_reached=mc_before <= eff_budget.target,
                        target_overshoot=max(0, mc_before - eff_budget.target),
                        publication='microcompacted',
                        microcompacted_calls=len(pruned_ids),
                        microcompacted_tokens_saved=saved,
                    )

        # Under trigger: stay strictly append-only with zero background LLM pre-warming.
        if before < eff_budget.trigger and not force:
            return messages

        # 2) At trigger (not explicit /compact): try ROI-gated micro-compaction first.
        # Only break a warm KV cache if micro-compaction buys back a large runway; otherwise
        # skip directly to full compaction so we pay only ONE cache break to drop to target.
        if not force:
            mc_rows, pruned_ids, superseded_ids = plan_microcompaction(
                rows,
                active_run=run,
                keep_recent_batches=DEFAULT_KEEP_RECENT_BATCHES,
                fold_superseded_reads=True,
                include_active_run=True,
                already_pruned=self._microcompact_call_ids,
                already_superseded=self._microcompact_superseded_ids,
            )
            if pruned_ids - self._microcompact_call_ids:
                mc_messages, mc_raw, mc_before = self._measure(
                    mc_rows, checkpoint, run, tools, prefix, media_overhead, allow_anchor=False)
                saved = before - mc_before
                roi_ceiling = max(eff_budget.target, int(eff_budget.trigger * _MICROCOMPACT_ROI_CEILING_RATIO))
                roi_min_saved = max(MIN_SAVED_TOKENS, int(eff_budget.trigger * _MICROCOMPACT_ROI_MIN_SAVED_RATIO))
                if mc_before <= roi_ceiling and saved >= roi_min_saved and mc_before < eff_budget.limit:
                    if not dry_run:
                        self._microcompact_call_ids = set(pruned_ids)
                        self._microcompact_superseded_ids = set(superseded_ids)
                        self._frozen_checkpoint_version = checkpoint['version']
                        self._persist_runtime_state(checkpoint_version=checkpoint['version'])
                    self.last.update(
                        input_estimate=mc_before, raw_estimate=mc_raw,
                        target_reached=mc_before <= eff_budget.target,
                        target_overshoot=max(0, mc_before - eff_budget.target),
                        publication='microcompacted',
                        microcompacted_calls=len(pruned_ids),
                        microcompacted_tokens_saved=saved,
                    )
                    return mc_messages

        # 3) An already-published note can fund further trimming without another model call.
        if checkpoint['note'] and checkpoint['trimmed_seq'] < checkpoint['through_seq']:
            try:
                reused, kept, cost = self._retirement(
                    rows, checkpoint, run, tools, prefix, budget=eff_budget, media_overhead=media_overhead)
            except ValueError as exc:
                raise ContextBudgetExceeded('Invalid retirement policy') from exc
            eff_target = self._effective_target(
                rows, reused, run, tools, prefix, eff_budget, media_overhead)
            if cost < eff_budget.limit and cost < before and (
                    cost <= eff_target or not self._sources(rows, checkpoint)):
                self.last.update(after_estimate=cost, effective_target=eff_target,
                                 target_reached=cost <= eff_target,
                                 target_overshoot=max(0, cost - eff_target),
                                 publication='reused_note')
                if dry_run:
                    self.deadline = None
                    return {'note': checkpoint['note'], **reused, **self.last}
                new_cp = self.store.trim_context(self.session, checkpoint['version'],
                                                 reused['trimmed_seq'], dict(self.last))
                self._reset_transient(clear_microcompact=True)
                self._usage_anchor = None
                self._frozen_checkpoint_version = new_cp['version']
                self._persist_runtime_state(checkpoint_version=new_cp['version'])
                return kept

        # 4) Synchronous single-shot full compaction covering all completed records up to now.
        selected = self._sources(rows, checkpoint)
        if not selected:
            if self.builder is None:
                self.error = 'No note builder configured'
            raise ContextBudgetExceeded(self.error or 'Context cannot fit without losing required material')
        candidate, job = await self._build_candidate_sync(selected, checkpoint, budget=eff_budget, run=run, dry_run=dry_run)
        if not candidate:
            raise ContextBudgetExceeded(self.error or 'Context cannot fit without losing required material')
        # Re-verify authoritative history was not mutated concurrently while awaiting the builder.
        latest_rows = self._rows(run)
        if self.store.context_checkpoint(self.session)['version'] != checkpoint['version']:
            raise ContextBudgetExceeded('Stale context candidate')
        current = {r['id']: durable_source_record(r) for r in latest_rows}
        if any(current.get(r['id']) != durable_source_record(r) for r in job['records']):
            raise ContextBudgetExceeded('Context source changed')
        base_projected = {**checkpoint, 'note': candidate['note'],
                          'through_seq': job['records'][-1]['seq']}
        try:
            projected, after_messages, after = self._retirement(
                latest_rows, base_projected, run, tools, prefix, budget=eff_budget, media_overhead=media_overhead)
        except ValueError as exc:
            raise ContextBudgetExceeded('Invalid retirement policy') from exc
        eff_target = self._effective_target(
            latest_rows, projected, run, tools, prefix, eff_budget, media_overhead)
        surviving_pruned: set[str] = set()
        surviving_superseded: set[str] = set()
        # Only fold oversized (> MIN_PRUNE_CHARS) older tool outputs/args during full compaction
        # when keeping them verbatim either overflows the target/limit OR forces earlier fresh
        # turns out of the retained tail. Small recent reads that already fit stay untouched.
        folded_rows, folded_ids, folded_superseded = plan_microcompaction(
            latest_rows,
            active_run=run,
            keep_recent_batches=1,
            fold_superseded_reads=True,
            fold_call_args=True,
            include_active_run=True,
            min_chars=MIN_PRUNE_CHARS,
        )
        if folded_ids:
            try:
                f_projected, f_messages, f_after = self._retirement(
                    folded_rows, base_projected, run, tools, prefix, budget=eff_budget, media_overhead=media_overhead)
            except ValueError as exc:
                raise ContextBudgetExceeded('Invalid retirement policy') from exc
            f_eff_target = self._effective_target(
                folded_rows, f_projected, run, tools, prefix, eff_budget, media_overhead)
            retains_more_tail = (
                f_projected['trimmed_seq'] < projected['trimmed_seq']
                and f_after <= f_eff_target
                and f_after < eff_budget.limit
            )
            relieves_overshoot = (
                (after > eff_target or after >= eff_budget.limit)
                and f_after < after
                and f_projected['trimmed_seq'] <= projected['trimmed_seq']
            )
            if retains_more_tail or relieves_overshoot:
                projected, after_messages, after, eff_target = (
                    f_projected, f_messages, f_after, f_eff_target
                )
                surviving_ids = self._retained_call_ids(latest_rows, projected['trimmed_seq'])
                surviving_pruned = set(folded_ids) & surviving_ids
                surviving_superseded = set(folded_superseded) & surviving_pruned
        self.last['after_estimate'] = after
        if not (after < eff_budget.limit and after < before):
            raise ContextBudgetExceeded('Required context remains too large after compaction')
        self.last.update(after_estimate=after, effective_target=eff_target,
                         target_reached=after <= eff_target,
                         target_overshoot=max(0, after - eff_target),
                         publication='within_target' if after <= eff_target else 'above_target',
                         microcompacted_calls=len(surviving_pruned),
                         usage=candidate.get('usage', {}))
        if dry_run:
            self.deadline = None
            return {'note': candidate['note'], 'through_seq': projected['through_seq'],
                    'trimmed_seq': projected['trimmed_seq'], **self.last}
        new_cp = self.store.publish_context(self.session, checkpoint['version'], job['records'],
                                            candidate['note'], dict(self.last),
                                            trimmed_seq=projected['trimmed_seq'], job_id=job['id'])
        self._reset_transient(clear_microcompact=True)
        self._usage_anchor = None
        if surviving_pruned:
            self._microcompact_call_ids = surviving_pruned
            self._microcompact_superseded_ids = surviving_superseded
        self._frozen_checkpoint_version = new_cp['version']
        self._persist_runtime_state(checkpoint_version=new_cp['version'])
        return after_messages

    def _reset_transient(self, *, clear_microcompact: bool = True):
        self.job = None
        self.retryable = False
        self.retries_used = 0
        self.deadline = None
        self.feedback = None
        if clear_microcompact:
            self._microcompact_call_ids.clear()
            self._microcompact_superseded_ids.clear()

    async def finish_run(self):
        """End-of-completed-run cleanup; preserve frozen micro-compaction watermark for warm KV cache."""
        self.error = None
        self._reset_transient(clear_microcompact=False)

    async def invalidate(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self._reset_transient(clear_microcompact=False)

    async def aclose(self):
        await self.invalidate()
