"use strict";

let plan;
const track = document.querySelector("#track");
const panel = document.querySelector("#panel");
const subtitle = document.querySelector("#subtitle");
const position = document.querySelector("#position");
const direction = document.querySelector("#direction");
const endCard = document.querySelector("#end-card");
const nav = document.querySelector("#shots");
const canvas = document.querySelector("#motion");
const drawMotion = window.createLS4Motion?.(canvas);
const exporting = new URLSearchParams(location.search).has("export");
let displayed = -1;
let ticker = 0;
let failed = false;
let renderedFrame = -1;
let pendingDraw = null;
let titleFade;

function showUnavailable() {
    failed = true;
    cancelAnimationFrame(ticker);
    track.pause();
    track.hidden = true;
    nav.hidden = true;
    position.textContent = "無法載入分鏡檔案，請返回工作室重試。";
}

track.addEventListener("error", showUnavailable);
panel.addEventListener("error", showUnavailable);

function paintAt(seconds, requestedFrame) {
    if (failed || !plan) return null;
    const clamped = Math.max(0, Math.min(plan.frames / plan.fps, seconds));
    const frame = requestedFrame ?? Math.min(plan.frames - 1, Math.floor(clamped * plan.fps));
    const index = plan.shots.findIndex((shot) => frame >= shot.start && frame < shot.end);
    if (index < 0) return;
    const shot = plan.shots[index];
    const shotLabel = "第 " + shot.number + " 鏡";
    if (index !== displayed) {
        if (displayed >= 0) nav.children[displayed].removeAttribute("aria-current");
        nav.children[index].setAttribute("aria-current", "true");
        panel.src = shot.image;
        panel.alt = shotLabel;
        direction.textContent = shot.direction;
        displayed = index;
    }
    if (drawMotion && frame !== renderedFrame) {
        renderedFrame = frame;
        pendingDraw = drawMotion(shot, frame, plan.motion);
        pendingDraw?.catch(showUnavailable);
    }
    const at = clamped * 1000;
    const caption = shot.subtitles
        ? shot.subtitles.find((cue) => cue.start_ms <= at && at < cue.end_ms)?.text ?? ""
        : clamped < shot.captionEnd ? shot.caption : "";
    if (subtitle.textContent !== caption) subtitle.textContent = caption;
    const showEndCard = index === plan.shots.length - 1;
    if (endCard.hidden === showEndCard) endCard.hidden = !showEndCard;
    if (showEndCard && titleFade) {
        titleFade.currentTime = Math.max(0, Math.min(1050, ((frame - shot.start) / plan.fps - .45) * 1000));
    }
    const whole = Math.floor(clamped);
    const minutes = String(Math.floor(whole / 60)).padStart(2, "0");
    const remainder = String(whole % 60).padStart(2, "0");
    const label = minutes + ":" + remainder + " · " + shotLabel;
    if (position.textContent !== label) position.textContent = label;
    return pendingDraw;
}

const update = () => paintAt(track.currentTime);

function tick() {
    update();
    if (!track.paused && !track.ended) ticker = requestAnimationFrame(tick);
}

function initialize(cues) {
    plan = cues;
    if (plan.retimed_subtitles) document.documentElement.dataset.retimedSubtitles = "";
    document.querySelector("#effects-download").hidden = plan.scored_sound !== true;
    if (plan.scored_sound && endCard.animate) {
        titleFade = endCard.animate([{ opacity: 0 }, { opacity: 1 }], {
            duration: 1050, easing: "ease-in-out", fill: "both",
        });
        titleFade.pause();
        titleFade.currentTime = 0;
    }
    const note = document.querySelector("#motion-note");
    note.hidden = !plan.motion;
    if (plan.motion?.mouth) {
        note.textContent = "15 鏡的有限動畫草稿。可見角色的嘴形依原始對白估算，台詞表演與音效仍待審片。";
    } else if (plan.motion?.shots.length === plan.shots.length) {
        note.textContent = "15 鏡的有限動畫草稿。嘴形依音量開合，台詞表演與音效仍待審片。";
    }
    endCard.textContent = plan.endCard.join("\n");
    for (const shot of plan.shots) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = shot.number;
        button.setAttribute("aria-label", "跳到第 " + shot.number + " 鏡");
        button.addEventListener("click", () => {
            track.currentTime = shot.start / plan.fps;
            update();
        });
        nav.append(button);
    }
    if (!exporting) {
        track.addEventListener("play", () => {
            cancelAnimationFrame(ticker);
            tick();
        });
        track.addEventListener("pause", () => cancelAnimationFrame(ticker));
        for (const event of ["loadedmetadata", "timeupdate", "seeked", "ended"]) track.addEventListener(event, update);
    }
    update();
}

const ready = window.ls4Animatic
    ? Promise.resolve(window.ls4Animatic)
    : fetch("cues.json", { signal: AbortSignal.timeout(10000) })
        .then((response) => {
            if (!response.ok) throw new Error("Animatic cues unavailable");
            return response.json();
        });
const initialized = ready.then(initialize);
initialized.catch(showUnavailable);
window.renderAt = async (seconds) => {
    if (!Number.isFinite(seconds)) throw new TypeError("Expected a finite time in seconds");
    await initialized;
    await paintAt(seconds);
};

if (exporting) {
    document.documentElement.dataset.export = "";
    window.renderFrame = async (frame) => {
        await initialized;
        if (!Number.isInteger(frame) || frame < 0 || frame >= plan.frames) {
            throw new RangeError("Frame is outside the timeline");
        }
        const seconds = frame / plan.fps;
        await paintAt(seconds, frame);
        await panel.decode();
        if (failed) throw new Error("Animatic assets unavailable");
        const shot = plan.shots[displayed];
        if (plan.motion?.shots.includes(shot.number)) return "frame:" + frame;
        return "still:" + shot.number + ":" + (seconds < shot.captionEnd);
    };
}
