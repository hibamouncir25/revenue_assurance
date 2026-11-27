import { ArrowDownRight, ArrowUpRight } from 'lucide-react'
import { MUTED, STRONG, cx } from './ui'

export function MetricCell({ icon: Icon, label, value, sub, delta, hero = false }) {
  return (
    <div className="bg-white p-5 dark:bg-[#1C1C1C]">
      <div className="flex items-center justify-between gap-3">
        <p className={cx('text-sm font-semibold', MUTED)}>{label}</p>
        <span className={cx('grid h-8 w-8 place-items-center', hero ? 'bg-[#FF7900] text-black' : 'bg-[#EEEEEE] text-[#333333] dark:bg-[#2B2B2B] dark:text-[#DDDDDD]')} aria-hidden="true">
          <Icon size={16} />
        </span>
      </div>
      <p className={cx('mt-4 text-[2rem] font-extrabold leading-none tracking-tight', STRONG)}>{value}</p>
      {delta && (
        <p className={cx('mt-3 inline-flex items-center gap-1 text-xs font-bold', delta.good ? 'text-[#126512] dark:text-[#7BE07B]' : 'text-[#9A2A0B] dark:text-[#FF9B82]')}>
          {delta.up ? <ArrowUpRight size={14} aria-hidden="true" /> : <ArrowDownRight size={14} aria-hidden="true" />}
          {delta.text}
        </p>
      )}
      {sub && <p className={cx('mt-1 text-sm', MUTED)}>{sub}</p>}
    </div>
  )
}

/** Four cells inside one bordered band. The 1px gap shows the container colour as the divider. */
export default function KpiBand({ children }) {
  return (
    <div className="grid gap-px border border-[#DDDDDD] bg-[#DDDDDD] sm:grid-cols-2 xl:grid-cols-4 dark:border-[#333333] dark:bg-[#333333]">
      {children}
    </div>
  )
}
