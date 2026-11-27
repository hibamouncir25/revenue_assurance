import { MUTED, STRONG, cx } from './ui'

export default function ChartTooltip({ active, payload, label, format }) {
  if (!active || !payload?.length) return null
  return (
    <div className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs shadow-md">
      {label != null && <p className={cx('mb-1 font-bold', STRONG)}>{label}</p>}
      {payload.filter((p) => p.value != null).map((p) => (
        <p key={p.dataKey ?? p.name} className={cx('flex items-center gap-2', MUTED)}>
          <span className="inline-block h-2 w-2 shrink-0 rounded-full" style={{ background: p.color ?? p.payload?.fill }} aria-hidden="true" />
          <span>{p.name}</span>
          <span className={cx('ml-auto pl-3 font-bold', STRONG)}>{format ? format(p.value) : p.value}</span>
        </p>
      ))}
    </div>
  )
}
