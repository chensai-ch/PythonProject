"""AI 输出结构校验：只检查可程序判定的最低要求，不做质量打分。

校验失败不阻断返回，而是作为 warnings 交给界面提示“结果可能不完整，需人工核验”。
"""
import re

_CODE_FENCE = re.compile(r"```")

_RULES = {
    "explain": [
        (lambda t: len(t.strip()) >= 40, "解释内容过短，可能没有覆盖代码主体"),
    ],
    "bugs": [
        (lambda t: "问题清单" in t or "问题列表" in t, "缺少“问题清单”小节，问题可能未逐条列出"),
        (lambda t: "结论" in t, "缺少“结论”小结"),
    ],
    "tests": [
        (lambda t: bool(_CODE_FENCE.search(t)), "未包含代码块，测试代码可能不完整"),
    ],
    "convert": [
        (lambda t: bool(_CODE_FENCE.search(t)), "未包含代码块，转换结果可能不完整"),
        (lambda t: ("说明" in t or "差异" in t), "缺少转换说明，行为差异可能未标注"),
    ],
}

_FALLBACK_MARK = "LLM 调用失败"


def check(mode: str, text: str) -> list[dict]:
    warnings = []
    for ok, message in _RULES.get(mode, []):
        try:
            passed = ok(text or "")
        except Exception:
            passed = False
        if not passed:
            warnings.append({"code": "OUTPUT_STRUCTURE", "message": message})
    return warnings


def is_fallback(text: str) -> bool:
    """LLM 服务在调用失败时会返回带固定前缀的本地规则结果。"""
    return (text or "").lstrip().startswith("⚠️ " + _FALLBACK_MARK) or _FALLBACK_MARK in (text or "")[:80]
