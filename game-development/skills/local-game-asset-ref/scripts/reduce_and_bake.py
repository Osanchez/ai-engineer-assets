#!/usr/bin/env python3
"""Reduce a generated (trellis2mlx) PNG-textured GLB to low triangle budgets and bake its look onto them.

Run with the trellis2mlx venv python (needs pymeshlab, trimesh, numpy) through the memory guard:

  python3 memguard.py -- <trellis2mlx>/.venv/bin/python reduce_and_bake.py IN_png.glb --out-dir DIR --name NAME \
      --target-faces 6000 3000 1500 --texture-size 1024 [--rotate-z DEG] [--length 10]

Steps per budget:
  1. One closed shell from the generated mesh: pymeshlab alpha wrap (alpha/offset in % of the bbox diagonal).
  2. Geometry-only reduction, two candidates, the better (lower symmetric Hausdorff RMS, closed, manifold) is kept:
       A. pymeshlab quadric edge collapse with planar quadrics (flat planes) and topology preserved;
       B. Blender planar dissolve (flat planes become n-gons) -> triangulate -> collapse to the target.
  3. Blender (background): orient (front -Y), scale uniformly so the Y length is --length, wheels/feet on Z = 0,
     centred in XY; sharp edges (> --sharp-deg) marked sharp and as UV seams; smart UV project, packed islands with
     at least --pad pixels padding.
  4. Cycles selected-to-active bake from the generated mesh: base colour, roughness, tangent-space normal.
     The ray distance grows until under 3 % of used texels miss; misses and padding are filled from neighbours.
  5. Writes NAME_<n>.glb, NAME_<n>.blend (images packed), NAME_<n>_{color,rough,normal}.png and NAME_<n>.json (stats).

Existing outputs are kept unless --force is given; intermediate meshes in DIR/work are always rewritten.
Never calls trimesh split(); pieces are counted on face adjacency.
"""
import json
import os
import subprocess
import sys
import time

BLENDER = "/Applications/Blender.app/Contents/MacOS/Blender"

try:
    import bpy  # noqa: F401
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


# ----------------------------------------------------------------------------------------------- Blender side
def _bl_clear():
    bpy.ops.wm.read_factory_settings(use_empty=True)  # background process only, never the live session


def _bl_import_ply(path, yup_to_zup=True):
    import math
    bpy.ops.wm.ply_import(filepath=path)
    o = bpy.context.selected_objects[0]
    if yup_to_zup:  # pymeshlab keeps glTF Y-up; Blender's glTF importer turns Y-up into Z-up (+90 deg about X)
        o.rotation_euler = (math.pi / 2, 0, 0)
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return o


def bl_dissolve(a):
    """Candidate B: planar dissolve, triangulate, collapse to target. a = wrap.ply target out.ply angle_deg"""
    import math
    src, target, out, ang = a[0], int(a[1]), a[2], float(a[3])
    _bl_clear()
    o = _bl_import_ply(src, yup_to_zup=False)
    bpy.context.view_layer.objects.active = o
    m = o.modifiers.new("d", "DECIMATE"); m.decimate_type = "DISSOLVE"; m.angle_limit = math.radians(ang)
    bpy.ops.object.modifier_apply(modifier="d")
    m = o.modifiers.new("t", "TRIANGULATE"); bpy.ops.object.modifier_apply(modifier="t")
    for _ in range(6):
        n = len(o.data.polygons)
        if abs(n - target) <= target * 0.005:
            break
        m = o.modifiers.new("c", "DECIMATE"); m.decimate_type = "COLLAPSE"; m.ratio = min(1.0, target / n)
        m.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier="c")
        if len(o.data.polygons) == n:
            break
    bpy.ops.wm.ply_export(filepath=out, export_selected_objects=False, export_normals=False, export_uv=False,
                          export_colors="NONE", ascii_format=False)


def _fill(px, valid, max_iter=4096):
    """Fill invalid texels from the mean of valid 8-neighbours, ring by ring (no wrap-around)."""
    import numpy as np
    px = px.copy(); v = valid.copy()
    H, W = v.shape
    for _ in range(max_iter):
        if v.all():
            break
        P = np.pad(px * v[..., None], ((1, 1), (1, 1), (0, 0)))
        V = np.pad(v.astype(np.float32), 1)
        acc = np.zeros_like(px); cnt = np.zeros((H, W), np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                acc += P[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                cnt += V[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        new = (~v) & (cnt > 0)
        if not new.any():
            break
        px[new] = acc[new] / cnt[new][:, None]
        v |= new
    return px


def _uv_coverage(obj, size, ids=False):
    """Rasterise UV triangles: True where a texel centre lies inside a face (or the UV island id + 1)."""
    import numpy as np
    from bpy_extras import mesh_utils
    me = obj.data
    uv = me.uv_layers.active.data
    cov = np.zeros((size, size), np.int32)
    isl = {}
    for k, faces in enumerate(mesh_utils.mesh_linked_uv_islands(me)):
        for f in faces:
            isl[f] = k + 1
    for p in me.polygons:
        pts = [uv[li].uv * size for li in p.loop_indices]
        for k in range(1, len(pts) - 1):
            a, b, c = pts[0], pts[k], pts[k + 1]
            x0 = max(int(min(a.x, b.x, c.x)), 0); x1 = min(int(max(a.x, b.x, c.x)) + 1, size)
            y0 = max(int(min(a.y, b.y, c.y)), 0); y1 = min(int(max(a.y, b.y, c.y)) + 1, size)
            if x1 <= x0 or y1 <= y0:
                continue
            X, Y = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
            d = (b.y - c.y) * (a.x - c.x) + (c.x - b.x) * (a.y - c.y)
            if abs(d) < 1e-12:
                continue
            l1 = ((b.y - c.y) * (X - c.x) + (c.x - b.x) * (Y - c.y)) / d
            l2 = ((c.y - a.y) * (X - c.x) + (a.x - c.x) * (Y - c.y)) / d
            l3 = 1 - l1 - l2
            e = -1e-6
            inside = (l1 >= e) & (l2 >= e) & (l3 >= e)
            cov[y0:y1, x0:x1][inside] = isl[p.index]
    return cov if ids else cov > 0


def _min_gap(idmap, limit):
    """Smallest gap in texels between two UV islands (grow all islands one texel per step until two meet)."""
    import numpy as np
    m = idmap.copy(); H, W = m.shape
    for k in range(1, limit + 1):
        P = np.pad(m, 1)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = P[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
            clash = (m > 0) & (nb > 0) & (nb != m)
            if clash.any():
                return 2 * k - 2
        grow = m.copy()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = P[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
            grow = np.where((grow == 0) & (nb > 0), nb, grow)
        m = grow
    return 2 * limit


def bl_bake(a):
    """a = raw_png.glb low.ply out_stem size rotate_z length sharp_deg pad"""
    import math
    import bmesh
    import numpy as np
    from mathutils import Vector
    raw_glb, low_ply, stem, size, rotz, length, sharp, pad = (a[0], a[1], a[2], int(a[3]), float(a[4]),
                                                              float(a[5]), float(a[6]), int(a[7]))
    t0 = time.time()
    _bl_clear()
    bpy.ops.import_scene.gltf(filepath=raw_glb)
    raws = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    for o in list(bpy.context.scene.objects):
        if o.type != "MESH":
            bpy.data.objects.remove(o)
    bpy.ops.object.select_all(action="DESELECT")
    for o in raws:
        o.select_set(True)
    bpy.context.view_layer.objects.active = raws[0]
    if len(raws) > 1:
        bpy.ops.object.join()
    raw = bpy.context.view_layer.objects.active
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    raw.name = "generated"
    low = _bl_import_ply(low_ply, yup_to_zup=True)
    low.name = os.path.basename(stem)

    # orient, uniform scale, ground, centre (measured on the low shell, applied to both)
    for o in (raw, low):
        o.rotation_euler = (0, 0, math.radians(rotz))
    bpy.context.view_layer.update()
    bb = [low.matrix_world @ Vector(c) for c in low.bound_box]
    ly = max(p.y for p in bb) - min(p.y for p in bb)
    s = length / ly if length > 0 else 1.0  # 0 keeps the size
    for o in (raw, low):
        o.scale = (s, s, s)
    bpy.context.view_layer.update()
    bb = [low.matrix_world @ Vector(c) for c in low.bound_box]
    off = Vector((-(max(p.x for p in bb) + min(p.x for p in bb)) / 2, -(max(p.y for p in bb) + min(p.y for p in bb)) / 2,
                  -min(p.z for p in bb)))
    for o in (raw, low):
        o.location = off
        bpy.ops.object.select_all(action="DESELECT"); o.select_set(True); bpy.context.view_layer.objects.active = o
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # sharp edges: flat shading across them, seams there; smooth elsewhere
    bm = bmesh.new(); bm.from_mesh(low.data)
    lim = math.radians(sharp); nsharp = 0
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        sh = e.is_manifold and e.calc_face_angle(0) > lim
        e.smooth = not sh; e.seam = sh; nsharp += sh
    bm.to_mesh(low.data); bm.free()

    # UVs: smart project (keeps the sharp-edge seams), islands evened, packed, margin grown until islands are >= 2*pad px apart
    bpy.ops.object.select_all(action="DESELECT"); low.select_set(True); bpy.context.view_layer.objects.active = low
    bpy.context.scene.tool_settings.use_uv_select_sync = True
    bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.0, area_weight=0.0,
                             correct_aspect=True, scale_to_bounds=False)
    bpy.ops.uv.select_all(action="SELECT")
    bpy.ops.uv.average_islands_scale()
    margin = 2.0 * pad / size
    for _ in range(8):  # grow the pack margin until every pair of islands is at least 2 * pad texels apart
        bpy.ops.uv.pack_islands(rotate=True, margin_method="ADD", margin=margin)
        bpy.ops.object.mode_set(mode="OBJECT")
        gap = _min_gap(_uv_coverage(low, size, ids=True), 2 * pad + 2)
        print(f"[bake] pack margin {margin:.4f} min gap {gap}px", flush=True)
        if gap >= 2 * pad:
            break
        margin *= 1.4
        bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.uv.select_all(action="SELECT")
    if bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    cov = _uv_coverage(low, size)

    # material + bake targets
    mat = bpy.data.materials.new(low.name); mat.use_nodes = True
    nt = mat.node_tree; bsdf = nt.nodes["Principled BSDF"]
    imgs = {}
    for key, cs in (("color", "sRGB"), ("rough", "Non-Color"), ("normal", "Non-Color")):
        im = bpy.data.images.new(f"{low.name}_{key}", size, size, alpha=True, float_buffer=False)
        im.colorspace_settings.name = cs
        n = nt.nodes.new("ShaderNodeTexImage"); n.image = im; n.name = key
        if cs != "sRGB":
            n.interpolation = "Linear"
        imgs[key] = (im, n)
    nt.links.new(imgs["color"][1].outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(imgs["rough"][1].outputs["Color"], bsdf.inputs["Roughness"])
    nm = nt.nodes.new("ShaderNodeNormalMap"); nm.space = "TANGENT"
    nt.links.new(imgs["normal"][1].outputs["Color"], nm.inputs["Color"]); nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    bsdf.inputs["Metallic"].default_value = 0.0
    low.data.materials.clear(); low.data.materials.append(mat)

    sc = bpy.context.scene; sc.render.engine = "CYCLES"; sc.cycles.device = "CPU"; sc.cycles.samples = 4
    bk = sc.render.bake; bk.use_selected_to_active = True; bk.margin = 0; bk.use_clear = True
    bpy.ops.object.select_all(action="DESELECT"); raw.select_set(True); low.select_set(True)
    bpy.context.view_layer.objects.active = low
    dims = low.dimensions; diag = (dims.x ** 2 + dims.y ** 2 + dims.z ** 2) ** 0.5

    def bake(key, btype, **kw):
        im, node = imgs[key]
        im.pixels.foreach_set(np.zeros(size * size * 4, np.float32))
        for nn in nt.nodes:
            nn.select = False
        node.select = True; nt.nodes.active = node
        bpy.ops.object.bake(type=btype, use_selected_to_active=True, cage_extrusion=ext, max_ray_distance=ray,
                            margin=0, use_clear=True, **kw)
        px = np.empty(size * size * 4, np.float32); im.pixels.foreach_get(px)
        return px.reshape(size, size, 4)

    stats = {"sharp_edges": nsharp, "used_texels": int(cov.sum()), "coverage": round(float(cov.mean()), 4), "min_island_gap_px": gap, "pack_margin": margin}
    for frac in (0.01, 0.02, 0.035, 0.05, 0.08):
        ext = diag * frac; ray = ext * 2.0
        col = bake("color", "DIFFUSE", pass_filter={"COLOR"})
        hit = col[..., 3] > 0.5
        miss = float((cov & ~hit).sum()) / max(int(cov.sum()), 1)
        stats.setdefault("tries", []).append({"extrusion": round(ext, 4), "max_ray": round(ray, 4), "miss": round(miss, 4)})
        print(f"[bake] extrusion {ext:.4f} ray {ray:.4f} miss {miss*100:.2f}%", flush=True)
        if miss < 0.03:
            break
    stats.update(extrusion=ext, max_ray=ray, miss_color=miss)
    rough = bake("rough", "ROUGHNESS")
    norm = bake("normal", "NORMAL", normal_space="TANGENT")
    stats["miss_rough"] = float((cov & ~(rough[..., 3] > 0.5)).sum()) / max(int(cov.sum()), 1)
    stats["miss_normal"] = float((cov & ~(norm[..., 3] > 0.5)).sum()) / max(int(cov.sum()), 1)
    for key, px in (("color", col), ("rough", rough), ("normal", norm)):
        valid = cov & (px[..., 3] > 0.5)
        f = _fill(px[..., :3], valid)
        out = np.concatenate([f, np.ones((size, size, 1), np.float32)], -1)
        im = imgs[key][0]
        im.pixels.foreach_set(out.ravel())
        im.filepath_raw = f"{stem}_{key}.png"; im.file_format = "PNG"; im.save()
        im.pack()

    bpy.data.objects.remove(raw)
    bpy.ops.outliner.orphans_purge(do_recursive=True)
    bpy.ops.object.select_all(action="DESELECT"); low.select_set(True); bpy.context.view_layer.objects.active = low
    bpy.ops.export_scene.gltf(filepath=f"{stem}.glb", export_format="GLB", use_selection=True, export_yup=True,
                              export_normals=True, export_texcoords=True, export_materials="EXPORT")
    bpy.ops.wm.save_as_mainfile(filepath=f"{stem}.blend", compress=True)
    d = low.dimensions
    stats.update(faces=len(low.data.polygons), size_xyz=[round(d.x, 4), round(d.y, 4), round(d.z, 4)],
                 seconds=round(time.time() - t0, 1))
    json.dump(stats, open(f"{stem}.json", "w"), indent=1)
    print("[bake] done", json.dumps(stats), flush=True)


# ----------------------------------------------------------------------------------------------- Python side
def _topo(V, F):
    """closed / manifold / pieces on positions only (no visuals, no split())."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    _, inv = np.unique(np.round(V, 7), axis=0, return_inverse=True)
    F = inv.reshape(-1)[F]
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    ue, cnt = np.unique(e, axis=0, return_counts=True)
    fid = np.tile(np.arange(len(F)), 3)
    _, einv = np.unique(e, axis=0, return_inverse=True)
    order = np.argsort(einv.reshape(-1), kind="stable")
    ei = einv.reshape(-1)[order]; fi = fid[order]
    same = ei[1:] == ei[:-1]
    g = coo_matrix((np.ones(same.sum()), (fi[:-1][same], fi[1:][same])), shape=(len(F), len(F)))
    pieces = connected_components(g, directed=False)[0]
    return {"faces": int(len(F)), "boundary_edges": int((cnt == 1).sum()), "non_manifold_edges": int((cnt > 2).sum()),
            "pieces": int(pieces)}


def _blender(args, stage, log):
    cmd = [args.blender, "--background", "--factory-startup", "--python", os.path.abspath(__file__), "--", stage] + log
    r = subprocess.run(cmd, capture_output=True, text=True)
    tail = "\n".join(l for l in r.stdout.splitlines() if l.startswith("[bake]") or "Error" in l)
    if tail:
        print(tail, flush=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"blender stage {stage} failed")


def main():
    import argparse
    import pymeshlab as pml
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("input_glb")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--target-faces", type=int, nargs="+", required=True)
    p.add_argument("--texture-size", type=int, default=1024)
    p.add_argument("--alpha", type=float, default=0.25, help="alpha wrap ball size, %% of bbox diagonal")
    p.add_argument("--offset", type=float, default=0.05, help="alpha wrap offset, %% of bbox diagonal")
    p.add_argument("--rotate-z", type=float, default=0.0, help="degrees about Z (after Y-up -> Z-up) so the front faces -Y")
    p.add_argument("--length", type=float, default=0.0, help="Y length in output units; 0 keeps the size")
    p.add_argument("--sharp-deg", type=float, default=35.0)
    p.add_argument("--dissolve-deg", type=float, default=5.0)
    p.add_argument("--pad", type=int, default=8, help="texture padding in pixels (each side of an island)")
    p.add_argument("--blender", default=BLENDER)
    p.add_argument("--force", action="store_true", help="replace existing output files, edited .blend files included")
    args = p.parse_args()
    outputs = [os.path.join(args.out_dir, f"{args.name}_{n}{end}") for n in args.target_faces
               for end in (".blend", ".glb", "_color.png", "_rough.png", "_normal.png", ".json")]
    outputs.append(os.path.join(args.out_dir, f"{args.name}_report.json"))
    existing = [path for path in outputs if os.path.lexists(path)]
    if existing and not args.force:
        p.error(f"already exists (use --force to replace): {', '.join(existing)}")
    os.makedirs(args.out_dir, exist_ok=True)
    work = os.path.join(args.out_dir, "work"); os.makedirs(work, exist_ok=True)
    report = {"input": args.input_glb, "args": vars(args), "budgets": {}}

    t = time.time()
    ms = pml.MeshSet(); ms.load_new_mesh(args.input_glb)
    raw_m = ms.current_mesh()
    ms.apply_filter("meshing_merge_close_vertices", threshold=pml.PercentageValue(0.001))
    ms.apply_filter("generate_alpha_wrap", alpha=pml.PercentageValue(args.alpha), offset=pml.PercentageValue(args.offset))
    wrap_path = os.path.join(work, "wrap.ply"); ms.save_current_mesh(wrap_path, save_vertex_color=False, save_vertex_normal=False)
    ms.clear(); del raw_m
    ms.load_new_mesh(wrap_path)  # id 0 = wrap
    wm = ms.current_mesh()
    report["wrap"] = _topo(wm.vertex_matrix(), wm.face_matrix()); report["wrap"]["seconds"] = round(time.time() - t, 1)
    print("[wrap]", report["wrap"], flush=True)

    for n in args.target_faces:
        b = {}
        # candidate A: pymeshlab planar QEM
        ms.set_current_mesh(0); ms.apply_filter("generate_copy_of_current_mesh")
        for tgt in (max(n * 8, 40000), n * 2, n):
            if ms.current_mesh().face_number() > tgt:
                ms.apply_filter("meshing_decimation_quadric_edge_collapse", targetfacenum=tgt, qualitythr=0.5,
                                preserveboundary=True, preservenormal=True, preservetopology=True, optimalplacement=True,
                                planarquadric=True, planarweight=0.002, qualityweight=False, autoclean=True)
        pa = os.path.join(work, f"qem_{n}.ply"); ms.save_current_mesh(pa, save_vertex_color=False, save_vertex_normal=False)
        # candidate B: Blender planar dissolve + collapse
        pb = os.path.join(work, f"dissolve_{n}.ply")
        _blender(args, "dissolve", [wrap_path, str(n), pb, str(args.dissolve_deg)])
        for tag, path in (("qem", pa), ("dissolve", pb)):
            ms.load_new_mesh(path); cid = ms.current_mesh_id(); m = ms.current_mesh()
            topo = _topo(m.vertex_matrix(), m.face_matrix())
            h1 = ms.get_hausdorff_distance(sampledmesh=cid, targetmesh=0, samplevert=False, samplenum=100000, sampleface=True)
            h2 = ms.get_hausdorff_distance(sampledmesh=0, targetmesh=cid, samplevert=False, samplenum=100000, sampleface=True)
            topo.update(rms=round(max(h1["RMS"], h2["RMS"]) / h1["diag_mesh_0"] * 100, 4),
                        max=round(max(h1["max"], h2["max"]) / h1["diag_mesh_0"] * 100, 4))
            b[tag] = topo
        ok = {k: v for k, v in b.items() if v["boundary_edges"] == 0 and v["non_manifold_edges"] == 0
              and abs(v["faces"] - n) <= 0.02 * n}
        pick = min(ok or b, key=lambda k: (ok or b)[k]["rms"])
        b["picked"] = pick
        print(f"[reduce {n}]", json.dumps(b), flush=True)
        stem = os.path.join(args.out_dir, f"{args.name}_{n}")
        _blender(args, "bake", [args.input_glb, pa if pick == "qem" else pb, stem, str(args.texture_size),
                                str(args.rotate_z), str(args.length or 0), str(args.sharp_deg), str(args.pad)])
        b["bake"] = json.load(open(f"{stem}.json"))
        # final check on the exported GLB, geometry only
        import trimesh
        sc = trimesh.load(f"{stem}.glb", force="scene", process=False)
        g = [gm for gm in sc.dump()] if hasattr(sc, "dump") else [sc]
        V = g[0].vertices; F = g[0].faces
        b["final"] = _topo(V, F)
        report["budgets"][n] = b
        ms.set_current_mesh(0)
    json.dump(report, open(os.path.join(args.out_dir, f"{args.name}_report.json"), "w"), indent=1)
    print("[done]", os.path.join(args.out_dir, f"{args.name}_report.json"))


if __name__ == "__main__":
    if IN_BLENDER:
        a = sys.argv[sys.argv.index("--") + 1:]
        {"dissolve": bl_dissolve, "bake": bl_bake}[a[0]](a[1:])
    else:
        main()
