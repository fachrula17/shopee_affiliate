
<script setup>

import { ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  resolveApiBase,
  parseJsonResponse,
  startFacebookOAuth,
  refreshFacebookAccountToken,
} from '../services/facebookApi'

const route = useRoute()
const router = useRouter()

const api = resolveApiBase()

const lastUpdated = ref(null)
const loading = ref(false)
const connectingThreads = ref(false)
const connectingFacebook = ref(false)
const actionAccountId = ref('')
const notice = ref('')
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

async function loadAccounts(clearAlerts = true) {
  loading.value = true
  if (clearAlerts) {
    error.value = ''
    notice.value = ''
  }

  try {
    const [statusResponse, accountsResponse] = await Promise.all([
      fetch(`${api}/social-accounts/status`),
      fetch(`${api}/social-accounts`)
    ])

    const [statusData, accountsData] = await Promise.all([
      parseJsonResponse(statusResponse, 'Gagal mengambil status akun sosial media.'),
      parseJsonResponse(accountsResponse, 'Gagal mengambil daftar akun sosial media.'),
    ])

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

    const data = await parseJsonResponse(response, 'Gagal mengambil detail akun.')

    selectedAccount.value = data.account
  } catch (err) {
    error.value = err.message
  } finally {
    detailLoading.value = false
  }
}

async function connectThreads() {
  connectingThreads.value = true
  error.value = ''
  notice.value = ''

  try {
    const response = await fetch(`${api}/oauth/threads/start`)
    const data = await parseJsonResponse(response, 'Gagal memulai otorisasi Threads.')

    if (!data.authorization_url) {
      throw new Error(data.detail || 'Gagal memulai otorisasi Threads.')
    }

    window.location.href = data.authorization_url
  } catch (err) {
    error.value = err.message || 'Gagal menghubungkan akun Threads.'
    connectingThreads.value = false
  }
}

async function connectFacebook() {
  connectingFacebook.value = true
  error.value = ''
  notice.value = ''

  try {
    const data = await startFacebookOAuth()
    window.location.href = data.authorization_url
  } catch (err) {
    error.value = err.message || 'Gagal menghubungkan akun Facebook.'
    connectingFacebook.value = false
  }
}

async function refreshFacebookToken(account) {
  actionAccountId.value = account.id
  error.value = ''
  notice.value = ''

  try {
    const data = await refreshFacebookAccountToken(account.id)
    notice.value = `Token Facebook untuk ${account.account_label || account.platform} berhasil diverifikasi.`
    await loadAccounts()
    if (selectedAccount.value?.id === account.id) {
      selectedAccount.value = data.account
    }
  } catch (err) {
    error.value = err.message
  } finally {
    actionAccountId.value = ''
  }
}

async function refreshToken(account) {
  actionAccountId.value = account.id
  error.value = ''
  notice.value = ''

  try {
    const response = await fetch(`${api}/social-accounts/${account.id}/refresh`, {
      method: 'POST'
    })
    const data = await parseJsonResponse(response, 'Gagal memperbarui token akun.')

    notice.value = `Token untuk ${account.account_label || account.platform} berhasil diperbarui.`
    await loadAccounts()
    if (selectedAccount.value?.id === account.id) {
      selectedAccount.value = data.account
    }
  } catch (err) {
    error.value = err.message
  } finally {
    actionAccountId.value = ''
  }
}

async function disconnectAccount(account) {
  if (!confirm(`Putuskan koneksi akun ${account.account_label || account.platform}?`)) {
    return
  }

  actionAccountId.value = account.id
  error.value = ''
  notice.value = ''

  try {
    const response = await fetch(`${api}/social-accounts/${account.id}/disconnect`, {
      method: 'POST'
    })
    const data = await parseJsonResponse(response, 'Gagal memutuskan koneksi akun.')

    notice.value = `Akun ${account.account_label || account.platform} berhasil diputuskan.`
    await loadAccounts()
    if (selectedAccount.value?.id === account.id) {
      selectedAccount.value = data.account
    }
  } catch (err) {
    error.value = err.message
  } finally {
    actionAccountId.value = ''
  }
}

function handleOAuthCallbackQuery() {
  const oauthStatus = route.query.threads_oauth
  const fbOauthStatus = route.query.facebook_oauth

  if (oauthStatus) {
    if (oauthStatus === 'success') {
      const accountName = route.query.account || 'Threads'
      notice.value = `Akun ${accountName} berhasil dihubungkan.`
    } else if (oauthStatus === 'error') {
      error.value = String(route.query.message || 'Otorisasi Threads gagal.')
    }
    router.replace({ query: {} })
    return true
  }

  if (fbOauthStatus) {
    if (fbOauthStatus === 'success') {
      const accountName = route.query.account || 'Facebook'
      notice.value = `Akun Facebook (${accountName}) berhasil dihubungkan.`
    } else if (fbOauthStatus === 'error') {
      error.value = String(route.query.message || 'Otorisasi Facebook gagal.')
    }
    router.replace({ query: {} })
    return true
  }

  return false
}

onMounted(() => {
  const hasOAuthQuery = handleOAuthCallbackQuery()
  loadAccounts(!hasOAuthQuery)
})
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
        @click="loadAccounts(true)"
      >
        {{ loading ? 'Memuat...' : '↻ Refresh' }}
      </button>
    </header>

    <p v-if="lastUpdated" class="last-updated">
        Terakhir diperbarui: {{ lastUpdated }}
    </p>

    <div v-if="notice" class="notice-message">
      {{ notice }}
    </div>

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

        <div class="platform-actions">
          <button
            v-if="platform.id === 'threads'"
            class="connect-btn"
            :disabled="connectingThreads"
            @click="connectThreads"
          >
            {{
              connectingThreads
                ? 'Mengarahkan ke Threads...'
                : platforms.threads?.connected
                  ? 'Hubungkan Ulang Threads'
                  : 'Hubungkan Threads'
            }}
          </button>

          <button
            v-else-if="platform.id === 'facebook'"
            class="connect-btn"
            :disabled="connectingFacebook"
            @click="connectFacebook"
          >
            {{
              connectingFacebook
                ? 'Mengarahkan ke Facebook...'
                : platforms.facebook?.connected
                  ? 'Hubungkan Ulang Facebook'
                  : 'Hubungkan Facebook'
            }}
          </button>

          <span v-else class="coming-soon">
            OAuth segera hadir
          </span>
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

          <div class="account-actions">
            <button
              v-if="account.platform === 'threads' && account.connection_status === 'connected'"
              class="detail-btn"
              :disabled="actionAccountId === account.id"
              @click="refreshToken(account)"
            >
              {{ actionAccountId === account.id ? 'Memproses...' : 'Refresh Token' }}
            </button>

            <button
              v-else-if="account.platform === 'facebook' && account.connection_status === 'connected'"
              class="detail-btn"
              :disabled="actionAccountId === account.id"
              @click="refreshFacebookToken(account)"
            >
              {{ actionAccountId === account.id ? 'Memproses...' : 'Verifikasi Token' }}
            </button>

            <button
              v-if="account.connection_status === 'connected'"
              class="disconnect-btn"
              :disabled="actionAccountId === account.id"
              @click="disconnectAccount(account)"
            >
              Putuskan
            </button>

            <button
              class="detail-btn"
              @click="viewAccount(account)"
            >
              Detail
            </button>
          </div>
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

.notice-message {
  padding: 14px;
  margin-bottom: 18px;
  border-radius: 8px;
  background: #14532d;
  border: 1px solid #22c55e;
  color: #dcfce7;
}

.platform-actions {
  margin-top: 16px;
}

.connect-btn {
  width: 100%;
  padding: 10px 14px;
  border: none;
  border-radius: 8px;
  background: #2563eb;
  color: white;
  font-weight: 600;
  cursor: pointer;
}

.connect-btn:hover:not(:disabled) {
  background: #1d4ed8;
}

.connect-btn:disabled {
  opacity: 0.6;
  cursor: wait;
}

.coming-soon {
  display: inline-block;
  font-size: 12px;
  color: #94a3b8;
}

.account-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.disconnect-btn {
  padding: 8px 12px;
  border: 1px solid #7f1d1d;
  border-radius: 7px;
  background: #450a0a;
  color: #fecaca;
  cursor: pointer;
}

.disconnect-btn:disabled,
.detail-btn:disabled {
  opacity: 0.6;
  cursor: wait;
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
