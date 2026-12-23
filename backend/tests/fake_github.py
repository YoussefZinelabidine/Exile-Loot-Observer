"""An in-memory GitHub releases API for the publisher tests (MockTransport, no network)."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

REPO = "owner/elo-data"
UPLOADS = "https://uploads.github.com"


@dataclass
class FakeGitHub:
    """Release ``snapshot`` with assets; every request goes to ``log`` as ``(METHOD, key)``."""

    release_exists: bool = False
    assets: dict[int, dict] = field(default_factory=dict)  # id -> {name, data}
    log: list[tuple[str, str]] = field(default_factory=list)
    headers_seen: list[httpx.Headers] = field(default_factory=list)
    # failure injection: called with (method, key); a returned response replaces the real answer
    inject: Callable[[str, str], httpx.Response | None] | None = None
    _next_id: int = 100

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle), follow_redirects=True)

    def names(self) -> list[str]:
        return sorted(a["name"] for a in self.assets.values())

    def by_name(self, name: str) -> bytes:
        return next(a["data"] for a in self.assets.values() if a["name"] == name)

    def put(self, name: str, data: bytes, state: str = "uploaded") -> int:
        self._next_id += 1
        self.assets[self._next_id] = {"name": name, "data": data, "state": state}
        return self._next_id

    def _release(self) -> dict:
        return {
            "id": 7,
            "tag_name": "snapshot",
            "upload_url": f"{UPLOADS}/repos/{REPO}/releases/7/assets{{?name,label}}",
            "assets": [
                {
                    "id": i,
                    "name": a["name"],
                    "size": len(a["data"]),
                    "state": a.get("state", "uploaded"),
                }
                for i, a in self.assets.items()
            ],
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.headers_seen.append(request.headers)
        path = request.url.path
        method = request.method
        if method == "POST" and request.url.host == "uploads.github.com":
            key = f"upload {request.url.params['name']}"
        else:
            key = re.sub(r"/repos/[^/]+/[^/]+", "", path)
        self.log.append((method, key))
        if self.inject is not None:
            replaced = self.inject(method, key)
            if replaced is not None:
                return replaced
        if method == "GET" and path.endswith("/releases/tags/snapshot"):
            if not self.release_exists:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=self._release())
        if method == "POST" and path.endswith("/releases"):
            self.release_exists = True
            return httpx.Response(201, json=self._release())
        if method == "GET" and re.search(r"/releases/\d+$", path):
            return httpx.Response(200, json=self._release())
        if method == "POST" and request.url.host == "uploads.github.com":
            name = request.url.params["name"]
            if any(a["name"] == name for a in self.assets.values()):
                return httpx.Response(422, json={"errors": [{"code": "already_exists"}]})
            return httpx.Response(201, json={"id": self.put(name, request.content), "name": name})
        asset = re.search(r"/releases/assets/(\d+)$", path)
        if asset:
            asset_id = int(asset.group(1))
            if method == "GET":
                if asset_id not in self.assets:
                    return httpx.Response(404)
                return httpx.Response(200, content=self.assets[asset_id]["data"])
            if method == "DELETE":
                self.assets.pop(asset_id, None)
                return httpx.Response(204)
            if method == "PATCH":
                name = json.loads(request.content)["name"]
                if any(a["name"] == name for a in self.assets.values()):
                    return httpx.Response(422)
                self.assets[asset_id]["name"] = name
                return httpx.Response(200, json={"id": asset_id, "name": name})
        return httpx.Response(500, json={"message": f"unhandled {method} {path}"})
