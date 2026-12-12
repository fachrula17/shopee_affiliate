
import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  {
    path: '/',
    name: 'dashboard',
    component: () => import('../views/HomeView.vue')
  },
  {
    path: '/office',
    name: 'virtual-office',
    component: () => import('../views/VirtualOfficeView.vue')
  },
  {
    path: '/catalog',
    name: 'catalog',
    component: () => import('../views/CatalogImportView.vue')
  },
  {
    path: '/approval',
    name: 'approval',
    component: () => import('../views/PublishingApprovalView.vue')
  },
  {
    path: '/social-accounts',
    name: 'social-accounts',
    component: () => import('../views/SocialAccountsView.vue')
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

export default router
