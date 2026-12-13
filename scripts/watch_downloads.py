"""
Parallel Electoral Roll Folder Watcher & Ingestor.
Monitors `downloads/{STATE}/` (or runs once with `--once`), parses PDFs in parallel
using ProcessPoolExecutor + pdf_parser.parse_electoral_roll_pdf(), classifies them into
`downloads/{STATE}/AC_{ac_no:02d}_{AC_Name}/Part_{part_no:03d}.pdf`, upserts into
voters.db (`voters`, `voters_fts`, `roll_ingest_progress`), and refreshes constituency stats.
"""
import argparse
import os
import re
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
import database
import pdf_parser
from scripts.romanize_indic import romanize_indic

DOWNLOADS_ROOT = ROOT_DIR / "downloads"


def _sanitize_ac(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", (name or "Unknown").strip()).strip("_") or "Unknown"


def _parse_worker(args: Tuple[str, str]) -> Tuple[str, Dict[str, Any], List[Dict[str, Any]]]:
    pdf_path, state_code = args
    meta, voters = pdf_parser.parse_electoral_roll_pdf(pdf_path, state_code=state_code)
    return pdf_path, meta, voters


def ingest_directory(
    target_dir: Path,
    state_code: str,
    max_workers: Optional[int] = None,
    organize: bool = True,
) -> Dict[str, Any]:
    """
    Parses all PDFs under `target_dir` in parallel, organizes them into
    `downloads/{STATE}/AC_{ac_no:02d}_{AC_Name}/Part_{part_no:03d}.pdf` when `organize=True`,
    and upserts voters + roll_ingest_progress into voters.db.
    """
    st = state_code.strip().upper()
    if not target_dir.exists():
        return {"state": st, "files": 0, "ingested_voters": 0, "scanned_skipped": 0, "errors": 0}

    pdfs = sorted(str(p) for p in target_dir.rglob("*.pdf"))
    if not pdfs:
        return {"state": st, "files": 0, "ingested_voters": 0, "scanned_skipped": 0, "errors": 0}

    database.init_db()
    conn = database.get_connection()
    cur = conn.cursor()

    # Skip already-ingested identical paths when in watcher mode
    cur.execute(
        "SELECT pdf_path FROM roll_ingest_progress WHERE state = ? AND status = 'ingested' AND pdf_path IS NOT NULL",
        (st,),
    )
    already_done = {row[0] for row in cur.fetchall()}
    pending_pdfs = [p for p in pdfs if p not in already_done]
    if not pending_pdfs:
        conn.close()
        return {"state": st, "files": 0, "ingested_voters": 0, "scanned_skipped": 0, "errors": 0}

    workers = max_workers or min(4, max(1, (os.cpu_count() or 2) - 1))
    total_voters = 0
    scanned_skipped = 0
    errors = 0
    processed_files = 0

    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_parse_worker, (p, st)): p for p in pending_pdfs}
        for fut in as_completed(futures):
            src_path = futures[fut]
            try:
                _, meta, voters = fut.result()
                ac_no = int(meta.get("ac_no") or 0)
                part_no = int(meta.get("part_no") or 0)
                ac_name = meta.get("ac_name") or f"AC_{ac_no}"

                if meta.get("is_scanned"):
                    scanned_skipped += 1
                    if ac_no and part_no:
                        cur.execute(
                            """
                            INSERT INTO roll_ingest_progress (state, ac_no, part_no, status, voters_count, pdf_path, updated_at)
                            VALUES (?, ?, ?, 'scanned_only', 0, ?, CURRENT_TIMESTAMP)
                            ON CONFLICT(state, ac_no, part_no) DO UPDATE SET
                                status='scanned_only', pdf_path=excluded.pdf_path, updated_at=CURRENT_TIMESTAMP
                            """,
                            (st, ac_no, part_no, src_path),
                        )
                    continue

                if not voters:
                    continue

                final_path = src_path
                if organize and ac_no > 0 and part_no > 0:
                    dest_dir = DOWNLOADS_ROOT / st / f"AC_{ac_no:02d}_{_sanitize_ac(ac_name)}"
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    dest_file = dest_dir / f"Part_{part_no:03d}.pdf"
                    if Path(src_path).resolve() != dest_file.resolve():
                        shutil.copy2(src_path, dest_file)
                    final_path = str(dest_file)

                cur.executemany(
                    """
                    INSERT INTO voters (
                        epic_no, name, relative_name, name_en, relative_name_en,
                        relation_type, house_no, age, gender,
                        ac_no, ac_name, part_no, polling_station_name, section_name, state
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(epic_no) DO UPDATE SET
                        name=excluded.name,
                        relative_name=excluded.relative_name,
                        name_en=excluded.name_en,
                        relative_name_en=excluded.relative_name_en,
                        relation_type=excluded.relation_type,
                        house_no=excluded.house_no,
                        age=excluded.age,
                        gender=excluded.gender,
                        ac_no=excluded.ac_no,
                        ac_name=excluded.ac_name,
                        part_no=excluded.part_no,
                        polling_station_name=excluded.polling_station_name,
                        section_name=excluded.section_name,
                        state=excluded.state
                    """,
                    [
                        (
                            v["epic_no"],
                            v["name"],
                            v["relative_name"],
                            romanize_indic(v["name"]),
                            romanize_indic(v["relative_name"]),
                            v.get("relation_type") or "Father",
                            v["house_no"],
                            v["age"],
                            v["gender"],
                            v["ac_no"],
                            v["ac_name"],
                            v["part_no"],
                            v["polling_station_name"],
                            v["section_name"],
                            st,
                        )
                        for v in voters
                    ],
                )
                cur.execute(
                    """
                    INSERT INTO roll_ingest_progress (state, ac_no, part_no, status, voters_count, pdf_path, updated_at)
                    VALUES (?, ?, ?, 'ingested', ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(state, ac_no, part_no) DO UPDATE SET
                        status='ingested',
                        voters_count=excluded.voters_count,
                        pdf_path=excluded.pdf_path,
                        updated_at=CURRENT_TIMESTAMP
                    """,
                    (st, ac_no, part_no, len(voters), final_path),
                )
                total_voters += len(voters)
                processed_files += 1
            except Exception as exc:
                errors += 1
                print(f"[watch_downloads] Error processing {src_path}: {exc}")

    # Rebuild FTS5 if new voters were added
    if total_voters > 0:
        try:
            cur.execute("INSERT INTO voters_fts(voters_fts) VALUES('rebuild')")
        except sqlite3.Error as fts_exc:
            print(f"[watch_downloads] FTS rebuild skipped/warn: {fts_exc}")
    conn.commit()
    conn.close()

    if total_voters > 0:
        database.update_constituency_stats()

    return {
        "state": st,
        "files": processed_files,
        "ingested_voters": total_voters,
        "scanned_skipped": scanned_skipped,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Watch downloads/{STATE}/ and ingest PDFs in parallel")
    parser.add_argument("--state", required=True, help="State code (AR, AS, ML, TR, NL, MZ, SK, MN)")
    parser.add_argument("--dir", help="Optional custom directory (defaults to downloads/{STATE})")
    parser.add_argument("--once", action="store_true", help="Run a single pass and exit")
    parser.add_argument("--no-organize", action="store_true", help="Skip copying PDFs into normalized AC folders")
    parser.add_argument("--interval", type=int, default=10, help="Polling interval in seconds")
    args = parser.parse_args()

    st = args.state.strip().upper()
    watch_dir = Path(args.dir) if args.dir else (DOWNLOADS_ROOT / st)
    watch_dir.mkdir(parents=True, exist_ok=True)
    print(f"[watch_downloads] Watching {watch_dir} for state={st} (once={args.once}, organize={not args.no_organize})")

    while True:
        summary = ingest_directory(watch_dir, st, organize=not args.no_organize)
        if summary["files"] > 0 or summary["scanned_skipped"] > 0 or summary["errors"] > 0:
            print(f"[watch_downloads] {summary}")
        if args.once:
            break
        time.sleep(max(2, args.interval))


if __name__ == "__main__":
    main()
