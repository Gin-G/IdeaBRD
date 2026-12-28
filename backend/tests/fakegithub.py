"""A GitHub that holds repositories in memory and enforces the rules that bite.

Canned responses agree with whatever the code believes, which is how a broken
publisher once shipped with a green suite. So this keeps real state and refuses
what GitHub refuses: a stale file sha, a branch moved from anywhere but its
head, any git write to a repo with no commits, and a private repo to a token
that wasn't given it (as a 404, like the real one). ``lag`` makes reads return
the previous state for a while, which GitHub also does.
"""

from __future__ import annotations

import base64
import itertools
import json
import re
from dataclasses import dataclass, field

import httpx

from app.store import blob_sha

API = "https://api.github.com"


@dataclass
class Repo:
    name: str
    files: dict[str, bytes] = field(default_factory=dict)
    tokens: set[str] = field(default_factory=lambda: {"tok"})
    private: bool = True
    branch: str = "main"
    head: str | None = "c0"
    messages: list[str] = field(default_factory=list)
    issues: dict[int, dict] = field(default_factory=dict)
    pulls: list[dict] = field(default_factory=list)
    history: dict[str, dict[str, bytes]] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)
    read_only: bool = False
    down: bool = False
    # Reads still to be answered from before the last write.
    lag: int = 0
    before: tuple[str | None, dict[str, bytes]] | None = None

    def __post_init__(self):
        if self.head:
            self.history[self.head] = dict(self.files)
        self.blobs.update({blob_sha(d): d for d in self.files.values()})

    def text(self, path: str) -> str:
        return self.files[path].decode()

    def commit(self, sha: str, files: dict[str, bytes], message: str) -> None:
        self.before = (self.head, dict(self.files))
        self.head, self.files = sha, dict(files)
        self.history[sha] = dict(files)
        self.blobs.update({blob_sha(d): d for d in files.values()})
        self.messages.append(message)

    def seen(self) -> tuple[str | None, dict[str, bytes]]:
        if self.lag > 0 and self.before is not None:
            self.lag -= 1
            return self.before
        return self.head, self.files


class FakeGitHub:
    def __init__(self) -> None:
        self.repos: dict[str, Repo] = {}
        self.logins = {"tok": "octocat"}
        self.scopes = "repo, read:org"
        self.orgs = ["acme"]
        self.calls: list[tuple[str, str]] = []
        self._ids = itertools.count(1)
        self._trees: dict[str, dict[str, bytes]] = {}
        self._commits: dict[str, tuple[str, dict[str, bytes], str]] = {}
        # Called just before a write is judged: somebody else getting in first.
        self.on_write = None

    def add(self, name: str, files: dict[str, str | bytes] | None = None, **kw) -> Repo:
        raw = {p: d.encode() if isinstance(d, str) else d for p, d in (files or {}).items()}
        repo = Repo(name=name, files=raw, **kw)
        self.repos[name.lower()] = repo
        return repo

    def push(self, repo: Repo, path: str, text: str | None) -> str:
        """A commit made by somebody else."""
        files = dict(repo.files)
        if text is None:
            files.pop(path, None)
        else:
            files[path] = text.encode()
        sha = f"c{next(self._ids)}"
        repo.commit(sha, files, "theirs")
        return sha

    def install(self, router) -> None:
        router.route(url__startswith=API).mock(side_effect=self.handle)

    def writes(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] != "GET"]

    # ---- the API ----

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.calls.append((method, path))
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        body = json.loads(request.content) if request.content else {}
        if token not in self.logins:
            return self._no(401, "Bad credentials")
        if path == "/user":
            return httpx.Response(
                200, json={"login": self.logins[token]}, headers={"X-OAuth-Scopes": self.scopes}
            )
        if path == "/user/orgs":
            return httpx.Response(200, json=[{"login": o} for o in self.orgs])
        if m := re.fullmatch(r"/user/repos|/orgs/([^/]+)/repos", path):
            return self._create(m[1] or self.logins[token], token, body)
        m = re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", path)
        repo = self.repos.get(m[1].lower()) if m else None
        if repo is None or (repo.private and token not in repo.tokens):
            return self._no(404, "Not Found")
        if repo.down:
            return self._no(503, "Unavailable")
        if method != "GET":
            if repo.read_only or token not in repo.tokens:
                return self._no(403, "Resource not accessible")
            if self.on_write:
                hook, self.on_write = self.on_write, None
                hook()
        return self._repo(repo, method, m[2] or "", body, request)

    @staticmethod
    def _no(code: int, message: str) -> httpx.Response:
        return httpx.Response(code, json={"message": message})

    def _create(self, owner: str, token: str, body: dict) -> httpx.Response:
        name = f"{owner}/{body['name']}"
        if name.lower() in self.repos:
            return httpx.Response(
                422, json={"errors": [{"message": "name already exists on this account"}]}
            )
        readme = f"# {body['name']}\n"
        if body.get("description"):
            readme += f"{body['description']}\n"
        self.add(name, {"README.md": readme}, tokens={token}, private=body["private"])
        return httpx.Response(201, json={"full_name": name, "default_branch": "main"})

    def _repo(self, repo: Repo, method, path, body, request) -> httpx.Response:
        if path == "":
            return httpx.Response(
                200,
                json={
                    "full_name": repo.name,
                    "html_url": f"https://github.com/{repo.name}",
                    "private": repo.private,
                    "default_branch": repo.branch,
                    "stargazers_count": 3,
                },
            )
        if path == "/commits":
            return httpx.Response(200, json=[{"commit": {"message": "latest\n\nbody"}}])
        if path == "/pulls":
            return httpx.Response(200, json=repo.pulls)
        if path.startswith("/issues"):
            return self._issues(repo, method, path, body, request)
        if path.startswith("/contents/"):
            return self._contents(repo, method, path.removeprefix("/contents/"), body)
        return self._git(repo, method, path, body)

    def _contents(self, repo: Repo, method, path, body) -> httpx.Response:
        if method == "GET":
            _, files = repo.seen()
            if path == "":
                return httpx.Response(
                    200,
                    json=[
                        {"name": p, "type": "file", "sha": blob_sha(d), "size": len(d)}
                        for p, d in files.items()
                        if "/" not in p
                    ],
                )
            if path not in files:
                return self._no(404, "Not Found")
            data = files[path]
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "sha": blob_sha(data),
                    "content": base64.b64encode(data).decode(),
                },
            )
        current = blob_sha(repo.files[path]) if path in repo.files else None
        if body.get("sha") != current:
            return self._no(409 if body.get("sha") else 422, f"{path} does not match")
        files = dict(repo.files)
        if method == "DELETE":
            del files[path]
        else:
            files[path] = base64.b64decode(body["content"])
        repo.commit(f"c{next(self._ids)}", files, body["message"])
        if method == "DELETE":
            return httpx.Response(200, json={"content": None})
        return httpx.Response(200, json={"content": {"sha": blob_sha(files[path])}})

    def _git(self, repo: Repo, method, path, body) -> httpx.Response:
        if repo.head is None:
            return self._no(409, "Git Repository is empty.")
        if path.startswith("/git/ref/heads/"):
            head, _ = repo.seen()
            return httpx.Response(200, json={"object": {"sha": head}})
        if method == "GET" and path.startswith("/git/trees/"):
            files = repo.history.get(path.rsplit("/", 1)[1])
            if files is None:
                return self._no(404, "Not Found")
            return httpx.Response(
                200,
                json={
                    "truncated": False,
                    "tree": [
                        {"path": p, "type": "blob", "sha": blob_sha(d)} for p, d in files.items()
                    ],
                },
            )
        if method == "GET" and path.startswith("/git/blobs/"):
            data = repo.blobs.get(path.rsplit("/", 1)[1])
            if data is None:
                return self._no(404, "Not Found")
            return httpx.Response(
                200, json={"encoding": "base64", "content": base64.b64encode(data).decode()}
            )
        if path == "/git/blobs":
            data = base64.b64decode(body["content"])
            repo.blobs[blob_sha(data)] = data
            return httpx.Response(201, json={"sha": blob_sha(data)})
        if path == "/git/trees":
            files = dict(repo.history[body["base_tree"]])
            for entry in body["tree"]:
                if entry["sha"] is None:
                    if entry["path"] not in files:
                        return self._no(422, "GitRPC::BadObjectState")
                    del files[entry["path"]]
                else:
                    files[entry["path"]] = repo.blobs[entry["sha"]]
            sha = f"t{next(self._ids)}"
            self._trees[sha] = files
            return httpx.Response(201, json={"sha": sha})
        if path == "/git/commits":
            sha = f"c{next(self._ids)}"
            self._commits[sha] = (body["parents"][0], self._trees[body["tree"]], body["message"])
            return httpx.Response(201, json={"sha": sha})
        if method == "PATCH" and path.startswith("/git/refs/heads/"):
            parent, files, message = self._commits[body["sha"]]
            if parent != repo.head or body.get("force"):
                return self._no(422, "Update is not a fast forward")
            repo.commit(body["sha"], files, message)
            return httpx.Response(200, json={"object": {"sha": repo.head}})
        raise AssertionError(f"FakeGitHub has no {method} {path}")

    def _issues(self, repo: Repo, method, path, body, request) -> httpx.Response:
        if method == "GET":
            page = int(request.url.params.get("page", 1))
            size = int(request.url.params.get("per_page", 30))
            state = request.url.params.get("state", "open")
            found = [
                i
                for _, i in sorted(repo.issues.items(), reverse=True)
                if state in ("all", i["state"])
            ]
            return httpx.Response(200, json=found[(page - 1) * size : page * size])
        if method == "POST":
            number = max(repo.issues, default=0) + 1
            repo.issues[number] = issue(repo.name, number, body["title"])
            return httpx.Response(201, json=repo.issues[number])
        number = int(path.rsplit("/", 1)[1])
        if number not in repo.issues:
            return self._no(404, "Not Found")
        repo.issues[number].update(body)
        return httpx.Response(200, json=repo.issues[number])


def issue(repo: str, number: int, title: str, state: str = "open", **kw) -> dict:
    return {
        "number": number,
        "title": title,
        "state": state,
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "labels": [],
        "comments": 0,
        **kw,
    }
