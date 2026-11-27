# Revenue Assurance UI

React dashboard for the Revenue Assurance and Reconciliation platform.
Stack: React 18, Vite 6, Tailwind CSS 4, Recharts 2, lucide-react. It runs on mock data.

## Run it

Requires Node.js 18 or newer.

```bash
npm install
npm run dev        # http://localhost:5173
npm run build      # production build in dist/
```

## What is in it

| View | What it shows |
|---|---|
| Executive overview | Four KPIs, six-month leakage trend, exposure by evidence level and by discrepancy type, largest open findings |
| Pipeline health | Four columns: Bronze ingestion, Silver cleansing (with rejected and duplicate counts per source), Gold star schema, Reconciliation findings (live). Then per-file counts and reject reasons, the 9 Silver quality gates, a defect detection scorecard, and a standard / stress scenario switch |
| Reconciliation inspector | 84 findings with search, reason, evidence level, exposure and status filters. Columns: customer, discrepancy reason, expected, billed, exposure, detected, lifecycle status (a dropdown you can change in place). Sortable, paginated |
| Detail drawer | CRM record next to billing record with mismatches highlighted, the numbers, usage evidence, activity history, status actions |

Evidence levels follow the platform's rule: orange is verified leakage, grey is estimated exposure or a data anomaly.

## Layout rules (why nothing overlaps)

- The fixed sidebar only appears from 1280px up; below that the same menu opens from the top bar.
- Card rows use `grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6`. Nothing in a card row has a fixed width.
- Every card and grid child has `min-w-0`, long labels use `truncate` or `break-words`, and badges use `shrink-0`.
- Each big number, its label and its description are separate blocks in a `space-y` stack.
- Wide tables scroll inside their own `overflow-x-auto` wrapper, so the page itself never scrolls sideways.

## Where the data comes from

All data is in `src/data/` and is deterministic, so screenshots stay reproducible.

- `findings.js` builds the findings. Replace `buildFindings()` with a fetch to an API that reads the Gold tables. Keep the object shape.
- `pipeline.js` holds the pipeline numbers. The `standard` scenario uses the real counts from one run of the pipeline on the adversarial test data. An API can serve `_silver_run.json` in the same shape.
- Currency: change `CURRENCY` in `src/lib/format.js` (for example to `'MAD'`).

## Files

```
src/
  App.jsx                         state, navigation, status changes with undo
  data/findings.js, pipeline.js   mock data
  lib/format.js, metrics.js       formatting, KPI maths, filtering, sorting
  components/                     Sidebar, Topbar, KpiBand, DetailDrawer, Toast, AlertBanner, ChartTooltip, ui
  views/                          ExecutiveOverview, PipelineHealth, ReconciliationInspector
```
