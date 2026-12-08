"""请求/响应数据模型(Pydantic)。

定义四种分析模式的统一入参,后端按 mode 分发到不同的 LLM 提示词模板。
"""
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class AnalysisMode(str, Enum):
    EXPLAIN = "explain"      # 解释代码
    BUGS = "bugs"           # 查找 Bug
    TESTS = "tests"          # 生成单元测试
    CONVERT = "convert"     # 代码转语言


class AnalyzeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=10000, description="待分析的代码片段(最多 10000 字符)")
    language: str = Field("auto", max_length=50, description="源代码语言,auto 表示自动识别")
    mode: AnalysisMode
    target_language: Optional[str] = Field(
        None, max_length=50, description="convert 模式下的目标语言"
    )
    task_id: Optional[str] = Field(
        None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
        description="客户端生成的任务编号,用于前端丢弃迟到结果与重复提交检测",
    )

    @field_validator("code")
    @classmethod
    def _validate_code(cls, v: str) -> str:
        """拒绝 NUL 与除制表/换行外的控制字符。

        这些字符没有代码语义,却可用于隐藏内容、污染日志或绕过简单正则;
        长度上限由 Field(max_length=10000) 负责。
        """
        if "\x00" in v:
            raise ValueError("代码不能包含 NUL 空字符")
        bad = [ch for ch in v if ord(ch) < 32 and ch not in "\t\n\r"]
        if bad:
            raise ValueError("代码不能包含控制字符")
        return v

    @field_validator("language", "target_language")
    @classmethod
    def _validate_language_name(cls, v: Optional[str]) -> Optional[str]:
        """语言名会拼进提示词:限制长度并拒绝换行/控制字符,防止拼接注入。"""
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("语言名称不能为空")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
            raise ValueError("语言名称不能包含换行或控制字符")
        return v


class AnalyzeResponse(BaseModel):
    mode: AnalysisMode
    result: str = Field(..., description="分析结果(Markdown)")
    elapsed_ms: int = Field(..., description="耗时毫秒")
    rag_sources: Optional[list[dict]] = Field(None, description="RAG 检索到的知识库片段来源(未使用 RAG 时为 null)")
    precheck: Optional[dict] = Field(None, description="本地离线预检摘要(语言/行数/定义数/规则命中数/耗时)")
    task_id: Optional[str] = Field(None, description="与请求一致的任务编号")
    state: str = Field("success", description="任务状态:success / cancelled")
    warnings: list[dict] = Field(default_factory=list, description="输出校验或降级提示,空列表表示无异常")
    usage: Optional[dict] = Field(None, description="模型 Token 用量(prompt/completion/total/cost),降级或未上报时为 null")


# ---------- RAG API ----------

class RagRetrieveRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="检索查询词")
    top_k: int = Field(3, ge=1, le=10)


class RagRetrieveResponse(BaseModel):
    query: str
    results: list[dict]
    total_chunks: int


class RagUploadResponse(BaseModel):
    source: str
    new_chunks: int
    total_sources: int
    total_chunks: int
    replaced: bool = False  # 是否覆盖了同名旧文档
