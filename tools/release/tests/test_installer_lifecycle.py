r"""Installer lifecycle regression tests (real Install.cmd/Uninstall.cmd, temp roots).

Covers the reinstall-after-uninstall defect (a detached timed launcher delete raced
the next install) and the retry-after-locked-file defect: the uninstaller used to
delete its own install\ directory before the runtime, so one locked runtime file left
a tree that could never be uninstalled again (no install\Uninstall.ps1, install.json
still present, Install.cmd refusing to reinstall).

The tests drive the real installer scripts against a synthetic package whose
bundled interpreter and ffprobe are tiny native stubs (compiled with the .NET
Framework C# compiler bundled with Windows). Every path stays under a temporary
directory; the real %LOCALAPPDATA%, <formal-data-dir> and any built release are never
touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent
INSTALLER = TOOL / "source" / "installer"
BUILD_ID = "2.1.0-test"
PRODUCT_VERSION = "2.1.0"
STUB_SOURCE = """\
public static class Stub
{
    public static int Main(string[] arguments)
    {
        System.Console.WriteLine("stub " + System.String.Join(" ", arguments));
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


def run(command, timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run([str(part) for part in command], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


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


def build_package(root: Path, stub: Path) -> None:
    """A minimal but complete install-root package: real installer scripts, stub runtime."""
    root.mkdir(parents=True, exist_ok=True)
    for name in ("Install.cmd", "Start.cmd", "Uninstall.cmd", "update.cmd"):
        shutil.copyfile(INSTALLER / "cmd" / name, root / name)
    for name in ("Install.ps1", "Uninstall.ps1"):
        (root / "install").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(INSTALLER / name, root / "install" / name)
    (root / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(INSTALLER / "clapperboard.py", root / "bin" / "clapperboard.py")
    write(root / "versions" / BUILD_ID / "app" / "studio.py",
          "raise SystemExit('stub payload is never started in these tests')\n")
    write(root / "docs" / "README.md", "# stub docs\n")
    write(root / "LICENSES" / "README.md", "# stub licenses\n")
    write(root / "runtime" / "manifest.json",
          json.dumps({"python": {"version": "stub"}, "ffmpeg": {"version": "stub"},
                      "wheels": []}, indent=2) + "\n")
    (root / "runtime" / "python").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(stub, root / "runtime" / "python" / "python.exe")
    (root / "runtime" / "ffmpeg" / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(stub, root / "runtime" / "ffmpeg" / "bin" / "ffprobe.exe")
    write(root / "version.json",
          json.dumps({"product_version": PRODUCT_VERSION, "build_id": BUILD_ID}) + "\n")
    entries = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == "MANIFEST.sha256":
            continue
        entries[path.relative_to(root).as_posix()] = sha256_file(path)
    manifest = "".join(entries[relative] + "  " + relative + "\n" for relative in sorted(entries))
    (root / "MANIFEST.sha256").write_text(manifest, encoding="utf-8", newline="\n")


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
        build_package(cls.package, cls.stub)
        cls.manifest = read_manifest(cls.package)

    def setUp(self) -> None:
        self.root = self.work / ("root-" + self._testMethodName)
        if self.root.exists():
            shutil.rmtree(self.root)

    def install(self, root: Path, *extra):
        completed = run(["cmd.exe", "/c", self.package / "Install.cmd", "-Root", root, *extra])
        self.assertEqual(completed.returncode, 0,
                         "Install.cmd failed: " + completed.stdout + completed.stderr)
        return completed

    def uninstall(self, root: Path, *extra):
        return run(["cmd.exe", "/c", root / "Uninstall.cmd", *extra])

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
        completed = self.install(self.root)
        state = json.loads((self.root / "install.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertEqual(state["files_verified"], len(self.manifest))
        self.assertTrue((self.root / "data").is_dir())
        self.assertEqual(sha256_file(self.root / "Uninstall.cmd"),
                         sha256_file(self.package / "Uninstall.cmd"))
        self.assertEqual(verify_tree(self.root), {"checked": len(self.manifest), "missing": [],
                                                  "changed": [], "ok": True})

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


if __name__ == "__main__":
    unittest.main()
