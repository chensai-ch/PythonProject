"""知识库管理:加载资料 → 清洗 → 切分 → 存储元数据。

知识库内容来源:AI 编程助手项目本身的源码和设计文档。
切分策略:按标题/段落切分,每段 300-500 字符,相邻片段重叠 50 字符。
"""
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class Chunk:
    chunk_id: int
    content: str
    source: str          # 来源文件/文档名
    section: str = ""    # 所属章节标题
    char_count: int = 0
    keywords: list[str] = field(default_factory=list)


def clean_text(text: str) -> str:
    """清洗文本:去掉多余空行、Markdown 标记中的噪声。"""
    # 去掉纯空行重复
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 去掉行首尾空格
    lines = [l.strip() for l in text.splitlines()]
    return "\n".join(lines).strip()


def split_into_chunks(
    text: str,
    source: str,
    max_chars: int = 400,
    overlap: int = 50,
) -> list[Chunk]:
    """按段落/长度切分文本,相邻片段重叠 overlap 字符。"""
    text = clean_text(text)
    if not text:
        return []

    # 先按段落切分(双换行)
    paragraphs = re.split(r"\n\n+", text)
    chunks: list[Chunk] = []
    current = ""
    current_section = ""
    chunk_id = 1

    def flush():
        nonlocal current, chunk_id
        if current.strip():
            chunks.append(Chunk(
                chunk_id=chunk_id,
                content=current.strip(),
                source=source,
                section=current_section,
                char_count=len(current.strip()),
                keywords=_extract_keywords(current),
            ))
            chunk_id += 1
            # 重叠:保留最后 overlap 字符
            tail = current.strip()[-overlap:] if overlap > 0 else ""
            current = tail

    for para in paragraphs:
        # 检测标题行
        head_match = re.match(r"^(#{1,4})\s+(.+)", para)
        if head_match:
            current_section = head_match.group(2).strip()
            # 标题单独成段(不切分)
            if current.strip():
                flush()
            chunks.append(Chunk(
                chunk_id=chunk_id,
                content=para.strip(),
                source=source,
                section=current_section,
                char_count=len(para.strip()),
                keywords=_extract_keywords(para),
            ))
            chunk_id += 1
            continue

        # 段落加入当前块
        if current:
            current += "\n\n" + para
        else:
            current = para

        if len(current) >= max_chars:
            flush()

    # 最后一段
    if current.strip():
        flush()

    return chunks


def _extract_keywords(text: str) -> list[str]:
    """简单关键词提取:代码标识符/技术术语。"""
    # 匹配驼峰/下划线标识符和大写技术词
    pats = [
        r"\b[a-z]+(?:[A-Z][a-z]+)+\b",  # camelCase
        r"\b[A-Z][a-zA-Z]+\b",          # 专有名词
        r"\b[a-z]+_[a-z_]+\b",          # snake_case
        r"\b[A-Z]{2,}\b",               # 缩写如 API, LLM
    ]
    found = set()
    for p in pats:
        for m in re.findall(p, text):
            if len(m) >= 3:
                found.add(m.lower())
    return list(found)[:10]


# ---------- 内置知识库内容 ----------
# 来源:实验1-3的设计文档、项目源码注释
BUILTIN_DOCS = {
    "产品简介": """# AI 编程助手 · 产品简介

AI 编程助手是一款面向编程学习者的轻量级 Web 应用。它接收用户粘贴的代码片段,
通过 AI 模型完成四种任务:解释代码、查找 Bug、生成单元测试、代码语言转换。

## 目标用户

- 编程初学者:看不懂别人写的代码,需要逐行解释
- 刷题用户:写完 LeetCode 想知道有没有隐藏 Bug
- 快速迁移:想把 Python 代码转成 JavaScript 或反过来
- 测试人员:需要快速生成基础测试用例

## 核心价值

1. 即时反馈:粘贴代码即可获得 AI 分析,无需配置环境
2. 多模式覆盖:四种场景一键切换,降低学习成本
3. 轻量部署:纯前端 + FastAPI,单文件即可启动""",

    "系统架构": """# 系统架构

## 技术栈

- 前端:原生 HTML + CSS + JavaScript(无框架依赖,轻量)
- 后端:FastAPI(Python 异步 Web 框架)
- AI 服务:云端代码大模型(DeepSeek-Coder / Qwen-Code 等,可配置)
- 数据存储:无数据库(临时会话),后续可引入 SQLite / Chroma

## 目录结构

```
src/
├── app.py                 FastAPI 入口,挂载模板和静态资源
├── api/
│   ├── schemas.py         Pydantic 数据模型(AnalysisMode 枚举)
│   ├── errors.py          统一错误处理(422 中文提示 + 500 兜底)
│   ├── routes.py          /api/analyze、/api/languages、/api/stats
│   ├── rag_routes.py      /api/rag/sources、/upload、/retrieve
│   └── agent_routes.py    /api/agent/run、/stream、/tools、/logs
├── services/
│   ├── llm_service.py     LLM 服务封装(真实调用 + Mock 降级)
│   ├── llm_client.py      云端 LLM 客户端(urllib + OpenAI 兼容)
│   ├── prompts.py         四种模式的 System Prompt 模板
│   ├── knowledge_base.py  知识库管理(切分/加载)
│   ├── retriever.py       关键词检索
│   ├── retriever_service.py 全局检索器单例(统一索引 + reload)
│   └── rag_service.py     RAG 最小链路
├── templates/
│   └── index.html         主界面模板
└── static/
    ├── css/style.css      样式(深色/浅色主题)
    └── js/
        ├── markdown.js    Markdown 渲染 + HTML 转义
        └── app.js         前端交互逻辑
```

## 请求流程

1. 用户在 index.html 粘贴代码,选择模式,点击「开始分析」
2. 前端 POST /api/analyze,body 含 code / language / mode
3. routes.py 调用 LlmService.analyze()
4. LlmService 按 mode 拼装 prompt,调用云端 LLM
5. 返回 Markdown 结果,前端内置 Markdown 渲染器展示""",

    "API 接口": """# API 接口文档

## POST /api/analyze

**请求体:**
```json
{
  "code": "def hello(): print('hi')",
  "language": "Python",
  "mode": "explain",
  "target_language": null
}
```

- code: 必填,待分析的代码片段
- language: 源代码语言,auto 表示自动识别
- mode: explain / bugs / tests / convert,必填
- target_language: convert 模式必填,目标语言

**响应:**
```json
{
  "mode": "explain",
  "result": "## 代码解释 ...",
  "elapsed_ms": 1200
}
```

## GET /api/languages

返回支持的语言列表。

## GET /health

健康检查,返回 {"status": "ok"}。""",

    "RAG 实现": """# RAG 最小链路实现

## 知识库构建

1. 准备资料:产品文档、源码注释、API 文档
2. 清洗:去掉多余空行、乱码
3. 切分:按段落/标题切分,每段 300-500 字符,相邻重叠 50 字符
4. 提取关键词:从每个片段中提取技术术语作为检索索引

## 检索策略

当前实现关键词检索:
- 对用户问题提取关键词
- 计算每个片段的词频匹配分数
- 返回 Top-k 最相关片段

后续可升级为向量检索:
- 用 Embedding 模型将片段和问题转为向量
- 计算余弦相似度排序
- 向量存入 ChromaDB 或 FAISS

## 上下文组织

将检索到的 Top-k 片段按相关性排序,附在 System Prompt 末尾,
标注来源编号 [来源N],要求模型依据资料回答并引用出处。

## 局限性

- 纯关键词检索无法理解语义,同义词漏召回
- 没有向量数据库,大规模知识库性能不足
- 没有多轮对话历史管理""",

    "代码模式详解": """# 四种分析模式详解

## 解释代码 (explain)

- **用户故事**:作为编程初学者,我想知道这段代码在做什么
- **输出结构**:功能概述 → 关键函数 → 数据流 → 逐段解读
- **Prompt 要点**:角色=资深工程师,输出 Markdown,信息不足时追问

## 查找 Bug (bugs)

- **用户故事**:作为刷题用户,我想知道代码有没有隐藏问题
- **输出结构**:⚠️ [位置] 问题类型 — 描述 + 修复建议 + 修正代码
- **问题分类**:语法错误 / 运行时异常 / 逻辑错误 / 安全隐患 / 性能问题

## 生成测试 (tests)

- **用户故事**:作为测试人员,我想快速得到基础测试用例
- **输出结构**:测试框架声明 → 正常路径用例 → 边界条件 → 异常输入
- **约束**:不修改被测代码,只生成测试

## 代码转换 (convert)

- **用户故事**:作为迁移开发,我想把 Python 代码转成 JavaScript
- **输出结构**:语法差异说明 → 转换后完整代码 → 手动调整点
- **约束**:保持原有语义,不主动重构,无法等价转换处标注 TODO""",
}


_EXTRA_DOCS: dict[str, str] = {}  # 运行时追加的文档(上传)

# 用户上传文档的持久化目录(项目根/data/uploads)
UPLOADS_DIR = Path(__file__).resolve().parents[2] / "data" / "uploads"
_uploads_loaded = False

_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\s]+')


def _safe_filename(source: str) -> str:
    """文档名转安全文件名。"""
    return _SAFE_NAME_RE.sub("_", source).strip("_") or "upload"


# 文档名长度上限:过长会撑爆 UI 与日志,也便于限制磁盘文件名长度
MAX_SOURCE_NAME_LEN = 64

# Windows 保留设备名:同名文件无法正常创建/删除(如 CON.md 会写到控制台设备),
# 在 Windows 上会导致上传 500 或数据异常,提前拒绝
_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul", "conin$", "conout$",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class InvalidSourceName(ValueError):
    """文档名不合法(重名、超长、含非法字符、空)。"""


def normalize_source_name(raw: str) -> str:
    """校验并规范化上传文档名。

    规则:
    - 去扩展名后不能为空
    - 长度 ≤ 64
    - 不能与内置文档重名(否则会覆盖内置内容,且因内置不可删而永久污染索引)
    - 不能包含路径分隔符 / 盘符 / 控制字符等(防路径穿越与文件名注入)

    返回规范化后的名字;不合法抛 InvalidSourceName。
    """
    name = (raw or "").strip()
    if not name:
        raise InvalidSourceName("文档名不能为空")
    # 禁止任何路径相关字符(即使 _safe_filename 会替换,这里提前拒绝更明确)
    if _SAFE_NAME_RE.search(name):
        raise InvalidSourceName("文档名不能包含路径分隔符、空白或 <>|:*?\" 等特殊字符")
    if any(ord(ch) < 32 for ch in name):
        raise InvalidSourceName("文档名不能包含控制字符")
    # 零宽字符、双向控制符等不可见格式字符可用于伪装重名/误导显示,一并拒绝
    if any(unicodedata.category(ch) == "Cf" for ch in name):
        raise InvalidSourceName("文档名不能包含不可见格式字符")
    if name.split(".", 1)[0].strip().casefold() in _WINDOWS_RESERVED_NAMES:
        raise InvalidSourceName("该名称是 Windows 保留设备名,请换一个名字")
    if len(name) > MAX_SOURCE_NAME_LEN:
        raise InvalidSourceName(f"文档名过长(最多 {MAX_SOURCE_NAME_LEN} 个字符)")

    _load_persisted_uploads()
    folded = name.casefold()

    # 内置文档重名:大小写不敏感比较(Windows 文件名本身不区分大小写)
    for builtin in BUILTIN_DOCS:
        if builtin.casefold() == folded:
            raise InvalidSourceName("该名称与内置文档重名,请换一个名字")

    # 已存在仅大小写不同的上传文档:Windows 下它们会落到同一个磁盘文件,
    # 内存里却保留两个 key,重启后只恢复一份 → 静默丢数据。此处直接拒绝。
    for existing in _EXTRA_DOCS:
        if existing != name and existing.casefold() == folded:
            raise InvalidSourceName(f"已存在仅大小写不同的文档「{existing}」,请换一个名字")

    return name


def has_uploaded_document(source: str) -> bool:
    """判断是否存在同名上传文档(用于提示"将覆盖旧文档")。"""
    _load_persisted_uploads()
    return source in _EXTRA_DOCS


def _load_persisted_uploads():
    """启动时从磁盘恢复此前上传的文档(惰性,只执行一次)。"""
    global _uploads_loaded
    if _uploads_loaded:
        return
    _uploads_loaded = True
    if not UPLOADS_DIR.is_dir():
        return
    for f in sorted(UPLOADS_DIR.iterdir()):
        if f.suffix.lower() in (".md", ".txt"):
            text = f.read_text(encoding="utf-8", errors="replace")
            if f.stem not in _EXTRA_DOCS:
                _EXTRA_DOCS[f.stem] = text


def add_document(source: str, text: str) -> list[Chunk]:
    """运行时追加一篇文档到知识库,持久化到磁盘,返回切分后的新片段。"""
    _EXTRA_DOCS[source] = text
    try:
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        (UPLOADS_DIR / f"{_safe_filename(source)}.md").write_text(text, encoding="utf-8")
    except OSError:
        pass  # 持久化失败不影响内存中的知识库
    return split_into_chunks(text, source=source)


def remove_document(source: str) -> bool:
    """删除一篇上传的文档(内存 + 磁盘)。内置文档不可删除,返回是否删除成功。"""
    if source in BUILTIN_DOCS or source not in _EXTRA_DOCS:
        return False
    del _EXTRA_DOCS[source]
    try:
        f = UPLOADS_DIR / f"{_safe_filename(source)}.md"
        if f.is_file():
            f.unlink()
    except OSError:
        pass
    return True


def list_sources() -> list[dict]:
    """返回知识库中所有文档的概要信息。"""
    _load_persisted_uploads()
    # 从内置 + 运行时缓存中计算 chunk 数
    return [
        {"source": name, "char_count": len(text), "from_builtin": True}
        for name, text in BUILTIN_DOCS.items()
    ] + [
        {"source": name, "char_count": len(text), "from_builtin": False}
        for name, text in _EXTRA_DOCS.items()
    ]


def load_all_chunks() -> list[Chunk]:
    """加载全部片段(内置 + 上传,上传部分含磁盘持久化恢复)。"""
    _load_persisted_uploads()
    all_chunks: list[Chunk] = []
    for source, text in BUILTIN_DOCS.items():
        all_chunks.extend(split_into_chunks(text, source=source))
    for source, text in _EXTRA_DOCS.items():
        all_chunks.extend(split_into_chunks(text, source=source))
    return all_chunks


def load_builtin_knowledge() -> list[Chunk]:
    """加载内置知识库,返回切分后的片段列表(兼容旧调用)。"""
    return load_all_chunks()


def load_knowledge_from_dir(dir_path: str | Path) -> list[Chunk]:
    """从目录加载 .md / .txt 文件作为知识库。"""
    chunks: list[Chunk] = []
    p = Path(dir_path)
    if not p.is_dir():
        return chunks
    for f in sorted(p.iterdir()):
        if f.suffix.lower() in (".md", ".txt"):
            text = f.read_text(encoding="utf-8", errors="replace")
            chunks.extend(split_into_chunks(text, source=f.stem))
    return chunks
