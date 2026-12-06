"""
APAN5310 - Group 5 - Checkpoint 5
Draft Delivery & Stockout dashboard (Ce Zhang).

Reads the reporting layer created by delivery_cp5.sql (mv_delivery_daily
and mv_stockout_restock) and writes a self-contained HTML draft of the
executive dashboard. Each chart maps to one Metabase card in the final
build, using the same SQL.

USAGE
    python build_delivery_dashboard.py --dsn "dbname=abc_foodmart"
"""

import argparse
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import psycopg2

OUT = Path(__file__).resolve().parent / "delivery_dashboard_draft.html"

# Reference palette (dataviz skill, light mode), same as the sales draft
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, INK2, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#8a8984", "#e9e8e4", "#fcfcfb"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"

CAUSE_LABEL = {
    "in_transit": "Order placed earlier, still on its way",
    "ordered_same_day": "Order placed the same day",
    "no_open_order": "Nothing on order",
    "received_not_entered": "Delivered, not yet entered in system",
}

SQL = {
    "kpi": """
        WITH y AS (
          SELECT EXTRACT(YEAR FROM delivery_date)::int AS yr,
                 SUM(orders) AS orders, SUM(lines) AS lines,
                 SUM(late_entry_lines) AS late, SUM(lines_later_than_stated) AS lead_late
          FROM mv_delivery_daily GROUP BY 1)
        SELECT (SELECT orders    FROM y WHERE yr = 2025) AS orders_2025,
               (SELECT orders    FROM y WHERE yr = 2024) AS orders_2024,
               (SELECT lines     FROM y WHERE yr = 2025) AS lines_2025,
               (SELECT late      FROM y WHERE yr = 2025) AS late_2025,
               (SELECT lead_late FROM y WHERE yr = 2025) AS lead_late_2025,
               (SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY hours_to_restock)
                FROM mv_stockout_restock
                WHERE report_date >= DATE '2025-01-01'
                  AND stockout_cause <> 'received_not_entered')  AS median_wait_h,
               (SELECT COUNT(*) FROM mv_stockout_restock
                WHERE report_date >= DATE '2025-01-01')          AS reports_2025""",
    "monthly": """
        SELECT EXTRACT(YEAR FROM delivery_date)::int AS yr,
               EXTRACT(MONTH FROM delivery_date)::int AS mo,
               SUM(lines) AS lines
        FROM mv_delivery_daily GROUP BY 1, 2 ORDER BY 1, 2""",
    "late_store": """
        SELECT st.store_name, 100.0 * SUM(m.late_entry_lines) / SUM(m.lines) AS pct_late,
               SUM(m.late_entry_lines) AS late, SUM(m.lines) AS lines
        FROM mv_delivery_daily m JOIN store st USING (store_id)
        WHERE m.delivery_date >= DATE '2025-01-01'
        GROUP BY st.store_name ORDER BY pct_late""",
    "supplier": """
        SELECT su.supplier_name, su.lead_time_days,
               SUM(m.orders) / (365 / 7.0) AS orders_per_week,
               100.0 * SUM(m.lines_later_than_stated) / SUM(m.lines) AS pct_late
        FROM mv_delivery_daily m JOIN supplier su USING (supplier_id)
        WHERE m.delivery_date >= DATE '2025-01-01'
        GROUP BY su.supplier_name, su.lead_time_days ORDER BY orders_per_week""",
    "cause": """
        SELECT stockout_cause, COUNT(*) AS reports
        FROM mv_stockout_restock
        WHERE report_date >= DATE '2025-01-01'
        GROUP BY stockout_cause ORDER BY reports""",
    "wait": """
        SELECT su.supplier_name, su.lead_time_days,
               PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY s.hours_to_restock) AS median_wait_h,
               COUNT(*) AS reports
        FROM mv_stockout_restock s JOIN supplier su USING (supplier_id)
        WHERE s.report_date >= DATE '2025-01-01'
          AND s.stockout_cause <> 'received_not_entered'
          AND s.hours_to_restock IS NOT NULL
        GROUP BY su.supplier_name, su.lead_time_days
        HAVING COUNT(*) >= 10
        ORDER BY median_wait_h""",
}


def fetch(conn):
    return {k: pd.read_sql(q, conn) for k, q in SQL.items()}


def base_layout(fig, title, subtitle, height=300):
    fig.update_layout(
        title=dict(text=f"<b>{title}</b><br><span style='font-size:12px;color:{INK2}'>"
                        f"{subtitle}</span>", x=0, xanchor="left", font=dict(size=15, color=INK)),
        font=dict(family=FONT, size=12, color=INK2),
        paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
        margin=dict(l=8, r=16, t=64, b=8), height=height,
        hoverlabel=dict(bgcolor="white", font=dict(family=FONT, color=INK)),
        showlegend=False,
    )
    fig.update_xaxes(gridcolor=GRID, zeroline=False, linecolor=GRID, tickcolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=GRID, tickcolor=GRID)
    return fig


def chart_monthly(df):
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    fig = go.Figure()
    for yr, color in ((2024, ORANGE), (2025, BLUE)):
        d = df[df.yr == yr]
        fig.add_trace(go.Scatter(
            x=months, y=d.lines, name=str(yr), mode="lines+markers",
            line=dict(color=color, width=2), marker=dict(size=8, line=dict(color=SURFACE, width=2)),
            hovertemplate=f"{yr} %{{x}}: %{{y:,.0f}} lines<extra></extra>"))
    base_layout(fig, "Delivery lines received per month, 2024 vs 2025",
                "All stores (one line = one product on an order). Orders stay near 2,600 a month; "
                "summer orders carry more products.", 310)
    fig.update_layout(hovermode="x unified", showlegend=True,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"))
    fig.update_yaxes(tickformat=",")
    return fig


def chart_late_store(df):
    fig = go.Figure(go.Bar(
        x=df.pct_late, y=df.store_name, orientation="h", marker=dict(color=BLUE),
        text=[f"{v:.1f}%" for v in df.pct_late], textposition="outside",
        textfont=dict(color=INK2), customdata=df[["late", "lines"]],
        hovertemplate="%{y}<br>%{x:.2f}% entered late<br>"
                      "%{customdata[0]:,} of %{customdata[1]:,} lines<extra></extra>"))
    base_layout(fig, "Receipts entered more than 24 h late, 2025",
                "Share of delivery lines. Until entered, the system shows too little stock.")
    fig.update_xaxes(ticksuffix="%", range=[0, df.pct_late.max() * 1.2])
    return fig


def chart_supplier(df):
    labels = [f"{n} ({d} d)" for n, d in zip(df.supplier_name, df.lead_time_days)]
    fig = go.Figure(go.Bar(
        x=df.orders_per_week, y=labels, orientation="h", marker=dict(color=BLUE),
        text=[f"{v:.0f}" for v in df.orders_per_week], textposition="outside",
        textfont=dict(color=INK2), customdata=df.pct_late,
        hovertemplate="%{y}<br>%{x:.1f} orders per week<br>"
                      "%{customdata:.1f}% of lines later than stated<extra></extra>"))
    base_layout(fig, "Orders per week by supplier, 2025",
                "Stated lead time in brackets. Every 2025 delivery arrived on time.", 340)
    fig.update_xaxes(range=[0, df.orders_per_week.max() * 1.15])
    return fig


def chart_cause(df):
    total = df.reports.sum()
    fig = go.Figure(go.Bar(
        x=df.reports, y=[CAUSE_LABEL[c] for c in df.stockout_cause], orientation="h",
        marker=dict(color=BLUE),
        text=[f"{v}  ({v / total * 100:.0f}%)" for v in df.reports], textposition="outside",
        textfont=dict(color=INK2),
        hovertemplate="%{y}: %{x} reports<extra></extra>"))
    base_layout(fig, "Why the shelf was empty, 2025",
                f"Customer out-of-stock reports ({total:,}), by what was on order at the time.", 340)
    fig.update_xaxes(range=[0, df.reports.max() * 1.3])
    return fig


def chart_wait(df):
    fig = go.Figure()
    # Horizontal grouped bars draw the last trace on top, so the median
    # wait (the measure) is added last and the lead time first.
    fig.add_trace(go.Bar(x=df.lead_time_days * 24, y=df.supplier_name, orientation="h",
                         name="Stated lead time", marker=dict(color=ORANGE),
                         hovertemplate="%{y}: stated lead time %{x:.0f} h<extra></extra>"))
    fig.add_trace(go.Bar(x=df.median_wait_h, y=df.supplier_name, orientation="h", name="Median wait",
                         marker=dict(color=BLUE), customdata=df.reports,
                         hovertemplate="%{y}: median wait %{x:.0f} h"
                                       "<br>%{customdata} reports<extra></extra>"))
    base_layout(fig, "Wait from stockout report to next delivery, 2025",
                "Median hours, suppliers with 10+ reports.", 340)
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.1, showlegend=True,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom",
                                  traceorder="reversed"))
    fig.update_xaxes(ticksuffix=" h")
    return fig


def tile(label, value, note):
    return (f"<div class='tile'><div class='tl'>{label}</div><div class='tv'>{value}</div>"
            f"<div class='tn'>{note}</div></div>")


def build(data) -> str:
    k = data["kpi"].iloc[0]
    growth = (k.orders_2025 / k.orders_2024 - 1) * 100
    on_time = 100 * (1 - k.lead_late_2025 / k.lines_2025)
    tiles = "".join([
        tile("Orders received 2025", f"{k.orders_2025:,.0f}",
             f"{growth:+.1f}% vs 2024 · {k.lines_2025:,.0f} lines"),
        tile("Deliveries on stated lead time", f"{on_time:.0f}%", "2025, all 12 suppliers"),
        tile("Receipts entered > 24 h late", f"{k.late_2025 / k.lines_2025 * 100:.1f}%",
             f"{k.late_2025:,.0f} lines in 2025"),
        tile("Median wait after a stockout", f"{k.median_wait_h:.0f} h",
             f"until next delivery · {k.reports_2025:,.0f} reports in 2025"),
    ])
    figs = [chart_monthly(data["monthly"]), chart_late_store(data["late_store"]),
            chart_supplier(data["supplier"]), chart_cause(data["cause"]),
            chart_wait(data["wait"])]
    cfg = {"displayModeBar": False, "responsive": True}
    html = [f.to_html(full_html=False, include_plotlyjs=("inline" if i == 0 else False), config=cfg)
            for i, f in enumerate(figs)]

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Delivery &amp; Stockout Dashboard Draft</title>
<style>
  :root {{ --surface:{SURFACE}; --page:#f3f2ef; --ink:{INK}; --ink2:{INK2}; --muted:{MUTED};
          --rule:#e2e1dc; --accent:{BLUE}; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--page); color:var(--ink); font-family:{FONT}; }}
  .wrap {{ max-width:1280px; margin:0 auto; padding:20px 16px 28px; }}
  header {{ display:flex; justify-content:space-between; align-items:flex-end; gap:16px;
           flex-wrap:wrap; margin-bottom:14px; }}
  h1 {{ font-size:20px; margin:0 0 2px; }}
  .sub {{ color:var(--ink2); font-size:13px; }}
  .filters {{ display:flex; gap:8px; flex-wrap:wrap; }}
  .chip {{ border:1px solid var(--rule); background:var(--surface); border-radius:6px;
          padding:6px 10px; font-size:12px; color:var(--ink2); }}
  .chip b {{ color:var(--ink); font-weight:600; }}
  .tiles {{ display:grid; grid-template-columns:repeat(4, 1fr); gap:12px; margin-bottom:12px; }}
  .tile, .card {{ background:var(--surface); border:1px solid var(--rule); border-radius:8px; }}
  .tile {{ padding:12px 14px; }}
  .tl {{ font-size:12px; color:var(--ink2); }}
  .tv {{ font-size:26px; font-weight:700; margin:4px 0 2px; }}
  .tn {{ font-size:12px; color:var(--muted); }}
  .grid {{ display:grid; grid-template-columns:repeat(2, 1fr); gap:12px; }}
  .card {{ padding:10px 12px 6px; min-width:0; }}
  .wide {{ grid-column:1 / -1; }}
  footer {{ margin-top:12px; color:var(--muted); font-size:11px; }}
  @media (max-width: 820px) {{ .tiles {{ grid-template-columns:repeat(2, 1fr); }}
                               .grid {{ grid-template-columns:1fr; }} }}
</style></head>
<body><div class="wrap">
<header>
  <div><h1>ABC Foodmart · Delivery &amp; Stockout</h1>
  <div class="sub">Executive dashboard, draft for Checkpoint 5 · data through 31 Dec 2025</div></div>
  <div class="filters">
    <span class="chip">Date range: <b>2024 to 2025</b></span>
    <span class="chip">Store: <b>All 8</b></span>
    <span class="chip">Supplier: <b>All 12</b></span>
  </div>
</header>
<section class="tiles">{tiles}</section>
<section class="grid">
  <div class="card wide">{html[0]}</div>
  <div class="card">{html[1]}</div>
  <div class="card">{html[2]}</div>
  <div class="card">{html[3]}</div>
  <div class="card">{html[4]}</div>
</section>
<footer>Source: mv_delivery_daily and mv_stockout_restock (refreshed after each ETL load).
Filters are shown as they will appear in Metabase; in this draft they are fixed.</footer>
</div></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default="dbname=abc_foodmart")
    args = ap.parse_args()
    with psycopg2.connect(args.dsn) as conn:
        data = fetch(conn)
    OUT.write_text(build(data), encoding="utf-8")
    print(f"wrote {OUT}")
    for k, v in data.items():
        print(f"--- {k}\n{v.to_string(index=False)}")


if __name__ == "__main__":
    main()
