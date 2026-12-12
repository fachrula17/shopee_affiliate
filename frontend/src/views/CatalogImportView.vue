<script setup>
import { ref, computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'

const api = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const items = ref([])
const loading = ref(false)
const importing = ref(false)
const triggeringSlot = ref(false)
const actionId = ref('')
const selectedFile = ref(null)
const fileInputRef = ref(null)

const statusFilter = ref('all')
const searchQuery = ref('')
const notice = ref('')
const error = ref('')

const filteredItems = computed(() => {
  const kw = searchQuery.value.trim().toLowerCase()
  return items.value.filter(item => {
    const matchStatus = statusFilter.value === 'all' || item.status === statusFilter.value
    const matchSearch =
      !kw ||
      (item.name || '').toLowerCase().includes(kw) ||
      (item.shop_name || '').toLowerCase().includes(kw) ||
      (item.external_item_id || '').toLowerCase().includes(kw)
    return matchStatus && matchSearch
  })
})

const stats = computed(() => ({
  total: items.value.length,
  available: items.value.filter(i => i.status === 'available').length,
  pending: items.value.filter(i => i.status === 'pending_approval').length,
  approved: items.value.filter(i => i.status === 'approved' || i.status === 'imported').length
}))

const STATUS_LABELS = {
  available: 'Available',
  pending_approval: 'Menunggu Approval',
  approved: 'Approved',
  imported: 'Approved',
  rejected: 'Ditolak'
}

async function loadCatalog() {
  loading.value = true
  error.value = ''

  try {
    const res = await fetch(`${api}/affiliate-catalog?status=all&limit=250`)
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal memuat katalog Shopee Affiliate.')
    }
    items.value = data.items || []
  } catch (err) {
    error.value = err.message || 'Terjadi kesalahan saat memuat katalog.'
  } finally {
    loading.value = false
  }
}

function handleFileChange(event) {
  selectedFile.value = event.target.files?.[0] || null
  error.value = ''
}

async function uploadCsv() {
  if (!selectedFile.value || importing.value) return
  importing.value = true
  error.value = ''
  notice.value = ''

  try {
    const fd = new FormData()
    fd.append('file', selectedFile.value)

    const res = await fetch(`${api}/affiliate-catalog/import-csv`, {
      method: 'POST',
      body: fd
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal mengimport CSV.')
    }

    notice.value = `Import berhasil: ${data.inserted} produk baru, ${data.updated} diperbarui, ${data.skipped} dilewati.`
    selectedFile.value = null
    if (fileInputRef.value) {
      fileInputRef.value.value = ''
    }
    await loadCatalog()
  } catch (err) {
    error.value = err.message
  } finally {
    importing.value = false
  }
}

function downloadSampleCsv() {
  const sample = [
    'ID Produk,Nama Produk,Harga,Penjualan,Nama Toko,Komisi hingga,Komisi,Link Produk,Link Komisi Ekstra',
    '54518441747,"Contoh Produk Gamis Elegan","138,3RB",1RB+,Toko Contoh,"11,5%",Rp15.210,https://shopee.co.id/product/123/54518441747,https://s.shopee.co.id/contoh'
  ].join('\n')

  const blob = new Blob(['\uFEFF' + sample], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = 'template-shopee-affiliate.csv'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function triggerSlot(slot = 'manual') {
  if (triggeringSlot.value) return
  triggeringSlot.value = true
  error.value = ''
  notice.value = ''

  try {
    const res = await fetch(`${api}/automation/run-research-slot`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot, max_products: 3 })
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal memilih 3 produk rekomendasi.')
    }

    if (data.selected_count === 0) {
      notice.value = data.message || 'Belum ada produk baru memenuhi kriteria (penjualan > 100, ada komisi).'
    } else {
      notice.value = `${data.selected_count} produk dipilih Research Agent & ${data.notifications_sent} approval dikirim ke Telegram.`
    }
    await loadCatalog()
  } catch (err) {
    error.value = err.message
  } finally {
    triggeringSlot.value = false
  }
}

async function approveItem(item) {
  actionId.value = item.id
  error.value = ''
  notice.value = ''

  try {
    const res = await fetch(`${api}/affiliate-catalog/${item.id}/approve`, { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menyetujui produk.')
    }
    notice.value = `"${item.name}" disetujui & masuk ke antrean Copywriter/Virtual Office 3D!`
    await loadCatalog()
  } catch (err) {
    error.value = err.message
  } finally {
    actionId.value = ''
  }
}

async function rejectItem(item) {
  if (!confirm(`Tolak "${item.name}"? Data di katalog, tabel produk, dan file gambar terkait akan dihapus permanen.`)) {
    return
  }

  actionId.value = item.id
  error.value = ''
  notice.value = ''

  try {
    const res = await fetch(`${api}/affiliate-catalog/${item.id}/reject`, { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menolak produk.')
    }
    notice.value = data.message || `"${item.name}" ditolak dan seluruh data/gambar terkait telah dihapus.`
    await loadCatalog()
  } catch (err) {
    error.value = err.message
  } finally {
    actionId.value = ''
  }
}

async function deleteItem(item) {
  if (!confirm(`Hapus "${item.name}" dari katalog?`)) return
  actionId.value = item.id
  error.value = ''

  try {
    const res = await fetch(`${api}/affiliate-catalog/${item.id}`, { method: 'DELETE' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      throw new Error(data.detail || 'Gagal menghapus item.')
    }
    await loadCatalog()
  } catch (err) {
    error.value = err.message
  } finally {
    actionId.value = ''
  }
}

function formatRupiah(value) {
  if (value == null) return '-'
  return 'Rp' + Number(value).toLocaleString('id-ID')
}

onMounted(loadCatalog)
</script>

<template>
  <main class="catalog-page">
    <header class="page-header">
      <div>
        <p class="eyebrow">SHOPEE AFFILIATE / CATALOG IMPORT</p>
        <h1>Katalog Produk Shopee Affiliate</h1>
        <p class="subtitle">
          Import list CSV Shopee Affiliate Anda. Research &amp; Publish berjalan 5 slot sehari (08:00, 12:00, 16:00, 18:00, 20:00 WIB) dengan approval Telegram.
        </p>
      </div>

      <div class="header-actions">
        <RouterLink to="/office" class="secondary-link">
          Virtual Office 3D →
        </RouterLink>
        <button class="secondary-btn" :disabled="loading" @click="loadCatalog">
          {{ loading ? 'Memuat...' : '↻ Refresh' }}
        </button>
      </div>
    </header>

    <section class="stats-grid">
      <article class="stat-card">
        <span>Total Katalog</span>
        <strong>{{ stats.total }}</strong>
      </article>
      <article class="stat-card">
        <span>Available</span>
        <strong>{{ stats.available }}</strong>
      </article>
      <article class="stat-card">
        <span>Menunggu Approval</span>
        <strong>{{ stats.pending }}</strong>
      </article>
      <article class="stat-card">
        <span>Approved</span>
        <strong>{{ stats.approved }}</strong>
      </article>
    </section>

    <div v-if="notice" class="notice-banner">{{ notice }}</div>
    <div v-if="error" class="error-banner">{{ error }}</div>

    <section class="upload-panel">
      <div class="panel-top">
        <div>
          <h2>Upload CSV Shopee Affiliate</h2>
          <p class="hint-text">
            Mendukung format kolom: <code>ID Produk, Nama Produk, Harga, Penjualan, Nama Toko, Komisi hingga, Komisi, Link Produk, Link Komisi Ekstra</code>.
          </p>
        </div>

        <div class="top-buttons">
          <button type="button" class="secondary-btn" @click="downloadSampleCsv">
            Download Template CSV
          </button>
          <button
            type="button"
            class="accent-btn"
            :disabled="triggeringSlot"
            @click="triggerSlot('manual')"
          >
            {{ triggeringSlot ? 'Memilih 3 Produk...' : '🤖 Research 3 Produk → Telegram' }}
          </button>
        </div>
      </div>

      <div class="upload-row">
        <input
          ref="fileInputRef"
          type="file"
          accept=".csv,text/csv"
          class="file-input"
          @change="handleFileChange"
        />

        <button
          type="button"
          class="primary-btn"
          :disabled="!selectedFile || importing"
          @click="uploadCsv"
        >
          {{ importing ? 'Mengimport CSV...' : 'Import CSV ke Katalog' }}
        </button>
      </div>
    </section>

    <section class="list-panel">
      <div class="filter-bar">
        <input
          v-model="searchQuery"
          type="search"
          placeholder="Cari nama produk, toko, atau ID Produk..."
          class="search-input"
        />

        <select v-model="statusFilter" class="status-select">
          <option value="all">Semua Status ({{ items.length }})</option>
          <option value="available">Available</option>
          <option value="pending_approval">Menunggu Approval</option>
          <option value="approved">Approved</option>
          <option value="rejected">Ditolak</option>
        </select>
      </div>

      <div v-if="loading" class="empty-box">Memuat data katalog...</div>
      <div v-else-if="!filteredItems.length" class="empty-box">
        Belum ada produk di katalog yang cocok. Upload file CSV Shopee Affiliate Anda di atas.
      </div>

      <div v-else class="catalog-list">
        <article v-for="item in filteredItems" :key="item.id" class="catalog-card">
          <div class="card-main">
            <div class="card-badges">
              <span class="status-pill" :class="`st-${item.status}`">
                {{ STATUS_LABELS[item.status] || item.status }}
              </span>
              <span v-if="item.extra_commission" class="meta-pill">Komisi Ekstra</span>
              <span v-if="item.batch_slot" class="meta-pill">Slot {{ item.batch_slot }}</span>
              <span v-if="item.shop_name" class="shop-tag">{{ item.shop_name }}</span>
            </div>

            <h3>{{ item.name }}</h3>

            <div class="metrics-row">
              <span>Harga: <strong>{{ formatRupiah(item.price) }}</strong></span>
              <span>Terjual: <strong>{{ item.sold_count ?? '-' }}</strong></span>
              <span>Komisi: <strong>{{ formatRupiah(item.commission) }}</strong>
                <template v-if="item.commission_rate"> ({{ item.commission_rate }}%)</template>
              </span>
              <span v-if="item.rating != null">Rating: <strong>{{ item.rating }}</strong></span>
            </div>

            <a :href="item.affiliate_url" target="_blank" rel="noopener noreferrer" class="aff-link">
              {{ item.affiliate_url }}
            </a>
          </div>

          <div class="card-actions">
            <button
              v-if="item.status === 'pending_approval' || item.status === 'available'"
              type="button"
              class="approve-btn"
              :disabled="actionId === item.id"
              @click="approveItem(item)"
            >
              ✓ Setujui &amp; Proses
            </button>

            <button
              v-if="item.status === 'pending_approval' || item.status === 'available' || item.status === 'approved'"
              type="button"
              class="reject-btn"
              :disabled="actionId === item.id"
              @click="rejectItem(item)"
            >
              ✕ Tolak &amp; Hapus
            </button>

            <button
              type="button"
              class="delete-btn"
              :disabled="actionId === item.id"
              @click="deleteItem(item)"
            >
              Hapus
            </button>
          </div>
        </article>
      </div>
    </section>
  </main>
</template>

<style scoped>
.catalog-page {
  min-height: 100vh;
  padding: 28px;
  background: #0f172a;
  color: #f1f5f9;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 24px;
}

.eyebrow {
  margin: 0;
  color: #94a3b8;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 1.8px;
}

h1 {
  margin: 6px 0;
  font-size: 28px;
}

h2 {
  margin: 0 0 6px;
  font-size: 19px;
}

.subtitle,
.hint-text {
  margin: 0;
  color: #94a3b8;
  font-size: 13px;
}

.hint-text code {
  color: #93c5fd;
  font-size: 12px;
}

.header-actions,
.top-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.secondary-link {
  padding: 10px 14px;
  border-radius: 8px;
  border: 1px solid #475569;
  background: #1e293b;
  color: #e2e8f0;
  text-decoration: none;
  font-size: 13px;
  font-weight: 600;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 20px;
}

.stat-card {
  padding: 18px;
  background: #1e293b;
  border: 1px solid #334155;
  border-radius: 12px;
}

.stat-card span {
  display: block;
  font-size: 12px;
  color: #94a3b8;
}

.stat-card strong {
  display: block;
  margin-top: 8px;
  font-size: 26px;
}

.notice-banner {
  margin-bottom: 16px;
  padding: 13px 16px;
  border-radius: 8px;
  background: #14532d;
  border: 1px solid #22c55e;
  color: #dcfce7;
  font-size: 13px;
}

.error-banner {
  margin-bottom: 16px;
  padding: 13px 16px;
  border-radius: 8px;
  background: #7f1d1d;
  color: #fee2e2;
  font-size: 13px;
}

.upload-panel,
.list-panel {
  padding: 20px;
  background: #1e293b;
  border: 1px solid #334155;
  border-radius: 12px;
  margin-bottom: 20px;
}

.panel-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 14px;
  margin-bottom: 18px;
}

.upload-row {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
}

.file-input {
  flex: 1;
  min-width: 240px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px dashed #475569;
  background: #0f172a;
  color: #e2e8f0;
}

.primary-btn,
.accent-btn,
.secondary-btn,
.approve-btn,
.reject-btn,
.delete-btn {
  padding: 10px 14px;
  border-radius: 8px;
  border: none;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.primary-btn {
  background: #2563eb;
  color: white;
}

.accent-btn {
  background: rgba(14, 165, 233, 0.2);
  border: 1px solid #0ea5e9;
  color: #7dd3fc;
}

.secondary-btn {
  background: #0f172a;
  border: 1px solid #475569;
  color: #e2e8f0;
}

.approve-btn {
  background: #176b45;
  color: white;
}

.reject-btn {
  background: #8b3038;
  color: white;
}

.delete-btn {
  background: #334155;
  color: #cbd5e1;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}

.search-input,
.status-select {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #475569;
  background: #0f172a;
  color: #f8fafc;
}

.search-input {
  flex: 1;
  min-width: 220px;
}

.status-select {
  min-width: 200px;
}

.empty-box {
  padding: 28px;
  text-align: center;
  color: #94a3b8;
  background: #0f172a;
  border-radius: 10px;
}

.catalog-list {
  display: grid;
  gap: 12px;
}

.catalog-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  padding: 16px;
  border-radius: 10px;
  background: #0f172a;
  border: 1px solid #334155;
}

.card-main {
  flex: 1;
  min-width: 260px;
}

.card-badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.status-pill,
.meta-pill {
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.st-available {
  background: #1e3a8a;
  color: #bfdbfe;
}

.st-pending_approval {
  background: #854d0e;
  color: #fef08a;
}

.st-imported,
.st-approved {
  background: #166534;
  color: #dcfce7;
}

.st-rejected {
  background: #7f1d1d;
  color: #fecaca;
}

.meta-pill {
  background: #334155;
  color: #cbd5e1;
}

.shop-tag {
  font-size: 12px;
  color: #94a3b8;
}

.card-main h3 {
  margin: 0 0 8px;
  font-size: 15px;
  line-height: 1.4;
}

.metrics-row {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 12px;
  color: #94a3b8;
  margin-bottom: 8px;
}

.metrics-row strong {
  color: #f8fafc;
}

.aff-link {
  font-size: 12px;
  color: #60a5fa;
  overflow-wrap: anywhere;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

@media (max-width: 720px) {
  .catalog-page {
    padding: 16px;
  }

  .stats-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
