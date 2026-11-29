"""Technical QC for an existing episode video. Browser export has been retired."""
import json
import subprocess

from episode_review import check_review_format
from media_runtime import BIN
from production.review_video_qc import quality_check, require_zero_origin

FPS, FRAMES = 24, 2112
DECODE_TIMEOUT = 5 * 60


def verify_video(video, approved_mix):
    probe = subprocess.run([
        str(BIN / "ffprobe.exe"), "-v", "error", "-show_streams", "-show_format",
        "-show_program_version", "-of", "json", str(video),
    ], check=True, capture_output=True, timeout=20)
    result = json.loads(probe.stdout)
    check_review_format(result)
    require_zero_origin(result)
    result["format"].pop("filename", None)
    checks = quality_check(video, approved_mix, frames=FRAMES, fps=FPS, timeout=DECODE_TIMEOUT)
    return result, checks


if __name__ == "__main__":
    raise SystemExit("COMFY_ONLY: submit a registered Comfy workflow for video generation.")
