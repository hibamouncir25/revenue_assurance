import { Undo2, X } from 'lucide-react'

export default function Toast({ toast, onClose }) {
  if (!toast) return null
  return (
    <div role="status" aria-live="polite" className="anim-toast fixed bottom-5 right-5 z-[70] flex max-w-sm items-center gap-3 rounded-xl bg-gray-900 px-4 py-3 text-sm text-white shadow-lg">
      <span className="min-w-0 flex-1 break-words">{toast.message}</span>
      {toast.undo && (
        <button type="button" onClick={() => { toast.undo(); onClose() }} className="inline-flex shrink-0 items-center gap-1 font-bold text-[#FF9A33] hover:underline">
          <Undo2 size={14} aria-hidden="true" /> Undo
        </button>
      )}
      <button type="button" onClick={onClose} aria-label="Dismiss" className="shrink-0 opacity-70 hover:opacity-100">
        <X size={16} />
      </button>
    </div>
  )
}
