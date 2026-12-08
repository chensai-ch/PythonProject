"""LLM 服务:真实调用 + RAG 增强,失败时降级到本地规则分析。

优先级:
1. 已配置 Key 或端点为本机 → 真实调用
2. 否则或调用失败 → mock_analyzer 的静态规则结果
"""
from typing import Optional

from src.api.schemas import AnalysisMode
from src.services import code_precheck, llm_client, mock_analyzer, prompts, redact, retriever_service

_LANGUAGES = [
    "auto", "Python", "JavaScript", "TypeScript", "Java", "C", "C++",
    "C#", "Go", "Rust", "Ruby", "PHP", "Swift", "Kotlin", "Scala",
    "SQL", "Shell", "HTML", "CSS",
]

# 按模式限制输出长度:直接缩短生成时间,同时避免免费模型发散。
# convert 需要完整目标代码 + 差异说明,额度相对更宽。
_MAX_TOKENS = {"explain": 700, "bugs": 900, "tests": 1400, "convert": 2600}


class LlmService:
    def __init__(self, use_rag: bool = True):
        self.use_rag = use_rag

    @staticmethod
    def supported_languages() -> list[str]:
        return list(_LANGUAGES)

    async def analyze(
        self,
        code: str,
        language: str,
        mode: AnalysisMode,
        target_language: Optional[str] = None,
        precheck: Optional[dict] = None,
        return_usage: bool = False,
    ):
        """返回 (result, rag_sources)；return_usage=True 时返回 (result, rag_sources, usage)。

        默认 2 元组以兼容既有调用方与测试；实验9 round1 起路由层传 return_usage=True
        获取模型 Token 用量，供评测统计。
        """
        mode_val = mode.value if isinstance(mode, AnalysisMode) else mode

        # 本地离线预检:结构/风险/语言识别,供提示词复用;耗时在毫秒级
        if precheck is None:
            precheck = code_precheck.analyze(code, language)
        prompt_language = language
        if language in ("", "auto") and precheck.get("language") not in ("", "auto"):
            prompt_language = precheck["language"]

        # RAG: 检索相关片段
        context_chunks = None
        rag_sources = None
        if self.use_rag:
            query = code[:200] + " " + mode_val
            context_chunks, rag_sources = retriever_service.search_context(query, top_k=2)
            context_chunks = context_chunks or None
            rag_sources = rag_sources or None

        usage: dict = {}
        # 真实 LLM 调用
        if llm_client.is_available():
            try:
                messages = prompts.build_messages(
                    code=code, language=prompt_language, mode=mode_val,
                    target_language=target_language, context_chunks=context_chunks,
                    precheck=precheck,
                )
                budget = _MAX_TOKENS.get(mode_val, 1200)
                try:
                    if return_usage:
                        content, usage = await llm_client.chat(messages, max_tokens=budget, return_usage=True)
                    else:
                        content = await llm_client.chat(messages, max_tokens=budget)
                except llm_client.LLMTruncatedError:
                    # 推理型模型可能把额度用在推理上:放大上限重试一次,成功则无需降级
                    bigger = min(budget * 2, 4000)
                    if return_usage:
                        content, usage = await llm_client.chat(messages, max_tokens=bigger, return_usage=True)
                    else:
                        content = await llm_client.chat(messages, max_tokens=bigger)
                if return_usage:
                    return content, rag_sources, usage
                return content, rag_sources
            except (llm_client.LLMConfigError, llm_client.LLMRequestError) as e:
                result = f"⚠️ LLM 调用失败: {e}\n\n---\n\n" + mock_analyzer.analyze(
                    redact.mask_for_prompt(code), prompt_language, mode_val, target_language,
                )
                if return_usage:
                    return result, rag_sources, {}
                return result, rag_sources

        # 降级:本地规则分析
        result = mock_analyzer.analyze(redact.mask_for_prompt(code), language, mode_val, target_language)
        if context_chunks:
            rag_bonus = "\n\n---\n\n**资料引用:**\n"
            for c in context_chunks:
                rag_bonus += f"-  [{c['source']}·片段{c['chunk_id']}]\n"
            result += rag_bonus
        if return_usage:
            return result, rag_sources, {}
        return result, rag_sources
