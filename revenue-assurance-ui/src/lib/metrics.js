import { sum } from './format'


export const isPending = (f) => f.status !== 'resolved'

export function computeKpis(findings, pipeline) {
  const verifiedLeak = findings.filter((f) => f.tier === 'verified' && f.direction === 'leakage')
  const verified = sum(verifiedLeak, (f) => f.exposure)
  const resolved = sum(verifiedLeak.filter((f) => f.status === 'resolved'), (f) => f.exposure)
  const estimated = sum(findings.filter((f) => f.tier === 'estimated'), (f) => f.exposure)
  const overbilled = sum(findings.filter((f) => f.direction === 'overbilled' && isPending(f)), (f) => f.exposure)
  const pending = findings.filter(isPending)
  const flaggedAccounts = new Set(findings.map((f) => f.customer.key)).size
  return {
    verified, resolved, estimated, overbilled,
    pendingCount: pending.length,
    openCount: findings.filter((f) => f.status === 'open').length,
    investigatingCount: findings.filter((f) => f.status === 'investigating').length,
    reconciledVolume: pipeline.gold?.reconciledVolume ?? 0,
    accountsMatched: pipeline.gold?.accountsMatched ?? 0,
    accountsCompared: pipeline.gold?.accountsCompared ?? flaggedAccounts,
    qualityScore: pipeline.qualityScore,
    gatesPassed: pipeline.gatesPassed,
    gatesTotal: pipeline.gatesTotal,
  }
}

/** Five months of history plus the current month computed from the live findings. */
export function buildTrend(kpis, pipeline) {
  if (Array.isArray(pipeline.trend) && pipeline.trend.length) return pipeline.trend
  return [{ month: 'Loaded period', leakage: Math.round(kpis.verified), resolved: Math.round(kpis.resolved) }]
}

export function exposureByType(findings, typeMeta) {
  const rows = Object.entries(typeMeta).map(([type, meta]) => ({ type, name: meta.label, verified: 0, estimated: 0, anomaly: 0 }))
  const index = Object.fromEntries(rows.map((r) => [r.type, r]))
  for (const f of findings.filter(isPending)) index[f.type][f.tier] += Math.round(f.exposure * 100) / 100
  return rows.filter((r) => r.verified + r.estimated + r.anomaly > 0)
    .sort((a, b) => (b.verified + b.estimated + b.anomaly) - (a.verified + a.estimated + a.anomaly))
}

export function exposureByTier(findings) {
  const pending = findings.filter(isPending)
  return ['verified', 'estimated', 'anomaly'].map((tier) => {
    const rows = pending.filter((f) => f.tier === tier)
    return { tier, count: rows.length, value: Math.round(sum(rows, (f) => f.exposure) * 100) / 100 }
  })
}

// ------------------------------------------------------------ inspector filtering ----
export const EXPOSURE_BUCKETS = [
  { id: 'any', label: 'Any amount', min: 0 },
  { id: '100', label: '100 or more', min: 100 },
  { id: '500', label: '500 or more', min: 500 },
  { id: '1000', label: '1,000 or more', min: 1000 },
  { id: '2500', label: '2,500 or more', min: 2500 },
]

export function filterFindings(findings, f) {
  const q = f.search.trim().toLowerCase()
  const min = EXPOSURE_BUCKETS.find((b) => b.id === f.exposure)?.min ?? 0
  return findings.filter((x) => {
    if (f.type !== 'all' && x.type !== f.type) return false
    if (f.status !== 'all' && x.status !== f.status) return false
    if (f.tier !== 'all' && x.tier !== f.tier) return false
    if (x.exposure < min) return false
    if (q) {
      const haystack = `${x.id} ${x.customer.name} ${x.customer.crmId ?? ''} ${x.customer.billingId} ${x.invoiceId}`.toLowerCase()
      if (!haystack.includes(q)) return false
    }
    return true
  })
}

export function sortFindings(list, { key, dir }) {
  const sign = dir === 'asc' ? 1 : -1
  const value = {
    exposure: (x) => x.exposure,
    detectedAt: (x) => new Date(x.detectedAt).getTime(),
    id: (x) => Number(x.id.replace(/\D/g, '')),
    customer: (x) => x.customer.name.toLowerCase(),
  }[key]
  return [...list].sort((a, b) => {
    const va = value(a), vb = value(b)
    return va < vb ? -sign : va > vb ? sign : 0
  })
}
