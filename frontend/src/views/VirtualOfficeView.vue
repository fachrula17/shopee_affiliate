```vue
<script setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { RouterLink } from 'vue-router'
import OfficeScene3D from '../components/OfficeScene3D.vue'
import { supabase } from '../lib/supabase'

const api = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const products = ref([])
const runs = ref([])
const selectedProductId = ref('')
const selectedRunId = ref('')
const selectedAgent = ref('manager')
const runDetail = ref(null)

const loading = ref(false)
const launching = ref(false)
const dailyRunning = ref(false)
const autoFollow = ref(true)
const error = ref('')
const notice = ref('')
const realtimeActive = ref(false)
const lastSyncTime = ref('')
const socialAdminStatus = ref(null)
const socialAdminRunning = ref(false)
const targetInput = ref('')
const targetTopic = ref('')
const targetSourceText = ref('')
const addingTarget = ref(false)

let pollTimer = null
let realtimeChannel = null
let knownRunIds = new Set()

const AGENT_META = {
  manager: {
    title: 'Manager Orchestrator',
    desc: 'Mengatur urutan kerja 7 AI Worker dan memantau proses approval.'
  },
  research: {
    title: 'Research Agent',
    desc: 'Menganalisis fakta produk dari database tanpa mengarang klaim.'
  },
  content_analyze: {
    title: 'Content Analyze Agent',
    desc: 'Menganalisis kebutuhan konten dan menentukan format terbaik untuk setiap platform.'
  },
  copywriter: {
    title: 'Copywriter Agent',
    desc: 'Menulis caption, naskah, dan CTA berdasarkan strategi konten.'
  },
  design: {
    title: 'Design Agent',
    desc: 'Membuat blueprint visual, render PNG, dan upload ke Storage.'
  },
  video: {
    title: 'Video Agent',
    desc: 'Menyusun storyboard video vertikal sesuai strategi konten.'
  },
  quality: {
    title: 'Quality Assurance Agent',
    desc: 'Memeriksa konsistensi fakta, klaim, dan kelayakan publikasi.'
  },
  publishing: {
    title: 'Publishing Agent',
    desc: 'Menyiapkan antrean publishing_jobs dan mengirim notifikasi Telegram.'
  },
  social_admin: {
    title: 'Admin Sosial Media (Threads)',
    desc: 'Aktif Senin-Jumat 08:00-10:00, 12:00-13:00, 18:00-21:00 WIB & Sabtu-Minggu sampai 00:00 WIB. Di luar shift: berdiri sambil joget.'
  }
}

const AGENT_TABS = [
  'manager',
  'research',
  'content_analyze',
  'copywriter',
  'design',
  'video',
  'quality',
  'publishing',
  'social_admin'
]

const RUN_STATUS_LABELS = {
  idle: 'Standby',
  queued: 'Dalam Antrean',
  running: 'AI Worker Sedang Bekerja',
  waiting_approval: 'Menunggu Approval',
  completed: 'Selesai & Terpublikasi',
  rejected: 'Perlu Revisi (QA)',
  failed: 'Gagal',
  cancelled: 'Dibatalkan'
}

const currentTasks = computed(() => runDetail.value?.tasks || [])
const currentRun = computed(() => runDetail.value?.run || null)
const currentStatus = computed(() => currentRun.value?.status || 'idle')
const imageAssets = computed(() => runDetail.value?.image_assets || [])
const publishingJobs = computed(() => runDetail.value?.publishing_jobs || [])

const completedTasksCount = computed(() =>
  currentTasks.value.filter(task => task.status === 'done').length
)

const totalTasksCount = computed(() => currentTasks.value.length)

const progressPercent = computed(() => {
  if (!totalTasksCount.value) return 0

  return Math.min(100, Math.round(
    (completedTasksCount.value / totalTasksCount.value) * 100
  ))
})

const activeWorkerTask = computed(() =>
  currentTasks.value.find(task => task.status === 'running') || null
)

const selectedTask = computed(() => {
  if (selectedAgent.value === 'manager') return null

  return currentTasks.value.find(
    task => task.agent_name === selectedAgent.value
  ) || null
})

/*
|--------------------------------------------------------------------------
| CONTENT ANALYZE OUTPUT NORMALIZER
|--------------------------------------------------------------------------
| Menangani output_data dalam bentuk:
| 1. Object JSON langsung.
| 2. String JSON.
| 3. Object yang membungkus output_data.
| 4. String JSON yang membungkus output_data.
*/

const contentAnalyzeOutput = computed(() => {
  return parseOutputData(selectedTask.value?.output_data)
})

const platformStrategies = computed(() => {
  const output = contentAnalyzeOutput.value

  if (
    !output ||
    !output.platform_strategy ||
    typeof output.platform_strategy !== 'object' ||
    Array.isArray(output.platform_strategy)
  ) {
    return null
  }

  return output.platform_strategy
})

const productionRequirements = computed(() => {
  const output = contentAnalyzeOutput.value

  if (
    !output ||
    !output.production_requirements ||
    typeof output.production_requirements !== 'object'
  ) {
    return {}
  }

  return output.production_requirements
})

const liveActivityText = computed(() => {
  if (!currentRun.value) {
    return 'Standby — menunggu produk berstatus waiting atau run baru.'
  }

  if (activeWorkerTask.value) {
    const label =
      AGENT_META[activeWorkerTask.value.agent_name]?.title ||
      activeWorkerTask.value.agent_name

    return `⚡ ${label} sedang bekerja untuk "${runDetail.value?.product?.name || 'Produk'}"`
  }

  if (currentStatus.value === 'waiting_approval') {
    return '💤 Semua worker selesai — Manager menunggu approval Telegram Anda.'
  }

  if (currentStatus.value === 'completed') {
    return '💤 Seluruh tim selesai — proses publikasi telah selesai.'
  }

  if (
    currentStatus.value === 'failed' ||
    currentStatus.value === 'rejected'
  ) {
    return '⚠️ Run berhenti (gagal / perlu revisi QA).'
  }

  return '⏳ Run dalam antrean...'
})

async function loadInitialData() {
  loading.value = true
  error.value = ''

  try {
    const [prodRes, runsRes] = await Promise.all([
      fetch(`${api}/products`),
      fetch(`${api}/agents/runs?limit=20`)
    ])

    if (!prodRes.ok) {
      throw new Error('Gagal memuat daftar produk.')
    }

    products.value = await prodRes.json()

    if (!selectedProductId.value && products.value.length > 0) {
      selectedProductId.value = products.value[0].id
    }

    if (runsRes.ok) {
      const runsData = await runsRes.json()
      runs.value = runsData.runs || []
      knownRunIds = new Set(runs.value.map(run => run.id))

      const activeRun = runs.value.find(
        run => run.status === 'running' || run.status === 'queued'
      )

      if (activeRun) {
        selectedRunId.value = activeRun.id
      } else if (!selectedRunId.value && runs.value.length > 0) {
        selectedRunId.value = runs.value[0].id
      }
    }

    if (selectedRunId.value) {
      await loadRunDetail(selectedRunId.value)
    }

    await loadSocialAdminStatus()
    syncPolling()
  } catch (err) {
    error.value = err.message || 'Gagal memuat Virtual Office.'
  } finally {
    loading.value = false
  }
}

async function loadRunDetail(runId) {
  if (!runId) {
    runDetail.value = null
    return
  }

  try {
    const res = await fetch(`${api}/agents/runs/${runId}`)
    const data = await res.json().catch(() => ({}))

    if (!res.ok) {
      throw new Error(data.detail || 'Gagal memuat detail agent run.')
    }

    runDetail.value = data.data
    lastSyncTime.value = new Date().toLocaleTimeString('id-ID')

    const runningTask = (data.data?.tasks || []).find(
      task => task.status === 'running'
    )

    if (runningTask) {
      selectedAgent.value = runningTask.agent_name
    }
  } catch (err) {
    error.value = err.message
  }
}

async function refreshRunsList() {
  try {
    const res = await fetch(`${api}/agents/runs?limit=20`)
    if (!res.ok) return

    const data = await res.json()
    const list = data.runs || []

    runs.value = list
    lastSyncTime.value = new Date().toLocaleTimeString('id-ID')

    if (autoFollow.value && list.length > 0) {
      const activeRun = list.find(
        run => run.status === 'running' || run.status === 'queued'
      )

      const brandNewRun = list.find(run => !knownRunIds.has(run.id))
      const targetRun = activeRun || brandNewRun

      if (targetRun && targetRun.id !== selectedRunId.value) {
        selectedRunId.value = targetRun.id
        await loadRunDetail(targetRun.id)
      }
    }

    knownRunIds = new Set(list.map(run => run.id))
  } catch {
    // Abaikan error refresh background.
  }
}

async function loadSocialAdminStatus() {
  try {
    const res = await fetch(`${api}/social-admin/threads/status`)
    if (!res.ok) return
    const data = await res.json()
    socialAdminStatus.value = data
  } catch {
    // Abaikan error sementara saat background sync.
  }
}

async function runSocialAdminCycle(force = false) {
  if (socialAdminRunning.value) return
  socialAdminRunning.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await fetch(`${api}/social-admin/threads/run-cycle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        force,
        max_viral_comments: 2,
        max_auto_replies: 3
      })
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menjalankan Admin Sosial Media.')
    }
    if (data.status === 'sleeping' || data.status === 'cooldown') {
      notice.value = data.message
    } else {
      notice.value = `Admin Sosmed selesai: ${data.viral_comments_posted || 0} komentar viral, ${data.auto_replies_posted || 0} balas komentar.`
    }
    await loadSocialAdminStatus()
  } catch (err) {
    error.value = err.message || 'Gagal menjalankan Admin Sosial Media.'
  } finally {
    socialAdminRunning.value = false
  }
}

async function submitViralTarget() {
  if (!targetInput.value.trim() || addingTarget.value) return
  addingTarget.value = true
  error.value = ''
  notice.value = ''
  try {
    const res = await fetch(`${api}/social-admin/threads/targets`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target_input: targetInput.value.trim(),
        topic_keyword: targetTopic.value.trim() || null,
        source_text: targetSourceText.value.trim() || null
      })
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menambahkan target Threads viral.')
    }
    targetInput.value = ''
    targetTopic.value = ''
    targetSourceText.value = ''
    notice.value = data.requires_numeric_id
      ? 'Target disimpan, namun diperlukan ID numerik Threads agar reply_to_id dapat diproses.'
      : 'Target postingan viral Threads ditambahkan ke antrean Admin Sosial Media.'
    await loadSocialAdminStatus()
  } catch (err) {
    error.value = err.message || 'Gagal menambahkan target Threads.'
  } finally {
    addingTarget.value = false
  }
}

async function launchOfficeRun() {
  if (!selectedProductId.value || launching.value) return

  launching.value = true
  error.value = ''
  notice.value = ''

  try {
    const res = await fetch(`${api}/agents/runs/launch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        product_id: selectedProductId.value
      })
    })

    const data = await res.json().catch(() => ({}))

    if (!res.ok) {
      throw new Error(
        data.detail || 'Gagal menjalankan AI Worker Office.'
      )
    }

    const newRunId = data.data?.run?.id

    notice.value =
      data.message || 'AI Worker Office mulai memproses produk.'

    selectedAgent.value = 'research'

    await refreshRunsList()

    if (newRunId) {
      selectedRunId.value = newRunId
      await loadRunDetail(newRunId)
    }
  } catch (err) {
    error.value = err.message
  } finally {
    launching.value = false
  }
}

async function runDailyBatch() {
  if (dailyRunning.value || launching.value) return

  dailyRunning.value = true
  error.value = ''
  notice.value = ''

  try {
    const res = await fetch(`${api}/automation/run-research-slot`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        slot: 'manual',
        max_products: 3
      })
    })

    const data = await res.json().catch(() => ({}))

    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menjalankan Research slot.')
    }

    if (data.selected_count === 0) {
      notice.value =
        data.message ||
        'Belum ada produk di katalog yang memenuhi kriteria.'
    } else {
      notice.value =
        `Research Agent memilih ${data.selected_count} produk & mengirim ${data.notifications_sent} approval ke Telegram!`
    }
  } catch (err) {
    error.value = err.message
  } finally {
    dailyRunning.value = false
  }
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function syncPolling() {
  stopPolling()

  const hasAnyActive =
    currentStatus.value === 'queued' ||
    currentStatus.value === 'running' ||
    runs.value.some(
      run => run.status === 'queued' || run.status === 'running'
    )

  const intervalMs = hasAnyActive ? 1200 : 3000

  pollTimer = setInterval(async () => {
    await refreshRunsList()
    await loadSocialAdminStatus()

    if (selectedRunId.value) {
      await loadRunDetail(selectedRunId.value)
    }
  }, intervalMs)
}

function setupSupabaseRealtime() {
  if (!supabase) return

  realtimeChannel = supabase
    .channel('virtual-office-live')
    .on(
      'postgres_changes',
      {
        event: '*',
        schema: 'public',
        table: 'agent_runs'
      },
      async payload => {
        const changedId = payload.new?.id || payload.old?.id
        const newStatus = payload.new?.status

        await refreshRunsList()

        if (
          autoFollow.value &&
          changedId &&
          (
            payload.eventType === 'INSERT' ||
            newStatus === 'running' ||
            newStatus === 'queued'
          )
        ) {
          selectedRunId.value = changedId
          await loadRunDetail(changedId)
        } else if (
          changedId &&
          changedId === selectedRunId.value
        ) {
          await loadRunDetail(selectedRunId.value)
        }
      }
    )
    .on(
      'postgres_changes',
      {
        event: '*',
        schema: 'public',
        table: 'agent_tasks'
      },
      payload => {
        const changedRunId =
          payload.new?.run_id || payload.old?.run_id

        if (changedRunId && changedRunId === selectedRunId.value) {
          loadRunDetail(selectedRunId.value)
        } else if (
          autoFollow.value &&
          changedRunId &&
          payload.new?.status === 'running'
        ) {
          selectedRunId.value = changedRunId
          loadRunDetail(changedRunId)
        }
      }
    )
    .on(
      'postgres_changes',
      {
        event: '*',
        schema: 'public',
        table: 'publishing_jobs'
      },
      payload => {
        const changedRunId =
          payload.new?.run_id || payload.old?.run_id

        if (changedRunId && changedRunId === selectedRunId.value) {
          loadRunDetail(selectedRunId.value)
        }
      }
    )
    .subscribe(status => {
      realtimeActive.value = status === 'SUBSCRIBED'
    })
}

function formatDate(value) {
  if (!value) return '-'

  return new Date(value).toLocaleString('id-ID', {
    dateStyle: 'medium',
    timeStyle: 'short'
  })
}

function formatDuration(start, end) {
  if (!start || !end) return null

  const ms = new Date(end).getTime() - new Date(start).getTime()

  if (Number.isNaN(ms) || ms < 0) return null

  return `${(ms / 1000).toFixed(1)} dtk`
}

function displayValue(value) {
  if (value === null || value === undefined || value === '') {
    return '-'
  }

  if (typeof value === 'object') {
    return JSON.stringify(value)
  }

  return String(value)
}

/*
|--------------------------------------------------------------------------
| PARSE OUTPUT DATA
|--------------------------------------------------------------------------
*/

function parseOutputData(value) {
  if (!value) return {}

  let result = value

  // Parse jika output_data berupa string JSON.
  if (typeof result === 'string') {
    try {
      result = JSON.parse(result)
    } catch {
      return {}
    }
  }

  if (
    !result ||
    typeof result !== 'object' ||
    Array.isArray(result)
  ) {
    return {}
  }

  // Buka wrapper output_data jika API mengembalikan
  // object yang membungkus hasil agent.
  for (let i = 0; i < 3; i++) {
    if (
      result.platform_strategy &&
      typeof result.platform_strategy === 'object'
    ) {
      return result
    }

    if (typeof result.output_data === 'string') {
      try {
        result = JSON.parse(result.output_data)
        continue
      } catch {
        break
      }
    }

    if (
      result.output_data &&
      typeof result.output_data === 'object' &&
      !Array.isArray(result.output_data)
    ) {
      result = result.output_data
      continue
    }

    break
  }

  return result
}

watch(selectedRunId, async newId => {
  if (newId) {
    await loadRunDetail(newId)
  } else {
    runDetail.value = null
  }
})

watch(currentStatus, () => {
  syncPolling()
})

onMounted(() => {
  loadInitialData()
  setupSupabaseRealtime()
})

onBeforeUnmount(() => {
  stopPolling()

  if (realtimeChannel && supabase) {
    supabase.removeChannel(realtimeChannel)
  }
})
</script>

<template>
  <main class="office-page">
    <header class="office-header">
      <div>
        <p class="eyebrow">AGENTIC AI WORKER / 3D VIRTUAL OFFICE</p>
        <h1>Virtual Office 3D</h1>
        <p class="subtitle">
          Pantau tim AI worker secara visual dari riset produk hingga siap publish.
        </p>
      </div>

      <div class="header-badges">
        <label class="autofollow-toggle">
          <input type="checkbox" v-model="autoFollow" />
          <span>Auto-Ikuti Run Aktif</span>
        </label>

        <span class="live-pill active">
          {{ realtimeActive ? '● Realtime + Live Sync' : '● Live Sync Aktif' }}
          <template v-if="lastSyncTime"> · {{ lastSyncTime }}</template>
        </span>

        <RouterLink to="/approval" class="nav-cta">
          Buka Approval Queue →
        </RouterLink>
      </div>
    </header>

    <section class="control-bar">
      <div class="control-group">
        <label>
          <span>Pilih Produk untuk Diproses</span>
          <select v-model="selectedProductId" :disabled="launching">
            <option value="">Pilih produk...</option>
            <option
              v-for="product in products"
              :key="product.id"
              :value="product.id"
            >
              {{ product.name }}
            </option>
          </select>
        </label>

        <button
          type="button"
          class="launch-btn"
          :disabled="!selectedProductId || launching || dailyRunning"
          @click="launchOfficeRun"
        >
          {{ launching ? 'Memulai AI Office...' : '▶ Jalankan Produk Ini' }}
        </button>

        <button
          type="button"
          class="daily-btn"
          :disabled="dailyRunning || launching"
          title="Pilih maksimal 3 produk dari katalog dan kirim approval ke Telegram"
          @click="runDailyBatch"
        >
          {{ dailyRunning ? 'Memilih 3 Produk...' : '🤖 Research 3 Produk → Telegram' }}
        </button>
      </div>

      <div class="control-group">
        <label>
          <span>Sesi Agent Run</span>
          <select v-model="selectedRunId">
            <option value="">Belum ada run</option>
            <option
              v-for="run in runs"
              :key="run.id"
              :value="run.id"
            >
              {{ run.product?.name || 'Produk' }} ·
              {{ RUN_STATUS_LABELS[run.status] || run.status }}
              ({{ formatDate(run.created_at) }})
            </option>
          </select>
        </label>

        <button
          type="button"
          class="secondary-btn"
          :disabled="loading"
          @click="loadInitialData"
        >
          {{ loading ? 'Memuat...' : '↻ Refresh' }}
        </button>
      </div>
    </section>

    <div v-if="notice" class="notice-banner">{{ notice }}</div>
    <div v-if="error" class="error-banner">{{ error }}</div>

    <section v-if="currentRun" class="run-progress-strip">
      <div class="run-meta">
        <strong>{{ runDetail?.product?.name || 'Produk' }}</strong>

        <span class="status-chip" :class="`chip-${currentStatus}`">
          {{ RUN_STATUS_LABELS[currentStatus] || currentStatus }}
        </span>

        <span class="live-activity-text">{{ liveActivityText }}</span>
      </div>

      <div class="progress-wrap">
        <div class="progress-bar">
          <div
            class="progress-fill"
            :style="{ width: `${progressPercent}%` }"
          ></div>
        </div>

        <span>
          {{ completedTasksCount }}/{{ totalTasksCount }} Agents selesai
        </span>
      </div>
    </section>

    <section class="office-stage">
      <div class="stage-viewport">
        <OfficeScene3D
          :tasks="currentTasks"
          :run-status="currentStatus"
          :selected-agent="selectedAgent"
          :social-admin-status="socialAdminStatus"
          @select-agent="agent => (selectedAgent = agent)"
        />
      </div>

      <aside class="inspector-panel">
        <div class="inspector-tabs">
          <button
            v-for="name in AGENT_TABS"
            :key="name"
            type="button"
            class="tab-btn"
            :class="{ active: selectedAgent === name }"
            @click="selectedAgent = name"
          >
            {{ name.replace('_', ' ') }}
          </button>
        </div>

        <div class="inspector-body">
          <p class="eyebrow">
            INSPECTOR / {{ selectedAgent.toUpperCase() }}
          </p>

          <h2>{{ AGENT_META[selectedAgent]?.title || selectedAgent }}</h2>
          <p class="inspector-desc">
            {{ AGENT_META[selectedAgent]?.desc }}
          </p>

          <template v-if="selectedAgent === 'manager'">
            <div v-if="!currentRun" class="empty-inspector">
              Belum ada sesi run dipilih. Pilih produk dan klik
              <strong>Jalankan AI Worker Office</strong>.
            </div>

            <div v-else class="manager-summary">
              <div class="kv-row">
                <span>Run ID</span>
                <code>{{ currentRun.id }}</code>
              </div>

              <div class="kv-row">
                <span>Status</span>
                <strong>
                  {{ RUN_STATUS_LABELS[currentStatus] || currentStatus }}
                </strong>
              </div>

              <div class="kv-row">
                <span>Agent Aktif</span>
                <strong>{{ currentRun.current_agent || '-' }}</strong>
              </div>

              <div class="kv-row">
                <span>Dibuat</span>
                <span>{{ formatDate(currentRun.created_at) }}</span>
              </div>

              <h3>Timeline Tim AI</h3>

              <div class="task-list">
                <div
                  v-for="task in currentTasks"
                  :key="task.id"
                  class="task-item"
                  @click="selectedAgent = task.agent_name"
                >
                  <div>
                    <strong>
                      {{ task.sequence }}.
                      {{ AGENT_META[task.agent_name]?.title || task.agent_name }}
                    </strong>

                    <small
                      v-if="formatDuration(task.started_at, task.completed_at)"
                    >
                      ({{ formatDuration(task.started_at, task.completed_at) }})
                    </small>
                  </div>

                  <span
                    class="status-chip"
                    :class="`chip-${task.status}`"
                  >
                    {{ task.status }}
                  </span>
                </div>
              </div>

              <div
                v-if="currentStatus === 'waiting_approval'"
                class="approval-callout"
              >
                <p>
                  Semua konten lolos QA dan siap ditinjau sebelum publikasi.
                </p>

                <RouterLink to="/approval" class="launch-btn link-btn">
                  Tinjau &amp; Publish Sekarang
                </RouterLink>
              </div>
            </div>
          </template>

          <template v-else-if="selectedAgent === 'social_admin'">
            <div v-if="!socialAdminStatus" class="empty-inspector">
              Memuat status Admin Sosial Media Threads...
            </div>

            <div v-else class="social-admin-panel">
              <div class="kv-row">
                <span>Status Shift ({{ socialAdminStatus.shift?.now_wib_clock }})</span>
                <span
                  class="status-chip"
                  :class="socialAdminStatus.is_running ? 'chip-running' : (socialAdminStatus.shift?.is_active_window ? 'chip-approved' : 'chip-waiting_approval')"
                >
                  {{
                    socialAdminStatus.is_running
                      ? 'Sedang Berjalan...'
                      : (socialAdminStatus.shift?.is_active_window
                          ? `Aktif (${socialAdminStatus.shift?.current_window})`
                          : '💃 Off-Shift (Joget)')
                  }}
                </span>
              </div>

              <div class="kv-row">
                <span>Jadwal Aktif ({{ socialAdminStatus.shift?.is_weekend ? 'Akhir Pekan' : 'Hari Kerja' }})</span>
                <span>{{ (socialAdminStatus.shift?.active_windows || []).join(' · ') }} WIB</span>
              </div>

              <div class="kv-row">
                <span>Akun Threads</span>
                <strong>
                  {{ socialAdminStatus.threads_connected ? (socialAdminStatus.account_label || 'Terhubung') : 'Belum terhubung' }}
                </strong>
              </div>

              <div class="kv-row">
                <span>Jeda Antar Komentar</span>
                <strong>
                  {{
                    socialAdminStatus.cooldown?.can_comment === false
                      ? `Tunggu ${socialAdminStatus.cooldown.remaining_minutes} mnt (${socialAdminStatus.cooldown.next_allowed_at})`
                      : `Siap (${socialAdminStatus.cooldown?.cooldown_minutes || 15} menit)`
                  }}
                </strong>
              </div>

              <div class="kv-row">
                <span>Filter Keamanan</span>
                <small>Anti Kata Kasar · Anti SARA/Rasis · Anti Hina/Hasut</small>
              </div>

              <div class="kv-row">
                <span>Aktivitas Hari Ini</span>
                <strong>
                  {{ socialAdminStatus.stats?.viral_today || 0 }} Viral ·
                  {{ socialAdminStatus.stats?.replies_today || 0 }} Balas ·
                  {{ socialAdminStatus.stats?.blocked_safety_today || 0 }} Diblokir
                </strong>
              </div>

              <div v-if="!socialAdminStatus.migration_ready" class="approval-callout">
                <p>
                  Jalankan SQL migration <code>supabase/migrations/20261220_social_admin_threads.sql</code> di Supabase agar log &amp; target antrean tersimpan permanen.
                </p>
              </div>

              <div
                v-for="(warn, idx) in socialAdminStatus.permission_warnings || []"
                :key="idx"
                class="approval-callout"
              >
                <p>{{ warn }}</p>
              </div>

              <div class="social-admin-actions">
                <button
                  type="button"
                  class="launch-btn"
                  :disabled="socialAdminRunning"
                  @click="runSocialAdminCycle(true)"
                >
                  {{ socialAdminRunning ? 'Menjalankan...' : '▶ Test Jalankan Sekarang' }}
                </button>
                <button
                  type="button"
                  class="secondary-btn"
                  :disabled="socialAdminRunning"
                  @click="runSocialAdminCycle(false)"
                >
                  Cek Sesuai Jam Shift
                </button>
              </div>

              <div class="copy-box">
                <strong>Tambah Target Postingan Viral Threads</strong>
                <div class="target-form">
                  <input
                    v-model="targetInput"
                    type="text"
                    placeholder="ID Media Threads (mis. 18447960040180949)"
                  />
                  <input
                    v-model="targetTopic"
                    type="text"
                    placeholder="Topik viral (opsional)"
                  />
                  <textarea
                    v-model="targetSourceText"
                    rows="2"
                    placeholder="Cuplikan isi postingan agar komentar & pilihan produk relevan"
                  ></textarea>
                  <button
                    type="button"
                    class="daily-btn"
                    :disabled="!targetInput.trim() || addingTarget"
                    @click="submitViralTarget"
                  >
                    {{ addingTarget ? 'Menyimpan...' : '+ Tambah ke Antrean Viral' }}
                  </button>
                </div>
              </div>

              <div v-if="(socialAdminStatus.live_viral_topics || []).length" class="copy-box">
                <strong>Topik Ramai Saat Ini (Indonesia)</strong>
                <p>{{ socialAdminStatus.live_viral_topics.join(' · ') }}</p>
              </div>

              <div class="task-list" v-if="(socialAdminStatus.recent_logs || []).length">
                <h3>Log Komentar &amp; Balasan Terbaru</h3>
                <div
                  v-for="log in socialAdminStatus.recent_logs.slice(0, 8)"
                  :key="log.id || log.created_at"
                  class="copy-box"
                >
                  <div class="asset-head">
                    <strong>{{ log.action_type }} · {{ log.status }}</strong>
                    <span>{{ formatDate(log.created_at) }}</span>
                  </div>
                  <p v-if="log.comment_text">{{ log.comment_text }}</p>
                  <p v-else-if="log.safety_reason">{{ log.safety_reason }}</p>
                  <small v-if="log.affiliate_url">Affiliate: {{ log.affiliate_url }}</small>
                </div>
              </div>
            </div>
          </template>

          <template v-else>
            <div v-if="!selectedTask" class="empty-inspector">
              Belum ada data tugas untuk agent ini.
            </div>

            <div v-else class="task-detail">
              <div class="kv-row">
                <span>Status Task</span>
                <span
                  class="status-chip"
                  :class="`chip-${selectedTask.status}`"
                >
                  {{ selectedTask.status }}
                </span>
              </div>

              <div
                v-if="formatDuration(selectedTask.started_at, selectedTask.completed_at)"
                class="kv-row"
              >
                <span>Durasi</span>
                <span>
                  {{ formatDuration(selectedTask.started_at, selectedTask.completed_at) }}
                </span>
              </div>

              <div v-if="selectedTask.error_message" class="error-banner">
                {{ selectedTask.error_message }}
              </div>

              <!-- Content Analyze preview -->
              <section
                v-if="selectedAgent === 'content_analyze'"
                class="strategy-previews"
              >
                <h3>Strategi Konten per Platform</h3>

                <template v-if="platformStrategies">
                  <div
                    v-for="(strategy, platform) in platformStrategies"
                    :key="platform"
                    class="copy-box"
                  >
                    <strong>{{ String(platform).toUpperCase() }}</strong>

                    <div class="kv-row">
                      <span>Format Konten</span>
                      <strong>
                        {{
                          displayValue(
                            strategy?.content_format ??
                            strategy?.format ??
                            strategy?.mode
                          )
                        }}
                      </strong>
                    </div>

                    <div class="kv-row">
                      <span>Target Audiens</span>
                      <span>
                        {{
                          displayValue(
                            strategy?.target_audience ??
                            strategy?.audience
                          )
                        }}
                      </span>
                    </div>

                    <div class="kv-row">
                      <span>Angle Konten</span>
                      <span>
                        {{
                          displayValue(
                            strategy?.content_angle ??
                            strategy?.angle
                          )
                        }}
                      </span>
                    </div>

                    <div class="kv-row">
                      <span>Perlu Desain</span>
                      <strong>
                        {{ strategy?.design_required ? 'Ya' : 'Tidak' }}
                      </strong>
                    </div>

                    <div class="kv-row">
                      <span>Perlu Video</span>
                      <strong>
                        {{ strategy?.video_required ? 'Ya' : 'Tidak' }}
                      </strong>
                    </div>

                    <div
                      v-if="strategy?.slide_count"
                      class="kv-row"
                    >
                      <span>Jumlah Slide</span>
                      <strong>{{ strategy.slide_count }}</strong>
                    </div>

                    <div
                      v-if="strategy?.hook"
                      class="strategy-field"
                    >
                      <span>Hook</span>
                      <p>{{ strategy.hook }}</p>
                    </div>

                    <div
                      v-if="strategy?.story"
                      class="strategy-field"
                    >
                      <span>Alur Cerita</span>
                      <p>{{ strategy.story }}</p>
                    </div>

                    <div
                      v-if="strategy?.visual_direction"
                    class="strategy-field"
                    >
                      <span>Arah Visual</span>
                      <p>{{ strategy.visual_direction }}</p>
                    </div>

                    <div
                      v-if="strategy?.strategy"
                      class="strategy-field"
                    >
                      <span>Strategi</span>
                      <p>{{ strategy.strategy }}</p>
                    </div>

                    <div
                      v-if="strategy?.reason || strategy?.rationale"
                      class="strategy-field"
                    >
                      <span>Alasan Pemilihan Format</span>
                      <p>{{ strategy.reason || strategy.rationale }}</p>
                    </div>
                  </div>

                  <div class="copy-box production-box">
                    <strong>PRODUCTION REQUIREMENTS</strong>

                    <div class="strategy-field">
                      <span>Platform yang Membutuhkan Desain</span>
                      <p>
                        {{
                          displayValue(
                            productionRequirements.design_platforms
                          )
                        }}
                      </p>
                    </div>

                    <div class="strategy-field">
                      <span>Platform yang Membutuhkan Video</span>
                      <p>
                        {{
                          displayValue(
                            productionRequirements.video_platforms
                          )
                        }}
                      </p>
                    </div>

                    <div class="strategy-field">
                      <span>Platform Text Only</span>
                      <p>
                        {{
                          displayValue(
                            productionRequirements.text_only_platforms
                          )
                        }}
                      </p>
                    </div>
                  </div>
                </template>

                <div v-else class="empty-inspector">
                  <strong>platform_strategy belum ditemukan.</strong>
                  <p>
                    Data output berhasil dibaca, tetapi field
                    <code>platform_strategy</code> tidak ditemukan pada
                    struktur output yang diterima frontend.
                  </p>
                  <p>
                    Buka Raw Output JSON di bawah untuk memeriksa struktur
                    data dari backend.
                  </p>
                </div>
              </section>

              <!-- Design images preview -->
              <div
                v-if="selectedAgent === 'design' && imageAssets.length"
                class="asset-previews"
              >
                <h3>Hasil Render Desain</h3>

                <div
                  v-for="asset in imageAssets"
                  :key="asset.id"
                  class="asset-card"
                >
                  <div class="asset-head">
                    <strong>{{ asset.platform }}</strong>
                    <span>{{ asset.aspect_ratio }} · {{ asset.status }}</span>
                  </div>

                  <img
                    v-if="asset.image_url"
                    :src="asset.image_url"
                    :alt="asset.title || asset.platform"
                  />
                </div>
              </div>

              <!-- Copywriter preview -->
              <div
                v-if="selectedAgent === 'copywriter' && selectedTask.output_data"
                class="copy-previews"
              >
                <h3>Preview Caption</h3>

                <div
                  v-for="platform in ['threads', 'instagram', 'facebook']"
                  :key="platform"
                  class="copy-box"
                >
                  <strong>{{ platform.toUpperCase() }}</strong>
                  <p>
                    {{ selectedTask.output_data[platform]?.caption || 'Belum tersedia.' }}
                  </p>
                  <small>
                    {{ selectedTask.output_data[platform]?.cta || '' }}
                  </small>
                </div>
              </div>

              <!-- Quality preview -->
              <div
                v-if="
                  selectedAgent === 'quality' &&
                  selectedTask.output_data?.decision
                "
                class="copy-box"
              >
                <strong>
                  Keputusan QA:
                  {{ selectedTask.output_data.decision }}
                  (Skor: {{ selectedTask.output_data.score ?? '-' }})
                </strong>

                <p>{{ selectedTask.output_data.summary }}</p>
              </div>

              <!-- Publishing preview -->
              <div
                v-if="selectedAgent === 'publishing' && publishingJobs.length"
                class="task-list"
              >
                <h3>Antrean Publishing</h3>

                <div
                  v-for="job in publishingJobs"
                  :key="job.id"
                  class="task-item"
                >
                  <strong>{{ job.platform.toUpperCase() }}</strong>

                  <span
                    class="status-chip"
                    :class="`chip-${job.status}`"
                  >
                    {{ job.status }}
                  </span>
                </div>

                <RouterLink to="/approval" class="launch-btn link-btn">
                  Kelola Approval &amp; Publish Threads
                </RouterLink>
              </div>

              <details
                v-if="
                  selectedTask.output_data &&
                  Object.keys(selectedTask.output_data).length
                "
                class="raw-json"
              >
                <summary>Lihat Raw Output JSON</summary>
                <pre>{{ JSON.stringify(selectedTask.output_data, null, 2) }}</pre>
              </details>
            </div>
          </template>
        </div>
      </aside>
    </section>
  </main>
</template>

<style scoped>
.office-page {
  min-height: 100vh;
  padding: 28px;
  background: #0f172a;
  color: #f1f5f9;
}

.office-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 22px;
}

.eyebrow {
  color: #94a3b8;
  font-size: 11px;
  letter-spacing: 1.8px;
  font-weight: 700;
  margin: 0;
}

h1 {
  margin: 6px 0;
  font-size: 28px;
}

h2 {
  margin: 6px 0 8px;
  font-size: 19px;
}

h3 {
  margin: 16px 0 8px;
  font-size: 14px;
  color: #cbd5e1;
}

.subtitle,
.inspector-desc {
  color: #94a3b8;
  font-size: 13px;
  margin: 0;
}

.header-badges {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.autofollow-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 11px;
  border-radius: 999px;
  background: #1e293b;
  border: 1px solid #334155;
  color: #cbd5e1;
  font-size: 12px;
  cursor: pointer;
}

.autofollow-toggle input {
  width: auto;
  margin: 0;
}

.live-activity-text {
  font-size: 12px;
  color: #93c5fd;
}

.live-pill {
  padding: 8px 12px;
  border-radius: 999px;
  background: #1e293b;
  border: 1px solid #334155;
  color: #94a3b8;
  font-size: 12px;
  font-weight: 600;
}

.live-pill.active {
  border-color: #22c55e;
  color: #86efac;
  background: rgba(20, 83, 45, 0.45);
}

.nav-cta {
  padding: 9px 14px;
  border-radius: 8px;
  background: #1e293b;
  border: 1px solid #475569;
  color: #e2e8f0;
  text-decoration: none;
  font-size: 13px;
  font-weight: 600;
}

.nav-cta:hover {
  background: #334155;
}

.control-bar {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  padding: 18px;
  background: #1e293b;
  border: 1px solid #334155;
  border-radius: 12px;
  margin-bottom: 18px;
}

.control-group {
  display: flex;
  align-items: flex-end;
  gap: 12px;
}

.control-group label {
  flex: 1;
  margin: 0;
  display: grid;
  gap: 6px;
  color: #cbd5e1;
  font-size: 12px;
}

.control-group select {
  min-width: 0;
  background: #0f172a;
  color: #f8fafc;
  border: 1px solid #475569;
  border-radius: 8px;
  padding: 10px 12px;
}

.launch-btn {
  padding: 11px 16px;
  border: none;
  border-radius: 8px;
  background: #2563eb;
  color: white;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.launch-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.launch-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.daily-btn {
  padding: 11px 14px;
  border: 1px solid #0ea5e9;
  border-radius: 8px;
  background: rgba(14, 165, 233, 0.16);
  color: #7dd3fc;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.daily-btn:hover:not(:disabled) {
  background: rgba(14, 165, 233, 0.28);
}

.daily-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.link-btn {
  display: inline-block;
  margin-top: 10px;
  text-decoration: none;
  text-align: center;
}

.secondary-btn {
  padding: 11px 14px;
  border: 1px solid #475569;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  cursor: pointer;
}

.notice-banner {
  margin-bottom: 14px;
  padding: 12px 16px;
  border-radius: 8px;
  background: #14532d;
  border: 1px solid #22c55e;
  color: #dcfce7;
  font-size: 13px;
}

.error-banner {
  margin-bottom: 14px;
  padding: 12px 16px;
  border-radius: 8px;
  background: #7f1d1d;
  color: #fee2e2;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.run-progress-strip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  padding: 14px 18px;
  background: #1e293b;
  border: 1px solid #334155;
  border-radius: 12px;
  margin-bottom: 18px;
}

.run-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.progress-wrap {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: #cbd5e1;
}

.progress-bar {
  width: 180px;
  height: 8px;
  border-radius: 999px;
  background: #0f172a;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: linear-gradient(90deg, #38bdf8, #22c55e);
  transition: width 0.35s ease;
}

.office-stage {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(320px, 1fr);
  gap: 18px;
  align-items: start;
}

.inspector-panel {
  background: #1e293b;
  border: 1px solid #334155;
  border-radius: 14px;
  overflow: hidden;
}

.inspector-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 10px;
  background: #0f172a;
  border-bottom: 1px solid #334155;
}

.tab-btn {
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: #94a3b8;
  font-size: 12px;
  text-transform: capitalize;
  cursor: pointer;
}

.tab-btn.active {
  background: #2563eb;
  color: white;
}

.inspector-body {
  padding: 18px;
  max-height: 490px;
  overflow-y: auto;
}

.empty-inspector {
  margin-top: 16px;
  padding: 18px;
  border-radius: 10px;
  background: #0f172a;
  color: #94a3b8;
  font-size: 13px;
}

.empty-inspector p {
  margin: 8px 0 0;
  line-height: 1.6;
}

.kv-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 9px 0;
  border-bottom: 1px solid #334155;
  font-size: 13px;
}

.kv-row code {
  font-size: 11px;
  color: #93c5fd;
  overflow-wrap: anywhere;
}

.status-chip {
  padding: 4px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: #334155;
  color: #e2e8f0;
}

.chip-running {
  background: #0369a1;
  color: #e0f2fe;
}

.chip-done,
.chip-completed,
.chip-published,
.chip-approved {
  background: #166534;
  color: #dcfce7;
}

.chip-waiting_approval,
.chip-pending_approval {
  background: #854d0e;
  color: #fef08a;
}

.chip-failed,
.chip-rejected {
  background: #991b1b;
  color: #fee2e2;
}

.task-list {
  display: grid;
  gap: 8px;
  margin-top: 10px;
}

.task-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #0f172a;
  font-size: 13px;
  cursor: pointer;
}

.task-item small {
  margin-left: 6px;
  color: #94a3b8;
}

.approval-callout {
  margin-top: 14px;
  padding: 14px;
  border-radius: 10px;
  background: rgba(245, 158, 11, 0.12);
  border: 1px solid rgba(245, 158, 11, 0.4);
  font-size: 13px;
}

.approval-callout p {
  margin: 0;
  color: #fde68a;
}

.asset-previews,
.copy-previews,
.strategy-previews {
  display: grid;
  gap: 10px;
  margin-top: 14px;
}

.asset-card {
  padding: 10px;
  border-radius: 8px;
  background: #0f172a;
}

.asset-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  margin-bottom: 8px;
}

.asset-card img {
  width: 100%;
  border-radius: 6px;
  display: block;
}

.copy-box {
  margin-top: 10px;
  padding: 12px;
  border-radius: 8px;
  background: #0f172a;
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.copy-box p {
  margin: 6px 0;
  white-space: pre-line;
  color: #e2e8f0;
}

.copy-box small {
  color: #93c5fd;
}

.strategy-field {
  margin-top: 10px;
}

.strategy-field > span {
  display: block;
  color: #93c5fd;
  font-size: 11px;
  font-weight: 700;
  margin-bottom: 4px;
}

.strategy-field p {
  margin: 4px 0 0;
  color: #e2e8f0;
  white-space: pre-line;
  line-height: 1.6;
}

.production-box {
  border: 1px solid #334155;
}

.raw-json {
  margin-top: 14px;
  font-size: 12px;
}

.raw-json summary {
  cursor: pointer;
  color: #93c5fd;
}

.raw-json pre {
  margin-top: 8px;
  padding: 10px;
  border-radius: 8px;
  background: #0b1120;
  color: #cbd5e1;
  overflow-x: auto;
  font-size: 11px;
}

.social-admin-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.target-form {
  display: grid;
  gap: 8px;
  margin-top: 8px;
}

.target-form input,
.target-form textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid #334155;
  background: #1e293b;
  color: #f8fafc;
  font-size: 12px;
}

@media (max-width: 1050px) {
  .control-bar,
  .office-stage {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .office-page {
    padding: 16px;
  }

  .control-group {
    flex-direction: column;
    align-items: stretch;
  }

  .progress-wrap {
    width: 100%;
    flex-wrap: wrap;
  }

  .progress-bar {
    flex: 1;
  }
}
</style>
```