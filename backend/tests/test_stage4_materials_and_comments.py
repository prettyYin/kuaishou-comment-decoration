from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_json, encrypt_str
from app.models.auth import Brand, BrandSpu
from app.models.packaging import CommentGroup, CommentItem, Material, PackagingOrder
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.kuaishou_rename import fetch_photo_metadata
from app.services.sandbase import extract_caption_from_share_text, generate_share_short_url


def test_sandbase_dual_format_and_caption_extraction(db_session: Session) -> None:
    save_encrypted_credential(db_session, provider="sandbase", payload={"api_key": "sk-test"})

    seen_calls: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        seen_calls.append((str(request.url), body))
        if str(request.url).endswith("/web/generate-share-short-url"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "share": {
                            "shareObject": {
                                "shortLink": "https://v.kuaishou.com/NUM123",
                                "shareMessage": "https://v.kuaishou.com/NUM123 显瘦小蛮腰实测分享 该作品在快手被播放过10万次",
                            }
                        }
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "data": {
                    "share": {
                        "shareObject": {
                            "shortLink": "https://v.kuaishou.com/APP3X",
                            "shareMessage": "https://v.kuaishou.com/APP3X 3X作品测试文案 点击链接，打开【快手】直接观看！",
                        }
                    }
                }
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    url_num, text_num = generate_share_short_url(
        db_session, "5255700980991658289", http_client=client
    )
    assert url_num == "https://v.kuaishou.com/NUM123"
    assert extract_caption_from_share_text(text_num) == "显瘦小蛮腰实测分享"

    url_3x, text_3x = generate_share_short_url(
        db_session, "3xg5wjqdtekbb3u", http_client=client
    )
    assert url_3x == "https://v.kuaishou.com/APP3X"
    assert extract_caption_from_share_text(text_3x) == "3X作品测试文案"

    assert seen_calls[0][0].endswith("/web/generate-share-short-url")
    assert seen_calls[0][1] == {"photo_id": "5255700980991658289"}
    assert seen_calls[1][0].endswith("/app/generate-share-link")
    assert seen_calls[1][1] == {"shareObjectId": "3xg5wjqdtekbb3u"}


def test_esp_fetch_photo_metadata_multi_account_and_singular_fallback(
    db_session: Session,
) -> None:
    brand = db_session.query(Brand).filter(Brand.code == "CENSTO").first()
    assert brand is not None

    acc1 = KuaishouOAuthAccount(
        brand_id=brand.id,
        account_name="账户A",
        encrypted_access_token=encrypt_str("tok_a"),
        encrypted_refresh_token=encrypt_str("ref_a"),
        advertiser_ids=["1001"],
        primary_advertiser_id="1001",
        advertiser_profiles={"1001": {"advertiser_name": "广告主A"}},
        status="valid",
    )
    acc2 = KuaishouOAuthAccount(
        brand_id=brand.id,
        account_name="账户B",
        encrypted_access_token=encrypt_str("tok_b"),
        encrypted_refresh_token=encrypt_str("ref_b"),
        advertiser_ids=["2002"],
        primary_advertiser_id="2002",
        advertiser_profiles={"2002": {"advertiser_name": "广告主B"}},
        status="valid",
    )
    db_session.add_all([acc1, acc2])
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        adv = str(body.get("advertiser_id"))
        if adv == "1001" and "photo_id_list" in body:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "photo_list": [
                            {
                                "photo_id": "5001",
                                "photo_name": "近期视频A",
                                "photo_tag": [],
                            }
                        ]
                    },
                },
            )
        if adv == "2002" and body.get("photo_id") == "5002":
            assert "start_time" not in body
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "photo_list": [
                            {
                                "photo_id": "5002",
                                "photo_name": "历史老视频B",
                                "photo_tag": ["已包装"],
                            }
                        ]
                    },
                },
            )
        return httpx.Response(200, json={"code": 0, "data": {"photo_list": []}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    meta = fetch_photo_metadata(
        db_session,
        ["5001", "5002"],
        brand_id=brand.id,
        http_client=client,
    )
    assert meta["5001"]["photo_name"] == "近期视频A"
    assert meta["5001"]["advertiser_id"] == "1001"
    assert meta["5002"]["photo_name"] == "历史老视频B"
    assert meta["5002"]["photo_tag"] == ["已包装"]
    assert meta["5002"]["advertiser_id"] == "2002"


def test_materials_esp_endpoints_and_batch_ops_with_order_guard(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch,
) -> None:
    brand = db_session.query(Brand).filter(Brand.code == "CENSTO").first()
    assert brand is not None
    spu = BrandSpu(brand_id=brand.id, name="测试商品X")
    db_session.add(spu)
    db_session.flush()

    acc = KuaishouOAuthAccount(
        brand_id=brand.id,
        account_name="主账户",
        encrypted_access_token=encrypt_str("tok_main"),
        encrypted_refresh_token=encrypt_str("ref_main"),
        advertiser_ids=["33887073"],
        primary_advertiser_id="33887073",
        advertiser_profiles={"33887073": {"advertiser_name": "三资堂直客"}},
        status="valid",
    )
    m1 = Material(photo_id="9001", photo_name="无订单素材", brand_id=brand.id, package_count=0)
    m2 = Material(photo_id="9002", photo_name="有订单素材", brand_id=brand.id, package_count=1)
    db_session.add_all([acc, m1, m2])
    db_session.flush()
    order = PackagingOrder(
        material_id=m2.id,
        photo_id=m2.photo_id,
        short_url_snapshot="https://v.kuaishou.com/OLD",
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[],
        comments_snapshot=[],
        customer_sn="pkg_test_guard_1",
        order_num=1,
        status="completed",
        brand_id=brand.id,
    )
    db_session.add(order)
    db_session.commit()

    # 1. esp-advertisers
    r_adv = client.get(
        f"/api/v1/materials/esp-advertisers?brand_id={brand.id}",
        headers=super_admin_headers,
    )
    assert r_adv.status_code == 200
    adv_list = r_adv.json()
    assert len(adv_list) >= 1
    assert adv_list[0]["advertiser_id"] == "33887073"
    assert adv_list[0]["advertiser_name"] == "三资堂直客"

    # 2. batch-meta
    r_meta = client.patch(
        "/api/v1/materials/batch-meta",
        json={"photo_ids": ["9001", "9002"], "brand_id": brand.id, "spu_id": spu.id},
        headers=super_admin_headers,
    )
    assert r_meta.status_code == 200
    assert all(item["spu_id"] == spu.id for item in r_meta.json())

    # 3. batch-refresh-short-url
    monkeypatch.setattr(
        "app.services.packaging.generate_share_short_url",
        lambda db, pid, http_client=None: (f"https://v.kuaishou.com/{pid}", f"文案 {pid}"),
    )
    r_ref = client.post(
        "/api/v1/materials/batch-refresh-short-url",
        json={"photo_ids": ["9001", "9002"]},
        headers=super_admin_headers,
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["refreshed_count"] == 2

    # 4. delete guard 409 when orders exist
    r_del_409 = client.delete(
        "/api/v1/materials/9002",
        headers=super_admin_headers,
    )
    assert r_del_409.status_code == 409

    # 5. batch-delete guard 409 then force confirm
    r_bdel_409 = client.post(
        "/api/v1/materials/batch-delete",
        json={"photo_ids": ["9001", "9002"], "confirm_with_orders": False},
        headers=super_admin_headers,
    )
    assert r_bdel_409.status_code == 409

    r_bdel_ok = client.post(
        "/api/v1/materials/batch-delete",
        json={"photo_ids": ["9001", "9002"], "confirm_with_orders": True},
        headers=super_admin_headers,
    )
    assert r_bdel_ok.status_code == 200
    assert r_bdel_ok.json()["deleted_count"] == 2


def test_comments_batch_import_dedupe_search_edit_and_batch_ops(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand = db_session.query(Brand).filter(Brand.code == "CENSTO").first()
    assert brand is not None
    group = CommentGroup(name="Stage4去重测试分组", package_type="crude", brand_id=brand.id)
    db_session.add(group)
    db_session.commit()
    db_session.refresh(group)

    # First import with numbering + intra-batch duplicate
    r1 = client.post(
        "/api/v1/comments/items/batch-import",
        json={
            "group_id": group.id,
            "package_type": "crude",
            "contents": ["1. 很好用很服帖", "2、无限回购", "1) 很好用很服帖"],
        },
        headers=super_admin_headers,
    )
    assert r1.status_code == 201
    assert r1.json()["imported_count"] == 2
    assert r1.json()["skipped_duplicate_count"] == 1

    # Second import against existing DB item
    r2 = client.post(
        "/api/v1/comments/items/batch-import",
        json={
            "group_id": group.id,
            "package_type": "crude",
            "contents": ["无限回购", "3] 推荐购买"],
        },
        headers=super_admin_headers,
    )
    assert r2.status_code == 201
    assert r2.json()["imported_count"] == 1
    assert r2.json()["skipped_duplicate_count"] == 1

    # Search
    r_search = client.get(
        f"/api/v1/comments/items?group_id={group.id}&search=回购",
        headers=super_admin_headers,
    )
    assert r_search.status_code == 200
    assert r_search.json()["total"] == 1
    target_id = r_search.json()["items"][0]["id"]

    # Edit single item
    r_patch = client.patch(
        f"/api/v1/comments/items/{target_id}",
        json={"content": "无限回购真不错", "is_active": False},
        headers=super_admin_headers,
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["content"] == "无限回购真不错"
    assert r_patch.json()["is_active"] is False

    # Filter is_active=false
    r_inactive = client.get(
        f"/api/v1/comments/items?group_id={group.id}&is_active=false",
        headers=super_admin_headers,
    )
    assert r_inactive.status_code == 200
    assert r_inactive.json()["total"] == 1

    # Batch status enable
    r_bstatus = client.post(
        "/api/v1/comments/items/batch-status",
        json={"item_ids": [target_id], "is_active": True},
        headers=super_admin_headers,
    )
    assert r_bstatus.status_code == 200

    # Batch delete
    r_bdel = client.post(
        "/api/v1/comments/items/batch-delete",
        json={"item_ids": [target_id]},
        headers=super_admin_headers,
    )
    assert r_bdel.status_code == 200

    # Remaining count == 2
    r_rem = client.get(
        f"/api/v1/comments/items?group_id={group.id}",
        headers=super_admin_headers,
    )
    assert r_rem.status_code == 200
    assert r_rem.json()["total"] == 2


def test_sandbase_transient_400_retry_and_no_key_poisoning(db_session: Session) -> None:
    pool_item = CredentialPoolItem(
        provider="sandbase",
        label="SandBase主力",
        encrypted_payload=encrypt_json({"api_key": "sk-good-key"}),
        is_active=True,
        status="active",
        sort_order=0,
    )
    db_session.add(pool_item)
    db_session.commit()
    db_session.refresh(pool_item)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(400, json={"error": "temporary bad request"})
        return httpx.Response(
            200,
            json={
                "outputs": [
                    {
                        "data": {
                            "share": {
                                "shareObject": {
                                    "shortLink": "https://v.kuaishou.com/RETRYOK",
                                    "shareMessage": "https://v.kuaishou.com/RETRYOK 重试成功",
                                }
                            }
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    url, _ = generate_share_short_url(db_session, "5210102037620120644", http_client=client)
    assert url == "https://v.kuaishou.com/RETRYOK"
    assert calls == 2
    db_session.refresh(pool_item)
    assert pool_item.status == "active"


def test_materials_oauth_accounts_preview_lookup_and_date_range(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch,
) -> None:
    brand = db_session.query(Brand).filter(Brand.code == "CENSTO").first()
    assert brand is not None
    acc = KuaishouOAuthAccount(
        brand_id=brand.id,
        account_name="小蛮腰测试户",
        encrypted_access_token=encrypt_str("tok_xmy"),
        encrypted_refresh_token=encrypt_str("ref_xmy"),
        advertiser_ids=["33887073", "90973547"],
        primary_advertiser_id="33887073",
        status="valid",
    )
    db_session.add(acc)
    db_session.commit()
    db_session.refresh(acc)

    # 1. GET /materials/oauth-accounts
    r_accs = client.get(
        f"/api/v1/materials/oauth-accounts?brand_id={brand.id}",
        headers=super_admin_headers,
    )
    assert r_accs.status_code == 200
    assert any(a["id"] == acc.id and a["account_name"] == "小蛮腰测试户" for a in r_accs.json())

    # 2. POST /materials/preview-lookup (no DB insert, no SandBase call)
    seen_esp_advs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode("utf-8"))
        seen_esp_advs.append(str(body.get("advertiser_id")))
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "page_info": {"total_count": 1},
                    "photo_list": [
                        {
                            "photo_id": "5210102037620120644",
                            "photo_name": "测试预览视频",
                            "photo_tag": [],
                            "duration": "32",
                            "cover_urls": [{"url": "https://img.example.com/a.jpg"}],
                        }
                    ],
                },
            },
        )

    orig_client = httpx.Client
    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, transport=httpx.MockTransport(handler), **kw),
    )

    r_prev = client.post(
        "/api/v1/materials/preview-lookup",
        json={
            "photo_ids": ["5210102037620120644"],
            "brand_id": brand.id,
            "oauth_account_id": acc.id,
        },
        headers=super_admin_headers,
    )
    assert r_prev.status_code == 200
    prev_data = r_prev.json()
    assert prev_data["total"] == 1
    assert prev_data["items"][0]["found_in_esp"] is True
    assert prev_data["items"][0]["photo_name"] == "测试预览视频"
    assert prev_data["items"][0]["duration"] == "32"
    assert prev_data["items"][0]["already_in_ledger"] is False
    # Single advertiser queried, not both
    assert seen_esp_advs == ["33887073"]
    assert db_session.query(Material).filter(Material.photo_id == "5210102037620120644").first() is None

    # 3. GET /materials/esp-library with oauth_account_id + start_date/end_date
    r_lib = client.get(
        f"/api/v1/materials/esp-library?oauth_account_id={acc.id}&brand_id={brand.id}&start_date=2026-12-01&end_date=2026-12-07",
        headers=super_admin_headers,
    )
    assert r_lib.status_code == 200
    assert r_lib.json()["oauth_account_id"] == acc.id
    assert len(r_lib.json()["items"]) == 1

    # >94 days span rejected cleanly with 400
    r_lib_bad = client.get(
        f"/api/v1/materials/esp-library?oauth_account_id={acc.id}&brand_id={brand.id}&start_date=2026-01-01&end_date=2026-12-07",
        headers=super_admin_headers,
    )
    assert r_lib_bad.status_code == 400


def test_list_brand_oauth_accounts_returns_all_expired_and_universal(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    db_session: Session,
) -> None:
    from app.services.kuaishou_rename import list_brand_oauth_accounts

    brand1 = db_session.query(Brand).filter(Brand.code == "CENSTO").first()
    assert brand1 is not None
    brand2 = Brand(name="造物者测试品牌", code="ZWZ_TEST", is_active=True, sort_order=99)
    db_session.add(brand2)
    db_session.flush()

    acc_b1_valid = KuaishouOAuthAccount(
        brand_id=brand1.id,
        account_name="三资堂有效户1",
        encrypted_access_token=encrypt_str("t1"),
        encrypted_refresh_token=encrypt_str("r1"),
        advertiser_ids=["10001"],
        primary_advertiser_id="10001",
        status="valid",
    )
    acc_b1_expiring = KuaishouOAuthAccount(
        brand_id=brand1.id,
        account_name="三资堂临期户2",
        encrypted_access_token=encrypt_str("t2"),
        encrypted_refresh_token=encrypt_str("r2"),
        advertiser_ids=["10002"],
        primary_advertiser_id="10002",
        status="expiring",
    )
    acc_b1_expired = KuaishouOAuthAccount(
        brand_id=brand1.id,
        account_name="三资堂已过期户3",
        encrypted_access_token=encrypt_str("t3"),
        encrypted_refresh_token=encrypt_str("r3"),
        advertiser_ids=["10003"],
        primary_advertiser_id="10003",
        status="expired",
    )
    acc_b2_valid = KuaishouOAuthAccount(
        brand_id=brand2.id,
        account_name="造物者有效户4",
        encrypted_access_token=encrypt_str("t4"),
        encrypted_refresh_token=encrypt_str("r4"),
        advertiser_ids=["20001"],
        primary_advertiser_id="20001",
        status="valid",
    )
    acc_universal = KuaishouOAuthAccount(
        brand_id=None,
        account_name="通用跨品牌户5",
        encrypted_access_token=encrypt_str("t5"),
        encrypted_refresh_token=encrypt_str("r5"),
        advertiser_ids=["30001"],
        primary_advertiser_id="30001",
        status="valid",
    )
    db_session.add_all(
        [acc_b1_valid, acc_b1_expiring, acc_b1_expired, acc_b2_valid, acc_universal]
    )
    db_session.commit()

    # 1. Super admin with brand_id=None sees ALL 5 accounts ordered by id.asc(), including expired & universal
    r_all = client.get("/api/v1/materials/oauth-accounts", headers=super_admin_headers)
    assert r_all.status_code == 200
    all_rows = r_all.json()
    assert [r["account_name"] for r in all_rows] == [
        "三资堂有效户1",
        "三资堂临期户2",
        "三资堂已过期户3",
        "造物者有效户4",
        "通用跨品牌户5",
    ]
    status_by_name = {r["account_name"]: r["status"] for r in all_rows}
    assert status_by_name["三资堂已过期户3"] == "expired"
    univ_row = next(r for r in all_rows if r["account_name"] == "通用跨品牌户5")
    assert univ_row["brand_id"] is None
    assert univ_row["brand_name"] is None

    # 2. Brand-filtered query returns brand1 accounts (incl. expired) + universal (brand_id=None)
    r_b1 = client.get(
        f"/api/v1/materials/oauth-accounts?brand_id={brand1.id}",
        headers=super_admin_headers,
    )
    assert r_b1.status_code == 200
    assert [r["account_name"] for r in r_b1.json()] == [
        "三资堂有效户1",
        "三资堂临期户2",
        "三资堂已过期户3",
        "通用跨品牌户5",
    ]

    # 3. Multi-brand operator (assigned only to brand1 in conftest) gets brand1 + universal, excluding brand2
    r_op = client.get("/api/v1/materials/oauth-accounts", headers=operator_headers)
    assert r_op.status_code == 200
    assert [r["account_name"] for r in r_op.json()] == [
        "三资堂有效户1",
        "三资堂临期户2",
        "三资堂已过期户3",
        "通用跨品牌户5",
    ]

    # 4. Direct service multi-brand allowed_brand_ids=[brand1.id, brand2.id] & empty []
    multi = list_brand_oauth_accounts(
        db_session, brand_id=None, allowed_brand_ids=[brand1.id, brand2.id]
    )
    assert len(multi) == 5
    assert list_brand_oauth_accounts(db_session, brand_id=None, allowed_brand_ids=[]) == []

