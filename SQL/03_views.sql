-- =====================================================================
-- APAN5310 - Group 5 - ABC Foodmart Database
-- 03_views.sql : the analysis views from Checkpoint 3 (one or more per
-- business requirement)
-- Run after 01_tables.sql and 02_triggers.sql. Safe to re-run, but it
-- drops the views with CASCADE, so run 04_reporting_layer.sql again
-- afterwards (the materialized views are built on these views).
--
-- Because the tables are normalized, derived values such as revenue,
-- reorder point or lead time are not stored. These views compute them
-- from the stored facts, so they are always in step with the data.
--   Part 1  v_store_assortment
--   Part 2  sales_with_revenue
--   Part 3  inventory_replenishment, inventory_loss_analysis
--   Part 4  v_delivery_detail, v_entry_timeliness, v_supplier_lead_time,
--           v_stockout_restock
-- =====================================================================

BEGIN;

DROP VIEW IF EXISTS v_store_assortment, sales_with_revenue,
                    inventory_replenishment, inventory_loss_analysis,
                    v_stockout_restock, v_supplier_lead_time,
                    v_entry_timeliness, v_delivery_detail CASCADE;


-- #####################################################################
-- PART 1: STORE & MASTER DATA (Qingchuan Lu)
-- #####################################################################

-- Product assortment and shelf space per store and category
-- (master-data requirements 4 and 5).
CREATE VIEW v_store_assortment AS
SELECT s.store_id,
       s.store_name,
       s.region,
       c.category_name,
       COUNT(*)                 AS products_carried,
       SUM(pl.shelf_volume_l)   AS shelf_volume_l,
       ROUND(100.0 * SUM(pl.shelf_volume_l)
             / SUM(SUM(pl.shelf_volume_l)) OVER (PARTITION BY s.store_id), 1)
                                AS pct_of_store_shelf
FROM planogram pl
JOIN store    s USING (store_id)
JOIN product  p USING (product_id)
JOIN category c USING (category_id)
GROUP BY s.store_id, s.store_name, s.region, c.category_name;

-- #####################################################################
-- PART 2: SALES & DEMAND (Fan Yang)
-- #####################################################################

-- Sales with the price actually charged and revenue. Rebuilds the
-- unit_price and revenue columns that are not stored. The LEFT JOIN keeps
-- non-promotion days, where promo_price is NULL and COALESCE falls back
-- to the list price. All sales queries and the dashboard use this view.
CREATE VIEW sales_with_revenue AS
SELECT ds.sale_date,
       ds.store_id,
       ds.product_id,
       p.category_id,
       ds.quantity,
       p.unit_price                                        AS list_price,
       pr.promo_price,
       (pr.promo_price IS NOT NULL)                        AS is_promo,
       COALESCE(pr.promo_price, p.unit_price)              AS price_charged,
       ROUND(ds.quantity * COALESCE(pr.promo_price, p.unit_price), 2)
                                                           AS revenue
FROM daily_sales ds
JOIN product        p  ON p.product_id = ds.product_id
LEFT JOIN promotion pr ON pr.product_id = ds.product_id
                      AND pr.promo_date = ds.sale_date;

-- #####################################################################
-- PART 3: INVENTORY & STOCK (Kaiwen Yao)
-- #####################################################################

-- Latest stock per store x product with the reorder point
-- (base daily demand x supplier lead time, a simplified rule without
-- safety stock), the suggested order quantity and a low-stock flag.
CREATE VIEW inventory_replenishment AS
WITH latest AS (
 SELECT i.*,
   ROW_NUMBER() OVER (PARTITION BY store_id, product_id
                      ORDER BY snapshot_date DESC) AS rn
 FROM inventory_snapshot i
)
SELECT l.snapshot_date, l.store_id, l.product_id, l.on_hand_system,
       p.base_demand, s.lead_time_days,
       CEIL(p.base_demand * s.lead_time_days) AS reorder_point,
       GREATEST(0, CEIL(p.base_demand * s.lead_time_days)
                   - l.on_hand_system) AS suggested_order_qty,
       (l.on_hand_system < CEIL(p.base_demand * s.lead_time_days)) AS low_stock
FROM latest l
JOIN product p ON p.product_id = l.product_id
JOIN supplier s ON s.supplier_id = p.supplier_id
WHERE l.rn = 1;

-- Audit discrepancies: audited minus counted quantity.
CREATE VIEW inventory_loss_analysis AS
SELECT a.audit_date, a.store_id, a.product_id,
       a.counted_qty, a.audited_qty,
       a.audited_qty - a.counted_qty AS discrepancy_qty,
       ABS(a.audited_qty - a.counted_qty) AS absolute_discrepancy_qty
FROM stock_audit a;

-- #####################################################################
-- PART 4: DELIVERY & STOCKOUT (Ce Zhang)
-- #####################################################################

-- Requirement 1: delivery records.
-- Rebuilds the flat layout of deliveries.csv and adds the derived
-- measures used by the other views. A receipt entered more than 24 hours
-- after the goods arrived is flagged as late.
CREATE VIEW v_delivery_detail AS
SELECT d.delivery_id,
       d.purchase_order_id,
       po.order_date,
       d.received_at::DATE                           AS delivery_date,
       po.supplier_id,
       po.store_id,
       d.product_id,
       p.category_id,
       d.quantity,
       p.unit,
       d.employee_id,
       e.employee_code                               AS received_by,
       d.received_at,
       d.entered_at,
       d.received_at::DATE - po.order_date           AS actual_lead_days,
       s.lead_time_days                              AS stated_lead_days,
       ROUND(EXTRACT(EPOCH FROM d.entered_at - d.received_at) / 3600, 2)
                                                     AS entry_delay_hours,
       (d.entered_at - d.received_at > INTERVAL '24 hours')
                                                     AS is_late_entry
FROM delivery d
JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
JOIN product        p  ON p.product_id         = d.product_id
JOIN supplier       s  ON s.supplier_id        = po.supplier_id
JOIN employee       e  ON e.employee_id        = d.employee_id;

-- Requirement 2: receiving and data-entry timeliness by employee and store.
CREATE VIEW v_entry_timeliness AS
SELECT store_id,
       employee_id,
       received_by,
       COUNT(*)                                             AS deliveries_received,
       ROUND(AVG(entry_delay_hours), 2)                     AS avg_entry_delay_hours,
       MAX(entry_delay_hours)                               AS max_entry_delay_hours,
       COUNT(*) FILTER (WHERE is_late_entry)                AS late_entries,
       ROUND(100.0 * COUNT(*) FILTER (WHERE is_late_entry) / COUNT(*), 2)
                                                            AS pct_late_entries
FROM v_delivery_detail
GROUP BY store_id, employee_id, received_by;

-- Requirement 3: vendor actual lead time against stated lead time, with
-- delivery frequency. (Volume by store and category is a GROUP BY on
-- v_delivery_detail; quantities are not summed here because a supplier's
-- products can be sold in different units.)
CREATE VIEW v_supplier_lead_time AS
SELECT s.supplier_id,
       s.supplier_name,
       s.lead_time_days                                     AS stated_lead_days,
       COUNT(DISTINCT dd.purchase_order_id)                 AS orders_delivered,
       COUNT(dd.delivery_id)                                AS delivery_lines,
       ROUND(AVG(dd.actual_lead_days), 2)                   AS avg_actual_lead_days,
       MAX(dd.actual_lead_days)                             AS max_actual_lead_days,
       COUNT(*) FILTER (WHERE dd.actual_lead_days > s.lead_time_days)
                                                            AS lines_later_than_stated
FROM supplier s
LEFT JOIN v_delivery_detail dd ON dd.supplier_id = s.supplier_id
GROUP BY s.supplier_id, s.supplier_name, s.lead_time_days;

-- Requirement 4: stockout causes.
-- For every out-of-stock report: the product's supplier and stated lead
-- time, the last delivery before the report and the next delivery after
-- it, and how many hours the shelf waited for that next delivery.
-- next_* columns are NULL if no delivery has arrived since the report.
CREATE VIEW v_stockout_restock AS
SELECT o.oos_report_id,
       o.store_id,
       o.product_id,
       p.supplier_id,
       s.lead_time_days                              AS stated_lead_days,
       o.reported_at,
       prev.received_at                              AS last_delivery_at,
       nxt.delivery_id                               AS next_delivery_id,
       nxt.received_at                               AS next_delivery_at,
       ROUND(EXTRACT(EPOCH FROM nxt.received_at - o.reported_at) / 3600, 2)
                                                     AS hours_to_restock
FROM oos_report o
JOIN product  p ON p.product_id  = o.product_id
JOIN supplier s ON s.supplier_id = p.supplier_id
LEFT JOIN LATERAL (
    SELECT d.received_at
    FROM delivery d
    JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
    WHERE d.product_id = o.product_id
      AND po.store_id  = o.store_id
      AND d.received_at <= o.reported_at
    ORDER BY d.received_at DESC
    LIMIT 1
) prev ON TRUE
LEFT JOIN LATERAL (
    SELECT d.delivery_id, d.received_at
    FROM delivery d
    JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
    WHERE d.product_id = o.product_id
      AND po.store_id  = o.store_id
      AND d.received_at > o.reported_at
    ORDER BY d.received_at
    LIMIT 1
) nxt ON TRUE;

COMMIT;
