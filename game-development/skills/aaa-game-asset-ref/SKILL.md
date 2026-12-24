---
name: aaa-game-asset-ref
description: "Produce a high-detail 3D asset from four approved side views with Tripo's multiview H-series: about 2.5 million triangles, 8K PBR textures, then part splitting, retopology and UVs in Blender and a render review. Use when someone explicitly asks for an AAA-grade, cinematic or close-up hero model and accepts the cost. Do not use for Roblox, mobile or other low triangle budgets, for quick drafts, or without a Tripo API key and credit."
metadata:
  skillport:
    repos:
      - all
    category: game-development
    tags:
      - image-to-3d
      - tripo
      - high-poly
      - pbr
      - blender
    lastReviewed: "2026-12-24"
  requires-env: "TRIPO_API_KEY"
  requires-services: "Tripo (paid)"
  requires-mcp: "blender"
  requires-tools: "blender"
---

# High-detail assets with Tripo

One front picture leaves the generator guessing the back. Four views that agree
with each other remove most of the guesswork, and they are the cheapest place to
fix a mistake.

## Before you start

- Confirm that the person wants high detail. For a real-time triangle budget use
  `tripo-game-asset-ref`; if it is not installed, say this route is the wrong one
  and stop.
- `TRIPO_API_KEY` in the environment or the project's `.env`. Never put it in a
  command, file or chat.
- A Blender MCP server registered as `blender`, with Blender open.
- A folder outside version control for raw meshes. They are large.

## Procedure

1. **Make the four views.** Front, back, left and right: straight on, same scale,
   same pose, white background, 10% margin, no shadows. Use the `game-asset-ref`
   skill with `--detail hero`, or `--detail full` for simple shapes, and state
   the view in each prompt. Its source photo, checks and retry limit apply. If it
   is not installed, ask the person for the views. Lay all four side by side:
   details that disagree between views become broken geometry.

2. **A person approves the four views together.** Stop until they do.

3. **Show the balance and price, then ask.** The balance is free to read with
   `tripo.py balance` from `tripo-game-asset-ref`, or in the Tripo console. On
   the [price page](https://developers.tripo3d.ai/en/pricing), read 2026-12-24,
   H3.5 multiview cost $0.40 with texture, plus $0.20 for 8K texture and $0.15
   for detailed geometry: $0.75, or 75 credits. Read the page again, because
   prices change. Wait for a clear yes, unless the project's own rules already
   allow it.

4. **Submit once.** Upload the views and send one request, following the
   [multiview documentation](https://developers.tripo3d.ai/en/docs/generation-multiview-to-model).
   `tripo.py` does not cover this endpoint. The documented settings are:

   | Field | Value |
   | --- | --- |
   | Endpoint | `POST https://openapi.tripo3d.ai/v3/generation/multiview-to-model` |
   | `inputs` | array of one-key objects: `[{"front": "<file token or URL>"}, {"left": "..."}, {"back": "..."}, {"right": "..."}]` |
   | `model` | `v3.5-20261108` |
   | `geometry_quality` | `detailed` (standard stops at 2,000,000 triangles) |
   | `face_limit` | about 2,500,000 |
   | `texture_quality` | `extreme` (8K), with PBR maps on |

   Save the task id as soon as it arrives. Polling the task is free and may be
   repeated; the request may not.

5. **Download at once.** Tripo deletes results after 7 days. Keep the raw file
   unchanged with its task id, options and charged credits. Look at
   `extensionsRequired`: some engines reject meshopt-compressed files, so plan
   to export again from Blender.

6. **Clean up in Blender.** Import a copy. Split moving parts such as wheels,
   limbs and accessories into objects. Retopologize where the mesh cannot deform
   or shade properly, then Smart UV Project and bake onto the new UVs. Apply a
   Weighted Normal modifier.

7. **Correct the materials.** On skin, cloth and other organic surfaces keep
   metallic near 0. As a starting point use roughness of at least 0.48 and a
   Specular IOR Level of at most 0.36, then compare with the source photo.

8. **Render for review.** One full three-point studio shot, one from behind, and
   close-ups of the face or main detail. Open the renders yourself first and fix
   what you can see.

9. **A person approves the model.** Show the renders beside the source. Stop
   until they approve.

## Constraints

- One paid call per approved set of views. To change the shape, change a view and
  have the set approved again.
- Never resend a request that timed out. Check the usage page in the Tripo
  console first; the task may exist and may be billed.
- If the key is missing or the balance is short, stop and ask. Never switch to a
  local or cheaper route silently.
- Run one heavy mesh job at a time and watch memory. `local-game-asset-ref` ships
  a `memguard.py` that stops a job at a memory limit; use it if installed.
- Never call trimesh `split()` on a textured mesh of this size; it can exhaust
  memory. Separate parts in Blender.

## Output

- The four approved views and their source.
- The raw GLB with its task record, and the cleaned `.blend` and export.
- The review renders.
- A short record: task id, settings, credits charged, triangle counts before and
  after, known faults, and who approved each step.

## Worked example

This example is invented.

> "I need an AAA-grade brass diving helmet for a close-up shot."

Four views are made. The left view shows three bolts on the collar and the right
view four, so the left one is made again before anyone pays for a mesh. The
person approves the set, sees 600 credits against a price of 75, and says go. The
raw mesh has 2.4 million triangles. In Blender the visor becomes its own object
so that it can open, and the collar is retopologized because its rim shades
badly. The close-up render shows brass that looks like plastic: the organic rule
in step 7 does not apply to metal, so metallic goes back up. The person approves
the second set of renders. One paid mesh call was made.

## Credits

Generation is by [Tripo](https://www.tripo3d.ai); cleanup uses
[Blender](https://www.blender.org). The memory warning concerns
[trimesh](https://trimesh.org).
