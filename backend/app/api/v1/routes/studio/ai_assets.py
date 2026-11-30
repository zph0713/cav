"""AI 资产提取与演员设定起草。

- `POST /ai-assets/chapters/{chapter_id}/extract`：从章节原文里抽出角色/场景/道具/服装并建到资产库
- `POST /ai-assets/actor-draft`：口述一段人物描述，生成演员设定字段（不落库，交给前端填表）
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db
from app.models.studio import Chapter, Project
from app.models.types import ProjectStyle, ProjectVisualStyle
from app.schemas.common import ApiResponse, success_response
from app.services.ai import extract_json, invoke_text
from app.services.studio.entity_crud import create_entity

router = APIRouter()

EXTRACT_SYSTEM = (
    "你是影视美术指导。请从给定剧集原文中抽取需要预先建立美术资产的条目，"
    "只抽原文里真实出现或明确暗示的东西，不要编造。只输出 JSON，不要解释。"
)

EXTRACT_USER_TEMPLATE = """请输出如下结构的 JSON：
{
  "characters": [{"name": "人物名", "gender": "性别", "age_appearance": "外观年龄",
                  "build": "体型", "facial_features": "五官特征", "skin_tone": "肤色",
                  "hair": "发型发色", "supplementary_info": "补充：身份/职业/气质等"}],
  "scenes": [{"name": "场景名", "scene_type": "场所类型", "spatial_layout": "空间布局",
              "environment_features": "环境特征", "materials": "主要材质",
              "color_palette": "色彩基调", "supplementary_info": "补充"}],
  "props": [{"name": "道具名", "prop_type": "类型", "shape": "外形结构",
             "size_description": "尺寸", "materials": "材质", "colors": "颜色",
             "supplementary_info": "补充"}],
  "costumes": [{"name": "服装名", "costume_type": "类型", "structure": "款式层次",
                "materials": "材质", "colors": "颜色", "patterns_accessories": "纹样与配饰",
                "supplementary_info": "补充"}],
  "scenes_plan": [{"index": 1, "title": "场次标题（≤12字）", "summary": "一句话剧情",
                   "characters": ["出场人物"], "location": "地点", "estimated_seconds": 30}]
}
规则：每类最多 8 条；人物名用原文里的名字；场景名要具体（如「废弃车站候车棚」）；
道具只收会影响画面的关键物；服装按人物分别命名（如「林棠-湿透风衣」）。
没有的类别给空数组。
scenes_plan 是按"时间/地点/人物变化"切的成片场次，每场要能独立拍摄，最多 12 场。

原文：
{text}
"""


class ExtractAssetsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include: list[str] = Field(
        default_factory=lambda: ["character", "scene", "prop", "costume"],
        description="要抽取并创建的类别",
    )
    with_scenes: bool = Field(True, description="同时用同一次调用给出场次划分建议")
    model_id: str | None = None


class SceneSuggestion(BaseModel):
    index: int
    title: str
    summary: str
    characters: list[str] = []
    location: str = ""
    estimated_seconds: int = 30


class CreatedItem(BaseModel):
    type: str
    name: str
    id: str | None = None
    skipped: bool = False
    reason: str = ""


class ExtractAssetsResponse(BaseModel):
    model_name: str
    created: list[CreatedItem]
    counts: dict[str, int]
    scenes: list[SceneSuggestion] = []


class ActorDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    narrative: str = Field(..., min_length=2, max_length=4000, description="口述的人物描述")
    style_hint: str = Field("", max_length=200, description="风格提示，如 都市写实 / 动漫")
    model_id: str | None = None


class ActorDraftResponse(BaseModel):
    model_name: str
    fields: dict[str, Any]


FIELD_MAP = {
    "character": ("characters", "character"),
    "scene": ("scenes", "scene"),
    "prop": ("props", "prop"),
    "costume": ("costumes", "costume"),
}


@router.post(
    "/chapters/{chapter_id}/extract",
    response_model=ApiResponse[ExtractAssetsResponse],
    summary="从章节原文提取角色/场景/道具/服装并创建资产",
)
async def extract_chapter_assets(
    chapter_id: str,
    body: ExtractAssetsRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ExtractAssetsResponse]:
    chapter = await db.get(Chapter, chapter_id)
    if chapter is None:
        raise HTTPException(status_code=404, detail="章节不存在")
    # 先把需要的纯量取出来：后续有多次 await，ORM 实例可能过期，再访问属性会触发同步 IO
    raw = (chapter.raw_text or "").strip()
    project_id = chapter.project_id
    if not raw:
        raise HTTPException(status_code=400, detail="章节还没有原文，无法提取资产")
    project = await db.get(Project, project_id)
    style_value = getattr(getattr(project, "style", None), "value", None) or ProjectStyle.real_people_city.value
    visual_value = getattr(getattr(project, "visual_style", None), "value", None) or ProjectVisualStyle.live_action.value

    text, model_name = await invoke_text(
        db,
        system=EXTRACT_SYSTEM,
        user=EXTRACT_USER_TEMPLATE.replace("{text}", raw[:14000]),
        model_id=body.model_id,
    )
    data = extract_json(text)
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="模型返回的资产 JSON 结构不对")

    created: list[CreatedItem] = []
    counts: dict[str, int] = {}
    for key in body.include:
        if key not in FIELD_MAP:
            continue
        json_key, entity_type = FIELD_MAP[key]
        items = data.get(json_key) or []
        counts[entity_type] = 0
        for item in items[:8]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if entity_type == "character":
                # 角色只有 name/description 两个业务字段（其余设定留给"演员"）
                bits = [
                    f"{label}：{item.get(field)}"
                    for label, field in (
                        ("性别", "gender"), ("外观年龄", "age_appearance"), ("体型", "build"),
                        ("五官", "facial_features"), ("肤色", "skin_tone"), ("发型", "hair"),
                        ("补充", "supplementary_info"),
                    )
                    if isinstance(item.get(field), str) and item.get(field).strip()
                ]
                payload: dict[str, Any] = {
                    "id": uuid.uuid4().hex,
                    "name": name[:64],
                    "project_id": project_id,
                    "description": "；".join(bits)[:2000],
                    "style": style_value,
                    "visual_style": visual_value,
                }
            else:
                payload = {
                    "id": uuid.uuid4().hex,
                    "name": name[:64],
                    "project_id": project_id,
                    "tags": [],
                    "view_count": 1,
                    "style": style_value,
                    "visual_style": visual_value,
                }
            if entity_type != "character":   # 角色的这些设定只走 description，字段本身会被 schema 拒绝
                for field in (
                    "gender", "age_appearance", "build", "facial_features", "skin_tone", "hair",
                    "scene_type", "spatial_layout", "environment_features", "materials",
                    "color_palette", "prop_type", "shape", "size_description", "colors",
                    "costume_type", "structure", "patterns_accessories", "supplementary_info",
                ):
                    value = item.get(field)
                    if isinstance(value, str) and value.strip():
                        payload[field] = value.strip()[:2000]
            try:
                result = await create_entity(db, entity_type=entity_type, body=payload)
            except HTTPException as exc:
                await db.rollback()
                created.append(CreatedItem(type=entity_type, name=name, skipped=True,
                                           reason=str(exc.detail)[:80]))
                continue
            except Exception as exc:  # noqa: BLE001
                await db.rollback()
                created.append(CreatedItem(type=entity_type, name=name, skipped=True,
                                           reason=f"{type(exc).__name__}: {exc}"[:240]))
                continue
            created.append(CreatedItem(type=entity_type, name=name,
                                       id=str((result or {}).get("id") or "")))
            counts[entity_type] = counts.get(entity_type, 0) + 1
    await db.commit()

    suggestions: list[SceneSuggestion] = []
    if body.with_scenes:
        for i, item in enumerate((data.get("scenes_plan") or [])[:12], start=1):
            if not isinstance(item, dict):
                continue
            suggestions.append(SceneSuggestion(
                index=int(item.get("index") or i),
                title=str(item.get("title") or f"场次 {i}")[:40],
                summary=str(item.get("summary") or ""),
                characters=[str(c) for c in (item.get("characters") or [])][:12],
                location=str(item.get("location") or ""),
                estimated_seconds=max(10, min(180, int(item.get("estimated_seconds") or 30))),
            ))
    return success_response(ExtractAssetsResponse(
        model_name=model_name, created=created, counts=counts, scenes=suggestions))


ACTOR_SYSTEM = (
    "你是选角与人物设定师。根据用户口述，输出可直接用于 AI 出图的演员设定。"
    "只输出 JSON，不要解释；字段没有依据就留空字符串，不要编造具体年龄数字以外的信息。"
)

ACTOR_USER = """输出 JSON：
{
  "name": "人物名（口述里没给就起一个贴合的中文名）",
  "gender": "性别",
  "age_appearance": "外观年龄，如 20出头",
  "build": "体型，如 偏瘦高挑",
  "facial_features": "五官特征，具体可画，如 眉骨高、眼窝深、皮肤薄",
  "skin_tone": "肤色",
  "hair": "发型发色，如 齐肩黑直发、略油",
  "supplementary_info": "气质/职业/常见表情/标志性细节，一段话",
  "tags": ["标签1", "标签2"]
}
风格提示：{style}
用户口述：{narrative}
"""


@router.post(
    "/actor-draft",
    response_model=ApiResponse[ActorDraftResponse],
    summary="口述生成演员设定字段",
)
async def draft_actor(
    body: ActorDraftRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ActorDraftResponse]:
    text, model_name = await invoke_text(
        db,
        system=ACTOR_SYSTEM,
        user=ACTOR_USER.replace("{style}", body.style_hint or "不限").replace("{narrative}", body.narrative),
        model_id=body.model_id,
    )
    data = extract_json(text)
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="模型返回的演员设定结构不对")
    allowed = ("name", "gender", "age_appearance", "build", "facial_features",
               "skin_tone", "hair", "supplementary_info")
    fields = {k: (str(data.get(k) or "").strip() if isinstance(data.get(k), str) else data.get(k)) for k in allowed}
    tags = data.get("tags")
    fields["tags"] = [str(t) for t in tags][:8] if isinstance(tags, list) else []
    return success_response(ActorDraftResponse(model_name=model_name, fields=fields))
