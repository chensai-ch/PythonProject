"""API 层统一错误处理。

- RequestValidationError → 用户可读的中文 422 消息
- 未捕获异常 → 记录完整堆栈,对外只返回通用 500 消息(不泄露实现细节)
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.services import stats

logger = logging.getLogger(__name__)

_PYDANTIC_ERROR_MAP = {
    "missing": "缺少必填字段",
    "string_too_short": "内容过短",
    "string_too_long": "内容过长",
    "type_error": "类型错误",
    "value_error": "值错误",
    "greater_than": "值需大于指定值",
    "less_than": "值需小于指定值",
    "greater_than_equal": "值需大于等于指定值",
    "less_than_equal": "值需小于等于指定值",
    "enum": "取值不合法",
    "extra_forbidden": "不允许的额外字段",
}


async def _validation_exception_handler(request: Request, exc: RequestValidationError):
    """把 Pydantic 校验错误转成用户可读的中文消息。"""
    try:
        body = await request.json()
        mode = body.get("mode", "validate") if isinstance(body, dict) else "validate"
        task_id = body.get("task_id") if isinstance(body, dict) else None
    except Exception:
        mode, task_id = "validate", None
    stats.record(mode, elapsed_ms=0, error=True)
    messages = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err.get("loc", ()) if p != "body") or "请求体"
        etype = err.get("type", "")
        msg = _PYDANTIC_ERROR_MAP.get(etype, err.get("msg", "参数错误"))
        if field == "code":
            if etype == "string_too_long":
                msg = f"代码过长(最多 10000 字符),当前 {len(err.get('input', ''))} 字符"
            elif etype == "string_too_short":
                msg = "代码不能为空"
        elif field == "target_language":
            msg = "代码转语言模式必须指定目标语言"
        messages.append(f"{field}: {msg}")
    payload = {"detail": "; ".join(messages), "code": "INPUT_INVALID"}
    if task_id:
        payload["task_id"] = task_id
    return JSONResponse(status_code=422, content=payload)


async def _unhandled_exception_handler(request: Request, exc: Exception):
    """兜底异常处理器:记录完整 stack trace,返回通用错误消息。"""
    logger.exception(f"未处理异常 {request.method} {request.url.path}: {type(exc).__name__}: {exc}")
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误,请稍后重试或检查服务日志", "code": "INTERNAL"},
    )


def install_error_handlers(app: FastAPI) -> None:
    """注册 422 友好化与 500 兜底处理器。"""
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
