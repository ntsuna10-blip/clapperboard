"""Comfy Cloud v2 transport and local job receipts.

API contract: https://docs.comfy.org/api-reference/v2/overview
Discovery uses the Cloud-specific v1 features and object-info endpoints.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from clapperboard import headless
from clapperboard.produce import FFMPEG, _lock_guard, sha256, write_bytes


BASE_URL = "https://cloud.comfy.org"
API = "/api/v2"
PROVIDER = "comfy-cloud"
SCHEMA = "clapperboard-comfy-cloud/1"
TERMINAL = frozenset({"succeeded", "canceled", "failed", "expired"})
JOB_STATES = TERMINAL | {"queued", "running", "canceling"}
SUBMISSION_REJECTIONS = {422: {"invalid_workflow", "workflow_format_ui", "missing_asset"},
                         429: {"queue_full", "rate_limited"}}
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
SAFE_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
MAX_JSON = 64 * 1024**2
CREDIT_RATE_SOURCE = "https://support.comfy.org/articles/5846341390-how-credits-work-in-comfy"
CREDITS_PER_USD = 211
FORMATS = {
    ".png": ("image", "image/png", "png_pipe"),
    ".jpg": ("image", "image/jpeg", "jpeg_pipe"),
    ".jpeg": ("image", "image/jpeg", "jpeg_pipe"),
    ".webp": ("image", "image/webp", "webp_pipe"),
    ".gif": ("image", "image/gif", "gif"),
    ".mp4": ("video", "video/mp4", "mov"),
    ".mov": ("video", "video/quicktime", "mov"),
    ".webm": ("video", "video/webm", "matroska"),
    ".mkv": ("video", "video/x-matroska", "matroska"),
}


class ComfyCloudError(ValueError):
    """A sanitized provider or lifecycle error."""


class CloudSpendUnbounded(ComfyCloudError):
    """A live job has no enforceable upper credit bound."""


class _CloudHTTPError(ComfyCloudError):
    def __init__(self, status, code=None):
        self.status = status
        self.code = code
        super().__init__(f"Comfy Cloud returned HTTP {status}")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _digest(value):
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _money(amount, divisor):
    if type(amount) not in (int, float):
        return None
    value = Decimal(str(amount)) / divisor
    return format(value, "f") if value.is_finite() else None


def _identifier(value):
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ComfyCloudError("Comfy Cloud returned an invalid job or asset ID")
    return value


def _write_intent(path, record):
    write_bytes(path, _json_bytes(record) + b"\n", sync=True)


def _read_intent(path):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ComfyCloudError("Could not read the Comfy Cloud intent") from exc
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ComfyCloudError("Invalid Comfy Cloud intent schema")
    return value


@contextmanager
def _intent_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+b") as guard:
        try:
            _lock_guard(guard)
        except OSError:
            raise ComfyCloudError("The Comfy Cloud intent is in use") from None
        yield


def _valid_media_prefix(path, demuxer):
    with path.open("rb") as stream:
        header = stream.read(12)
    return {
        "png_pipe": header.startswith(b"\x89PNG\r\n\x1a\n"),
        "jpeg_pipe": header.startswith(b"\xff\xd8\xff"),
        "webp_pipe": header.startswith(b"RIFF") and header[8:12] == b"WEBP",
        "gif": header.startswith((b"GIF87a", b"GIF89a")),
        "mov": header[4:8] == b"ftyp",
        "matroska": header.startswith(b"\x1a\x45\xdf\xa3"),
    }[demuxer]


def _decode_media(path, demuxer):
    executable = str(FFMPEG) if FFMPEG.is_file() else shutil.which("ffmpeg")
    if not executable:
        raise ComfyCloudError("FFmpeg is required to validate Comfy Cloud media")
    try:
        subprocess.run([executable, "-nostdin", "-v", "error", "-xerror", "-err_detect", "explode",
                        "-protocol_whitelist", "file,pipe", "-f", demuxer, "-i", str(path),
                        "-map", "0:v:0", "-f", "null", "-"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=120,
                       **headless.options())
    except (OSError, subprocess.SubprocessError):
        raise ComfyCloudError("Downloaded Comfy Cloud media failed to decode") from None


class ComfyCloudClient:
    def __init__(self, api_key_env="COMFY_CLOUD_API_KEY", *, timeout=30, _base_url=None):
        if not isinstance(api_key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", api_key_env):
            raise ComfyCloudError("Comfy Cloud requires an environment variable name for credentials")
        if _base_url is not None and not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", _base_url):
            raise ComfyCloudError("A Comfy Cloud test origin must be a loopback HTTP URL")
        self.api_key_env = api_key_env
        self.base_url = _base_url or BASE_URL
        self._test_origin = _base_url
        self.timeout = timeout
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _credential(self):
        key = os.environ.get(self.api_key_env, "")
        if not key or not re.fullmatch(r"[\x21-\x7e]+", key):
            raise ComfyCloudError(f"A valid Comfy Cloud key is required in {self.api_key_env}")
        return key

    def _open(self, method, url, *, data=None, headers=None, auth=None):
        outgoing = dict(headers or {})
        if auth is not None:
            key = self._credential()
            if auth == "v2":
                outgoing["Authorization"] = f"Bearer {key}"
            else:
                outgoing["X-API-Key"] = key
        request = Request(url, data=data, headers=outgoing, method=method)
        try:
            return self._opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 302 and method == "GET" and auth == "v2":
                return exc
            code = None
            with exc:
                if exc.code in {422, 429}:
                    try:
                        response = json.loads(exc.read(32768))
                        value = response.get("error", {}).get("code")
                        if isinstance(value, str) and value in SUBMISSION_REJECTIONS[exc.code]:
                            code = value
                    except (ValueError, AttributeError, OSError, HTTPException):
                        pass
            raise _CloudHTTPError(exc.code, code) from None
        except (OSError, URLError, HTTPException):
            raise ComfyCloudError("Comfy Cloud request failed before a complete response") from None

    def _json(self, method, path, *, data=None, headers=None, auth="v2"):
        try:
            with self._open(method, self.base_url + path, data=data, headers=headers, auth=auth) as response:
                if response.status == 302:
                    raise ComfyCloudError("Unexpected redirect from Comfy Cloud")
                raw = response.read(MAX_JSON + 1)
            if len(raw) > MAX_JSON:
                raise ComfyCloudError("Comfy Cloud JSON response exceeds the size limit")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ComfyCloudError("Comfy Cloud returned an invalid JSON object")
            if self._credential().encode() in _json_bytes(value):
                raise ComfyCloudError("Comfy Cloud returned the configured API credential in its response")
            return value
        except (UnicodeError, json.JSONDecodeError, OSError, HTTPException):
            raise ComfyCloudError("Comfy Cloud returned an incomplete or invalid JSON response") from None

    def object_info(self, classes=None):
        """Read Cloud's node schema without contacting job or billing routes."""
        catalogue = self._json("GET", "/api/object_info", auth="v1")
        if not all(isinstance(name, str) and isinstance(definition, dict)
                   for name, definition in catalogue.items()):
            raise ComfyCloudError("Comfy Cloud returned invalid node definitions")
        if classes is None:
            return catalogue
        return {name: catalogue[name] for name in sorted(set(classes) & catalogue.keys())}

    def discover(self, required_nodes=()):
        features = self._json("GET", "/api/features", auth="v1")
        catalog = self.object_info()
        required = set(required_nodes)
        return {"provider": PROVIDER, "api_version": "v2", "features": features,
                "available_nodes": sorted(catalog), "missing_nodes": sorted(required - catalog.keys()),
                "nodes": {name: catalog[name] for name in sorted(required & catalog.keys())},
                "provider_enforced_credit_cap": False, "per_job_actual_credits": False}

    def billing(self):
        """Read the provider's workspace balance and most recent invoice-backed usage."""
        usage = self._json("GET", "/api/billing/usage/timeseries?group_by=product&granularity=month&months=1", auth="v1")
        summary = usage.get("summary")
        if not isinstance(summary, dict):
            raise ComfyCloudError("Comfy Cloud returned an invalid billing summary")
        available = None
        balance = summary.get("balance")
        if isinstance(balance, dict):
            currency = balance.get("currency")
            total = _money(balance.get("amount_micros"), 100)
            available = {"currency": currency, "available": total,
                         "prepaid": _money(balance.get("prepaid_balance_micros"), 100),
                         "subscription": _money(balance.get("cloud_credit_balance_micros"), 100)}
            if currency == "USD" and total is not None:
                available.update(credit_equivalent_at_published_rate=format(Decimal(total) * CREDITS_PER_USD, "f"),
                                 credits_per_usd=CREDITS_PER_USD, credit_rate_source=CREDIT_RATE_SOURCE)
        return {"provider": PROVIDER, "billed_spend_usd": _money(summary.get("spend_micros"), 1_000_000),
                "billed_spend_source": "workspace_invoices", "starting_on": usage.get("starting_on"),
                "ending_before": usage.get("ending_before"), "workspace_balance": available,
                "per_job_actual_credits": None, "pricing_url": "https://comfy.org/pricing",
                "billing_help_url": "https://docs.comfy.org/support/subscription/managing"}

    def check_submission_budget(self, max_job_credits):
        """Only a loopback test service can model an enforceable credit bound today."""
        if self._test_origin is None:
            raise CloudSpendUnbounded("Comfy Cloud does not publish an enforceable per-job credit cap")
        try:
            credits = Decimal(str(max_job_credits))
            if credits.is_finite() and credits > 0:
                return str(credits)
        except InvalidOperation:
            pass
        raise CloudSpendUnbounded("A positive per-job credit bound is required")

    def _upload(self, data, *, digest, suffix, content_type):
        boundary = f"clapperboard-{uuid4().hex}"
        name = f"clapperboard-{digest}{suffix}"
        parts = []
        for field, value in {"content_type": content_type, "file_path": name}.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                     f'Content-Type: {content_type}\r\n\r\n'.encode())
        parts.extend((data, f"\r\n--{boundary}--\r\n".encode()))
        asset = self._json("POST", f"{API}/assets", data=b"".join(parts), headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "Idempotency-Key": str(uuid4()),
        })
        return _identifier(asset.get("id"))

    def submit(self, workflow, *, intent_path, inputs=None, input_hashes=None,
               idempotency_key=None, max_job_credits=None):
        """Upload bound inputs and create at most one billable job for this intent."""
        path = Path(intent_path).resolve()
        if not path.exists():
            self.check_submission_budget(max_job_credits)
        key = self._credential()
        graph_bytes = _json_bytes(workflow)
        graph = json.loads(graph_bytes)
        if not isinstance(graph, dict) or not graph or not all(
            isinstance(node, dict) and isinstance(node.get("class_type"), str) and isinstance(node.get("inputs"), dict)
            for node in graph.values()
        ):
            raise ComfyCloudError("A ComfyUI API-format workflow is required")
        if key.encode() in graph_bytes:
            raise ComfyCloudError("The workflow contains the configured Comfy Cloud credential")
        graph_hash = hashlib.sha256(graph_bytes).hexdigest()
        with _intent_lock(path):
            record = _read_intent(path) if path.exists() else None
            if record:
                if graph_hash != record["graph_sha256"] or idempotency_key not in (None, record["local_idempotency_key"]):
                    raise ComfyCloudError("Existing Comfy Cloud intent belongs to another submission")
                if record["status"] == "submitting" and not record.get("job_id"):
                    raise ComfyCloudError("Submission outcome is unknown. Reconcile using the provider job ID")
            if input_hashes is not None and input_hashes.keys() != (inputs or {}).keys():
                raise ComfyCloudError("Comfy Cloud inputs do not match the work's workflow receipt")
            bindings = []
            source_paths = []
            for (node, field), source in sorted((inputs or {}).items()):
                source = Path(source)
                suffix = source.suffix.lower()
                info = FORMATS.get(suffix)
                if not info or field not in graph.get(node, {}).get("inputs", {}):
                    raise ComfyCloudError("Invalid Comfy Cloud input asset or workflow binding")
                checksum = sha256(source)
                if input_hashes is not None and checksum != input_hashes[(node, field)]:
                    raise ComfyCloudError("Comfy Cloud input changed after the work's workflow receipt was written")
                bindings.append({"node_id": node, "field": field, "sha256": checksum, "suffix": suffix})
                source_paths.append(source)
            if record:
                prior = [{name: value for name, value in item.items() if name != "asset_id"} for item in record["inputs"]]
                if inputs is not None and bindings != prior:
                    raise ComfyCloudError("Existing Comfy Cloud intent has different input pins")
                if record.get("job_id") or record["status"] == "rejected":
                    return self._refresh(path, record) if record.get("job_id") else record
            credit_limit = self.check_submission_budget(max_job_credits)
            intent_key = idempotency_key if idempotency_key is not None else (
                record["local_idempotency_key"] if record else str(uuid4())
            )
            if not isinstance(intent_key, str) or not SAFE_KEY.fullmatch(intent_key) or key in intent_key:
                raise ComfyCloudError("Invalid Comfy Cloud idempotency key")
            if record and (bindings != prior or credit_limit != record["max_job_credits"]):
                raise ComfyCloudError("Existing Comfy Cloud intent has different input pins or credit bound")
            if not record:
                record = {"schema": SCHEMA, "provider": PROVIDER, "status": "preparing", "job_id": None,
                          "graph_sha256": graph_hash, "inputs": bindings, "local_idempotency_key": intent_key,
                          "max_job_credits": credit_limit, "actual_credits": None, "outputs": [], "downloads": [],
                          "submission_definitively_rejected": False}
                _write_intent(path, record)

            uploaded = {(binding["sha256"], binding["suffix"]): binding["asset_id"]
                        for binding in record["inputs"] if "asset_id" in binding}
            for binding, source in zip(record["inputs"], source_paths):
                if "asset_id" not in binding:
                    suffix = binding["suffix"]
                    checksum = binding["sha256"]
                    asset_id = uploaded.get((checksum, suffix))
                    if asset_id is None:
                        with source.open("rb") as stream:
                            data = stream.read(150_000_001)
                        if not data or len(data) > 150_000_000 or hashlib.sha256(data).hexdigest() != checksum:
                            raise ComfyCloudError("Comfy Cloud input is empty, oversized, or changed during upload")
                        asset_id = self._upload(data, digest=checksum, suffix=suffix, content_type=FORMATS[suffix][1])
                        uploaded[(checksum, suffix)] = asset_id
                    binding["asset_id"] = asset_id
                    _write_intent(path, record)
                graph[binding["node_id"]]["inputs"][binding["field"]] = {
                    "__type": "core/ASSET", "info": {"id": binding["asset_id"]},
                }
            record["submitted_graph_sha256"] = _digest(graph)
            record["status"] = "submitting"
            _write_intent(path, record)
            try:
                job = self._json("POST", f"{API}/jobs", data=_json_bytes({"workflow": graph}), headers={
                    "Content-Type": "application/json", "Idempotency-Key": intent_key,
                })
            except _CloudHTTPError as exc:
                if exc.status in {400, 401, 402, 403, 404} or exc.code in SUBMISSION_REJECTIONS.get(exc.status, ()):
                    record.update(status="rejected", submission_definitively_rejected=True, actual_credits="0",
                                  http_status=exc.status)
                    _write_intent(path, record)
                    return record
                raise
            record["job_id"] = _identifier(job.get("id"))
            _write_intent(path, record)
            return self._update(path, record, job)

    def _update(self, path, record, job):
        if _identifier(job.get("id")) != record["job_id"] or job.get("status") not in JOB_STATES:
            raise ComfyCloudError("Comfy Cloud returned an unexpected job or state")
        received = job.get("outputs")
        if not isinstance(received, list):
            raise ComfyCloudError("Comfy Cloud returned an invalid output list")
        outputs = []
        for item in received:
            if not isinstance(item, dict) or item.get("job_id") not in (None, record["job_id"]):
                raise ComfyCloudError("Comfy Cloud returned an invalid output")
            _identifier(item.get("id"))
            fields = {name: item[name] for name in ("id", "node_id", "name", "type", "content_type", "size_bytes", "hash")
                      if name in item and isinstance(item[name], (int, str))}
            outputs.append(fields)
        record.update(status=job["status"], outputs=outputs)
        _write_intent(path, record)
        return record

    def _refresh(self, path, record, *, job_id=None):
        known = record.get("job_id")
        if job_id and known != job_id:
            if known or record["status"] != "submitting":
                raise ComfyCloudError("Cannot bind a different provider job ID to this intent")
            job_id = _identifier(job_id)
            graph = self._json("GET", f"{API}/jobs/{job_id}/workflow")
            if graph.get("format") != "api" or _digest(graph.get("workflow")) != record.get("submitted_graph_sha256"):
                raise ComfyCloudError("The provider job workflow does not match the submitted workflow")
            record["job_id"] = job_id
        if record.get("job_id"):
            job_id = _identifier(record["job_id"])
            job = self._json("GET", f"{API}/jobs/{job_id}")
            return self._update(path, record, job)
        return record

    def status(self, intent_path, *, job_id=None):
        path = Path(intent_path).resolve()
        with _intent_lock(path):
            return self._refresh(path, _read_intent(path), job_id=job_id)

    def cancel(self, intent_path, *, job_id=None):
        path = Path(intent_path).resolve()
        with _intent_lock(path):
            record = _read_intent(path)
            if job_id is not None:
                record = self._refresh(path, record, job_id=job_id)
            if not record.get("job_id"):
                raise ComfyCloudError("Cancellation requires the provider job ID")
            if record["status"] in TERMINAL:
                return record
            job_id = _identifier(record["job_id"])
            return self._update(path, record, self._json("POST", f"{API}/jobs/{job_id}/cancel"))

    def _download_response(self, asset_id):
        url = f"{self.base_url}{API}/assets/{asset_id}/content"
        response = self._open("GET", url, auth="v2")
        if response.status != 302:
            return response
        try:
            with response:
                location = urljoin(url, response.headers.get("Location", ""))
            destination = urlsplit(location)
            origin = f"{destination.scheme}://{destination.netloc}"
            valid = (destination.hostname and not destination.username and not destination.password
                     and (destination.port is None or 0 < destination.port <= 65535))
            if not valid or self._credential() in unquote(location) or (
                destination.scheme != "https" and origin != self._test_origin
            ):
                raise ValueError
        except ValueError:
            raise ComfyCloudError("Comfy Cloud returned an invalid asset download redirect") from None
        return self._open("GET", location)

    def download(self, intent_path, destination, *, kind, output_node=None, output_index=0, validate=None):
        """Download a succeeded job output and record the local path and SHA-256."""
        path = Path(intent_path).resolve()
        target = Path(destination).resolve()
        media = FORMATS.get(target.suffix.lower())
        if media is None or media[0] != kind or not isinstance(output_index, int) or output_index < 0:
            raise ComfyCloudError("The requested Comfy Cloud output format or index is invalid")
        with _intent_lock(path):
            record = _read_intent(path)
            if record["status"] != "succeeded":
                record = self._refresh(path, record)
            if record["status"] != "succeeded":
                raise ComfyCloudError("Comfy Cloud job has not succeeded")
            matching = [item for item in record["outputs"] if item.get("type") == kind
                        and (output_node is None or item.get("node_id") == str(output_node))]
            if output_index >= len(matching):
                raise ComfyCloudError("Comfy Cloud job has no matching output at that index")
            asset = matching[output_index]
            asset_id = _identifier(asset.get("id"))
            expected_size = asset.get("size_bytes")
            if type(expected_size) is not int or expected_size <= 0 or asset.get("content_type") != media[1]:
                raise ComfyCloudError("Comfy Cloud output has an invalid size or media type")
            pins = record["downloads"]
            prior = next((pin for pin in pins if pin["path"] == str(target)), None)
            if target.exists():
                if not prior or prior["asset_id"] != asset_id or prior["sha256"] != sha256(target):
                    raise ComfyCloudError("Output path already exists and does not match the pinned Cloud output")
                return prior
            if prior and prior["asset_id"] != asset_id:
                raise ComfyCloudError("Output path is pinned to a different Cloud asset")
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    digest = hashlib.sha256()
                    total = 0
                    try:
                        with self._download_response(asset_id) as response:
                            content_type = response.headers.get_content_type()
                            if response.status != 200 or content_type not in {media[1], "application/octet-stream"}:
                                raise ComfyCloudError("Comfy Cloud download returned an unexpected media response")
                            for chunk in iter(lambda: response.read(1024**2), b""):
                                total += len(chunk)
                                if total > expected_size:
                                    raise ComfyCloudError("Comfy Cloud download exceeded its asset size")
                                stream.write(chunk)
                                digest.update(chunk)
                    except (OSError, HTTPException):
                        raise ComfyCloudError("Comfy Cloud download failed before receiving the full asset") from None
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.close()
                    if total != expected_size or not _valid_media_prefix(temporary, media[2]):
                        raise ComfyCloudError("Downloaded Comfy Cloud media did not match its asset metadata")
                    _decode_media(temporary, media[2])
                    if validate is not None and validate(temporary) is False:
                        raise ComfyCloudError("Downloaded Comfy Cloud media failed validation")
                    pin = {"provider": PROVIDER, "job_id": record["job_id"], "asset_id": asset_id,
                           "node_id": asset.get("node_id"), "content_type": media[1], "path": str(target),
                           "size": total, "sha256": digest.hexdigest(), "actual_credits": record["actual_credits"],
                           "provider_asset_hash": asset.get("hash"),
                           "submitted_graph_sha256": record["submitted_graph_sha256"]}
                    if prior and prior["sha256"] != pin["sha256"]:
                        raise ComfyCloudError("Re-downloaded bytes do not match the pinned Cloud output")
                    if prior is None:
                        pins.append(pin)
                        _write_intent(path, record)
                    os.link(temporary, target)
                    return prior or pin
                finally:
                    stream.close()
                    temporary.unlink(missing_ok=True)
