"""Preview text candidates locally and read original template receipts through LS4."""
import argparse
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sys
from uuid import UUID

from workflows import Workflow, validate_workflow


def operation_id(value: str) -> str:
    try:
        parsed = UUID(value)
        if parsed.version == 4 and str(parsed) == value.lower():
            return str(parsed)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("請輸入完整的保存操作 ID。")


def loopback_port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("連接埠須介於 1 至 65535。")
    return port


def lookup(port: int, original_id: str, base="/api/workflows") -> dict:
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("GET", f"{base}/{original_id}")
        with connection.getresponse() as response:
            if response.status != 200:
                raise HTTPException(f"LS4 receipt lookup returned {response.status}")
            return json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=loopback_port, metavar="PORT", default=18656)
    sub = parser.add_subparsers(dest="command", required=True)
    read = sub.add_parser("lookup", help="以原操作 ID 讀取收據")
    read.add_argument("operation_id", type=operation_id)
    materials = sub.add_parser("materials", help="讀取故事素材預檢摘要")
    materials.add_argument("operation_id", type=operation_id)
    materials.add_argument("--shot", type=int, metavar="NUMBER", help="另展開指定鏡頭")
    cut = sub.add_parser("cut", help="查看整集的影片候選與不足的鏡長")
    cut.add_argument("operation_id", type=operation_id)
    cut.add_argument("--shot", type=int, metavar="NUMBER", help="另展開指定鏡頭")
    cut_receipt = sub.add_parser("cut-receipt", help="依原操作 ID 讀取整集選片收據")
    cut_receipt.add_argument("operation_id", type=operation_id)
    review = sub.add_parser("review-receipt", help="依原操作 ID 讀取已發布的審片收據")
    review.add_argument("operation_id", type=operation_id)
    human_review = sub.add_parser("human-review", help="依原操作 ID 讀取人工驗收收據")
    human_review.add_argument("operation_id", type=operation_id)
    asset = sub.add_parser("asset", help="讀取指定素材收據")
    asset.add_argument("operation_id", type=operation_id)
    preview = sub.add_parser("preview", help="驗證本機草稿")
    preview.add_argument("path", type=Path)
    preview.add_argument("--source-id", type=operation_id, help="從已採用修訂建立下一版候選")
    preview.add_argument("--output", type=Path, help="另存可匯入工作室的 JSON")
    args = parser.parse_args()

    try:
        if args.command == "lookup":
            result = lookup(args.port, args.operation_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "SAVED" else 1
        if args.command == "asset":
            result = lookup(args.port, args.operation_id, "/api/story-assets")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "SAVED" else 1
        if args.command == "cut-receipt":
            result = lookup(args.port, args.operation_id, "/api/story-cuts")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "SAVED" else 1
        if args.command == "review-receipt":
            result = lookup(args.port, args.operation_id, "/api/story-reviews")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "ASSEMBLED_FOR_REVIEW" else 1
        if args.command == "human-review":
            result = lookup(args.port, args.operation_id, "/api/story-human-reviews")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] in {"APPROVED", "NEEDS_CHANGES"} else 1
        if args.command == "materials":
            result = lookup(args.port, args.operation_id, "/api/story-production")
            summary = {key: result[key] for key in (
                "status", "story_operation_id", "revision", "story_sha256", "shots_total", "shots_ready",
            )}
            summary["blocked_shots"] = [shot["number"] for shot in result["shots"]
                                        if shot["missing"] or shot["damaged"] or shot.get("stale")]
            if args.shot is not None:
                shot = next((shot for shot in result["shots"] if shot["number"] == args.shot), None)
                if shot is None:
                    parser.exit(2, "沒有這個鏡號。\n")
                summary["shot"] = shot
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        if args.command == "cut":
            data = lookup(args.port, args.operation_id + "/cut", "/api/story-production")
            summary = {key: data[key] for key in (
                "status", "story_operation_id", "frames", "shots_total", "shots_matching_spec", "candidate_limit_per_shot",
            )}
            if args.shot is not None:
                shot = next((shot for shot in data["shots"] if shot["shot"] == args.shot), None)
                if shot is None:
                    parser.exit(2, "沒有這個鏡號。\n")
                summary["shot"] = shot
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        with args.path.open("rb") as file:
            payload = file.read(900_001)
        if len(payload) > 900_000:
            parser.exit(2, "草稿檔案超過 900 KB。\n")
        workflow = Workflow.model_validate_json(payload)
        if workflow.story_draft is None:
            parser.exit(2, "檔案沒有文字草稿。\n")
        if args.source_id:
            receipt = lookup(args.port, args.source_id)
            source = (receipt.get("workflow") or {}).get("story_draft")
            if not source or source["story_id"] != workflow.story_draft.story_id:
                parser.exit(2, "來源操作須屬於同一部短劇。\n")
            workflow.story_draft.revision = source["revision"] + 1
            workflow.story_draft.source_operation_id = UUID(args.source_id)

        issues = validate_workflow(workflow)["errors"]
        if issues:
            parser.exit(2, "\n".join(issues) + "\n")
        output = workflow.model_dump_json(indent=2) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as file:
                file.write(output)
        else:
            print(output, end="")
        return 0
    except (HTTPException, ConnectionError, TimeoutError):
        parser.exit(2, "目前無法用本機工作室查回原收據。\n")
    except (OSError, ValueError):
        parser.exit(2, "無法讀取、驗證或另存草稿，請核對 JSON 格式與路徑。\n")


if __name__ == "__main__":
    sys.exit(main())
