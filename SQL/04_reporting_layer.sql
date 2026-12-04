-- #####################################################################
-- APAN5310 - Group 5 - ABC Foodmart Database
-- 04_reporting_layer.sql : reporting layer, access roles and analyst
-- query library (built in Checkpoint 5, all parts in one file)
-- Target: PostgreSQL 14+
--
-- RUN AFTER: 01_tables.sql, 02_triggers.sql, 03_views.sql and the ETL
-- (etl/abc_foodmart_etl.py), because the materialized views are filled
-- from the loaded data.
--   psql -d abc_foodmart -f sql/04_reporting_layer.sql
--
-- Order (the same as the ETL): Part 1 -> Part 2 -> Part 4 -> Part 3,
-- then the group additions. The file can be run again: every object is
-- dropped and rebuilt, and roles are created only if they are missing.
--
-- Each part creates or extends:
--   Part 1  v_store_directory, v_product_catalog, mv_shelf_productivity,
--           the roles analyst and dashboard_read, queries M1-M4
--   Part 2  mv_sales_daily, queries C1-C4
--   Part 4  mv_delivery_daily, mv_stockout_restock, role receiving_entry,
--           queries D1-D4
--   Part 3  v_inventory_status, mv_inventory_daily, queries I1-I5
--   Group   four small views for the dashboard, access summary,
--           refresh order
--
-- The query libraries print results when the file is run; analysts
-- normally copy one query at a time and change the lines marked PARAM.
-- #####################################################################


-- #####################################################################
-- PART 1: STORE & MASTER DATA (Qingchuan Lu)
-- #####################################################################

-- =====================================================================
-- APAN5310 - Group 5 - Project Checkpoint 5
-- ABC Foodmart: Customer Interaction, Part 1: Store & Master Data (Qingchuan Lu)
-- Target: PostgreSQL 14+
--
-- RUN AFTER: sql/01-03 (schema) and abc_foodmart_etl.py (data).
-- Safe to run before or after sales_cp5.sql (Fan Yang): both files
-- create the same two roles only if they do not exist yet.
--
-- Contents
--   A. Analyst views: master data without the 3NF joins
--   B. Reporting layer: one materialized view for dashboards (executives)
--   C. Access: read-only grants for analysts and the dashboard account
--   D. Analyst query library: one query per master-data question
--
-- "This year" is the last year in the data (2025), not CURRENT_DATE:
-- the dataset ends in December 2025.
-- =====================================================================


-- =====================================================================
-- A. ANALYST VIEWS
-- =====================================================================
-- Master data is stored in 3NF: a store's city is in zip_code, a
-- product's category and supplier names are in their own tables. These
-- views put each record back on one row, so analysts do not need to know
-- the joins. They are plain views: always current, nothing to refresh.

DROP MATERIALIZED VIEW IF EXISTS mv_shelf_productivity;
DROP VIEW IF EXISTS v_store_directory, v_product_catalog;

CREATE VIEW v_store_directory AS
SELECT s.store_id,
       s.store_name,
       s.region,
       z.city,
       z.state,
       z.zip,
       s.size_sqm,
       s.opened_date,
       COUNT(pl.product_id)        AS products_carried,
       SUM(pl.shelf_volume_l)      AS shelf_volume_l
FROM store s
JOIN zip_code z USING (zip_code_id)
LEFT JOIN planogram pl USING (store_id)
GROUP BY s.store_id, s.store_name, s.region, z.city, z.state, z.zip,
         s.size_sqm, s.opened_date;

CREATE VIEW v_product_catalog AS
SELECT p.product_id,
       p.gtin,
       p.product_name,
       c.category_name,
       su.supplier_id,
       su.supplier_name,
       su.lead_time_days,
       p.unit,
       p.family,
       p.size,
       p.unit_price,
       p.shelf_life_days,
       p.case_pack,
       (SELECT COUNT(*) FROM planogram pl WHERE pl.product_id = p.product_id) AS stores_carrying
FROM product p
JOIN category c  USING (category_id)
JOIN supplier su USING (supplier_id);


-- =====================================================================
-- B. REPORTING LAYER (for executive dashboards)
-- =====================================================================
-- The executive question for master data is "is our shelf space and
-- product range earning its keep?". Answering it joins planogram with
-- 350,880 sales rows on every page load. This view stores the answer once
-- per store, product and year (960 rows) and is refreshed by the ETL after
-- each load, together with Fan's mv_sales_daily.

CREATE MATERIALIZED VIEW mv_shelf_productivity AS
SELECT pl.store_id,
       pl.product_id,
       p.category_id,
       p.supplier_id,
       EXTRACT(YEAR FROM s.sale_date)::int  AS yr,
       pl.shelf_volume_l,
       SUM(s.quantity)                      AS units,
       SUM(s.revenue)                       AS revenue
FROM planogram pl
JOIN product p USING (product_id)
JOIN sales_with_revenue s
  ON s.store_id = pl.store_id AND s.product_id = pl.product_id
GROUP BY pl.store_id, pl.product_id, p.category_id, p.supplier_id,
         EXTRACT(YEAR FROM s.sale_date), pl.shelf_volume_l;

-- A unique index lets the view be refreshed CONCURRENTLY, so dashboards
-- keep reading the old data while the new data is computed.
CREATE UNIQUE INDEX ux_mv_shelf_productivity
    ON mv_shelf_productivity (store_id, product_id, yr);
CREATE INDEX ix_mv_shelf_productivity_cat ON mv_shelf_productivity (yr, category_id);

-- Run after every ETL load (added as the last step of the pipeline):
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_shelf_productivity;


-- =====================================================================
-- C. ACCESS
-- =====================================================================
-- The same two group roles as the sales part (sales_cp5.sql).
--   analyst         read-only on the master tables and views (ad-hoc SQL)
--   dashboard_read  read-only on the reporting layer only (Metabase)
-- Neither can INSERT, UPDATE or DELETE. Master data is changed only by
-- the ETL account, through the validated load (Checkpoint 4).

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analyst') THEN
        CREATE ROLE analyst NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_read') THEN
        CREATE ROLE dashboard_read NOLOGIN;
    END IF;
END $$;

GRANT USAGE ON SCHEMA public TO analyst, dashboard_read;
GRANT SELECT ON zip_code, store, category, supplier, product, planogram,
               v_store_directory, v_product_catalog, v_store_assortment,
               mv_shelf_productivity,
               v_supplier_lead_time        -- Ce Zhang's view, for query M3
      TO analyst;
GRANT SELECT ON mv_shelf_productivity, v_store_directory, v_product_catalog
      TO dashboard_read;
-- v_product_catalog reads product, category, supplier and planogram as the
-- view owner, so dashboard_read needs no access to those tables itself.

-- Example login for one analyst (same rule as the sales part):
--   CREATE ROLE jane_analyst LOGIN PASSWORD '...' IN ROLE analyst;
--   ALTER ROLE jane_analyst SET statement_timeout = '60s';


-- =====================================================================
-- D. ANALYST QUERY LIBRARY
-- One query per master-data question. Analysts copy a query and change
-- the parameters marked  -- PARAM.
-- =====================================================================

-- ---------------------------------------------------------------------
-- M1. Store profile: size, location, range and shelf space of each
--     store, with this year's revenue per m² of floor and per litre of
--     shelf (stores differ in size, so totals alone are not comparable).
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr)                              -- PARAM
SELECT d.store_name,
       d.city || ', ' || d.state                               AS location,
       d.size_sqm,
       d.opened_date,
       d.products_carried,
       d.shelf_volume_l,
       ROUND(SUM(m.revenue), 0)                                AS revenue,
       ROUND(SUM(m.revenue) / d.size_sqm, 0)                   AS revenue_per_sqm,
       ROUND(SUM(m.revenue) / d.shelf_volume_l, 1)             AS revenue_per_shelf_l
FROM v_store_directory d
JOIN mv_shelf_productivity m USING (store_id)
JOIN params p ON m.yr = p.yr
GROUP BY d.store_name, d.city, d.state, d.size_sqm, d.opened_date,
         d.products_carried, d.shelf_volume_l
ORDER BY revenue_per_shelf_l DESC;

-- ---------------------------------------------------------------------
-- M2. Shelf space vs sales by category: each category's share of shelf
--     volume and of revenue, and revenue per litre of shelf. A category
--     with a much larger shelf share than revenue share is a candidate
--     for less space (and the reverse).
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr, NULL::int AS store_id),      -- PARAM (NULL = all stores)
c AS (
    SELECT m.category_id,
           SUM(m.shelf_volume_l) AS shelf_l,
           SUM(m.revenue)        AS revenue
    FROM mv_shelf_productivity m, params p
    WHERE m.yr = p.yr
      AND (p.store_id IS NULL OR m.store_id = p.store_id)
    GROUP BY m.category_id
)
SELECT cat.category_name,
       ROUND(100.0 * c.shelf_l / SUM(c.shelf_l) OVER (), 1)    AS shelf_share_pct,
       ROUND(100.0 * c.revenue / SUM(c.revenue) OVER (), 1)    AS revenue_share_pct,
       ROUND(c.revenue / c.shelf_l, 1)                          AS revenue_per_shelf_l
FROM c JOIN category cat USING (category_id)
ORDER BY revenue_per_shelf_l;

-- ---------------------------------------------------------------------
-- M3. Supplier dependency: products and share of this year's revenue per
--     supplier, with stated vs actual lead time. Shows how much of the
--     business depends on each supplier. Lead times come from Ce Zhang's
--     view v_supplier_lead_time, so analysts never read the raw delivery
--     tables.
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr),                             -- PARAM
rev AS (
    SELECT m.supplier_id, SUM(m.revenue) AS revenue,
           COUNT(DISTINCT m.product_id) AS products
    FROM mv_shelf_productivity m JOIN params p ON m.yr = p.yr
    GROUP BY m.supplier_id
)
SELECT su.supplier_name,
       r.products,
       ROUND(100.0 * r.revenue / SUM(r.revenue) OVER (), 1)    AS revenue_share_pct,
       su.lead_time_days                                        AS stated_lead_days,
       l.avg_actual_lead_days                                   AS actual_lead_days,
       ROUND(100.0 * l.lines_later_than_stated
             / NULLIF(l.delivery_lines, 0), 1)                  AS pct_lines_late
FROM rev r
JOIN supplier su USING (supplier_id)
LEFT JOIN v_supplier_lead_time l USING (supplier_id)
ORDER BY revenue_share_pct DESC;

-- ---------------------------------------------------------------------
-- M4. Pack-size pricing: for products sold in more than one size, the
--     price per unit of size and how much of the family's units each
--     size sells. Checks that larger packs are cheaper per unit and
--     whether customers buy them.
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr),                             -- PARAM
u AS (
    SELECT m.product_id, SUM(m.units) AS units
    FROM mv_shelf_productivity m JOIN params p ON m.yr = p.yr
    GROUP BY m.product_id
)
SELECT c.family,
       c.product_name,
       c.size,
       c.unit_price,
       ROUND(c.unit_price / c.size, 3)                                        AS price_per_size_unit,
       ROUND(100.0 * (1 - (c.unit_price / c.size)
             / MAX(c.unit_price / c.size) OVER (PARTITION BY c.family)), 1)   AS pct_cheaper_than_smallest,
       ROUND(100.0 * u.units / SUM(u.units) OVER (PARTITION BY c.family), 1) AS share_of_family_units
FROM v_product_catalog c
JOIN u USING (product_id)
WHERE c.family IS NOT NULL
ORDER BY c.family, c.size;


-- #####################################################################
-- PART 2: SALES & DEMAND (Fan Yang)
-- #####################################################################

-- =====================================================================
-- APAN5310 - Group 5 - Project Checkpoint 5
-- ABC Foodmart: Customer Interaction, Part 2: Sales & Demand (Fan Yang)
-- Target: PostgreSQL 14+
--
-- RUN AFTER: sql/01-03 (schema) and abc_foodmart_etl.py (data).
--
-- Contents
--   A. Reporting layer: one materialized view for dashboards (executives)
--   B. Access: read-only grants for analysts and the dashboard account
--   C. Analyst query library: one query per Checkpoint 2 sales requirement
--
-- "Today" in this file is the last date in the data (2025-12-31), not
-- CURRENT_DATE: the dataset ends in December 2025, so CURRENT_DATE would
-- return empty "last 30 days" results.
-- =====================================================================


-- =====================================================================
-- A. REPORTING LAYER (for executive dashboards)
-- =====================================================================
-- Dashboards ask the same questions every time (revenue by day, store
-- and category). Computing them from sales_with_revenue means joining
-- 350,880 rows with product and promotion on every page load. This view
-- stores the answer once per day, store and category (58,480 rows) and
-- is refreshed by the ETL after each load.

DROP MATERIALIZED VIEW IF EXISTS mv_sales_daily;

CREATE MATERIALIZED VIEW mv_sales_daily AS
SELECT s.sale_date,
       s.store_id,
       s.category_id,
       SUM(s.quantity)                                   AS units,
       SUM(s.revenue)                                    AS revenue,
       SUM(s.quantity) FILTER (WHERE s.is_promo)         AS promo_units,
       COALESCE(SUM(s.revenue) FILTER (WHERE s.is_promo), 0) AS promo_revenue,
       COUNT(*) FILTER (WHERE s.quantity = 0)            AS zero_sale_lines
FROM sales_with_revenue s
GROUP BY s.sale_date, s.store_id, s.category_id;

-- A unique index lets the view be refreshed CONCURRENTLY, so dashboards
-- keep reading the old data while the new data is computed.
CREATE UNIQUE INDEX ux_mv_sales_daily
    ON mv_sales_daily (sale_date, store_id, category_id);
CREATE INDEX ix_mv_sales_daily_store ON mv_sales_daily (store_id, sale_date);

-- Run after every ETL load (added as the last step of the pipeline):
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_sales_daily;


-- =====================================================================
-- B. ACCESS
-- =====================================================================
-- Two group roles. People and tools log in with their own accounts and
-- are made members of a group, so access is managed in one place.
--   analyst         read-only on all sales tables and views (ad-hoc SQL)
--   dashboard_read  read-only on the reporting layer only (Metabase)
-- Neither can INSERT, UPDATE or DELETE.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analyst') THEN
        CREATE ROLE analyst NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_read') THEN
        CREATE ROLE dashboard_read NOLOGIN;
    END IF;
END $$;

GRANT USAGE ON SCHEMA public TO analyst, dashboard_read;
GRANT SELECT ON daily_sales, promotion, sales_with_revenue, mv_sales_daily,
               store, product, category
      TO analyst;
GRANT SELECT ON mv_sales_daily, store, category TO dashboard_read;

-- Example login for one analyst. statement_timeout stops a runaway
-- query after 60 s so it cannot slow the database for everyone else.
-- (Settings on a group role do not pass to its members, so the timeout
-- is set on each login.)
--   CREATE ROLE jane_analyst LOGIN PASSWORD '...' IN ROLE analyst;
--   ALTER ROLE jane_analyst SET statement_timeout = '60s';


-- =====================================================================
-- C. ANALYST QUERY LIBRARY
-- One query per Checkpoint 2 sales requirement. Analysts copy a query
-- and change the parameters marked  -- PARAM.
-- =====================================================================

-- ---------------------------------------------------------------------
-- C1. Sales performance: revenue by store, last N days vs the N before,
--     and revenue per square metre (stores differ in size).
-- ---------------------------------------------------------------------
WITH params AS (SELECT 30 AS n_days),                         -- PARAM
ref AS (SELECT MAX(sale_date) AS today FROM mv_sales_daily),
win AS (
    SELECT m.store_id,
           SUM(m.revenue) FILTER (WHERE m.sale_date >  r.today - p.n_days)                AS rev_now,
           SUM(m.revenue) FILTER (WHERE m.sale_date <= r.today - p.n_days
                                    AND m.sale_date >  r.today - 2 * p.n_days)           AS rev_prev
    FROM mv_sales_daily m, ref r, params p
    WHERE m.sale_date > r.today - 2 * p.n_days
    GROUP BY m.store_id
)
SELECT st.store_name,
       ROUND(w.rev_now, 0)                                         AS revenue_last_n_days,
       ROUND(100.0 * (w.rev_now - w.rev_prev) / w.rev_prev, 1)     AS pct_change_vs_prior,
       ROUND(w.rev_now / st.size_sqm, 2)                           AS revenue_per_sqm
FROM win w JOIN store st USING (store_id)
ORDER BY revenue_last_n_days DESC;

-- ---------------------------------------------------------------------
-- C2. Promotion effectiveness: for each product, average daily units
--     and revenue per store on promo days vs regular days. A promotion
--     can raise units a lot but revenue only a little (20 % discount).
-- ---------------------------------------------------------------------
SELECT p.product_name,
       c.category_name,
       COUNT(DISTINCT s.sale_date) FILTER (WHERE s.is_promo)          AS promo_days,
       ROUND(AVG(s.quantity) FILTER (WHERE NOT s.is_promo), 2)        AS avg_units_regular,
       ROUND(AVG(s.quantity) FILTER (WHERE s.is_promo), 2)            AS avg_units_promo,
       ROUND(100.0 * (AVG(s.quantity) FILTER (WHERE s.is_promo)
                    / AVG(s.quantity) FILTER (WHERE NOT s.is_promo) - 1), 1) AS unit_lift_pct,
       ROUND(100.0 * (AVG(s.revenue) FILTER (WHERE s.is_promo)
                    / AVG(s.revenue) FILTER (WHERE NOT s.is_promo) - 1), 1)  AS revenue_lift_pct
FROM sales_with_revenue s
JOIN product  p ON p.product_id  = s.product_id
JOIN category c ON c.category_id = s.category_id
GROUP BY p.product_name, c.category_name
HAVING COUNT(*) FILTER (WHERE s.is_promo) > 0
ORDER BY revenue_lift_pct DESC;

-- ---------------------------------------------------------------------
-- C3. Products that sell out: store-days with zero stock on hand, and
--     customer out-of-stock reports, per product.
-- ---------------------------------------------------------------------
SELECT p.product_name,
       z.zero_stock_store_days,
       COALESCE(o.oos_reports, 0)                                     AS oos_reports
FROM (SELECT product_id, COUNT(*) AS zero_stock_store_days
      FROM inventory_snapshot
      WHERE on_hand_system = 0
      GROUP BY product_id) z
JOIN product p USING (product_id)
LEFT JOIN (SELECT product_id, COUNT(*) AS oos_reports
           FROM oos_report GROUP BY product_id) o USING (product_id)
ORDER BY z.zero_stock_store_days DESC
LIMIT 10;                                                              -- PARAM

-- ---------------------------------------------------------------------
-- C4. Weekday and seasonal patterns: average daily revenue (all stores)
--     by day of week, and by month, each indexed to its lowest value.
-- ---------------------------------------------------------------------
WITH daily AS (
    SELECT sale_date, SUM(revenue) AS revenue
    FROM mv_sales_daily
    GROUP BY sale_date
)
SELECT 'weekday' AS pattern,
       TO_CHAR(sale_date, 'ID') || ' ' || TO_CHAR(sale_date, 'Dy')   AS period,  -- 1 Mon .. 7 Sun
       ROUND(AVG(revenue), 0)                                           AS avg_daily_revenue
FROM daily GROUP BY 2
UNION ALL
SELECT 'month',
       TO_CHAR(sale_date, 'MM Mon'),
       ROUND(AVG(revenue), 0)
FROM daily GROUP BY 2
ORDER BY 1 DESC, 2;


-- #####################################################################
-- PART 4: DELIVERY & STOCKOUT (Ce Zhang)
-- #####################################################################

-- =====================================================================
-- APAN5310 - Group 5 - Project Checkpoint 5
-- ABC Foodmart: Customer Interaction, Part 4: Delivery & Stockout (Ce Zhang)
-- Target: PostgreSQL 14+
--
-- RUN AFTER: sql/01-03 (schema), abc_foodmart_etl.py (data) and
-- sales_cp5.sql (creates the shared group roles analyst and
-- dashboard_read; this file only adds grants to them).
--
-- Contents
--   A. Reporting layer: two materialized views for dashboards (executives)
--   B. Access: read-only grants for analysts and the dashboard account,
--      and an insert-only role for receiving staff
--   C. Analyst query library: one query per Checkpoint 2 requirement of
--      Part 4 (delivery records, entry timeliness, supplier lead time,
--      stockout causes)
--
-- "Today" in this file is the last date in the data (2025-12-31), not
-- CURRENT_DATE: the dataset ends in December 2025, so CURRENT_DATE would
-- return empty "last 30 days" results.
-- =====================================================================


-- =====================================================================
-- A. REPORTING LAYER (for executive dashboards)
-- =====================================================================

-- ---------------------------------------------------------------------
-- A1. mv_delivery_daily: one row per delivery date, store and supplier.
-- The dashboard asks the same questions every time (orders received,
-- late entries, lead time). Computing them from v_delivery_detail joins
-- 198,421 delivery lines with purchase_order, product, supplier and
-- employee on every page load. This view stores the answer once per
-- date, store and supplier (62,200 rows).
-- Every order arrives on one date (true for all 62,200 orders), so
-- orders can be summed across rows without counting an order twice.
-- Quantities are not summed: a supplier's products use different units.
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_delivery_daily;

CREATE MATERIALIZED VIEW mv_delivery_daily AS
SELECT d.delivery_date,
       d.store_id,
       d.supplier_id,
       COUNT(DISTINCT d.purchase_order_id)                     AS orders,
       COUNT(*)                                                AS lines,
       SUM(d.entry_delay_hours)                                AS entry_delay_hours_sum,
       COUNT(*) FILTER (WHERE d.is_late_entry)                 AS late_entry_lines,
       COUNT(*) FILTER (WHERE d.actual_lead_days > d.stated_lead_days)
                                                               AS lines_later_than_stated,
       SUM(d.actual_lead_days)                                 AS actual_lead_days_sum
FROM v_delivery_detail d
GROUP BY d.delivery_date, d.store_id, d.supplier_id;

-- A unique index lets the view be refreshed CONCURRENTLY, so dashboards
-- keep reading the old data while the new data is computed.
CREATE UNIQUE INDEX ux_mv_delivery_daily
    ON mv_delivery_daily (delivery_date, store_id, supplier_id);
CREATE INDEX ix_mv_delivery_daily_supplier ON mv_delivery_daily (supplier_id, delivery_date);

-- ---------------------------------------------------------------------
-- A2. mv_stockout_restock: one row per customer out-of-stock report.
-- It extends v_stockout_restock (Checkpoint 3) with the stockout cause.
-- The cause needs two more lookups into delivery for every report, and
-- the full query takes about 3 s, too slow for a page load, so the
-- result is stored here. The cause is decided from what was on order
-- when the customer reported the empty shelf:
--   1 received_not_entered  a delivery had arrived but was not yet typed
--                           into the system (received_at <= report
--                           < entered_at): the goods were in the back room
--   2 in_transit            an order placed before the report day was
--                           still on its way
--   3 ordered_same_day      the order was placed on the report day
--   4 no_open_order         nothing was on order for that store and product
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_stockout_restock;

CREATE MATERIALIZED VIEW mv_stockout_restock AS
SELECT r.oos_report_id,
       r.store_id,
       r.product_id,
       r.supplier_id,
       r.stated_lead_days,
       r.reported_at,
       r.reported_at::DATE                                     AS report_date,
       r.last_delivery_at,
       r.next_delivery_at,
       r.hours_to_restock,
       CASE WHEN bk.found                          THEN 'received_not_entered'
            WHEN oo.first_order_date <  r.reported_at::DATE THEN 'in_transit'
            WHEN oo.first_order_date =  r.reported_at::DATE THEN 'ordered_same_day'
            ELSE 'no_open_order'
       END                                                     AS stockout_cause
FROM v_stockout_restock r
LEFT JOIN LATERAL (
    SELECT TRUE AS found
    FROM delivery d
    JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
    WHERE po.store_id   = r.store_id
      AND d.product_id  = r.product_id
      AND d.received_at <= r.reported_at
      AND d.entered_at  >  r.reported_at
    LIMIT 1
) bk ON TRUE
LEFT JOIN LATERAL (
    SELECT MIN(po.order_date) AS first_order_date
    FROM delivery d
    JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
    WHERE po.store_id   = r.store_id
      AND d.product_id  = r.product_id
      AND po.order_date <= r.reported_at::DATE
      AND d.received_at >  r.reported_at
) oo ON TRUE;

CREATE UNIQUE INDEX ux_mv_stockout_restock ON mv_stockout_restock (oos_report_id);
CREATE INDEX ix_mv_stockout_restock_date   ON mv_stockout_restock (report_date, store_id);

-- Run after every ETL load (added as the last step of the pipeline,
-- next to the refresh of mv_sales_daily):
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_delivery_daily;
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_stockout_restock;


-- =====================================================================
-- B. ACCESS
-- =====================================================================
-- The group roles analyst and dashboard_read are created in
-- sales_cp5.sql. This file adds the delivery and stockout objects to
-- them, so access for the whole database is still managed in two groups.
--   analyst         read-only on delivery tables and views (ad-hoc SQL)
--   dashboard_read  read-only on the reporting layer only (Metabase)
-- Neither can INSERT, UPDATE or DELETE.
-- employee holds only an employee code and a store (no names), so
-- analysts can see it.

GRANT SELECT ON employee, purchase_order, delivery, oos_report, supplier,
               v_delivery_detail, v_entry_timeliness, v_supplier_lead_time,
               v_stockout_restock, mv_delivery_daily, mv_stockout_restock
      TO analyst;
GRANT SELECT ON mv_delivery_daily, mv_stockout_restock, supplier, product
      TO dashboard_read;

-- Receiving staff. Unlike sales, delivery rows are also written during
-- the day: the receiving app records each receipt when it is typed in.
-- The group role receiving_entry can add receipts and nothing else: no
-- UPDATE or DELETE, so a recorded receipt cannot be changed from the
-- store. The Checkpoint 3 triggers still check every new row (product
-- must belong to the order's supplier, employee must work at the
-- order's store, quantity must be a multiple of the case pack).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'receiving_entry') THEN
        CREATE ROLE receiving_entry NOLOGIN;
    END IF;
END $$;

-- The insert grant lists the columns staff may fill. entered_at is not
-- one of them, so it always takes its default (the database clock):
-- staff cannot backdate an entry, and the late-entry numbers on the
-- dashboard can be trusted.
GRANT USAGE ON SCHEMA public TO receiving_entry;
GRANT SELECT ON purchase_order, product, employee TO receiving_entry;
GRANT INSERT (purchase_order_id, product_id, quantity, employee_id, received_at)
      ON delivery TO receiving_entry;
GRANT USAGE ON SEQUENCE delivery_delivery_id_seq TO receiving_entry;

-- Example logins (one per store app; timeout as for analysts):
--   CREATE ROLE store1_receiving LOGIN PASSWORD '...' IN ROLE receiving_entry;
--   ALTER ROLE store1_receiving SET statement_timeout = '10s';


-- =====================================================================
-- C. ANALYST QUERY LIBRARY
-- One query per Checkpoint 2 requirement of Part 4. Analysts copy a
-- query and change the parameters marked  -- PARAM.
-- =====================================================================

-- ---------------------------------------------------------------------
-- D1. Delivery records: orders and delivery lines received per store
--     and supplier in the last N days, vs the N days before.
-- ---------------------------------------------------------------------
WITH params AS (SELECT 30 AS n_days),                         -- PARAM
ref AS (SELECT MAX(delivery_date) AS today FROM mv_delivery_daily),
win AS (
    SELECT m.store_id, m.supplier_id,
           SUM(m.orders) FILTER (WHERE m.delivery_date >  r.today - p.n_days)         AS orders_now,
           SUM(m.orders) FILTER (WHERE m.delivery_date <= r.today - p.n_days)         AS orders_prev,
           SUM(m.lines)  FILTER (WHERE m.delivery_date >  r.today - p.n_days)         AS lines_now
    FROM mv_delivery_daily m, ref r, params p
    WHERE m.delivery_date > r.today - 2 * p.n_days
    GROUP BY m.store_id, m.supplier_id
)
SELECT st.store_name,
       su.supplier_name,
       w.orders_now                                                AS orders_last_n_days,
       w.lines_now                                                 AS lines_last_n_days,
       ROUND(100.0 * (w.orders_now - w.orders_prev) / NULLIF(w.orders_prev, 0), 1)
                                                                   AS pct_change_vs_prior
FROM win w
JOIN store    st ON st.store_id    = w.store_id
JOIN supplier su ON su.supplier_id = w.supplier_id
WHERE st.store_name = 'Oakland'                                       -- PARAM (remove for all stores)
ORDER BY orders_last_n_days DESC;

-- ---------------------------------------------------------------------
-- D2. Receiving and data-entry timeliness: per employee, how long
--     receipts take to be typed in, and how many are entered more than
--     24 hours after the goods arrived. A late entry means the system
--     shows less stock than the store really has.
-- ---------------------------------------------------------------------
SELECT st.store_name,
       t.received_by,
       COUNT(*)                                                      AS lines_received,
       ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.entry_delay_hours)::NUMERIC, 2)
                                                                     AS median_delay_hours,
       COUNT(*) FILTER (WHERE t.is_late_entry)                       AS late_entries,
       ROUND(100.0 * COUNT(*) FILTER (WHERE t.is_late_entry) / COUNT(*), 2)
                                                                     AS pct_late
FROM v_delivery_detail t
JOIN store st ON st.store_id = t.store_id
WHERE t.delivery_date >= DATE '2025-01-01'                            -- PARAM
GROUP BY st.store_name, t.received_by
ORDER BY pct_late DESC;

-- ---------------------------------------------------------------------
-- D3. Supplier lead time and delivery activity: actual vs stated lead
--     time, share of lines later than stated, and orders per week.
-- ---------------------------------------------------------------------
SELECT su.supplier_name,
       su.lead_time_days                                              AS stated_lead_days,
       SUM(m.orders)                                                  AS orders,
       ROUND(SUM(m.orders) / ((MAX(m.delivery_date) - MIN(m.delivery_date) + 1) / 7.0), 1)
                                                                      AS orders_per_week,
       ROUND(SUM(m.actual_lead_days_sum) / SUM(m.lines), 2)           AS avg_actual_lead_days,
       ROUND(100.0 * SUM(m.lines_later_than_stated) / SUM(m.lines), 2)
                                                                      AS pct_lines_late
FROM mv_delivery_daily m
JOIN supplier su ON su.supplier_id = m.supplier_id
WHERE m.delivery_date >= DATE '2025-01-01'                            -- PARAM
GROUP BY su.supplier_name, su.lead_time_days
ORDER BY pct_lines_late DESC, orders DESC;

-- ---------------------------------------------------------------------
-- D4. Stockout causes: out-of-stock reports by cause, with the median
--     hours until the next delivery reached the store. For
--     received_not_entered the goods were already in the store, so the
--     wait for the next delivery does not apply and is left empty.
-- ---------------------------------------------------------------------
SELECT s.stockout_cause,
       COUNT(*)                                                        AS reports,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1)              AS pct_of_reports,
       ROUND((PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY s.hours_to_restock)
              FILTER (WHERE s.stockout_cause <> 'received_not_entered'))::NUMERIC, 1)
                                                                       AS median_hours_to_restock
FROM mv_stockout_restock s
WHERE s.report_date >= DATE '2025-01-01'                               -- PARAM
GROUP BY s.stockout_cause
ORDER BY reports DESC;


-- #####################################################################
-- PART 3: INVENTORY & STOCK (Kaiwen Yao)
-- #####################################################################

-- =====================================================================
-- APAN5310 - Group 5 - Project Checkpoint 5
-- ABC Foodmart: Customer Interaction, Part 3: Inventory & Stock
-- (Kaiwen Yao)
-- Target: PostgreSQL 14+
--
-- RUN AFTER: sql/01-03 (schema), abc_foodmart_etl.py (data) and
-- sales_cp5.sql (creates the shared group roles analyst and
-- dashboard_read; this file only adds grants to them).
--
-- Contents
--   A. Analyst view: latest stock status without the window-function
--      boilerplate (the two Checkpoint 3 views are reused as they are)
--   B. Reporting layer: one materialized view for dashboards
--   C. Access: read-only grants for analysts and the dashboard account,
--      and an insert-only role for store counting staff (planned)
--   D. Analyst query library: one query per Section 3 requirement of
--      Checkpoint 2 (real-time tracking, low-stock alerts,
--      replenishment, loss / waste tracking, multi-store analysis,
--      plus inventory turnover)
--
-- "Today" in this file is the last date in the data (2025-12-31), not
-- CURRENT_DATE: the dataset ends in December 2025, so CURRENT_DATE
-- would return empty "latest snapshot" results.
-- =====================================================================


-- =====================================================================
-- A. ANALYST VIEW
-- =====================================================================
-- inventory_replenishment (Checkpoint 3) already returns one row per
-- store x product for the latest snapshot, with the derived reorder
-- point (CEIL(base_demand x lead_time_days)), the suggested order
-- quantity and the low_stock flag. This view adds the two fields
-- analysts ask for next -- days of cover and the zero-stock flag --
-- so the library queries below stay short.

DROP VIEW IF EXISTS v_inventory_status;

CREATE VIEW v_inventory_status AS
SELECT r.snapshot_date,
       r.store_id,
       r.product_id,
       r.on_hand_system,
       r.base_demand,
       r.lead_time_days,
       r.reorder_point,
       r.suggested_order_qty,
       r.low_stock,
       (r.on_hand_system = 0)                          AS out_of_stock,
       ROUND(r.on_hand_system / NULLIF(r.base_demand, 0), 2)
                                                       AS days_of_cover
FROM inventory_replenishment r;


-- =====================================================================
-- B. REPORTING LAYER (for executive dashboards)
-- =====================================================================
-- The executive inventory page asks the same questions on every load
-- (how much stock, how much of it low or zero, per day, store and
-- category). Computing them from inventory_snapshot scans 350,880
-- rows and joins product for the category on every page load. This
-- view stores the answer once per day, store and category
-- (58,480 rows = 731 days x 8 stores x 10 categories) and is
-- refreshed by the ETL after each load, together with Fan's
-- mv_sales_daily.

DROP MATERIALIZED VIEW IF EXISTS mv_inventory_daily;

CREATE MATERIALIZED VIEW mv_inventory_daily AS
SELECT i.snapshot_date,
       i.store_id,
       p.category_id,
       ROUND(AVG(i.on_hand_system), 2)                       AS avg_on_hand,
       SUM(i.on_hand_system)                                 AS total_on_hand,
       COUNT(*) FILTER (WHERE i.on_hand_system = 0)          AS zero_stock_pairs,
       COUNT(*) FILTER (
           WHERE i.on_hand_system
                 < CEIL(p.base_demand * s.lead_time_days))   AS low_stock_pairs,
       COUNT(*)                                              AS pairs
FROM inventory_snapshot i
JOIN product  p USING (product_id)
JOIN supplier s USING (supplier_id)
GROUP BY i.snapshot_date, i.store_id, p.category_id;

-- A unique index lets the view be refreshed CONCURRENTLY, so dashboards
-- keep reading the old data while the new data is computed.
CREATE UNIQUE INDEX ux_mv_inventory_daily
    ON mv_inventory_daily (snapshot_date, store_id, category_id);
CREATE INDEX ix_mv_inventory_daily_store
    ON mv_inventory_daily (store_id, snapshot_date);

-- Run after every ETL load (added as the last step of the pipeline):
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_inventory_daily;


-- =====================================================================
-- C. ACCESS
-- =====================================================================
-- The same two group roles as the sales part (sales_cp5.sql).
--   analyst         read-only on the inventory tables and views
--   dashboard_read  read-only on the reporting layer only (Metabase)
-- Neither can INSERT, UPDATE or DELETE. Inventory history is changed
-- only by the ETL account, through the Checkpoint 4 load.
--
-- A third role is PLANNED for live operations, on the same pattern as
-- Ce Zhang's receiving_entry: store staff who take the weekly physical
-- counts would insert stock_count rows through a form, with no UPDATE
-- or DELETE. It is not created yet, because in the current data the
-- counts arrive as files and are loaded by the ETL.

GRANT USAGE ON SCHEMA public TO analyst, dashboard_read;
GRANT SELECT ON inventory_snapshot, stock_count, stock_audit,
                inventory_movement,
                inventory_replenishment, inventory_loss_analysis,
                v_inventory_status, mv_inventory_daily,
                store, product, category, supplier
      TO analyst;
GRANT SELECT ON mv_inventory_daily, v_inventory_status,
                store, category
      TO dashboard_read;
-- v_inventory_status reads inventory_replenishment as the view owner,
-- so dashboard_read needs no access to inventory_snapshot itself.

-- Example login for one analyst (same rule as the sales part):
--   CREATE ROLE jane_analyst LOGIN PASSWORD '...' IN ROLE analyst;
--   ALTER ROLE jane_analyst SET statement_timeout = '60s';


-- =====================================================================
-- D. ANALYST QUERY LIBRARY
-- One query per Section 3 requirement. Analysts copy a query and
-- change the parameters marked  -- PARAM.
-- =====================================================================

-- ---------------------------------------------------------------------
-- I1. Low-stock alerts and replenishment: every store x product pair
--     below its reorder point on the latest snapshot, worst first,
--     with the suggested order quantity from Checkpoint 3.
--     Result on our data (2025-12-31): 158 of 480 pairs are below
--     their reorder point and 6 are at zero; Erie Bayfront has the
--     most pairs below the point (26 of 60), Cranberry the fewest (14).
-- ---------------------------------------------------------------------
SELECT st.store_name,
       p.product_name,
       v.on_hand_system,
       v.reorder_point,
       v.suggested_order_qty,
       v.days_of_cover
FROM v_inventory_status v
JOIN store   st USING (store_id)
JOIN product p  USING (product_id)
WHERE v.low_stock
ORDER BY v.days_of_cover, st.store_name, p.product_name;

-- ---------------------------------------------------------------------
-- I2. Current stock status and days of cover: how long the stock on
--     hand lasts at the product's base daily demand.
--     Result on our data (2025-12-31): median cover is 2.7 days and
--     47 of 480 pairs hold less than one day of cover.
-- ---------------------------------------------------------------------
SELECT st.store_name,
       COUNT(*)                                            AS pairs,
       COUNT(*) FILTER (WHERE v.out_of_stock)              AS pairs_at_zero,
       COUNT(*) FILTER (WHERE v.days_of_cover < 1)         AS pairs_under_1_day,
       ROUND(AVG(v.days_of_cover), 2)                      AS avg_days_of_cover
FROM v_inventory_status v
JOIN store st USING (store_id)
GROUP BY st.store_name
ORDER BY pairs_under_1_day DESC;

-- ---------------------------------------------------------------------
-- I3. Inventory turnover, 2025: units sold divided by average on-hand,
--     per store x product. The dataset has selling prices only and no
--     cost price, so turnover is measured in units, not in money.
--     Result on our data: the median pair turns about 149 times a
--     year; Tomato Soup turns fastest (391 times at Monroeville) and
--     Refill Olive Oil slowest (about 41-57 times, by store).
-- ---------------------------------------------------------------------
WITH params AS (SELECT 2025 AS yr),                         -- PARAM
avg_inv AS (
    SELECT store_id, product_id, AVG(on_hand_system) AS avg_on_hand
    FROM inventory_snapshot, params
    WHERE EXTRACT(YEAR FROM snapshot_date) = params.yr
    GROUP BY store_id, product_id
),
units AS (
    SELECT store_id, product_id, SUM(quantity) AS units_sold
    FROM daily_sales, params
    WHERE EXTRACT(YEAR FROM sale_date) = params.yr
    GROUP BY store_id, product_id
)
SELECT st.store_name,
       p.product_name,
       ROUND(u.units_sold, 0)                                AS units_sold,
       ROUND(a.avg_on_hand, 1)                               AS avg_on_hand,
       ROUND(u.units_sold / NULLIF(a.avg_on_hand, 0), 1)     AS turnover
FROM units u
JOIN avg_inv a USING (store_id, product_id)
JOIN store   st USING (store_id)
JOIN product p  USING (product_id)
ORDER BY turnover DESC;

-- ---------------------------------------------------------------------
-- I4. Inventory loss and waste: audit discrepancies per store, split
--     into shortfall (counted more than the audit found) and overage.
--     Result on our data: of 998 audits, 308 differ -- 144 shortfall
--     rows totalling 127.4 units and 164 overage rows totalling
--     157.4 units, a net of +30.0 units. Cleveland Flats has the
--     largest absolute discrepancy (47.0 units).
-- ---------------------------------------------------------------------
SELECT st.store_name,
       COUNT(*)                                              AS audits,
       COUNT(*) FILTER (WHERE l.discrepancy_qty <> 0)        AS audits_differing,
       ROUND(SUM(-l.discrepancy_qty)
             FILTER (WHERE l.discrepancy_qty < 0), 1)        AS shortfall_units,
       ROUND(SUM(l.discrepancy_qty)
             FILTER (WHERE l.discrepancy_qty > 0), 1)        AS overage_units,
       ROUND(SUM(ABS(l.discrepancy_qty)), 1)                 AS absolute_discrepancy
FROM inventory_loss_analysis l
JOIN store st USING (store_id)
GROUP BY st.store_name
ORDER BY absolute_discrepancy DESC;

-- ---------------------------------------------------------------------
-- I5. Multi-store analysis and count reliability: zero-stock
--     store-days per product across all stores, and whether the
--     weekly physical counts agree with the system snapshot.
--     Result on our data: 3,882 zero-stock store-days in 2024-2025,
--     led by Tomato Soup (758); the weekly counts match the system
--     quantity on all 49,920 count rows of the clean data, so
--     discrepancies surface only at audit (query I4).
-- ---------------------------------------------------------------------
SELECT p.product_name,
       COUNT(*) FILTER (WHERE i.on_hand_system = 0)          AS zero_stock_store_days
FROM inventory_snapshot i
JOIN product p USING (product_id)
GROUP BY p.product_name
ORDER BY zero_stock_store_days DESC
LIMIT 10;                                                    -- PARAM

SELECT COUNT(*)                                              AS count_rows,
       COUNT(*) FILTER (
           WHERE c.counted_qty <> i.on_hand_system)          AS rows_differing_from_system
FROM stock_count c
JOIN inventory_snapshot i
  ON i.snapshot_date = c.count_date
 AND i.store_id      = c.store_id
 AND i.product_id    = c.product_id;


-- #####################################################################
-- GROUP ADDITIONS
-- #####################################################################

-- =====================================================================
-- GROUP ADDITIONS (all members)
-- Run last, after Parts 1-4 above.
--
-- Contents
--   G1. Dashboard views: five cards on the draft dashboards read tables
--       that dashboard_read is not allowed to see (sales_with_revenue,
--       inventory_snapshot, daily_sales, inventory_loss_analysis).
--       These small views return only the summary each card needs. A
--       view runs with its owner's rights, so dashboard_read can read the
--       view without being given the tables underneath.
--   G2. Access summary: what each group role can do after all four parts
--   G3. Refresh order used by the ETL (abc_foodmart_etl.py, last step)
-- =====================================================================


-- ---------------------------------------------------------------------
-- G1. DASHBOARD VIEWS
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_dash_promo_lift, v_dash_zero_stock_days,
                    v_dash_turnover, v_dash_audit_by_store;

-- Sales page: promotion lift by category (Fan Yang's card).
CREATE VIEW v_dash_promo_lift AS
SELECT c.category_name,
       100 * (AVG(s.quantity) FILTER (WHERE s.is_promo)
              / AVG(s.quantity) FILTER (WHERE NOT s.is_promo) - 1) AS unit_lift,
       100 * (AVG(s.revenue)  FILTER (WHERE s.is_promo)
              / AVG(s.revenue)  FILTER (WHERE NOT s.is_promo) - 1) AS rev_lift
FROM sales_with_revenue s
JOIN category c USING (category_id)
GROUP BY c.category_name;

-- Inventory page: zero-stock store-days per product and year
-- (Kaiwen Yao's card; the same chart was on the sales page too, so the
-- combined dashboard shows it once, on the inventory tab).
CREATE VIEW v_dash_zero_stock_days AS
SELECT EXTRACT(YEAR FROM i.snapshot_date)::INT AS yr,
       p.product_name,
       COUNT(*)                                 AS zero_days
FROM inventory_snapshot i
JOIN product p USING (product_id)
WHERE i.on_hand_system = 0
GROUP BY 1, 2;

-- Inventory page: turnover per store x product and year (units sold /
-- average on hand), the same formula as query I3.
CREATE VIEW v_dash_turnover AS
WITH a AS (
    SELECT store_id, product_id, EXTRACT(YEAR FROM snapshot_date)::INT AS yr,
           AVG(on_hand_system) AS avg_on_hand
    FROM inventory_snapshot GROUP BY 1, 2, 3),
u AS (
    SELECT store_id, product_id, EXTRACT(YEAR FROM sale_date)::INT AS yr,
           SUM(quantity) AS units_sold
    FROM daily_sales GROUP BY 1, 2, 3)
SELECT u.store_id, u.product_id, u.yr, u.units_sold, a.avg_on_hand,
       u.units_sold / NULLIF(a.avg_on_hand, 0) AS turnover
FROM u JOIN a USING (store_id, product_id, yr);

-- Inventory page: audit discrepancy per store (the same split as I4).
CREATE VIEW v_dash_audit_by_store AS
SELECT store_id,
       COUNT(*)                                                AS audits,
       COUNT(*) FILTER (WHERE discrepancy_qty <> 0)            AS audits_differing,
       COALESCE(SUM(-discrepancy_qty) FILTER (WHERE discrepancy_qty < 0), 0) AS shortfall_units,
       COALESCE(SUM(discrepancy_qty)  FILTER (WHERE discrepancy_qty > 0), 0) AS overage_units,
       SUM(ABS(discrepancy_qty))                               AS absolute_discrepancy
FROM inventory_loss_analysis
GROUP BY store_id;

GRANT SELECT ON v_dash_promo_lift, v_dash_zero_stock_days,
                v_dash_turnover, v_dash_audit_by_store
      TO dashboard_read, analyst;


-- ---------------------------------------------------------------------
-- G2. ACCESS SUMMARY (after Parts 1-4 and G1)
-- ---------------------------------------------------------------------
--   analyst          SELECT on every table and view of the four parts,
--                    including delivery and employee (Part 4: employee
--                    holds only a code and a store, no names). No
--                    INSERT, UPDATE or DELETE anywhere.
--   dashboard_read   SELECT on the five materialized views, the G1
--                    views, v_store_directory, v_product_catalog,
--                    v_inventory_status and the label tables store,
--                    product, category and supplier. Cannot read
--                    daily_sales, inventory_snapshot, delivery,
--                    employee or any other raw table.
--   receiving_entry  INSERT on chosen delivery columns only (Part 4);
--                    entered_at always takes the database clock.
--   ETL owner        the only account that loads or changes data.
--
-- Check it yourself:
--   SELECT table_name, privilege_type FROM information_schema.role_table_grants
--   WHERE grantee = 'dashboard_read' ORDER BY 1;


-- ---------------------------------------------------------------------
-- G3. REFRESH AFTER EVERY LOAD
-- ---------------------------------------------------------------------
-- abc_foodmart_etl.py runs these as its last step (about 4 s in total).
-- CONCURRENTLY lets the dashboard keep reading while each view rebuilds.
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_shelf_productivity;  -- Part 1
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_sales_daily;         -- Part 2
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_delivery_daily;      -- Part 4
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_stockout_restock;    -- Part 4
--   REFRESH MATERIALIZED VIEW CONCURRENTLY mv_inventory_daily;     -- Part 3
