"""质检、隔离、返工、放行与配送路由（按角色分权）。

- 车间：登记单元产出（应交份+试样）、补交试样、发起返工、领取返工许可。
- 质检员：待检/隔离队列、质检与复核（不能检自产单元）、报废、质量追查。
- 客服：返工审批、返修批准、交期/质量总览。
- 配送员：只看/只领已放行应交份。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, UploadFile

from .. import qc as qc_flow
from .. import storage, workflow
from ..deps import current_user, get_db, require_roles
from ..db import now_iso, query_all, query_one
from ..errors import bad_request
from ..schemas import (
    ClaimReworkIn, DeliveryPickIn, DisposeIn, InspectIn, ProduceIn,
    ReworkCreateIn, ReworkDecisionIn, RecheckIn, SampleSupplyIn,
    TraceCloseIn, TraceOpenIn,
)

router = APIRouter(prefix="/api", tags=["qc"])

_workshop = require_roles("workshop")
_qc = require_roles("qc")
_service = require_roles("service")
_delivery = require_roles("delivery")


# ---------------------------------------------------------------------------
# 通用只读
# ---------------------------------------------------------------------------

@router.get("/qc/orders/{order_id}/units")
def order_units(order_id: int, user: dict = Depends(current_user), conn=Depends(get_db)):
    workflow.require_order_access(user, workflow.get_order(conn, order_id))
    return {"units": qc_flow.list_units_for_order(conn, order_id)}


@router.get("/qc/orders/{order_id}/summary")
def order_summary(order_id: int, user: dict = Depends(current_user), conn=Depends(get_db)):
    workflow.require_order_access(user, workflow.get_order(conn, order_id))
    return qc_flow.quality_summary(conn, order_id)


@router.get("/qc/units/{unit_id}/inspections")
def unit_inspections(unit_id: int, user: dict = Depends(current_user), conn=Depends(get_db)):
    unit = qc_flow._get_unit(conn, unit_id)
    workflow.require_order_access(user, workflow.get_order(conn, unit["order_id"]))
    return {"inspections": qc_flow.list_inspections(conn, unit_id)}


# ---------------------------------------------------------------------------
# 车间：产出登记 / 补试样 / 返工申请 / 领返工许可
# ---------------------------------------------------------------------------

@router.post("/workshop/units/{unit_id}/produce")
def produce_unit(unit_id: int, body: ProduceIn, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"unit": qc_flow.produce_unit(conn, user, unit_id, include_samples=body.include_samples)}


@router.post("/workshop/units/{unit_id}/samples")
def supply_samples(unit_id: int, body: SampleSupplyIn, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"unit": qc_flow.supply_unit_samples(conn, user, unit_id, body.count)}


@router.get("/workshop/rework-permits")
def claimable_rework_permits(user: dict = Depends(_workshop), conn=Depends(get_db)):
    rows = query_all(
        conn,
        """SELECT pm.*, o.order_no, o.title, o.quantity, o.delivery_date, rw.rework_no, rw.redo_qty
           FROM permits pm
           JOIN orders o ON o.id=pm.order_id
           LEFT JOIN rework_orders rw ON rw.id=pm.rework_order_id
           WHERE pm.status='issued' AND pm.permit_kind='rework' ORDER BY pm.issued_at""",
    )
    return {"permits": [dict(r) for r in rows]}


@router.get("/workshop/reworks")
def my_reworks(user: dict = Depends(_workshop), conn=Depends(get_db)):
    """车间查看与自己工单相关的返工单（客服接口对车间不可见，故单独提供）。"""
    rows = query_all(
        conn,
        """SELECT rw.* FROM rework_orders rw
           JOIN work_orders wo ON wo.id=rw.work_order_id
           WHERE wo.claimed_by_id=? ORDER BY rw.id DESC""",
        (user["id"],),
    )
    return {"reworks": [qc_flow.serialize_rework(conn, dict(r)) for r in rows]}


@router.post("/qc/units/{unit_id}/rework")
def create_rework(unit_id: int, body: ReworkCreateIn, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return {"rework": qc_flow.create_rework(conn, user, unit_id, body.reason, body.redo_qty, body.cost_bearer)}


@router.post("/rework-permits/{permit_id}/claim")
def claim_rework(permit_id: int, body: ClaimReworkIn, user: dict = Depends(_workshop), conn=Depends(get_db)):
    return qc_flow.claim_rework_permit(conn, user, permit_id, body.station)


# ---------------------------------------------------------------------------
# 质检员：队列 / 质检 / 复核 / 报废 / 追查 / 照片
# ---------------------------------------------------------------------------

@router.get("/qc/queue")
def qc_queue(user: dict = Depends(_qc), conn=Depends(get_db)):
    units = query_all(
        conn,
        """SELECT * FROM qc_units WHERE status IN ('waiting','inspecting','quarantined')
           ORDER BY order_id, seq_index, id""",
    )
    out = []
    for u in units:
        d = qc_flow.serialize_unit(conn, dict(u))
        wo = query_one(conn, "SELECT wo_no, operator_name FROM work_orders WHERE id=?", (u["work_order_id"],))
        order = query_one(conn, "SELECT order_no, title FROM orders WHERE id=?", (u["order_id"],))
        d["wo_no"] = wo["wo_no"] if wo else None
        d["operator_name"] = wo["operator_name"] if wo else None
        d["order_no"] = order["order_no"] if order else None
        d["order_title"] = order["title"] if order else None
        out.append(d)
    return {"units": out}


@router.post("/qc/units/{unit_id}/inspect")
def inspect(unit_id: int, body: InspectIn, user: dict = Depends(_qc), conn=Depends(get_db)):
    return {"unit": qc_flow.inspect_unit(conn, user, unit_id, body.checks.model_dump(),
                                         body.note, body.photo_file_ids)}


@router.post("/qc/units/{unit_id}/recheck")
def recheck(unit_id: int, body: RecheckIn, user: dict = Depends(_qc), conn=Depends(get_db)):
    return {"unit": qc_flow.recheck_unit(conn, user, unit_id, body.checks.model_dump(),
                                         body.note, body.photo_file_ids)}


@router.post("/qc/units/{unit_id}/dispose")
def dispose(unit_id: int, body: DisposeIn, user: dict = Depends(current_user), conn=Depends(get_db)):
    # 角色在 qc_flow 内细分（scrap: qc/service；repair: service）
    return {"unit": qc_flow.dispose_defects(conn, user, unit_id, body.action, body.note)}


@router.post("/qc/photos")
async def upload_qc_photo(order_id: int = Form(...), photo: UploadFile = File(...),
                          note: str = Form(""), user: dict = Depends(_qc), conn=Depends(get_db)):
    data = await photo.read()
    if not data:
        raise bad_request("EMPTY_FILE", "照片内容为空")
    if len(data) > 20 * 1024 * 1024:
        raise bad_request("FILE_TOO_LARGE", "照片超过 20MB 限制")
    name = photo.filename or "qc-photo.bin"
    mime = photo.content_type or "application/octet-stream"
    sf = storage.save_bytes(data, name, mime)
    now = now_iso()
    cur = conn.execute(
        """INSERT INTO files (order_id, proof_version_id, storage_key, original_name, mime, size_bytes,
                              sha256, kind, uploaded_by, created_at)
           VALUES (?, NULL, ?, ?, ?, ?, ?, 'attachment', ?, ?)""",
        (order_id, sf.storage_key, name, mime, sf.size_bytes, sf.sha256, user["id"], now),
    )
    return {"file_id": cur.lastrowid, "sha256": sf.sha256, "size_bytes": sf.size_bytes}


# ---------------------------------------------------------------------------
# 客服：返工审批 / 返修 / 返工与交期总览
# ---------------------------------------------------------------------------

@router.get("/service/reworks")
def service_reworks(user: dict = Depends(_service), conn=Depends(get_db)):
    return {"reworks": qc_flow.list_reworks(conn)}


@router.post("/rework/{rework_id}/decide")
def decide_rework(rework_id: int, body: ReworkDecisionIn, user: dict = Depends(_service), conn=Depends(get_db)):
    return {"rework": qc_flow.decide_rework(conn, user, rework_id, body.decision, body.note)}


@router.get("/service/quality-board")
def quality_board(user: dict = Depends(_service), conn=Depends(get_db)):
    """客服看交期与返工：所有进入生产（含质检）订单的数量对账。"""
    orders = query_all(
        conn,
        """SELECT DISTINCT o.* FROM orders o
           JOIN qc_units u ON u.order_id=o.id
           WHERE o.status NOT IN ('cancelled') ORDER BY o.delivery_date, o.id""",
    )
    board = []
    for o in orders:
        s = qc_flow.quality_summary(conn, o["id"])
        board.append({
            "order_id": o["id"], "order_no": o["order_no"], "title": o["title"],
            "delivery_date": o["delivery_date"], "status": o["status"],
            "ordered_qty": s["ordered_qty"], "not_started_qty": s["not_started_qty"],
            "released_qty": s["released_qty"], "delivered_qty": s["delivered_qty"],
            "quarantined_qty": s["quarantined_qty"],
            "waiting_inspection_qty": s["waiting_inspection_qty"],
            "open_delivery_gap": s["open_delivery_gap"], "open_rework_count": s["open_rework_count"],
            "fully_delivered": s["fully_delivered"],
        })
    return {"board": board}


# ---------------------------------------------------------------------------
# 配送：只领已放行应交份
# ---------------------------------------------------------------------------

@router.get("/delivery/deliverable")
def deliverable(user: dict = Depends(_delivery), conn=Depends(get_db)):
    return {"units": qc_flow.list_deliverable(conn, user)}


@router.post("/delivery/units/{unit_id}/pick")
def pick(unit_id: int, body: DeliveryPickIn, user: dict = Depends(_delivery), conn=Depends(get_db)):
    return qc_flow.pick_delivery(conn, user, unit_id, body.qty, body.note)


# ---------------------------------------------------------------------------
# 质量追查（配送领走后）
# ---------------------------------------------------------------------------

@router.post("/qc/orders/{order_id}/traces")
def open_trace(order_id: int, body: TraceOpenIn, user: dict = Depends(current_user), conn=Depends(get_db)):
    return {"trace": qc_flow.open_quality_trace(conn, user, order_id, body.unit_id, body.reason)}


@router.post("/qc/traces/{trace_id}/close")
def close_trace(trace_id: int, body: TraceCloseIn, user: dict = Depends(current_user), conn=Depends(get_db)):
    return {"trace": qc_flow.close_quality_trace(conn, user, trace_id, body.finding, body.closed_note)}


@router.get("/qc/orders/{order_id}/traces")
def list_traces(order_id: int, user: dict = Depends(current_user), conn=Depends(get_db)):
    workflow.require_order_access(user, workflow.get_order(conn, order_id))
    rows = query_all(conn, "SELECT * FROM quality_traces WHERE order_id=? ORDER BY id DESC", (order_id,))
    return {"traces": [qc_flow.serialize_trace(dict(r)) for r in rows]}
