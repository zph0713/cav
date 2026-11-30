"""Chapter CRUD（从 projects.py 拆分）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from fastapi import APIRouter, Depends, Query, status, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.utils import apply_keyword_filter, apply_order, paginate
from app.dependencies import get_db
from app.models.studio import Chapter, Project
from app.models.directing import Sequence
from app.schemas.common import ApiResponse, PaginatedData, created_response, empty_response, paginated_response, success_response
from app.services.chapters.explanations import validate_explanations, lock_explanation_update
from app.services.common import (
    create_and_refresh,
    delete_if_exists,
    entity_already_exists,
    entity_not_found,
    ensure_not_exists,
    flush_and_refresh,
    get_or_404,
    patch_model,
    require_entity,
)
from app.schemas.studio.projects import ChapterCreate, ChapterRead, ChapterUpdate

router = APIRouter()

CHAPTER_ORDER_FIELDS = {"index", "title", "created_at", "updated_at", "status"}


@router.get(
    "",
    response_model=ApiResponse[PaginatedData[ChapterRead]],
    summary="章节列表（分页）",
)
async def list_chapters(
    db: AsyncSession = Depends(get_db),
    project_id: str | None = Query(None, description="按项目过滤"),
    q: str | None = Query(None, description="关键字，过滤 title/summary"),
    order: str | None = Query(None, description="排序字段"),
    is_desc: bool = Query(False, description="是否倒序"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> ApiResponse[PaginatedData[ChapterRead]]:
    stmt = select(Chapter)
    if project_id:
        stmt = stmt.where(Chapter.project_id == project_id)
    stmt = apply_keyword_filter(stmt, q=q, fields=[Chapter.title, Chapter.summary])
    stmt = apply_order(
        stmt,
        model=Chapter,
        order=order,
        is_desc=is_desc,
        allow_fields=CHAPTER_ORDER_FIELDS,
        default="index",
    )
    items, total = await paginate(db, stmt=stmt, page=page, page_size=page_size)

    chapter_ids = [c.id for c in items]
    sequence_count_by_chapter: dict[str, int] = {}
    if chapter_ids:
        count_stmt = (
            select(Sequence.chapter_id, func.count(Sequence.id))
            .where(Sequence.chapter_id.in_(chapter_ids), Sequence.is_current.is_(True))
            .group_by(Sequence.chapter_id)
        )
        res = await db.execute(count_stmt)
        sequence_count_by_chapter = {str(ch_id): int(cnt) for ch_id, cnt in res.all()}

    return paginated_response(
        [
            ChapterRead.model_validate(x).model_copy(update={"sequence_count": sequence_count_by_chapter.get(x.id, 0)})
            for x in items
        ],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.post(
    "",
    response_model=ApiResponse[ChapterRead],
    status_code=status.HTTP_201_CREATED,
    summary="创建章节",
)
async def create_chapter(
    body: ChapterCreate,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterRead]:
    await ensure_not_exists(
        db,
        Chapter,
        body.id,
        detail=entity_already_exists("Chapter"),
    )
    await require_entity(
        db,
        Project,
        body.project_id,
        detail=entity_not_found("Project"),
        status_code=400,
    )
    validate_explanations([item.model_dump() for item in body.source_explanations or []], body.raw_text)
    obj = await create_and_refresh(db, Chapter(**body.model_dump()))
    return created_response(ChapterRead.model_validate(obj))


@router.get(
    "/{chapter_id}",
    response_model=ApiResponse[ChapterRead],
    summary="获取章节",
)
async def get_chapter(
    chapter_id: str,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterRead]:
    obj = await get_or_404(db, Chapter, chapter_id, detail=entity_not_found("Chapter"))
    count_stmt = select(func.count(Sequence.id)).where(Sequence.chapter_id == chapter_id, Sequence.is_current.is_(True))
    res = await db.execute(count_stmt)
    sequence_count = int(res.scalar() or 0)
    return success_response(ChapterRead.model_validate(obj).model_copy(update={"sequence_count": sequence_count}))


@router.patch(
    "/{chapter_id}",
    response_model=ApiResponse[ChapterRead],
    summary="更新章节",
)
async def update_chapter(
    chapter_id: str,
    body: ChapterUpdate,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterRead]:
    obj = await get_or_404(db, Chapter, chapter_id, detail=entity_not_found("Chapter"))
    if body.expected_basis_version is not None:
        obj = await lock_explanation_update(db, chapter_id, body.expected_basis_version)
    update = body.model_dump(exclude_unset=True, exclude={"expected_basis_version"})
    if body.source_explanations is not None:
        update["source_explanations"] = [item.model_dump() for item in body.source_explanations]
    if "project_id" in update:
        await require_entity(
            db,
            Project,
            update["project_id"],
            detail=entity_not_found("Project"),
            status_code=400,
        )
    validate_explanations((update.get("source_explanations") if "source_explanations" in update else obj.source_explanations) or [],
                          update.get("raw_text", obj.raw_text))
    patch_model(obj, update)
    await flush_and_refresh(db, obj)
    return success_response(ChapterRead.model_validate(obj))


@router.delete(
    "/{chapter_id}",
    response_model=ApiResponse[None],
    summary="删除章节",
)
async def delete_chapter(
    chapter_id: str,
    force: bool = Query(False, description="章节已有场次/分镜时，是否连同其场次数据一起删除"),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[None]:
    """删除章节。

    默认只允许删除"还没有场次"的章节；force=true 时先清理章节下的场次数据再删章节。
    SQLite 默认不启用外键约束，若不显式清理会留下孤儿行。
    """
    from sqlalchemy import delete, select, func

    chapter = await db.get(Chapter, chapter_id)
    if chapter is None:
        return empty_response()

    seq_count = await db.scalar(
        select(func.count()).select_from(Sequence).where(Sequence.chapter_id == chapter_id)
    ) or 0
    if seq_count and not force:
        raise HTTPException(
            status_code=409,
            detail=f"该章节下还有 {seq_count} 个场次，确认删除请带 force=true",
        )
    if seq_count:
        await db.execute(delete(Sequence).where(Sequence.chapter_id == chapter_id))
    await db.delete(chapter)
    await db.commit()
    return empty_response()

# ---------- AI 辅助（章节原文 / 场次划分） ----------


class ChapterAiTextRequest(BaseModel):
    """AI 起草章节原文的入参。"""

    model_config = ConfigDict(extra="forbid")
    topic: str = Field(..., min_length=1, max_length=2000, description="主题 / 梗概")
    style: str = Field("", max_length=200, description="风格，如 都市悬疑 / 古装权谋")
    target_words: int = Field(1200, ge=200, le=8000, description="目标字数")
    instructions: str = Field("", max_length=2000, description="额外要求")
    model_id: str | None = Field(None, description="文本模型 ID，缺省用全局默认")


class ChapterAiTextResponse(BaseModel):
    text: str
    model_name: str


class ChapterAiScenesRequest(BaseModel):
    """AI 划分场次的入参。"""

    model_config = ConfigDict(extra="forbid")
    max_scenes: int = Field(8, ge=2, le=20)
    model_id: str | None = None


class SceneProposal(BaseModel):
    index: int
    title: str
    summary: str
    characters: list[str] = []
    location: str = ""
    estimated_seconds: int = 30


class ChapterAiScenesResponse(BaseModel):
    scenes: list[SceneProposal]
    model_name: str


async def _resolve_text_model(db: AsyncSession, model_id: str | None):
    """取指定或默认的文本模型；没有就给出明确指引。"""
    from app.models.llm import ModelSettings
    if model_id:
        return model_id
    settings = await db.get(ModelSettings, 1)
    default_id = getattr(settings, "default_text_model_id", None) if settings else None
    if not default_id:
        raise HTTPException(
            status_code=400,
            detail="还没有默认文本模型：请先在「模型管理」里导入并设置默认大语言模型",
        )
    return default_id


async def _invoke_text(db: AsyncSession, model_id: str, system_prompt: str, user_prompt: str) -> tuple[str, str]:
    """调用文本模型，返回 (正文, 模型名)。"""
    from langchain_core.messages import HumanMessage, SystemMessage
    from app.services.llm.resolver import build_provider_agent_model
    from app.models.llm import Model

    model = await db.get(Model, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="文本模型不存在")
    chat = await build_provider_agent_model(db, model_id=model_id)
    result = await chat.ainvoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
    text = getattr(result, "content", None)
    if isinstance(text, list):
        text = "".join(str(part.get("text", "")) if isinstance(part, dict) else str(part) for part in text)
    if not text:
        raise HTTPException(status_code=502, detail="模型没有返回内容")
    return str(text).strip(), model.name


@router.post(
    "/{chapter_id}/generate-text",
    response_model=ApiResponse[ChapterAiTextResponse],
    summary="用大语言模型起草章节原文",
)
async def generate_chapter_text(
    chapter_id: str,
    body: ChapterAiTextRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterAiTextResponse]:
    """根据主题/梗概生成章节原文草稿（只返回文本，不落库）。"""
    chapter = await db.get(Chapter, chapter_id)
    if chapter is None:
        raise HTTPException(status_code=404, detail=entity_not_found("Chapter"))
    model_id = await _resolve_text_model(db, body.model_id)
    system_prompt = (
        "你是短剧编剧。请严格按用户给的主题与要求写一章可直接用于分镜的剧集原文。"
        "要求：场景具体、对白自然、每段都有可拍摄的画面动作；不要写标题以外的说明文字，不要出现旁白解说式的总结。"
    )
    user_prompt = (
        f"主题/梗概：{body.topic}\n"
        f"风格：{body.style or '不限'}\n"
        f"目标字数：约 {body.target_words} 字\n"
        f"额外要求：{body.instructions or '无'}\n"
        f"当前章节标题：{chapter.title}\n"
        "请直接输出正文。"
    )
    text, model_name = await _invoke_text(db, model_id, system_prompt, user_prompt)
    return success_response(ChapterAiTextResponse(text=text, model_name=model_name))


@router.post(
    "/{chapter_id}/ai-split-scenes",
    response_model=ApiResponse[ChapterAiScenesResponse],
    summary="用大语言模型把章节原文划分成场次（只返回建议）",
)
async def ai_split_scenes(
    chapter_id: str,
    body: ChapterAiScenesRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterAiScenesResponse]:
    """按时间/地点/人物变化切场，返回建议列表，由前端确认后再落库。"""
    chapter = await db.get(Chapter, chapter_id)
    if chapter is None:
        raise HTTPException(status_code=404, detail=entity_not_found("Chapter"))
    raw = (chapter.raw_text or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="章节还没有原文，请先填写或用 AI 生成")
    model_id = await _resolve_text_model(db, body.model_id)
    system_prompt = (
        "你是短剧分场编剧。把给定原文切成可拍的场次，规则：时间和地点变化、或主要人物组合变化就切一场；"
        "每场必须能独立拍摄。只输出 JSON，不要任何解释。"
    )
    user_prompt = (
        f"最多切 {body.max_scenes} 场。输出 JSON 数组，每项字段："
        "index(从 1 开始), title(不超过 12 字), summary(一句话剧情), "
        "characters(出场人物名数组), location(地点), estimated_seconds(该场预计成片秒数，20-90)。\n\n"
        f"原文：\n{raw[:12000]}"
    )
    text, model_name = await _invoke_text(db, model_id, system_prompt, user_prompt)

    import json as _json
    import re as _re
    candidate = text.strip()
    fence = _re.search(r"```(?:json)?\s*(.+?)```", candidate, _re.S)
    if fence:
        candidate = fence.group(1).strip()
    start, end = candidate.find("["), candidate.rfind("]")
    if start < 0 or end < 0:
        raise HTTPException(status_code=502, detail="模型没有返回可解析的场次 JSON")
    try:
        raw_items = _json.loads(candidate[start:end + 1])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"场次 JSON 解析失败：{exc}") from exc
    scenes = []
    for i, item in enumerate(raw_items or [], start=1):
        if not isinstance(item, dict):
            continue
        scenes.append(SceneProposal(
            index=int(item.get("index") or i),
            title=str(item.get("title") or f"场次 {i}")[:40],
            summary=str(item.get("summary") or ""),
            characters=[str(c) for c in (item.get("characters") or [])][:12],
            location=str(item.get("location") or ""),
            estimated_seconds=max(10, min(120, int(item.get("estimated_seconds") or 30))),
        ))
    if not scenes:
        raise HTTPException(status_code=502, detail="模型返回的场次为空")
    return success_response(ChapterAiScenesResponse(scenes=scenes, model_name=model_name))

class ChapterAiDraftRequest(BaseModel):
    """新建章节前的 AI 起草（还没有 chapter 记录时用）。"""

    model_config = ConfigDict(extra="forbid")
    topic: str = Field(..., min_length=1, max_length=2000)
    title: str = Field("", max_length=200)
    style: str = Field("", max_length=200)
    target_words: int = Field(1200, ge=200, le=8000)
    instructions: str = Field("", max_length=2000)
    model_id: str | None = None


@router.post(
    "/ai-draft",
    response_model=ApiResponse[ChapterAiTextResponse],
    summary="新建章节前用大语言模型起草原文",
)
async def generate_chapter_draft(
    body: ChapterAiDraftRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ChapterAiTextResponse]:
    """与 /{chapter_id}/generate-text 相同，但不需要已有章节。"""
    model_id = await _resolve_text_model(db, body.model_id)
    system_prompt = (
        "你是短剧编剧。请严格按用户给的主题与要求写一章可直接用于分镜的剧集原文。"
        "要求：场景具体、对白自然、每段都有可拍摄的画面动作；不要标题以外的说明文字。"
    )
    user_prompt = (
        f"主题/梗概：{body.topic}\n"
        f"章节标题：{body.title or '（自拟）'}\n"
        f"风格：{body.style or '不限'}\n"
        f"目标字数：约 {body.target_words} 字\n"
        f"额外要求：{body.instructions or '无'}\n"
        "请直接输出正文。"
    )
    text, model_name = await _invoke_text(db, model_id, system_prompt, user_prompt)
    return success_response(ChapterAiTextResponse(text=text, model_name=model_name))
