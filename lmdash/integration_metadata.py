"""Shared, read-only integration contracts. No service discovery or control."""

from .endpoints import ListenerKind, LoopbackEndpoint, ProbeReason, ProbeState, probe_metadata
from .settings import PublicService

PRIVATE_SOCKET_ID = 'private_socket'
_NAMES = {
    "parakeet": ("Parakeet", "STT"),
    "kokoro": ("Kokoro", "TTS"),
    "comfyui": ("ComfyUI", "Image"),
}


def _row(service_id, state, label, detail, actions=()):
    name, kind = ('Private on-demand service', 'Service') if service_id == PRIVATE_SOCKET_ID else _NAMES[service_id]
    return {
        "id": service_id,
        "name": name,
        "kind": kind,
        "state": state,
        "label": label,
        "detail": detail,
        "actions": list(actions),
    }


def integration_issue(service: PublicService, port: int, reason: str, *, mode='not_connected') -> dict:
    state, label, detail = {
        'port_conflicts_with_config': ('conflict', 'Port reserved', 'This port is reserved for another local service.'),
        'config_busy': ('conflict', 'Local operation in progress', 'Refresh status and try again after it finishes.'),
        'not_listening': ('stopped', 'Not reachable', 'Nothing is listening on this localhost port.'),
        'unidentified_listener': ('conflict', 'Unverified listener', 'The listener could not be identified as this integration; no request was sent.'),
        'socket_activated': ('conflict', 'Socket activation', 'The endpoint may start a worker on contact; no request was sent.'),
        'wrong_api': ('unknown', 'Metadata unverified', 'The service did not return the expected read-only metadata.'),
        'timeout': ('unknown', 'Check timed out', 'The metadata check timed out.'),
        'response_too_large': ('unknown', 'Metadata unverified', 'The metadata response exceeded the check limit.'),
        'connection_failed': ('unknown', 'Not reachable', 'The localhost connection did not succeed.'),
        'endpoint_configured_not_checked': ('unknown', 'Not checked', 'This port is saved. Use Test connection to check it.'),
        'native_runtime_required': ('unknown', 'Managed service unavailable', 'Use the supported native Windows x64 dashboard.'),
        'managed_port_change': ('conflict', 'Managed configuration preserved', 'Manage this integration in the local LMDash config.toml.'),
        'legacy_integration_preserved': ('conflict', 'Existing controls preserved', 'To switch to observe-only, follow the local config.toml instructions in SETUP.md.'),
    }.get(reason, ('unknown', 'Not saved', 'The local configuration could not be verified or saved. Review it and try again.'))
    return dict(_row(service, state, label, detail), port=port, mode=mode, reason=reason)


def _comfy_stats(doc: object) -> bool:
    return isinstance(doc, dict) and isinstance(doc.get('system'), dict) and isinstance(doc.get('devices'), list)


def _metadata_text(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip()) and value.isprintable()


def _kokoro_health(doc: object) -> bool:
    return isinstance(doc, dict) and doc.get('status') == 'ok' and _metadata_text(doc.get('voice_default'), 256)


def _parakeet_health(doc: object, pids: set[int]) -> bool:
    if not isinstance(doc, dict) or doc.get('ok') is not True or not _metadata_text(doc.get('model_dir'), 4096):
        return False
    pid = doc.get('pid')
    return type(pid) is int and pid > 1 and pids == {pid}


def _probe_integration(service: PublicService, endpoint: LoopbackEndpoint, listener: ListenerKind,
                       *, pids: set[int] | None = None, connected=None) -> dict:
    port = endpoint.port
    path, valid = {
        'comfyui': ('/system_stats', _comfy_stats),
        'kokoro': ('/health', _kokoro_health),
        'parakeet': ('/health', lambda doc: _parakeet_health(doc, pids or set())),
    }[service]
    probe = probe_metadata(endpoint, listener=listener, path=path, valid=valid, connected=connected)
    if probe.state is not ProbeState.REACHABLE:
        return integration_issue(service, port, probe.reason.value)
    row = dict(_row(service, 'running', 'Running', 'Verified read-only metadata on localhost.'),
               mode='observed', port=port, reason=ProbeReason.METADATA_VERIFIED.value)
    if service == 'comfyui':
        row['url'] = f'http://127.0.0.1:{port}/'
    return row
