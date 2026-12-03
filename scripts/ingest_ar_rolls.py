"""
Batch ingest Arunachal Pradesh ECI Electoral Roll PDFs (from voters.eci.gov.in/?stateCode=S02)
into voters.db with state='AR'.
Usage:
  python scripts/ingest_ar_rolls.py path/to/ar_pdfs_folder_or_file.pdf
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from database import get_connection, init_db, update_constituency_stats
from pdf_parser import parse_electoral_roll_pdf


def ensure_ar_constituencies():
    hist_path = os.path.join(ROOT, "ar_election_history.json")
    if not os.path.exists(hist_path):
        return
    with open(hist_path, "r", encoding="utf-8") as f:
        hist = json.load(f)
    conn = get_connection()
    cur = conn.cursor()
    for _, item in hist.items():
        cur.execute(
            """
            INSERT OR IGNORE INTO constituencies (ac_no, ac_name, district, state)
            VALUES (?, ?, ?, 'AR')
            """,
            (item["ac_no"], item["ac_name"], item["district"]),
        )
    conn.commit()
    conn.close()


def ingest_path(target: str):
    init_db()
    ensure_ar_constituencies()
    if os.path.isdir(target):
        pdfs = sorted(glob.glob(os.path.join(target, "**", "*.pdf"), recursive=True))
    elif os.path.isfile(target) and target.lower().endswith(".pdf"):
        pdfs = [target]
    else:
        print(f"No PDFs found at: {target}")
        return

    print(f"Found {len(pdfs)} PDF(s) to ingest for state='AR'...")
    conn = get_connection()
    cur = conn.cursor()
    total_added = 0

    for idx, pdf_path in enumerate(pdfs, 1):
        try:
            meta, voters = parse_electoral_roll_pdf(pdf_path)
            added = 0
            for v in voters:
                cur.execute(
                    """
                    INSERT OR IGNORE INTO voters (
                        epic_no, name, relative_name, relation_type, house_no, age, gender,
                        ac_no, ac_name, part_no, polling_station_name, section_name, state
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'AR')
                    """,
                    (
                        v["epic_no"], v["name"], v["relative_name"], v["relation_type"],
                        v["house_no"], v["age"], v["gender"], v["ac_no"], v["ac_name"],
                        v["part_no"], v["polling_station_name"], v["section_name"],
                    ),
                )
                if cur.rowcount > 0:
                    added += 1
            total_added += added
            if idx % 20 == 0 or idx == len(pdfs):
                conn.commit()
                print(f"[{idx}/{len(pdfs)}] {os.path.basename(pdf_path)}: +{added} (total added: {total_added})")
        except Exception as e:
            print(f"[{idx}/{len(pdfs)}] ERROR {os.path.basename(pdf_path)}: {e}")

    conn.commit()
    conn.close()
    update_constituency_stats()
    print(f"Done! Total Arunachal Pradesh voters added: {total_added}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python scripts/ingest_ar_rolls.py <pdf_folder_or_file>")
        sys.exit(1)
    ingest_path(sys.argv[1])
