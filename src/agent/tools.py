"""工具定义:Schema + 参数校验 + 执行。

实验6 要求:
- 至少 2 个可实际运行的工具
- 每个工具有名称、用途、输入字段/类型/必填、返回结果和错误信息
- 执行前由程序检查参数(数值范围、允许的目录等)
- 不能直接执行模型生成的任意函数名或命令
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from src.services import retriever_service


# ---------- 工具 Schema ----------

@dataclass
class ToolParam:
    name: str
    type: str          # "str" / "int" / "float" / "bool"
    required: bool = True
    default: Any = None
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    min_len: Optional[int] = None
    max_len: Optional[int] = None
    allowed: Optional[list] = None    # 枚举值白名单


@dataclass
class ToolSchema:
    name: str
    description: str
    params: list[ToolParam] = field(default_factory=list)
    # 安全属性
    read_only: bool = True        # 是否只读(修改数据的工具需人工确认)
    needs_confirmation: bool = False  # 执行前是否需要人工确认
    timeout_s: float = 10.0       # 最长等待时间


# ---------- 工具注册表 ----------
# 注意:这两个都是进程级全局 dict,默认单 Agent 串行 run 没问题。
# 但若多线程/多协程并发调用 register_tool/pop 清理(如 confirm 测试场景),
# 会与并发的 execute_tool 读取产生竞态;生产环境需加 threading.Lock。

_TOOL_REGISTRY: dict[str, ToolSchema] = {}
_TOOL_IMPL: dict[str, Callable] = {}


def register_tool(schema: ToolSchema):
    """装饰器:注册工具。"""
    def decorator(func: Callable):
        _TOOL_REGISTRY[schema.name] = schema
        _TOOL_IMPL[schema.name] = func
        return func
    return decorator


def list_tools() -> list[ToolSchema]:
    return list(_TOOL_REGISTRY.values())


def get_tool(name: str) -> Optional[ToolSchema]:
    return _TOOL_REGISTRY.get(name)


def describe_tools_for_prompt() -> str:
    """把所有工具 Schema 转成模型可读的文本格式(用于 system prompt)。"""
    lines = ["可用工具列表:"]
    for t in _TOOL_REGISTRY.values():
        lines.append(f"- {t.name}: {t.description}")
        for p in t.params:
            req = "必填" if p.required else f"可选(默认 {p.default})"
            extra = ""
            if p.min_val is not None or p.max_val is not None:
                extra += f", 范围 [{p.min_val}, {p.max_val}]"
            if p.min_len is not None or p.max_len is not None:
                extra += f", 长度 [{p.min_len}, {p.max_len}]"
            if p.allowed is not None:
                extra += f", 取值 {p.allowed}"
            lines.append(f"    {p.name}({p.type}, {req}{extra})")
        lines.append(f"    read_only={t.read_only}, needs_confirmation={t.needs_confirmation}, timeout={t.timeout_s}s")
    return "\n".join(lines)


# ---------- 参数校验 ----------

class ToolParamError(ValueError):
    """参数校验失败。"""


class ToolNotFoundError(KeyError):
    """工具不存在。"""


class ToolExecutionError(RuntimeError):
    """工具执行失败。"""


def validate_and_coerce(tool_name: str, raw_params: dict) -> dict:
    """按 Schema 校验参数,类型转换+范围检查。返回合法参数字典。"""
    schema = _TOOL_REGISTRY.get(tool_name)
    if schema is None:
        raise ToolNotFoundError(f"未知工具: {tool_name}")

    params = dict(raw_params) if raw_params else {}
    validated: dict[str, Any] = {}

    # 不允许 Schema 外的额外参数
    schema_names = {p.name for p in schema.params}
    for key in params:
        if key not in schema_names:
            raise ToolParamError(f"工具 {tool_name} 不接受参数 '{key}'")

    for p in schema.params:
        # 必填检查
        if p.required and p.name not in params:
            raise ToolParamError(f"工具 {tool_name} 缺少必填参数 '{p.name}'")

        if p.name not in params:
            validated[p.name] = p.default
            continue

        val = params[p.name]

        # 类型转换
        try:
            if p.type == "str":
                if not isinstance(val, str):
                    val = str(val)
            elif p.type == "int":
                if isinstance(val, float) and not val.is_integer():
                    raise ToolParamError(f"参数 {p.name} 需为整数")
                val = int(val)
            elif p.type == "float":
                val = float(val)
            elif p.type == "bool":
                if isinstance(val, str):
                    val = val.lower() in ("true", "1", "yes")
                else:
                    val = bool(val)
        except (TypeError, ValueError) as e:
            raise ToolParamError(f"参数 {p.name} 类型错误: {e}")

        # 范围检查
        if p.type in ("int", "float"):
            if p.min_val is not None and val < p.min_val:
                raise ToolParamError(f"参数 {p.name} 不能小于 {p.min_val}")
            if p.max_val is not None and val > p.max_val:
                raise ToolParamError(f"参数 {p.name} 不能大于 {p.max_val}")
        if p.type == "str":
            if p.min_len is not None and len(val) < p.min_len:
                raise ToolParamError(f"参数 {p.name} 长度不能少于 {p.min_len}")
            if p.max_len is not None and len(val) > p.max_len:
                raise ToolParamError(f"参数 {p.name} 长度不能超过 {p.max_len}")
        if p.allowed is not None and val not in p.allowed:
            raise ToolParamError(f"参数 {p.name} 取值非法,允许: {p.allowed}")

        validated[p.name] = val

    return validated


# ---------- 工具实现 ----------

# 工具 1: 知识库检索
@register_tool(ToolSchema(
    name="kb_search",
    description="从 AI 编程助手的知识库中检索与 query 相关的片段。适用于查询项目架构、API 接口、代码模式、RAG 实现方式等。",
    params=[
        ToolParam("query", "str", min_len=1, max_len=100),
        ToolParam("top_k", "int", required=False, default=3, min_val=1, max_val=10),
    ],
    read_only=True,
    needs_confirmation=False,
    timeout_s=5.0,
))
def tool_kb_search(query: str, top_k: int = 3) -> dict:
    # 复用全局检索器:避免每次调用都重新切分全文并重建倒排索引,
    # 也与 /api/rag/retrieve、/api/analyze 共用同一份索引(上传后自动生效)。
    results = retriever_service.get().search(query, top_k=top_k)
    return {
        "found": len(results),
        "query": query,
        "items": [
            {
                "source": r.chunk.source,
                "section": r.chunk.section,
                "chunk_id": r.chunk.chunk_id,
                "score": r.score,
                "matched_terms": r.matched_terms,
                "content_preview": r.chunk.content[:200] + ("..." if len(r.chunk.content) > 200 else ""),
            }
            for r in results
        ],
    }


# 工具 2: 代码统计
@register_tool(ToolSchema(
    name="code_stats",
    description="对一段代码做静态统计:行数、字符数、空行数、注释行数、推测编程语言。不执行代码,纯文本分析。",
    params=[
        ToolParam("code", "str", min_len=1, max_len=20000),
    ],
    read_only=True,
    needs_confirmation=False,
    timeout_s=3.0,
))
def tool_code_stats(code: str) -> dict:
    lines = code.split("\n")
    total = len(lines)
    blank = sum(1 for l in lines if not l.strip())
    # 推测语言
    lang = "unknown"
    if re.search(r"^\s*(def |import |from |class |print\()", code, re.MULTILINE):
        lang = "Python"
    elif re.search(r"^\s*(function |const |let |var |=>|\.log\()", code, re.MULTILINE):
        lang = "JavaScript"
    elif re.search(r"^\s*(public class |void |System\.out\.println|package )", code, re.MULTILINE):
        lang = "Java"
    elif re.search(r"^\s*(func |package |:=|fmt\.Println)", code, re.MULTILINE):
        lang = "Go"
    # 注释统计(粗略)
    comments = 0
    if lang in ("Python",):
        comments = sum(1 for l in lines if l.strip().startswith("#"))
    elif lang in ("JavaScript", "Java", "Go"):
        comments = sum(1 for l in lines if l.strip().startswith("//"))

    return {
        "total_lines": total,
        "non_blank_lines": total - blank,
        "blank_lines": blank,
        "comment_lines": comments,
        "chars": len(code),
        "language_guess": lang,
    }


# 工具 3: 文本摘要(mock,返回关键句)
@register_tool(ToolSchema(
    name="summarize_text",
    description="对一段文本做简要摘要:提取前 2 个关键句。适用于压缩长文本便于下一步工具调用。",
    params=[
        ToolParam("text", "str", min_len=10, max_len=5000),
        ToolParam("max_sentences", "int", required=False, default=2, min_val=1, max_val=5),
    ],
    read_only=True,
    needs_confirmation=False,
    timeout_s=3.0,
))
def tool_summarize_text(text: str, max_sentences: int = 2) -> dict:
    # 粗略按句号/分号切,截取前 N 个
    sentences = re.split(r"[。.!?；;]\s*", text)
    sentences = [s.strip() for s in sentences if s.strip()]
    picked = sentences[:max_sentences]
    summary = "。".join(picked) + ("。" if picked and not picked[-1].endswith(("。", "!", "?", ".")) else "")
    return {
        "original_chars": len(text),
        "sentences": len(sentences),
        "summary_chars": len(summary),
        "summary": summary,
    }


# 工具 4: 当前时间
@register_tool(ToolSchema(
    name="get_current_time",
    description="返回当前系统时间。无需任何参数。",
    params=[],
    read_only=True,
    needs_confirmation=False,
    timeout_s=1.0,
))
def tool_get_current_time() -> dict:
    return {
        "timestamp": int(time.time()),
        "iso": time.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday": time.strftime("%A"),
    }


# ---------- 工具执行入口 ----------

def execute_tool(name: str, raw_params: dict,
                 confirmation_callback: Optional[Callable[[ToolSchema, dict], bool]] = None) -> dict:
    """参数校验 → (如需)人工确认 → 执行 → 返回结构化结果。

    所有工具执行都走这个函数,保证安全检查不被绕过。
    confirmation_callback: needs_confirmation=True 时调用,返回 True 才继续执行。
    """
    # 0. 工具存在性检查(不 raise,返回结构化错误)
    schema = _TOOL_REGISTRY.get(name)
    if schema is None:
        return {"status": "not_found", "message": f"未知工具: {name}", "tool": name}

    # 1. 参数校验
    try:
        params = validate_and_coerce(name, raw_params or {})
    except ToolParamError as e:
        return {"status": "param_error", "message": str(e), "tool": name}

    # 2. 人工确认
    if schema.needs_confirmation and confirmation_callback:
        ok = confirmation_callback(schema, params)
        if not ok:
            return {"status": "rejected", "message": f"工具 {name} 执行被用户拒绝", "tool": name}

    # 3. 执行(带 timeout)
    import concurrent.futures as cf
    try:
        with cf.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_TOOL_IMPL[name], **params)
            result = future.result(timeout=schema.timeout_s)
        return {"status": "ok", "tool": name, "result": result}
    except cf.TimeoutError:
        return {"status": "timeout", "message": f"工具 {name} 执行超时({schema.timeout_s}s)", "tool": name}
    except Exception as e:
        return {"status": "error", "message": f"{type(e).__name__}: {e}", "tool": name}
