import argparse
import os
import random
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

# Ordered smaller states first so 7 states complete before large AS (126 ACs)
STATE_TO_ECI = {
    "AR": "S02",
    "MN": "S14",
    "ML": "S15",
    "MZ": "S16",
    "NL": "S17",
    "SK": "S21",
    "TR": "S23",
    "AS": "S03",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Origin": "https://voters.eci.gov.in",
    "Referer": "https://voters.eci.gov.in/",
    "appName": "ELECTORAL_ROLL",
}

CANDIDATE_ROLLS = [
    ("2027", "ssr-draftroll", "SSR-DraftRoll-Revision1"),
    ("2027", "ssr-finalroll", "SSR-FinalRoll-Revision1"),
    ("2027", "sir-draftroll", "SIR-DraftRoll-Revision1"),
    ("2027", "sir-finalroll", "SIR-FinalRoll-Revision1"),
    ("2026", "finalroll", "FinalRoll-Revision1"),
    ("2026", "ssr-finalroll", "SSR-FinalRoll-Revision1"),
    ("2026", "ssr-draftroll", "SSR-DraftRoll-Revision1"),
    ("2026", "sir-finalroll", "SIR-FinalRoll-Revision1"),
    ("2026", "sir-draftroll", "SIR-DraftRoll-Revision1"),
    ("2027", "ssr-draftroll", "SSR-DraftRoll"),
    ("2027", "ssr-finalroll", "SSR-FinalRoll"),
    ("2026", "finalroll", "FinalRoll"),
    ("2026", "draftroll", "DraftRoll"),
    ("2026", "finalroll", "FinalRoll-Revision2"),
    ("2025", "finalroll", "FinalRoll-Revision1"),
]

CANDIDATE_LANGS = ["ENG", "ASM", "BEN", "HIN", "MNI", "BOD"]

rate_limited = threading.Event()


def sanitize(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", (name or "").strip()).strip("_") or "UNKNOWN"


def build_proxies(proxy_url: str | None) -> dict | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def get_public_ip(proxies: dict | None = None) -> str:
    for endpoint in ("https://api.ipify.org", "https://icanhazip.com", "https://ifconfig.me/ip"):
        try:
            r = requests.get(endpoint, proxies=proxies, timeout=8)
            if r.status_code == 200:
                return r.text.strip()
        except Exception:
            continue
    return "unknown"


def rotate_ip_via_adb() -> bool:
    try:
        print("  [ADB] Toggling Android mobile data off...")
        subprocess.run(["adb", "shell", "svc", "data", "disable"], check=True, timeout=10)
        time.sleep(4)
        print("  [ADB] Toggling Android mobile data back on...")
        subprocess.run(["adb", "shell", "svc", "data", "enable"], check=True, timeout=10)
        time.sleep(6)
        return True
    except Exception as e:
        print(f"  [ADB] Could not toggle mobile data automatically: {e}")
        return False


def wait_for_recovery(args, proxies: dict | None):
    old_ip = get_public_ip(proxies)
    print(f"\n\a[PAUSED] Firewall rate-limit hit (HTTP 403/429). Current IP: {old_ip}")

    if args.adb_rotate:
        if rotate_ip_via_adb():
            new_ip = get_public_ip(proxies)
            if new_ip != "unknown" and new_ip != old_ip:
                print(f"[RESUMING] New mobile IP assigned: {new_ip}\n")
                rate_limited.clear()
                return

    print(f"Waiting up to {args.cooldown}s for cooldown — OR toggle Airplane Mode / switch VPN now to resume immediately...")
    deadline = time.time() + args.cooldown
    while time.time() < deadline:
        time.sleep(10)
        new_ip = get_public_ip(proxies)
        if old_ip != "unknown" and new_ip != "unknown" and new_ip != old_ip:
            print(f"[RESUMING] IP change detected ({old_ip} -> {new_ip})!\n")
            rate_limited.clear()
            return
        remaining = int(deadline - time.time())
        if remaining > 0:
            print(f"  ...still paused (IP: {new_ip}, {remaining}s left in cooldown)")

    print("[RESUMING] Cooldown finished. Testing connection...\n")
    rate_limited.clear()


def build_pdf_url(year: str, eci_upper: str, roll_folder: str, ac_no: int, roll_tag: str, lang: str, part_no: int) -> str:
    return (
        f"https://voters.eci.gov.in/eroll/{year}/{eci_upper.lower()}/{roll_folder}/"
        f"{ac_no}/{year}-EROLLGEN-{eci_upper}-{ac_no}-{roll_tag}-{lang}-{part_no}-WI.pdf"
    )


def get_constituencies(session: requests.Session, eci_code: str):
    url = f"https://gateway-voters.eci.gov.in/api/v1/common/constituencies?stateCode={eci_code}"
    r = session.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()
    return data.get("payload", []) if isinstance(data, dict) else data


def get_parts(session: requests.Session, eci_code: str, district_cd: str, ac_no: int):
    url = "https://gateway-voters.eci.gov.in/api/v1/printing-publish/get-part-list"
    payload = {"stateCd": eci_code, "districtCd": district_cd, "acNumber": ac_no}
    r = session.post(url, json=payload, timeout=20)
    r.raise_for_status()
    data = r.json()
    return data.get("payload", []) if isinstance(data, dict) else data


def probe_url(url: str, proxies: dict | None) -> int:
    try:
        with requests.get(url, headers=HEADERS, proxies=proxies, stream=True, timeout=12) as r:
            if r.status_code in (403, 429):
                rate_limited.set()
            return r.status_code
    except Exception:
        return 0


def resolve_roll_config(eci_upper: str, sample_ac: int, sample_part: int, args, proxies: dict | None):
    primary = (args.year, args.roll_folder, args.roll_tag, args.lang)
    while True:
        status = probe_url(
            build_pdf_url(primary[0], eci_upper, primary[1], sample_ac, primary[2], primary[3], sample_part),
            proxies,
        )
        if status == 200:
            return primary
        if rate_limited.is_set():
            wait_for_recovery(args, proxies)
            continue
        break

    if args.no_auto_detect:
        return None

    langs = [args.lang] + [l for l in CANDIDATE_LANGS if l != args.lang]
    for year, folder, tag in CANDIDATE_ROLLS:
        for lang in langs:
            if (year, folder, tag, lang) == primary:
                continue
            code = probe_url(build_pdf_url(year, eci_upper, folder, sample_ac, tag, lang, sample_part), proxies)
            if code == 200:
                return (year, folder, tag, lang)
            if rate_limited.is_set():
                wait_for_recovery(args, proxies)
            time.sleep(0.25)
    return None


def download_one(url: str, out_path: str, min_delay: float, max_delay: float, proxies: dict | None):
    if rate_limited.is_set():
        return "PAUSED", url, out_path, 0

    if os.path.exists(out_path) and os.path.getsize(out_path) > 5000:
        return "SKIP", url, out_path, 0

    if max_delay > 0:
        time.sleep(random.uniform(min_delay, max_delay))

    if rate_limited.is_set():
        return "PAUSED", url, out_path, 0

    try:
        r = requests.get(url, headers=HEADERS, proxies=proxies, timeout=30)
        if r.status_code == 200 and r.content[:4] == b"%PDF":
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, "wb") as f:
                f.write(r.content)
            return "OK", url, out_path, len(r.content)

        if r.status_code in (403, 429):
            rate_limited.set()
            return f"BLOCKED ({r.status_code})", url, out_path, 0

        return f"HTTP {r.status_code}", url, out_path, 0
    except Exception as e:
        return f"ERR: {e}", url, out_path, 0


def run_state(session: requests.Session, state: str, args, proxies: dict | None):
    eci_upper = STATE_TO_ECI[state]
    effective_workers = min(args.workers, 4) if state == "AS" else args.workers

    try:
        acs = get_constituencies(session, eci_upper)
    except Exception as e:
        print(f"[{state}] Failed to fetch constituencies: {e}")
        return (0, 0, 0)

    if args.ac is not None:
        acs = [a for a in acs if int(a.get("asmblyNo", 0)) == args.ac]

    if not acs:
        print(f"[{state}] No constituencies found.")
        return (0, 0, 0)

    first_ac = acs[0]
    first_ac_no = int(first_ac.get("asmblyNo", 1))
    try:
        first_parts = get_parts(session, eci_upper, first_ac.get("districtCd"), first_ac_no)
    except Exception as e:
        print(f"[{state}] Failed to fetch sample parts: {e}")
        return (0, 0, 0)

    sample_part = int(first_parts[0].get("partNumber", 1)) if first_parts else 1

    cfg = resolve_roll_config(eci_upper, first_ac_no, sample_part, args, proxies)
    if not cfg:
        print(f"[{state} ({eci_upper})] No matching CDN roll path found (tested AC {first_ac_no} Part {sample_part}).")
        return (0, 0, 0)

    year, roll_folder, roll_tag, lang = cfg
    print(f"\n==========================================")
    print(f"State: {state} ({eci_upper}) | ACs: {len(acs)} | Workers: {effective_workers}")
    print(f"Roll:  {year}/{roll_folder} | {roll_tag} | Lang: {lang}")
    print(f"==========================================")

    if args.probe_only:
        return (0, 0, 0)

    state_ok = state_skip = state_fail = 0

    for ac in acs:
        ac_no = int(ac.get("asmblyNo", 0))
        ac_name = ac.get("asmblyName", f"AC_{ac_no}")
        dist_cd = ac.get("districtCd")
        out_dir = os.path.join("downloads", state, f"AC_{ac_no:02d}_{sanitize(ac_name)}")

        try:
            parts = get_parts(session, eci_upper, dist_cd, ac_no)
        except Exception as e:
            print(f"  [WARN] Could not fetch part list for AC {ac_no:02d}: {e}")
            continue

        print(f"\n=== {state} | AC {ac_no:02d}: {ac_name} ({len(parts)} parts) ===")

        ac_lang = lang
        if parts and state == "AS":
            sample_p = int(parts[0].get("partNumber", 1))
            if probe_url(build_pdf_url(year, eci_upper, roll_folder, ac_no, roll_tag, ac_lang, sample_p), proxies) == 404:
                for alt_lang in CANDIDATE_LANGS:
                    if alt_lang == ac_lang:
                        continue
                    if probe_url(build_pdf_url(year, eci_upper, roll_folder, ac_no, roll_tag, alt_lang, sample_p), proxies) == 200:
                        ac_lang = alt_lang
                        print(f"  [LANG] Switched AC {ac_no:02d} language to {ac_lang}")
                        break

        pending = []
        for p in parts:
            part_no = int(p.get("partNumber", 0))
            url = build_pdf_url(year, eci_upper, roll_folder, ac_no, roll_tag, ac_lang, part_no)
            out_path = os.path.join(out_dir, f"Part_{part_no:03d}.pdf")
            pending.append((url, out_path))

        ok = skip = fail = 0
        while pending:
            retry_queue = []
            with ThreadPoolExecutor(max_workers=effective_workers) as pool:
                futures = [
                    pool.submit(download_one, u, p, args.min_delay, args.max_delay, proxies)
                    for u, p in pending
                ]
                for fut in as_completed(futures):
                    status, url, path, size = fut.result()
                    if status == "OK":
                        ok += 1
                        print(f"  [OK] {os.path.basename(path)} ({size // 1024} KB)")
                    elif status == "SKIP":
                        skip += 1
                    elif status == "PAUSED" or status.startswith("BLOCKED"):
                        retry_queue.append((url, path))
                    else:
                        fail += 1
                        print(f"  [FAIL] {os.path.basename(path)} -> {status}")

            pending = retry_queue
            if rate_limited.is_set() and pending:
                wait_for_recovery(args, proxies)

        state_ok += ok
        state_skip += skip
        state_fail += fail
        print(f"  Summary {state} AC {ac_no:02d}: {ok} downloaded, {skip} skipped, {fail} failed")

        if args.ac_delay > 0 and ok > 0:
            time.sleep(args.ac_delay)

    print(f"\n>>> Finished {state}: {state_ok} downloaded, {state_skip} skipped, {state_fail} failed <<<")
    return (state_ok, state_skip, state_fail)


def main():
    parser = argparse.ArgumentParser(description="Self-Healing Multi-State ECI Roll Downloader")
    parser.add_argument("--state", default="ALL", help="ALL (default), single code (e.g. MN), or comma list")
    parser.add_argument("--ac", type=int, default=None, help="Single AC number (omit for all ACs)")
    parser.add_argument("--year", default="2027", help="Revision year (default: 2027)")
    parser.add_argument("--roll-folder", default="ssr-draftroll", help="CDN roll folder (default: ssr-draftroll)")
    parser.add_argument("--roll-tag", default="SSR-DraftRoll-Revision1", help="Filename roll tag")
    parser.add_argument("--lang", default="ENG", help="Preferred language code (default: ENG)")
    parser.add_argument("--workers", type=int, default=5, help="Parallel threads per state (default: 5)")
    parser.add_argument("--min-delay", type=float, default=0.30, help="Min jitter delay in seconds (default: 0.30)")
    parser.add_argument("--max-delay", type=float, default=0.90, help="Max jitter delay in seconds (default: 0.90)")
    parser.add_argument("--ac-delay", type=float, default=1.5, help="Pause between ACs in seconds (default: 1.5)")
    parser.add_argument("--state-delay", type=float, default=4.0, help="Pause between states in seconds (default: 4.0)")
    parser.add_argument("--cooldown", type=int, default=300, help="Auto-resume cooldown seconds if IP unchanged (default: 300)")
    parser.add_argument("--proxy", default=None, help="Optional proxy URL (e.g. http://user:pass@host:port)")
    parser.add_argument("--adb-rotate", action="store_true", help="Auto-toggle Android USB-tethered mobile data on rate-limit")
    parser.add_argument("--no-auto-detect", action="store_true", help="Disable fallback roll/language probing")
    parser.add_argument("--probe-only", action="store_true", help="Only verify roll path for target state(s)")
    args = parser.parse_args()

    proxies = build_proxies(args.proxy)
    print(f"Active outbound IP: {get_public_ip(proxies)}")

    raw = args.state.upper().strip()
    if raw == "ALL":
        states = list(STATE_TO_ECI.keys())
    else:
        states = [s.strip() for s in raw.split(",") if s.strip()]

    session = requests.Session()
    session.headers.update(HEADERS)
    if proxies:
        session.proxies.update(proxies)

    totals = {}
    try:
        for idx, st in enumerate(states):
            if st not in STATE_TO_ECI:
                print(f"Unknown state code: {st}")
                continue
            ok, skip, fail = run_state(session, st, args, proxies)
            totals[st] = (ok, skip, fail)
            if not args.probe_only and idx < len(states) - 1 and args.state_delay > 0 and ok > 0:
                time.sleep(args.state_delay)
    except KeyboardInterrupt:
        print("\n[INTERRUPTED] Stopped cleanly by user. Re-run the same command to resume.")

    if totals and not args.probe_only:
        print("\n================ GRAND SUMMARY ================")
        for st, (ok, skip, fail) in totals.items():
            print(f"  {st}: {ok} downloaded | {skip} skipped | {fail} failed")
        print("===============================================")


if __name__ == "__main__":
    main()