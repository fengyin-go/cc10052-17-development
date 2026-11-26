<template>
  <section class="dist-panel" data-testid="report-dist-controlled-panel">
    <div class="panel-head">
      <div>
        <h3>逐人确认、真实签收与待发副本核对</h3>
        <p>副本固化报告版次、实际章节、指标章节和授权依据；撤回授权只影响新派送单，撤回前已领取的待发副本仍可查实际交付章节和依据。</p>
      </div>
      <div class="head-actions">
        <button class="btn ghost" data-testid="dist-seed-demo" type="button" @click="seedDemo">载入甲/乙验收场景</button>
        <button class="btn" data-testid="refresh-copies" type="button" @click="loadAll">刷新</button>
      </div>
    </div>

    <div class="grant-box">
      <h4>章节授权</h4>
      <form class="grant-form" @submit.prevent="addGrant">
        <input v-model="grant.principal" data-testid="grant-principal" placeholder="接收方，如乙" />
        <input v-model="grant.experiment_code" data-testid="grant-experiment" placeholder="实验编码，如EXP-A" />
        <input v-model="grant.scope" data-testid="grant-scope" placeholder="范围：public / metric / attribution:detail" />
        <input v-model="grant.basis" data-testid="grant-basis" placeholder="授权依据" />
        <button class="btn primary" data-testid="submit-grant" type="submit">登记授权</button>
      </form>
      <div class="grant-list" data-testid="grant-list">
        <article v-for="item in grants" :key="String(item.grant_id)" class="grant-item" :data-testid="`grant-${item.grant_id}`">
          <div>
            <strong>{{ item.principal }}</strong>
            <span>{{ item.experiment_code }} · {{ item.scope }}</span>
            <em>{{ item.grant_id }} · {{ item.status }}<template v-if="item.revoked_at"> · {{ item.revoked_at }}</template></em>
          </div>
          <button
            class="link danger"
            type="button"
            :data-testid="`revoke-${item.grant_id}`"
            :disabled="item.status === '已撤回'"
            @click="revoke(item)"
          >
            撤回
          </button>
        </article>
      </div>
    </div>

    <div class="verify-box" data-testid="receipt-verifier">
      <h4>按报告版次 + 章节授权查回真实签收</h4>
      <div class="verify-form">
        <input v-model="verify.report_code" data-testid="verify-report" placeholder="报告编码 RPT-A" />
        <input v-model="verify.version" data-testid="verify-version" placeholder="版次 1" />
        <input v-model="verify.receiver" data-testid="verify-receiver" placeholder="接收方 乙" />
        <input v-model="verify.chapters" data-testid="verify-chapters" placeholder="章节key，逗号分隔" />
        <button class="btn primary" data-testid="verify-submit" type="button" @click="verifyReceipt">核对签收</button>
      </div>
      <pre v-if="verifyResult" class="json-box" data-testid="verify-result">{{ JSON.stringify(verifyResult, null, 2) }}</pre>
    </div>

    <p v-if="message" class="ok-text" data-testid="dist-message">{{ message }}</p>
    <p v-if="error" class="error-text" data-testid="dist-error">{{ error }}</p>

    <div class="copy-list" data-testid="controlled-copy-list">
      <article v-for="copy in copies" :key="String(copy.id)" class="copy-card" :data-testid="`copy-row-${copy.id}`">
        <header class="copy-head">
          <div>
            <strong :data-testid="`copy-id-${copy.id}`">{{ copy.copy_id || `记录${copy.id}` }}</strong>
            <span>{{ copy.报告编码 }} · 版次 {{ copy.report_version ?? copy.报告版次 }} · {{ copy.实验编码 }}</span>
            <span>接收方：<b :data-testid="`copy-receiver-${copy.id}`">{{ copy.接收方 }}</b></span>
            <span class="status-pill" :data-testid="`copy-status-${copy.id}`">{{ copy.status }}</span>
            <span v-if="copy.conflict_status" class="tag denied-tag" :data-testid="`copy-conflict-${copy.id}`">{{ copy.conflict_status }}</span>
          </div>
          <div class="copy-actions">
            <button class="link" type="button" :data-testid="`claim-${copy.id}`" @click="act(copy.id, 'claim')">领取</button>
            <button class="link" type="button" :data-testid="`process-${copy.id}`" @click="act(copy.id, 'process')">办理冲突</button>
            <button class="link" type="button" :data-testid="`send-${copy.id}`" @click="act(copy.id, 'send')">交渠道送达</button>
            <button class="link danger" type="button" :data-testid="`withhold-${copy.id}`" @click="act(copy.id, 'withhold')">收回</button>
            <button class="link primary" type="button" :data-testid="`confirm-${copy.id}`" @click="act(copy.id, 'confirm')">确认签收</button>
            <button class="link" type="button" :data-testid="`audit-${copy.id}`" @click="toggleAudit(copy.id)">
              {{ openAudits[copy.id] ? '收起依据' : '章节/依据' }}
            </button>
          </div>
        </header>

        <div class="copy-section">
          <b>实际章节：</b>
          <span
            v-for="key in copy.chapter_keys || []"
            :key="key"
            class="tag allowed-tag"
            :data-testid="`delivered-chapter-${copy.id}-${key}`"
          >{{ chapterName(copy, key) }}（{{ key }}）</span>
        </div>
        <div class="copy-section">
          <b>实际指标章节/指标：</b>
          <span :data-testid="`metric-chapters-${copy.id}`">{{ (copy.metric_codes || []).join('、') || '无' }}</span>
        </div>
        <div class="copy-section">
          <b>排除章节：</b>
          <span
            v-for="item in copy.excluded_chapters || []"
            :key="String(item.chapter_key)"
            class="tag denied-tag"
            :data-testid="`copy-excluded-${copy.id}-${item.chapter_key}`"
          >{{ item.chapter_name }}：{{ item.reason_message }}</span>
          <span v-if="!(copy.excluded_chapters || []).length">无</span>
        </div>
        <div class="copy-section">
          <b>签收回执：</b>
          <span v-if="copy.receipt_no" :data-testid="`receipt-no-${copy.id}`">{{ copy.receipt_no }} · {{ copy.signed_at }}</span>
          <span v-else>尚未签收</span>
        </div>

        <div v-if="openAudits[copy.id]" class="audit-panel" :data-testid="`audit-panel-${copy.id}`">
          <h5>交付明细与授权依据</h5>
          <table class="detail-table">
            <thead><tr><th>章节</th><th>指标</th><th>状态</th><th>依据</th><th>摘要</th></tr></thead>
            <tbody>
              <tr v-for="detail in auditDetails[copy.id] || copy.delivery_details || []" :key="String(detail.id || detail.chapter_key)">
                <td>{{ detail.chapter_name }}<br /><small>{{ detail.chapter_key }}</small></td>
                <td>{{ (detail.metric_codes || []).join('、') }}</td>
                <td>{{ detail.status }}</td>
                <td><code>{{ JSON.stringify(detail.basis || []) }}</code></td>
                <td><code>{{ detail.digest }}</code></td>
              </tr>
            </tbody>
          </table>
          <pre class="json-box">{{ JSON.stringify(auditData[copy.id] || copy, null, 2) }}</pre>
        </div>
      </article>
      <p v-if="!copies.length" class="empty-inline" data-testid="no-controlled-copies">暂无受控副本，可在报告生成器中生成或载入验收场景。</p>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { controlledReportApi, type AnyRecord } from '@/api/controlled-report'

const grants = ref<AnyRecord[]>([])
const copies = ref<AnyRecord[]>([])
const message = ref('')
const error = ref('')
const openAudits = reactive<Record<number, boolean>>({})
const auditData = reactive<Record<number, AnyRecord>>({})
const auditDetails = reactive<Record<number, AnyRecord[]>>({})
const verifyResult = ref<AnyRecord | null>(null)
const grant = reactive({ principal: '甲', experiment_code: 'EXP-A', scope: 'public', basis: '页面登记授权' })
const verify = reactive({ report_code: 'RPT-A', version: '1', receiver: '乙', chapters: 'summary,metric:METR-A,significance' })

async function loadGrants() {
  const result = await controlledReportApi.listGrants()
  grants.value = result.items || []
}

async function loadCopies() {
  const result = await controlledReportApi.copies()
  copies.value = result.items || []
}

async function loadAll() {
  error.value = ''
  try {
    await Promise.all([loadGrants(), loadCopies()])
  } catch (e) {
    error.value = e instanceof Error ? e.message : '数据加载失败'
  }
}

async function seedDemo() {
  const result = await controlledReportApi.seed()
  message.value = result.message
  await loadAll()
}

async function addGrant() {
  error.value = ''
  const result = await controlledReportApi.createGrant({ ...grant })
  if (!result.ok) {
    error.value = result.message
    return
  }
  message.value = result.message
  await loadGrants()
}

async function revoke(item: AnyRecord) {
  error.value = ''
  const result = await controlledReportApi.revokeGrant({ grant_id: item.grant_id })
  message.value = result.message
  if (!result.ok) error.value = result.message
  await loadAll()
}

async function act(id: number, kind: 'claim' | 'process' | 'send' | 'withhold' | 'confirm') {
  error.value = ''
  message.value = ''
  try {
    const api = controlledReportApi[kind]
    const result = kind === 'claim' ? await api(id, { distributor: '页面分发员' }) : await api(id, {})
    if (result.ok === false) {
      error.value = result.message || '操作未完成'
      if (result.conflicts) message.value = `存在 ${result.conflicts.length} 项授权冲突，可点“办理冲突”`
    } else {
      message.value = result.message || '操作完成'
    }
    if (openAudits[id]) await toggleAudit(id, true)
    await loadCopies()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  }
}

async function toggleAudit(id: number, keepOpen = false) {
  if (!keepOpen) openAudits[id] = !openAudits[id]
  if (openAudits[id]) {
    const result = await controlledReportApi.copy(id)
    auditData[id] = result
    auditDetails[id] = result.delivery_details || []
  }
}

function chapterName(copy: AnyRecord, key: string): string {
  const manifest = copy.chapter_manifest || []
  return manifest.find((x: AnyRecord) => x.chapter_key === key)?.chapter_name || key
}

async function verifyReceipt() {
  error.value = ''
  verifyResult.value = await controlledReportApi.verify({
    report_code: verify.report_code,
    version: verify.version,
    receiver: verify.receiver,
    chapters: verify.chapters,
  })
}

onMounted(loadAll)
</script>

<style scoped>
.dist-panel { margin: 18px 0; display: grid; gap: 16px; }
.panel-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.panel-head h3, .grant-box h4, .verify-box h4 { margin: 0 0 8px; }
.panel-head p { margin: 0; color: #667085; font-size: 13px; }
.head-actions { display: flex; gap: 8px; }
.grant-box, .verify-box, .copy-card { background: #fff; border: 1px solid #e4e7ec; border-radius: 14px; padding: 16px; }
.grant-form, .verify-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 8px; }
input { padding: 9px 10px; border: 1px solid #d0d5dd; border-radius: 8px; }
.grant-list { display: grid; gap: 8px; margin-top: 12px; }
.grant-item { display: flex; justify-content: space-between; align-items: center; border: 1px solid #eaecf0; border-radius: 10px; padding: 10px; }
.grant-item div { display: grid; gap: 2px; }
.grant-item span, .grant-item em { color: #667085; font-size: 12px; font-style: normal; }
.verify-form { margin-bottom: 10px; }
.json-box { max-height: 320px; overflow: auto; background: #101828; color: #d0d5dd; padding: 12px; border-radius: 10px; font-size: 12px; }
.copy-list { display: grid; gap: 12px; }
.copy-head { display: flex; justify-content: space-between; gap: 12px; }
.copy-head > div:first-child { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.copy-head span { color: #475467; font-size: 13px; }
.copy-actions { display: flex; flex-wrap: wrap; gap: 10px; justify-content: flex-end; }
.status-pill { background: #eff8ff; color: #175cd3; border-radius: 999px; padding: 3px 9px; }
.copy-section { margin-top: 9px; font-size: 13px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.tag { display: inline-flex; padding: 3px 8px; border-radius: 999px; font-size: 12px; }
.allowed-tag { background: #ecfdf3; color: #027a48; }
.denied-tag { background: #fef3f2; color: #b42318; }
.audit-panel { margin-top: 12px; border-top: 1px dashed #d0d5dd; padding-top: 12px; }
.detail-table { width: 100%; border-collapse: collapse; font-size: 12px; margin-bottom: 10px; }
.detail-table th, .detail-table td { border: 1px solid #eaecf0; padding: 6px; vertical-align: top; text-align: left; }
.detail-table code { word-break: break-all; white-space: pre-wrap; }
.ok-text { color: #027a48; margin: 0; }
.error-text { color: #b42318; margin: 0; }
.empty-inline { color: #667085; }
.link.danger { color: #b42318; }
.link.primary { color: #175cd3; }
</style>
