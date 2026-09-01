"""InvoiceProcessor - extract name/code/number/amount/date from OCR words.

Anchored extraction: locate the block containing a field's label (交款人 /
票据代码 / 票据号码 / 开票日期, plus VAT-invoice wording 发票代码 / 发票号码 /
开票时间), take the value glued after the label in the same block, and fall
back to the nearest block to the label's lower-right. amount prefers the 小写
numeric value (e.g. "(小写)4,180.76") and falls back to the Chinese 大写 value
from a 金额合计/价税合计 block.

Labels are matched exactly first, then fuzzily (difflib similarity over an
equal-length window) so OCR typos like 票据代码 -> 系据代码 and renamed-but-same
labels still extract. Fuzzy matches are disambiguated across fields so a 票据号码
row is never taken as the 票据代码 (they share 3 of 4 chars, ratio 0.75).
"""
import difflib
import re

from src.ocr.models import OcrResult
from src.processors.base import BaseProcessor
from src.processors.models import CardResult

_CN_NUM = "零壹贰叁肆伍陆柒捌玖拾佰仟万亿整正元角分"
_NUM_RE = r"\d[\d,]*\.\d{1,2}"
_DATE_RE = r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}"

# Minimum difflib ratio for a label to still count as a match when OCR has
# corrupted/renamed it (e.g. 票据代码 -> 系据代码, ratio 0.75; 交款人 -> 付款人,
# 0.67). 2-char labels are exempt from fuzzy matching to avoid false positives.
_FUZZY_RATIO = 0.62


def _box_center(word) -> tuple[float, float] | None:
    if not word.box:
        return None
    xs = [p[0] for p in word.box]
    ys = [p[1] for p in word.box]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def _label_exact(text: str, labels: tuple) -> tuple[str | None, int]:
    """First exact (label, index) occurrence in text, else (None, -1)."""
    for lab in labels:
        idx = text.find(lab)
        if idx >= 0:
            return lab, idx
    return None, -1


def _label_score(text: str, labels: tuple) -> tuple[float, str | None, int]:
    """Best (score, label, index) for the strongest match in text.

    Exact substring scores 1.0; otherwise the best fuzzy match over an
    equal-length sliding window (difflib ratio) among labels of len >= 3.
    Returns (0.0, None, -1) when nothing reaches _FUZZY_RATIO.
    """
    best = (0.0, None, -1)
    for lab in labels:
        idx = text.find(lab)
        if idx >= 0:
            return 1.0, lab, idx
    for lab in labels:
        n = len(lab)
        if n < 3:
            continue
        for start in range(len(text) - n + 1):
            ratio = difflib.SequenceMatcher(None, lab, text[start:start + n]).ratio()
            if ratio > best[0]:
                best = (ratio, lab, start)
    return best if best[0] >= _FUZZY_RATIO else (0.0, None, -1)


def _after_label(text: str, label: str, idx: int) -> str:
    """Text after the label, minus a leading : ： and whitespace."""
    return text[idx + len(label):].lstrip(" :：")


# ---- field validators / extractors ---------------------------------------

def _is_name(s: str) -> bool:
    return 1 <= len(s) <= 20 and all("一" <= c <= "龥" for c in s)


def _is_code(s: str) -> bool:
    return bool(re.fullmatch(r"\d{8,12}", s))


def _is_number(s: str) -> bool:
    return bool(re.fullmatch(r"\d{8,20}", s))


def _normalize_date(s: str) -> str:
    m = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m is None:
        return s
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def _is_cn_amount(s: str) -> bool:
    return 1 <= len(s) <= 20 and all(c in _CN_NUM for c in s)


def _name_extract(text: str) -> str | None:
    s = re.sub(r"\s+", "", text).lstrip(":：")
    return s if _is_name(s) else None


def _code_extract(text: str) -> str | None:
    s = re.sub(r"\s+", "", text).lstrip(":：")
    return s if _is_code(s) else None


def _no_extract(text: str) -> str | None:
    s = re.sub(r"\s+", "", text).lstrip(":：")
    return s if _is_number(s) else None


def _date_extract(text: str) -> str | None:
    m = re.search(_DATE_RE, text)
    return _normalize_date(m.group()) if m else None


def _geometry_fallback(words: list, label_pos: int, extract) -> str | None:
    """Nearest block to the label's lower-right whose text is a valid value."""
    lc = _box_center(words[label_pos])
    if lc is None:
        return None
    best, best_dist = None, float("inf")
    for j, w in enumerate(words):
        if j == label_pos:
            continue
        value = extract(w.text)
        if value is None:
            continue
        wc = _box_center(w)
        if wc is None:
            continue
        dx, dy = wc[0] - lc[0], wc[1] - lc[1]
        if dx < -30 or dy < -30:
            continue  # block sits upper-left of the label: not a value
        dist = dx * dx + dy * dy
        if dist < best_dist:
            best, best_dist = value, dist
    return best


def _value_after_label(words: list, labels: tuple, extract,
                       rival_labels: tuple = ()) -> str | None:
    """Value for a field from a block whose label matches `labels`.

    Exact label matches win outright across all words; only when none exists do
    fuzzy matches apply (OCR typos like 票据代码 -> 系据代码, or renamed-but-same
    labels), and only if this field's label scores strictly higher than any rival
    field's label on the same word — 票据代码 and 票据号码 share 3 of 4 chars
    (ratio 0.75), so without disambiguation a number could be read as a code.
    Same-block value glued after the label is preferred, then the nearest block
    to the label's lower-right.
    """
    # Pass 1: exact label anywhere. A block whose label is exact but whose
    # glued value is unusable (e.g. 交款人统一社会信用代码：…) must NOT
    # short-circuit to geometry — a later block may hold the real value
    # (交款人：黄以高). Collect exact hits; geometry is the last resort.
    exact_hits = []
    for i, w in enumerate(words):
        lab, idx = _label_exact(w.text, labels)
        if lab is None:
            continue
        value = extract(_after_label(w.text, lab, idx))
        if value is not None:
            return value
        exact_hits.append(i)
    if exact_hits:
        return _geometry_fallback(words, exact_hits[0], extract)

    # Pass 2: fuzzy, best-scoring across words, disambiguated vs rival fields.
    best = (0.0, -1, None, -1)  # (score, word idx, label, label idx)
    for i, w in enumerate(words):
        score, lab, idx = _label_score(w.text, labels)
        if lab is None:
            continue
        rival, _, _ = _label_score(w.text, rival_labels)
        if rival > score:
            continue
        if score > best[0]:
            best = (score, i, lab, idx)
    if best[1] >= 0:
        i, lab, idx = best[1], best[2], best[3]
        value = extract(_after_label(words[i].text, lab, idx))
        if value is not None:
            return value
        return _geometry_fallback(words, i, extract)
    return None


def _extract_amount(words: list) -> str | None:
    # 1) numeric 小写 value — "(小写)4,180.76"
    for w in words:
        if "小写" in w.text:
            m = re.search(_NUM_RE, w.text)
            if m:
                return m.group()
    # 2) 金额合计 / 价税合计 block: numeric first, then Chinese 大写.
    for w in words:
        for label in ("金额合计", "价税合计", "金额"):
            _, lab, idx = _label_score(w.text, (label,))
            if lab is None:
                continue
            m = re.search(_NUM_RE, w.text)
            if m:
                return m.group()
            rest = _after_label(w.text, lab, idx)
            rest = re.sub(r"[（(]?大写[）)]?", "", rest)
            rest = re.sub(r"\s+", "", rest)
            if _is_cn_amount(rest):
                return rest
            break
    return None


class InvoiceProcessor(BaseProcessor):
    card_type = "invoice"

    def process(self, ocr_result: OcrResult) -> CardResult:
        words = ocr_result.words if ocr_result else []
        fields: dict[str, str] = {}
        missing: list[str] = []

        anchored = [
            ("name", ("交款人", "姓名", "购方名称", "购买方名称", "付款人"), _name_extract),
            ("invoice_code", ("票据代码", "发票代码"), _code_extract),
            ("invoice_no", ("票据号码", "发票号码"), _no_extract),
            ("date", ("开票日期", "开票时间"), _date_extract),
        ]
        all_labels = [labels for _, labels, _ in anchored]
        for key, labels, extract in anchored:
            rivals = tuple(l for other in all_labels for l in other
                           if other is not labels)
            value = _value_after_label(words, labels, extract, rival_labels=rivals)
            if value:
                fields[key] = value
            else:
                missing.append(key)

        amount = _extract_amount(words)
        if amount:
            fields["amount"] = amount
        else:
            missing.append("amount")

        return CardResult(card_type=self.card_type, fields=fields, missing=missing)
