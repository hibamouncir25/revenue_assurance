import { useEffect, useRef } from 'react'
import { CheckCircle, RotateCcw, Search, X } from 'lucide-react'
import { Badge, Button, CARD, DIVIDE, MUTED, RULE, STATUS_TONE, STRONG, TYPE_ICON, TierDot, cx } from './ui'
import { DIRECTION_LABEL, STATUS_LABEL, TIER_META, TYPE_META } from '../data/findings'
import { fmtDate, fmtDateTime, fmtInt, fmtMoney } from '../lib/format'

const FOCUSABLE = 'button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'

function Section({ title, children }) {
  return (
    <section className="space-y-2">
      <h3 className={cx('text-sm font-bold', STRONG)}>{title}</h3>
      {children}
    </section>
  )
}

function Comparison({ rows }) {
  const grid = 'grid grid-cols-[96px_minmax(0,1fr)_minmax(0,1fr)] sm:grid-cols-[150px_minmax(0,1fr)_minmax(0,1fr)]'
  return (
    <div className={cx(CARD, 'overflow-hidden')} role="table" aria-label="CRM record compared with billing record">
      <div role="row" className={cx(grid, 'border-b bg-gray-50', RULE)}>
        <div role="columnheader" className="p-3"><span className="sr-only">Field</span></div>
        <div role="columnheader" className="min-w-0 space-y-0.5 p-3">
          <p className={cx('text-sm font-bold', STRONG)}>CRM and usage</p>
          <p className={cx('text-xs', MUTED)}>What should be billed</p>
        </div>
        <div role="columnheader" className="min-w-0 space-y-0.5 p-3">
          <p className={cx('text-sm font-bold', STRONG)}>Billing system</p>
          <p className={cx('text-xs', MUTED)}>What was invoiced</p>
        </div>
      </div>
      {rows.map((r) => (
        <div key={r.label} role="row" className={cx(grid, 'border-b text-sm last:border-b-0', RULE, r.mismatch && 'bg-orange-50')}>
          <div role="rowheader" className={cx('break-words p-3 text-xs font-semibold', MUTED)}>{r.label}</div>
          <div role="cell" className={cx('min-w-0 break-words p-3', STRONG)}>{r.crm}</div>
          <div role="cell" className={cx('min-w-0 space-y-1 break-words border-l-[3px] p-3', STRONG, r.mismatch ? 'border-l-[#FF7900] font-semibold' : 'border-l-transparent')}>
            <p>{r.billing}</p>
            {r.mismatch && <Badge tone="brand">Mismatch</Badge>}
          </div>
        </div>
      ))}
    </div>
  )
}

function MathStrip({ math, exposure, direction }) {
  const cells = [
    { label: math.expectedLabel, value: fmtMoney(math.expected) },
    { label: 'Billed', value: fmtMoney(math.billed) },
    { label: DIRECTION_LABEL[direction], value: fmtMoney(exposure), accent: true },
  ]
  return (
    <div className={cx(CARD, 'grid grid-cols-1 sm:grid-cols-3', DIVIDE, 'sm:divide-x sm:divide-y-0')}>
      {cells.map((c) => (
        <div key={c.label} className="min-w-0 space-y-1 p-4">
          <p className={cx('break-words text-xs', MUTED)}>{c.label}</p>
          <p className={cx('truncate text-xl font-bold', c.accent ? 'text-orange-700' : STRONG)}>{c.value}</p>
        </div>
      ))}
    </div>
  )
}

export default function DetailDrawer({ finding, onClose, onSetStatus }) {
  const panelRef = useRef(null)
  const closeRef = useRef(null)
  const id = finding?.id
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose   // always call the latest handler without re-running the focus effect

  // Focus management: move focus in, trap Tab, close on Escape, give focus back on close.
  useEffect(() => {
    if (!id) return undefined
    const previous = document.activeElement
    closeRef.current?.focus()
    const originalOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    const onKey = (e) => {
      if (e.key === 'Escape') { onCloseRef.current(); return }
      if (e.key !== 'Tab' || !panelRef.current) return
      const items = [...panelRef.current.querySelectorAll(FOCUSABLE)]
      if (items.length === 0) return
      const first = items[0], last = items[items.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = originalOverflow
      if (previous && typeof previous.focus === 'function') previous.focus()
    }
  }, [id])

  if (!finding) return null
  const Icon = TYPE_ICON[finding.type]
  const tier = TIER_META[finding.tier]

  return (
    <div className="fixed inset-0 z-[60]" role="dialog" aria-modal="true" aria-labelledby="drawer-title">
      <div className="anim-fade absolute inset-0 bg-gray-900/50" onClick={onClose} aria-hidden="true" />
      <aside ref={panelRef} className="anim-drawer absolute inset-y-0 right-0 flex w-full max-w-[780px] flex-col bg-gray-50 shadow-2xl">
        <header className={cx('flex items-start justify-between gap-4 border-b bg-white px-5 py-4 sm:px-6', RULE)}>
          <div className="min-w-0 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className={cx('text-sm font-semibold', MUTED)}>{finding.id}</span>
              <Badge tone="neutral" icon={Icon}>{TYPE_META[finding.type].label}</Badge>
              <Badge tone={STATUS_TONE[finding.status]}>{STATUS_LABEL[finding.status]}</Badge>
            </div>
            <h2 id="drawer-title" className={cx('break-words text-2xl font-bold leading-tight tracking-tight', STRONG)}>{finding.customer.name}</h2>
            <p className={cx('break-words text-sm', MUTED)}>
              {finding.customer.crmId ?? finding.customer.billingId}, {finding.customer.segment}, {finding.customer.city}
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            aria-label="Close details"
            className="shrink-0 rounded-lg border border-gray-300 p-2 text-gray-700 hover:bg-gray-100"
          >
            <X size={18} />
          </button>
        </header>

        <div className="thin-scroll flex-1 space-y-6 overflow-y-auto px-5 py-6 sm:px-6">
          <div className={cx(CARD, 'grid grid-cols-1 sm:grid-cols-3', DIVIDE, 'sm:divide-x sm:divide-y-0')}>
            <div className="min-w-0 space-y-1.5 p-4">
              <p className={cx('text-xs', MUTED)}>Financial exposure</p>
              <p className={cx('truncate text-3xl font-bold leading-tight tracking-tight', STRONG)}>{fmtMoney(finding.exposure)}</p>
              <p className={cx('break-words text-xs', MUTED)}>{DIRECTION_LABEL[finding.direction]}</p>
            </div>
            <div className="min-w-0 space-y-1.5 p-4">
              <p className={cx('text-xs', MUTED)}>Evidence level</p>
              <p className={cx('flex items-center gap-2 text-base font-bold', STRONG)}><TierDot tier={finding.tier} size={12} /> {tier.short}</p>
              <p className={cx('break-words text-xs', MUTED)}>{tier.hint}</p>
            </div>
            <div className="min-w-0 space-y-1.5 p-4">
              <p className={cx('text-xs', MUTED)}>Billing period</p>
              <p className={cx('text-base font-bold', STRONG)}>{finding.period}</p>
              <p className={cx('break-words text-xs', MUTED)}>Detected {fmtDateTime(finding.detectedAt)}</p>
            </div>
          </div>

          <Section title="Why it happened">
            <div className={cx(CARD, 'space-y-3 border-l-4 border-l-[#FF7900] p-4 text-sm leading-relaxed', STRONG)}>
              <p className="break-words">{finding.explanation}</p>
              <p className={cx('break-words', MUTED)}><span className={cx('font-semibold', STRONG)}>Likely cause.</span> {finding.likelyCause}</p>
              <p className={cx('break-words', MUTED)}><span className={cx('font-semibold', STRONG)}>Next step.</span> {finding.nextStep}</p>
            </div>
          </Section>

          <Section title="CRM record next to billing record">
            <Comparison rows={finding.compare} />
          </Section>

          {finding.math && (
            <Section title="The numbers">
              <MathStrip math={finding.math} exposure={finding.exposure} direction={finding.direction} />
            </Section>
          )}

          {finding.usage && (
            <Section title="Usage evidence">
              <dl className={cx(CARD, 'grid grid-cols-2 gap-px overflow-hidden bg-gray-200 text-sm sm:grid-cols-4')}>
                {[
                  ['Service', finding.usage.metric],
                  ['Quantity', `${fmtInt(finding.usage.quantity)} ${finding.usage.unit}`],
                  ['Contract rate', fmtMoney(finding.usage.rate)],
                  ['Billed for usage', fmtMoney(finding.usage.billedUsage)],
                ].map(([k, v]) => (
                  <div key={k} className="min-w-0 space-y-0.5 bg-white p-3">
                    <dt className={cx('text-xs', MUTED)}>{k}</dt>
                    <dd className={cx('break-words font-semibold', STRONG)}>{v}</dd>
                  </div>
                ))}
              </dl>
            </Section>
          )}

          <Section title="Activity">
            <ol className={cx(CARD, DIVIDE)}>
              {finding.history.map((h, i) => (
                <li key={`${h.at}-${i}`} className="flex items-start gap-3 px-4 py-3 text-sm">
                  <span className="mt-1.5 inline-block h-2.5 w-2.5 shrink-0 rounded-full bg-[#FF7900]" aria-hidden="true" />
                  <div className="min-w-0 space-y-0.5">
                    <p className={cx('break-words', STRONG)}>{h.text}</p>
                    <p className={cx('text-xs', MUTED)}>{fmtDate(h.at)}, {new Date(h.at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}</p>
                  </div>
                </li>
              ))}
            </ol>
          </Section>
        </div>

        <footer className={cx('flex flex-wrap items-center justify-between gap-3 border-t bg-white px-5 py-3.5 sm:px-6', RULE)}>
          <Button variant="ghost" onClick={onClose}>Close</Button>
          <div className="flex flex-wrap gap-2">
            {finding.status === 'open' && (
              <Button variant="outline" icon={Search} onClick={() => onSetStatus(finding.id, 'investigating')}>Start investigation</Button>
            )}
            {finding.status !== 'resolved' && (
              <Button variant="primary" icon={CheckCircle} onClick={() => onSetStatus(finding.id, 'resolved')}>Mark as resolved</Button>
            )}
            {finding.status === 'resolved' && (
              <Button variant="outline" icon={RotateCcw} onClick={() => onSetStatus(finding.id, 'open')}>Reopen</Button>
            )}
          </div>
        </footer>
      </aside>
    </div>
  )
}
