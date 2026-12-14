<template>
  <template v-if="transfer && transfer !== 'unsupported'">
    <van-cell title="转出本金" :value="`${transfer.principal} ${transfer.source.currency}`" />
    <van-cell title="转入金额" :value="`${transfer.target.amount} ${transfer.target.currency}`" />
    <van-cell title="汇率" :value="`1 ${transfer.target.currency} = ${exchangeRate(transfer.principal, transfer.target.amount)} ${transfer.source.currency}`" />
    <van-cell v-if="transfer.exchange.fee" title="手续费（另扣）" :value="`${transfer.exchange.fee} ${transfer.source.currency}`" />
    <van-cell title="合计扣款" :value="`${transfer.source.amount.slice(1)} ${transfer.source.currency}`" />
  </template>
  <van-notice-bar v-else-if="transfer === 'unsupported'" text="复杂分录仅支持查看" />
  <van-cell v-for="(posting, index) in postings" :key="index" :title="posting.account"
    :value="`${posting.currency} ${posting.amount}`"
    :label="priceLabel(posting)" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Posting } from '../api/transactions'
import { exchangeRate, inspectTransfer } from '../utils/transfer'

function priceLabel(posting: Posting) {
  const labels = []
  if (posting.total_price != null) labels.push(`总价 ${posting.total_price} ${posting.price_currency ?? '—'}`)
  if (posting.price != null) labels.push(`单价 ${posting.price} ${posting.price_currency ?? '—'}`)
  if (posting.cost != null) labels.push(`成本 ${posting.cost} ${posting.cost_currency ?? '—'}`)
  if (posting.price_currency && posting.price == null && posting.total_price == null) labels.push(`价格币种 ${posting.price_currency}`)
  return labels.join(' · ')
}

const props = defineProps<{ postings: Posting[] }>()
const transfer = computed(() => inspectTransfer(props.postings))
</script>
