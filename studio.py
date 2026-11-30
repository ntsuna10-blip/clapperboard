import argparse
from base64 import b64encode
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
from shutil import copyfileobj
import sqlite3
from tempfile import TemporaryFile
import threading
from typing import Annotated
from urllib.parse import parse_qs
import wave
import webbrowser

from PIL import Image
from pydantic import Field, ValidationError

from comfy_artifact import run_video_verification
from comfy_plan import preview as preview_video_queue
from comfy_reconcile import run_reconciliation
from canvas_handoff import BOARD_PATH, make_board
from storyboard_handoff import STORYBOARD_PATH, StoryboardSelection, make_candidate_bundle
from comfy_image_dispatch import ImageNodeDispatch, run_image_reconciliation
from comfy_reference import REFERENCE_PATH, CandidateAdoption, ImageCandidates
from comfy_submit import BrowserDispatch, job_with_style_evidence, submit_registered
from content_index import digest_json
from episode_assets import ASSETS_PATH, AssetUpload
from episode_animatic import EpisodeAnimatic, PLAYER_PATH, STATUS_PATH
from episode_audio import AUDIO_PATH, TrackConflict, TrackRequest
from episode_batch import BATCH_PATH, inventory as episode_batch_inventory
from episode_composes import COMPOSE_PATH, ComposeRequest, EpisodeComposes, run_composition_worker
from episode_dag import run_episode_planning
from episode_delivery_manifest import DELIVERY_MANIFEST, delivery_manifest
from episode_exports import EXPORT_PATH, EpisodeExports, ExportRequest
from episode_human_review import HUMAN_REVIEW_PATH, EpisodeHumanReviews, HumanReviewRequest
from episode_library import LIBRARY_DIR, LIBRARY_PATH, catalog, read_image
from episode_review import (
    ARCHIVE_NAME, MP4_NAME, PHONE_NAME, REVIEW_MEDIA, REVIEW_STATUS, current_episode_review, phone_variant,
)
from gpu_guard import GPUResourceGuard
import i18n
from job_queue import JobAction, JobAdmission, JobChoices, JobMove, JobQueue, JobRetry
from local_vlc import VLC_REVIEW_PATH, find_vlc, open_vlc
from ls5_paths import DATA_ROOT_HEADER, RUNTIME_PATH, data_root_fingerprint, story_data_root, studio_port
from media_runtime import MAX_VIDEO_BYTES, read_verified_video
from onboarding import (
    Onboarding, OnboardingConfirm, OnboardingProgress, STATIC as ONBOARDING_STATIC,
    CONFIRM_PATH as ONBOARDING_CONFIRM_PATH, PROGRESS_PATH as ONBOARDING_PROGRESS_PATH,
    RECOMMENDATION_PATH as ONBOARDING_RECOMMENDATION_PATH, STATE_PATH as ONBOARDING_STATE_PATH,
)
from production_plan import read_first_episode
from production.story_repair import RepairQuery, repair
from production.story_finish import FINISH_PATH, FinishRequest, StoryFinishes
from production.daily_production import PATH as DAILY_PATH, DailyProduction
from production.story_runs import RUN_PATH, StoryRuns
from production.yoko_mailbox import ProductionMailbox, YokoMailbox
from prompt_formats import (
    PROMPT_FORMAT_PATH, PromptAdoption, PromptPreview, StoryH3PromptPreview, format_catalog, preview_prompt,
    preview_story_h3,
)
from provider_settings import (
    GeminiBillingConfirmationRequired, KeyStorageError, ProviderSettings, ProviderUpdate, SettingsConflict,
)
from receipts import DEFAULT_DATA_DIR, Receipts
from recent_shots import parse_limit, read_recent
from reference_image import MAX_BASE64, ReferenceImage
from shot import OperationArgs, PrepareShotArgs
from shot_assist import ASSIST_PATH, SettingsInput, WritingAssistance, WritingInput, WritingQuote, suggest_settings
from styles import StyleProfile, compile_style, freeze_workflow_style, get_catalog
from vision_batches import VISION_PATH, VisionBatch, VisionBatches, read_batch
from workflows import SaveWorkflow, Workflow, Workflows, get_workflow_catalog, validate_workflow
from story_production import STORY_ASSETS_PATH, STORY_PRODUCTION_PATH, StoryAssetUpload, StoryCandidateAdoption
from production.preflight import Preflight
from production.release_info import ReleaseInfoError, about_payload
from production.control_center import (
    build_overview as cc_build_overview,
    read_service_log_by_id as cc_read_service_log_by_id,
    service_registry as cc_service_registry,
)
from production.auto_producer import (
    ARTIFACT_ACTIONS as AUTO_ARTIFACT_ACTIONS,
    ArtifactConflict as AutoArtifactConflict,
    AutoStageError,
    artifact_action as auto_artifact_action,
    cancel_job as auto_cancel_job,
    create_job as auto_create_job,
    get_job as auto_get_job,
    import_queue_work as auto_import_queue,
    lease_live as auto_lease_live,
    list_artifacts as auto_list_artifacts,
    list_jobs as auto_list_jobs,
    pause_job as auto_pause_job,
    resume_job as auto_resume_job,
    retry_job as auto_retry_job,
    run_job as auto_run_job,
)
from production.skill_rules import load_contracts as auto_load_contracts
from production.provider_hub import build_hub_overview as v2_hub_overview
from production.gemini_media_adapters import GeminiMediaConfigStore, GeminiPreproductionConfig
from production.youtube_publisher import (
    get_config as yt_get_config,
    list_publish_jobs as yt_list_jobs,
    save_config as yt_save_config,
    set_enabled as yt_set_enabled,
)
from production.issue_knowledge_base import (
    list_kb_summary as kb_list_summary,
    run_production_preflight as kb_run_preflight,
)
from production.adaptive_router import (
    evaluate_and_route as ar_evaluate_and_route,
    get_daily_quota_summary as ar_get_daily_quota_summary,
    get_router_dashboard_summary as ar_get_dashboard_summary,
    list_loras as ar_list_loras,
    record_experience as ar_record_experience,
    register_lora as ar_register_lora,
    set_platform_quota as ar_set_platform_quota,
)
from production import (
    capability_catalog, plugin_effects, plugin_recommend, plugin_registry, resource_library,
)
from production.adaptive_deploy import (
    ACTION_PATH as ADAPTIVE_DEPLOY_ACTION_PATH,
    CATALOG_PATH as ADAPTIVE_DEPLOY_CATALOG_PATH,
    RECOMMEND_PATH as ADAPTIVE_DEPLOY_RECOMMEND_PATH,
    STATE_PATH as ADAPTIVE_DEPLOY_STATE_PATH,
    DeploymentError,
    action_payload as adaptive_deploy_action,
    catalog_payload as adaptive_deploy_catalog,
    recommend_payload as adaptive_deploy_recommend,
    state_payload as adaptive_deploy_state,
)
from production.managed_scheduler import (
    get_managed_status as ms_get_status,
    get_schedule_config as ms_get_config,
    list_channel_strategies as ms_list_channels,
    run_pre_hibernate as ms_pre_hibernate,
    run_wake_resume as ms_wake_resume,
    save_schedule_config as ms_save_config,
    upsert_channel_strategy as ms_upsert_channel,
)
from production.story_queue import read_held_status, read_queue_status
from story_cut import STORY_CUT_PATH, CutReceipts, SaveCut, inventory as story_cut_inventory
from story_review import PHONE_NAME as STORY_PHONE_NAME, VIDEO_NAME as STORY_VIDEO_NAME
from story_review import STORY_REVIEW_PATH, read_file as read_story_review_file, read_receipt as read_story_review
from story_review import read_story_phone, story_video_file
from story_review_stream import VerifiedStoryStreams
from story_human_review import STORY_HUMAN_REVIEW_PATH, SaveStoryHumanReview, StoryHumanReviews

HOST = "127.0.0.1"
MAX_REQUEST = MAX_BASE64 + 300_000
WEB = Path(__file__).resolve().parent / "web"
STATIC = {
    **ONBOARDING_STATIC,
    "/": ("index.html", "text/html; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    "/studio.js": ("studio.js", "text/javascript; charset=utf-8"),
    "/assist.js": ("assist.js", "text/javascript; charset=utf-8"),
    "/prompt-format.js": ("prompt-format.js", "text/javascript; charset=utf-8"),
    "/styles.js": ("styles.js", "text/javascript; charset=utf-8"),
    "/services.js": ("services.js", "text/javascript; charset=utf-8"),
    "/workflow.js": ("workflow.js", "text/javascript; charset=utf-8"),
    "/episode.js": ("episode.js", "text/javascript; charset=utf-8"),
    "/vlc.js": ("vlc.js", "text/javascript; charset=utf-8"),
    "/episode-assets.js": ("episode-assets.js", "text/javascript; charset=utf-8"),
    "/episode-audio.js": ("episode-audio.js", "text/javascript; charset=utf-8"),
    "/desktop.css": ("desktop.css", "text/css; charset=utf-8"),
    "/desktop.js": ("desktop.js", "text/javascript; charset=utf-8"),
    "/home.css": ("home.css", "text/css; charset=utf-8"),
    "/home.js": ("home.js", "text/javascript; charset=utf-8"),
    "/about.js": ("about.js", "text/javascript; charset=utf-8"),
    "/queue-status.js": ("queue-status.js", "text/javascript; charset=utf-8"),
    "/preflight.js": ("preflight.js", "text/javascript; charset=utf-8"),
    "/control-center.js": ("control-center.js", "text/javascript; charset=utf-8"),
    "/plugins.js": ("plugins.js", "text/javascript; charset=utf-8"),
    "/auto-production.js": ("auto-production.js", "text/javascript; charset=utf-8"),
    "/provider-hub.js": ("provider-hub.js", "text/javascript; charset=utf-8"),
    "/capabilities.json": ("capabilities.json", "application/json; charset=utf-8"),
    "/encyclopedia.js": ("encyclopedia.js", "text/javascript; charset=utf-8"),
    **{f"/locales/{locale}.json": (f"locales/{locale}.json", "application/json; charset=utf-8")
       for locale in i18n.SUPPORTED},
    "/locales/index.js": ("locales/index.js", "text/javascript; charset=utf-8"),
    "/locales/dom.js": ("locales/dom.js", "text/javascript; charset=utf-8"),
    "/locales/ui.js": ("locales/ui.js", "text/javascript; charset=utf-8"),
}
EPISODE_AUDIO = re.compile(AUDIO_PATH + r"/([0-9a-fA-F-]{36})(/media)?")
EPISODE_EXPORT = re.compile(EXPORT_PATH + r"/([0-9a-fA-F-]{36})")
EPISODE_COMPOSE = re.compile(COMPOSE_PATH + r"/([0-9a-fA-F-]{36})(?:/(ep01-[a-zA-Z0-9.-]+))?")
EPISODE_HUMAN_REVIEW = re.compile(HUMAN_REVIEW_PATH + r"/([0-9a-fA-F-]{36})")
EPISODE_LIBRARY_ITEM = re.compile(LIBRARY_PATH + r"/([0-9a-f]{64})")
EPISODE_ASSET = re.compile(ASSETS_PATH + r"/([0-9a-fA-F-]{36})(/media)?")
WRITING_DRAFT = re.compile(ASSIST_PATH + r"/([0-9a-fA-F-]{36})")
COMFY_REFERENCE = re.compile(REFERENCE_PATH + r"/([0-9a-fA-F-]{36})(/media)?")
VISION_BATCH = re.compile(VISION_PATH + r"/([0-9a-fA-F-]{36})")
STORY_RUN = re.compile(RUN_PATH + r"/([0-9a-fA-F-]{36})")
STORY_FINISH = re.compile(FINISH_PATH + r"/([0-9a-fA-F-]{36})")
QUEUE_STATUS_PATH = "/api/story-queue/status"
HELD_STATUS_PATH = "/api/story-queue/held"
PREFLIGHT_PATH = "/api/story-queue/preflight"
PLUGINS_PATH = "/api/plugins"
PLUGINS_ACTION_PATH = "/api/plugins/action"
PLUGINS_RUN_PATH = "/api/plugins/run"
PLUGINS_DEPLOY_PATH = "/api/plugins/deploy"
PLUGINS_UPLOAD_PATH = "/api/plugins/upload"
PLUGINS_INDEX_PATH = "/api/plugins/index"
RESOURCES_PATH = "/api/resources"
PLUGINS_RESOLVE_PATH = "/api/plugins/resolve"
PLUGINS_RECOMMEND_PATH = "/api/plugins/recommend"
CONTROL_CENTER_OVERVIEW_PATH = "/api/control-center/overview"
CONTROL_CENTER_SERVICES_PATH = "/api/control-center/services"
CONTROL_CENTER_LOGS_PATH = "/api/control-center/logs"
UI_SETTINGS_PATH = "/api/ui-settings"
AUTO_PROD_JOBS_PATH = "/api/auto-production/jobs"
AUTO_PROD_CONTRACTS_PATH = "/api/auto-production/contracts"
AUTO_PROD_ACTION = re.compile(
    r"/api/auto-production/jobs/([0-9a-fA-F-]{36})/(pause|request-pause|resume|retry|run|cancel)")
AUTO_PROD_MEDIA = re.compile(r"/api/auto-production/jobs/([0-9a-fA-F-]{36})/media")
AUTO_PROD_ARTIFACTS = re.compile(r"/api/auto-production/jobs/([0-9a-fA-F-]{36})/artifacts")
PROVIDER_HUB_PATH = "/api/providers/hub"
GEMINI_ADAPTERS_CONFIG_PATH = "/api/preproduction/gemini-adapters"
YT_PUB_CONFIG_PATH = "/api/youtube-publisher/config"
YT_PUB_JOBS_PATH = "/api/youtube-publisher/jobs"
YT_PUB_PAUSE_PATH = "/api/youtube-publisher/pause"
YT_PUB_RESUME_PATH = "/api/youtube-publisher/resume"
AUTO_PROD_ISSUES_PATH = "/api/auto-production/issues"
AUTO_PROD_PREFLIGHT_PATH = "/api/auto-production/preflight"
MANAGED_SCHED_CONFIG_PATH = "/api/managed-schedule/config"
MANAGED_SCHED_STATUS_PATH = "/api/managed-schedule/status"
MANAGED_SCHED_CHANNELS_PATH = "/api/managed-schedule/channels"
MANAGED_SCHED_ACTION_PATH = "/api/managed-schedule/action"
ADAPTIVE_SUMMARY_PATH = "/api/adaptive-router/summary"
ADAPTIVE_QUOTAS_PATH = "/api/adaptive-router/quotas"
ADAPTIVE_ROUTE_PATH = "/api/adaptive-router/route"
ADAPTIVE_LORAS_PATH = "/api/adaptive-router/loras"
ADAPTIVE_EXP_PATH = "/api/adaptive-router/experience"
JOB = re.compile(r"/api/jobs/([0-9a-fA-F-]{36})")
JOB_PROGRESS = re.compile(JOB.pattern + "/progress")
JOB_MUTATION = re.compile(JOB.pattern + "/(move|retry)")
JOB_ARTIFACT = re.compile(JOB.pattern + r"/artifact/([0-9a-fA-F-]{36})")
JOB_LOCAL_ARTIFACT = re.compile(JOB.pattern + r"/local-plan/([0-9a-fA-F-]{36})")
JOB_REFERENCE = re.compile(JOB.pattern + r"/references/([CLPS][0-9]{2})")
JOB_DIALOGUE = re.compile(JOB.pattern + r"/dialogue")
JOB_VERIFY = re.compile(JOB_ARTIFACT.pattern + "/verify")
JOB_DISPATCH = re.compile(JOB.pattern + r"/nodes/([0-9a-fA-F-]{36})/dispatch")
DISPATCH_MESSAGES = {
    "APPROVAL_NOT_REGISTERED": "此流程節點尚未登記核准工作流。",
    "QUIET_HOURS": "夜間暫停本機生成，請於日間送出。",
    "GPU_BUSY": "本機已有一項 GPU 任務，請先查詢原任務。",
    "VRAM_LIMIT": "目前可用顯示記憶體低於此工作流所需。",
    "DISPATCH_STATE_CHANGED": "流程狀態已更新，請重新讀取。",
    "UPSTREAM_ARTIFACT_MISMATCH": "已核准的分鏡與流程上游產物不同。",
    "UPSTREAM_ARTIFACT_UNAVAILABLE": "找不到已核對的上游分鏡。請先在流程中核對分鏡節點。",
    "CAMERA_UNAVAILABLE": "找不到已核對的上游鏡頭指引。請先在流程中核對鏡頭節點。",
    "CAMERA_BINDING_MISMATCH": "上游鏡頭指引與核准的影片資料不符。",
    "IMAGE_INPUT_UNAVAILABLE": "找不到可核對的已選 Comfy 圖片。",
    "IMAGE_BINDING_MISMATCH": "上游 Comfy 圖片、鏡號或核准首圖不符。",
    "IMAGE_APPROVAL_UNAVAILABLE": "無法核對影像節點的核准工作流。",
    "IMAGE_PREFLIGHT_BLOCKED": "圖片生成前檢查未通過，請核對原工作流、上游分鏡與本機 ComfyUI。",
    "COMPOSITION_ALREADY_BOUND": "此流程已指定沿用整片，影片節點不重新生成。",
    "STYLE_POSITIVE_PATH_UNSUPPORTED": "配方的文字須直接接到支援的正向條件輸入。",
    "START_IMAGE_BINDING_MISMATCH": "圖生影片需要核准的首圖與正確接線。",
    "START_IMAGE_UNAVAILABLE": "無法核對 ComfyUI 的首圖，請重新核對已保存的檔案。",
    "START_IMAGE_LOCK_UNAVAILABLE": "首圖尚未鎖定，請核對 ComfyUI 使用的是本次受控輸入目錄。",
    "STORY_H3_INPUT_STALE": "故事或核准素材已換版，請重新預檢及選用。",
    "STORY_H3_INPUT_UNAVAILABLE": "找不到與原收據相符的 H3 參考圖。",
    "STORY_H3_STAGING_UNAVAILABLE": "無法準備 H3 工作流或鎖定參考圖，請核對本機 ComfyUI 與上游分鏡。",
    "STORY_H3_STAGING_UNSAFE": "H3 輸入目錄無法核對，已暫停送出。",
    "STORY_H3_GRAPH_MISMATCH": "H3 工作流與已核准的模型、提示詞或參考圖不一致。",
    "STORY_H3_SPEC_MISMATCH": "H3 影片規格與所選鏡頭不符。",
    "NODE_NOT_READY_OR_ALREADY_DISPATCHED": "請先確認上游產物及原節點狀態。",
}
VERIFY_MESSAGES = {
    "QUIET_HOURS": "夜間暫停影片驗證，原任務已保留。",
    "DISK_SPACE_LIMIT": "可用磁碟空間不足，請清出空間後驗證同一任務。",
    "VERIFICATION_BUSY": "工作室正在驗片，請稍候再讀取原任務。",
    "EXECUTION_IDENTITY_REQUIRED": "此任務需要本機執行套件，請由操作員使用原任務驗證。",
    "ORIGINAL_PROVIDER_BINDING_MISSING": "查無相符的原任務。",
    "VERIFIED_ARTIFACT_CHANGED": "無法取得與原收據相符的影片，請核對原產物。",
    "ORIGINAL_PROVIDER_RESULT_CHANGED": "Comfy 原任務結果與收據不符，未復原影片。",
    "OUTPUT_FOLDER_UNSAFE": "工作室無法安全寫入影片資料夾，原檔已保留。",
}
OPERATION = re.compile(r"/api/operations/([0-9a-fA-F-]{36})(/reference|/similar)?")


class SaveArgs(PrepareShotArgs):
    reference_image: Annotated[str, Field(strict=True, max_length=MAX_BASE64)] | None = None
    prompt_adoption: PromptAdoption | None = None


class StudioServer(ThreadingHTTPServer):
    # Parallel asset loads overflow the default listen backlog of 5 (D2).
    request_queue_size = 128
    daemon_threads = True

    def __init__(self, port: int, receipts: Receipts, *, library_dir: Path = LIBRARY_DIR,
                 api_only: bool = False, vision_refinement_cpu: bool = False):
        self.api_only = api_only
        self._auto_prod_lock = threading.Lock()
        self._auto_prod_active: set[str] = set()
        self.data_root_sha256 = data_root_fingerprint(receipts.data_dir)
        self.provider_settings = ProviderSettings(receipts.db_uri)
        self.language = self.provider_settings.get_language()
        self.writing_assistance = WritingAssistance(self.provider_settings)
        self.workflows = Workflows(receipts.db_uri)
        self.jobs = JobQueue(receipts.db_uri)
        self.story_production = self.jobs.story_production
        self.story_cuts = CutReceipts(self.jobs)
        self.story_human_reviews = StoryHumanReviews(receipts)
        self.gpu_guard = GPUResourceGuard(receipts.db_uri)
        self.episode_assets = self.jobs.episode_assets
        self.comfy_references = ImageCandidates(self.gpu_guard)
        self.image_dispatch = ImageNodeDispatch(self.jobs, self.comfy_references)
        self.vision_batches = VisionBatches(receipts.data_dir)
        self.story_finishes = StoryFinishes(receipts.data_dir, self.jobs, self.story_cuts, self.vision_batches,
                                           refinement_cpu=vision_refinement_cpu)
        self.story_runs = StoryRuns(receipts.data_dir, self.jobs, self.story_finishes, self.comfy_references)
        # Item 20 daily monitor: reads original receipts and keeps its own state; it has no dispatch path.
        self.daily_production = DailyProduction(self.jobs, self.gpu_guard)
        self.story_queue_worker = None
        self.preflight = Preflight(())
        self.episode_audio = self.jobs.episode_audio
        self.animatics = (
            EpisodeAnimatic(receipts.data_dir, reaction=True),
            EpisodeAnimatic(receipts.data_dir, retimed=True),
            EpisodeAnimatic(receipts.data_dir, lip_sync=True),
            EpisodeAnimatic(receipts.data_dir, scored=True),
            EpisodeAnimatic(receipts.data_dir, expanded=True),
            EpisodeAnimatic(receipts.data_dir, motion=True),
            EpisodeAnimatic(receipts.data_dir),
        )
        self.episode_exports = EpisodeExports(receipts)
        self.episode_composes = EpisodeComposes(receipts)
        self.episode_human_reviews = EpisodeHumanReviews(receipts)
        self.library_dir = library_dir
        self.story_streams = VerifiedStoryStreams()
        self.onboarding = Onboarding(receipts.db_uri, receipts.data_dir)
        super().__init__((HOST, port), StudioHandler)
        self.receipts = receipts
        self.authority = f"{HOST}:{self.server_port}"
        self.origin = f"http://{self.authority}"


    def server_close(self):
        self.story_streams.close()
        super().server_close()

    @property
    def episode_review(self):
        return current_episode_review(self.receipts.data_dir)


class StudioHandler(BaseHTTPRequestHandler):
    # rc.3: do not announce the Python runtime version on the loopback service
    server_version = "Clapperboard"
    sys_version = ""
    def version_string(self):
        return self.server_version
    timeout = 10

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            logging.getLogger(__name__).debug("Client disconnected")

    def log_message(self, format, *args):
        # Paths and request bodies can identify private work.
        return

    def send_content(self, status: int, mime: str, body: bytes, extra_headers=()):
        self.send_content_headers(status, mime, len(body), extra_headers)
        self.wfile.write(body)

    def send_content_headers(self, status: int, mime: str, length: int, extra_headers=()):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' blob:; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                         "form-action 'self'; base-uri 'none'")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()

    def review_media_range(self, total, extra_headers):
        headers = (*extra_headers, ("Accept-Ranges", "bytes"))
        request_range = self.headers.get("Range")
        if request_range is None:
            return HTTPStatus.OK, 0, total, headers
        match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", request_range)
        if match and (match[1] or match[2]):
            if match[1]:
                start = int(match[1])
                end = min(int(match[2]), total - 1) if match[2] else total - 1
            else:
                start = max(0, total - int(match[2]))
                end = total - 1
            if 0 <= start <= end < total:
                span = ("Content-Range", f"bytes {start}-{end}/{total}")
                return HTTPStatus.PARTIAL_CONTENT, start, end + 1, (*headers, span)
        return (HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, 0, 0,
                (*headers, ("Content-Range", f"bytes */{total}")))

    def send_review_media(self, mime: str, body: bytes, extra_headers=()):
        status, start, end, headers = self.review_media_range(len(body), extra_headers)
        self.send_content(status, mime, body if status == HTTPStatus.OK else body[start:end], headers)

    def send_review_video(self, file, total, extra_headers):
        status, start, end, headers = self.review_media_range(total, extra_headers)
        file.seek(start)
        try:
            self.send_content_headers(status, "video/mp4", end - start, headers)
            while start < end:
                chunk = file.read(min(end - start, 64 * 1024))
                if not chunk:
                    raise OSError("Verified review video ended while streaming")
                self.wfile.write(chunk)
                start += len(chunk)
        except OSError:
            self.close_connection = True

    def request_locale(self) -> tuple[str, str]:
        """Effective locale for this request: saved setting, else Accept-Language."""
        return i18n.resolve_locale(getattr(self.server, "language", None),
                                   self.headers.get("Accept-Language"))

    def ui_settings_state(self) -> dict:
        locale, source = self.request_locale()
        setting = getattr(self.server, "language", None)
        return {"language": locale,
                "setting": setting if i18n.is_supported(setting) else None,
                "source": source,
                "default": i18n.DEFAULT_LOCALE,
                "supported": list(i18n.SUPPORTED)}

    def send_json(self, status: int, payload: dict):
        locale, _ = self.request_locale()
        if locale != i18n.DEFAULT_LOCALE:
            payload = i18n.localize_payload(payload, locale)
        headers = ()
        if self.headers.get_all(DATA_ROOT_HEADER) == [self.server.data_root_sha256]:
            headers = ((DATA_ROOT_HEADER, self.server.data_root_sha256),)
        self.send_content(status, "application/json; charset=utf-8",
                          json.dumps(payload, ensure_ascii=False).encode("utf-8"), extra_headers=headers)

    def check_local(self, *, write=False) -> bool:
        has_local_host = self.headers.get_all("Host") == [self.server.authority]
        is_same_origin = self.headers.get_all("Origin") == [self.server.origin]
        if (not has_local_host or (write and not is_same_origin)
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self.send_json(HTTPStatus.FORBIDDEN, {"message": "請從工作室的本機網址操作。"})
            return False
        return True

    def check_data_root(self):
        supplied = self.headers.get_all(DATA_ROOT_HEADER)
        if supplied is not None and supplied != [self.server.data_root_sha256]:
            self.send_json(HTTPStatus.CONFLICT, {"reason": "DATA_ROOT_MISMATCH", "message": "請核對拍板的資料根。"})
            return False
        return True

    def do_GET(self):
        if not self.check_local() or not self.check_data_root():
            return
        path, _, query = self.path.partition("?")
        if path == DAILY_PATH:
            try:
                args = parse_qs(query, max_num_fields=2, strict_parsing=True, keep_blank_values=True, errors="strict")
                view, = args.get("view", ["home"])
                page, = args.get("page", ["0"])
                if (set(args) - {"view", "page"} or not re.fullmatch(r"[0-9]{1,4}", page)
                        or view not in {"home", "queue", "library", "resources", "log", "settings"}):
                    raise ValueError()
                self.send_json(HTTPStatus.OK, self.server.daily_production.snapshot(view, int(page)))
            except ValueError:
                self.send_json(HTTPStatus.BAD_REQUEST, {"message": "請核對頁面或頁碼。"})
            except sqlite3.Error:
                self.send_storage_error()
            return
        if path == "/favicon.ico":
            self.send_content(HTTPStatus.NO_CONTENT, "image/x-icon", b"")
            return
        if path == "/api/about":
            try:
                self.send_json(HTTPStatus.OK, about_payload())
            except ReleaseInfoError:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "無法讀取版本資訊。"})
            return
        if path == RUNTIME_PATH:
            worker = self.server.story_queue_worker
            self.send_json(HTTPStatus.OK, {"data_root_sha256": self.server.data_root_sha256,
                                           "serial_story_queue": worker is not None and worker.is_alive(),
                                           "queue_dialogue_recovery": 1})
            return
        if self.server.api_only and (
            path in STATIC or (path.startswith(PLAYER_PATH) and
                               (path.endswith("/") or path.endswith((".html", ".js", ".css"))))
        ):
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "請從洋子或桌面製片工具開啟。"})
            return
        if path == ONBOARDING_STATE_PATH:
            self.onboarding_state_request()
            return
        if path == ONBOARDING_RECOMMENDATION_PATH:
            self.onboarding_recommendation_request(query)
            return
        if path == PROMPT_FORMAT_PATH:
            self.send_json(HTTPStatus.OK, {"formats": format_catalog()})
            return
        if path == EXPORT_PATH or EPISODE_EXPORT.fullmatch(path):
            self.episode_export_request(path)
            return
        if path == HUMAN_REVIEW_PATH or EPISODE_HUMAN_REVIEW.fullmatch(path):
            self.episode_human_review_request(path)
            return
        if match := EPISODE_COMPOSE.fullmatch(path):
            self.episode_compose_request(match, query=query)
            return
        if path == REVIEW_STATUS or path.startswith(REVIEW_MEDIA):
            try:
                if path == REVIEW_STATUS:
                    self.send_json(HTTPStatus.OK, self.server.episode_review.status())
                else:
                    name = path.removeprefix(REVIEW_MEDIA)
                    params = parse_qs(query, max_num_fields=2, keep_blank_values=True)
                    bundle = params.get("bundle")
                    if bundle is not None and (len(bundle) != 1 or not re.fullmatch(r"[a-f0-9]{64}", bundle[0])):
                        raise ValueError("Invalid review bundle fingerprint")
                    if name == ARCHIVE_NAME:
                        if bundle is None or params.get("download") != ["1"]:
                            raise ValueError("A versioned review download is required")
                        self.send_review_archive(bundle[0])
                        return
                    if name == PHONE_NAME:
                        review = self.server.episode_review
                        if bundle is None:
                            raise ValueError("A review version is required for the phone file")
                        record = review.verified_manifest()
                        if digest_json(record) != bundle[0]:
                            raise ValueError("The requested phone review version changed")
                        mime, body = phone_variant(self.server.receipts.data_dir, record, download=True)
                    elif name == DELIVERY_MANIFEST:
                        review = self.server.episode_review
                        record = review.verified_manifest()
                        if bundle is None or digest_json(record) != bundle[0]:
                            raise ValueError("A matching delivery bundle version is required")
                        inventory = delivery_manifest(self.server.receipts.data_dir, review, record)
                        mime = "application/json; charset=utf-8"
                        body = json.dumps(inventory, ensure_ascii=False, indent=2).encode("utf-8")
                    else:
                        mime, body = self.server.episode_review.serve(name, bundle_sha256=bundle[0] if bundle else None)
                    download_name = name
                    if bundle and name in {MP4_NAME, PHONE_NAME}:
                        label = "phone-review" if name == PHONE_NAME else "review"
                        download_name = f"ep01-{label}-{bundle[0][:12]}.mp4"
                    headers = (("Content-Disposition", f'attachment; filename="{download_name}"'),) if params.get("download") == ["1"] else ()
                    self.send_review_media(mime, body, headers)
            except ConnectionError:
                pass
            except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
                self.send_json(HTTPStatus.NOT_FOUND, {"message": "沒有可讀取的審片輸出。"})
            return
        if path == STATUS_PATH:
            try:
                status = {"available": False}
                for package in self.server.animatics:
                    status = package.status()
                    if status["available"]:
                        break
                self.send_json(HTTPStatus.OK, status)
            except ConnectionError:
                pass
            return
        if path.startswith(PLAYER_PATH):
            package = next(package for package in self.server.animatics if path.startswith(package.path))
            suffix = path.removeprefix(package.path)
            try:
                mime, content = package.serve(suffix)
            except (OSError, ValueError, TypeError, KeyError, EOFError, wave.Error):
                self.send_json(HTTPStatus.NOT_FOUND, {"message": "沒有可讀取的有聲分鏡草稿。"})
                return
            try:
                if suffix in {"dialogue.wav", "effects.wav"}:
                    self.send_review_media(mime, content)
                else:
                    self.send_content(HTTPStatus.OK, mime, content)
            except ConnectionError:
                pass
            return
        library_match = EPISODE_LIBRARY_ITEM.fullmatch(path)
        if path == LIBRARY_PATH or library_match:
            self.episode_library_request(library_match)
            return
        if path == AUDIO_PATH or EPISODE_AUDIO.fullmatch(path):
            self.episode_audio_request(path)
            return
        if draft := WRITING_DRAFT.fullmatch(path):
            self.shot_assist_request(operation=draft[1])
            return
        if path == REFERENCE_PATH:
            self.comfy_reference_request()
            return
        if reference := COMFY_REFERENCE.fullmatch(path):
            self.comfy_reference_request(reference)
            return
        if match := VISION_BATCH.fullmatch(path):
            self.vision_batch_request(operation=match[1])
            return
        if path == ASSETS_PATH or EPISODE_ASSET.fullmatch(path):
            self.episode_assets_request(path)
            return
        if path == BATCH_PATH:
            try:
                self.send_json(HTTPStatus.OK, {**episode_batch_inventory(self.server.receipts.data_dir),
                                               "composition_supported": True})
            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                self.send_storage_error()
            return
        if path == PREFLIGHT_PATH:
            self.preflight_request(query)
            return
        if path == QUEUE_STATUS_PATH:
            self.story_queue_status_request(query)
            return
        if path == HELD_STATUS_PATH:
            self.held_status_request(query)
            return
        if path == CONTROL_CENTER_OVERVIEW_PATH:
            self.control_center_overview_request(query)
            return
        if path == CONTROL_CENTER_SERVICES_PATH:
            self.control_center_services_request(query)
            return
        if path == CONTROL_CENTER_LOGS_PATH:
            self.control_center_logs_request(query)
            return
        if path == AUTO_PROD_JOBS_PATH:
            self.send_json(HTTPStatus.OK, {"jobs": auto_list_jobs(self.server.receipts.data_dir)})
            return
        if path == AUTO_PROD_CONTRACTS_PATH:
            self.send_json(HTTPStatus.OK, auto_load_contracts())
            return
        if match := AUTO_PROD_MEDIA.fullmatch(path):
            self.auto_prod_media_request(match[1], query)
            return
        if match := AUTO_PROD_ARTIFACTS.fullmatch(path):
            self.auto_prod_artifacts_request(match[1])
            return
        if path == PROVIDER_HUB_PATH:
            self.send_json(HTTPStatus.OK, v2_hub_overview(self.server.receipts.data_dir))
            return
        if path == ADAPTIVE_DEPLOY_CATALOG_PATH:
            self.send_json(HTTPStatus.OK, adaptive_deploy_catalog(self.server.receipts.data_dir))
            return
        if path == PLUGINS_PATH:
            self.plugins_request(query)
            return
        if path == PLUGINS_INDEX_PATH:
            self.plugins_index_request()
            return
        if path == RESOURCES_PATH:
            self.resources_request(query)
            return
        if path == PLUGINS_RESOLVE_PATH:
            self.plugins_resolve_request(query)
            return
        if path == PLUGINS_RECOMMEND_PATH:
            self.plugins_recommend_request(query)
            return
        if path == ADAPTIVE_DEPLOY_RECOMMEND_PATH:
            params = parse_qs(query)
            try:
                self.send_json(HTTPStatus.OK, adaptive_deploy_recommend(
                    params.get("mode", ["local"])[0],
                    quality_need=params.get("quality", ["standard"])[0],
                    db_path=self.server.receipts.data_dir / "receipts.sqlite3",
                ))
            except ValueError as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if path == ADAPTIVE_DEPLOY_STATE_PATH:
            try:
                self.send_json(HTTPStatus.OK, adaptive_deploy_state(self.server.receipts.data_dir))
            except (OSError, ValueError):
                self.send_storage_error()
            return
        if path == GEMINI_ADAPTERS_CONFIG_PATH:
            cfg = GeminiMediaConfigStore(self.server.receipts.data_dir).load()
            self.send_json(
                HTTPStatus.OK,
                {
                    "config": cfg.model_dump(mode="json"),
                    "capabilities": {
                        "image_models": ["gemini-3.1-flash-image-preview", "gemini-3-pro-image-preview", "gemini-2.5-flash-image"],
                        "music_models": ["lyria-3-clip-preview", "lyria-3-pro-preview"],
                    },
                },
            )
            return
        if path == "/api/production/first-episode":
            try:
                self.send_json(HTTPStatus.OK, read_first_episode())
            except (OSError, ValidationError):
                self.send_json(HTTPStatus.OK, {"state": "unavailable", "reason": "no_local_plan"})
            return
        if path == BOARD_PATH:
            try:
                self.send_content(HTTPStatus.OK, "application/zip", make_board(),
                                  (("Content-Disposition", 'attachment; filename="ls4-ep01-canvas.zip"'),))
            except (OSError, ValueError):
                self.send_storage_error()
            return
        if path == "/api/operations":
            try:
                fields = parse_qs(query, keep_blank_values=True, max_num_fields=1, errors="strict")
                if set(fields) - {"recent"}:
                    raise ValueError("recent fields")
                limit = parse_limit(fields.get("recent", [None])[0])
                self.send_json(HTTPStatus.OK, read_recent(self.server.receipts.db_uri, limit))
            except ValueError:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "recent 須為 1 到 50 的整數。"})
            except sqlite3.Error:
                self.send_storage_error()
            return
        if path == "/api/shot-search":
            try:
                terms = parse_qs(query, max_num_fields=1, errors="strict").get("q", [""])[0]
                self.send_json(HTTPStatus.OK, {"operation_ids": self.server.receipts.search(terms)})
            except ValueError:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請輸入有效的搜尋詞。"})
            except sqlite3.Error:
                self.send_storage_error()
            return
        if path == "/api/jobs/plan-preview":
            try:
                self.send_json(HTTPStatus.OK, preview_video_queue(self.server.jobs))
            except (ValueError, KeyError, TypeError, sqlite3.Error):
                self.send_storage_error()
            return
        if progress := JOB_PROGRESS.fullmatch(path):
            self.job_progress(progress)
            return
        if path == "/api/jobs" or JOB.fullmatch(path):
            self.jobs_request(path)
            return
        if ref := JOB_REFERENCE.fullmatch(path):
            self.job_reference(ref)
            return
        if dialogue := JOB_DIALOGUE.fullmatch(path):
            self.job_dialogue(dialogue)
            return
        artifact = JOB_ARTIFACT.fullmatch(path)
        if artifact:
            self.job_artifact(artifact, download=query == "download=1")
            return
        local_plan = JOB_LOCAL_ARTIFACT.fullmatch(path)
        if local_plan:
            self.job_local_artifact(local_plan)
            return
        if path == "/api/gpu/status":
            try:
                self.send_json(HTTPStatus.OK, self.server.gpu_guard.status())
            except sqlite3.Error:
                self.send_storage_error()
            return
        if path == "/api/workflow/catalog":
            self.send_json(HTTPStatus.OK, {**get_workflow_catalog(), "story_h3": True})
            return
        if path == "/api/workflows" or path.startswith("/api/workflows/"):
            self.read_workflows(path)
            return
        if path.startswith(STORY_CUT_PATH + "/"):
            self.story_cut_request(path)
            return
        if run := STORY_RUN.fullmatch(path):
            try:
                operation = str(OperationArgs(operation_id=run[1]).operation_id)
                result = self.server.story_runs.get(operation)
                self.send_json(HTTPStatus.NOT_FOUND if result["status"] == "UNKNOWN" else HTTPStatus.OK, result)
            except ValueError:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對原製片操作 ID。"})
            except sqlite3.Error:
                self.send_storage_error()
            return
        finish = STORY_FINISH.fullmatch(path)
        if finish:
            self.story_finish_request(operation=finish[1])
            return
        if path.startswith(STORY_REVIEW_PATH + "/"):
            self.story_review_request(path, query)
            return
        if path.startswith(STORY_HUMAN_REVIEW_PATH + "/"):
            self.story_human_review_request(path)
            return
        if path.startswith(STORY_PRODUCTION_PATH + "/") and path.endswith("/yoko-package"):
            self.yoko_package_request(path)
            return
        if path.startswith(STORY_PRODUCTION_PATH + "/") and path.endswith("/cut"):
            try:
                value = path.removeprefix(STORY_PRODUCTION_PATH + "/").removesuffix("/cut")
                result = story_cut_inventory(self.server.jobs, str(OperationArgs(operation_id=value).operation_id))
                if result["status"] == "STORY_CUT_INVENTORY":
                    head = self.server.story_cuts.head(result["story_operation_id"])
                    receipt = self.server.story_cuts.get(head) if head else None
                    result["current_cut"] = ({key: receipt[key] for key in ("operation_id", "revision", "selected")}
                                             if receipt else None)
                status = {"STALE": HTTPStatus.CONFLICT, "NOT_FOUND": HTTPStatus.NOT_FOUND}
                self.send_json(status.get(result["status"], HTTPStatus.OK), result)
            except ValidationError:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對故事原操作 ID。"})
            except (OSError, ValueError, KeyError, sqlite3.Error):
                self.send_storage_error()
            return
        if path.startswith((STORY_PRODUCTION_PATH + "/", STORY_ASSETS_PATH + "/")):
            if path.startswith(STORY_ASSETS_PATH + "/") and path.endswith("/media"):
                self.story_asset_media(path.removesuffix("/media").rsplit("/", 1)[1])
                return
            self.story_production_request(path)
            return
        if path == YT_PUB_CONFIG_PATH:
            self.send_json(HTTPStatus.OK, {"config": yt_get_config(self.server.receipts.data_dir)})
            return
        if path == YT_PUB_JOBS_PATH:
            self.send_json(HTTPStatus.OK, {"jobs": yt_list_jobs(self.server.receipts.data_dir)})
            return
        if path == AUTO_PROD_ISSUES_PATH:
            self.send_json(HTTPStatus.OK, kb_list_summary(self.server.receipts.data_dir))
            return
        if path == AUTO_PROD_PREFLIGHT_PATH:
            qid = (parse_qs(query).get("job_id") or [None])[0]
            self.send_json(HTTPStatus.OK, kb_run_preflight(self.server.receipts.data_dir, qid))
            return
        if path == MANAGED_SCHED_CONFIG_PATH:
            self.send_json(HTTPStatus.OK, {"config": ms_get_config(self.server.receipts.data_dir)})
            return
        if path == MANAGED_SCHED_STATUS_PATH:
            self.send_json(HTTPStatus.OK, ms_get_status(self.server.receipts.data_dir))
            return
        if path == MANAGED_SCHED_CHANNELS_PATH:
            self.send_json(HTTPStatus.OK, {"channels": ms_list_channels(self.server.receipts.data_dir)})
            return
        if path == ADAPTIVE_SUMMARY_PATH:
            self.send_json(HTTPStatus.OK, ar_get_dashboard_summary(self.server.receipts.data_dir))
            return
        if path == ADAPTIVE_QUOTAS_PATH:
            self.send_json(HTTPStatus.OK, ar_get_daily_quota_summary(self.server.receipts.data_dir))
            return
        if path == ADAPTIVE_LORAS_PATH:
            self.send_json(HTTPStatus.OK, {"loras": ar_list_loras(self.server.receipts.data_dir)})
            return
        if path == "/api/provider-settings":
            try:
                self.send_json(HTTPStatus.OK, self.server.provider_settings.get())
            except sqlite3.Error:
                self.send_storage_error()
            return
        if path == UI_SETTINGS_PATH:
            self.send_json(HTTPStatus.OK, self.ui_settings_state())
            return
        if path == "/api/styles":
            self.send_json(HTTPStatus.OK, get_catalog())
            return
        if path in STATIC:
            filename, mime = STATIC[path]
            body = (WEB / filename).read_bytes()
            if path == "/":
                locale, _ = self.request_locale()
                body = i18n.render_index(body.decode("utf-8"), locale,
                                         self.server.language).encode("utf-8")
            self.send_content(HTTPStatus.OK, mime, body)
            return
        match = OPERATION.fullmatch(path)
        if not match:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此頁。"})
            return
        try:
            operation_id = str(OperationArgs(operation_id=match[1]).operation_id)
            if match[2] == "/similar":
                self.send_json(HTTPStatus.OK, {"matches": self.server.receipts.find_similar(operation_id)})
            elif match[2] == "/reference":
                image = self.server.receipts.get_reference(operation_id)
                if image is None:
                    self.send_json(HTTPStatus.NOT_FOUND, {"message": "沒有已保存的參考圖。"})
                else:
                    self.send_content(HTTPStatus.OK, image[0], image[1])
            else:
                self.send_json(HTTPStatus.OK, self.server.receipts.get(operation_id))
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對原操作 ID。"})
        except (sqlite3.Error, json.JSONDecodeError):
            self.send_storage_error()

    def do_POST(self):
        if not self.check_local(write=True) or not self.check_data_root():
            return
        if self.path not in {DAILY_PATH, "/api/operations", "/api/style-preview", "/api/provider-settings",
                             ONBOARDING_CONFIRM_PATH, ONBOARDING_PROGRESS_PATH,
                             "/api/workflow/validate", "/api/workflows", "/api/jobs", "/api/jobs/preview", ASSIST_PATH, ASSIST_PATH + "/settings", ASSIST_PATH + "/quote",
                             PROMPT_FORMAT_PATH + "/preview", PROMPT_FORMAT_PATH + "/story-h3",
                             ASSETS_PATH, STORY_ASSETS_PATH,
                             STORY_ASSETS_PATH + "/adopt", STORY_CUT_PATH, STORY_HUMAN_REVIEW_PATH,
                             AUDIO_PATH, EXPORT_PATH, HUMAN_REVIEW_PATH, COMPOSE_PATH, COMPOSE_PATH + "/preview",
                             REFERENCE_PATH + "/adopt", VISION_PATH, VLC_REVIEW_PATH, STORYBOARD_PATH, FINISH_PATH,
                             AUTO_PROD_JOBS_PATH, GEMINI_ADAPTERS_CONFIG_PATH,
                             YT_PUB_PAUSE_PATH, YT_PUB_RESUME_PATH, MANAGED_SCHED_ACTION_PATH,
                             ADAPTIVE_ROUTE_PATH, ADAPTIVE_LORAS_PATH, ADAPTIVE_EXP_PATH,
                             ADAPTIVE_DEPLOY_ACTION_PATH, PLUGINS_ACTION_PATH, PLUGINS_RUN_PATH,
                             PLUGINS_DEPLOY_PATH, PLUGINS_UPLOAD_PATH} and not (
                    JOB.fullmatch(self.path) or JOB_MUTATION.fullmatch(self.path)
                    or JOB_VERIFY.fullmatch(self.path) or JOB_DISPATCH.fullmatch(self.path)
                    or AUTO_PROD_ACTION.fullmatch(self.path)
                    or AUTO_PROD_ARTIFACTS.fullmatch(self.path)):
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此操作。"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無法確認請求大小。"})
            return
        length = int(lengths[0])
        limit = 900_000 if self.path.startswith("/api/workflow") else 24_000
        if self.path in {"/api/operations", ASSETS_PATH, STORY_ASSETS_PATH, PROMPT_FORMAT_PATH + "/preview"}:
            limit = MAX_REQUEST
        if self.path == PLUGINS_UPLOAD_PATH:
            limit = 64 * 1024 * 1024
        if length > limit:
            self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"message": "資料超過上限，請縮小後重試。"})
            return
        if self.headers.get_content_type() != "application/json" and self.path != PLUGINS_UPLOAD_PATH:
            self.send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"message": "請用工作室表單保存。"})
            return
        try:
            body = self.rfile.read(length)
        except TimeoutError:
            body = b""
        if len(body) != length:
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "請求傳送中斷，未保存本次資料。"})
            return
        if self.path == DAILY_PATH:
            try:
                accepted, result = self.server.daily_production.act(body)
                self.send_json(HTTPStatus.OK if accepted else HTTPStatus.CONFLICT, result)
            except (ValueError, UnicodeError) as error:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(error)})
            except sqlite3.Error:
                self.send_storage_error()
            return
        if self.path == VLC_REVIEW_PATH:
            self.launch_review_vlc(body)
            return
        if self.path in {ASSIST_PATH, ASSIST_PATH + "/settings", ASSIST_PATH + "/quote"}:
            self.shot_assist_request(body=body)
            return
        if self.path == PROMPT_FORMAT_PATH + "/preview":
            self.prompt_format_request(body)
            return
        if self.path == PROMPT_FORMAT_PATH + "/story-h3":
            try:
                choice = StoryH3PromptPreview.model_validate_json(body)
                self.send_json(HTTPStatus.OK, preview_story_h3(self.server.story_production, choice))
            except ValueError as error:
                detail = str(error) if not isinstance(error, ValidationError) else "請核對故事鏡號、文字長度與模型。"
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": detail})
            except sqlite3.Error:
                self.send_storage_error()
            return
        if self.path == AUDIO_PATH:
            self.episode_audio_request(self.path, body)
            return
        if self.path == AUTO_PROD_JOBS_PATH:
            self.auto_prod_create_request(body)
            return
        if match := AUTO_PROD_ACTION.fullmatch(self.path):
            self.auto_prod_action_request(match[1], match[2])
            return
        if match := AUTO_PROD_ARTIFACTS.fullmatch(self.path):
            self.auto_prod_artifact_action_request(match[1], body)
            return
        if self.path == ASSETS_PATH:
            self.episode_assets_request(self.path, body)
            return
        if self.path in {STORY_ASSETS_PATH, STORY_ASSETS_PATH + "/adopt"}:
            self.story_production_request(self.path, body)
            return
        if self.path == STORY_CUT_PATH:
            self.story_cut_request(self.path, body)
            return
        if self.path == STORY_HUMAN_REVIEW_PATH:
            self.story_human_review_request(self.path, body)
            return
        if self.path == REFERENCE_PATH + "/adopt":
            self.comfy_reference_request(body=body)
            return
        if self.path == FINISH_PATH:
            self.story_finish_request(body=body)
            return
        if self.path == VISION_PATH:
            self.vision_batch_request(body=body)
            return
        if self.path == STORYBOARD_PATH:
            self.storyboard_bundle_request(body)
            return
        if self.path == "/api/jobs/preview":
            self.job_admission_preview(body)
            return
        if self.path == "/api/jobs" or JOB.fullmatch(self.path) or JOB_MUTATION.fullmatch(self.path):
            self.jobs_request(self.path, body)
            return
        if self.path == EXPORT_PATH:
            self.episode_export_request(self.path, body)
            return
        if self.path in {COMPOSE_PATH, COMPOSE_PATH + "/preview"}:
            self.episode_compose_request(None, body)
            return
        if self.path == HUMAN_REVIEW_PATH:
            self.episode_human_review_request(self.path, body)
            return
        if verify := JOB_VERIFY.fullmatch(self.path):
            self.verify_job_artifact(verify, body)
            return
        if dispatch := JOB_DISPATCH.fullmatch(self.path):
            self.dispatch_job_node(dispatch, body)
            return
        if self.path.startswith("/api/workflow"):
            self.write_workflow(body)
            return
        if self.path == "/api/provider-settings":
            self.save_provider_settings(body)
            return
        if self.path == GEMINI_ADAPTERS_CONFIG_PATH:
            self.save_gemini_adapters_config(body)
            return
        if self.path == YT_PUB_PAUSE_PATH:
            self.send_json(HTTPStatus.OK, {"config": yt_set_enabled(self.server.receipts.data_dir, False)})
            return
        if self.path == YT_PUB_RESUME_PATH:
            try:
                config = yt_set_enabled(self.server.receipts.data_dir, True)
            except ValueError as exc:
                self.send_json(HTTPStatus.CONFLICT, {"status": "BLOCKED", "code": str(exc),
                                                     "message": "發布入口目前受正式政策封鎖，設定未變更。"})
                return
            self.send_json(HTTPStatus.OK, {"config": config})
            return
        if self.path == MANAGED_SCHED_ACTION_PATH:
            self.managed_schedule_action_request(body)
            return
        if self.path == PLUGINS_ACTION_PATH:
            self.plugins_action_request(body)
            return
        if self.path == PLUGINS_RUN_PATH:
            self.plugins_run_request(body)
            return
        if self.path == PLUGINS_DEPLOY_PATH:
            self.plugins_deploy_request(body)
            return
        if self.path == PLUGINS_UPLOAD_PATH:
            self.plugins_upload_request(body)
            return
        if self.path == ADAPTIVE_ROUTE_PATH:
            try:
                payload = json.loads(body.decode("utf-8"))
                self.send_json(HTTPStatus.OK, ar_evaluate_and_route(self.server.receipts.data_dir, payload if isinstance(payload, dict) else {}))
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == ADAPTIVE_LORAS_PATH:
            try:
                payload = json.loads(body.decode("utf-8"))
                self.send_json(HTTPStatus.OK, {"lora": ar_register_lora(self.server.receipts.data_dir, payload)})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == ADAPTIVE_EXP_PATH:
            try:
                payload = json.loads(body.decode("utf-8"))
                self.send_json(HTTPStatus.OK, {"experience": ar_record_experience(self.server.receipts.data_dir, **payload)})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == ADAPTIVE_DEPLOY_ACTION_PATH:
            try:
                payload = json.loads(body.decode("utf-8"))
                self.send_json(HTTPStatus.OK, adaptive_deploy_action(
                    self.server.receipts.data_dir, payload if isinstance(payload, dict) else {}))
            except DeploymentError as exc:
                status = (HTTPStatus.CONFLICT if exc.reason_code == "CONSENT_REQUIRED"
                          else HTTPStatus.UNPROCESSABLE_CONTENT)
                self.send_json(status, {"reason": exc.reason_code, "message": str(exc)})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == ONBOARDING_CONFIRM_PATH:
            self.onboarding_confirm_request(body)
            return
        if self.path == ONBOARDING_PROGRESS_PATH:
            self.onboarding_progress_request(body)
            return
        if self.path == "/api/style-preview":
            try:
                profile = StyleProfile.model_validate_json(body)
            except ValidationError:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對風格配方欄位。"})
                return
            self.send_json(HTTPStatus.OK, compile_style(profile))
            return
        try:
            args = SaveArgs.model_validate_json(body)
            if args.snapshot.prompt is None:
                raise ValueError
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT,
                           {"message": "請核對故事、鏡頭、提示詞、語言與畫幅。"})
            return
        try:
            image = ReferenceImage.read(args.reference_image) if args.reference_image is not None else None
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT,
                           {"message": "請選用可讀取的靜態 PNG 或 JPEG。檔案上限 5 MiB、1600 萬像素。"})
            return
        try:
            snapshot = args.snapshot.model_dump(exclude_none=True)
            if args.prompt_adoption is not None:
                snapshot["prompt_format"] = self.adopt_prompt(args, image)
            receipt = self.server.receipts.prepare(
                str(args.operation_id), snapshot, image,
            )
        except (sqlite3.Error, UnicodeError, json.JSONDecodeError):
            self.send_storage_error()
            return
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT,
                           {"message": "採用的提示詞或參考素材已變更，請重新預覽。"})
            return
        status = HTTPStatus.CONFLICT if receipt["status"] == "CONFLICT" else HTTPStatus.OK
        self.send_json(status, receipt)

    def episode_library_request(self, match):
        try:
            if match:
                art = read_image(self.server.library_dir, match[1])
                if art is not None:
                    self.send_content(HTTPStatus.OK, art.media_type, art.content)
                    return
                self.send_json(HTTPStatus.NOT_FOUND, {"message": "素材已移除或更新，請重新讀取素材庫。"})
                return
            items = [
                {"id": key, "name": path.name, "size_bytes": info.st_size}
                for key, (path, info) in catalog(self.server.library_dir).items()
            ]
            self.send_json(HTTPStatus.OK, {"entries": items})
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "無法讀取此本機素材。"})

    def episode_audio_request(self, path: str, body: bytes | None = None):
        store = self.server.episode_audio
        try:
            if body is not None:
                self.send_json(HTTPStatus.OK, store.build(TrackRequest.model_validate_json(body)))
            elif path == AUDIO_PATH:
                self.send_json(HTTPStatus.OK, store.preview())
            else:
                match = EPISODE_AUDIO.fullmatch(path)
                operation = str(OperationArgs(operation_id=match[1]).operation_id)
                if match[2]:
                    audio = store.media(operation)
                    if audio is None:
                        self.send_json(HTTPStatus.NOT_FOUND, {"message": "尚未找到此操作的音軌。"})
                    else:
                        self.send_content(HTTPStatus.OK, "audio/wav", audio)
                else:
                    self.send_json(HTTPStatus.OK, store.get(operation))
        except TrackConflict as error:
            self.send_json(HTTPStatus.CONFLICT, {"message": str(error)})
        except (ValidationError, ValueError, EOFError, wave.Error):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "無法使用所選音檔建立試聽音軌。"})
        except (sqlite3.Error, OSError):
            self.send_storage_error()

    def storyboard_bundle_request(self, body):
        try:
            selection = StoryboardSelection.validate_json(body)
            bundle = make_candidate_bundle(self.server.receipts.data_dir, selection)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請勾選 1 至 36 張逐鏡首圖。"})
        except ValueError as error:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(error)})
        except (OSError, sqlite3.Error):
            self.send_storage_error()
        else:
            self.send_content(HTTPStatus.OK, "application/zip", bundle,
                              (("Content-Disposition", 'attachment; filename="ls4-storyboard.zip"'),))

    def shot_assist_request(self, *, operation=None, body=None):
        try:
            if body is None:
                key = str(OperationArgs(operation_id=operation).operation_id)
                result = self.server.writing_assistance.get(key)
            elif self.path == ASSIST_PATH + "/settings":
                result = suggest_settings(SettingsInput.model_validate_json(body))
            elif self.path == ASSIST_PATH + "/quote":
                result = self.server.writing_assistance.quote(WritingQuote.model_validate_json(body))
            else:
                result = self.server.writing_assistance.submit(WritingInput.model_validate_json(body))
            code = HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK
            self.send_json(code, result)
        except (ValidationError, ValueError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對要處理的文字與欄位。"})
        except sqlite3.Error:
            self.send_storage_error()

    def prompt_format_request(self, body):
        try:
            args = PromptPreview.model_validate_json(body)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對提示詞格式與欄位。"})
            return
        try:
            image = ReferenceImage.read(args.reference_image) if args.reference_image is not None else None
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請選用可讀取的靜態 PNG 或 JPEG。"})
            return
        try:
            result = preview_prompt(self.server.story_production, args.instructions, image)
        except (sqlite3.Error, UnicodeError, json.JSONDecodeError):
            self.send_storage_error()
            return
        except ValueError as error:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(error)})
            return
        self.send_json(HTTPStatus.OK, result)

    def adopt_prompt(self, args, image):
        adoption = args.prompt_adoption
        existing = self.server.receipts.get(str(args.operation_id)).get("snapshot", {})
        binding = existing.get("prompt_format")
        if (binding is not None and existing.get("prompt") == args.snapshot.prompt
                and binding["instruction_sha256"] == digest_json(adoption.instructions.model_dump(mode="json"))
                and digest_json({"prompt": args.snapshot.prompt, "binding": binding}) == adoption.preview_sha256):
            return binding
        result = preview_prompt(self.server.story_production, adoption.instructions, image)
        if result["preview_sha256"] != adoption.preview_sha256 or result["prompt"] != args.snapshot.prompt:
            raise ValueError("Preview changed")
        return result["binding"]

    def story_finish_request(self, *, operation=None, body=None):
        try:
            if body is None:
                original = str(OperationArgs(operation_id=operation).operation_id)
                result = self.server.story_finishes.get(original)
            else:
                result = self.server.story_finishes.submit(FinishRequest.model_validate_json(body))
            self.send_json(HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK, result)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對選片、同版音軌及驗收原 ID。"})
        except (OSError, sqlite3.Error):
            self.send_storage_error()

    def preflight_request(self, query):
        """Read-only 「產片預檢」: bound episodes only, re-checked on every call, nothing is stored or dispatched."""
        try:
            fields = parse_qs(query, keep_blank_values=True, max_num_fields=1, errors="strict")
            if set(fields) - {"binding", "operation"} or any(len(value) != 1 for value in fields.values()):
                raise ValueError("preflight fields")
            if "operation" in fields:
                operation = str(OperationArgs(operation_id=fields["operation"][0]).operation_id)
            elif "binding" in fields and re.fullmatch(r"[0-9a-f]{16}", fields["binding"][0]):
                operation = None
            elif not fields:
                self.send_json(HTTPStatus.OK, {"bindings": self.server.preflight.listing()})
                return
            else:
                raise ValueError("binding")
        except (ValueError, ValidationError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請選擇已綁定的分集，或輸入有效的原操作 ID。"})
            return
        data = self.server.receipts.data_dir
        try:
            result = (self.server.preflight.find(data, operation) if operation
                      else self.server.preflight.check(data, fields["binding"][0]))
        except (OSError, sqlite3.Error):
            self.send_storage_error()
            return
        if result is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"reason": "NOT_BOUND", "message": "沒有已綁定的分集對應這個請求。"})
            return
        self.send_json(HTTPStatus.OK, result)

    def story_queue_status_request(self, query):
        """Read-only view of `queue status <operation>`: mode=ro, never opens Receipts, never dispatches."""
        try:
            fields = parse_qs(query, keep_blank_values=True, max_num_fields=1, errors="strict")
            if set(fields) != {"operation"} or len(fields["operation"]) != 1:
                raise ValueError("operation field")
            operation = str(OperationArgs(operation_id=fields["operation"][0]).operation_id)
        except (ValueError, ValidationError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請輸入有效的原操作 ID。"})
            return
        try:
            result = read_queue_status(self.server.receipts.data_dir, operation)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            self.send_storage_error()
            return
        self.send_json(HTTPStatus.OK, result)

    def held_status_request(self, query):
        """Read-only view of an unreleased held revision: mode=ro, allowlisted fields only."""
        try:
            fields = parse_qs(query, keep_blank_values=True, max_num_fields=1, errors="strict")
            if set(fields) != {"operation"} or len(fields["operation"]) != 1:
                raise ValueError("operation field")
            operation = str(OperationArgs(operation_id=fields["operation"][0]).operation_id)
        except (ValueError, ValidationError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請輸入有效的原操作 ID。"})
            return
        try:
            result = read_held_status(self.server.receipts.data_dir, operation)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            self.send_storage_error()
            return
        self.send_json(HTTPStatus.OK, result)

    def vision_batch_request(self, *, operation=None, body=None):
        try:
            if body is None:
                operation = OperationArgs(operation_id=operation).operation_id
                result = read_batch(self.server.receipts.data_dir, operation)
            else:
                result = self.server.vision_batches.submit(VisionBatch.model_validate_json(body))
            self.send_json(HTTPStatus.CONFLICT if result["status"] in {"CONFLICT", "BUSY"} else HTTPStatus.OK, result)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對圖片 ID、驗收條件及批次原 ID。"})
        except (OSError, sqlite3.Error):
            self.send_storage_error()

    def comfy_reference_request(self, match=None, *, body=None):
        try:
            store = self.server.comfy_references
            if body is not None:
                request = CandidateAdoption.model_validate_json(body)
                result = store.adopt(str(request.candidate_id), str(request.operation_id),
                                     str(request.replaces) if request.replaces is not None else None, request.rights)
                code = HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK
                self.send_json(code, result)
                return
            if match is None:
                self.send_json(HTTPStatus.OK, {"candidates": store.recent()})
                return
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            if match[2]:
                _, image = store.reviewed_bytes(operation)
                self.send_content(HTTPStatus.OK, "image/png", image)
                return
            result = store.get(operation)
            if result["status"] == "READY_FOR_REVIEW":
                approval = result["approval"]
                current = self.server.episode_assets.current(approval["source_sha256"])
                asset = current.get(approval["slot"])
                result["replaces"] = asset["operation_id"] if asset else None
            self.send_json(HTTPStatus.OK, result)
        except (ValueError, OSError, TypeError, KeyError, SyntaxError, Image.DecompressionBombError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT if body is not None else HTTPStatus.NOT_FOUND,
                           {"message": "請核對 Comfy 候選圖、原操作 ID 與使用權。"})
        except sqlite3.Error:
            self.send_storage_error()

    def episode_assets_request(self, path: str, body: bytes | None = None):
        store = self.server.episode_assets
        try:
            if body is not None:
                result = store.save(AssetUpload.model_validate_json(body))
                code = HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK
                self.send_json(code, result)
                return
            match = EPISODE_ASSET.fullmatch(path)
            if not match:
                digest = read_first_episode()["source_sha256"]
                self.send_json(HTTPStatus.OK, {"source_sha256": digest, "current": store.current(digest)})
                return
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            if match[2]:
                media = store.media(operation)
                if media:
                    self.send_content(HTTPStatus.OK, *media)
                else:
                    self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此操作的素材。"})
                return
            self.send_json(HTTPStatus.OK, store.get(operation))
        except (ValidationError, ValueError, EOFError, SyntaxError, wave.Error, Image.DecompressionBombError, OSError):
            if body is not None:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {
                    "message": "請核對素材、使用權及生成紀錄。圖片限 Comfy 或 ChatGPT 生成的靜態 PNG 或 JPEG；音訊限不超過鏡長的 16 位元 PCM WAV。",
                })
            else:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "無法讀取首集素材或原操作 ID。"})
        except sqlite3.Error:
            self.send_storage_error()

    def job_artifact(self, match, *, download):
        try:
            job_id = str(OperationArgs(operation_id=match[1]).operation_id)
            provider_id = str(OperationArgs(operation_id=match[2]).operation_id)
            job = self.server.jobs.get(job_id, verify_artifacts=False)
            attempt = next((item for item in job.get("node_attempts", ()) if item["provider_job_id"] == provider_id), {})
            receipt = attempt.get("artifact", {})
            if (attempt.get("status"), receipt.get("provider_job_id"), receipt.get("full_decode")) != (
                "SUCCEEDED", provider_id, "PASS",
            ) or receipt.get("sha256") != attempt.get("evidence_sha256"):
                raise FileNotFoundError("No matching verified output")
            body = read_verified_video(self.server.receipts.data_dir, receipt["sha256"])
        except (ValueError, OSError, TypeError, KeyError):
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "查無這筆任務的可用影片。"})
            return
        except sqlite3.Error:
            self.send_storage_error()
            return
        headers = (("Content-Disposition", f'attachment; filename="{provider_id}.mp4"'),) if download else ()
        try:
            self.send_review_media("video/mp4", body, headers)
        except ConnectionError:
            pass

    def episode_human_review_request(self, path, body=None):
        try:
            if body is not None:
                result = self.server.episode_human_reviews.save(HumanReviewRequest.model_validate_json(body))
            else:
                match = EPISODE_HUMAN_REVIEW.fullmatch(path)
                result = (self.server.episode_human_reviews.get(str(OperationArgs(operation_id=match[1]).operation_id))
                          if match else self.server.episode_human_reviews.current())
            self.send_json(HTTPStatus.CONFLICT if result.get("status") == "CONFLICT" else HTTPStatus.OK, result)
        except ConnectionError:
            pass
        except sqlite3.Error:
            self.send_storage_error()
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對手機、審片結果與原操作 ID。"})

    def episode_export_request(self, path, body=None):
        try:
            if body is not None:
                request = ExportRequest.model_validate_json(body)
                result = self.server.episode_exports.submit(str(request.operation_id))
            else:
                match = EPISODE_EXPORT.fullmatch(path)
                operation = str(OperationArgs(operation_id=match[1]).operation_id) if match else None
                result = self.server.episode_exports.get(operation)
            self.send_json(HTTPStatus.CONFLICT if result["status"] == "BLOCKED" else HTTPStatus.OK, result)
        except ConnectionError:
            pass
        except (OSError, sqlite3.Error):
            self.send_storage_error()
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對原匯出操作 ID。"})

    def episode_compose_request(self, match, body=None, *, query=""):
        try:
            service = self.server.episode_composes
            if match:
                operation = str(OperationArgs(operation_id=match[1]).operation_id)
                if match[2]:
                    mime, content = service.download(operation, match[2])
                    headers = (("Content-Disposition", f'attachment; filename="{match[2]}"'),) if query == "download=1" else ()
                    self.send_review_media(mime, content, headers)
                    return
                result = service.get(operation)
            else:
                request = ComposeRequest.model_validate_json(body)
                if self.path.endswith("/preview"):
                    report = service.check(request)
                    result = {key: report[key] for key in ("status", "missing_frames_by_shot", "blockers")}
                else:
                    result = service.submit(request)
                    if result["status"] == "BLOCKED":
                        result = {key: result[key] for key in ("operation_id", "status", "missing_frames_by_shot", "blockers")}
            self.send_json(HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK, result)
        except ConnectionError:
            pass
        except FileNotFoundError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到可下載的合成。"})
        except (sqlite3.Error, OSError):
            self.send_storage_error()
        except (ValueError, KeyError, TypeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對首集原流程、已驗影片及切點。"})

    def dispatch_job_node(self, match, body):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            node_id = str(OperationArgs(operation_id=match[2]).operation_id)
            change = BrowserDispatch.model_validate_json(body)
            if self.server.image_dispatch.registered(operation, node_id):
                result = self.server.image_dispatch.submit(operation, node_id, change)
            else:
                snapshot = self.server.jobs.get(operation, verify_artifacts=False).get("snapshot", {})
                route = snapshot.get("story_trial", {}).get("video_route", {})
                nodes = snapshot.get("workflow", {}).get("nodes", ())
                if route.get("model") == "pika-h3-flex" and any(
                    node["id"] == node_id and node["kind"] == "video" for node in nodes
                ):
                    from development.stage_story_h3 import dispatch_story_h3

                    result = dispatch_story_h3(self.server.jobs, self.server.gpu_guard, operation, node_id, change)
                else:
                    result = submit_registered(self.server.jobs, self.server.gpu_guard, operation, node_id, change)
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對流程、節點及狀態修訂。"})
            return
        except (sqlite3.Error, OSError):
            self.send_storage_error()
            return
        code = {"BLOCKED": HTTPStatus.CONFLICT, "NOT_FOUND": HTTPStatus.NOT_FOUND}.get(result["status"], HTTPStatus.OK)
        message = DISPATCH_MESSAGES.get(result.get("reason"), "請依原流程查詢節點狀態。")
        try:
            self.send_json(code, {**result, "message": message})
        except ConnectionError:
            pass

    def verify_job_artifact(self, match, body):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            original = str(OperationArgs(operation_id=match[2]).operation_id)
            if json.loads(body) != {}:
                raise ValueError("No additional fields are accepted")
            result = run_video_verification(self.server.jobs, operation, original)
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對流程 ID 與原任務 ID。"})
            return
        except sqlite3.Error:
            self.send_storage_error()
            return
        code = {"SUCCEEDED": HTTPStatus.OK, "UNKNOWN": HTTPStatus.NOT_FOUND}.get(result["status"], HTTPStatus.CONFLICT)
        message = VERIFY_MESSAGES.get(result["reason"], "原影片仍待驗證。請重新讀取原任務狀態。")
        try:
            self.send_json(code, {**result, "message": message})
        except ConnectionError:
            pass

    def send_review_archive(self, bundle_sha256):
        with TemporaryFile(mode="w+b", dir=self.server.receipts.data_dir) as output:
            self.server.episode_review.write_archive(output, bundle_sha256=bundle_sha256)
            length = output.tell()
            output.seek(0)
            filename = f"ep01-review-{bundle_sha256[:12]}.zip"
            headers = (("Content-Disposition", f'attachment; filename="{filename}"'),)
            self.send_content_headers(HTTPStatus.OK, "application/zip", length, headers)
            try:
                copyfileobj(output, self.wfile, length=256 * 1024)
            except OSError:
                self.close_connection = True

    def job_dialogue(self, match):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            media = self.server.jobs.episode_dialogue(operation)
        except (ValueError, KeyError, TypeError):
            media = None
        except sqlite3.Error:
            self.send_storage_error()
            return
        if media is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "目前無法核對這組流程的配音。"})
            return
        try:
            self.send_review_media("audio/wav", media)
        except ConnectionError:
            pass

    def job_reference(self, match):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            media = self.server.jobs.episode_reference(operation, match[2])
        except (ValueError, KeyError, TypeError):
            media = None
        except sqlite3.Error:
            self.send_storage_error()
            return
        if media is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "目前無法核對這組流程的參考圖。"})
            return
        self.send_content(HTTPStatus.OK, *media)

    def job_local_artifact(self, match):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            attempt = str(OperationArgs(operation_id=match[2]).operation_id)
            artifact = self.server.jobs.local_artifact(operation, attempt)
        except ValueError:
            artifact = None
        except sqlite3.Error:
            self.send_storage_error()
            return
        if artifact is None:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "目前無法核對本機規劃檔。"})
            return
        self.send_content(HTTPStatus.OK, "application/json; charset=utf-8", artifact,
                          (("Content-Disposition", f'attachment; filename="{attempt}.json"'),))

    def job_progress(self, match):
        try:
            operation = str(OperationArgs(operation_id=match[1]).operation_id)
            self.send_json(HTTPStatus.OK, self.server.jobs.progress(operation))
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對製作流程原 ID。"})
        except sqlite3.Error:
            self.send_storage_error()

    def job_admission_preview(self, body):
        try:
            choices = JobChoices.model_validate_json(body).model_dump(mode="json")
            result = self.server.jobs.admit(None, **choices)
            result.pop("operation_id", None)
            self.send_json(HTTPStatus.OK, result)
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對模板、音軌與原合成 ID。"})
        except sqlite3.Error:
            self.send_storage_error()

    def jobs_request(self, path: str, body: bytes | None = None):
        try:
            match = JOB.fullmatch(path)
            mutation = JOB_MUTATION.fullmatch(path)
            if body is not None and mutation:
                operation = str(OperationArgs(operation_id=mutation[1]).operation_id)
                if mutation[2] == "move":
                    result = self.server.jobs.move(operation, JobMove.model_validate_json(body))
                else:
                    result = self.server.jobs.request_retry(operation, JobRetry.model_validate_json(body))
            elif match:
                operation = str(OperationArgs(operation_id=match[1]).operation_id)
                result = job_with_style_evidence(self.server.jobs, operation) if body is None else self.server.jobs.act(
                    operation, JobAction.model_validate_json(body),
                )
            elif body is None:
                result = self.server.jobs.list()
            else:
                data = JobAdmission.model_validate_json(body)
                result = self.server.jobs.admit(str(data.operation_id), str(data.template_id), source=data.source,
                                               dialogue_track_id=str(data.dialogue_track_id) if data.dialogue_track_id else None,
                                               verified_composition_id=str(data.verified_composition_id) if data.verified_composition_id else None,
                                               recompose=data.recompose,
                                               story_operation_id=str(data.story_operation_id) if data.story_operation_id else None,
                                               story_trial_shot=data.story_trial_shot,
                                               story_video_route=data.story_video_route)
            code = {
                "CONFLICT": HTTPStatus.CONFLICT, "CAPACITY": HTTPStatus.CONFLICT,
                "NOT_FOUND": HTTPStatus.NOT_FOUND, "INVALID_PLAN": HTTPStatus.UNPROCESSABLE_CONTENT,
                "REFERENCE_UNAVAILABLE": HTTPStatus.UNPROCESSABLE_CONTENT,
                "IMAGE_INPUT_UNAVAILABLE": HTTPStatus.UNPROCESSABLE_CONTENT,
                "COMPOSITION_BINDING_UNAVAILABLE": HTTPStatus.UNPROCESSABLE_CONTENT,
                "DIALOGUE_UNAVAILABLE": HTTPStatus.UNPROCESSABLE_CONTENT,
                "STORY_NOT_READY": HTTPStatus.UNPROCESSABLE_CONTENT,
                "STORY_EXECUTOR_PENDING": HTTPStatus.UNPROCESSABLE_CONTENT,
                "STALE": HTTPStatus.CONFLICT,
                "SOURCE_UNAVAILABLE": HTTPStatus.SERVICE_UNAVAILABLE,
            }.get(result.get("status"), HTTPStatus.OK)
            if body is not None and result.get("status") == "UNKNOWN":
                code = HTTPStatus.NOT_FOUND
            self.send_json(code, result)
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對佇列 ID 與狀態修訂。"})
        except sqlite3.Error:
            self.send_storage_error()

    def story_asset_media(self, value):
        try:
            operation = str(OperationArgs(operation_id=value).operation_id)
            media = self.server.story_production.media(operation)
            if media is not None:
                self.send_content(HTTPStatus.OK, *media)
                return
        except (ValueError, KeyError, TypeError):
            pass
        except sqlite3.Error:
            self.send_storage_error()
            return
        self.send_json(HTTPStatus.NOT_FOUND, {"message": "目前無法核對此素材。"})

    def control_center_overview_request(self, query):
        probe = (parse_qs(query).get("probe", ["0"])[0] == "1")
        repo_root = Path(__file__).resolve().parent
        payload = cc_build_overview(repo_root, self.server.receipts.data_dir, probe_ports=probe)
        self.send_json(HTTPStatus.OK, payload)

    def control_center_services_request(self, query):
        probe = (parse_qs(query).get("probe", ["0"])[0] == "1")
        self.send_json(HTTPStatus.OK, {"services": cc_service_registry(probe_ports=probe)})

    def control_center_logs_request(self, query):
        qs = parse_qs(query)
        raw_id = qs.get("id", [None])[0]
        if raw_id is None:
            raw_name = qs.get("name", ["studio.log"])[0]
            raw_id = {
                "studio.log": "studio",
                "host-admission.log": "host_admission",
                "auto-producer.log": "auto_producer",
            }.get(raw_name, "")
        try:
            self.send_json(HTTPStatus.OK, cc_read_service_log_by_id(self.server.receipts.data_dir, str(raw_id)))
        except ValueError:
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無效的日誌代碼。"})

    def auto_prod_create_request(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無效的 JSON 內容。"})
            return
        if not isinstance(payload, dict):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請求必須為 JSON 物件。"})
            return
        allow_paid = payload.get("allow_paid_apis", False)
        if type(allow_paid) is not bool:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "allow_paid_apis 必須為布林值。"})
            return
        data_dir = self.server.receipts.data_dir
        wid = str(payload.get("source_work_id") or "").strip()
        if wid:
            try:
                job = auto_import_queue(data_dir, wid, formal_db_path=data_dir / "receipts.sqlite3")
            except (ValueError, OSError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
                return
        else:
            title = str(payload.get("title") or "").strip()
            if not title:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請填寫產片任務標題。"})
                return
            execution_mode = str(payload.get("execution_mode") or "automated").strip()
            workflow_id = payload.get("workflow_id")
            workflow_version = payload.get("workflow_version")
            stage_routing = payload.get("stage_routing")
            if workflow_id is not None and not isinstance(workflow_id, str):
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "workflow_id 必須為字串。"})
                return
            if workflow_version is not None and type(workflow_version) is not int:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "workflow_version 必須為整數。"})
                return
            if stage_routing is not None and not isinstance(stage_routing, dict):
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "stage_routing 必須為物件。"})
                return
            try:
                job = auto_create_job(
                    data_dir,
                    title,
                    topic=str(payload.get("topic") or ""),
                    allow_paid_apis=allow_paid,
                    execution_mode=execution_mode,
                    workflow_id=workflow_id or None,
                    workflow_version=workflow_version,
                    stage_routing=stage_routing,
                )
            except (AutoStageError, ValueError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
                return
        self.send_json(HTTPStatus.OK, job)

    def auto_prod_action_request(self, job_id: str, action: str):
        """Auto-production control verbs for one job (A2 safe stage-boundary control).

        pause/request-pause: queued jobs pause immediately; a live runner records the
            request and pauses after the current stage (202 + control.pending), so a
            running job is never refused with LEASE_HELD on this normal path.
        cancel: same cooperative boundary for a live runner, then CANCELLED with every
            completed artifact/receipt kept; 409 only for a finished job.
        resume: PAUSED/FAILED -> QUEUED (continues from the persisted stage); a pending
            pause on a live runner is revoked in place; a pending cancel is irreversible.
        retry: unchanged, requires no live lease.
        409 is returned only for a genuinely conflicting state (LEASE_HELD/STATE_CONFLICT).
        """
        data_dir = self.server.receipts.data_dir
        try:
            if action in ("pause", "request-pause"):
                result = auto_pause_job(data_dir, job_id)
            elif action == "cancel":
                result = auto_cancel_job(data_dir, job_id)
            elif action == "resume":
                result = auto_resume_job(data_dir, job_id)
            elif action == "retry":
                result = auto_retry_job(data_dir, job_id)
            else:
                job = auto_get_job(data_dir, job_id)
                if job is None:
                    self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此產片任務。"})
                    return
                # An explicit human run is also the recovery entry for a job whose
                # runner died: only an actually live lease blocks it, otherwise the
                # runner reclaims the expired lease and continues from the persisted
                # stage. The claim itself stays CAS-checked in run_job.
                if job.get("status") == "RUNNING" and auto_lease_live(job.get("lease_until")):
                    self.send_json(HTTPStatus.CONFLICT, {
                        "status": "CONFLICT", "code": "LEASE_HELD",
                        "message": "此產片任務的執行租約仍由 runner 持有；請稍後再試，或先暫停／取消。",
                    })
                    return
                with self.server._auto_prod_lock:
                    if job_id in self.server._auto_prod_active:
                        self.send_json(HTTPStatus.CONFLICT, {"message": "此產片任務已在背景執行中，請勿重複送出。"})
                        return
                    self.server._auto_prod_active.add(job_id)

                def _run_guarded() -> None:
                    try:
                        auto_run_job(data_dir, job_id, formal_db_path=data_dir / "receipts.sqlite3",
                                     allow_resume_running=True)
                    finally:
                        with self.server._auto_prod_lock:
                            self.server._auto_prod_active.discard(job_id)

                threading.Thread(target=_run_guarded, daemon=True).start()
                self.send_json(HTTPStatus.ACCEPTED, job)
                return
        except KeyError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此產片任務。"})
            return
        except AutoStageError as exc:
            if exc.reason_code not in ("LEASE_HELD", "STATE_CONFLICT"):
                raise
            self.send_json(HTTPStatus.CONFLICT, {"status": "CONFLICT", "code": exc.reason_code,
                                                 "message": str(exc)})
            return
        pending = bool((result.get("control") or {}).get("pending"))
        self.send_json(HTTPStatus.ACCEPTED if pending else HTTPStatus.OK, result)

    def auto_prod_artifacts_request(self, job_id: str):
        try:
            payload = auto_list_artifacts(self.server.receipts.data_dir, job_id)
        except KeyError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此產片任務。"})
            return
        except (OSError, ValueError, TypeError, sqlite3.Error):
            self.send_storage_error()
            return
        self.send_json(HTTPStatus.OK, payload)

    def auto_prod_artifact_action_request(self, job_id: str, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無效的 JSON 內容。"})
            return
        if not isinstance(payload, dict):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請求必須為 JSON 物件。"})
            return
        action = payload.get("action")
        if action not in AUTO_ARTIFACT_ACTIONS:
            self.send_json(
                HTTPStatus.UNPROCESSABLE_CONTENT,
                {"message": "action 必須是 lock、unlock、adopt、reject 或 select。"},
            )
            return
        artifact_id = payload.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id.strip() or len(artifact_id) > 80:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "artifact_id 必須是有效的產物代碼。"})
            return
        expected_revision = payload.get("expected_revision")
        if type(expected_revision) is not int or expected_revision < 0:
            self.send_json(
                HTTPStatus.UNPROCESSABLE_CONTENT,
                {"message": "expected_revision 必須是非負整數；請先讀取產物目前 revision，衝突時會回目前 revision。"},
            )
            return
        try:
            result = auto_artifact_action(
                self.server.receipts.data_dir,
                job_id,
                action=action,
                artifact_id=artifact_id.strip(),
                expected_revision=expected_revision,
            )
        except KeyError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此產片任務或產物。"})
            return
        except AutoArtifactConflict as exc:
            conflict = {"status": "CONFLICT", "code": exc.reason_code, "message": exc.message,
                        "artifact_id": exc.artifact_id}
            if exc.current_revision is not None:
                conflict["current_revision"] = exc.current_revision
                conflict["expected_revision"] = exc.expected_revision
            self.send_json(HTTPStatus.CONFLICT, conflict)
            return
        except AutoStageError as exc:
            if exc.reason_code != "LEASE_HELD":
                raise
            self.send_json(HTTPStatus.CONFLICT, {"status": "CONFLICT", "code": "LEASE_HELD",
                                                 "message": str(exc)})
            return
        except (ValueError, TypeError) as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        except sqlite3.Error:
            self.send_storage_error()
            return
        self.send_json(HTTPStatus.OK, result)

    def auto_prod_media_request(self, job_id: str, query: str = ""):
        job = auto_get_job(self.server.receipts.data_dir, job_id)
        if job is None or not job.get("output_mp4") or not job.get("output_sha256"):
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "尚未產生可下載成片。"})
            return
        delivery_root = (Path(job["workspace_dir"]) / "delivery").resolve()
        mp4 = Path(job["output_mp4"]).resolve()
        if not mp4.is_relative_to(delivery_root) or not mp4.is_file():
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "成片檔案不在核准工作區或不存在。"})
            return
        try:
            with mp4.open("rb") as fh:
                digest = sha256()
                while chunk := fh.read(1024 * 1024):
                    digest.update(chunk)
                if digest.hexdigest() != job["output_sha256"]:
                    self.send_json(HTTPStatus.CONFLICT, {"message": "成片檔案雜湊校驗失敗。"})
                    return

                total = os.fstat(fh.fileno()).st_size
                preview = parse_qs(query).get("preview", ["0"])[0] == "1"
                disp = f'inline; filename="ls5-{job_id[:8]}.mp4"' if preview else f'attachment; filename="ls5-{job_id[:8]}.mp4"'
                range_hdr = self.headers.get("Range")
                start, end = 0, max(0, total - 1)
                status = HTTPStatus.OK
                if range_hdr:
                    m = re.fullmatch(r"bytes=(\d+)-(\d*)", range_hdr.strip())
                    if not m or total == 0:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    start = int(m[1])
                    end = int(m[2]) if m[2] else total - 1
                    if start >= total or end < start or end >= total:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    status = HTTPStatus.PARTIAL_CONTENT

                length = 0 if total == 0 else (end - start + 1)
                self.send_response(status)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Disposition", disp)
                self.send_header("Content-Length", str(length))
                if status == HTTPStatus.PARTIAL_CONTENT:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.end_headers()

                remaining = length
                fh.seek(start)
                try:
                    while remaining > 0:
                        chunk = fh.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    return
        except OSError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "無法讀取成片檔案。"})
            return

    def yoko_package_request(self, path):
        from development.yoko_handoff import write_zip

        with TemporaryFile(mode="w+b", dir=self.server.receipts.data_dir) as package:
            try:
                value = path.removeprefix(STORY_PRODUCTION_PATH + "/").removesuffix("/yoko-package")
                operation = str(OperationArgs(operation_id=value).operation_id)
                write_zip(self.server.receipts.data_dir / "receipts.sqlite3", operation, package)
            except (OSError, ValueError, KeyError, TypeError):
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請選擇仍有效的已採用故事。"})
                return
            except sqlite3.Error:
                self.send_storage_error()
                return
            try:
                self.send_content_headers(HTTPStatus.OK, "application/zip", package.tell(),
                                          (("Content-Disposition", f'attachment; filename="ls4-yoko-{operation}.zip"'),))
                package.seek(0)
                while chunk := package.read(64 * 1024):
                    self.wfile.write(chunk)
            except (ConnectionError, TimeoutError):
                pass

    def story_production_request(self, path, body=None):
        try:
            if body is not None:
                if path.endswith("/adopt"):
                    upload, candidate = self.story_candidate_upload(body)
                    result = self.server.story_production.save(upload, candidate=candidate)
                else:
                    result = self.server.story_production.save(StoryAssetUpload.model_validate_json(body))
            else:
                operation = str(OperationArgs(operation_id=path.rsplit("/", 1)[1]).operation_id)
                if path.startswith(STORY_PRODUCTION_PATH + "/"):
                    result = self.server.story_production.preview(operation)
                    if result["status"] == "STORY_PREFLIGHT":
                        result["candidates"] = self.server.comfy_references.recent_story(operation)
                else:
                    result = self.server.story_production.get(operation)
            status = {"STALE": HTTPStatus.CONFLICT, "CONFLICT": HTTPStatus.CONFLICT,
                      "NOT_FOUND": HTTPStatus.NOT_FOUND, "INVALID_SLOT": HTTPStatus.UNPROCESSABLE_CONTENT}
            self.send_json(status.get(result["status"], HTTPStatus.OK), result)
        except (OSError, ValueError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對故事操作 ID、素材格式及使用權。"})
        except sqlite3.Error:
            self.send_storage_error()

    def story_cut_request(self, path, body=None):
        try:
            if body is None:
                value = path.removeprefix(STORY_CUT_PATH + "/")
                result = self.server.story_cuts.get(str(OperationArgs(operation_id=value).operation_id))
            else:
                result = self.server.story_cuts.save(SaveCut.model_validate_json(body))
            statuses = {"STALE": HTTPStatus.CONFLICT, "STALE_CUT": HTTPStatus.CONFLICT,
                        "CONFLICT": HTTPStatus.CONFLICT, "NOT_FOUND": HTTPStatus.NOT_FOUND,
                        "INVALID_SELECTION": HTTPStatus.UNPROCESSABLE_CONTENT}
            self.send_json(statuses.get(result["status"], HTTPStatus.OK), result)
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對選片操作 ID 和鏡號。"})
        except (OSError, sqlite3.Error, KeyError, TypeError):
            self.send_storage_error()

    def bound_story_review(self, operation):
        receipt = read_story_review(self.server.receipts.data_dir, operation)
        cut = self.server.story_cuts.get(receipt["cut_operation_id"])
        preflight = cut.get("preflight", {})
        bound = ("story_operation_id", "story_sha256", "frames", "fps", "aspect_ratio", "shots")
        if preflight.get("status") != "CUT_READY" or any(receipt[key] != preflight[key] for key in bound):
            raise ValueError("Review does not match its frozen cut")
        return receipt

    def verify_story_review_for_acceptance(self, operation, digest):
        receipt = self.bound_story_review(operation)
        if digest_json(receipt) != digest:
            raise ValueError("Review bundle changed")
        for name in receipt["files"]:
            read_story_review_file(self.server.receipts.data_dir, operation, name, receipt=receipt)
        return receipt

    def launch_review_vlc(self, body):
        try:
            request = json.loads(body)
            if not isinstance(request, dict):
                raise ValueError("Expected a review identity")
            source = request.get("source")
            expected = {"source", "bundle_sha256"}
            if source == "story":
                expected.add("operation_id")
            if source not in {"story", "episode"} or set(request) != expected:
                raise ValueError("Unexpected review fields")
            bundle = request["bundle_sha256"]
            if not isinstance(bundle, str) or not re.fullmatch(r"[a-f0-9]{64}", bundle):
                raise ValueError("Invalid review bundle")
        except (ValueError, TypeError, KeyError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對作品版本。"})
            return
        try:
            executable = find_vlc()
        except OSError:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到本機 VLC。可從工作室下載 MP4，再用播放器開啟。"})
            return
        try:
            data = self.server.receipts.data_dir
            if source == "episode":
                review = self.server.episode_review
                receipt = review.manifest()
                if digest_json(receipt) != bundle:
                    raise ValueError("The displayed review changed")
                try:
                    phone_variant(data, receipt)
                    name = PHONE_NAME
                except (OSError, ValueError, KeyError, TypeError):
                    review.read(MP4_NAME, receipt)
                    name = MP4_NAME
                path = REVIEW_MEDIA + name
            else:
                operation = str(OperationArgs(operation_id=request["operation_id"]).operation_id)
                receipt = self.bound_story_review(operation)
                if digest_json(receipt) != bundle:
                    raise ValueError("The displayed review changed")
                name = self.verified_story_vlc_name(data, operation, receipt)
                path = f"{STORY_REVIEW_PATH}/{operation}/{name}"
        except (OSError, ValueError, KeyError, TypeError):
            self.send_json(HTTPStatus.CONFLICT, {"message": "作品版本已變更或影片無法核對，請重新查詢審片包。"})
            return
        except sqlite3.Error:
            self.send_storage_error()
            return
        try:
            open_vlc(executable, f"{self.server.origin}{path}?bundle={bundle}")
        except OSError:
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "無法啟動 VLC，可先下載 MP4。"})
            return
        self.send_json(HTTPStatus.OK, {"status": "VLC_OPENED"})

    def verified_story_vlc_name(self, data, operation, receipt):
        names = (STORY_VIDEO_NAME,) if receipt.get("caption_style") == "white-v1" else (
            STORY_PHONE_NAME, STORY_VIDEO_NAME)
        for name in names:
            try:
                file, digest, size = story_video_file(data, operation, name, receipt)
                with self.server.story_streams.open(file, digest, MAX_VIDEO_BYTES, expected_size=size, mp4=True):
                    return name
            except (OSError, ValueError, KeyError, TypeError):
                if name == STORY_VIDEO_NAME:
                    raise

    def story_review_request(self, path, query):
        try:
            value, _, name = path.removeprefix(STORY_REVIEW_PATH + "/").partition("/")
            operation = str(OperationArgs(operation_id=value).operation_id)
            data = self.server.receipts.data_dir
            receipt = self.bound_story_review(operation)
            digest = digest_json(receipt)
            params = parse_qs(query, max_num_fields=2, strict_parsing=True)
            supplied = params.get("bundle")
            if supplied is not None and supplied != [digest]:
                raise ValueError("Review bundle changed")
            if not name:
                self.send_json(HTTPStatus.OK, receipt)
                return
            if name == "repair":
                if set(params) - {"bundle", "vision"} or len(params.get("vision", ())) > 1:
                    raise ValueError("Invalid repair query")
                args = RepairQuery.model_validate_json(json.dumps({"review_operation_id": operation,
                                                     "vision_operation_id": params.get("vision", [None])[0]}))
                self.send_json(HTTPStatus.OK, repair(data, operation,
                               str(args.vision_operation_id) if args.vision_operation_id else None))
                return
            if name == "checks":
                latest = self.server.story_human_reviews.current(operation, digest)
                try:
                    phone_available = read_story_phone(data, receipt, check_only=True)
                except (OSError, ValueError, KeyError, TypeError):
                    phone_available = False
                self.send_json(HTTPStatus.OK, {
                    "bundle_sha256": digest, "latest": latest, "receipt": receipt,
                    "phone_available": phone_available,
                })
                return
            if supplied is None:
                raise ValueError("Review media requires a bundle version")
            headers = (("Content-Disposition", f'attachment; filename="{name}"'),) if params.get("download") == ["1"] else ()
            if name in (STORY_VIDEO_NAME, STORY_PHONE_NAME):
                path, expected_digest, expected_size = story_video_file(data, operation, name, receipt)
                streaming = False
                try:
                    with self.server.story_streams.open(path, expected_digest, MAX_VIDEO_BYTES,
                                                        expected_size=expected_size,
                                                        mp4=name == STORY_PHONE_NAME) as (file, total):
                        streaming = True
                        self.send_review_video(file, total, headers)
                except OSError:
                    if not streaming:
                        raise
                    self.close_connection = True
                return
            mime, body = read_story_review_file(data, operation, name, receipt=receipt)
            self.send_review_media(mime, body, headers)
        except (OSError, ValueError, KeyError, TypeError):
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "查不到這筆審片收據或無法核對原檔。"})
        except sqlite3.Error:
            self.send_storage_error()

    def story_human_review_request(self, path, body=None):
        try:
            if body is None:
                value = path.removeprefix(STORY_HUMAN_REVIEW_PATH + "/")
                result = self.server.story_human_reviews.get(str(OperationArgs(operation_id=value).operation_id))
            else:
                request = SaveStoryHumanReview.model_validate_json(body)
                result = self.server.story_human_reviews.save(request, self.verify_story_review_for_acceptance)
            status = HTTPStatus.CONFLICT if result["status"] == "CONFLICT" else HTTPStatus.OK
            self.send_json(status, result)
        except (OSError, ValueError, KeyError, TypeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對審片版本、檔案及看片紀錄。"})
        except sqlite3.Error:
            self.send_storage_error()

    def story_candidate_upload(self, body):
        choice = StoryCandidateAdoption.model_validate_json(body)
        identifier = str(choice.candidate_id)
        receipt, media = self.server.comfy_references.reviewed_bytes(identifier)
        approval = receipt["approval"]
        if approval.get("story_operation_id") != str(choice.story_operation_id):
            raise ValueError("Candidate belongs to a different story source")
        upload = StoryAssetUpload.model_validate_json(json.dumps({
            **choice.model_dump(mode="json", exclude={"candidate_id"}),
            "slot": approval["slot"], "content": b64encode(media).decode("ascii"),
            "generation": {"engine": "Comfy", "evidence": "Comfy prompt " + identifier},
        }))
        return upload, receipt

    def read_workflows(self, path: str):
        try:
            if path == "/api/workflows":
                result = self.server.workflows.list()
            else:
                value = path.removeprefix("/api/workflows/")
                operation_id = str(OperationArgs(operation_id=value).operation_id)
                result = self.server.workflows.get(operation_id)
            self.send_json(HTTPStatus.OK, result)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對模板 ID。"})
        except (sqlite3.Error, json.JSONDecodeError):
            self.send_storage_error()

    def write_workflow(self, body: bytes):
        try:
            if self.path == "/api/workflow/validate":
                workflow = Workflow.model_validate_json(body)
                result = {**validate_workflow(workflow), "workflow": workflow.model_dump(mode="json")}
                if workflow.style is not None:
                    result["style_preview"] = {
                        "general": freeze_workflow_style(workflow.style, workflow.nodes, locked_source=False),
                        "first_episode": freeze_workflow_style(workflow.style, workflow.nodes, locked_source=True),
                    }
                self.send_json(HTTPStatus.OK, result)
                return
            args = SaveWorkflow.model_validate_json(body)
            if args.workflow.story_draft is None:
                validation = validate_workflow(args.workflow)
                if validation["errors"]:
                    self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {
                        "message": "請先修正流程連線。", **validation,
                    })
                    return
            result = self.server.workflows.save(args)
            status = {
                "CONFLICT": HTTPStatus.CONFLICT, "STALE": HTTPStatus.CONFLICT,
                "INVALID_DRAFT": HTTPStatus.UNPROCESSABLE_CONTENT,
            }.get(result["status"], HTTPStatus.OK)
            self.send_json(status, result)
        except (ValueError, UnicodeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "流程格式不符或超出欄位上限。"})
        except sqlite3.Error:
            self.send_storage_error()

    def save_ui_settings(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無法確認請求內容。"})
            return
        if not isinstance(payload, dict) or "language" not in payload \
                or set(payload) - {"language"}:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對語言設定。"})
            return
        language = payload.get("language")
        if language is not None and not i18n.is_supported(language):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對語言設定。"})
            return
        try:
            self.server.provider_settings.set_language(language)
        except sqlite3.Error:
            self.send_storage_error()
            return
        self.server.language = language
        self.send_json(HTTPStatus.OK, self.ui_settings_state())

    def save_provider_settings(self, body: bytes):
        try:
            change = ProviderUpdate.model_validate_json(body)
            result = self.server.provider_settings.update(change)
        except GeminiBillingConfirmationRequired:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {
                "message": "請保存 Gemini API Key，並確認 Google AI Studio 專案已啟用付費計費。",
            })
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對費用上限與 API Key 欄位。"})
        except SettingsConflict:
            self.send_json(HTTPStatus.CONFLICT, {"message": "另一個分頁已更新設定。請重載後調整。"})
        except (sqlite3.Error, KeyStorageError):
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"message": "暫時無法安全保存服務設定。請重開核對。"})
        else:
            self.send_json(HTTPStatus.OK, result)

    def do_PUT(self):
        if not self.check_local(write=True) or not self.check_data_root():
            return
        if self.path not in {GEMINI_ADAPTERS_CONFIG_PATH, YT_PUB_CONFIG_PATH, MANAGED_SCHED_CONFIG_PATH, MANAGED_SCHED_CHANNELS_PATH, ADAPTIVE_QUOTAS_PATH, UI_SETTINGS_PATH}:
            self.send_json(HTTPStatus.NOT_FOUND, {"message": "找不到此操作。"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "無法確認請求大小。"})
            return
        length = int(lengths[0])
        if length > 24_000:
            self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"message": "資料超過上限，請縮小後重試。"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"message": "請用工作室表單保存。"})
            return
        try:
            body = self.rfile.read(length)
        except TimeoutError:
            body = b""
        if len(body) != length:
            self.send_json(HTTPStatus.BAD_REQUEST, {"message": "請求傳送中斷，未保存本次資料。"})
            return
        if self.path == UI_SETTINGS_PATH:
            self.save_ui_settings(body)
            return
        if self.path == YT_PUB_CONFIG_PATH:
            self.save_yt_publisher_config(body)
            return
        if self.path == MANAGED_SCHED_CONFIG_PATH:
            try:
                saved = ms_save_config(self.server.receipts.data_dir, json.loads(body.decode("utf-8")))
                self.send_json(HTTPStatus.OK, {"status": "SAVED", "config": saved})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == MANAGED_SCHED_CHANNELS_PATH:
            try:
                saved = ms_upsert_channel(self.server.receipts.data_dir, json.loads(body.decode("utf-8")))
                self.send_json(HTTPStatus.OK, {"status": "SAVED", "channel": saved})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        if self.path == ADAPTIVE_QUOTAS_PATH:
            try:
                payload = json.loads(body.decode("utf-8"))
                updated = []
                for plat, cfg in (payload.get("platforms") or {}).items():
                    updated.append(
                        ar_set_platform_quota(
                            self.server.receipts.data_dir,
                            plat,
                            float(cfg.get("daily_limit", 0.0)),
                            auto_cloud_enabled=cfg.get("auto_cloud_enabled"),
                        )
                    )
                self.send_json(HTTPStatus.OK, {"status": "SAVED", "updated": updated, "summary": ar_get_dashboard_summary(self.server.receipts.data_dir)})
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.save_gemini_adapters_config(body)

    def managed_schedule_action_request(self, body: bytes):
        data_dir = self.server.receipts.data_dir
        try:
            payload = json.loads(body.decode("utf-8"))
            act = str((payload if isinstance(payload, dict) else {}).get("action") or "")
            if act == "pause":
                self.send_json(HTTPStatus.OK, {"config": ms_save_config(data_dir, {"paused": True})})
            elif act == "resume":
                self.send_json(HTTPStatus.OK, {"config": ms_save_config(data_dir, {"paused": False})})
            elif act == "skip_hibernate":
                self.send_json(HTTPStatus.OK, {"config": ms_save_config(data_dir, {"skip_tonight_hibernate": True})})
            elif act == "pre_hibernate":
                self.send_json(HTTPStatus.OK, ms_pre_hibernate(data_dir))
            elif act == "wake_resume":
                self.send_json(HTTPStatus.OK, ms_wake_resume(data_dir))
            else:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": f"Unknown schedule action: {act}"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})

    def save_yt_publisher_config(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
            saved = yt_save_config(self.server.receipts.data_dir, payload)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, {"status": "SAVED", "config": saved})

    def save_gemini_adapters_config(self, body: bytes):
        try:
            cfg = GeminiPreproductionConfig.model_validate_json(body)
            saved = GeminiMediaConfigStore(self.server.receipts.data_dir).save(cfg)
        except (ValueError, ValidationError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對 Gemini 轉接器設定欄位。"})
            return
        self.send_json(HTTPStatus.OK, {"status": "SAVED", "config": saved.model_dump(mode="json")})

    def plugins_request(self, query: str = ""):
        """Installed plugins plus the additive last_outcome/effect evidence view.

        P3 (additive): every row keeps its historical shape and gains last_outcome (the
        plugin state's last recorded dispatch outcome) and effect (from an existing run's
        ls5-plugin-effectiveness-v1 ledger). The optional read-only run_dir query parameter
        names that run; without it every effect is an explicit unknown. Nothing here writes
        plugin state just to cache UI data.
        """
        params = parse_qs(query) if query else {}
        run_dir = str((params.get("run_dir") or [""])[0] or "").strip()
        try:
            rows = plugin_registry.list_plugins(self.server.receipts.data_dir)
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        ledger = None
        source = None
        if run_dir:
            ledger, source = plugin_effects.load_run_ledger(Path(run_dir))
        payload = plugin_effects.attach_plugin_effects(rows, ledger, source=source)
        # P5 additive rows: the catalog/stage-table use view for the plugin centre. It only
        # reports wired capabilities/roles/stages; effect evidence stays owned by P3 above.
        for row in payload["plugins"]:
            row["uses"] = capability_catalog.plugin_usage(row.get("capabilities") or [])
        self.send_json(HTTPStatus.OK, {"schema": "ls5-plugins/1",
                                       "plugins": payload["plugins"],
                                       "effects": payload["effects"]})

    def plugins_deploy_request(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise plugin_registry.PluginError("payload must be an object")
            sources = [Path(item) for item in payload.get("sources") or []]
            ids = [str(item) for item in payload.get("ids") or []]
            index_path = self.server.receipts.data_dir / "plugin-index.json"
            result = plugin_registry.deploy(
                self.server.receipts.data_dir, sources=sources, ids=ids,
                index_path=index_path if ids else None)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對插件操作內容。"})
            return
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, result)

    def plugins_upload_request(self, body: bytes):
        if len(body) > 64 * 1024 * 1024:
            self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"message": "插件檔過大。"})
            return
        import tempfile
        directory = Path(tempfile.mkdtemp(prefix="ls5-plugin-upload-"))
        try:
            archive = directory / "plugin.zip"
            archive.write_bytes(body)
            result = plugin_registry.deploy(self.server.receipts.data_dir, sources=[archive])
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        finally:
            import shutil
            shutil.rmtree(directory, ignore_errors=True)
        self.send_json(HTTPStatus.OK, result)

    def plugins_run_request(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
            plugin_id = payload.get("id")
            request = payload.get("request") or {}
            if not isinstance(plugin_id, str) or not isinstance(request, dict):
                raise plugin_registry.PluginError("id and request are required")
            result = plugin_registry.run(self.server.receipts.data_dir, plugin_id, request)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對插件操作內容。"})
            return
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        except Exception as exc:  # host failures are classified, never crash the server
            failure = getattr(exc, "failure", "protocol_error")
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT,
                           {"message": str(exc), "failure": failure})
            return
        self.send_json(HTTPStatus.OK, {"ok": True, "plugin": plugin_id, "result": result})

    def plugins_resolve_request(self, query: str):
        params = parse_qs(query)
        capability = params.get("capability", [""])[0]
        if not capability:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對插件操作內容。"})
            return
        try:
            plugin = plugin_registry.select_plugin(self.server.receipts.data_dir, capability)
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, {"capability": capability, "plugin": plugin})

    def plugins_recommend_request(self, query: str):
        """Read-only recommendation over the current local plugin evidence.

        This is a thin wrapper over the existing production/plugin_recommend.py engine (no
        second recommender): installed enabled rows, the trusted local index and the shared
        capability catalog are read, retired/incompatible entries are already refused by the
        engine's P1 gate, and nothing is installed, enabled or written. The default intent is
        local production because that is the plugin centre's main use case; mode/quality/needs
        can be narrowed by query.
        """
        params = parse_qs(query) if query else {}
        mode = str((params.get("mode") or ["local"])[0] or "local").strip()
        quality = str((params.get("quality") or ["standard"])[0] or "standard").strip()
        needs = [word.strip() for chunk in params.get("needs") or []
                 for word in str(chunk).split(",") if word.strip()]
        intent = {"mode": mode, "quality": quality,
                  "needs": needs or ["local-production"]}
        data_dir = self.server.receipts.data_dir
        try:
            rows = plugin_registry.list_plugins(data_dir)
            index_path = data_dir / "plugin-index.json"
            index_entries = (plugin_registry.load_index(index_path)
                             if index_path.is_file() else [])
            result = plugin_recommend.recommend(
                intent, hardware=None, installed=[row for row in rows if row.get("enabled")],
                catalog=capability_catalog.catalog(), index_entries=index_entries)
        except plugin_recommend.RecommendError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對插件操作內容。"})
            return
        except (plugin_registry.PluginError, OSError) as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, {"schema": "ls5-plugin-recommend-view/1",
                                       "intent": intent, **result})

    def resources_request(self, query: str):
        params = parse_qs(query)
        try:
            document = resource_library.cached_library()
            page = resource_library.library_page(
                document, params.get("q", [""])[0],
                limit=int(params.get("limit", [str(resource_library.LIBRARY_LIMIT)])[0]),
                offset=int(params.get("offset", ["0"])[0]))
        except (ValueError, OSError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對資源查詢條件。"})
            return
        self.send_json(HTTPStatus.OK, {
            "schema": document["schema"],
            "scope": document["scope"],
            "roots": document["roots"],
            "count": page["total"],
            "total": page["total"],
            "limit": page["limit"],
            "offset": page["offset"],
            "truncated": document["truncated"],
            "entries": page["entries"],
        })

    def plugins_index_request(self):
        index_path = self.server.receipts.data_dir / "plugin-index.json"
        try:
            entries = plugin_registry.load_index(index_path) if index_path.is_file() else []
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, {"schema": "ls5-plugin-index-view/1",
                                       "path": str(index_path), "entries": entries})

    def plugins_action_request(self, body: bytes):
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對插件操作內容。"})
            return
        action = payload.get("action") if isinstance(payload, dict) else None
        data_dir = self.server.receipts.data_dir
        try:
            if action == "install":
                source = payload.get("source")
                if not isinstance(source, str) or not source.strip():
                    raise plugin_registry.PluginError("source is required")
                result = plugin_registry.install(data_dir, Path(source))
            elif action in {"enable", "disable"}:
                result = plugin_registry.set_enabled(data_dir, str(payload.get("id")), action == "enable")
            elif action == "remove":
                result = plugin_registry.remove(data_dir, str(payload.get("id")))
            elif action == "rollback":
                result = plugin_registry.rollback(data_dir, str(payload.get("id")))
            elif action == "update":
                plugin_id = payload.get("id")
                if not isinstance(plugin_id, str) or not plugin_id:
                    raise plugin_registry.PluginError("id is required")
                result = plugin_registry.update_plugin(
                    data_dir, plugin_id=plugin_id,
                    index_path=data_dir / "plugin-index.json")
            elif action == "install-index":
                plugin_id = payload.get("id")
                if not isinstance(plugin_id, str):
                    raise plugin_registry.PluginError("id is required")
                result = plugin_registry.install_from_index(
                    data_dir, data_dir / "plugin-index.json", plugin_id)
            elif action == "control":
                result = plugin_registry.control(
                    data_dir, str(payload.get("id")),
                    locked=payload.get("locked"), priority=payload.get("priority"),
                    mode=payload.get("mode"), locked_settings=payload.get("locked_settings"))
            elif action == "configure":
                values = payload.get("values")
                if not isinstance(values, dict):
                    raise plugin_registry.PluginError("values must be an object")
                result = plugin_registry.configure(data_dir, str(payload.get("id")), values,
                                                   force=payload.get("force") is True)
            else:
                self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "不支援的插件操作。"})
                return
        except plugin_registry.PluginError as exc:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": str(exc)})
            return
        self.send_json(HTTPStatus.OK, {"ok": True, **result})

    def onboarding_state_request(self):
        try:
            self.send_json(HTTPStatus.OK, self.server.onboarding.payload())
        except sqlite3.Error:
            self.send_storage_error()

    def onboarding_recommendation_request(self, query: str):
        params = parse_qs(query)
        try:
            self.send_json(HTTPStatus.OK, self.server.onboarding.recommendation(
                params.get("mode", ["local"])[0], params.get("quality", ["standard"])[0]))
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對使用方式。"})
        except sqlite3.Error:
            self.send_storage_error()

    def onboarding_confirm_request(self, body: bytes):
        try:
            change = OnboardingConfirm.model_validate_json(body)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對使用方式與確認內容。"})
            return
        try:
            self.send_json(HTTPStatus.OK, self.server.onboarding.confirm(change))
        except sqlite3.Error:
            self.send_storage_error()

    def onboarding_progress_request(self, body: bytes):
        try:
            change = OnboardingProgress.model_validate_json(body)
        except ValidationError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對進度更新內容。"})
            return
        try:
            self.send_json(HTTPStatus.OK, self.server.onboarding.update(change))
        except ValueError:
            self.send_json(HTTPStatus.UNPROCESSABLE_CONTENT, {"message": "請核對進度更新內容。"})
        except sqlite3.Error:
            self.send_storage_error()

    def send_storage_error(self):
        self.send_json(HTTPStatus.SERVICE_UNAVAILABLE,
                       {"message": "暫時無法存取收據。請保留原操作 ID 並重新查詢。"})


def main() -> None:
    parser = argparse.ArgumentParser(description="拍板")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir", type=Path, default=story_data_root(DEFAULT_DATA_DIR))
    parser.add_argument("--yoko-workspace", type=Path, action="append", default=[],
                        help="只接收指定洋子工作區內已核准的本機交付清單")
    parser.add_argument("--yoko-production-workspace", nargs=2, metavar=("WORKSPACE", "PROFILE"),
                        action="append", default=[], type=Path, help="已確認分集與本機 Comfy 核准設定")
    parser.add_argument("--vision-refinement-cpu", action="store_true", help="條件式識圖複驗使用 CPU")
    frontend = parser.add_mutually_exclusive_group()
    frontend.add_argument("--open", action="store_true", help="啟動後開啟瀏覽器")
    frontend.add_argument("--api-only", action="store_true", help="只啟用後端 API 與產物端點")
    args = parser.parse_args()
    with StudioServer(studio_port() if args.port is None else args.port, Receipts.open(args.data_dir), api_only=args.api_only,
                      vision_refinement_cpu=args.vision_refinement_cpu) as server:
        server.preflight = Preflight(args.yoko_production_workspace)
        try:
            mailboxes = [YokoMailbox(directory, server.story_finishes) for directory in args.yoko_workspace]
            mailboxes.extend(ProductionMailbox(directory, server.story_runs, profile)
                             for directory, profile in args.yoko_production_workspace)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        stop = threading.Event()
        reconciler = threading.Thread(target=run_reconciliation, args=(server.jobs, server.gpu_guard, stop), daemon=True)
        reconciler.start()
        threading.Thread(target=run_image_reconciliation, args=(server.image_dispatch, stop), daemon=True).start()
        vision_reconciler = threading.Thread(target=server.vision_batches.run_reconciliation,
                                             args=(stop,), daemon=True)
        vision_reconciler.start()
        threading.Thread(target=server.daily_production.run, args=(stop,), daemon=True).start()
        finisher = threading.Thread(target=server.story_finishes.run, args=(stop,),
                                    kwargs={"queue": server.story_runs.queue}, daemon=True)
        finisher.start()
        producer = threading.Thread(target=server.story_runs.run, args=(stop,), daemon=True)
        producer.start()
        server.story_queue_worker = threading.Thread(target=server.story_runs.queue.run,
                                                     args=(server.story_runs, stop), daemon=True)
        server.story_queue_worker.start()
        handoffs = [threading.Thread(target=mailbox.run, args=(stop,), daemon=True) for mailbox in mailboxes]
        for handoff in handoffs:
            handoff.start()
        planner = threading.Thread(target=run_episode_planning, args=(server.jobs, stop), daemon=True)
        planner.start()
        composer = threading.Thread(target=run_composition_worker, args=(server.episode_composes, stop), daemon=True)
        composer.start()
        print(server.origin, flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(server.origin,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            reconciler.join(1)
            vision_reconciler.join(1)
            finisher.join(1)
            for handoff in handoffs:
                handoff.join(1)
            planner.join(1)
            composer.join(1)


if __name__ == "__main__":
    main()
