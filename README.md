# petpack

Turn an image into a desktop pet: a Codex/petdex `1536x1872` spritesheet plus `pet.json`.

One dependency (Pillow). No ImageMagick, no image API, no agent runtime required.

```bash
python3 petpack.py micro cat.png -o out/mochi --name "Mochi" --despill
python3 petpack.py verify out/mochi
cp -R out/mochi "${CODEX_HOME:-$HOME/.codex}/pets/"
```

That is the whole thing: one image in, an installable pet out, no model calls.

## Why

The existing pet builders (`openai/skills` `hatch-pet` and its ports) are good, but
they're welded to one agent runtime and one image tool, and a single pet can eat a
large slice of a weekly quota. petpack is just the deterministic half — the atlas
geometry, the chroma key, the frame contract, the validator — so you can drive it
from any model, any agent, or from nothing at all.

## Install

```bash
git clone https://github.com/<you>/petpack.git
cd petpack
pip install pillow
```

Python 3.9+.

## Commands

| command | does |
|:--|:--|
| `rig PLAN.json -o DIR` | cutout rig: real per-joint motion from one flat image |
| `micro IMAGE -o DIR` | one image → all 9 rows via whole-body micro-transforms |
| `pack FRAMES_DIR -o DIR` | your own per-state frames → sheet |
| `cell IMAGE -o cell.png` | one normalized 192×208 transparent cell |
| `grid CELL.png -o grid.png` | upscaled cell with a coordinate grid, to read part boxes off |
| `verify DIR` | check geometry, row occupancy, `pet.json` fields |

Shared image options: `--key` (chroma key color, default `#FF00FF`; `none`; or
`flood` to flood in from the corners when subject and background are close in
color), `--fuzz` (tolerance %, default 18), `--despill` (kill the colored fringe),
`--isolate` (keep only the largest blob — drops contact-sheet neighbours and index
numbers), `--crop x0,y0,x1,y1`, `--fit` (fraction of the cell the subject fills,
default 0.90).

### Identify before you animate

A watermelon does not fly. Decide what the subject *is* — one body or a rider on a
mount, which way it faces, which parts articulate and which are rigid — and only
then decide what each of the nine states means for that anatomy. A mounted knight
cannot wave an arm welded to a shield; its `waving` is the horse rearing. The
`SKILL.md` in this repo walks an agent through that pass before any pixels move.

Pet options: `--name`, `--id`, `--desc`, `--format webp|png`.

### `rig` — real joints, still zero model calls

Name the parts that stick out into empty space, give each a box and a pivot on its
joint, and key the nine rows as per-part rotations. `grid` prints the cell with
coordinates so you can read boxes off it.

```json
{
  "cell": "cell.png",
  "parts": {"tail": {"box": [152, 94, 188, 184], "pivot": [154, 98]}},
  "states": {
    "idle": [{}, {"body": {"dy": -1}, "tail": {"rot": 2}}],
    "running-right": "mirror:running-left"
  }
}
```

The part rectangle is erased and redrawn transformed, so boxes must be tight, the
pivot must sit on the joint, and angles want to stay near ±4-6°. Limbs that cross
other geometry — a sword over the legs — cannot be cut cleanly; move the body
instead. Full rules in `SKILL.md`.

### `micro` — one image, zero model calls

Cuts the background, normalizes to a cell, then synthesizes all nine rows with
per-state transforms: breathing bob for `idle`, a stride shift for `running-right`,
a mirrored copy for `running-left`, a lean for `waving`, a vertical arc for
`jumping`, a droop for `failed`, a head tilt for `waiting` and `review`. Rotation
pivots at the feet, not the image center, so tilts read as posture instead of spin.

Motion is blink/bob/tilt level. It will not invent a new pose — for that, use `pack`.

### `pack` — bring your own frames

```
frames/
  idle-01.png … idle-06.png          # or  frames/idle/01.png …
  running-right-01.png … -08.png
  waving-01.png … -04.png
  ...
```

Both flat (`state-01.png`) and nested (`state/01.png`) layouts work. `running-left`
may be omitted and is mirrored from `running-right`. Rows shorter than the contract
are cycle-padded and warned about.

## Format

Verified against `openai/skills` `hatch-pet` and the petdex spec.

```
sheet  1536 x 1872, transparent
cell   192 x 208, 8 columns x 9 rows
rows   idle, running-right, running-left, waving, jumping,
       failed, waiting, running, review
```

Frames the renderer plays per row: `6, 8, 8, 4, 5, 8, 6, 6, 6`. Remaining columns
are cycle-padded so a renderer that walks all 8 still loops cleanly.

```json
{
  "id": "mochi",
  "displayName": "Mochi",
  "description": "Mochi, a desktop pet.",
  "spritesheetPath": "spritesheet.webp"
}
```

Install to `${CODEX_HOME:-$HOME/.codex}/pets/<id>/`.

## Using a model for real poses

`SKILL.md` in this repo is an agent skill (drop it in a Claude Code or Codex skills
directory) with the identity-lock workflow, a row prompt template that survives most
image models, and the failure list. Short version:

1. Write one identity paragraph and quote it verbatim in every later prompt.
2. Generate one canonical base frame on flat `#FF00FF`; use *that* as the reference
   for every row, not the user's original.
3. One generation call per row. A single 9-grid call comes back misaligned.
4. `pack` the frames, then `verify`.

API keys come from your environment. Nothing in this repo reads or stores one.

## Credits

Format and state contract from [openai/skills `hatch-pet`](https://github.com/openai/skills/tree/main/skills/.curated/hatch-pet)
and [petdex](https://github.com/crafter-station/petdex). This repo reimplements the
packing half in dependency-light Python; it is not affiliated with either project.

MIT.
