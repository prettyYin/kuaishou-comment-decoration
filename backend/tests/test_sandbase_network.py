from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.system import SystemConfig
from app.services import sandbase as sandbase_svc


def test_sandbase_network_priority_and_proxy_encryption(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Default
    monkeypatch.setattr(settings, "SANDBASE_BASE_URL", "https://api.sandbase.ai")
    monkeypatch.setattr(settings, "SANDBASE_PROXY_URL", "")
    cfg = sandbase_svc.get_sandbase_network_config(db_session)
    assert cfg["base_url"] == "https://api.sandbase.ai"
    assert cfg["base_url_source"] == "default"
    assert cfg["has_proxy"] is False
    assert cfg["effective_mode"] == "direct"

    # 2. ENV fallback
    monkeypatch.setattr(settings, "SANDBASE_BASE_URL", "https://env-relay.example.com/")
    monkeypatch.setattr(settings, "SANDBASE_PROXY_URL", "http://alice:s3cr3t@1.2.3.4:8080")
    cfg = sandbase_svc.get_sandbase_network_config(db_session)
    assert cfg["base_url"] == "https://env-relay.example.com"
    assert cfg["base_url_source"] == "env"
    assert cfg["proxy_url"] == "http://alice:s3cr3t@1.2.3.4:8080"
    assert cfg["proxy_url_masked"] == "http://alice:****@1.2.3.4:8080"
    assert cfg["proxy_source"] == "env"
    assert cfg["effective_mode"] == "relay_and_proxy"

    # 3. DB overrides ENV and encrypts proxy
    saved = sandbase_svc.save_sandbase_network_config(
        db_session,
        base_url="https://db-relay.example.com/",
        proxy_url="socks5://bob:topsecret@5.6.7.8:1080",
    )
    assert saved["base_url"] == "https://db-relay.example.com"
    assert saved["base_url_source"] == "db"
    assert saved["proxy_url_masked"] == "socks5://bob:****@5.6.7.8:1080"
    assert saved["proxy_source"] == "db"

    raw_row = db_session.scalars(
        select(SystemConfig).where(SystemConfig.key == sandbase_svc.SANDBASE_PROXY_URL_CONFIG_KEY)
    ).first()
    assert raw_row is not None
    assert "topsecret" not in str(raw_row.value)

    # 4. Clear proxy & reset base_url falls back to ENV
    cleared = sandbase_svc.save_sandbase_network_config(
        db_session,
        base_url="",
        clear_proxy=True,
    )
    assert cleared["base_url"] == "https://env-relay.example.com"
    assert cleared["base_url_source"] == "env"
    assert cleared["proxy_url"] == "http://alice:s3cr3t@1.2.3.4:8080"


def test_sandbase_endpoint_rewrite_and_client_calls(db_session: Session) -> None:
    assert (
        sandbase_svc.build_sandbase_endpoint(
            sandbase_svc.SANDBASE_SHORT_URL_PATH,
            "https://relay.example.com/",
        )
        == "https://relay.example.com/v1/api/kuaishou/web/generate-share-short-url"
    )

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={"shortUrl": "https://v.kuaishou.com/relayOk1", "shareMessage": "ok"},
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        short_url, _ = sandbase_svc.fetch_short_url_with_keys(
            "5201234567890",
            ["sb-test-key"],
            base_url="https://relay.example.com",
            http_client=mock_client,
        )
        assert short_url == "https://v.kuaishou.com/relayOk1"
        assert seen_urls[-1] == "https://relay.example.com/v1/api/kuaishou/web/generate-share-short-url"
    finally:
        mock_client.close()


def test_sandbase_network_api_and_test_endpoint(
    client: TestClient,
    super_admin_headers: dict[str, str],
    viewer_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Viewer cannot update SandBase network
    r_forbidden = client.put(
        "/api/v1/system/sandbase/network",
        headers=viewer_headers,
        json={"base_url": "https://relay.example.com"},
    )
    assert r_forbidden.status_code == 403

    # Save relay + proxy via API
    r_put = client.put(
        "/api/v1/system/sandbase/network",
        headers=super_admin_headers,
        json={
            "base_url": "https://relay.example.com/",
            "proxy_url": "http://u1:p1@9.9.9.9:3128",
        },
    )
    assert r_put.status_code == 200
    body = r_put.json()
    assert body["base_url"] == "https://relay.example.com"
    assert body["proxy_url_masked"] == "http://u1:****@9.9.9.9:3128"
    assert body["has_proxy"] is True
    assert "p1" not in json.dumps(body)

    # GET /configs must never expose encrypted proxy config
    r_cfgs = client.get("/api/v1/system/configs", headers=super_admin_headers)
    assert r_cfgs.status_code == 200
    assert all(c["key"] != sandbase_svc.SANDBASE_PROXY_URL_CONFIG_KEY for c in r_cfgs.json())

    # Test connectivity endpoint: 1) reachable (401 without key -> ok=True)
    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "Missing API key"})

    monkeypatch.setattr(
        sandbase_svc,
        "create_sandbase_http_client",
        lambda proxy_url=None, timeout=15.0: httpx.Client(transport=httpx.MockTransport(ok_handler)),
    )
    r_test_ok = client.post(
        "/api/v1/system/sandbase/network/test",
        headers=super_admin_headers,
        json={"base_url": "https://draft-relay.example.com"},
    )
    assert r_test_ok.status_code == 200
    t_ok = r_test_ok.json()
    assert t_ok["ok"] is True
    assert t_ok["reachable"] is True
    assert t_ok["effective_base_url"] == "https://draft-relay.example.com"

    # Test connectivity endpoint: 2) region blocked (403 geo/country restriction -> ok=False)
    def geo_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "This service is not supported in your region"})

    monkeypatch.setattr(
        sandbase_svc,
        "create_sandbase_http_client",
        lambda proxy_url=None, timeout=15.0: httpx.Client(transport=httpx.MockTransport(geo_handler)),
    )
    r_test_geo = client.post(
        "/api/v1/system/sandbase/network/test",
        headers=super_admin_headers,
        json={},
    )
    assert r_test_geo.status_code == 200
    t_geo = r_test_geo.json()
    assert t_geo["ok"] is False
    assert t_geo["reachable"] is False
    assert "地区限制" in t_geo["message"]


def test_sandbase_agency_yaml_import_select_node_and_geoip(
    client: TestClient,
    super_admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    # Auto-prepend http:// for bare host:port
    assert sandbase_svc.validate_sandbase_proxy_url("127.0.0.1:7890") == "http://127.0.0.1:7890"

    # Import agency.yaml into isolated tmp_path
    agency_path = tmp_path / "agency.yaml"
    monkeypatch.setattr(sandbase_svc, "AGENCY_YAML_PATH", agency_path)

    sample_yaml = """
mixed-port: 7897
external-controller: 127.0.0.1:9097
proxies:
  - name: "新加坡-01"
    type: vless
    server: sg.example.com
    port: 443
    uuid: secret-uuid
  - name: "香港-02"
    type: trojan
    server: hk.example.com
    port: 443
    password: secret-password
proxy-groups:
  - name: "节点选择"
    type: select
    proxies:
      - "新加坡-01"
      - "香港-02"
""".encode("utf-8")

    # Mock live Clash controller check as offline during import
    monkeypatch.setattr(
        sandbase_svc,
        "_query_live_clash_proxies",
        lambda controller_url, secret, http_client=None: (False, [], []),
    )

    r_imp = client.post(
        "/api/v1/system/sandbase/network/import-agency",
        headers=super_admin_headers,
        files={"file": ("agency.yaml", sample_yaml, "application/x-yaml")},
    )
    assert r_imp.status_code == 200
    imp_data = r_imp.json()
    assert imp_data["ok"] is True
    assert agency_path.exists()
    assert imp_data["proxy_url_masked"] == "http://127.0.0.1:7897"
    assert imp_data["controller_url"] == "http://127.0.0.1:9097"
    assert len(imp_data["groups"]) == 1
    assert imp_data["groups"][0]["name"] == "节点选择"
    assert len(imp_data["nodes"]) == 2
    assert "secret-uuid" not in json.dumps(imp_data)
    assert "secret-password" not in json.dumps(imp_data)

    # Mock live Clash controller switch node
    switched_calls: list[tuple[str, str]] = []

    def clash_handler(request: httpx.Request) -> httpx.Response:
        switched_calls.append((request.method, str(request.url)))
        return httpx.Response(204)

    orig_httpx_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: orig_httpx_client(transport=httpx.MockTransport(clash_handler)),
    )
    r_sel = client.put(
        "/api/v1/system/sandbase/network/select-node",
        headers=super_admin_headers,
        json={"group_name": "节点选择", "node_name": "香港-02"},
    )
    monkeypatch.setattr(httpx, "Client", orig_httpx_client)
    assert r_sel.status_code == 200
    sel_data = r_sel.json()
    assert sel_data["ok"] is True
    assert sel_data["switched_live"] is True
    assert len(switched_calls) == 1

    # Mock GeoIP + SandBase test response
    def geo_and_sb_handler(request: httpx.Request) -> httpx.Response:
        if "ip-api.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "country": "新加坡",
                    "countryCode": "SG",
                    "regionName": "Singapore",
                    "city": "Singapore",
                    "query": "103.1.2.3",
                },
            )
        return httpx.Response(200, json={"shortUrl": "https://v.kuaishou.com/ok"})

    monkeypatch.setattr(
        sandbase_svc,
        "create_sandbase_http_client",
        lambda proxy_url=None, timeout=15.0: httpx.Client(
            transport=httpx.MockTransport(geo_and_sb_handler)
        ),
    )
    r_test = client.post(
        "/api/v1/system/sandbase/network/test",
        headers=super_admin_headers,
        json={},
    )
    assert r_test.status_code == 200
    t_data = r_test.json()
    assert t_data["ok"] is True
    assert t_data["exit_ip"] == "103.1.2.3"
    assert "新加坡" in (t_data["exit_location"] or "")
    assert t_data["is_mainland_cn"] is False


def test_sandbase_pool_item_zero_cost_probe_and_429_backoff(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.credential_pool import create_pool_item, test_pool_item

    monkeypatch.setattr(sandbase_svc, "_RATE_LIMIT_BACKOFF_SECONDS", (0.0, 0.0, 0.0))

    item = create_pool_item(
        db_session,
        provider="sandbase",
        label="probe-key",
        payload={"api_key": "sk-probe-valid-key-001"},
    )

    seen_probe_paths: list[tuple[str, str]] = []

    def _mock_probe_client(status_code: int, body: dict) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            seen_probe_paths.append((request.method, request.url.path))
            return httpx.Response(status_code, json=body)

        return httpx.Client(transport=httpx.MockTransport(handler))

    # 1. 402 -> exhausted (not active!)
    with _mock_probe_client(402, {"error": "API key spending limit exceeded"}) as c402:
        res_402 = test_pool_item(db_session, item, http_client=c402)
    assert res_402.status == "exhausted"
    assert "402" in (res_402.last_error or "")
    assert seen_probe_paths[-1] == ("GET", "/v1/models")

    # 2. 401 -> error
    with _mock_probe_client(401, {"error": "invalid API key"}) as c401:
        res_401 = test_pool_item(db_session, item, http_client=c401)
    assert res_401.status == "error"
    assert "401" in (res_401.last_error or "")

    # 3. 200 -> active & clears error
    with _mock_probe_client(200, {"data": [{"id": "m1"}]}) as c200:
        res_200 = test_pool_item(db_session, item, http_client=c200)
    assert res_200.status == "active"
    assert res_200.last_error is None

    # 4. 429 on probe -> retries once and recovers without marking exhausted
    probe_attempts = {"count": 0}

    def retry_probe_handler(request: httpx.Request) -> httpx.Response:
        probe_attempts["count"] += 1
        if probe_attempts["count"] == 1:
            return httpx.Response(429, json={"error": "organization concurrency limit exceeded"})
        return httpx.Response(200, json={"data": []})

    with httpx.Client(transport=httpx.MockTransport(retry_probe_handler)) as c_retry:
        res_retry = test_pool_item(db_session, item, http_client=c_retry)
    assert probe_attempts["count"] == 2
    assert res_retry.status == "active"
    assert res_retry.last_error is None

    # 5. fetch_short_url_with_keys & _post_sandbase_with_failover: 429 retries and never marks exhausted
    short_attempts = {"count": 0}

    def short_429_handler(request: httpx.Request) -> httpx.Response:
        short_attempts["count"] += 1
        if short_attempts["count"] <= 2:
            return httpx.Response(429, json={"error": "organization concurrency limit exceeded"})
        return httpx.Response(200, json={"shortUrl": "https://v.kuaishou.com/retriedOk"})

    failed_keys: dict[str, tuple[str, str]] = {}
    succeeded_keys: set[str] = set()
    with httpx.Client(transport=httpx.MockTransport(short_429_handler)) as c_short:
        url, _ = sandbase_svc.fetch_short_url_with_keys(
            "5208131712135834510",
            ["sk-probe-valid-key-001"],
            http_client=c_short,
            failed_keys=failed_keys,
            succeeded_keys=succeeded_keys,
        )
    assert url == "https://v.kuaishou.com/retriedOk"
    assert short_attempts["count"] == 3
    assert failed_keys == {}
    assert "sk-probe-valid-key-001" in succeeded_keys

    # Also verify _post_sandbase_with_failover keeps key active even if all 429 retries exhaust
    def always_429_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "organization concurrency limit exceeded"})

    with httpx.Client(transport=httpx.MockTransport(always_429_handler)) as c_always:
        with pytest.raises(ValueError, match="并发限流"):
            sandbase_svc._post_sandbase_with_failover(
                db_session,
                sandbase_svc.SANDBASE_SHORT_URL_ENDPOINT,
                {"photo_id": "5208131712135834510"},
                http_client=c_always,
            )
    db_session.refresh(item)
    assert item.status == "active"
