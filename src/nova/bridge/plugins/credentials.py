"""NOVA Bridge v2 plugin: encrypted credential vault (strictly desktop-only)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nova.bridge.errors import CREDENTIALS_ERROR, CREDENTIALS_MIGRATE_FAILED, NovaError, normalize_error
from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.model_config import commit_model_config_change
from nova.bridge.plugins.models import ModelsState, build_models_state
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput


@dataclass(frozen=True, slots=True)
class CredentialStatusOutput:
    initialized: bool
    locked: bool
    idle_seconds: int
    presets: list[str]
    cards: list[dict[str, Any]]
    remember_supported: bool = False
    remembered: bool = False


@dataclass(frozen=True, slots=True)
class CredentialsUnlockInput:
    password: str | None = None
    create: bool = False
    remember: bool | None = None
    idle_seconds: int | None = None
    use_remembered: bool = False


@dataclass(frozen=True, slots=True)
class CredentialsLockInput:
    forget: bool = False


@dataclass(frozen=True, slots=True)
class CredentialsConfigureInput:
    idle_seconds: int | None = None
    remember: bool | None = None


@dataclass(frozen=True, slots=True)
class CredentialsSaveInput:
    card: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CredentialsDeleteInput:
    name: str


@dataclass(frozen=True, slots=True)
class CredentialsRollbackInput:
    name: str
    field: str
    version: int


@dataclass(frozen=True, slots=True)
class CredentialsAuditInput:
    limit: int = 100
    service: str | None = None
    action: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialsAuditOutput:
    entries: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CredentialsBackupInput:
    save_local: bool = True


@dataclass(frozen=True, slots=True)
class CredentialsBackupOutput:
    filename: str
    size: int
    sha256: str
    format: str
    path: str | None = None
    content_base64: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialsMigrateChannelInput:
    channel: str
    card_name: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialsMigrateChannelOutput:
    channel: str
    reference: str
    models_state: ModelsState
    vault: CredentialStatusOutput


@dataclass(frozen=True, slots=True)
class CredentialsChangedPayload:
    initialized: bool
    locked: bool
    card_count: int = 0
    reason: str = 'updated'


def _require_vault(ctx: BridgeCallContext) -> Any:
    vault = getattr(ctx.bridge, 'credential_vault', None)
    if vault is None:
        raise NovaError(CREDENTIALS_ERROR, '凭证保险库不可用', retryable=False, details={'vault_code': 'vault_unavailable'})
    return vault


def _emit_vault_updated(ctx: BridgeCallContext, status: dict[str, Any], reason: str) -> None:
    ctx.emit_event(
        'credentials',
        'updated',
        {
            'initialized': bool(status.get('initialized', False)),
            'locked': bool(status.get('locked', True)),
            'card_count': len(status.get('cards') or ()),
            'reason': reason,
        },
    )


async def _handle_status(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return _require_vault(ctx).status()


async def _handle_unlock(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    status = vault.unlock(
        args.get('password'),
        create=args.get('create') is True,
        remember=args.get('remember') if 'remember' in args else None,
        idle_seconds=args.get('idle_seconds') if 'idle_seconds' in args else None,
        use_remembered=args.get('use_remembered') is True,
    )
    _emit_vault_updated(ctx, status, 'unlock')
    return status


async def _handle_lock(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    vault.lock(forget=args.get('forget') is True)
    status = vault.status()
    _emit_vault_updated(ctx, status, 'lock')
    return status


async def _handle_configure(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    status = vault.configure(
        idle_seconds=args.get('idle_seconds') if 'idle_seconds' in args else None,
        remember=args.get('remember') if 'remember' in args else None,
    )
    _emit_vault_updated(ctx, status, 'configure')
    return status


async def _handle_save(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    status = vault.save(args['card'])
    _emit_vault_updated(ctx, status, 'save')
    return status


async def _handle_delete(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    status = vault.delete(args['name'])
    _emit_vault_updated(ctx, status, 'delete')
    return status


async def _handle_rollback(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    status = vault.rollback_field(args['name'], args['field'], args['version'])
    _emit_vault_updated(ctx, status, 'rollback')
    return status


async def _handle_audit(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    return {
        'entries': vault.audit_log(
            limit=int(args.get('limit', 100)),
            service=args.get('service'),
            action=args.get('action'),
        )
    }


async def _handle_backup(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    vault = _require_vault(ctx)
    return vault.export_backup(save_local=args.get('save_local', True) is True)


async def _handle_migrate_channel(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.schema import ModelConfigError
    from nova.model.settings import migrate_channel_credential_to_vault

    vault = _require_vault(ctx)
    try:
        migrated = migrate_channel_credential_to_vault(
            ctx.args.config_dir,
            args['channel'],
            vault,
            card_name=args.get('card_name'),
        )
    except ModelConfigError as exc:
        raise NovaError(
            CREDENTIALS_MIGRATE_FAILED,
            str(exc),
            retryable=False,
            details={'vault_code': 'channel_migrate_failed'},
        ) from None
    except Exception as exc:
        raise normalize_error(exc) from None

    new_rev = migrated['config']['revision']
    await commit_model_config_change(
        ctx.host,
        revision=new_rev,
        reason='migrate_channel',
        sync_idle_sessions=False,
        emit_runtime=False,
    )
    models_state = build_models_state(ctx.bridge)
    _emit_vault_updated(ctx, migrated['vault'], 'migrate_channel')
    return {
        'channel': migrated['channel'],
        'reference': migrated['reference'],
        'models_state': models_state,
        'vault': migrated['vault'],
    }


def build_credentials_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='credentials',
        ops=(
            OpSpec(
                name='credentials.status',
                handler=_handle_status,
                input_schema=EmptyInput,
                output_schema=CredentialStatusOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='credentials.unlock',
                handler=_handle_unlock,
                input_schema=CredentialsUnlockInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.lock',
                handler=_handle_lock,
                input_schema=CredentialsLockInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.configure',
                handler=_handle_configure,
                input_schema=CredentialsConfigureInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.save',
                handler=_handle_save,
                input_schema=CredentialsSaveInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.delete',
                handler=_handle_delete,
                input_schema=CredentialsDeleteInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.rollback',
                handler=_handle_rollback,
                input_schema=CredentialsRollbackInput,
                output_schema=CredentialStatusOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials',),
            ),
            OpSpec(
                name='credentials.audit',
                handler=_handle_audit,
                input_schema=CredentialsAuditInput,
                output_schema=CredentialsAuditOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='credentials.backup',
                handler=_handle_backup,
                input_schema=CredentialsBackupInput,
                output_schema=CredentialsBackupOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
            ),
            OpSpec(
                name='credentials.migrate_channel',
                handler=_handle_migrate_channel,
                input_schema=CredentialsMigrateChannelInput,
                output_schema=CredentialsMigrateChannelOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('credentials', 'models'),
            ),
        ),
        topics=(
            TopicSpec(
                pattern='credentials',
                payload_schema=CredentialsChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )


def register_credentials_legacy_compat(table: LegacyCompatTable) -> None:
    """Delegate legacy flat credentials_* ops through v2 credentials.* OpSpecs."""

    async def _legacy_unlock(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {
            'create': req.get('create') is True,
            'use_remembered': req.get('use_remembered') is True,
        }
        if 'password' in req and req['password'] is not None:
            payload['password'] = req['password']
        if 'remember' in req:
            payload['remember'] = req['remember']
        if 'idle_seconds' in req:
            payload['idle_seconds'] = req['idle_seconds']
        return True, await runtime.call('credentials.unlock', payload)

    async def _legacy_lock(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('credentials.lock', {'forget': req.get('forget') is True})

    async def _legacy_configure(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {}
        if 'idle_seconds' in req:
            payload['idle_seconds'] = req['idle_seconds']
        if 'remember' in req:
            payload['remember'] = req['remember']
        return True, await runtime.call('credentials.configure', payload)

    async def _legacy_save(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('credentials.save', {'card': req.get('card')})

    async def _legacy_rollback(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'credentials.rollback',
            {'name': req.get('name'), 'field': req.get('field'), 'version': req.get('version')},
        )

    async def _legacy_audit(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'limit': req.get('limit', 100)}
        if req.get('service') is not None:
            payload['service'] = req['service']
        if req.get('action') is not None:
            payload['action'] = req['action']
        return True, await runtime.call('credentials.audit', payload)

    async def _legacy_backup(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('credentials.backup', {'save_local': req.get('save_local', True) is True})

    async def _legacy_migrate(runtime: Any, request: dict[str, Any]) -> tuple[bool, Any]:
        from nova.model.settings import read_config

        args: dict[str, Any] = {'channel': request.get('channel')}
        if request.get('card_name') is not None:
            args['card_name'] = request['card_name']
        res = await runtime.call('credentials.migrate_channel', args)
        return True, {
            'channel': res['channel'],
            'reference': res['reference'],
            'config': read_config(runtime.bridge.args.config_dir),
            'vault': res['vault'],
        }

    table.register('credentials_unlock', _legacy_unlock)
    table.register('credentials_lock', _legacy_lock)
    table.register('credentials_configure', _legacy_configure)
    table.register('credentials_save', _legacy_save)
    table.register('credentials_rollback', _legacy_rollback)
    table.register('credentials_audit', _legacy_audit)
    table.register('credentials_backup', _legacy_backup)
    table.register('credentials_migrate_channel', _legacy_migrate)
