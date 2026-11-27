import { ArrowLeftRight, CalendarClock, Copy, FileX, TrendingDown, TrendingUp, Unlink } from 'lucide-react'

export const BRAND = '#FF7900'
export const cx = (...parts) => parts.filter(Boolean).join(' ')

// ------------------------------------------------------------------ tokens ----------
// Data card: white, thin border, soft shadow, rounded. `min-w-0` lets it shrink inside a grid.
export const CARD = 'min-w-0 rounded-xl border border-gray-200 bg-white shadow-sm'
export const MUTED = 'text-gray-500'
export const STRONG = 'text-gray-900'
export const RULE = 'border-gray-200'
export const DIVIDE = 'divide-y divide-gray-200'

// ------------------------------------------------------------------ badges ----------
// `shrink-0` + `whitespace-nowrap`: a long heading next to a badge can never squash it.
const TONES = {
  neutral: 'bg-gray-100 text-gray-700 ring-gray-500/15',
  success: 'bg-green-50 text-green-700 ring-green-600/20',
  warning: 'bg-amber-50 text-amber-800 ring-amber-600/25',
  danger:  'bg-red-50 text-red-700 ring-red-600/20',
  info:    'bg-blue-50 text-blue-700 ring-blue-600/20',
  brand:   'bg-orange-50 text-orange-700 ring-orange-600/25',
}

export function Badge({ tone = 'neutral', icon: Icon, children, className }) {
  return (
    <span className={cx('inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ring-inset', TONES[tone], className)}>
      {Icon && <Icon size={12} aria-hidden="true" className="shrink-0" />}
      {children}
    </span>
  )
}

export const STATUS_TONE = { open: 'brand', investigating: 'info', resolved: 'success' }
export const STAGE_TONE = { healthy: 'success', warning: 'warning', halted: 'danger', stale: 'neutral' }

const DOT = {
  healthy: 'bg-green-500', pass: 'bg-green-500',
  warning: 'bg-amber-500',
  halted: 'bg-red-600', fail: 'bg-red-600',
  stale: 'bg-gray-400',
}
export function StatusDot({ status, className }) {
  return <span aria-hidden="true" className={cx('inline-block h-2.5 w-2.5 shrink-0 rounded-full', DOT[status] ?? 'bg-gray-400', className)} />
}

// Evidence level colours: orange = money we are sure about, greys = progressively less sure.
const TIER_COLOR = { verified: BRAND, estimated: '#6B7280', anomaly: '#D1D5DB' }
export const tierColor = (tier) => TIER_COLOR[tier]
export function TierDot({ tier, size = 10 }) {
  return <span aria-hidden="true" className="inline-block shrink-0 rounded-full" style={{ width: size, height: size, background: TIER_COLOR[tier] }} />
}

export const TYPE_ICON = {
  underbilling: TrendingDown,
  unbilled_service: FileX,
  plan_mismatch: ArrowLeftRight,
  overbilling: TrendingUp,
  duplicate_transaction: Copy,
  orphan_invoice: Unlink,
  period_mismatch: CalendarClock,
}

// ------------------------------------------------------------------ buttons ----------
const BUTTON = {
  primary: 'bg-[#FF7900] text-gray-900 hover:bg-[#E86E00] disabled:opacity-60',
  dark:    'bg-gray-900 text-white hover:bg-gray-700',
  outline: 'border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50',
  ghost:   'text-gray-600 hover:bg-gray-100',
}
const BUTTON_SIZE = { sm: 'px-3 py-1.5 text-xs', md: 'px-4 py-2 text-sm' }

export function Button({ variant = 'outline', size = 'md', icon: Icon, children, className, ...props }) {
  return (
    <button
      type="button"
      className={cx('inline-flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg font-semibold transition-colors', BUTTON[variant], BUTTON_SIZE[size], className)}
      {...props}
    >
      {Icon && <Icon size={size === 'sm' ? 14 : 16} aria-hidden="true" className="shrink-0" />}
      {children}
    </button>
  )
}

// ------------------------------------------------------------------ panel --------------
export function Panel({ title, description, action, children, className, bodyClassName }) {
  return (
    <section className={cx(CARD, 'flex flex-col', className)}>
      {(title || action) && (
        <header className={cx('flex flex-wrap items-start justify-between gap-3 border-b px-5 py-4', RULE)}>
          <div className="min-w-0 flex-1 space-y-1">
            <h2 className={cx('break-words text-base font-bold leading-snug', STRONG)}>{title}</h2>
            {description && <p className={cx('max-w-prose break-words text-sm', MUTED)}>{description}</p>}
          </div>
          {action && <div className="shrink-0">{action}</div>}
        </header>
      )}
      <div className={cx('min-w-0 flex-1', bodyClassName ?? 'p-5')}>{children}</div>
    </section>
  )
}

export function EmptyState({ title, body, action }) {
  return (
    <div className="flex flex-col items-center space-y-2 px-6 py-14 text-center">
      <p className={cx('text-base font-bold', STRONG)}>{title}</p>
      <p className={cx('max-w-sm text-sm', MUTED)}>{body}</p>
      {action}
    </div>
  )
}
