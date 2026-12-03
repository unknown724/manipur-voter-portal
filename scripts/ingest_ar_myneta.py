"""
Ingest public ADR / MyNeta candidate affidavit records & AC winners for Arunachal Pradesh (2024 & 2019 Assembly).
Saves `ar_candidate_affidavits.json` and `ar_election_history.json` (60 ACs).
"""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from bs4 import BeautifulSoup
import urllib3
urllib3.disable_warnings()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AFF_OUT = os.path.join(ROOT, "ar_candidate_affidavits.json")
HIST_OUT = os.path.join(ROOT, "ar_election_history.json")
HEADERS = {"User-Agent": "Mozilla/5.0"}

# Official 60 ACs of Arunachal Pradesh with District & Region
AR_ACS = [
    (1, "Lumla", "Tawang", "Western Belt"),
    (2, "Tawang", "Tawang", "Western Belt"),
    (3, "Mukto", "Tawang", "Western Belt"),
    (4, "Dirang", "West Kameng", "Western Belt"),
    (5, "Kalaktang", "West Kameng", "Western Belt"),
    (6, "Thrizino-Buragaon", "West Kameng", "Western Belt"),
    (7, "Bomdila", "West Kameng", "Western Belt"),
    (8, "Bameng", "East Kameng", "Western Belt"),
    (9, "Chayangtajo", "East Kameng", "Western Belt"),
    (10, "Seppa East", "East Kameng", "Western Belt"),
    (11, "Seppa West", "East Kameng", "Western Belt"),
    (12, "Pakke-Kessang", "Pakke-Kessang", "Western Belt"),
    (13, "Itanagar", "Papum Pare", "Capital & Subansiri"),
    (14, "Doimukh", "Papum Pare", "Capital & Subansiri"),
    (15, "Sagalee", "Papum Pare", "Capital & Subansiri"),
    (16, "Yachuli", "Lower Subansiri", "Capital & Subansiri"),
    (17, "Ziro-Hapoli", "Lower Subansiri", "Capital & Subansiri"),
    (18, "Palin", "Kra Daadi", "Capital & Subansiri"),
    (19, "Nyapin", "Kurung Kumey", "Capital & Subansiri"),
    (20, "Tali", "Kra Daadi", "Capital & Subansiri"),
    (21, "Koloriang", "Kurung Kumey", "Capital & Subansiri"),
    (22, "Nacho", "Upper Subansiri", "Capital & Subansiri"),
    (23, "Taliha", "Upper Subansiri", "Capital & Subansiri"),
    (24, "Daporijo", "Upper Subansiri", "Capital & Subansiri"),
    (25, "Raga", "Kamle", "Capital & Subansiri"),
    (26, "Damporijo", "Upper Subansiri", "Capital & Subansiri"),
    (27, "Liromoba", "West Siang", "Siang Belt"),
    (28, "Likabali", "Lower Siang", "Siang Belt"),
    (29, "Basar", "Lepa Rada", "Siang Belt"),
    (30, "Along West", "West Siang", "Siang Belt"),
    (31, "Along East", "West Siang", "Siang Belt"),
    (32, "Rumgong", "Siang", "Siang Belt"),
    (33, "Mechuka", "Shi-Yomi", "Siang Belt"),
    (34, "Tuting-Yingkiong", "Upper Siang", "Siang Belt"),
    (35, "Pangin", "Siang", "Siang Belt"),
    (36, "Nari-Koyu", "Lower Siang", "Siang Belt"),
    (37, "Pasighat West", "East Siang", "Siang Belt"),
    (38, "Pasighat East", "East Siang", "Siang Belt"),
    (39, "Mebo", "East Siang", "Siang Belt"),
    (40, "Mariyang-Geku", "Upper Siang", "Siang Belt"),
    (41, "Anini", "Dibang Valley", "Eastern & TCL"),
    (42, "Dambuk", "Lower Dibang Valley", "Eastern & TCL"),
    (43, "Roing", "Lower Dibang Valley", "Eastern & TCL"),
    (44, "Tezu", "Lohit", "Eastern & TCL"),
    (45, "Hayuliang", "Anjaw", "Eastern & TCL"),
    (46, "Chowkham", "Namsai", "Eastern & TCL"),
    (47, "Namsai", "Namsai", "Eastern & TCL"),
    (48, "Lekang", "Namsai", "Eastern & TCL"),
    (49, "Bordumsa-Diyum", "Changlang", "Eastern & TCL"),
    (50, "Miao", "Changlang", "Eastern & TCL"),
    (51, "Nampong", "Changlang", "Eastern & TCL"),
    (52, "Changlang South", "Changlang", "Eastern & TCL"),
    (53, "Changlang North", "Changlang", "Eastern & TCL"),
    (54, "Namsang", "Tirap", "Eastern & TCL"),
    (55, "Khonsa East", "Tirap", "Eastern & TCL"),
    (56, "Khonsa West", "Tirap", "Eastern & TCL"),
    (57, "Borduria-Bogapani", "Tirap", "Eastern & TCL"),
    (58, "Kanubari", "Longding", "Eastern & TCL"),
    (59, "Longding-Pumao", "Longding", "Eastern & TCL"),
    (60, "Pongchau-Wakka", "Longding", "Eastern & TCL"),
]

def norm_ac(s: str) -> str:
    s = re.sub(r"\([^)]*\)", "", s or "")
    return re.sub(r"[^A-Za-z0-9]", "", s).upper()

def norm_cand(s: str) -> str:
    s = re.sub(r"\b(winner|dr|shri|smt|mr|mrs|ms|late)\b\.?", "", s or "", flags=re.I)
    s = re.sub(r"[^A-Za-z0-9\s]", " ", s)
    return " ".join(s.upper().split())

def parse_inr(text: str) -> int:
    m = re.search(r"Rs\.?\s*([0-9,]+)", text or "", flags=re.I)
    if not m:
        return 0
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return 0

def fmt_inr(val: int) -> str:
    if val >= 10_000_000:
        return f"₹{val / 10_000_000:.2f} Cr"
    if val >= 100_000:
        return f"₹{val / 100_000:.2f} L"
    return f"₹{val:,}" if val > 0 else "₹0"

AC_LOOKUP = {norm_ac(n): (no, n) for no, n, _, _ in AR_ACS}
AC_ALIASES = {
    "TUTINGYINKIONG": (34, "Tuting-Yingkiong"),
    "PONGCHAUWAKKA": (60, "Pongchau-Wakka"),
    "PONGCHOWWAKKA": (60, "Pongchau-Wakka"),
    "DUMPORIJO": (26, "Damporijo"),
    "ZIRAHAPOLI": (17, "Ziro-Hapoli"),
    "MARIYANGGEKU": (40, "Mariyang-Geku"),
    "MARIANGGEKU": (40, "Mariyang-Geku"),
    "PAKKEKASANG": (12, "Pakke-Kessang"),
    "PAKKEKESSANG": (12, "Pakke-Kessang"),
    "THRIZINOBURAGAON": (6, "Thrizino-Buragaon"),
    "THIRIZINOBURAGAON": (6, "Thrizino-Buragaon"),
    "BORDURIABOGAPANI": (57, "Borduria-Bogapani"),
    "BORDURIABAGAPANI": (57, "Borduria-Bogapani"),
    "CHYANGTAJO": (9, "Chayangtajo"),
    "PONGCHAOWAKKA": (60, "Pongchau-Wakka"),
    "MECHUKHA": (33, "Mechuka"),
}
AC_LOOKUP.update(AC_ALIASES)

def fetch_year(year: int, base_url: str):
    r = requests.get(base_url, headers=HEADERS, timeout=25, verify=False)
    soup = BeautifulSoup(r.text, "html.parser")
    links = []
    seen = set()
    unmatched = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "constituency_id=" in href and href not in seen:
            seen.add(href)
            ac_raw = a.get_text(" ", strip=True)
            k = norm_ac(ac_raw)
            if k in AC_LOOKUP:
                ac_no, ac_name = AC_LOOKUP[k]
                full = href if href.startswith("http") else base_url.rstrip("/") + "/" + href.lstrip("/")
                links.append((ac_no, ac_name, full))
            else:
                unmatched.append(ac_raw)
    if unmatched:
        print(f"Year {year} unmatched ACs ({len(unmatched)}): {unmatched[:10]}")

    def find_cand_table(sp):
        for t in sp.find_all("table"):
            txt = t.get_text(" ", strip=True)
            if "Candidate" in txt and "Party" in txt and "Total Assets" in txt:
                return t
        return None

    records = []
    def scrape_one(item):
        ac_no, ac_name, url = item
        out = []
        resp = None
        for attempt in range(3):
            try:
                resp = requests.get(url, headers=HEADERS, timeout=25, verify=False)
                if resp.status_code == 200:
                    break
            except Exception:
                pass
        if not resp or resp.status_code != 200:
            return out
        sp = BeautifulSoup(resp.text, "html.parser")
        tbl = find_cand_table(sp)
        if not tbl:
            return out
        for tr in tbl.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) < 6:
                continue
            cand_raw = tds[1].get_text(" ", strip=True)
            is_winner = 1 if "winner" in cand_raw.lower() else 0
            cand_name = re.sub(r"\bWinner\b", "", cand_raw, flags=re.I).strip()
            party = tds[2].get_text(" ", strip=True) or "IND"
            try:
                cases = int(re.sub(r"[^0-9]", "", tds[3].get_text(strip=True)) or "0")
            except ValueError:
                cases = 0
            edu = tds[4].get_text(" ", strip=True)
            try:
                age = int(re.sub(r"[^0-9]", "", tds[5].get_text(strip=True)) or "0") or None
            except ValueError:
                age = None
            assets_txt = tds[6].get_text(" ", strip=True) if len(tds) > 6 else ""
            liab_txt = tds[7].get_text(" ", strip=True) if len(tds) > 7 else ""
            assets_val = parse_inr(assets_txt)
            liab_val = parse_inr(liab_txt)
            out.append({
                "year": year,
                "ac_no": ac_no,
                "ac_name": ac_name,
                "name": cand_name,
                "norm_name": norm_cand(cand_name),
                "party": party,
                "is_winner": is_winner,
                "criminal_cases": cases,
                "education": edu,
                "age": age,
                "total_assets_inr": assets_val,
                "total_assets_display": fmt_inr(assets_val),
                "liabilities_inr": liab_val,
                "liabilities_display": fmt_inr(liab_val),
            })
        return out

    with ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(scrape_one, links):
            records.extend(res)
    print(f"Year {year}: matched {len(links)} ACs, scraped {len(records)} candidate affidavits")
    return records

if __name__ == "__main__":
    all_recs = []
    all_recs.extend(fetch_year(2024, "https://www.myneta.info/ArunachalPradesh2024/"))
    all_recs.extend(fetch_year(2019, "https://www.myneta.info/ArunachalPradesh2019/"))
    with open(AFF_OUT, "w", encoding="utf-8") as f:
        json.dump(all_recs, f, ensure_ascii=False, indent=2)

    # Build initial ar_election_history.json for all 60 ACs
    by_ac_yr = {}
    for r in all_recs:
        if r["is_winner"]:
            by_ac_yr[(r["ac_no"], r["year"])] = r
    hist = {}
    for ac_no, ac_name, district, region in AR_ACS:
        w24 = by_ac_yr.get((ac_no, 2024), {})
        w19 = by_ac_yr.get((ac_no, 2019), {})
        hist[str(ac_no)] = {
            "ac_no": ac_no,
            "ac_name": ac_name,
            "district": district,
            "region": region,
            "pc_name": "Arunachal West" if ac_no <= 33 else "Arunachal East",
            "y2019": {"winner": w19.get("name", "--"), "party": w19.get("party", "IND")},
            "y2024": {"winner": w24.get("name", "--"), "party": w24.get("party", "IND")},
        }
    with open(HIST_OUT, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(all_recs)} affidavits to {AFF_OUT} and {len(hist)} ACs to {HIST_OUT}")
