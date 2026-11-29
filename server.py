import argparse
import asyncio
import json
from pathlib import Path
import sqlite3

from mcp.server import Server
from mcp.server.stdio import stdio_server

from ls5_paths import story_data_root
from mcp_types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations
from pydantic import ValidationError

from comfy_reference import ImageCandidates
from comfy_submit import job_with_style_evidence
from episode_composes import EpisodeComposes
from episode_exports import EpisodeExports
from episode_human_review import EpisodeHumanReviews
from production.story_runs import StoryRuns
from gpu_guard import GPUResourceGuard
from image_node_evidence import ImageNodeEvidenceArgs, read_image_evidence
from job_queue import JobQueue
from local_media_review import stored_summary
from production_plan import read_first_episode
from production.story_repair import RepairQuery, repair
from receipts import DEFAULT_DATA_DIR, Receipts
from vision_batches import read_batch
from shot import OperationArgs, PrepareShotArgs


def tool_error(message: str) -> CallToolResult:
    return CallToolResult(
        isError=True, content=[TextContent(type="text", text=message)],
    )


def make_server(receipts: Receipts) -> Server:
    jobs = JobQueue(receipts.db_uri)
    assets = jobs.episode_assets
    audio = jobs.episode_audio
    exports = EpisodeExports(receipts)
    compositions = EpisodeComposes(receipts)
    candidates = ImageCandidates(GPUResourceGuard(receipts.db_uri))
    human_reviews = EpisodeHumanReviews(receipts)
    story_runs = StoryRuns(receipts.data_dir, jobs)
    tools = [
        Tool(
            name="prepare_shot",
            description="保存明選的一鏡故事與語言／畫幅版本。呼叫前保留本次 UUID v4。",
            inputSchema=PrepareShotArgs.model_json_schema(),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False,
                idempotentHint=True, openWorldHint=False,
            ),
        ),
        Tool(
            name="get_operation",
            description="以原 UUID v4 對帳。UNKNOWN 表示目前未查到收據。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_comfy_reference",
            description="依原 UUID v4 查詢首集 Comfy 參考圖候選收據及校驗值。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_vision_batch",
            description="依原 ID 讀取本機批量圖片驗收摘要及待複核狀態。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="preview_story_repair",
            description="用已驗審片與原兩階段收據定位單鏡問題並預覽可用替換。",
            inputSchema=RepairQuery.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_local_media_review",
            description="查詢已自動完成的本機媒體抽檢摘要。只回傳原 ID、影格、狀態與指紋。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_workflow_image_evidence",
            description="核對本機 Comfy 圖片的原收據和 PNG 雜湊。拼圖圖片須提供工作流程與圖片兩個原 ID。",
            inputSchema=ImageNodeEvidenceArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_episode_dialogue_track",
            description="以原操作 UUID v4 讀取首集試聽音軌、各鏡素材版本及缺件。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_episode_asset",
            description="以素材原操作 UUID v4 讀取首集素材的版本、來源與使用權。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_first_episode",
            description="讀取首集 V2.0 的 15 鏡、台詞與未綁定的素材需求。",
            inputSchema={"type": "object", "additionalProperties": False},
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_job",
            description="以原 UUID v4 讀取工作室的製作佇列快照與狀態。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_episode_export",
            description="以原 UUID v4 查詢首集 MP4 匯出，依本機原輸出對帳。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_episode_composition",
            description="查詢首集 Comfy 整片合成的原操作收據。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=False),
        ),
        Tool(
            name="get_story_run",
            description="依原 UUID v4 讀取洋子一鍵製片及其交付收據。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
        Tool(
            name="get_episode_human_review",
            description="以原 UUID v4 讀取首集人工審片收據及其 MP4 版本。",
            inputSchema=OperationArgs.model_json_schema(),
            annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        ),
    ]

    async def list_tools(_context, _params):
        return ListToolsResult(tools=tools)

    async def call_tool(_context, params):
        # Validate here so the MCP response never echoes rejected values or keys.
        try:
            if params.name == "prepare_shot":
                args = PrepareShotArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(
                    receipts.prepare, str(args.operation_id), args.snapshot.model_dump(exclude_none=True),
                )
            elif params.name == "get_first_episode":
                if params.arguments:
                    return tool_error("查詢首集製作計畫不需要參數。")
                try:
                    receipt = await asyncio.to_thread(read_first_episode)
                except (OSError, ValidationError):
                    return tool_error("無法讀取首集製作計畫。")
            elif params.name == "get_comfy_reference":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(candidates.get, str(args.operation_id))
            elif params.name == "get_episode_dialogue_track":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(audio.get, str(args.operation_id))
            elif params.name == "get_episode_asset":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(assets.get, str(args.operation_id))
            elif params.name == "get_vision_batch":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(read_batch, receipts.data_dir, args.operation_id)
            elif params.name == "preview_story_repair":
                args = RepairQuery.model_validate_json(json.dumps(params.arguments or {}))
                receipt = await asyncio.to_thread(
                    repair, receipts.data_dir, str(args.review_operation_id),
                    str(args.vision_operation_id) if args.vision_operation_id else None,
                )
            elif params.name == "get_local_media_review":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(stored_summary, receipts.data_dir, str(args.operation_id))
            elif params.name == "get_workflow_image_evidence":
                args = ImageNodeEvidenceArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(read_image_evidence, receipts.data_dir, args)
                if receipt["status"] != "VERIFIED":
                    receipt = {"status": receipt["status"]}
            elif params.name == "get_job":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(job_with_style_evidence, jobs, str(args.operation_id))
            elif params.name == "get_episode_export":
                args = OperationArgs.model_validate(params.arguments or {})
                try:
                    receipt = await asyncio.to_thread(exports.get, str(args.operation_id))
                except (OSError, ValueError):
                    return tool_error("暫時無法核對原匯出收據。")
            elif params.name == "get_episode_composition":
                args = OperationArgs.model_validate(params.arguments or {})
                try:
                    receipt = await asyncio.to_thread(compositions.get, str(args.operation_id))
                except (OSError, ValueError):
                    return tool_error("暫時無法核對原合成收據。")
            elif params.name == "get_story_run":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(story_runs.get, str(args.operation_id))
            elif params.name == "get_episode_human_review":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(human_reviews.get, str(args.operation_id))
            elif params.name == "get_operation":
                args = OperationArgs.model_validate(params.arguments or {})
                receipt = await asyncio.to_thread(receipts.get, str(args.operation_id))
            else:
                return tool_error("LS4 沒有這項工具。")
        except ValidationError:
            return tool_error("請核對原操作 UUID、工具欄位與明選的一鏡及版本。")
        except (sqlite3.Error, UnicodeError, json.JSONDecodeError):
            return tool_error("無法存取本機收據。請核對資料庫狀態，並以原操作 ID 對帳。")
        return CallToolResult(
            structuredContent=receipt,
            content=[TextContent(type="text", text=json.dumps(receipt, ensure_ascii=False))],
        )

    return Server(
        "ls4",
        instructions="以繁體中文協作。先由使用者選定一鏡和一個版本，再保存本機準備紀錄。"
        "如回覆遺失，用原 operation_id 呼叫 get_operation 對帳。",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


async def run(receipts: Receipts) -> None:
    server = make_server(receipts)
    async with stdio_server() as (incoming, outgoing):
        await server.run(incoming, outgoing, server.create_initialization_options())


def main() -> None:
    parser = argparse.ArgumentParser(description="LS4 本機工作收據 MCP")
    parser.add_argument(
        "--data-dir", type=Path, default=story_data_root(DEFAULT_DATA_DIR),
        help="啟動時指定資料目錄。測試使用隔離目錄。",
    )
    args = parser.parse_args()
    asyncio.run(run(Receipts.open(args.data_dir)))


if __name__ == "__main__":
    main()
