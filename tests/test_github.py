import base64

from github import GitHub, GitHubError


class FakeGitHub:
    """Remembers repos, issues and files like the real API, so we can test the calls the harness makes."""
    def __init__(self):
        self.repos, self.issues, self.files, self.calls = set(), [], {}, []

    def __call__(self, method, url, token, body):
        self.calls.append((method, url))
        assert token == "tok"
        path = url.removeprefix("https://api.github.com")
        if method == "GET" and path.startswith("/repos/bot/") and "/contents/" not in path and "/commits" not in path:
            return (200, {}) if path.split("/")[3] in self.repos else (404, {"message": "Not Found"})
        if method == "POST" and path == "/user/repos":
            self.repos.add(body["name"]); return 201, {}
        if method == "POST" and path.endswith("/issues"):
            self.issues.append(body); return 201, {"number": len(self.issues)}
        if method == "POST" and path.endswith("/comments"):
            return 201, {}
        if method == "PATCH" and "/issues/" in path:
            return 200, {}
        if "/contents/" in path:
            if method == "GET":
                return (200, {"sha": "old"}) if path in self.files else (404, {})
            self.files[path] = base64.b64decode(body["content"]).decode()
            return 201, {"commit": {"sha": f"sha{len(self.files)}{'u' if 'sha' in body else 'c'}"}}
        return 404, {"message": "unexpected " + path}


def gh():
    fake = FakeGitHub()
    return GitHub("bot", "tok", transport=fake), fake


def test_ensure_repo_is_idempotent_and_returns_the_url():
    g, fake = gh()
    assert g.ensure_repo("larkspur-desk", "Box desk") == "https://github.com/bot/larkspur-desk"
    g.ensure_repo("larkspur-desk", "Box desk")
    assert [c for c in fake.calls if c[0] == "POST"] == [("POST", "https://api.github.com/user/repos")]


def test_issue_numbers_and_commits_return_shas():
    g, fake = gh()
    g.ensure_repo("r", "d")
    assert g.create_issue("r", "Add mold", "why") == 1
    first = g.put_file("r", "mold.json", "{}", "Add mold (closes #1)")
    again = g.put_file("r", "mold.json", '{"a":1}', "Update mold")
    assert first.endswith("c") and again.endswith("u")  # created, then updated in place
    assert fake.files["/repos/bot/r/contents/mold.json"] == '{"a":1}'


def test_api_errors_raise_with_status():
    g = GitHub("bot", "tok", transport=lambda *a: (403, {"message": "forbidden"}))
    try:
        g.create_issue("r", "t", "b")
    except GitHubError as exc:
        assert exc.status == 403
    else:
        raise AssertionError("expected GitHubError")
