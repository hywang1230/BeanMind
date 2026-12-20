import { addAmounts } from '../utils/decimal'

export interface Account {
  name: string
  alias: string
  kind: string
  open_date: string
  close_date: string | null
  active: boolean
  sort_order: number
  currencies: string[]
  balances: Record<string, string>
  credit_limit: string | null
  credit_limit_currency: string | null
  statement_day: number | null
  due_day: number | null
  last_reconciled_date?: string | null
}
export interface AccountList { version: string; currency: string; accounts: Account[] }
export interface Group { root: string; label: string; kinds: string[]; category?: boolean }

export const groups: Group[] = [
  { root: 'Assets', label: '资产', kinds: ['bank', 'wallet', 'cash', 'investment', 'receivable', 'asset'] },
  { root: 'Liabilities', label: '负债', kinds: ['credit', 'loan', 'liability'] },
  { root: 'Equity', label: '权益', kinds: ['equity'] },
  { root: 'Expenses', label: '支出分类', kinds: ['expense'], category: true },
  { root: 'Income', label: '收入分类', kinds: ['income'], category: true },
]
export const kindLabels: Record<string, string> = {
  bank: '银行存款', wallet: '电子钱包', cash: '现金', investment: '投资理财', receivable: '应收待报销',
  credit: '信用卡', credit_card: '信用卡', loan: '贷款', equity: '权益', expense: '支出', income: '收入',
  asset: '其他资产', liability: '其他负债',
}
const labels: Record<string, string> = {
  Bank: '银行', Wallet: '钱包', Investment: '投资理财', Receivables: '应收款',
  CreditCard: '信用卡', 'Opening-Balances': '期初余额',
}
export interface Row { name: string; label: string; depth: number; account?: Account }

/** Retain server sibling order. A path component without its own open is just a branch. */
export function treeRows(accounts: Account[], root: string, showAll: boolean) {
  const rows = new Map<string, Row>()
  for (const account of accounts) {
    if (!account.name.startsWith(`${root}:`) || (!showAll && !account.active)) continue
    let name = root
    account.name.split(':').slice(1).forEach((part, depth) => {
      name += `:${part}`
      if (name === account.name) {
        const label = account.alias === part ? labels[part] ?? part : account.alias
        rows.set(name, { name, depth, label, account })
      } else if (!rows.has(name)) {
        rows.set(name, { name, depth, label: labels[part] || part })
      }
    })
  }
  return [...rows.values()]
}

/** A negative liability is debt; don't treat unrelated currency balances as limit-currency debt. */
export function availableCredit(account: Account) {
  const code = account.credit_limit_currency
  if (!code || !account.credit_limit || Object.keys(account.balances).some(c => c !== code)) return null
  return addAmounts(account.credit_limit, account.balances[code] ?? '0')
}
