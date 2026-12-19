# -*- coding: utf-8 -*-
"""接入层安全：令牌校验、租户解析、限流。

- 令牌：设置 COMPLIANCE_AUTH_TOKEN 后，/api 请求需携带 X-Auth-Token 或 Authorization: Bearer
- 租户：X-Tenant-Id 头（或 tenant 查询参数），必须属于已开通试点租户
- 限流：按客户端 IP 做每分钟请求数限制（进程内令牌桶，生产可替换为 Redis）
"""

import threading
import time
from collections import deque

from app.errors import ApiError
from config import AUTH_TOKEN, DEFAULT_TENANT, RATE_LIMIT_PER_MIN, TENANTS


class RequestContext:
    def __init__(self, tenant_id, tenant_name, user_id, client_ip, authenticated):
        self.tenant_id = tenant_id
        self.tenant_name = tenant_name
        self.user_id = user_id
        self.client_ip = client_ip
        self.authenticated = authenticated

    def to_dict(self):
        return {
            "tenant_id": self.tenant_id,
            "tenant_name": self.tenant_name,
            "user_id": self.user_id,
            "client_ip": self.client_ip,
            "authenticated": self.authenticated,
        }


class RateLimiter:
    def __init__(self, limit_per_min):
        self.limit = max(1, limit_per_min)
        self._hits = {}
        self._lock = threading.Lock()

    def check(self, key):
        now = time.time()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > 60:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(60 - (now - bucket[0])))
                raise ApiError(429, "RATE_LIMITED", "请求过于频繁，请 %d 秒后重试" % retry_after)
            bucket.append(now)


LIMITER = RateLimiter(RATE_LIMIT_PER_MIN)


def _extract_token(headers, query):
    token = headers.get("x-auth-token") or query.get("token")
    if token:
        return token
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def resolve_context(headers, query, client_ip):
    token = _extract_token(headers, query)
    authenticated = False
    if AUTH_TOKEN:
        if token != AUTH_TOKEN:
            raise ApiError(401, "UNAUTHORIZED", "缺少或错误的安全令牌")
        authenticated = True

    tenant_id = headers.get("x-tenant-id") or query.get("tenant") or DEFAULT_TENANT
    if tenant_id not in TENANTS:
        raise ApiError(403, "TENANT_FORBIDDEN", "未开通的租户：%s" % tenant_id)
    user_id = (headers.get("x-user-id") or query.get("user") or "compliance.user").strip()[:64]
    if not user_id:
        user_id = "compliance.user"
    return RequestContext(tenant_id, TENANTS[tenant_id]["name"], user_id, client_ip, authenticated)
