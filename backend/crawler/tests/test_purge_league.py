from contextlib import contextmanager
from pathlib import Path

import pytest

from backend.common.models import Character, League, RawGear
from backend.crawler import purge_league


@pytest.fixture
def two_leagues(pg_session, clock):
    s = pg_session
    for lid in ("Old", "Current"):
        s.add(League(id=lid, realm="pc", first_seen=clock.now))
    s.flush()
    for lid in ("Old", "Current"):
        for i in range(3):
            cid = f"{lid}-{i}"
            s.add(
                Character(
                    id=cid,
                    league_id=lid,
                    account_hash="h",
                    character_name=cid,
                    class_="Witch",
                    level=90,
                )
            )
            s.flush()
            s.add(
                RawGear(character_id=cid, kind="items", fetched_at=clock.now, body=b"x", sha256="s")
            )
    s.commit()
    return s


def factory(session):
    @contextmanager
    def make():
        yield session

    return make


@pytest.mark.db
def test_dry_run_deletes_nothing(two_leagues, capsys) -> None:
    code = purge_league.main(["--league", "Old"], session_factory=factory(two_leagues))
    assert code == 0
    assert "3 characters and 3 raw gear" in capsys.readouterr().out
    assert two_leagues.query(Character).count() == 6


@pytest.mark.db
def test_confirm_deletes_only_that_league(two_leagues, capsys) -> None:
    code = purge_league.main(["--league", "Old", "--confirm"], session_factory=factory(two_leagues))
    assert code == 0
    assert two_leagues.query(Character).filter_by(league_id="Old").count() == 0
    assert two_leagues.query(Character).filter_by(league_id="Current").count() == 3
    assert two_leagues.query(RawGear).count() == 3
    assert two_leagues.get(League, "Old") is not None  # the league row stays


@pytest.mark.db
def test_unknown_league_deletes_nothing(two_leagues) -> None:
    assert purge_league.purge_league(two_leagues, "Nope") == (0, 0)
    assert two_leagues.query(Character).count() == 6


def test_confirm_flag_is_required_and_league_too() -> None:
    with pytest.raises(SystemExit):
        purge_league.main([])


def test_no_code_path_uses_purge_league() -> None:
    root = Path(purge_league.__file__).parent
    offenders = []
    for path in root.rglob("*.py"):
        if path.name == "purge_league.py" or "tests" in path.relative_to(root).parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith(("import ", "from ")) and "purge_league" in line:
                offenders.append(path.name)
    assert offenders == []


@pytest.mark.db
def test_current_league_needs_force(two_leagues, capsys) -> None:
    two_leagues.get(League, "Current").is_current = True
    two_leagues.commit()
    factory_ = factory(two_leagues)
    assert purge_league.main(["--league", "Current", "--confirm"], session_factory=factory_) == 2
    assert two_leagues.query(Character).filter_by(league_id="Current").count() == 3
    assert purge_league.main(["--league", "Current"], session_factory=factory_) == 0  # dry run
    assert "--force" in capsys.readouterr().out
    code = purge_league.main(
        ["--league", "Current", "--confirm", "--force"], session_factory=factory_
    )
    assert code == 0
    assert two_leagues.query(Character).filter_by(league_id="Current").count() == 0
