"""发往外部模型前的敏感信息脱敏。

目的
1. 用户粘贴的代码里可能夹带邮箱、手机号、身份证号、API Key、Bearer 令牌等,
   这些内容对「解释/查错/测试/转换」任务并非必需,不应原样发给第三方模型。
2. 用固定的占位符替换真实值,既保留代码结构(变量仍在、字符串仍合法),
   又避免个人信息与凭据离开本机。
3. 只做确定性正则替换,可离线执行、可单元测试;不追求覆盖全部隐私类型,
   未覆盖的格式是已知剩余风险。

注意:这是「减少外发数据」的缓解措施,不是加密或访问控制。替换后的文本仍会
发给模型,因此不要把密钥写进代码本身就是第一道防线。
"""
import re
from typing import Dict, Tuple

MASK = "***"

# 顺序很重要:先处理长且特征强的凭据/证件号,再处理电话/邮箱,
# 避免 18 位身份证号被电话规则从中间截走。
_PATTERNS = [
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("api_key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{12,}\b")),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("password", re.compile(
        r"(?i)\b(password|passwd|pwd|secret|access_token|api_key|token)\b"
        r"\s*[:=]\s*([\"']?)([A-Za-z0-9._~+/=-]{6,})\2"
    )),
]

LABELS = {
    "id_card": "身份证号",
    "api_key": "API Key",
    "bearer": "Bearer 令牌",
    "email": "邮箱",
    "phone": "手机号",
    "password": "口令/令牌赋值",
}


def _mask_match(kind: str, m: re.Match) -> str:
    if kind == "email":
        local, _, domain = m.group(0).partition("@")
        head = local[0] if local else ""
        return f"{head}{MASK}@{domain}"
    if kind == "phone":
        raw = m.group(0)
        return f"{raw[:3]}****{raw[-4:]}"
    if kind == "id_card":
        raw = m.group(0)
        return f"{raw[:6]}********{raw[-4:]}"
    if kind in ("api_key", "bearer"):
        # 不保留 Key 的尾部:尾部同样可能被用于撞库/识别
        return f"{m.group(0)[:3]}{MASK}"
    if kind == "password":
        key, quote = m.group(1), m.group(2)
        return f"{key}={quote}{MASK}{quote}"
    return MASK


def mask_text(text: str) -> Tuple[str, Dict[str, int]]:
    """返回 (脱敏后文本, 各类命中次数)。未命中时原样返回。"""
    if not text:
        return text or "", {}
    stats: Dict[str, int] = {}
    masked = text
    for kind, pattern in _PATTERNS:
        def _sub(m: re.Match, _kind: str = kind) -> str:
            stats[_kind] = stats.get(_kind, 0) + 1
            return _mask_match(_kind, m)

        masked = pattern.sub(_sub, masked)
    return masked, stats


def mask_for_prompt(text: str) -> str:
    """仅返回脱敏文本,供提示词拼装使用。"""
    return mask_text(text)[0]


def summarize(stats: Dict[str, int]) -> str:
    """把命中统计转成中文短句,用于界面/日志说明。"""
    if not stats:
        return "未发现需脱敏的信息"
    parts = [f"{LABELS.get(k, k)} {v} 处" for k, v in stats.items() if v]
    return "、".join(parts)
