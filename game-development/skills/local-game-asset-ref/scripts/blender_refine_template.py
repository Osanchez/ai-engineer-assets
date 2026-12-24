"""
Reusable Blender 5.3.1 MCP Phase 4 Refinement Helper for trellis2mlx GLB outputs.

Usage inside `blender.execute_blender_code`:
    import sys
    sys.path.insert(0, "<absolute path of this skill>/scripts")
    from blender_refine_template import refine_trellis_asset

    result = refine_trellis_asset(
        glb_path="<work dir>/knight_raw.glb",
        asset_name="Knight",
        target_height=1.70,
        target_tris=18000,
        remesh_mode="DECIMATE",  # "DECIMATE" | "VOXEL" | "VOXEL_BAKE" | "QUAD"
        roughness_floor=0.46,
        render_out="<work dir>/knight_witness.png",
        export_fbx="<work dir>/knight_gameready.fbx",
    )
"""
import math
import os
import bpy
import bmesh
from mathutils import Vector


def clear_scene_keep_mcp(allow_unsaved: bool = False) -> None:
    """Remove scene objects & orphaned datablocks WITHOUT calling read_factory_settings().

    Refuses when the open file has unsaved changes, unless allow_unsaved=True.
    """
    if bpy.data.is_dirty and not allow_unsaved:
        raise RuntimeError(
            "The open Blender file has unsaved changes and clearing the scene would lose them. "
            "Save it, or get the user's agreement, then pass allow_unsaved=True if it is still flagged."
        )
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for col in list(bpy.data.collections):
        if col.users == 0:
            bpy.data.collections.remove(col)
    try:
        bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
    except Exception:
        pass


def _remove_studio_objects(*names: str) -> None:
    """Remove lights and cameras left by an earlier render, so that views do not get brighter."""
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type not in {"LIGHT", "CAMERA"}:
            continue
        data, store = obj.data, bpy.data.lights if obj.type == "LIGHT" else bpy.data.cameras
        bpy.data.objects.remove(obj, do_unlink=True)
        if data.users == 0:
            store.remove(data)


def _is_outfit_pt(pt: Vector, h: float) -> bool:
    """Return True when point lies inside torso clothing, sleeves, hair under the arms, or a skirt (Blender Z-up [0..h])."""
    if pt.z < 0.36 * h or pt.z >= 0.77 * h:
        return False
    if pt.z >= 0.635 * h:
        return True
    arm_x = 0.128 * h + 0.36 * (0.62 * h - pt.z)
    return abs(pt.x) < arm_x


def finish_refined_obj_for_roblox(
    obj_path: str,
    asset_name: str,
    base_png: str,
    rough_png: str | None = None,
    metal_png: str | None = None,
    target_height: float = 1.70,
    roughness_floor: float = 0.48,
    render_out: str | None = None,
    face_render_out: str | None = None,
    outfit_render_out: str | None = None,
    export_roblox_fbx: str | None = None,
    roblox_height_studs: float = 5.52,
    split_outfit_for_roblox: bool = True,
    outfit_sharp_angle_deg: float = 52.0,
    asset_type: str = "prop",
    allow_unsaved: bool = False,
):
    """Import Stage 3.5 refined OBJ, weld UV-cut vertices cleanly, keep crisp outfit creases, tune PBR, and export.

    asset_type is "humanoid", "quadruped" or "prop". Only a humanoid is split into _Body and _Outfit parts,
    because the split uses human body proportions.
    """
    if asset_type not in {"humanoid", "quadruped", "prop"}:
        raise ValueError(f"Unknown asset_type: {asset_type!r}")
    clear_scene_keep_mcp(allow_unsaved=allow_unsaved)
    before = set(bpy.data.objects)
    bpy.ops.wm.obj_import(filepath=obj_path)
    added = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    obj = added[0]
    obj.name = f"{asset_name}_GameReady"

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    verts_w = [obj.matrix_world @ v.co for v in obj.data.vertices]
    min_x, max_x = min(v.x for v in verts_w), max(v.x for v in verts_w)
    min_y, max_y = min(v.y for v in verts_w), max(v.y for v in verts_w)
    min_z, max_z = min(v.z for v in verts_w), max(v.z for v in verts_w)
    sf = float(target_height) / max(1e-5, max_z - min_z)
    cx, cy = 0.5 * (min_x + max_x), 0.5 * (min_y + max_y)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for v in bm.verts:
        w = obj.matrix_world @ v.co
        v.co = Vector(((w.x - cx) * sf, (w.y - cy) * sf, (w.z - min_z) * sf))
    # Weld coincident UV-split OBJ vertices in normalized target_height space (preserves BMLoop UVs 100%, closes micro-slits!)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.00045)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        f.smooth = True

    sharp_cos = math.cos(math.radians(outfit_sharp_angle_deg))
    sharp_outfit_edges = 0
    for e in bm.edges:
        if len(e.link_faces) == 2:
            mid = 0.5 * (e.verts[0].co + e.verts[1].co)
            if _is_outfit_pt(mid, target_height) and e.link_faces[0].normal.dot(e.link_faces[1].normal) < sharp_cos:
                e.smooth = False
                sharp_outfit_edges += 1
            else:
                e.smooth = True

    bm.to_mesh(obj.data)
    bm.free()
    obj.matrix_world = obj.matrix_world.Identity(4)
    obj.data.update()

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    try:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    except Exception:
        pass
    bpy.ops.object.shade_smooth()

    obj.data.materials.clear()
    mat = bpy.data.materials.new(f"{asset_name}_PBR")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out_n = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.34

    tex_c = nt.nodes.new("ShaderNodeTexImage")
    img_c = bpy.data.images.load(base_png, check_existing=True)
    img_c.colorspace_settings.name = "sRGB"
    tex_c.image = img_c
    nt.links.new(tex_c.outputs["Color"], bsdf.inputs["Base Color"])

    if rough_png and os.path.exists(rough_png):
        tex_r = nt.nodes.new("ShaderNodeTexImage")
        img_r = bpy.data.images.load(rough_png, check_existing=True)
        img_r.colorspace_settings.name = "Non-Color"
        tex_r.image = img_r
        mx_r = nt.nodes.new("ShaderNodeMath")
        mx_r.operation = "MAXIMUM"
        mx_r.inputs[1].default_value = float(roughness_floor)
        nt.links.new(tex_r.outputs["Color"], mx_r.inputs[0])
        nt.links.new(mx_r.outputs["Value"], bsdf.inputs["Roughness"])
    else:
        bsdf.inputs["Roughness"].default_value = max(0.54, float(roughness_floor))

    if metal_png and os.path.exists(metal_png):
        tex_m = nt.nodes.new("ShaderNodeTexImage")
        img_m = bpy.data.images.load(metal_png, check_existing=True)
        img_m.colorspace_settings.name = "Non-Color"
        tex_m.image = img_m
        mn_m = nt.nodes.new("ShaderNodeMath")
        mn_m.operation = "MINIMUM"
        mn_m.inputs[1].default_value = 0.16
        nt.links.new(tex_m.outputs["Color"], mn_m.inputs[0])
        nt.links.new(mn_m.outputs["Value"], bsdf.inputs["Metallic"])
    else:
        bsdf.inputs["Metallic"].default_value = 0.04

    obj.data.materials.append(mat)

    wn = obj.modifiers.new("SmoothNormals", "WEIGHTED_NORMAL")
    wn.mode = "FACE_AREA_WITH_ANGLE"
    wn.weight = 50
    wn.keep_sharp = True
    bpy.ops.object.modifier_apply(modifier=wn.name)

    if render_out:
        setup_3pt_studio_and_render(obj, render_out)

    if face_render_out:
        render_face_closeup(obj, face_render_out)

    if outfit_render_out:
        render_outfit_closeup(obj, outfit_render_out)

    total_tris = sum(max(1, len(p.vertices) - 2) for p in obj.data.polygons)
    part_tris = None
    if export_roblox_fbx:
        os.makedirs(os.path.dirname(export_roblox_fbx), exist_ok=True)
        s = float(roblox_height_studs) / float(target_height)

        def _prep_scaled(part_name: str):
            cp = obj.copy()
            cp.data = obj.data.copy()
            cp.name = part_name
            bpy.context.scene.collection.objects.link(cp)
            cp.scale = (s, s, s)
            bpy.ops.object.select_all(action="DESELECT")
            cp.select_set(True)
            bpy.context.view_layer.objects.active = cp
            bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
            return cp

        export_objs = []
        if asset_type == "humanoid" and split_outfit_for_roblox and total_tris > 19500:
            body_obj = _prep_scaled(f"{asset_name}_Body")
            outfit_obj = _prep_scaled(f"{asset_name}_Outfit")
            for sub_o, keep_outfit in ((outfit_obj, True), (body_obj, False)):
                sbm = bmesh.new()
                sbm.from_mesh(sub_o.data)
                drop = [
                    f for f in sbm.faces
                    if _is_outfit_pt(f.calc_center_median(), roblox_height_studs) != keep_outfit
                ]
                if drop:
                    bmesh.ops.delete(sbm, geom=drop, context="FACES")
                orphan_v = [v for v in sbm.verts if not v.link_faces]
                if orphan_v:
                    bmesh.ops.delete(sbm, geom=orphan_v, context="VERTS")
                sbm.to_mesh(sub_o.data)
                sbm.free()
                sub_o.data.update()
            part_tris = {
                "Body": sum(max(1, len(p.vertices) - 2) for p in body_obj.data.polygons),
                "Outfit": sum(max(1, len(p.vertices) - 2) for p in outfit_obj.data.polygons),
            }
            export_objs = [body_obj, outfit_obj]
        else:
            rbx = _prep_scaled(asset_name)
            export_objs = [rbx]

        bpy.ops.object.select_all(action="DESELECT")
        for eo in export_objs:
            eo.select_set(True)
        bpy.context.view_layer.objects.active = export_objs[0]
        bpy.ops.export_scene.fbx(
            filepath=export_roblox_fbx,
            use_selection=True,
            axis_forward="-Z",
            axis_up="Y",
            global_scale=1.0,
            apply_unit_scale=False,
            apply_scale_options="FBX_SCALE_ALL",
            object_types={"MESH"},
            mesh_smooth_type="OFF",
            add_leaf_bones=False,
            bake_anim=False,
            path_mode="COPY",
            embed_textures=True,
        )
        for eo in export_objs:
            bpy.data.objects.remove(eo, do_unlink=True)

    return {
        "asset": asset_name,
        "final_tris": total_tris,
        "part_tris": part_tris,
        "sharp_outfit_edges": sharp_outfit_edges,
        "final_verts": len(obj.data.vertices),
        "witness_render": render_out,
        "face_render": face_render_out,
        "outfit_render": outfit_render_out,
        "exported_fbx": export_roblox_fbx,
    }


def import_and_join_glb(glb_path: str, asset_name: str):
    """Import GLB and join constituent MESH objects cleanly into one raw mesh."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=glb_path)
    added = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in added if o.type == "MESH" and len(o.data.vertices) > 0]
    for o in added:
        if o.type != "MESH":
            bpy.data.objects.remove(o, do_unlink=True)
    if not meshes:
        raise RuntimeError(f"No valid MESH objects found inside {glb_path}")

    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()

    obj = bpy.context.view_layer.objects.active
    obj.name = f"{asset_name}_Raw"
    return obj


def normalize_to_origin_and_height(obj, target_height: float = 1.70) -> dict:
    """Center XY at (0, 0), rest lowest vertex at Z = 0, scale uniformly to target_height, apply transforms."""
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    verts_world = [obj.matrix_world @ v.co for v in obj.data.vertices]
    min_x = min(v.x for v in verts_world)
    max_x = max(v.x for v in verts_world)
    min_y = min(v.y for v in verts_world)
    max_y = max(v.y for v in verts_world)
    min_z = min(v.z for v in verts_world)
    max_z = max(v.z for v in verts_world)

    raw_h = max(1e-5, max_z - min_z)
    scale_factor = float(target_height) / raw_h
    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for v in bm.verts:
        w = obj.matrix_world @ v.co
        v.co = Vector(((w.x - cx) * scale_factor, (w.y - cy) * scale_factor, (w.z - min_z) * scale_factor))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()
    obj.matrix_world = obj.matrix_world.Identity(4)
    obj.data.update()

    xs = [v.co.x for v in obj.data.vertices]
    ys = [v.co.y for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    return {
        "scale_factor": round(scale_factor, 5),
        "bounds_min": [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)],
        "bounds_max": [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)],
    }


def weld_and_remove_floaters(obj, merge_dist: float = 0.0008, min_ratio: float = 0.003) -> dict:
    """Weld coincident UV-split vertices (preserving loop UVs!), smooth-shade, then prune true floaters."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    before_v = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=merge_dist)
    after_weld_v = len(bm.verts)

    bm.verts.ensure_lookup_table()
    visited = set()
    islands = []
    for v in bm.verts:
        if v.index in visited:
            continue
        stack = [v]
        comp = []
        visited.add(v.index)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.link_edges:
                ov = e.other_vert(cur)
                if ov.index not in visited:
                    visited.add(ov.index)
                    stack.append(ov)
        islands.append(comp)

    removed_islands = 0
    if len(islands) > 1:
        largest = max(len(c) for c in islands)
        cutoff = max(4, int(largest * min_ratio))
        drop_verts = []
        for comp in islands:
            if len(comp) < cutoff:
                drop_verts.extend(comp)
                removed_islands += 1
        if drop_verts:
            bmesh.ops.delete(bm, geom=drop_verts, context="VERTS")

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        f.smooth = True
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return {"verts_before_weld": before_v, "verts_after_weld": after_weld_v, "islands": len(islands), "pruned_floaters": removed_islands}


def tune_natural_pbr_materials(obj, roughness_floor: float = 0.45, max_metallic: float = 0.15, specular_level: float = 0.35) -> list:
    """Prevent glossy-plastic appearance by raising skin/fabric roughness floor & calming specular/metallic."""
    tuned = []
    for slot in obj.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if not bsdf:
            continue

        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = min(
                float(bsdf.inputs["Specular IOR Level"].default_value), specular_level
            )

        r_in = bsdf.inputs.get("Roughness")
        if r_in:
            if r_in.is_linked:
                src_sock = r_in.links[0].from_socket
                nt.links.remove(r_in.links[0])
                mx_node = nt.nodes.new("ShaderNodeMath")
                mx_node.operation = "MAXIMUM"
                mx_node.inputs[1].default_value = float(roughness_floor)
                nt.links.new(src_sock, mx_node.inputs[0])
                nt.links.new(mx_node.outputs["Value"], r_in)
            else:
                r_in.default_value = max(float(r_in.default_value), roughness_floor)

        m_in = bsdf.inputs.get("Metallic")
        if m_in and not m_in.is_linked:
            m_in.default_value = min(float(m_in.default_value), max_metallic)

        tuned.append(mat.name)
    return tuned


def setup_3pt_studio_and_render(obj, render_out: str, view_azimuth_deg: float = 22.0) -> str:
    """Build key/fill/rim 3-point lights + framed studio camera and save a witness PNG."""
    _remove_studio_objects("KeyLight", "FillLight", "RimLight", "StudioCam")
    coll = bpy.context.scene.collection
    xs = [v.co.x for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    h = max(0.2, max(zs) - min(zs))
    cz = 0.5 * (min(zs) + max(zs))
    dist = max(2.0, h * 1.95)

    world = bpy.context.scene.world or bpy.data.worlds.new("StudioCheckWorld")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.72, 0.74, 0.78, 1.0)
        bg.inputs["Strength"].default_value = 0.45

    def add_area(name, loc, look_pt, energy, size, color):
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.size = size
        ld.color = color
        lo = bpy.data.objects.new(name, ld)
        lo.location = Vector(loc)
        lo.rotation_euler = (Vector(look_pt) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        coll.objects.link(lo)

    target = (0.0, 0.0, cz)
    add_area("KeyLight", (h * 1.6, -dist * 1.15, cz + h * 1.1), target, 120.0 * h * h, h * 1.6, (1.0, 0.97, 0.94))
    add_area("FillLight", (-h * 1.7, -dist * 0.95, cz + h * 0.4), target, 55.0 * h * h, h * 2.2, (0.88, 0.93, 1.0))
    add_area("RimLight", (-h * 0.5, dist * 1.15, cz + h * 1.3), target, 95.0 * h * h, h * 1.4, (1.0, 0.96, 0.92))

    cam_d = bpy.data.cameras.new("StudioCam")
    cam_d.lens = 55.0
    cam_o = bpy.data.objects.new("StudioCam", cam_d)
    az = math.radians(view_azimuth_deg)
    cam_pos = Vector((math.sin(az) * dist, -math.cos(az) * dist, cz + h * 0.06))
    cam_o.location = cam_pos
    cam_o.rotation_euler = (Vector(target) - cam_pos).to_track_quat("-Z", "Y").to_euler()
    coll.objects.link(cam_o)
    sc = bpy.context.scene
    sc.camera = cam_o

    sc.render.engine = "CYCLES"
    sc.cycles.samples = 36
    sc.cycles.use_denoising = True
    sc.render.resolution_x = 1200
    sc.render.resolution_y = 1200
    sc.render.image_settings.file_format = "PNG"
    sc.view_settings.view_transform = "AgX"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        any_gpu = False
        for d in prefs.devices:
            if d.type == "METAL":
                d.use = True
                any_gpu = True
        sc.cycles.device = "GPU" if any_gpu else "CPU"
    except Exception:
        sc.cycles.device = "CPU"

    os.makedirs(os.path.dirname(render_out), exist_ok=True)
    sc.render.filepath = render_out
    bpy.ops.render.render(write_still=True)
    return render_out


def render_face_closeup(obj, face_render_out: str) -> str:
    """Render a tight 75mm portrait check of the character's head/face with existing or studio 3-point lights."""
    coll = bpy.context.scene.collection
    zs = [v.co.z for v in obj.data.vertices]
    min_z, max_z = min(zs), max(zs)
    h = max(0.2, max_z - min_z)
    cz = 0.5 * (min_z + max_z)

    if "KeyLight" not in bpy.data.objects:
        dist = max(2.0, h * 1.95)
        world = bpy.context.scene.world or bpy.data.worlds.new("StudioCheckWorld")
        bpy.context.scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (0.72, 0.74, 0.78, 1.0)
            bg.inputs["Strength"].default_value = 0.45

        def add_area(name, loc, look_pt, energy, size, color):
            ld = bpy.data.lights.new(name, type="AREA")
            ld.energy = energy
            ld.size = size
            ld.color = color
            lo = bpy.data.objects.new(name, ld)
            lo.location = Vector(loc)
            lo.rotation_euler = (Vector(look_pt) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
            coll.objects.link(lo)

        light_target = (0.0, 0.0, cz)
        add_area("KeyLight", (h * 1.6, -dist * 1.15, cz + h * 1.1), light_target, 120.0 * h * h, h * 1.6, (1.0, 0.97, 0.94))
        add_area("FillLight", (-h * 1.7, -dist * 0.95, cz + h * 0.4), light_target, 55.0 * h * h, h * 2.2, (0.88, 0.93, 1.0))
        add_area("RimLight", (-h * 0.5, dist * 1.15, cz + h * 1.3), light_target, 95.0 * h * h, h * 1.4, (1.0, 0.96, 0.92))

    _remove_studio_objects("FaceCloseCam")
    cam_d = bpy.data.cameras.new("FaceCloseCam")
    cam_d.lens = 75.0
    cam_o = bpy.data.objects.new("FaceCloseCam", cam_d)
    cam_pos = Vector((0.04 * h, -0.46 * h, min_z + 0.875 * h))
    face_target = Vector((0.0, 0.0, min_z + 0.865 * h))
    cam_o.location = cam_pos
    cam_o.rotation_euler = (face_target - cam_pos).to_track_quat("-Z", "Y").to_euler()
    coll.objects.link(cam_o)

    sc = bpy.context.scene
    sc.camera = cam_o
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 36
    sc.cycles.use_denoising = True
    sc.render.resolution_x = 900
    sc.render.resolution_y = 900
    sc.render.image_settings.file_format = "PNG"
    sc.view_settings.view_transform = "AgX"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        any_gpu = False
        for d in prefs.devices:
            if d.type == "METAL":
                d.use = True
                any_gpu = True
        sc.cycles.device = "GPU" if any_gpu else "CPU"
    except Exception:
        sc.cycles.device = "CPU"

    os.makedirs(os.path.dirname(face_render_out), exist_ok=True)
    sc.render.filepath = face_render_out
    bpy.ops.render.render(write_still=True)
    return face_render_out


def render_outfit_closeup(obj, outfit_render_out: str) -> str:
    """Render a tight 60mm Cycles studio shot of the character's clothing detail."""
    coll = bpy.context.scene.collection
    zs = [v.co.z for v in obj.data.vertices]
    min_z, max_z = min(zs), max(zs)
    h = max(0.2, max_z - min_z)
    cz = 0.5 * (min_z + max_z)

    if "KeyLight" not in bpy.data.objects:
        dist = max(2.0, h * 1.95)
        world = bpy.context.scene.world or bpy.data.worlds.new("StudioCheckWorld")
        bpy.context.scene.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (0.72, 0.74, 0.78, 1.0)
            bg.inputs["Strength"].default_value = 0.45

        def add_area(name, loc, look_pt, energy, size, color):
            ld = bpy.data.lights.new(name, type="AREA")
            ld.energy, ld.size, ld.color = energy, size, color
            lo = bpy.data.objects.new(name, ld)
            lo.location = Vector(loc)
            lo.rotation_euler = (Vector(look_pt) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
            coll.objects.link(lo)

        light_target = (0.0, 0.0, cz)
        add_area("KeyLight", (h * 1.6, -dist * 1.15, cz + h * 1.1), light_target, 120.0 * h * h, h * 1.6, (1.0, 0.97, 0.94))
        add_area("FillLight", (-h * 1.7, -dist * 0.95, cz + h * 0.4), light_target, 55.0 * h * h, h * 2.2, (0.88, 0.93, 1.0))
        add_area("RimLight", (-h * 0.5, dist * 1.15, cz + h * 1.3), light_target, 95.0 * h * h, h * 1.4, (1.0, 0.96, 0.92))

    _remove_studio_objects("OutfitCloseCam")
    cam_d = bpy.data.cameras.new("OutfitCloseCam")
    cam_d.lens = 60.0
    cam_o = bpy.data.objects.new("OutfitCloseCam", cam_d)
    cam_pos = Vector((0.08 * h, -0.78 * h, min_z + 0.56 * h))
    outfit_target = Vector((0.0, 0.0, min_z + 0.55 * h))
    cam_o.location = cam_pos
    cam_o.rotation_euler = (outfit_target - cam_pos).to_track_quat("-Z", "Y").to_euler()
    coll.objects.link(cam_o)

    sc = bpy.context.scene
    sc.camera = cam_o
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 40
    sc.cycles.use_denoising = True
    sc.render.resolution_x = 1000
    sc.render.resolution_y = 1000
    sc.render.image_settings.file_format = "PNG"
    sc.view_settings.view_transform = "AgX"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        for d in prefs.devices:
            if d.type == "METAL":
                d.use = True
        sc.cycles.device = "GPU"
    except Exception:
        sc.cycles.device = "CPU"

    os.makedirs(os.path.dirname(outfit_render_out), exist_ok=True)
    sc.render.filepath = outfit_render_out
    bpy.ops.render.render(write_still=True)
    return outfit_render_out


def refine_trellis_asset(
    glb_path: str,
    asset_name: str,
    target_height: float = 1.70,
    target_tris: int = 18000,
    remesh_mode: str = "DECIMATE",
    roughness_floor: float = 0.46,
    render_out: str | None = None,
    export_fbx: str | None = None,
    allow_unsaved: bool = False,
) -> dict:
    """Full Phase 4 refinement entrypoint safe to run inside Blender MCP."""
    clear_scene_keep_mcp(allow_unsaved=allow_unsaved)
    raw_obj = import_and_join_glb(glb_path, asset_name)
    norm_info = normalize_to_origin_and_height(raw_obj, target_height=target_height)

    raw_tris = sum(max(1, len(p.vertices) - 2) for p in raw_obj.data.polygons)
    raw_verts = len(raw_obj.data.vertices)

    # Backup high-poly mesh
    high_obj = raw_obj.copy()
    high_obj.data = raw_obj.data.copy()
    high_obj.name = f"{asset_name}_HighPoly"
    bpy.context.scene.collection.objects.link(high_obj)
    high_obj.hide_set(True)
    high_obj.hide_render = True

    work_obj = raw_obj
    work_obj.name = f"{asset_name}_GameReady"
    weld_stats = weld_and_remove_floaters(work_obj, merge_dist=0.0008, min_ratio=0.003)
    pruned = weld_stats["pruned_floaters"]

    cur_tris = sum(max(1, len(p.vertices) - 2) for p in work_obj.data.polygons)
    if remesh_mode.upper() == "VOXEL_BAKE":
        # Watertight remesh + Cycles Metal GPU Diffuse Color bake from high_obj -> work_obj.
        # Ideal for thin layered cloth/foliage with high non-manifold edge counts.
        bpy.ops.object.select_all(action="DESELECT")
        work_obj.select_set(True)
        bpy.context.view_layer.objects.active = work_obj
        sol = work_obj.modifiers.new("CloseShell", "SOLIDIFY")
        sol.thickness = max(0.008, target_height * 0.007)
        sol.offset = -1.0
        bpy.ops.object.modifier_apply(modifier=sol.name)

        rem = work_obj.modifiers.new("VoxelRemesh", "REMESH")
        rem.mode = "VOXEL"
        rem.voxel_size = max(0.005, target_height / 260.0)
        rem.use_smooth_shade = True
        bpy.ops.object.modifier_apply(modifier=rem.name)

        sm = work_obj.modifiers.new("SmoothPass", "SMOOTH")
        sm.factor = 0.45
        sm.iterations = 2
        bpy.ops.object.modifier_apply(modifier=sm.name)

        cur_tris = sum(max(1, len(p.vertices) - 2) for p in work_obj.data.polygons)
        if cur_tris > target_tris:
            dec = work_obj.modifiers.new("ManifoldDecimate", "DECIMATE")
            dec.decimate_type = "COLLAPSE"
            dec.ratio = max(0.05, min(1.0, float(target_tris) / float(cur_tris)))
            dec.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier=dec.name)

        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=1.15, island_margin=0.015)
        bpy.ops.object.mode_set(mode="OBJECT")

        work_obj.data.materials.clear()
        mat = bpy.data.materials.new(f"{asset_name}_BakedMat")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out_n = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])
        bsdf.inputs["Roughness"].default_value = max(roughness_floor, 0.58)
        bsdf.inputs["Metallic"].default_value = 0.04
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.35

        baked_path = os.path.splitext(glb_path)[0] + "_baked_basecolor.png"
        img = bpy.data.images.new(f"{asset_name}_BaseColor", width=1024, height=1024, alpha=False)
        img.filepath_raw = baked_path
        img.file_format = "PNG"
        tex_node = nt.nodes.new("ShaderNodeTexImage")
        tex_node.image = img
        nt.nodes.active = tex_node
        work_obj.data.materials.append(mat)

        high_obj.hide_set(False)
        high_obj.hide_render = False
        sc = bpy.context.scene
        sc.render.engine = "CYCLES"
        sc.cycles.samples = 8
        sc.cycles.use_denoising = False
        sc.render.bake.use_selected_to_active = True
        sc.render.bake.cage_extrusion = 0.04
        sc.render.bake.max_ray_distance = 0.07
        sc.render.bake.margin = 16
        sc.render.bake.use_pass_direct = False
        sc.render.bake.use_pass_indirect = False
        sc.render.bake.use_pass_color = True
        bpy.ops.object.select_all(action="DESELECT")
        high_obj.select_set(True)
        work_obj.select_set(True)
        bpy.context.view_layer.objects.active = work_obj
        bpy.ops.object.bake(type="DIFFUSE")
        img.save()
        nt.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        high_obj.hide_set(True)
        high_obj.hide_render = True
    elif remesh_mode.upper() == "VOXEL":
        mod = work_obj.modifiers.new("VoxelRemesh", "REMESH")
        mod.mode = "VOXEL"
        mod.voxel_size = max(0.008, target_height / 140.0)
        mod.use_smooth_shade = True
    elif remesh_mode.upper() == "QUAD":
        bpy.context.view_layer.objects.active = work_obj
        bpy.ops.object.quadriflow_remesh(target_faces=max(1000, target_tris // 2))
    else:
        if cur_tris > target_tris:
            dec = work_obj.modifiers.new("PreserveUVDecimate", "DECIMATE")
            dec.decimate_type = "COLLAPSE"
            dec.ratio = max(0.02, min(1.0, float(target_tris) / float(cur_tris)))
            dec.use_collapse_triangulate = True
            bpy.context.view_layer.objects.active = work_obj
            bpy.ops.object.modifier_apply(modifier=dec.name)

    final_tris = sum(max(1, len(p.vertices) - 2) for p in work_obj.data.polygons)
    tuned_mats = tune_natural_pbr_materials(work_obj, roughness_floor=roughness_floor)

    witness_path = None
    if render_out:
        witness_path = setup_3pt_studio_and_render(work_obj, render_out)

    if export_fbx:
        os.makedirs(os.path.dirname(export_fbx), exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        work_obj.select_set(True)
        bpy.context.view_layer.objects.active = work_obj
        bpy.ops.export_scene.fbx(
            filepath=export_fbx,
            use_selection=True,
            axis_forward="-Z",
            axis_up="Y",
            global_scale=1.0,
            apply_scale_options="FBX_SCALE_ALL",
            add_leaf_bones=False,
            bake_anim=False,
            path_mode="COPY",
            embed_textures=True,
        )

    return {
        "asset": asset_name,
        "raw_verts": raw_verts,
        "raw_tris": raw_tris,
        "pruned_floaters": pruned,
        "final_tris": final_tris,
        "norm": norm_info,
        "tuned_materials": tuned_mats,
        "witness_render": witness_path,
        "exported_fbx": export_fbx,
    }
