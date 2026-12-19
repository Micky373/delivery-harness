"""The harness's own GitHub identity: creates product repositories, issues and commits.

Everything here acts as the BOT account in HARNESS_GH_USER / HARNESS_GH_TOKEN, never as a person.
Commits go through the contents API, so each one is authored by the bot and returns its commit sha
(which RELEASES.md and the ledger quote). Standard library only.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

API = "https://api.github.com"


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status


def _default_transport(method: str, url: str, token: str, body: dict | None) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "User-Agent": "delivery-harness", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"message": raw.decode(errors="replace")[:200]}


class GitHub:
    def __init__(self, user: str | None = None, token: str | None = None,
                 transport: Callable[[str, str, str, dict | None], tuple[int, Any]] = _default_transport) -> None:
        self.user = user or os.environ["HARNESS_GH_USER"]
        self._token = token or os.environ["HARNESS_GH_TOKEN"]
        self._send = transport

    def _call(self, method: str, path: str, body: dict | None = None, ok: tuple[int, ...] = (200, 201)) -> Any:
        status, data = self._send(method, f"{API}{path}", self._token, body)
        if status not in ok:
            raise GitHubError(status, str((data or {}).get("message", data))[:200])
        return data

    # -- repositories ----------------------------------------------------------------------

    def ensure_repo(self, name: str, description: str, private: bool = False) -> str:
        """Create the repository if it is missing; return its web url. Safe to call twice."""
        status, _ = self._send("GET", f"{API}/repos/{self.user}/{name}", self._token, None)
        if status != 200:
            self._call("POST", "/user/repos", {"name": name, "description": description[:300],
                                              "private": private, "auto_init": True})
        return f"https://github.com/{self.user}/{name}"

    # -- issues ------------------------------------------------------------------------------

    def create_issue(self, repo: str, title: str, body: str) -> int:
        return int(self._call("POST", f"/repos/{self.user}/{repo}/issues", {"title": title[:200], "body": body})["number"])

    def close_issue(self, repo: str, number: int, comment: str) -> None:
        self._call("POST", f"/repos/{self.user}/{repo}/issues/{number}/comments", {"body": comment})
        self._call("PATCH", f"/repos/{self.user}/{repo}/issues/{number}", {"state": "closed"})

    # -- commits -----------------------------------------------------------------------------

    def put_file(self, repo: str, path: str, text: str, message: str) -> str:
        """Create or update one file in one commit; return the commit sha."""
        url = f"/repos/{self.user}/{repo}/contents/{path}"
        status, current = self._send("GET", f"{API}{url}", self._token, None)
        body: dict[str, Any] = {"message": message, "content": base64.b64encode(text.encode()).decode()}
        if status == 200 and isinstance(current, dict) and current.get("sha"):
            body["sha"] = current["sha"]  # update, not create
        return str(self._call("PUT", url, body)["commit"]["sha"])

    def head_sha(self, repo: str) -> str:
        return str(self._call("GET", f"/repos/{self.user}/{repo}/commits/HEAD")["sha"])

    def commit_exists(self, repo: str, sha: str) -> bool:
        status, _ = self._send("GET", f"{API}/repos/{self.user}/{repo}/commits/{sha}", self._token, None)
        return status == 200
