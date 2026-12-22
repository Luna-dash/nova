"""Host-process read-only Windows GUI inspection & warm RapidOCR plugin."""
from __future__ import annotations

import asyncio
from io import BytesIO
import sys
import threading

from PIL import Image

from nova.attachments import AttachmentError
from nova.core.plugins import PluginSpec, PromptContribution, ToolGroupSpec
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.workspace import ReadError, Workspace

GUI_HOST_GUIDANCE = (
    '宿主级只读 GUI 工具（gui_list_windows / gui_capture_window / gui_uia_snapshot / gui_ocr）'
    '运行在 NOVA 主进程中：gui_capture_window 可直接把窗口客户区截图登记为会话图片附件供视觉读取，'
    'gui_ocr 复用常驻内存的 RapidOCR 实例（避免 code_run 子进程冷启动）。'
    '涉及点击/输入/激活等交互动作时，仍通过 code_run 调用 nova.gui 并遵守审批与核验规则。'
)


def _resolve_target(args: dict) -> int | str:
    if 'hwnd' in args and args['hwnd'] is not None:
        return int(args['hwnd'])
    title = str(args.get('title') or '').strip()
    if title:
        return title
    raise ValueError('Either hwnd or title must be provided')


def _resolve_unique_hwnd(args: dict) -> int:
    """Resolve an explicit hwnd or unique title substring for host GUI tools (rejects ambiguous titles)."""
    from nova.gui.window import resolve_hwnd
    target = _resolve_target(args)
    if isinstance(target, int):
        return target
    return resolve_hwnd(target, unique=True)


def _ambiguous_window_result(exc) -> ToolResult:
    return ToolResult(
        {
            'code': 'ambiguous_window',
            'error': str(exc),
            'candidates': [
                {
                    'hwnd': w.hwnd,
                    'title': w.title,
                    'process_name': w.process_name,
                    'pid': w.pid,
                    'client_size': list(w.client_size),
                    'is_foreground': w.is_foreground,
                }
                for w in exc.candidates[:10]
            ],
            'hint': 'Multiple windows matched this title. Retry with an explicit hwnd from candidates.',
        },
        success=False,
    )


def gui_plugin(*, attachments=None, session=None, denied_paths=()) -> PluginSpec:
    """Create host-process read-only GUI tools (window list, capture, UIA snapshot, warm OCR)."""
    denied_paths = tuple(denied_paths)

    async def list_windows_tool(args, context):
        def work():
            from nova.gui.window import list_windows
            visible_only = bool(args.get('visible_only', True))
            titled_only = bool(args.get('titled_only', True))
            title_sub = str(args.get('title_substr') or '').strip().lower()
            proc_sub = str(args.get('process_name') or '').strip().lower()
            limit = int(args.get('limit', 30))
            rows = []
            for info in list_windows(visible_only=visible_only, titled_only=titled_only):
                if title_sub and title_sub not in info.title.lower():
                    continue
                if proc_sub and proc_sub not in info.process_name.lower():
                    continue
                rows.append({
                    'hwnd': info.hwnd,
                    'title': info.title,
                    'process_name': info.process_name,
                    'class_name': info.class_name,
                    'pid': info.pid,
                    'client_origin': list(info.client_origin),
                    'client_size': list(info.client_size),
                    'dpi': info.dpi,
                    'is_minimized': info.is_minimized,
                    'is_maximized': info.is_maximized,
                    'is_foreground': info.is_foreground,
                })
            truncated = len(rows) > limit
            return {'windows': rows[:limit], 'total': len(rows), 'truncated': truncated}

        try:
            return await asyncio.to_thread(work)
        except Exception as exc:
            return ToolResult({'error': str(exc)}, success=False)

    async def capture_window_tool(args, context):
        from nova.gui.window import AmbiguousWindowError

        def capture_work():
            from nova.gui.capture import grab_window
            from nova.gui.window import window_info
            hwnd = _resolve_unique_hwnd(args)
            backend = str(args.get('backend', 'auto'))
            cap = grab_window(hwnd, backend=backend)
            title = ''
            try:
                title = window_info(cap.hwnd).title
            except Exception:
                pass
            png_bytes = cap.to_png_bytes() if (attachments is not None and session is not None) else None
            return cap, title, png_bytes

        try:
            cap, title, png_bytes = await asyncio.to_thread(capture_work)
            payload: dict = {
                'hwnd': cap.hwnd,
                'title': title,
                'client_origin': list(cap.client_origin),
                'client_size': list(cap.client_size),
                'dpi': cap.dpi,
                'backend': cap.backend,
                'capture_id': cap.capture_id,
                'window_bound': cap.window_bound,
                'capture_scope': cap.capture_scope,
            }
            if not cap.window_bound:
                payload['warning'] = (
                    'Captured via screen-region backend (mss); pixels are NOT bound to the target window '
                    'and may contain overlapping windows.'
                )
            scope_desc = (
                f'窗口 hwnd={cap.hwnd}'
                if cap.window_bound else
                f'窗口 hwnd={cap.hwnd} 所在屏幕区域（非窗口归属，可能包含遮挡窗口）'
            )
            if png_bytes is not None and attachments is not None and session is not None:
                # SQLite Store connection belongs to the event-loop thread; register attachment here.
                record = attachments.import_bytes(
                    session,
                    png_bytes,
                    name=f'gui-{cap.hwnd}.png',
                    call_id=context.call_id or None,
                )
                ident = record['id']
                payload['artifact_id'] = ident
                payload['attachments'] = [{'artifact_id': ident}]
                payload['text'] = (
                    f'已捕获{scope_desc} ({cap.client_size[0]}x{cap.client_size[1]}, '
                    f'backend={cap.backend}) 并登记图片附件：[image:{ident}]'
                )
            else:
                payload['text'] = (
                    f'已捕获{scope_desc} ({cap.client_size[0]}x{cap.client_size[1]}, '
                    f'backend={cap.backend})'
                )
            return payload
        except AmbiguousWindowError as exc:
            return _ambiguous_window_result(exc)
        except (AttachmentError, Exception) as exc:
            return ToolResult({'error': str(exc)}, success=False)

    async def uia_snapshot_tool(args, context):
        from nova.gui.window import AmbiguousWindowError

        def work():
            from nova.gui.uia import snapshot_uia
            hwnd = _resolve_unique_hwnd(args)
            max_depth = int(args.get('max_depth', 8))
            max_nodes = int(args.get('max_nodes', 120))
            timeout = float(args.get('timeout', 3.0))
            max_lines = int(args.get('max_lines', 80))
            snap = snapshot_uia(
                hwnd,
                max_depth=max_depth,
                max_nodes=max_nodes,
                timeout=timeout,
                include_empty_containers=bool(args.get('include_empty_containers', False)),
            )
            filter_name = args.get('filter_name')
            control_type = args.get('control_type')
            if filter_name or control_type:
                matched = snap.find(filter_name, control_type=control_type)
                elements = [el.to_dict() for el in matched[:max_lines]]
                tree = '\n'.join(
                    f'[{el.index}] {el.control_type} {el.name!r} id={el.automation_id} @({el.client_center[0]},{el.client_center[1]})'
                    for el in matched[:max_lines]
                )
                return {
                    'snapshot_id': snap.snapshot_id,
                    'hwnd': snap.hwnd,
                    'title': snap.title,
                    'client_origin': list(snap.client_origin),
                    'client_size': list(snap.client_size),
                    'matched': len(matched),
                    'total': len(snap.elements),
                    'truncated': snap.truncated or len(matched) > max_lines,
                    'elapsed_ms': snap.elapsed_ms,
                    'elements': elements,
                    'tree': tree,
                }
            return {
                'snapshot_id': snap.snapshot_id,
                'hwnd': snap.hwnd,
                'title': snap.title,
                'client_origin': list(snap.client_origin),
                'client_size': list(snap.client_size),
                'count': len(snap.elements),
                'truncated': snap.truncated or len(snap.elements) > max_lines,
                'elapsed_ms': snap.elapsed_ms,
                'tree': snap.format_tree(max_lines=max_lines),
            }

        try:
            return await asyncio.to_thread(work)
        except AmbiguousWindowError as exc:
            return _ambiguous_window_result(exc)
        except Exception as exc:
            return ToolResult({'error': str(exc)}, success=False)

    async def ocr_tool(args, context):
        from nova.gui.window import AmbiguousWindowError
        stopped = threading.Event()
        artifact_bytes: bytes | None = None
        artifact_id = args.get('artifact_id') or None
        if artifact_id:
            if attachments is None or session is None:
                return ToolResult({'error': 'Attachments service unavailable for artifact_id OCR'}, success=False)
            try:
                # Read attachment metadata from SQLite on the event-loop thread.
                _, artifact_bytes = attachments.read_verified(session, artifact_id)
            except (AttachmentError, Exception) as exc:
                return ToolResult({'error': str(exc)}, success=False)

        def work():
            from nova.gui.vision import ocr_image, ocr_window
            enhance = bool(args.get('enhance', False))
            strip_cjk = bool(args.get('strip_cjk_spaces', True))
            max_items = int(args.get('max_items', 80))

            if artifact_id and artifact_bytes is not None:
                with Image.open(BytesIO(artifact_bytes)) as img:
                    res = ocr_image(img.convert('RGB'), enhance=enhance, strip_cjk_spaces=strip_cjk)
                res['artifact_id'] = artifact_id
            elif 'path' in args and args['path']:
                ws = Workspace(context, denied_paths, stopped)
                target_path = ws.target(args['path'])
                res = ocr_image(target_path, enhance=enhance, strip_cjk_spaces=strip_cjk)
                res['path'] = args['path']
            else:
                hwnd = _resolve_unique_hwnd(args)
                backend = str(args.get('backend', 'auto'))
                res = ocr_window(hwnd, backend=backend, enhance=enhance, strip_cjk_spaces=strip_cjk)

            details = res.get('details') or []
            res['details_truncated'] = len(details) > max_items
            res['details'] = details[:max_items]
            return res

        try:
            return await asyncio.to_thread(work)
        except AmbiguousWindowError as exc:
            return _ambiguous_window_result(exc)
        except (AttachmentError, ReadError, Exception) as exc:
            return ToolResult({'error': str(exc)}, success=False)
        finally:
            stopped.set()

    windows_only = lambda: sys.platform == 'win32'

    tools = (
        Tool(
            'gui_list_windows',
            list_windows_tool,
            may_have_effect=False,
            concurrent_safe=True,
            available=windows_only,
            description='List top-level Windows desktop windows with HWND, title, process, DPI, and client geometry.',
            schema={
                'type': 'object',
                'properties': {
                    'title_substr': {'type': 'string', 'maxLength': 200},
                    'process_name': {'type': 'string', 'maxLength': 120},
                    'visible_only': {'type': 'boolean'},
                    'titled_only': {'type': 'boolean'},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                },
                'additionalProperties': False,
            },
        ),
        Tool(
            'gui_capture_window',
            capture_window_tool,
            may_have_effect=False,
            concurrent_safe=True,
            available=windows_only,
            description='Capture a Windows window client area in memory and register it directly as a session image attachment for vision reading.',
            schema={
                'type': 'object',
                'properties': {
                    'hwnd': {'type': 'integer', 'minimum': 1},
                    'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'backend': {'enum': ['auto', 'printwindow', 'wgc', 'mss']},
                },
                'oneOf': [{'required': ['hwnd']}, {'required': ['title']}],
                'additionalProperties': False,
            },
        ),
        Tool(
            'gui_uia_snapshot',
            uia_snapshot_tool,
            may_have_effect=False,
            concurrent_safe=True,
            available=windows_only,
            output_limit=12000,
            description='Capture a bounded Windows UI Automation (UIA) control tree for a target window with client-area coordinates.',
            schema={
                'type': 'object',
                'properties': {
                    'hwnd': {'type': 'integer', 'minimum': 1},
                    'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'max_depth': {'type': 'integer', 'minimum': 1, 'maximum': 16},
                    'max_nodes': {'type': 'integer', 'minimum': 1, 'maximum': 400},
                    'timeout': {'type': 'number', 'minimum': 0.2, 'maximum': 15},
                    'max_lines': {'type': 'integer', 'minimum': 1, 'maximum': 200},
                    'filter_name': {'type': 'string', 'maxLength': 200},
                    'control_type': {'type': 'string', 'maxLength': 80},
                    'include_empty_containers': {'type': 'boolean'},
                },
                'oneOf': [{'required': ['hwnd']}, {'required': ['title']}],
                'additionalProperties': False,
            },
        ),
        Tool(
            'gui_ocr',
            ocr_tool,
            may_have_effect=False,
            concurrent_safe=True,
            output_limit=12000,
            description='Run warm host-process RapidOCR on a Windows window, an existing session image artifact_id, or a workspace image path.',
            schema={
                'type': 'object',
                'properties': {
                    'hwnd': {'type': 'integer', 'minimum': 1},
                    'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'artifact_id': {'type': 'string', 'pattern': '^(att|ref)_[0-9a-f]{32}$'},
                    'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                    'backend': {'enum': ['auto', 'printwindow', 'wgc', 'mss']},
                    'enhance': {'type': 'boolean'},
                    'strip_cjk_spaces': {'type': 'boolean'},
                    'max_items': {'type': 'integer', 'minimum': 1, 'maximum': 300},
                },
                'oneOf': [
                    {'required': ['hwnd']},
                    {'required': ['title']},
                    {'required': ['artifact_id']},
                    {'required': ['path']},
                ],
                'additionalProperties': False,
            },
        ),
    )

    def _gui_guidance(view) -> str:
        names = view.tool_names
        visible = [n for n in ('gui_list_windows', 'gui_capture_window', 'gui_uia_snapshot', 'gui_ocr') if n in names]
        if not visible:
            return ''
        details = []
        if 'gui_capture_window' in names:
            details.append('gui_capture_window 可直接把窗口客户区截图登记为会话图片附件供视觉读取')
        if 'gui_ocr' in names:
            details.append('gui_ocr 复用常驻内存的 RapidOCR 实例（避免子进程冷启动）')
        header = f'宿主级只读 GUI 工具（{" / ".join(visible)}）运行在 NOVA 主进程中'
        text = f'{header}：{"，".join(details)}。' if details else f'{header}。'
        if 'code_run' in names:
            text += '涉及点击/输入/激活等交互动作时，仍通过 code_run 调用 nova.gui 并遵守审批与核验规则。'
        return text

    from nova.tools.trust import bind_tools
    tools = tuple(bind_tools(tools, 'workspace_read'))
    return PluginSpec(
        'gui.host',
        tools=tools,
        prompts=(PromptContribution('gui_host', _gui_guidance),),
        tool_groups=(
            ToolGroupSpec(
                'gui',
                'Windows窗口枚举、截图、UIA控件树与本地OCR',
                ('gui_list_windows', 'gui_capture_window', 'gui_uia_snapshot', 'gui_ocr'),
            ),
        ),
    )
