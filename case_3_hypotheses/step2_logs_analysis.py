import os
import re
import json
import time
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

ROOT = str(__import__("pathlib").Path(__file__).resolve().parent / "task")
LOGS_DIR = os.path.join(ROOT, "logs")
MAX_INNER_FILE_BYTES = 20 * 1024 * 1024
MAX_LINES_PER_FILE = 50_000

RE_OS = re.compile(r"\bOs\.(androidTv|android|macOs|windows|ios|huawei)\b")
RE_APP_VER = re.compile(r"App version[:\s]+([^\s,\)\]]+)", re.IGNORECASE)
RE_REQ_ID = re.compile(r"X-Request-ID[:\s]+([A-Za-z0-9\-]+)", re.IGNORECASE)
RE_API_PATH = re.compile(r"(api/v\d+/[A-Za-z0-9_/\-]+)")

RE_TS_PREFIX = re.compile(r"^[\[\(]?\d{4}[-/]\d{2}[-/]\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?[\]\)]?\s*")
RE_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
RE_IPV6 = re.compile(r"\[?[0-9a-fA-F:]{3,}:[0-9a-fA-F:]*\]?(?::\d+)?")
RE_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
RE_NUM = re.compile(r"\b\d{4,}\b")

FLUTTER_RULES = [
    ("http_401_unauthorized", re.compile(r"\b401\b|Unauthorized", re.IGNORECASE)),
    ("http_429_rate_limit", re.compile(r"\b429\b|Too Many Requests", re.IGNORECASE)),
    ("http_5xx_server_error", re.compile(r"\b50[0234]\b|Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout", re.IGNORECASE)),
    ("websocket_exception", re.compile(r"WebSocketException", re.IGNORECASE)),
    ("socket_or_dns_failure", re.compile(r"SocketException|Failed host lookup|Connection refused|Network is unreachable|Connection reset", re.IGNORECASE)),
    ("tls_handshake_error", re.compile(r"HandshakeException|CERTIFICATE_VERIFY_FAILED|TlsException", re.IGNORECASE)),
    ("timeout_exception", re.compile(r"TimeoutException|receiveTimeout|connectTimeout|sendTimeout", re.IGNORECASE)),
    ("dio_exception", re.compile(r"DioException|DioError", re.IGNORECASE)),
    ("subscription_or_trial_msg", re.compile(r"\b(trial|subscribe|subscription|quota|limit|expired|ban|blocked)\b", re.IGNORECASE)),
    ("ads_or_reward_msg", re.compile(r"\b(adv|ads|admob|yandex.*ad|rewarded|interstitial)\b", re.IGNORECASE)),
]

XRAY_RULES = [
    ("dns_failed_context_canceled", re.compile(r"app/dns:.*context canceled", re.IGNORECASE)),
    ("dns_failed_timeout_or_other", re.compile(r"app/dns:.*failed to retrieve response", re.IGNORECASE)),
    ("connection_reset_or_broken_pipe", re.compile(r"connection reset by peer|broken pipe|use of closed network connection", re.IGNORECASE)),
    ("io_timeout_or_eof", re.compile(r"i/o timeout|\bEOF\b", re.IGNORECASE)),
    ("outbound_or_dial_failure", re.compile(r"failed to dial|outbound|proxy/vless|proxy/trojan|proxy/vmess|socks", re.IGNORECASE)),
    ("tls_or_reality_handshake", re.compile(r"tls|handshake|reality|xtls|certificate", re.IGNORECASE)),
]

def normalize_line(line: str) -> str:
    s = RE_TS_PREFIX.sub("", line.strip())
    s = RE_UUID.sub("<UUID>", s)
    s = RE_IPV6.sub("<IPv6>", s)
    s = RE_IPV4.sub("<IPv4>", s)
    s = RE_NUM.sub("<NUM>", s)
    return s[:140]

def process_one_zip(item):
    user_id, incident_id, zpath = item
    res = {
        "user_id": user_id,
        "incident_id": incident_id,
        "ok": False,
        "error": None,
        "skipped": Counter(),
        "file_types": Counter(),
        "file_bytes": Counter(),
        "os": set(),
        "versions": set(),
        "flutter_cats": set(),
        "flutter_lines": Counter(),
        "flutter_401_ep": Counter(),
        "flutter_tpl": Counter(),
        "xray_cats": set(),
        "xray_lines": Counter(),
        "xray_tpl": Counter(),
        "http_401_lines": 0,
        "req_ids_cnt": 0,
    }
    try:
        with zipfile.ZipFile(zpath, "r") as zf:
            res["ok"] = True
            req_ids = set()
            for info in zf.infolist():
                if info.is_dir():
                    continue
                bname = os.path.basename(info.filename).lower()
                if bname == "vpn_access_log.txt" or "access_log" in bname:
                    res["skipped"][bname] += 1
                    continue
                if info.file_size > MAX_INNER_FILE_BYTES:
                    res["skipped"][f"{bname} (>20MB)"] += 1
                    continue

                ftype = "vpn_error_log.txt" if bname == "vpn_error_log.txt" else (
                    "flutter_client_log" if bname.endswith(".log") else bname
                )
                res["file_types"][ftype] += 1
                res["file_bytes"][ftype] += info.file_size

                text = zf.read(info).decode("utf-8", errors="replace")
                lines = text.splitlines()[:MAX_LINES_PER_FILE]

                if bname == "vpn_error_log.txt":
                    for line in lines:
                        line_s = line.strip()
                        if not line_s:
                            continue
                        matched = False
                        for cname, rx in XRAY_RULES:
                            if rx.search(line_s):
                                res["xray_lines"][cname] += 1
                                res["xray_cats"].add(cname)
                                matched = True
                        if matched or "[Error]" in line_s or "[Warning]" in line_s or "failed" in line_s.lower():
                            res["xray_tpl"][normalize_line(line_s)] += 1
                else:
                    for m in RE_OS.finditer(text[:200_000]):
                        res["os"].add(m.group(1))
                    for m in RE_APP_VER.finditer(text[:200_000]):
                        res["versions"].add(m.group(1))

                    for line in lines:
                        line_s = line.strip()
                        if not line_s:
                            continue
                        if "X-Request-ID" in line_s or "x-request-id" in line_s:
                            rm = RE_REQ_ID.search(line_s)
                            if rm:
                                req_ids.add(rm.group(1))

                        is_err_line = False
                        for cname, rx in FLUTTER_RULES:
                            if rx.search(line_s):
                                res["flutter_lines"][cname] += 1
                                res["flutter_cats"].add(cname)
                                is_err_line = True
                                if cname == "http_401_unauthorized":
                                    res["http_401_lines"] += 1
                                    ep = RE_API_PATH.search(line_s)
                                    if ep:
                                        res["flutter_401_ep"][ep.group(1)] += 1

                        if is_err_line or "Exception" in line_s or "Error" in line_s:
                            res["flutter_tpl"][normalize_line(line_s)] += 1
            res["req_ids_cnt"] = len(req_ids)
    except Exception as e:
        res["error"] = str(e)
    return res

def main():
    t0 = time.time()
    out_lines = []
    def log(msg=""):
        print(msg, flush=True)
        out_lines.append(msg)

    zip_files = []
    for root, _, files in os.walk(LOGS_DIR):
        for fn in files:
            if fn.lower().endswith(".zip"):
                full_path = os.path.join(root, fn)
                user_id = os.path.relpath(root, LOGS_DIR).split(os.sep)[0]
                zip_files.append((user_id, fn[:-4], full_path))

    zip_files.sort()
    total = len(zip_files)
    log(f"Найдено zip-архивов: {total}. Запускаю разбор в 4 потока...")

    total_ok = 0
    corrupt_zips = []
    skipped_large_files = Counter()
    inner_file_types = Counter()
    inner_file_bytes = Counter()

    zips_per_user = Counter()
    os_by_zip = Counter()
    os_by_user = defaultdict(set)
    ver_by_zip = Counter()

    flutter_zip_hits = Counter()
    flutter_user_hits = defaultdict(set)
    flutter_line_hits = Counter()
    flutter_401_endpoints = Counter()
    flutter_templates = Counter()

    xray_zip_hits = Counter()
    xray_user_hits = defaultdict(set)
    xray_line_hits = Counter()
    xray_templates = Counter()

    user_details = defaultdict(lambda: {
        "zip_count": 0,
        "incidents": [],
        "os": set(),
        "versions": set(),
        "flutter_categories": set(),
        "xray_categories": set(),
        "http_401_lines": 0,
        "unique_request_ids": 0,
    })

    with ProcessPoolExecutor(max_workers=4) as ex:
        for idx, r in enumerate(ex.map(process_one_zip, zip_files, chunksize=8), 1):
            if idx % 25 == 0 or idx == total:
                elapsed = time.time() - t0
                print(f"  Обработано: {idx}/{total} ({elapsed:.1f} сек)", flush=True)

            uid = r["user_id"]
            zips_per_user[uid] += 1
            ud = user_details[uid]
            ud["zip_count"] += 1
            ud["incidents"].append(r["incident_id"])

            if not r["ok"]:
                corrupt_zips.append((uid, r["incident_id"], r["error"]))
                continue

            total_ok += 1
            skipped_large_files.update(r["skipped"])
            inner_file_types.update(r["file_types"])
            inner_file_bytes.update(r["file_bytes"])

            for o in r["os"]:
                os_by_zip[o] += 1
                os_by_user[o].add(uid)
                ud["os"].add(o)
            for v in r["versions"]:
                ver_by_zip[v] += 1
                ud["versions"].add(v)
            for c in r["flutter_cats"]:
                flutter_zip_hits[c] += 1
                flutter_user_hits[c].add(uid)
                ud["flutter_categories"].add(c)
            for c in r["xray_cats"]:
                xray_zip_hits[c] += 1
                xray_user_hits[c].add(uid)
                ud["xray_categories"].add(c)

            flutter_line_hits.update(r["flutter_lines"])
            flutter_401_endpoints.update(r["flutter_401_ep"])
            flutter_templates.update(r["flutter_tpl"])

            xray_line_hits.update(r["xray_lines"])
            xray_templates.update(r["xray_tpl"])

            ud["http_401_lines"] += r["http_401_lines"]
            ud["unique_request_ids"] += r["req_ids_cnt"]

    log(f"\nУспешно разобрано архивов: {total_ok}, битых/ошибочных: {len(corrupt_zips)}")
    log(f"Уникальных пользователей с логами: {len(zips_per_user)}")
    counts_sorted = sorted(zips_per_user.values())
    log(f"Архивов на пользователя: min={counts_sorted[0]}, median={counts_sorted[len(counts_sorted)//2]}, max={counts_sorted[-1]}, >1 архива у {sum(1 for x in counts_sorted if x > 1)} чел.")
    log(f"Пропущенные тяжёлые файлы: {dict(skipped_large_files)}")

    log("\n=== 1. СОСТАВ ПОЛЕЗНЫХ ФАЙЛОВ В АРХИВАХ ===")
    for k, cnt in inner_file_types.most_common():
        log(f"  {k:<25} | файлов: {cnt:<6} | объём: {inner_file_bytes[k] / (1024*1024):.2f} МБ")

    log("\n=== 2. ПЛАТФОРМЫ (Os.*) В ЛОГАХ ИНЦИДЕНТОВ ===")
    for o, cnt in os_by_zip.most_common():
        log(f"  {o:<15} | архивов: {cnt:<5} | уникальных юзеров: {len(os_by_user[o])}")

    log("\n=== 3. ТОП-12 ВЕРСИЙ ПРИЛОЖЕНИЯ В ЛОГАХ ===")
    for v, cnt in ver_by_zip.most_common(12):
        log(f"  {v:<25} | архивов: {cnt}")

    log("\n=== 4. ОШИБКИ FLUTTER-КЛИЕНТА (*.log) ===")
    log(f"{'Категория':<28} | {'Юзеров':<7} | {'Архивов':<8} | {'Всего строк':<12}")
    log("-" * 64)
    for cname, _ in FLUTTER_RULES:
        log(f"{cname:<28} | {len(flutter_user_hits[cname]):<7} | {flutter_zip_hits[cname]:<8} | {flutter_line_hits[cname]:<12}")

    log("\nТоп эндпоинтов с ошибкой 401:")
    for ep, cnt in flutter_401_endpoints.most_common(10):
        log(f"  {ep:<40} | {cnt}")

    log("\n=== 5. ОШИБКИ ЯДРА XRAY (vpn_error_log.txt) ===")
    log(f"{'Категория':<32} | {'Юзеров':<7} | {'Архивов':<8} | {'Всего строк':<12}")
    log("-" * 68)
    for cname, _ in XRAY_RULES:
        log(f"{cname:<32} | {len(xray_user_hits[cname]):<7} | {xray_zip_hits[cname]:<8} | {xray_line_hits[cname]:<12}")

    log("\n=== 6. ТОП-15 ШАБЛОНОВ ОШИБОК FLUTTER ===")
    for tpl, cnt in flutter_templates.most_common(15):
        log(f"  [{cnt:>7}] {tpl}")

    log("\n=== 7. ТОП-15 ШАБЛОНОВ ОШИБОК XRAY ===")
    for tpl, cnt in xray_templates.most_common(15):
        log(f"  [{cnt:>7}] {tpl}")

    serializable = {
        uid: {
            "zip_count": d["zip_count"],
            "incidents": d["incidents"],
            "os": sorted(d["os"]),
            "versions": sorted(d["versions"]),
            "flutter_categories": sorted(d["flutter_categories"]),
            "xray_categories": sorted(d["xray_categories"]),
            "http_401_lines": d["http_401_lines"],
            "unique_request_ids": d["unique_request_ids"],
        }
        for uid, d in user_details.items()
    }
    with open("logs_parsed_summary.json", "w", encoding="utf-8") as f:
        json.dump(serializable, f, ensure_ascii=False, indent=2)

    with open("logs_report.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")

if __name__ == "__main__":
    main()
