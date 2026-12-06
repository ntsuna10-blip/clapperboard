"""`clapperboard ffmpeg install` — fetch FFmpeg into the runtime directory."""
from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    from clapperboard import ffmpeg_tool

    parser = argparse.ArgumentParser(prog="clapperboard ffmpeg", description="安裝或檢查 FFmpeg")
    commands = parser.add_subparsers(dest="action", required=True)
    install = commands.add_parser("install", help="下載 FFmpeg 到 runtime/ffmpeg（安裝程式與 Studio 共用）")
    install.add_argument("--dir", default=None)
    args = parser.parse_args(argv)
    try:
        result = ffmpeg_tool.install(args.dir)
    except Exception as exc:  # noqa: BLE001 - the CLI reports the reason instead of a traceback
        print(f"FFmpeg 安裝失敗：{type(exc).__name__}: {exc}")
        return 1
    print(f"FFmpeg 已就緒：{result['path']}")
    return 0
