"""CJK-aware, opaque-ciphertext-exempt request metering and context-limit classification."""
from __future__ import annotations

import json

# Fixed allowance for provider-opaque encrypted reasoning items (base64 blobs carry
# cipher framing rather than raw text tokens; counting raw base64 chars inflates 10x+).
OPAQUE_REASONING_TOKENS = 256
# Fixed allowance for materialized base64 image blobs when metering wire-shaped payloads
# (prevents a 600KB PNG from inflating to ~200k fake ASCII tokens during fallback checks).
OPAQUE_IMAGE_TOKENS = 1600

_CONTEXT_LIMIT_MARKERS = (
    'prompt is too long',
    'context_length_exceeded',
    'maximum context length',
    'too many tokens',
    'input is too long',
    'exceeds the context window',
    'exceeds maximum context',
    'context window exceeded',
    'request too large',
    'payload too large',
    'entity too large',
    'token limit exceeded',
)

# Throttling / rate-limit messages (e.g. Bedrock "Throttling error: Too many tokens...")
# must never be misclassified as context window overflow.
_NON_OVERFLOW_MARKERS = (
    'throttling',
    'rate limit',
    'rate_limit',
    'too many requests',
    'tokens per minute',
    'requests per minute',
    'tpm',
    'rpm',
)

# Billing / quota exhaustion errors should fail over immediately rather than retry in backoff.
_QUOTA_MARKERS = (
    'insufficient_quota',
    'exceeded_current_quota',
    'quota exceeded',
    'quota_exceeded',
    'out of budget',
    'available balance',
    'insufficient balance',
    'insufficient_balance',
    'credit balance',
    'billing',
    'monthly usage limit',
    'usage limit reached',
    'account_quota',
    'subscription_sharing_usage_limit_exceeded',
)


def estimate_text_tokens(text: str) -> int:
    """Fast, strictly monotonic token estimate: ceil(ascii / 4 + non_ascii * 1.0).

    Centered between large-vocab BPE (~0.7 tok/CJK char on o200k/DeepSeek/Qwen)
    and mid-size BPE (~1.0-1.25 tok/CJK char on cl100k/Claude); live provider
    usage calibration in ContextManager refines the exact ratio after step 1.
    """
    if not text:
        return 0
    ascii_n = len(text.encode('ascii', 'ignore'))
    non_ascii_n = len(text) - ascii_n
    return (ascii_n + non_ascii_n * 4 + 3) // 4


def _sanitize_oai_chat_parts(parts):
    cleaned = None
    opaque = 0
    for idx, part in enumerate(parts):
        if not isinstance(part, dict) or part.get('type') != 'image_url':
            continue
        img = part.get('image_url')
        if isinstance(img, dict) and isinstance(img.get('url'), str) and img['url'].startswith('data:'):
            if cleaned is None:
                cleaned = list(parts)
            cleaned[idx] = {**part, 'image_url': {**img, 'url': '<image>'}}
            opaque += OPAQUE_IMAGE_TOKENS
        elif isinstance(img, str) and img.startswith('data:'):
            if cleaned is None:
                cleaned = list(parts)
            cleaned[idx] = {**part, 'image_url': '<image>'}
            opaque += OPAQUE_IMAGE_TOKENS
    return cleaned, opaque


def _sanitize_oai_responses_parts(parts):
    cleaned = None
    opaque = 0
    for idx, part in enumerate(parts):
        if not isinstance(part, dict) or part.get('type') != 'input_image':
            continue
        url = part.get('image_url')
        if isinstance(url, str) and url.startswith('data:'):
            if cleaned is None:
                cleaned = list(parts)
            cleaned[idx] = {**part, 'image_url': '<image>'}
            opaque += OPAQUE_IMAGE_TOKENS
    return cleaned, opaque


def _sanitize_anthropic_blocks(blocks, *, strip_thinking: bool = False):
    cleaned = None
    opaque = 0
    for idx, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        btype = block.get('type')
        if strip_thinking and btype == 'thinking' and 'signature' in block:
            if cleaned is None:
                cleaned = list(blocks)
            cleaned[idx] = {k: v for k, v in block.items() if k != 'signature'}
        elif strip_thinking and btype == 'redacted_thinking' and 'data' in block:
            if cleaned is None:
                cleaned = list(blocks)
            cleaned[idx] = {k: v for k, v in block.items() if k != 'data'}
            opaque += OPAQUE_REASONING_TOKENS
        elif btype == 'image' and isinstance(block.get('source'), dict) and 'data' in block['source']:
            if cleaned is None:
                cleaned = list(blocks)
            src = {k: v for k, v in block['source'].items() if k != 'data'}
            cleaned[idx] = {**block, 'source': src}
            opaque += OPAQUE_IMAGE_TOKENS
        elif btype == 'tool_result' and isinstance(block.get('content'), list):
            inner, inner_opaque = _sanitize_anthropic_blocks(block['content'], strip_thinking=False)
            if inner is not None:
                if cleaned is None:
                    cleaned = list(blocks)
                cleaned[idx] = {**block, 'content': inner}
                opaque += inner_opaque
    return cleaned, opaque


def sanitize_for_metering(payload, *, protocol: str = 'oai_chat'):
    """Strip non-semantic opaque blobs (base64 images, encrypted_content, thinking signatures) without mutating payload.

    Returns ``(sanitized_payload, opaque_token_allowance)``.
    """
    if not isinstance(payload, dict):
        return payload, 0
    if protocol == 'oai_chat':
        messages = payload.get('messages')
        if not isinstance(messages, list):
            return payload, 0
        opaque_tokens = 0
        cleaned_msgs = None
        for m_idx, msg in enumerate(messages):
            if not isinstance(msg, dict) or not isinstance(msg.get('content'), list):
                continue
            cleaned_parts, added = _sanitize_oai_chat_parts(msg['content'])
            if cleaned_parts is not None:
                if cleaned_msgs is None:
                    cleaned_msgs = list(messages)
                cleaned_msgs[m_idx] = {**msg, 'content': cleaned_parts}
                opaque_tokens += added
        if cleaned_msgs is None:
            return payload, 0
        return {**payload, 'messages': cleaned_msgs}, opaque_tokens
    if protocol == 'oai_responses':
        items = payload.get('input')
        if not isinstance(items, list):
            return payload, 0
        opaque_tokens = 0
        cleaned = None
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            if item.get('type') == 'reasoning' and 'encrypted_content' in item:
                if cleaned is None:
                    cleaned = list(items)
                cleaned[idx] = {k: v for k, v in item.items() if k != 'encrypted_content'}
                opaque_tokens += OPAQUE_REASONING_TOKENS
            elif isinstance(item.get('content'), list):
                cleaned_parts, added = _sanitize_oai_responses_parts(item['content'])
                if cleaned_parts is not None:
                    if cleaned is None:
                        cleaned = list(items)
                    cleaned[idx] = {**item, 'content': cleaned_parts}
                    opaque_tokens += added
            elif item.get('type') == 'function_call_output' and isinstance(item.get('output'), list):
                cleaned_parts, added = _sanitize_oai_responses_parts(item['output'])
                if cleaned_parts is not None:
                    if cleaned is None:
                        cleaned = list(items)
                    cleaned[idx] = {**item, 'output': cleaned_parts}
                    opaque_tokens += added
        if cleaned is None:
            return payload, 0
        return {**payload, 'input': cleaned}, opaque_tokens
    if protocol == 'anthropic_messages':
        messages = payload.get('messages')
        if not isinstance(messages, list):
            return payload, 0
        opaque_tokens = 0
        cleaned_msgs = None
        for m_idx, msg in enumerate(messages):
            if not isinstance(msg, dict) or not isinstance(msg.get('content'), list):
                continue
            cleaned_blocks, added = _sanitize_anthropic_blocks(
                msg['content'], strip_thinking=(msg.get('role') == 'assistant'))
            if cleaned_blocks is not None:
                if cleaned_msgs is None:
                    cleaned_msgs = list(messages)
                cleaned_msgs[m_idx] = {**msg, 'content': cleaned_blocks}
                opaque_tokens += added
        if cleaned_msgs is None:
            return payload, 0
        return {**payload, 'messages': cleaned_msgs}, opaque_tokens
    return payload, 0


def estimate_json_tokens(payload, *, protocol: str = 'oai_chat') -> int:
    """Estimate token count for a wire-shaped request payload."""
    sanitized, opaque_tokens = sanitize_for_metering(payload, protocol=protocol)
    encoded = json.dumps(sanitized, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    return estimate_text_tokens(encoded) + opaque_tokens


def flatten_error_details(*details) -> str:
    """Flatten heterogeneous SDK/HTTP error fields into a lowercase search string."""
    parts = []
    for item in details:
        if item is None:
            continue
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, dict):
            err = item.get('error')
            if isinstance(err, dict):
                parts.extend(str(err.get(k) or '') for k in ('code', 'type', 'param', 'message'))
            parts.extend(str(item.get(k) or '') for k in ('code', 'type', 'message'))
        else:
            parts.append(str(item))
    return ' '.join(parts).lower()


def is_quota_error(status_code: int | None, *details) -> bool:
    """Distinguish non-retryable billing/quota exhaustion from transient 429 rate limits."""
    if status_code == 402:
        return True
    if status_code not in (400, 403, 429):
        return False
    haystack = flatten_error_details(*details)
    return any(marker in haystack for marker in _QUOTA_MARKERS)


def is_context_limit_error(status_code: int | None, *details) -> bool:
    """Classify provider 400/413/422 errors indicating prompt/context window overflow."""
    if status_code == 413:
        return True
    if status_code not in (400, 422):
        return False
    haystack = flatten_error_details(*details)
    if any(marker in haystack for marker in _NON_OVERFLOW_MARKERS):
        return False
    return any(marker in haystack for marker in _CONTEXT_LIMIT_MARKERS)
