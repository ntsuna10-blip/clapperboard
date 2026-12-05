"""Comfy Cloud adapter for the existing image-first workflow and asset format."""
import json
from pathlib import Path
import re
import time

from clapperboard import external_budget, visual, work
from clapperboard.produce import _lock_guard, sha256


BINDING = "cloud-workflow.json"
INTENT = "cloud-intent.json"
RESULT = "cloud-result.json"
TEMPLATES = "https://raw.githubusercontent.com/Comfy-Org/workflow_templates/main/templates/"
FILE_INPUTS = {"LoadImage": "image", "LoadImageMask": "image", "LoadVideo": "file"}
MODEL_LOADERS = ("CheckpointLoaderSimple", "UNETLoader", "CLIPLoader", "VAELoader", "LoraLoader")


def _client():
    from clapperboard.comfy_cloud import ComfyCloudClient

    return ComfyCloudClient()


def object_info(spec, classes=None, *, client=None):
    """Return only definitions offered by the active Cloud target."""
    external_budget.require(spec, "comfy-cloud")
    return (_client() if client is None else client).object_info(classes)


def _work_runs(spec):
    owner = spec["work_id"]
    work.manifest_path(owner)
    root = work.ROOT.resolve() / "runs" / "works" / owner
    if root.resolve() != root:
        raise ValueError("Comfy Cloud work directory escapes the project's runs directory")
    return root


def require_work_sources(spec, references):
    """Confirm every explicitly requested reference is scoped to this work before staging it."""
    roots = (_work_runs(spec), work.manifest_path(spec["work_id"]).absolute().parent)
    if any(root.resolve() != root for root in roots):
        raise ValueError("Comfy Cloud work resource directory contains a redirected path")
    for reference in references:
        resolved = Path(reference["path"]).resolve()
        if not resolved.is_file() or not any(resolved.is_relative_to(root) for root in roots):
            raise ValueError("Comfy Cloud reference must be stored under the authorized work")


def seed_for(run):
    return int(visual.digest(str(Path(run).resolve()).encode("utf-8"))[:16], 16)


def save_workflow(path, graph):
    external_budget.no_credentials(graph)
    if path.exists():
        if visual.load(path) != graph:
            raise ValueError("Comfy Cloud workflow changed; use the original parameters or a fresh run")
    else:
        visual.save(path, graph)


def _binding(spec, run, graph, output, count, inputs, assets, kind):
    workflow_sha256 = visual.digest(visual.stable_json(graph).encode("utf-8"))
    payload = {"work": spec["work_id"], "workflow_sha256": workflow_sha256,
               "output": str(output), "count": count, "models": assets,
               "inputs": {f"{node}:{field}": sha256(path) for (node, field), path in inputs.items()}}
    if kind != "image":
        payload["output_kind"] = kind
    key = visual.digest(visual.stable_json(payload | {"run": str(run.resolve())}).encode("utf-8"))
    path = run / BINDING
    record = payload | {"reservation": key}
    with path.with_suffix(".guard").open("a+b") as guard:
        _lock_guard(guard)
        if path.exists():
            if visual.load(path) != record:
                raise ValueError("Comfy Cloud run inputs changed; resume the original run or use a different directory")
        else:
            visual.save(path, record)
    return record


def _settle(spec, binding, record):
    credits = record.get("actual_credits")
    if credits is not None:
        external_budget.settle(spec, "comfy-cloud", binding["reservation"], credits)


def _cost(spec, binding, record):
    reserved = external_budget.reservation(spec, "comfy-cloud", binding["reservation"])
    actual = reserved["actual"] if reserved else record.get("actual_credits")
    return {"currency": "credits", "actual_credits": actual,
            "reserved_credits": reserved["reserved"] if reserved else None,
            "status": "settled" if actual is not None else "unconfirmed"}


def _verified_outputs(run, previous):
    from clapperboard.integrity import check_entries

    for row in check_entries(run, previous["outputs"]):
        if row["reason"]:
            raise ValueError(f"Comfy Cloud asset changed after download: {row['reason']}")
    return previous


def _check_png(path):
    with path.open("rb") as handle:
        header = handle.read(24)
    if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError("Comfy Cloud returned a non-PNG asset for SaveImage")


def _download(client, spec, run, binding, record):
    path = run / RESULT
    with path.with_suffix(".guard").open("a+b") as guard:
        _lock_guard(guard)
        if path.exists():
            return _verified_outputs(run, visual.load(path))
        kind = binding.get("output_kind", "image")
        rows = [row for row in record["outputs"]
                if row.get("type") == kind and str(row.get("node_id")) == binding["output"]]
        if len(rows) != binding["count"]:
            raise ValueError("Comfy Cloud output count differs from the workflow contract")
        outputs = []
        for index, row in enumerate(rows):
            if kind == "image":
                suffix, validate = ".png", _check_png
            else:
                from clapperboard.comfy_cloud import FORMATS

                suffix = next((ext for ext, info in FORMATS.items() if info[:2] == (kind, row.get("content_type"))), None)
                if suffix is None:
                    raise ValueError("Comfy Cloud returned an unsupported video container")
                validate = None
            name = f"{kind}-{index + 1:02d}{suffix}"
            downloaded = client.download(run / INTENT, run / name, kind=kind,
                                         output_node=binding["output"], output_index=index, validate=validate)
            outputs.append({"path": name, "sha256": downloaded["sha256"]})
        result = {"outputs": outputs, "cloud": {
            "provider": "comfy-cloud", "job_id": record["job_id"],
            "workflow_sha256": binding["workflow_sha256"],
            "submitted_workflow_sha256": record.get("submitted_graph_sha256"),
            "idempotency_key": binding["reservation"], "models": binding["models"],
            "cost": _cost(spec, binding, record), "remote_outputs": rows}}
        visual.save(path, result)
        return result


def _wait(client, spec, run, binding, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        record = client.status(run / INTENT)
        _settle(spec, binding, record)
        status = record["status"]
        if status == "succeeded":
            return _download(client, spec, run, binding, record)
        if status in {"canceled", "failed", "expired", "rejected"}:
            raise ValueError(f"Comfy Cloud job ended as {status}; inspect the persisted intent")
        if status == "submitting" and not record.get("job_id"):
            raise ValueError("The submission outcome is unknown; resume with the verified Comfy Cloud --job-id")
        if status == "preparing":
            raise ValueError("Cloud inputs were not fully uploaded; retry the original workflow in the same run")
        time.sleep(min(1.0, max(0, end - time.monotonic())))
    raise ValueError("Comfy Cloud timed out; use visual cloud status or resume on the same run")


def execute(spec, run, graph, output, count, *, inputs=None, models=None, timeout=900, client=None, kind="image"):
    if type(count) is not int or count <= 0 or timeout <= 0 or kind not in {"image", "video"}:
        raise ValueError("Comfy Cloud requires a supported output, a positive count and timeout")
    external_budget.no_credentials(graph)
    client = _client() if client is None else client
    run = Path(run).resolve()
    intent_path = run / INTENT
    completed = (run / RESULT).exists()
    previous = visual.load(intent_path) if intent_path.exists() and not completed else None
    submitting = not completed and (previous is None or previous.get("status") == "preparing")
    if submitting:
        config = external_budget.require(spec, "comfy-cloud")
        credits = config.get("max_job_credits")
        client.check_submission_budget(credits)
        if not run.is_relative_to(_work_runs(spec)):
            raise ValueError("A new Comfy Cloud submission must use the authorized work's runs directory")
    inputs = _checked_inputs(graph, run, inputs)
    assets = {key: Path(value).name for key, value in (models or {}).items()}
    binding = _binding(spec, run, graph, output, count, inputs, assets, kind)
    if completed:
        return _verified_outputs(run, visual.load(run / RESULT))
    if submitting:
        from clapperboard import workflow

        classes = sorted({node["class_type"] for node in graph.values()
                          if isinstance(node.get("class_type"), str)})
        uploads = tuple(path.name for path in inputs.values())
        result = workflow.validate(graph, object_info(spec, classes, client=client),
                                   require_output=True, uploads=uploads)
        if not result["valid"]:
            reasons = [*(f"{name}: unsupported" for name in result["unsupported"]), *result["errors"]]
            raise ValueError("Comfy Cloud workflow cannot run: " + "; ".join(reasons))
        key = external_budget.reserve(spec, "comfy-cloud", credits, key=binding["reservation"],
                                      must_be_new=previous is None)
        hashes = {(node, field): binding["inputs"][f"{node}:{field}"] for node, field in inputs}
        record = client.submit(graph, intent_path=intent_path, inputs=inputs, input_hashes=hashes,
                               idempotency_key=key, max_job_credits=credits)
        _settle(spec, binding, record)
        if record.get("submission_definitively_rejected"):
            raise ValueError("Comfy Cloud rejected the workflow; inspect the persisted intent")
    return _wait(client, spec, run, binding, timeout)


def input_bindings(graph, run):
    from clapperboard.comfy_cloud import FORMATS

    if not isinstance(graph, dict) or not all(isinstance(node, dict) for node in graph.values()):
        raise ValueError("A ComfyUI API-format workflow is required")
    rows = {}
    root = Path(run).resolve() / "input"
    for node, details in graph.items():
        class_type = details.get("class_type")
        field = FILE_INPUTS.get(class_type) if isinstance(class_type, str) else None
        if field is None:
            continue
        slots = details.get("inputs")
        name = slots.get(field) if isinstance(slots, dict) else None
        if not isinstance(name, str) or not name or Path(name).name != name or "/" in name or "\\" in name:
            raise ValueError("Comfy Cloud file inputs must use a staged workflow reference")
        path = root / name
        media = FORMATS.get(path.suffix.lower())
        kind = "video" if class_type == "LoadVideo" else "image"
        if path.resolve() != path or not path.is_file() or media is None or media[0] != kind:
            raise ValueError("Comfy Cloud file inputs must use a staged workflow reference of the matching media type")
        rows[(node, field)] = path
    return rows


def _checked_inputs(graph, run, inputs):
    staged = input_bindings(graph, run)
    if inputs is not None and {(node, field): Path(path).absolute() for (node, field), path in inputs.items()} != staged:
        raise ValueError("Comfy Cloud inputs do not match staged workflow references")
    return staged


def _template_index():
    try:
        with visual.LOCAL_HTTP.open(TEMPLATES + "index.json", timeout=15) as response:
            data = response.read(4_000_001)
        if len(data) > 4_000_000:
            raise ValueError
        return json.loads(data)
    except (OSError, ValueError) as exc:
        raise ValueError("Comfy Org public workflow template catalogue could not be read") from None


def templates(query=""):
    result = []
    try:
        for category in _template_index():
            for entry in category["templates"]:
                name = entry["name"]
                if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                    continue
                title = entry["title"]
                if query.casefold() in (name + " " + title).casefold():
                    result.append({"id": name, "title": title, "category": category["title"],
                                   "workflow_url": TEMPLATES + name + ".json"})
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Comfy Org public workflow template catalogue was malformed") from None
    external_budget.no_credentials(result)
    return {"source": TEMPLATES + "index.json", "cloud_availability": "check required nodes via discover",
            "templates": result}


def add_command(commands):
    command = commands.add_parser(
        "cloud", help="查詢 Comfy Cloud 並對帳已送出的工作",
        epilog="在 Studio 授權外部傳輸及設定預算。使用 COMFY_CLOUD_API_KEY，無須在命令列輸入金鑰。"
               "提交結果不明時，以 Cloud 工作 ID 搭配 status 或 resume，既有 run 不會重送。")
    command.add_argument("action", choices=("discover", "models", "templates", "billing", "status", "cancel", "resume"))
    command.add_argument("work")
    command.add_argument("--run", type=Path, help="原工作流輸出目錄")
    command.add_argument("--job-id", help="從 Comfy Cloud 取回的工作 ID，用於接續不明提交")
    command.add_argument("--node", action="append", default=[], help="discover 時列出指定節點的規格及模型選項")
    command.add_argument("--query", default="", help="templates 時以名稱或標題篩選")
    command.add_argument("--timeout", type=int, default=900)


def cli(args):
    spec = work.manifest(args.work)
    client = _client()
    if args.action in {"discover", "models", "templates", "billing"}:
        external_budget.require(spec, "comfy-cloud")
        if args.action == "templates":
            return templates(args.query)
        if args.action == "billing":
            return client.billing()
        return client.discover(required_nodes=MODEL_LOADERS if args.action == "models" else args.node)
    if args.run is None or args.timeout <= 0:
        raise ValueError("Comfy Cloud recovery requires the original --run and a positive timeout")
    run = args.run.resolve()
    binding = visual.load(run / BINDING)
    if binding["work"] != spec["work_id"]:
        raise ValueError("Comfy Cloud run belongs to another work")
    if args.action == "cancel":
        record = client.cancel(run / INTENT, job_id=args.job_id)
    else:
        record = client.status(run / INTENT, job_id=args.job_id)
    _settle(spec, binding, record)
    return (_wait(client, spec, run, binding, args.timeout) if args.action == "resume"
            else record | {"cost": _cost(spec, binding, record)})
