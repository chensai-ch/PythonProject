"""任务级状态与日志：把一次分析请求当作可追踪的任务。

设计原则
- 进程内注册表只保存“正在处理”的任务，用于重复提交检测与取消标记；
- 完成后从注册表移除，只把状态转换追加写入 logs/tasks.jsonl，便于复盘；
- 取消只标记意图，不强行中止已经发出的模型 HTTP 请求；迟到的结果由调用方
  按标记丢弃并记录 late_result，避免把已取消任务的结果返回给界面。
"""
import json
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOG_PATH = ROOT / "logs" / "tasks.jsonl"

_lock = threading.Lock()
_active: dict[str, dict] = {}

STATES = ("waiting", "processing", "success", "failed", "cancelled")


def _append(record: dict) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        # 日志失败不能影响主流程
        pass


def begin(task_id: str, mode: str) -> bool:
    """登记任务。相同编号仍在处理时返回 False，用于拦截重复提交。"""
    with _lock:
        if task_id in _active:
            return False
        _active[task_id] = {
            "state": "waiting",
            "mode": mode,
            "started": time.time(),
            "cancelled": False,
        }
        return True


def set_state(task_id: str, state: str) -> None:
    with _lock:
        item = _active.get(task_id)
        if item:
            item["state"] = state


def cancel(task_id: str) -> bool:
    """标记取消。任务不存在时返回 False。"""
    with _lock:
        item = _active.get(task_id)
        if not item:
            return False
        item["cancelled"] = True
        item["state"] = "cancelled"
        _append({
            "ts": round(time.time(), 3),
            "task_id": task_id,
            "mode": item["mode"],
            "state": "cancelled",
            "elapsed_ms": int((time.time() - item["started"]) * 1000),
        })
        return True


def is_cancelled(task_id: str) -> bool:
    with _lock:
        item = _active.get(task_id)
        return bool(item and item["cancelled"])


def finish(task_id: str, state: str, elapsed_ms: int, **extra) -> None:
    """结束任务：写日志并从活动表移除。"""
    with _lock:
        item = _active.pop(task_id, None)
        if not item:
            return
        record = {
            "ts": round(time.time(), 3),
            "task_id": task_id,
            "mode": item["mode"],
            "state": state,
            "elapsed_ms": elapsed_ms,
            "cancelled": item["cancelled"],
        }
        record.update(extra)
        _append(record)


def snapshot(task_id: str) -> dict | None:
    """查询任务状态：活动任务返回内存状态，已结束任务读最后一条日志。"""
    with _lock:
        item = _active.get(task_id)
        if item:
            return {
                "task_id": task_id,
                "mode": item["mode"],
                "state": item["state"],
                "elapsed_ms": int((time.time() - item["started"]) * 1000),
            }
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("task_id") == task_id:
            return {
                "task_id": task_id,
                "mode": rec.get("mode"),
                "state": rec.get("state"),
                "elapsed_ms": rec.get("elapsed_ms"),
            }
    return None
