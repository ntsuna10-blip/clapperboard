r"""Installer lifecycle regression tests (real Install.cmd/Uninstall.cmd, temp roots).

Covers the reinstall-after-uninstall defect (a detached timed launcher delete raced
the next install) and the retry-after-locked-file defect: the uninstaller used to
delete its own install\ directory before the runtime, so one locked runtime file left
a tree that could never be uninstalled again (no install\Uninstall.ps1, install.json
still present, Install.cmd refusing to reinstall).

It also covers the update/rollback metadata contract: an update refreshes
version.json/install.json, rewrites the install-root MANIFEST.sha256 so verify covers
the incoming build payload, records the bundled plugin union, and a rollback restores
the previous build's version.json/MANIFEST.sha256 and writes a receipt. Failed
updates must leave the installed metadata and manifest byte-identical.

The tests drive the real installer scripts against a synthetic package whose
bundled interpreter and ffprobe are tiny native stubs (compiled with the .NET
Framework C# compiler bundled with Windows). Every path stays under a temporary
directory; the real %LOCALAPPDATA%, <data-dir> and any built release are never
touched.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
INSTALLER = TOOL / "source" / "installer"


class AtomicWriteTests(unittest.TestCase):
    def test_failed_flush_does_not_replace_existing_metadata(self):
        spec = importlib.util.spec_from_file_location("installer_atomic_test", INSTALLER / "clapperboard.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "install.json"
            destination.write_bytes(b"old metadata")
            with mock.patch.object(module.os, "fsync", side_effect=OSError("flush failed")):
                with self.assertRaisesRegex(OSError, "flush failed"):
                    module.write_bytes_atomic(destination, b"new metadata")
            self.assertEqual(destination.read_bytes(), b"old metadata")


BUILD_ID = "2.1.0-test"
PRODUCT_VERSION = "2.1.0"
SECOND_BUILD_ID = "2.1.1-test"
SECOND_PRODUCT_VERSION = "2.1.1"
STUB_SOURCE = """\
public static class Stub
{
    public static int Main(string[] arguments)
    {
        string joined = System.String.Join(" ", arguments);
        if (joined.Contains("bootstrap-plugins"))
        {
            string q = ((char)34).ToString();
            System.Console.WriteLine(
                "{" + q + "action" + q + ":" + q + "bootstrap-plugins" + q + "," +
                q + "plugins" + q + ": [{" + q + "id" + q + ":" + q + "npr.illustration" + q + "," +
                q + "version" + q + ":" + q + "1.2.0" + q + "," +
                q + "bundled" + q + ":" + q + "1.2.0" + q + "," +
                q + "action" + q + ":" + q + "kept-installed" + q + "}]}");
            return 0;
        }
        if (joined.Contains("studio.py"))
            System.Console.WriteLine("http://127.0.0.1:18656");
        else
            System.Console.WriteLine("stub " + joined);
        return 0;
    }
}
"""
SLEEPER_SOURCE = """\
public static class Sleeper
{
    public static int Main(string[] arguments)
    {
        System.Threading.Thread.Sleep(120000);
        return 0;
    }
}
"""
PLUGIN_REGISTRY_SOURCE = r'''"""Minimal bundled-plugin registry used by the installer lifecycle tests."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from contextlib import contextmanager


@contextmanager
def _install_lock(data):
    yield


def _state_path(data):
    return Path(data) / "plugins" / "state.json"


def _load(data):
    path = _state_path(data)
    if not path.is_file():
        return {"plugins": []}
    return json.loads(path.read_text(encoding="utf-8"))


def installed_versions(data):
    return {item["id"]: item["version"] for item in _load(data).get("plugins", [])}


def install(data, source):
    source = Path(source)
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    target = Path(data) / "plugins" / manifest["id"] / "versions" / manifest["version"]
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    state = _load(data)
    state["plugins"] = [item for item in state.get("plugins", [])
                        if item.get("id") != manifest["id"]]
    state["plugins"].append({"id": manifest["id"], "version": manifest["version"],
                             "path": str(target)})
    path = _state_path(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"id": manifest["id"], "version": manifest["version"]}
'''
FIRST_PAYLOAD = {
    "production/plugin_registry.py": PLUGIN_REGISTRY_SOURCE,
    "production/release.json": json.dumps({"version": PRODUCT_VERSION}) + "\n",
}
FIRST_PLUGINS = {"npr.illustration": "1.2.0"}
SECOND_PAYLOAD = {
    "production/plugin_registry.py": PLUGIN_REGISTRY_SOURCE,
    "production/release.json": json.dumps({"version": SECOND_PRODUCT_VERSION}) + "\n",
    "production/new_feature.py": "NEW_FEATURE = '" + SECOND_PRODUCT_VERSION + "'\n",
}
SECOND_PLUGINS = {"npr.illustration": "1.2.0", "blender.npr-scene": "0.4.0"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def read_manifest(root: Path) -> dict:
    entries = {}
    for line in (root / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, _, relative = line.partition("  ")
            entries[relative.strip()] = digest.strip()
    return entries


def verify_tree(root: Path) -> dict:
    entries = read_manifest(root)
    missing = sorted(relative for relative in entries if not (root / relative).is_file())
    changed = sorted(relative for relative in entries
                     if (root / relative).is_file()
                     and sha256_file(root / relative) != entries[relative])
    return {"checked": len(entries), "missing": missing, "changed": changed,
            "ok": not missing and not changed}


def uninstall_receipt(completed: subprocess.CompletedProcess) -> dict:
    return json.loads(completed.stdout[completed.stdout.find("{"):])


def json_documents(text: str) -> list:
    """Every top-level JSON object printed by one clapperboard.py invocation."""
    decoder = json.JSONDecoder()
    documents = []
    index = 0
    while True:
        start = text.find("{", index)
        if start < 0:
            return documents
        try:
            document, end = decoder.raw_decode(text, start)
        except ValueError:
            index = start + 1
            continue
        documents.append(document)
        index = end


def run(command, timeout: float = 300, env=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(part) for part in command], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, env=env)


def find_csc():
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    for candidate in sorted((windir / "Microsoft.NET").glob("Framework*/v4.0.30319/csc.exe")):
        if candidate.is_file():
            return candidate
    return None


def compile_stub(csc: Path, target: Path, source_text: str = STUB_SOURCE) -> None:
    source = target.with_suffix(".cs")
    source.write_text(source_text, encoding="utf-8", newline="\n")
    completed = run([csc, "/nologo", "/target:exe", "/out:" + str(target), source])
    if completed.returncode != 0 or not target.is_file():
        raise unittest.SkipTest("cannot compile the native stub with " + str(csc) + ": "
                                + (completed.stdout + completed.stderr)[:800])


def plugin_payload(plugin_id: str, version: str) -> dict:
    prefix = "plugins/" + plugin_id + "/" + version + "/"
    manifest = {"id": plugin_id, "version": version, "license": "GPL-3.0-only",
                "entry": "plugin.py"}
    return {
        prefix + "manifest.json": json.dumps(manifest, indent=1) + "\n",
        prefix + "plugin.py": ("PLUGIN_ID = " + repr(plugin_id) + "\n"
                               + "PLUGIN_VERSION = " + repr(version) + "\n"),
    }


def build_package(root: Path, stub: Path, build_id: str = BUILD_ID,
                  product_version: str = PRODUCT_VERSION,
                  payload: dict | None = None,
                  plugins: dict | None = None) -> dict:
    """A minimal but complete install-root package: real installer scripts, stub runtime."""
    root.mkdir(parents=True, exist_ok=True)
    for name in ("Install.cmd", "Start.cmd", "Uninstall.cmd", "update.cmd"):
        shutil.copyfile(INSTALLER / "cmd" / name, root / name)
    for name in ("Install.ps1", "Uninstall.ps1"):
        (root / "install").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(INSTALLER / name, root / "install" / name)
    (root / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(INSTALLER / "clapperboard.py", root / "bin" / "clapperboard.py")
    app = root / "versions" / build_id / "app"
    write(app / "studio.py", "raise SystemExit('stub payload is never started in these tests')\n")
    for relative, text in (payload or {}).items():
        write(app / relative, text)
    for plugin_id, version in (plugins or {}).items():
        for relative, text in plugin_payload(plugin_id, version).items():
            write(app / relative, text)
    write(root / "docs" / "README.md", "# stub docs\n")
    write(root / "LICENSES" / "README.md", "# stub licenses\n")
    write(root / "runtime" / "manifest.json",
          json.dumps({"python": {"version": "stub"}, "ffmpeg": {"version": "stub"},
                      "wheels": []}, indent=2) + "\n")
    (root / "runtime" / "python").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(stub, root / "runtime" / "python" / "python.exe")
    (root / "runtime" / "ffmpeg" / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(stub, root / "runtime" / "ffmpeg" / "bin" / "ffprobe.exe")
    version = {"product_version": product_version, "build_id": build_id,
               "plugins": {"bundled": [{"id": plugin_id, "version": plugin_version}
                                       for plugin_id, plugin_version in (plugins or {}).items()]}}
    write(root / "version.json", json.dumps(version, indent=1) + "\n")
    entries = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == "MANIFEST.sha256":
            continue
        entries[path.relative_to(root).as_posix()] = sha256_file(path)
    manifest = "".join(entries[relative] + "  " + relative + "\n" for relative in sorted(entries))
    (root / "MANIFEST.sha256").write_text(manifest, encoding="utf-8", newline="\n")
    return entries


@unittest.skipUnless(sys.platform == "win32", "the Clapperboard installer is Windows-only")
class InstallerLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.work = Path(tempfile.mkdtemp(prefix="installer-lifecycle-"))
        cls.addClassCleanup(shutil.rmtree, cls.work, True)
        csc = find_csc()
        if csc is None:
            raise unittest.SkipTest("the .NET Framework C# compiler (csc.exe) is unavailable")
        cls.stub = cls.work / "stub.exe"
        compile_stub(csc, cls.stub)
        cls.sleeper = cls.work / "sleeper.exe"
        compile_stub(csc, cls.sleeper, SLEEPER_SOURCE)
        cls.package = cls.work / "package"
        build_package(cls.package, cls.stub, payload=FIRST_PAYLOAD, plugins=FIRST_PLUGINS)
        cls.manifest = read_manifest(cls.package)
        cls.package2 = cls.work / "package-second"
        build_package(cls.package2, cls.stub, build_id=SECOND_BUILD_ID,
                      product_version=SECOND_PRODUCT_VERSION,
                      payload=SECOND_PAYLOAD, plugins=SECOND_PLUGINS)
        cls.manifest2 = read_manifest(cls.package2)

    def setUp(self) -> None:
        self.root = self.work / ("root-" + self._testMethodName)
        if self.root.exists():
            shutil.rmtree(self.root)

    def install(self, root: Path, package: Path | None = None, *extra):
        command = (package / "Install.cmd") if package is not None else (self.package / "Install.cmd")
        completed = run(["cmd.exe", "/c", command, "-Root", root, *extra])
        self.assertEqual(completed.returncode, 0,
                         "Install.cmd failed: " + completed.stdout + completed.stderr)
        return completed

    def uninstall(self, root: Path, *extra):
        return run(["cmd.exe", "/c", root / "Uninstall.cmd", *extra])

    def clapperboard(self, root: Path, *arguments, timeout: float = 300):
        """Run the shipped control tool with a real CPython (the package stub only installs)."""
        env = dict(os.environ)
        for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "LS5_DATA_DIR"):
            env.pop(name, None)
        env["LS5_ROOT"] = str(root)
        return run([sys.executable, "-Es", "-X", "utf8", "-B",
                    root / "bin" / "clapperboard.py", *arguments],
                   timeout=timeout, env=env)

    def update(self, root: Path, package: Path | None = None):
        completed = self.clapperboard(root, "update", str(package or self.package2))
        self.assertEqual(completed.returncode, 0,
                         "update failed: " + completed.stdout + completed.stderr)
        return completed, json_documents(completed.stdout)

    def rollback(self, root: Path):
        completed = self.clapperboard(root, "update", "--rollback")
        self.assertEqual(completed.returncode, 0,
                         "rollback failed: " + completed.stdout + completed.stderr)
        return completed, json_documents(completed.stdout)

    def state(self, root: Path) -> dict:
        return json.loads((root / "install.json").read_text(encoding="utf-8-sig"))

    def data_marker(self, root: Path) -> Path:
        marker = root / "data" / "probe-marker.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text('{"probe": "installer-lifecycle", "round": 1}' + "\n", encoding="utf-8")
        write(root / "data" / "notes" / "one.txt", "data that must survive uninstall\n")
        return marker

    @staticmethod
    def stop_process(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def test_fresh_install_writes_verified_state(self) -> None:
        self.install(self.root)
        state = json.loads((self.root / "install.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertEqual(state["build_id"], BUILD_ID)
        self.assertEqual(state["files_verified"], len(self.manifest))
        self.assertEqual(state["manifest"]["sha256"], sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(state["manifest"]["entries"], len(self.manifest))
        self.assertEqual(state["bundled_plugins"], ["npr.illustration@1.2.0"])
        self.assertTrue((self.root / "data").is_dir())
        self.assertEqual(sha256_file(self.root / "Uninstall.cmd"),
                         sha256_file(self.package / "Uninstall.cmd"))
        self.assertEqual(verify_tree(self.root), {"checked": len(self.manifest), "missing": [],
                                                  "changed": [], "ok": True})

    def test_process_exit_at_update_and_rollback_phases_fails_closed(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        before = marker.read_bytes()
        self.update(self.root)
        metadata_before = {name: (self.root / name).read_bytes() for name in ("version.json", "MANIFEST.sha256", "install.json")}
        plugins_before = {p.relative_to(self.root / "data" / "plugins").as_posix(): p.read_bytes() for p in (self.root / "data" / "plugins").rglob("*") if p.is_file()}
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
needle = sys.argv[1]
lines = p.read_text(encoding='utf-8').splitlines()
def trace(frame, event, arg):
    if event == 'line' and frame.f_code.co_filename == str(p):
        if needle in lines[frame.f_lineno - 1] or (frame.f_code.co_name == "journal_write" and needle == "phase:" + str(frame.f_locals.get("phase"))):
            os._exit(73)
    return trace
sys.settrace(trace)
m.main(sys.argv[2:])
'''
        phases = [
            ("target.rename(backup_target)", ["update", str(self.package2)]),
            ("staged_app.rename(target)", ["update", str(self.package2)]),
            ("report = transactional_bootstrap(root, incoming_build", ["update", str(self.package2)]),
            ("write_bytes_atomic(root_version_path, version_bytes)", ["update", str(self.package2)]),
            ("write_bytes_atomic(root_manifest_path, new_manifest_bytes)", ["update", str(self.package2)]),
            ("write_json(receipt_path, receipt)", ["update", str(self.package2)]),
            ("write_json(root / \"install.json\", state)", ["update", str(self.package2)]),
            ("phase:install-written", ["update", str(self.package2)]),
            ("report = transactional_bootstrap(root, previous", ["update", "--rollback"]),
            ("write_bytes_atomic(root / VERSION_NAME, snapshot_version)", ["update", "--rollback"]),
            ("write_bytes_atomic(root / MANIFEST_NAME, snapshot_manifest)", ["update", "--rollback"]),
            ("write_json(receipt_path, rollback_receipt)", ["update", "--rollback"]),
            ("phase:install-written", ["update", "--rollback"]),
        ]
        for number, (needle, arguments) in enumerate(phases):
            with self.subTest(phase=needle):
                root = self.work / ("crash-" + str(number))
                shutil.copytree(self.root, root)
                env = dict(os.environ, LS5_ROOT=str(root))
                env.pop("LS5_DATA_DIR", None)
                failed = run([sys.executable, "-c", harness, needle, *arguments], env=env)
                self.assertEqual(failed.returncode, 73, failed.stdout + failed.stderr)
                self.assertTrue((root / "staging" / "lifecycle-journal.json").is_file())
                recovered = self.clapperboard(root, "recover")
                self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                self.assertEqual(self.clapperboard(root, "verify").returncode, 0)
                self.assertEqual({name: (root / name).read_bytes() for name in metadata_before}, metadata_before)
                self.assertEqual({p.relative_to(root / "data" / "plugins").as_posix(): p.read_bytes() for p in (root / "data" / "plugins").rglob("*") if p.is_file()}, plugins_before)
                self.assertEqual(self.clapperboard(root, "start", "--no-browser").returncode, 0)
                self.assertEqual((root / "data" / "probe-marker.json").read_bytes(), before)
                self.assertTrue((root / "versions" / BUILD_ID / "app" / "studio.py").is_file())
                self.assertEqual(self.state(root)["current"], SECOND_BUILD_ID)
                self.assertEqual(self.clapperboard(root, "update", "--rollback").returncode, 0)

        copying = self.work / "crash-during-copy"
        shutil.copytree(self.root, copying)
        env = dict(os.environ, LS5_ROOT=str(copying))
        env.pop("LS5_DATA_DIR", None)
        failed = run([sys.executable, "-c", harness, "shutil.copyfile(path, target)", "update", str(self.package2)], env=env)
        self.assertEqual(failed.returncode, 73, failed.stdout + failed.stderr)
        self.assertFalse((copying / "staging" / "lifecycle-journal.json").exists())
        self.assertEqual(self.clapperboard(copying, "verify").returncode, 0)
        self.assertEqual(self.clapperboard(copying, "update", "--rollback").returncode, 0)

        committed = self.work / "crash-after-commit"
        shutil.copytree(self.root, committed)
        env["LS5_ROOT"] = str(committed)
        failed = run([sys.executable, "-c", harness, "phase:cleanup", "update", str(self.package)], env=env)
        self.assertEqual(failed.returncode, 73, failed.stdout + failed.stderr)
        foreign = committed / "data" / "plugins" / "external-change.txt"
        foreign.write_bytes(b"foreign")
        conflict = self.clapperboard(committed, "recover")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("committed plugin state differs", conflict.stdout + conflict.stderr)
        self.assertEqual(foreign.read_bytes(), b"foreign")
        foreign.unlink()
        self.assertEqual(self.clapperboard(committed, "status").returncode, 0)
        self.assertEqual(self.state(committed)["current"], BUILD_ID)
        self.assertEqual(self.clapperboard(committed, "verify").returncode, 0)
        self.assertEqual(self.clapperboard(committed, "update", "--rollback").returncode, 0)

    def test_corrupt_journal_fails_closed_and_preserves_evidence(self) -> None:
        self.install(self.root)
        journal = self.root / "staging" / "lifecycle-journal.json"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_bytes(b'{"schema":')
        for arguments in (("recover",), ("verify",), ("status",), ("start", "--no-browser"), ("update", "--rollback")):
            result = self.clapperboard(self.root, *arguments)
            self.assertNotEqual(result.returncode, 0, arguments)
            self.assertIn("preserve evidence", result.stderr + result.stdout)
            self.assertEqual(journal.read_bytes(), b'{"schema":')

    def test_concurrent_lifecycle_writer_and_start_are_refused(self) -> None:
        self.install(self.root)
        harness = r'''
import importlib.util, os, sys, time
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('locker', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
with m.lifecycle_lock(Path(os.environ['LS5_ROOT'])):
    print('LOCKED', flush=True)
    time.sleep(120)
'''
        env = dict(os.environ, LS5_ROOT=str(self.root))
        process = subprocess.Popen([sys.executable, "-c", harness], env=env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_process, process)
        self.assertEqual(process.stdout.readline().strip(), "LOCKED")
        for arguments in (("start", "--no-browser"), ("update", str(self.package2)), ("update", "--rollback")):
            result = self.clapperboard(self.root, *arguments)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("another lifecycle operation", result.stderr + result.stdout)
        self.stop_process(process)
        self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)

    def test_interrupted_recovery_and_foreign_plugin_change(self) -> None:
        self.install(self.root)
        self.update(self.root)
        env = dict(os.environ, LS5_ROOT=str(self.root))
        env.pop("LS5_DATA_DIR", None)
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
lines = p.read_text(encoding='utf-8').splitlines()
def trace(frame, event, arg):
    if event == 'line' and frame.f_code.co_filename == str(p) and sys.argv[1] in lines[frame.f_lineno - 1]:
        os._exit(73)
    return trace
sys.settrace(trace)
m.main(sys.argv[2:])
'''
        result = run([sys.executable, "-c", harness, 'write_bytes_atomic(root_manifest_path, new_manifest_bytes)', 'update', str(self.package2)], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        conflict_root = self.work / "foreign-plugin-change"
        shutil.copytree(self.root, conflict_root)
        conflict_journal = conflict_root / "staging" / "lifecycle-journal.json"
        copied_journal = json.loads(conflict_journal.read_text(encoding="utf-8"))
        copied_journal["data"] = str((conflict_root / "data").resolve())
        conflict_journal.write_text(json.dumps(copied_journal), encoding="utf-8")
        plugin_file = conflict_root / "data" / "plugins" / "foreign.txt"
        plugin_file.write_bytes(b"foreign change")
        conflict = self.clapperboard(conflict_root, "recover")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("plugin recovery conflict", conflict.stdout + conflict.stderr)
        self.assertEqual(plugin_file.read_bytes(), b"foreign change")
        self.assertTrue((conflict_root / "staging" / "lifecycle-journal.json").exists())
        result = run([sys.executable, "-c", harness, 'for name, record in journal["metadata"].items():', 'recover'], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        # A guarded read performs the same idempotent recovery automatically.
        result = self.clapperboard(self.root, "verify")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / "staging" / "lifecycle-journal.json").exists())
        self.assertEqual(self.clapperboard(self.root, "update", "--rollback").returncode, 0)

    def test_corrupt_staging_is_rejected_before_transaction(self) -> None:
        self.install(self.root)
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
original = m.copy_payload_entries
def corrupt(source, target, expected, prefix):
    result = original(source, target, expected, prefix)
    (target / 'studio.py').write_text('corrupted', encoding='utf-8')
    return result
m.copy_payload_entries = corrupt
m.main(['update', sys.argv[1]])
'''
        env = dict(os.environ, LS5_ROOT=str(self.root))
        env.pop("LS5_DATA_DIR", None)
        failed = run([sys.executable, "-c", harness, str(self.package2)], env=env)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("staged package payload is corrupt", failed.stdout + failed.stderr)
        self.assertFalse((self.root / "staging" / "lifecycle-pending.json").exists())
        self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)

    def test_partial_metadata_and_orphan_temporary_files(self) -> None:
        self.install(self.root)
        for name in ("MANIFEST.sha256", "version.json", "install.json"):
            with self.subTest(name=name):
                root = self.work / ("metadata-" + name.replace(".", "-"))
                shutil.copytree(self.root, root)
                (root / (name + ".tmp")).write_bytes(b"partial")
                self.assertEqual(self.clapperboard(root, "verify").returncode, 0)
                (root / name).write_bytes(b"partial")
                self.assertNotEqual(self.clapperboard(root, "verify").returncode, 0)

        state_path = self.root / "install.json"
        state = json.loads(state_path.read_text(encoding="utf-8-sig"))
        state["current"] = "different-build"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        result = self.clapperboard(self.root, "verify")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)["metadata_consistent"])

    def test_exit_inside_plugin_bootstrap_recovers(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        before = marker.read_bytes()
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
source = next(Path(sys.argv[1]).glob('versions/*/app/production/plugin_registry.py'))
target_line = next(i for i, line in enumerate(source.read_text(encoding='utf-8').splitlines(), 1) if line.strip() == 'state = _load(data)')
def trace(frame, event, arg):
    if event == 'line' and frame.f_code.co_name == 'install' and frame.f_code.co_filename.endswith('plugin_registry.py'):
        if frame.f_lineno == target_line:
            os._exit(73)
    return trace
sys.settrace(trace)
m.main(['update', sys.argv[1]])
'''
        env = dict(os.environ, LS5_ROOT=str(self.root))
        env.pop("LS5_DATA_DIR", None)
        result = run([sys.executable, "-c", harness, str(self.package2)], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        self.assertTrue((self.root / "staging" / "lifecycle-journal.json").is_file())
        result = self.clapperboard(self.root, "verify")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(marker.read_bytes(), before)
        self.assertFalse((self.root / "staging" / "lifecycle-journal.json").exists())

    def test_kill_after_plugin_file_write_recovers(self) -> None:
        self.install(self.root)
        before = {p.relative_to(self.root / "data" / "plugins").as_posix(): p.read_bytes()
                  for p in (self.root / "data" / "plugins").rglob("*") if p.is_file()}
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
original = m.replace_plugin_file
def write(*args):
    original(*args)
    os._exit(73)
m.replace_plugin_file = write
m.main(['update', sys.argv[1]])
'''
        env = dict(os.environ, LS5_ROOT=str(self.root))
        env.pop("LS5_DATA_DIR", None)
        result = run([sys.executable, "-c", harness, str(self.package2)], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        journal = json.loads((self.root / "staging" / "lifecycle-journal.json").read_text())
        self.assertEqual(journal["phase"], "plugins-planned")
        self.assertIsInstance(journal["plugin_after"], dict)
        result = self.clapperboard(self.root, "recover")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        after = {p.relative_to(self.root / "data" / "plugins").as_posix(): p.read_bytes()
                 for p in (self.root / "data" / "plugins").rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)
        self.assertEqual(self.clapperboard(self.root, "start", "--no-browser").returncode, 0)

    def test_plugin_staged_temp_and_interrupted_restore_recover(self) -> None:
        self.install(self.root)
        # A prior registry file is replaced by bootstrap, so restoring it needs a
        # staged write as well as removing newly installed plugin files.
        plugins = self.root / "data" / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        state = plugins / "state.json"
        state.write_text('{"plugins": []}\n', encoding="utf-8")
        before = {p.relative_to(plugins).as_posix(): p.read_bytes()
                  for p in plugins.rglob("*") if p.is_file()}
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
p = Path(os.environ['LS5_ROOT']) / 'bin' / 'clapperboard.py'
s = importlib.util.spec_from_file_location('audit_clapperboard', p)
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
needle = sys.argv[1]
def trace(frame, event, arg):
    if event == 'line' and frame.f_code.co_name == 'replace_plugin_file':
        import linecache
        line = linecache.getline(frame.f_code.co_filename, frame.f_lineno).strip()
        if line == needle:
            os._exit(73)
    return trace
sys.settrace(trace)
m.main(sys.argv[2:])
'''
        env = dict(os.environ, LS5_ROOT=str(self.root))
        env.pop("LS5_DATA_DIR", None)
        for needle in ("handle.flush()", "os.replace(temporary, destination)",
                       "flush_directory(destination.parent)"):
            with self.subTest(phase=needle):
                result = run([sys.executable, "-c", harness, needle, "update", str(self.package2)], env=env)
                self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
                journal = json.loads((self.root / "staging" / "lifecycle-journal.json").read_text())
                self.assertTrue(journal["plugin_ops"])
                self.assertFalse(list(plugins.rglob("*.tmp")))
                result = self.clapperboard(self.root, "recover")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(before, {p.relative_to(plugins).as_posix(): p.read_bytes()
                                          for p in plugins.rglob("*") if p.is_file()})
                self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)
        # Kill after the state replacement, then kill recovery during its own
        # staged restoration write. A second recovery must remain idempotent.
        harness2 = harness.replace("if line == needle:", "if line == needle and frame.f_locals['operation']['target'] == 'state.json':")
        result = run([sys.executable, "-c", harness2, "flush_directory(destination.parent)", "update", str(self.package2)], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        result = run([sys.executable, "-c", harness, "handle.flush()", "recover"], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        self.assertFalse(list(plugins.rglob("*.tmp")))
        result = self.clapperboard(self.root, "recover")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(before, {p.relative_to(plugins).as_posix(): p.read_bytes()
                                  for p in plugins.rglob("*") if p.is_file()})
        self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)
        self.assertEqual(self.clapperboard(self.root, "start", "--no-browser").returncode, 0)
        result = run([sys.executable, "-c", harness2, "flush_directory(destination.parent)", "update", str(self.package2)], env=env)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        state.unlink()
        result = self.clapperboard(self.root, "recover")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state.read_bytes(), before["state.json"])

    def test_legacy_metadata_normalization_and_orphan_cleanup(self) -> None:
        self.install(self.root)
        path = self.root / "install.json"
        state = json.loads(path.read_text(encoding="utf-8-sig"))
        for key in ("product_version", "build_id", "bundled_plugins", "manifest"):
            state.pop(key, None)
        path.write_text(json.dumps(state), encoding="utf-8")
        orphan = self.root / "staging" / ("txn-" + "a" * 32)
        orphan.mkdir(parents=True)
        (orphan / "partial").write_bytes(b"abandoned")
        old = time.time() - 7200
        os.utime(orphan, (old, old))
        result = self.clapperboard(self.root, "status")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(orphan.exists())
        normalized = self.state(self.root)
        self.assertEqual(normalized["build_id"], BUILD_ID)
        self.assertEqual(normalized["product_version"], PRODUCT_VERSION)
        self.assertTrue(normalized["manifest"]["sha256"])
        self.assertEqual(self.clapperboard(self.root, "verify").returncode, 0)

        orphan.mkdir()
        os.utime(orphan, (old, old))
        normalized["test_reference"] = str(orphan)
        path.write_text(json.dumps(normalized), encoding="utf-8")
        result = self.clapperboard(self.root, "recover")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("referenced orphan staging preserved", result.stdout + result.stderr)
        self.assertTrue(orphan.exists())

    def test_uninstall_keeps_data_and_removes_launcher_before_returning(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        notes_before = (self.root / "data" / "notes" / "one.txt").read_bytes()

        completed = self.uninstall(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        # The launcher deletes itself inside the same Uninstall.cmd run; a leftover
        # Uninstall.cmd would mean a detached delete is still racing a reinstall.
        self.assertFalse((self.root / "Uninstall.cmd").exists())
        self.assertFalse((self.root / "install.json").exists())
        for name in ("versions", "runtime", "bin", "install", "docs", "LICENSES"):
            self.assertFalse((self.root / name).exists(), name)
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(), notes_before)
        receipt = uninstall_receipt(completed)
        self.assertEqual(receipt["schema"], "clapperboard-uninstall/1")
        self.assertTrue(receipt["data_kept"])
        self.assertEqual(receipt["problems"], [])
        self.assertFalse(receipt["retry_needed"])
        self.assertEqual(sorted(receipt["kept_entries"]), ["Uninstall.cmd", "data"])
        self.assertEqual(receipt["launcher_removal"], "self-delete-on-launcher-exit")

    def test_direct_powershell_uninstall_removes_launcher(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        completed = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                         "-File", self.root / "install" / "Uninstall.ps1"])
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        # Invoked directly (not through Uninstall.cmd) the script owns the launcher.
        self.assertFalse((self.root / "Uninstall.cmd").exists())
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])
        self.assertEqual(marker.read_bytes(), marker_before)
        receipt = uninstall_receipt(completed)
        self.assertEqual(receipt["launcher_removal"], "removed")
        self.assertEqual(receipt["problems"], [])

    def test_purge_removes_data_and_program_files(self) -> None:
        self.install(self.root)
        self.data_marker(self.root)
        completed = self.uninstall(self.root, "--purge", "--yes")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        # Uninstall.cmd deletes the launcher after the script returns; the install
        # root itself may remain as an empty directory.
        remaining = sorted(os.listdir(self.root)) if self.root.exists() else []
        self.assertEqual(remaining, [])
        receipt = uninstall_receipt(completed)
        self.assertFalse(receipt["data_kept"])
        self.assertEqual(receipt["kept_entries"], ["Uninstall.cmd"])

    def test_uninstall_then_reinstall_same_root(self) -> None:
        self.assertEqual(self.install(self.root).returncode, 0)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        notes_before = (self.root / "data" / "notes" / "one.txt").read_bytes()

        completed = self.uninstall(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])

        # Reinstall immediately: no detached cleanup may remove files after this point.
        completed = self.install(self.root)
        self.assertTrue((self.root / "install.json").is_file())
        self.assertTrue((self.root / "Uninstall.cmd").is_file())
        state = json.loads((self.root / "install.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["files_verified"], len(self.manifest))
        self.assertEqual(verify_tree(self.root), {"checked": len(self.manifest), "missing": [],
                                                  "changed": [], "ok": True})
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(), notes_before)

        # The old uninstaller fired its detached delete about two seconds after it
        # returned. Stay past that window and prove the reinstalled tree is intact.
        time.sleep(3.5)
        self.assertTrue((self.root / "Uninstall.cmd").is_file())
        self.assertEqual(verify_tree(self.root)["ok"], True)
        self.assertEqual(marker.read_bytes(), marker_before)

    def test_locked_program_file_keeps_retry_state_then_retry_and_reinstall(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        notes_before = (self.root / "data" / "notes" / "one.txt").read_bytes()
        locked = self.root / "runtime" / "python" / "python.exe"

        # A real open file handle is the Windows lock a running backend leaves behind.
        handle = locked.open("rb")
        try:
            failed = self.uninstall(self.root)
        finally:
            handle.close()

        self.assertNotEqual(failed.returncode, 0, "uninstall must fail while a program file is locked")
        # The retry state must survive the failed removal: install\Uninstall.ps1,
        # install.json and the launcher are still there for a second Uninstall.cmd.
        self.assertTrue((self.root / "install" / "Uninstall.ps1").is_file())
        self.assertTrue((self.root / "install.json").is_file())
        self.assertTrue((self.root / "Uninstall.cmd").is_file())
        self.assertTrue(locked.is_file())
        self.assertEqual(marker.read_bytes(), marker_before)
        receipt = uninstall_receipt(failed)
        self.assertEqual(receipt["schema"], "clapperboard-uninstall/1")
        self.assertTrue(receipt["retry_needed"])
        self.assertNotEqual(receipt["problems"], [])
        for name in ("install", "install.json", "Uninstall.cmd"):
            self.assertIn(name, receipt["kept_entries"])
        self.assertEqual(receipt["launcher_removal"], "kept-for-retry")
        self.assertIn("Uninstall.cmd again", receipt["retry_hint"])
        self.assertTrue(any("kept so Uninstall.cmd can be retried" in warning
                            for warning in receipt["warnings"]))

        # After the lock is released, Uninstall.cmd retries to completion.
        completed = self.uninstall(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertFalse((self.root / "install.json").exists())
        self.assertFalse((self.root / "install").exists())
        self.assertFalse((self.root / "Uninstall.cmd").exists())
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(), notes_before)

        # Immediate reinstall to the same root succeeds and keeps the data.
        self.install(self.root)
        self.assertEqual(json.loads((self.root / "install.json").read_text(encoding="utf-8-sig"))["current"],
                         BUILD_ID)
        self.assertEqual(verify_tree(self.root), {"checked": len(self.manifest), "missing": [],
                                                  "changed": [], "ok": True})
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(), notes_before)

    def test_uninstall_stops_recorded_studio_backend(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        sleeper = self.root / "runtime" / "studio-backend-stub.exe"
        shutil.copyfile(self.sleeper, sleeper)
        process = subprocess.Popen([str(sleeper)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_process, process)
        write(self.root / "logs" / "studio.json",
              json.dumps({"pid": process.pid, "origin": "http://127.0.0.1:9",
                          "build_id": BUILD_ID, "data_dir": str(self.root / "data")}))

        completed = self.uninstall(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        process.wait(timeout=30)
        receipt = uninstall_receipt(completed)
        self.assertIsNotNone(receipt["backend"])
        self.assertTrue(receipt["backend"]["stopped"])
        self.assertEqual(receipt["backend"]["pid"], process.pid)
        self.assertEqual(receipt["problems"], [])
        self.assertFalse((self.root / "install.json").exists())
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])
        self.assertEqual(marker.read_bytes(), marker_before)

    def test_uninstall_leaves_recorded_pid_outside_root_alone(self) -> None:
        self.install(self.root)
        write(self.root / "logs" / "studio.json",
              json.dumps({"pid": os.getpid(), "origin": "http://127.0.0.1:9"}))
        completed = self.uninstall(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        # The test runner (this process) must not be treated as the install root's backend.
        self.assertTrue(Path(sys.executable).is_file())
        receipt = uninstall_receipt(completed)
        self.assertIsNone(receipt["backend"])
        self.assertTrue(any("not part of" in warning for warning in receipt["warnings"]))
        self.assertEqual(sorted(os.listdir(self.root)), ["data"])

    def test_update_refreshes_root_version_manifest_and_install_state(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        version_before = (self.root / "version.json").read_bytes()
        manifest_before = (self.root / "MANIFEST.sha256").read_bytes()

        completed, documents = self.update(self.root)
        self.assertGreaterEqual(len(documents), 2)
        self.assertEqual(documents[0]["action"], "update")
        self.assertEqual(documents[0]["build_id"], SECOND_BUILD_ID)
        self.assertEqual(documents[0]["product_version"], SECOND_PRODUCT_VERSION)
        self.assertEqual(documents[0]["previous"], BUILD_ID)
        plugin_report = documents[1]
        self.assertEqual(plugin_report["action"], "bootstrap-plugins")
        self.assertEqual({entry["id"] for entry in plugin_report["plugins"]},
                         {"npr.illustration", "blender.npr-scene"})

        state = self.state(self.root)
        self.assertEqual(state["product_version"], SECOND_PRODUCT_VERSION)
        self.assertEqual(state["build_id"], SECOND_BUILD_ID)
        self.assertEqual(state["current"], SECOND_BUILD_ID)
        self.assertEqual(state["previous"], BUILD_ID)
        self.assertEqual(state["versions"], sorted([BUILD_ID, SECOND_BUILD_ID]))
        self.assertEqual(state["bundled_plugins"],
                         ["blender.npr-scene@0.4.0", "npr.illustration@1.2.0"])
        self.assertEqual(state["manifest"]["sha256"],
                         sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(state["manifest"]["entries"], len(read_manifest(self.root)))
        self.assertEqual(state["files_verified"], len(read_manifest(self.root)))

        version_after = json.loads((self.root / "version.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(version_after["product_version"], SECOND_PRODUCT_VERSION)
        self.assertEqual(version_after["build_id"], SECOND_BUILD_ID)
        self.assertNotEqual((self.root / "version.json").read_bytes(), version_before)

        # The active payload and the CLI status now agree with about/version.json.
        release = json.loads((self.root / "versions" / SECOND_BUILD_ID / "app" /
                              "production" / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(release["version"], SECOND_PRODUCT_VERSION)
        status = json.loads(self.clapperboard(self.root, "status", "--json").stdout)
        self.assertEqual(status["product_version"], SECOND_PRODUCT_VERSION)
        self.assertEqual(status["build_id"], SECOND_BUILD_ID)
        self.assertEqual(status["current"], SECOND_BUILD_ID)
        self.assertEqual(status["previous"], BUILD_ID)
        self.assertEqual(status["bundled_plugins"], state["bundled_plugins"])

        # The update receipt records the new metadata and the refreshed manifest.
        receipt = json.loads((self.root / "receipts" /
                              ("update-" + SECOND_BUILD_ID + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(receipt["schema"], "clapperboard-update/1")
        self.assertEqual(receipt["action"], "update")
        self.assertEqual(receipt["build_id"], SECOND_BUILD_ID)
        self.assertEqual(receipt["product_version"], SECOND_PRODUCT_VERSION)
        self.assertEqual(receipt["previous"], BUILD_ID)
        self.assertEqual(receipt["current"], SECOND_BUILD_ID)
        self.assertEqual(receipt["manifest"]["sha256"],
                         sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(receipt["manifest"]["entries"], len(read_manifest(self.root)))
        self.assertEqual(receipt["bundled_plugins"], state["bundled_plugins"])
        self.assertTrue(receipt["data_kept"])
        self.assertTrue(receipt["at"])
        self.assertNotEqual((self.root / "MANIFEST.sha256").read_bytes(), manifest_before)

        # Data and the previous build payload are preserved.
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(),
                         b"data that must survive uninstall\n")
        self.assertTrue((self.root / "versions" / BUILD_ID / "app" / "studio.py").is_file())

        report = verify_tree(self.root)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checked"], len(read_manifest(self.root)))
        self.assertGreater(report["checked"], len(self.manifest))
        completed = self.clapperboard(self.root, "verify")
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        cli_report = json.loads(completed.stdout)
        self.assertTrue(cli_report["ok"])
        self.assertEqual(cli_report["checked"], len(read_manifest(self.root)))

    def test_update_manifest_covers_the_new_build_payload(self) -> None:
        self.install(self.root)
        manifest_before = read_manifest(self.root)
        self.update(self.root)
        manifest_after = read_manifest(self.root)

        new_payload = "versions/" + SECOND_BUILD_ID + "/app/production/new_feature.py"
        retained_payload = "versions/" + BUILD_ID + "/app/studio.py"
        self.assertIn(new_payload, manifest_after)
        self.assertEqual(manifest_after[new_payload],
                         sha256_file(self.root / new_payload))
        # The refreshed root manifest is the union: it keeps the baseline build files
        # so rollback still has a verifiable payload and uninstall can remove both.
        for relative, digest in manifest_before.items():
            if relative == "version.json":
                # version.json is the only entry the update is supposed to replace.
                self.assertNotEqual(digest, manifest_after[relative])
                continue
            self.assertIn(relative, manifest_after)
            self.assertEqual(digest, manifest_after[relative], relative)
        self.assertIn(retained_payload, manifest_after)
        package_entries = self.manifest2
        for relative, digest in package_entries.items():
            if relative.startswith("versions/" + SECOND_BUILD_ID + "/app/"):
                self.assertEqual(manifest_after[relative], digest, relative)
        self.assertTrue(verify_tree(self.root)["ok"])

        target = self.root / new_payload
        original = target.read_bytes()
        target.write_text("tampered after update\n", encoding="utf-8")
        try:
            report = verify_tree(self.root)
            self.assertFalse(report["ok"])
            self.assertIn(new_payload, report["changed"])
            completed = self.clapperboard(self.root, "verify")
            self.assertEqual(completed.returncode, 1)
            self.assertIn(new_payload, json.loads(completed.stdout)["changed"])
        finally:
            target.write_bytes(original)
        self.assertTrue(verify_tree(self.root)["ok"])

    def test_rollback_restores_metadata_manifest_and_writes_receipt(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        version_before = (self.root / "version.json").read_bytes()
        manifest_before = (self.root / "MANIFEST.sha256").read_bytes()
        self.update(self.root)
        self.assertNotEqual((self.root / "version.json").read_bytes(), version_before)
        self.assertNotEqual((self.root / "MANIFEST.sha256").read_bytes(), manifest_before)

        completed, documents = self.rollback(self.root)
        self.assertGreaterEqual(len(documents), 2)
        self.assertEqual(documents[0], {"action": "rollback", "previous": SECOND_BUILD_ID,
                                        "current": BUILD_ID})
        plugin_report = documents[1]
        self.assertEqual({entry["id"] for entry in plugin_report["plugins"]},
                         {"npr.illustration"})
        self.assertTrue(all(entry["action"] == "kept-installed"
                            for entry in plugin_report["plugins"]))

        state = self.state(self.root)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertEqual(state["build_id"], BUILD_ID)
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["previous"], SECOND_BUILD_ID)
        self.assertEqual(state["versions"], sorted([BUILD_ID, SECOND_BUILD_ID]))
        self.assertEqual(state["bundled_plugins"],
                         ["blender.npr-scene@0.4.0", "npr.illustration@1.2.0"],
                         "rollback keeps both bundled plugins as documented")
        self.assertEqual((self.root / "version.json").read_bytes(), version_before)
        self.assertEqual((self.root / "MANIFEST.sha256").read_bytes(), manifest_before)
        self.assertEqual(state["manifest"]["sha256"],
                         sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(state["manifest"]["entries"], len(read_manifest(self.root)))
        self.assertEqual(state["files_verified"], len(self.manifest))

        receipt = json.loads((self.root / "receipts" /
                              ("rollback-" + BUILD_ID + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(receipt["schema"], "clapperboard-rollback/1")
        self.assertEqual(receipt["action"], "rollback")
        self.assertEqual(receipt["from"], SECOND_BUILD_ID)
        self.assertEqual(receipt["to"], BUILD_ID)
        self.assertEqual(receipt["current"], BUILD_ID)
        self.assertEqual(receipt["previous"], SECOND_BUILD_ID)
        self.assertEqual(receipt["product_version"], PRODUCT_VERSION)
        self.assertEqual(receipt["previous_product_version"], SECOND_PRODUCT_VERSION)
        self.assertTrue(receipt["data_kept"])
        self.assertTrue(receipt["at"])
        self.assertEqual(receipt["manifest"]["sha256"], sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(receipt["manifest"]["entries"], len(read_manifest(self.root)))
        self.assertEqual(receipt["bundled_plugins"],
                         ["blender.npr-scene@0.4.0", "npr.illustration@1.2.0"])

        # The update receipt and the newer build payload stay on disk for a re-update.
        self.assertTrue((self.root / "receipts" / ("update-" + SECOND_BUILD_ID + ".json")).is_file())
        self.assertTrue((self.root / "versions" / SECOND_BUILD_ID / "app" / "studio.py").is_file())
        # Rollback keeps the plugins installed for both builds (documented behaviour).
        for plugin_id, version in (("npr.illustration", "1.2.0"),
                                   ("blender.npr-scene", "0.4.0")):
            self.assertTrue((self.root / "data" / "plugins" / plugin_id / "versions" /
                             version / "manifest.json").is_file(), plugin_id)
        report = verify_tree(self.root)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["checked"], len(self.manifest))
        self.assertEqual(marker.read_bytes(), marker_before)

    def test_failed_update_leaves_metadata_manifest_and_receipts_intact(self) -> None:
        self.install(self.root)
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        install_before = (self.root / "install.json").read_bytes()
        version_before = (self.root / "version.json").read_bytes()
        manifest_before = (self.root / "MANIFEST.sha256").read_bytes()
        receipts_before = sorted(path.name for path in (self.root / "receipts").iterdir())

        # 1) A package that claims the second build but ships no payload.
        missing_payload = self.work / "bad-package-missing-payload"
        if missing_payload.exists():
            shutil.rmtree(missing_payload)
        missing_payload.mkdir()
        write(missing_payload / "version.json",
              json.dumps({"product_version": SECOND_PRODUCT_VERSION,
                          "build_id": SECOND_BUILD_ID}) + "\n")
        completed = self.clapperboard(self.root, "update", str(missing_payload))
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("payload is missing", completed.stdout + completed.stderr)

        # 2) A package whose payload no longer matches its own MANIFEST.sha256.
        corrupt = self.work / "bad-package-corrupt-payload"
        if corrupt.exists():
            shutil.rmtree(corrupt)
        shutil.copytree(self.package2, corrupt)
        tampered = (corrupt / "versions" / SECOND_BUILD_ID / "app" / "production" /
                    "new_feature.py")
        tampered.write_text("TAMPERED = True\n", encoding="utf-8")
        completed = self.clapperboard(self.root, "update", str(corrupt))
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("does not match", completed.stdout + completed.stderr)

        self.assertEqual((self.root / "install.json").read_bytes(), install_before)
        self.assertEqual((self.root / "version.json").read_bytes(), version_before)
        self.assertEqual((self.root / "MANIFEST.sha256").read_bytes(), manifest_before)
        state = self.state(self.root)
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertFalse((self.root / "versions" / SECOND_BUILD_ID).exists())
        self.assertEqual(sorted(path.name for path in (self.root / "receipts").iterdir()),
                         receipts_before)
        staging = self.root / "staging"
        self.assertEqual([path for path in staging.rglob("*") if path.is_file() and path.name != "lifecycle.lock"], []
                         if staging.exists() else [])
        self.assertEqual(marker.read_bytes(), marker_before)
        self.assertEqual(verify_tree(self.root), {"checked": len(self.manifest), "missing": [],
                                                  "changed": [], "ok": True})
