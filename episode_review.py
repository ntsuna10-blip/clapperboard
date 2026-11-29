"""Read the verified first-episode MP4 review bundle."""
from contextlib import closing
from hashlib import sha256
from html import escape
import json
from os import fsync
from pathlib import Path
import re
import sqlite3
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory
import wave
from zipfile import ZipFile, ZipInfo

from content_index import digest_json
from episode_animatic import PACKAGE_FILES, SCORED_FILES, bounded_read
from episode_library import plain_entry
from production.episode_foley import read_pcm
from production.review_subtitles import RANGE, VERSION as SUBTITLE_VERSION, retime_subtitles
from production.review_video_qc import require_zero_origin, validate_quality_record
from production.source_inventory import validate_inventory
from production_plan import read_first_episode

REVIEW_STATUS = "/api/production/first-episode/video-review"
REVIEW_MEDIA = "/first-episode/video-review/"
BUNDLE = "EP01-review-export-v1"
COMFY_BUNDLE = "EP01-comfy-assembly-review-v1"
COMFY_HISTORY = "EP01-comfy-review-versions"
COMFY_REVIEW = "COMFY_ASSEMBLY_REVIEW"
MP4_NAME = "ep01-animatic-review.mp4"
PHONE_NAME = "ep01-phone-review.mp4"
PHONE_DIR = "EP01-phone-reviews"
WAV_NAME = "ep01-dialogue.wav"
FOLEY_NAME = "ep01-effects.wav"
SOURCES_NAME = "ep01-sources.json"
SRT_NAME = "ep01-zh-TW.srt"
VTT_NAME = "ep01-zh-TW.vtt"
MANIFEST = "manifest.json"
ARCHIVE_NAME = "ep01-review.zip"
CHECKSUM_NAME = "SHA256SUMS.txt"
BASE_FILES = {
    MP4_NAME: ("video/mp4", 64 * (1024 ** 2)),
    WAV_NAME: ("audio/wav", 9_000_000),
    SRT_NAME: ("text/plain; charset=utf-8", 64_000),
}
FILES = {**BASE_FILES, FOLEY_NAME: ("audio/wav", 9_000_000),
         SOURCES_NAME: ("application/json; charset=utf-8", 64_000)}
INVENTORY_FILES = set(PACKAGE_FILES) | set(SCORED_FILES) | {"index.html", "player.css", "player.js", "motion.js"}


def portable_review(record):
    return set(record["files"]) == set(FILES) and "content_qc" in record["technical_checks"]


def webvtt(subtitles):
    cues = []
    text = subtitles.decode("utf-8-sig").replace("\r\n", "\n").strip()
    for number, block in enumerate(text.split("\n\n"), 1):
        index, timing, *lines = block.split("\n")
        if index != str(number) or not RANGE.fullmatch(timing) or not lines:
            raise ValueError("Invalid review subtitles")
        positioned = timing.replace(",", ".") + " line:74% position:50% size:88% align:center"
        cues.append("\n".join((index, positioned, *(escape(line, quote=False) for line in lines))))
    return ("WEBVTT\n\n" + "\n\n".join(cues) + "\n").encode("utf-8")


def check_review_format(probe):
    streams = probe["streams"]
    if len(streams) != 2:
        raise ValueError("Expected exactly one video and one audio stream")
    picture, sound = streams
    if (picture["codec_name"], picture["width"], picture["height"], picture["avg_frame_rate"],
        picture["pix_fmt"], picture["nb_frames"]) != ("h264", 1080, 1920, "24/1", "yuv420p", "2112"):
        raise ValueError("Video stream does not match the locked episode format")
    if (sound["codec_name"], sound["sample_rate"], sound["channels"]) != ("aac", "48000", 1):
        raise ValueError("Audio stream does not match the expected review mix")
    if not all(abs(float(str(item["duration"])) - 88) <= 1 / 24
               for item in (picture, sound, probe["format"])):
        raise ValueError("Review audio and picture must span the 88-second timeline")


class EpisodeReview:
    review_kind = "ANIMATIC_REVIEW"

    def __init__(self, data_dir: Path):
        self.directory = data_dir / BUNDLE

    def manifest(self):
        if any(plain_entry(path, S_ISDIR) is None for path in (self.directory.parent, self.directory)):
            raise FileNotFoundError("No MP4 review bundle")
        record = json.loads(bounded_read(self.directory / MANIFEST, 64_000))
        source = record["source"]
        if (record["status"], record["technical_checks"]["full_decode"], source["plan_sha256"]) != (
            self.review_kind, "PASS", read_first_episode()["source_sha256"],
        ):
            raise ValueError("MP4 review has no decode evidence for the current episode")
        quality = record["technical_checks"].get("content_qc")
        if "reaction" in source or quality is not None:
            validate_quality_record(quality, duration_ms=88_000)
            require_zero_origin(record["probe"])
        files = record["files"]
        if not set(BASE_FILES) <= set(files) <= set(FILES) or not all(
            re.fullmatch(r"[0-9a-f]{64}", digest) for digest in files.values()
        ):
            raise ValueError("Review files differ from the export contract")
        if files[WAV_NAME] != source["audio_review_sha256"] or files[SRT_NAME] != source["files"]["dialogue.srt"]:
            raise ValueError("Review attachments differ from their source")
        has_foley = FOLEY_NAME in files
        if has_foley != ("sound_design" in source):
            raise ValueError("Foley attachment does not match the mix profile")
        if has_foley:
            version = source["sound_design"]["version"]
            if files[FOLEY_NAME] != source["files"]["effects.wav"] or not isinstance(version, str) or not version:
                raise ValueError("Foley differs from its source")
        source_digest = source["files"].get("sources.json")
        if files.get(SOURCES_NAME) != source_digest:
            raise ValueError("Source inventory differs from its source")
        check_review_format(record["probe"])
        return record

    def read(self, name, manifest):
        mime, limit = FILES[name]
        if name not in manifest["files"]:
            raise FileNotFoundError("Review attachment is absent")
        body = bounded_read(self.directory / name, limit)
        if sha256(body).hexdigest() != manifest["files"][name]:
            raise ValueError("Review file does not match manifest")
        if name == MP4_NAME and body[4:8] != b"ftyp":
            raise ValueError("Review output is missing the MP4 header")
        if name == SRT_NAME and "subtitle_timing" in manifest["source"]:
            source = manifest["source"]
            folder = self.directory.parent / "VOAI-ep01-dialogue-review-v1"
            if source["subtitle_timing"] != SUBTITLE_VERSION or plain_entry(folder, S_ISDIR) is None:
                raise ValueError("Retimed subtitle source is missing")
            original = bounded_read(folder / "ep01-dialogue-review.srt", 64_000)
            dry_audio = bounded_read(folder / "ep01-dialogue-review-88s.wav", 9_000_000)
            digest = sha256(dry_audio).hexdigest()
            expected, _ = retime_subtitles(original, read_first_episode()["plan"], digest)
            if (digest != source["audio_review_sha256"] or sha256(original).hexdigest() != source["source_subtitle_sha256"]
                    or body != expected):
                raise ValueError("Review subtitles differ from the verified timing")
        if name == FOLEY_NAME:
            try:
                read_pcm(body)
            except (EOFError, wave.Error) as error:
                raise ValueError("Invalid Foley WAV") from error
        if name == SOURCES_NAME:
            validate_inventory(json.loads(body), manifest["source"], read_first_episode()["plan"],
                               manifest["files"][WAV_NAME], manifest["files"][SRT_NAME], INVENTORY_FILES)
        return mime, body

    def verified_manifest(self):
        record = self.manifest()
        for name in record["files"]:
            self.read(name, record)
        return record

    def status(self):
        try:
            record = self.verified_manifest()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {"available": False}
        return {"available": True, "status": record["status"], "foley": FOLEY_NAME in record["files"],
                "sources": SOURCES_NAME in record["files"], "bundle_sha256": digest_json(record),
                "portable": portable_review(record)}

    def write_archive(self, output, *, bundle_sha256):
        record = self.manifest()
        if digest_json(record) != bundle_sha256 or not portable_review(record):
            raise ValueError("A complete review of the requested version is required")
        picture, sound = record["probe"]["streams"]
        manifest = json.dumps({
            "schema_version": 1,
            "bundle_sha256": bundle_sha256,
            "status": record["status"],
            "plan_sha256": record["source"]["plan_sha256"],
            "files": record["files"],
            "technical_checks": {key: record["technical_checks"][key] for key in ("full_decode", "content_qc")},
            "video": {key: picture[key] for key in ("codec_name", "width", "height", "avg_frame_rate", "pix_fmt", "nb_frames")},
            "audio": {key: sound[key] for key in ("codec_name", "sample_rate", "channels")},
            "duration_seconds": float(str(record["probe"]["format"]["duration"])),
        }, ensure_ascii=False).encode("utf-8")
        checksums = {**record["files"], MANIFEST: sha256(manifest).hexdigest()}
        with ZipFile(output, "w") as archive:
            for name in sorted(FILES):
                _, body = self.read(name, record)
                archive.writestr(ZipInfo(name), body)
            archive.writestr(ZipInfo(MANIFEST), manifest)
            archive.writestr(ZipInfo(CHECKSUM_NAME), "".join(
                f"{digest}  {name}\n" for name, digest in sorted(checksums.items())
            ))
        if digest_json(self.manifest()) != bundle_sha256:
            raise ValueError("Review version changed while preparing the package")

    def serve(self, name, *, bundle_sha256=None):
        if name not in {MANIFEST, VTT_NAME} and name not in FILES:
            raise FileNotFoundError("Review asset is not allowlisted")
        if name == MANIFEST:
            record = self.verified_manifest()
            if bundle_sha256 is not None and digest_json(record) != bundle_sha256:
                raise ValueError("The requested review bundle changed")
            return "application/json; charset=utf-8", json.dumps(record, ensure_ascii=False).encode("utf-8")
        record = self.manifest()
        if bundle_sha256 is not None and digest_json(record) != bundle_sha256:
            raise ValueError("The requested review bundle changed")
        if name == VTT_NAME:
            if bundle_sha256 is None:
                raise ValueError("A review version is required for playback captions")
            _, subtitles = self.read(SRT_NAME, record)
            return "text/vtt; charset=utf-8", webvtt(subtitles)
        return self.read(name, record)


class ComfyEpisodeReview(EpisodeReview):
    review_kind = COMFY_REVIEW

    def __init__(self, data_dir, *, directory=None, version=None):
        self.data_dir = data_dir
        self.directory = directory if directory is not None else data_dir / COMFY_BUNDLE
        self.version = version

    def package_manifest(self):
        record = super().manifest()
        if not portable_review(record):
            raise ValueError("A complete Comfy review package is required")
        if self.version is not None and digest_json(record) != self.version:
            raise ValueError("The installed review file differs from its selected version")
        return record

    def manifest(self):
        record = self.package_manifest()
        try:
            uri = (self.data_dir / "receipts.sqlite3").resolve().as_uri()
            with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
                seal = db.execute("SELECT operation_id, source_sha256 FROM comfy_assembly_reviews_v1 WHERE bundle_sha256=?",
                                  (digest_json(record),)).fetchone()
        except sqlite3.Error as error:
            raise ValueError("Assembly publication receipt is unavailable") from error
        if seal != (record["operation_id"], record["source"]["plan_sha256"]):
            raise ValueError("Assembly publication receipt does not match the package")
        return record

    def read(self, name, manifest):
        if name != SOURCES_NAME:
            return super().read(name, manifest)
        mime, limit = FILES[name]
        body = bounded_read(self.directory / name, limit)
        if sha256(body).hexdigest() != manifest["files"][name]:
            raise ValueError("Comfy source inventory changed")
        sources = json.loads(body)
        if (sources["source"], sources["operation_id"], sources["story"]["plan_sha256"],
            sources["dialogue"]["dry_wav_sha256"], sources["subtitles"]["srt_sha256"]) != (
            "VERIFIED_COMFY_ASSEMBLY", manifest["operation_id"], manifest["source"]["plan_sha256"],
            manifest["files"][WAV_NAME], manifest["files"][SRT_NAME],
        ):
            raise ValueError("Comfy source inventory does not match the package")
        return mime, body


def active_comfy_review(db):
    table = db.execute("SELECT 1 FROM sqlite_schema WHERE name='comfy_current_review_v1'").fetchone()
    row = db.execute("SELECT bundle_sha256 FROM comfy_current_review_v1 WHERE singleton=1").fetchone() if table else None
    if row is None:
        return None
    if not re.fullmatch(r"[a-f0-9]{64}", row[0]):
        raise ValueError("The active review version is invalid")
    return row[0]


def phone_variant(data_dir, record, *, download=False):
    version = digest_json(record)
    home = data_dir / PHONE_DIR
    folder = home / version
    if any(plain_entry(path, S_ISDIR) is None for path in (home, folder)):
        raise FileNotFoundError("Phone review is absent")
    receipt = json.loads(bounded_read(folder / "receipt.json", 4096))
    if (receipt["bundle_sha256"], receipt["source_mp4_sha256"], receipt["source_srt_sha256"],
            receipt["av_copy_verified"], receipt["caption_round_trip"], receipt["full_decode"]) != (
            version, record["files"][MP4_NAME], record["files"][SRT_NAME], True, "PASS", "PASS",
    ):
        raise ValueError("Phone review differs from the source bundle")
    path = folder / PHONE_NAME
    info = plain_entry(path, S_ISREG)
    limit = FILES[MP4_NAME][1]
    if (info is None or info.st_nlink != 1 or not 0 < info.st_size <= limit
            or info.st_size != receipt["bytes"] or not re.fullmatch(r"[a-f0-9]{64}", receipt["sha256"])):
        raise ValueError("Phone review file differs from its receipt")
    body = bounded_read(path, limit)
    if body[4:8] != b"ftyp" or sha256(body).hexdigest() != receipt["sha256"]:
        raise ValueError("Phone review file differs from its receipt")
    return ("video/mp4", body) if download else True


def current_episode_review(data_dir):
    database = data_dir / "receipts.sqlite3"
    if database.is_file():
        try:
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                version = active_comfy_review(db)
        except sqlite3.Error as error:
            raise ValueError("The active review record is unavailable") from error
        if version is not None:
            return ComfyEpisodeReview(data_dir, directory=data_dir / COMFY_HISTORY / version, version=version)
    try:
        (data_dir / COMFY_BUNDLE).lstat()
    except FileNotFoundError:
        return EpisodeReview(data_dir)
    return ComfyEpisodeReview(data_dir)


def activate_comfy_review(root, bundle, *, expected_version, version):
    """Install a checked local package and switch the active pointer after it is complete."""
    if not re.fullmatch(r"[a-f0-9]{64}", version):
        raise ValueError("A verified review version is required")
    candidate = ComfyEpisodeReview(root, directory=bundle, version=version)
    record = candidate.package_manifest()
    history = root / COMFY_HISTORY
    history.mkdir(exist_ok=True)
    if plain_entry(history, S_ISDIR) is None:
        raise ValueError("Review history must be a local directory")
    directory = history / version
    uri = (root / "receipts.sqlite3").resolve().as_uri()
    with TemporaryDirectory(prefix="review-install-", dir=history) as temp:
        staged = Path(temp) / "package"
        staged.mkdir()
        for name in (*record["files"], MANIFEST):
            if name == MANIFEST:
                body = json.dumps(record, ensure_ascii=False).encode("utf-8")
            else:
                _, body = candidate.read(name, record)
            with (staged / name).open("xb") as file:
                file.write(body)
                file.flush()
                fsync(file.fileno())
        with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = active_comfy_review(db)
            if current is None:
                legacy = current_episode_review(root)
                try:
                    current = digest_json(legacy.verified_manifest())
                except FileNotFoundError:
                    pass
            if current not in (expected_version, version):
                raise ValueError("The active review version changed")
            try:
                directory.lstat()
            except FileNotFoundError:
                staged.rename(directory)
            else:
                installed = ComfyEpisodeReview(root, directory=directory, version=version)
                for name in installed.package_manifest()["files"]:
                    installed.read(name, record)
            db.execute("""CREATE TABLE IF NOT EXISTS comfy_assembly_reviews_v1 (
                       bundle_sha256 TEXT PRIMARY KEY, operation_id TEXT NOT NULL, source_sha256 TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO comfy_assembly_reviews_v1 VALUES (?,?,?)",
                       (version, record["operation_id"], record["source"]["plan_sha256"]))
            seal = db.execute("SELECT operation_id, source_sha256 FROM comfy_assembly_reviews_v1 WHERE bundle_sha256=?",
                              (version,)).fetchone()
            if seal != (record["operation_id"], record["source"]["plan_sha256"]):
                raise ValueError("Review installation receipt conflicts with the archive")
            db.execute("""CREATE TABLE IF NOT EXISTS comfy_current_review_v1 (
                       singleton INTEGER PRIMARY KEY CHECK(singleton=1), bundle_sha256 TEXT NOT NULL)""")
            db.execute("""INSERT INTO comfy_current_review_v1 VALUES (1,?)
                       ON CONFLICT(singleton) DO UPDATE SET bundle_sha256=excluded.bundle_sha256""", (version,))
    return version


def publish_comfy_review(root, bundle, record):
    destination = root / COMFY_BUNDLE
    uri = (root / "receipts.sqlite3").resolve().as_uri()
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        try:
            destination.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("A Comfy review package already occupies the workbench slot")
        db.execute("""CREATE TABLE IF NOT EXISTS comfy_assembly_reviews_v1 (
                   bundle_sha256 TEXT PRIMARY KEY, operation_id TEXT NOT NULL, source_sha256 TEXT NOT NULL)""")
        db.execute("INSERT INTO comfy_assembly_reviews_v1 VALUES (?,?,?)",
                   (digest_json(record), record["operation_id"], record["source"]["plan_sha256"]))
        bundle.rename(destination)
