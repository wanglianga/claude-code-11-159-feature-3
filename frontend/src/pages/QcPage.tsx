import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api, ApiError, getToken } from '../api'
import { useApp } from '../store'
import {
  type QcChecks, type QcInspection, type QcUnit, type QualityTrace, type Todo,
  QC_CHECK_FIELDS, fmtDateTime, fileUrlWithToken,
} from '../types'
import { Badge, Empty, Loading, Modal, StatusBadge } from '../components/ui'
import { QcChecksEditor, QcUnitTable, allOkChecks } from '../components/qc'

interface QueueUnit extends QcUnit {
  order_no?: string
  order_title?: string
  operator_name?: string | null
}

export default function QcPage() {
  const { user, toast } = useApp()
  const token = getToken() ?? ''
  const [queue, setQueue] = useState<QueueUnit[]>([])
  const [todos, setTodos] = useState<Todo[]>([])
  const [loading, setLoading] = useState(true)
  const [tab, setTab] = useState<'todo' | 'quarantine' | 'trace'>('todo')
  const [inspectTarget, setInspectTarget] = useState<QcUnit | null>(null)
  const [recheckTarget, setRecheckTarget] = useState<QcUnit | null>(null)
  const [disposeTarget, setDisposeTarget] = useState<QcUnit | null>(null)
  const [traces, setTraces] = useState<QualityTrace[]>([])
  const [detailUnit, setDetailUnit] = useState<QcUnit | null>(null)
  const [inspections, setInspections] = useState<QcInspection[]>([])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [q, t] = await Promise.all([
        api.get<{ units: QueueUnit[] }>('/api/qc/queue'),
        api.get<{ todos: Todo[] }>('/api/auth/todos'),
      ])
      setQueue(q.units)
      setTodos(t.todos)
    } catch (e) {
      toast('error', '质检队列加载失败', e instanceof Error ? e.message : '')
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => { void load() }, [load])

  const waiting = useMemo(
    () => queue.filter((u) => u.status === 'waiting' || u.status === 'inspecting'),
    [queue],
  )
  const quarantined = useMemo(() => queue.filter((u) => u.status === 'quarantined'), [queue])

  const openInspections = async (u: QcUnit) => {
    setDetailUnit(u)
    try {
      const d = await api.get<{ inspections: QcInspection[] }>(`/api/qc/units/${u.id}/inspections`)
      setInspections(d.inspections)
    } catch (e) {
      toast('error', '检查记录加载失败', e instanceof Error ? e.message : '')
    }
  }

  const counts = { todo: waiting.length, quarantine: quarantined.length, trace: todos.filter((t) => t.kind === 'trace_due').length }

  return (
    <div>
      <div className="page-head">
        <div>
          <h2>质检员工作台 · {user?.display_name}</h2>
          <div className="desc">
            固定四项检查（内容与签样一致 / 纸张 / 双面方向 / 污损），任一不合格整单元隔离并留照片或说明；
            质检员不能检验自己刚生产的单元，复核须由另一名质检员办理，原意见永久保留、失败记录不可删除覆盖。
          </div>
        </div>
        <button className="btn" onClick={load}>刷新</button>
      </div>

      {todos.length > 0 && (
        <div className="todo-bar">
          {todos.map((t, i) => (
            <span key={i} className="todo-chip" style={{ cursor: 'default' }}>
              <span className="dot" style={{ background: t.kind === 'qc_quarantined' ? 'var(--red)' : 'var(--amber)' }} />
              <span className="txt"><b>{t.order_no}</b> · {t.title}</span>
            </span>
          ))}
        </div>
      )}

      <div className="card" style={{ padding: 6, marginBottom: 16 }}>
        <div className="flex gap-6" style={{ padding: 6 }}>
          {([['todo', `待检 (${counts.todo})`], ['quarantine', `隔离 (${counts.quarantine})`], ['trace', `追查待闭合 (${counts.trace})`]] as const).map(([k, label]) => (
            <button key={k} className={`btn ${tab === k ? 'btn-primary' : ''}`} onClick={() => setTab(k)}>{label}</button>
          ))}
        </div>
      </div>

      {loading ? <Loading /> : tab === 'trace' ? (
        <TracePanel onChanged={load} />
      ) : (
        <QcUnitTable
          units={tab === 'todo' ? waiting : quarantined}
          extra={(u) => (
            <div className="flex gap-6 flex-wrap">
              <button className="btn btn-sm" onClick={() => openInspections(u)}>检查记录</button>
              {(u.status === 'waiting' || u.status === 'inspecting') && (
                <button className="btn btn-primary btn-sm" disabled={!u.ready_for_qc}
                  title={u.ready_for_qc ? '' : '应交份或试样未齐'} onClick={() => setInspectTarget(u)}>
                  质检办理
                </button>
              )}
              {u.status === 'passed' && (
                <button className="btn btn-sm" onClick={() => setRecheckTarget(u)}>复核/纠错</button>
              )}
              {u.status === 'quarantined' && (
                <>
                  <button className="btn btn-sm" onClick={() => setRecheckTarget(u)}>复核留痕</button>
                  <button className="btn btn-danger btn-sm" onClick={() => setDisposeTarget(u)}>实物处置</button>
                </>
              )}
            </div>
          )}
        />
      )}

      {inspectTarget && (
        <InspectModal
          unit={inspectTarget}
          recheck={false}
          onClose={() => setInspectTarget(null)}
          onDone={async () => { setInspectTarget(null); await load() }}
          toast={toast}
        />
      )}
      {recheckTarget && (
        <InspectModal
          unit={recheckTarget}
          recheck
          onClose={() => setRecheckTarget(null)}
          onDone={async () => { setRecheckTarget(null); await load() }}
          toast={toast}
        />
      )}
      {disposeTarget && (
        <DisposeModal unit={disposeTarget} onClose={() => setDisposeTarget(null)}
          onDone={async () => { setDisposeTarget(null); await load() }} toast={toast} />
      )}

      <Modal open={!!detailUnit} onClose={() => setDetailUnit(null)} wide title={detailUnit ? `检查记录 · ${detailUnit.unit_no}` : ''}>
        {inspections.length === 0 ? <Empty icon="📝" title="暂无检查记录" /> : (
          <div style={{ display: 'grid', gap: 12 }}>
            {inspections.map((r) => (
              <div key={r.id} className="review-track" style={{ borderLeftColor: r.verdict === 'passed' ? 'var(--green)' : 'var(--red)' }}>
                <div className="flex items-center gap-8 flex-wrap">
                  {r.is_recheck && <Badge meta={{ label: '复核', cls: 'badge-violet' }} />}
                  <b>{r.inspector_name}</b>
                  <Badge meta={r.verdict === 'passed' ? { label: '合格', cls: 'badge-green' } : { label: '不合格', cls: 'badge-red' }} />
                  <span className="small muted">{fmtDateTime(r.created_at)}</span>
                </div>
                <div className="small mt-8">
                  {QC_CHECK_FIELDS.map((f) => (
                    <span key={f.key} className="badge" style={{ marginRight: 6, background: r[f.key] ? 'var(--green-soft)' : 'var(--red-soft)', color: r[f.key] ? 'var(--green)' : 'var(--red)' }}>
                      {f.label}:{r[f.key] ? '合格' : '不合格'}
                    </span>
                  ))}
                </div>
                {r.fail_fields.length > 0 && <div className="small mt-8" style={{ color: 'var(--red)' }}>不合格项：{r.fail_fields.join('、')}</div>}
                {r.note && <div className="small mt-8">说明：{r.note}</div>}
                {r.evidences && r.evidences.filter((e) => e.photo_url).length > 0 && (
                  <div className="flex gap-8 mt-8 flex-wrap">
                    {r.evidences.filter((e) => e.photo_url).map((e) => (
                      <img key={e.id} src={fileUrlWithToken(e.photo_url!, token)} alt="凭证"
                        style={{ width: 96, height: 96, objectFit: 'cover', borderRadius: 8, border: '1px solid var(--line)' }} />
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}

function InspectModal({ unit, recheck, onClose, onDone, toast }: {
  unit: QcUnit
  recheck: boolean
  onClose: () => void
  onDone: () => void
  toast: ReturnType<typeof useApp>['toast']
}) {
  const [checks, setChecks] = useState<QcChecks>(allOkChecks())
  const [note, setNote] = useState('')
  const [photoIds, setPhotoIds] = useState<number[]>([])
  const [busy, setBusy] = useState(false)

  const uploadPhoto = async (file: File) => {
    const fd = new FormData()
    fd.append('order_id', String(unit.order_id))
    fd.append('photo', file)
    try {
      const r = await api.upload<{ file_id: number }>('/api/qc/photos', fd)
      setPhotoIds((ids) => [...ids, r.file_id])
      toast('success', '照片已上传', `file_id=${r.file_id}`)
    } catch (e) {
      toast('error', '照片上传失败', e instanceof ApiError ? e.message : String(e))
    }
  }

  const submit = async () => {
    if (!note.trim() && photoIds.length === 0) {
      toast('warn', '需要记录照片或说明', '至少填写其一'); return
    }
    setBusy(true)
    try {
      const path = recheck ? 'recheck' : 'inspect'
      await api.post(`/api/qc/units/${unit.id}/${path}`, { checks, note, photo_file_ids: photoIds })
      toast('success', recheck ? '复核已留痕（原记录保留）' : '质检已办理')
      onDone()
    } catch (e) {
      toast('error', '提交失败', e instanceof ApiError ? `${e.code} · ${e.message}` : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={onClose} wide
      title={`${recheck ? '复核/纠错' : '质检办理'} · ${unit.unit_no}（序号 ${unit.seq_from}-${unit.seq_to}，${unit.due_count} 应交份 + ${unit.sample_count} 试样）`}
      footer={<><button className="btn" onClick={onClose}>取消</button>
        <button className="btn btn-primary" disabled={busy} onClick={submit}>{busy ? '提交中…' : '提交结论'}</button></>}>
      <div className="hint" style={{ marginBottom: 12 }}>
        生产：{unit.producer_name ?? '—'}。四项任一不合格 → 整单元 {unit.due_count} 份隔离。
        {recheck && ' 复核仅新增记录，不会删除或覆盖原检查意见；隔离件不会因复核合格而复活，须走返工。'}
      </div>
      <QcChecksEditor value={checks} onChange={setChecks} />
      <div className="field mt-16"><label>检查说明（必填，除非已上传照片）</label>
        <textarea className="input" value={note} onChange={(e) => setNote(e.target.value)}
          placeholder="记录抽检观察、缺陷位置与处置建议" /></div>
      <div className="field mt-12">
        <label>缺陷照片（可选，可多张）</label>
        <input type="file" accept="image/*" onChange={(e) => { const f = e.target.files?.[0]; if (f) void uploadPhoto(f) }} />
        {photoIds.length > 0 && <div className="small mt-8" style={{ color: 'var(--green)' }}>已上传 {photoIds.length} 张：{photoIds.join(', ')}</div>}
      </div>
      <div className="small muted mt-8">虚构合同抽检规则：两份试样不构成对全批无缺陷的统计证明。</div>
    </Modal>
  )
}

function DisposeModal({ unit, onClose, onDone, toast }: {
  unit: QcUnit
  onClose: () => void
  onDone: () => void
  toast: ReturnType<typeof useApp>['toast']
}) {
  const [action, setAction] = useState<'scrap' | 'repair'>('scrap')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    if (!note.trim()) { toast('warn', '请填写实物处置说明'); return }
    setBusy(true)
    try {
      await api.post(`/api/qc/units/${unit.id}/dispose`, { action, note })
      toast('success', action === 'scrap' ? '坏件已报废，实物状态闭合' : '返修已登记，实物状态闭合')
      onDone()
    } catch (e) {
      toast('error', '处置失败', e instanceof ApiError ? `${e.code} · ${e.message}` : String(e))
    } finally { setBusy(false) }
  }
  return (
    <Modal open onClose={onClose} title={`实物处置 · ${unit.unit_no}`}
      footer={<><button className="btn" onClick={onClose}>取消</button>
        <button className="btn btn-primary" disabled={busy} onClick={submit}>{busy ? '提交中…' : '确认处置'}</button></>}>
      <div className="flex gap-8 mb-12">
        <label className="btn" style={{ flex: 1, cursor: 'pointer' }}>
          <input type="radio" style={{ display: 'none' }} checked={action === 'scrap'} onChange={() => setAction('scrap')} />转报废
        </label>
        <label className="btn" style={{ flex: 1, cursor: 'pointer' }}>
          <input type="radio" style={{ display: 'none' }} checked={action === 'repair'} onChange={() => setAction('repair')} />经批准返修
        </label>
      </div>
      <div className="hint" style={{ marginBottom: 8 }}>返修须客服权限批准；报废可由质检员办理。处置后该单元实物状态闭合，不与返工新好件重复计可交。</div>
      <textarea className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="报废/返修说明与去向" />
    </Modal>
  )
}

function TracePanel({ onChanged }: { onChanged: () => void }) {
  const { toast } = useApp()
  const [rows, setRows] = useState<Array<QualityTrace & { order_no?: string }>>([])
  const [loading, setLoading] = useState(true)
  const [closeTarget, setCloseTarget] = useState<QualityTrace | null>(null)
  const [finding, setFinding] = useState('')
  const [closedNote, setClosedNote] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      // 质检员没有全订单接口，这里通过待办里的 trace_due 已覆盖；额外用本会话可见订单聚合
      const orders = await api.get<{ orders: Array<{ id: number; order_no: string }> }>('/api/orders')
      const all: Array<QualityTrace & { order_no?: string }> = []
      for (const o of orders.orders) {
        const d = await api.get<{ traces: QualityTrace[] }>(`/api/qc/orders/${o.id}/traces`)
        d.traces.forEach((t) => all.push({ ...t, order_no: o.order_no }))
      }
      setRows(all.sort((a, b) => b.id - a.id))
    } catch (e) {
      toast('error', '追查记录加载失败', e instanceof Error ? e.message : '')
    } finally { setLoading(false) }
  }, [toast])

  useEffect(() => { void load() }, [load])

  const submitClose = async () => {
    if (!closeTarget) return
    try {
      await api.post(`/api/qc/traces/${closeTarget.id}/close`, { finding, closed_note: closedNote })
      toast('success', '质量追查已闭合')
      setCloseTarget(null); setFinding(''); setClosedNote(''); await load(); onChanged()
    } catch (e) {
      toast('error', '闭合失败', e instanceof ApiError ? e.message : String(e))
    }
  }

  if (loading) return <Loading />
  if (rows.length === 0) return <div className="card"><Empty icon="🔎" title="暂无质量追查" hint="配送领走后复核发现问题会自动开立追查" /></div>
  return (
    <div className="card">
      <div className="table-wrap">
        <table className="data">
          <thead><tr><th>订单</th><th>原因</th><th>状态</th><th>开立时间</th><th></th></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.id}>
                <td className="small mono">{t.order_no ?? t.order_id}</td>
                <td className="small">{t.reason}</td>
                <td><StatusBadge status={t.status} map={{ open: { label: '待闭合', cls: 'badge-amber' }, closed: { label: '已闭合', cls: 'badge-gray' } }} /></td>
                <td className="small muted">{fmtDateTime(t.created_at)}</td>
                <td>{t.status === 'open' && <button className="btn btn-sm btn-primary" onClick={() => setCloseTarget(t)}>闭合</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Modal open={!!closeTarget} onClose={() => setCloseTarget(null)} title="闭合质量追查"
        footer={<><button className="btn" onClick={() => setCloseTarget(null)}>取消</button>
          <button className="btn btn-primary" onClick={submitClose}>确认闭合</button></>}>
        <div className="field"><label>核查结论</label>
          <textarea className="input" value={finding} onChange={(e) => setFinding(e.target.value)} /></div>
        <div className="field"><label>处置/备注</label>
          <textarea className="input" value={closedNote} onChange={(e) => setClosedNote(e.target.value)} /></div>
      </Modal>
    </div>
  )
}
