import { useMemo, useState } from 'react'
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Eye, Search, X } from 'lucide-react'
import { Button, CARD, EmptyState, MUTED, RULE, STRONG, TYPE_ICON, TierDot, cx } from '../components/ui'
import { DIRECTION_LABEL, STATUS_LABEL, STATUSES, TIER_META, TYPE_META } from '../data/findings'
import { EXPOSURE_BUCKETS, filterFindings, sortFindings } from '../lib/metrics'
import { fmtDate, fmtInt, fmtMoney, fmtMoneyWhole, sum } from '../lib/format'

const DEFAULT_FILTERS = { search: '', type: 'all', status: 'all', tier: 'all', exposure: 'any' }
const PAGE_SIZE = 10
const DIRECTION_SHORT = { leakage: 'not collected', overbilled: 'over-charged', unknown: 'at risk' }

const FIELD = 'w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900'

// The status select is coloured like a pill, so the lifecycle stage reads at a glance.
const STATUS_STYLE = {
  open: 'border-orange-300 bg-orange-50 text-orange-800',
  investigating: 'border-blue-300 bg-blue-50 text-blue-800',
  resolved: 'border-green-300 bg-green-50 text-green-800',
}

function SortHeader({ label, sortKey, sort, onSort, align = 'left' }) {
  const active = sort.key === sortKey
  const Icon = !active ? ArrowUpDown : sort.dir === 'asc' ? ArrowUp : ArrowDown
  return (
    <th
      scope="col"
      aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
      className={cx('whitespace-nowrap px-4 py-3 text-xs font-semibold', MUTED, align === 'right' ? 'text-right' : 'text-left')}
    >
      <button type="button" onClick={() => onSort(sortKey)} className={cx('inline-flex items-center gap-1 hover:text-gray-900', active && STRONG)}>
        {label}
        <Icon size={13} aria-hidden="true" className="shrink-0" />
      </button>
    </th>
  )
}

export default function ReconciliationInspector({ findings, onOpen, onSetStatus }) {
  const [filters, setFilters] = useState(DEFAULT_FILTERS)
  const [sort, setSort] = useState({ key: 'exposure', dir: 'desc' })
  const [page, setPage] = useState(1)

  const filtered = useMemo(() => sortFindings(filterFindings(findings, filters), sort), [findings, filters, sort])
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const current = Math.min(page, pages)
  const rows = filtered.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE)
  const filtersActive = JSON.stringify(filters) !== JSON.stringify(DEFAULT_FILTERS)

  const update = (patch) => { setFilters((f) => ({ ...f, ...patch })); setPage(1) }
  const clear = () => { setFilters(DEFAULT_FILTERS); setPage(1) }
  const onSort = (key) => setSort((s) => (
    s.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: key === 'customer' ? 'asc' : 'desc' }
  ))

  const counts = useMemo(() => ({
    all: findings.length,
    ...Object.fromEntries(STATUSES.map((s) => [s, findings.filter((f) => f.status === s).length])),
  }), [findings])

  return (
    <div className="space-y-6">
      {/* ------------------------------------------------------------ filters */}
      <section className={cx(CARD, 'space-y-4 p-4')} aria-label="Filters">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-[minmax(0,2fr)_repeat(3,minmax(0,1fr))]">
          <label className="relative block md:col-span-2 xl:col-span-1">
            <span className="sr-only">Search findings</span>
            <Search size={16} aria-hidden="true" className={cx('pointer-events-none absolute left-3 top-1/2 -translate-y-1/2', MUTED)} />
            <input
              type="search"
              value={filters.search}
              onChange={(e) => update({ search: e.target.value })}
              placeholder="Search customer, customer ID, invoice or finding"
              className={cx(FIELD, 'pl-9 placeholder:text-gray-400')}
            />
          </label>

          <label className="block">
            <span className="sr-only">Discrepancy reason</span>
            <select className={FIELD} value={filters.type} onChange={(e) => update({ type: e.target.value })}>
              <option value="all">All reasons</option>
              {Object.entries(TYPE_META).map(([id, m]) => <option key={id} value={id}>{m.label}</option>)}
            </select>
          </label>

          <label className="block">
            <span className="sr-only">Evidence level</span>
            <select className={FIELD} value={filters.tier} onChange={(e) => update({ tier: e.target.value })}>
              <option value="all">All evidence levels</option>
              {Object.entries(TIER_META).map(([id, m]) => <option key={id} value={id}>{m.short}</option>)}
            </select>
          </label>

          <label className="block">
            <span className="sr-only">Minimum financial exposure</span>
            <select className={FIELD} value={filters.exposure} onChange={(e) => update({ exposure: e.target.value })}>
              {EXPOSURE_BUCKETS.map((b) => <option key={b.id} value={b.id}>{b.id === 'any' ? 'Any exposure' : `Exposure ${b.label}`}</option>)}
            </select>
          </label>
        </div>

        <div className={cx('flex flex-wrap items-center justify-between gap-3 border-t pt-4', RULE)}>
          <div role="group" aria-label="Status" className="inline-flex flex-wrap gap-1 rounded-lg bg-gray-100 p-1">
            {['all', ...STATUSES].map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => update({ status: s })}
                aria-pressed={filters.status === s}
                className={cx(
                  'whitespace-nowrap rounded-md px-3 py-1.5 text-sm font-semibold transition-colors',
                  filters.status === s ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-600 hover:text-gray-900',
                )}
              >
                {s === 'all' ? 'All' : STATUS_LABEL[s]} <span className="font-normal text-gray-400">{counts[s]}</span>
              </button>
            ))}
          </div>

          <ul className={cx('hidden flex-wrap items-center gap-x-5 gap-y-1 text-xs lg:flex', MUTED)} aria-label="Evidence level legend">
            {Object.entries(TIER_META).map(([id, m]) => (
              <li key={id} className="flex items-center gap-1.5" title={m.hint}><TierDot tier={id} size={9} /> {m.short}</li>
            ))}
          </ul>

          {filtersActive && <Button variant="ghost" size="sm" icon={X} onClick={clear}>Clear filters</Button>}
        </div>
      </section>

      {/* ------------------------------------------------------------ table */}
      <section className={cx(CARD, 'overflow-hidden')} aria-label="Findings">
        <div className={cx('border-b px-5 py-3 text-sm', RULE, MUTED)}>
          <span className={cx('font-bold', STRONG)}>{fmtInt(filtered.length)}</span> findings with a combined exposure of{' '}
          <span className={cx('font-bold', STRONG)}>{fmtMoneyWhole(sum(filtered, (f) => f.exposure))}</span>
        </div>

        {rows.length === 0 ? (
          <EmptyState
            title="No findings match these filters"
            body="Loosen the exposure threshold, pick another status, or clear the filters to see every finding."
            action={<Button variant="primary" onClick={clear}>Clear filters</Button>}
          />
        ) : (
          <div className="thin-scroll overflow-x-auto">
            <table className="w-full min-w-[980px] table-auto text-sm">
              <thead className={cx('border-b bg-gray-50', RULE)}>
                <tr>
                  <SortHeader label="Customer" sortKey="customer" sort={sort} onSort={onSort} />
                  <th scope="col" className={cx('px-4 py-3 text-left text-xs font-semibold', MUTED)}>Discrepancy reason</th>
                  <th scope="col" className={cx('px-4 py-3 text-right text-xs font-semibold', MUTED)}>Expected</th>
                  <th scope="col" className={cx('px-4 py-3 text-right text-xs font-semibold', MUTED)}>Billed</th>
                  <SortHeader label="Exposure" sortKey="exposure" sort={sort} onSort={onSort} align="right" />
                  <SortHeader label="Detected" sortKey="detectedAt" sort={sort} onSort={onSort} />
                  <th scope="col" className={cx('px-4 py-3 text-left text-xs font-semibold', MUTED)}>Status</th>
                  <th scope="col" className="px-4 py-3"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((f) => {
                  const Icon = TYPE_ICON[f.type]
                  return (
                    <tr key={f.id} onClick={() => onOpen(f.id)} className={cx('cursor-pointer border-b align-middle hover:bg-gray-50', RULE)}>
                      <td className="max-w-[240px] px-4 py-3">
                        <p className={cx('truncate font-semibold', STRONG)} title={f.customer.name}>{f.customer.name}</p>
                        <p className={cx('truncate text-xs', MUTED)}>{f.customer.crmId ?? f.customer.billingId}, {f.id}</p>
                      </td>
                      <td className="max-w-[260px] px-4 py-3">
                        <p className={cx('flex min-w-0 items-center gap-1.5 font-medium', STRONG)}>
                          <Icon size={14} aria-hidden="true" className={cx('shrink-0', MUTED)} />
                          <span className="truncate">{TYPE_META[f.type].label}</span>
                          <span title={TIER_META[f.tier].hint} className="ml-0.5 shrink-0"><TierDot tier={f.tier} size={8} /></span>
                        </p>
                        <p className={cx('truncate text-xs', MUTED)} title={f.summary}>{f.summary}</p>
                      </td>
                      <td className={cx('whitespace-nowrap px-4 py-3 text-right', STRONG)}>{fmtMoney(f.expectedAmount)}</td>
                      <td className={cx('whitespace-nowrap px-4 py-3 text-right', STRONG)}>{fmtMoney(f.billedAmount)}</td>
                      <td className="whitespace-nowrap px-4 py-3 text-right">
                        <p className={cx('font-bold', STRONG)}>{fmtMoney(f.exposure)}</p>
                        <p className={cx('text-xs', MUTED)} title={DIRECTION_LABEL[f.direction]}>{DIRECTION_SHORT[f.direction]}</p>
                      </td>
                      <td className={cx('whitespace-nowrap px-4 py-3', MUTED)}>{fmtDate(f.detectedAt)}</td>
                      <td className="px-4 py-3" onClick={(e) => e.stopPropagation()}>
                        <select
                          aria-label={`Status of ${f.id}`}
                          value={f.status}
                          onChange={(e) => onSetStatus(f.id, e.target.value)}
                          className={cx('rounded-full border px-3 py-1 text-xs font-semibold', STATUS_STYLE[f.status])}
                        >
                          {STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
                        </select>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex justify-end">
                          <Button variant="outline" size="sm" icon={Eye} onClick={(e) => { e.stopPropagation(); onOpen(f.id) }} aria-label={`Inspect ${f.id}`}>
                            Inspect
                          </Button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {filtered.length > 0 && (
          <div className={cx('flex flex-wrap items-center justify-between gap-3 border-t px-5 py-3 text-sm', RULE)}>
            <p className={MUTED}>Showing {(current - 1) * PAGE_SIZE + 1} to {Math.min(current * PAGE_SIZE, filtered.length)} of {filtered.length}</p>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" icon={ChevronLeft} disabled={current === 1} onClick={() => setPage(current - 1)}>Previous</Button>
              <span className={cx('px-2 text-xs', MUTED)}>Page {current} of {pages}</span>
              <Button variant="outline" size="sm" disabled={current === pages} onClick={() => setPage(current + 1)}>
                Next <ChevronRight size={14} aria-hidden="true" />
              </Button>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}
