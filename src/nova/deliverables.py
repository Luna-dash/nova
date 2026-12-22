"""Session-owned delivery references. No workspace scanning or arbitrary-path endpoint.

Workspace checks assume a trusted local filesystem, not concurrent hostile mutation.
HTML executes only inside the renderer's opaque-origin sandbox; CSP blocks networking.
"""
import base64
import json
import mimetypes
import os
import stat
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from nova.attachments import AttachmentService

MAX_BYTES = 4 * 1024 * 1024
TEXT = {'.txt', '.py', '.js', '.ts', '.tsx', '.jsx', '.json', '.css', '.csv', '.log', '.yaml', '.yml', '.toml', '.xml', '.rs', '.sql', '.sh', '.ps1', '.svg', '.ini', '.cfg', '.conf'}
EXTENSIONLESS_TEXT = {
    'dockerfile', 'makefile', 'license', 'readme', 'changelog',
    'gitignore', 'gitattributes', 'editorconfig', 'procfile',
    'justfile', 'gemfile', 'rakefile', 'vagrantfile',
}
IMAGES = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico'}
# Safe non-executable viewing/document/data formats only; never allow shell/script/binary execution.
OPENABLE = IMAGES | {
    '.html', '.htm', '.md', '.markdown', '.txt', '.pdf', '.docx', '.xlsx', '.pptx', '.csv',
    '.svg', '.json', '.log', '.yaml', '.yml', '.toml', '.xml', '.css', '.sql', '.ini', '.cfg', '.conf', '.rtf',
}
CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"


def report_items(value):
    """Legacy strings that look like file paths remain usable; prose stays prose."""
    if not isinstance(value, dict) or not isinstance(value.get('artifacts'), list):
        return []
    rows = []
    for index, item in enumerate(value['artifacts'][:20]):
        raw = item if isinstance(item, str) else item.get('path') if isinstance(item, dict) else None
        if not isinstance(raw, str) or not raw or len(raw) > 512:
            continue
        if isinstance(item, str) and not Path(raw).suffix:
            continue
        rows.append(dict(index=index, path=raw, title=(item.get('title') if isinstance(item, dict) else None) or Path(raw).name,
                         role='evidence' if isinstance(item, dict) and item.get('role') == 'evidence' else 'deliverable'))
    return rows


class Deliverables:
    def __init__(self, store, *, denied_paths=(), protected_paths=(), file_scope='workspace', trusted_paths=()):
        self.store = store
        self.files = AttachmentService(
            store, store.path.parent / 'attachments',
            denied_paths=denied_paths, protected_paths=protected_paths,
            file_scope=file_scope, trusted_paths=trusted_paths,
        )

    def reference(self, session, call, index):
        if not isinstance(index, int) or isinstance(index, bool):
            raise ValueError('invalid_artifact_index')
        row = self.store.db.execute(
            'SELECT c.result_json FROM calls c JOIN steps s ON s.id=c.step_id '
            'JOIN runs r ON r.id=s.run_id WHERE r.session_id=? AND c.id=? '
            "AND c.tool_name='report_task' AND c.state='succeeded'", (session, call)).fetchone()
        if row is None:
            raise ValueError('artifact_not_found')
        try:
            items = report_items(json.loads(row['result_json']))
        except (ValueError, TypeError):
            items = []
        item = next((i for i in items if i['index'] == index), None)
        if item is None:
            raise ValueError('artifact_not_found')
        return item

    def target(self, session, raw):
        info = self.store.session_info(session)
        return self.files._source(info['workspace'], raw, session)

    def inspect(self, session, call, index):
        item = self.reference(session, call, index)
        try:
            path = self.target(session, item['path'])
            info = path.stat()
            kind = ('directory' if stat.S_ISDIR(info.st_mode) else 'html' if path.suffix.lower() in ('.html', '.htm')
                    else 'image' if path.suffix.lower() in IMAGES else 'markdown' if path.suffix.lower() in ('.md', '.markdown')
                    else 'text' if (path.suffix.lower() in TEXT or (not path.suffix and path.name.lower() in EXTENSIONLESS_TEXT)) else 'file')
            return dict(**item, state='available', kind=kind, bytes=info.st_size,
                        openable=path.suffix.lower() in OPENABLE and stat.S_ISREG(info.st_mode))
        except FileNotFoundError:
            return dict(**item, state='missing', kind='file', openable=False)
        except (OSError, ValueError):
            return dict(**item, state='unavailable', kind='file', openable=False)

    def read(self, session, path, budget):
        checked = self.target(session, str(path))
        before = checked.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > budget:
            raise ValueError('preview_size_limit')
        with checked.open('rb') as stream:
            data = stream.read(budget + 1)
        after = checked.stat()
        if len(data) > budget or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError('file_changed_or_too_large')
        return data

    def preview(self, session, call, index):
        item = self.inspect(session, call, index)
        if item['state'] != 'available':
            raise ValueError('artifact_' + item['state'])
        path = self.target(session, item['path'])
        if item['kind'] not in ('image', 'markdown', 'text', 'html'):
            return dict(kind='file', text='此格式请使用外部程序打开。')
        data = self.read(session, path, MAX_BYTES)
        if item['kind'] == 'image':
            return dict(kind='image', url=data_url(path, data))
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise ValueError('preview_requires_utf8') from None
        if item['kind'] == 'html':
            text, warnings = html_bundle(text, path, lambda p, budget: self.read(session, p, budget), MAX_BYTES - len(data))
            return dict(kind='html', text=text, warnings=warnings)
        return dict(kind=item['kind'], text=text)

    def action(self, session, call, index, action):
        item = self.inspect(session, call, index)
        if item['state'] != 'available':
            raise ValueError('artifact_' + item['state'])
        path = self.target(session, item['path'])
        if action == 'open':
            if not item['openable']:
                raise ValueError('external_open_denied')
            if os.name == 'nt':
                os.startfile(str(path))
            else:
                subprocess.Popen(['open' if __import__('sys').platform == 'darwin' else 'xdg-open', str(path)])
        elif action == 'reveal':
            if os.name == 'nt':
                subprocess.Popen(['explorer.exe', '/select,', str(path)])
            else:
                subprocess.Popen(['open' if __import__('sys').platform == 'darwin' else 'xdg-open', str(path.parent)])
        else:
            raise ValueError('invalid_artifact_action')
        return {'ok': True}


def data_url(path, data):
    mime = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
    return 'data:' + mime + ';base64,' + base64.b64encode(data).decode('ascii')


def html_bundle(text, entry, read, budget):
    """Inline bounded same-directory resources. No server, navigation, remote fetch or IPC.

    Dynamic fetch/import and multi-page sites intentionally require external browser.
    """
    import html
    import re
    from html.parser import HTMLParser
    warnings = []
    remaining = budget
    count = 0
    root = entry.parent

    def resource(raw):
        nonlocal remaining, count
        parsed = urlsplit(raw)
        if parsed.scheme or parsed.netloc or raw.startswith(('/', '\\')):
            raise ValueError('nonlocal_resource')
        candidate = Path(os.path.abspath(root / unquote(parsed.path)))
        if not candidate.is_relative_to(root) or not parsed.path or count >= 40:
            raise ValueError('resource_boundary')
        data = read(candidate, remaining)
        remaining -= len(data)
        count += 1
        return candidate, data

    def css_urls(css):
        # Imported stylesheets are not loaded. Only bounded local image/font URLs.
        css = re.sub(r'@import\s+[^;]+;?', '', css, flags=re.I)
        def replace(match):
            raw = match.group(1).strip().strip('\"\'')
            if raw.startswith('data:'):
                return match.group(0)
            try:
                p, data = resource(raw)
                return 'url("' + data_url(p, data) + '")'
            except (OSError, ValueError):
                warnings.append('部分样式资源未加载')
                return 'url("")'
        return re.sub(r'url\(\s*([^)]*)\)', replace, css, flags=re.I)

    class Bundle(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.out = []
            self.skip = None
            self.style = False

        def handle_starttag(self, tag, attrs):
            if self.skip:
                return
            values = dict(attrs)
            if tag in ('base', 'meta'):
                return  # Cannot loosen the first CSP or redirect.
            if tag in ('iframe', 'object', 'embed'):
                if tag != 'embed':
                    self.skip = tag
                return
            if tag == 'script' and values.get('src'):
                try:
                    p, data = resource(values['src'])
                    if p.suffix.lower() not in ('.js', '.mjs'):
                        raise ValueError('script_type')
                    code = data.decode('utf-8-sig')
                    if re.search(r'</script', code, re.I):
                        raise ValueError('script_end_tag')
                    self.out.append('<script>' + code + '</script>')
                except (OSError, ValueError):
                    warnings.append('部分脚本未加载，请使用外部浏览器查看完整页面')
                self.skip = 'script'
                return
            if tag == 'link':
                if values.get('rel', '').lower() == 'stylesheet':
                    try:
                        p, data = resource(values.get('href', ''))
                        if p.suffix.lower() != '.css':
                            raise ValueError('style_type')
                        css = css_urls(data.decode('utf-8-sig'))
                        if re.search(r'</style', css, re.I):
                            raise ValueError('style_end_tag')
                        self.out.append('<style>' + css + '</style>')
                    except (OSError, ValueError):
                        warnings.append('部分样式未加载')
                return
            clean = []
            for key, value in attrs:
                if key in ('srcset', 'integrity', 'nonce', 'formaction', 'action') or (tag == 'a' and key in ('href', 'target', 'download')):
                    continue
                if key in ('src', 'poster') and value and not value.startswith('data:'):
                    try:
                        p, data = resource(value)
                        if p.suffix.lower() not in IMAGES | {'.svg', '.woff', '.woff2', '.mp3', '.mp4', '.ogg', '.wav'}:
                            raise ValueError('resource_type')
                        value = data_url(p, data)
                    except (OSError, ValueError):
                        warnings.append('部分媒体资源未加载')
                        continue
                if key == 'style' and value:
                    value = css_urls(value)
                clean.append(key if value is None else key + '="' + html.escape(value, quote=True) + '"')
            self.out.append('<' + tag + (' ' if clean else '') + ' '.join(clean) + '>')
            self.style = tag == 'style'

        def handle_endtag(self, tag):
            if self.skip:
                if tag == self.skip:
                    self.skip = None
                return
            if tag not in ('base', 'meta', 'link', 'embed'):
                self.out.append('</' + tag + '>')
            if tag == 'style':
                self.style = False

        def handle_data(self, data):
            if not self.skip:
                self.out.append(css_urls(data) if self.style else data)

        def handle_entityref(self, name):
            self.handle_data('&' + name + ';')

        def handle_charref(self, name):
            self.handle_data('&#' + name + ';')

    parser = Bundle()
    parser.feed(text)
    parser.close()
    policy = '<meta http-equiv="Content-Security-Policy" content="' + html.escape(CSP, quote=True) + '">'
    return '<!doctype html>' + policy + ''.join(parser.out), sorted(set(warnings))
