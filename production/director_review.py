"""Dispatch read-only external review for the one built-in synthetic episode."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from production.director_bridge import (
    DATA, ROOT, Asset, DirectorPlan, Record, Shot, Source, StyleProfile, Text, digest, immutable, json_bytes, publish_once,
)

from production.director_credentials import gemini_key

SYNTHETIC_SCRIPT = """1-01 修傘店 日 內
人物：修傘師
△修傘師在窗邊等待，門鈴響了，他望向空門口。
修傘師：我把傘留在這裡。
△他回身放好雨傘。
""".encode("utf-8")

ROLES = {
    "claude": "審查劇情意圖、人物走位、鏡頭目的及切鏡理由。",
    "gemini": "審查焦段、光線、剪輯約束、鏡頭欄位及素材引用。",
}


class Finding(Record):
    shot_id: str
    severity: Literal["note", "issue"]
    evidence: Text
    suggestion: Text


class Findings(Record):
    role: Literal["claude", "gemini"]
    plan_sha256: str
    findings: list[Finding]


def review_fixture():
    project = "3684636d-daaa-4aaa-8aaa-9632d084c06c"
    asset = Asset(asset_id="AS01", candidate_id="CA01", binding_version=1,
                  sha256=digest(b"Synthetic reference"))
    return DirectorPlan(
        project_id=project, episode_id=project, scene_id="S01", version=1,
        script=Source(path="05/script.md", sha256=digest(SYNTHETIC_SCRIPT)), screenplay_scene="1-01",
        conflict="修傘師想把最後一把傘還給熟客，但對方遲遲未到。",
        style=StyleProfile.model_validate_json((DATA / "taiwan-warm-realism.json").read_bytes()),
        assets=[asset],
        shots=[
            Shot(shot_id="SH01", beat="等待", purpose="建立空店與期待", blocking="修傘師站在窗邊",
                 framing="平視中景", lens_mm=35, move="locked", lighting="窗在店門右側；自然漫射",
                 kelvin=4400, duration_ms=4000, cut_reason="門鈴把注意力帶到門口",
                 entry="低頭看傘", exit="轉頭望門", dialogue=[], asset_ids=["AS01"]),
            Shot(shot_id="SH02", beat="落空", purpose="把注意力落在無人進門的反應", blocking="人物維持窗邊原站位",
                 framing="反應近景", lens_mm=50, move="locked", lighting="店門右側原窗",
                 kelvin=4400, duration_ms=3000, cut_reason="看回傘時切至桌邊",
                 entry="望門", exit="改望桌面", dialogue=[], asset_ids=["AS01"]),
            Shot(shot_id="SH03", beat="決定", purpose="讓修傘師的選擇落在手部動作", blocking="修傘師從窗邊移至同側桌前",
                 framing="手部特寫", lens_mm=85, move="locked", lighting="原窗光延伸至桌面",
                 kelvin=4400, duration_ms=3500, cut_reason="收好雨傘後留一拍結束",
                 entry="把傘放上桌", exit="鬆手留下雨傘",
                 dialogue=[{"speaker": "修傘師", "text": "我把傘留在這裡。"}], asset_ids=["AS01"]),
        ],
    )


def review_payload(plan, role):
    if json_bytes(plan) != json_bytes(review_fixture()):
        raise ValueError("external review accepts only the built-in synthetic plan")
    return {
        "role": role, "assignment": ROLES[role], "plan_sha256": digest(json_bytes(plan)),
        "scene_id": plan.scene_id, "script": plan.conflict, "style": plan.style.model_dump(mode="json"),
        "shots": [shot.model_dump(mode="json") for shot in plan.shots],
        "assets": [asset.model_dump(mode="json") for asset in plan.assets],
    }


def review_one(plan, store, role, adapter):
    payload = review_payload(plan, role)
    directory = store / payload["plan_sha256"] / role
    directory.mkdir(parents=True, exist_ok=True)
    complete, started = directory / "result.json", directory / "intent.json"
    def checked_result(raw, base):
        result = Findings.model_validate(raw)
        if (result.role != role or result.plan_sha256 != base["plan_sha256"]
                or any(finding.shot_id not in {shot.shot_id for shot in plan.shots} for finding in result.findings)):
            raise ValueError("wrong review revision, role or shot")
        return result

    def reconciled():
        base = json.loads(started.read_bytes())
        if base.get("role") != role or base.get("plan_sha256") != payload["plan_sha256"]:
            raise ValueError("review intent mismatch")
        if not complete.exists():
            return {**base, "status": "UNKNOWN"}
        cached = json.loads(complete.read_bytes())
        if cached.get("status") != "COMPLETE" or any(cached.get(k) != v for k, v in base.items()):
            raise ValueError("review receipt mismatch")
        checked_result(cached["review"], base)
        return cached

    if started.exists():
        return reconciled()
    if adapter is None:
        return {"role": role, "status": "UNAVAILABLE"}
    base = {"operation_id": str(uuid4()), "role": role, "plan_sha256": payload["plan_sha256"]}
    if not publish_once(started, json_bytes(base)):
        return reconciled()

    try:
        result = checked_result(adapter(payload), base)
        record = {**base, "status": "COMPLETE", "review": result.model_dump(mode="json"),
                  "adapter_version": getattr(adapter, "version", "test")}
    except subprocess.TimeoutExpired:
        return {**base, "status": "UNKNOWN", "reason": "timeout"}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {**base, "status": "UNKNOWN", "reason": "supplier result unavailable or invalid"}
    immutable(complete, json_bytes(record))
    return record


def review_synthetic(plan, store, adapters):
    if json_bytes(plan) != json_bytes(review_fixture()):
        raise ValueError("external review accepts only the built-in synthetic plan")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(review_one, plan, Path(store), role, adapters.get(role)) for role in ROLES]
        return [future.result() for future in futures]


def cli_adapter(role, executable, *, version, key=None, timeout=90):
    executable = Path(executable).resolve(strict=True)
    source = ROOT / ".agents/skills/ls5-director-advisor/references/reviews.md"
    rules = source.read_text(encoding="utf-8")
    schema = json.dumps(Findings.model_json_schema(), ensure_ascii=False)
    if role == "claude":
        detected = subprocess.check_output([str(executable), "--version"], encoding="utf-8", timeout=5)
        version = detected.split()[0]
    if role == "gemini":
        # Invoke the verified npm package's JS entry directly. A .cmd wrapper uses cmd.exe parsing.
        package = executable.parent.parent / "@google/gemini-cli"
        manifest = json.loads((package / "package.json").read_bytes())
        if manifest["name"] != "@google/gemini-cli" or manifest["version"] != version:
            raise ValueError("unverified Gemini CLI package")
        entry = package / manifest["bin"]["gemini"]

    def call(payload):
        prompt = rules + "\n" + schema + "\n" + json_bytes(payload).decode("utf-8")
        with TemporaryDirectory(prefix="ls5-synthetic-review-") as temp:
            if role == "claude":
                argv = [str(executable), "-p", "--output-format", "json", "--json-schema", schema,
                        "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                        "--setting-sources", "project", "--settings", '{"disableAllHooks":true}',
                        "--no-session-persistence", "--max-turns", "1"]
                env = {key: value for key, value in os.environ.items()
                       if key not in {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"}}
                env["DISABLE_TELEMETRY"] = "1"
                env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
                input_text = prompt
            else:
                argv = ["node", str(entry), "--output-format", "json", "--approval-mode", "default",
                        "--model", "gemini-3.1-flash-lite", "--skip-trust"]
                env = {name: value for name, value in os.environ.items()
                       if name in {"PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP"}}
                env["GEMINI_API_KEY"] = key
                env["GEMINI_CLI_HOME"] = temp
                env["GEMINI_CLI_NO_RELAUNCH"] = "1"
                settings_dir = Path(temp) / ".gemini"
                settings_dir.mkdir()
                (settings_dir / "settings.json").write_text(json.dumps({
                    "security": {"auth": {"selectedType": "gemini-api-key"}},
                    "tools": {"core": []}, "mcp": {"allowed": []}, "telemetry": {"enabled": False},
                }), encoding="utf-8")
                input_text = prompt
            result = subprocess.run(argv, cwd=temp, input=input_text, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, encoding="utf-8", env=env, timeout=timeout, check=True)
        data = json.loads(result.stdout)
        if role == "claude" and not data.get("is_error") and "structured_output" in data:
            return data["structured_output"]
        if role == "gemini" and not data.get("error"):
            return json.loads(data["response"])
        raise ValueError("external review did not return structured output")

    call.version = version
    return call


def run_configured(plan, store, *, claude=None, gemini=None):
    adapters = {}
    if claude is not None:
        adapters["claude"] = cli_adapter("claude", claude, version="2.1.330")
    if gemini is not None and (key := gemini_key()):
        adapters["gemini"] = cli_adapter("gemini", gemini, version="0.70.0", key=key)
    return review_synthetic(plan, store, adapters)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path)
    parser.add_argument("--claude", type=Path)
    parser.add_argument("--gemini", type=Path)
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    plan = review_fixture()
    if args.fixture:
        sys.stdout.buffer.write(json_bytes(plan))
        return
    if args.store is None:
        parser.error("--store is required for review")
    sys.stdout.buffer.write(json_bytes(run_configured(plan, args.store, claude=args.claude, gemini=args.gemini)))


if __name__ == "__main__":
    main()
