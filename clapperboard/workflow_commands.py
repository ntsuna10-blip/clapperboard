"""Read target catalogues and route edited workflows through the existing visual tools."""
from __future__ import annotations

import json
import os
import re
import sys
from argparse import Namespace
from pathlib import Path
from urllib.parse import quote, urlsplit

from clapperboard import ai_review, cloud_visual, director_providers, external_budget, visual, work, workflow
from clapperboard.produce import ProduceError, digest

LOCAL_COMFY = "http://127.0.0.1:8188"
MODEL_FOLDERS = ("checkpoints", "loras", "vae", "vae_approx", "text_encoders", "diffusion_models",
                 "clip_vision", "style_models", "embeddings", "controlnet", "upscale_models",
                 "latent_upscale_models", "model_patches", "audio_encoders", "background_removal",
                 "frame_interpolation", "geometry_estimation")


def _local_url(value):
    try:
        address = urlsplit(value or os.environ.get("CLAPPERBOARD_COMFYUI_URL") or LOCAL_COMFY)
        if (address.scheme != "http" or address.hostname not in {"127.0.0.1", "::1", "localhost"}
                or address.username is not None or address.path not in {"", "/"}
                or address.query or address.fragment or not address.port):
            raise ValueError
    except ValueError:
        raise ValueError("ComfyUI 端點須為明確連接埠的 loopback HTTP 根網址") from None
    # Resolve localhost without DNS or proxy involvement.
    host = "[::1]" if address.hostname == "::1" else "127.0.0.1"
    return f"http://{host}:{address.port}"


def read_object_info(target, local_url=None, *, work_id=None, classes=None):
    requested = None if classes is None else sorted(set(classes))
    if requested is not None and any(
            not item or len(item) > 140 or item in {".", ".."} or re.search(r"[/\\%\x00-\x1f]", item)
            for item in requested):
        raise ValueError("object_info 節點名稱無效")
    if target == "cloud":
        if not work_id:
            raise ValueError("雲端節點目錄須指定作品")
        return cloud_visual.object_info(work.manifest(work_id), requested)
    if target != "local":
        raise ValueError("未知的工作流目標")
    base = _local_url(local_url)
    if requested is None:
        return visual.request_json(base + "/object_info")
    info = {}
    for item in requested:
        row = visual.request_json(f"{base}/object_info/{quote(item, safe='')}")
        if item in row:
            info[item] = row[item]
    return info


def _classes(graph, operations=()):
    return {node["class_type"] for node in graph.values()} | {
        operation["class_type"] for operation in operations
        if operation.get("op") in {"add", "replace"}
    }


def commit_operations(work_id, graph, operations, target, *, parent=None, local_url=None):
    info = read_object_info(target, local_url, work_id=work_id, classes=_classes(graph, operations))
    edited = workflow.apply(graph, operations, info)
    return workflow.save(work_id, edited, object_info=info, parent=parent, operations=operations)


def _operation_schema():
    def required(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}

    name = {"type": "string", "minLength": 1, "maxLength": 140}
    rows = {
        "add": {"class_type": name, "inputs": {"type": "string"}},
        "delete": {},
        "replace": {"class_type": name, "inputs": {"type": "string"}},
        "set": {"input": name, "value": {"type": "string"}},
        "unset": {"input": name},
        "connect": {"input": name, "source": name, "output": {"type": "integer", "minimum": 0}},
    }
    options = [required({"op": {"type": "string", "enum": [op]}, "id": name, **fields})
               for op, fields in rows.items()]
    return required({"operations": {"type": "array", "minItems": 1, "maxItems": 40,
                                    "items": {"anyOf": options}}})


def _planner_operations(result):
    operations = []
    for row in result["operations"]:
        operation = dict(row)
        for field in ("inputs", "value"):
            if field in operation:
                operation[field] = (director_providers.parse_result(operation[field]) if field == "inputs"
                                    else json.loads(operation[field]))
        operations.append(operation)
    return operations


def _planner_session(spec, selected, timeout):
    if selected == "deepseek":
        external_budget.require(spec, "deepseek")
        direction = {"provider": "deepseek", "delegates": []}
    else:
        direction = {"provider": "openai-compatible", "delegates": [],
                     "providers": {"openai-compatible": {"endpoint": ai_review.DEFAULT_BASALT_ENDPOINT,
                                                          "model": ai_review.DEFAULT_MODEL_ALIAS}}}
    return director_providers.Session(spec | {"director": direction}, timeout=timeout)


@director_providers.exclusive
def direct_workflow(work_id, graph, instruction, target, *, parent=None, local_url=None,
                    allowed_classes=(), provider="basalt", timeout=120, retry_command=None):
    info = read_object_info(target, local_url, work_id=work_id, classes=_classes(graph) | set(allowed_classes))
    if not info:
        raise ValueError("請提供目前節點或至少一種可用的 --node-class")
    schema = _operation_schema()
    node_specs = {name: {field: row[field] for field in ("input", "output") if field in row}
                  for name, row in info.items()}
    context = {"schema_name": "comfy_workflow_operations", "max_tokens": 1536, "no_thinking": True,
               "messages": [
                   {"role": "system", "content": (
                       "Propose small edits to a ComfyUI API workflow. Use catalog classes, inputs and links only. "
                       "Do not render, upload, install nodes, or touch unrequested nodes. "
                       "Encode inputs as a JSON object string and value as a JSON value string. "
                       "A link is a connect operation. Use stable existing node IDs. Return operations only.")},
                   {"role": "user", "content": visual.stable_json(
                       {"instruction": instruction, "target": target, "workflow": graph, "object_info": node_specs})}
               ]}
    spec = work.manifest(work_id)
    session = _planner_session(spec, provider, timeout)
    if provider == "deepseek":
        external_budget.no_credentials({"instruction": instruction, "workflow": graph})

    def validate(result):
        workflow.apply(graph, _planner_operations(result), info)
        return result

    result, director = visual.visual_task(work_id, session, "non_art_edit", context, schema, validate,
                                          retry_command=retry_command)
    operations = _planner_operations(result)
    version = workflow.save(work_id, workflow.apply(graph, operations, info), object_info=info,
                            parent=parent, operations=operations)
    return {"version": version, "director": director}


def _work_inputs(work_id, graph, bindings):
    declared = {node["inputs"]["image"] for node in graph.values() if node["class_type"] == "LoadImage"}
    source = work.manifest_path(work_id).parent.resolve()
    inputs = {}
    for expression in bindings:
        name, separator, relative = expression.partition("=")
        if (separator != "=" or name not in declared or name in inputs
                or not re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:png|jpg|jpeg|webp)", name, re.IGNORECASE)
                or not relative or Path(relative).is_absolute()):
            raise ValueError("--input 須指定圖中使用的安全檔名=作品來源相對路徑")
        path = work.external_path(source, relative)
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("參考圖不存在或超過 32 MiB")
        inputs[name] = path
    if inputs.keys() != declared:
        raise ValueError("每個 LoadImage 必須有對應的 --input 作品素材")
    return inputs


def _run_directory(work_id, run_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise ValueError("工作流執行 ID 無效")
    return work.external_path(work.ROOT.resolve(), f"runs/works/{work_id}/workflow-runs/{run_id}")


def run_control(args):
    work.manifest(args.work)
    run = _run_directory(args.work, args.run_id)
    binding = visual.load(work.external_path(run, "binding.json"))
    if binding["work"] != args.work:
        raise ValueError("執行收據與作品不符")
    if binding["target"] == "cloud":
        return cloud_visual.cli(Namespace(work=args.work, action=args.workflow_action, run=run,
                                          job_id=args.job_id, timeout=args.timeout))
    state_path = work.external_path(run, "local-state.json")
    cancel_path = work.external_path(run, "cancel.request")
    receipt_path = work.external_path(run, "receipt.json")
    if receipt_path.is_file():
        receipt = visual.load(receipt_path)
        return {**receipt, **work.workflow_output_status(run, receipt)}
    state = visual.load(state_path) if state_path.is_file() else {"state": "NOT_STARTED"}
    if args.workflow_action == "cancel" and state["state"] == "RUNNING":
        visual.write(cancel_path, b"cancel")
    if cancel_path.is_file() and state["state"] == "RUNNING":
        state = {"state": "CANCEL_REQUESTED"}
    return {"binding": binding, **state, "cost": {"currency": "credits", "amount": 0}}


def _run_local(args, graph, run, inputs):
    state = work.external_path(run, "local-state.json")
    cancelled = work.external_path(run, "cancel.request").is_file
    if cancelled():
        raise visual.WorkflowCancelled("本機執行已取消；請用新的執行 ID 重試")
    from clapperboard import dependencies

    model_root = dependencies.execution_roots(args.model_root,runtime=visual.RUNTIME)[0]
    directories = {name: f"{name}/_catalogue" for name in MODEL_FOLDERS}
    python = args.python or visual.DEFAULT_PYTHON
    visual.save(state, {"state": "RUNNING"})
    from clapperboard.gpu import GPUQueueTimeout

    def queued(reason):
        visual.save(state, {"state": "QUEUED", **reason})

    metrics = {}
    try:
        with visual.comfy_server(python.resolve(), model_root, run, cpu=args.cpu, model_files=directories,
                                 metrics=metrics, on_wait=queued) as base:
            visual.save(state, {"state": "RUNNING"})
            info = read_object_info("local", base, classes=_classes(graph))
            report = workflow.validate(graph, info, require_output=True, uploads=inputs)
            if not report["valid"]:
                raise ValueError(f"工作流無法在本機執行：{report}")
            outputs = visual.run_workflow(base, graph, run, args.count, args.timeout,
                                          output=args.output, kind=args.kind, cancelled=cancelled)
    except GPUQueueTimeout as exc:
        visual.save(state, {"state": "QUEUED", "reason": str(exc), "metrics": metrics})
        raise
    except (visual.WorkflowCancelled, KeyboardInterrupt):
        visual.save(state, {"state": "CANCELLED"})
        raise
    except Exception as exc:
        visual.save(state, {"state": "FAILED", "error": str(exc)})
        raise
    return {"outputs": outputs, "cost": {"currency": "credits", "amount": 0}, **({"metrics": metrics} if metrics else {})}


def execute_version(args):
    spec = work.manifest(args.work)
    graph = workflow.load(args.work, args.version)
    output_type = "SaveVideo" if args.kind == "video" else "SaveImage"
    if graph.get(args.output, {}).get("class_type") != output_type:
        raise ValueError(f"輸出節點須為 {output_type}")
    run = _run_directory(args.work, args.run_id)
    if args.target == "cloud" and not args.shot:
        raise ValueError("雲端僅可為正式作品鏡頭提交，須指定 --shot")
    if args.shot:
        storyboard = work.external_path(work.manifest_path(args.work).parent,
                                        spec["production"].get("storyboard", "storyboard.json"))
        if args.shot not in {shot["id"] for shot in visual.load(storyboard)["shots"]}:
            raise ValueError("--shot 不在此作品分鏡")
    if args.target == "cloud":
        external_budget.require(spec, "comfy-cloud")
    inputs = _work_inputs(args.work, graph, args.input)
    binding = {"work": args.work, "shot": args.shot, "target": args.target, "version": args.version,
               "output": args.output, "kind": args.kind, "count": args.count,
               "inputs": {name: {"path": path.relative_to(work.manifest_path(args.work).parent.resolve()).as_posix(),
                                 "sha256": visual.digest(path.read_bytes())} for name, path in inputs.items()}}
    run.mkdir(parents=True, exist_ok=True)
    receipt = work.external_path(run, "receipt.json")
    with visual.exclusive(run / ".decision.lock"):
        intent = work.external_path(run, "binding.json")
        if intent.is_file():
            if visual.load(intent) != binding:
                raise ValueError("執行 ID 已綁定不同工作流、鏡頭或素材")
        else:
            visual.save(intent, binding)
        if receipt.is_file():
            prior = visual.load(receipt)
            status = work.workflow_output_status(run, prior)
            if status["first_error"]:
                raise ValueError(status["first_error"])
            return prior
        visual.save(run / "workflow.json", graph)
        stage = work.external_path(run, "input")
        stage.mkdir(exist_ok=True)
        for name, source in inputs.items():
            data = source.read_bytes()
            if visual.digest(data) != binding["inputs"][name]["sha256"]:
                raise ValueError("作品素材在定址後已變更")
            visual.write(work.external_path(stage, name), data)
        if args.target == "cloud":
            result = cloud_visual.execute(spec, run, graph, args.output, args.count,
                                          inputs=cloud_visual.input_bindings(graph, run), timeout=args.timeout, kind=args.kind)
        else:
            result = _run_local(args, graph, run, inputs)
        record = {"schema": 1, "kind": "comfy-workflow-run", "binding": binding,
                  "binding_sha256": digest(binding), **result}
        visual.save(receipt, record)
        return record


def add_command(commands):
    parser = commands.add_parser("workflow", help="編輯、驗證、復原與執行 ComfyUI API 工作流")
    actions = parser.add_subparsers(dest="workflow_action", required=True)
    for name in ("catalog", "validate", "import", "edit", "direct", "show", "history", "restore",
                 "recipe-save", "run", "layers", "repair", "consistency", "status", "cancel", "resume"):
        command = actions.add_parser(name)
        command.add_argument("work")
        if name not in {"show", "history", "recipe-save", "status", "cancel", "resume", "layers", "repair",
                        "consistency"}:
            command.add_argument("--target", choices=("local", "cloud"), default="local")
        if name in {"catalog", "validate", "import", "edit", "direct", "restore"}:
            command.add_argument("--comfy-url", help="本機 ComfyUI loopback 根網址")
        if name in {"catalog", "direct"}:
            command.add_argument("--node-class", action="append", default=[])
        if name in {"validate", "import"}:
            command.add_argument("graph", type=Path)
        if name in {"restore", "show", "run"}:
            command.add_argument("version")
        if name in {"edit", "direct"}:
            command.add_argument("--base", help="原始工作流版本；省略時由空圖建立")
        if name == "edit":
            choice = command.add_mutually_exclusive_group(required=True)
            choice.add_argument("--operations", type=Path)
            choice.add_argument("--recipe")
        if name == "direct":
            command.add_argument("--instruction", required=True)
            command.add_argument("--provider", choices=("basalt", "deepseek"), default="basalt")
            command.add_argument("--timeout", type=int, default=120)
        if name == "recipe-save":
            command.add_argument("name")
            command.add_argument("operations", type=Path)
        if name in {"status", "cancel", "resume"}:
            command.add_argument("--run-id", required=True)
            command.add_argument("--job-id", help="不明雲端提交的供應者工作 ID")
            command.add_argument("--timeout", type=int, default=60)
        if name == "run":
            command.add_argument("--run-id", required=True)
            command.add_argument("--shot")
            command.add_argument("--output", required=True)
            command.add_argument("--kind", choices=("image", "video"), default="image")
            command.add_argument("--input", action="append", default=[], metavar="名稱=作品來源相對路徑")
            command.add_argument("--count", type=int, choices=range(1, 17), default=1)
            command.add_argument("--timeout", type=int, default=900)
            command.add_argument("--cpu", action="store_true")
            command.add_argument("--python", type=Path)
            command.add_argument("--model-root", type=Path, default=visual.models_root())
        if name in {"layers", "repair", "consistency"}:
            command.add_argument("--run-id", required=True)
        if name == "layers":
            command.add_argument("--shot", required=True)
            command.add_argument("--frame", type=int)
            command.add_argument("--width", type=int)
            command.add_argument("--height", type=int)
            command.add_argument("--from-take", help="Use an existing verified full-resolution frame as the base plate")
        if name == "repair":
            command.add_argument("--layer-run", required=True)
            command.add_argument("--candidate-run", required=True)
            command.add_argument("--candidate-index", type=int, default=0)
        if name == "consistency":
            command.add_argument("--layer-run", required=True, action="append")
            command.add_argument("--vision-receipt")


def cli(args):
    action = args.workflow_action
    if action in {"layers", "repair", "consistency"}:
        from clapperboard import scoped_visual
        from subprocess import SubprocessError

        run = _run_directory(args.work, args.run_id)
        try:
            if action == "layers":
                return scoped_visual.layers(args.work, args.shot, run, args.frame, args.width, args.height,
                                           args.from_take)
            if action == "consistency":
                return scoped_visual.consistency(args.work, [_run_directory(args.work, value) for value in args.layer_run],
                                                  run, args.vision_receipt)
            return scoped_visual.repair(args.work, _run_directory(args.work, args.layer_run),
                                        _run_directory(args.work, args.candidate_run), run, args.candidate_index)
        except SubprocessError as exc:
            raise ValueError(f"Workflow image verification failed: {exc}") from exc
    if action == "history":
        return {"current": workflow.current(args.work), "versions": workflow.history(args.work)}
    if action == "show":
        return workflow.load(args.work, args.version)
    if action == "recipe-save":
        return workflow.save_recipe(args.work, args.name, visual.load(args.operations))
    if action == "run":
        return execute_version(args)
    if action in {"status", "cancel", "resume"}:
        return run_control(args)
    if action == "catalog":
        return read_object_info(args.target, args.comfy_url, work_id=args.work, classes=args.node_class or None)
    if action in {"validate", "import", "restore"}:
        graph = workflow.load(args.work, args.version) if action == "restore" else visual.load(args.graph)
        info = read_object_info(args.target, args.comfy_url, work_id=args.work, classes=_classes(graph))
        if action == "validate":
            return workflow.validate(graph, info)
        if action == "restore":
            return workflow.restore(args.work, args.version, object_info=info)
        return workflow.save(args.work, graph, object_info=info)
    graph = workflow.load(args.work, args.base) if args.base else {}
    if action == "edit":
        operations = workflow.load_recipe(args.work, args.recipe) if args.recipe else visual.load(args.operations)
        return commit_operations(args.work, graph, operations, args.target, parent=args.base, local_url=args.comfy_url)
    retry = [sys.executable, "-m", "clapperboard", "visual", "workflow", "direct", args.work,
             "--instruction", args.instruction, "--target", args.target, "--provider", args.provider,
             "--timeout", str(args.timeout)]
    if args.base:
        retry += ["--base", args.base]
    if args.comfy_url:
        retry += ["--comfy-url", args.comfy_url]
    for node in args.node_class:
        retry += ["--node-class", node]
    return direct_workflow(args.work, graph, args.instruction, args.target, parent=args.base,
                           local_url=args.comfy_url, allowed_classes=args.node_class,
                           provider=args.provider, timeout=args.timeout, retry_command=retry)
