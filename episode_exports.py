"""Read and reconcile receipts from the retired browser-based export path."""
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import sqlite3
from stat import S_ISDIR, S_ISREG

from pydantic import StrictBool

from content_index import digest_json
from episode_animatic import bounded_read
from episode_library import plain_entry
from episode_review import BUNDLE, MANIFEST, SOURCES_NAME, EpisodeReview
from shot import OperationArgs


EXPORT_PATH = "/api/production/first-episode/exports"
VOICE_DIRECTORY = "VOAI-ep01-dialogue-review-v1"
COMFY_ONLY = "COMFY_ONLY"


class ExportRequest(OperationArgs):
    defer_to_daylight: StrictBool = False


@contextmanager
def export_lock(root):
    path = root / ".episode-export.sqlite3"
    if plain_entry(root, S_ISDIR) is None:
        raise ValueError("Invalid export root")
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        if plain_entry(path, S_ISREG) is None:
            raise ValueError("Invalid export lock file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rwc", uri=True, timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                raise
            yield False
        else:
            yield True


class EpisodeExports:
    def __init__(self, receipts):
        self.root = receipts.data_dir
        self.db_uri = receipts.db_uri
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS episode_exports_v1 (
                     operation_id TEXT PRIMARY KEY, status TEXT NOT NULL, snapshot TEXT NOT NULL,
                     created_at TEXT NOT NULL, reason TEXT, finished_at TEXT, manifest_sha256 TEXT
                )
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS episode_exports_single_active_v1 ON episode_exports_v1 ((1))
                WHERE status IN ('QUEUED', 'RUNNING', 'UNKNOWN')
            """)

        # Preserve prior receipts. Queued browser exports must never start after upgrading.
        with closing(self.connect()) as db, db:
            db.execute("""UPDATE episode_exports_v1 SET status='CANCELED', reason=?, finished_at=?
                          WHERE status='QUEUED'""", (COMFY_ONLY, datetime.now(UTC).isoformat()))

    def connect(self):
        db = sqlite3.connect(self.db_uri + "?mode=rw", uri=True)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def public(row):
        result = dict(row)
        result.pop("snapshot")
        return result

    def get(self, operation=None):
        with closing(self.connect()) as db:
            if operation is None:
                row = db.execute("SELECT * FROM episode_exports_v1 ORDER BY rowid DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT * FROM episode_exports_v1 WHERE operation_id=?", (operation,)).fetchone()
        if row is None:
            return {"operation_id": operation, "status": "NOT_FOUND"}
        if row["status"] in {"RUNNING", "UNKNOWN"}:
            with export_lock(self.root) as owner_missing:
                if owner_missing:
                    self.reconcile_finished(row)
                    with closing(self.connect()) as db:
                        row = db.execute("SELECT * FROM episode_exports_v1 WHERE operation_id=?",
                                         (row["operation_id"],)).fetchone()
        return self.public(row)

    def submit(self, operation):
        known = self.get(operation)
        if known["status"] != "NOT_FOUND":
            return known
        return {"operation_id": operation, "status": "BLOCKED", "reason": COMFY_ONLY}

    def finish(self, operation, state, reason=None, digest=None):
        with closing(self.connect()) as db, db:
            db.execute("""
                UPDATE episode_exports_v1 SET status=?, reason=?, finished_at=?, manifest_sha256=?
                WHERE operation_id=? AND (status='RUNNING' OR (?='SUCCEEDED' AND status='UNKNOWN'))
            """, (state, reason, datetime.now(UTC).isoformat(), digest, operation, state))

    def reconcile_finished(self, row):
        try:
            published = EpisodeReview(self.root).verified_manifest()
            inventory_bytes = bounded_read(self.root / BUNDLE / SOURCES_NAME, 64_000)
            if sha256(inventory_bytes).hexdigest() != published["files"][SOURCES_NAME]:
                raise ValueError("Published source inventory changed")
            inventory = json.loads(inventory_bytes)
            snapshot = json.loads(row["snapshot"])
            if (published["export_operation_id"], published["export_snapshot_sha256"],
                inventory["dialogue"]["source_receipt_sha256"],
                inventory["renderer_sources_sha256"]) == (
                row["operation_id"], digest_json(snapshot), snapshot["voice_receipt_sha256"], snapshot["renderers"],
            ):
                raw = bounded_read(self.root / BUNDLE / MANIFEST, 64_000)
                if json.loads(raw) == published:
                    self.finish(row["operation_id"], "SUCCEEDED", digest=sha256(raw).hexdigest())
                    return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        self.finish(row["operation_id"], "UNKNOWN", "EXPORT_UNVERIFIED")
