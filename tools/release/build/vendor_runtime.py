#!/usr/bin/env python3
"""Assemble the bundled runtime of the Clapperboard release package.

The release package is self-contained: it ships a CPython embeddable runtime, the
pinned Python wheels unpacked into its site-packages, and an FFmpeg subset. This
module builds that runtime from sources that already exist on the build machine -
no network access is used. The sources are:

* PSF CPython 3.14.10 Windows x64 embeddable archive (pinned SHA-256);
* the verified wheelhouse that already carries the locked distributions;
* the pinned FFmpeg build directory (ffmpeg.exe, ffprobe.exe and shared DLLs).

It writes runtime/ (interpreter, site-packages, ffmpeg) plus the wheel license
texts under license_root/wheels/<distribution>/, and records every file with its
SHA-256, source and license in runtime/manifest.json. The output is
deterministic: the manifest is sorted, uses LF and carries no absolute build path.

Usage::

    python build/vendor_runtime.py --stage <dir> [--psf-zip ... --wheelhouse ...
                                    --ffmpeg-build ...] [--json <file>]
    python build/vendor_runtime.py --check <stage-dir>

The builder calls the same functions, so a standalone run and the packaged build
agree byte for byte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

SCHEMA = "clapperboard-runtime-manifest/1"

PYTHON_VERSION = "3.14.10"
PYTHON_ARCHIVE = "python-3.14.10-embed-amd64.zip"
PYTHON_ARCHIVE_SHA256 = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
PYTHON_URL = "https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip"
PYTHON_LICENSE = "PSF-2.0"

# Public source release: the bundled-runtime inputs are supplied by the
# maintainer build machine through these environment variables; no personal
# path is committed.
DEFAULT_SOURCES = {
    "psf_zip": Path(os.environ.get("CLAPPERBOARD_PSF_STAGING", "vendor-staging")) / PYTHON_ARCHIVE,
    "wheelhouse": Path(os.environ.get("CLAPPERBOARD_WHEELHOUSE", "vendor-staging/wheelhouse")),
    "ffmpeg_build": Path(os.environ.get("CLAPPERBOARD_FFMPEG_BUILD", "vendor-staging/ffmpeg")) / FFMPEG_BUILD,
}

FFMPEG_VERSION = "n9.0.2-49-gc179411bbb"
FFMPEG_COMMIT = "c179411bbb"
FFMPEG_BUILD = "win64-gpl-shared-9.0"
FFMPEG_CONFIGURE = "--enable-gpl --enable-version3 (shared, Win64)"
FFMPEG_SOURCE = "https://github.com/FFmpeg/FFmpeg"
FFMPEG_LICENSE = "GPL-3.0-or-later"
FFMPEG_FILES = (
    "ffmpeg.exe", "ffprobe.exe",
    "avcodec-63.dll", "avdevice-63.dll", "avfilter-12.dll", "avformat-63.dll",
    "avutil-61.dll", "swresample-7.dll", "swscale-10.dll",
)

# Import closure of requirements.txt plus the plugin centre dependency. Names are
# the distribution names; the wheelhouse file name prefix is normalised below.
WHEELS = (
    ("mcp", "2.3.0"),
    ("mcp-types", "2.3.0"),
    ("pydantic", "2.14.3"),
    ("pydantic-core", "2.50.4"),
    ("annotated-types", "0.8.0"),
    ("typing-extensions", "4.16.0"),
    ("typing-inspection", "0.4.5"),
    ("pywin32", "312"),
    ("pillow", "13.0.0"),
    ("jsonschema", "4.26.0"),
    ("jsonschema-specifications", "2025.9.1"),
    ("referencing", "0.37.0"),
    ("rpds-py", "2026.9.1"),
    ("attrs", "26.1.0"),
    ("anyio", "4.16.0"),
    ("idna", "3.20"),
    ("httpx2", "2.16.2"),
    ("httpcore2", "2.16.2"),
    ("h11", "0.16.0"),
    ("truststore", "0.10.5"),
    ("pyjwt", "2.15.1"),
    ("cryptography", "50.0.2"),
    ("cffi", "2.1.1"),
    ("pycparser", "3.12"),
    ("starlette", "1.10.0"),
    ("sse-starlette", "3.7.0"),
    ("uvicorn", "0.54.0"),
    ("click", "8.5.1"),
    ("packaging", "26.3"),
    ("opentelemetry-api", "1.45.2"),
    ("python-multipart", "0.0.34"),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalise(name: str) -> str:
    return name.lower().replace("-", "_")


def find_wheel(wheelhouse: Path, name: str, version: str) -> Path:
    prefix = _normalise(name) + "-" + version + "-"
    matches = sorted(p for p in wheelhouse.glob("*.whl") if p.name.lower().startswith(prefix))
    if len(matches) != 1:
        raise SystemExit("wheelhouse does not carry exactly one " + name + "==" + version +
                         " wheel: " + repr([p.name for p in matches]))
    return matches[0]


def wheel_metadata(wheel: Path) -> dict:
    with zipfile.ZipFile(wheel) as archive:
        candidates = [n for n in archive.namelist()
                      if n.endswith(".dist-info/METADATA") and n.count("/") == 1]
        if len(candidates) != 1:
            raise SystemExit("cannot identify METADATA inside " + wheel.name)
        text = archive.read(candidates[0]).decode("utf-8", "replace")
    headers = {}
    for line in text.splitlines():
        if not line.strip():
            break
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        headers.setdefault(key.strip().lower(), value.strip())
    license_value = headers.get("license-expression") or headers.get("license") or ""
    if not license_value or license_value.upper() == "UNKNOWN":
        classifiers = [line for line in text.splitlines()
                       if line.lower().startswith("classifier: license")]
        license_value = "; ".join(c.split("::")[-1].strip() for c in classifiers) or "see wheel METADATA"
    license_value = license_value.splitlines()[0].strip()
    if len(license_value) > 120:
        license_value = license_value[:117] + "..."
    homepage = headers.get("home-page") or ""
    for line in text.splitlines():
        if line.lower().startswith("project-url:") and "homepage" in line.lower():
            homepage = line.split(":", 2)[-1].strip()
    return {"license": license_value, "homepage": homepage}


def extract_python(archive: Path, python_dir: Path) -> dict:
    if not archive.is_file():
        raise SystemExit("PSF runtime archive missing: " + str(archive))
    digest = sha256_file(archive)
    if digest != PYTHON_ARCHIVE_SHA256:
        raise SystemExit("PSF runtime archive SHA-256 mismatch: " + digest)
    if python_dir.exists():
        shutil.rmtree(python_dir)
    python_dir.mkdir(parents=True)
    with zipfile.ZipFile(archive) as source:
        source.extractall(python_dir)
    # The embeddable layout pins sys.path in python314._pth (and implies isolated
    # mode).  The package instead uses the standard prefix layout so that
    # Lib/site-packages is found and -E/-s remain the only isolation: removing
    # the ._pth file makes the interpreter resolve sys.path from its own location.
    for pth in python_dir.glob("python*._pth"):
        pth.unlink()
    (python_dir / "Lib" / "site-packages").mkdir(parents=True)
    return {"files": len([p for p in python_dir.rglob("*") if p.is_file()]),
            "archive_sha256": digest}


def extract_wheels(wheelhouse: Path, python_dir: Path, license_root: Path) -> list:
    site_packages = python_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    report = []
    for name, version in WHEELS:
        wheel = find_wheel(wheelhouse, name, version)
        metadata = wheel_metadata(wheel)
        with zipfile.ZipFile(wheel) as archive:
            members = [n for n in archive.namelist() if not n.endswith("/")]
            for member in members:
                archive.extract(member, site_packages)
            license_dir = license_root / "wheels" / _normalise(name)
            license_dir.mkdir(parents=True, exist_ok=True)
            license_files = []
            for member in members:
                name = member.rsplit("/", 1)[-1]
                suffix = Path(name).suffix.lower()
                if suffix in (".py", ".pyi", ".pyd", ".dll", ".exe", ".so", ".c", ".h",
                              ".json", ".pem", ".der"):
                    continue
                if re.match(r"(?i)^(licen[cs]e|copying|notice|authors?|copyright)([._-][\w.-]*)?$", name):
                    license_files.append(member)
            for member in license_files:
                target = license_dir / Path(member).name
                target.write_bytes(archive.read(member))
        report.append({"name": name, "version": version, "wheel": wheel.name,
                       "sha256": sha256_file(wheel), "files": len(members),
                       "license": metadata["license"], "homepage": metadata["homepage"],
                       "license_dir": "LICENSES/wheels/" + _normalise(name)})
    return report


def copy_ffmpeg(build_dir: Path, runtime_dir: Path) -> dict:
    bin_dir = build_dir / "bin"
    target = runtime_dir / "ffmpeg" / "bin"
    target.mkdir(parents=True, exist_ok=True)
    for name in FFMPEG_FILES:
        source = bin_dir / name
        if not source.is_file():
            raise SystemExit("pinned FFmpeg file missing: " + str(source))
        shutil.copyfile(source, target / name)
    license_source = build_dir / "LICENSE.txt"
    if not license_source.is_file():
        raise SystemExit("pinned FFmpeg license missing: " + str(license_source))
    shutil.copyfile(license_source, runtime_dir / "ffmpeg" / "LICENSE.txt")
    return {"version": FFMPEG_VERSION, "build": FFMPEG_BUILD, "commit": FFMPEG_COMMIT,
            "configure": FFMPEG_CONFIGURE, "source": FFMPEG_SOURCE,
            "license": FFMPEG_LICENSE, "files": len(FFMPEG_FILES) + 1}


def file_source(relative: str, wheel_by_dist: dict) -> tuple:
    if relative.startswith("python/"):
        return wheel_by_dist.get("__python__", ("CPython embeddable runtime", PYTHON_LICENSE))
    for dist, entry in wheel_by_dist.items():
        if dist != "__python__" and entry[2] and relative.startswith(entry[2]):
            return (entry[0] + "==" + entry[1], entry[3])
    if relative.startswith("ffmpeg/"):
        return ("FFmpeg " + FFMPEG_VERSION + " (" + FFMPEG_BUILD + ")", FFMPEG_LICENSE)
    return ("build-machine input", "UNKNOWN")


def build_manifest(runtime_dir: Path, python_report: dict, wheels: list, ffmpeg: dict) -> dict:
    wheel_by_dist = {"__python__": ("CPython " + PYTHON_VERSION + " embeddable runtime",
                                   PYTHON_LICENSE, None, None)}
    for entry in wheels:
        wheel_by_dist[entry["name"]] = (entry["name"], entry["version"],
                                        "python/Lib/site-packages/", entry["license"])
    files = []
    candidates = sorted((path.relative_to(runtime_dir).as_posix(), path)
                        for path in runtime_dir.rglob("*") if path.is_file())
    for relative, path in candidates:
        if relative == "manifest.json":
            continue
        source = license_value = None
        if relative.startswith("python/Lib/site-packages/"):
            bare = relative[len("python/Lib/site-packages/"):]
            for entry in wheels:
                if bare.lower().startswith(_normalise(entry["name"])):
                    source = entry["name"] + "==" + entry["version"]
                    license_value = entry["license"]
                    break
            if license_value is None:
                source, license_value = "Python wheel (bundled)", "see LICENSES/wheels/"
        elif relative.startswith("python/"):
            source, license_value = "CPython " + PYTHON_VERSION + " embeddable runtime", PYTHON_LICENSE
        elif relative.startswith("ffmpeg/"):
            source, license_value = "FFmpeg " + FFMPEG_VERSION + " (" + FFMPEG_BUILD + ")", FFMPEG_LICENSE
        files.append({"path": relative, "bytes": path.stat().st_size,
                      "sha256": sha256_file(path), "source": source, "license": license_value})
    payload = {
        "schema": SCHEMA,
        "product": "Clapperboard",
        "note": "per-file SHA-256, source and license for the bundled runtime; generated by "
                "tools/release/build/vendor_runtime.py from local sources, no network access",
        "python": {"implementation": "CPython", "version": PYTHON_VERSION, "bits": 64,
                   "url": PYTHON_URL, "archive": PYTHON_ARCHIVE,
                   "archive_sha256": python_report["archive_sha256"],
                   "license": PYTHON_LICENSE, "license_file": "python/LICENSE.txt",
                   "files": python_report["files"],
                   "layout_note": "python*._pth removed so sys.path resolves from the runtime root "
                                  "(Lib/site-packages is found; -E/-s keep the interpreter isolated)"},
        "wheels": wheels,
        "ffmpeg": ffmpeg,
        "totals": {"files": len(files), "bytes": sum(item["bytes"] for item in files)},
        "files": files,
    }
    return payload


def dump_json(path: Path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                    encoding="utf-8", newline="\n")


def verify(runtime_dir: Path) -> dict:
    manifest_path = runtime_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SystemExit("runtime manifest missing: " + str(manifest_path))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise SystemExit("unsupported runtime manifest schema: " + repr(manifest.get("schema")))
    problems = []
    listed = {item["path"] for item in manifest["files"]}
    for item in manifest["files"]:
        path = runtime_dir / item["path"]
        if not path.is_file():
            problems.append("missing: " + item["path"])
            continue
        if sha256_file(path) != item["sha256"]:
            problems.append("digest: " + item["path"])
    actual = {p.relative_to(runtime_dir).as_posix() for p in runtime_dir.rglob("*")
              if p.is_file() and p.relative_to(runtime_dir).as_posix() != "manifest.json"}
    for extra in sorted(actual - listed):
        problems.append("unlisted: " + extra)
    return {"ok": not problems, "files": len(manifest["files"]), "problems": problems,
            "manifest_sha256": sha256_file(manifest_path)}


def stage(runtime_dir: Path, sources: dict, license_root: Path) -> dict:
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    if (license_root / "wheels").exists():
        shutil.rmtree(license_root / "wheels")
    runtime_dir.mkdir(parents=True, exist_ok=True)
    python_report = extract_python(Path(sources["psf_zip"]), runtime_dir / "python")
    wheels = extract_wheels(Path(sources["wheelhouse"]), runtime_dir / "python", license_root)
    ffmpeg = copy_ffmpeg(Path(sources["ffmpeg_build"]), runtime_dir)
    manifest = build_manifest(runtime_dir, python_report, wheels, ffmpeg)
    dump_json(runtime_dir / "manifest.json", manifest)
    return {"manifest": manifest, "report": verify(runtime_dir)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Assemble the Clapperboard bundled runtime.")
    parser.add_argument("--stage", type=Path, help="stage directory (runtime/ and LICENSES/ are written below)")
    parser.add_argument("--check", type=Path, help="verify an existing runtime directory")
    parser.add_argument("--psf-zip", type=Path, default=DEFAULT_SOURCES["psf_zip"])
    parser.add_argument("--wheelhouse", type=Path, default=DEFAULT_SOURCES["wheelhouse"])
    parser.add_argument("--ffmpeg-build", type=Path, default=DEFAULT_SOURCES["ffmpeg_build"])
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.check:
        report = verify(args.check.resolve())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    if not args.stage:
        raise SystemExit("pass --stage <dir> or --check <runtime-dir>")
    stage_dir = args.stage.resolve()
    result = stage(stage_dir / "runtime",
                   {"psf_zip": args.psf_zip, "wheelhouse": args.wheelhouse,
                    "ffmpeg_build": args.ffmpeg_build},
                   stage_dir / "LICENSES")
    manifest = result["manifest"]
    report = {"runtime": str(stage_dir / "runtime"),
              "files": manifest["totals"]["files"], "bytes": manifest["totals"]["bytes"],
              "wheels": len(manifest["wheels"]), "ffmpeg": manifest["ffmpeg"]["version"],
              "python": manifest["python"]["version"], "verified": result["report"]["ok"],
              "manifest_sha256": result["report"]["manifest_sha256"]}
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        dump_json(args.json, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
