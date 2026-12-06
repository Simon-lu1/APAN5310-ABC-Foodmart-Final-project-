"""
APAN5310 - Group 5 - Checkpoint 5
Draft Inventory & Stock dashboard cards (Kaiwen Yao).

Same cards as Kaiwen's draft (four tiles, five charts), rebuilt to read
the database instead of the CSV files, in the same style as the other
parts. Every query runs through objects that dashboard_read may read:
v_inventory_status, mv_inventory_daily and the group views
v_dash_zero_stock_days, v_dash_turnover and v_dash_audit_by_store
(sql/04_reporting_layer.sql). Each chart maps to one Metabase card.

Used by build_group_dashboard.py (the Inventory tab). To build only
this tab:
    python build_group_dashboard.py --only inventory
"""

import plotly.graph_objects as go

from build_sales_dashboard import BLUE, ORANGE, INK2, SURFACE, base_layout

SQL = {
    "kpi": """
        SELECT COUNT(*) FILTER (WHERE low_stock)          AS low,
               COUNT(*)                                   AS pairs,
               COUNT(*) FILTER (WHERE out_of_stock)       AS zero,
               COUNT(*) FILTER (WHERE days_of_cover < 1)  AS under_1_day,
               PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY days_of_cover) AS median_cover,
               MAX(snapshot_date)                         AS snapshot_date
        FROM v_inventory_status""",
    "audit_kpi": """
        SELECT SUM(audits) AS audits, SUM(audits_differing) AS differing,
               SUM(shortfall_units) AS shortfall, SUM(overage_units) AS overage
        FROM v_dash_audit_by_store""",
    "trend": """
        SELECT snapshot_date, SUM(low_stock_pairs) AS low_pairs
        FROM mv_inventory_daily
        WHERE snapshot_date >= DATE '2025-12-01'
        GROUP BY snapshot_date ORDER BY snapshot_date""",
    "low_store": """
        SELECT st.store_name, COUNT(*) FILTER (WHERE v.low_stock) AS low_pairs
        FROM v_inventory_status v JOIN store st USING (store_id)
        GROUP BY st.store_name ORDER BY low_pairs""",
    "sellout": """
        SELECT product_name, SUM(zero_days) AS zero_days
        FROM v_dash_zero_stock_days
        GROUP BY product_name ORDER BY zero_days DESC LIMIT 8""",
    "turnover": """
        SELECT st.store_name,
               PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.turnover) AS median_turnover
        FROM v_dash_turnover t JOIN store st USING (store_id)
        WHERE t.yr = 2025
        GROUP BY st.store_name ORDER BY median_turnover""",
    "audit_store": """
        SELECT st.store_name, a.absolute_discrepancy, a.shortfall_units, a.overage_units
        FROM v_dash_audit_by_store a JOIN store st USING (store_id)
        ORDER BY a.absolute_discrepancy""",
}


def chart_trend(df):
    fig = go.Figure(go.Scatter(
        x=df.snapshot_date, y=df.low_pairs, mode="lines+markers",
        line=dict(color=BLUE, width=2), marker=dict(size=7, line=dict(color=SURFACE, width=2)),
        fill="tozeroy", fillcolor="rgba(42,120,214,0.08)",
        hovertemplate="%{x|%d %b}: %{y} pairs below reorder point<extra></extra>"))
    base_layout(fig, "Store × product pairs below their reorder point, December 2025",
                "Counted on each day's snapshot, all 8 stores (480 pairs). "
                "Low stock rises and falls with the delivery cycle.", 310)
    fig.update_xaxes(tickformat="%d %b")
    fig.update_yaxes(range=[0, df.low_pairs.max() * 1.15])
    return fig


def _hbar(df, x, y, title, subtitle, fmt, hover, color=BLUE, height=300):
    fig = go.Figure(go.Bar(
        x=df[x], y=df[y], orientation="h", marker=dict(color=color),
        text=[fmt(v) for v in df[x]], textposition="outside", textfont=dict(color=INK2),
        hovertemplate=hover))
    base_layout(fig, title, subtitle, height)
    fig.update_xaxes(range=[0, df[x].max() * 1.18])
    return fig


def chart_low_store(df):
    return _hbar(df, "low_pairs", "store_name", "Pairs below reorder point by store",
                 "Latest snapshot, 31 Dec 2025. 60 products per store.",
                 lambda v: f"{v:.0f}", "%{y}: %{x} of 60 pairs<extra></extra>")


def chart_sellout(df):
    return _hbar(df.sort_values("zero_days"), "zero_days", "product_name",
                 "Products that sell out most, 2024 to 2025",
                 "Store-days with zero stock on hand (8 stores × 731 days).",
                 lambda v: f"{v:,.0f}", "%{y}: %{x:,} store-days at zero<extra></extra>",
                 height=340)


def chart_turnover(df):
    return _hbar(df, "median_turnover", "store_name", "Median inventory turnover by store, 2025",
                 "Units sold ÷ average on hand, median over the store's 60 products.",
                 lambda v: f"{v:.0f}×", "%{y}: %{x:.1f} turns a year<extra></extra>",
                 height=340)


def chart_audit(df):
    fig = _hbar(df, "absolute_discrepancy", "store_name", "Audit discrepancy by store, 2024 to 2025",
                "Total absolute difference, audited vs counted quantity (units).",
                lambda v: f"{v:.1f}", "%{y}: %{x:.1f} units<br>"
                "shortfall %{customdata[0]:.1f} · overage %{customdata[1]:.1f}<extra></extra>",
                color=ORANGE)
    fig.data[0].customdata = df[["shortfall_units", "overage_units"]].astype(float).values
    return fig


def tiles(data, tile):
    k, a = data["kpi"].iloc[0], data["audit_kpi"].iloc[0]
    return [
        tile("Pairs below reorder point", f"{k.low:.0f} of {k.pairs:.0f}",
             f"{k.low / k.pairs * 100:.1f}% of store × product pairs, 31 Dec 2025"),
        tile("Pairs at zero stock", f"{k.zero:.0f}",
             f"{k.under_1_day:.0f} pairs hold under one day of cover"),
        tile("Median days of cover", f"{k.median_cover:.1f} days",
             "On hand ÷ base daily demand, per pair"),
        tile("Audits that differ", f"{a.differing:.0f} of {a.audits:.0f}",
             f"Shortfall {a.shortfall:.1f} · overage {a.overage:.1f} units"),
    ]


def charts(data):
    """(figure, wide?) pairs in page order."""
    return [(chart_trend(data["trend"]), True),
            (chart_low_store(data["low_store"]), False),
            (chart_sellout(data["sellout"]), False),
            (chart_turnover(data["turnover"]), False),
            (chart_audit(data["audit_store"]), False)]
