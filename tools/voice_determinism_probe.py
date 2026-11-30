"""Real VoxCPM2 determinism + sample-rate probe: same dialogue lines twice through the
plugin adapter.

This tool never calls voxcpm directly.  It installs the staged voice.voxcpm2 plugin
(1.1.1) into a throwaway plugin registry under the output directory, derives the same
per-line seeds the new-work runner sends (sha256(story spec sha256 + line index + text)
mod 2**31), and dispatches each line through:

    production.plugin_dispatch -> isolated plugin host -> adapter.py -> worker.py -> VoxCPM2

Every line runs in a fresh worker process (full model load), so two `run` invocations are
two independent passes over the same story spec.  `compare` reports per line whether the
WAV sha256 and the measured duration are identical and, when they are not, the remaining
variance.  Nothing under D:\\LS5\\data is written: the registry is copied from --source
into <out-dir>/plugins-<label>.

Usage:
    python tools/voice_determinism_probe.py run --spec story_spec.json --label pass1 ^
        --out D:\\LS5\\<local-workspace>\\voice-determinism\\pass1.json [--source DIR] [--lines 0,1,2]
    python tools/voice_determinism_probe.py run --spec story_spec.json --label pass2 ^
        --out D:\\LS5\\<local-workspace>\\voice-determinism\\pass2.json
    python tools/voice_determinism_probe.py compare --first pass1.json --second pass2.json ^
        --out comparison.json

A non-zero --seed-offset repeats a line with a deliberately different seed; it must change
the WAV (sensitivity control), which shows the reproducibility comes from the seed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from production import plugin_dispatch, plugin_registry  # noqa: E402
from tools import new_work_production as nw  # noqa: E402

CAPABILITY = nw.VOICE_CAPABILITY
PLUGIN = nw.VOICE_PLUGIN
PROBE_SCHEMA = "ls5-voice-determinism-probe/1"
COMPARISON_SCHEMA = "ls5-voice-determinism-comparison/1"
DEFAULT_SOURCE = REPO_ROOT / "plugins-work" / "voice-voxcpm2-v1.1.1"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plugin_files(version_dir: Path) -> dict[str, str]:
    return {path.relative_to(version_dir).as_posix(): sha256_file(path)
            for path in sorted(version_dir.rglob("*")) if path.is_file()}


def _forbidden_fallback() -> dict:
    raise RuntimeError("voice plugin unavailable; the probe never falls back to the core")


def _parse_lines(raw: str, available: int) -> list[int]:
    indexes = [int(item) for item in raw.split(",") if item.strip()]
    if not indexes or any(index < 0 or index >= available for index in indexes):
        raise SystemExit(f"--lines must be indexes in 0..{available - 1}")
    return indexes


def run_probe(args: argparse.Namespace) -> int:
    source = Path(args.source or DEFAULT_SOURCE).resolve()
    spec_path = Path(args.spec).resolve()
    out_path = Path(args.out).resolve()
    label = str(args.label or "pass")
    if not (source / "manifest.json").is_file():
        raise SystemExit(f"plugin source has no manifest: {source}")
    if not spec_path.is_file():
        raise SystemExit(f"story spec missing: {spec_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data_dir = out_path.parent / f"plugins-{label}"
    wav_dir = out_path.parent / f"wav-{label}"
    wav_dir.mkdir(parents=True, exist_ok=True)

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    story_spec_sha256 = sha256_file(spec_path)
    dialogue = spec.get("dialogue") or []
    indexes = (_parse_lines(args.lines, len(dialogue)) if args.lines
               else list(range(min(3, len(dialogue)))))
    installed = plugin_registry.install(data_dir, source)
    version = plugin_registry.installed_versions(data_dir).get(PLUGIN)
    version_dir = plugin_registry.plugins_root(data_dir) / PLUGIN / "versions" / str(version)
    lines: list[dict] = []
    started = time.monotonic()
    for index in indexes:
        cue = dialogue[index] if index < len(dialogue) else {}
        text = str(cue.get("text") or "").strip()
        if not text:
            raise SystemExit(f"dialogue line {index} has no text")
        seed = (nw.dialogue_seed(story_spec_sha256, index, text)
                + int(args.seed_offset)) % nw.VOICE_SEED_MODULUS
        line_id = f"line-{index:04d}"
        out_wav = wav_dir / f"{line_id}.wav"
        request = {"text": text, "out_wav": str(out_wav),
                   "device": args.device, "timesteps": int(args.timesteps),
                   "seed": seed, "line_id": line_id}
        at = time.monotonic()
        outcome = plugin_dispatch.dispatch(data_dir, CAPABILITY, request, _forbidden_fallback)
        elapsed_s = round(time.monotonic() - at, 3)
        if outcome.get("via") != "plugin":
            raise SystemExit(f"line {index}: dispatch did not run the plugin: "
                             f"{outcome.get('fallback_reason')!r}")
        reply = outcome.get("result") if isinstance(outcome.get("result"), dict) else {}
        if reply.get("ok") is not True:
            raise SystemExit(f"line {index}: adapter rejected the request: {reply!r}")
        measured = nw._speech_extent_ms(out_wav)
        lines.append({
            "index": index, "line_id": line_id, "text": text, "text_sha256":
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "seed": seed, "seed_source": reply.get("seed_source"),
            "seed_applied": reply.get("seed") == seed,
            "wav": str(out_wav), "wav_sha256": reply.get("sha256") or sha256_file(out_wav),
            "wav_bytes": out_wav.stat().st_size,
            "rate": reply.get("rate"), "sample_rate": reply.get("sample_rate"),
            "sample_rate_source": reply.get("sample_rate_source"),
            "samples": reply.get("samples"),
            "raw_ms": measured.get("raw_ms"), "speech_ms": measured.get("speech_ms"),
            "peak": measured.get("peak"),
            "load_s": reply.get("load_s"), "generate_s": reply.get("generate_s"),
            "elapsed_s": elapsed_s,
            "torch": reply.get("torch"), "device_name": reply.get("device_name"),
            "rng": reply.get("rng"), "optimize": reply.get("optimize"),
        })
    report = {
        "schema": PROBE_SCHEMA,
        "created_at": nw._now(),
        "label": label,
        "pass_elapsed_s": round(time.monotonic() - started, 3),
        "story_spec": str(spec_path),
        "story_spec_sha256": story_spec_sha256,
        "dialogue_lines": len(dialogue),
        "indexes": indexes,
        "plugin": {"id": PLUGIN, "version": version, "capability": CAPABILITY,
                   "source": str(source), "install": installed,
                   "files": _plugin_files(version_dir) if version_dir.is_dir() else {}},
        "seed_algorithm": nw.VOICE_SEED_ALGORITHM,
        "seed_offset": int(args.seed_offset),
        "device": args.device, "timesteps": int(args.timesteps),
        "lines": lines,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    summary = {"label": label, "out": str(out_path), "plugin_version": version,
               "story_spec_sha256": story_spec_sha256,
               "lines": [{"index": line["index"], "seed": line["seed"],
                          "wav_sha256": line["wav_sha256"],
                          "rate": line["rate"], "sample_rate_source":
                              line["sample_rate_source"],
                          "samples": line["samples"], "raw_ms": line["raw_ms"],
                          "speech_ms": line["speech_ms"],
                          "generate_s": line["generate_s"],
                          "seed_applied": line["seed_applied"]} for line in lines]}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def compare(args: argparse.Namespace) -> int:
    first_path = Path(args.first).resolve()
    second_path = Path(args.second).resolve()
    first = json.loads(first_path.read_text(encoding="utf-8"))
    second = json.loads(second_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    if first.get("schema") != PROBE_SCHEMA or second.get("schema") != PROBE_SCHEMA:
        problems.append("both inputs must be ls5-voice-determinism-probe/1")
    if first.get("story_spec_sha256") != second.get("story_spec_sha256"):
        problems.append("passes used different story specs")
    rows = {}
    for left, right in zip(first.get("lines") or [], second.get("lines") or []):
        index = left.get("index")
        if index != right.get("index"):
            problems.append(f"line order mismatch: {index} vs {right.get('index')}")
            continue
        raw_delta = (int(right.get("raw_ms") or 0) - int(left.get("raw_ms") or 0)) if (
            left.get("raw_ms") is not None and right.get("raw_ms") is not None) else None
        speech_delta = (int(right.get("speech_ms") or 0) - int(left.get("speech_ms") or 0)) if (
            left.get("speech_ms") is not None and right.get("speech_ms") is not None) else None
        rows[str(index)] = {
            "index": index, "seed": left.get("seed"), "seeds_equal": left.get("seed") == right.get("seed"),
            "sha256_first": left.get("wav_sha256"), "sha256_second": right.get("wav_sha256"),
            "bit_identical": left.get("wav_sha256") == right.get("wav_sha256"),
            "samples_first": left.get("samples"), "samples_second": right.get("samples"),
            "duration_identical": left.get("samples") == right.get("samples"),
            "rate_first": left.get("rate"), "rate_second": right.get("rate"),
            "rate_identical": left.get("rate") == right.get("rate"),
            "sample_rate_source": left.get("sample_rate_source"),
            "raw_ms_first": left.get("raw_ms"), "raw_ms_second": right.get("raw_ms"),
            "speech_ms_first": left.get("speech_ms"), "speech_ms_second": right.get("speech_ms"),
            "raw_ms_delta": raw_delta, "speech_ms_delta": speech_delta,
            "generate_s_first": left.get("generate_s"), "generate_s_second": right.get("generate_s"),
        }
    rows_list = list(rows.values())
    bit_identical = bool(rows_list) and all(row["bit_identical"] for row in rows_list)
    duration_identical = bool(rows_list) and all(row["duration_identical"] for row in rows_list)
    rates_equal = bool(rows_list) and all(row["rate_identical"] for row in rows_list)
    raw_deltas = [abs(row["raw_ms_delta"]) for row in rows_list if row["raw_ms_delta"] is not None]
    speech_deltas = [abs(row["speech_ms_delta"]) for row in rows_list if row["speech_ms_delta"] is not None]
    report = {
        "schema": COMPARISON_SCHEMA,
        "created_at": nw._now(),
        "first": str(first_path), "second": str(second_path),
        "story_spec_sha256": first.get("story_spec_sha256"),
        "plugin": first.get("plugin"), "device": first.get("device"),
        "timesteps": first.get("timesteps"),
        "lines": rows_list,
        "summary": {
            "lines": len(rows_list),
            "bit_identical": bit_identical,
            "duration_identical": duration_identical,
            "rates_equal": rates_equal,
            "rate": rows_list[0]["rate_first"] if rows_list else None,
            "max_abs_raw_ms_delta": max(raw_deltas) if raw_deltas else None,
            "max_abs_speech_ms_delta": max(speech_deltas) if speech_deltas else None,
            "residual": (None if bit_identical else
                         "WAV bytes differ across separate processes; durations "
                         f"identical={duration_identical}, max |speech_ms delta|="
                         f"{max(speech_deltas) if speech_deltas else 'n/a'}"),
        },
    }
    if problems:
        report["problems"] = problems
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    print(json.dumps({"out": str(out_path), **report["summary"]}, ensure_ascii=False))
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="one real pass over the story dialogue lines")
    run_parser.add_argument("--spec", required=True)
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--label", default="pass")
    run_parser.add_argument("--source", default=None)
    run_parser.add_argument("--lines", default=None, help="comma separated indexes")
    run_parser.add_argument("--device", default="cuda")
    run_parser.add_argument("--timesteps", type=int, default=10)
    run_parser.add_argument("--seed-offset", type=int, default=0,
                            help="sensitivity control: add N to every derived seed")
    run_parser.set_defaults(func=run_probe)
    compare_parser = sub.add_parser("compare", help="compare two probe passes")
    compare_parser.add_argument("--first", required=True)
    compare_parser.add_argument("--second", required=True)
    compare_parser.add_argument("--out", required=True)
    compare_parser.set_defaults(func=compare)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
