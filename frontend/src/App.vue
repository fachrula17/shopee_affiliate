
<script setup>
import { RouterView, RouterLink } from 'vue-router'
</script>

<template>
  <div class="app-shell">
    <nav class="main-navigation">
      <RouterLink to="/" class="nav-link" exact-active-class="active">
        Dashboard
      </RouterLink>

      <RouterLink to="/office" class="nav-link" active-class="active">
        Virtual Office 3D
      </RouterLink>

      <RouterLink to="/catalog" class="nav-link" active-class="active">
        Affiliate Catalog
      </RouterLink>

      <RouterLink to="/approval" class="nav-link" active-class="active">
        Publishing Approval
      </RouterLink>

      <RouterLink to="/social-accounts" class="nav-link" active-class="active">
        Social Accounts
      </RouterLink>
    </nav>

    <RouterView />
  </div>
</template>

<style>
.main-navigation {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding: 14px 24px;
  background: #0f172a;
  border-bottom: 1px solid #334155;
}

.nav-link {
  padding: 9px 14px;
  border-radius: 8px;
  color: #cbd5e1;
  text-decoration: none;
  font-size: 14px;
  transition: background 0.2s;
}

.nav-link:hover {
  background: #334155;
}

.nav-link.active {
  background: #2563eb;
  color: white;
}

@media (max-width: 600px) {
  .main-navigation {
    padding: 10px;
    gap: 6px;
  }

  .nav-link {
    padding: 8px 10px;
    font-size: 12px;
  }
}
</style>
