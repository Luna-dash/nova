"""Shared projected-attachment to OpenAI wire conversion."""
from copy import deepcopy
import json

from nova.core.media import attachment_containers, index_text
from nova.model.transport import sanitize_surrogates


def without_attachments(content):
    if not isinstance(content, dict):
        return content
    payload = deepcopy(content)
    payload.pop('attachments', None)
    if isinstance(payload.get('result'), dict):
        payload['result'].pop('attachments', None)
    return payload


def attachment_refs(content):
    if not isinstance(content, dict):
        return []
    refs = list(content.get('attachments', ()))
    if isinstance(content.get('result'), dict):
        refs.extend(content['result'].get('attachments', ()))
    return refs


def split_content(content):
    """Return JSON-safe text and attachments without inventing semantics elsewhere."""
    if not isinstance(content, dict):
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        return sanitize_surrogates(text), []
    payload = without_attachments(content)
    refs = attachment_refs(content)
    text = payload.get('text') if 'text' in payload else json.dumps(payload, ensure_ascii=False)
    return sanitize_surrogates(text) if isinstance(text, str) else text, refs


def parts_for(protocol, text, refs):
    """Only explicit user/result attachment slots can become image parts."""
    text_type = 'text' if protocol == 'chat' else 'input_text'
    parts = [{'type': text_type, 'text': sanitize_surrogates(text)}] if text else []
    for ref in refs:
        if ref.get('projection') == 'image' and ref.get('data'):
            url = f"data:{ref['media_type']};base64,{ref['data']}"
            if protocol == 'chat':
                parts.append({'type': 'image_url', 'image_url': {
                    'url': url, 'detail': ref.get('detail', 'auto')}})
            else:
                parts.append({'type': 'input_image', 'image_url': url,
                              'detail': ref.get('detail', 'auto')})
            if ref.get('artifact_id'):
                parts.append({'type': text_type, 'text': sanitize_surrogates(index_text(ref))})
        elif ref.get('projection') in ('document', 'document_map') and isinstance(ref.get('text'), str):
            parts.append({'type': text_type, 'text': sanitize_surrogates(ref['text'])})
        else:
            parts.append({'type': text_type, 'text': sanitize_surrogates(index_text(ref))})
    return parts


def split_tool_refs(refs):
    """Separate materialized images from text-inline refs for OpenAI tool-result projection."""
    images = []
    notes = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        if ref.get('projection') == 'image' and ref.get('data'):
            images.append(ref)
        elif ref.get('projection') in ('document', 'document_map') and isinstance(ref.get('text'), str):
            notes.append(sanitize_surrogates(ref['text']))
        else:
            notes.append(sanitize_surrogates(index_text(ref)))
    return images, notes


def has_images(messages):
    return any(ref.get('projection') == 'image' and ref.get('data')
               for message in messages for container in attachment_containers(message)
               for ref in container.get('attachments', ()))
