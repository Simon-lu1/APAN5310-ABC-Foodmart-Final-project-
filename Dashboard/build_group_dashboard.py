"""
APAN5310 - Group 5 - Checkpoint 5
Combined draft executive dashboard: one page, one tab per part.

    Store & Master Data   Qingchuan Lu   build_master_dashboard.py
    Sales & Demand        Fan Yang       build_sales_dashboard.py
    Delivery & Stockout   Ce Zhang       build_delivery_dashboard.py
    Inventory & Stock     Kaiwen Yao     build_inventory_dashboard.py

Each part's script keeps its own SQL and chart functions; this file puts
them on one page in the same style. It connects as the Metabase account
would (SET ROLE dashboard_read), so a card that the dashboard account
cannot read fails here, before it fails in Metabase.

Changes from the separate drafts
  - Sales: the promotion card reads v_dash_promo_lift, and the sell-out
    card is shown once, on the Inventory tab (it was on both pages).
  - Inventory: cards rebuilt to read the database (they read CSV files).

USAGE
    python build_group_dashboard.py --dsn "dbname=abc_foodmart"
    python build_group_dashboard.py --only inventory
"""

import argparse
import warnings
from pathlib import Path

import pandas as pd
import psycopg2

import build_delivery_dashboard as dlv
import build_inventory_dashboard as inv
import build_master_dashboard as mst
import build_sales_dashboard as sls
from build_sales_dashboard import BLUE, FONT, INK, INK2, MUTED, SURFACE

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")
OUT = Path(__file__).resolve().parent / "group5_dashboard_draft.html"


def tile(label, value, note):
    return (f"<div class='tile'><div class='tl'>{label}</div><div class='tv'>{value}</div>"
            f"<div class='tn'>{note}</div></div>")


# --------------------------------------------------------------------- tabs
def tab_master(d):
    k = d["kpi"].iloc[0]
    cat = d["category"].assign(gap=lambda x: x.shelf_pct - x.rev_pct)
    over = cat.sort_values("gap", ascending=False).iloc[0]
    sup = d["supplier"].sort_values("rev_pct", ascending=False)
    yr = mst.YEAR
    tiles = [
        tile("Product range", f"{int(k.products)} products",
             f"{int(k.stores)} stores · {int(k.suppliers)} suppliers · {int(k.categories)} categories"),
        tile(f"Revenue per litre of shelf, {yr}", f"${k.rev_per_l:,.0f}",
             f"{(k.rev_per_l / k.rev_per_l_prev - 1) * 100:+.1f}% vs {yr - 1}, all stores"),
        tile("Most over-spaced category", over.category_name.capitalize(),
             f"{over.shelf_pct:.0f}% of shelf, {over.rev_pct:.0f}% of revenue"),
        tile("Largest supplier", sup.supplier_name.iloc[0],
             f"{sup.rev_pct.iloc[0]:.1f}% of revenue; top 3 = {sup.rev_pct.head(3).sum():.1f}%"),
    ]
    charts = [(mst.chart_category(d["category"]), True), (mst.chart_store(d["store"]), False),
              (mst.chart_supplier(d["supplier"]), False), (mst.chart_product(d["product"]), True)]
    return tiles, charts


def tab_sales(d):
    k = d["kpi"].iloc[0]
    store = d["store"].sort_values("rev_per_sqm", ascending=False)
    wk = d["weekday"]
    days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    busiest, slowest = wk.loc[wk.avg_rev.idxmax()], wk.loc[wk.avg_rev.idxmin()]
    tiles = [
        tile("Revenue 2025", f"${k.rev_2025 / 1e6:.1f}M",
             f"{(k.rev_2025 / k.rev_2024 - 1) * 100:+.1f}% vs 2024"),
        tile("Promotion share of revenue", f"{k.promo_share * 100:.1f}%", "2025, all stores"),
        tile("Best store per m²", store.store_name.iloc[0],
             f"${store.rev_per_sqm.iloc[0]:,.0f} per m² in 2025"),
        tile("Busiest day", days[int(busiest.dow) - 1],
             f"{(busiest.avg_rev / slowest.avg_rev - 1) * 100:.0f}% above {days[int(slowest.dow) - 1]}"),
    ]
    charts = [(sls.chart_monthly(d["monthly"]), True), (sls.chart_store(d["store"]), False),
              (sls.chart_weekday(d["weekday"]), False), (sls.chart_promo(d["promo"]), True)]
    return tiles, charts


def tab_delivery(d):
    k = d["kpi"].iloc[0]
    tiles = [
        tile("Orders received 2025", f"{k.orders_2025:,.0f}",
             f"{(k.orders_2025 / k.orders_2024 - 1) * 100:+.1f}% vs 2024 · {k.lines_2025:,.0f} lines"),
        tile("Deliveries on stated lead time", f"{100 * (1 - k.lead_late_2025 / k.lines_2025):.0f}%",
             "2025, all 12 suppliers"),
        tile("Receipts entered > 24 h late", f"{k.late_2025 / k.lines_2025 * 100:.1f}%",
             f"{k.late_2025:,.0f} lines in 2025"),
        tile("Median wait after a stockout", f"{k.median_wait_h:.0f} h",
             f"until next delivery · {k.reports_2025:,.0f} reports in 2025"),
    ]
    charts = [(dlv.chart_monthly(d["monthly"]), True), (dlv.chart_late_store(d["late_store"]), False),
              (dlv.chart_supplier(d["supplier"]), False), (dlv.chart_cause(d["cause"]), False),
              (dlv.chart_wait(d["wait"]), False)]
    return tiles, charts


def tab_inventory(d):
    return inv.tiles(d, tile), inv.charts(d)


SALES_SQL = {k: v for k, v in sls.SQL.items() if k != "sellout"}
SALES_SQL["promo"] = "SELECT * FROM v_dash_promo_lift ORDER BY rev_lift"

TABS = [  # key, label, owner, SQL, builder, filter chips, source line
    ("master", "Store & Master Data", "Qingchuan Lu", mst.SQL, tab_master,
     [("Year", "2025"), ("Store", "All 8"), ("Category", "All")],
     "mv_shelf_productivity, v_store_directory, v_product_catalog"),
    ("sales", "Sales & Demand", "Fan Yang", SALES_SQL, tab_sales,
     [("Date range", "2024 to 2025"), ("Store", "All 8"), ("Category", "All")],
     "mv_sales_daily, v_dash_promo_lift"),
    ("delivery", "Delivery & Stockout", "Ce Zhang", dlv.SQL, tab_delivery,
     [("Date range", "2024 to 2025"), ("Store", "All 8"), ("Supplier", "All 12")],
     "mv_delivery_daily, mv_stockout_restock"),
    ("inventory", "Inventory & Stock", "Kaiwen Yao", inv.SQL, tab_inventory,
     [("Snapshot date", "31 Dec 2025"), ("Store", "All 8"), ("Category", "All")],
     "v_inventory_status, mv_inventory_daily, v_dash_zero_stock_days, v_dash_turnover, "
     "v_dash_audit_by_store"),
]


# --------------------------------------------------------------------- page
def fetch(conn, sql):
    return {k: pd.read_sql(q, conn) for k, q in sql.items()}


def build(results) -> str:
    cfg = {"displayModeBar": False, "responsive": True}
    first = True
    buttons, sections = [], []
    for i, (key, label, owner, _, _, chips, source) in enumerate(t for t in TABS if t[0] in results):
        tiles, charts = results[key]
        cards = []
        for fig, wide in charts:
            html = fig.to_html(full_html=False, include_plotlyjs=("inline" if first else False),
                               config=cfg)
            first = False
            cards.append(f"<div class='card{' wide' if wide else ''}'>{html}</div>")
        chip_html = "".join(f"<span class='chip'>{a}: <b>{b}</b></span>" for a, b in chips)
        active = " active" if i == 0 else ""
        buttons.append(f"<button class='tab{active}' data-tab='{key}'>{label}</button>")
        sections.append(f"""
<section class="page{active}" id="{key}">
  <div class="pagehead">
    <div><h2>{label}</h2><div class="sub">Part owner: {owner}</div></div>
    <div class="filters">{chip_html}</div>
  </div>
  <div class="tiles">{''.join(tiles)}</div>
  <div class="grid">{''.join(cards)}</div>
  <footer>Source: {source} (refreshed after each ETL load). Read through the dashboard_read
  account. Filters are shown as they will appear in Metabase; in this draft they are fixed.</footer>
</section>""")

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ABC Foodmart Executive Dashboard Draft</title>
<style>
  :root {{ --surface:{SURFACE}; --page:#f3f2ef; --ink:{INK}; --ink2:{INK2}; --muted:{MUTED};
          --rule:#e2e1dc; --accent:{BLUE}; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--page); color:var(--ink); font-family:{FONT}; }}
  .wrap {{ max-width:1280px; margin:0 auto; padding:20px 16px 28px; }}
  h1 {{ font-size:20px; margin:0 0 2px; }}
  h2 {{ font-size:17px; margin:0 0 2px; }}
  .sub {{ color:var(--ink2); font-size:13px; }}
  nav {{ display:flex; gap:4px; border-bottom:1px solid var(--rule); margin:14px 0 14px;
         flex-wrap:wrap; }}
  .tab {{ font:inherit; font-size:14px; background:none; border:none; color:var(--ink2);
          padding:8px 14px; border-bottom:2px solid transparent; margin-bottom:-1px; cursor:pointer; }}
  .tab:hover {{ color:var(--ink); }}
  .tab.active {{ color:var(--ink); font-weight:600; border-bottom-color:var(--accent); }}
  .page {{ display:none; }}
  .page.active {{ display:block; }}
  .pagehead {{ display:flex; justify-content:space-between; align-items:flex-end; gap:16px;
               flex-wrap:wrap; margin-bottom:12px; }}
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
  <h1>ABC Foodmart · Executive dashboard</h1>
  <div class="sub">Group 5 draft for Checkpoint 5 · data through 31 Dec 2025 ·
  one tab per part, each tab one Metabase dashboard page</div>
</header>
<nav>{''.join(buttons)}</nav>
{''.join(sections)}
</div>
<script>
function show(key) {{
  if (!document.getElementById(key)) return;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === key));
  document.querySelectorAll('.page').forEach(p => p.classList.toggle('active', p.id === key));
  document.querySelectorAll('#' + key + ' .plotly-graph-div').forEach(g => Plotly.Plots.resize(g));
}}
document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => {{
  history.replaceState(null, '', '#' + b.dataset.tab); show(b.dataset.tab); }}));
window.addEventListener('load', () => show(location.hash.slice(1) || '{TABS[0][0]}'));
</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default="dbname=abc_foodmart")
    ap.add_argument("--role", default="dashboard_read",
                    help="role to read as, like Metabase (default: %(default)s)")
    ap.add_argument("--only", choices=[t[0] for t in TABS], help="build one tab only")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    results = {}
    with psycopg2.connect(args.dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(f"SET ROLE {args.role}")
        for key, label, _, sql, builder, _, _ in TABS:
            if args.only not in (None, key):
                continue
            data = fetch(conn, sql)
            results[key] = builder(data)
            print(f"[ok]      {label}: {len(sql)} queries as {args.role}")
    args.out.write_text(build(results), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
