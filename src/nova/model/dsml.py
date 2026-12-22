"""Conservative DSML tool-markup leak detection, not a tool-call parser."""
import re

# Both fullwidth/ASCII bars, doubled bars and whitespace occur in real archives.
_TAG = re.compile(r'<\s*/?\s*[｜|]+\s*DSML\s*[｜|]+\s*(?:[a-z_]+)?[^<>\n]*>?', re.I)
_QUOTED = re.compile(r'```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`|"[^"\n]*<[^"\n]*DSML[^"\n]*"|\'[^\'\n]*<[^\'\n]*DSML[^\'\n]*\'', re.I)
_DISCUSSION = re.compile(r'(?:literal|example|closing\s+tag|tag\s+is|示例|例如|结束标签|闭合标签|标签是|标签为)\s*[:：=]?\s*$', re.I)


def has_dsml_leak(text: str) -> bool:
    """Ignore quoted examples; detect raw structural markup and broken tails.

    An unquoted standalone tag is ambiguous and treated as corruption. Callers
    must not retry a reply which already contains structured tool calls.
    """
    # Preserve offsets/newlines while hiding fenced/inline quoted examples.
    text = _QUOTED.sub(lambda m: re.sub(r'[^\n]', ' ', m.group()), text)
    text = re.sub(r'(?m)^\s*>[^\n]*', '', text)
    for match in _TAG.finditer(text):
        before, after = text[:match.start()], text[match.end():]
        prefix = before.rsplit('\n', 1)[-1]
        if _DISCUSSION.search(prefix):
            continue
        tag = match.group()
        # Raw opening tool structures/attributes or a tag on its own line.
        if re.search(r'\b(?:name|string)\s*=', tag) or not prefix.strip():
            return True
        if '<summary>' in before and '</summary>' not in before:
            return True
        # Closing fragments at the response tail, including trailing punctuation.
        if not after.strip(' \t\r\n.,;:!。；，！'):
            return True
    return False


class ReplyRejection:
    """Protocol decision only; host owns audit and the shared request budget."""
    reason = 'dsml_protocol_leak'
    max_rejections = 3


def reply_rejection(reply):
    """Structured calls take precedence; never replay their side effects."""
    return ReplyRejection() if not reply.calls and has_dsml_leak(reply.text) else None
