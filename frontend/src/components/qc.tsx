import React, { useState } from 'react'
import {
  type QcChecks, type QcUnit, type QualitySummary,
  QC_CHECK_FIELDS, QC_UNIT_STATUS_META,
} from '../types'
import { Badge, Empty, StatusBadge } from './ui'

export function QcChecksEditor({ value, onChange, disabled }: {
  value: QcChecks
  onChange: (v: QcChecks) => void
  disabled?: boolean
}) {
  return (
    <div className="check-grid">
      {QC_CHECK_FIELDS.map((f) => (
        <label key={f.key} className={`check-pill ${value[f.key] ? 'ok' : 'bad'}`}>
          <input
            type="checkbox"
            disabled={disabled}
            checked={value[f.key]}
            onChange={(e) => onChange({ ...value, [f.key]: e.target.checked })}
          />
          <span>{f.label}</span>
          <b>{value[f.key] ? '合格' : '不合格'}</b>
        </label>
      ))}
    </div>
  )
}

export function allOkChecks(): QcChecks {
  return { check_content: true, check_paper: true, check_duplex: true, check_soil: true }
}

export function UnitStatusBadge({ status }: { status: string }) {
  return <StatusBadge status={status} map={QC_UNIT_STATUS_META} />
}

export function QcUnitTable({ units, extra }: {
  units: QcUnit[]
  extra?: (u: QcUnit) => React.ReactNode
}) {
  if (units.length === 0) return <div className="card"><Empty icon="🧱" title="暂无质检单元" hint="车间领取生产许可开工后，系统按固定策略生成单元" /></div>
  return (
    <div className="card">
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>单元</th><th>订单/工单</th><th>连续应交份</th><th>试样</th><th>纸批/校样</th>
              <th>状态</th><th>放行/已领</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {units.map((u) => (
              <tr key={u.id}>
                <td className="mono small">
                  <b>{u.unit_no}</b>
                  {u.is_rework_unit && <div className="mt-4"><Badge meta={{ label: '返工补产', cls: 'badge-violet' }} /></div>}
                </td>
                <td className="small">
                  <b>{u.order_no ?? `ORD-${u.order_id}`}</b>
                  <div className="muted">{u.wo_no} · 生产 {u.producer_name ?? u.operator_name ?? '—'}</div>
                </td>
                <td className="small num">
                  序号 {u.seq_from}-{u.seq_to}
                  <div className="muted">{u.due_count} 份 · 已产 {u.due_produced}</div>
                </td>
                <td className="small num">
                  {u.samples_have}/{u.sample_count}
                  {u.samples_missing > 0 && <div className="badge badge-amber" style={{ marginTop: 4 }}>缺 {u.samples_missing}</div>}
                </td>
                <td className="small muted">{u.paper_batch}<br />校样 #{u.proof_version_id}</td>
                <td><UnitStatusBadge status={u.status} />
                  {u.latest_inspection && u.latest_inspection.fail_fields.length > 0 && (
                    <div className="small" style={{ color: 'var(--red)', marginTop: 4 }}>
                      {u.latest_inspection.fail_fields.join('、')}
                    </div>
                  )}
                </td>
                <td className="small num">{u.released_qty} / {u.picked_qty}</td>
                <td>{extra?.(u)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export function SummaryCards({ s }: { s: QualitySummary }) {
  const items: Array<{ label: string; value: number; color?: string; sub: string }> = [
    { label: '客户订购', value: s.ordered_qty, sub: '应交份基准' },
    { label: '未投产', value: s.not_started_qty, sub: '尚未印出的应交份' },
    { label: '试样耗用', value: s.sample_used, color: 'var(--violet)', sub: '独立计数·不占订购' },
    { label: '待检占用', value: s.waiting_inspection_qty, color: 'var(--amber)', sub: '已产·待检区未放行' },
    { label: '隔离', value: s.quarantined_qty, color: 'var(--red)', sub: '整单元不合格' },
    { label: '已报废', value: s.scrapped_qty, sub: '坏件实物闭合' },
    { label: '已放行', value: s.released_qty, color: 'var(--green)', sub: '配送可领上限' },
    { label: '已实际交出', value: s.delivered_qty, color: 'var(--primary)', sub: '配送已领走' },
    { label: '待交缺口', value: s.open_delivery_gap, sub: '订购-已放行' },
  ]
  return (
    <div className="stat-grid">
      {items.map((it) => (
        <div key={it.label} className="card stat-card">
          <div className="label">{it.label}</div>
          <div className="value" style={{ color: it.color }}>{it.value}</div>
          <div className="sub">{it.sub}</div>
        </div>
      ))}
    </div>
  )
}

export function useChecksForm(initial?: QcChecks) {
  return useState<QcChecks>(initial ?? allOkChecks())
}
