/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import accountsSrc from './AccountsPage.vue?raw'
import appleSelectSrc from './AppleSelect.vue?raw'
import composerSrc from './TransactionComposer.vue?raw'
import currenciesSrc from './CurrenciesRatesPage.vue?raw'
import reconcileSrc from './ReconcileWorkbenchPage.vue?raw'
import reimbursementsSrc from './ReimbursementsPage.vue?raw'
import transactionsSrc from './TransactionsPage.vue?raw'

const themeCss = readFileSync(resolve(process.cwd(), 'src/v5/theme.css'), 'utf8')

describe('Mobile layout regression guards', () => {
  it('prevents Tailwind from treating .row-2 form rows as grid-row utilities', () => {
    expect(themeCss).toContain('.row-2 { grid-row: auto; }')
  })

  it('anchors the more sheet to the bottom instead of stretching full screen', () => {
    expect(themeCss).toMatch(/\.more-sheet\s*\{[^}]*top:\s*auto;[^}]*max-height:\s*88dvh;/s)
  })

  it('keeps the reimbursement drawer form rows and bottom sheet layout', () => {
    expect(reimbursementsSrc).toContain('<fieldset :disabled="locked" class="reimb-fieldset">')
    expect(reimbursementsSrc).toContain('<div class="form-grid">')
    expect(reimbursementsSrc).toMatch(/\.reimb-fieldset\s*\{[^}]*display:\s*block;/s)
    expect(reimbursementsSrc).toMatch(/@media\(max-width:767px\)\s*\{[\s\S]*\.v5-reimb-drawer\s*\{[^}]*max-height:\s*94dvh;/)
  })

  it('lays out the mobile batch toolbar in two intentional rows', () => {
    expect(transactionsSrc).toContain('class="batch-flag"')
    expect(transactionsSrc).toContain('class="batch-clear"')
    expect(transactionsSrc).toMatch(/\.batch-flag\s*\{\s*order:\s*1;\s*\}/)
    expect(transactionsSrc).toMatch(/\.batch-clear\s*\{\s*order:\s*2;\s*\}/)
    expect(transactionsSrc).toMatch(/\.batch-group\s*\{[^}]*order:\s*3;[^}]*grid-template-columns:/s)
  })

  it('keeps key mobile drawers and panes above navigation with readable controls', () => {
    expect(accountsSrc).toMatch(/\.accounts\s*:deep\(\.shade\),\s*\.accounts\s*:deep\(\.drawer\)\s*\{[^}]*z-index:\s*35;/s)
    expect(reconcileSrc).toMatch(/@media\(max-width:767px\)\s*\{[\s\S]*\.right-pane\s*\{[^}]*position:\s*static;[^}]*order:\s*-1;/)
    expect(currenciesSrc).toMatch(/\.curr-actions\s*\{[^}]*flex-wrap:\s*nowrap;/s)
    expect(currenciesSrc).toMatch(/\.safe-controls\s*\{[^}]*grid-template-columns:\s*minmax\(0,1fr\);/s)
  })

  it('isolates scrolling inside the transaction composer body so the sheet and keypad do not wobble on touch', () => {
    expect(composerSrc).toContain('class="composer-scroll"')
    expect(composerSrc).toMatch(/\.v5-shade\s*\{[^}]*touch-action:\s*none;[^}]*overscroll-behavior:\s*none;/s)
    expect(composerSrc).toMatch(/\.v5-composer\s*\{[^}]*overflow:\s*hidden;[^}]*overscroll-behavior:\s*none;[^}]*touch-action:\s*none;/s)
    expect(composerSrc).toMatch(/\.composer-scroll\s*\{[^}]*overflow-y:\s*auto;[^}]*overflow-x:\s*hidden;[^}]*overscroll-behavior:\s*none;[^}]*touch-action:\s*pan-y;/s)
    expect(composerSrc).not.toMatch(/\.keypad-wrap\.mobile-sticky\s*\{[^}]*position:\s*sticky;/s)
  })

  it('renders explicit date filter placeholders so empty date inputs are not blank on iOS', () => {
    expect(transactionsSrc).toContain("{{ startDate || '开始日期' }}")
    expect(transactionsSrc).toContain("{{ endDate || '结束日期' }}")
    expect(transactionsSrc).toMatch(/\.date-field\s*\{[^}]*position:\s*relative;/s)
    expect(transactionsSrc).toMatch(/\.compact-date\s*\{[^}]*position:\s*absolute;[^}]*opacity:\s*0;/s)
  })

  it('stacks AppleSelect primary label above hint and widens the funding account column', () => {
    expect(appleSelectSrc).toMatch(/\.as-value\s*\{[^}]*flex-direction:\s*column;/s)
    expect(composerSrc).toContain('class="composer-grid-2 composer-funding-row"')
    expect(composerSrc).toMatch(/\.composer-funding-row\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1\.45fr\)/s)
  })
})
