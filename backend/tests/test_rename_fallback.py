from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth import User
from app.models.packaging import Material
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.kuaishou_rename import (
    PACKAGED_TAG,
    _has_packaged_tag,
    rename_material_with_fallback,
    resolve_advertiser_id,
    tag_material_with_fallback,
)


def test_has_packaged_tag_idempotent() -> None:
    assert _has_packaged_tag(["已包装"]) is True
    assert _has_packaged_tag(["  已包装  ", "美妆"]) is True
    assert _has_packaged_tag(["美妆", "未包装"]) is False
    assert _has_packaged_tag([]) is False
    assert _has_packaged_tag(None) is False


def test_resolve_advertiser_id_fallback(db_session: Session) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 123, "secret": "s", "access_token": "t"},
        meta={"advertiser_id": "556677"},
    )
    mat_without_adv = Material(photo_id="p_no_adv", advertiser_id=None, created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")))
    assert resolve_advertiser_id(db_session, mat_without_adv) == "556677"

    mat_with_adv = Material(photo_id="p_with_adv", advertiser_id="9988", created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")))
    assert resolve_advertiser_id(db_session, mat_with_adv) == "9988"


def test_rename_two_tier_tag_fallback_idempotency_and_manual_retry(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={
            "app_id": 123,
            "secret": "sec",
            "access_token": "tok_rename_1",
            "advertiser_id": "778899",
        },
        meta={"advertiser_id": "778899"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_dsp_web",
        payload={"cookie": "dsp_sid=web_cookie_secret_99"},
    )

    mat1 = Material(
        photo_id="p_tier1",
        photo_name="素材一",
        photo_tag=["原标签"],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat2 = Material(
        photo_id="p_tier2",
        photo_name="素材二",
        photo_tag=["普通"],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat3 = Material(
        photo_id="p_idempotent",
        photo_name="素材三",
        photo_tag=["已包装"],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat4 = Material(
        photo_id="p_fail",
        photo_name="素材四",
        photo_tag=[],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([mat1, mat2, mat3, mat4])
    db_session.commit()

    # Case 1: Tier 1 official DSP photo_tag=['已包装'] (NO photo_name sent or mutated)
    def tier1_handler(request: httpx.Request) -> httpx.Response:
        assert "v1/file/ad/video/update" in str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        assert body == {
            "advertiser_id": 778899,
            "photo_ids": ["p_tier1"],
            "photo_tag": [PACKAGED_TAG],
        }
        assert "photo_name" not in body
        return httpx.Response(200, json={"code": 0, "message": "OK"})

    with httpx.Client(transport=httpx.MockTransport(tier1_handler)) as hc:
        ok1, m1 = tag_material_with_fallback(db_session, mat1, http_client=hc)
    assert ok1 is True
    assert m1.rename_status == "success"
    assert m1.rename_tier_used == "tier1_photo_tag"
    assert m1.photo_tag == [PACKAGED_TAG]
    assert m1.photo_name == "素材一"

    # Case 2: Tier 1 fails -> Tier 2 kuaishou_dsp_web Cookie fallback succeeds
    def tier2_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "v1/file/ad/video/update" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert "photo_name" not in body
            assert body["photo_tag"] == [PACKAGED_TAG]
            return httpx.Response(200, json={"code": 50001, "message": "DSP API blocked"})
        if "creative/photo/updateTag" in url:
            assert request.headers.get("Cookie") == "dsp_sid=web_cookie_secret_99"
            body = json.loads(request.content.decode("utf-8"))
            assert body["photoId"] == "p_tier2"
            assert body["photoTag"] == [PACKAGED_TAG]
            assert "photoName" not in body
            return httpx.Response(200, json={"result": 1, "success": True})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(tier2_handler)) as hc:
        ok2, m2 = rename_material_with_fallback(db_session, mat2, http_client=hc)
    assert ok2 is True
    assert m2.rename_status == "success"
    assert m2.rename_tier_used == "tier2_web_cookie"
    assert m2.photo_tag == [PACKAGED_TAG]
    assert m2.photo_name == "素材二"

    # Case 3: Idempotent skip when '已包装' already present -> zero DSP/Web API calls
    called_urls: list[str] = []

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        raise AssertionError(f"Should not call external API on idempotent skip: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as hc:
        ok3, m3 = tag_material_with_fallback(db_session, mat3, http_client=hc)
    assert ok3 is True
    assert called_urls == []
    assert m3.rename_status == "success"
    assert m3.rename_tier_used == "tier1_photo_tag"
    assert m3.photo_name == "素材三"

    # Case 4: Both tiers fail -> rename_status="failed", then manual retry via API succeeds!
    def all_fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 999, "message": "temporary error"})

    with httpx.Client(transport=httpx.MockTransport(all_fail_handler)) as hc:
        ok4, m4 = tag_material_with_fallback(db_session, mat4, http_client=hc)
    assert ok4 is False
    assert m4.rename_status == "failed"
    assert m4.rename_error

    # Now fix Tier 1 and call manual retry API
    orig_client = httpx.Client

    def mocked_retry_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"code": 0, "message": "OK"})
        )
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_retry_client)

    retry_resp = client.post(
        f"/api/v1/materials/{mat4.photo_id}/rename",
        headers=operator_headers,
    )
    assert retry_resp.status_code == 200
    body = retry_resp.json()
    assert body["success"] is True
    assert body["rename_status"] == "success"
    assert body["rename_tier_used"] == "tier1_photo_tag"
    assert body["material"]["photo_tag"] == [PACKAGED_TAG]
    assert body["material"]["photo_name"] == "素材四"
