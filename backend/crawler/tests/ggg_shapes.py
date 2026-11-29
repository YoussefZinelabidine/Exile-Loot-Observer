"""Hand-written GGG responses in the documented shapes (replace with recordings later)."""

from collections.abc import Callable

import httpx

from backend.crawler.http_client import SafeHttpClient
from backend.crawler.state import CrawlerStateStore

LADDER_HEADERS = {
    "X-Rate-Limit-Policy": "ladder-view",
    "X-Rate-Limit-Rules": "Ip",
    "X-Rate-Limit-Ip": "5:5:10,10:10:60",
    "X-Rate-Limit-Ip-State": "1:5:0,1:10:0",
}


def league(
    id: str,
    *,
    end_at: str | None = "2027-03-01T20:00:00Z",
    rules: tuple[str, ...] = (),
    realm: str = "pc",
    start_at: str | None = "2026-11-20T20:00:00Z",
) -> dict:
    data = {
        "id": id,
        "realm": realm,
        "endAt": end_at,
        "rules": [{"id": r, "name": r, "description": r} for r in rules],
    }
    if start_at is not None:
        data["startAt"] = start_at
    return data


def standard_leagues(
    challenge: str = "Covens", start_at: str | None = "2026-11-20T20:00:00Z"
) -> list[dict]:
    return [
        league("Standard", end_at=None),
        league("Hardcore", end_at=None, rules=("Hardcore",)),
        league("SSF Standard", end_at=None, rules=("NoParties",)),
        league(challenge, start_at=start_at),
        league(f"Hardcore {challenge}", rules=("Hardcore",)),
        league(f"SSF {challenge}", rules=("NoParties",)),
        league(f"HC SSF {challenge}", rules=("Hardcore", "NoParties")),
        league("Ruthless", end_at=None, rules=("HardMode",)),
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
    hits = "30:60:60,90:1800:300,180:7200:1800" if "item" in policy else "15:60:60,90:1800:300"
    headers = {
        "X-Rate-Limit-Policy": policy,
        "X-Rate-Limit-Rules": "Ip",
        "X-Rate-Limit-Ip": hits,
        "X-Rate-Limit-Ip-State": "1:60:0,1:1800:0" + (",1:7200:0" if "item" in policy else ""),
    }
    if isinstance(body, (bytes, str)):
        return httpx.Response(status, content=body, headers=headers)
    return httpx.Response(status, json=body, headers=headers)
