from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from clapperboard import external_budget as budget, visual, work


def manifest(name, provider="deepseek", work_limit="7", day_limit="10"):
    return {"work_id": name, "schema": work.SPEC_SCHEMA, "external_providers": {
        provider: {"enabled": True, "allow_transfer": True, "work_limit": work_limit, "day_limit": day_limit}}}


class ExternalBudgetTests(unittest.TestCase):
    def test_reservation_is_idempotent_and_blocks_concurrent_and_next_day_spend(self):
        with TemporaryDirectory() as directory:
            spec = manifest("film-one")
            with patch.object(budget, "_day", return_value="2030-01-01"):
                key = budget.reserve(spec, "deepseek", 6, root=directory)
                self.assertEqual(budget.reserve(spec, "deepseek", 6, key=key, root=directory), key)
                with self.assertRaisesRegex(budget.BudgetError, "work budget"):
                    budget.reserve(spec, "deepseek", 2, root=directory)
            with patch.object(budget, "_day", return_value="2030-01-02"):
                other = manifest("film-two")
                with self.assertRaisesRegex(budget.BudgetError, "daily budget"):
                    budget.reserve(other, "deepseek", 5, root=directory)
                budget.settle(spec, "deepseek", key, "1.5", root=directory)
                budget.reserve(other, "deepseek", 7, root=directory)
                with self.assertRaisesRegex(budget.BudgetError, "different charge"):
                    budget.settle(spec, "deepseek", key, "0.5", root=directory)

    def test_lost_job_intent_does_not_reuse_a_previous_reservation(self):
        with TemporaryDirectory() as directory:
            spec = manifest("film", "comfy-cloud")
            key = budget.reserve(spec, "comfy-cloud", 6, key="same", root=directory, must_be_new=True)
            with self.assertRaisesRegex(budget.BudgetError, "already reserved"):
                budget.reserve(spec, "comfy-cloud", 6, key=key, root=directory, must_be_new=True)
            data = budget.reservation(spec, "comfy-cloud", key, root=directory)
            self.assertEqual(data["reserved"], "6")
            self.assertIsNone(data["actual"])
            with self.assertRaisesRegex(budget.BudgetError, "belong"):
                budget.reservation(manifest("other"), "comfy-cloud", key, root=directory)

    def test_pending_reservation_cannot_bypass_a_reduced_budget(self):
        with TemporaryDirectory() as directory:
            spec = manifest("film", "comfy-cloud")
            key = budget.reserve(spec, "comfy-cloud", 6, root=directory)
            reduced = manifest("film", "comfy-cloud", work_limit="5")
            with self.assertRaisesRegex(budget.BudgetError, "work budget"):
                budget.reserve(reduced, "comfy-cloud", 6, key=key, root=directory)

    def test_configure_and_status_do_not_expose_environment_credentials(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            path = work.manifest_path("film")
            path.parent.mkdir(parents=True)
            spec = manifest("film", "comfy-cloud")
            spec["director"] = {"mode": "local", "provider": "openai-compatible"}
            visual.save(path, spec)
            with patch.dict("os.environ", {"COMFY_CLOUD_API_KEY": "test-secret-never-serialize"}):
                budget.configure("film", "comfy-cloud", enabled=True, allow_transfer=True,
                                 work_limit="150", day_limit="20", max_job_credits="5")
                budget.set_visual_backend("film", "comfy-cloud")
                status = budget.status("film")
                self.assertTrue(status["comfy-cloud"]["available"])
                self.assertNotIn("test-secret", repr(status))
                self.assertNotIn("test-secret", path.read_text(encoding="utf-8"))
                self.assertEqual(work.manifest("film")["director"], spec["director"])

    def test_both_permissions_and_finite_budgets_are_required(self):
        with TemporaryDirectory() as directory:
            spec = manifest("film", "comfy-cloud")
            spec["external_providers"]["comfy-cloud"]["allow_transfer"] = False
            with self.assertRaisesRegex(budget.BudgetError, "permission"):
                budget.reserve(spec, "comfy-cloud", 1, root=directory)
            for bad in ("NaN", "Infinity", "-1", True, "x-test-secret"):
                with self.assertRaisesRegex(budget.BudgetError, "finite"):
                    budget.amount(bad)

    def test_a_stale_manifest_cannot_authorize_new_spend_after_revocation(self):
        with TemporaryDirectory() as directory, patch.object(work, "ROOT", Path(directory)):
            path = work.manifest_path("film")
            path.parent.mkdir(parents=True)
            spec = manifest("film")
            visual.save(path, spec)
            budget.configure("film", "deepseek", enabled=True, allow_transfer=False, work_limit=7, day_limit=10)
            with self.assertRaisesRegex(budget.BudgetError, "permission"):
                budget.reserve(spec, "deepseek", 1)
            self.assertFalse((Path(directory) / "runs/external-usage/ledger.json").exists())
