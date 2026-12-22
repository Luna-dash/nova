"""Allowlisted note diagnostics. Never serialize exception messages or causes."""
import math
import re

CATEGORIES = frozenset({'timeout', 'authentication', 'rate_limit', 'server',
                        'connection', 'protocol', 'request', 'validation', 'worker'})
STAGES = frozenset({'model', 'worker', 'process', 'candidate'})
CODES = frozenset({'invalid_result', 'empty_note', 'degraded_note', 'note_too_large',
                   'job_mismatch', 'input_window', 'unexpected_tools',
                   'envelope_too_large', 'invalid_json', 'output_too_large',
                   'truncated_response'})

_NOTE_CONTENT_RE = re.compile(r'[A-Za-z0-9\u3400-\u9fff]')
_NOTE_REFUSAL_RE = re.compile(
    r'^(?:i\s+(?:am\s+)?sorry\b|sorry,\s|i\s+cannot\b|i\s+can\'t\b|unable to\b|'
    r'as an ai\b|error[:\s]|summarization failed\b|抱歉[，,\s]?我无法|作为(?:一个)?\s*ai\b)',
    re.I,
)
_NOTE_ANALYSIS_RE = re.compile(r'<analysis>[\s\S]*</analysis>', re.I)
_NOTE_SUMMARY_RE = re.compile(r'<summary>[\s\S]+?</summary>', re.I)


def is_degraded_note(text: str) -> bool:
    """Detect degenerate model refusal/wrapper outputs before publishing a note."""
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return False
    if not _NOTE_CONTENT_RE.search(stripped):
        return True
    if _NOTE_REFUSAL_RE.match(stripped):
        return True
    if _NOTE_ANALYSIS_RE.search(stripped) and not _NOTE_SUMMARY_RE.search(stripped):
        return True
    return False


class NoteBuildError(RuntimeError):
    def __init__(self, category='worker', *, stage='process', retryable=False, elapsed=0, code=None, metrics=None):
        self.category = category if isinstance(category, str) and category in CATEGORIES else 'worker'
        self.stage = stage if isinstance(stage, str) and stage in STAGES else 'process'
        self.code = code if isinstance(code, str) and code in CODES else None
        self.retryable = retryable is True
        self.elapsed = round(elapsed, 3) if (type(elapsed) in (int, float)
                       and math.isfinite(elapsed) and elapsed >= 0) else 0
        self.metrics = {k: v for k, v in (metrics or {}).items()
                        if k in {'chars', 'bytes', 'estimate', 'target', 'limit'}
                        and type(v) is int and v >= 0}
        super().__init__(f'Note failed: {self.category}; stage={self.stage}; '
                         f'retryable={self.retryable}; elapsed={self.elapsed}s'
                         + (f'; code={self.code}' if self.code else ''))

    def payload(self):
        result = dict(category=self.category, stage=self.stage,
                      retryable=self.retryable, elapsed=self.elapsed)
        if self.code:
            result['code'] = self.code
        if self.metrics:
            result['metrics'] = self.metrics
        return result


class NoteTimeoutError(NoteBuildError, TimeoutError):
    pass


def worker_failure(exc, elapsed):
    if isinstance(exc, NoteBuildError):
        return NoteBuildError(exc.category, stage=exc.stage, retryable=exc.retryable,
                              elapsed=elapsed, code=exc.code)
    # Only the transport's structured attributes are trusted, not its message.
    from nova.core.errors import ModelError
    if isinstance(exc, ModelError):
        return NoteBuildError(exc.category, stage='model',
                              retryable=exc.retryable, elapsed=elapsed)
    if isinstance(exc, TimeoutError):
        return NoteTimeoutError('timeout', stage='worker', retryable=True,
                                elapsed=elapsed)
    return NoteBuildError('validation' if isinstance(exc, (ValueError, KeyError, TypeError))
                          else 'worker', stage='worker', elapsed=elapsed)
