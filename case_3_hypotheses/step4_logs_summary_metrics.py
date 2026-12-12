import json
import statistics

with open("logs_parsed_summary.json", encoding="utf-8") as f:
    data = json.load(f)

lines_out = []
def out(msg=""):
    print(msg, flush=True)
    lines_out.append(msg)

users = list(data.values())
n = len(users)

c401_sorted = sorted([u["http_401_lines"] for u in users])
total_401 = sum(c401_sorted)
top10_cnt = max(1, int(round(n * 0.10)))
top10_share = 100.0 * sum(c401_sorted[-top10_cnt:]) / total_401

def pct(arr, q):
    idx = int(round((len(arr) - 1) * q))
    return arr[idx]

out("=== 1. РАСПРЕДЕЛЕНИЕ И КОНЦЕНТРАЦИЯ ОШИБОК 401 ===")
out(f"Всего пользователей в логах: {n}, всего строк 401: {total_401}")
out(f"Медиана: {statistics.median(c401_sorted)}, p90: {pct(c401_sorted, 0.90)}, p99: {pct(c401_sorted, 0.99)}, max: {c401_sorted[-1]}")
out(f"Доля топ-10% пользователей ({top10_cnt} чел.) в строках 401: {top10_share:.1f}%")

u_with_429 = [u["http_401_lines"] for u in users if "http_429_rate_limit" in u["flutter_categories"]]
u_no_429 = [u["http_401_lines"] for u in users if "http_429_rate_limit" not in u["flutter_categories"]]

multi_zip = [u for u in users if u["zip_count"] > 1]
single_zip = [u for u in users if u["zip_count"] == 1]
multi_429_pct = 100.0 * sum(1 for u in multi_zip if "http_429_rate_limit" in u["flutter_categories"]) / len(multi_zip)
single_429_pct = 100.0 * sum(1 for u in single_zip if "http_429_rate_limit" in u["flutter_categories"]) / len(single_zip)

out("\n=== 2. СВЯЗЬ 401 С 429 И ПОВТОРНЫМИ АРХИВАМИ ===")
out(f"Медиана строк 401 у пользователей с 429 (n={len(u_with_429)}): {statistics.median(u_with_429)}")
out(f"Медиана строк 401 у остальных (n={len(u_no_429)}): {statistics.median(u_no_429)}")
out(f"Доля с 429 при >1 архиве (n={len(multi_zip)}): {multi_429_pct:.1f}% vs при 1 архиве (n={len(single_zip)}): {single_429_pct:.1f}%")

v_2026_9 = [u for u in users if any(v.startswith("2026.9.") for v in u["versions"])]
v_2026_7_8 = [
    u for u in users
    if not any(v.startswith("2026.9.") for v in u["versions"])
    and any(v.startswith(("2026.7.", "2026.8.")) for v in u["versions"])
]
doh_9_pct = 100.0 * sum(1 for u in v_2026_9 if "dns_failed_timeout_or_other" in u["xray_categories"]) / len(v_2026_9)
doh_78_pct = 100.0 * sum(1 for u in v_2026_7_8 if "dns_failed_timeout_or_other" in u["xray_categories"]) / len(v_2026_7_8)

out("\n=== 3. СБОЙ DoH В XRAY ПО ВЕРСИЯМ ПРИЛОЖЕНИЯ ===")
out(f"Версия 2026.9.x (n={len(v_2026_9)}): {doh_9_pct:.1f}% пользователей со сбоем DoH")
out(f"Версия 2026.7–2026.8 (n={len(v_2026_7_8)}): {doh_78_pct:.1f}% пользователей со сбоем DoH")

with open("logs_metrics_report.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(lines_out) + "\n")
out("-> Сохранено в logs_metrics_report.txt")
