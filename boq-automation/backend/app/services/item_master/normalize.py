"""HVAC/MEP nomenclature normalisation shared by BOQ text and Item Master records.

Item Master columns such as Size, Make and Model are unreliable: they were populated by
splitting the Item Brief (Model holds values like "wall", "UNIT", "CHARGES"). Technical
attributes are therefore parsed from the text itself.
"""
import re
from dataclasses import dataclass, field

# Applied in order on upper-cased text.
PHRASES: list[tuple[str, str]] = [
    (r"\bS\.?I\.?T\.?C\.?\b", "SUPPLY INSTALLATION TESTING COMMISSIONING"),
    (r"\bINSTALLATIONOF\b", "INSTALLATION OF"),
    (r"\bINSTALL?AS?T?ION\b|\bINSTALLASTION\b|\bINSTALL?TION\b", "INSTALLATION"),
    (r"\bTABLE TOP STRUCTURE\b", "TABLE TOP STAND"),
    (r"\bDISMANTL\w*\b", "DISMANTLING"),
    (r"\bDGT\b|\bDOUBLE GAS TIGHT\b", "GAS TIGHT"),
    (r"\bALPHA\b", "ALFA"),
    (r"\bCABLING\b", "CABLE"),
    # Refrigerant numbers: "R-410 for" must not swallow the space ("R410AFOR").
    (r"\bR[- ]?410(?:[- ]?A)?\b", "R410A"),
    (r"\bR[- ]?32\b", "R32"),
    (r"\bR[- ]?22\b", "R22"),
    (r"\bR[- ]?407(?:[- ]?C)?\b", "R407C"),
    # Common typos and spaced abbreviations in BOQs: "M S Stand", "G I Duct", "Shfiting", "Vacumizing".
    (r"\bSH[FI]{1,2}T[IN]{1,2}G\b|\bSHIFTNG\b", "SHIFTING"),
    (r"\bVACC?UU?MI?[SZ]?ING\b|\bVACC?UMI[SZ]\w*\b", "VACUUMING"),  # not "VACUUM PUMP"
    (r"\bCOMMISI?ON\w*\b|\bCOMISSION\w*\b", "COMMISSIONING"),
    (r"\bM\.?\s?S\.?(?=\s+(?:STAND|PIPE|ANGLE|PLATE|CHANNEL|SHEET|FRAME|SUPPORT|STRUCTURE|FABRICATION|CLAMP|BRACKET|GRATING|CABLE|DUCT|TANK|OUTDOOR|BASE|ROD)\b)", "MS"),
    (r"\bG\.?\s?I\.?(?=\s+(?:PIPE|DUCT|SHEET|RING|ANGLE|CHANNEL|SUPPORT|CLAMP|TRAY|CONDUIT|FITTING|ELBOW|BEND)\b)", "GI"),
    (r"\bS\.?\s?S\.?(?=\s+(?:PIPE|SHEET|TANK|DUCT|ANGLE|PLATE|CHANNEL|FITTING|ELBOW|BEND|REDUCER)\b)", "SS"),
    (r"\bP\.?\s?V\.?\s?C\.?(?=\s+(?:PIPE|DRAIN|CONDUIT|FITTING|ELBOW|BEND|SHEET)\b)", "PVC"),
    (r"\bINSTALL?ATON\b|\bINSTALATION\b|\bINSTALLTION\b", "INSTALLATION"),
    # Misspellings found in the Item Master itself ("INTALLATION OF AIR CURTAIN": 90 records).
    (r"\bINTALL?ATION\b|\bINISTALL?ATION\b|\bINSATLL?ATION\b|\bINSTALLATIO\b|\bINSTALLAION\b|\bINSTLL?ATION\b",
     "INSTALLATION"),
    (r"\bINSTALLING\b|\bINSTALLED\b", "INSTALLATION"),
    (r"\bSUPP?Y\b|\bSUPLLY\b|\bSUUPLY\b", "SUPPLY"),  # "Suppy and installation of ..." (client BOQs)
    # One product written as one word or two: BOQs say "Aircurtain", "Refnuts", "Multikit".
    (r"\bAIR[- ]?CURTAINS?\b", "AIR CURTAIN"),
    (r"\bREF[- ]?N[EU]TS?\b", "REFNET"),
    (r"\bMULTI[- ]?KITS?\b", "MULTIKIT"),
    # Plurals of acronyms ("DDCs for AHU", "IDUs"): too short for the plural rule in tokens().
    (r"\b(DDC|IDU|ODU|AHU|FCU|VAV|HRV|ERV|VFD|MCB|MCCB|ELCB|RCCB|PCB)'?S\b", r"\1"),
    (r"\bCABLE RACKS?\b", "CABLE TRAY"),
    (r"\bCONTINOUS\b|\bCONTINUOS\b|\bCONTINIOUS\b", "CONTINUOUS"),  # "perforated type cable rack system": a cable tray
    (r"\bFIXING\b|\bERECTION\b|\bMOUNTING\b", "INSTALLATION"),
    (r"\bPIPING\b|\bPIPES\b|\bPIPEWORK\b", "PIPE"),
    (r"\bDUCTING\b|\bDUCTWORK\b", "DUCT"),
    # Abbreviations engineers use for unit types: "H.W.U", "HWU", "4way C.U.", "CSU".
    (r"\bH\.\s?W\.?\s?U\b\.?|\bHWU\b|\bH\.\s?W\.(?=\s)", "HIWALL UNIT"),
    (r"\b((?:1|2|4|ONE|TWO|FOUR)[- ]?WAY)\s*C\.\s?U\b\.?", r"\1 CASSETTE UNIT"),
    (r"\bCASS?ET?TE?S?\b|\bCASSATE\b|\bCASETTES?\b", "CASSETTE"),
    (r"\bC\.?S\.?U\b\.?", "CEILING SUSPENDED UNIT"),
    (r"\bHIGHWALL\b", "HIWALL"),
    # Capacity spellings: "2.5 T.R.", "2.5 RT", "Tons of refrigeration".
    (r"\bT\.\s?R\b\.?", "TR"),
    (r"(?<=\d)\s*RT\b|\bTONS? OF REFRIGERATION\b", " TR"),
    (r"\bOUTDOOR UNITS?\b|\bODUS?\b|\bCONDENSING UNITS?\b", "ODU"),
    (r"\bINDOOR UNITS?\b|\bINDOORS?\b|\bIDUS?\b", "IDU"),
    (r"\bAIR HANDL?I?N?G UNITS?\b|\bAHUS\b", "AHU"),
    (r"\bFAN COIL UNITS?\b|\bFCUS\b", "FCU"),
    (r"\bHI[- ]?WALL\b|\bHIGH[- ]WALL\b", "HIWALL"),
    (r"\bDUCTED\b|\bDUCTABLE\b", "DUCTABLE"),
    (r"\bVRF\b|\bNVRV\b", "VRV"),
    (r"\bREMORTE?\b", "REMOTE"),
    (r"\bCONTROLLAR\b|\bCONTROLLERS\b", "CONTROLLER"),
    (r"\bCANVASS\b", "CANVAS"),
    (r"\bALUMINUM\b", "ALUMINIUM"),
    (r"\bMILD STEEL\b", "MS"),
    (r"\bGALVAN[IS]ZED( IRON)?\b|\bGALVANI[SZ]ED( IRON)?\b", "GI"),
    (r"\bSTAINLESS STEEL\b", "SS"),
    (r"\bCU\b", "COPPER"),
    (r"\bANTI[- ]?CORROSI(ON|VE)\b", "ANTICORROSION"),
    (r"\bMOTORI[SZ]ED\b", "MOTORISED"),
    (r"\bPANELS\b", "PANEL"),
    (r"\bFANS\b", "FAN"),
    (r"\bCABLES\b", "CABLE"),
    (r"\bVALVES\b", "VALVE"),
    (r"\bPUMPS\b", "PUMP"),
    (r"\bUNITS\b", "UNIT"),
    (r"\bGRILLS?\b|\bGRILLES\b", "GRILLE"),
    (r"\bINSULATED\b", "INSULATION"),
]

STOP = {
    "A", "AN", "AND", "THE", "OF", "FOR", "WITH", "IN", "ON", "TO", "AS", "AT", "BY", "ETC", "ALL", "OR",
    "SUPPLY", "SUPPLYING", "INSTALLATION", "TESTING", "COMMISSIONING", "PROVIDING", "FURNISHING",
    "MAKE", "TYPE", "ADDITIONAL", "EXTRA", "VACUUMING", "INCLUDED", "INCLUDING", "COMPLETE", "ITEM", "ITEMS", "LOT", "SET", "NOS", "MM", "INCH",
    "DIA", "SIZE", "TR", "HP", "CFM", "KW", "WORK", "WORKS", "PROPERLY", "ADEQUATE", "BETWEEN", "NON",
    "FOLLOWING", "CAPACITIES", "CAPACITY", "SPECIFICATION", "SPECIFICATIONS", "PER", "NO", "NOS.",
    # Specification labels and scope wording: they say how, not what.
    "ONLY", "MODEL", "CAP", "NOMINAL", "LPS", "CMH", "SUITABLE", "ABOVE", "MENTIONED", "REQUIRED",
}

# Equipment forms that are not interchangeable. A generic CASSETTE is compatible with any
# cassette subtype; two different specific forms are a hard conflict.
CASSETTE_FORMS = [
    ("CASSETTE_1WAY", r"\b(?:1|ONE)[- ]?WAY\b"),
    ("CASSETTE_2WAY", r"\b(?:2|TWO)[- ]?WAY\b"),
    ("CASSETTE_4WAY", r"\b(?:4|FOUR)[- ]?WAY\b|\bROUND[- ]?FLOW\b"),
    ("CASSETTE_CORNER", r"\bCORNER\b"),
]
OTHER_FORMS = [
    ("HIWALL", r"\bHIWALL\b|\bWALL MOUNTED\b"),
    ("DUCTABLE", r"\bDUCTABLE\b"),
    ("TOWER", r"\bTOWER\b|\bFLOOR STANDING\b"),
    ("CEILING_SUSPENDED", r"\bCEILING SUSPENDED\b|\bUNDER CEILING\b"),
]


def equipment_forms(t: str) -> set[str]:
    """t must be canonical text."""
    if re.search(r"\bCASSETTE\b|\bROUND[- ]?FLOW\b", t):
        found = {name for name, rx in CASSETTE_FORMS if re.search(rx, t)}
        return found or {"CASSETTE"}
    found = {name for name, rx in OTHER_FORMS if re.search(rx, t)}
    if not found and re.search(r"\bCEILING CONCEALED\b", t):
        found.add("DUCTABLE")
    return found


# What a Daikin (and similar) model number itself says, for Item Master briefs such as
# "DAIKIN FXFSQ50ARV16 IDU UNIT" that state neither the capacity nor the unit type.
# Indoor units: the digits are a capacity class (kW x 10). Outdoor VRV units: the digits are HP.
IDU_FORMS = [
    (r"^FX(?:FS?|FR|Z)Q$", {"CASSETTE_4WAY"}), (r"^FXCQ$", {"CASSETTE_2WAY"}),
    (r"^FXKQ$", {"CASSETTE_1WAY", "CASSETTE_CORNER"}), (r"^FXEQ$", {"CASSETTE_1WAY"}),
    (r"^FX[UH]Q$", {"CEILING_SUSPENDED"}), (r"^FXAR?Q$", {"HIWALL"}), (r"^FT[A-Z]{1,3}$", {"HIWALL"}),
    (r"^FX(?:M|D|DR|S|DS|MF)Q$", {"DUCTABLE"}), (r"^FD(?:MFQ?|BF|R|UM)$", {"DUCTABLE"}),
    (r"^FX[LNV]Q$", {"TOWER"}), (r"^FV[A-Z]{1,3}$", {"TOWER"}), (r"^FC[A-Z]{1,3}$", {"CASSETTE"}),
]
KW_CLASS = {15: 1.7, 20: 2.2, 25: 2.8, 32: 3.6, 40: 4.5, 50: 5.6, 63: 7.1, 71: 8.0, 80: 9.0, 100: 11.2,
            125: 14.0, 140: 16.0, 200: 22.4, 250: 28.0, 400: 45.0, 500: 56.0}
BTU_CLASS = {12, 18, 24, 30, 36, 42, 48, 54, 60}  # "FDMF36" = 36,000 BTU/h = 3 TR
KW_PER_TR = 3.517
# A capacity read from a model number is nominal (FXFSQ100 = 3.18 TR is sold as "3 TR"), so it is
# compared with a wider tolerance than a capacity both sides state.
NOMINAL_TOLERANCE = 0.12
IDU_MODEL_RE = re.compile(r"^(F[A-Z]{1,4})(\d{2,3})(?=[A-Z]|$)")
ODU_MODEL_RE = re.compile(r"^(R[A-Z]{0,4}Q)(\d{1,3})(?=[A-Z]|$)")


def model_specs(model: str) -> tuple[dict[str, float], set[str], set[str]]:
    """(capacity, forms, sides) implied by one model number; empty when it is not recognised."""
    m = ODU_MODEL_RE.match(model)
    if m and 4 <= int(m.group(2)) <= 130:
        return {"hp": float(m.group(2))}, set(), {"ODU"}
    m = IDU_MODEL_RE.match(model)
    if not m:
        return {}, set(), set()
    series, digits = m.group(1), int(m.group(2))
    forms = next((f for rx, f in IDU_FORMS if re.match(rx, series)), None)
    if forms is None:
        return {}, set(), set()
    # Capacity only where the naming is certain: VRV indoor units (FX..) use the kW class; other
    # series use thousands of BTU/h for their small sizes (FDMF36 = 3 TR, FDBF24 = 2 TR) but not
    # consistently above that (FDR130 = 11 TR, yet FDMF140 = 4 TR), so those are left unstated.
    cap: dict[str, float] = {}
    if series.startswith("FX"):
        if digits in KW_CLASS:
            cap["tr"] = round(KW_CLASS[digits] / KW_PER_TR, 2)
    elif digits in BTU_CLASS and not series.startswith("FT"):
        cap["tr"] = round(digits / 12, 2)
    return cap, set(forms), {"IDU"}


def infer_from_models(a: "Attrs") -> None:
    """Fill capacity, unit type and side from the model number where the text does not state them.
    Stated values always win; inferred capacities are remembered, since they are nominal."""
    caps: dict[str, set[float]] = {}
    forms: set[str] = set()
    sides: set[str] = set()
    for model in a.models:
        cap, f, s = model_specs(model)
        for k, v in cap.items():
            caps.setdefault(k, set()).add(v)
        forms |= f
        sides |= s
    for k, vals in caps.items():
        if k not in a.capacity and len(vals) == 1:
            a.capacity[k] = vals.pop()
            a.inferred.add(k)
    if forms and not a.forms:
        a.forms = forms
    if sides and not a.sides:
        a.sides = sides


def forms_conflict(required: set[str], offered: set[str]) -> bool:
    if not required or not offered:
        return False
    def widen(s: set[str]) -> set[str]:
        return s | ({"CASSETTE"} if any(x.startswith("CASSETTE") for x in s) else set())
    req, off = widen(required), widen(offered)
    specific_req = {x for x in req if x != "CASSETTE"}
    specific_off = {x for x in off if x != "CASSETTE"}
    if specific_req and specific_off:
        return not (specific_req & specific_off)
    return not (req & off)


def unit_sides(t: str) -> set[str]:
    out = {s for s in ("IDU", "ODU") if re.search(rf"\b{s}\b", t)}
    if re.search(r"\bEVAPORATOR UNIT\b|\bROOM UNIT\b", t):  # the indoor unit, in older BOQ wording
        out.add("IDU")
    return out
BRANDS = ["DAIKIN", "MITSUBISHI", "BLUESTAR", "MIDEA", "CARRIER", "VOLTAS", "TRANE", "SAMSUNG", "HITACHI",
          "TOSHIBA", "CARYAIRE", "LG", "PANASONIC", "HISENSE", "O GENERAL"]
MATERIALS = ["UPVC", "CPVC", "PVC", "HDPE", "PPR", "COPPER", "GI", "MS", "SS", "ALUMINIUM", "BRASS",
             "NITRILE", "XLPE", "FIBREGLASS", "HUME"]
# Materials a BOQ may use loosely for one another: a soft penalty, not a rejection.
MATERIAL_FAMILIES = [{"PVC", "UPVC"}]
NOT_MODELS = re.compile(r"^(R\d{2,3}[A-Z]?|IP\d+|\d+[A-Z]{1,5}|DN\d+|PN\d+|SCH\d+|M\d+|\d+X\d+)$")
# "PIPE-12.7 MM", "DUCT-450", "SIZE 40": a component word and a figure, never a model number. Read
# as a model it would hide the diameter from the size check.
WORD_FIGURE_RE = re.compile(
    r"^(PIPE|PIPING|TUBE|TUBING|DUCT|CABLE|WIRE|VALVE|ELBOW|TEE|BEND|FLANGE|REDUCER|SOCKET|UNION|NIPPLE|SLEEVE|"
    r"CLAMP|SIZE|DIA|DIAMETER|GRILLE|DAMPER|DIFFUSER|INSULATION|SHEET|PLATE|ROD|ANGLE|CHANNEL|FLOOR|LEVEL|ROOM|"
    r"ZONE|BLOCK|WING|PHASE|CLASS|CORE|GAUGE|THICK|THICKNESS|LENGTH|WIDTH|HEIGHT|DEPTH|TYPE)\d+(?:MM|M|CM)?$")

SIZE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:MM\b|MM\.|M\.M\b)")
DN_RE = re.compile(r"\b(?:DN|NB)\s*-?\s*(\d+(?:\.\d+)?)\b|\b(\d+(?:\.\d+)?)\s*NB\b")
PHI_RE = re.compile(r"[Ø]\s*(\d+(?:\.\d+)?)")
# 1/2", 1-1/8", 1 1/8 inch, 3/4'' and the master's 5/8' (a single quote after a fraction is an inch mark).
INCH_RE = re.compile(r"(?<![\d./])(\d+[- ]\d+/\d+|\d+(?:\.\d+)?|\d+/\d+)\s*(?:\"|''|INCH\b|INCHES\b)")
INCH_QUOTE_RE = re.compile(r"(?<![\d./])(\d+[- ]\d+/\d+|\d+/\d+)\s*'(?!')")
# Wall or insulation thickness, kept apart from diameter: "13 MM THICK", "THICKNESS 19 MM", "19MM THK".
THICK_RES = [re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:MM\.?)?\s*(?:THK|THICK(?:NESS)?)\b\.?"),
             re.compile(r"\b(?:THK|THICK(?:NESS)?)\.?\s*(?:OF\s*)?[:=\-]?\s*(\d+(?:\.\d+)?)\s*MM\b")]
# A size labelled as the diameter of the pipe (so the other sizes of an insulation item are its thickness).
DIA_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*MM\.?\s*(?:DIA\b|DIAMETER\b|OD\b|PIPE\b)|\b(?:DIA|DIAMETER|OD)\.?\s*[:=\-]?\s*(\d+(?:\.\d+)?)")
# What a pipe, fitting or insulation serves. Refrigerant and drain piping must never be confused.
SERVICE_RES = [
    ("DRAIN", re.compile(r"\bDRAIN(?:AGE)?\b|\bCONDENSATE\b|\bRAIN ?WATER\b|\bSOIL\b|\bWASTE WATER\b")),
    ("REFRIGERANT", re.compile(r"\bREFRIGERA(?:NT|TION)\b|\bLIQUID (?:LINE|PIPE)\b|\bSUCTION (?:LINE|PIPE)\b"
                               r"|\bGAS (?:LINE|PIPE)\b|\bACR\b|\bREFNET\b|\bBRANCH JOINT\b|\bHEADER\b.*\bVRV\b")),
    ("WATER", re.compile(r"\bCHILLED WATER\b|\bCHW\b|\bHOT WATER\b|\bCONDENSER WATER\b|\bCOOLING WATER\b"
                         r"|\bMAKE[- ]?UP WATER\b|\bDOMESTIC WATER\b|\bWATER (?:LINE|PIPE)\b|\bPLANT ROOM\b")),
]
# Which line of a refrigerant pair a pipe is: "(LIQUID) 19.1 MM", "( GAS )", "SUCTION LINE".
ROLE_RES = [("LIQUID", re.compile(r"\bLIQUID\b")),
            ("GAS", re.compile(r"\(\s*GAS\s*\)|\bGAS (?:LINE|PIPE)\b|\bSUCTION\b|\bDISCHARGE LINE\b"))]
PIPING_RE = re.compile(r"\b(PIPE|TUBE|TUBING|ELBOW|BEND|TEE|REDUCER|COUPLER|COUPLING|SOCKET|UNION|NIPPLE|FLARE|"
                       r"END CAP|CROSSOVER|TRAP)\b")
NOT_PIPING_RE = re.compile(r"\b(CABLE|WIRE|EARTH|CONDUIT|TRAY|DUCT)\b")
# The services a piping material can carry when the text does not say: copper is refrigerant (ACR)
# or water piping, never drain; plastics are drain or water, never refrigerant.
MATERIAL_SERVICES = {"COPPER": {"REFRIGERANT", "WATER"}, "PVC": {"DRAIN", "WATER"}, "UPVC": {"DRAIN", "WATER"},
                     "CPVC": {"DRAIN", "WATER"}, "HDPE": {"DRAIN", "WATER"}, "PPR": {"WATER", "DRAIN"},
                     "GI": {"WATER", "DRAIN"}, "MS": {"WATER", "DRAIN"}}
DIM_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:MM)?\s*[X*]\s*(\d+(?:\.\d+)?)(?:\s*(?:MM)?\s*[X*]\s*(\d+(?:\.\d+)?))?")
TRAILING_NUM_RE = re.compile(r"(?:\s|-)(\d{2,4})\s*$")
UNIT_RES = {
    "tr": re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-\s*)?(?:TR|TONS?|TONNAGE)\b"),
    "hp": re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*HP\b"),
    "cfm": re.compile(r"(?<![\d.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*CFM\b"),
    "kw": re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*KW\b"),
}
# Airflow in other units, converted to CFM: "4717 lps", "17000 CMH".
AIRFLOW_RES = [(re.compile(r"(?<![\d.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:LPS|L/S)\b"), 2.119),
               (re.compile(r"(?<![\d.])(\d+(?:,\d{3})*(?:\.\d+)?)\s*(?:CMH|M3/HR?|CUM/HR?)\b"), 0.5886)]
# Label before the figure: "Capacity (TR): 2.56", "TR - 2.56".
TR_LABEL_RE = re.compile(r"\bTR\b\s*\)?\s*[:=-]\s*(\d+(?:\.\d+)?)(?![\d.]*\s*(?:MM|HP|KW|CFM|TR)\b)")
# "1.5 T" means tonnes of refrigeration only on an air-conditioning unit.
SHORT_TR_RE = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*T\b(?![-/])")
UNIT_WORDS_RE = re.compile(r"\b(UNIT|AC|SPLIT|CASSETTE|HIWALL|DUCTABLE|IDU|ODU|AIR CONDITIONER|TOWER)\b")
SQMM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*SQ\.?\s*MM\b")
CORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*CORE\b")
# "24 G", "22 SWG", and "METAL DUCT 22 GSS DUCTING" (the gauge written before the sheet, GSS = galvanised
# steel sheet). Sheet gauges run 10-30, so "50 GSS" stays a number.
GAUGE_RE = re.compile(r"(?<![\d.])(\d{2})\s*(?:G\b|GA\b|GAUGE\b|GUAGE\b|SWG\b|(?=GSS\b))")
MODEL_RE = re.compile(r"(?<![A-Z0-9])[A-Z][A-Z0-9]*(?:[-/][A-Z0-9]+)*(?![A-Z0-9])")
DEPRECATED_RE = re.compile(r"^\s*(N\s*/?\s*A)\b", re.I)
INSTALL_RE = re.compile(r"\b(INSTALL\w*|INSTALATION|INSTALATON|INTALL?ATION|INISTALL?ATION|INSATLL?ATION"
                        r"|INSTLL?ATION|ERECTION|FIXING)\b", re.I)


def canon(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").upper().replace(" ", " ")).strip()
    for pat, rep in PHRASES:
        t = re.sub(pat, rep, t)
    return t


def stem(word: str) -> str:
    return word[:-1] if len(word) > 4 and word.endswith("S") and not word.endswith("SS") else word


def search_terms(text: str) -> list[str]:
    """Words and word pairs for text search, singular, so SLEEVES finds SLEEVE and the reverse."""
    words = [stem(w) for w in re.findall(r"[A-Z0-9][A-Z0-9.]*", text)]
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


def tokens(text: str) -> list[str]:
    """Meaningful words of already-canonical text."""
    out = []
    for w in re.findall(r"[A-Z][A-Z0-9]+|[A-Z]", text):
        if w in STOP:
            continue
        out.append(w[:-1] if len(w) > 4 and w.endswith("S") and not w.endswith("SS") else w)
    return out


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _inch(s: str) -> float:
    whole = 0.0
    m = re.match(r"^(\d+)[- ](\d+/\d+)$", s)
    if m:  # 1-1/8 or 1 1/8
        whole, s = float(m.group(1)), m.group(2)
    if "/" in s:
        a, b = s.split("/")
        return round((whole + float(a) / float(b)) * 25.4, 2)
    return round(float(s) * 25.4, 2)


# Inch sizes become mm with rounding: 5/8" = 15.875 is written 15.88 or 15.9, 1-1/4" = 31.75 is
# written 31.7 or 31.8. Two figures are the same size only when they round the same inch size, or are
# within a few hundredths of a millimetre. 20 mm is never 25 mm, and 41.1 mm is not 41.3 mm.
INCH_SIZES = sorted({round(n / 16 * 25.4, 3) for n in range(2, 129)})


def _inch_size(v: float) -> float | None:
    for s in INCH_SIZES:
        if abs(v - s) <= 0.06:
            return s
    return None


def same_size(a: float, b: float) -> bool:
    if abs(a - b) <= 0.03:
        return True
    ia = _inch_size(a)
    return ia is not None and ia == _inch_size(b)


def common_sizes(required, offered) -> set[float]:
    """The required sizes that the offered ones state (exactly, up to inch/mm rounding)."""
    return {r for r in required if any(same_size(r, o) for o in offered)}


@dataclass
class Attrs:
    sizes: set[float] = field(default_factory=set)
    soft_sizes: set[float] = field(default_factory=set)  # trailing bare numbers: "JET NOZZLE 400"
    dims: set[tuple] = field(default_factory=set)
    capacity: dict[str, float] = field(default_factory=dict)
    sqmm: set[float] = field(default_factory=set)
    core: set[float] = field(default_factory=set)
    gauge: set[int] = field(default_factory=set)
    models: set[str] = field(default_factory=set)
    brands: set[str] = field(default_factory=set)
    materials: set[str] = field(default_factory=set)
    forms: set[str] = field(default_factory=set)
    sides: set[str] = field(default_factory=set)
    refrigerants: set[str] = field(default_factory=set)
    inferred: set[str] = field(default_factory=set)  # capacity keys read from a model number (nominal)
    thickness: set[float] = field(default_factory=set)  # wall or insulation thickness, mm (never a diameter)
    services: set[str] = field(default_factory=set)  # stated service: REFRIGERANT | DRAIN | WATER
    service_fit: set[str] = field(default_factory=set)  # services it can carry: stated, or implied by material
    roles: set[str] = field(default_factory=set)  # refrigerant line role: GAS (suction) | LIQUID

    def as_dict(self) -> dict:
        return {
            "sizes_mm": sorted(self.sizes | self.soft_sizes), "dimensions": sorted(self.dims),
            "capacity": self.capacity, "sqmm": sorted(self.sqmm), "core": sorted(self.core),
            "gauge": sorted(self.gauge), "models": sorted(self.models), "brands": sorted(self.brands),
            "materials": sorted(self.materials), "equipment_form": sorted(self.forms),
            "unit_side": sorted(self.sides), "refrigerant": sorted(self.refrigerants),
            "thickness_mm": sorted(self.thickness), "service": sorted(self.services),
        }

    _SETS = ("sizes", "soft_sizes", "sqmm", "core", "gauge", "models", "brands", "materials", "forms", "sides",
             "refrigerants", "inferred", "thickness", "services", "service_fit", "roles")

    def dump(self) -> dict:
        """Lossless JSON form, stored with a knowledge record so it need not be re-derived."""
        out = {k: sorted(getattr(self, k)) for k in self._SETS}
        out["dims"] = sorted(list(d) for d in self.dims)
        out["capacity"] = dict(self.capacity)
        return out

    @classmethod
    def load(cls, d: dict) -> "Attrs":
        a = cls(**{k: set(d.get(k) or []) for k in cls._SETS})
        a.dims = {tuple(x) for x in d.get("dims") or []}
        a.capacity = dict(d.get("capacity") or {})
        return a


def norm_model(m: str) -> str:
    return re.sub(r"[-/\s]", "", m)


def extract_models(text: str) -> set[str]:
    out = set()
    for m in MODEL_RE.findall(text):
        n = norm_model(m)
        if len(n) >= 5 and re.search(r"\d", n) and re.search(r"[A-Z]", n) and not NOT_MODELS.match(n)                 and not WORD_FIGURE_RE.match(n):
            out.add(n)
    return out


def joined_models(text: str) -> dict[str, set[str]]:
    """Models written with spaces or separators: 'FXAQ 32 ARV16' -> {'FXAQ32ARV16': {'ARV16', ...}}.

    These are only candidates; the caller keeps one only when it exists in the Item Master,
    so ordinary neighbouring words are never mistaken for a model.
    """
    parts = re.findall(r"[A-Z0-9]+", canon(text))
    out: dict[str, set[str]] = {}
    for n in (2, 3):
        for i in range(len(parts) - n + 1):
            group = parts[i:i + n]
            joined = "".join(group)
            if len(joined) >= 6 and re.search(r"[A-Z]", joined) and re.search(r"\d", joined) \
                    and joined[0].isalpha() and not NOT_MODELS.match(joined) and not WORD_FIGURE_RE.match(joined):
                out.setdefault(joined, set()).update(g for g in group)
    return out


HEIGHT_RE = re.compile(r"\b(?:HEIGHT|HT)\b\.?\s*(?:OF\s+)?\d+(?:\.\d+)?\s*MM\b")
VAV_RE = re.compile(r"\bVAV\b|\bVARIABLE AIR VOLUME\b")
AIRFLOW_RANGE_RE = re.compile(r"(?<![\d.X])(\d{2,4})\s*-\s*(\d{3,5})(?![\d.]|\s*MM\b)")


def extract_attrs(text: str) -> Attrs:
    t = canon(text)
    a = Attrs()
    # Thickness first, and blanked out, so "13 MM THICK" is never read as a 13 mm diameter and
    # "15.88 MM X 0.81 MM THICK" is a 15.88 mm pipe, not a 15.88 x 0.81 dimension.
    t_dims = t
    for rx in THICK_RES:
        for m in rx.finditer(t_dims):
            a.thickness.add(float(m.group(1)))
            t_dims = t_dims[:m.start()] + " " * (m.end() - m.start()) + t_dims[m.end():]
    t_dims = re.sub(r"\s[X*]\s*$|\s[X*](?=\s{3,})", " ", t_dims)
    # "Minimum VAV height 150mm": a height, never a diameter.
    t_dims = HEIGHT_RE.sub(lambda m: " " * len(m.group(0)), t_dims)
    dims_spans = []
    for m in DIM_RE.finditer(t_dims):
        vals = tuple(sorted(float(x) for x in m.groups() if x))
        a.dims.add(vals)
        dims_spans.append(m.span())
    masked = t_dims
    for s, e in reversed(dims_spans):
        masked = masked[:s] + " " * (e - s) + masked[e:]
    masked_nosq = SQMM_RE.sub(" ", masked)
    a.sizes.update(float(x) for x in SIZE_RE.findall(masked_nosq))
    a.sizes.update(float(x or y) for x, y in DN_RE.findall(masked))
    a.sizes.update(float(x) for x in PHI_RE.findall(t))
    a.sizes.update(_inch(x) for x in INCH_RE.findall(masked))
    a.sizes.update(_inch(x) for x in INCH_QUOTE_RE.findall(masked))
    # "INSULATED FLEXIBLE DUCT 100 MM": insulated is describing the duct, so 100 mm is the duct's size.
    insulated_duct = bool(re.search(r"\bINSULATED\b", (text or "").upper()) and re.search(r"\bDUCT", t)
                          and not re.search(r"\bINSULATION\b", re.sub(r"\bINSULATED\b", " ", (text or "").upper())))
    if re.search(r"\bINSULATION\b", t) and a.sizes and not insulated_duct:
        # An insulation item's own figure is its thickness ("INSULATION 13 MM", "THERMAL INSULATION
        # 9 MM - 350 MM DIA"); only a figure labelled as the pipe's diameter stays a size.
        dia = {float(x or y) for x, y in DIA_RE.findall(masked_nosq)}
        if dia or not PIPING_RE.search(t):
            a.thickness |= {s for s in a.sizes if s not in dia}
            a.sizes &= dia
    for key, rx in UNIT_RES.items():
        m = rx.search(t)
        if m:
            a.capacity[key] = _num(m.group(1))
    if "cfm" not in a.capacity:
        for rx, factor in AIRFLOW_RES:
            m = rx.search(t)
            if m:
                a.capacity["cfm"] = round(_num(m.group(1)) * factor)
                break
    if "tr" not in a.capacity:
        m = TR_LABEL_RE.search(t)
        if m is None and UNIT_WORDS_RE.search(t):
            m = SHORT_TR_RE.search(masked)
        if m:
            a.capacity["tr"] = _num(m.group(1))
    a.sqmm.update(float(x) for x in SQMM_RE.findall(t))
    a.core.update(float(x) for x in CORE_RE.findall(t))
    a.gauge.update(int(x) for x in GAUGE_RE.findall(t) if 10 <= int(x) <= 30)
    a.models = extract_models(t)
    if VAV_RE.search(t):
        # VAV boxes are sold by their airflow range: "VAV 70-360", "OVAL VAV BOX 290 - 1450".
        a.models |= {f"{int(x)}-{int(y)}" for x, y in AIRFLOW_RANGE_RE.findall(t) if int(x) < int(y)}
    a.brands = {b for b in BRANDS if re.search(rf"\b{b}\b", t)}
    if re.search(r"\bBLUE STAR\b", t):
        a.brands.add("BLUESTAR")
    # A two-letter code inside a model number is not a material: "MS-GK18VA" is a Mitsubishi model,
    # not mild steel.
    a.materials = {m for m in MATERIALS
                   if re.search(rf"\b{m}\b" if len(m) > 2 else rf"(?<![-/])\b{m}\b(?![-/][A-Z])", t)}
    a.forms = equipment_forms(t)
    a.sides = unit_sides(t)
    if a.forms and not a.sides and not re.search(r"\bFOR\b", t):
        a.sides = {"IDU"}  # cassette, hi-wall, ductable, tower and ceiling suspended units are indoor units
    a.refrigerants = set(re.findall(r"\b(R410A|R32|R22|R407C)\b", t))
    a.services = {name for name, rx in SERVICE_RES if rx.search(t)}
    a.roles = {name for name, rx in ROLE_RES if rx.search(t)}
    a.service_fit = set(a.services)
    if not a.service_fit and PIPING_RE.search(t) and not NOT_PIPING_RE.search(t):
        for mat in a.materials:
            a.service_fit |= MATERIAL_SERVICES.get(mat, set())
    if a.sqmm and not a.core:  # "2 C + 1 SQ.MM" is a two-core cable
        a.core.update(float(x) for x in re.findall(r"(?<![\d.])(\d+)\s*C\b", t))
    if not a.sizes and not a.capacity and not a.dims and not a.gauge:
        m = TRAILING_NUM_RE.search(t)
        if m:
            a.soft_sizes.add(float(m.group(1)))
    # "FILTER FOR DUCTABLE FXMQ50PBV36" is an accessory of that unit, not the unit: its model
    # says nothing about the record's own capacity or type.
    accessory = re.search(r"\bFOR\b", t)
    if not accessory or not any(re.search(rf"\bFOR\b.*{re.escape(m)}", t) for m in a.models):
        infer_from_models(a)
    return a


def model_base(model: str) -> str:
    """The model without its series/voltage suffix: FXFSQ50ARV16 -> FXFSQ50, RXQ12ARY6 -> RXQ12."""
    m = re.match(r"^[A-Z]+\d+", model)
    return m.group(0) if m and len(m.group(0)) >= 5 else ""


def is_deprecated(brief: str) -> bool:
    """The master marks retired items with an NA / N/A prefix."""
    return bool(DEPRECATED_RE.match(brief or ""))


def looks_like_installation(brief: str) -> bool:
    return bool(INSTALL_RE.search(brief or ""))
