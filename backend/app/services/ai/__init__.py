"""统一的文本 AI 调用层。

所有"用大语言模型做文本生产"的地方（章节原文、场次划分、分镜策略、文案）
都走这里，保证：
- 默认文本模型只有一个来源（模型设置里的 default_text_model_id）；
- 供应商/密钥解析、超时、错误翻译都在一处；
- 新增业务只需要给 system/user 提示词，不重复造轮子。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm import Model, ModelSettings

logger = logging.getLogger(__name__)


async def resolve_text_model_id(db: AsyncSession, model_id: str | None = None) -> str:
    """取显式指定的文本模型，或全局默认文本模型。"""
    if model_id:
        return model_id
    row = await db.get(ModelSettings, 1)
    default_id = getattr(row, "default_text_model_id", None) if row else None
    if not default_id:
        raise HTTPException(
            status_code=400,
            detail="还没有默认文本模型：请先在「模型管理」里导入大语言模型并在「运行设置」里设为默认",
        )
    return default_id


async def invoke_text(
    db: AsyncSession,
    *,
    system: str,
    user: str,
    model_id: str | None = None,
) -> tuple[str, str]:
    """调用文本模型，返回 (正文, 实际使用的模型名)。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    from app.services.llm.resolver import build_text_chat_model

    resolved = await resolve_text_model_id(db, model_id)
    model = await db.get(Model, resolved)
    if model is None:
        raise HTTPException(status_code=404, detail="文本模型不存在")
    try:
        # 文本生成是长任务（章节原文可能要 1-2 分钟），把请求超时放宽到 300 秒；
        # 上游默认 30 秒，长文会读超时(httpx.ReadTimeout)。
        def _long_timeout(params: dict) -> None:
            params["timeout"] = 300
            params["request_timeout"] = 300

        chat = await build_text_chat_model(db, model_id=resolved, configure=_long_timeout)
        result = await chat.ainvoke([SystemMessage(content=system), HumanMessage(content=user)])
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("文本模型调用失败")
        raise HTTPException(status_code=502, detail=f"文本模型调用失败：{type(exc).__name__}: {exc}") from exc
    text = getattr(result, "content", None)
    if isinstance(text, list):
        text = "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in text
        )
    if not text:
        raise HTTPException(status_code=502, detail="文本模型没有返回内容")
    return str(text).strip(), model.name


def extract_json(text: str) -> Any:
    """从模型输出里抠出 JSON（容忍 ```json 围栏与前后废话）。"""
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", candidate, re.S)
    if fence:
        candidate = fence.group(1).strip()
    start = min((i for i in (candidate.find("["), candidate.find("{")) if i >= 0), default=-1)
    end = max(candidate.rfind("]"), candidate.rfind("}"))
    if start < 0 or end <= start:
        raise HTTPException(status_code=502, detail="模型没有返回可解析的 JSON")
    try:
        return json.loads(candidate[start:end + 1])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"JSON 解析失败：{exc}") from exc
