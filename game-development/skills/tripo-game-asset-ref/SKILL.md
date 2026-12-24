---
name: tripo-game-asset-ref
description: "Turn one approved reference picture into a low-poly, game-ready 3D model with one paid Tripo P-series call at the asset's triangle limit, then check, finish in Blender and export. Use when a prop, vehicle, character, building or modular piece needs a real-time model for Roblox or a similar triangle budget. Do not use for high-detail or film-grade models, for making the 2D reference, for fully local generation, or without a Tripo API key and credit."
metadata:
  skillport:
    repos:
      - all
    category: game-development
    tags:
      - image-to-3d
      - tripo
      - low-poly
      - blender
      - roblox
    lastReviewed: "2026-12-24"
  requires-env: "TRIPO_API_KEY"
  requires-services: "Tripo (paid)"
  requires-mcp: "blender (optional); Roblox_Studio (optional)"
  requires-tools: "python3; blender"
---

# Tripo models for real-time budgets

Ask the generator for the triangle count the game needs, pay once, and spend the
remaining effort on checks. Iterate on the picture, which is cheap, never on the
mesh.

## Before you start

- Run commands from the project folder. `SKILL_DIR` below is this skill's folder.
  The scripts need only Python 3.9 or newer.
- `TRIPO_API_KEY` comes from the environment or the project's `.env` (readable
  only by you: `chmod 600 .env`). Never put it in a command, file or chat.
- API credit is separate from credits on the Tripo website; 1 credit is $0.01.
- Blender, through a Blender MCP server or in background mode (`blender -b`).
- The asset's triangle limit, texture size and real size from the project's
  asset list. If they are missing, ask.

## Procedure

1. **Get an approved picture.** Use the `game-asset-ref` skill. If it is not
   installed, ask for a PNG or JPEG of one whole object on plain white, evenly
   lit, 256 px or more and at most 20 MB. A person approves the picture; stop
   until they do.

2. **Choose the preset.** All use `--model P1-20260311`.

   | Kind | Typical triangle limit | Options | Final texture | Price |
   | --- | --- | --- | --- | --- |
   | Characters, enemies | 1,500-8,000 | `--texture --no-pbr` | 1024 colour | 50 credits |
   | Vehicles | 3,000-8,000 | `--texture --pbr` | 1024 PBR | 50 credits |
   | Hero props, buildings | 1,000-6,000 | `--texture`, `--pbr` only if the engine material uses it | 1024 | 50 credits |
   | Simple props, pickups | 200-1,200 | `--texture --no-pbr` | 256-512 | 50 credits |
   | Modular pieces on a shared trim sheet | 50-400 | `--no-texture` | trim sheet | 40 credits (not yet tried) |

   The project's own limit wins over the typical one. Prices are from
   [Tripo's price page](https://developers.tripo3d.ai/en/pricing), read
   2026-12-24; compare before paying.

3. **Show the balance and price, then ask.** Both commands are free:

   ```bash
   python3 "$SKILL_DIR/scripts/tripo.py" balance
   python3 "$SKILL_DIR/scripts/tripo.py" image-to-model \
     --image assets/refs/<slug>_ref_v1.png --model P1-20260311 \
     --face-limit <limit> --texture --no-pbr --max-credits 50 \
     --slug <slug> --out models/<slug>/tripo --dry-run
   ```

   Wait for a clear yes before the paid call, unless the project's own rules
   already allow it.

4. **Make one paid call** with the same command without `--dry-run`. The script
   refuses a price above `--max-credits` or the balance, sends the request once,
   and downloads the model and preview at once because Tripo deletes them after
   7 days. `<task_id>.task.json` keeps the options, seeds and credits. If only
   the download failed, run the free command the script prints:
   `tripo.py download <task_id> --out models/<slug>/tripo --slug <slug>`.

5. **Measure the raw GLB in Blender before any edit** and note the numbers:
   - triangles against the limit;
   - loose pieces, and open or non-manifold edges;
   - size and axes (results arrived 1 unit long, +Y up, front +X);
   - texture size (arrived at 2048);
   - `extensionsRequired`: Roblox rejected meshopt-compressed files, so import
     into Blender and export again;
   - the shape from every side, against the approved picture.

6. **Finish in Blender**, keeping the generated shape and colour.
   - Scale to the game's units and turn the front to the game's front.
   - Shrink textures to the asset's budget.
   - Vehicles: wheels arrive as separate pieces inside one mesh. Make each its
     own object with its origin at the wheel centre.
   - Characters: close open edges and join loose pieces before rigging. The
     `game-asset-rig` skill covers rigging; without it, agree on a skeleton first.
   - Modular pieces: exact size, matching joins, trim-sheet UVs.
   - Export FBX with embedded textures, or the format the engine wants.

7. **A person approves the model.** Show the picture, raw result, wireframe and
   finished model. Stop until they approve. Only then import into the engine,
   by hand or through its MCP server, and record the asset id in the project.

## Constraints

- One paid call per approved picture. If the shape is wrong, fix the picture and
  have it approved again.
- Never repeat a paid request blindly. On "OUTCOME UNKNOWN" (exit 2) look at
  `tripo.py status <task_id>` or the usage page in the Tripo console first.
- Stop and ask when the key is missing, the balance is too low, a call fails, or
  the result is over the limit or wrong in a way step 6 cannot fix. Never switch
  to another generator silently.
- Use P2 (`P2-20260801`, 110 credits textured) only when asked. In one trial it
  returned 3,139 triangles for a limit of 3,000 and had open edges.
- Run heavy mesh jobs one at a time and watch memory. `local-game-asset-ref`
  ships a `memguard.py` that stops a job at a memory limit; use it if installed.
- `tripo.py` can also auto-rig (25 credits) and retarget preset animations (10
  each). Both are paid, so step 3 applies to them too.

## Output

- The raw GLB, preview and `task.json`, kept unchanged.
- The finished `.blend` and the engine export.
- A note per asset: source, approved picture, task id, model version, seeds,
  triangle limit and result, credits charged, open faults, who approved.
- With `COSTS_LEDGER=<path>.jsonl` set, one ledger line per task with the credits
  Tripo reported. `costs.py report` totals it. Never log a guessed cost.

## Worked example

The two trial results are measured; the rest of this example is invented.

> "Make a delivery van, at most 3,000 triangles."

The picture is approved. The dry run shows 400 credits and a price of 50, and
the person says go. The model comes back with 2,946 triangles, closed and with no
holes, as a car did in one real trial (a character asked for at 1,800 came back
at 1,783). The four wheels are one mesh with the body, so they are split off and
their origins centred. The texture goes from 2048 to 1024. From behind, a door
handle is missing. That is small enough to add in Blender, so there is no second
call. The person approves the finished van, and it is exported as FBX.

## Related skills and credits

`aaa-game-asset-ref` handles high-detail models and `local-game-asset-ref`
generates on your own machine. If the one you need is not installed, say so and
stop. Generation is by [Tripo](https://www.tripo3d.ai)
([API documentation](https://developers.tripo3d.ai/en/docs)); finishing uses
[Blender](https://www.blender.org).
