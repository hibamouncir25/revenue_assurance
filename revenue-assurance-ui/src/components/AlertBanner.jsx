import { AlertTriangle } from 'lucide-react'
import { Button } from './ui'

export default function AlertBanner({ alert, onAction, actionLabel }) {
  if (!alert) return null
  return (
    <div role="alert" className="flex flex-wrap items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-4">
      <AlertTriangle size={20} className="mt-0.5 shrink-0 text-red-600" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <p className="break-words font-bold text-red-900">{alert.title}</p>
        <p className="max-w-3xl break-words text-sm text-red-800">{alert.body}</p>
      </div>
      {onAction && <Button variant="outline" size="sm" onClick={onAction}>{actionLabel}</Button>}
    </div>
  )
}
