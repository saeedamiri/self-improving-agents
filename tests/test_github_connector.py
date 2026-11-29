"""WP-06: GitHubConnector against a REAL local HTTP socket shaped like
GitHub's REST API - never github.com itself (no real credentials
available in this environment). Mirrors the exact stub-server pattern
already established in tests/test_stage6_security.py for the support
connector (contract parity: simulated vs real local socket)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sia.core.action_control import EgressGuard, NetworkScope
from sia.plugins.connectors.github import GitHubConnector, GitHubConnectorError

RECEIVED: list[dict] = []


class _StubGitHub(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        RECEIVED.append({"method": "GET", "path": self.path,
                          "auth": self.headers.get("Authorization")})
        if self.path.startswith("/user/repos"):
            self._json([
                {"full_name": "acme/widgets", "private": True, "default_branch": "main"},
                {"full_name": "acme/tools", "private": False, "default_branch": "develop"},
            ])
        else:
            self._json({"message": "Not Found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        RECEIVED.append({"method": "POST", "path": self.path, "body": body,
                          "auth": self.headers.get("Authorization")})
        if self.path == "/repos/acme/widgets/pulls":
            self._json({"number": 42, "html_url": "https://github.com/acme/widgets/pull/42",
                        "state": "open"}, 201)
        elif self.path == "/repos/acme/private-repo/pulls":
            self._json({"message": "Bad credentials"}, 401)
        else:
            self._json({"message": "Not Found"}, 404)

    def log_message(self, *args):  # silence
        pass


@pytest.fixture()
def stub_github():
    RECEIVED.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubGitHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _connector(stub_github: str) -> GitHubConnector:
    scope = NetworkScope(allowed_hosts=["127.0.0.1"], allowed_methods=["GET", "POST"])
    return GitHubConnector(EgressGuard(scope), token="ghp_faketoken123", base_url=stub_github)


async def test_list_repos_real_http(stub_github):
    connector = _connector(stub_github)
    repos = await connector.list_repos()
    assert repos == [
        {"full_name": "acme/widgets", "private": True, "default_branch": "main"},
        {"full_name": "acme/tools", "private": False, "default_branch": "develop"},
    ]
    assert RECEIVED[-1]["auth"] == "Bearer ghp_faketoken123"


async def test_create_pull_request_real_http(stub_github):
    connector = _connector(stub_github)
    result = await connector.create_pull_request(
        owner="acme", repo="widgets", title="Fix bug", head="fix-branch", base="main",
        body="See run evidence for details.",
    )
    assert result == {"number": 42, "html_url": "https://github.com/acme/widgets/pull/42",
                       "state": "open"}
    sent = RECEIVED[-1]
    assert sent["method"] == "POST"
    assert sent["path"] == "/repos/acme/widgets/pulls"
    assert sent["body"] == {"title": "Fix bug", "head": "fix-branch", "base": "main",
                             "body": "See run evidence for details."}


async def test_bad_credentials_raises_typed_error(stub_github):
    """Matches the WP-02/WP-03 principle: failures surface as typed
    errors, never a hang or a silent no-op."""
    connector = _connector(stub_github)
    with pytest.raises(GitHubConnectorError, match="401"):
        await connector.create_pull_request(
            owner="acme", repo="private-repo", title="x", head="h", base="main"
        )


async def test_egress_guard_blocks_disallowed_host(stub_github):
    """The connector cannot be used to reach a host outside its configured
    scope, even if the caller passes a matching-looking base_url."""
    scope = NetworkScope(allowed_hosts=["example.invalid"], allowed_methods=["GET", "POST"])
    connector = GitHubConnector(EgressGuard(scope), token="t", base_url=stub_github)
    with pytest.raises(PermissionError):
        await connector.list_repos()
