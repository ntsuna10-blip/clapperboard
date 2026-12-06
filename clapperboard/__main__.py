import sys
from importlib import import_module


COMMANDS = {
    "pilot-visibility": ("pilot_visibility", "main", "核對試拍主體面積、對比與 Qwen4 視覺判決"),
    "observe": ("observed", "main", "從影像辨識物件並寫入觀測收據"),
    "director": ("director_providers", "main", "查詢或設定主導演與委派供應者"),
    "context": ("context_compile", "main", "編譯任務上下文、定址證據及查詢依賴"),
    "capability": ("operational_knowledge", "main", "查詢已驗證的操作能力"),
    "repair": ("operational_knowledge", "main", "查詢或登錄修復經驗"),
    "art-direction": ("art_direction", "main", "提案、覆審或採納作品藝術方向"),
    "art-brief": ("art_direction", "main", "查詢藝術方向、鏡頭與受眾研究"),
    "art-lesson": ("art_direction", "main", "登錄有證據的藝術經驗"),
    "visual": ("visual", "cli", "查視覺知識、組合提示詞及製作鏡頭候選"),
    "mesh": ("mesh", "main", "生成、整理及採納 3D 素材"),
    "ai-review": ("ai_review", "main", "檢查 Basalt 或執行 AI 預審"),
    "shot-review": ("shot_review", "main", "查看、對照或採納單鏡頭"),
    "studio": ("studio", "main", "開啟本機逐鏡審閱介面"),
    "sound": ("sound", "main", "Generate local score and ambience from authored audio cues"),
    "audio-check": ("audio_check", "main", "量測交付響度與混音"),
    "delivery": ("delivery", "main", "List and review formal film deliveries"),
    "assemble": ("assemble", "main", "依分鏡組接採納的鏡頭"),
    "edit": ("edit", "main", "預覽或輸出剪輯與混音"),
    "salvage": ("salvage", "main", "依失敗碼執行後製修復階梯（L0–L4）"),
    "comfyui": ("comfy_locate", "main", "搜尋本機已安裝的 ComfyUI 並寫入設定"),
    "ffmpeg": ("ffmpeg_command", "main", "安裝或檢查 FFmpeg"),
    "tela": ("tela", "main", "選配引擎 Tela（MiniMax-H3）：安裝、狀態與生成"),
    "dependencies": ("dependencies", "main", "選配引擎與模型：狀態、ComfyUI 一鍵安裝與模型下載"),
    "doctor": ("diagnose", "doctor", "唯讀檢查必要工具、索引與本機端點"),
    "maintain": ("maintain", "main", "本機 Qwen4 維護：作業診斷與程式修補"),
    "diagnose": ("diagnose", "main", "診斷 Blender、渲染、顯示與 GPU"),
    "audit": ("audit", "main", "稽核作品與製片收據"),
}


def main(argv=None) -> int:
    from clapperboard import utf8_stdio

    if argv is None:
        utf8_stdio()
    args = sys.argv[1:] if argv is None else list(argv)
    from clapperboard.cli_output import machine_args, run_json

    requested = machine_args(args)
    if requested is not None:
        return run_json(_dispatch, requested)
    return _dispatch(args)


def _dispatch(args):
    if args and args[0] in ("--version", "-V"):
        from clapperboard import version_string
        print(version_string())
        return 0
    if args and (command := COMMANDS.get(args[0])):
        from clapperboard.cli_output import identify_command

        identify_command(args[0])
        module_name, handler_name, _ = command
        handler = getattr(import_module(f"clapperboard.{module_name}"), handler_name)
        if module_name in {"art_direction", "operational_knowledge"}:
            return handler(args[0], args[1:])
        return handler(args[1:]) or 0

    from clapperboard.produce import main as produce_main
    return produce_main(args, delegated_commands=COMMANDS)


if __name__ == "__main__":
    raise SystemExit(main())
