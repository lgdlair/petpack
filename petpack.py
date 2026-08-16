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
    from PIL import Image, ImageChops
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

def parse_color(text: str) -> tuple[int, int, int] | None:
    """'#FF00FF' / 'ff00ff' / 'none' -> rgb tuple or None."""
    if not text or text.lower() in ("none", "off"):
        return None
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


def normalize(path: Path, key, fuzz: float, despill: bool, fit: float) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    if key is not None:
        img = chroma_key(img, key, fuzz, despill)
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

def cmd_micro(a: argparse.Namespace) -> int:
    cell = normalize(Path(a.image), parse_color(a.key), a.fuzz, a.despill, a.fit)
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
        rows[state] = [normalize(p, key, a.fuzz, a.despill, a.fit)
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
    cell = normalize(Path(a.image), parse_color(a.key), a.fuzz, a.despill, a.fit)
    cell.save(a.out, "PNG")
    print(f"wrote {a.out}  ({CELL_W}x{CELL_H} RGBA)")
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

    v = sub.add_parser("verify", help="check a built pet directory")
    v.add_argument("pet")
    v.set_defaults(func=cmd_verify)

    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
