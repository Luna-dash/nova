"""Request-local attachment selection and verified image materialization."""
import base64
from copy import deepcopy
from dataclasses import dataclass
import io
import json

from nova.attachment_docs import (
    DEFAULT_INLINE_EXCERPT_CHARS,
    MAX_MESSAGE_INLINE_DOC_CHARS,
    SMALL_DOCUMENT_INLINE_CHARS,
    extract_document_map,
    extract_document_text,
    format_document_map,
    format_document_projection,
)
from nova.core.types import BudgetExceeded
from nova.context.contracts import CharacterMeter, count_prepared
from nova.core.media import attachment_containers, index_text  # noqa: F401  (compat re-export)

DOCUMENT_MAP_COST = 360
MAX_PROJECTION_IMAGE_EDGE = 1568
MAX_PROJECTION_IMAGE_BYTES = 3_670_016  # 3.5 MiB raw (~4.9 MiB base64)
_PNG_PROJECTION_SOFT_LIMIT = 1_572_864  # Keep crisp PNG when resized output is <= 1.5 MiB


def image_cost(metadata, detail='auto'):
    """Dimension-aware cross-provider token estimate for a projected image."""
    if detail == 'low':
        return 256
    if isinstance(metadata, dict):
        width = metadata.get('width')
        height = metadata.get('height')
        if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
            long_edge = max(width, height)
            if long_edge > MAX_PROJECTION_IMAGE_EDGE:
                scale = MAX_PROJECTION_IMAGE_EDGE / long_edge
                width = max(1, round(width * scale))
                height = max(1, round(height * scale))
            return max(1200, (width * height + 749) // 750)
    return 1200


def _prepare_image_for_projection(data: bytes, media_type: str, *, width=None, height=None,
                                  modified: bool = False) -> tuple[bytes, str, int | None, int | None]:
    """Resize/re-encode oversized images in memory only; never touches disk originals.

    Returns ``(bytes, media_type, projected_width, projected_height)`` where the last two
    elements are populated only when pixel dimensions changed.
    """
    if (not modified and len(data) <= MAX_PROJECTION_IMAGE_BYTES
            and isinstance(width, int) and isinstance(height, int)
            and 0 < width <= MAX_PROJECTION_IMAGE_EDGE
            and 0 < height <= MAX_PROJECTION_IMAGE_EDGE):
        return data, media_type, None, None
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return data, media_type, None, None
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if getattr(opened, 'is_animated', False) and getattr(opened, 'n_frames', 1) > 1:
                opened.seek(0)
            orig_w, orig_h = opened.size
            if (max(orig_w, orig_h) <= MAX_PROJECTION_IMAGE_EDGE
                    and len(data) <= MAX_PROJECTION_IMAGE_BYTES):
                return data, media_type, None, None
            img = ImageOps.exif_transpose(opened)
            w, h = img.size
            resized = False
            if max(w, h) > MAX_PROJECTION_IMAGE_EDGE:
                scale = MAX_PROJECTION_IMAGE_EDGE / max(w, h)
                img = img.resize(
                    (max(1, round(w * scale)), max(1, round(h * scale))),
                    Image.Resampling.LANCZOS,
                )
                resized = True
            elif len(data) <= MAX_PROJECTION_IMAGE_BYTES:
                return data, media_type, None, None
            if media_type == 'image/png':
                png_buf = io.BytesIO()
                img.save(png_buf, format='PNG', optimize=True)
                png_bytes = png_buf.getvalue()
                if len(png_bytes) <= min(_PNG_PROJECTION_SOFT_LIMIT, MAX_PROJECTION_IMAGE_BYTES):
                    pw, ph = img.size if resized else (None, None)
                    return png_bytes, 'image/png', pw, ph
            if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                rgba = img.convert('RGBA')
                bg = Image.new('RGB', rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.getchannel('A'))
                rgb = bg
            elif img.mode != 'RGB':
                rgb = img.convert('RGB')
            else:
                rgb = img
            best = None
            for quality in (85, 75, 62, 50):
                buf = io.BytesIO()
                rgb.save(buf, format='JPEG', quality=quality, optimize=True)
                candidate = buf.getvalue()
                best = candidate
                if len(candidate) <= MAX_PROJECTION_IMAGE_BYTES:
                    pw, ph = rgb.size if resized else (None, None)
                    return candidate, 'image/jpeg', pw, ph
            for _ in range(2):
                nw = max(1, round(rgb.width * 0.75))
                nh = max(1, round(rgb.height * 0.75))
                rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                resized = True
                buf = io.BytesIO()
                rgb.save(buf, format='JPEG', quality=70, optimize=True)
                candidate = buf.getvalue()
                best = candidate
                if len(candidate) <= MAX_PROJECTION_IMAGE_BYTES:
                    return candidate, 'image/jpeg', rgb.width, rgb.height
            if best is not None:
                pw, ph = rgb.size if resized else (None, None)
                return best, 'image/jpeg', pw, ph
            return data, media_type, None, None
    except Exception:
        return data, media_type, None, None


def _is_small_document(metadata, *, limit=SMALL_DOCUMENT_INLINE_CHARS):
    """Return True when a document fits full inline projection without truncation."""
    total = metadata.get('total_chars')
    if isinstance(total, int) and total >= 0:
        return total <= limit
    fmt = metadata.get('format')
    byte_count = int(metadata.get('byte_count') or 0)
    if fmt == 'pdf':
        pages = metadata.get('pages')
        return isinstance(pages, int) and 0 < pages <= 2 and byte_count <= limit
    if fmt == 'xlsx':
        return (metadata.get('sheet_count') or 0) == 1 and byte_count <= limit
    return byte_count <= limit


def document_cost(metadata, *, max_chars=DEFAULT_INLINE_EXCERPT_CHARS, map_only=False):
    """Conservative token estimate for an inline projected document excerpt or map."""
    if map_only:
        return DOCUMENT_MAP_COST
    total = metadata.get('total_chars')
    if isinstance(total, int) and total >= 0:
        chars = min(total, max_chars)
    else:
        chars = min(max(0, int(metadata.get('byte_count') or 0)), max_chars)
    return max(120, int(chars / 3.2) + 80)


def latest_attachment_ids(messages):
    """Return the last attachment group still awaiting a valid model response."""
    latest = ()
    for message in messages:
        for container in attachment_containers(message):
            refs = container.get('attachments')
            if refs:
                pending = tuple(dict.fromkeys(ref['artifact_id'] for ref in refs
                                              if not ref.get('accepted')))
                if pending:
                    latest = pending
    return latest




@dataclass(frozen=True)
class ProjectionPlan:
    messages: tuple
    estimate: int
    sent: tuple
    protected: tuple
    evicted: tuple
    attachment_ids: tuple
    policy: dict
    has_attachments: bool

    def summary(self):
        return {'estimate': self.estimate, 'sent_attachment_ids': list(self.sent),
                'sent_image_refs': [ref['ref_id'] for message in self.messages
                                    for container in attachment_containers(message)
                                    for ref in container.get('attachments', ())
                                    if ref.get('ref_id') and not ref.get('accepted')
                                    and ref['artifact_id'] in self.sent],
                'protected_attachment_ids': list(self.protected),
                'evicted_attachments': deepcopy(list(self.evicted)),
                'attachment_ids': list(self.attachment_ids),
                'has_attachments': self.has_attachments,
                'vision': self.policy.get('vision', False),
                'policy_fingerprint': json.dumps(self.policy, sort_keys=True, separators=(',', ':'))}


@dataclass
class _Slot:
    container: dict
    position: int
    recency: int
    message_index: int
    call_id: str
    current_run: bool = False

    @property
    def ref(self):
        return self.container['attachments'][self.position]

    @property
    def ident(self):
        return self.ref['artifact_id']


class MediaProjector:
    """One plan is shared by budgeting, audit, and protocol adapters.

    Persistent messages are never mutated. Only explicit ``attachments`` fields in
    user-like content or tool ``result`` content have attachment semantics.
    """
    def __init__(self, attachments, *, meter=None):
        self.attachments = attachments
        self.meter = meter or CharacterMeter()

    def estimate_overhead(self, messages, policy, *, session):
        """Fast metadata-only token overhead estimate for pending attachments (no file IO)."""
        vision = bool(policy.get('vision', False)) if isinstance(policy, dict) else False
        detail = policy.get('image_detail', 'auto') if isinstance(policy, dict) else 'auto'
        seen_active = {}
        for message in messages:
            for container in attachment_containers(message):
                refs = container.get('attachments')
                if not isinstance(refs, list):
                    continue
                for ref in refs:
                    ident = ref.get('artifact_id') if isinstance(ref, dict) else None
                    if not isinstance(ident, str):
                        continue
                    if not ref.get('accepted') or ref.get('current_run'):
                        seen_active[ident] = ref
        if not seen_active:
            return 0
        total = 0
        inline_chars_used = 0
        for ident, ref in seen_active.items():
            try:
                info = self.attachments.reference(session, ident)
            except Exception:
                continue
            kind = info.get('kind', 'image')
            if kind == 'file':
                continue
            if kind == 'document':
                if _is_small_document(info):
                    est_chars = (info['total_chars'] if isinstance(info.get('total_chars'), int)
                                 else min(int(info.get('byte_count') or 0), SMALL_DOCUMENT_INLINE_CHARS))
                    if inline_chars_used + est_chars <= MAX_MESSAGE_INLINE_DOC_CHARS:
                        inline_chars_used += est_chars
                        total += document_cost(info, max_chars=SMALL_DOCUMENT_INLINE_CHARS)
                        continue
                total += DOCUMENT_MAP_COST
            elif vision and not ref.get('accepted'):
                total += image_cost(info, detail)
        return total

    def plan(self, messages, policy, *, session, budget, protected=(), tools=(),
             prepared=False):
        working = deepcopy(list(messages))
        protected = frozenset(protected)
        slots = []
        recency = 0
        for mi, message in enumerate(working):
            content = message.get('content')
            for container in attachment_containers(message):
                call_id = str(container.get('call_id') or
                              (content.get('call_id') if isinstance(content, dict) else '') or '')
                refs = container.get('attachments')
                if refs is None:
                    continue
                if not isinstance(refs, list):
                    raise ValueError('attachments must be a list')
                for position in range(len(refs)):
                    ref = refs[position]
                    slots.append(_Slot(container, position, recency, mi, call_id,
                                       current_run=bool(ref.get('current_run')) if isinstance(ref, dict) else False))
                    recency += 1

        ids = tuple(dict.fromkeys(slot.ident for slot in slots))
        metadata = {ident: self.attachments.reference(session, ident) for ident in ids}
        authorized_paths = {}
        auth_fn = getattr(self.attachments, 'authorized_path', None)
        if callable(auth_fn):
            for ident in ids:
                auth_path = auth_fn(session, ident)
                if auth_path:
                    authorized_paths[ident] = auth_path
        doc_ids = {ident for ident in ids if metadata[ident].get('kind') == 'document'}
        file_ids = {ident for ident in ids if metadata[ident].get('kind') == 'file'}
        vision = policy.get('vision', False)
        if type(vision) is not bool:
            raise ValueError('Invalid vision policy')
        # Images consume per-step to avoid resending base64 pixels; documents and
        # pass-through files stay stable throughout their originating Run (cache-safe)
        # and reversibly collapse to indexes on subsequent runs.
        latest = {}
        for slot in slots:
            is_non_image = slot.ident in doc_ids or slot.ident in file_ids
            if not slot.ref.get('accepted') or (is_non_image and slot.current_run):
                latest[slot.ident] = slot.recency
        sent = {ident for ident in latest if ident in doc_ids or ident in file_ids or vision}
        reasons = {}
        for ident in ids:
            if ident not in doc_ids and ident not in file_ids and not vision:
                reasons[ident] = 'direct_image_input_disabled'
            else:
                reasons[ident] = 'protected' if ident in protected else 'selected'

        # Partition active documents chronologically into small full-inline vs large structured map.
        inline_doc_ids = set()
        map_doc_ids = set()
        inline_chars_used = 0
        for slot in slots:
            ident = slot.ident
            if ident not in doc_ids or ident not in sent or latest.get(ident) != slot.recency:
                continue
            info = metadata[ident]
            if _is_small_document(info):
                est_chars = (info['total_chars'] if isinstance(info.get('total_chars'), int)
                             else min(int(info.get('byte_count') or 0), SMALL_DOCUMENT_INLINE_CHARS))
                if inline_chars_used + est_chars <= MAX_MESSAGE_INLINE_DOC_CHARS:
                    inline_doc_ids.add(ident)
                    inline_chars_used += est_chars
                    continue
            map_doc_ids.add(ident)

        paths = {}
        if not vision:
            for ident in ids:
                if ident not in doc_ids and ident not in file_ids and ident not in authorized_paths:
                    paths[ident] = self.attachments.file_reference(session, ident)
        max_auto_stage = getattr(self.attachments, 'max_bytes', 20 * 1024 * 1024)
        for ident in file_ids:
            if ident in sent and ident not in authorized_paths:
                if (metadata[ident].get('byte_count') or 0) <= max_auto_stage:
                    paths[ident] = self.attachments.file_reference(session, ident)

        def render():
            for slot in slots:
                ident = slot.ident
                info = metadata[ident]
                is_doc = ident in doc_ids
                is_file = ident in file_ids
                projected = {'artifact_id': ident, 'name': info['name'],
                             'media_type': info['media_type'],
                             'width': info['width'], 'height': info['height']}
                if is_doc or is_file:
                    projected.update(kind='document' if is_doc else 'file', format=info.get('format'),
                                     byte_count=info.get('byte_count'))
                    if info.get('summary'):
                        projected['summary'] = info['summary']
                if ident in authorized_paths:
                    projected['source_path'] = authorized_paths[ident]
                for key in ('ref_id', 'accepted'):
                    if key in slot.ref:
                        projected[key] = slot.ref[key]
                is_active = (
                    (not slot.ref.get('accepted') or ((is_doc or is_file) and slot.current_run))
                    and ident in sent
                    and latest.get(ident) == slot.recency
                )
                if is_active:
                    if is_doc:
                        projected.update(
                            projection='document' if ident in inline_doc_ids else 'document_map',
                            reason=reasons[ident],
                        )
                    elif is_file:
                        projected.update(projection='file', reason=reasons[ident])
                        if ident in paths:
                            projected['path'] = paths[ident]
                    else:
                        projected.update(projection='image', reason=reasons[ident],
                                         detail=policy.get('image_detail', 'auto'))
                elif slot.ref.get('accepted'):
                    projected.update(projection='index', reason='accepted')
                else:
                    reason = 'duplicate' if ident in sent else reasons[ident]
                    projected.update(projection='index', reason=reason)
                    if ident in paths:
                        projected['path'] = paths[ident]
                slot.container['attachments'][slot.position] = projected

        def estimate():
            render()
            count = (count_prepared(self.meter, working, tools) if prepared
                     else self.meter.count(working, tools))
            return (count
                    + sum(document_cost(metadata[i], max_chars=SMALL_DOCUMENT_INLINE_CHARS) if i in inline_doc_ids
                          else (DOCUMENT_MAP_COST if i in map_doc_ids
                                else (0 if i in file_ids
                                      else image_cost(metadata[i], policy.get('image_detail', 'auto'))))
                          for i in sent))

        current = estimate()
        evicted = []
        # Recent references are retained longest. A duplicate's latest position is
        # the only materialized attachment; all other positions remain stable indexes.
        for slot in sorted(slots, key=lambda item: item.recency):
            if current <= budget:
                break
            ident = slot.ident
            if ident not in sent or ident in protected or ident in file_ids or latest.get(ident) != slot.recency:
                continue
            sent.remove(ident)
            inline_doc_ids.discard(ident)
            map_doc_ids.discard(ident)
            reasons[ident] = 'budget'
            if ident in doc_ids and ident not in paths and ident not in authorized_paths:
                paths[ident] = self.attachments.file_reference(session, ident)
            evicted.append({'artifact_id': ident, 'reason': 'budget',
                            'message_index': slot.message_index, 'call_id': slot.call_id})
            current = estimate()
        # Before failing on protected small documents under tight budget, degrade them to compact maps.
        if current > budget and inline_doc_ids:
            for slot in sorted(slots, key=lambda item: item.recency):
                if current <= budget:
                    break
                ident = slot.ident
                if ident in inline_doc_ids and latest.get(ident) == slot.recency:
                    inline_doc_ids.remove(ident)
                    map_doc_ids.add(ident)
                    current = estimate()
        if current > budget:
            blocking = sorted(sent & protected)
            raise BudgetExceeded(json.dumps({'reason': 'media_budget_exceeded',
                                             'estimate': current, 'budget': budget,
                                             'protected_attachment_ids': blocking}, separators=(',', ':')))
        render()
        return ProjectionPlan(tuple(working), current,
                              tuple(i for i in ids if i in sent),
                              tuple(i for i in ids if i in protected), tuple(evicted),
                              ids, dict(policy), bool(ids))

    def materialize(self, plan, *, session):
        messages = deepcopy(list(plan.messages))
        read_fn = getattr(self.attachments, 'read_for_projection', None)
        for message in messages:
            for container in attachment_containers(message):
                for ref in container.get('attachments', ()):
                    if ref.get('path'):
                        self.attachments.export_verified(session, ref['artifact_id'])
                    projection = ref.get('projection')
                    if projection in ('document', 'document_map'):
                        if callable(read_fn):
                            record, data, modified, live_meta = read_fn(session, ref['artifact_id'])
                        else:
                            record, data = self.attachments.read_verified(session, ref['artifact_id'])
                            modified, live_meta = False, None
                        effective = live_meta if live_meta is not None else record
                        if modified:
                            ref['modified_since_attach'] = True
                            if effective.get('summary'):
                                ref['summary'] = effective['summary']
                            if isinstance(effective.get('byte_count'), int):
                                ref['byte_count'] = effective['byte_count']
                        if data is None or effective.get('kind', 'image') != 'document':
                            ref['kind'] = 'file'
                            ref['projection'] = 'file'
                            continue
                        if projection == 'document':
                            extracted = extract_document_text(
                                data, effective, max_chars=SMALL_DOCUMENT_INLINE_CHARS + 1)
                            if (not extracted.get('truncated')
                                    and not extracted.get('extraction_limited')
                                    and extracted.get('returned_chars', 0) <= SMALL_DOCUMENT_INLINE_CHARS):
                                ref['text'] = format_document_projection(ref, extracted)
                            else:
                                doc_map = extract_document_map(data, effective)
                                if extracted.get('warnings') and not doc_map.get('warnings'):
                                    doc_map['warnings'] = list(extracted['warnings'])
                                ref['projection'] = 'document_map'
                                ref['text'] = format_document_map(ref, doc_map)
                        else:
                            doc_map = extract_document_map(data, effective)
                            ref['text'] = format_document_map(ref, doc_map)
                        continue
                    if projection != 'image':
                        continue
                    if callable(read_fn):
                        record, data, modified, live_meta = read_fn(session, ref['artifact_id'])
                    else:
                        record, data = self.attachments.read_verified(session, ref['artifact_id'])
                        modified, live_meta = False, None
                    effective = live_meta if live_meta is not None else record
                    if modified:
                        ref['modified_since_attach'] = True
                    if data is None or effective.get('kind', 'image') != 'image':
                        ref['kind'] = 'file'
                        ref['projection'] = 'file'
                        continue
                    proj_data, proj_media_type, proj_w, proj_h = _prepare_image_for_projection(
                        data, effective['media_type'],
                        width=effective.get('width'), height=effective.get('height'),
                        modified=modified,
                    )
                    ref.update(data=base64.b64encode(proj_data).decode('ascii'),
                               media_type=proj_media_type)
                    if proj_w and proj_h:
                        ref['projected_width'] = proj_w
                        ref['projected_height'] = proj_h
        return tuple(messages)

    async def materialize_async(self, plan, *, session):
        """Async materialization keeping SQLite access on the loop thread and disk/parsing in a worker thread."""
        import asyncio
        if not callable(getattr(self.attachments, 'read_for_projection_io', None)):
            return self.materialize(plan, session=session)
        messages = deepcopy(list(plan.messages))
        work_items = []
        exports = []
        for message in messages:
            for container in attachment_containers(message):
                for ref in container.get('attachments', ()):
                    ident = ref['artifact_id']
                    if ref.get('path'):
                        record = self.attachments.store.attachment(session, ident)
                        if record is None:
                            from nova.attachments import AttachmentError
                            raise AttachmentError('unknown_attachment')
                        target = self.attachments.file_reference(session, ident)
                        exports.append((ident, record, target))
                    projection = ref.get('projection')
                    if projection in ('document', 'document_map', 'image'):
                        record = self.attachments.store.attachment(session, ident)
                        if record is None:
                            from nova.attachments import AttachmentError
                            raise AttachmentError('unknown_attachment')
                        auth_path = self.attachments.authorized_source_path(session, record)
                        work_items.append((ref, projection, record, auth_path))

        if not exports and not work_items:
            return tuple(messages)

        def _do_io():
            import os
            from pathlib import Path
            for _ident, record, target in exports:
                _, actual_size, digest = self.attachments._verify_file_io(record)
                if actual_size != record['byte_count'] or digest != record['sha256']:
                    from nova.attachments import AttachmentError
                    raise AttachmentError(
                        'attachment_size_changed' if actual_size != record['byte_count']
                        else 'attachment_hash_changed'
                    )
                src_file = (Path(os.path.abspath(record['source_path'])) if record.get('source_path')
                            else self.attachments._stored_path(record))
                self.attachments._copy_verified_io(src_file, target, record)
            for ref, projection, record, auth_path in work_items:
                data, modified, live_meta = self.attachments.read_for_projection_io(record, auth_path)
                effective = live_meta if live_meta is not None else record
                if modified:
                    ref['modified_since_attach'] = True
                    if projection in ('document', 'document_map'):
                        if effective.get('summary'):
                            ref['summary'] = effective['summary']
                        if isinstance(effective.get('byte_count'), int):
                            ref['byte_count'] = effective['byte_count']
                if projection in ('document', 'document_map'):
                    if data is None or effective.get('kind', 'image') != 'document':
                        ref['kind'] = 'file'
                        ref['projection'] = 'file'
                        continue
                    if projection == 'document':
                        extracted = extract_document_text(
                            data, effective, max_chars=SMALL_DOCUMENT_INLINE_CHARS + 1)
                        if (not extracted.get('truncated')
                                and not extracted.get('extraction_limited')
                                and extracted.get('returned_chars', 0) <= SMALL_DOCUMENT_INLINE_CHARS):
                            ref['text'] = format_document_projection(ref, extracted)
                        else:
                            doc_map = extract_document_map(data, effective)
                            if extracted.get('warnings') and not doc_map.get('warnings'):
                                doc_map['warnings'] = list(extracted['warnings'])
                            ref['projection'] = 'document_map'
                            ref['text'] = format_document_map(ref, doc_map)
                    else:
                        doc_map = extract_document_map(data, effective)
                        ref['text'] = format_document_map(ref, doc_map)
                else:
                    if data is None or effective.get('kind', 'image') != 'image':
                        ref['kind'] = 'file'
                        ref['projection'] = 'file'
                        continue
                    proj_data, proj_media_type, proj_w, proj_h = _prepare_image_for_projection(
                        data, effective['media_type'],
                        width=effective.get('width'), height=effective.get('height'),
                        modified=modified,
                    )
                    ref.update(data=base64.b64encode(proj_data).decode('ascii'),
                               media_type=proj_media_type)
                    if proj_w and proj_h:
                        ref['projected_width'] = proj_w
                        ref['projected_height'] = proj_h

        await asyncio.to_thread(_do_io)
        # Re-validate target path bindings after export against symlinks/reparse points on the loop thread.
        for ident, _record, _target in exports:
            self.attachments.file_reference(session, ident)
        return tuple(messages)
