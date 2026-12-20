import { createRouter, createWebHashHistory } from 'vue-router'
import { ref } from 'vue'

export const locked = ref(false)
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/home' },
    { path: '/home', component: () => import('./HomePage.vue') },
    { path: '/transactions', component: () => import('./TransactionsPage.vue') },
    { path: '/budgets', component: () => import('./BudgetsPage.vue') },
    { path: '/reimbursements', component: () => import('./ReimbursementsPage.vue') },
    { path: '/accounts', component: () => import('./AccountsPage.vue'), props: { categories: false } },
    { path: '/categories', component: () => import('./AccountsPage.vue'), props: { categories: true } },
    { path: '/reports', component: () => import('./ReportsPage.vue') },
    { path: '/tags', component: () => import('./TagsProjectsPage.vue') },
    { path: '/recurring', component: () => import('./RecurringPage.vue') },
    { path: '/reconcile', component: () => import('./ReconcileWorkbenchPage.vue') },
    { path: '/currencies', component: () => import('./CurrenciesRatesPage.vue') },
    { path: '/health', component: () => import('./HealthPage.vue') },
    { path: '/:pathMatch(.*)*', redirect: '/home' },
  ],
  scrollBehavior: () => ({ top: 0 }),
})
router.beforeEach(() => !locked.value)
window.addEventListener('beforeunload', event => {
  if (locked.value) event.preventDefault()
})
