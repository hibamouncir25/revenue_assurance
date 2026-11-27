#!/usr/bin/env python3
#!/usr/bin/env python3
"""
dashboard.py  --  Revenue Assurance | Leakage Overview
=======================================================
Enterprise-grade Streamlit dashboard on top of the Gold warehouse
(fact_reconciliation, fact_usage, fact_billing, dim_customer).

Run
---
    export PGPASSWORD=your_password
    streamlit run dashboard.py

Design notes
------------
* KPI cards are custom HTML (not st.metric) so the colour of every badge is driven by
  BUSINESS meaning: revenue leakage is always red/amber, never green.
* Chart and table panels are st.container(key="card_*") blocks styled via the
  `.st-key-card_*` classes Streamlit generates (Streamlit >= 1.39).
* The table is a pandas Styler rendered to HTML: sticky header, status pills, inline
  data bars - no harsh heatmap.
* Every value coming from the database is HTML-escaped before it is injected into markup.
"""

from __future__ import annotations

import html
import os
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import psycopg2
import streamlit as st

st.set_page_config(page_title="Revenue Assurance", layout="wide", initial_sidebar_state="expanded")

FONT_STACK = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"

# Reason codes -> display label + colour (colours are reused by charts and pills)
REASONS = {
    "missing_billing":    {"label": "Missing billing",    "color": "#E5484D"},
    "amount_mismatch":    {"label": "Amount mismatch",    "color": "#F59E0B"},
    "unexpected_billing": {"label": "Unexpected billing", "color": "#6366F1"},
}
FALLBACK_REASON = {"label": "Other", "color": "#94A3B8"}

# --------------------------------------------------------------------------- #
# 1. STYLES
# --------------------------------------------------------------------------- #
CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

:root{
  --bg:#F6F7F9; --card:#FFFFFF; --border:#E5E7EB; --border-soft:#EEF0F3;
  --ink:#0F172A; --ink2:#334155; --muted:#64748B; --faint:#94A3B8;
  --red:#DC2626; --red-bg:#FEF2F2; --red-bd:#FECACA;
  --amber:#B45309; --amber-bg:#FFFBEB; --amber-bd:#FDE68A;
  --green:#047857; --green-bg:#ECFDF5; --green-bd:#A7F3D0;
  --indigo:#4F46E5; --indigo-bg:#EEF2FF; --indigo-bd:#C7D2FE;
  --shadow:0 1px 2px rgba(16,24,40,.04), 0 1px 3px rgba(16,24,40,.06);
  --shadow-hover:0 4px 12px rgba(16,24,40,.08), 0 1px 3px rgba(16,24,40,.06);
  --font:Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
}

/* ---- App shell ---------------------------------------------------------- */
.stApp{background:var(--bg);color:var(--ink);font-family:var(--font) !important;}
.stApp p,.stApp label,.stApp input,.stApp textarea,.stApp button,.stApp h1,.stApp h2,.stApp h3{font-family:var(--font) !important;}
#MainMenu,footer,[data-testid="stToolbar"],[data-testid="stDecoration"]{display:none !important;}
[data-testid="stHeader"]{background:transparent;}
.block-container{padding:2.25rem 2.5rem 3rem;max-width:1400px;}
[data-testid="stHorizontalBlock"]{gap:1rem;}
[data-testid="stVerticalBlock"]{gap:1rem;}

/* ---- Sidebar ------------------------------------------------------------ */
[data-testid="stSidebar"]{background:#FFFFFF;border-right:1px solid var(--border);}
[data-testid="stSidebar"] .block-container,[data-testid="stSidebarContent"]{padding-top:1.5rem;}
.sb-title{font-size:11.5px;font-weight:600;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);margin:0 0 .25rem;}
.sb-note{font-size:12px;line-height:1.5;color:var(--faint);margin-top:.25rem;}
[data-testid="stSidebar"] label p{font-size:13px;font-weight:500;color:var(--ink2);}
[data-testid="stSidebar"] [data-baseweb="select"]>div,[data-testid="stSidebar"] input{border-radius:8px;border-color:var(--border);background:#fff;}
[data-testid="stSidebar"] [data-testid="stExpander"]{border:1px solid var(--border);border-radius:10px;box-shadow:none;}

/* ---- Header ------------------------------------------------------------- */
.ra-header{display:flex;justify-content:space-between;align-items:flex-end;gap:1.5rem;margin-bottom:.25rem;}
.ra-brand{display:flex;align-items:center;gap:10px;margin-bottom:14px;}
.ra-mark{width:28px;height:28px;border-radius:8px;display:flex;align-items:center;justify-content:center;
  background:linear-gradient(135deg,#312E81 0%,#4F46E5 100%);box-shadow:0 1px 2px rgba(49,46,129,.35);}
.ra-mark svg{width:16px;height:16px;stroke:#fff;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;}
.ra-brand-name{font-size:13.5px;font-weight:600;color:var(--ink);letter-spacing:-.01em;}
.ra-crumb{font-size:13px;color:var(--faint);}
.ra-title{font-size:28px;font-weight:650;letter-spacing:-.025em;color:var(--ink);line-height:1.15;margin:0;}
.ra-sub{font-size:14px;color:var(--muted);margin-top:6px;}
.ra-meta{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;}
.chip{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;font-weight:500;color:var(--ink2);
  background:#fff;border:1px solid var(--border);border-radius:999px;padding:5px 12px;box-shadow:var(--shadow);}
.chip i{width:7px;height:7px;border-radius:50%;background:#10B981;box-shadow:0 0 0 3px rgba(16,185,129,.18);}

/* ---- Insight banner ------------------------------------------------------ */
.insight{display:flex;gap:12px;align-items:flex-start;border-radius:10px;padding:12px 16px;font-size:13.5px;line-height:1.5;margin:.5rem 0 .25rem;}
.insight.red{background:var(--red-bg);border:1px solid var(--red-bd);border-left:3px solid var(--red);color:#7F1D1D;}
.insight.green{background:var(--green-bg);border:1px solid var(--green-bd);border-left:3px solid #10B981;color:#064E3B;}
.insight b{font-weight:600;}
.insight svg{flex:none;width:18px;height:18px;margin-top:1px;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;}
.insight.red svg{stroke:var(--red);} .insight.green svg{stroke:#10B981;}

/* ---- KPI cards ------------------------------------------------------------ */
.kpi{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:18px 20px 16px;
  box-shadow:var(--shadow);min-height:142px;transition:box-shadow .15s ease,border-color .15s ease;}
.kpi:hover{box-shadow:var(--shadow-hover);border-color:#D8DCE3;}
.kpi.accent-red{border-top:2px solid var(--red);}
.kpi-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;}
.kpi-label{font-size:11.5px;font-weight:600;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);}
.kpi-icon{width:30px;height:30px;border-radius:8px;display:flex;align-items:center;justify-content:center;background:#F3F4F6;}
.kpi-icon svg{width:16px;height:16px;fill:none;stroke:var(--muted);stroke-width:2;stroke-linecap:round;stroke-linejoin:round;}
.kpi-icon.red{background:var(--red-bg);} .kpi-icon.red svg{stroke:var(--red);}
.kpi-value{font-size:31px;font-weight:650;letter-spacing:-.03em;color:var(--ink);line-height:1.1;font-variant-numeric:tabular-nums;}
.kpi-value.red{color:var(--red);}
.kpi-foot{display:flex;align-items:center;gap:8px;margin-top:12px;flex-wrap:wrap;}
.kpi-ctx{font-size:12.5px;color:var(--muted);}
.badge{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:600;padding:2px 9px;border-radius:999px;border:1px solid;font-variant-numeric:tabular-nums;}
.badge svg{width:11px;height:11px;fill:none;stroke:currentColor;stroke-width:2.5;stroke-linecap:round;stroke-linejoin:round;}
.badge.red{color:var(--red);background:var(--red-bg);border-color:var(--red-bd);}
.badge.amber{color:var(--amber);background:var(--amber-bg);border-color:var(--amber-bd);}
.badge.green{color:var(--green);background:var(--green-bg);border-color:var(--green-bd);}
.badge.neutral{color:var(--indigo);background:var(--indigo-bg);border-color:var(--indigo-bd);}

/* ---- Panels (st.container(key="card_*")) --------------------------------- */
div[class*="st-key-card"]{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:20px 22px 14px;box-shadow:var(--shadow);}
.card-title{font-size:14.5px;font-weight:600;color:var(--ink);letter-spacing:-.01em;}
.card-sub{font-size:12.5px;color:var(--muted);margin:2px 0 6px;}

/* ---- Table ----------------------------------------------------------------- */
.table-scroll{max-height:460px;overflow:auto;border:1px solid var(--border);border-radius:10px;margin-top:10px;}
.ra-table{width:100%;border-collapse:separate;border-spacing:0;font-size:13.5px;color:var(--ink2);}
.ra-table th{position:sticky;top:0;z-index:1;background:#F9FAFB;text-align:left;padding:10px 16px;font-size:11px;font-weight:600;
  letter-spacing:.06em;text-transform:uppercase;color:var(--muted);border-bottom:1px solid var(--border);white-space:nowrap;}
.ra-table td{padding:12px 16px;border-bottom:1px solid var(--border-soft);vertical-align:middle;white-space:nowrap;background:#fff;}
.ra-table tbody tr:last-child td{border-bottom:none;}
.ra-table tbody tr:hover td{background:#FAFBFC;}
.ra-table th:nth-child(n+3):nth-child(-n+5),.ra-table td:nth-child(n+3):nth-child(-n+5){text-align:right;font-variant-numeric:tabular-nums;}
.acct-name{font-weight:550;color:var(--ink);}
.acct-id{font-size:12px;color:var(--faint);font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;margin-top:1px;}
.pill{display:inline-flex;align-items:center;gap:7px;padding:3px 10px;border-radius:999px;border:1px solid var(--border);
  background:#fff;font-size:12px;font-weight:500;color:var(--ink2);}
.pill i{width:6px;height:6px;border-radius:50%;background:var(--c);}
.diff{display:flex;flex-direction:column;align-items:flex-end;gap:5px;min-width:96px;}
.diff-val{font-weight:600;}
.diff-val.leak{color:var(--red);} .diff-val.over{color:var(--indigo);}
.bar{width:84px;height:4px;border-radius:99px;background:#F1F3F5;overflow:hidden;}
.bar span{display:block;height:100%;border-radius:99px;}
.bar span.leak{background:linear-gradient(90deg,#FCA5A5,#EF4444);}
.bar span.over{background:linear-gradient(90deg,#C7D2FE,#6366F1);}

/* ---- Misc ------------------------------------------------------------------ */
[data-testid="stDownloadButton"] button{border-radius:8px;border:1px solid var(--border);background:#fff;color:var(--ink2);
  font-size:13px;font-weight:500;box-shadow:var(--shadow);}
[data-testid="stDownloadButton"] button:hover{border-color:#CBD5E1;color:var(--ink);}
.empty{background:#fff;border:1px dashed #CBD5E1;border-radius:12px;padding:48px 24px;text-align:center;color:var(--muted);font-size:14px;}
.empty b{display:block;color:var(--ink);font-size:15px;margin-bottom:4px;}
.footnote{font-size:12px;color:var(--faint);margin-top:.5rem;}
</style>
"""

ICONS = {
    "mark":   '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/>',
    "down":   '<polyline points="22 17 13.5 8.5 8.5 13.5 2 7"/><polyline points="16 17 22 17 22 11"/>',
    "chart":  '<path d="M3 3v18h18"/><path d="M7 15l4-4 3 3 5-6"/>',
    "doc":    '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>'
              '<line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="15" y2="17"/>',
    "alert":  '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
              '<line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
    "check":  '<polyline points="20 6 9 17 4 12"/>',
    "arrow":  '<line x1="7" y1="7" x2="17" y2="17"/><polyline points="17 8 17 17 8 17"/>',
}


def svg(name: str, extra: str = "") -> str:
    return f'<svg viewBox="0 0 24 24" {extra}>{ICONS[name]}</svg>'


# --------------------------------------------------------------------------- #
# 2. HELPERS
# --------------------------------------------------------------------------- #
def render(markup: str) -> None:
    """
    Inject HTML safely: minify to one line (Markdown would otherwise treat blank / indented lines
    as code blocks) and escape '$' (Streamlit would otherwise try to render $...$ as LaTeX).
    """
    one_line = " ".join(line.strip() for line in markup.splitlines() if line.strip())
    st.markdown(one_line.replace("$", "&#36;"), unsafe_allow_html=True)


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def usd(value: float, signed: bool = False) -> str:
    sign = "-" if value < 0 else ("+" if signed and value > 0 else "")
    v = abs(value)
    if v >= 1_000_000:
        return f"{sign}${v / 1_000_000:,.2f}M"
    return f"{sign}${v:,.2f}"


def reason_meta(code: str) -> dict:
    return REASONS.get(code, {"label": str(code).replace("_", " ").capitalize(), "color": FALLBACK_REASON["color"]})


# --------------------------------------------------------------------------- #
# 3. DATA ACCESS
# --------------------------------------------------------------------------- #
RECON_SQL = """
SELECT r.reconciliation_id, r.customer_key,
       c.customer_name, c.crm_customer_id, c.billing_customer_id, c.api_key,
       r.period_start, r.period_end, r.expected_amount, r.billed_amount,
       r.discrepancy_amount, r.discrepancy_reason
FROM   fact_reconciliation r
JOIN   dim_customer c USING (customer_key)
"""

# Monthly totals for ALL accounts (not only flagged ones), used for leakage rate and coverage.
TOTALS_SQL = """
WITH e AS (SELECT date_trunc('month', event_timestamp)::date AS period_start, SUM(expected_charge) AS expected_total
           FROM fact_usage GROUP BY 1),
     b AS (SELECT date_trunc('month', invoice_date)::date AS period_start, SUM(actual_billed_amount) AS billed_total
           FROM fact_billing GROUP BY 1)
SELECT COALESCE(e.period_start, b.period_start) AS period_start,
       COALESCE(e.expected_total, 0) AS expected_total,
       COALESCE(b.billed_total, 0)   AS billed_total
FROM e FULL OUTER JOIN b ON e.period_start = b.period_start
ORDER BY 1 DESC
"""

ACCOUNTS_SQL = "SELECT COUNT(*) AS n FROM dim_customer"


@st.cache_data(ttl=60, show_spinner=False)
def run_query(conn_params: tuple, query: str) -> pd.DataFrame:
    """Run a read-only query; Decimal columns become float (this is a display layer)."""
    host, port, dbname, user, password = conn_params
    conn = psycopg2.connect(host=host, port=port, dbname=dbname, user=user, password=password, connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(query)
            df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    finally:
        conn.close()
    for col in df.columns:
        if df[col].map(lambda v: v.__class__.__name__ == "Decimal").any():
            df[col] = df[col].astype(float)
    return df


# --------------------------------------------------------------------------- #
# 4. COMPONENTS
# --------------------------------------------------------------------------- #
def kpi_card(label: str, value: str, icon: str, badge_text: str, tone: str, context: str,
             value_tone: str = "", accent: str = "", badge_icon: str = "") -> str:
    badge_svg = svg(badge_icon) if badge_icon else ""
    return f"""
    <div class="kpi {accent}">
      <div class="kpi-top">
        <span class="kpi-label">{esc(label)}</span>
        <span class="kpi-icon {value_tone}">{svg(icon)}</span>
      </div>
      <div class="kpi-value {value_tone}">{esc(value)}</div>
      <div class="kpi-foot">
        <span class="badge {tone}">{badge_svg}{esc(badge_text)}</span>
        <span class="kpi-ctx">{esc(context)}</span>
      </div>
    </div>"""


def leakage_tone(rate: float, leakage: float) -> tuple[str, str]:
    """Severity of revenue leakage. Leakage is NEVER shown green unless it is actually zero/negligible."""
    if leakage <= 0:
        return "green", "Clear"
    if rate >= 0.05:
        return "red", "Critical"
    if rate >= 0.01:
        return "amber", "Elevated"
    return "amber", "Low"


def coverage_tone(coverage: float) -> str:
    return "green" if coverage >= 0.99 else "amber" if coverage >= 0.95 else "red"


def base_layout(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=0, r=0, t=6, b=0),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT_STACK, size=12, color="#475569"),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#E5E7EB", font=dict(family=FONT_STACK, size=12, color="#0F172A")),
    )
    fig.update_xaxes(showgrid=False, zeroline=False, showline=False)
    fig.update_yaxes(showgrid=False, zeroline=False, showline=False)
    return fig


def top_accounts_chart(df: pd.DataFrame, top_n: int = 8) -> go.Figure:
    """Horizontal bars of the largest UNDER-billed accounts, coloured by reason code."""
    leak = df[df["discrepancy_amount"] > 0]
    totals = leak.groupby("account_name")["discrepancy_amount"].sum().nlargest(top_n)
    leak = leak[leak["account_name"].isin(totals.index)]

    fig = go.Figure()
    for code, grp in leak.groupby("discrepancy_reason"):
        meta = reason_meta(code)
        by_acct = grp.groupby("account_name")["discrepancy_amount"].sum()
        fig.add_bar(
            y=by_acct.index, x=by_acct.values, orientation="h", name=meta["label"],
            marker=dict(color=meta["color"], cornerradius=4),
            text=[usd(v) for v in by_acct.values], textposition="outside", cliponaxis=False,
            textfont=dict(size=12, color="#0F172A"),
            hovertemplate="<b>%{y}</b><br>Leakage: %{x:$,.2f}<extra>" + meta["label"] + "</extra>",
        )
    base_layout(fig, height=max(250, 46 * len(totals) + 30))
    fig.update_layout(barmode="stack", bargap=0.5, showlegend=True,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=12)))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(categoryorder="total ascending", tickfont=dict(size=12.5, color="#334155"), ticksuffix="  ")
    return fig


def reason_donut(df: pd.DataFrame) -> go.Figure:
    """Share of absolute discrepancy value by reason code, with the total in the centre."""
    agg = (df.assign(abs_amount=df["discrepancy_amount"].abs())
             .groupby("discrepancy_reason")["abs_amount"].sum().sort_values(ascending=False))
    metas = [reason_meta(c) for c in agg.index]
    fig = go.Figure(go.Pie(
        labels=[m["label"] for m in metas], values=agg.values, hole=0.74, sort=False, textinfo="none",
        marker=dict(colors=[m["color"] for m in metas], line=dict(color="#FFFFFF", width=3)),
        hovertemplate="<b>%{label}</b><br>%{value:$,.2f} (%{percent})<extra></extra>",
    ))
    base_layout(fig, height=300)
    fig.update_layout(
        showlegend=True, legend=dict(orientation="h", yanchor="top", y=-0.02, xanchor="center", x=0.5, font=dict(size=12)),
        annotations=[
            dict(text=f"<b>{usd(float(agg.sum()))}</b>", x=0.5, y=0.54, showarrow=False,
                 font=dict(size=24, color="#0F172A", family=FONT_STACK)),
            dict(text="TOTAL VARIANCE", x=0.5, y=0.42, showarrow=False,
                 font=dict(size=10.5, color="#94A3B8", family=FONT_STACK)),
        ],
    )
    return fig


def build_table_html(df: pd.DataFrame) -> str:
    """Render the discrepancy table as clean enterprise HTML via a pandas Styler (no heatmap)."""
    max_abs = max(df["discrepancy_amount"].abs().max(), 0.01)

    def account_cell(row) -> str:
        return (f'<div class="acct-name">{esc(row["account_name"])}</div>'
                f'<div class="acct-id">{esc(row["account_id"])}</div>')

    def diff_cell(value: float) -> str:
        kind = "leak" if value > 0 else "over"
        width = max(4, abs(value) / max_abs * 100)
        return (f'<div class="diff"><span class="diff-val {kind}">{usd(value)}</span>'
                f'<div class="bar"><span class="{kind}" style="width:{width:.0f}%"></span></div></div>')

    def reason_cell(code: str) -> str:
        meta = reason_meta(code)
        return f'<span class="pill" style="--c:{meta["color"]}"><i></i>{esc(meta["label"])}</span>'

    view = pd.DataFrame({
        "Account": df.apply(account_cell, axis=1),
        "Period": df["period_start"].map(lambda d: pd.Timestamp(d).strftime("%b %Y")),
        "Expected": df["expected_amount"],
        "Billed": df["billed_amount"],
        "Difference": df["discrepancy_amount"],
        "Reason": df["discrepancy_reason"],
    })
    styler = (view.style
              .format({"Expected": lambda v: usd(v), "Billed": lambda v: usd(v),
                       "Difference": diff_cell, "Reason": reason_cell}, escape=None)
              .hide(axis="index")
              .set_table_attributes('class="ra-table"'))
    return styler.to_html()


# --------------------------------------------------------------------------- #
# 5. PAGE
# --------------------------------------------------------------------------- #
render(CSS)

# Sidebar: create the containers first (display order), fill the data-source box first (so data can load).
filters_box = st.sidebar.container()
source_box = st.sidebar.expander("Data source", expanded=False)
with source_box:
    host = st.text_input("Host", value=os.getenv("PGHOST", "localhost"))
    port = st.text_input("Port", value=os.getenv("PGPORT", "5432"))
    dbname = st.text_input("Database", value=os.getenv("PGDATABASE", "revenue_assurance"))
    user = st.text_input("User", value=os.getenv("PGUSER", "postgres"))
    password = st.text_input("Password", value=os.getenv("PGPASSWORD", ""), type="password")

conn_params = (host, port, dbname, user, password)
try:
    recon = run_query(conn_params, RECON_SQL)
    totals = run_query(conn_params, TOTALS_SQL)
    n_accounts = int(run_query(conn_params, ACCOUNTS_SQL)["n"].iloc[0])
except Exception as exc:  # connection / schema problems: show a clear message instead of a stack trace
    render(f'<div class="empty"><b>Cannot load the warehouse</b>{esc(str(exc).strip().splitlines()[0])}<br>'
           f'Check the connection in "Data source" (sidebar) and that gold_reconciliation.py has been run.</div>')
    st.stop()

if recon.empty:
    render('<div class="empty"><b>No discrepancies found</b>fact_reconciliation is empty. '
           'Run gold_reconciliation.py to populate it.</div>')
    st.stop()

# Friendly account naming: name > CRM id > billing id > api key
recon["account_name"] = (recon["customer_name"].fillna(recon["crm_customer_id"])
                         .fillna(recon["billing_customer_id"]).fillna(recon["api_key"]).fillna("Unknown account"))
recon["account_id"] = (recon["crm_customer_id"].fillna(recon["billing_customer_id"])
                       .fillna(recon["api_key"]).fillna("-"))
recon["period_start"] = pd.to_datetime(recon["period_start"])
totals["period_start"] = pd.to_datetime(totals["period_start"])

# ---- Filters --------------------------------------------------------------- #
with filters_box:
    render('<div class="sb-title">Filters</div>')
    periods = sorted(set(totals["period_start"]) | set(recon["period_start"]), reverse=True)
    period_labels = {p: p.strftime("%B %Y") for p in periods}
    choice = st.selectbox("Billing period", ["All periods"] + [period_labels[p] for p in periods])
    reason_codes = sorted(recon["discrepancy_reason"].unique())
    chosen_codes = st.multiselect("Reason code", reason_codes, default=reason_codes,
                                  format_func=lambda c: reason_meta(c)["label"])
    min_diff = st.number_input("Minimum difference ($)", min_value=0.0, value=0.0, step=0.5, format="%.2f")
    search = st.text_input("Search account", placeholder="Name or ID")
    render('<div class="sb-note">KPI cards reflect the selected billing period. '
           'Charts and the table also apply the reason, amount and search filters.</div>')

if choice == "All periods":
    period_mask, totals_view = recon["period_start"].notna(), totals
else:
    selected = next(p for p in periods if period_labels[p] == choice)
    period_mask, totals_view = recon["period_start"] == selected, totals[totals["period_start"] == selected]

scope = recon[period_mask]                                   # KPI scope (period only)
view = scope[scope["discrepancy_reason"].isin(chosen_codes) & (scope["discrepancy_amount"].abs() >= min_diff)]
if search.strip():
    needle = search.strip().lower()
    view = view[view["account_name"].str.lower().str.contains(needle, regex=False)
                | view["account_id"].str.lower().str.contains(needle, regex=False)]
view = view.sort_values("discrepancy_amount", ascending=False)

# ---- KPI maths ---------------------------------------------------------------- #
expected_total = float(totals_view["expected_total"].sum())
billed_total = float(totals_view["billed_total"].sum())
leakage = float(scope.loc[scope["discrepancy_amount"] > 0, "discrepancy_amount"].sum())
overbilled = float(-scope.loc[scope["discrepancy_amount"] < 0, "discrepancy_amount"].sum())
leak_rate = leakage / expected_total if expected_total else 0.0
coverage = billed_total / expected_total if expected_total else 1.0
flagged = len(scope)
flagged_share = flagged / n_accounts if n_accounts else 0.0
leak_tone, leak_label = leakage_tone(leak_rate, leakage)
period_text = "All periods" if choice == "All periods" else choice

# ---- Header ----------------------------------------------------------------------- #
render(f"""
<div class="ra-header">
  <div>
    <div class="ra-brand">
      <span class="ra-mark">{svg("mark")}</span>
      <span class="ra-brand-name">Revenue Assurance</span>
      <span class="ra-crumb">/ Leakage overview</span>
    </div>
    <h1 class="ra-title">Revenue Leakage Overview</h1>
    <div class="ra-sub">Usage-to-invoice reconciliation across the API gateway and billing systems.</div>
  </div>
  <div class="ra-meta">
    <span class="chip">{esc(period_text)}</span>
    <span class="chip"><i></i>Updated {datetime.now().strftime("%H:%M")}</span>
  </div>
</div>""")

# ---- Priority insight ---------------------------------------------------------- #
if leakage > 0:
    top = scope.sort_values("discrepancy_amount", ascending=False).iloc[0]
    render(f"""
    <div class="insight red">{svg("alert")}
      <div><b>Priority finding.</b> {esc(top["account_name"])} has {usd(float(top["discrepancy_amount"]))} of unbilled usage
      in {esc(top["period_start"].strftime("%b %Y"))} ({esc(reason_meta(top["discrepancy_reason"])["label"].lower())}).
      Total leakage this view: <b>{usd(leakage)}</b> across {int((scope["discrepancy_amount"] > 0).sum())} account(s).</div>
    </div>""")
else:
    render(f'<div class="insight green">{svg("check")}<div><b>All clear.</b> No under-billed usage detected for this period.</div></div>')

# ---- KPI row ------------------------------------------------------------------------ #
k1, k2, k3, k4 = st.columns(4)
with k1:
    render(kpi_card("Expected usage revenue", usd(expected_total), "chart", "Usage-based", "neutral",
                    f"{n_accounts} accounts monitored"))
with k2:
    render(kpi_card("Billed usage revenue", usd(billed_total), "doc", f"{coverage:.1%} coverage",
                    coverage_tone(coverage), "of expected usage invoiced"))
with k3:
    # Leakage is a LOSS: red value + red/amber badge. (st.metric would colour a "negative" delta green.)
    render(kpi_card("Total revenue leakage", usd(leakage), "down", f"{leak_label} \u00b7 {leak_rate:.1%}", leak_tone,
                    f"over-billed {usd(overbilled)}" if overbilled else "of expected revenue",
                    value_tone="red" if leakage > 0 else "", accent="accent-red" if leakage > 0 else "",
                    badge_icon="arrow" if leakage > 0 else "check"))
with k4:
    render(kpi_card("Flagged accounts", f"{flagged:,}", "alert", f"{flagged_share:.0%} of accounts",
                    "green" if flagged == 0 else "red" if flagged_share >= 0.10 else "amber", "above tolerance"))

# ---- Charts --------------------------------------------------------------------------- #
if view.empty:
    render('<div class="empty"><b>No discrepancies match these filters</b>Adjust the period, reason code or search.</div>')
    st.stop()

c1, c2 = st.columns([3, 2])
with c1.container(key="card_top_accounts"):
    render('<div class="card-title">Top accounts by revenue leakage</div>'
           '<div class="card-sub">Under-billed usage, coloured by reason code</div>')
    if (view["discrepancy_amount"] > 0).any():
        st.plotly_chart(top_accounts_chart(view), width="stretch", config={"displayModeBar": False})
    else:
        render('<div class="empty">No under-billed accounts in the current filter.</div>')
with c2.container(key="card_reasons"):
    render('<div class="card-title">Variance by reason code</div>'
           '<div class="card-sub">Share of absolute discrepancy value</div>')
    st.plotly_chart(reason_donut(view), width="stretch", config={"displayModeBar": False})

# ---- Table ---------------------------------------------------------------------------------- #
with st.container(key="card_table"):
    head, action = st.columns([4, 1])
    with head:
        render(f'<div class="card-title">Flagged discrepancies</div>'
               f'<div class="card-sub">{len(view):,} record(s), sorted by difference. Difference = expected - billed.</div>')
    with action:
        export = view[["account_name", "account_id", "period_start", "expected_amount", "billed_amount",
                       "discrepancy_amount", "discrepancy_reason"]]
        st.download_button("Export CSV", export.to_csv(index=False).encode("utf-8"),
                           file_name="revenue_assurance_discrepancies.csv", mime="text/csv", width="stretch")
    render(f'<div class="table-scroll">{build_table_html(view.head(200))}</div>')

render('<div class="footnote">Source: fact_reconciliation joined with dim_customer. '
       'Values refresh every 60 seconds.</div>')