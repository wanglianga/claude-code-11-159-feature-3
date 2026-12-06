"""SQLite 数据访问层。

设计要点：
- 使用 isolation_level=None 的 autocommit 连接，业务代码显式
  ``BEGIN IMMEDIATE`` / ``COMMIT``，把“检查 + 写入”放进同一个写事务，
  用来保证车间争领、批准与换稿并发、幂等上传等竞争条件的原子性。
- 所有金额以整数“分”存储。
- 时间统一存 UTC ISO-8601 字符串（毫秒），前端按本地时区展示。
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from . import config


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(
        str(config.DB_PATH), timeout=15.0, isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """显式写事务；异常回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT NOT NULL UNIQUE,
    password_salt   TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    display_name    TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('customer','service','prepress','workshop','qc','delivery')),
    station         TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER,
    actor_id    INTEGER,
    actor_name  TEXT,
    actor_role  TEXT,
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_order ON audit_events(order_id, id);

CREATE TABLE IF NOT EXISTS files (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id         INTEGER NOT NULL REFERENCES orders(id),
    proof_version_id INTEGER,
    storage_key      TEXT NOT NULL,   -- 受控目录内相对路径，服务端生成（内容寻址，可被多记录引用）
    original_name    TEXT NOT NULL,
    mime             TEXT NOT NULL,
    size_bytes       INTEGER NOT NULL,
    sha256           TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('proof','preview','attachment')),
    uploaded_by      INTEGER REFERENCES users(id),
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_order ON files(order_id);
CREATE INDEX IF NOT EXISTS idx_files_proof ON files(proof_version_id);
CREATE INDEX IF NOT EXISTS idx_files_key ON files(storage_key);

CREATE TABLE IF NOT EXISTS orders (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no           TEXT NOT NULL UNIQUE,
    customer_id        INTEGER NOT NULL REFERENCES users(id),
    title              TEXT NOT NULL,
    paper              TEXT NOT NULL,
    size_label         TEXT NOT NULL,
    size_mm            TEXT NOT NULL,
    sides              TEXT NOT NULL CHECK (sides IN ('single','double')),
    quantity           INTEGER NOT NULL CHECK (quantity > 0),
    delivery_date      TEXT NOT NULL,           -- YYYY-MM-DD
    notes              TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL,
    spec_version       INTEGER NOT NULL DEFAULT 1,
    frozen_spec_json   TEXT,                    -- 接受报价时冻结的规格快照
    accepted_quote_id  INTEGER,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    cancelled_at       TEXT,
    cancel_reason      TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id, id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS quotes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    kind            TEXT NOT NULL CHECK (kind IN ('initial','change')),
    change_request_id INTEGER,
    lines_json      TEXT NOT NULL,              -- [{name, amount_fen}]
    amount_fen      INTEGER NOT NULL CHECK (amount_fen >= 0),
    status          TEXT NOT NULL CHECK (status IN ('open','accepted','expired','superseded')),
    note            TEXT NOT NULL DEFAULT '',
    valid_from      TEXT NOT NULL,
    valid_until     TEXT NOT NULL,
    created_by      INTEGER REFERENCES users(id),
    created_at      TEXT NOT NULL,
    accepted_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_quotes_order ON quotes(order_id, id);

CREATE TABLE IF NOT EXISTS change_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    customer_id   INTEGER NOT NULL REFERENCES users(id),
    reason        TEXT NOT NULL,
    new_spec_json TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('requested','quoted','accepted','rejected','withdrawn')),
    quote_id      INTEGER REFERENCES quotes(id),
    response_note TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    handled_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_change_order ON change_requests(order_id, id);

CREATE TABLE IF NOT EXISTS cancel_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    customer_id   INTEGER NOT NULL REFERENCES users(id),
    reason        TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('requested','approved','rejected')),
    decision_note TEXT NOT NULL DEFAULT '',
    handled_by    INTEGER REFERENCES users(id),
    created_at    TEXT NOT NULL,
    handled_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_cancel_order ON cancel_requests(order_id, id);

CREATE TABLE IF NOT EXISTS proof_versions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    proof_uuid      TEXT NOT NULL UNIQUE,       -- 每次上传生成的新校样身份
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    spec_version    INTEGER NOT NULL,
    version_no      INTEGER NOT NULL,           -- 同订单内递增
    file_id         INTEGER NOT NULL REFERENCES files(id),
    preview_file_id INTEGER NOT NULL REFERENCES files(id),
    manifest_json   TEXT NOT NULL DEFAULT '[]', -- 简单附件清单
    content_sha256  TEXT NOT NULL,
    note            TEXT NOT NULL DEFAULT '',
    uploaded_by     INTEGER REFERENCES users(id),
    is_current      INTEGER NOT NULL DEFAULT 1, -- 同规格下最新版本
    superseded_by_id INTEGER,
    created_at      TEXT NOT NULL,
    UNIQUE(order_id, version_no)
);
CREATE INDEX IF NOT EXISTS idx_proofs_order ON proof_versions(order_id, id);
CREATE INDEX IF NOT EXISTS idx_proofs_current ON proof_versions(order_id, is_current);

CREATE TABLE IF NOT EXISTS review_tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    proof_version_id INTEGER NOT NULL REFERENCES proof_versions(id),
    track           TEXT NOT NULL CHECK (track IN ('internal','customer')),
    status          TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','withdrawn')),
    valid           INTEGER NOT NULL DEFAULT 1, -- 批准被新版本取代后置 0（失去当前效力）
    requested_at    TEXT,                        -- 客户任务送审时刻；内审在上传时建立
    activated_by    INTEGER REFERENCES users(id),
    viewed_at       TEXT,                         -- 客户“已查看”，绝不等于批准
    acted_at        TEXT,
    actor_id        INTEGER REFERENCES users(id),
    actor_name      TEXT,
    note            TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    UNIQUE(proof_version_id, track)
);
CREATE INDEX IF NOT EXISTS idx_review_proof ON review_tasks(proof_version_id);
CREATE INDEX IF NOT EXISTS idx_review_pending ON review_tasks(status, valid, track);

CREATE TABLE IF NOT EXISTS permits (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    permit_no       TEXT NOT NULL UNIQUE,
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    proof_version_id INTEGER NOT NULL REFERENCES proof_versions(id),
    spec_version    INTEGER NOT NULL,
    spec_hash       TEXT NOT NULL,
    permit_kind     TEXT NOT NULL DEFAULT 'production' CHECK (permit_kind IN ('production','rework')),
    rework_order_id INTEGER,
    status          TEXT NOT NULL CHECK (status IN ('issued','claimed','stopped','revoked')),
    issued_at       TEXT NOT NULL,
    claimed_at      TEXT,
    claimed_by_id   INTEGER REFERENCES users(id),
    claimed_by_name TEXT,
    station         TEXT,
    started_at      TEXT,
    work_order_id   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_permits_status ON permits(status, id);
CREATE INDEX IF NOT EXISTS idx_permits_order ON permits(order_id, id);
CREATE INDEX IF NOT EXISTS idx_permits_proof ON permits(proof_version_id);

CREATE TABLE IF NOT EXISTS work_orders (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    wo_no          TEXT NOT NULL UNIQUE,
    permit_id      INTEGER NOT NULL UNIQUE REFERENCES permits(id),
    order_id       INTEGER NOT NULL REFERENCES orders(id),
    proof_version_id INTEGER NOT NULL REFERENCES proof_versions(id),
    claimed_by_id  INTEGER REFERENCES users(id),
    operator_name  TEXT NOT NULL,
    station        TEXT NOT NULL DEFAULT '',
    claimed_at     TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('active','stopped','completed')),
    stopped_at     TEXT,
    stop_reason    TEXT NOT NULL DEFAULT '',
    completed_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_wo_status ON work_orders(status, id);
CREATE INDEX IF NOT EXISTS idx_wo_order ON work_orders(order_id, id);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key        TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    scope      TEXT NOT NULL,
    fingerprint TEXT NOT NULL DEFAULT '',
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (key, user_id, scope)
);

-- ===========================================================================
-- 质检 / 隔离 / 返工 / 放行 / 配送
-- ===========================================================================
-- 一套固定的单元生成策略（开工前写定，失败后不可临时拆小）：
-- 每个放行单元最多 UNIT_MAX 份连续应交份，单元最后随产 2 份带关联序号试样。
-- 试样独立计号、独立计数，绝不占用客户订购数量。

CREATE TABLE IF NOT EXISTS production_plans (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id      INTEGER NOT NULL UNIQUE REFERENCES work_orders(id),
    order_id           INTEGER NOT NULL REFERENCES orders(id),
    proof_version_id   INTEGER NOT NULL REFERENCES proof_versions(id),
    unit_strategy      TEXT NOT NULL DEFAULT 'fixed_20', -- 固定策略标识，只允许这一套
    unit_size          INTEGER NOT NULL,                  -- 每单元连续应交份上限（20）
    samples_per_unit   INTEGER NOT NULL DEFAULT 2,        -- 每单元另加试样份数（固定 2）
    order_qty          INTEGER NOT NULL,                  -- 客户订购应交份（冻结快照）
    total_units        INTEGER NOT NULL,                  -- 开工前固定的单元总数
    planned_due_copies INTEGER NOT NULL,                  -- 计划应交份合计（= order_qty，不含试样）
    planned_samples    INTEGER NOT NULL,                  -- 计划试样合计（= total_units*2）
    created_at         TEXT NOT NULL
);

-- 连续序号产出登记：应交份与试样分开，试样不占订购量
CREATE TABLE IF NOT EXISTS produced_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id   INTEGER NOT NULL REFERENCES work_orders(id),
    order_id        INTEGER NOT NULL REFERENCES orders(id),
    item_kind       TEXT NOT NULL CHECK (item_kind IN ('due','sample')),
    seq_no          INTEGER NOT NULL,          -- 同类内连续序号（due/sample 各自从 1 连续）
    unit_id         INTEGER REFERENCES qc_units(id),  -- 归属单元（试样随单元最后一份关联）
    rework_id       INTEGER REFERENCES rework_orders(id), -- 返工补产件指向其返工单
    item_status     TEXT NOT NULL DEFAULT 'ok' CHECK (item_status IN ('ok','defect','scrapped','repaired')),
    produced_by_id  INTEGER REFERENCES users(id),
    produced_at     TEXT NOT NULL,
    UNIQUE(work_order_id, item_kind, seq_no)
);
CREATE INDEX IF NOT EXISTS idx_items_order ON produced_items(order_id, item_kind, seq_no);
CREATE INDEX IF NOT EXISTS idx_items_unit ON produced_items(unit_id);

CREATE TABLE IF NOT EXISTS qc_units (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_no          TEXT NOT NULL UNIQUE,     -- 如 QC-WO-000002-U03
    work_order_id    INTEGER NOT NULL REFERENCES work_orders(id),
    order_id         INTEGER NOT NULL REFERENCES orders(id),
    proof_version_id INTEGER NOT NULL REFERENCES proof_versions(id),
    paper_batch      TEXT NOT NULL,            -- 同纸批
    seq_index        INTEGER NOT NULL,         -- 单元在工单内的次序（1 起，开工前固定）
    seq_from         INTEGER NOT NULL,         -- 连续应交份序号起（含）
    seq_to           INTEGER NOT NULL,         -- 连续应交份序号止（含）
    due_count        INTEGER NOT NULL,         -- 本单元应交份（<=unit_size，末单元可更小）
    sample_count     INTEGER NOT NULL DEFAULT 2,
    rework_of_unit_id INTEGER REFERENCES qc_units(id),  -- 返工补产单元指向原隔离单元
    status           TEXT NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting','inspecting','passed','quarantined','rework_planned','rework_done','closed')),
    released_qty     INTEGER NOT NULL DEFAULT 0,  -- 已放行应交份（通过=due_count；隔离=0；返工后补缺口）
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_units_order ON qc_units(order_id, seq_index);
CREATE INDEX IF NOT EXISTS idx_units_status ON qc_units(status);

-- 质检检查记录：固定四项检查字段；原意见永久保留，复核另起记录，绝不覆盖删除
CREATE TABLE IF NOT EXISTS qc_inspections (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_id          INTEGER NOT NULL REFERENCES qc_units(id),
    order_id         INTEGER NOT NULL REFERENCES orders(id),
    inspector_id     INTEGER NOT NULL REFERENCES users(id),
    inspector_name   TEXT NOT NULL,
    is_recheck       INTEGER NOT NULL DEFAULT 0,   -- 1=复核（纠错）记录
    recheck_of_id    INTEGER REFERENCES qc_inspections(id), -- 复核针对的原检查
    check_content    INTEGER NOT NULL,             -- 内容与签样一致 1合格/0不合格
    check_paper      INTEGER NOT NULL,             -- 纸张
    check_duplex     INTEGER NOT NULL,             -- 双面方向
    check_soil       INTEGER NOT NULL,             -- 污损
    verdict          TEXT NOT NULL CHECK (verdict IN ('passed','failed')),
    fail_fields      TEXT NOT NULL DEFAULT '[]',   -- 不合格字段名列表
    note             TEXT NOT NULL DEFAULT '',     -- 说明
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_insp_unit ON qc_inspections(unit_id, id);

-- 质检照片/说明凭证（记录照片或说明，至少其一）
CREATE TABLE IF NOT EXISTS qc_evidences (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id INTEGER NOT NULL REFERENCES qc_inspections(id),
    unit_id       INTEGER NOT NULL REFERENCES qc_units(id),
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    file_id       INTEGER REFERENCES files(id),    -- 照片（可空，仅文字说明时为空）
    note          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rework_orders (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    rework_no          TEXT NOT NULL UNIQUE,
    order_id           INTEGER NOT NULL REFERENCES orders(id),
    source_unit_id     INTEGER NOT NULL REFERENCES qc_units(id), -- 原隔离单元
    work_order_id      INTEGER NOT NULL REFERENCES work_orders(id),
    reason             TEXT NOT NULL,
    redo_qty           INTEGER NOT NULL CHECK (redo_qty > 0),    -- 允许重做数量（=隔离应交份）
    cost_bearer        TEXT NOT NULL DEFAULT 'workshop' CHECK (cost_bearer IN ('workshop','customer','factory')),
    status             TEXT NOT NULL DEFAULT 'requested'
        CHECK (status IN ('requested','approved','rejected','claimed','done','cancelled')),
    requested_by_id    INTEGER REFERENCES users(id),
    requested_at       TEXT NOT NULL,
    decided_by_id      INTEGER REFERENCES users(id),  -- 客服批准/驳回
    decided_at         TEXT,
    decision_note      TEXT NOT NULL DEFAULT '',
    new_permit_id      INTEGER REFERENCES permits(id), -- 批准后领的新生产许可
    new_work_order_id  INTEGER REFERENCES work_orders(id),
    new_unit_id        INTEGER REFERENCES qc_units(id),
    completed_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_rework_order ON rework_orders(order_id, id);
CREATE INDEX IF NOT EXISTS idx_rework_status ON rework_orders(status);

-- 配送只领已放行应交份；未检完/隔离件不可交付
CREATE TABLE IF NOT EXISTS delivery_picks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       INTEGER NOT NULL REFERENCES orders(id),
    unit_id        INTEGER NOT NULL REFERENCES qc_units(id),
    picked_qty     INTEGER NOT NULL,               -- 本次领取的已放行应交份
    delivery_user_id INTEGER NOT NULL REFERENCES users(id),
    delivery_name  TEXT NOT NULL,
    picked_at      TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_picks_order ON delivery_picks(order_id, id);

-- 配送领走后的质量追查：实物状态闭合可追溯
CREATE TABLE IF NOT EXISTS quality_traces (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER NOT NULL REFERENCES orders(id),
    unit_id       INTEGER REFERENCES qc_units(id),
    raised_by_id  INTEGER REFERENCES users(id),
    reason        TEXT NOT NULL,
    finding       TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    closed_note   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    closed_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_trace_order ON quality_traces(order_id, id);
"""


def _migrate_roles(conn: sqlite3.Connection) -> None:
    """旧库 users.role 的 CHECK 不含 qc/delivery：用“建新表-拷数据-改名”方式放宽。

    全新库的 SCHEMA 已含新角色，此函数检测到已含 'qc' 即直接跳过。
    """
    row = query_one(conn, "SELECT sql AS ddl FROM sqlite_master WHERE type='table' AND name='users'")
    if not row or "'qc'" in (row["ddl"] or ""):
        return
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("ALTER TABLE users RENAME TO users_legacy")
        conn.execute(
            """CREATE TABLE users (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                username        TEXT NOT NULL UNIQUE,
                password_salt   TEXT NOT NULL,
                password_hash   TEXT NOT NULL,
                display_name    TEXT NOT NULL,
                role            TEXT NOT NULL CHECK (role IN ('customer','service','prepress','workshop','qc','delivery')),
                station         TEXT,
                created_at      TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO users (id, username, password_salt, password_hash, display_name, role, station, created_at)
               SELECT id, username, password_salt, password_hash, display_name, role, station, created_at FROM users_legacy"""
        )
        conn.execute("DROP TABLE users_legacy")
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _migrate_permits(conn: sqlite3.Connection) -> None:
    """旧库 permits 对 proof_version_id 有 UNIQUE，返工需要同校样再发许可，故重建去约束。"""
    cols = query_all(conn, "PRAGMA table_info(permits)")
    if not cols or any(c["name"] == "permit_kind" for c in cols):
        return
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("ALTER TABLE permits RENAME TO permits_legacy")
        conn.execute(
            """CREATE TABLE permits (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                permit_no       TEXT NOT NULL UNIQUE,
                order_id        INTEGER NOT NULL REFERENCES orders(id),
                proof_version_id INTEGER NOT NULL REFERENCES proof_versions(id),
                spec_version    INTEGER NOT NULL,
                spec_hash       TEXT NOT NULL,
                permit_kind     TEXT NOT NULL DEFAULT 'production' CHECK (permit_kind IN ('production','rework')),
                rework_order_id INTEGER,
                status          TEXT NOT NULL CHECK (status IN ('issued','claimed','stopped','revoked')),
                issued_at       TEXT NOT NULL,
                claimed_at      TEXT,
                claimed_by_id   INTEGER REFERENCES users(id),
                claimed_by_name TEXT,
                station         TEXT,
                started_at      TEXT,
                work_order_id   INTEGER
            )"""
        )
        conn.execute(
            """INSERT INTO permits (id, permit_no, order_id, proof_version_id, spec_version, spec_hash,
                                    permit_kind, rework_order_id, status, issued_at, claimed_at, claimed_by_id,
                                    claimed_by_name, station, started_at, work_order_id)
               SELECT id, permit_no, order_id, proof_version_id, spec_version, spec_hash,
                      'production', NULL, status, issued_at, claimed_at, claimed_by_id,
                      claimed_by_name, station, started_at, work_order_id FROM permits_legacy"""
        )
        conn.execute("DROP TABLE permits_legacy")
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def init_db() -> None:
    config.ensure_dirs()
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        _migrate_roles(conn)
        _migrate_permits(conn)
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def query_one(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    return row_to_dict(conn.execute(sql, params).fetchone())


def query_all(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]
