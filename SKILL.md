---
name: petpack
description: Turn one reference image into a Codex/petdex desktop pet — 9-state 1536x1872 spritesheet + pet.json. Backend-agnostic (any image model, or zero models at all). Use when the user says make a desktop pet, 做桌宠, 一张图做宠物, spritesheet, sprite sheet, hatch pet, codex pet, petdex, 表情包动作套图.
---

# petpack — image → desktop pet

Builds the atlas. Does **not** ship an image model — you bring one, or use none.

`petpack.py` ships next to this file; invoke it as `python3 <this-skill-dir>/petpack.py`.
Needs Pillow only (`pip install pillow`).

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
| 3 | waving | 4 | pose only, no motion arcs |
| 4 | jumping | 5 | body position only, no shadow |
| 5 | failed | 8 | distressed pose |
| 6 | waiting | 6 | expectant, distinct from idle |
| 7 | running | 6 | working/processing, not foot-running |
| 8 | review | 6 | lean / head tilt, no new props |

## Pick a tier

| tier | cost | time | when |
|:--|:--|:--|:--|
| **C micro** | 1 image | ~5 min | want it today; blink/bob/tilt level motion is fine |
| **B rows** | 10 images | ~30 min | real per-state poses, any image API |
| **A agent** | 60% of a weekly Codex quota | ~1 h | you already pay for it and want it hands-off |

Default to **C**, upgrade only if the user asks for real poses.

### Tier C — one image, zero model calls

```bash
python3 petpack.py micro pet.png -o out/mochi --name "Mochi" --despill
python3 petpack.py verify out/mochi
```

Input wants: single subject, whole outline in frame, plain background.
Already-transparent PNG → add `--key none`. Otherwise it cuts the chroma key
(default magenta `#FF00FF`, `--fuzz 18`, raise to ~25 if fringe survives).

### Tier B — generate 9 rows, then pack

1. **Identity pass.** Look at the reference, write one paragraph: species, body
   plan, palette hex, signature markings, personality. Everything downstream
   quotes this paragraph verbatim.
2. **Canonical base.** Generate one full-body neutral standing frame on a flat
   `#FF00FF` background. This image becomes the reference input for every later
   call — not the user's original.
3. **One call per row, never a 9-grid.** Grids come back misaligned. Ask for a
   horizontal strip of N frames, or N separate images.
4. Save as `frames/<state>-01.png` … or `frames/<state>/01.png`, then:

```bash
python3 petpack.py pack frames -o out/mochi --name "Mochi" --despill
python3 petpack.py verify out/mochi
```

`running-left` may be omitted — it is mirrored from `running-right` automatically.

**Row prompt template** (works on Seedream / Nano Banana / gpt-image / Flux):

> Reference image is the canonical character. Same character, now <state action>.
> Keep face, proportions, palette and signature markings identical to the reference.
> Full body, centered, flat #FF00FF background, no shadow, no text, no border,
> no extra props. Reproduce the reference faithfully — do not simplify into a
> sketch or flat icon. Output N frames of this one motion, left to right.

**Backend wiring** — key comes from the environment, never from a file in the repo:

```bash
# example: Seedream via MCP
claude mcp add seedream --env ARK_API_KEY="$ARK_API_KEY" -- uvx seedream-image-mcp
```

Any image backend works — the contract is only "PNG or magenta-background image
of the right subject". Rough per-image cost at time of writing: Seedream ≈ 0.2-0.3
CNY, Gemini image ≈ 0.5 CNY, GPT image ≈ 1.5 CNY. Re-check before quoting.

### Tier A — hand it to an agent skill

`openai/skills` ships `hatch-pet`, which drives the whole run inside Codex using
its own image tool. Install it there, restart, attach the image. It burns a large
slice of a weekly quota per pet. Fix by asking for one state to be regenerated
("only redo waiting") — never a full rerun.

## Gotchas (all cost real time)

- Model returns JPG → no alpha. Demand PNG, or key the magenta out.
- One 9-grid call → misaligned cells. One call per row. Always.
- Model "helpfully" simplifies the character into a sketch → pin it with
  "reproduce faithfully, do not simplify".
- Magenta rim after keying → `--despill`, and push `--fuzz` toward 25.
- Six fingers / melted face → regenerate that one frame, not the row.
- Pet touching the cell edge → lower `--fit` (default 0.90) so rotation and the
  jump arc have headroom.

## Verify before shipping

`petpack.py verify <dir>` checks sheet geometry, per-row occupancy against the
frame contract, and the four required `pet.json` fields. Non-zero exit on failure.
