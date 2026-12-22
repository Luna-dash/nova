"""Anchored public model names; unknown route namespaces remain opaque."""
_VENDOR_NAMESPACES = {
    'deepseek': 'deepseek', 'qwen': 'qwen', 'z-ai': 'glm',
    'zhipu': 'glm', 'moonshotai': 'kimi', 'google': 'gemini',
    'anthropic': 'claude', 'openai': 'openai',
}


def public_model(model_id):
    name = model_id.lower()
    namespace, sep, leaf = name.partition('/')
    if sep:
        vendor = _VENDOR_NAMESPACES.get(namespace)
        if vendor is None:
            return ''
        name = leaf
        if vendor != 'openai' and not name.startswith(vendor):
            return ''
    return name
