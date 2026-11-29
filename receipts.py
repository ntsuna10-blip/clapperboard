from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


from typing import TYPE_CHECKING

from content_index import backfill_content, create_content_index, record_content, search_shots, similar_references

if TYPE_CHECKING:
    from reference_image import ReferenceImage

DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"


class Receipts:
    @classmethod
    def open(cls, data_dir: Path) -> "Receipts":
        data_dir.mkdir(parents=True, exist_ok=True)
        return cls(data_dir / "receipts.sqlite3")

    def __init__(self, path: Path):
        self.data_dir = path.absolute().parent
        self.db_uri = path.absolute().as_uri()
        with closing(sqlite3.connect(path)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS shot_receipts (
                    operation_id TEXT PRIMARY KEY NOT NULL,
                    receipt_json TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS shot_references (
                    operation_id TEXT PRIMARY KEY NOT NULL REFERENCES shot_receipts(operation_id),
                    media_type TEXT NOT NULL,
                    content BLOB NOT NULL
                )
            """)

            create_content_index(db)
            backfill_content(db)

    def prepare(
        self, operation_id: str, snapshot: dict, reference: "ReferenceImage | None" = None,
    ) -> dict:
        if reference is not None:
            snapshot = {**snapshot, "reference_image": reference.metadata()}
        receipt = {
            "schema_version": 3 if "style" in snapshot else 2 if "prompt" in snapshot or reference is not None else 1,
            "operation_id": operation_id,
            "status": "BLOCKED",
            "reason_code": "WORKFLOW_UNCONFIGURED",
            "message": "已保存單鏡快照。請先設定並核准 ComfyUI 工作流及模型。",
            "snapshot": snapshot,
            "workflow": None,
            "provider_job_id": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        # Insert and read back the winning receipt within the same transaction.
        with closing(sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            inserted = db.execute("""
                INSERT INTO shot_receipts (operation_id, receipt_json)
                VALUES (?, ?)
                ON CONFLICT (operation_id) DO NOTHING
            """, (operation_id, json.dumps(receipt, ensure_ascii=False)))
            if inserted.rowcount == 1 and reference is not None:
                db.execute("""
                    INSERT INTO shot_references (operation_id, media_type, content)
                    VALUES (?, ?, ?)
                """, (operation_id, reference.media_type, reference.content))
            if inserted.rowcount == 1:
                record_content(db, operation_id, snapshot, reference.perceptual_hash if reference else None)
            original = self._find(db, operation_id)

        if original["snapshot"] != snapshot:
            return {
                "operation_id": operation_id,
                "status": "CONFLICT",
                "message": "此 ID 的原始快照與本次內容不同。請查詢原收據。",
            }
        return original

    def get(self, operation_id: str) -> dict:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            receipt = self._find(db, operation_id)
        if receipt is None:
            return {
                "operation_id": operation_id,
                "status": "UNKNOWN",
                "message": "目前未查到原收據。請核對資料位置與原操作 ID。",
            }
        return receipt

    def search(self, terms: str) -> list[str]:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            return search_shots(db, terms)

    def find_similar(self, operation_id: str) -> list[dict]:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            return similar_references(db, operation_id)


    def get_reference(self, operation_id: str) -> tuple[str, bytes] | None:
        with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
            return db.execute(
                "SELECT media_type, content FROM shot_references WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()


    @staticmethod
    def _find(db: sqlite3.Connection, operation_id: str) -> dict | None:
        row = db.execute(
            "SELECT receipt_json FROM shot_receipts WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        return json.loads(row[0]) if row else None
