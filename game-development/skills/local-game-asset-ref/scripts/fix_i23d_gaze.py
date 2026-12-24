#!/usr/bin/env python3
"""
Image-to-3D Gaze & Facial-Eye Alignment Fixer (Stage 3.6)

Fixes the common Image-to-3D artifact where occluded upper-eyelash shading causes
baked 3D irises/pupils to sit too high under the upper lid ("looking up"):
  - Humanoid mode: Fits a sub-pixel orthographic head alignment between the
    approved 2D reference PNG and the baked 3D OBJ head via libigl AABB raycasting,
    then bicubically transfers the crisp forward-looking eyes/irises onto
    2048x2048 UV space with extruded-lash protection, rim skin-tone matching,
    cosine feathering, and UV-gutter dilation.
  - Quadruped mode: Locates asymmetric left/right eye sockets on the refined 3D
    skull and paints crisp, centered irises (colour from --iris-rgb), pupils,
    catchlights, and lash lines onto 2048x2048 UV space with coat feathering.

The default eye search areas fit one framing each: a 768x1024 front A-pose sheet for
humanoids, and a mesh in raw generator units for quadrupeds. Measure yours and pass
--ref-eye-*, --head-y or --socket-* when the head or eyes sit elsewhere.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil

import igl
import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates
from scipy.optimize import minimize


def parse_obj_with_uvs(obj_path: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    vs, vts, fv, fvt = [], [], [], []
    with open(obj_path, "r") as f:
        for line in f:
            if line.startswith("v "):
                vs.append([float(x) for x in line.split()[1:4]])
            elif line.startswith("vt "):
                vts.append([float(x) for x in line.split()[1:3]])
            elif line.startswith("f "):
                pts = [p.split("/") for p in line.split()[1:4]]
                fv.append([int(p[0]) - 1 for p in pts])
                fvt.append([int(p[1]) - 1 if len(p) > 1 and p[1] else int(p[0]) - 1 for p in pts])
    return (
        np.asarray(vs, dtype=np.float64),
        np.asarray(vts, dtype=np.float64),
        np.asarray(fv, dtype=np.int32),
        np.asarray(fvt, dtype=np.int32),
    )


def _smoothstep(edge0, edge1, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / np.maximum(edge1 - edge0, 1e-8), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _dilate_modified_uv_gutter(tex: np.ndarray, touched_mask: np.ndarray, radius_iters: int = 2) -> np.ndarray:
    """Propagate newly painted UV edge texels outward into neighboring gutter pixels to prevent seam bleeding."""
    out = tex.copy()
    filled = touched_mask.copy()
    h, w, _ = out.shape
    for _ in range(radius_iters):
        acc = np.zeros_like(out)
        cnt = np.zeros((h, w), dtype=np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                ys_dst = slice(max(0, dy), h + min(0, dy))
                xs_dst = slice(max(0, dx), w + min(0, dx))
                ys_src = slice(max(0, -dy), h - max(0, dy))
                xs_src = slice(max(0, -dx), w - max(0, dx))
                m = filled[ys_src, xs_src]
                acc[ys_dst, xs_dst][m] += out[ys_src, xs_src][m]
                cnt[ys_dst, xs_dst][m] += 1.0
        upd = (~filled) & (cnt > 0)
        if not upd.any():
            break
        out[upd] = acc[upd] / cnt[upd, None]
        filled = filled | upd
    return out


def _rasterize_eye_triangles(
    v: np.ndarray,
    vt: np.ndarray,
    fv: np.ndarray,
    fvt: np.ndarray,
    tri_mask: np.ndarray,
    tex_w: int,
    tex_h: int,
):
    """Return rasterized UV pixel coords (px_u, py_v) and interpolated 3D world coords P for selected triangles."""
    idxs = np.where(tri_mask)[0]
    all_px, all_py, all_pts = [], [], []

    for fi in idxs:
        i0, i1, i2 = fv[fi]
        t0, t1, t2 = fvt[fi]
        p0, p1, p2 = v[i0], v[i1], v[i2]
        uv0, uv1, uv2 = vt[t0], vt[t1], vt[t2]

        q0 = np.array([uv0[0] * (tex_w - 1), (1.0 - uv0[1]) * (tex_h - 1)])
        q1 = np.array([uv1[0] * (tex_w - 1), (1.0 - uv1[1]) * (tex_h - 1)])
        q2 = np.array([uv2[0] * (tex_w - 1), (1.0 - uv2[1]) * (tex_h - 1)])

        area = (q1[0] - q0[0]) * (q2[1] - q0[1]) - (q1[1] - q0[1]) * (q2[0] - q0[0])
        if abs(area) < 1e-4:
            continue

        x0 = max(0, int(np.floor(min(q0[0], q1[0], q2[0]))) - 1)
        x1 = min(tex_w - 1, int(np.ceil(max(q0[0], q1[0], q2[0]))) + 1)
        y0 = max(0, int(np.floor(min(q0[1], q1[1], q2[1]))) - 1)
        y1 = min(tex_h - 1, int(np.ceil(max(q0[1], q1[1], q2[1]))) + 1)

        gx, gy = np.meshgrid(np.arange(x0, x1 + 1), np.arange(y0, y1 + 1))
        px = gx.ravel().astype(np.float64)
        py = gy.ravel().astype(np.float64)

        w0 = ((q1[0] - px) * (q2[1] - py) - (q1[1] - py) * (q2[0] - px)) / area
        w1 = ((q2[0] - px) * (q0[1] - py) - (q2[1] - py) * (q0[0] - px)) / area
        w2 = 1.0 - w0 - w1

        inside = (w0 >= -0.025) & (w1 >= -0.025) & (w2 >= -0.025)
        if not inside.any():
            continue

        w0, w1, w2 = w0[inside], w1[inside], w2[inside]
        pts = w0[:, None] * p0 + w1[:, None] * p1 + w2[:, None] * p2
        all_px.append(px[inside].astype(np.int32))
        all_py.append(py[inside].astype(np.int32))
        all_pts.append(pts)

    if not all_px:
        return np.empty(0, np.int32), np.empty(0, np.int32), np.empty((0, 3), np.float64)
    return np.concatenate(all_px), np.concatenate(all_py), np.vstack(all_pts)


def fix_humanoid_gaze(
    obj_path: str,
    basecolor_png: str,
    ref_png: str,
    output_png: str,
    eye_y_nudge: float = 0.0022,
    preserve_lashes: bool = False,
    rx: float = 0.025,
    ry: float = 0.0175,
    feather_lo: float = 0.64,
    ref_eye_y: tuple[float, float] = (0.158, 0.186),
    ref_eye_left_x: tuple[float, float] = (0.434, 0.493),
    ref_eye_right_x: tuple[float, float] = (0.505, 0.564),
    head_y: tuple[float, float] = (0.28, 0.50),
) -> dict:
    """Fit 2D ref-to-3D head alignment via AABB raycast and project crisp forward-looking eyes into 2048px UV map."""
    v, vt, fv, fvt = parse_obj_with_uvs(obj_path)
    tex_orig = np.asarray(Image.open(basecolor_png).convert("RGB"), dtype=np.float32) / 255.0
    ref = np.asarray(Image.open(ref_png).convert("RGB"), dtype=np.float32) / 255.0
    th, tw, _ = tex_orig.shape
    rh, rw, _ = ref.shape

    # Sub-pixel orthographic front-face alignment via libigl AABB
    tree = igl.AABB()
    tree.init(v, fv)
    vmin, vmax = v.min(axis=0), v.max(axis=0)
    gx, gy = np.meshgrid(np.linspace(-0.12, 0.12, 160), np.linspace(head_y[1], head_y[0], 160))
    orig = np.column_stack([gx.ravel(), gy.ravel(), np.ones(gx.size)])
    dirs = np.tile([0.0, 0.0, -1.0], (gx.size, 1))
    fids, _, bary = tree.intersect_ray_first(v, fv, orig, dirs)
    hit = fids >= 0
    w1, w2 = bary[hit, 0], bary[hit, 1]
    w0 = 1.0 - w1 - w2
    uv_hit = (
        w0[:, None] * vt[fvt[fids[hit], 0]]
        + w1[:, None] * vt[fvt[fids[hit], 1]]
        + w2[:, None] * vt[fvt[fids[hit], 2]]
    )
    tx_i = np.clip((uv_hit[:, 0] * (tw - 1)).astype(int), 0, tw - 1)
    ty_i = np.clip(((1.0 - uv_hit[:, 1]) * (th - 1)).astype(int), 0, th - 1)
    col_3d = tex_orig[ty_i, tx_i]
    pts_xy = orig[hit, :2]

    mask_fg = (ref < 0.965).any(axis=2)
    ys, xs = np.where(mask_fg)
    sx0 = (xs.max() - xs.min()) / max(vmax[0] - vmin[0], 1e-6)
    tx0 = 0.5 * (xs.min() + xs.max()) - sx0 * 0.5 * (vmin[0] + vmax[0])
    sy0 = -(ys.max() - ys.min()) / max(vmax[1] - vmin[1], 1e-6)
    ty0 = ys.min() - sy0 * vmax[1]

    def loss(p: np.ndarray) -> float:
        sx, tx, sy, ty = p
        px = np.clip(np.round(sx * pts_xy[:, 0] + tx).astype(int), 0, rw - 1)
        py = np.clip(np.round(sy * pts_xy[:, 1] + ty).astype(int), 0, rh - 1)
        return float(np.mean(np.abs(ref[py, px] - col_3d)))

    res = minimize(loss, np.array([sx0, tx0, sy0, ty0]), method="Powell", options={"xtol": 1e-3, "ftol": 1e-5})
    sx, tx, sy, ty = [float(x) for x in res.x]

    # Locate left & right 2D eye centers in reference sheet
    lum_ref = ref.mean(axis=2)
    eye_centers_3d = []
    for x0_f, x1_f in (ref_eye_left_x, ref_eye_right_x):
        x0_r, x1_r = int(x0_f * rw), int(x1_f * rw)
        y0_r, y1_r = int(ref_eye_y[0] * rh), int(ref_eye_y[1] * rh)
        patch = lum_ref[y0_r:y1_r, x0_r:x1_r]
        thr = np.percentile(patch, 18)
        yy, xx = np.where(patch <= thr)
        cy_2d = y0_r + float(yy.mean())
        cx_2d = x0_r + float(xx.mean())
        x3 = (cx_2d - tx) / sx
        y3 = (cy_2d - ty) / sy
        eye_centers_3d.append((x3, y3, cx_2d, cy_2d))

    fn = np.cross(v[fv[:, 1]] - v[fv[:, 0]], v[fv[:, 2]] - v[fv[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    cent = v[fv].mean(axis=1)
    head_z = float(np.median(v[v[:, 1] >= head_y[0], 2]))

    tri_mask = np.zeros(len(fv), dtype=bool)
    for xe, ye, _, _ in eye_centers_3d:
        tri_mask |= (
            (np.abs(cent[:, 0] - xe) < rx * 1.25)
            & (np.abs(cent[:, 1] - ye) < ry * 1.25)
            & (cent[:, 2] > head_z)
            & (fn[:, 2] > 0.12)
        )

    out = tex_orig.copy()
    touched = np.zeros((th, tw), dtype=bool)
    eye_stats = []

    for side_idx, (xe, ye, cx_2d, cy_2d) in enumerate(eye_centers_3d):
        side_mask = (
            tri_mask
            & (np.abs(cent[:, 0] - xe) < rx * 1.25)
            & (np.abs(cent[:, 1] - ye) < ry * 1.25)
        )
        px_u, py_v, pts = _rasterize_eye_triangles(v, vt, fv, fvt, side_mask, tw, th)
        if len(px_u) == 0:
            continue

        dx = (pts[:, 0] - xe) / rx
        dy = (pts[:, 1] - ye) / ry
        r = np.sqrt(dx * dx + dy * dy)
        inside = r < 1.0
        px_u, py_v, pts, r = px_u[inside], py_v[inside], pts[inside], r[inside]

        # Sample ref bicubically; positive eye_y_nudge in 3D +Y lowers the iris relative to upper lid
        ref_x = sx * pts[:, 0] + tx
        ref_y = sy * (pts[:, 1] + eye_y_nudge) + ty
        sampled = np.stack(
            [
                map_coordinates(ref[:, :, c], [ref_y, ref_x], order=3, mode="nearest")
                for c in range(3)
            ],
            axis=1,
        )
        sampled = np.clip(sampled, 0.0, 1.0)
        orig_cols = tex_orig[py_v, px_u]

        # Match outer skin-tone warmth smoothly across the feather rim while preserving vivid eye contrast
        rim = (r >= 0.72) & (sampled.mean(axis=1) > 0.42) & (orig_cols.mean(axis=1) > 0.32)
        if rim.sum() >= 25:
            tone_shift = np.median(orig_cols[rim], axis=0) - np.median(sampled[rim], axis=0)
            tone_shift = np.clip(tone_shift, -0.14, 0.14)
        else:
            tone_shift = np.zeros(3, dtype=np.float32)

        alpha = 1.0 - _smoothstep(feather_lo, 0.98, r)
        # Apply skin-tone shift softly toward outer eyelid rim so bright sclera/iris stay crisp
        tone_w = _smoothstep(0.36, 0.82, r)[:, None]
        adj_sample = np.clip(sampled + tone_shift[None, :] * tone_w, 0.0, 1.0)

        # Optionally protect protruding 3D black upper-eyelash tips above eye centerline
        if preserve_lashes:
            z_med = float(np.median(pts[:, 2]))
            is_lash = (
                (orig_cols.mean(axis=1) < 0.15)
                & (pts[:, 1] > ye + 0.002)
                & (pts[:, 2] > z_med + 0.0032)
            )
            alpha[is_lash] = 0.0

        blended = (1.0 - alpha[:, None]) * orig_cols + alpha[:, None] * adj_sample
        out[py_v, px_u] = blended
        touched[py_v, px_u] = alpha > 0.05
        eye_stats.append(
            {
                "side": "L" if side_idx == 0 else "R",
                "center_2d": [round(cx_2d, 1), round(cy_2d, 1)],
                "center_3d": [round(xe, 4), round(ye, 4)],
                "pixels_updated": int((alpha > 0.05).sum()),
            }
        )

    out = _dilate_modified_uv_gutter(out, touched, radius_iters=2)
    os.makedirs(os.path.dirname(os.path.abspath(output_png)), exist_ok=True)
    Image.fromarray(np.clip(np.round(out * 255.0), 0, 255).astype(np.uint8)).save(output_png)

    return {
        "mode": "humanoid",
        "obj": obj_path,
        "output_png": output_png,
        "align_l1_loss": round(float(res.fun), 4),
        "eye_y_nudge": eye_y_nudge,
        "eyes": eye_stats,
    }


def fix_quadruped_gaze(
    obj_path: str,
    basecolor_png: str,
    output_png: str,
    y_shift: float = -0.0020,
    z_shift: float = 0.0018,
    socket_y: tuple[float, float] = (0.25, 0.31),
    socket_z: tuple[float, float] = (0.28, 0.41),
    iris_rgb: tuple[float, float, float] = (0.46, 0.30, 0.16),
    iris_dark_rgb: tuple[float, float, float] | None = None,
    iris_rim_rgb: tuple[float, float, float] | None = None,
) -> dict:
    """Locate the sculpted left/right eye sockets and paint crisp, centered forward eyes."""
    if iris_dark_rgb is None:
        iris_dark_rgb = tuple(0.5 * c for c in iris_rgb)
    if iris_rim_rgb is None:
        iris_rim_rgb = tuple(0.25 * c for c in iris_rgb)
    v, vt, fv, fvt = parse_obj_with_uvs(obj_path)
    tex_orig = np.asarray(Image.open(basecolor_png).convert("RGB"), dtype=np.float32) / 255.0
    th, tw, _ = tex_orig.shape

    cent = v[fv].mean(axis=1)
    uv_c = vt[fvt].mean(axis=1)
    fn = np.cross(v[fv[:, 1]] - v[fv[:, 0]], v[fv[:, 2]] - v[fv[:, 0]])
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    cols_c = tex_orig[
        np.clip(((1.0 - uv_c[:, 1]) * (th - 1)).astype(int), 0, th - 1),
        np.clip((uv_c[:, 0] * (tw - 1)).astype(int), 0, tw - 1),
    ]
    lum_c = cols_c.mean(axis=1)

    out = tex_orig.copy()
    touched = np.zeros((th, tw), dtype=bool)
    eye_stats = []

    for side_name, sx_sign in (("LEFT", 1.0), ("RIGHT", -1.0)):
        dark = (
            (cent[:, 0] * sx_sign > 0.03)
            & (cent[:, 1] > socket_y[0])
            & (cent[:, 1] < socket_y[1])
            & (cent[:, 2] > socket_z[0])
            & (cent[:, 2] < socket_z[1])
            & (fn[:, 0] * sx_sign > 0.15)
            & (lum_c < 0.35)
        )
        if not dark.any():
            raise RuntimeError(f"Could not locate {side_name} eye socket in {obj_path}; set --socket-y and --socket-z")
        center = cent[dark].mean(axis=0)
        ye = float(center[1] + y_shift)
        ze = float(center[2] + z_shift)

        sock_mask = (
            (cent[:, 0] * sx_sign > 0.028)
            & (np.abs(cent[:, 1] - ye) < 0.022)
            & (np.abs(cent[:, 2] - ze) < 0.024)
            & (fn[:, 0] * sx_sign > 0.10)
        )
        px_u, py_v, pts = _rasterize_eye_triangles(v, vt, fv, fvt, sock_mask, tw, th)
        if len(px_u) == 0:
            continue

        dz = pts[:, 2] - ze
        dy = pts[:, 1] - ye
        # Almond socket coordinates
        rz_sock, ry_sock = 0.0145, 0.0098
        r_sock = np.sqrt((dz / rz_sock) ** 2 + (dy / ry_sock) ** 2)
        inside = r_sock < 1.0
        px_u, py_v, dz, dy, r_sock = px_u[inside], py_v[inside], dz[inside], dy[inside], r_sock[inside]

        orig_cols = tex_orig[py_v, px_u]

        # Off-white sclera base inside almond eye opening with soft upper-lid ambient occlusion
        sclera_col = np.array([0.82, 0.81, 0.86], dtype=np.float32)
        lid_shade = np.clip((dy + 0.003) / 0.012, 0.0, 1.0)[:, None]
        sclera = sclera_col[None, :] * (1.0 - 0.22 * lid_shade)

        # Circular iris
        dz_iris = dz - 0.0008
        dy_iris = dy + 0.0003
        r_iris = np.sqrt((dz_iris / 0.0086) ** 2 + (dy_iris / 0.0082) ** 2)

        paint_rgb = sclera.copy()

        # Limbal border + iris gradient + larger dark pupil
        limbal = _smoothstep(0.70, 0.96, r_iris)
        iris_lo = np.array(iris_rgb, dtype=np.float32)
        iris_hi = np.array(iris_dark_rgb, dtype=np.float32)
        iris_limb = np.array(iris_rim_rgb, dtype=np.float32)
        grad = np.clip(0.5 + (-dy_iris / 0.015), 0.0, 1.0)[:, None]
        iris_base = (1.0 - grad) * iris_lo[None, :] + grad * iris_hi[None, :]
        iris_full = (1.0 - limbal[:, None]) * iris_base + limbal[:, None] * iris_limb[None, :]

        # Dark pupil (about 48% of the iris radius)
        pupil_w = 1.0 - _smoothstep(0.42, 0.52, r_iris)
        pupil_col = np.array([0.04, 0.04, 0.09], dtype=np.float32)
        iris_full = (1.0 - pupil_w[:, None]) * iris_full + pupil_w[:, None] * pupil_col[None, :]

        # Smooth transition at outer edge of iris
        iris_alpha = 1.0 - _smoothstep(0.90, 1.02, r_iris)
        paint_rgb = (1.0 - iris_alpha[:, None]) * paint_rgb + iris_alpha[:, None] * iris_full

        # Crisp glossy catchlight upper-front + tiny secondary micro-glint
        hl1 = np.sqrt(((dz_iris - 0.0024) / 0.0020) ** 2 + ((dy_iris - 0.0023) / 0.0020) ** 2)
        hl2 = np.sqrt(((dz_iris + 0.0022) / 0.0012) ** 2 + ((dy_iris + 0.0018) / 0.0012) ** 2)
        hl_w = np.maximum(1.0 - _smoothstep(0.45, 1.0, hl1), 0.60 * (1.0 - _smoothstep(0.45, 1.0, hl2)))
        hl_col = np.array([0.96, 0.97, 1.00], dtype=np.float32)
        paint_rgb = (1.0 - hl_w[:, None]) * paint_rgb + hl_w[:, None] * hl_col[None, :]

        # Soft dark upper lash arc crowning top edge of almond eye
        lash_curve = 0.0060 - 0.0040 * np.clip(dz / rz_sock, -1.0, 1.0) ** 2
        lash_w = _smoothstep(lash_curve - 0.0014, lash_curve + 0.0010, dy)
        lash_col = np.array([0.11, 0.11, 0.17], dtype=np.float32)
        paint_rgb = (1.0 - lash_w[:, None]) * paint_rgb + lash_w[:, None] * lash_col[None, :]

        # Soft cosine feather into the coat across [0.58 .. 0.95] so there is zero rim seam
        coat_w = 1.0 - _smoothstep(0.58, 0.95, r_sock)
        out[py_v, px_u] = (1.0 - coat_w[:, None]) * orig_cols + coat_w[:, None] * np.clip(paint_rgb, 0.0, 1.0)
        touched[py_v, px_u] = coat_w > 0.05
        eye_stats.append(
            {
                "side": side_name,
                "eye_center_xyz": [round(float(center[0]), 4), round(ye, 4), round(ze, 4)],
                "pixels_updated": int((coat_w > 0.05).sum()),
            }
        )

    out = _dilate_modified_uv_gutter(out, touched, radius_iters=2)
    os.makedirs(os.path.dirname(os.path.abspath(output_png)), exist_ok=True)
    Image.fromarray(np.clip(np.round(out * 255.0), 0, 255).astype(np.uint8)).save(output_png)

    return {
        "mode": "quadruped",
        "obj": obj_path,
        "output_png": output_png,
        "eyes": eye_stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Fix upward-looking eye textures on TRELLIS.2 models")
    parser.add_argument("--mode", choices=["humanoid", "quadruped"], required=True)
    parser.add_argument("--obj", required=True)
    parser.add_argument("--basecolor-png", required=True)
    parser.add_argument("--ref-png", default=None)
    parser.add_argument("--output-png", required=True)
    parser.add_argument("--copy-to", default=None)
    parser.add_argument("--eye-y-nudge", type=float, default=0.0022)
    parser.add_argument("--rx", type=float, default=0.025)
    parser.add_argument("--ry", type=float, default=0.0175)
    parser.add_argument("--feather-lo", type=float, default=0.64)
    parser.add_argument("--preserve-lashes", action="store_true")
    span = {"type": float, "nargs": 2, "metavar": ("MIN", "MAX")}
    rgb = {"type": float, "nargs": 3, "metavar": ("R", "G", "B")}
    parser.add_argument("--ref-eye-y", default=(0.158, 0.186), help="humanoid: eye rows in the reference, fraction of height", **span)
    parser.add_argument("--ref-eye-left-x", default=(0.434, 0.493), help="humanoid: image-left eye columns, fraction of width", **span)
    parser.add_argument("--ref-eye-right-x", default=(0.505, 0.564), help="humanoid: image-right eye columns, fraction of width", **span)
    parser.add_argument("--head-y", default=(0.28, 0.50), help="humanoid: head height range in OBJ units, low to high", **span)
    parser.add_argument("--socket-y", default=(0.25, 0.31), help="quadruped: eye socket height range in OBJ units", **span)
    parser.add_argument("--socket-z", default=(0.28, 0.41), help="quadruped: eye socket front-back range in OBJ units", **span)
    parser.add_argument("--iris-rgb", default=(0.46, 0.30, 0.16), help="quadruped: iris colour, each 0-1", **rgb)
    parser.add_argument("--iris-dark-rgb", default=None, help="quadruped: darker iris edge of the gradient (default: half of --iris-rgb)", **rgb)
    parser.add_argument("--iris-rim-rgb", default=None, help="quadruped: ring around the iris (default: a quarter of --iris-rgb)", **rgb)
    args = parser.parse_args()

    if args.mode == "humanoid":
        if not args.ref_png:
            raise ValueError("--ref-png is required for humanoid mode")
        res = fix_humanoid_gaze(
            obj_path=args.obj,
            basecolor_png=args.basecolor_png,
            ref_png=args.ref_png,
            output_png=args.output_png,
            eye_y_nudge=args.eye_y_nudge,
            preserve_lashes=args.preserve_lashes,
            rx=args.rx,
            ry=args.ry,
            feather_lo=args.feather_lo,
            ref_eye_y=args.ref_eye_y,
            ref_eye_left_x=args.ref_eye_left_x,
            ref_eye_right_x=args.ref_eye_right_x,
            head_y=args.head_y,
        )
    else:
        res = fix_quadruped_gaze(
            obj_path=args.obj,
            basecolor_png=args.basecolor_png,
            output_png=args.output_png,
            socket_y=args.socket_y,
            socket_z=args.socket_z,
            iris_rgb=args.iris_rgb,
            iris_dark_rgb=args.iris_dark_rgb,
            iris_rim_rgb=args.iris_rim_rgb,
        )

    if args.copy_to:
        os.makedirs(os.path.dirname(os.path.abspath(args.copy_to)), exist_ok=True)
        shutil.copy2(args.output_png, args.copy_to)
        res["copied_to"] = args.copy_to

    print("FIX_GAZE_JSON:", json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
