"""本地离线代码预检:在调用 LLM 之前完成结构提取、风险扫描与提示词压缩。

目的:
1. 把「数行、找函数、扫常见缺陷」这类机械工作交给本地规则,模型只需做语义判断;
2. 给模型提供带行号的线索,减少模型往返推理与冗长输出,从而缩短响应时间;
3. 不依赖任何第三方库,毫秒级完成,离线可用。
"""
import re
from dataclasses import dataclass

MAX_DEFINITIONS = 20
MAX_RISKS = 8
MAX_IMPORTS = 10


@dataclass
class Risk:
    line: int
    level: str   # "warn" 风险 / "info" 提示
    kind: str
    message: str


# (规则名, 正则, 级别, 类型, 说明)
_RULES = [
    ("condition-assign", re.compile(r"if\s*\([^)]*(?<![=!<>+\-*/])=(?!=)[^)]*\)"),
     "warn", "逻辑风险", "条件判断中用了赋值 =,可能本意是比较 =="),
    ("loose-null", re.compile(r"(?:==|!=)\s*(?:null|undefined)|(?:null|undefined)\s*(?:==|!=)"),
     "warn", "空值判断", "对 null/undefined 使用宽松比较,建议 === 或可选链"),
    ("bare-except", re.compile(r"^\s*except\s*:"),
     "warn", "异常处理", "裸 except 会吞掉所有异常,应指定异常类型"),
    ("mutable-default", re.compile(r"def\s+\w+\s*\([^)]*=\s*(\[\]|\{\})"),
     "warn", "可变默认参数", "默认参数是可变对象,多次调用会共享状态"),
    ("eval-exec", re.compile(r"\b(eval|exec)\s*\("),
     "warn", "安全隐患", "eval/exec 可执行任意代码,存在注入风险"),
    ("shell-true", re.compile(r"shell\s*=\s*True"),
     "warn", "安全隐患", "shell=True 存在命令注入风险"),
    ("sql-concat", re.compile(r"(?:execute|query)\s*\(\s*[^)]*\+"),
     "warn", "安全隐患", "SQL 字符串拼接可能注入,建议参数化查询"),
    ("empty-catch", re.compile(r"catch\s*\(\s*\w*\s*\)\s*\{\s*\}"),
     "warn", "异常处理", "空 catch 会静默吞掉错误"),
    ("range-len", re.compile(r"for\s+\w+\s+in\s+range\s*\(\s*len\s*\("),
     "info", "代码风格", "range(len(x)) 可用 enumerate 替代"),
    ("print-debug", re.compile(r"^\s*print\s*\("),
     "info", "调试遗留", "生产代码建议用 logging 而非 print"),
    ("todo", re.compile(r"TODO|FIXME|XXX|HACK"),
     "info", "待办标记", "存在 TODO/FIXME,需后续处理"),
    ("var-js", re.compile(r"\bvar\s+\w+"),
     "info", "代码风格", "var 有变量提升问题,建议 let/const"),
]

_DEF_PATTERNS = [
    (re.compile(r"^\s*(?:async\s+)?def\s+(\w+)"), "函数"),
    (re.compile(r"^\s*class\s+(\w+)"), "类"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+(\w+)"), "函数"),
    (re.compile(r"^\s*(?:public|private|protected|internal|static|final|abstract|sealed)?\s*"
                r"(?:class|interface|enum|record)\s+(\w+)"), "类"),
    (re.compile(r"^\s*(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"),
     "函数"),
    (re.compile(r"^\s*(?:pub\s+)?fn\s+(\w+)"), "函数"),
    (re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)"), "函数"),
    (re.compile(r"^\s*(?:static\s+)?(?:int|void|char|float|double|long|size_t|bool)\s+\**(\w+)\s*\("),
     "函数"),
]

_IMPORT_PATTERN = re.compile(
    r"^\s*(?:import\s|from\s+\S+\s+import\s|#include\s|use\s|using\s|require\s*\(|const\s+\w+\s*=\s*require)"
)


def normalize_code(code: str) -> str:
    """压缩无效空白:去 BOM、行尾空格、连续 3+ 空行压成 1 行,减少输入 token。"""
    code = code.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    code = "\n".join(line.rstrip() for line in code.split("\n"))
    code = re.sub(r"\n{3,}", "\n\n", code)
    return code.strip() + "\n"


def detect_language(code: str) -> str:
    """按特征粗略识别语言,仅在用户选择 auto 时使用。"""
    checks = [
        ("Python", r"^\s*(?:async\s+)?def\s+\w+.*:\s*$|^\s*from\s+\w+\s+import\s|^\s*import\s+\w+"),
        ("TypeScript", r"\binterface\s+\w+|\btype\s+\w+\s*=\s*\{|: (?:string|number|boolean)\b"),
        ("JavaScript", r"\bfunction\b|\bconsole\.log\b|=>|===|let\s+\w+|const\s+\w+"),
        ("Java", r"\bpublic\s+(?:static\s+)?class\b|\bSystem\.out\.print"),
        ("C", r"#include\s*<|printf\s*\("),
        ("Go", r"\bfunc\s+\w+\s*\(|\bpackage\s+main\b|\bfmt\.Print"),
        ("Rust", r"\bfn\s+\w+\s*\(|\blet\s+mut\b|\bprintln!"),
    ]
    for name, pattern in checks:
        if re.search(pattern, code, re.MULTILINE):
            return name
    return ""


def _extract_definitions(lines: list[str]) -> list[dict]:
    found = []
    for idx, line in enumerate(lines, 1):
        for pattern, kind in _DEF_PATTERNS:
            m = pattern.match(line)
            if m:
                found.append({"name": m.group(1), "kind": kind, "line": idx})
                break
    # 同名函数只保留第一次出现,最多 MAX_DEFINITIONS 个
    seen, uniq = set(), []
    for d in found:
        if d["name"] in seen:
            continue
        seen.add(d["name"])
        uniq.append(d)
    return uniq[:MAX_DEFINITIONS]


def analyze(code: str, language: str = "auto") -> dict:
    """执行预检,返回结构化结果(可直接注入提示词,也可回传前端展示)。"""
    lines = code.split("\n")
    resolved = "auto" if language in ("", "auto") else language
    if resolved == "auto":
        resolved = detect_language(code) or "auto"

    definitions = _extract_definitions(lines)
    imports = [
        line.strip()[:80] for line in lines
        if _IMPORT_PATTERN.match(line)
    ][:MAX_IMPORTS]

    risks: list[Risk] = []
    for idx, line in enumerate(lines, 1):
        if not line.strip():
            continue
        for _name, pattern, level, kind, message in _RULES:
            if pattern.search(line):
                risks.append(Risk(idx, level, kind, message))
    # 同一行同类问题只报一次;风险优先,最多 MAX_RISKS 条
    seen, deduped = set(), []
    for r in risks:
        key = (r.line, r.kind)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(r)
    deduped.sort(key=lambda r: (r.level != "warn", r.line))
    risks = deduped[:MAX_RISKS]

    indents = [len(line) - len(line.lstrip(" \t")) for line in lines if line.strip()]
    max_indent = max(indents) if indents else 0
    long_lines = sum(1 for line in lines if len(line) > 120)
    return {
        "language": resolved,
        "lines": len(lines),
        "chars": len(code),
        "definitions": definitions,
        "imports": imports,
        "risks": [
            {"line": r.line, "level": r.level, "kind": r.kind, "message": r.message}
            for r in risks
        ],
        "max_indent": max_indent,
        "long_lines": long_lines,
    }


def summarize(pre: dict, elapsed_ms: int = 0) -> dict:
    """对外返回的预检摘要:不包含定义/风险明细,控制响应体大小。"""
    return {
        "language": pre.get("language") or "auto",
        "lines": pre.get("lines", 0),
        "chars": pre.get("chars", 0),
        "definitions": len(pre.get("definitions") or []),
        "risks": len(pre.get("risks") or []),
        "ms": elapsed_ms,
    }


def _fmt_line(line: int) -> str:
    return f"L{line}"


def format_prompt_block(pre: dict) -> str:
    """把预检结果压成一段紧凑提示,限制总长度,避免反过来增加输入开销。"""
    parts = ["<local_precheck>", "本地离线预检结果(仅作线索,不要在回答中逐条复述):"]
    lang = pre.get("language") or "auto"
    defs = pre.get("definitions") or []
    struct = "、".join(f"{d['name']}({_fmt_line(d['line'])})" for d in defs[:8])
    parts.append(
        f"- 概览:{lang} · {pre.get('lines', 0)} 行 · {len(defs)} 个定义 · "
        f"{len(pre.get('imports') or [])} 个导入"
    )
    if struct:
        parts.append(f"- 定义位置:{struct}")
    risks = pre.get("risks") or []
    if risks:
        parts.append("- 规则命中(按行号):")
        for r in risks[:6]:
            parts.append(f"  · {_fmt_line(r['line'])} [{r['kind']}] {r['message']}")
    else:
        parts.append("- 规则命中:无")
    if pre.get("max_indent", 0) >= 12:
        parts.append(f"- 嵌套提示:最大缩进约 {pre['max_indent']} 空格,注意可读性")
    if pre.get("long_lines", 0) >= 3:
        parts.append(f"- 长行提示:{pre['long_lines']} 行超过 120 字符")
    parts.append("- 要求:直接下结论,优先给出可执行修复;不要重复这里已有的事实。")
    parts.append("</local_precheck>")
    text = "\n".join(parts)
    return text[:1000]
