"""Display-only summary extraction; never rewrite model history."""
import re


SUMMARY = re.compile(r'<summary>(.*?)</summary>', re.DOTALL)


def split_summary(text):
    """Only well-formed, single-line summaries of at most 30 code points are public.

    Invalid markup remains in details rather than silently losing model output.
    """
    summaries = []

    def extract(match):
        value = match.group(1)
        if (value and len(value) <= 30 and value == value.strip()
                and not any(ord(c) < 32 or c in '<>\u007f\u0085\u2028\u2029' for c in value)):
            summaries.append(value)
            return ''
        return match.group(0)

    body = SUMMARY.sub(extract, text).strip()
    return summaries, body
