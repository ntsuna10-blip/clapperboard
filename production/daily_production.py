"""Durable daily Studio state and receipt reconciliation, without dispatch authority."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from production.retired_film_versions import load_retired_versions


PATH = "/api/daily-production"
TAIPEI = timezone(timedelta(hours=8))
PRODUCTION_HOLD = "目前沒有可追蹤的已放行原操作。"
PUBLICATION_HOLD = "YouTube 發布暫停，須由發布流程獨立放行。"
PAGE_SIZE = 12

# Studio is a reader of the original production receipt. Recording a finalization
# timestamp in its writer's transaction also covers the headless finish owner.
FINALIZATIONS = """CREATE TABLE IF NOT EXISTS daily_finalizations_v1 (
    finish_id TEXT PRIMARY KEY, finished_at TEXT NOT NULL)"""
READY = "READY_FOR_DELIVERY"
PENDING = "PENDING_RECONCILIATION"
RUN_FINISH = "json_extract(r.receipt,'$.finish_operation_id')"
QUEUE_RECEIPTS = f"""LEFT JOIN story_runs_v1 r ON r.operation_id=q.id
    LEFT JOIN story_finishes_v1 f ON f.operation_id={RUN_FINISH}"""
TRACKING_STATUS = f"""CASE
    WHEN f.status='{READY}' THEN '{READY}'
    WHEN f.status='{PENDING}' OR coalesce(r.status,q.status)='{READY}' THEN '{PENDING}'
    ELSE coalesce(r.status,q.status,'UNKNOWN') END"""
SETTLED_TRACKING = (READY, "BLOCKED")
EPISODE = "json_extract(r.receipt,'$.episode_id')"
TITLE = "json_extract(r.request,'$.title')"
FINALIZED = f"""FROM story_runs_v1 r JOIN story_finishes_v1 f ON f.operation_id={RUN_FINISH}
    LEFT JOIN daily_finalizations_v1 d ON d.finish_id=f.operation_id
    WHERE f.status='{READY}' AND {EPISODE} IS NOT NULL"""


class DailyProduction:
    def __init__(self, jobs, gpu_guard, *, monitor_only=False):
        self.jobs = jobs
        self.gpu_guard = gpu_guard
        self.monitor_only = monitor_only
        with closing(jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS daily_production_v1 (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), goal INTEGER NOT NULL,
                start_0800 INTEGER NOT NULL, stop_2200 INTEGER NOT NULL, mode TEXT NOT NULL,
                operation_id TEXT, observed_status TEXT)""")
            db.execute("INSERT OR IGNORE INTO daily_production_v1 VALUES (1,1,0,0,'STOPPED',NULL,NULL)")
            db.execute(FINALIZATIONS)
            for event in ("INSERT", "UPDATE OF status"):
                trigger = "insert" if event == "INSERT" else "update"
                transition = "" if trigger == "insert" else f" AND OLD.status <> '{READY}'"
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS daily_finalized_{trigger}_v1
                    AFTER {event} ON story_finishes_v1 WHEN NEW.status='{READY}'{transition}
                    BEGIN
                        INSERT OR IGNORE INTO daily_finalizations_v1 VALUES
                            (NEW.operation_id,strftime('%Y-%m-%dT%H:%M:%fZ','now'));
                    END""")

    @staticmethod
    def state(db):
        return dict(db.execute("SELECT * FROM daily_production_v1 WHERE singleton=1").fetchone())

    @classmethod
    def trackable_operation(cls, db, state):
        """Return the operation and receipt status to persist on this pass."""
        try:
            retired = load_retired_versions()
        except ValueError:
            return None, None  # Without the formal retirement record nothing is offered for tracking.
        operation = state["operation_id"]
        if operation and not retired.contains(operation):
            observed = cls.original_status(db, operation)
            if observed not in SETTLED_TRACKING:
                return operation, observed
        rows = db.execute(f"""SELECT q.id,q.batch_id,{TRACKING_STATUS} AS observed_status
            FROM story_queue_works_v1 q {QUEUE_RECEIPTS}
            WHERE q.batch_id IS NOT NULL AND q.status IN ('RELEASED','PREPARING_AUDIO','WAITING_FOR_AUDIO','SUBMITTED')
                AND observed_status NOT IN (?,?)
            ORDER BY q.rowid""", SETTLED_TRACKING)
        for work, batch, observed in rows:
            # Permanently retired works and batches are reconciled elsewhere, never tracked here.
            if not retired.contains(work) and not retired.contains(batch):
                return work, observed
        return None, None

    @staticmethod
    def original_status(db, operation):
        row = db.execute(f"""SELECT {TRACKING_STATUS} FROM (SELECT ? AS id) target
            LEFT JOIN story_queue_works_v1 q ON q.id=target.id
            LEFT JOIN story_runs_v1 r ON r.operation_id=target.id
            LEFT JOIN story_finishes_v1 f ON f.operation_id={RUN_FINISH}""", (operation,)).fetchone()
        return row[0]

    @staticmethod
    def set_tracking(db, state, target):
        if ("TRACKING", *target) != (state["mode"], state["operation_id"], state["observed_status"]):
            db.execute("""UPDATE daily_production_v1 SET mode='TRACKING',operation_id=?,observed_status=?
                WHERE singleton=1""", target)

    def run(self, stop):
        while not stop.is_set():
            try:
                self.reconcile()
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
            stop.wait(5)

    def reconcile(self):
        with closing(self.jobs.connect("ro")) as db, db:
            db.execute("BEGIN")
            state = self.state(db)
            if state["mode"] != "TRACKING":
                return
            if self.trackable_operation(db, state) == (state["operation_id"], state["observed_status"]):
                return
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self.state(db)
            if state["mode"] == "TRACKING":
                self.set_tracking(db, state, self.trackable_operation(db, state))

    def act(self, body):
        values = json.loads(body)
        if not isinstance(values, dict):
            raise ValueError("請核對操作格式。")
        action = values.get("action")
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self.state(db)
            if action == "publish":
                return False, {"reason": "PUBLICATION_PAUSED", "message": PUBLICATION_HOLD}
            if action == "emergency":
                return False, {"reason": "OWNER_NOT_VERIFIED", "message": "須由原主機核對程序與租約後才能緊急停止。"}
            if action == "settings":
                goal = values.get("goal")
                start = values.get("start_0800", bool(state["start_0800"]))
                stop = values.get("stop_2200", bool(state["stop_2200"]))
                if type(goal) is not int or not 1 <= goal <= 50:
                    raise ValueError("每日目標限填 1 至 50 的整數。")
                if type(start) is not bool or type(stop) is not bool:
                    raise ValueError("時段欄位須為布林值。")
                db.execute("UPDATE daily_production_v1 SET goal=?,start_0800=?,stop_2200=? WHERE singleton=1",
                           (goal, start, stop))
            elif action == "start":
                target = self.trackable_operation(db, state)
                if target[0] is None:
                    return False, {"reason": "PRODUCTION_PAUSED", "message": PRODUCTION_HOLD}
                self.set_tracking(db, state, target)
            elif action == "pause":
                if state["mode"] == "PAUSED":
                    return True, state
                if state["mode"] != "TRACKING":
                    return False, {"reason": "NOT_TRACKING", "message": "目前沒有正在追蹤的原操作。"}
                observed = self.original_status(db, state["operation_id"]) if state["operation_id"] else None
                db.execute("UPDATE daily_production_v1 SET mode='PAUSED',observed_status=? WHERE singleton=1",
                           (observed,))
            elif action == "stop":
                observed = (self.original_status(db, state["operation_id"])
                            if state["mode"] == "TRACKING" and state["operation_id"] else state["observed_status"])
                db.execute("UPDATE daily_production_v1 SET mode='STOPPED',observed_status=? WHERE singleton=1",
                           (observed,))
            else:
                raise ValueError("找不到此操作。")
            return True, self.state(db)

    def snapshot(self, view, page):
        now = datetime.now(TAIPEI)
        with closing(self.jobs.connect("ro")) as db, db:
            db.execute("BEGIN")
            result = self.state(db)
            if result["mode"] == "TRACKING" and result["operation_id"]:
                result["observed_status"] = self.original_status(db, result["operation_id"])
            result.update(production_hold=PRODUCTION_HOLD, publication_hold=PUBLICATION_HOLD,
                          schedule_active=False, date=now.date().isoformat(), checked_at=now.isoformat(),
                          monitor_only=self.monitor_only)
            if view == "home":
                operation, _ = self.trackable_operation(db, result)
                result["can_track"] = operation is not None
                result["next_operation_available"] = bool(
                    operation and result["operation_id"] and operation != result["operation_id"]
                )
                first = f"SELECT CASE WHEN count(d.finished_at)=count(*) THEN min(d.finished_at) END AS first_at {FINALIZED} GROUP BY {EPISODE}"
                counts = db.execute(f"""SELECT count(CASE WHEN date(first_at,'+8 hours')=? THEN 1 END),
                    count(CASE WHEN first_at IS NULL THEN 1 END) FROM ({first})""", (result["date"],)).fetchone()
                result.update(completed=counts[0], undated=counts[1], queue=dict(db.execute(
                    f"""SELECT {TRACKING_STATUS} AS observed_status,count(*)
                        FROM story_queue_works_v1 q {QUEUE_RECEIPTS} GROUP BY observed_status""")))
            if view == "queue":
                rows = db.execute(f"""SELECT q.id AS operation_id,{TRACKING_STATUS} AS status,q.batch_id,
                    json_extract(q.request,'$.episode_id') AS episode_id
                    FROM story_queue_works_v1 q {QUEUE_RECEIPTS}
                    ORDER BY q.rowid DESC LIMIT ? OFFSET ?""", (PAGE_SIZE + 1, PAGE_SIZE * page)).fetchall()
                result.update(items=[dict(row) for row in rows[:PAGE_SIZE]], more=len(rows) > PAGE_SIZE)
            if view == "library":
                rows = db.execute(f"""SELECT {EPISODE} AS episode_id,{TITLE} AS title,
                    json_extract(f.result,'$.review_operation_id') AS review_id,
                    json_extract(f.result,'$.bundle_sha256') AS bundle,d.finished_at {FINALIZED}
                    ORDER BY d.finished_at DESC,f.operation_id LIMIT ? OFFSET ?""",
                                  (PAGE_SIZE + 1, PAGE_SIZE * page)).fetchall()
                result.update(items=[dict(row) for row in rows[:PAGE_SIZE]], more=len(rows) > PAGE_SIZE)
            if view == "resources":
                active = self.gpu_guard.active()
                result["gpu_reservation"] = (
                    {"operation_id": active["operation_id"], "state": active["state"]} if active else None
                )
            return result
