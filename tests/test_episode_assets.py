import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from uuid import uuid4
import wave

import pytest

from episode_assets import AssetUpload, EpisodeAssets
from production_plan import read_first_episode
from receipts import Receipts


def audio_payload(seconds):
    content = BytesIO()
    with wave.open(content, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * (16000 * seconds))
    return base64.b64encode(content.getvalue()).decode("ascii")


def test_audio_upload_validates_duration_and_atomically_replaces_only_expected_version(tmp_path, monkeypatch):
    db_uri = Receipts.open(tmp_path).db_uri
    store = EpisodeAssets(db_uri)
    digest = read_first_episode()["source_sha256"]
    upload = AssetUpload(
        operation_id=uuid4(), source_sha256=digest, slot="audio-08", replaces=None,
        source="本機錄音", rights="原創可試聽", local_use_confirmed=True, content=audio_payload(7),
    )
    with pytest.raises(ValueError, match="duration"):
        store.save(upload)
    assert store.get(str(upload.operation_id))["status"] == "UNKNOWN"

    upload = upload.model_copy(update={"content": audio_payload(1)})
    original = store.save(upload)
    replacements = [
        upload.model_copy(update={"operation_id": uuid4(), "replaces": upload.operation_id, "source": source})
        for source in ("版本甲", "版本乙")
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(store.save, replacements))
    assert sorted(result["status"] for result in results) == ["CONFLICT", "SAVED"]
    saved = next(result for result in results if result["status"] == "SAVED")
    assert store.current(digest) == {"audio-08": saved}
    assert saved["revision"] == 2
    assert store.save(upload) == original
    assert store.save(upload.model_copy(update={"rights": "改寫權利"}))["status"] == "CONFLICT"
    monkeypatch.setattr("episode_assets.read_first_episode", lambda: {"source_sha256": "0" * 64})
    assert store.save(upload) == original
    new = upload.model_copy(update={"operation_id": uuid4()})
    assert store.save(new)["status"] == "CONFLICT"



def test_reference_upload_requires_generated_provenance(tmp_path):
    from pathlib import Path

    from episode_assets import ImageGeneration

    store = EpisodeAssets(Receipts.open(tmp_path).db_uri)
    png = (Path(__file__).resolve().parents[1] / "production/references/P01-v1.png").read_bytes()
    upload = AssetUpload(operation_id=uuid4(), source_sha256=read_first_episode()["source_sha256"], slot="P01",
                         replaces=None, source="test fixture", rights="local fixture", local_use_confirmed=True,
                         content=base64.b64encode(png).decode("ascii"))
    with pytest.raises(ValueError, match="Comfy or ChatGPT|Comfy"):
        store.save(upload)
    assert store.get(str(upload.operation_id))["status"] == "UNKNOWN"
    with pytest.raises(ValueError):
        ImageGeneration.model_validate({"engine": "Canvas", "evidence": "unsupported"})
    for engine in ("Comfy", "ChatGPT"):
        generated = upload.model_copy(update={"generation": ImageGeneration(engine=engine, evidence="fixture provenance")})
        receipt = store.save(generated)
        assert receipt["status"] == "SAVED" and receipt["snapshot"]["generation"]["engine"] == engine
        assert store.save(generated) == receipt
        upload = upload.model_copy(update={"operation_id": uuid4(), "replaces": generated.operation_id})
