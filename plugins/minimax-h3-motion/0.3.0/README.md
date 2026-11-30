# MiniMax H3 Motion

L1 workflow-template plugin for the installed ComfyUI MiniMax H3 nodes.

- Workflow: workflow.json (based on the installed ComfyUI H3 image-to-video blueprint).
- No model weights, LoRA, engine or runtime are bundled.
- Motion LoRAs listed in motion_presets.json are optional and currently not present
  locally; do not stack them blindly.
- The plugin declares semantic motion capabilities for the core resolver, but it is
  not claimed as production-accepted until a real H3 call and media check pass.
- 12 GiB VRAM requires the low_vram profile; do not use high-VRAM graphs.
- Preserve locked dialogue, voice, timeline and director-adopted results.

Source references:
- https://huggingface.co/MiniMaxAI/MiniMax-H3
- https://huggingface.co/Comfy-Org/MiniMax-H3
- https://github.com/Yzmblog/DMAD
- https://huggingface.co/Renedffd/DMAD
- https://huggingface.co/JOKER141/H3-Fight-Flow-Fight-Interaction-LoRA
