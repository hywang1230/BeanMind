/** Pure v5 transaction helpers. Exact BigInt/string decimal arithmetic only; zero parseFloat/Number math. */

import { addAmounts, isPositive, negateAmount, parseDecimal, quantizeAmount } from '../utils/decimal'
import type { Account } from './accounts'

export type TxMode = 'expense' | 'income' | 'transfer'

export type CommodityInfo = { code: string; precision: number }

export type PayeeSuggestion = {
  payee: string
  count: number
  last_date: string
  last_tx_kind: string
  last_category: string | null
  last_account: string | null
  last_currency: string
  last_narration: string
}

export type Suggestions = {
  operating_currency: string
  commodities: CommodityInfo[]
  recent_accounts: {
    expense: { categories: string[]; funding: string[] }
    income: { categories: string[]; funding: string[] }
    transfer: { from: string[]; to: string[] }
  }
  recent_payees: PayeeSuggestion[]
}

export type TemplatePayload = {
  account?: string
  category?: string
  to_account?: string
  amount?: string
  currency?: string
  payee?: string
  narration?: string
  tags?: string[]
}

export type TemplateRecord = {
  id: string
  name: string
  icon: string | null
  tx_kind: TxMode
  payload: TemplatePayload
  is_pinned: boolean
  use_count: number
  sort_order: number
  created_at: string
}

export type PostingInput = {
  account: string
  amount: string
  currency: string
  total_price?: string
  price_currency?: string
}

export type SplitLeg = { account: string; amount: string }

/** Exact decimal division source / target rounded half-up to 4..6 decimal places via BigInt. */
export function impliedRate(sourceAmount: string, targetAmount: string, decimals = 6): string {
  if (!isPositive(sourceAmount) || !isPositive(targetAmount)) return ''
  const s = parseDecimal(sourceAmount)
  const t = parseDecimal(targetAmount)
  const scaleDiff = t.scale - s.scale + decimals
  let num = BigInt(s.digits)
  let den = BigInt(t.digits)
  if (scaleDiff >= 0) num *= 10n ** BigInt(scaleDiff)
  else den *= 10n ** BigInt(-scaleDiff)
  const scaled = (num * 2n + den) / (den * 2n)
  const raw = scaled.toString().padStart(decimals + 1, '0')
  const cut = raw.length - decimals
  const frac = raw.slice(cut).replace(/0+$/, '')
  return frac ? `${raw.slice(0, cut)}.${frac}` : raw.slice(0, cut)
}

export function accountSupportsCurrency(account: Account, currency: string): boolean {
  return account.currencies.length === 0 || account.currencies.includes(currency)
}

export function activeByRoot(accounts: Account[], roots: string[]): Account[] {
  return accounts.filter(a => a.active && roots.some(r => a.name.startsWith(`${r}:`)))
}

export function orderedRecommended(candidates: Account[], recommendedNames: string[], limit = 6): Account[] {
  const byName = new Map(candidates.map(a => [a.name, a]))
  const picked: Account[] = []
  const seen = new Set<string>()
  for (const name of recommendedNames) {
    const acc = byName.get(name)
    if (acc && !seen.has(name)) {
      picked.push(acc)
      seen.add(name)
    }
    if (picked.length >= limit) return picked
  }
  for (const acc of candidates) {
    if (!seen.has(acc.name)) {
      picked.push(acc)
      seen.add(acc.name)
    }
    if (picked.length >= limit) break
  }
  return picked
}

export function buildSplitPostings(
  mode: 'expense' | 'income',
  fundingAccount: string,
  legs: SplitLeg[],
  currency: string,
  precision: number,
): PostingInput[] | null {
  if (!fundingAccount || legs.length < 2) return null
  let total = '0'
  const postings: PostingInput[] = []
  for (const leg of legs) {
    if (!leg.account || !isPositive(leg.amount)) return null
    const q = quantizeAmount(leg.amount, precision)
    if (!isPositive(q)) return null
    total = addAmounts(total, q)
    postings.push({
      account: leg.account,
      amount: mode === 'expense' ? q : quantizeAmount(negateAmount(q), precision),
      currency,
    })
  }
  const totalQ = quantizeAmount(total, precision)
  postings.push({
    account: fundingAccount,
    amount: mode === 'expense' ? quantizeAmount(negateAmount(totalQ), precision) : totalQ,
    currency,
  })
  return postings
}

export function buildTransferPostings(params: {
  fromAccount: string
  toAccount: string
  sourceAmount: string
  sourceCurrency: string
  sourcePrecision: number
  targetAmount: string
  targetCurrency: string
  targetPrecision: number
  feeAmount?: string
  feeAccount?: string
}): { postings: PostingInput[]; totalDebit: string } | null {
  const {
    fromAccount,
    toAccount,
    sourceAmount,
    sourceCurrency,
    sourcePrecision,
    targetAmount,
    targetCurrency,
    targetPrecision,
    feeAmount = '',
    feeAccount = '',
  } = params
  if (!fromAccount || !toAccount || fromAccount === toAccount || !isPositive(sourceAmount)) return null
  const srcQ = quantizeAmount(sourceAmount, sourcePrecision)
  if (!isPositive(srcQ)) return null

  const hasFee = isPositive(feeAmount)
  const feeQ = hasFee ? quantizeAmount(feeAmount, sourcePrecision) : ''
  if (hasFee && (!feeAccount || !isPositive(feeQ))) return null
  const totalDebit = hasFee ? quantizeAmount(addAmounts(srcQ, feeQ), sourcePrecision) : srcQ
  const negDebit = quantizeAmount(negateAmount(totalDebit), sourcePrecision)

  if (sourceCurrency === targetCurrency) {
    const postings: PostingInput[] = [
      { account: toAccount, amount: srcQ, currency: sourceCurrency },
    ]
    if (hasFee) {
      postings.push({ account: feeAccount, amount: feeQ, currency: sourceCurrency })
    }
    postings.push({ account: fromAccount, amount: negDebit, currency: sourceCurrency })
    return { postings, totalDebit }
  }

  if (!isPositive(targetAmount)) return null
  const dstQ = quantizeAmount(targetAmount, targetPrecision)
  if (!isPositive(dstQ)) return null

  const postings: PostingInput[] = [
    {
      account: toAccount,
      amount: dstQ,
      currency: targetCurrency,
      total_price: srcQ,
      price_currency: sourceCurrency,
    },
  ]
  if (hasFee) {
    postings.push({ account: feeAccount, amount: feeQ, currency: sourceCurrency })
  }
  postings.push({ account: fromAccount, amount: negDebit, currency: sourceCurrency })
  return { postings, totalDebit }
}

export function splitSum(legs: SplitLeg[], precision = 2): string {
  let total = '0'
  for (const leg of legs) {
    if (isPositive(leg.amount)) total = addAmounts(total, leg.amount)
  }
  return quantizeAmount(total, precision)
}

export type PostingView = {
  account: string
  account_alias: string
  root_type: string
  amount: string
  currency: string
  cost: string | null
  cost_currency: string | null
  price: string | null
  total_price: string | null
  price_currency: string | null
  flag: string | null
}

export type RefundSummary = {
  currency: string
  original_amount: string
  refunded_amount: string
  net_amount: string
  refund_ids: string[]
}

export type TransactionView = {
  id: string
  tx_date: string
  flag: string
  tx_kind: string
  is_complex: boolean
  payee: string | null
  narration: string
  tags: string[]
  links: string[]
  content_hash: string
  postings: PostingView[]
  refund_summary: RefundSummary | null
}

export type TransactionDetail = TransactionView & {
  refunds: TransactionView[]
  original_transaction: TransactionView | null
}

export type TransactionListResponse = {
  operating_currency: string
  items: TransactionView[]
  next_cursor: string | null
  has_more: boolean
}

export const TX_KIND_LABELS: Record<string, string> = {
  expense: '支出',
  income: '收入',
  transfer: '转账',
  refund: '退款',
  split: '拆分',
  opening: '期初',
  adjustment: '调整',
  reimburse_out: '垫付',
  reimburse_in: '报销回款',
}

/** Determine the primary display amount and currency for a transaction row (exact string, no float). */
export function txPrimaryAmount(tx: TransactionView): { amount: string; currency: string; sign: '-' | '+' | '' } {
  const { postings, tx_kind } = tx
  if (!postings.length) return { amount: '0', currency: 'CNY', sign: '' }
  if (tx_kind === 'expense' || tx_kind === 'income') {
    const root = tx_kind === 'expense' ? 'Expenses' : 'Income'
    const legs = postings.filter(p => p.root_type === root)
    const currency = legs[0]?.currency
    if (currency) {
      const net = legs.filter(p => p.currency === currency).reduce((sum, p) => addAmounts(sum, p.amount), '0')
      const amount = tx_kind === 'expense' ? net : negateAmount(net)
      return { amount, currency, sign: amount.startsWith('-') ? '' : tx_kind === 'expense' ? '-' : '+' }
    }
  }
  if (tx_kind === 'split') {
    const exp = postings.filter(p => p.root_type === 'Expenses' && isPositive(p.amount))
    if (exp.length) {
      const curr = exp[0]!.currency
      const sum = exp.filter(p => p.currency === curr).reduce((acc, p) => addAmounts(acc, p.amount), '0')
      return { amount: sum, currency: curr, sign: '-' }
    }
  }
  if (tx_kind === 'refund') {
    const recv = postings.find(p => (p.root_type === 'Assets' || p.root_type === 'Liabilities') && isPositive(p.amount))
    if (recv) return { amount: recv.amount, currency: recv.currency, sign: '+' }
  }
  const pos = postings.find(p => isPositive(p.amount)) ?? postings[0]!
  return {
    amount: pos.amount.startsWith('-') ? pos.amount.slice(1) : pos.amount,
    currency: pos.currency,
    sign: '',
  }
}

export function txAccountsSummary(tx: TransactionView): string {
  const names = tx.postings.map(p => p.account_alias)
  return [...new Set(names)].join(' · ')
}

export function txMemoParts(tx: TransactionView): { primary: string; secondary: string } {
  const payee = tx.payee?.trim() ?? ''
  const narration = tx.narration?.trim() ?? ''
  if (payee && narration) return { primary: payee, secondary: narration }
  return { primary: payee || narration, secondary: '' }
}

export function txMemoText(tx: TransactionView): string {
  const { primary, secondary } = txMemoParts(tx)
  return secondary ? `${primary} · ${secondary}` : primary
}

export function txToPresetTemplate(tx: TransactionView): TemplateRecord {
  const kind: TxMode = tx.tx_kind === 'income' ? 'income' : tx.tx_kind === 'transfer' ? 'transfer' : 'expense'
  const primary = txPrimaryAmount(tx)
  const exp = tx.postings.find(p => p.root_type === 'Expenses')
  const inc = tx.postings.find(p => p.root_type === 'Income')
  const from = tx.postings.find(p => (p.root_type === 'Assets' || p.root_type === 'Liabilities') && p.amount.startsWith('-'))
  const to = tx.postings.find(p => (p.root_type === 'Assets' || p.root_type === 'Liabilities') && isPositive(p.amount))
  return {
    id: '',
    name: tx.payee || tx.narration || '复制记账',
    icon: null,
    tx_kind: kind,
    payload: {
      category: kind === 'income' ? inc?.account : kind === 'expense' ? exp?.account : undefined,
      account: kind === 'income' ? (to ?? from)?.account : kind === 'expense' ? (from ?? to)?.account : from?.account,
      to_account: kind === 'transfer' ? to?.account : undefined,
      amount: primary.amount,
      currency: primary.currency,
      payee: tx.payee ?? undefined,
      narration: tx.narration || undefined,
    },
    is_pinned: false,
    use_count: 0,
    sort_order: 100,
    created_at: '',
  }
}

