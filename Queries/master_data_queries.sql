-- =====================================================================
-- APAN5310 - Group 5 - ABC Foodmart Database
-- Analytical queries, Part 1: Store & Master Data (Qingchuan Lu)
--
-- Three questions about how well shelf space, stores and pack sizes pay
-- off. They read mv_shelf_productivity (sales per store x product x year
-- joined to the planogram, from sql/04_reporting_layer.sql) and the
-- master-data views, so each runs in a few milliseconds.
-- Change the values marked  -- PARAM.
--
-- Q1  Shelf space vs revenue by category   (which categories get too
--                                            much or too little shelf)
-- Q2  Store shelf productivity              (which stores earn most from
--                                            their shelves, and the trend)
-- Q3  Pack-size pricing and availability    (do bigger packs pay off)
-- =====================================================================


-- ---------------------------------------------------------------------
-- Q1. Shelf space vs revenue by category
-- Each category's share of shelf volume and of revenue, the gap between
-- them in percentage points, revenue per litre of shelf this year and
-- last, and a suggested action. A category whose shelf share is more
-- than 5 points above its revenue share is a candidate for less space,
-- and the reverse.
-- Improved from Checkpoint 5 (M2): adds the gap, the year-over-year
-- change and the suggested action.
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr, 5.0 AS gap_pts,             -- PARAM
                       NULL::INT AS store_id),                 -- PARAM (NULL = all stores)
c AS (
    SELECT m.category_id,
           SUM(m.shelf_volume_l) FILTER (WHERE m.yr = p.yr) AS shelf_l,
           SUM(m.revenue)        FILTER (WHERE m.yr = p.yr) AS revenue,
           SUM(m.revenue)        FILTER (WHERE m.yr = p.yr - 1)
         / SUM(m.shelf_volume_l) FILTER (WHERE m.yr = p.yr - 1) AS rev_per_l_prev
    FROM mv_shelf_productivity m, params p
    WHERE m.yr IN (p.yr, p.yr - 1)
      AND (p.store_id IS NULL OR m.store_id = p.store_id)
    GROUP BY m.category_id
),
s AS (
    SELECT c.*,
           100.0 * shelf_l / SUM(shelf_l) OVER ()  AS shelf_share,
           100.0 * revenue / SUM(revenue) OVER ()  AS revenue_share
    FROM c
)
SELECT cat.category_name,
       ROUND(s.shelf_share, 1)                                  AS shelf_share_pct,
       ROUND(s.revenue_share, 1)                                AS revenue_share_pct,
       ROUND(s.shelf_share - s.revenue_share, 1)                AS gap_pts,
       ROUND(s.revenue / s.shelf_l, 0)                          AS revenue_per_shelf_l,
       ROUND(100.0 * (s.revenue / s.shelf_l / s.rev_per_l_prev - 1), 1)
                                                                AS rev_per_l_change_pct,
       CASE WHEN s.shelf_share - s.revenue_share >  p.gap_pts THEN 'review: less space'
            WHEN s.shelf_share - s.revenue_share < -p.gap_pts THEN 'review: more space'
            ELSE 'keep' END                                     AS suggested_action
FROM s JOIN category cat USING (category_id), params p
ORDER BY gap_pts DESC;


-- ---------------------------------------------------------------------
-- Q2. Store shelf productivity
-- Revenue per litre of shelf and per m2 of floor for each store, its
-- rank, its gap to the chain average and the change from last year.
-- Stores differ in size (1,500 to 3,200 m2), so totals alone are not
-- comparable; per-litre and per-m2 figures are.
-- Improved from Checkpoint 5 (M1): adds the rank, the gap to the chain
-- average and the year-over-year change.
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr),                             -- PARAM
st AS (
    SELECT m.store_id,
           SUM(m.revenue) FILTER (WHERE m.yr = p.yr)            AS revenue,
           SUM(m.revenue) FILTER (WHERE m.yr = p.yr - 1)        AS revenue_prev
    FROM mv_shelf_productivity m, params p
    WHERE m.yr IN (p.yr, p.yr - 1)
    GROUP BY m.store_id
)
SELECT RANK() OVER (ORDER BY st.revenue / d.shelf_volume_l DESC)  AS rank,
       d.store_name,
       d.region,
       d.size_sqm,
       ROUND(st.revenue, 0)                                       AS revenue,
       ROUND(st.revenue / d.size_sqm, 0)                          AS revenue_per_sqm,
       ROUND(st.revenue / d.shelf_volume_l, 0)                    AS revenue_per_shelf_l,
       ROUND(100.0 * (st.revenue / d.shelf_volume_l)
             / (SUM(st.revenue) OVER () / SUM(d.shelf_volume_l) OVER ()) - 100, 1)
                                                                  AS vs_chain_avg_pct,
       ROUND(100.0 * (st.revenue / st.revenue_prev - 1), 1)       AS revenue_change_pct
FROM st JOIN v_store_directory d USING (store_id)
ORDER BY rank;


-- ---------------------------------------------------------------------
-- Q3. Pack-size pricing and availability
-- For products sold in more than one size: price per unit of size, how
-- much cheaper per unit the larger pack is, each size's share of the
-- family's units and revenue, and how many store-days it was out of
-- stock. Checks whether bigger packs pay off, and whether a size sells
-- less because it is often missing from the shelf.
-- Improved from Checkpoint 5 (M4): adds the revenue share and the
-- zero-stock days (from inventory_snapshot).
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr),                             -- PARAM
u AS (
    SELECT m.product_id, SUM(m.units) AS units, SUM(m.revenue) AS revenue
    FROM mv_shelf_productivity m JOIN params p ON m.yr = p.yr
    GROUP BY m.product_id
),
z AS (
    SELECT i.product_id, COUNT(*) AS zero_stock_days
    FROM inventory_snapshot i JOIN params p
      ON EXTRACT(YEAR FROM i.snapshot_date) = p.yr
    WHERE i.on_hand_system = 0
    GROUP BY i.product_id
)
SELECT c.family,
       c.product_name,
       c.unit_price,
       ROUND(c.unit_price / c.size, 2)                                         AS price_per_size_unit,
       ROUND(100.0 * (1 - (c.unit_price / c.size)
             / MAX(c.unit_price / c.size) OVER (PARTITION BY c.family)), 1)    AS pct_cheaper_per_unit,
       ROUND(100.0 * u.units   / SUM(u.units)   OVER (PARTITION BY c.family), 1) AS share_of_units_pct,
       ROUND(100.0 * u.revenue / SUM(u.revenue) OVER (PARTITION BY c.family), 1) AS share_of_revenue_pct,
       COALESCE(z.zero_stock_days, 0)                                          AS zero_stock_store_days
FROM v_product_catalog c
JOIN u USING (product_id)
LEFT JOIN z USING (product_id)
WHERE c.family IS NOT NULL
ORDER BY c.family, c.size;
