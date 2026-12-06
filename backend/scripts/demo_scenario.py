"""端到端业务场景脚本（对运行中的 FastAPI 服务发真实 HTTP 请求）。

覆盖题目要求的时间线与竞争情形：
  S1 无改样单·串行组织：内审 2 分钟 → 内审通过后送客户 → 客户 5 分钟 → 齐签放行（逻辑 7 分钟）
  S2 无改样单·并行组织：同版同时送审 → 内审 2 分钟、客户 5 分钟 → 第 5 分钟合并放行
  S3A 并行第 2 分钟内审发现错字，而客户在第 ~1.5 分钟已批准旧样：旧批准随后失去当前效力
  S3B 客户只查看未批准：换稿时未完成请求被撤回，迟到批准被拒
  R1  两个浏览器（workshop / workshop2）并发领取同一许可：仅一个成功
  P1  下载权限：本人 200、跨客户 403、匿名 401、query token 可预览

时间压缩说明：脚本用 1 秒真实睡眠代表 1 个业务分钟（60 倍压缩），所有时间戳均取自
服务端审计/任务记录的真实 UTC 时间，脚本同时记录真实墙钟间隔与映射后的逻辑分钟。

用法：
  先启动服务：cd backend && .venv/bin/uvicorn app.main:app --port 8000
  再运行：     .venv/bin/python scripts/demo_scenario.py [base_url]
产物：data/scenario-timeline.json（相对仓库 data 目录）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, date, timedelta
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.pngutil import make_proof_png  # noqa: E402
from app import config  # noqa: E402

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else os.getenv("PRINT_BASE_URL", "http://127.0.0.1:8000")
SCALE_SECONDS_PER_LOGICAL_MINUTE = 1.0  # 1 真实秒 = 1 逻辑分钟（压缩演示）
INTERNAL_MIN = 2
CUSTOMER_MIN = 5

TIMELINE: list[dict] = []
ASSERTIONS: list[dict] = []


def log(scenario: str, step: str, actor: str, action: str, *, code: int | None = None,
        note: str = "", logical_minute: float | None = None, wall_elapsed: float | None = None,
        payload: dict | None = None) -> None:
    entry = {
        "scenario": scenario, "step": step, "actor": actor, "action": action,
        "http_code": code, "note": note,
        "logical_minute": round(logical_minute, 2) if logical_minute is not None else None,
        "wall_elapsed_s": round(wall_elapsed, 3) if wall_elapsed is not None else None,
        "recorded_at": datetime.now().isoformat(timespec="milliseconds"),
    }
    if payload is not None:
        entry["payload"] = payload
    TIMELINE.append(entry)
    tag = f"[L{logical_minute:>4}m]" if logical_minute is not None else "      "
    print(f"  {tag} {scenario}/{step} {actor} {action} -> {code} {note}")


def check(name: str, ok: bool, detail: str = "") -> bool:
    ASSERTIONS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}  {name}  {detail}")
    return ok


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def gap_seconds(a: str | None, b: str | None) -> float | None:
    da, db = parse_ts(a), parse_ts(b)
    if not da or not db:
        return None
    return abs((db - da).total_seconds())


def future_date(days: int = 21) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def png(name: str, label: str, accent=(37, 99, 235), revision: str = "", title: str = "SCENARIO PROOF") -> bytes:
    path = Path(temp_dir) / name
    return make_proof_png(
        path, order_no="SCENARIO", title=title,
        spec_lines=["A4 210X297MM", "DOUBLE SIDE", "QTY 500", f"RUN {uuid.uuid4().hex[:8].upper()}"],
        version_label=label, accent=accent, revision_note=revision,
    )


temp_dir = str(config.DATA_DIR / "_scenario_tmp")
Path(temp_dir).mkdir(parents=True, exist_ok=True)


class ScenarioClient:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=BASE_URL, timeout=30)
        self.tokens: dict[str, str] = {}

    def login(self, username: str, password: str = "demo1234") -> str:
        r = self.http.post("/api/auth/login", json={"username": username, "password": password})
        r.raise_for_status()
        tok = r.json()["token"]
        self.tokens[username] = tok
        return tok

    def h(self, username: str) -> dict:
        return {"Authorization": f"Bearer {self.tokens[username]}"}

    def create_order(self, cust: str, title: str, qty: int = 500) -> dict:
        r = self.http.post("/api/orders", headers=self.h(cust), json={
            "title": title, "paper": "铜版纸 157g", "size_label": "A3", "size_mm": "297x420mm",
            "sides": "double", "quantity": qty, "delivery_date": future_date(21), "notes": "场景脚本自动单",
        })
        r.raise_for_status()
        return r.json()

    def quote_accept(self, cust: str, service: str, order_id: int, amount_fen: int = 128000) -> dict:
        r = self.http.post(f"/api/orders/{order_id}/quotes", headers=self.h(service), json={
            "lines": [{"name": "场景报价-印刷", "amount_fen": amount_fen}, {"name": "后工", "amount_fen": 12000}],
            "note": "场景报价", "valid_days": 7,
        })
        r.raise_for_status()
        qid = r.json()["id"]
        r = self.http.post(f"/api/quotes/{qid}/accept", headers=self.h(cust))
        r.raise_for_status()
        return r.json()

    def upload(self, cust_unused: str, pp: str, order_id: int, data: bytes, filename: str,
                idem: str | None = None, note: str = "场景校样") -> dict:
        headers = self.h(pp)
        if idem:
            headers["Idempotency-Key"] = idem
        r = self.http.post(
            "/api/proofs/upload", headers=headers,
            data={"order_id": str(order_id), "note": note},
            files={"proof": (filename, data, "image/png")},
        )
        if r.status_code != 200:
            raise RuntimeError(f"upload failed {r.status_code}: {r.text}")
        return r.json()

    def send(self, pp: str, pid: int) -> dict:
        r = self.http.post(f"/api/proofs/{pid}/send-customer", headers=self.h(pp))
        r.raise_for_status()
        return r.json()

    def view(self, cust: str, pid: int) -> dict:
        r = self.http.post(f"/api/proofs/{pid}/view", headers=self.h(cust))
        r.raise_for_status()
        return r.json()

    def decide(self, who: str, task_id: int, decision: str, note: str = "") -> httpx.Response:
        return self.http.post(f"/api/reviews/{task_id}/decide", headers=self.h(who),
                              json={"decision": decision, "note": note})

    def proof(self, who: str, pid: int) -> dict:
        return self.http.get(f"/api/proofs/{pid}", headers=self.h(who)).json()

    def order(self, who: str, oid: int) -> dict:
        return self.http.get(f"/api/orders/{oid}", headers=self.h(who)).json()

    # ---- 质检 / 返工 / 配送辅助 ----
    def produce(self, who: str, unit_id: int, include_samples: bool = True) -> httpx.Response:
        return self.http.post(f"/api/workshop/units/{unit_id}/produce",
                              headers=self.h(who), json={"include_samples": include_samples})

    def supply_samples(self, who: str, unit_id: int, count: int) -> httpx.Response:
        return self.http.post(f"/api/workshop/units/{unit_id}/samples",
                              headers=self.h(who), json={"count": count})

    def inspect(self, who: str, unit_id: int, checks: dict, note: str) -> httpx.Response:
        return self.http.post(f"/api/qc/units/{unit_id}/inspect",
                              headers=self.h(who), json={"checks": checks, "note": note})

    def recheck(self, who: str, unit_id: int, checks: dict, note: str) -> httpx.Response:
        return self.http.post(f"/api/qc/units/{unit_id}/recheck",
                              headers=self.h(who), json={"checks": checks, "note": note})

    def units(self, who: str, oid: int) -> list[dict]:
        return self.http.get(f"/api/qc/orders/{oid}/units", headers=self.h(who)).json()["units"]

    def summary(self, who: str, oid: int) -> dict:
        return self.http.get(f"/api/qc/orders/{oid}/summary", headers=self.h(who)).json()

    def create_rework(self, who: str, unit_id: int, reason: str, cost: str = "workshop") -> httpx.Response:
        return self.http.post(f"/api/qc/units/{unit_id}/rework",
                              headers=self.h(who), json={"reason": reason, "cost_bearer": cost})

    def decide_rework(self, who: str, rework_id: int, decision: str, note: str) -> httpx.Response:
        return self.http.post(f"/api/rework/{rework_id}/decide",
                              headers=self.h(who), json={"decision": decision, "note": note})

    def claim_rework(self, who: str, permit_id: int) -> httpx.Response:
        return self.http.post(f"/api/rework-permits/{permit_id}/claim",
                              headers=self.h(who), json={"station": "WS-01"})

    def dispose(self, who: str, unit_id: int, action: str, note: str) -> httpx.Response:
        return self.http.post(f"/api/qc/units/{unit_id}/dispose",
                              headers=self.h(who), json={"action": action, "note": note})

    def deliverable(self, who: str) -> list[dict]:
        return self.http.get("/api/delivery/deliverable", headers=self.h(who)).json()["units"]

    def pick(self, who: str, unit_id: int, qty: int, note: str = "配送") -> httpx.Response:
        return self.http.post(f"/api/delivery/units/{unit_id}/pick",
                              headers=self.h(who), json={"qty": qty, "note": note})

    def traces(self, who: str, oid: int) -> list[dict]:
        return self.http.get(f"/api/qc/orders/{oid}/traces", headers=self.h(who)).json()["traces"]


def run_serial(cli: ScenarioClient) -> dict:
    print("\n=== S1 串行：内审2分钟 → 送客户 → 客户5分钟 → 齐签（逻辑7分钟）===")
    t0 = time.monotonic()
    order = cli.create_order("customer", "场景S1-串行无改样")
    oid = order["id"]
    cli.quote_accept("customer", "service", oid)
    log("S1", "建单+报价+接受冻结", "customer/service", "order_frozen", code=200,
        logical_minute=0.0, wall_elapsed=time.monotonic() - t0)

    png_data = png("s1.png", "V1-SERIAL", (37, 99, 235))
    p = cli.upload("", "prepress", oid, png_data, "S1-串行校样.png")
    pid = p["id"]
    upload_server_at = p["created_at"]
    log("S1", "上传校样（内审请求同时建立）", "prepress", "proof_uploaded", code=200,
        note=f"proof_id={pid} version=v{p['version_no']} sha={p['content_sha256'][:12]}",
        logical_minute=0.0, wall_elapsed=time.monotonic() - t0,
        payload={"proof_id": pid, "version_no": p["version_no"]})

    time.sleep(INTERNAL_MIN * SCALE_SECONDS_PER_LOGICAL_MINUTE)
    r = cli.decide("prepress", p["tasks"]["internal"]["id"], "approve", "串行单内审通过（耗时2分钟）")
    assert r.status_code == 200, r.text
    p_after_internal = r.json()
    internal_acted = p_after_internal["tasks"]["internal"]["acted_at"]
    internal_gap = gap_seconds(upload_server_at, internal_acted)
    log("S1", "内审批准（此时客户尚未送审，不放行）", "prepress", "internal_approved", code=200,
        note=f"服务端记录内审耗时 {internal_gap:.1f}s（映射 {internal_gap / SCALE_SECONDS_PER_LOGICAL_MINUTE:.0f} 逻辑分钟）；permit={p_after_internal['permit']}",
        logical_minute=INTERNAL_MIN, wall_elapsed=time.monotonic() - t0)
    check("S1 内审后未提前放行（客户未送审）", p_after_internal["permit"] is None)

    cli.send("prepress", pid)
    send_wall = time.monotonic() - t0
    log("S1", "内审通过后才送客户（串行组织）", "prepress", "customer_review_sent", code=200,
        logical_minute=INTERNAL_MIN, wall_elapsed=send_wall)

    time.sleep(CUSTOMER_MIN * SCALE_SECONDS_PER_LOGICAL_MINUTE)
    r = cli.decide("customer", p_after_internal["tasks"]["customer"]["id"], "approve", "串行单客户批准（耗时5分钟）")
    assert r.status_code == 200, r.text
    final = r.json()
    permit = final["permit"]
    customer_acted = final["tasks"]["customer"]["acted_at"]
    customer_requested = final["tasks"]["customer"]["requested_at"]
    customer_gap = gap_seconds(customer_requested, customer_acted)
    total_gap = gap_seconds(upload_server_at, permit["issued_at"]) if permit else None
    log("S1", "客户批准 → 两方同版齐签，生成生产许可", "customer", "permit_issued", code=200,
        note=f"客户审阅 {customer_gap:.1f}s（映射 {customer_gap / SCALE_SECONDS_PER_LOGICAL_MINUTE:.0f} 分钟）；"
             f"上传到放行 {total_gap:.1f}s（映射 {total_gap / SCALE_SECONDS_PER_LOGICAL_MINUTE:.0f} 分钟）；permit_no={permit['permit_no'] if permit else None}",
        logical_minute=INTERNAL_MIN + CUSTOMER_MIN, wall_elapsed=time.monotonic() - t0,
        payload={"permit_no": permit["permit_no"] if permit else None})
    check("S1 串行总时长≈7逻辑分钟", total_gap is not None and 6.5 <= total_gap <= 8.5,
          f"实测 {total_gap:.2f}s 墙钟（压缩映射 {total_gap:.1f} 逻辑分钟）")
    check("S1 客户审阅≈5逻辑分钟", customer_gap is not None and 4.5 <= customer_gap <= 6.0,
          f"实测 {customer_gap:.2f}s")
    return {"order_id": oid, "proof_id": pid, "permit_id": permit["id"] if permit else None,
            "serial_total_s": total_gap}


def run_parallel(cli: ScenarioClient) -> dict:
    print("\n=== S2 并行：同版同时送审，内审2分钟/客户5分钟，第5分钟合并 ===")
    t0 = time.monotonic()
    order = cli.create_order("customer", "场景S2-并行无改样")
    oid = order["id"]
    cli.quote_accept("customer", "service", oid)
    png_data = png("s2.png", "V1-PARALLEL", (5, 150, 105))
    p = cli.upload("", "prepress", oid, png_data, "S2-并行校样.png")
    pid = p["id"]
    upload_at = p["created_at"]
    cli.send("prepress", pid)  # 上传后立即送客户 → 两条请求同时在途
    log("S2", "上传并立即同版送客户（并行组织）", "prepress", "both_reviews_active", code=200,
        logical_minute=0.0, wall_elapsed=time.monotonic() - t0, payload={"proof_id": pid})

    time.sleep(INTERNAL_MIN)
    r = cli.decide("prepress", p["tasks"]["internal"]["id"], "approve", "并行单内审2分钟通过")
    assert r.status_code == 200, r.text
    mid = r.json()
    log("S2", "内审第2分钟批准（客户仍在审阅）", "prepress", "internal_approved", code=200,
        note=f"此时 permit={mid['permit']}（应为 None）", logical_minute=2.0,
        wall_elapsed=time.monotonic() - t0)
    check("S2 仅内审通过不放行", mid["permit"] is None)

    time.sleep(CUSTOMER_MIN - INTERNAL_MIN)  # 到第5分钟
    r = cli.decide("customer", mid["tasks"]["customer"]["id"], "approve", "并行单客户第5分钟批准")
    assert r.status_code == 200, r.text
    final = r.json()
    permit = final["permit"]
    total_gap = gap_seconds(upload_at, permit["issued_at"]) if permit else None
    cust_gap = gap_seconds(final["tasks"]["customer"]["requested_at"], final["tasks"]["customer"]["acted_at"])
    log("S2", "客户第5分钟批准 → 合并放行", "customer", "permit_issued", code=200,
        note=f"上传到放行 {total_gap:.1f}s（映射 {total_gap / SCALE_SECONDS_PER_LOGICAL_MINUTE:.0f} 逻辑分钟）；客户请求到批准 {cust_gap:.1f}s",
        logical_minute=5.0, wall_elapsed=time.monotonic() - t0,
        payload={"permit_no": permit["permit_no"] if permit else None})
    check("S2 并行总时长≈5逻辑分钟", total_gap is not None and 4.5 <= total_gap <= 6.0,
          f"实测 {total_gap:.2f}s 墙钟（映射 {total_gap:.1f} 逻辑分钟）")
    return {"order_id": oid, "proof_id": pid, "permit_id": permit["id"] if permit else None,
            "parallel_total_s": total_gap}


def run_typo_case(cli: ScenarioClient, *, customer_approved_old: bool) -> dict:
    tag = "S3A" if customer_approved_old else "S3B"
    title = f"场景{tag}-并行第2分钟错字换稿" + ("-客户已批旧样" if customer_approved_old else "-客户仅查看")
    print(f"\n=== {tag} 并行遇错字换稿（{'旧批准随后失效' if customer_approved_old else '未完成请求撤回'}）===")
    t0 = time.monotonic()
    order = cli.create_order("customer", title, qty=800)
    oid = order["id"]
    cli.quote_accept("customer", "service", oid, amount_fen=165000)

    p1 = cli.upload("", "prepress", oid, png(f"{tag}-v1.png", "V1", (124, 58, 237)), f"{tag}-产品手册.png")
    v1 = p1["id"]
    cli.send("prepress", v1)
    log(tag, "v1 上传并并行送审", "prepress", "proof_uploaded+sent", code=200, logical_minute=0.0,
        wall_elapsed=time.monotonic() - t0, payload={"proof_id": v1, "filename": f"{tag}-产品手册.png"})

    time.sleep(1.0)
    cli.view("customer", v1)
    log(tag, "客户打开旧样查看（viewed_at，不等于批准）", "customer", "proof_viewed", code=200,
        logical_minute=1.0, wall_elapsed=time.monotonic() - t0)

    if customer_approved_old:
        time.sleep(0.5)
        r = cli.decide("customer", p1["tasks"]["customer"]["id"], "approve", "客户在错字发现前批准了 v1（后来无效）")
        assert r.status_code == 200, r.text
        log(tag, "客户第~1.5分钟明确批准 v1（内审尚未签，故暂无许可）", "customer", "customer_approved_v1",
            code=200, logical_minute=1.5, wall_elapsed=time.monotonic() - t0,
            payload={"customer_task_valid_after": r.json()["tasks"]["customer"]["valid"]})
        check(f"{tag} 客户旧批准已记录但未生成许可（内审未过）", r.json()["permit"] is None)

    # 第2分钟：内审发现错字并退改
    time.sleep(max(0.0, INTERNAL_MIN - (time.monotonic() - t0)))
    r = cli.decide("prepress", p1["tasks"]["internal"]["id"], "reject", "第2页联系电话错字（少一位），退回")
    assert r.status_code == 200, r.text
    log(tag, "内审第2分钟发现错字 → 退改 v1", "prepress", "internal_rejected", code=200,
        note="错字：联系电话少一位", logical_minute=2.0, wall_elapsed=time.monotonic() - t0)

    # 同名文件、不同字节 → 新校样身份
    p2 = cli.upload("", "prepress", oid,
                    png(f"{tag}-v2.png", "V2-TYPO-FIXED", (220, 38, 38), revision="PHONE FIXED"),
                    f"{tag}-产品手册.png", note="同名文件，字节与身份均为新版")
    v2 = p2["id"]
    log(tag, "同名文件重新上传 → 新校样身份+新内容摘要", "prepress", "proof_uploaded_v2", code=200,
        note=f"v2_id={v2} uuid={p2['proof_uuid'][:8]} sha={p2['content_sha256'][:12]}；v1_id={v1}",
        logical_minute=2.2, wall_elapsed=time.monotonic() - t0,
        payload={"v1_id": v1, "v2_id": v2, "same_filename": True,
                 "sha_changed": p2["content_sha256"] != p1["content_sha256"]})
    check(f"{tag} 同名上传生成不同身份与摘要", p2["id"] != v1 and p2["content_sha256"] != p1["content_sha256"])

    # 旧版状态核验
    old = cli.proof("customer", v1)
    log(tag, "客户点开旧通知/旧版本 → 看到历史样且不能批准新稿", "customer", "open_historical_v1", code=200,
        payload={"v1_is_current": old["is_current"],
                 "customer_status": old["tasks"]["customer"]["status"],
                 "customer_valid": old["tasks"]["customer"]["valid"],
                 "internal_status": old["tasks"]["internal"]["status"],
                 "internal_valid": old["tasks"]["internal"]["valid"]})
    if customer_approved_old:
        check(f"{tag} 旧客户批准已失去当前效力（valid=0）",
              old["tasks"]["customer"]["status"] == "approved" and old["tasks"]["customer"]["valid"] is False,
              f"status={old['tasks']['customer']['status']} valid={old['tasks']['customer']['valid']}")
    else:
        check(f"{tag} 未完成的客户请求已撤回（withdrawn）",
              old["tasks"]["customer"]["status"] == "withdrawn",
              f"status={old['tasks']['customer']['status']}")

    # 对旧任务的迟到/重复办理必须被拒
    r = cli.decide("customer", p1["tasks"]["customer"]["id"], "approve", "试图批准旧稿")
    log(tag, "对旧版客户任务再次批准 → 业务拒绝", "customer", "stale_approve_rejected", code=r.status_code,
        note=r.json().get("error", {}).get("code", r.text[:120]), logical_minute=2.4)
    check(f"{tag} 旧稿批准请求被拒（不能用旧通知开新稿）", r.status_code == 409
          and r.json()["error"]["code"] == "REVIEW_NOT_PENDING", f"HTTP {r.status_code}")

    # v2 完整双审 → 新许可
    r = cli.decide("prepress", p2["tasks"]["internal"]["id"], "approve", "错字已更正，内审通过")
    assert r.status_code == 200, r.text
    cli.send("prepress", v2)
    r = cli.decide("customer", p2["tasks"]["customer"]["id"], "approve", "v2 核对无误，批准")
    assert r.status_code == 200, r.text
    permit2 = r.json()["permit"]
    log(tag, "v2 同版双审齐备 → 新生产许可", "customer", "permit_issued_v2", code=200,
        note=f"permit_no={permit2['permit_no']} 绑定 proof_v2={v2} spec_version={permit2['spec_version']}",
        logical_minute=4.0, wall_elapsed=time.monotonic() - t0)
    check(f"{tag} 放行许可绑定新稿 v2", permit2 is not None and permit2["proof_version_id"] == v2)
    return {"order_id": oid, "v1": v1, "v2": v2, "permit_v2": permit2["id"] if permit2 else None}


def run_race(cli: ScenarioClient) -> dict:
    print("\n=== R1 两个浏览器并发领取同一生产许可 ===")
    order = cli.create_order("customer", "场景R1-双浏览器争领")
    oid = order["id"]
    cli.quote_accept("customer", "service", oid)
    p = cli.upload("", "prepress", oid, png("r1.png", "V1-RACE", (2, 132, 199)), "R1-争领校样.png")
    cli.send("prepress", p["id"])
    cli.decide("prepress", p["tasks"]["internal"]["id"], "approve", "内审")
    r = cli.decide("customer", p["tasks"]["customer"]["id"], "approve", "客户")
    permit_id = r.json()["permit"]["id"]
    log("R1", "双审通过，许可进入可领池", "system", "permit_issued", code=200,
        payload={"permit_id": permit_id})

    results: list[dict] = []
    barrier = threading.Barrier(2)

    def claim(username: str, station: str):
        c = httpx.Client(base_url=BASE_URL, timeout=30)
        try:
            barrier.wait()
            resp = c.post(f"/api/workshop/permits/{permit_id}/claim",
                          headers={"Authorization": f"Bearer {cli.tokens[username]}"},
                          json={"station": station})
            body = resp.json()
            results.append({"user": username, "station": station, "code": resp.status_code,
                            "error": body.get("error"),
                            "wo_no": (body.get("work_order") or {}).get("wo_no"),
                            "operator": (body.get("work_order") or {}).get("operator_name"),
                            "started_at": (body.get("work_order") or {}).get("started_at")})
        finally:
            c.close()

    t1 = threading.Thread(target=claim, args=("workshop", "WS-01"))
    t2 = threading.Thread(target=claim, args=("workshop2", "WS-02"))
    t0 = time.monotonic()
    t1.start(); t2.start(); t1.join(); t2.join()
    for res in sorted(results, key=lambda x: x["code"]):
        log("R1", "浏览器领取", res["user"], "claim", code=res["code"],
            note=json.dumps(res.get("error") or {"wo_no": res["wo_no"], "operator": res["operator"]},
                            ensure_ascii=False)[:180],
            wall_elapsed=time.monotonic() - t0)
    oks = [r for r in results if r["code"] == 200]
    conflicts = [r for r in results if r["code"] == 409 and (r["error"] or {}).get("code") == "ALREADY_CLAIMED"]
    check("R1 恰好一个浏览器领取成功", len(oks) == 1, f"success={[r['user'] for r in oks]}")
    check("R1 另一个收到 ALREADY_CLAIMED 并看到胜者", len(conflicts) == 1,
          f"conflict={[(r['user'], (r['error'] or {}).get('claimed_by_name')) for r in conflicts]}")
    if oks:
        check("R1 工单记录操作者与开工时刻", bool(oks[0]["operator"] and oks[0]["started_at"]),
              f"operator={oks[0]['operator']} started_at={oks[0]['started_at']}")
    return {"permit_id": permit_id, "results": results}


def run_download_check(cli: ScenarioClient) -> dict:
    print("\n=== P1 下载权限与真实字节 ===")
    orders = cli.http.get("/api/orders", headers=cli.h("customer")).json()["orders"]
    ord1 = next(o for o in orders if o["order_no"] == "ORD-000001")
    detail = cli.order("customer", ord1["id"])
    fid = detail["proofs"][0]["main_file"]["id"]
    sha = detail["proofs"][0]["content_sha256"]

    r1 = cli.http.get(f"/api/files/{fid}/content", headers=cli.h("customer"))
    log("P1", "客户本人下载校样", "customer", "download_own", code=r1.status_code,
        note=f"png_magic={r1.content[:8] == b'\x89PNG\r\n\x1a\n'} sha_header={r1.headers.get('x-content-sha256', '')[:12]}")
    check("P1 本人下载 200 且为真实 PNG 字节", r1.status_code == 200 and r1.content[:8] == b"\x89PNG\r\n\x1a\n")
    check("P1 响应摘要与库内一致", r1.headers.get("x-content-sha256") == sha)

    r2 = cli.http.get(f"/api/files/{fid}/content", headers=cli.h("customer2"))
    log("P1", "客户二尝试下载客户一文件", "customer2", "download_cross", code=r2.status_code,
        note=r2.json().get("error", {}).get("code", ""))
    check("P1 跨客户下载被拒 403", r2.status_code == 403 and r2.json()["error"]["code"] == "FORBIDDEN")

    r3 = cli.http.get(f"/api/files/{fid}/content")
    log("P1", "匿名下载", "anonymous", "download_anon", code=r3.status_code)
    check("P1 匿名下载被拒 401", r3.status_code == 401)

    r4 = cli.http.get(f"/api/files/{fid}/content?access_token={cli.tokens['customer']}")
    log("P1", "query token 供 <img> 预览", "customer", "preview_query_token", code=r4.status_code)
    check("P1 query token 预览 200", r4.status_code == 200 and r4.content[:8] == b"\x89PNG\r\n\x1a\n")
    return {"file_id": fid}


def run_qc_rework_delivery(cli: ScenarioClient) -> dict:
    print("\n=== QC 质检/隔离/返工/配送：错签样更正、少试样、重复返工、复核失败、配送后追查 ===")
    t0 = time.monotonic()
    all_ok = {"check_content": True, "check_paper": True, "check_duplex": True, "check_soil": True}
    order = cli.create_order("customer", "场景QC-质检返工配送", qty=60)
    oid = order["id"]
    cli.quote_accept("customer", "service", oid)
    p = cli.upload("", "prepress", oid, png("qc.png", "V1-QC", (6, 95, 70)), "QC校样.png")
    cli.send("prepress", p["id"])
    cli.decide("prepress", p["tasks"]["internal"]["id"], "approve", "内审通过")
    r = cli.decide("customer", p["tasks"]["customer"]["id"], "approve", "客户批准")
    permit_id = r.json()["permit"]["id"]
    cli.http.post(f"/api/workshop/permits/{permit_id}/claim", headers=cli.h("workshop"), json={"station": "WS-01"})
    units = cli.units("workshop", oid)
    log("QC", "开工即固定单元（20/单元，共 3 单元，各 2 试样）", "system", "qc_plan_fixed", code=200,
        payload={"unit_count": len(units), "seq": [[u["seq_from"], u["seq_to"]] for u in units]},
        logical_minute=0.0, wall_elapsed=time.monotonic() - t0)
    check("QC 60 份固定为 3 个单元", len(units) == 3 and [u["due_count"] for u in units] == [20, 20, 20])

    # 单元1：少一试样 → 质检被拒 → 补齐后放行
    u1 = units[0]
    cli.produce("workshop", u1["id"], include_samples=False)
    cli.supply_samples("workshop", u1["id"], 1)  # 只补 1 份，仍缺 1
    r = cli.inspect("qc", u1["id"], all_ok, "试样未齐应被拒")
    log("QC", "少一试样时质检被拒", "qc", "inspect_blocked", code=r.status_code,
        note=r.json().get("error", {}).get("code", ""), logical_minute=1.0)
    check("QC 少试样不能质检", r.status_code == 409 and r.json()["error"]["code"] == "SAMPLES_MISSING")
    cli.supply_samples("workshop", u1["id"], 1)
    r = cli.inspect("qc", u1["id"], all_ok, "补齐两份试样后合格")
    check("QC 补齐试样后放行", r.status_code == 200 and r.json()["unit"]["status"] == "passed")

    # 单元2：质检员不能自产自批（用车间账号应 403）
    u2 = units[1]
    cli.produce("workshop", u2["id"])
    r = cli.inspect("workshop", u2["id"], all_ok, "车间试图自检")
    check("QC 车间角色不能质检(403)", r.status_code == 403)
    r = cli.inspect("qc", u2["id"], all_ok, "独立质检员合格放行")
    check("QC 独立质检员放行", r.status_code == 200)

    # 单元3：错签样（内容与签样不一致）→ 整单元隔离 20
    u3 = units[2]
    cli.produce("workshop", u3["id"])
    bad = {**all_ok, "check_content": False}
    r = cli.inspect("qc2", u3["id"], bad, "发现错签样，内容与签样不一致，整单元隔离")
    log("QC", "末单元错签样整单元隔离", "qc2", "qc_quarantined", code=r.status_code,
        payload={"unit": u3["unit_no"], "quarantined": 20}, logical_minute=3.0)
    check("QC 错签样整单元隔离", r.status_code == 200 and r.json()["unit"]["status"] == "quarantined")

    # 隔离件不能配送；重复返工申请第二次被拒
    r = cli.pick("delivery", u3["id"], 1)
    check("QC 隔离件配送被拒", r.status_code == 409 and r.json()["error"]["code"] == "UNIT_NOT_RELEASED")
    r1 = cli.create_rework("workshop", u3["id"], "错签样内容不符，返工 20 份")
    check("QC 首次返工申请成功", r1.status_code == 200)
    r2 = cli.create_rework("workshop", u3["id"], "重复返工申请")
    log("QC", "重复返工申请被拒", "workshop", "rework_duplicate", code=r2.status_code,
        note=r2.json().get("error", {}).get("code", ""))
    check("QC 重复返工申请被拒", r2.status_code == 409 and r2.json()["error"]["code"] == "REWORK_ALREADY_OPEN")

    # 复核失败（另一质检员）：隔离维持，原记录保留不被覆盖
    r = cli.recheck("qc", u3["id"], {**all_ok, "check_content": False}, "复核确认内容仍不符")
    recs = cli.http.get(f"/api/qc/units/{u3['id']}/inspections", headers=cli.h("qc")).json()["inspections"]
    check("QC 复核另起记录且原意见保留", r.status_code == 200 and len(recs) == 2
          and recs[0]["is_recheck"] is False and recs[1]["is_recheck"] is True)

    # 客服批准 → 车间领返工许可补产 → 质检合格抵缺口 → 原坏件报废
    rework_id = r1.json()["rework"]["id"]
    dec = cli.decide_rework("service", rework_id, "approve", "同意返工，车间承担成本")
    check("QC 客服批准返工并签发新许可", dec.status_code == 200 and dec.json()["rework"]["new_permit_id"])
    new_permit = dec.json()["rework"]["new_permit_id"]
    claim = cli.claim_rework("workshop", new_permit)
    check("QC 车间领取返工许可", claim.status_code == 200)
    ru = claim.json()["unit"]
    cli.produce("workshop", ru["id"])
    r = cli.inspect("qc", ru["id"], all_ok, "返工合格件，抵原应交缺口")
    check("QC 返工合格件放行", r.status_code == 200 and r.json()["unit"]["released_qty"] == 20)
    r = cli.dispose("qc", u3["id"], "scrap", "错签样 20 份转报废，实物闭合")
    check("QC 原坏件报废闭合", r.status_code == 200 and r.json()["unit"]["status"] == "closed")

    # 配送：只领已放行份；领走后复核失败 → 自动开质量追查
    deliverable = cli.deliverable("delivery")
    mine = [d for d in deliverable if d["order_id"] == oid]
    check("QC 可配送量恰为订购 60（坏件不计）", sum(d["pickable_qty"] for d in mine) == 60)
    for d in mine:
        cli.pick("delivery", d["id"], d["pickable_qty"])
    s = cli.summary("service", oid)
    log("QC", "数量对账", "system", "reconcile", code=200, payload={
        "ordered": s["ordered_qty"], "sample_used": s["sample_used"], "released": s["released_qty"],
        "delivered": s["delivered_qty"], "scrapped": s["scrapped_qty"], "gap": s["open_delivery_gap"]})
    check("QC 数量对回订购与实交",
          s["ordered_qty"] == 60 and s["delivered_qty"] == 60 and s["released_qty"] == 60
          and s["scrapped_qty"] == 20 and s["open_delivery_gap"] == 0 and s["fully_delivered"] is True)
    # 配送领走后对单元1复核失败 → 质量追查
    r = cli.recheck("qc2", u1["id"], {**all_ok, "check_soil": False}, "客户反馈污损，配送后追查")
    traces = cli.traces("service", oid)
    check("QC 配送后复核失败自动开追查", r.status_code == 200 and any(t["status"] == "open" for t in traces))
    return {"order_id": oid, "summary": s, "trace_count": len(traces)}


def main() -> int:
    print(f"场景脚本目标服务：{BASE_URL}（时间压缩：{SCALE_SECONDS_PER_LOGICAL_MINUTE} 秒 ≈ 1 业务分钟）")
    cli = ScenarioClient()
    try:
        health = cli.http.get("/api/health")
        health.raise_for_status()
        print("健康检查：", health.json())
        for u in ("customer", "customer2", "service", "prepress", "workshop", "workshop2",
                  "qc", "qc2", "delivery"):
            cli.login(u)
        print("九个演示账号登录完成")

        s1 = run_serial(cli)
        s2 = run_parallel(cli)
        s3a = run_typo_case(cli, customer_approved_old=True)
        s3b = run_typo_case(cli, customer_approved_old=False)
        race = run_race(cli)
        dl = run_download_check(cli)
        qc = run_qc_rework_delivery(cli)
    except Exception as exc:  # noqa: BLE001
        print(f"\n场景执行异常：{type(exc).__name__}: {exc}")
        out = config.DATA_DIR / "scenario-timeline.json"
        out.write_text(json.dumps({"base_url": BASE_URL, "timeline": TIMELINE,
                                    "assertions": ASSERTIONS, "fatal": str(exc)},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写出部分时间线：{out}")
        return 2

    report = {
        "base_url": BASE_URL,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "time_compression": "1 real second represents 1 logical minute (60x compressed)",
        "summary": {
            "S1_serial_total_logical_min": round(s1["serial_total_s"] / SCALE_SECONDS_PER_LOGICAL_MINUTE, 2),
            "S2_parallel_total_logical_min": round(s2["parallel_total_s"] / SCALE_SECONDS_PER_LOGICAL_MINUTE, 2),
            "S3A": s3a, "S3B": s3b, "R1": {"permit_id": race["permit_id"], "results": race["results"]},
            "P1": dl, "QC": qc,
        },
        "timeline": TIMELINE,
        "assertions": ASSERTIONS,
        "all_passed": all(a["ok"] for a in ASSERTIONS),
    }
    out = config.DATA_DIR / "scenario-timeline.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(1 for a in ASSERTIONS if a["ok"])
    print(f"\n=== 场景断言 {passed}/{len(ASSERTIONS)} 通过；时间线已写入 {out} ===")
    for a in ASSERTIONS:
        if not a["ok"]:
            print("  未通过：", a)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
