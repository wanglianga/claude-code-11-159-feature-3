import React, { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from '../api'
import { useApp } from '../store'
import {
  type QcUnit, type QualitySummary, type ReworkOrder, type Todo, type WorkOrder,
  COST_BEARER_META, REWORK_STATUS_META, fmtDateTime,
} from '../types'
import { Badge, Empty, Loading, Modal, StatusBadge } from './ui'
import { QcUnitTable, SummaryCards, UnitStatusBadge } from './qc'

interface ReworkPermit {
  id: number
  permit_no: string
  order_id: number
  rework_order_id: number
  rework_no?: string
  redo_qty?: number
  order_no?: string
  title?: string
}

export default function WorkshopQcPanel() {
  const { toast } = useApp()
  const [wos, setWos] = useState<WorkOrder[]>([])
  const [unitsByOrder, setUnitsByOrder] = useState<Record<number, QcUnit[]>>({})
  const [summaries, setSummaries] = useState<Record<number, QualitySummary>>({})
  const [reworkPermits, setReworkPermits] = useState<ReworkPermit[]>([])
  const [reworks, setReworks] = useState<ReworkOrder[]>([])
  const [todos, setTodos] = useState<Todo[]>([])
  const [loading, setLoading] = useState(true)
  const [reworkTarget, setReworkTarget] = useState<QcUnit | null>(null)
  const [reason, setReason] = useState('')
  const [cost, setCost] = useState<'workshop' | 'customer' | 'factory'>('workshop')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [wo, rp, rw, t] = await Promise.all([
        api.get<{ work_orders: WorkOrder[] }>('/api/workshop/work-orders'),
        api.get<{ permits: ReworkPermit[] }>('/api/workshop/rework-permits'),
        api.get<{ reworks: ReworkOrder[] }>('/api/workshop/reworks').catch(() => ({ reworks: [] })),
        api.get<{ todos: Todo[] }>('/api/auth/todos'),
      ])
      setWos(wo.work_orders)
      setReworkPermits(rp.permits)
      setReworks(rw.reworks ?? [])
      setTodos(t.todos)
      const orderIds = Array.from(new Set(wo.work_orders.map((w) => w.order_id)))
      const unitMap: Record<number, QcUnit[]> = {}
      const sumMap: Record<number, QualitySummary> = {}
      await Promise.all(orderIds.map(async (oid) => {
        const [u, s] = await Promise.all([
          api.get<{ units: QcUnit[] }>(`/api/qc/orders/${oid}/units`),
          api.get<QualitySummary>(`/api/qc/orders/${oid}/summary`),
        ])
        unitMap[oid] = u.units
        sumMap[oid] = s
      }))
      setUnitsByOrder(unitMap)
      setSummaries(sumMap)
    } catch (e) {
      toast('error', '质检生产数据加载失败', e instanceof Error ? e.message : '')
    } finally { setLoading(false) }
  }, [toast])

  useEffect(() => { void load() }, [load])

  const produce = async (u: QcUnit, includeSamples: boolean) => {
    try {
      await api.post(`/api/workshop/units/${u.id}/produce`, { include_samples: includeSamples })
      toast('success', '产出已登记', `${u.unit_no} 连续应交份${includeSamples ? '与 2 份关联试样' : '（未含试样，需补交）'}`)
      await load()
    } catch (e) {
      toast('error', '登记失败', e instanceof ApiError ? `${e.code} · ${e.message}` : String(e))
    }
  }

  const supply = async (u: QcUnit) => {
    try {
      await api.post(`/api/workshop/units/${u.id}/samples`, { count: u.samples_missing })
      toast('success', '试样已补齐', `${u.unit_no} 补足 ${u.samples_missing} 份`)
      await load()
    } catch (e) {
      toast('error', '补试样失败', e instanceof ApiError ? e.message : String(e))
    }
  }

  const submitRework = async () => {
    if (!reworkTarget) return
    if (reason.trim().length < 5) { toast('warn', '请填写返工原因（至少 5 字）'); return }
    setBusy(true)
    try {
      await api.post(`/api/qc/units/${reworkTarget.id}/rework`, { reason, cost_bearer: cost })
      toast('success', '返工申请已提交，等待客服审批')
      setReworkTarget(null); setReason(''); await load()
    } catch (e) {
      toast('error', '返工申请失败', e instanceof ApiError ? `${e.code} · ${e.message}` : String(e))
    } finally { setBusy(false) }
  }

  const claimRework = async (p: ReworkPermit) => {
    try {
      const r = await api.post<{ unit: QcUnit }>(`/api/rework-permits/${p.id}/claim`, { station: 'WS-01' })
      toast('success', '已领取返工生产许可', `返工单元 ${r.unit.unit_no} 生成，补产 ${r.unit.due_count} 份抵缺口`)
      await load()
    } catch (e) {
      toast('error', '领取返工许可失败', e instanceof ApiError ? e.message : String(e))
    }
  }

  const allUnits = Object.values(unitsByOrder).flat()

  return (
    <div>
      <h3 className="card-title mt-24 mb-12">🧪 质检生产 · 连续序号登记 / 试样 / 返工</h3>
      <div className="hint mb-12">
        固定策略：每单元最多 20 份连续应交份，另加 2 份带关联序号试样（试样独立计数、不占订购量）；
        单元在开工前固定，质检失败不能临时拆小。质检未放行的箱子配送无法领取。
      </div>

      {todos.filter((t) => ['sample_due', 'rework_request_due', 'rework_claim_due'].includes(t.kind)).length > 0 && (
        <div className="todo-bar">
          {todos.filter((t) => ['sample_due', 'rework_request_due', 'rework_claim_due'].includes(t.kind)).map((t, i) => (
            <span key={i} className="todo-chip" style={{ cursor: 'default' }}>
              <span className="dot" style={{ background: t.kind === 'sample_due' ? 'var(--amber)' : 'var(--violet)' }} />
              <span className="txt"><b>{t.order_no}</b> · {t.title}</span>
            </span>
          ))}
        </div>
      )}

      {reworkPermits.length > 0 && (
        <>
          <div className="card-title mb-8">返工生产许可（客服批准后领取）</div>
          <div className="card mb-16">
            <div className="table-wrap">
              <table className="data">
                <thead><tr><th>返工许可</th><th>返工单</th><th>订单</th><th>允许重做</th><th></th></tr></thead>
                <tbody>
                  {reworkPermits.map((p) => (
                    <tr key={p.id}>
                      <td className="mono small">{p.permit_no}</td>
                      <td className="small">{p.rework_no}</td>
                      <td className="small">{p.order_no}</td>
                      <td className="num">{p.redo_qty} 份</td>
                      <td><button className="btn btn-primary btn-sm" onClick={() => claimRework(p)}>领取并补产</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {reworks.length > 0 && (
        <>
          <div className="card-title mb-8">返工单跟踪</div>
          <div className="card mb-16">
            <div className="table-wrap">
              <table className="data">
                <thead><tr><th>返工单</th><th>原隔离单元</th><th>重做数量</th><th>原因</th><th>成本</th><th>状态</th></tr></thead>
                <tbody>
                  {reworks.map((r) => (
                    <tr key={r.id}>
                      <td className="mono small">{r.rework_no}</td>
                      <td className="small">{r.source_unit_no}</td>
                      <td className="num">{r.redo_qty}</td>
                      <td className="small" style={{ maxWidth: 260 }}>{r.reason}</td>
                      <td className="small">{COST_BEARER_META[r.cost_bearer]}</td>
                      <td><StatusBadge status={r.status} map={REWORK_STATUS_META} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {loading ? <Loading /> : allUnits.length === 0 ? (
        <div className="card"><Empty icon="🏭" title="暂无质检单元" hint="领取生产许可开工后自动生成单元" /></div>
      ) : (
        wos.map((w) => {
          const units = (unitsByOrder[w.order_id] ?? []).filter((u) => u.work_order_id === w.id)
          const summary = summaries[w.order_id]
          if (units.length === 0) return null
          return (
            <div key={w.id} className="mb-16">
              <div className="flex items-center gap-8 mb-8 flex-wrap">
                <b>{w.wo_no}</b>
                <Badge meta={{ label: w.status === 'active' ? '生产中' : w.status === 'completed' ? '已完工' : '已停工',
                  cls: w.status === 'active' ? 'badge-blue' : w.status === 'completed' ? 'badge-green' : 'badge-amber' }} />
                <span className="small muted">{w.order_no} · 工位 {w.station}</span>
              </div>
              {summary && <div className="mb-12"><SummaryCards s={summary} /></div>}
              <QcUnitTable
                units={units}
                extra={(u) => (
                  <div className="flex gap-6 flex-wrap">
                    {u.due_remaining > 0 && (
                      <>
                        <button className="btn btn-primary btn-sm" onClick={() => produce(u, true)}>登记产出（含试样）</button>
                        <button className="btn btn-sm" onClick={() => produce(u, false)}>仅产应交份</button>
                      </>
                    )}
                    {u.due_remaining === 0 && u.samples_missing > 0 && (
                      <button className="btn btn-sm" style={{ borderColor: 'var(--amber)' }} onClick={() => supply(u)}>补交试样（{u.samples_missing}）</button>
                    )}
                    {u.status === 'quarantined' && (
                      <button className="btn btn-danger btn-sm" onClick={() => { setReworkTarget(u); setReason(''); setCost('workshop') }}>发起返工</button>
                    )}
                    {u.status === 'passed' && <span className="small" style={{ color: 'var(--green)' }}>已放行 {u.released_qty}</span>}
                    {u.status === 'closed' && <span className="small muted">实物已闭合</span>}
                  </div>
                )}
              />
            </div>
          )
        })
      )}

      <Modal open={!!reworkTarget} onClose={() => setReworkTarget(null)} title={reworkTarget ? `返工申请 · ${reworkTarget.unit_no}` : ''}
        footer={<><button className="btn" onClick={() => setReworkTarget(null)}>取消</button>
          <button className="btn btn-primary" disabled={busy} onClick={submitRework}>{busy ? '提交中…' : '提交返工单'}</button></>}>
        {reworkTarget && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div className="small">原隔离单元 {reworkTarget.unit_no}（序号 {reworkTarget.seq_from}-{reworkTarget.seq_to}，{reworkTarget.due_count} 份）。
              返工合格件将抵原应交缺口，原坏件须报废或返修，不会与新好件重复计可交。</div>
            <div className="field"><label>返工原因</label>
              <textarea className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="如：末单元背面污损，申请返工补印" /></div>
            <div className="field"><label>成本承担</label>
              <select className="select" value={cost} onChange={(e) => setCost(e.target.value as typeof cost)}>
                <option value="workshop">车间承担</option>
                <option value="factory">厂方承担</option>
                <option value="customer">客户承担</option>
              </select></div>
            <div className="hint">允许重做数量默认等于隔离应交份（{reworkTarget.due_count}），客服审批后车间另领新生产许可。</div>
          </div>
        )}
      </Modal>
    </div>
  )
}
