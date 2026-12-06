"""ABC Foodmart - Group 5 - Checkpoint 4 (refresh step added in Checkpoint 5)

This script cleans and loads the CMU CSV data into PostgreSQL, then
refreshes the dashboard summary tables (materialized views) from
sql/04_reporting_layer.sql.

Team sections (in run order):
Part 1. Master data - Qingchuan Lu
Part 2. Sales - Fan Yang
Part 4. Delivery - Ce Zhang
Part 3. Inventory - Kaiwen Yao

Run all parts: python abc_foodmart_etl.py
Run one part: python abc_foodmart_etl.py --only master
Load order: master, sales, delivery, inventory.
The database tables must be created with sql/01_tables.sql, 02_triggers.sql and 03_views.sql first.
Last step: refresh the five materialized views (skipped for any view
that sql/04_reporting_layer.sql has not created yet).
"""

import argparse
import difflib
import io
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

DEFAULT_DSN = "dbname=abc_foodmart"
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "cmu"


# Part 1: Store and master data (Qingchuan Lu)

# Main rules for checking the data
APPROVED_CATEGORIES = {"produce", "dairy", "bakery", "meat", "seafood", "frozen",
                       "pantry", "beverages", "household", "refill"}
UNITS = {"count", "kg", "liter"}
UNIT_ALIASES = {"KG": "kg", "Kg": "kg", "kgs": "kg", "LITER": "liter", "litre": "liter",
                "l": "liter", "L": "liter", "COUNT": "count", "ea": "count", "each": "count"}
STATE_NAMES = {"Pennsylvania": "PA", "Ohio": "OH", "Florida": "FL", "New York": "NY",
               "New Jersey": "NJ", "Connecticut": "CT"}
PLACEHOLDER_PHONES = {"999-9999999", "000-000-0000", "999-999-9999"}
PLACEHOLDER_DATES = {"1900-01-01", "1970-01-01", "9999-12-31"}
MAX_SHELF_LIFE_DAYS = 1825          # Maximum shelf life: 5 years
MAX_CASE_KG_PER_LITER = 1.2         # Check if a product case is too heavy for its size
SHELF_LITERS_PER_SQM = 1000         # Shelf capacity limit
COMPANY_SUFFIXES = r"\b(inc|llc|co|corp|company|ltd)\b"


class Report:
    """Save data checks and errors."""

    def __init__(self):
        self.rows = []

    def add(self, level, table, key, column, value, rule, action):
        self.rows.append(dict(level=level, table=table, key=key, column=column,
                              value=value, rule=rule, action=action))

    def count(self, level, table=None):
        return sum(r["level"] == level and table in (None, r["table"]) for r in self.rows)

    def save(self, path):
        cols = ["level", "table", "key", "column", "value", "rule", "action"]
        pd.DataFrame(self.rows, columns=cols).to_csv(path, index=False)

    def summary(self):
        """Summarize the checks by table and rule."""
        if not self.rows:
            return pd.DataFrame(columns=["level", "table", "rule", "rows"])
        df = pd.DataFrame(self.rows)
        return (df.groupby(["level", "table", "rule"]).size().rename("rows")
                  .reset_index().sort_values(["level", "table", "rows"],
                                             ascending=[True, True, False]))


def blank(v):
    return v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == ""


def gtin13_ok(g):
    """Check a product barcode."""
    if not re.fullmatch(r"\d{13}", g or ""):
        return False
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(g))
    return total % 10 == 0


def norm_name(s):
    """Format names to help find duplicates."""
    s = re.sub(COMPANY_SUFFIXES, "", str(s).lower())
    return re.sub(r"[^a-z0-9]", "", s)


def to_number(raw, rep, table, key, column, required=True, integer=False):
    """Convert text to a number and report errors."""
    if blank(raw):
        if required:
            rep.add("ERROR", table, key, column, raw, "required value is missing", "fix at source")
        return None
    text = str(raw).strip()
    if re.fullmatch(r"-?\d+,\d{1,2}", text):
        fixed = text.replace(",", ".")
        rep.add("FIX", table, key, column, text, "decimal comma", f"loaded as {fixed}")
        text = fixed
    try:
        num = float(text)
    except ValueError:
        rep.add("ERROR", table, key, column, raw, "not a number", "fix at source")
        return None
    if integer:
        if num != int(num):
            rep.add("ERROR", table, key, column, raw, "must be a whole number", "fix at source")
            return None
        return int(num)
    return num


def to_date(raw, rep, table, key, column):
    """Convert text to a date."""
    text = "" if blank(raw) else str(raw).strip()
    if text[:10] in PLACEHOLDER_DATES:
        rep.add("ERROR", table, key, column, raw, "placeholder date", "fix at source")
        return None
    try:
        d = pd.to_datetime(text, format="mixed").date()
    except (ValueError, TypeError):
        rep.add("ERROR", table, key, column, raw, "not a valid date", "fix at source")
        return None
    if len(text) > 10:
        rep.add("FIX", table, key, column, raw, "date has a time part", f"loaded as {d}")
    return d


def duplicates(df, column, rep, table, rule):
    """Find duplicate values in a column."""
    dup = df[df.duplicated(column, keep=False) & df[column].ne("")]
    for _, r in dup.iterrows():
        rep.add("ERROR", table, r["id"], column, r[column], rule, "keep one row at source")


# Read master data files
def master_extract(data_dir):
    files = {"zip_codes": "zip_codes.csv", "stores": "stores.csv", "suppliers": "suppliers.csv",
             "products": "products.csv", "planogram": "planogram.csv"}
    raw = {}
    for name, fname in files.items():
        path = Path(data_dir) / fname
        if not path.exists():
            path = DEFAULT_DATA_DIR / fname
        raw[name] = pd.read_csv(path, dtype=str, keep_default_na=False)
        raw[name] = raw[name].apply(lambda c: c.str.strip())
        print(f"[extract] {len(raw[name]):>4} rows read from {path.parent.name}/{fname}")
    return raw


# Clean and check master data
def master_build_zip_code(raw, rep):
    z = raw["zip_codes"].copy()
    out = []
    for _, r in z.iterrows():
        key = r["zip"]
        zip5 = r["zip"].zfill(5) if r["zip"].isdigit() else r["zip"]
        state = STATE_NAMES.get(r["state"], r["state"]).upper()
        if not re.fullmatch(r"\d{5}", zip5):
            rep.add("ERROR", "zip_code", key, "zip", r["zip"], "ZIP must be 5 digits", "fix at source")
        if not re.fullmatch(r"[A-Z]{2}", state):
            rep.add("ERROR", "zip_code", key, "state", r["state"], "state must be a 2-letter code", "fix at source")
        if blank(r["city"]):
            rep.add("ERROR", "zip_code", key, "city", r["city"], "required value is missing", "fix at source")
        out.append(dict(zip=zip5, city=r["city"], state=state))
    df = pd.DataFrame(out)
    for _, r in df[df.duplicated("zip", keep=False)].iterrows():
        rep.add("ERROR", "zip_code", r["zip"], "zip", r["zip"], "duplicate ZIP code", "keep one row at source")
    return df


def master_build_store(raw, zip_df, rep):
    s = raw["stores"].copy()
    duplicates(s, "id", rep, "store", "duplicate store id")
    duplicates(s.assign(n=s["name"].str.lower()), "n", rep, "store", "duplicate store name")
    zips = zip_df.set_index("zip")
    out = []
    for _, r in s.iterrows():
        key = r["id"]
        zip5 = r["zip"].zfill(5) if r["zip"].isdigit() else r["zip"]
        state = STATE_NAMES.get(r["state"], r["state"])
        if state != r["state"]:
            rep.add("FIX", "store", key, "state", r["state"], "state written in full", f"compared as {state}")
        # City and state are stored in zip_code, not store.
        if zip5 not in zips.index:
            rep.add("ERROR", "store", key, "zip", r["zip"], "ZIP code not in zip_codes file", "add ZIP or fix store")
        elif (zips.at[zip5, "city"], zips.at[zip5, "state"]) != (r["city"], state):
            rep.add("ERROR", "store", key, "zip/city/state", f'{r["zip"]} {r["city"]} {r["state"]}',
                    f'ZIP {zip5} belongs to {zips.at[zip5, "city"]}, {zips.at[zip5, "state"]}',
                    "fix city, state or ZIP at source")
        size = to_number(r["size_sqm"], rep, "store", key, "size_sqm")
        if size is not None and size <= 0:
            rep.add("ERROR", "store", key, "size_sqm", r["size_sqm"], "must be > 0", "fix at source")
        if blank(r["region"]):
            rep.add("ERROR", "store", key, "region", r["region"], "required value is missing", "fix at source")
        out.append(dict(store_id=to_number(key, rep, "store", key, "id", integer=True),
                        store_name=r["name"], street_address=None, zip=zip5,
                        region=r["region"], size_sqm=size,
                        opened_date=to_date(r["opened"], rep, "store", key, "opened")))
    return pd.DataFrame(out)


def master_build_supplier(raw, rep):
    s = raw["suppliers"].copy()
    duplicates(s, "id", rep, "supplier", "duplicate supplier id")
    duplicates(s.assign(n=s["name"].map(norm_name)), "n", rep, "supplier",
               "near-duplicate supplier name")
    out = []
    for _, r in s.iterrows():
        key = r["id"]
        phone = r["contact_phone"]
        digits = re.sub(r"\D", "", phone)
        if phone in PLACEHOLDER_PHONES or digits in {"9" * 10, "0" * 10}:
            rep.add("WARN", "supplier", key, "contact_phone", phone, "placeholder phone", "loaded as NULL")
            phone = None
        elif blank(phone):
            phone = None
        elif len(digits) == 10:
            fixed = f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
            if fixed != phone:
                rep.add("FIX", "supplier", key, "contact_phone", phone, "phone format", f"loaded as {fixed}")
            phone = fixed
        else:
            rep.add("WARN", "supplier", key, "contact_phone", phone, "phone is not 10 digits", "loaded as NULL")
            phone = None
        if blank(r["contact_name"]):
            rep.add("WARN", "supplier", key, "contact_name", "", "contact name missing", "loaded as NULL")
        lead = to_number(r["lead_time_days"], rep, "supplier", key, "lead_time_days", integer=True)
        if lead is not None and lead < 0:
            rep.add("ERROR", "supplier", key, "lead_time_days", lead, "must be >= 0", "fix at source")
        out.append(dict(supplier_id=to_number(key, rep, "supplier", key, "id", integer=True),
                        supplier_name=r["name"], contact_name=r["contact_name"] or None,
                        contact_phone=phone, lead_time_days=lead))
    # Check for suppliers with the same phone number.
    df = pd.DataFrame(out)
    same_phone = df[df["contact_phone"].notna() & df.duplicated("contact_phone", keep=False)]
    for _, r in same_phone.iterrows():
        rep.add("ERROR", "supplier", r["supplier_id"], "contact_phone", r["contact_phone"],
                "two suppliers share one phone number (likely duplicate)", "keep one row at source")
    return df


def master_build_category(raw, rep):
    cats = raw["products"]["category"].str.lower().str.strip()
    names = sorted(c for c in cats.unique() if c in APPROVED_CATEGORIES)
    return pd.DataFrame({"category_name": names})


def master_build_product(raw, supplier_df, rep):
    p = raw["products"].copy()
    duplicates(p, "id", rep, "product", "duplicate product id")
    duplicates(p, "gtin", rep, "product", "duplicate GTIN")
    duplicates(p.assign(n=p["name"].map(norm_name)), "n", rep, "product", "near-duplicate product name")
    suppliers = set(supplier_df["supplier_id"].dropna().astype(int))
    out = []
    for _, r in p.iterrows():
        key = r["id"]
        num = lambda col, **kw: to_number(r[col], rep, "product", key, col, **kw)

        if not gtin13_ok(r["gtin"]):
            rep.add("ERROR", "product", key, "gtin", r["gtin"], "GTIN-13 check digit is wrong", "fix at source")
        if blank(r["name"]):
            rep.add("ERROR", "product", key, "name", "", "required value is missing", "fix at source")

        category = r["category"].lower()
        if category not in APPROVED_CATEGORIES:
            rep.add("ERROR", "product", key, "category", r["category"],
                    "missing or not an approved category", "fix at source")

        unit = UNIT_ALIASES.get(r["unit"], r["unit"])
        if unit != r["unit"] and unit in UNITS:
            rep.add("FIX", "product", key, "unit", r["unit"], "unit spelling", f"loaded as {unit}")
        if unit not in UNITS:
            rep.add("ERROR", "product", key, "unit", r["unit"], "unit must be count, kg or liter",
                    "fix at source (a different unit also changes the price)")

        supplier_id = num("supplier_id", integer=True)
        if supplier_id is not None and supplier_id not in suppliers:
            rep.add("ERROR", "product", key, "supplier_id", r["supplier_id"],
                    "supplier does not exist", "fix at source")

        price = num("unit_price")
        if price is not None and price <= 0:
            rep.add("ERROR", "product", key, "unit_price", r["unit_price"], "must be > 0", "fix at source")
        demand = num("base_demand")
        shelf = num("shelf_life_days", integer=True)
        if shelf is not None and not 0 < shelf <= MAX_SHELF_LIFE_DAYS:
            rep.add("ERROR", "product", key, "shelf_life_days", r["shelf_life_days"],
                    f"must be 1-{MAX_SHELF_LIFE_DAYS} days (9999 = placeholder)", "fix at source")

        weight = num("unit_weight_kg", required=False)
        pack = num("case_pack", required=False, integer=True)
        dims = [num(c, required=False) for c in ("case_length_cm", "case_width_cm", "case_height_cm")]

        # Check related product fields.
        if unit == "kg" and weight is not None and weight != 1.0:
            rep.add("ERROR", "product", key, "unit_weight_kg", weight,
                    "a product sold by kg must have unit_weight_kg = 1", "fix at source")
        if unit == "liter" and category in APPROVED_CATEGORIES and category != "refill":
            rep.add("ERROR", "product", key, "unit", unit,
                    "only refill-station products are sold by the liter", "fix at source")
        if weight and pack and all(dims):
            kg_per_l = pack * weight / (dims[0] * dims[1] * dims[2] / 1000)
            if kg_per_l > MAX_CASE_KG_PER_LITER:
                rep.add("ERROR", "product", key, "case_pack / case dimensions",
                        f"{pack} x {weight} kg in {dims[0]}x{dims[1]}x{dims[2]} cm",
                        f"case would weigh {kg_per_l:.1f} kg per liter (inches typed as cm, "
                        "or values in the wrong field)", "fix at source")

        family = r["family"] or None
        size = num("size", required=False)
        if size is not None and family is None:
            rep.add("ERROR", "product", key, "size", r["size"], "size needs a family", "fix at source")

        out.append(dict(product_id=num("id", integer=True), gtin=r["gtin"], product_name=r["name"],
                        category=category, supplier_id=supplier_id, unit=unit, family=family,
                        size=size, unit_price=price, base_demand=demand, shelf_life_days=shelf,
                        unit_weight_kg=weight, case_pack=pack, case_length_cm=dims[0],
                        case_width_cm=dims[1], case_height_cm=dims[2]))
    df = pd.DataFrame(out)
    # Check for possible duplicate products.
    spec = ["category", "supplier_id", "unit", "unit_price", "family", "size", "unit_weight_kg",
            "case_pack", "case_length_cm", "case_width_cm", "case_height_cm"]
    same = df[df.duplicated(spec, keep=False)]
    for _, grp in same.groupby(spec, dropna=False):
        ids = ", ".join(str(i) for i in grp["product_id"])
        for _, r in grp.iterrows():
            rep.add("ERROR", "product", r["product_id"], "*", r["product_name"],
                    f"same supplier, price and case as products {ids} (likely duplicate)",
                    "keep one row at source")
    return df


def master_build_planogram(raw, store_df, product_df, rep):
    pl = raw["planogram"].copy()
    pl["id"] = pl["store_id"] + "/" + pl["product_id"]
    duplicates(pl, "id", rep, "planogram", "duplicate (store_id, product_id)")
    stores = set(store_df["store_id"].dropna())
    products = set(product_df["product_id"].dropna())
    out = []
    for _, r in pl.iterrows():
        key = r["id"]
        sid = to_number(r["store_id"], rep, "planogram", key, "store_id", integer=True)
        pid = to_number(r["product_id"], rep, "planogram", key, "product_id", integer=True)
        vol = to_number(r["shelf_volume_l"], rep, "planogram", key, "shelf_volume_l")
        if sid not in stores:
            rep.add("ERROR", "planogram", key, "store_id", r["store_id"], "store does not exist", "fix at source")
        if pid not in products:
            rep.add("ERROR", "planogram", key, "product_id", r["product_id"], "product does not exist", "fix at source")
        if vol is not None and vol <= 0:
            rep.add("ERROR", "planogram", key, "shelf_volume_l", r["shelf_volume_l"], "must be > 0", "fix at source")
        out.append(dict(store_id=sid, product_id=pid, shelf_volume_l=vol))
    df = pd.DataFrame(out)
    # Check the total shelf space for each store.
    total = df.groupby("store_id")["shelf_volume_l"].sum()
    for sid, liters in total.items():
        size = store_df.loc[store_df["store_id"] == sid, "size_sqm"]
        if len(size) and size.iloc[0] and liters > size.iloc[0] * SHELF_LITERS_PER_SQM:
            rep.add("ERROR", "planogram", sid, "shelf_volume_l", round(liters, 1),
                    "store shelf volume exceeds capacity", "fix at source")
    return df


# Load master data into PostgreSQL
def none_if_nan(df):
    return df.astype(object).where(df.notna(), None)


def master_load(conn, zip_df, store_df, category_df, supplier_df, product_df, planogram_df):
    with conn.cursor() as cur:
        rows = execute_values(cur, """
            INSERT INTO zip_code (zip, city, state) VALUES %s
            ON CONFLICT (zip) DO UPDATE SET city = EXCLUDED.city, state = EXCLUDED.state
            RETURNING zip, zip_code_id""",
            none_if_nan(zip_df)[["zip", "city", "state"]].values.tolist(), fetch=True)
        zip_ids = dict(rows)

        s = store_df.assign(zip_code_id=store_df["zip"].map(zip_ids))
        execute_values(cur, """
            INSERT INTO store (store_id, store_name, street_address, zip_code_id, region, size_sqm, opened_date)
            VALUES %s
            ON CONFLICT (store_id) DO UPDATE SET
                store_name = EXCLUDED.store_name, street_address = EXCLUDED.street_address,
                zip_code_id = EXCLUDED.zip_code_id, region = EXCLUDED.region,
                size_sqm = EXCLUDED.size_sqm, opened_date = EXCLUDED.opened_date""",
            none_if_nan(s)[["store_id", "store_name", "street_address", "zip_code_id",
                            "region", "size_sqm", "opened_date"]].values.tolist())

        rows = execute_values(cur, """
            INSERT INTO category (category_name) VALUES %s
            ON CONFLICT (category_name) DO UPDATE SET category_name = EXCLUDED.category_name
            RETURNING category_name, category_id""",
            [(c,) for c in category_df["category_name"]], fetch=True)
        cat_ids = dict(rows)

        execute_values(cur, """
            INSERT INTO supplier (supplier_id, supplier_name, contact_name, contact_phone, lead_time_days)
            VALUES %s
            ON CONFLICT (supplier_id) DO UPDATE SET
                supplier_name = EXCLUDED.supplier_name, contact_name = EXCLUDED.contact_name,
                contact_phone = EXCLUDED.contact_phone, lead_time_days = EXCLUDED.lead_time_days""",
            none_if_nan(supplier_df).values.tolist())

        p = product_df.assign(category_id=product_df["category"].map(cat_ids))
        cols = ["product_id", "gtin", "product_name", "category_id", "supplier_id", "unit", "family",
                "size", "unit_price", "base_demand", "shelf_life_days", "unit_weight_kg",
                "case_pack", "case_length_cm", "case_width_cm", "case_height_cm"]
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:])
        execute_values(cur, f"""
            INSERT INTO product ({", ".join(cols)}) VALUES %s
            ON CONFLICT (product_id) DO UPDATE SET {updates}""",
            none_if_nan(p)[cols].values.tolist())

        execute_values(cur, """
            INSERT INTO planogram (store_id, product_id, shelf_volume_l) VALUES %s
            ON CONFLICT (store_id, product_id) DO UPDATE SET shelf_volume_l = EXCLUDED.shelf_volume_l""",
            none_if_nan(planogram_df).values.tolist(), page_size=500)


# Check the imported master data
def master_verify(conn, expected):
    ok = True
    with conn.cursor() as cur:
        for table, n in expected.items():
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            got = cur.fetchone()[0]
            status = "ok" if got >= n else "MISSING ROWS"
            ok &= got >= n
            print(f"[verify]  {table:<10} file vs db:  {n:>4} vs {got:>4}  {status}")
        cur.execute("""SELECT COUNT(*) FROM product p
                       LEFT JOIN planogram pl USING (product_id) WHERE pl.product_id IS NULL""")
        print(f"[verify]  products not carried by any store: {cur.fetchone()[0]}")
    return ok


# Part 2: Sales and demand (Fan Yang)

# Read sales data
def sales_extract(csv_path: Path) -> pd.DataFrame:
    """Read the sales CSV file."""
    df = pd.read_csv(
        csv_path,
        dtype={"store_id": "int32", "product_id": "int32",
               "quantity": "float64", "unit_price": "float64",
               "revenue": "float64"},
        parse_dates=["date"],
    )
    df["promo"] = df["promo"].astype(str).str.strip().str.lower().map(
        {"true": True, "false": False})
    if df["promo"].isna().any():
        raise ValueError("promo column has values other than True/False")
    print(f"[extract] {len(df):,} rows read from {csv_path.name}")
    return df


# Check sales data
def sales_check(df: pd.DataFrame, list_price: pd.Series) -> None:
    """Check sales data before loading."""
    problems = []

    dup = df.duplicated(["date", "store_id", "product_id"]).sum()
    if dup:
        problems.append(f"{dup} duplicate (date, store, product) rows")

    if (df["quantity"] < 0).any():
        problems.append("negative quantities")

    # The same product should have one price per day across stores.
    per_day = df.groupby(["date", "product_id"]).agg(
        n_price=("unit_price", "nunique"), n_promo=("promo", "nunique"))
    bad = (per_day[["n_price", "n_promo"]] > 1).any(axis=1).sum()
    if bad:
        problems.append(f"{bad} (date, product) pairs with different prices "
                        "or promo flags across stores")

    regular = df.loc[~df["promo"]]
    off_list = (regular["unit_price"].round(2)
                != regular["product_id"].map(list_price).round(2)).sum()
    if off_list:
        problems.append(f"{off_list} non-promo rows not at the list price")

    unknown = set(df["product_id"]) - set(list_price.index)
    if unknown:
        problems.append(f"product_ids not in product table: {sorted(unknown)}")

    if problems:
        raise ValueError("raw data breaks design assumptions:\n  - "
                         + "\n  - ".join(problems))
    print("[check]   all design assumptions hold")


# Prepare sales tables
def sales_build_promotion(df: pd.DataFrame) -> pd.DataFrame:
    """Keep one promotion price per product and day."""
    promo = (df.loc[df["promo"], ["date", "product_id", "unit_price"]]
               .drop_duplicates(["date", "product_id"])
               .rename(columns={"date": "promo_date",
                                "unit_price": "promo_price"}))
    promo["promo_price"] = promo["promo_price"].round(2)
    return promo.sort_values(["promo_date", "product_id"]).reset_index(drop=True)


def sales_build_daily_sales(df: pd.DataFrame) -> pd.DataFrame:
    """Keep the main sales fields."""
    sales = (df[["date", "store_id", "product_id", "quantity"]]
               .rename(columns={"date": "sale_date"}))
    rounded = (sales["quantity"].round(2) != sales["quantity"]).sum()
    if rounded:
        print(f"[transform] note: {rounded} quantities have more than 2 "
              "decimals and are rounded by NUMERIC(10,2)")
    return sales


# Load sales data
def copy_frame(cur, frame: pd.DataFrame, table: str, date_format: str = "%Y-%m-%d") -> None:
    """Load a DataFrame into PostgreSQL with COPY."""
    buf = io.StringIO()
    frame.to_csv(buf, index=False, header=False, date_format=date_format)
    buf.seek(0)
    cols = ", ".join(frame.columns)
    cur.copy_expert(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv)", buf)
    print(f"[load]    {table}: {len(frame):,} rows")


def sales_load(conn, promotion: pd.DataFrame, daily_sales: pd.DataFrame) -> None:
    with conn.cursor() as cur:
        cur.execute("TRUNCATE daily_sales, promotion")
        copy_frame(cur, promotion, "promotion")
        copy_frame(cur, daily_sales, "daily_sales")


# Check sales results
def sales_verify(conn, df: pd.DataFrame, promotion: pd.DataFrame) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM daily_sales")
        n_sales = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM promotion")
        n_promo = cur.fetchone()[0]

        cur.execute("""
            SELECT sale_date, store_id, product_id, price_charged, revenue
            FROM sales_with_revenue""")
        view = pd.DataFrame(cur.fetchall(), columns=[
            "date", "store_id", "product_id", "price_charged", "revenue"])

    view["date"] = pd.to_datetime(view["date"])
    view[["price_charged", "revenue"]] = view[
        ["price_charged", "revenue"]].astype(float)
    merged = df.merge(view, on=["date", "store_id", "product_id"],
                      suffixes=("_raw", "_db"))

    price_diff = (merged["unit_price"].round(2)
                  != merged["price_charged"].round(2)).sum()
    # Small revenue differences can come from rounding.
    revenue_gap = (merged["revenue_raw"] - merged["revenue_db"]).abs().round(2)

    print("[verify]  rows        raw vs db:  "
          f"{len(df):,} vs {n_sales:,}")
    print("[verify]  promotions  expected vs db:  "
          f"{len(promotion):,} vs {n_promo:,}")
    print(f"[verify]  price mismatches: {price_diff}")
    print(f"[verify]  revenue: {(revenue_gap == 0.01).sum()} rows off by "
          f"1 cent (rounding), {(revenue_gap > 0.01).sum()} rows off by more "
          f"(max ${revenue_gap.max():.2f})")

    if n_sales != len(df) or n_promo != len(promotion) or price_diff:
        raise RuntimeError("verification failed")


# Part 4: Delivery and stockout (Ce Zhang)
# Fix small issues, report warnings, and skip invalid delivery rows.

# Delivery data rules
EMPLOYEE_CODE = r"^E\d{3}$"   # Employee codes look like E011
DELIVERY_UNIT_ALIASES = {"ct": "count", "each": "count", "ea": "count", "pcs": "count",
                "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
                "l": "liter", "ltr": "liter", "litre": "liter", "liters": "liter"}
MAX_ORDER_VS_SHELF = 1.5     # Limit large orders based on available shelf space.
MAX_NAME_TYPOS = 2           # Up to 2 wrong letters still counts as a typo
NAME_TYPO_SIMILARITY = 0.80  # Names this similar also count as a typo
LATE_ENTRY_HOURS = 24        # Entered more than 24 hours after arrival = late
DATE_FMT, TS_FMT = "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"


class Checker:
    """Track rows with errors or warnings."""

    def __init__(self, rep, table, keys):
        self.rep, self.table, self.keys = rep, table, keys
        self.rejected = pd.Series(False, index=keys.index)
        self.dropped = pd.Series(False, index=keys.index)
        self.reasons = defaultdict(list)

    def flag(self, mask, level, column, values, rule, action=None):
        mask = pd.Series(mask, index=self.keys.index).fillna(False).astype(bool)
        if not mask.any():
            return
        if action is None:
            action = {"ERROR": "row not loaded; fix at source"}.get(level, "loaded")
        vals = values if isinstance(values, pd.Series) else pd.Series(values, index=mask.index)
        for i in mask[mask].index:
            self.rep.add(level, self.table, self.keys[i], column, vals[i], rule, action)
            if level == "ERROR":
                self.reasons[i].append(rule)
        if level == "ERROR":
            self.rejected |= mask

    @property
    def accepted(self):
        return ~self.rejected & ~self.dropped


def to_int_col(s):
    """Convert text to whole numbers."""
    num = pd.to_numeric(s, errors="coerce")
    return num.where(num == num.round()).astype("Int64")


def to_number_col(s, chk, column):
    """Convert text to numbers."""
    comma = s.str.fullmatch(r"-?\d+,\d{1,2}")
    chk.flag(comma, "FIX", column, s, "decimal comma", "loaded with a decimal point")
    return pd.to_numeric(s.str.replace(",", ".", regex=False).where(comma, s), errors="coerce")


def to_time_col(s, fmt):
    return pd.to_datetime(s, format=fmt, errors="coerce")


def edit_distance(a, b):
    """Count differences between two names."""
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


def is_typo(typed, master):
    """Check whether two names are similar."""
    a, b = typed.lower(), master.lower()
    return (edit_distance(a, b) <= MAX_NAME_TYPOS
            or difflib.SequenceMatcher(None, a, b).ratio() >= NAME_TYPO_SIMILARITY)


def pct(n, total):
    return 100.0 * n / total if total else 0.0


# Read delivery files
def delivery_extract(data_dir):
    raw = {}
    for name in ("deliveries", "oos_reports", "stock_counts"):
        path = Path(data_dir) / f"{name}.csv"
        if not path.exists():
            path = DEFAULT_DATA_DIR / f"{name}.csv"
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        raw[name] = df.apply(lambda c: c.str.strip())
        print(f"[extract] {len(df):>7,} rows read from {path.parent.name}/{path.name}")
    return raw


def delivery_read_master(conn):
    """Read master data from the database."""
    q = {
        "store": """SELECT s.store_id, s.opened_date, z.zip, z.city
                    FROM store s JOIN zip_code z USING (zip_code_id)""",
        "supplier": "SELECT supplier_id, supplier_name, lead_time_days FROM supplier",
        "product": """SELECT p.product_id, p.product_name, c.category_name, p.unit,
                             p.supplier_id, p.case_pack,
                             p.case_length_cm * p.case_width_cm * p.case_height_cm / 1000.0
                                 AS case_volume_l
                      FROM product p JOIN category c USING (category_id)""",
        "planogram": "SELECT store_id, product_id, shelf_volume_l FROM planogram",
    }
    m = {}
    with conn.cursor() as cur:
        for name, sql in q.items():
            cur.execute(sql)
            m[name] = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
    if m["product"].empty or m["planogram"].empty:
        raise RuntimeError("master data is empty: run Part 1 first (--only master)")
    for col in ("case_volume_l", "shelf_volume_l"):
        for t in ("product", "planogram"):
            if col in m[t]:
                m[t][col] = m[t][col].astype(float)
    m["store"]["opened_date"] = pd.to_datetime(m["store"]["opened_date"])
    return m


# Clean and check delivery data
def delivery_build_employee(raw, m, rep):
    """Prepare employee records."""
    seen = pd.concat([
        raw["deliveries"][["received_by", "store_id"]].set_axis(["code", "store_id"], axis=1),
        raw["stock_counts"][["counted_by", "store_id"]].set_axis(["code", "store_id"], axis=1),
    ])
    seen["code"] = seen["code"].str.upper()
    seen["store_id"] = to_int_col(seen["store_id"])
    seen = seen[seen["code"].str.fullmatch(EMPLOYEE_CODE) & seen["store_id"].notna()]
    uses = seen.groupby(["code", "store_id"]).size().rename("n").reset_index()

    stores = set(m["store"]["store_id"])
    out = []
    for code, grp in uses.groupby("code"):
        grp = grp.sort_values("n", ascending=False)
        home = int(grp["store_id"].iloc[0])
        if len(grp) > 1:
            others = ", ".join(f"store {int(s)} ({n} rows)" for s, n in
                               zip(grp["store_id"].iloc[1:], grp["n"].iloc[1:]))
            rep.add("WARN", "employee", code, "store_id", others,
                    f"code used at more than one store; home store = {home}",
                    "rows at the other stores are rejected")
        if home not in stores:
            rep.add("ERROR", "employee", code, "store_id", home, "store does not exist",
                    "employee not loaded")
            continue
        out.append(dict(employee_code=code, store_id=home))
    return pd.DataFrame(out, columns=["employee_code", "store_id"])


def delivery_check_lines(raw, m, employee_df, rep):
    """Check delivery records."""
    d = raw["deliveries"].copy()
    chk = Checker(rep, "delivery", d["delivery_id"])
    flag = chk.flag

    d["delivery_id_i"] = to_int_col(d["delivery_id"])
    flag(d["delivery_id_i"].isna(), "ERROR", "delivery_id", d["delivery_id"], "not a whole number")
    flag(d["delivery_id_i"].notna() & d["delivery_id_i"].duplicated(keep=False), "ERROR",
         "delivery_id", d["delivery_id"], "duplicate delivery_id")
    for col in ("supplier_id", "store_id", "product_id"):
        d[col + "_i"] = to_int_col(d[col])
        flag(d[col + "_i"].isna(), "ERROR", col, d[col], "missing or not a whole number")

    d["order_dt"] = to_time_col(d["order_date"], DATE_FMT)
    d["received_ts"] = to_time_col(d["received_at"], TS_FMT)
    d["entered_ts"] = to_time_col(d["entered_at"], TS_FMT)
    for col, parsed in (("order_date", "order_dt"), ("received_at", "received_ts"),
                        ("entered_at", "entered_ts")):
        placeholder = d[col].str[:10].isin(PLACEHOLDER_DATES)
        flag(placeholder, "ERROR", col, d[col], "placeholder date")
        flag(d[parsed].isna() & ~placeholder, "ERROR", col, d[col], "missing or not a valid date")
        d.loc[placeholder, parsed] = pd.NaT

    # The delivery date comes from received_at.
    received_day = d["received_ts"].dt.strftime(DATE_FMT)
    placeholder = d["delivery_date"].isin(PLACEHOLDER_DATES) | (d["delivery_date"] == "")
    flag(placeholder & d["received_ts"].notna(), "FIX", "delivery_date", d["delivery_date"],
         "placeholder or missing delivery_date", "derived from received_at")
    flag(~placeholder & d["received_ts"].notna() & (d["delivery_date"] != received_day),
         "ERROR", "delivery_date", d["delivery_date"] + " vs " + received_day,
         "delivery_date differs from the date of received_at")

    d["qty"] = to_number_col(d["quantity"], chk, "quantity")
    flag(d["qty"].isna(), "ERROR", "quantity", d["quantity"], "missing or not a number")
    flag(d["qty"] <= 0, "ERROR", "quantity", d["quantity"], "quantity must be > 0")

    d["code"] = d["received_by"].str.upper()
    flag(d["code"] != d["received_by"], "FIX", "received_by", d["received_by"],
         "employee code in lower case", "loaded in upper case")
    flag(~d["code"].str.fullmatch(EMPLOYEE_CODE), "ERROR", "received_by", d["received_by"],
         "employee code must look like E011")

    st = m["store"].set_index("store_id")
    sp = m["supplier"].set_index("supplier_id")
    pr = m["product"].set_index("product_id")
    sid, pid, spid = d["store_id_i"], d["product_id_i"], d["supplier_id_i"]
    known_s, known_p, known_sp = sid.isin(st.index), pid.isin(pr.index), spid.isin(sp.index)
    flag(sid.notna() & ~known_s, "ERROR", "store_id", d["store_id"], "store does not exist")
    flag(pid.notna() & ~known_p, "ERROR", "product_id", d["product_id"], "product does not exist")
    flag(spid.notna() & ~known_sp, "ERROR", "supplier_id", d["supplier_id"],
         "supplier does not exist")

    # Check names against master data but do not store them twice.
    master_name = pid.map(pr["product_name"])
    by_name = {n.lower(): i for i, n in pr["product_name"].items()}
    typed_id = d["product_name"].str.lower().map(by_name)
    name_diff = known_p & (d["product_name"].str.lower() != master_name.str.lower())
    wrong_ref = name_diff & typed_id.notna()
    flag(wrong_ref, "ERROR", "product_id",
         d["product_id"] + " but product_name is '" + d["product_name"] + "' (product "
         + typed_id.astype("Int64").astype(str) + ")",
         "product_id does not match product_name (wrong product typed)")
    other = name_diff & ~wrong_ref
    typo = pd.Series(np.nan, index=d.index)
    typo[other] = [float(is_typo(a, b)) for a, b in zip(d.loc[other, "product_name"], master_name[other])]
    flag(typo == 1, "WARN", "product_name", d["product_name"],
         "misspelled product_name", "not stored; name comes from product")
    flag(typo == 0, "ERROR", "product_name",
         d["product_name"] + " vs " + master_name.fillna(""),
         "product_name does not match product_id")

    flag(known_sp & (d["supplier_name"].str.lower() != spid.map(sp["supplier_name"]).str.lower()),
         "WARN", "supplier_name", d["supplier_name"], "supplier_name differs from supplier",
         "not stored; name comes from supplier")
    flag(known_p & (d["category"].str.lower() != pid.map(pr["category_name"])), "WARN",
         "category", d["category"], "category differs from product",
         "not stored; category comes from product")
    flag(known_s & (d["store_city"].str.lower() != sid.map(st["city"]).str.lower()), "WARN",
         "store_city", d["store_city"], "store_city differs from the store's ZIP code",
         "not stored; city comes from zip_code")
    flag(known_s & (d["store_zip"].str.zfill(5) != sid.map(st["zip"])), "ERROR", "store_zip",
         d["store_zip"], "store_zip differs from the store (wrong store typed?)")

    unit = d["unit"].str.lower().replace(DELIVERY_UNIT_ALIASES)
    flag((unit != d["unit"]) & known_p & (unit == pid.map(pr["unit"])), "FIX", "unit",
         d["unit"], "unit spelling", "not stored; unit comes from product")
    flag(known_p & (unit != pid.map(pr["unit"])), "ERROR", "unit",
         d["unit"] + " vs " + pid.map(pr["unit"]).fillna(""),
         "unit differs from the product's unit")

    # Check delivery rules before importing.
    flag(known_p & known_sp & (pid.map(pr["supplier_id"]) != spid), "ERROR", "supplier_id",
         d["supplier_id"] + " (product's supplier: "
         + pid.map(pr["supplier_id"]).astype("Int64").astype(str) + ")",
         "product is not supplied by this supplier")
    shelf = m["planogram"].set_index(["store_id", "product_id"])["shelf_volume_l"]
    pair = pd.MultiIndex.from_arrays([sid.fillna(-1).astype(int), pid.fillna(-1).astype(int)])
    vol = pd.Series(shelf.reindex(pair).to_numpy(), index=d.index)
    flag(known_s & known_p & vol.isna(), "ERROR", "store_id/product_id",
         d["store_id"] + "/" + d["product_id"], "store does not carry this product (no planogram)")
    emp_store = d["code"].map(employee_df.set_index("employee_code")["store_id"])
    flag(known_s & emp_store.notna() & (emp_store != sid), "ERROR", "received_by",
         d["received_by"] + " works at store " + emp_store.astype("Int64").astype(str),
         "receiving employee works at another store")
    flag(d["received_ts"].dt.normalize() < d["order_dt"], "ERROR", "received_at",
         d["received_at"] + " < " + d["order_date"], "received before it was ordered")
    flag(known_s & (d["order_dt"] < sid.map(st["opened_date"])), "ERROR", "order_date",
         d["order_date"], "ordered before the store opened")
    flag(d["entered_ts"] < d["received_ts"], "ERROR", "entered_at",
         d["entered_at"] + " < " + d["received_at"], "entered before it was received")

    case = pid.map(pr["case_pack"]).astype(float)
    cases = d["qty"] / case
    flag((d["qty"] > 0) & case.notna() & ~np.isclose(cases, cases.round()), "ERROR",
         "quantity", d["quantity"] + " (case pack " + case.astype("Int64").astype(str) + ")",
         "quantity is not a whole number of cases")

    shelf_units = np.maximum(np.floor(vol / pid.map(pr["case_volume_l"])), 1) * case
    max_qty = np.ceil(MAX_ORDER_VS_SHELF * shelf_units / case) * case
    flag((d["qty"] > max_qty) & max_qty.notna(), "ERROR", "quantity",
         d["quantity"] + " (max " + max_qty.astype("Int64").astype(str) + ")",
         f"quantity above {MAX_ORDER_VS_SHELF}x shelf capacity (unit typo or extra zero?)")

    # Keep the first copy of duplicate delivery records.
    key = ["order_dt", "store_id_i", "supplier_id_i", "product_id_i"]
    live = d[~chk.rejected]
    dup = live[live.duplicated(key, keep=False)]
    for _, grp in dup.groupby(key):
        grp = grp.sort_values(["entered_ts", "delivery_id_i"])
        first = grp.iloc[0]
        same = (grp[["qty", "received_ts", "code"]] == first[["qty", "received_ts", "code"]]).all(axis=1)
        if same.all():
            later = grp.index[1:]
            chk.dropped[later] = True
            for i in later:
                rep.add("FIX", "delivery", d.at[i, "delivery_id"], "*",
                        f"copy of delivery {first['delivery_id']}", "same receipt entered twice",
                        "later copy not loaded")
        else:
            flag(d.index.isin(grp.index), "ERROR", "*",
                 pd.Series("lines " + ", ".join(grp["delivery_id"]), index=d.index),
                 "same product twice on one order with different values")

    ids = np.sort(d["delivery_id_i"].dropna().unique())
    steps = np.diff(ids)
    for a, b in zip(ids[:-1][steps > 1], ids[1:][steps > 1]):
        if b - a <= 100:
            rep.add("WARN", "delivery", f"{a + 1}-{b - 1}" if b - a > 2 else str(a + 1),
                    "delivery_id", int(b - a - 1), "gap in receipt numbers (lost receipt?)",
                    "check the paper receipts")
        else:
            rep.add("WARN", "delivery", f"{b}", "delivery_id", f"jump {a} -> {b}",
                    "receipt numbers jump (lines added later?)", "check at source")
    return d, chk


def delivery_build_purchase_order(d, chk):
    """Prepare purchase order records."""
    ok = d[chk.accepted]
    po = (ok[["supplier_id_i", "store_id_i", "order_dt"]].drop_duplicates()
            .sort_values(["order_dt", "store_id_i", "supplier_id_i"]).reset_index(drop=True))
    po.insert(0, "purchase_order_id", np.arange(1, len(po) + 1))
    po.columns = ["purchase_order_id", "supplier_id", "store_id", "order_date"]
    return po


def delivery_build_lines(d, chk, po):
    """Prepare delivery lines."""
    ok = d[chk.accepted].merge(
        po, left_on=["supplier_id_i", "store_id_i", "order_dt"],
        right_on=["supplier_id", "store_id", "order_date"], how="left", validate="m:1")
    out = pd.DataFrame({
        "delivery_id": ok["delivery_id_i"].astype(int),
        "purchase_order_id": ok["purchase_order_id"].astype(int),
        "product_id": ok["product_id_i"].astype(int),
        "quantity": ok["qty"].round(2),
        "code": ok["code"],
        "received_at": ok["received_ts"],
        "entered_at": ok["entered_ts"],
    })
    return out.sort_values("delivery_id").reset_index(drop=True)


def delivery_build_oos_report(raw, m, rep):
    o = raw["oos_reports"].copy()
    chk = Checker(rep, "oos_report", o["report_id"])
    flag = chk.flag
    o["id"] = to_int_col(o["report_id"])
    flag(o["id"].isna(), "ERROR", "report_id", o["report_id"], "not a whole number")
    flag(o["id"].notna() & o["id"].duplicated(keep=False), "ERROR", "report_id",
         o["report_id"], "duplicate report_id")
    o["sid"], o["pid"] = to_int_col(o["store_id"]), to_int_col(o["product_id"])
    o["ts"] = to_time_col(o["reported_at"], TS_FMT)
    flag(o["ts"].isna(), "ERROR", "reported_at", o["reported_at"], "missing or not a valid time")
    flag(o["ts"] > pd.Timestamp.now(), "ERROR", "reported_at", o["reported_at"],
         "reported in the future")
    opened = o["sid"].map(m["store"].set_index("store_id")["opened_date"])
    flag(o["ts"] < opened, "ERROR", "reported_at", o["reported_at"],
         "reported before the store opened")
    carried = set(zip(m["planogram"]["store_id"], m["planogram"]["product_id"]))
    flag([(s, p) not in carried for s, p in zip(o["sid"], o["pid"])], "ERROR",
         "store_id/product_id", o["store_id"] + "/" + o["product_id"],
         "store does not carry this product (no planogram row)")
    # Keep the first copy of a repeated report.
    live = o[~chk.rejected]
    again = live.index[live.duplicated(["sid", "pid", "ts"])]
    chk.dropped[again] = True
    for i in again:
        rep.add("FIX", "oos_report", o.at[i, "report_id"], "*", o.at[i, "reported_at"],
                "same report sent twice", "later copy not loaded")

    ok = o[chk.accepted]
    out = pd.DataFrame({"oos_report_id": ok["id"].astype(int), "store_id": ok["sid"].astype(int),
                        "product_id": ok["pid"].astype(int), "reported_at": ok["ts"]})
    return out.sort_values("oos_report_id").reset_index(drop=True), chk


def delivery_save_rejects(raw, chk, path):
    bad = raw[chk.rejected].copy()
    bad["reasons"] = ["; ".join(chk.reasons[i]) for i in bad.index]
    bad.to_csv(path, index=False)
    return len(bad)


# Load delivery data
def delivery_load(conn, employee_df, po, delivery, oos):
    with conn.cursor() as cur:
        rows = execute_values(cur, """
            INSERT INTO employee (employee_code, store_id) VALUES %s
            ON CONFLICT (employee_code) DO UPDATE SET store_id = EXCLUDED.store_id
            RETURNING employee_code, employee_id""",
            employee_df[["employee_code", "store_id"]].values.tolist(), fetch=True)
        emp_ids = dict(rows)
        print(f"[load]    employee: {len(emp_ids):,} rows (upsert)")

        # Use DELETE because other tables may reference delivery records.
        for t in ("oos_report", "delivery", "purchase_order"):
            cur.execute(f"DELETE FROM {t}")

        copy_frame(cur, po.assign(order_date=po["order_date"].dt.strftime(DATE_FMT)),
                   "purchase_order", date_format=TS_FMT)
        copy_frame(cur, delivery.assign(employee_id=delivery["code"].map(emp_ids))
                   .drop(columns="code"), "delivery", date_format=TS_FMT)
        copy_frame(cur, oos, "oos_report", date_format=TS_FMT)

        for t in ("employee", "purchase_order", "delivery", "oos_report"):
            cur.execute(f"""SELECT setval(pg_get_serial_sequence('{t}', '{t}_id'),
                                          COALESCE(MAX({t}_id), 0) + 1, false) FROM {t}""")
    return emp_ids


# Check imported delivery data
def delivery_verify(conn, raw, d, chk, employee_df, po, delivery, oos):
    problems = []
    with conn.cursor() as cur:
        def one(sql):
            cur.execute(sql)
            return cur.fetchone()[0]

        for table, n in (("employee", len(employee_df)), ("purchase_order", len(po)),
                         ("delivery", len(delivery)), ("oos_report", len(oos))):
            got = one(f"SELECT COUNT(*) FROM {table}")
            ok = got >= n if table == "employee" else got == n
            problems += [] if ok else [f"{table}: expected {n}, found {got}"]
            print(f"[verify]  {table:<15} expected vs db: {n:>8,} vs {got:>8,}  "
                  f"{'ok' if ok else 'MISMATCH'}")

        cur.execute("""SELECT delivery_id, order_date, delivery_date, supplier_id, store_id,
                              product_id, quantity, received_by, received_at, entered_at,
                              actual_lead_days, is_late_entry
                       FROM v_delivery_detail""")
        view = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
        src = d[chk.accepted]
        raw_cols = pd.DataFrame({
            "delivery_id": src["delivery_id_i"].astype(int),
            "order_date": src["order_dt"].dt.date, "delivery_date": src["received_ts"].dt.date,
            "supplier_id": src["supplier_id_i"].astype(int), "store_id": src["store_id_i"].astype(int),
            "product_id": src["product_id_i"].astype(int), "quantity": src["qty"].round(2),
            "received_by": src["code"], "received_at": src["received_ts"],
            "entered_at": src["entered_ts"]})
        mg = raw_cols.merge(view, on="delivery_id", suffixes=("_raw", "_db"))
        mg["quantity_db"] = mg["quantity_db"].astype(float)
        cols = ["order_date", "delivery_date", "supplier_id", "store_id", "product_id",
                "quantity", "received_by", "received_at", "entered_at"]
        bad = sum((mg[c + "_raw"] != mg[c + "_db"]).sum() for c in cols)
        print(f"[verify]  v_delivery_detail vs file: {len(mg):,} lines compared on "
              f"{len(cols)} columns, {bad} differences")
        problems += [f"{bad} values differ between file and view"] if bad or len(mg) != len(src) else []

        late_raw = int(((src["entered_ts"] - src["received_ts"])
                        > pd.Timedelta(hours=LATE_ENTRY_HOURS)).sum())
        late_db = int(view["is_late_entry"].sum())
        print(f"[verify]  late entries (> {LATE_ENTRY_HOURS} h): file {late_raw:,}, db {late_db:,}")
        problems += [] if late_raw == late_db else ["late-entry count differs"]

        n_stockout = one("SELECT COUNT(*) FROM v_stockout_restock")
        n_open = one("SELECT COUNT(*) FROM v_stockout_restock WHERE next_delivery_id IS NULL")
        print(f"[verify]  v_stockout_restock: {n_stockout:,} reports, "
              f"{n_open} with no delivery after the report")
        problems += [] if n_stockout == len(oos) else ["v_stockout_restock row count"]

        cur.execute("SELECT employee_code FROM employee")
        have = {r[0] for r in cur.fetchall()}
        need = set(raw["stock_counts"]["counted_by"].str.upper())
        missing = sorted(need - have)
        print(f"[verify]  stock_counts.counted_by codes found in employee: "
              f"{len(need) - len(missing)} of {len(need)}")
        problems += [f"codes missing for stock_count: {missing}"] if missing else []

        cur.execute("""SELECT supplier_id, stated_lead_days, orders_delivered,
                              avg_actual_lead_days, lines_later_than_stated
                       FROM v_supplier_lead_time ORDER BY supplier_id""")
        lead = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
        print(f"[verify]  lead time: {lead['orders_delivered'].sum():,} orders from "
              f"{len(lead)} suppliers, {int(lead['lines_later_than_stated'].sum()):,} lines "
              "later than the stated lead time")
    if problems:
        raise RuntimeError("verification failed:\n  - " + "\n  - ".join(problems))


# Part 3: Inventory and stock (Kaiwen Yao)
# Load snapshots and counts; inventory_movement is kept for new events.

EXPECTED_ROWS = {
    "inventory_snapshot": 350880,
    "stock_count": 49920,
    "stock_audit": 998,
    "employee": 32,
}

SECTION_TABLES = ["inventory_snapshot", "stock_count", "stock_audit"]

# Read inventory files
def inventory_extract(data_dir: Path):
    """Read inventory CSV files."""
    frames = {}
    frames["inventory_snapshot"] = pd.read_csv(
        data_dir / "inventory.csv",
        dtype={"store_id": "int32", "product_id": "int32",
               "on_hand_system": "float64"},
        parse_dates=["date"],
    ).rename(columns={"date": "snapshot_date"})
    frames["stock_count"] = pd.read_csv(
        data_dir / "stock_counts.csv",
        dtype={"store_id": "int32", "product_id": "int32",
               "counted_qty": "float64", "counted_by": str},
        parse_dates=["date"],
    ).rename(columns={"date": "count_date"})
    frames["stock_audit"] = pd.read_csv(
        data_dir / "stock_audit.csv",
        dtype={"store_id": "int32", "product_id": "int32",
               "counted_qty": "float64", "audited_qty": "float64"},
        parse_dates=["date"],
    ).rename(columns={"date": "audit_date"})
    for table, df in frames.items():
        print(f"[extract] {len(df):>7,} rows read from {table} source file")
    return frames


# Clean and check inventory data
def inventory_check_frame(df: pd.DataFrame, table: str, pk_cols, qty_cols) -> None:
    """Check inventory values and keys."""
    problems = []
    nulls = df.isna().sum()
    for col, n in nulls[nulls > 0].items():
        problems.append(f"{n:,} NULL values in required column '{col}'")
    for col in qty_cols:
        n_neg = (df[col] < 0).sum()
        if n_neg:
            problems.append(f"{n_neg:,} negative values in '{col}' "
                            f"(schema CHECK requires >= 0)")
    n_dup = df.duplicated(pk_cols).sum()
    if n_dup:
        problems.append(f"{n_dup:,} duplicate primary keys on {pk_cols}")
    if problems:
        raise ValueError(f"{table} breaks schema rules:\n  - "
                         + "\n  - ".join(problems))


def inventory_build_employees(stock_count: pd.DataFrame) -> pd.DataFrame:
    """Prepare missing employee records."""
    per_code = stock_count.groupby("counted_by")["store_id"].nunique()
    multi = per_code[per_code > 1]
    if len(multi):
        raise ValueError(f"employee codes working at more than one store: "
                         f"{list(multi.index)}")
    lookup = (stock_count.groupby("counted_by", as_index=False)["store_id"]
              .first()
              .rename(columns={"counted_by": "employee_code"}))
    code_store = lookup["employee_code"].str[1:].astype(int) // 10
    bad = lookup[code_store != lookup["store_id"]]
    if len(bad):
        raise ValueError("employee code does not match its store: "
                         f"{bad['employee_code'].tolist()}")
    print(f"[check]   {len(lookup)} employee codes, "
          f"{lookup.groupby('store_id').size().min()}-"
          f"{lookup.groupby('store_id').size().max()} per store, "
          f"each code at exactly one store")
    return lookup[["employee_code", "store_id"]]


def inventory_check(frames):
    """Check inventory files before loading."""
    inventory_check_frame(frames["inventory_snapshot"], "inventory_snapshot",
                ["snapshot_date", "store_id", "product_id"], ["on_hand_system"])
    inventory_check_frame(frames["stock_count"], "stock_count",
                ["count_date", "store_id", "product_id"], ["counted_qty"])
    inventory_check_frame(frames["stock_audit"], "stock_audit",
                ["audit_date", "store_id", "product_id"],
                ["counted_qty", "audited_qty"])

    decimals = (frames["inventory_snapshot"]["on_hand_system"]
                .astype(str).str.split(".").str[1].str.len().fillna(0))
    if decimals.max() > 4:
        raise ValueError("on_hand_system has values with more than 4 decimals")

    employees = inventory_build_employees(frames["stock_count"])

    for table, df in frames.items():
        expected = EXPECTED_ROWS[table]
        flag = "" if len(df) == expected else (
            f"  WARNING: expected {expected:,} rows "
            f"(dataset may have been refreshed)")
        print(f"[check]   {table:<20} {len(df):>7,} rows{flag}")

    audit = frames["stock_audit"]
    loss = audit[audit["counted_qty"] > audit["audited_qty"]]
    gain = audit[audit["counted_qty"] < audit["audited_qty"]]
    print(f"[check]   stock_audit: {len(loss)} loss rows "
          f"(shortfall {float((loss['counted_qty'] - loss['audited_qty']).sum()):.1f} units), "
          f"{len(gain)} gain rows "
          f"(overage {float((gain['audited_qty'] - gain['counted_qty']).sum()):.1f} units)")
    return frames, employees


# Load inventory data
def inventory_check_prerequisites(cur):
    """Check that required data exists."""
    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name IN ('inventory_snapshot', 'stock_count',
                             'stock_audit', 'employee', 'store',
                             'product', 'supplier')""")
    found = {r[0] for r in cur.fetchall()}
    missing = {"inventory_snapshot", "stock_count", "stock_audit",
               "employee", "store", "product", "supplier"} - found
    if missing:
        raise RuntimeError(f"missing tables: {sorted(missing)} — "
                           f"run sql/01_tables.sql, 02_triggers.sql and 03_views.sql first")
    for table in ("store", "product", "supplier"):
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        if cur.fetchone()[0] == 0:
            raise RuntimeError(f"{table} is empty — run "
                               f"Part 1 first (--only master)")
    print("[check]   prerequisites ok: schema present, master data loaded")


def inventory_check_keys(cur, frames):
    """Check foreign key values."""
    cur.execute("SELECT store_id FROM store")
    stores = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT product_id FROM product")
    products = {r[0] for r in cur.fetchall()}
    for table, df in frames.items():
        bad_stores = set(df["store_id"].unique()) - stores
        bad_products = set(df["product_id"].unique()) - products
        if bad_stores:
            raise ValueError(f"{table}: store_ids not in store table: "
                             f"{sorted(bad_stores)}")
        if bad_products:
            raise ValueError(f"{table}: product_ids not in product table: "
                             f"{sorted(bad_products)}")
    print("[check]   all store_ids and product_ids exist in the database")


def inventory_upsert_employees(cur, employees: pd.DataFrame):
    """Add missing employee records (existing ones are kept)."""
    execute_values(cur, """
        INSERT INTO employee (employee_code, store_id) VALUES %s
        ON CONFLICT (employee_code) DO NOTHING""",
        employees.values.tolist())
    cur.execute("SELECT employee_code, employee_id FROM employee")
    code_to_id = dict(cur.fetchall())
    missing = set(employees["employee_code"]) - set(code_to_id)
    if missing:
        raise RuntimeError(f"employee codes not in employee table: {missing}")
    print(f"[load]    employee: {len(employees)} codes present "
          f"({len(code_to_id)} rows in table)")
    return code_to_id


def inventory_load(conn, frames, employees):
    with conn.cursor() as cur:
        inventory_check_prerequisites(cur)
        inventory_check_keys(cur, frames)
        code_to_id = inventory_upsert_employees(cur, employees)

        stock_count = frames["stock_count"].copy()
        stock_count["employee_id"] = stock_count["counted_by"].map(code_to_id)
        if stock_count["employee_id"].isna().any():
            raise RuntimeError("some counted_by codes did not resolve to an employee_id")
        stock_count = stock_count[["count_date", "store_id", "product_id",
                                   "counted_qty", "employee_id"]]

        cur.execute(f"TRUNCATE {', '.join(SECTION_TABLES)}")
        copy_frame(cur, frames["inventory_snapshot"]
                   [["snapshot_date", "store_id", "product_id", "on_hand_system"]],
                   "inventory_snapshot")
        copy_frame(cur, stock_count, "stock_count")
        copy_frame(cur, frames["stock_audit"]
                   [["audit_date", "store_id", "product_id",
                     "counted_qty", "audited_qty"]],
                   "stock_audit")


# Check imported inventory data
def inventory_verify(conn, frames):
    with conn.cursor() as cur:
        for table in SECTION_TABLES:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            got = cur.fetchone()[0]
            print(f"[verify]  {table:<20} file vs db:  "
                  f"{len(frames[table]):>7,} vs {got:>7,}"
                  f"{'' if got == len(frames[table]) else '  MISMATCH'}")
            if got != len(frames[table]):
                raise RuntimeError("verification failed: row count mismatch")

        cur.execute("SELECT COUNT(*) FROM stock_count WHERE employee_id IS NULL")
        if cur.fetchone()[0]:
            raise RuntimeError("verification failed: stock_count rows without employee_id")

        cur.execute("SELECT MAX(snapshot_date) FROM inventory_snapshot")
        latest = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM inventory_replenishment WHERE low_stock")
        n_low = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM inventory_replenishment")
        n_pairs = cur.fetchone()[0]
        print(f"[verify]  inventory_replenishment: {n_low} of {n_pairs} "
              f"store x product pairs below reorder point "
              f"(latest snapshot {latest})")
        cur.execute("""SELECT COUNT(*) FILTER (WHERE discrepancy_qty < 0),
                              COALESCE(SUM(discrepancy_qty) FILTER
                                       (WHERE discrepancy_qty < 0), 0),
                              COUNT(*) FILTER (WHERE discrepancy_qty > 0)
                       FROM inventory_loss_analysis""")
        n_loss, units_lost, n_gain = cur.fetchone()
        print(f"[verify]  inventory_loss_analysis: {n_loss} loss rows "
              f"({abs(float(units_lost)):.1f} units short), {n_gain} gain rows")


# Run each part in its own transaction

def commit_or_rollback(conn, label: str, work) -> bool:
    """Save changes only when this part succeeds."""
    try:
        work()
        conn.commit()
        print(f"[done]    {label} committed")
        return True
    except Exception as exc:
        conn.rollback()
        print(f"[error]   {str(exc).strip()}\n[error]   {label} rolled back, nothing was changed",
              file=sys.stderr)
        return False


def run_master(conn, data_dir: Path, report_path: str) -> bool:
    """Process the master data section."""
    print("\n===== Part 1: Store & Master Data")
    rep = Report()
    raw = master_extract(data_dir)
    zip_df = master_build_zip_code(raw, rep)
    store_df = master_build_store(raw, zip_df, rep)
    supplier_df = master_build_supplier(raw, rep)
    category_df = master_build_category(raw, rep)
    product_df = master_build_product(raw, supplier_df, rep)
    planogram_df = master_build_planogram(raw, store_df, product_df, rep)
    rep.save(report_path)
    print(f"[check]   ERROR {rep.count('ERROR')}, WARN {rep.count('WARN')}, "
          f"FIX {rep.count('FIX')}  -> {report_path}")
    if rep.count("ERROR"):
        print("[error]   load stopped: fix the ERROR rows at the source and run again",
              file=sys.stderr)
        return False

    tables = {"zip_code": zip_df, "store": store_df, "category": category_df,
              "supplier": supplier_df, "product": product_df, "planogram": planogram_df}

    def work():
        master_load(conn, zip_df, store_df, category_df, supplier_df, product_df, planogram_df)
        for t, df in tables.items():
            print(f"[load]    {t}: {len(df):,} rows")
        if not master_verify(conn, {t: len(df) for t, df in tables.items()}):
            raise RuntimeError("verification failed")
    return commit_or_rollback(conn, "Part 1", work)


def run_sales(conn, csv_path: Path) -> bool:
    """Process the sales section."""
    print("\n===== Part 2: Sales & Demand")

    def work():
        df = sales_extract(csv_path)
        with conn.cursor() as cur:
            cur.execute("SELECT product_id, unit_price FROM product")
            list_price = pd.Series({pid: float(price) for pid, price in cur.fetchall()})
        if list_price.empty:
            raise RuntimeError("product table is empty: load master data first")
        sales_check(df, list_price)
        promotion = sales_build_promotion(df)
        daily_sales = sales_build_daily_sales(df)
        sales_load(conn, promotion, daily_sales)
        sales_verify(conn, df, promotion)
    return commit_or_rollback(conn, "Part 2", work)


def run_delivery(conn, data_dir: Path, report_path: str, max_reject_pct: float,
                 strict: bool) -> bool:
    """Process the delivery section."""
    print("\n===== Part 4: Delivery & Stockout")
    rep = Report()
    raw = delivery_extract(data_dir)
    m = delivery_read_master(conn)

    employee_df = delivery_build_employee(raw, m, rep)
    d, d_chk = delivery_check_lines(raw, m, employee_df, rep)
    po = delivery_build_purchase_order(d, d_chk)
    delivery = delivery_build_lines(d, d_chk, po)
    oos, o_chk = delivery_build_oos_report(raw, m, rep)

    rep.save(report_path)
    stem = Path(report_path).with_suffix("")
    n_bad_d = delivery_save_rejects(raw["deliveries"], d_chk, f"{stem}_delivery_rejects.csv")
    n_bad_o = delivery_save_rejects(raw["oos_reports"], o_chk, f"{stem}_oos_report_rejects.csv")
    print(f"[check]   ERROR {rep.count('ERROR')}, WARN {rep.count('WARN')}, "
          f"FIX {rep.count('FIX')}  -> {report_path}")
    summary = rep.summary()
    if len(summary):
        print(summary.to_string(index=False))
    n_d, n_o = len(raw["deliveries"]), len(raw["oos_reports"])
    print(f"[check]   deliveries: {d_chk.accepted.sum():,} to load, {n_bad_d:,} rejected "
          f"({pct(n_bad_d, n_d):.2f} %), {d_chk.dropped.sum():,} duplicate copies dropped")
    print(f"[check]   oos_reports: {o_chk.accepted.sum():,} to load, {n_bad_o:,} rejected, "
          f"{o_chk.dropped.sum():,} duplicate copies dropped")

    if strict and (n_bad_d or n_bad_o or rep.count("ERROR", "employee")):
        print("[error]   --strict: load stopped, fix the ERROR rows and run again", file=sys.stderr)
        return False
    for name, n_bad, n in (("deliveries", n_bad_d, n_d), ("oos_reports", n_bad_o, n_o)):
        if pct(n_bad, n) > max_reject_pct:
            print(f"[error]   {name}: {pct(n_bad, n):.2f} % of rows rejected, more than "
                  f"--max-reject-pct {max_reject_pct}. Nothing was loaded: check the file.",
                  file=sys.stderr)
            return False

    def work():
        delivery_load(conn, employee_df, po, delivery, oos)
        delivery_verify(conn, raw, d, d_chk, employee_df, po, delivery, oos)
    return commit_or_rollback(conn, "Part 4", work)


def run_inventory(conn, data_dir: Path) -> bool:
    """Process the inventory section."""
    print("\n===== Part 3: Inventory & Stock")

    def work():
        frames = inventory_extract(data_dir)
        frames, employees = inventory_check(frames)
        inventory_load(conn, frames, employees)
        inventory_verify(conn, frames)
    return commit_or_rollback(conn, "Part 3", work)


# Run parts in order: master, sales, delivery, inventory

# Checkpoint 5: refresh the reporting layer after a load
# Dashboards read these materialized views, so they must be refreshed
# after new data is committed. CONCURRENTLY lets Metabase keep reading
# the old rows while each view is rebuilt (each view has a unique index).
REPORTING_VIEWS = [
    "mv_shelf_productivity",   # Part 1
    "mv_sales_daily",          # Part 2
    "mv_delivery_daily",       # Part 4
    "mv_stockout_restock",     # Part 4
    "mv_inventory_daily",      # Part 3
]


def refresh_reporting_layer(conn) -> bool:
    print("\n== Refresh dashboard views ==")
    with conn.cursor() as cur:
        cur.execute("SELECT matviewname FROM pg_matviews WHERE schemaname = 'public'")
        existing = {r[0] for r in cur.fetchall()}
    ok = True
    for view in REPORTING_VIEWS:
        if view not in existing:
            print(f"[skip]    {view} not created yet (run sql/04_reporting_layer.sql)")
            continue
        try:
            with conn.cursor() as cur:
                cur.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {view}")
            conn.commit()
            print(f"[ok]      {view} refreshed")
        except psycopg2.Error as exc:
            conn.rollback()
            ok = False
            print(f"[error]   {view}: {str(exc).strip()}", file=sys.stderr)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Load all ABC Foodmart data: master data, sales, deliveries "
                    "and stockouts, inventory.")
    ap.add_argument("--dsn", default=DEFAULT_DSN,
                    help="libpq connection string (default: %(default)s)")
    ap.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR,
                    help="folder with the source CSV files (default: data/cmu)")
    ap.add_argument("--only", choices=["master", "sales", "delivery", "inventory"],
                    help="run only one part (default: all, in order)")
    ap.add_argument("--report", default="master_data_validation_report.csv",
                    help="where Part 1 writes its validation findings")
    ap.add_argument("--delivery-report", default="delivery_validation_report.csv",
                    help="where Part 4 writes its findings; reject files are written next to it")
    ap.add_argument("--max-reject-pct", type=float, default=1.0,
                    help="Part 4: stop if more than this %% of a file is rejected "
                         "(default: %(default)s)")
    ap.add_argument("--strict", action="store_true",
                    help="Part 4: stop on any ERROR, like Part 1")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)

    try:
        conn = psycopg2.connect(args.dsn)
    except psycopg2.OperationalError as exc:
        print(f"[error]   cannot connect with '{args.dsn}':\n          "
              f"{str(exc).strip()}\n"
              "[error]   is PostgreSQL running and does the database exist?",
              file=sys.stderr)
        return 1

    steps = [
        ("master",    "Part 1", lambda: run_master(conn, args.data_dir, args.report)),
        ("sales",     "Part 2", lambda: run_sales(conn, args.data_dir / "sales.csv")),
        ("delivery",  "Part 4", lambda: run_delivery(conn, args.data_dir, args.delivery_report,
                                                     args.max_reject_pct, args.strict)),
        ("inventory", "Part 3", lambda: run_inventory(conn, args.data_dir)),
    ]
    try:
        for name, label, run in steps:
            if args.only not in (None, name):
                continue
            if not run():
                later = [lbl for _, lbl, _ in steps[[s[0] for s in steps].index(name) + 1:]]
                if args.only is None and later:
                    print(f"[error]   stopped after {label}; not run: {', '.join(later)}",
                          file=sys.stderr)
                return 1
        if not refresh_reporting_layer(conn):
            return 1
        print("\n[done]    all parts committed" if args.only is None
              else f"\n[done]    {args.only} committed")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
