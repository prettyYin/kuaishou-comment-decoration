from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_str
from app.core.rbac import ALL_PERMISSION_CODES, DEMO_BRAND_CODE, PRESET_ROLES
from app.core.security import hash_password
from app.models.auth import Brand, BrandSpu, Permission, Role, User
from app.models.base import utcnow_naive
from app.models.live import FeishuNotificationGroup, FeishuSendLog, FeishuWebhook, LiveRoom, LiveStatusLog
from app.models.packaging import (
    AutoPackagingRule,
    AutoPackagingRun,
    CommentGroup,
    CommentItem,
    CommentReplyItem,
    CommentReplyTask,
    Material,
    PackagingOrder,
)
from app.models.visibility import CreatorAccount, VisibilityLog


def seed_viewer_demo_data(
    db: Session,
    *,
    guest_username: str = "guest",
    guest_password: str = "Guest@2026",
) -> dict[str, Any]:
    """Idempotently seed isolated demo brand, guest viewer user, and realistic fake data."""
    now = utcnow_naive()

    # 1. Ensure viewer role holds canonical read-only permissions (no announcement:read)
    perm_map = {p.code: p for p in db.scalars(select(Permission)).all()}
    viewer_role = db.scalar(select(Role).where(Role.code == "viewer"))
    viewer_cfg = PRESET_ROLES["viewer"]
    if viewer_role is None:
        viewer_role = Role(
            code="viewer",
            name=str(viewer_cfg["name"]),
            description=str(viewer_cfg["description"]),
            is_system=True,
        )
        db.add(viewer_role)
    viewer_codes = list(viewer_cfg["permissions"])  # type: ignore[arg-type]
    viewer_role.permissions = [
        perm_map[c] for c in ALL_PERMISSION_CODES if c in viewer_codes and c in perm_map
    ]
    db.flush()

    # 2. Demo Brand ('demo_showcase' / '星澜美妆（演示）') & 2 SPUs
    demo_brand = db.scalar(select(Brand).where(Brand.code == DEMO_BRAND_CODE))
    if demo_brand is None:
        demo_brand = Brand(
            code=DEMO_BRAND_CODE,
            name="星澜美妆（演示）",
            logo_text="星",
            accent_color="#ff4d6d",
            sort_order=999,
            is_active=True,
        )
        db.add(demo_brand)
        db.flush()

    spu_specs = [
        ("水光精华液", "demo_serum", "高保湿玻尿酸精华演示商品", 1),
        ("丝绒持妆粉底液", "demo_foundation", "长效控油持妆粉底液演示商品", 2),
    ]
    spus: dict[str, BrandSpu] = {}
    for s_name, s_code, s_desc, s_sort in spu_specs:
        spu = db.scalar(
            select(BrandSpu).where(BrandSpu.brand_id == demo_brand.id, BrandSpu.name == s_name)
        )
        if spu is None:
            spu = BrandSpu(
                brand_id=demo_brand.id,
                name=s_name,
                code=s_code,
                description=s_desc,
                sort_order=s_sort,
                is_active=True,
            )
            db.add(spu)
            db.flush()
        spus[s_code] = spu

    # 3. Standard enabled guest viewer account (leaves viewer_zwz untouched)
    guest = db.scalar(select(User).where(User.username == guest_username))
    if guest is None:
        guest = User(
            username=guest_username,
            display_name="演示访客",
            password_hash=hash_password(guest_password),
            is_active=True,
            must_change_password=False,
        )
        db.add(guest)
    else:
        guest.is_active = True
        guest.must_change_password = False
        if not guest.display_name:
            guest.display_name = "演示访客"
    guest.roles = [viewer_role]
    guest.brands = [demo_brand]
    db.flush()

    # 4. Demo Feishu Group + inactive mock webhook + 3 send logs
    feishu_group = db.scalar(
        select(FeishuNotificationGroup).where(
            FeishuNotificationGroup.brand_id == demo_brand.id,
            FeishuNotificationGroup.name == "星澜演示通知群",
        )
    )
    if feishu_group is None:
        feishu_group = FeishuNotificationGroup(
            name="星澜演示通知群",
            description="访客演示专用虚拟飞书通知群（非真实 Webhook）",
            is_active=True,
            brand_id=demo_brand.id,
            created_by=guest.id,
        )
        db.add(feishu_group)
        db.flush()

    feishu_wh = db.scalar(
        select(FeishuWebhook).where(
            FeishuWebhook.group_id == feishu_group.id,
            FeishuWebhook.name == "演示群机器人（已禁用真实推送）",
        )
    )
    if feishu_wh is None:
        feishu_wh = FeishuWebhook(
            group_id=feishu_group.id,
            name="演示群机器人（已禁用真实推送）",
            webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/demo-only"),
            is_active=False,
            last_test_at=now - timedelta(hours=3),
            last_test_status="success",
        )
        db.add(feishu_wh)
        db.flush()

    # 5. Demo Live Rooms (4 rooms) + 6 status logs
    room_specs = [
        ("demo_live_001", "星澜官方旗舰直播间", "live", "https://live.kuaishou.com/u/demo_live_001", now - timedelta(hours=2, minutes=15), 8100),
        ("demo_live_002", "星澜达人严选专场", "live", "https://live.kuaishou.com/u/demo_live_002", now - timedelta(minutes=48), 2880),
        ("demo_live_003", "星澜美妆护肤夜场", "offline", "https://live.kuaishou.com/u/demo_live_003", now - timedelta(hours=7), 10800),
        ("demo_live_004", "星澜新品测评直播间", "paused_auth", "https://live.kuaishou.com/u/demo_live_004", now - timedelta(days=1), 7200),
    ]
    demo_rooms: list[LiveRoom] = []
    for raw_id, anchor, st, url, last_live, dur in room_specs:
        room = db.scalar(
            select(LiveRoom).where(LiveRoom.brand_id == demo_brand.id, LiveRoom.input_raw == raw_id)
        )
        if room is None:
            room = LiveRoom(
                input_raw=raw_id,
                input_type="account_id",
                anchor_name=anchor,
                live_url=url,
                source_type="public_web",
                current_status=st,
                is_monitoring=(st != "paused_auth"),
                debounce_threshold=2,
                feishu_group_id=feishu_group.id,
                feishu_group_ids_json=f"[{feishu_group.id}]",
                brand_id=demo_brand.id,
                created_by=guest.id,
                live_started_at=last_live if st == "live" else None,
                last_checked_at=now - timedelta(minutes=1),
                last_error="演示授权暂停状态示例" if st == "paused_auth" else None,
            )
            db.add(room)
            db.flush()
        demo_rooms.append(room)

    existing_live_logs = db.query(LiveStatusLog).filter(LiveStatusLog.room_id.in_([r.id for r in demo_rooms])).count()
    if existing_live_logs == 0:
        for idx, (rm, ev, st, dur) in enumerate(
            [
                (demo_rooms[0], "live_start", "live", None),
                (demo_rooms[1], "live_start", "live", None),
                (demo_rooms[2], "live_end", "offline", 10800),
                (demo_rooms[2], "live_start", "live", None),
                (demo_rooms[0], "live_end", "offline", 9420),
                (demo_rooms[3], "paused_auth", "paused_auth", None),
            ]
        ):
            db.add(
                LiveStatusLog(
                    room_id=rm.id,
                    event_type=ev,
                    status=st,
                    source_used="public_page",
                    duration_seconds=dur,
                    created_at=now - timedelta(hours=idx + 1),
                )
            )

    existing_fs_logs = db.query(FeishuSendLog).filter(FeishuSendLog.group_id == feishu_group.id).count()
    if existing_fs_logs == 0:
        for idx, (ev, title) in enumerate(
            [
                ("live_start", "开播提醒 · 星澜官方旗舰直播间"),
                ("live_end", "下播提醒 · 星澜美妆护肤夜场"),
                ("balance_low", "嗨创余额不足告警"),
            ]
        ):
            db.add(
                FeishuSendLog(
                    group_id=feishu_group.id,
                    webhook_id=feishu_wh.id,
                    room_id=demo_rooms[0].id if idx < 2 else None,
                    event_type=ev,
                    payload={"card": {"header": {"title": {"content": title}}}},
                    success=True,
                    response_text="[DEMO] 演示推送记录",
                    created_at=now - timedelta(hours=idx + 1),
                )
            )

    # 6. Demo Comment Groups (2) + Comment Items (12)
    group_specs = [
        (
            "水光精华种草组",
            spus["demo_serum"].id,
            [
                ("干皮秋冬用完真的水润一整天，上妆完全不卡粉！", "感谢姐妹认可，秋冬补水选这支就对了～"),
                ("已经回购第三瓶了，吸收超快完全不黏腻", "老粉福利可以直接蹲直播间1号链接哦！"),
                ("熬夜暗沉脸救星，早上起来皮肤透亮很多", "坚持早晚使用提亮效果更明显呢～"),
                ("敏感肌用着也很温和，退红保湿效果绝了", "无酒精配方敏感肌也可以放心冲！"),
                ("质地像水一样清透，叠涂面霜也不搓泥", "日常护肤打底超百搭！"),
                ("闺蜜推荐入手的，性价比比大牌还香", "现在拍还送同款小样体验装哦～"),
            ],
        ),
        (
            "粉底液控油话术组",
            spus["demo_foundation"].id,
            [
                ("混油皮带妆 10 小时鼻翼都没斑驳，越夜越美丽！", "混油皮闭眼入，定妆后持妆更久～"),
                ("遮瑕力很在线，痘印基本一层就能遮七八成", "瑕疵皮少量多次拍开妆效更自然！"),
                ("色号很贴合亚洲黄一白，完全不假面不暗沉", "选对色号直接妈生好皮质感！"),
                ("奶油肌妆效绝绝子，毛孔瞬间隐形了", "搭配湿用粉扑服帖度翻倍哦～"),
                ("昨天吃火锅出汗都没脱妆，真的锁死这瓶", "成膜后防水防汗力超能打！"),
                ("轻薄透气不闷痘，夏天用也毫无负担", "日常通勤快速上妆 3 分钟搞定！"),
            ],
        ),
    ]
    demo_groups: list[CommentGroup] = []
    demo_items_by_group: dict[int, list[CommentItem]] = {}
    for g_name, spu_id, item_pairs in group_specs:
        grp = db.scalar(
            select(CommentGroup).where(
                CommentGroup.brand_id == demo_brand.id,
                CommentGroup.name == g_name,
            )
        )
        if grp is None:
            grp = CommentGroup(
                name=g_name,
                package_type="crude",
                description="访客演示用粗包文案分组",
                brand_id=demo_brand.id,
                spu_id=spu_id,
                created_by=guest.id,
            )
            db.add(grp)
            db.flush()
        demo_groups.append(grp)
        existing_items = list(
            db.scalars(select(CommentItem).where(CommentItem.group_id == grp.id).order_by(CommentItem.id)).all()
        )
        if not existing_items:
            for c_text, r_text in item_pairs:
                ci = CommentItem(
                    group_id=grp.id,
                    package_type="crude",
                    content=c_text,
                    reply_content=r_text,
                    is_active=True,
                    use_count=2,
                )
                db.add(ci)
                existing_items.append(ci)
            db.flush()
        demo_items_by_group[grp.id] = existing_items

    # 7. Demo Materials (8)
    material_specs = [
        ("demo_photo_001", "261215-星澜-水光精华液-秋冬补水实测-01", "demo_serum", True, 2, 1842.50, 7920.00, 4.30, 68, 84200, 2947, 0.0350, 0.0231, 21.88, 0.4820, 0.3150, 0.1420),
        ("demo_photo_002", "261215-星澜-水光精华液-敏感肌退红对比-02", "demo_serum", True, 2, 1290.00, 5289.00, 4.10, 45, 61500, 2091, 0.0340, 0.0215, 20.98, 0.4610, 0.2980, 0.1310),
        ("demo_photo_003", "261216-星澜-丝绒粉底液-混油皮10h持妆-03", "demo_foundation", True, 2, 2360.80, 10860.00, 4.60, 86, 112000, 4256, 0.0380, 0.0202, 21.08, 0.5120, 0.3440, 0.1580),
        ("demo_photo_004", "261216-星澜-丝绒粉底液-痘印遮瑕一镜到底-04", "demo_foundation", True, 2, 980.40, 3920.00, 4.00, 32, 48600, 1701, 0.0350, 0.0188, 20.17, 0.4450, 0.2810, 0.1190),
        ("demo_photo_005", "261216-星澜-水光精华液-早八护肤流程-05", "demo_serum", True, 2, 645.20, 2710.00, 4.20, 23, 31800, 1081, 0.0340, 0.0213, 20.29, 0.4320, 0.2670, 0.1120),
        ("demo_photo_006", "261217-星澜-丝绒粉底液-吃火锅防脱妆挑战-06", "demo_foundation", False, 0, 412.00, 1680.00, 4.08, 14, 22400, 784, 0.0350, 0.0179, 18.39, 0.4710, 0.3020, 0.1290),
        ("demo_photo_007", "261217-星澜-水光精华液-成分党解析-07", "demo_serum", False, 0, 286.50, 1140.00, 3.98, 10, 15900, 524, 0.0330, 0.0191, 18.02, 0.4180, 0.2510, 0.1040),
        ("demo_photo_008", "261217-星澜-丝绒粉底液-黄一白试色合集-08", "demo_foundation", False, 0, 198.00, 890.00, 4.49, 8, 11200, 414, 0.0370, 0.0193, 17.68, 0.4950, 0.3280, 0.1460),
    ]
    demo_materials: list[Material] = []
    for idx, (pid, pname, spu_key, pkg, pkg_cnt, cost, gmv, roi, orders_cnt, imp, clk, ctr, cvr, cpm, p3, p5, pend) in enumerate(material_specs):
        mat = db.scalar(select(Material).where(Material.photo_id == pid))
        if mat is None:
            mat = Material(
                photo_id=pid,
                photo_name=pname,
                short_url=f"https://v.kuaishou.com/{pid}",
                advertiser_id="88001234",
                brand_id=demo_brand.id,
                spu_id=spus[spu_key].id,
                is_packaged=pkg,
                package_count=pkg_cnt,
                photo_tag=["已包装"] if pkg else [],
                rename_status="success" if pkg else "idle",
                metrics_snapshot={
                    "cost_total": cost,
                    "gmv": gmv,
                    "roi": roi,
                    "order_count": orders_cnt,
                    "impressions": imp,
                    "clicks": clk,
                    "ctr": ctr,
                    "cvr": cvr,
                    "cpm": cpm,
                    "play_3s_rate": p3,
                    "play_5s_rate": p5,
                    "play_end_rate": pend,
                },
                metrics_updated_at=now - timedelta(minutes=15 + idx * 5),
                created_by=guest.id,
                created_at=now - timedelta(days=2, hours=idx),
            )
            db.add(mat)
            db.flush()
        demo_materials.append(mat)

    # 8. Demo AutoPackagingRules (2, strictly enabled=False) + Runs (2)
    rule_specs = [
        ("水光精华高ROI自动粗包", spus["demo_serum"].id, demo_groups[0].id, ["水光精华"], {"cost_total": {"min": 500}, "roi": {"min": 3.5}}, 3, 6),
        ("粉底液爆量素材自动包装", spus["demo_foundation"].id, demo_groups[1].id, ["粉底液"], {"order_count": {"min": 10}}, 2, 4),
    ]
    demo_rules: list[AutoPackagingRule] = []
    for idx, (r_name, spu_id, grp_id, kws, mf, matched_n, ord_n) in enumerate(rule_specs):
        rule = db.scalar(
            select(AutoPackagingRule).where(
                AutoPackagingRule.brand_id == demo_brand.id,
                AutoPackagingRule.name == r_name,
            )
        )
        if rule is None:
            rule = AutoPackagingRule(
                name=r_name,
                brand_id=demo_brand.id,
                spu_id=spu_id,
                oauth_account_ids=[],
                include_keywords=kws,
                exclude_keywords=["测试"],
                date_mode="recent_days",
                recent_days=7,
                metric_date_mode="recent_7d",
                metric_filters=mf,
                metric_sort_by="cost_desc",
                modes_config=[
                    {"packaging_kind": "like", "yunyeka_goods_id": 15, "order_num": 60, "goods_display_name": "快手点赞"},
                    {"packaging_kind": "text_comment", "yunyeka_goods_id": 77, "group_allocations": [{"group_id": grp_id, "count": 10}], "goods_display_name": "快手评论"},
                ],
                auto_reply_enabled=True,
                enabled=False,
                interval_minutes=30,
                last_run_at=now - timedelta(hours=idx + 1),
                last_run_status="success",
                created_by=guest.id,
            )
            db.add(rule)
            db.flush()
            db.add(
                AutoPackagingRun(
                    rule_id=rule.id,
                    trigger_type="manual",
                    status="success",
                    scanned_count=42 + idx * 15,
                    skipped_packaged_count=12,
                    matched_count=matched_n,
                    created_order_count=ord_n,
                    failed_order_count=0,
                    estimated_cost=Decimal("24.60"),
                    balance_snapshot=Decimal("1288.00"),
                    started_at=now - timedelta(hours=idx + 1, minutes=2),
                    finished_at=now - timedelta(hours=idx + 1),
                    details=[
                        {
                            "photo_id": demo_materials[idx * 2].photo_id,
                            "photo_name": demo_materials[idx * 2].photo_name,
                            "status": "success",
                            "created_orders": 2,
                            "failed_orders": 0,
                        }
                    ],
                )
            )
        demo_rules.append(rule)

    # 9. Demo PackagingOrders (10 orders across 5 packaged materials) + CommentReplyTasks
    for m_idx in range(5):
        mat = demo_materials[m_idx]
        grp = demo_groups[0] if mat.spu_id == spus["demo_serum"].id else demo_groups[1]
        rule_id = demo_rules[0].id if m_idx < 3 else None
        c_items = demo_items_by_group[grp.id][:5]

        like_sn = f"demo_pkg_like_{m_idx + 1:03d}"
        if db.scalar(select(PackagingOrder).where(PackagingOrder.customer_sn == like_sn)) is None:
            db.add(
                PackagingOrder(
                    material_id=mat.id,
                    photo_id=mat.photo_id,
                    short_url_snapshot=mat.short_url or "",
                    package_type="crude",
                    packaging_kind="like",
                    goods_display_name="快手点赞",
                    comment_count=0,
                    selected_comment_ids=[],
                    comments_snapshot=[],
                    customer_sn=like_sn,
                    yunyeka_order_id=f"ddh_demo_like_{m_idx + 1:03d}",
                    order_start_num=2 + m_idx,
                    order_end_num=62 + m_idx,
                    order_num=60,
                    order_price=Decimal("3.000000"),
                    status="completed",
                    brand_id=demo_brand.id,
                    auto_rule_id=rule_id,
                    auto_reply_enabled=False,
                    created_by=guest.id,
                    created_at=now - timedelta(hours=4 - m_idx * 0.5),
                    completed_at=now - timedelta(hours=3 - m_idx * 0.5),
                )
            )

        cmt_sn = f"demo_pkg_cmt_{m_idx + 1:03d}"
        if db.scalar(select(PackagingOrder).where(PackagingOrder.customer_sn == cmt_sn)) is None:
            snap = [
                {
                    "id": ci.id,
                    "group_id": grp.id,
                    "group_name": grp.name,
                    "content": ci.content,
                    "reply_content": ci.reply_content,
                    "image_path": None,
                }
                for ci in c_items
            ]
            ord_cmt = PackagingOrder(
                material_id=mat.id,
                photo_id=mat.photo_id,
                short_url_snapshot=mat.short_url or "",
                package_type="crude",
                packaging_kind="text_comment",
                goods_display_name="快手评论",
                group_allocations=[{"group_id": grp.id, "group_name": grp.name, "count": len(c_items)}],
                comment_count=len(c_items),
                selected_comment_ids=[ci.id for ci in c_items],
                comments_snapshot=snap,
                customer_sn=cmt_sn,
                yunyeka_order_id=f"ddh_demo_cmt_{m_idx + 1:03d}",
                order_start_num=0,
                order_end_num=len(c_items),
                order_num=len(c_items),
                order_price=Decimal("4.500000"),
                status="completed",
                brand_id=demo_brand.id,
                auto_rule_id=rule_id,
                auto_reply_enabled=True,
                created_by=guest.id,
                created_at=now - timedelta(hours=4 - m_idx * 0.5),
                completed_at=now - timedelta(hours=3 - m_idx * 0.5),
            )
            db.add(ord_cmt)
            db.flush()

            task = CommentReplyTask(
                order_id=ord_cmt.id,
                material_id=mat.id,
                photo_id=mat.photo_id,
                advertiser_id="88001234",
                brand_id=demo_brand.id,
                status="completed",
                channel_used="openapi",
                total_count=len(c_items),
                replied_count=len(c_items),
                poll_attempts=1,
                last_polled_at=now - timedelta(hours=2),
                completed_at=now - timedelta(hours=2),
            )
            db.add(task)
            db.flush()
            for ci in c_items:
                db.add(
                    CommentReplyItem(
                        task_id=task.id,
                        comment_item_id=ci.id,
                        comment_content=ci.content,
                        reply_content=ci.reply_content or "",
                        status="replied",
                        replied_at=now - timedelta(hours=2),
                    )
                )

    # 10. Demo CreatorAccount + 3 VisibilityLogs
    creator = db.scalar(
        select(CreatorAccount).where(
            CreatorAccount.brand_id == demo_brand.id,
            CreatorAccount.label == "星澜美妆演示创作者",
        )
    )
    if creator is None:
        creator = CreatorAccount(
            label="星澜美妆演示创作者",
            kuaishou_uid="demo_creator_001",
            nickname="星澜美妆官方号",
            encrypted_cookies=encrypt_str("demo_cookie=readonly"),
            status="active",
            brand_id=demo_brand.id,
            created_by=guest.id,
            last_checked_at=now - timedelta(hours=1),
        )
        db.add(creator)
        db.flush()

    existing_vlogs = db.query(VisibilityLog).filter(VisibilityLog.brand_id == demo_brand.id).count()
    if existing_vlogs == 0:
        for idx, mat in enumerate(demo_materials[:3]):
            db.add(
                VisibilityLog(
                    creator_account_id=creator.id,
                    material_id=mat.id,
                    photo_id=mat.photo_id,
                    action="hide_video",
                    result_status="success",
                    error_message=None,
                    operator_id=guest.id,
                    brand_id=demo_brand.id,
                    created_by=guest.id,
                    created_at=now - timedelta(days=idx + 1),
                )
            )

    db.commit()
    return {
        "brand_id": demo_brand.id,
        "brand_code": demo_brand.code,
        "guest_username": guest.username,
        "guest_id": guest.id,
        "rooms": len(demo_rooms),
        "materials": len(demo_materials),
        "rules": len(demo_rules),
        "orders": 10,
    }
