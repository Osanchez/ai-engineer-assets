---
name: trace-input-lag
description: "Investigate a game action that feels late, inconsistent or ignored. Use when a player reports sluggish controls, a missed jump or a delayed response, and the team needs to separate input handling, simulation, rendering and animation. Do not use for general frame rate optimization, network latency between players, or tuning controls that already respond on time."
metadata:
  skillport:
    repos:
      - all
    category: engineering
    tags:
      - game-input
      - latency
      - debugging
    lastReviewed: "2026-12-24"
---

# Trace input lag

Start with one action the player can recognize. Ask what they see first when it
works. A jump may change velocity before the character's feet leave the floor.
Those two events answer different questions.

## Trace one press

1. Reproduce the symptom in the smallest representative scene. Preserve the
   build, input device, display settings, frame cap and simulation tick rate.
   Record which of these you cannot observe.
2. Give each press a sequence number. Carry it across queues and record the
   following events when the engine exposes them.

   | Event | What to record |
   | --- | --- |
   | Input received | Monotonic timestamp, action, device and press ID |
   | Action consumed | Tick ID, input age and any rule that blocked it |
   | State changed | First tick with the intended gameplay result |
   | Frame submitted | First frame showing the changed state |
   | Visible response | First visible screen change, if independently measured |

3. Use a common clock for intervals. When clocks differ, join by event ID and
   calibrate before subtracting timestamps. Frame submission alone cannot
   establish when pixels appeared. If you lack instrumentation, request the
   smallest missing trace or give the exact probe points.
4. Keep rejected and missing actions in the count. A missing consumption event
   could be a dropped press, an intentional game rule or a logging gap. Inspect
   the state machine before assigning cause.

## Separate the cases

- **Late consumption** — Check event polling, tick boundaries, queue depth and
  whether a short press begins and ends between samples.
- **Immediate consumption, late state change** — Trace cooldowns, input buffers,
  animation gates and state transitions.
- **Immediate state change, late visual feedback** — Compare the simulation
  state, interpolation, animation wind-up and submitted frames. Measure display
  delay separately if the equipment supports it.

Change one suspected cause. Replay the same action sequence with presses just
before and just after a tick. Test both a stable frame rate and the reported
slow condition. Use existing automated replay when available. Preserve intentional
gameplay rules such as attack recovery.

## Report

Give the earliest stage that accounts for the difference. Include a short
trace, the observation that could disprove your diagnosis, and a regression
check. For repeated trials, report the trial count, median and worst observed
delay plus missed actions. Label simulated traces clearly. Avoid treating
a single trial as a distribution.

## Constraints

- Never subtract timestamps from different clocks without calibrating them.
- Never claim screen latency from frame submission alone.
- Never drop rejected or missing presses from the count.
- Change one suspected cause at a time and leave intentional gameplay rules in
  place.

## Worked example

A hypothetical press arrives at 101 ms. Tick 7 consumes it at 117 ms. The
character's velocity changes on that tick, yet the first frame showing
movement is submitted at 167 ms. The measured delays are 16 ms to simulation
and 50 ms from simulation to submission. Inspect the animation pose and
interpolation first. An earlier frame with the new pose would shift attention
to the presentation path. No screen latency has been measured.
