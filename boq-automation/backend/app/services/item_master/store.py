"""The one Item Master every BOQ is mapped against.

There is a single *current* Item Master. It is uploaded in one place (Settings) and every new run
uses it. A file whose bytes are already stored is never stored or parsed again. When a new
Item Master becomes current, older uploads that no run uses are removed (records, database rows
and stored file); an older upload a run was made with is kept for that run's review and export,
but is never offered again.
"""
import hashlib
import logging
import shutil
from pathlib import Path

from sqlalchemy import delete, func, select, update

from app.models.tables import ItemMasterComponent, ItemMasterUpload, ProcessingHistory

log = logging.getLogger(__name__)


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def current(db) -> ItemMasterUpload | None:
    """The Item Master in use: the one marked current, else the newest ready one."""
    row = db.scalar(select(ItemMasterUpload).where(ItemMasterUpload.is_current.is_(True),
                                                   ItemMasterUpload.status == "ready")
                    .order_by(ItemMasterUpload.id.desc()))
    return row or db.scalar(select(ItemMasterUpload).where(ItemMasterUpload.status == "ready")
                            .order_by(ItemMasterUpload.id.desc()))


def find_same(db, digest: str) -> ItemMasterUpload | None:
    """An upload of exactly these bytes that is ready or still being read."""
    return db.scalar(select(ItemMasterUpload).where(ItemMasterUpload.sha256 == digest,
                                                    ItemMasterUpload.status.in_(("ready", "processing")))
                     .order_by(ItemMasterUpload.id.desc()))


def make_current(db, upload: ItemMasterUpload) -> None:
    db.execute(update(ItemMasterUpload).where(ItemMasterUpload.id != upload.id).values(is_current=False))
    upload.is_current = True


def unused(db, keep_id: int | None) -> list[ItemMasterUpload]:
    """Uploads that are not current and that no run was made with."""
    used = set(db.scalars(select(ProcessingHistory.item_master_upload_id).distinct()))
    rows = db.scalars(select(ItemMasterUpload).where(ItemMasterUpload.status != "processing")).all()
    return [r for r in rows if r.id != keep_id and r.id not in used]


def describe(db, rows: list[ItemMasterUpload]) -> dict:
    ids = [r.id for r in rows]
    records = db.scalar(select(func.count(ItemMasterComponent.id))
                        .where(ItemMasterComponent.upload_id.in_(ids))) if ids else 0
    return {"uploads": [{"id": r.id, "filename": r.filename, "status": r.status,
                         "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows],
            "records": records or 0, "bytes": sum(r.size_bytes or 0 for r in rows)}


def remove(db, rows: list[ItemMasterUpload], storage_dir: Path) -> dict:
    """Delete these uploads: their records, their rows and their stored files (only files inside
    the application's own storage folder)."""
    summary = describe(db, rows)
    storage = storage_dir.resolve()
    folders = []
    for r in rows:
        db.execute(delete(ItemMasterComponent).where(ItemMasterComponent.upload_id == r.id))
        path = Path(r.stored_path).resolve()
        if path.is_relative_to(storage):
            folders.append(path.parent)
        db.delete(r)
    db.commit()
    for folder in folders:  # each upload lives in a folder of its own (jobs.store_upload)
        shutil.rmtree(folder, ignore_errors=True)
    return summary


def backfill(db) -> None:
    """Older databases: fill in each upload's content hash and mark the current one."""
    changed = False
    for r in db.scalars(select(ItemMasterUpload).where(ItemMasterUpload.sha256 == "")).all():
        try:
            r.sha256 = sha256_bytes(Path(r.stored_path).read_bytes())
            changed = True
        except OSError:
            log.warning("Item Master upload %s: stored file %s is missing", r.id, r.stored_path)
    if db.scalar(select(func.count(ItemMasterUpload.id)).where(ItemMasterUpload.is_current.is_(True))) == 0:
        latest = current(db)
        if latest is not None:
            latest.is_current = True
            changed = True
    if changed:
        db.commit()
