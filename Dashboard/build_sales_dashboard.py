"""
APAN5310 - Group 5 - Checkpoint 5
Draft Sales & Demand dashboard (Fan Yang).

Reads the reporting layer created by sales_cp5.sql (mv_sales_daily) plus
the inventory and out-of-stock tables, and writes a self-contained HTML
draft of the executive dashboard. Each chart maps to one Metabase card in
the final build, using the same SQL.

USAGE
    python build_sales_dashboard.py --dsn "dbname=abc_foodmart"
"""

import argparse
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import psycopg2

OUT = Path(__file__).resolve().parent / "sales_dashboard_draft.html"

# Reference palette (dataviz skill, light mode)
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, INK2, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#8a8984", "#e9e8e4", "#fcfcfb"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"

SQL = {
    "kpi": """
        WITH y AS (
          SELECT EXTRACT(YEAR FROM sale_date)::int AS yr,
                 SUM(revenue) AS rev, SUM(promo_revenue) AS promo_rev,
                 SUM(units) AS units
          FROM mv_sales_daily GROUP BY 1)
        SELECT (SELECT rev FROM y WHERE yr = 2025)                         AS rev_2025,
               (SELECT rev FROM y WHERE yr = 2024)                         AS rev_2024,
               (SELECT promo_rev / rev FROM y WHERE yr = 2025)             AS promo_share,
               (SELECT units FROM y WHERE yr = 2025)                       AS units_2025""",
    "monthly": """
        SELECT EXTRACT(YEAR FROM sale_date)::int AS yr,
               EXTRACT(MONTH FROM sale_date)::int AS mo,
               SUM(revenue) AS rev
        FROM mv_sales_daily GROUP BY 1, 2 ORDER BY 1, 2""",
    "store": """
        SELECT st.store_name, SUM(m.revenue) / st.size_sqm AS rev_per_sqm,
               SUM(m.revenue) AS rev
        FROM mv_sales_daily m JOIN store st USING (store_id)
        WHERE m.sale_date >= DATE '2025-01-01'
        GROUP BY st.store_name, st.size_sqm ORDER BY rev_per_sqm""",
    "weekday": """
        WITH d AS (SELECT sale_date, SUM(revenue) AS rev FROM mv_sales_daily GROUP BY 1)
        SELECT EXTRACT(ISODOW FROM sale_date)::int AS dow, AVG(rev) AS avg_rev
        FROM d GROUP BY 1 ORDER BY 1""",
    "promo": """
        SELECT c.category_name,
               100 * (AVG(s.quantity) FILTER (WHERE s.is_promo)
                      / AVG(s.quantity) FILTER (WHERE NOT s.is_promo) - 1) AS unit_lift,
               100 * (AVG(s.revenue)  FILTER (WHERE s.is_promo)
                      / AVG(s.revenue)  FILTER (WHERE NOT s.is_promo) - 1) AS rev_lift
        FROM sales_with_revenue s JOIN category c USING (category_id)
        GROUP BY c.category_name ORDER BY rev_lift""",
    "sellout": """
        SELECT p.product_name, COUNT(*) AS zero_days
        FROM inventory_snapshot i JOIN product p USING (product_id)
        WHERE i.on_hand_system = 0 AND i.snapshot_date >= DATE '2025-01-01'
        GROUP BY p.product_name ORDER BY zero_days DESC LIMIT 8""",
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
            x=months, y=d.rev / 1e3, name=str(yr), mode="lines+markers",
            line=dict(color=color, width=2), marker=dict(size=8, line=dict(color=SURFACE, width=2)),
            hovertemplate=f"{yr} %{{x}}: $%{{y:,.0f}}k<extra></extra>"))
    base_layout(fig, "Monthly revenue, 2024 vs 2025",
                "All stores, $ thousands. Summer peak each year.", 310)
    fig.update_layout(hovermode="x unified", showlegend=True,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"))
    fig.update_yaxes(ticksuffix="k", tickprefix="$")
    return fig


def chart_store(df):
    fig = go.Figure(go.Bar(
        x=df.rev_per_sqm, y=df.store_name, orientation="h", marker=dict(color=BLUE),
        text=[f"${v:,.0f}" for v in df.rev_per_sqm], textposition="outside",
        textfont=dict(color=INK2), customdata=df.rev / 1e6,
        hovertemplate="%{y}<br>$%{x:,.0f} per m²<br>$%{customdata:.2f}M total<extra></extra>"))
    base_layout(fig, "Revenue per m² by store, 2025",
                "Size-adjusted, so large and small stores compare fairly.")
    fig.update_xaxes(tickprefix="$", range=[0, df.rev_per_sqm.max() * 1.18])
    return fig


def chart_weekday(df):
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    low = df.avg_rev.min()
    fig = go.Figure(go.Bar(
        x=days, y=df.avg_rev / 1e3, marker=dict(color=BLUE),
        text=[f"+{(v / low - 1) * 100:.0f}%" if v > low else "base" for v in df.avg_rev],
        textposition="outside", textfont=dict(color=INK2),
        hovertemplate="%{x}: $%{y:,.1f}k average per day<extra></extra>"))
    base_layout(fig, "Average daily revenue by weekday",
                "All stores, 2024 to 2025. Label = change vs the slowest day.")
    fig.update_yaxes(ticksuffix="k", tickprefix="$", range=[0, df.avg_rev.max() / 1e3 * 1.15])
    return fig


def chart_promo(df):
    fig = go.Figure()
    fig.add_trace(go.Bar(x=df.unit_lift, y=df.category_name, orientation="h", name="Units",
                         marker=dict(color=BLUE),
                         hovertemplate="%{y}: units +%{x:.0f}%<extra></extra>"))
    fig.add_trace(go.Bar(x=df.rev_lift, y=df.category_name, orientation="h", name="Revenue",
                         marker=dict(color=ORANGE),
                         hovertemplate="%{y}: revenue +%{x:.0f}%<extra></extra>"))
    base_layout(fig, "Promotion lift by category",
                "Average per store-day, promo vs regular days (all promos are 20% off).", 340)
    # Horizontal grouped bars draw the last trace on top, so list it first.
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.1, showlegend=True,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom",
                                  traceorder="reversed"))
    fig.update_xaxes(ticksuffix="%")
    return fig


def chart_sellout(df):
    df = df.sort_values("zero_days")
    fig = go.Figure(go.Bar(
        x=df.zero_days, y=df.product_name, orientation="h", marker=dict(color=BLUE),
        text=df.zero_days, textposition="outside", textfont=dict(color=INK2),
        hovertemplate="%{y}: %{x} store-days with zero stock<extra></extra>"))
    base_layout(fig, "Products that sell out most, 2025",
                "Store-days with zero stock on hand (8 stores × 365 days).", 340)
    fig.update_xaxes(range=[0, df.zero_days.max() * 1.15])
    return fig


def tile(label, value, note):
    return (f"<div class='tile'><div class='tl'>{label}</div><div class='tv'>{value}</div>"
            f"<div class='tn'>{note}</div></div>")


def build(data) -> str:
    k = data["kpi"].iloc[0]
    growth = (k.rev_2025 / k.rev_2024 - 1) * 100
    store = data["store"].sort_values("rev_per_sqm", ascending=False)
    wk = data["weekday"]
    tiles = "".join([
        tile("Revenue 2025", f"${k.rev_2025 / 1e6:.1f}M", f"{growth:+.1f}% vs 2024"),
        tile("Promotion share of revenue", f"{k.promo_share * 100:.1f}%", "2025, all stores"),
        tile("Best store per m²", store.store_name.iloc[0],
             f"${store.rev_per_sqm.iloc[0]:,.0f} per m² in 2025"),
        tile("Busiest day", "Saturday",
             f"{(wk.avg_rev.max() / wk.avg_rev.min() - 1) * 100:.0f}% above Monday"),
    ])
    figs = [chart_monthly(data["monthly"]), chart_store(data["store"]),
            chart_weekday(data["weekday"]), chart_promo(data["promo"]),
            chart_sellout(data["sellout"])]
    cfg = {"displayModeBar": False, "responsive": True}
    html = [f.to_html(full_html=False, include_plotlyjs=("inline" if i == 0 else False), config=cfg)
            for i, f in enumerate(figs)]

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sales Dashboard Draft</title>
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
  <div><h1>ABC Foodmart · Sales &amp; Demand</h1>
  <div class="sub">Executive dashboard, draft for Checkpoint 5 · data through 31 Dec 2025</div></div>
  <div class="filters">
    <span class="chip">Date range: <b>2024 to 2025</b></span>
    <span class="chip">Store: <b>All 8</b></span>
    <span class="chip">Category: <b>All</b></span>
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
<footer>Source: mv_sales_daily (refreshed after each ETL load), sales_with_revenue,
inventory_snapshot. Filters are shown as they will appear in Metabase; in this draft they are fixed.</footer>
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
