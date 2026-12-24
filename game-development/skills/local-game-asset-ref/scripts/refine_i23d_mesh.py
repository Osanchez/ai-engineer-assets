#!/usr/bin/env python3
"""
Feature-Preserving Image-to-3D Mesh Post-Processor (Stage 3.5)

Replaces naive voxel remeshing and uniform decimation with:
  1. Manifold-only per-corner topological UV seam welding (0 non-manifold edges,
     leaves pinched double-sheet cloth edges intact so QEM never deadlocks).
  2. Feature-protected Normal-Projected Taubin (lambda | mu) surface fairing
     with zero tangential UV drift (smooths O-Voxel lumpiness on skin/coats
     while keeping eyelids, lips, cloth folds, and painted textures pin-sharp).
  3. Multi-tier Semantic Face-ROI 5D Wedge-Texture QEM (VCGLib / PyMeshLab),
     preserving 6,000-9,000 triangles on the character/creature Head & Face
     while reducing body/clothing cleanly to Roblox budgets with 100% original
     2048x2048 UVs intact.
  4. Gentle post-QEM normal-projected micro-relaxation before Blender final
     WeightedNormal + PBR touchups.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import shutil
import sys
import tempfile
import time
from collections import defaultdict

import numpy as np
import pymeshlab
import scipy.sparse as sp
from scipy.spatial import cKDTree
import trimesh


def manifold_uv_seam_weld(
    vertices: np.ndarray,
    faces: np.ndarray,
    pos_eps: float = 5e-5,
    min_component_faces: int = 4,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """Weld coincident UV-seam vertices via cKDTree epsilon clustering only along 2-manifold sheets."""
    t0 = time.time()
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int32)
    f_num = len(f)

    # Spatial epsilon clustering via cKDTree (eliminates grid-bucket straddling slits!)
    n_raw = len(v)
    pos_parent = list(range(n_raw))

    def pfind(x: int) -> int:
        while pos_parent[x] != x:
            pos_parent[x] = pos_parent[pos_parent[x]]
            x = pos_parent[x]
        return x

    tree = cKDTree(v)
    for i, j in tree.query_pairs(r=pos_eps):
        ri, rj = pfind(i), pfind(j)
        if ri != rj:
            pos_parent[rj] = ri

    pos_roots = np.array([pfind(i) for i in range(n_raw)], dtype=np.int32)
    _, pos_id = np.unique(pos_roots, return_inverse=True)
    n_pos = int(pos_id.max()) + 1 if n_raw else 0
    pos_v = np.zeros((n_pos, 3), dtype=np.float64)
    pos_cnt = np.bincount(pos_id, minlength=n_pos)
    np.add.at(pos_v, pos_id, v)
    pos_v /= np.maximum(pos_cnt, 1)[:, None]

    # Face normals for clean normal-aligned sheet separation on valence-4 thin cloth rims
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)

    f_pos = pos_id[f]
    parent = list(range(3 * f_num))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    pos_edge_corners: dict[tuple[int, int], list[tuple[int, int, int]]] = defaultdict(list)
    for fi in range(f_num):
        p0, p1, p2 = int(f_pos[fi, 0]), int(f_pos[fi, 1]), int(f_pos[fi, 2])
        c0, c1, c2 = 3 * fi, 3 * fi + 1, 3 * fi + 2
        for pa, ca, pb, cb in ((p0, c0, p1, c1), (p1, c1, p2, c2), (p2, c2, p0, c0)):
            if pa == pb:
                continue
            if pa < pb:
                pos_edge_corners[(pa, pb)].append((fi, ca, cb))
            else:
                pos_edge_corners[(pb, pa)].append((fi, cb, ca))

    welded_seam_edges = 0
    pinched_edges_split = 0
    for lst in pos_edge_corners.values():
        if len(lst) == 2:
            (_, ca1, cb1), (_, ca2, cb2) = lst
            union(ca1, ca2)
            union(cb1, cb2)
            welded_seam_edges += 1
        elif len(lst) == 4:
            # Test the 3 partitions of 4 faces into 2 normal-aligned manifold sheets
            pairings = (((0, 1), (2, 3)), ((0, 2), (1, 3)), ((0, 3), (1, 2)))
            best = None
            best_score = -10.0
            for (i0, i1), (i2, i3) in pairings:
                d_a = float(np.dot(fn[lst[i0][0]], fn[lst[i1][0]]))
                d_b = float(np.dot(fn[lst[i2][0]], fn[lst[i3][0]]))
                d_cross = float(np.dot(fn[lst[i0][0]], fn[lst[i2][0]]))
                if d_a > 0.55 and d_b > 0.55 and d_cross < 0.0:
                    sc = d_a + d_b - d_cross
                    if sc > best_score:
                        best_score = sc
                        best = ((lst[i0], lst[i1]), (lst[i2], lst[i3]))
            if best is not None:
                ((_, ca1, cb1), (_, ca2, cb2)), ((_, ca3, cb3), (_, ca4, cb4)) = best
                union(ca1, ca2)
                union(cb1, cb2)
                union(ca3, ca4)
                union(cb3, cb4)
                pinched_edges_split += 1

    roots = np.array([find(i) for i in range(3 * f_num)], dtype=np.int32)
    uniq_roots, inv = np.unique(roots, return_inverse=True)
    f_clean = inv.reshape(f_num, 3).astype(np.int32)
    v_clean = pos_v[f_pos.reshape(-1)[uniq_roots]]

    valid_f = (
        (f_clean[:, 0] != f_clean[:, 1])
        & (f_clean[:, 1] != f_clean[:, 2])
        & (f_clean[:, 0] != f_clean[:, 2])
    )
    f_clean = f_clean[valid_f]
    raw_face_kept = f[valid_f]

    # Guard: split any edge that somehow reached valence > 2 by checking welded edge counts;
    # if any non-manifold edge occurred from transitive pinching across 4-sheets, rebuild safely on len==2 only.
    check_e = np.sort(np.vstack([f_clean[:, [0, 1]], f_clean[:, [1, 2]], f_clean[:, [2, 0]]]), axis=1)
    check_k = check_e[:, 0].astype(np.int64) * 10_000_000 + check_e[:, 1].astype(np.int64)
    _, check_c = np.unique(check_k, return_counts=True)
    if (check_c > 2).any():
        parent = list(range(3 * f_num))
        for lst in pos_edge_corners.values():
            if len(lst) == 2:
                (_, ca1, cb1), (_, ca2, cb2) = lst
                union(ca1, ca2)
                union(cb1, cb2)
        roots = np.array([find(i) for i in range(3 * f_num)], dtype=np.int32)
        uniq_roots, inv = np.unique(roots, return_inverse=True)
        f_clean = inv.reshape(f_num, 3).astype(np.int32)
        v_clean = pos_v[f_pos.reshape(-1)[uniq_roots]]
        valid_f = (
            (f_clean[:, 0] != f_clean[:, 1])
            & (f_clean[:, 1] != f_clean[:, 2])
            & (f_clean[:, 0] != f_clean[:, 2])
        )
        f_clean = f_clean[valid_f]
        raw_face_kept = f[valid_f]

    # Prune tiny true disconnected floaters using sparse connected components on faces
    pruned_islands = 0
    if len(f_clean) > 0:
        n_v = len(v_clean)
        e_rows = np.concatenate([f_clean[:, 0], f_clean[:, 1], f_clean[:, 2], f_clean[:, 1], f_clean[:, 2], f_clean[:, 0]])
        e_cols = np.concatenate([f_clean[:, 1], f_clean[:, 2], f_clean[:, 0], f_clean[:, 0], f_clean[:, 1], f_clean[:, 2]])
        adj = sp.csr_matrix((np.ones(len(e_rows), dtype=np.int8), (e_rows, e_cols)), shape=(n_v, n_v))
        n_comp, comp_labels = sp.csgraph.connected_components(adj, directed=False)
        if n_comp > 1:
            face_comp = comp_labels[f_clean[:, 0]]
            comp_counts = np.bincount(face_comp, minlength=n_comp)
            thresh = min(int(comp_counts.max()), min_component_faces)
            keep_comp = comp_counts >= thresh
            pruned_islands = int((~keep_comp).sum())
            keep_f = keep_comp[face_comp]
            f_clean = f_clean[keep_f]
            raw_face_kept = raw_face_kept[keep_f]

        # Re-compact vertices after island pruning
        used_v, f_remap = np.unique(f_clean.reshape(-1), return_inverse=True)
        v_clean = v_clean[used_v]
        f_clean = f_remap.reshape(-1, 3).astype(np.int32)

    # Measure final topological edge valence
    edges = np.sort(np.vstack([f_clean[:, [0, 1]], f_clean[:, [1, 2]], f_clean[:, [2, 0]]]), axis=1)
    ekeys = edges[:, 0].astype(np.int64) * 10_000_000 + edges[:, 1].astype(np.int64)
    _, ecnt = np.unique(ekeys, return_counts=True)

    stats = {
        "weld_sec": round(time.time() - t0, 3),
        "raw_verts": int(len(v)),
        "clean_verts": int(len(v_clean)),
        "clean_faces": int(len(f_clean)),
        "welded_seam_edges": int(welded_seam_edges),
        "pruned_floaters": int(pruned_islands),
        "boundary_edges": int((ecnt == 1).sum()),
        "manifold_edges": int((ecnt == 2).sum()),
        "nonmanifold_edges": int((ecnt > 2).sum()),
    }
    return v_clean, f_clean, raw_face_kept, stats


def _compute_humanoid_outfit_vertex_mask(v: np.ndarray) -> np.ndarray:
    """Return boolean mask of vertices belonging to torso clothing, sleeves, hair under the arms, or a skirt (locked from Taubin blur)."""
    vmin, vmax = v.min(axis=0), v.max(axis=0)
    h = float(vmax[1] - vmin[1])
    legs_ymax = float(vmin[1] + 0.36 * h)
    head_y = float(vmin[1] + 0.77 * h)
    y62 = float(vmin[1] + 0.62 * h)
    y635 = float(vmin[1] + 0.635 * h)
    cx = float(0.5 * (vmin[0] + vmax[0]))
    arm_x = 0.128 * h + 0.36 * (y62 - v[:, 1])
    in_bare_arm = (v[:, 1] >= legs_ymax) & (v[:, 1] < y635) & (np.abs(v[:, 0] - cx) >= arm_x)
    return (v[:, 1] >= legs_ymax) & (v[:, 1] < head_y) & (~in_bare_arm)


def normal_projected_taubin_fairing(
    vertices: np.ndarray,
    faces: np.ndarray,
    iterations: int = 6,
    lam: float = 0.46,
    mu: float = -0.485,
    crease_strength: float = 7.5,
    vertex_scale: np.ndarray | None = None,
) -> np.ndarray:
    """Apply feature-protected Normal-Projected Taubin smoothing (0 tangential UV drift)."""
    if iterations <= 0 or len(faces) == 0:
        return vertices.copy()

    v = vertices.astype(np.float64, copy=True)
    f = faces.astype(np.int32, copy=False)
    n_v = len(v)

    # Face normals & boundary edges / dihedral crease protection (static topology weights)
    t0, t1, t2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    fn_raw = np.cross(t1 - t0, t2 - t0)
    fn_norm = np.linalg.norm(fn_raw, axis=1, keepdims=True)
    fn = fn_raw / np.maximum(fn_norm, 1e-12)

    # Undirected edge -> boundary + max dihedral angle score
    e_pairs = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e_sorted = np.sort(e_pairs, axis=1)
    e_faces = np.concatenate([np.arange(len(f)), np.arange(len(f)), np.arange(len(f))])
    ekeys = e_sorted[:, 0].astype(np.int64) * 10_000_000 + e_sorted[:, 1].astype(np.int64)
    order = np.argsort(ekeys)
    ek_s = ekeys[order]
    ef_s = e_faces[order]
    es_s = e_sorted[order]

    # Identify boundary vertices (valence == 1) and sharp dihedral crease vertices
    is_boundary = np.zeros(n_v, dtype=bool)
    max_sharp = np.zeros(n_v, dtype=np.float64)

    _, idx_start, counts = np.unique(ek_s, return_index=True, return_counts=True)
    b1_starts = idx_start[counts == 1]
    if len(b1_starts) > 0:
        b_verts = es_s[b1_starts].reshape(-1)
        is_boundary[b_verts] = True

    m2_starts = idx_start[counts == 2]
    if len(m2_starts) > 0:
        f_a = ef_s[m2_starts]
        f_b = ef_s[m2_starts + 1]
        dots = np.sum(fn[f_a] * fn[f_b], axis=1)
        sharp = np.clip(1.0 - dots, 0.0, 2.0)
        v_a = es_s[m2_starts, 0]
        v_b = es_s[m2_starts, 1]
        np.maximum.at(max_sharp, v_a, sharp)
        np.maximum.at(max_sharp, v_b, sharp)

    # Smooth protection weight: boundaries locked to 0, sharp eyelids/lips/folds damped, smooth skin ~1.0
    crease_w = np.exp(-crease_strength * np.maximum(0.0, max_sharp - 0.12))
    crease_w[is_boundary] = 0.0
    if vertex_scale is not None:
        crease_w = crease_w * np.asarray(vertex_scale, dtype=np.float64)

    # Build sparse unweighted 1-ring neighbor averaging operator W
    rows = np.concatenate([f[:, 0], f[:, 1], f[:, 2], f[:, 1], f[:, 2], f[:, 0]])
    cols = np.concatenate([f[:, 1], f[:, 2], f[:, 0], f[:, 0], f[:, 1], f[:, 2]])
    adj = sp.csr_matrix((np.ones(len(rows), dtype=np.float64), (rows, cols)), shape=(n_v, n_v))
    adj.sum_duplicates()
    adj.data[:] = 1.0
    deg = np.asarray(adj.sum(axis=1)).ravel()
    inv_deg = np.divide(1.0, deg, out=np.zeros_like(deg), where=deg > 0)
    w_mat = sp.diags(inv_deg) @ adj

    def smooth_normals(pts: np.ndarray) -> np.ndarray:
        c = np.cross(pts[f[:, 1]] - pts[f[:, 0]], pts[f[:, 2]] - pts[f[:, 0]])
        vn = np.zeros_like(pts)
        np.add.at(vn, f[:, 0], c)
        np.add.at(vn, f[:, 1], c)
        np.add.at(vn, f[:, 2], c)
        vlen = np.linalg.norm(vn, axis=1, keepdims=True)
        return vn / np.maximum(vlen, 1e-12)

    for _ in range(iterations):
        for step in (lam, mu):
            vn = smooth_normals(v)
            disp = step * ((w_mat @ v) - v)
            # Project displacement strictly along vertex normal so UV coordinates do not drift!
            proj_len = np.sum(disp * vn, axis=1, keepdims=True)
            v = v + (crease_w[:, None] * proj_len) * vn

    return v


def cull_hidden_outfit_interiors(
    vertices: np.ndarray,
    faces: np.ndarray,
    raw_face_kept: np.ndarray,
    min_island_faces: int = 40,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """Use outward front-hemisphere sky-visibility (AO) ray culling + normal-gated dilation to strip trapped interior cavity walls."""
    import igl

    t0 = time.time()
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int32)
    rk = np.asarray(raw_face_kept, dtype=np.int32)

    vmin, vmax = v.min(axis=0), v.max(axis=0)
    span = vmax - vmin
    h = float(span[1])
    legs_ymax = float(vmin[1] + 0.36 * h)
    head_y = float(vmin[1] + 0.77 * h)
    cx_body = float(0.5 * (vmin[0] + vmax[0]))

    fv = v[f]
    cent = fv.mean(axis=1)
    mid_mask = (cent[:, 1] >= legs_ymax) & (cent[:, 1] < head_y)
    outfit_before = int(mid_mask.sum())
    if outfit_before == 0:
        return v, f, rk, {"cull_sec": 0.0, "outfit_before": 0, "outfit_after": 0}

    tree = igl.AABB()
    tree.init(v, f)
    fn = np.cross(fv[:, 1] - fv[:, 0], fv[:, 2] - fv[:, 0])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)

    m_idx = np.where(mid_mask)[0]
    mc = cent[m_idx] + fn[m_idx] * (1.5e-4 * h)
    mn = fn[m_idx]
    is_outer_upper = (cent[m_idx, 1] >= vmin[1] + 0.60 * h) & (np.abs(cent[m_idx, 0] - cx_body) >= 0.08 * h)

    # Build 133 sky-visibility directions (128 Fibonacci sphere + 5 upper/horizontal cardinals)
    golden = np.pi * (3.0 - np.sqrt(5.0))
    all_dirs = []
    for i in range(128):
        yy = 1.0 - (i / 127.0) * 2.0
        rr = np.sqrt(max(0.0, 1.0 - yy * yy))
        th = golden * i
        all_dirs.append([np.cos(th) * rr, yy, np.sin(th) * rr])
    for cd in ([0.0, 0.0, 1.0], [0.0, 0.0, -1.0], [1.0, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]):
        all_dirs.append(cd)
    all_dirs_arr = np.asarray(all_dirs, dtype=np.float64)

    unocc = np.zeros(len(m_idx), dtype=np.int32)
    for d in all_dirs_arr:
        allow = np.ones(len(m_idx), dtype=bool) if d[1] >= -0.18 else is_outer_upper
        pos = allow & ((mn @ d) > 0.06)
        if not pos.any():
            continue
        fids, _, _ = tree.intersect_ray_first(
            v, f, mc[pos], np.broadcast_to(d, (int(pos.sum()), 3)).copy()
        )
        unocc[pos] += (fids < 0)

    vis = ~mid_mask
    vis[m_idx[unocc >= 2]] = True

    # Normal-gated 2-ring dilation across manifold edges (keep creases & folds intact, never bridge 180-deg rims)
    e_pairs = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e_s = np.sort(e_pairs, axis=1)
    ef = np.concatenate([np.arange(len(f)), np.arange(len(f)), np.arange(len(f))])
    ek = e_s[:, 0].astype(np.int64) * 10_000_000 + e_s[:, 1].astype(np.int64)
    ord_i = np.argsort(ek)
    ek_s, ef_s = ek[ord_i], ef[ord_i]
    _, idx_st, cnts = np.unique(ek_s, return_index=True, return_counts=True)
    m2 = idx_st[cnts == 2]
    if len(m2) > 0:
        fa, fb = ef_s[m2], ef_s[m2 + 1]
        same_side = np.sum(fn[fa] * fn[fb], axis=1) > 0.45
        fa, fb = fa[same_side], fb[same_side]
        for _ in range(2):
            add_b = vis[fa] & (~vis[fb]) & mid_mask[fb]
            add_a = vis[fb] & (~vis[fa]) & mid_mask[fa]
            if not (add_a.any() or add_b.any()):
                break
            vis[fb[add_b]] = True
            vis[fa[add_a]] = True

    fc2 = f[vis]
    rk2 = rk[vis]

    # Prune small disconnected interior remnants created by culling
    if len(fc2) > 0:
        n_v = len(v)
        e_r = np.concatenate([fc2[:, 0], fc2[:, 1], fc2[:, 2], fc2[:, 1], fc2[:, 2], fc2[:, 0]])
        e_c = np.concatenate([fc2[:, 1], fc2[:, 2], fc2[:, 0], fc2[:, 0], fc2[:, 1], fc2[:, 2]])
        adj = sp.csr_matrix((np.ones(len(e_r), dtype=np.int8), (e_r, e_c)), shape=(n_v, n_v))
        n_comp, comp_labels = sp.csgraph.connected_components(adj, directed=False)
        if n_comp > 1:
            face_comp = comp_labels[fc2[:, 0]]
            comp_cnt = np.bincount(face_comp, minlength=n_comp)
            thresh = min(int(comp_cnt.max()), min_island_faces)
            big_f = comp_cnt[face_comp] >= thresh
            fc2 = fc2[big_f]
            rk2 = rk2[big_f]

        used_v, remap = np.unique(fc2.reshape(-1), return_inverse=True)
        vf2 = v[used_v]
        fc2 = remap.reshape(-1, 3).astype(np.int32)
    else:
        vf2 = v

    cent2 = vf2[fc2].mean(axis=1)
    outfit_after = int(((cent2[:, 1] >= legs_ymax) & (cent2[:, 1] < head_y)).sum())
    stats = {
        "cull_sec": round(time.time() - t0, 3),
        "outfit_before": outfit_before,
        "outfit_after": outfit_after,
        "faces_after_cull": int(len(fc2)),
    }
    return vf2, fc2, rk2, stats


def _write_obj_with_wedges(
    obj_path: str,
    mtl_path: str,
    tex_name_in_mtl: str,
    vertices: np.ndarray,
    faces: np.ndarray,
    uv: np.ndarray,
    raw_face_uv_idx: np.ndarray,
) -> None:
    """Write fast buffered Wavefront OBJ with per-corner wedge vt indices."""
    with open(mtl_path, "w") as mf:
        mf.write(f"newmtl mat0\nKd 1.000 1.000 1.000\nmap_Kd {tex_name_in_mtl}\n")

    lines = [f"mtllib {os.path.basename(mtl_path)}\nusemtl mat0\n"]
    # Format vertex coordinates vectorized-fast via numpy savetxt / list comprehension
    lines.extend(f"v {x:.7f} {y:.7f} {z:.7f}\n" for x, y, z in vertices)
    lines.extend(f"vt {u:.7f} {w:.7f}\n" for u, w in uv)
    f1 = faces + 1
    t1 = raw_face_uv_idx + 1
    lines.extend(
        f"f {a}/{ta} {b}/{tb} {c}/{tc}\n"
        for (a, b, c), (ta, tb, tc) in zip(f1, t1)
    )
    with open(obj_path, "w") as of:
        of.writelines(lines)


def _existing_outputs(output_obj: str, basecolor_png: str) -> list[str]:
    """Output files that a run would replace. A texture copy with the same content does not count."""
    out_dir = os.path.dirname(os.path.abspath(output_obj))
    png_copy = os.path.join(out_dir, os.path.basename(basecolor_png))
    out_mtl = os.path.join(out_dir, f"{os.path.splitext(os.path.basename(output_obj))[0]}.mtl")
    found = [p for p in (output_obj, out_mtl) if os.path.lexists(p)]
    if os.path.lexists(png_copy) and not (os.path.exists(png_copy) and filecmp.cmp(basecolor_png, png_copy, shallow=False)):
        found.append(png_copy)
    return found


def _apply_qem_tex(ms: pymeshlab.MeshSet, **kwargs) -> None:
    ms.apply_filter("meshing_decimation_quadric_edge_collapse_with_texture", **kwargs)


def refine_i23d_asset(
    input_glb: str,
    basecolor_png: str,
    output_obj: str,
    asset_type: str = "humanoid",
    target_faces: int | None = None,
    taubin_iters: int = 6,
    post_taubin_iters: int = 1,
    cull_hidden_outfit: bool | None = None,
    force: bool = False,
) -> dict:
    """Run the complete 4-stage post-processing pipeline on one raw TRELLIS.2 GLB."""
    t_total = time.time()
    if not force:
        existing = _existing_outputs(output_obj, basecolor_png)
        if existing:
            raise FileExistsError(f"already exists: {', '.join(existing)}")
    if target_faces is None:
        target_faces = 28500 if asset_type == "quadruped" else 29000 if asset_type == "humanoid" else 19200
    if cull_hidden_outfit is None:
        cull_hidden_outfit = (asset_type == "humanoid")

    scene = trimesh.load(input_glb, force="scene")
    geoms = list(scene.geometry.values())
    if not geoms:
        raise RuntimeError(f"No geometry in {input_glb}")
    g = geoms[0] if len(geoms) == 1 else trimesh.util.concatenate(geoms)

    v_raw = np.asarray(g.vertices, dtype=np.float64)
    f_raw = np.asarray(g.faces, dtype=np.int32)
    uv_raw = np.asarray(g.visual.uv, dtype=np.float64)

    # Stage 1: Manifold-only topological UV seam welding + floater pruning
    v_clean, f_clean, raw_kept, weld_stats = manifold_uv_seam_weld(v_raw, f_raw)

    # Strip hidden interior back-facing outfit cavity triangles BEFORE fairing so they never pull outer cloth inward
    cull_stats = None
    if cull_hidden_outfit and asset_type == "humanoid":
        v_clean, f_clean, raw_kept, cull_stats = cull_hidden_outfit_interiors(
            v_clean, f_clean, raw_kept, min_island_faces=40
        )

    # Stage 2: Feature-protected normal-projected Taubin fairing (skin-only for humanoids so clothing relief stays crisp)
    t_fair = time.time()
    skin_w = (~_compute_humanoid_outfit_vertex_mask(v_clean)).astype(np.float64) if asset_type == "humanoid" else None
    v_faired = normal_projected_taubin_fairing(
        v_clean, f_clean, iterations=taubin_iters, lam=0.46, mu=-0.485, crease_strength=7.5, vertex_scale=skin_w
    )
    fair_sec = round(time.time() - t_fair, 3)

    # Stage 3: Multi-tier Semantic ROI 5D Wedge-Texture QEM
    t_qem = time.time()
    roi_stats = {}
    with tempfile.TemporaryDirectory() as tmpd:
        tex_local = os.path.basename(basecolor_png)
        shutil.copy2(basecolor_png, os.path.join(tmpd, tex_local))
        in_obj = os.path.join(tmpd, "stage2.obj")
        in_mtl = os.path.join(tmpd, "stage2.mtl")
        _write_obj_with_wedges(in_obj, in_mtl, tex_local, v_faired, f_clean, uv_raw, raw_kept)

        ms = pymeshlab.MeshSet()
        ms.load_new_mesh(in_obj)
        m0 = ms.current_mesh()
        vm = m0.vertex_matrix()
        vmin = vm.min(axis=0)
        vmax = vm.max(axis=0)
        span = vmax - vmin

        if asset_type == "humanoid":
            # Raw glTF space: +Y is Up, +Z is Front
            h = span[1]
            head_y = float(vmin[1] + 0.77 * h)
            face_ymin = float(vmin[1] + 0.79 * h)
            face_ymax = float(vmin[1] + 0.945 * h)
            # Compute head X/Z center to anchor front-face oval accurately
            head_verts = vm[vm[:, 1] >= head_y]
            cx = float(0.5 * (head_verts[:, 0].min() + head_verts[:, 0].max())) if len(head_verts) else 0.0
            cz = float(np.median(head_verts[:, 2])) if len(head_verts) else 0.0
            fw = float(0.085 * h)
            fz = float(cz + 0.008 * h)

            cx_body = float(0.5 * (vmin[0] + vmax[0]))
            legs_ymax = float(vmin[1] + 0.36 * h)
            y62 = float(vmin[1] + 0.62 * h)
            y635 = float(vmin[1] + 0.635 * h)
            head_raw = int(np.any(vm[m0.face_matrix(), 1] >= head_y, axis=1).sum())

            def arm_x_expr(vi: int) -> str:
                return f"({0.128 * h:.6f} + 0.36 * ({y62:.6f} - y{vi}))"

            def in_arm_v(vi: int) -> str:
                ax = arm_x_expr(vi)
                return f"(y{vi} >= {legs_ymax:.6f} && y{vi} < {y635:.6f} && (x{vi} - ({cx_body:.6f}) >= {ax} || ({cx_body:.6f}) - x{vi} >= {ax}))"

            def not_arm_v(vi: int) -> str:
                ax = arm_x_expr(vi)
                return f"(y{vi} < {legs_ymax:.6f} || y{vi} >= {y635:.6f} || (x{vi} - ({cx_body:.6f}) < {ax} && ({cx_body:.6f}) - x{vi} < {ax}))"

            def in_outfit_v(vi: int) -> str:
                return f"(y{vi} >= {legs_ymax:.6f} && y{vi} < {head_y:.6f} && {not_arm_v(vi)})"

            outfit_cond = f"{in_outfit_v(0)} && {in_outfit_v(1)} && {in_outfit_v(2)}"
            arms_cond = f"{in_arm_v(0)} && {in_arm_v(1)} && {in_arm_v(2)}"
            legs_cond = f"y0 < {legs_ymax:.6f} && y1 < {legs_ymax:.6f} && y2 < {legs_ymax:.6f}"

            if target_faces >= 24000:
                # 2-part Body + Outfit FBX budget (~29,000 total = ~15,600 pure-exterior Outfit + ~13,400 Body)
                outfit_tgt, outfit_thr, outfit_tcoordw, outfit_bw = 15600, 0.55, 2.2, 0.85
                arms_tgt, legs_tgt, scalp_tgt, face_tgt = 2200, 3100, 3600, 4100
                trim_thr, trim_tcoordw, trim_bw = 0.50, 1.8, 0.85
            elif cull_hidden_outfit:
                outfit_tgt, outfit_thr, outfit_tcoordw, outfit_bw = 6200, 0.52, 2.0, 0.75
                arms_tgt, legs_tgt, scalp_tgt, face_tgt = 2500, 3000, 3400, 4000
                trim_thr, trim_tcoordw, trim_bw = 0.50, 1.6, 0.75
            else:
                outfit_tgt, outfit_thr, outfit_tcoordw, outfit_bw = 5400, 0.42, 1.3, 0.08
                arms_tgt, legs_tgt, scalp_tgt, face_tgt = 2600, 3200, 3500, 4100
                trim_thr, trim_tcoordw, trim_bw = 0.40, 1.2, 0.08

            # Tier 1a: Outfit ONLY
            ms.apply_filter("compute_selection_by_condition_per_face", condselect=outfit_cond)
            if int(ms.current_mesh().face_selection_array().sum()) > outfit_tgt:
                _apply_qem_tex(
                    ms,
                    targetfacenum=outfit_tgt,
                    qualitythr=outfit_thr,
                    extratcoordw=outfit_tcoordw,
                    preserveboundary=False,
                    boundaryweight=outfit_bw,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            # Tier 1b: Bare Arms & Hands ONLY (smooth tris, boundary-locked!)
            ms.apply_filter("compute_selection_by_condition_per_face", condselect=arms_cond)
            if int(ms.current_mesh().face_selection_array().sum()) > arms_tgt:
                _apply_qem_tex(
                    ms,
                    targetfacenum=arms_tgt,
                    qualitythr=0.48,
                    extratcoordw=1.6,
                    preserveboundary=True,
                    boundaryweight=1.2,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            # Tier 1c: Bare Legs, Knees, Ankles & Shoes ONLY (smooth tris, boundary-locked!)
            ms.apply_filter("compute_selection_by_condition_per_face", condselect=legs_cond)
            if int(ms.current_mesh().face_selection_array().sum()) > legs_tgt:
                _apply_qem_tex(
                    ms,
                    targetfacenum=legs_tgt,
                    qualitythr=0.48,
                    extratcoordw=1.6,
                    preserveboundary=True,
                    boundaryweight=1.2,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            # Tier 2a: Scalp / Back-Hair / Crown inside Head excluding Front Face Oval
            in_head = f"(y0 >= {head_y:.6f} && y1 >= {head_y:.6f} && y2 >= {head_y:.6f})"
            not_front_face = (
                f"(z0 < {fz:.6f} || z1 < {fz:.6f} || z2 < {fz:.6f} || "
                f"x0 < {cx - fw:.6f} || x0 > {cx + fw:.6f} || "
                f"x1 < {cx - fw:.6f} || x1 > {cx + fw:.6f} || "
                f"x2 < {cx - fw:.6f} || x2 > {cx + fw:.6f} || "
                f"y0 < {face_ymin:.6f} || y0 > {face_ymax:.6f})"
            )
            ms.apply_filter("compute_selection_by_condition_per_face", condselect=f"{in_head} && {not_front_face}")
            if int(ms.current_mesh().face_selection_array().sum()) > scalp_tgt:
                _apply_qem_tex(
                    ms,
                    targetfacenum=scalp_tgt,
                    qualitythr=0.45,
                    extratcoordw=1.8,
                    preserveboundary=False,
                    boundaryweight=0.35,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            # Tier 2b: Front Face Oval (Eyes, Nose, Lips, Cheeks, Chin)
            front_face_cond = (
                f"y0 >= {face_ymin:.6f} && y1 >= {face_ymin:.6f} && y2 >= {face_ymin:.6f} && "
                f"y0 <= {face_ymax:.6f} && y1 <= {face_ymax:.6f} && y2 <= {face_ymax:.6f} && "
                f"z0 >= {fz:.6f} && z1 >= {fz:.6f} && z2 >= {fz:.6f} && "
                f"x0 >= {cx - fw:.6f} && x0 <= {cx + fw:.6f} && "
                f"x1 >= {cx - fw:.6f} && x1 <= {cx + fw:.6f} && "
                f"x2 >= {cx - fw:.6f} && x2 <= {cx + fw:.6f}"
            )
            ms.apply_filter("compute_selection_by_condition_per_face", condselect=front_face_cond)
            if int(ms.current_mesh().face_selection_array().sum()) > face_tgt:
                _apply_qem_tex(
                    ms,
                    targetfacenum=face_tgt,
                    qualitythr=0.52,
                    extratcoordw=2.5,
                    preserveboundary=True,
                    boundaryweight=1.5,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            # Tier 3: Trim ONLY Outfit + Seam-Transition Rings (leaving Head, Arms, and Legs untouched!)
            if ms.current_mesh().face_number() > target_faces:
                excess = ms.current_mesh().face_number() - target_faces
                trim_cond = (
                    f"(y0 < {head_y:.6f} || y1 < {head_y:.6f} || y2 < {head_y:.6f}) && "
                    f"(y0 >= {legs_ymax:.6f} || y1 >= {legs_ymax:.6f} || y2 >= {legs_ymax:.6f}) && "
                    f"({not_arm_v(0)} || {not_arm_v(1)} || {not_arm_v(2)})"
                )
                ms.apply_filter("compute_selection_by_condition_per_face", condselect=trim_cond)
                sel_now = int(ms.current_mesh().face_selection_array().sum())
                _apply_qem_tex(
                    ms,
                    targetfacenum=max(2500, sel_now - excess),
                    qualitythr=trim_thr,
                    extratcoordw=trim_tcoordw,
                    preserveboundary=False,
                    boundaryweight=trim_bw,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=True,
                )

            mf = ms.current_mesh()
            vm_f, fm_f = mf.vertex_matrix(), mf.face_matrix()
            head_after = int(np.any(vm_f[fm_f, 1] >= head_y, axis=1).sum())
            roi_stats = {
                "head_faces_before": head_raw,
                "head_faces_after": head_after,
                "body_faces_after": int(mf.face_number() - head_after),
            }

        elif asset_type == "quadruped":
            # Raw glTF quadruped space: +Y is Up, +Z is Head Front, -Z is Tail Back
            h, length = span[1], span[2]
            quad_head_z = float(vmin[2] + 0.56 * length)
            quad_head_y = float(vmin[1] + 0.48 * h)
            head_raw = int(np.any((vm[m0.face_matrix(), 2] >= quad_head_z) & (vm[m0.face_matrix(), 1] >= quad_head_y), axis=1).sum())

            # Tier 1: Simplify Body/Legs/Tail cleanly (~19,500 tris) while protecting the head
            body_target = int(round(target_faces * 0.68))
            ms.apply_filter(
                "compute_selection_by_condition_per_face",
                condselect=f"(z0 < {quad_head_z:.6f} || y0 < {quad_head_y:.6f}) && (z1 < {quad_head_z:.6f} || y1 < {quad_head_y:.6f}) && (z2 < {quad_head_z:.6f} || y2 < {quad_head_y:.6f})",
            )
            _apply_qem_tex(
                ms,
                targetfacenum=body_target,
                qualitythr=0.45,
                extratcoordw=1.5,
                preserveboundary=False,
                boundaryweight=0.6,
                optimalplacement=True,
                preservenormal=True,
                planarquadric=True,
                selected=True,
            )

            # Tier 2: Gently trim Head/Mane down to exact target_faces (~9,000 tris for Head + ~19,500 for Body/Legs/Tail!)
            if ms.current_mesh().face_number() > target_faces:
                ms.apply_filter("set_selection_none", allfaces=True)
                _apply_qem_tex(
                    ms,
                    targetfacenum=target_faces,
                    qualitythr=0.50,
                    extratcoordw=2.2,
                    preserveboundary=False,
                    boundaryweight=0.8,
                    optimalplacement=True,
                    preservenormal=True,
                    planarquadric=True,
                    selected=False,
                )

            mf = ms.current_mesh()
            vm_f, fm_f = mf.vertex_matrix(), mf.face_matrix()
            head_after = int(np.any((vm_f[fm_f, 2] >= quad_head_z) & (vm_f[fm_f, 1] >= quad_head_y), axis=1).sum())
            roi_stats = {
                "head_faces_before": head_raw,
                "head_faces_after": head_after,
                "body_faces_after": int(mf.face_number() - head_after),
            }

        else:
            _apply_qem_tex(
                ms,
                targetfacenum=target_faces,
                qualitythr=0.45,
                extratcoordw=1.8,
                preserveboundary=False,
                boundaryweight=0.6,
                optimalplacement=True,
                preservenormal=True,
                planarquadric=True,
                selected=False,
            )

        # Stage 4: Gentle Post-QEM normal-only micro-relaxation on clean vertices (keeping wedge UVs intact!)
        mf = ms.current_mesh()
        v_dec = mf.vertex_matrix()
        f_dec = mf.face_matrix()
        w_uv_dec = mf.wedge_tex_coord_matrix()  # shape (3*F_dec, 2)

        if post_taubin_iters > 0 and len(f_dec) > 0:
            post_skin_w = (~_compute_humanoid_outfit_vertex_mask(v_dec)).astype(np.float64) if asset_type == "humanoid" else None
            v_dec = normal_projected_taubin_fairing(
                v_dec, f_dec, iterations=post_taubin_iters, lam=0.28, mu=-0.295, crease_strength=8.5, vertex_scale=post_skin_w
            )

        # Compact unique wedge UVs and write output OBJ + MTL pointing cleanly to basecolor_png
        os.makedirs(os.path.dirname(os.path.abspath(output_obj)), exist_ok=True)
        out_dir = os.path.dirname(os.path.abspath(output_obj))
        out_stem = os.path.splitext(os.path.basename(output_obj))[0]
        out_mtl = os.path.join(out_dir, f"{out_stem}.mtl")

        uniq_uv, uv_inv = np.unique(np.round(w_uv_dec, 6), axis=0, return_inverse=True)
        uv_idx_faces = uv_inv.reshape(len(f_dec), 3)

        # Write OBJ referencing the PNG path relative to output_obj or copying PNG beside it
        png_dest_name = os.path.basename(basecolor_png)
        png_dest_path = os.path.join(out_dir, png_dest_name)
        if os.path.abspath(basecolor_png) != os.path.abspath(png_dest_path):
            shutil.copy2(basecolor_png, png_dest_path)

        _write_obj_with_wedges(
            output_obj,
            out_mtl,
            png_dest_name,
            v_dec,
            f_dec,
            uniq_uv,
            uv_idx_faces,
        )

    return {
        "input_glb": input_glb,
        "output_obj": output_obj,
        "asset_type": asset_type,
        "weld": weld_stats,
        "fair_sec": fair_sec,
        "cull_outfit": cull_stats,
        "qem_sec": round(time.time() - t_qem, 3),
        "total_sec": round(time.time() - t_total, 3),
        "final_verts": int(len(v_dec)),
        "final_faces": int(len(f_dec)),
        "target_faces": int(target_faces),
        "unique_uv_coords": int(len(uniq_uv)),
        "roi": roi_stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Feature-preserving Image-to-3D mesh post-processor")
    parser.add_argument("--input-glb", required=True)
    parser.add_argument("--basecolor-png", required=True)
    parser.add_argument("--output-obj", required=True)
    parser.add_argument("--asset-type", choices=["humanoid", "quadruped", "prop"], default="humanoid")
    parser.add_argument("--target-faces", type=int, default=None,
                        help="triangle budget; a dense humanoid does not go below about 16,000")
    parser.add_argument("--taubin-iters", type=int, default=6)
    parser.add_argument("--post-taubin-iters", type=int, default=1)
    parser.add_argument("--cull-hidden-outfit", dest="cull_hidden_outfit", action="store_true", default=None)
    parser.add_argument("--no-cull-hidden-outfit", dest="cull_hidden_outfit", action="store_false")
    parser.add_argument("--force", action="store_true", help="replace existing output files")
    args = parser.parse_args()

    existing = _existing_outputs(args.output_obj, args.basecolor_png)
    if existing and not args.force:
        parser.error(f"already exists (use --force to replace): {', '.join(existing)}")

    res = refine_i23d_asset(
        input_glb=args.input_glb,
        basecolor_png=args.basecolor_png,
        output_obj=args.output_obj,
        asset_type=args.asset_type,
        target_faces=args.target_faces,
        taubin_iters=args.taubin_iters,
        post_taubin_iters=args.post_taubin_iters,
        cull_hidden_outfit=args.cull_hidden_outfit,
        force=args.force,
    )
    if res["final_faces"] > res["target_faces"]:
        note = " Humanoid zones keep their own minimum budgets; use reduce_and_bake.py for low budgets." if args.asset_type == "humanoid" else ""
        print(f"WARNING: {res['final_faces']} triangles, over the target of {res['target_faces']}.{note}", file=sys.stderr)
    print("REFINE_I23D_JSON:", json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
