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

/** Option label keeps alias/leaf and full Beancount path so duplicate leaf names stay distinguishable. */
export function accountOptionLabel(account: Pick<Account, 'name' | 'alias'>): string {
  const parts = account.name.split(':')
  const leaf = parts[parts.length - 1] || account.name
  const alias = account.alias.trim()
  const display = alias && alias !== leaf ? `${alias}（${leaf}）` : leaf
  return `${display} · ${account.name}`
}

const rootLabels: Record<string, string> = {
  Assets: '资产', Liabilities: '负债', Equity: '权益', Expenses: '支出', Income: '收入',
}

export interface AccountSelectOption {
  value: string
  label: string
  hint?: string
  keywords?: string
}

/** Friendly primary name with a compact path context hint; full path stays searchable. */
export function accountSelectOption(account: Pick<Account, 'name' | 'alias' | 'kind'>): AccountSelectOption {
  const parts = account.name.split(':')
  const leaf = parts[parts.length - 1] || account.name
  const alias = account.alias.trim()
  const kind = kindLabels[account.kind] ?? ''
  const label = alias && alias !== leaf ? alias : labels[leaf] || alias || leaf

  const hints: string[] = []
  if (kind && kind !== label) hints.push(kind)
  const parents = parts.slice(1, -1)
  for (const part of parents) {
    const text = labels[part] ?? part
    if (text === label || text === kind || (kind && (text.includes(kind) || kind.includes(text)))) continue
    hints.push(text)
  }
  if (alias && alias !== leaf && leaf !== kind) hints.push(labels[leaf] ?? leaf)
  if (!hints.length) {
    const root = parts[0] ?? ''
    if (root) hints.push(rootLabels[root] ?? root)
    else if (label !== leaf) hints.push(leaf)
  }

  const keywords = [
    account.name, account.alias, leaf, account.kind, kind,
    ...parts, ...parents.map(part => labels[part] ?? ''), labels[leaf] ?? '', rootLabels[parts[0] ?? ''] ?? '',
  ].filter(Boolean).join(' ')

  return { value: account.name, label, hint: hints.join(' · ') || undefined, keywords }
}

export function accountSelectOptions(list: Account[]): AccountSelectOption[] {
  return list.map(accountSelectOption)
}
