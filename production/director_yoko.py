"""Synchronize a locked LS5 shot list with the native Yoko planning table."""
from contextlib import asynccontextmanager
from html import escape
import json
from pathlib import Path
import re
from uuid import NAMESPACE_URL, uuid5

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2

from production.director_bridge import (
    DIRECTOR_KIND, DRAFT, REGISTRY, SHOT_KIND, DirectorPlan, digest, immutable,
)


def planning_row(scene, shot, ratio):
    if (shot.duration_ms > 60000 or len(shot.purpose) > 200 or shot.purpose.strip() != shot.purpose
            or not shot.purpose or len(shot.asset_ids) > 64 or len(set(shot.asset_ids)) != len(shot.asset_ids)):
        raise ValueError(f"{shot.shot_id} exceeds the native Yoko planning contract")
    return {
        "id": shot.shot_id, "sceneId": scene, "label": shot.purpose, "assetIds": shot.asset_ids,
        "prompt": "", "promptStatus": "planning", "promptFormat": "", "referencePolicy": "manual",
        "inferredAssetIds": [], "providerId": "", "modelId": "", "duration": shot.duration_ms / 1000,
        "ratio": ratio, "resolution": "720p", "videoPath": "", "referenceVideo": "", "trimStart": 0, "muted": False,
    }


async def sync_planning(bridge, scene, call):
    locked = bridge.confirmed_shots(scene)
    approved = bridge.confirmed(SHOT_KIND, scene=scene)
    source = {name: approved[name] for name in ("path", "sha256")}
    target = {"directory": str(bridge.root)}
    status = await call("yoko_project_status", {"target": target, "args": {}})
    if (Path(status["directory"]).resolve() != bridge.root.resolve()
            or status["projectId"] != str(locked.project_id)):
        raise ValueError("native Yoko target differs from the locked episode")

    async def read():
        data = await call("yoko_operation", {
            "target": target, "args": {"operation": "production.read", "parameters": {}},
        })
        return data["result"]["plan"]

    current = await read()
    fmt = current["format"]
    if fmt["width"] * 9 == fmt["height"] * 16:
        ratio = "16:9"
    elif fmt["width"] * 16 == fmt["height"] * 9:
        ratio = "9:16"
    else:
        raise ValueError("native planning aspect ratio requires review")
    rows = [planning_row(scene, shot, ratio) for shot in locked.shots]

    def matches(plan):
        keys = ("id", "sceneId", "label", "assetIds", "duration", "ratio", "referencePolicy")
        return plan.get("source") == source and len(plan["shots"]) == len(rows) and all(
            all(native.get(key) == row[key] for key in keys) for native, row in zip(plan["shots"], rows)
        )

    def verify_approval():
        refreshed = bridge.confirmed(SHOT_KIND, scene=scene)
        if any(refreshed.get(key) != source[key] for key in source) or bridge.confirmed_shots(scene) != locked:
            raise ValueError("locked shot plan changed during Yoko synchronization")

    if not matches(current):
        protected_fields = ("shots", "source", "editClips", "editTracks", "subtitles", "revisionNote")
        if any(current.get(name) for name in protected_fields):
            raise ValueError("existing Yoko production plan requires an explicit merge")
        verify_approval()
        await call("yoko_prepare_shots", {"target": target, "args": {
            "revision": current["revision"], "promptSchemaVersion": current["promptSchemaVersion"],
            "format": fmt, "source": source, "shots": rows,
        }})
        current = await read()
        if not matches(current) or any(row["promptStatus"] != "planning" for row in current["shots"]):
            raise ValueError("Yoko planning write has not been verified")
    verify_approval()
    return {
        "status": "SYNCED", "project_id": str(locked.project_id), "scene_id": scene,
        "revision": current["revision"], "source": source, "shot_ids": [row["id"] for row in rows],
    }


async def present_reviews(bridge, scene, native_path, reviews, call):
    from production.director_review import review_fixture

    if len(reviews) != 2 or {review.get("role") for review in reviews} != {"claude", "gemini"}:
        raise ValueError("both review receipts are required")
    if any(review.get("status") != "COMPLETE" for review in reviews):
        raise ValueError("both reviews must complete before publication")
    version = re.fullmatch(r"director-plan-v([0-9]{3})[.]md", Path(native_path).name)
    if version is None:
        raise ValueError("invalid native director plan version")
    sidecar = bridge.sidecar(scene, int(version[1]), "director_plan.json")
    raw = bridge.read(sidecar)
    plan = DirectorPlan.model_validate_json(raw)
    plan_sha = digest(raw)
    if (plan != review_fixture() or plan.scene_id != scene or bridge.native_path(plan) != native_path
            or any(review.get("plan_sha256") != plan_sha for review in reviews)):
        raise ValueError("review presentation requires the reviewed synthetic plan")
    bridge.check_sources(plan)
    planned = bridge.native_content(plan)

    def verify_draft():
        registry = json.loads(bridge.read(REGISTRY))
        entry = registry.get("current", {}).get(f"{DIRECTOR_KIND}::{scene}::", {})
        record = next((item for item in registry.get("artifacts", ()) if item["path"] == native_path), None)
        if (entry.get("status") != DRAFT or entry.get("draft") != native_path or record is None
                or (record["kind"], record["scope"], record["status"]) != (DIRECTOR_KIND, scene, DRAFT)):
            raise ValueError("director review is no longer for the current native draft")
        if bridge.read(native_path, record["sha256"]).decode("utf-8") != planned:
            raise ValueError("native director draft content changed")

    verify_draft()
    def plain(text):
        return escape(" ".join(text.split())).translate({ord(char): f"&#{ord(char)};" for char in "`[]!#"})

    lines = [planned, "## 雙端審查供作者複核", "導演方案的採用仍走原生確認。"]
    for review in sorted(reviews, key=lambda item: item["role"]):
        lines.append(f"### {review['role']}｜原操作 {plain(review['operation_id'])}")
        for finding in review["review"]["findings"]:
            lines.append(f"- {plain(finding['shot_id'])} · {plain(finding['evidence'])} 建議：{plain(finding['suggestion'])}")
    raw_report = ("\n\n".join(lines).strip() + "\n").encode("utf-8")
    sha = digest(raw_report)
    operation = str(uuid5(NAMESPACE_URL, f"ls5-review-document:{plan.project_id}:{plan.episode_id}:{sha}"))
    path = bridge.sidecar(scene, plan.version, f"reviews-{sha[:16]}.md")
    output = {"status": "SAVED", "operation_id": operation, "path": path, "file_sha256": sha, "plan_sha256": plan_sha}
    target = {"directory": str(bridge.root)}
    status = await call("yoko_project_status", {"target": target, "args": {}})
    if (status["projectId"] != str(plan.project_id) or status["settings"]["stage"] != "09"
            or status["mode"] not in {"guided", "quick"}):
        raise ValueError("review presentation requires the same native guided stage 09")
    verify_draft()
    immutable(bridge.local(path), raw_report)
    app = await call("getAppState", {})
    for connection in app["connections"]:
        directory = connection["state"].get("directory")
        if not directory or Path(directory).resolve() != bridge.root.resolve():
            continue
        target["connectionId"] = connection["id"]
        try:
            await call("openDocument", {"target": target, "args": {"path": path}})
            shown = await call("getDocument", {"target": target, "args": {}})
        except (ValueError, TimeoutError):
            return output
        if shown.get("selection", {}).get("filePath") == path and shown.get("text", "").encode("utf-8") == raw_report:
            return {**output, "status": "DISPLAYED"}
        break
    return output


@asynccontextmanager
async def native_connection(bridge, runtime_file):
    runtime = json.loads(runtime_file.read_bytes())
    match = re.fullmatch(r"mcpRuntime([0-9]{1,5})[.]json", runtime_file.name)
    if (match is None or not 1 <= int(match[1]) <= 65535
            or runtime["url"] != f"http://127.0.0.1:{match[1]}/mcp"):
        raise ValueError("expected the native Yoko loopback MCP runtime file")
    async with httpx2.AsyncClient(
        headers={"Authorization": "Bearer " + runtime["token"]},
        trust_env=False, follow_redirects=False, timeout=15,
    ) as http:
        async with streamable_http_client(runtime["url"], http_client=http) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()

                async def call(name, args):
                    response = await session.call_tool(name, args, read_timeout_seconds=15)
                    if response.is_error:
                        message = next((part.text for part in response.content if part.type == "text"), name)
                        raise ValueError(f"Yoko {name}: {message}")
                    if response.structured_content is not None:
                        return response.structured_content
                    return json.loads(next(part.text for part in response.content if part.type == "text"))

                app = await call("getAppState", {})
                root = Path(app["workspaceRoot"]).resolve()
                if not bridge.root.resolve().is_relative_to(root):
                    raise ValueError("episode is outside the selected Yoko workspace root")
                yield call


async def sync_native(bridge, scene, runtime_file):
    async with native_connection(bridge, runtime_file) as call:
        return await sync_planning(bridge, scene, call)


async def present_native_reviews(bridge, scene, native_path, reviews, runtime_file):
    async with native_connection(bridge, runtime_file) as call:
        return await present_reviews(bridge, scene, native_path, reviews, call)
