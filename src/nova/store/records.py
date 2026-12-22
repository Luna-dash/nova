"""Plain records and helpers shared by Store and its mixins."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from uuid import uuid4


def _without_attachment_data(value):
    """Audit requests may describe images, but must never persist their bytes."""
    if isinstance(value, dict):
        result = {key: _without_attachment_data(item) for key, item in value.items()}
        refs = result.get('attachments')
        if isinstance(refs, list):
            result['attachments'] = [
                {key: item for key, item in ref.items() if key != 'data'}
                if isinstance(ref, dict) else ref for ref in refs]
        return result
    if isinstance(value, list):
        return [_without_attachment_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_without_attachment_data(item) for item in value)
    return value


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


@dataclass(frozen=True)
class Receipt:
    input_id: str
    accepted_seq: int
    kind: str


@dataclass(frozen=True)
class ClaimResult:
    status: str  # empty, busy, blocked, claimed
    run_id: str | None = None
    input_id: str | None = None
    blocking_runs: tuple[str, ...] = ()
