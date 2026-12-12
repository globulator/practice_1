import os
import json
import glob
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
    if not os.path.exists(path) or name not in schema:
        return False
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
    return True

for tbl in [
    "users", "devices", "orders", "transactions", "subscribe",
    "product", "product_trial", "adv_view_history", "saved_payment_methods",
    "external_accounts", "user_blocks", "nodes", "sessions"
]:
    register_csv(tbl)

conn_files = sorted(glob.glob(os.path.join(ARCHIVE, "user_connection_logs_*.csv")))
out(f"Найдено файлов user_connection_logs: {len(conn_files)}")
if conn_files:
    con.execute(f"""
        CREATE OR REPLACE VIEW user_connection_logs AS
        SELECT * FROM read_csv(
            {conn_files},
            delim=';',
            header=true,
            all_varchar=true,
            ignore_errors=true
        )
    """)

out("\n=== 1. ДИАГНОСТИКА ЗАГЛУШЕК В device_identifier (ТОП-10 ПО ЧИСЛУ ЮЗЕРОВ) ===")
run_query("""
SELECT
    device_identifier,
    COUNT(DISTINCT user_id) AS users_cnt
FROM devices
WHERE device_identifier IS NOT NULL AND device_identifier != ''
GROUP BY 1
ORDER BY 2 DESC
LIMIT 10
""")

out("\n=== 2. ОЧИЩЕННЫЙ АБУЗ ТРИАЛА (БЕЗ ЗАГЛУШЕК > 50 АККАУНТОВ НА ОДНО УСТРОЙСТВО) ===")
run_query("""
WITH user_trials AS (
    SELECT
        u.id AS user_id,
        CASE WHEN u.trial_used_at IS NOT NULL
                  OR EXISTS (SELECT 1 FROM orders o WHERE o.user_id = u.id AND o.trial = 't' AND o.status = 'paid')
             THEN 1 ELSE 0 END AS has_trial
    FROM users u
),
dev_agg AS (
    SELECT
        d.device_identifier,
        COUNT(DISTINCT d.user_id) AS users_per_device,
        SUM(ut.has_trial) AS trials_per_device
    FROM devices d
    JOIN user_trials ut ON d.user_id = ut.user_id
    WHERE d.device_identifier IS NOT NULL
      AND d.device_identifier != ''
      AND LOWER(d.device_identifier) NOT IN ('unknown', 'null', 'none', '00000000-0000-0000-0000-000000000000')
    GROUP BY 1
    HAVING COUNT(DISTINCT d.user_id) <= 50
)
SELECT
    COUNT(*) AS clean_unique_devices,
    COUNT(*) FILTER (WHERE users_per_device > 1) AS multi_account_devices,
    SUM(users_per_device) FILTER (WHERE users_per_device > 1) AS users_on_multi_devices,
    COUNT(*) FILTER (WHERE trials_per_device > 1) AS trial_abuse_devices,
    SUM(trials_per_device) FILTER (WHERE trials_per_device > 1) AS abused_trials_total,
    SUM(trials_per_device - 1) FILTER (WHERE trials_per_device > 1) AS extra_free_rider_trials
FROM dev_agg
""")

out("\nПолнота card_info в saved_payment_methods:")
run_query("""
SELECT
    COUNT(*) AS total_methods,
    COUNT(*) FILTER (WHERE card_info IS NOT NULL AND card_info != '' AND card_info != '{}') AS non_empty_card_info,
    COUNT(DISTINCT user_id) AS unique_users_with_methods
FROM saved_payment_methods
""")

out("\n=== 3. ПРОВЕРКА СДВИГА ЧАСОВЫХ ПОЯСОВ (users.created_at vs orders.created_at) ===")
run_query("""
WITH first_order AS (
    SELECT user_id, MIN(TRY_CAST(created_at AS TIMESTAMP)) AS first_ord_at
    FROM orders
    WHERE status = 'paid'
    GROUP BY 1
)
SELECT
    MIN(DATE_DIFF('minute', TRY_CAST(u.created_at AS TIMESTAMP), fo.first_ord_at)) AS min_diff_minutes,
    QUANTILE_CONT(DATE_DIFF('minute', TRY_CAST(u.created_at AS TIMESTAMP), fo.first_ord_at), 0.01) AS p01_diff_minutes,
    QUANTILE_CONT(DATE_DIFF('minute', TRY_CAST(u.created_at AS TIMESTAMP), fo.first_ord_at), 0.05) AS p05_diff_minutes,
    MEDIAN(DATE_DIFF('minute', TRY_CAST(u.created_at AS TIMESTAMP), fo.first_ord_at)) AS median_diff_minutes
FROM users u
JOIN first_order fo ON u.id = fo.user_id
WHERE u.created_at IS NOT NULL AND fo.first_ord_at IS NOT NULL
""")

out("\n=== 4. ПУТЬ ДО ПОКУПКИ С ПРИВЕДЕНИЕМ users.created_at К UTC (-3 ЧАСА) ===")
run_query("""
WITH first_real_order AS (
    SELECT
        o.user_id,
        MIN(TRY_CAST(o.created_at AS TIMESTAMP)) AS first_paid_at
    FROM orders o
    WHERE o.status = 'paid'
      AND (o.trial IS NULL OR o.trial = 'f')
      AND TRY_CAST(o.amount AS DOUBLE) > 1.0
    GROUP BY 1
),
first_trial AS (
    SELECT
        u.id AS user_id,
        TRY_CAST(u.created_at AS TIMESTAMP) - INTERVAL '3 hours' AS reg_at_utc,
        COALESCE(
            TRY_CAST(u.trial_used_at AS TIMESTAMP) - INTERVAL '3 hours',
            (SELECT MIN(TRY_CAST(o.created_at AS TIMESTAMP))
             FROM orders o WHERE o.user_id = u.id AND o.trial = 't' AND o.status = 'paid')
        ) AS trial_at_utc
    FROM users u
)
SELECT
    COUNT(*) AS total_users,
    COUNT(*) FILTER (WHERE ft.trial_at_utc IS NOT NULL) AS users_used_trial,
    COUNT(fro.user_id) AS total_paying_users,
    COUNT(fro.user_id) FILTER (WHERE ft.trial_at_utc IS NOT NULL) AS paid_after_trial,
    COUNT(fro.user_id) FILTER (WHERE ft.trial_at_utc IS NULL) AS paid_without_trial,
    ROUND(MEDIAN(DATE_DIFF('minute', ft.reg_at_utc, fro.first_paid_at)) FILTER (WHERE ft.trial_at_utc IS NOT NULL) / 1440.0, 2) AS median_days_with_trial,
    ROUND(QUANTILE_CONT(DATE_DIFF('minute', ft.reg_at_utc, fro.first_paid_at), 0.75) FILTER (WHERE ft.trial_at_utc IS NOT NULL) / 1440.0, 2) AS p75_days_with_trial,
    ROUND(MEDIAN(DATE_DIFF('minute', ft.reg_at_utc, fro.first_paid_at)) FILTER (WHERE ft.trial_at_utc IS NULL) / 1440.0, 2) AS median_days_no_trial,
    ROUND(QUANTILE_CONT(DATE_DIFF('minute', ft.reg_at_utc, fro.first_paid_at), 0.75) FILTER (WHERE ft.trial_at_utc IS NULL) / 1440.0, 2) AS p75_days_no_trial
FROM first_trial ft
LEFT JOIN first_real_order fro ON ft.user_id = fro.user_id
""")

out("\nСтруктура платных заказов по тарифам (смешанные валюты в orders.amount):")
run_query("""
SELECT
    p.id AS product_id,
    p.name AS tariff,
    p.amount AS base_price_usd,
    COUNT(*) AS paid_orders_cnt,
    COUNT(DISTINCT o.user_id) AS unique_buyers,
    ROUND(SUM(TRY_CAST(o.amount AS DOUBLE)), 2) AS total_revenue_raw
FROM orders o
JOIN product p ON o.product_id = p.id
WHERE o.status = 'paid'
GROUP BY 1, 2, 3
ORDER BY paid_orders_cnt DESC
""")

out("\n=== 5. РЕКЛАМА (500 МБ/ДЕНЬ), БЕСПЛАТНЫЕ НОДЫ И КОНВЕРСИЯ ===")
run_query("""
WITH paying AS (
    SELECT DISTINCT user_id FROM orders
    WHERE status = 'paid' AND (trial IS NULL OR trial = 'f') AND TRY_CAST(amount AS DOUBLE) > 1.0
),
ad_users AS (
    SELECT
        user_id,
        COUNT(*) AS total_ads,
        COUNT(DISTINCT DATE_TRUNC('day', TRY_CAST(created_at AS TIMESTAMP))) AS active_ad_days,
        ROUND(1.0 * COUNT(*) / NULLIF(COUNT(DISTINCT DATE_TRUNC('day', TRY_CAST(created_at AS TIMESTAMP))), 0), 2) AS avg_ads_per_active_day
    FROM adv_view_history
    GROUP BY 1
),
buckets AS (
    SELECT
        au.user_id,
        CASE
            WHEN au.avg_ads_per_active_day <= 2 THEN '1_light (1-2 ads/day)'
            WHEN au.avg_ads_per_active_day <= 5 THEN '2_medium (3-5 ads/day)'
            WHEN au.avg_ads_per_active_day <= 10 THEN '3_heavy (6-10 ads/day)'
            ELSE '4_extreme (>10 ads/day)'
        END AS ad_segment,
        CASE WHEN p.user_id IS NOT NULL THEN 1 ELSE 0 END AS is_paying
    FROM ad_users au
    LEFT JOIN paying p ON au.user_id = p.user_id
)
SELECT
    ad_segment,
    COUNT(*) AS users_cnt,
    SUM(is_paying) AS paying_users,
    ROUND(100.0 * SUM(is_paying) / COUNT(*), 2) AS conv_to_paid_pct
FROM buckets
GROUP BY 1
ORDER BY 1
""")

if conn_files:
    out("\nНагрузка на ноды: бесплатный пул (free_pool = 't') vs платный пул:")
    run_query("""
    SELECT
        COALESCE(n.free_pool, 'unknown') AS is_free_pool,
        COUNT(DISTINCT n.id) AS nodes_cnt,
        COUNT(*) AS total_connections,
        COUNT(DISTINCT cl.user_id) AS unique_users,
        ROUND(1.0 * COUNT(*) / NULLIF(COUNT(DISTINCT n.id), 0), 0) AS conns_per_node,
        ROUND(1.0 * COUNT(DISTINCT cl.user_id) / NULLIF(COUNT(DISTINCT n.id), 0), 0) AS users_per_node
    FROM user_connection_logs cl
    LEFT JOIN nodes n ON cl.node_id = n.id
    GROUP BY 1
    ORDER BY 1 DESC
    """)

out("\n=== 6. ДИАГНОСТИКА user_blocks, sessions И ОШИБОК АВТОРОВ ЛОГОВ ===")
run_query("""
SELECT
    type,
    block_reason,
    COUNT(*) AS cnt,
    MIN(block_start) AS min_start,
    MAX(block_start) AS max_start
FROM user_blocks
GROUP BY 1, 2
ORDER BY cnt DESC
""")

if "sessions" in schema and os.path.exists(os.path.join(ARCHIVE, "sessions.csv")):
    sess_cols = set(schema["sessions"])
    out("\nСводка по таблице sessions:")
    rev_expr = "COUNT(*) FILTER (WHERE revoked_at IS NOT NULL AND revoked_at != '')" if "revoked_at" in sess_cols else "0"
    exp_expr = "COUNT(*) FILTER (WHERE expired_at IS NOT NULL AND expired_at != '')" if "expired_at" in sess_cols else "0"
    run_query(f"""
    SELECT
        COUNT(*) AS total_sessions,
        COUNT(DISTINCT user_id) AS unique_users,
        {rev_expr} AS revoked_sessions,
        {exp_expr} AS with_expired_at
    FROM sessions
    """)

with open("logs_parsed_summary.json", encoding="utf-8") as f:
    logs_data = json.load(f)

con.execute("""
    CREATE TABLE log_users (
        user_id VARCHAR,
        zip_count INT,
        has_401 INT,
        has_429 INT,
        has_5xx INT,
        has_ws INT,
        has_dns_lookup INT,
        has_xray_doh INT,
        http_401_lines INT
    )
""")
con.executemany(
    "INSERT INTO log_users VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    [
        (
            uid,
            d["zip_count"],
            1 if "http_401_unauthorized" in d["flutter_categories"] else 0,
            1 if "http_429_rate_limit" in d["flutter_categories"] else 0,
            1 if "http_5xx_server_error" in d["flutter_categories"] else 0,
            1 if "websocket_exception" in d["flutter_categories"] else 0,
            1 if "socket_or_dns_failure" in d["flutter_categories"] else 0,
            1 if "dns_failed_timeout_or_other" in d["xray_categories"] else 0,
            d["http_401_lines"],
        )
        for uid, d in logs_data.items()
    ],
)

out("\nОшибки у платящих и бесплатных авторов логов:")
run_query("""
WITH paying AS (
    SELECT DISTINCT user_id FROM orders
    WHERE status = 'paid' AND (trial IS NULL OR trial = 'f') AND TRY_CAST(amount AS DOUBLE) > 1.0
)
SELECT
    CASE WHEN p.user_id IS NOT NULL THEN 'paying_log_users' ELSE 'free_log_users' END AS segment,
    COUNT(*) AS users_cnt,
    ROUND(100.0 * AVG(lu.has_401), 1) AS pct_401,
    ROUND(100.0 * AVG(lu.has_429), 1) AS pct_429,
    ROUND(100.0 * AVG(lu.has_5xx), 1) AS pct_5xx,
    ROUND(100.0 * AVG(lu.has_ws), 1) AS pct_ws,
    ROUND(100.0 * AVG(lu.has_dns_lookup), 1) AS pct_dns_lookup,
    ROUND(100.0 * AVG(lu.has_xray_doh), 1) AS pct_xray_doh,
    ROUND(AVG(lu.http_401_lines), 1) AS avg_401_lines
FROM log_users lu
LEFT JOIN paying p ON lu.user_id = p.user_id
GROUP BY 1
""")

with open("db_deep_report.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(report_lines) + "\n")
out("-> Сохранено в db_deep_report.txt")
