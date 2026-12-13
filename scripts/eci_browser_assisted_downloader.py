"""
Human-in-the-Loop ECI Browser-Assisted Downloader (Playwright, headless=False)
for CAPTCHA-gated states such as Tripura (TR / S23) and Nagaland (NL / S17).

Automates District / AC / Roll / Language selection, 10-part checkbox batching,
pagination, CAPTCHA focus, and clean file saving into:
    downloads/<STATE>/AC_<no:02d>_<AC_Name>/Part_<part_no:03d>.pdf
while the user manually types the CAPTCHA and clicks Download in the visible browser.
"""
import argparse
import base64
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import requests
from playwright.sync_api import Download, Page, Response, sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
DOWNLOADS_ROOT = ROOT_DIR / "downloads"

STATE_CONFIG = {
    "TR": {"eci_code": "S23", "default_lang": "BEN", "fallback_langs": ["BEN", "ENG"]},
    "NL": {"eci_code": "S17", "default_lang": "ENG", "fallback_langs": ["ENG"]},
}

ECI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Origin": "https://voters.eci.gov.in",
    "Referer": "https://voters.eci.gov.in/",
}


def sanitize_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", (name or "UNKNOWN").strip()).strip("_") or "UNKNOWN"


def fetch_state_acs(eci_code: str) -> List[Dict]:
    url = f"https://gateway-voters.eci.gov.in/api/v1/common/constituencies?stateCode={eci_code}"
    r = requests.get(url, headers=ECI_HEADERS, timeout=20)
    r.raise_for_status()
    data = r.json()
    rows = data.get("payload", []) if isinstance(data, dict) else data
    return sorted(rows or [], key=lambda x: int(x.get("asmblyNo") or 0))


def fetch_ac_parts(eci_code: str, district_cd: str, ac_no: int) -> List[int]:
    url = "https://gateway-voters.eci.gov.in/api/v1/printing-publish/get-part-list"
    r = requests.post(
        url,
        json={"stateCd": eci_code, "districtCd": district_cd, "acNumber": ac_no},
        headers=ECI_HEADERS,
        timeout=20,
    )
    if r.status_code != 200:
        return []
    data = r.json()
    rows = data.get("payload", []) if isinstance(data, dict) else data
    return sorted(int(p.get("partNumber")) for p in (rows or []) if p.get("partNumber"))


def get_existing_parts(state: str, ac_no: int) -> Set[int]:
    st_dir = DOWNLOADS_ROOT / state
    if not st_dir.exists():
        return set()
    existing: Set[int] = set()
    for ac_dir in st_dir.glob(f"AC_{ac_no:02d}_*"):
        if not ac_dir.is_dir():
            continue
        for pdf in ac_dir.glob("Part_*.pdf"):
            if pdf.stat().st_size > 2048:
                m = re.search(r"Part_(\d+)\.pdf$", pdf.name)
                if m:
                    existing.add(int(m.group(1)))
    return existing


def parse_part_from_filename(filename: str) -> Optional[int]:
    # e.g. 2026-FC-BY-EROLLGEN-S23-56-FinalRoll-Revision2-BEN-1-WI.pdf
    m = re.search(r"-(\d+)-WI\.pdf$", filename or "", re.IGNORECASE)
    if m:
        return int(m.group(1))
    m2 = re.search(r"Part[_\-]?(\d+)\.pdf$", filename or "", re.IGNORECASE)
    return int(m2.group(1)) if m2 else None


def select_dropdown_by_text(
    page: Page,
    selectors: List[str],
    target_texts: List[str],
    exclude_substrings: Optional[List[str]] = None,
) -> bool:
    excludes = [e.lower() for e in (exclude_substrings or [])]
    for sel in selectors:
        loc = page.locator(sel)
        if loc.count() == 0:
            continue
        el = loc.first
        try:
            options = el.locator("option").all()
            for txt in target_texts:
                for opt in options:
                    opt_txt = (opt.inner_text() or "").strip()
                    opt_val = (opt.get_attribute("value") or "").strip()
                    low = opt_txt.lower()
                    if not opt_val or "select" in low:
                        continue
                    if any(ex in low for ex in excludes):
                        continue
                    if txt.lower() in low or txt.lower() == opt_val.lower():
                        el.select_option(value=opt_val)
                        return True
        except Exception:
            pass
    return False


def maximize_page_size(page: Page) -> None:
    """Selects the largest available table page size (e.g. 100 or 50) if a paginator dropdown exists."""
    try:
        if page.is_closed():
            return
        selects = page.locator("select")
        count = selects.count()
    except Exception:
        return
    for i in range(count):
        el = selects.nth(i)
        try:
            opt_vals = [(o.get_attribute("value") or "").strip() for o in el.locator("option").all()]
            opt_txts = [(o.inner_text() or "").strip() for o in el.locator("option").all()]
            for preferred in ("100", "50", "25"):
                if preferred in opt_vals:
                    el.select_option(value=preferred)
                    time.sleep(0.8)
                    return
                for idx, t in enumerate(opt_txts):
                    if t == preferred and idx < len(opt_vals) and opt_vals[idx]:
                        el.select_option(value=opt_vals[idx])
                        time.sleep(0.8)
                        return
        except Exception:
            continue


def attach_captcha_auto_submit(page: Page) -> None:
    """
    Focuses the CAPTCHA input and attaches a debounced (150ms) 6-character listener
    that automatically clicks 'Download Selected PDFs' once 6 chars are entered.
    """
    page.evaluate(
        """() => {
            const inp = document.querySelector(
                "input[name*='captcha' i], input[placeholder*='captcha' i], input[id*='captcha' i]"
            );
            if (!inp) return;
            inp.scrollIntoView({ behavior: 'smooth', block: 'center' });
            inp.focus();
            if (inp.dataset.autoSubmitBound === '1') return;
            inp.dataset.autoSubmitBound = '1';
            let timer = null;
            inp.addEventListener('input', () => {
                if (timer) clearTimeout(timer);
                const val = (inp.value || '').trim();
                if (val.length === 6) {
                    timer = setTimeout(() => {
                        if (((inp.value || '').trim()).length === 6) {
                            const btns = Array.from(document.querySelectorAll('button'));
                            const dlBtn = btns.find(b =>
                                /download\\s*selected/i.test(b.innerText || '') && !b.disabled
                            ) || btns.find(b => /download/i.test(b.innerText || '') && !b.disabled);
                            if (dlBtn) dlBtn.click();
                        }
                    }, 150);
                }
            });
        }"""
    )


def focus_captcha_input(page: Page) -> None:
    for sel in (
        "input[name*='captcha' i]",
        "input[placeholder*='captcha' i]",
        "input[id*='captcha' i]",
    ):
        loc = page.locator(sel)
        if loc.count() > 0:
            try:
                loc.first.scroll_into_view_if_needed()
                loc.first.fill("")
                attach_captcha_auto_submit(page)
                return
            except Exception:
                pass


def close_progress_modal_if_done(page: Page) -> bool:
    """
    Checks the 'Status Progress' modal for completion (Success + Error >= Total or X / X)
    and clicks Close/OK automatically when finished.
    """
    try:
        body = page.locator("body").inner_text() or ""
        if "status progress" in body.lower():
            m_succ = re.search(r"Success\s*:\s*(\d+)\s*/\s*(\d+)", body, re.IGNORECASE)
            m_err = re.search(r"Error\s*:\s*(\d+)\s*/\s*(\d+)", body, re.IGNORECASE)
            if m_succ:
                succ, total = int(m_succ.group(1)), int(m_succ.group(2))
                err = int(m_err.group(1)) if m_err else 0
                if total > 0 and (succ + err) >= total:
                    for sel in ("button:has-text('Close')", "button:has-text('OK')", ".btn-close", "[aria-label='Close']"):
                        btn = page.locator(sel)
                        if btn.count() > 0 and btn.first.is_visible():
                            btn.first.click()
                            time.sleep(0.5)
                            return True
    except Exception:
        pass
    return False


def reload_captcha_if_needed(page: Page) -> bool:
    body_text = (page.locator("body").inner_text() or "").lower()
    if "invalid captcha" in body_text or "invalid catpcha" in body_text or "incorrect captcha" in body_text:
        for sel in (
            "button[aria-label*='refresh' i]",
            "img[alt*='refresh' i]",
            "svg[data-icon='sync']",
            ".captcha-reload",
            "[title*='refresh' i]",
        ):
            loc = page.locator(sel)
            if loc.count() > 0:
                try:
                    loc.first.click()
                    time.sleep(0.8)
                    break
                except Exception:
                    pass
        focus_captcha_input(page)
        return True
    return False


def run_browser_downloader(
    state: str,
    start_ac: int,
    end_ac: int,
    lang_override: Optional[str],
    roll_type_override: Optional[str] = None,
) -> None:
    st = state.strip().upper()
    cfg = STATE_CONFIG[st]
    eci_code = cfg["eci_code"]
    langs_to_try = [lang_override.upper()] if lang_override else cfg["fallback_langs"]

    print(f"[{st}] Fetching AC metadata from ECI ({eci_code})...")
    acs = [a for a in fetch_state_acs(eci_code) if start_ac <= int(a.get("asmblyNo") or 0) <= end_ac]
    if not acs:
        print(f"[{st}] No ACs in range {start_ac}..{end_ac}.")
        return

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=80)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        active_ac_ctx: Dict[str, object] = {"ac_no": 0, "ac_dir": DOWNLOADS_ROOT / st, "saved": set()}

        def on_response(resp: Response) -> None:
            if "get-published-file" not in resp.url or resp.status != 200:
                return
            try:
                payload_json = resp.json()
                b64_data = payload_json.get("payload")
                ref_id = payload_json.get("refId") or ""
                if not b64_data:
                    return
                raw_pdf = base64.b64decode(b64_data)
                if raw_pdf[:4] != b"%PDF":
                    return
                part_no = parse_part_from_filename(ref_id)
                ac_dir: Path = active_ac_ctx["ac_dir"]  # type: ignore[assignment]
                ac_dir.mkdir(parents=True, exist_ok=True)
                dest = ac_dir / (f"Part_{part_no:03d}.pdf" if part_no else (ref_id or f"Part_{int(time.time())}.pdf"))
                dest.write_bytes(raw_pdf)
                if part_no:
                    active_ac_ctx["saved"].add(part_no)  # type: ignore[attr-defined]
                print(f"  [SAVED via API] {dest.relative_to(ROOT_DIR)} ({len(raw_pdf) // 1024} KB)")
            except Exception as exc:
                print(f"  [WARN] Response intercept failed: {exc}")

        def on_download(dl: Download) -> None:
            try:
                fname = dl.suggested_filename or "roll.pdf"
                part_no = parse_part_from_filename(fname)
                ac_dir: Path = active_ac_ctx["ac_dir"]  # type: ignore[assignment]
                ac_dir.mkdir(parents=True, exist_ok=True)
                dest = ac_dir / (f"Part_{part_no:03d}.pdf" if part_no else fname)
                dl.save_as(str(dest))
                if part_no:
                    active_ac_ctx["saved"].add(part_no)  # type: ignore[attr-defined]
                print(f"  [SAVED via Download] {dest.relative_to(ROOT_DIR)}")
            except Exception as exc:
                print(f"  [WARN] Download save failed: {exc}")

        page.on("response", on_response)
        page.on("download", on_download)

        portal_url = f"https://voters.eci.gov.in/download-eroll?stateCode={eci_code}"
        print(f"[{st}] Opening {portal_url} ...")
        page.goto(portal_url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(2.0)

        for ac in acs:
            ac_no = int(ac.get("asmblyNo") or 0)
            ac_name = (ac.get("asmblyName") or f"AC_{ac_no}").strip()
            dist_cd = str(ac.get("districtCd") or "")
            dist_name = (ac.get("districtName") or "").strip()

            expected_parts = fetch_ac_parts(eci_code, dist_cd, ac_no)
            existing_parts = get_existing_parts(st, ac_no)
            if expected_parts and len(existing_parts) >= len(expected_parts):
                print(f"[{st}] AC {ac_no:02d} ({ac_name}): all {len(expected_parts)} parts already on disk. Skipping.")
                continue

            ac_dir = DOWNLOADS_ROOT / st / f"AC_{ac_no:02d}_{sanitize_name(ac_name)}"
            ac_dir.mkdir(parents=True, exist_ok=True)
            active_ac_ctx["ac_no"] = ac_no
            active_ac_ctx["ac_dir"] = ac_dir
            active_ac_ctx["saved"] = set(existing_parts)

            print(f"\n=== [{st}] AC {ac_no:02d}: {ac_name} (have {len(existing_parts)}/{len(expected_parts) or '?'} parts) ===")

            # Select District, AC, Year of Revision, Roll Type (skipping Bye Election by default), Language
            if dist_name:
                select_dropdown_by_text(page, ["select[name*='district' i]", "select#district", "select"], [dist_name])
                time.sleep(0.8)
            select_dropdown_by_text(
                page,
                ["select[name*='ac' i]", "select[name*='assembly' i]", "select"],
                [f"{ac_no} -", ac_name],
            )
            time.sleep(1.0)
            select_dropdown_by_text(
                page,
                ["select[name*='year' i]", "select[id*='year' i]"],
                ["2027", "2026", "2025"],
            )
            time.sleep(0.5)
            roll_targets = [roll_type_override] if roll_type_override else ["Final Roll", "Draft Roll", "SIR", "Final", "Draft"]
            roll_excludes = [] if roll_type_override else ["bye"]
            select_dropdown_by_text(
                page,
                ["select[name*='roll' i]", "select[name*='revision' i]", "select"],
                roll_targets,
                exclude_substrings=roll_excludes,
            )
            time.sleep(0.6)
            select_dropdown_by_text(
                page,
                ["select[name*='lang' i]", "select"],
                langs_to_try,
            )
            time.sleep(1.2)
            maximize_page_size(page)

            # Iterate pagination pages
            page_idx = 1
            while True:
                checkboxes = page.locator("table tbody input[type='checkbox']")
                cb_count = checkboxes.count()
                if cb_count == 0:
                    print("  [INFO] No part checkboxes visible; please verify selections in the browser.")
                    break

                # Use header Select All when no parts on disk overlap, else check missing rows
                checked_this_batch = 0
                header_cb = page.locator("table thead input[type='checkbox']")
                if header_cb.count() > 0 and not active_ac_ctx["saved"]:
                    try:
                        if not header_cb.first.is_checked():
                            header_cb.first.check()
                        checked_this_batch = cb_count
                    except Exception:
                        checked_this_batch = 0

                if checked_this_batch == 0:
                    for idx in range(cb_count):
                        cb = checkboxes.nth(idx)
                        try:
                            row_text = cb.locator("xpath=ancestor::tr").inner_text()
                            m_p = re.search(r"^\s*(\d+)\b", row_text.strip())
                            p_num = int(m_p.group(1)) if m_p else None
                            if p_num and p_num in active_ac_ctx["saved"]:  # type: ignore[operator]
                                continue
                            if not cb.is_checked():
                                cb.check()
                                checked_this_batch += 1
                        except Exception:
                            pass

                if checked_this_batch > 0:
                    focus_captcha_input(page)
                    print(
                        f"  [ACTION REQUIRED] AC {ac_no:02d} page {page_idx}: ticked {checked_this_batch} parts. "
                        "Type 6-char CAPTCHA (auto-submits after 150ms)..."
                    )
                    before_count = len(active_ac_ctx["saved"])  # type: ignore[arg-type]
                    target_count = before_count + checked_this_batch
                    while len(active_ac_ctx["saved"]) < target_count:  # type: ignore[arg-type]
                        time.sleep(0.8)
                        if close_progress_modal_if_done(page):
                            break
                        if reload_captcha_if_needed(page):
                            print("  [RETRY] Invalid CAPTCHA detected — refreshed & re-focused input.")
                        if page.is_closed():
                            return
                    close_progress_modal_if_done(page)

                # Advance pagination if Next (>) button is enabled
                next_btn = page.locator("button:has-text('>'), a:has-text('>'), button[aria-label*='next' i]")
                if next_btn.count() > 0 and next_btn.first.is_enabled():
                    next_btn.first.click()
                    page_idx += 1
                    time.sleep(1.0)
                else:
                    break

        print(f"\n[{st}] Completed requested AC range {start_ac}..{end_ac}.")
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Human-in-the-loop ECI Browser-Assisted Roll Downloader")
    parser.add_argument("--state", required=True, choices=["TR", "NL"], help="Target state (TR or NL)")
    parser.add_argument("--start-ac", type=int, default=1, help="Start AC number (default: 1)")
    parser.add_argument("--end-ac", type=int, default=60, help="End AC number (default: 60)")
    parser.add_argument("--lang", default=None, help="Optional language override (e.g. BEN, ENG)")
    parser.add_argument("--roll-type", default=None, help="Optional Roll Type override (e.g. 'Final Roll', 'Bye Election')")
    args = parser.parse_args()
    run_browser_downloader(args.state, args.start_ac, args.end_ac, args.lang, args.roll_type)


if __name__ == "__main__":
    main()
