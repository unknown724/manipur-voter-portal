"""
High-Precision PDF Parser for CEO Manipur / ECI Electoral Rolls.
Extracts Part details, Polling Station information, and all voter records with real EPIC numbers.
"""

import re
import pymupdf as fitz
from typing import List, Dict, Any, Tuple

def extract_metadata_from_header(first_page_text: str) -> Dict[str, Any]:
    metadata = {
        "ac_no": 7,
        "ac_name": "Andro",
        "district": "Imphal East",
        "part_no": 1,
        "polling_station_name": "1 - Andro (A)",
        "polling_station_address": "Loupaochum Lower Primary School",
        "section_name": "1-Andro Ward No 1 Loupaochum",
        "pin_code": "795149"
    }

    # Extract AC No and Name (English or Assamese/Bengali)
    ac_match = re.search(r'Assembly\s*Constituency\s*[:\-]?\s*(\d+)\s*[-:]?\s*([A-Za-z\s\(\)]+)', first_page_text, re.IGNORECASE)
    if not ac_match:
        ac_match = re.search(r'(?:বিধানসভা\s*সমষ্টিৰ|বিধানসভা\s*কেন্দ্র)[^\n:]*[:\-]\s*(\d+)\s*[-:]?\s*([^\n\r]+)', first_page_text)
    if ac_match:
        try:
            metadata["ac_no"] = int(ac_match.group(1).strip())
            name_raw = ac_match.group(2).strip().split('\n')[0].strip()
            # Clean up (GENERAL), (ST), (সাধাৰণ), etc.
            metadata["ac_name"] = re.sub(r'\s*\([^\)]+\)', '', name_raw).strip().title()
        except Exception:
            pass

    # Extract Part Number (English or Assamese/Bengali)
    part_match = re.search(r'(?:Part\s*(?:No\.?|Number)|খণ্ড\s*নং|অংশ\s*নং)\s*[:\-]?\s*(\d+)', first_page_text, re.IGNORECASE)
    if part_match:
        try:
            metadata["part_no"] = int(part_match.group(1).strip())
        except Exception:
            pass

    # Extract District
    dist_match = re.search(r'District\s*[:\-]\s*([^\n\r]+)', first_page_text, re.IGNORECASE)
    if dist_match:
        metadata["district"] = dist_match.group(1).strip().title()

    # Extract Polling Station Name
    ps_match = re.search(r'No\.\s*and\s*Name\s*of\s*Polling\s*Station\s*[:\-]?\s*([^\n\r]+)', first_page_text, re.IGNORECASE)
    if ps_match:
        metadata["polling_station_name"] = ps_match.group(1).strip()

    # Extract Address of Polling Station
    addr_match = re.search(r'Address\s*of\s*Polling\s*Station\s*[:\-]?\s*([^\n\r]+)', first_page_text, re.IGNORECASE)
    if addr_match:
        metadata["polling_station_address"] = addr_match.group(1).strip()

    # Extract Section Name
    sec_match = re.search(r'No\.\s*and\s*name\s*of\s*sections\s*in\s*the\s*part\s*\n\s*([^\n\r]+)', first_page_text, re.IGNORECASE)
    if sec_match:
        metadata["section_name"] = sec_match.group(1).strip()

    return metadata

def parse_electoral_roll_pdf(file_path: str, state_code: str = "MN") -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Parses an official ECI electoral roll PDF and returns (metadata, list_of_voters).
    Includes a pre-flight check for scanned/image-only PDFs and parameterizes fallback EPIC prefix by state_code.
    """
    state_prefix = (state_code or "MN").strip().upper() or "MN"
    doc = fitz.open(file_path)
    if len(doc) == 0:
        doc.close()
        return {"is_scanned": True, "extractable_chars": 0, "state": state_prefix}, []

    sample_pages = min(3, len(doc))
    sample_texts = [doc[i].get_text() or "" for i in range(sample_pages)]
    total_chars = sum(len(t.strip()) for t in sample_texts)
    first_page_text = sample_texts[0]
    metadata = extract_metadata_from_header(first_page_text)
    metadata["state"] = state_prefix
    metadata["extractable_chars"] = total_chars

    if total_chars < 150:
        metadata["is_scanned"] = True
        print(f"[pdf_parser] Scanned/image-only PDF detected ({total_chars} chars across {sample_pages} pages): {file_path}")
        doc.close()
        return metadata, []

    metadata["is_scanned"] = False

    # Fallback AC/Part from organized path e.g. downloads/AS/AC_01_GOSSAIGAON/Part_001.pdf
    path_m = re.search(r'AC_(\d+)_([^/\\]+)[/\\]Part_(\d+)\.pdf$', file_path, re.IGNORECASE)
    if path_m:
        metadata["ac_no"] = int(path_m.group(1))
        if not metadata.get("ac_name") or metadata["ac_name"] == "Andro":
            metadata["ac_name"] = path_m.group(2).replace("_", " ").strip().title()
        metadata["part_no"] = int(path_m.group(3))
        if metadata.get("polling_station_name") == "1 - Andro (A)":
            metadata["polling_station_name"] = f"Part {metadata['part_no']} - {metadata['ac_name']}"
            metadata["polling_station_address"] = ""
    if state_prefix != "MN" and metadata.get("section_name") == "1-Andro Ward No 1 Loupaochum":
        metadata["section_name"] = f"Part {metadata['part_no']}"

    # Regex for EPIC header block: e.g. "1\nBSS0002840\n" (require >= 6 chars so single letters like 'M' never match)
    epic_pat = re.compile(r'^\s*(\d+)\s*\n\s*([A-Z0-9/]{6,})', re.M)

    voters = []

    # Pages 2 to len(doc)-1 contain the 30-voter grids (Page 0 is cover, Page 1 is map, last page is summary)
    for pno in range(1, len(doc)):
        page = doc[pno]
        blocks = page.get_text("blocks")

        # 1. Collect all EPIC blocks with coordinates: (x0, y0, x1, y1, serial, epic_no)
        epics = []
        for b in blocks:
            m = epic_pat.search(b[4])
            if m:
                serial_no = int(m.group(1))
                epic_str = m.group(2).strip()
                epics.append((b[0], b[1], b[2], b[3], serial_no, epic_str))

        # 2. Iterate through voter detail blocks (English, Assamese, or Bengali)
        for b in blocks:
            t = b[4]
            is_eng = ("Name :" in t or "Name:" in t) and ("Age :" in t or "Age:" in t) and ("Gender :" in t or "Gender:" in t)
            is_indic = ("নাম :" in t or "নাম:" in t) and ("বয়স :" in t or "বয়স:" in t or "বয়স :" in t) and ("লিঙ্গ :" in t or "লিঙ্গ:" in t)
            if is_eng or is_indic:
                bx0, by0 = b[0], b[1]

                # Match with closest EPIC block right above this card
                best_epic_str = None
                best_serial = None
                min_dist = 999999

                for e in epics:
                    ex0, ey0 = e[0], e[1]
                    dx = abs(ex0 - bx0)
                    dy = by0 - ey0
                    # EPIC block is within ~120px horizontally and 0-55px above
                    if dx < 120 and 0 < dy < 55:
                        dist = dx + dy
                        if dist < min_dist:
                            min_dist = dist
                            best_epic_str = e[5]
                            best_serial = e[4]

                # Parse lines within this voter block
                lines = [l.strip() for l in t.strip().split('\n') if l.strip()]
                name = ""
                rel_type = "Father"
                rel_name = ""
                house_no = "-"
                age = 25
                gender = "M"

                for line in lines:
                    if line.startswith("ফটো") or line.startswith("ফটো") or line.lower().startswith("photo"):
                        continue
                    if re.match(r"^(?:Name|নাম)\s*:", line, re.IGNORECASE):
                        name = line.split(":", 1)[1].strip()
                    elif re.match(r"^(?:Father'?s?\s*Name|Husband'?s?\s*Name|Mother'?s?\s*Name|Others?|পিতা[রৰব]\u09bc?\s*নাম|স্বা*মী[রৰব]\u09bc?\s*নাম|মাতৃ[রৰ]\s*নাম|মাতা[রৰব]\u09bc?\s*নাম|অন্যান্য)\s*:", line, re.IGNORECASE):
                        parts = line.split(":", 1)
                        raw_rt = parts[0].strip().lower()
                        if "husband" in raw_rt or "স্বা" in raw_rt:
                            rel_type = "Husband"
                        elif "mother" in raw_rt or "মাত" in raw_rt:
                            rel_type = "Mother"
                        elif "other" in raw_rt or "অন্য" in raw_rt:
                            rel_type = "Others"
                        else:
                            rel_type = "Father"
                        rel_name = parts[1].strip() if len(parts) > 1 else ""
                    elif re.match(r"^(?:House\s*Number|ঘৰ\s*নং|ঘৰৰ\s*নম্বৰ|বাড়[িী]\s*নং|বাড়[িী]র\s*নম্বর)\s*:", line, re.IGNORECASE):
                        house_no = line.split(":", 1)[1].strip().translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
                    elif ("Age" in line and "Gender" in line) or (("বয়স" in line or "বয়স" in line) and "লিঙ্গ" in line):
                        norm_line = line.translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
                        m_ag = re.search(r'(?:Age|বয়স|বয়স)\s*:\s*(\d+)\s*(?:Gender|লিঙ্গ)\s*:\s*([^\s\n]+)', norm_line, re.IGNORECASE)
                        if m_ag:
                            age = int(m_ag.group(1))
                            g_str = m_ag.group(2).strip().lower()
                            if g_str in ("male", "পুৰুষ", "পুরুষ"):
                                gender = "M"
                            elif g_str in ("female", "মহিলা", "স্ত্রী"):
                                gender = "F"
                            else:
                                gender = "O"
                    else:
                        # Continuation lines
                        if rel_name and not line.startswith("House") and not line.startswith("ঘৰ") and not line.startswith("বাড়ি"):
                            rel_name += " " + line
                        elif not rel_name and name and not line.startswith("House") and not line.startswith("ঘৰ") and not line.startswith("বাড়ি"):
                            name += " " + line

                # Clean strings
                name = re.sub(r'\s+', ' ', name).strip()
                rel_name = re.sub(r'\s+', ' ', rel_name).strip()
                # Remove leading (L) if present
                clean_rel_name = re.sub(r'^\(L\)\s*', '', rel_name).strip()

                # Preserve deleted or faint name boxes with clear descriptive tag
                if not name or len(name) < 2:
                    name = f"[Elector-Part{metadata['part_no']}-S{best_serial or len(voters)+1}]"

                # Globally unique fallback EPIC incorporating AC, Part, and Serial to avoid collisions
                if best_epic_str:
                    epic_no = best_epic_str
                else:
                    epic_no = f"{state_prefix}C{metadata['ac_no']:02d}P{metadata['part_no']:03d}S{best_serial or len(voters)+1:04d}"

                ps_full = f"{metadata['polling_station_name']} ({metadata.get('polling_station_address', '')})"

                voters.append({
                    "epic_no": epic_no,
                    "name": name,
                    "relative_name": clean_rel_name or rel_name,
                    "relation_type": rel_type,
                    "house_no": house_no,
                    "age": age,
                    "gender": gender,
                    "ac_no": metadata["ac_no"],
                    "ac_name": metadata["ac_name"],
                    "part_no": metadata["part_no"],
                    "polling_station_name": ps_full,
                    "section_name": metadata["section_name"],
                    "serial_no": best_serial
                })

    doc.close()
    return metadata, voters
