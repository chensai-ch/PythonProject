"""安全中间件:安全响应头 + 按客户端 IP 限流 + 可选 API Token 认证。

设计目标
1. 安全响应头:降低 XSS/点击劫持/内容嗅探 MIME 混淆风险。
2. 限流:保护会打外部 LLM、会跑工具、会写磁盘的昂贵端点,避免被刷爆成本或拖垮服务。
3. 认证:默认关闭;设置 API_AUTH_TOKEN 后所有 /api/* 请求需带令牌。

限流实现为进程内滑动窗口(简单、无外部依赖)。单实例部署足够;
多实例/容器横向扩容时应换成 Redis 等共享存储,否则每实例各自计数。
"""
import hmac
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# ---------- 安全响应头 ----------

# CSP:仅允许同源脚本/样式,禁止内联脚本,禁止被第三方 iframe 嵌套。
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Content-Security-Policy": _CSP,
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """给所有响应追加安全头。"""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        for k, v in _SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        # 接口返回可能含用户代码、分析结果与运行日志,禁止浏览器/代理缓存
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response


# ---------- 限流 ----------

class _SlidingWindowLimiter:
    """按 key 的滑动窗口计数。"""

    def __init__(self, limit: int, window_s: float):
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()
        self._last_cleanup = time.monotonic()

    def allow(self, key: str) -> tuple[bool, float]:
        """返回 (是否放行, 需等待秒数)。"""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > self.window_s:
                q.popleft()
            if len(q) >= self.limit:
                retry_after = self.window_s - (now - q[0]) if q else self.window_s
                return False, max(retry_after, 0.0)
            q.append(now)
            self._maybe_cleanup(now)
            return True, 0.0

    def _maybe_cleanup(self, now: float):
        """每 60 秒清理一次空队列,防止 key 无限增长。"""
        if now - self._last_cleanup < 60:
            return
        self._last_cleanup = now
        stale = [k for k, q in self._hits.items() if not q or now - q[-1] > self.window_s]
        for k in stale:
            self._hits.pop(k, None)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# 昂贵端点(调外部 LLM / 跑 Agent / 写磁盘):默认 60 秒 30 次
_EXPENSIVE = _SlidingWindowLimiter(_env_int("RATE_LIMIT_EXPENSIVE", 30), 60.0)
# 只读端点:默认 60 秒 120 次
_READ = _SlidingWindowLimiter(_env_int("RATE_LIMIT_READ", 120), 60.0)

_EXPENSIVE_PATHS = {
    "/api/analyze",
    "/api/agent/run",
    "/api/agent/stream",
    "/api/rag/upload",
}


def _client_ip(request) -> str:
    """取客户端 IP。

    默认只认真实的 request.client 地址,避免客户端伪造 X-Forwarded-For 绕过限流。
    部署在可信反向代理后时用 TRUST_PROXY 开启,值表示可信代理的跳数:
    1 表示最近一跳(单层 nginx),2 表示两层代理(CDN + nginx)。
    XFF 左侧可能由客户端随意填写,只能从右往左数可信跳数取地址。
    """
    trust = os.environ.get("TRUST_PROXY", "0")
    if trust.isdigit() and int(trust) > 0:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                idx = max(0, len(parts) - int(trust))
                return parts[idx]
    client = request.client
    return client.host if client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    """API 限流:超额返回 429 并带 Retry-After。"""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)

        limiter = _EXPENSIVE if path in _EXPENSIVE_PATHS else _READ
        allowed, retry_after = limiter.allow(f"{_client_ip(request)}:{path}")
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": f"请求过于频繁,请 {int(retry_after) + 1} 秒后重试"},
                headers={"Retry-After": str(int(retry_after) + 1)},
            )
        return await call_next(request)


# ---------- API Token 认证(可选) ----------

# 认证豁免路径:仅健康检查(供探活/监控用)。首页也需令牌,避免出现"能打开页面但所有功能都 401"的错觉。
_AUTH_EXEMPT = {"/health"}


def _auth_token() -> str:
    """读取期望令牌。空字符串表示认证功能未启用。"""
    return os.environ.get("API_AUTH_TOKEN", "").strip()


def _extract_token(request) -> str:
    """从请求中取令牌。

    支持三种来源:
    1. X-API-Token 头(推荐,API 客户端用)
    2. Authorization: Bearer <token>(标准 OAuth 风格)
    3. ?token= 查询参数(仅因为浏览器 EventSource 无法设置自定义头,SSE 需要)
    """
    header = request.headers.get("x-api-token", "")
    if header:
        return header.strip()
    authz = request.headers.get("authorization", "")
    if authz.lower().startswith("bearer "):
        return authz[7:].strip()
    return request.query_params.get("token", "").strip()


class ApiTokenMiddleware(BaseHTTPMiddleware):
    """可选 API Token 认证。

    未设置 API_AUTH_TOKEN 时完全放行(默认行为,不影响本地使用);
    设置后,所有非豁免路径(含静态资源)都必须携带正确令牌。
    """

    async def dispatch(self, request, call_next):
        expected = _auth_token()
        if not expected:
            return await call_next(request)

        path = request.url.path
        if path in _AUTH_EXEMPT or path.startswith("/static/"):
            return await call_next(request)

        provided = _extract_token(request)
        # 常量时间比较,避免通过响应时间猜测令牌
        if not provided or not hmac.compare_digest(provided, expected):
            return JSONResponse(
                status_code=401,
                content={"detail": "未授权:缺少或错误的访问令牌"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)


# ---------- 日志脱敏 ----------

class TokenMaskFilter(logging.Filter):
    """把访问日志 URL 中的 ?token=xxx 替换为 ?token=***。

    EventSource 无法设置请求头,只能把令牌放进查询参数;若不脱敏,
    uvicorn 的 access log 会把访问令牌原文落盘(日志分享/巡检时会泄露)。
    """

    _PATTERN = re.compile(r"(token=)([^&\s\"']+)")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                self._PATTERN.sub(r"\1***", a) if isinstance(a, str) else a
                for a in record.args
            )
        elif isinstance(record.msg, str):
            record.msg = self._PATTERN.sub(r"\1***", record.msg)
        return True


def install_log_redaction() -> None:
    """给 uvicorn 访问日志挂上令牌脱敏过滤器(重复调用无副作用)。"""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, TokenMaskFilter) for f in access_logger.filters):
        access_logger.addFilter(TokenMaskFilter())
