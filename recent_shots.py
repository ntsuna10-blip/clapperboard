"""唯讀列出最近保存的單鏡收據，供工作室首頁「繼續上次」與「最近操作」使用。

不新增資料表、不寫入；只以唯讀連線讀 `shot_receipts`。故事沒有 ID，
`story_key` 以故事全文的 SHA-256 前 16 碼派生，只用於分組顯示。
"""
from contextlib import closing
import hashlib
import json
import sqlite3

DEFAULT_LIMIT = 20
MAX_LIMIT = 50
STORY_EXCERPT = 40
SHOT_EXCERPT = 60


def parse_limit(raw: str | None) -> int:
    if raw is None:  # 沒帶 recent 才用預設；`recent=` 空值視為錯誤
        return DEFAULT_LIMIT
    if not raw.isascii() or not raw.isdigit() or len(raw) > 3:
        raise ValueError("recent limit")
    value = int(raw)
    if not 1 <= value <= MAX_LIMIT:
        raise ValueError("recent limit")
    return value


def _excerpt(text: object, size: int) -> str:
    if not isinstance(text, str):
        return ""
    line = " ".join(text.split())
    return line if len(line) <= size else line[:size] + "…"


def _summary(operation_id: str, raw: str) -> dict:
    receipt = json.loads(raw)
    snapshot = receipt.get("snapshot") if isinstance(receipt.get("snapshot"), dict) else {}
    story = snapshot.get("story") if isinstance(snapshot.get("story"), str) else ""
    variant = snapshot.get("variant") if isinstance(snapshot.get("variant"), dict) else {}
    return {
        "operation_id": operation_id,
        "created_at": receipt.get("created_at"),
        "status": receipt.get("status"),
        "reason_code": receipt.get("reason_code"),
        "story_key": hashlib.sha256(story.encode("utf-8")).hexdigest()[:16] if story else None,
        "story_excerpt": _excerpt(story, STORY_EXCERPT),
        "shot_excerpt": _excerpt(snapshot.get("shot"), SHOT_EXCERPT),
        "language": variant.get("language"),
        "aspect_ratio": variant.get("aspect_ratio"),
        "has_prompt": isinstance(snapshot.get("prompt"), str),
        "has_reference": isinstance(snapshot.get("reference_image"), dict),
    }


def read_recent(db_uri: str, limit: int) -> dict:
    with closing(sqlite3.connect(f"{db_uri}?mode=ro", uri=True)) as db:
        rows = db.execute("""
            SELECT operation_id, receipt_json FROM shot_receipts
            ORDER BY json_extract(receipt_json, '$.created_at') DESC, operation_id DESC
            LIMIT ?
        """, (limit,)).fetchall()
    try:
        operations = [_summary(op, raw) for op, raw in rows]
    except (json.JSONDecodeError, AttributeError) as error:
        # 損毀收據是儲存問題，不是使用者輸入錯誤。
        raise sqlite3.DatabaseError("unreadable shot receipt") from error
    return {"operations": operations, "limit": limit}
