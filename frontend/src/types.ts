// 与后端序列化结构对齐的前端类型
export type Role = 'customer' | 'service' | 'prepress' | 'workshop' | 'qc' | 'delivery'

export interface User {
  id: number
  username: string
  display_name: string
  role: Role
  station?: string | null
}

export interface QuoteLine {
  name: string
  amount_fen: number
}

export interface Quote {
  id: number
  order_id: number
  kind: 'initial' | 'change'
  change_request_id?: number | null
  lines: QuoteLine[]
  amount_fen: number
  status: 'open' | 'accepted' | 'expired' | 'superseded'
  note: string
  valid_from: string
  valid_until: string
  created_at: string
  accepted_at?: string | null
  expired: boolean
}

export interface Spec {
  paper: string
  size_label: string
  size_mm: string
  sides: 'single' | 'double'
  quantity: number
  delivery_date: string
  notes?: string
}

export interface FrozenSpec extends Spec {
  title?: string
  quote_id?: number
  amount_fen?: number
  lines?: QuoteLine[]
  accepted_at?: string
  spec_version?: number
  change_request_id?: number
  change_reason?: string
}

export interface ChangeRequest {
  id: number
  order_id: number
  customer_id: number
  reason: string
  new_spec: Spec
  status: 'requested' | 'quoted' | 'accepted' | 'rejected' | 'withdrawn'
  quote_id?: number | null
  quote?: Quote | null
  response_note: string
  created_at: string
  handled_at?: string | null
}

export interface CancelRequest {
  id: number
  order_id: number
  customer_id: number
  reason: string
  status: 'requested' | 'approved' | 'rejected'
  decision_note: string
  handled_by?: number | null
  created_at: string
  handled_at?: string | null
}

export interface FileInfo {
  id: number
  order_id: number
  proof_version_id?: number | null
  original_name: string
  mime: string
  size_bytes: number
  sha256: string
  kind: 'proof' | 'preview' | 'attachment'
  created_at: string
  content_url: string
  preview_url: string
  download_url: string
}

export interface ReviewTask {
  id: number
  proof_version_id: number
  track: 'internal' | 'customer'
  status: 'pending' | 'approved' | 'rejected' | 'withdrawn'
  valid: boolean
  requested_at?: string | null
  viewed_at?: string | null
  acted_at?: string | null
  actor_id?: number | null
  actor_name?: string | null
  note: string
  created_at: string
  awaiting_customer_send: boolean
}

export interface IntegrityReport {
  ok: boolean
  problems: Array<{ file_id: number; name: string; reason: string; expected_sha256?: string; actual_sha256?: string }>
  checked: Array<{ file_id: number; name: string; ok: boolean }>
}

export interface Permit {
  id: number
  permit_no: string
  order_id: number
  proof_version_id: number
  spec_version: number
  spec_hash: string
  status: 'issued' | 'claimed' | 'stopped' | 'revoked'
  issued_at: string
  claimed_at?: string | null
  claimed_by_id?: number | null
  claimed_by_name?: string | null
  station?: string | null
  started_at?: string | null
  work_order_id?: number | null
}

export interface WorkOrder {
  id: number
  wo_no: string
  permit_id: number
  order_id: number
  proof_version_id: number
  claimed_by_id?: number | null
  operator_name: string
  station: string
  claimed_at: string
  started_at: string
  status: 'active' | 'stopped' | 'completed'
  stopped_at?: string | null
  stop_reason: string
  completed_at?: string | null
  order_no?: string
  title?: string
  paper?: string
  size_label?: string
  size_mm?: string
  sides?: string
  quantity?: number
  delivery_date?: string
  permit_no?: string
  version_no?: number
  proof?: Proof | null
}

export interface ManifestEntry {
  file_id: number
  filename?: string
  name?: string
  mime: string
  size_bytes: number
  sha256: string
}

export interface Proof {
  id: number
  proof_uuid: string
  order_id: number
  spec_version: number
  version_no: number
  file_id: number
  preview_file_id: number
  content_sha256: string
  note: string
  created_at: string
  is_current: boolean
  superseded_by_id?: number | null
  main_file: FileInfo | null
  preview_file: FileInfo | null
  manifest: ManifestEntry[]
  attachments: FileInfo[]
  tasks: { internal: ReviewTask | null; customer: ReviewTask | null }
  permit: Permit | null
  integrity?: IntegrityReport
  permit_issued?: boolean
}

export type OrderStatus =
  | 'pending_quote' | 'quoted' | 'frozen' | 'in_review'
  | 'permitted' | 'claimed' | 'completed' | 'cancelled'

export interface OrderSummary {
  id: number
  order_no: string
  customer_id: number
  customer?: User
  title: string
  paper: string
  size_label: string
  size_mm: string
  sides: 'single' | 'double'
  quantity: number
  delivery_date: string
  notes: string
  status: OrderStatus
  spec_version: number
  frozen_spec?: FrozenSpec | null
  accepted_quote_id?: number | null
  created_at: string
  updated_at: string
  cancelled_at?: string | null
  cancel_reason?: string | null
  latest_quote?: Quote | null
  latest_proof_id?: number | null
  latest_permit?: Permit | null
  latest_work_order?: WorkOrder | null
}

export interface OrderDetail extends OrderSummary {
  quotes: Quote[]
  change_requests: ChangeRequest[]
  cancel_requests: CancelRequest[]
  proofs: Proof[]
  permits: Permit[]
  work_orders: WorkOrder[]
}

export interface TimelineEvent {
  id: number
  order_id?: number | null
  actor_id?: number | null
  actor_name?: string | null
  actor_role?: Role | null
  action: string
  detail: Record<string, unknown>
  created_at: string
}

export interface Todo {
  kind: string
  title: string
  order_id: number
  order_no: string
  ref_id?: number | null
  ref_type: string
  detail?: string
  created_at?: string | null
}

export interface ClaimablePermit extends Permit {
  order: {
    order_no: string
    title: string
    customer_id: number
    paper: string
    size_label: string
    size_mm: string
    sides: string
    quantity: number
    delivery_date: string
    order_status: OrderStatus
  }
  proof: Proof | null
}

export interface ApiErrorBody {
  error: { code: string; message: string; [k: string]: unknown }
}

// ---- 质检 / 返工 / 配送 ----

export type QcUnitStatus =
  | 'waiting' | 'inspecting' | 'passed' | 'quarantined'
  | 'rework_planned' | 'rework_done' | 'closed'

export interface QcChecks {
  check_content: boolean
  check_paper: boolean
  check_duplex: boolean
  check_soil: boolean
}

export interface QcInspection {
  id: number
  unit_id: number
  order_id: number
  inspector_id: number
  inspector_name: string
  is_recheck: boolean
  recheck_of_id?: number | null
  check_content: boolean
  check_paper: boolean
  check_duplex: boolean
  check_soil: boolean
  verdict: 'passed' | 'failed'
  fail_fields: string[]
  note: string
  created_at: string
  evidences?: QcEvidence[]
}

export interface QcEvidence {
  id: number
  inspection_id: number
  unit_id: number
  file_id?: number | null
  photo_url?: string | null
  note: string
  created_at: string
}

export interface QcUnit {
  id: number
  unit_no: string
  work_order_id: number
  wo_no?: string | null
  order_id: number
  order_no?: string
  title?: string
  order_title?: string
  proof_version_id: number
  paper_batch: string
  seq_index: number
  seq_from: number
  seq_to: number
  due_count: number
  sample_count: number
  rework_of_unit_id?: number | null
  is_rework_unit: boolean
  status: QcUnitStatus
  released_qty: number
  due_produced: number
  due_remaining: number
  samples_have: number
  samples_missing: number
  picked_qty: number
  pickable_qty: number
  producer_name?: string | null
  operator_name?: string | null
  producer_id?: number | null
  ready_for_qc: boolean
  latest_inspection?: QcInspection | null
  created_at: string
  updated_at: string
  order_qty?: number
  delivery_date?: string
}

export type ReworkStatus =
  | 'requested' | 'approved' | 'rejected' | 'claimed' | 'done' | 'cancelled'

export interface ReworkOrder {
  id: number
  rework_no: string
  order_id: number
  source_unit_id: number
  source_unit_no?: string | null
  source_due_count?: number | null
  work_order_id: number
  reason: string
  redo_qty: number
  cost_bearer: 'workshop' | 'customer' | 'factory'
  status: ReworkStatus
  requested_by_id?: number | null
  requested_at: string
  decided_by_id?: number | null
  decided_at?: string | null
  decision_note: string
  new_permit_id?: number | null
  new_work_order_id?: number | null
  new_unit_id?: number | null
  completed_at?: string | null
}

export interface QualitySummary {
  order_id: number
  order_no: string
  ordered_qty: number
  due_produced: number
  not_started_qty: number
  sample_used: number
  waiting_inspection_qty: number
  quarantined_qty: number
  scrapped_qty: number
  repaired_qty: number
  released_qty: number
  delivered_qty: number
  open_delivery_gap: number
  open_rework_count: number
  open_trace_count: number
  released_within_order: boolean
  delivered_within_released: boolean
  fully_delivered: boolean
  unit_strategy: string
  unit_size: number
  samples_per_unit: number
  units: QcUnit[]
}

export interface QualityBoardRow {
  order_id: number
  order_no: string
  title: string
  delivery_date: string
  status: OrderStatus
  ordered_qty: number
  not_started_qty: number
  released_qty: number
  delivered_qty: number
  quarantined_qty: number
  waiting_inspection_qty: number
  open_delivery_gap: number
  open_rework_count: number
  fully_delivered: boolean
}

export interface QualityTrace {
  id: number
  order_id: number
  unit_id?: number | null
  raised_by_id?: number | null
  reason: string
  finding: string
  status: 'open' | 'closed'
  closed_note: string
  created_at: string
  closed_at?: string | null
}

export const DEMO_ACCOUNTS: Array<{ username: string; password: string; name: string; role: Role; station?: string; color: string }> = [
  { username: 'customer', password: 'demo1234', name: '王晓明', role: 'customer', color: '#2563eb' },
  { username: 'customer2', password: 'demo1234', name: '李婉', role: 'customer', color: '#0ea5e9' },
  { username: 'service', password: 'demo1234', name: '林客服', role: 'service', color: '#7c3aed' },
  { username: 'prepress', password: 'demo1234', name: '陈印前', role: 'prepress', color: '#0d9488' },
  { username: 'workshop', password: 'demo1234', name: '赵机长', role: 'workshop', station: 'WS-01', color: '#d97706' },
  { username: 'workshop2', password: 'demo1234', name: '孙岗', role: 'workshop', station: 'WS-02', color: '#dc2626' },
  { username: 'qc', password: 'demo1234', name: '周质检', role: 'qc', station: 'QC-01', color: '#0891b2' },
  { username: 'qc2', password: 'demo1234', name: '吴复核', role: 'qc', station: 'QC-02', color: '#0e7490' },
  { username: 'delivery', password: 'demo1234', name: '郑配送', role: 'delivery', station: 'DLV-01', color: '#65a30d' },
]

export const ROLE_LABEL: Record<Role, string> = {
  customer: '客户',
  service: '客服',
  prepress: '印前',
  workshop: '车间',
  qc: '质检员',
  delivery: '配送员',
}

export const ORDER_STATUS_META: Record<OrderStatus, { label: string; cls: string }> = {
  pending_quote: { label: '待报价', cls: 'badge-amber' },
  quoted: { label: '已报价待接受', cls: 'badge-blue' },
  frozen: { label: '规格已冻结', cls: 'badge-dark' },
  in_review: { label: '校样审批中', cls: 'badge-violet' },
  permitted: { label: '许可已发·待领取', cls: 'badge-green' },
  claimed: { label: '车间已开工', cls: 'badge-blue' },
  completed: { label: '已完工', cls: 'badge-gray' },
  cancelled: { label: '已取消', cls: 'badge-red' },
}

export const TASK_STATUS_META: Record<string, { label: string; cls: string }> = {
  pending: { label: '待办理', cls: 'badge-amber' },
  approved: { label: '已批准', cls: 'badge-green' },
  rejected: { label: '已退改', cls: 'badge-red' },
  withdrawn: { label: '请求已撤回', cls: 'badge-gray' },
}

export const PERMIT_STATUS_META: Record<string, { label: string; cls: string }> = {
  issued: { label: '待领取', cls: 'badge-green' },
  claimed: { label: '已领取开工', cls: 'badge-blue' },
  stopped: { label: '已停工', cls: 'badge-amber' },
  revoked: { label: '已撤销', cls: 'badge-red' },
}

export const WO_STATUS_META: Record<string, { label: string; cls: string }> = {
  active: { label: '生产中', cls: 'badge-blue' },
  stopped: { label: '已停工', cls: 'badge-amber' },
  completed: { label: '已完工', cls: 'badge-green' },
}

export const QC_UNIT_STATUS_META: Record<string, { label: string; cls: string }> = {
  waiting: { label: '待检', cls: 'badge-amber' },
  inspecting: { label: '检验中', cls: 'badge-blue' },
  passed: { label: '已放行', cls: 'badge-green' },
  quarantined: { label: '隔离', cls: 'badge-red' },
  rework_planned: { label: '已转返工', cls: 'badge-violet' },
  rework_done: { label: '返工完成', cls: 'badge-green' },
  closed: { label: '实物已闭合', cls: 'badge-gray' },
}

export const REWORK_STATUS_META: Record<string, { label: string; cls: string }> = {
  requested: { label: '待客服审批', cls: 'badge-amber' },
  approved: { label: '已批准待领取', cls: 'badge-blue' },
  rejected: { label: '已驳回', cls: 'badge-red' },
  claimed: { label: '返工生产中', cls: 'badge-violet' },
  done: { label: '返工完成抵缺口', cls: 'badge-green' },
  cancelled: { label: '已取消', cls: 'badge-gray' },
}

export const QC_CHECK_FIELDS: Array<{ key: keyof QcChecks; label: string }> = [
  { key: 'check_content', label: '内容与签样一致' },
  { key: 'check_paper', label: '纸张' },
  { key: 'check_duplex', label: '双面方向' },
  { key: 'check_soil', label: '污损' },
]

export const COST_BEARER_META: Record<string, string> = {
  workshop: '车间承担',
  customer: '客户承担',
  factory: '厂方承担',
}

export function fenToYuan(fen: number | undefined | null): string {
  if (fen == null) return '0.00'
  return (fen / 100).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

export function yuanToFen(yuan: string | number): number {
  const n = typeof yuan === 'number' ? yuan : parseFloat(yuan)
  if (Number.isNaN(n)) return 0
  return Math.round(n * 100)
}

export function fmtDateTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (x: number) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtDate(iso?: string | null): string {
  if (!iso) return '—'
  return iso.slice(0, 10)
}

export function timeAgo(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso).getTime()
  if (Number.isNaN(d)) return iso
  const diff = Date.now() - d
  const m = Math.floor(diff / 60000)
  if (m < 1) return '刚刚'
  if (m < 60) return `${m} 分钟前`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h} 小时前`
  return `${Math.floor(h / 24)} 天前`
}

export function fileUrlWithToken(url: string, token: string): string {
  const sep = url.includes('?') ? '&' : '?'
  return `${url}${sep}access_token=${encodeURIComponent(token)}`
}
