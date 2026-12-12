import os
import json
import duckdb

ROOT = str(__import__("pathlib").Path(__file__).resolve().parent / "task")
ARCHIVE = os.path.join(ROOT, "archive")

with open("schema.json", encoding="utf-8") as f:
    schema = json.load(f)

con = duckdb.connect()
con.execute("PRAGMA threads=4;")

report_lines = []
def out(msg=""):
    print(msg, flush=True)
    report_lines.append(msg)

def run_query(sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    widths = [max(len(str(c)), *(len(str(r[i])) for r in rows)) for i, c in enumerate(cols)] if rows else [len(str(c)) for c in cols]
    fmt = " | ".join(f"{{:<{w}}}" for w in widths)
    out(fmt.format(*cols))
    out("-+-".join("-" * w for w in widths))
    for r in rows:
        out(fmt.format(*(str(x) for x in r)))

def register_csv(name, filename=None, has_header=False):
    fname = filename or f"{name}.csv"
    path = os.path.join(ARCHIVE, fname)
    cols = schema[name]
    cols_sql = ", ".join([f"'{c}': 'VARCHAR'" for c in cols])
    con.execute(f"""
        CREATE OR REPLACE VIEW {name} AS
        SELECT * FROM read_csv(
            '{path}',
            delim=';',
            header={'true' if has_header else 'false'},
            columns={{{cols_sql}}},
            ignore_errors=true
        )
    """)

for tbl in ["users", "devices", "orders", "transactions", "subscribe", "product", "product_trial", "adv_view_history", "device_code", "external_accounts"]:
    register_csv(tbl)

out("=== 0. СПРАВОЧНИК ТАРИФОВ И ТРИАЛОВ ===")
run_query("SELECT id, name, amount, currency FROM product")
out()
run_query("SELECT * FROM product_trial")

out("\n=== 1. ГИПОТЕЗА 1: АБУЗ ТРИАЛ-ПЕРИОДА (МУЛЬТИАККАУНТЫ) ===")
run_query("""
WITH user_trials AS (
    SELECT
        u.id AS user_id,
        u.trial_used_at,
        CASE WHEN u.trial_used_at IS NOT NULL
                  OR EXISTS (SELECT 1 FROM orders o WHERE o.user_id = u.id AND o.trial = 't' AND o.status = 'paid')
             THEN 1 ELSE 0 END AS has_trial
    FROM users u
),
dev_agg AS (
    SELECT
        device_identifier,
        COUNT(DISTINCT d.user_id) AS users_per_device,
        SUM(ut.has_trial) AS trials_per_device
    FROM devices d
    JOIN user_trials ut ON d.user_id = ut.user_id
    WHERE d.device_identifier IS NOT NULL AND d.device_identifier != ''
    GROUP BY device_identifier
)
SELECT
    COUNT(*) AS total_unique_devices,
    COUNT(*) FILTER (WHERE users_per_device > 1) AS multi_account_devices,
    SUM(users_per_device) FILTER (WHERE users_per_device > 1) AS users_on_multi_devices,
    COUNT(*) FILTER (WHERE trials_per_device > 1) AS trial_abuse_devices,
    SUM(trials_per_device) FILTER (WHERE trials_per_device > 1) AS abused_trials_total,
    MAX(users_per_device) AS max_users_one_device,
    MAX(trials_per_device) AS max_trials_one_device
FROM dev_agg
""")

out("\nДополнительно по appmetrica_device_id в users:")
run_query("""
SELECT
    COUNT(*) FILTER (WHERE cnt > 1) AS multi_appmetrica_ids,
    SUM(cnt) FILTER (WHERE cnt > 1) AS users_in_multi_appmetrica,
    SUM(trials) FILTER (WHERE trials > 1) AS abused_trials_appmetrica
FROM (
    SELECT appmetrica_device_id,
           COUNT(*) AS cnt,
           COUNT(*) FILTER (WHERE trial_used_at IS NOT NULL) AS trials
    FROM users
    WHERE appmetrica_device_id IS NOT NULL AND appmetrica_device_id != ''
    GROUP BY appmetrica_device_id
)
""")

out("\n=== 2. ГИПОТЕЗА 3: ПУТЬ ДО ПОКУПКИ (БЕЗ ПОПРАВКИ ЧАСОВОГО ПОЯСА) ===")
run_query("""
WITH first_real_order AS (
    SELECT
        user_id,
        MIN(TRY_CAST(created_at AS TIMESTAMP)) AS first_paid_at
    FROM orders
    WHERE status = 'paid'
      AND (trial IS NULL OR trial = 'f')
      AND TRY_CAST(amount AS DOUBLE) > 1.0
    GROUP BY user_id
),
first_trial AS (
    SELECT
        u.id AS user_id,
        TRY_CAST(u.created_at AS TIMESTAMP) AS reg_at,
        COALESCE(
            TRY_CAST(u.trial_used_at AS TIMESTAMP),
            (SELECT MIN(TRY_CAST(o.created_at AS TIMESTAMP))
             FROM orders o WHERE o.user_id = u.id AND o.trial = 't' AND o.status = 'paid')
        ) AS trial_at
    FROM users u
)
SELECT
    COUNT(*) AS total_users,
    COUNT(*) FILTER (WHERE ft.trial_at IS NOT NULL) AS users_used_trial,
    COUNT(fro.user_id) AS total_paying_users,
    COUNT(fro.user_id) FILTER (WHERE ft.trial_at IS NOT NULL) AS paid_after_trial,
    COUNT(fro.user_id) FILTER (WHERE ft.trial_at IS NULL) AS paid_without_trial,
    ROUND(MEDIAN(DATE_DIFF('hour', ft.reg_at, fro.first_paid_at)) FILTER (WHERE ft.trial_at IS NOT NULL) / 24.0, 2) AS median_days_with_trial,
    ROUND(MEDIAN(DATE_DIFF('hour', ft.reg_at, fro.first_paid_at)) FILTER (WHERE ft.trial_at IS NULL) / 24.0, 2) AS median_days_no_trial
FROM first_trial ft
LEFT JOIN first_real_order fro ON ft.user_id = fro.user_id
""")

out("\nКонверсия в покупку по платформам (devices.os):")
run_query("""
WITH paying AS (
    SELECT DISTINCT user_id FROM orders
    WHERE status = 'paid' AND (trial IS NULL OR trial = 'f') AND TRY_CAST(amount AS DOUBLE) > 1.0
)
SELECT
    COALESCE(NULLIF(LOWER(d.os), ''), 'unknown') AS os,
    COUNT(DISTINCT d.user_id) AS users_cnt,
    COUNT(DISTINCT p.user_id) AS paying_users_cnt,
    ROUND(100.0 * COUNT(DISTINCT p.user_id) / NULLIF(COUNT(DISTINCT d.user_id), 0), 2) AS conv_pct
FROM devices d
LEFT JOIN paying p ON d.user_id = p.user_id
GROUP BY 1
ORDER BY users_cnt DESC
""")

out("\n=== 3. ГИПОТЕЗА 2: РЕКЛАМА ДЛЯ РАСШИРЕНИЯ ЛИМИТА (500 МБ/ДЕНЬ) ===")
run_query("""
WITH daily_ads AS (
    SELECT
        user_id,
        DATE_TRUNC('day', TRY_CAST(created_at AS TIMESTAMP)) AS day,
        COUNT(*) AS ads_per_day
    FROM adv_view_history
    GROUP BY 1, 2
)
SELECT
    COUNT(*) AS user_days_with_ads,
    COUNT(DISTINCT user_id) AS unique_ad_users,
    ROUND(AVG(ads_per_day), 2) AS avg_ads_per_day,
    MEDIAN(ads_per_day) AS median_ads_per_day,
    QUANTILE_CONT(ads_per_day, 0.75) AS p75_ads_per_day,
    QUANTILE_CONT(ads_per_day, 0.90) AS p90_ads_per_day,
    QUANTILE_CONT(ads_per_day, 0.95) AS p95_ads_per_day,
    MAX(ads_per_day) AS max_ads_per_day
FROM daily_ads
""")

with open("step1_db_report.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(report_lines) + "\n")
out("-> Сохранено в step1_db_report.txt")
