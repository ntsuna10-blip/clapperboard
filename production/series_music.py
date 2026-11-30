"""Deterministic series music-bed mix for the formal new-work assemble stage.

The new-work pipeline's ASSEMBLE stage mixed only dialogue over silence (or a legacy
"inputs/bgm.wav" at a fixed -10 dB with no ducking).  This module adds an optional,
properly gain-staged second track:

    ASSET      a locally generated WAV bed plus a sidecar manifest that records the
               asset sha256, license and model/prompt provenance.  A manifest whose
               recorded sha256 does not match the file fails closed; a bed with no
               manifest is accepted but recorded as license "unknown".
    MIX        one deterministic FFmpeg filter_complex.  The dialogue bus keeps the
               exact per-line delay/amix/pad timing of the dialogue-only path, the bed
               is trimmed/looped to the timeline, high-passed, gain-staged by
               music_gain_db and keyed to the dialogue bus with sidechaincompress
               (voice-keyed ducking).  The premix then receives the pipeline's existing
               delivery loudness normalisation (loudnorm=I=-14:TP=-1.5:LRA=11), the
               same 48 kHz mono format, a short tail fade and the exact sample-count
               pad/trim used by the dialogue-only path.
    NO MUSIC   production.auto_producer._default_assemble is used unchanged; this
               module is never imported by that path, so a run without the option
               keeps the exact legacy command list and bytes.

Schemas: ls5-series-music-mix/1 (mix evidence), ls5-series-music-asset/1 (asset manifest).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from production import auto_producer, assemble_comfy

SCHEMA = "ls5-series-music-mix/1"
ASSET_SCHEMA = "ls5-series-music-asset/1"
BED_FILENAME = "bed.wav"
BED_RELATIVE = Path("inputs") / "music"
FPS = 24
SAMPLES_PER_FRAME = 2000  # 48000 Hz / 24 fps
DEFAULT_MUSIC_GAIN_DB = -16.0
MUSIC_GAIN_DB_RANGE = (-60.0, 0.0)
MUSIC_HIGHPASS_HZ = 100.0
TAIL_FADE_S = 0.15
# Voice-keyed downward compression.  threshold/ratio decide the static ducking depth;
# attack/release keep consonants from opening the bed too early and recover quickly
# between lines.  detection="rms" ignores isolated sample peaks in the TTS bus.
DUCKING: dict[str, Any] = {
    "filter": "sidechaincompress",
    "threshold": 0.05,
    "ratio": 8.0,
    "attack_ms": 20.0,
    "release_ms": 350.0,
    "makeup": 1.0,
    "level_sc": 1.0,
    "detection": "rms",
    "key": "dialogue-voice-bus",
}
LOUDNORM_FILTER = assemble_comfy.LOUDNORM_FILTER
MANIFEST_NAMES = ("manifest.json",)


class MusicBedError(RuntimeError):
    """Fail-closed rejection of an unavailable, changing or unverified music asset."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_gain_db(value: Any) -> float:
    try:
        gain = float(value)
    except (TypeError, ValueError):
        raise MusicBedError("MUSIC_GAIN_INVALID",
                            f"music gain must be a number, got {value!r}") from None
    low, high = MUSIC_GAIN_DB_RANGE
    if not low <= gain <= high:
        raise MusicBedError(
            "MUSIC_GAIN_INVALID",
            f"music gain {gain:g} dB is outside the documented range {low:g}..{high:g} dB")
    return round(gain, 2)


def _ffprobe_json(path: Path) -> dict[str, Any]:
    ffprobe = Path(auto_producer.FFMPEG_DEFAULT).with_name("ffprobe.exe")
    try:
        proc = subprocess.run(
            [str(ffprobe), "-v", "error", "-show_entries",
             "stream=codec_name,sample_rate,channels,duration",
             "-select_streams", "a:0", "-of", "json", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MusicBedError("MUSIC_ASSET_UNREADABLE",
                            f"cannot probe music bed {path}: {exc}") from exc
    if proc.returncode != 0:
        raise MusicBedError(
            "MUSIC_ASSET_UNREADABLE",
            f"music bed is not decodable audio: {path} ({proc.stderr.strip()[:200]})")
    try:
        stream = json.loads(proc.stdout)["streams"][0]
        duration = float(stream.get("duration"))
        sample_rate = int(stream["sample_rate"])
        channels = int(stream["channels"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise MusicBedError("MUSIC_ASSET_UNREADABLE",
                            f"music bed has no usable audio stream: {path}") from exc
    if duration <= 0 or sample_rate <= 0 or channels <= 0:
        raise MusicBedError("MUSIC_ASSET_UNREADABLE",
                            f"music bed has invalid stream metadata: {path}")
    return {"codec": stream.get("codec_name"), "sample_rate": sample_rate,
            "channels": channels, "duration_s": round(duration, 3)}


def _asset_manifest(bed: Path) -> Path | None:
    for name in MANIFEST_NAMES:
        candidate = bed.parent / name
        if candidate.is_file():
            return candidate
    sidecar = bed.with_suffix(".json")
    if sidecar.is_file():
        return sidecar
    return None


def _manifest_sha256(manifest: dict[str, Any]) -> str | None:
    asset = manifest.get("asset")
    if isinstance(asset, dict) and isinstance(asset.get("sha256"), str):
        return asset["sha256"]
    for key in ("sha256", "output_sha256"):
        if isinstance(manifest.get(key), str):
            return manifest[key]
    return None


def load_asset(bed: Path | str) -> dict[str, Any]:
    """Verify one music bed file and return its provenance block (fail closed)."""
    path = Path(bed)
    if not path.is_file():
        raise MusicBedError("MUSIC_ASSET_MISSING", f"music bed not found: {path}")
    sha256 = sha256_file(path)
    audio = _ffprobe_json(path)
    license_block: Any = "unknown"
    model: dict[str, Any] = {}
    prompt: dict[str, Any] = {}
    manifest_path = _asset_manifest(path)
    if manifest_path is not None:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise MusicBedError(
                "MUSIC_ASSET_MANIFEST_INVALID",
                f"cannot read music asset manifest {manifest_path}: {exc}") from exc
        if not isinstance(manifest, dict):
            raise MusicBedError("MUSIC_ASSET_MANIFEST_INVALID",
                                f"music asset manifest is not an object: {manifest_path}")
        declared = _manifest_sha256(manifest)
        if declared is not None and declared != sha256:
            raise MusicBedError(
                "MUSIC_ASSET_SHA256_MISMATCH",
                f"music asset manifest {manifest_path} declares sha256 {declared} but "
                f"{path} is {sha256}; the asset changed after generation - refusing to mix it")
        license_block = manifest.get("license") or "unknown"
        generation = manifest.get("generation")
        if isinstance(generation, dict):
            for key in ("tool", "tool_version", "ace_tag", "ace_commit", "model_repo",
                        "model_revision", "checkpoint_sha256", "mode"):
                if generation.get(key) not in (None, ""):
                    model[key] = generation[key]
            if isinstance(generation.get("prompt"), dict):
                prompt = {key: generation["prompt"].get(key) for key in
                          ("caption", "lyrics", "instrumental")}
            if isinstance(generation.get("settings"), dict):
                prompt["settings"] = {key: generation["settings"].get(key) for key in
                                      ("seed", "seeds", "inference_steps", "shift",
                                       "bpm", "keyscale", "duration_requested_s")}
    license_name = (license_block.get("model_license")
                    if isinstance(license_block, dict) else license_block)
    return {
        "source_path": str(path.resolve()),
        "sha256": sha256,
        "bytes": path.stat().st_size,
        "audio": audio,
        "manifest_path": str(manifest_path.resolve()) if manifest_path else None,
        "license": license_name,
        "license_block": license_block,
        "model": model,
        "prompt": prompt,
    }


def stage_bed(workspace: Path, asset: dict[str, Any]) -> dict[str, Any]:
    """Copy the verified bed into the job workspace; byte-identical, under RunScope."""
    target = Path(workspace) / BED_RELATIVE / BED_FILENAME
    target.parent.mkdir(parents=True, exist_ok=True)
    source = Path(asset["source_path"])
    target.write_bytes(source.read_bytes())
    sha256 = sha256_file(target)
    if sha256 != asset["sha256"]:
        raise MusicBedError(
            "MUSIC_ASSET_COPY_MISMATCH",
            f"staged music bed {target} is {sha256}, expected {asset['sha256']}")
    evidence = {
        "schema": SCHEMA,
        "bed": {"path": str(target), "sha256": sha256,
                "bytes": target.stat().st_size,
                "source_path": asset["source_path"],
                "duration_s": asset["audio"]["duration_s"],
                "sample_rate": asset["audio"]["sample_rate"],
                "channels": asset["audio"]["channels"]},
        "license": asset["license"],
        "manifest_path": asset.get("manifest_path"),
        "model": asset.get("model") or {},
        "prompt": asset.get("prompt") or {},
    }
    (target.parent / "music.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**evidence["bed"], "manifest": str(target.parent / "music.json")}


def build_filter_graph(*, total_frames: int, cues: list[dict[str, Any]],
                       music_gain_db: float, dialogue_lines: list[int]) -> dict[str, Any]:
    """Build the deterministic 3-track mix graph (music / voice sidechain / premix).

    cues are the timeline cues with start_ms; dialogue_lines is the ordered list of cue
    positions whose wav exists, matching ffmpeg inputs 1..N (input 0 is the music bed).
    """
    if total_frames <= 0:
        raise MusicBedError("MUSIC_TIMELINE_INVALID", "timeline has no frames to mix")
    gain = validate_gain_db(music_gain_db)
    total_duration = total_frames / FPS
    total_samples = total_frames * SAMPLES_PER_FRAME
    filters = [
        f"[0:a]atrim=0:{total_duration:.6f},aresample=48000,"
        f"aformat=channel_layouts=mono,highpass=f={MUSIC_HIGHPASS_HZ:g},"
        f"volume={gain:g}dB[music]"
    ]
    voice_labels: list[str] = []
    for input_index, position in enumerate(dialogue_lines, start=1):
        cue = cues[position]
        label = f"[d{cue['index']}]"
        start_ms = int(cue["start_ms"])
        filters.append(
            f"[{input_index}:a]aresample=48000,aformat=channel_layouts=mono,"
            f"adelay={start_ms}|{start_ms}{label}")
        voice_labels.append(label)
    if not voice_labels:
        raise MusicBedError("MUSIC_TIMELINE_INVALID",
                            "no dialogue wav is available for the voice bus")
    # duration=longest keeps every delayed line; duration=first would truncate the bus
    # at the first line's wav length and silently drop later dialogue.
    filters.append(
        f"{''.join(voice_labels)}amix=inputs={len(voice_labels)}:duration=longest:"
        f"normalize=0,apad=whole_len={total_samples}[voice]")
    filters.append("[voice]asplit=2[sc][vox]")
    filters.append(
        f"[music][sc]{DUCKING['filter']}=threshold={DUCKING['threshold']:g}:"
        f"ratio={DUCKING['ratio']:g}:attack={DUCKING['attack_ms']:g}:"
        f"release={DUCKING['release_ms']:g}:makeup={DUCKING['makeup']:g}:"
        f"level_sc={DUCKING['level_sc']:g}:detection={DUCKING['detection']}[ducked]")
    fade_start = max(0.0, total_duration - TAIL_FADE_S)
    filters.append(
        f"[vox][ducked]amix=inputs=2:duration=first:normalize=0,{LOUDNORM_FILTER},"
        f"aresample=48000,aformat=channel_layouts=mono,asetpts=PTS-STARTPTS,"
        f"afade=t=out:st={fade_start:.6f}:d={TAIL_FADE_S:.3f},"
        f"apad=whole_len={total_samples},"
        f"atrim=start_sample=0:end_sample={total_samples},"
        f"asetpts=PTS-STARTPTS[aout]")
    return {
        "schema": SCHEMA + "/graph",
        "inputs": ["[0:a] music bed"] + [f"[{i}:a] dialogue line {index}"
                                        for i, index in enumerate(dialogue_lines, start=1)],
        "filters": filters,
        "output": "[aout]",
        "total_frames": total_frames,
        "total_duration_s": round(total_duration, 6),
        "total_samples": total_samples,
        "music_gain_db": gain,
        "music_highpass_hz": MUSIC_HIGHPASS_HZ,
        "ducking": dict(DUCKING),
        "loudnorm": LOUDNORM_FILTER,
        "tail_fade_s": TAIL_FADE_S,
    }


def available_dialogue_lines(workspace: Path, cues: list[dict[str, Any]]) -> list[int]:
    """Cue positions whose line wav exists, in timeline order (the legacy convention)."""
    positions: list[int] = []
    for position, cue in enumerate(cues):
        wav = Path(workspace) / "inputs" / "dialogue" / f"line-{cue['index']:04d}.wav"
        if wav.is_file():
            positions.append(position)
    return positions


def render_soundtrack(*, workspace: Path, timeline: dict[str, Any],
                      cues: list[dict[str, Any]], bed_path: Path,
                      music_gain_db: float, out_path: Path) -> dict[str, Any]:
    """Render the ducked music+voice premix to a 48 kHz mono PCM wav (deterministic)."""
    positions = available_dialogue_lines(workspace, cues)
    graph = build_filter_graph(total_frames=int(timeline["total_frames"]), cues=cues,
                               music_gain_db=music_gain_db, dialogue_lines=positions)
    inputs = ["-stream_loop", "-1", "-i", str(bed_path)]
    for position in positions:
        cue = cues[position]
        wav = Path(workspace) / "inputs" / "dialogue" / f"line-{cue['index']:04d}.wav"
        inputs.extend(["-i", str(wav)])
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    command = [str(auto_producer.FFMPEG_DEFAULT), "-v", "error", "-y", *inputs,
               "-filter_complex", ";".join(graph["filters"]),
               "-map", graph["output"], "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1",
               str(out_path)]
    try:
        subprocess.run(command, check=True, timeout=180)
    except (OSError, subprocess.CalledProcessError, subprocess.SubprocessError) as exc:
        raise MusicBedError("MUSIC_MIX_FAILED",
                            f"FFmpeg music mix failed: {exc}") from exc
    if not out_path.is_file() or out_path.stat().st_size <= 44:
        raise MusicBedError("MUSIC_MIX_FAILED", f"music mix produced no audio: {out_path}")
    return {
        "schema": SCHEMA,
        "engine": "ffmpeg filter_complex (deterministic)",
        "ffmpeg": str(auto_producer.FFMPEG_DEFAULT),
        "graph": graph,
        "premix": {"path": str(out_path), "sha256": sha256_file(out_path),
                   "bytes": out_path.stat().st_size,
                   "samples": graph["total_samples"]},
        "input_count": len(positions) + 1,
        "dialogue_lines": len(positions),
    }


def mix_evidence(*, asset: dict[str, Any], staged_bed: dict[str, Any],
                 render: dict[str, Any], gain_db: float,
                 source: str, source_work_id: str | None) -> dict[str, Any]:
    """Compact receipt/series-state block for an enabled music mix."""
    return {
        "schema": SCHEMA,
        "enabled": True,
        "source": source,
        "source_work_id": source_work_id,
        "gain_db": validate_gain_db(gain_db),
        "asset": {
            "source_path": asset["source_path"],
            "sha256": asset["sha256"],
            "bytes": asset["bytes"],
            "audio": asset["audio"],
            "manifest_path": asset.get("manifest_path"),
            "staged_path": staged_bed.get("path"),
            "staged_sha256": staged_bed.get("sha256"),
        },
        "license": asset["license"],
        "model": asset.get("model") or {},
        "prompt": asset.get("prompt") or {},
        "ducking": dict(DUCKING),
        "loudnorm": LOUDNORM_FILTER,
        "music_highpass_hz": MUSIC_HIGHPASS_HZ,
        "engine": "ffmpeg filter_complex",
        "premix": render.get("premix"),
        "graph_sha256": graph_sha256(render.get("graph") or {}),
    }


def graph_sha256(graph: dict[str, Any]) -> str:
    material = json.dumps(graph.get("filters") or [], ensure_ascii=False,
                          sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(material).hexdigest()
