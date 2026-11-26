<template>
  <section class="controlled-panel" data-testid="report-gen-controlled-panel">
    <div class="panel-head">
      <div>
        <h3>报告可共享章节选择与按接收方派送</h3>
        <p>选择本次生成的可共享章节；生成时固化报告版次，派送前逐人预览将收到和被排除的章节。</p>
      </div>
      <button class="btn ghost" data-testid="seed-demo" type="button" @click="seedDemo">载入甲/乙验收场景</button>
    </div>

    <div class="controlled-grid">
      <label class="field">
        <span>选择报告</span>
        <select v-model="reportCode" data-testid="gen-report-select" @change="loadCatalog">
          <option value="">请选择报告</option>
          <option v-for="report in reports" :key="String(report.id)" :value="String(report.报告编码)">
            {{ report.报告编码 }}｜{{ report.实验编码 }}｜{{ report.status }}
          </option>
        </select>
      </label>
      <label class="field">
        <span>接收方（逗号分隔）</span>
        <input v-model="recipientText" data-testid="gen-recipients" placeholder="甲,乙" />
      </label>
    </div>

    <div v-if="chapters.length" class="chapter-picker" data-testid="chapter-picker">
      <h4 class="picker-title">章节选择（报告生成器）</h4>
      <label v-for="chapter in chapters" :key="String(chapter.chapter_key)" class="chapter-check">
        <input
          type="checkbox"
          :data-testid="`chapter-option-${chapter.chapter_key}`"
          :checked="selectedChapters.includes(chapter.chapter_key)"
          @change="toggleChapter(String(chapter.chapter_key))"
        />
        <span>
          <strong>{{ chapter.chapter_name }}</strong>
          <em>{{ chapter.experiment_code }} · {{ chapter.chapter_key }} · {{ chapter.required_permission }}</em>
        </span>
      </label>
    </div>

    <div class="actions">
      <button class="btn" data-testid="preview-distribution" type="button" @click="preview">派送前查看每人收到的章节</button>
      <button class="btn primary" data-testid="generate-and-dispatch" type="button" @click="generateAndDispatch">
        固化版次并按授权派送
      </button>
      <span v-if="message" class="ok-text" data-testid="gen-message">{{ message }}</span>
      <span v-if="error" class="error-text" data-testid="gen-error">{{ error }}</span>
    </div>

    <div v-if="previews.length" class="preview-list" data-testid="preview-list">
      <article v-for="item in previews" :key="item.receiver" class="preview-card" :data-testid="`preview-${item.receiver}`">
        <header>
          <strong>{{ item.receiver }}</strong>
          <span>可收 {{ item.chapter_names?.length || 0 }} 章 / 排除 {{ item.excluded_chapters?.length || 0 }} 章</span>
        </header>
        <div class="chapter-line allowed">
          <b>本次收到：</b>
          <span v-for="name in item.chapter_names" :key="name" class="tag allowed-tag" :data-testid="`allowed-${item.receiver}-${name}`">{{ name }}</span>
          <span v-if="!item.chapter_names?.length">无</span>
        </div>
        <div class="chapter-line excluded">
          <b>被排除：</b>
          <span
            v-for="excluded in item.excluded_chapters"
            :key="String(excluded.chapter_key)"
            class="tag denied-tag"
            :data-testid="`excluded-${item.receiver}-${excluded.chapter_key}`"
          >
            {{ excluded.chapter_name }}（{{ excluded.reason_message }}）
          </span>
          <span v-if="!item.excluded_chapters?.length">无</span>
        </div>
      </article>
    </div>

    <div v-if="createdCopies.length" class="copy-result" data-testid="gen-created-copies">
      <h4>已生成副本</h4>
      <span v-for="copy in createdCopies" :key="copy.copy_id" class="tag allowed-tag">
        {{ copy.copy_id }} → {{ copy.接收方 }}｜版次 {{ copy.report_version }}
      </span>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { controlledReportApi, type AnyRecord } from '@/api/controlled-report'

const reports = ref<AnyRecord[]>([])
const chapters = ref<AnyRecord[]>([])
const reportCode = ref('')
const recipientText = ref('甲,乙')
const selectedChapters = ref<string[]>([])
const previews = ref<AnyRecord[]>([])
const createdCopies = ref<AnyRecord[]>([])
const message = ref('')
const error = ref('')

function recipients(): string[] {
  return recipientText.value.split(/[,，、]/).map((x) => x.trim()).filter(Boolean)
}

async function refreshContext() {
  const context = await controlledReportApi.context()
  reports.value = context.reports || []
  if (!reportCode.value && reports.value.length) {
    reportCode.value = String(reports.value[0].报告编码 || '')
    await loadCatalog()
  }
}

async function seedDemo() {
  error.value = ''
  message.value = ''
  try {
    const result = await controlledReportApi.seed()
    message.value = result.message
    reportCode.value = 'RPT-A'
    await refreshContext()
    await loadCatalog()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '场景载入失败'
  }
}

async function loadCatalog() {
  if (!reportCode.value) return
  const result = await controlledReportApi.catalog(reportCode.value)
  chapters.value = result.items || []
  selectedChapters.value = chapters.value.map((c) => String(c.chapter_key))
}

function toggleChapter(key: string) {
  selectedChapters.value = selectedChapters.value.includes(key)
    ? selectedChapters.value.filter((x) => x !== key)
    : [...selectedChapters.value, key]
}

async function preview() {
  error.value = ''
  message.value = ''
  try {
    await controlledReportApi.selectChapters(reportCode.value, selectedChapters.value)
    const result = await controlledReportApi.preview({
      report_code: reportCode.value,
      chapters: selectedChapters.value,
      recipients: recipients(),
    })
    if (!result.ok) throw new Error(result.message || '预览失败')
    previews.value = result.previews || []
    message.value = result.message
  } catch (e) {
    error.value = e instanceof Error ? e.message : '预览失败'
  }
}

async function generateAndDispatch() {
  error.value = ''
  message.value = ''
  try {
    await controlledReportApi.buildVersion(reportCode.value, selectedChapters.value)
    const result = await controlledReportApi.dispatch({
      report_code: reportCode.value,
      chapters: selectedChapters.value,
      recipients: recipients(),
    })
    if (!result.ok) throw new Error(result.message || '派送失败')
    createdCopies.value = result.copies || []
    previews.value = result.previews || previews.value
    message.value = result.message
  } catch (e) {
    error.value = e instanceof Error ? e.message : '生成派送失败'
  }
}

onMounted(refreshContext)
</script>

<style scoped>
.controlled-panel { border: 1px solid var(--border, #e3e8ef); border-radius: 14px; padding: 18px; margin: 18px 0; background: #fff; }
.panel-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; }
.panel-head h3 { margin: 0 0 4px; }
.panel-head p { margin: 0; color: #667085; font-size: 13px; }
.controlled-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin: 16px 0; }
.field { display: grid; gap: 6px; font-size: 13px; }
.field select, .field input { padding: 9px 10px; border: 1px solid #d0d5dd; border-radius: 8px; }
.chapter-picker { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; }
.picker-title { grid-column: 1 / -1; margin: 0; }
.chapter-check { display: flex; gap: 10px; padding: 10px; border: 1px solid #eaecf0; border-radius: 10px; cursor: pointer; }
.chapter-check em { display: block; color: #667085; font-style: normal; font-size: 12px; margin-top: 3px; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 16px 0; }
.preview-list { display: grid; gap: 12px; }
.preview-card { border: 1px solid #eaecf0; border-radius: 12px; padding: 14px; }
.preview-card header { display: flex; justify-content: space-between; margin-bottom: 10px; }
.chapter-line { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin: 6px 0; font-size: 13px; }
.tag { display: inline-flex; padding: 3px 8px; border-radius: 999px; font-size: 12px; }
.allowed-tag { background: #ecfdf3; color: #027a48; }
.denied-tag { background: #fef3f2; color: #b42318; }
.ok-text { color: #027a48; font-size: 13px; }
.error-text { color: #b42318; font-size: 13px; }
.copy-result { margin-top: 14px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
@media (max-width: 800px) { .controlled-grid { grid-template-columns: 1fr; } }
</style>
