"""GitHub connector (WP-06): patch -> pull request, under the existing
security stack.

Auth: a Personal Access Token (PAT), not a full OAuth authorize-redirect
flow. Registering a GitHub OAuth App requires a human with a GitHub
account to obtain a client_id/secret through GitHub's own UI - not
something obtainable in an unattended session. A PAT achieves the same
functional outcome (SIA acts as the operator against their own repos) for
single-operator deployments. Upgrading to full OAuth later is a contained
change: swap this class's auth-header source, nothing else (contract, gating,
storage) changes.

Contract note (docs/modules/connectors.md's own recommendation): this is a
NEW, parallel contract - RepoConnector - not an extension of
SupportConnector. The method shapes (list repos, open a PR) don't overlap
with the ticketing domain's fetch_tickets/get_order/post_note at all.

Every mutation (opening a PR) MUST go through ExternalActionBridge.mutate,
never called directly - see server/main.py's /api/repos/.../pulls/*
endpoints for the request -> approve -> execute flow, mirroring the
existing support-domain external-action pattern exactly.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any

from sia.core.action_control import EgressGuard


class RepoConnector:
    """Contract both a real and (future) simulated repo-hosting adapter
    implement - parity surface, same shape as SupportConnector."""

    async def list_repos(self) -> list[dict]:
        raise NotImplementedError

    async def create_pull_request(
        self, *, owner: str, repo: str, title: str, head: str, base: str, body: str = ""
    ) -> dict:
        raise NotImplementedError


class GitHubConnectorError(RuntimeError):
    pass


class GitHubConnector(RepoConnector):
    """Real GitHub REST API v3 adapter, PAT-authenticated."""

    def __init__(self, guard: EgressGuard, token: str, base_url: str = "https://api.github.com") -> None:
        self.guard = guard
        self.token = token
        self.base_url = base_url.rstrip("/")

    def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        self.guard.check(url, method, data_class="operational")
        req = urllib.request.Request(
            url,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(req, data=data, timeout=30) as resp:
                payload = resp.read().decode()
        except urllib.error.HTTPError as err:
            detail = err.read().decode(errors="replace")
            raise GitHubConnectorError(f"GitHub API {err.code}: {detail}") from err
        return json.loads(payload) if payload.strip() else {}

    async def list_repos(self) -> list[dict]:
        raw = await asyncio.to_thread(self._request, "GET", "/user/repos?per_page=100&sort=updated")
        return [
            {
                "full_name": r["full_name"],
                "private": r.get("private", False),
                "default_branch": r.get("default_branch", "main"),
            }
            for r in raw
        ]

    async def create_pull_request(
        self, *, owner: str, repo: str, title: str, head: str, base: str, body: str = ""
    ) -> dict:
        raw = await asyncio.to_thread(
            self._request,
            "POST",
            f"/repos/{owner}/{repo}/pulls",
            {"title": title, "head": head, "base": base, "body": body},
        )
        return {"number": raw["number"], "html_url": raw["html_url"], "state": raw["state"]}
