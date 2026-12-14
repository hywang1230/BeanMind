import type { Posting } from '../api/transactions'
import { addAmounts, compareAmount, isZero, parseDecimal, quantizeAmount } from './decimal'

export type Exchange = {
  toCurrency: string
  toAmount: string
  fee: string
  feeAccount: string
}

export function positiveDecimal(value: string): boolean {
  return typeof value === 'string' && /^\d+(\.\d+)?$/.test(value) && !isZero(value)
}

export function validFee(value: string): boolean {
  return value === '' || /^\d+(\.\d+)?$/.test(value)
}

// Keep all entered decimal places, including prices from existing transactions.
export function money(value: string): string {
  return quantizeAmount(value, Math.max(2, parseDecimal(value).scale))
}

export function debit(principal: string, fee: string): string {
  return money(addAmounts(principal, fee || '0'))
}

export function exchangeRate(principal: string, received: string): string {
  if (!positiveDecimal(principal) || !positiveDecimal(received)) return ''
  const a = parseDecimal(principal)
  const b = parseDecimal(received)
  const numerator = BigInt(a.digits) * 10n ** BigInt(b.scale)
  const denominator = BigInt(b.digits) * 10n ** BigInt(a.scale)
  // Half-up to at least four places, retaining significant digits for tiny rates.
  const scale = 4 + Math.max(0, denominator.toString().length - numerator.toString().length)
  const rounded = (numerator * 10n ** BigInt(scale) + denominator / 2n) / denominator
  const digits = rounded.toString().padStart(scale + 1, '0')
  return `${digits.slice(0, -scale)}.${digits.slice(-scale)}`
}

const funding = (account: string) => /^(Assets|Liabilities):.+/.test(account)
const priced = (p: Posting) => p.total_price != null || p.price_currency != null

export function exchangePostings(from: string, to: string, currency: string, principal: string, exchange: Exchange): Posting[] {
  const { toCurrency, toAmount, fee, feeAccount } = exchange
  const hasFee = positiveDecimal(fee)
  if (!funding(from) || !funding(to) || !currency || !toCurrency || currency === toCurrency
    || !positiveDecimal(principal) || !positiveDecimal(toAmount) || !validFee(fee)
    || (hasFee && !/^Expenses:.+/.test(feeAccount))) {
    throw new Error('跨币种转账信息不完整')
  }
  const postings: Posting[] = [
    { account: from, amount: `-${debit(principal, fee)}`, currency },
    { account: to, amount: money(toAmount), currency: toCurrency, total_price: money(principal), price_currency: currency },
  ]
  if (hasFee) postings.push({ account: feeAccount, amount: money(fee), currency })
  return postings
}

// Only accept a single priced credit, its matching debit and an optional separate fee.
export function inspectTransfer(postings: Posting[]) {
  if (postings.some(p => p.price != null || p.cost != null || p.cost_currency != null || p.flag)) return 'unsupported'
  if (!postings.some(priced) && new Set(postings.map(p => p.currency)).size <= 1) return null
  const target = postings.find(priced)
  const source = postings.find(p => !priced(p) && funding(p.account) && p.amount.startsWith('-'))
  const fee = postings.find(p => !priced(p) && /^Expenses:.+/.test(p.account))
  if (!target || !source || postings.length !== (fee ? 3 : 2)
    || !funding(target.account) || !target.currency || !source.currency || target.currency === source.currency
    || target.price_currency !== source.currency || !target.total_price || !positiveDecimal(target.total_price)
    || !positiveDecimal(target.amount) || !positiveDecimal(source.amount.slice(1))
    || (fee && (fee.currency !== source.currency || !positiveDecimal(fee.amount)))
    || compareAmount(debit(target.total_price, fee?.amount || ''), source.amount.slice(1)) !== 0) {
    return 'unsupported'
  }
  return {
    source, target, principal: target.total_price,
    exchange: { toCurrency: target.currency, toAmount: target.amount, fee: fee?.amount || '', feeAccount: fee?.account || '' },
  }
}
