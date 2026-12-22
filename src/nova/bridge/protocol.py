"""nova-bridge-2 wire framing helpers."""
from __future__ import annotations

from typing import Any

from nova.bridge.errors import BRIDGE_INVALID_ARGS, NovaError

PROTOCOL_V2 = 2


def is_v2_envelope(envelope: Any) -> bool:
    return isinstance(envelope, dict) and envelope.get('v') == PROTOCOL_V2


def make_hello_ack(
    *,
    epoch: str,
    seq: int,
    features: dict[str, bool],
    plugins: list[str],
    ops: dict[str, Any],
) -> dict[str, Any]:
    return {
        'v': PROTOCOL_V2,
        'kind': 'hello_ack',
        'epoch': epoch,
        'seq': seq,
        'features': features,
        'plugins': plugins,
        'ops': ops,
    }


def make_res_ok(req_id: str, result: Any) -> dict[str, Any]:
    return {'v': PROTOCOL_V2, 'kind': 'res', 'id': req_id, 'ok': True, 'result': result}


def make_res_err(req_id: str | None, error: NovaError) -> dict[str, Any]:
    return {'v': PROTOCOL_V2, 'kind': 'res', 'id': req_id, 'ok': False, 'error': error.to_dict()}


def make_stream_chunk(req_id: str, chunk_seq: int, data: Any) -> dict[str, Any]:
    return {'v': PROTOCOL_V2, 'kind': 'stream_chunk', 'id': req_id, 'chunk_seq': chunk_seq, 'data': data}


def make_stream_end_ok(req_id: str, result: Any = None) -> dict[str, Any]:
    frame: dict[str, Any] = {'v': PROTOCOL_V2, 'kind': 'stream_end', 'id': req_id, 'ok': True}
    if result is not None:
        frame['result'] = result
    return frame


def make_stream_end_err(req_id: str, error: NovaError) -> dict[str, Any]:
    return {'v': PROTOCOL_V2, 'kind': 'stream_end', 'id': req_id, 'ok': False, 'error': error.to_dict()}


def make_resync_required(
    *,
    epoch: str,
    seq: int,
    topics: list[str] | tuple[str, ...],
    reason: str,
) -> dict[str, Any]:
    return {
        'v': PROTOCOL_V2,
        'kind': 'resync_required',
        'epoch': epoch,
        'seq': seq,
        'topics': list(topics),
        'reason': reason,
    }


def parse_v2_frame(envelope: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Validate and classify a nova-bridge-2 client frame."""
    kind = envelope.get('kind')
    if kind not in ('hello', 'req', 'cancel', 'shutdown', 'host_res'):
        raise NovaError(BRIDGE_INVALID_ARGS, f'不支持的协议帧类型：{kind!r}', retryable=False)
    if kind in ('req', 'cancel', 'host_res'):
        req_id = envelope.get('id')
        if not isinstance(req_id, str) or not req_id:
            raise NovaError(BRIDGE_INVALID_ARGS, '缺少传输请求编号', retryable=False)
    if kind == 'req':
        op = envelope.get('op')
        if not isinstance(op, str) or not op:
            raise NovaError(BRIDGE_INVALID_ARGS, '缺少操作名称 op', retryable=False)
        args = envelope.get('args')
        if args is not None and not isinstance(args, dict):
            raise NovaError(BRIDGE_INVALID_ARGS, 'args 必须是对象', retryable=False)
    return kind, envelope
