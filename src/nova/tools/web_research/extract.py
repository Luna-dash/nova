"""HTML-to-Markdown extraction, DuckDuckGo parsing, MIME classification, and anti-bot heuristics."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from nova.tools.web_research.config import (
    MIN_DIRECT_TEXT_CHARS,
    _CAPTCHA_MARKERS,
    _JS_SHELL_MARKERS,
)

_VOID_TAGS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
})
_CHALLENGE_TITLE_MARKERS = (
    'just a moment',
    'attention required',
    'access denied',
    'verify you are human',
    'robot or human',
    'security check',
    'ddos-guard',
)
_EXACT_CHALLENGE_TITLES = frozenset({
    'just a moment',
    'attention required',
    'access denied',
    'verify you are human',
    'are you a robot',
    'robot or human',
    'security check',
    'human verification',
    'ddos-guard',
    'bot verification',
})
_LOGIN_TITLE_MARKERS = (
    'sign in',
    'log in',
    'login',
    'member login',
    'account login',
    '登录',
    '用户登录',
)
_LOGIN_TEXT_MARKERS = (
    'sign in to continue',
    'log in to continue',
    'please sign in',
    'please log in',
    'login required',
    'authentication required',
    'enter your password',
    'forgot your password',
    'forgot password',
    '请先登录',
    '登录后继续',
)
_PASSWORD_INPUT_RE = re.compile(
    r'<input\b[^>]*(?:type\s*=\s*["\']?password\b|autocomplete\s*=\s*["\']?(?:current-password|new-password|one-time-code)\b)',
    re.I,
)
_FORM_TAG_RE = re.compile(r'<form\b', re.I)
_FORM_BLOCK_RE = re.compile(r'<form\b[^>]*>.*?</form>', re.I | re.S)
_LOGIN_SENTENCE_RE = re.compile(
    r'(?:\b(?:sign[\s-]+in|log[\s-]+in|login|signin|password|passcode|two-factor|2fa|one-time\s+code|'
    r'authentication\s+required|create\s+an?\s+account|forgot\s+(?:your\s+)?password|'
    r'remember\s+me|single\s+sign-on|sso)\b|'
    r'请先登录|登录后继续|用户登录|忘记密码|输入密码|账号登录|扫码登录)',
    re.I,
)


def _sanitize_result_url(raw: str, *, base_url: str = '') -> str:
    text = str(raw or '').strip()
    if not text:
        return ''
    if base_url and not text.startswith(('http://', 'https://')):
        text = urljoin(base_url, text)
    parsed = urlsplit(text)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return ''
    return text[:2048]


def _classify_content_type(content_type: str, raw: bytes) -> tuple[str, str]:
    """Return (kind, mime) where kind is 'html' | 'text' | 'pdf' | 'binary'."""
    mime = (content_type or '').split(';', 1)[0].strip().lower()
    if mime == 'application/pdf' or (not mime and raw[:5] == b'%PDF-'):
        return 'pdf', mime or 'application/pdf'
    if mime in ('text/html', 'application/xhtml+xml'):
        return 'html', mime
    if (mime.startswith('text/')
            or mime in ('application/json', 'application/xml', 'application/javascript',
                        'application/x-javascript', 'application/ecmascript', 'application/rss+xml',
                        'application/atom+xml')
            or mime.endswith(('+json', '+xml'))):
        return 'text', mime
    if mime and (
        mime.startswith(('image/', 'audio/', 'video/', 'font/'))
        or mime in ('application/octet-stream', 'application/zip', 'application/gzip',
                    'application/x-gzip', 'application/x-tar', 'application/x-7z-compressed',
                    'application/x-rar-compressed', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    'application/msword', 'application/vnd.ms-excel', 'application/wasm')
    ):
        return 'binary', mime
    # Sniff unknown/empty Content-Type for binary payloads (high NUL density).
    sample = raw[:4096]
    if sample:
        nul_count = sample.count(b'\x00')
        if nul_count > max(4, len(sample) // 20):
            return 'binary', mime or 'application/octet-stream'
    head = sample[:512].lower()
    if b'<html' in head or b'<!doctype html' in head:
        return 'html', mime or 'text/html'
    return 'text', mime or 'text/plain'


def _decode_bytes(data: bytes, content_type: str) -> str:
    match = re.search(r'charset=([A-Za-z0-9._-]+)', content_type or '', re.I)
    enc = match.group(1) if match else ''
    if not enc:
        meta_m = re.search(br'<meta[^>]+charset=["\']?\s*([A-Za-z0-9._-]+)', data[:2048], re.I)
        if meta_m:
            enc = meta_m.group(1).decode('ascii', errors='ignore')
    enc = enc or 'utf-8'
    try:
        return data.decode(enc, errors='replace')
    except LookupError:
        return data.decode('utf-8', errors='replace')


class _ArticleExtractor(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown-ish readable text extractor."""

    SKIP_TAGS = frozenset({
        'script', 'style', 'noscript', 'svg', 'canvas', 'iframe', 'template',
        'nav', 'footer', 'header', 'aside',
    })
    BLOCK_TAGS = frozenset({'p', 'div', 'section', 'article', 'main', 'blockquote', 'tr', 'br', 'hr'})
    HEADING_TAGS = {'h1': '# ', 'h2': '## ', 'h3': '### ', 'h4': '#### '}

    def __init__(self, *, base_url: str = ''):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_stack: list[str] = []
        self.in_title = False
        self.in_pre = False
        self.title_parts: list[str] = []
        self.chunks: list[str] = []
        self.non_form_chunks: list[str] = []
        self._form_depth = 0
        self._row_cell_count = 0
        self._link_href: str | None = None
        self._link_in_form = False
        self._link_buf: list[str] = []

    def _emit(self, piece: str) -> None:
        if self._link_href is not None:
            self._link_buf.append(piece)
        else:
            self.chunks.append(piece)
            if self._form_depth == 0:
                self.non_form_chunks.append(piece)

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if self.skip_stack:
            if t in ('main', 'article') and all(s in ('nav', 'header', 'footer', 'aside') for s in self.skip_stack):
                self.skip_stack.clear()
            else:
                if t in self.SKIP_TAGS and t not in _VOID_TAGS:
                    self.skip_stack.append(t)
                return
        if t in self.SKIP_TAGS:
            if t not in _VOID_TAGS:
                self.skip_stack.append(t)
            return
        if t == 'form':
            self._form_depth += 1
        elif t == 'title':
            self.in_title = True
        elif t == 'pre':
            self.in_pre = True
            self._emit('\n```\n')
        elif t in self.HEADING_TAGS:
            self._emit('\n\n' + self.HEADING_TAGS[t])
        elif t == 'li':
            self._emit('\n- ')
        elif t == 'tr':
            self._row_cell_count = 0
            self._emit('\n')
        elif t in ('td', 'th'):
            if self._row_cell_count > 0:
                self._emit(' | ')
            self._row_cell_count += 1
        elif t == 'a' and self._link_href is None:
            href = dict(attrs).get('href', '')
            clean = _sanitize_result_url(href, base_url=self.base_url) if href and not href.startswith('#') else ''
            if clean:
                self._link_href = clean
                self._link_in_form = self._form_depth > 0
                self._link_buf = []
        elif t in self.BLOCK_TAGS:
            self._emit('\n')

    def handle_endtag(self, tag):
        t = tag.lower()
        if self.skip_stack:
            if t in self.skip_stack:
                idx = len(self.skip_stack) - 1 - self.skip_stack[::-1].index(t)
                del self.skip_stack[idx:]
            elif t in ('body', 'html', 'main', 'article'):
                # Recover if a malformed skip tag was never closed before structural container end.
                self.skip_stack.clear()
            return
        if t == 'form':
            if self._form_depth > 0:
                self._form_depth -= 1
        elif t in ('body', 'html'):
            self._form_depth = 0
        elif t == 'title':
            self.in_title = False
        elif t == 'pre':
            self.in_pre = False
            self._emit('\n```\n')
        elif t == 'a' and self._link_href is not None:
            href = self._link_href
            in_form = self._link_in_form
            label = re.sub(r'\s+', ' ', ''.join(self._link_buf)).strip()
            self._link_href = None
            self._link_in_form = False
            self._link_buf = []
            if label:
                rendered = label if (label == href or len(href) > 240) else f'[{label}]({href})'
                self.chunks.append(rendered)
                if not in_form:
                    self.non_form_chunks.append(rendered)
        elif t in self.HEADING_TAGS or t in ('p', 'article', 'section', 'blockquote'):
            self._emit('\n')

    def handle_data(self, data):
        if self.skip_stack or not data:
            return
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.in_pre:
            self._emit(data)
            return
        collapsed = re.sub(r'[ \t\r\f\v\n]+', ' ', data)
        if collapsed.strip():
            self._emit(collapsed)
        elif collapsed == ' ':
            # Preserve inline word boundaries between adjacent tags like <code>foo</code> <b>bar</b>.
            target = self._link_buf if self._link_href is not None else self.chunks
            if target and not target[-1].endswith((' ', '\n', '\t')):
                target.append(' ')
            if self._link_href is None and self._form_depth == 0:
                if self.non_form_chunks and not self.non_form_chunks[-1].endswith((' ', '\n', '\t')):
                    self.non_form_chunks.append(' ')

    @staticmethod
    def _clean_chunks(chunks: list[str]) -> str:
        text = ''.join(chunks)
        text = re.sub(r'[ \t]+\n', '\n', text)
        text = re.sub(r'\n[ \t]+', '\n', text)
        return re.sub(r'\n{3,}', '\n\n', text).strip()

    def result(self) -> tuple[str, str]:
        if self._link_href is not None:
            label = re.sub(r'\s+', ' ', ''.join(self._link_buf)).strip()
            in_form = self._link_in_form
            if label:
                self.chunks.append(label)
                if not in_form:
                    self.non_form_chunks.append(label)
            self._link_href = None
            self._link_in_form = False
            self._link_buf = []
        title = re.sub(r'\s+', ' ', ''.join(self.title_parts)).strip()[:300]
        return title, self._clean_chunks(self.chunks)

    def non_form_text(self) -> str:
        return self._clean_chunks(self.non_form_chunks)


class _DDGParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._cur: dict | None = None
        self._in_title = False
        self._snippet_tag: str | None = None
        self._snippet_depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr = dict(attrs)
        cls = attr.get('class', '')
        if self._snippet_tag is not None:
            if t == self._snippet_tag:
                self._snippet_depth += 1
            return
        if t == 'a' and 'result__a' in cls:
            href = attr.get('href', '')
            if 'uddg=' in href:
                qs = parse_qs(urlsplit(href).query)
                href = (qs.get('uddg') or [href])[0]
            clean = _sanitize_result_url(href)
            # Filter out DuckDuckGo ad tracking links.
            if clean and 'duckduckgo.com/y.js' in clean.lower():
                clean = ''
            self._cur = {'title': '', 'url': clean, 'snippet': ''}
            self._in_title = True
            self._buf = []
        elif 'result__snippet' in cls and self._cur is not None:
            self._snippet_tag = t
            self._snippet_depth = 1
            self._buf = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == 'a' and self._in_title and self._cur is not None:
            self._cur['title'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:200]
            self._in_title = False
            if self._cur['url']:
                self.results.append(self._cur)
        elif self._snippet_tag is not None and t == self._snippet_tag and self._cur is not None:
            self._snippet_depth -= 1
            if self._snippet_depth <= 0:
                self._cur['snippet'] = re.sub(r'\s+', ' ', ''.join(self._buf)).strip()[:500]
                self._snippet_tag = None
                self._snippet_depth = 0

    def handle_data(self, data):
        if self._in_title or self._snippet_tag is not None:
            self._buf.append(data)


def _unique_text_stats(text: str) -> tuple[int, float]:
    """Return (unique_segment_chars, unique_token_ratio) to distinguish repetitive gate boilerplate from articles."""
    if not text:
        return 0, 0.0
    segments = [
        re.sub(r'\s+', ' ', seg).strip().lower()
        for seg in re.split(r'[\n.!?。！？]+', text)
        if seg.strip()
    ]
    uniq_seg_chars = sum(len(s) for s in dict.fromkeys(segments))
    tokens = re.findall(r'[a-z0-9\u4e00-\u9fff]+', text.lower())
    ratio = (len(set(tokens)) / len(tokens)) if tokens else 0.0
    return uniq_seg_chars, ratio


def _non_login_content_stats(text: str) -> tuple[int, int, float]:
    """Return (substantive_raw_chars, substantive_unique_chars, login_segment_ratio) excluding login boilerplate sentences."""
    clean = (text or '').strip()
    if not clean:
        return 0, 0, 0.0
    segments = [
        re.sub(r'\s+', ' ', seg).strip()
        for seg in re.split(r'[\n.!?。！？]+', clean)
        if seg.strip()
    ]
    if not segments:
        return 0, 0, 0.0
    substantive = [seg for seg in segments if not _LOGIN_SENTENCE_RE.search(seg)]
    raw_chars = sum(len(seg) for seg in substantive)
    uniq_chars = sum(len(seg) for seg in dict.fromkeys(seg.lower() for seg in substantive))
    login_ratio = (len(segments) - len(substantive)) / len(segments)
    return raw_chars, uniq_chars, login_ratio


def _looks_like_login_wall(
    raw_html: str,
    extracted_text: str = '',
    *,
    title: str = '',
    status: int = 200,
    non_form_text: str | None = None,
) -> bool:
    """Detect dedicated login walls using non-form content independence, title, form signals, and repetition."""
    if status == 401:
        return True
    low_title = (title or '').strip().lower()
    low_text = (extracted_text or '').lower()
    has_pwd_input = bool(_PASSWORD_INPUT_RE.search(raw_html or ''))
    has_form = bool(_FORM_TAG_RE.search(raw_html or ''))
    title_login = any(m in low_title for m in _LOGIN_TITLE_MARKERS)
    text_login = any(m in low_text for m in _LOGIN_TEXT_MARKERS)
    if not (has_pwd_input or title_login or text_login):
        return False

    if non_form_text is None:
        if raw_html and '<' in raw_html:
            stripped_html = _FORM_BLOCK_RE.sub(' ', raw_html)
            ext = _ArticleExtractor()
            ext.feed(stripped_html)
            _, non_form_text = ext.result()
        else:
            non_form_text = extracted_text or ''

    nf_clean = (non_form_text or '').strip()
    nf_text_login = any(m in nf_clean.lower() for m in _LOGIN_TEXT_MARKERS)
    sub_raw, sub_uniq, login_ratio = _non_login_content_stats(nf_clean)

    # Substantial diverse non-login content outside forms -> genuine article even if a login widget/modal exists.
    if sub_uniq >= 400 and login_ratio < 0.5:
        return False

    # Independent readable content outside forms on a non-login-titled page (e.g., short article + sidebar login box).
    has_independent_content = (
        sub_uniq >= 180
        or (not title_login and not nf_text_login and sub_raw >= 200 and login_ratio < 0.25)
    )
    if has_independent_content and not title_login and not nf_text_login:
        return False

    # Legacy whole-page <form> wrappers (e.g., WebForms articles) with no login title/prompt and diverse body prose.
    if not title_login and not text_login:
        _, total_sub_uniq, total_login_ratio = _non_login_content_stats(extracted_text or '')
        if total_sub_uniq >= 600 and total_login_ratio < 0.25:
            return False

    if has_pwd_input and (title_login or text_login or has_form or sub_uniq < 180):
        return True
    if title_login and (
        text_login
        or (has_form and not has_independent_content)
        or (not has_independent_content and len(nf_clean) < 400)
    ):
        return True
    if status >= 400 and text_login and not has_independent_content:
        return True
    return False


def _classify_html_gate(
    raw_html: str,
    extracted_text: str = '',
    *,
    title: str = '',
    status: int = 200,
    non_form_text: str | None = None,
) -> str | None:
    """Classify strong anti-bot/CAPTCHA gates, login walls, and JS shells.

    Returns 'captcha_or_anti_bot_gate' | 'login_required' | 'js_rendering_required' | None.
    Strong title + corroborating challenge evidence is not defeated merely by padded/repetitive length,
    while genuine long articles that discuss CAPTCHA or embed a comment widget remain allowed.
    """
    low_title = (title or '').strip().lower()
    norm_title = re.sub(r'[\s.!|:-]+$', '', re.sub(r'^[\s.!|:-]+', '', low_title))
    low_text = (extracted_text or '').lower()
    low_html = (raw_html or '').lower()
    text_len = len((extracted_text or '').strip())

    title_hit = any(m in low_title for m in _CHALLENGE_TITLE_MARKERS)
    exact_title_hit = norm_title in _EXACT_CHALLENGE_TITLES
    body_marker_hit = any(m in low_text or m in low_html for m in _CAPTCHA_MARKERS)

    # 1. Challenge/error HTTP status + any challenge signal -> always blocked regardless of body length.
    if (status == 202 or status >= 400) and (title_hit or body_marker_hit):
        return 'captcha_or_anti_bot_gate'

    # 2. Short page (<800 chars) with challenge title or anti-bot markers -> blocked.
    if text_len < 800 and (title_hit or body_marker_hit):
        return 'captcha_or_anti_bot_gate'

    # 3. Longer 200 page with strong challenge title: check whether body is boilerplate/repetitive challenge text
    # rather than a genuine diverse article discussing CAPTCHA.
    if title_hit:
        uniq_chars, uniq_ratio = _unique_text_stats(extracted_text or '')
        repetitive_or_thin = uniq_chars < 500 or (uniq_chars < 1000 and uniq_ratio < 0.22)
        if exact_title_hit and ((body_marker_hit and uniq_chars < 1000) or repetitive_or_thin):
            return 'captcha_or_anti_bot_gate'
        if body_marker_hit and repetitive_or_thin:
            return 'captcha_or_anti_bot_gate'

    # 4. Dedicated login wall takes priority over JS-shell fallback so login URLs are not forwarded to extractors.
    if _looks_like_login_wall(
        raw_html, extracted_text, title=title, status=status, non_form_text=non_form_text,
    ):
        return 'login_required'

    # 5. JS rendering shell (only relevant for 2xx responses).
    if 200 <= status < 300 and _looks_like_js_shell(raw_html, extracted_text or ''):
        return 'js_rendering_required'
    return None


def _looks_like_captcha(raw_html: str, extracted_text: str = '', *, title: str = '', status: int = 200) -> bool:
    """Backward-compatible wrapper around _classify_html_gate for anti-bot / CAPTCHA gate checks."""
    return _classify_html_gate(raw_html, extracted_text, title=title, status=status) == 'captcha_or_anti_bot_gate'


def _looks_like_js_shell(raw_html: str, extracted_text: str) -> bool:
    if len(extracted_text) >= MIN_DIRECT_TEXT_CHARS:
        return False
    low = (raw_html or '').lower()
    return any(marker in low for marker in _JS_SHELL_MARKERS) or len(extracted_text) < 80
