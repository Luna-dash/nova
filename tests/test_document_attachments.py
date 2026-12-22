"""End-to-end tests for non-image document attachment verification, extraction, projection, CLI, and Desktop RPC."""
import asyncio
import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from nova.attachment_docs import (
    DocumentError,
    extract_document_text,
    format_document_projection,
    verify_document,
)
from nova.attachments import (
    AttachmentError,
    AttachmentService,
    export_attachment_tool,
    read_attachment_tool,
    read_image_tool,
    submit_task,
    verify_attachment,
)
from nova.context.manager import ContextManager
from nova.context.media import MediaProjector
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolContext
from nova.desktop import DesktopBridge
from nova.model.anthropic import anthropic_projection
from nova.model.fake import FakeModel
from nova.model.media import has_images
from nova.model.oai_chat import messages_for_chat
from nova.model.oai_responses import messages_for_responses
from nova.store.sqlite import Store
from nova.tools.registry import Registry


def _make_pdf_bytes(pages_text):
    """Create a real multi-page PDF with extractable text."""
    try:
        import fitz
        doc = fitz.open()
        for text in pages_text:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        data = doc.tobytes()
        doc.close()
        return data
    except ImportError:
        # Minimal pure-PDF fallback containing ASCII text objects.
        objects = [
            b'1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n',
        ]
        kids = []
        next_id = 3
        font_id = 3 + len(pages_text) * 2
        for text in pages_text:
            page_id = next_id
            content_id = next_id + 1
            next_id += 2
            kids.append(f'{page_id} 0 R')
            safe = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            stream = f'BT /F1 12 Tf 72 720 Td ({safe}) Tj ET'.encode('ascii')
            objects.append(
                f'{page_id} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] '
                f'/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >> endobj\n'.encode('ascii')
            )
            objects.append(
                f'{content_id} 0 obj << /Length {len(stream)} >> stream\n'.encode('ascii')
                + stream + b'\nendstream endobj\n'
            )
        objects.insert(1, f'2 0 obj << /Type /Pages /Kids [{" ".join(kids)}] /Count {len(pages_text)} >> endobj\n'.encode('ascii'))
        objects.append(f'{font_id} 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n'.encode('ascii'))
        buf = BytesIO()
        buf.write(b'%PDF-1.4\n')
        offsets = [0]
        for obj in objects:
            offsets.append(buf.tell())
            buf.write(obj)
        xref_pos = buf.tell()
        buf.write(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode('ascii'))
        for off in offsets[1:]:
            buf.write(f'{off:010d} 00000 n \n'.encode('ascii'))
        buf.write(f'trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii'))
        return buf.getvalue()


def _make_docx_bytes(paragraphs, table_rows=()):
    """Create a valid minimal OOXML .docx archive with paragraphs and optional table."""
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    parts = [f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>']
    for para in paragraphs:
        parts.append(f'<w:p><w:r><w:t>{para}</w:t></w:r></w:p>')
    if table_rows:
        parts.append('<w:tbl>')
        for row in table_rows:
            parts.append('<w:tr>')
            for cell in row:
                parts.append(f'<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>')
            parts.append('</w:tr>')
        parts.append('</w:tbl>')
    parts.append('</w:body></w:document>')
    buf = BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('word/document.xml', ''.join(parts).encode('utf-8'))
    return buf.getvalue()


def _make_xlsx_bytes(sheets):
    """Create a real multi-sheet .xlsx workbook via openpyxl."""
    import openpyxl
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets:
        if first:
            ws = wb.active
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(title=name)
        for row in rows:
            ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


class DocumentVerificationAndExtractionTests(unittest.TestCase):
    def test_text_markdown_csv_and_gb18030_decoding(self):
        md_bytes = '# Architecture\n\nNOVA supports non-image attachments.\n'.encode('utf-8')
        meta = verify_attachment(md_bytes, name='design.md')
        self.assertEqual(meta['kind'], 'document')
        self.assertEqual(meta['format'], 'markdown')
        self.assertEqual(meta['media_type'], 'text/markdown')
        self.assertIn('Architecture', meta['preview'])

        csv_bytes = 'name,score\nAlice,95\nBob,88\n'.encode('utf-8')
        csv_meta = verify_document(csv_bytes, name='scores.csv')
        self.assertEqual((csv_meta['format'], csv_meta['rows'], csv_meta['columns']), ('csv', 3, 2))
        extracted = extract_document_text(csv_bytes, csv_meta)
        self.assertIn('Alice\t95', extracted['text'])
        self.assertFalse(extracted['truncated'])

        gb_bytes = '中文项目说明：支持 GB18030 编码文本。'.encode('gb18030')
        gb_meta = verify_document(gb_bytes, name='notes.txt')
        self.assertIn('中文项目说明', gb_meta['preview'])

    def test_rejects_binary_nul_unsupported_and_preserves_image_errors(self):
        with self.assertRaisesRegex(AttachmentError, 'invalid_document'):
            verify_attachment(b'hello\x00binary', name='fake.txt')
        with self.assertRaisesRegex(AttachmentError, 'unsupported_attachment_format'):
            verify_attachment(b'MZbinary', name='tool.exe')
        # Image extensions must preserve existing image error codes.
        with self.assertRaisesRegex(AttachmentError, 'invalid_image'):
            verify_attachment(b'not an image', name='broken.png')

    def test_pdf_docx_and_xlsx_extraction_and_slicing(self):
        pdf_data = _make_pdf_bytes(['Alpha page one', 'Beta page two', 'Gamma page three'])
        pdf_meta = verify_attachment(pdf_data, name='report.pdf')
        self.assertEqual((pdf_meta['kind'], pdf_meta['format'], pdf_meta['pages']), ('document', 'pdf', 3))
        page2 = extract_document_text(pdf_data, pdf_meta, page_start=2, page_end=2)
        self.assertIn('Beta page two', page2['text'])
        self.assertNotIn('Alpha page one', page2['text'])
        self.assertNotIn('Gamma page three', page2['text'])

        docx_data = _make_docx_bytes(
            ['Quarterly Overview', 'Revenue grew 24% YoY.'],
            table_rows=[('Region', 'Sales'), ('APAC', '120M'), ('EMEA', '98M')],
        )
        docx_meta = verify_attachment(docx_data, name='summary.docx')
        self.assertEqual((docx_meta['kind'], docx_meta['format']), ('document', 'docx'))
        docx_text = extract_document_text(docx_data, docx_meta)['text']
        self.assertIn('Quarterly Overview', docx_text)
        self.assertIn('| APAC | 120M |', docx_text)

        xlsx_data = _make_xlsx_bytes([
            ('Summary', [['Metric', 'Value'], ['ARR', 420]]),
            ('Details', [['Item', 'Qty'], ['Widget', 7]]),
        ])
        xlsx_meta = verify_attachment(xlsx_data, name='metrics.xlsx')
        self.assertEqual(xlsx_meta['format'], 'xlsx')
        self.assertEqual(xlsx_meta['sheets'], ['Summary', 'Details'])
        only_details = extract_document_text(xlsx_data, xlsx_meta, sheet='Details')
        self.assertIn('Widget\t7', only_details['text'])
        self.assertNotIn('ARR', only_details['text'])
        self.assertFalse(only_details['truncated'])
        self.assertNotIn('extraction_limited', only_details)

    def test_xlsx_column_limit_reports_truncation_and_ignores_blank_trailing_columns(self):
        # Row 1 has data in col 1, col 80, col 81; row 2 has data ONLY in col 81.
        row1 = ['id'] + [None] * 78 + ['VALUE80', 'VALUE81']
        row2 = [None] * 80 + [888]
        wide_bytes = _make_xlsx_bytes([('Wide', [row1, row2])])
        meta = verify_document(wide_bytes, name='wide.xlsx')
        self.assertNotIn('total_chars', meta)

        extracted = extract_document_text(wide_bytes, meta)
        self.assertIn('VALUE80', extracted['text'])
        self.assertNotIn('VALUE81', extracted['text'])
        self.assertNotIn('888', extracted['text'])
        self.assertFalse(extracted['truncated'])
        self.assertTrue(extracted.get('extraction_limited'))
        self.assertEqual(extracted.get('column_limit'), 80)
        self.assertEqual(extracted.get('column_limited_sheets'), ['Wide'])
        self.assertEqual(extracted.get('max_columns_seen'), 81)
        self.assertTrue(any('Column limit (80)' in w and '81' in w for w in extracted.get('warnings', ())))

        # Trailing empty columns past col 80 must NOT trigger false column truncation.
        padded_row = ['id'] + [None] * 78 + ['VALUE80'] + [None, '   ', '']
        padded_bytes = _make_xlsx_bytes([('Padded', [padded_row])])
        padded_meta = verify_document(padded_bytes, name='padded.xlsx')
        self.assertIn('total_chars', padded_meta)
        padded_ext = extract_document_text(padded_bytes, padded_meta)
        self.assertFalse(padded_ext['truncated'])
        self.assertNotIn('extraction_limited', padded_ext)
        self.assertNotIn('warnings', padded_ext)

    def test_xlsx_row_limit_terminates_pagination_and_keeps_following_sheets(self):
        # Exactly 2000 data rows + 1 trailing empty row -> no row limit triggered.
        exact_rows = [[f'R{i}'] for i in range(1, 2001)] + [[None]]
        exact_bytes = _make_xlsx_bytes([('Exact', exact_rows)])
        exact_meta = verify_document(exact_bytes, name='exact.xlsx')
        exact_ext = extract_document_text(exact_bytes, exact_meta, offset=0, max_chars=32000)
        self.assertIn('R2000', exact_ext['text'])
        self.assertFalse(exact_ext['truncated'])
        self.assertNotIn('extraction_limited', exact_ext)

        # 2001 data rows in first sheet + small second sheet -> row limit on first sheet,
        # second sheet still readable, and pagination terminates cleanly at end of extracted text.
        big_rows = [[f'R{i}'] for i in range(1, 2002)]
        over_bytes = _make_xlsx_bytes([('Big', big_rows), ('Tail', [['Summary', 42]])])
        over_meta = verify_document(over_bytes, name='over.xlsx')
        self.assertNotIn('total_chars', over_meta)

        first = extract_document_text(over_bytes, over_meta, offset=0, max_chars=32000)
        self.assertIn('R2000', first['text'])
        self.assertNotIn('R2001', first['text'])
        self.assertIn('### Sheet: Tail', first['text'])
        self.assertIn('Summary\t42', first['text'])
        self.assertFalse(first['truncated'])
        self.assertEqual(first['total_chars'], first['returned_chars'])
        self.assertTrue(first.get('extraction_limited'))
        self.assertEqual(first.get('row_limit'), 2000)
        self.assertEqual(first.get('row_limited_sheets'), ['Big'])
        self.assertTrue(any('Row limit (2000)' in w for w in first.get('warnings', ())))

        # Follow-up request at the end offset must return 0 chars and truncated=False (no dead pagination loop).
        at_end = extract_document_text(over_bytes, over_meta, offset=first['total_chars'], max_chars=32000)
        self.assertEqual(at_end['returned_chars'], 0)
        self.assertFalse(at_end['truncated'])
        self.assertTrue(at_end.get('extraction_limited'))

        # Small-page loop advances strictly and terminates without ever repeating (returned_chars=0, truncated=True).
        offset = 0
        pages = 0
        while True:
            chunk = extract_document_text(over_bytes, over_meta, offset=offset, max_chars=4000, sheet='Big')
            pages += 1
            self.assertLessEqual(pages, 10)
            if chunk['truncated']:
                self.assertGreater(chunk['returned_chars'], 0)
                offset += chunk['returned_chars']
            else:
                self.assertTrue(chunk.get('extraction_limited'))
                self.assertEqual(chunk.get('row_limited_sheets'), ['Big'])
                break

        # Reading Tail sheet directly succeeds without any row limit.
        tail_only = extract_document_text(over_bytes, over_meta, sheet='Tail')
        self.assertIn('Summary\t42', tail_only['text'])
        self.assertFalse(tail_only['truncated'])
        self.assertNotIn('extraction_limited', tail_only)

    def test_xlsx_sparse_blank_probe_exhaustion_marks_extraction_limited_without_looping(self):
        import openpyxl

        def _make_sparse(tail_row):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Sparse'
            for r in range(1, 2001):
                ws.cell(row=r, column=1, value=1)
            if tail_row is not None:
                ws.cell(row=tail_row, column=1, value=98765)
            buf = BytesIO()
            wb.save(buf)
            wb.close()
            return buf.getvalue()

        # Control: A1..A2000 with no trailing rows -> complete small document.
        clean_bytes = _make_sparse(None)
        clean_meta = verify_document(clean_bytes, name='clean2000.xlsx')
        self.assertIn('total_chars', clean_meta)
        clean_ext = extract_document_text(clean_bytes, clean_meta, offset=0, max_chars=32000)
        self.assertFalse(clean_ext['truncated'])
        self.assertNotIn('extraction_limited', clean_ext)
        self.assertNotIn('warnings', clean_ext)

        # Tail at row 7000 (4999 blank rows after row 2000) -> detected as confirmed row_limited_sheets.
        at_7000_bytes = _make_sparse(7000)
        at_7000_meta = verify_document(at_7000_bytes, name='gap7000.xlsx')
        self.assertNotIn('total_chars', at_7000_meta)
        at_7000_ext = extract_document_text(at_7000_bytes, at_7000_meta, offset=0, max_chars=32000)
        self.assertFalse(at_7000_ext['truncated'])
        self.assertTrue(at_7000_ext.get('extraction_limited'))
        self.assertEqual(at_7000_ext.get('row_limited_sheets'), ['Sparse'])
        self.assertNotIn('scan_limited_sheets', at_7000_ext)

        # Tail at row 7001 (5000 blank rows after row 2000) -> empty-probe budget exhausted:
        # conservatively marked extraction_limited + scan_limited_sheets, truncated stays False.
        at_7001_bytes = _make_sparse(7001)
        at_7001_meta = verify_document(at_7001_bytes, name='gap7001.xlsx')
        self.assertNotIn('total_chars', at_7001_meta)
        at_7001_ext = extract_document_text(at_7001_bytes, at_7001_meta, offset=0, max_chars=32000)
        self.assertFalse(at_7001_ext['truncated'])
        self.assertEqual(at_7001_ext['total_chars'], at_7001_ext['returned_chars'])
        self.assertTrue(at_7001_ext.get('extraction_limited'))
        self.assertEqual(at_7001_ext.get('scan_limited_sheets'), ['Sparse'])
        self.assertNotIn('row_limited_sheets', at_7001_ext)
        self.assertTrue(any('Row scan limit' in w and 'may still contain data' in w for w in at_7001_ext.get('warnings', ())))

        # Follow-up request at end offset terminates cleanly (no pagination loop).
        at_end = extract_document_text(at_7001_bytes, at_7001_meta, offset=at_7001_ext['total_chars'], max_chars=32000)
        self.assertEqual(at_end['returned_chars'], 0)
        self.assertFalse(at_end['truncated'])
        self.assertTrue(at_end.get('extraction_limited'))
        self.assertEqual(at_end.get('scan_limited_sheets'), ['Sparse'])

    def test_xlsx_uncached_formulas_preserved_while_cached_and_blank_stay_distinct(self):
        raw = _make_xlsx_bytes([
            ('Budget', [
                ['Price', 'Count', 'Due', 'ZeroCheck'],
                [25, 4, '=A2*B2', '=A2*0'],
                [25, 4, '=A3*B3', None],
                [12, 2, None, None],
            ]),
        ])
        # Inject cached results for D2 (0) and C3 (100), leaving C2 uncached.
        with zipfile.ZipFile(BytesIO(raw), 'r') as zin:
            sheet_xml = zin.read('xl/worksheets/sheet1.xml').decode('utf-8')
            self.assertIn('<f>A2*0</f>', sheet_xml)
            self.assertIn('<f>A3*B3</f>', sheet_xml)
            sheet_xml = sheet_xml.replace('<f>A2*0</f>', '<f>A2*0</f><v>0</v>')
            sheet_xml = sheet_xml.replace('<f>A3*B3</f>', '<f>A3*B3</f><v>100</v>')
            out = BytesIO()
            with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    payload = sheet_xml.encode('utf-8') if info.filename == 'xl/worksheets/sheet1.xml' else zin.read(info.filename)
                    zout.writestr(info, payload)
        data = out.getvalue()

        meta = verify_document(data, name='budget.xlsx')
        extracted = extract_document_text(data, meta)
        lines = extracted['text'].splitlines()
        self.assertEqual(lines[1], 'Price\tCount\tDue\tZeroCheck')
        self.assertEqual(lines[2], '25\t4\t[formula: =A2*B2]\t0')
        self.assertEqual(lines[3], '25\t4\t100')
        self.assertEqual(lines[4], '12\t2')
        self.assertFalse(extracted['truncated'])
        self.assertNotIn('extraction_limited', extracted)
        self.assertEqual(extracted.get('uncached_formula_count'), 1)
        self.assertEqual(extracted.get('uncached_formula_sheets'), ['Budget'])
        self.assertTrue(any('1 formula cell(s)' in w for w in extracted.get('warnings', ())))

        rendered = format_document_projection(
            {'artifact_id': 'att_' + '0' * 32, 'name': 'budget.xlsx', 'format': 'xlsx', 'media_type': meta['media_type']},
            extracted,
        )
        self.assertIn('[formula: =A2*B2]', rendered)
        self.assertIn('[note: 1 formula cell(s)', rendered)

    def test_xlsx_no_silent_xml_fallback_on_openpyxl_failure_or_missing(self):
        import builtins
        import openpyxl

        sparse = _make_xlsx_bytes([('Sparse', [['A', 'B', 'C'], [1, None, 3]])])
        # Sanity check: normal extraction keeps column alignment (1\t\t3).
        ok_meta = verify_document(sparse, name='sparse.xlsx')
        ok_ext = extract_document_text(sparse, ok_meta)
        self.assertIn('1\t\t3', ok_ext['text'])

        # When openpyxl fails on a workbook, never silently fall back to misaligned XML scraping.
        with patch.object(openpyxl, 'load_workbook', side_effect=RuntimeError('broken styles.xml')):
            with self.assertRaisesRegex(DocumentError, 'xlsx_extraction_failed'):
                extract_document_text(sparse, ok_meta)
            with self.assertRaisesRegex(AttachmentError, 'xlsx_extraction_failed'):
                verify_attachment(sparse, name='sparse.xlsx', allow_passthrough=False)
            degraded = verify_attachment(sparse, name='sparse.xlsx', allow_passthrough=True)
            self.assertEqual(degraded['kind'], 'file')
            self.assertIn('内置 Excel 解析失败', degraded['summary'])

        # When optional openpyxl is absent, fail clearly or degrade cleanly to passthrough.
        real_import = builtins.__import__

        def _missing_openpyxl(name, *args, **kwargs):
            if name == 'openpyxl' or name.startswith('openpyxl.'):
                raise ImportError('No module named openpyxl')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=_missing_openpyxl):
            with self.assertRaisesRegex(AttachmentError, 'xlsx_extractor_unavailable'):
                verify_attachment(sparse, name='sparse.xlsx', allow_passthrough=False)
            degraded_missing = verify_attachment(sparse, name='sparse.xlsx', allow_passthrough=True)
            self.assertEqual(degraded_missing['kind'], 'file')
            self.assertIn('缺少内置 Excel 解析依赖', degraded_missing['summary'])

    def test_zip_bomb_rejected_before_extraction(self):
        # Create a ZIP whose declared uncompressed size exceeds the 100 MiB safety cap.
        buf = BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('word/document.xml', b'<w:document/>')
        raw = bytearray(buf.getvalue())
        # Patch MAX_ZIP_UNCOMPRESSED_BYTES temporarily to avoid allocating 100 MiB in unit tests.
        with patch('nova.attachment_docs.MAX_ZIP_UNCOMPRESSED_BYTES', 4):
            with self.assertRaisesRegex(AttachmentError, 'document_too_large'):
                verify_attachment(bytes(raw), name='bomb.docx')


class DocumentProjectionAndToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_document_projects_on_non_vision_models_and_compacts_after_acceptance(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            doc_path = workspace / 'spec.md'
            doc_path.write_text('# Spec\n\nUse bounded document projection.\n', encoding='utf-8')
            service = AttachmentService(store, Path(root) / 'attachments')
            record = service.import_file(session, 'spec.md', workspace=workspace)
            self.assertEqual(record['kind'], 'document')

            model = FakeModel([ModelReply(text='understood'), ModelReply(text='followup')])
            model.spec = SimpleNamespace(vision=False, parameters={})
            manager = ContextManager(store, session)
            controller = Controller(
                store, session, model, Registry([read_attachment_tool(service, session)]),
                media=MediaProjector(service), context_manager=manager,
            )
            try:
                controller.send('please review', attachments=[record['id']])
                await controller.drain()
                controller.send('anything else?')
                await controller.drain()

                req1_msgs = model.requests[0].messages
                req2_msgs = model.requests[1].messages
                # Turn 1 materializes bounded document text even though vision=False.
                self.assertFalse(has_images(req1_msgs))
                chat_wire = messages_for_chat(req1_msgs, 'off')
                resp_wire = messages_for_responses(req1_msgs, 'off')
                anthro_wire = anthropic_projection(req1_msgs, tool_result_view='off')['messages']
                for wire in (chat_wire, resp_wire, anthro_wire):
                    rendered = json.dumps(wire, ensure_ascii=False)
                    self.assertIn('Use bounded document projection.', rendered)
                    self.assertIn(f"[file:{record['id']}]", rendered)

                # Turn 2 collapses the accepted document to a compact index.
                chat_wire_2 = json.dumps(messages_for_chat(req2_msgs, 'off'), ensure_ascii=False)
                self.assertIn('projection=accepted', chat_wire_2)
                self.assertNotIn('Use bounded document projection.', chat_wire_2)
            finally:
                await manager.aclose()

    async def test_read_attachment_tool_reads_artifact_and_workspace_and_enforces_scope(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            outside = Path(root) / 'secret.md'
            outside.write_text('OUTSIDE', encoding='utf-8')
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments')
            tool = read_attachment_tool(service, session)
            ctx = ToolContext(workspace, threading.Event())

            long_text = ('LINE-0123456789\n' * 1200)
            (workspace / 'big.md').write_text(long_text, encoding='utf-8')
            Image.new('RGB', (4, 4), 'red').save(workspace / 'pic.png')

            res = await tool.execute({'path': 'big.md', 'offset': 0, 'max_chars': 100}, ctx)
            self.assertIsInstance(res, dict)
            self.assertTrue(res['truncated'])
            self.assertEqual(res['returned_chars'], 100)
            ident = res['artifact_id']

            res2 = await tool.execute({'artifact_id': ident, 'offset': 100, 'max_chars': 50}, ctx)
            self.assertEqual(res2['text'], long_text[100:150])

            # Image rejected by read_attachment (guides model to read_image).
            img_res = await tool.execute({'path': 'pic.png'}, ctx)
            self.assertFalse(img_res.success)
            self.assertEqual(img_res.content['error'], 'not_a_document_attachment')

            # Outside workspace and cross-session artifact_id rejected.
            out_res = await tool.execute({'path': str(outside)}, ctx)
            self.assertFalse(out_res.success)
            other = store.create_session(workspace)
            cross_res = await read_attachment_tool(service, other).execute({'artifact_id': ident}, ctx)
            self.assertFalse(cross_res.success)

    async def test_budget_eviction_exports_document_under_file_inputs(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            doc = workspace / 'notes.md'
            doc.write_text('A' * 4000, encoding='utf-8')
            service = AttachmentService(store, Path(root) / 'attachments')
            # Authorized workspace file retains source_path without redundant copy on eviction.
            ws_id = service.import_file(session, 'notes.md', workspace=workspace)['id']
            # Bytes-only / unauthorized document exports into working-files/file-inputs on eviction.
            bytes_id = service.import_bytes(session, b'B' * 4000, name='pasted.md')['id']
            projector = MediaProjector(service)
            messages = [{'role': 'user', 'content': {'text': 'read', 'attachments': [
                {'artifact_id': ws_id},
                {'artifact_id': bytes_id},
            ]}}]
            # Budget too tight for inline document_cost (~1330 tokens each), unprotected -> evicted.
            plan = projector.plan(messages, {'vision': False}, session=session, budget=400, protected=())
            ws_ref, bytes_ref = plan.messages[0]['content']['attachments']
            self.assertEqual((ws_ref['projection'], ws_ref['reason']), ('index', 'budget'))
            self.assertEqual(ws_ref['source_path'], str(doc.resolve()))
            self.assertNotIn('path', ws_ref)
            self.assertEqual((bytes_ref['projection'], bytes_ref['reason']), ('index', 'budget'))
            self.assertIn('file-inputs', bytes_ref['path'])
            self.assertFalse(Path(bytes_ref['path']).exists())
            projector.materialize(plan, session=session)
            self.assertEqual(Path(bytes_ref['path']).read_bytes(), b'B' * 4000)

    async def test_cli_attach_parser_submit_task_and_branch_cloning(self):
        from nova.app import build_parser
        parser, _ = build_parser()
        args = parser.parse_args(['run', '--config-dir', 'c', '--prompt', 'go', '--attach', 'a.pdf', '--file', 'b.md'])
        self.assertEqual(args.attach, [Path('a.pdf'), Path('b.md')])
        with self.assertRaises(SystemExit):
            parser.parse_args(['resume', '--config-dir', 'c', '--session', 's', '--input', 'i', '--attach', 'a.pdf'])

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            doc = workspace / 'plan.md'
            doc.write_text('# Plan\nShip document pipeline.\n', encoding='utf-8')
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments')
            model = FakeModel([ModelReply(text='ok')])
            model.spec = SimpleNamespace(vision=False, parameters={})
            manager = ContextManager(store, session)
            controller = Controller(store, session, model, Registry(), media=MediaProjector(service), context_manager=manager)
            try:
                submit_task(controller, 'summarize', files=[doc])
                await controller.drain()
                branched = store.branch_session(session, controller.last_run, 'req-doc-branch')
                child_id = branched['session']
                child_refs = branched['draft']['attachments']
                self.assertEqual(len(child_refs), 1)
                cloned_rec, cloned_data = service.read_verified(child_id, child_refs[0]['artifact_id'])
                self.assertEqual(cloned_rec['kind'], 'document')
                self.assertEqual(cloned_data, doc.read_bytes())
            finally:
                await manager.aclose()


class DesktopDocumentAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_source_preview_attach_preview_send_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            store = Store(root_path / 'state.db')
            args = SimpleNamespace(
                home=root_path, config_dir=root_path, workspace=root_path,
                deny_path=(), hook_denied_tools=(), max_steps=4, run_timeout=30,
                question_timeout=30, model_retries=0, model_retry_timeout=10,
                memory_review_enabled=False, no_usage=True,
                enable_file_writes=False, enable_code_run=False, enable_web=False, enable_gui=False,
            )
            bridge = DesktopBridge(store, args, demo=True)
            try:
                session = store.create_session(root_path)
                pdf_source = Path(external) / 'brief.pdf'
                pdf_source.write_bytes(_make_pdf_bytes(['Desktop PDF Page 1']))

                preview = await bridge.handle({'op': 'source_preview', 'path': str(pdf_source)})
                self.assertEqual(preview['kind'], 'document')
                self.assertEqual(preview['format'], 'pdf')
                self.assertEqual(preview['url'], '')
                self.assertIn('Desktop PDF Page 1', preview['preview'])

                ref = await bridge.handle({
                    'op': 'attach', 'session': session,
                    'path': str(pdf_source), 'sha256': preview['sha256'],
                })
                self.assertTrue(ref['id'].startswith('ref_'))
                self.assertEqual(ref['kind'], 'document')

                att_prev = await bridge.handle({
                    'op': 'attachment_preview', 'session': session, 'attachment': ref['id'],
                })
                self.assertEqual(att_prev['kind'], 'document')
                self.assertEqual(att_prev['url'], '')
                self.assertEqual(att_prev['name'], 'brief.pdf')

                # Upload via base64 bytes (e.g. pasted/dropped in-memory CSV).
                csv_raw = b'col1,col2\n1,2\n'
                uploaded = await bridge.handle({
                    'op': 'attach', 'session': session,
                    'name': 'data.csv', 'data': base64.b64encode(csv_raw).decode('ascii'),
                })
                self.assertTrue(uploaded['id'].startswith('att_'))
                self.assertEqual(uploaded['kind'], 'document')
                self.assertEqual(uploaded['format'], 'csv')

                # Sending document-only message succeeds with '(file attached)' fallback.
                sent = await bridge.handle({
                    'op': 'send', 'session': session, 'text': '', 'attachments': [ref['id']],
                })
                self.assertTrue(sent['accepted'])
                await asyncio.wait_for(bridge.tasks[session], 5)
                snap = await bridge.handle({'op': 'snapshot', 'session': session})
                user_msg = next(m for m in snap['messages'] if m['role'] == 'user')
                self.assertEqual(user_msg['content']['text'], '(file attached)')
                self.assertEqual(user_msg['content']['attachments'][0]['artifact_id'], ref['id'])

                # Tampering source file fails verification on preview.
                pdf_source.write_bytes(_make_pdf_bytes(['Tampered']))
                with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                    await bridge.handle({'op': 'attachment_preview', 'session': session, 'attachment': ref['id']})
            finally:
                await bridge.close()
                store.close()

    async def test_desktop_attachment_rpc_enforces_protected_and_denied_paths(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            home_dir = root_path / 'home'
            cfg_dir = root_path / 'config'
            work_dir = root_path / 'work'
            denied_dir = Path(external) / 'blocked'
            for d in (home_dir, cfg_dir, work_dir, denied_dir):
                d.mkdir()
            secret_cfg = cfg_dir / 'models.json'
            secret_cfg.write_text('{"secret": true}\n', encoding='utf-8')
            denied_doc = denied_dir / 'private.md'
            denied_doc.write_text('blocked content\n', encoding='utf-8')
            allowed_doc = Path(external) / 'ok.py'
            allowed_doc.write_text('print("ok")\n', encoding='utf-8')

            store = Store(home_dir / 'state.db')
            args = SimpleNamespace(
                home=home_dir, config_dir=cfg_dir, workspace=work_dir,
                deny_path=(denied_dir,), hook_denied_tools=(), max_steps=4, run_timeout=30,
                question_timeout=30, model_retries=0, model_retry_timeout=10,
                memory_review_enabled=False, no_usage=True,
                enable_file_writes=False, enable_code_run=False, enable_web=False, enable_gui=False,
            )
            bridge = DesktopBridge(store, args, demo=True)
            try:
                session = store.create_session(work_dir)
                for blocked_file in (secret_cfg, denied_doc):
                    with self.assertRaisesRegex(AttachmentError, 'image_path_denied'):
                        await bridge.handle({'op': 'source_preview', 'path': str(blocked_file)})
                    with self.assertRaisesRegex(AttachmentError, 'image_path_denied'):
                        await bridge.handle({'op': 'attach', 'session': session, 'path': str(blocked_file)})
                preview = await bridge.handle({'op': 'source_preview', 'path': str(allowed_doc)})
                self.assertEqual((preview['kind'], preview['format']), ('document', 'code'))
                self.assertIn('print("ok")', preview['preview'])
            finally:
                await bridge.close()
                store.close()


class PermissionAwareAttachmentPhase1Tests(unittest.IsolatedAsyncioTestCase):
    async def test_code_and_config_text_formats_verify_and_preserve_extension_on_export(self):
        samples = [
            ('app.py', 'code', 'def greet():\n    return "hi"\n', '.py'),
            ('query.sql', 'sql', 'SELECT 1;\n', '.sql'),
            ('index.html', 'html', '<h1>Hello</h1>\n', '.html'),
            ('events.jsonl', 'jsonl', '{"ok": true}\n', '.jsonl'),
            ('config.toml', 'toml', 'name = "nova"\n', '.toml'),
            ('fix.diff', 'code', '--- a/x\n+++ b/x\n', '.diff'),
        ]
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments')
            export_tool = export_attachment_tool(service, session)
            ctx = ToolContext(workspace, threading.Event())
            for filename, expected_fmt, content, expected_suffix in samples:
                with self.subTest(filename=filename):
                    raw = content.encode('utf-8')
                    meta = verify_attachment(raw, name=filename)
                    self.assertEqual((meta['kind'], meta['format']), ('document', expected_fmt))
                    imported = service.import_bytes(session, raw, name=filename)
                    exported = await export_tool.execute({'artifact_id': imported['id']}, ctx)
                    self.assertEqual(exported['source'], 'working_copy')
                    self.assertFalse(exported['is_original'])
                    self.assertTrue(exported['path'].endswith(expected_suffix))
                    self.assertEqual(Path(exported['path']).read_bytes(), raw)

    async def test_read_image_tool_accepts_ref_ids_from_desktop_reference_file(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            img = workspace / 'shot.png'
            Image.new('RGB', (8, 6), 'green').save(img)
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments')
            ref = service.reference_file(session, str(img))
            self.assertTrue(ref['id'].startswith('ref_'))
            tool = read_image_tool(service, session)
            from nova.tools.registry import argument_error
            self.assertIsNone(argument_error(tool.schema, {'artifact_id': ref['id']}))
            res = await tool.execute({'artifact_id': ref['id']}, ToolContext(workspace, threading.Event()))
            self.assertIsInstance(res, dict)
            self.assertEqual(res['attachments'][0]['artifact_id'], ref['id'])

    async def test_permission_aware_path_exposure_and_export_across_file_scopes(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            root_path = Path(root)
            workspace = root_path / 'work'
            trusted_dir = root_path / 'trusted'
            external_dir = root_path / 'external'
            for d in (workspace, trusted_dir, external_dir):
                d.mkdir()
            in_ws_doc = workspace / 'in_ws.py'
            in_ws_doc.write_text('VALUE = 42\n', encoding='utf-8')
            in_ws_img = workspace / 'chart.png'
            Image.new('RGB', (10, 8), 'blue').save(in_ws_img)
            trusted_doc = trusted_dir / 'metrics.csv'
            trusted_doc.write_text('k,v\na,1\n', encoding='utf-8')
            ext_doc = external_dir / 'outside.csv'
            ext_doc.write_text('x,y\n1,2\n', encoding='utf-8')
            ext_img = external_dir / 'ext.png'
            Image.new('RGB', (6, 6), 'red').save(ext_img)

            session = store.create_session(workspace)
            ctx = ToolContext(workspace, threading.Event())

            # 1) workspace scope: in-workspace file exposes source_path directly; external does NOT.
            ws_service = AttachmentService(store, root_path / 'attachments', file_scope='workspace')
            in_ws_ref = ws_service.reference_file(session, str(in_ws_doc))
            in_ws_img_ref = ws_service.reference_file(session, str(in_ws_img))
            ext_ref = ws_service.reference_file(session, str(ext_doc))
            ext_img_ref = ws_service.reference_file(session, str(ext_img))
            pasted_ref = ws_service.import_bytes(session, b'pasted text\n', name='clip.txt')

            projector = MediaProjector(ws_service)
            messages = [{'role': 'user', 'content': {'text': 'analyze', 'attachments': [
                {'artifact_id': in_ws_ref['id']},
                {'artifact_id': in_ws_img_ref['id']},
                {'artifact_id': ext_ref['id']},
                {'artifact_id': ext_img_ref['id']},
            ]}}]
            plan = projector.plan(messages, {'vision': True}, session=session, budget=100000)
            materialized = projector.materialize(plan, session=session)
            # No redundant working-files copies created during normal projection.
            self.assertFalse((workspace / 'working-files').exists())

            for wire in (
                messages_for_chat(materialized, 'off'),
                messages_for_responses(materialized, 'off'),
                anthropic_projection(materialized, tool_result_view='off')['messages'],
            ):
                rendered = '\n'.join(
                    p.get('text', '') for m in wire
                    for p in (m.get('content') if isinstance(m.get('content'), list) else [])
                    if isinstance(p, dict)
                )
                self.assertIn(f"file_path={str(in_ws_doc.resolve())!r}", rendered)
                self.assertIn(f"file_path={str(in_ws_img.resolve())!r}", rendered)
                self.assertNotIn(str(ext_doc.resolve()), rendered)
                self.assertNotIn(str(ext_img.resolve()), rendered)

            # Accepted (Turn 2+) index still retains authorized source_path for in-workspace files.
            accepted_msgs = [{'role': 'user', 'content': {'text': 'analyze', 'attachments': [
                {'artifact_id': in_ws_ref['id'], 'accepted': True},
                {'artifact_id': ext_ref['id'], 'accepted': True},
            ]}}]
            plan2 = projector.plan(accepted_msgs, {'vision': True}, session=session, budget=100000)
            wire2 = '\n'.join(
                p.get('text', '') for m in messages_for_chat(plan2.messages, 'off')
                for p in (m.get('content') if isinstance(m.get('content'), list) else [])
                if isinstance(p, dict)
            )
            self.assertIn(f"file_path={str(in_ws_doc.resolve())!r}", wire2)
            self.assertNotIn(str(ext_doc.resolve()), wire2)

            # read_attachment includes file_path only when authorized.
            read_tool = read_attachment_tool(ws_service, session)
            r_in = await read_tool.execute({'artifact_id': in_ws_ref['id']}, ctx)
            self.assertEqual(r_in['file_path'], str(in_ws_doc.resolve()))
            r_ext = await read_tool.execute({'artifact_id': ext_ref['id']}, ctx)
            self.assertNotIn('file_path', r_ext)

            # export_attachment returns original path for in-workspace, safe working copy for external & pasted.
            exp_tool = export_attachment_tool(ws_service, session)
            e_in = await exp_tool.execute({'artifact_id': in_ws_ref['id']}, ctx)
            self.assertEqual((e_in['source'], e_in['is_original'], e_in['path']),
                             ('authorized_path', True, str(in_ws_doc.resolve())))
            e_ext = await exp_tool.execute({'artifact_id': ext_ref['id']}, ctx)
            self.assertEqual((e_ext['source'], e_ext['is_original']), ('working_copy', False))
            self.assertIn('file-inputs', e_ext['path'])
            self.assertEqual(Path(e_ext['path']).read_bytes(), ext_doc.read_bytes())
            self.assertEqual(store.access_paths(session), [])

            e_ext_img = await exp_tool.execute({'artifact_id': ext_img_ref['id']}, ctx)
            self.assertEqual((e_ext_img['source'], e_ext_img['is_original']), ('working_copy', False))
            self.assertIn('image-inputs', e_ext_img['path'])
            self.assertEqual(Path(e_ext_img['path']).read_bytes(), ext_img.read_bytes())

            e_pasted = await exp_tool.execute({'artifact_id': pasted_ref['id']}, ctx)
            self.assertEqual((e_pasted['source'], e_pasted['is_original']), ('working_copy', False))
            self.assertEqual(Path(e_pasted['path']).read_bytes(), b'pasted text\n')

            # 2) trusted_paths scope: trusted_dir file exposed directly; external_dir still staged.
            tp_service = AttachmentService(
                store, root_path / 'attachments',
                file_scope='trusted_paths', trusted_paths=(str(trusted_dir),),
            )
            trusted_ref = tp_service.reference_file(session, str(trusted_doc))
            self.assertEqual(tp_service.authorized_path(session, trusted_ref['id']), str(trusted_doc.resolve()))
            self.assertIsNone(tp_service.authorized_path(session, ext_ref['id']))
            tp_exp = await export_attachment_tool(tp_service, session).execute({'artifact_id': trusted_ref['id']}, ctx)
            self.assertEqual((tp_exp['source'], tp_exp['is_original'], tp_exp['path']),
                             ('authorized_path', True, str(trusted_doc.resolve())))

            # 3) full scope: external file exposed directly; protected/denied still blocked.
            full_service = AttachmentService(
                store, root_path / 'attachments',
                protected_paths=(root_path / 'protected',),
                file_scope='full',
            )
            self.assertEqual(full_service.authorized_path(session, ext_ref['id']), str(ext_doc.resolve()))
            full_exp = await export_attachment_tool(full_service, session).execute({'artifact_id': ext_ref['id']}, ctx)
            self.assertEqual((full_exp['source'], full_exp['is_original'], full_exp['path']),
                             ('authorized_path', True, str(ext_doc.resolve())))


class PassthroughAndEditTolerantPhase2Tests(unittest.IsolatedAsyncioTestCase):
    async def test_arbitrary_and_large_passthrough_files_projection_export_and_branch(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            root_path = Path(root)
            workspace = root_path / 'work'
            external = root_path / 'external'
            workspace.mkdir()
            external.mkdir()

            # Small arbitrary binary inside workspace + outside workspace + oversized local files.
            ws_parquet = workspace / 'metrics.parquet'
            ws_parquet.write_bytes(b'PAR1' + b'\x01\x02' * 40 + b'PAR1')
            ext_zip = external / 'bundle.zip'
            with zipfile.ZipFile(ext_zip, 'w') as zf:
                zf.writestr('inside.txt', 'hello')
            ws_big = workspace / 'big_in_ws.csv'
            ws_big.write_bytes(b'col1,col2\n' + (b'12345,67890\n' * 300))  # ~3.6 KiB (> max_bytes=1024)
            ext_big = external / 'big_outside.parquet'
            ext_big.write_bytes(b'PAR1' + (b'\xab' * 3000) + b'PAR1')

            session = store.create_session(workspace)
            service = AttachmentService(
                store, root_path / 'attachments',
                file_scope='workspace', max_bytes=1024, max_passthrough_bytes=64 * 1024,
            )
            ctx = ToolContext(workspace, threading.Event())

            # Inspecting > max_bytes local file streams without loading data into memory.
            _, _, big_data, big_meta = service.inspect_source(str(ws_big))
            self.assertIsNone(big_data)
            self.assertEqual(big_meta['kind'], 'file')
            self.assertIn('大文件', big_meta['summary'])

            # Reference & import arbitrary + oversized files.
            ws_pq_ref = service.reference_file(session, str(ws_parquet))
            ext_zip_ref = service.reference_file(session, str(ext_zip))
            ws_big_ref = service.import_file(session, ws_big.name, workspace=workspace)
            ext_big_ref = service.reference_file(session, str(ext_big))
            uploaded_bin = service.import_bytes(session, b'\x89DATA\x00\x01', name='model.onnx')
            for rec in (ws_pq_ref, ext_zip_ref, ws_big_ref, ext_big_ref, uploaded_bin):
                self.assertEqual(rec['kind'], 'file')
            self.assertTrue(ws_big_ref['id'].startswith('ref_'))
            self.assertTrue(uploaded_bin['id'].startswith('att_'))

            # Corrupt image and NUL-corrupted text doc are still strictly rejected even in passthrough mode.
            bad_png = workspace / 'broken.png'
            bad_png.write_bytes(b'not a png')
            bad_txt = workspace / 'bad.txt'
            bad_txt.write_bytes(b'abc\x00def')
            with self.assertRaisesRegex(AttachmentError, 'invalid_image'):
                service.reference_file(session, str(bad_png))
            with self.assertRaisesRegex(AttachmentError, 'invalid_document'):
                service.reference_file(session, str(bad_txt))

            # MediaProjector:
            # - ws_pq & ws_big (authorized): expose source_path directly, no working copy.
            # - ext_zip (external <= max_bytes): auto-staged into working-files/file-inputs/*.zip on materialize.
            # - ext_big (external > max_bytes): NOT auto-staged; emits export_attachment hint.
            projector = MediaProjector(service)
            messages = [{'role': 'user', 'content': {'text': 'process', 'attachments': [
                {'artifact_id': ws_pq_ref['id']},
                {'artifact_id': ws_big_ref['id']},
                {'artifact_id': ext_zip_ref['id']},
                {'artifact_id': ext_big_ref['id']},
            ]}}]
            plan = projector.plan(messages, {'vision': False}, session=session, budget=100000)
            materialized = projector.materialize(plan, session=session)
            chat_text = '\n'.join(
                p.get('text', '') for m in messages_for_chat(materialized, 'off')
                for p in (m.get('content') if isinstance(m.get('content'), list) else [])
                if isinstance(p, dict)
            )
            self.assertIn(f"file_path={str(ws_parquet.resolve())!r}", chat_text)
            self.assertIn(f"file_path={str(ws_big.resolve())!r}", chat_text)
            self.assertNotIn(str(ext_zip.resolve()), chat_text)
            self.assertNotIn(str(ext_big.resolve()), chat_text)
            self.assertIn('export_attachment', chat_text)

            staged_zip = Path(service.file_reference(session, ext_zip_ref['id']))
            self.assertTrue(staged_zip.exists())
            self.assertTrue(str(staged_zip).endswith('.zip'))
            self.assertEqual(staged_zip.read_bytes(), ext_zip.read_bytes())
            staged_big = Path(service.file_reference(session, ext_big_ref['id']))
            self.assertFalse(staged_big.exists())

            # On-demand export_attachment streams oversized external file cleanly.
            exp_tool = export_attachment_tool(service, session)
            exp_big = await exp_tool.execute({'artifact_id': ext_big_ref['id']}, ctx)
            self.assertEqual((exp_big['source'], exp_big['is_original']), ('working_copy', False))
            self.assertTrue(exp_big['path'].endswith('.parquet'))
            self.assertEqual(Path(exp_big['path']).read_bytes(), ext_big.read_bytes())

            # read_attachment guides model cleanly for passthrough files.
            read_tool = read_attachment_tool(service, session)
            r_pq = await read_tool.execute({'artifact_id': ws_pq_ref['id']}, ctx)
            self.assertFalse(r_pq.success)
            self.assertEqual(r_pq.content['error'], 'passthrough_file_attachment')
            self.assertEqual(r_pq.content['file_path'], str(ws_parquet.resolve()))

            # Controller + branch_session survive passthrough files cleanly.
            model = FakeModel([ModelReply(text='handled')])
            model.spec = SimpleNamespace(vision=False, parameters={})
            manager = ContextManager(store, session)
            controller = Controller(store, session, model, Registry(), media=projector, context_manager=manager)
            try:
                controller.send('check passthrough files', attachments=[ws_pq_ref['id'], ws_big_ref['id']])
                await controller.drain()
                branched = store.branch_session(session, controller.last_run, 'req-big-branch')
                child_id = branched['session']
                child_atts = [item['artifact_id'] for item in branched['draft']['attachments']]
                self.assertEqual(len(child_atts), 2)
                child_pq, modified, _ = service.verify_record(child_id, child_atts[0])
                self.assertFalse(modified)
                self.assertEqual(child_pq['kind'], 'file')
            finally:
                await manager.aclose()

    async def test_authorized_file_edit_after_attach_succeeds_while_external_edit_still_blocks(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            home_dir = root_path / 'home'
            work_dir = root_path / 'work'
            home_dir.mkdir()
            work_dir.mkdir()
            ws_doc = work_dir / 'plan.md'
            ws_doc.write_text('# v1\nOriginal body\n', encoding='utf-8')
            ws_img = work_dir / 'pic.png'
            Image.new('RGB', (4, 4), 'red').save(ws_img)
            ext_doc = Path(external) / 'outside.md'
            ext_doc.write_text('# ext v1\n', encoding='utf-8')
            ext_img = Path(external) / 'ext.png'
            Image.new('RGB', (4, 4), 'red').save(ext_img)

            store = Store(home_dir / 'state.db')
            args = SimpleNamespace(
                home=home_dir, config_dir=home_dir, workspace=work_dir,
                deny_path=(), hook_denied_tools=(), max_steps=4, run_timeout=30,
                question_timeout=30, model_retries=0, model_retry_timeout=10,
                memory_review_enabled=False, no_usage=True, file_scope='workspace',
                enable_file_writes=False, enable_code_run=False, enable_web=False, enable_gui=False,
            )
            bridge = DesktopBridge(store, args, demo=True)
            try:
                session = store.create_session(work_dir)
                service = bridge._attachment_service()
                ws_doc_ref = await bridge.handle({'op': 'attach', 'session': session, 'path': str(ws_doc)})
                ws_img_ref = await bridge.handle({'op': 'attach', 'session': session, 'path': str(ws_img)})
                ext_doc_ref = await bridge.handle({'op': 'attach', 'session': session, 'path': str(ext_doc)})
                ext_img_ref = await bridge.handle({'op': 'attach', 'session': session, 'path': str(ext_img)})

                # Edit both authorized (in-workspace) and unauthorized (external) files in place.
                ws_doc.write_text('# v2\nUpdated workspace body\n', encoding='utf-8')
                Image.new('RGB', (6, 6), 'blue').save(ws_img)
                ext_doc.write_text('# ext v2 tampered\n', encoding='utf-8')
                Image.new('RGB', (6, 6), 'blue').save(ext_img)

                ctx = ToolContext(work_dir, threading.Event())
                read_tool = read_attachment_tool(service, session)
                exp_tool = export_attachment_tool(service, session)
                img_tool = read_image_tool(service, session)

                # Authorized document: read_attachment, export_attachment, Desktop attachment_preview all follow updates.
                r_ws = await read_tool.execute({'artifact_id': ws_doc_ref['id']}, ctx)
                self.assertIn('Updated workspace body', r_ws['text'])
                self.assertTrue(r_ws['modified_since_attach'])
                self.assertEqual(r_ws['file_path'], str(ws_doc.resolve()))

                e_ws = await exp_tool.execute({'artifact_id': ws_doc_ref['id']}, ctx)
                self.assertEqual((e_ws['source'], e_ws['is_original'], e_ws['path']),
                                 ('authorized_path', True, str(ws_doc.resolve())))
                self.assertTrue(e_ws['modified_since_attach'])

                prev_ws_doc = await bridge.handle({
                    'op': 'attachment_preview', 'session': session, 'attachment': ws_doc_ref['id'],
                })
                self.assertTrue(prev_ws_doc['modified_since_attach'])
                self.assertIn('Updated workspace body', prev_ws_doc['preview'])

                # Authorized image: read_image snapshots updated image; attachment_preview renders updated image.
                ri_ws = await img_tool.execute({'artifact_id': ws_img_ref['id']}, ctx)
                self.assertIsInstance(ri_ws, dict)
                self.assertNotEqual(ri_ws['attachments'][0]['artifact_id'], ws_img_ref['id'])
                prev_ws_img = await bridge.handle({
                    'op': 'attachment_preview', 'session': session, 'attachment': ws_img_ref['id'],
                })
                self.assertTrue(prev_ws_img['modified_since_attach'])
                self.assertTrue(prev_ws_img['url'].startswith('data:image/png;base64,'))

                # Unauthorized external files: STILL strictly rejected on modification.
                r_ext = await read_tool.execute({'artifact_id': ext_doc_ref['id']}, ctx)
                self.assertFalse(r_ext.success)
                self.assertIn(r_ext.content['error'], ('attachment_hash_changed', 'attachment_size_changed'))
                e_ext = await exp_tool.execute({'artifact_id': ext_doc_ref['id']}, ctx)
                self.assertFalse(e_ext.success)
                ri_ext = await img_tool.execute({'artifact_id': ext_img_ref['id']}, ctx)
                self.assertFalse(ri_ext.success)
                with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                    await bridge.handle({'op': 'attachment_preview', 'session': session, 'attachment': ext_doc_ref['id']})
                with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                    await bridge.handle({'op': 'attachment_preview', 'session': session, 'attachment': ext_img_ref['id']})

                # Desktop source_preview & send work for arbitrary binary pass-through file (fallback '(file attached)').
                pptx_src = work_dir / 'deck.pptx'
                pptx_src.write_bytes(b'PK\x03\x04fake-pptx-bytes')
                prev_pptx = await bridge.handle({'op': 'source_preview', 'path': str(pptx_src)})
                self.assertEqual((prev_pptx['kind'], prev_pptx['format'], prev_pptx['url']), ('file', 'pptx', ''))
                ref_pptx = await bridge.handle({
                    'op': 'attach', 'session': session, 'path': str(pptx_src), 'sha256': prev_pptx['sha256'],
                })
                self.assertEqual(ref_pptx['kind'], 'file')
                sent = await bridge.handle({'op': 'send', 'session': session, 'text': '', 'attachments': [ref_pptx['id']]})
                self.assertTrue(sent['accepted'])
                await asyncio.wait_for(bridge.tasks[session], 5)
                snap = await bridge.handle({'op': 'snapshot', 'session': session})
                user_msg = next(m for m in snap['messages'] if m['role'] == 'user')
                self.assertEqual(user_msg['content']['text'], '(file attached)')
            finally:
                await bridge.close()
                store.close()


class ContextEngineeringAndHardeningPhase3Tests(unittest.IsolatedAsyncioTestCase):
    async def test_small_doc_inlines_while_large_doc_uses_compact_map_and_cumulative_cap(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments', file_scope='workspace')

            small_md = workspace / 'small.md'
            small_md.write_text('# Small\n\nShort config note.\n', encoding='utf-8')
            large_md = workspace / 'guide.md'
            large_md.write_text(
                '# Architecture Guide\n\n## Storage\n' + ('detail line\n' * 650) + '## Networking\nmore\n',
                encoding='utf-8',
            )
            large_csv = workspace / 'sales.csv'
            large_csv.write_text('region,amount,quarter\n' + ('APAC,12345,Q1\n' * 600), encoding='utf-8')
            large_json = workspace / 'schema.json'
            large_json.write_text(json.dumps({f'key_{i}': 'x' * 200 for i in range(40)}), encoding='utf-8')
            large_pdf = workspace / 'manual.pdf'
            large_pdf.write_bytes(_make_pdf_bytes([f'Chapter {i}: ' + ('word ' * 60) for i in range(1, 9)]))

            small_ref = service.reference_file(session, str(small_md))
            md_ref = service.reference_file(session, str(large_md))
            csv_ref = service.reference_file(session, str(large_csv))
            json_ref = service.reference_file(session, str(large_json))
            pdf_ref = service.reference_file(session, str(large_pdf))

            projector = MediaProjector(service)
            messages = [{'role': 'user', 'content': {'text': 'inspect', 'attachments': [
                {'artifact_id': small_ref['id']},
                {'artifact_id': md_ref['id']},
                {'artifact_id': csv_ref['id']},
                {'artifact_id': json_ref['id']},
                {'artifact_id': pdf_ref['id']},
            ]}}]
            plan = projector.plan(messages, {'vision': False}, session=session, budget=100_000)
            refs = plan.messages[0]['content']['attachments']
            self.assertEqual([r['projection'] for r in refs], [
                'document', 'document_map', 'document_map', 'document_map', 'document_map',
            ])
            materialized = projector.materialize(plan, session=session)
            mat_refs = materialized[0]['content']['attachments']
            self.assertIn('Short config note.', mat_refs[0]['text'])
            # Large markdown map includes heading outline and stays compact.
            self.assertIn('## Storage', mat_refs[1]['text'])
            self.assertIn('## Networking', mat_refs[1]['text'])
            self.assertIn('projection=document_map', mat_refs[1]['text'])
            self.assertLess(len(mat_refs[1]['text']), 1500)
            # Large CSV map includes header/sample and code_run routing hint.
            self.assertIn('region\tamount\tquarter', mat_refs[2]['text'])
            self.assertIn('code_run', mat_refs[2]['text'])
            self.assertLess(len(mat_refs[2]['text']), 1500)
            # Large JSON map lists top-level keys.
            self.assertIn('keys=[', mat_refs[3]['text'])
            self.assertIn('key_0', mat_refs[3]['text'])
            # Large PDF map suggests page_start/page_end and subagent.
            self.assertIn('page_start=1, page_end=3', mat_refs[4]['text'])
            self.assertIn('subagent', mat_refs[4]['text'])

            # Wire adapters emit document_map text identically.
            for wire in (
                messages_for_chat(materialized, 'off'),
                messages_for_responses(materialized, 'off'),
                anthropic_projection(materialized, tool_result_view='off')['messages'],
            ):
                rendered = json.dumps(wire, ensure_ascii=False)
                self.assertIn('projection=document_map', rendered)
                self.assertIn('Short config note.', rendered)

            # Cumulative inline budget (12,000 chars): 4 small docs of 4,000 chars each -> first 3 inline, 4th map.
            batch_ids = []
            for idx in range(4):
                p = workspace / f'chunk_{idx}.txt'
                p.write_text(f'chunk-{idx}-' + ('a' * 3990), encoding='utf-8')
                batch_ids.append(service.reference_file(session, str(p))['id'])
            batch_msgs = [{'role': 'user', 'content': {'text': 'batch', 'attachments': [
                {'artifact_id': ident} for ident in batch_ids
            ]}}]
            batch_plan = projector.plan(batch_msgs, {'vision': False}, session=session, budget=100_000)
            self.assertEqual(
                [r['projection'] for r in batch_plan.messages[0]['content']['attachments']],
                ['document', 'document', 'document', 'document_map'],
            )

            # Protected small doc under tight budget degrades cleanly to document_map instead of BudgetExceeded.
            tight_plan = projector.plan(
                [{'role': 'user', 'content': {'text': 'tight', 'attachments': [{'artifact_id': batch_ids[0]}]}}],
                {'vision': False}, session=session, budget=600, protected=(batch_ids[0],),
            )
            self.assertEqual(tight_plan.messages[0]['content']['attachments'][0]['projection'], 'document_map')

    async def test_multistep_run_keeps_document_and_file_prefix_identical_and_collapses_next_run(self):
        from nova.core.types import ToolCall
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            workspace = root_path / 'work'
            workspace.mkdir()
            store = Store(root_path / 'state.db')
            try:
                session = store.create_session(workspace)
                service = AttachmentService(store, root_path / 'attachments', file_scope='workspace')
                small_doc = workspace / 'notes.md'
                small_doc.write_text('# Run1\nKeep this visible across tool steps.\n', encoding='utf-8')
                large_doc = workspace / 'big.md'
                large_doc.write_text('# Big\n## Part A\n' + ('line\n' * 1500), encoding='utf-8')
                ext_bin = Path(external) / 'archive.zip'
                with zipfile.ZipFile(ext_bin, 'w') as zf:
                    zf.writestr('a.txt', 'hello')

                small_ref = service.reference_file(session, str(small_doc))
                large_ref = service.reference_file(session, str(large_doc))
                bin_ref = service.reference_file(session, str(ext_bin))

                model = FakeModel([
                    ModelReply(calls=(ToolCall('c1', 'read_attachment', {'artifact_id': large_ref['id'], 'offset': 0, 'max_chars': 80}),)),
                    ModelReply(text='done run 1'),
                    ModelReply(text='done run 2'),
                ])
                model.spec = SimpleNamespace(vision=False, parameters={})
                manager = ContextManager(store, session)
                controller = Controller(
                    store, session, model, Registry([read_attachment_tool(service, session)]),
                    media=MediaProjector(service), context_manager=manager,
                )
                try:
                    controller.send('inspect all', attachments=[small_ref['id'], large_ref['id'], bin_ref['id']])
                    await controller.drain()
                    controller.send('follow up')
                    await controller.drain()

                    # Step 1 and Step 2 of Run 1: user attachment message is byte-for-byte identical (cache-safe!).
                    step1_user = messages_for_chat(model.requests[0].messages, 'off')[-1]
                    step2_msgs = messages_for_chat(model.requests[1].messages, 'off')
                    step2_user = next(m for m in step2_msgs if m['role'] == 'user' and 'inspect all' in json.dumps(m))
                    self.assertEqual(step1_user, step2_user)
                    step2_rendered = json.dumps(step2_user, ensure_ascii=False)
                    self.assertIn('Keep this visible across tool steps.', step2_rendered)
                    self.assertIn('projection=document_map', step2_rendered)
                    self.assertIn('file-inputs', step2_rendered)
                    self.assertNotIn('export_attachment', step2_rendered)

                    # Run 2: Run 1 attachments collapse cleanly to accepted indexes.
                    run2_msgs = messages_for_chat(model.requests[2].messages, 'off')
                    run2_old_user = next(m for m in run2_msgs if m['role'] == 'user' and 'inspect all' in json.dumps(m))
                    run2_rendered = json.dumps(run2_old_user, ensure_ascii=False)
                    self.assertIn('projection=accepted', run2_rendered)
                    self.assertNotIn('Keep this visible across tool steps.', run2_rendered)
                finally:
                    await manager.aclose()
            finally:
                store.close()

    async def test_reversible_microcompaction_prunes_prior_read_outputs_before_llm_compaction(self):
        from nova.context.contracts import ContextBudget
        from nova.core.types import ToolCall
        from nova.tools.workspace import workspace_tools

        class SpyBuilder:
            def __init__(self):
                self.calls = 0

            async def build(self, job):
                self.calls += 1
                return {'job_id': job['id'], 'note': 'summary'}

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments', file_scope='workspace')
            big_doc = workspace / 'manual.txt'
            big_doc.write_text(('ALPHA-SECTION-DATA-0123456789\n' * 300), encoding='utf-8')
            code_file = workspace / 'module.py'
            code_file.write_text('\n'.join(f'def fn_{i}(): return {i} # ' + ('z' * 40) for i in range(120)) + '\n', encoding='utf-8')
            doc_ref = service.reference_file(session, str(big_doc))

            # Budget: Run 1 (~5.1k tokens) stays under prepare (6000);
            # Run 2's own file_read pushes raw total past prepare (6000), where
            # reversible micro-compaction prunes Run 1's read_attachment + file_read
            # and drops Run 2 well below prepare without invoking SpyBuilder.
            budget = ContextBudget(note=200, target=4000, prepare=6000, trigger=8000, window=24000, output=512, safety=256)
            spy_builder = SpyBuilder()
            manager = ContextManager(store, session, builder=spy_builder, budget=budget)
            tools = list(workspace_tools()) + [read_attachment_tool(service, session)]
            model = FakeModel([
                ModelReply(calls=(
                    ToolCall('r1', 'read_attachment', {'artifact_id': doc_ref['id'], 'offset': 0, 'max_chars': 4500}),
                    ToolCall('r2', 'file_read', {'path': 'module.py', 'start': 35, 'count': 70}),
                )),
                ModelReply(text='analyzed run 1'),
                ModelReply(calls=(
                    ToolCall('r3', 'file_read', {'path': 'module.py', 'start': 1, 'count': 70}),
                )),
                ModelReply(text='analyzed run 2'),
            ])
            model.spec = SimpleNamespace(vision=False, parameters={})
            controller = Controller(
                store, session, model, Registry(tools),
                media=MediaProjector(service), context_manager=manager,
            )
            try:
                controller.send('read both files', attachments=[doc_ref['id']])
                await controller.drain()
                controller.send('now check again')
                await controller.drain()

                # Micro-compaction kept Run 2 under prepare without invoking the LLM summarizer.
                self.assertEqual(spy_builder.calls, 0)
                run2_step2 = model.requests[3].messages
                all_tools = [m for m in run2_step2 if m['role'] == 'tool']
                self.assertEqual(len(all_tools), 3)
                # Prior Run 1 read_attachment & file_read are reversibly microcompacted.
                for msg in all_tools[:2]:
                    res = msg['content']['result']
                    self.assertTrue(res.get('microcompacted'))
                    self.assertIn('re_read_hint', res)
                    if 'artifact_id' in res:
                        self.assertNotIn('text', res)
                        self.assertIn('text_preview', res)
                    else:
                        self.assertNotIn('lines', res)
                        self.assertIn('lines_preview', res)
                        self.assertEqual(res['line_range'][0], 35)
                        self.assertGreater(res['line_range'][1], 35)
                        self.assertEqual(res['lines_preview'][0]['number'], 35)
                        returned_count = res['line_range'][1] - res['line_range'][0] + 1
                        self.assertIn(f'start=35, count={returned_count}', res['re_read_hint'])
                # Active Run 2's own file_read result is NOT pruned (cache-safe!).
                active_tool = all_tools[2]
                self.assertFalse(active_tool['content']['result'].get('microcompacted', False))
                self.assertIn('content', active_tool['content']['result'])
                # Stored SQLite records remain completely unmutated.
                stored_raw = json.dumps(store.context(controller.last_run), ensure_ascii=False)
                self.assertIn('ALPHA-SECTION-DATA-0123456789', stored_raw)
            finally:
                await manager.aclose()

    async def test_compaction_succeeds_across_runs_with_attachments_despite_ephemeral_flags(self):
        from nova.context.contracts import ContextBudget

        class SimpleBuilder:
            def __init__(self):
                self.calls = 0

            async def build(self, job):
                self.calls += 1
                return {'job_id': job['id'], 'note': 'compacted attachment history'}

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            service = AttachmentService(store, Path(root) / 'attachments', file_scope='workspace')
            doc = workspace / 'spec.md'
            doc.write_text('# Spec\nhello\n', encoding='utf-8')
            ref = service.reference_file(session, str(doc))

            budget = ContextBudget(note=200, target=1200, prepare=1600, trigger=2200, window=16000, output=512, safety=256)
            builder = SimpleBuilder()
            manager = ContextManager(store, session, builder=builder, budget=budget)
            model = FakeModel([
                ModelReply(text='reply1 ' + 'a' * 5000),
                ModelReply(text='reply2 ' + 'b' * 3000),
            ])
            model.spec = SimpleNamespace(vision=False, parameters={})
            controller = Controller(
                store, session, model, Registry(),
                media=MediaProjector(service), context_manager=manager,
            )
            try:
                controller.send('run1 ' + 'x' * 1500, attachments=[ref['id']])
                await controller.drain()
                # Run 2 crosses trigger and compacts Run 1 (whose attachment's current_run flipped True -> False).
                controller.send('run2 ' + 'y' * 2500)
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                self.assertEqual(store.context_checkpoint(session)['version'], 1)
                self.assertEqual(builder.calls, 1)
            finally:
                await manager.aclose()

    async def test_materialize_and_desktop_attach_tolerate_authorized_edits_and_block_external(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            home_dir = root_path / 'home'
            work_dir = root_path / 'work'
            home_dir.mkdir()
            work_dir.mkdir()
            ws_doc = work_dir / 'live.md'
            ws_doc.write_text('# v1\ninitial\n', encoding='utf-8')
            ext_doc = Path(external) / 'ext.md'
            ext_doc.write_text('# ext v1\n', encoding='utf-8')

            store = Store(home_dir / 'state.db')
            args = SimpleNamespace(
                home=home_dir, config_dir=home_dir, workspace=work_dir,
                deny_path=(), hook_denied_tools=(), max_steps=4, run_timeout=30,
                question_timeout=30, model_retries=0, model_retry_timeout=10,
                memory_review_enabled=False, no_usage=True, file_scope='workspace',
                enable_file_writes=False, enable_code_run=False, enable_web=False, enable_gui=False,
            )
            bridge = DesktopBridge(store, args, demo=True)
            try:
                session = store.create_session(work_dir)
                # Draft preview -> edit workspace file -> attach with stale sha256 still succeeds for workspace file.
                ws_prev = await bridge.handle({'op': 'source_preview', 'path': str(ws_doc)})
                ext_prev = await bridge.handle({'op': 'source_preview', 'path': str(ext_doc)})
                ws_doc.write_text('# v2\nedited before send\n', encoding='utf-8')
                ext_doc.write_text('# ext tampered\n', encoding='utf-8')

                ws_ref = await bridge.handle({
                    'op': 'attach', 'session': session, 'path': str(ws_doc), 'sha256': ws_prev['sha256'],
                })
                self.assertNotEqual(ws_ref['sha256'], ws_prev['sha256'])
                with self.assertRaisesRegex(AttachmentError, 'attachment_hash_changed'):
                    await bridge.handle({
                        'op': 'attach', 'session': session, 'path': str(ext_doc), 'sha256': ext_prev['sha256'],
                    })

                # Re-attach external cleanly, then edit both AFTER attach and test MediaProjector.materialize().
                ext_ref = await bridge.handle({'op': 'attach', 'session': session, 'path': str(ext_doc)})
                ws_doc.write_text('# v3\nedited while queued\n', encoding='utf-8')
                ext_doc.write_text('# ext tampered post-attach\n', encoding='utf-8')

                service = bridge._attachment_service()
                projector = MediaProjector(service)
                ws_plan = projector.plan(
                    [{'role': 'user', 'content': {'text': 'go', 'attachments': [{'artifact_id': ws_ref['id']}]}}],
                    {'vision': False}, session=session, budget=100_000,
                )
                ws_mat = projector.materialize(ws_plan, session=session)
                ws_text = ws_mat[0]['content']['attachments'][0]['text']
                self.assertIn('edited while queued', ws_text)
                self.assertIn('modified_since_attach=true', ws_text)

                # If authorized file grows past SMALL_DOCUMENT_INLINE_CHARS before materialize, it upgrades to document_map.
                ws_doc.write_text('# Big v4\n## Growth\n' + ('row\n' * 2000), encoding='utf-8')
                ws_mat_big = projector.materialize(ws_plan, session=session)
                self.assertEqual(ws_mat_big[0]['content']['attachments'][0]['projection'], 'document_map')
                self.assertIn('## Growth', ws_mat_big[0]['content']['attachments'][0]['text'])

                # Unauthorized external edit STILL strictly fails materialize().
                ext_plan = projector.plan(
                    [{'role': 'user', 'content': {'text': 'go', 'attachments': [{'artifact_id': ext_ref['id']}]}}],
                    {'vision': False}, session=session, budget=100_000,
                )
                with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                    projector.materialize(ext_plan, session=session)
            finally:
                await bridge.close()
                store.close()

    async def test_threshold_inversion_degrades_to_passthrough_and_directory_rejected(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            subdir = workspace / 'folder'
            subdir.mkdir()
            service = AttachmentService(store, Path(root) / 'attachments')

            # Directory attachment gives a clear dedicated error code instead of attachment_missing.
            with self.assertRaisesRegex(AttachmentError, 'directory_attachment_unsupported'):
                service.inspect_source(str(subdir))

            # Extensionless text files & modern frontend extensions are recognized as documents.
            for fname, body in (
                ('Dockerfile', b'FROM python:3.12\nRUN echo hi\n'),
                ('Makefile', b'all:\n\techo ok\n'),
                ('README', b'Plain text readme without extension.\n'),
                ('App.vue', b'<template><div>Hi</div></template>\n'),
            ):
                meta = verify_attachment(body, name=fname, allow_passthrough=True)
                self.assertEqual(meta['kind'], 'document', fname)

            # Under allow_passthrough=True, oversized ZIP-XML / pixel-limit image / encrypted PDF degrade cleanly to kind='file'.
            buf = BytesIO()
            with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr('word/document.xml', b'<w:document/>')
            with patch('nova.attachment_docs.MAX_ZIP_UNCOMPRESSED_BYTES', 4):
                degraded_doc = verify_attachment(buf.getvalue(), name='huge.docx', allow_passthrough=True)
                self.assertEqual(degraded_doc['kind'], 'file')
                self.assertIn('大型办公文档', degraded_doc['summary'])

            img_buf = BytesIO()
            Image.new('RGB', (10, 10), 'red').save(img_buf, format='PNG')
            degraded_img = verify_attachment(img_buf.getvalue(), name='giant.png', max_pixels=50, allow_passthrough=True)
            self.assertEqual(degraded_img['kind'], 'file')
            self.assertIn('大图', degraded_img['summary'])

            with patch('nova.attachment_docs._pdf_reader', side_effect=AttachmentError('encrypted_pdf')):
                pass
            from nova.attachment_docs import DocumentError
            with patch('nova.attachment_docs._pdf_reader', side_effect=DocumentError('encrypted_pdf')):
                degraded_pdf = verify_attachment(b'%PDF-1.4\nencrypted', name='locked.pdf', allow_passthrough=True)
                self.assertEqual(degraded_pdf['kind'], 'file')
                self.assertIn('加密 PDF', degraded_pdf['summary'])

    async def test_branch_session_preserves_source_path_blocks_tampered_external_and_binds_files_dir(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as external:
            root_path = Path(root)
            home_dir = root_path / 'home'
            work_dir = root_path / 'work'
            tasks_dir = root_path / 'tasks'
            runtime_dir = root_path / 'runtime'
            for d in (home_dir, work_dir, tasks_dir, runtime_dir):
                d.mkdir()
            ws_doc = work_dir / 'spec.md'
            ws_doc.write_text('# v1\n', encoding='utf-8')
            ext_doc = Path(external) / 'outside.md'
            ext_doc.write_text('# external v1\n', encoding='utf-8')

            store = Store(home_dir / 'state.db')
            try:
                session = store.create_session(work_dir)
                p_files = tasks_dir / session
                (p_files / 'working-files').mkdir(parents=True)
                (p_files / 'results').mkdir(parents=True)
                p_rt = runtime_dir / session
                p_rt.mkdir(parents=True)
                with store.transaction():
                    store.db.execute(
                        'INSERT INTO session_directories(session_id, files_dir, runtime_dir) VALUES (?,?,?)',
                        (session, str(p_files), str(p_rt)),
                    )
                service = AttachmentService(store, home_dir / 'attachments', file_scope='workspace')
                ws_ref = service.reference_file(session, str(ws_doc))
                ext_ref = service.reference_file(session, str(ext_doc))

                model = FakeModel([ModelReply(text='ok1'), ModelReply(text='ok2')])
                model.spec = SimpleNamespace(vision=False, parameters={})
                controller = Controller(store, session, model, Registry(), media=MediaProjector(service))
                controller.send('run1', attachments=[ws_ref['id']])
                await controller.drain()
                run1 = controller.last_run

                # Unmodified workspace ref_ preserves source_path in branched session and gets its own files_dir.
                branch1 = store.branch_session(session, run1, 'b1', attachment_service=service)
                child1 = branch1['session']
                child1_id = branch1['draft']['attachments'][0]['artifact_id']
                child1_rec = store.attachment(child1, child1_id)
                self.assertEqual(child1_rec['source_path'], store.attachment(session, ws_ref['id'])['source_path'])
                self.assertEqual(Path(child1_rec['source_path']).resolve(), ws_doc.resolve())
                child1_info = store.session_info(child1)
                self.assertTrue(child1_info['files_dir'])
                self.assertNotEqual(child1_info['files_dir'], str(p_files))

                # Modified authorized workspace file still branches cleanly with updated ref.
                ws_doc.write_text('# v2 updated\n', encoding='utf-8')
                branch2 = store.branch_session(session, run1, 'b2', attachment_service=service)
                child2_id = branch2['draft']['attachments'][0]['artifact_id']
                self.assertEqual(store.attachment(branch2['session'], child2_id)['source_path'], str(ws_doc.resolve()))

                # Tampered unauthorized external file MUST be rejected on branch_session.
                controller.send('run2', attachments=[ext_ref['id']])
                await controller.drain()
                run2 = controller.last_run
                ext_doc.write_text('# external tampered\n', encoding='utf-8')
                with self.assertRaisesRegex(AttachmentError, 'attachment_(hash|size)_changed'):
                    store.branch_session(session, run2, 'b3', attachment_service=service)
            finally:
                store.close()

    async def test_wide_xlsx_degrades_to_document_map_and_read_attachment_surfaces_limits_and_errors(self):
        import openpyxl

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            workspace = Path(root) / 'work'
            workspace.mkdir()
            session = store.create_session(workspace)
            wide_path = workspace / 'wide.xlsx'
            row1 = ['id'] + [None] * 78 + ['VALUE80', 'VALUE81']
            row2 = [None] * 80 + [888]
            wide_path.write_bytes(_make_xlsx_bytes([('Wide', [row1, row2])]))

            service = AttachmentService(store, Path(root) / 'attachments')
            record = service.reference_file(session, str(wide_path))
            self.assertEqual(record['kind'], 'document')

            model = FakeModel([ModelReply(text='analyzed')])
            model.spec = SimpleNamespace(vision=False, parameters={})
            manager = ContextManager(store, session)
            controller = Controller(
                store, session, model, Registry([read_attachment_tool(service, session)]),
                media=MediaProjector(service), context_manager=manager,
            )
            try:
                controller.send('check wide sheet', attachments=[record['id']])
                await controller.drain()
            finally:
                await manager.aclose()

            # Even though extracted text is ~105 chars, structural column truncation forces document_map + warning.
            prompt_payload = json.dumps(messages_for_chat(model.requests[0].messages, 'off'), ensure_ascii=False)
            self.assertIn('projection=document_map', prompt_payload)
            self.assertIn('Column limit (80)', prompt_payload)

            # read_attachment exposes structured limits without claiming truncated=True or losing warnings.
            tool = read_attachment_tool(service, session)
            ctx = ToolContext(workspace, threading.Event())
            res = await tool.execute({'artifact_id': record['id']}, ctx)
            self.assertIsInstance(res, dict)
            self.assertFalse(res['truncated'])
            self.assertTrue(res.get('extraction_limited'))
            self.assertEqual(res.get('max_columns_seen'), 81)
            self.assertTrue(any('Column limit (80)' in w for w in res.get('warnings', ())))

            # If openpyxl raises during read_attachment, tool fails cleanly instead of returning misaligned fallback data.
            with patch.object(openpyxl, 'load_workbook', side_effect=RuntimeError('corrupt sheet')):
                err = await tool.execute({'artifact_id': record['id']}, ctx)
            self.assertFalse(err.success)
            self.assertEqual(err.content['error'], 'xlsx_extraction_failed')

            # Sparse sheet with A1..A2000 and A7001=98765 must degrade to document_map (never silently inline)
            # and report scan_limited_sheets via read_attachment while keeping truncated=False.
            sparse_path = workspace / 'sparse7001.xlsx'
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Sparse'
            for r in range(1, 2001):
                ws.cell(row=r, column=1, value=1)
            ws.cell(row=7001, column=1, value=98765)
            buf = BytesIO()
            wb.save(buf)
            wb.close()
            sparse_path.write_bytes(buf.getvalue())

            sparse_rec = service.reference_file(session, str(sparse_path))
            self.assertEqual(sparse_rec['kind'], 'document')
            sparse_model = FakeModel([ModelReply(text='sparse checked')])
            sparse_model.spec = SimpleNamespace(vision=False, parameters={})
            sparse_mgr = ContextManager(store, session)
            sparse_ctrl = Controller(
                store, session, sparse_model, Registry([tool]),
                media=MediaProjector(service), context_manager=sparse_mgr,
            )
            try:
                sparse_ctrl.send('check sparse sheet', attachments=[sparse_rec['id']])
                await sparse_ctrl.drain()
            finally:
                await sparse_mgr.aclose()

            sparse_prompt = json.dumps(messages_for_chat(sparse_model.requests[0].messages, 'off'), ensure_ascii=False)
            self.assertIn('projection=document_map', sparse_prompt)

            sparse_res = await tool.execute({'artifact_id': sparse_rec['id']}, ctx)
            self.assertIsInstance(sparse_res, dict)
            self.assertFalse(sparse_res['truncated'])
            self.assertTrue(sparse_res.get('extraction_limited'))
            self.assertEqual(sparse_res.get('scan_limited_sheets'), ['Sparse'])
            self.assertTrue(any('Row scan limit' in w for w in sparse_res.get('warnings', ())))


if __name__ == '__main__':
    unittest.main()
