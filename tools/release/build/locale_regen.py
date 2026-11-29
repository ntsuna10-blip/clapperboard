"""Regenerate the ten UI catalogs for the release build.

The release patches change user-visible source strings in ``web/*.js`` (private
cast and series names become neutral placeholders).  The catalogs must then be
regenerated from the patched sources, otherwise the package's own
``app/tools/i18n/extract.py --check`` fails and the catalog carries a mix of
pre-patch and post-patch key numbering.

The catalog itself is not committed as a patched artefact: the builder derives
it deterministically from two extractions of the *same tool*:

* ``old`` extraction on the pristine source tree (the catalog shipped in the
  source commit was generated from exactly that tree, so the old keys are
  known);
* ``new`` extraction on the release-patched package tree.

Per file namespace the two ordered source-string lists are aligned; a deleted
old entry is a dropped key, a matched pair maps an old key to its new key, and
a same-length replacement block maps positionally (the release patches replace
one label with one label).  Every translated value is carried over by key map,
and the two reference-sheet slot labels get the generic scene/prop wording that
the patched ``web/episode-assets.js`` uses.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path

LOCALES = ("zh-Hant-TW", "en", "zh-Hans", "ja", "ko", "id", "pt-BR", "de", "ru", "fr")
SOURCE_LOCALE = "zh-Hant-TW"
# Fallback generic wording for the two reference-sheet slot labels (private
# scene/prop identity removed from web/episode-assets.js by the release patch).
SLOT_LABELS_FALLBACK = {
    "zh-Hant-TW": ("場景", "道具"),
    "zh-Hans": ("场景", "道具"),
    "en": ("Scene", "Prop"),
    "ja": ("シーン", "小道具"),
    "ko": ("장면", "소품"),
    "id": ("Adegan", "Properti"),
    "pt-BR": ("Cenário", "Prop"),
    "de": ("Szene", "Requisit"),
    "ru": ("Сцена", "Реквизит"),
    "fr": ("Scène", "Accessoire"),
}


# New source strings introduced by the integrated tree after the UI catalogs were
# last regenerated (the P3 artifact-lock endpoint in host commit 5d143b7).  The
# translated catalogs have no entry for these keys yet, so the release build fills
# them deterministically here; the values are recorded in BUILD.json
# (locale_regeneration.new_keys_filled) for the maintainer to fold back upstream.
NEW_SOURCE_STRINGS = {
    "action 必須是 lock、unlock、adopt、reject 或 select。": {
        "zh-Hans": "action 必须是 lock、unlock、adopt、reject 或 select。",
        "en": "The action must be lock, unlock, adopt, reject or select.",
        "ja": "action は lock、unlock、adopt、reject、select のいずれかでなければなりません。",
        "ko": "action은 lock, unlock, adopt, reject, select 중 하나여야 합니다.",
        "id": "action harus berupa lock, unlock, adopt, reject, atau select.",
        "pt-BR": "A ação deve ser lock, unlock, adopt, reject ou select.",
        "de": "Die Aktion muss lock, unlock, adopt, reject oder select sein.",
        "ru": "action должен быть lock, unlock, adopt, reject или select.",
        "fr": "L'action doit être lock, unlock, adopt, reject ou select.",
    },
    "artifact_id 必須是有效的產物代碼。": {
        "zh-Hans": "artifact_id 必须是有效的产物代码。",
        "en": "artifact_id must be a valid artifact identifier.",
        "ja": "artifact_id は有効な成果物コードでなければなりません。",
        "ko": "artifact_id는 유효한 산출물 코드여야 합니다.",
        "id": "artifact_id harus berupa kode artefak yang valid.",
        "pt-BR": "artifact_id deve ser um código de artefato válido.",
        "de": "artifact_id muss eine gültige Artefakt-Kennung sein.",
        "ru": "artifact_id должен быть корректным кодом артефакта.",
        "fr": "artifact_id doit être un code d'artefact valide.",
    },
    "expected_revision 必須是非負整數；請先讀取產物目前 revision，衝突時會回目前 revision。": {
        "zh-Hans": "expected_revision 必须是非负整数；请先读取产物目前 revision，冲突时会回目前 revision。",
        "en": "expected_revision must be a non-negative integer; read the current artifact revision first, and the current revision is returned on conflict.",
        "ja": "expected_revision は非負整数でなければなりません。先に成果物の現在の revision を取得してください。競合時は現在の revision を返します。",
        "ko": "expected_revision은 음수가 아닌 정수여야 합니다. 먼저 산출물의 현재 revision을 읽으세요. 충돌 시 현재 revision을 반환합니다.",
        "id": "expected_revision harus bilangan bulat non-negatif; baca revision artefak saat ini terlebih dahulu, dan revision saat ini dikembalikan jika konflik.",
        "pt-BR": "expected_revision deve ser um número inteiro não negativo; leia a revision atual do artefato primeiro e a revision atual é devolvida em caso de conflito.",
        "de": "expected_revision muss eine nicht negative Ganzzahl sein; lies zuerst die aktuelle revision des Artefakts, bei Konflikt wird die aktuelle revision zurückgegeben.",
        "ru": "expected_revision должен быть неотрицательным целым числом; сначала прочитайте текущую revision артефакта, при конфликте возвращается текущая revision.",
        "fr": "expected_revision doit être un entier non négatif ; lisez d'abord la revision actuelle de l'artefact, la revision actuelle est renvoyée en cas de conflit.",
    },
    "找不到此產片任務或產物。": {
        "zh-Hans": "找不到此产片任务或产物。",
        "en": "The production job or artifact was not found.",
        "ja": "この制作ジョブまたは成果物が見つかりません。",
        "ko": "이 제작 작업 또는 산출물을 찾을 수 없습니다.",
        "id": "Pekerjaan produksi atau artefak ini tidak ditemukan.",
        "pt-BR": "O trabalho de produção ou artefato não foi encontrado.",
        "de": "Der Produktionsauftrag oder das Artefakt wurde nicht gefunden.",
        "ru": "Задание производства или артефакт не найдены.",
        "fr": "La tâche de production ou l'artefact est introuvable.",
    },
}




def run_extract(app_root: Path, work_dir: Path, tag: str, python_exe: str,
                write_source_catalog: bool = False) -> list[dict]:
    """Run ``tools/i18n/extract.py`` inside an app layout and return its entries."""
    inventory = work_dir / f"inventory-{tag}.json"
    command = [python_exe, "-B", "-X", "utf8", str(app_root / "tools" / "i18n" / "extract.py"),
               "--inventory", str(inventory)]
    if not write_source_catalog:
        command += ["--locale", f"_scratch_{tag}"]
    completed = subprocess.run(
        command, cwd=str(app_root), capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        raise SystemExit(f"locale regeneration: extract.py failed ({tag}) rc={completed.returncode}\n"
                         f"{completed.stdout}\n{completed.stderr}")
    return json.loads(inventory.read_text(encoding="utf-8"))["entries"]


def origin_layout(snapshot_root: Path, work_dir: Path) -> Path:
    """Materialise the parts ``extract.py`` reads from the pristine tree."""
    origin = work_dir / "origin-app"
    if origin.exists():
        shutil.rmtree(origin)
    (origin / "web" / "locales").mkdir(parents=True)
    (origin / "tools" / "i18n").mkdir(parents=True)
    shutil.copyfile(snapshot_root / "studio.py", origin / "studio.py")
    shutil.copyfile(snapshot_root / "tools" / "i18n" / "extract.py", origin / "tools" / "i18n" / "extract.py")
    for source in sorted((snapshot_root / "web").rglob("*")):
        if not source.is_file() or source.suffix == ".json":
            continue
        target = origin / "web" / source.relative_to(snapshot_root / "web")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return origin


def _namespace(key: str) -> str:
    return key.rsplit(".", 1)[0]


def build_key_map(old: list[dict], new: list[dict]) -> tuple[dict[str, str], list[str]]:
    """Map old catalog keys to the regenerated key numbering."""
    def group(entries: list[dict]) -> dict[str, list[dict]]:
        groups: dict[str, list[dict]] = {}
        for entry in entries:
            groups.setdefault(_namespace(entry["key"]), []).append(entry)
        return groups

    old_groups, new_groups = group(old), group(new)
    if set(old_groups) != set(new_groups):
        missing = sorted(set(old_groups) - set(new_groups))
        extra = sorted(set(new_groups) - set(old_groups))
        raise SystemExit(f"locale regeneration: namespace mismatch missing={missing[:5]} extra={extra[:5]}")
    mapping: dict[str, str] = {}
    dropped: list[str] = []
    problems: list[str] = []
    for namespace in sorted(old_groups):
        old_sequence = [entry["source"] for entry in old_groups[namespace]]
        new_sequence = [entry["source"] for entry in new_groups[namespace]]
        matcher = SequenceMatcher(a=old_sequence, b=new_sequence, autojunk=False)
        for opcode, i1, i2, j1, j2 in matcher.get_opcodes():
            if opcode == "equal":
                for offset in range(i2 - i1):
                    mapping[old_groups[namespace][i1 + offset]["key"]] = new_groups[namespace][j1 + offset]["key"]
            elif opcode == "replace":
                if (i2 - i1) != (j2 - j1):
                    problems.append(f"{namespace}: replace block {i2 - i1}->{j2 - j1} "
                                    f"at old index {i1}: {old_sequence[i1:i2][:3]}")
                    continue
                for offset in range(i2 - i1):
                    mapping[old_groups[namespace][i1 + offset]["key"]] = new_groups[namespace][j1 + offset]["key"]
            elif opcode == "delete":
                dropped.extend(entry["key"] for entry in old_groups[namespace][i1:i2])
            elif opcode == "insert":
                problems.append(f"{namespace}: {j2 - j1} extracted key(s) without a source key: "
                                f"{new_sequence[j1:j2][:3]}")
    if problems:
        raise SystemExit("locale regeneration: cannot map catalog keys:\n  " + "\n  ".join(problems))
    return mapping, dropped


def slot_keys(new_entries: list[dict]) -> dict[str, str]:
    """Return the two new keys that carry the reference-sheet scene/prop labels."""
    found: dict[str, str] = {}
    for entry in new_entries:
        if entry["key"].startswith("js.episode-assets.") and entry["source"] in {"場景", "道具"}:
            found[entry["source"]] = entry["key"]
    if set(found) != {"場景", "道具"}:
        raise SystemExit(f"locale regeneration: reference-sheet slot labels not found in the patched sources: {found}")
    return found


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def regenerate(package_root: Path, snapshot_root: Path, work_dir: Path,
               python_exe: str | None = None, app_relative: str = "app") -> dict:
    """Rewrite the package UI catalogs (``<app>/web/locales/*.json``); return a report."""
    python_exe = python_exe or sys.executable
    app_root = package_root / app_relative
    locales_dir = app_root / "web" / "locales"
    work_dir.mkdir(parents=True, exist_ok=True)
    origin = origin_layout(snapshot_root, work_dir)
    old_entries = run_extract(origin, work_dir, "old", python_exe)
    base_entries = {}
    for code in LOCALES[1:]:
        payload = json.loads((locales_dir / f"{code}.json").read_text(encoding="utf-8"))
        base_entries[code] = {"meta": payload, "entries": payload["entries"]}
    # Running the package's own extractor also writes the source catalog, so the
    # byte format of that file is created by the shipped tool itself.
    new_entries = run_extract(app_root, work_dir, "new", python_exe, write_source_catalog=True)
    mapping, dropped = build_key_map(old_entries, new_entries)
    new_keys = [entry["key"] for entry in new_entries]
    if set(mapping.values()) != set(new_keys):
        raise SystemExit("locale regeneration: key map does not cover the new catalog")
    new_to_old = {new_key: old_key for old_key, new_key in mapping.items()}
    sources_by_key = {entry["key"]: entry["source"] for entry in new_entries}
    slots = slot_keys(new_entries)
    written: dict[str, dict] = {}
    filled_report: dict[str, list] = {}
    for code in LOCALES[1:]:
        entries = {}
        missing = []
        filled = []
        for new_key in new_keys:
            old_key = new_to_old.get(new_key)
            if old_key is not None and old_key in base_entries[code]["entries"]:
                entries[new_key] = base_entries[code]["entries"][old_key]
                continue
            fallback = NEW_SOURCE_STRINGS.get(sources_by_key.get(new_key, ""), {}).get(code)
            if fallback is None:
                missing.append(new_key)
                continue
            entries[new_key] = fallback
            filled.append(new_key)
        filled_report[code] = filled
        if missing:
            raise SystemExit(f"locale regeneration: {code}: {len(missing)} new key(s) without a translation: "
                             f"{missing[:5]}")
        labels = SLOT_LABELS_FALLBACK[code]
        entries[slots["場景"]] = labels[0]
        entries[slots["道具"]] = labels[1]
        meta = base_entries[code]["meta"]
        payload = {
            "locale": code,
            "status": meta.get("status", "complete"),
            "keys": len(entries),
            "entries": entries,
        }
        (locales_dir / f"{code}.json").write_text(_dumps(payload), encoding="utf-8", newline="\n")
        written[code] = {"keys": len(entries), "status": payload["status"]}
    source_payload = json.loads((locales_dir / f"{SOURCE_LOCALE}.json").read_text(encoding="utf-8"))
    written[SOURCE_LOCALE] = {"keys": len(source_payload["entries"]), "status": source_payload.get("status")}
    return {
        "mechanism": "two extractions of the shipped extract.py (pristine tree + release-patched package) "
                     "aligned per file namespace; translated values carried over by key map",
        "old_keys": len(old_entries),
        "new_keys": len(new_entries),
        "dropped_keys": dropped,
        "mapping": "old->new for every regenerated key",
        "slot_keys": slots,
        "locales": written,
        "new_keys_filled": {code: keys for code, keys in filled_report.items() if keys},
        "new_keys_note": "source strings introduced after the catalogs were last regenerated are "
                         "translated deterministically by NEW_SOURCE_STRINGS; the maintainer can fold "
                         "these values into the integrated catalogs",
    }
