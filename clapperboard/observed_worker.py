"""Offline Grounding DINO detections and box-prompted SAM 2.1 pixel masks."""
import hashlib
import io
import json
from pathlib import Path
import sys

PINS = {"grounding-dino-tiny": "c4de67ccf4f3be56970e75de7d805e9c572178f84249b3e080807650c3f66089",
        "sam2.1-hiera-tiny": "8694b4b71a306902974676ef7175d13cdd7dc7eb31aa836363789e4be40955f0"}


def digest(path):
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()


def model_dir(root, name, *, verify_weights=True):
    path = root / name
    manifest = path / "provenance.json"
    if digest(manifest) != PINS[name]:
        raise ValueError(f"Unpinned model manifest: {name}")
    for filename, expected in json.loads(manifest.read_bytes())["files"].items():
        file = path / filename
        if not file.is_file() or file.stat().st_size == 0:
            raise ValueError(f"Missing model file: {file}")
        if verify_weights and digest(file) != expected:
            raise ValueError(f"Model file changed: {name}/{filename}")
    return path


def track(run, spec, rows):
    from PIL import Image
    import torch
    from transformers import Sam2VideoModel, Sam2VideoProcessor
    seeds = spec["track_seeds"]
    if not isinstance(seeds, dict) or not seeds:
        raise ValueError("Tracking requires a stable ID and a first-frame box per subject")
    first = rows[0]
    if any(row["shot"] != first["shot"] or row["frame"] != first["frame"] + i for i, row in enumerate(rows)):
        raise ValueError("Tracking requires consecutive frames of a single shot")
    device = spec["device"]
    root = model_dir(Path(spec["models"]), "sam2.1-hiera-tiny")
    processor = Sam2VideoProcessor.from_pretrained(root, local_files_only=True)
    model = Sam2VideoModel.from_pretrained(root, local_files_only=True).to(device).eval()
    session = processor.init_video_session(inference_device=device, video_storage_device="cpu")
    result = []
    with torch.inference_mode():
        for i, row in enumerate(rows):
            data = Path(row["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("Tracking source changed")
            rgb = Image.open(io.BytesIO(data)).convert("RGB")
            batch = processor(images=rgb, return_tensors="pt").to(device)
            if i == 0:
                original_size = rgb.size
                for box in seeds.values():
                    x0, y0, x1, y1 = box
                    if not (0 <= x0 < x1 <= rgb.width and 0 <= y0 < y1 <= rgb.height):
                        raise ValueError("Invalid tracking box")
                processor.add_inputs_to_inference_session(session, 0, list(range(1, len(seeds)+1)),
                    input_boxes=[list(seeds.values())], original_size=(rgb.height, rgb.width))
            if rgb.size != original_size:
                raise ValueError("Frame size changed inside shot")
            out = model(inference_session=session, frame=batch.pixel_values[0], frame_idx=i)
            masks, = processor.post_process_masks([out.pred_masks.cpu()], batch.original_sizes.cpu())
            objects = []
            for j, (name, mask) in enumerate(zip(seeds, masks, strict=True)):
                path = run / f"track-{i:04}-mask-{j:03}.png"
                Image.fromarray(mask.squeeze(0).numpy().astype("uint8") * 255).save(path)
                objects.append({"seed_id": name, "mask": path.name, "mask_sha256": digest(path)})
            result.append({key: row[key] for key in ("shot", "frame", "path", "sha256")} | {"tracks": objects})
    return result


def observe(run):
    from PIL import Image
    import torch
    import transformers
    from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor, Sam2Model, Sam2Processor

    req = run / "request.json"
    spec = json.loads(req.read_bytes())
    manifest = Path(spec["frames"]).read_bytes()
    if hashlib.sha256(manifest).hexdigest() != spec["frames_sha256"]:
        raise ValueError("Frame manifest changed")
    rows = json.loads(manifest)
    if not rows:
        raise ValueError("Frame manifest is empty")
    root = Path(spec["models"])
    device = spec["device"]
    if device == "cpu":
        torch.set_num_threads(4)
    if "track_seeds" in spec:
        result = {"schema": "clapperboard-observed-tracks/1", "request_sha256": digest(req),
                  "model_sha256_manifest": PINS["sam2.1-hiera-tiny"], "device": device,
                  "transformers": transformers.__version__, "frames": track(run, spec, rows)}
        part = run / "detections.part.json"
        part.write_text(json.dumps(result, indent=2), encoding="utf8")
        part.replace(run / "detections.json")
        return
    dino = model_dir(root, "grounding-dino-tiny")
    sam = model_dir(root, "sam2.1-hiera-tiny")
    detector = AutoModelForZeroShotObjectDetection.from_pretrained(dino, local_files_only=True).to(device).eval()
    preprocess = AutoProcessor.from_pretrained(dino, local_files_only=True)
    segmenter = Sam2Model.from_pretrained(sam, local_files_only=True).to(device).eval()
    segment = Sam2Processor.from_pretrained(sam, local_files_only=True)
    frames = []
    with torch.inference_mode():
        for i, row in enumerate(rows):
            source = Path(row["path"]).read_bytes()
            if hashlib.sha256(source).hexdigest() != row["sha256"]:
                raise ValueError(f"RGB bytes changed for frame {row['frame']}")
            rgb = Image.open(io.BytesIO(source)).convert("RGB")
            inputs = preprocess(images=rgb, text=spec["prompt"], return_tensors="pt").to(device)
            found, = preprocess.post_process_grounded_object_detection(
                detector(**inputs), inputs.input_ids, threshold=0.25, text_threshold=0.25,
                target_sizes=[(rgb.height, rgb.width)])
            boxes = found["boxes"].tolist()
            objects = []
            if boxes:
                batch = segment(images=rgb, input_boxes=[boxes], return_tensors="pt").to(device)
                predictions = segmenter(**batch, multimask_output=False)
                masks, = segment.post_process_masks(predictions.pred_masks.cpu(), batch.original_sizes.cpu())
                for j, (box, label, score, mask) in enumerate(zip(boxes, found["text_labels"], found["scores"], masks, strict=True)):
                    path = run / f"sample-{i:04}-mask-{j:03}.png"
                    Image.fromarray(mask.squeeze(0).numpy().astype("uint8") * 255).save(path)
                    objects.append({"label": label, "score": float(score), "box_xyxy": box,
                                    "mask": path.name, "mask_sha256": digest(path)})
            frames.append({key: row[key] for key in ("shot", "frame", "path", "sha256")} | {"detections": objects})
    result = {"schema": "clapperboard-observed-detections/1", "request_sha256": digest(req),
              "models": PINS, "torch": torch.__version__, "transformers": transformers.__version__,
              "device": device, "threshold": 0.25, "text_threshold": 0.25, "frames": frames}
    part = run / "detections.part.json"
    part.write_text(json.dumps(result, indent=2), encoding="utf8")
    part.replace(run / "detections.json")


if __name__ == "__main__":
    observe(Path(sys.argv[1]))