
<script setup>

import { ref, onMounted } from 'vue'

const api = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'
const lastUpdated = ref(null)
const loading = ref(false)
const error = ref('')
const platforms = ref({})
const accounts = ref([])

const platformInfo = [
  { id: 'threads', name: 'Threads', icon: '＠' },
  { id: 'instagram', name: 'Instagram', icon: '◎' },
  { id: 'facebook', name: 'Facebook', icon: 'f' }
]

const selectedAccount = ref(null)
const detailLoading = ref(false)

async function loadAccounts() {
  loading.value = true
  error.value = ''

  try {
    const [statusResponse, accountsResponse] = await Promise.all([
      fetch(`${api}/social-accounts/status`),
      fetch(`${api}/social-accounts`)
    ])

    if (!statusResponse.ok || !accountsResponse.ok) {
      throw new Error('Gagal mengambil data akun sosial media.')
    }

    const statusData = await statusResponse.json()
    const accountsData = await accountsResponse.json()

    platforms.value = statusData.platforms || {}
    accounts.value = accountsData.accounts || []
    lastUpdated.value = new Date().toLocaleString('id-ID')
  } catch (err) {
    error.value = err.message || 'Terjadi kesalahan saat memuat akun.'
  } finally {
    loading.value = false
  }
}

async function viewAccount(account) {
  selectedAccount.value = null
  detailLoading.value = true
  error.value = ''

  try {
    const response = await fetch(
      `${api}/social-accounts/${account.id}`
    )

    const data = await response.json()

    if (!response.ok) {
      throw new Error(
        data.detail || 'Gagal mengambil detail akun.'
      )
    }

    selectedAccount.value = data.account
  } catch (err) {
    error.value = err.message
  } finally {
    detailLoading.value = false
  }
}

onMounted(loadAccounts)
</script>

<template>
  <div class="social-page">
    <header class="page-header">
      <div>
        <h1>Akun Sosial Media</h1>
        <p>Kelola dan pantau status koneksi platform sosial media.</p>
      </div>

      <button
        class="refresh-btn"
        :disabled="loading"
        @click="loadAccounts"
      >
        {{ loading ? 'Memuat...' : '↻ Refresh' }}
      </button>
    </header>

    <p v-if="lastUpdated" class="last-updated">
        Terakhir diperbarui: {{ lastUpdated }}
    </p>

    <div v-if="error" class="error-message">
      {{ error }}
    </div>

    <div class="platform-grid">
      <article
        v-for="platform in platformInfo"
        :key="platform.id"
        class="platform-card"
      >
        <div class="platform-heading">
          <div class="platform-icon">
            {{ platform.icon }}
          </div>

          <div>
            <h2>{{ platform.name }}</h2>
            <span class="platform-subtitle">Social Platform</span>
          </div>
        </div>

        <div class="connection-status">
          <span
            class="status-dot"
            :class="{
              connected: platforms[platform.id]?.connected
            }"
          ></span>

          <span>
            {{
              platforms[platform.id]?.connected
                ? 'Terhubung'
                : 'Belum terhubung'
            }}
          </span>
        </div>

        <div class="account-count">
          Total akun:
          <strong>
            {{ platforms[platform.id]?.total_accounts ?? 0 }}
          </strong>
        </div>
      </article>
    </div>

    <section class="accounts-section">
      <h2>Daftar Akun</h2>

      <div v-if="loading" class="empty-state">
        Memuat data akun...
      </div>

      <div v-else-if="accounts.length === 0" class="empty-state">
        Belum ada akun sosial media yang terdaftar.
      </div>

      <div v-else class="account-list">
        <article
          v-for="account in accounts"
          :key="account.id"
          class="account-item"
        >
          <div>
            <strong>{{ account.account_label || account.platform }}</strong>
            <p>{{ account.platform }}</p>
          </div>

          <span class="account-status">
            {{ account.connection_status }}
          </span>

            <button
                class="detail-btn"
                @click="viewAccount(account)"
                >
                Detail
            </button>
        </article>
      </div>
    </section>

    <section
        v-if="selectedAccount || detailLoading"
        class="accounts-section"
        >
        <h2>Detail Akun</h2>

        <p v-if="detailLoading">Memuat detail akun...</p>

        <div v-else-if="selectedAccount" class="detail-content">
            <p>
            <strong>Platform:</strong>
            {{ selectedAccount.platform }}
            </p>

            <p>
            <strong>Nama akun:</strong>
            {{ selectedAccount.account_label || '-' }}
            </p>

            <p>
            <strong>Status:</strong>
            {{ selectedAccount.connection_status }}
            </p>

            <p>
            <strong>ID:</strong>
            {{ selectedAccount.id }}
            </p>

            <p>
            <strong>Token berlaku sampai:</strong>
            {{ selectedAccount.token_expires_at || 'Tidak tersedia' }}
            </p>

            <p>
            <strong>Dibuat:</strong>
            {{ selectedAccount.created_at || '-' }}
            </p>

    <button
      class="refresh-btn"
      @click="selectedAccount = null"
    >
      Tutup Detail
    </button>
  </div>
</section>
  </div>
</template>

<style scoped>
.social-page {
  padding: 28px;
  color: var(--text-primary, #e5e7eb);
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-bottom: 28px;
}

.page-header h1 {
  margin: 0 0 8px;
  font-size: 26px;
}

.page-header p,
.platform-subtitle,
.account-item p {
  color: var(--text-secondary, #9ca3af);
  margin: 0;
}

.refresh-btn {
  padding: 10px 16px;
  border: 1px solid #475569;
  border-radius: 8px;
  background: #1e293b;
  color: white;
  cursor: pointer;
}

.refresh-btn:disabled {
  opacity: 0.6;
  cursor: wait;
}

.platform-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 18px;
}

.platform-card,
.accounts-section {
  background: var(--card-bg, #1e293b);
  border: 1px solid var(--border-color, #334155);
  border-radius: 12px;
  padding: 20px;
}

.platform-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 24px;
}

.platform-icon {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: #334155;
  font-size: 24px;
  font-weight: bold;
}

.platform-heading h2 {
  margin: 0 0 4px;
  font-size: 18px;
}

.connection-status {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-bottom: 14px;
  font-size: 14px;
}

.status-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #ef4444;
}

.status-dot.connected {
  background: #22c55e;
}

.account-count {
  color: var(--text-secondary, #9ca3af);
  font-size: 14px;
}

.account-count strong {
  color: inherit;
}

.accounts-section {
  margin-top: 24px;
}

.accounts-section h2 {
  margin-top: 0;
  font-size: 19px;
}

.empty-state {
  padding: 24px;
  text-align: center;
  color: var(--text-secondary, #9ca3af);
}

.account-list {
  display: grid;
  gap: 12px;
}

.account-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 14px;
  border-radius: 8px;
  background: #0f172a;
}

.account-item p {
  margin-top: 5px;
  font-size: 13px;
}

.account-status {
  font-size: 13px;
  color: #94a3b8;
}

.error-message {
  padding: 14px;
  margin-bottom: 18px;
  border-radius: 8px;
  background: #7f1d1d;
  color: white;
}

@media (max-width: 800px) {
  .platform-grid {
    grid-template-columns: 1fr;
  }

  .page-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .social-page {
    padding: 18px;
  }
}

.last-updated {
  margin: -16px 0 20px;
  color: var(--text-secondary, #9ca3af);
  font-size: 12px;
}

.detail-content {
  display: grid;
  gap: 10px;
  font-size: 14px;
  overflow-wrap: anywhere;
}

.detail-btn {
  padding: 8px 12px;
  border: 1px solid #475569;
  border-radius: 7px;
  background: #334155;
  color: white;
  cursor: pointer;
}
</style>
