from __future__ import annotations

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.auth import Brand, BrandSpu, Permission, Role, User
from app.models.base import utcnow_naive
from app.models.live import FeishuNotificationGroup, FeishuWebhook, LiveRoom
from app.models.notification import Announcement
from app.models.packaging import (
    AutoPackagingRule,
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.system import (
    CredentialPoolItem,
    ExternalCredential,
    KuaishouOAuthAccount,
    SystemConfig,
)
from app.models.visibility import CreatorAccount, VisibilityLog


def test_all_19_entity_tables_and_visibility_logs_have_audit_columns(
    db_session: Session,
) -> None:
    inspector = inspect(db_session.get_bind())
    entity_tables = [
        "brands",
        "brand_spus",
        "users",
        "roles",
        "feishu_notification_groups",
        "feishu_webhooks",
        "live_rooms",
        "materials",
        "comment_groups",
        "comment_items",
        "packaging_orders",
        "yunyeka_goods_mappings",
        "auto_packaging_rules",
        "creator_accounts",
        "credential_pool_items",
        "external_credentials",
        "kuaishou_oauth_accounts",
        "system_configs",
        "announcements",
    ]
    expected_6 = {
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "deleted_at",
        "deleted_by",
    }
    for tbl in entity_tables:
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        assert expected_6.issubset(cols), f"{tbl} missing audit cols: {expected_6 - cols}"

    vis_cols = {c["name"] for c in inspector.get_columns("visibility_logs")}
    assert {"created_at", "updated_at", "created_by", "updated_by"}.issubset(vis_cols)


def test_updated_by_and_soft_delete_cascades_and_tombstones(
    client,
    db_session: Session,
    super_admin_token: str,
) -> None:
    admin_user = db_session.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    headers = {"Authorization": f"Bearer {super_admin_token}"}

    # 1. Brand + SPU: create -> update -> soft delete cascade -> recreate same name/code
    r_b = client.post(
        "/api/v1/brands",
        headers=headers,
        json={"name": "软删测试品牌", "code": "soft_del_brand", "is_active": True},
    )
    assert r_b.status_code == 201, r_b.text
    bid = r_b.json()["id"]

    r_b_upd = client.patch(
        f"/api/v1/brands/{bid}",
        headers=headers,
        json={"logo_text": "软"},
    )
    assert r_b_upd.status_code == 200, r_b_upd.text
    assert db_session.scalar(select(Brand).where(Brand.id == bid)).updated_by == admin_user.id

    r_spu = client.post(
        f"/api/v1/brands/{bid}/spus",
        headers=headers,
        json={"name": "软删测试SPU", "is_active": True},
    )
    assert r_spu.status_code == 201, r_spu.text
    sid = r_spu.json()["id"]

    r_spu_upd = client.patch(
        f"/api/v1/brands/spus/{sid}",
        headers=headers,
        json={"description": "已更新"},
    )
    assert r_spu_upd.status_code == 200
    assert db_session.scalar(select(BrandSpu).where(BrandSpu.id == sid)).updated_by == admin_user.id

    # Delete brand -> cascades to SPU and tombstones unique code/name
    r_b_del = client.delete(f"/api/v1/brands/{bid}", headers=headers)
    assert r_b_del.status_code == 200, r_b_del.text

    db_session.expire_all()
    assert db_session.scalar(select(Brand).where(Brand.id == bid)) is None
    assert db_session.scalar(select(BrandSpu).where(BrandSpu.id == sid)) is None

    b_deleted = db_session.scalar(
        select(Brand).execution_options(include_deleted=True).where(Brand.id == bid)
    )
    spu_deleted = db_session.scalar(
        select(BrandSpu).execution_options(include_deleted=True).where(BrandSpu.id == sid)
    )
    assert b_deleted is not None and b_deleted.deleted_at is not None and b_deleted.deleted_by == admin_user.id
    assert spu_deleted is not None and spu_deleted.deleted_at is not None and spu_deleted.deleted_by == admin_user.id

    # Recreate brand with exact same name & code
    r_b2 = client.post(
        "/api/v1/brands",
        headers=headers,
        json={"name": "软删测试品牌", "code": "soft_del_brand", "is_active": True},
    )
    assert r_b2.status_code == 201, r_b2.text
    bid2 = r_b2.json()["id"]
    assert bid2 != bid

    # 2. Feishu group + webhook: update + cascade soft delete + recreate same name
    r_fg = client.post(
        "/api/v1/feishu/groups",
        headers=headers,
        json={
            "name": "软删飞书组",
            "brand_id": bid2,
            "webhooks": [{"name": "wh1", "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test1"}],
        },
    )
    assert r_fg.status_code == 201, r_fg.text
    fg_id = r_fg.json()["id"]
    wh_id = r_fg.json()["webhooks"][0]["id"]

    r_fg_upd = client.patch(
        f"/api/v1/feishu/groups/{fg_id}",
        headers=headers,
        json={
            "description": "updated",
            "webhooks": [{"id": wh_id, "name": "wh1-upd", "is_active": True}],
        },
    )
    assert r_fg_upd.status_code == 200
    assert db_session.scalar(select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == fg_id)).updated_by == admin_user.id
    assert db_session.scalar(select(FeishuWebhook).where(FeishuWebhook.id == wh_id)).updated_by == admin_user.id

    assert client.delete(f"/api/v1/feishu/groups/{fg_id}", headers=headers).status_code == 200
    db_session.expire_all()
    assert db_session.scalar(select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == fg_id)) is None
    assert db_session.scalar(select(FeishuWebhook).where(FeishuWebhook.id == wh_id)) is None
    fg_del = db_session.scalar(
        select(FeishuNotificationGroup).execution_options(include_deleted=True).where(FeishuNotificationGroup.id == fg_id)
    )
    wh_del = db_session.scalar(
        select(FeishuWebhook).execution_options(include_deleted=True).where(FeishuWebhook.id == wh_id)
    )
    assert fg_del is not None and fg_del.deleted_by == admin_user.id
    assert wh_del is not None and wh_del.deleted_by == admin_user.id

    # Recreate Feishu group with same name
    r_fg2 = client.post(
        "/api/v1/feishu/groups",
        headers=headers,
        json={"name": "软删飞书组", "brand_id": bid2, "webhooks": []},
    )
    assert r_fg2.status_code == 201, r_fg2.text

    # 3. Announcement: create -> update -> soft delete
    r_ann = client.post(
        "/api/v1/announcements",
        headers=headers,
        json={"title": "审计测试公告", "content": "内容", "category": "announcement"},
    )
    assert r_ann.status_code == 201
    ann_id = r_ann.json()["id"]
    assert client.put(f"/api/v1/announcements/{ann_id}", headers=headers, json={"title": "公告2"}).status_code == 200
    assert db_session.scalar(select(Announcement).where(Announcement.id == ann_id)).updated_by == admin_user.id
    assert client.delete(f"/api/v1/announcements/{ann_id}", headers=headers).status_code == 200
    db_session.expire_all()
    assert db_session.scalar(select(Announcement).where(Announcement.id == ann_id)) is None
    ann_del = db_session.scalar(
        select(Announcement).execution_options(include_deleted=True).where(Announcement.id == ann_id)
    )
    assert ann_del is not None and ann_del.deleted_by == admin_user.id

    # 4. SystemConfig + ExternalCredential natural-key soft delete & revive
    r_cfg = client.put(
        "/api/v1/system/configs",
        headers=headers,
        json={"configs": {"test_audit_key": "v1"}},
    )
    assert r_cfg.status_code == 200
    assert db_session.scalar(select(SystemConfig).where(SystemConfig.key == "test_audit_key")).updated_by == admin_user.id

    r_cred = client.put(
        "/api/v1/system/credentials/sandbase",
        headers=headers,
        json={"payload": {"api_key": "sb-test-123"}},
    )
    assert r_cred.status_code == 200
    assert client.delete("/api/v1/system/credentials/sandbase", headers=headers).status_code == 200
    db_session.expire_all()
    assert db_session.scalar(select(ExternalCredential).where(ExternalCredential.provider == "sandbase")) is None
    cred_del = db_session.scalar(
        select(ExternalCredential).execution_options(include_deleted=True).where(ExternalCredential.provider == "sandbase")
    )
    assert cred_del is not None and cred_del.deleted_by == admin_user.id
    # Revive on re-put
    r_cred2 = client.put(
        "/api/v1/system/credentials/sandbase",
        headers=headers,
        json={"payload": {"api_key": "sb-test-456"}},
    )
    assert r_cred2.status_code == 200
    db_session.expire_all()
    cred_revived = db_session.scalar(select(ExternalCredential).where(ExternalCredential.provider == "sandbase"))
    assert cred_revived is not None and cred_revived.deleted_at is None and cred_revived.updated_by == admin_user.id


def test_comment_group_per_creator_uniqueness_and_cascade_soft_delete(
    client,
    db_session: Session,
    super_admin_token: str,
    operator_token: str,
) -> None:
    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None
    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    other_user = User(
        username="comment_other_user",
        display_name="同组名测试员",
        password_hash=hash_password("Test123456!"),
        is_active=True,
        roles=list(op_user.roles),
        brands=[brand],
        created_by=op_user.id,
    )
    db_session.add(other_user)
    db_session.commit()
    other_token = client.post(
        "/api/v1/auth/login",
        json={"username": "comment_other_user", "password": "Test123456!"},
    ).json()["access_token"]

    op_h = {"Authorization": f"Bearer {operator_token}"}
    other_h = {"Authorization": f"Bearer {other_token}"}

    # Both users can create "同名种草组" under the exact same brand & package_type
    r1 = client.post(
        "/api/v1/comments/groups",
        headers=op_h,
        json={"name": "同名种草组", "package_type": "crude", "brand_id": brand.id},
    )
    assert r1.status_code == 201, r1.text
    g1_id = r1.json()["id"]

    r2 = client.post(
        "/api/v1/comments/groups",
        headers=other_h,
        json={"name": "同名种草组", "package_type": "crude", "brand_id": brand.id},
    )
    assert r2.status_code == 201, r2.text

    # Same user cannot create duplicate active group
    r_dup = client.post(
        "/api/v1/comments/groups",
        headers=op_h,
        json={"name": "同名种草组", "package_type": "crude", "brand_id": brand.id},
    )
    assert r_dup.status_code == 409

    # Add item, update item, then soft-delete group -> cascades to item
    r_item = client.post(
        "/api/v1/comments/items",
        headers=op_h,
        json={"group_id": g1_id, "package_type": "crude", "content": "测试文案"},
    )
    assert r_item.status_code == 201
    item_id = r_item.json()[0]["id"]
    assert client.patch(
        f"/api/v1/comments/items/{item_id}",
        headers=op_h,
        json={"content": "测试文案2"},
    ).status_code == 200
    assert db_session.scalar(select(CommentItem).where(CommentItem.id == item_id)).updated_by == op_user.id

    assert client.delete(f"/api/v1/comments/groups/{g1_id}", headers=op_h).status_code == 200
    db_session.expire_all()
    assert db_session.scalar(select(CommentGroup).where(CommentGroup.id == g1_id)) is None
    assert db_session.scalar(select(CommentItem).where(CommentItem.id == item_id)) is None
    item_del = db_session.scalar(
        select(CommentItem).execution_options(include_deleted=True).where(CommentItem.id == item_id)
    )
    assert item_del is not None and item_del.deleted_by == op_user.id

    # After soft-delete, same user can recreate "同名种草组"
    r1_re = client.post(
        "/api/v1/comments/groups",
        headers=op_h,
        json={"name": "同名种草组", "package_type": "crude", "brand_id": brand.id},
    )
    assert r1_re.status_code == 201, r1_re.text


def test_material_natural_key_revive_and_order_cascade_soft_delete(
    client,
    db_session: Session,
    operator_token: str,
) -> None:
    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None
    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None
    op_h = {"Authorization": f"Bearer {operator_token}"}

    mat = Material(
        photo_id="5299999999999999991",
        photo_name="待软删素材",
        brand_id=brand.id,
        created_by=op_user.id,
    )
    db_session.add(mat)
    db_session.flush()
    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot="https://v.kuaishou.com/test1",
        package_type="crude",
        packaging_kind="text_comment",
        comment_count=1,
        customer_sn="sn_soft_del_test_1",
        order_num=1,
        brand_id=brand.id,
        created_by=op_user.id,
    )
    db_session.add(order)
    db_session.commit()

    # Delete with confirm_with_orders=True -> soft deletes both material and order
    r_del = client.delete(
        f"/api/v1/materials/{mat.photo_id}?confirm_with_orders=true",
        headers=op_h,
    )
    assert r_del.status_code == 200, r_del.text
    db_session.expire_all()
    assert db_session.scalar(select(Material).where(Material.id == mat.id)) is None
    assert db_session.scalar(select(PackagingOrder).where(PackagingOrder.id == order.id)) is None
    ord_del = db_session.scalar(
        select(PackagingOrder).execution_options(include_deleted=True).where(PackagingOrder.id == order.id)
    )
    assert ord_del is not None and ord_del.deleted_by == op_user.id

    # Revive via refresh_material_short_url service
    from unittest.mock import patch
    from app.services.packaging import refresh_material_short_url

    with patch(
        "app.services.packaging.generate_share_short_url",
        return_value=("https://v.kuaishou.com/revived", "revived share"),
    ):
        revived = refresh_material_short_url(
            db_session,
            "5299999999999999991",
            brand_id=brand.id,
            created_by=op_user.id,
        )
    assert revived.id == mat.id
    assert revived.deleted_at is None
    assert revived.deleted_by is None
    assert revived.updated_by == op_user.id


def test_visibility_logs_rbac_isolation_and_operator_name(
    client,
    db_session: Session,
    super_admin_token: str,
    operator_token: str,
) -> None:
    assert "visibility:read_all" in set(db_session.scalars(select(Permission.code)).all())

    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    admin_user = db_session.scalar(select(User).where(User.username == "admin"))
    assert op_user is not None and admin_user is not None
    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    lg_op = VisibilityLog(
        photo_id="5200000000000000101",
        action="delete_only",
        result_status="success",
        operator_id=op_user.id,
        created_by=op_user.id,
        brand_id=brand.id,
        created_at=utcnow_naive(),
    )
    lg_admin = VisibilityLog(
        photo_id="5200000000000000102",
        action="delete_only",
        result_status="success",
        operator_id=admin_user.id,
        created_by=admin_user.id,
        brand_id=brand.id,
        created_at=utcnow_naive(),
    )
    db_session.add_all([lg_op, lg_admin])
    db_session.commit()

    # Operator (without visibility:read_all) sees only their own log
    r_op = client.get("/api/v1/visibility/logs", headers={"Authorization": f"Bearer {operator_token}"})
    assert r_op.status_code == 200
    op_items = r_op.json()["items"]
    op_pids = {x["photo_id"] for x in op_items}
    assert "5200000000000000101" in op_pids
    assert "5200000000000000102" not in op_pids
    matched = next(x for x in op_items if x["photo_id"] == "5200000000000000101")
    assert matched["operator_name"] == (op_user.display_name or op_user.username)
    assert matched["created_by"] == op_user.id

    # Super admin sees all logs
    r_adm = client.get("/api/v1/visibility/logs", headers={"Authorization": f"Bearer {super_admin_token}"})
    assert r_adm.status_code == 200
    adm_pids = {x["photo_id"] for x in r_adm.json()["items"]}
    assert {"5200000000000000101", "5200000000000000102"}.issubset(adm_pids)


def test_audit_labels_for_automation_announcements_notifications_and_skip_read_acks(
    client,
    db_session: Session,
    super_admin_token: str,
) -> None:
    from app.core.audit import RESOURCE_TYPE_LABELS, resolve_audit_action_label
    from app.models.auth import AuditLog
    from app.models.notification import InAppNotification

    assert RESOURCE_TYPE_LABELS["automation"] == "自动化包装规则"
    assert RESOURCE_TYPE_LABELS["announcements"] == "公告与更新日志"
    assert RESOURCE_TYPE_LABELS["notifications"] == "站内通知"

    assert resolve_audit_action_label("POST", "/api/v1/automation/rules", "post") == "新建自动化包装规则"
    assert resolve_audit_action_label("PUT", "/api/v1/automation/rules/1", "put") == "编辑自动化包装规则"
    assert resolve_audit_action_label("DELETE", "/api/v1/automation/rules/1", "delete") == "删除自动化包装规则"
    assert (
        resolve_audit_action_label(
            "PATCH", "/api/v1/automation/rules/1/toggle", "patch", {"body": {"enabled": True}}
        )
        == "开启自动化包装规则"
    )
    assert (
        resolve_audit_action_label(
            "PATCH", "/api/v1/automation/rules/1/toggle", "patch", {"body": {"enabled": False}}
        )
        == "暂停自动化包装规则"
    )
    assert resolve_audit_action_label("POST", "/api/v1/automation/rules/1/dry-run", "post") == "试运行预览自动化规则"
    assert resolve_audit_action_label("POST", "/api/v1/automation/rules/1/run-now", "post") == "立即执行自动化规则"

    assert (
        resolve_audit_action_label(
            "POST", "/api/v1/announcements", "post", {"body": {"category": "announcement"}}
        )
        == "发布站内公告"
    )
    assert (
        resolve_audit_action_label(
            "POST", "/api/v1/announcements", "post", {"body": {"category": "changelog"}}
        )
        == "发布版本更新日志"
    )
    assert resolve_audit_action_label("DELETE", "/api/v1/announcements/5", "delete") == "删除站内公告"
    assert resolve_audit_action_label("POST", "/api/v1/announcements/5/read", "post") == "标记公告已读"
    assert resolve_audit_action_label("POST", "/api/v1/announcements/read-all", "post") == "全部标记公告已读"
    assert resolve_audit_action_label("POST", "/api/v1/notifications/9/read", "post") == "标记站内通知已读"
    assert resolve_audit_action_label("POST", "/api/v1/notifications/read-all", "post") == "全部标记站内通知已读"

    headers = {"Authorization": f"Bearer {super_admin_token}"}
    notif = InAppNotification(
        category="system_notice",
        level="info",
        title="测试通知",
        content="内容",
        user_id=None,
        is_read=False,
    )
    db_session.add(notif)
    db_session.commit()
    db_session.refresh(notif)

    r_ann = client.post(
        "/api/v1/announcements",
        headers=headers,
        json={"title": "中文审计公告", "content": "正文", "category": "announcement"},
    )
    assert r_ann.status_code == 201
    ann_id = r_ann.json()["id"]

    before_cnt = len(db_session.scalars(select(AuditLog)).all())

    assert client.post(f"/api/v1/notifications/{notif.id}/read", headers=headers).status_code == 200
    assert client.post("/api/v1/notifications/read-all", headers=headers).status_code == 200
    assert client.post(f"/api/v1/announcements/{ann_id}/read", headers=headers).status_code == 200
    assert client.post("/api/v1/announcements/read-all", headers=headers).status_code == 200

    after_cnt = len(db_session.scalars(select(AuditLog)).all())
    assert after_cnt == before_cnt

    r_logs = client.get(
        "/api/v1/audit/logs",
        params={"resource_type": "announcements"},
        headers=headers,
    )
    assert r_logs.status_code == 200
    items = r_logs.json()["items"]
    assert len(items) >= 1
    assert items[0]["resource_label"] == "公告与更新日志"
    assert "发布站内公告「中文审计公告」" == items[0]["action_description"]
