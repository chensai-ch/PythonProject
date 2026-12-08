"""Agent 运行时 Harness:驱动 Agent 循环、执行工具、记录日志。

实验6要求的控制点:
- 最大执行步数(每出一个 tool_call 算一步)
- 每步模型超时 + 工具超时 + 总运行时限
- 停止控制:外部可随时终止
- 人工确认:needs_confirmation=True 的工具执行前问用户
- 失败处理:工具错误/超时回传给模型做有限次修正
- 可观测性:每次 run 一个 json 日志

循环图(ASCII):

        ┌─────────────────────────────────┐
        │           用户给目标            │
        └───────────────┬─────────────────┘
                        │
                        ▼
   ┌─────────────────────────────────────────────┐
   │  step_count < max_steps ? 总时限未到 ?      │─否→ 结束(steps_exceeded|timeout)
   └─────────────────────┬───────────────────────┘
                         │是
                         ▼
   ┌────────────────────────────────────────────┐
   │  模型调用(system + 历史消息)               │
   │  - 模型超时 → 记 error,尝试下一轮(可选)    │
   └────────────────────┬───────────────────────┘
                        │
                        ▼
   ┌─────────────────────────────────────────────┐
   │  解析模型输出 → action                       │─final→ 结束(completed)
   └──────────────┬──────────────────────────────┘
                  │tool_call
                  ▼
   ┌──────────────────────────────────────────────┐
   │  参数校验(validate_and_coerce)              │─失败→ 回传 param_error 给模型
   └─────────────────────┬────────────────────────┘
                         │合法
                         ▼
   ┌──────────────────────────────────────────────┐
   │  人工确认(needs_confirmation 工具)          │─拒绝→ 回传 rejected 给模型
   └─────────────────────┬────────────────────────┘
                         │通过
                         ▼
   ┌──────────────────────────────────────────────┐
   │  执行工具(带 timeout)                       │
   │  - 正常 → status=ok                         │
   │  - 超时 → status=timeout                    │
   │  - 异常 → status=error                      │
   └─────────────────────┬────────────────────────┘
                         │
                         ▼
   ┌──────────────────────────────────────────────┐
   │  把工具结果作为一条 role=tool 消息            │
   │  追加到历史,回到循环开头                     │
   └──────────────────────────────────────────────┘
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from src.agent.model import AgentMessage, AgentModel, ModelParseError, build_system_prompt
from src.agent.tools import (
    ToolNotFoundError,
    ToolParamError,
    ToolSchema,
    ToolExecutionError,
    execute_tool,
    list_tools,
)


# ---------- Harness 配置 ----------

@dataclass
class HarnessConfig:
    max_steps: int = 10                # 最多执行步数(tool_call 算一步,final 不算)
    max_total_time_s: float = 60.0     # 总运行时限
    per_model_call_s: float = 15.0     # 模型单次调用超时
    max_tool_retries: int = 2          # 同一工具失败后最多重试次数(含模型自动换参数)
    log_dir: str = "exp6_runs"         # 运行日志目录
    max_log_files: int = 200           # 日志目录最多保留文件数(<=0 表示不清理)
    use_real_llm: bool = False
    on_step: Optional[Callable[[RunStep], None]] = None   # 每步完成后的回调(SSE 场景用)


# ---------- 运行结果 ----------

@dataclass
class RunStep:
    """单步记录。"""
    step_index: int
    action: str = ""                   # "tool_call" | "final" | "parse_error" | "stop"
    tool_name: Optional[str] = None
    tool_params: Optional[dict] = None
    tool_result: Optional[dict] = None
    model_latency_ms: float = 0.0
    model_output_raw: str = ""
    error: Optional[str] = None
    timestamp: float = field(default_factory=time.time)


@dataclass
class RunLog:
    run_id: str
    goal: str
    start_ts: float
    end_ts: float = 0.0
    total_time_s: float = 0.0
    steps: list[RunStep] = field(default_factory=list)
    final_answer: str = ""
    status: str = "running"           # completed | steps_exceeded | timeout | parse_error | stop | error
    status_reason: str = ""
    tools_used: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "goal": self.goal,
            "status": self.status,
            "status_reason": self.status_reason,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "total_time_s": round(self.total_time_s, 2),
            "final_answer": self.final_answer,
            "tools_used": self.tools_used,
            "steps": [
                {
                    "step_index": s.step_index,
                    "action": s.action,
                    "tool_name": s.tool_name,
                    "tool_params": s.tool_params,
                    "tool_result": s.tool_result,
                    "model_latency_ms": round(s.model_latency_ms, 1),
                    "error": s.error,
                    "timestamp": round(s.timestamp, 3),
                }
                for s in self.steps
            ],
        }


# ---------- 停止信号 ----------

class StopSignal:
    """外部停止控制。线程安全,每次 run 新建一个。"""

    def __init__(self):
        self._event = threading.Event()
        self.reason = ""

    def request(self, reason: str = "external"):
        self.reason = reason
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()


# ---------- Harness 核心 ----------

class Harness:
    def __init__(self, config: HarnessConfig | None = None):
        self.config = config or HarnessConfig()
        self.model = AgentModel(use_real_llm=self.config.use_real_llm)
        self._stop: Optional[StopSignal] = None

    # ---- 外部 API ----

    def stop(self, reason: str = "external"):
        """请求当前 run 停止。"""
        if self._stop:
            self._stop.request(reason)

    def _append_step(self, step: RunStep):
        """追加一步并触发 on_step 回调(SSE 等场景用)。"""
        step.timestamp = time.time()
        log_ref = self._current_log
        if log_ref is not None:
            log_ref.steps.append(step)
        if self.config.on_step is not None:
            try:
                self.config.on_step(step)
            except Exception:
                pass  # 回调异常不能影响主循环

    async def run_async(self, goal: str,
                        confirmation_callback: Optional[Callable[[ToolSchema, dict], bool]] = None,
                        extra_system_prompt: str = "") -> RunLog:
        """异步版 run:放到线程池里执行,不阻塞 FastAPI 事件循环。
        on_step 回调仍然是同步的,SSE endpoint 应该用 queue + asyncio.to_thread 桥接。
        """
        return await asyncio.to_thread(self.run, goal, confirmation_callback, extra_system_prompt)

    def run(self, goal: str,
            confirmation_callback: Optional[Callable[[ToolSchema, dict], bool]] = None,
            extra_system_prompt: str = "") -> RunLog:
        """跑一个完整 Agent 循环,返回 RunLog。

        confirmation_callback: 对 needs_confirmation=True 的工具,在执行前调用,
            返回 True 才执行,返回 False 则回传 rejected 结果。
        """
        run_id = f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        self._stop = StopSignal()
        self.model.reset()

        log = RunLog(run_id=run_id, goal=goal, start_ts=time.time())
        self._current_log = log

        # 1. 初始化消息历史
        messages: list[AgentMessage] = []
        messages.append(AgentMessage(
            role="system",
            content=build_system_prompt() + ("\n\n" + extra_system_prompt if extra_system_prompt else ""),
        ))
        messages.append(AgentMessage(role="user", content=goal))

        tool_call_count: dict[str, int] = {}  # 每个工具的调用次数

        try:
            while len(log.steps) < self.config.max_steps:
                # -- 停止检查 --
                if self._stop.is_set():
                    log.status = "stop"
                    log.status_reason = self._stop.reason
                    log.final_answer = f"Agent 被外部停止({self._stop.reason})。已执行 {len(log.steps)} 步。"
                    break

                # -- 总时限检查 --
                elapsed = time.time() - log.start_ts
                if elapsed > self.config.max_total_time_s:
                    log.status = "timeout"
                    log.status_reason = f"总运行时限 {self.config.max_total_time_s}s 到达"
                    log.final_answer = f"超时:已运行 {elapsed:.1f}s,超过上限。"
                    break

                step_idx = len(log.steps)

                # -- 模型调用(带 timeout) --
                from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

                t0 = time.perf_counter()
                parsed: Optional[dict] = None
                latency_ms = 0.0

                try:
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(self.model.call, list(messages))
                        parsed, latency_ms = future.result(timeout=self.config.per_model_call_s)
                except FutureTimeout:
                    self._append_step(RunStep(
                        step_index=step_idx, action="parse_error",
                        error=f"模型调用超时({self.config.per_model_call_s}s)",
                    ))
                    log.status = "timeout"
                    log.status_reason = f"模型调用超时({self.config.per_model_call_s}s)"
                    log.final_answer = f"模型调用超时({self.config.per_model_call_s}s),Agent 已停止。已执行 {len(log.steps)} 步。"
                    break
                except Exception as e:
                    self._append_step(RunStep(
                        step_index=step_idx, action="parse_error",
                        error=f"模型调用异常: {type(e).__name__}: {e}",
                    ))
                    # 直接继续下一轮,让模型有机会修正
                    messages.append(AgentMessage(
                        role="tool",
                        content=json.dumps({"status": "error", "tool": "__model__",
                                            "message": f"模型调用异常: {e}"},
                                           ensure_ascii=False),
                    ))
                    continue

                step = RunStep(step_index=step_idx, model_latency_ms=latency_ms)

                # -- 解析出 action --
                action = parsed.get("action", "")
                if action == "final":
                    answer = parsed.get("answer", "")
                    step.action = "final"
                    self._append_step(step)
                    log.final_answer = answer
                    log.status = "completed"
                    break

                if action != "tool_call":
                    step.action = "parse_error"
                    step.error = f"未知 action: {action}"
                    self._append_step(step)
                    messages.append(AgentMessage(
                        role="tool",
                        content=json.dumps({"status": "error", "message": f"未知 action '{action}',只允许 tool_call 或 final"},
                                           ensure_ascii=False),
                    ))
                    continue

                # -- 工具调用 --
                tool_name = parsed.get("tool", "")
                params = parsed.get("params", {})
                step.action = "tool_call"
                step.tool_name = tool_name
                step.tool_params = params

                # 次数统计
                tool_call_count[tool_name] = tool_call_count.get(tool_name, 0) + 1
                if tool_name not in log.tools_used:
                    log.tools_used.append(tool_name)

                # 执行工具(含参数校验、人工确认、timeout)
                result = execute_tool(tool_name, params, confirmation_callback)
                step.tool_result = result

                # 追加到历史:assistant 先记 tool_call,tool 记结果
                messages.append(AgentMessage(
                    role="assistant",
                    content=json.dumps(parsed, ensure_ascii=False),
                    extra={"tool_name": tool_name},
                ))
                messages.append(AgentMessage(
                    role="tool",
                    content=json.dumps(result, ensure_ascii=False),
                ))

                self._append_step(step)

            else:
                # while 正常退出 → max_steps 到达
                log.status = "steps_exceeded"
                log.status_reason = f"达到 max_steps={self.config.max_steps}"
                # 尝试拿最后一条 tool 结果做个汇总
                log.final_answer = f"Agent 已达到最大步数 {self.config.max_steps}。已调用工具: {', '.join(log.tools_used) or '无'}。"

        except Exception as e:
            log.status = "error"
            log.status_reason = f"未捕获异常: {type(e).__name__}: {e}"
            log.final_answer = f"运行异常: {e}"

        log.end_ts = time.time()
        log.total_time_s = log.end_ts - log.start_ts

        # 2. 写日志文件
        self._save_log(log)

        return log

    # ---- 内部 ----

    def _save_log(self, log: RunLog):
        try:
            log_dir = Path(self.config.log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            path = log_dir / f"{log.run_id}.json"
            # 先写临时文件再原子替换:避免进程中断时留下被截断的 JSON,
            # 导致 list_run_logs / get_run_log 解析失败、历史记录"凭空消失"
            payload = json.dumps(log.to_dict(), ensure_ascii=False, indent=2)
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
            self._prune_logs(log_dir)
        except Exception:
            pass   # 日志写失败不影响 run 结果

    def _prune_logs(self, log_dir: Path):
        """只保留最近 max_log_files 份运行日志,避免磁盘被无限填充。

        默认保留 200 份(每份约几十 KB),防止长期运行或高频调用把磁盘打满。
        """
        keep = self.config.max_log_files
        if keep <= 0:
            return
        files = sorted(
            log_dir.glob("*.json"),
            # mtime 精度只到秒时同名序仍不确定,叠加文件名保证排序稳定
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass


# ---------- 便捷函数 ----------

def confirm_with_prompt(schema: ToolSchema, params: dict) -> bool:
    """终端交互:显示工具名、参数,问 y/n。实验环境用。"""
    print(f"\n[需人工确认] 工具: {schema.name}")
    print(f"  用途: {schema.description}")
    print(f"  参数: {params}")
    while True:
        resp = input("  执行? (y/N): ").strip().lower()
        if resp in ("y", "yes"):
            return True
        if resp in ("n", "no", ""):
            return False
        print("  请输入 y 或 n")


# run_id 形如 run_20261103_103436_0d1781,固定格式才能安全地拼文件路径
_RUN_ID_RE = re.compile(r"run_\d{8}_\d{6}_[0-9a-f]{6}")


def list_run_logs(log_dir: str = "exp6_runs", limit: Optional[int] = None) -> list[dict]:
    """列出 run 日志的摘要,按时间从旧到新排列。

    limit>0 时只解析最近 limit 份:先按 mtime 倒序挑文件再反转,
    避免日志积累到上限(默认 200 份)后每次都全量读盘解析。
    """
    logs_dir = Path(log_dir)
    if not logs_dir.is_dir():
        return []
    files = list(logs_dir.glob("run_*.json"))
    if limit is not None and limit > 0 and len(files) > limit:
        def _mtime(p: Path) -> tuple[float, str]:
            try:
                return (p.stat().st_mtime, p.name)
            except OSError:
                return (0.0, p.name)
        files = sorted(files, key=_mtime, reverse=True)[:limit]
        files.reverse()   # 恢复「旧 → 新」顺序,与全量模式一致
    else:
        files = sorted(files)

    results = []
    for f in files:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            results.append({
                "run_id": obj["run_id"],
                "status": obj["status"],
                "goal": obj["goal"][:50],
                "steps": len(obj.get("steps", [])),
                "tools": obj.get("tools_used", []),
                "total_time_s": obj.get("total_time_s", 0),
            })
        except Exception:
            pass
    return results


def get_run_log(run_id: str, log_dir: str = "exp6_runs") -> Optional[dict]:
    """按 run_id 读取单次运行的完整日志;run_id 非法或文件不存在返回 None。

    先做严格的格式校验再拼路径,避免用户传 "../../etc/passwd" 之类的值造成路径穿越。
    """
    if not _RUN_ID_RE.fullmatch(run_id or ""):
        return None
    path = Path(log_dir) / f"{run_id}.json"
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None
