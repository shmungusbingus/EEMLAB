from pathlib import Path
from sqlite3 import Connection, Cursor, Row, connect

from eemlab.storage.schema import initialize_schema


def stored_id(cursor: Cursor) -> int:
    if cursor.lastrowid is None:
        raise RuntimeError("Запись не получила идентификатор")
    return cursor.lastrowid


def open_database(path: Path) -> Connection:
    db = connect(path)
    db.row_factory = Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        initialize_schema(db)
    except Exception:
        db.close()
        raise
    return db
