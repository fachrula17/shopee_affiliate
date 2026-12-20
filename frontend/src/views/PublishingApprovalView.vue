
<script setup>
import { ref, computed, onMounted } from 'vue'
import {
  resolveApiBase,
  parseJsonResponse,
  publishFacebookJobRequest,
  publishApprovedFacebookBatch,
} from '../services/facebookApi'


const api = resolveApiBase()

const jobs = ref([])
const loading = ref(false)
const error = ref('')
const notice = ref('')
const publishingJobId = ref('')
const batchPublishing = ref(false)


const selectedPlatform = ref('all')
const selectedStatus = ref('all')
const searchQuery = ref('')


const copiedJobId = ref('')

async function copyCaption(job) {
  try {
    await navigator.clipboard.writeText(job.caption || '')
    copiedJobId.value = job.id

    setTimeout(() => {
      if (copiedJobId.value === job.id) {
        copiedJobId.value = ''
      }
    }, 2000)
  } catch (err) {
    error.value = 'Gagal menyalin caption. Periksa izin clipboard browser.'
  }
}


const filteredJobs = computed(() => {
  return jobs.value.filter(job => {
    const matchPlatform =
      selectedPlatform.value === 'all' ||
      job.platform === selectedPlatform.value

    const matchStatus =
      selectedStatus.value === 'all' ||
      job.status === selectedStatus.value

    const keyword = searchQuery.value.toLowerCase().trim()

    const matchSearch =
      !keyword ||
      (job.caption || '').toLowerCase().includes(keyword) ||
      (job.id || '').toLowerCase().includes(keyword)

    return matchPlatform && matchStatus && matchSearch
  })
})


const platformName = {
  threads: 'Threads',
  instagram: 'Instagram',
  facebook: 'Facebook'
}

const statusName = {
  pending_approval: 'Menunggu Approval',
  approved: 'Disetujui',
  rejected: 'Ditolak',
  publishing: 'Sedang Diproses',
  published: 'Berhasil Dipublikasikan',
  failed: 'Gagal',
  cancelled: 'Dibatalkan'
}

async function loadJobs() {
  loading.value = true
  error.value = ''

  try {
    const response = await fetch(`${api}/publishing/approvals`)

    const data = await parseJsonResponse(response, 'Gagal mengambil data approval')
    jobs.value = data.jobs || []
  } catch (err) {
    error.value = err.message
  } finally {
    loading.value = false
  }
}


async function processApproval(job, action) {
  const actionName = action === 'approve' ? 'menyetujui' : 'menolak'

  if (!confirm(`Yakin ingin ${actionName} job ini?`)) {
    return
  }

  error.value = ''

  try {
    const response = await fetch(
      `${api}/publishing/approvals/${job.id}/${action}`,
      {
        method: 'POST'
      }
    )

    const data = await response.json()

    if (!response.ok) {
      throw new Error(data.detail || `Gagal ${actionName} job.`)
    }

    job.status = action === 'approve' ? 'approved' : 'rejected'

    if (data.job?.approved_at) {
      job.approved_at = data.job.approved_at
    }

  } catch (err) {
    error.value = err.message
  }
}

const approvedThreadsCount = computed(() => {
  return jobs.value.filter(
    j => j.platform === 'threads' && j.status === 'approved'
  ).length
})

const approvedFacebookCount = computed(() => {
  return jobs.value.filter(
    j => j.platform === 'facebook' && j.status === 'approved'
  ).length
})

async function publishThreadsJob(job, allowRetry = false) {
  const label = allowRetry ? 'mencoba publish ulang' : 'mempublikasikan'
  if (!confirm(`Yakin ingin ${label} job Threads ini sekarang?`)) {
    return
  }

  publishingJobId.value = job.id
  error.value = ''
  notice.value = ''

  try {
    const response = await fetch(`${api}/publishing/jobs/${job.id}/publish`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ allow_retry: allowRetry })
    })

    const data = await response.json().catch(() => ({}))

    if (!response.ok) {
      throw new Error(data.detail || 'Gagal mempublikasikan ke Threads.')
    }

    notice.value = data.permalink
      ? `Berhasil dipublikasikan ke Threads: ${data.permalink}`
      : `Berhasil dipublikasikan ke Threads (Post ID: ${data.platform_post_id}).`

    await loadJobs()
  } catch (err) {
    error.value = err.message
    await loadJobs()
  } finally {
    publishingJobId.value = ''
  }
}

async function publishAllApprovedThreads() {
  if (!approvedThreadsCount.value || batchPublishing.value) return
  if (!confirm(`Publish ${approvedThreadsCount.value} job Threads yang sudah disetujui?`)) {
    return
  }

  batchPublishing.value = true
  error.value = ''
  notice.value = ''

  try {
    const response = await fetch(`${api}/publishing/threads/process-approved`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ limit: 10 })
    })

    const data = await response.json().catch(() => ({}))

    if (!response.ok) {
      throw new Error(data.detail || 'Gagal memproses antrean Threads.')
    }

    notice.value = `Proses Threads selesai: ${data.published_count} berhasil, ${data.failed_count} gagal.`
    if (data.failed_count > 0 && data.failed?.[0]?.error) {
      error.value = `Sebagian gagal: ${data.failed[0].error}`
    }

    await loadJobs()
  } catch (err) {
    error.value = err.message
  } finally {
    batchPublishing.value = false
  }
}

async function publishFacebookJob(job, allowRetry = false) {
  const label = allowRetry ? 'mencoba publish ulang' : 'mempublikasikan'
  if (!confirm(`Yakin ingin ${label} job Facebook ini sekarang?`)) {
    return
  }

  publishingJobId.value = job.id
  error.value = ''
  notice.value = ''

  try {
    const data = await publishFacebookJobRequest(job.id, allowRetry)
    notice.value = data.permalink
      ? `Berhasil dipublikasikan ke Facebook: ${data.permalink}`
      : `Berhasil dipublikasikan ke Facebook (Post ID: ${data.platform_post_id}).`
    await loadJobs()
  } catch (err) {
    error.value = err.message
    await loadJobs()
  } finally {
    publishingJobId.value = ''
  }
}

async function publishAllApprovedFacebook() {
  if (!approvedFacebookCount.value || batchPublishing.value) return
  if (!confirm(`Publish ${approvedFacebookCount.value} job Facebook yang sudah disetujui?`)) {
    return
  }

  batchPublishing.value = true
  error.value = ''
  notice.value = ''

  try {
    const data = await publishApprovedFacebookBatch(10)
    notice.value = `Proses Facebook selesai: ${data.published_count} berhasil, ${data.failed_count} gagal.`
    if (data.failed_count > 0 && data.failed?.[0]?.error) {
      error.value = `Sebagian gagal: ${data.failed[0].error}`
    }
    await loadJobs()
  } catch (err) {
    error.value = err.message
  } finally {
    batchPublishing.value = false
  }
}

function formatDate(value) {
  if (!value) return '-'

  return new Date(value).toLocaleString('id-ID', {
    dateStyle: 'medium',
    timeStyle: 'short'
  })
}

onMounted(loadJobs)
</script>

<template>
  <main class="approval-page">
    <header class="page-header">
      <div>
        <p class="eyebrow">PUBLISHING CENTER / 01</p>
        <h1>Publishing Approval</h1>
        <p class="subtitle">
          Monitor seluruh konten yang diproses oleh Publishing Agent.
        </p>
      </div>

      <div class="header-actions">
        <button
          v-if="approvedThreadsCount > 0"
          class="publish-btn"
          @click="publishAllApprovedThreads"
          :disabled="batchPublishing || loading"
        >
          {{
            batchPublishing
              ? 'Mempublikasikan...'
              : `Publish ${approvedThreadsCount} Threads Approved`
          }}
        </button>

        <button
          v-if="approvedFacebookCount > 0"
          class="publish-btn"
          @click="publishAllApprovedFacebook"
          :disabled="batchPublishing || loading"
        >
          {{
            batchPublishing
              ? 'Mempublikasikan...'
              : `Publish ${approvedFacebookCount} Facebook Approved`
          }}
        </button>

        <button class="refresh-btn" @click="loadJobs" :disabled="loading">
          {{ loading ? 'Memuat...' : '↻ Refresh Data' }}
        </button>
      </div>
    </header>

    <div v-if="notice" class="notice-banner">
      {{ notice }}
    </div>

    <section class="stats">
      <article class="stat-card">
        <span>Total Jobs</span>
        <strong>{{ jobs.length }}</strong>
      </article>

      <article class="stat-card">
        <span>Pending Approval</span>
        <strong>
          {{ jobs.filter(j => j.status === 'pending_approval').length }}
        </strong>
      </article>

      <article class="stat-card">
        <span>Approved</span>
        <strong>
          {{ jobs.filter(j => j.status === 'approved').length }}
        </strong>
      </article>

      <article class="stat-card">
        <span>Published</span>
        <strong>
          {{ jobs.filter(j => j.status === 'published').length }}
        </strong>
      </article>
    </section>
    
    <section class="jobs-section">
    <div class="section-heading">
        <div>
        <p class="eyebrow">CONTENT QUEUE</p>
        <h2>Publishing Jobs</h2>
        </div>
        <span>{{ filteredJobs.length }} / {{ jobs.length }} records</span>
    </div>

    <div class="filter-panel">
        <input
        v-model="searchQuery"
        type="text"
        placeholder="Cari caption atau Job ID..."
        class="filter-input search-input"
        />

        <select v-model="selectedPlatform" class="filter-input">
        <option value="all">Semua Platform</option>
        <option value="threads">Threads</option>
        <option value="instagram">Instagram</option>
        <option value="facebook">Facebook</option>
        </select>

        <select v-model="selectedStatus" class="filter-input">
        <option value="all">Semua Status</option>
        <option value="pending_approval">Pending Approval</option>
        <option value="approved">Approved</option>
        <option value="rejected">Rejected</option>
        <option value="published">Published</option>
        <option value="failed">Failed</option>
        </select>

        <button
        class="reset-btn"
        @click="
            selectedPlatform = 'all';
            selectedStatus = 'all';
            searchQuery = ''
        "
        >
        Reset
        </button>
    </div>

    <p class="filter-count">
        Menampilkan {{ filteredJobs.length }} dari {{ jobs.length }} jobs
    </p>

    <div v-if="loading" class="message">
        Mengambil data dari Supabase...
    </div>

    <div v-else-if="error" class="message error">
        {{ error }}
    </div>

    <div v-else-if="jobs.length === 0" class="message">
        Belum ada publishing jobs.
    </div>

    <div v-else-if="filteredJobs.length === 0" class="message">
        Tidak ada jobs yang cocok dengan filter.
    </div>

    <div v-else class="job-list jobs-grid">
        <article
        v-for="job in filteredJobs"
        :key="job.id"
        class="job-card"
        >
          <div class="job-top">
              <div>
              <span class="platform">
                  {{ platformName[job.platform] || job.platform }}
              </span>
              <span class="media-type">{{ job.media_type }}</span>
              </div>

              <span class="status" :class="job.status">
              {{ statusName[job.status] || job.status }}
              </span>
          </div>

          <div v-if="job.image_url" class="media-preview">
            <img
              :src="job.image_url"
              :alt="`Preview gambar ${platformName[job.platform] || job.platform}`"
              loading="lazy"
            />
          </div>

          <div v-else-if="job.media_path" class="media-unavailable">
            Preview gambar belum tersedia.
          </div>

          <p class="caption">{{ job.caption }}</p>

          <div class="job-meta">
              <span>Dibuat: {{ formatDate(job.created_at) }}</span>
              <span v-if="job.approved_at">
              Approval: {{ formatDate(job.approved_at) }}
              </span>
              <span v-if="job.published_at">
              Published: {{ formatDate(job.published_at) }}
              </span>
              <span v-if="job.platform_post_id">
              Post ID: {{ job.platform_post_id }}
              </span>
          </div>

          <p v-if="job.error_message" class="job-error">
            Error: {{ job.error_message }}
          </p>

          <div class="job-footer">
            <span class="job-id">ID: {{ job.id }}</span>

            <div class="job-actions">
              <span v-if="!job.media_path" class="no-media">
                Media belum tersedia
              </span>

              <button
                v-if="job.status === 'pending_approval'"
                class="approve-btn"
                @click="processApproval(job, 'approve')"
              >
                ✓ Setujui
              </button>

              <button
                v-if="job.status === 'pending_approval'"
                class="reject-btn"
                @click="processApproval(job, 'reject')"
              >
                ✕ Tolak
              </button>


              <button
                v-if="job.platform === 'threads' && job.status === 'approved'"
                class="publish-btn"
                :disabled="publishingJobId === job.id || batchPublishing"
                @click="publishThreadsJob(job, false)"
              >
                {{ publishingJobId === job.id ? 'Publishing...' : 'Publish ke Threads' }}
              </button>

              <button
                v-if="job.platform === 'threads' && job.status === 'failed'"
                class="publish-btn"
                :disabled="publishingJobId === job.id || batchPublishing"
                @click="publishThreadsJob(job, true)"
              >
                {{ publishingJobId === job.id ? 'Publishing...' : 'Coba Publish Ulang' }}
              </button>

              <button
                v-if="job.platform === 'facebook' && job.status === 'approved'"
                class="publish-btn"
                :disabled="publishingJobId === job.id || batchPublishing"
                @click="publishFacebookJob(job, false)"
              >
                {{ publishingJobId === job.id ? 'Publishing...' : 'Publish ke Facebook' }}
              </button>

              <button
                v-if="job.platform === 'facebook' && job.status === 'failed'"
                class="publish-btn"
                :disabled="publishingJobId === job.id || batchPublishing"
                @click="publishFacebookJob(job, true)"
              >
                {{ publishingJobId === job.id ? 'Publishing...' : 'Coba Publish Ulang' }}
              </button>

              <button
                class="copy-btn"
                @click="copyCaption(job)"
              >
                {{ copiedJobId === job.id ? '✓ Tersalin' : 'Copy Caption' }}
              </button>
            </div>
          </div>

        </article>
    </div>
    </section>

  </main>
</template>

<style scoped>
.approval-page {
  min-height: 100vh;
  padding: 36px;
  background: #111318;
  color: #f1f2f5;
  font-family: inherit;
}

.page-header,
.section-heading,
.job-top,
.job-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.page-header {
  margin-bottom: 30px;
}

.eyebrow {
  color: #8b91a3;
  font-size: 11px;
  letter-spacing: 2px;
  font-weight: 700;
}

h1 {
  margin: 8px 0;
  font-size: 30px;
}

h2 {
  margin: 5px 0;
  font-size: 21px;
}

.subtitle {
  color: #9298a8;
  font-size: 14px;
}

.refresh-btn {
  padding: 11px 16px;
  border: 1px solid #454b5a;
  border-radius: 8px;
  background: #242936;
  color: white;
  cursor: pointer;
}

.refresh-btn:disabled {
  opacity: .5;
  cursor: wait;
}

.stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
  margin-bottom: 36px;
}

.stat-card {
  padding: 20px;
  background: #1b1f29;
  border: 1px solid #303644;
  border-radius: 10px;
}

.stat-card span {
  display: block;
  color: #a1a7b6;
  font-size: 13px;
}

.stat-card strong {
  display: block;
  margin-top: 12px;
  font-size: 28px;
}

.jobs-section {
  padding: 24px;
  background: #191d26;
  border: 1px solid #303644;
  border-radius: 12px;
}

.section-heading {
  margin-bottom: 20px;
}

.section-heading > span {
  color: #9298a8;
  font-size: 12px;
}

.job-list {
  display: grid;
  gap: 14px;
}

.job-card {
  padding: 20px;
  background: #222733;
  border: 1px solid #363d4c;
  border-radius: 9px;
}

.platform {
  font-weight: 700;
}

.media-type {
  margin-left: 10px;
  color: #9298a8;
  font-size: 12px;
  text-transform: uppercase;
}

.status {
  padding: 6px 10px;
  border-radius: 20px;
  font-size: 11px;
  background: #343a48;
}

.status.pending_approval {
  color: #f5cb76;
  background: #4a3b20;
}

.status.approved {
  color: #82ddb0;
  background: #1e4434;
}

.status.rejected,
.status.failed {
  color: #ff9999;
  background: #4b2929;
}

.status.published {
  color: #91caff;
  background: #203b55;
}

.caption {
  margin: 18px 0;
  color: #d5d8e0;
  font-size: 14px;
  line-height: 1.7;
  white-space: pre-line;
}

.job-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  color: #9298a8;
  font-size: 11px;
}

.job-footer {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #363d4c;
}

.job-id {
  color: #737b8d;
  font-size: 10px;
}

.no-media {
  color: #e8bd75;
  font-size: 11px;
}

.message {
  padding: 30px;
  color: #aab0bd;
  text-align: center;
}

.message.error {
  color: #ff9999;
}

@media (max-width: 700px) {
  .approval-page {
    padding: 20px;
  }

  .page-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .stats {
    grid-template-columns: repeat(2, 1fr);
  }

  .jobs-section {
    padding: 15px;
  }

  .job-top {
    align-items: flex-start;
    flex-direction: column;
  }
}


.job-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.copy-btn {
  padding: 8px 13px;
  border: 1px solid #5364a0;
  border-radius: 7px;
  background: #303d65;
  color: #dce4ff;
  font-size: 11px;
  cursor: pointer;
}

.copy-btn:hover {
  background: #405183;
}

@media (max-width: 700px) {
  .job-footer {
    align-items: flex-start;
    flex-direction: column;
  }

  .job-actions {
    width: 100%;
    justify-content: space-between;
  }
}

.media-preview {
  margin: 16px 0;
  max-width: 420px;
  overflow: hidden;
  border: 1px solid #363d4c;
  border-radius: 10px;
  background: #111318;
}

.media-preview img {
  display: block;
  width: 100%;
  height: auto;
  object-fit: contain;
}

.media-unavailable {
  margin: 12px 0;
  color: #e8bd75;
  font-size: 12px;
}

.jobs-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 18px;
  align-items: start;
}

@media (max-width: 1100px) {
  .jobs-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 700px) {
  .jobs-grid {
    grid-template-columns: 1fr;
  }
}


.approve-btn,
.reject-btn {
  padding: 8px 12px;
  border: none;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.approve-btn {
  background: #176b45;
  color: #ffffff;
}

.reject-btn {
  background: #8b3038;
  color: #ffffff;
}

.approve-btn:hover {
  background: #218557;
}

.reject-btn:hover {
  background: #aa3d47;
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.publish-btn {
  padding: 9px 14px;
  border: none;
  border-radius: 7px;
  background: #2563eb;
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.publish-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.publish-btn:disabled {
  opacity: 0.6;
  cursor: wait;
}

.notice-banner {
  margin-bottom: 20px;
  padding: 14px 18px;
  border-radius: 8px;
  background: #14532d;
  border: 1px solid #22c55e;
  color: #dcfce7;
  font-size: 13px;
}

.job-error {
  margin: 12px 0 0;
  padding: 10px 12px;
  border-radius: 7px;
  background: #4b2929;
  color: #ffb4b4;
  font-size: 12px;
  overflow-wrap: anywhere;
}

</style>
