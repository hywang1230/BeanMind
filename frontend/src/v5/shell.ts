import type { InjectionKey, Ref } from 'vue'
import type { TemplateRecord } from './transactions'

export type ShellContext = {
  appVersion: Ref<string>
  templates: Ref<TemplateRecord[]>
  ledgerTick: Ref<number>
  lastNotice: Ref<string>
  activeMonth: Ref<string>
  operatingCurrency: Ref<string>
  openReimbCount: Ref<number>
  openReimbTotals: Ref<Record<string, string>>
  pendingRecCount: Ref<number>
  shiftMonth: (delta: number) => void
  openComposer: (preset?: TemplateRecord | null) => void
  openTemplateManager: () => void
  reloadTemplates: () => Promise<void>
}

export const SHELL_KEY: InjectionKey<ShellContext> = Symbol('v5-shell')
