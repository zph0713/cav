"""资产图片槽位的抽卡（候选图）接口。

抽卡按"视角"组织：每次抽卡会新建一个同视角的空槽位并提交任务，
任务以候选模式（save_as_candidate=true）提交，结果只归档不写死槽位。
用户挑中一张后调用"采用"，只把那一张写进它自己的槽位，其余候选原样保留可再选。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.common import success_response
from app.dependencies import get_db
from app.models.studio import Project
from app.models.task import Task, TaskOutput
from app.models.types import FileUsageKind
from app.services.studio.entity_images import maintain_primary_image, maintain_view_defaults
from app.services.studio.entity_specs import entity_spec
from app.services.studio.file_usages import upsert_file_usage
from app.services.studio.files import require_available_file

router = APIRouter(tags=["studio-asset-candidates"])

AssetType = Literal["actor", "character", "prop", "scene", "costume"]


class CandidateRead(BaseModel):
    task_id: str
    slot_id: int
    file_id: str
    created_at: str | None = None
    adopted: bool = False


class CandidateList(BaseModel):
    view_angle: str
    candidates: list[CandidateRead]


class AdoptRequest(BaseModel):
    file_id: str = Field(..., description="要采用的候选图片文件 ID")


async def _slots_of_view(db: AsyncSession, asset_type: str, asset_id: str, view_angle: str) -> list[int]:
    spec = entity_spec(asset_type)
    parent_field = getattr(spec.image_model, spec.id_field)
    rows = (await db.execute(select(spec.image_model.id).where(
        parent_field == asset_id, spec.image_model.view_angle == view_angle))).scalars().all()
    return [int(r) for r in rows]


@router.get("/{asset_type}/{asset_id}/views/{view_angle}", summary="列出某视角的抽卡候选")
async def list_candidates(asset_type: AssetType, asset_id: str, view_angle: str,
                          db: AsyncSession = Depends(get_db)):
    slots = await _slots_of_view(db, asset_type, asset_id, view_angle)
    spec = entity_spec(asset_type)
    adopted_files = set()
    if slots:
        rows = (await db.execute(select(spec.image_model.id, spec.image_model.file_id).where(
            spec.image_model.id.in_(slots)))).all()
        adopted_files = {file_id for _, file_id in rows if file_id}
    if not slots:
        return success_response(CandidateList(view_angle=view_angle, candidates=[]))
    rows = (await db.execute(
        select(Task.id, Task.created_at, TaskOutput.file_id, Task.target_id, TaskOutput.delivery_status)
        .join(TaskOutput, TaskOutput.task_id == Task.id)
        .where(Task.target_type == f"{asset_type}_image_slot",
               Task.target_id.in_([str(s) for s in slots]), Task.status == "succeeded")
        .order_by(desc(Task.created_at)).limit(80)
    )).all()
    items = [CandidateRead(task_id=task_id,
                           slot_id=int(target_id) if str(target_id).isdigit() else 0,
                           file_id=file_id,
                           created_at=created_at.isoformat() if created_at else None,
                           adopted=(file_id in adopted_files or status == "published"))
             for task_id, created_at, file_id, target_id, status in rows]
    return success_response(CandidateList(view_angle=view_angle, candidates=items))


@router.post("/{asset_type}/{asset_id}/views/{view_angle}/adopt", summary="采用某张候选图")
async def adopt_candidate(asset_type: AssetType, asset_id: str, view_angle: str,
                          body: AdoptRequest, db: AsyncSession = Depends(get_db)):
    spec = entity_spec(asset_type)
    parent_field = getattr(spec.image_model, spec.id_field)
    row = (await db.execute(
        select(Task.target_id).join(TaskOutput, TaskOutput.task_id == Task.id).where(
            TaskOutput.file_id == body.file_id, Task.target_type == f"{asset_type}_image_slot")
        .limit(1))).first()
    if row is None:
        raise HTTPException(400, "该图片不是抽卡候选")
    slot_id = int(row[0])
    slot = await db.get(spec.image_model, slot_id)
    if slot is None or getattr(slot, parent_field) != asset_id:
        raise HTTPException(400, "候选图不属于当前对象")
    await require_available_file(db, file_id=body.file_id, expected_type="image")
    slot.file_id = body.file_id
    slot.version_id = (slot.version_id or 0) + 1
    await db.flush()
    await maintain_primary_image(db, spec, asset_id, slot)
    await maintain_view_defaults(db, spec, asset_id, slot)
    parent = await db.get(spec.model, asset_id)
    project_id = getattr(parent, "project_id", None) if parent is not None else None
    if project_id and await db.get(Project, project_id) is not None:
        await upsert_file_usage(db, file_id=body.file_id, project_id=project_id, chapter_id=None,
                                usage_kind=FileUsageKind.asset_image,
                                source_ref=f"{asset_type}_image:{slot_id}")
    await db.execute(TaskOutput.__table__.update().where(TaskOutput.file_id == body.file_id)
                     .values(delivery_status="published", delivery_reason=None))
    await db.commit()
    return success_response({"slot_id": slot_id, "file_id": body.file_id})
