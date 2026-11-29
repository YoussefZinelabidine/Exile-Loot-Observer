import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from backend.crawler import smoke
from backend.crawler.fetcher import ITEMS_URL
from backend.crawler.http_client import SafeHttpClient
from backend.crawler.leagues import LEAGUES_URL
from backend.crawler.smoke import Sanitiser, SmokeCapError, SmokeSanitiseError

from .ggg_shapes import char_response, json_response, ladder_entry, ladder_page, standard_leagues

SECRETS = ["SecretAcct1#9999", "SecretAcct2#9999", "HeroOneSecret", "HeroTwoSecret"]


class Gg:
    """A fake GGG for the smoke test."""

    def __init__(self, *, public=(True, True, True), fail_path: str | None = None, status=429):
        self.requests: list[httpx.Request] = []
        self.public = public
        self.fail_path = fail_path
        self.fail_status = status
        self.leagues = standard_leagues("Covens")
        self.ladder_override = None
        self.items_body = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        path = req.url.path
        if self.fail_path and path.endswith(self.fail_path):
            return httpx.Response(self.fail_status, headers={"Retry-After": "60"})
        if path == "/api/leagues":
            return json_response(self.leagues)
        if path == "/api/ladders" and self.ladder_override is not None:
            return json_response(self.ladder_override)
        if path == "/api/ladders":
            names = [
                ("SecretAcct1#9999", "HeroOneSecret"),
                ("SecretAcct2#9999", "HeroTwoSecret"),
                ("OtherAcct#1", "OtherHero"),
            ]
            entries = []
            for i, ((acc, ch), pub) in enumerate(zip(names, self.public, strict=True), start=1):
                e = ladder_entry(i, public=pub, account=acc, name=ch)
                e["account"]["twitch"] = {"name": f"stream_{acc}"}
                entries.append(e)
            return json_response(ladder_page(entries, total=15000))
        account = req.url.params["accountName"]
        name = req.url.params["character"]
        body = {"character": {"name": name, "account": account}, "items": [{"inscribed": name}]}
        if self.items_body is not None:
            body = self.items_body
        return char_response(path, body)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def make(store, clock, gg, email="project@example.org") -> SafeHttpClient:
    return SafeHttpClient.create(
        store,
        clock=clock,
        sleep=clock.sleep,
        version="1",
        contact_email=email,
        project_url="https://example.org/elo",
        transport=httpx.MockTransport(gg),
        alert=lambda *a, **k: None,
    )


def all_text(out: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(out.iterdir()))


def test_happy_path_sends_six_requests_and_saves_sanitised_files(store, clock, tmp_path) -> None:
    gg = Gg()
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert result.ok and result.requests_sent == 6
    assert gg.paths() == [
        "/api/leagues",
        "/api/ladders",
        "/character-window/get-items",
        "/character-window/get-passive-skills",
        "/character-window/get-items",
        "/character-window/get-passive-skills",
    ]
    ladder_req = gg.requests[1]
    assert dict(ladder_req.url.params) == {"id": "Covens", "offset": "0", "limit": "200"}
    assert gg.requests[2].url.params["accountName"] == "SecretAcct1#9999"  # real request
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == [
        "01-leagues.json",
        "02-ladder-page.json",
        "03-items-char1.json",
        "04-passives-char1.json",
        "05-items-char2.json",
        "06-passives-char2.json",
        "summary.json",
    ]
    text = all_text(tmp_path)
    for secret in SECRETS + ["OtherAcct", "OtherHero", "stream_"]:
        assert secret not in text
    assert "Account1#0000" in text and "Char1" in text and "Char2" in text
    item = json.loads((tmp_path / "03-items-char1.json").read_text(encoding="utf-8"))
    assert item["params"]["accountName"] == "Account1#0000"
    assert item["params"]["character"] == "Char1"
    assert item["body"]["items"][0]["inscribed"] == "Char1"
    assert "x-rate-limit-policy" in {k.lower() for k in item["headers"]}


def test_summary_reports_policies_and_shapes(store, clock, tmp_path) -> None:
    smoke.run_smoke(make(store, clock, Gg()), tmp_path, clock=clock)
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["requests_sent"] == 6 and summary["request_cap"] == 6
    assert summary["policies_seen"]["leagues"] == "ladder-view"
    assert summary["policies_seen"]["items"] == "backend-item-request-limit"
    assert summary["policies_seen"]["passives"] == "backend-character-request-limit"
    assert all(summary["policies_match"].values())
    shapes = summary["shapes"]
    # Permanent leagues carry no startAt in the real response; the challenge league does.
    assert shapes["leagues"]["is_list"] and shapes["leagues"]["start_at_present_in_all"] is False
    assert shapes["picked_league"] == {"id": "Covens", "start_at_present": True}
    assert shapes["ladder"]["has_total_int"] and shapes["ladder"]["entries_is_list"]
    assert (
        shapes["ladder"]["public_true_seen"] and shapes["ladder"]["character_has_expected_fields"]
    )
    assert "403 private profile" in summary["not_exercised"]


def test_only_first_two_public_characters_are_fetched(store, clock, tmp_path) -> None:
    gg = Gg(public=(False, True, True))
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert result.ok and result.requests_sent == 6
    fetched = [r.url.params["character"] for r in gg.requests if "character-window" in r.url.path]
    assert fetched == ["HeroTwoSecret", "HeroTwoSecret", "OtherHero", "OtherHero"]
    assert "OtherHero" not in all_text(tmp_path)


def test_fewer_than_two_public_characters(store, clock, tmp_path) -> None:
    gg = Gg(public=(False, False, True))
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert result.ok and result.requests_sent == 4


def test_the_cap_refuses_a_seventh_request(store, clock) -> None:
    gg = Gg()
    capped = smoke._CappedClient(make(store, clock, gg))
    params = {"accountName": "a", "character": "c", "realm": "pc"}
    capped.get(LEAGUES_URL, {"type": "main", "realm": "pc"})
    with pytest.raises(SmokeCapError):  # a second leagues request
        capped.get(LEAGUES_URL, {"type": "main", "realm": "pc"})
    capped.get(ITEMS_URL, params)
    capped.get(ITEMS_URL, params)
    with pytest.raises(SmokeCapError):  # a third items request
        capped.get(ITEMS_URL, params)
    assert len(gg.requests) == 3
    with pytest.raises(SmokeCapError):  # an endpoint that is not in the plan
        capped.get("https://www.pathofexile.com/api/trade/search", None)


def test_total_cap_is_hard_coded() -> None:
    assert smoke.MAX_REQUESTS == 6 and smoke.MAX_CHARACTERS == 2


def test_429_mid_run_stops_without_retry(store, clock, tmp_path) -> None:
    gg = Gg(fail_path="get-passive-skills")
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and "RateLimitedError" in result.stopped_because
    assert result.requests_sent == 4  # leagues, ladder, items, the failing passives
    assert len(gg.requests) == 4
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stopped_because"] and "HeroOneSecret" not in all_text(tmp_path)
    assert (tmp_path / "03-items-char1.json").exists()


def test_non_200_stops_and_saves_the_answer(store, clock, tmp_path) -> None:
    gg = Gg(fail_path="get-items", status=500)
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and result.requests_sent == 3
    saved = json.loads((tmp_path / "03-items-char1.json").read_text(encoding="utf-8"))
    assert saved["status"] == 500


def test_leagues_failure_stops_after_one_request(store, clock, tmp_path) -> None:
    gg = Gg(fail_path="/api/leagues", status=503)
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and result.requests_sent == 1


def test_league_pick_failure_stops_after_one_request(store, clock, tmp_path) -> None:
    gg = Gg()
    gg.leagues = [x for x in gg.leagues if x["id"] in ("Standard", "Hardcore")]
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and "league pick" in result.stopped_because and len(gg.requests) == 1


def test_a_league_younger_than_48_hours_stops_after_the_leagues_request(
    store, clock, tmp_path
) -> None:
    gg = Gg()
    gg.leagues = standard_leagues("Covens", start_at="2026-11-23T12:30:00Z")  # 47.5 h before
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and result.stopped_because == "league started less than 48 h ago"
    assert result.requests_sent == 1 and gg.paths() == ["/api/leagues"]
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stopped_because"] == "league started less than 48 h ago"
    assert summary["requests_sent"] == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01-leagues.json", "summary.json"]


def test_a_league_exactly_48_hours_old_may_be_smoke_tested(store, clock, tmp_path) -> None:
    gg = Gg()
    gg.leagues = standard_leagues("Covens", start_at="2026-11-22T12:00:00Z")  # exactly 48 h
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert result.ok and result.requests_sent == 6


def test_a_league_without_a_start_date_stops_after_the_leagues_request(
    store, clock, tmp_path
) -> None:
    gg = Gg()
    gg.leagues = standard_leagues("Covens", start_at=None)
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and result.stopped_because == "league has no start date"
    assert result.requests_sent == 1 and gg.paths() == ["/api/leagues"]
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stopped_because"] == "league has no start date"


def test_the_48_hour_guard_uses_the_injected_clock(store, clock, tmp_path) -> None:
    gg = Gg()
    gg.leagues = standard_leagues("Covens", start_at="2026-11-20T20:00:00Z")
    clock.now = clock.now.replace(day=21)  # one day after the start
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert result.stopped_because == "league started less than 48 h ago"


def test_open_breaker_stops_before_any_request(store, clock, tmp_path) -> None:
    store.trip_breaker(clock.now + timedelta(hours=1), "earlier")
    gg = Gg()
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and gg.requests == []


def test_sanitiser_replaces_and_verifies() -> None:
    san = Sanitiser()
    san.register_used("Acc#1", "Hero")
    assert san.scrub({"Hero": ["x Hero y", "Acc#1"]}) == {"Char1": ["x Char1 y", "Account1#0000"]}
    with pytest.raises(SmokeSanitiseError):
        san.assert_clean({"leak": "the Hero is here"})
    san.assert_clean({"fine": "Char1"})


def test_a_leaking_document_is_not_written(tmp_path) -> None:
    san = Sanitiser()
    san.register_used("Acc#1", "Hero")
    result = smoke.SmokeResult()
    with pytest.raises(SmokeSanitiseError):
        smoke._write(tmp_path, "x.json", {"body": "Hero"}, san, result)
    assert not (tmp_path / "x.json").exists()


# ---- main(): refusals and the happy path --------------------------------------------------


def settings(**kw):
    base = {
        "contact_email": "project@example.org",
        "project_url": "https://example.org/elo",
        "log_level": "WARNING",
    }
    return SimpleNamespace(**{**base, **kw})


def run_main(tmp_path, gg, store, **kw) -> int:
    return smoke.main(
        ["--out", str(tmp_path / "out")],
        settings=kw.pop("cfg", settings()),
        store_factory=lambda: store,
        transport=httpx.MockTransport(gg),
    )


@pytest.mark.parametrize("field", ["contact_email", "project_url"])
@pytest.mark.parametrize("value", ["", None, "  "])
def test_main_refuses_without_contact_info(tmp_path, store, field, value) -> None:
    gg = Gg()
    assert run_main(tmp_path, gg, store, cfg=settings(**{field: value})) == 2
    assert gg.requests == []


def test_main_refuses_when_hard_stopped(tmp_path, store, clock) -> None:
    store.set_hard_stop("penalty", clock.now)
    gg = Gg()
    assert run_main(tmp_path, gg, store) == 2
    assert gg.requests == []


def test_main_refuses_when_the_breaker_is_open(tmp_path, store) -> None:
    from backend.crawler.clock import system_clock

    store.trip_breaker(system_clock() + timedelta(hours=1), "earlier 429")
    gg = Gg()
    assert run_main(tmp_path, gg, store) == 2
    assert gg.requests == []


def test_main_runs_to_completion(tmp_path, store, capsys) -> None:
    gg = Gg()
    # The real clock and real sleeping would apply here, so only check the refusal-free setup
    # with a short run: leagues fails -> exit 1 after exactly one request.
    gg.leagues = []
    assert run_main(tmp_path, gg, store) == 1
    assert len(gg.requests) == 1
    assert "stopped after 1 requests" in capsys.readouterr().out


def test_out_is_required() -> None:
    with pytest.raises(SystemExit):
        smoke.main([])


def test_no_code_path_uses_smoke() -> None:
    root = Path(smoke.__file__).parent
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "smoke.py" or "tests" in path.relative_to(root).parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith(("import ", "from ")) and "smoke" in line:
                offenders.append(path.name)
    assert offenders == []


@pytest.mark.parametrize(
    "shape",
    [
        [
            {
                "rank": 1,
                "character": {"name": "HeroOneSecret"},
                "account": {"name": "SecretAcct1#9999"},
            }
        ],
        {"total": 5, "data": [{"character": {"name": "HeroOneSecret"}}]},
        "HeroOneSecret",
    ],
)
def test_unexpected_ladder_shapes_are_saved_as_descriptions_only(store, clock, tmp_path, shape):
    gg = Gg()
    gg.ladder_override = shape
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok  # no entries list: the run stops after the ladder request
    assert result.requests_sent == 2
    text = all_text(tmp_path)
    assert "HeroOneSecret" not in text and "SecretAcct1" not in text
    doc = json.loads((tmp_path / "02-ladder-page.json").read_text(encoding="utf-8"))
    assert "_unexpected_shape" in doc["body"]


def test_total_data_shape_description_has_keys_types_and_lengths() -> None:
    desc = Sanitiser().ladder_page({"total": 5, "data": [{"character": {"name": "X"}}]})
    assert desc["_unexpected_shape"]["keys"]["total"] == {"type": "int"}
    assert desc["_unexpected_shape"]["keys"]["data"]["length"] == 1
    assert "X" not in json.dumps(desc)


def test_ladder_file_is_an_allowlist(store, clock, tmp_path) -> None:
    gg = Gg()
    entries = [ladder_entry(1, account="SecretAcct1#9999", name="HeroOneSecret")]
    entries[0]["character"]["secretNote"] = "private text"
    entries[0]["guild"] = {"name": "SecretGuild"}
    gg.ladder_override = {"total": 1, "cached_since": "2026-01-01", "entries": entries, "x": [1]}
    smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    text = all_text(tmp_path)
    for leaked in ("private text", "SecretGuild", 'secretNote": "private'):
        assert leaked not in text
    doc = json.loads((tmp_path / "02-ladder-page.json").read_text(encoding="utf-8"))["body"]
    entry = doc["entries"][0]
    assert set(entry["character"]) == {"id", "level", "class", "experience", "name", "_other_keys"}
    assert entry["character"]["_other_keys"] == {"secretNote": "str"}
    assert entry["_other_keys"] == {"guild": "dict"}
    assert doc["total"] == 1 and doc["_other_keys"] == {"x": "list"}


def test_name_variants_case_and_encoding_are_scrubbed(store, clock, tmp_path) -> None:
    gg = Gg()
    gg.items_body = {
        "note": "crafted by secretacct1#99991 and SECRETACCT1",
        "link": "https://x/?a=SecretAcct1%239999&b=heroonesecret&c=HeroOneSecret",
        "plus": "Secret+Acct",
    }
    smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    text = all_text(tmp_path).lower()
    assert "secretacct1" not in text and "heroonesecret" not in text
    assert "%239999" not in text


def test_sanitiser_registers_base_name_and_encodings() -> None:
    san = Sanitiser()
    san.register_used("Plain Acct#1234", "Hero Name")
    out = san.scrub("plain acct, Plain%20Acct#1234, plain+acct#1234, HERO NAME, hero%20name")
    assert "plain" not in out.lower() and "hero" not in out.lower()
    with pytest.raises(SmokeSanitiseError):
        san.assert_clean({"x": "PLAIN ACCT"})


@pytest.mark.parametrize("bad_body", [["a list"], "just a string", 42])
def test_a_non_object_200_answer_stops_the_run(store, clock, tmp_path, bad_body) -> None:
    gg = Gg()
    gg.items_body = bad_body
    result = smoke.run_smoke(make(store, clock, gg), tmp_path, clock=clock)
    assert not result.ok and "not a JSON object" in result.stopped_because
    assert result.requests_sent == 3


def test_module_docstring_warns_about_league_launch() -> None:
    assert "48 hours of a league launch" in smoke.__doc__


def test_casefold_cases_cannot_crash_or_slip_through() -> None:
    san = Sanitiser()
    san.register_used("Moſes#1", "Straße")
    for text in ("MOSES", "moses", "Moſes#1", "STRASSE", "strasse", "Straße", "STRAßE"):
        out = san.scrub(text)
        assert "moses" not in out.casefold() and "strasse" not in out.casefold(), (text, out)
        san.assert_clean(out)
    with pytest.raises(SmokeSanitiseError):
        san.assert_clean({"x": "STRASSE"})  # the check folds ß/ss and ſ/s as well
    with pytest.raises(SmokeSanitiseError):
        san.assert_clean({"x": "mOſEs"})


def test_unknown_match_falls_back_to_a_placeholder() -> None:
    san = Sanitiser()
    san.register_used("Acc#1", "Hero")
    san.scrub("warm up")  # compiles the pattern
    san._variants.pop("hero")  # simulate a lookup miss for a regex match
    assert san.scrub("a HERO b") == "a Name0 b"
