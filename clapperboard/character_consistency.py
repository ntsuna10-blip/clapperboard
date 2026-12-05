"""Optional loopback vision review of a generated shot against its character anchors."""
import base64
import json
from pathlib import Path
import sys
import time

from clapperboard import ai_review, visual, work
from clapperboard.produce import ProduceError, sha256


FACETS = ("identity", "wardrobe", "hairstyle")
FACET_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["verdict", "evidence"],
                "properties": {"verdict": {"type": "string", "enum": ["MATCH", "DRIFT", "UNCERTAIN"]},
                               "evidence": {"type": "string"}}}
RESPONSE_FORMAT = {"type": "json_schema", "json_schema": {"name": "character_continuity", "strict": True,
    "schema": {"type": "object", "additionalProperties": False, "required": list(FACETS),
               "properties": {facet: FACET_SCHEMA for facet in FACETS}}}}
PROMPT = (
    "This is continuity review of a fictional film character. Image 1 is the character anchor. Image 2 is the shot. "
    "Compare face identity, clothing, and hairstyle independently. Ignore differences in camera, pose or light. "
    "Do not infer features hidden by framing or shadow. Return only a JSON object with keys identity, wardrobe, and "
    "hairstyle. The value of each is an object with keys verdict (MATCH, DRIFT, or UNCERTAIN) and evidence "
    "(one short sentence naming the visible match, concrete difference, or occlusion)."
)


def add_command(commands):
    parser = commands.add_parser("character-review", help="Compare a pending Klein or Krea2Edit still against its character anchors locally")
    parser.add_argument("run", type=Path)
    parser.add_argument("--endpoint", default=ai_review.DEFAULT_BASALT_ENDPOINT)
    parser.add_argument("--timeout", type=float, default=90)


def parse_verdict(response):
    raw = ai_review.chat_choice(response)["message"]["content"].strip()
    if match := ai_review._FENCED_JSON_RE.fullmatch(raw):
        raw = match.group(1).strip()
    values = json.loads(raw)
    if not isinstance(values, dict) or values.keys() != set(FACETS):
        raise ValueError("Expected identity, wardrobe and hairstyle verdicts")
    for item in values.values():
        if (not isinstance(item, dict) or set(item) != {"verdict", "evidence"}
                or item["verdict"] not in ("MATCH", "DRIFT", "UNCERTAIN")
                or not isinstance(item["evidence"], str) or not item["evidence"].strip()):
            raise ValueError("Invalid character facet verdict or evidence")
    return values


def compare(anchor, shot, endpoint, timeout):
    url = ai_review.validate_endpoint(endpoint, allow_remote=False)
    started = time.monotonic()
    model = ai_review.DEFAULT_MODEL_ALIAS
    result = {"status": "UNREVIEWED", "gate": False, "model": model, "endpoint": url,
              "prompt_sha256": visual.digest(PROMPT.encode("utf-8"))}
    try:
        parts = [{"type": "text", "text": PROMPT}]
        for path in (anchor, shot):
            data = path.read_bytes()
            mime = ai_review._detect_image_mime(data, path)
            encoded = base64.b64encode(data).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
        payload = {"model": model, "messages": [{"role": "user", "content": parts}], "temperature": 0,
                   "response_format": RESPONSE_FORMAT,
                   "max_tokens": 512, "chat_template_kwargs": {"enable_thinking": False}}
        response = ai_review.post_chat(url, payload, timeout_s=timeout)
        result.update(status="REVIEWED", facets=parse_verdict(response), response_id=response.get("id"))
        if "clapperboard_resources" in response:
            result["resources"] = response["clapperboard_resources"]
    except (ProduceError, OSError, ValueError, TypeError) as exc:
        result["reason"] = str(exc)
        if isinstance(exc, ai_review.BasaltKVCapacity):
            result["resume"] = {"status": "PENDING", "reason": "kv_capacity", "endpoint": url}
    return result | {"elapsed_seconds": round(time.monotonic() - started, 2)}


def review(run, endpoint, timeout):
    if not 0 < timeout <= 600:
        raise ValueError("Review timeout must be within 0–600 seconds")
    ai_review.validate_endpoint(endpoint, allow_remote=False)
    run = run.resolve()
    path = run / "receipt.json"
    with visual.exclusive(run / ".decision.lock"):
        receipt = visual.load(path)
        model = receipt.get("model")
        if (model not in {"flux2-klein-4b", "krea2-identity-edit-v2"} or len(receipt["outputs"]) != 1
                or (model == "krea2-identity-edit-v2" and receipt.get("usage") != "TEST_ONLY")):
            raise ValueError("Character review requires one Klein or TEST_ONLY Krea2Edit shot image")
        if receipt["decision"]["state"] == "ADOPT" or any(row["state"] == "ADOPT" for row in receipt.get("decision_history", [])):
            raise ValueError("Review the candidate before adoption to preserve the adopted receipt")
        output = receipt["outputs"][0]
        shot = work.external_path(run, output["path"])
        anchors = [ref for ref in receipt["references"] if ref.get("kind") == "character"]
        if not anchors:
            raise ValueError("No character anchor was used to generate this shot")
        reports = []
        for ref in anchors:
            anchor = Path(ref["path"])
            if sha256(shot) != output["sha256"] or sha256(anchor) != ref["sha256"]:
                raise ValueError("Character review image hash mismatch")
            evidence = compare(anchor, shot, endpoint, timeout)
            if resume := evidence.get("resume"):
                resume["retry_command"] = [sys.executable, "-m", "clapperboard.visual", "character-review", str(run),
                                           "--endpoint", endpoint, "--timeout", str(timeout)]
            if sha256(shot) != output["sha256"] or sha256(anchor) != ref["sha256"]:
                raise ValueError("Character review input changed during inference")
            reports.append(evidence | {"anchor_sha256": ref["sha256"], "shot_sha256": output["sha256"], "anchor": ref["role"]})
        receipt["character_consistency"] = reports
        visual.save(path, receipt)
        if model == "flux2-klein-4b":
            index_candidate(path, receipt)
        return {"work": receipt["work"], "shot": receipt["shot"], "receipt": str(path),
                "character_consistency": reports}


def candidate_pointer(work_id, shot_id):
    work.manifest(work_id)
    root = work.ROOT / "runs" / "works" / work_id
    return work.external_path(root, f"character-review/{shot_id}.json")


def index_candidate(path, receipt):
    pointer = candidate_pointer(receipt["work"], receipt["shot"])
    pointer.parent.mkdir(parents=True, exist_ok=True)
    visual.save(pointer, {"receipt": str(path.resolve()), "image_sha256": receipt["outputs"][0]["sha256"]})


def candidate_report(work_id, shot_id):
    pointer = candidate_pointer(work_id, shot_id)
    if not pointer.is_file():
        return None
    index = visual.load(pointer)
    path = Path(index["receipt"])
    receipt = visual.load(path)
    if (receipt["work"], receipt["shot"]) != (work_id, shot_id):
        raise ValueError("Character review is for a different shot")
    output = receipt["outputs"][0]
    if index["image_sha256"] != output["sha256"] or sha256(work.external_path(path.parent, output["path"])) != output["sha256"]:
        raise ValueError("Character review image changed")
    reports = receipt["character_consistency"]
    if any(row["shot_sha256"] != output["sha256"] for row in reports):
        raise ValueError("Character review report is for a different frame")
    return {"work": work_id, "shot": shot_id, "receipt": str(path), "usage": receipt.get("usage"),
            "character_consistency": reports}
