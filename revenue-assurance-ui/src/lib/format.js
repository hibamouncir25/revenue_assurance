// Change CURRENCY to 'MAD' to show Moroccan dirhams everywhere (e.g. "MAD 24.00").
export const CURRENCY = 'USD'

const moneyFmt = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: CURRENCY, minimumFractionDigits: 2, maximumFractionDigits: 2,
})
const moneyWholeFmt = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: CURRENCY, maximumFractionDigits: 0,
})
const moneyCompactFmt = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: CURRENCY, notation: 'compact', maximumFractionDigits: 1,
})
const intFmt = new Intl.NumberFormat('en-US')
const dateTimeFmt = new Intl.DateTimeFormat('en-GB', {
  day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
})
const dateFmt = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
const timeFmt = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' })

export const fmtMoney = (n) => moneyFmt.format(n)
export const fmtMoneyWhole = (n) => moneyWholeFmt.format(n)
export const fmtMoneyCompact = (n) => moneyCompactFmt.format(n)
export const fmtInt = (n) => intFmt.format(n)
export const fmtPct = (n, digits = 1) => `${n.toFixed(digits)}%`
export const fmtDateTime = (iso) => dateTimeFmt.format(new Date(iso))
export const fmtDate = (iso) => dateFmt.format(new Date(iso))
export const fmtTime = (d) => timeFmt.format(d)

/** "3 min ago" relative to `now` (a Date). */
export function timeAgo(iso, now = new Date()) {
  const seconds = Math.max(0, Math.round((now - new Date(iso)) / 1000))
  if (seconds < 60) return 'just now'
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours} h ago`
  const days = Math.round(hours / 24)
  return `${days} d ago`
}

export const sum = (items, pick) => items.reduce((total, item) => total + pick(item), 0)
