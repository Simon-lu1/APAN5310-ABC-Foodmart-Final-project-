-- =====================================================================
-- APAN5310 - Group 5 - ABC Foodmart Database
-- 02_triggers.sql : business rules that a CHECK constraint cannot express
-- Run after 01_tables.sql. Safe to re-run.
--
-- A CHECK constraint can only look at the row being written. Every rule
-- here compares the new row with a value in ANOTHER table (or with other
-- rows), so it is written as a BEFORE INSERT/UPDATE trigger that raises
-- an error and stops the write. 9 triggers, 7 functions, at least one
-- per module:
--
--   Part  Trigger                         Table               Rule
--   1     trg_planogram_capacity          planogram           store shelf capacity
--   1     trg_product_trim                product             trim names
--   1     trg_supplier_trim               supplier            trim names
--   1     trg_store_trim                  store               trim names
--   2     trg_promotion_price             promotion           promo below list price
--   2     trg_daily_sales_opening         daily_sales         no sales before opening
--   3     trg_validate_receipt_movement   inventory_movement  receipt matches delivery
--   4     trg_purchase_order_check        purchase_order      order date / frozen order
--   4     trg_delivery_check              delivery            five delivery rules
-- =====================================================================

BEGIN;


-- #####################################################################
-- PART 1: STORE & MASTER DATA (Qingchuan Lu)
-- #####################################################################

-- 1. Shelf space cannot exceed what the store can physically hold.
--    Assumption: the total shelf volume of a store is at most
--    size_sqm x 1000 litres (1 m3 of shelving per m2 of floor area).
CREATE OR REPLACE FUNCTION fn_check_shelf_capacity() RETURNS trigger AS $$
DECLARE
    v_total     NUMERIC;
    v_capacity  NUMERIC;
BEGIN
    SELECT COALESCE(SUM(shelf_volume_l), 0) INTO v_total
    FROM planogram
    WHERE store_id = NEW.store_id
      AND product_id <> NEW.product_id;

    SELECT size_sqm * 1000 INTO v_capacity FROM store WHERE store_id = NEW.store_id;

    IF v_total + NEW.shelf_volume_l > v_capacity THEN
        RAISE EXCEPTION 'store %: total shelf volume % L would exceed capacity % L',
            NEW.store_id, v_total + NEW.shelf_volume_l, v_capacity;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_planogram_capacity ON planogram;
CREATE TRIGGER trg_planogram_capacity
    BEFORE INSERT OR UPDATE ON planogram
    FOR EACH ROW EXECUTE FUNCTION fn_check_shelf_capacity();

-- 2. Clean up names typed by hand: trim spaces so that 'Banana ' and
--    'Banana' cannot become two different records (the UNIQUE keys on
--    store_name and supplier_name then catch the duplicate).
CREATE OR REPLACE FUNCTION fn_trim_name() RETURNS trigger AS $$
BEGIN
    IF TG_TABLE_NAME = 'product' THEN
        NEW.product_name := BTRIM(NEW.product_name);
    ELSIF TG_TABLE_NAME = 'supplier' THEN
        NEW.supplier_name := BTRIM(NEW.supplier_name);
    ELSIF TG_TABLE_NAME = 'store' THEN
        NEW.store_name := BTRIM(NEW.store_name);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_product_trim  ON product;
DROP TRIGGER IF EXISTS trg_supplier_trim ON supplier;
DROP TRIGGER IF EXISTS trg_store_trim    ON store;
CREATE TRIGGER trg_product_trim  BEFORE INSERT OR UPDATE ON product
    FOR EACH ROW EXECUTE FUNCTION fn_trim_name();
CREATE TRIGGER trg_supplier_trim BEFORE INSERT OR UPDATE ON supplier
    FOR EACH ROW EXECUTE FUNCTION fn_trim_name();
CREATE TRIGGER trg_store_trim    BEFORE INSERT OR UPDATE ON store
    FOR EACH ROW EXECUTE FUNCTION fn_trim_name();


-- #####################################################################
-- PART 2: SALES & DEMAND (Fan Yang)
-- #####################################################################

-- 3. A promotion price must be lower than the product's list price;
--    otherwise it is not a promotion. An equal price is also rejected.
--    A missing product is left to the foreign key.
CREATE OR REPLACE FUNCTION fn_check_promo_price() RETURNS trigger AS $$
DECLARE
    v_list_price  NUMERIC(8,2);
BEGIN
    SELECT unit_price INTO v_list_price
    FROM product
    WHERE product_id = NEW.product_id;

    IF NEW.promo_price >= v_list_price THEN
        RAISE EXCEPTION 'product %: promo_price % must be lower than list price %',
            NEW.product_id, NEW.promo_price, v_list_price;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_promotion_price ON promotion;
CREATE TRIGGER trg_promotion_price
    BEFORE INSERT OR UPDATE ON promotion
    FOR EACH ROW EXECUTE FUNCTION fn_check_promo_price();

-- 4. A store cannot record sales before it opened.
CREATE OR REPLACE FUNCTION fn_check_sale_after_opening() RETURNS trigger AS $$
DECLARE
    v_opened  DATE;
BEGIN
    SELECT opened_date INTO v_opened
    FROM store
    WHERE store_id = NEW.store_id;

    IF NEW.sale_date < v_opened THEN
        RAISE EXCEPTION 'store %: sale_date % is before the store opened (%)',
            NEW.store_id, NEW.sale_date, v_opened;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_daily_sales_opening ON daily_sales;
CREATE TRIGGER trg_daily_sales_opening
    BEFORE INSERT OR UPDATE OF sale_date, store_id ON daily_sales
    FOR EACH ROW EXECUTE FUNCTION fn_check_sale_after_opening();


-- #####################################################################
-- PART 3: INVENTORY & STOCK (Kaiwen Yao)
-- #####################################################################

-- 5. A RECEIPT movement must match the store and product of the
--    delivery it points to (the store comes from the delivery's
--    purchase order).
CREATE OR REPLACE FUNCTION fn_validate_receipt_movement() RETURNS trigger AS $$
DECLARE
    v_store    INT;
    v_product  INT;
BEGIN
    IF NEW.movement_type = 'RECEIPT' THEN
        SELECT po.store_id, d.product_id INTO v_store, v_product
        FROM delivery d
        JOIN purchase_order po ON po.purchase_order_id = d.purchase_order_id
        WHERE d.delivery_id = NEW.delivery_id;

        IF v_store IS DISTINCT FROM NEW.store_id
           OR v_product IS DISTINCT FROM NEW.product_id THEN
            RAISE EXCEPTION 'Receipt movement must match delivery store/product';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_validate_receipt_movement ON inventory_movement;
CREATE TRIGGER trg_validate_receipt_movement
    BEFORE INSERT OR UPDATE OF movement_type, delivery_id, store_id, product_id
    ON inventory_movement
    FOR EACH ROW EXECUTE FUNCTION fn_validate_receipt_movement();


-- #####################################################################
-- PART 4: DELIVERY & STOCKOUT (Ce Zhang)
-- #####################################################################

-- 6. purchase_order rules
--    a) An order cannot be dated before the store opened.
--    b) Once deliveries are recorded, the supplier and store of the order
--       are frozen and the order date cannot move past a receipt;
--       otherwise the checks already made on its delivery lines
--       (rule 7) would silently stop being true.
CREATE OR REPLACE FUNCTION fn_check_purchase_order() RETURNS trigger AS $$
DECLARE
    v_opened          DATE;
    v_first_received  TIMESTAMP;
BEGIN
    SELECT opened_date INTO v_opened FROM store WHERE store_id = NEW.store_id;

    IF NEW.order_date < v_opened THEN
        RAISE EXCEPTION 'store %: order_date % is before the store opened (%)',
            NEW.store_id, NEW.order_date, v_opened;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        SELECT MIN(received_at) INTO v_first_received
        FROM delivery
        WHERE purchase_order_id = OLD.purchase_order_id;

        IF v_first_received IS NOT NULL THEN
            IF NEW.supplier_id <> OLD.supplier_id OR NEW.store_id <> OLD.store_id THEN
                RAISE EXCEPTION 'purchase order %: supplier and store cannot change after deliveries are recorded',
                    OLD.purchase_order_id;
            END IF;
            IF NEW.order_date > v_first_received::DATE THEN
                RAISE EXCEPTION 'purchase order %: order_date % is after its first receipt (%)',
                    OLD.purchase_order_id, NEW.order_date, v_first_received;
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_purchase_order_check ON purchase_order;
CREATE TRIGGER trg_purchase_order_check
    BEFORE INSERT OR UPDATE ON purchase_order
    FOR EACH ROW EXECUTE FUNCTION fn_check_purchase_order();

-- 7. delivery rules (a missing parent row is left to the foreign keys)
--    a) The product must be supplied by the supplier of the order.
--    b) The store of the order must carry the product (planogram row).
--    c) The receiving employee must work at the store of the order.
--    d) Goods cannot be received before they were ordered.
--    e) Suppliers ship full cases only: quantity must be a whole
--       multiple of product.case_pack (skipped if case_pack is unknown).
--    All 198,421 rows of the dataset satisfy these five rules.
CREATE OR REPLACE FUNCTION fn_check_delivery() RETURNS trigger AS $$
DECLARE
    v_po_supplier    INT;
    v_po_store       INT;
    v_order_date     DATE;
    v_prod_supplier  INT;
    v_case_pack      SMALLINT;
    v_emp_store      INT;
BEGIN
    SELECT supplier_id, store_id, order_date
      INTO v_po_supplier, v_po_store, v_order_date
    FROM purchase_order
    WHERE purchase_order_id = NEW.purchase_order_id;

    SELECT supplier_id, case_pack INTO v_prod_supplier, v_case_pack
    FROM product
    WHERE product_id = NEW.product_id;

    SELECT store_id INTO v_emp_store
    FROM employee
    WHERE employee_id = NEW.employee_id;

    IF v_prod_supplier <> v_po_supplier THEN
        RAISE EXCEPTION 'delivery: product % is supplied by supplier %, but purchase order % belongs to supplier %',
            NEW.product_id, v_prod_supplier, NEW.purchase_order_id, v_po_supplier;
    END IF;

    IF v_po_store IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM planogram
           WHERE store_id = v_po_store AND product_id = NEW.product_id) THEN
        RAISE EXCEPTION 'delivery: store % does not carry product % (no planogram row)',
            v_po_store, NEW.product_id;
    END IF;

    IF v_emp_store <> v_po_store THEN
        RAISE EXCEPTION 'delivery: employee % works at store %, but purchase order % is for store %',
            NEW.employee_id, v_emp_store, NEW.purchase_order_id, v_po_store;
    END IF;

    IF NEW.received_at::DATE < v_order_date THEN
        RAISE EXCEPTION 'delivery: received_at % is before the order date %',
            NEW.received_at, v_order_date;
    END IF;

    IF v_case_pack IS NOT NULL AND MOD(NEW.quantity, v_case_pack) <> 0 THEN
        RAISE EXCEPTION 'delivery: quantity % of product % is not a multiple of its case pack (%)',
            NEW.quantity, NEW.product_id, v_case_pack;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_delivery_check ON delivery;
CREATE TRIGGER trg_delivery_check
    BEFORE INSERT OR UPDATE ON delivery
    FOR EACH ROW EXECUTE FUNCTION fn_check_delivery();

COMMIT;
