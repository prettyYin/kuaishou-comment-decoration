from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import (
    MYSQL_TABLE_ARGS,
    Base,
    BigIntPK,
    BigIntType,
    SoftDeleteMixin,
    TimestampMixin,
    utcnow_naive,
)

if TYPE_CHECKING:
    from app.models.auth import Brand, BrandSpu
    from app.models.system import KuaishouOAuthAccount


class Material(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "materials"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    photo_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    advertiser_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    photo_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    photo_tag: Mapped[Optional[list[str]]] = mapped_column(JSON, nullable=True)
    cover_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    video_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    short_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    share_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    short_url_fetched_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    is_packaged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    package_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rename_status: Mapped[str] = mapped_column(String(32), default="none", nullable=False)
    rename_tier_used: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    rename_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    renamed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    visibility_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    visibility_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    metrics_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    metrics_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    creator_account_id: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_materials_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    spu_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brand_spus.id", name="fk_materials_spu_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    oauth_account_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "kuaishou_oauth_accounts.id",
            name="fk_materials_oauth_account_id",
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )

    brand: Mapped[Optional["Brand"]] = relationship("Brand", lazy="selectin")
    spu: Mapped[Optional["BrandSpu"]] = relationship("BrandSpu", lazy="selectin")
    oauth_account: Mapped[Optional["KuaishouOAuthAccount"]] = relationship(
        "KuaishouOAuthAccount", lazy="selectin"
    )
    orders: Mapped[list["PackagingOrder"]] = relationship(
        "PackagingOrder",
        back_populates="material",
        cascade="all, delete-orphan",
    )

    @property
    def brand_name(self) -> Optional[str]:
        return self.brand.name if self.brand is not None else None

    @property
    def spu_name(self) -> Optional[str]:
        return self.spu.name if self.spu is not None else None

    @property
    def oauth_account_name(self) -> Optional[str]:
        return self.oauth_account.account_name if self.oauth_account is not None else None


class CommentGroup(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "comment_groups"
    __table_args__ = (
        Index(
            "ix_comment_groups_brand_type_creator_name",
            "brand_id",
            "package_type",
            "created_by",
            "name",
        ),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    package_type: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_comment_groups_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    spu_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brand_spus.id", name="fk_comment_groups_spu_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    brand: Mapped[Optional["Brand"]] = relationship("Brand", lazy="selectin")
    spu: Mapped[Optional["BrandSpu"]] = relationship("BrandSpu", lazy="selectin")
    items: Mapped[list["CommentItem"]] = relationship(
        "CommentItem",
        back_populates="group",
        cascade="all, delete-orphan",
    )

    @property
    def brand_name(self) -> Optional[str]:
        return self.brand.name if self.brand is not None else None

    @property
    def spu_name(self) -> Optional[str]:
        return self.spu.name if self.spu is not None else None


class CommentItem(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "comment_items"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    group_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("comment_groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    package_type: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    reply_content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    use_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    group: Mapped["CommentGroup"] = relationship("CommentGroup", back_populates="items")

    @property
    def group_name(self) -> Optional[str]:
        return self.group.name if self.group is not None else None


def _default_mapping_display_name(context: Any) -> str:
    params = context.get_current_parameters() or {}
    return str(params.get("goods_name") or "").strip()[:200]


class YunyekaGoodsMapping(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "yunyeka_goods_mappings"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    goods_id: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    goods_name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(
        String(200), default=_default_mapping_display_name, nullable=False
    )
    packaging_kind: Mapped[str] = mapped_column(
        String(32), default="text_comment", index=True, nullable=False
    )
    requires_comments: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    goods_type: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    goods_price: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    goods_min_num: Mapped[int] = mapped_column(Integer, nullable=False)
    goods_max_num: Mapped[int] = mapped_column(Integer, nullable=False)
    goods_beishu: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    goods_refund: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    goods_cfxd: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    raw_params: Mapped[Any] = mapped_column(JSON, default=list, nullable=False)
    field_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_default_crude: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)


class PackagingOrder(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "packaging_orders"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    material_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("materials.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    photo_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    short_url_snapshot: Mapped[str] = mapped_column(String(500), nullable=False)
    package_type: Mapped[str] = mapped_column(String(16), nullable=False)
    packaging_kind: Mapped[str] = mapped_column(
        String(32), default="text_comment", index=True, nullable=False
    )
    goods_display_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    group_allocations: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(
        JSON, nullable=True
    )
    comment_count: Mapped[int] = mapped_column(Integer, nullable=False)
    selected_comment_ids: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    comments_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    yunyeka_goods_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    haichuang_credential_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("credential_pool_items.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    yunyeka_order_id: Mapped[Optional[str]] = mapped_column(
        String(128), index=True, nullable=True
    )
    customer_sn: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    order_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    order_start_num: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    order_end_num: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    order_num: Mapped[int] = mapped_column(Integer, nullable=False)
    order_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 6), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", index=True, nullable=False
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confirmed_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, index=True, nullable=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_packaging_orders_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    auto_rule_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "auto_packaging_rules.id",
            name="fk_packaging_orders_auto_rule_id",
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )
    auto_reply_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    material: Mapped["Material"] = relationship("Material", back_populates="orders")
    reply_task: Mapped[Optional["CommentReplyTask"]] = relationship(
        "CommentReplyTask",
        back_populates="order",
        uselist=False,
        cascade="all, delete-orphan",
    )


class AutoPackagingRule(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "auto_packaging_rules"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_auto_packaging_rules_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    spu_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brand_spus.id", name="fk_auto_packaging_rules_spu_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    oauth_account_ids: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    include_keywords: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    exclude_keywords: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    date_mode: Mapped[str] = mapped_column(String(16), default="recent_days", nullable=False)
    recent_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    fixed_start_date: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    fixed_end_date: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    metric_date_mode: Mapped[str] = mapped_column(String(24), default="recent_7d", nullable=False)
    metric_filters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    metric_sort_by: Mapped[str] = mapped_column(String(24), default="cost_desc", nullable=False)
    modes_config: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    auto_reply_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, index=True, nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    max_materials_per_run: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_materials_per_day: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    min_balance_guard: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("50.00"), nullable=False
    )
    feishu_group_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "feishu_notification_groups.id",
            name="fk_auto_packaging_rules_feishu_group_id",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    feishu_group_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True, nullable=True)
    last_run_status: Mapped[str] = mapped_column(String(32), default="idle", nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[int]] = mapped_column(BigIntType, index=True, nullable=True)
    updated_by: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True, index=True)

    runs: Mapped[list["AutoPackagingRun"]] = relationship(
        "AutoPackagingRun",
        back_populates="rule",
        cascade="all, delete-orphan",
        order_by="AutoPackagingRun.id.desc()",
    )


class AutoPackagingRun(Base):
    __tablename__ = "auto_packaging_runs"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    rule_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("auto_packaging_rules.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    trigger_type: Mapped[str] = mapped_column(String(16), default="scheduled", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    scanned_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    matched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    skipped_packaged_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ordered_material_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_order_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_order_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), default=Decimal("0.00"), nullable=False
    )
    balance_snapshot: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    details: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow_naive, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    rule: Mapped["AutoPackagingRule"] = relationship("AutoPackagingRule", back_populates="runs")


class AutoPackagingQueueItem(Base, TimestampMixin):
    __tablename__ = "auto_packaging_queue_items"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    rule_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey(
            "auto_packaging_rules.id",
            name="fk_auto_packaging_queue_rule_id",
            ondelete="CASCADE",
        ),
        index=True,
        nullable=False,
    )
    run_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey(
            "auto_packaging_runs.id",
            name="fk_auto_packaging_queue_run_id",
            ondelete="SET NULL",
        ),
        index=True,
        nullable=True,
    )
    material_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey(
            "materials.id",
            name="fk_auto_packaging_queue_material_id",
            ondelete="CASCADE",
        ),
        index=True,
        nullable=False,
    )
    photo_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    photo_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    yunyeka_goods_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    mode_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal("0.00"), nullable=False
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", index=True, nullable=False
    )
    packaging_order_id: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metrics_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class CommentReplyTask(Base, TimestampMixin):
    __tablename__ = "comment_reply_tasks"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    order_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("packaging_orders.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    material_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("materials.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    photo_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    advertiser_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    brand_id: Mapped[Optional[int]] = mapped_column(
        BigIntType,
        ForeignKey("brands.id", name="fk_comment_reply_tasks_brand_id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), default="pending", index=True, nullable=False
    )
    total_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    replied_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    confirmed_hidden_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    suspected_hidden_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    poll_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_poll_attempts: Mapped[int] = mapped_column(Integer, default=6, nullable=False)
    poll_interval_minutes: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    next_poll_at: Mapped[Optional[datetime]] = mapped_column(DateTime, index=True, nullable=True)
    last_polled_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    channel_used: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    order: Mapped["PackagingOrder"] = relationship("PackagingOrder", back_populates="reply_task")
    items: Mapped[list["CommentReplyItem"]] = relationship(
        "CommentReplyItem",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="CommentReplyItem.id.asc()",
    )


class CommentReplyItem(Base):
    __tablename__ = "comment_reply_items"
    __table_args__ = MYSQL_TABLE_ARGS

    id: Mapped[BigIntPK]
    task_id: Mapped[int] = mapped_column(
        BigIntType,
        ForeignKey("comment_reply_tasks.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    comment_item_id: Mapped[Optional[int]] = mapped_column(BigIntType, nullable=True)
    comment_content: Mapped[str] = mapped_column(Text, nullable=False)
    reply_content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    matched_kuaishou_comment_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    matched_reply_to_user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    kuaishou_comment_status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    replied_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False
    )

    task: Mapped["CommentReplyTask"] = relationship("CommentReplyTask", back_populates="items")
