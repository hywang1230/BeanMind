<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowRight, Check, Landmark, Shapes, Wallet } from 'lucide-vue-next'
import { CheckboxRoot, CheckboxIndicator } from 'reka-ui'
import { useOperation } from './useOperation'
import { usePreferences } from './preferences'

type Account = { key:string; alias:string; kind:string; selected:boolean; balance:string }
const props = defineProps<{ existing:string | null }>()
const emit = defineEmits<{ ready: [] }>()
const prefs=usePreferences()
const { phase, submit, check, checking }=useOperation()
const currency=ref(props.existing || 'CNY')
const step=ref(0)
const steps=['选择主币种','设置账户与分类','录入期初余额']
const accounts=ref<Account[]>([])
const failed=ref(false)
const today=new Date()
const day=ref(`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`)
const funds = computed(()=>accounts.value.filter(a=>!['expense','income'].includes(a.kind)))
const categories = computed(()=>accounts.value.filter(a=>['expense','income'].includes(a.kind)))
const selected = computed(()=>accounts.value.filter(a=>a.selected))
const locked=computed(()=>['saving','unconfirmed','completed'].includes(phase.value))
const invalid=computed(()=>step.value===1 && (!funds.value.some(a=>a.selected) || selected.value.some(a=>!a.alias.trim())))
watch(phase,state=>{if(state==='completed') emit('ready')})
async function load() {
  failed.value=false
  try {
    const res=await fetch('/api/v1/system/bootstrap-templates',{cache:'no-store'})
    if(!res.ok) throw new Error()
    accounts.value=(await res.json()).map((a: Account)=>({...a,selected:!['cash','bonus'].includes(a.key),balance:''}))
  }catch{failed.value=true}
}
onMounted(load)
async function next(skip=false) {
  if(locked.value || invalid.value) return
  if(step.value<2) { step.value++; return }
  await submit('/api/v1/system/bootstrap',{
    currency:currency.value,day:day.value,
    accounts:selected.value.map(({key,alias,balance})=>({key,alias:alias.trim(),balance:skip?'0':balance||'0'})),
  })
}
</script>
<template>
  <main class="setup">
    <div class="eyebrow">新建账本 · 第 {{ step+1 }} 步，共 3 步</div>
    <div class="flex gap-2 my-4" aria-hidden="true"><span v-for="i in 3" :key="i" class="track" :class="{done:i<=step+1}"></span></div>
    <form class="panel" @submit.prevent="next()">
      <h1>{{ steps[step] }}</h1>
      <fieldset :disabled="locked">
        <template v-if="step===0">
          <p class="hint">收支和资产报表将以这个币种汇总。以后也可以记录外币交易。</p>
          <div class="grid gap-3 sm:grid-cols-2">
            <label v-for="[code,label] in [['CNY','人民币'],['USD','美元'],['HKD','港币'],['JPY','日元']]" :key="code" class="choice" :class="{picked:currency===code}">
              <input v-model="currency" type="radio" :value="code" :disabled="!!existing" />
              {{ label }} <span>{{ code }}</span>
            </label>
          </div>
        </template>
        <template v-else-if="step===1">
          <p class="hint">勾选常用项目，点名称可直接修改。请至少选择一个资金账户。</p>
          <div v-for="(group,i) in [funds,categories]" :key="i">
            <h2><component :is="i?Shapes:Landmark" :size="18"/>{{ i?'收支分类':'资金账户' }}</h2>
            <div class="grid gap-2 sm:grid-cols-2">
              <div v-for="a in group" :key="a.key" class="choice compact" :class="{picked:a.selected}">
                <CheckboxRoot v-model="a.selected" :aria-label="'选择'+a.alias" class="box"><CheckboxIndicator><Check :size="16"/></CheckboxIndicator></CheckboxRoot>
                <input v-model="a.alias" :aria-label="a.key+' 名称'" :disabled="!a.selected" maxlength="60"/>
                <small v-if="i">{{ a.kind==='income'?'收入':'支出' }}</small>
              </div>
            </div>
          </div>
        </template>
        <template v-else>
          <p class="hint">填入建账当天的余额，不计入收入。信用卡欠款填正数，留空即为零。</p>
          <label class="balance">建账日期<input v-model="day" required type="date"/></label>
          <label v-for="a in funds.filter(a=>a.selected)" :key="a.key" class="balance">
            <span><Wallet :size="17"/>{{ a.alias }}{{ a.kind==='credit'?'欠款':'' }}</span>
            <input v-model="a.balance" :type="prefs.hidden?'password':'text'" inputmode="decimal" :pattern="currency==='JPY'?'[0-9]{1,20}':'[0-9]{1,20}([.][0-9]{1,2})?'" :placeholder="currency+' 0'" />
          </label>
        </template>
      </fieldset>
      <p v-if="failed" role="alert">未能加载账户模板。<button type="button" @click="load">重试</button></p>
      <p v-if="phase==='failed'" role="alert">请检查日期、账户名称和金额精度。</p>
      <p v-if="phase==='unconfirmed'" role="alert">提交结果未确认。<button type="button" :disabled="checking" @click="check">核对提交结果</button></p>
      <footer class="flex items-center justify-between gap-2 mt-7">
        <button type="button" v-if="step>0" :disabled="locked" @click="step--"><ArrowLeft :size="16"/>上一步</button>
        <button type="button" v-if="step===2" :disabled="locked" @click="next(true)">跳过余额</button>
        <button class="primary ml-auto" :disabled="locked || invalid || !accounts.length">{{step===2?'完成建账':'下一步'}} <ArrowRight :size="16"/></button>
      </footer>
    </form>
  </main>
</template>
