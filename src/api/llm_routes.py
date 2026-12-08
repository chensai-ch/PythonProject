"""模型接入设置接口:读取/保存配置,并支持保存前测试连通性。"""
import time
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.services import llm_client, llm_settings

router = APIRouter(tags=["llm-settings"])


class SettingsPayload(BaseModel):
    provider: str = llm_settings.DEFAULT_PROVIDER
    api_base: str = ""
    model: str = ""
    # None 表示沿用已保存的 Key;空字符串表示清空
    api_key: Optional[str] = None
    timeout: int = Field(default=llm_settings.DEFAULT_TIMEOUT, ge=1, le=600)


@router.get("/llm/settings")
def get_llm_settings():
    return {
        "settings": llm_settings.public_settings(),
        "presets": llm_settings.presets_for_ui(),
        "default_provider": llm_settings.DEFAULT_PROVIDER,
        "available": llm_client.is_available(),
    }


@router.put("/llm/settings")
def update_llm_settings(payload: SettingsPayload):
    try:
        llm_settings.save_settings(payload.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {
        "settings": llm_settings.public_settings(),
        "available": llm_client.is_available(),
    }


@router.post("/llm/test")
async def test_llm_connection(payload: SettingsPayload):
    """用当前表单值发一次最小请求,验证地址/模型/Key 是否可用(不落盘)。"""
    try:
        data = llm_settings.resolve_settings(payload.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    cfg = llm_client.LLMConfig(
        api_base=data["api_base"],
        api_key=data["api_key"],
        model=data["model"],
        # 测试连接限制在 60s 内,避免本地模型冷启动/网络异常时界面长时间无响应
        timeout=min(data["timeout"], 60),
        provider=data["provider"],
    )
    t0 = time.perf_counter()
    try:
        text = await llm_client.chat(
            [{"role": "user", "content": "请只回复 OK"}],
            config=cfg,
            temperature=0,
        )
    except (llm_client.LLMConfigError, llm_client.LLMRequestError) as e:
        return {"ok": False, "error": str(e), "model": cfg.model, "api_base": cfg.api_base}
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "ok": True,
        "model": cfg.model,
        "api_base": cfg.api_base,
        "latency_ms": elapsed_ms,
        "preview": text[:80],
    }
