"""GGG responses in the recorded shapes (first live smoke test, 2026-11-29), plus loaders for the
sanitised recordings in `fixtures/recordings/`."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from backend.crawler.http_client import SafeHttpClient
from backend.crawler.state import CrawlerStateStore

RECORDINGS_DIR = Path(__file__).parent / "fixtures" / "recordings"

LADDER_HEADERS = {
    "X-Rate-Limit-Policy": "ladder-view",
    "X-Rate-Limit-Rules": "Ip",
    "X-Rate-Limit-Ip": "5:5:10,10:10:30,15:10:300",
    "X-Rate-Limit-Ip-State": "1:5:0,1:10:0,1:10:0",
}
ITEMS_RATE_LIMIT = "30:60:120,90:1800:600,180:7200:3600"
PASSIVES_RATE_LIMIT = "15:60:120,90:1800:600,180:7200:3600"


def recording(name: str) -> dict[str, Any]:
    """Load a recorded response: `{url, params, status, headers, body}` (name without `.json`)."""
    return json.loads((RECORDINGS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def synthetic_id(n: int) -> str:
    """The synthetic 64-hex id used in the recordings: sha256 of `fixture-<n>`."""
    return hashlib.sha256(f"fixture-{n}".encode()).hexdigest()


SYNTHETIC_IDS = frozenset(synthetic_id(n) for n in range(1, 1000))


_CHALLENGE = {"id": "Coven", "current": True}
_PERMANENT = {"id": "Standard"}


def league(
    id: str,
    *,
    end_at: str | None = None,
    rules: tuple[str, ...] = (),
    realm: str = "pc",
    start_at: str | None = "2026-11-20T20:00:00Z",
    category: dict | None = _CHALLENGE,
) -> dict:
    """A league entry as GGG sends it: `endAt` is null even for challenge leagues; challenge
    leagues carry `category {id, current: true}`, permanent ones `{id: "Standard"}`.
    Pass `category=None` to leave the key out."""
    data: dict[str, Any] = {
        "id": id,
        "realm": realm,
        "endAt": end_at,
        "rules": [{"id": r, "name": r, "description": r} for r in rules],
    }
    if category is not None:
        data["category"] = dict(category)
    if start_at is not None:
        data["startAt"] = start_at
    return data


def standard_leagues(
    challenge: str = "Covens", start_at: str | None = "2026-11-20T20:00:00Z"
) -> list[dict]:
    return [
        league("Standard", category=_PERMANENT, start_at=None),
        league("Hardcore", rules=("Hardcore",), category=_PERMANENT, start_at=None),
        league("SSF Standard", rules=("NoParties",), category=_PERMANENT, start_at=None),
        league(challenge, start_at=start_at),
        league(f"Hardcore {challenge}", rules=("Hardcore",)),
        league(f"SSF {challenge}", rules=("NoParties",)),
        league(f"HC SSF {challenge}", rules=("Hardcore", "NoParties")),
        league("Ruthless", rules=("HardMode",), category=_PERMANENT, start_at=None),
        league(f"Ruthless {challenge}", rules=("HardMode",)),
    ]


def ladder_entry(rank: int, *, public: bool = True, experience: int | None = None, **kw) -> dict:
    entry = {
        "rank": rank,
        "dead": False,
        "character": {
            "id": kw.get("cid", f"char{rank:05d}"),
            "name": kw.get("name", f"Hero{rank}"),
            "level": kw.get("level", 95),
            "class": kw.get("cls", "Necromancer"),
            "experience": experience if experience is not None else 1_000_000 - rank,
        },
        "account": {"name": kw.get("account", f"Account{rank}#1234")},
    }
    if public:
        entry["public"] = True
    return entry


def ladder_page(entries: list[dict], total: int | None = None) -> dict:
    return {"total": len(entries) if total is None else total, "entries": entries}


def make_client(
    store: CrawlerStateStore,
    clock,
    handler: Callable[[httpx.Request], httpx.Response],
    alerts: list[str] | None = None,
) -> SafeHttpClient:
    sink = alerts if alerts is not None else []
    return SafeHttpClient.create(
        store,
        clock=clock,
        sleep=clock.sleep,
        version="1.0",
        contact_email="project@example.org",
        project_url="https://example.org/elo",
        transport=httpx.MockTransport(handler),
        alert=lambda msg, **kw: sink.append(msg),
    )


def json_response(body, status: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers={**LADDER_HEADERS, **(headers or {})})


def char_response(path: str, body, status: int = 200) -> httpx.Response:
    """A character-window response carrying the rate-limit policy that matches its endpoint."""
    policy = (
        "backend-item-request-limit"
        if path.endswith("get-items")
        else "backend-character-request-limit"
    )
    headers = {
        "X-Rate-Limit-Policy": policy,
        "X-Rate-Limit-Rules": "Ip",
        "X-Rate-Limit-Ip": ITEMS_RATE_LIMIT if "item" in policy else PASSIVES_RATE_LIMIT,
        "X-Rate-Limit-Ip-State": "1:60:0,1:1800:0,1:7200:0",
    }
    if isinstance(body, (bytes, str)):
        return httpx.Response(status, content=body, headers=headers)
    return httpx.Response(status, json=body, headers=headers)
