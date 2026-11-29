"""首次啟動與離線教學的狀態、推薦薄呼叫及進度（W10＋W11）。

只保存三類狀態：歡迎與使用方式選擇、教學深度與步數、功能提示略過清單。
狀態寫在既有 receipts SQLite 的新表 onboarding_state_v1（不新增 DB 檔），
也不改 provider_settings_v1 的欄位與 revision CAS 語意。
推薦與下載一律薄呼叫 W12 擁有的 production/capability_catalog.py 與
production/adaptive_deploy.py；缺少時回報 engine unavailable，不自行下載、
也不模仿推薦結果。顯示文字集中在 web/tutorial/strings.zh-Hant-TW.json，
本模組只回 key 與資料。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sqlite3
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, ConfigDict, Field

MODES = ("local", "cloud", "hybrid")
QUALITY_NEEDS = ("draft", "standard", "high")
DEPTHS = ("quick", "standard", "advanced")
GUIDANCE_HINTS = ("shot_form", "services", "workflow", "episode", "queue")
STATE_SCHEMA = "ls5-onboarding-state-v1"
PAYLOAD_SCHEMA = "ls5-onboarding-v1"
RECOMMENDATION_SCHEMA = "ls5-onboarding-recommendation-v1"
STATE_TABLE = "onboarding_state_v1"
STATE_PATH = "/api/onboarding"
RECOMMENDATION_PATH = "/api/onboarding/recommendation"
CONFIRM_PATH = "/api/onboarding/confirm"
PROGRESS_PATH = "/api/onboarding/progress"
WEB_ROOT = Path(__file__).resolve().parent / "web"
#: Ten fixed UI locales (see web/locales/GLOSSARY.md); the tutorial strings use the
#: same set so a first run never falls back to Chinese outside zh-Hant-TW.
STRING_LOCALES = ("zh-Hant-TW", "en", "zh-Hans", "pt-BR", "ja", "id", "de", "ru", "fr", "ko")
STATIC = {
    "/onboarding.js": ("onboarding.js", "text/javascript; charset=utf-8"),
    "/onboarding.css": ("onboarding.css", "text/css; charset=utf-8"),
    "/tutorial/tutorials.json": ("tutorial/tutorials.json", "application/json; charset=utf-8"),
    **{
        f"/tutorial/tutorials.{code}.json": (f"tutorial/tutorials.{code}.json",
                                             "application/json; charset=utf-8")
        for code in STRING_LOCALES
    },
    **{
        f"/tutorial/strings.{code}.json": (f"tutorial/strings.{code}.json",
                                           "application/json; charset=utf-8")
        for code in STRING_LOCALES
    },
}
DEFAULT_STATE: dict[str, Any] = {
    "schema": STATE_SCHEMA,
    "welcome": "new",
    "choice": None,
    "mode": None,
    "quality_need": "standard",
    "confirmed_at": None,
    "tutorial": {"depth": None, "step": 0, "completed": {}, "skipped": False, "last_open": None},
    "guidance": {"dismissed": [], "reset_count": 0},
}


class OnboardingConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["local", "cloud", "hybrid"]
    quality_need: Literal["draft", "standard", "high"] = "standard"
    choice: Literal["tutorial", "skip"]
    download_requested: bool = False
    plan_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class OnboardingProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["welcome_started", "welcome_dismissed", "tutorial_open", "tutorial_step",
                    "tutorial_complete", "tutorial_skip", "guidance_dismiss", "guidance_reset"]
    depth: Literal["quick", "standard", "advanced"] | None = None
    step: Annotated[int, Field(ge=0, le=999)] | None = None
    hint: Annotated[str, Field(min_length=1, max_length=40)] | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db_path(db_uri: str, data_dir: Path) -> Path:
    parsed = urlparse(db_uri)
    if parsed.scheme == "file" and parsed.path:
        return Path(unquote(parsed.path.lstrip("/")))
    return Path(data_dir) / "receipts.sqlite3"


def default_engine():
    """W12 的推薦與下載引擎；尚未整合時回 None（降級必須明示，不可假裝成功）。"""
    try:
        from production import adaptive_deploy
    except Exception:  # noqa: BLE001 - 缺少候選模組是預期狀態
        return None
    return adaptive_deploy


def default_catalog():
    try:
        from production import capability_catalog
    except Exception:  # noqa: BLE001
        return None
    return capability_catalog


def probe_hardware(data_dir: Path) -> dict[str, Any]:
    """輕量硬體偵測：沿用 W12 的單一 probe（不連外、不啟動模型），不另建第二份讀取器。"""
    try:
        from production import adaptive_deploy
    except Exception:  # noqa: BLE001 - 缺少候選模組是預期狀態
        return {"available": False, "os": platform.system(), "errors": ["resources_unavailable"]}
    try:
        snapshot = adaptive_deploy.probe_hardware(disk_root=Path(data_dir))
    except Exception as error:  # noqa: BLE001
        return {"available": False, "os": platform.system(), "errors": [type(error).__name__]}
    return {
        "available": True,
        "os": platform.system(),
        "ram_gib": snapshot.get("ram_gib"),
        "disk_free_gib": snapshot.get("disk_free_gib"),
        "gpu": snapshot.get("gpu_name"),
        "vram_gib": snapshot.get("vram_gib"),
    }


def catalog_summary(catalog) -> dict[str, Any]:
    """共用能力清冊的極簡摘要；只讀，不重複建另一份清冊。"""
    if catalog is None:
        return {"available": False}
    try:
        entries = catalog.catalog()
    except Exception as error:  # noqa: BLE001
        return {"available": False, "errors": [type(error).__name__]}
    if not isinstance(entries, list):
        return {"available": False}
    statuses = [str(entry.get("status")) for entry in entries if isinstance(entry, dict)]
    return {
        "available": True,
        "total": len(statuses),
        "formal": statuses.count("formal"),
        "optional": statuses.count("optional"),
    }


class Onboarding:
    def __init__(self, db_uri: str, data_dir: Path, *, engine_loader=default_engine,
                 catalog_loader=default_catalog, hardware_probe=probe_hardware):
        self.db_uri = db_uri
        self.data_dir = Path(data_dir)
        self.db_path = _db_path(db_uri, self.data_dir)
        self._engine_loader = engine_loader
        self._catalog_loader = catalog_loader
        self._hardware_probe = hardware_probe
        with closing(self._connect()) as db, db:
            db.execute(f"""
                CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    revision INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute(f"INSERT OR IGNORE INTO {STATE_TABLE} VALUES (1, 0, ?, ?)",
                       (json.dumps(DEFAULT_STATE, ensure_ascii=False, sort_keys=True), _now()))

    def _connect(self):
        return sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)

    def _readonly(self, sql: str, params: tuple = ()) -> list[tuple]:
        try:
            with closing(sqlite3.connect(f"{self.db_uri}?mode=ro", uri=True)) as db:
                return db.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

    def get(self) -> dict[str, Any]:
        try:
            with closing(self._connect()) as db, db:
                row = db.execute(f"SELECT revision, payload FROM {STATE_TABLE} WHERE id = 1").fetchone()
        except sqlite3.Error:
            return dict(DEFAULT_STATE)
        if row is None:
            return dict(DEFAULT_STATE)
        try:
            stored = json.loads(row[1]) if row[1] else None
        except (TypeError, ValueError):
            stored = None
        state = {**DEFAULT_STATE, **(stored if isinstance(stored, dict) else {})}
        state["tutorial"] = {**DEFAULT_STATE["tutorial"], **(state.get("tutorial") or {})}
        state["guidance"] = {**DEFAULT_STATE["guidance"], **(state.get("guidance") or {})}
        state["revision"] = row[0]
        return state

    def _write(self, state: dict[str, Any]) -> dict[str, Any]:
        clean = {key: state[key] for key in DEFAULT_STATE}
        with closing(self._connect()) as db, db:
            db.execute(f"UPDATE {STATE_TABLE} SET revision = revision + 1, payload = ?, updated_at = ? WHERE id = 1",
                       (json.dumps(clean, ensure_ascii=False, sort_keys=True), _now()))
        return self.get()

    def progress(self) -> dict[str, Any]:
        """以既有資料推得進度；只讀既有資料表，缺表視為 0。"""
        def count(table: str) -> int:
            rows = self._readonly(f"SELECT COUNT(*) FROM {table}")
            return int(rows[0][0]) if rows else 0

        providers = self._readonly(
            "SELECT provider FROM provider_preferences_v1 WHERE enabled = 1 AND protected_key IS NOT NULL")
        return {
            "shot_count": count("shot_receipts"),
            "workflow_count": count("workflow_templates_v1"),
            "queue_count": count("production_queue_v1"),
            "providers_configured": sorted({str(row[0]) for row in providers}),
        }

    @staticmethod
    def suggestion(state: dict[str, Any], progress: dict[str, Any]) -> dict[str, Any]:
        if state["welcome"] == "new":
            row = {"depth": "quick", "reason_key": "onboarding.suggest.start", "action": "welcome"}
        elif state["confirmed_at"] is None:
            row = {"depth": "quick", "reason_key": "onboarding.suggest.confirm", "action": "confirm"}
        elif progress["shot_count"] == 0:
            row = {"depth": "quick", "reason_key": "onboarding.suggest.first_shot", "action": "tutorial"}
        elif progress["workflow_count"] == 0:
            row = {"depth": "standard", "reason_key": "onboarding.suggest.workflow", "action": "tutorial"}
        elif progress["shot_count"] >= 3 or progress["queue_count"] >= 1:
            row = {"depth": "advanced", "reason_key": "onboarding.suggest.advanced", "action": "tutorial"}
        else:
            row = {"depth": "standard", "reason_key": "onboarding.suggest.default", "action": "tutorial"}
        row["hints"] = Onboarding._hints(progress)
        return row

    @staticmethod
    def _hints(progress: dict[str, Any]) -> list[str]:
        hints = []
        if progress["shot_count"] == 0:
            hints.append("shot_form")
        if not progress["providers_configured"]:
            hints.append("services")
        if progress["workflow_count"] == 0:
            hints.append("workflow")
        hints.append("episode")
        if progress["queue_count"]:
            hints.append("queue")
        return hints[:3]

    def payload(self) -> dict[str, Any]:
        state = self.get()
        progress = self.progress()
        return {
            "schema": PAYLOAD_SCHEMA,
            "state": state,
            "first_run": state["welcome"] == "new",
            "progress": progress,
            "suggestion": self.suggestion(state, progress),
            "depths": list(DEPTHS),
        }

    def recommendation(self, mode: str, quality_need: str = "standard") -> dict[str, Any]:
        if mode not in MODES:
            raise ValueError("unknown mode")
        if quality_need not in QUALITY_NEEDS:
            raise ValueError("unknown quality_need")
        engine = self._engine_loader()
        if engine is not None and hasattr(engine, "recommend_payload"):
            try:
                plan = engine.recommend_payload(mode, quality_need=quality_need, db_path=self.db_path)
            except Exception as error:  # noqa: BLE001 - 引擎失敗一律降級，不重試
                return self._fallback(mode, quality_need, f"recommend_failed:{type(error).__name__}")
            if isinstance(plan, dict):
                downloads = [item for item in plan.get("downloads_required") or [] if isinstance(item, dict)]
                return {
                    "schema": RECOMMENDATION_SCHEMA,
                    "engine": "adaptive_deploy",
                    "mode": mode,
                    "quality_need": quality_need,
                    "plan": plan,
                    "catalog_summary": catalog_summary(self._catalog_loader()),
                    "downloads_required": downloads,
                    "download_total_gib": plan.get("download_total_gib", 0),
                    "downloads_started": False,
                    "requires_confirmation": True,
                    "notice_keys": ["onboarding.notice.no_download_before_confirm"],
                }
        return self._fallback(mode, quality_need, "engine_missing")

    def _fallback(self, mode: str, quality_need: str, reason: str) -> dict[str, Any]:
        """W12 尚未整合時的降級：只回硬體事實與模式說明，不下載、不模仿推薦。"""
        return {
            "schema": RECOMMENDATION_SCHEMA,
            "engine": "unavailable",
            "engine_reason": reason,
            "mode": mode,
            "quality_need": quality_need,
            "plan": None,
            "catalog_summary": catalog_summary(self._catalog_loader()),
            "hardware": self._hardware_probe(self.data_dir),
            "downloads_required": [],
            "download_total_gib": 0,
            "downloads_started": False,
            "requires_confirmation": True,
            "notice_keys": ["onboarding.notice.engine_unavailable", "onboarding.notice.no_download_before_confirm"],
        }

    def _apply_mode(self, mode: str, quality_need: str) -> dict[str, Any]:
        engine = self._engine_loader()
        if engine is None or not hasattr(engine, "action_payload"):
            return {"engine": "unavailable", "status": "unavailable", "reason_code": "DOWNLOAD_ENGINE_MISSING"}
        try:
            result = engine.action_payload(self.data_dir, {"action": "apply", "mode": mode, "quality_need": quality_need})
        except Exception as error:  # noqa: BLE001
            return {"engine": "adaptive_deploy", "status": "failed", "reason_code": type(error).__name__}
        return {"engine": "adaptive_deploy", "status": "applied",
                "state": result.get("state") if isinstance(result, dict) else None}

    def _request_downloads(self, mode: str, quality_need: str) -> dict[str, Any]:
        """下載只在確認後、且清單自帶來源與檔名時才交給 W12 執行。"""
        engine = self._engine_loader()
        if engine is None or not hasattr(engine, "action_payload"):
            return {"engine": "unavailable", "status": "unavailable",
                    "reason_code": "DOWNLOAD_ENGINE_MISSING", "items": [],
                    "notice_keys": ["onboarding.notice.download_engine_missing"]}
        items = [item for item in self.recommendation(mode, quality_need).get("downloads_required") or []
                 if isinstance(item, dict)]
        if not items:
            return {"engine": "adaptive_deploy", "status": "nothing_required", "items": [], "notice_keys": []}
        prepared = [item for item in items if item.get("url") and item.get("dest_relpath")]
        if not prepared:
            return {"engine": "adaptive_deploy", "status": "source_required", "items": items,
                    "notice_keys": ["onboarding.notice.download_source_required"]}
        try:
            engine.action_payload(self.data_dir, {"action": "consent", "items": prepared,
                                                  "mode": mode, "quality_need": quality_need})
            started = engine.action_payload(self.data_dir, {
                "action": "download", "capability_ids": [item["capability_id"] for item in prepared]})
        except Exception as error:  # noqa: BLE001
            return {"engine": "adaptive_deploy", "status": "refused",
                    "reason_code": type(error).__name__, "items": items,
                    "notice_keys": ["onboarding.notice.download_refused"]}
        return {"engine": "adaptive_deploy", "status": "started",
                "items": started.get("items", []) if isinstance(started, dict) else [],
                "notice_keys": ["onboarding.notice.download_started"]}

    def confirm(self, request: OnboardingConfirm) -> dict[str, Any]:
        state = self.get()
        state.update({
            "welcome": "done",
            "choice": request.choice,
            "mode": request.mode,
            "quality_need": request.quality_need,
            "confirmed_at": _now(),
        })
        if request.choice == "skip":
            state["tutorial"]["skipped"] = True
        saved = self._write(state)
        return {
            "schema": PAYLOAD_SCHEMA,
            "state": saved,
            "next": "tutorial" if request.choice == "tutorial" else "services",
            "apply": self._apply_mode(request.mode, request.quality_need),
            "downloads": (self._request_downloads(request.mode, request.quality_need)
                          if request.download_requested
                          else {"engine": "not_requested", "status": "not_requested", "items": [],
                                "notice_keys": []}),
        }

    def update(self, request: OnboardingProgress) -> dict[str, Any]:
        state = self.get()
        tutorial = state["tutorial"]
        if request.action == "welcome_started":
            state["welcome"] = "started"
        elif request.action == "welcome_dismissed":
            if state["confirmed_at"] is None:
                state["welcome"] = "dismissed"
        elif request.action == "tutorial_open":
            tutorial["last_open"] = _now()
            if request.depth is not None:
                tutorial["depth"] = request.depth
        elif request.action == "tutorial_step":
            if request.depth is None or request.step is None:
                raise ValueError("tutorial_step 需要 depth 與 step")
            tutorial["depth"] = request.depth
            tutorial["step"] = request.step
        elif request.action == "tutorial_complete":
            depth = request.depth or tutorial.get("depth")
            if depth not in DEPTHS:
                raise ValueError("tutorial_complete 需要 depth")
            tutorial["completed"] = {**(tutorial.get("completed") or {}), depth: _now()}
            tutorial["depth"] = depth
            tutorial["skipped"] = False
            state["welcome"] = "done"
        elif request.action == "tutorial_skip":
            tutorial["skipped"] = True
            if state["confirmed_at"] is None:
                state["welcome"] = "dismissed"
        elif request.action == "guidance_dismiss":
            if request.hint not in GUIDANCE_HINTS:
                raise ValueError("unknown guidance hint")
            dismissed = [item for item in state["guidance"].get("dismissed") or [] if item != request.hint]
            state["guidance"]["dismissed"] = [*dismissed, request.hint][-len(GUIDANCE_HINTS):]
        elif request.action == "guidance_reset":
            state["guidance"] = {"dismissed": [], "reset_count": int(state["guidance"].get("reset_count") or 0) + 1}
        return {"schema": PAYLOAD_SCHEMA, "state": self._write(state)}
