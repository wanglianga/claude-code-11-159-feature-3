"""车间领单页接口：可领许可、争领（一次领取）、工单与完工。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from .. import workflow
from ..deps import get_db, require_roles
from ..schemas import ClaimIn
from ..serializers import serialize_permit

router = APIRouter(prefix="/api/workshop", tags=["workshop"])

_workshop = require_roles("workshop")


@router.get("/permits")
def claimable_permits(user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"permits": workflow.list_claimable_permits(conn)}


@router.post("/permits/{permit_id}/claim")
def claim_permit(permit_id: int, body: ClaimIn, user: dict = Depends(_workshop), conn=Depends(get_db)):
    result = workflow.claim_permit(conn, user, permit_id, body.station)
    return {"work_order": result["work_order"], "permit": serialize_permit(result["permit"])}


@router.get("/work-orders")
def work_orders(mine: bool = False, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"work_orders": workflow.list_work_orders(conn, user, mine=mine)}


@router.post("/work-orders/{wo_id}/complete")
def complete(wo_id: int, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"work_order": workflow.complete_work_order(conn, user, wo_id)}
