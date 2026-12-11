"""Tests for the shared transport: _request, _check_status, login/close,
the relogin-retry, and ContainerStationClient's use of the same machinery.

Uses a local aiohttp.web server so sequences of responses (e.g. 401 then
200) and exact request counts can be asserted precisely.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback

import pytest
from aiohttp import web

from qnap_client import (
    QnapAPIError,
    QnapAuthError,
    QnapClient,
    QnapPermissionError,
)
from qnap_client.container_station import ContainerStationClient

SID_A = "synthetic-secret-sid-a"
SID_B = "synthetic-secret-sid-b"
PASSWORD = "synthetic-secret-password"


def _login_ok(sid: str) -> str:
    return f"<QDocRoot><authPassed>1</authPassed><authSid>{sid}</authSid></QDocRoot>"


def assert_no_secrets(value: BaseException | str) -> None:
    rendered = (
        "".join(traceback.format_exception(value))
        if isinstance(value, BaseException)
        else value
    )
    for secret in (SID_A, SID_B, PASSWORD):
        assert secret not in rendered


@pytest.fixture
async def server(unused_tcp_port):
    state = {
        "login_sid": SID_A,
        "login_status": 200,
        "logout_status": 200,
        "sysinfo_status": 200,
        "sysinfo_body": "<QDocRoot><hostname>test</hostname></QDocRoot>",
        "sysinfo_sequence": None,  # optional list of (status, body) consumed in order
        "cs_status": 200,
        "cs_body": '{"data":{"items":[]}}',
        "calls": [],
    }

    async def handle(request):
        state["calls"].append((request.method, request.path, dict(request.query)))
        if request.path.endswith("authLogin.cgi"):
            if "logout" in request.query:
                return web.Response(status=state["logout_status"], text="<QDocRoot/>")
            return web.Response(
                status=state["login_status"], text=_login_ok(state["login_sid"])
            )
        if request.path.startswith("/container-station/api/v3"):
            state.setdefault("cs_headers", []).append(dict(request.headers))
            state.setdefault("cs_requests", []).append(
                {
                    "method": request.method,
                    "path": request.path,
                    "body": await request.text(),
                }
            )
            if state.get("cs_sequence"):
                status, body = state["cs_sequence"].pop(0)
                return web.Response(
                    status=status, text=body, content_type="application/json"
                )
            return web.Response(
                status=state["cs_status"],
                text=state["cs_body"],
                content_type="application/json",
            )
        if state["sysinfo_sequence"]:
            status, body = state["sysinfo_sequence"].pop(0)
            return web.Response(status=status, text=body, content_type="text/xml")
        if state["sysinfo_status"] == 302:
            return web.Response(status=302, headers={"Location": "/elsewhere"})
        return web.Response(
            status=state["sysinfo_status"],
            body=state["sysinfo_body"],
            content_type="text/xml",
            charset="utf-8",
        )

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        yield unused_tcp_port, state
    finally:
        await runner.cleanup()


# ---------------------------------------------------------------------------
# Sanitization: no secrets logged or leaked through exceptions
# ---------------------------------------------------------------------------


async def test_login_does_not_log_sid(server, caplog):
    port, _state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    with caplog.at_level(logging.DEBUG):
        await client.login()
        assert client._sid == SID_A
        await client.close(logout=False)
    assert_no_secrets(caplog.text)


async def test_malformed_xml_error_omits_response_text(server):
    port, state = server
    state["sysinfo_body"] = f"not xml at all, contains {SID_A} and {PASSWORD}".encode()
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        with pytest.raises(QnapAPIError) as caught:
            await client.get_system_health()
        assert_no_secrets(caught.value)
    finally:
        await client.close(logout=False)


async def test_non_utf8_response_is_a_clean_typed_error_not_a_crash(server):
    # Regression for disforw/qnap#20: a non-UTF-8 response (QTS 5.2.10 on a
    # TS-230) crashed get_system_info() with a raw UnicodeDecodeError.
    port, state = server
    state["sysinfo_body"] = b"\xff\xfe not valid utf-8"
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        with pytest.raises(QnapAPIError) as caught:
            await client.get_system_health()
        assert "could not be decoded" in str(caught.value)
    finally:
        await client.close(logout=False)


# ---------------------------------------------------------------------------
# Status classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,error",
    [(401, QnapAuthError), (403, QnapPermissionError), (500, QnapAPIError)],
)
async def test_status_codes_map_to_typed_exceptions(server, status, error):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        state["sysinfo_status"] = status
        with pytest.raises(error) as caught:
            await client.get_system_health()
        assert_no_secrets(caught.value)
        if error is QnapAPIError:
            assert caught.value.http_status == status
    finally:
        await client.close(logout=False)


async def test_redirects_are_never_followed(server):
    # A misbehaving or compromised redirect target must never receive the
    # sid-bearing request; this must surface as a failure, not a silent
    # follow.
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        state["sysinfo_status"] = 302
        with pytest.raises(QnapAPIError) as caught:
            await client.get_system_health()
        assert caught.value.http_status == 302
    finally:
        await client.close(logout=False)


# ---------------------------------------------------------------------------
# Relogin-retry-once on 401
# ---------------------------------------------------------------------------


async def test_get_retries_once_after_relogin_on_401(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        assert client._sid == SID_A

        # First sysinfo call 401s; the retried login gets a new sid; the
        # second sysinfo call (with the new sid) succeeds.
        state["sysinfo_sequence"] = [
            (401, "<QDocRoot/>"),
            (200, "<QDocRoot><sysHealth><status>Ready</status></sysHealth></QDocRoot>"),
        ]
        state["login_sid"] = SID_B

        health = await client.get_system_health()
        assert health.status == "Ready"
        assert client._sid == SID_B

        login_calls = [
            c
            for c in state["calls"]
            if c[1].endswith("authLogin.cgi") and "logout" not in c[2]
        ]
        assert len(login_calls) == 2  # initial login + the retry's re-login
    finally:
        await client.close(logout=False)


async def test_get_does_not_loop_if_retry_also_fails(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        state["sysinfo_sequence"] = [(401, "<QDocRoot/>"), (401, "<QDocRoot/>")]
        with pytest.raises(QnapAuthError):
            await client.get_system_health()
        # Exactly one retry: 2 sysinfo attempts, not 3+.
        sysinfo_calls = [c for c in state["calls"] if c[1].endswith("manaRequest.cgi")]
        assert len(sysinfo_calls) == 2
    finally:
        await client.close(logout=False)


async def test_logout_with_dead_session_does_not_attempt_a_relogin(server):
    # allow_relogin=False path: logging out after the server has already
    # rejected the session must not try to log back in just to log out.
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    await client.login()
    assert client._sid == SID_A

    state["logout_status"] = 401
    await client.logout()  # swallows the error by design; must not raise

    login_calls = [
        c
        for c in state["calls"]
        if c[1].endswith("authLogin.cgi") and "logout" not in c[2]
    ]
    assert len(login_calls) == 1  # only the original login — no relogin attempt
    assert client._sid is None
    await client.close(logout=False)


async def test_concurrent_401s_trigger_exactly_one_relogin(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        state["sysinfo_sequence"] = [
            (401, "<QDocRoot/>"),
            (401, "<QDocRoot/>"),
            (200, "<QDocRoot><sysHealth><status>Ready</status></sysHealth></QDocRoot>"),
            (200, "<QDocRoot><sysHealth><status>Ready</status></sysHealth></QDocRoot>"),
        ]
        state["login_sid"] = SID_B

        results = await asyncio.gather(
            client.get_system_health(), client.get_system_health()
        )
        assert all(r.status == "Ready" for r in results)

        login_calls = [
            c
            for c in state["calls"]
            if c[1].endswith("authLogin.cgi") and "logout" not in c[2]
        ]
        # Initial login + exactly one relogin, not two, despite two callers
        # hitting 401 at the same time.
        assert len(login_calls) == 2
    finally:
        await client.close(logout=False)


# ---------------------------------------------------------------------------
# close() / context manager
# ---------------------------------------------------------------------------


async def test_close_without_logout_sends_no_request(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    await client.login()
    owned_session = client._session
    await client.close(logout=False)
    assert client._sid is None
    assert owned_session.closed
    assert client._session is None
    login_calls = [c for c in state["calls"] if c[1].endswith("authLogin.cgi")]
    assert len(login_calls) == 1  # just the original login, no logout round trip


async def test_failed_context_entry_closes_owned_session(server):
    port, state = server
    state["login_status"] = 401
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    with pytest.raises(QnapAuthError):
        async with client:
            pytest.fail("A failed login must not enter the context")
    assert client._session is None
    assert client._sid is None


# ---------------------------------------------------------------------------
# ContainerStationClient: unified transport, split retry policy
# ---------------------------------------------------------------------------


async def test_container_station_list_retries_once_on_401_with_fresh_bearer(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        assert client._sid == SID_A
        cs = ContainerStationClient(client)

        state["cs_sequence"] = [
            (401, "<QDocRoot/>"),
            (200, '{"data":{"items":[]}}'),
        ]
        state["login_sid"] = SID_B

        containers = await cs.get_containers()
        assert containers == []
        assert client._sid == SID_B

        # Second CS attempt must carry the NEW sid, not the stale one that
        # just got rejected — proves the Bearer header is rebuilt on retry,
        # not captured once before the first failing attempt.
        headers = state["cs_headers"]
        assert len(headers) == 2
        assert headers[0]["Authorization"] == f"Bearer {SID_A}"
        assert headers[1]["Authorization"] == f"Bearer {SID_B}"

        login_calls = [
            c
            for c in state["calls"]
            if c[1].endswith("authLogin.cgi") and "logout" not in c[2]
        ]
        assert len(login_calls) == 2
    finally:
        await client.close(logout=False)


async def test_container_action_never_retries_on_401(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        cs = ContainerStationClient(client)
        state["cs_status"] = 401
        with pytest.raises(QnapAuthError):
            await cs.stop_container("abc123", "docker")
        cs_calls = [c for c in state["calls"] if "container-station" in c[1]]
        assert len(cs_calls) == 1  # exactly one attempt, never retried
    finally:
        await client.close(logout=False)


async def test_container_action_bad_id_reports_typed_404(server):
    port, state = server
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        cs = ContainerStationClient(client)
        state["cs_status"] = 404
        with pytest.raises(QnapAPIError) as caught:
            await cs.stop_container("stale-id-after-recreate", "docker")
        assert caught.value.http_status == 404
    finally:
        await client.close(logout=False)


async def test_container_action_uses_the_real_api_contract(server):
    # The actual Container Station v3 contract (extracted from its own web
    # UI bundle, not guessable from the shape of the other v3 endpoints):
    # one PUT to /v3/containers/{action} — no per-container URL segment at
    # all — with the id grouped by type in the JSON body. Confirmed live
    # against real hardware: the previous {type}/{id}/{action} URL 404'd
    # unconditionally; this one returns a real task id.
    port, state = server
    state["cs_body"] = '{"data":{"taskID":"11111111-2222-3333-4444-555555555555"}}'
    client = QnapClient("127.0.0.1", port, "user", PASSWORD)
    try:
        await client.login()
        cs = ContainerStationClient(client)
        await cs.start_container("abc123", "docker")

        reqs = state["cs_requests"]
        assert len(reqs) == 1
        assert reqs[0]["method"] == "PUT"
        assert reqs[0]["path"] == "/container-station/api/v3/containers/start"
        assert json.loads(reqs[0]["body"]) == {"docker": ["abc123"]}
    finally:
        await client.close(logout=False)
