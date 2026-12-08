"""FastAPI 应用入口。

挂载静态资源、模板引擎、API 路由,提供首页渲染。
后续接入代码大模型时只需替换 services/llm_service.py 的实现。

加固:
- CORSMiddleware (本地开发放行全部 origins,生产需收紧)
- 全局 ExceptionHandler (兜底 500,不泄露 stack trace)
- logging.basicConfig (uvicorn 之外的业务日志统一格式)
"""
import logging
import os
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# 先加载 .env,再导入依赖环境变量的模块
from src.config import load_env

load_env()

from src.api.errors import install_error_handlers
from src.api.routes import router as api_router
from src.api.rag_routes import router as rag_router
from src.api.agent_routes import router as agent_router
from src.api.llm_routes import router as llm_router
from src.security import (
    ApiTokenMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    install_log_redaction,
)

# ---------- logging ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
# SSE 需要把令牌放在查询参数里,访问日志必须脱敏,避免令牌原文落盘
install_log_redaction()
logger = logging.getLogger("app")

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title="AI Code Assistant", version="0.3.0")

# ---------- 错误处理 ----------
# 422 参数错误友好化 + 500 兜底(不泄露 stack trace)
install_error_handlers(app)

# ---------- CORS ----------
# 默认同源(不放开跨域)。如需前端独立域名访问,设置 CORS_ORIGINS=逗号分隔的域名白名单。
_origins_env = os.environ.get("CORS_ORIGINS", "").strip()
_allow_origins = [o.strip() for o in _origins_env.split(",") if o.strip()]
# 安全提示:allow_origins=["*"] 与 allow_credentials=True 组合是危险配置(CORS 规范也禁止),
# 因此仅在白名单为空时放行通配且关闭 credentials。
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allow_origins or ["*"],
    allow_credentials=bool(_allow_origins),
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)

# ---------- 安全中间件 ----------
# 注意:Starlette 中间件按"后添加先执行"包装。
# 执行顺序:ApiToken → RateLimit → SecurityHeaders → 业务 → 响应回写安全头
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(ApiTokenMiddleware)

# 公网隧道带宽有限:JS/CSS 压缩后传输体积可降约 70%
app.add_middleware(GZipMiddleware, minimum_size=500)

# ---------- 请求计时中间件 ----------
@app.middleware("http")
async def request_timer(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    # 只记录 API 请求,忽略静态资源和模板
    if request.url.path.startswith("/api/"):
        logger.info(f"{request.method} {request.url.path} → {response.status_code} ({elapsed_ms}ms)")
    # 静态资源带版本号查询参数,可安全长缓存;公网访问时避免每次重新下载
    if request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=604800")
    return response

# ---------- 静态资源 ----------
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

# Jinja2 模板
templates = Jinja2Templates(directory=BASE_DIR / "templates")

# 前端脚本合并:公网隧道 RTT 较高时,5 个脚本请求合并为 1 个可显著缩短首屏时间
_BUNDLE_FILES = ("markdown.js", "agent.js", "settings.js", "app.js")


@app.get("/bundle.js")
async def bundle_js():
    """按固定顺序拼接前端脚本,内容不变时可被浏览器长缓存。"""
    content = "\n".join(
        (BASE_DIR / "static" / "js" / name).read_text(encoding="utf-8")
        for name in _BUNDLE_FILES
    )
    return Response(
        content,
        media_type="application/javascript",
        headers={"Cache-Control": "public, max-age=604800"},
    )

# API 路由
app.include_router(api_router, prefix="/api")
app.include_router(rag_router, prefix="/api")
app.include_router(agent_router, prefix="/api")
app.include_router(llm_router, prefix="/api")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """首页:项目网页版入口(文本工具合集)。"""
    return templates.TemplateResponse(request, "tools.html", {})


@app.get("/assistant", response_class=HTMLResponse)
async def assistant(request: Request):
    """AI 编程助手主界面。"""
    return templates.TemplateResponse(request, "index.html", {})


@app.get("/health")
async def health():
    return {"status": "ok", "version": app.version}
