<template>
  <section class="page migration-console" data-module="migration">
    <header class="page-head">
      <div>
        <h2>桩号格式迁移控制台</h2>
        <p class="page-desc">
          第 1 版自由文本桩号分批迁移到第 2 版按米位置；临牌待核不伪装 0 米，
          原桩号、原路段编号与评级引用全程留档，支持切换、回滚与幂等重迁移。
        </p>
      </div>
      <div class="page-actions">
        <span class="phase-badge" data-testid="phase-badge">当前阶段：{{ phaseLabel }}</span>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">映射桩号端</span>
        <strong class="stat-value">{{ report?.mapping_total ?? mappings.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待核临牌</span>
        <strong class="stat-value" data-testid="pending-count">{{ report?.pending_labels.length ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">同米值归并组</span>
        <strong class="stat-value">{{ report?.merged_same_meter.length ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">确认回执</span>
        <strong class="stat-value">{{ report?.receipt_total ?? 0 }}</strong>
      </article>
    </div>

    <div class="migration-panel">
      <h3>分批迁移与上线控制</h3>
      <form class="filter-bar" @submit.prevent="refreshAll">
        <label class="filter-item">
          <span>批次大小</span>
          <input v-model.number="batchSize" data-testid="batch-size" type="number" min="1" max="1000" />
        </label>
        <button class="btn primary" data-testid="run-batch" type="button" @click="onRunBatch">
          执行下一批迁移
        </button>
        <button class="btn" data-testid="cutover" type="button" @click="onCutover">切换到第 2 版</button>
        <button class="btn ghost" data-testid="rollback" type="button" @click="onRollback">回滚旧部署</button>
        <button class="btn" data-testid="remigrate" type="button" @click="onRemigrate">重新迁移</button>
        <button class="btn ghost" data-testid="verify" type="button" @click="onVerify">核对报告</button>
      </form>
      <p v-if="message" class="migration-message" data-testid="migration-message">{{ message }}</p>
    </div>

    <div v-if="report" class="migration-panel" data-testid="verify-panel">
      <h3>核对报告 <span :class="report.ok ? 'tag-ok' : 'tag-bad'">{{ report.ok ? '通过' : '存在问题' }}</span></h3>
      <ul class="verify-list">
        <li>伪装 0 米的待核记录：{{ report.zero_masquerade.length }}</li>
        <li>米值不一致记录：{{ report.inconsistent_meters.length }}</li>
        <li>重复有效评级：{{ report.duplicate_active_grades.length }}</li>
        <li>缺失原文留档：{{ report.missing_originals.length }}</li>
        <li>孤立评级：{{ report.orphan_grades.length }}</li>
      </ul>
      <template v-if="report.merged_same_meter.length">
        <h4>同米值不同输入（已归并，原文分别保留）</h4>
        <table class="data-table">
          <thead><tr><th>米值</th><th>原始输入</th><th>规范桩号</th></tr></thead>
          <tbody>
            <tr v-for="item in report.merged_same_meter" :key="item.meter">
              <td>{{ item.meter }}</td>
              <td>{{ item.input_texts.join(' / ') }}</td>
              <td>{{ canonical(item.meter) }}</td>
            </tr>
          </tbody>
        </table>
      </template>
      <template v-if="report.pending_labels.length">
        <h4>待核临牌（米值为空，等待人工核查）</h4>
        <table class="data-table">
          <thead><tr><th>路段 id</th><th>桩号端</th><th>原标签</th></tr></thead>
          <tbody>
            <tr v-for="item in report.pending_labels" :key="`${item.segment_id}-${item.endpoint}`">
              <td>{{ item.segment_id }}</td>
              <td>{{ item.endpoint }}</td>
              <td>{{ item.input_text }}</td>
            </tr>
          </tbody>
        </table>
      </template>
    </div>

    <div class="migration-panel">
      <h3>桩号对照记录（评级员核实新版范围依据）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="mapping-table">
          <thead>
            <tr>
              <th>路段 id</th><th>桩号端</th><th>原始输入</th><th>判定</th>
              <th>规范桩号</th><th>米值</th><th>批次</th><th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="m in mappings" :key="`${m.segment_id}-${m.endpoint}`" :data-status="m.status">
              <td>{{ m.segment_id }}</td>
              <td>{{ m.endpoint }}</td>
              <td>{{ m.input_text }}</td>
              <td>{{ m.status === 'confirmed' ? '已核定' : '待核' }}</td>
              <td>{{ m.canonical_text ?? '—' }}</td>
              <td>{{ m.meter ?? '待核（非 0）' }}</td>
              <td>{{ m.batch_no ?? '—' }}</td>
              <td>{{ m.reason }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="migration-panel">
      <h3>已核定米值范围筛选评级</h3>
      <form class="filter-bar" @submit.prevent="onRangeQuery">
        <label class="filter-item">
          <span>起点米值</span>
          <input v-model.number="rangeStart" data-testid="range-start" type="number" min="0" />
        </label>
        <label class="filter-item">
          <span>终点米值</span>
          <input v-model.number="rangeEnd" data-testid="range-end" type="number" min="0" />
        </label>
        <button class="btn primary" data-testid="range-query" type="submit">筛选评级范围</button>
      </form>
      <div v-if="rangeResult" class="table-scroll">
        <table class="data-table" data-testid="range-table">
          <thead>
            <tr><th>评级编号</th><th>路段编号</th><th>等级</th><th>状态</th><th>米值范围</th><th>原桩号标签</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in rangeResult.items" :key="item.评级编号">
              <td>{{ item.评级编号 }}</td>
              <td>{{ item.路段编号 }}</td>
              <td>{{ item.评定等级 }}</td>
              <td>{{ item.status }}</td>
              <td>{{ item.起点米值 }} ~ {{ item.终点米值 }}（{{ item.起点规范桩号 }} ~ {{ item.终点规范桩号 }}）</td>
              <td>{{ item.原始起点标签 }} ~ {{ item.原始终点标签 }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="rangeResult.pending_excluded.length" class="migration-message">
          以下临牌评级无米值、未参与筛选，可按原编号回查：
          <span v-for="ex in rangeResult.pending_excluded" :key="String(ex.评级编号)" class="legend-item">
            {{ ex.评级编号 }}（{{ ex.原始起点标签 ?? '路段缺失' }}）
          </span>
        </p>
        <p v-if="rangeResult.withdrawn_excluded.length" class="migration-message">
          以下已撤回评级不进入新版运营范围，仍可在路况评级清单按编号回查：
          <span v-for="ex in rangeResult.withdrawn_excluded" :key="String(ex.评级编号)" class="legend-item">
            {{ ex.评级编号 }}
          </span>
        </p>
      </div>
    </div>

    <div class="migration-panel">
      <h3>确认回执（回滚后仍可查证）</h3>
      <form class="filter-bar" @submit.prevent="onLoadReceipts">
        <label class="filter-item">
          <span>模块</span>
          <input v-model="receiptModule" data-testid="receipt-module" placeholder="grade / segment" />
        </label>
        <label class="filter-item">
          <span>业务编号</span>
          <input v-model="receiptBusinessNo" data-testid="receipt-business-no" placeholder="如 SEGM-0001" />
        </label>
        <button class="btn" data-testid="receipt-query" type="submit">查询回执</button>
      </form>
      <div class="table-scroll">
        <table class="data-table" data-testid="receipt-table">
          <thead>
            <tr><th>回执 id</th><th>模块</th><th>业务编号</th><th>动作</th><th>状态</th><th>阶段</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="r in receipts" :key="r.receipt_id">
              <td>{{ r.receipt_id }}</td>
              <td>{{ r.module }}</td>
              <td>{{ r.business_no }}</td>
              <td>{{ r.action }}</td>
              <td>{{ r.status }}</td>
              <td>{{ r.phase }}</td>
              <td>{{ r.created_at }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="migration-panel">
      <h3>迁移日志</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="journal-table">
          <thead>
            <tr><th>批次</th><th>动作</th><th>阶段变化</th><th>摘要</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="j in journal" :key="j.journal_id">
              <td>{{ j.batch_no ?? '—' }}</td>
              <td>{{ j.action }}</td>
              <td>{{ j.phase_from ?? '—' }} → {{ j.phase_to ?? '—' }}</td>
              <td>{{ JSON.stringify(j.summary) }}</td>
              <td>{{ j.created_at }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  getGradeRange,
  getJournal,
  getMappings,
  getPhase,
  getReceipts,
  runBatch,
  runCutover,
  runRemigrate,
  runRollback,
  runVerify,
  type GradeRangeItem,
  type JournalEntry,
  type MigrationPhase,
  type Receipt,
  type StakeMapping,
  type VerifyReport,
} from '@/api/migration-service'

const PHASE_LABELS: Record<MigrationPhase, string> = {
  idle: '未开始',
  in_progress: '分批迁移中',
  cut_over: '已切换第 2 版',
  rolled_back: '已回滚旧部署',
  remigrated: '已重新迁移',
}

const phase = ref<MigrationPhase>('idle')
const phaseLabel = computed(() => PHASE_LABELS[phase.value] ?? phase.value)
const batchSize = ref(2)
const mappings = ref<StakeMapping[]>([])
const journal = ref<JournalEntry[]>([])
const receipts = ref<Receipt[]>([])
const report = ref<VerifyReport | null>(null)
const message = ref('')
const rangeStart = ref(9000)
const rangeEnd = ref(9300)
const rangeResult = ref<{
  items: GradeRangeItem[]
  pending_excluded: Record<string, unknown>[]
  withdrawn_excluded: Record<string, unknown>[]
} | null>(null)
const receiptModule = ref('grade')
const receiptBusinessNo = ref('')

function canonical(meter: number): string {
  const kilometer = Math.floor(meter / 1000)
  const offset = String(meter % 1000).padStart(3, '0')
  return `K${kilometer}+${offset}`
}

async function refreshAll() {
  const phaseData = await getPhase()
  phase.value = phaseData.phase
  mappings.value = await getMappings()
  journal.value = await getJournal()
  receipts.value = await getReceipts()
  report.value = await runVerify()
}

async function guard(action: () => Promise<Record<string, unknown>>) {
  message.value = ''
  try {
    const result = await action()
    message.value = String(result.message ?? '操作完成')
    await refreshAll()
  } catch (error) {
    message.value = error instanceof Error ? error.message : '操作失败'
  }
}

function onRunBatch() {
  void guard(() => runBatch(batchSize.value))
}
function onCutover() {
  void guard(() => runCutover())
}
function onRollback() {
  void guard(() => runRollback())
}
function onRemigrate() {
  void guard(() => runRemigrate(batchSize.value))
}
function onVerify() {
  void guard(async () => ({ message: '核对报告已刷新', ...(await runVerify()) }))
}
async function onRangeQuery() {
  message.value = ''
  try {
    rangeResult.value = await getGradeRange(rangeStart.value, rangeEnd.value)
  } catch (error) {
    message.value = error instanceof Error ? error.message : '范围筛选失败'
  }
}
async function onLoadReceipts() {
  receipts.value = await getReceipts(receiptModule.value.trim(), receiptBusinessNo.value.trim())
}

onMounted(refreshAll)
</script>
