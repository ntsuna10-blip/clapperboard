"""Studio 「產片預檢」: the read-only half of `adopt`, run only on episodes the server was started with."""
from hashlib import sha256
from pathlib import Path
import re
from uuid import UUID

from production.story_queue import MANIFEST, check_admission

GENERIC_STAGE_REASON = ("UNRECOGNIZED", "此階段被阻擋，原因未列入公開清單，請查本機診斷。")
SKIPPED_STAGE_REASON = ("STAGE_SKIPPED", "前一步未通過")
STAGE_PUBLIC_REASONS = {
    "洋子分集目錄": ("INVALID_WORKSPACE", "洋子分集須為一般本機目錄，請核對啟動綁定目錄。"),
    "05 正式劇本": ("MISSING_CONFIRMED_SCRIPT", "缺少或無法讀取 05 正式劇本，請先確認劇本定稿。"),
    "09 鏡頭表": ("MISSING_CONFIRMED_PLAN", "缺少或無法讀取 09 鏡頭表，請先確認鏡頭表定稿。"),
    "採用清單與台詞": ("MISSING_OR_INVALID_MANIFEST", "缺少或無法驗證採用清單（ls5/queue.json），請補齊後重跑檢查。"),
    "核准製片配方": ("INVALID_PROFILE", "無法讀取或驗證核准製片配方，請核對配方設定。"),
    "定稿與採用素材比對": ("ADMISSION_MISMATCH", "定稿與採用素材比對未通過，請核對分集定稿與採用清單內容。"),
    "首尾幀指名角色與場景": ("MISSING_BOUND_REFERENCES", "首尾幀指名角色或場景參考未齊備，請補齊後重跑檢查。"),
    "人物卡三視與基準音": ("MISSING_CHARACTER_ASSETS", "人物卡三視或基準音缺件或雜湊不符，請補齊後重跑檢查。"),
    "本機配音環境": ("LOCAL_VOICE_RUNTIME_UNAVAILABLE", "本機配音環境未就緒或暫時無法使用，請確認配音服務。"),
}


def _valid_uuid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                                     value, re.IGNORECASE):
        return None
    return str(UUID(value))


def public_stage(stage):
    """Allowlist stage fields and replace raw exception/path reasons with fixed public stage messages."""
    name = str(stage.get("stage") or "")
    status = str(stage.get("status") or "BLOCKED")
    item = {"stage": name, "status": status}
    if status == "PASS":
        return item
    if status == "SKIPPED":
        code, message = SKIPPED_STAGE_REASON
    else:
        code, message = STAGE_PUBLIC_REASONS.get(name, GENERIC_STAGE_REASON)
    return {**item, "reason_code": code, "reason": message}


def public_preflight_response(result, key, label):
    """Allowlist HTTP response fields for Studio preflight; never expose workspace paths or raw errors."""
    response = {
        "status": result["status"],
        "binding": key,
        "label": label,
        "rechecked": True,
        "next": result["next"],
        "stages": [public_stage(stage) for stage in result.get("stages", ())],
    }
    if (operation_id := _valid_uuid(result.get("operation_id"))) is not None:
        response["operation_id"] = operation_id
    if isinstance(result.get("queue_status"), str):
        response["queue_status"] = result["queue_status"]
    return response


def binding_key(workspace):
    return sha256(str(Path(workspace).absolute()).encode()).hexdigest()[:16]


class Preflight:
    """Bound (workspace, profile) pairs from `--yoko-production-workspace`; callers never supply paths."""

    def __init__(self, pairs):
        self.entries = {binding_key(workspace): (Path(workspace).absolute(), Path(profile).absolute())
                        for workspace, profile in pairs}

    def listing(self):
        return [{"binding": key, "label": workspace.name} for key, (workspace, _) in self.entries.items()]

    def check(self, data, key):
        """Re-runs check_admission on the bound inputs; never an old result, never a new receipt."""
        if key not in self.entries:
            return None
        workspace, profile = self.entries[key]
        result = check_admission(data, workspace, workspace / MANIFEST, profile)
        return public_preflight_response(result, key, workspace.name)

    def find(self, data, operation):
        for key in self.entries:
            result = self.check(data, key)
            if result.get("operation_id") == operation:
                return result
        return None
