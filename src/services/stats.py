"""API 调用统计:进程内会话级,服务重启即重置。

并发说明:FastAPI 的同步路由在线程池执行,因此 record() 可能被多线程同时调用。
所有读改写都在锁内完成,避免计数器丢失更新。
"""
import threading
import time
from collections import Counter

_lock = threading.Lock()

_stats = {
    "total": 0,
    "mode_counts": Counter(),
    "min_ms": None,
    "max_ms": None,
    "total_ms": 0,
    "errors": 0,
    "start_ts": time.time(),
}


def record(mode: str, elapsed_ms: int = 0, error: bool = False):
    """记录一次调用。可在路由、异常处理器、校验器中任意处调用。"""
    with _lock:
        _stats["total"] += 1
        if mode:
            _stats["mode_counts"][mode] += 1
        _stats["total_ms"] += elapsed_ms
        if elapsed_ms >= 0:   # 允许 error 场景传 0
            if _stats["min_ms"] is None or elapsed_ms < _stats["min_ms"]:
                _stats["min_ms"] = elapsed_ms
            if _stats["max_ms"] is None or elapsed_ms > _stats["max_ms"]:
                _stats["max_ms"] = elapsed_ms
        if error:
            _stats["errors"] += 1


def get_stats() -> dict:
    with _lock:
        total = _stats["total"]
        avg_ms = round(_stats["total_ms"] / total, 1) if total else 0
        return {
            "total": total,
            "mode_counts": dict(_stats["mode_counts"]),
            "min_ms": _stats["min_ms"],
            "max_ms": _stats["max_ms"],
            "avg_ms": avg_ms,
            "errors": _stats["errors"],
            "uptime_s": round(time.time() - _stats["start_ts"], 1),
        }
