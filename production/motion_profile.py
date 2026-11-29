"""Versioned motion coverage for the locked episode."""

V3_ACTORS = {8: (True, "neutral"), 9: (False, "neutral"), 14: (True, "neutral")}
V4_ACTORS = {
    **V3_ACTORS,
    3: (True, "neutral"), 4: (False, "smile"), 5: (True, "down"),
    6: (False, "bright"), 7: (True, "bright"), 10: (True, "smile"),
    12: (True, "bright"), 13: (False, "surprised"),
}
V3_SHOTS = (8, 9, 11, 14)
V4_SHOTS = tuple(range(1, 16))
REACTION_VERSION = "ep01-sh08-reaction-v1"
REACTION_LAYER = "motion/08-actor.png"
REACTION_LAYER_SHA256 = "b77869238155ee77f9087a28c5123f7123c1e58ed96584bb5108ccc1eb3ad17c"


def verify_reaction_layer(files):
    if files.get(REACTION_LAYER) != REACTION_LAYER_SHA256:
        raise ValueError("Shot 8 needs the approved actor layer without baked eyes")
