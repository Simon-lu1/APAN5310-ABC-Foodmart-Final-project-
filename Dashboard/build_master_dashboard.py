"""
APAN5310 - Group 5 - Checkpoint 5
Draft Store & Master Data dashboard (Qingchuan Lu).

Reads the reporting layer created by master_data_cp5.sql
(mv_shelf_productivity, v_store_directory, v_product_catalog) and writes a
self-contained HTML draft of the executive dashboard. Each chart maps to
one Metabase card in the final build, using the same SQL. Layout, colours
and tiles match the sales dashboard (build_sales_dashboard.py).

USAGE
    python build_master_dashboard.py --dsn "dbname=abc_foodmart"
"""

import argparse
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import psycopg2

OUT = Path(__file__).resolve().parent / "master_dashboard_draft.html"

# Same palette and font as the sales dashboard
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, INK2, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#8a8984", "#e9e8e4", "#fcfcfb"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"
YEAR = 2025

SQL = {
    "kpi": f"""
        SELECT (SELECT COUNT(*) FROM v_store_directory)                       AS stores,
               (SELECT COUNT(*) FROM v_product_catalog)                       AS products,
               (SELECT COUNT(DISTINCT supplier_id) FROM v_product_catalog)    AS suppliers,
               (SELECT COUNT(DISTINCT category_name) FROM v_product_catalog)  AS categories,
               (SELECT SUM(revenue) / SUM(shelf_volume_l)
                  FROM mv_shelf_productivity WHERE yr = {YEAR})               AS rev_per_l,
               (SELECT SUM(revenue) / SUM(shelf_volume_l)
                  FROM mv_shelf_productivity WHERE yr = {YEAR - 1})           AS rev_per_l_prev""",
    "category": f"""
        SELECT c.category_name,
               100 * SUM(m.shelf_volume_l) / SUM(SUM(m.shelf_volume_l)) OVER () AS shelf_pct,
               100 * SUM(m.revenue) / SUM(SUM(m.revenue)) OVER ()               AS rev_pct,
               SUM(m.revenue) / SUM(m.shelf_volume_l)                           AS rev_per_l
        FROM mv_shelf_productivity m
        JOIN (SELECT DISTINCT product_id, category_name FROM v_product_catalog) c USING (product_id)
        WHERE m.yr = {YEAR}
        GROUP BY c.category_name""",
    "store": f"""
        SELECT d.store_name, SUM(m.revenue) / d.shelf_volume_l AS rev_per_l,
               SUM(m.revenue) AS rev, d.shelf_volume_l
        FROM mv_shelf_productivity m JOIN v_store_directory d USING (store_id)
        WHERE m.yr = {YEAR}
        GROUP BY d.store_name, d.shelf_volume_l ORDER BY rev_per_l""",
    "supplier": f"""
        SELECT c.supplier_name, COUNT(DISTINCT m.product_id) AS products,
               100 * SUM(m.revenue) / SUM(SUM(m.revenue)) OVER () AS rev_pct
        FROM mv_shelf_productivity m
        JOIN v_product_catalog c USING (product_id)
        WHERE m.yr = {YEAR}
        GROUP BY c.supplier_name ORDER BY rev_pct""",
    "product": f"""
        SELECT c.product_name, c.category_name,
               SUM(m.revenue) / SUM(m.shelf_volume_l) AS rev_per_l,
               SUM(m.shelf_volume_l) AS shelf_l
        FROM mv_shelf_productivity m JOIN v_product_catalog c USING (product_id)
        WHERE m.yr = {YEAR}
        GROUP BY c.product_name, c.category_name
        ORDER BY rev_per_l LIMIT 8""",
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


def chart_category(df):
    # biggest "too much shelf for its sales" gap at the top
    df = df.assign(gap=df.shelf_pct - df.rev_pct).sort_values("gap")
    fig = go.Figure()
    fig.add_trace(go.Bar(x=df.rev_pct, y=df.category_name, orientation="h", name="Revenue share",
                         marker=dict(color=BLUE), customdata=df.rev_per_l,
                         hovertemplate="%{y}: %{x:.1f}% of revenue<br>"
                                       "$%{customdata:,.0f} per litre of shelf<extra></extra>"))
    fig.add_trace(go.Bar(x=df.shelf_pct, y=df.category_name, orientation="h", name="Shelf share",
                         marker=dict(color=ORANGE),
                         hovertemplate="%{y}: %{x:.1f}% of shelf space<extra></extra>"))
    base_layout(fig, f"Shelf space vs revenue by category, {YEAR}",
                "Share of all shelf volume and of all revenue, 8 stores. "
                "Orange longer than blue = more shelf than sales.", 380)
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.1, showlegend=True,
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom",
                                  traceorder="reversed"))
    fig.update_xaxes(ticksuffix="%")
    return fig


def chart_store(df):
    fig = go.Figure(go.Bar(
        x=df.rev_per_l, y=df.store_name, orientation="h", marker=dict(color=BLUE),
        text=[f"${v:,.0f}" for v in df.rev_per_l], textposition="outside",
        textfont=dict(color=INK2), customdata=df.shelf_volume_l,
        hovertemplate="%{y}<br>$%{x:,.1f} per litre of shelf<br>"
                      "%{customdata:,.0f} litres of shelf<extra></extra>"))
    base_layout(fig, f"Revenue per litre of shelf by store, {YEAR}",
                "How hard each store's shelf space works.")
    fig.update_xaxes(tickprefix="$", range=[0, df.rev_per_l.max() * 1.18])
    return fig


def chart_supplier(df):
    fig = go.Figure(go.Bar(
        x=df.rev_pct, y=df.supplier_name, orientation="h", marker=dict(color=BLUE),
        text=[f"{v:.1f}%" for v in df.rev_pct], textposition="outside",
        textfont=dict(color=INK2), customdata=df.products,
        hovertemplate="%{y}<br>%{x:.1f}% of revenue<br>%{customdata} products<extra></extra>"))
    base_layout(fig, f"Share of revenue by supplier, {YEAR}",
                "How much of the business depends on each supplier.", 380)
    fig.update_xaxes(ticksuffix="%", range=[0, df.rev_pct.max() * 1.2])
    return fig


def chart_product(df):
    df = df.sort_values("rev_per_l", ascending=False)
    labels = [f"{n} ({c})" for n, c in zip(df.product_name, df.category_name)]
    fig = go.Figure(go.Bar(
        x=df.rev_per_l, y=labels, orientation="h", marker=dict(color=BLUE),
        text=[f"${v:,.0f}" for v in df.rev_per_l], textposition="outside",
        textfont=dict(color=INK2), customdata=df.shelf_l,
        hovertemplate="%{y}<br>$%{x:,.1f} per litre<br>%{customdata:,.0f} litres "
                      "across 8 stores<extra></extra>"))
    base_layout(fig, f"Products earning least per litre of shelf, {YEAR}",
                "Candidates for less shelf space. All stores combined.", 380)
    fig.update_xaxes(tickprefix="$", range=[0, df.rev_per_l.max() * 1.2])
    return fig


def tile(label, value, note):
    return (f"<div class='tile'><div class='tl'>{label}</div><div class='tv'>{value}</div>"
            f"<div class='tn'>{note}</div></div>")


def build(data) -> str:
    k = data["kpi"].iloc[0]
    cat = data["category"].assign(gap=lambda d: d.shelf_pct - d.rev_pct)
    over = cat.sort_values("gap", ascending=False).iloc[0]
    sup = data["supplier"].sort_values("rev_pct", ascending=False)
    change = (k.rev_per_l / k.rev_per_l_prev - 1) * 100
    tiles = "".join([
        tile("Product range", f"{int(k.products)} products",
             f"{int(k.stores)} stores · {int(k.suppliers)} suppliers · "
             f"{int(k.categories)} categories"),
        tile(f"Revenue per litre of shelf, {YEAR}", f"${k.rev_per_l:,.0f}",
             f"{change:+.1f}% vs {YEAR - 1}, all stores"),
        tile("Most over-spaced category", over.category_name.capitalize(),
             f"{over.shelf_pct:.0f}% of shelf, {over.rev_pct:.0f}% of revenue"),
        tile("Largest supplier", sup.supplier_name.iloc[0],
             f"{sup.rev_pct.iloc[0]:.1f}% of revenue; top 3 = {sup.rev_pct.head(3).sum():.1f}%"),
    ])
    figs = [chart_category(data["category"]), chart_store(data["store"]),
            chart_supplier(data["supplier"]), chart_product(data["product"])]
    cfg = {"displayModeBar": False, "responsive": True}
    html = [f.to_html(full_html=False, include_plotlyjs=("inline" if i == 0 else False), config=cfg)
            for i, f in enumerate(figs)]

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Store &amp; Master Data Dashboard Draft</title>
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
  <div><h1>ABC Foodmart · Store &amp; Master Data</h1>
  <div class="sub">Executive dashboard, draft for Checkpoint 5 · data through 31 Dec 2025</div></div>
  <div class="filters">
    <span class="chip">Year: <b>{YEAR}</b></span>
    <span class="chip">Store: <b>All 8</b></span>
    <span class="chip">Category: <b>All</b></span>
  </div>
</header>
<section class="tiles">{tiles}</section>
<section class="grid">
  <div class="card wide">{html[0]}</div>
  <div class="card">{html[1]}</div>
  <div class="card">{html[2]}</div>
  <div class="card wide">{html[3]}</div>
</section>
<footer>Source: mv_shelf_productivity (refreshed after each ETL load), v_store_directory,
v_product_catalog. Filters are shown as they will appear in Metabase; in this draft they are fixed.</footer>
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
