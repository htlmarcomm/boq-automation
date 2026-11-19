"""Brands (and other terms, such as Multikit) whose components must never be suggested, selected,
replaced in, approved or exported, and whose BOQ lines get no new mapping.

One rule, decided from the Item Master itself and stamped on each record (Component.excluded):

  1. a record that names the brand in ANY column (Item Brief, Description, Family, Make, Model...);
  2. a record that carries one of the brand's model series without ever saying the brand
     ("REFNET KHRP26A72T6", "FILTER CHAMBER FOR DUCTABLE FXMQ63PBV36"): a series is learned from
     the records of rule 1, and is dropped if any record naming a different brand uses it;
  3. series listed in EXCLUDED_MODEL_PREFIXES, for ones the Item Master does not reveal.

A record that names a different brand is never excluded by rule 2 or 3. Nothing is deleted or
edited: records stay in the Item Master, the database and every historical BOQ, and keep their
Item Numbers. They are only kept out of every choice. Historical mappings, approvals and
confidence scores never override this.
"""
import re
from dataclasses import replace

from app.core.config import get_settings
from app.services.item_master.normalize import BRANDS


def brands() -> list[str]:
    """Every excluded name: the brands (EXCLUDED_BRANDS) and other terms (EXCLUDED_TERMS, e.g. Multikit)."""
    s = get_settings()
    out: list[str] = []
    for raw in (s.excluded_brands, s.excluded_terms):
        for b in raw.split(","):
            if b.strip() and b.strip().lower() not in {x.lower() for x in out}:
                out.append(b.strip())
    return out


def extra_prefixes() -> list[str]:
    return [p.strip().upper() for p in get_settings().excluded_model_prefixes.split(",") if p.strip()]


def signature() -> tuple:
    """Changes when the configuration does, so caches built under another rule are not reused."""
    return tuple(b.lower() for b in brands()), tuple(extra_prefixes())


def _word(brand: str) -> re.Pattern:
    """The name in any spelling: case, spaces, hyphens or a plural do not hide it
    ("Multikit", "Multi Kit", "MULTI-KITS")."""
    letters = [re.escape(ch) for ch in brand if not ch.isspace() and ch not in "-_"]
    return re.compile(r"\b" + r"[\s\-_]?".join(letters) + r"S?\b", re.I)


def term_in(text: str) -> str:
    """The excluded brand or term a text names ("" when none). A BOQ line naming one gets no new
    mapping: the rule covers the parent description as well as the components."""
    for name in brands():
        if _word(name).search(text or ""):
            return name
    return ""


def _blob(c) -> str:
    return " ".join(str(v) for v in c.raw.values() if v not in (None, ""))


def _series(models) -> set[str]:
    """Leading letters of each model number: FXFSQ50ARV16 -> FXFSQ. Short prefixes say too little."""
    out = set()
    for m in models:
        found = re.match(r"[A-Z]+", m.upper())
        if found and len(found.group(0)) >= 3:
            out.add(found.group(0))
    return out


def find(components) -> dict[str, str]:
    """Item No. -> why it is excluded, for every excluded record."""
    names = brands()
    if not names:
        return {}
    blobs = {c.item_no: _blob(c) for c in components}
    excluded: dict[str, str] = {}
    for brand in names:
        pattern = _word(brand)
        others = [b for b in BRANDS if b.lower() != brand.lower() and b.lower() not in {n.lower() for n in names}]
        other = re.compile(r"\b(" + "|".join(re.escape(b) for b in others) + r")\b", re.I) if others else None
        named = {}
        for c in components:
            hit = [k for k, v in c.raw.items() if v not in (None, "") and pattern.search(str(v))]
            if hit:
                named[c.item_no] = hit[0]
                excluded.setdefault(c.item_no, f"{brand} component (named in {hit[0]})")
        series: set[str] = set()
        for c in components:
            if c.item_no in named:
                series |= _series(c.attrs.models)
        # A series any record of another brand also uses is not this brand's alone.
        for c in components:
            if c.item_no not in named and other is not None and other.search(blobs[c.item_no]):
                series -= _series(c.attrs.models)
        series |= set(extra_prefixes())
        for c in components:
            if c.item_no in excluded:
                continue
            if other is not None and other.search(blobs[c.item_no]):
                continue
            hit = _series(c.attrs.models) & series
            if hit:
                excluded[c.item_no] = f"{brand} component (model series {sorted(hit)[0]})"
    return excluded


def mark(components) -> list:
    """The same records, with `excluded` set on each excluded one (copies; the input is untouched)."""
    found = find(components)
    return [replace(c, excluded=found[c.item_no]) if c.item_no in found else c for c in components]
