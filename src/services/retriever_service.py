"""检索器统一管理器:全项目共享一份索引。

问题背景:
此前 rag_routes.py / llm_service.py / rag_service.py 各自维护独立检索器,
上传或删除文档时只有 rag_routes 重建索引,其余两处的索引永久停留在启动时的快照,
导致 /api/analyze 的 RAG 上下文看不到用户新上传的资料(真 bug)。

本模块提供单一入口:
- get()      获取当前检索器(惰性构建)
- reload()   知识库变更后重建索引(全局生效)
- stats()    索引统计(供 /api/rag/sources 与健康检查使用)

线程安全:用 RLock 保护构建/重建,读操作无锁(检索器构建后内容不可变)。
"""
import threading

from src.services import knowledge_base as kb
from src.services.retriever import KeywordRetriever

_lock = threading.RLock()
_retriever: KeywordRetriever | None = None
# 索引版本号:每次 reload 自增,便于排查"是否用到了旧索引"
_version: int = 0


def get() -> KeywordRetriever:
    """获取全局检索器。首次调用时构建索引。"""
    global _retriever, _version
    if _retriever is None:
        with _lock:
            if _retriever is None:  # double-checked locking
                _retriever = KeywordRetriever(kb.load_all_chunks())
                _version = 1
    return _retriever


def reload() -> KeywordRetriever:
    """知识库变更(上传/删除)后重建索引,全局生效。"""
    global _retriever, _version
    with _lock:
        _retriever = KeywordRetriever(kb.load_all_chunks())
        _version += 1
    return _retriever


def reset() -> None:
    """测试用:丢弃当前索引,下次 get() 重新构建。"""
    global _retriever, _version
    with _lock:
        _retriever = None
        _version = 0


def version() -> int:
    """当前索引版本号(0=尚未构建)。"""
    return _version


def build_context(retrieved: list) -> list[dict]:
    """把检索结果转成 prompt 可消费的片段列表(含相关度分数)。"""
    return [
        {
            "chunk_id": rc.chunk.chunk_id,
            "content": rc.chunk.content,
            "source": rc.chunk.source,
            "score": rc.score,
        }
        for rc in retrieved
    ]


def _merge_overlap(a: str, b: str, overlap: int = 50) -> str:
    """拼接相邻片段并去掉切分时保留的重叠部分。"""
    for k in range(min(overlap, len(b)), 19, -1):
        if b.startswith(a[-k:]):
            return a + b[k:]
    return f"{a}\n\n{b}"


def _excerpt(retriever, chunk, min_chars: int = 160) -> str:
    """取片段原文;纯标题型短片段补上同文档后续片段,避免弹窗只显示一行标题。"""
    text = chunk.content
    if len(text) >= 60:
        return text
    same = [c for c in retriever.chunks if c.source == chunk.source]
    idx = next((i for i, c in enumerate(same) if c.chunk_id == chunk.chunk_id), None)
    if idx is None:
        return text
    for c in same[idx + 1: idx + 3]:
        text = _merge_overlap(text, c.content)
        if len(text) >= min_chars:
            break
    return text


def search_context(query: str, top_k: int = 3) -> tuple[list[dict], list[dict]]:
    """检索并返回 (上下文片段, 引用来源),两个列表顺序一致。

    llm_service 与 rag_service 共用,避免各自维护一份形状不同的上下文构造逻辑。
    来源中附带原文与章节,前端点击来源标签可直接查看对应片段。
    """
    retriever = get()
    retrieved = retriever.search(query, top_k=top_k)
    if not retrieved:
        return [], []
    return build_context(retrieved), [
        {
            "source": rc.chunk.source,
            "chunk_id": rc.chunk.chunk_id,
            "score": rc.score,
            "section": rc.chunk.section,
            "content": _excerpt(retriever, rc.chunk),
        }
        for rc in retrieved
    ]


def stats() -> dict:
    """索引统计信息。"""
    ret = get()
    return {
        "version": _version,
        "total_chunks": len(ret),
        "total_terms": len(ret.index),
        "sources": len({c.source for c in ret.chunks}),
    }
