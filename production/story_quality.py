"""Frozen character, performance and caption inputs for new Yoko productions."""
from array import array
from hashlib import sha256
import sys
from io import BytesIO
from typing import Annotated, Literal
import wave

from pydantic import Field, UUID4, model_validator

from episode_assets import DIGEST, TEXT
from production.review_subtitles import RANGE, milliseconds, timecode
from story_draft import AssetId, Record


class LocalFile(Record):
    path: Annotated[str, Field(min_length=1, max_length=4096)]
    sha256: DIGEST


class CharacterCard(Record):
    frontal: LocalFile
    three_quarter: LocalFile
    full_body: LocalFile
    image_operation_id: UUID4
    reference_audio: LocalFile
    voice_operation_id: UUID4
    voice_version: TEXT
    rights: TEXT


class DialogueBeat(Record):
    shot: Annotated[int, Field(ge=1)]
    speaker: AssetId
    operation_id: UUID4
    voice_operation_id: UUID4
    recording: LocalFile
    start_ms: Annotated[int, Field(ge=0, multiple_of=10)]
    end_ms: Annotated[int, Field(gt=0, multiple_of=10)]
    text: Annotated[str, Field(min_length=1, max_length=33)]
    # English line from the local translation receipt; absent on monolingual works.
    text_en: Annotated[str | None, Field(default=None, max_length=85, exclude_if=lambda value: value is None)]

    @model_validator(mode="after")
    def validate_caption(self):
        lines = self.text.split("\n")
        if (not 1 <= len(lines) <= 2 or any(not 1 <= len(line.strip()) <= 16 for line in lines)
                or any(ord(char) < 32 and char != "\n" for char in self.text)
                or any(char in self.text for char in "{}<>\\")
                or self.start_ms >= self.end_ms):
            raise ValueError("字幕須為有效時間內的純文字，一至兩行，每行最多 16 字")
        if self.text_en is not None and not english_caption(self.text_en):
            raise ValueError("英文字幕須為一至兩行可列印 ASCII，每行最多 42 字元")
        return self


class StoryQuality(Record):
    characters: dict[AssetId, CharacterCard]
    dialogue_track: LocalFile
    dialogue: Annotated[list[DialogueBeat], Field(max_length=500)]
    mix_bed: LocalFile | None = None
    pilot_shots: Annotated[list[int], Field(min_length=1, max_length=8)]
    video_model: Literal["ltx-2.5", "h3-ref2va"] = "ltx-2.5"

    def check_story(self, story):
        shots = {shot.number: shot for shot in story.draft.shots}
        if set(self.characters) != {code for code in story.references if code.startswith("C")}:
            raise ValueError("各常駐角色須有唯一人物卡")
        voice_ids = [card.voice_operation_id for card in self.characters.values()]
        voice_hashes = [card.reference_audio.sha256 for card in self.characters.values()]
        if len(set(voice_ids)) != len(voice_ids) or len(set(voice_hashes)) != len(voice_hashes):
            raise ValueError("不同人物卡須有各自的聲線與原音")
        if (not set(self.pilot_shots) <= shots.keys()
                or sorted(set(self.pilot_shots)) != self.pilot_shots):
            raise ValueError("試鏡清單須為存在且依序唯一的鏡號")
        for number, shot in shots.items():
            if len(shot.assets) > 5:
                raise ValueError(f"第 {number} 鏡最多採用五個角色、場景及道具槽")
        if len(shots) > 1 and not any(n + 1 in self.pilot_shots for n in self.pilot_shots):
            raise ValueError("試鏡須含一組相鄰鏡頭以檢查接鏡")
        routes = story.video_routes
        if self.video_model == "ltx-2.5":
            valid_route = not routes
        else:
            valid_route = (set(routes) == {str(n) for n in shots}
                           and len({route.resolution for route in routes.values()}) == 1
                           and all(route.mode == "ref2va" for route in routes.values()))
        if not valid_route:
            raise ValueError("全片須使用同一影片模型、模式與解析度")
        prior_end = 0
        ids = set()
        by_shot = {}
        transcript = {number: [] for number in shots}
        for beat in self.dialogue:
            shot = shots.get(beat.shot)
            card = self.characters.get(beat.speaker)
            if shot is None or card is None or beat.speaker not in shot.assets:
                raise ValueError(f"第 {beat.shot} 鏡的說話者未綁定該鏡人物卡")
            if beat.voice_operation_id != card.voice_operation_id:
                raise ValueError(f"第 {beat.shot} 鏡的聲線原操作與 {beat.speaker} 人物卡不符")
            fps = story.draft.fps
            if (beat.start_ms < prior_end or beat.start_ms * fps < shot.start_frame * 1000
                    or beat.end_ms * fps > shot.end_frame * 1000 or beat.operation_id in ids):
                raise ValueError(f"第 {beat.shot} 鏡對白時間重疊、超出鏡頭或重複綁定原音")
            if beat.text.replace("\n", "") not in story.draft.script.replace("\n", ""):
                raise ValueError(f"第 {beat.shot} 鏡台詞與定稿不符")
            ids.add(beat.operation_id)
            prior_end = beat.end_ms
            by_shot.setdefault(beat.shot, set()).add(beat.speaker)
            transcript[beat.shot].append(beat)
        for number, shot in shots.items():
            spoken = transcript[number]
            tagged = "|" in shot.dialogue or len(by_shot.get(number, ())) > 1
            if tagged:
                declared = [(item.partition("|")[0].strip(), "".join(item.partition("|")[2].split()))
                            for item in shot.dialogue.splitlines()]
                actual = [(beat.speaker, "".join(beat.text.split())) for beat in spoken]
                matches = declared == actual
            else:
                matches = "".join("".join(beat.text for beat in spoken).split()) == "".join(shot.dialogue.split())
            if not matches:
                raise ValueError(f"第 {number} 鏡對白角色或逐句清單與分鏡核准台詞不符")
        for count in (1, 2):
            examples = {number for number, speakers in by_shot.items() if len(speakers) == count}
            if examples and not examples.intersection(self.pilot_shots):
                raise ValueError("試鏡須包含作品已有的單人表演與雙人換話案例")

    def verify_characters(self, story, read, image_limit):
        from PIL import Image
        for code, card in self.characters.items():
            if len({pin.sha256 for pin in (card.frontal, card.three_quarter, card.full_body)}) != 3:
                raise ValueError(f"{code} 人物卡須有三個不同視角")
            views = [read(pin, image_limit) for pin in (card.frontal, card.three_quarter, card.full_body)]
            for body in views:
                with Image.open(BytesIO(body)) as image:
                    image.verify()
            anchor = story.references[code].sha256
            if anchor != card.frontal.sha256 and anchor != sha256(character_sheet(views)).hexdigest():
                raise ValueError(f"{code} 已採用圖與人物卡正面或定裝圖表不符")
            pcm(read(card.reference_audio, 8 * 1024 * 1024), code)

    def verify_media(self, story, read, image_limit):
        self.verify_characters(story, read, image_limit)
        length = story.draft.total_frames * 48000 // story.draft.fps
        dry = pcm(read(self.dialogue_track, length * 2 + 4096), "獨立對白")
        if len(dry) != length * 2:
            raise ValueError("獨立對白音軌與時間軸長度不符")
        prior_end = 0
        for beat in self.dialogue:
            start, end = beat.start_ms * 96, beat.end_ms * 96
            part = pcm(read(beat.recording, end - start + 4096), f"第 {beat.shot} 鏡")
            if part != dry[start:end] or not any(part) or any(dry[prior_end:start]):
                raise ValueError(f"第 {beat.shot} 鏡採用原音與對白音軌不符，或有未登記對白")
            prior_end = end
        if any(dry[prior_end:]):
            raise ValueError("獨立對白音軌包含未登記的原音")
        soundtrack = pcm(read(story.audio.soundtrack, length * 2 + 4096), "最終混音")
        expected_sound = dry
        if self.mix_bed is not None:
            bed = pcm(read(self.mix_bed, length * 2 + 4096), "音效配樂")
            if len(bed) != len(dry):
                raise ValueError("音效配樂與獨立對白時間軸不符")
            expected_sound = mix_pcm(dry, bed)
        if soundtrack != expected_sound:
            raise ValueError("成片混音與已鎖定的對白及音效配樂不符")
        expected = caption_srt(self.dialogue)
        if read(story.audio.subtitles, 128 * 1024) != expected:
            raise ValueError("字幕與採用台詞及動畫節拍不符")



def mix_pcm(dry, bed):
    dialogue, effects = array("h", dry), array("h", bed)
    if sys.byteorder != "little":
        dialogue.byteswap()
        effects.byteswap()
    mix = array("h", (max(-32768, min(32767, voice + effect))
                      for voice, effect in zip(dialogue, effects, strict=True)))
    if sys.byteorder != "little":
        mix.byteswap()
    return mix.tobytes()


def character_sheet(views):
    from PIL import Image, ImageOps
    canvas = Image.new("RGB", (1536, 768), (224, 224, 224))
    for index, body in enumerate(views):
        with Image.open(BytesIO(body)) as source:
            photo = ImageOps.exif_transpose(source).convert("RGB")
        photo = ImageOps.contain(photo, (496, 752), Image.Resampling.LANCZOS)
        canvas.paste(photo, (index * 512 + (512 - photo.width) // 2, (768 - photo.height) // 2))
    output = BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue()


def pcm(body, label):
    try:
        with wave.open(BytesIO(body), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 48000):
                raise ValueError(f"{label} 須採單聲道 48 kHz PCM16 WAV")
            data = source.readframes(source.getnframes())
            if not data or len(data) != source.getnframes() * 2:
                raise ValueError(f"{label} 的 WAV 不完整")
            return data
    except (EOFError, wave.Error) as error:
        raise ValueError(f"{label} 的 WAV 無法讀取") from error


EN_LINE = 42


def english_caption(text):
    lines = text.split("\n")
    return (1 <= len(lines) <= 2 and all(line and line == line.strip() and len(line) <= EN_LINE for line in lines)
            and all(32 <= ord(char) < 127 for line in lines for char in line)
            and not any(char in text for char in "{}<>\\"))


def wrap_english(text):
    """Fold one translated sentence into at most two balanced subtitle lines."""
    words = text.split()
    whole = " ".join(words)
    if len(whole) <= EN_LINE:
        return whole
    best = None
    for cut in range(1, len(words)):
        top, bottom = " ".join(words[:cut]), " ".join(words[cut:])
        if len(top) <= EN_LINE and len(bottom) <= EN_LINE and (
                best is None or abs(len(top) - len(bottom)) < best[0]):
            best = (abs(len(top) - len(bottom)), f"{top}\n{bottom}")
    if best is None:
        raise ValueError("English subtitle does not fit two lines")
    return best[1]


def caption_srt(beats):
    return "".join(
        f"{i}\n{timecode(beat.start_ms)} --> {timecode(beat.end_ms)}\n{beat.text}"
        + (f"\n{beat.text_en}" if beat.text_en else "") + "\n\n"
        for i, beat in enumerate(beats, 1)
    ).encode("utf-8")


def ass_time(ms):
    hours, rest = divmod(ms // 10, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, centiseconds = divmod(rest, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{centiseconds:02}"


def caption_ass(srt, width, height, family="Microsoft JhengHei"):
    scale = min(width / 1440, height / 2560) if width < height else height / 1920
    font = max(1, round(64 * scale))
    outline = max(1, round(5 * scale))
    margin_x, margin_y = round(width * 80 / 1440), round(height * 150 / 2560)
    en_font, en_outline = max(1, round(44 * scale)), max(1, round(4 * scale))
    events, bilingual = [], False
    text = srt.decode("utf-8-sig").strip()
    for cue in text.split("\n\n") if text else ():
        _, times, *lines = cue.splitlines()
        match = RANGE.fullmatch(times)
        if not match or any(char in line for line in lines for char in "\\{}<>"):
            raise ValueError("字幕包含無法安全轉換的樣式或時間")
        start, end = milliseconds(match.groups()[:4]), milliseconds(match.groups()[4:])
        span = f"Dialogue: 0,{ass_time(start)},{ass_time(end)},"
        chinese, english = split_bilingual(lines)
        if english:
            bilingual = True
            # Chinese sits directly above the smaller English lines in the same safe area.
            lift = margin_y + round(len(english) * en_font * 1.25 + 12 * scale)
            events.append(f"{span}Default,,0,0,{lift},," + "\\N".join(chinese) + "\n")
            events.append(f"{span}English,,0,0,0,," + "\\N".join(english) + "\n")
        else:
            events.append(f"{span}Default,,0,0,0,," + "\\N".join(lines) + "\n")

    def style(name, size, edge):
        return (f"Style: {name},{family},{size},&H00FFFFFF,&H00FFFFFF,&H00141414,&H00141414,"
                f"0,0,0,0,100,100,0,0,1,{edge},0,2,{margin_x},{margin_x},{margin_y},1\n")

    header = (
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\n"
        "\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + style("Default", font, outline) + (style("English", en_font, en_outline) if bilingual else "")
        + "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    return (header + "".join(events)).encode("utf-8")


def split_bilingual(lines):
    """Trailing ASCII-only lines after Chinese text are the English half of a bilingual cue."""
    last = max((index for index, line in enumerate(lines) if any(ord(char) > 127 for char in line)), default=None)
    if last is None or last == len(lines) - 1:
        return lines, []
    return lines[:last + 1], lines[last + 1:]
