"""RAG 最小链路:问题 → 检索 → 上下文组织 → LLM 调用 → 带引用回答。

依赖:
- retriever_service(全局共享检索器,上传/删除后自动重建索引)
- prompts.build_messages
- llm_client.chat
"""
import time
from typing import Optional

from src.services import llm_client, retriever_service
from src.services.knowledge_base import Chunk
from src.services.prompts import build_messages
from src.services.retriever import KeywordRetriever, RetrievedChunk


class RAGService:
    """检索增强生成服务。

    默认使用 retriever_service 的全局索引(与 /api/retrieve, /api/analyze 一致);
    测试可传 chunks 注入独立检索器,不影响全局状态。
    """

    def __init__(self, chunks: Optional[list[Chunk]] = None):
        # 仅测试/离线脚本会传 chunks;生产路径走全局共享索引
        self._local_retriever: Optional[KeywordRetriever] = (
            KeywordRetriever(chunks) if chunks is not None else None
        )

    def _get_retriever(self) -> KeywordRetriever:
        return self._local_retriever or retriever_service.get()

    def retrieve(self, query: str, top_k: int = 3) -> list[RetrievedChunk]:
        """执行关键词检索。"""
        return self._get_retriever().search(query, top_k=top_k)

    def build_context(self, retrieved: list[RetrievedChunk]) -> list[dict]:
        """将检索结果转为 prompt 可消费的片段列表(与 llm_service 共用同一形状)。"""
        return retriever_service.build_context(retrieved)

    async def answer(
        self,
        question: str,
        mode: str = "explain",
        code: str = "",
        language: str = "",
        target_language: str | None = None,
        top_k: int = 3,
    ) -> dict:
        """完整 RAG 链路:返回回答 + 检索片段 + 耗时。"""
        t0 = time.perf_counter()

        # 1. 检索
        retrieved = self.retrieve(question, top_k=top_k)
        context_chunks = self.build_context(retrieved)

        # 2. 构造 messages(带 RAG 约束)
        messages = build_messages(
            code=code or question,
            language=language or "Unknown",
            mode=mode,
            target_language=target_language,
            context_chunks=context_chunks if context_chunks else None,
        )

        # 3. 调用 LLM(无 API Key 时降级为 mock)
        t1 = time.perf_counter()
        if llm_client.is_available():
            try:
                answer = await llm_client.chat(messages)
            except (llm_client.LLMConfigError, llm_client.LLMRequestError) as e:
                answer = f"⚠️ LLM 调用失败: {e}\n\n(已降级为 mock 回答)"
                answer += self._mock_rag_answer(question, mode, context_chunks)
        else:
            answer = self._mock_rag_answer(question, mode, context_chunks)

        t2 = time.perf_counter()
        return {
            "question": question,
            "answer": answer,
            "context_chunks": context_chunks,
            "retrieve_ms": int((t1 - t0) * 1000),
            "llm_ms": int((t2 - t1) * 1000),
            "total_ms": int((t2 - t0) * 1000),
            "source_count": len(context_chunks),
        }

    def _mock_rag_answer(self, question: str, mode: str, context: list[dict]) -> str:
        """无 API Key 时的高质量 mock 回答(引用检索到的片段)。"""
        parts = []
        parts.append(f"## RAG 回答(模拟)\n")
        parts.append(f"**问题**: {question}\n")
        if context:
            parts.append(f"**检索到 {len(context)} 个相关片段**:")
            for c in context:
                parts.append(f"- [来源{c['source']}·片段{c['chunk_id']}] (score={c['score']:.2f})")
            parts.append("")
            parts.append("### 依据资料的回答")
            parts.append("以下回答基于检索到的片段内容:")
            for c in context:
                snippet = c["content"][:120] + ("..." if len(c["content"]) > 120 else "")
                parts.append(f"[{c['source']}] {snippet}")
        else:
            parts.append("**未检索到相关资料**,回答基于模型已有知识。")
        parts.append("")
        parts.append("> 注:当前为 mock 回答,接入 LLM_API_KEY 后将替换为真实模型输出。")
        return "\n".join(parts)
