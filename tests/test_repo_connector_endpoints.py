"""WP-06: the /api/repos/* endpoint functions, called directly (no
TestClient, no DB - same pattern as tests/test_settings_endpoints.py).
The connect/list-repos flow exercises the REAL secret broker; the
request->decision->execute flow is pointed at a local stub GitHub server
(never github.com - no real credentials in this environment) by
monkeypatching server.main._github_connector, so the gating logic
(pending queue, signed approval, ExternalActionBridge, idempotent ledger)
is exercised against real code, with only the actual GitHub HTTP call
substituted."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import server.main as server_main
from server.main import (
    ExternalActionDecisionRequest,
    PullRequestCreateRequest,
    RepoConnectRequest,
    connect_github,
    decide_pull_request,
    execute_pull_request,
    list_pull_request_requests,
    list_repos,
    request_pull_request,
)

from sia.core.action_control import EgressGuard, NetworkScope
from sia.plugins.connectors.github import GitHubConnector


class _Settings:
    def __init__(self, run_root):
        self.run_root = run_root


class _App:
    """Minimal stand-in for FastAPI's app.state, matching what these
    handlers actually touch (secret_broker, connector_manager,
    pending_repo_actions, settings.run_root for the action ledger file) -
    avoids constructing the real app/lifespan."""

    def __init__(self, run_root):
        self.settings = _Settings(run_root)


@pytest.fixture(autouse=True)
def fresh_app_state(monkeypatch, tmp_path):
    monkeypatch.setattr(server_main, "app", type("A", (), {"state": _App(tmp_path)})())
    yield


class _StubGitHub(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json([{"full_name": "acme/widgets", "private": True, "default_branch": "main"}])

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        json.loads(self.rfile.read(length) or b"{}")
        self._json({"number": 7, "html_url": "https://github.com/acme/widgets/pull/7",
                    "state": "open"}, 201)

    def log_message(self, *args):
        pass


@pytest.fixture()
def stub_github():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubGitHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class _StubGitHubUnauthorized(BaseHTTPRequestHandler):
    """Mirrors a real GitHub 401 response shape - caught live against
    api.github.com during manual verification of this work package with a
    deliberately-fake token, which is exactly the bug this regression test
    pins: the endpoint used to leak this as a raw 500."""

    def _json(self, obj, status):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"message": "Bad credentials", "documentation_url": "https://docs.github.com/rest"}, 401)

    def do_POST(self):
        self._json({"message": "Bad credentials"}, 401)

    def log_message(self, *args):
        pass


@pytest.fixture()
def stub_github_unauthorized():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubGitHubUnauthorized)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


async def test_list_repos_before_connect_raises_409():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await list_repos()
    assert exc_info.value.status_code == 409


async def test_connect_stores_secret_never_returns_it():
    result = await connect_github(RepoConnectRequest(token="ghp_realsecrettoken"))
    assert result == {"ok": True, "connected": "github"}
    assert "ghp_realsecrettoken" not in str(result)
    broker = server_main.app.state.secret_broker
    assert broker.has_secret("repos", "github", "pat") is True


async def test_list_repos_after_connect(monkeypatch, stub_github):
    await connect_github(RepoConnectRequest(token="ghp_faketoken"))
    monkeypatch.setattr(
        server_main, "_github_connector",
        lambda: GitHubConnector(
            EgressGuard(NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])),
            token="ghp_faketoken", base_url=stub_github,
        ),
    )
    result = await list_repos()
    assert result == {"repos": [{"full_name": "acme/widgets", "private": True,
                                  "default_branch": "main"}]}


async def test_full_pr_flow_request_decide_execute(monkeypatch, stub_github):
    """The end-to-end gated flow: request queues it, decision mints a
    signed token, execute actually opens the PR - never callable out of
    order."""
    monkeypatch.setattr(
        server_main, "_github_connector",
        lambda: GitHubConnector(
            EgressGuard(NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])),
            token="ghp_faketoken", base_url=stub_github,
        ),
    )
    monkeypatch.setenv("SIA_ENABLE_STAGED_MUTATION", "1")  # real mutations stay off by default

    req = await request_pull_request(
        "acme", "widgets",
        PullRequestCreateRequest(title="Fix bug", head="fix-branch", base="main", body="evidence"),
    )
    assert req["ok"] is True
    action_id = req["id"]

    listed = await list_pull_request_requests("acme", "widgets")
    assert listed["requests"][0]["id"] == action_id
    assert listed["requests"][0]["status"] == "pending"

    decision = await decide_pull_request(
        "acme", "widgets", action_id, ExternalActionDecisionRequest(approved=True)
    )
    assert decision["status"] == "approved"
    assert decision["token"]

    executed = await execute_pull_request("acme", "widgets", action_id)
    assert executed["ok"] is True
    assert executed["result"]["number"] == 7
    assert executed["result"]["html_url"] == "https://github.com/acme/widgets/pull/7"


async def test_execute_without_approval_rejected():
    req = await request_pull_request(
        "acme", "widgets", PullRequestCreateRequest(title="x", head="h", base="main")
    )
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await execute_pull_request("acme", "widgets", req["id"])
    assert exc_info.value.status_code == 409


async def test_denied_request_cannot_be_executed():
    req = await request_pull_request(
        "acme", "widgets", PullRequestCreateRequest(title="x", head="h", base="main")
    )
    decision = await decide_pull_request(
        "acme", "widgets", req["id"], ExternalActionDecisionRequest(approved=False)
    )
    assert decision["status"] == "denied"

    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        await execute_pull_request("acme", "widgets", req["id"])


async def test_list_repos_github_error_returns_typed_422_not_500(monkeypatch, stub_github_unauthorized):
    """Regression pin: caught live during manual verification of this work
    package - a real GitHub 401 (bad/expired token) used to propagate as
    an unhandled GitHubConnectorError, which FastAPI turned into an opaque
    500 instead of a typed, actionable error."""
    from fastapi import HTTPException

    monkeypatch.setattr(
        server_main, "_github_connector",
        lambda: GitHubConnector(
            EgressGuard(NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])),
            token="ghp_bad", base_url=stub_github_unauthorized,
        ),
    )
    with pytest.raises(HTTPException) as exc_info:
        await list_repos()
    assert exc_info.value.status_code == 422
    assert "401" in str(exc_info.value.detail) or "Bad credentials" in str(exc_info.value.detail)


async def test_execute_pr_github_error_returns_typed_422_not_500(monkeypatch, stub_github_unauthorized):
    """Same failure mode, on the execute path - already covered by
    execute_pull_request's broad except Exception, verified explicitly
    here rather than assumed."""
    from fastapi import HTTPException

    monkeypatch.setattr(
        server_main, "_github_connector",
        lambda: GitHubConnector(
            EgressGuard(NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])),
            token="ghp_bad", base_url=stub_github_unauthorized,
        ),
    )
    monkeypatch.setenv("SIA_ENABLE_STAGED_MUTATION", "1")
    req = await request_pull_request(
        "acme", "widgets", PullRequestCreateRequest(title="x", head="h", base="main")
    )
    await decide_pull_request(
        "acme", "widgets", req["id"], ExternalActionDecisionRequest(approved=True)
    )
    with pytest.raises(HTTPException) as exc_info:
        await execute_pull_request("acme", "widgets", req["id"])
    assert exc_info.value.status_code == 422


async def test_mutation_blocked_without_staged_mutation_env(monkeypatch, stub_github):
    """Real PR creation stays off unless the operator explicitly opts in -
    matches every other connector's _mutation_allowed() guard."""
    monkeypatch.delenv("SIA_ENABLE_STAGED_MUTATION", raising=False)
    monkeypatch.setattr(
        server_main, "_github_connector",
        lambda: GitHubConnector(
            EgressGuard(NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])),
            token="ghp_faketoken", base_url=stub_github,
        ),
    )
    req = await request_pull_request(
        "acme", "widgets", PullRequestCreateRequest(title="x", head="h", base="main")
    )
    await decide_pull_request(
        "acme", "widgets", req["id"], ExternalActionDecisionRequest(approved=True)
    )
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        await execute_pull_request("acme", "widgets", req["id"])
    assert exc_info.value.status_code == 422
    assert "staged mutation" in str(exc_info.value.detail).lower() or "disabled" in str(exc_info.value.detail).lower()
