import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { AlertTriangle, CheckCircle, Database, FileText } from 'lucide-react'
import MetricCard from '../components/MetricCard'
import AlertBanner from '../components/AlertBanner'
import ChartTooltip from '../components/ChartTooltip'
import { Button, DIVIDE, MUTED, Panel, STRONG, TYPE_ICON, TierDot, cx, tierColor } from '../components/ui'
import { TIER_META, TYPE_META } from '../data/findings'
import { buildTrend, computeKpis, exposureByTier, exposureByType, isPending } from '../lib/metrics'
import { fmtInt, fmtMoney, fmtMoneyCompact, fmtMoneyWhole, fmtPct } from '../lib/format'

const TICK = { fill: '#6B7280', fontSize: 12 }

export default function ExecutiveOverview({ findings, pipeline, onOpenFinding, onNavigate }) {
  const kpis = computeKpis(findings, pipeline)
  const trend = buildTrend(kpis, pipeline)
  const tiers = exposureByTier(findings)
  const byType = exposureByType(findings, TYPE_META)
  const tiersTotal = tiers.reduce((n, t) => n + t.value, 0)
  const largest = findings.filter(isPending).sort((a, b) => b.exposure - a.exposure).slice(0, 6)

  const prev = trend.length > 1 ? trend[trend.length - 2].leakage : null
  const cur = trend[trend.length - 1]?.leakage ?? 0
  const change = prev > 0 ? ((cur - prev) / prev) * 100 : 0
  const matchedPct = kpis.accountsCompared > 0 ? (kpis.accountsMatched / kpis.accountsCompared) * 100 : 0

  return (
    <div className="space-y-6">
      <AlertBanner alert={pipeline.alert} onAction={() => onNavigate('pipeline')} actionLabel="Open pipeline health" />

      <div className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          hero icon={AlertTriangle} label="Revenue leakage identified" value={fmtMoneyWhole(kpis.verified)}
          delta={prev === null ? { text: 'No prior period comparison', good: true, up: false } : { text: `${Math.abs(change).toFixed(1)}% ${change <= 0 ? 'lower' : 'higher'} than previous period`, good: change <= 0, up: change > 0 }}
          sub={`Verified only. A further ${fmtMoneyWhole(kpis.estimated)} is estimated.`}
        />
        <MetricCard
          icon={CheckCircle} label="Reconciled volume" value={fmtMoneyWhole(kpis.reconciledVolume)}
          sub={`${fmtInt(kpis.accountsMatched)} of ${fmtInt(kpis.accountsCompared)} accounts matched (${fmtPct(matchedPct)})`}
        />
        <MetricCard
          icon={FileText} label="Pending discrepancies" value={fmtInt(kpis.pendingCount)}
          sub={`${kpis.openCount} open, ${kpis.investigatingCount} investigating`}
        />
        <MetricCard
          icon={Database} label="Data quality score" value={fmtPct(kpis.qualityScore, 2)}
          delta={kpis.gatesPassed < kpis.gatesTotal ? { text: `${kpis.gatesTotal - kpis.gatesPassed} gates failing`, good: false, up: true } : undefined}
          sub={`${kpis.gatesPassed} of ${kpis.gatesTotal} quality gates passed`}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        <Panel
          className="xl:col-span-2"
          title="Verified leakage identified and findings resolved"
          description="Resolved means an investigator changed the finding status; it does not independently prove cash collection. Values are grouped by commercial billing period."
          action={(
            <div className={cx('flex items-center gap-4 text-xs font-semibold', MUTED)}>
              <span className="flex items-center gap-1.5"><span className="h-0.5 w-4 bg-[#FF7900]" aria-hidden="true" />Identified</span>
              <span className="flex items-center gap-1.5"><span className="h-0.5 w-4 bg-gray-700" aria-hidden="true" />Resolved</span>
            </div>
          )}
        >
          <div className="h-[300px] min-w-0" role="img" aria-label="Area chart of verified leakage identified and recovered per month">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={trend} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid vertical={false} strokeDasharray="3 3" stroke="#E5E7EB" />
                <XAxis dataKey="month" tickLine={false} axisLine={false} tick={TICK} />
                <YAxis tickLine={false} axisLine={false} width={52} tick={TICK} tickFormatter={(v) => fmtMoneyCompact(v)} />
                <Tooltip content={<ChartTooltip format={fmtMoneyWhole} />} />
                <Area type="monotone" dataKey="leakage" name="Identified" stroke="#FF7900" strokeWidth={2.5} fill="#FF7900" fillOpacity={0.14} />
                <Area type="monotone" dataKey="resolved" name="Resolved" stroke="#374151" strokeWidth={2} fill="#374151" fillOpacity={0.06} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </Panel>

        <Panel title="Unresolved exposure by evidence level" description="Orange is money we are sure about. Greys are less certain.">
          <div className="space-y-5">
            <div className="relative mx-auto h-44 w-44">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie data={tiers} dataKey="value" nameKey="tier" innerRadius={56} outerRadius={82} paddingAngle={2} stroke="none">
                    {tiers.map((t) => <Cell key={t.tier} fill={tierColor(t.tier)} />)}
                  </Pie>
                </PieChart>
              </ResponsiveContainer>
              <div className="pointer-events-none absolute inset-0 grid place-items-center text-center">
                <div className="space-y-1">
                  <p className={cx('text-xl font-bold leading-none', STRONG)}>{fmtMoneyCompact(tiersTotal)}</p>
                  <p className={cx('text-xs', MUTED)}>unresolved</p>
                </div>
              </div>
            </div>
            <ul className={DIVIDE}>
              {tiers.map((t) => (
                <li key={t.tier} className="flex items-start gap-3 py-3">
                  <span className="mt-1.5"><TierDot tier={t.tier} /></span>
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <p className={cx('text-sm font-bold', STRONG)}>{TIER_META[t.tier].short}</p>
                    <p className={cx('break-words text-xs', MUTED)}>{TIER_META[t.tier].hint}</p>
                  </div>
                  <div className="shrink-0 space-y-0.5 text-right">
                    <p className={cx('text-sm font-bold', STRONG)}>{fmtMoneyWhole(t.value)}</p>
                    <p className={cx('text-xs', MUTED)}>{t.count} findings</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </Panel>
      </div>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <Panel title="Unresolved exposure by discrepancy type" description="Open and investigating findings, split by evidence level.">
          <div className="h-[320px] min-w-0" role="img" aria-label="Stacked bar chart of unresolved exposure per discrepancy type">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={byType} layout="vertical" margin={{ top: 0, right: 16, left: 4, bottom: 0 }}>
                <CartesianGrid horizontal={false} strokeDasharray="3 3" stroke="#E5E7EB" />
                <XAxis type="number" tickLine={false} axisLine={false} tick={TICK} tickFormatter={(v) => fmtMoneyCompact(v)} />
                <YAxis type="category" dataKey="name" tickLine={false} axisLine={false} width={142} tick={TICK} />
                <Tooltip cursor={{ fill: 'rgba(17,24,39,0.04)' }} content={<ChartTooltip format={fmtMoney} />} />
                <Bar dataKey="verified" name="Verified" stackId="e" fill={tierColor('verified')} />
                <Bar dataKey="estimated" name="Estimated" stackId="e" fill={tierColor('estimated')} />
                <Bar dataKey="anomaly" name="Anomaly" stackId="e" fill={tierColor('anomaly')} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Panel>

        <Panel
          title="Largest unresolved findings"
          bodyClassName="p-0"
          action={<Button variant="outline" size="sm" onClick={() => onNavigate('inspector')}>Open inspector</Button>}
        >
          <ul className={DIVIDE}>
            {largest.map((f) => {
              const Icon = TYPE_ICON[f.type]
              return (
                <li key={f.id}>
                  <button
                    type="button"
                    onClick={() => onOpenFinding(f.id)}
                    className="flex w-full items-center gap-3 px-5 py-3.5 text-left hover:bg-gray-50"
                  >
                    <TierDot tier={f.tier} />
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <p className={cx('truncate text-sm font-bold', STRONG)}>{f.customer.name}</p>
                      <p className={cx('flex min-w-0 items-center gap-1.5 text-xs', MUTED)}>
                        <Icon size={12} aria-hidden="true" className="shrink-0" />
                        <span className="truncate">{TYPE_META[f.type].label}: {f.summary}</span>
                      </p>
                    </div>
                    <p className={cx('shrink-0 text-sm font-bold', STRONG)}>{fmtMoneyWhole(f.exposure)}</p>
                  </button>
                </li>
              )
            })}
          </ul>
        </Panel>
      </div>
    </div>
  )
}
