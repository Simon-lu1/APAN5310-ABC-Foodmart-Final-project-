# ABC Foodmart Database: APAN 5310 Final Project (Group 5)

A PostgreSQL database for ABC Foodmart. It covers store and product master
data, daily sales, inventory, deliveries and out-of-stock reports, together
with a Python ETL pipeline, a reporting layer and a draft executive dashboard.

| Part | Module | Owner |
|---|---|---|
| 1 | Store & Master Data | Qingchuan Lu |
| 2 | Sales & Demand | Fan Yang |
| 3 | Inventory & Stock | Kaiwen Yao |
| 4 | Delivery & Stockout | Ce Zhang |

## Repository layout

```
sql/
  01_tables.sql            16 tables (3NF): keys, constraints, indexes
  02_triggers.sql          9 triggers (business rules a CHECK cannot express)
  03_views.sql             8 analysis views (revenue, reorder point, lead time, ...)
  04_reporting_layer.sql   5 materialized views, access roles, analyst query library
etl/
  abc_foodmart_etl.py      cleans and loads the CSV files, then refreshes the views
queries/
  master_data_queries.sql  analytical queries, Part 1 (shelf space, stores, pack sizes)
dashboard/
  build_group_dashboard.py one HTML page, one tab per part (reads as dashboard_read)
  build_*_dashboard.py     each part's SQL and charts
  group5_dashboard_draft.html
data/cmu/                  source CSV files (CMU MLIP data-quality repo, clean set)
docs/
  erd/                     ER diagram (PDF, PNG, SVG), the script that draws it,
                           and the Lucidchart import query
  checkpoints/             Checkpoint 4 data plan, Checkpoint 5 interaction plan
```

## How to run

Requirements: PostgreSQL 14 or later (tested on 16), and Python 3.10 or later with
`pip install -r requirements.txt`.

```bash
createdb abc_foodmart
psql -d abc_foodmart -f sql/01_tables.sql       # WARNING: drops and recreates all tables
psql -d abc_foodmart -f sql/02_triggers.sql
psql -d abc_foodmart -f sql/03_views.sql
python etl/abc_foodmart_etl.py                  # loads data/cmu (about 30 s)
psql -d abc_foodmart -f sql/04_reporting_layer.sql
python dashboard/build_group_dashboard.py       # writes dashboard/group5_dashboard_draft.html
```

- Use `--dsn "host=... dbname=... user=..."` to point the Python scripts at another database.
- The ETL loads in the order master → sales → delivery → inventory. To reload one part, run `python etl/abc_foodmart_etl.py --only sales`.
- After every load, the ETL refreshes the five materialized views (`REFRESH ... CONCURRENTLY`).
- Rejected rows are written to `*_validation_report.csv` in the current folder.

Expected result: 1,017,881 rows loaded.

| Table | Rows | Table | Rows |
|---|---|---|---|
| zip_code | 12 | employee | 32 |
| store | 8 | purchase_order | 62,200 |
| category | 10 | delivery | 198,421 |
| supplier | 12 | oos_report | 1,246 |
| product | 60 | inventory_snapshot | 350,880 |
| planogram | 480 | stock_count | 49,920 |
| promotion | 2,722 | stock_audit | 998 |
| daily_sales | 350,880 | inventory_movement | 0 (live event log) |

## ER diagram

- PDF: https://github.com/Simon-lu1/APAN5310-ABC-Foodmart-Final-project-/blob/16c3a28c3817f7a511c4549900b7d9b11fa067be/ERD/ABC_Foodmart_ERD.pdf
- Lucidchart: https://lucid.app/lucidchart/ed78231a-e66d-40d0-a8e1-93fe4417fd21/edit?invitationId=inv_ba6fb8c6-0ba9-4822-bb11-bcabe5e01ce5

## Data source

CMU MLIP data-quality repository, `inventory-data/data/clean`
(https://github.com/mlip-cmu/data-quality). It contains 8 stores, 60 products,
12 suppliers and two years of daily data (2024 to 2025).
