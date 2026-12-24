---
name: game-asset-rig
description: "Rig and animate a cleaned 3D character, mount or moving prop: Roblox R15 avatar setup, Motor6D assemblies, Blender weight painting, and motion from motion capture, reference video or keyframes. Works on a mesh from any generator or modeller. Use when a finished mesh needs joints, skin weights or an animation, or when limbs bend or deform wrongly. Do not use for generating or cleaning up the mesh itself (local-game-asset-ref, tripo-game-asset-ref), or for static props that never move."
metadata:
  skillport:
    repos:
      - all
    category: game-development
    tags:
      - rigging
      - animation
      - blender
      - roblox
    lastReviewed: "2026-12-24"
  requires-env: "TRIPO_API_KEY (optional)"
  requires-services: "Tripo (paid, optional)"
  requires-mcp: "blender; Roblox_Studio (optional)"
  requires-tools: "blender"
---

# Rig a game asset

Rigging starts from a cleaned mesh. Where the mesh came from makes no
difference, so the same steps serve local, hosted and hand-made models.

## Procedure

### 1. Check the mesh

1. X and Y are centred on the origin, the feet are at Z = 0, and the scale is
   uniform (1.70 m in Blender, or 5.52 studs for an R15 humanoid).
2. Compare it with the reference pose. A humanoid needs gaps between arms and
   torso and between the legs. No geometry may intersect at a joint.
3. If either check fails, repair the mesh before adding any bones. Weights
   painted on a broken mesh have to be painted again.

### 2. Choose one rig

| Asset | Rig |
| --- | --- |
| Standard Roblox humanoid | R15, through `auto_setup_avatar` on the Roblox Studio MCP server |
| Rigid parts, vehicles, custom hierarchies | Separate parts joined with `Motor6D`; six parts for a blocky humanoid |
| Creatures, other engines, or full control before export | Armature and weight painting in Blender |

If the Roblox Studio MCP server is not connected, use Studio's own avatar setup
or rig in Blender.

**In Blender:** import the cleaned mesh and apply a weighted normal modifier.
Add the armature and paint the weights through the Blender MCP server. Use a
KD-tree for distance work, because an all-pairs array on a raw mesh can exhaust
memory. Keep at most 4 bones per vertex for Roblox. Export an FBX with
`mesh_smooth_type='FACE'` and `add_leaf_bones=False`. Set `bake_anim=False` for a
rig without clips, and `True` when the file must carry the animation.

### 3. Choose where the motion comes from

- **Keyframes.** Block simple loops such as idle and walk in Studio or Blender.
- **Reference video.** Film the action, for example a dodge roll. Have a model
  that can read video describe the timing and poses, and turn them into
  keyframes. Ask before sending a recording of a person to an outside service.
- **Motion capture.** Record a full-body suit and retarget onto the skeleton.
- **Tripo auto rig (paid, Tripo meshes only).** It needs the
  `tripo-game-asset-ref` skill; if that is not installed, use another source.
  Run its free rig check first. Then show the balance and the estimate, ask, and
  set a credit limit on every paid call. Before keeping the result, count the
  bones, check the limit of 4 bones per vertex, and re-key any preset clip that
  does not fit the character. In one trial it returned 78 bones, fingers and
  eyes included, and an ordinary upright walk. A custom 16-bone rig suited that
  stylized character better.

### 4. Test it in motion

1. Bend each joint to the largest angle the animation uses. Look for collapsing
   elbows, tearing seams and vertices that follow the wrong bone.
2. Play the clips in the engine with a short test script. In Roblox use a solo
   play test. A clip that looks right in Blender does not prove the import.
3. Check that feet stay planted and that loops have no visible jump.
4. A person approves the moving result. Show it and stop until they do.

## Constraints

- Rig before importing into the game's shared character or world folders.
- Use one live Blender session and one Studio session at a time, and never
  close or clear a session with unsaved work in it.
- Never make a paid call without showing its estimate and getting a yes.
- Never call a rig finished from a still image.

## Output

- The rigged asset, as a Blender file, FBX or Studio model.
- One named animation clip per action.
- A line in the project's asset list: rig type, bone count, most bones per
  vertex, source of each animation, and what was tested in the engine.

## Worked example

This example is invented. A lizard mount comes as a clean mesh with four
separate legs. R15 does not fit four legs, so it gets a Blender armature with 18
bones and at most 4 bones per vertex. At a full stride the belly follows a front
leg. The upper leg bone still has weight there, so those weights go back to the
spine and the stride is tested again.

> `lizard_mount`: Blender rig, 18 bones, at most 4 per vertex. Idle and walk
> keyed by hand. Bend test passed after one weight fix. Play test: feet hold, no
> jump in the loop. Not tested: a rider on its back. Do you approve the motion?
