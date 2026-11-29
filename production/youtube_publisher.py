"""LS5 Minimal Necessary YouTube Auto-Publisher.

Reuses `auto_production.sqlite3` (`auto_jobs_v1`), Windows DPAPI encryption (`provider_settings`),
and official YouTube Data API v3 Resumable Upload + native `publishAt` scheduling.
No YouTube Studio clone, no channel analytics, no plaintext secret storage.
"""

from __future__ import annotations
from production.execution_phase import production_hold

import argparse
from base64 import urlsafe_b64encode
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, BinaryIO, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen
import uuid
import webbrowser

from production.auto_producer import _connect
from production.retired_film_versions import RetiredFilmError, load_retired_versions, open_film_input
from provider_settings import KeyStorageError, unprotect_key

try:
    import win32crypt
    _HAS_DPAPI = True
except ImportError:
    win32crypt = None
    _HAS_DPAPI = False

YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YT_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
YT_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YT_PLAYLIST_ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems?part=snippet"
YT_CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true"

CHUNK_BYTES = 8 * 1024 * 1024  # 8 MiB multiple of 256 KiB per Google resumable spec

# P3 local library admission covers this source job and the locked bytes under any alias.
_LOCAL_ONLY_JOB_ID = "998cbcd6-9f40-4b57-890f-2faf56659b8b"
_LOCAL_ONLY_MP4_SHA256 = "6713eb31683c133f4ec9d8de6c41855a1d2007c6570a0ae8866542fd6e20ed51"

# Transport: (method, url, headers, body_bytes) -> (status_code, resp_headers_dict, resp_body_bytes)
TransportFn = Callable[[str, str, dict[str, str], bytes], tuple[int, dict[str, str], bytes]]
ProtectFn = Callable[[str], bytes]
UnprotectFn = Callable[[bytes], str]


class YouTubePublisherError(RuntimeError):
    """Base error for YouTube publisher operations."""


class YouTubeAuthExpiredError(YouTubePublisherError):
    """Raised when OAuth refresh fails with invalid_grant / revoked token."""


class YouTubeUnknownReconcileError(YouTubePublisherError):
    """Raised when upload state is ambiguous and requires reconciliation."""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _default_protect(secret_text: str) -> bytes:
    if not _HAS_DPAPI or win32crypt is None:
        raise KeyStorageError("DPAPI unavailable on this platform")
    return bytes(win32crypt.CryptProtectData(secret_text.encode("utf-8"), "LS5-YouTube", None, None, None, 0))


def _default_unprotect(blob: bytes) -> str:
    return unprotect_key(blob)


def default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
) -> tuple[int, dict[str, str], bytes]:
    req = Request(url, data=body if method in ("POST", "PUT", "PATCH") else None, headers=headers, method=method)
    try:
        with urlopen(req, timeout=60) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, resp.read()
    except HTTPError as err:
        resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return int(err.code), resp_headers, err.read() if err.fp else b""
    except URLError as err:
        raise ConnectionError(f"Network error calling {url}: {err}") from err


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS youtube_publisher_config_v1 (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            channel_id TEXT NOT NULL DEFAULT '',
            channel_title TEXT NOT NULL DEFAULT '',
            source_mode TEXT NOT NULL DEFAULT 'auto_production_completed',
            daily_limit INTEGER NOT NULL DEFAULT 3,
            publish_times_json TEXT NOT NULL DEFAULT '["07:30","12:30","19:30"]',
            timezone_offset TEXT NOT NULL DEFAULT '+08:00',
            series_playlists_json TEXT NOT NULL DEFAULT '{}',
            default_made_for_kids INTEGER NOT NULL DEFAULT 0,
            default_synthetic_media INTEGER NOT NULL DEFAULT 1,
            default_license_note TEXT NOT NULL DEFAULT '',
            publish_mode TEXT NOT NULL DEFAULT 'scheduled',
            auth_status TEXT NOT NULL DEFAULT 'UNCONFIGURED',
            protected_client_blob BLOB,
            protected_token_blob BLOB,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS youtube_publish_jobs_v1 (
            publish_job_id TEXT PRIMARY KEY,
            channel_id TEXT NOT NULL,
            series_id TEXT NOT NULL,
            episode_number INTEGER NOT NULL,
            source_job_id TEXT NOT NULL,
            mp4_path TEXT NOT NULL,
            mp4_sha256 TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            playlist_id TEXT NOT NULL DEFAULT '',
            made_for_kids INTEGER NOT NULL DEFAULT 0,
            contains_synthetic_media INTEGER NOT NULL DEFAULT 1,
            license_note TEXT NOT NULL DEFAULT '',
            publish_mode TEXT NOT NULL DEFAULT 'scheduled',
            scheduled_publish_at TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'PENDING',
            resumable_session_uri TEXT NOT NULL DEFAULT '',
            uploaded_bytes INTEGER NOT NULL DEFAULT 0,
            total_bytes INTEGER NOT NULL DEFAULT 0,
            youtube_video_id TEXT NOT NULL DEFAULT '',
            playlist_item_id TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            retry_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(channel_id, mp4_sha256),
            UNIQUE(channel_id, series_id, episode_number)
        )
        """
    )
    row = conn.execute("SELECT 1 FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO youtube_publisher_config_v1 (id, updated_at) VALUES (1, ?)",
            (_now_iso(),),
        )


def _row_to_config(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "enabled": bool(row["enabled"]),
        "channel_id": row["channel_id"],
        "channel_title": row["channel_title"],
        "source_mode": row["source_mode"],
        "daily_limit": int(row["daily_limit"]),
        "publish_times": json.loads(row["publish_times_json"] or "[]"),
        "timezone_offset": row["timezone_offset"],
        "series_playlists": json.loads(row["series_playlists_json"] or "{}"),
        "default_made_for_kids": bool(row["default_made_for_kids"]),
        "default_synthetic_media": bool(row["default_synthetic_media"]),
        "default_license_note": row["default_license_note"],
        "publish_mode": row["publish_mode"],
        "auth_status": row["auth_status"],
        "client_configured": row["protected_client_blob"] is not None,
        "token_configured": row["protected_token_blob"] is not None,
        "updated_at": row["updated_at"],
    }


def _is_local_only_artifact(source_job_id: str, digest: str) -> bool:
    return (source_job_id.casefold() == _LOCAL_ONLY_JOB_ID
            or digest.casefold() == _LOCAL_ONLY_MP4_SHA256)


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["made_for_kids"] = bool(d["made_for_kids"])
    d["contains_synthetic_media"] = bool(d["contains_synthetic_media"])
    return d


def get_config(data_dir: Path) -> dict[str, Any]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        row = conn.execute("SELECT * FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
    return _row_to_config(row)


def save_config(data_dir: Path, patch: dict[str, Any]) -> dict[str, Any]:
    if isinstance(patch, dict) and patch.get("enabled") and (hold := production_hold(data_dir, scope="publishing")):
        raise ValueError(hold["code"])
    if not isinstance(patch, dict):
        raise ValueError("Config payload must be a JSON object")
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        cur_row = conn.execute("SELECT * FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
        cur = _row_to_config(cur_row)

        enabled = patch.get("enabled", cur["enabled"])
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        daily_limit = patch.get("daily_limit", cur["daily_limit"])
        if type(daily_limit) is not int or not (1 <= daily_limit <= 10):
            raise ValueError("daily_limit must be an integer between 1 and 10")
        publish_times = patch.get("publish_times", cur["publish_times"])
        if not isinstance(publish_times, list) or not publish_times or not all(
            isinstance(t, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in publish_times
        ):
            raise ValueError("publish_times must be a non-empty list of HH:MM strings")
        series_playlists = patch.get("series_playlists", cur["series_playlists"])
        if not isinstance(series_playlists, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in series_playlists.items()
        ):
            raise ValueError("series_playlists must be a string-to-string object")
        made_for_kids = patch.get("default_made_for_kids", cur["default_made_for_kids"])
        synthetic = patch.get("default_synthetic_media", cur["default_synthetic_media"])
        if type(made_for_kids) is not bool or type(synthetic) is not bool:
            raise ValueError("default_made_for_kids and default_synthetic_media must be booleans")
        publish_mode = str(patch.get("publish_mode", cur["publish_mode"]))
        if publish_mode not in ("scheduled", "private_only"):
            raise ValueError("publish_mode must be 'scheduled' or 'private_only'")
        source_mode = str(patch.get("source_mode", cur["source_mode"]))
        if source_mode not in ("auto_production_completed",):
            raise ValueError("Unsupported source_mode")
        license_note = str(patch.get("default_license_note", cur["default_license_note"]))[:1000]
        channel_id = str(patch.get("channel_id", cur["channel_id"])).strip()
        channel_title = str(patch.get("channel_title", cur["channel_title"])).strip()

        conn.execute(
            """
            UPDATE youtube_publisher_config_v1
            SET enabled=?, channel_id=?, channel_title=?, source_mode=?, daily_limit=?,
                publish_times_json=?, series_playlists_json=?, default_made_for_kids=?,
                default_synthetic_media=?, default_license_note=?, publish_mode=?, updated_at=?
            WHERE id=1
            """,
            (
                int(enabled),
                channel_id,
                channel_title,
                source_mode,
                daily_limit,
                json.dumps(publish_times, ensure_ascii=False),
                json.dumps(series_playlists, ensure_ascii=False),
                int(made_for_kids),
                int(synthetic),
                license_note,
                publish_mode,
                _now_iso(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
    return _row_to_config(row)


def set_enabled(data_dir: Path, enabled: bool) -> dict[str, Any]:
    return save_config(data_dir, {"enabled": bool(enabled)})


def list_publish_jobs(data_dir: Path) -> list[dict[str, Any]]:
    with _connect(data_dir) as conn:
        _ensure_tables(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM youtube_publish_jobs_v1 ORDER BY series_id ASC, episode_number ASC, created_at ASC"
        ).fetchall()
    return [_row_to_job(r) for r in rows]


def _extract_episode_identity(title: str, source_job_id: str, index_fallback: int) -> tuple[str, int]:
    m = re.search(r"(?:EP|第)\s*0*(\d+)\s*集?", title, re.IGNORECASE)
    ep_num = int(m.group(1)) if m else index_fallback
    series_id = re.sub(r"\s*(?:EP|第)\s*0*\d+\s*集?.*$", "", title, flags=re.IGNORECASE).strip() or f"series-{source_job_id[:8]}"
    return series_id, ep_num


def _extract_story_metadata(job: dict[str, Any], license_note: str) -> tuple[str, str]:
    title = str(job["title"]).strip()
    ws = Path(job["workspace_dir"])
    desc_parts: list[str] = []
    spec_path = ws / "inputs" / "story_spec.json"
    if spec_path.is_file():
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            if isinstance(spec, dict):
                if spec.get("title"):
                    title = str(spec["title"]).strip()
                if spec.get("topic"):
                    desc_parts.append(str(spec["topic"]).strip())
                dlg = spec.get("dialogue") or []
                if isinstance(dlg, list) and dlg:
                    preview_lines = [str(d.get("text") or "").strip() for d in dlg[:3] if isinstance(d, dict) and d.get("text")]
                    if preview_lines:
                        desc_parts.append("\n".join(preview_lines))
        except (OSError, json.JSONDecodeError):
            pass
    if license_note.strip():
        desc_parts.append(license_note.strip())
    description = "\n\n".join(p for p in desc_parts if p) or title
    return title[:100], description[:5000]


def _parse_tz(offset: str) -> timezone:
    m = re.fullmatch(r"([+-])(\d{2}):(\d{2})", offset.strip())
    if not m:
        return timezone(timedelta(hours=8))
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def _next_publish_slots(
    *,
    count: int,
    daily_limit: int,
    publish_times: list[str],
    tz_offset: str,
    taken_slots: set[str],
    now_dt: datetime | None = None,
) -> list[str]:
    tz = _parse_tz(tz_offset)
    now = (now_dt or _now_utc()).astimezone(tz)
    slots: list[str] = []
    day_offset = 0
    times_sorted = sorted(publish_times)[:daily_limit]
    while len(slots) < count and day_offset < 365:
        day = (now + timedelta(days=day_offset)).date()
        day_count = 0
        for hhmm in times_sorted:
            if day_count >= daily_limit or len(slots) >= count:
                break
            hh, mm = map(int, hhmm.split(":"))
            cand = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            if cand <= now + timedelta(minutes=5):
                continue
            iso = cand.isoformat()
            if iso in taken_slots:
                continue
            taken_slots.add(iso)
            slots.append(iso)
            day_count += 1
        day_offset += 1
    return slots


class YouTubePublisher:
    """Minimal, idempotent, resumable YouTube Data API v3 publisher."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        transport: TransportFn = default_http_transport,
        protect_fn: ProtectFn = _default_protect,
        unprotect_fn: UnprotectFn = _default_unprotect,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.transport = transport
        self.protect_fn = protect_fn
        self.unprotect_fn = unprotect_fn
        with _connect(self.data_dir) as conn:
            _ensure_tables(conn)
            conn.commit()

    def store_oauth_client(self, client_json: bytes | dict[str, Any]) -> None:
        raw = json.loads(client_json.decode("utf-8")) if isinstance(client_json, bytes) else dict(client_json)
        cfg = raw.get("installed") or raw.get("web") or raw
        if not cfg.get("client_id") or not cfg.get("client_secret"):
            raise ValueError("Invalid Google OAuth desktop client JSON: missing client_id/client_secret")
        blob = self.protect_fn(json.dumps(cfg, ensure_ascii=False))
        with _connect(self.data_dir) as conn:
            _ensure_tables(conn)
            conn.execute(
                "UPDATE youtube_publisher_config_v1 SET protected_client_blob=?, updated_at=? WHERE id=1",
                (sqlite3.Binary(blob), _now_iso()),
            )
            conn.commit()

    def store_oauth_tokens(
        self,
        tokens: dict[str, Any],
        *,
        channel_id: str | None = None,
        channel_title: str | None = None,
    ) -> None:
        tok = dict(tokens)
        if "expires_at" not in tok and "expires_in" in tok:
            tok["expires_at"] = time.time() + int(tok["expires_in"]) - 60
        blob = self.protect_fn(json.dumps(tok, ensure_ascii=False))
        with _connect(self.data_dir) as conn:
            _ensure_tables(conn)
            if channel_id is not None:
                conn.execute(
                    """
                    UPDATE youtube_publisher_config_v1
                    SET protected_token_blob=?, auth_status='AUTHORIZED', channel_id=?, channel_title=?, updated_at=?
                    WHERE id=1
                    """,
                    (sqlite3.Binary(blob), channel_id, channel_title or "", _now_iso()),
                )
            else:
                conn.execute(
                    "UPDATE youtube_publisher_config_v1 SET protected_token_blob=?, auth_status='AUTHORIZED', updated_at=? WHERE id=1",
                    (sqlite3.Binary(blob), _now_iso()),
                )
            conn.commit()

    def _read_client(self) -> dict[str, Any]:
        with _connect(self.data_dir) as conn:
            row = conn.execute("SELECT protected_client_blob FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
        if row is None or row[0] is None:
            raise YouTubeAuthExpiredError("OAuth client JSON not configured")
        return json.loads(self.unprotect_fn(bytes(row[0])))

    def _read_tokens(self) -> dict[str, Any]:
        with _connect(self.data_dir) as conn:
            row = conn.execute("SELECT protected_token_blob FROM youtube_publisher_config_v1 WHERE id=1").fetchone()
        if row is None or row[0] is None:
            raise YouTubeAuthExpiredError("OAuth tokens not configured; complete first-time authorization")
        return json.loads(self.unprotect_fn(bytes(row[0])))

    def _ensure_access_token(self) -> str:
        tokens = self._read_tokens()
        access_token = str(tokens.get("access_token") or "")
        expires_at = float(tokens.get("expires_at") or 0)
        if access_token and expires_at > time.time() + 30:
            return access_token
        refresh_token = str(tokens.get("refresh_token") or "")
        if not refresh_token:
            raise YouTubeAuthExpiredError("Missing refresh_token; re-authorization required")
        client = self._read_client()
        form = urlencode({
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        status, _, body = self.transport(
            "POST",
            GOOGLE_TOKEN_URL,
            {"Content-Type": "application/x-www-form-urlencoded"},
            form,
        )
        if status != 200:
            err_text = body.decode("utf-8", errors="replace")
            if status in (400, 401) and ("invalid_grant" in err_text or "unauthorized" in err_text.lower()):
                with _connect(self.data_dir) as conn:
                    conn.execute(
                        "UPDATE youtube_publisher_config_v1 SET auth_status='REAUTH_REQUIRED', enabled=0, updated_at=? WHERE id=1",
                        (_now_iso(),),
                    )
                    conn.commit()
                raise YouTubeAuthExpiredError(f"OAuth token expired/revoked: {err_text}")
            raise YouTubePublisherError(f"OAuth refresh failed HTTP {status}: {err_text}")
        refreshed = json.loads(body.decode("utf-8"))
        tokens["access_token"] = refreshed["access_token"]
        tokens["expires_at"] = time.time() + int(refreshed.get("expires_in", 3600)) - 60
        if refreshed.get("refresh_token"):
            tokens["refresh_token"] = refreshed["refresh_token"]
        self.store_oauth_tokens(tokens)
        return str(tokens["access_token"])

    def authorize_desktop_oauth(self, *, timeout_seconds: int = 180) -> dict[str, Any]:
        """Run official Google OAuth 2.0 PKCE loopback authorization for desktop apps."""
        client = self._read_client()
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = urlsafe_b64encode(sha256(code_verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        state = secrets.token_urlsafe(24)
        received: dict[str, str] = {}
        done = threading.Event()

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                qs = parse_qs(urlparse(self.path).query)
                received["code"] = (qs.get("code") or [""])[0]
                received["state"] = (qs.get("state") or [""])[0]
                received["error"] = (qs.get("error") or [""])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<h3>LS5 YouTube 授權已完成，可關閉此分頁。</h3>".encode("utf-8"))
                done.set()

            def log_message(self, format: str, *args: Any) -> None:
                return

        srv = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        port = srv.server_port
        redirect_uri = f"http://127.0.0.1:{port}"
        auth_url = f"{GOOGLE_AUTH_URL}?" + urlencode({
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(YOUTUBE_SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        })
        t = threading.Thread(target=srv.handle_request, daemon=True)
        t.start()
        webbrowser.open(auth_url)
        if not done.wait(timeout=timeout_seconds):
            srv.server_close()
            raise TimeoutError("Timed out waiting for Google OAuth browser callback")
        srv.server_close()
        if received.get("error") or received.get("state") != state or not received.get("code"):
            raise YouTubeAuthExpiredError(f"OAuth callback failed: {received.get('error') or 'state/code mismatch'}")

        form = urlencode({
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "code": received["code"],
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }).encode("utf-8")
        st, _, body = self.transport("POST", GOOGLE_TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, form)
        if st != 200:
            raise YouTubeAuthExpiredError(f"OAuth token exchange failed HTTP {st}: {body.decode('utf-8', errors='replace')}")
        tokens = json.loads(body.decode("utf-8"))
        st_c, _, ch_body = self.transport(
            "GET",
            YT_CHANNELS_URL,
            {"Authorization": f"Bearer {tokens['access_token']}"},
            b"",
        )
        ch_id, ch_title = "", ""
        if st_c == 200:
            items = json.loads(ch_body.decode("utf-8")).get("items") or []
            if items:
                ch_id = str(items[0].get("id") or "")
                ch_title = str((items[0].get("snippet") or {}).get("title") or "")
        self.store_oauth_tokens(tokens, channel_id=ch_id, channel_title=ch_title)
        return get_config(self.data_dir)

    def enqueue_completed_episodes(self, *, now_dt: datetime | None = None) -> dict[str, Any]:
        if hold := production_hold(self.data_dir, scope="publishing"):
            return hold
        cfg = get_config(self.data_dir)
        retired = load_retired_versions()
        channel_id = cfg["channel_id"] or "default-channel"
        with _connect(self.data_dir) as conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_tables(conn)
            completed_rows = conn.execute(
                "SELECT * FROM auto_jobs_v1 WHERE status='COMPLETED' AND output_mp4 IS NOT NULL AND output_sha256 IS NOT NULL ORDER BY created_at ASC"
            ).fetchall()
            published = conn.execute(
                """SELECT publish_job_id, source_job_id, mp4_sha256, series_id, episode_number, scheduled_publish_at
                   FROM youtube_publish_jobs_v1 WHERE channel_id=?""", (channel_id,),
            ).fetchall()
            existing_shas = {r["mp4_sha256"] for r in published}
            occupied = {(r["series_id"], r["episode_number"]): r for r in published}
            taken_slots = {r["scheduled_publish_at"] for r in published if r["scheduled_publish_at"]}
            candidates: list[dict[str, Any]] = []
            blocked: list[dict[str, Any]] = []
            for idx, r in enumerate(completed_rows, start=1):
                mp4 = Path(r["output_mp4"])
                sha = str(r["output_sha256"])
                if _is_local_only_artifact(str(r["job_id"]), sha) or retired.contains(job_id=r["job_id"], sha256=sha):
                    continue
                if not mp4.is_file() or sha in existing_shas:
                    continue
                job_dict = dict(r)
                title, desc = _extract_story_metadata(job_dict, cfg["default_license_note"])
                series_id, ep_num = _extract_episode_identity(title, str(r["job_id"]), idx)
                episode = (series_id, ep_num)
                if episode in occupied:
                    previous = occupied[episode]
                    if previous is not None and retired.contains(
                        job_id=previous["source_job_id"], sha256=previous["mp4_sha256"]
                    ):
                        blocked.append({
                            "source_job_id": r["job_id"],
                            "reason": "RETIRED_PUBLISH_SLOT_OCCUPIED",
                            "existing_publish_job_id": previous["publish_job_id"],
                        })
                    continue
                occupied[episode] = None
                existing_shas.add(sha)
                candidates.append({
                    "source_job_id": str(r["job_id"]),
                    "mp4_path": str(mp4),
                    "mp4_sha256": sha,
                    "total_bytes": mp4.stat().st_size,
                    "series_id": series_id,
                    "episode_number": ep_num,
                    "title": title,
                    "description": desc,
                    "playlist_id": cfg["series_playlists"].get(series_id, ""),
                })

            slots = _next_publish_slots(
                count=len(candidates),
                daily_limit=cfg["daily_limit"],
                publish_times=cfg["publish_times"],
                tz_offset=cfg["timezone_offset"],
                taken_slots=taken_slots,
                now_dt=now_dt,
            )
            created: list[dict[str, Any]] = []
            now = _now_iso()
            for item, slot in zip(candidates, slots):
                pid = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO youtube_publish_jobs_v1
                    (publish_job_id, channel_id, series_id, episode_number, source_job_id, mp4_path, mp4_sha256,
                     title, description, playlist_id, made_for_kids, contains_synthetic_media, license_note,
                     publish_mode, scheduled_publish_at, status, total_bytes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                    """,
                    (
                        pid,
                        channel_id,
                        item["series_id"],
                        item["episode_number"],
                        item["source_job_id"],
                        item["mp4_path"],
                        item["mp4_sha256"],
                        item["title"],
                        item["description"],
                        item["playlist_id"],
                        int(cfg["default_made_for_kids"]),
                        int(cfg["default_synthetic_media"]),
                        cfg["default_license_note"],
                        cfg["publish_mode"],
                        slot,
                        item["total_bytes"],
                        now,
                        now,
                    ),
                )
                created.append({"publish_job_id": pid, **item, "scheduled_publish_at": slot})
            conn.commit()
        result = {"enqueued": created, "count": len(created)}
        if blocked:
            result["blocked"] = blocked
        return result

    def _update_job(self, publish_job_id: str, **fields: Any) -> dict[str, Any]:
        fields["updated_at"] = _now_iso()
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values()) + [publish_job_id]
        with _connect(self.data_dir) as conn:
            conn.execute(f"UPDATE youtube_publish_jobs_v1 SET {cols} WHERE publish_job_id=?", vals)
            conn.commit()
            row = conn.execute("SELECT * FROM youtube_publish_jobs_v1 WHERE publish_job_id=?", (publish_job_id,)).fetchone()
        return _row_to_job(row)

    def _probe_resumable_session(self, session_uri: str, total_bytes: int, token: str) -> tuple[str, int, str | None, str]:
        st, hdrs, body = self.transport(
            "PUT",
            session_uri,
            {
                "Authorization": f"Bearer {token}",
                "Content-Length": "0",
                "Content-Range": f"bytes */{total_bytes}",
            },
            b"",
        )
        new_loc = hdrs.get("location")
        if st in (200, 201):
            vid = str(json.loads(body.decode("utf-8")).get("id") or "")
            return "COMPLETED", total_bytes, new_loc, vid
        if st == 308:
            rng = hdrs.get("range", "")
            m = re.search(r"bytes=0-(\d+)", rng)
            acked = int(m.group(1)) + 1 if m else 0
            return "RESUME", acked, new_loc, ""
        raise YouTubeUnknownReconcileError(f"Probe returned HTTP {st}; manual reconciliation required")

    def _get_job(self, publish_job_id: str) -> dict[str, Any]:
        with _connect(self.data_dir) as conn:
            row = conn.execute("SELECT * FROM youtube_publish_jobs_v1 WHERE publish_job_id=?", (publish_job_id,)).fetchone()
        if row is None:
            raise KeyError(publish_job_id)
        return _row_to_job(row)

    def process_job(self, publish_job_id: str) -> dict[str, Any]:
        if hold := production_hold(self.data_dir, scope="publishing"):
            return hold
        job = self._get_job(publish_job_id)
        if job["status"] in ("DONE", "UNKNOWN_RECONCILE", "FAILED_PERMANENT"):
            return job

        if _is_local_only_artifact(job["source_job_id"], job["mp4_sha256"]):
            return {**job, "authorization_blocked": "This artifact is restricted to the local library"}

        def require_active() -> None:
            load_retired_versions().require_usable(job_id=job["source_job_id"], sha256=job["mp4_sha256"])

        try:
            require_active()
            if job["status"] == "UPLOADING" and not job["resumable_session_uri"]:
                return self._update_job(publish_job_id, status="UNKNOWN_RECONCILE", last_error="Missing resumable_session_uri")
            uploading = job["status"] in ("PENDING", "UPLOADING")
            media = open_film_input(Path(job["mp4_path"])) if uploading else nullcontext(None)
            with media as fh:
                if fh is not None:
                    retired = load_retired_versions()
                    try:
                        retired.check_file(fh, expected_sha256=job["mp4_sha256"])
                    except ValueError as exc:
                        return {**job, "authorization_blocked": str(exc)}
                    if os.fstat(fh.fileno()).st_size != job["total_bytes"]:
                        return {**job, "authorization_blocked": "File size differs from the queued upload"}
                return self._process_active_job(job, fh, require_active)
        except RetiredFilmError as exc:
            return {**self._get_job(publish_job_id), "authorization_blocked": str(exc)}

    def _process_active_job(
        self, job: dict[str, Any], fh: BinaryIO | None, require_active: Callable[[], None],
    ) -> dict[str, Any]:
        publish_job_id = job["publish_job_id"]
        require_active()
        token = self._ensure_access_token()

        if job["status"] == "PENDING":
            meta = {
                "snippet": {"title": job["title"], "description": job["description"]},
                "status": {
                    "privacyStatus": "private",
                    "selfDeclaredMadeForKids": bool(job["made_for_kids"]),
                    "containsSyntheticMedia": bool(job["contains_synthetic_media"]),
                },
            }
            meta_bytes = json.dumps(meta, ensure_ascii=False).encode("utf-8")
            require_active()
            st, hdrs, body = self.transport(
                "POST",
                YT_UPLOAD_URL,
                {
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=utf-8",
                    "X-Upload-Content-Length": str(job["total_bytes"]),
                    "X-Upload-Content-Type": "video/mp4",
                },
                meta_bytes,
            )
            if st == 403 and ("quotaExceeded" in body.decode("utf-8", errors="replace") or "uploadLimitExceeded" in body.decode("utf-8", errors="replace")):
                raise YouTubePublisherError("QUOTA_EXCEEDED")
            if st != 200 or not hdrs.get("location"):
                return self._update_job(publish_job_id, status="FAILED_RETRYABLE", retry_count=job["retry_count"] + 1, last_error=f"Init upload HTTP {st}")
            job = self._update_job(publish_job_id, status="UPLOADING", resumable_session_uri=hdrs["location"], uploaded_bytes=0)

        if job["status"] == "UPLOADING":
            session_uri = job["resumable_session_uri"]
            assert fh is not None
            total = job["total_bytes"]
            offset = int(job["uploaded_bytes"])
            if offset > 0:
                require_active()
                probe_state, acked, new_loc, vid = self._probe_resumable_session(session_uri, total, token)
                if new_loc:
                    session_uri = new_loc
                    job = self._update_job(publish_job_id, resumable_session_uri=session_uri)
                if probe_state == "COMPLETED":
                    job = self._update_job(publish_job_id, status="UPLOADED_PRIVATE", uploaded_bytes=total, youtube_video_id=vid)
                else:
                    offset = acked
            if job["status"] == "UPLOADING":
                fh.seek(offset)
                while offset < total:
                    chunk = fh.read(min(CHUNK_BYTES, total - offset))
                    end = offset + len(chunk) - 1
                    is_final = (end + 1 == total)
                    require_active()
                    try:
                        st, hdrs, body = self.transport(
                            "PUT",
                            session_uri,
                            {
                                "Authorization": f"Bearer {token}",
                                "Content-Length": str(len(chunk)),
                                "Content-Range": f"bytes {offset}-{end}/{total}",
                            },
                            chunk,
                        )
                    except Exception as exc:
                        if is_final:
                            require_active()
                            try:
                                probe_state, acked, _, vid = self._probe_resumable_session(session_uri, total, token)
                                if probe_state == "COMPLETED":
                                    job = self._update_job(publish_job_id, status="UPLOADED_PRIVATE", uploaded_bytes=total, youtube_video_id=vid)
                                    break
                            except YouTubeUnknownReconcileError:
                                pass
                            return self._update_job(publish_job_id, status="UNKNOWN_RECONCILE", last_error=f"Ambiguous final chunk: {exc}")
                        return self._update_job(publish_job_id, uploaded_bytes=offset, last_error=f"Chunk interrupted: {exc}")

                    if hdrs.get("location"):
                        session_uri = hdrs["location"]
                        self._update_job(publish_job_id, resumable_session_uri=session_uri)
                    if st == 308:
                        rng = hdrs.get("range", "")
                        m = re.search(r"bytes=0-(\d+)", rng)
                        offset = int(m.group(1)) + 1 if m else (end + 1)
                        fh.seek(offset)
                        job = self._update_job(publish_job_id, uploaded_bytes=offset)
                    elif st in (200, 201):
                        vid = str(json.loads(body.decode("utf-8")).get("id") or "")
                        job = self._update_job(publish_job_id, status="UPLOADED_PRIVATE", uploaded_bytes=total, youtube_video_id=vid)
                        break
                    elif st == 403 and "quotaExceeded" in body.decode("utf-8", errors="replace"):
                        raise YouTubePublisherError("QUOTA_EXCEEDED")
                    else:
                        return self._update_job(publish_job_id, status="UNKNOWN_RECONCILE", last_error=f"Unexpected upload HTTP {st}")

        if job["status"] == "UPLOADED_PRIVATE":
            vid = job["youtube_video_id"]
            require_active()
            st, _, body = self.transport(
                "GET",
                f"{YT_VIDEOS_URL}?part=status,processingDetails&id={vid}",
                {"Authorization": f"Bearer {token}"},
                b"",
            )
            if st != 200:
                return self._update_job(publish_job_id, last_error=f"Check processing HTTP {st}")
            items = json.loads(body.decode("utf-8")).get("items") or []
            proc_status = ((items[0].get("processingDetails") or {}).get("processingStatus") if items else "") or ""
            if proc_status != "succeeded":
                return self._update_job(publish_job_id, last_error=f"Processing status: {proc_status or 'unknown'}")

            if job["publish_mode"] == "private_only":
                job = self._update_job(publish_job_id, status="SCHEDULED")
            else:
                upd = {
                    "id": vid,
                    "status": {
                        "privacyStatus": "private",
                        "publishAt": job["scheduled_publish_at"],
                        "selfDeclaredMadeForKids": bool(job["made_for_kids"]),
                        "containsSyntheticMedia": bool(job["contains_synthetic_media"]),
                    },
                }
                require_active()
                st_u, _, body_u = self.transport(
                    "PUT",
                    f"{YT_VIDEOS_URL}?part=status",
                    {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
                    json.dumps(upd, ensure_ascii=False).encode("utf-8"),
                )
                if st_u != 200:
                    return self._update_job(publish_job_id, last_error=f"Schedule update HTTP {st_u}: {body_u.decode('utf-8', errors='replace')}")
                job = self._update_job(publish_job_id, status="SCHEDULED")

        if job["status"] == "SCHEDULED":
            if job["playlist_id"] and not job["playlist_item_id"]:
                pl_body = {
                    "snippet": {
                        "playlistId": job["playlist_id"],
                        "resourceId": {"kind": "youtube#video", "videoId": job["youtube_video_id"]},
                    }
                }
                require_active()
                st_p, _, body_p = self.transport(
                    "POST",
                    YT_PLAYLIST_ITEMS_URL,
                    {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
                    json.dumps(pl_body, ensure_ascii=False).encode("utf-8"),
                )
                if st_p != 200:
                    return self._update_job(publish_job_id, last_error=f"Playlist insert HTTP {st_p}")
                pl_id = str(json.loads(body_p.decode("utf-8")).get("id") or "")
                job = self._update_job(publish_job_id, playlist_item_id=pl_id)
            job = self._update_job(publish_job_id, status="DONE", last_error="")
        return job

    def run_publish_cycle(self) -> dict[str, Any]:
        if hold := production_hold(self.data_dir, scope="publishing"):
            return {**hold, "processed": [], "quota_exceeded": False, "low_stock": False}
        cfg = get_config(self.data_dir)
        if not cfg["enabled"]:
            return {"status": "PAUSED", "processed": [], "quota_exceeded": False, "low_stock": False}

        def active_jobs() -> list[dict[str, Any]]:
            retired = load_retired_versions()
            return [
                j for j in list_publish_jobs(self.data_dir)
                if not retired.contains(job_id=j["source_job_id"], sha256=j["mp4_sha256"])
            ]

        jobs = active_jobs()
        processed: list[dict[str, Any]] = []
        quota_exceeded = False
        eligible = [j for j in jobs if j["status"] in ("PENDING", "UPLOADING", "UPLOADED_PRIVATE", "SCHEDULED")]
        low_stock = len(eligible) < cfg["daily_limit"]

        # Track lowest incomplete episode per series to enforce strict episode order without blocking other series
        min_incomplete_by_series: dict[str, int] = {}
        for j in jobs:
            if j["status"] != "DONE":
                sid = j["series_id"]
                ep = int(j["episode_number"])
                if sid not in min_incomplete_by_series or ep < min_incomplete_by_series[sid]:
                    min_incomplete_by_series[sid] = ep

        ran_count = 0
        for j in eligible:
            if ran_count >= cfg["daily_limit"]:
                break
            if int(j["episode_number"]) > min_incomplete_by_series.get(j["series_id"], int(j["episode_number"])):
                continue
            try:
                out = self.process_job(j["publish_job_id"])
                processed.append(out)
                if not out.get("authorization_blocked"):
                    ran_count += 1
                if out["status"] == "DONE" or out.get("authorization_blocked") == "RETIRED_NEVER_REUSE":
                    # Update lowest incomplete for this series so next episode in same series can proceed if within daily_limit
                    rem = [
                        x["episode_number"]
                        for x in active_jobs()
                        if x["series_id"] == j["series_id"] and x["status"] != "DONE"
                    ]
                    if rem:
                        min_incomplete_by_series[j["series_id"]] = min(rem)
            except YouTubePublisherError as exc:
                if "QUOTA_EXCEEDED" in str(exc):
                    quota_exceeded = True
                    break
                raise
        return {
            "status": "QUOTA_EXCEEDED" if quota_exceeded else "OK",
            "processed": processed,
            "quota_exceeded": quota_exceeded,
            "low_stock": low_stock,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LS5 Minimal Necessary YouTube Publisher CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("status", "enqueue", "run", "pause", "resume", "auth"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, required=True)
    p_cfg = sub.add_parser("config")
    p_cfg.add_argument("--data-dir", type=Path, required=True)
    p_cfg.add_argument("--daily-limit", type=int)
    p_cfg.add_argument("--client-json", type=Path)

    args = parser.parse_args(argv)
    if args.cmd in {"enqueue", "run", "resume"} and (hold := production_hold(args.data_dir, scope="publishing")):
        print(json.dumps(hold, ensure_ascii=False))
        return 1
    pub = YouTubePublisher(args.data_dir)
    if args.cmd == "status":
        print(json.dumps({"config": get_config(args.data_dir), "jobs": list_publish_jobs(args.data_dir)}, ensure_ascii=False, indent=2))
    elif args.cmd == "pause":
        print(json.dumps(set_enabled(args.data_dir, False), ensure_ascii=False, indent=2))
    elif args.cmd == "resume":
        print(json.dumps(set_enabled(args.data_dir, True), ensure_ascii=False, indent=2))
    elif args.cmd == "enqueue":
        print(json.dumps(pub.enqueue_completed_episodes(), ensure_ascii=False, indent=2))
    elif args.cmd == "run":
        print(json.dumps(pub.run_publish_cycle(), ensure_ascii=False, indent=2))
    elif args.cmd == "auth":
        print(json.dumps(pub.authorize_desktop_oauth(), ensure_ascii=False, indent=2))
    elif args.cmd == "config":
        if args.client_json:
            pub.store_oauth_client(args.client_json.read_bytes())
        if args.daily_limit is not None:
            save_config(args.data_dir, {"daily_limit": args.daily_limit})
        print(json.dumps(get_config(args.data_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
