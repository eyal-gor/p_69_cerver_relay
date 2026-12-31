"""A web page must not be able to use the relay's local server."""

import asyncio
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from branch_monkey_mcp.bridge_and_local_actions.app import app
from branch_monkey_mcp.kompany_local_transport.relay_forwarding import execute_local_request

HERE = "http://localhost:18081"
RUN = "/api/cerver/provider/sandboxes"
c = TestClient(app, base_url=HERE)


@pytest.mark.parametrize("origin", ["https://evil.test", "null", "http://localhost:3000", "https://kompany.dev", "http://localhost:18081.evil.test"])
def test_another_site_cannot_start_a_sandbox(origin):
    assert c.post(RUN, json={"engine": "shell"}, headers={"Origin": origin}).status_code == 403
    pre = c.options(RUN, headers={"Origin": origin, "Access-Control-Request-Method": "POST"})
    assert pre.status_code == 403 and "access-control-allow-origin" not in pre.headers


def test_requests_without_origin_are_caught_by_the_browser_mark():
    h = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"}
    assert c.get("/api/cerver/jobs", headers=h).status_code == 403
    assert c.get("/health", headers={**h, "Sec-Fetch-Site": "same-site"}).status_code == 403


def test_a_link_opens_the_dashboard_but_not_the_api():
    h = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert c.get("/", headers=h).status_code == 200
    assert c.get("/api/cerver/jobs", headers=h).status_code == 403


def test_a_domain_pointed_at_this_computer_is_refused():
    assert c.get("/health", headers={"Host": "evil.test:18081"}).status_code == 403


def test_programs_and_the_dashboard_still_work():
    made = c.post(RUN, json={"engine": "shell"})
    assert made.status_code == 200
    sid = made.json()["sandbox_id"]
    out = c.post(f"{RUN}/{sid}/run", json={"code": "echo hi"}, headers={"Origin": HERE, "Sec-Fetch-Site": "same-origin"})
    assert out.json()["stdout"].strip() == "hi"
    assert c.get("/health", headers={"Host": "127.0.0.1:18081"}).status_code == 200


def test_development_origin_can_be_allowed(monkeypatch):
    monkeypatch.setenv("CERVER_ALLOWED_ORIGINS", "http://localhost:5173, *")
    assert c.get("/health", headers={"Origin": "http://localhost:5173"}).status_code == 200
    assert c.get("/health", headers={"Origin": "https://evil.test"}).status_code == 403


def test_gateway_requests_pass_even_with_browser_headers():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    r = asyncio.run(execute_local_request(port, {
        "path": "/health", "headers": {"Origin": "https://kompany.dev", "Host": "kompany.dev", "Sec-Fetch-Site": "cross-site"},
    }))
    server.should_exit = True
    assert r["status"] == 200
