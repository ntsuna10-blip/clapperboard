"""Constrain authored camera rays and attachment origins against Blender primitives."""

import math
from fractions import Fraction
from itertools import pairwise

if __package__:
    from clapperboard import scene_plan
else:  # Blender's scene builder loads sibling modules by filename.
    import scene_plan

# Distances for the implicit primitives are in unscaled local units.
_EPS = 1e-7
_CLEARANCE = 1e-5
_EXTENTS = {
    "cube": (1, 1, 1),
    "uvsphere": (1, 1, 1),
    "cylinder": (1, 1, 1),
    "cone": (1, 1, 1),
    "torus": (1.25, 1.25, 0.25),
    "plane": (1, 1, 0),
}


def inside_pixel_margin(bounds, margin):
    """Compare half-open integer mask edges to the exact authored decimal margin."""
    if not bounds:
        return False
    size, box = bounds.get("size", ()), bounds.get("xyxy", ())
    if len(size) != 2 or len(box) != 4 or any(type(v) is not int for v in (*size, *box)):
        return False
    width, height = size
    left, top, right, bottom = box
    if not (0 < left < right < width and 0 < top < bottom < height):
        return False
    required = Fraction(str(margin))
    return (min(left, width - right) >= math.ceil(required * width)
            and min(top, height - bottom) >= math.ceil(required * height))


def _axes(angles):
    """Columns of Blender's default XYZ Euler rotation matrix."""
    x, y, z = map(math.radians, angles)
    cx, cy, cz = map(math.cos, (x, y, z))
    sx, sy, sz = map(math.sin, (x, y, z))
    return (
        (cz * cy, sz * cy, -sy),
        (cz * sy * sx - sz * cx, sz * sy * sx + cz * cx, cy * sx),
        (cz * sy * cx + sz * sx, sz * sy * cx - cz * sx, cy * cx),
    )


def _motion(obj):
    motion = obj.get("motion", {})
    return motion if motion.get("kind", "static") != "static" and motion.get("amplitude", 0) else {}


def _origin(obj):
    x, y, z = obj["location"]
    if obj.get("ground_snap"):
        z = _box_radius(obj)[2]  # scene_builder grounds the eight transformed bounding-box corners.
    return (x, y, z)


def _box_radius(obj):
    axes = _axes(obj["rotation_deg"])
    extents = _EXTENTS[obj["primitive"]]
    return [sum(abs(axes[i][j]) * obj["scale"][i] * extents[i] for i in range(3)) for j in range(3)]


def object_position(obj, frame, total):
    """Evaluate the instance or primitive origin used by Blender for named focus targets."""
    position = list(_origin(obj))
    motion = _motion(obj)
    if motion.get("kind") in ("drift", "bob_float"):
        period = motion["period_frames"]
        step = max(1, period // 12)
        lo = frame // step * step
        hi = min(total - 1, lo + step)
        t = (frame - lo) / (hi - lo) if hi > lo else 0
        phase = motion.get("phase", 0)
        displacement = (1 - t) * math.sin(math.tau * (lo / period + phase)) + t * math.sin(
            math.tau * (hi / period + phase)
        )
        position[2 if motion["kind"] == "bob_float" else 0] += motion["amplitude"] * displacement
    return position


def _translation(motion):
    result = [0.0, 0.0, 0.0]
    if motion.get("kind") in ("bob_float", "drift"):
        result[2 if motion["kind"] == "bob_float" else 0] = motion["amplitude"]
    return result


def _hits_box(start, end, low, high):
    """Intersect a closed segment with all three slabs, including contact with a face."""
    enter, leave = 0.0, 1.0
    for a, b, lo, hi in zip(start, end, low, high):
        step = b - a
        if abs(step) < 1e-12:
            if not lo - _EPS <= a <= hi + _EPS:
                return False
        else:
            x, y = sorted(((lo - _EPS - a) / step, (hi + _EPS - a) / step))
            enter, leave = max(enter, x), min(leave, y)
            if enter > leave:
                return False
    return True


class _Solid:
    def __init__(self, obj, detail=None):
        self.name = obj["id"]
        self.kind = obj.get("primitive")
        if self.kind not in _EXTENTS or self.kind == "plane":
            raise ValueError(f"{self.name}: an explicit closed primitive is required for this geometric constraint")
        self.origin = _origin(obj)
        self.axes = _axes(obj["rotation_deg"])
        self.scale = obj["scale"]
        self.recess = obj.get("recess")
        self.uncertain_cavity = False
        motion = _motion(obj)
        relative = _motion(detail) if detail else {}
        # Equal translations cancel in the parent frame. Independent translations and
        # rotations are bounded over their full cycles, including interpolated frames.
        if motion == relative and motion.get("kind") != "sway":
            relative = motion = {}
        parent_range, child_range = _translation(motion), _translation(relative)
        if any(parent_range + child_range) or motion.get("kind") == "sway":
            self.uncertain_cavity = bool(self.recess)
            self.recess = None
            radius = _box_radius(obj)
            if motion.get("kind") == "sway":
                radius = [math.hypot(*(a * b for a, b in zip(obj["scale"], _EXTENTS[self.kind])))] * 3
            self.kind = "cube"
            self.axes = _axes((0, 0, 0))
            self.scale = [a + b + c for a, b, c in zip(radius, parent_range, child_range)]

    def local(self, point):
        offset = [a - b for a, b in zip(point, self.origin)]
        return tuple(sum(a * b for a, b in zip(axis, offset)) / scale for axis, scale in zip(self.axes, self.scale))

    def distance(self, point):
        x, y, z = point
        if self.kind == "cube":
            outer = max(abs(x), abs(y), abs(z)) - 1
            if self.uncertain_cavity and outer <= _EPS:
                raise ValueError(f"{self.name}: moving recess needs evaluated swept cavity evidence")
            if not self.recess:
                return outer
            left, right = self.recess["x"]
            bottom, top = self.recess["z"]
            return max(outer, min(x - left, right - x, z - bottom, top - z, self.recess["back_y"] - y))
        if self.kind == "uvsphere":
            return math.hypot(x, y, z) - 1
        radius = math.hypot(x, y)
        if self.kind == "cylinder":
            return max(radius - 1, abs(z) - 1)
        if self.kind == "cone":
            return max((2 * radius + z - 1) / math.sqrt(5), abs(z) - 1)
        return math.hypot(radius - 1, z) - 0.25

    def intersects(self, start, end):
        a, b = self.local(start), self.local(end)
        if self.kind == "cube":
            low, high = (-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)
            if not self.recess:
                overlap = _hits_box(a, b, low, high)
                if overlap and self.uncertain_cavity:
                    raise ValueError(f"{self.name}: moving recess needs evaluated swept cavity evidence")
                return overlap
            left, right = self.recess["x"]
            floor, ceiling = self.recess["z"]
            walls = (
                (low, (left, 1, 1)),
                ((right, -1, -1), high),
                (low, (1, 1, floor)),
                ((-1, -1, ceiling), high),
                ((-1, self.recess["back_y"], -1), high),
            )
            return any(_hits_box(a, b, lo, hi) for lo, hi in walls)
        delta = [v - u for u, v in zip(a, b)]
        length = math.hypot(*delta)

        def at(t):
            return self.distance(tuple(v + t * d for v, d in zip(a, delta)))

        if min(at(0), at(1)) <= _EPS:
            return True
        if not length:
            return False
        if self.kind != "torus":
            # The level function of each convex primitive is convex on a segment.
            lo, hi = 0.0, 1.0
            for _ in range(64):
                u, v = (2 * lo + hi) / 3, (lo + 2 * hi) / 3
                if at(u) < at(v):
                    hi = v
                else:
                    lo = u
            return at((lo + hi) / 2) <= _EPS + (hi - lo) * length

        # Distance to the torus surface is 1-Lipschitz. Subdivide only uncertain intervals.
        pending = [(0.0, 1.0, at(0), at(1))]
        while pending:
            lo, hi, left, right = pending.pop()
            width = (hi - lo) * length
            if left + right > width + 2 * _EPS:
                continue
            mid = (lo + hi) / 2
            value = at(mid)
            if value <= _EPS or width <= _EPS:
                return True
            pending.extend(((lo, mid, left, value), (mid, hi, value, right)))
        return False


def _unit(vector, label):
    length = math.hypot(*vector)
    if length < 1e-10:
        raise ValueError(f"{label}: specify a nonzero direction for geometric fitting")
    return [v / length for v in vector]


def _offset(point, ray, distance):
    return [v + distance * d for v, d in zip(point, ray)]


def _limit(point, ray):
    limits = scene_plan._COORD["items"]
    return min(
        ((limits["maximum" if v > 0 else "minimum"] - p) / v for p, v in zip(point, ray) if abs(v) > 1e-12),
        default=0.0,
    )


def _clearance(free, limit, label):
    """Find the first bracketed clear placement along the authored ray."""
    lo, hi = 0.0, min(_CLEARANCE, limit)
    while not free(hi):
        if hi >= limit:
            raise ValueError(f"{label}: no clear placement found along the authored ray within scene bounds")
        lo, hi = hi, min(limit, 2 * hi)
    for _ in range(38):
        mid = (lo + hi) / 2
        if free(mid):
            hi = mid
        else:
            lo = mid
    padded = min(limit, hi + _CLEARANCE)
    return padded if free(padded) else hi


def _locked(shot):
    return shot.get("locked") or shot.get("locks", {}).get("framing")


def _attachments(plan, global_lock, fit):
    objects = {obj["id"]: obj for obj in plan["objects"]}
    adjustments = []
    done = set()
    active = set()

    def place(obj):
        child = obj["id"]
        if child in done or "surface_of" not in obj:
            return
        if child in active or obj["surface_of"] not in objects:
            raise ValueError(f"{child}: invalid surface_of chain")
        active.add(child)
        parent = objects[obj["surface_of"]]
        place(parent)
        active.remove(child)
        done.add(child)
        solid = _Solid(parent, obj)
        start = _origin(obj)
        if solid.distance(solid.local(start)) >= -_EPS:
            return
        if not fit:
            raise ValueError(f"{child}: detail anchor inside {solid.name}")
        if global_lock or any(_locked(shot) for shot in plan.get("shots", [])):
            raise ValueError(f"{child}: locked framing prevents moving shared detail")
        delta = [a - b for a, b in zip(start, solid.origin)]
        if math.hypot(*delta) < 1e-10:
            # For a concentric attachment, a shot explicitly focused on that detail
            # supplies the surface direction. Otherwise let the director resolve it.
            directions = []
            for shot in plan.get("shots", []):
                targets = [shot.get("subject_id"), shot.get("dof", {}).get("focus_target")]
                targets.extend(row["id"] for row in shot.get("visible_subjects", []))
                if child in targets:
                    for key in shot["keyframes"]:
                        offset = [a - b for a, b in zip(key["location"], start)]
                        if math.hypot(*offset) > 1e-10:
                            directions.append(_unit(offset, child))
            if directions:
                delta = [sum(axis) for axis in zip(*directions)]
        if obj.get("ground_snap"):
            delta[2] = 0  # Blender would cancel a vertical move.
        ray = _unit(delta, child)
        distance = _clearance(
            lambda d: solid.distance(solid.local(_offset(start, ray, d))) >= 0, _limit(obj["location"], ray), child
        )
        before = obj["location"]
        obj["location"] = _offset(before, ray, distance)
        adjustments.append(
            {
                "object": child,
                "surface_of": parent["id"],
                "before": {"location": before},
                "after": {"location": obj["location"]},
                "reason": "place detail on authored exterior surface",
            }
        )

    for obj in objects.values():
        place(obj)
    return adjustments


def _shot_blocker(shot, points, solids):
    for obj in solids:
        for a, b in zip(points, points[1:] or points):
            if obj.intersects(a, b):
                return obj.name
        # LINEAR and SINE easing trace the segment with the same parameter on all axes.
        # The default unannotated Blender curve can bow out between three or more keys.
        if len(points) > 2 and "movement" not in shot:
            bounds = [(min(axis), max(axis)) for axis in zip(*points)]
            if obj.recess:
                from itertools import product

                # AUTO_CLAMPED curves remain inside the coordinate-wise key bounds.
                # The opening extends through the front face to exterior space.
                local = [obj.local(p) for p in product(*bounds)]
                left, right = obj.recess["x"]
                floor, ceiling = obj.recess["z"]
                if all(
                    left + _EPS < x < right - _EPS
                    and floor + _EPS < z < ceiling - _EPS
                    and y < obj.recess["back_y"] - _EPS
                    for x, y, z in local
                ):
                    continue
            radius = [
                sum(abs(obj.axes[i][j]) * obj.scale[i] * _EXTENTS[obj.kind][i] for i in range(3)) for j in range(3)
            ]
            if all(lo <= c + r and hi >= c - r for (lo, hi), c, r in zip(bounds, obj.origin, radius)):
                return obj.name
    return None


def _timed_spans(plan, shot):
    """Render-state intervals from approved continuity changes, clipped to this shot."""
    events = plan.get("object_continuity", {}).get("changes", [])
    if not any(event["frame"] < shot["end"] for event in events):
        return [(shot["start"], shot["end"] - 1, plan["objects"])]
    if __package__:
        from clapperboard import object_continuity
    else:
        import object_continuity
    contract = object_continuity.for_shot(plan)
    cuts = sorted(
        {
            shot["start"],
            shot["end"],
            *(event["frame"] for event in events if shot["start"] < event["frame"] < shot["end"]),
        }
    )
    spans = []
    for first, end in pairwise(cuts):
        states = object_continuity.at_frame(contract, first)
        objects = []
        for obj in plan["objects"]:
            state = states.get(obj["id"])
            if state is None:
                objects.append(obj)
            elif state["visible"]:
                # Ground snapping sets the builder's base position. An approved location
                # replaces that position literally and is never snapped a second time.
                moved = any("location" in e and e["frame"] <= first for e in contract[obj["id"]]["changes"])
                origin = state["location"] if moved else _origin(obj)
                objects.append(obj | {"location": origin, "rotation_deg": state["rotation_deg"], "ground_snap": False})
        spans.append((first, end - 1, objects))
    return spans


def _span_points(shot, points, first, last):
    keys = shot["keyframes"]
    easing = shot.get("movement", {}).get("easing")
    if len(keys) > 2 and easing is None:
        return points  # _shot_blocker also bounds the default Bezier path.

    def at(frame):
        for i, (a, b) in enumerate(pairwise(keys)):
            if a["frame"] <= frame <= b["frame"]:
                t = (frame - a["frame"]) / (b["frame"] - a["frame"])
                if easing == "ease_in":
                    t = 1 - math.cos(math.pi * t / 2)
                elif easing == "ease_out":
                    t = math.sin(math.pi * t / 2)
                elif easing == "ease_in_out":
                    t = (1 - math.cos(math.pi * t)) / 2
                return [(1 - t) * a + t * b for a, b in zip(points[i], points[i + 1])]
        return points[0] if frame <= keys[0]["frame"] else points[-1]

    return [at(first), *(p for p, k in zip(points, keys) if first < k["frame"] < last), at(last)]


def _geometry(plan, direction_locks, fit):
    global_lock = plan.get("locks", {}).get("framing") or (direction_locks or {}).get("framing")
    changes = _attachments(plan, global_lock, fit)
    if not any(
        obj.get("primitive") not in (None, "plane") and obj.get("camera_space") != "visible_interior"
        for obj in plan["objects"]
    ):
        return changes
    for shot in plan.get("shots", []):
        spans = []
        for first, last, objects in _timed_spans(plan, shot):
            if plan.get("object_continuity", {}).get("changes"):
                visible = {obj["id"] for obj in objects}
                for obj in objects:
                    if obj.get("surface_of") in visible:
                        attached = _Solid(next(o for o in objects if o["id"] == obj["surface_of"]), obj)
                        if attached.distance(attached.local(_origin(obj))) < -_EPS:
                            raise ValueError(
                                f"{obj['id']}: approved transform puts detail inside parent at frame {first}"
                            )
            solids = [
                _Solid(obj)
                for obj in objects
                if obj.get("camera_space") != "visible_interior" and obj.get("primitive") not in (None, "plane")
            ]
            if solids:
                spans.append((first, last, solids))
        if not spans:
            continue

        def blocker_at(points, shot=shot, spans=spans):
            for first, last, solids in spans:
                sample = (
                    points
                    if (first, last) == (shot["start"], shot["end"] - 1)
                    else _span_points(shot, points, first, last)
                )
                if name := _shot_blocker(shot, sample, solids):
                    return name
            return None

        keys = shot["keyframes"]
        points = [k["location"] for k in keys]
        blocker = blocker_at(points)
        if not blocker:
            continue
        label = f"{shot['id']} camera path in {blocker}"
        if not fit:
            raise ValueError(label)
        if global_lock or _locked(shot):
            raise ValueError(f"{label}: locked framing prevents camera fitting")
        rays = [_unit([a - b for a, b in zip(k["location"], k["target"])], label) for k in keys]

        def clear(d, blocker_at=blocker_at, points=points, rays=rays):
            return not blocker_at([_offset(p, r, d) for p, r in zip(points, rays)])

        distance = _clearance(clear, min(_limit(p, r) for p, r in zip(points, rays)), label)
        for key, point, ray in zip(keys, points, rays):
            key["location"] = _offset(point, ray, distance)
            changes.append(
                {
                    "shot": shot["id"],
                    "frame": key["frame"],
                    "shell": blocker,
                    "before": {"location": point},
                    "after": {"location": key["location"]},
                    "reason": "clear environment solids along the authored camera ray",
                }
            )
    return changes


def fit_geometry(plan, direction_locks=None):
    """Fit shared detail anchors and camera paths in place; return every adjusted value."""
    return _geometry(plan, direction_locks, True)


def require_geometry(plan):
    """Check primitive surface anchors/clearance. Asset clearance needs evaluated pilot geometry."""
    _geometry(plan, None, False)


class AssetBoundsOverlap(ValueError):
    """The world-space enclosure overlaps the camera path; exact mesh occupancy is unknown."""


def clearance_assets(plan, shot):
    """Visible imported solids and whether their plan requires a shot-wide motion envelope."""
    events = plan.get("object_continuity", {}).get("changes", [])
    visible = ({obj["id"] for _, _, objects in _timed_spans(plan, shot) for obj in objects}
               if events else None)
    return {obj["id"]: bool(_motion(obj)) or any(
                e["id"] == obj["id"] and shot["start"] < e["frame"] < shot["end"]
                and ("location" in e or "rotation_deg" in e) for e in events)
            for obj in plan["objects"] if "asset" in obj and obj.get("camera_space") != "visible_interior"
            and (visible is None or obj["id"] in visible)}


def require_asset_clearance(plan, shot, bounds_by_object):
    """Disjoint evaluated world bounds prove a camera stays outside an imported asset.

    A single-frame bound is accepted for a verified static instance. Overlap is
    inconclusive for an arbitrary mesh, especially an interior or a concave shell.
    """
    points = [key["location"] for key in shot["keyframes"]]
    for identity, moving in clearance_assets(plan, shot).items():
        bounds = bounds_by_object.get(identity)
        swept = isinstance(bounds, dict)
        if swept:
            if bounds.get("shot") != shot["id"] or bounds.get("frames") != [shot["start"], shot["end"] - 1]:
                raise ValueError(f"{shot['id']}: {identity} bounds belong to another shot interval")
            bounds = bounds.get("bbox_world")
        if (
            not isinstance(bounds, (tuple, list))
            or len(bounds) != 2
            or any(not isinstance(v, (tuple, list)) or len(v) != 3 for v in bounds)
            or any(
                type(a) not in (float, int)
                or type(b) not in (float, int)
                or not math.isfinite(a)
                or not math.isfinite(b)
                or a > b
                for a, b in zip(*bounds)
            )
        ):
            raise ValueError(f"{shot['id']}: {identity} needs sealed evaluated world bounds")
        if moving and not swept:
            raise ValueError(f"{shot['id']}: moving asset {identity} needs evaluated swept bounds")
        overlap = any(_hits_box(a, b, *bounds) for a, b in zip(points, points[1:] or points))
        if len(points) > 2 and "movement" not in shot:
            overlap |= all(min(axis) <= hi and max(axis) >= lo for axis, lo, hi in zip(zip(*points), *bounds))
        if overlap:
            raise AssetBoundsOverlap(
                f"{shot['id']}: camera path meets {identity} bounds; "
                "verify mesh clearance or declare an intended visible interior"
            )
