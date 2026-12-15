"""auto packaging rules and comment reply tasks

Revision ID: b4c5d6e7f8a9
Revises: a3b4c5d6e7f8
Create Date: 2026-12-09 14:30:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "b4c5d6e7f8a9"
down_revision = "a3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auto_packaging_rules",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("brand_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("oauth_account_ids", sa.JSON(), nullable=False),
        sa.Column("include_keywords", sa.JSON(), nullable=False),
        sa.Column("exclude_keywords", sa.JSON(), nullable=False),
        sa.Column("date_mode", sa.String(length=16), nullable=False, server_default="recent_days"),
        sa.Column("recent_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("fixed_start_date", sa.String(length=16), nullable=True),
        sa.Column("fixed_end_date", sa.String(length=16), nullable=True),
        sa.Column("modes_config", sa.JSON(), nullable=False),
        sa.Column("auto_reply_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("interval_minutes", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("max_materials_per_run", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("max_materials_per_day", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("min_balance_guard", sa.Numeric(12, 2), nullable=False, server_default="50.00"),
        sa.Column("feishu_group_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_run_status", sa.String(length=32), nullable=False, server_default="idle"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], name="fk_auto_packaging_rules_brand_id", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["feishu_group_id"], ["feishu_notification_groups.id"], name="fk_auto_packaging_rules_feishu_group_id", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_auto_packaging_rules_brand_id", "auto_packaging_rules", ["brand_id"])
    op.create_index("ix_auto_packaging_rules_enabled", "auto_packaging_rules", ["enabled"])
    op.create_index("ix_auto_packaging_rules_next_run_at", "auto_packaging_rules", ["next_run_at"])

    op.create_table(
        "auto_packaging_runs",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("rule_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("trigger_type", sa.String(length=16), nullable=False, server_default="scheduled"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column("scanned_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_packaged_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ordered_material_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost", sa.Numeric(12, 2), nullable=False, server_default="0.00"),
        sa.Column("balance_snapshot", sa.Numeric(12, 2), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["rule_id"], ["auto_packaging_rules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_auto_packaging_runs_rule_id", "auto_packaging_runs", ["rule_id"])

    op.create_table(
        "comment_reply_tasks",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("material_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("photo_id", sa.String(length=64), nullable=False),
        sa.Column("advertiser_id", sa.String(length=64), nullable=True),
        sa.Column("brand_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("replied_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("confirmed_hidden_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("suspected_hidden_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("poll_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_poll_attempts", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("poll_interval_minutes", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("next_poll_at", sa.DateTime(), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(), nullable=True),
        sa.Column("channel_used", sa.String(length=32), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], name="fk_comment_reply_tasks_brand_id", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["material_id"], ["materials.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["packaging_orders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_comment_reply_tasks_brand_id", "comment_reply_tasks", ["brand_id"])
    op.create_index("ix_comment_reply_tasks_material_id", "comment_reply_tasks", ["material_id"])
    op.create_index("ix_comment_reply_tasks_next_poll_at", "comment_reply_tasks", ["next_poll_at"])
    op.create_index("ix_comment_reply_tasks_order_id", "comment_reply_tasks", ["order_id"], unique=True)
    op.create_index("ix_comment_reply_tasks_photo_id", "comment_reply_tasks", ["photo_id"])
    op.create_index("ix_comment_reply_tasks_status", "comment_reply_tasks", ["status"])

    op.create_table(
        "comment_reply_items",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("comment_item_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True),
        sa.Column("comment_content", sa.Text(), nullable=False),
        sa.Column("reply_content", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("matched_kuaishou_comment_id", sa.String(length=64), nullable=True),
        sa.Column("matched_reply_to_user_id", sa.String(length=64), nullable=True),
        sa.Column("kuaishou_comment_status", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("replied_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["comment_reply_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_comment_reply_items_task_id", "comment_reply_items", ["task_id"])

    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("auto_rule_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=True)
        )
        batch_op.add_column(
            sa.Column("auto_reply_enabled", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch_op.create_index("ix_packaging_orders_auto_rule_id", ["auto_rule_id"])
        batch_op.create_foreign_key(
            "fk_packaging_orders_auto_rule_id",
            "auto_packaging_rules",
            ["auto_rule_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("packaging_orders", schema=None) as batch_op:
        batch_op.drop_constraint("fk_packaging_orders_auto_rule_id", type_="foreignkey")
        batch_op.drop_index("ix_packaging_orders_auto_rule_id")
        batch_op.drop_column("auto_reply_enabled")
        batch_op.drop_column("auto_rule_id")

    op.drop_index("ix_comment_reply_items_task_id", table_name="comment_reply_items")
    op.drop_table("comment_reply_items")

    op.drop_index("ix_comment_reply_tasks_status", table_name="comment_reply_tasks")
    op.drop_index("ix_comment_reply_tasks_photo_id", table_name="comment_reply_tasks")
    op.drop_index("ix_comment_reply_tasks_order_id", table_name="comment_reply_tasks", if_exists=True)
    op.drop_index("ix_comment_reply_tasks_next_poll_at", table_name="comment_reply_tasks")
    op.drop_index("ix_comment_reply_tasks_material_id", table_name="comment_reply_tasks")
    op.drop_index("ix_comment_reply_tasks_brand_id", table_name="comment_reply_tasks")
    op.drop_table("comment_reply_tasks")

    op.drop_index("ix_auto_packaging_runs_rule_id", table_name="auto_packaging_runs")
    op.drop_table("auto_packaging_runs")

    op.drop_index("ix_auto_packaging_rules_next_run_at", table_name="auto_packaging_rules")
    op.drop_index("ix_auto_packaging_rules_enabled", table_name="auto_packaging_rules")
    op.drop_index("ix_auto_packaging_rules_brand_id", table_name="auto_packaging_rules")
    op.drop_table("auto_packaging_rules")
