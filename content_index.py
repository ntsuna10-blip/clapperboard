from hashlib import sha256
import json
from io import BytesIO
from unicodedata import normalize
from PIL import Image


def digest_json(value: dict) -> str:
    """Fingerprint versioned structured inputs; callers choose the semantic scope."""
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return sha256(encoded).hexdigest()


def difference_hash(image: Image.Image) -> str:
    luminance = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    result = 0
    for row in range(8):
        for column in range(8):
            index = row * 9 + column
            result = (result << 1) | (luminance[index] > luminance[index + 1])
    return f"{result:016x}"


def image_distance(first: str, second: str) -> int:
    return (int(first, 16) ^ int(second, 16)).bit_count()


def normalize_search(value: str) -> str:
    return normalize("NFKC", value).casefold()


def create_content_index(db) -> None:
    db.executescript("""
        CREATE VIRTUAL TABLE IF NOT EXISTS shot_text_index_v1
        USING fts5(operation_id UNINDEXED, searchable, tokenize='trigram');
        CREATE TABLE IF NOT EXISTS shot_indexed_v1 (
            operation_id TEXT PRIMARY KEY REFERENCES shot_receipts(operation_id)
        );
        CREATE TABLE IF NOT EXISTS shot_image_index_v1 (
            operation_id TEXT PRIMARY KEY REFERENCES shot_receipts(operation_id),
            difference_hash TEXT NOT NULL
        );
    """)


def record_content(db, operation_id: str, snapshot: dict, reference_hash: str | None) -> None:
    searchable = "\n".join(snapshot.get(field, "") for field in ("story", "shot", "prompt"))
    db.execute("INSERT INTO shot_text_index_v1 VALUES (?, ?)",
               (operation_id, normalize_search(searchable)))
    db.execute("INSERT INTO shot_indexed_v1 VALUES (?)", (operation_id,))
    if reference_hash:
        db.execute("INSERT INTO shot_image_index_v1 VALUES (?, ?)", (operation_id, reference_hash))


def backfill_content(db) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        for operation_id, payload, image in db.execute("""
            SELECT receipt.operation_id, receipt.receipt_json, reference.content
            FROM shot_receipts AS receipt
            LEFT JOIN shot_references AS reference ON reference.operation_id = receipt.operation_id
            WHERE NOT EXISTS (
                SELECT 1 FROM shot_indexed_v1 AS text_index
                WHERE text_index.operation_id = receipt.operation_id
            )
        """):
            fingerprint = None
            if image is not None:
                try:
                    with Image.open(BytesIO(image), formats=["PNG", "JPEG"]) as source:
                        if source.width * source.height <= 16_000_000:
                            fingerprint = difference_hash(source)
                except (OSError, ValueError, Image.DecompressionBombError):
                    pass
            record_content(db, operation_id, json.loads(payload)["snapshot"], fingerprint)
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def search_shots(db, terms: str) -> list[str]:
    terms = normalize_search(terms).strip()
    if not 1 <= len(terms) <= 100:
        raise ValueError("search query size")
    if len(terms) < 3:
        rows = db.execute("""
            SELECT operation_id FROM shot_text_index_v1
            WHERE instr(searchable, ?) > 0 ORDER BY rowid DESC LIMIT 30
        """, (terms,))
    else:
        phrase = '"' + terms.replace('"', '""') + '"'
        rows = db.execute("""
            SELECT operation_id FROM shot_text_index_v1
            WHERE searchable MATCH ? ORDER BY rowid DESC LIMIT 30
        """, (phrase,))
    return [row[0] for row in rows]


def similar_references(db, operation_id: str) -> list[dict]:
    row = db.execute("SELECT difference_hash FROM shot_image_index_v1 WHERE operation_id=?",
                     (operation_id,)).fetchone()
    if row is None:
        return []
    matches = []
    for other_id, value in db.execute("""
        SELECT operation_id, difference_hash FROM shot_image_index_v1 WHERE operation_id != ?
    """, (operation_id,)):
        distance = image_distance(row[0], value)
        if distance <= 6:
            matches.append((distance, other_id))
    return [{"operation_id": other_id, "distance": distance}
            for distance, other_id in sorted(matches)[:20]]
