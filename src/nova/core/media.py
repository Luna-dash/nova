"""Protocol-neutral attachment ownership and textual index representation."""


def index_text(ref):
    name = str(ref.get('name', 'image' if ref.get('kind', 'image') == 'image' else 'document')).replace('\n', ' ').replace('\r', ' ')
    reason = 'file' if ref.get('projection') == 'file' else ref.get('reason', 'index')
    display_path = ref.get('source_path') or ref.get('path')
    fallback = f"; file_path={display_path!r}" if display_path else ''
    modified = '; modified_since_attach=true' if ref.get('modified_since_attach') else ''
    if ref.get('kind') in ('document', 'file'):
        details = []
        summary = str(ref['summary']) if ref.get('summary') else ''
        if summary:
            details.append(summary)
        byte_count = ref.get('byte_count')
        if isinstance(byte_count, int) and byte_count >= 0 and not any(u in summary for u in (' B', ' KB', ' MB')):
            details.append(f'{byte_count} bytes')
        detail_part = f"; {', '.join(details)}" if details else ''
        hint = (f"; hint=call export_attachment(artifact_id={ref['artifact_id']!r}) for local file_path"
                if ref.get('kind') == 'file' and not display_path else '')
        return (f"[file:{ref['artifact_id']}] name={name}; "
                f"{ref.get('media_type', 'unknown')}{detail_part}; "
                f"projection={reason}{fallback}{modified}{hint}")
    dims = f"{ref.get('width', '?')}x{ref.get('height', '?')}"
    if ref.get('projection') == 'image':
        ow, oh = ref.get('width'), ref.get('height')
        pw, ph = ref.get('projected_width'), ref.get('projected_height')
        if (isinstance(ow, int) and isinstance(oh, int) and ow > 0 and oh > 0
                and isinstance(pw, int) and isinstance(ph, int) and pw > 0 and ph > 0
                and (pw, ph) != (ow, oh)):
            sx, sy = ow / pw, oh / ph
            if abs(sx - sy) <= 0.02:
                dims += f"; displayed={pw}x{ph} (multiply coordinates by {sx:.2f} for original)"
            else:
                dims += f"; displayed={pw}x{ph} (multiply x by {sx:.2f}, y by {sy:.2f} for original)"
    return (f"[image:{ref['artifact_id']}] name={name}; "
            f"{ref.get('media_type', 'unknown')}; {dims}; "
            f"projection={reason}{fallback}{modified}")



def attachment_containers(message):
    """Yield mutable attachment owners before and after tool-result encoding.

    Encoded tool results retain their call id and attachments in request-local
    metadata; planning, materialization and wire conversion must share that owner.
    Never parse encoded text or move image bytes into its JSON payload.
    """
    content = message.get('content')
    if isinstance(content, dict):
        yield content
        if isinstance(content.get('result'), dict):
            yield content['result']
    elif message.get('role') == 'tool' and isinstance(content, str):
        metadata = message.get('_nova_prepared_tool_result')
        if isinstance(metadata, dict):
            yield metadata
