#!/usr/bin/env python3
"""petpack - build Codex / petdex pet spritesheets from images.

Only dependency is Pillow. No ImageMagick, no model API, no agent runtime.

Atlas contract (verified against openai/skills hatch-pet and petdex):
    sheet 1536x1872, cell 192x208, 8 columns x 9 rows
    row order: idle, running-right, running-left, waving, jumping,
               failed, waiting, running, review

Subcommands:
    micro   one image  -> full 9-row sheet via deterministic micro-transforms
    pack    frame dir  -> full 9-row sheet
    cell    one image  -> single normalized 192x208 transparent cell
    verify  pet dir    -> check sheet geometry and per-row occupancy
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

try:
    from PIL import Image, ImageChops, ImageDraw
except ImportError:  # pragma: no cover
    sys.exit("needs Pillow:  pip install pillow")

CELL_W, CELL_H = 192, 208
COLS, ROWS = 8, 9
SHEET_W, SHEET_H = CELL_W * COLS, CELL_H * ROWS

# state name -> frames the Codex renderer plays for that row
STATES: list[tuple[str, int]] = [
    ("idle", 6),
    ("running-right", 8),
    ("running-left", 8),
    ("waving", 4),
    ("jumping", 5),
    ("failed", 8),
    ("waiting", 6),
    ("running", 6),
    ("review", 6),
]

# rotate around the feet, not the middle - reads as lean/tilt instead of spin
PIVOT = (CELL_W / 2, CELL_H * 0.92)

# per-frame (dx, dy, rotation_deg, scale). running-left is mirrored at build time.
MICRO: dict[str, list[tuple[int, int, float, float]]] = {
    "idle": [
        (0, 0, 0, 1.000), (0, -1, 0, 1.005), (0, -2, 0, 1.010),
        (0, -1, 0, 1.005), (0, 0, 0, 1.000), (0, 1, 0, 0.995),
    ],
    "running-right": [
        (2, 0, -2, 1.0), (4, -2, -3, 1.0), (6, -3, -2, 1.0), (4, -1, 0, 1.0),
        (2, 0, 2, 1.0), (0, -2, 3, 1.0), (-2, -3, 2, 1.0), (0, -1, 0, 1.0),
    ],
    "waving": [
        (0, 0, 0, 1.0), (0, -1, -5, 1.0), (0, -2, -7, 1.0), (0, -1, -4, 1.0),
    ],
    "jumping": [
        (0, 2, 0, 0.98), (0, -6, 0, 1.01), (0, -12, 0, 1.02),
        (0, -6, 0, 1.01), (0, 1, 0, 0.99),
    ],
    "failed": [
        (0, 1, 1, 0.995), (0, 2, 2, 0.990), (0, 3, 3, 0.985), (0, 4, 3, 0.980),
        (0, 4, 2, 0.980), (0, 3, 3, 0.985), (0, 3, 2, 0.985), (0, 2, 1, 0.990),
    ],
    "waiting": [
        (0, 0, 0, 1.0), (0, -1, 3, 1.0), (0, -1, 5, 1.0),
        (0, 0, 4, 1.0), (0, 0, 2, 1.0), (0, 0, -2, 1.0),
    ],
    "running": [
        (0, 0, 0, 1.000), (0, -2, -2, 1.005), (0, -3, 0, 1.010),
        (0, -2, 2, 1.005), (0, 0, 0, 1.000), (0, -1, -1, 1.005),
    ],
    "review": [
        (0, 0, 0, 1.00), (2, -1, -3, 1.01), (3, -2, -5, 1.02),
        (3, -2, -5, 1.02), (2, -1, -3, 1.01), (0, 0, 0, 1.00),
    ],
}

FRAME_RE_TMPL = r"^{state}[-_. ]?(\d*)\.(png|webp)$"


# ---------------------------------------------------------------- image utils

def parse_color(text: str):
    """'#FF00FF' -> rgb tuple. 'none' -> None. 'flood' -> "flood"."""
    if not text or text.lower() in ("none", "off"):
        return None
    if text.lower() in ("flood", "auto"):
        return "flood"
    h = text.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"bad color: {text}")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def chroma_key(img: Image.Image, key: tuple[int, int, int], fuzz: float,
               despill: bool) -> Image.Image:
    """Knock the key color out of the alpha channel. fuzz is percent 0-100."""
    img = img.convert("RGBA")
    r, g, b, a = img.split()
    tol = int(255 * fuzz / 100)
    chans = (r, g, b)
    diff = None
    for chan, kv in zip(chans, key):
        d = ImageChops.difference(chan, Image.new("L", img.size, kv))
        diff = d if diff is None else ImageChops.lighter(diff, d)
    mask = diff.point(lambda v: 0 if v <= tol else 255)  # type: ignore[union-attr]
    a = ImageChops.darker(a, mask)

    if despill:
        # clamp the key's dominant channels down to its weakest channel,
        # which kills the colored fringe left along the cut edge
        weak_idx = [i for i, v in enumerate(key) if v < 128]
        strong_idx = [i for i, v in enumerate(key) if v >= 128]
        if weak_idx and strong_idx:
            weak = chans[weak_idx[0]]
            for i in weak_idx[1:]:
                weak = ImageChops.lighter(weak, chans[i])
            chans = tuple(
                ImageChops.darker(c, weak) if i in strong_idx else c
                for i, c in enumerate(chans)
            )
    return Image.merge("RGBA", (*chans, a))


def flood_key(img: Image.Image, fuzz: float) -> Image.Image:
    """Cut the background by flooding in from the four corners.

    Use when subject and background are close in color (white pet on a white
    sheet) - a global color key would eat the subject, a flood stops at the
    subject's outline.
    """
    img = img.convert("RGBA")
    sentinel = (1, 254, 3)
    rgb = img.convert("RGB")
    w, h = rgb.size
    for xy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        ImageDraw.floodfill(rgb, xy, sentinel, thresh=255 * fuzz / 100)
    diff = None
    for chan, kv in zip(rgb.split(), sentinel):
        d = ImageChops.difference(chan, Image.new("L", (w, h), kv))
        diff = d if diff is None else ImageChops.lighter(diff, d)
    mask = diff.point(lambda v: 0 if v == 0 else 255)  # type: ignore[union-attr]
    r, g, b, a = img.split()
    return Image.merge("RGBA", (r, g, b, ImageChops.darker(a, mask)))


def largest_blob(img: Image.Image, min_alpha: int = 8) -> Image.Image:
    """Keep only the biggest connected opaque region.

    Reference art often arrives as a contact sheet - a neighbour's tail, an
    index number, a stray horn. Those are separate blobs; this drops them.
    """
    img = img.convert("RGBA")
    w, h = img.size
    px = list(img.getchannel("A").getdata())
    seen = bytearray(w * h)
    best: list[int] = []
    for start in range(w * h):
        if px[start] < min_alpha or seen[start]:
            continue
        stack, comp = [start], []
        seen[start] = 1
        while stack:
            i = stack.pop()
            comp.append(i)
            x, y = i % w, i // w
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < w and 0 <= ny < h:
                    j = ny * w + nx
                    if not seen[j] and px[j] >= min_alpha:
                        seen[j] = 1
                        stack.append(j)
        if len(comp) > len(best):
            best = comp
    keep = bytearray(w * h)
    for i in best:
        keep[i] = 255
    r, g, b, a = img.split()
    mask = Image.frombytes("L", (w, h), bytes(keep))
    return Image.merge("RGBA", (r, g, b, ImageChops.darker(a, mask)))


def fit_cell(img: Image.Image, fit: float) -> Image.Image:
    """Trim transparent border, scale to `fit` of the cell, center on transparent."""
    img = img.convert("RGBA")
    bbox = img.getchannel("A").getbbox()
    if bbox:
        img = img.crop(bbox)
    tw, th = max(1, int(CELL_W * fit)), max(1, int(CELL_H * fit))
    img.thumbnail((tw, th), Image.LANCZOS)
    canvas = Image.new("RGBA", (CELL_W, CELL_H), (0, 0, 0, 0))
    canvas.paste(img, ((CELL_W - img.width) // 2, (CELL_H - img.height) // 2))
    return canvas


def normalize(path: Path, key, fuzz: float, despill: bool, fit: float,
              isolate: bool = False, crop: tuple[int, int, int, int] | None = None
              ) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    if crop:
        img = img.crop(crop)
    if key == "flood":
        img = flood_key(img, fuzz)
    elif key is not None:
        img = chroma_key(img, key, fuzz, despill)
    if isolate:
        img = largest_blob(img)
    return fit_cell(img, fit)


def xform(cell: Image.Image, dx: int, dy: int, rot: float, scale: float) -> Image.Image:
    im = cell
    if scale != 1.0:
        w, h = max(1, int(CELL_W * scale)), max(1, int(CELL_H * scale))
        scaled = im.resize((w, h), Image.LANCZOS)
        im = Image.new("RGBA", (CELL_W, CELL_H), (0, 0, 0, 0))
        im.paste(scaled, ((CELL_W - w) // 2, (CELL_H - h) // 2))
    if rot:
        im = im.rotate(rot, resample=Image.BICUBIC, expand=False, center=PIVOT)
    if dx or dy:
        moved = Image.new("RGBA", (CELL_W, CELL_H), (0, 0, 0, 0))
        moved.paste(im, (dx, dy))
        im = moved
    return im


# ---------------------------------------------------------------- sheet build

def build_sheet(rows: dict[str, list[Image.Image]]) -> Image.Image:
    """rows: state -> frames. Short rows are cycle-padded so any renderer loops."""
    sheet = Image.new("RGBA", (SHEET_W, SHEET_H), (0, 0, 0, 0))
    for ri, (state, _) in enumerate(STATES):
        frames = rows[state]
        for ci in range(COLS):
            sheet.paste(frames[ci % len(frames)], (ci * CELL_W, ri * CELL_H))
    return sheet


def micro_rows(cell: Image.Image) -> dict[str, list[Image.Image]]:
    rows: dict[str, list[Image.Image]] = {}
    for state, count in STATES:
        if state == "running-left":
            rows[state] = [f.transpose(Image.FLIP_LEFT_RIGHT)
                           for f in rows["running-right"]]
            continue
        recipe = MICRO[state][:count]
        rows[state] = [xform(cell, *step) for step in recipe]
    return rows


# ---------------------------------------------------------------- cutout rig

def move_part(img: Image.Image, box: list[int], pivot: list[int],
              tr: dict) -> Image.Image:
    """Cut a part out of the cell, rotate it about its own pivot, put it back.

    Boxes must enclose one limb and as little body as possible - the source
    rectangle is erased, so an overlapping box eats what it overlaps.
    """
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    layer.paste(img.crop(tuple(box)), (box[0], box[1]))
    img.paste((0, 0, 0, 0), tuple(box))
    rot = float(tr.get("rot", 0))
    if rot:
        layer = layer.rotate(rot, resample=Image.BICUBIC, center=tuple(pivot))
    dx, dy = int(tr.get("dx", 0)), int(tr.get("dy", 0))
    if dx or dy:
        moved = Image.new("RGBA", img.size, (0, 0, 0, 0))
        moved.paste(layer, (dx, dy))
        layer = moved
    img.alpha_composite(layer)
    return img


def render_frame(cell: Image.Image, parts: dict, frame: dict) -> Image.Image:
    img = cell.copy()
    for name, tr in frame.items():
        if name == "body":
            continue
        if name not in parts:
            raise KeyError(f"frame references unknown part '{name}'")
        img = move_part(img, parts[name]["box"], parts[name]["pivot"], tr)
    body = frame.get("body")
    if body:
        img = xform(img, int(body.get("dx", 0)), int(body.get("dy", 0)),
                    float(body.get("rot", 0)), float(body.get("scale", 1.0)))
    return img


def rig_rows(cell: Image.Image, plan: dict) -> dict[str, list[Image.Image]]:
    parts, states = plan.get("parts", {}), plan.get("states", {})
    rows: dict[str, list[Image.Image]] = {}
    mirrors: dict[str, str] = {}
    for state, count in STATES:
        spec = states.get(state)
        if isinstance(spec, str) and spec.startswith("mirror:"):
            mirrors[state] = spec.split(":", 1)[1]
            continue
        if not spec:
            raise KeyError(f"plan has no frames for state '{state}'")
        if len(spec) < count:
            print(f"warn: {state} has {len(spec)} frames, contract wants {count} "
                  f"(short rows are cycle-padded)", file=sys.stderr)
        rows[state] = [render_frame(cell, parts, f) for f in spec[:count]]
    for state, src in mirrors.items():
        if src not in rows:
            raise KeyError(f"'{state}' mirrors '{src}', which has no frames")
        rows[state] = [f.transpose(Image.FLIP_LEFT_RIGHT) for f in rows[src]]
    return rows


def draw_grid(cell: Image.Image, scale: int, step: int) -> Image.Image:
    """Upscaled cell with a labelled coordinate grid, for picking part boxes."""
    big = cell.resize((CELL_W * scale, CELL_H * scale), Image.NEAREST)
    out = Image.new("RGBA", big.size, (250, 250, 252, 255))
    out.alpha_composite(big)
    d = ImageDraw.Draw(out)
    for x in range(0, CELL_W + 1, step):
        heavy = x % (step * 2) == 0
        d.line([(x * scale, 0), (x * scale, out.height)],
               fill=(255, 0, 0, 160) if heavy else (0, 120, 255, 70), width=1)
        if heavy:
            d.text((x * scale + 2, 2), str(x), fill=(200, 0, 0, 255))
    for y in range(0, CELL_H + 1, step):
        heavy = y % (step * 2) == 0
        d.line([(0, y * scale), (out.width, y * scale)],
               fill=(255, 0, 0, 160) if heavy else (0, 120, 255, 70), width=1)
        if heavy:
            d.text((2, y * scale + 2), str(y), fill=(200, 0, 0, 255))
    return out


def load_frames(src: Path, state: str) -> list[Path]:
    sub = src / state
    if sub.is_dir():
        return sorted(p for p in sub.iterdir()
                      if p.suffix.lower() in (".png", ".webp"))
    pat = re.compile(FRAME_RE_TMPL.format(state=re.escape(state)), re.I)
    return sorted(p for p in src.iterdir() if pat.match(p.name))


def write_pet(sheet: Image.Image, out: Path, pet_id: str, name: str,
              desc: str, fmt: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    sheet_path = out / f"spritesheet.{fmt}"
    if fmt == "webp":
        sheet.save(sheet_path, "WEBP", lossless=True, quality=100, method=6)
    else:
        sheet.save(sheet_path, "PNG")
    (out / "pet.json").write_text(json.dumps({
        "id": pet_id,
        "displayName": name,
        "description": desc,
        "spritesheetPath": sheet_path.name,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sheet_path


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "pet"


def report(out: Path, sheet_path: Path) -> None:
    print(f"wrote {sheet_path}  ({sheet_path.stat().st_size // 1024} KB)")
    print(f"wrote {out / 'pet.json'}")
    print(f"install:  cp -R '{out}' \"${{CODEX_HOME:-$HOME/.codex}}/pets/\"")


# ---------------------------------------------------------------- subcommands

def parse_box(text: str | None) -> tuple[int, int, int, int] | None:
    if not text:
        return None
    parts = [int(v) for v in text.replace(" ", "").split(",")]
    if len(parts) != 4:
        raise ValueError("crop wants x0,y0,x1,y1")
    return tuple(parts)  # type: ignore[return-value]


def cmd_micro(a: argparse.Namespace) -> int:
    cell = normalize(Path(a.image), parse_color(a.key), a.fuzz, a.despill, a.fit,
                     a.isolate, parse_box(a.crop))
    sheet = build_sheet(micro_rows(cell))
    out = Path(a.out)
    pet_id = a.id or slugify(a.name or out.name)
    name = a.name or pet_id
    report(out, write_pet(sheet, out, pet_id, name,
                          a.desc or f"{name}, a desktop pet.", a.format))
    return 0


def cmd_pack(a: argparse.Namespace) -> int:
    src, key = Path(a.frames), parse_color(a.key)
    rows: dict[str, list[Image.Image]] = {}
    missing: list[str] = []
    for state, count in STATES:
        files = load_frames(src, state)
        if not files:
            missing.append(state)
            continue
        if len(files) < count:
            print(f"warn: {state} has {len(files)} frames, contract wants {count} "
                  f"(short rows are cycle-padded)", file=sys.stderr)
        rows[state] = [normalize(p, key, a.fuzz, a.despill, a.fit, a.isolate)
                       for p in files[:count]]

    if "running-left" in missing and "running-right" in rows:
        rows["running-left"] = [f.transpose(Image.FLIP_LEFT_RIGHT)
                                for f in rows["running-right"]]
        missing.remove("running-left")
        print("info: running-left mirrored from running-right")
    if missing:
        print(f"error: no frames found for: {', '.join(missing)}", file=sys.stderr)
        print(f"expected '{src}/<state>/*.png' or '{src}/<state>-01.png'",
              file=sys.stderr)
        return 1

    out = Path(a.out)
    pet_id = a.id or slugify(a.name or out.name)
    name = a.name or pet_id
    report(out, write_pet(build_sheet(rows), out, pet_id, name,
                          a.desc or f"{name}, a desktop pet.", a.format))
    return 0


def cmd_cell(a: argparse.Namespace) -> int:
    cell = normalize(Path(a.image), parse_color(a.key), a.fuzz, a.despill, a.fit,
                     a.isolate, parse_box(a.crop))
    cell.save(a.out, "PNG")
    print(f"wrote {a.out}  ({CELL_W}x{CELL_H} RGBA)")
    return 0


def cmd_grid(a: argparse.Namespace) -> int:
    cell = Image.open(a.cell).convert("RGBA")
    if cell.size != (CELL_W, CELL_H):
        print(f"error: expected a {CELL_W}x{CELL_H} cell, got {cell.size}",
              file=sys.stderr)
        return 1
    draw_grid(cell, a.scale, a.step).convert("RGB").save(a.out, "PNG")
    print(f"wrote {a.out}  (grid step {a.step}px in cell coordinates)")
    return 0


def cmd_rig(a: argparse.Namespace) -> int:
    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    base = Path(a.plan).parent
    cell_path = Path(plan["cell"])
    if not cell_path.is_absolute():
        cell_path = base / cell_path
    cell = Image.open(cell_path).convert("RGBA")
    if cell.size != (CELL_W, CELL_H):
        print(f"error: plan cell must be {CELL_W}x{CELL_H}, got {cell.size}",
              file=sys.stderr)
        return 1
    try:
        rows = rig_rows(cell, plan)
    except KeyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    out = Path(a.out or plan.get("out", "out/pet"))
    name = a.name or plan.get("name") or out.name
    pet_id = a.id or plan.get("id") or slugify(name)
    desc = a.desc or plan.get("description") or f"{name}, a desktop pet."
    report(out, write_pet(build_sheet(rows), out, pet_id, name, desc, a.format))
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    target = Path(a.pet)
    sheets = ([target] if target.is_file()
              else sorted(target.glob("spritesheet.*")))
    if not sheets:
        print(f"error: no spritesheet in {target}", file=sys.stderr)
        return 1
    sheet = Image.open(sheets[0]).convert("RGBA")
    ok = True
    if sheet.size != (SHEET_W, SHEET_H):
        print(f"FAIL size {sheet.size}, want {(SHEET_W, SHEET_H)}")
        return 1
    print(f"size {sheet.width}x{sheet.height}  ok")
    alpha = sheet.getchannel("A")
    for ri, (state, count) in enumerate(STATES):
        filled = sum(
            1 for ci in range(COLS)
            if alpha.crop((ci * CELL_W, ri * CELL_H,
                           (ci + 1) * CELL_W, (ri + 1) * CELL_H)).getbbox()
        )
        flag = "ok" if filled >= count else "SHORT"
        ok &= filled >= count
        print(f"row {ri} {state:<14} filled {filled}/{COLS}  contract {count}  {flag}")

    meta = target / "pet.json" if target.is_dir() else target.parent / "pet.json"
    if meta.exists():
        data = json.loads(meta.read_text(encoding="utf-8"))
        need = {"id", "displayName", "description", "spritesheetPath"}
        gap = need - data.keys()
        print("pet.json missing: " + ", ".join(sorted(gap)) if gap else "pet.json ok")
        ok &= not gap
    else:
        print("pet.json MISSING")
        ok = False
    return 0 if ok else 1


# ---------------------------------------------------------------- cli

def add_image_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--key", default="#FF00FF",
                   help="chroma key color to cut out, or 'none' (default #FF00FF)")
    p.add_argument("--fuzz", type=float, default=18.0,
                   help="key tolerance percent (default 18)")
    p.add_argument("--despill", action="store_true",
                   help="kill colored fringe left by the key")
    p.add_argument("--fit", type=float, default=0.90,
                   help="fraction of the cell the pet fills (default 0.90)")
    p.add_argument("--isolate", action="store_true",
                   help="keep only the largest blob (drops contact-sheet junk)")
    p.add_argument("--crop", help="pre-crop the source: x0,y0,x1,y1")


def add_pet_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("-o", "--out", required=True, help="output pet directory")
    p.add_argument("--name", help="display name (default: output dir name)")
    p.add_argument("--id", help="pet id (default: slug of name)")
    p.add_argument("--desc", help="one-line description")
    p.add_argument("--format", choices=("webp", "png"), default="webp")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="petpack", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("micro", help="one image -> full sheet via micro-transforms")
    m.add_argument("image")
    add_image_opts(m)
    add_pet_opts(m)
    m.set_defaults(func=cmd_micro)

    k = sub.add_parser("pack", help="directory of frames -> full sheet")
    k.add_argument("frames", help="dir with <state>/*.png or <state>-01.png")
    add_image_opts(k)
    add_pet_opts(k)
    k.set_defaults(func=cmd_pack)

    c = sub.add_parser("cell", help="one image -> one normalized 192x208 cell")
    c.add_argument("image")
    c.add_argument("-o", "--out", default="cell.png")
    add_image_opts(c)
    c.set_defaults(func=cmd_cell)

    g = sub.add_parser("grid", help="cell + coordinate grid, for picking part boxes")
    g.add_argument("cell")
    g.add_argument("-o", "--out", default="grid.png")
    g.add_argument("--scale", type=int, default=4)
    g.add_argument("--step", type=int, default=8)
    g.set_defaults(func=cmd_grid)

    r = sub.add_parser("rig", help="cutout-rig plan.json -> sheet (real joints)")
    r.add_argument("plan")
    r.add_argument("-o", "--out", help="output pet directory (or 'out' in the plan)")
    r.add_argument("--name")
    r.add_argument("--id")
    r.add_argument("--desc")
    r.add_argument("--format", choices=("webp", "png"), default="webp")
    r.set_defaults(func=cmd_rig)

    v = sub.add_parser("verify", help="check a built pet directory")
    v.add_argument("pet")
    v.set_defaults(func=cmd_verify)

    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
