import { useCallback, useEffect, useMemo, useState } from 'react'
import Sidebar from './components/Sidebar'
import Topbar from './components/Topbar'
import Toast from './components/Toast'
import DetailDrawer from './components/DetailDrawer'
import ExecutiveOverview from './views/ExecutiveOverview'
import PipelineHealth from './views/PipelineHealth'
import ReconciliationInspector from './views/ReconciliationInspector'
import { fetchFindings, fetchHealth, fetchPipeline, updateFindingStatus } from './lib/api'
import { isPending } from './lib/metrics'

const PAGES = {
  overview: { title: 'Executive overview', subtitle: 'Live reconciliation of CRM, billing and API usage records' },
  pipeline: { title: 'Pipeline health', subtitle: 'Latest published Bronze, Silver and Gold processing evidence' },
  inspector: { title: 'Reconciliation inspector', subtitle: 'Inspect source-backed discrepancies and persist investigation decisions' },
}

export default function App() {
  const [view, setView] = useState('overview')
  const [findings, setFindings] = useState([])
  const [pipeline, setPipeline] = useState(null)
  const [health, setHealth] = useState(null)
  const [selectedId, setSelectedId] = useState(null)
  const [refreshing, setRefreshing] = useState(false)
  const [initialLoading, setInitialLoading] = useState(true)
  const [lastSynced, setLastSynced] = useState(null)
  const [error, setError] = useState('')
  const [toast, setToast] = useState(null)
  const [menuOpen, setMenuOpen] = useState(false)

  const reload = useCallback(async () => {
    const [nextFindings, nextPipeline, nextHealth] = await Promise.all([
      fetchFindings(), fetchPipeline(), fetchHealth(),
    ])
    setFindings(nextFindings)
    setPipeline(nextPipeline)
    setHealth(nextHealth)
    setLastSynced(new Date())
    setError('')
  }, [])

  useEffect(() => {
    let active = true
    Promise.all([fetchFindings(), fetchPipeline(), fetchHealth()])
      .then(([nextFindings, nextPipeline, nextHealth]) => {
        if (!active) return
        setFindings(nextFindings)
        setPipeline(nextPipeline)
        setHealth(nextHealth)
        setLastSynced(new Date())
      })
      .catch((err) => { if (active) setError(err.message) })
      .finally(() => { if (active) setInitialLoading(false) })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (!toast) return undefined
    const timer = setTimeout(() => setToast(null), 5000)
    return () => clearTimeout(timer)
  }, [toast])

  const pendingCount = useMemo(() => findings.filter(isPending).length, [findings])
  const selected = useMemo(() => findings.find((f) => f.id === selectedId) ?? null, [findings, selectedId])

  const refresh = useCallback(async () => {
    setRefreshing(true)
    try {
      await reload()
      setToast({ message: 'Warehouse data refreshed successfully' })
    } catch (err) {
      setError(err.message)
      setToast({ message: `Refresh failed: ${err.message}` })
    } finally {
      setRefreshing(false)
    }
  }, [reload])

  const setStatus = useCallback(async (id, status) => {
    try {
      await updateFindingStatus(id, status)
      await reload()
      const labels = { open: 'reopened', investigating: 'moved to investigating', resolved: 'marked as resolved' }
      setToast({ message: `${id} ${labels[status]}` })
    } catch (err) {
      setError(err.message)
      setToast({ message: `Status update failed: ${err.message}` })
    }
  }, [reload])

  const closeDrawer = useCallback(() => setSelectedId(null), [])
  const navigate = useCallback((next) => {
    setView(next)
    setMenuOpen(false)
    window.scrollTo({ top: 0 })
  }, [])

  const page = PAGES[view]

  if (initialLoading) {
    return (
      <div className="grid min-h-screen place-items-center bg-gray-50 p-6">
        <div className="rounded-xl border border-gray-200 bg-white p-6 text-center shadow-sm">
          <div className="mx-auto mb-3 h-8 w-8 animate-spin rounded-full border-4 border-gray-200 border-t-[#FF7900]" />
          <p className="font-semibold text-gray-900">Connecting to the Gold warehouse</p>
          <p className="mt-1 text-sm text-gray-500">Loading reconciliation findings and pipeline lineage…</p>
        </div>
      </div>
    )
  }

  if (!pipeline || error && findings.length === 0) {
    return (
      <div className="grid min-h-screen place-items-center bg-gray-50 p-6">
        <div className="max-w-xl rounded-xl border border-red-200 bg-white p-6 shadow-sm">
          <p className="text-xs font-bold uppercase tracking-wide text-red-700">Warehouse connection problem</p>
          <h1 className="mt-2 text-xl font-bold text-gray-900">Live data is unavailable</h1>
          <p className="mt-2 text-sm leading-6 text-gray-600">{error || 'The API did not return a pipeline summary.'}</p>
          <p className="mt-3 text-sm text-gray-600">Start PostgreSQL, run the Gold reconciliation pipeline, then start the API at <code>http://127.0.0.1:8000</code>.</p>
          <button type="button" onClick={refresh} className="mt-5 rounded-lg bg-[#FF7900] px-4 py-2 text-sm font-semibold text-gray-900">Retry connection</button>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-gray-50">
      <Sidebar
        view={view} onNavigate={navigate} pendingCount={pendingCount} pipeline={pipeline}
        mobileOpen={menuOpen} onCloseMobile={() => setMenuOpen(false)}
      />
      <div className="flex min-h-screen min-w-0 flex-col xl:pl-64">
        <Topbar
          title={page.title} subtitle={page.subtitle}
          onRefresh={refresh} refreshing={refreshing} lastSynced={lastSynced}
          onMenu={() => setMenuOpen(true)} environmentLabel={health?.database === 'ready' ? 'Live PostgreSQL' : 'Warehouse unavailable'}
        />
        {error && (
          <div role="alert" className="mx-4 mt-4 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 sm:mx-6">
            {error}
          </div>
        )}
        <main className="mx-auto w-full min-w-0 max-w-[1600px] flex-1 p-4 sm:p-6">
          {view === 'overview' && (
            <ExecutiveOverview findings={findings} pipeline={pipeline} onOpenFinding={setSelectedId} onNavigate={navigate} />
          )}
          {view === 'pipeline' && (
            <PipelineHealth pipeline={pipeline} findings={findings} scenario="live" onScenario={() => {}} />
          )}
          {view === 'inspector' && (
            <ReconciliationInspector findings={findings} onOpen={setSelectedId} onSetStatus={setStatus} />
          )}
        </main>
      </div>
      <DetailDrawer finding={selected} onClose={closeDrawer} onSetStatus={setStatus} />
      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
