// Mock reconciliation findings.
//
// Deterministic on purpose: a seeded random generator means the same 84 findings on every
// reload, so screenshots and demo scripts stay reproducible. The first five findings are
// hand-written and mirror scenarios that really exist in the pipeline's test data
// (golden customer 4521, a dormant account with a usage spike, an orphan invoice...).
//
// To plug in the real thing later, replace `buildFindings()` with a fetch to an API that
// reads the Gold tables and keep the same object shape (see `build()` below).

import { fmtDate, fmtInt, fmtMoney } from '../lib/format'

export const NOW_ISO = '2026-10-28T17:00:00+01:00'
const NOW = new Date(NOW_ISO)
const HOUR = 3_600_000
const DAY = 24 * HOUR
export const GOLD_RUN_ID = '20261028T155331Z'
const PERIOD = 'Sep 2026'
const PERIOD_INVOICE_DATE = '2026-09-30'

// ---------------------------------------------------------------- vocabulary ---------
export const TYPE_META = {
  underbilling:          { label: 'Underbilling' },
  unbilled_service:      { label: 'Unbilled service' },
  plan_mismatch:         { label: 'Plan mismatch' },
  overbilling:           { label: 'Overbilling' },
  duplicate_transaction: { label: 'Duplicate transaction' },
  orphan_invoice:        { label: 'Orphan invoice' },
  period_mismatch:       { label: 'Period mismatch' },
}

// Evidence level = how sure we are that the money is real (see the legend in the Inspector).
export const TIER_META = {
  verified:  { label: 'Verified',  short: 'Verified leakage',   hint: 'Contract, usage and invoice records agree on the facts. Safe to bill or credit.' },
  estimated: { label: 'Estimated', short: 'Estimated exposure', hint: 'Based on usage logs only. No active contract confirms it is billable yet.' },
  anomaly:   { label: 'Anomaly',   short: 'Detected anomaly',   hint: 'A data defect: records cannot be linked reliably, so no amount is certain.' },
}

export const STATUSES = ['open', 'investigating', 'resolved']
export const STATUS_LABEL = { open: 'Open', investigating: 'Investigating', resolved: 'Resolved' }

export const DIRECTION_LABEL = {
  leakage: 'Revenue not collected',
  overbilled: 'Customer over-charged',
  unknown: 'Amount at risk',
}

// ---------------------------------------------------------------- catalogues --------
const PLANS = [
  { name: 'Fiber Basic 100',      fee: 29 },
  { name: 'Fiber Pro 500',        fee: 59 },
  { name: 'Fiber Business 1G',    fee: 129 },
  { name: 'Mobile Pro 50GB',      fee: 35 },
  { name: '5G Max Unlimited',     fee: 79 },
  { name: 'IoT Connect 100 SIMs', fee: 199 },
  { name: 'SD-WAN Managed',       fee: 349 },
]
const API_PLAN = { name: 'API Platform Pro', fee: 100 }

const USAGE_METRICS = [
  { metric: 'International voice', unit: 'min',      rate: 0.12,  qty: [400, 6000] },
  { metric: 'Data roaming',        unit: 'GB',       rate: 4.5,   qty: [20, 400] },
  { metric: 'A2P SMS',             unit: 'messages', rate: 0.018, qty: [20000, 300000] },
  { metric: 'API calls',           unit: 'calls',    rate: 0.002, qty: [50000, 900000] },
]
const API_METRIC = USAGE_METRICS[3]

const CITIES = ['Casablanca', 'Rabat', 'Marrakech', 'Tangier', 'Fès', 'Agadir', 'Oujda', 'Kenitra']
const NAME_PREFIXES = ['Atlas', 'Nova', 'Sahara', 'Medina', 'Cedar', 'Orion', 'Argan', 'Zellij', 'Global', 'Tech', 'Data', 'Cloud']
const NAME_SUFFIXES = ['Digital', 'Logistics', 'Retail', 'Systems', 'Consulting', 'Labs', 'Solutions', 'Networks']

// ---------------------------------------------------------------- tiny helpers ------
function mulberry32(seed) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const pick = (rng, list) => list[Math.floor(rng() * list.length)]
const int = (rng, lo, hi) => lo + Math.floor(rng() * (hi - lo + 1))
const r2 = (n) => Math.round(n * 100) / 100
const row = (label, crm, billing, mismatch) => ({ label, crm, billing, mismatch: mismatch ?? crm !== billing })

function makeCustomer(rng, opts = {}) {
  const key = opts.customerNumber ?? int(rng, 1001, 6000)
  return {
    key,
    crmId: `CUST-${String(key).padStart(5, '0')}`,
    billingId: `cust_${key}`,
    name: opts.name ?? `${pick(rng, NAME_PREFIXES)} ${pick(rng, NAME_SUFFIXES)} ${key}`,
    segment: pick(rng, ['SME', 'SME', 'Enterprise']),
    city: pick(rng, CITIES),
  }
}

function makeUsage(rng, opts = {}) {
  const m = opts.metric ?? pick(rng, USAGE_METRICS)
  const quantity = opts.qty ?? int(rng, m.qty[0], m.qty[1])
  return { metric: m.metric, unit: m.unit, rate: m.rate, quantity, expected: r2(quantity * m.rate) }
}

const usageNoun = (u) => (u.metric === 'API calls'
  ? `${fmtInt(u.quantity)} API calls`
  : `${fmtInt(u.quantity)} ${u.unit} of ${u.metric.toLowerCase()}`)
const usageLabel = (u) => `${fmtMoney(u.expected)} for ${fmtInt(u.quantity)} ${u.unit}`

// ---------------------------------------------------------------- type builders ----
// Each builder returns the type-specific part of a finding. `ctx` = { rng, customer, invoiceId, opts }.

function buildUnderbilling({ rng, customer, invoiceId, opts }) {
  const usage = makeUsage(rng, opts)
  const plan = usage.metric === 'API calls' ? API_PLAN : pick(rng, PLANS)
  const ratio = 0.15 + rng() * 0.6
  const billedUsage = r2(usage.expected * ratio)
  const exposure = r2(usage.expected - billedUsage)
  return {
    tier: 'verified', direction: 'leakage', exposure, plan: plan.name,
    summary: `Usage invoiced at ${Math.round(ratio * 100)}% of its contracted value`,
    explanation: `Usage logs show ${usageNoun(usage)} in ${PERIOD}, worth ${fmtMoney(usage.expected)} at the contracted rate of ${fmtMoney(usage.rate)} per ${usage.unit.replace(/s$/, '')}. The invoice charged ${fmtMoney(billedUsage)} for it, so ${fmtMoney(exposure)} was not collected.`,
    likelyCause: 'The rating step probably applied a lower price tier than the contract specifies.',
    nextStep: 'Ask Billing Operations to re-rate the period and issue a supplementary invoice.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', 'Active', 'Invoiced', false),
      row('Plan', plan.name, plan.name),
      row('Monthly plan fee', fmtMoney(plan.fee), fmtMoney(plan.fee)),
      row('Usage charge', usageLabel(usage), fmtMoney(billedUsage)),
      row('Invoice', `One invoice for ${PERIOD}`, invoiceId, false),
      row('Billing period', PERIOD, PERIOD),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(PERIOD_INVOICE_DATE), false),
    ],
    usage: { ...usage, billedUsage },
    math: { expectedLabel: 'Expected usage charge', expected: usage.expected, billed: billedUsage },
  }
}

function buildUnbilled({ rng, customer, invoiceId, opts }) {
  const crmStatus = opts.crmStatus ?? (rng() < 0.8 ? 'Active' : pick(rng, ['Suspended', 'Cancelled']))
  const active = crmStatus === 'Active'
  const usage = makeUsage(rng, opts)
  const plan = usage.metric === 'API calls' ? API_PLAN : pick(rng, PLANS)
  const noInvoice = opts.variant ? opts.variant === 'noInvoice' : rng() < 0.4
  const exposure = r2(noInvoice ? usage.expected + plan.fee : usage.expected)
  const billingState = noInvoice ? 'No invoice found' : 'Invoiced'

  const explanation = active
    ? `The contract is active and ${usageNoun(usage)} were recorded in ${PERIOD}, worth ${fmtMoney(usage.expected)}. ${noInvoice ? `No invoice exists for the period, so the plan fee of ${fmtMoney(plan.fee)} is missing too.` : 'The invoice exists but its usage line is 0.00.'}`
    : `CRM marks this account as ${crmStatus.toLowerCase()}, yet ${usageNoun(usage)} were recorded in ${PERIOD} (${fmtMoney(usage.expected)}). Nothing was billed. Without an active contract we cannot confirm this usage is billable, so the amount stays an estimate.`

  return {
    tier: active ? 'verified' : 'estimated', direction: 'leakage', exposure, plan: plan.name,
    summary: active ? (noInvoice ? 'No invoice for the period' : 'Usage recorded, usage line billed at 0.00') : `Usage on a ${crmStatus.toLowerCase()} account, nothing billed`,
    explanation,
    likelyCause: active
      ? (noInvoice ? 'The invoice run skipped this account, or the invoice record was lost.' : 'The usage feed was not linked to the invoice, so the rating engine saw no events.')
      : 'The account was deactivated in CRM while the service stayed provisioned on the network.',
    nextStep: active
      ? 'Bill the missing amount and check why the rating engine saw no usage.'
      : 'Ask Sales whether a contract exists. If not, suspend the service; if yes, fix CRM and bill.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', crmStatus, billingState, !active || noInvoice),
      row('Plan', plan.name, noInvoice ? 'No invoice found' : plan.name, noInvoice),
      row('Monthly plan fee', fmtMoney(plan.fee), noInvoice ? 'Not billed' : fmtMoney(plan.fee), noInvoice),
      row('Usage charge', usageLabel(usage), fmtMoney(0)),
      row('Invoice', `One invoice for ${PERIOD}`, noInvoice ? 'No invoice found' : invoiceId, noInvoice),
      row('Billing period', PERIOD, noInvoice ? 'No invoice found' : PERIOD, noInvoice),
      row('Invoice date', `Within ${PERIOD}`, noInvoice ? 'No invoice found' : fmtDate(PERIOD_INVOICE_DATE), noInvoice),
    ],
    usage: { ...usage, billedUsage: 0 },
    math: { expectedLabel: noInvoice ? 'Expected plan fee and usage' : 'Expected usage charge', expected: exposure, billed: 0 },
  }
}

function buildPlanMismatch({ rng, customer, invoiceId, opts }) {
  const a = opts.crmPlan ?? pick(rng, PLANS)
  let b = opts.billedPlan
  if (!b) { do { b = pick(rng, PLANS) } while (b.fee === a.fee) }
  const months = opts.months ?? int(rng, 1, 4)
  const monthly = Math.abs(a.fee - b.fee)
  const leakage = a.fee > b.fee
  const changeDate = fmtDate(new Date(NOW.getTime() - int(rng, 40, 140) * DAY).toISOString())
  return {
    tier: 'verified', direction: leakage ? 'leakage' : 'overbilled', exposure: r2(monthly * months), plan: a.name,
    summary: `CRM: ${a.name}. Billed: ${b.name}`,
    explanation: `CRM shows ${a.name} (${fmtMoney(a.fee)} per month) since ${changeDate}, but the billing system still invoices ${b.name} (${fmtMoney(b.fee)} per month). The gap of ${fmtMoney(monthly)} per month has run for ${months} billing ${months === 1 ? 'cycle' : 'cycles'}.`,
    likelyCause: 'The plan change was saved in CRM but never sent to the billing system.',
    nextStep: leakage
      ? 'Update the plan in billing and decide with Sales whether to back-bill the difference.'
      : 'Update the plan in billing and credit the customer for the overcharge.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', 'Active', 'Invoiced', false),
      row('Plan', a.name, b.name),
      row('Monthly plan fee', fmtMoney(a.fee), fmtMoney(b.fee)),
      row('Usage charge', 'Not applicable', 'Not applicable', false),
      row('Invoice', `One invoice for ${PERIOD}`, invoiceId, false),
      row('Billing period', PERIOD, PERIOD),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(PERIOD_INVOICE_DATE), false),
    ],
    usage: null,
    math: { expectedLabel: `Plan fee for ${months} ${months === 1 ? 'cycle' : 'cycles'}`, expected: r2(a.fee * months), billed: r2(b.fee * months) },
  }
}

function buildOverbilling({ rng, customer, invoiceId, opts }) {
  const usage = makeUsage(rng, opts)
  const plan = usage.metric === 'API calls' ? API_PLAN : pick(rng, PLANS)
  const billedUsage = r2(usage.expected * (1.2 + rng() * 0.8))
  const exposure = r2(billedUsage - usage.expected)
  return {
    tier: 'verified', direction: 'overbilled', exposure, plan: plan.name,
    summary: 'Invoiced above the recorded usage',
    explanation: `Usage logs show ${usageNoun(usage)} in ${PERIOD}, worth ${fmtMoney(usage.expected)}. The invoice charged ${fmtMoney(billedUsage)}, which is ${fmtMoney(exposure)} more than the customer consumed.`,
    likelyCause: 'The invoice probably included events from another period or another account.',
    nextStep: 'Issue a credit note before the customer disputes the invoice.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', 'Active', 'Invoiced', false),
      row('Plan', plan.name, plan.name),
      row('Monthly plan fee', fmtMoney(plan.fee), fmtMoney(plan.fee)),
      row('Usage charge', usageLabel(usage), fmtMoney(billedUsage)),
      row('Invoice', `One invoice for ${PERIOD}`, invoiceId, false),
      row('Billing period', PERIOD, PERIOD),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(PERIOD_INVOICE_DATE), false),
    ],
    usage: { ...usage, billedUsage },
    math: { expectedLabel: 'Expected usage charge', expected: usage.expected, billed: billedUsage },
  }
}

function buildDuplicate({ rng, customer, invoiceId }) {
  const plan = pick(rng, PLANS)
  const usageBilled = r2(int(rng, 500, 9000) / 100)
  const once = r2(plan.fee + usageBilled)
  const dupId = invoiceId.replace(/\d+$/, (n) => String(Number(n) + 1).padStart(n.length, '0'))
  return {
    tier: 'verified', direction: 'overbilled', exposure: once, plan: plan.name,
    summary: 'Same invoice issued twice',
    explanation: `Two invoices (${invoiceId} and ${dupId}) carry identical lines for ${PERIOD}: ${plan.name} at ${fmtMoney(plan.fee)} plus usage of ${fmtMoney(usageBilled)}. The customer was charged ${fmtMoney(once * 2)} instead of ${fmtMoney(once)}.`,
    likelyCause: 'The invoice export was re-sent after a timeout and imported twice.',
    nextStep: 'Cancel the second invoice and refund or credit it.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', 'Active', 'Invoiced', false),
      row('Plan', plan.name, plan.name),
      row('Monthly plan fee', fmtMoney(plan.fee), `${fmtMoney(plan.fee)} on each of 2 invoices`, true),
      row('Usage charge', fmtMoney(usageBilled), `${fmtMoney(usageBilled)} on each of 2 invoices`, true),
      row('Invoice', `One invoice for ${PERIOD}`, `${invoiceId} and ${dupId}`),
      row('Billing period', PERIOD, PERIOD),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(PERIOD_INVOICE_DATE), false),
    ],
    usage: null,
    math: { expectedLabel: 'Amount due once', expected: once, billed: r2(once * 2) },
  }
}

function buildOrphan({ rng, opts }) {
  const key = opts.orphanNumber ?? int(rng, 8001, 8099)
  const usageBilled = r2(int(rng, 200, 4000) / 100)
  const total = r2(100 + usageBilled)
  const invoiceId = opts.invoiceId
  return {
    customerOverride: { key, crmId: null, billingId: `cust_${key}`, name: 'Unknown customer', segment: 'Unknown', city: 'Unknown' },
    tier: 'anomaly', direction: 'unknown', exposure: total, plan: 'Unknown',
    summary: 'Invoice with no CRM record and no usage',
    explanation: `Invoice ${invoiceId} was issued to cust_${key}, but that customer has no CRM record and no usage in ${PERIOD}. We cannot tell whether the invoice is wrong or the customer record is missing, so ${fmtMoney(total)} is shown as amount at risk, not as leakage.`,
    likelyCause: 'A customer was created in billing only, or its CRM record was deleted.',
    nextStep: 'Ask Sales for the contract. Cancel the invoice if there is none.',
    compare: [
      row('Customer ID', 'No CRM record', `cust_${key}`),
      row('Account status', 'Unknown', 'Invoiced'),
      row('Plan', 'Unknown', 'Standard plan'),
      row('Monthly plan fee', 'Unknown', fmtMoney(100)),
      row('Usage charge', 'No usage recorded', fmtMoney(usageBilled)),
      row('Invoice', 'None expected', invoiceId),
      row('Billing period', PERIOD, PERIOD, false),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(PERIOD_INVOICE_DATE), false),
    ],
    usage: null,
    math: { expectedLabel: 'Expected amount', expected: 0, billed: total },
  }
}

function buildPeriodMismatch({ rng, customer, invoiceId }) {
  const plan = pick(rng, PLANS)
  const usageBilled = r2(int(rng, 300, 5000) / 100)
  const day = int(rng, 1, 10)
  const lateDate = `2026-10-${String(day).padStart(2, '0')}`
  return {
    tier: 'anomaly', direction: 'unknown', exposure: r2(plan.fee + usageBilled), plan: plan.name,
    summary: `Invoice dated ${fmtDate(lateDate)} for the ${PERIOD} period`,
    explanation: `Invoice ${invoiceId} covers ${PERIOD} but is dated ${fmtDate(lateDate)}. A reconciliation that groups by invoice date puts it in October, where it matches no usage, and leaves September looking unbilled. The amounts are probably right; the dates are not.`,
    likelyCause: 'The invoice run happens after month end and stamps the run date instead of the billing period end.',
    nextStep: 'Reconcile on the billing period, not the invoice date, then re-run the comparison.',
    compare: [
      row('Customer ID', customer.crmId, customer.billingId, false),
      row('Account status', 'Active', 'Invoiced', false),
      row('Plan', plan.name, plan.name),
      row('Monthly plan fee', fmtMoney(plan.fee), fmtMoney(plan.fee)),
      row('Usage charge', fmtMoney(usageBilled), fmtMoney(usageBilled)),
      row('Invoice', `One invoice for ${PERIOD}`, invoiceId, false),
      row('Billing period', PERIOD, PERIOD),
      row('Invoice date', `Within ${PERIOD}`, fmtDate(lateDate), true),
    ],
    usage: null,
    math: null,
  }
}

const BUILDERS = {
  underbilling: buildUnderbilling,
  unbilled_service: buildUnbilled,
  plan_mismatch: buildPlanMismatch,
  overbilling: buildOverbilling,
  duplicate_transaction: buildDuplicate,
  orphan_invoice: buildOrphan,
  period_mismatch: buildPeriodMismatch,
}

// ---------------------------------------------------------------- assembly ----------
function build(index, type, rng, { status, hoursAgo, opts = {} }) {
  const invoiceId = `INV-202609-${String(int(rng, 1, 4983)).padStart(4, '0')}`
  const baseCustomer = makeCustomer(rng, opts)
  const part = BUILDERS[type]({ rng, customer: baseCustomer, invoiceId, opts: { ...opts, invoiceId } })
  const { customerOverride, ...rest } = part
  const customer = customerOverride ?? baseCustomer
  const detectedAt = new Date(NOW.getTime() - hoursAgo * HOUR).toISOString()

  const history = [{ at: detectedAt, text: `Detected by reconciliation run ${GOLD_RUN_ID}` }]
  if (status !== 'open') {
    history.push({ at: new Date(new Date(detectedAt).getTime() + int(rng, 2, 20) * HOUR).toISOString(), text: 'Assigned to Billing Operations. Investigation started' })
  }
  if (status === 'resolved') {
    history.push({ at: new Date(new Date(detectedAt).getTime() + int(rng, 22, 90) * HOUR).toISOString(), text: 'Marked as resolved' })
  }

  return {
    id: `RA-${1001 + index}`,
    type, status, customer, invoiceId,
    period: PERIOD, detectedAt, history, ...rest,
    // Shown side by side in the inspector table. Period mismatches have matching amounts: only the dates are wrong.
    expectedAmount: rest.math ? rest.math.expected : rest.exposure,
    billedAmount: rest.math ? rest.math.billed : rest.exposure,
  }
}

const GENERATED_TYPES = [
  ['underbilling', 0.22], ['unbilled_service', 0.2], ['plan_mismatch', 0.2], ['overbilling', 0.14],
  ['duplicate_transaction', 0.1], ['orphan_invoice', 0.07], ['period_mismatch', 0.07],
]
function pickType(rng) {
  let x = rng()
  for (const [type, weight] of GENERATED_TYPES) { if ((x -= weight) < 0) return type }
  return 'underbilling'
}

export function buildFindings() {
  const rng = mulberry32(2026)
  const plan = (name) => PLANS.find((p) => p.name === name)
  const flagship = [
    // The golden record of the test data: 12,000 API calls x 0.002 = 24.00 expected, 0.00 invoiced.
    ['unbilled_service', { status: 'open', hoursAgo: 1.2, opts: { customerNumber: 4521, name: 'Atlas Digital Services', metric: API_METRIC, qty: 12000, crmStatus: 'Active', variant: 'zeroLine' } }],
    // The example from the brief: CRM says Fiber Pro, billing says Basic.
    ['plan_mismatch', { status: 'investigating', hoursAgo: 20, opts: { customerNumber: 2043, name: 'Sahara Logistics 2043', crmPlan: plan('Fiber Pro 500'), billedPlan: plan('Fiber Basic 100'), months: 3 } }],
    // Dormant account with a usage spike: a suspended contract, so only an estimate.
    ['unbilled_service', { status: 'open', hoursAgo: 3.4, opts: { customerNumber: 7001, name: 'Dormant Account 7001', metric: API_METRIC, qty: 24310, crmStatus: 'Suspended', variant: 'zeroLine' } }],
    ['orphan_invoice', { status: 'open', hoursAgo: 5.1, opts: { orphanNumber: 8003 } }],
    ['period_mismatch', { status: 'investigating', hoursAgo: 30, opts: {} }],
  ]
  const findings = flagship.map(([type, cfg], i) => build(i, type, rng, cfg))

  for (let i = flagship.length; i < 84; i++) {
    const type = pickType(rng)
    const roll = rng()
    const status = roll < 0.5 ? 'open' : roll < 0.78 ? 'investigating' : 'resolved'
    findings.push(build(i, type, rng, { status, hoursAgo: 8 + rng() * 26 * 24, opts: {} }))
  }
  return findings
}
