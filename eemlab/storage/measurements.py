import json
from collections.abc import Iterable
from sqlite3 import Connection, Row


class MeasurementRepository:
    def __init__(self, db: Connection) -> None:
        self.db = db

    def records(self, *, archived: bool = False) -> list[Row]:
        status = "IS NOT NULL" if archived else "IS NULL"
        return list(
            self.db.execute(
                f"""SELECT measurements.*, samples.code AS sample_code
                FROM measurements LEFT JOIN samples ON samples.id=measurements.sample_id
                WHERE measurements.archived_at {status}
                ORDER BY measurements.archived_at DESC, measurements.filename, measurements.id"""
            )
        )

    def get(self, record_id: int, *, active_only: bool = False) -> Row:
        row = self.db.execute("SELECT * FROM measurements WHERE id=?", (record_id,)).fetchone()
        if row is None:
            raise ValueError(f"Замер {record_id} отсутствует в проекте")
        if active_only and row["archived_at"] is not None:
            raise ValueError(f"Замер № {record_id} находится в архиве. Сначала восстановите его.")
        return row

    def _set_archived(self, identifiers: Iterable[int], *, archived: bool) -> int:
        ids = set(identifiers)
        if not ids:
            return 0
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            selected = [self.get(identifier) for identifier in sorted(ids)]
            changed = [row for row in selected if (row["archived_at"] is not None) != archived]
            if not changed:
                return 0
            if archived:
                for row in changed:
                    dependent = next(
                        (
                            item
                            for item in self.db.execute(
                                "SELECT id, filename FROM measurements WHERE blank_id=? AND archived_at IS NULL ORDER BY id",
                                (row["id"],),
                            )
                            if item["id"] not in ids
                        ),
                        None,
                    )
                    if dependent is not None:
                        raise ValueError(
                            f"Замер № {row['id']} используется как бланк для № {dependent['id']} "
                            f"«{dependent['filename']}». Переназначьте бланк или архивируйте оба замера."
                        )
            else:
                for row in changed:
                    if row["blank_id"] is None or row["blank_id"] in ids:
                        continue
                    blank = self.get(row["blank_id"])
                    if blank["archived_at"] is not None:
                        raise ValueError(f"Сначала восстановите бланк № {blank['id']} «{blank['filename']}».")
            if archived:
                self.db.executemany(
                    "UPDATE sessions SET blank_measurement_id=NULL, instrument_mode_hash=NULL, raman_area=NULL WHERE blank_measurement_id=?",
                    [(row["id"],) for row in changed],
                )
            action = "archive" if archived else "restore"
            self.db.executemany(
                "INSERT INTO measurement_revisions (measurement_id, snapshot) VALUES (?, ?)",
                [
                    (row["id"], json.dumps({"action": action, "measurement": dict(row)}, ensure_ascii=False))
                    for row in changed
                ],
            )
            query = (
                "UPDATE measurements SET archived_at=CURRENT_TIMESTAMP WHERE id=?"
                if archived
                else "UPDATE measurements SET archived_at=NULL WHERE id=?"
            )
            self.db.executemany(query, [(row["id"],) for row in changed])
        return len(changed)

    def archive_measurements(self, identifiers: Iterable[int]) -> int:
        return self._set_archived(identifiers, archived=True)

    def restore_measurements(self, identifiers: Iterable[int]) -> int:
        return self._set_archived(identifiers, archived=False)

    def active_count_for_digest(self, digest: str) -> int:
        return int(
            self.db.execute(
                "SELECT COUNT(*) FROM measurements WHERE digest=? AND archived_at IS NULL",
                (digest,),
            ).fetchone()[0]
        )
