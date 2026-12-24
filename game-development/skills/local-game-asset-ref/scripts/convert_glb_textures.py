#!/usr/bin/env python3
"""Turn the textures inside a GLB into PNG maps and write a standard PNG-textured GLB.

Decodes every embedded image, `EXT_texture_webp` included, so that Blender, Roblox Studio and
the other scripts here can read them. Runs locally and uses no network; needs numpy and Pillow.

Usage:
  python convert_glb_textures.py knight_raw.glb

writes knight_raw_png.glb plus, for each map the GLB contains, knight_raw_basecolor.png,
knight_raw_roughness.png, knight_raw_metalness.png and knight_raw_normal.png.
Roughness is raised and stray metalness lowered on non-metal areas. When several images share one
role, the later maps get a number, as in knight_raw_basecolor_2.png. Existing files are kept unless
--force is given.
"""
import argparse
import io
import json
import os
import struct

import numpy as np
from PIL import Image


def convert_glb_textures(raw_glb: str, png_glb: str, out_stem: str, force: bool = False) -> dict:
    """Parse binary GLB, extract PBR maps as PNGs, and rewrite a standard PNG-embedded GLB."""
    with open(raw_glb, "rb") as f:
        data = f.read()

    magic, version, total_len = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise RuntimeError(f"Not a valid GLB file: {raw_glb}")

    off = 12
    json_bytes = None
    bin_bytes = b""
    while off + 8 <= len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        chunk = data[off : off + clen]
        off += clen
        if ctype == 0x4E4F534A:  # JSON
            json_bytes = chunk
        elif ctype == 0x004E4942:  # BIN
            bin_bytes = chunk

    gltf = json.loads(json_bytes.decode("utf-8"))
    images = gltf.get("images", [])
    bvs = gltf.get("bufferViews", [])
    textures = gltf.get("textures", [])
    mats = gltf.get("materials", [])

    # Resolve texture indices -> image indices (including EXT_texture_webp source!)
    tex_to_img = {}
    for ti, t in enumerate(textures):
        src = t.get("source")
        ext_webp = (t.get("extensions") or {}).get("EXT_texture_webp")
        if ext_webp and "source" in ext_webp:
            src = ext_webp["source"]
            t["source"] = src
            t["extensions"].pop("EXT_texture_webp", None)
            if not t["extensions"]:
                t.pop("extensions", None)
        if src is not None:
            tex_to_img[ti] = src

    role_by_img = {}
    for m in mats:
        pbr = m.get("pbrMetallicRoughness") or {}
        if "baseColorTexture" in pbr:
            ti = pbr["baseColorTexture"]["index"]
            if ti in tex_to_img:
                role_by_img[tex_to_img[ti]] = "basecolor"
        if "metallicRoughnessTexture" in pbr:
            ti = pbr["metallicRoughnessTexture"]["index"]
            if ti in tex_to_img:
                role_by_img[tex_to_img[ti]] = "orm"
        if "normalTexture" in m:
            ti = m["normalTexture"]["index"]
            if ti in tex_to_img:
                role_by_img[tex_to_img[ti]] = "normal"

    # Rebuild binary buffer replacing any image bufferViews with PNG bytes
    new_bin = bytearray(bin_bytes)
    source_views = [(bv.get("byteOffset", 0), bv["byteLength"]) for bv in bvs]
    rewritten = set()
    extracted = {}
    maps = []

    def add_map(key: str, im: Image.Image) -> None:
        n = 1
        while (name := key if n == 1 else f"{key}_{n}") in extracted:
            n += 1
        extracted[name] = f"{out_stem}_{name}.png"
        maps.append((extracted[name], im))

    for ii, img_def in enumerate(images):
        bv_idx = img_def.get("bufferView")
        if bv_idx is None:
            continue
        boff, blen = source_views[bv_idx]
        raw_img = bin_bytes[boff : boff + blen]

        pil_im = Image.open(io.BytesIO(raw_img))
        role = role_by_img.get(ii, f"tex{ii}")

        # Save standalone PNG maps (plus split roughness/metalness from glTF ORM!)
        if role == "basecolor":
            im_rgb = pil_im.convert("RGB")
            add_map("basecolor", im_rgb)
            pil_for_glb = im_rgb
        elif role == "orm":
            im_rgb = pil_im.convert("RGB")
            arr = np.array(im_rgb, dtype=np.uint8)
            # glTF metallicRoughness: G = roughness, B = metallic
            rough = arr[:, :, 1].astype(np.float32) / 255.0
            metal = arr[:, :, 2].astype(np.float32) / 255.0
            # Keep natural non-plastic roughness on organic/fabric surfaces (roughness floor 0.45 unless strong metal)
            is_metal = metal > 0.65
            rough_tuned = np.where(is_metal, np.clip(rough, 0.18, 0.45), np.maximum(rough, 0.46))
            metal_tuned = np.where(is_metal, metal, np.minimum(metal, 0.08))

            r_u8 = np.clip(rough_tuned * 255.0, 0, 255).astype(np.uint8)
            m_u8 = np.clip(metal_tuned * 255.0, 0, 255).astype(np.uint8)
            add_map("roughness", Image.fromarray(r_u8, mode="L"))
            add_map("metalness", Image.fromarray(m_u8, mode="L"))

            orm_tuned = arr.copy()
            orm_tuned[:, :, 1] = r_u8
            orm_tuned[:, :, 2] = m_u8
            pil_for_glb = Image.fromarray(orm_tuned, mode="RGB")
        elif role == "normal":
            im_rgb = pil_im.convert("RGB")
            add_map("normal", im_rgb)
            pil_for_glb = im_rgb
        else:
            pil_for_glb = pil_im.convert("RGBA")
            add_map(role, pil_for_glb)

        buf = io.BytesIO()
        pil_for_glb.save(buf, format="PNG")
        png_data = buf.getvalue()

        # Align append offset to 4 bytes
        while len(new_bin) % 4 != 0:
            new_bin.append(0)
        new_off = len(new_bin)
        new_bin.extend(png_data)

        if bv_idx in rewritten:  # another image already uses this view: give this one its own
            bvs.append(dict(bvs[bv_idx]))
            bv_idx = img_def["bufferView"] = len(bvs) - 1
        rewritten.add(bv_idx)
        bv = bvs[bv_idx]
        bv["byteOffset"] = new_off
        bv["byteLength"] = len(png_data)
        img_def["mimeType"] = "image/png"

    for k in ("extensionsUsed", "extensionsRequired"):
        if k in gltf:
            gltf[k] = [e for e in gltf[k] if e != "EXT_texture_webp"]
            if not gltf[k]:
                gltf.pop(k, None)

    if gltf.get("buffers"):
        gltf["buffers"][0]["byteLength"] = len(new_bin)

    new_json = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(new_json) % 4 != 0:
        new_json += b" "
    while len(new_bin) % 4 != 0:
        new_bin.append(0)

    existing = [path for path in [png_glb, *extracted.values()] if os.path.lexists(path)]
    if existing and not force:
        raise FileExistsError(f"already exists (use --force to replace): {', '.join(existing)}")
    for path, im in maps:
        im.save(path, "PNG")

    total = 12 + 8 + len(new_json) + 8 + len(new_bin)
    with open(png_glb, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(new_json), 0x4E4F534A))
        f.write(new_json)
        f.write(struct.pack("<II", len(new_bin), 0x004E4942))
        f.write(new_bin)

    return {"png_glb": png_glb, "extracted": extracted}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input_glb")
    ap.add_argument("--output-glb", default=None, help="PNG-textured GLB to write (default: <input>_png.glb)")
    ap.add_argument("--map-prefix", default=None, help="path prefix for the PNG maps (default: the input path without .glb)")
    ap.add_argument("--force", action="store_true", help="replace existing output files")
    args = ap.parse_args()

    stem = os.path.splitext(args.input_glb)[0]
    output_glb = args.output_glb or f"{stem}_png.glb"
    map_prefix = args.map_prefix or stem
    if os.path.realpath(output_glb) == os.path.realpath(args.input_glb):
        ap.error("--output-glb must not be the input file")
    for path in (output_glb, map_prefix):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    try:
        result = convert_glb_textures(args.input_glb, output_glb, map_prefix, force=args.force)
    except FileExistsError as exc:
        ap.error(str(exc))
    print("CONVERT_JSON:", json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
