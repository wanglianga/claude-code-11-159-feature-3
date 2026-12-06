import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api, ApiError } from '../api'
import { useApp } from '../store'
import { type QcUnit, type Todo, fmtDate, fmtDateTime } from '../types'
import { Empty, Loading, Modal } from '../components/ui'
import { UnitStatusBadge } from '../components/qc'

interface DeliverableUnit extends QcUnit {
  order_no: string
  title: string
  order_qty: number
  delivery_date: string
  picked_qty: number
  pickable_qty: number
}

export default function DeliveryPage() {
  const { user, toast } = useApp()
  const [units, setUnits] = useState<DeliverableUnit[]>([])
  const [todos, setTodos] = useState<Todo[]>([])
  const [loading, setLoading] = useState(true)
  const [pickTarget, setPickTarget] = useState<DeliverableUnit | null>(null)
  const [qty, setQty] = useState(1)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [d, t] = await Promise.all([
        api.get<{ units: DeliverableUnit[] }>('/api/delivery/deliverable'),
        api.get<{ todos: Todo[] }>('/api/auth/todos'),
      ])
      setUnits(d.units)
      setTodos(t.todos)
    } catch (e) {
      toast('error', '可交付清单加载失败', e instanceof Error ? e.message : '')
    } finally { setLoading(false) }
  }, [toast])

  useEffect(() => { void load() }, [load])

  const totalPickable = useMemo(() => units.reduce((s, u) => s + u.pickable_qty, 0), [units])
  const byOrder = useMemo(() => {
    const m = new Map<number, { order_no: string; title: string; delivery_date: string; order_qty: number; rows: DeliverableUnit[] }>()
    for (const u of units) {
      const key = u.order_id
      if (!m.has(key)) m.set(key, { order_no: u.order_no, title: u.title, delivery_date: u.delivery_date, order_qty: u.order_qty, rows: [] })
      m.get(key)!.rows.push(u)
    }
    return [...m.values()]
  }, [units])

  const submitPick = async () => {
    if (!pickTarget) return
    if (qty <= 0 || qty > pickTarget.pickable_qty) { toast('warn', '领取数量超出可放行余量'); return }
    setBusy(true)
    try {
      await api.post(`/api/delivery/units/${pickTarget.id}/pick`, { qty, note })
      toast('success', '已领取待交付件', `${pickTarget.unit_no} × ${qty} 份（仅限已放行应交份）`)
      setPickTarget(null); setNote(''); await load()
    } catch (e) {
      toast('error', '领取失败', e instanceof ApiError ? `${e.code} · ${e.message}` : String(e))
    } finally { setBusy(false) }
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h2>配送工作台 · {user?.display_name}</h2>
          <div className="desc">
            配送员只能领取<b>已质检放行</b>的应交份；待检、隔离或未检完的单元不会出现在清单中，未检完不得提前交付。
          </div>
        </div>
        <button className="btn" onClick={load}>刷新</button>
      </div>

      {todos.length > 0 && (
        <div className="todo-bar">
          {todos.map((t, i) => (
            <span key={i} className="todo-chip" style={{ cursor: 'default' }}>
              <span className="dot" style={{ background: 'var(--green)' }} />
              <span className="txt"><b>{t.order_no}</b> · {t.title}</span>
            </span>
          ))}
        </div>
      )}

      <div className="stat-grid">
        <div className="card stat-card"><div className="label">可领已放行份合计</div><div className="value" style={{ color: 'var(--green)' }}>{totalPickable}</div><div className="sub">不含试样、不含隔离件</div></div>
        <div className="card stat-card"><div className="label">涉及订单</div><div className="value">{byOrder.length}</div><div className="sub">按订单分组交付</div></div>
        <div className="card stat-card"><div className="label">当前配送员</div><div className="value" style={{ fontSize: 20 }}>{user?.display_name}</div><div className="sub">{user?.station}</div></div>
        <div className="card stat-card"><div className="label">硬性规则</div><div className="value" style={{ fontSize: 15 }}>未放行不可领</div><div className="sub">服务端按 released_qty 校验</div></div>
      </div>

      {loading ? <Loading /> : units.length === 0 ? (
        <div className="card"><Empty icon="🚚" title="当前没有可交付的已放行件" hint="质检通过并放行后，单元才会进入配送清单" /></div>
      ) : (
        <div style={{ display: 'grid', gap: 16 }}>
          {byOrder.map((g) => (
            <div key={g.order_no} className="card card-pad">
              <div className="flex justify-between items-center flex-wrap gap-8">
                <div>
                  <b style={{ fontSize: 15 }}>{g.order_no} · {g.title}</b>
                  <div className="small muted mt-4">交期 {fmtDate(g.delivery_date)} · 订购 {g.order_qty} 份</div>
                </div>
              </div>
              <div className="table-wrap mt-12">
                <table className="data">
                  <thead><tr><th>放行单元</th><th>连续序号</th><th>状态</th><th>已放行</th><th>已领</th><th>本次可领</th><th></th></tr></thead>
                  <tbody>
                    {g.rows.map((u) => (
                      <tr key={u.id}>
                        <td className="mono small">{u.unit_no}{u.is_rework_unit && <span className="badge badge-violet" style={{ marginLeft: 6 }}>返工合格件</span>}</td>
                        <td className="small num">{u.seq_from}-{u.seq_to}</td>
                        <td><UnitStatusBadge status={u.status} /></td>
                        <td className="num">{u.released_qty}</td>
                        <td className="num">{u.picked_qty}</td>
                        <td className="num"><b style={{ color: 'var(--green)' }}>{u.pickable_qty}</b></td>
                        <td>
                          <button className="btn btn-primary btn-sm" onClick={() => { setPickTarget(u); setQty(u.pickable_qty); setNote('') }}>
                            领取
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
        </div>
      )}

      <Modal open={!!pickTarget} onClose={() => setPickTarget(null)} title={pickTarget ? `领取已放行件 · ${pickTarget.unit_no}` : ''}
        footer={<><button className="btn" onClick={() => setPickTarget(null)}>取消</button>
          <button className="btn btn-primary" disabled={busy} onClick={submitPick}>{busy ? '提交中…' : '确认领取'}</button></>}>
        {pickTarget && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div className="small">订单 {pickTarget.order_no} · 序号 {pickTarget.seq_from}-{pickTarget.seq_to} · 放行 {pickTarget.released_qty} 份，已领 {pickTarget.picked_qty} 份。</div>
            <div className="field"><label>本次领取数量（最多 {pickTarget.pickable_qty}）</label>
              <input className="input" type="number" min={1} max={pickTarget.pickable_qty} value={qty}
                onChange={(e) => setQty(Number(e.target.value))} /></div>
            <div className="field"><label>配送备注</label>
              <input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="如：随批配送、签收人" /></div>
            <div className="hint">领取时刻 {fmtDateTime(new Date().toISOString())} 由系统记录配送员与数量。</div>
          </div>
        )}
      </Modal>
    </div>
  )
}
