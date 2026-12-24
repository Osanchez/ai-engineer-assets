---
name: game-asset-router
description: "Choose the right pipeline for a game asset request and hand it to one matching skill: reference picture, 3D model, sound, or rig and animation. Settles the paid or local 3D route once per project, checks that the chosen skill is installed and records the decision. Use when someone asks for a new game asset without naming a pipeline, or when one request mixes models, sounds and animation. Do not use when the user already named the skill or tool to run, for gameplay code or level design, or to generate anything itself."
metadata:
  skillport:
    category: game-development
    tags:
      - game-assets
      - routing
      - 3d-models
      - workflow
    repos: all
    lastReviewed: "2026-12-24"
---

# Game asset router

Decide where a request goes, say why, and hand it over. This skill generates
nothing and spends nothing. It needs no keys itself, but the skills it names
declare their own.

## Procedure

1. **Split the request.** List each deliverable on its own line. "A guard who
   growls" is a model, a rig and a sound.
2. **Read the project's rules.** Look for a recorded 3D route, engine limits,
   and tone and age rules. A recorded choice settles the route.
3. **Pick one skill per deliverable** from the routing table. Ask one short
   question only when the answer changes the route, such as "Is this for
   Roblox, or a high-detail model for another engine?"
4. **Check that the skill is installed.** If not, follow Missing skills below.
5. **Order the work.** An approved reference picture comes before the model,
   and the model before the rig. Sounds can run alongside.
6. **Hand over and record.** Pass on the brief, limits and approved inputs. Add
   the route and reason to the project's asset list.

## Routing table

| Request | Skill |
| --- | --- |
| Reference picture only | `game-asset-ref` |
| 3D model within a game's triangle budget, paid route | `tripo-game-asset-ref` |
| High-detail 3D model beyond those budgets, paid route | `aaa-game-asset-ref` |
| 3D model, local route | `local-game-asset-ref` |
| New sound effect, voice line or music | `game-asset-audio` |
| Existing recording to level and turn into variants | `foley` |
| Rig, skinning, animation or motion capture | `game-asset-rig` |

## Paid or local 3D

The project makes this choice. Offer both routes the first time, then record
the answer so nobody has to ask again.

| Route | Suits | Costs |
| --- | --- | --- |
| Paid (Tripo) | No strong local machine, or a model needed soon | Credits for each model; the picture is uploaded |
| Local | Pictures that must stay on the machine, or many trials | Disk space, memory and time on a capable machine |

If the chosen route cannot run because of a missing key, a low balance, an
outage or too little memory, stop and say so. Offer the other route and wait
for an answer.

## Missing skills

The skills above are separate installs. If one is missing, name it and what it
would do, then offer three options: install it, use a tool the project already
has, or leave that deliverable out. Continue with the others. Do not imitate
the missing skill from memory, because its cost checks and approval steps
would be lost.

## Constraints

- Never switch between paid and local without the person's agreement.
- Never start a paid call here. The chosen skill shows the balance and the
  estimate, and asks first by default.
- Never skip an approval step to keep a chain moving. A person approves
  pictures and models by eye, and sounds by ear.
- Hand each deliverable to one skill. A 3D skill must not call another 3D
  skill's generator.
- Try the generator before editing by hand in Blender. Edit only what is still
  wrong in the result.

## Output

Return one row per deliverable: request, skill, reason, inputs still needed,
and whether the skill is installed. Then name the first step and any question
that blocks it. The same rows go in the project's asset list.

## Worked example

This example is invented. The request is "Add a stone guard to our Roblox game.
It should stomp and growl." The project has no recorded 3D route.

The router asks one question: "Paid Tripo credits, or a slower local run?" The
person picks paid, and the router records it.

| Deliverable | Skill | Reason | Installed | Waiting for |
| --- | --- | --- | --- | --- |
| Reference picture | `game-asset-ref` | The model starts from an approved picture | Yes | A source photo |
| Guard model | `tripo-game-asset-ref` | Roblox budget, paid route | Yes | Approved picture |
| Stomp animation | `game-asset-rig` | Needs a rig | No | Install, or leave out |
| Stomp and growl | `game-asset-audio` | New sounds | Yes | Tone rules |

The first step is the reference picture. The missing rig skill is reported at
once, so the person can decide while the picture is being made.
