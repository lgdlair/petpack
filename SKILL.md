---
name: petpack
description: Turn one reference image into a Codex/petdex desktop pet — 9-state 1536x1872 spritesheet + pet.json. Identifies the subject and rigs its real joints before animating. Use when the user says make a desktop pet, 做桌宠, 一张图做宠物, spritesheet, sprite sheet, hatch pet, codex pet, petdex, 表情包动作套图.
---

# petpack — image → desktop pet

Builds the atlas. Does **not** ship an image model — you bring one, or use none.

`petpack.py` ships next to this file; invoke it as `python3 <this-skill-dir>/petpack.py`.
Needs Pillow only (`pip install pillow`).

## Phase 0 — identify the subject first. Never skip.

A watermelon does not fly. A bird does not gallop. Motion is a property of the
thing, so nothing moves until the thing is named. Look at the image and write
this out before touching a pixel:

1. **What is it** — species/object, and is it one body or a compound (rider on a
   mount, character holding a prop, a vehicle with a driver)?
2. **Which way does it face** — left, right, or front. This decides whether the
   art is `running-left` or `running-right`, and which one gets mirrored.
3. **Rigid vs articulated** — list the parts that can move (head, tail, limb,
   ear, cape, wing) and the parts that must never deform (plate armor, a shield
   face, a shell, a wheel rim).
4. **Plausible motions only** — a horse rears, a bird flaps, a slime squashes, a
   rock does nothing but tip. Write the list, and write the forbidden list too.
5. **Then map the 9 states onto that anatomy.** The state names are fixed; what
   satisfies them is not. A mounted knight cannot wave an arm that is welded to a
   shield — its `waving` is the horse rearing. A fish's `jumping` is a tail-flick
   arc. A lamp's `running` is a shade wobble.

Only after this do you choose a build tier.

## Atlas contract (do not improvise)

```
spritesheet: 1536x1872, cell 192x208, 8 cols x 9 rows, transparent
pet.json:    {"id","displayName","description","spritesheetPath"}
install to:  ${CODEX_HOME:-$HOME/.codex}/pets/<id>/
```

Row order is fixed. Frames listed are what the renderer plays; `petpack` cycle-pads
the rest of the row so any renderer loops cleanly.

| row | state | frames | intent |
|:--|:--|:--|:--|
| 0 | idle | 6 | breathing / blink, no gestures |
| 1 | running-right | 8 | drag right, no speed lines |
| 2 | running-left | 8 | mirror of row 1 is allowed |
| 3 | waving | 4 | greeting, in whatever way this body can greet |
| 4 | jumping | 5 | body position only, no shadow |
| 5 | failed | 8 | distressed pose |
| 6 | waiting | 6 | expectant, distinct from idle |
| 7 | running | 6 | working/processing, not foot-running |
| 8 | review | 6 | lean / head tilt, no new props |

## Pick a tier

| tier | cost | time | when |
|:--|:--|:--|:--|
| **rig** | 1 image | ~20 min | **default for anything with limbs** — real joints, no model calls |
| **micro** | 1 image | ~2 min | featureless blobs, orbs, mascots with no visible limbs |
| **pack** | 10 images | ~30 min | you want genuinely new poses from an image model |

`micro` applies one whole-body recipe regardless of subject. That is fine for a
slime and wrong for a horse — it is the fallback, not the default.

## Step 1 (all tiers) — cut a clean cell

```bash
python3 petpack.py cell art.png -o cell.png --key flood --fuzz 12 --isolate --crop 0,0,640,600 --fit 0.94
```

| situation | flag |
|:--|:--|
| flat magenta/green backdrop | `--key "#FF00FF"` (default), raise `--fuzz` to ~25 if a fringe survives, add `--despill` |
| pale subject on a pale sheet | `--key flood` — floods in from the corners and stops at the outline, where a global key would eat the subject |
| already transparent | `--key none` |
| contact sheet: index numbers, a neighbour's tail, stray limbs | `--isolate` keeps only the largest connected blob |
| black bars, margins, other subjects | `--crop x0,y0,x1,y1` first |

Leave headroom with `--fit` (default 0.90) — rotation and the jump arc need it.

## Step 2 — rig the joints

```bash
python3 petpack.py grid cell.png -o grid.png --scale 5   # read box coordinates off this
python3 petpack.py rig plan.json -o out/mypet
python3 petpack.py verify out/mypet
```

`plan.json`:

```json
{
  "name": "Sir Whitehoof",
  "id": "whitehoof",
  "description": "A white-armored knight on horseback.",
  "cell": "cell.png",
  "parts": {
    "head": {"box": [14, 52, 68, 102], "pivot": [66, 100]},
    "tail": {"box": [152, 94, 188, 184], "pivot": [154, 98]}
  },
  "states": {
    "idle": [{}, {"body": {"dy": -1}, "tail": {"rot": 2}}, "..."],
    "running-left": ["..."],
    "running-right": "mirror:running-left"
  }
}
```

- Coordinates are in **cell space** (192x208), read off the `grid` render.
- A frame maps part name → `{dx, dy, rot}`. `body` is reserved and transforms the
  whole cell (`dx, dy, rot, scale`); body rotation pivots at the feet.
- Any state may be `"mirror:<other-state>"`.
- Frame counts follow the contract table; short rows are cycle-padded with a warning.

### Box discipline — this is where cutout rigs fail

The part's rectangle is **erased** from the cell and redrawn transformed, so:

- **Tight box.** It must contain the limb and as little neighbouring body as
  possible. A generous box swings the torso along with the head.
- **Pivot on the joint**, not at the image center, and inside or on the box edge.
  A pivot outside the box swings the whole rectangle around a distant point and
  tears a visible white seam.
- **Keep angles small.** ±4-6° is invisible; ±20° opens a hole where the limb
  used to be. Amplitude comes from combining several parts plus `body`, not from
  one big rotation.
- **Only rig parts that stick out into empty space.** A tail, a head, a helmet, a
  cape, an ear — yes. A sword crossing the legs, an arm buried in a torso — no:
  erasing it punches a hole through whatever sits behind it. If a limb cannot be
  cut cleanly, express the motion through `body` instead, or generate real frames
  (`pack` tier).
- Check signs on one exaggerated test frame before writing all nine rows. PIL
  rotates counter-clockwise: with a pivot at the right of the box, `+` lifts the
  left end.

## Tier `pack` — bring your own frames

Save as `frames/<state>-01.png` … or `frames/<state>/01.png`, then:

```bash
python3 petpack.py pack frames -o out/mypet --key "#FF00FF" --despill
```

`running-left` may be omitted — it is mirrored from `running-right`.

**Generation rules that survive most image models:**

1. Write the Phase 0 identity paragraph and quote it verbatim in every prompt.
2. Generate one canonical base frame on flat `#FF00FF`, and use *that* as the
   reference image for every row — not the user's original.
3. One call per row. A single 9-grid call comes back misaligned, always.

> Reference image is the canonical character. Same character, now <state action>.
> Keep face, proportions, palette and signature markings identical to the reference.
> Full body, centered, flat #FF00FF background, no shadow, no text, no border,
> no extra props. Reproduce the reference faithfully — do not simplify into a
> sketch or flat icon. Output N frames of this one motion, left to right.

Keys come from the environment, never from a file in the repo:

```bash
claude mcp add seedream --env ARK_API_KEY="$ARK_API_KEY" -- uvx seedream-image-mcp
```

Rough per-image cost at time of writing: Seedream ≈ 0.2-0.3 CNY, Gemini image
≈ 0.5 CNY, GPT image ≈ 1.5 CNY. Re-check before quoting.

## Gotchas

- Model returns JPG → no alpha. Demand PNG, or key the background out.
- Model simplifies the character into a sketch → pin it with "reproduce faithfully".
- Six fingers / melted face → regenerate that one frame, not the row.
- A ground shadow left attached to the feet will fly with the body on `jumping`.
  Crop it out at cut time if it bothers you.
- Pet touching the cell edge → lower `--fit`.

## Verify before shipping

`petpack.py verify <dir>` checks sheet geometry, per-row occupancy against the
frame contract, and the four required `pet.json` fields. Non-zero exit on failure.
