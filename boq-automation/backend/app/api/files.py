"""Reading uploaded workbooks safely, and storing a BOQ workbook as an immutable version."""
from pathlib import Path, PureWindowsPath

from fastapi import HTTPException, UploadFile

from app.core.config import get_settings
from app.models.tables import BOQUpload
from app.services import jobs
from app.services.excel_processor.workbook import WorkbookError, inspect_boq


async def read_excel(file: UploadFile, allowed: tuple[str, ...]) -> tuple[bytes, str]:
    # PureWindowsPath strips both / and \ folders, so a name can never carry a backslash into a
    # stored path (StoredPath reads backslashes as folder separators on Linux).
    name = PureWindowsPath(file.filename or "").name
    if not name.lower().endswith(allowed):
        raise HTTPException(400, f"Expected {' or '.join(allowed)}, got '{name}'")
    limit = get_settings().max_upload_mb * 1024 * 1024
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, f"File is larger than {get_settings().max_upload_mb} MB")
    if not content.startswith(b"PK"):
        raise HTTPException(400, "File is not a valid Excel workbook")
    return content, name


def store_boq(db, content: bytes, name: str, user_id: int | None) -> BOQUpload:
    """Store a BOQ workbook in a folder of its own (never overwriting anything) and read its
    worksheets. Not yet attached to a project."""
    path = jobs.store_upload(content, "boq", name)
    try:
        info = inspect_boq(path)
    except WorkbookError as e:
        jobs.delete_upload_folder(path)
        raise HTTPException(422, str(e))
    row = BOQUpload(filename=name, stored_path=str(path), size_bytes=len(content), selected_sheet=info["selected_sheet"],
                    sheets=info["sheets"], has_macros=info["has_macros"], uploaded_by=user_id)
    db.add(row)
    db.flush()
    return row
