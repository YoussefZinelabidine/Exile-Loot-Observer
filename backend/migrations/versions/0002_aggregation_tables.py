"""classification, natural rate and aggregation tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.func.now()


def _run_fk(table_column: str = "agg_runs.id") -> sa.ForeignKey:
    return sa.ForeignKey(table_column, ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "natural_rate_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("patch", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("floor", sa.Double(), nullable=False),
        sa.Column("tier_gate", postgresql.JSONB(), nullable=False),
        sa.Column("mod_count_probs", postgresql.JSONB(), nullable=False),
        sa.Column("ilvl_bands", postgresql.JSONB(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("simulator_version", sa.Text(), nullable=False),
        sa.Column("repoe_version", sa.Text()),
        sa.CheckConstraint("samples > 0", name="ck_natural_rate_runs_samples"),
    )
    op.create_index(
        "ix_natural_rate_runs_patch_created", "natural_rate_runs", ["patch", "created_at"]
    )

    op.create_table(
        "natural_rates",
        sa.Column("run_id", sa.BigInteger(), _run_fk("natural_rate_runs.id"), primary_key=True),
        sa.Column("tier_set", sa.Text(), primary_key=True),
        sa.Column("ilvl_band_min", sa.Integer(), primary_key=True),
        sa.Column("stat_id", sa.Text(), primary_key=True),
        sa.Column("ilvl_band_max", sa.Integer()),
        sa.Column("rate", sa.Double(), nullable=False),
        sa.Column("raw_rate", sa.Double(), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.CheckConstraint("rate >= 0 AND rate <= 1", name="ck_natural_rates_rate"),
        sa.CheckConstraint("raw_rate >= 0 AND raw_rate <= 1", name="ck_natural_rates_raw_rate"),
        sa.CheckConstraint("hits >= 0 AND hits <= samples", name="ck_natural_rates_hits"),
        sa.CheckConstraint("samples > 0", name="ck_natural_rates_samples"),
        sa.CheckConstraint("ilvl_band_min >= 1", name="ck_natural_rates_band"),
    )

    op.create_table(
        "agg_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("league_id", sa.Text(), sa.ForeignKey("leagues.id"), nullable=False),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), server_default="building", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("patch", sa.Text()),
        sa.Column("natural_run_id", sa.BigInteger(), sa.ForeignKey("natural_rate_runs.id")),
        sa.Column("classifier_version", sa.Text()),
        sa.Column("characters_used", sa.Integer()),
        sa.Column("accounts_used", sa.Integer()),
        sa.Column("oldest_gear_days", sa.Double()),
        sa.Column("ladder_coverage", sa.Double()),
        sa.Column("params", postgresql.JSONB()),
        sa.CheckConstraint(
            "status IN ('building', 'complete', 'failed')", name="ck_agg_runs_status"
        ),
    )
    op.create_index(
        "ix_agg_runs_league_run_date", "agg_runs", ["league_id", "run_date"], unique=True
    )
    op.create_index("ix_agg_runs_run_date", "agg_runs", ["run_date"])

    op.create_table(
        "character_builds",
        sa.Column("run_id", sa.BigInteger(), _run_fk(), primary_key=True),
        sa.Column(
            "character_id",
            sa.Text(),
            sa.ForeignKey("characters.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("classifier_version", sa.Text(), nullable=False),
        sa.Column("defence", sa.Text(), nullable=False),
        sa.Column("damage", sa.Text(), nullable=False),
        sa.Column("flags", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False),
        sa.Column("arch_node_id", sa.Text(), nullable=False),
        sa.Column("main_skill", sa.Text()),
        sa.Column("skill_node_id", sa.Text()),
        sa.Column("main_skill_links", sa.Integer()),
        sa.Column("life_total", sa.Integer()),
        sa.Column("es_total", sa.Integer()),
        sa.Column("mana_total", sa.Integer()),
        sa.Column("items_sha256", sa.Text()),
        sa.Column("passives_sha256", sa.Text()),
        sa.Column("classified_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "defence IN ('life', 'es', 'hybrid')", name="ck_character_builds_defence"
        ),
        sa.CheckConstraint(
            "damage IN ('attack', 'spell', 'minion', 'dot')", name="ck_character_builds_damage"
        ),
    )
    op.create_index("ix_character_builds_run_arch", "character_builds", ["run_id", "arch_node_id"])
    op.create_index(
        "ix_character_builds_run_skill", "character_builds", ["run_id", "skill_node_id"]
    )
    op.create_index("ix_character_builds_character_id", "character_builds", ["character_id"])

    op.create_table(
        "agg_build_nodes",
        sa.Column("run_id", sa.BigInteger(), _run_fk(), primary_key=True),
        sa.Column("node_id", sa.Text(), primary_key=True),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text()),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("defence", sa.Text()),
        sa.Column("damage", sa.Text()),
        sa.Column("flags", postgresql.ARRAY(sa.Text())),
        sa.Column("main_skill", sa.Text()),
        sa.Column("characters", sa.Integer(), nullable=False),
        sa.Column("accounts", sa.Integer(), nullable=False),
        sa.Column("effective_accounts", sa.Double(), nullable=False),
        sa.Column("shown_on_own", sa.Boolean(), nullable=False),
        sa.Column("low_data", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "level IN ('all', 'archetype', 'main_skill')", name="ck_agg_build_nodes_level"
        ),
        sa.CheckConstraint("accounts >= 0 AND characters >= 0", name="ck_agg_build_nodes_counts"),
    )

    op.create_table(
        "agg_node_classes",
        sa.Column("run_id", sa.BigInteger(), _run_fk(), primary_key=True),
        sa.Column("item_class", sa.Text(), primary_key=True),
        sa.Column("node_id", sa.Text(), primary_key=True),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("accounts", sa.Integer(), nullable=False),
        sa.Column("weight_sum", sa.Double(), nullable=False),
        sa.Column("effective_items", sa.Double(), nullable=False),
        sa.Column("alpha", sa.Double()),
        sa.Column("low_data", sa.Boolean(), nullable=False),
        sa.CheckConstraint("items >= 0 AND accounts >= 0", name="ck_agg_node_classes_n"),
    )

    op.create_table(
        "agg_base_shares",
        sa.Column("run_id", sa.BigInteger(), _run_fk(), primary_key=True),
        sa.Column("item_class", sa.Text(), primary_key=True),
        sa.Column("node_id", sa.Text(), primary_key=True),
        sa.Column("ilvl_band_min", sa.Integer(), primary_key=True),
        sa.Column("base", sa.Text(), primary_key=True),
        sa.Column("ilvl_band_max", sa.Integer()),
        sa.Column("share", sa.Double(), nullable=False),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.CheckConstraint("share >= 0 AND share <= 1", name="ck_agg_base_shares_share"),
    )

    op.create_table(
        "agg_mod_demand",
        sa.Column("run_id", sa.BigInteger(), _run_fk(), primary_key=True),
        sa.Column("item_class", sa.Text(), primary_key=True),
        sa.Column("node_id", sa.Text(), primary_key=True),
        sa.Column("stat_id", sa.Text(), primary_key=True),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("effective_obs", sa.Double(), nullable=False),
        sa.Column("p_obs_raw", sa.Double(), nullable=False),
        sa.Column("p_parent", sa.Double()),
        sa.Column("alpha", sa.Double()),
        sa.Column("p_obs", sa.Double(), nullable=False),
        sa.Column("p_exp", sa.Double(), nullable=False),
        sa.Column("lift", sa.Double(), nullable=False),
        sa.Column("lift_capped", sa.Boolean(), nullable=False),
        sa.Column("demand", sa.Double(), nullable=False),
        sa.Column("demand_low", sa.Double(), nullable=False),
        sa.Column("core", sa.Boolean(), nullable=False),
        sa.Column("core_rank", sa.Integer()),
        sa.Column("demand_tier", sa.Text()),
        sa.CheckConstraint("p_obs >= 0 AND p_obs <= 1", name="ck_agg_mod_demand_p_obs"),
        sa.CheckConstraint("demand >= 0 AND demand_low >= 0", name="ck_agg_mod_demand_demand"),
        sa.CheckConstraint(
            "demand_tier IS NULL OR demand_tier IN ('S', 'A', 'B')", name="ck_agg_mod_demand_tier"
        ),
    )
    op.create_index(
        "ix_agg_mod_demand_core", "agg_mod_demand", ["run_id", "item_class", "node_id", "core"]
    )


def downgrade() -> None:
    op.drop_index("ix_agg_mod_demand_core", table_name="agg_mod_demand")
    op.drop_table("agg_mod_demand")
    op.drop_table("agg_base_shares")
    op.drop_table("agg_node_classes")
    op.drop_table("agg_build_nodes")
    op.drop_index("ix_character_builds_character_id", table_name="character_builds")
    op.drop_index("ix_character_builds_run_skill", table_name="character_builds")
    op.drop_index("ix_character_builds_run_arch", table_name="character_builds")
    op.drop_table("character_builds")
    op.drop_index("ix_agg_runs_run_date", table_name="agg_runs")
    op.drop_index("ix_agg_runs_league_run_date", table_name="agg_runs")
    op.drop_table("agg_runs")
    op.drop_table("natural_rates")
    op.drop_index("ix_natural_rate_runs_patch_created", table_name="natural_rate_runs")
    op.drop_table("natural_rate_runs")
