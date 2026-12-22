"""Bounded verification and text extraction for non-image document attachments."""
import csv
from io import BytesIO, StringIO
from itertools import zip_longest
import json
import mimetypes
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

DEFAULT_MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
DEFAULT_INLINE_EXCERPT_CHARS = 12_000
SMALL_DOCUMENT_INLINE_CHARS = 6_000
MAX_MESSAGE_INLINE_DOC_CHARS = 12_000
DOCUMENT_MAP_PREVIEW_CHARS = 500
MAX_READ_CHARS = 32_000
PREVIEW_CHARS = 320
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024
MAX_XLSX_ROWS_PER_SHEET = 2000
MAX_XLSX_COLS_PER_ROW = 80
MAX_XLSX_EMPTY_PROBE_ROWS = 5000

DOCUMENT_FORMATS = {
    'pdf': ('pdf', 'application/pdf'),
    'docx': ('docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    'xlsx': ('xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
    'markdown': ('md', 'text/markdown'),
    'csv': ('csv', 'text/csv'),
    'tsv': ('tsv', 'text/tab-separated-values'),
    'txt': ('txt', 'text/plain'),
    'json': ('json', 'application/json'),
    'jsonl': ('jsonl', 'application/x-ndjson'),
    'yaml': ('yaml', 'application/yaml'),
    'xml': ('xml', 'application/xml'),
    'html': ('html', 'text/html'),
    'toml': ('toml', 'application/toml'),
    'ini': ('ini', 'text/plain'),
    'sql': ('sql', 'application/sql'),
    'code': ('txt', 'text/plain'),
}

EXTENSION_TO_FORMAT = {
    '.pdf': 'pdf',
    '.docx': 'docx',
    '.xlsx': 'xlsx',
    '.md': 'markdown',
    '.markdown': 'markdown',
    '.csv': 'csv',
    '.tsv': 'tsv',
    '.txt': 'txt',
    '.log': 'txt',
    '.json': 'json',
    '.jsonl': 'jsonl',
    '.ndjson': 'jsonl',
    '.yaml': 'yaml',
    '.yml': 'yaml',
    '.xml': 'xml',
    '.html': 'html',
    '.htm': 'html',
    '.toml': 'toml',
    '.ini': 'ini',
    '.cfg': 'ini',
    '.conf': 'ini',
    '.sql': 'sql',
    '.py': 'code',
    '.js': 'code',
    '.jsx': 'code',
    '.mjs': 'code',
    '.cjs': 'code',
    '.ts': 'code',
    '.tsx': 'code',
    '.rs': 'code',
    '.go': 'code',
    '.java': 'code',
    '.kt': 'code',
    '.c': 'code',
    '.cc': 'code',
    '.cpp': 'code',
    '.h': 'code',
    '.hpp': 'code',
    '.cs': 'code',
    '.rb': 'code',
    '.php': 'code',
    '.css': 'code',
    '.scss': 'code',
    '.sh': 'code',
    '.bash': 'code',
    '.zsh': 'code',
    '.ps1': 'code',
    '.bat': 'code',
    '.cmd': 'code',
    '.diff': 'code',
    '.patch': 'code',
    '.vue': 'code',
    '.svelte': 'code',
    '.astro': 'code',
    '.swift': 'code',
    '.dart': 'code',
    '.lua': 'code',
    '.r': 'code',
    '.tex': 'txt',
    '.proto': 'code',
    '.graphql': 'code',
    '.gql': 'code',
    '.tf': 'code',
    '.hcl': 'code',
    '.nix': 'code',
    '.ex': 'code',
    '.exs': 'code',
    '.scala': 'code',
    '.zig': 'code',
    '.groovy': 'code',
    '.gradle': 'code',
    '.cmake': 'code',
    '.mk': 'code',
    '.svg': 'xml',
    '.gitignore': 'txt',
    '.gitattributes': 'txt',
    '.editorconfig': 'ini',
    '.dockerignore': 'txt',
    '.env': 'ini',
    '.example': 'txt',
}

EXTENSIONLESS_TEXT_NAMES = frozenset({
    'dockerfile', 'makefile', 'gnumakefile', 'procfile', 'justfile', 'jenkinsfile',
    'vagrantfile', 'gemfile', 'rakefile', 'podfile', 'brewfile', 'cmakelists.txt',
    'license', 'licence', 'readme', 'changelog', 'authors', 'notice', 'todo',
})

TEXT_DOCUMENT_FORMATS = frozenset({
    'markdown', 'csv', 'tsv', 'txt', 'json', 'jsonl', 'yaml', 'xml', 'html', 'toml', 'ini', 'sql', 'code',
})
IMAGE_EXTENSIONS = frozenset({'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico', '.tif', '.tiff'})
SUPPORTED_DOCUMENT_EXTENSIONS = frozenset(EXTENSION_TO_FORMAT)


class DocumentError(ValueError):
    """Recoverable document validation/extraction error with a stable code."""


def extension_for_document_media_type(media_type):
    for ext, mime in DOCUMENT_FORMATS.values():
        if mime == media_type:
            return ext
    return None


def safe_passthrough_extension(name):
    """Return a sanitized ASCII extension for staging arbitrary file attachments."""
    ext = Path(str(name or '')).suffix.lower().lstrip('.')
    if re.fullmatch(r'[a-z0-9]{1,12}', ext):
        return ext
    return 'bin'


def extension_for_document(record):
    """Return a safe ASCII extension for staging a verified document or file attachment."""
    if record.get('kind') == 'file':
        ext = str(record.get('extension') or '').lower().lstrip('.')
        if re.fullmatch(r'[a-z0-9]{1,12}', ext):
            return ext
        return safe_passthrough_extension(record.get('name', ''))
    fmt = record.get('format', '')
    suffix = Path(str(record.get('name') or '')).suffix.lower()
    if suffix and EXTENSION_TO_FORMAT.get(suffix) == fmt:
        return suffix.lstrip('.')
    if fmt in DOCUMENT_FORMATS:
        return DOCUMENT_FORMATS[fmt][0]
    return extension_for_document_media_type(record.get('media_type')) or 'bin'


def format_byte_size(byte_count):
    if byte_count < 1024:
        return f'{byte_count} B'
    if byte_count < 1024 * 1024:
        return f'{byte_count / 1024:.1f} KB'
    return f'{byte_count / (1024 * 1024):.1f} MB'


def verify_passthrough_file(byte_count, *, name='', reason='passthrough'):
    """Build bounded metadata for an arbitrary or oversized local file passed through by reference."""
    if not isinstance(byte_count, int) or isinstance(byte_count, bool) or byte_count <= 0:
        raise DocumentError('empty_attachment')
    ext = safe_passthrough_extension(name)
    guessed, _ = mimetypes.guess_type(str(name or ''))
    media_type = guessed or 'application/octet-stream'
    fmt = ext if ext != 'bin' else 'file'
    size_label = format_byte_size(byte_count)
    if reason == 'size_limit':
        summary = f'大文件 · {size_label}（未内置全文预览，可通过路径或脚本处理）'
    elif reason == 'encrypted_pdf':
        summary = f'加密 PDF · {size_label}（无法直接提取正文，可通过路径或脚本处理）'
    elif reason == 'document_too_large':
        summary = f'大型办公文档 · {size_label}（解压体积超内置解析上限，可通过路径或脚本处理）'
    elif reason == 'pdf_extractor_unavailable':
        summary = f'PDF 文件 · {size_label}（缺少内置 PDF 解析依赖，可通过路径或脚本处理）'
    elif reason == 'xlsx_extractor_unavailable':
        summary = f'Excel 文件 · {size_label}（缺少内置 Excel 解析依赖，可通过路径或脚本处理）'
    elif reason == 'xlsx_extraction_failed':
        summary = f'Excel 文件 · {size_label}（内置 Excel 解析失败，可通过路径或脚本处理）'
    elif reason in ('image_pixels_limit', 'image_dimensions_limit', 'unsupported_image_format'):
        summary = f'大图/特殊图片 · {size_label}（超出视觉直传限制，可通过路径或脚本处理）'
    else:
        summary = f'文件 · {size_label}（透传引用，可通过路径或脚本处理）'
    return {
        'kind': 'file',
        'format': fmt,
        'extension': ext,
        'media_type': media_type,
        'width': None,
        'height': None,
        'summary': summary,
        'preview': '',
    }


def _clean_preview(text, limit=PREVIEW_CHARS):
    collapsed = re.sub(r'\s+', ' ', (text or '').strip())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit - 1].rstrip() + '…'


def _decode_text(data):
    if b'\x00' in data:
        raise DocumentError('invalid_document')
    for encoding in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            return data.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')
        except UnicodeDecodeError:
            continue
    raise DocumentError('invalid_document_encoding')


def _open_checked_zip(data):
    try:
        zf = zipfile.ZipFile(BytesIO(data), 'r')
    except (zipfile.BadZipFile, OSError) as exc:
        raise DocumentError('invalid_document') from exc
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        zf.close()
        raise DocumentError('document_too_large')
    total = sum(max(0, info.file_size) for info in infos)
    if total > MAX_ZIP_UNCOMPRESSED_BYTES:
        zf.close()
        raise DocumentError('document_too_large')
    return zf


def _read_zip_member(zf, member_name):
    try:
        info = zf.getinfo(member_name)
    except KeyError as exc:
        raise DocumentError('invalid_document') from exc
    if info.file_size > MAX_ZIP_ENTRY_BYTES:
        raise DocumentError('document_too_large')
    with zf.open(info, 'r') as stream:
        raw = stream.read(MAX_ZIP_ENTRY_BYTES + 1)
    if len(raw) > MAX_ZIP_ENTRY_BYTES:
        raise DocumentError('document_too_large')
    return raw


def _detect_zip_office_format(data, suffix=''):
    if not data.startswith((b'PK\x03\x04', b'PK\x05\x06')):
        return None
    if suffix and suffix not in ('.docx', '.xlsx'):
        return None
    try:
        with _open_checked_zip(data) as zf:
            names = set(zf.namelist())
            if 'word/document.xml' in names:
                return 'docx'
            if 'xl/workbook.xml' in names:
                return 'xlsx'
    except DocumentError:
        if suffix in ('.docx', '.xlsx'):
            raise
        return None
    return None


def _looks_like_plain_text(data):
    """Conservative UTF-8 plain-text check for extensionless small files."""
    if not data or len(data) > 2 * 1024 * 1024 or b'\x00' in data:
        return False
    sample = data[:4096]
    if any(b < 32 and b not in (9, 10, 13) for b in sample):
        return False
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return True


def _detect_format(data, name=''):
    if b'%PDF-' in data[:1024]:
        return 'pdf'
    path = Path(name) if name else None
    suffix = path.suffix.lower() if path is not None else ''
    office = _detect_zip_office_format(data, suffix=suffix)
    if office is not None:
        return office
    if suffix in ('.pdf', '.docx', '.xlsx'):
        raise DocumentError('invalid_document')
    fmt = EXTENSION_TO_FORMAT.get(suffix)
    if fmt in TEXT_DOCUMENT_FORMATS:
        return fmt
    if path is not None and not suffix:
        lower_name = path.name.lower()
        if lower_name in EXTENSIONLESS_TEXT_NAMES:
            return 'code' if lower_name in ('dockerfile', 'makefile', 'gnumakefile', 'justfile', 'jenkinsfile', 'procfile') else 'txt'
        if _looks_like_plain_text(data):
            return 'txt'
    return None


def _pdf_reader(data):
    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None
    if PdfReader is not None:
        try:
            reader = PdfReader(BytesIO(data))
            if getattr(reader, 'is_encrypted', False):
                try:
                    if not reader.decrypt(''):
                        raise DocumentError('encrypted_pdf')
                except DocumentError:
                    raise
                except Exception as exc:
                    raise DocumentError('encrypted_pdf') from exc
            return ('pypdf', reader, len(reader.pages))
        except DocumentError:
            raise
        except Exception:
            pass
    try:
        import fitz
    except ImportError as exc:
        raise DocumentError('pdf_extractor_unavailable' if PdfReader is None else 'invalid_document') from exc
    try:
        doc = fitz.open(stream=data, filetype='pdf')
        if getattr(doc, 'needs_pass', False):
            doc.close()
            raise DocumentError('encrypted_pdf')
        return ('fitz', doc, len(doc))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError('invalid_document') from exc


def _extract_pdf(data, *, offset=0, max_chars=DEFAULT_INLINE_EXCERPT_CHARS,
                 page_start=None, page_end=None):
    backend, handle, total_pages = _pdf_reader(data)
    try:
        start_page = max(1, int(page_start)) if page_start is not None else 1
        end_page = min(total_pages, int(page_end)) if page_end is not None else total_pages
        if start_page > total_pages and total_pages > 0:
            return {
                'text': '',
                'offset': offset,
                'returned_chars': 0,
                'total_chars': 0,
                'truncated': False,
                'pages': total_pages,
                'page_range': [start_page, end_page],
            }
        target_end = offset + max_chars
        chunks = []
        collected = 0
        stopped_early = False
        for page_num in range(start_page, end_page + 1):
            if backend == 'pypdf':
                raw_text = handle.pages[page_num - 1].extract_text() or ''
            else:
                raw_text = handle[page_num - 1].get_text('text') or ''
            page_text = raw_text.strip()
            block = f'--- Page {page_num} ---\n{page_text}' if page_text else f'--- Page {page_num} ---\n'
            chunks.append(block)
            collected += len(block) + 2
            if collected > target_end + 1 and page_num < end_page:
                stopped_early = True
                break
        joined = '\n\n'.join(chunks)
        excerpt = joined[offset:offset + max_chars]
        truncated = stopped_early or (offset + max_chars < len(joined))
        if not excerpt.strip() and offset == 0 and total_pages > 0:
            excerpt = '(No selectable text extracted — this PDF may be scanned or image-based.)'
        return {
            'text': excerpt,
            'offset': offset,
            'returned_chars': len(excerpt),
            'total_chars': None if stopped_early else len(joined),
            'truncated': truncated,
            'pages': total_pages,
            'page_range': [start_page, end_page],
        }
    finally:
        if backend == 'fitz':
            handle.close()


def _xml_local(tag):
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def _docx_paragraph_text(elem):
    parts = []
    for node in elem.iter():
        local = _xml_local(node.tag)
        if local == 't' and node.text:
            parts.append(node.text)
        elif local == 'tab':
            parts.append('\t')
        elif local in ('br', 'cr'):
            parts.append('\n')
    return ''.join(parts).strip()


def _extract_docx_full_text(data):
    with _open_checked_zip(data) as zf:
        raw_xml = _read_zip_member(zf, 'word/document.xml')
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise DocumentError('invalid_document') from exc
    body = None
    for child in root:
        if _xml_local(child.tag) == 'body':
            body = child
            break
    if body is None:
        raise DocumentError('invalid_document')
    blocks = []
    for child in body:
        local = _xml_local(child.tag)
        if local == 'p':
            line = _docx_paragraph_text(child)
            if line:
                blocks.append(line)
        elif local == 'tbl':
            rows = []
            for row in child:
                if _xml_local(row.tag) != 'tr':
                    continue
                cells = []
                for cell in row:
                    if _xml_local(cell.tag) != 'tc':
                        continue
                    cell_lines = [_docx_paragraph_text(p) for p in cell if _xml_local(p.tag) == 'p']
                    cell_text = ' / '.join(text for text in cell_lines if text)
                    cells.append(cell_text.replace('|', '\\|'))
                if any(cells):
                    rows.append('| ' + ' | '.join(cells) + ' |')
            if rows:
                blocks.append('\n'.join(rows))
    return '\n\n'.join(blocks)


def _xlsx_sheet_names_from_zip(zf):
    raw_xml = _read_zip_member(zf, 'xl/workbook.xml')
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise DocumentError('invalid_document') from exc
    names = []
    for elem in root.iter():
        if _xml_local(elem.tag) == 'sheet':
            sheet_name = elem.attrib.get('name')
            if sheet_name:
                names.append(sheet_name)
    return names


_XLSX_FORMULA_TAG_MARKERS = (
    b'<f>', b'<f ', b'<f/', b'<f\t', b'<f\n', b'<f\r',
    b':f>', b':f ', b':f/', b':f\t', b':f\n', b':f\r',
)


def _xlsx_has_formula_tags(zf):
    """Stream worksheet XML members in bounded chunks to detect formula (<f>) elements."""
    for info in zf.infolist():
        name = info.filename
        if not (name.startswith('xl/worksheets/') and name.endswith('.xml')):
            continue
        if info.file_size > MAX_ZIP_ENTRY_BYTES:
            raise DocumentError('document_too_large')
        read_bytes = 0
        tail = b''
        with zf.open(info, 'r') as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                read_bytes += len(chunk)
                if read_bytes > MAX_ZIP_ENTRY_BYTES:
                    raise DocumentError('document_too_large')
                window = tail + chunk
                if any(marker in window for marker in _XLSX_FORMULA_TAG_MARKERS):
                    return True
                tail = window[-4:]
    return False


def _format_uncached_formula(fval):
    """Render an Excel formula whose cached result is absent."""
    if isinstance(fval, str):
        text = fval.strip()
        if text.startswith('='):
            if text == '=':
                return '[uncached formula]'
            clean = text.replace('\r', ' ').replace('\n', ' ')
            return f'[formula: {clean}]'
        return None
    if type(fval).__name__ in ('ArrayFormula', 'DataTableFormula'):
        text = getattr(fval, 'text', None)
        if isinstance(text, str):
            text = text.strip()
            if text and text != '=':
                if not text.startswith('='):
                    text = '=' + text
                clean = text.replace('\r', ' ').replace('\n', ' ')
                return f'[formula: {clean}]'
        return '[uncached formula]'
    return None


def _resolve_xlsx_targets(sheet_names, sheet):
    if sheet is None or sheet == '':
        return list(sheet_names)
    if isinstance(sheet, int):
        if 1 <= sheet <= len(sheet_names):
            return [sheet_names[sheet - 1]]
        raise DocumentError('unknown_sheet')
    text = str(sheet).strip()
    if text in sheet_names:
        return [text]
    if text.isdigit():
        idx = int(text)
        if 1 <= idx <= len(sheet_names):
            return [sheet_names[idx - 1]]
    raise DocumentError('unknown_sheet')


def _extract_xlsx(data, *, offset=0, max_chars=DEFAULT_INLINE_EXCERPT_CHARS, sheet=None):
    with _open_checked_zip(data) as zf:
        sheet_names = _xlsx_sheet_names_from_zip(zf)
        has_formula_tags = _xlsx_has_formula_tags(zf)
    targets = _resolve_xlsx_targets(sheet_names, sheet)
    char_budget = offset + max_chars + 1024
    try:
        import openpyxl
    except ImportError as exc:
        raise DocumentError('xlsx_extractor_unavailable') from exc

    wb = None
    wb_formulas = None
    try:
        wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
        if has_formula_tags:
            wb_formulas = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=False)
        blocks = []
        collected = 0
        char_budget_reached = False
        row_limited_sheets = []
        scan_limited_sheets = []
        col_limited_sheets = []
        max_columns_seen = 0
        uncached_formula_count = 0
        uncached_formula_sheets = []

        for sname in targets:
            if sname not in wb.sheetnames:
                continue
            ws = wb[sname]
            ws_f = wb_formulas[sname] if (wb_formulas is not None and sname in wb_formulas.sheetnames) else None
            lines = [f'### Sheet: {sname}']
            row_count = 0
            sheet_row_limited = False
            sheet_scan_limited = False
            sheet_col_limited = False
            sheet_uncached_formulas = 0
            empty_after_row_limit = 0

            val_iter = ws.iter_rows(values_only=True)
            if ws_f is not None:
                row_pairs = zip_longest(val_iter, ws_f.iter_rows(values_only=True), fillvalue=())
            else:
                row_pairs = ((row, ()) for row in val_iter)

            for row_vals, row_fvals in row_pairs:
                row_len = max(len(row_vals), len(row_fvals))
                if row_len == 0:
                    if row_count >= MAX_XLSX_ROWS_PER_SHEET:
                        empty_after_row_limit += 1
                        if empty_after_row_limit >= MAX_XLSX_EMPTY_PROBE_ROWS:
                            sheet_scan_limited = True
                            break
                    continue

                # Check columns past MAX_XLSX_COLS_PER_ROW before skipping rows empty in cols 1..80,
                # ignoring blank trailing cells to avoid false positives.
                beyond_has_data = False
                if row_len > MAX_XLSX_COLS_PER_ROW:
                    for col_idx in range(MAX_XLSX_COLS_PER_ROW, row_len):
                        v = row_vals[col_idx] if col_idx < len(row_vals) else None
                        if v is not None and str(v).strip() != '':
                            beyond_has_data = True
                            if col_idx + 1 > max_columns_seen:
                                max_columns_seen = col_idx + 1
                            continue
                        if v is None and col_idx < len(row_fvals):
                            if _format_uncached_formula(row_fvals[col_idx]) is not None:
                                beyond_has_data = True
                                if col_idx + 1 > max_columns_seen:
                                    max_columns_seen = col_idx + 1

                limit_cols = min(row_len, MAX_XLSX_COLS_PER_ROW)
                cells = []
                row_uncached = 0
                for col_idx in range(limit_cols):
                    v = row_vals[col_idx] if col_idx < len(row_vals) else None
                    if v is None:
                        fmarker = (_format_uncached_formula(row_fvals[col_idx])
                                   if col_idx < len(row_fvals) else None)
                        if fmarker is not None:
                            cells.append(fmarker)
                            row_uncached += 1
                        else:
                            cells.append('')
                    else:
                        cells.append(str(v).replace('\r', ' ').replace('\n', ' ').strip())

                end = len(cells)
                while end > 0 and cells[end - 1] == '':
                    end -= 1

                if row_count >= MAX_XLSX_ROWS_PER_SHEET:
                    if end > 0 or beyond_has_data:
                        sheet_row_limited = True
                        if beyond_has_data:
                            sheet_col_limited = True
                        break
                    empty_after_row_limit += 1
                    if empty_after_row_limit >= MAX_XLSX_EMPTY_PROBE_ROWS:
                        sheet_scan_limited = True
                        break
                    continue

                if beyond_has_data:
                    sheet_col_limited = True
                if end == 0:
                    continue

                rendered = '\t'.join(cells[:end])
                lines.append(rendered)
                row_count += 1
                if row_uncached:
                    sheet_uncached_formulas += row_uncached
                collected += len(rendered) + 1
                if collected > char_budget:
                    char_budget_reached = True
                    break

            if sheet_row_limited:
                row_limited_sheets.append(sname)
            if sheet_scan_limited:
                scan_limited_sheets.append(sname)
            if sheet_col_limited:
                col_limited_sheets.append(sname)
            if sheet_uncached_formulas:
                uncached_formula_count += sheet_uncached_formulas
                uncached_formula_sheets.append(sname)

            blocks.append('\n'.join(lines))
            if char_budget_reached:
                break

        joined = '\n\n'.join(blocks)
        excerpt = joined[offset:offset + max_chars]
        # truncated is True strictly when more extracted characters are reachable via offset.
        truncated = char_budget_reached or (offset + max_chars < len(joined))
        extraction_limited = bool(row_limited_sheets or scan_limited_sheets or col_limited_sheets)

        warnings = []
        if col_limited_sheets:
            sheet_list = ', '.join(col_limited_sheets[:5])
            if len(col_limited_sheets) > 5:
                sheet_list += f' (+{len(col_limited_sheets) - 5} more)'
            warnings.append(
                f'Column limit ({MAX_XLSX_COLS_PER_ROW}) reached in sheet(s) [{sheet_list}] '
                f'(non-empty data exists up to column {max_columns_seen}); columns beyond '
                f'{MAX_XLSX_COLS_PER_ROW} were omitted. Analyze the original file via '
                f'file_path or export_attachment + code_run.'
            )
        if row_limited_sheets:
            sheet_list = ', '.join(row_limited_sheets[:5])
            if len(row_limited_sheets) > 5:
                sheet_list += f' (+{len(row_limited_sheets) - 5} more)'
            warnings.append(
                f'Row limit ({MAX_XLSX_ROWS_PER_SHEET}) reached in sheet(s) [{sheet_list}]; '
                f'remaining rows cannot be paged via read_attachment offset. Analyze the '
                f'original file via file_path or export_attachment + code_run.'
            )
        if scan_limited_sheets:
            sheet_list = ', '.join(scan_limited_sheets[:5])
            if len(scan_limited_sheets) > 5:
                sheet_list += f' (+{len(scan_limited_sheets) - 5} more)'
            warnings.append(
                f'Row scan limit reached after {MAX_XLSX_ROWS_PER_SHEET} rows in sheet(s) '
                f'[{sheet_list}] ({MAX_XLSX_EMPTY_PROBE_ROWS} consecutive blank rows scanned); '
                f'later rows were not inspected and may still contain data. Analyze the '
                f'original file via file_path or export_attachment + code_run.'
            )
        if uncached_formula_count:
            sheet_list = ', '.join(uncached_formula_sheets[:5])
            if len(uncached_formula_sheets) > 5:
                sheet_list += f' (+{len(uncached_formula_sheets) - 5} more)'
            warnings.append(
                f'{uncached_formula_count} formula cell(s) in sheet(s) [{sheet_list}] had no '
                f'cached result and are shown as [formula: ...] instead of evaluated values.'
            )

        result = {
            'offset': offset,
            'returned_chars': len(excerpt),
            'total_chars': None if char_budget_reached else len(joined),
            'truncated': truncated,
            'sheets': sheet_names,
            'sheet': targets[0] if len(targets) == 1 and sheet is not None else None,
        }
        if extraction_limited:
            result['extraction_limited'] = True
        if col_limited_sheets:
            result['column_limit'] = MAX_XLSX_COLS_PER_ROW
            result['column_limited_sheets'] = col_limited_sheets
            result['max_columns_seen'] = max_columns_seen
        if row_limited_sheets:
            result['row_limit'] = MAX_XLSX_ROWS_PER_SHEET
            result['row_limited_sheets'] = row_limited_sheets
        if scan_limited_sheets:
            result['scan_limited_sheets'] = scan_limited_sheets
        if uncached_formula_count:
            result['uncached_formula_count'] = uncached_formula_count
            result['uncached_formula_sheets'] = uncached_formula_sheets
        if warnings:
            result['warnings'] = warnings
        result['text'] = excerpt
        return result
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError('xlsx_extraction_failed') from exc
    finally:
        if wb_formulas is not None:
            wb_formulas.close()
        if wb is not None:
            wb.close()


def _extract_csv(data, *, fmt='csv', offset=0, max_chars=DEFAULT_INLINE_EXCERPT_CHARS):
    text = _decode_text(data)
    delimiter = '\t' if fmt == 'tsv' else ','
    reader = csv.reader(StringIO(text), delimiter=delimiter)
    lines = []
    row_count = 0
    col_count = 0
    for row in reader:
        row_count += 1
        if len(row) > col_count:
            col_count = len(row)
        lines.append('\t'.join(cell.replace('\r', '').replace('\n', ' ') for cell in row))
    joined = '\n'.join(lines)
    excerpt = joined[offset:offset + max_chars]
    return {
        'text': excerpt,
        'offset': offset,
        'returned_chars': len(excerpt),
        'total_chars': len(joined),
        'truncated': offset + max_chars < len(joined),
        'rows': row_count,
        'columns': col_count,
    }


def _extract_plain_text(data, *, offset=0, max_chars=DEFAULT_INLINE_EXCERPT_CHARS):
    text = _decode_text(data)
    excerpt = text[offset:offset + max_chars]
    return {
        'text': excerpt,
        'offset': offset,
        'returned_chars': len(excerpt),
        'total_chars': len(text),
        'truncated': offset + max_chars < len(text),
        'lines': text.count('\n') + (1 if text else 0),
    }


def verify_document(data, *, name='', max_bytes=DEFAULT_MAX_DOCUMENT_BYTES):
    """Validate non-image document bytes and return compact bounded metadata."""
    if not isinstance(data, bytes) or not data:
        raise DocumentError('empty_document')
    if len(data) > max_bytes:
        raise DocumentError('document_bytes_limit')
    fmt = _detect_format(data, name=name)
    if fmt is None:
        raise DocumentError('unsupported_attachment_format')
    extension, media_type = DOCUMENT_FORMATS[fmt]
    meta = {
        'kind': 'document',
        'format': fmt,
        'extension': extension,
        'media_type': media_type,
        'width': None,
        'height': None,
    }
    if fmt == 'pdf':
        extracted = _extract_pdf(
            data, offset=0, max_chars=SMALL_DOCUMENT_INLINE_CHARS + 1,
            page_start=1, page_end=6,
        )
        pages = extracted['pages']
        meta['pages'] = pages
        meta['summary'] = f'{pages} 页'
        meta['preview'] = _clean_preview(extracted['text'])
        if (pages <= 6 and not extracted.get('truncated')
                and isinstance(extracted.get('total_chars'), int)
                and extracted['total_chars'] <= SMALL_DOCUMENT_INLINE_CHARS):
            meta['total_chars'] = extracted['total_chars']
    elif fmt == 'docx':
        full = _extract_docx_full_text(data)
        meta['total_chars'] = len(full)
        meta['summary'] = f'{len(full)} 字符'
        meta['preview'] = _clean_preview(full)
    elif fmt == 'xlsx':
        extracted = _extract_xlsx(data, offset=0, max_chars=SMALL_DOCUMENT_INLINE_CHARS + 1)
        sheets = extracted['sheets']
        meta['sheets'] = sheets[:20]
        meta['sheet_count'] = len(sheets)
        meta['summary'] = f'{len(sheets)} 个工作表'
        meta['preview'] = _clean_preview(extracted['text'])
        if (not extracted.get('truncated')
                and not extracted.get('extraction_limited')
                and isinstance(extracted.get('total_chars'), int)
                and extracted['total_chars'] <= SMALL_DOCUMENT_INLINE_CHARS):
            meta['total_chars'] = extracted['total_chars']
    elif fmt in ('csv', 'tsv'):
        extracted = _extract_csv(data, fmt=fmt, offset=0, max_chars=PREVIEW_CHARS * 2)
        meta['rows'] = extracted['rows']
        meta['columns'] = extracted['columns']
        meta['total_chars'] = extracted['total_chars']
        meta['summary'] = f"{extracted['rows']} 行 × {extracted['columns']} 列"
        meta['preview'] = _clean_preview(extracted['text'])
    else:
        extracted = _extract_plain_text(data, offset=0, max_chars=PREVIEW_CHARS * 2)
        meta['lines'] = extracted['lines']
        meta['total_chars'] = extracted['total_chars']
        meta['summary'] = f"{extracted['lines']} 行"
        meta['preview'] = _clean_preview(extracted['text'])
    return meta


def extract_document_text(data, metadata, *, offset=0, max_chars=DEFAULT_INLINE_EXCERPT_CHARS,
                          page_start=None, page_end=None, sheet=None):
    """Extract a bounded UTF-8 text slice from verified document bytes."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise DocumentError('invalid_offset')
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars <= 0:
        raise DocumentError('invalid_max_chars')
    max_chars = min(max_chars, MAX_READ_CHARS)
    fmt = metadata.get('format') or _detect_format(data, name=metadata.get('name', ''))
    if fmt == 'pdf':
        return _extract_pdf(data, offset=offset, max_chars=max_chars,
                            page_start=page_start, page_end=page_end)
    if fmt == 'docx':
        full = _extract_docx_full_text(data)
        excerpt = full[offset:offset + max_chars]
        return {
            'text': excerpt,
            'offset': offset,
            'returned_chars': len(excerpt),
            'total_chars': len(full),
            'truncated': offset + max_chars < len(full),
        }
    if fmt == 'xlsx':
        return _extract_xlsx(data, offset=offset, max_chars=max_chars, sheet=sheet)
    if fmt in ('csv', 'tsv'):
        return _extract_csv(data, fmt=fmt, offset=offset, max_chars=max_chars)
    if fmt in TEXT_DOCUMENT_FORMATS:
        return _extract_plain_text(data, offset=offset, max_chars=max_chars)
    raise DocumentError('unsupported_attachment_format')


def _extract_pdf_outline(data, *, limit=15):
    """Best-effort PDF bookmark/TOC extraction without loading full document text."""
    backend, handle, total_pages = _pdf_reader(data)
    outline = []
    try:
        if backend == 'fitz':
            for item in (handle.get_toc(simple=True) or ()):
                if len(outline) >= limit:
                    break
                if len(item) >= 3:
                    level, title, page = item[0], str(item[1]).strip(), item[2]
                    if title:
                        indent = '  ' * max(0, min(int(level) - 1, 3))
                        outline.append(f'{indent}- {title} (p.{page})')
        else:
            raw_outline = getattr(handle, 'outline', None) or ()

            def _walk(items, depth=0):
                for entry in items:
                    if len(outline) >= limit:
                        return
                    if isinstance(entry, list):
                        _walk(entry, depth + 1)
                    else:
                        title = str(getattr(entry, 'title', '') or '').strip()
                        if title:
                            page_str = ''
                            try:
                                pno = handle.get_destination_page_number(entry) + 1
                                page_str = f' (p.{pno})'
                            except Exception:
                                pass
                            indent = '  ' * min(depth, 3)
                            outline.append(f'{indent}- {title}{page_str}')

            if isinstance(raw_outline, list):
                _walk(raw_outline)
    except Exception:
        outline = []
    finally:
        if backend == 'fitz':
            handle.close()
    return total_pages, outline


def _head_lines(text, *, max_lines=12, max_chars=DOCUMENT_MAP_PREVIEW_CHARS):
    lines = text.splitlines()
    picked = lines[:max_lines]
    joined = '\n'.join(picked).strip()
    if len(joined) > max_chars:
        joined = joined[:max_chars - 1].rstrip() + '…'
    return joined


def extract_document_map(data, metadata):
    """Build a compact high-signal structural map for large documents (~200-400 tokens)."""
    fmt = metadata.get('format') or _detect_format(data, name=metadata.get('name', ''))
    result = {'format': fmt}
    if fmt == 'pdf':
        pages, outline = _extract_pdf_outline(data)
        first_page = _extract_pdf(data, offset=0, max_chars=DOCUMENT_MAP_PREVIEW_CHARS, page_start=1, page_end=1)
        result['pages'] = pages
        if outline:
            result['outline'] = outline
        result['sample'] = (first_page.get('text') or '').strip()
        return result
    if fmt == 'xlsx':
        extracted = _extract_xlsx(data, offset=0, max_chars=DOCUMENT_MAP_PREVIEW_CHARS + 300)
        result['sheets'] = extracted.get('sheets', [])
        result['sample'] = _head_lines(extracted.get('text') or '', max_lines=8, max_chars=DOCUMENT_MAP_PREVIEW_CHARS)
        if extracted.get('extraction_limited'):
            result['extraction_limited'] = True
        if extracted.get('warnings'):
            result['warnings'] = extracted['warnings']
        return result
    if fmt in ('csv', 'tsv'):
        extracted = _extract_csv(data, fmt=fmt, offset=0, max_chars=DOCUMENT_MAP_PREVIEW_CHARS + 300)
        result['rows'] = extracted['rows']
        result['columns'] = extracted['columns']
        result['total_chars'] = extracted['total_chars']
        result['sample'] = _head_lines(extracted.get('text') or '', max_lines=6, max_chars=DOCUMENT_MAP_PREVIEW_CHARS)
        return result
    if fmt == 'docx':
        full = _extract_docx_full_text(data)
        result['total_chars'] = len(full)
        result['sample'] = _head_lines(full, max_lines=10, max_chars=DOCUMENT_MAP_PREVIEW_CHARS)
        return result
    if fmt in TEXT_DOCUMENT_FORMATS:
        text = _decode_text(data)
        result['lines'] = text.count('\n') + (1 if text else 0)
        result['total_chars'] = len(text)
        if fmt == 'markdown':
            headings = []
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith('#') and re.match(r'^#{1,4}\s+\S', stripped):
                    headings.append(f'L{lineno}: {stripped[:100]}')
                    if len(headings) >= 18:
                        break
            if headings:
                result['outline'] = headings
            result['sample'] = _head_lines(text, max_lines=8, max_chars=320)
        elif fmt == 'json':
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    keys = list(parsed.keys())
                    result['json_keys'] = keys[:20]
                    result['json_key_count'] = len(keys)
                elif isinstance(parsed, list):
                    result['json_items'] = len(parsed)
            except Exception:
                pass
            result['sample'] = _head_lines(text, max_lines=12, max_chars=DOCUMENT_MAP_PREVIEW_CHARS)
        else:
            result['sample'] = _head_lines(text, max_lines=15, max_chars=DOCUMENT_MAP_PREVIEW_CHARS)
        return result
    raise DocumentError('unsupported_attachment_format')


def format_document_projection(ref, extracted):
    """Format a projected document excerpt for direct model consumption."""
    ident = ref['artifact_id']
    name = str(ref.get('name', 'document')).replace('\n', ' ').replace('\r', ' ')
    media_type = ref.get('media_type', 'application/octet-stream')
    details = []
    if ref.get('summary'):
        details.append(str(ref['summary']))
    if extracted.get('sheets'):
        names = ', '.join(str(s) for s in extracted['sheets'][:10])
        if len(extracted['sheets']) > 10:
            names += f", ... (+{len(extracted['sheets']) - 10})"
        details.append(f'sheets=[{names}]')
    display_path = ref.get('source_path') or ref.get('path')
    if display_path:
        details.append(f"file_path={display_path!r}")
    if ref.get('modified_since_attach'):
        details.append('modified_since_attach=true')
    detail_str = '; '.join(details)
    header = f"[file:{ident}] name={name}; {media_type}" + (f'; {detail_str}' if detail_str else '')
    body = extracted.get('text') or ''
    lines = [header, body]
    for warning in extracted.get('warnings') or ():
        lines.append(f'[note: {warning}]')
    if extracted.get('truncated'):
        next_offset = extracted.get('offset', 0) + extracted.get('returned_chars', 0)
        total = extracted.get('total_chars')
        total_hint = f' of {total}' if isinstance(total, int) else ''
        extra = ''
        if ref.get('format') == 'pdf' and extracted.get('pages'):
            extra = ' or pass page_start/page_end'
        elif ref.get('format') == 'xlsx' and extracted.get('sheets'):
            extra = ' or pass sheet="<name>"'
        lines.append(
            f'[truncated: shown {extracted.get("returned_chars", 0)}{total_hint} chars; '
            f'call read_attachment(artifact_id="{ident}", offset={next_offset}) to read more{extra}]'
        )
    return '\n'.join(lines)


def format_document_map(ref, doc_map):
    """Format a compact structural map for a large document (JIT retrieval without context bloat)."""
    ident = ref['artifact_id']
    name = str(ref.get('name', 'document')).replace('\n', ' ').replace('\r', ' ')
    media_type = ref.get('media_type', 'application/octet-stream')
    fmt = doc_map.get('format') or ref.get('format') or ''
    details = []
    if ref.get('summary'):
        details.append(str(ref['summary']))
    if isinstance(doc_map.get('total_chars'), int):
        details.append(f"{doc_map['total_chars']} chars")
    byte_count = ref.get('byte_count')
    if isinstance(byte_count, int) and byte_count >= 0:
        details.append(format_byte_size(byte_count))
    if doc_map.get('sheets'):
        names = ', '.join(str(s) for s in doc_map['sheets'][:10])
        if len(doc_map['sheets']) > 10:
            names += f", ... (+{len(doc_map['sheets']) - 10})"
        details.append(f'sheets=[{names}]')
    if doc_map.get('json_keys'):
        keys = ', '.join(str(k) for k in doc_map['json_keys'][:12])
        more = doc_map.get('json_key_count', len(doc_map['json_keys'])) - min(12, len(doc_map['json_keys']))
        if more > 0:
            keys += f', ... (+{more})'
        details.append(f'keys=[{keys}]')
    elif isinstance(doc_map.get('json_items'), int):
        details.append(f"items={doc_map['json_items']}")
    display_path = ref.get('source_path') or ref.get('path')
    if display_path:
        details.append(f"file_path={display_path!r}")
    if ref.get('modified_since_attach'):
        details.append('modified_since_attach=true')
    details.append('projection=document_map')
    header = f"[file:{ident}] name={name}; {media_type}; " + '; '.join(details)
    lines = [header]
    if doc_map.get('outline'):
        lines.append('Outline:\n' + '\n'.join(doc_map['outline']))
    if doc_map.get('sample'):
        lines.append('Preview:\n' + doc_map['sample'])
    for warning in doc_map.get('warnings') or ():
        lines.append(f'[note: {warning}]')
    if fmt in ('xlsx', 'csv', 'tsv'):
        path_hint = ('use code_run with file_path' if display_path
                     else f'call export_attachment(artifact_id="{ident}") and use code_run')
        sheet_hint = ' or read_attachment(artifact_id="...", sheet="<name>")' if fmt == 'xlsx' else ''
        lines.append(
            f'[large tabular document omitted to save context: for filtering/aggregation/analysis {path_hint}; '
            f'for small slices call read_attachment(artifact_id="{ident}", offset=0){sheet_hint}]'
        )
    elif fmt == 'pdf':
        path_hint = 'or code_run with file_path' if display_path else f'or export_attachment(artifact_id="{ident}") + code_run'
        lines.append(
            f'[large PDF omitted to save context: call read_attachment(artifact_id="{ident}", page_start=1, page_end=3) '
            f'for targeted pages, {path_hint} for full-text search, or delegate deep reading to a subagent]'
        )
    else:
        path_hint = ('prefer search_text/file_read on file_path or code_run'
                     if display_path else f'call read_attachment(artifact_id="{ident}", offset=0) or export_attachment(artifact_id="{ident}") + code_run')
        lines.append(
            f'[large document omitted to save context: {path_hint}; avoid paging the entire file into chat history]'
        )
    return '\n'.join(lines)
