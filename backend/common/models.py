"""ORM models: migration 0001 (P1-B1) and migration 0002 (P2-B1).

Account names are never stored: only ``hash_account_name`` output (HMAC-SHA256 with the salt).
"""

import hashlib
import hmac
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.common.config import require_account_hash_salt
from backend.common.db import Base


def hash_account_name(account_name: str, salt: str | None = None) -> str:
    """HMAC-SHA256 (hex) of an account name. Pass ``salt`` explicitly in tests."""
    key = (salt if salt is not None else require_account_hash_salt()).encode("utf-8")
    return hmac.new(key, account_name.encode("utf-8"), hashlib.sha256).hexdigest()


class League(Base):
    __tablename__ = "leagues"

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # GGG league id
    realm: Mapped[str] = mapped_column(Text)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    crawl_allowed_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Character(Base):
    __tablename__ = "characters"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'skip_private', 'skip_missing')", name="ck_characters_status"
        ),
        Index("ix_characters_league_id", "league_id"),
        Index("ix_characters_account_hash", "account_hash"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # GGG character id
    league_id: Mapped[str] = mapped_column(ForeignKey("leagues.id"))
    account_hash: Mapped[str] = mapped_column(Text)
    character_name: Mapped[str] = mapped_column(Text)
    class_: Mapped[str] = mapped_column("class", Text)
    level: Mapped[int] = mapped_column(Integer)
    experience: Mapped[int | None] = mapped_column(BigInteger)
    ladder_rank: Mapped[int | None] = mapped_column(Integer)
    is_public: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    status: Mapped[str] = mapped_column(Text, default="ok", server_default="ok")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_on_ladder: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_fetched: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RawGear(Base):
    """Latest fetch per (character, kind) only."""

    __tablename__ = "raw_gear"
    __table_args__ = (CheckConstraint("kind IN ('items', 'passives')", name="ck_raw_gear_kind"),)

    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[bytes] = mapped_column(LargeBinary)  # gzip JSON
    sha256: Mapped[str] = mapped_column(Text)


class DataVersion(Base):
    __tablename__ = "data_versions"
    __table_args__ = (
        CheckConstraint(
            "source IN ('repoe', 'poere', 'skilltree', 'poeninja')", name="ck_data_versions_source"
        ),
        CheckConstraint(
            "status IN ('staged', 'active', 'rejected', 'rolled_back')",
            name="ck_data_versions_status",
        ),
    )

    source: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[str] = mapped_column(Text, primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status: Mapped[str] = mapped_column(Text)
    files: Mapped[Any] = mapped_column(JSONB)  # list of {path, sha256}


class CrawlerRequest(Base):
    """Sent requests per policy; rows older than 3 h may be pruned."""

    __tablename__ = "crawler_requests"
    __table_args__ = (Index("ix_crawler_requests_policy_sent_at", "policy", "sent_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    policy: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status_code: Mapped[int | None] = mapped_column(Integer)


class CrawlerLiveLimit(Base):
    __tablename__ = "crawler_live_limits"

    policy: Mapped[str] = mapped_column(Text, primary_key=True)
    rule: Mapped[str] = mapped_column(Text, primary_key=True)
    max_hits: Mapped[int] = mapped_column(Integer)
    period_s: Mapped[int] = mapped_column(Integer, primary_key=True)
    penalty_s: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CrawlerBudget(Base):
    __tablename__ = "crawler_budget"
    __table_args__ = (CheckConstraint("characters_used >= 0", name="ck_crawler_budget_used"),)

    day: Mapped[date] = mapped_column(Date, primary_key=True)  # UTC calendar day
    characters_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class CrawlerBreaker(Base):
    __tablename__ = "crawler_breaker"
    __table_args__ = (CheckConstraint("id = 1", name="ck_crawler_breaker_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    tripped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CrawlerOutsideHit(Base):
    """Hits on a rate-limit rule that did not come from this crawler."""

    __tablename__ = "crawler_outside_hits"
    __table_args__ = (
        CheckConstraint("hits > 0", name="ck_crawler_outside_hits_hits"),
        Index("ix_crawler_outside_hits_policy_period_at", "policy", "period_s", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    policy: Mapped[str] = mapped_column(Text)
    period_s: Mapped[int] = mapped_column(Integer)
    hits: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CrawlerHardStop(Base):
    """Single-row hard stop, separate from crawler_breaker so they never overwrite each other."""

    __tablename__ = "crawler_hard_stop"
    __table_args__ = (CheckConstraint("id = 1", name="ck_crawler_hard_stop_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    reason: Mapped[str] = mapped_column(Text)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------- migration 0002 (P2-B1)
# Natural roll rates (P2-B3), build classification (P2-B2) and aggregation (P2-B4).
# Every number carries its sample size. Aggregates hang off ``agg_runs`` with ON DELETE CASCADE,
# so ``backend.common.retention.prune_aggregates`` (14 days) removes a whole run in one delete.


class NaturalRateRun(Base):
    """One simulator run: all parameters, so a rate can be reproduced."""

    __tablename__ = "natural_rate_runs"
    __table_args__ = (
        CheckConstraint("samples > 0", name="ck_natural_rate_runs_samples"),
        Index("ix_natural_rate_runs_patch_created", "patch", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    patch: Mapped[str] = mapped_column(Text)  # game patch the data came from
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    seed: Mapped[int] = mapped_column(BigInteger)
    samples: Mapped[int] = mapped_column(Integer)  # Monte Carlo samples per (tier set, band)
    floor: Mapped[float] = mapped_column(Double)
    tier_gate: Mapped[Any] = mapped_column(JSONB)  # {top_fraction, always_top_tiers}
    mod_count_probs: Mapped[Any] = mapped_column(JSONB)  # {"gear": {...}, "jewel": {...}}
    ilvl_bands: Mapped[Any] = mapped_column(JSONB)  # [[min, max or null], ...]
    params: Mapped[Any] = mapped_column(JSONB)  # ilvl_rule, max_ilvl, chunk
    simulator_version: Mapped[str] = mapped_column(Text)
    repoe_version: Mapped[str | None] = mapped_column(Text)


class NaturalRate(Base):
    """P(a random rare of this tier set and item-level band carries stat m at a qualifying tier)."""

    __tablename__ = "natural_rates"
    __table_args__ = (
        CheckConstraint("rate >= 0 AND rate <= 1", name="ck_natural_rates_rate"),
        CheckConstraint("raw_rate >= 0 AND raw_rate <= 1", name="ck_natural_rates_raw_rate"),
        CheckConstraint("hits >= 0 AND hits <= samples", name="ck_natural_rates_hits"),
        CheckConstraint("samples > 0", name="ck_natural_rates_samples"),
        CheckConstraint("ilvl_band_min >= 1", name="ck_natural_rates_band"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("natural_rate_runs.id", ondelete="CASCADE"), primary_key=True
    )
    tier_set: Mapped[str] = mapped_column(Text, primary_key=True)  # key into patch tier_sets
    ilvl_band_min: Mapped[int] = mapped_column(Integer, primary_key=True)  # inclusive
    stat_id: Mapped[str] = mapped_column(Text, primary_key=True)
    ilvl_band_max: Mapped[int | None] = mapped_column(Integer)  # null = open-ended (86+)
    rate: Mapped[float] = mapped_column(Double)  # raw_rate with the floor applied
    raw_rate: Mapped[float] = mapped_column(Double)  # hits / samples
    hits: Mapped[int] = mapped_column(Integer)
    samples: Mapped[int] = mapped_column(Integer)  # sample size of this rate


class AggRun(Base):
    """One aggregation run (one league, one run date)."""

    __tablename__ = "agg_runs"
    __table_args__ = (
        CheckConstraint("status IN ('building', 'complete', 'failed')", name="ck_agg_runs_status"),
        Index("ix_agg_runs_league_run_date", "league_id", "run_date", unique=True),
        Index("ix_agg_runs_run_date", "run_date"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    league_id: Mapped[str] = mapped_column(ForeignKey("leagues.id"))
    run_date: Mapped[date] = mapped_column(Date)  # UTC crawl date
    status: Mapped[str] = mapped_column(Text, default="building", server_default="building")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    patch: Mapped[str | None] = mapped_column(Text)  # game patch the run was computed against
    natural_run_id: Mapped[int | None] = mapped_column(ForeignKey("natural_rate_runs.id"))
    classifier_version: Mapped[str | None] = mapped_column(Text)
    characters_used: Mapped[int | None] = mapped_column(Integer)
    accounts_used: Mapped[int | None] = mapped_column(Integer)
    oldest_gear_days: Mapped[float | None] = mapped_column(Double)
    ladder_coverage: Mapped[float | None] = mapped_column(Double)
    params: Mapped[Any | None] = mapped_column(JSONB)  # tier gate, alpha limits, other run settings


class CharacterBuild(Base):
    """Classifier output per character and run (P2-B2)."""

    __tablename__ = "character_builds"
    __table_args__ = (
        CheckConstraint("defence IN ('life', 'es', 'hybrid')", name="ck_character_builds_defence"),
        CheckConstraint(
            "damage IN ('attack', 'spell', 'minion', 'dot')", name="ck_character_builds_damage"
        ),
        Index("ix_character_builds_run_arch", "run_id", "arch_node_id"),
        Index("ix_character_builds_run_skill", "run_id", "skill_node_id"),
        Index("ix_character_builds_character_id", "character_id"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agg_runs.id", ondelete="CASCADE"), primary_key=True
    )
    character_id: Mapped[str] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    classifier_version: Mapped[str] = mapped_column(Text)
    defence: Mapped[str] = mapped_column(Text)
    damage: Mapped[str] = mapped_column(Text)
    # mind_over_matter, eldritch_battery, petrified_blood
    flags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    arch_node_id: Mapped[str] = mapped_column(Text)  # arch:<defence>-<damage>
    main_skill: Mapped[str | None] = mapped_column(Text)  # gem name
    skill_node_id: Mapped[str | None] = mapped_column(Text)  # skill:<gem-slug>
    main_skill_links: Mapped[int | None] = mapped_column(Integer)
    life_total: Mapped[int | None] = mapped_column(Integer)  # rough totals, for the week-one review
    es_total: Mapped[int | None] = mapped_column(Integer)
    mana_total: Mapped[int | None] = mapped_column(Integer)
    # raw_gear sha256 of the data this row was classified from (reproducibility)
    items_sha256: Mapped[str | None] = mapped_column(Text)
    passives_sha256: Mapped[str | None] = mapped_column(Text)
    classified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AggBuildNode(Base):
    """A build node of the tree (all, archetype, main skill) for one run."""

    __tablename__ = "agg_build_nodes"
    __table_args__ = (
        CheckConstraint(
            "level IN ('all', 'archetype', 'main_skill')", name="ck_agg_build_nodes_level"
        ),
        CheckConstraint("accounts >= 0 AND characters >= 0", name="ck_agg_build_nodes_counts"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agg_runs.id", ondelete="CASCADE"), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)  # all / arch:... / skill:...
    level: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[str | None] = mapped_column(Text)  # null only for 'all'
    label: Mapped[str] = mapped_column(Text)
    defence: Mapped[str | None] = mapped_column(Text)
    damage: Mapped[str | None] = mapped_column(Text)
    flags: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    main_skill: Mapped[str | None] = mapped_column(Text)
    characters: Mapped[int] = mapped_column(Integer)  # sample size: characters in the node
    accounts: Mapped[int] = mapped_column(Integer)  # sample size: distinct accounts
    effective_accounts: Mapped[float] = mapped_column(Double)  # Kish effective sample size
    shown_on_own: Mapped[bool] = mapped_column(Boolean)
    low_data: Mapped[bool] = mapped_column(Boolean)


class AggNodeClass(Base):
    """Per item class and node: item counts, weights and the smoothing strength used."""

    __tablename__ = "agg_node_classes"
    __table_args__ = (
        CheckConstraint("items >= 0 AND accounts >= 0", name="ck_agg_node_classes_n"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agg_runs.id", ondelete="CASCADE"), primary_key=True
    )
    item_class: Mapped[str] = mapped_column(Text, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    items: Mapped[int] = mapped_column(Integer)  # raw item count
    accounts: Mapped[int] = mapped_column(Integer)  # accounts with an item of the class
    weight_sum: Mapped[float] = mapped_column(Double)  # W_b (each account's items sum to 1)
    # Kish effective sample size. NOT the daily file's nodeDemand.effective_items: that field
    # (W_b, the weighted item count) comes from ``weight_sum`` above.
    effective_items: Mapped[float] = mapped_column(Double)
    alpha: Mapped[float | None] = mapped_column(Double)  # smoothing strength used at this level
    low_data: Mapped[bool] = mapped_column(Boolean)  # fewer than 10 effective items


class AggBaseShare(Base):
    """share_b(base, band): a node's weight for this class on each base and item-level band.

    p_exp(m|b) mixes the natural rates per (base, band): ``sum share x rate(base, band, m)``.
    """

    __tablename__ = "agg_base_shares"
    __table_args__ = (
        CheckConstraint("share >= 0 AND share <= 1", name="ck_agg_base_shares_share"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agg_runs.id", ondelete="CASCADE"), primary_key=True
    )
    item_class: Mapped[str] = mapped_column(Text, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    ilvl_band_min: Mapped[int] = mapped_column(Integer, primary_key=True)  # natural-rate band
    base: Mapped[str] = mapped_column(Text, primary_key=True)
    ilvl_band_max: Mapped[int | None] = mapped_column(Integer)  # null = open-ended
    share: Mapped[float] = mapped_column(Double)
    weight: Mapped[float] = mapped_column(Double)  # weighted item count behind the share
    items: Mapped[int] = mapped_column(Integer)  # raw item count behind the share


class AggModDemand(Base):
    """Every number of the demand formula for one stat, class and node, with its sample size."""

    __tablename__ = "agg_mod_demand"
    __table_args__ = (
        CheckConstraint("p_obs >= 0 AND p_obs <= 1", name="ck_agg_mod_demand_p_obs"),
        CheckConstraint("demand >= 0 AND demand_low >= 0", name="ck_agg_mod_demand_demand"),
        CheckConstraint(
            "demand_tier IS NULL OR demand_tier IN ('S', 'A', 'B')", name="ck_agg_mod_demand_tier"
        ),
        Index("ix_agg_mod_demand_core", "run_id", "item_class", "node_id", "core"),
    )

    run_id: Mapped[int] = mapped_column(
        ForeignKey("agg_runs.id", ondelete="CASCADE"), primary_key=True
    )
    item_class: Mapped[str] = mapped_column(Text, primary_key=True)
    node_id: Mapped[str] = mapped_column(Text, primary_key=True)
    stat_id: Mapped[str] = mapped_column(Text, primary_key=True)
    items: Mapped[int] = mapped_column(Integer)  # raw items with a qualifying roll of the stat
    weight: Mapped[float] = mapped_column(Double)  # w_{m,b}: weighted count with the stat
    effective_obs: Mapped[float] = mapped_column(Double)  # effective observations (Kish)
    p_obs_raw: Mapped[float] = mapped_column(Double)  # w / W before smoothing
    p_parent: Mapped[float | None] = mapped_column(Double)  # estimate pulled toward (or p_exp)
    alpha: Mapped[float | None] = mapped_column(Double)
    p_obs: Mapped[float] = mapped_column(Double)  # smoothed share
    p_exp: Mapped[float] = mapped_column(Double)  # natural rate mixed by the bases worn, floored
    lift: Mapped[float] = mapped_column(Double)  # min(p_obs / p_exp, cap)
    lift_capped: Mapped[bool] = mapped_column(Boolean)
    demand: Mapped[float] = mapped_column(Double)
    demand_low: Mapped[float] = mapped_column(Double)  # cautious estimate (10th percentile)
    core: Mapped[bool] = mapped_column(Boolean)
    core_rank: Mapped[int | None] = mapped_column(Integer)  # 1 = highest demand among core mods
    demand_tier: Mapped[str | None] = mapped_column(Text)  # provisional S / A / B


class EconomyRate(Base):
    """poe.ninja currency rates of one league on one day (migration 0004, P4-B1)."""

    __tablename__ = "economy_rates"

    league: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    divine_chaos: Mapped[float | None] = mapped_column(Double)
    rates: Mapped[Any | None] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EconomyItem(Base):
    """One poe.ninja item line (base type, unique or cluster jewel) of a league and day."""

    __tablename__ = "economy_items"
    __table_args__ = (Index("ix_economy_items_league_day_kind", "league", "day", "kind"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    league: Mapped[str] = mapped_column(Text)
    day: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    base_type: Mapped[str | None] = mapped_column(Text)
    variant: Mapped[str | None] = mapped_column(Text)
    ilvl: Mapped[int | None] = mapped_column(Integer)
    influence: Mapped[str | None] = mapped_column(Text)
    links: Mapped[int | None] = mapped_column(Integer)
    corrupted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    chaos: Mapped[float] = mapped_column(Double)
    listing_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
