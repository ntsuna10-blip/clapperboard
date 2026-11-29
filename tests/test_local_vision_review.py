from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json

from PIL import Image
import pytest

from image_node_evidence import matches_png
from local_vision_review import Batch, MODEL, VERDICT_GRAMMAR, infer, review


@pytest.mark.parametrize("teardown_fails", [False, True])
def test_review_shares_one_model_and_skips_unverified_items(monkeypatch, tmp_path, teardown_fails):
    rows = [
        {"operation_id": "6e835dae-f03a-4cfd-80e6-259df3077b60",
         "image_operation_id": f"f365aab6-d85e-4b9f-be98-6cb28451c3a{i}",
         "check": f"Private question {i}?"}
        for i in range(3)
    ]
    items = Batch.validate_python(rows)
    seen = []

    def evidence(_, item):
        status = "UNKNOWN" if item == items[1] else "VERIFIED"
        return {"status": status, "image_operation_id": str(item.image_operation_id)}, (
            b"local png" if status == "VERIFIED" else None
        )

    @contextmanager
    def model(*_, **options):
        seen.append("load")
        yield 12345, "local"
        seen.append("close")
        if teardown_fails:
            raise TimeoutError("model did not exit during teardown")

    def infer(_, __, png, check):
        assert png == b"local png"
        seen.append(check)
        return "yes" if check == rows[0]["check"] else "no"

    monkeypatch.setattr("local_vision_review.read_image_for_use", evidence)
    monkeypatch.setattr("local_vision_review.local_model", model)
    monkeypatch.setattr("local_vision_review.infer", infer)
    result = review(tmp_path, items, tmp_path, tmp_path / "log")

    assert seen == ["load", rows[0]["check"], rows[2]["check"], "close"]
    assert result["items"][0]["vision"]["status"] == "NO_FLAG"
    assert "vision" not in result["items"][1]
    assert result["items"][2]["vision"]["status"] == "REVIEW_REQUIRED"
    assert "Private question" not in str(result)
    assert "local png" not in str(result)


@pytest.mark.parametrize("content", ["yes", "no", "unclear", '{"answer":"yes"}', "yes and no"])
def test_gemma_accepts_only_the_constrained_verdict(monkeypatch, content):
    def request(_, __, path, payload, **kwargs):
        assert path == "/v1/chat/completions"
        body = json.loads(payload)
        assert body["model"] == MODEL
        assert body["grammar"] == VERDICT_GRAMMAR
        assert [part["type"] for part in body["messages"][0]["content"]] == ["image_url", "text"]
        return 200, {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr("local_vision_review.request", request)
    if content in {"yes", "no", "unclear"}:
        assert infer(12345, "local", b"png", "Is a spinning top visible?") == content
    else:
        with pytest.raises(ValueError, match="Invalid vision response"):
            infer(12345, "local", b"png", "Is a spinning top visible?")


def test_raw_png_verification_checks_digest_full_decode_and_format():
    with BytesIO() as png_stream, BytesIO() as jpeg_stream:
        image = Image.new("RGB", (16, 16), "lavender")
        image.save(png_stream, format="PNG")
        image.save(jpeg_stream, format="JPEG")
        png = png_stream.getvalue()
        jpeg = jpeg_stream.getvalue()
    assert matches_png(png, sha256(png).hexdigest())
    assert not matches_png(png, "0" * 64)
    assert not matches_png(jpeg, sha256(jpeg).hexdigest())
    truncated = png[:40]
    assert not matches_png(truncated, sha256(png).hexdigest())
    with pytest.raises((OSError, SyntaxError)):
        matches_png(truncated, sha256(truncated).hexdigest())
