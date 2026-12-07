"""Local Studio HTTP server, job runner, and verified media streamer."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlencode, urlsplit

from clapperboard import (
    assemble,
    delivery,
    director,
    image_first,
    maintain,
    mesh,
    plan_fit,
    shot_review,
    studio_api,
    work,
)
from clapperboard.produce import ProduceError, produce_work, sha256, write_json
from clapperboard.studio_api import (
    DATA_ERRORS,
    FIRST_FILM_CAPABILITIES,
    IMAGE_TYPES,
    PRODUCTION_TAKE,
    SETUP_CAPABILITIES,
    STUDIO_ART,
    TAKE_NAME_RE,
    WORK_ID_RE,
    cli_production_state,
    image_path,
    is_image,
    production_audio,
    production_state,
    project_path,
    take_path,
    utc_stamp,
)

STUDIO_WEB_DIR = Path(__file__).resolve().parent / "studio_web"
ASSET_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; media-src 'self'; connect-src 'self'; "
    "font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
SPA_WORK_STAGES = ("direct", "review", "render", "assemble", "deliver", "theater", "workflow")
SPA_STATIC_PATHS = {"/", "/works", "/deliveries", "/settings", "/settings/deps", "/settings/maintain"}


def _spa_html(token: str, browser_bound: bool) -> bytes:
    template = (STUDIO_WEB_DIR / "index.html").read_text(encoding="utf-8")
    rendered = (
        template.replace("__STUDIO_TOKEN__", html.escape(token, quote=True))
        .replace("__STUDIO_BROWSER_BOUND__", "1" if browser_bound else "0")
    )
    return rendered.encode("utf-8")


def _asset_file(relative: str) -> tuple[Path, str]:
    rel = PurePosixPath(relative)
    if not relative or rel.is_absolute() or ".." in rel.parts or any(c in relative for c in "\\:\x00"):
        raise ValueError("Invalid asset path")
    assets_root = (STUDIO_WEB_DIR / "assets").resolve()
    path = (assets_root / rel).resolve()
    media_type = ASSET_TYPES.get(path.suffix.lower())
    if not media_type or not path.is_relative_to(assets_root) or not path.is_file():
        raise ValueError("Asset not found")
    return path, media_type


def _write_json_retry(path: Path, obj, *, final_lf: bool = True) -> None:
    for attempt in range(5):
        try:
            write_json(path, obj, final_lf=final_lf)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.015)


class StudioServer(ThreadingHTTPServer):
    def __init__(self, work_id: str | None, port: int):
        if work_id is not None:
            project_path(work.manifest_path(work_id))
            work.manifest(work_id)
        self.work_id = work_id
        self.token = secrets.token_urlsafe(32)
        self.production_lock = threading.RLock()
        self.active_productions: set[str] = set()
        self.jobs: dict[str, dict] = {}
        self.browser_bound = False
        self.browser_tabs: dict[str, float] = {}
        self.browser_until = 0.0
        super().__init__(("127.0.0.1", port), StudioHandler)

    def browser_event(self, action: str, tab: str) -> None:
        if not self.browser_bound:
            return
        with self.production_lock:
            if action == "open":
                self.browser_tabs[tab] = time.monotonic() + 120
            else:
                self.browser_tabs.pop(tab, None)
                self.browser_until = time.monotonic() + 4

    def service_actions(self) -> None:
        if self.browser_bound:
            with self.production_lock:
                now = time.monotonic()
                self.browser_tabs = {tab: until for tab, until in self.browser_tabs.items() if until > now}
                if not self.browser_tabs and now >= self.browser_until:
                    self.browser_bound = False
                    threading.Thread(target=self.shutdown, daemon=True).start()

    def current_job(self, work_id: str) -> dict | None:
        with self.production_lock:
            job = self.jobs.get(work_id)
            return dict(job) if job else None

    def snapshot_jobs(self) -> dict[str, dict]:
        with self.production_lock:
            return {wid: dict(job) for wid, job in self.jobs.items()}

    def start_production(self, work_id: str, job: dict) -> dict:
        with self.production_lock:
            if self.active_productions:
                raise ValueError("已有作品製片中，請在大廳或工作台查看進度。")
            path = project_path(work.local_manifest(work_id).with_name("studio-production.json"))
            path.parent.mkdir(parents=True, exist_ok=True)
            self.active_productions.add(work_id)
            live = {**job, "kind": "produce", "state": "running", "error": None, "frames": None, "queued": False}
            self.jobs[work_id] = live

        def update(stage, **progress):
            with self.production_lock:
                job.update(stage=stage, state="running", error=None, frames=None, queued=False)
                job.update(progress)
                self.jobs[work_id] = {**job, "kind": "produce", "updated_at": utc_stamp()}
                _write_json_retry(path, job, final_lf=True)

        def run():
            try:
                result = produce_work(work_id, job["take"], job["stage"], update, music=job.get("music"))
                receipt = project_path(Path(result["receipt"]))
                receipt_id = sha256(receipt)
                with self.production_lock:
                    job.update(state="done", error=None, receipt_id=receipt_id)
                    self.jobs[work_id] = {**job, "kind": "produce", "updated_at": utc_stamp()}
            except DATA_ERRORS as exc:
                with self.production_lock:
                    job.update(state="error", error=str(exc))
                    self.jobs[work_id] = {**job, "kind": "produce", "updated_at": utc_stamp()}
            finally:
                with self.production_lock:
                    try:
                        _write_json_retry(path, job, final_lf=True)
                    finally:
                        self.active_productions.discard(work_id)

        try:
            update(job["stage"])
            threading.Thread(target=run, daemon=True).start()
        except BaseException:
            with self.production_lock:
                self.active_productions.discard(work_id)
            raise
        return self.current_job(work_id)

    def start_job(self, work_id: str, kind: str, take: str | None, stage: str, runner) -> dict:
        with self.production_lock:
            if self.active_productions:
                raise ValueError("已有製片作業執行中，請稍候再試。")
            self.active_productions.add(work_id)
            job = {
                "kind": kind,
                "work": work_id,
                "take": take,
                "stage": stage,
                "state": "running",
                "error": None,
                "frames": None,
                "queued": False,
                "receipt_id": None,
                "result": None,
                "updated_at": utc_stamp(),
            }
            self.jobs[work_id] = job

        def update(stage_name=None, **progress):
            with self.production_lock:
                if stage_name:
                    job["stage"] = stage_name
                job.update(progress)
                job["updated_at"] = utc_stamp()

        def run():
            try:
                result = runner(update)
                receipt_id = None
                if isinstance(result, dict) and result.get("receipt"):
                    try:
                        receipt = project_path(Path(result["receipt"]))
                        if receipt.is_file():
                            receipt_id = sha256(receipt)
                    except DATA_ERRORS:
                        pass
                with self.production_lock:
                    job.update(state="done", error=None, result=result, receipt_id=receipt_id, updated_at=utc_stamp())
            except DATA_ERRORS as exc:
                with self.production_lock:
                    job.update(state="error", error=str(exc), updated_at=utc_stamp())
            finally:
                with self.production_lock:
                    self.active_productions.discard(work_id)

        try:
            threading.Thread(target=run, daemon=True).start()
        except BaseException:
            with self.production_lock:
                self.active_productions.discard(work_id)
            raise
        return self.current_job(work_id)


class StudioHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, format, *args):
        pass

    def reply(self, code: int, data: bytes = b"", media_type: str = "text/plain; charset=utf-8", *, location: str | None = None, disposition: str | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        if location:
            self.send_header("Location", location)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def json_reply(self, code: int, value) -> None:
        self.reply(code, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def html_spa(self, code: int = 200) -> None:
        self.reply(code, _spa_html(self.server.token, self.server.browser_bound), "text/html; charset=utf-8")

    def route_allowed(self) -> bool:
        port = self.server.server_port
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        if self.headers.get("Host") not in hosts:
            self.reply(403)
            return False
        return True

    def _same_origin_check(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            return False
        if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            return False
        return True

    def _check_work_scope(self, work_id: str) -> bool:
        if not WORK_ID_RE.fullmatch(work_id):
            return False
        if self.server.work_id is not None and work_id != self.server.work_id:
            return False
        try:
            project_path(work.manifest_path(work_id))
            work.manifest(work_id)
            return True
        except (*DATA_ERRORS, AttributeError):
            return False

    def _parse_post_body(self, max_bytes: int = 262144) -> dict | None:
        if not self._same_origin_check():
            self.reply(403)
            return None
        ctype = self.headers.get_content_type()
        raw_size = self.headers.get("Content-Length", "0")
        try:
            size = int(raw_size)
        except ValueError:
            self.reply(400)
            return None
        if size > max_bytes or size < 0:
            self.reply(413)
            return None
        if size == 0 and ctype in ("", "application/json", "application/x-www-form-urlencoded"):
            payload = {}
        elif ctype == "application/json":
            try:
                raw = self.rfile.read(size).decode("utf-8")
                payload = json.loads(raw) if raw.strip() else {}
                if not isinstance(payload, dict):
                    raise ValueError("JSON body must be an object")
            except (OSError, ValueError):
                self.reply(400)
                return None
        elif ctype == "application/x-www-form-urlencoded":
            if size == 0:
                payload = {}
            else:
                try:
                    raw = self.rfile.read(size).decode("utf-8")
                    payload = {
                        key: values[0]
                        for key, values in parse_qs(raw, keep_blank_values=True, max_num_fields=256).items()
                    }
                except (OSError, ValueError):
                    self.reply(400)
                    return None
        else:
            self.reply(415)
            return None

        token = self.headers.get("X-Studio-Token") or str(payload.get("token", ""))
        if not token.isascii() or not secrets.compare_digest(token, self.server.token):
            self.reply(403)
            return None
        return payload

    def send_media(self, path: Path, media_type: str, *, disposition: str | None = None) -> None:
        try:
            stream = path.open("rb")
        except OSError:
            self.reply(404)
            return
        with stream:
            length = stream.seek(0, 2)
            start, end = 0, length - 1
            raw = self.headers.get("Range")
            if raw:
                match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", raw)
                if not match or not any(match.groups()) or not length:
                    self.reply(416)
                    return
                left, right = match.groups()
                if left:
                    start = int(left)
                    end = min(int(right), end) if right else end
                else:
                    start = max(0, length - int(right))
                if start > end:
                    self.reply(416)
                    return
            self.send_response(206 if raw else 200)
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if disposition:
                self.send_header("Content-Disposition", disposition)
            if raw:
                self.send_header("Content-Range", f"bytes {start}-{end}/{length}")
            self.end_headers()
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = stream.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except OSError:
                    break
                remaining -= len(chunk)

    def _serve_work_image(self, work_id: str, params: dict) -> None:
        if not self._check_work_scope(work_id):
            self.reply(404)
            return
        try:
            take = params.get("take")
            root = take_path(work_id, take) if take else project_path(work.manifest_path(work_id).parent)
            path, media_type = image_path(root, params.get("path", ""))
            body = path.read_bytes()
            if not is_image(body, media_type) or ("v" in params and hashlib.sha256(body).hexdigest() != params["v"]):
                self.reply(404)
                return
        except DATA_ERRORS:
            self.reply(404)
            return
        self.reply(200, body, media_type)

    def _serve_work_art_review(self, work_id: str, params: dict) -> None:
        if not self._check_work_scope(work_id):
            self.reply(404)
            return
        try:
            if params.keys() != {"take", "item", "evidence"}:
                raise ValueError("Invalid review image request")
            packet = plan_fit.user_review(work_id, params["take"])
            if not packet or packet["evidence_sha256"] != params["evidence"]:
                raise ValueError("Stale review")
            image = packet["images"][params["item"]]
            path = Path(image["path"])
            media_type = IMAGE_TYPES[path.suffix.lower()]
            body = path.read_bytes()
            if not is_image(body, media_type) or hashlib.sha256(body).hexdigest() != image["sha256"]:
                raise ValueError("Invalid review image")
        except DATA_ERRORS:
            self.reply(404)
            return
        self.reply(200, body, media_type)

    def _serve_work_asset(self, work_id: str, params: dict) -> None:
        if not self._same_origin_check():
            self.reply(403)
            return
        if not self._check_work_scope(work_id) or params.keys() != {"id"}:
            self.reply(404)
            return
        try:
            asset = next((item for item in mesh.assets(work_id) if item["id"] == params["id"]), None)
            path = asset["preview"] if asset else None
            media_type = IMAGE_TYPES.get(path.suffix.lower()) if path else None
            if not media_type:
                self.reply(404)
                return
            body = path.read_bytes()
            if not is_image(body, media_type) or hashlib.sha256(body).hexdigest() != asset["preview_sha256"]:
                self.reply(404)
                return
        except DATA_ERRORS:
            self.reply(404)
            return
        self.reply(200, body, media_type)

    def _serve_work_audio(self, work_id: str, params: dict) -> None:
        if not self._check_work_scope(work_id):
            self.reply(404)
            return
        try:
            path = studio_api.audio_catalog(work_id)[params.get("audio", "")][2]
            if not path:
                raise ValueError("No preview")
        except DATA_ERRORS:
            self.reply(404)
            return
        self.send_media(path, "audio/wav" if path.suffix == ".wav" else "audio/mp4")

    def _serve_delivery_media(self, checksum: str, kind: str, *, download: bool = False) -> None:
        if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            self.reply(403)
            return
        try:
            if kind not in ("video", "cover"):
                raise ValueError("Invalid delivery media kind")
            row = delivery.find(checksum)
            if self.server.work_id is not None and row["work"] != self.server.work_id:
                self.reply(404)
                return
            path = delivery.checked_media(row, kind)
            media_type = "video/mp4" if kind == "video" else IMAGE_TYPES[path.suffix.lower()]
        except DATA_ERRORS:
            self.reply(404)
            return
        disposition = None
        if download:
            ext = ".mp4" if kind == "video" else path.suffix.lower()
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{row['work']}-{row['job_id']}{ext}").strip("-")
            disposition = f'attachment; filename="{safe_name}"'
        self.send_media(path, media_type, disposition=disposition)

    def do_GET(self) -> None:
        if not self.route_allowed():
            return
        try:
            target = urlsplit(self.path)
            params = {
                key: values[0]
                for key, values in parse_qs(target.query, keep_blank_values=True, max_num_fields=256).items()
            }
        except ValueError:
            self.reply(400)
            return

        path = target.path

        if "token" in params:
            token = params["token"]
            if not token.isascii() or not secrets.compare_digest(token, self.server.token):
                self.reply(403)
                return

        # ── Static SPA assets ────────────────────────────────────────────────
        if path.startswith("/assets/"):
            try:
                asset, media_type = _asset_file(path.removeprefix("/assets/"))
                self.reply(200, asset.read_bytes(), media_type)
            except (OSError, ValueError):
                self.reply(404)
            return

        if path.startswith("/studio-art/"):
            name = path.removeprefix("/studio-art/")
            checksum = STUDIO_ART.get(name)
            directory = os.getenv("CLAPPERBOARD_STUDIO_ART_DIR")
            if not checksum or params or not directory:
                self.reply(404)
                return
            try:
                art_path, media_type = image_path(Path(directory), name)
                data = art_path.read_bytes()
                if not is_image(data, media_type) or hashlib.sha256(data).hexdigest() != checksum:
                    raise ValueError("Studio art mismatch")
            except DATA_ERRORS:
                self.reply(404)
                return
            self.reply(200, data, media_type)
            return

        # ── Media endpoints ──────────────────────────────────────────────────
        if m := re.fullmatch(r"/media/work/([a-z0-9]+(?:-[a-z0-9]+)*)/(image|art-review|asset|audio)", path):
            wid, kind = m[1], m[2]
            if kind == "image":
                self._serve_work_image(wid, params)
            elif kind == "art-review":
                self._serve_work_art_review(wid, params)
            elif kind == "asset":
                self._serve_work_asset(wid, params)
            else:
                self._serve_work_audio(wid, params)
            return

        if m := re.fullmatch(r"/media/delivery/([0-9a-f]{64})/(video|cover)", path):
            self._serve_delivery_media(m[1], m[2], download=params.get("download") == "1")
            return

        if path == "/delivery/media":
            if params.keys() != {"id", "kind"}:
                self.reply(404)
                return
            self._serve_delivery_media(params["id"], params["kind"])
            return

        # ── Maintain API ─────────────────────────────────────────────────────
        if path.startswith("/api/maintain/"):
            try:
                if path == "/api/maintain/status":
                    self.json_reply(200, maintain.status())
                    return
                if path == "/api/maintain/sessions":
                    self.json_reply(200, maintain.list_sessions())
                    return
                if m := re.fullmatch(r"/api/maintain/sessions/([0-9]{8}-[0-9]{6}-[a-f0-9]{6})", path):
                    self.json_reply(200, maintain.public_session(m[1]))
                    return
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
                return
            self.reply(404)
            return

        # ── Studio JSON API ──────────────────────────────────────────────────
        if path == "/api/boot":
            self.json_reply(200, {
                "scoped_work_id": self.server.work_id,
                "browser_bound": self.server.browser_bound,
                "sizes": studio_api.PRODUCTION_SIZES,
                "durations": list(studio_api.PRODUCTION_DURATIONS),
                "platform": sys.platform,
            })
            return

        if path == "/api/setup":
            try:
                self.json_reply(200, studio_api.setup_payload())
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        if path == "/api/works":
            try:
                works = studio_api.works_list_payload(self.server.snapshot_jobs(), scoped_work_id=self.server.work_id)
                self.json_reply(200, {"works": works, "scoped_work_id": self.server.work_id})
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        if m := re.fullmatch(r"/api/works/([a-z0-9]+(?:-[a-z0-9]+)*)/(theater|workflow|workflow/recipes)", path):
            wid, kind = m[1], m[2]
            if not self._check_work_scope(wid):
                self.json_reply(404, {"error": "找不到指定作品"})
                return
            try:
                if kind == "theater":
                    self.json_reply(200, studio_api.theater_payload(wid, params))
                elif kind == "workflow":
                    self.json_reply(200, studio_api.workflow_payload(wid, params))
                else:
                    self.json_reply(200, studio_api.workflow_recipes_payload(wid))
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        if m := re.fullmatch(r"/api/works/([a-z0-9]+(?:-[a-z0-9]+)*)(/status)?", path):
            wid, is_status = m[1], bool(m[2])
            if not self._check_work_scope(wid):
                self.json_reply(404, {"error": "找不到指定作品"})
                return
            try:
                if is_status:
                    self.json_reply(200, studio_api.work_status_payload(
                        wid, params.get("take") or None, active_job=self.server.current_job(wid),
                    ))
                else:
                    shot_takes = {
                        key.removeprefix("shot."): val
                        for key, val in params.items()
                        if key.startswith("shot.") and val
                    }
                    self.json_reply(200, studio_api.work_payload(
                        wid,
                        take=params.get("take") if "take" in params else None,
                        compare=params.get("compare") if "compare" in params else None,
                        shot_takes=shot_takes,
                        art_take=params.get("art_take") or None,
                        active_job=self.server.current_job(wid),
                    ))
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        if path == "/api/deliveries":
            try:
                owner = params.get("work") or self.server.work_id
                if self.server.work_id is not None and owner != self.server.work_id:
                    self.json_reply(404, {"error": "找不到此作品的交付"})
                    return
                self.json_reply(200, {"deliveries": studio_api.deliveries_payload(owner)})
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        if m := re.fullmatch(r"/api/deliveries/([0-9a-f]{64})", path):
            try:
                detail = studio_api.delivery_detail_payload(
                    m[1],
                    measure_audio=params.get("measure") == "1",
                    scoped_work_id=self.server.work_id,
                )
                self.json_reply(200, detail)
            except DATA_ERRORS as exc:
                self.json_reply(404, {"error": str(exc)})
            return

        if path.startswith("/api/"):
            self.json_reply(404, {"error": "Unknown API endpoint"})
            return

        # ── SPA HTML routes ──────────────────────────────────────────────────
        if path in SPA_STATIC_PATHS:
            self.html_spa(200)
            return

        if m := re.fullmatch(r"/work/([a-z0-9]+(?:-[a-z0-9]+)*)(?:/([a-z]+))?", path):
            wid, stage = m[1], m[2]
            if not self._check_work_scope(wid) or (stage is not None and stage not in SPA_WORK_STAGES):
                self.html_spa(404)
                return
            self.html_spa(200)
            return

        self.html_spa(404)

    def do_POST(self) -> None:
        if not self.route_allowed():
            return
        path = urlsplit(self.path).path
        max_bytes = 524288 if re.fullmatch(
            r"/api/works/[a-z0-9-]+/workflow/(?:preview|save|restore|recipe/(?:save|apply))", path
        ) else 262144
        form = self._parse_post_body(max_bytes=max_bytes)
        if form is None:
            return

        # ── Session lifecycle ────────────────────────────────────────────────
        if path in ("/api/session", "/session"):
            action, tab = str(form.get("action", "")), str(form.get("tab", ""))
            if action not in ("open", "close") or not re.fullmatch(r"[a-f0-9-]{36}", tab):
                self.reply(400)
                return
            self.server.browser_event(action, tab)
            self.reply(204)
            return

        # ── Maintain API ─────────────────────────────────────────────────────
        if path.startswith("/api/maintain/"):
            wants_json = "application/json" in self.headers.get("Accept", "")
            try:
                if path == "/api/maintain/sessions":
                    session = maintain.start_session(str(form.get("layer", "")), str(form.get("problem", "")))
                    if wants_json:
                        self.json_reply(202, maintain.public_session(session["id"]))
                    else:
                        self.reply(303, location="/settings/maintain?" + urlencode({"maintain": session["id"]}))
                    return
                if m := re.fullmatch(r"/api/maintain/sessions/([0-9]{8}-[0-9]{6}-[a-f0-9]{6})/(approve|reject)", path):
                    action = maintain.approve_async if m[2] == "approve" else maintain.reject_async
                    action(m[1], actor="studio")
                    if wants_json:
                        self.json_reply(202, maintain.public_session(m[1]))
                    else:
                        self.reply(303, location="/settings/maintain?" + urlencode({"maintain": m[1]}))
                    return
                self.reply(404)
            except DATA_ERRORS as exc:
                if wants_json:
                    self.json_reply(409, {"error": str(exc)})
                else:
                    self.reply(409, str(exc).encode("utf-8"))
            return

        # ── Dependencies & Models ────────────────────────────────────────────
        if path == "/api/dependencies":
            try:
                self.json_reply(200, studio_api.apply_dependency_action(form))
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        # ── Works Create ─────────────────────────────────────────────────────
        if path == "/api/works":
            if self.server.work_id is not None:
                self.json_reply(404, {"error": "單一作品模式不支援建立新作品"})
                return
            try:
                created = studio_api.create_work(form)
                job = None
                if form.get("auto_produce") and studio_api._as_bool(form.get("auto_produce")):
                    job = {"work": created["work_id"], "take": PRODUCTION_TAKE, "stage": "direct"}
                    job = self.server.start_production(created["work_id"], job)
                self.json_reply(201, {**created, "job": job})
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        # ── Delivery actions ─────────────────────────────────────────────────
        if m := re.fullmatch(r"/api/deliveries/([0-9a-f]{64})/(review|measure|open-folder)", path):
            checksum, action = m[1], m[2]
            try:
                row = delivery.find(checksum)
                if self.server.work_id is not None and row["work"] != self.server.work_id:
                    self.json_reply(404, {"error": "查無此作品的交付"})
                    return
                if action == "review":
                    delivery.review(checksum, str(form.get("decision", "")), str(form.get("reviewer", "")), str(form.get("note", "")))
                    self.json_reply(200, studio_api.delivery_detail_payload(checksum, scoped_work_id=self.server.work_id))
                elif action == "measure":
                    self.json_reply(200, studio_api.delivery_detail_payload(checksum, measure_audio=True, scoped_work_id=self.server.work_id))
                else:
                    media = project_path(delivery.checked_media(row, "video")).parent
                    if sys.platform != "win32":
                        raise ValueError(f"成片資料夾：{media}")
                    os.startfile(str(media))
                    self.json_reply(200, {"opened": True, "path": str(media)})
            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
            return

        # ── Work-scoped actions ──────────────────────────────────────────────
        if m := re.fullmatch(r"/api/works/([a-z0-9]+(?:-[a-z0-9]+)*)(/.*)", path):
            wid, sub = m[1], m[2]
            if not self._check_work_scope(wid):
                self.json_reply(404, {"error": "找不到指定作品"})
                return
            try:
                if sub == "/theater/diff":
                    self.json_reply(200, studio_api.theater_diff(wid, form))
                    return

                if sub == "/theater/snapshot":
                    self.json_reply(201, studio_api.theater_save_snapshot(wid, form))
                    return

                if sub == "/workflow/preview":
                    self.json_reply(200, studio_api.workflow_preview(wid, form))
                    return

                if sub == "/workflow/save":
                    self.json_reply(200, studio_api.workflow_save(wid, form))
                    return

                if sub == "/workflow/restore":
                    self.json_reply(200, studio_api.workflow_restore(wid, form))
                    return

                if sub == "/workflow/recipe/save":
                    self.json_reply(200, studio_api.workflow_recipe_save(wid, form))
                    return

                if sub == "/workflow/recipe/apply":
                    self.json_reply(200, studio_api.workflow_recipe_apply(wid, form))
                    return

                if sub == "/production/start":
                    with self.server.production_lock:
                        if self.server.active_productions:
                            raise ValueError("已有作品製片中，請稍候。")
                        job = production_state(wid)
                        requested_take = str(form.get("take", "")).strip()
                        if job is None:
                            if requested_take:
                                job = cli_production_state(wid, requested_take)
                            else:
                                job = {"work": wid, "take": PRODUCTION_TAKE, "stage": "direct"}
                        elif job["state"] == "done" or (requested_take and requested_take != job["take"]):
                            if requested_take:
                                job = cli_production_state(wid, requested_take)
                            else:
                                raise ValueError("此作品沒有待接續的製片流程。")
                        if "music" in form:
                            track = str(form.get("music") or "").strip()
                            if track and track not in production_audio(wid):
                                raise ValueError("請選擇此作品中現有的 WAV 音軌。")
                            job["music"] = track or None
                        started = self.server.start_production(wid, job)
                    self.json_reply(202, {"job": started})
                    return

                if sub == "/stage/direct":
                    shot_id = str(form.get("shot") or "").strip() or None
                    note = str(form.get("note") or "").strip()
                    premise = str(form.get("premise") or "").strip() or None
                    allow_fallback = studio_api._as_bool(form.get("allow_fallback", False))
                    if shot_id and not TAKE_NAME_RE.fullmatch(shot_id):
                        raise ValueError("鏡頭 ID 不正確")
                    job = self.server.start_job(
                        wid,
                        "direct",
                        None,
                        "direct",
                        lambda _update: director.direct(
                            wid,
                            timeout=180,
                            shot=shot_id,
                            note=note,
                            premise=premise if not shot_id else None,
                            allow_fallback=allow_fallback,
                        ),
                    )
                    self.json_reply(202, {"job": job})
                    return

                if sub == "/stage/pilot":
                    take = str(form.get("take") or "").strip() or PRODUCTION_TAKE
                    if not TAKE_NAME_RE.fullmatch(take):
                        raise ValueError("take 名稱不正確")
                    use_image_first = studio_api._as_bool(form.get("image_first", False))
                    assets_from = str(form.get("assets_from") or "").strip() or None
                    if use_image_first:
                        runner = lambda _update: image_first.pilot_batch(wid, take)
                    else:
                        runner = lambda _update: work.pilot(wid, take, assets_from=assets_from)
                    job = self.server.start_job(wid, "pilot", take, "pilot", runner)
                    self.json_reply(202, {"job": job})
                    return

                if sub == "/stage/render":
                    take = str(form.get("take") or "").strip()
                    if not take or not TAKE_NAME_RE.fullmatch(take):
                        raise ValueError("請指定有效的 take")
                    base_take = str(form.get("base_take") or "").strip() or None
                    frames = str(form.get("frames") or "").strip() or None
                    job = self.server.start_job(
                        wid,
                        "render",
                        take,
                        "render",
                        lambda _update: work.render(wid, take, base_take, frames),
                    )
                    self.json_reply(202, {"job": job})
                    return

                if sub == "/stage/cancel":
                    take = str(form.get("take") or "").strip()
                    if not take or not TAKE_NAME_RE.fullmatch(take):
                        raise ValueError("請指定有效的 take")
                    self.json_reply(200, work.cancel(wid, take))
                    return

                if sm := re.fullmatch(r"/shots/([A-Za-z0-9_-]+)/review", sub):
                    result = studio_api.apply_shot_review(wid, sm[1], form)
                    self.json_reply(200, result)
                    return

                if sub == "/art-review":
                    result = studio_api.apply_art_review(wid, form)
                    self.json_reply(200, {"saved": True, "key": result.get("key")})
                    return

                if sub == "/assemble/preview":
                    self.json_reply(200, studio_api.preview_assembly(wid, form))
                    return

                if sub == "/assemble/deliver":
                    take = str(form.get("take") or "").strip()
                    if not take or not TAKE_NAME_RE.fullmatch(take):
                        raise ValueError("請選擇組片基準 take")
                    shot_takes_raw = form.get("shot_takes") or {}
                    music = str(form.get("music") or "").strip() or None
                    sound_run = str(form.get("sound_run") or "").strip() or None
                    dialogue = str(form.get("dialogue") or "").strip() or None
                    duck = studio_api._as_bool(form.get("duck", False))
                    subtitles_src = str(form.get("subtitles") or "").strip() or None
                    subtitle_soft = studio_api._as_bool(form.get("subtitle_soft", False))
                    subtitle_burn = studio_api._as_bool(form.get("subtitle_burn", False))

                    def run_deliver(update):
                        update("deliver")
                        report, cut, pins = assemble.prepare_shots(
                            wid,
                            take,
                            music,
                            dialogue,
                            shot_takes=shot_takes_raw if isinstance(shot_takes_raw, dict) else None,
                            duck=duck,
                            sound_run=sound_run,
                            subtitles=subtitles_src,
                            subtitle_soft=subtitle_soft,
                            subtitle_burn=subtitle_burn,
                        )
                        if not report["ready"]:
                            pending = [
                                f"{row['id']}：{studio_api.translate_assembly_issue(row.get('issue') or row['status'])}"
                                for row in report["shots"]
                                if row["status"] != "APPROVED"
                            ]
                            raise ProduceError("尚有鏡頭或設定未就緒：" + "、".join(pending))
                        return assemble.deliver(wid, cut, pins)

                    job = self.server.start_job(wid, "deliver", take, "deliver", run_deliver)
                    self.json_reply(202, {"job": job})
                    return

                if sub == "/audio/measure":
                    self.json_reply(200, studio_api.measure_work_audio(wid, form))
                    return

                if sub == "/director":
                    self.json_reply(200, studio_api.update_director(wid, form))
                    return

                if sub == "/director/delegate":
                    self.json_reply(200, studio_api.update_delegate(wid, form))
                    return

                if sub == "/director/consult":
                    self.json_reply(200, studio_api.consult_director(wid, form))
                    return

                if sub == "/external/provider":
                    self.json_reply(200, studio_api.update_external_provider(wid, form))
                    return

                if sub == "/external/backend":
                    self.json_reply(200, studio_api.update_external_backend(wid, form))
                    return

            except DATA_ERRORS as exc:
                self.json_reply(400, {"error": str(exc)})
                return

        self.json_reply(404, {"error": "Unknown API endpoint"})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="clapperboard studio",
        description="開啟本機拍板 Studio（從創作分鏡、逐鏡審閱到交付 MP4 成片）",
        epilog="在瀏覽器開啟終端列印的 127.0.0.1 網址，按 Ctrl+C 關閉。",
    )
    parser.add_argument("work", nargs="?", help="作品識別名稱，省略時開啟 Studio 作品大廳")
    parser.add_argument("--port", type=int, default=8090, help="本機埠號，0 由系統選擇")
    parser.add_argument("--open", action="store_true", help="開啟預設瀏覽器，關閉 Studio 分頁後停止服務")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port 必須介於 0 與 65535")
    try:
        with StudioServer(args.work, args.port) as server:
            from clapperboard.cli_output import ready

            url = f"http://127.0.0.1:{server.server_port}/"
            ready(url)
            if args.open or (args.work is None and sys.stdout.isatty()):
                try:
                    if args.open:
                        server.browser_bound = True
                        server.browser_until = time.monotonic() + 60
                        if not webbrowser.open(url + "?" + urlencode({"token": server.token})):
                            server.browser_bound = False
                    else:
                        webbrowser.open(url)
                except (OSError, webbrowser.Error):
                    server.browser_bound = False
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except DATA_ERRORS as exc:
        print(f"Studio 啟動失敗：{exc}", file=sys.stderr)
        return 1
    return 0
