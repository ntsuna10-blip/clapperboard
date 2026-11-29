"""Blender freeze A/B evidence runner (0.3.0 fixed 96 frames vs 0.4.0 full-duration).

The root cause of the new-work freeze ratio is measurable and mechanical: blender.npr-scene
0.3.0 always rendered 96 frames per scene shot and padded every longer shot by cloning the
last frame with ffmpeg tpad.  This runner drives the *same* CLIPS stage request (e.g. the
one rebuilt from quality-20261130-0143's timeline: shots of 342 and 330 frames) through a
real Blender invocation for two plugin versions and measures, with the production
freezedetect filter (scale 256 + freezedetect n=-60dB d=0.35, same as
production.review_video_qc):

    frames / fps / resolution, render seconds, byte determinism (two repeats),
    cloned frame counts reported by the adapter, clip-level freeze ratio,
    and a master-equivalent freeze ratio (clips normalised to 1080x1920 and concatenated
    the way production.auto_producer._default_assemble does, so the number is directly
    comparable to the receipt's quality.freeze_ratio).

The report is <out>/freeze-ab-report.json (schema ls5-blender-freeze-ab/1). Nothing is
written outside --out and no formal data root is touched.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from production import plugin_host, review_video_qc  # noqa: E402

SCHEMA = "ls5-blender-freeze-ab/1"
FREEZE_FILTER = "scale=w='min(iw,256)':h=-2:flags=area,freezedetect=n=-60dB:d=0.35"
NORM_FILTER = ("trim=start_frame=0:end_frame=%d,setpts=PTS-STARTPTS,"
               "scale=1080:1920:flags=lanczos,setsar=1,fps=24,format=yuv420p")


def _sha256(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return review_video_qc.file_digest(stream, "sha256").hexdigest()


def _media_tools() -> tuple[str, str]:
    from production import auto_producer
    ffmpeg = Path(auto_producer.FFMPEG_DEFAULT)
    # production callers pin the shared review to the same ffmpeg tree
    review_video_qc.BIN = ffmpeg.parent
    ffprobe = ffmpeg.with_name("ffprobe.exe")
    return str(ffmpeg), str(ffprobe)


def _duration(ffprobe: str, path: Path) -> float | None:
    proc = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=60)
    try:
        return round(float(proc.stdout.strip()), 3)
    except (TypeError, ValueError):
        return None


def _freeze(ffmpeg: str, path: Path) -> dict[str, Any]:
    """Production freeze screen: same filter and interval parser as review_video_qc."""
    duration = _duration(str(Path(ffmpeg).with_name("ffprobe.exe")), path) or 0.0
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-v", "info", "-i", str(path),
         "-map", "0:v:0", "-vf", FREEZE_FILTER, "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    log = proc.stderr or ""
    intervals = review_video_qc.freeze_intervals(log, duration) if duration else []
    frozen = sum(int(high) - int(low) for low, high in intervals)
    return {"duration_s": duration, "freeze_intervals_ms": intervals, "frozen_ms": frozen,
            "freeze_ratio": round(frozen / (duration * 1000), 4) if duration else None}


def _probe(ffprobe: str, path: Path) -> dict[str, Any]:
    probe = review_video_qc.probe_media(path)
    video = review_video_qc.stream_of(probe, "video") or {}
    rate = review_video_qc._frame_rate(video) if video else None
    fps = None if rate is None else (int(rate) if rate.denominator == 1 else float(rate))
    return {"width": video.get("width"), "height": video.get("height"), "fps": fps,
            "codec": video.get("codec_name"), "pix_fmt": video.get("pix_fmt")}


def _master_equivalent(ffmpeg: str, clips: list[dict[str, Any]], out_dir: Path) -> Path:
    """Normalise + concatenate clips exactly like production _default_assemble (no audio)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    normalised = []
    for index, clip in enumerate(clips, start=1):
        target = out_dir / ("norm-%02d.mp4" % index)
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-i", clip["mp4"], "-vf",
             NORM_FILTER % int(clip["frames"]), "-an", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "18", "-pix_fmt", "yuv420p", str(target)],
            check=True, capture_output=True, timeout=300)
        normalised.append(target)
    concat = out_dir / "concat.txt"
    concat.write_text("".join("file '%s'\n" % item.name for item in normalised),
                      encoding="utf-8")
    joined = out_dir / "joined.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", concat.name,
                    "-c", "copy", joined.name], cwd=out_dir, check=True, capture_output=True,
                   timeout=120)
    master = out_dir / "master-equivalent.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(joined), "-c:v", "copy", str(master)],
                   check=True, capture_output=True, timeout=120)
    return master


def run_arm(plugin: Path, request: dict[str, Any], out: Path, *, repeats: int,
            timeout: float) -> dict[str, Any]:
    plugin = Path(plugin)
    manifest = json.loads((plugin / "manifest.json").read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    runs = []
    for repeat in range(repeats):
        run_dir = out / ("run-%d" % (repeat + 1))
        payload = json.loads(json.dumps(request))
        payload["out_dir"] = str(run_dir)
        reply = plugin_host.call(plugin, payload, timeout=timeout, manifest=manifest)
        if reply.get("ok") is not True:
            raise RuntimeError("%s@%s run %d failed: %s" % (
                manifest.get("id"), manifest.get("version"), repeat + 1,
                json.dumps(reply, ensure_ascii=False)[:400]))
        clips = []
        for entry in reply.get("clips") or []:
            mp4 = Path(str(entry.get("mp4") or ""))
            if not mp4.is_file():
                raise RuntimeError("clip missing: %s" % mp4)
            clips.append({"shot": int(entry["shot"]), "mp4": str(mp4.resolve()),
                          "sha256": _sha256(mp4), "bytes": mp4.stat().st_size,
                          "frames": int(entry.get("frames") or 0),
                          "rendered_frames": entry.get("rendered_frames"),
                          "cloned_frames": entry.get("cloned_frames"),
                          "scene_shot": entry.get("scene_shot")})
        clips.sort(key=lambda item: item["shot"])
        runs.append({"run": repeat + 1, "clips": clips, "reply": {
            "ok": reply.get("ok"), "render_s": reply.get("render_s"),
            "elapsed_s": reply.get("elapsed_s"), "scene_frames": reply.get("scene_frames"),
            "creative": reply.get("creative"), "settings": reply.get("settings")}})
    deterministic = len({tuple(clip["sha256"] for clip in run["clips"]) for run in runs}) == 1
    return {"plugin": str(plugin), "id": manifest.get("id"),
            "version": manifest.get("version"),
            "manifest_sha256": _sha256(plugin / "manifest.json"),
            "runs": runs, "deterministic": deterministic}


def _arm_metrics(ffmpeg: str, ffprobe: str, arm: dict[str, Any], out: Path) -> dict[str, Any]:
    clips = arm["runs"][0]["clips"]
    rows = []
    for clip in clips:
        rows.append({**clip, "probe": _probe(ffprobe, Path(clip["mp4"])),
                     "freeze": _freeze(ffmpeg, Path(clip["mp4"]))})
    total_ms = sum(row["freeze"]["duration_s"] * 1000 for row in rows)
    frozen_ms = sum(row["freeze"]["frozen_ms"] for row in rows)
    master = _master_equivalent(ffmpeg, clips, out / "master-equivalent")
    return {"clips": rows,
            "pooled_clip_freeze_ratio": round(frozen_ms / total_ms, 4) if total_ms else None,
            "cloned_frames": sum(int(clip.get("cloned_frames") or 0) for clip in clips),
            "render_s": arm["runs"][0]["reply"].get("render_s"),
            "elapsed_s": arm["runs"][0]["reply"].get("elapsed_s"),
            "master_equivalent": {"path": str(master), "sha256": _sha256(master),
                                  **_freeze(ffmpeg, master)}}


def _check(name: str, ok: bool, **detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), **detail}


def run(*, baseline_plugin: Path, plugin: Path, request: Path, out: Path,
        repeats: int = 2, timeout: float = 1800.0,
        null_request: Path | None = None) -> dict[str, Any]:
    template = json.loads(Path(request).read_text(encoding="utf-8"))
    if not isinstance(template, dict) or template.get("stage") != "CLIPS":
        raise ValueError(f"{request}: this runner only accepts a stage CLIPS request")
    out = Path(out)
    ffmpeg, ffprobe = _media_tools()
    report: dict[str, Any] = {
        "schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "request": {"path": str(request), "sha256": _sha256(Path(request)),
                    "shots": [{"shot": row["shot"],
                               "frames": int(row["end_frame"]) - int(row["start_frame"])}
                              for row in template.get("shots") or []],
                    "creative_sha256": None},
        "repeats": repeats, "arms": {}}
    from production import creative_binding
    creative = (template.get("params") or {}).get("creative")
    if creative:
        report["request"]["creative_sha256"] = creative_binding.digest(creative)
    for arm_name, arm_plugin in (("baseline_0_3_0", baseline_plugin), ("candidate", plugin)):
        arm = run_arm(Path(arm_plugin), template, out / "arms" / arm_name,
                      repeats=repeats, timeout=timeout)
        arm["metrics"] = _arm_metrics(ffmpeg, ffprobe, arm, out / "arms" / arm_name)
        report["arms"][arm_name] = arm
    if null_request is not None:
        null_template = json.loads(Path(null_request).read_text(encoding="utf-8"))
        null_arms = {}
        for arm_name, arm_plugin in (("baseline_0_3_0", baseline_plugin),
                                     ("candidate", plugin)):
            null_arms[arm_name] = run_arm(Path(arm_plugin), null_template,
                                          out / "null" / arm_name, repeats=1,
                                          timeout=timeout)
        report["null_96_frame_request"] = {
            "request": {"path": str(null_request), "sha256": _sha256(Path(null_request)),
                        "shots": [{"shot": row["shot"],
                                   "frames": int(row["end_frame"]) - int(row["start_frame"])}
                                  for row in null_template.get("shots") or []]},
            "arms": null_arms,
            "identical": ([clip["sha256"] for clip in null_arms["baseline_0_3_0"]["runs"][0]["clips"]]
                          == [clip["sha256"] for clip in null_arms["candidate"]["runs"][0]["clips"]]),
        }
    baseline = report["arms"]["baseline_0_3_0"]["metrics"]
    candidate = report["arms"]["candidate"]["metrics"]
    base_ratio = baseline["master_equivalent"]["freeze_ratio"]
    cand_ratio = candidate["master_equivalent"]["freeze_ratio"]
    checks = [
        _check("baseline_reproduces_reported_freeze", base_ratio is not None and base_ratio >= 0.7,
               baseline_master_freeze_ratio=base_ratio,
               note="0.3.0 must reproduce the ~0.79 receipt freeze ratio on the same take"),
        _check("freeze_ratio_reduced_substantially", cand_ratio is not None and base_ratio is not None
               and cand_ratio <= 0.2 * base_ratio,
               baseline=cand_ratio, expected="<= 20% of baseline",
               baseline_master_freeze_ratio=base_ratio, candidate_master_freeze_ratio=cand_ratio),
        _check("no_padded_frames", candidate["cloned_frames"] == 0,
               baseline_cloned_frames=baseline["cloned_frames"],
               candidate_cloned_frames=candidate["cloned_frames"]),
        _check("specs_unchanged", all(
            row["probe"]["width"] == 540 and row["probe"]["height"] == 960
            and row["probe"]["fps"] == 24 for row in candidate["clips"]),
            clips=[{"shot": row["shot"], "probe": row["probe"]} for row in candidate["clips"]]),
        _check("frames_match_request", all(
            row["frames"] == next(shot["frames"] for shot in report["request"]["shots"]
                                  if shot["shot"] == row["shot"])
            for row in candidate["clips"]),
            frames={str(row["shot"]): row["frames"] for row in candidate["clips"]}),
        _check("deterministic_candidate", report["arms"]["candidate"]["deterministic"],
               baseline=report["arms"]["baseline_0_3_0"]["deterministic"]),
        _check("baseline_deterministic", report["arms"]["baseline_0_3_0"]["deterministic"]),
    ]
    if "null_96_frame_request" in report:
        checks.append(_check("null_96_frame_byte_identical",
                             report["null_96_frame_request"]["identical"],
                             note="the 96-frame request still takes the exact 0.3.0 code path"))
    report["checks"] = checks
    report["verdict"] = "PASS" if all(check["ok"] for check in checks) else "FAIL"
    out.mkdir(parents=True, exist_ok=True)
    (out / "freeze-ab-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Blender full-duration vs tpad freeze A/B")
    parser.add_argument("--baseline-plugin", required=True, type=Path,
                        help="0.3.0 plugin directory (fixed 96 frames + tpad)")
    parser.add_argument("--plugin", required=True, type=Path,
                        help="0.4.0 plugin directory (full-duration render)")
    parser.add_argument("--request", required=True, type=Path,
                        help="CLIPS stage request template (out_dir is replaced per run)")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--null-request", type=Path, default=None,
                        help="optional 96-frame request to check byte identity")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=1800.0)
    args = parser.parse_args(argv)
    report = run(baseline_plugin=args.baseline_plugin, plugin=args.plugin,
                 request=args.request, out=args.out, repeats=max(1, args.repeats),
                 timeout=args.timeout, null_request=args.null_request)
    for check in report["checks"]:
        print(("PASS" if check["ok"] else "FAIL"), check["name"])
    print("verdict", report["verdict"], "->", args.out / "freeze-ab-report.json")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
