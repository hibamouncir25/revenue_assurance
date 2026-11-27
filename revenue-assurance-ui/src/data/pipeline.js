// Mock pipeline state for the Medallion health view.
//
// The 'standard' scenario uses the REAL numbers printed by one run of the pipeline on the
// adversarial test data (profile=standard, 5,000 customers). The 'stress' scenario is
// simulated from the stress profile: the same data with far more broken rows, so the
// Silver quality gates halt the pipeline (exit code 3, nothing published).

export const MAX_REJECT_RATE = 0.01
export const BATCH_ID = '20261028T155320Z'
export const SILVER_RUN_ID = '20261028T155331Z'

const T = {
  raw:    '2026-10-28T16:52:41+01:00',
  bronze: '2026-10-28T16:53:26+01:00',
  silver: '2026-10-28T16:54:37+01:00',
  gold:   '2026-10-28T16:54:58+01:00',
}

const SOURCES = {
  standard: [
    { key: 'crm', file: 'crm_export.csv', system: 'CRM export', raw: 5023, rejected: 20, duplicates: 25, kept: 4978,
      reasons: [['Unparseable crm_customer_id', 20]], dupLabel: 'Duplicate customer rows' },
    { key: 'billing', file: 'billing_system.csv', system: 'Billing system', raw: 5035, rejected: 32, duplicates: 20, kept: 4983,
      reasons: [['Unparseable customer_id', 6], ['Invalid billing month', 12], ['Invalid invoice_date', 6], ['Non-numeric amount', 8]],
      dupLabel: 'Duplicate invoices (5 with conflicting amounts)' },
    { key: 'api', file: 'api_usage_logs.json', system: 'API gateway', raw: 1664818, rejected: 150, duplicates: 500, kept: 1664168,
      reasons: [['Unparseable api_key', 60], ['Invalid event_timestamp', 40], ['Missing rate_card', 30], ['Missing event_id', 20]],
      dupLabel: 'Duplicate events (100 retries with a new timestamp)' },
  ],
  stress: [
    { key: 'crm', file: 'crm_export.csv', system: 'CRM export', raw: 5163, rejected: 160, duplicates: 25, kept: 4978,
      reasons: [['Unparseable crm_customer_id', 160]], dupLabel: 'Duplicate customer rows' },
    { key: 'billing', file: 'billing_system.csv', system: 'Billing system', raw: 5223, rejected: 220, duplicates: 20, kept: 4983,
      reasons: [['Unparseable customer_id', 40], ['Invalid billing month', 80], ['Invalid invoice_date', 40], ['Non-numeric amount', 60]],
      dupLabel: 'Duplicate invoices (5 with conflicting amounts)' },
    { key: 'api', file: 'api_usage_logs.json', system: 'API gateway', raw: 1684668, rejected: 20000, duplicates: 500, kept: 1664168,
      reasons: [['Unparseable api_key', 8000], ['Invalid event_timestamp', 6000], ['Missing rate_card', 4000], ['Missing event_id', 2000]],
      dupLabel: 'Duplicate events (100 retries with a new timestamp)' },
  ],
}

function buildGates(sources) {
  const pct = (n, d) => ((n / d) * 100).toFixed(3)
  const gates = []
  for (const s of sources) {
    gates.push({
      name: `Reject rate: ${s.key}`,
      passed: s.rejected / s.raw <= MAX_REJECT_RATE,
      detail: `${s.rejected.toLocaleString('en-US')} of ${s.raw.toLocaleString('en-US')} rows rejected = ${pct(s.rejected, s.raw)}% (limit ${MAX_REJECT_RATE * 100}%)`,
    })
  }
  for (const s of sources) {
    gates.push({
      name: `Row conservation: ${s.key}`,
      passed: s.raw === s.rejected + s.duplicates + s.kept,
      detail: `${s.raw.toLocaleString('en-US')} raw = ${s.rejected.toLocaleString('en-US')} rejected + ${s.duplicates.toLocaleString('en-US')} duplicates + ${s.kept.toLocaleString('en-US')} kept`,
    })
  }
  gates.push({ name: 'Control total: usage events', passed: true, detail: 'Valid events 1,664,168 match SUM(total_calls) 1,664,168' })
  gates.push({ name: 'Control total: usage amount', passed: true, detail: 'Event prices 3,328.336 vs aggregated charges 3,328.36. Difference 0.024 (tolerance 24.545)' })
  gates.push({ name: 'Integrity', passed: true, detail: 'Outputs not empty, grains unique, no fact key missing from dim_customer' })
  return gates
}

export function getPipeline(scenario = 'standard') {
  const stress = scenario === 'stress'
  const sources = SOURCES[stress ? 'stress' : 'standard'].map((s) => ({
    ...s,
    gateFailed: s.rejected / s.raw > MAX_REJECT_RATE,
    updatedAt: T.bronze,
  }))
  const gates = buildGates(sources)
  const failed = gates.filter((g) => !g.passed)

  const rawRows = sources.reduce((n, s) => n + s.raw, 0)
  const rejected = sources.reduce((n, s) => n + s.rejected, 0)
  const duplicates = sources.reduce((n, s) => n + s.duplicates, 0)
  const kept = sources.reduce((n, s) => n + s.kept, 0)
  const removed = rejected + duplicates
  const fmt = (n) => n.toLocaleString('en-US')

  // Four stages, left to right: Bronze ingestion, Silver cleansing, Gold star schema, Reconciliation findings.
  const stages = [
    {
      id: 'bronze', step: 1, name: 'Bronze ingestion', subtitle: 'Raw files copied untouched, with a checksum',
      status: 'healthy', statusLabel: 'Healthy', updatedAt: T.bronze,
      metric: { value: fmt(rawRows), label: 'rows landed byte for byte' },
      details: [
        { label: 'Files landed', value: '3 of 3' },
        { label: 'Integrity check', value: 'SHA-256 verified' },
        { label: 'Batch', value: BATCH_ID },
      ],
      footer: `${fmt(rawRows)} rows passed to Silver`,
    },
    stress
      ? {
          id: 'silver', step: 2, name: 'Silver cleansing', subtitle: 'Cleaned, de-duplicated, one customer key',
          status: 'halted', statusLabel: 'Halted', updatedAt: T.silver,
          metric: { value: 'Not published', label: 'a quality gate failed', small: true },
          details: [{ label: 'Gates failed', value: `${failed.length} of ${gates.length}` }, { label: 'Run', value: SILVER_RUN_ID }],
          footer: `${fmt(removed)} of ${fmt(rawRows)} rows would be dropped`,
        }
      : {
          id: 'silver', step: 2, name: 'Silver cleansing', subtitle: 'Cleaned, de-duplicated, one customer key',
          status: 'healthy', statusLabel: 'Healthy', updatedAt: T.silver,
          metric: { value: fmt(kept), label: 'clean rows kept' },
          details: [{ label: 'Quality gates', value: `${gates.length - failed.length} of ${gates.length} passed` }, { label: 'Run', value: SILVER_RUN_ID }],
          footer: `${fmt(removed)} rows removed (${((removed / rawRows) * 100).toFixed(2)}%)`,
        },
    stress
      ? {
          id: 'gold', step: 3, name: 'Gold star schema', subtitle: 'Dimensions and facts in PostgreSQL',
          status: 'stale', statusLabel: 'Stale', updatedAt: T.gold,
          metric: { value: fmt(ACCOUNTS_COMPARED), label: 'accounts in dim_customer' },
          details: [{ label: 'dim_customer', value: fmt(5016) }, { label: 'fact_usage', value: fmt(4907) }, { label: 'fact_billing', value: fmt(4983) }],
          footer: 'Still reading the previous Silver run',
        }
      : {
          id: 'gold', step: 3, name: 'Gold star schema', subtitle: 'Dimensions and facts in PostgreSQL',
          status: 'warning', statusLabel: 'Needs attention', updatedAt: T.gold,
          metric: { value: fmt(ACCOUNTS_COMPARED), label: 'accounts in dim_customer' },
          details: [{ label: 'dim_customer', value: fmt(5016) }, { label: 'fact_usage', value: fmt(4907) }, { label: 'fact_billing', value: fmt(4983) }],
          footer: 'Known issue: compares by invoice date, not billing month',
        },
    {
      id: 'recon', step: 4, name: 'Reconciliation findings', subtitle: 'Expected versus billed, per customer and month',
      status: stress ? 'stale' : 'healthy', statusLabel: stress ? 'Stale' : 'Healthy', updatedAt: T.gold,
      metric: null, // filled from the live findings in the view
      details: [],
      footer: stress ? 'Findings come from the last good run' : 'Findings below are live and editable',
    },
  ]

  return {
    scenario, sources, gates, stages,
    batchId: BATCH_ID, runId: SILVER_RUN_ID,
    totals: { rawRows, rejected, duplicates, kept },
    qualityScore: (kept / rawRows) * 100,
    gatesPassed: gates.length - failed.length,
    gatesTotal: gates.length,
    alert: stress
      ? {
          title: `Silver halted: ${failed.length} of ${gates.length} quality gates failed`,
          body: 'Nothing was published and Gold still reads the previous Silver run, so everything after Silver is from the last good run. Fix the source files and re-run, or raise the reject limit on purpose.',
        }
      : null,
  }
}

// Months before the current one are static history. October is computed live from the findings.
export const TREND_HISTORY = [
  { month: 'May', leakage: 24800, recovered: 19300 },
  { month: 'Jun', leakage: 27400, recovered: 22100 },
  { month: 'Jul', leakage: 33900, recovered: 26800 },
  { month: 'Aug', leakage: 36200, recovered: 29500 },
  { month: 'Sep', leakage: 31600, recovered: 26900 },
]

export const RECONCILED_VOLUME = 548310.4
export const ACCOUNTS_COMPARED = 5016
