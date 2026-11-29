import base64
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO

from PIL import Image

from content_index import difference_hash

MAX_BYTES = 5 * 1024 * 1024
STORY_KEYFRAME_MAX_BYTES = 8 * 1024 * 1024


def encoded_limit(maximum):
    return 4 * ((maximum + 2) // 3)


MAX_BASE64 = encoded_limit(MAX_BYTES)
STORY_KEYFRAME_MAX_BASE64 = encoded_limit(STORY_KEYFRAME_MAX_BYTES)
MAX_PIXELS = 16_000_000
MAX_EDGE = 8192
CONTENT_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg"}


def approved_reference_limit(approval):
    if (approval.get("story_operation_id") and approval.get("variant") == "keyframe"
            and (approval.get("width"), approval.get("height")) in {(1152, 2048), (1440, 2560)}
            and not approval.get("edit_mask")):
        return STORY_KEYFRAME_MAX_BYTES
    return MAX_BYTES


@contextmanager
def open_checked_image(content: bytes, *, maximum=MAX_BYTES):
    if not content or len(content) > maximum:
        raise ValueError("圖片大小不符。")
    with Image.open(BytesIO(content), formats=list(CONTENT_TYPES)) as image:
        width, height = image.size
        if not (0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE and width * height <= MAX_PIXELS):
            raise ValueError("圖片尺寸超出限制。")
        if getattr(image, "is_animated", False):
            raise ValueError("請使用靜態圖片。")
        image.verify()
    with Image.open(BytesIO(content), formats=list(CONTENT_TYPES)) as image:
        image.load()
        yield image


@dataclass(frozen=True)
class ReferenceImage:
    content: bytes
    media_type: str
    width: int
    height: int
    perceptual_hash: str

    @classmethod
    def read(cls, encoded: str, *, maximum=MAX_BYTES) -> "ReferenceImage":
        if len(encoded) > encoded_limit(maximum):
            raise ValueError(f"圖片超過 {maximum // (1024 * 1024)} MiB。")
        content = base64.b64decode(encoded, validate=True)
        with open_checked_image(content, maximum=maximum) as image:
            return cls(content, CONTENT_TYPES[image.format], *image.size, difference_hash(image))

    def metadata(self) -> dict:
        digest = sha256(self.content).hexdigest()
        return {
            "asset_id": f"sha256:{digest}",
            "sha256": digest,
            "media_type": self.media_type,
            "width": self.width,
            "height": self.height,
            "size_bytes": len(self.content),
        }
