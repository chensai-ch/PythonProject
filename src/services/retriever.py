"""关键词检索:TF-IDF 加权的轻量检索器。

设计理由:
- 实验环境无向量数据库/Embedding 模型,关键词检索足够演示 RAG 链路
- 后续接入 Embedding 模型时替换 search() 实现即可,接口不变

打分模型(TF-IDF 改进版):
- TF: 1 + log(count),词在同一 chunk 中多次出现加分(对数压缩防爆)
- IDF: log((N+1)/(df+1)) + 1,常见词降权,罕见词升权
- 长度归一化: 除以 sqrt(chunk 词数),避免长 chunk 天然占优
- 停用词: 中英文虚词不参与计分,减少噪声
- 短语加成: 查询原文在 chunk 中出现时额外加权
- 标题加权: 命中 section 标题的词权重更高
"""
import math
import re
from dataclasses import dataclass

from src.services.knowledge_base import Chunk

# 中英文停用词:虚词/高频无区分度词
_STOP_WORDS = {
    # 中文
    "的了", "是在", "是我", "你有", "我们", "可以", "这个", "那个", "一个",
    "什么", "怎么", "如何", "因为", "所以", "但是", "如果", "已经", "通过",
    "进行", "没有", "不是", "以及", "或者", "并且", "对于", "关于",
    # 英文
    "the", "an", "is", "are", "was", "were", "be", "been", "of", "to", "in",
    "on", "at", "for", "and", "or", "but", "if", "as", "by", "with", "from",
    "that", "this", "it", "its", "not", "no", "do", "does", "did", "will",
    "would", "can", "could", "should", "has", "have", "had",
}

# 打分权重
_W_CONTENT = 1.0       # 正文命中
_W_SECTION = 1.6       # 标题命中加成
_W_PHRASE = 0.8        # 短语原文命中加成(乘以查询总 IDF)


@dataclass
class RetrievedChunk:
    chunk: Chunk
    score: float            # 相关度分数(已归一,约 0-1.5)
    matched_terms: list[str]


def _tokenize(text: str, remove_stop: bool = True) -> list[str]:
    """分词:英文按空格/符号切分,中文按 2-gram 切分,统一小写,过滤停用词。"""
    tokens: list[str] = []
    # 1. 英文/数字部分:按非字母数字切分,过滤短词
    en_parts = re.split(r"[^a-zA-Z0-9]+", text.lower())
    tokens.extend(t for t in en_parts if len(t) >= 2)
    # 2. 中文部分:提取连续中文字符串,做 2-gram
    for m in re.finditer(r"[\u4e00-\u9fff]{2,}", text):
        chinese = m.group()
        for i in range(len(chinese) - 1):
            tokens.append(chinese[i:i + 2])
    if remove_stop:
        tokens = [t for t in tokens if t not in _STOP_WORDS]
    return tokens


def _term_freq(tokens: list[str]) -> dict[str, int]:
    tf: dict[str, int] = {}
    for t in tokens:
        tf[t] = tf.get(t, 0) + 1
    return tf


class KeywordRetriever:
    """TF-IDF 加权的关键词检索器。"""

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.total_docs = len(chunks)
        # 每个 chunk 的正文/标题词频
        self._body_tf: list[dict[str, int]] = []
        self._section_tf: list[dict[str, int]] = []
        # 每个 chunk 的词数(用于长度归一化)
        self._doc_len: list[int] = []
        # 倒排索引:term → chunk 下标列表
        index: dict[str, list[int]] = {}
        for i, c in enumerate(chunks):
            body_tokens = _tokenize(c.content) + [k.lower() for k in c.keywords]
            section_tokens = _tokenize(c.section) if c.section else []
            body_tf = _term_freq(body_tokens)
            self._body_tf.append(body_tf)
            self._section_tf.append(_term_freq(section_tokens))
            self._doc_len.append(max(len(body_tokens), 1))
            for term in body_tf:
                index.setdefault(term, []).append(i)
        self.index = index
        # 文档频率与 IDF 表
        self.doc_freq: dict[str, int] = {t: len(ids) for t, ids in index.items()}
        self.idf: dict[str, float] = {
            t: math.log((self.total_docs + 1) / (df + 1)) + 1.0
            for t, df in self.doc_freq.items()
        }

    def search(self, query: str, top_k: int = 3) -> list[RetrievedChunk]:
        """检索最相关的 top_k 个片段。"""
        query_tokens = _tokenize(query)
        if not query_tokens:
            return []

        # 查询词去重并计算各自的 IDF
        query_terms = list(dict.fromkeys(query_tokens))
        term_idf = {t: self.idf.get(t, math.log(self.total_docs + 1) + 1.0)
                    for t in query_terms}
        query_idf_sum = sum(term_idf.values()) or 1.0

        # 累计分数
        scores: dict[int, float] = {}
        matched: dict[int, set[str]] = {}
        for term in query_terms:
            if term not in self.index:
                continue
            idf = term_idf[term]
            for i in self.index[term]:
                # TF: 1 + log(count)
                tf = 1.0 + math.log(self._body_tf[i][term])
                # 标题命中加成
                sec_boost = _W_SECTION if term in self._section_tf[i] else 1.0
                # 长度归一化:长 chunk 降权
                norm = math.sqrt(self._doc_len[i])
                scores[i] = scores.get(i, 0.0) + _W_CONTENT * tf * idf * sec_boost / norm
                matched.setdefault(i, set()).add(term)

        # 短语加成:查询原文(去多余空白)直接出现在 chunk 中
        phrase = re.sub(r"\s+", " ", query.strip().lower())
        if len(phrase) >= 4:
            for i, c in enumerate(self.chunks):
                if i in scores and phrase in c.content.lower():
                    scores[i] += _W_PHRASE * query_idf_sum / math.sqrt(self._doc_len[i])

        # 归一化(除以查询总 IDF) + 排序
        scored = [
            RetrievedChunk(
                chunk=self.chunks[i],
                score=round(score / query_idf_sum, 3),
                matched_terms=sorted(matched.get(i, ())),
            )
            for i, score in scores.items()
        ]
        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:top_k]

    def __len__(self) -> int:
        return len(self.chunks)

    def reload(self, chunks: list[Chunk]):
        """用新的片段列表重建索引。"""
        self.__init__(chunks)
