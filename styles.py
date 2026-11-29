from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field


Medium = Literal["2D 插畫動畫", "3D 動畫觀感", "電影寫實", "水彩繪本", "2D 圖解"]
Genre = Literal["科普", "短劇", "喜劇", "冒險"]
Mood = Literal["溫馨", "夢幻", "輕快", "緊張"]
World = Literal["日常", "奇幻", "魔法", "科幻"]
Camera = Literal["平穩慢移", "定鏡反應", "電影敘事", "宏觀探索"]
Note = Annotated[str, Field(max_length=400)]


class StyleProfile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: Literal[1] = 1
    medium: Medium
    genre: Genre
    mood: Mood
    secondary_mood: Mood | None = None
    world: World
    camera: Camera
    strength: int = Field(default=60, ge=0, le=100)
    palette: Note = ""
    lighting: Note = ""
    rhythm: Note = ""
    voice: Note = ""
    music: Note = ""
    constraints: Note = ""
    references: Note = ""


CHOICES = {
    "medium": get_args(Medium), "genre": get_args(Genre), "mood": get_args(Mood),
    "secondary_mood": get_args(Mood), "world": get_args(World), "camera": get_args(Camera),
}
PRESETS = {
    "科普解說": StyleProfile(medium="2D 圖解", genre="科普", mood="輕快", world="日常", camera="宏觀探索"),
    "2D 喜劇": StyleProfile(medium="2D 插畫動畫", genre="喜劇", mood="輕快", world="日常", camera="定鏡反應"),
    "3D 溫馨短劇": StyleProfile(medium="3D 動畫觀感", genre="短劇", mood="溫馨", world="日常", camera="平穩慢移"),
    "夢幻水彩": StyleProfile(medium="水彩繪本", genre="短劇", mood="夢幻", world="奇幻", camera="平穩慢移"),
    "奇幻冒險": StyleProfile(medium="2D 插畫動畫", genre="冒險", mood="緊張", world="奇幻", camera="電影敘事"),
    "魔法故事": StyleProfile(medium="3D 動畫觀感", genre="冒險", mood="夢幻", world="魔法", camera="電影敘事"),
}
STORY_RULES = {
    "科普": "先核對事實，再規劃問題、例子與圖解；保留原核准對白。",
    "短劇": "標記人物動機與情緒轉折，讓表情和停頓帶出節拍。",
    "喜劇": "安排鋪陳、反差及反應停頓；笑點從人物選擇自然發生。",
    "冒險": "交代目標、障礙與行動後果，讓場景中的因果可辨識。",
}
STAGE_IDS = ("script", "board", "image", "edit", "camera", "video", "voice", "music", "compose")


def get_catalog() -> dict:
    return {
        "version": 1,
        "choices": CHOICES,
        "presets": {name: profile.model_dump() for name, profile in PRESETS.items()},
    }


def compile_style(profile: StyleProfile) -> dict:
    mood = "、".join(dict.fromkeys(value for value in (profile.mood, profile.secondary_mood) if value))
    stages = [
        ("劇本", f"依{profile.world}世界規則呈現{mood}氛圍。{STORY_RULES[profile.genre]}", ("rhythm",)),
        ("分鏡", f"按{profile.camera}規劃景別、視線與反應鏡頭；敘事類型為{profile.genre}。", ("rhythm", "references")),
        ("圖片生成", f"以{profile.medium}製作{profile.world}場景；以材質與色彩呈現{mood}。", ("palette", "lighting", "references", "constraints")),
        ("圖片編輯", f"保持角色、場景和道具識別，將絕對必要的修改限制在{profile.medium}的外觀。", ("palette", "lighting", "references", "constraints")),
        ("鏡頭", f"以{profile.camera}設計機位與運動，保持視線、畫軸及畫面方向。", ("rhythm",)),
        ("影片", f"以{profile.medium}呈現動作，遵守{profile.camera}與{mood}；保留既定時長及連續性。", ("rhythm", "references", "constraints")),
        ("語音", f"以{mood}安排表演節奏與停頓，保留核准台詞及角色聲線。", ("voice", "rhythm")),
        ("音樂", f"以{mood}規劃音樂與留白，讓情緒鋪陳配合{profile.genre}。", ("music", "rhythm")),
        ("後製", f"依{profile.genre}與{mood}控制剪輯，保護台詞清晰度與字幕安全區。", ("palette", "music", "constraints")),
    ]
    labels = {"palette": "色盤", "lighting": "光線", "rhythm": "節奏", "voice": "語音表演",
              "music": "配樂", "constraints": "負面限制", "references": "參考素材"}
    compiled = []
    for stage_id, (capability, guidance, keys) in zip(STAGE_IDS, stages, strict=True):
        notes = [f"{labels[key]}　{getattr(profile, key)}" for key in keys if getattr(profile, key).strip()]
        reason = (
            "核准影片工作流須把配方接到正向輸入。登記後可在原操作查實際參數。"
            if stage_id == "video" else "這項能力目前只產生指引，尚未接入可套用配方的執行器。"
        )
        if stage_id in {"image", "edit"}:
            reason = "綁定首集的新圖片候選可明選套用配方。生成前須登記核准的 Comfy 圖形。"
        compiled.append({"stage_id": stage_id, "capability": capability, "prompt_guidance": "\n".join([guidance, *notes]),
                         "effective_parameters": {}, "blocked_reason": reason})
    return {
        "compiler_version": 1,
        "style_strength": profile.strength,
        "stages": compiled,
        "notice": "風格強度是創作意圖。模型參數待核准轉接器設定。",
    }


def freeze_workflow_style(profile, nodes, *, locked_source):
    compiled = compile_style(profile)
    stages = {stage["stage_id"]: stage for stage in compiled["stages"]}
    frozen = {}
    messages = {
        "LOCKED_SOURCE": "沿用首集定稿，這組配方保留為草稿參考。",
        "BOUND_TEXT": "核准影片工作流須使用這段文字。登記後可查實際參數，配方強度無數值對應。",
        "BOUND_IMAGE_TEXT": "此圖片節點已選擇套用配方。核准圖形須使用此正向提示，配方強度無數值對應。",
        "GUIDANCE_ONLY": "這項能力目前提供提示參考，仍待接入可套用配方的執行器。",
    }
    for node in nodes:
        stage = stages[node.kind]
        if locked_source and node.apply_image_style:
            state = "BOUND_IMAGE_TEXT"
        elif locked_source:
            state = "LOCKED_SOURCE"
        else:
            state = "BOUND_TEXT" if node.kind == "video" else "GUIDANCE_ONLY"
        frozen[str(node.id)] = {**stage, "prompt_mode": state, "blocked_reason": messages[state]}
        if state in {"BOUND_TEXT", "BOUND_IMAGE_TEXT"}:
            frozen[str(node.id)]["prompt_suffix"] = "\n\n".join(filter(None, (node.prompt.strip(), stage["prompt_guidance"])))
    return {"compiler_version": compiled["compiler_version"], "style_strength_intent": profile.strength, "nodes": frozen}


def image_style_prompt(snapshot, node_id):
    stage = snapshot.get("style_plan", {}).get("nodes", {}).get(str(node_id), {})
    if stage.get("stage_id") in {"image", "edit"} and stage.get("prompt_mode") == "BOUND_IMAGE_TEXT":
        return stage["prompt_suffix"]
    return ""


def video_prompt_suffix(snapshot, node_id):
    if snapshot is not None:
        stage = snapshot.get("style_plan", {}).get("nodes", {}).get(str(node_id), {})
        if stage.get("stage_id") == "video" and stage.get("prompt_mode") == "BOUND_TEXT":
            return stage["prompt_suffix"]
    return ""
