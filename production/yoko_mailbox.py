"""Reconcile an explicit launch from a registered local Yoko workspace."""
from hashlib import sha256
from pathlib import Path
from stat import S_ISDIR
import json
import logging
import os
import sqlite3

from production.story_runs import ACTIVE, Profile, StoryRuns, frozen_id
from tempfile import NamedTemporaryFile

from episode_animatic import bounded_read
from episode_library import plain_entry
from production.retired_film_versions import load_retired_versions
from production.story_finish import FinishRequest
from production.yoko_story import ARTIFACT_FILE, PLAN_FILE, PROJECT_FILE, RECIPE_FILE, read_confirmed_story


class YokoMailbox:
    def __init__(self, workspace, finishes):
        self.directory = Path(workspace).absolute() / "ls5"
        self.check_directory()
        raw = bounded_read(self.directory / "finish.json", 24000)
        self.request = FinishRequest.model_validate_json(raw)
        self.operation = str(self.request.operation_id)
        self.plan_digest = sha256(raw).hexdigest()
        self.finishes = finishes
        self.submitted = None

    def check_directory(self):
        if any(plain_entry(path, S_ISDIR) is None for path in (self.directory, *self.directory.parents)):
            raise ValueError("Yoko handoff must use a plain local workspace directory")

    def poll(self):
        self.check_directory()
        if self.submitted is None:
            try:
                intent = json.loads(bounded_read(self.directory / "begin.json", 1024))
            except FileNotFoundError:
                return
            if intent != {"operation_id": self.operation, "plan_sha256": self.plan_digest}:
                return
            if sha256(bounded_read(self.directory / "finish.json", 24000)).hexdigest() != self.plan_digest:
                return
            self.submitted = self.finishes.submit(self.request)
        receipt = self.submitted
        if receipt["status"] != "CONFLICT":
            receipt = self.finishes.get(receipt["operation_id"])
        status = {"requested_operation_id": self.operation, "plan_sha256": self.plan_digest, "receipt": receipt}
        self.publish("status.json", status)

    def publish(self, name, value):
        target = self.directory / name
        raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
        try:
            if bounded_read(target, 64 * 1024) == raw:
                return
        except FileNotFoundError:
            pass
        staged = None
        try:
            with NamedTemporaryFile(dir=self.directory, delete=False) as stream:
                staged = Path(stream.name)
                stream.write(raw)
            self.check_directory()
            os.replace(staged, target)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def run(self, stop, interval=2):
        failed = False
        while not stop.is_set():
            try:
                self.poll()
                failed = False
            except (OSError, ValueError, sqlite3.Error):
                if not failed:
                    logging.getLogger(__name__).warning("Could not reconcile the registered Yoko workspace")
                failed = True
            stop.wait(interval)


class ProductionMailbox(YokoMailbox):
    def __init__(self, workspace, runs: StoryRuns, profile):
        self.workspace = Path(workspace).absolute()
        self.directory = self.workspace / "ls5"
        if plain_entry(self.workspace, S_ISDIR) is None or any(
                plain_entry(parent, S_ISDIR) is None for parent in self.workspace.parents):
            raise ValueError("洋子製片只接受已登記的一般本機分集")
        self.directory.mkdir(exist_ok=True)
        self.check_directory()
        self.runs = runs
        self.profile = Path(profile).absolute()
        self.stamp = None
        self.plan = None

    def refresh(self):
        paths = [self.workspace / name for name in (ARTIFACT_FILE, PROJECT_FILE, PLAN_FILE, RECIPE_FILE)] + [self.profile]
        try:
            stamp = tuple(path.stat().st_mtime_ns for path in paths)
            if stamp == self.stamp and self.plan is not None:
                return
            snapshot = read_confirmed_story(self.workspace)
            raw = bounded_read(self.profile, 24000)
            Profile.model_validate_json(raw)
            prepared = {**snapshot, "workspace": str(self.workspace), "profile_sha256": sha256(raw).hexdigest()}
            operation = frozen_id(prepared)
            self.stamp = stamp
            self.plan = {"operation_id": operation, **prepared}
            self.publish("production.json", {"operation_id": operation})
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            self.plan = None
            self.publish("production.json", {"message": f"請核對已確認劇本、分鏡和素材。{(str(error).partition(chr(10))[0] or type(error).__name__)[:140]}"})

    @staticmethod
    def plan_digest(operation):
        return sha256(json.dumps({"operation_id": operation}).encode("utf-8")).hexdigest()

    def poll(self):
        self.check_directory()
        try:
            intent = json.loads(bounded_read(self.directory / "begin.json", 1024))
            operation = intent["operation_id"]
            expected = self.plan_digest(operation)
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            intent, operation, expected = None, None, None
        receipt = None
        if operation and intent == {"operation_id": operation, "plan_sha256": expected}:
            receipt = self.runs.workspace_receipt(operation, self.workspace)
            if receipt is not None:
                self.publish("status.json", {"requested_operation_id": operation, "plan_sha256": expected, "receipt": receipt})
        if receipt is not None and receipt["status"] in ACTIVE:
            return
        self.refresh()
        if receipt is not None or self.plan is None or self.plan["operation_id"] != operation:
            return
        if intent != {"operation_id": operation, "plan_sha256": expected}:
            return
        try:
            if any(self.plan[key] != value for key, value in read_confirmed_story(self.workspace).items()):
                return
            load_retired_versions().require_project_usable(
                self.plan["project_id"], self.plan["episode_id"], job_id=operation
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            self.plan = None
            self.publish("production.json", {"message": f"請核對原素材。{str(error).partition(chr(10))[0][:150]}"})
            self.publish("status.json", {"requested_operation_id": operation, "plan_sha256": expected,
                                         "receipt": {"operation_id": operation, "status": "BLOCKED",
                                                     "reason": str(error).partition(chr(10))[0][:150]}})
            return
        receipt = self.runs.submit(self.plan, self.profile)
        self.publish("status.json", {"requested_operation_id": operation, "plan_sha256": expected, "receipt": receipt})
