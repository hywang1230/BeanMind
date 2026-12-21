/// <reference types="node" />
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import accountsSrc from './AccountsPage.vue?raw'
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
})
