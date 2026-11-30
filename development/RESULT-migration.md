# Installer migration (shipped 2.1.3/2.1.4/2.1.5 roots)

Date: 2026-11-30 (Asia/Taipei) · Installer migration worker · Option A (self-contained
portable package, per-user, no admin). Local candidate; **not published**.

Baseline: `<integrated-worktree>` @ `c99518b`
(v2.1.6 source). Implementation commit: **`e0067a7`**. This document is a
docs-only commit after that one; the tool, tests and evidence are in `e0067a7`.

## Verdict

The documented HOLD caveat — *a shipped 2.1.3/2.1.4/2.1.5 install keeps running its old
installed updater for the hop and therefore does not deploy the journaled
crash-recovery/metadata updater* — now has a tested one-shot migration path that
replaces the old control set from the new package.

| Item | Status | Evidence and limits |
| --- | --- | --- |
| One-shot migration entry point | Implemented | New package-root `Migrate.cmd <installed-root> [<package-dir>]` plus the `migrate` subcommand of the package's own `bin/clapperboard.py`. It verifies the installed root and the incoming package (version/build id, `MANIFEST.sha256`, app payload, control files, matching bundled runtime), refuses while a recorded Studio backend under that root is alive (waits or aborts; unrelated pids are left untouched and never killed), takes the existing lifecycle lock, and deploys the new control script, updater, root launchers, `version.json`, `MANIFEST.sha256`, `install.json` and both bundled plugins through the existing journaled transaction. `data/`, user plugins and projects are untouched. |
| Durable migration backup and receipt | Implemented | The replaced control set (control scripts/launchers, old `version.json`, `MANIFEST.sha256`, `install.json`) plus the plugin-registry state hash/copy is written to `<root>/staging/migration-backup` before the live change. The migration receipt is `receipts/migration-<build>.json` (`clapperboard-migration/1`) with from/to identity, package hashes, manifest, plugin report, backup list and Studio gate result. |
| Interruption recovery | Implemented | Migration reuses the v4 lifecycle journal (actions `migrate` and `migrate-rollback`, phases `control-backed-up`/`control-written`). `recover`, `Migrate.cmd <root> --resume`, or any guarded command restores the old control set, payload, plugins and metadata and verifies the old tree; a retried migration then completes. |
| Migration rollback | Implemented | `Migrate.cmd <root> --rollback-migration` journal-restores the backed-up control set and old `version.json`/`MANIFEST.sha256`/`install.json`, writes `receipts/rollback-migration-<old-build>.json`, verifies the old tree with the old `MANIFEST.sha256`, and leaves data/plugins untouched. The migrated app payload stays on disk but is no longer listed by the restored manifest. |
| Shipped with the next package | Implemented | `cmd/Migrate.cmd` is added to the builder's `INSTALL_ENTRIES`, to the scanner's `required_members`, and to the portable README; `source/inputs.lock.json` is relocked. `Install.ps1` copies it like the other root launchers. |
| Published ZIPs | Unchanged | The released 2.1.3 and 2.1.6 ZIPs were only read by the probe. No published package, formal data or release binary was modified or republished. |
| 2.1.3 -> 2.1.6 hop without migration | Still the old behaviour | Running an old installed `update.cmd` alone still keeps the old updater. Migration is the required control-plane step until the first package built from this commit ships `Migrate.cmd`. |
| Already-broken hopped roots | Not repaired | A root where the old updater already ran (e.g. `install.json` says 2.1.6 while `version.json`/`MANIFEST.sha256` still describe 2.1.3) fails closed as inconsistent metadata; it is not silently normalized or repaired. |
| Power-loss safety | Not claimed | Process-kill recovery is tested; Windows power-loss ordering, directory durability and uncooperative external writers retain the v4 limits. There is no whole-journal checksum. |

## What ships

- `tools/release/source/installer/clapperboard.py`: `migrate` subcommand,
  `--resume`, `--rollback-migration`, `--wait-studio`; `migrate`/
  `migrate-rollback` journal actions and phases; `recover` handling for an
  interrupted migration (including removing the empty new-build directory);
  Studio-backend ownership check by process image path.
- `tools/release/source/installer/cmd/Migrate.cmd`: package-root launcher,
  `Migrate.cmd <installed-root> [<package-dir>]`, using the package's bundled runtime.
- `tools/release/build/build_release.py` + `tools/release/scan/rules.json` +
  `tools/release/source/inputs.lock.json`: the launcher is a first-class package
  entry and a required member; inputs are relocked.
- `tools/release/source/release-overlay/README-PORTABLE.md`: layout and migration
  usage for users.
- `tools/release/tests/test_installer_migration.py`: six regression tests over
  synthetic shipped-2.1.3-style roots.
- `tools/release/tests/probe_migration.py`: repeatable real released-ZIP probe.
- `tools/release/tests/test_installer_lifecycle.py`: its synthetic package helper
  now ships every `cmd/*.cmd` entry, so all existing install/update tests keep
  exercising the same launcher set as a built package.

## Tests

Full release unittest suite (Windows, bundled test runtime):

    python -m unittest discover -s tools/release/tests -p "test_*.py"
    Ran 55 tests in 86.4s
    OK (skipped=1)

The 6 new migration tests cover:

1. shipped-2.1.3-style legacy root (no `manifest`/`bundled_plugins` identity
   fields, legacy control script, no `Migrate.cmd`) migrated to the new package:
   `version.json`, `MANIFEST.sha256` covering the new control files and payload,
   `install.json` build/previous/bundled plugins, both plugin trees, unchanged data
   marker/notes/user plugin file, migration receipt and control backup; then a
   normal update and rollback with the newly deployed updater; a second migration
   run is a verified `already-migrated` no-op;
2. a recorded Studio backend under the root blocks the migration (nothing changes);
   a stale/unrelated pid is left untouched and reported as a warning;
3. a pending journal is refused with the `--resume` instruction;
4. process-kill interruption at four migration phases (`control-backed-up`,
   app-payload move, `control-written`, `install-written`); `--resume` and the
   installed `recover` restore the old verified control state, then a retried
   migration completes;
5. `--rollback-migration` restores the exact old control set/version/manifest,
   keeps data and plugins, writes the rollback receipt, and a re-migration works;
6. tampered payload, changed bundled runtime, downgrade, and "package == install
   root" are all refused before any write, leaving the root byte-identical.

## Real probe (released packages)

Probe: `tools/release/tests/probe_migration.py` (isolated root, released ZIPs read
only, no `%LOCALAPPDATA%` or `<data-dir>` writes).

    python tools/release/tests/probe_migration.py \
        --work-dir <migration-workdir>-probe-commit-e0067a7 \
        --package-2.1.3 <build-root>\2.1.3-release-20261201j\clapperboard-2.1.3-release-20261201j.zip \
        --package-2.1.6 <build-root>\2.1.6-release-20261201m\clapperboard-2.1.6-release-20261201m.zip

Result: **PASS, 41/41 checks**. Evidence:
`<migration-workdir>-probe-commit-e0067a7\migration-probe-evidence.json`
and the extracted/installed roots next to it.

Key values:

| Item | Value |
| --- | --- |
| 2.1.3 ZIP | 114,342,316 B, SHA-256 `093a60776fa7f8eb0c8ff095864bb2d67d9b00b48c694fdab79f377e2d73c7eb` |
| 2.1.6 ZIP | 114,353,992 B, SHA-256 `db33f49cc89cb5a9b83ebb60136e560ff5550bb1512ff5af6a3212290144592e` |
| Shipped 2.1.3 control script | `bin/clapperboard.py` SHA-256 `9a32874083af0e873e1254bbdd191d34dea90c125d66ad2c8ccaa5d26a383e6f` (the old updater named in RESULT-update-audit.md) |
| Shipped 2.1.6 control script | `bin/clapperboard.py` SHA-256 `918ffe3d2eefb787462238dbb6198cc63e81415b8532f10e69599bad4d98f307` (the journaled v2.1.6 updater) |
| Bundled runtimes | identical `runtime/manifest.json` `ae88dc8e…` for both releases (migration allowed) |
| Installed 2.1.3 root before | shipped legacy `install.json` (no `manifest` field), old control script, both bundled plugins installed by the shipped `Install.ps1` |
| Migration, while 2.1.3 Studio ran | rc 1: "the Studio backend (pid …, http://127.0.0.1:18656) is still running; stop it (close its Start.cmd window) and rerun the migration"; root unchanged |
| Migration | rc 0: 218 payload files, 7 control files, old 2.1.3 build retained as `previous`, new `MANIFEST.sha256` 2316 entries, receipt `clapperboard-migration/1` from `2.1.3-release-20261201j` to `2.1.6-release-20261201m`, backup `staging/migration-backup` (10 control files, 11 plugin files), journal cleaned |
| Migrated About | `GET /api/about` -> `{"name": "拍板", "version": "2.1.6", "author": "林宏達", "license": "GPL-3.0"}` |
| Migrated plugins | `GET /api/plugins` lists `blender.npr-scene 0.4.0` and `npr.illustration 1.2.0`, both enabled/GPL-3.0-only; registry lists both |
| Data | 2.1.3-era `data/probe-marker.json`, `data/projects/probe-project/scene.txt` and a user plugin file byte-identical after migration and after rollback-migration |
| New updater | `update.cmd` to synthetic build `2.1.6-release-20261201m-probe2` rc 0 (state and manifest refreshed, verify ok); `--rollback` rc 0 restores the 2.1.6 metadata byte-for-byte |
| Migration rollback | `Migrate.cmd <root> --rollback-migration` rc 0: `version.json`/`MANIFEST.sha256` return byte-for-byte to the shipped 2.1.3 files, old control script SHA-256 returns to `9a3287…`, old control `verify` rc 0, data/plugins kept, receipt written; re-migrating afterwards works |

Note: because the released 2.1.6 ZIP predates this commit, the probe runs the new
`Migrate.cmd` from a migration-tool directory that models the shipped layout (the
new launcher and control script plus a junction to the released 2.1.6 package's own
runtime), while the incoming package argument is the unmodified released 2.1.6
package. The first package that ships `Migrate.cmd` itself is the next build made
from commit `e0067a7` or later.

## Residual and non-claims

- The shipped 2.1.3/2.1.4/2.1.5/2.1.6 ZIPs are unchanged; the caveat is closed for
  users who run the new package's `Migrate.cmd`, not retroactively inside those ZIPs.
- A root already hopped by the old updater (inconsistent metadata) is refused, not
  repaired.
- Migration refuses a package whose bundled `runtime/manifest.json` differs from the
  installed one, and refuses package directories that are the install root or inside it.
- The control set, incoming app payload, `version.json`, `MANIFEST.sha256` and
  `install.json` are migrated. Root release documents, legal material, `BUILD.json`
  and the bundled runtime are not replaced by this hop (a runtime change requires a
  fresh install into a separate root, as the updater already documents).
- `--rollback-migration` restores only the control set and version metadata; the
  migrated app payload remains on disk (unlisted) and data/plugins are deliberately
  not reverted, matching the "data is never touched" contract.
- Crash recovery is proven for process kills on synthetic roots and in the released
  probe; hardware power-loss durability remains unproven as in RESULT-update-recovery-v4
  (directory flushes are best effort, no whole-journal checksum, locks only cover
  cooperating writers).
- The synthetic tests use a stub runtime and a plugin test double; the probe is the
  real-runtime/real-plugin check.
- No release was published, no formal `<data-dir>` or `%LOCALAPPDATA%` install was
  touched, and no release binary or published package was modified.

## Reproduction

    python -m unittest discover -s tools/release/tests -p "test_*.py"
    python tools/release/tests/probe_migration.py --work-dir <isolated-dir>         --package-2.1.3 <released 2.1.3 zip> --package-2.1.6 <released 2.1.6 zip>
