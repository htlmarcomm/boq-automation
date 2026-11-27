"""Copy the live SQLite database into one self-contained file and check the copy.

    python snapshot_db.py <source boq.db> <destination boq.db>

Uses SQLite's own backup, so changes still waiting in boq.db-wal are included and the copy is
page-for-page the same database. Exits non-zero if the copy fails its integrity check.
"""
import sqlite3
import sys
from pathlib import Path

TABLES = ("users", "boq_projects", "boq_uploads", "item_master_components", "historical_boqs",
          "processing_history", "component_mappings")


def main() -> int:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    if not src.is_file():
        print(f"Database not found: {src}")
        return 1
    if dst.exists():
        dst.unlink()
    dst.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    with sqlite3.connect(dst) as d:
        check = d.execute("PRAGMA integrity_check").fetchone()[0]
        print(f"Integrity check: {check}")
        for t in TABLES:
            try:
                print(f"  {t:24} {d.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>8} rows")
            except sqlite3.Error:
                pass
    print(f"Size: {dst.stat().st_size / 1e6:.0f} MB")
    return 0 if check == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
