"""AI 输出结构兜底（实验9 round2）。

模型输出可能因限流降级、截断或不遵循格式而缺少约定的小节，导致下游结构校验失败、
前端渲染缺段。本模块只做“结构补齐”，不编造内容：
- 若某模式要求的小节缺失，在末尾追加一个带显式标注的占位小节，提示“需人工补充”；
- 已存在的小节保持原样，不改动模型原文；
- 占位文字明确说明来源，避免把兜底内容误认为模型结论。

这是最低完整性保证，与 output_check 的 warnings 配合：结构存在但内容可能为空时，
仍可通过 OUTPUT_STRUCTURE 检查，同时 MODEL_FALLBACK 等警告继续提示人工核验。
"""
import re

_HEADING = re.compile(r"^#{1,6}\s*(.+?)\s*$", re.M)

# 各模式必须存在的小节标题（按出现顺序）。只列影响阅读与校验的核心小节。
_REQUIRED_SECTIONS = {
    "explain": ["功能概述", "执行流程"],
    "bugs": ["结论", "问题清单"],
    "tests": ["测试代码"],
    "convert": ["结论", "行为差异"],
}

_PLACEHOLDER = "（模型未提供本小节内容，需人工补充核对）"


def _headings(text: str) -> list[str]:
    return [m.group(1).strip() for m in _HEADING.finditer(text or "")]


def normalize(mode: str, text: str) -> str:
    """补齐缺失的必需小节，返回处理后的文本。非受管模式原样返回。"""
    required = _REQUIRED_SECTIONS.get(mode)
    if not required or not isinstance(text, str) or not text.strip():
        return text
    heads = _headings(text)
    missing = [s for s in required if not any(s in h for h in heads)]
    if not missing:
        return text
    appendix = []
    base = text.rstrip()
    for s in missing:
        appendix.append(f"\n\n## {s}\n_{_PLACEHOLDER}_")
    return base + "".join(appendix)
