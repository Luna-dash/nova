"""Search, fetch, and site-map provider adapters with cooldown and error classification."""
from __future__ import annotations

import json
import re
import sys
from urllib.parse import urlencode

from nova.tools.web_research.config import (
    MAX_PROVIDER_HTTP_BYTES,
    _clear_cooldown,
    _cooldown_reason,
    _redact_secrets,
    _set_cooldown,
)
from nova.tools.web_research.extract import (
    _ArticleExtractor,
    _DDGParser,
    _classify_content_type,
    _classify_html_gate,
    _decode_bytes,
    _looks_like_captcha,
    _sanitize_result_url,
)
from nova.tools.web_research.http_client import _http_request as _default_http_request


def _call_http(url: str, **kwargs):
    """Look up package-level _http_request via sys.modules so test monkeypatches apply without import cycles."""
    pkg = sys.modules.get('nova.tools.web_research')
    fn = getattr(pkg, '_http_request', _default_http_request) if pkg is not None else _default_http_request
    return fn(url, **kwargs)


def _parse_retry_after(headers: dict[str, str] | None, default: float = 60.0) -> float:
    raw = (headers or {}).get('retry-after', '').strip()
    if not raw:
        return default
    try:
        secs = float(raw)
        return max(10.0, min(600.0, secs))
    except ValueError:
        return default


def _acc_cooldown_target(acc: dict) -> tuple[str, str | None]:
    return (acc.get('_cooldown_id') or acc['id']), acc.get('_scope')


def _settle_provider_response(
    provider: str,
    acc: dict,
    status: int,
    raw: bytes,
    headers: dict[str, str],
    *,
    secrets: tuple[str, ...] | list[str] = (),
) -> tuple[str | None, str]:
    """Decode a key-backed provider response and record scoped cooldown on non-200 status."""
    text = _decode_bytes(raw, headers.get('content-type', ''))
    cd_id, scope = _acc_cooldown_target(acc)
    if status != 200:
        err = _handle_provider_http_status(
            provider, cd_id, status, text, headers=headers, secrets=secrets, scope=scope,
        )
        return err, text
    return None, text


def _clear_account_cooldown(provider: str, acc: dict) -> None:
    cd_id, scope = _acc_cooldown_target(acc)
    _clear_cooldown(provider, cd_id, scope=scope)


def _handle_provider_http_status(
    provider: str,
    account_id: str,
    status: int,
    body_text: str,
    *,
    headers: dict[str, str] | None = None,
    secrets: tuple[str, ...] | list[str] = (),
    scope: str | None = None,
) -> str:
    if status == 401:
        _set_cooldown(provider, 3600.0, 'auth_failed', account_id, scope=scope)
        return 'auth_failed (HTTP 401)'
    if status in (402, 432, 433):
        _set_cooldown(provider, 86400.0, 'quota_exhausted', account_id, scope=scope)
        return f'quota_exhausted (HTTP {status})'
    if status == 403:
        _set_cooldown(provider, 1800.0, 'forbidden', account_id, scope=scope)
        return 'forbidden (HTTP 403)'
    if status == 429:
        wait = _parse_retry_after(headers, default=60.0)
        _set_cooldown(provider, wait, 'rate_limited', account_id, scope=scope)
        return 'rate_limited (HTTP 429)'
    if 500 <= status <= 599:
        _set_cooldown(provider, 30.0, 'server_error', account_id, scope=scope)
    safe_body = _redact_secrets(body_text or '', secrets)
    snippet = re.sub(r'\s+', ' ', safe_body).strip()[:160]
    return f'http_{status}: {snippet}' if snippet else f'http_{status}'


def _parse_json_payload(text: str, *, allow_list: bool = False):
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f'invalid_provider_json: {exc}') from exc
    if isinstance(data, dict) or (allow_list and isinstance(data, list)):
        return data
    raise RuntimeError('invalid_provider_json_shape')


def _dedupe_search_results(items: list[dict], limit: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for item in items:
        url = item.get('url', '')
        norm = url.rstrip('/').lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def _select_accounts(
    cfg: dict,
    provider: str,
    *,
    explicit_provider: bool,
    account_id: str | None = None,
) -> tuple[list[dict], list[dict]]:
    """Return (runnable_accounts, skip_attempts) for a key-backed provider."""
    sec = cfg[provider]
    accounts = list(sec.get('accounts') or [])
    skips: list[dict] = []

    if account_id:
        match = [a for a in accounts if a['id'] == account_id]
        if not match:
            return [], [{'provider': provider, 'account_id': account_id, 'skipped': 'account_not_found'}]
        if match[0].get('endpoint_invalid'):
            return [], [{'provider': provider, 'account_id': account_id, 'account': match[0]['label'], 'skipped': 'invalid_endpoint'}]
        if not match[0].get('api_key'):
            return [], [{'provider': provider, 'account_id': account_id, 'account': match[0]['label'], 'skipped': 'missing_api_key'}]
        return match, []

    if not explicit_provider and not sec.get('enabled', True):
        return [], [{'provider': provider, 'skipped': 'disabled'}]

    runnable: list[dict] = []
    for acc in accounts:
        if not acc.get('enabled', True):
            skips.append({'provider': provider, 'account_id': acc['id'], 'account': acc['label'], 'skipped': 'disabled'})
            continue
        if acc.get('endpoint_invalid'):
            skips.append({'provider': provider, 'account_id': acc['id'], 'account': acc['label'], 'skipped': 'invalid_endpoint'})
            continue
        if not acc.get('api_key'):
            skips.append({'provider': provider, 'account_id': acc['id'], 'account': acc['label'], 'skipped': 'missing_api_key'})
            continue
        cd_id, scope = _acc_cooldown_target(acc)
        reason = _cooldown_reason(provider, cd_id, scope=scope)
        if reason:
            skips.append({'provider': provider, 'account_id': acc['id'], 'account': acc['label'], 'skipped': f'cooldown:{reason}'})
            continue
        runnable.append(acc)

    if not runnable and not skips:
        skips.append({'provider': provider, 'skipped': 'unconfigured'})
    return runnable, skips


# ---- Search adapters ----

def _search_tavily(
    sec: dict,
    acc: dict,
    *,
    query: str,
    limit: int,
    topic: str | None,
    days: int | None,
    include_domains: list[str] | None,
    exclude_domains: list[str] | None,
    secrets: list[str] = (),
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    url = acc['api_base'].rstrip('/') + '/search'
    body: dict = {
        'query': query,
        'max_results': limit,
        'search_depth': sec.get('search_depth', 'basic'),
    }
    if topic:
        body['topic'] = topic
    if days is not None:
        body['days'] = days
    if include_domains:
        body['include_domains'] = include_domains
    if exclude_domains:
        body['exclude_domains'] = exclude_domains
    status, headers, raw, _ = _call_http(
        url,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body=body,
        timeout=25.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('tavily', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        raise RuntimeError(err)
    data = _parse_json_payload(text)
    results = []
    for item in (data.get('results') or []):
        if not isinstance(item, dict):
            continue
        link = _sanitize_result_url(item.get('url') or '')
        if not link:
            continue
        entry = {
            'title': str(item.get('title') or '').strip()[:200],
            'url': link,
            'snippet': re.sub(r'\s+', ' ', str(item.get('content') or '')).strip()[:500],
        }
        if item.get('score') is not None:
            entry['score'] = item['score']
        if item.get('published_date'):
            entry['published_date'] = str(item['published_date'])
        results.append(entry)
    _clear_account_cooldown('tavily', acc)
    out: dict = {'results': _dedupe_search_results(results, limit)}
    if isinstance(data.get('answer'), str) and data['answer'].strip():
        out['answer'] = data['answer'].strip()[:1200]
    return out


def _search_tinyfish(
    acc: dict,
    *,
    query: str,
    limit: int,
    secrets: list[str] = (),
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    url = acc['search_url'].rstrip('/') + '?' + urlencode({'query': query})
    status, headers, raw, _ = _call_http(
        url,
        method='GET',
        headers={'X-API-Key': acc['api_key'], 'Accept': 'application/json'},
        timeout=25.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('tinyfish', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        raise RuntimeError(err)
    data = _parse_json_payload(text, allow_list=True)
    items = (data if isinstance(data, list) else
             data.get('results') or data.get('data') or data.get('items') or data.get('organic') or [])
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        link = _sanitize_result_url(item.get('url') or item.get('link') or '')
        if not link:
            continue
        results.append({
            'title': str(item.get('title') or '').strip()[:200],
            'url': link,
            'snippet': re.sub(r'\s+', ' ', str(item.get('snippet') or item.get('description') or item.get('content') or '')).strip()[:500],
        })
    _clear_account_cooldown('tinyfish', acc)
    return {'results': _dedupe_search_results(results, limit)}


def _search_firecrawl(
    acc: dict,
    *,
    query: str,
    limit: int,
    secrets: list[str] = (),
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    url = acc['api_base'].rstrip('/') + '/search'
    status, headers, raw, _ = _call_http(
        url,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body={'query': query, 'limit': limit},
        timeout=35.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('firecrawl', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        raise RuntimeError(err)
    data = _parse_json_payload(text)
    raw_data = data.get('data')
    items = raw_data.get('web') if isinstance(raw_data, dict) else (raw_data if isinstance(raw_data, list) else [])
    results = []
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        link = _sanitize_result_url(item.get('url') or '')
        if not link:
            continue
        snippet = str(item.get('description') or item.get('markdown') or item.get('content') or '')
        results.append({
            'title': str(item.get('title') or '').strip()[:200],
            'url': link,
            'snippet': re.sub(r'\s+', ' ', snippet).strip()[:500],
        })
    _clear_account_cooldown('firecrawl', acc)
    return {'results': _dedupe_search_results(results, limit)}


def _search_ddg(
    *,
    query: str,
    limit: int,
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    url = 'https://html.duckduckgo.com/html/?' + urlencode({'q': query})
    status, headers, raw, _ = _call_http(url, method='GET', timeout=20.0, cancel_event=cancel_event, deadline=deadline)
    text = _decode_bytes(raw, headers.get('content-type', ''))
    if status in (202, 403, 429) or _looks_like_captcha(text, status=status):
        _set_cooldown('ddg', 300.0, 'blocked_or_captcha')
        raise RuntimeError(f'blocked_or_captcha (HTTP {status})')
    if status != 200:
        raise RuntimeError(f'http_{status}')
    parser = _DDGParser()
    parser.feed(text)
    _clear_cooldown('ddg')
    return {'results': _dedupe_search_results(parser.results, limit)}


# ---- Fetch adapters ----

def _inspect_direct_gate(raw: bytes, ct: str, final_clean: str, status: int) -> str | None:
    """Inspect HTML/text response body on HTTP >= 400 to surface explicit CAPTCHA/login gates before fallback."""
    if not raw:
        return None
    kind, _ = _classify_content_type(ct, raw)
    if kind not in ('html', 'text'):
        return None
    text = _decode_bytes(raw, ct)
    if kind == 'html':
        extractor = _ArticleExtractor(base_url=final_clean)
        extractor.feed(text)
        title, content = extractor.result()
        gate = _classify_html_gate(
            text, content, title=title, status=status, non_form_text=extractor.non_form_text(),
        )
    else:
        gate = _classify_html_gate(text, text, status=status, non_form_text=text)
    return gate if gate in ('captcha_or_anti_bot_gate', 'login_required') else None


def _fetch_direct_http(url: str, *, cancel_event=None, deadline: float | None = None) -> dict:
    status, headers, raw, final_url = _call_http(
        url,
        method='GET',
        headers={'Accept': 'text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5'},
        timeout=20.0,
        reject_local_literal=True,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    ct = headers.get('content-type', '')
    final_clean = _sanitize_result_url(final_url) or url
    if status == 401:
        return {
            'ok': False,
            'error': 'http_401_login_required',
            'gate': 'login',
            'http_status': status,
            'stop_fallback': True,
            'final_url': final_clean,
        }
    if status == 404:
        return {
            'ok': False,
            'error': 'http_404',
            'gate': 'not_found',
            'http_status': status,
            'stop_fallback': True,
            'final_url': final_clean,
        }
    if status >= 400:
        detected_gate = _inspect_direct_gate(raw, ct, final_clean, status)
        if detected_gate == 'captcha_or_anti_bot_gate':
            return {
                'ok': False,
                'error': 'captcha_or_anti_bot_gate',
                'gate': 'captcha',
                'http_status': status,
                'stop_fallback': True,
                'final_url': final_clean,
            }
        if detected_gate == 'login_required':
            return {
                'ok': False,
                'error': 'login_required',
                'gate': 'login',
                'http_status': status,
                'stop_fallback': True,
                'final_url': final_clean,
            }
        err_label = (
            'http_403_access_denied' if status == 403
            else 'http_429_rate_limited' if status == 429
            else f'http_{status}'
        )
        return {'ok': False, 'error': err_label, 'http_status': status, 'stop_fallback': False, 'final_url': final_clean}

    kind, mime = _classify_content_type(ct, raw)
    if kind == 'pdf':
        return {'ok': False, 'error': 'binary_pdf_requires_extractor', 'gate': 'pdf', 'stop_fallback': False, 'final_url': final_clean}
    if kind == 'binary':
        return {'ok': False, 'error': f'unsupported_content_type: {mime}', 'gate': 'unsupported_binary', 'stop_fallback': True, 'final_url': final_clean}

    text = _decode_bytes(raw, ct)
    if kind == 'html':
        extractor = _ArticleExtractor(base_url=final_clean)
        extractor.feed(text)
        title, content = extractor.result()
        gate = _classify_html_gate(
            text, content, title=title, status=status, non_form_text=extractor.non_form_text(),
        )
        if gate == 'captcha_or_anti_bot_gate':
            return {'ok': False, 'error': 'captcha_or_anti_bot_gate', 'gate': 'captcha', 'http_status': status, 'stop_fallback': True, 'final_url': final_clean}
        if gate == 'login_required':
            return {'ok': False, 'error': 'login_required', 'gate': 'login', 'http_status': status, 'stop_fallback': True, 'final_url': final_clean}
        if gate == 'js_rendering_required':
            return {
                'ok': False,
                'error': 'js_rendering_required',
                'gate': 'js_shell',
                'http_status': status,
                'stop_fallback': False,
                'final_url': final_clean,
                'partial_title': title,
                'partial_content': content,
            }
        return {'ok': True, 'title': title, 'content': content, 'final_url': final_clean}
    gate = _classify_html_gate(text, text, status=status, non_form_text=text)
    if gate == 'captcha_or_anti_bot_gate':
        return {'ok': False, 'error': 'captcha_or_anti_bot_gate', 'gate': 'captcha', 'http_status': status, 'stop_fallback': True, 'final_url': final_clean}
    if gate == 'login_required':
        return {'ok': False, 'error': 'login_required', 'gate': 'login', 'http_status': status, 'stop_fallback': True, 'final_url': final_clean}
    return {'ok': True, 'title': '', 'content': text.strip(), 'final_url': final_clean}


def _fetch_tavily(acc: dict, url: str, *, secrets: list[str] = (), cancel_event=None, deadline: float | None = None) -> dict:
    endpoint = acc['api_base'].rstrip('/') + '/extract'
    status, headers, raw, _ = _call_http(
        endpoint,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body={'urls': [url]},
        timeout=30.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('tavily', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        return {'ok': False, 'error': err, 'stop_fallback': False}
    data = _parse_json_payload(text)
    items = data.get('results') or []
    if not items or not isinstance(items[0], dict):
        failed = data.get('failed_results') or []
        reason = failed[0].get('error', 'empty_extract') if failed and isinstance(failed[0], dict) else 'empty_extract'
        return {'ok': False, 'error': _redact_secrets(str(reason), secrets)[:200], 'stop_fallback': False}
    first = items[0]
    content = str(first.get('raw_content') or first.get('content') or '').strip()
    if not content:
        return {'ok': False, 'error': 'empty_extract', 'stop_fallback': False}
    _clear_account_cooldown('tavily', acc)
    return {
        'ok': True,
        'title': str(first.get('title') or '').strip()[:300],
        'content': content,
        'final_url': _sanitize_result_url(first.get('url') or '') or url,
    }


def _fetch_tinyfish(acc: dict, url: str, *, secrets: list[str] = (), cancel_event=None, deadline: float | None = None) -> dict:
    status, headers, raw, _ = _call_http(
        acc['fetch_url'],
        method='POST',
        headers={'X-API-Key': acc['api_key']},
        json_body={'urls': [url]},
        timeout=30.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('tinyfish', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        return {'ok': False, 'error': err, 'stop_fallback': False}
    data = _parse_json_payload(text, allow_list=True)
    items = (data if isinstance(data, list) else
             data.get('results') or data.get('data') or data.get('pages') or [data])
    first = items[0] if items and isinstance(items[0], dict) else {}
    content = str(first.get('markdown') or first.get('content') or first.get('text') or '').strip()
    if not content:
        return {'ok': False, 'error': 'empty_fetch', 'stop_fallback': False}
    _clear_account_cooldown('tinyfish', acc)
    return {
        'ok': True,
        'title': str(first.get('title') or '').strip()[:300],
        'content': content,
        'final_url': _sanitize_result_url(first.get('url') or '') or url,
    }


def _fetch_firecrawl(acc: dict, url: str, *, secrets: list[str] = (), cancel_event=None, deadline: float | None = None) -> dict:
    endpoint = acc['api_base'].rstrip('/') + '/scrape'
    status, headers, raw, _ = _call_http(
        endpoint,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body={'url': url, 'formats': ['markdown']},
        timeout=45.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('firecrawl', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        return {'ok': False, 'error': err, 'stop_fallback': False}
    data = _parse_json_payload(text)
    inner = data.get('data') if isinstance(data.get('data'), dict) else data
    content = str(inner.get('markdown') or inner.get('content') or '').strip()
    if not content:
        return {'ok': False, 'error': 'empty_scrape', 'stop_fallback': False}
    meta = inner.get('metadata') if isinstance(inner.get('metadata'), dict) else {}
    _clear_account_cooldown('firecrawl', acc)
    return {
        'ok': True,
        'title': str(meta.get('title') or '').strip()[:300],
        'content': content,
        'final_url': _sanitize_result_url(meta.get('sourceURL') or '') or url,
    }


# ---- Site-map adapters ----

def _normalize_map_links(items, limit: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for item in items or []:
        if len(out) >= limit:
            break
        if isinstance(item, str):
            link = _sanitize_result_url(item)
            if link and link not in seen:
                seen.add(link)
                out.append({'url': link})
        elif isinstance(item, dict):
            link = _sanitize_result_url(item.get('url') or item.get('link') or '')
            if not link or link in seen:
                continue
            seen.add(link)
            entry: dict = {'url': link}
            if item.get('title'):
                entry['title'] = str(item['title']).strip()[:200]
            if item.get('description'):
                entry['description'] = re.sub(r'\s+', ' ', str(item['description'])).strip()[:300]
            out.append(entry)
    return out


def _map_firecrawl(
    acc: dict,
    *,
    url: str,
    search: str | None,
    limit: int,
    secrets: list[str] = (),
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    endpoint = acc['api_base'].rstrip('/') + '/map'
    body: dict = {'url': url, 'limit': limit}
    if search:
        body['search'] = search
    status, headers, raw, _ = _call_http(
        endpoint,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body=body,
        timeout=35.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('firecrawl', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        raise RuntimeError(err)
    data = _parse_json_payload(text)
    raw_links = data.get('links')
    if raw_links is None and isinstance(data.get('data'), dict):
        raw_links = data['data'].get('links')
    _clear_account_cooldown('firecrawl', acc)
    return {'links': _normalize_map_links(raw_links, limit)}


def _map_tavily(
    acc: dict,
    *,
    url: str,
    search: str | None,
    limit: int,
    secrets: list[str] = (),
    cancel_event=None,
    deadline: float | None = None,
) -> dict:
    endpoint = acc['api_base'].rstrip('/') + '/map'
    body: dict = {'url': url, 'limit': limit}
    if search:
        body['instructions'] = search
    status, headers, raw, _ = _call_http(
        endpoint,
        method='POST',
        headers={'Authorization': f"Bearer {acc['api_key']}"},
        json_body=body,
        timeout=35.0,
        max_bytes=MAX_PROVIDER_HTTP_BYTES,
        follow_redirects=False,
        cancel_event=cancel_event,
        deadline=deadline,
    )
    err, text = _settle_provider_response('tavily', acc, status, raw, headers, secrets=secrets)
    if err is not None:
        raise RuntimeError(err)
    data = _parse_json_payload(text)
    raw_links = data.get('results') or data.get('links') or []
    _clear_account_cooldown('tavily', acc)
    return {'links': _normalize_map_links(raw_links, limit)}
