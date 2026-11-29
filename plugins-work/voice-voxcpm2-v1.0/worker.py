import json, sys
import numpy as np
import voxcpm

request = json.loads(sys.stdin.read() or "{}")
text = (request.get("text") or "").strip()
if not text:
    print(json.dumps({"ok": False, "failure": "protocol_error", "error": "text required"}))
    raise SystemExit(0)
import wave
model = voxcpm.VoxCPM.from_pretrained(request.get("model") or r"<models-dir>/VoxCPM2",
                                      load_denoiser=False, local_files_only=True,
                                      device=request.get("device") or "cuda")
audio = model.generate(text=text, cfg_value=2.0,
                       inference_timesteps=int(request.get("timesteps") or 10))
rate = int(getattr(model, "sample_rate", 0) or 16000)
out = request["out_wav"]
pcm = np.clip(np.asarray(audio).reshape(-1), -1.0, 1.0)
with wave.open(out, "wb") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    handle.writeframes((pcm * 32767).astype(np.int16).tobytes())
print(json.dumps({"ok": True, "wav": out, "rate": rate, "samples": int(pcm.shape[0])}))
