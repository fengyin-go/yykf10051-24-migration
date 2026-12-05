"""桩号格式迁移接口：批次迁移、切换、回滚、重迁移、核对与回执查询。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.migration import migration_service

router = APIRouter(prefix="/api/migration", tags=["桩号格式迁移"])


class BatchPayload(BaseModel):
    batch_size: int = Field(default=100, ge=1, le=1000)


@router.get("/phase")
def get_phase() -> dict[str, Any]:
    return migration_service.phase()


@router.post("/batches")
def run_batch(payload: BatchPayload) -> dict[str, Any]:
    return migration_service.migrate_batch(payload.batch_size)


@router.get("/mappings")
def get_mappings() -> dict[str, Any]:
    return {"items": migration_service.mappings()}


@router.get("/journal")
def get_journal() -> dict[str, Any]:
    return {"items": migration_service.journal()}


@router.post("/cutover")
def run_cutover() -> dict[str, Any]:
    return migration_service.cutover()


@router.post("/rollback")
def run_rollback() -> dict[str, Any]:
    return migration_service.rollback()


@router.post("/remigrate")
def run_remigrate(payload: BatchPayload) -> dict[str, Any]:
    return migration_service.remigrate(payload.batch_size)


@router.get("/verify")
def run_verify() -> dict[str, Any]:
    return migration_service.verify()


@router.get("/receipts")
def get_receipts(
    module: str | None = Query(default=None),
    business_no: str | None = Query(default=None),
) -> dict[str, Any]:
    return {"items": migration_service.receipts(module=module, business_no=business_no)}


@router.get("/grade-range")
def grade_range(
    start_meter: int = Query(..., ge=0),
    end_meter: int = Query(..., ge=0),
) -> dict[str, Any]:
    return migration_service.grades_in_meter_range(start_meter, end_meter)
