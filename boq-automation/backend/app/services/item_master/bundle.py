"""The Item Master is two company workbooks used together: Components (CO- codes) and Installation
(IN- codes). Both are kept permanently in one folder inside the storage directory, so nobody has to
attach them to each BOQ; every BOQ is mapped against the two combined.

The combined records are written to one workbook and become the current Item Master like any other
upload (the rest of the application sees a single Item Master). Replacing either file replaces only
that half; the other is kept. See sync().
"""
import hashlib
import logging
import re
import threading
import uuid
from pathlib import Path

import openpyxl

from app.core.config import get_settings
from app.core.cost_sheets import REGISTRY, type_for
from app.services.excel_processor.workbook import WorkbookError, open_values

log = logging.getLogger(__name__)

KINDS = ("components", "installation")
LABEL = {"components": "Components", "installation": "Installation"}
PREFIX = {"components": "CO-", "installation": "IN-"}
# Bump when the merge rules change, so the combined workbook is rebuilt from the same two files.
MERGE_VERSION = "2"
# Installation exports spell some headers differently from the Components export.
ALIASES = {"Quantity UOM": "QuantityUom", "UOM Category": "UomCategory", "Static Pressure": "Statis Pressure"}
COMBINED_NAME = "Item Master (Components + Installation).xlsx"
_lock = threading.Lock()


def sources_dir() -> Path:
    d = get_settings().storage_dir / "item_master_sources"
    d.mkdir(parents=True, exist_ok=True)
    return d


def source_path(kind: str) -> Path:
    return sources_dir() / f"{kind}.xlsx"


def _name_path(kind: str) -> Path:
    return sources_dir() / f"{kind}.name"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_kind(path: Path) -> str | None:
    """"components" or "installation" from the Item Nos the file holds (CO- / IN-); None when mixed or unknown."""
    wb = open_values(path)
    try:
        rows = wb.worksheets[0].iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(rows, [])]
        if "Item No" not in header:
            return None
        i = header.index("Item No")
        seen = {"CO": 0, "IN": 0}
        for n, r in enumerate(rows):
            code = str(r[i] or "").strip().upper()[:2] if i < len(r) else ""
            if code in seen:
                seen[code] += 1
            if n >= 400:
                break
    finally:
        wb.close()
    if seen["IN"] and not seen["CO"]:
        return "installation"
    if seen["CO"] and not seen["IN"]:
        return "components"
    return None


def save_source(kind: str, content: bytes, filename: str) -> Path:
    path = source_path(kind)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)
    _name_path(kind).write_text(Path(filename).name, encoding="utf-8")
    return path


def sources() -> dict:
    """What is stored: per kind, whether a file is attached and which."""
    out = {}
    for k in KINDS:
        p = source_path(k)
        if p.exists():
            n = _name_path(k)
            out[k] = {"kind": k, "label": LABEL[k], "present": True, "size_bytes": p.stat().st_size,
                      "filename": n.read_text(encoding="utf-8") if n.exists() else p.name,
                      "modified": p.stat().st_mtime}
        else:
            out[k] = {"kind": k, "label": LABEL[k], "present": False}
    return out


def digest() -> str | None:
    """Identity of the combination (both files and the merge rules); None when nothing is attached."""
    present = [k for k in KINDS if source_path(k).exists()]
    if not present:
        return None
    parts = [MERGE_VERSION] + [f"{k}:{sha256_file(source_path(k))}" for k in present]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _read(path: Path) -> tuple[list[str], list[list]]:
    wb = open_values(path)
    try:
        rows = wb.worksheets[0].iter_rows(values_only=True)
        header = [str(c).strip() if c is not None else "" for c in next(rows)]
        header = [ALIASES.get(h, h) for h in header]
        return header, [list(r) for r in rows if r and any(v not in (None, "") for v in r)]
    finally:
        wb.close()


def installation_type(item_no: str, cost_sheet_type: str) -> str | None:
    """An IN- record is installation work. Some are filed under a supply type ("INSTALLATION OF GI
    PIPE" as Lowside Supply): they are filed under the same group's installation type."""
    t = REGISTRY.get(cost_sheet_type)
    if item_no.upper().startswith("IN-") and t is not None and t.activity == "supply":
        return type_for(t.group, "installation")
    return None


def merge(target: Path) -> dict:
    """Write the combined workbook; returns counts for the log and the upload record."""
    header: list[str] = []
    data: list[tuple[str, list[str], list[list]]] = []
    for k in KINDS:
        p = source_path(k)
        if not p.exists():
            continue
        h, rows = _read(p)
        if "Item No" not in h:
            raise WorkbookError(f"{LABEL[k]} Item Master: the 'Item No' column is missing")
        data.append((k, h, rows))
        header += [c for c in h if c and c not in header]
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Item Master")
    ws.append(header)
    counts = {"records": 0, "refiled": 0, "duplicates": 0}
    seen: set[str] = set()
    for k, h, rows in data:
        col = {c: i for i, c in enumerate(h) if c}
        no_i, type_i = col["Item No"], col.get("Cost Sheet Type")
        for r in rows:
            r = list(r) + [None] * (len(h) - len(r))
            item_no = str(r[no_i] or "").strip()
            if not item_no:
                continue
            if item_no in seen:  # the same code in both files: the first (Components) one stands
                counts["duplicates"] += 1
                continue
            seen.add(item_no)
            if type_i is not None:
                moved = installation_type(item_no, str(r[type_i] or "").strip())
                if moved:
                    r[type_i] = moved
                    counts["refiled"] += 1
            counts["records"] += 1
            row = [r[col[c]] if c in col else None for c in header]
            if "Sr No" in col:
                row[header.index("Sr No")] = counts["records"]
            ws.append(row)
    wb.save(target)
    return counts


def prepare():
    """The upload record for the current combination of the attached files: (row, is_new), or
    (None, False) when nothing is attached. A combination already stored becomes current again;
    a new one is written out and still has to be read (jobs.ingest_item_master)."""
    from app.database.session import SessionLocal
    from app.models.tables import ItemMasterUpload
    from app.services.item_master import store

    with _lock:
        d = digest()
        if d is None:
            return None, False
        with SessionLocal() as db:
            same = store.find_same(db, d)
            if same is not None:
                if same.status == "ready":
                    store.make_current(db, same)
                    db.commit()
                return same, False
            folder = get_settings().storage_dir / "uploads" / "item_master" / uuid.uuid4().hex
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / COMBINED_NAME
            counts = merge(path)
            log.info("Item Master combined: %s", counts)
            row = ItemMasterUpload(filename=COMBINED_NAME, stored_path=str(path), size_bytes=path.stat().st_size,
                                   sha256=d, quality={"combined": counts})
            db.add(row)
            db.commit()
            return row, True


def sync() -> int | None:
    """Make the Item Master in use the combination of the attached files; the id, or None."""
    from app.services import jobs

    row, new = prepare()
    if row is None:
        return None
    if new:
        jobs.ingest_item_master(row.id)
    return row.id


def sync_in_background() -> None:
    def run():
        try:
            sync()
        except Exception:
            log.exception("Combining the Item Master files failed")
    threading.Thread(target=run, name="item-master-sync", daemon=True).start()


def current_is_combined(db) -> bool:
    from app.services.item_master import store
    cur = store.current(db)
    d = digest()
    return bool(cur and d and cur.sha256 == d)
