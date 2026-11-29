import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
SHOT = {
    "story": "雨停後，阿芃撿起一枚掉在月台上的車票。",
    "shot": "低機位跟拍車票，被風吹到她的鞋尖。",
    "variant": {"language": "繁體中文", "aspect_ratio": "9:16"},
}


class ShotMCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ls4-mcp-")
        self.addCleanup(directory.cleanup)
        self.params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-X", "utf8", "-B", str(ROOT / "server.py"),
                "--data-dir", directory.name,
            ],
            cwd=ROOT,
        )

    async def call(self, client, name, **args):
        result = await client.call_tool(name, args)
        self.assertFalse(result.is_error, result.content)
        return result.structured_content

    async def test_original_receipt_survives_restart_and_rejects_changed_payload(self):
        operation_id = str(uuid4())
        async with asyncio.timeout(20):
            async with Client(self.params, mode="legacy") as client:
                tools = await client.list_tools()
                self.assertEqual({tool.name for tool in tools.tools}, {
                    "prepare_shot", "get_operation", "get_job", "get_first_episode",
                    "get_episode_asset", "get_episode_dialogue_track", "get_episode_export",
                    "get_episode_human_review", "get_comfy_reference", "get_episode_composition", "get_workflow_image_evidence",
                    "get_vision_batch", "get_local_media_review", "preview_story_repair", "get_story_run",
                })
                run = await self.call(client, "get_story_run", operation_id=operation_id)
                self.assertEqual(run, {"operation_id": operation_id, "status": "UNKNOWN"})
                before = await self.call(client, "get_operation", operation_id=operation_id)
                self.assertEqual(before["status"], "UNKNOWN")
                first = await self.call(
                    client, "prepare_shot", operation_id=operation_id, snapshot=SHOT,
                )
                self.assertEqual(first["status"], "BLOCKED")
                self.assertEqual(first["operation_id"], operation_id)
                self.assertEqual(first["snapshot"], SHOT)
                self.assertEqual(first["reason_code"], "WORKFLOW_UNCONFIGURED")
                self.assertIsNone(first["workflow"])
                self.assertIsNone(first["provider_job_id"])
            async with Client(self.params, mode="legacy") as restarted:
                recovered = await self.call(
                    restarted, "get_operation", operation_id=operation_id,
                )
                self.assertEqual(recovered, first)
                repeated = await self.call(
                    restarted, "prepare_shot", operation_id=operation_id, snapshot=SHOT,
                )
                self.assertEqual(repeated, first)
                changed = {**SHOT, "shot": "改成固定機位。"}
                conflict = await self.call(
                    restarted, "prepare_shot", operation_id=operation_id, snapshot=changed,
                )
                self.assertEqual(conflict["status"], "CONFLICT")
                unchanged = await self.call(
                    restarted, "get_operation", operation_id=operation_id,
                )
                self.assertEqual(unchanged, first)

    async def test_two_servers_racing_same_id_keep_only_one_receipt(self):
        operation_id = str(uuid4())
        changed = {**SHOT, "shot": "另一版改用固定機位。"}
        async with asyncio.timeout(20):
            async with (
                Client(self.params, mode="legacy") as first,
                Client(self.params, mode="legacy") as second,
            ):
                left, right = await asyncio.gather(
                    self.call(first, "prepare_shot", operation_id=operation_id, snapshot=SHOT),
                    self.call(second, "prepare_shot", operation_id=operation_id, snapshot=changed),
                )
                self.assertCountEqual([left["status"], right["status"]], ["BLOCKED", "CONFLICT"])
                winning_receipt = left if left["status"] == "BLOCKED" else right
                recovered = await self.call(first, "get_operation", operation_id=operation_id)
                self.assertEqual(recovered, winning_receipt)


    async def test_invalid_arguments_neither_echo_input_nor_create_receipt(self):
        marker = "私密測試內容"
        cases = [
            {"snapshot": SHOT, "alternate_snapshot": {"shot": marker}},
            {"snapshot": {**SHOT, "variant": {"language": "繁體中文", "aspect_ratio": marker}}},
            {"snapshot": {**SHOT, "shot": "\u200b\ufeff"}},
        ]
        async with asyncio.timeout(20):
            async with Client(self.params, mode="legacy") as client:
                for args in cases:
                    with self.subTest(args=args):
                        operation_id = str(uuid4())
                        response = await client.call_tool("prepare_shot", {
                            **args,
                            "operation_id": operation_id,
                        })
                        self.assertTrue(response.is_error)
                        self.assertNotIn(marker, response.model_dump_json())
                        receipt = await self.call(client, "get_operation", operation_id=operation_id)
                        self.assertEqual(receipt["status"], "UNKNOWN")


    async def test_missing_or_extra_version_and_blank_shot_do_not_create_receipt(self):
        operation_id = str(uuid4())
        invalid_snapshots = [
            {"story": SHOT["story"], "shot": SHOT["shot"]},
            {**SHOT, "alternate_variants": [SHOT["variant"]]},
            {**SHOT, "shot": "　 "},
        ]
        async with asyncio.timeout(20):
            async with Client(self.params, mode="legacy") as client:
                for snapshot in invalid_snapshots:
                    with self.subTest(snapshot=snapshot):
                        result = await client.call_tool("prepare_shot", {
                            "operation_id": operation_id,
                            "snapshot": snapshot,
                        })
                        self.assertTrue(result.is_error)
                result = await self.call(client, "get_operation", operation_id=operation_id)
                self.assertEqual(result["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
