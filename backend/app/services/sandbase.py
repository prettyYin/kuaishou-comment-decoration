from __future__ import annotations

import json
import re
import socket
import threading
import time
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import getproxies

import httpx
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import REPO_ROOT, settings
from app.core.crypto import decrypt_str, encrypt_str
from app.models.base import utcnow_naive
from app.models.system import CredentialPoolItem, SystemConfig
from app.services.credential_pool import (
    decrypt_pool_item_payload,
    get_active_pool_items,
    mark_pool_item_status,
)
from app.services.kuaishou_oauth import get_decrypted_credential

DEFAULT_SANDBASE_BASE_URL = "https://api.sandbase.ai"
SANDBASE_MODELS_PATH = "/v1/models"
SANDBASE_SHORT_URL_PATH = "/v1/api/kuaishou/web/generate-share-short-url"
SANDBASE_APP_SHARE_LINK_PATH = "/v1/api/kuaishou/app/generate-share-link"
SANDBASE_USER_LIVE_INFO_PATH = "/v1/api/kuaishou/app/user-live-info"

_SANDBASE_CONCURRENCY_LIMIT = 2
_SANDBASE_CONCURRENCY_SEMAPHORE = threading.BoundedSemaphore(_SANDBASE_CONCURRENCY_LIMIT)
_RATE_LIMIT_BACKOFF_SECONDS: tuple[float, ...] = (0.8, 1.8, 3.0)

SANDBASE_SHORT_URL_ENDPOINT = (
    f"{DEFAULT_SANDBASE_BASE_URL}{SANDBASE_SHORT_URL_PATH}"
)
SANDBASE_APP_SHARE_LINK_ENDPOINT = (
    f"{DEFAULT_SANDBASE_BASE_URL}{SANDBASE_APP_SHARE_LINK_PATH}"
)
SANDBASE_USER_LIVE_INFO_ENDPOINT = (
    f"{DEFAULT_SANDBASE_BASE_URL}{SANDBASE_USER_LIVE_INFO_PATH}"
)

SANDBASE_BASE_URL_CONFIG_KEY = "sandbase_base_url"
SANDBASE_PROXY_URL_CONFIG_KEY = "sandbase_proxy_url_enc"
SANDBASE_CLASH_CONTROLLER_CONFIG_KEY = "sandbase_clash_controller"
SANDBASE_CLASH_SECRET_CONFIG_KEY = "sandbase_clash_secret_enc"
SANDBASE_CLASH_GROUP_CONFIG_KEY = "sandbase_clash_group"
SANDBASE_CLASH_NODE_CONFIG_KEY = "sandbase_clash_node"
SANDBASE_CLASH_NODES_CACHE_KEY = "sandbase_clash_nodes_json"
SANDBASE_HIDDEN_CONFIG_KEYS = {
    SANDBASE_PROXY_URL_CONFIG_KEY,
    SANDBASE_CLASH_SECRET_CONFIG_KEY,
    SANDBASE_CLASH_NODES_CACHE_KEY,
}

AGENCY_YAML_PATH = REPO_ROOT / "deploy" / "clash" / "agency.yaml"

_REGION_BLOCK_KEYWORDS = (
    "region",
    "country",
    "mainland",
    "china",
    "not supported",
    "geo",
    "location",
    "unavailable in your",
)

SHORT_URL_REGEX = re.compile(r"https?://v\.kuaishou\.com/[^\s\"'<>]+", re.IGNORECASE)
SHARE_BOILERPLATE_REGEX = re.compile(
    r"(?:该作品在快手被播放过.*|点击链接.*|打开【快手】.*|复制此消息.*)$",
    re.IGNORECASE,
)


def normalize_sandbase_base_url(raw: str | None) -> str:
    """Validate and normalize a custom SandBase base URL (empty string -> unset)."""
    if raw is None:
        return ""
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("SandBase 中转基地址必须以 http:// 或 https:// 开头并包含有效域名/IP")
    return cleaned


def validate_sandbase_proxy_url(raw: str | None) -> str:
    """Validate a dedicated SandBase proxy URL (auto-prepend http:// for bare host:port)."""
    if raw is None:
        return ""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https", "socks5", "socks5h") or not parsed.netloc:
        raise ValueError("代理地址格式无效，仅支持 http://、https://、socks5:// 或 host:端口")
    return cleaned


def mask_proxy_url(proxy_url: str | None) -> str | None:
    """Mask password in proxy URL for safe display in API responses and UI."""
    if not proxy_url or not proxy_url.strip():
        return None
    cleaned = proxy_url.strip()
    try:
        parsed = urlsplit(cleaned)
        if parsed.password is not None:
            user = parsed.username or ""
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port_part = f":{parsed.port}" if parsed.port else ""
            netloc = f"{user}:****@{host}{port_part}"
            return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    except Exception:
        pass
    return cleaned


def _resolve_mode_and_label(
    effective_base_url: str,
    effective_proxy_url: str,
) -> tuple[str, str]:
    has_custom_relay = effective_base_url != DEFAULT_SANDBASE_BASE_URL
    has_proxy = bool(effective_proxy_url)
    if has_custom_relay and has_proxy:
        return "relay_and_proxy", "自定义中转域名 + 独立代理"
    if has_custom_relay:
        return "relay", "自定义中转域名"
    if has_proxy:
        return "proxy", "独立代理"
    return "direct", "默认直连"


def _load_clash_cache(raw_json: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not raw_json:
        return [], []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            groups = parsed.get("groups") if isinstance(parsed.get("groups"), list) else []
            nodes = parsed.get("nodes") if isinstance(parsed.get("nodes"), list) else []
            return groups, nodes
    except Exception:
        pass
    return [], []


def get_sandbase_network_config(db: Session | None) -> dict[str, Any]:
    """Resolve SandBase egress config with priority: DB > .env > defaults."""
    db_base_url = ""
    db_proxy_url = ""
    clash_controller_url = ""
    clash_secret = ""
    selected_group = ""
    selected_node = ""
    clash_groups: list[dict[str, Any]] = []
    clash_nodes: list[dict[str, Any]] = []

    if db is not None:
        rows = db.scalars(
            select(SystemConfig).where(
                SystemConfig.key.in_(
                    [
                        SANDBASE_BASE_URL_CONFIG_KEY,
                        SANDBASE_PROXY_URL_CONFIG_KEY,
                        SANDBASE_CLASH_CONTROLLER_CONFIG_KEY,
                        SANDBASE_CLASH_SECRET_CONFIG_KEY,
                        SANDBASE_CLASH_GROUP_CONFIG_KEY,
                        SANDBASE_CLASH_NODE_CONFIG_KEY,
                        SANDBASE_CLASH_NODES_CACHE_KEY,
                    ]
                )
            )
        ).all()
        cfg_map = {r.key: r.value for r in rows}
        raw_db_base = cfg_map.get(SANDBASE_BASE_URL_CONFIG_KEY)
        if raw_db_base:
            try:
                db_base_url = normalize_sandbase_base_url(raw_db_base)
            except ValueError:
                db_base_url = ""
        raw_db_proxy_enc = cfg_map.get(SANDBASE_PROXY_URL_CONFIG_KEY)
        if raw_db_proxy_enc:
            try:
                decrypted = decrypt_str(raw_db_proxy_enc)
                db_proxy_url = validate_sandbase_proxy_url(decrypted)
            except Exception:
                db_proxy_url = ""
        clash_controller_url = (cfg_map.get(SANDBASE_CLASH_CONTROLLER_CONFIG_KEY) or "").strip()
        raw_secret_enc = cfg_map.get(SANDBASE_CLASH_SECRET_CONFIG_KEY)
        if raw_secret_enc:
            try:
                clash_secret = decrypt_str(raw_secret_enc)
            except Exception:
                clash_secret = ""
        selected_group = (cfg_map.get(SANDBASE_CLASH_GROUP_CONFIG_KEY) or "").strip()
        selected_node = (cfg_map.get(SANDBASE_CLASH_NODE_CONFIG_KEY) or "").strip()
        clash_groups, clash_nodes = _load_clash_cache(cfg_map.get(SANDBASE_CLASH_NODES_CACHE_KEY))

    env_base_url = ""
    try:
        env_base_url = normalize_sandbase_base_url(getattr(settings, "SANDBASE_BASE_URL", ""))
    except ValueError:
        env_base_url = ""

    env_proxy_url = ""
    try:
        env_proxy_url = validate_sandbase_proxy_url(getattr(settings, "SANDBASE_PROXY_URL", ""))
    except ValueError:
        env_proxy_url = ""

    if db_base_url:
        effective_base = db_base_url
        base_source = "db"
    elif env_base_url and env_base_url != DEFAULT_SANDBASE_BASE_URL:
        effective_base = env_base_url
        base_source = "env"
    else:
        effective_base = DEFAULT_SANDBASE_BASE_URL
        base_source = "default"

    if db_proxy_url:
        effective_proxy = db_proxy_url
        proxy_source = "db"
    elif env_proxy_url:
        effective_proxy = env_proxy_url
        proxy_source = "env"
    else:
        effective_proxy = ""
        proxy_source = "none"

    mode, route_label = _resolve_mode_and_label(effective_base, effective_proxy)
    return {
        "base_url": effective_base,
        "custom_base_url": db_base_url,
        "base_url_source": base_source,
        "proxy_url": effective_proxy,
        "proxy_url_masked": mask_proxy_url(effective_proxy),
        "has_proxy": bool(effective_proxy),
        "proxy_source": proxy_source,
        "effective_mode": mode,
        "route_label": route_label,
        "clash_controller_url": clash_controller_url or None,
        "has_clash_secret": bool(clash_secret),
        "agency_yaml_exists": AGENCY_YAML_PATH.exists(),
        "selected_group": selected_group or None,
        "selected_node": selected_node or None,
        "clash_groups": clash_groups,
        "clash_nodes": clash_nodes,
    }


def _upsert_or_delete_system_config(
    db: Session,
    key: str,
    value: str | None,
    *,
    operator_id: int | None = None,
) -> None:
    from app.models.base import mark_soft_deleted

    row = db.scalars(
        select(SystemConfig)
        .execution_options(include_deleted=True)
        .where(SystemConfig.key == key)
    ).first()
    if not value:
        if row is not None and row.deleted_at is None:
            mark_soft_deleted(row, operator_id)
        return
    now = utcnow_naive()
    if row is None:
        db.add(
            SystemConfig(
                key=key,
                value=value,
                created_by=operator_id,
                updated_by=operator_id,
                updated_at=now,
            )
        )
    else:
        if row.deleted_at is not None:
            row.deleted_at = None
            row.deleted_by = None
            row.created_by = operator_id
        row.value = value
        row.updated_by = operator_id
        row.updated_at = now


def save_sandbase_network_config(
    db: Session,
    *,
    base_url: str | None = None,
    proxy_url: str | None = None,
    clear_proxy: bool = False,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """Persist SandBase relay base_url and encrypted proxy_url into SystemConfig."""
    if base_url is not None:
        normalized_base = normalize_sandbase_base_url(base_url)
        if normalized_base == DEFAULT_SANDBASE_BASE_URL:
            normalized_base = ""
        _upsert_or_delete_system_config(
            db,
            SANDBASE_BASE_URL_CONFIG_KEY,
            normalized_base or None,
            operator_id=operator_id,
        )

    if clear_proxy:
        _upsert_or_delete_system_config(
            db,
            SANDBASE_PROXY_URL_CONFIG_KEY,
            None,
            operator_id=operator_id,
        )
    elif proxy_url is not None and proxy_url.strip():
        validated_proxy = validate_sandbase_proxy_url(proxy_url)
        encrypted_proxy = encrypt_str(validated_proxy)
        _upsert_or_delete_system_config(
            db,
            SANDBASE_PROXY_URL_CONFIG_KEY,
            encrypted_proxy,
            operator_id=operator_id,
        )

    db.commit()
    return get_sandbase_network_config(db)


def build_sandbase_endpoint(path_or_url: str, base_url: str | None = None) -> str:
    """Rewrite a SandBase endpoint path or full URL onto the configured base URL."""
    effective_base = normalize_sandbase_base_url(base_url) or DEFAULT_SANDBASE_BASE_URL
    if path_or_url.startswith(("http://", "https://")):
        parsed = urlsplit(path_or_url)
        suffix = parsed.path or ""
        if parsed.query:
            suffix = f"{suffix}?{parsed.query}"
    else:
        suffix = "/" + path_or_url.lstrip("/")
    return f"{effective_base}{suffix}"


def create_sandbase_http_client(
    proxy_url: str | None = None,
    *,
    timeout: float = 20.0,
) -> httpx.Client:
    """Create an httpx.Client optionally bound to the SandBase-only proxy."""
    clean_proxy = (proxy_url or "").strip()
    if not clean_proxy:
        return httpx.Client(timeout=timeout)
    try:
        return httpx.Client(timeout=timeout, proxy=clean_proxy)
    except ImportError as exc:
        raise ValueError("使用 SOCKS 代理需要安装 socksio 依赖（httpx[socks]）") from exc


def _probe_exit_geoip(client: httpx.Client) -> tuple[str | None, str | None, bool | None]:
    """Best-effort exit IP & GeoIP lookup through the given SandBase httpx.Client."""
    try:
        resp = client.get(
            "http://ip-api.com/json/?fields=status,country,countryCode,regionName,city,query&lang=zh-CN",
            timeout=4.0,
        )
        if resp.status_code != 200:
            return None, None, None
        data = resp.json()
        if not isinstance(data, dict) or data.get("status") != "success":
            return None, None, None
        ip = str(data.get("query") or "").strip() or None
        country = str(data.get("country") or "").strip()
        cc = str(data.get("countryCode") or "").strip().upper()
        region = str(data.get("regionName") or "").strip()
        city = str(data.get("city") or "").strip()
        parts = [p for p in (country, region if region != country else "", city if city not in (country, region) else "") if p]
        loc = " · ".join(parts) if parts else None
        if loc and cc:
            loc = f"{loc} ({cc})"
        is_hk_mo_tw = any(
            k in f"{country} {region} {city}"
            for k in ("香港", "澳门", "台湾", "Hong Kong", "Macao", "Macau", "Taiwan")
        )
        is_mainland = (cc == "CN") and not is_hk_mo_tw
        return ip, loc, is_mainland
    except Exception:
        return None, None, None


def test_sandbase_network(
    db: Session,
    *,
    base_url: str | None = None,
    proxy_url: str | None = None,
    clear_proxy: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Probe SandBase reachability and exit GeoIP using saved config plus optional draft overrides."""
    saved = get_sandbase_network_config(db)

    if base_url is not None:
        normalized_draft_base = normalize_sandbase_base_url(base_url)
        if normalized_draft_base:
            effective_base = normalized_draft_base
        else:
            try:
                env_base = normalize_sandbase_base_url(getattr(settings, "SANDBASE_BASE_URL", ""))
            except ValueError:
                env_base = ""
            effective_base = env_base or DEFAULT_SANDBASE_BASE_URL
    else:
        effective_base = saved["base_url"]

    if clear_proxy:
        effective_proxy = ""
    elif proxy_url is not None and proxy_url.strip():
        effective_proxy = validate_sandbase_proxy_url(proxy_url)
    else:
        effective_proxy = saved["proxy_url"]

    _, route_label = _resolve_mode_and_label(effective_base, effective_proxy)
    target_endpoint = build_sandbase_endpoint(SANDBASE_MODELS_PATH, effective_base)

    candidates = _get_sandbase_candidates(db)
    api_key = candidates[0][1] if candidates else None
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    own_client = http_client is None
    client = http_client or create_sandbase_http_client(effective_proxy or None, timeout=15.0)
    started = time.perf_counter()
    exit_ip: str | None = None
    exit_location: str | None = None
    is_mainland_cn: bool | None = None
    try:
        exit_ip, exit_location, is_mainland_cn = _probe_exit_geoip(client)
        with _SANDBASE_CONCURRENCY_SEMAPHORE:
            resp = client.get(
                target_endpoint,
                headers=headers,
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        detail = _extract_sandbase_error_message(resp) if resp.status_code >= 400 else "OK"
        lowered = (detail or "").lower()
        is_region_blocked = resp.status_code == 451 or any(
            kw in lowered for kw in _REGION_BLOCK_KEYWORDS
        )

        def _payload(ok: bool, reachable: bool, status_code: int | None, message: str) -> dict[str, Any]:
            return {
                "ok": ok,
                "reachable": reachable,
                "status_code": status_code,
                "latency_ms": latency_ms,
                "effective_base_url": effective_base,
                "proxy_used": bool(effective_proxy),
                "route_label": route_label,
                "message": message,
                "exit_ip": exit_ip,
                "exit_location": exit_location,
                "is_mainland_cn": is_mainland_cn,
            }

        if is_region_blocked:
            return _payload(
                False,
                False,
                resp.status_code,
                f"出口 IP 仍受地区限制 (HTTP {resp.status_code}): {detail}",
            )

        if resp.status_code in (200, 400):
            return _payload(True, True, resp.status_code, "SandBase 网络连通正常，未检测到地区拦截")

        if resp.status_code in (401, 403):
            if api_key:
                return _payload(
                    False,
                    True,
                    resp.status_code,
                    f"网络已连通 SandBase，但当前 API Key 鉴权失败 (HTTP {resp.status_code}): {detail}",
                )
            return _payload(
                True,
                True,
                resp.status_code,
                "网络已连通 SandBase（尚未配置 API Key，配置后即可正常生成短链）",
            )

        if resp.status_code in (402, 429):
            return _payload(
                True,
                True,
                resp.status_code,
                f"网络已连通 SandBase，但当前 Key 额度不足或触发限流 (HTTP {resp.status_code})",
            )

        return _payload(
            False,
            True,
            resp.status_code,
            f"SandBase 返回异常状态 (HTTP {resp.status_code}): {detail}",
        )
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": False,
            "reachable": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "effective_base_url": effective_base,
            "proxy_used": bool(effective_proxy),
            "route_label": route_label,
            "message": f"连接失败: {exc}",
            "exit_ip": exit_ip,
            "exit_location": exit_location,
            "is_mainland_cn": is_mainland_cn,
        }
    finally:
        if own_client:
            client.close()


def _tcp_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def detect_local_proxy() -> dict[str, Any]:
    """Detect local Clash/system proxy port and Clash External Controller port."""
    proxy_url: str | None = None
    source = "none"

    sys_proxies = getproxies() or {}
    for scheme in ("https", "http", "all"):
        candidate = sys_proxies.get(scheme)
        if candidate:
            try:
                proxy_url = validate_sandbase_proxy_url(candidate)
                source = "system_proxy"
                break
            except ValueError:
                pass

    if not proxy_url:
        for port in (7897, 7890, 7891, 10809, 10808):
            if _tcp_port_open("127.0.0.1", port):
                proxy_url = f"http://127.0.0.1:{port}"
                source = "local_port"
                break

    controller_url: str | None = None
    for c_port in (9097, 9090):
        if _tcp_port_open("127.0.0.1", c_port):
            controller_url = f"http://127.0.0.1:{c_port}"
            break

    if proxy_url:
        msg = f"已检测到本机代理 {proxy_url}"
        if controller_url:
            msg += f"（同时检测到 Clash 控制端口 {controller_url}）"
        return {
            "found": True,
            "proxy_url": proxy_url,
            "controller_url": controller_url,
            "source": source,
            "message": msg,
        }
    return {
        "found": False,
        "proxy_url": None,
        "controller_url": controller_url,
        "source": "none",
        "message": "未检测到本机运行中的代理端口（请确认 Clash 已开启，或导入 agency.yaml）",
    }


def _normalize_controller_url(raw: Any) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if cleaned.startswith(":"):
        cleaned = f"127.0.0.1{cleaned}"
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    parsed = urlsplit(cleaned)
    host = parsed.hostname or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    port_part = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme}://{host}{port_part}"


def _get_clash_controller_credentials(db: Session) -> tuple[str, str]:
    rows = db.scalars(
        select(SystemConfig).where(
            SystemConfig.key.in_(
                [SANDBASE_CLASH_CONTROLLER_CONFIG_KEY, SANDBASE_CLASH_SECRET_CONFIG_KEY]
            )
        )
    ).all()
    cfg = {r.key: r.value for r in rows}
    ctrl = (cfg.get(SANDBASE_CLASH_CONTROLLER_CONFIG_KEY) or "").strip()
    secret = ""
    if cfg.get(SANDBASE_CLASH_SECRET_CONFIG_KEY):
        try:
            secret = decrypt_str(cfg[SANDBASE_CLASH_SECRET_CONFIG_KEY])
        except Exception:
            secret = ""
    return ctrl, secret


def _query_live_clash_proxies(
    controller_url: str,
    secret: str,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]:
    if not controller_url:
        return False, [], []
    headers: dict[str, str] = {}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=2.5)
    try:
        resp = client.get(f"{controller_url.rstrip('/')}/proxies", headers=headers)
        if resp.status_code >= 400:
            return False, [], []
        body = resp.json()
        proxies_map = body.get("proxies") if isinstance(body, dict) else None
        if not isinstance(proxies_map, dict):
            return False, [], []

        groups: list[dict[str, Any]] = []
        nodes: list[dict[str, Any]] = []
        group_types = {"Selector", "URLTest", "Fallback", "LoadBalance"}
        for name, item in proxies_map.items():
            if not isinstance(item, dict):
                continue
            ptype = str(item.get("type") or "")
            all_list = item.get("all")
            if ptype in group_types or isinstance(all_list, list):
                groups.append(
                    {
                        "name": str(name),
                        "type": ptype.lower(),
                        "proxies": [str(p) for p in (all_list or [])],
                        "now": str(item.get("now")) if item.get("now") else None,
                    }
                )
            else:
                nodes.append({"name": str(name), "type": ptype or "proxy"})
        groups.sort(key=lambda g: (0 if "select" in g["type"] else 1, g["name"]))
        return True, groups, nodes
    except Exception:
        return False, [], []
    finally:
        if own_client:
            client.close()


def import_agency_yaml(
    db: Session,
    raw_bytes: bytes,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Parse Clash agency.yaml, persist safely to deploy/clash/agency.yaml, and save proxy/nodes."""
    try:
        text = raw_bytes.decode("utf-8-sig")
        parsed = yaml.safe_load(text)
    except Exception as exc:
        raise ValueError(f"agency.yaml 解析失败，请确认是有效的 YAML 文件: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("agency.yaml 格式无效：根节点必须为 YAML 对象")

    mixed_port = parsed.get("mixed-port")
    http_port = parsed.get("port")
    socks_port = parsed.get("socks-port")
    if isinstance(mixed_port, int) and mixed_port > 0:
        proxy_url = f"http://127.0.0.1:{mixed_port}"
    elif isinstance(http_port, int) and http_port > 0:
        proxy_url = f"http://127.0.0.1:{http_port}"
    elif isinstance(socks_port, int) and socks_port > 0:
        proxy_url = f"socks5://127.0.0.1:{socks_port}"
    else:
        proxy_url = "http://127.0.0.1:7890"

    controller_url = _normalize_controller_url(parsed.get("external-controller"))
    if not controller_url:
        for c_port in (9097, 9090):
            if _tcp_port_open("127.0.0.1", c_port):
                controller_url = f"http://127.0.0.1:{c_port}"
                break

    secret = str(parsed.get("secret") or "").strip()

    nodes: list[dict[str, Any]] = []
    raw_proxies = parsed.get("proxies")
    if isinstance(raw_proxies, list):
        for p in raw_proxies:
            if isinstance(p, dict) and p.get("name"):
                nodes.append({"name": str(p["name"]), "type": str(p.get("type") or "proxy")})

    groups: list[dict[str, Any]] = []
    raw_groups = parsed.get("proxy-groups")
    if isinstance(raw_groups, list):
        for g in raw_groups:
            if not isinstance(g, dict) or not g.get("name"):
                continue
            gtype = str(g.get("type") or "select").lower()
            if gtype not in ("select", "url-test", "fallback", "load-balance"):
                continue
            g_proxies = [str(x) for x in (g.get("proxies") or []) if x]
            groups.append(
                {
                    "name": str(g["name"]),
                    "type": gtype,
                    "proxies": g_proxies,
                    "now": g_proxies[0] if g_proxies else None,
                }
            )
    groups.sort(key=lambda g: (0 if g["type"] == "select" else 1))

    AGENCY_YAML_PATH.parent.mkdir(parents=True, exist_ok=True)
    AGENCY_YAML_PATH.write_bytes(raw_bytes)

    _upsert_or_delete_system_config(db, SANDBASE_PROXY_URL_CONFIG_KEY, encrypt_str(proxy_url))
    _upsert_or_delete_system_config(db, SANDBASE_CLASH_CONTROLLER_CONFIG_KEY, controller_url or None)
    _upsert_or_delete_system_config(
        db, SANDBASE_CLASH_SECRET_CONFIG_KEY, encrypt_str(secret) if secret else None
    )
    _upsert_or_delete_system_config(
        db,
        SANDBASE_CLASH_NODES_CACHE_KEY,
        json.dumps({"groups": groups, "nodes": nodes}, ensure_ascii=False),
    )

    default_group = groups[0]["name"] if groups else None
    default_node = groups[0]["now"] if groups and groups[0].get("now") else (nodes[0]["name"] if nodes else None)
    _upsert_or_delete_system_config(db, SANDBASE_CLASH_GROUP_CONFIG_KEY, default_group)
    _upsert_or_delete_system_config(db, SANDBASE_CLASH_NODE_CONFIG_KEY, default_node)
    db.commit()

    controller_reachable = False
    if controller_url:
        live_ok, live_groups, live_nodes = _query_live_clash_proxies(
            controller_url, secret, http_client=http_client
        )
        if live_ok:
            controller_reachable = True
            if live_groups:
                groups = live_groups
                default_group = groups[0]["name"]
                default_node = groups[0].get("now") or default_node
            if live_nodes:
                nodes = live_nodes

    msg = f"已保存 agency.yaml，解析到本地代理 {proxy_url}，共 {len(nodes)} 个节点"
    if controller_reachable:
        msg += "，并已连接运行中的 Clash 控制端口"

    return {
        "ok": True,
        "saved_path": "deploy/clash/agency.yaml",
        "proxy_url_masked": mask_proxy_url(proxy_url),
        "controller_url": controller_url or None,
        "controller_reachable": controller_reachable,
        "groups": groups,
        "nodes": nodes,
        "selected_group": default_group,
        "selected_node": default_node,
        "message": msg,
    }


def fetch_clash_nodes(
    db: Session,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch proxy groups/nodes from live Clash controller if reachable, else from agency.yaml cache."""
    saved = get_sandbase_network_config(db)
    controller_url, secret = _get_clash_controller_credentials(db)
    if not controller_url:
        for c_port in (9097, 9090):
            if _tcp_port_open("127.0.0.1", c_port):
                controller_url = f"http://127.0.0.1:{c_port}"
                break

    groups: list[dict[str, Any]] = saved.get("clash_groups") or []
    nodes: list[dict[str, Any]] = saved.get("clash_nodes") or []
    controller_reachable = False
    selected_group = saved.get("selected_group")
    selected_node = saved.get("selected_node")

    if controller_url:
        live_ok, live_groups, live_nodes = _query_live_clash_proxies(
            controller_url, secret, http_client=http_client
        )
        if live_ok:
            controller_reachable = True
            if live_groups:
                groups = live_groups
                if not selected_group:
                    selected_group = groups[0]["name"]
                for g in groups:
                    if g["name"] == selected_group and g.get("now"):
                        selected_node = g["now"]
                        break
            if live_nodes:
                nodes = live_nodes

    msg = (
        f"已连接 Clash 控制端口，共 {len(groups)} 个策略组 / {len(nodes)} 个节点"
        if controller_reachable
        else (
            f"已加载 agency.yaml 缓存（{len(nodes)} 个节点），暂未检测到运行中的 Clash 控制端口"
            if groups or nodes
            else "尚未导入 agency.yaml，也未检测到运行中的 Clash 控制端口"
        )
    )
    return {
        "controller_url": controller_url or None,
        "controller_reachable": controller_reachable,
        "groups": groups,
        "nodes": nodes,
        "selected_group": selected_group,
        "selected_node": selected_node,
        "agency_yaml_exists": AGENCY_YAML_PATH.exists(),
        "message": msg,
    }


def select_clash_node(
    db: Session,
    *,
    group_name: str,
    node_name: str,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Persist selected Clash group/node and switch active node via Clash External Controller."""
    clean_group = group_name.strip()
    clean_node = node_name.strip()
    if not clean_group or not clean_node:
        raise ValueError("策略组名称与节点名称均不能为空")

    _upsert_or_delete_system_config(db, SANDBASE_CLASH_GROUP_CONFIG_KEY, clean_group)
    _upsert_or_delete_system_config(db, SANDBASE_CLASH_NODE_CONFIG_KEY, clean_node)
    db.commit()

    controller_url, secret = _get_clash_controller_credentials(db)
    if not controller_url:
        for c_port in (9097, 9090):
            if _tcp_port_open("127.0.0.1", c_port):
                controller_url = f"http://127.0.0.1:{c_port}"
                break

    if not controller_url:
        return {
            "ok": True,
            "switched_live": False,
            "group_name": clean_group,
            "node_name": clean_node,
            "message": f"已保存节点偏好「{clean_node}」（当前未检测到 Clash 控制端口，请确保 Clash 已选中该节点）",
        }

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=3.0)
    try:
        resp = client.put(
            f"{controller_url.rstrip('/')}/proxies/{quote(clean_group, safe='')}",
            headers=headers,
            json={"name": clean_node},
        )
        if resp.status_code in (200, 204):
            return {
                "ok": True,
                "switched_live": True,
                "group_name": clean_group,
                "node_name": clean_node,
                "message": f"已实时切换出口节点为「{clean_node}」",
            }
        detail = _extract_sandbase_error_message(resp)
        return {
            "ok": False,
            "switched_live": False,
            "group_name": clean_group,
            "node_name": clean_node,
            "message": f"Clash 控制端口返回异常 (HTTP {resp.status_code}): {detail}",
        }
    except Exception as exc:
        return {
            "ok": True,
            "switched_live": False,
            "group_name": clean_group,
            "node_name": clean_node,
            "message": f"已保存节点偏好「{clean_node}」，但连接 Clash 控制端口失败: {exc}",
        }
    finally:
        if own_client:
            client.close()


def _get_sandbase_candidates(db: Session) -> list[tuple[CredentialPoolItem | None, str]]:
    candidates: list[tuple[CredentialPoolItem | None, str]] = []
    exhausted_retry_candidates: list[tuple[CredentialPoolItem | None, str]] = []
    now = utcnow_naive()
    retry_cutoff = now - timedelta(hours=1)

    for item in get_active_pool_items(db, "sandbase"):
        payload = decrypt_pool_item_payload(item)
        key = payload.get("api_key") or payload.get("key") or payload.get("token")
        if not isinstance(key, str) or not key.strip():
            continue
        clean_key = key.strip()
        if item.status == "exhausted":
            if item.last_checked_at is None or item.last_checked_at <= retry_cutoff:
                exhausted_retry_candidates.append((item, clean_key))
            continue
        candidates.append((item, clean_key))

    if not candidates and exhausted_retry_candidates:
        candidates.extend(exhausted_retry_candidates)

    if not candidates:
        payload, _ = get_decrypted_credential(db, "sandbase")
        key = payload.get("api_key") or payload.get("key") or payload.get("token")
        if isinstance(key, str) and key.strip():
            candidates.append((None, key.strip()))

    return candidates


def get_sandbase_api_key(db: Session) -> str | None:
    candidates = _get_sandbase_candidates(db)
    return candidates[0][1] if candidates else None


def _is_sandbase_rate_limit(status_code: int, body_text: str) -> bool:
    if status_code == 429:
        return True
    lowered = (body_text or "").lower()
    return any(
        kw in lowered
        for kw in ("concurrency limit", "rate limit", "too many requests")
    )


def _parse_retry_after_seconds(resp: httpx.Response, default_sec: float) -> float:
    raw = (resp.headers.get("Retry-After") or "").strip()
    if raw:
        try:
            val = float(raw)
            return max(0.3, min(6.0, val))
        except ValueError:
            pass
    return default_sec


def _is_sandbase_quota_or_auth_failure(status_code: int, body_text: str) -> tuple[bool, str]:
    if _is_sandbase_rate_limit(status_code, body_text):
        return False, "active"
    if status_code == 402:
        return True, "exhausted"
    if status_code in (401, 403):
        return True, "error"
    lowered = (body_text or "").lower()
    if any(
        w in lowered
        for w in ("quota", "insufficient", "balance", "credit", "spending", "spending limit")
    ):
        return True, "exhausted"
    if "invalid" in lowered and ("key" in lowered or "token" in lowered or "auth" in lowered):
        return True, "error"
    return False, "error"


def probe_sandbase_api_key(
    db: Session,
    api_key: str,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[str, str | None, dict[str, Any]]:
    """Zero-cost probe via GET /v1/models using configured SandBase egress."""
    net_cfg = get_sandbase_network_config(db)
    endpoint = build_sandbase_endpoint(SANDBASE_MODELS_PATH, net_cfg["base_url"])
    meta: dict[str, Any] = {
        "probe_endpoint": SANDBASE_MODELS_PATH,
        "effective_base_url": net_cfg["base_url"],
    }
    own_client = http_client is None
    client = http_client or create_sandbase_http_client(
        net_cfg["proxy_url"] or None,
        timeout=15.0,
    )
    try:
        for attempt in range(2):
            with _SANDBASE_CONCURRENCY_SEMAPHORE:
                resp = client.get(
                    endpoint,
                    headers={"Authorization": f"Bearer {api_key}"},
                )
            meta["last_http"] = resp.status_code
            if resp.status_code == 200:
                return "active", None, meta
            detail = _extract_sandbase_error_message(resp)
            lowered = (detail or "").lower()
            if resp.status_code == 451 or any(kw in lowered for kw in _REGION_BLOCK_KEYWORDS):
                return "error", f"出口 IP 受地区限制 (HTTP {resp.status_code}): {detail}", meta
            if _is_sandbase_rate_limit(resp.status_code, detail):
                if attempt == 0:
                    wait_sec = _parse_retry_after_seconds(resp, _RATE_LIMIT_BACKOFF_SECONDS[0])
                    if wait_sec > 0:
                        time.sleep(wait_sec)
                    continue
                return (
                    "active",
                    f"当前触发并发/频率限流 (HTTP {resp.status_code}): {detail}，请稍后再试",
                    meta,
                )
            if resp.status_code == 402 or any(
                w in lowered for w in ("quota", "insufficient", "balance", "credit", "spending", "spending limit")
            ):
                return "exhausted", f"HTTP {resp.status_code}: {detail}", meta
            if resp.status_code in (401, 403):
                return "error", f"HTTP {resp.status_code}: {detail}", meta
            return "error", f"HTTP {resp.status_code}: {detail}", meta
    except Exception as exc:
        return "error", f"连接 SandBase 失败: {exc}", meta
    finally:
        if own_client:
            client.close()
    return "error", "探测 SandBase 失败", meta


def _extract_sandbase_error_message(resp: httpx.Response) -> str:
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            msg = parsed.get("error") or parsed.get("message") or parsed.get("detail")
            if isinstance(msg, str) and msg.strip():
                return msg.strip()[:200]
    except Exception:
        pass
    text = (resp.text or "").strip()
    return text[:200] if text else f"HTTP {resp.status_code}"


def _post_sandbase_with_failover(
    db: Session,
    endpoint: str,
    json_body: dict[str, Any],
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    candidates = _get_sandbase_candidates(db)
    if not candidates:
        raise ValueError("SandBase API Key 尚未配置或全部额度已耗尽")

    net_cfg = get_sandbase_network_config(db)
    resolved_endpoint = build_sandbase_endpoint(endpoint, net_cfg["base_url"])

    own_client = http_client is None
    client = http_client or create_sandbase_http_client(
        net_cfg["proxy_url"] or None,
        timeout=20.0,
    )
    last_exc: Exception | None = None
    try:
        for idx, (pool_item, api_key) in enumerate(candidates):
            attempt = 0
            rate_limit_retries = 0
            while True:
                try:
                    with _SANDBASE_CONCURRENCY_SEMAPHORE:
                        resp = client.post(
                            resolved_endpoint,
                            headers={
                                "Authorization": f"Bearer {api_key}",
                                "Content-Type": "application/json",
                            },
                            json=json_body,
                        )
                    if resp.status_code >= 400:
                        detail = _extract_sandbase_error_message(resp)
                        if _is_sandbase_rate_limit(resp.status_code, detail):
                            if rate_limit_retries < len(_RATE_LIMIT_BACKOFF_SECONDS):
                                wait_sec = _parse_retry_after_seconds(
                                    resp, _RATE_LIMIT_BACKOFF_SECONDS[rate_limit_retries]
                                )
                                rate_limit_retries += 1
                                if wait_sec > 0:
                                    time.sleep(wait_sec)
                                continue
                            last_exc = ValueError(
                                f"数据服务并发限流 (HTTP {resp.status_code}): {detail}"
                            )
                            if idx + 1 < len(candidates):
                                break
                            raise last_exc

                        should_failover, next_status = _is_sandbase_quota_or_auth_failure(
                            resp.status_code, detail
                        )
                        if should_failover:
                            if pool_item is not None:
                                mark_pool_item_status(
                                    db,
                                    pool_item,
                                    status=next_status,
                                    error=f"HTTP {resp.status_code}: {detail}",
                                )
                            last_exc = ValueError(f"数据服务额度或鉴权异常 (HTTP {resp.status_code}): {detail}")
                            if idx + 1 < len(candidates):
                                break
                            raise last_exc

                        # Transient 400 / 5xx: retry once on same key without poisoning key status
                        if attempt == 0:
                            attempt += 1
                            if http_client is None:
                                time.sleep(0.5)
                            continue
                        last_exc = ValueError(f"数据服务返回异常 (HTTP {resp.status_code}): {detail}")
                        if idx + 1 < len(candidates):
                            break
                        raise last_exc

                    body = resp.json()
                    if pool_item is not None and pool_item.status != "active":
                        mark_pool_item_status(db, pool_item, status="active", error=None)
                    return body
                except ValueError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        attempt += 1
                        if http_client is None:
                            time.sleep(0.5)
                        continue
                    if idx + 1 < len(candidates):
                        break
                    raise ValueError(f"请求数据服务失败: {exc}") from exc
    finally:
        if own_client:
            client.close()

    if last_exc is not None:
        raise last_exc
    raise ValueError("SandBase 请求失败")


def _find_short_url_recursive(obj: Any) -> tuple[str | None, str | None]:
    """Defensively extract short_url and share_text from varied SandBase JSON schemas."""
    short_url: str | None = None
    share_text: str | None = None

    if isinstance(obj, dict):
        for key in ("shortLink", "shareUrl", "shortUrl", "short_url", "url"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip().startswith("http"):
                short_url = val.strip()
                break

        for text_key in ("shareMessage", "shareText", "share_text", "text", "result", "content"):
            val = obj.get(text_key)
            if isinstance(val, str) and val.strip():
                if share_text is None:
                    share_text = val.strip()
                if short_url is None:
                    m = SHORT_URL_REGEX.search(val)
                    if m:
                        short_url = m.group(0).rstrip(".,;!?")

        if short_url is None or share_text is None:
            for sub_key in ("shareObject", "share", "data", "output", "outputs"):
                if sub_key in obj:
                    sub_url, sub_text = _find_short_url_recursive(obj[sub_key])
                    if short_url is None and sub_url is not None:
                        short_url = sub_url
                    if share_text is None and sub_text is not None:
                        share_text = sub_text

    elif isinstance(obj, list):
        for item in obj:
            sub_url, sub_text = _find_short_url_recursive(item)
            if short_url is None and sub_url is not None:
                short_url = sub_url
            if share_text is None and sub_text is not None:
                share_text = sub_text
            if short_url and share_text:
                break

    elif isinstance(obj, str):
        m = SHORT_URL_REGEX.search(obj)
        if m:
            short_url = m.group(0).rstrip(".,;!?")
            share_text = obj.strip()

    return short_url, share_text


def extract_caption_from_share_text(share_text: str | None) -> str | None:
    if not share_text or not isinstance(share_text, str):
        return None
    cleaned = SHORT_URL_REGEX.sub(" ", share_text)
    cleaned = SHARE_BOILERPLATE_REGEX.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n\"'“”")
    if not cleaned:
        return None
    return cleaned[:255]


def generate_share_short_url(
    db: Session,
    photo_id: str,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[str, str | None]:
    pid = str(photo_id).strip()
    if re.fullmatch(r"3x[A-Za-z0-9]+", pid, re.IGNORECASE):
        endpoint = SANDBASE_APP_SHARE_LINK_ENDPOINT
        payload = {"shareObjectId": pid}
    else:
        endpoint = SANDBASE_SHORT_URL_ENDPOINT
        payload = {"photo_id": pid}

    body = _post_sandbase_with_failover(
        db,
        endpoint,
        payload,
        http_client=http_client,
    )

    short_url, share_text = _find_short_url_recursive(body)
    if not short_url:
        raw_str = json.dumps(body, ensure_ascii=False)
        m = SHORT_URL_REGEX.search(raw_str)
        if m:
            short_url = m.group(0).rstrip(".,;!?\\")

    if not short_url:
        raise ValueError(
            "该素材暂无法生成快手短链（可能已删除、仅自己可见或未公开发布）"
        )
    return short_url, share_text


def fetch_short_url_with_keys(
    photo_id: str,
    keys: list[str],
    *,
    base_url: str | None = None,
    proxy_url: str | None = None,
    http_client: httpx.Client | None = None,
    failed_keys: dict[str, tuple[str, str]] | None = None,
    succeeded_keys: set[str] | None = None,
    state_lock: threading.Lock | None = None,
) -> tuple[str, str | None]:
    """Thread-safe HTTP-only short URL fetcher (no DB session access)."""
    if not keys:
        raise ValueError("SandBase API Key 尚未配置或全部额度已耗尽")
    pid = str(photo_id).strip()
    if re.fullmatch(r"3x[A-Za-z0-9]+", pid, re.IGNORECASE):
        endpoint = build_sandbase_endpoint(SANDBASE_APP_SHARE_LINK_PATH, base_url)
        payload: dict[str, Any] = {"shareObjectId": pid}
    else:
        endpoint = build_sandbase_endpoint(SANDBASE_SHORT_URL_PATH, base_url)
        payload = {"photo_id": pid}

    def _is_failed_key(k: str) -> bool:
        if failed_keys is None:
            return False
        if state_lock is not None:
            with state_lock:
                return k in failed_keys
        return k in failed_keys

    def _mark_failed_key(k: str, status_val: str, err_msg: str) -> None:
        if failed_keys is None:
            return
        if state_lock is not None:
            with state_lock:
                failed_keys[k] = (status_val, err_msg)
        else:
            failed_keys[k] = (status_val, err_msg)

    def _mark_succeeded_key(k: str) -> None:
        if succeeded_keys is None:
            return
        if state_lock is not None:
            with state_lock:
                succeeded_keys.add(k)
        else:
            succeeded_keys.add(k)

    own_client = http_client is None
    client = http_client or create_sandbase_http_client(proxy_url, timeout=20.0)
    last_exc: Exception | None = None
    try:
        for idx, api_key in enumerate(keys):
            if _is_failed_key(api_key):
                continue
            attempt = 0
            rate_limit_retries = 0
            while True:
                try:
                    with _SANDBASE_CONCURRENCY_SEMAPHORE:
                        resp = client.post(
                            endpoint,
                            headers={
                                "Authorization": f"Bearer {api_key}",
                                "Content-Type": "application/json",
                            },
                            json=payload,
                        )
                    if resp.status_code >= 400:
                        detail = _extract_sandbase_error_message(resp)
                        if _is_sandbase_rate_limit(resp.status_code, detail):
                            if rate_limit_retries < len(_RATE_LIMIT_BACKOFF_SECONDS):
                                wait_sec = _parse_retry_after_seconds(
                                    resp, _RATE_LIMIT_BACKOFF_SECONDS[rate_limit_retries]
                                )
                                rate_limit_retries += 1
                                if wait_sec > 0:
                                    time.sleep(wait_sec)
                                continue
                            last_exc = ValueError(
                                f"数据服务并发限流 (HTTP {resp.status_code}): {detail}"
                            )
                            if idx + 1 < len(keys):
                                break
                            raise last_exc

                        should_failover, next_status = _is_sandbase_quota_or_auth_failure(
                            resp.status_code, detail
                        )
                        if should_failover:
                            err_text = f"HTTP {resp.status_code}: {detail}"
                            _mark_failed_key(api_key, next_status, err_text)
                            last_exc = ValueError(
                                f"数据服务额度或鉴权异常 (HTTP {resp.status_code}): {detail}"
                            )
                            if idx + 1 < len(keys):
                                break
                            raise last_exc
                        if attempt == 0:
                            attempt += 1
                            time.sleep(0.5)
                            continue
                        last_exc = ValueError(f"数据服务返回异常 (HTTP {resp.status_code}): {detail}")
                        if idx + 1 < len(keys):
                            break
                        raise last_exc

                    body = resp.json()
                    short_url, share_text = _find_short_url_recursive(body)
                    if not short_url:
                        raw_str = json.dumps(body, ensure_ascii=False)
                        m = SHORT_URL_REGEX.search(raw_str)
                        if m:
                            short_url = m.group(0).rstrip(".,;!?\\")
                    if not short_url:
                        raise ValueError(
                            "该素材暂无法生成快手短链（可能已删除、仅自己可见或未公开发布）"
                        )
                    _mark_succeeded_key(api_key)
                    return short_url, share_text
                except ValueError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if attempt == 0:
                        attempt += 1
                        time.sleep(0.5)
                        continue
                    if idx + 1 < len(keys):
                        break
                    raise ValueError(f"请求数据服务失败: {exc}") from exc
    finally:
        if own_client:
            client.close()

    if last_exc is not None:
        raise last_exc
    raise ValueError("SandBase 请求失败")


def fetch_user_live_info(
    db: Session,
    user_id: str,
    *,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    body = _post_sandbase_with_failover(
        db,
        SANDBASE_USER_LIVE_INFO_ENDPOINT,
        {"user_id": str(user_id).strip()},
        http_client=http_client,
    )

    outputs = body.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        data_node = body.get("data")
        if not isinstance(data_node, dict):
            raise ValueError("SandBase user-live-info response missing outputs[0].data")
    else:
        first = outputs[0] if isinstance(outputs[0], dict) else {}
        data_node = first.get("data") if isinstance(first.get("data"), dict) else first

    if not isinstance(data_node, dict):
        raise ValueError("SandBase user-live-info response has invalid data structure")

    dyn = data_node.get("dynamicIconV2")
    if not isinstance(dyn, dict) or "isLive" not in dyn:
        raise ValueError("SandBase user-live-info response missing dynamicIconV2.isLive")

    is_live = bool(dyn.get("isLive"))
    user_info = data_node.get("userInfo") or data_node.get("userProfile") or {}
    anchor_name = (
        user_info.get("name")
        or user_info.get("userName")
        or data_node.get("userName")
        or data_node.get("name")
    )
    avatar_url = (
        user_info.get("headUrl")
        or user_info.get("avatar")
        or data_node.get("headUrl")
    )
    return {
        "is_live": is_live,
        "anchor_name": anchor_name,
        "avatar_url": avatar_url,
        "raw": body,
    }
