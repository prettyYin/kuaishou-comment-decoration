from __future__ import annotations

import json
import re
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.security import decode_access_token
from app.database import SessionLocal
from app.models.auth import AuditLog

REDACTED = "***REDACTED***"

RESOURCE_TYPE_LABELS: dict[str, str] = {
    "auth": "认证与密码",
    "rbac": "用户与权限",
    "brands": "品牌与商品",
    "live": "直播间监控",
    "feishu": "飞书通知组",
    "materials": "素材台账",
    "comments": "包装内容库",
    "packaging": "包装订单与嗨创",
    "automation": "自动化包装规则",
    "visibility": "视频可见性",
    "announcements": "公告与更新日志",
    "notifications": "站内通知",
    "system": "系统配置与凭据",
}


def resolve_audit_action_label(
    method: str,
    path: str,
    action: str,
    request_summary: dict[str, Any] | None = None,
) -> str:
    m = (method or "").upper()
    parts = [p for p in (path or "").split("/") if p]
    if len(parts) >= 2 and parts[0] == "api" and parts[1] == "v1":
        sub = parts[2:]
    else:
        sub = parts

    if not sub:
        return action

    mod = sub[0]
    if mod == "auth":
        if sub == ["auth", "login"] and m == "POST":
            return "登录系统"
        if sub == ["auth", "change-password"] and m == "POST":
            return "修改登录密码"
        if sub == ["auth", "me"] and m == "PATCH":
            return "修改个人昵称"
        if sub == ["auth", "me", "avatar"]:
            if m == "POST":
                return "上传个人头像"
            if m == "DELETE":
                return "移除个人头像"
        if sub == ["auth", "dismiss-password-reset"] and m == "POST":
            return "跳过首次登录改密"

    elif mod == "rbac":
        if len(sub) == 2 and sub[1] == "users" and m == "POST":
            return "创建用户"
        if len(sub) == 3 and sub[1] == "users":
            if m == "PATCH":
                body = (request_summary or {}).get("body")
                if isinstance(body, dict):
                    if "is_active" in body and set(body.keys()) <= {"is_active"}:
                        return "启用用户" if body.get("is_active") else "停用用户"
                    if body.get("password") not in (None, ""):
                        return "重置用户密码"
                return "编辑用户"
            if m == "DELETE":
                return "删除用户"
        if len(sub) == 2 and sub[1] == "roles" and m == "POST":
            return "创建角色"
        if len(sub) == 3 and sub[1] == "roles" and m == "PATCH":
            return "更新角色权限"

    elif mod == "brands":
        if sub == ["brands"] and m == "POST":
            return "新增品牌"
        if sub == ["brands", "reorder"] and m == "PUT":
            return "调整品牌排序"
        if len(sub) == 3 and sub[1] == "spus":
            if m == "PATCH":
                return "更新商品"
            if m == "DELETE":
                return "删除商品"
        if len(sub) == 3 and sub[2] == "spus" and m == "POST":
            return "新增商品"
        if len(sub) == 4 and sub[2] == "spus" and sub[3] == "reorder" and m == "PUT":
            return "调整商品排序"
        if len(sub) == 4 and sub[2] == "spus" and sub[3] == "batch" and m == "POST":
            return "批量导入商品"
        if len(sub) == 2:
            if m == "PATCH":
                return "更新品牌"
            if m == "DELETE":
                return "删除品牌"

    elif mod == "live":
        if sub == ["live", "rooms"] and m == "POST":
            return "新增直播间"
        if sub == ["live", "rooms", "batch-import-dsp"] and m == "POST":
            return "批量导入金牛直播间"
        if sub == ["live", "rooms", "check-all"] and m == "POST":
            return "一键全部探测直播间"
        if sub == ["live", "settings"] and m == "PUT":
            return "更新看板刷新间隔"
        if sub == ["live", "rooms", "batch-monitoring"] and m == "PATCH":
            body = (request_summary or {}).get("body")
            if isinstance(body, dict) and "is_monitoring" in body:
                return "批量开启直播间监控" if body.get("is_monitoring") else "批量暂停直播间监控"
            return "批量更新直播间监控状态"
        if len(sub) == 3 and sub[1] == "rooms":
            if m == "PATCH":
                body = (request_summary or {}).get("body")
                if isinstance(body, dict) and set(body.keys()) == {"is_monitoring"}:
                    return "开启直播间监控" if body.get("is_monitoring") else "暂停直播间监控"
                return "编辑直播间配置"
            if m == "DELETE":
                return "删除直播间"
        if len(sub) == 4 and sub[1] == "rooms" and sub[3] == "check-now" and m == "POST":
            return "手动探测直播间"

    elif mod == "feishu":
        if sub == ["feishu", "groups"] and m == "POST":
            return "新增飞书通知组"
        if len(sub) == 3 and sub[1] == "groups":
            if m == "PATCH":
                return "更新飞书通知组"
            if m == "DELETE":
                return "删除飞书通知组"
        if len(sub) == 4 and sub[1] == "webhooks" and sub[3] == "test" and m == "POST":
            return "测试飞书Webhook"

    elif mod == "materials":
        if sub == ["materials", "preview-lookup"] and m == "POST":
            return "预览查询素材信息"
        if sub == ["materials", "batch-lookup"] and m == "POST":
            return "批量查询短链与素材"
        if sub == ["materials", "batch-meta"] and m == "PATCH":
            return "批量设置素材归属"
        if sub == ["materials", "batch-refresh-short-url"] and m == "POST":
            return "批量刷新素材短链"
        if sub == ["materials", "batch-delete"] and m == "POST":
            return "批量删除素材"
        if len(sub) == 3 and sub[2] == "refresh-short-url" and m == "POST":
            return "刷新素材短链"
        if len(sub) == 3 and sub[2] == "rename" and m == "POST":
            return "执行素材打标(已包装)"
        if len(sub) == 2 and m == "PATCH":
            return "更新素材归属"
        if len(sub) == 2 and m == "DELETE":
            return "删除素材"

    elif mod == "comments":
        if sub == ["comments", "groups"] and m == "POST":
            return "新增评论分组"
        if len(sub) == 3 and sub[1] == "groups":
            if m == "PATCH":
                return "更新评论分组"
            if m == "DELETE":
                return "删除评论分组"
        if sub == ["comments", "items", "batch-import"] and m == "POST":
            return "批量导入文评评论"
        if sub == ["comments", "items", "batch-delete"] and m == "POST":
            return "批量删除包装评论"
        if sub == ["comments", "items", "batch-status"] and m == "POST":
            return "批量启停包装评论"
        if sub == ["comments", "items"] and m == "POST":
            return "新增包装评论"
        if len(sub) == 3 and sub[1] == "items":
            if m == "PATCH":
                return "编辑包装评论"
            if m == "DELETE":
                return "删除包装评论"
        if sub == ["comments", "pick-preview"] and m == "POST":
            return "随机抽取评论预览"

    elif mod == "packaging":
        if sub == ["packaging", "yunyeka", "mappings"] and m == "PUT":
            body = (request_summary or {}).get("body")
            if (
                isinstance(body, dict)
                and body.get("packaging_kind")
                and body.get("packaging_kind") != "text_comment"
            ):
                return "配置嗨创商品"
            return "配置嗨创文评商品"
        if len(sub) == 4 and sub[1] == "yunyeka" and sub[2] == "mappings" and m == "DELETE":
            return "删除嗨创商品配置"
        if sub == ["packaging", "orders"] and m == "POST":
            return "发起包装下单"
        if sub == ["packaging", "orders", "combo"] and m == "POST":
            return "组合发起包装下单"
        if sub == ["packaging", "orders", "batch"] and m == "POST":
            return "批量发起包装下单"
        if sub == ["packaging", "orders", "sync"] and m == "POST":
            return "同步嗨创订单状态"
        if len(sub) == 4 and sub[1] == "orders" and sub[3] == "confirm-refined" and m == "POST":
            return "确认图评完成"
        if len(sub) == 4 and sub[1] == "orders" and sub[3] == "retry-match" and m == "POST":
            return "重试匹配失败评论订单"

    elif mod == "automation":
        if sub == ["automation", "rules"] and m == "POST":
            return "新建自动化包装规则"
        if len(sub) == 3 and sub[1] == "rules":
            if m == "PUT":
                return "编辑自动化包装规则"
            if m == "DELETE":
                return "删除自动化包装规则"
        if len(sub) == 4 and sub[1] == "rules" and sub[3] == "toggle" and m == "PATCH":
            body = (request_summary or {}).get("body")
            if isinstance(body, dict) and "enabled" in body:
                return "开启自动化包装规则" if body.get("enabled") else "暂停自动化包装规则"
            return "切换自动化规则状态"
        if len(sub) == 4 and sub[1] == "rules" and sub[3] == "dry-run" and m == "POST":
            return "试运行预览自动化规则"
        if len(sub) == 4 and sub[1] == "rules" and sub[3] == "run-now" and m == "POST":
            return "立即执行自动化规则"

    elif mod == "announcements":
        body = (request_summary or {}).get("body")
        is_changelog = isinstance(body, dict) and body.get("category") == "changelog"
        if sub == ["announcements"] and m == "POST":
            return "发布版本更新日志" if is_changelog else "发布站内公告"
        if len(sub) == 2:
            if m == "PUT":
                return "编辑版本更新日志" if is_changelog else "编辑站内公告"
            if m == "DELETE":
                return "删除站内公告"
        if sub == ["announcements", "read-all"] and m == "POST":
            return "全部标记公告已读"
        if len(sub) == 3 and sub[2] == "read" and m == "POST":
            return "标记公告已读"

    elif mod == "notifications":
        if sub == ["notifications", "read-all"] and m == "POST":
            return "全部标记站内通知已读"
        if len(sub) == 3 and sub[2] == "read" and m == "POST":
            return "标记站内通知已读"

    elif mod == "visibility":
        if sub == ["visibility", "accounts"] and m == "POST":
            return "绑定创作者账号"
        if sub == ["visibility", "accounts", "qr-session"] and m == "POST":
            return "发起创作者扫码会话"
        if len(sub) == 4 and sub[1] == "accounts" and sub[3] == "check" and m == "POST":
            return "检测创作者账号活性"
        if len(sub) == 3 and sub[1] == "accounts":
            if m == "PUT":
                return "更新创作者账号"
            if m == "DELETE":
                return "移除创作者账号"
        if sub == ["visibility", "preview"] and m == "POST":
            return "预检批量删除视频"
        if sub == ["visibility", "batch-delete"] and m == "POST":
            return "批量同步主页并删除视频"
        if sub == ["visibility", "batch-update"] and m == "POST":
            return "批量删除视频"

    elif mod == "system":
        provider_cn_map = {
            "sandbase": "SandBase凭据",
            "yunyeka": "嗨创账号凭据",
            "kuaishou_dsp_web": "磁力金牛网页账号",
            "kuaishou_open": "磁力引擎开放平台应用",
        }
        if len(sub) >= 2 and sub[1] == "credentials":
            if m == "PUT":
                return "更新外部接口凭据"
            if m == "DELETE":
                return "清除外部接口凭据"
        if len(sub) >= 3 and sub[1] == "credential-pool":
            if m == "POST" and len(sub) == 3:
                return f"新增{provider_cn_map.get(sub[2], '外部凭据')}"
            if m == "PUT" and len(sub) == 3:
                return "编辑外部凭据"
            if m == "DELETE" and len(sub) == 3:
                return "清除外部凭据"
            if m == "POST" and len(sub) == 4 and sub[3] == "test":
                return "检测外部凭据状态"
        if len(sub) >= 3 and sub[1] == "sandbase" and sub[2] == "network":
            if len(sub) == 4 and sub[3] == "test" and m == "POST":
                return "测试SandBase出口网络连通性"
            if len(sub) == 4 and sub[3] == "detect-local" and m == "GET":
                return "检测本机代理端口"
            if len(sub) == 4 and sub[3] == "import-agency" and m == "POST":
                return "导入agency.yaml代理配置"
            if len(sub) == 4 and sub[3] == "select-node" and m == "PUT":
                return "切换SandBase代理出口节点"
            if m == "PUT":
                return "更新SandBase出口网络配置"
        if sub == ["system", "kuaishou-accounts", "bind"] and m == "POST":
            return "授权绑定快手账户"
        if len(sub) == 3 and sub[1] == "kuaishou-accounts":
            if m == "PUT":
                return "编辑快手授权账户"
            if m == "DELETE":
                return "解除快手账户授权"
        if len(sub) == 4 and sub[1] == "kuaishou-accounts" and sub[3] == "sync-advertisers" and m == "POST":
            return "同步快手账户广告主"
        if len(sub) == 4 and sub[1] == "kuaishou-accounts" and sub[3] == "refresh" and m == "POST":
            return "续期快手授权令牌"
        if len(sub) == 5 and sub[1] == "web-login" and sub[3] == "qr" and sub[4] == "start" and m == "POST":
            return "发起网页扫码登录"
        if sub == ["system", "kuaishou-oauth", "exchange"] and m == "POST":
            return "换取快手OAuth令牌"
        if sub == ["system", "kuaishou-oauth", "refresh"] and m == "POST":
            return "刷新快手OAuth令牌"
        if sub == ["system", "configs"] and m == "PUT":
            return "更新系统参数配置"

    resource_cn = RESOURCE_TYPE_LABELS.get(mod, "系统资源")
    if m == "POST":
        return f"操作{resource_cn}"
    if m in ("PUT", "PATCH"):
        return f"更新{resource_cn}"
    if m == "DELETE":
        return f"删除{resource_cn}"
    return action


def extract_audit_target_name(
    request_summary: dict[str, Any] | None,
    response_summary: dict[str, Any] | None,
) -> str | None:
    """Safely extract a human-readable target name (brand/user/account/room/group) for audit display."""
    sources: list[dict[str, Any]] = []
    if isinstance(request_summary, dict):
        body = request_summary.get("body")
        if isinstance(body, dict):
            sources.append(body)
    if isinstance(response_summary, dict):
        sources.append(response_summary)

    for src in sources:
        for key in ("name", "title", "account_name", "anchor_name", "label", "display_name", "username", "goods_name"):
            val = src.get(key)
            if isinstance(val, str):
                cleaned = val.strip()
                if cleaned and REDACTED not in cleaned and len(cleaned) <= 40:
                    return cleaned
    return None

SENSITIVE_KEYS: set[str] = {
    "password",
    "newpassword",
    "oldpassword",
    "passwordhash",
    "secret",
    "appsecret",
    "secretkey",
    "authcode",
    "token",
    "accesstoken",
    "refreshtoken",
    "tokenkey",
    "tokenid",
    "cookie",
    "cookies",
    "encryptedcookies",
    "authorization",
    "apikey",
    "key",
    "fernetkey",
    "webhookurl",
    "webhookurlencrypted",
    "secretencrypted",
    "jwtsecretkey",
}

BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
COOKIE_HEADER_PATTERN = re.compile(r"((?:Set-)?Cookie\s*:\s*)[^\r\n]+", re.IGNORECASE)
INLINE_KV_SECRET_PATTERN = re.compile(
    r"(\b(?:access_token|refresh_token|tokenKey|tokenId|app_secret|api_key|secret_key|secret|password|auth_code)\s*[:=]\s*)([^\s&;,\"']+)",
    re.IGNORECASE,
)


def _is_sensitive_key(key: str) -> bool:
    norm = key.strip().lower().replace("_", "").replace("-", "")
    if norm in SENSITIVE_KEYS:
        return True
    for marker in ("password", "secret", "token", "cookie", "authorization", "apikey"):
        if marker in norm:
            return True
    return False


def _sanitize_str(value: str) -> str:
    masked = BEARER_PATTERN.sub(rf"\1{REDACTED}", value)
    masked = COOKIE_HEADER_PATTERN.sub(rf"\1{REDACTED}", masked)
    masked = INLINE_KV_SECRET_PATTERN.sub(rf"\1{REDACTED}", masked)
    if len(masked) > 1000:
        return masked[:1000] + "...[TRUNCATED]"
    return masked


def sanitize_payload(data: Any, depth: int = 0) -> Any:
    """Recursively mask sensitive keys and Bearer/Cookie strings."""
    if depth > 12:
        return "[MAX_DEPTH]"
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = sanitize_payload(v, depth + 1)
        return sanitized
    if isinstance(data, list):
        return [sanitize_payload(item, depth + 1) for item in data[:100]]
    if isinstance(data, str):
        return _sanitize_str(data)
    return data


def sanitize_headers(headers: dict[str, str] | Any) -> dict[str, str]:
    result: dict[str, str] = {}
    for k, v in dict(headers).items():
        if _is_sensitive_key(str(k)):
            result[k] = REDACTED
        else:
            result[k] = _sanitize_str(str(v))
    return result


def _derive_action_and_resource(method: str, path: str) -> tuple[str, str, str | None]:
    parts = [p for p in path.split("/") if p]
    # Strip api/v1 prefix
    if len(parts) >= 2 and parts[0] == "api" and parts[1] == "v1":
        sub = parts[2:]
    else:
        sub = parts
    resource_type = sub[0] if sub else "system"
    resource_id: str | None = None
    for seg in sub[1:]:
        if seg.isdigit() or (len(seg) >= 6 and not seg.isalpha()):
            resource_id = seg
            break
    action = f"{method.lower()}:{'/'.join(sub) if sub else 'root'}"
    return action[:100], resource_type[:64], (resource_id[:128] if resource_id else None)


def record_audit_log(
    db: Session,
    *,
    user_id: int | None,
    username: str | None,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    method: str = "POST",
    path: str = "",
    ip_address: str | None = None,
    status_code: int = 200,
    request_summary: Any = None,
    response_summary: Any = None,
) -> AuditLog:
    entry = AuditLog(
        user_id=user_id,
        username=username,
        action=action[:100],
        resource_type=resource_type[:64],
        resource_id=resource_id[:128] if resource_id else None,
        method=method[:10],
        path=path[:255],
        ip_address=ip_address[:64] if ip_address else None,
        status_code=status_code,
        request_summary=sanitize_payload(request_summary if request_summary is not None else {}),
        response_summary=sanitize_payload(response_summary) if response_summary is not None else None,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


def _should_skip_audit_logging(method: str, path: str) -> bool:
    if (method or "").upper() != "POST":
        return False
    parts = [p for p in (path or "").split("/") if p]
    sub = parts[2:] if len(parts) >= 2 and parts[0] == "api" and parts[1] == "v1" else parts
    if not sub:
        return False
    if sub[0] in ("notifications", "announcements"):
        return sub == [sub[0], "read-all"] or (len(sub) == 3 and sub[2] == "read")
    return False


class AuditMiddleware(BaseHTTPMiddleware):
    """Automatically log all mutating /api/v1/* requests with sanitized payloads."""

    MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if (
            request.method not in self.MUTATING_METHODS
            or not request.url.path.startswith("/api/v1")
            or _should_skip_audit_logging(request.method, request.url.path)
        ):
            return await call_next(request)

        content_type = (request.headers.get("content-type") or "").lower()
        request_summary: dict[str, Any] = {}

        if "multipart/form-data" in content_type:
            # Never call request.json() or read raw binary bytes on multipart requests
            request_summary = {
                "multipart": True,
                "content_type": content_type,
                "content_length": request.headers.get("content-length"),
            }
        else:
            raw_body = await request.body()
            if raw_body:
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                    request_summary = {"body": sanitize_payload(parsed)}
                except Exception:
                    request_summary = {"raw_length": len(raw_body)}

        if request.query_params:
            request_summary["query"] = sanitize_payload(dict(request.query_params))

        # Extract actor from Bearer JWT if present (never reject request here)
        user_id: int | None = None
        username: str | None = None
        auth_header = request.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            raw_token = auth_header.split(" ", 1)[1].strip()
            try:
                claims = decode_access_token(raw_token)
                sub = claims.get("sub")
                user_id = int(sub) if sub is not None else None
                username = claims.get("username")
            except Exception:
                pass
        elif request.url.path == "/api/v1/auth/login" and isinstance(
            request_summary.get("body"), dict
        ):
            u = request_summary["body"].get("username")
            if isinstance(u, str):
                cleaned_u = u.strip()
                username = cleaned_u[:64] if cleaned_u else None

        response = await call_next(request)

        action, resource_type, resource_id = _derive_action_and_resource(
            request.method, request.url.path
        )
        client_ip = request.client.host if request.client else None

        db = SessionLocal()
        try:
            record_audit_log(
                db,
                user_id=user_id,
                username=username,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                method=request.method,
                path=request.url.path,
                ip_address=client_ip,
                status_code=response.status_code,
                request_summary=request_summary,
                response_summary={"status_code": response.status_code},
            )
        except Exception:
            db.rollback()
        finally:
            db.close()

        return response
