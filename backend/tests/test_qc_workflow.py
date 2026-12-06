"""质检 / 隔离 / 返工 / 放行 / 配送的规则测试。

覆盖需求要点：
- 单元生成策略开工前固定（20 份/单元、每单元 2 份关联序号试样），失败不可临时拆小；
- 试样不占客户订购数量；少试样不能质检；
- 质检员不能检自产单元、复核须另一名质检员、失败记录只增不改不删除；
- 任一固定字段不合格整单元隔离；未检完/隔离不能配送；
- 返工合格件抵原缺口、坏件报废闭合，数量对回客户订购与实际交出。
"""
from __future__ import annotations

from app.db import connect, query_one
from app import workflow
from tests.helpers import (
    accept_quote, auth, create_order, decide, png_bytes, quote_order,
    send_customer, upload_proof,
)

CHECKS_ALL_OK = {"check_content": True, "check_paper": True, "check_duplex": True, "check_soil": True}


def _claim_order_with_units(client, tokens, *, qty: int = 100, workshop_tok: str = "workshop"):
    order = create_order(client, tokens["customer"], quantity=qty)
    q = quote_order(client, tokens["service"], order["id"])
    accept_quote(client, tokens["customer"], q["id"])
    proof = upload_proof(client, tokens["prepress"], order["id"], png_bytes(label="QC"))
    send_customer(client, tokens["prepress"], proof["id"])
    decide(client, tokens["prepress"], proof["tasks"]["internal"]["id"], "approve")
    r = decide(client, tokens["customer"], proof["tasks"]["customer"]["id"], "approve")
    permit_id = r.json()["permit"]["id"]
    claim = client.post(f"/api/workshop/permits/{permit_id}/claim", json={"station": "WS-01"},
                        headers=auth(tokens[workshop_tok]))
    assert claim.status_code == 200, claim.text
    wo_id = claim.json()["work_order"]["id"]
    units = client.get(f"/api/qc/orders/{order['id']}/units",
                       headers=auth(tokens[workshop_tok])).json()["units"]
    return order, wo_id, units


def _produce(client, token, unit):
    r = client.post(f"/api/workshop/units/{unit['id']}/produce", json={}, headers=auth(token))
    assert r.status_code == 200, r.text
    return r.json()["unit"]


def _inspect(client, token, unit, checks, note="质检说明（含照片或说明）"):
    return client.post(f"/api/qc/units/{unit['id']}/inspect",
                       json={"checks": checks, "note": note}, headers=auth(token))


def test_partial_production_occupancy_split_not_started_vs_waiting(client, tokens):
    """只生产首个单元：已产待检算待检占用，未印单元算未投产，不混为待检。"""
    order, _, units = _claim_order_with_units(client, tokens, qty=60)
    _produce(client, tokens["workshop"], units[0])
    s = client.get(f"/api/qc/orders/{order['id']}/summary",
                   headers=auth(tokens["service"])).json()
    assert s["not_started_qty"] == 40          # 后两个单元尚未投产
    assert s["waiting_inspection_qty"] == 20   # 首单元已产、在待检区
    assert s["quarantined_qty"] == 0 and s["released_qty"] == 0
    _inspect(client, tokens["qc"], units[0], CHECKS_ALL_OK, "合格放行")
    s2 = client.get(f"/api/qc/orders/{order['id']}/summary",
                    headers=auth(tokens["service"])).json()
    assert s2["waiting_inspection_qty"] == 0 and s2["released_qty"] == 20
    assert s2["not_started_qty"] == 40


def test_unit_plan_fixed_on_claim_and_cannot_be_regenerated(client, tokens):
    order, wo_id, units = _claim_order_with_units(client, tokens, qty=100)
    assert len(units) == 5
    assert [u["seq_from"] for u in units] == [1, 21, 41, 61, 81]
    assert [u["seq_to"] for u in units] == [20, 40, 60, 80, 100]
    assert all(u["due_count"] <= 20 and u["sample_count"] == 2 for u in units)
    # 同订单同校样同纸批
    assert len({(u["proof_version_id"], u["paper_batch"]) for u in units}) == 1
    # 计划幂等：重复确保不会再插单元
    conn = connect()
    try:
        wo = query_one(conn, "SELECT * FROM work_orders WHERE id=?", (wo_id,))
        plan_before = query_one(conn, "SELECT * FROM production_plans WHERE work_order_id=?", (wo_id,))
        workflow.qc_flow.ensure_production_plan(conn, wo)
        plan_after = query_one(conn, "SELECT * FROM production_plans WHERE work_order_id=?", (wo_id,))
        assert plan_before["id"] == plan_after["id"]
        cnt = query_one(conn, "SELECT COUNT(*) c FROM qc_units WHERE work_order_id=?", (wo_id,))["c"]
        assert cnt == 5
    finally:
        conn.close()


def test_last_unit_may_be_smaller_and_40_qty_makes_two_units(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=40)
    assert len(units) == 2 and [u["due_count"] for u in units] == [20, 20]
    _, _, units30 = _claim_order_with_units(client, tokens, qty=30)
    assert len(units30) == 2 and [u["due_count"] for u in units30] == [20, 10]


def test_samples_do_not_consume_order_quantity(client, tokens):
    order, _, units = _claim_order_with_units(client, tokens, qty=100)
    for u in units:
        _produce(client, tokens["workshop"], u)
    s = client.get(f"/api/qc/orders/{order['id']}/summary",
                   headers=auth(tokens["qc"])).json()
    assert s["ordered_qty"] == 100
    assert s["due_produced"] == 100          # 应交份恰为订购量
    assert s["sample_used"] == 10            # 5 单元 × 2 试样，独立计数
    assert s["due_produced"] + s["sample_used"] == 110  # 试样额外加印，不占订购


def test_qc_blocked_when_samples_missing_then_unblocked_after_supply(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=40)
    u = units[0]
    # 只产应交份，不带试样
    r = client.post(f"/api/workshop/units/{u['id']}/produce",
                    json={"include_samples": False}, headers=auth(tokens["workshop"]))
    assert r.status_code == 200
    r = _inspect(client, tokens["qc"], u, CHECKS_ALL_OK)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SAMPLES_MISSING"
    # 车间只能补足 2 份，不能多补
    r = client.post(f"/api/workshop/units/{u['id']}/samples", json={"count": 2},
                    headers=auth(tokens["workshop"]))
    assert r.status_code == 200, r.text
    r = client.post(f"/api/workshop/units/{u['id']}/samples", json={"count": 1},
                    headers=auth(tokens["workshop"]))
    assert r.status_code == 409 and r.json()["error"]["code"] == "SAMPLES_COMPLETE"
    # 补齐后可质检放行
    r = _inspect(client, tokens["qc"], u, CHECKS_ALL_OK)
    assert r.status_code == 200 and r.json()["unit"]["status"] == "passed"
    assert r.json()["unit"]["released_qty"] == 20


def test_role_separation_workshop_cannot_inspect_and_qc_cannot_produce(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=20)
    u = _produce(client, tokens["workshop"], units[0])
    r = _inspect(client, tokens["workshop"], u, CHECKS_ALL_OK)
    assert r.status_code == 403
    r = client.post(f"/api/workshop/units/{u['id']}/produce", json={}, headers=auth(tokens["qc"]))
    assert r.status_code == 403
    r = client.get("/api/delivery/deliverable", headers=auth(tokens["qc"]))
    assert r.status_code == 403


def test_inspector_cannot_check_unit_they_produced(client, tokens, db_conn):
    _, _, units = _claim_order_with_units(client, tokens, qty=20)
    u = _produce(client, tokens["workshop"], units[0])
    # 把工单生产者临时指到质检员本人，验证“自产不能自批”硬约束
    wo_id = u["work_order_id"]
    qc_user = query_one(db_conn, "SELECT * FROM users WHERE username='qc'")
    db_conn.execute("UPDATE work_orders SET claimed_by_id=? WHERE id=?", (qc_user["id"], wo_id))
    db_conn.commit()
    try:
        r = _inspect(client, tokens["qc"], u, CHECKS_ALL_OK)
        assert r.status_code == 403 and "自己刚生产" in r.json()["error"]["message"]
    finally:
        ws_user = query_one(db_conn, "SELECT * FROM users WHERE username='workshop'")
        db_conn.execute("UPDATE work_orders SET claimed_by_id=? WHERE id=?", (ws_user["id"], wo_id))
        db_conn.commit()


def test_failed_field_quarantines_whole_unit_and_evidence_required(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=40)
    u = _produce(client, tokens["workshop"], units[0])
    bad = {**CHECKS_ALL_OK, "check_soil": False}
    # 没有照片也没有说明 → 拒绝
    r = client.post(f"/api/qc/units/{u['id']}/inspect",
                    json={"checks": bad, "note": ""}, headers=auth(tokens["qc"]))
    assert r.status_code == 400 and r.json()["error"]["code"] == "EVIDENCE_REQUIRED"
    r = _inspect(client, tokens["qc"], u, bad, note="发现污损，整单元隔离并拍照留档")
    assert r.status_code == 200
    body = r.json()["unit"]
    assert body["status"] == "quarantined" and body["released_qty"] == 0
    # 隔离后不能再新建质检（只能复核或返工）
    r = _inspect(client, tokens["qc2"], u, CHECKS_ALL_OK)
    assert r.status_code == 409 and r.json()["error"]["code"] == "UNIT_NOT_INSPECTABLE"
    # 待检/隔离件不可配送
    r = client.get("/api/delivery/deliverable", headers=auth(tokens["delivery"]))
    assert all(x["id"] != u["id"] for x in r.json()["units"])
    r = client.post(f"/api/delivery/units/{u['id']}/pick", json={"qty": 1, "note": "x"},
                    headers=auth(tokens["delivery"]))
    assert r.status_code == 409 and r.json()["error"]["code"] == "UNIT_NOT_RELEASED"


def test_recheck_keeps_original_record_and_requires_different_inspector(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=20)
    u = _produce(client, tokens["workshop"], units[0])
    assert _inspect(client, tokens["qc"], u, CHECKS_ALL_OK, note="初检合格").status_code == 200
    # 同一质检员不能复核自己
    r = client.post(f"/api/qc/units/{u['id']}/recheck",
                    json={"checks": CHECKS_ALL_OK, "note": "自己复核应被拒"},
                    headers=auth(tokens["qc"]))
    assert r.status_code == 403
    # 另一名质检员复核（纠错留痕），原记录仍在
    r = client.post(f"/api/qc/units/{u['id']}/recheck",
                    json={"checks": CHECKS_ALL_OK, "note": "复核维持合格"},
                    headers=auth(tokens["qc2"]))
    assert r.status_code == 200
    recs = client.get(f"/api/qc/units/{u['id']}/inspections",
                      headers=auth(tokens["qc"])).json()["inspections"]
    assert len(recs) == 2
    assert recs[0]["is_recheck"] is False and recs[0]["inspector_name"] == "周质检"
    assert recs[1]["is_recheck"] is True and recs[1]["inspector_name"] == "吴复核"
    assert recs[1]["recheck_of_id"] == recs[0]["id"]  # 原意见与复核人都保留


def test_recheck_fail_before_delivery_withdraws_release(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=20)
    u = _produce(client, tokens["workshop"], units[0])
    _inspect(client, tokens["qc"], u, CHECKS_ALL_OK, note="初检合格放行")
    r = client.post(f"/api/qc/units/{u['id']}/recheck",
                    json={"checks": {**CHECKS_ALL_OK, "check_duplex": False}, "note": "复核发现双面方向错误"},
                    headers=auth(tokens["qc2"]))
    assert r.status_code == 200
    body = r.json()["unit"]
    assert body["status"] == "quarantined" and body["released_qty"] == 0


def test_recheck_fail_after_delivery_opens_quality_trace(client, tokens):
    _, _, units = _claim_order_with_units(client, tokens, qty=20)
    u = _produce(client, tokens["workshop"], units[0])
    _inspect(client, tokens["qc"], u, CHECKS_ALL_OK, note="合格")
    pick = client.post(f"/api/delivery/units/{u['id']}/pick",
                       json={"qty": 20, "note": "已配送"}, headers=auth(tokens["delivery"]))
    assert pick.status_code == 200
    r = client.post(f"/api/qc/units/{u['id']}/recheck",
                    json={"checks": {**CHECKS_ALL_OK, "check_content": False}, "note": "客户投诉错签样追查"},
                    headers=auth(tokens["qc2"]))
    assert r.status_code == 200
    traces = client.get(f"/api/qc/orders/{u['order_id']}/traces",
                        headers=auth(tokens["service"])).json()["traces"]
    assert any(t["status"] == "open" for t in traces)


def test_rework_offsets_gap_and_scrap_closes_defects_without_double_counting(client, tokens):
    order, _, units = _claim_order_with_units(client, tokens, qty=40)
    u0 = _produce(client, tokens["workshop"], units[0])
    _inspect(client, tokens["qc"], u0, CHECKS_ALL_OK, note="首单元合格")
    u1 = _produce(client, tokens["workshop"], units[1])
    _inspect(client, tokens["qc2"], u1, {**CHECKS_ALL_OK, "check_content": False}, "错签样，整单元隔离")

    # 返工申请（路径参数为隔离单元）
    rw = client.post(f"/api/qc/units/{u1['id']}/rework",
                     json={"reason": "错签样内容不符，返工 20 份", "cost_bearer": "workshop"},
                     headers=auth(tokens["workshop"]))
    assert rw.status_code == 200, rw.text
    rework_id = rw.json()["rework"]["id"]
    dup = client.post(f"/api/qc/units/{u1['id']}/rework",
                      json={"reason": "重复申请应被拒", "cost_bearer": "workshop"},
                      headers=auth(tokens["workshop"]))
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "REWORK_ALREADY_OPEN"

    # 客服批准
    dec = client.post(f"/api/rework/{rework_id}/decide",
                      json={"decision": "approve", "note": "同意返工"}, headers=auth(tokens["service"]))
    assert dec.status_code == 200
    permit_id = dec.json()["rework"]["new_permit_id"]
    # 车间领返工许可
    claim = client.post(f"/api/rework-permits/{permit_id}/claim", json={"station": "WS-01"},
                        headers=auth(tokens["workshop"]))
    assert claim.status_code == 200, claim.text
    ru = claim.json()["unit"]
    assert ru["is_rework_unit"] is True and ru["due_count"] == 20
    _produce(client, tokens["workshop"], ru)
    ir = _inspect(client, tokens["qc"], ru, CHECKS_ALL_OK, "返工合格件，抵原缺口")
    assert ir.status_code == 200

    # 原坏件报废闭合
    scrap = client.post(f"/api/qc/units/{u1['id']}/dispose",
                        json={"action": "scrap", "note": "20 份坏件转报废"}, headers=auth(tokens["qc"]))
    assert scrap.status_code == 200 and scrap.json()["unit"]["status"] == "closed"

    s = client.get(f"/api/qc/orders/{order['id']}/summary",
                   headers=auth(tokens["service"])).json()
    assert s["released_qty"] == 40          # 20 原合格 + 20 返工合格，坏件不计
    assert s["scrapped_qty"] == 20
    assert s["released_within_order"] is True
    assert s["open_delivery_gap"] == 0
    # 返工合格件与首单元全部可配送，合计恰为订购量
    deliverable = client.get("/api/delivery/deliverable",
                             headers=auth(tokens["delivery"])).json()["units"]
    mine = [d for d in deliverable if d["order_id"] == order["id"]]
    assert sum(d["pickable_qty"] for d in mine) == 40
    for d in mine:
        client.post(f"/api/delivery/units/{d['id']}/pick",
                    json={"qty": d["pickable_qty"], "note": "配送"}, headers=auth(tokens["delivery"]))
    s2 = client.get(f"/api/qc/orders/{order['id']}/summary",
                    headers=auth(tokens["service"])).json()
    assert s2["delivered_qty"] == 40 and s2["fully_delivered"] is True
    detail = client.get(f"/api/orders/{order['id']}", headers=auth(tokens["customer"])).json()
    assert detail["status"] == "completed"


def test_full_100_with_last_unit_quarantine_matches_required_numbers(client, tokens):
    """对照题目数字：100 份、20/单元 → 5 单元；末单元污损隔离 20，返工后补齐。"""
    order, _, units = _claim_order_with_units(client, tokens, qty=100)
    for u in units[:4]:
        _produce(client, tokens["workshop"], u)
        _inspect(client, tokens["qc"], u, CHECKS_ALL_OK, "合格放行")
    last = units[4]
    _produce(client, tokens["workshop"], last)
    _inspect(client, tokens["qc2"], last, {**CHECKS_ALL_OK, "check_soil": False}, "末单元污损隔离 20 份")
    rw = client.post(f"/api/qc/units/{last['id']}/rework",
                     json={"reason": "末单元污损返工", "cost_bearer": "workshop"},
                     headers=auth(tokens["workshop"])).json()["rework"]
    dec = client.post(f"/api/rework/{rw['id']}/decide",
                      json={"decision": "approve", "note": "批准"}, headers=auth(tokens["service"])).json()
    claim = client.post(f"/api/rework-permits/{dec['rework']['new_permit_id']}/claim",
                        json={"station": "WS-01"}, headers=auth(tokens["workshop"])).json()
    ru = claim["unit"]
    _produce(client, tokens["workshop"], ru)
    _inspect(client, tokens["qc"], ru, CHECKS_ALL_OK, "返工合格")
    client.post(f"/api/qc/units/{last['id']}/dispose",
                json={"action": "scrap", "note": "坏件报废"}, headers=auth(tokens["qc"]))

    s = client.get(f"/api/qc/orders/{order['id']}/summary",
                   headers=auth(tokens["service"])).json()
    # 试样耗用：原 5 单元 ×2 = 10，返工单元另加 2 = 12
    assert s["sample_used"] == 12
    assert s["quarantined_qty"] == 0          # 原坏件已报废闭合
    assert s["scrapped_qty"] == 20
    assert s["released_qty"] == 100
    assert s["ordered_qty"] == 100 and s["open_delivery_gap"] == 0


def test_todos_derived_for_qc_service_delivery(client, tokens):
    order, _, units = _claim_order_with_units(client, tokens, qty=40)
    _produce(client, tokens["workshop"], units[0])
    _inspect(client, tokens["qc"], units[0], CHECKS_ALL_OK, "合格")
    u1 = _produce(client, tokens["workshop"], units[1])
    _inspect(client, tokens["qc2"], u1, {**CHECKS_ALL_OK, "check_soil": False}, "隔离")

    qc_todos = {t["kind"] for t in
                client.get("/api/auth/todos", headers=auth(tokens["qc"])).json()["todos"]}
    assert "qc_quarantined" in qc_todos
    svc = client.post(f"/api/qc/units/{u1['id']}/rework",
                      json={"reason": "隔离返工申请", "cost_bearer": "factory"},
                      headers=auth(tokens["workshop"]))
    assert svc.status_code == 200
    svc_todos = {t["kind"] for t in
                 client.get("/api/auth/todos", headers=auth(tokens["service"])).json()["todos"]}
    assert "rework_decide_due" in svc_todos
    dlv_todos = {t["kind"] for t in
                 client.get("/api/auth/todos", headers=auth(tokens["delivery"])).json()["todos"]}
    assert "delivery_due" in dlv_todos  # 仅已放行的首单元出现
