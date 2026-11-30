"""Offline, resumable dialogue preparation for a released queue item."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import wave

from episode_animatic import bounded_read
from ls5_paths import MODEL_ROOT
from production.dialogue_window import capacity_ms, placement, window_ms
from production.story_quality import DialogueBeat, caption_srt, mix_pcm, pcm
from production.story_queue import AUDIO_DIR, body_json, child_id
from production.yoko_story import RECIPE_FILE, read_file

ROOT = Path(__file__).resolve().parents[1]
RATE = 48000
MAX_TAKE = 8 * 1024 * 1024


class VoiceWaiting(ValueError):
    pass


def runtime():
    interpreter = Path(os.environ.get("LS5_QUEUE_VOICE_PYTHON", str(
        ROOT / ".tools/vox-native-tts/Scripts/python.exe")))
    model = MODEL_ROOT / "VoxCPM2"
    asr = Path(os.environ.get("LS5_QUEUE_ASR_MODEL", str(
        ROOT / ".tools/faster-whisper-small/536b0662742c02347bc0e980a01041f333bce120")))
    missing = [name for name, path in (("VOX_RUNTIME", interpreter), ("VOX_WEIGHTS", model / "model.safetensors"),
                                       ("ASR_WEIGHTS", asr / "model.bin")) if not path.is_file()]
    from production.caption_translate import missing_runtime
    missing += missing_runtime()
    if missing:
        raise VoiceWaiting("MISSING_LOCAL_AUDIO_DEPENDENCIES: " + ", ".join(missing))
    return interpreter.resolve(), model.resolve(), asr.resolve()


def publish(path, body):
    if path.exists():
        if bounded_read(path, len(body)) != body:
            raise ValueError("Frozen queue audio output changed")
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        name = Path(stream.name)
        stream.write(body)
    try:
        name.rename(path)
    finally:
        name.unlink(missing_ok=True)


def wav_bytes(samples):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(samples)
    return buffer.getvalue()


def pin_at(folder, name, body):
    publish(folder / name, body)
    return {"path": name, "sha256": sha256(body).hexdigest()}


FROZEN_BINDING_KEYS = ("text", "speaker", "voice_id", "basis", "limit_ms", "operation_id")


def frozen_binding(binding):
    """The receipt-stable part of a take binding; older receipts keep only these keys."""
    try:
        return {key: binding[key] for key in FROZEN_BINDING_KEYS}
    except (KeyError, TypeError) as error:
        raise ValueError("Dialogue binding is incomplete") from error


def binding_matches(binding, expected):
    if frozen_binding(binding) != frozen_binding(expected):
        return False
    # The shot-local window is additive: receipts written before it existed stay valid.
    return "window_ms" not in binding or binding["window_ms"] == expected.get("window_ms")


def take_limit_ms(request):
    """Admissible duration of a take: shot-local window when present, frozen cue otherwise."""
    value = request.get("window_ms", request["limit_ms"])
    if type(value) is not int or value <= 0:
        raise ValueError("Dialogue take window must be a positive whole number of milliseconds")
    return value


def read_take(proof_path, expected):
    if not proof_path.exists():
        return None
    proof = json.loads(bounded_read(proof_path, 64 * 1024))
    if not binding_matches(proof["binding"], expected):
        raise ValueError("Dialogue attempt no longer matches the locked cue")
    if proof.get("status") == "ACCEPTED":
        proof["samples"] = pcm(bounded_read(proof_path.with_suffix(".wav"), MAX_TAKE), "generated dialogue")
        if sha256(proof["samples"]).hexdigest() != proof["sha256"]:
            raise ValueError("Original dialogue attempt changed")
    return proof


def take_binding(operation, index, attempt, cue, card, window_ms=None):
    binding = {"text": cue.text, "speaker": cue.speaker, "voice_id": str(card.voice_operation_id),
               "basis": card.reference_audio.model_dump(mode="json"), "limit_ms": cue.end_ms - cue.start_ms,
               "operation_id": child_id(operation, f"voice:{index}:{attempt}")}
    if window_ms is not None:
        binding["window_ms"] = window_ms
    return binding


def publish_take_request(path, binding):
    """Adopt the shot-local window into a pending take request; never replace a finished one."""
    if path.exists():
        try:
            prior = json.loads(bounded_read(path, 64 * 1024))
            if prior == binding:
                return
            pending = ("window_ms" in binding and "window_ms" not in prior
                       and frozen_binding(prior) == frozen_binding(binding))
        except (ValueError, TypeError, KeyError):
            pending = False
        if not pending:
            raise ValueError("Frozen queue audio output changed")
        path.unlink()
    publish(path, body_json(binding))


def take(queue, absolute, operation, index, attempt, cue, card, *, allow_new, window_ms=None):
    voice = absolute / "input" / f"{index:04d}-{attempt}.json"
    binding = take_binding(operation, index, attempt, cue, card, window_ms)
    proof_path = absolute / "takes" / voice.stem / "receipt.json"
    if proof := read_take(proof_path, binding):
        return proof, False
    if not allow_new:
        return None, False
    python, model, asr = runtime()
    queue.update(operation, "PREPARING_AUDIO", shot=cue.shot, dialogue_operation_id=binding["operation_id"])
    publish_take_request(voice, binding)
    launch = [sys.executable, "-X", "utf8", "-B", "-m", "production.queue_voice", "guarded",
              queue.jobs.db_uri, operation, str(python), str(model), str(asr), str(voice), str(proof_path)]
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    # A named Windows job ties model workers to the guard lease and releases capacity on worker exit.
    try:
        result = subprocess.run(launch, cwd=ROOT, env=env, capture_output=True, timeout=190,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise VoiceWaiting("LOCAL_VOICE_WORKER_TIMEOUT") from error
    if result.returncode:
        reason = result.stdout.decode("utf-8", errors="strict").strip().splitlines()
        raise VoiceWaiting(reason[-1] if reason and result.returncode == 3 else "LOCAL_VOICE_RUNTIME_UNAVAILABLE")
    proof = read_take(proof_path, binding)
    if proof is None:
        raise ValueError("Offline dialogue worker returned no receipt")
    return proof, True


def prepare_audio(queue, folder, operation, recipe):
    from production.queue_voice_recovery import recovered_take

    audio = folder / AUDIO_DIR
    audio.mkdir(parents=True, exist_ok=True)
    for name in ("input", "takes"):
        (audio / name).mkdir(exist_ok=True)
    projected = recipe.story(operation)
    fps = projected.draft.fps
    shots = {shot.number: shot for shot in projected.draft.shots}
    dialogue = list(recipe.dialogue)
    num_samples = projected.draft.total_frames * RATE // projected.draft.fps
    dry = bytearray(num_samples * 2)
    beats = []
    evidence = []
    generated = False
    for index, cue in enumerate(dialogue):
        shot = shots.get(cue.shot)
        if shot is None:
            raise ValueError(f"Shot {cue.shot}: dialogue is outside the locked timeline")
        allowed = window_ms(shot, fps)
        card = recipe.characters[cue.speaker]
        read_file(folder, card.reference_audio.path, MAX_TAKE, card.reference_audio.sha256)
        for attempt in range(2):
            proof, fresh = take(queue, audio, operation, index, attempt, cue, card,
                                allow_new=not generated, window_ms=allowed)
            if proof is None:
                return False
            generated = generated or fresh
            evidence.append({key: proof[key] for key in ("binding", "status", "quality", "engine") if key in proof})
            if proof["status"] == "ACCEPTED":
                samples = proof["samples"]
                break
            if proof.get("quality", {}).get("action") == "RETIME":
                raise ValueError(f"Shot {cue.shot}: RETIME_REQUIRED; preserved dialogue exceeds its shot window")
        else:
            recovery = recovered_take(folder, operation, index, proof["binding"],
                                      capacity_ms(cue, shot, fps, dialogue=dialogue))
            if recovery is None:
                raise ValueError(f"Shot {cue.shot}, dialogue operation {proof['binding']['operation_id']}: "
                                 "speech recognition or duration did not validate after one retry")
            record, samples = recovery
            evidence.append({"status": "RECOVERED", **record})
        duration = len(samples) // 96
        if not samples or len(samples) % 960 or duration > allowed:
            raise ValueError(f"Shot {cue.shot}: generated dialogue is outside its shot window")
        start_ms, end_ms = placement(duration, cue, shot, fps, dialogue=dialogue)
        recording = pin_at(folder, f"{AUDIO_DIR}/line-{index:04d}.wav", wav_bytes(samples))
        dry[start_ms * 96:end_ms * 96] = samples
        beats.append(recipe.beat(operation, index, cue, recording, end_ms, start_ms=start_ms))
    beats = bilingual(queue, audio, operation, recipe.dialogue, beats)
    dry_track = pin_at(folder, f"{AUDIO_DIR}/dialogue.wav", wav_bytes(dry))
    soundtrack = bytes(dry)
    if recipe.mix_bed is not None:
        bed = recipe.mix_bed
        soundtrack = mix_pcm(dry, pcm(read_file(folder, bed.path, num_samples * 2 + 4096, bed.sha256), "mix bed"))
    sound = {
        "soundtrack": pin_at(folder, f"{AUDIO_DIR}/soundtrack.wav", wav_bytes(soundtrack)),
        "subtitles": pin_at(folder, f"{AUDIO_DIR}/sound-captions.srt", caption_srt(beats)),
    }
    actual = recipe.story(operation, sound=(sound, dry_track), dialogue=beats)
    actual.quality.verify_media(actual, lambda file, maximum: read_file(
        folder, file.path, maximum, file.sha256), MAX_TAKE)
    publish(audio / "receipt.json", body_json({"operation_id": operation, "attempts": evidence}))
    (folder / RECIPE_FILE).parent.mkdir(exist_ok=True)
    publish(folder / RECIPE_FILE, actual.model_dump_json().encode())
    return True


def bilingual(queue, audio, operation, cues, beats):
    """Add the local English translation below every locked Chinese subtitle."""
    from production.caption_translate import TranslationWaiting, translate
    if beats:
        queue.update(operation, "PREPARING_AUDIO", step="english_subtitles")
    try:
        english = translate(queue.data, audio, operation, cues, publish)
    except TranslationWaiting as error:
        raise VoiceWaiting(str(error)) from error
    return [DialogueBeat.model_validate_json(json.dumps({**beat.model_dump(mode="json"), "text_en": text_en}))
            for beat, text_en in zip(beats, english, strict=True)]


def synthesize(model_path, asr_path, request_path, output_path):
    import numpy as np
    import torch
    from faster_whisper import WhisperModel
    from scipy.signal import resample_poly
    from math import gcd
    from voxcpm import VoxCPM
    from production.locked_dialogue_review import transcribe

    request = json.loads(bounded_read(request_path, 64 * 1024))
    workspace = request_path.parents[3]
    basis = request["basis"]
    read_file(workspace, basis["path"], MAX_TAKE, basis["sha256"])
    seed = int(request["operation_id"].replace("-", "")[:8], 16)
    np.random.seed(seed)
    torch.set_num_threads(2)
    torch.set_num_interop_threads(2)
    torch.manual_seed(seed)
    engine = VoxCPM.from_pretrained(str(model_path), load_denoiser=False, optimize=False)
    sound = np.asarray(engine.generate(text=request["text"].replace("\n", ""),
                                       reference_wav_path=str(workspace / basis["path"]),
                                       cfg_value=2.0, inference_timesteps=10), dtype=np.float32)
    rate = engine.tts_model.sample_rate
    del engine
    torch.cuda.empty_cache()
    if sound.ndim != 1 or not sound.size or not np.isfinite(sound).all() or sound.size > rate * 30:
        raise ValueError("Invalid offline voice model output")
    common = gcd(rate, RATE)
    sound = resample_poly(sound, RATE // common, rate // common)
    recognizer = WhisperModel(str(asr_path), device="cpu", compute_type="int8",
                              cpu_threads=2, local_files_only=True)
    quality = transcribe(recognizer, resample_poly(sound, 1, 3), [request["text"]])
    from importlib.metadata import version

    proof = {"binding": request, "status": "REJECTED", "quality": quality, "engine": {
        "voxcpm": version("voxcpm"), "faster-whisper": version("faster-whisper"), "torch": version("torch"),
        "model": model_path.name, "asr_model": asr_path.name,
    }}
    samples = np.round(np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes()
    frame_count = len(samples) // 2
    padded = len(samples) + (-len(samples) % 960)
    quality.update(sample_rate=RATE, frame_count=frame_count,
                   duration_ms=frame_count * 1000 / RATE)
    if not samples or not any(samples):
        quality["flags"].append("confirmed_silence")
        quality["action"] = "REPAIR_AUDIO"
    elif padded > take_limit_ms(request) * 96:
        quality["flags"].append("exceeds_shot_duration")
        quality["action"] = "RETIME"
        candidate = wav_bytes(samples)
        candidate_path = output_path.with_name(f"{output_path.stem}-retime.wav")
        publish(candidate_path, candidate)
        quality["retime_wav"] = {"filename": candidate_path.name, "sha256": sha256(candidate).hexdigest()}
    else:
        quality["action"] = "CONTINUE"
        samples = samples.ljust(padded, b"\0")
        proof.update(status="ACCEPTED", sha256=sha256(samples).hexdigest())
        publish(output_path.with_suffix(".wav"), wav_bytes(samples))
    publish(output_path, body_json(proof))


def guarded(db_uri, parent, python, model, asr, request, output):
    from gpu_guard import GPUResourceGuard
    from production import plugin_resources
    from uuid import uuid4

    # Admission asks the shared resource contract, not a private constant: the measured
    # VoxCPM2 floor is 8 GiB (declared by the installed manifest since G13), and the same
    # number is used by the plugin preflight, so the two cannot drift apart again.
    requested_mib = plugin_resources.requirement("voice.voxcpm2", {})["vram_mib"]
    guard = GPUResourceGuard(db_uri)
    lease = str(uuid4())
    reason = guard.admit_local_review(lease, parent, requested_mib=requested_mib)
    if reason != "CLAIMED":
        print(reason)
        return 3
    outcome = "FAILED"
    try:
        receipt = Path(output)
        with TemporaryDirectory(dir=receipt.parent.parent, prefix=".take-") as temporary:
            attempt = Path(temporary) / "attempt"
            attempt.mkdir()
            subprocess.run([python, "-X", "utf8", "-B", "-m", "production.queue_voice", "engine",
                            model, asr, request, str(attempt / receipt.name)], check=True, timeout=175,
                           creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                                          getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)))
            attempt.rename(receipt.parent)
        outcome = "COMPLETED"
        return 0
    finally:
        guard.resolve_terminal(lease, lease, outcome)


if __name__ == "__main__":
    if sys.argv[1] == "guarded":
        raise SystemExit(guarded(*sys.argv[2:]))
    if sys.argv[1] == "engine":
        synthesize(*map(Path, sys.argv[2:]))

