import { Layers, LayoutDashboard, ShieldCheck, X } from 'lucide-react'
import { StatusDot, cx } from './ui'
import { fmtDateTime } from '../lib/format'

export const NAV = [
  { id: 'overview', label: 'Executive overview', icon: LayoutDashboard },
  { id: 'pipeline', label: 'Pipeline health', icon: Layers },
  { id: 'inspector', label: 'Reconciliation inspector', icon: ShieldCheck },
]

function NavContent({ view, onNavigate, pendingCount, pipeline, onClose }) {
  const silver = pipeline.stages.find((s) => s.id === 'silver')
  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 shrink-0 items-center justify-between gap-3 border-b border-white/10 px-5">
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[#FF7900] text-sm font-extrabold text-gray-900" aria-hidden="true">RA</div>
          <div className="min-w-0 leading-tight">
            <p className="truncate text-[15px] font-bold text-white">Revenue Assurance</p>
            <p className="truncate text-xs text-gray-400">Reconciliation platform</p>
          </div>
        </div>
        {onClose && (
          <button type="button" onClick={onClose} aria-label="Close menu" className="shrink-0 rounded-lg p-1.5 text-gray-300 hover:bg-white/10">
            <X size={18} />
          </button>
        )}
      </div>

      <nav aria-label="Main" className="flex-1 px-3 py-4">
        <ul className="space-y-1">
          {NAV.map(({ id, label, icon: Icon }) => {
            const active = view === id
            return (
              <li key={id}>
                <button
                  type="button"
                  onClick={() => onNavigate(id)}
                  aria-current={active ? 'page' : undefined}
                  className={cx(
                    'relative flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium transition-colors',
                    active ? 'bg-white/10 text-white' : 'text-gray-300 hover:bg-white/5 hover:text-white',
                  )}
                >
                  {active && <span className="absolute inset-y-2 left-0 w-1 rounded-r bg-[#FF7900]" aria-hidden="true" />}
                  <Icon size={18} aria-hidden="true" className={cx('shrink-0', active && 'text-[#FF7900]')} />
                  <span className="min-w-0 flex-1 truncate">{label}</span>
                  {id === 'inspector' && pendingCount > 0 && (
                    <span className="shrink-0 rounded-full bg-[#FF7900] px-2 py-0.5 text-xs font-bold text-gray-900">{pendingCount}</span>
                  )}
                </button>
              </li>
            )
          })}
        </ul>
      </nav>

      <div className="shrink-0 space-y-1 border-t border-white/10 px-5 py-4 text-xs text-gray-400">
        <p className="flex items-center gap-2 font-semibold text-gray-200">
          <StatusDot status={silver.status} />
          <span className="truncate">Silver {silver.statusLabel.toLowerCase()}</span>
        </p>
        <p className="truncate">Batch {pipeline.batchId}</p>
        <p className="truncate">{fmtDateTime(silver.updatedAt)}</p>
      </div>
    </div>
  )
}

// The fixed sidebar only appears from 1280px up, so the content area always keeps at least
// 1024px. Below that, the same menu opens as a drawer from the top bar.
export default function Sidebar({ view, onNavigate, pendingCount, pipeline, mobileOpen, onCloseMobile }) {
  return (
    <>
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 bg-[#111827] xl:block">
        <NavContent view={view} onNavigate={onNavigate} pendingCount={pendingCount} pipeline={pipeline} />
      </aside>
      {mobileOpen && (
        <div className="fixed inset-0 z-50 xl:hidden">
          <div className="anim-fade absolute inset-0 bg-gray-900/60" onClick={onCloseMobile} aria-hidden="true" />
          <aside className="anim-drawer absolute inset-y-0 left-0 w-72 max-w-[85vw] bg-[#111827]">
            <NavContent view={view} onNavigate={onNavigate} pendingCount={pendingCount} pipeline={pipeline} onClose={onCloseMobile} />
          </aside>
        </div>
      )}
    </>
  )
}
