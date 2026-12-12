
<script setup>
import { ref, computed, onMounted, nextTick } from 'vue'
import { RouterLink } from 'vue-router'

const api = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

const products = ref([])
const contents = ref([])
const loading = ref(false)
const generating = ref(false)
const notice = ref('')
const generatedContent = ref(null)

const emptyForm = () => ({
  name: '',
  affiliate_url: '',
  price: '',
  category: '',
  image_url: '',
  rating: '',
  sold_count: '',
  commission: ''
})

const form = ref(emptyForm())
const editingId = ref(null)

const draft = ref({
  product_id: '',
  tone: 'persuasive'
})

// Content Studio
const studioAssets = ref([])
const studioSourceFilter = ref('all')
const studioLoading = ref(false)
const studioGenerating = ref(false)
const studioFilter = ref('all')
const studioSearch = ref('')
const studioAiGenerating = ref(false)
const studioMode = ref('template')
const analytics = computed(() => {
  return {
    totalProducts: products.value.length,
    totalContents: contents.value.length,
    totalStudio: studioAssets.value.length,

    draft: studioAssets.value.filter(
      item => item.status === 'draft'
    ).length,

    ready: studioAssets.value.filter(
      item => item.status === 'ready'
    ).length,

    done: studioAssets.value.filter(
      item => item.status === 'done'
    ).length
  }
})

const productAnalytics = computed(() => {
  return products.value.map(product => {
    const assets = studioAssets.value.filter(
      asset => asset.product_id === product.id
    )

    const draftCount = assets.filter(
      asset => asset.status === 'draft'
    ).length

    const readyCount = assets.filter(
      asset => asset.status === 'ready'
    ).length

    const doneCount = assets.filter(
      asset => asset.status === 'done'
    ).length

    return {
      id: product.id,
      name: product.name,
      total: assets.length,
      draft: draftCount,
      ready: readyCount,
      done: doneCount,
      progress: assets.length
        ? Math.round(doneCount / assets.length * 100)
        : 0
    }
  })
})


const filteredStudioAssets = computed(() => {
  const keyword = studioSearch.value.trim().toLowerCase()

  return studioAssets.value.filter(asset => {
    const matchesType =
      studioFilter.value === 'all' ||
      asset.content_type === studioFilter.value

    const matchesSource =
      studioSourceFilter.value === 'all' ||
      (studioSourceFilter.value === 'legacy'
        ? !['template', 'gemini_ai'].includes(asset.generation_source)
        : asset.generation_source === studioSourceFilter.value)

    const matchesSearch =
      !keyword ||
      (asset.title || '').toLowerCase().includes(keyword) ||
      (asset.body || '').toLowerCase().includes(keyword)

    return matchesType && matchesSource && matchesSearch
  })
})

// Content Calendar
const schedules = ref([])
const scheduleLoading = ref(false)
const scheduleSaving = ref(false)

const scheduleForm = ref({
  asset_id: '',
  product_id: '',
  scheduled_date: '',
  platform: 'instagram',
  notes: ''
})
const editingScheduleId = ref(null)
const calendarDate = ref(new Date())
const calendarTitle = computed(() => {
  const date = calendarDate.value

  return `${monthNames[date.getMonth()]} ${date.getFullYear()}`
})

const calendarDays = computed(() => {
  const year = calendarDate.value.getFullYear()
  const month = calendarDate.value.getMonth()

  const firstDay = new Date(year, month, 1).getDay()
  const totalDays = new Date(year, month + 1, 0).getDate()

  const cells = []

  for (let i = 0; i < firstDay; i++) {
    cells.push(null)
  }

  for (let day = 1; day <= totalDays; day++) {
    const dateKey = [
      year,
      String(month + 1).padStart(2, '0'),
      String(day).padStart(2, '0')
    ].join('-')

    cells.push({
      day,
      dateKey,
      schedules: schedules.value.filter(
        item => item.scheduled_date === dateKey
      )
    })
  }

  return cells
})

const monthNames = [
  'Januari', 'Februari', 'Maret', 'April',
  'Mei', 'Juni', 'Juli', 'Agustus',
  'September', 'Oktober', 'November', 'Desember'
]

const weekDays = [
  'Min', 'Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab'
]

const editingAssetId = ref(null)

const assetForm = ref({
  title: '',
  body: ''
})

const assetSaving = ref(false)

// AI Image Studio
const imageAssets = ref([])
const imageLoading = ref(false)
const imageCreating = ref(false)
const selectedImageFiles = ref({})
const uploadingImageId = ref(null)

const imageForm = ref({
  product_id: '',
  platform: 'facebook',
  aspect_ratio: '1:1',
  title: '',
  ai_prompt: ''
})

const socialStatuses = ref({})

async function loadSocialStatuses() {
  try {
    const res = await fetch(`${api}/social-accounts/status`)
    if (!res.ok) return
    const data = await res.json()
    socialStatuses.value = data.platforms || {}
  } catch {
    // ignore optional status check
  }
}

async function load() {
  loading.value = true

  try {
    const [p, c] = await Promise.all([
      fetch(`${api}/products`),
      fetch(`${api}/contents`)
    ])

    if (!p.ok || !c.ok) {
      throw new Error('Gagal mengambil data dari backend.')
    }

    products.value = await p.json()
    contents.value = await c.json()

  } catch (e) {
    notice.value = e.message || 'Gagal memuat data.'
  } finally {
    loading.value = false
  }
}

async function saveProduct() {
  if (!form.value.name || !form.value.affiliate_url) return

  try {
    const payload = {
      name: form.value.name,
      affiliate_url: form.value.affiliate_url,
      category: form.value.category || null,
      image_url: form.value.image_url || null,
      price: form.value.price !== '' && form.value.price !== null
        ? Number(form.value.price)
        : null,
      rating: form.value.rating !== '' && form.value.rating !== null
        ? Number(form.value.rating)
        : null,
      sold_count: form.value.sold_count !== '' && form.value.sold_count !== null
        ? Number(form.value.sold_count)
        : null,
      commission: form.value.commission !== '' && form.value.commission !== null
        ? Number(form.value.commission)
        : null
    }

    const editing = Boolean(editingId.value)

    const url = editing
      ? `${api}/products/${editingId.value}`
      : `${api}/products`

    const r = await fetch(url, {
      method: editing ? 'PATCH' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })

    if (!r.ok) {
      throw new Error('Gagal menyimpan produk.')
    }

    form.value = emptyForm()
    editingId.value = null

    notice.value = editing
      ? 'Produk berhasil diperbarui.'
      : 'Produk berhasil disimpan.'

    await load()

  } catch (e) {
    notice.value = e.message
  }
}

function editProduct(p) {
  editingId.value = p.id

  form.value = {
    name: p.name || '',
    affiliate_url: p.affiliate_url || '',
    price: p.price ?? '',
    category: p.category || '',
    image_url: p.image_url || '',
    rating: p.rating ?? '',
    sold_count: p.sold_count ?? '',
    commission: p.commission ?? ''
  }

  window.scrollTo({ top: 0, behavior: 'smooth' })
}

function cancelEdit() {
  editingId.value = null
  form.value = emptyForm()
}

async function removeProduct(p) {
  if (!window.confirm(`Hapus produk "${p.name}"?`)) return

  try {
    const r = await fetch(`${api}/products/${p.id}`, {
      method: 'DELETE'
    })

    if (!r.ok) {
      throw new Error('Gagal menghapus produk.')
    }

    if (editingId.value === p.id) {
      cancelEdit()
    }

    notice.value = 'Produk berhasil dihapus.'
    await load()

  } catch (e) {
    notice.value = e.message
  }
}

async function generate() {
  if (!draft.value.product_id || generating.value) return

  generating.value = true
  generatedContent.value = null

  try {
    const r = await fetch(`${api}/contents/generate`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(draft.value)
    })

    if (!r.ok) {
      const error = await r.json().catch(() => ({}))
      throw new Error(
        error.detail || 'Gagal membuat draft konten.'
      )
    }

    generatedContent.value = await r.json()

    notice.value = 'Konten berhasil dibuat dan disimpan.'

    await load()

  } catch (e) {
    notice.value = e.message
  } finally {
    generating.value = false
  }
}

async function loadStudio() {
  studioLoading.value = true

  try {
    const r = await fetch(`${api}/content-studio`)

    if (!r.ok) {
      throw new Error('Gagal mengambil Content Studio.')
    }

    studioAssets.value = await r.json()

  } catch (e) {
    notice.value = e.message
  } finally {
    studioLoading.value = false
  }
}

async function loadImageStudio() {
  imageLoading.value = true

  try {
    const response = await fetch(`${api}/image-studio`)

    if (!response.ok) {
      throw new Error('Gagal mengambil daftar desain gambar.')
    }

    const result = await response.json()
    const assets = result.data || []

    imageAssets.value = await Promise.all(
      assets.map(async (asset) => {
        if (!asset.image_path) {
          return {
            ...asset,
            image_url: null
          }
        }

        try {
          const previewResponse = await fetch(
            `${api}/image-studio/${asset.id}/preview`
          )

          if (!previewResponse.ok) {
            return {
              ...asset,
              image_url: null
            }
          }

          const preview = await previewResponse.json()

          return {
            ...asset,
            image_url: preview.image_url
          }

        } catch {
          return {
            ...asset,
            image_url: null
          }
        }
      })
    )

  } catch (error) {
    notice.value = error.message
  } finally {
    imageLoading.value = false
  }
}

async function createImageAsset() {
  imageCreating.value = true
  notice.value = ''

  try {
    const response = await fetch(`${api}/image-studio`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        product_id: imageForm.value.product_id || null,
        platform: imageForm.value.platform,
        aspect_ratio: imageForm.value.aspect_ratio,
        title: imageForm.value.title,
        ai_prompt: imageForm.value.ai_prompt,
        design_data: {}
      })
    })

    const result = await response.json()

    if (!response.ok) {
      throw new Error(
        result.detail || 'Gagal membuat desain.'
      )
    }

    notice.value = 'Metadata desain berhasil disimpan.'

    imageForm.value = {
      product_id: '',
      platform: 'facebook',
      aspect_ratio: '1:1',
      title: '',
      ai_prompt: ''
    }

    await loadImageStudio()

  } catch (error) {
    notice.value = error.message
  } finally {
    imageCreating.value = false
  }
}

function handleImageFile(event, assetId) {
  const file = event.target.files?.[0]

  if (!file) return

  const allowedTypes = [
    'image/png',
    'image/jpeg',
    'image/webp'
  ]

  if (!allowedTypes.includes(file.type)) {
    notice.value = 'Format gambar harus PNG, JPG, atau WEBP.'
    event.target.value = ''
    return
  }

  if (file.size > 10 * 1024 * 1024) {
    notice.value = 'Ukuran gambar maksimal 10 MB.'
    event.target.value = ''
    return
  }

  selectedImageFiles.value = {
    ...selectedImageFiles.value,
    [assetId]: file
  }

  notice.value = 'Gambar berhasil dipilih.'
}

async function uploadImageAsset(assetId) {
  const file = selectedImageFiles.value[assetId]

  if (!file) {
    notice.value = 'Pilih gambar terlebih dahulu.'
    return
  }

  const formData = new FormData()
  formData.append('file', file)

  try {
    uploadingImageId.value = assetId
    notice.value = ''

    const response = await fetch(
      `${api}/image-studio/${assetId}/upload`,
      {
        method: 'POST',
        body: formData
      }
    )

    const result = await response.json()

    if (!response.ok) {
      throw new Error(
        result.detail || 'Gagal mengunggah gambar.'
      )
    }

    const updatedFiles = {
      ...selectedImageFiles.value
    }

    delete updatedFiles[assetId]

    selectedImageFiles.value = updatedFiles

    notice.value = 'Gambar berhasil diunggah.'

    await loadImageStudio()

  } catch (error) {
    notice.value = error.message
  } finally {
    uploadingImageId.value = null
  }
}

async function generateStudio() {
  if (!draft.value.product_id || studioGenerating.value) return

  studioGenerating.value = true

  try {
    const r = await fetch(`${api}/content-studio/generate`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        product_id: draft.value.product_id
      })
    })

    if (!r.ok) {
      const error = await r.json().catch(() => ({}))
      throw new Error(
        error.detail || 'Gagal membuat konten.'
      )
    }

    const result = await r.json()

    notice.value = `${result.total} konten berhasil dibuat.`

    await loadStudio()

  } catch (e) {
    notice.value = e.message
  } finally {
    studioGenerating.value = false
  }
}

async function generateStudioAI() {
  if (
    !draft.value.product_id ||
    studioAiGenerating.value ||
    studioGenerating.value
  ) return

  studioAiGenerating.value = true

  try {
    const r = await fetch(`${api}/content-studio/generate-ai`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        product_id: draft.value.product_id
      })
    })

    const result = await r.json().catch(() => ({}))

    if (!r.ok) {
      throw new Error(
        result.detail || 'Gagal membuat konten dengan Gemini AI.'
      )
    }

    notice.value = `${result.total} konten berhasil dibuat menggunakan Gemini AI.`

    await loadStudio()

  } catch (e) {
    notice.value = e.message
  } finally {
    studioAiGenerating.value = false
  }
}

async function copyAsset(body) {
  try {
    await navigator.clipboard.writeText(body)
    notice.value = 'Konten berhasil disalin!'
  } catch (e) {
    notice.value = 'Gagal menyalin konten.'
  }
}

async function copyText(text) {
  if (!text) return

  try {
    await navigator.clipboard.writeText(text)
    notice.value = 'Caption berhasil disalin!'
  } catch (e) {
    notice.value = 'Gagal menyalin. Periksa izin clipboard browser.'
  }
}

async function deleteAsset(assetId) {
  if (!confirm('Yakin ingin menghapus konten ini?')) return

  try {
    const response = await fetch(
      `${api}/content-studio/${assetId}`,
      { method: 'DELETE' }
    )

    const result = await response.json()

    if (!response.ok) {
      throw new Error(result.detail || 'Gagal menghapus konten.')
    }

    notice.value = 'Konten berhasil dihapus.'
    await loadStudio()
  } catch (error) {
    notice.value = error.message
  }
}

async function updateAssetStatus(assetId, newStatus) {
  try {
    const response = await fetch(
      `${api}/content-studio/${assetId}`,
      {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          status: newStatus
        })
      }
    )

    const result = await response.json()

    if (!response.ok) {
      throw new Error(
        result.detail || 'Gagal memperbarui status.'
      )
    }

    notice.value = 'Status konten berhasil diperbarui.'
    await loadStudio()

  } catch (error) {
    notice.value = error.message
  }
}

function formatPrice(price) {
  if (price == null) return 'Harga belum diisi'
  return 'Rp' + Number(price).toLocaleString('id-ID')
}


function exportStudioCSV() {
  if (!studioAssets.value.length) {
    notice.value = 'Belum ada konten untuk diekspor.'
    return
  }

  const headers = [
    'Judul',
    'Jenis Konten',
    'Sumber Generator',
    'Isi Konten',
    'Status',
    'Nama Produk',
    'Tanggal Dibuat'
  ]

  function escapeCSV(value) {
    let text = String(value ?? '')

    // Mencegah formula spreadsheet dari isi konten
    if (/^\s*[=+\-@]/.test(text)) {
      text = "'" + text
    }

    return `"${text.replace(/"/g, '""')}"`
  }

  const rows = studioAssets.value.map(asset => {
    const product = products.value.find(
      item => item.id === asset.product_id
    )

    return [
      asset.title,
      asset.content_type,
      asset.generation_source === 'template'
        ? 'Template Lokal'
        : asset.generation_source === 'gemini_ai'
          ? 'Gemini AI'
          : 'Konten Lama',
      asset.body,
      asset.status,
      product?.name || '',
      asset.created_at
    ].map(escapeCSV).join(',')
  })

  const csv = '\uFEFF' + [
    headers.map(escapeCSV).join(','),
    ...rows
  ].join('\r\n')

  const blob = new Blob(
    [csv],
    { type: 'text/csv;charset=utf-8;' }
  )

  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')

  link.href = url
  link.download = `content-studio-${new Date()
    .toISOString()
    .slice(0, 10)}.csv`

  document.body.appendChild(link)
  link.click()
  link.remove()

  setTimeout(() => URL.revokeObjectURL(url), 1000)

  notice.value = `${studioAssets.value.length} konten berhasil diekspor.`
}


async function loadSchedules() {
  scheduleLoading.value = true

  try {
    const response = await fetch(`${api}/schedules`)

    if (!response.ok) {
      throw new Error('Gagal mengambil jadwal.')
    }

    schedules.value = await response.json()
  } catch (error) {
    notice.value = error.message
  } finally {
    scheduleLoading.value = false
  }
}

async function saveSchedule() {
  if (
    !scheduleForm.value.product_id ||
    !scheduleForm.value.scheduled_date ||
    scheduleSaving.value
  ) return

  scheduleSaving.value = true

  try {
    const editing = Boolean(editingScheduleId.value)

    const url = editing
      ? `${api}/schedules/${editingScheduleId.value}`
      : `${api}/schedules`

    const response = await fetch(url, {
      method: editing ? 'PATCH' : 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        ...scheduleForm.value,
        asset_id: scheduleForm.value.asset_id || null
      })
    })

    const result = await response.json()

    if (!response.ok) {
      throw new Error(
        result.detail || 'Gagal menyimpan jadwal.'
      )
    }

    notice.value = editing
      ? 'Jadwal berhasil diperbarui.'
      : 'Jadwal berhasil ditambahkan.'

    cancelScheduleEdit()
    await loadSchedules()

  } catch (error) {
    notice.value = error.message
  } finally {
    scheduleSaving.value = false
  }
}

function editSchedule(schedule) {
  editingScheduleId.value = schedule.id

  scheduleForm.value = {
    asset_id: schedule.asset_id || '',
    product_id: schedule.product_id || '',
    scheduled_date: schedule.scheduled_date,
    platform: schedule.platform,
    notes: schedule.notes || ''
  }

  window.scrollTo({
    top: document.body.scrollHeight,
    behavior: 'smooth'
  })
}

function cancelScheduleEdit() {
  editingScheduleId.value = null

  scheduleForm.value = {
    asset_id: '',
    product_id: '',
    scheduled_date: '',
    platform: 'instagram',
    notes: ''
  }
}

async function removeSchedule(schedule) {
  if (!window.confirm('Hapus jadwal ini?')) return

  try {
    const response = await fetch(
      `${api}/schedules/${schedule.id}`,
      { method: 'DELETE' }
    )

    const result = await response.json()

    if (!response.ok) {
      throw new Error(result.detail || 'Gagal menghapus jadwal.')
    }

    notice.value = 'Jadwal berhasil dihapus.'
    await loadSchedules()

  } catch (error) {
    notice.value = error.message
  }
}

function changeMonth(offset) {
  const current = calendarDate.value

  calendarDate.value = new Date(
    current.getFullYear(),
    current.getMonth() + offset,
    1
  )
}

function goToCurrentMonth() {
  calendarDate.value = new Date()
}

async function editAsset(asset) {
  console.log('Edit asset diklik:', asset)

  editingAssetId.value = asset.id

  assetForm.value = {
    title: asset.title || '',
    body: asset.body || ''
  }

  await nextTick()

  document.querySelector('.asset-editor')?.scrollIntoView({
    behavior: 'smooth',
    block: 'center'
  })
}

function cancelAssetEdit() {
  editingAssetId.value = null

  assetForm.value = {
    title: '',
    body: ''
  }
}

async function saveAssetEdit() {
  if (!editingAssetId.value || assetSaving.value) return

  assetSaving.value = true

  try {
    const response = await fetch(
      `${api}/content-studio/${editingAssetId.value}/edit`,
      {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(assetForm.value)
      }
    )

    const result = await response.json()

    if (!response.ok) {
      throw new Error(
        result.detail || 'Gagal memperbarui konten.'
      )
    }

    notice.value = 'Konten berhasil diperbarui.'

    cancelAssetEdit()
    await loadStudio()

  } catch (error) {
    notice.value = error.message
  } finally {
    assetSaving.value = false
  }
}

onMounted(() => {
  load()
  loadStudio()
  loadSchedules()
  loadImageStudio()
  loadSocialStatuses()
})
</script>

<template>
  <div class="shell">

    <header>
      <div>
        <p class="eyebrow">AFFILIATE WORKSPACE</p>
        <h1>Content Automation</h1>
        <p class="muted">
          Kelola produk, draft promosi, dan jadwal publikasi.
        </p>
      </div>
      <span class="pill">MVP · Rp0 mode</span>
    </header>

    <p v-if="notice" class="notice" role="status">
      {{ notice }}
    </p>

    <section class="stats">
      <article>
        <span>Total Produk</span>
        <strong>{{ analytics.totalProducts }}</strong>
      </article>

      <article>
        <span>Total Konten</span>
        <strong>{{ analytics.totalStudio }}</strong>
      </article>

      <article>
        <span>Siap Digunakan</span>
        <strong>{{ analytics.ready }}</strong>
      </article>

      <article>
        <span>Selesai</span>
        <strong>{{ analytics.done }}</strong>
      </article>
    </section>

    <section class="panel analytics-panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">DASHBOARD ANALYTICS</p>
          <h2>Progres konten</h2>
        </div>
      </div>

      <div class="progress-info">
        <span>Draft</span>
        <strong>{{ analytics.draft }}</strong>
      </div>

      <div class="progress-track">
        <div
          class="progress-fill draft-fill"
          :style="{
            width: analytics.totalStudio
              ? (analytics.draft / analytics.totalStudio * 100) + '%'
              : '0%'
          }"
        ></div>
      </div>

      <div class="progress-info">
        <span>Siap Digunakan</span>
        <strong>{{ analytics.ready }}</strong>
      </div>

      <div class="progress-track">
        <div
          class="progress-fill ready-fill"
          :style="{
            width: analytics.totalStudio
              ? (analytics.ready / analytics.totalStudio * 100) + '%'
              : '0%'
          }"
        ></div>
      </div>

      <div class="progress-info">
        <span>Selesai</span>
        <strong>{{ analytics.done }}</strong>
      </div>

      <div class="progress-track">
        <div
          class="progress-fill done-fill"
          :style="{
            width: analytics.totalStudio
              ? (analytics.done / analytics.totalStudio * 100) + '%'
              : '0%'
          }"
        ></div>
      </div>
    </section>

    <!-- PRODUCT PERFORMANCE -->
    <section class="panel product-analytics">
      <div class="section-head">
        <div>
          <p class="eyebrow">DASHBOARD / PRODUCT PERFORMANCE</p>
          <h2>Performa konten per produk</h2>
          <p class="hint">
            Ringkasan jumlah dan progres konten setiap produk.
          </p>
        </div>
      </div>

      <div v-if="!products.length" class="empty">
        Belum ada produk.
      </div>

      <div
        v-for="product in productAnalytics"
        :key="product.id"
        class="performance-card"
      >
        <div class="performance-header">
          <strong>{{ product.name }}</strong>
          <span class="pill">
            {{ product.total }} konten
          </span>
        </div>

        <div class="performance-progress">
          <div
            class="progress-fill done-fill"
            :style="{ width: product.progress + '%' }"
          ></div>
        </div>

        <div class="performance-stats">
          <span>Draft: {{ product.draft }}</span>
          <span>Siap: {{ product.ready }}</span>
          <span>Selesai: {{ product.done }}</span>
        </div>

        <p class="hint">
          {{ product.progress }}% konten selesai
        </p>
      </div>
    </section>


    <div class="columns">

      <!-- PRODUCT FORM -->
      <section class="panel">
        <div class="section-head">
          <div>
            <p class="eyebrow">01 / PRODUCT SOURCE</p>
            <h2>{{ editingId ? 'Edit produk' : 'Tambah produk' }}</h2>
          </div>
        </div>

        <form @submit.prevent="saveProduct">
          <label>
            Nama produk
            <input
              v-model="form.name"
              placeholder="Contoh: Botol minum..."
              required
            >
          </label>

          <label>
            Affiliate URL
            <input
              v-model="form.affiliate_url"
              type="url"
              placeholder="https://..."
              required
            >
          </label>

          <div class="two">
            <label>
              Harga (Rp)
              <input
                v-model="form.price"
                type="number"
                min="0"
                placeholder="75000"
              >
            </label>

            <label>
              Kategori
              <input
                v-model="form.category"
                placeholder="Rumah tangga"
              >
            </label>
          </div>

          <label>
            URL Foto Produk (untuk Design Agent)
            <input
              v-model="form.image_url"
              type="url"
              placeholder="https://cf.shopee.co.id/file/..."
            >
          </label>

          <div class="two">
            <label>
              Rating (contoh: 5)
              <input
                v-model="form.rating"
                type="number"
                step="0.1"
                min="0"
                max="5"
                placeholder="5"
              >
            </label>

            <label>
              Terjual (contoh: 150)
              <input
                v-model="form.sold_count"
                type="number"
                min="0"
                placeholder="150"
              >
            </label>
          </div>

          <label>
            Estimasi Komisi Ekstra (Rp)
            <input
              v-model="form.commission"
              type="number"
              min="0"
              placeholder="15000"
            >
          </label>

          <div class="form-actions">
            <button type="submit">
              {{ editingId ? 'Simpan perubahan' : 'Simpan produk' }}
            </button>

            <button
              v-if="editingId"
              type="button"
              class="secondary"
              @click="cancelEdit"
            >
              Batal
            </button>
          </div>
        </form>

        <p class="hint">
          Masukkan tautan affiliate yang dibuat melalui fasilitas
          resmi Shopee Affiliate.
        </p>
      </section>

      <!-- CONTENT GENERATOR -->
      <section class="panel">
        <div class="section-head">
          <div>
            <p class="eyebrow">02 / CONTENT STUDIO</p>
            <h2>Generate copywriting</h2>
          </div>
        </div>

        <label>
          Pilih produk

          <select v-model="draft.product_id">
            <option value="">Pilih produk...</option>

            <option
              v-for="p in products"
              :key="p.id"
              :value="p.id"
            >
              {{ p.name }}
            </option>
          </select>
        </label>

        <label>
          Gaya copywriting

          <select v-model="draft.tone">
            <option value="persuasive">Persuasif</option>
            <option value="casual">Santai</option>
            <option value="informative">Informatif</option>
          </select>
        </label>

        <button
          :disabled="!draft.product_id || generating"
          @click="generate"
        >
          {{ generating ? 'Sedang membuat...' : 'Buat draft gratis' }}
        </button>

        <p class="hint">
          Generator menggunakan template lokal tanpa API AI berbayar.
        </p>
      </section>
    </div>

    <!-- GENERATED PREVIEW -->
    <section v-if="generatedContent" class="panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">03 / GENERATED PREVIEW</p>
          <h2>Hasil copywriting</h2>
        </div>

        <span class="pill">
          {{ generatedContent.status || 'draft' }}
        </span>
      </div>

      <h3>{{ generatedContent.title }}</h3>

      <div class="caption-preview">
        {{ generatedContent.caption }}
      </div>

      <button
        type="button"
        @click="copyText(generatedContent.caption)"
      >
        Salin caption
      </button>
    </section>

    <!-- PRODUCT LIBRARY -->
    <section class="panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">04 / PRODUCT LIBRARY</p>
          <h2>Daftar produk</h2>
        </div>

        <div class="row-actions">
          <RouterLink to="/catalog" class="pill" style="text-decoration:none;">
            Import CSV Katalog →
          </RouterLink>
          <button
            class="secondary"
            @click="load"
            :disabled="loading"
          >
            {{ loading ? 'Memuat...' : 'Refresh' }}
          </button>
        </div>
      </div>

      <div v-if="!products.length" class="empty">
        Belum ada produk.
      </div>

      <div
        v-for="p in products"
        :key="p.id"
        class="product-row"
      >
        <div class="product-info">
          <strong>{{ p.name }}</strong>

          <p>
            {{ p.category || 'Tanpa kategori' }}
            · {{ formatPrice(p.price) }}
          </p>

          <a
            :href="p.affiliate_url"
            target="_blank"
            rel="noopener noreferrer"
          >
            Buka link affiliate
          </a>
        </div>

        <div class="row-actions">
          <span class="pill">{{ p.status || 'waiting' }}</span>

          <button
            type="button"
            class="secondary"
            @click="editProduct(p)"
          >
            Edit
          </button>

          <button
            type="button"
            class="danger"
            @click="removeProduct(p)"
          >
            Hapus
          </button>
        </div>
      </div>
    </section>

    <!-- CONTENT LIBRARY -->
    <section class="panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">05 / CONTENT LIBRARY</p>
          <h2>Konten terbaru</h2>
        </div>

        <button
          class="secondary"
          @click="load"
          :disabled="loading"
        >
          Refresh
        </button>
      </div>

      <div v-if="!contents.length" class="empty">
        Belum ada konten.
      </div>

      <div
        v-for="c in contents"
        :key="c.id"
        class="content-row"
      >
        <div>
          <strong>{{ c.title }}</strong>
          <p class="content-caption">{{ c.caption }}</p>

          <button
            type="button"
            class="secondary"
            @click="copyText(c.caption)"
          >
            Salin caption
          </button>
        </div>

        <span class="pill">{{ c.status }}</span>
      </div>
    </section>

    <!-- CONTENT STUDIO -->
    <section class="panel studio-panel">

      <div class="section-head">
        <div>
          <p class="eyebrow">06 / CONTENT WORKSPACE</p>
          <h2>Content Studio</h2>
          <p class="hint">
            Buat caption, ide video, dan konsep visual produk.
          </p>
        </div>

        <div class="row-actions">
          <button
            type="button"
            class="secondary"
            @click="exportStudioCSV"
            :disabled="!studioAssets.length"
          >
            Export CSV
          </button>

          <button
            type="button"
            class="secondary"
            @click="loadStudio"
            :disabled="studioLoading"
          >
            {{ studioLoading ? 'Memuat...' : 'Refresh' }}
          </button>
        </div>

      </div>

      <div class="studio-controls">

        <label>
          Pilih produk

          <select v-model="draft.product_id">
            <option value="">Pilih produk...</option>

            <option
              v-for="p in products"
              :key="p.id"
              :value="p.id"
            >
              {{ p.name }}
            </option>
          </select>
        </label>

        <label>
          Metode generator

          <select v-model="studioMode">
            <option value="template">Template Lokal (Gratis)</option>
            <option value="ai">Gemini AI</option>
          </select>
        </label>

        <button
          v-if="studioMode === 'template'"
          type="button"
          @click="generateStudio"
          :disabled="!draft.product_id || studioGenerating || studioAiGenerating"
        >
          {{
            studioGenerating
              ? 'Sedang membuat 9 konten...'
              : 'Generate 9 Konten'
          }}
        </button>

        <button
          v-else
          type="button"
          @click="generateStudioAI"
          :disabled="!draft.product_id || studioGenerating || studioAiGenerating"
        >
          {{
            studioAiGenerating
              ? 'Gemini sedang membuat konten...'
              : 'Generate dengan Gemini AI'
          }}
        </button>

      </div>

      <div class="studio-search">
        <input
          v-model="studioSearch"
          type="search"
          placeholder="Cari judul atau isi konten..."
        >

        <select v-model="studioSourceFilter">
          <option value="all">Semua Sumber</option>
          <option value="template">Template Lokal</option>
          <option value="gemini_ai">Gemini AI</option>
          <option value="legacy">Konten Lama</option>
        </select>

        <button
          v-if="studioSearch"
          type="button"
          class="secondary"
          @click="studioSearch = ''"
        >
          Reset
        </button>
      </div>

      <div class="studio-filters">
        <button
          :class="{ active: studioFilter === 'all' }"
          @click="studioFilter = 'all'"
        >
          Semua
        </button>

        <button
          :class="{ active: studioFilter === 'caption' }"
          @click="studioFilter = 'caption'"
        >
          Caption
        </button>

        <button
          :class="{ active: studioFilter === 'video_idea' }"
          @click="studioFilter = 'video_idea'"
        >
          Ide Video
        </button>

        <button
          :class="{ active: studioFilter === 'visual_concept' }"
          @click="studioFilter = 'visual_concept'"
        >
          Konsep Visual
        </button>
      </div>

      <div class="studio-count">
        {{ studioAssets.length }} konten tersimpan
      </div>

      <div
        v-if="!studioAssets.length && !studioLoading"
        class="empty"
      >
        Belum ada konten. Pilih produk dan klik Generate 9 Konten.
      </div>

      <div class="studio-grid">

        <article
          v-for="asset in filteredStudioAssets"
          :key="asset.id"
          class="studio-card"
        >

          <div class="studio-card-head">

            <div class="studio-card-labels">
              <span class="studio-type">
                {{
                  asset.content_type === 'caption'
                    ? 'CAPTION'
                    : asset.content_type === 'video_idea'
                      ? 'IDE VIDEO'
                      : 'KONSEP VISUAL'
                }}
              </span>

              <span
                class="source-badge"
                :class="{
                  'source-template': asset.generation_source === 'template',
                  'source-ai': asset.generation_source === 'gemini_ai',
                  'source-legacy': !['template', 'gemini_ai'].includes(asset.generation_source)
                }"
              >
                {{
                  asset.generation_source === 'template'
                    ? 'Template Lokal'
                    : asset.generation_source === 'gemini_ai'
                      ? 'Gemini AI'
                      : 'Konten Lama'
                }}
              </span>
            </div>

            <select
              :value="asset.status"
              @change="updateAssetStatus(asset.id, $event.target.value)"
              class="status-select"
            >
              <option value="draft">Draft</option>
              <option value="ready">Siap Digunakan</option>
              <option value="done">Selesai</option>
            </select>

          </div>

          <h3>{{ asset.title }}</h3>

          <div class="studio-body">
            {{ asset.body }}
          </div>

          <button
            class="secondary"
            @click="copyAsset(asset.body)"
          >
            Salin konten
          </button>

          <button
            type="button"
            class="secondary"
            @click="editAsset(asset)"
          >
            Edit konten
          </button>

          <button @click="deleteAsset(asset.id)" class="danger-btn">
            Hapus
          </button>

        </article>

      </div>

      <div
        v-if="editingAssetId"
        class="panel asset-editor"
      >
        <div class="section-head">
          <div>
            <p class="eyebrow">CONTENT EDITOR</p>
            <h2>Edit konten</h2>
          </div>
        </div>

        <form @submit.prevent="saveAssetEdit">

          <label>
            Judul konten

            <input
              v-model="assetForm.title"
              required
            >
          </label>

          <label>
            Isi konten

            <textarea
              v-model="assetForm.body"
              rows="10"
              required
            ></textarea>
          </label>

          <div class="form-actions">
            <button
              type="submit"
              :disabled="assetSaving"
            >
              {{ assetSaving ? 'Menyimpan...' : 'Simpan Perubahan' }}
            </button>

            <button
              type="button"
              class="secondary"
              @click="cancelAssetEdit"
            >
              Batal
            </button>
          </div>

        </form>
      </div>

      <div
        v-if="studioAssets.length && !filteredStudioAssets.length"
        class="empty"
      >
        <div class="empty">
          Tidak ditemukan konten yang cocok dengan pencarian atau filter.
        </div>
      </div>

    </section>

    <!-- AI IMAGE STUDIO -->
    <section class="panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">05 / AI IMAGE STUDIO</p>
          <h2>Galeri desain gambar</h2>
        </div>

        <button
          type="button"
          @click="loadImageStudio"
          :disabled="imageLoading"
        >
          {{ imageLoading ? 'Memuat...' : 'Refresh' }}
        </button>
      </div>

      <form class="image-form" @submit.prevent="createImageAsset">
        <h3>Buat desain baru</h3>

        <label>
          Judul desain
          <input
            v-model="imageForm.title"
            type="text"
            placeholder="Contoh: Promo Produk Mingguan"
            required
          />
        </label>

        <label>
          Pilih produk
          <select v-model="imageForm.product_id">
            <option value="">Tanpa produk</option>
            <option
              v-for="product in products"
              :key="product.id"
              :value="product.id"
            >
              {{ product.name }}
            </option>
          </select>
        </label>

        <label>
          Platform
          <select v-model="imageForm.platform">
            <option value="facebook">Facebook</option>
            <option value="instagram_story">Instagram Story</option>
            <option value="threads">Threads</option>
          </select>
        </label>

        <label>
          Rasio gambar
          <select v-model="imageForm.aspect_ratio">
            <option value="1:1">1:1</option>
            <option value="4:5">4:5</option>
            <option value="9:16">9:16</option>
          </select>
        </label>

        <label>
          Konsep gambar
          <textarea
            v-model="imageForm.ai_prompt"
            placeholder="Contoh: Background minimalis dengan nuansa modern..."
            rows="3"
          ></textarea>
        </label>

        <button type="submit" :disabled="imageCreating">
          {{ imageCreating ? 'Menyimpan...' : 'Simpan Desain' }}
        </button>
      </form>

      <p v-if="imageLoading" class="empty">
        Memuat desain gambar...
      </p>

      <div v-else-if="imageAssets.length === 0" class="empty">
        Belum ada desain gambar.
      </div>

      <div v-else class="image-grid">
        <article
          v-for="asset in imageAssets"
          :key="asset.id"
          class="image-card"
        >
          <div class="image-preview">
            <img
              v-if="asset.image_url"
              :src="asset.image_url"
              :alt="asset.title || 'Desain promosi'"
            />

            <p v-else-if="asset.image_path">
              Preview tidak tersedia. Coba refresh.
            </p>

            <p v-else>
              Belum ada gambar diunggah.
            </p>
          </div>

          <div class="image-card-info">
            <h3>{{ asset.title || 'Tanpa judul' }}</h3>

            <p>
              Platform:
              {{
                {
                  facebook: 'Facebook',
                  instagram_story: 'Instagram Story',
                  threads: 'Threads'
                }[asset.platform] || asset.platform
              }}
            </p>

            <p>Rasio: {{ asset.aspect_ratio }}</p>
            <p>Status: {{ asset.status }}</p>

            <div class="image-upload">
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                @change="handleImageFile($event, asset.id)"
              />

              <button
                type="button"
                @click="uploadImageAsset(asset.id)"
                :disabled="uploadingImageId !== null || !selectedImageFiles[asset.id]"
              >
                {{
                  uploadingImageId === asset.id
                    ? 'Mengunggah...'
                    : 'Upload Gambar'
                }}
              </button>
            </div>
          </div>
        </article>
      </div>
    </section>

    <!-- CONTENT CALENDAR -->
    <section class="panel calendar-panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">07 / CONTENT CALENDAR</p>
          <h2>Jadwal publikasi</h2>
          <p class="hint">
            Atur rencana publikasi konten.
          </p>
        </div>

        <button
          class="secondary"
          @click="loadSchedules"
          :disabled="scheduleLoading"
        >
          {{ scheduleLoading ? 'Memuat...' : 'Refresh' }}
        </button>
      </div>

      <form @submit.prevent="saveSchedule" class="schedule-form">

        <label>
          Produk

          <select v-model="scheduleForm.product_id" required>
            <option value="">Pilih produk...</option>

            <option
              v-for="p in products"
              :key="p.id"
              :value="p.id"
            >
              {{ p.name }}
            </option>
          </select>
        </label>

        <label>
          Konten (opsional)

          <select v-model="scheduleForm.asset_id">
            <option value="">Tanpa memilih konten</option>

            <option
              v-for="asset in studioAssets.filter(
                item => item.product_id === scheduleForm.product_id
              )"
              :key="asset.id"
              :value="asset.id"
            >
              {{ asset.title }}
            </option>
          </select>
        </label>

        <label>
          Tanggal publikasi

          <input
            type="date"
            v-model="scheduleForm.scheduled_date"
            required
          >
        </label>

        <label>
          Platform

          <select v-model="scheduleForm.platform">
            <option value="instagram">Instagram</option>
            <option value="facebook">Facebook</option>
            <option value="threads">Threads</option>
            <option value="x">X</option>
          </select>
        </label>

        <label>
          Catatan

          <textarea
            v-model="scheduleForm.notes"
            placeholder="Contoh: Publikasikan konten review produk."
            rows="3"
          ></textarea>
        </label>

        <div class="form-actions">
          <button type="submit" :disabled="scheduleSaving">
            {{
              scheduleSaving
                ? 'Menyimpan...'
                : editingScheduleId
                  ? 'Simpan Perubahan'
                  : 'Tambah Jadwal'
            }}
          </button>

          <button
            v-if="editingScheduleId"
            type="button"
            class="secondary"
            @click="cancelScheduleEdit"
          >
            Batal
          </button>
        </div>

      </form>

      <div class="schedule-list">
        <h3>Daftar jadwal</h3>

        <!-- MONTHLY CALENDAR -->
        <div class="monthly-calendar">

          <div class="calendar-navigation">
            <button
              type="button"
              class="secondary"
              @click="changeMonth(-1)"
            >
              ←
            </button>

            <h3>{{ calendarTitle }}</h3>

            <button
              type="button"
              class="secondary"
              @click="changeMonth(1)"
            >
              →
            </button>

            <button
              type="button"
              class="secondary"
              @click="goToCurrentMonth"
            >
              Hari ini
            </button>
          </div>

          <div class="calendar-grid">

            <div
              v-for="day in weekDays"
              :key="day"
              class="calendar-weekday"
            >
              {{ day }}
            </div>

            <div
              v-for="(cell, index) in calendarDays"
              :key="cell?.dateKey || `empty-${index}`"
              class="calendar-cell"
              :class="{ 'calendar-empty': !cell }"
            >

              <template v-if="cell">
                <strong>{{ cell.day }}</strong>

                <div
                  v-for="schedule in cell.schedules"
                  :key="schedule.id"
                  class="calendar-event"
                  :class="`event-${schedule.status}`"
                  @click="editSchedule(schedule)"
                  title="Klik untuk mengedit jadwal"
                >
                  {{ schedule.platform }}
                </div>
              </template>

            </div>

          </div>

          <p class="hint">
            Klik jadwal pada kalender untuk mengeditnya.
          </p>

        </div>

        <div v-if="!schedules.length" class="empty">
          Belum ada jadwal publikasi.
        </div>

        <article
          v-for="schedule in schedules"
          :key="schedule.id"
          class="schedule-row"
        >
          <div>
            <strong>{{ schedule.platform.toUpperCase() }}</strong>

            <p>{{ schedule.scheduled_date }}</p>

            <small>{{ schedule.notes || 'Tanpa catatan' }}</small>
          </div>

          <div class="row-actions">
            <span class="pill">
              {{ schedule.status }}
            </span>

            <button
              type="button"
              class="secondary"
              @click="editSchedule(schedule)"
            >
              Edit
            </button>

            <button
              type="button"
              class="danger"
              @click="removeSchedule(schedule)"
            >
              Hapus
            </button>
          </div>
        </article>
      </div>
    </section>

    <!-- PUBLISHING -->
    <section class="panel">
      <div class="section-head">
        <div>
          <p class="eyebrow">06 / PUBLISHING</p>
          <h2>Social channels</h2>
        </div>

        <div class="row-actions">
          <RouterLink to="/social-accounts" class="pill" style="text-decoration:none;">
            Kelola Akun Sosial
          </RouterLink>
          <RouterLink to="/office" class="pill" style="text-decoration:none;">
            Buka Virtual Office 3D
          </RouterLink>
        </div>
      </div>

      <div class="channels">
        <span>Facebook · {{ socialStatuses.facebook?.connected ? 'Terhubung' : 'Belum terhubung' }}</span>
        <span>Instagram · {{ socialStatuses.instagram?.connected ? 'Terhubung' : 'Belum terhubung' }}</span>
        <span>Threads · {{ socialStatuses.threads?.connected ? 'Terhubung' : 'Belum terhubung' }}</span>
        <span>X · Belum terhubung</span>
      </div>

      <p class="hint">
        Kelola koneksi OAuth Threads di halaman Social Accounts dan jalankan AI Worker di Virtual Office 3D.
      </p>
    </section>

    <footer>
      Prototype starter · Simpan rahasia API hanya di backend.
    </footer>

  </div>
</template>