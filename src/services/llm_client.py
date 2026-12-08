"""LLM 客户端(OpenAI 兼容接口,基于 httpx 异步客户端)。

配置来源:页面「⚙ 模型设置」保存到 data/llm_settings.json,
其次读取环境变量,最后回落到预设默认值(默认 OpenRouter 免费开源模型)。
  LLM_API_BASE / LLM_API_KEY / LLM_MODEL / LLM_TIMEOUT

本地端点(Ollama / LM Studio)允许不带 API Key;
云端端点未配置 Key 时 is_available() 返回 False,上层降级为 mock。

注意:这里使用 httpx.AsyncClient,不会阻塞 FastAPI 事件循环。
每次调用 chat() 用独立的 AsyncClient,避免长连接资源泄漏;
对高并发场景可改为模块级共享 client(需 app lifespan 管理)。
"""
import asyncio
import json
from dataclasses import dataclass
from typing import Optional

import httpx

from src.services import llm_settings

# 实验9 round1：对可恢复的瞬时错误（限流 429 与服务端 5xx）做有限重试 + 指数退避，
# 避免免费模型偶发限流直接触发降级、拉低输出质量。其余错误（401/403/404/解析失败）不重试。
_RETRYABLE_STATUS = (429, 500, 502, 503, 504)
_RETRY_BACKOFFS = (1.5, 3.0)  # 最多重试 2 次，退避 1.5s / 3s


@dataclass
class LLMConfig:
    api_base: str
    api_key: str
    model: str
    timeout: int = 30
    provider: str = ""


class LLMConfigError(Exception):
    """LLM 未配置或配置错误。"""


class LLMRequestError(Exception):
    """LLM 请求失败(网络/超时/接口错误)。"""


class LLMTruncatedError(LLMRequestError):
    """模型输出被 max_tokens 截断且没有正文(常见于推理型模型)。

    上层可放大输出上限重试一次,而不是直接降级为 mock。
    """


def is_local_endpoint(api_base: str) -> bool:
    """端点是否指向本机(本地开源模型无需鉴权)。"""
    return llm_settings.is_local_base(api_base)


def load_config() -> LLMConfig:
    s = llm_settings.get_settings()
    return LLMConfig(
        api_base=s["api_base"],
        api_key=s["api_key"],
        model=s["model"],
        timeout=s["timeout"],
        provider=s["provider"],
    )


def is_available() -> bool:
    cfg = load_config()
    return bool(cfg.api_key) or is_local_endpoint(cfg.api_base)


async def chat(
    messages: list[dict],
    config: Optional[LLMConfig] = None,
    temperature: float = 0.3,
    max_tokens: Optional[int] = None,
    return_usage: bool = False,
):
    """调用 chat.completions 接口,返回模型输出文本。使用 httpx 异步客户端。

    return_usage=True 时返回 (文本, usage 字典),供实验评测统计 Token 消耗;
    其余调用方默认行为不变。
    """
    cfg = config or load_config()
    if not cfg.api_key and not is_local_endpoint(cfg.api_base):
        raise LLMConfigError("未配置 API Key,请在「⚙ 模型设置」中填写,或切换到本地模型")

    url = f"{cfg.api_base}/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": messages,
        "temperature": temperature,
    }
    # 限制输出长度可直接缩短生成时间,也避免免费模型长篇发散
    if max_tokens:
        payload["max_tokens"] = max_tokens
    # OpenRouter 上的推理型免费模型会把 max_tokens 全花在推理上,导致正文为空;
    # 关闭推理后同额度全部用于正文,输出更快也更稳定。
    if cfg.provider == "openrouter" or "openrouter.ai" in cfg.api_base:
        payload["reasoning"] = {"enabled": False}
    headers = {"Content-Type": "application/json"}
    # 本地开源服务(Ollama / LM Studio)通常不校验密钥,没有 Key 时不发鉴权头
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"

    resp = None
    last_network_err: Exception | None = None
    for attempt in range(len(_RETRY_BACKOFFS) + 1):
        try:
            async with httpx.AsyncClient(timeout=cfg.timeout) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            # 超时/连接失败视为瞬时错误，可重试；重试耗尽后再按原语义抛错
            last_network_err = e
            if attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
                continue
            if isinstance(e, httpx.TimeoutException):
                raise LLMRequestError(f"请求超时({cfg.timeout}s): {e}") from e
            hint = "请确认本地模型服务已启动(如 ollama serve)" if is_local_endpoint(cfg.api_base) \
                else "请检查网络或 API 端点"
            raise LLMRequestError(f"连接失败({hint}): {e}") from e
        except httpx.HTTPError as e:
            raise LLMRequestError(f"HTTP 错误: {e}") from e
        # 429 限流 / 5xx 服务端错误：退避后重试，仍失败则交给下方统一报错（触发上层降级）
        if resp.status_code in _RETRYABLE_STATUS and attempt < len(_RETRY_BACKOFFS):
            await asyncio.sleep(_RETRY_BACKOFFS[attempt])
            continue
        break

    if resp.status_code >= 400:
        detail = resp.text[:300]
        if resp.status_code in (401, 403):
            raise LLMRequestError(f"鉴权失败(HTTP {resp.status_code}),请检查 API Key 是否正确")
        if resp.status_code == 404:
            raise LLMRequestError(f"接口或模型不存在(HTTP 404),请检查 API 地址与模型名:{detail}")
        raise LLMRequestError(f"HTTP {resp.status_code}: {detail}")

    try:
        obj = resp.json()
        msg = obj["choices"][0]["message"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
        raise LLMRequestError(f"响应解析失败: {e}") from e

    # 部分模型(触发内容过滤或输出上限)会返回 content=null,或把文本放在 reasoning 字段。
    # 这里只接受非空字符串,统一抛错交给上层降级,避免接口 500。
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str) or not content.strip():
        reason = obj["choices"][0].get("finish_reason") or "未知"
        if reason == "length":
            raise LLMTruncatedError(f"输出被截断(finish_reason=length),max_tokens={max_tokens}")
        raise LLMRequestError(f"模型未返回有效文本(finish_reason={reason}),请缩短输入或更换模型")
    if return_usage:
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        return content, usage
    return content
