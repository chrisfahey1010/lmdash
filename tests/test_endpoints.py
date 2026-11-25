"""Exercise the probe exclusively against private IPv4 loopback sockets."""

from contextlib import contextmanager
import json
from select import select
import socket
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from typing import cast

import pytest

from lmdash.endpoints import ListenerKind, LoopbackEndpoint, ProbeReason, ProbeState, probe_models


def _response(body, *, headers=b"Content-Type: application/json\r\n"):
    return (b"HTTP/1.1 200 OK\r\n" + headers
            + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)


@contextmanager
def _listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock, sock.getsockname()[1]


@contextmanager
def _server(response):
    requests = []
    with _listener() as (listener, port):
        listener.settimeout(2)

        def serve():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                return
            with conn:
                conn.settimeout(2)
                with conn.makefile("rb") as stream:
                    requests.append(b"".join(_request_lines(stream)))
                try:
                    if callable(response):
                        response(conn)
                    else:
                        conn.sendall(response)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        thread = Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield port, requests
        finally:
            thread.join(3)
            assert not thread.is_alive()
            listener.setblocking(False)
            try:
                conn, _ = listener.accept()
            except BlockingIOError:
                pass
            else:
                conn.close()
                raise AssertionError("the probe connected more than once")


def _request_lines(stream):
    for line in stream:
        if line == b"\r\n":
            break
        yield line


def test_selected_server_lists_models_using_only_the_openai_path():
    body = (b'{"object":"list","data":[{"id":"local starter"},{"id":"qwen3:latest"}],'
            b'"ignored":"private sentinel"}')
    with _server(_response(body)) as (port, requests):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)

    assert len(requests) == 1
    assert requests[0].splitlines()[0] == b"GET /v1/models HTTP/1.1"
    assert f"Host: 127.0.0.1:{port}".encode("ascii") in requests[0].splitlines()
    assert result.state is ProbeState.REACHABLE
    assert result.reason is ProbeReason.MODELS_LISTED
    assert result.model_ids == ("local starter", "qwen3:latest")
    assert result.connection_verified
    assert "private sentinel" not in repr(result)
    assert "local starter" not in repr(result)


def test_endpoint_rejects_noncanonical_port_values():
    for bad in (False, 0, 1023, 65536, 8080.0, "8080", "http://127.0.0.1:8080/v1/models"):
        with pytest.raises(ValueError, match="port"):
            LoopbackEndpoint(cast(int, bad))
    assert LoopbackEndpoint(1024).port == 1024
    assert LoopbackEndpoint(65535).port == 65535


def test_skip_activated_and_unidentified_listeners_without_a_tcp_connection():
    with _listener() as (pending, port):
        endpoint = LoopbackEndpoint(port)
        activated = probe_models(endpoint, listener=ListenerKind.SOCKET_ACTIVATED)
        unknown = probe_models(endpoint, listener=ListenerKind.UNIDENTIFIED)
        assert not select([pending], [], [], 0)[0]

    assert activated.state is ProbeState.SKIPPED
    assert activated.reason == "socket_activated"
    assert unknown.state is ProbeState.SKIPPED
    assert unknown.reason == "unidentified_listener"


def test_metadata_reporting_no_listener_does_not_connect():
    with _listener() as (pending, port):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.NOT_LISTENING)
        assert not select([pending], [], [], 0)[0]

    assert (result.state, result.reason) == ("unreachable", "not_listening")


def test_probe_requires_the_validated_endpoint_type():
    with _listener() as (pending, port):
        unvalidated = cast(LoopbackEndpoint, SimpleNamespace(port=port))
        with pytest.raises(TypeError, match="LoopbackEndpoint"):
            probe_models(unvalidated, listener=ListenerKind.RUNNING_SERVER)
        assert not select([pending], [], [], 0)[0]


def test_empty_model_list_is_reachable_but_not_verified():
    with _server(_response(b'{"object":"list","data":[]}')) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)

    assert result.state is ProbeState.REACHABLE
    assert result.reason == "no_models"
    assert result.model_ids == ()
    assert not result.connection_verified


def test_wrong_model_list_shape_never_returns_partial_results():
    invalid = [
        {"data": [{"id": "valid"}, {"id": 17}]},
        {"data": {}},
        {"models": []},  # Ollama's native API isn't the OpenAI model list.
        [],
        {"data": [{"id": " "}]},
        {"data": [{"id": "bad\nline"}]},
        {"data": [{"id": "bad\u202eformat"}]},
        {"data": [{"id": "x" * 257}]},
        {"data": [{"id": "x"}] * 129},
    ]
    bodies = [json.dumps(doc).encode() for doc in invalid]
    for body in (*bodies, b'<!doctype html><title>secret sentinel</title>', b'{"data":'):
        with _server(_response(body)) as (port, _):
            result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
        assert (result.state, result.reason) == ("invalid_response", "wrong_api")
        assert result.model_ids == ()
        assert not result.connection_verified
        assert "secret sentinel" not in repr(result)


@pytest.mark.parametrize("body", [
    b'{"data":[],"data":[{"id":"not-verified"}]}',
    b'{"data":[{"id":"first","id":"second"}]}',
    b'{"data":[{"id":"not-verified"}],"ignored":NaN}',
    b'{"data":[{"id":"not-verified"}],"ignored":Infinity}',
    b'{"data":[{"id":"not-verified"}],"ignored":-Infinity}',
])
def test_model_list_rejects_ambiguous_or_nonstandard_json(body):
    with _server(_response(body)) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
    assert (result.state, result.reason) == ("invalid_response", "wrong_api")
    assert result.model_ids == ()


def test_selected_server_that_stopped_is_unreachable():
    # Keep the ephemeral binding reserved, but don't listen: a real refusal
    # without a race against any service claiming the released port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
        bound.bind(("127.0.0.1", 0))
        endpoint = LoopbackEndpoint(bound.getsockname()[1])
        result = probe_models(endpoint, listener=ListenerKind.RUNNING_SERVER)

    assert (result.state, result.reason) == ("unreachable", "connection_failed")
    assert not result.connection_verified


def test_slow_body_cannot_extend_the_total_deadline():
    def drip(conn):
        body = b'{"data":[]}' + b" " * 32
        headers, _, _ = _response(body).partition(b"\r\n\r\n")
        conn.sendall(headers + b"\r\n\r\n")
        for value in body:
            conn.sendall(bytes([value]))
            sleep(0.05)  # Continuous progress, but never a one-second idle timeout.

    with _server(drip) as (port, _):
        start = monotonic()
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
        elapsed = monotonic() - start

    assert (result.state, result.reason) == ("invalid_response", "timeout")
    assert elapsed < 1.75


def test_response_size_limit_applies_to_chunked_bodies():
    body = b'{"data":[]}' + b" " * 65536
    wire = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            + f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n0\r\n\r\n")
    with _server(wire) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)

    assert (result.state, result.reason) == ("invalid_response", "response_too_large")
    assert not result.connection_verified


def test_redirect_is_rejected_without_following_location():
    with _listener() as (redirect_target, target_port):
        location = f"Location: http://127.0.0.1:{target_port}/v1/models\r\n".encode("ascii")
        response = _response(b'{"data":[{"id":"not a model from a 302"}]}', headers=location)
        with _server(response.replace(b"200 OK", b"302 Found", 1)) as (port, _):
            result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
        assert not select([redirect_target], [], [], 0)[0]

    assert (result.state, result.reason) == ("invalid_response", "wrong_api")
    assert result.model_ids == ()


def test_probe_requires_identity_content_encoding():
    # Even apparently valid JSON cannot override the declared encoding.
    response = _response(b'{"data":[]}', headers=b"Content-Encoding: gzip\r\n")
    with _server(response) as (port, requests):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)

    assert b"Accept-Encoding: identity" in requests[0].splitlines()
    assert (result.state, result.reason) == ("invalid_response", "wrong_api")


def test_ambiguous_or_incomplete_http_framing_is_not_accepted():
    body = b'{"data":[]}'
    status = b"HTTP/1.1 200 OK\r\n"
    invalid = [
        status + b"Content-Length: 50\r\n\r\n" + body,
        _response(body, headers=b"Content-Length: 11\r\n"),
        _response(body, headers=b"Transfer-Encoding: gzip\r\n"),
        status + b"Transfer-Encoding: chunked\r\nContent-Length: 11\r\n\r\n"
        + b"b\r\n" + body + b"\r\n0\r\n\r\n",
        status + b"Transfer-Encoding: chunked\r\n\r\n-FFFFFFFFFFFFFFFFFFF\r\n",
        status + b"Transfer-Encoding: chunked\r\n\r\nb\r\n" + body + b"??0\r\n\r\n",
        status + b"Transfer-Encoding: chunked\r\n\r\nb\r\n" + body + b"\r\n0\r\n",
        b"not HTTP\r\n\r\n" + body,
    ]
    for response in invalid:
        with _server(response) as (port, _):
            result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
        assert (result.state, result.reason) == ("invalid_response", "wrong_api")


def test_fixed_length_response_cannot_exceed_the_body_budget():
    body = b'{"data":[]}'.ljust(65536, b" ")
    with _server(_response(body)) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
    assert (result.state, result.reason) == ("reachable", "no_models")

    # Reject this by its declaration, even though the larger body never arrives.
    status = b"HTTP/1.1 200 OK\r\nContent-Length: 65537\r\n\r\n"
    with _server(status) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
    assert (result.state, result.reason) == ("invalid_response", "response_too_large")


def test_response_headers_count_against_the_wire_budget():
    headers = (b"X-Padding: " + b"A" * 42000 + b"\r\n") * 2
    with _server(_response(b'{"data":[]}', headers=headers)) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
    assert (result.state, result.reason) == ("invalid_response", "response_too_large")


def test_chunked_model_list_without_media_type_is_accepted():
    chunks = (b'{"data":[', b'{"id":"registry/example:tag"}]}')
    response = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    response += b"".join(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n" for chunk in chunks)
    response += b"0\r\n\r\n"
    with _server(response) as (port, _):
        result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)

    assert result.connection_verified
    assert result.model_ids == ("registry/example:tag",)


def test_proxy_environment_is_ignored_and_no_resolver_is_used(monkeypatch):
    def unexpected_resolution(*_args, **_kwargs):
        pytest.fail("the numeric IPv4 probe must not call a name resolver")

    for resolver in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, resolver, unexpected_resolution)
    for key in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    with _listener() as (proxy, proxy_port):
        for key in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            monkeypatch.setenv(key, f"http://127.0.0.1:{proxy_port}")
        with _server(_response(b'{"data":[]}')) as (port, requests):
            result = probe_models(LoopbackEndpoint(port), listener=ListenerKind.RUNNING_SERVER)
        assert not select([proxy], [], [], 0)[0]

    assert result.reason == "no_models"
    assert len(requests) == 1
