"""Read credentials only at transport/discovery boundaries; never retain in snapshots."""
from pathlib import Path
import re

from nova.core.errors import ModelError

from .schema import ModelConfigError, read_layer

# Printable ASCII without whitespace; catches hidden zero-width spaces, smart quotes,
# and non-Latin-1 copy-paste artifacts before HTTP header encoding fails opaquely.
_VALID_API_KEY = re.compile(r'^[\x21-\x7E]+$')


def read_credential(config, *, channel_id=None, vault=None):
    location = getattr(config, 'credential_file', None)
    if location:
        selected = channel_id or getattr(config, 'credential_channel', None) or getattr(config, 'channel_id', None)
        try:
            data = read_layer(Path(location), {'channels'})
            value = data['channels'][selected]['api_key']
        except (KeyError, TypeError, OSError, ModelConfigError):
            raise ModelError(
                f'Cannot read channel credential from {location}; check channels.toml',
                category='authentication') from None
        if type(value) is not str or not value.strip():
            raise ModelError(
                f'Channel {selected} has no credential; fill api_key in {location}',
                category='authentication')
        cleaned = value.strip()
        if cleaned.startswith('credential://'):
            from nova.credential_vault import VaultError, parse_credential_ref, resolve_vault_for_config
            if not parse_credential_ref(cleaned):
                raise ModelError(
                    f'Channel {selected} credential reference is invalid; check api_key in {location}',
                    category='authentication')
            try:
                resolved_vault = resolve_vault_for_config(
                    Path(location),
                    vault=vault if vault is not None else getattr(config, 'credential_vault', None),
                )
                secret = resolved_vault._channel_secret(cleaned, channel_id=str(selected or ''))
            except VaultError as exc:
                raise ModelError(
                    f'Channel {selected} vault credential unavailable ({exc.code}): {exc}',
                    category='authentication') from None
            cleaned = secret.strip() if isinstance(secret, str) else ''
            if not cleaned or not _VALID_API_KEY.fullmatch(cleaned):
                raise ModelError(
                    f'Channel {selected} vault credential contains invalid characters; check Desktop Credentials',
                    category='authentication')
            return cleaned
        if not _VALID_API_KEY.fullmatch(cleaned):
            raise ModelError(
                f'Channel {selected} credential contains invalid characters; check api_key in {location}',
                category='authentication')
        return cleaned
    raise ModelError('A channels.toml credential reference is required',
                     category='authentication')


def resolve_channel_secret_value(raw_value, *, config_path, channel_id='', vault=None):
    """Resolve a raw or credential:// channel api_key value and validate header-safe ASCII."""
    cleaned = raw_value.strip() if isinstance(raw_value, str) else ''
    if cleaned.startswith('credential://'):
        from nova.credential_vault import VaultError, parse_credential_ref, resolve_vault_for_config
        if not parse_credential_ref(cleaned):
            raise VaultError('凭证引用格式应为 credential://服务代号/字段代号', code='invalid_ref')
        resolved_vault = resolve_vault_for_config(Path(config_path), vault=vault)
        secret = resolved_vault._channel_secret(cleaned, channel_id=str(channel_id or ''))
        cleaned = secret.strip() if isinstance(secret, str) else ''
    if not cleaned or not _VALID_API_KEY.fullmatch(cleaned):
        raise ValueError('invalid_api_key')
    return cleaned
