"""Local, single-work review UI over the existing shot and assembly commands."""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlencode, urlsplit

from clapperboard import assemble, audio_check, director_providers, director_receipts, external_budget, mesh, plan_fit, shot_review, subtitles, work
from clapperboard.produce import ProduceError

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
STUDIO_ART = {
    "studio-mark.png": "d6c762e9ca299267a53603c8e0c3a67c14506f8ef24f0f9de9fd2b862541a3c9",
    "empty-frame-matte.png": "182436ebd259b4bd87cfc71e58099abfdbc408521a4217a14a1ecb3f42e18b01",
    "empty-studio-still.png": "880753f7fc113e4901813a517fc847db33b6254a6e73b95d613f01d4cab5da6c",
    "error-leader-matte.png": "697023a7634988c0b47470bb414ddbe32cf0bc2c99a90a82b430e81a03bbff30",
}
ACTIONS = {"note": "儲存修改指示", "lock": "鎖定", "unlock": "解鎖", "adopt": "採納"}
STATUS = {"APPROVED": "可組片", "PENDING_REVIEW": "待審", "PENDING_RENDER": "待渲染",
          "PENDING_SOURCE": "來源不符", "RENDERING": "渲染中", "NO_TAKE": "無 take"}
ASSET_STATES = {"CANDIDATE": "候選", "DIRECTOR_ADOPTED": "導演已採納", "USER_ACCEPTED": "使用者已驗收"}
DELEGATE_LABELS = {
    "formatting": "整理輸出格式",
    "non_art_edit": "執行非美術編修",
    "prompt_conversion": "轉換生成提示詞",
    "retrieval": "檢索相關資料",
    "scene_plan": "規劃場景與分鏡",
    "structured_repair": "修復結構化輸出",
}
EXTERNAL_ROUTES = ("/external/provider", "/external/backend")
DATA_ERRORS = (ProduceError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def escape(value) -> str:
    return html.escape(str(value), quote=True)


FLASH_LABELS = {
    "note": "已記錄修改指示，鏡頭退回待修。",
    "annotation": "已記錄局部註記。",
    "adopt": "已儲存鏡頭採納。",
    "lock": "已鎖定鏡頭。",
    "unlock": "已解鎖鏡頭。",
    "/director": "已儲存主導演設定。",
    "/director/delegate": "已儲存導演委派。",
    "/external/provider": "已儲存外部服務設定。",
    "/art-review": "已儲存使用者覆審判決。",
    "/external/backend": "已儲存視覺後端設定。",
    "/workflow/save": "已儲存工作流版本。",
    "/workflow/restore": "已恢復工作流版本。",
    "/workflow/recipe": "已儲存工作流配方。",
}


def utc_stamp():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def clock(at):
    return f'<time datetime="{escape(at)}" class="mono">{escape(at.replace("T", " ").replace("+00:00", " UTC"))}</time>'


def flash_fields(token, action):
    value = f"{action}|{utc_stamp()}"
    signature = hmac.new(token.encode(), value.encode(), "sha256").hexdigest()
    return {"saved": value, "receipt": signature}


def flash_message(params, token):
    value = params.get("saved", "")
    action, _, at = value.partition("|")
    signature = params.get("receipt", "")
    if action not in FLASH_LABELS or not at or not re.fullmatch(r"[a-f0-9]{64}", signature):
        return ""
    if not hmac.compare_digest(signature, hmac.new(token.encode(), value.encode(), "sha256").hexdigest()):
        return ""
    return (f'<p class="notice tone-pass" role="status" data-flash>● {FLASH_LABELS[action]} '
            f'{clock(at)}</p>')


def project_path(path: Path) -> Path:
    expected = work.ROOT.resolve() / path.relative_to(work.ROOT)
    if path.resolve() != expected:
        raise ValueError("作品或 take 目錄含連結，無法在 Studio 開啟")
    return expected


def take_path(work_id: str, take: str) -> Path:
    return project_path(work.run_dir(work_id, take))


def take_names(work_id: str, legacy: bool) -> list[str]:
    root = project_path(work.ROOT / "runs" if legacy else work.ROOT / "runs" / "works" / work_id)
    if not root.is_dir():
        return []
    prefix = f"{work_id}-" if legacy else ""
    candidates = []
    for item in root.iterdir():
        if not item.name.startswith(prefix):
            continue
        name = item.name.removeprefix(prefix)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            continue
        try:
            run = take_path(work_id, name)
            if run.is_dir() and (run / "timeline.json").is_file():
                candidates.append((run.stat().st_mtime_ns, name))
        except (OSError, ValueError):
            continue
    return [name for _, name in sorted(candidates, reverse=True)]


def image_path(root: Path, relative: str) -> tuple[Path, str]:
    name = PurePosixPath(relative)
    if not relative or name.is_absolute() or ".." in name.parts or any(char in relative for char in "\\:\x00"):
        raise ValueError("Invalid image path")
    path = (root / name).resolve()
    media_type = IMAGE_TYPES.get(name.suffix.lower())
    if (not media_type or path.suffix.lower() not in IMAGE_TYPES
            or not path.is_relative_to(root) or not path.is_file()):
        raise ValueError("Image is outside this work or take, or does not exist")
    return path, media_type


def is_image(data: bytes, media_type: str) -> bool:
    if media_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    return data.startswith(b"RIFF") and data[8:12] == b"WEBP"


def still_frame(run: Path, config: dict, take: str, shot_id: str) -> dict:
    try:
        info, still = shot_review.evidence(run, config, shot_id)
        relative = still.relative_to(run).as_posix()
        image_path(run, relative)
    except DATA_ERRORS:
        return {}
    url = "/image?" + urlencode({"take": take, "path": relative, "v": info["sha256"]})
    return {"url": url, "frame": info["frame"], "sha256": info["sha256"]}


def review_events(run: Path, work_id: str, take: str, shot_id: str) -> list:
    path = shot_review.record_path(run, shot_id)
    if not path.is_file():
        return []
    record = json.loads(path.read_bytes())
    if (record.get("schema"), record.get("work"), record.get("take"), record.get("shot")) != (
        "clapperboard-shot-review/1", work_id, take, shot_id
    ):
        return []
    return record["events"]


def option(value: str, label: str, selected: str) -> str:
    flag = " selected" if value == selected else ""
    return f'<option value="{escape(value)}"{flag}>{escape(label)}</option>'


def hidden(fields: dict) -> str:
    return "".join(f'<input type="hidden" name="{escape(key)}" value="{escape(value)}">'
                   for key, value in fields.items())


def external_panel(work_id: str, spec: dict, fields: dict) -> str:
    heading = '<section class="panel"><h2>外部服務與額度</h2>'
    try:
        status = external_budget.status(work_id)
        backend = external_budget.visual_backend(spec)
    except DATA_ERRORS:
        return heading + '<p role="status">無法讀取外部服務設定或用量。</p></section>'

    forms = []
    for provider, name, data in (
        ("deepseek", "DeepSeek", "提示詞、作品文字及該模型支援的參考影像"),
        ("comfy-cloud", "Comfy Cloud", "提示詞、工作流程與提交所需的參考素材"),
    ):
        entry = status[provider]
        available = "金鑰已設定" if entry["available"] else "尚未設定金鑰"
        enabled = "已啟用" if entry["enabled"] else "尚未啟用"
        enabled_checked = " checked" if entry["enabled"] else ""
        transfer_checked = " checked" if entry["allow_transfer"] else ""
        currency = escape(entry["currency"])
        job_limit = ""
        readiness = '<p class="muted">用量依供應者回報的 token 與尖峰費率估算。</p>'
        if provider == "comfy-cloud":
            job_limit = (
                f'<label>單次工作預算（{currency}）<input type="number" name="max_job_credits"'
                f' min="0" step="any" required value="{escape(entry["max_job_credits"])}"></label>'
            )
            readiness = '<p class="muted">等待 Comfy Cloud 支援可驗證的單次費用上限。雲端提交目前停用。</p>'
        forms.append(f"""
<form class="external-provider" method="post" action="/external/provider">
{hidden(fields | {"provider": provider})}
<h3>{name}</h3><p class="muted">{enabled} · {available}</p>
{readiness}
<p>本作品已用 {escape(entry['work_used'])} {currency}
 · 今日（UTC）已用 {escape(entry['day_used'])} {currency}（所有作品）</p>
<p class="muted">本作品保留 {escape(entry['work_reserved'])} {currency}
 · 每日額度保留 {escape(entry['day_reserved'])} {currency}</p>
<div class="toolbar">
<label>作品額度（{currency}）<input type="number" name="work_limit" min="0" step="any" required
 value="{escape(entry['work_limit'])}"></label>
<label>每日額度（{currency}）<input type="number" name="day_limit" min="0" step="any" required
 value="{escape(entry['day_limit'])}"></label>
{job_limit}
</div>
<div class="toolbar">
<label class="checkbox"><input type="checkbox" name="enabled" value="1"{enabled_checked}>啟用 {name}</label>
<label class="checkbox"><input type="checkbox" name="allow_transfer" value="1"{transfer_checked}>
允許將本作品的{data}傳給 {name}</label>
<button>儲存 {name} 設定</button>
</div></form>""")
    backend_options = option("local", "本機", backend) + option("comfy-cloud", "Comfy Cloud", backend)
    return heading + f"""
<form class="toolbar" method="post" action="/external/backend">
{hidden(fields)}
<label>視覺後端<select name="backend">{backend_options}</select></label>
<button>儲存視覺後端</button></form>
{"".join(forms)}</section>"""


def figure(label: str, src: str, media_label: str = "代表幀") -> str:
    if src:
        content = f'<a href="{escape(src)}"><img src="{escape(src)}" alt="{escape(label)}的{escape(media_label)}"></a>'
    else:
        content = f'<div class="placeholder">尚無已驗證{escape(media_label)}</div>'
    return f'<figure>{content}<figcaption>{escape(label)}</figcaption></figure>'


def asset_panel(work_id: str) -> str:
    records = mesh.assets(work_id)
    if not records:
        return ""
    by_id = {asset["id"]: asset for asset in records}
    cards = []
    for asset in records:
        asset_id = asset["id"]
        state = ASSET_STATES[asset["state"]]
        label = f"{asset_id} · {state}"
        preview = "/asset-preview?" + urlencode({"id": asset_id}) if asset["preview"] else ""
        source_id = asset.get("source_id")
        source = by_id.get(source_id) if isinstance(source_id, str) else None
        if preview and source and source is not asset and source["preview"]:
            source_url = "/asset-preview?" + urlencode({"id": source["id"]})
            before = figure(f"處理前 · {source['id']}", source_url, "預覽圖")
            after = figure(f"處理後 · {label}", preview, "預覽圖")
            cards.append(f'<div class="frames asset-comparison">{before}{after}</div>')
        else:
            cards.append(figure(label, preview, "預覽圖"))
    return f'<section class="panel"><h2>3D 資產</h2><div class="frames">{"".join(cards)}</div></section>'


def adopted_takes(work_id: str, take: str, names: list[str], shots: list[dict], current) -> dict:
    choices = {shot["id"]: [] for shot in shots}
    for name in names:
        try:
            run = take_path(work_id, name)
            records = [shot for shot in choices if shot_review.record_path(run, shot).is_file()]
            if not records:
                continue
            config = current[1] if name == take and current else shot_review.configuration(run)
        except DATA_ERRORS:
            continue
        for shot in records:
            try:
                if shot_review.accepted(run, config, work_id, name, shot):
                    choices[shot].append(name)
            except DATA_ERRORS:
                continue
    return choices


ASSEMBLY_TONES = {"APPROVED": "pass", "PENDING_REVIEW": "warn", "PENDING_RENDER": "missing",
                  "PENDING_SOURCE": "fail", "RENDERING": "warn", "NO_TAKE": "missing"}


STATUS_MARK = {"pass": "●", "warn": "▲", "fail": "✕", "lock": "◆", "missing": "◇"}


def badge(label, tone):
    return (f'<span class="pill tone-{tone}"><span aria-hidden="true">{STATUS_MARK[tone]}</span> '
            f'{escape(label)}</span>')


def assembly_issue(issue):
    translations = {
        "Adopt the verified pilot frame with shot-review --adopt": "請先採納此鏡的已驗證代表幀。",
        "Shot duration, fps and resolution must match the base cut": "鏡頭時長、幀率與解析度須與基準 take 一致。",
        "Take has no pilot; run pilot first": "此 take 尚未試拍，請先執行 pilot。",
    }
    if match := re.fullmatch(r"Frame (\d+) did not match its verified render evidence", str(issue)):
        return f"第 {match[1]} 幀與已驗證的渲染證據不符。"
    return translations.get(issue, issue)


def assembly_timeline(report):
    timed = []
    for shot in report["shots"]:
        bounds = shot.get("range") or {}
        start, end = bounds.get("in"), bounds.get("out")
        if type(start) is int and type(end) is int and 0 <= start < end:
            timed.append((shot, start, end))
    if not timed:
        return '<p class="muted">尚無可顯示的組片幀段。</p>'
    total = max(end for _, _, end in timed)
    clips = []
    for shot, start, end in timed:
        shot_id = escape(shot["id"])
        status = STATUS.get(shot["status"], shot["status"])
        tone = ASSEMBLY_TONES.get(shot["status"], "missing")
        label = f'{shot_id} · [{start}, {end}) · {escape(status)}'
        clips.append(f'<a class="clip tone-{tone}" href="#shot-{shot_id}" title="{label}"'
                     f' aria-label="{label}" style="left:{start / total:.8%};width:{(end-start) / total:.8%}">'
                     f'<span aria-hidden="true">{STATUS_MARK[tone]}</span> {shot_id} <span>[{start}, {end})</span></a>')
    audio = report.get("audio_tracks") or []
    captions = report.get("subtitles")
    audio_text = f"{len(audio)} 軌已掛載" if audio else "未掛載音軌"
    subtitle_text = f'{captions["cue_count"]} 句已掛載' if captions else "未掛載字幕"
    graphic = report.get("motion_graphic")
    graphic_lane = ""
    if graphic:
        label = (f'已設定 · [{graphic["start"]}, {graphic["end"]}) 幀'
                 if graphic["status"] == "CONFIGURED" else "等待可核對的圖版")
        graphic_lane = f'<div class="timeline-lane">動態圖形 · {label}</div>'
    return (f'<div class="timeline" aria-label="組片時間軸"><div class="timeline-meta">'
            f'<strong>視覺時間軸 · 本次組片設定</strong><span class="mono">0 – {total} 幀</span></div>'
            f'<div class="video-track">{"".join(clips)}</div><div class="timeline-lane">音訊 · {audio_text}</div>'
            f'<div class="timeline-lane">字幕 · {subtitle_text}</div>{graphic_lane}</div>')


def assembly_panel(work_id: str, take: str, choices: dict, selected: dict, state: dict) -> str:
    try:
        report, _, _ = (assemble.prepare_shots(work_id, take, None, None, shot_takes=selected)
                        if take else assemble.prepare(work_id))
        timeline = assembly_timeline(report)
        rows = []
        for row in report["shots"]:
            gaps = row.get("issues", []) or ([row["issue"]] if row.get("issue") else [])
            status = row["status"]
            shot_id = escape(row.get("id") or "")
            name = f'<a href="#shot-{shot_id}">{shot_id}</a>' if shot_id else "未命名鏡頭"
            tone = ASSEMBLY_TONES.get(status, "missing")
            rows.append(f'<li><strong class="mono">{name}</strong><span class="mono">{escape(row.get("take") or "")}</span>'
                        f'{badge(STATUS.get(status, status), tone)}'
                        f'<span>{escape("、".join(assembly_issue(gap) for gap in gaps))}</span></li>')
        rows.extend(f'<li>{escape(issue)}</li>' for issue in report.get("issues", []))
        heading = "組片就緒" if report["ready"] else "組片缺口"
    except DATA_ERRORS as exc:
        heading, rows = "組片缺口", [f"<li>{escape(exc)}</li>"]
        timeline = '<p class="muted">尚無可顯示的組片幀段。</p>'
    controls = []
    for shot, names in choices.items():
        chosen = selected.get(shot, "")
        label = f"基準 take · {take}" + ("（待採納）" if take not in names else "")
        options = option("", label, chosen)
        if chosen and chosen not in names:
            options += option(chosen, f"{chosen}（採納已失效）", chosen)
        options += "".join(option(name, name, chosen) for name in names if name != take)
        controls.append(f'<label>{escape(shot)}<select name="shot.{escape(shot)}">{options}</select></label>')
    picker = ""
    if controls:
        picker = (f'<form class="toolbar" method="get" action="/">{hidden(state)}'
                  f'{"".join(controls)}<button>更新組片缺口</button></form>')
    command = ""
    if take:
        overrides = "".join(f" --shot-take {shot}={name}" for shot, name in selected.items())
        line = f"python -m clapperboard assemble {work_id} --take {take}{overrides}"
        command = (f'<details><summary>查看組片命令</summary><div class="command">'
                   f'<code>{escape(line)}</code><button type="button" data-copy>複製</button></div></details>')
    return (f'<section class="panel" id="assembly" tabindex="-1"><h2>{heading}</h2>{timeline}{picker}'
            f'<ul class="gaps">{"".join(rows)}</ul>{command}</section>')


def audio_catalog(work_id: str) -> dict:
    """List existing cut versions and conventional preview files for this work."""
    directory = project_path(work.manifest_path(work_id).parent)
    assembly = project_path(work.ROOT / "runs" / "works" / work_id / "assembly")
    candidates = [("work", directory)]
    if assembly.is_dir():
        candidates += [(item.name, item) for item in sorted(assembly.iterdir(), reverse=True)
                       if re.fullmatch(r"[a-f0-9]{64}", item.name) and item.is_dir() and not item.is_symlink()]
    results = {}

    def existing(root, name):
        path = root / name
        return path if path.resolve() == path and path.is_file() else None

    def preview(root):
        return next((path for name in ("preview.wav", "audio-preview.wav", "cut-preview.wav")
                     if (path := existing(root, name))), None)

    for key, root in candidates:
        if root.resolve() != root:
            continue
        cut = existing(root, "cut.json")
        audio_preview = preview(root)
        versions = root / "cut.edit"
        if versions.is_dir() and versions.resolve() == versions:
            for version in sorted(versions.iterdir(), reverse=True):
                if not re.fullmatch(r"[a-f0-9]{64}", version.name) or version.resolve() != version:
                    continue
                version_preview = preview(version)
                audio_preview = audio_preview or version_preview
                if film := existing(version, "video.mp4"):
                    results[f"{key}/{version.name}"] = (film, cut, version_preview or film)
        if cut:
            results[f"{key}/cut"] = (cut, None, audio_preview)
        if audio_preview and not cut:
            results[f"{key}/preview"] = (audio_preview, None, audio_preview)
        if film := existing(root, "video.mp4"):
            results[f"{key}/video"] = (film, cut, audio_preview or film)
    return results


def audio_metrics(goals, report=None):
    report = report or {}
    duck = report.get("ducking", {})
    low, high, ceiling = (float(goals[key]) for key in ("lufs_min", "lufs_max", "peak_max"))
    lufs = report.get("integrated_lufs")
    peak = report.get("true_peak_dbtp")
    values = [
        ("整體響度 LUFS", lufs, f"{low:g} 至 {high:g} LUFS", low <= lufs <= high if lufs is not None else None),
        ("真峰值 dBTP", peak, f"≤ {ceiling:g} dBTP", peak <= ceiling if peak is not None else None),
        ("對白壓低 dB", duck.get("relative_attenuation_db"), "依可對齊的音樂／對白計算", None),
    ]
    cards = []
    for label, value, threshold, passed in values:
        if value is None:
            state = badge("未量測", "missing")
        elif passed is None:
            state = badge("已量測", "pass")
        else:
            state = badge("合格", "pass") if passed else badge("超出門檻", "fail")
        display = "—" if value is None else f"{value:.2f}"
        cards.append(f'<div><dt>{label}</dt><dd><strong class="mono">{display}</strong>{state}</dd>'
                     f'<dd class="muted">{threshold}</dd></div>')
    return f'<dl class="metrics">{"".join(cards)}</dl>'


def subtitle_panel(work_id, directory, locked, take, cut_path=None):
    command = f"python -m clapperboard assemble {work_id}"
    if take:
        command += f" --take {take}"
    command += " --subtitles subtitles.srt"
    attachment = ""
    try:
        entry = json.loads(cut_path.read_bytes()).get("subtitles") if cut_path else None
        source = subtitles.discover(directory, entry.get("source") if entry else None)
        if source is None:
            body = ('<p>尚未偵測到 SRT 或 WebVTT 字幕。</p><div class="command">'
                    f'<code>{escape(command)}</code><button type="button" data-copy>複製</button></div>')
        else:
            if not source.is_relative_to(directory):
                raise ValueError("字幕來源超出作品資料夾。")
            track = subtitles.load(source, locked["fps"], locked["frames"])
            if entry:
                if entry["sha256"] != track.sha256:
                    raise ValueError("字幕已變更，與所選剪輯表的雜湊不符。")
                modes = [label for key, label in (("sidecar", "外掛"), ("soft", "軟字幕"), ("burn_in", "燒錄"))
                         if entry.get(key) is True]
                attachment = "所選剪輯表 · " + ("／".join(modes) if modes else "未指定輸出模式")
            else:
                attachment = "已偵測來源 · 尚未選取含字幕的剪輯表"
            rows = "".join(
                f'<tr><td class="mono">{subtitle_time(cue.start_ms)}</td>'
                f'<td class="mono">{subtitle_time(cue.end_ms)}</td><td>{escape(cue.text)}</td></tr>'
                for cue in track.cues
            )
            body = (f'<p><strong>{escape(source.name)}</strong> · {attachment} · {len(track.cues)} 句</p>'
                    '<details><summary>查看時間碼句表</summary><table class="cue-table">'
                    f'<thead><tr><th>開始</th><th>結束</th><th>字幕</th></tr></thead><tbody>{rows}</tbody></table></details>')
    except DATA_ERRORS as exc:
        body = f'<p class="notice tone-warn" role="status">▲ 無法檢視字幕 · {escape(exc)}</p>'
    return f'<section id="subtitles" class="panel"><h2>字幕狀態</h2>{body}</section>'


def subtitle_time(milliseconds):
    seconds, ms = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}"


def sound_status(work_id):
    from clapperboard import sound

    rows = sound.list_runs(work_id)
    if not rows:
        return ""
    lines = "".join(
        f'<li>{escape(row["run"])} · {escape(row["status"])}'
        f'{(" · " + escape(str(row["output"]["duration_seconds"])) + " s") if row["status"] == "OUTPUT_PRODUCED" else ""}'
        f'{(" · " + escape(row["reason"])) if row.get("reason") else ""}</li>'
        for row in rows
    )
    return f'<section class="panel"><h2>本機聲音生成</h2><ul>{lines}</ul></section>'


def audio_panel(work_id: str, params: dict, state: dict, selected: dict, takes: list[str], catalog: dict) -> str:
    if not catalog:
        return ('<section class="panel studio-empty" id="audio-check"><h2>音訊檢查</h2>'
                '<p>尚無既有剪輯表或音訊預覽。</p></section>')
    choice = params.get("audio", "")
    options = option("", "選擇既有版本", choice)
    for key, (path, _, _) in catalog.items():
        version, edition = key.split("/")
        label = f"{path.name} · {version[:10]}"
        if len(edition) == 64:
            label += f" / {edition[:8]}"
        options += option(key, label, choice)
    goals = {key: params.get(key, str(value))
             for key, value in zip(("lufs_min", "lufs_max", "peak_max"), audio_check.TARGET)}
    labels = {"lufs_min": "最低 LUFS", "lufs_max": "最高 LUFS", "peak_max": "真峰值上限 dBTP"}
    inputs = "".join(f'<label>{labels[key]}<input type="number" step="0.1" name="{key}"'
                     f' value="{escape(value)}" required></label>' for key, value in goals.items())
    form = (f'<form class="toolbar" method="get" action="/">{hidden(state | {f"shot.{k}": v for k, v in selected.items()})}'
            f'<label>來源<select name="audio">{options}</select></label>{inputs}<button>量測音訊</button></form>')
    body = ""
    report = None
    if choice in catalog:
        path, cut, player = catalog[choice]
        if player:
            url = "/audio?" + urlencode({"audio": choice})
            body += f'<div class="audio-well"><audio controls preload="none" src="{escape(url)}">音訊預覽</audio></div>'
        try:
            roots = [project_path(work.manifest_path(work_id).parent),
                     project_path(work.ROOT / "runs" / "works" / work_id / "assembly")]
            from clapperboard.sound import directory as sound_directory
            roots.append(sound_directory(work_id))
            roots.extend(take_path(work_id, name) for name in takes)

            def confined(file):
                resolved = file.resolve()
                if not any(resolved.is_relative_to(root) for root in roots):
                    raise ValueError(f"音訊來源超出作品範圍：{file.name}")
                return resolved

            report = audio_check.measure(path, cut=cut, targets=tuple(map(float, goals.values())), resolve=confined)
            duck = report["ducking"]
            basis = "成片解碼" if report["basis"] == "decoded_delivery" else "編碼前 cut 混音"
            body += f'<p>{basis} · 自動檢核 · {clock(utc_stamp())}</p>'
            if duck["status"] == "measured":
                body += (f'<p class="muted">對白時音樂 {duck["dialogue"]["music_dbfs"]} dBFS · '
                         f'無對白時音樂 {duck["non_dialogue"]["music_dbfs"]} dBFS · '
                         f'差值 {duck["music_difference_db"]} dB</p>')
            else:
                body += f'<p class="muted">{escape(duck.get("reason", "對白與無對白的有效音樂區間不足"))}</p>'
            body += "".join(f'<p class="notice tone-warn" role="status">▲ {escape(warning)}</p>'
                            for warning in report["warnings"])
        except DATA_ERRORS as exc:
            body += f'<p class="notice tone-fail" role="status">✕ {escape(exc)}</p>'
    else:
        body = '<p class="muted">選取一個既有版本以量測音訊。</p>'
    try:
        metrics = audio_metrics(goals, report)
    except (TypeError, ValueError):
        metrics = '<p class="notice tone-warn" role="status">▲ 請輸入有效的量測門檻。</p>'
    return f'<section class="panel" id="audio-check"><h2>音訊檢查</h2>{form}{metrics}{body}</section>'


def shot_figure(shot_id, role, take, still):
    label = f"{role} · {take}" if take else role
    variant = "current" if role == "目前" else "previous"
    if still:
        url = escape(still["url"])
        alt = escape(f"{shot_id} · {label} · 代表幀")
        content = f'<a href="{url}"><img src="{url}" alt="{alt}"></a>'
        metadata = f' · 幀 {still["frame"]} · SHA-256 {escape(still["sha256"][:8])}'
    else:
        content = (f'<div class="placeholder" role="img" aria-label="{escape(shot_id)} · '
                   f'{escape(label)} · 尚無已驗證代表幀">尚無已驗證代表幀</div>')
        metadata = ""
    return (f'<figure class="{variant}">{content}'
            f'<figcaption class="mono">{escape(label)}{metadata}</figcaption></figure>')


def filmstrip_tile(shot, src, fps, locked, accepted):
    shot_id = escape(shot["id"])
    start, end = shot.get("start_frame"), shot.get("end_frame")
    timing = "時間未定"
    if type(start) is int and type(end) is int and 0 <= start <= end and fps > 0:
        timing = f"[{start}, {end + 1}) · {(end + 1 - start) / fps:.2f} 秒"
    media = (f'<img src="{escape(src)}" alt="" loading="lazy">' if src else
             '<span class="thumbnail missing" role="img" aria-label="缺少代表幀">缺幀</span>')
    status, label = ("lock", "◆ 已鎖定") if locked else (
        ("pass", "● 已採納") if accepted else ("warn", "▲ 待審"))
    return (f'<a class="tile" href="#shot-{shot_id}">{media}<strong class="mono">{shot_id}</strong>'
            f'<span class="mono tile-time">{timing}</span><span class="tone-{status}">{label}</span></a>')


def review_history(events, accepted):
    if not events:
        return '<p class="muted">此 take 尚無審閱紀錄。</p>'

    def event_line(event, *, include_note=True):
        labels = {"note": "退回待修", "annotation": "局部註記", "adopt": "採納", "lock": "鎖定", "unlock": "解鎖"}
        label = labels.get(event["action"], event["action"])
        at = escape(event["at"])
        scope = event.get("scope")
        target = f' · 幀 [{scope["in"]}, {scope["out"]})' if scope else ""
        if scope and "region" in scope:
            target += " · 區域 " + ", ".join(f"{value:.1%}" for value in scope["region"])
        return (f'<strong>{escape(label)}</strong> · {escape(event["by"])} · '
                f'<time datetime="{at}">{at}</time>{target}'
                + (f'<p>{escape(event["note"])}</p>' if include_note and event.get("note") else ""))

    latest = accepted["decision"] if accepted else events[-1]
    rows = "".join(f'<li>{event_line(event)}</li>' for event in reversed(events))
    return (f'<div class="review-history"><p>審閱紀錄 · {event_line(latest, include_note=False)}</p>'
            f'<details><summary>查看歷程（{len(events)}）</summary><ol>{rows}</ol></details></div>')


def shot_card(work_id, shot, description, current, previous, take, compare, token, reviewer, selected, fps):
    shot_id = shot["id"]
    before, after = {}, {}
    events = []
    state = issue = form = history = ""
    character_reports = []
    locked = False
    accepted = None
    if current:
        run, config = current
        after = still_frame(run, config, take, shot_id)
        if previous:
            before = still_frame(*previous, compare, shot_id)
        try:
            shot_review.assert_unlocked(work_id, shot_id, shot.get("plan_sha256"))
        except ProduceError:
            locked = True
        try:
            accepted = shot_review.accepted(run, config, work_id, take, shot_id)
            events = review_events(run, work_id, take, shot_id)
            if after:
                diagnostics = shot_review.shot_diagnostics(run, config, shot_id)
                issue = "".join(f'<p class="notice tone-warn" role="status">▲ 動態構圖 · 自動檢核 · {escape(message)}</p>'
                                for message in diagnostics.get("warnings", []))
                if reference := diagnostics.get("reference_motion"):
                    analysis = reference["analysis"]
                    review = reference["vision"]
                    summary = review["result"]["summary"] if review["status"] == "REVIEWED" else "未經視覺模型判讀"
                    issue += (f'<p class="notice" role="status">參考運動 · {analysis["valid_pairs"]} 對幀 · '
                              f'{escape(summary)}</p>')
                character_reports = diagnostics.get("character_consistency", [])
        except DATA_ERRORS as exc:
            accepted = None
            issue = f'<p class="notice tone-fail" role="status">✕ {escape(exc)}</p>'
        state = (badge("已鎖定", "lock") if locked else '<span class="pill">未鎖定</span>')
        state += badge("已採納", "pass") if accepted else badge("待採納", "warn")
        history = review_history(events, accepted)
        if after:
            fields = ({"token": token, "take": take, "compare": compare, "shot": shot_id,
                       "review_compare": compare if before else ""}
                      | {f"shot.{key}": name for key, name in selected.items()})
            labels = {"note": "記錄修改指示",
                      "adopt": "更新採納" if accepted else "採納此鏡"}
            actions = ("unlock",) if locked else ("note", "lock", "adopt")
            buttons = "".join(
                f'<button name="action" value="{action}"'
                f' class="{"primary" if action == "adopt" and not accepted else ""}">'
                f'{labels.get(action, ACTIONS[action])}</button>' for action in actions
            )
            note_field = (
                '<p class="muted">先解鎖此鏡，再調整採納或記錄退修。</p>' if locked else
                '<label>新修改指示<textarea name="note" rows="2" maxlength="4000"'
                ' placeholder="輸入景別、構圖或動作調整"></textarea></label>'
                '<details><summary>指定註記的幀與區域</summary>'
                '<label>起點幀<input name="note_in" type="number" min="0"></label>'
                '<label>終點幀（不含）<input name="note_out" type="number" min="1"></label>'
                '<label>選填畫面範圍 X,Y,W,H（0–1）<input name="note_region"></label></details>'
            )
            form = f"""
<form method="post" action="/review">
{hidden(fields)}
{note_field}
<div class="actions"><label class="reviewer-local">審閱者<input name="reviewer" required maxlength="120"
value="{escape(reviewer)}" autocomplete="name"></label>{buttons}</div>
</form>
"""
    if not current:
        from clapperboard import character_consistency

        try:
            candidate = character_consistency.candidate_report(work_id, shot_id)
            if candidate:
                character_reports = candidate["character_consistency"]
                if candidate["usage"] == "TEST_ONLY":
                    issue += '<p class="muted">TEST_ONLY</p>'
        except DATA_ERRORS as exc:
            issue += f'<p class="muted">{escape(exc)}</p>'
    for report in character_reports:
        character = escape(report["anchor"])
        if report["status"] == "REVIEWED":
            items = "".join(f'<li>{escape(label)} · {escape(row["verdict"])} · {escape(row["evidence"])}</li>'
                            for label, row in report["facets"].items())
            issue += f'<details><summary>角色連戲 · {character} · 自動檢核資料</summary><ul>{items}</ul></details>'
        else:
            issue += f'<p class="notice tone-warn" role="status">▲ 角色連戲 · {character} · 自動檢核 · 未審閱 · {escape(report["reason"])}</p>'
    if issue or character_reports:
        issue += f'<p class="muted">檢閱時間 · {clock(utc_stamp())}</p>'
    images = shot_figure(shot_id, "前版", compare, before) + shot_figure(shot_id, "目前", take, after)
    controls = ""
    if before or after:
        overlay = '<button type="button" data-ab aria-pressed="false">A/B 疊圖</button>' if before and after else ""
        controls = (f'<div class="compare-tools" hidden>{overlay}'
                    '<button type="button" data-lightbox>1:1 燈箱</button>'
                    '<label data-wipe-control hidden>目前畫面比例<input type="range" min="0" max="100"'
                    ' value="50" aria-label="目前畫面比例"></label></div>')
    else:
        command = f"python -m clapperboard pilot {work_id} --take {take or 'take-001'}"
        controls = ('<p class="muted">目前與對照皆無已驗證的代表幀。可先產生試拍，再重新載入。</p>'
                    f'<div class="command"><code>{escape(command)}</code>'
                    '<button type="button" data-copy>複製</button></div>')
    if locked and not after:
        controls += '<p class="notice tone-warn">▲ 恢復目前 take 的已驗證代表幀後，才可解鎖此鏡。</p>'
    empty = "" if before or after else " compact"
    card = f"""
<article class="shot panel" id="shot-{escape(shot_id)}" tabindex="-1">
<header><h2>{escape(shot_id)}</h2><div class="pills">{state}</div></header>
{f'<p>{escape(description)}</p>' if description else ''}
<div class="frames shot-frames{empty}">{images}</div>{controls}{issue}{history}{form}
</article>"""
    return card, filmstrip_tile(shot, after.get("url"), fps, locked, accepted)


STYLE = """
:root, [data-theme="dark"] {
  color-scheme: dark;
  /* Surfaces — achromatic charcoal so film color judgment never shifts */
  --bg-canvas: #0E0F11;
  --bg-surface: #16171A;
  --bg-elevated: #1F2125;
  --bg-control: #121316;
  --bg-well: #090A0C;
  /* Borders — interactive control border >= 3:1 contrast */
  --border-subtle: #2A2D33;
  --border-control: #697281;
  --border-active: #E8C16D;
  /* Ink — all pairs >= WCAG AA 4.5:1 */
  --ink-primary: #F3F2EE;
  --ink-secondary: #B5B8C0;
  --ink-muted: #8E939E;
  --ink-on-accent: #181308;
  /* Brand & Semantic Status */
  --accent: #E8C16D;
  --accent-hover: #F2D28B;
  --accent-soft: rgba(232, 193, 109, 0.14);
  --status-pass: #6EE0A0;
  --status-pass-bg: rgba(110, 224, 160, 0.13);
  --status-warn: #F0B454;
  --status-warn-bg: rgba(240, 180, 84, 0.14);
  --status-fail: #F27970;
  --status-fail-bg: rgba(242, 121, 112, 0.14);
  --status-lock: #9BB6E8;
  --status-lock-bg: rgba(155, 182, 232, 0.14);
  /* Typography */
  --font-sans: "Inter", "Noto Sans TC", "Microsoft JhengHei UI", system-ui, sans-serif;
  --font-mono: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
  --text-xs: 12px;
  --text-sm: 13px;
  --text-base: 14px;
  --text-lg: 17px;
  --text-xl: clamp(22px, 2.4vw, 30px);
  /* Layout, Spacing, Radius, Elevation, Motion */
  --container-max: 1360px;
  --space-1: 4px;
  --space-2: 8px;
  --space-3: 12px;
  --space-4: 16px;
  --space-6: 24px;
  --space-8: 32px;
  --radius-frame: 5px;
  --radius-control: 7px;
  --radius-panel: 12px;
  --radius-pill: 999px;
  --shadow-bar: 0 6px 20px rgba(0, 0, 0, 0.45);
  --shadow-card: 0 1px 0 rgba(255, 255, 255, 0.03) inset;
  --focus-ring: 0 0 0 2px #0E0F11, 0 0 0 4px #E8C16D;
  --ease-ui: cubic-bezier(0.2, 0, 0, 1);
  --dur-fast: 120ms;
  --dur-mid: 180ms;
}

[data-theme="light"] {
  color-scheme: light;
  --bg-canvas: #F4F2EC;
  --bg-surface: #FFFFFF;
  --bg-elevated: #EAE6DC;
  --bg-control: #FFFFFF;
  --bg-well: #141518; /* Keep dark cinema matte around frames in light mode */
  --border-subtle: #DCD7CC;
  --border-control: #827E74;
  --border-active: #855807;
  --ink-primary: #18181A;
  --ink-secondary: #48494F;
  --ink-muted: #5C5E66;
  --ink-on-accent: #FFFFFF;
  --accent: #855807;
  --accent-hover: #734C04;
  --accent-soft: rgba(143, 96, 8, 0.11);
  --status-pass: #166B3F;
  --status-pass-bg: rgba(22, 107, 63, 0.10);
  --status-warn: #784500;
  --status-warn-bg: rgba(148, 86, 0, 0.10);
  --status-fail: #B42318;
  --status-fail-bg: rgba(180, 35, 24, 0.10);
  --status-lock: #27539E;
  --status-lock-bg: rgba(39, 83, 158, 0.10);
  --shadow-bar: 0 4px 14px rgba(24, 24, 26, 0.08);
  --shadow-card: 0 1px 2px rgba(24, 24, 26, 0.05);
  --focus-ring: 0 0 0 2px #F4F2EC, 0 0 0 4px #855807;
}
[hidden]{display:none!important}*{box-sizing:border-box}body{margin:0;background:var(--bg-canvas);color:var(--ink-primary);
font:var(--text-base)/1.5 var(--font-sans)}main{max-width:var(--container-max);margin:auto;padding:var(--space-6) var(--space-4) 72px}
h1,h2,p,ul,figure{margin:0}h1{font-size:var(--text-xl);line-height:1.1;overflow-wrap:anywhere}
h2{font-size:var(--text-lg)}a{color:var(--accent)}.brand{color:var(--accent);font-weight:650;margin-bottom:6px}
.toolbar,.actions,.pills,.shot header,.command{display:flex;gap:var(--space-3);flex-wrap:wrap;align-items:center}
.toolbar{margin:var(--space-4) 0}.actions{margin-top:var(--space-3);align-items:end}.shot header{justify-content:space-between}
.panel{border:1px solid var(--border-subtle);border-radius:var(--radius-panel);background:var(--bg-surface);padding:var(--space-4);margin-bottom:var(--space-4);box-shadow:var(--shadow-card)}
.shot p,.shot form,.frames,.gaps{margin-top:var(--space-3)}.frames{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--space-3)}
.asset-comparison{grid-column:1/-1;margin-top:0}
figure{overflow:hidden;border:1px solid var(--border-subtle);border-radius:var(--radius-frame);background:var(--bg-well)}
figure img,.placeholder{display:block;width:100%;aspect-ratio:16/9;object-fit:contain}
.placeholder{display:grid;place-items:center;color:var(--ink-secondary);padding:8px;text-align:center}
figcaption{padding:6px 10px;color:var(--ink-secondary);overflow-wrap:anywhere}.muted,.gaps span:last-child{color:var(--ink-secondary)}
.gaps{list-style:none;padding:0}.gaps li{display:flex;gap:12px;flex-wrap:wrap;padding:7px 0;border-top:1px solid var(--border-subtle)}
.pill{border:1px solid var(--border-subtle);padding:2px 8px;border-radius:var(--radius-pill);color:var(--ink-secondary);font-size:var(--text-sm)}
.good{color:var(--status-pass)}label{display:grid;gap:4px;color:var(--ink-secondary)}
button,select,input,textarea{font:inherit;border:1px solid var(--border-control);border-radius:var(--radius-control);background:var(--bg-control);
color:var(--ink-primary);padding:7px 10px;max-width:100%}button{cursor:pointer}button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);color:var(--ink-on-accent);border-color:var(--accent);font-weight:600}
.toolbar button{align-self:end}textarea{width:100%;resize:vertical}
.external-provider{border-top:1px solid var(--border-subtle);padding-top:12px;margin-top:12px}
.external-provider h3{margin:0;font-size:16px}.external-provider .toolbar{margin:10px 0 0}
.checkbox{display:flex;align-items:center;gap:6px}
.command{margin-top:var(--space-3)}code{overflow-wrap:anywhere;color:var(--accent)}summary{cursor:pointer}
@media(max-width:540px){main{padding:18px 10px 50px}.panel{padding:12px}.frames{gap:6px}}
.settings-bar{display:grid;grid-template-columns:1fr 1fr;gap:var(--space-3)}
.settings{padding:var(--space-2) var(--space-3)}.settings>summary{cursor:pointer;font-weight:650}
.settings .panel{box-shadow:none;margin:var(--space-3) 0 0}
.delegates{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--space-3)}
.delegates .toolbar{margin:0;padding:var(--space-2);background:var(--bg-elevated);border-radius:var(--radius-control)}
@media(max-width:720px){.settings-bar,.delegates{grid-template-columns:1fr}}
.creation,.workbar,.workbar nav{display:flex;align-items:center;justify-content:space-between;gap:var(--space-3);flex-wrap:wrap}
.creation>div{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-4)}.creation .brand{margin:0}
.workbar{position:sticky;top:0;z-index:2;background:var(--bg-surface);border:1px solid var(--border-subtle);
border-radius:var(--radius-panel);box-shadow:var(--shadow-bar);padding:var(--space-2) var(--space-3);margin-bottom:var(--space-3)}
.workbar .toolbar{margin:0;align-items:end}
.workbar input{width:12em}
#review,#assembly,#audio-check,.shot{scroll-margin-top:110px}
@media(max-width:720px){.workbar{position:static}#review,#assembly,#audio-check,.shot{scroll-margin-top:var(--space-3)}}
.filmstrip{display:flex;overflow-x:auto;gap:var(--space-2);padding:4px 4px var(--space-2);margin-bottom:var(--space-2)}
.tile{display:grid;flex:0 0 138px;gap:2px;color:var(--ink-primary);text-decoration:none;padding:var(--space-2);
border:1px solid var(--border-control);border-radius:var(--radius-control);background:var(--bg-surface);font-size:var(--text-xs)}
.workflow-layout{display:grid;grid-template-columns:minmax(275px,0.83fr) minmax(0,1.35fr);gap:var(--space-3);align-items:start}
.workflow-layout>section{min-width:0}.workflow-layout details,.workflow-layout form:not(.toolbar){margin-top:var(--space-3)}
.workflow-layout summary{cursor:pointer}.workflow-layout form label{margin-bottom:var(--space-2)}
.workflow-layout textarea,.workflow-layout pre,.workflow-versions code{font-family:var(--font-mono);font-size:var(--text-xs)}
.workflow-layout pre{overflow:auto;max-height:340px;white-space:pre-wrap;overflow-wrap:anywhere}
.workflow-target{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;gap:var(--space-3)}
.workflow-target .toolbar{margin:0}.workflow-budget p{margin:0 0 var(--space-1)}
.workflow-canvas{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));align-items:start;gap:var(--space-2);margin-top:var(--space-3)}
.workflow-node{background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--radius-control);overflow:hidden}
.workflow-node header{display:flex;align-items:baseline;gap:var(--space-2);padding:var(--space-2);border-bottom:1px solid var(--border-subtle)}
.workflow-node header>span{color:var(--accent);font-family:var(--font-mono)}.workflow-node h3{margin:0;font-size:var(--text-sm);overflow-wrap:anywhere}
.workflow-node ul{margin:0;padding:var(--space-2);list-style:none}.workflow-node li,.workflow-node p{font-size:var(--text-xs);overflow-wrap:anywhere}
.workflow-node li{margin-bottom:var(--space-1)}.workflow-node li>span{color:var(--ink-muted)}.workflow-node p{padding:var(--space-2)}
.workflow-versions{padding-left:var(--space-6)}.workflow-versions li{padding:var(--space-1);overflow-wrap:anywhere}
.workflow-versions .pill{margin-left:var(--space-2)}
@media(max-width:740px){.workflow-layout{grid-template-columns:1fr}}
.tile:hover,.tile[aria-current=true]{border-color:var(--border-active)}
.tile img,.thumbnail{display:grid;place-items:center;width:100%;aspect-ratio:16/9;object-fit:contain;
background:var(--bg-well);color:#B5B8C0;border-radius:var(--radius-frame)}
.missing{border:1px dashed var(--border-control)}.tile-time{color:var(--ink-secondary);white-space:nowrap}
.shot:target{border-color:var(--border-active)}
.tone-lock{color:var(--status-lock)}.tone-pass{color:var(--status-pass)}.tone-warn{color:var(--status-warn)}
.shot-frames figure{border-top-width:2px}.shot-frames .current{border-top-color:var(--accent)}
.shot-frames .current figcaption{color:var(--accent)}.shot-frames figure a{display:block}
.shot-frames.compact .placeholder{aspect-ratio:auto;min-height:78px}
.compare-tools{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2);margin-top:var(--space-2)}
.compare-tools label{display:flex;align-items:center}.compare-tools input{accent-color:var(--accent)}
.shot-frames.overlay figure{grid-area:1/1;min-width:0}
.shot-frames.overlay{grid-template-columns:minmax(0,1fr);max-width:850px;margin-inline:auto}
.shot-frames.overlay .current{clip-path:inset(0 calc(100% - var(--wipe, 50%)) 0 0)}
dialog{color:var(--ink-primary);background:var(--bg-surface);border:1px solid var(--border-control);
border-radius:var(--radius-panel);padding:var(--space-3);max-width:calc(100vw - 32px);max-height:calc(100vh - 32px)}
dialog::backdrop{background:#000c}dialog form{display:flex;justify-content:space-between;align-items:center;gap:var(--space-3)}
.lightbox-image{max-height:calc(100vh - 115px);overflow:auto;background:var(--bg-well);margin-top:var(--space-2)}
.lightbox-image img{display:block;max-width:none}
.review-history{margin-top:var(--space-3);padding:var(--space-2) var(--space-3);
border:1px solid var(--border-subtle);border-radius:var(--radius-control);color:var(--ink-secondary)}
.review-history>p{margin:0}.review-history li{overflow-wrap:anywhere}.review-history time{font-family:var(--font-mono)}
.review-history summary{cursor:pointer;color:var(--ink-primary)}
.timeline{display:grid;gap:var(--space-1);margin-top:var(--space-3)}
.timeline-meta{display:flex;justify-content:space-between;color:var(--ink-secondary)}
.video-track{position:relative;height:44px;background:var(--bg-well);border-radius:var(--radius-frame)}
.clip{position:absolute;height:100%;padding:var(--space-2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
border:1px solid currentColor;border-radius:var(--radius-frame);font-family:var(--font-mono);text-decoration:none}
.clip.tone-pass{background:var(--status-pass-bg)}.clip.tone-warn{background:var(--status-warn-bg)}
.clip.tone-fail{background:var(--status-fail-bg)}.clip.tone-missing{border-style:dashed}
[data-theme=light] .video-track{background:var(--bg-elevated)}
.tone-fail{color:var(--status-fail)}.tone-missing{color:var(--ink-muted)}
.timeline-lane{background:var(--bg-elevated);padding:2px var(--space-2);color:var(--ink-secondary);font-size:var(--text-xs)}
.notice{padding:var(--space-2) var(--space-3);border-left:3px solid currentColor;margin-bottom:var(--space-2)}
.notice.tone-warn,.pill.tone-warn{background:var(--status-warn-bg)}.notice.tone-fail,.pill.tone-fail{background:var(--status-fail-bg)}
.notice.tone-pass,.pill.tone-pass{background:var(--status-pass-bg)}.pill.tone-lock{background:var(--status-lock-bg)}
.error-card{max-width:780px;margin:var(--space-8) auto;padding:var(--space-8)}
.error-card h1,.error-card p,.error-card nav{margin-bottom:var(--space-3)}
.error-card nav{display:flex;flex-wrap:wrap;gap:var(--space-3)}
a.primary{display:inline-block;background:var(--accent);color:var(--ink-on-accent);padding:var(--space-2) var(--space-3);
border-radius:var(--radius-control);text-decoration:none;font-weight:650}
a.primary:hover{background:var(--accent-hover)}
.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--space-3);margin:var(--space-3) 0}
.metrics>div{border:1px solid var(--border-subtle);border-radius:var(--radius-control);
background:var(--bg-elevated);padding:var(--space-3)}
.metrics dd{margin:0;display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2)}
.metrics strong{font-size:var(--text-xl)}.metrics dt{font-weight:650}
.audio-well{display:flex;background:var(--bg-well);border-radius:var(--radius-frame);padding:var(--space-2);margin-bottom:var(--space-2)}
.audio-well audio{width:100%;max-width:480px}
#subtitles{scroll-margin-top:110px}#subtitles p,#subtitles details,#subtitles .command{margin-top:var(--space-2)}
.delivery-player video{width:100%;max-height:72vh;background:var(--bg-well)}
.cue-table{border-collapse:collapse;text-align:left;margin-top:var(--space-2)}
.cue-table td,.cue-table th{padding:var(--space-2);border-bottom:1px solid var(--border-subtle);white-space:pre-wrap}
@media(max-width:550px){.metrics{grid-template-columns:1fr}}
:focus-visible{box-shadow:var(--focus-ring);outline:2px solid transparent;outline-offset:2px}
figure a:focus-visible{outline:2px solid var(--border-active);outline-offset:-4px}
.shot:focus-visible,#review:focus-visible,#assembly:focus-visible{outline-color:var(--border-active)}
.skip{position:absolute;z-index:4;top:var(--space-2);left:var(--space-2);transform:translateY(-220%);
background:var(--bg-surface);padding:var(--space-2) var(--space-3);border-radius:var(--radius-control)}
.skip:focus{transform:none}
.key-help{display:grid;grid-template-columns:auto 1fr;gap:var(--space-2) var(--space-3)}
.key-help dt{font-family:var(--font-mono);color:var(--accent)}.key-help dd{margin:0}
@media(forced-colors:active){:focus-visible{outline-color:Highlight}}
.brand{display:flex;align-items:center;gap:var(--space-2)}
.brand::before{content:"";display:block;width:32px;height:32px;border-radius:var(--radius-frame);
background:var(--accent)}
.placeholder{position:relative;isolation:isolate}
.studio-empty{
position:relative;isolation:isolate;overflow:hidden}
.error-card{position:relative;isolation:isolate;overflow:hidden}
#art-review{scroll-margin-top:110px}
#art-review>header{display:flex;gap:var(--space-3);align-items:center;justify-content:space-between;flex-wrap:wrap;margin-bottom:var(--space-3)}
.director-art-history{display:grid;gap:var(--space-2);margin-bottom:var(--space-3)}
.director-art-history details,.user-art-review{border:1px solid var(--border-subtle);
border-radius:var(--radius-control);padding:var(--space-2) var(--space-3)}
.director-art-history summary,.user-art-review>summary{cursor:pointer}
.director-art-history details>p,.director-art-history li,.user-art-review>p,.user-art-review .fit-items{margin-top:var(--space-2)}
.fit-items{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--space-3)}
.fit-item{display:grid;align-content:start;gap:var(--space-2);min-width:0;
border:1px solid var(--border-subtle);padding:var(--space-3);border-radius:var(--radius-panel)}
.fit-primary{grid-column:1/-1}.fit-item h3{margin:0}.fit-item p{overflow-wrap:anywhere}
.fit-layout,.fit-decision{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--space-3)}
.fit-layout{grid-template-columns:minmax(0,1fr) minmax(0,2fr);align-items:start}
.fit-layout figure img{aspect-ratio:auto;max-height:540px}.fit-item details{margin-top:var(--space-2)}.fit-item summary{cursor:pointer}
.fit-item:not(.fit-primary) .fit-decision{grid-template-columns:1fr}
.fit-decision button{justify-self:start}.fit-table{overflow-x:auto}
.fit-table table{text-align:left;border-collapse:collapse;font-size:var(--text-sm)}
.fit-table td,.fit-table th{padding:var(--space-1);border-bottom:1px solid var(--border-subtle);overflow-wrap:anywhere}
@media(max-width:850px){.fit-items,.fit-layout,.fit-decision{grid-template-columns:1fr}}
code,.mono,input[type=number]{font-family:var(--font-mono);font-variant-numeric:tabular-nums}
figure .placeholder{color:#B5B8C0}figcaption{background:var(--bg-surface)}
button{transition:border-color var(--dur-fast) var(--ease-ui),background var(--dur-fast) var(--ease-ui)}
button.primary:hover{background:var(--accent-hover)}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important}}
"""
STUDIO_ART_STYLE = """
.brand::before{background:#0E0F11 url("/studio-art/studio-mark.png") center/cover}
.placeholder::before,.studio-empty::before,.error-card::before{
content:"";position:absolute;inset:0;z-index:-1}
.placeholder::before{opacity:.18;background:url("/studio-art/empty-frame-matte.png") center/cover}
.studio-empty::before{opacity:.12;background:url("/studio-art/empty-studio-still.png") right center/auto 150% no-repeat}
.error-card::before{opacity:.12;background:url("/studio-art/error-leader-matte.png") center/cover}
"""


def studio_style() -> str:
    return STYLE + (STUDIO_ART_STYLE if os.getenv("CLAPPERBOARD_STUDIO_ART_DIR") else "")


SCRIPT = """document.querySelectorAll('[data-copy]').forEach(button => {
  button.addEventListener('click', async () => {
    const text = button.previousElementSibling.textContent;
    try { await navigator.clipboard.writeText(text); button.textContent = '已複製'; }
    catch { button.textContent = '請選取命令複製'; }
  });
});
const themeButton = document.querySelector('#theme');
function loadPreference(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function savePreference(key, value) {
  try { localStorage.setItem(key, value); } catch { /* unavailable */ }
}
if (themeButton) {
  const selectTheme = value => {
    document.documentElement.dataset.theme = value;
    themeButton.textContent = value === 'light' ? '深色主題' : '淺色主題';
  };
  selectTheme(loadPreference('studio.theme') === 'light' ? 'light' : 'dark');
  themeButton.hidden = false;
  themeButton.addEventListener('click', () => {
    const value = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    selectTheme(value);
    savePreference('studio.theme', value);
  });
}
const tiles = [...document.querySelectorAll('.tile')];
function highlightShot() {
  for (const tile of tiles) {
    if (tile.hash === location.hash) tile.setAttribute('aria-current', 'true');
    else tile.removeAttribute('aria-current');
  }
}
window.addEventListener('hashchange', highlightShot);
highlightShot();
const lightbox = document.querySelector('#lightbox');
function openStill(shot, side = 'current', strict = false) {
  if (!lightbox) return;
  const img = shot?.querySelector('.' + side + ' img') || (!strict && shot?.querySelector('.shot-frames img'));
  if (!img) return;
  lightbox.dataset.shot = shot.id;
  lightbox.querySelector('.lightbox-image').replaceChildren(img.cloneNode());
  if (!lightbox.open) lightbox.showModal();
}
for (const controls of document.querySelectorAll('.compare-tools')) {
  const shot = controls.closest('.shot');
  const frames = shot.querySelector('.shot-frames');
  const overlay = controls.querySelector('[data-ab]');
  const slider = controls.querySelector('input[type=range]');
  controls.hidden = false;
  controls.querySelector('[data-lightbox]').addEventListener('click', () => openStill(shot));
  if (!overlay) continue;
  overlay.addEventListener('click', () => {
    const active = frames.classList.toggle('overlay');
    overlay.textContent = active ? '並排' : 'A/B 疊圖';
    overlay.setAttribute('aria-pressed', String(active));
    slider.closest('label').hidden = !active;
  });
  slider.addEventListener('input', () => frames.style.setProperty('--wipe', slider.value + '%'));
}
const reviewer = document.querySelector('#reviewer');
if (reviewer) {
  if (!reviewer.value) reviewer.value = loadPreference('studio.reviewer') || '';
  const fields = document.querySelectorAll('.reviewer-local input');
  for (const field of fields) {
    field.required = false;
    field.closest('label').hidden = true;
    field.form.addEventListener('submit', event => {
      if (reviewer.value.trim()) return;
      event.preventDefault();
      reviewer.setCustomValidity('請輸入審閱者');
      reviewer.focus();
      reviewer.reportValidity();
    });
  }
  const syncReviewer = () => {
    reviewer.setCustomValidity('');
    for (const field of fields) field.value = reviewer.value;
    for (const field of document.querySelectorAll('input[type=hidden][name=reviewer]')) field.value = reviewer.value;
    savePreference('studio.reviewer', reviewer.value);
  };
  reviewer.addEventListener('input', syncReviewer);
  syncReviewer();
}

const keyHelp = document.querySelector('#shortcuts');
const keyHelpButton = document.querySelector('#shortcuts-button');
const shortcutKeys = document.querySelector('#shortcut-keys');
if (shortcutKeys) {
  shortcutKeys.checked = loadPreference('studio.shortcutKeys') !== 'off';
  shortcutKeys.addEventListener('change', () => savePreference('studio.shortcutKeys', shortcutKeys.checked ? 'on' : 'off'));
}
if (keyHelp && keyHelpButton) {
  keyHelpButton.hidden = false;
  keyHelpButton.addEventListener('click', () => keyHelp.showModal());
}
if (document.querySelector('[data-flash]')) {
  const url = new URL(location.href);
  url.searchParams.delete('saved');
  url.searchParams.delete('receipt');
  history.replaceState(null, '', url);
}
function currentTileIndex() {
  const linked = tiles.findIndex(tile => tile.hash === location.hash);
  if (linked !== -1) return linked;
  const visible = tiles.findIndex(tile => document.getElementById(tile.hash.slice(1)).getBoundingClientRect().bottom > 110);
  return visible >= 0 ? visible : Math.max(0, tiles.length - 1);
}
function jumpTo(tile) {
  if (!tile) return;
  tile.click();
  const shot = document.getElementById(tile.hash.slice(1));
  shot.focus({preventScroll:true});
  shot.scrollIntoView();
}
document.addEventListener('keydown', event => {
  const {target, key} = event;
  if (event.defaultPrevented || event.isComposing) return;
  if (event.ctrlKey && key === 'Enter' && target.matches('textarea[name=note]')) {
    const submitter = target.form.querySelector('button[value=note]');
    if (submitter) {
      event.preventDefault();
      target.form.requestSubmit(submitter);
    }
    return;
  }
  if (event.ctrlKey || event.altKey || event.metaKey || target.closest('input,textarea,select,[contenteditable],audio,video')) return;
  if (keyHelp?.open) return;
  if (shortcutKeys && !shortcutKeys.checked && ![' ', 'Enter'].includes(key)) return;
  const index = currentTileIndex();
  const shot = document.getElementById(tiles[index]?.hash.slice(1) || '');
  if (lightbox?.open) {
    if (key === '[' || key === ']') {
      event.preventDefault();
      openStill(document.getElementById(lightbox.dataset.shot), key === '[' ? 'current' : 'previous', true);
    }
    return;
  }
  const letter = key.toLowerCase();
  if (letter === 'j' && tiles.length) jumpTo(tiles[Math.min(index + 1, tiles.length - 1)]);
  else if (letter === 'k' && tiles.length) jumpTo(tiles[Math.max(index - 1, 0)]);
  else if (letter === 'c' && shot?.querySelector('[data-ab]')) shot.querySelector('[data-ab]').click();
  else if ((key === '[' || key === ']') && shot) openStill(shot, key === '[' ? 'current' : 'previous', true);
  else if (letter === 'g' && document.querySelector('#assembly')) {
    location.hash = 'assembly';
    document.querySelector('#assembly').focus({preventScroll:true});
  }
  else if (key === '?' && keyHelp) keyHelp.showModal();
  else if ((key === ' ' || key === 'Enter') && shot && !target.closest('a,button,summary')) openStill(shot);
  else return;
  event.preventDefault();
});
const workflowOperation = document.querySelector('.workflow-fields select[name="operation"]');
if (workflowOperation) {
  const syncWorkflowFields = () => {
    for (const field of document.querySelectorAll('[data-workflow-ops]')) {
      field.hidden = !field.dataset.workflowOps.split(' ').includes(workflowOperation.value);
    }
  };
  workflowOperation.addEventListener('change', syncWorkflowFields);
  syncWorkflowFields();
}

"""
SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
CSP = ("default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; "
       f"script-src 'sha256-{SCRIPT_HASH}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def art_review_item(packet, item, token, state):
    anchor = packet["anchors"].get(item, {})
    name = anchor.get("name", "擬合試拍對照表")
    src = "/art-review-image?" + urlencode({
        "take": packet["take"], "item": item, "evidence": packet["evidence_sha256"],
    })
    heading = f'<h3>{escape(name)}</h3>'
    loading = "eager" if item == "fit" else "lazy"
    image = (f'<figure><a href="{escape(src)}"><img src="{escape(src)}" alt="{escape(name)}"'
             f' loading="{loading}"></a></figure>')
    if item == "fit":
        rows = []
        for row in packet["adjustments"]:
            target = f'{row["shot"]} · 幀 {row["frame"]}' if row.get("shot") else row["light"]
            values = [json.dumps(row[key], ensure_ascii=False) for key in ("before", "after")]
            rows.append(f'<tr><th scope="row">{escape(target)}</th><td class="mono">{escape(values[0])}</td>'
                        f'<td class="mono">{escape(values[1])}</td><td>{escape(row.get("reason", ""))}</td></tr>')
        fit_summary = (f'<details><summary>擬合調整（{len(rows)} 項）</summary><div class="fit-table">'
                       '<table><thead><tr><th>目標</th><th>調整前</th><th>調整後</th><th>原因</th></tr></thead>'
                       f'<tbody>{"".join(rows)}</tbody></table></div></details>') if rows else '<p>沒有記錄到光學調整。</p>'
        shots = "、".join(packet["shots"])
        details = (f'<div class="fit-layout">{image}<div><p>依時間順序：{escape(shots)}</p>'
                   f'<p class="muted">對照表中的程序材質用於檢查構圖與光線。</p>{fit_summary}</div></div>')
    else:
        details = f'{image}<details><summary>查看定錨簡報</summary><p>{escape(anchor["description"])}</p></details>'
    if record := packet["decisions"].get(item):
        result = record["decision"]
        adoption = badge("ADOPT · 採納", "pass") if result["decision"] == "ADOPT" else badge("REVISE · 退修", "warn")
        change = f'<p>修改：{escape(result["change"])}</p>' if result.get("change") else ""
        control = (f'<div class="review-history">{adoption} · 使用者（user） {escape(record["provenance"]["reviewer"])}'
                   f' · {clock(record["updated_at"])}<p>{escape(result["reason"])}</p>{change}</div>')
    else:
        fields = state | {"token": token, "review_take": packet["take"], "item": item,
                          "evidence": packet["evidence_sha256"]}
        reviewer = fields.pop("reviewer", "")
        control = f"""
<form class="fit-decision" method="post" action="/art-review">{hidden(fields)}
<label>使用者姓名<input name="reviewer" required maxlength="120" autocomplete="name" value="{escape(reviewer)}"></label>
<label>判決<select name="decision" required><option value="">選擇判決</option>
<option value="ADOPT">ADOPT · 採納</option><option value="REVISE">REVISE · 退修</option></select></label>
<label>判決理由<textarea name="reason" required rows="2" maxlength="500"></textarea></label>
<label>具體修改（REVISE 必填）<textarea name="change" rows="2" maxlength="600"></textarea></label>
<button type="submit">儲存使用者判決</button></form>"""
    extra_class = " fit-primary" if item == "fit" else ""
    return f'<article class="fit-item{extra_class}">{heading}{details}{control}</article>'


def fitted_review_receipts(entries):
    sources = {"antigravity": "Antigravity", "local-qwen4-basalt": "本機 Qwen4 · Basalt",
               "user": "使用者（user）", "unknown": "來源未記錄"}
    reasons = {"invalid_response": "覆審未產生有效判決", "unavailable": "覆審服務不可用",
               "timeout": "覆審逾時", "quota": "覆審額度不足"}
    item_names = {"fit": "擬合試拍", "character": "角色定錨", "prop": "道具定錨", "scene": "場景定錨"}
    rows = []
    for entry in entries:
        completed = entry["status"] == "completed"
        state = badge("已記錄", "pass") if completed else badge("覆審待辦", "warn")
        source = sources.get(entry["source"], entry["source"])
        if entry.get("reviewer"):
            source += " " + entry["reviewer"]
        summary = (f'<strong>{escape(source)}</strong> {state} · {clock(entry["updated_at"])}'
                   f' · <code>{escape(entry["take"])} · {escape(entry["key"][:12])}</code>')
        if completed:
            decisions = []
            for item, result in entry["items"].items():
                label = item_names.get(item, item)
                where = " · ".join(escape(result[key]) for key in ("shot", "region") if result.get(key))
                change = f'<p>修改：{escape(result["change"])}</p>' if result.get("change") else ""
                decisions.append(f'<li><strong>{escape(label)} · {escape(result.get("decision", "未記錄"))}</strong>'
                                 f'{f" · {where}" if where else ""}<p>{escape(result.get("reason", ""))}</p>{change}</li>')
            body = f'<ul>{"".join(decisions)}</ul>' if decisions else '<p>收據未列出逐項判決。</p>'
        else:
            failure = f' · {escape(entry["failure"])}' if entry.get("failure") else ""
            body = f'<p>{reasons[entry["reason"]]}{failure}</p>'
        rows.append(f'<details><summary>{summary}</summary>{body}</details>')
    return f'<div class="director-art-history" aria-label="覆審收據">{"".join(rows)}</div>'


def art_review_panel(work_id, review_take, token, state):
    entries = plan_fit.review_receipt_history(work_id, review_take)
    history = fitted_review_receipts(entries)
    try:
        packet = plan_fit.user_review(work_id, review_take)
    except DATA_ERRORS as exc:
        return (f'<section id="art-review" class="panel"><h2>擬合試拍藝術覆審</h2>{history}'
                f'<p class="notice tone-warn" role="status">▲ 人工覆審證據無法驗證 · {escape(exc)}</p></section>')
    if packet is None:
        if not entries:
            return ""
        return ('<section id="art-review" class="panel"><h2>擬合試拍藝術覆審</h2>'
                f'{history}<p class="muted">目前沒有作用中的擬合試拍可供人工覆審。</p></section>')
    ready = len(packet["decisions"])
    total = len(packet["images"])
    items = "".join(art_review_item(packet, item, token, state) for item in packet["images"])
    manual_open = " open" if review_take else ""
    return (f'<section id="art-review" class="panel"><header><h2>擬合試拍藝術覆審</h2>'
            f'<p class="mono">{escape(packet["take"])}</p></header>{history}'
            f'<details class="user-art-review"{manual_open}><summary>使用者自主介入（選填） · 已記錄 {ready} / {total} 項</summary>'
            '<p class="muted">人工判決會另外記錄為使用者收據。</p>'
            f'<div class="fit-items">{items}</div></details></section>')


def director_panel(spec, post_fields):
    try:
        direction = director_providers.selection(spec)
    except director_providers.ProviderPolicyError as exc:
        return ('<details class="panel settings"><summary>主導演設定</summary>'
                f'<p class="notice tone-warn" role="status">▲ 導演設定目前無法編輯 · {escape(exc)}</p></details>')
    providers = director_providers.available_names()
    provider_options = "".join(option(name, name, direction["provider"]) for name in providers)
    auxiliary_controls = []
    assigned = {task: delegate["provider"] for delegate in direction.get("delegates", [])
                for task in delegate["tasks"]}
    auxiliary_providers = [name for name in providers if name != direction["provider"]
                           and not director_providers.is_antigravity(direction, name)]
    for task in sorted(director_providers.DELEGATABLE):
        current_provider = assigned.get(task, "")
        options = option("", "採用預設路由", current_provider)
        options += "".join(option(name, name, current_provider) for name in auxiliary_providers
                           if (task in director_providers.BASALT_DELEGATABLE) == (name == director_providers.BASALT))
        auxiliary_controls.append(
            f'<form class="toolbar" method="post" action="/director/delegate">'
            f'{hidden(post_fields | {"task": task})}'
            f'<label>{task}<select name="provider">{options}</select>'
            f'<small>{DELEGATE_LABELS.get(task, "")}</small></label>'
            '<button>儲存委派</button></form>'
        )
    return (
        f'<details class="panel settings"><summary>主導演：{escape(direction["provider"])} · '
        f' · {len(assigned)} 委派</summary>'
        f'<form class="toolbar" method="post" action="/director">'
        f'{hidden(post_fields)}'
        f'<label>供應者<select name="provider">{provider_options}</select></label>'
        '<button>切換導演</button></form>'
        f'<div class="delegates">{"".join(auxiliary_controls)}</div>'
        f'<p class="muted">導演委派為系統執行路由。設定讀取時間 · {clock(utc_stamp())}</p></details>'
    )


def consult_panel(work_id, spec, post_fields, shots, receipt_key):
    try:
        session = director_providers.Session(spec)
    except director_providers.ProviderPolicyError:
        return ""
    tasks = {"chat": "對話", "script": "編劇", "vision": "圖片理解", "art_brief_answer": "藝術建議",
             "edit_advice": "剪輯建議", "repair_advice": "局部修復建議"}
    options = "".join(option(task, title, "chat") for task, title in tasks.items()
                      if session.task_provider(task) == director_providers.BASALT)
    if not options:
        return ""
    status = ""
    pending = False
    if session.current["provider"] == director_providers.BASALT:
        latest = None
        for row in director_receipts.for_tasks(work_id, "direct", "scene_plan"):
            source = row.get("context") if row["status"] == "pending" else row["report"].get("director")
            provider = source.get("provider") if isinstance(source, dict) else None
            if isinstance(provider, dict) and provider.get("name") == director_providers.BASALT:
                latest = row
                break
        published = spec.get("director_provenance", {})
        pending = latest is not None and latest["status"] == "pending"
        if pending:
            evidence = latest["context"]
            details = " · ".join(str(value) for value in (evidence.get("stage"), evidence.get("failure")) if value)
            details = details or latest["reason"]
            status = (f'<p class="notice tone-warn" role="status">分鏡待續 · {escape(details)} '
                      f'· <code>{escape(latest["key"][:12])}</code></p>')
        elif published.get("result") == "OK" and (published.get("provider") or {}).get("name") == director_providers.BASALT:
            status = '<p class="muted">本機分鏡已建景</p>'
        elif latest is not None:
            status = '<p class="muted">本機分鏡已通過計畫驗證，等待建景</p>'
        else:
            status = '<p class="muted">此作品尚無本機分鏡收據</p>'
    stills = option("", "不附畫面", "") + "".join(option(row["id"], row["id"], "") for row in shots)
    answer = ""
    if receipt_key and re.fullmatch(r"[0-9a-f]{64}", receipt_key):
        record = director_receipts.load(work_id, receipt_key)
        if record and record["task"] in tasks and record["report"]["provenance"]["name"] == director_providers.BASALT:
            answer = f'<p style="white-space: pre-wrap">{escape(record["plan"]["answer"])}</p>'
    return (f'<details id="local-director" class="panel"{" open" if answer or pending else ""}>'
            f'<summary>本機 Qwen4 導演</summary>{status}{answer}'
            f'<form class="toolbar" method="post" action="/director/consult">{hidden(post_fields)}'
            f'<label>任務<select name="task">{options}</select></label>'
            f'<label>代表幀<select name="still">{stills}</select></label>'
            '<label>問題<textarea name="prompt" maxlength="4000" required></textarea></label>'
            '<button>送出問題</button></form></details>')


def page(work_id: str, params: dict, token: str) -> str:
    directory = project_path(work.manifest_path(work_id).parent)
    spec = work.manifest(work_id)
    takes = take_names(work_id, spec["production"].get("legacy_flat_runs", False))
    take = params.get("take", takes[0] if takes else "")
    if take and take not in takes:
        raise ValueError("找不到選取的 take")
    other = [name for name in takes if name != take]
    earlier = takes[takes.index(take) + 1:] if take else []
    compare = params.get("compare", earlier[0] if earlier else "")
    if compare and compare not in other:
        compare = ""
    reviewer = params.get("reviewer", "")[:120]
    current = previous = None
    warning = ""
    storyboard = directory / spec["production"].get("storyboard", "storyboard.json")
    if take:
        try:
            run = take_path(work_id, take)
            config = shot_review.configuration(run)
            current = run, config
            pinned = config["plugins"]["renderer"].get("storyboard", {})
            if pinned.get("path"):
                pinned_path = Path(pinned["path"])
                if pinned_path.resolve().is_relative_to(directory):
                    storyboard = pinned_path
                elif (not storyboard.resolve().is_relative_to(directory) or not storyboard.is_file()
                      or hashlib.sha256(storyboard.read_bytes()).hexdigest() != pinned.get("sha256")):
                    storyboard = pinned_path
        except DATA_ERRORS as exc:
            warning = f'<p class="muted">{escape(exc)}</p>'
    if compare:
        try:
            run = take_path(work_id, compare)
            previous = run, shot_review.configuration(run)
        except DATA_ERRORS as exc:
            warning += f'<p class="muted">{escape(compare)} · {escape(exc)}</p>'
    board = []
    if storyboard.resolve().is_relative_to(directory) and storyboard.is_file():
        board = json.loads(storyboard.read_bytes())["shots"]
    descriptions = {shot["id"]: shot.get("description", "") for shot in board}
    shots = current[1]["plugins"]["renderer"]["shots"] if current else board
    selected = {shot["id"]: params[f"shot.{shot['id']}"] for shot in shots
                if current and re.fullmatch(r"[A-Za-z0-9_-]+", shot["id"])
                and params.get(f"shot.{shot['id']}") in other}
    choices = adopted_takes(work_id, take, takes, shots, current) if current else {}
    state = {"take": take, "compare": compare, "reviewer": reviewer}
    post_fields = state | {"token": token} | {f"shot.{key}": value for key, value in selected.items()}
    direction_panel = director_panel(spec, post_fields)
    locked = spec["locked"]
    fps = current[1]["settings"]["fps"] if current else locked["fps"]
    shot_views = [shot_card(work_id, shot, descriptions.get(shot["id"], shot.get("description", "")), current, previous,
                            take, compare, token, reviewer, selected, fps) for shot in shots]
    cards = "".join(card for card, _ in shot_views)
    filmstrip = ('<nav class="filmstrip" aria-label="分鏡列">' + "".join(tile for _, tile in shot_views)
                 + '</nav>') if shot_views else ""
    if not cards:
        cards = '<section class="panel studio-empty"><p>目前沒有可審閱的鏡頭。加入分鏡後即可開始。</p></section>'
    take_options = "".join(option(name, name, take) for name in takes) or option("", "尚無 take", "")
    compare_options = option("", "不比較", compare) + "".join(option(name, name, compare) for name in other)
    duration = locked["frames"] / locked["fps"]
    adopted = sum(take in options for options in choices.values())
    progress = f"{adopted}/{len(shots)} 鏡已採納" if shots else "尚無分鏡"
    selector = f"""
<div class="workbar">
<form class="toolbar" method="get" action="/">
<label>目前 take<select name="take">{take_options}</select></label>
<label>對照 take<select name="compare">{compare_options}</select></label>
<label>審閱者<input id="reviewer" name="reviewer" maxlength="120"
value="{escape(reviewer)}" autocomplete="name"></label>
<button>套用</button>
</form>
<nav aria-label="工作區"><a href="#review">審閱</a><a href="#assembly">組片</a><a href="/workflow">工作流</a><a href="/delivery">交付</a><a href="/theater">劇場</a><a href="/dependencies">引擎與模型</a>
<a href="#audio-check">音訊</a><a href="#subtitles">字幕</a>
<button type="button" id="theme" hidden>淺色主題</button>
<button type="button" id="shortcuts-button" aria-label="快捷鍵速查" hidden>?</button></nav>
</div>"""
    catalog = audio_catalog(work_id)
    audio_version = catalog.get(params.get("audio"))
    cut_path = (audio_version[0] if audio_version[0].suffix == ".json" else audio_version[1]) if audio_version else None
    render_take = take or "take-001"
    commands = [f"python -m clapperboard pilot {work_id} --take {render_take}",
                f"python -m clapperboard render {work_id} --take {render_take}",
                f"python -m clapperboard assemble {work_id} --take {render_take} --status"]
    terminal = "".join(f'<div class="command"><code>{escape(command)}</code>'
                       '<button type="button" data-copy>複製</button></div>' for command in commands)
    art_review = art_review_panel(work_id, params.get("art_take"), token, state)
    consultation = consult_panel(work_id, spec, post_fields, shots if current else [], params.get("consult"))
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>拍板 Studio · {escape(spec["title"])}</title><style>{studio_style()}</style></head>
<body><a class="skip" href="#review">跳至審閱區</a><main>{flash_message(params, token)}<header class="creation panel"><div><p class="brand">拍板 Studio</p>
<h1>{escape(spec["title"])}</h1></div><p class="pills">
<span class="pill mono">{locked["width"]} × {locked["height"]}</span>
<span class="pill mono">{locked["fps"]} fps</span><span class="pill mono">{duration:g} 秒</span>
<span class="pill">{progress}</span></p></header>
<div class="settings-bar">{direction_panel}<details class="panel settings" id="external-settings">
<summary>外部服務與額度</summary>{external_panel(work_id, spec, post_fields)}</details></div>{consultation}
{selector}{warning}{art_review}{filmstrip}<section id="review" aria-label="逐鏡審閱" tabindex="-1">{cards}</section>{assembly_panel(work_id, take, choices, selected, state)}
{sound_status(work_id)}
{audio_panel(work_id, params, state, selected, takes, catalog)}
{subtitle_panel(work_id, directory, locked, take, cut_path)}{asset_panel(work_id)}
<details class="panel"><summary>終端機命令</summary>{terminal}</details>
</main><dialog id="lightbox" aria-labelledby="lightbox-title">
<form method="dialog"><strong id="lightbox-title">1:1 代表幀</strong><button>關閉</button></form>
<div class="lightbox-image"></div></dialog>
<dialog id="shortcuts" aria-labelledby="shortcuts-title"><form method="dialog">
<strong id="shortcuts-title">快捷鍵速查</strong><button>關閉</button></form>
<dl class="key-help"><dt>J / K</dt><dd>下一鏡／上一鏡</dd>
<dt>C</dt><dd>並排／A/B 疊圖</dd><dt>Space / Enter</dt><dd>開啟或關閉 1:1 燈箱</dd>
<dt>[ / ]</dt><dd>目前／前版 take 預覽</dd><dt>G</dt><dd>跳至組片時間軸</dd>
<dt>Ctrl+Enter</dt><dd>送出正在編寫的修改指示</dd><dt>Esc</dt><dd>關閉燈箱或速查表</dd></dl>
<label class="checkbox"><input type="checkbox" id="shortcut-keys">啟用單鍵快捷鍵</label>
</dialog><script>{SCRIPT}</script></body></html>"""


WORKFLOW_TARGETS = {"local": "本機 ComfyUI", "comfy-cloud": "Comfy Cloud"}
WORKFLOW_OPERATIONS = {
    "add": "新增節點", "delete": "刪除節點", "replace": "替換節點",
    "set": "修改輸入", "connect": "連線", "unset": "移除輸入",
}


def delivery_page(params, token):
    from clapperboard import delivery

    owner = params.get("work") or None
    if owner and not re.fullmatch(delivery.WORK, owner):
        raise ValueError("作品識別名稱不正確")
    versions = delivery.catalog(owner)
    selected = params.get("id") or None
    if selected and not delivery.HASH.fullmatch(selected):
        raise ValueError("交付識別需要完整收據雜湊")
    matches = [row for row in versions if row["id"] == selected]
    if selected and len(matches) != 1:
        raise ValueError("查無可唯一辨識的交付")
    rows = []
    for row in versions:
        query = urlencode({"id": row["id"]} | ({"work": owner} if owner else {}))
        state = row["acceptance"]["status"]
        passed = "PASS" if row["technical_qc"]["pass"] else "FAIL"
        attempt = row["latest_attempt"]
        last = escape(attempt["state"]) if attempt else "—"
        rows.append(f'<tr><td>{escape(row["work"])}</td>'
                    f'<td><a href="/delivery?{escape(query)}">{escape(row["job_id"])}</a></td>'
                    f'<td>{escape(row["created_at"])}</td><td>{passed}</td><td>{escape(row["state"])}</td><td>{last}</td><td>{escape(state)}</td></tr>')
    listing = (('<table class="cue-table"><thead><tr><th scope="col">作品</th><th scope="col">交付</th>'
                '<th scope="col">日期</th><th scope="col">技術 QC</th><th scope="col">產物完整性</th><th scope="col">使用者驗收</th>'
                '</tr></thead><tbody>' + "".join(rows) + "</tbody></table>")
               if rows else '<p class="muted">尚無正式交付。</p>')
    detail = delivery_detail(matches[0], params, token) if matches else ""
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>交付 · 拍板 Studio</title><style>{studio_style()}</style></head><body><main>
<header class="creation panel"><div><p class="brand">拍板 Studio</p><h1>交付</h1></div>
<nav><a href="/">返回作品</a><button type="button" id="theme" hidden>淺色主題</button></nav></header>
<section class="panel"><h2>正式交付</h2><form class="toolbar" action="/delivery" method="get">
<label>作品識別<input name="work" value="{escape(owner or '')}"></label><button type="submit">篩選</button>
<a href="/delivery">顯示所有作品</a></form>{listing}</section>
{detail}</main><script>{SCRIPT}</script></body></html>"""


def delivery_detail(row, params, token):
    from clapperboard import delivery

    def asset(kind):
        return escape("/delivery/media?" + urlencode({"id": row["id"], "kind": kind}))

    issues = "".join(f'<li>{escape(item["reason"])}</li>' for item in row["integrity_errors"])
    if not issues and row["first_error"]:
        issues = f'<li>{escape(row["first_error"])}</li>'
    video_available = row["outputs"].get("video", {}).get("available")
    cover_output = row["outputs"].get("cover")
    cover_available = cover_output and cover_output["available"]
    available = row["state"] == "COMPLETED" and all(item["available"] for item in row["outputs"].values())
    media = []
    if video_available:
        poster = f' poster="{asset("cover")}"' if cover_available else ""
        media.append(f'<video controls preload="metadata" playsinline{poster} src="{asset("video")}" aria-label="成片播放"></video>'
                     f'<a href="{asset("video")}">MP4</a>')
    else:
        media.append('<p class="muted">交付 MP4 無法驗證。</p>')
    if cover_available:
        media.append(f'<a href="{asset("cover")}">封面</a>')
    elif cover_output:
        media.append('<p class="muted">封面無法驗證。</p>')
    row = delivery.with_audio(row, force=params.get("measure") == "1")
    audio = row["audio_check"]
    if audio is None:
        url = escape("/delivery?" + urlencode({"id": row["id"], "measure": "1"}))
        link = f' <a href="{url}">量測此版本</a>' if video_available else ""
        status = escape(row["audio_check_status"])
        detail = escape(row.get("audio_check_error", ""))
        sound = f'<p class="muted">{status}{link}</p>' + (f'<p class="muted">{detail}</p>' if detail else "")
    else:
        def metric(key, unit):
            value = audio[key]
            return "未量得" if value is None else f"{escape(value)} {unit}"

        warnings = audio["warnings"]
        notes = "".join(f"<li>{escape(warning)}</li>" for warning in warnings)
        sound = (f'<p>{metric("integrated_lufs", "LUFS")} · {metric("true_peak_dbtp", "dBTP")}'
                 f' · {len(warnings)} 項警示</p>' + (f'<ul>{notes}</ul>' if notes else ""))
    qc = row["technical_qc"]
    attempt = row["latest_attempt"]
    recent = (f'<h3>最近異常 · {escape(attempt["state"])}</h3>'
              f'<p class="notice tone-fail">{escape(attempt["first_error"])}</p>') if attempt else ""
    checks = "".join(f'<li>{escape(key)} · {escape(value)}</li>' for key, value in qc.get("checks", {}).items())
    state = row["acceptance"]
    history = "".join(f'<li>{escape(item["status"])} · {escape(item["by"])} · {escape(item["at"])}'
                      f'<p>{escape(item["note"])}</p></li>' for item in row.get("history", []))
    review_form = ""
    if state["status"] != "UNVERIFIED" and available:
        review_form = f"""<form class="toolbar" action="/delivery" method="post">
{hidden({"id": row["id"], "token": token})}
<label>使用者姓名<input name="reviewer" maxlength="100" required></label>
<label>驗收備註<textarea name="note" maxlength="2000" required></textarea></label>
<button type="submit" name="decision" value="ACCEPT">接受成片</button>
<button type="submit" name="decision" value="REJECT">退回成片</button></form>"""
    return f"""<section class="panel"><h2>{escape(row["work"])} · {escape(row["job_id"])}</h2>
<h3>產物完整性 · {escape(row["state"])}</h3>{f"<ul>{issues}</ul>" if issues else ""}
<div class="delivery-player">{" ".join(media)}</div>
<p>收據 SHA-256 <code>{escape(row["id"])}</code></p>
<h3>交付收據 QC · {"PASS" if qc["pass"] else "FAIL"}</h3>
{f'<details><summary>檢查明細</summary><ul>{checks}</ul></details>' if checks else ''}
{recent}<h3>音訊檢查</h3>{sound}<h3>使用者驗收 · {escape(state["status"])}</h3>
{f'<ol>{history}</ol>' if history else ''}{review_form}</section>"""


THEATER_KINDS = {
    "world": "劇場", "scene": "場景", "character": "角色", "object": "物件",
    "material": "材質", "state": "物件狀態", "event": "敘事事件",
    "timeline": "剪輯時間", "shot": "鏡頭", "art": "美術方向", "anchor": "定錨",
    "plan": "場景計畫", "review": "鏡頭品質", "acceptance": "交付驗收",
}


def theater_link(ref, frame, label=None):
    query = {"ref": ref}
    if frame is not None:
        query["frame"] = frame
    return f'<a href="/theater?{escape(urlencode(query))}#theater-detail">{escape(label or ref)}</a>'


def theater_index(entries, frame):
    if not entries:
        return '<p class="muted">索引無資料。</p>'
    return '<ul class="gaps">' + "".join(f"<li>{theater_link(ref, frame)}</li>" for ref in entries) + "</ul>"


def theater_details(work_id, ref, kind, frame):
    from clapperboard import context_refs, theater

    record = theater.read(ref, frame=frame) if kind == "state" else theater.read(ref)
    # Framed state is resolved by read(frame=…) because resolve has no frame parameter.
    authority = context_refs.resolve(ref) if kind != "state" else record
    status = record["status"]
    if status == "OK" and authority["status"] != "OK":
        status = authority["status"]
    if (status == "OK" and record.get("sha256") != authority.get("sha256")):
        status = "STALE"
    checksum = authority.get("sha256")
    location = authority.get("field") or "/"
    meta = f'<p class="mono">{escape(status)} · {escape(location)}'
    if checksum:
        meta += f" · {escape(checksum)}"
    meta += "</p>"
    if status == "OK" and "value" in record:
        meta += f'<pre>{escape(json.dumps(record["value"], ensure_ascii=False, indent=2))}</pre>'
    relations = []
    for target in record.get("relations", authority.get("relations", [])):
        related_kind, parts, _ = context_refs.split(target)
        if related_kind in THEATER_KINDS and parts[0] == work_id:
            relations.append(target)
    if relations and status == "OK":
        meta += '<h3>索引關聯</h3>' + theater_index(relations, frame)
    return f'<section class="panel" id="theater-detail"><h2>{escape(ref)}</h2>{meta}</section>'


def theater_action(work_id, form):
    from clapperboard import theater

    action = form.get("action")
    fields = {"propose": ("bundle", "base", "take"),
              "commit": ("receipt",),
              "restore": ("target", "base", "take")}.get(action)
    if fields is None or set(form) != {"token", "action", *fields}:
        raise ValueError("劇場表單欄位不正確")
    args = [form[key].strip() for key in fields]
    if any(not value for value in args) or any(
            not re.fullmatch(r"[0-9a-f]{64}", value)
            for key, value in zip(fields, args) if key in {"base", "receipt", "target"}):
        raise ValueError("請填妥劇場資料與完整 SHA-256")
    operation = {"propose": theater.propose, "commit": theater.commit, "restore": theater.restore}[action]
    return action, operation(work_id, *args)


def theater_difference(delta):
    versions = f'<p><code>{escape(delta["from"])}</code> → <code>{escape(delta["to"])}</code></p>'
    changes = "".join(f'<h3>{title}</h3><ul>{"".join(f"<li>{escape(item)}</li>" for item in delta[key])}</ul>'
                      for key, title in (("added", "新增"), ("removed", "移除"), ("changed", "變更"))
                      if delta[key])
    return versions + (changes or "<p>快照沒有差異。</p>")


def theater_write_panel(token, base, before, result):
    proposal = ""
    confirmation = ""
    if result:
        action, report = result
        receipt = report["receipt"]
        if action == "propose":
            proposal = receipt
        label = {"propose": "提案已記錄", "commit": "劇場已正式升格", "restore": "劇場已回復"}[action]
        confirmation = f'<p class="notice tone-pass" role="status">{label} · <code>{escape(receipt)}</code></p>'
        if report.get("diff"):
            confirmation += theater_difference(report["diff"])
    return f'''{confirmation}<p>整體基準 <code>{escape(base)}</code></p>
<form class="toolbar" action="/theater" method="post">
{hidden({"token": token, "action": "propose", "base": base})}
<label>建景版本<input name="bundle" placeholder="scene-builds/&lt;bundle&gt;" required></label>
<label>候選 take<input name="take" required></label><button>建立提案</button></form>
<form class="toolbar" action="/theater" method="post">
{hidden({"token": token, "action": "commit"})}
<label>提案收據<input name="receipt" value="{escape(proposal)}" maxlength="64" required></label>
<button>正式升格</button></form>
<form class="toolbar" action="/theater" method="post">
{hidden({"token": token, "action": "restore", "base": base})}
<label>已保存的整體快照<input name="target" value="{escape(before)}" maxlength="64" required></label>
<label>已驗收 take<input name="take" required></label><button>回復快照</button></form>'''


def theater_page(work_id, params, token, *, result=None):
    from clapperboard import context_refs, theater

    frame_input = params.get("frame", "")
    if frame_input and not re.fullmatch(r"[0-9]{1,9}", frame_input):
        raise ValueError("幀號必須是非負整數")
    frame = int(frame_input) if frame_input else None
    query = params.get("q", "").strip()
    kind = params.get("kind", "")
    ref = params.get("ref", "").strip()
    if len(query) > 160 or len(ref) > 512 or (kind and kind not in THEATER_KINDS):
        raise ValueError("劇場索引查詢格式不正確")
    detail_kind = None
    if ref:
        detail_kind, parts, _ = context_refs.split(ref)
        if detail_kind not in THEATER_KINDS or parts[0] != work_id:
            raise ValueError("僅可查詢目前作品的劇場引用")
    before, after = params.get("before", "").strip(), params.get("after", "").strip()
    if (after and not before) or any(not re.fullmatch(r"[0-9a-f]{64}", item) for item in (before, after) if item):
        raise ValueError("版本比較需要已保存快照的完整 SHA-256")

    whole = theater.snapshot(work_id)
    current = theater.snapshot(work_id, frame) if frame is not None else whole
    entries = current["entries"]

    def refs(*kinds):
        return [key for key in entries if key.partition(":")[0] in kinds]

    def record_value(key):
        pin = entries.get(key, {}).get("sha256")
        row = theater.read(f"{key}@{pin}" if pin else key)
        return row.get("value") if row["status"] == "OK" else None

    world = record_value(context_refs.reference("world", work_id)) or {}
    timeline = record_value(context_refs.reference("timeline", work_id)) or {}
    heading = world.get("title", work_id)
    premise = world.get("premise", "")
    direction = world.get("art_direction") or {}
    locks = direction.get("locks") or {}
    scene = record_value(context_refs.reference("scene", work_id)) or {}
    scene_locks = scene.get("locks") or {}
    shots = []
    for row in timeline.get("shots", []):
        start, end = row.get("start"), row.get("end")
        if start is None or end is None:
            start = row.get("start_frame")
            end = row["end_frame"] + 1 if "end_frame" in row else None
        span = f"[{start}, {end})" if start is not None and end is not None else "索引未提供幀區間"
        link = theater_link(context_refs.reference("shot", work_id, row["id"]), frame, row["id"])
        shots.append(f'<tr><td>{link}</td><td class="mono">{escape(span)}</td></tr>')
    edit = ('<table class="cue-table"><thead><tr><th scope="col">鏡頭</th><th scope="col">剪輯幀區間</th>'
            '</tr></thead><tbody>' + "".join(shots) + "</tbody></table>") if shots else theater_index([], frame)
    timing = f'<p>{escape(timeline["frames"])} 幀 · {escape(timeline["fps"])} fps</p>' if timeline else ""
    frame_max = f' max="{escape(timeline["frames"] - 1)}"' if timeline else ""

    event_refs = refs("event")
    events = [(value["frame"], key, value) for key in event_refs[:24]
              if isinstance(value := record_value(key), dict) and type(value.get("frame")) is int]
    event_rows = []
    for at, key, value in sorted(events):
        note = value.get("note") or value.get("id") or key
        related = [item for item in entries[key]["relations"] if item.startswith(("shot:", "object:"))]
        event_rows.append(f'<li><span class="mono">{at} 幀</span> · {theater_link(key, frame, note)}'
                          f'{theater_index(related, frame) if related else ""}</li>')
    story = f'<ol>{"".join(event_rows)}</ol>' if event_rows else theater_index([], frame)
    if len(event_refs) > len(event_rows):
        story += '<details><summary>全部敘事事件引用</summary>' + theater_index(event_refs, frame) + '</details>'

    acceptance_refs = refs("acceptance")
    deliveries = []
    for key in acceptance_refs[:24]:
        value = record_value(key)
        if isinstance(value, dict):
            status, timestamp = value.get("status"), value.get("at")
        else:
            status, timestamp = value, None
        take = context_refs.split(key)[1][-1]
        when = f" · {escape(timestamp)}" if timestamp else ""
        deliveries.append(f'<li>{theater_link(key, frame, take)} · {escape(status or "未記錄驗收狀態")}{when}</li>')
    production = f'<ul>{"".join(deliveries)}</ul>' if deliveries else theater_index([], frame)
    if len(acceptance_refs) > len(deliveries):
        production += '<details><summary>全部交付驗收引用</summary>' + theater_index(acceptance_refs, frame) + '</details>'
    art = context_refs.reference("art", work_id)
    decisions = refs("plan")
    if direction.get("status") == "ADOPTED":
        decisions.append(art)
    group_html = (
        f'<section class="panel"><h2>舞台與物件</h2>{theater_index(refs("scene", "character", "object", "material", "state"), frame)}</section>'
        f'<section class="panel"><h2>故事時間與因果</h2>{story}</section>'
        f'<section class="panel"><h2>製片時間與品質</h2>{production}'
        '<p class="muted">鏡頭品質可用 review 引用查閱。</p></section>'
        f'<section class="panel"><h2>導演決策</h2>{theater_index(decisions, frame)}</section>'
    )
    fields = option("", "全部", kind) + "".join(option(key, label, kind) for key, label in THEATER_KINDS.items())
    results = ""
    if query or kind:
        found = theater.search(work_id, query=query, kind=kind or None, limit=50)
        items = [row["ref"] for row in found if row["kind"] in THEATER_KINDS]
        results = f'<h3>索引搜尋結果（最多 50 筆）</h3>{theater_index(items, frame)}'

    version = f'<p>目前快照 <code>{escape(current["sha256"])}</code></p>'
    if before:
        version += theater_difference(theater.diff(work_id, before, after or None))
    locked = "".join(f"<li>{escape(name)} · {escape(value)}</li>"
                     for source in (locks, scene_locks) for name, value in source.items())
    lock_state = f'<ul>{locked}</ul>' if locked else '<p class="muted">索引無鎖定資料。</p>'
    detail = theater_details(work_id, ref, detail_kind, frame) if ref else ""
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>劇場 · {escape(heading)}</title><style>{studio_style()}</style></head><body><main>
<header class="creation panel"><div><p class="brand">拍板 Studio</p><h1>劇場 · {escape(heading)}</h1><p>{escape(premise)}</p></div>
<nav><a href="/">返回作品</a><button type="button" id="theme" hidden>淺色主題</button></nav></header>
<section class="panel"><h2>劇場索引</h2><form class="toolbar" action="/theater" method="get">
<label>搜尋<input name="q" value="{escape(query)}" maxlength="160"></label>
<label>類型<select name="kind">{fields}</select></label>
<label>狀態幀<input name="frame" type="number" min="0"{frame_max} value="{escape(frame_input)}"></label>
<button type="submit">查詢</button></form>{results}
<form class="toolbar" action="/theater" method="get">{hidden({"frame": frame_input})}
<label>精確引用<input name="ref" value="{escape(ref)}" placeholder="review:{escape(work_id)}/take-001/shot_1" maxlength="512" required></label>
<button type="submit">讀取</button></form></section>{detail}
<section class="panel"><h2>剪輯時間</h2>{timing}{edit}</section>
{group_html}
<section class="panel"><h2>使用者鎖定與覆寫</h2>{lock_state}
{theater_write_panel(token, whole["sha256"], before, result)}</section>
<section class="panel"><h2>版本</h2>{version}<form class="toolbar" action="/theater" method="get">
<label>基準快照<input name="before" maxlength="64" value="{escape(before)}" required></label>
<label>比較快照<input name="after" maxlength="64" value="{escape(after)}" placeholder="基準幀的目前版本"></label>
<button type="submit">比較</button></form></section></main><script>{SCRIPT}</script></body></html>"""


def workflow_target(work_id, target=""):
    target = target or external_budget.visual_backend(work.manifest(work_id))
    if target not in WORKFLOW_TARGETS:
        raise ValueError("請選擇本機 ComfyUI 或 Comfy Cloud。")
    return target


def dependencies_page(token, *, result=None):
    from clapperboard import dependencies

    info = dependencies.status()
    comfy, hw = info["comfyui"], info["hardware"]
    job = comfy["install"]
    state = "可用" if comfy["available"] else "未設定"
    found = "".join(
        f'<li><code>{escape(item["comfyui"])}</code> · {"可用" if item["usable"] else "缺 Python"}'
        + (f'<form class="toolbar" action="/dependencies" method="post">{hidden({"token": token, "action": "use", "path": item["comfyui"], "python": item["python"]})}'
           '<button>使用此 ComfyUI</button></form>' if item["usable"] else "") + "</li>"
        for item in comfy["found"]) or '<li class="muted">常見位置找不到既有 ComfyUI。</li>'
    install = ""
    if not comfy["available"] and not any(item["usable"] for item in comfy["found"]):
        install = (f'<form class="toolbar" action="/dependencies" method="post">{hidden({"token": token, "action": "install"})}'
                   '<label><input type="checkbox" name="consent" value="yes" required> 同意下載 ComfyUI（GPL-3.0）與相容的 PyTorch，約 3–6 GB</label>'
                   '<button>一鍵安裝 ComfyUI</button></form>')
    gpu = f'{escape(hw["gpu"])} · CUDA {escape(hw["cuda"])}' if hw["gpu"] else "未偵測到 NVIDIA 顯示卡，將安裝 CPU 版"
    job_line = (f'<p>安裝狀態：{escape(job.get("state"))}{" · " + escape(job["error"]) if job.get("error") else ""}'
                f'{" · 記錄 <code>" + escape(job["log"]) + "</code>" if job.get("log") else ""}</p>' if job.get("state") != "idle" else "")
    tela_info = info["tela"]
    tela_state = "已安裝" if tela_info["installed"] else "未安裝"
    tela_modes = []
    for name, mode in tela_info["modes"].items():
        if mode["available"]:
            status = "可用"
        elif mode["missing"]:
            status = "缺少 " + "、".join(mode["missing"])
        else:
            status = "未安裝"
        tela_modes.append(f'<li>{escape(name)} · {escape(status)}</li>')
    tela_install = ""
    if not tela_info["installed"]:
        tela_install = (
            f'<form class="toolbar" action="/dependencies" method="post">{hidden({"token": token, "action": "install-tela"})}'
            '<label><input type="checkbox" name="consent" value="yes" required> 已閱讀並同意 Tela 與 MiniMax-H3 授權</label>'
            '<button>安裝 Tela</button></form>')
    capabilities = "".join(
        f'<li>{escape(name)} ? {escape(item["id"])} ? {"就緒" if item["status"] == "READY" else "未就緒"}</li>'
        for name, item in info.get("capabilities", {}).items())
    profiles = "".join(
        f'<li>{escape(name)} · {"齊全" if p["available"] else "缺 " + str(len(p["missing_or_invalid"])) + " 個權重"}</li>'
        for name, p in info["profiles"].items())
    downloads = "".join(
        f'<li>{escape(name)} · {escape(m["license"])} · <a href="{escape(m["license_url"])}">授權全文</a> · '
        + ("已安裝" if m["installed"] else
           f'<form class="toolbar" action="/dependencies" method="post">{hidden({"token": token, "action": "download", "model": name})}'
           '<label><input type="checkbox" name="consent" value="yes" required> 已閱讀並同意授權</label><button>下載</button></form>')
        + "</li>" for name, m in info["downloads"].items())
    dl = info["download_job"]
    dl_line = (f'<p>下載狀態：{escape(dl.get("model"))} {escape(dl.get("state"))}{" · " + escape(dl["error"]) if dl.get("error") else ""}</p>'
               if dl.get("state") != "idle" else "")
    notice = f'<p class="panel">{escape(result)}</p>' if result else ""
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>引擎與模型</title><style>{studio_style()}</style></head><body><main>
<header class="creation panel"><div><p class="brand">拍板 Studio</p><h1>引擎與模型</h1><p>選配元件只在你同意後下載，既有安裝優先沿用。</p></div>
<nav><a href="/">返回作品</a><a href="/dependencies">重新整理</a></nav></header>{notice}
<section class="panel"><h2>ComfyUI · {state}</h2><p>目前設定 <code>{escape(comfy["path"])}</code></p><p>顯示卡：{gpu}</p>{job_line}
<h3>本機搜尋結果</h3><ul>{found}</ul>
<h3>手動指定</h3><form class="toolbar" action="/dependencies" method="post">{hidden({"token": token, "action": "use"})}
<label>ComfyUI 目錄<input name="path" required maxlength="400"></label><label>Python（選填）<input name="python" maxlength="400"></label><button>儲存</button></form>
{install}</section>
<section class="panel"><h2>Tela 引擎</h2><p>{tela_state} · {escape(tela_info["version"])}</p>
<p><code>{escape(tela_info["binary"])}</code></p>
<p>{escape(tela_info["license"])} <a href="{escape(tela_info["license_url"])}">授權全文</a></p>
<ul>{"".join(tela_modes)}</ul>{tela_install}</section>
<section class="panel"><h2>模型</h2><p>模型根目錄 <code>{escape(info["models_root"])}</code></p><ul>{profiles}</ul>
<p class="muted">缺少的權重請依授權自行取得，放入模型根目錄後執行「環境檢查」。下列模型有固定來源與校驗值，可直接下載：</p><ul>{downloads}</ul>{dl_line}</section>
</main></body></html>"""


def workflow_catalog(work_id, target, classes=None):
    from clapperboard.workflow_commands import read_object_info

    backend = "cloud" if target == "comfy-cloud" else "local"
    local_url = os.environ.get("CLAPPERBOARD_COMFY_URL") if backend == "local" else None
    return read_object_info(backend, local_url, work_id=work_id,
                            classes=sorted(classes) if classes is not None else None)


def workflow_link(target, version=None):
    return "/workflow?" + urlencode({"target": target} | ({"version": version} if version else {}))


def workflow_json(raw, kind, label):
    value = json.loads(raw)
    if not isinstance(value, kind):
        raise ValueError(f"{label} 的 JSON 類型不符。")
    return value


def workflow_operations(form):
    operation = form.get("operation", "")
    if operation == "import":
        return workflow_json(form.get("graph", ""), dict, "工作流"), []
    if operation == "batch":
        operations = workflow_json(form.get("operations", ""), list, "操作清單")
        if not operations or any(not isinstance(item, dict) for item in operations):
            raise ValueError("操作清單需包含至少一項操作物件。")
        return None, operations
    if operation not in WORKFLOW_OPERATIONS:
        raise ValueError("請選擇節點操作。")
    entry = {"op": operation, "id": form.get("node_id", "").strip()}
    if operation in ("add", "replace"):
        entry["class_type"] = form.get("class_type", "").strip()
        if raw := form.get("inputs", "").strip():
            entry["inputs"] = workflow_json(raw, dict, "節點輸入")
    if operation in ("set", "connect", "unset"):
        entry["input"] = form.get("input", "").strip()
    if operation == "set":
        entry["value"] = json.loads(form.get("value", ""))
    if operation == "connect":
        entry["source"] = form.get("source", "").strip()
        entry["output"] = int(form.get("output", "0"))
    return None, [entry]


def workflow_classes(graph, operations=()):
    classes = {node.get("class_type") for node in graph.values() if isinstance(node, dict)
               and isinstance(node.get("class_type"), str)}
    classes.update(item["class_type"] for item in operations
                   if item.get("op") in ("add", "replace") and isinstance(item.get("class_type"), str))
    return {name for name in classes if name}


def workflow_budget(work_id, target):
    if target == "local":
        return '<p class="notice" role="status">本機工作流不使用雲端點數。</p>'
    status = external_budget.status(work_id)["comfy-cloud"]
    authorized = "已允許必要素材外傳" if status["allow_transfer"] else "尚未允許素材外傳"
    enabled = "服務已啟用" if status["enabled"] else "服務未啟用"
    credential = "金鑰已設定" if status["available"] else "金鑰未設定"
    return (f'<p class="notice" role="status">{enabled} · {authorized} · {credential}</p>'
            f'<p>作品已用 {escape(status["work_used"])} / {escape(status["work_limit"])} 點 · '
            f'預留 {escape(status["work_reserved"])} 點 · '
            f'每日已用 {escape(status["day_used"])} / {escape(status["day_limit"])} 點 · '
            f'單次設定 {escape(status["max_job_credits"])} 點</p>'
            '<p class="muted">編輯工作流和查詢目錄不會提交生成。</p>'
            '<a href="/#external-settings">檢視外部服務設定</a>')


def workflow_graph(graph):
    cards = []
    for node_id, node in graph.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str) or not isinstance(node.get("inputs"), dict):
            continue
        inputs = []
        for name, value in node["inputs"].items():
            if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                    and type(value[1]) is int and value[0] in graph):
                source, port = value
                item = f'<a href="#workflow-node-{escape(source)}">節點 {escape(source)} · 輸出 {port}</a>'
            else:
                item = escape(json.dumps(value, ensure_ascii=False))
            inputs.append(f'<li><strong>{escape(name)}</strong> <span>{item}</span></li>')
        body = f'<ul>{"".join(inputs)}</ul>' if inputs else '<p class="muted">無已設定輸入</p>'
        cards.append(f'<article id="workflow-node-{escape(node_id)}" class="workflow-node">'
                     f'<header><span>{escape(node_id)}</span><h3>{escape(node["class_type"])}</h3></header>{body}</article>')
    return ('<div class="workflow-canvas">' + "".join(cards) + '</div>') if cards else (
        '<p class="muted">目前沒有節點。可匯入 ComfyUI API workflow JSON，或從新增節點開始。</p>')


def workflow_history(rows, target, version):
    history = []
    for row in rows:
        sha = row["sha256"]
        selected = '<span class="pill">目前檢視</span>' if sha == version else ""
        history.append(f'<li><a href="{escape(workflow_link(target, sha))}"><code>{escape(sha)}</code></a>'
                       f'{selected}</li>')
    return f'<ol class="workflow-versions">{"".join(history)}</ol>' if history else '<p class="muted">尚無已存版本。</p>'


def workflow_page(work_id, params, token, *, result=None, form=None):
    target = workflow_target(work_id, params.get("target", ""))
    from clapperboard import workflow
    current = workflow.current(work_id)
    version = params.get("version") or current
    graph = workflow.load(work_id, version) if version else {}
    history = workflow.history(work_id)
    result = result or {}
    form = form or {}
    preview = result.get("workflow", graph)
    hidden_fields = hidden({"token": token, "target": target, "version": version or ""})
    target_options = "".join(option(key, name, target) for key, name in WORKFLOW_TARGETS.items())
    operation_options = "".join(option(code, label, form.get("operation", "add"))
                                for code, label in WORKFLOW_OPERATIONS.items())
    node_ids = "".join(f'<option value="{escape(node)}"></option>' for node in graph)
    def value(field, default=""):
        return escape(form.get(field, default))

    buttons = ('<div class="actions"><button type="submit" name="action" value="preview">驗證並預覽</button>'
               '<button type="submit" class="primary" name="action" value="save">儲存版本</button></div>')
    lookup = ""
    known_classes = sorted(workflow_classes(graph) | set(result.get("catalog_types", ())))
    class_options = "".join(f'<option value="{escape(name)}"></option>' for name in known_classes)
    if "catalog_types" in result:
        lookup = f'<p role="status">目標目錄提供 {len(result["catalog_types"])} 個節點類型。可在「節點類型」欄位搜尋。</p>'
    elif "catalog_class" in result:
        name = escape(result["catalog_class"])
        entry = result.get("catalog")
        if entry:
            lookup = f'<details open><summary>{name} 的參數與輸出規格</summary><pre>{escape(json.dumps(entry, ensure_ascii=False, indent=2))}</pre></details>'
        else:
            lookup = f'<p class="notice tone-warn" role="status">{name} · unsupported（此目標未提供節點）</p>'
    aids = []
    if error := result.get("error"):
        aids.append(f'<p class="notice tone-fail" role="alert">{escape(error)}</p>')
    if "validation" in result:
        report = result["validation"]
        if report.get("valid"):
            aids.append('<p class="notice tone-pass" role="status">目標相容性驗證通過。這是工作流預覽。</p>')
        else:
            errors = [f"unsupported · {name}" for name in report.get("unsupported", [])]
            errors += report.get("errors", [])
            detail = "".join(f'<li>{escape(error)}</li>' for error in errors)
            aids.append(f'<div class="notice tone-warn" role="status"><p>工作流未通過目標相容性驗證。</p><ul>{detail}</ul></div>')
    change = result.get("diff")
    if change is None:
        change = next((row.get("diff") for row in history if row["sha256"] == version), None)
    diff_view = (f'<details class="workflow-diff"{" open" if result else ""}><summary>版本差異</summary>'
                 f'<pre>{escape(json.dumps(change, ensure_ascii=False, indent=2))}</pre></details>') if change is not None else ""
    existing = '<p class="notice" role="status">正在檢視舊版本。恢復後即可從此版本儲存修改。</p>' if (version and version != current) else ""
    restore = ""
    if version and version != current:
        restore = (f'<form method="post" action="/workflow">{hidden_fields}'
                   f'{hidden({"head": current or ""})}'
                   '<button name="action" value="restore">恢復此版本</button></form>')
    recipe = ""
    if result.get("validation", {}).get("valid") and result.get("operations"):
        recipe = (f'<form class="toolbar" method="post" action="/workflow">{hidden_fields}'
                  f'{hidden({"operation": "batch", "operations": json.dumps(result["operations"], ensure_ascii=False)})}'
                  '<label>配方名稱<input name="recipe" required maxlength="64"></label>'
                  '<button name="action" value="recipe">儲存配方</button></form>')
    flash = flash_message(params, token)
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>工作流 · 拍板 Studio</title><style>{studio_style()}</style></head>
<body><a class="skip" href="#workflow-editor">跳至工作流編輯</a><main>
<header class="creation panel"><div><p class="brand">拍板 Studio</p><h1>工作流</h1></div>
<nav><a href="/">返回作品 · {escape(work.manifest(work_id)["title"])}</a>
<button type="button" id="theme" hidden>淺色主題</button></nav></header>{flash}
<section class="panel"><div class="workflow-target">
<form class="toolbar" method="get" action="/workflow">
<label>驗證目標<select name="target">{target_options}</select></label>
{hidden({"version": version}) if version else ""}<button>切換目標</button></form>
<div class="workflow-budget">{workflow_budget(work_id, target)}</div></div></section>
{"".join(aids)}
<div class="workflow-layout">
<section class="panel" id="workflow-editor" tabindex="-1">
<h2>節點編輯</h2>{existing}
<p class="muted">依目標目錄的輸入名稱，設定模型、LoRA、參考圖、取樣器和輸出。</p>
<form class="toolbar" method="post" action="/workflow">{hidden_fields}
<label>節點類型<input name="catalog_class" value="{value("catalog_class")}" list="workflow-class-ids" maxlength="128"></label>
<datalist id="workflow-class-ids">{class_options}</datalist>
<button type="submit" name="action" value="inspect">查詢目標目錄</button></form>{lookup}
<form class="workflow-fields" method="post" action="/workflow">{hidden_fields}
<label>操作<select name="operation">{operation_options}</select></label>
<label>節點 ID<input name="node_id" value="{value("node_id")}" list="workflow-node-ids" required maxlength="128"></label>
<label data-workflow-ops="add replace">節點類型<input name="class_type" value="{value("class_type")}" list="workflow-class-ids" maxlength="128"></label>
<label data-workflow-ops="set connect unset">輸入名稱<input name="input" value="{value("input")}" maxlength="128"></label>
<label data-workflow-ops="connect">來源節點<input name="source" value="{value("source")}" list="workflow-node-ids" maxlength="128"></label>
<label data-workflow-ops="connect">來源輸出序號<input type="number" name="output" value="{value("output", "0")}" min="0"></label>
<label data-workflow-ops="set">值（JSON）<textarea name="value" rows="2">{value("value")}</textarea></label>
<label data-workflow-ops="add replace">初始輸入（JSON 物件）<textarea name="inputs" rows="2">{value("inputs")}</textarea></label>
<datalist id="workflow-node-ids">{node_ids}</datalist>{buttons}</form>
<details{' open' if form.get("operation") == "batch" else ''}><summary>多項操作與配方</summary>
<form method="post" action="/workflow">{hidden_fields}{hidden({"operation": "batch"})}
<label>節點操作（JSON 陣列）<textarea name="operations" rows="6" required>{value("operations")}</textarea></label>{buttons}</form>{recipe}
<form class="toolbar" method="post" action="/workflow">{hidden_fields}
<label>配方名稱<input name="recipe" required maxlength="64"></label><button name="action" value="load-recipe">載入配方</button></form>
</details>
<details{' open' if form.get("operation") == "import" else ''}><summary>建立或匯入工作流</summary>
<form method="post" action="/workflow">{hidden_fields}{hidden({"operation": "import"})}
<label>ComfyUI API workflow JSON<textarea name="graph" rows="8" required>{value("graph")}</textarea></label>{buttons}</form></details>
</section>
<section class="panel"><h2>{'工作流預覽' if 'workflow' in result else '已儲存工作流'}</h2>
{workflow_graph(preview)}{diff_view}
<details><summary>API workflow JSON</summary><pre>{escape(json.dumps(preview, ensure_ascii=False, indent=2))}</pre></details></section>
</div>
<section class="panel"><h2>版本歷史</h2>{restore}{workflow_history(history, target, version)}</section>
</main><script>{SCRIPT}</script></body></html>"""


def workflow_action(work_id, form):
    from clapperboard import workflow

    target = workflow_target(work_id, form.get("target", ""))
    version = form.get("version") or None
    action = form.get("action", "")
    if action == "inspect":
        name = form.get("catalog_class", "").strip()
        if not name:
            return {"catalog_types": sorted(workflow_catalog(work_id, target))}
        if len(name) > 128:
            raise ValueError("節點類型最多 128 字元。")
        catalog = workflow_catalog(work_id, target, {name})
        return {"catalog_class": name, "catalog": catalog.get(name)}
    if action == "load-recipe":
        return {"recipe": workflow.load_recipe(work_id, form.get("recipe", ""))}
    original = workflow.load(work_id, version) if version else {}
    if action == "restore":
        if not version or workflow.current(work_id) != (form.get("head") or None):
            raise ValueError("目前版本已變更，請重新載入後再恢復。")
        metadata = workflow_catalog(work_id, target, workflow_classes(original))
        head = form.get("head") or None
        return workflow.restore(work_id, version, object_info=metadata, parent=head, expected_head=head)
    if action not in ("preview", "save", "recipe"):
        raise ValueError("不支援的工作流操作。")
    graph, operations = workflow_operations(form)
    candidate = original if graph is None else graph
    classes = workflow_classes(candidate, operations)
    if not classes:
        raise ValueError("工作流需要至少一個節點。")
    metadata = workflow_catalog(work_id, target, classes)
    if operations:
        candidate = workflow.apply(candidate, operations, metadata)
    report = workflow.validate(candidate, metadata)
    result = {"workflow": candidate, "diff": workflow.diff(original, candidate),
              "validation": report, "operations": operations}
    if action == "preview" or not report["valid"]:
        return result
    if action == "recipe":
        if not operations:
            raise ValueError("配方需要至少一項節點操作。")
        workflow.save_recipe(work_id, form.get("recipe", ""), operations)
        return {"saved_recipe": True}
    if workflow.current(work_id) != version:
        raise ValueError("目前版本已變更，請重新載入或明確恢復後再儲存。")
    return workflow.save(work_id, candidate, object_info=metadata, parent=version,
                         operations=operations or None, expected_head=version)


def error_page(work_id, code, message):
    takes = []
    try:
        spec = work.manifest(work_id)
        takes = take_names(work_id, spec["production"].get("legacy_flat_runs", False))
    except DATA_ERRORS:
        pass
    links = "".join(f'<a class="mono" href="/?{urlencode({"take": take})}">{escape(take)}</a>'
                    for take in takes)
    recovery = "返回最新有效 take" if takes else "返回作品"
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>拍板 Studio · {code}</title><style>{studio_style()}</style></head>
<body><main><section class="panel error-card"><p class="brand">拍板 Studio</p>
<h1>無法開啟此畫面</h1><p class="notice tone-fail" role="status">✕ HTTP {code} · {escape(message)}</p>
{f'<nav aria-label="可用 take">{links}</nav>' if links else ''}
<a class="primary" href="/">{recovery}</a></section></main><script>{SCRIPT}</script></body></html>"""


class StudioServer(ThreadingHTTPServer):
    def __init__(self, work_id: str, port: int):
        self.directory = project_path(work.manifest_path(work_id).parent)
        work.manifest(work_id)
        self.work_id = work_id
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), StudioHandler)


class StudioHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, format, *args):
        # Form contents and image-query paths are not needed in the console.
        pass

    def reply(self, code, data=b"", media_type="text/plain; charset=utf-8", *, location=None):
        self.send_response(code)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def route_allowed(self):
        port = self.server.server_port
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        if self.headers.get("Host") not in hosts:
            self.reply(403)
            return False
        return True

    def send_asset_preview(self, asset_id: str):
        origin = self.headers.get("Origin")
        if ((origin is not None and origin != f"http://{self.headers.get('Host')}")
                or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
            self.reply(403)
            return
        try:
            asset = next((item for item in mesh.assets(self.server.work_id) if item["id"] == asset_id), None)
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

    def send_audio(self, choice: str):
        try:
            path = audio_catalog(self.server.work_id)[choice][2]
            if not path:
                raise ValueError("No preview")
        except DATA_ERRORS:
            self.reply(404)
            return
        self.send_media(path, "audio/wav" if path.suffix == ".wav" else "audio/mp4")

    def send_media(self, path, media_type):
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
                except OSError:  # The browser can cancel an old range request when seeking.
                    break
                remaining -= len(chunk)

    def show_error(self, code, message):
        self.reply(code, error_page(self.server.work_id, code, message).encode("utf-8"),
                   "text/html; charset=utf-8")

    def do_GET(self):
        if not self.route_allowed():
            return
        try:
            target = urlsplit(self.path)
            params = {key: values[0] for key, values in parse_qs(
                target.query, keep_blank_values=True, max_num_fields=256).items()}
        except ValueError:
            self.reply(400)
            return
        if target.path == "/image":
            try:
                take = params.get("take")
                root = take_path(self.server.work_id, take) if take else self.server.directory
                path, media_type = image_path(root, params.get("path", ""))
                body = path.read_bytes()
                if (not is_image(body, media_type)
                        or ("v" in params and hashlib.sha256(body).hexdigest() != params["v"])):
                    self.reply(404)
                    return
            except DATA_ERRORS:
                self.reply(404)
                return
            self.reply(200, body, media_type)
        elif target.path == "/art-review-image":
            try:
                if params.keys() != {"take", "item", "evidence"}:
                    raise ValueError("Invalid review image request")
                packet = plan_fit.user_review(self.server.work_id, params["take"])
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
        elif target.path.startswith("/studio-art/"):
            name = target.path.removeprefix("/studio-art/")
            checksum = STUDIO_ART.get(name)
            directory = os.getenv("CLAPPERBOARD_STUDIO_ART_DIR")
            if not checksum or params or not directory:
                self.reply(404)
                return
            try:
                path, media_type = image_path(Path(directory), name)
                data = path.read_bytes()
                if not is_image(data, media_type) or hashlib.sha256(data).hexdigest() != checksum:
                    raise ValueError("Studio art did not match its receipt")
            except DATA_ERRORS:
                self.reply(404)
                return
            self.reply(200, data, media_type)
        elif target.path == "/delivery/media":
            from clapperboard import delivery

            try:
                if (params.keys() != {"id", "kind"} or params["kind"] not in ("video", "cover")
                        or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
                    raise ValueError("Invalid delivery media request")
                path = delivery.checked_media(delivery.find(params["id"]), params["kind"])
                media_type = "video/mp4" if params["kind"] == "video" else IMAGE_TYPES[path.suffix.lower()]
            except DATA_ERRORS:
                self.reply(404)
                return
            self.send_media(path, media_type)
        elif target.path == "/delivery":
            try:
                body = delivery_page(params, self.server.token).encode("utf-8")
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(200, body, "text/html; charset=utf-8")
        elif target.path == "/audio":
            self.send_audio(params.get("audio", ""))
        elif target.path == "/asset-preview" and params.keys() == {"id"}:
            self.send_asset_preview(params["id"])
        elif target.path == "/dependencies":
            try:
                body = dependencies_page(self.server.token).encode("utf-8")
            except DATA_ERRORS as exc:
                self.reply(400, escape(exc).encode("utf-8"), "text/plain; charset=utf-8")
                return
            self.reply(200, body, "text/html; charset=utf-8")
        elif target.path == "/theater":
            try:
                body = theater_page(self.server.work_id, params, self.server.token).encode("utf-8")
            except DATA_ERRORS as exc:
                self.reply(400, escape(exc).encode("utf-8"), "text/plain; charset=utf-8")
                return
            self.reply(200, body, "text/html; charset=utf-8")
        elif target.path == "/workflow":
            try:
                body = workflow_page(self.server.work_id, params, self.server.token).encode("utf-8")
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(200, body, "text/html; charset=utf-8")
        elif target.path == "/":
            try:
                body = page(self.server.work_id, params, self.server.token).encode("utf-8")
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(200, body, "text/html; charset=utf-8")
        else:
            self.show_error(404, "找不到此 Studio 頁面。")

    def do_POST(self):
        if not self.route_allowed():
            return
        if self.path not in ("/review", "/art-review", "/director", "/director/consult", "/director/delegate", "/workflow", "/delivery", "/theater", "/dependencies", *EXTERNAL_ROUTES):
            self.reply(404)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            self.reply(403)
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.reply(415)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= (524288 if self.path == "/workflow" else 32768):
                self.reply(413)
                return
            form = {key: values[0] for key, values in parse_qs(
                self.rfile.read(size).decode("utf-8"), keep_blank_values=True, max_num_fields=256).items()}
        except (OSError, ValueError):
            self.reply(400)
            return
        token = form.get("token", "")
        if not token.isascii() or not secrets.compare_digest(token, self.server.token):
            self.reply(403)
            return
        if self.path == "/dependencies":
            from clapperboard import dependencies
            try:
                action = form.get("action")
                if action == "use":
                    dependencies.set_comfyui(form["path"], form.get("python") or None)
                    message = "已儲存 ComfyUI 設定。"
                elif action == "install" and form.get("consent") == "yes":
                    dependencies.start(dependencies.install_comfyui)
                    message = "已開始安裝 ComfyUI，完成前可重新整理查看狀態。"
                elif action == "install-tela" and form.get("consent") == "yes":
                    from clapperboard import tela

                    dependencies.start(tela.install)
                    message = "已開始安裝 Tela。"
                elif action == "download" and form.get("consent") == "yes":
                    dependencies.start(dependencies.download_model, form["model"])
                    message = "已開始下載模型。"
                else:
                    raise ValueError("需要勾選同意")
                body = dependencies_page(self.server.token, result=message).encode("utf-8")
            except (*DATA_ERRORS, KeyError) as exc:
                self.show_error(400, str(exc))
                return
            self.reply(200, body, "text/html; charset=utf-8")
            return
        if self.path == "/theater":
            try:
                result = theater_action(self.server.work_id, form)
                body = theater_page(self.server.work_id, {}, self.server.token, result=result).encode("utf-8")
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(200, body, "text/html; charset=utf-8")
            return
        if self.path == "/director/consult":
            try:
                work_id = self.server.work_id
                session = director_providers.Session(work.manifest(work_id))
                if session.task_provider(form["task"]) != director_providers.BASALT:
                    raise ValueError("Studio 諮詢需要本機 Qwen4 路由")
                images = []
                if form.get("still"):
                    run = take_path(work_id, form["take"])
                    _, still = shot_review.evidence(run, shot_review.configuration(run), form["still"])
                    image_path(run, still.relative_to(run).as_posix())
                    images.append(still)
                result = director_providers.consult(work_id, form["task"], form["prompt"], images=images)
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            state = {key: form[key] for key in ("take", "compare", "reviewer") if key in form}
            self.reply(303, location=f'/?{urlencode(state | {"consult": result["key"]})}#local-director')
            return
        if self.path == "/delivery":
            from clapperboard import delivery

            try:
                if set(form) != {"token", "id", "decision", "reviewer", "note"}:
                    raise ValueError("驗收表單欄位不正確")
                delivery.review(form["id"], form["decision"], form["reviewer"], form["note"])
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(303, location="/delivery?" + urlencode({"id": form["id"]}))
            return
        if self.path == "/workflow":
            work_id = self.server.work_id
            params = {key: form.get(key, "") for key in ("target", "version")}
            try:
                result = workflow_action(work_id, form)
                action = form.get("action")
                if (action in ("save", "restore") and result.get("sha256")) or result.get("saved_recipe"):
                    target = workflow_target(work_id, params["target"])
                    location = workflow_link(target, result.get("sha256") or params["version"])
                    query = urlencode(flash_fields(self.server.token, f"/workflow/{action}"))
                    self.reply(303, location=f"{location}&{query}")
                    return
                if "recipe" in result:
                    form |= {"operation": "batch", "operations": json.dumps(result["recipe"], ensure_ascii=False, indent=2)}
            except DATA_ERRORS as exc:
                result = {"error": str(exc)}
            try:
                body = workflow_page(work_id, params, self.server.token, result=result, form=form).encode("utf-8")
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            self.reply(400 if result.get("error") else 200, body, "text/html; charset=utf-8")
            return
        if self.path == "/art-review":
            try:
                plan_fit.user_decision(self.server.work_id, form["review_take"], form["evidence"], form["item"],
                                       form["decision"], form["reviewer"], form["reason"], form.get("change", ""))
            except DATA_ERRORS as exc:
                self.show_error(400, str(exc))
                return
            state = {key: form[key] for key in ("take", "compare", "reviewer") if key in form}
            state |= {"art_take": form["review_take"]} | flash_fields(self.server.token, self.path)
            self.reply(303, location=f"/?{urlencode(state)}#art-review")
            return
        if self.path != "/review":
            try:
                if self.path == "/director":
                    director_providers.use(self.server.work_id, form["provider"])
                elif self.path == "/director/delegate":
                    director_providers.set_delegate(self.server.work_id, form["task"], form["provider"] or None)
                elif self.path == "/external/backend":
                    external_budget.set_visual_backend(self.server.work_id, form["backend"])
                else:
                    external_budget.configure(self.server.work_id, form["provider"],
                                              enabled=form.get("enabled") == "1",
                                              allow_transfer=form.get("allow_transfer") == "1",
                                              work_limit=form["work_limit"], day_limit=form["day_limit"],
                                              max_job_credits=form.get("max_job_credits"))
            except DATA_ERRORS as exc:
                if self.path == "/external/backend":
                    message = "無法切換視覺後端。選用 Comfy Cloud 前，請啟用服務、允許外傳並設定正額度。"
                elif self.path == "/external/provider":
                    message = "無法儲存外部服務設定，請確認供應者與額度。"
                else:
                    message = str(exc)
                self.show_error(400, message)
                return
            fields = {key: value for key, value in form.items()
                      if key in ("take", "compare", "reviewer") or key.startswith("shot.")}
            self.reply(303, location=f"/?{urlencode(fields | flash_fields(self.server.token, self.path))}")
            return
        try:
            action, take, shot = (form[key] for key in ("action", "take", "shot"))
            reviewer = form["reviewer"].strip()
            note = form.get("note", "").strip() if action == "note" else None
            compare = form.get("compare", "")
            if (action not in ACTIONS or not re.fullmatch(r"[A-Za-z0-9_-]+", shot)
                    or not reviewer or len(reviewer) > 120
                    or action == "note" and (not note or len(note) > 4000)):
                raise ValueError("請檢查審閱者、鏡頭與修改指示")
            take_path(self.server.work_id, take)
            if compare:
                take_path(self.server.work_id, compare)
            evidence_compare = form.get("review_compare", compare)
            if evidence_compare and evidence_compare != compare:
                raise ValueError("審閱對照 take 與目前畫面不一致")
            frame_range = [form.get("note_in", ""), form.get("note_out", "")]
            region = form.get("note_region", "").strip()
            saved = shot_review.review(self.server.work_id, take, shot, reviewer, action, note,
                                       evidence_compare if action == "adopt" else None, respect_lock=True,
                                       frame_range=frame_range if any(frame_range) else None, region=region)
        except DATA_ERRORS as exc:
            self.show_error(400, str(exc))
            return
        query = urlencode({"take": take, "compare": compare, "reviewer": reviewer}
                          | {key: value for key, value in form.items() if key.startswith("shot.")}
                          | flash_fields(self.server.token, saved["action"]))
        self.reply(303, location=f"/?{query}#shot-{shot}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="clapperboard studio", description="開啟本機逐鏡審閱介面",
        epilog="在瀏覽器開啟終端列印的 127.0.0.1 網址。可對照 take、逐鏡審閱並檢查組片與混音，按 Ctrl+C 關閉。",
    )
    parser.add_argument("work", help="作品識別名稱")
    parser.add_argument("--port", type=int, default=8090, help="本機埠號，0 由系統選擇")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port 必須介於 0 與 65535")
    try:
        with StudioServer(args.work, args.port) as server:
            from clapperboard.cli_output import ready

            ready(f"http://127.0.0.1:{server.server_port}/")
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except DATA_ERRORS as exc:
        print(f"Studio 啟動失敗：{exc}", file=sys.stderr)
        return 1
    return 0
