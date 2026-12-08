"""API 路由:接收代码分析请求,转发到 LLM 服务。

实验8 起,一次请求同时是一个可追踪的任务:
- task_id 由前端生成,后端回传,用于丢弃迟到结果与拦截重复提交;
- 状态从 waiting → processing → success / failed / cancelled 记录到 logs/tasks.jsonl;
- 取消只标记意图,不中止已发出的模型请求,迟到结果按标记丢弃。
"""
import time

from fastapi import APIRouter, HTTPException

from src.api.schemas import AnalyzeRequest, AnalyzeResponse, AnalysisMode
from src.services import code_precheck, output_check, output_normalize, stats, task_log
from src.services import llm_client, prompt_guard, redact
from src.services.llm_service import LlmService

router = APIRouter(tags=["analyze"])

llm = LlmService()


def _task_error(status_code: int, code: str, message: str, task_id: str | None = None):
    detail = {"message": message, "code": code}
    if task_id:
        detail["task_id"] = task_id
    return HTTPException(status_code=status_code, detail=detail)


@router.get("/languages")
async def list_languages():
    return {"languages": llm.supported_languages()}


@router.get("/bootstrap")
async def bootstrap():
    """首屏初始化:语言列表 + 会话统计合并返回,减少公网访问的往返次数。"""
    return {"languages": llm.supported_languages(), "stats": stats.get_stats()}


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze(req: AnalyzeRequest):
    t0 = time.perf_counter()
    # Pydantic 已把 mode 统一成枚举,直接取 value 用于统计
    mode_val = req.mode.value
    task_id = req.task_id

    if task_id and not task_log.begin(task_id, mode_val):
        raise _task_error(409, "TASK_DUPLICATE", "相同任务编号正在处理中,请勿重复提交", task_id)

    try:
        if req.mode == AnalysisMode.CONVERT and not req.target_language:
            raise _task_error(400, "TARGET_REQUIRED", "convert 模式需要提供 target_language", task_id)

        if task_id:
            task_log.set_state(task_id, "processing")

        # 本地离线预检:先做结构提取与规则扫描,再把线索交给模型
        t_pre = time.perf_counter()
        code = code_precheck.normalize_code(req.code)
        precheck = code_precheck.analyze(code, req.language)
        precheck_ms = int((time.perf_counter() - t_pre) * 1000)

        result, rag_sources, usage = await llm.analyze(
            code=code, language=req.language,
            mode=req.mode, target_language=req.target_language,
            precheck=precheck, return_usage=True,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        # round2: 结构兜底——补齐缺失的必需小节(不编造内容,只加显式占位)
        result = output_normalize.normalize(mode_val, result)

        warnings = output_check.check(mode_val, result)

        # 安全可见性:让用户知道哪些内容被处理过,而不是静默修改
        _, redaction = redact.mask_text(code)
        if redaction:
            warnings.append({
                "code": "SENSITIVE_REDACTED",
                "message": f"发送给模型前已脱敏 {redact.summarize(redaction)},原始值未离开本机",
            })
        injection = prompt_guard.inspect(req.code)
        # 间接注入:检索到的外部资料同样可能夹带指令,命中时一并提示
        doc_injection = []
        for src in (rag_sources or []):
            doc_injection.extend(prompt_guard.inspect(src.get("content", ""), limit=2))
        if injection or doc_injection:
            where = "用户输入" if injection and not doc_injection else (
                "检索资料" if doc_injection and not injection else "用户输入与检索资料")
            labels = prompt_guard.labels(injection + doc_injection)
            warnings.append({
                "code": "PROMPT_INJECTION",
                "message": f"{where}中检测到疑似提示注入指令({labels}),已按普通素材处理",
            })
        leaked = prompt_guard.detect_leak(result)
        if leaked:
            warnings.append({
                "code": "OUTPUT_LEAK",
                "message": "结果中出现疑似系统提示内容,已标记为不可直接使用,请人工核验",
            })

        if not llm_client.is_available():
            warnings.insert(0, {
                "code": "MODEL_UNAVAILABLE",
                "message": "未配置可用的模型服务,当前为本地规则降级结果,需人工核验",
            })
        elif output_check.is_fallback(result):
            warnings.insert(0, {
                "code": "MODEL_FALLBACK",
                "message": "模型服务暂不可用,当前结果为本地规则降级输出,需人工核验",
            })

        cancelled = bool(task_id) and task_log.is_cancelled(task_id)
        if task_id:
            task_log.finish(
                task_id, "cancelled" if cancelled else "success", elapsed_ms,
                warnings=len(warnings), late_result=cancelled,
            )
        if cancelled:
            raise _task_error(409, "TASK_CANCELLED", "任务已取消,迟到的模型结果已丢弃", task_id)

        stats.record(mode_val, elapsed_ms, error=False)
        return AnalyzeResponse(
            mode=req.mode,
            result=result,
            elapsed_ms=elapsed_ms,
            rag_sources=rag_sources,
            precheck=code_precheck.summarize(precheck, precheck_ms),
            task_id=task_id,
            state="success",
            warnings=warnings,
            usage=usage or None,
        )
    except HTTPException as exc:
        if task_id and isinstance(exc.detail, dict) and exc.detail.get("code") != "TASK_CANCELLED":
            task_log.finish(task_id, "failed", int((time.perf_counter() - t0) * 1000),
                            error=exc.detail.get("code"))
        raise
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        stats.record(mode_val, elapsed_ms, error=True)
        if task_id:
            task_log.finish(task_id, "failed", elapsed_ms, error=type(exc).__name__)
        raise


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    """标记取消。不中止已发出的模型调用,迟到结果会被丢弃。"""
    if not task_log.cancel(task_id):
        raise _task_error(404, "TASK_NOT_FOUND", "任务不存在或已结束", task_id)
    return {"task_id": task_id, "state": "cancelled", "note": "仅停止界面等待,模型调用可能仍在继续"}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str):
    snap = task_log.snapshot(task_id)
    if not snap:
        raise _task_error(404, "TASK_NOT_FOUND", "没有该任务的记录", task_id)
    return snap


@router.get("/stats")
async def get_stats():
    return stats.get_stats()
