"""
Parameterized North East State Bootstrapper.
Fetches official ECI Constituency & District metadata from gateway-voters.eci.gov.in,
seeds `constituencies` in voters.db with composite key (state, ac_no), and
optionally fetches/verifies MyNeta candidate affidavits & election history JSONs.

Usage:
    python scripts/bootstrap_state.py --state AR
    python scripts/bootstrap_state.py --state AS
    python scripts/bootstrap_state.py --state ALL
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import requests
from bs4 import BeautifulSoup

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
import database

NE_STATES: Dict[str, Dict[str, Any]] = {
    "MN": {"name": "Manipur", "eci_code": "S14", "myneta": ["Manipur2022", "Manipur2017"]},
    "AR": {"name": "Arunachal Pradesh", "eci_code": "S02", "myneta": ["ArunachalPradesh2024", "ArunachalPradesh2019"]},
    "AS": {"name": "Assam", "eci_code": "S03", "myneta": ["Assam2021", "Assam2016"]},
    "ML": {"name": "Meghalaya", "eci_code": "S15", "myneta": ["Meghalaya2023", "Meghalaya2018"]},
    "TR": {"name": "Tripura", "eci_code": "S23", "myneta": ["Tripura2023", "Tripura2018"]},
    "NL": {"name": "Nagaland", "eci_code": "S17", "myneta": ["Nagaland2023", "Nagaland2018"]},
    "MZ": {"name": "Mizoram", "eci_code": "S16", "myneta": ["Mizoram2023", "Mizoram2018"]},
    "SK": {"name": "Sikkim", "eci_code": "S21", "myneta": ["Sikkim2024", "Sikkim2019"]},
}

ECI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://voters.eci.gov.in/",
    "Origin": "https://voters.eci.gov.in",
}


def fetch_eci_districts(eci_code: str) -> Dict[str, str]:
    url = f"https://gateway-voters.eci.gov.in/api/v1/common/districts/{eci_code}"
    try:
        r = requests.get(url, headers=ECI_HEADERS, timeout=20)
        if r.status_code == 200:
            data = r.json()
            rows = data if isinstance(data, list) else data.get("payload", data.get("data", []))
            out: Dict[str, str] = {}
            for d in rows or []:
                cd = str(d.get("districtCd") or d.get("districtCode") or d.get("distNo") or "").strip()
                nm = str(d.get("districtValue") or d.get("districtName") or d.get("distName") or "").strip()
                if cd and nm:
                    out[cd] = nm.title()
            return out
    except Exception as exc:
        print(f"  [warn] District fetch failed for {eci_code}: {exc}")
    return {}


def fetch_eci_constituencies(eci_code: str) -> List[Dict[str, Any]]:
    url = f"https://gateway-voters.eci.gov.in/api/v1/common/constituencies?stateCode={eci_code}"
    r = requests.get(url, headers=ECI_HEADERS, timeout=25)
    r.raise_for_status()
    data = r.json()
    rows = data if isinstance(data, list) else data.get("payload", data.get("data", []))
    return rows or []


def seed_state_constituencies(state_code: str) -> int:
    cfg = NE_STATES[state_code]
    eci_code = cfg["eci_code"]
    print(f"[{state_code}] Fetching ECI districts & constituencies for {cfg['name']} ({eci_code})...")
    dist_map = fetch_eci_districts(eci_code)
    rows = fetch_eci_constituencies(eci_code)
    if not rows:
        print(f"[{state_code}] WARNING: ECI returned 0 constituencies.")
        return 0

    database.init_db()
    conn = database.get_connection()
    cur = conn.cursor()
    seeded = 0
    for item in rows:
        ac_no = item.get("asmblyNo") or item.get("acNo") or item.get("ac_no")
        ac_name = item.get("asmblyName") or item.get("acName") or item.get("ac_name") or ""
        dist_cd = str(item.get("districtCd") or item.get("districtCode") or "").strip()
        dist_name = (
            item.get("districtName")
            or item.get("districtValue")
            or dist_map.get(dist_cd)
            or cfg["name"]
        )
        if not ac_no or not ac_name:
            continue
        ac_no_int = int(ac_no)
        ac_name_clean = re.sub(r"\s+", " ", str(ac_name)).strip().title()
        dist_clean = re.sub(r"\s+", " ", str(dist_name)).strip().title()
        cur.execute(
            """
            INSERT INTO constituencies (state, ac_no, ac_name, district)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(state, ac_no) DO UPDATE SET
                ac_name = excluded.ac_name,
                district = excluded.district
            """,
            (state_code, ac_no_int, ac_name_clean, dist_clean),
        )
        seeded += 1
    conn.commit()
    conn.close()
    print(f"[{state_code}] Seeded {seeded} constituencies in voters.db.")
    return seeded


def _parse_rupees(text: str) -> int:
    m = re.search(r"Rs\s*([\d,]+)", text or "")
    if not m:
        return 0
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return 0


def scrape_myneta_election(slug: str) -> List[Dict[str, Any]]:
    """Scrapes winner/candidate summary from MyNeta for an assembly election slug."""
    url = f"https://myneta.info/{slug}/index.php?action=summary&subAction=winners_analyzed&sort=candidate#summary"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    year_m = re.search(r"(\d{4})$", slug)
    year = int(year_m.group(1)) if year_m else 0
    try:
        r = requests.get(url, headers=headers, timeout=25)
        if r.status_code != 200:
            print(f"  [myneta] {slug} returned HTTP {r.status_code}")
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        records: List[Dict[str, Any]] = []
        for tr in soup.select("table tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) < 7:
                continue
            if not tds[0].isdigit():
                continue
            cand = tds[1]
            const_raw = tds[2]
            party = tds[3]
            crim = int(tds[4]) if tds[4].isdigit() else 0
            edu = tds[5]
            assets = _parse_rupees(tds[6])
            liabilities = _parse_rupees(tds[7]) if len(tds) > 7 else 0
            records.append(
                {
                    "year": year,
                    "slug": slug,
                    "candidate": cand,
                    "constituency": const_raw.title(),
                    "party": party,
                    "criminal_cases": crim,
                    "education": edu,
                    "assets_inr": assets,
                    "liabilities_inr": liabilities,
                }
            )
        return records
    except Exception as exc:
        print(f"  [myneta] Failed scraping {slug}: {exc}")
        return []


def ensure_state_affidavits(state_code: str, force: bool = False) -> None:
    if state_code == "MN":
        return
    st_lower = state_code.lower()
    aff_path = ROOT_DIR / f"{st_lower}_candidate_affidavits.json"
    if aff_path.exists() and not force:
        try:
            existing = json.loads(aff_path.read_text(encoding="utf-8"))
            count = len(existing) if isinstance(existing, list) else len(existing.get("records", []))
            print(f"[{state_code}] Existing {aff_path.name} verified ({count} records).")
            return
        except Exception:
            pass

    all_records: List[Dict[str, Any]] = []
    for slug in NE_STATES[state_code]["myneta"]:
        print(f"[{state_code}] Fetching MyNeta winners/affidavits for {slug}...")
        recs = scrape_myneta_election(slug)
        print(f"  -> {len(recs)} records")
        all_records.extend(recs)
        time.sleep(0.5)

    if all_records:
        aff_path.write_text(json.dumps(all_records, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[{state_code}] Saved {len(all_records)} records to {aff_path.name}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap NE State metadata & affidavits")
    parser.add_argument("--state", required=True, help="State code (AR, AS, ML, TR, NL, MZ, SK, MN, or ALL)")
    parser.add_argument("--skip-myneta", action="store_true", help="Skip MyNeta scraping")
    parser.add_argument("--force-myneta", action="store_true", help="Re-scrape MyNeta even if JSON exists")
    args = parser.parse_args()

    target = args.state.strip().upper()
    states = list(NE_STATES.keys()) if target == "ALL" else [target]
    for st in states:
        if st not in NE_STATES:
            print(f"Unknown state code: {st}")
            sys.exit(1)
        seed_state_constituencies(st)
        if not args.skip_myneta:
            ensure_state_affidavits(st, force=args.force_myneta)


if __name__ == "__main__":
    main()
