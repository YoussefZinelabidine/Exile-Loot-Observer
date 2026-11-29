"""First live smoke test: `python -m backend.crawler.smoke --out <dir>`.

For the owner / orchestrator only, run after explicit approval; no code path may import this
module (a test checks that) and the tests never run it against GGG.

Do not run it within the first 48 hours of a league launch (the crawler itself pauses then):
right after the league pick the run stops, sending no ladder or character request, when the picked
league has no start date or started less than 48 hours ago (`summary.json` is still written).

It sends AT MOST 6 requests through the safe client (Postgres state store from the settings):
1 leagues request, 1 ladder page (offset 0, limit 200) for the picked league, and `get-items` plus
`get-passive-skills` for the first 2 public characters on that page. A hard-coded counter refuses
a 7th request (and any request beyond the per-endpoint caps). It stops at the first refusal,
error, non-200 answer or unexpected shape and never retries.

It writes only the crawler state tables (limiter, budget, breaker): no `leagues` or `characters`
rows. Responses are saved to `<dir>` as JSON (status, rate-limit headers, body) with every account
name replaced by `Account<n>#0000` and every character name by `Char<n>` BEFORE anything is written;
a file that still contains a plain name of the two fetched characters is not written at all.
`summary.json` lists the policies seen per endpoint and whether the shapes match our assumptions.
"""

import argparse
import json
import logging
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote, quote_plus

import httpx

from backend.crawler.clock import Clock, system_clock
from backend.crawler.endpoints import resolve_endpoint
from backend.crawler.errors import CrawlerError, UnexpectedResponseError
from backend.crawler.fetcher import ITEMS_URL, PASSIVES_URL
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.ladder import LADDER_URL, PAGE_SIZE, _parse_entry
from backend.crawler.leagues import (
    LEAGUES_URL,
    NEW_LEAGUE_PAUSE,
    LeaguePickError,
    parse_leagues,
    pick_league,
)
from backend.crawler.logsetup import configure_logging
from backend.crawler.state import CrawlerStateStore

logger = logging.getLogger(__name__)

# Hard caps. Changing them means changing the code on purpose.
MAX_REQUESTS: Final[int] = 6
MAX_CHARACTERS: Final[int] = 2
_ENDPOINT_CAPS: Final[dict[str, int]] = {
    LEAGUES_URL: 1,
    LADDER_URL: 1,
    ITEMS_URL: MAX_CHARACTERS,
    PASSIVES_URL: MAX_CHARACTERS,
}
_NAMES: Final[dict[str, str]] = {
    LEAGUES_URL: "leagues",
    LADDER_URL: "ladder",
    ITEMS_URL: "items",
    PASSIVES_URL: "passives",
}
_FALLBACK_PLACEHOLDER: Final[str] = "Name0"
_KEPT_HEADER_PREFIXES: Final[tuple[str, ...]] = ("x-rate-limit-", "retry-after")


class SmokeCapError(CrawlerError):
    """A request beyond the hard caps was attempted; it was not sent."""


class SmokeSanitiseError(CrawlerError):
    """A saved file would still contain a plain account or character name."""


class _CappedClient:
    """Counts requests and refuses any beyond the caps, before they reach the client."""

    def __init__(self, client: SafeHttpClient) -> None:
        self._client = client
        self.total = 0
        self._per_url: dict[str, int] = {}

    def get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        used = self._per_url.get(url, 0)
        if url not in _ENDPOINT_CAPS or used >= _ENDPOINT_CAPS[url] or self.total >= MAX_REQUESTS:
            raise SmokeCapError(f"request cap reached; refusing to send to {url}")
        self.total += 1
        self._per_url[url] = used + 1
        return self._client.get(url, params=params)


def _type_name(value: Any) -> str:
    return type(value).__name__


def describe_shape(value: Any, depth: int = 2) -> Any:
    """Describe the shape of `value`: key names, value types and list lengths, never values."""
    if isinstance(value, dict):
        if depth <= 0:
            return {"type": "dict", "keys": sorted(str(k) for k in value)}
        return {
            "type": "dict",
            "keys": {str(k): describe_shape(v, depth - 1) for k, v in value.items()},
        }
    if isinstance(value, list):
        return {
            "type": "list",
            "length": len(value),
            "item_types": sorted({_type_name(v) for v in value}),
        }
    return {"type": _type_name(value)}


def _types_only(mapping: dict[str, Any], skip: set[str]) -> dict[str, str]:
    return {str(k): _type_name(v) for k, v in mapping.items() if k not in skip}


def _scalar(value: Any) -> Any:
    """Keep a harmless scalar (number, bool, null); anything else is reduced to its type."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return {"type": _type_name(value)}


class Sanitiser:
    """Replaces account and character names with placeholders.

    The names of the fetched characters are registered with their variants: the full account
    name, the part before `#`, the character name, and the URL-encoded forms. Scrubbing and the
    final check are case-insensitive.
    """

    def __init__(self) -> None:
        self.accounts: dict[str, str] = {}
        self.chars: dict[str, str] = {}
        self._used: list[str] = []  # plain names of the fetched characters (must never appear)
        self._variants: dict[str, str] = {}  # lower-cased variant -> placeholder
        self._pattern: re.Pattern[str] | None = None

    def account(self, name: str) -> str:
        return self.accounts.setdefault(name, f"Account{len(self.accounts) + 1}#0000")

    def char(self, name: str) -> str:
        return self.chars.setdefault(name, f"Char{len(self.chars) + 1}")

    def _add_variants(self, plain: str, placeholder: str) -> None:
        for form in {plain, quote(plain, safe=""), quote_plus(plain)}:
            if form:
                self._variants[form.casefold()] = placeholder
                self._used.append(form)
        self._pattern = None

    def register_used(self, account: str, character: str) -> None:
        placeholder = self.account(account)
        self._add_variants(account, placeholder)
        base = account.split("#", 1)[0]
        if base and base != account:
            self._add_variants(base, placeholder.split("#", 1)[0])
        self._add_variants(character, self.char(character))

    def _regex(self) -> re.Pattern[str] | None:
        if self._pattern is None and self._variants:
            longest_first = sorted(self._variants, key=len, reverse=True)
            self._pattern = re.compile("|".join(re.escape(v) for v in longest_first))
        return self._pattern

    def scrub(self, value: Any) -> Any:
        """Recursively replace every registered name (any case, any encoding), keys included."""
        if isinstance(value, str):
            pattern = self._regex()
            if pattern is None:
                return value
            # Match on the case-folded text (ß -> ss, ſ -> s, any case); a matching string is
            # returned folded, with each name replaced in a single pass.
            folded = value.casefold()
            if not pattern.search(folded):
                return value
            return pattern.sub(
                lambda m: self._variants.get(m.group(0), _FALLBACK_PLACEHOLDER), folded
            )
        if isinstance(value, list):
            return [self.scrub(v) for v in value]
        if isinstance(value, dict):
            return {self.scrub(k): self.scrub(v) for k, v in value.items()}
        return value

    def ladder_page(self, page: Any) -> Any:
        """Build the saved ladder document from an allowlist; names become placeholders.

        Kept: `total`, `cached_since`, and per entry `rank`, `public`, `dead`,
        `character.{id, level, class, experience}` and the placeholder names. Every other key is
        saved as its name and value type only. An unexpected shape (not an object with an
        `entries` list) is saved as a shape description, never as the body.
        """
        if not isinstance(page, dict) or not isinstance(page.get("entries"), list):
            return {"_unexpected_shape": describe_shape(page)}
        top_known = {"total", "cached_since", "cachedSince", "entries"}
        out: dict[str, Any] = {
            k: _scalar(page[k]) for k in ("total", "cached_since", "cachedSince") if k in page
        }
        out["_other_keys"] = _types_only(page, top_known)
        entries = []
        for raw in page["entries"]:
            if not isinstance(raw, dict):
                entries.append({"_unexpected_shape": describe_shape(raw)})
                continue
            entry: dict[str, Any] = {
                k: _scalar(raw[k]) for k in ("rank", "public", "dead") if k in raw
            }
            char = raw.get("character")
            if isinstance(char, dict):
                clean_char = {
                    k: (
                        char[k]
                        if isinstance(char.get(k), (str, int, float, bool))
                        else _scalar(char.get(k))
                    )
                    for k in ("id", "level", "class", "experience")
                    if k in char
                }
                if isinstance(char.get("name"), str):
                    clean_char["name"] = self.char(char["name"])
                clean_char["_other_keys"] = _types_only(
                    char, {"id", "level", "class", "experience", "name"}
                )
                entry["character"] = clean_char
            elif "character" in raw:
                entry["character"] = describe_shape(char)
            account = raw.get("account")
            if isinstance(account, dict):
                clean_account: dict[str, Any] = {"_other_keys": _types_only(account, {"name"})}
                if isinstance(account.get("name"), str):
                    clean_account["name"] = self.account(account["name"])
                entry["account"] = clean_account
            elif "account" in raw:
                entry["account"] = describe_shape(account)
            entry["_other_keys"] = _types_only(
                raw, {"rank", "public", "dead", "character", "account"}
            )
            entries.append(entry)
        out["entries"] = entries
        return out

    def assert_clean(self, document: Any) -> None:
        """Raise if a plain name of a fetched character is still in `document`."""
        as_text = json.dumps(document, ensure_ascii=False).casefold()
        as_ascii = json.dumps(document, ensure_ascii=True).casefold()
        for plain in self._used:
            low = plain.casefold()
            if low and (low in as_text or json.dumps(low)[1:-1] in as_ascii):
                raise SmokeSanitiseError("a plain account or character name would be written")
        known = set(self.accounts) | set(self.chars)
        for string in _strings(document):
            if string in known:
                raise SmokeSanitiseError("a plain name would be written")


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _strings(v)


def _kept_headers(response: httpx.Response) -> dict[str, str]:
    return {
        k: v for k, v in response.headers.items() if k.lower().startswith(_KEPT_HEADER_PREFIXES)
    }


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"_not_json": True, "_text_head": response.text[:500]}


@dataclass
class SmokeResult:
    """What the run did."""

    requests_sent: int = 0
    stopped_because: str | None = None
    files: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.stopped_because is None


def _write(out: Path, name: str, document: Any, san: Sanitiser, result: SmokeResult) -> None:
    san.assert_clean(document)
    (out / name).write_text(
        json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    result.files.append(name)


def _leagues_shape(body: Any) -> dict[str, Any]:
    is_list = isinstance(body, list)
    items = [x for x in body if isinstance(x, dict)] if is_list else []
    return {
        "is_list": is_list,
        "entries": len(items),
        "all_have_string_id": bool(items) and all(isinstance(x.get("id"), str) for x in items),
        "all_have_rules_list": bool(items) and all(isinstance(x.get("rules"), list) for x in items),
        "end_at_present_somewhere": any(x.get("endAt") for x in items),
        "start_at_present_in_all": bool(items) and all(bool(x.get("startAt")) for x in items),
        "keys_seen": sorted({k for x in items for k in x}),
    }


def _ladder_shape(body: Any) -> dict[str, Any]:
    is_obj = isinstance(body, dict)
    entries = body.get("entries") if is_obj else None
    ok_entries = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    return {
        "is_object": is_obj,
        "has_total_int": is_obj and isinstance(body.get("total"), int),
        "entries_is_list": isinstance(entries, list),
        "entries": len(ok_entries),
        "entry_keys_seen": sorted({k for e in ok_entries for k in e}),
        "public_true_seen": any(e.get("public") is True for e in ok_entries),
        "entries_without_public_flag": sum(1 for e in ok_entries if "public" not in e),
        "character_has_expected_fields": bool(ok_entries)
        and all(
            isinstance(e.get("character"), dict)
            and {"id", "name", "level", "class", "experience"} <= set(e["character"])
            for e in ok_entries
        ),
        "account_has_name": bool(ok_entries)
        and all(isinstance(e.get("account"), dict) and "name" in e["account"] for e in ok_entries),
    }


def run_smoke(client: SafeHttpClient, out_dir: Path, *, clock: Clock = system_clock) -> SmokeResult:
    """Run the capped smoke test; see the module docstring."""
    out_dir.mkdir(parents=True, exist_ok=True)
    capped = _CappedClient(client)
    san = Sanitiser()
    result = SmokeResult()
    policies: dict[str, str | None] = {}
    expected: dict[str, str] = {}
    shapes: dict[str, Any] = {}
    statuses: dict[str, list[int]] = {}
    header_dump: dict[str, dict[str, str]] = {}

    def fetch(label: str, url: str, params: dict[str, str] | None) -> httpx.Response:
        expected[label] = resolve_endpoint(url).policy
        response = capped.get(url, params)
        key = _NAMES[url]
        policies.setdefault(key, response.headers.get("x-rate-limit-policy"))
        statuses.setdefault(key, []).append(response.status_code)
        header_dump[label] = _kept_headers(response)
        return response

    def save(file: str, url: str, params: dict[str, str] | None, response, body) -> None:
        _write(
            out_dir,
            file,
            {
                "url": url,
                "params": san.scrub(params or {}),
                "status": response.status_code,
                "headers": _kept_headers(response),
                "body": body,
            },
            san,
            result,
        )

    try:
        # 1. leagues
        resp = fetch("leagues", LEAGUES_URL, {"type": "main", "realm": "pc"})
        body = _body(resp)
        shapes["leagues"] = _leagues_shape(body)
        save("01-leagues.json", LEAGUES_URL, {"type": "main", "realm": "pc"}, resp, body)
        if resp.status_code != 200:
            raise UnexpectedResponseError(f"leagues returned HTTP {resp.status_code}")
        picked = pick_league(parse_leagues(body))
        shapes["picked_league"] = {"id": picked.id, "start_at_present": picked.start_at is not None}

        # 1b. never crawl a league in its first 48 hours (or one with no start date)
        if picked.start_at is None:
            result.stopped_because = "league has no start date"
            return result
        if clock() - picked.start_at < NEW_LEAGUE_PAUSE:
            result.stopped_because = "league started less than 48 h ago"
            return result

        # 2. one ladder page
        params = {"id": picked.id, "offset": "0", "limit": str(PAGE_SIZE)}
        resp = fetch("ladder", LADDER_URL, params)
        page = _body(resp)
        shapes["ladder"] = _ladder_shape(page)
        if (
            resp.status_code != 200
            or not isinstance(page, dict)
            or not isinstance(page.get("entries"), list)
        ):
            save(
                "02-ladder-page.json",
                LADDER_URL,
                params,
                resp,
                san.ladder_page(page),
            )
            raise UnexpectedResponseError(f"ladder page returned HTTP {resp.status_code}")
        chosen = []
        page_entries = page.get("entries")
        for raw in page_entries if isinstance(page_entries, list) else []:
            parsed = _parse_entry(raw)
            if parsed and parsed["public"] and parsed["account_name"]:
                chosen.append(parsed)
            if len(chosen) == MAX_CHARACTERS:
                break
        for parsed in chosen:
            san.register_used(parsed["account_name"], parsed["name"])
        save("02-ladder-page.json", LADDER_URL, params, resp, san.ladder_page(page))
        shapes["public_characters_available"] = len(chosen)

        # 3. gear and tree of the first public characters
        for n, parsed in enumerate(chosen, start=1):
            real = {
                "accountName": parsed["account_name"],
                "character": parsed["name"],
                "realm": "pc",
            }
            for label, url, tag in (
                (f"items{n}", ITEMS_URL, "items"),
                (f"passives{n}", PASSIVES_URL, "passives"),
            ):
                resp = fetch(label, url, real)
                raw_body = _body(resp)
                body = san.scrub(raw_body)
                shapes[f"{tag}{n}"] = {
                    "is_object": isinstance(body, dict),
                    "top_level_keys": sorted(body) if isinstance(body, dict) else None,
                }
                save(
                    f"{2 + 2 * (n - 1) + (1 if tag == 'items' else 2):02d}-{tag}-char{n}.json",
                    url,
                    san.scrub(real),
                    resp,
                    body,
                )
                if resp.status_code != 200:
                    raise UnexpectedResponseError(f"{tag} returned HTTP {resp.status_code}")
                if not isinstance(raw_body, dict) or raw_body.get("_not_json"):
                    raise UnexpectedResponseError(f"{tag} answer is not a JSON object")
    except LeaguePickError as exc:
        result.stopped_because = san.scrub(f"league pick: {exc}")
    except (CrawlerError, httpx.HTTPError) as exc:
        result.stopped_because = san.scrub(f"{type(exc).__name__}: {exc}")
    finally:
        result.requests_sent = capped.total
        result.summary = {
            "requests_sent": capped.total,
            "request_cap": MAX_REQUESTS,
            "stopped_because": result.stopped_because,
            "policies_seen": policies,
            "policies_expected": expected,
            "policies_match": {k: policies.get(_endpoint_key(k)) == v for k, v in expected.items()},
            "status_codes": statuses,
            "rate_limit_headers": header_dump,
            "shapes": shapes,
            "not_exercised": ["403 private profile", "404 missing character"],
        }
        _write(out_dir, "summary.json", result.summary, san, result)
    return result


def _endpoint_key(label: str) -> str:
    return label.rstrip("12")


def _refuse(message: str) -> int:
    print(f"Refusing to run: {message}", file=sys.stderr)
    return 2


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Any = None,
    store_factory: Callable[[], CrawlerStateStore] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Command-line entry point. Returns 0 (done), 1 (stopped early), 2 (refused to start)."""
    parser = argparse.ArgumentParser(description="Capped first live smoke test (owner only).")
    parser.add_argument("--out", required=True, help="directory for the sanitised responses")
    args = parser.parse_args(argv)
    if settings is None:
        from backend.common.config import get_settings

        settings = get_settings()
    configure_logging(settings.log_level)
    if not (settings.contact_email or "").strip():
        return _refuse("ELO_CONTACT_EMAIL is empty")
    if not (settings.project_url or "").strip():
        return _refuse("ELO_PROJECT_URL is empty")
    if store_factory is None:
        from backend.crawler.pg_store import PostgresStateStore

        store = PostgresStateStore.from_settings(settings)
    else:
        store = store_factory()
    try:
        if store.hard_stop_state() is not None:
            return _refuse("the crawler is hard-stopped (reset it by hand first)")
        breaker = store.breaker_state()
        if breaker is not None:
            from backend.crawler.clock import system_clock

            if system_clock() < breaker.open_until:
                return _refuse(f"the circuit breaker is open until {breaker.open_until}")
        from importlib.metadata import PackageNotFoundError, version

        try:
            app_version = version("elo-backend")
        except PackageNotFoundError:
            app_version = "0.0.0"
        client = SafeHttpClient.create(
            store,
            version=app_version,
            contact_email=settings.contact_email,
            project_url=settings.project_url,
            transport=transport,
        )
        try:
            result = run_smoke(client, Path(args.out))
        finally:
            client.close()
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()
    if result.ok:
        print(f"Smoke test finished: {result.requests_sent} requests; files in {args.out}")
        return 0
    print(f"Smoke test stopped after {result.requests_sent} requests: {result.stopped_because}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
