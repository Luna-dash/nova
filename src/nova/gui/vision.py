"""Lazy RapidOCR (auto-CUDA), Set-of-Mark visual grounding overlays, and RGBA-safe template matching."""
from __future__ import annotations

from pathlib import Path
import re
import threading
from typing import Iterable

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from nova.gui.capture import grab_window
from nova.gui.window import WindowInfo

_OCR_LOCK = threading.Lock()
_OCR_INSTANCE = None
_OCR_PROVIDER = 'uninitialized'
_CJK_SPACE_RE = re.compile(r'([\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])\s+([\u4e00-\u9fff\u3000-\u303f\uff00-\uffef])')


def _strip_cjk_spaces(text: str) -> str:
    prev = text
    while True:
        nxt = _CJK_SPACE_RE.sub(r'\1\2', prev)
        if nxt == prev:
            return nxt
        prev = nxt


def _load_image(image_or_path: str | Path | Image.Image) -> Image.Image:
    if isinstance(image_or_path, Image.Image):
        return ImageOps.exif_transpose(image_or_path).convert('RGB')
    with Image.open(image_or_path) as raw:
        return ImageOps.exif_transpose(raw).convert('RGB')


def _has_cuda_ort() -> bool:
    try:
        import onnxruntime as ort
        return 'CUDAExecutionProvider' in ort.get_available_providers()
    except Exception:
        return False


def _get_rapid_ocr():
    global _OCR_INSTANCE, _OCR_PROVIDER
    with _OCR_LOCK:
        if _OCR_INSTANCE is not None:
            return _OCR_INSTANCE, _OCR_PROVIDER
        from rapidocr import RapidOCR
        use_cuda = _has_cuda_ort()
        params = {
            'Global.log_level': 'warning',
            'EngineConfig.onnxruntime.use_cuda': use_cuda,
        }
        _OCR_INSTANCE = RapidOCR(params=params)
        _OCR_PROVIDER = 'cuda' if use_cuda else 'cpu'
        return _OCR_INSTANCE, _OCR_PROVIDER


def _iter_ocr_items(raw_output):
    """Normalize rapidocr 3.x RapidOCROutput (boxes/txts/scores) into (quad, text, score) tuples."""
    if raw_output is None:
        return []
    if hasattr(raw_output, 'boxes') and hasattr(raw_output, 'txts'):
        boxes = raw_output.boxes
        txts = raw_output.txts or ()
        scores = getattr(raw_output, 'scores', None) or ()
        if boxes is None or len(boxes) == 0:
            return []
        out = []
        for idx, (box, txt) in enumerate(zip(boxes, txts)):
            score = scores[idx] if idx < len(scores) else 0.0
            out.append((box, txt, score))
        return out
    if isinstance(raw_output, tuple) and raw_output:
        return list(raw_output[0] or [])
    return list(raw_output)


def ocr_image(
    image_or_path: str | Path | Image.Image,
    *,
    enhance: bool = False,
    strip_cjk_spaces: bool = True,
) -> dict:
    """Run local RapidOCR on an image or path, returning normalized float confidences and pixel bboxes."""
    import numpy as np

    img = _load_image(image_or_path)
    scale = 1.0
    proc = img
    if enhance:
        scale = 3.0
        proc = img.resize((img.width * 3, img.height * 3), Image.Resampling.LANCZOS)
        proc = ImageEnhance.Contrast(proc).enhance(1.3)
        proc = ImageEnhance.Sharpness(proc).enhance(1.4)

    engine, provider = _get_rapid_ocr()
    raw_output = engine(np.array(proc))

    details: list[dict] = []
    lines: list[str] = []
    for item in _iter_ocr_items(raw_output):
        quad_raw, raw_text, raw_conf = item[0], str(item[1] or ''), item[2]
        text = _strip_cjk_spaces(raw_text).strip() if strip_cjk_spaces else raw_text.strip()
        if not text:
            continue
        try:
            conf = round(float(raw_conf), 4)
        except (TypeError, ValueError):
            conf = 0.0
        quad = [[int(round(pt[0] / scale)), int(round(pt[1] / scale))] for pt in quad_raw]
        xs = [pt[0] for pt in quad]
        ys = [pt[1] for pt in quad]
        bbox = [min(xs), min(ys), max(xs), max(ys)]
        cx, cy = (bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2
        lines.append(text)
        details.append({
            'text': text,
            'confidence': conf,
            'bbox': bbox,
            'quad': quad,
            'center': [cx, cy],
        })
    return {
        'provider': provider,
        'image_size': [img.width, img.height],
        'text': '\n'.join(lines),
        'lines': lines,
        'details': details,
    }


def ocr_window(
    target: int | str | WindowInfo,
    *,
    backend: str = 'auto',
    enhance: bool = False,
    strip_cjk_spaces: bool = True,
) -> dict:
    """Capture a window's client area via capture.grab_window() and run local OCR on it."""
    cap = grab_window(target, backend=backend)
    res = ocr_image(cap.image, enhance=enhance, strip_cjk_spaces=strip_cjk_spaces)
    res.update({
        'hwnd': cap.hwnd,
        'client_origin': list(cap.client_origin),
        'client_size': list(cap.client_size),
        'capture_backend': cap.backend,
        'capture_id': cap.capture_id,
        'window_bound': cap.window_bound,
        'capture_scope': cap.capture_scope,
    })
    if not cap.window_bound:
        res['warning'] = (
            'OCR ran on an unattributed screen-region capture (mss); '
            'recognized text may include overlapping windows.'
        )
    return res


def annotate_som(
    image_or_path: str | Path | Image.Image,
    items: Iterable[object],
    *,
    show_grid: bool = False,
    grid_step: int = 200,
) -> Image.Image:
    """Draw numbered Set-of-Mark boxes [1], [2], ... onto a copy of the image for native VLM grounding.

    Accepts UiaElement objects (using client_rect + index) or dicts with 'bbox'/[x1,y1,x2,y2].
    """
    canvas = _load_image(image_or_path).copy()
    draw = ImageDraw.Draw(canvas)

    if show_grid and grid_step > 0:
        for gx in range(grid_step, canvas.width, grid_step):
            draw.line([(gx, 0), (gx, canvas.height)], fill=(120, 180, 255), width=1)
            draw.text((gx + 2, 2), str(gx), fill=(40, 100, 220))
        for gy in range(grid_step, canvas.height, grid_step):
            draw.line([(0, gy), (canvas.width, gy)], fill=(120, 180, 255), width=1)
            draw.text((2, gy + 2), str(gy), fill=(40, 100, 220))

    palette = [(220, 38, 38), (22, 163, 74), (37, 99, 235), (217, 119, 6), (147, 51, 234)]
    for seq, item in enumerate(items, start=1):
        if isinstance(item, dict):
            bbox = item.get('bbox') or item.get('client_rect')
            label_id = item.get('index', seq)
        else:
            bbox = getattr(item, 'client_rect', None) or getattr(item, 'bbox', None)
            label_id = getattr(item, 'index', seq)
        if not bbox or len(bbox) != 4:
            continue
        x1, y1, x2, y2 = (int(v) for v in bbox)
        x1, x2 = max(0, min(canvas.width - 1, x1)), max(0, min(canvas.width - 1, x2))
        y1, y2 = max(0, min(canvas.height - 1, y1)), max(0, min(canvas.height - 1, y2))
        if x2 <= x1 or y2 <= y1:
            continue
        color = palette[(seq - 1) % len(palette)]
        draw.rectangle([x1, y1, x2, y2], outline=color, width=2)
        tag = str(label_id)
        tag_w = max(16, 7 * len(tag) + 6)
        tag_h = 14
        ty = y1 - tag_h if y1 >= tag_h else y1
        tx = min(x1, max(0, canvas.width - tag_w))
        draw.rectangle([tx, ty, tx + tag_w, ty + tag_h], fill=color)
        draw.text((tx + 3, ty + 1), tag, fill=(255, 255, 255))
    return canvas


def find_template(
    template_or_path: str | Path | Image.Image,
    target_or_path: str | Path | Image.Image,
    *,
    threshold: float = 0.8,
) -> dict:
    """RGBA-safe OpenCV template matching that honors threshold and returns center/bbox."""
    import cv2
    import numpy as np

    tpl_img = _load_image(template_or_path)
    tgt_img = _load_image(target_or_path)
    if tpl_img.width > tgt_img.width or tpl_img.height > tgt_img.height:
        return {'found': False, 'score': 0.0, 'center': None, 'bbox': None}

    tpl_bgr = cv2.cvtColor(np.array(tpl_img), cv2.COLOR_RGB2BGR)
    tgt_bgr = cv2.cvtColor(np.array(tgt_img), cv2.COLOR_RGB2BGR)
    if float(tpl_bgr.std(axis=(0, 1)).max()) < 1e-6:
        # TM_CCOEFF_NORMED subtracts per-channel means and degenerates on spatially flat templates.
        res = cv2.matchTemplate(tgt_bgr, tpl_bgr, cv2.TM_SQDIFF_NORMED)
        min_val, _, min_loc, _ = cv2.minMaxLoc(res)
        score = round(max(0.0, 1.0 - float(min_val)), 4)
        loc = min_loc
    else:
        res = cv2.matchTemplate(tgt_bgr, tpl_bgr, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = round(float(max_val), 4)
        loc = max_loc
    found = score >= float(threshold)
    x1, y1 = int(loc[0]), int(loc[1])
    x2, y2 = x1 + tpl_img.width, y1 + tpl_img.height
    return {
        'found': found,
        'score': score,
        'center': ((x1 + x2) // 2, (y1 + y2) // 2) if found else None,
        'bbox': (x1, y1, x2, y2) if found else None,
    }
