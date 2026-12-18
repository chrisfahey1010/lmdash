"""Explicit, observe-only access to selected loopback inference servers.

This module only inspects an explicitly selected port; it never adopts,
starts, or stops a listener.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from http.client import HTTPException, HTTPResponse
import io
import json
from pathlib import Path
import re
import socket
from time import monotonic
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Never, TypeVar, cast

if TYPE_CHECKING:
    from . import _listener_metadata


_MAX_MODELS = 128
_MAX_ID_CHARS = 256
_TIMEOUT_SECONDS = 1.0
_MAX_BODY_BYTES = 64 * 1024
_MAX_WIRE_BYTES = 80 * 1024
_PROC_LOOKUP_SECONDS = 0.5  # each procfs phase; systemd IPC has separate timeouts
_T = TypeVar('_T')


@dataclass(frozen=True, slots=True)
class LoopbackEndpoint:
    """A port on the fixed IPv4 address 127.0.0.1, not a URL."""

    port: int

    def __post_init__(self) -> None:
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise ValueError("Expected an integer loopback port from 1024 through 65535.")


class ListenerKind(StrEnum):
    """Trusted caller metadata, never input from the browser or an HTTP reply."""

    RUNNING_SERVER = "running_server"
    SOCKET_ACTIVATED = "socket_activated"
    UNIDENTIFIED = "unidentified"
    NOT_LISTENING = "not_listening"


def classify_listener(endpoint: LoopbackEndpoint, *, registered_binary: Path | None = None,
                      identify: _listener_metadata.HolderCheck | None = None) -> ListenerKind:
    """Classify a selected port from local metadata, without connecting to it.

    Only pass an absolute executable path from trusted local registration,
    never from the endpoint request. Missing evidence for any matching inode,
    visible foreign holders, or incomplete inspection fail closed. A genuinely
    absent systemd manager does not prevent identifying a foreground server.

    This is a snapshot, not authentication or ownership: procfs can hide
    other processes sharing a descriptor, and the service can change before
    a subsequent connect. Treat basename matching as a single-user heuristic.
    """
    from . import _listener_metadata

    if type(endpoint) is not LoopbackEndpoint:
        raise TypeError("Expected a validated LoopbackEndpoint.")
    try:
        inodes = _listener_metadata.listener_inodes(endpoint.port, monotonic() + _PROC_LOOKUP_SECONDS)
        if not inodes:
            return ListenerKind.NOT_LISTENING
        if _listener_metadata.socket_activated(endpoint.port):
            return ListenerKind.SOCKET_ACTIVATED
        kwargs = {'identify': identify} if identify is not None else {}
        if _listener_metadata.identified_holders(
            endpoint.port, inodes, registered_binary, monotonic() + _PROC_LOOKUP_SECONDS, **kwargs
        ):
            return ListenerKind.RUNNING_SERVER
    except (OSError, ValueError):
        pass
    return ListenerKind.UNIDENTIFIED


class ProbeState(StrEnum):
    REACHABLE = "reachable"
    UNREACHABLE = "unreachable"
    INVALID_RESPONSE = "invalid_response"
    SKIPPED = "skipped"


class ProbeReason(StrEnum):
    METADATA_VERIFIED = "metadata_verified"
    MODELS_LISTED = "models_listed"
    NO_MODELS = "no_models"
    CONNECTION_FAILED = "connection_failed"
    NOT_LISTENING = "not_listening"
    TIMEOUT = "timeout"
    RESPONSE_TOO_LARGE = "response_too_large"
    WRONG_API = "wrong_api"
    SOCKET_ACTIVATED = "socket_activated"
    UNIDENTIFIED_LISTENER = "unidentified_listener"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Stable outcome plus optional, untrusted model IDs for local display.

    Default agent/status serializers should select state and reason explicitly,
    not serialize the whole object. No raw HTTP response or process data is retained.
    """

    state: ProbeState
    reason: ProbeReason
    model_ids: tuple[str, ...] = field(default=(), repr=False)

    @property
    def connection_verified(self) -> bool:
        """A model was listed; this says nothing about actual inference."""
        return self.reason is ProbeReason.MODELS_LISTED


def probe_models(endpoint: LoopbackEndpoint, *, listener: ListenerKind,
                 connected: Callable[[socket.socket], None] | None = None) -> ProbeResult:
    """Fetch only GET /v1/models for an explicitly selected running server.

    Only RUNNING_SERVER allows a TCP connection. The caller must classify the
    exact port from trusted local information immediately before probing, with
    known socket units taking precedence. Selecting a port alone doesn't
    identify its listener. A metadata snapshot can't pin a listener's identity,
    and a result grants no process control or proof of ownership.

    The total probe deadline is one second. The response is limited to 64 KiB
    of body and 80 KiB on the wire. Validate UTF-8 JSON by shape, not media type.
    """
    result, model_ids = _probe_json(endpoint, listener, '/v1/models', _model_ids, connected=connected)
    if result is not None:
        return result
    assert model_ids is not None
    reason = ProbeReason.MODELS_LISTED if model_ids else ProbeReason.NO_MODELS
    return ProbeResult(ProbeState.REACHABLE, reason, model_ids)


def probe_metadata(endpoint: LoopbackEndpoint, *, listener: ListenerKind, path: str,
                   valid: Callable[[object], bool], connected: Callable[[socket.socket], None] | None = None) -> ProbeResult:
    """Verify a fixed adapter's read-only HTTP contract without retaining its data."""
    def validate(body: bytes) -> tuple[str, ...]:
        if not valid(_decode_json(body)):
            raise ValueError('Unexpected metadata shape')
        return ()

    result, _ = _probe_json(endpoint, listener, path, validate, connected=connected)
    return result if result is not None else ProbeResult(ProbeState.REACHABLE, ProbeReason.METADATA_VERIFIED)


def read_running_server_json(endpoint: LoopbackEndpoint, *, path: str,
                             connected: Callable[[socket.socket], None] | None = None) -> dict[str, object]:
    """Read fixed engine metadata after the caller has verified the listener."""
    def parse(body: bytes) -> dict[str, object]:
        value = _decode_json(body)
        if not isinstance(value, dict):
            raise ValueError('Expected a JSON object')
        return value

    _, value = _probe_json(endpoint, ListenerKind.RUNNING_SERVER, path, parse, timeout=0.65, connected=connected)
    return value if value is not None else {}


def owned_starter_ready(endpoint: LoopbackEndpoint, *, connected: Callable[[socket.socket], None]) -> bool:
    """Probe only a caller-identified listener, rechecking the actual peer before HTTP."""
    result, ready = _probe_json(endpoint, ListenerKind.RUNNING_SERVER, '/health',
                                lambda body: _decode_json(body) == {'status': 'ok'},
                                timeout=0.65, connected=connected)
    return result is None and ready is True


def read_starter_completion(endpoint: LoopbackEndpoint, alias: str, *,
                            before_send: Callable[[], None] | None = None,
                            connected: Callable[[socket.socket], None] | None = None) -> str:
    """One fixed chat request; only call after verifying the exact starter listener."""
    if before_send is None and connected is None:
        raise TypeError('Starter completion requires an ownership check.')
    payload = json.dumps({'model': alias, 'messages': [{'role': 'user', 'content': 'Say hello in one word.'}],
                          'max_tokens': 16, 'temperature': 0, 'stream': False}).encode('ascii')

    def parse(body: bytes) -> str:
        try:
            content = cast(Any, _decode_json(body))['choices'][0]['message']['content']
        except (IndexError, KeyError, TypeError) as exc:
            raise ValueError('No model response') from exc
        if not isinstance(content, str) or not content.strip() or len(content) > 4096:
            raise ValueError('No bounded model response')
        return content.strip()

    _, text = _probe_json(endpoint, ListenerKind.RUNNING_SERVER, '/v1/chat/completions', parse,
                          timeout=20, post=payload, before_send=before_send, connected=connected)
    if not text:
        raise RuntimeError('The starter did not return a model response. Wait for Ready and try again.')
    return text


def _probe_json(endpoint: LoopbackEndpoint, listener: ListenerKind, path: str,
                parse: Callable[[bytes], _T], *, timeout: float = _TIMEOUT_SECONDS,
                post: bytes | None = None, before_send: Callable[[], None] | None = None,
                connected: Callable[[socket.socket], None] | None = None) -> tuple[ProbeResult | None, _T | None]:
    if type(endpoint) is not LoopbackEndpoint:
        raise TypeError("Expected a validated LoopbackEndpoint.")
    if not re.fullmatch(r'/[a-z0-9/_-]+', path):
        raise ValueError('Expected a fixed metadata path')
    if listener is ListenerKind.SOCKET_ACTIVATED:
        return ProbeResult(ProbeState.SKIPPED, ProbeReason.SOCKET_ACTIVATED), None
    if listener is ListenerKind.NOT_LISTENING:
        return ProbeResult(ProbeState.UNREACHABLE, ProbeReason.NOT_LISTENING), None
    if listener is not ListenerKind.RUNNING_SERVER:
        return ProbeResult(ProbeState.SKIPPED, ProbeReason.UNIDENTIFIED_LISTENER), None
    method = 'GET' if post is None else 'POST'
    content = '' if post is None else f'Content-Type: application/json\r\nContent-Length: {len(post)}\r\n'
    request = (
        f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{endpoint.port}\r\n{content}"
        "Accept: application/json\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n"
    ).encode("ascii") + (post or b'')
    deadline = monotonic() + timeout
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(_remaining(deadline))
            sock.connect(("127.0.0.1", endpoint.port))
            if connected is not None:
                connected(sock)
            if before_send is not None:
                before_send()
            sock.settimeout(_remaining(deadline))
            sock.sendall(request)
            # HTTPResponse only requires makefile("rb"); it doesn't do I/O
            # directly on the socket or manage any request/redirect logic.
            source = cast(socket.socket, _DeadlineReader(sock, deadline))
            with HTTPResponse(source, method=method) as response:
                body = _read_body(response)
        values = parse(body)
        _remaining(deadline)
    except TimeoutError:
        return ProbeResult(ProbeState.INVALID_RESPONSE, ProbeReason.TIMEOUT), None
    except _ResponseTooLarge:
        return ProbeResult(ProbeState.INVALID_RESPONSE, ProbeReason.RESPONSE_TOO_LARGE), None
    except (HTTPException, ValueError, RecursionError):
        return ProbeResult(ProbeState.INVALID_RESPONSE, ProbeReason.WRONG_API), None
    except OSError:
        return ProbeResult(ProbeState.UNREACHABLE, ProbeReason.CONNECTION_FAILED), None
    return None, values


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


class _ResponseTooLarge(Exception):
    pass


class _DeadlineReader(io.RawIOBase):
    """Give the HTTP parser a stream bounded at each underlying recv."""

    def __init__(self, sock: socket.socket, deadline: float):
        super().__init__()
        self._sock = sock
        self._deadline = deadline
        self._wire_left = _MAX_WIRE_BYTES

    def makefile(self, _mode: str) -> io.BufferedReader:
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if not self._wire_left:
            raise _ResponseTooLarge
        self._sock.settimeout(_remaining(self._deadline))
        received = self._sock.recv_into(buffer, min(len(buffer), self._wire_left))
        self._wire_left -= received
        return received


def _read_body(response: HTTPResponse) -> bytes:
    response.begin()
    if response.status != 200 or response.headers.defects:
        raise ValueError("Unexpected HTTP response")
    encodings = response.headers.get_all("Content-Encoding", [])
    if encodings and [value.strip(" \t").lower() for value in encodings] != ["identity"]:
        raise ValueError("Unsupported content encoding")

    transfers = response.headers.get_all("Transfer-Encoding", [])
    lengths = response.headers.get_all("Content-Length", [])
    stream = response.fp
    if stream is None:
        raise ValueError("No HTTP body stream")
    if transfers:
        if lengths or [value.strip(" \t").lower() for value in transfers] != ["chunked"]:
            raise ValueError("Unsupported transfer framing")
        return _read_chunks(stream)
    if lengths:
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0].strip(" \t")):
            raise ValueError("Invalid content length")
        length = int(lengths[0])
        if length > _MAX_BODY_BYTES:
            raise _ResponseTooLarge
        body = stream.read(length)
        if len(body) != length:
            raise ValueError("Incomplete HTTP body")
        return body

    body = stream.read(_MAX_BODY_BYTES + 1)
    if len(body) > _MAX_BODY_BYTES:
        raise _ResponseTooLarge
    return body


def _read_chunks(stream: BinaryIO) -> bytes:
    # Read one framed chunk at a time so a huge declaration can be refused
    # before waiting for its bytes, and an incomplete final chunk isn't valid.
    body = bytearray()
    while True:
        line = stream.readline(4096)
        size = line[:-2].partition(b";")[0]
        if not line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]+", size):
            raise ValueError("Invalid chunk size")
        length = int(size, 16)
        if length > _MAX_BODY_BYTES - len(body):
            raise _ResponseTooLarge
        if length == 0:
            while (trailer := stream.readline(4096)) != b"\r\n":
                if not trailer.endswith(b"\r\n") or b":" not in trailer:
                    raise ValueError("Invalid chunk trailer")
            return bytes(body)
        chunk = stream.read(length)
        if len(chunk) != length or stream.read(2) != b"\r\n":
            raise ValueError("Incomplete chunk")
        body.extend(chunk)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(_constant: str) -> Never:
    raise ValueError("Nonstandard JSON constant")


def _decode_json(body: bytes) -> object:
    return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_json_object,
                      parse_constant=_reject_json_constant)


def _model_ids(body: bytes) -> tuple[str, ...]:
    doc = _decode_json(body)
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, list) or len(data) > _MAX_MODELS:
        raise ValueError("Invalid model list")
    ids = []
    for entry in data:
        model_id = entry.get("id") if isinstance(entry, dict) else None
        if (not isinstance(model_id, str) or len(model_id) > _MAX_ID_CHARS
                or not model_id.strip() or not model_id.isprintable()):
            raise ValueError("Invalid model ID")
        ids.append(model_id)
    return tuple(ids)
