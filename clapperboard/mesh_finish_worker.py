"""Finish generated GLB geometry and bake a base-color atlas entirely on the CPU."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

import bmesh
import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree
import numpy as np


CAMERA_SCHEMA = "clapperboard-orthographic-camera/1"
SOURCE_COLOR = "Clapperboard Source Color"
UNOBSERVED_COLOR = (0.82, 0.0, 0.65)
MAX_HOLE_EDGES = 12


def _array(elements, property_name, columns, dtype=np.float32):
    values = np.empty(len(elements) * columns, dtype=dtype)
    elements.foreach_get(property_name, values)
    return values.reshape((-1, columns))


def _source_colors(mesh):
    colors = mesh.color_attributes.active_color or next(iter(mesh.color_attributes), None)
    if colors is None:
        raise ValueError("Vertex bake requires a source GLB with vertex colors")
    values = _array(colors.data, "color", 4)
    if colors.domain == "POINT":
        values = values[_array(mesh.loops, "vertex_index", 1, np.int32).ravel()]
    for layer in list(mesh.color_attributes):
        mesh.color_attributes.remove(layer)
    layer = mesh.color_attributes.new(name=SOURCE_COLOR, type="FLOAT_COLOR", domain="CORNER")
    layer.data.foreach_set("color", values.ravel())


def _import_mesh(path, vertex_mode):
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()
    if "FINISHED" not in bpy.ops.import_scene.gltf(filepath=str(path), import_pack_images=True):
        raise ValueError("Could not import the source GLB")
    bpy.context.view_layer.update()
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.data.polygons]
    if not meshes:
        raise ValueError("Source GLB contains no mesh faces")
    bpy.ops.object.select_all(action="DESELECT")
    for obj in meshes:
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        transform = obj.matrix_world.copy()
        obj.parent = None
        obj.matrix_world = Matrix.Identity(4)
        obj.data.transform(transform)
        if vertex_mode:
            _source_colors(obj.data)
        for layer in list(obj.data.uv_layers):
            obj.data.uv_layers.remove(layer)
        obj.data.materials.clear()
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        if obj.data.has_custom_normals:
            bpy.ops.mesh.customdata_custom_splitnormals_clear()
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.object
    obj.name = "Finished Mesh"
    return obj


def _triangles(mesh):
    mesh.calc_loop_triangles()
    return len(mesh.loop_triangles)


def _decimate(obj, target):
    count = _triangles(obj.data)
    for _ in range(4):
        if count <= target:
            return count
        modifier = obj.modifiers.new("Triangle Budget", "DECIMATE")
        modifier.ratio = target / count
        modifier.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=modifier.name)
        updated = _triangles(obj.data)
        if updated == count:
            break
        count = updated
    if count > target:
        raise ValueError(f"Could not reduce {count} triangles to the requested budget of {target}")
    return count


def _small_holes(bm, maximum_perimeter):
    edges = [edge for edge in bm.edges if edge.is_boundary]
    pending = set(edges)
    filled = 0
    for start in edges:
        if start not in pending:
            continue
        pending.remove(start)
        loop = [start]
        vertices = set()
        for edge in loop:
            for vertex in edge.verts:
                if vertex in vertices:
                    continue
                vertices.add(vertex)
                for link in vertex.link_edges:
                    if link in pending:
                        pending.remove(link)
                        loop.append(link)
        if not 3 <= len(loop) <= MAX_HOLE_EDGES:
            continue
        if len(vertices) != len(loop) or any(
            sum(edge.is_boundary for edge in vertex.link_edges) != 2 for vertex in vertices
        ):
            continue
        if sum(edge.calc_length() for edge in loop) <= maximum_perimeter:
            filled += len(bmesh.ops.holes_fill(bm, edges=loop, sides=MAX_HOLE_EDGES)["faces"])
    return filled


def _clean(mesh, extent):
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        before = len(bm.verts)
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=extent * 1e-6)
        merged = before - len(bm.verts)
        loose_edges = [edge for edge in bm.edges if not edge.link_faces]
        if loose_edges:
            bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
        loose_vertices = [vert for vert in bm.verts if not vert.link_edges]
        if loose_vertices:
            bmesh.ops.delete(bm, geom=loose_vertices, context="VERTS")
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        filled = _small_holes(bm, extent * 0.12)
        if filled:
            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()
    return merged, filled


def _remesh(obj, voxel_size, quad_faces, vertex_mode):
    if voxel_size is not None:
        obj.data.remesh_voxel_size = voxel_size
        obj.data.use_remesh_preserve_attributes = vertex_mode
        if "FINISHED" not in bpy.ops.object.voxel_remesh():
            raise ValueError("Blender voxel remesh did not complete")
        if not obj.data.polygons:
            raise ValueError("Voxel remesh produced no faces. Try a smaller voxel size")
    if quad_faces is not None:
        result = bpy.ops.object.quadriflow_remesh(
            mode="FACES", target_faces=quad_faces, use_mesh_symmetry=False,
            use_preserve_boundary=True, preserve_attributes=vertex_mode, seed=0,
        )
        if "FINISHED" not in result or not any(p.loop_total == 4 for p in obj.data.polygons):
            raise ValueError("QuadriFlow did not produce quad geometry")


def _unwrap(obj, texture_size):
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        bpy.ops.mesh.select_all(action="SELECT")
        result = bpy.ops.uv.smart_project(
            margin_method="FRACTION", island_margin=2 / texture_size, correct_aspect=False,
        )
        if "FINISHED" not in result:
            raise ValueError("Smart UV projection did not complete")
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    if obj.data.uv_layers.active is None:
        raise ValueError("Smart UV projection produced no atlas")


def _camera(path):
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("schema") != CAMERA_SCHEMA:
        raise ValueError(f"Projection camera must use schema {CAMERA_SCHEMA}")

    def vector(key):
        raw = data.get(key)
        if not isinstance(raw, list) or len(raw) != 3 or any(
            type(n) not in (int, float) or not math.isfinite(n) for n in raw
        ):
            raise ValueError(f"Projection camera needs a finite 3-vector for {key}")
        return np.asarray(raw, dtype=np.float64)

    def span(key):
        value = data.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"Projection camera needs a positive finite {key}")
        return value

    position = vector("position")
    forward = vector("target") - position
    forward_norm = np.linalg.norm(forward)
    if forward_norm == 0:
        raise ValueError("Projection camera target must differ from its position")
    forward /= forward_norm
    right = np.cross(forward, vector("up"))
    right_norm = np.linalg.norm(right)
    if right_norm == 0:
        raise ValueError("Projection camera up must not be parallel to its forward direction")
    right /= right_norm
    up = np.cross(right, forward)
    return position, forward, right, up, span("orthographic_width"), span("orthographic_height")


def _sample_image(source, u, v):
    height, width, _ = source.shape
    x = np.clip(u * width - 0.5, 0, width - 1)
    y = np.clip(v * height - 0.5, 0, height - 1)
    xi, yi = x.astype(int), y.astype(int)
    x2, y2 = np.minimum(xi + 1, width - 1), np.minimum(yi + 1, height - 1)
    fx, fy = (x - xi)[:, None], (y - yi)[:, None]
    lower = source[yi, xi] * (1 - fx) + source[yi, x2] * fx
    upper = source[y2, xi] * (1 - fx) + source[y2, x2] * fx
    return lower * (1 - fy) + upper * fy


class _Projection:
    def __init__(self, config, image, coords, triangles, extent):
        self.position, forward, self.right, self.up, self.width, self.height = config
        self.forward = forward
        self.ray_direction = Vector(forward)
        if np.min(np.einsum("ij,j->i", coords - self.position, forward)) <= 0:
            raise ValueError("Projection camera plane must be in front of the mesh")
        image = bpy.data.images.load(str(image), check_existing=False)
        width, height = image.size
        if width == 0 or height == 0:
            raise ValueError("Projection source image has no pixels")
        self.image = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(self.image)
        self.image = self.image.reshape((height, width, 4))
        # Premultiply before interpolation to keep transparent edge colors out of the bake.
        self.image[:, :, :3] *= self.image[:, :, 3:]
        self.tree = BVHTree.FromPolygons(coords.tolist(), triangles.tolist(), all_triangles=True)
        self.tolerance = extent * 2e-5
        self.counts = dict.fromkeys(
            ("backfacing_texels", "outside_projection_texels", "masked_texels", "occluded_texels"), 0,
        )

    def paint(self, weights, corners, normal, pixels):
        if np.dot(normal, self.forward) >= -1e-6:
            self.counts["backfacing_texels"] += len(weights)
            return 0
        offsets = weights @ corners - self.position
        right = offsets @ self.right
        up = offsets @ self.up
        u, v = right / self.width + 0.5, up / self.height + 0.5
        inside = np.flatnonzero((0 <= u) & (u <= 1) & (0 <= v) & (v <= 1))
        self.counts["outside_projection_texels"] += len(weights) - len(inside)
        samples = _sample_image(self.image, u[inside], v[inside])
        opaque = samples[:, 3] >= 0.5
        self.counts["masked_texels"] += int(np.count_nonzero(~opaque))
        candidates, samples = inside[opaque], samples[opaque]
        depth = offsets[candidates] @ self.forward
        origins = self.position + right[candidates, None] * self.right + up[candidates, None] * self.up
        visible = np.zeros(len(candidates), dtype=bool)
        for index, (origin, distance) in enumerate(zip(origins, depth)):
            hit = self.tree.ray_cast(Vector(origin), self.ray_direction, distance + self.tolerance)
            visible[index] = hit[3] is not None and abs(hit[3] - distance) <= self.tolerance
        self.counts["occluded_texels"] += int(np.count_nonzero(~visible))
        samples = samples[visible]
        pixels[candidates[visible]] = samples[:, :3] / samples[:, 3:4]
        return len(samples)


def _uv_samples(uv, size, occupied):
    pixels = uv * size - 0.5
    lower = np.maximum(np.ceil(pixels.min(axis=0)).astype(int), 0)
    upper = np.minimum(np.floor(pixels.max(axis=0)).astype(int), size - 1)
    if np.any(lower > upper):
        return None
    origin = pixels[0]
    e1, e2 = pixels[1] - origin, pixels[2] - origin
    det = e1[0] * e2[1] - e1[1] * e2[0]
    if abs(det) < 1e-10:
        return None
    xx, yy = np.meshgrid(np.arange(lower[0], upper[0] + 1), np.arange(lower[1], upper[1] + 1))
    dx, dy = xx - origin[0], yy - origin[1]
    w1 = (dx * e2[1] - dy * e2[0]) / det
    w2 = (dy * e1[0] - dx * e1[1]) / det
    w0 = 1 - w1 - w2
    covered = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6) & ~occupied[yy, xx]
    y, x = yy[covered], xx[covered]
    if not len(y):
        return None
    return y, x, np.column_stack((w0[covered], w1[covered], w2[covered]))


def _dilate(pixels, occupied):
    size = len(occupied)
    for _ in range(2):
        previous = occupied.copy()
        for dy, dx in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            target = np.s_[max(0, dy):min(size, size + dy), max(0, dx):min(size, size + dx)]
            source = np.s_[max(0, -dy):min(size, size - dy), max(0, -dx):min(size, size - dx)]
            fill = previous[source] & ~occupied[target]
            pixels[target][fill] = pixels[source][fill]
            occupied[target][fill] = True


def _bake(mesh, args, config, extent):
    mesh.calc_loop_triangles()
    loop_triangles = mesh.loop_triangles
    triangles = _array(loop_triangles, "vertices", 3, np.int32)
    loops = _array(loop_triangles, "loops", 3, np.int32)
    uvs = _array(mesh.uv_layers.active.uv, "vector", 2)
    normals = _array(loop_triangles, "normal", 3)
    coords = _array(mesh.vertices, "co", 3)
    if config is None:
        color_layer = mesh.color_attributes.get(SOURCE_COLOR)
        if color_layer is None:
            raise ValueError("Mesh operations did not preserve the source vertex colors")
        colors = _array(color_layer.data, "color", 4)
        projection = None
    else:
        projection = _Projection(config, args.image, coords, triangles, extent)

    size = args.texture_size
    pixels = np.empty((size, size, 4), dtype=np.float32)
    pixels[:] = (*UNOBSERVED_COLOR, 1) if projection is not None else (0.16, 0.16, 0.16, 1)
    occupied = np.zeros((size, size), dtype=bool)
    painted = 0
    for i, indices in enumerate(loops):
        samples = _uv_samples(uvs[indices], size, occupied)
        if samples is None:
            continue
        y, x, weights = samples
        occupied[y, x] = True
        if projection is None:
            linear = np.clip((weights @ colors[indices])[:, :3], 0, 1)
            pixels[y, x, :3] = np.where(linear <= 0.0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - 0.055)
            painted += len(y)
        else:
            rgb = pixels[y, x, :3]
            painted += projection.paint(weights, coords[triangles[i]], normals[i], rgb)
            pixels[y, x, :3] = rgb

    total = int(occupied.sum())
    if total == 0:
        raise ValueError("UV bake produced no surface texels")
    if painted == 0:
        raise ValueError("Projection camera and image did not observe any mesh texels")
    _dilate(pixels, occupied)
    image = bpy.data.images.new("Base Color", size, size, alpha=False)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    image.file_format = "PNG"
    image.pack()
    stats = {"surface_texels": total, "painted_texels": painted,
             "unobserved_texels": total - painted, "color_coverage": painted / total}
    if projection is not None:
        stats.update(projection.counts)
        stats["unobserved_color_srgb"] = list(UNOBSERVED_COLOR)
    return image, stats


def _assign_texture(obj, image):
    material = bpy.data.materials.new("Finished Base Color")
    material.use_nodes = True
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Roughness"].default_value = 0.8
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = image
    material.node_tree.links.new(texture.outputs["Color"], shader.inputs["Base Color"])
    obj.data.materials.clear()
    obj.data.materials.append(material)
    for layer in list(obj.data.color_attributes):
        obj.data.color_attributes.remove(layer)


def _peak_working_set():
    if sys.platform != "win32":
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024

    import ctypes
    from ctypes import wintypes

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = (
            ("cb", wintypes.DWORD), ("page_fault_count", wintypes.DWORD),
            ("peak_working_set_size", ctypes.c_size_t), ("working_set_size", ctypes.c_size_t),
            ("quota_peak_paged_pool_usage", ctypes.c_size_t), ("quota_paged_pool_usage", ctypes.c_size_t),
            ("quota_peak_non_paged_pool_usage", ctypes.c_size_t), ("quota_non_paged_pool_usage", ctypes.c_size_t),
            ("pagefile_usage", ctypes.c_size_t), ("peak_pagefile_usage", ctypes.c_size_t),
        )

    counters = ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    current_process = ctypes.windll.kernel32.GetCurrentProcess
    current_process.restype = wintypes.HANDLE
    memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
    memory_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD]
    memory_info.restype = wintypes.BOOL
    if memory_info(current_process(), ctypes.byref(counters), counters.cb):
        return counters.peak_working_set_size
    return None


def finish(args):
    start = time.perf_counter()
    vertex_mode = args.mode == "vertex"
    config = None if vertex_mode else _camera(args.camera)
    obj = _import_mesh(args.source, vertex_mode)
    input_triangles = _triangles(obj.data)
    input_vertices = len(obj.data.vertices)
    coords = _array(obj.data.vertices, "co", 3)
    extent = float(np.linalg.norm(np.ptp(coords, axis=0)))
    if not math.isfinite(extent) or extent <= 0:
        raise ValueError("Source GLB contains invalid or empty bounds")
    del coords

    # Bound the size of BMesh, remeshing and UV working sets for very dense generators.
    cleanup_budget = max(args.target_tris * 3, 150_000)
    if input_triangles > cleanup_budget:
        _decimate(obj, cleanup_budget)
    pre_cleanup_triangles = _triangles(obj.data)
    merged_vertices, filled_faces = _clean(obj.data, extent)
    _remesh(obj, args.voxel_size, args.quad_faces, vertex_mode)
    _decimate(obj, args.target_tris)
    # The GLB exporter also validates mesh data. Repair before UV and statistics
    # so it cannot silently drop geometry after baking and changing the count.
    repaired_mesh = obj.data.validate(clean_customdata=False)
    output_triangles = _triangles(obj.data)
    if output_triangles == 0:
        raise ValueError("Mesh finishing produced no faces")
    _unwrap(obj, args.texture_size)
    image, bake_stats = _bake(obj.data, args, config, extent)
    _assign_texture(obj, image)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as temporary:
        temporary_output = Path(temporary) / args.output.name
        result = bpy.ops.export_scene.gltf(
            filepath=str(temporary_output), export_format="GLB", use_selection=True,
            export_image_format="AUTO", export_animations=False, export_vertex_color="NONE",
        )
        if "FINISHED" not in result:
            raise ValueError("Could not export the finished GLB")
        temporary_output.replace(args.output)
    return {
        "device": "CPU", "blender_version": bpy.app.version_string, "mode": args.mode,
        "input_triangles": input_triangles, "input_vertices": input_vertices,
        "pre_cleanup_triangles": pre_cleanup_triangles, "merged_vertices": merged_vertices,
        "filled_faces": filled_faces, "repaired_mesh": repaired_mesh, "output_triangles": output_triangles,
        "output_vertices": len(obj.data.vertices),
        "output_quads": sum(p.loop_total == 4 for p in obj.data.polygons),
        "texture_size": args.texture_size, "elapsed_seconds": round(time.perf_counter() - start, 3),
        "peak_working_set_bytes": _peak_working_set(),
        **bake_stats,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--target-tris", type=int, default=50_000)
    parser.add_argument("--texture-size", type=int, default=1024)
    parser.add_argument("--mode", choices=("vertex", "projection"), required=True)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--camera", type=Path)
    parser.add_argument("--voxel-size", type=float)
    parser.add_argument("--quad-faces", type=int)
    parser.add_argument("--metrics", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.source.suffix.lower() != ".glb" or not args.source.is_file() or args.output.suffix.lower() != ".glb":
        parser.error("Source must be an existing GLB and output must end in .glb")
    if args.mode == "projection":
        if not args.image or not args.image.is_file() or not args.camera or not args.camera.is_file():
            parser.error("Projection requires an existing --image and --camera")
    elif args.image or args.camera:
        parser.error("--image and --camera are for projection mode")
    if args.target_tris < 1 or not 16 <= args.texture_size <= 4096:
        parser.error("Target triangles must be positive and texture size must be between 16 and 4096")
    if args.voxel_size is not None and (not math.isfinite(args.voxel_size) or args.voxel_size <= 0):
        parser.error("Voxel size must be positive and finite")
    if args.quad_faces is not None and not 1 <= args.quad_faces <= args.target_tris // 2:
        parser.error("Quad face count must be positive and its triangle equivalent must fit the budget")
    paths = [path.resolve() for path in (args.source, args.output, args.metrics, args.image, args.camera) if path]
    if len(paths) != len(set(paths)):
        parser.error("Inputs, output and metrics must be distinct")
    args.metrics.parent.mkdir(parents=True, exist_ok=True)
    metrics = finish(args)
    with TemporaryDirectory(dir=args.metrics.parent) as temporary:
        staged = Path(temporary) / args.metrics.name
        staged.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
        staged.replace(args.metrics)
    print(json.dumps(metrics))
    return 0


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    main(argv)
