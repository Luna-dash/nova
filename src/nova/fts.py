"""Shared SQLite FTS5 helpers for CJK-safe tokenization, query compilation, and snippets."""
import re

_CJK_RE = re.compile(r'([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])')
_TOKEN_RE = re.compile(
    r'([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+)|'
    r'((?:[^\W\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]|-)+)(\*?)',
)
_SPACE_RE = re.compile(r'\s+')
_IDENT_SPLIT_RE = re.compile(r'[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)+')
MAX_TERMS = 24


def index_text(text: str) -> str:
    """Space CJK ideographs and append _/- split sub-tokens so both exact and sub-word FTS queries hit."""
    if not text:
        return ''
    extras: list[str] = []
    seen: set[str] = set()
    for match in _IDENT_SPLIT_RE.finditer(text):
        for part in re.split(r'[_-]+', match.group(0)):
            low = part.casefold()
            if len(part) >= 2 and low not in seen:
                seen.add(low)
                extras.append(part)
    enriched = f"{text} {' '.join(extras)}" if extras else text
    return cjk_space(enriched)


def cjk_space(text: str) -> str:
    """Separate CJK ideographs with spaces for SQLite FTS5 unicode61 indexing."""
    if not text:
        return ''
    spaced = _CJK_RE.sub(r' \1 ', text)
    return _SPACE_RE.sub(' ', spaced).strip()


def query_terms(query: str) -> list[str]:
    """Extract normalized searchable terms (preserving CJK phrases and ASCII tokens)."""
    if not query:
        return []
    terms = []
    for match in _TOKEN_RE.finditer(query):
        cjk, word, _star = match.groups()
        if cjk:
            terms.append(cjk)
        elif word and word.strip('-'):
            terms.append(word)
        if len(terms) >= MAX_TERMS:
            break
    return terms


def _cjk_bigrams(cjk: str) -> list[str]:
    if len(cjk) <= 2:
        return [cjk]
    return [cjk[i:i + 2] for i in range(len(cjk) - 1)]


def relaxed_terms(query: str) -> list[str]:
    """Extract normalized search terms, prioritizing ASCII/identifier tokens alongside CJK bigrams."""
    if not query:
        return []
    words: list[str] = []
    cjk_grams: list[str] = []
    seen: set[str] = set()

    def collect(bucket: list[str], value: str) -> None:
        key = value.casefold()
        if key not in seen:
            seen.add(key)
            bucket.append(value)

    for match in _TOKEN_RE.finditer(query):
        cjk, word, _star = match.groups()
        if cjk:
            for gram in _cjk_bigrams(cjk):
                collect(cjk_grams, gram)
        elif word and word.strip('-'):
            collect(words, word)

    # Reserve up to half the budget for ASCII/identifier tokens so long CJK prompts never drop trailing keywords.
    word_budget = min(len(words), MAX_TERMS // 2) if cjk_grams else min(len(words), MAX_TERMS)
    cjk_budget = min(len(cjk_grams), MAX_TERMS - word_budget)
    extra_words = min(len(words) - word_budget, MAX_TERMS - word_budget - cjk_budget)
    return [*words[:word_budget + extra_words], *cjk_grams[:cjk_budget]]


def compile_fts_query(query: str) -> str | None:
    """Compile arbitrary user text into a syntax-safe SQLite FTS5 MATCH expression."""
    if not query or not query.strip():
        return None
    parts = []
    for match in _TOKEN_RE.finditer(query):
        cjk, word, star = match.groups()
        if cjk:
            phrase = ' '.join(cjk)
            parts.append(f'"{phrase}"')
        elif word and word.strip('-'):
            escaped = word.replace('"', '""')
            parts.append(f'"{escaped}"*' if star else f'"{escaped}"')
        if len(parts) >= MAX_TERMS:
            break
    return ' '.join(parts) if parts else None


def compile_fts_relaxed_query(query: str) -> str | None:
    """Compile an OR-relaxed FTS5 query with CJK bigrams, preserving ASCII/identifier tokens."""
    if not query or not query.strip():
        return None
    words: list[str] = []
    cjk_exprs: list[str] = []
    seen: set[str] = set()

    def collect(bucket: list[str], expr: str) -> None:
        key = expr.casefold()
        if key not in seen:
            seen.add(key)
            bucket.append(expr)

    for match in _TOKEN_RE.finditer(query):
        cjk, word, star = match.groups()
        if cjk:
            for gram in _cjk_bigrams(cjk):
                collect(cjk_exprs, f'"{" ".join(gram)}"')
        elif word and word.strip('-'):
            escaped = word.replace('"', '""')
            collect(words, f'"{escaped}"*' if star else f'"{escaped}"')

    word_budget = min(len(words), MAX_TERMS // 2) if cjk_exprs else min(len(words), MAX_TERMS)
    cjk_budget = min(len(cjk_exprs), MAX_TERMS - word_budget)
    extra_words = min(len(words) - word_budget, MAX_TERMS - word_budget - cjk_budget)
    parts = [*words[:word_budget + extra_words], *cjk_exprs[:cjk_budget]]
    return ' OR '.join(parts) if parts else None


def centered_snippet(text: str, query: str | None = None, max_chars: int = 240) -> str:
    """Return a bounded excerpt centered on the earliest match of query in text."""
    if max_chars <= 0 or not text:
        return ''
    clean = _SPACE_RE.sub(' ', text).strip()
    if len(clean) <= max_chars:
        return clean
    pos = -1
    if query:
        lower = clean.casefold()
        raw = query.strip().casefold()
        if raw:
            pos = lower.find(raw)
        if pos < 0:
            candidates = list(dict.fromkeys((*query_terms(query), *relaxed_terms(query))))
            for term in sorted(candidates, key=len, reverse=True):
                found = lower.find(term.casefold())
                if found >= 0:
                    pos = found
                    break
    if pos < 0:
        return clean[:max_chars - 1] + '…' if max_chars > 1 else clean[:max_chars]
    half = max_chars // 2
    start = max(0, pos - half)
    end = start + max_chars
    if end > len(clean):
        end = len(clean)
        start = max(0, end - max_chars)
    prefix = '…' if start > 0 else ''
    suffix = '…' if end < len(clean) else ''
    budget = max(1, max_chars - len(prefix) - len(suffix))
    snippet = clean[start:start + budget]
    return f'{prefix}{snippet}{suffix}'[:max_chars]
