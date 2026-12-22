"""Provider-independent model transport/protocol error contract."""

class ModelError(RuntimeError):
    """A whole-response transport/protocol failure, never a tool result."""
    def __init__(self, message, *, category='protocol', retryable=False, diagnostics=None, retry_after=None,
                 usage=None):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        import math
        self.retry_after = (float(retry_after) if isinstance(retry_after, (int, float))
                            and math.isfinite(retry_after) and retry_after >= 0 else None)
        self.usage = dict(usage) if isinstance(usage, dict) and usage else None
        self.diagnostics = diagnostics
