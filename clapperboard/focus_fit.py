"""Fit the depth of field of a pilot while preserving the director's focus targets and rack."""
from itertools import product
import math

from clapperboard import scene_plan


def _depth(point, eye, aim):
    axis = [b - a for a, b in zip(eye, aim)]
    length = math.hypot(*axis)
    return sum((p - a) * v for p, a, v in zip(point, eye, axis)) / length


def _focus_distance(target, eye, aim, objects):
    if isinstance(target, str):
        obj = objects.get(target)
        if obj is None or obj.get("ground_snap"):
            return None
        motion = obj.get("motion", {})
        if motion.get("kind") != "static" and motion.get("amplitude"):
            return None
        target = obj["location"]
    return _depth(target, eye, aim)


def fit_focus(plan, shot, rows, *, camera, direction_locks=None):
    """Aperture-only proposal when an entire measured subject lies outside the focus-depth interval."""
    dof = shot.get("dof", {})
    if (not dof.get("enabled") or shot.get("locked") or shot.get("locks", {}).get("framing")
            or plan.get("locks", {}).get("framing") or (direction_locks or {}).get("framing")):
        return []
    failed = [(target, m) for target, m in rows if m["area_fraction"] > 0
              and m["contrast"] < target["min_contrast"] and m.get("bbox_world") and m.get("center_world")]
    if not failed:
        return []
    objects = {obj["id"]: obj for obj in plan["objects"]}
    eye, aim, lens_mm = camera(shot)
    if "rack_to" in dof:
        # Blender keys focus distances at the two cut endpoints. The focus may lie
        # anywhere between them; only fit subjects outside that entire interval.
        first, last = shot["keyframes"][0], shot["keyframes"][-1]
        depths = [_focus_distance(target, key["location"], key["target"], objects)
                  for target, key in ((dof["focus_target"], first), (dof["rack_to"], last))]
    else:
        depths = [_focus_distance(dof["focus_target"], eye, aim, objects)]
    f = lens_mm / 1000  # Scene distances are in Blender metres.
    if any(s is None or not math.isfinite(s) or s <= f for s in depths):
        return []
    width, height = plan["resolution"]
    pixels_per_metre = width * 1000 / shot.get("sensor_width_mm", 36)
    # Same screen-relative distance as the silhouette contrast measurement.
    span_px = max(1, round(min(width, height) / 250))
    aperture = dof["fstop"]
    requested = aperture
    evidence = []
    for target, m in failed:
        corners = product(*zip(*m["bbox_world"], strict=True))
        extent = [_depth(corner, eye, aim) for corner in corners]
        if min(extent) <= f or max(extent) >= min(depths) and min(extent) <= max(depths):
            continue
        center = _depth(m["center_world"], eye, aim)
        if center <= f:
            continue
        # Finite-conjugate thin-lens circle of confusion. The smallest estimated
        # blur across the rack must exceed the span before touching the aperture.
        blur = min(pixels_per_metre * f*f * abs(s-center) / (aperture * center * (s-f)) for s in depths)
        if blur <= span_px:
            continue
        requested = max(requested, aperture * blur / span_px)
        evidence.append({"subject": target["id"], "focus_distance_m": depths, "subject_depth_m": center,
                         "subject_depth_range_m": [min(extent), max(extent)], "blur_diameter_px": blur,
                         "observed_contrast": m["contrast"], "required_contrast": target["min_contrast"]})
    maximum = scene_plan._CAMERA_FIELDS["dof"]["properties"]["fstop"]["maximum"]
    fitted = min(maximum, requested)
    if fitted <= aperture:
        return []
    shot["dof"] = {**dof, "fstop": fitted}
    return [{"shot": shot["id"], "before": {"fstop": aperture}, "after": {"fstop": fitted},
             "subjects": evidence, "contrast_span_px": span_px,
             "reason": "fit aperture to measured subject depth while retaining authored focus and rack; verify new RGB"}]
