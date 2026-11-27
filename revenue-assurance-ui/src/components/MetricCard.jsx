import { ArrowDownRight, ArrowUpRight } from 'lucide-react'
import { CARD, MUTED, STRONG, cx } from './ui'

/**
 * One KPI. Three separate vertical blocks (label row, number, description) inside a
 * `space-y-3` stack, so the number can never bleed into the text under it.
 */
export default function MetricCard({ icon: Icon, label, value, sub, delta, hero = false }) {
  return (
    <div className={cx(CARD, 'flex flex-col space-y-3 p-5')}>
      <div className="flex items-start justify-between gap-3">
        <p className={cx('min-w-0 truncate text-sm font-semibold', MUTED)} title={label}>{label}</p>
        <span
          className={cx('grid h-9 w-9 shrink-0 place-items-center rounded-lg', hero ? 'bg-[#FF7900] text-gray-900' : 'bg-gray-100 text-gray-600')}
          aria-hidden="true"
        >
          <Icon size={18} />
        </span>
      </div>

      <p className={cx('truncate text-3xl font-bold leading-tight tracking-tight', STRONG)} title={String(value)}>{value}</p>

      <div className="space-y-1.5">
        {delta && (
          <p className={cx('inline-flex max-w-full items-center gap-1 text-xs font-semibold', delta.good ? 'text-green-700' : 'text-red-700')}>
            {delta.up ? <ArrowUpRight size={14} aria-hidden="true" className="shrink-0" /> : <ArrowDownRight size={14} aria-hidden="true" className="shrink-0" />}
            <span className="min-w-0 break-words">{delta.text}</span>
          </p>
        )}
        {sub && <p className={cx('break-words text-sm', MUTED)}>{sub}</p>}
      </div>
    </div>
  )
}
