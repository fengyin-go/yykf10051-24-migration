import { request } from './client'

export type MigrationPhase =
  | 'idle'
  | 'in_progress'
  | 'cut_over'
  | 'rolled_back'
  | 'remigrated'

export type StakeMapping = {
  segment_id: number
  endpoint: string
  input_text: string
  status: 'confirmed' | 'pending_verification'
  format_version: string
  meter: number | null
  kilometer: number | null
  offset: number | null
  canonical_text: string | null
  reason: string
  batch_no: number | null
  updated_at: string
}

export type JournalEntry = {
  journal_id: number
  batch_no: number | null
  action: string
  phase_from: string | null
  phase_to: string | null
  summary: Record<string, unknown>
  created_at: string
}

export type Receipt = {
  receipt_id: number
  module: string
  entry_id: number
  business_no: string
  action: string
  status: string
  payload: Record<string, unknown>
  phase: string
  created_at: string
}

export type VerifyReport = {
  phase: string
  mapping_total: number
  merged_same_meter: { meter: number; input_texts: string[] }[]
  pending_labels: { segment_id: number; endpoint: string; input_text: string }[]
  zero_masquerade: unknown[]
  inconsistent_meters: unknown[]
  confirmed_grade_counts: Record<string, number>
  in_flight_grade_counts: Record<string, number>
  duplicate_active_grades: unknown[]
  withdrawn_grade_counts: Record<string, number>
  orphan_grades: unknown[]
  missing_originals: unknown[]
  receipt_total: number
  ok: boolean
}

export type GradeRangeItem = {
  评级编号: string
  路段编号: string
  评定等级: string
  status: string
  原始路段编号: string
  原始起点标签: string
  原始终点标签: string
  起点米值: number
  终点米值: number
  起点规范桩号: string
  终点规范桩号: string
}

async function call(path: string, options?: RequestInit): Promise<Record<string, unknown>> {
  const response = await request(path, options)
  if (!response.ok) throw new Error('迁移接口调用失败')
  return await response.json()
}

export async function getPhase(): Promise<{ phase: MigrationPhase; updated_at: string }> {
  return (await call('/api/migration/phase')) as { phase: MigrationPhase; updated_at: string }
}

export async function runBatch(batchSize: number): Promise<Record<string, unknown>> {
  return call('/api/migration/batches', {
    method: 'POST',
    body: JSON.stringify({ batch_size: batchSize }),
  })
}

export async function getMappings(): Promise<StakeMapping[]> {
  const data = await call('/api/migration/mappings')
  return (data.items as StakeMapping[]) ?? []
}

export async function getJournal(): Promise<JournalEntry[]> {
  const data = await call('/api/migration/journal')
  return (data.items as JournalEntry[]) ?? []
}

export async function runCutover(): Promise<Record<string, unknown>> {
  return call('/api/migration/cutover', { method: 'POST' })
}

export async function runRollback(): Promise<Record<string, unknown>> {
  return call('/api/migration/rollback', { method: 'POST' })
}

export async function runRemigrate(batchSize: number): Promise<Record<string, unknown>> {
  return call('/api/migration/remigrate', {
    method: 'POST',
    body: JSON.stringify({ batch_size: batchSize }),
  })
}

export async function runVerify(): Promise<VerifyReport> {
  return (await call('/api/migration/verify')) as VerifyReport
}

export async function getReceipts(module = '', businessNo = ''): Promise<Receipt[]> {
  const params = new URLSearchParams()
  if (module) params.set('module', module)
  if (businessNo) params.set('business_no', businessNo)
  const data = await call(`/api/migration/receipts?${params.toString()}`)
  return (data.items as Receipt[]) ?? []
}

export async function getGradeRange(
  startMeter: number,
  endMeter: number,
): Promise<{
  items: GradeRangeItem[]
  pending_excluded: Record<string, unknown>[]
  withdrawn_excluded: Record<string, unknown>[]
}> {
  const params = new URLSearchParams({
    start_meter: String(startMeter),
    end_meter: String(endMeter),
  })
  const data = await call(`/api/migration/grade-range?${params.toString()}`)
  return {
    items: (data.items as GradeRangeItem[]) ?? [],
    pending_excluded: (data.pending_excluded as Record<string, unknown>[]) ?? [],
    withdrawn_excluded: (data.withdrawn_excluded as Record<string, unknown>[]) ?? [],
  }
}
