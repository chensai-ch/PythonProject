"""模型接入设置:统一管理「本地 / 在线」模型的提供商、地址、模型名与密钥。

优先级:页面设置(data/llm_settings.json)> 环境变量 > 预设默认值。
密钥只保存在本地文件,接口返回时会脱敏。
"""
import json
import os
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_PROVIDER = "openrouter"
DEFAULT_TIMEOUT = 120

# 预设接入方式:前端下拉直接复用,避免多处硬编码
PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter · 在线免费开源模型",
        "api_base": "https://openrouter.ai/api/v1",
        "model": "cohere/north-mini-code:free",
        "key_required": True,
        "hint": "去 openrouter.ai/keys 免费注册获取 Key;模型名带 :free 后缀的为免费开源模型。",
    },
    "siliconflow": {
        "label": "SiliconFlow · 国内开源模型",
        "api_base": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
        "key_required": True,
        "hint": "在 cloud.siliconflow.cn 创建 API Key;国内访问更稳定。",
    },
    "deepseek": {
        "label": "DeepSeek · 云端 API",
        "api_base": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_required": True,
        "hint": "在 platform.deepseek.com 创建 API Key。",
    },
    "ollama": {
        "label": "Ollama · 本地模型(无需 Key)",
        "api_base": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5-coder:7b",
        "key_required": False,
        "hint": "先执行 ollama serve,并 ollama pull qwen2.5-coder:7b。",
    },
    "custom": {
        "label": "自定义 · 任意 OpenAI 兼容接口",
        "api_base": "",
        "model": "",
        "key_required": False,
        "hint": "填写完整的 /v1 地址与模型名;本地地址可不填 Key。",
    },
}

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def is_local_base(api_base: str) -> bool:
    """端点是否指向本机(本地模型无需鉴权)。"""
    try:
        host = urlparse(api_base).hostname or ""
    except ValueError:
        return False
    return host in _LOCAL_HOSTS


def settings_path() -> Path:
    """设置文件路径;测试可用 LLM_SETTINGS_PATH 隔离。"""
    override = os.environ.get("LLM_SETTINGS_PATH", "").strip()
    return Path(override) if override else BASE_DIR / "data" / "llm_settings.json"


def _read_raw() -> dict:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _preset_provider(provider: str | None) -> str:
    return provider if provider in PROVIDERS else DEFAULT_PROVIDER


def _timeout(value, fallback: int) -> int:
    try:
        return max(1, min(600, int(value)))
    except (TypeError, ValueError):
        return fallback


def get_settings() -> dict:
    """返回生效配置(含密钥,仅内部使用)。"""
    raw = _read_raw()
    provider = _preset_provider(raw.get("provider"))
    preset = PROVIDERS[provider]
    api_base = (raw.get("api_base") or os.environ.get("LLM_API_BASE") or preset["api_base"]).strip().rstrip("/")
    model = (raw.get("model") or os.environ.get("LLM_MODEL") or preset["model"]).strip()
    api_key = (raw.get("api_key") or os.environ.get("LLM_API_KEY") or "").strip()
    timeout = _timeout(raw.get("timeout") or os.environ.get("LLM_TIMEOUT"), DEFAULT_TIMEOUT)
    return {
        "provider": provider,
        "api_base": api_base,
        "model": model,
        "api_key": api_key,
        "timeout": timeout,
    }


def public_settings() -> dict:
    """对外展示:密钥脱敏,只暴露是否已配置与后 4 位。"""
    s = get_settings()
    key = s.pop("api_key")
    s["has_key"] = bool(key)
    s["api_key_masked"] = f"****{key[-4:]}" if len(key) >= 8 else ("已配置" if key else "")
    return s


def presets_for_ui() -> list[dict]:
    return [{"id": pid, **preset} for pid, preset in PROVIDERS.items()]


def _normalize(payload: dict, raw: dict) -> dict:
    """校验并归一化提交内容;不落盘。"""
    provider = _preset_provider(payload.get("provider") or raw.get("provider"))
    preset = PROVIDERS[provider]
    # 切换接入方式时不应沿用旧提供商的地址/模型
    same_provider = provider == _preset_provider(raw.get("provider"))
    api_base = str(
        payload.get("api_base")
        or (raw.get("api_base") if same_provider else "")
        or preset["api_base"]
        or ""
    ).strip().rstrip("/")
    if not api_base:
        raise ValueError("API 地址不能为空")
    parsed = urlparse(api_base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("API 地址需以 http:// 或 https:// 开头且包含主机名")
    model = str(
        payload.get("model")
        or (raw.get("model") if same_provider else "")
        or preset["model"]
        or ""
    ).strip()
    if not model:
        raise ValueError("模型名不能为空")

    # api_key 为 None 表示「保持不变」;空字符串表示显式清空
    if "api_key" in payload and payload["api_key"] is not None:
        api_key = str(payload["api_key"]).strip()
    else:
        api_key = str(raw.get("api_key") or os.environ.get("LLM_API_KEY") or "").strip()

    timeout = _timeout(payload.get("timeout") or raw.get("timeout"), DEFAULT_TIMEOUT)
    return {
        "provider": provider,
        "api_base": api_base,
        "model": model,
        "api_key": api_key,
        "timeout": timeout,
    }


def resolve_settings(payload: dict) -> dict:
    """按提交内容 + 已有设置解析出临时配置(不落盘,供测试连接使用)。"""
    return _normalize(payload, _read_raw())


def save_settings(payload: dict) -> dict:
    raw = _read_raw()
    data = _normalize(payload, raw)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return data
