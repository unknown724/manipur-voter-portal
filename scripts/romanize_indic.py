"""
Pure-Python Assamese & Bengali to Roman (Latin) transliterator for Electoral Roll indexing.
Normalizes duplicate PDF vowel matras (e.g. 'াা' -> 'া') before transliterating.
"""
import re
import unicodedata

_VOWELS = {
    "অ": "a", "আ": "a", "ই": "i", "ঈ": "i", "উ": "u", "ঊ": "u",
    "ঋ": "ri", "এ": "e", "ঐ": "oi", "ও": "o", "ঔ": "ou",
}

_MATRAS = {
    "া": "a", "ি": "i", "ী": "i", "ু": "u", "ূ": "u",
    "ৃ": "ri", "ে": "e", "ৈ": "oi", "ো": "o", "ৌ": "ou",
}

_CONSONANTS = {
    "ক": "k", "খ": "kh", "গ": "g", "ঘ": "gh", "ঙ": "ng",
    "চ": "ch", "ছ": "chh", "জ": "j", "ঝ": "jh", "ঞ": "n",
    "ট": "t", "ঠ": "th", "ড": "d", "ঢ": "dh", "ণ": "n",
    "ত": "t", "থ": "th", "দ": "d", "ধ": "dh", "ন": "n",
    "প": "p", "ফ": "ph", "ব": "b", "ভ": "bh", "ম": "m",
    "য": "j", "র": "r", "ৰ": "r", "ল": "l", "ৱ": "w",
    "শ": "sh", "ষ": "sh", "স": "s", "হ": "h",
    "ড়": "r", "ঢ়": "rh", "য়": "y",
    "ড়": "r", "ঢ়": "rh", "য়": "y",
}

_SIGNS = {
    "ং": "ng", "ঃ": "h", "ঁ": "", "ৎ": "t",
}

_INDIC_RANGE = re.compile(r"[\u0980-\u09FF]")


_INDIC_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def normalize_pdf_indic(text: str) -> str:
    """Normalize duplicate vowel matras, Indic digits, and decomposed nukta forms produced by ECI PDFs."""
    if not text:
        return ""
    s = unicodedata.normalize("NFC", text.strip()).translate(_INDIC_DIGITS)
    # Replace decomposed nukta sequences with single precomposed codepoints
    s = s.replace("ড\u09bc", "\u09dc").replace("ঢ\u09bc", "\u09dd").replace("য\u09bc", "\u09df").replace("ব\u09bc", "র")
    # Fix PDF broken 'ো' = 'ে' + 'া' or 'াা'
    s = re.sub(r"ো+", "ো", s)
    for m in ("া", "ি", "ী", "ু", "ূ", "ে", "ৈ", "ো", "ৌ"):
        s = re.sub(re.escape(m) + r"{2,}", m, s)
    return re.sub(r"\s+", " ", s).strip()


def _romanize_word(word: str) -> str:
    out = []
    n = len(word)
    i = 0
    while i < n:
        ch = word[i]
        # Special conjuncts
        if i + 2 < n and word[i : i + 3] == "ক্ষ":
            out.append("ksh")
            i += 3
            if i < n and word[i] not in _MATRAS and word[i] != "্":
                out.append("a")
            continue
        if i + 2 < n and word[i : i + 3] == "জ্ঞ":
            out.append("gy")
            i += 3
            if i < n and word[i] not in _MATRAS and word[i] != "্":
                out.append("a")
            continue

        if ch in _VOWELS:
            out.append(_VOWELS[ch])
            i += 1
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
            i += 1
        elif ch in _SIGNS:
            out.append(_SIGNS[ch])
            i += 1
        elif ch == "্":
            i += 1
        elif ch in _CONSONANTS:
            # Handle medial য-ফলা ('্য') after consonant
            if i + 2 < n and word[i + 1] == "্" and word[i + 2] == "য":
                out.append(_CONSONANTS[ch] + "y")
                i += 3
                if i < n and word[i] not in _MATRAS and word[i] != "্":
                    out.append("a")
                continue
            out.append(_CONSONANTS[ch])
            nxt = word[i + 1] if i + 1 < n else ""
            if nxt == "্":
                i += 2  # virama suppresses inherent vowel
            elif nxt in _MATRAS or nxt in _SIGNS:
                i += 1
            elif i == n - 1:
                if i >= 2 and word[i - 1] == "্" and ch in ("র", "ৰ", "ল"):
                    out.append("a")
                i += 1  # suppress final schwa except trailing conjunct -ra/-la
            else:
                out.append("a")
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def romanize_indic(text: str) -> str:
    """
    Transliterates Assamese/Bengali text to Title-Cased Roman text.
    Returns empty string if input has no Indic characters (so English rows stay clean).
    """
    if not text or not _INDIC_RANGE.search(text):
        return ""
    cleaned = normalize_pdf_indic(text)
    words = [_romanize_word(w) for w in cleaned.split(" ") if w]
    res = " ".join(w for w in words if w)
    return res.title()
