"""Keep the first and last source frames when conforming a shot to its edit duration."""


H3_SHORT_NATIVE = 107  # comfy_h3.native_length for any shot under H3_SHORT_LIMIT frames
H3_SHORT_LIMIT = 96


def conform_indices(native, delivery):
    """Source frames used for a delivered shot.

    The surplus is dropped evenly so both anchors survive. A shot under four seconds that H3 rendered at
    its minimum length keeps its opening frames at real speed instead of being time-compressed.
    """
    if not 2 <= delivery <= native:
        raise ValueError("Delivered frames must fit inside the verified source length")
    if native == H3_SHORT_NATIVE and delivery < H3_SHORT_LIMIT:
        return list(range(delivery))
    return [(2 * index * (native - 1) + delivery - 1) // (2 * (delivery - 1))
            for index in range(delivery)]


def select_filter(indices):
    selected = set(indices)
    omitted = "+".join(f"eq(n\\,{index})" for index in range(indices[-1] + 1) if index not in selected)
    last_selected = f"lte(n\\,{indices[-1]})"
    keep = f"{last_selected}*not({omitted})" if omitted else last_selected
    return f"select={keep}"
