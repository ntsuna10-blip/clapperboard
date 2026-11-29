"use strict";

window.createLS4Motion = function (canvas) {
    const ctx = canvas.getContext("2d");
    const layers = new Map();
    const propTexture = document.createElement("canvas");
    propTexture.width = 210;
    propTexture.height = 253;
    const texture = propTexture.getContext("2d");
    const mouthDimensions = {S: [12, 3], R: [8, 7], W: [19, 4], O: [14, 9]};
    const clamp = (value) => Math.max(0, Math.min(1, value));
    const smooth = (value) => {
        const t = clamp(value);
        return t * t * (3 - 2 * t);
    };
    let frameKey = "";
    let drawnShot = 0;

    function picture(path) {
        if (!layers.has(path)) {
            const image = new Image();
            image.src = path;
            layers.set(path, {image, ready: image.decode()});
            layers.get(path).ready.catch(() => {});
        }
        return layers.get(path);
    }

    function oval(x, y, rx, ry, fill) {
        ctx.beginPath();
        ctx.ellipse(x, y, rx, ry, 0, 0, 2 * Math.PI);
        ctx.fillStyle = fill;
        ctx.fill();
    }

    function drawReactionEyes(t) {
        const gaze = smooth((t - .32) / 1.45);
        const blink = smooth(Math.abs(t - .625) / .13);
        const opening = (9 - 3.5 * gaze) * blink;
        for (const x of [150, 213]) {
            if (opening < 1.5) {
                ctx.beginPath();
                ctx.moveTo(x - 11, 177);
                ctx.quadraticCurveTo(x, 182, x + 11, 177);
                ctx.strokeStyle = "#654436";
                ctx.lineWidth = 2.4;
                ctx.stroke();
                continue;
            }
            oval(x, 176, 11, opening, "#f2dfc6");
            ctx.save();
            ctx.clip();
            const pupilX = x - 5 * (1 - gaze);
            const pupilY = 174 + 6.5 * gaze;
            oval(pupilX, pupilY, 4.7, 6, "#473228");
            oval(pupilX - 1, pupilY - 2, 1.15, 1.15, "#f8ebd4");
            ctx.restore();
            ctx.beginPath();
            ctx.ellipse(x, 176, 11, opening, 0, 0, 2 * Math.PI);
            ctx.strokeStyle = "#654436";
            ctx.lineWidth = 1.8;
            ctx.stroke();
        }
    }

    function drawActor(actor, shot, t, sound, pose, spokenSeconds, expanded, reaction) {
        const peach = ![4, 6, 9, 13].includes(shot);
        const close = [8, 9, 12, 14].includes(shot);
        const settle = smooth((t - .2) / 1.25);
        const nod = Math.sin(settle * Math.PI);
        const gesture = {
            3: [0, 13 * (1 - settle), -.06 * (1 - settle)],
            4: [12 * settle, -3 * nod, .045 * settle],
            5: [0, 13 * settle, -.07 * settle],
            6: [4 * nod, -11 * nod, .06 * nod],
            7: [-12 * nod, -18 * nod, -.10 * nod],
            8: [0, 14 * smooth((t - .15) / 2.0), -.036 * smooth((t - .15) / 1.8)],
            10: [0, 14 * nod, -.085 * nod],
            12: [0, -14 * settle, .055 * settle],
            13: [-7 * nod, -8 * nod, -.08 * nod],
        }[shot] ?? [0, 0, 0];
        const [slide, lift, turn] = gesture;
        const breath = shot === 8 || (shot === 9 && expanded) ? 0 : Math.sin(t * 2.2) * 2;
        const left = peach ? (close ? 92 : 169) : 28;
        const top = close ? 419 : 522;
        ctx.save();
        ctx.translate(left + slide, top + lift + breath);
        if (close) ctx.scale(427 / 350, 573 / 470);
        ctx.translate(174, 290);
        ctx.rotate(turn);
        ctx.translate(-174, -290);
        ctx.drawImage(actor, 0, 0);
        const smile = shot === 14 ? smooth((t - spokenSeconds) / .65)
            : [4, 6, 10, 12].includes(shot) ? settle : 0;
        const center = peach ? 176 : 170;
        if (pose ? pose !== "C" : sound > .07) {
            const [width, height] = mouthDimensions[pose] ?? [12 + sound * 6, 2 + 8 * sound];
            oval(center, 234, width, height, "#724235");
            if (pose ? pose === "W" || pose === "O" : sound > .45) {
                oval(center + 1, pose ? 232 : 231, pose ? Math.min(11, width * .63) : 10, 2, "#eac3a5");
            }
        } else {
            ctx.beginPath();
            ctx.moveTo(center - 24, 233);
            ctx.quadraticCurveTo(center, 232 + 29 * smile, center + 23, 230 - 4 * smile);
            ctx.strokeStyle = "#654436";
            ctx.lineWidth = 4;
            ctx.lineCap = "round";
            ctx.stroke();
        }
        if (shot === 8 && reaction) {
            drawReactionEyes(t);
        } else if (shot === 8 && t > 2) {
            oval(214, 178, 13, 10, "#dba382");
            oval(152, 178, 13, 10, "#dba382");
            for (const x of [152, 214]) {
                ctx.beginPath();
                ctx.moveTo(x - 10, 179);
                ctx.quadraticCurveTo(x, 187, x + 10, 179);
                ctx.strokeStyle = "#654436";
                ctx.lineWidth = 3;
                ctx.stroke();
            }
        }
        ctx.restore();
    }

    function drawCup(t) {
        const reach = smooth((t - .27) / 1.35) * (1 - smooth((t - 3.6) / 1.2));
        oval(445, 822, 34, 14, "#8b6949");
        oval(445, 812, 28, 13, "#d7ddbc");
        oval(445, 809, 21, 6, "#b68e54");
        for (const [color, width] of [["#654436", 22], ["#e4b08e", 16]]) {
            ctx.beginPath();
            ctx.moveTo(339, 818);
            ctx.quadraticCurveTo(365, 831 - reach * 13, 374 + 50 * reach, 834 - 17 * reach);
            ctx.lineCap = "round";
            ctx.lineWidth = width;
            ctx.strokeStyle = color;
            ctx.stroke();
        }
    }

    function drawTop(prop, t, closing, expanded) {
        const pivotX = 270;
        const pivotY = closing ? 891 : 725;
        if (closing) {
            oval(pivotX, pivotY, 45, 9, "#5b4534");
        } else {
            oval(pivotX, pivotY, 100, 23, "#a37552");
            for (let i = 0; i < 2; i += 1) {
                const p = (t * .63 + i * .5) % 1;
                ctx.beginPath();
                ctx.ellipse(pivotX, pivotY, 76 + 91 * p, 16 + 44 * p, 0, 0, 2 * Math.PI);
                const fade = expanded ? 1 - smooth(t / 3.9) : 1;
                ctx.strokeStyle = "rgba(245, 197, 132," + (.7 * (1 - p) * fade) + ")";
                ctx.lineWidth = 3;
                ctx.stroke();
            }
        }
        const turnTime = closing ? Math.min(t, 2.15) : t;
        const phase = closing ? 29 * turnTime - 6.74 * turnTime ** 2 : t * (35 - 2.0 * t);
        texture.clearRect(0, 0, 210, 253);
        texture.drawImage(prop, 0, 0);
        texture.globalCompositeOperation = "source-atop";
        const glint = 104 + Math.sin(phase) * 92;
        const spread = texture.createLinearGradient(glint - 27, 0, glint + 27, 0);
        spread.addColorStop(0, "rgba(250,200,156,0)");
        spread.addColorStop(.52, "rgba(250,210,166,.4)");
        spread.addColorStop(1, "rgba(144,70,61,0)");
        texture.fillStyle = spread;
        texture.fillRect(0, 14, 210, 221);
        texture.globalCompositeOperation = "source-over";
        ctx.save();
        ctx.translate(pivotX, pivotY);
        if (closing) ctx.scale(.478, .478);
        const wobble = closing ? .14 * (1 - smooth(t / 2.2)) : .047 - .005 * t;
        ctx.rotate(Math.sin(phase) * wobble);
        ctx.scale(.97 + .035 * Math.cos(phase), 1);
        ctx.drawImage(propTexture, -105, -253);
        ctx.restore();
    }

    function drawCamera(scene, shot, t) {
        const move = smooth(t / (shot === 1 ? 3.8 : 2.8));
        const zoom = shot === 1 ? 1 + .095 * move : 1 + .045 * move;
        const width = canvas.width * zoom;
        const height = canvas.height * zoom;
        ctx.drawImage(scene, (canvas.width - width) * .5, (canvas.height - height) * .45, width, height);
    }

    function drawHeldTop(prop, shot, t) {
        const lift = Math.sin(Math.PI * smooth(t / (shot === 7 ? 2.1 : 1.8))) * (shot === 7 ? 32 : 18);
        const left = shot === 7 ? 151 : 174;
        const top = 743 - lift;
        const wrist = left + 67;
        const grip = top + 36;
        for (const [color, width] of [["#654436", 29], ["#dba382", 22]]) {
            ctx.beginPath();
            ctx.moveTo(418, 840);
            ctx.quadraticCurveTo(338, 834, wrist, grip);
            ctx.strokeStyle = color;
            ctx.lineWidth = width;
            ctx.lineCap = "round";
            ctx.stroke();
        }
        ctx.drawImage(prop, left, top, 100, 121);
        oval(wrist - 5, grip - 2, 15, 9, "#654436");
        oval(wrist - 5, grip - 2, 12, 6, "#dba382");
    }

    return function draw(shot, frame, cues) {
        const known = cues?.shots.includes(shot.number);
        if (!known) {
            frameKey = "";
            drawnShot = 0;
            canvas.hidden = true;
            return null;
        }
        if (drawnShot !== shot.number) canvas.hidden = true;
        const name = String(shot.number).padStart(2, "0");
        const cameraOnly = [1, 2].includes(shot.number);
        const expanded = cues.shots.length > 4;
        const topOnly = [11, 15].includes(shot.number);
        const holdsTop = [7, 10].includes(shot.number);
        const scene = picture(cameraOnly ? shot.image : "motion/" + name + "-bg.jpg");
        const items = cameraOnly ? [] : [picture(topOnly ? "motion/11-top.png" : "motion/" + name + "-actor.png")];
        if (holdsTop) items.push(picture("motion/11-top.png"));
        const key = name + ":" + frame;
        frameKey = key;
        return Promise.all([scene.ready, ...items.map((item) => item.ready)]).then(() => {
            if (frameKey !== key) return;
            const t = (frame - shot.start) / 24;
            if (cameraOnly) {
                drawCamera(scene.image, shot.number, t);
            } else {
                ctx.drawImage(scene.image, 0, 0);
                if (topOnly) {
                    drawTop(items[0].image, t, shot.number === 15, expanded);
                    if (shot.number === 15 && cues.closing_fade) {
                        ctx.fillStyle = "rgba(19, 15, 13," + .92 * smooth((t - .33) / 2.55) + ")";
                        ctx.fillRect(0, 0, canvas.width, canvas.height);
                    }
                } else {
                    const amp = cues.envelopes[shot.number][frame - shot.start];
                    const pose = cues.mouth?.poses[shot.number]?.[frame - shot.start];
                    drawActor(items[0].image, shot.number, t, amp, pose, shot.captionEnd - shot.start / 24,
                        expanded, cues.reaction === "ep01-sh08-reaction-v1");
                    if (shot.number === 9) drawCup(t);
                    if (holdsTop) drawHeldTop(items[1].image, shot.number, t);
                }
            }
            drawnShot = shot.number;
            canvas.hidden = false;
        });
    };
};
