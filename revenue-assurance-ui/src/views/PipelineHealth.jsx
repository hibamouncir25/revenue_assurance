import { Fragment, useState } from 'react'
import { ArrowRight, ChevronDown, ChevronRight, ClipboardCheck, Database, Layers, ShieldCheck } from 'lucide-react'
import AlertBanner from '../components/AlertBanner'
import { Badge, CARD, DIVIDE, MUTED, Panel, RULE, STAGE_TONE, STRONG, StatusDot, cx } from '../components/ui'
import { STATUS_LABEL, STATUSES } from '../data/findings'
import { isPending } from '../lib/metrics'
import { fmtDateTime, fmtInt, fmtMoneyWhole, fmtPct, sum } from '../lib/format'

const STAGE_ICON = { bronze: Database, silver: Layers, gold: ShieldCheck, recon: ClipboardCheck }
const STAGE_ICON_BG = {
  healthy: 'bg-green-50 text-green-700',
  warning: 'bg-amber-50 text-amber-700',
  halted: 'bg-red-50 text-red-700',
  stale: 'bg-gray-100 text-gray-600',
}

/**
 * One detail line. Short values sit on the right of their label. Long values (batch IDs, run IDs)
 * stack UNDER the label and wrap anywhere, so they can never squeeze the label or overflow the card.
 */
function Row({ label, value }) {
  const text = String(value ?? '')
  if (text.length > 16) {
    return (
      <div className="min-w-0 space-y-0.5 text-sm">
        <dt className={cx('text-xs', MUTED)}>{label}</dt>
        <dd className={cx('break-all font-semibold leading-snug', STRONG)} title={text}>{text}</dd>
      </div>
    )
  }
  return (
    <div className="flex items-baseline justify-between gap-3 text-sm">
      <dt className={cx('min-w-0 flex-1 break-words', MUTED)}>{label}</dt>
      <dd className={cx('shrink-0 whitespace-nowrap text-right font-semibold', STRONG)}>{text}</dd>
    </div>
  )
}

function StageCard({ stage, children }) {
  const Icon = STAGE_ICON[stage.id]
  return (
    <article className={cx(CARD, 'flex flex-col')}>
      <header className="space-y-3 p-5 pb-4">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <span className={cx('grid h-10 w-10 shrink-0 place-items-center rounded-lg', STAGE_ICON_BG[stage.status])} aria-hidden="true">
              <Icon size={20} />
            </span>
            <p className={cx('whitespace-nowrap text-xs font-semibold', MUTED)}>Step {stage.step} of 4</p>
          </div>
          <Badge tone={STAGE_TONE[stage.status]}>{stage.statusLabel}</Badge>
        </div>
        <h3 className={cx('break-words text-lg font-bold leading-snug', STRONG)}>{stage.name}</h3>
      </header>

      <div className="flex-1 space-y-4 px-5 pb-5">
        <p className={cx('break-words text-sm', MUTED)}>{stage.subtitle}</p>

        <div className="space-y-1">
          <p className={cx('truncate font-bold leading-tight tracking-tight', stage.metric.small ? 'text-xl' : 'text-3xl', STRONG)} title={stage.metric.value}>
            {stage.metric.value}
          </p>
          <p className={cx('break-words text-sm', MUTED)}>{stage.metric.label}</p>
        </div>

        <dl className={cx('space-y-2 border-t pt-4', RULE)}>
          {stage.details.map((d) => <Row key={d.label} label={d.label} value={d.value} />)}
        </dl>

        {children}
      </div>

      <footer className={cx('flex items-start gap-2 border-t px-5 py-3 text-xs', RULE, MUTED)}>
        <ArrowRight size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
        <span className="min-w-0 break-words">{stage.footer}</span>
      </footer>
      <p className={cx('border-t px-5 py-2 text-xs', RULE, MUTED)}>Updated {fmtDateTime(stage.updatedAt)}</p>
    </article>
  )
}

function SilverAudit({ sources, stress }) {
  return (
    <div className={cx('overflow-hidden rounded-lg border', RULE)}>
      <table className="w-full table-fixed text-xs">
        <thead className="bg-gray-50">
          <tr className={MUTED}>
            <th scope="col" className="w-[34%] px-2.5 py-2 text-left font-semibold">Source</th>
            <th scope="col" className="px-2.5 py-2 text-right font-semibold">Rejected</th>
            <th scope="col" className="px-2.5 py-2 text-right font-semibold">Duplicates</th>
          </tr>
        </thead>
        <tbody className={DIVIDE}>
          {sources.map((s) => (
            <tr key={s.key}>
              <td className={cx('truncate px-2.5 py-2 font-semibold', STRONG)}>{s.key.toUpperCase()}</td>
              <td className={cx('px-2.5 py-2 text-right font-semibold', stress && s.gateFailed ? 'text-red-700' : STRONG)}>{fmtInt(s.rejected)}</td>
              <td className={cx('px-2.5 py-2 text-right font-semibold', STRONG)}>{fmtInt(s.duplicates)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const th = cx('px-4 py-3 text-left text-xs font-semibold', MUTED)
const thRight = cx('px-4 py-3 text-right text-xs font-semibold', MUTED)

function FilesTable({ pipeline }) {
  const [open, setOpen] = useState(() => new Set(['billing']))
  const stress = false
  const toggle = (key) => setOpen((prev) => {
    const next = new Set(prev)
    next.has(key) ? next.delete(key) : next.add(key)
    return next
  })
  return (
    <div className="thin-scroll overflow-x-auto">
      <table className="w-full min-w-[860px] text-sm">
        <thead className={cx('border-b bg-gray-50', RULE)}>
          <tr>
            <th scope="col" className={th}>File</th>
            <th scope="col" className={thRight}>Raw rows</th>
            <th scope="col" className={thRight}>Bronze landed</th>
            <th scope="col" className={thRight}>Silver kept</th>
            <th scope="col" className={thRight}>Rejected</th>
            <th scope="col" className={thRight}>Duplicates</th>
            <th scope="col" className={th}>Validation</th>
          </tr>
        </thead>
        <tbody>
          {pipeline.sources.map((s) => {
            const expanded = open.has(s.key)
            const Chevron = expanded ? ChevronDown : ChevronRight
            return (
              <Fragment key={s.key}>
                <tr className={cx('border-b', RULE)}>
                  <td className="px-4 py-3.5">
                    <button type="button" onClick={() => toggle(s.key)} aria-expanded={expanded} className="flex items-center gap-2 text-left">
                      <Chevron size={16} aria-hidden="true" className={cx('shrink-0', MUTED)} />
                      <span className="space-y-0.5">
                        <span className={cx('block font-semibold', STRONG)}>{s.file}</span>
                        <span className={cx('block text-xs', MUTED)}>{s.system}</span>
                      </span>
                    </button>
                  </td>
                  <td className={cx('px-4 py-3.5 text-right', STRONG)}>{fmtInt(s.raw)}</td>
                  <td className={cx('px-4 py-3.5 text-right', STRONG)}>{fmtInt(s.raw)}</td>
                  <td className={cx('px-4 py-3.5 text-right', STRONG)}>{stress ? <span className={MUTED}>Not published</span> : fmtInt(s.kept)}</td>
                  <td className={cx('whitespace-nowrap px-4 py-3.5 text-right font-semibold', s.gateFailed ? 'text-red-700' : STRONG)}>
                    {fmtInt(s.rejected)} <span className={cx('text-xs font-normal', MUTED)}>({fmtPct((s.rejected / s.raw) * 100, 2)})</span>
                  </td>
                  <td className={cx('px-4 py-3.5 text-right', STRONG)}>{fmtInt(s.duplicates)}</td>
                  <td className="px-4 py-3.5">
                    {s.gateFailed ? <Badge tone="danger">Over the {(pipeline.maxRejectRate ?? 0.01) * 100}% limit</Badge> : <Badge tone="success">Passed</Badge>}
                  </td>
                </tr>
                {expanded && (
                  <tr className={cx('border-b bg-gray-50', RULE)}>
                    <td colSpan={7} className="space-y-3 px-4 py-4 pl-11">
                      <p className={cx('text-xs font-semibold', MUTED)}>Rejected rows by reason (quarantined, never guessed)</p>
                      <ul className="grid grid-cols-1 gap-x-8 gap-y-1.5 text-sm sm:grid-cols-2 lg:grid-cols-4">
                        {s.reasons.map(([reason, count]) => (
                          <li key={reason} className="flex justify-between gap-3">
                            <span className={cx('min-w-0 break-words', MUTED)}>{reason}</span>
                            <span className={cx('shrink-0 font-semibold', STRONG)}>{fmtInt(count)}</span>
                          </li>
                        ))}
                      </ul>
                      <p className={cx('text-xs', MUTED)}>{s.dupLabel}: {fmtInt(s.duplicates)} removed.</p>
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function GatesList({ gates }) {
  return (
    <ul className={DIVIDE}>
      {gates.map((g) => (
        <li key={g.name} className={cx('flex items-start gap-3 px-5 py-3', !g.passed && 'bg-red-50')}>
          <span className="mt-1.5"><StatusDot status={g.passed ? 'pass' : 'fail'} /></span>
          <div className="min-w-0 flex-1 space-y-0.5">
            <p className={cx('break-words text-sm font-semibold', STRONG)}>{g.name}</p>
            <p className={cx('break-words text-xs', MUTED)}>{g.detail}</p>
          </div>
          <Badge tone={g.passed ? 'success' : 'danger'}>{g.passed ? 'Passed' : 'Failed'}</Badge>
        </li>
      ))}
    </ul>
  )
}

function Scorecard({ pipeline }) {
  const rows = []
  for (const s of pipeline.sources) {
    for (const [reason, count] of s.reasons) rows.push({ key: `${s.key}-${reason}`, source: s.key, defect: reason, count })
    rows.push({ key: `${s.key}-dup`, source: s.key, defect: s.dupLabel, count: s.duplicates })
  }
  return (
    <div className="thin-scroll overflow-x-auto">
      <table className="w-full min-w-[520px] text-sm">
        <thead className={cx('border-b bg-gray-50', RULE)}>
          <tr>
            <th scope="col" className={th}>Source</th>
            <th scope="col" className={th}>Quality finding</th>
            <th scope="col" className={thRight}>Rows affected</th>
            <th scope="col" className={thRight}>Rows accounted</th>
          </tr>
        </thead>
        <tbody className={DIVIDE}>
          {rows.map((r) => (
            <tr key={r.key}>
              <td className={cx('px-4 py-2.5 font-semibold', STRONG)}>{r.source}</td>
              <td className={cx('px-4 py-2.5', MUTED)}>{r.defect}</td>
              <td className={cx('px-4 py-2.5 text-right', STRONG)}>{fmtInt(r.count)}</td>
              <td className={cx('px-4 py-2.5 text-right font-semibold', STRONG)}>{fmtInt(r.count)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function PipelineHealth({ pipeline, findings }) {
  const stress = false

  // The 4th stage is computed from the live findings, so it changes when you resolve one.
  const unresolved = findings.filter(isPending)
  const counts = Object.fromEntries(STATUSES.map((s) => [s, findings.filter((f) => f.status === s).length]))
  const stages = pipeline.stages.map((s) => (s.id !== 'recon' ? s : {
    ...s,
    metric: { value: fmtInt(findings.length), label: 'discrepancies flagged' },
    details: [
      { label: STATUS_LABEL.open, value: counts.open },
      { label: STATUS_LABEL.investigating, value: counts.investigating },
      { label: STATUS_LABEL.resolved, value: counts.resolved },
      { label: 'Unresolved exposure', value: fmtMoneyWhole(sum(unresolved, (f) => f.exposure)) },
    ],
  }))

  return (
    <div className="space-y-6">
      <AlertBanner alert={pipeline.alert} />

      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className={cx('min-w-0 max-w-3xl text-sm', MUTED)}>
          This view is built from the latest published Silver run manifest and live PostgreSQL Gold counts. Source row accounting and quality-gate results are read from pipeline artifacts, not simulated scenarios.
        </p>
        <Badge tone="success">Live pipeline metadata</Badge>
      </div>

      {/* Columns follow the width of this content area: 1 (narrow), 2 (>= 42rem), 4 (>= 72rem). Nothing has a fixed width. */}
      <div className="@container">
        <div className="grid grid-cols-1 gap-6 @2xl:grid-cols-2 @6xl:grid-cols-4" role="list" aria-label="Medallion stages">
          {stages.map((stage) => (
            <div key={stage.id} role="listitem" className="flex min-w-0">
              <div className="flex min-w-0 flex-1 flex-col">
                <StageCard stage={stage}>
                  {stage.id === 'silver' && <SilverAudit sources={pipeline.sources} stress={stress} />}
                </StageCard>
              </div>
            </div>
          ))}
        </div>
      </div>

      <Panel title="Source files" description="Row counts at each layer, with the reasons behind every rejected row." bodyClassName="p-0">
        <FilesTable pipeline={pipeline} />
      </Panel>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-2">
        <Panel
          title="Quality gates"
          description={`${pipeline.gatesPassed} of ${pipeline.gatesTotal} passed. A failed gate stops Silver from publishing.`}
          bodyClassName="p-0"
        >
          <GatesList gates={pipeline.gates} />
        </Panel>

        <Panel
          title="Defect detection scorecard"
          description="Rejected and duplicate source records are accounted for using the published Silver run report."
          bodyClassName="p-0"
        >
          <Scorecard pipeline={pipeline} />
        </Panel>
      </div>
    </div>
  )
}
