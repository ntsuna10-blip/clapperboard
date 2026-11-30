import json, sys
from faster_whisper import WhisperModel

request = json.loads(sys.stdin.read() or "{}")
model_dir = request["model_dir"]
audio = request["audio"]
language = request.get("language") or "zh"
model = WhisperModel(model_dir, device="cpu", compute_type="int8")
segments, info = model.transcribe(audio, language=language, beam_size=1, vad_filter=False)
rows = [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip()} for s in segments]
print(json.dumps({"ok": True, "language": info.language, "duration": round(info.duration, 3), "segments": rows},
                 ensure_ascii=False))
