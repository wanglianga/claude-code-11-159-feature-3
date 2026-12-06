"""质检、隔离、返工、放行与配送的业务工作流（全部在显式写事务内）。

核心不变量（对应需求）：
1. 单元生成策略全系统唯一一套（固定每单元最多 config.QC_UNIT_SIZE 份连续应交份），
   在车间领取工单开工前就写定 production_plan + qc_units；质检失败后绝不允许临时拆小、
   重命名或把原单元改称合格。
2. 产出按连续序号登记，应交份(due)与试样(sample)分开计数；试样独立计号，绝不占用客户订购数量；
   每个单元的 2 份试样随该单元最后一份应交份一起完成，并以关联序号挂到该单元。
3. 每个放行单元 = 同订单 + 同校样 + 同纸批的一段连续应交份（≤单元上限），且必须备齐 2 份试样。
4. 质检四项检查字段固定：内容与签样一致 / 纸张 / 双面方向 / 污损；任一不合格整单元隔离，
   记录照片或说明。质检员不能批准自己刚生产的单元（生产与质检为两个独立角色）。
5. 检查记录只增不改：复核(纠错)另起 is_recheck 记录并保留原意见与复核人，失败记录不能被
   原操作员删除或覆盖重录；隔离的坏件只能经返工补产抵缺口，不能与新好件重复计为可交。
6. 返工单写明原隔离单元、允许重做数量、原因与成本承担；客服批准后车间另领新生产许可；
   返工合格件抵原应交缺口；原坏件转报废或经批准返修，实物状态闭合。
7. 配送只能领已放行(released_qty)的应交份；待检/隔离/未检完单元不可交付，数量对回客户订购与实交。

注意：这里的“两份试样”是虚构合同抽检规则，不声称两份样本能统计证明全批无缺陷。
"""
from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from . import config
from .audit import add_event
from .db import now_iso, query_all, query_one, transaction
from .errors import bad_request, conflict, forbidden, not_found

QC_FIELDS = ("check_content", "check_paper", "check_duplex", "check_soil")
QC_FIELD_LABELS = {
    "check_content": "内容与签样一致",
    "check_paper": "纸张",
    "check_duplex": "双面方向",
    "check_soil": "污损",
}


# ---------------------------------------------------------------------------
# 基础读取
# ---------------------------------------------------------------------------

def get_user(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    u = query_one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
    if not u:
        raise not_found("用户不存在")
    return u


def get_order(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    o = query_one(conn, "SELECT * FROM orders WHERE id=?", (order_id,))
    if not o:
        raise not_found("订单不存在")
    return o


def _get_wo(conn: sqlite3.Connection, wo_id: int) -> dict[str, Any]:
    wo = query_one(conn, "SELECT * FROM work_orders WHERE id=?", (wo_id,))
    if not wo:
        raise not_found("工单不存在")
    return wo


def _get_unit(conn: sqlite3.Connection, unit_id: int) -> dict[str, Any]:
    u = query_one(conn, "SELECT * FROM qc_units WHERE id=?", (unit_id,))
    if not u:
        raise not_found("质检单元不存在")
    return u


def _get_plan(conn: sqlite3.Connection, wo_id: int) -> dict[str, Any] | None:
    return query_one(conn, "SELECT * FROM production_plans WHERE work_order_id=?", (wo_id,))


def _unit_sample_count(conn: sqlite3.Connection, unit_id: int) -> int:
    row = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE unit_id=? AND item_kind='sample'",
        (unit_id,),
    )
    return int(row["c"])


def _unit_due_count(conn: sqlite3.Connection, unit_id: int) -> int:
    row = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE unit_id=? AND item_kind='due'",
        (unit_id,),
    )
    return int(row["c"])


def _picked_qty(conn: sqlite3.Connection, unit_id: int) -> int:
    row = query_one(conn, "SELECT COALESCE(SUM(picked_qty),0) AS s FROM delivery_picks WHERE unit_id=?", (unit_id,))
    return int(row["s"])


def _rework_id_for_unit(conn: sqlite3.Connection, unit: dict[str, Any]) -> int | None:
    """返工补产单元 → 对应返工单 id（produced_items.rework_id 引用返工单）。"""
    if unit.get("rework_of_unit_id") is None:
        return None
    rw = query_one(conn, "SELECT id FROM rework_orders WHERE new_unit_id=?", (unit["id"],))
    return rw["id"] if rw else None


# ---------------------------------------------------------------------------
# 开工前固定单元生成（唯一一套策略）
# ---------------------------------------------------------------------------

def ensure_production_plan(conn: sqlite3.Connection, wo: dict[str, Any]) -> dict[str, Any]:
    """领取工单开工时调用：按固定策略一次性写定计划与全部单元。幂等。"""
    existing = _get_plan(conn, wo["id"])
    if existing:
        return existing
    order = get_order(conn, wo["order_id"])
    qty = int(order["quantity"])
    unit_size = config.QC_UNIT_SIZE
    samples = config.QC_SAMPLES_PER_UNIT
    total_units = math.ceil(qty / unit_size) if qty > 0 else 0
    now = now_iso()
    paper_batch = f"LOT-{wo['wo_no']}"  # 同一工单同一纸批；同订单同校样同纸批构成放行单元
    cur = conn.execute(
        """INSERT INTO production_plans
           (work_order_id, order_id, proof_version_id, unit_strategy, unit_size, samples_per_unit,
            order_qty, total_units, planned_due_copies, planned_samples, created_at)
           VALUES (?, ?, ?, 'fixed_20', ?, ?, ?, ?, ?, ?, ?)""",
        (wo["id"], order["id"], wo["proof_version_id"], unit_size, samples,
         qty, total_units, qty, total_units * samples, now),
    )
    plan_id = cur.lastrowid
    for i in range(1, total_units + 1):
        seq_from = (i - 1) * unit_size + 1
        seq_to = min(i * unit_size, qty)
        due_count = seq_to - seq_from + 1
        unit_no = f"QC-{wo['wo_no']}-U{i:02d}"
        conn.execute(
            """INSERT INTO qc_units (unit_no, work_order_id, order_id, proof_version_id, paper_batch,
                                     seq_index, seq_from, seq_to, due_count, sample_count, status,
                                     created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?, ?)""",
            (unit_no, wo["id"], order["id"], wo["proof_version_id"], paper_batch,
             i, seq_from, seq_to, due_count, samples, now, now),
        )
    add_event(conn, "qc_plan_fixed", order_id=order["id"],
              detail={"work_order_id": wo["id"], "wo_no": wo["wo_no"], "strategy": "fixed_20",
                      "unit_size": unit_size, "samples_per_unit": samples, "order_qty": qty,
                      "total_units": total_units, "planned_samples": total_units * samples,
                      "paper_batch": paper_batch})
    return query_one(conn, "SELECT * FROM production_plans WHERE id=?", (plan_id,))


# ---------------------------------------------------------------------------
# 产出登记（连续序号；应交份与试样分开）
# ---------------------------------------------------------------------------

def produce_unit(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                 *, include_samples: bool = True) -> dict[str, Any]:
    if user["role"] != "workshop":
        raise forbidden("只有车间账号可以登记生产产出")
    unit = _get_unit(conn, unit_id)
    wo = _get_wo(conn, unit["work_order_id"])
    if wo["status"] not in ("active", "completed"):
        raise conflict("WO_NOT_ACTIVE", f"工单当前状态为 {wo['status']}，不能登记产出")
    if _unit_due_count(conn, unit_id) >= unit["due_count"]:
        raise conflict("UNIT_ALREADY_PRODUCED", f"单元 {unit['unit_no']} 的应交份已登记，不能重复生产")
    now = now_iso()
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        if _unit_due_count(conn, unit_id) >= fresh["due_count"]:
            raise conflict("UNIT_ALREADY_PRODUCED", "该单元应交份已登记")
        # 应交份：在本工单 due 序号内连续追加，序号落在单元区间
        max_due = query_one(
            conn,
            "SELECT COALESCE(MAX(seq_no),0) AS m FROM produced_items WHERE work_order_id=? AND item_kind='due'",
            (wo["id"],),
        )["m"]
        rework_id = _rework_id_for_unit(conn, fresh)
        produced = 0
        for seq in range(fresh["seq_from"], fresh["seq_to"] + 1):
            # 原工单 due 序号必须与全局连续衔接；返工工单从 1 重新连续
            if fresh["rework_of_unit_id"] is None:
                expect_seq = max_due + produced + 1
                if seq != expect_seq:
                    raise conflict("SEQ_GAP", "应交份必须按连续序号登记，检测到序号断档")
            conn.execute(
                """INSERT INTO produced_items (work_order_id, order_id, item_kind, seq_no, unit_id,
                                               rework_id, item_status, produced_by_id, produced_at)
                   VALUES (?, ?, 'due', ?, ?, ?, 'ok', ?, ?)""",
                (wo["id"], fresh["order_id"], seq, fresh["id"],
                 rework_id, user["id"], now),
            )
            produced += 1
        sample_note = 0
        if include_samples:
            sample_note = _insert_samples(conn, wo, fresh, user, now, fresh["sample_count"])
        conn.execute("UPDATE qc_units SET updated_at=? WHERE id=?", (now, fresh["id"]))
        add_event(conn, "unit_produced", order_id=fresh["order_id"], user=user,
                  detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"],
                          "due_produced": produced, "samples_produced": sample_note,
                          "seq_range": [fresh["seq_from"], fresh["seq_to"]],
                          "rework_of_unit_id": fresh["rework_of_unit_id"]})
        return serialize_unit(conn, _get_unit(conn, unit_id))


def _insert_samples(conn: sqlite3.Connection, wo: dict[str, Any], unit: dict[str, Any],
                    user: dict[str, Any], now: str, want: int) -> int:
    """登记挂到该单元的试样（试样在工单内全局连续计号，独立于应交份）。"""
    existing = _unit_sample_count(conn, unit["id"])
    room = unit["sample_count"] - existing
    take = min(want, room)
    if take <= 0:
        return 0
    max_sample = query_one(
        conn,
        "SELECT COALESCE(MAX(seq_no),0) AS m FROM produced_items WHERE work_order_id=? AND item_kind='sample'",
        (wo["id"],),
    )["m"]
    rework_id = _rework_id_for_unit(conn, unit)
    for k in range(1, take + 1):
        seq = max_sample + k
        conn.execute(
            """INSERT INTO produced_items (work_order_id, order_id, item_kind, seq_no, unit_id,
                                           rework_id, item_status, produced_by_id, produced_at)
               VALUES (?, ?, 'sample', ?, ?, ?, 'ok', ?, ?)""",
            (wo["id"], unit["order_id"], seq, unit["id"],
             rework_id, user["id"], now),
        )
    return take


def supply_unit_samples(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int, count: int) -> dict[str, Any]:
    """补交试样（演示“少一试样/待补试样”）：只能补足到本单元固定的 2 份，不能多占。"""
    if user["role"] != "workshop":
        raise forbidden("只有车间账号可以补交试样")
    if count <= 0:
        raise bad_request("SAMPLE_QTY_INVALID", "补交试样数量必须大于 0")
    unit = _get_unit(conn, unit_id)
    wo = _get_wo(conn, unit["work_order_id"])
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        existing = _unit_sample_count(conn, unit_id)
        if existing >= fresh["sample_count"]:
            raise conflict("SAMPLES_COMPLETE", f"单元 {fresh['unit_no']} 试样已齐（{fresh['sample_count']} 份）")
        if existing + count > fresh["sample_count"]:
            raise conflict("SAMPLE_OVER_LIMIT",
                           f"该单元只需 {fresh['sample_count']} 份试样，现有 {existing} 份，最多再补 {fresh['sample_count'] - existing} 份")
        if _unit_due_count(conn, unit_id) < fresh["due_count"]:
            raise conflict("UNIT_NOT_PRODUCED", "试样随单元最后一份应交份一起完成，请先登记该单元应交份")
        now = now_iso()
        added = _insert_samples(conn, wo, fresh, user, now, count)
        conn.execute("UPDATE qc_units SET updated_at=? WHERE id=?", (now, fresh["id"]))
        add_event(conn, "unit_samples_supplied", order_id=fresh["order_id"], user=user,
                  detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"], "added": added,
                          "total_samples": existing + added})
        return serialize_unit(conn, _get_unit(conn, unit_id))


def _assert_unit_ready_for_qc(conn: sqlite3.Connection, unit: dict[str, Any]) -> None:
    if _unit_due_count(conn, unit["id"]) < unit["due_count"]:
        raise conflict("UNIT_NOT_PRODUCED", "该单元应交份尚未按连续序号登记完成，不能质检")
    samples = _unit_sample_count(conn, unit["id"])
    if samples < unit["sample_count"]:
        raise conflict("SAMPLES_MISSING",
                       f"该单元还缺 {unit['sample_count'] - samples} 份带关联序号试样，车间补齐后才能质检（待补试样）")


# ---------------------------------------------------------------------------
# 质检办理（独立角色，四项固定字段，失败整单元隔离）
# ---------------------------------------------------------------------------

def _validate_checks(checks: dict[str, Any]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for f in QC_FIELDS:
        if f not in checks:
            raise bad_request("CHECK_FIELD_MISSING", f"缺少固定检查字段：{QC_FIELD_LABELS[f]}")
        normalized[f] = 1 if bool(checks[f]) else 0
    return normalized


def _create_evidence(conn: sqlite3.Connection, inspection_id: int, unit: dict[str, Any],
                     note: str, photo_file_ids: list[int]) -> None:
    now = now_iso()
    for fid in photo_file_ids:
        conn.execute(
            """INSERT INTO qc_evidences (inspection_id, unit_id, order_id, file_id, note, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (inspection_id, unit["id"], unit["order_id"], fid, note, now),
        )
    if not photo_file_ids and note:
        conn.execute(
            """INSERT INTO qc_evidences (inspection_id, unit_id, order_id, file_id, note, created_at)
               VALUES (?, ?, ?, NULL, ?, ?)""",
            (inspection_id, unit["id"], unit["order_id"], note, now),
        )


def inspect_unit(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                 checks: dict[str, Any], note: str, photo_file_ids: list[int] | None = None) -> dict[str, Any]:
    if user["role"] != "qc":
        raise forbidden("只有质检员可以办理质检")
    unit = _get_unit(conn, unit_id)
    wo = _get_wo(conn, unit["work_order_id"])
    # 独立角色：质检员不能批准自己刚生产的单元
    if wo["claimed_by_id"] == user["id"]:
        raise forbidden("质检员不能检验自己刚生产的单元，请由其他独立质检员办理")
    if not note.strip() and not (photo_file_ids or []):
        raise bad_request("EVIDENCE_REQUIRED", "质检必须记录照片或填写说明（至少其一）")
    normalized = _validate_checks(checks)
    photo_file_ids = photo_file_ids or []
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        if fresh["status"] not in ("waiting", "inspecting"):
            raise conflict("UNIT_NOT_INSPECTABLE",
                           f"单元当前状态为 {fresh['status']}，不能新建质检；纠错请走复核，隔离件请走返工")
        _assert_unit_ready_for_qc(conn, fresh)
        fail_fields = [QC_FIELD_LABELS[f] for f in QC_FIELDS if normalized[f] == 0]
        verdict = "failed" if fail_fields else "passed"
        now = now_iso()
        cur = conn.execute(
            """INSERT INTO qc_inspections (unit_id, order_id, inspector_id, inspector_name, is_recheck,
                                           recheck_of_id, check_content, check_paper, check_duplex, check_soil,
                                           verdict, fail_fields, note, created_at)
               VALUES (?, ?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (fresh["id"], fresh["order_id"], user["id"], user["display_name"],
             normalized["check_content"], normalized["check_paper"], normalized["check_duplex"],
             normalized["check_soil"], verdict, json.dumps(fail_fields, ensure_ascii=False),
             note.strip(), now),
        )
        inspection_id = cur.lastrowid
        _create_evidence(conn, inspection_id, fresh, note.strip(), photo_file_ids)

        if verdict == "passed":
            conn.execute(
                "UPDATE qc_units SET status='passed', released_qty=?, updated_at=? WHERE id=?",
                (fresh["due_count"], now, fresh["id"]),
            )
            # 单元内应交份标记合格
            conn.execute("UPDATE produced_items SET item_status='ok' WHERE unit_id=? AND item_kind='due'",
                         (fresh["id"],))
            # 返工补产单元质检合格：返工单收口，合格件抵原应交缺口（不与原坏件重复计可交）
            complete_rework_after_qc(conn, fresh)
            add_event(conn, "qc_passed", order_id=fresh["order_id"], user=user,
                      detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"],
                              "released_qty": fresh["due_count"], "inspection_id": inspection_id,
                              "is_rework_unit": fresh["rework_of_unit_id"] is not None})
        else:
            conn.execute(
                "UPDATE qc_units SET status='quarantined', released_qty=0, updated_at=? WHERE id=?",
                (now, fresh["id"]),
            )
            conn.execute("UPDATE produced_items SET item_status='defect' WHERE unit_id=? AND item_kind='due'",
                         (fresh["id"],))
            add_event(conn, "qc_quarantined", order_id=fresh["order_id"], user=user,
                      detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"], "fail_fields": fail_fields,
                              "quarantined_qty": fresh["due_count"], "inspection_id": inspection_id,
                              "note": note.strip(), "photo_count": len(photo_file_ids)})
        return serialize_unit(conn, _get_unit(conn, unit_id))


def recheck_unit(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                 checks: dict[str, Any], note: str, photo_file_ids: list[int] | None = None) -> dict[str, Any]:
    """复核/纠错：另起记录，保留原意见与复核人；不覆盖、不删除原记录。

    复核人必须与原质检员不同；隔离件即便复核判合格也不自动复活，只能走返工补产抵缺口。
    已放行单元若复核发现不合格，未被配送领走的撤回放行转隔离；已领走的转质量追查。
    """
    if user["role"] != "qc":
        raise forbidden("只有质检员可以办理复核")
    unit = _get_unit(conn, unit_id)
    normalized = _validate_checks(checks)
    photo_file_ids = photo_file_ids or []
    if not note.strip() and not photo_file_ids:
        raise bad_request("EVIDENCE_REQUIRED", "复核必须记录照片或填写说明（至少其一）")
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        if fresh["status"] not in ("passed", "quarantined"):
            raise conflict("UNIT_NOT_RECHECKABLE", f"单元状态为 {fresh['status']}，暂不能复核")
        original = query_one(
            conn, "SELECT * FROM qc_inspections WHERE unit_id=? ORDER BY id DESC LIMIT 1", (fresh["id"],))
        if not original:
            raise conflict("NO_ORIGINAL_INSPECTION", "该单元尚无原始质检记录，不能复核")
        if original["inspector_id"] == user["id"]:
            raise forbidden("复核必须由另一名独立质检员办理，不能复核自己的检查结论")
        fail_fields = [QC_FIELD_LABELS[f] for f in QC_FIELDS if normalized[f] == 0]
        verdict = "failed" if fail_fields else "passed"
        now = now_iso()
        cur = conn.execute(
            """INSERT INTO qc_inspections (unit_id, order_id, inspector_id, inspector_name, is_recheck,
                                           recheck_of_id, check_content, check_paper, check_duplex, check_soil,
                                           verdict, fail_fields, note, created_at)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (fresh["id"], fresh["order_id"], user["id"], user["display_name"], original["id"],
             normalized["check_content"], normalized["check_paper"], normalized["check_duplex"],
             normalized["check_soil"], verdict, json.dumps(fail_fields, ensure_ascii=False),
             note.strip(), now),
        )
        inspection_id = cur.lastrowid
        _create_evidence(conn, inspection_id, fresh, note.strip(), photo_file_ids)

        effect = "record_only"
        if fresh["status"] == "passed" and verdict == "failed":
            picked = _picked_qty(conn, fresh["id"])
            if picked > 0:
                # 已被配送领走：不能撤回实物，立质量追查，放行账上保留但记录风险
                conn.execute(
                    """INSERT INTO quality_traces (order_id, unit_id, raised_by_id, reason, finding, status, created_at)
                       VALUES (?, ?, ?, ?, ?, 'open', ?)""",
                    (fresh["order_id"], fresh["id"], user["id"],
                     f"复核发现不合格但已配送 {picked} 份：{ '、'.join(fail_fields) }", note.strip(), now),
                )
                effect = "trace_opened_after_delivery"
            else:
                conn.execute(
                    "UPDATE qc_units SET status='quarantined', released_qty=0, updated_at=? WHERE id=?",
                    (now, fresh["id"]),
                )
                conn.execute(
                    "UPDATE produced_items SET item_status='defect' WHERE unit_id=? AND item_kind='due'",
                    (fresh["id"],),
                )
                effect = "release_withdrawn"
        elif fresh["status"] == "quarantined" and verdict == "passed":
            # 仅作纠错留痕：坏件不复活，仍需返工补产
            effect = "record_only_quarantine_stands"
        add_event(conn, "qc_recheck", order_id=fresh["order_id"], user=user,
                  detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"], "recheck_of": original["id"],
                          "original_inspector": original["inspector_name"], "verdict": verdict,
                          "fail_fields": fail_fields, "effect": effect, "inspection_id": inspection_id})
        return serialize_unit(conn, _get_unit(conn, unit_id))


# ---------------------------------------------------------------------------
# 返工申请 → 客服批准 → 新生产许可 → 车间领取补产 → 质检抵缺口
# ---------------------------------------------------------------------------

def create_rework(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                  reason: str, redo_qty: int | None, cost_bearer: str) -> dict[str, Any]:
    if user["role"] != "workshop":
        raise forbidden("只有车间可以针对隔离单元发起返工申请")
    if cost_bearer not in ("workshop", "customer", "factory"):
        raise bad_request("COST_BEARER_INVALID", "成本承担方只能是 workshop/customer/factory")
    unit = _get_unit(conn, unit_id)
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        if fresh["status"] != "quarantined":
            raise conflict("UNIT_NOT_QUARANTINED", "只有隔离单元才能发起返工")
        open_rw = query_one(
            conn,
            "SELECT id FROM rework_orders WHERE source_unit_id=? AND status IN ('requested','approved','claimed')",
            (fresh["id"],),
        )
        if open_rw:
            raise conflict("REWORK_ALREADY_OPEN", "该隔离单元已有进行中的返工申请，不能重复申请")
        qty = int(redo_qty) if redo_qty else fresh["due_count"]
        if qty <= 0 or qty > fresh["due_count"]:
            raise bad_request("REDO_QTY_INVALID",
                              f"允许重做数量必须在 1..{fresh['due_count']}（隔离应交份）之间")
        wo = _get_wo(conn, fresh["work_order_id"])
        now = now_iso()
        rework_no = f"RW-{fresh['id']:06d}"
        cur = conn.execute(
            """INSERT INTO rework_orders (rework_no, order_id, source_unit_id, work_order_id, reason, redo_qty,
                                          cost_bearer, status, requested_by_id, requested_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?)""",
            (rework_no, fresh["order_id"], fresh["id"], wo["id"], reason.strip(), qty,
             cost_bearer, user["id"], now),
        )
        rid = cur.lastrowid
        add_event(conn, "rework_requested", order_id=fresh["order_id"], user=user,
                  detail={"rework_id": rid, "rework_no": rework_no, "source_unit": fresh["unit_no"],
                          "redo_qty": qty, "reason": reason.strip(), "cost_bearer": cost_bearer})
        return serialize_rework(conn, query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rid,)))


def decide_rework(conn: sqlite3.Connection, user: dict[str, Any], rework_id: int,
                  decision: str, note: str) -> dict[str, Any]:
    if user["role"] != "service":
        raise forbidden("只有客服可以批准或驳回返工申请")
    rw = query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rework_id,))
    if not rw:
        raise not_found("返工单不存在")
    with transaction(conn):
        fresh = query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rework_id,))
        if fresh["status"] != "requested":
            raise conflict("REWORK_NOT_OPEN", f"返工单当前状态为 {fresh['status']}，已受理")
        now = now_iso()
        if decision == "reject":
            conn.execute(
                "UPDATE rework_orders SET status='rejected', decided_by_id=?, decided_at=?, decision_note=? WHERE id=?",
                (user["id"], now, note.strip(), rework_id),
            )
            add_event(conn, "rework_rejected", order_id=fresh["order_id"], user=user,
                      detail={"rework_id": rework_id, "note": note.strip()})
            return serialize_rework(conn, query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rework_id,)))

        # 批准：基于同订单同校样同规格签发一张返工专用生产许可
        order = get_order(conn, fresh["order_id"])
        unit = _get_unit(conn, fresh["source_unit_id"])
        from .serializers import canonical_spec_hash
        frozen = json.loads(order["frozen_spec_json"]) if order["frozen_spec_json"] else {}
        spec_hash = canonical_spec_hash(frozen) if frozen else ""
        permit_no = f"PMT-RW{rework_id:06d}"
        cur = conn.execute(
            """INSERT INTO permits (permit_no, order_id, proof_version_id, spec_version, spec_hash,
                                    permit_kind, rework_order_id, status, issued_at)
               VALUES (?, ?, ?, ?, ?, 'rework', ?, 'issued', ?)""",
            (permit_no, order["id"], unit["proof_version_id"], order["spec_version"],
             spec_hash, rework_id, now),
        )
        permit_id = cur.lastrowid
        conn.execute(
            """UPDATE rework_orders SET status='approved', decided_by_id=?, decided_at=?, decision_note=?,
                                        new_permit_id=? WHERE id=?""",
            (user["id"], now, note.strip(), permit_id, rework_id),
        )
        add_event(conn, "rework_approved", order_id=order["id"], user=user,
                  detail={"rework_id": rework_id, "rework_no": fresh["rework_no"],
                          "new_permit_id": permit_id, "permit_no": permit_no,
                          "source_unit": unit["unit_no"], "redo_qty": fresh["redo_qty"],
                          "cost_bearer": fresh["cost_bearer"]})
        return serialize_rework(conn, query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rework_id,)))


def claim_rework_permit(conn: sqlite3.Connection, user: dict[str, Any], permit_id: int,
                        station: str) -> dict[str, Any]:
    """车间领取返工许可：生成返工工单与一个返工补产单元（指向原隔离单元）。"""
    if user["role"] != "workshop":
        raise forbidden("只有车间账号可以领取返工生产许可")
    permit = query_one(conn, "SELECT * FROM permits WHERE id=?", (permit_id,))
    if not permit or permit["permit_kind"] != "rework":
        raise not_found("返工生产许可不存在")
    with transaction(conn):
        fresh = query_one(conn, "SELECT * FROM permits WHERE id=?", (permit_id,))
        if fresh["status"] == "claimed":
            raise conflict("ALREADY_CLAIMED", "该返工许可已被领取")
        if fresh["status"] != "issued":
            raise conflict("PERMIT_NOT_CLAIMABLE", f"许可状态为 {fresh['status']}，不可领取")
        rw = query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (fresh["rework_order_id"],))
        if not rw or rw["status"] != "approved":
            raise conflict("REWORK_NOT_APPROVED", "返工申请未处于已批准状态")
        source = _get_unit(conn, rw["source_unit_id"])
        now = now_iso()
        station_name = station.strip() or user.get("station") or ""
        cur = conn.execute(
            """UPDATE permits SET status='claimed', claimed_at=?, claimed_by_id=?, claimed_by_name=?,
                                   station=?, started_at=? WHERE id=? AND status='issued'""",
            (now, user["id"], user["display_name"], station_name, now, permit_id),
        )
        if cur.rowcount != 1:
            raise conflict("ALREADY_CLAIMED", "并发争夺中该返工许可已被领取")
        wo_no = f"WO-RW{rw['id']:06d}"
        cur = conn.execute(
            """INSERT INTO work_orders (wo_no, permit_id, order_id, proof_version_id, claimed_by_id,
                                        operator_name, station, claimed_at, started_at, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
            (wo_no, permit_id, fresh["order_id"], fresh["proof_version_id"], user["id"],
             user["display_name"], station_name, now, now),
        )
        wo_id = cur.lastrowid
        conn.execute("UPDATE permits SET work_order_id=? WHERE id=?", (wo_id, permit_id))
        # 返工补产单元：序号 1..redo_qty，沿用原单元纸批，指向原隔离单元
        unit_no = f"QC-RW{rw['id']:06d}-U01"
        cur = conn.execute(
            """INSERT INTO qc_units (unit_no, work_order_id, order_id, proof_version_id, paper_batch,
                                     seq_index, seq_from, seq_to, due_count, sample_count,
                                     rework_of_unit_id, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, 'waiting', ?, ?)""",
            (unit_no, wo_id, fresh["order_id"], fresh["proof_version_id"], source["paper_batch"],
             rw["redo_qty"], rw["redo_qty"], source["sample_count"], source["id"], now, now),
        )
        new_unit_id = cur.lastrowid
        conn.execute(
            "UPDATE rework_orders SET status='claimed', new_work_order_id=?, new_unit_id=? WHERE id=?",
            (wo_id, new_unit_id, rw["id"]),
        )
        add_event(conn, "rework_permit_claimed", order_id=fresh["order_id"], user=user,
                  detail={"rework_id": rw["id"], "permit_no": fresh["permit_no"], "wo_no": wo_no,
                          "new_unit_id": new_unit_id, "source_unit": source["unit_no"],
                          "redo_qty": rw["redo_qty"]})
        return {
            "rework": serialize_rework(conn, query_one(conn, "SELECT * FROM rework_orders WHERE id=?", (rw["id"],))),
            "work_order": dict(query_one(conn, "SELECT * FROM work_orders WHERE id=?", (wo_id,))),
            "unit": serialize_unit(conn, _get_unit(conn, new_unit_id)),
        }


def complete_rework_after_qc(conn: sqlite3.Connection, unit: dict[str, Any]) -> None:
    """返工补产单元质检通过后：把返工单收口为 done（合格件抵原缺口），返工工单完工。调用方事务内。"""
    if unit["rework_of_unit_id"] is None:
        return
    rw = query_one(conn, "SELECT * FROM rework_orders WHERE new_unit_id=?", (unit["id"],))
    if rw and rw["status"] == "claimed":
        now = now_iso()
        conn.execute(
            "UPDATE rework_orders SET status='done', completed_at=? WHERE id=?",
            (now, rw["id"]),
        )
        if rw["new_work_order_id"]:
            conn.execute(
                "UPDATE work_orders SET status='completed', completed_at=? WHERE id=? AND status='active'",
                (now, rw["new_work_order_id"]),
            )
        add_event(conn, "rework_done", order_id=unit["order_id"],
                  detail={"rework_id": rw["id"], "rework_no": rw["rework_no"],
                          "source_unit_id": rw["source_unit_id"], "good_qty_offset": unit["due_count"],
                          "rework_work_order_id": rw["new_work_order_id"]})


# ---------------------------------------------------------------------------
# 原坏件实物闭合：报废 / 经批准返修
# ---------------------------------------------------------------------------

def dispose_defects(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                    action: str, note: str) -> dict[str, Any]:
    unit = _get_unit(conn, unit_id)
    if action not in ("scrap", "repair"):
        raise bad_request("DISPOSE_ACTION_INVALID", "实物处置只能是 scrap（报废）或 repair（返修）")
    if action == "repair" and user["role"] != "service":
        raise forbidden("返修必须经客服批准")
    if action == "scrap" and user["role"] not in ("qc", "service"):
        raise forbidden("只有质检员或客服可以办理报废")
    if not note.strip():
        raise bad_request("DISPOSE_NOTE_REQUIRED", "实物处置必须填写说明以便追溯")
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        defects = query_all(
            conn,
            "SELECT * FROM produced_items WHERE unit_id=? AND item_kind='due' AND item_status='defect'",
            (fresh["id"],),
        )
        if not defects:
            raise conflict("NO_DEFECT_ITEMS", "该单元没有待处置的坏件")
        target_status = "scrapped" if action == "scrap" else "repaired"
        conn.execute(
            "UPDATE produced_items SET item_status=? WHERE unit_id=? AND item_kind='due' AND item_status='defect'",
            (target_status, fresh["id"]),
        )
        # 原隔离单元实物闭合（rework_planned 表示已转返工流程；closed 表示实物已全部处置）
        conn.execute(
            "UPDATE qc_units SET status=?, updated_at=? WHERE id=?",
            ("closed", now_iso(), fresh["id"]),
        )
        add_event(conn, "defects_disposed", order_id=fresh["order_id"], user=user,
                  detail={"unit_id": fresh["id"], "unit_no": fresh["unit_no"], "action": action,
                          "item_count": len(defects), "note": note.strip()})
        return serialize_unit(conn, _get_unit(conn, unit_id))


# ---------------------------------------------------------------------------
# 配送：只能领已放行应交份
# ---------------------------------------------------------------------------

def list_deliverable(conn: sqlite3.Connection, user: dict[str, Any]) -> list[dict[str, Any]]:
    if user["role"] != "delivery":
        raise forbidden("只有配送员可以查看可交付清单")
    rows = query_all(
        conn,
        """SELECT u.*, o.order_no, o.title, o.quantity AS order_qty, o.delivery_date
           FROM qc_units u JOIN orders o ON o.id=u.order_id
           WHERE u.released_qty > 0
           ORDER BY u.order_id, u.seq_index""",
    )
    out = []
    for r in rows:
        picked = _picked_qty(conn, r["id"])
        remaining = int(r["released_qty"]) - picked
        if remaining <= 0:
            continue
        d = serialize_unit(conn, dict(r))
        d["order_no"] = r["order_no"]
        d["title"] = r["title"]
        d["order_qty"] = r["order_qty"]
        d["delivery_date"] = r["delivery_date"]
        d["picked_qty"] = picked
        d["pickable_qty"] = remaining
        out.append(d)
    return out


def pick_delivery(conn: sqlite3.Connection, user: dict[str, Any], unit_id: int,
                  qty: int, note: str) -> dict[str, Any]:
    if user["role"] != "delivery":
        raise forbidden("只有配送员可以领取待交付件")
    if qty <= 0:
        raise bad_request("PICK_QTY_INVALID", "领取数量必须大于 0")
    unit = _get_unit(conn, unit_id)
    with transaction(conn):
        fresh = _get_unit(conn, unit_id)
        # 未检完/隔离/待检单元 released_qty=0，天然不可领
        if fresh["released_qty"] <= 0 or fresh["status"] not in ("passed",):
            raise conflict("UNIT_NOT_RELEASED",
                           "该单元尚未质检放行（待检或隔离中），未检完不得提前交付")
        picked = _picked_qty(conn, fresh["id"])
        available = int(fresh["released_qty"]) - picked
        if qty > available:
            raise conflict("PICK_EXCEEDS_RELEASED",
                           f"可领已放行应交份仅剩 {available} 份，不能领取 {qty} 份")
        now = now_iso()
        cur = conn.execute(
            """INSERT INTO delivery_picks (order_id, unit_id, picked_qty, delivery_user_id,
                                           delivery_name, picked_at, note)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (fresh["order_id"], fresh["id"], qty, user["id"], user["display_name"], now, note.strip()),
        )
        pick_id = cur.lastrowid
        add_event(conn, "delivery_picked", order_id=fresh["order_id"], user=user,
                  detail={"pick_id": pick_id, "unit_id": fresh["id"], "unit_no": fresh["unit_no"],
                          "picked_qty": qty, "released_qty": fresh["released_qty"]})
        _maybe_complete_order(conn, fresh["order_id"])
        return {
            "pick": dict(query_one(conn, "SELECT * FROM delivery_picks WHERE id=?", (pick_id,))),
            "unit": serialize_unit(conn, _get_unit(conn, unit_id)),
        }


def _maybe_complete_order(conn: sqlite3.Connection, order_id: int) -> None:
    """客户订购数量全部由已放行应交份配送领走 → 订单完结（调用方事务内）。"""
    summary = quality_summary(conn, order_id)
    if summary["fully_delivered"]:
        conn.execute(
            "UPDATE orders SET status='completed', updated_at=? WHERE id=? AND status<>'cancelled'",
            (now_iso(), order_id),
        )
        add_event(conn, "order_completed_by_delivery", order_id=order_id,
                  detail={"ordered_qty": summary["ordered_qty"], "delivered_qty": summary["delivered_qty"],
                          "released_qty": summary["released_qty"]})


# ---------------------------------------------------------------------------
# 配送领走后的质量追查
# ---------------------------------------------------------------------------

def open_quality_trace(conn: sqlite3.Connection, user: dict[str, Any], order_id: int,
                       unit_id: int | None, reason: str) -> dict[str, Any]:
    if user["role"] not in ("qc", "service", "delivery", "workshop"):
        raise forbidden("该角色不能发起质量追查")
    order = get_order(conn, order_id)
    now = now_iso()
    with transaction(conn):
        cur = conn.execute(
            """INSERT INTO quality_traces (order_id, unit_id, raised_by_id, reason, finding, status, created_at)
               VALUES (?, ?, ?, ?, '', 'open', ?)""",
            (order_id, unit_id, user["id"], reason.strip(), now),
        )
        tid = cur.lastrowid
        add_event(conn, "quality_trace_opened", order_id=order_id, user=user,
                  detail={"trace_id": tid, "unit_id": unit_id, "reason": reason.strip()})
        return serialize_trace(query_one(conn, "SELECT * FROM quality_traces WHERE id=?", (tid,)))


def close_quality_trace(conn: sqlite3.Connection, user: dict[str, Any], trace_id: int,
                        finding: str, closed_note: str) -> dict[str, Any]:
    if user["role"] not in ("qc", "service"):
        raise forbidden("只有质检员或客服可以闭合质量追查")
    tr = query_one(conn, "SELECT * FROM quality_traces WHERE id=?", (trace_id,))
    if not tr:
        raise not_found("质量追查记录不存在")
    with transaction(conn):
        fresh = query_one(conn, "SELECT * FROM quality_traces WHERE id=?", (trace_id,))
        if fresh["status"] != "open":
            raise conflict("TRACE_CLOSED", "该质量追查已闭合")
        now = now_iso()
        conn.execute(
            "UPDATE quality_traces SET status='closed', finding=?, closed_note=?, closed_at=? WHERE id=?",
            (finding.strip(), closed_note.strip(), now, trace_id),
        )
        add_event(conn, "quality_trace_closed", order_id=fresh["order_id"], user=user,
                  detail={"trace_id": trace_id, "finding": finding.strip(), "closed_note": closed_note.strip()})
        return serialize_trace(query_one(conn, "SELECT * FROM quality_traces WHERE id=?", (trace_id,)))


# ---------------------------------------------------------------------------
# 列表与数量对账
# ---------------------------------------------------------------------------

def list_units_for_order(conn: sqlite3.Connection, order_id: int) -> list[dict[str, Any]]:
    rows = query_all(
        conn,
        "SELECT * FROM qc_units WHERE order_id=? ORDER BY COALESCE(rework_of_unit_id, 0), seq_index, id",
        (order_id,),
    )
    return [serialize_unit(conn, u) for u in rows]


def list_work_order_units(conn: sqlite3.Connection, wo_id: int) -> list[dict[str, Any]]:
    rows = query_all(conn, "SELECT * FROM qc_units WHERE work_order_id=? ORDER BY seq_index, id", (wo_id,))
    return [serialize_unit(conn, u) for u in rows]


def list_reworks(conn: sqlite3.Connection, order_id: int | None = None) -> list[dict[str, Any]]:
    if order_id:
        rows = query_all(conn, "SELECT * FROM rework_orders WHERE order_id=? ORDER BY id", (order_id,))
    else:
        rows = query_all(conn, "SELECT * FROM rework_orders ORDER BY id DESC")
    return [serialize_rework(conn, r) for r in rows]


def list_inspections(conn: sqlite3.Connection, unit_id: int) -> list[dict[str, Any]]:
    rows = query_all(conn, "SELECT * FROM qc_inspections WHERE unit_id=? ORDER BY id", (unit_id,))
    out = []
    for r in rows:
        d = serialize_inspection(r)
        d["evidences"] = [serialize_evidence(conn, e) for e in
                          query_all(conn, "SELECT * FROM qc_evidences WHERE inspection_id=? ORDER BY id", (r["id"],))]
        out.append(d)
    return out


def quality_summary(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    """订单级数量对账：试样耗用、待检占用、隔离、已放行、已实际交出，全部对回客户订购。"""
    order = get_order(conn, order_id)
    units = query_all(conn, "SELECT * FROM qc_units WHERE order_id=?", (order_id,))
    due_produced = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE order_id=? AND item_kind='due'",
        (order_id,),
    )["c"]
    sample_used = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE order_id=? AND item_kind='sample'",
        (order_id,),
    )["c"]
    scrapped = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE order_id=? AND item_kind='due' AND item_status='scrapped'",
        (order_id,),
    )["c"]
    repaired = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM produced_items WHERE order_id=? AND item_kind='due' AND item_status='repaired'",
        (order_id,),
    )["c"]
    released = sum(int(u["released_qty"]) for u in units)
    # 待检占用：已实际产出、所在单元仍在待检/检验中的应交份（实物占着待检区）
    waiting = query_one(
        conn,
        """SELECT COUNT(*) AS c FROM produced_items i
           JOIN qc_units u ON u.id=i.unit_id
           WHERE i.order_id=? AND i.item_kind='due'
             AND u.status IN ('waiting','inspecting')""",
        (order_id,),
    )["c"]
    # 隔离：仍是 defect 状态（尚未报废/返修）的应交份
    quarantined = query_one(
        conn,
        """SELECT COUNT(*) AS c FROM produced_items
           WHERE order_id=? AND item_kind='due' AND item_status='defect'""",
        (order_id,),
    )["c"]
    # 尚未投产的原单应交份 = 订购 - 原单已产应交份（返工补产不计入投产基准）
    original_due_produced = query_one(
        conn,
        """SELECT COUNT(*) AS c FROM produced_items i
           JOIN qc_units u ON u.id=i.unit_id
           WHERE i.order_id=? AND i.item_kind='due' AND u.rework_of_unit_id IS NULL""",
        (order_id,),
    )["c"]
    not_started = max(0, int(order["quantity"]) - int(original_due_produced))
    delivered = query_one(
        conn, "SELECT COALESCE(SUM(picked_qty),0) AS s FROM delivery_picks WHERE order_id=?", (order_id,))["s"]
    open_traces = query_one(
        conn, "SELECT COUNT(*) AS c FROM quality_traces WHERE order_id=? AND status='open'", (order_id,))["c"]
    rework_open = query_one(
        conn,
        "SELECT COUNT(*) AS c FROM rework_orders WHERE order_id=? AND status IN ('requested','approved','claimed')",
        (order_id,),
    )["c"]
    # 可交缺口：客户订购 - 已放行（含返工合格件）；放行不得超过订购
    gap = max(0, int(order["quantity"]) - released)
    return {
        "order_id": order_id,
        "order_no": order["order_no"],
        "ordered_qty": int(order["quantity"]),
        "due_produced": int(due_produced),
        "not_started_qty": int(not_started),
        "sample_used": int(sample_used),
        "waiting_inspection_qty": int(waiting),
        "quarantined_qty": int(quarantined),
        "scrapped_qty": int(scrapped),
        "repaired_qty": int(repaired),
        "released_qty": int(released),
        "delivered_qty": int(delivered),
        "open_delivery_gap": int(gap),
        "open_rework_count": int(rework_open),
        "open_trace_count": int(open_traces),
        "released_within_order": released <= int(order["quantity"]),
        "delivered_within_released": int(delivered) <= released,
        "fully_delivered": int(delivered) >= int(order["quantity"]) and int(order["quantity"]) > 0,
        "unit_strategy": "fixed_20",
        "unit_size": config.QC_UNIT_SIZE,
        "samples_per_unit": config.QC_SAMPLES_PER_UNIT,
        "units": [serialize_unit(conn, u) for u in units],
    }


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------

def serialize_inspection(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "unit_id": row["unit_id"],
        "order_id": row["order_id"],
        "inspector_id": row["inspector_id"],
        "inspector_name": row["inspector_name"],
        "is_recheck": bool(row["is_recheck"]),
        "recheck_of_id": row["recheck_of_id"],
        "check_content": bool(row["check_content"]),
        "check_paper": bool(row["check_paper"]),
        "check_duplex": bool(row["check_duplex"]),
        "check_soil": bool(row["check_soil"]),
        "verdict": row["verdict"],
        "fail_fields": json.loads(row["fail_fields"] or "[]"),
        "note": row["note"],
        "created_at": row["created_at"],
    }


def serialize_evidence(conn: sqlite3.Connection, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    file_id = d.get("file_id")
    photo_url = f"/api/files/{file_id}/content?inline=1" if file_id else None
    return {
        "id": d["id"],
        "inspection_id": d["inspection_id"],
        "unit_id": d["unit_id"],
        "file_id": file_id,
        "photo_url": photo_url,
        "note": d["note"],
        "created_at": d["created_at"],
    }


def serialize_unit(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    due_produced = _unit_due_count(conn, d["id"])
    sample_have = _unit_sample_count(conn, d["id"])
    picked = _picked_qty(conn, d["id"])
    latest = query_one(conn, "SELECT * FROM qc_inspections WHERE unit_id=? ORDER BY id DESC LIMIT 1", (d["id"],))
    wo = query_one(conn, "SELECT operator_name, claimed_by_id, wo_no FROM work_orders WHERE id=?", (d["work_order_id"],))
    return {
        "id": d["id"],
        "unit_no": d["unit_no"],
        "work_order_id": d["work_order_id"],
        "wo_no": wo["wo_no"] if wo else None,
        "order_id": d["order_id"],
        "proof_version_id": d["proof_version_id"],
        "paper_batch": d["paper_batch"],
        "seq_index": d["seq_index"],
        "seq_from": d["seq_from"],
        "seq_to": d["seq_to"],
        "due_count": d["due_count"],
        "sample_count": d["sample_count"],
        "rework_of_unit_id": d["rework_of_unit_id"],
        "is_rework_unit": d["rework_of_unit_id"] is not None,
        "status": d["status"],
        "released_qty": d["released_qty"],
        "due_produced": due_produced,
        "due_remaining": max(0, d["due_count"] - due_produced),
        "samples_have": sample_have,
        "samples_missing": max(0, d["sample_count"] - sample_have),
        "picked_qty": picked,
        "pickable_qty": max(0, int(d["released_qty"]) - picked),
        "producer_name": wo["operator_name"] if wo else None,
        "producer_id": wo["claimed_by_id"] if wo else None,
        "ready_for_qc": due_produced >= d["due_count"] and sample_have >= d["sample_count"],
        "latest_inspection": serialize_inspection(dict(latest)) if latest else None,
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def serialize_rework(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    source = query_one(conn, "SELECT unit_no, due_count FROM qc_units WHERE id=?", (d["source_unit_id"],))
    return {
        "id": d["id"],
        "rework_no": d["rework_no"],
        "order_id": d["order_id"],
        "source_unit_id": d["source_unit_id"],
        "source_unit_no": source["unit_no"] if source else None,
        "source_due_count": source["due_count"] if source else None,
        "work_order_id": d["work_order_id"],
        "reason": d["reason"],
        "redo_qty": d["redo_qty"],
        "cost_bearer": d["cost_bearer"],
        "status": d["status"],
        "requested_by_id": d["requested_by_id"],
        "requested_at": d["requested_at"],
        "decided_by_id": d["decided_by_id"],
        "decided_at": d["decided_at"],
        "decision_note": d["decision_note"],
        "new_permit_id": d["new_permit_id"],
        "new_work_order_id": d["new_work_order_id"],
        "new_unit_id": d["new_unit_id"],
        "completed_at": d["completed_at"],
    }


def serialize_trace(row: dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "order_id": d["order_id"],
        "unit_id": d["unit_id"],
        "raised_by_id": d["raised_by_id"],
        "reason": d["reason"],
        "finding": d["finding"],
        "status": d["status"],
        "closed_note": d["closed_note"],
        "created_at": d["created_at"],
        "closed_at": d["closed_at"],
    }
