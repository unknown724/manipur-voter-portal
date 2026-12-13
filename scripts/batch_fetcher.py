try:
    from scripts.image_text_reader import read_alphanumeric_code
except ImportError:
    from image_text_reader import read_alphanumeric_code

"""
Modular North East Electoral Roll Batch Fetcher.
Manages HTTP sessions, polite rate limiting, retry loops (up to 5 retries per part),
and a pluggable dependency-injected `token_provider: Callable[[bytes], str]` callback
(defaulting to a human CLI prompt when omitted).

Saves PDFs cleanly into:
    downloads/{STATE}/AC_{ac_no:02d}_{AC_Name}/Part_{part_no:03d}.pdf
and records progress in SQLite `roll_ingest_progress`.
"""
import argparse
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
import database

DOWNLOADS_ROOT = ROOT_DIR / "downloads"

STATE_PORTALS: Dict[str, Dict[str, str]] = {
    "MN": {"mode": "session", "base": "https://ceomanipur.nic.in"},
    "AR": {"mode": "eci", "eci_code": "S02", "base": "https://voters.eci.gov.in/download-eroll?stateCode=S02"},
    "AS": {"mode": "eci", "eci_code": "S03", "base": "https://voters.eci.gov.in/download-eroll?stateCode=S03"},
    "ML": {"mode": "static_or_eci", "eci_code": "S15", "base": "https://ceomeghalaya.nic.in/erolls/erolls-gen-ser.html"},
    "TR": {"mode": "static_or_eci", "eci_code": "S23", "base": "https://erms.tripura.gov.in/eroll/"},
    "NL": {"mode": "eci", "eci_code": "S17", "base": "https://voters.eci.gov.in/download-eroll?stateCode=S17"},
    "MZ": {"mode": "eci", "eci_code": "S16", "base": "https://voters.eci.gov.in/download-eroll?stateCode=S16"},
    "SK": {"mode": "eci", "eci_code": "S21", "base": "https://voters.eci.gov.in/download-eroll?stateCode=S21"},
}


def default_cli_token_provider(image_bytes: bytes) -> str:
    """Default human-in-the-loop CLI prompt for verification tokens."""
    tmp_path = Path(tempfile.gettempdir()) / "eci_verify_prompt.png"
    tmp_path.write_bytes(image_bytes)
    print(f"[batch_fetcher] Verification image saved to: {tmp_path}")
    return input("Enter verification code shown in image (or 'skip'): ").strip()


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (name or "Unknown").strip())
    return cleaned.strip("_") or "Unknown"


def target_pdf_path(state: str, ac_no: int, ac_name: str, part_no: int) -> Path:
    st = state.strip().upper()
    ac_dir = DOWNLOADS_ROOT / st / f"AC_{ac_no:02d}_{sanitize_name(ac_name)}"
    ac_dir.mkdir(parents=True, exist_ok=True)
    return ac_dir / f"Part_{part_no:03d}.pdf"


def record_progress(
    state: str,
    ac_no: int,
    part_no: int,
    status: str,
    voters_count: int = 0,
    pdf_path: Optional[str] = None,
) -> None:
    conn = database.get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO roll_ingest_progress (state, ac_no, part_no, status, voters_count, pdf_path, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(state, ac_no, part_no) DO UPDATE SET
            status = excluded.status,
            voters_count = CASE WHEN excluded.voters_count > 0 THEN excluded.voters_count ELSE roll_ingest_progress.voters_count END,
            pdf_path = COALESCE(excluded.pdf_path, roll_ingest_progress.pdf_path),
            updated_at = CURRENT_TIMESTAMP
        """,
        (state.upper(), int(ac_no), int(part_no), status, int(voters_count), pdf_path),
    )
    conn.commit()
    conn.close()


class BatchRollFetcher:
    """
    Polite, retry-enabled batch roll downloader with pluggable `token_provider`.
    """

    def __init__(
        self,
        state: str,
        token_provider: Optional[Callable[[bytes], str]] = None,
        delay_seconds: float = 1.0,
        max_retries: int = 5,
    ) -> None:
        self.state = state.strip().upper()
        if self.state not in STATE_PORTALS:
            raise ValueError(f"Unsupported state: {self.state}")
        self.token_provider = token_provider or default_cli_token_provider
        self.delay_seconds = max(0.25, float(delay_seconds))
        self.max_retries = max(1, min(10, int(max_retries)))
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/pdf,application/json,text/html,*/*",
            }
        )

    def _is_valid_pdf(self, data: bytes) -> bool:
        return bool(data) and data[:4] == b"%PDF" and len(data) > 1024

    def fetch_static_pdf(
        self,
        url: str,
        ac_no: int,
        ac_name: str,
        part_no: int,
        overwrite: bool = False,
    ) -> Optional[Path]:
        """Fetches a direct PDF URL with polite rate limiting and up to max_retries attempts."""
        dest = target_pdf_path(self.state, ac_no, ac_name, part_no)
        if dest.exists() and not overwrite and dest.stat().st_size > 1024:
            record_progress(self.state, ac_no, part_no, "downloaded", pdf_path=str(dest))
            return dest

        for attempt in range(1, self.max_retries + 1):
            try:
                time.sleep(self.delay_seconds)
                resp = self.session.get(url, timeout=30)
                if resp.status_code == 200 and self._is_valid_pdf(resp.content):
                    dest.write_bytes(resp.content)
                    record_progress(self.state, ac_no, part_no, "downloaded", pdf_path=str(dest))
                    return dest
                print(
                    f"[{self.state}] Attempt {attempt}/{self.max_retries} AC {ac_no} Part {part_no}: "
                    f"HTTP {resp.status_code}, len={len(resp.content)}"
                )
            except Exception as exc:
                print(f"[{self.state}] Attempt {attempt}/{self.max_retries} error: {exc}")
            time.sleep(self.delay_seconds * attempt)

        record_progress(self.state, ac_no, part_no, "failed")
        return None

    def fetch_with_token(
        self,
        challenge_url: str,
        download_fn: Callable[[requests.Session, str], requests.Response],
        ac_no: int,
        ac_name: str,
        part_no: int,
        overwrite: bool = False,
    ) -> Optional[Path]:
        """
        Fetches a session-gated PDF using the injected `token_provider(image_bytes) -> str`.
        Retries up to `max_retries` times on invalid token or transient HTTP error.
        """
        dest = target_pdf_path(self.state, ac_no, ac_name, part_no)
        if dest.exists() and not overwrite and dest.stat().st_size > 1024:
            record_progress(self.state, ac_no, part_no, "downloaded", pdf_path=str(dest))
            return dest

        for attempt in range(1, self.max_retries + 1):
            try:
                time.sleep(self.delay_seconds)
                img_resp = self.session.get(challenge_url, timeout=20)
                if img_resp.status_code != 200 or not img_resp.content:
                    print(f"[{self.state}] Challenge fetch HTTP {img_resp.status_code} (attempt {attempt})")
                    continue

                token = self.token_provider(img_resp.content)
                if not token or token.lower() == "skip":
                    print(f"[{self.state}] Skipped AC {ac_no} Part {part_no} by token_provider.")
                    record_progress(self.state, ac_no, part_no, "skipped")
                    return None

                pdf_resp = download_fn(self.session, token)
                if pdf_resp.status_code == 200 and self._is_valid_pdf(pdf_resp.content):
                    dest.write_bytes(pdf_resp.content)
                    record_progress(self.state, ac_no, part_no, "downloaded", pdf_path=str(dest))
                    return dest

                print(
                    f"[{self.state}] Download failed attempt {attempt}/{self.max_retries} "
                    f"(HTTP {pdf_resp.status_code}, {len(pdf_resp.content)} bytes)"
                )
            except Exception as exc:
                print(f"[{self.state}] Attempt {attempt}/{self.max_retries} exception: {exc}")
            time.sleep(self.delay_seconds * attempt)

        record_progress(self.state, ac_no, part_no, "failed")
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="NE Electoral Roll Batch Fetcher")
    parser.add_argument("--state", required=True, help="State code (AR, AS, ML, TR, NL, MZ, SK, MN)")
    parser.add_argument("--ac", type=int, default=1, help="Assembly Constituency number")
    parser.add_argument("--part", type=int, default=1, help="Part number")
    parser.add_argument("--url", help="Optional direct static PDF URL to fetch")
    parser.add_argument("--auto-ocr", action="store_true", help="Use OCR reader for token_provider")
    args = parser.parse_args()

    database.init_db()
    fetcher = BatchRollFetcher(args.state, token_provider=read_alphanumeric_code) if args.auto_ocr else BatchRollFetcher(args.state)
    if args.url:
        out = fetcher.fetch_static_pdf(args.url, args.ac, f"AC_{args.ac}", args.part)
        print("Saved:", out)
    else:
        info = STATE_PORTALS[args.state.upper()]
        print(f"State {args.state.upper()} portal config: {info}")
        print("Pass --url for static PDFs or use BatchRollFetcher.fetch_with_token() in a workflow.")


if __name__ == "__main__":
    main()
