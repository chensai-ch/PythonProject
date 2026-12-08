"""Agent HTTP 接口:把 Harness 的 run 暴露给前端。

POST /api/agent/run     → 阻塞式 RunLog JSON(原有)
GET  /api/agent/stream  → SSE 流式,逐步 yield step event + 最终 complete event
GET  /api/agent/tools  → 列出所有工具 Schema
GET  /api/agent/logs    → 列出最近 N 次 run 日志

SSE 协议(每个事件一行 JSON,用 event: 区分类型):
  event: step    → 每个 step 完成立即推送,data=RunStep.to_dict()
  event: status  → 最终 run 结束时推送,data=含完整 RunLog
  event: error   → 异常,data={"message": "..."}

SSE endpoint 内部用 threading.Queue 桥接:
  1) harness.run() 在后台线程池执行
  2) on_step 回调(可能跨线程) → threading.Queue.put_nowait (线程安全)
  3) async generator 用 asyncio.to_thread(queue.get) 从 Queue 取事件
"""
import asyncio
import json
import threading
from queue import Queue as ThreadQueue
from typing import AsyncGenerator

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.agent import Harness, HarnessConfig, list_tools, list_run_logs, get_run_log, RunStep

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentRunRequest(BaseModel):
    goal: str = Field(..., min_length=1, max_length=500, description="Agent 目标/任务描述")
    max_steps: int = Field(8, ge=1, le=20)
    max_total_time_s: float = Field(30.0, ge=1.0, le=120.0)


@router.post("/run")
async def agent_run(req: AgentRunRequest):
    """运行一次 Agent,返回 RunLog JSON。阻塞直到完成(一般 <2 秒)。"""
    cfg = HarnessConfig(
        max_steps=req.max_steps,
        max_total_time_s=req.max_total_time_s,
        use_real_llm=False,
        log_dir="exp6_runs",
    )
    harness = Harness(cfg)
    try:
        # run_async 内部用 asyncio.to_thread:避免同步 run() 阻塞事件循环
        log = await harness.run_async(req.goal)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Agent 运行异常: {e}")
    return log.to_dict()


def _step_to_dict(s: RunStep) -> dict:
    return {
        "step_index": s.step_index,
        "action": s.action,
        "tool_name": s.tool_name,
        "tool_params": s.tool_params,
        "tool_result": s.tool_result,
        "model_latency_ms": round(s.model_latency_ms, 1),
        "error": s.error,
        "timestamp": round(s.timestamp, 3),
    }


@router.get("/stream")
async def agent_stream(
    goal: str = Query(..., min_length=1, max_length=500, description="Agent 目标"),
    max_steps: int = Query(8, ge=1, le=20),
    max_total_time_s: float = Query(30.0, ge=1.0, le=120.0),
) -> StreamingResponse:
    """SSE 流式 Agent 运行:每完成一步立即推送 step 事件,最后推 status 事件。

    线程安全桥接:
    - harness.run() 在默认 asyncio.to_thread 线程池执行
    - on_step 回调(可能被多个工作线程触发)直接调 threading.Queue.put_nowait
    - generator 用 asyncio.to_thread(queue.get) 取事件,不阻塞事件循环
    """
    queue: ThreadQueue = ThreadQueue()

    def on_step(step: RunStep):
        # threading.Queue.put_nowait 是线程安全的,可跨线程调用
        try:
            queue.put_nowait(("step", _step_to_dict(step)))
        except Exception:
            pass  # Queue 满/异常不影响主循环

    cfg = HarnessConfig(
        max_steps=max_steps,
        max_total_time_s=max_total_time_s,
        use_real_llm=False,
        log_dir="exp6_runs",
        on_step=on_step,
    )
    harness = Harness(cfg)

    async def _run_and_put_final():
        try:
            # run() 本身是同步的,to_thread 放进默认线程池
            log = await asyncio.to_thread(harness.run, goal)
            queue.put_nowait(("status", log.to_dict()))
        except Exception as e:
            queue.put_nowait(("error", {"message": str(e)}))

    # 启动 Agent 后台任务
    task = asyncio.create_task(_run_and_put_final())

    async def generate() -> AsyncGenerator[str, None]:
        try:
            while True:
                # 把阻塞 queue.get 放进线程池,不阻塞事件循环
                event_type, payload = await asyncio.wait_for(
                    asyncio.to_thread(queue.get),
                    timeout=max_total_time_s + 5,
                )

                yield f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

                if event_type in ("status", "error"):
                    break
        except asyncio.TimeoutError:
            yield f"event: error\ndata: {json.dumps({'message': 'Agent 运行超时'}, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                # 客户端断开(关弹窗/断网)时:先用停止信号让循环在下一步前退出,
                # 再取消协程,避免后台线程空跑到总时限。
                harness.stop("client_disconnected")
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",   # 防止 nginx 缓冲 SSE
        },
    )


@router.get("/tools")
async def agent_tools():
    """返回所有已注册工具的 Schema。"""
    return [
        {
            "name": t.name,
            "description": t.description,
            "params": [
                {
                    "name": p.name,
                    "type": p.type,
                    "required": p.required,
                    "min_val": p.min_val,
                    "max_val": p.max_val,
                    "min_len": p.min_len,
                    "max_len": p.max_len,
                    "allowed": p.allowed,
                }
                for p in t.params
            ],
            "read_only": t.read_only,
            "needs_confirmation": t.needs_confirmation,
            "timeout_s": t.timeout_s,
        }
        for t in list_tools()
    ]


@router.get("/logs")
async def agent_logs(limit: int = 10):
    """列出最近 N 次 run 日志的摘要。"""
    limit = max(1, min(limit, 50))
    # 直接把 limit 交给 list_run_logs:只解析最近的日志文件,不再全量读盘
    return list_run_logs(limit=limit)


@router.get("/logs/{run_id}")
async def agent_log_detail(run_id: str):
    """读取单次运行的完整日志。

    run_id 会先经严格格式校验再拼文件路径,防止路径穿越;非法或不存在的
    run_id 统一返回 404,避免泄露文件系统信息。
    """
    log = await asyncio.to_thread(get_run_log, run_id)
    if log is None:
        raise HTTPException(status_code=404, detail="运行记录不存在或 run_id 不合法")
    return log
