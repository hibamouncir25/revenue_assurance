import { Menu, RefreshCw } from 'lucide-react'
import { Badge, MUTED, STRONG, StatusDot, cx } from './ui'
import { fmtTime } from '../lib/format'

export default function Topbar({ title, subtitle, onRefresh, refreshing, lastSynced, onMenu, environmentLabel = 'Live warehouse' }) {
  return (
    <header className="sticky top-0 z-20 flex h-16 items-center gap-3 border-b border-gray-200 bg-white/95 px-4 backdrop-blur sm:px-6">
      <button
        type="button"
        onClick={onMenu}
        aria-label="Open menu"
        className="shrink-0 rounded-lg p-2 text-gray-700 hover:bg-gray-100 xl:hidden"
      >
        <Menu size={20} />
      </button>

      <div className="min-w-0 flex-1">
        <h1 className={cx('truncate text-lg font-bold leading-tight sm:text-xl', STRONG)}>{title}</h1>
        <p className={cx('hidden truncate text-sm sm:block', MUTED)}>{subtitle}</p>
      </div>

      <div className="hidden shrink-0 items-center gap-2 rounded-full border border-gray-200 bg-gray-50 px-3 py-1.5 text-xs font-semibold text-gray-700 md:flex">
        <StatusDot status={environmentLabel === 'Live PostgreSQL' ? 'healthy' : 'warning'} />
        {environmentLabel}
      </div>
      <span className={cx('hidden shrink-0 text-xs 2xl:inline', MUTED)}>Synced {fmtTime(lastSynced)}</span>

      <button
        type="button"
        onClick={onRefresh}
        disabled={refreshing}
        className="inline-flex shrink-0 items-center gap-2 rounded-lg bg-[#FF7900] px-3.5 py-2 text-sm font-semibold text-gray-900 hover:bg-[#E86E00] disabled:opacity-60"
      >
        <RefreshCw size={15} aria-hidden="true" className={refreshing ? 'animate-spin' : ''} />
        <span className="hidden sm:inline">{refreshing ? 'Refreshing' : 'Refresh'}</span>
        <span className="sr-only sm:hidden">Refresh</span>
      </button>
    </header>
  )
}
