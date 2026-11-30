r"""Installer migration regression tests (synthetic legacy roots, temp directories).

The shipped 2.1.3/2.1.4/2.1.5 updater only copies the incoming app payload; it never
replaces the installed control script, so an ordinary update hop leaves the old
updater in place. These tests build a synthetic root with shipped-2.1.3-style
metadata (no manifest/bundled_plugins identity fields, legacy control script, no
Migrate.cmd) and migrate it with a second synthetic package through
clapperboard.py migrate. They cover:

* the migrated version/metadata/manifest/plugins/data marker and migration receipt;
* the new control script then running a normal update and rollback;
* process-kill interruption at several migration phases, recovered by
  migrate --resume or the installed recover command;
* --rollback-migration restoring the backed-up control set and old version;
* incoming-package verification, downgrade refusal, and the Studio backend gate.

Every path stays under a temporary directory; the real %LOCALAPPDATA%, <data-dir>
and any built release are never touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_installer_lifecycle import (  # noqa: E402
    BUILD_ID,
    FIRST_PAYLOAD,
    FIRST_PLUGINS,
    PRODUCT_VERSION,
    SECOND_PAYLOAD,
    SECOND_PLUGINS,
    SLEEPER_SOURCE,
    build_package,
    compile_stub,
    find_csc,
    json_documents,
    read_manifest,
    run,
    sha256_file,
    verify_tree,
    write,
)

MIGRATE_BUILD_ID = "2.1.1-migration-test"
MIGRATE_PRODUCT_VERSION = "2.1.1"
THIRD_BUILD_ID = "2.1.2-migration-test"
THIRD_PRODUCT_VERSION = "2.1.2"
MIGRATE_PAYLOAD = dict(SECOND_PAYLOAD)
MIGRATE_PLUGINS = dict(SECOND_PLUGINS)
THIRD_PAYLOAD = dict(SECOND_PAYLOAD)
THIRD_PAYLOAD["production/third_feature.py"] = "THIRD = '" + THIRD_PRODUCT_VERSION + "'\n"
LEGACY_CONTROL = """#!/usr/bin/env python3
\"\"\"Shipped 2.1.3-style control tool: update copies payload, never itself.\"\"\"
raise SystemExit("legacy control tool: use the new package's Migrate.cmd")
"""


def rewrite_manifest(root: Path) -> dict:
    entries = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.sha256":
            entries[path.relative_to(root).as_posix()] = sha256_file(path)
    manifest = "".join(entries[relative] + "  " + relative + "\n" for relative in sorted(entries))
    (root / "MANIFEST.sha256").write_text(manifest, encoding="utf-8", newline="\n")
    return entries


def build_legacy_package(root: Path, stub: Path, build_id: str, product_version: str,
                         payload: dict, plugins: dict) -> dict:
    """A package as an older shipped one looks to this hop: legacy control, no Migrate.cmd."""
    build_package(root, stub, build_id=build_id, product_version=product_version,
                  payload=payload, plugins=plugins)
    (root / "Migrate.cmd").unlink(missing_ok=True)
    write(root / "bin" / "clapperboard.py", LEGACY_CONTROL)
    rewrite_manifest(root)
    return read_manifest(root)


def install_legacy_root(root: Path, package: Path) -> dict:
    """Copy a package into an install root and write shipped-2.1.3-style install.json."""
    for name in ("runtime", "versions", "bin", "install", "docs", "LICENSES"):
        shutil.copytree(package / name, root / name)
    for path in sorted(package.iterdir()):
        if path.is_file():
            shutil.copyfile(path, root / path.name)
    for name in ("data", "logs", "receipts"):
        (root / name).mkdir()
    version = json.loads((root / "version.json").read_text(encoding="utf-8"))
    manifest = read_manifest(root)
    state = {
        "schema": "clapperboard-install/1",
        "product": "Clapperboard",
        "display_name": "Clapperboard",
        "product_version": version["product_version"],
        "build_id": version["build_id"],
        "current": version["build_id"],
        "previous": None,
        "versions": [version["build_id"]],
        "root": str(root),
        "data_dir": str(root / "data"),
        "layout": "per-user",
        "install_method": "copy",
        "requires_admin": False,
        "elevated": False,
        "registry_writes": 0,
        "installed_at": "2026-12-01T00:00:00+00:00",
        "files_verified": len(manifest),
        "runtime": {"manifest_sha256": sha256_file(root / "runtime" / "manifest.json"),
                    "python": "stub", "ffmpeg": "stub"},
    }
    write(root / "install.json", json.dumps(state, indent=2, sort_keys=True) + "\n")
    return state


@unittest.skipUnless(sys.platform == "win32", "the Clapperboard installer is Windows-only")
class InstallerMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.work = Path(tempfile.mkdtemp(prefix="installer-migration-"))
        cls.addClassCleanup(shutil.rmtree, cls.work, True)
        csc = find_csc()
        if csc is None:
            raise unittest.SkipTest("the .NET Framework C# compiler (csc.exe) is unavailable")
        cls.stub = cls.work / "stub.exe"
        compile_stub(csc, cls.stub)
        cls.sleeper = cls.work / "sleeper.exe"
        compile_stub(csc, cls.sleeper, SLEEPER_SOURCE)
        cls.legacy_package = cls.work / "package-legacy-2.1.0"
        cls.legacy_manifest = build_legacy_package(
            cls.legacy_package, cls.stub, BUILD_ID, PRODUCT_VERSION,
            FIRST_PAYLOAD, FIRST_PLUGINS)
        cls.package = cls.work / "package-2.1.1"
        build_package(cls.package, cls.stub, build_id=MIGRATE_BUILD_ID,
                      product_version=MIGRATE_PRODUCT_VERSION,
                      payload=MIGRATE_PAYLOAD, plugins=MIGRATE_PLUGINS)
        cls.manifest = read_manifest(cls.package)
        cls.package3 = cls.work / "package-2.1.2"
        build_package(cls.package3, cls.stub, build_id=THIRD_BUILD_ID,
                      product_version=THIRD_PRODUCT_VERSION,
                      payload=THIRD_PAYLOAD, plugins=MIGRATE_PLUGINS)
        cls.manifest3 = read_manifest(cls.package3)

    def setUp(self) -> None:
        self.root = self.work / ("root-" + self._testMethodName)
        if self.root.exists():
            shutil.rmtree(self.root)

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def clean_env(root: Path | None = None) -> dict:
        env = dict(os.environ)
        for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "LS5_DATA_DIR", "LS5_ROOT"):
            env.pop(name, None)
        if root is not None:
            env["LS5_ROOT"] = str(root)
        return env

    def state(self, root: Path) -> dict:
        return json.loads((root / "install.json").read_text(encoding="utf-8-sig"))

    def migrate(self, root: Path, package: Path | None = None, *extra):
        incoming = str(package or self.package)
        # The entry point is the new package's control script; the incoming package
        # is just an argument (it may be an older or corrupt package under test).
        return run([sys.executable, "-Es", "-X", "utf8", "-B",
                    self.package / "bin" / "clapperboard.py", "migrate", str(root),
                    incoming, *extra], env=self.clean_env())

    def tool(self, root: Path, *arguments):
        """Run the new control code against an explicit root (installed script may be legacy)."""
        return run([sys.executable, "-Es", "-X", "utf8", "-B",
                    self.package / "bin" / "clapperboard.py", *arguments],
                   env=self.clean_env(root))

    def installed(self, root: Path, *arguments):
        return run([sys.executable, "-Es", "-X", "utf8", "-B",
                    root / "bin" / "clapperboard.py", *arguments],
                   env=self.clean_env(root))

    def data_marker(self, root: Path) -> Path:
        marker = root / "data" / "probe-marker.json"
        marker.write_text('{"probe": "installer-migration", "round": 1}' + "\n", encoding="utf-8")
        write(root / "data" / "notes" / "one.txt", "data that must survive migration\n")
        write(root / "data" / "plugins" / "user-notes" / "README.md", "user plugin file\n")
        return marker

    def migrate_legacy(self) -> Path:
        install_legacy_root(self.root, self.legacy_package)
        return self.root

    def assert_old_control_state(self, root: Path, marker_before: bytes) -> None:
        state = self.state(root)
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertEqual((root / "bin" / "clapperboard.py").read_text(encoding="utf-8"),
                         LEGACY_CONTROL)
        self.assertFalse((root / "Migrate.cmd").exists())
        self.assertTrue(verify_tree(root)["ok"])
        self.assertFalse((root / "versions" / MIGRATE_BUILD_ID).exists())
        self.assertIn(b'"probe": "installer-migration"', marker_before)
        self.assertFalse((root / "staging" / "lifecycle-journal.json").exists())
        plugins = [path for path in (root / "data" / "plugins").rglob("manifest.json")]
        self.assertEqual(plugins, [])
        self.assertEqual((root / "data" / "plugins" / "user-notes" / "README.md").read_bytes(),
                         b"user plugin file\n")

    # -- migration -------------------------------------------------------
    def test_legacy_install_migrates_to_new_control_metadata_and_plugins(self) -> None:
        self.migrate_legacy()
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        old = {name: (self.root / name).read_bytes()
               for name in ("version.json", "MANIFEST.sha256")}
        old_control = sha256_file(self.root / "bin" / "clapperboard.py")

        completed = self.migrate(self.root)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        documents = json_documents(completed.stdout)
        self.assertGreaterEqual(len(documents), 2, completed.stdout)
        report = documents[0]
        self.assertEqual(report["action"], "migrate")
        self.assertEqual(report["build_id"], MIGRATE_BUILD_ID)
        self.assertEqual(report["product_version"], MIGRATE_PRODUCT_VERSION)
        self.assertEqual(report["previous"], BUILD_ID)
        self.assertEqual(report["backup"], "staging/migration-backup")
        self.assertIn("bin/clapperboard.py", report["control_files"])
        self.assertIn("Migrate.cmd", report["control_files"])
        plugin_report = documents[1]
        self.assertEqual({entry["id"] for entry in plugin_report["plugins"]},
                         {"npr.illustration", "blender.npr-scene"})

        state = self.state(self.root)
        self.assertEqual(state["current"], MIGRATE_BUILD_ID)
        self.assertEqual(state["build_id"], MIGRATE_BUILD_ID)
        self.assertEqual(state["previous"], BUILD_ID)
        self.assertEqual(state["product_version"], MIGRATE_PRODUCT_VERSION)
        self.assertEqual(state["versions"], sorted([BUILD_ID, MIGRATE_BUILD_ID]))
        self.assertEqual(state["bundled_plugins"],
                         ["blender.npr-scene@0.4.0", "npr.illustration@1.2.0"])
        self.assertEqual(state["manifest"]["sha256"], sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(state["manifest"]["entries"], len(read_manifest(self.root)))
        self.assertEqual(state["files_verified"], len(read_manifest(self.root)))

        for relative in ("bin/clapperboard.py", "install/Install.ps1", "install/Uninstall.ps1",
                         "Install.cmd", "Start.cmd", "Uninstall.cmd", "update.cmd", "Migrate.cmd"):
            self.assertEqual(sha256_file(self.root / relative),
                             sha256_file(self.package / relative), relative)
        self.assertNotEqual(sha256_file(self.root / "bin" / "clapperboard.py"), old_control)

        self.assertEqual((self.root / "version.json").read_bytes(),
                         (self.package / "version.json").read_bytes())
        manifest = read_manifest(self.root)
        for relative, digest in self.manifest.items():
            if relative.startswith("versions/" + MIGRATE_BUILD_ID + "/app/"):
                self.assertEqual(manifest[relative], digest, relative)
        for relative in self.legacy_manifest:
            if relative.startswith("versions/" + BUILD_ID + "/app/"):
                self.assertEqual(manifest[relative], self.legacy_manifest[relative], relative)
        self.assertEqual(manifest["version.json"], sha256_file(self.root / "version.json"))
        self.assertTrue(verify_tree(self.root)["ok"])
        verified = self.installed(self.root, "verify")
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        status = json.loads(self.installed(self.root, "status", "--json").stdout)
        self.assertEqual(status["product_version"], MIGRATE_PRODUCT_VERSION)
        self.assertEqual(status["build_id"], MIGRATE_BUILD_ID)
        self.assertEqual(status["previous"], BUILD_ID)

        for plugin_id, version in MIGRATE_PLUGINS.items():
            self.assertTrue((self.root / "data" / "plugins" / plugin_id / "versions" /
                             version / "manifest.json").is_file(), plugin_id)
        self.assertEqual(marker.read_bytes(),
                         marker_before)
        self.assertEqual((self.root / "data" / "notes" / "one.txt").read_bytes(),
                         b"data that must survive migration\n")
        self.assertEqual((self.root / "data" / "plugins" / "user-notes" / "README.md").read_bytes(),
                         b"user plugin file\n")

        receipt_path = self.root / "receipts" / ("migration-" + MIGRATE_BUILD_ID + ".json")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["schema"], "clapperboard-migration/1")
        self.assertEqual(receipt["action"], "migrate")
        self.assertEqual(receipt["from"], {"build_id": BUILD_ID,
                                          "product_version": PRODUCT_VERSION})
        self.assertEqual(receipt["to"], {"build_id": MIGRATE_BUILD_ID,
                                         "product_version": MIGRATE_PRODUCT_VERSION})
        self.assertEqual(receipt["current"], MIGRATE_BUILD_ID)
        self.assertEqual(receipt["previous"], BUILD_ID)
        self.assertEqual(receipt["manifest"]["sha256"],
                         sha256_file(self.root / "MANIFEST.sha256"))
        self.assertEqual(receipt["package"]["manifest_sha256"],
                         sha256_file(self.package / "MANIFEST.sha256"))
        self.assertTrue(receipt["data_kept"])
        backup_dir = self.root / "staging" / "migration-backup"
        backup = json.loads((backup_dir / "backup.json").read_text(encoding="utf-8"))
        self.assertEqual(backup["schema"], "clapperboard-migration-backup/1")
        self.assertEqual(backup["target"], MIGRATE_BUILD_ID)
        self.assertEqual(backup["from"], {"build_id": BUILD_ID,
                                          "product_version": PRODUCT_VERSION})
        self.assertEqual(backup["files"]["bin/clapperboard.py"], old_control)
        self.assertEqual((backup_dir / "control" / "bin" / "clapperboard.py").read_text(
            encoding="utf-8"), LEGACY_CONTROL)
        self.assertEqual((backup_dir / "control" / "version.json").read_bytes(),
                         old["version.json"])
        self.assertEqual((backup_dir / "control" / "MANIFEST.sha256").read_bytes(),
                         old["MANIFEST.sha256"])
        self.assertEqual(backup["absent"], ["Migrate.cmd"])
        self.assertFalse((self.root / "staging" / "lifecycle-journal.json").exists())
        self.assertEqual(list((self.root / "staging").glob("txn-*")), [])

        updated = self.installed(self.root, "update", str(self.package3))
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        state = self.state(self.root)
        self.assertEqual(state["current"], THIRD_BUILD_ID)
        self.assertEqual(state["previous"], MIGRATE_BUILD_ID)
        self.assertEqual(state["product_version"], THIRD_PRODUCT_VERSION)
        self.assertTrue(verify_tree(self.root)["ok"])
        rolled_back = self.installed(self.root, "update", "--rollback")
        self.assertEqual(rolled_back.returncode, 0, rolled_back.stdout + rolled_back.stderr)
        state = self.state(self.root)
        self.assertEqual(state["current"], MIGRATE_BUILD_ID)
        self.assertEqual(state["previous"], THIRD_BUILD_ID)
        self.assertEqual((self.root / "version.json").read_bytes(),
                         (self.package / "version.json").read_bytes())
        self.assertTrue(verify_tree(self.root)["ok"])
        self.assertEqual(marker.read_bytes(),
                         marker_before)

        again = self.migrate(self.root)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(json_documents(again.stdout)[0]["status"], "already-migrated")
        self.assertEqual(self.state(self.root)["current"], MIGRATE_BUILD_ID)

    # -- Studio gate -----------------------------------------------------
    @staticmethod
    def stop_process(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def test_migrate_requires_stopped_studio_and_ignores_unrelated_pid(self) -> None:
        self.migrate_legacy()
        before = (self.root / "install.json").read_bytes()
        backend = self.root / "runtime" / "studio-backend-stub.exe"
        shutil.copyfile(self.sleeper, backend)
        process = subprocess.Popen([str(backend)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_process, process)
        write(self.root / "logs" / "studio.json",
              json.dumps({"pid": process.pid, "origin": "http://127.0.0.1:9"}))
        refused = self.migrate(self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("still running", refused.stdout + refused.stderr)
        self.assertEqual((self.root / "install.json").read_bytes(), before)
        self.assertFalse((self.root / "staging" / "lifecycle-journal.json").exists())
        self.assertFalse((self.root / "receipts" / ("migration-" + MIGRATE_BUILD_ID + ".json"))
                         .exists())
        self.stop_process(process)

        write(self.root / "logs" / "studio.json", json.dumps({"pid": os.getpid()}))
        migrated = self.migrate(self.root)
        self.assertEqual(migrated.returncode, 0, migrated.stdout + migrated.stderr)
        studio = json_documents(migrated.stdout)[0]["studio"]
        self.assertTrue(studio["recorded"])
        self.assertFalse(studio["owned"])
        self.assertIn("not part of", studio["warning"])

    def test_migrate_refuses_a_pending_transaction_journal(self) -> None:
        self.migrate_legacy()
        journal = self.root / "staging" / "lifecycle-journal.json"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_bytes(b'{"schema":')
        refused = self.migrate(self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--resume", refused.stdout + refused.stderr)
        self.assertEqual(journal.read_bytes(), b'{"schema":')
        self.assertEqual(self.state(self.root)["current"], BUILD_ID)

    # -- interruption ----------------------------------------------------
    def test_interrupted_migration_restores_old_state_and_resumes(self) -> None:
        harness = r'''
import importlib.util, os, sys
from pathlib import Path
package = Path(sys.argv[1])
root = Path(sys.argv[2])
needle = sys.argv[3]
p = package / "bin" / "clapperboard.py"
spec = importlib.util.spec_from_file_location("audit_migration", p)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
lines = p.read_text(encoding="utf-8").splitlines()
def trace(frame, event, arg):
    if event == "line" and frame.f_code.co_filename == str(p):
        if needle in lines[frame.f_lineno - 1]:
            os._exit(73)
    return trace
sys.settrace(trace)
module.main(["migrate", str(root), str(package)])
'''
        phases = [
            'journal_write(root, journal, "control-backed-up")',
            "staged_app.rename(target)",
            'journal_write(root, journal, "control-written")',
            'journal_write(root, journal, "install-written")',
        ]
        for number, needle in enumerate(phases):
            with self.subTest(phase=needle):
                root = self.work / ("interrupted-" + str(number))
                if root.exists():
                    shutil.rmtree(root)
                install_legacy_root(root, self.legacy_package)
                marker = self.data_marker(root)
                marker_before = marker.read_bytes()
                old = {name: (root / name).read_bytes()
                       for name in ("version.json", "MANIFEST.sha256")}
                killed = run([sys.executable, "-c", harness, str(self.package),
                              str(root), needle], env=self.clean_env())
                self.assertEqual(killed.returncode, 73, killed.stdout + killed.stderr)
                self.assertTrue((root / "staging" / "lifecycle-journal.json").is_file())

                if number == 2:
                    recovered = self.installed(root, "recover")
                else:
                    recovered = self.migrate(root, None, "--resume")
                self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
                self.assert_old_control_state(root, marker.read_bytes())
                self.assertEqual((root / "version.json").read_bytes(), old["version.json"])
                self.assertEqual((root / "MANIFEST.sha256").read_bytes(), old["MANIFEST.sha256"])
                self.assertEqual(self.tool(root, "verify").returncode, 0)
                self.assertFalse((root / "receipts" / ("migration-" + MIGRATE_BUILD_ID +
                                                       ".json")).exists())

                retried = self.migrate(root)
                self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
                self.assertEqual(self.state(root)["current"], MIGRATE_BUILD_ID)
                self.assertTrue(verify_tree(root)["ok"])
                self.assertEqual(marker.read_bytes(),
                                 marker_before)

    # -- rollback-migration ----------------------------------------------
    def test_rollback_migration_restores_control_set_and_old_version(self) -> None:
        self.migrate_legacy()
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        old = {name: (self.root / name).read_bytes()
               for name in ("version.json", "MANIFEST.sha256")}
        old_controls = {relative: (self.root / relative).read_bytes()
                        for relative in ("bin/clapperboard.py", "install/Install.ps1",
                                         "Install.cmd", "Start.cmd", "Uninstall.cmd",
                                         "update.cmd")}
        migrated = self.migrate(self.root)
        self.assertEqual(migrated.returncode, 0, migrated.stdout + migrated.stderr)
        self.assertTrue((self.root / "Migrate.cmd").is_file())
        migrated_install = (self.root / "install.json").read_bytes()

        rolled = self.migrate(self.root, None, "--rollback-migration")
        self.assertEqual(rolled.returncode, 0, rolled.stdout + rolled.stderr)
        report = json_documents(rolled.stdout)[0]
        self.assertEqual(report["action"], "migrate-rollback")
        self.assertEqual(report["from"], MIGRATE_BUILD_ID)
        self.assertEqual(report["current"], BUILD_ID)
        state = self.state(self.root)
        self.assertEqual(state["current"], BUILD_ID)
        self.assertEqual(state["build_id"], BUILD_ID)
        self.assertEqual(state["product_version"], PRODUCT_VERSION)
        self.assertEqual((self.root / "version.json").read_bytes(), old["version.json"])
        self.assertEqual((self.root / "MANIFEST.sha256").read_bytes(), old["MANIFEST.sha256"])
        for relative, payload in old_controls.items():
            self.assertEqual((self.root / relative).read_bytes(), payload, relative)
        self.assertFalse((self.root / "Migrate.cmd").exists())
        self.assertTrue(verify_tree(self.root)["ok"])
        self.assertEqual(self.tool(self.root, "verify").returncode, 0)
        receipt = json.loads((self.root / "receipts" /
                              ("rollback-migration-" + BUILD_ID + ".json")).read_text(
                                  encoding="utf-8"))
        self.assertEqual(receipt["schema"], "clapperboard-migration/1")
        self.assertEqual(receipt["action"], "migrate-rollback")
        self.assertEqual(receipt["from"]["build_id"], MIGRATE_BUILD_ID)
        self.assertEqual(receipt["to"], {"build_id": BUILD_ID,
                                         "product_version": PRODUCT_VERSION})
        self.assertTrue(receipt["data_kept"])
        self.assertEqual(marker.read_bytes(),
                         marker_before)
        for plugin_id, version in MIGRATE_PLUGINS.items():
            self.assertTrue((self.root / "data" / "plugins" / plugin_id / "versions" /
                             version / "manifest.json").is_file(), plugin_id)
        self.assertEqual((self.root / "data" / "plugins" / "user-notes" / "README.md").read_bytes(),
                         b"user plugin file\n")
        self.assertTrue((self.root / "versions" / MIGRATE_BUILD_ID / "app" / "studio.py").is_file())

        again = self.migrate(self.root)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        again_state = self.state(self.root)
        first_state = json.loads(migrated_install)
        for key in ("build_id", "current", "previous", "product_version", "versions",
                    "bundled_plugins", "files_verified", "manifest"):
            self.assertEqual(again_state[key], first_state[key], key)
        self.assertTrue(verify_tree(self.root)["ok"])

        fresh = self.work / "rollback-nothing"
        if fresh.exists():
            shutil.rmtree(fresh)
        install_legacy_root(fresh, self.legacy_package)
        nothing = self.migrate(fresh, None, "--rollback-migration")
        self.assertNotEqual(nothing.returncode, 0)
        self.assertIn("no migration backup", nothing.stdout + nothing.stderr)

    # -- package verification --------------------------------------------
    def test_migrate_verifies_incoming_package_and_fails_closed(self) -> None:
        self.migrate_legacy()
        marker = self.data_marker(self.root)
        marker_before = marker.read_bytes()
        before = {name: (self.root / name).read_bytes()
                  for name in ("version.json", "MANIFEST.sha256", "install.json")}

        corrupt = self.work / "package-corrupt"
        if corrupt.exists():
            shutil.rmtree(corrupt)
        shutil.copytree(self.package, corrupt)
        (corrupt / "versions" / MIGRATE_BUILD_ID / "app" / "production" /
         "new_feature.py").write_text("TAMPERED = True\n", encoding="utf-8")
        failed = self.migrate(self.root, corrupt)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("does not match", failed.stdout + failed.stderr)

        runtime_changed = self.work / "package-runtime-change"
        if runtime_changed.exists():
            shutil.rmtree(runtime_changed)
        shutil.copytree(self.package, runtime_changed)
        write(runtime_changed / "runtime" / "manifest.json",
              json.dumps({"python": {"version": "different"}}) + "\n")
        failed = self.migrate(self.root, runtime_changed)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("bundled runtime", failed.stdout + failed.stderr)

        for name, payload in before.items():
            self.assertEqual((self.root / name).read_bytes(), payload, name)
        self.assertFalse((self.root / "staging" / "lifecycle-journal.json").exists())
        self.assertFalse((self.root / "receipts" / ("migration-" + MIGRATE_BUILD_ID +
                                                    ".json")).exists())
        self.assertFalse((self.root / "versions" / MIGRATE_BUILD_ID).exists())
        self.assertEqual(marker.read_bytes(),
                         marker_before)
        self.assertTrue(verify_tree(self.root)["ok"])

        migrated = self.migrate(self.root)
        self.assertEqual(migrated.returncode, 0, migrated.stdout + migrated.stderr)
        older = self.migrate(self.root, self.legacy_package)
        self.assertNotEqual(older.returncode, 0)
        self.assertIn("older", older.stdout + older.stderr)
        self.assertEqual(self.state(self.root)["current"], MIGRATE_BUILD_ID)
        same = self.migrate(self.root, self.root)
        self.assertNotEqual(same.returncode, 0)
        self.assertIn("separate extracted package", same.stdout + same.stderr)


if __name__ == "__main__":
    unittest.main()
