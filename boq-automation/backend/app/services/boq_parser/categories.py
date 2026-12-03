"""The category (discipline or sub-category) of a worksheet, from its name and, when the name says
nothing, from what it lists. Used only to head the sheets in the final BOQ: matching never sees it.
"""
from __future__ import annotations

import re

PROJECT_TYPES = ("HVAC", "MEP")

# Whole disciplines: named in a sheet, they win over the sub-categories ("Fire Fighting Piping").
DISCIPLINES: list[tuple[str, str]] = [
    ("Fire Alarm", r"fire\s*alarm|fire\s*detection|\bfas\b|\bfda\b"),
    ("Firefighting", r"fire\s*-?\s*fighting|fire\s*protection|\bff\b|sprinklers?|hydrants?"),
    ("Plumbing", r"plumbing|\bphe\b|sanitary|sewage|sewerage|water\s*supply"),
    ("Electrical", r"electrical|electrification|\belec\b"),
    ("ELV", r"\belv\b|low\s*voltage\s*systems?|\bcctv\b|access\s*control|public\s*address|data\s*(and|&)\s*voice"),
]
SUBCATEGORIES: list[tuple[str, str]] = [
    ("Cooling Towers", r"cooling\s*towers?"),
    ("Chillers", r"chillers?|chilling\s*(unit|machine)s?"),
    ("AHUs", r"\bahus?\b|air\s*handling\s*units?|\btfas?\b"),
    ("FCUs", r"\bfcus?\b|fan\s*coil\s*units?"),
    ("VRF System", r"\bvr[fv]\b"),
    ("Split / Package Units", r"split\s*(unit|ac|a/c)s?|ductable|package[d]?\s*(unit|ac)s?|cassette"),
    ("Pumps", r"pumps?"),
    ("Ducting", r"duct(s|ing|work)?\b"),
    ("Air Distribution", r"grill?es?|diffusers?|dampers?|air\s*distribution|air\s*terminals?"),
    ("Ventilation", r"ventilation|exhaust\s*fans?|fresh\s*air\s*fans?"),
    ("Insulation", r"insulation"),
    ("Piping", r"pip(e|es|ing)\b"),
    ("BMS / Controls", r"\bbms\b|building\s*management|\bcontrols?\b"),
    ("HVAC", r"\bhvac\b|air\s*-?\s*condition(ing|er)s?"),
]
# A sheet name that says nothing about its scope: "Sheet1", "BOQ", "Annexure A", "Part 2".
UNNAMED = re.compile(r"^\s*(?:(?:sheet|boq|bill|table|annexure|annex|schedule|part|section|data|price\s*bid|"
                     r"boq\s*sheet)\s*)?[-_.\s]*(?:\d{1,3}|[a-z]|[ivx]{1,4})?\s*$", re.I)


def _found(text: str, rules) -> list[str]:
    t = " ".join(str(text or "").replace("_", " ").split()).lower()
    return [label for label, pattern in rules if re.search(pattern, t)]


def _from_contents(texts: list[str]) -> str:
    """The category most of the sheet's headings and items name, when one clearly leads."""
    for rules in (DISCIPLINES, SUBCATEGORIES):
        hits: dict[str, int] = {}
        for text in texts:
            for label in _found(text, rules):
                hits[label] = hits.get(label, 0) + 1
        if hits:
            best = max(hits, key=hits.get)
            if hits[best] >= 2 and hits[best] >= 0.5 * sum(hits.values()):
                return best
    return ""


def categorise(name: str, texts: list[str], project_type: str = "") -> str:
    """The heading this worksheet goes under. A name that states one category gives that category;
    a name of its own that states none (or several) is kept as written; an unnamed sheet is read
    from its contents, else filed under the project type's general works."""
    disciplines = _found(name, DISCIPLINES)
    if disciplines:
        return disciplines[0]
    subs = _found(name, SUBCATEGORIES)
    if len(subs) == 1:
        return subs[0]
    if subs or not UNNAMED.match(name):
        return name.strip()
    return _from_contents(texts) or (f"{project_type} Works" if project_type else name.strip())


def same_name(a: str, b: str) -> bool:
    """'AHU' and 'AHUs', 'Fire Fighting' and 'Firefighting' are one heading, not two levels."""
    def key(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower()).rstrip("s")
    return key(a) == key(b)
