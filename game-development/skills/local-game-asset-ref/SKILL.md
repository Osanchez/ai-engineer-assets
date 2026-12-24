---
name: local-game-asset-ref
description: "Turn one approved 2D reference picture into a game-ready 3D model on an Apple Silicon Mac, with local TRELLIS.2 image-to-3D (trellis2mlx), memory-guarded mesh cleanup, texture baking, Blender finishing and Roblox-ready export. Use when the user asks for a local, offline or TRELLIS model, wants no per-model generation fee, or agrees to a local run after a hosted generator could not be used. Do not use on Windows, Linux or Intel Macs, for rigging or animation (game-asset-rig), for making the 2D picture itself (game-asset-ref), or when the user chose a hosted generator such as Tripo."
metadata:
  skillport:
    repos:
      - all
    category: game-development
    tags:
      - 3d-assets
      - image-to-3d
      - blender
      - roblox
      - apple-silicon
    lastReviewed: "2026-12-24"
  requires-env: "HF_TOKEN (optional)"
  requires-services: "Hugging Face"
  requires-mcp: "blender; Roblox_Studio (optional)"
  requires-tools: "python3; git; uv; blender"
  credits: "Noah Lyons, trellis2mlx (MIT), https://github.com/lyonsno/trellis2mlx; Microsoft, TRELLIS.2 (MIT), https://github.com/microsoft/TRELLIS.2; Meta AI, DINOv3 (DINOv3 License), https://github.com/facebookresearch/dinov3; CNR-ISTI Visual Computing Lab, PyMeshLab (GPL-3.0), https://github.com/cnr-isti-vclab/PyMeshLab; Alec Jacobson, libigl Python bindings (MPL-2.0), https://github.com/libigl/libigl-python-bindings; Michael Dawson-Haggerty, trimesh (MIT), https://github.com/mikedh/trimesh; Blender Foundation, Blender (GPL-3.0-or-later), https://www.blender.org"
---

# Local game asset from a picture

Approved picture, then local image-to-3D, then cleanup, then a look from every
side, then Blender edits only where the result is still wrong. Generation costs
no fee per model. It is slower than a hosted service and needs a lot of memory.

Use it for characters, creatures, detailed props, worn or held accessories and
hero objects. Do not skip the generator and model by hand in Blender, even for
boxy things such as cars: the picture carries more detail than quick hand
modelling. A piece that must match a grid exactly is generated first and then
fitted to size in Blender.

The workflow was developed on a 64 GB Apple Silicon Mac with Blender 5.3.1.

## Files in this skill

| File | Purpose |
| --- | --- |
| [prompt-templates.md](references/prompt-templates.md) | Picture prompts for humanoids, quadrupeds and props |
| [memguard.py](scripts/memguard.py) | Memory watchdog for every heavy job (macOS, standard library only) |
| [convert_glb_textures.py](scripts/convert_glb_textures.py) | Turn a GLB's textures into PNG maps and write a PNG-textured GLB |
| [refine_i23d_mesh.py](scripts/refine_i23d_mesh.py) | Stage 3.5: weld seams, smooth skin, reduce triangles while protecting the face |
| [fix_i23d_gaze.py](scripts/fix_i23d_gaze.py) | Stage 3.6: repair eyes that look upward in the texture |
| [reduce_and_bake.py](scripts/reduce_and_bake.py) | Low triangle budgets with colour, roughness and normal maps baked on |
| [blender_refine_template.py](scripts/blender_refine_template.py) | Import, material, render and FBX export helpers for Blender |

Set these once per shell. `SKILL_DIR` is the folder that holds this file.

```bash
SKILL_DIR="<absolute path of this skill>"
TRELLIS_DIR="$HOME/tools/trellis2mlx"
WORK_DIR="<absolute path of a work folder>"
PY="$TRELLIS_DIR/.venv/bin/python"
mg() { /usr/bin/python3 "$SKILL_DIR/scripts/memguard.py" "$@"; }
```

## Memory safety (required: read before any heavy job)

**Never shorten, summarize or drop this section when editing the skill.** These
guardrails are what prevent out-of-memory crashes.

A mesh-measuring Python process once grew to 161 GB in under two minutes. macOS
ignores `ulimit -v`, so every heavy job runs through the watchdog
[memguard.py](scripts/memguard.py). It stops the whole process tree when its
physical footprint passes `--max-gb` (exit 137) or when the available memory of
the system drops under 4 GB, and it refuses to start (exit 75) when free memory
is short.

- `generate.py`: `mg --exclusive trellis --max-gb 45 --need-free-gb 40 -- <command>`.
- `refine_i23d_mesh.py`, `fix_i23d_gaze.py` and any other mesh script:
  `mg -- <command>` (12 GB default).
- Background Blender:
  `mg --max-gb 16 -- /Applications/Blender.app/Contents/MacOS/Blender --background --python <script.py>`.

Rules:

- One heavy job at a time (generator, mesh scripts, background Blender).
- Never call trimesh `split()` on a textured or raw mesh. Count pieces with
  `body_count` or `scipy.sparse.csgraph.connected_components` on the face
  adjacency, after dropping the texture and visuals.
- No all-pairs arrays (N x N distances, `cdist` over all vertices) on raw
  meshes. Use a KD-tree.
- Close the headless browsers and Blender processes you started when you are done.

### Which setting to change

| Setting | Meaning | Default |
| --- | --- | --- |
| `--max-gb` | Limit for this job's whole process tree | 12 |
| `--need-free-gb` | Available memory needed to start | same as `--max-gb` |
| `--wait` | Seconds to wait for memory or the lock before giving up | 0 |
| `--exclusive NAME` | Only one job with this NAME runs at a time | off |
| `SYSTEM_FLOOR_GB` (in memguard.py) | Floor for the whole Mac: stop the job when available memory drops under it | 4.0, fixed |

`SYSTEM_FLOOR_GB` keeps the Mac itself usable. It is not a model size limit. Do
not lower it.

Measured on one 64 GB Mac, one model each, so not guarantees:

| Job | Limit | Peak seen |
| --- | --- | --- |
| `generate.py`, `--resolution 768`, one character | 45 GB | 32.0 GB (its README reports another 768 job at 63.8 GiB) |
| `generate.py`, 4096 texture bake, one vehicle | 45 GB | reached 45 GB and was stopped |
| The same vehicle with a 2048 texture | 45 GB | 19.8 GB |
| Background Blender rebuild of one character | 16 GB | 1.63 GB |

Finished Roblox meshes are small (at most 20,000 triangles each). The raw
generated meshes are the heavy ones.

The 45 and 40 GB values fit a 64 GB Mac. On a smaller one they do not: lower
`--resolution` and `--texture-size` first, and set limits that leave the system
room. The trellis2mlx README reports a finished run on a 16 GB machine.

Why the 161 GB run happened: trimesh `split()` on a raw character mesh made
59,187 pieces and copied two 4096 textures (about 112 MB) into each one.
`body_count` gives the same number without copies.

When a job is stopped (exit 137), in this order:

1. Read the guard's `STOPPED:` line. It names the largest process and its size.
2. Decide. A bug (memory climbs with no end, per-piece work, all-pairs work)
   gets fixed, not given more memory. A job that really needs more goes on.
3. For a real need, raise `--max-gb` on that one command only (for example
   `--max-gb 30`), after closing Roblox Studio, browsers and other heavy apps.
   Never go above 45 on a 64 GB Mac without asking the user. Never edit the
   defaults to get one job through.

Exit 75 means the job did not start (low memory, lock busy, or footprint
unreadable). Free memory, or add `--wait <seconds>`.

Cheaper than raising the limit: work on a reduced copy; drop textures before
measuring; use smaller textures while working; lower the generator's
`--resolution` or `--texture-size` (this costs quality, so show the user a
side-by-side first); build large scenes in pieces.

## Procedure

### Phase 1: check the generator and its weights

1. Confirm that `$TRELLIS_DIR` exists. If not, ask before installing: the
   weights are a large download.

   ```bash
   git clone https://github.com/lyonsno/trellis2mlx.git "$TRELLIS_DIR"
   cd "$TRELLIS_DIR" && uv venv .venv --python 3.11 && uv pip install -e .
   uv pip install pymeshlab   # needed by this skill's scripts
   ```

2. Download the Hugging Face weights. Files that are already cached are skipped.
   The last model is gated: the user must first accept Meta's licence on
   [its page](https://huggingface.co/facebook/dinov3-vitl16-pretrain-lvd1689m)
   and sign in with the first command, or set `HF_TOKEN`.

   ```bash
   "$TRELLIS_DIR/.venv/bin/hf" auth login   # the user runs this one
   "$TRELLIS_DIR/.venv/bin/hf" download microsoft/TRELLIS.2-4B
   "$TRELLIS_DIR/.venv/bin/hf" download microsoft/TRELLIS-image-large
   "$TRELLIS_DIR/.venv/bin/hf" download facebook/dinov3-vitl16-pretrain-lvd1689m
   ```

3. If a download fails with 401, 403 or a gated-access error, stop and give the
   user the `auth login` command above. Never retry blindly or work around it.

### Phase 2: get the picture, then stop for approval

1. Pick the template for the asset type in
   [prompt-templates.md](references/prompt-templates.md).
2. Make the picture with the `game-asset-ref` skill if it is installed. If not,
   ask the user for a picture, or use an image tool they approve. Picture
   services usually charge: show the balance and the estimate, and ask before a
   paid call. Save it as `$WORK_DIR/<asset>_ref.png`.
3. Open the image and go through the checklist at the end of the templates file.
   Compare it with the user's source photo or written brief. If there is
   neither, ask for one.
4. **First review gate.** A person approves the picture. Show it next to the
   source and stop until they do.

### Phase 3: generate the mesh

Use a 2048 texture. Finished models usually bake down to 1024 anyway. Run only
one `generate.py` at a time.

```bash
cd "$TRELLIS_DIR" && mg --exclusive trellis --max-gb 45 --need-free-gb 40 -- env PYTHONPATH=. .venv/bin/python generate.py \
  --image "$WORK_DIR/<asset>_ref.png" \
  --output "$WORK_DIR/<asset>_raw.glb" \
  --seed 42 --resolution 768 --steps 12 \
  --target-faces 500000 --texture-size 2048 \
  --simplify-first --no-hole-fill --repair-exterior-surface --keep-largest \
  --save-checkpoints "checkpoints/<asset>-01"
```

`--keep-largest` drops every piece except the biggest. Leave it out when the
object really has separate parts.

To try another triangle budget or texture size, do not run inference again.
Repeat the command with `--resume "checkpoints/<asset>-01"` in place of
`--image`, `--seed`, `--resolution`, `--steps` and `--save-checkpoints`.

Then write the PNG maps and a PNG-textured GLB that the next scripts read. This
runs locally and uses no network. It also raises roughness and lowers stray
metalness, which keeps skin and cloth from looking like wet plastic.

```bash
mg -- "$PY" "$SKILL_DIR/scripts/convert_glb_textures.py" "$WORK_DIR/<asset>_raw.glb"
```

### Phase 4: clean up the mesh

Look before you decide that a model is wrong: the side profile, the back, holes
and loose shards, the face, and separate moving parts such as wheels and limbs.
One generated face came to a point like a beak, and only the side view showed it.

**Route A, full detail (Stage 3.5).** Keeps the original UVs and texture.

```bash
mg -- "$PY" "$SKILL_DIR/scripts/refine_i23d_mesh.py" \
  --input-glb "$WORK_DIR/<asset>_raw_png.glb" \
  --basecolor-png "$WORK_DIR/<asset>_raw_basecolor.png" \
  --output-obj "$WORK_DIR/<asset>_refined.obj" \
  --asset-type humanoid --target-faces 29000
```

- `--asset-type` is `humanoid`, `quadruped` or `prop`. The humanoid zones are
  fixed fractions of body height, tuned on clothed A-pose characters. Check the
  face, arms and hem closely on unusual proportions.
- For humanoids it removes hidden inner layers of clothing. Add
  `--no-cull-hidden-outfit` for a simple single-shell mesh.
- 29,000 triangles is over the limit for one Roblox mesh. On export the Blender
  helper splits such a humanoid into `_Body` and `_Outfit` parts, about 13,800
  and 15,200 triangles in one build. It never splits a quadruped or a prop, so
  give those `--target-faces 19500` or less for Roblox.
- Humanoid zones have minimum budgets of their own, so a dense humanoid stays
  near 16,000 triangles however low the target is. In one test a target of 5,000
  gave 11,846. The script prints a warning when the result is over the target.
  Use Route B for low budgets.

**Eyes that look upward (Stage 3.6).** Run this only when the face render shows it.

```bash
mg -- "$PY" "$SKILL_DIR/scripts/fix_i23d_gaze.py" --mode humanoid \
  --obj "$WORK_DIR/<asset>_refined.obj" --basecolor-png "$WORK_DIR/<asset>_raw_basecolor.png" \
  --ref-png "$WORK_DIR/<asset>_ref.png" --output-png "$WORK_DIR/<asset>_gaze_basecolor.png"
```

The default eye positions fit a 768x1024 front A-pose sheet. For another framing
measure the eyes and pass `--ref-eye-y`, `--ref-eye-left-x` and
`--ref-eye-right-x`. If the head in the OBJ is not between 0.28 and 0.50 units
high, pass its range with `--head-y`. `--mode quadruped` paints new eyes instead: set the colour
with `--iris-rgb` and the search area with `--socket-y` and `--socket-z`.

**Route B, low budgets.** Builds a closed shell, reduces it two ways, keeps the
closer one, and bakes the look onto fresh UVs. It starts Blender itself.

```bash
mg --max-gb 16 -- "$PY" "$SKILL_DIR/scripts/reduce_and_bake.py" "$WORK_DIR/<asset>_raw_png.glb" \
  --out-dir "$WORK_DIR/<asset>_low" --name <asset> \
  --target-faces 6000 3000 1500 --texture-size 1024 --rotate-z <degrees> --length <studs>
```

`--rotate-z` turns the front towards -Y. `--length` sets the size along Y, and 0
keeps the size.

The converter and both mesh scripts stop when an output file already exists.
Check that nobody has edited it, the `.blend` above all, before you add
`--force`, or write to a new folder instead.

### Phase 5: finish in Blender

Run these through the Blender MCP server with
[blender_refine_template.py](scripts/blender_refine_template.py). For Route A,
`finish_refined_obj_for_roblox` covers steps 2 and 3, makes front and close-up
renders, and exports when you pass `export_roblox_fbx`. Leave that argument out
until the model is approved. Pass `asset_type="humanoid"` for a humanoid: only
then does the export split body and outfit. The default is `"prop"`, one mesh.

1. **Clear the scene safely.** The helpers remove every object in the open file.
   They refuse when Blender reports unsaved changes. Save the user's work first.
   Pass `allow_unsaved=True` only when that save is confirmed, when the user
   agrees, or when the scene holds nothing but this skill's own output. The flag
   is not exact: after a save made by a background script it stayed set. So look
   at the scene as well. Never call
   `bpy.ops.wm.read_factory_settings()` in a live MCP session: it unloads the
   add-on that keeps the connection.
2. **Import and normalize.** Weld the split vertices, centre X and Y on 0, put
   the feet at Z = 0 and scale uniformly (1.70 m in the studio scene, 5.52 studs
   for an R15 humanoid). Apply the transforms, then a weighted normal modifier.
3. **Calm the materials.** Metallic near 0 on skin, cloth, fur and wood;
   specular level at most 0.36; roughness at least 0.48 on organic surfaces.
4. **Render and look.** Render the full body from the front, both sides and the
   back, plus a close-up of the face. Open every image. If something is still
   wrong, edit by hand and keep as much of the generated shape and colour as
   possible.
   **Second review gate.** A person approves the model. Show every render and
   stop until they do.
5. **Export.** Write an FBX with `add_leaf_bones=False`, `bake_anim=False`,
   `path_mode='COPY'` and `embed_textures=True`. Keep the textures within the
   engine's size limit.
6. **Rig, then import.** Rig characters and mounts before import with the
   `game-asset-rig` skill. If it is not installed, use Roblox Studio's avatar
   setup or your own rig. Upload only when the user asks, through the Roblox
   Studio MCP server if it is connected, or by hand.

## Constraints

- Never run a heavy job without `memguard.py`, and never run two at once.
- Never start Phase 3 before a person has approved the picture, or export
  before a person has approved the model.
- Never print, store or commit a Hugging Face token.
- Never use `--force` or `allow_unsaved=True` on files or scenes the user may
  have edited without asking.
- Report measured triangle counts and memory peaks, not the requested values.
- The weights keep their own licences. Read the DINOv3 terms and the notes in
  the trellis2mlx licence file before shipping a commercial asset.

## Output

- `<asset>_ref.png`, the approved picture.
- `<asset>_raw.glb`, its PNG maps, and the checkpoint folder.
- The refined OBJ, or one low-budget `.glb`, `.blend` and map set per triangle
  budget with a JSON report.
- The renders that were reviewed, and the exported FBX.
- A short record in the project's asset list: name, picture, checkpoint, seed,
  settings, final triangle count, peak memory, and the engine asset ID if it was
  uploaded.

## Worked example

This example is invented. It shows the shape of a report, not a result.

A user asks for a local model of a knight. The picture shows the shield fused
to the arm, so it is made again without the shield, and the user approves the
second one. Generation peaks at 31 GB under the 45 GB limit. The side view looks
right, but the face render shows the eyes looking up, so Stage 3.6 runs once.

> `knight`: 28,940 triangles, to be exported as Body (13,700) and Outfit
> (15,240). Seed 42, resolution 768, texture 2048, peak 31 GB. Eyes repaired in
> the texture. Open point: the left boot has a small dent, visible only from
> behind. Five renders attached. I have not exported yet. Do you approve the model?

The shield becomes its own prop through Route B.

## Credits

The scripts here build on these projects, which are installed separately.

- [trellis2mlx](https://github.com/lyonsno/trellis2mlx) by Noah Lyons (MIT for
  the porting code), an [MLX](https://github.com/ml-explore/mlx) port of TRELLIS.2.
- [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) by Microsoft (MIT).
- [DINOv3](https://github.com/facebookresearch/dinov3) by Meta AI (DINOv3 License, gated weights).
- [PyMeshLab](https://github.com/cnr-isti-vclab/PyMeshLab) by the Visual
  Computing Lab of CNR-ISTI (GPL-3.0).
- [libigl's Python bindings](https://github.com/libigl/libigl-python-bindings)
  by Alec Jacobson (MPL-2.0). Their separate `copyleft` modules are GPL; the
  scripts here do not use them.
- [trimesh](https://github.com/mikedh/trimesh) by Michael Dawson-Haggerty (MIT).
- [Blender](https://www.blender.org) by the Blender Foundation (GPL-3.0-or-later).

`refine_i23d_mesh.py` and `reduce_and_bake.py` import PyMeshLab, which is
GPL-3.0. Running them for your own work adds no duty, and the licence does not
claim the models you make. If you pass the scripts on together with PyMeshLab,
for example inside an app or a container image, expect to license that
combination under GPL-3.0 and to offer its source. This is a summary, not legal
advice.
