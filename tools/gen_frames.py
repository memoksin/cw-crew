# python3 -I tools/gen_frames.py dump.json frames/ : one PNG per frame in the dump, blown up UP times
# with nearest-neighbour so the terminal's smooth scaling shrinks it a little instead of blurring it up.
# Transparent background: a terminal that keeps the picture's aspect letterboxes it inside its cells
# (tall cells, e.g. Ghostty's adjust-cell-height), so an opaque card-coloured frame showed two tones.
# Transparent, the box is one colour everywhere. The shadow is translucent black for the same reason.
# With a layout file it also writes frames/sheet-ROLE.png (every frame of a role at 1 pixel per pixel, palette PNG)
# and frames/sheet.json for the Codex board (cwcrew/board.py, codex/board.html).
import json
import sys
from pathlib import Path
from typing import cast

from PIL import Image

CLEAR = 0x02000000
SHADOW = 0x03000000
UP = 4


def pixel(p: int) -> tuple[int, int, int, int]:
    if p == CLEAR:
        return (0, 0, 0, 0)
    if p == SHADOW:
        return (0, 0, 0, 72)
    return ((p >> 16) & 255, (p >> 8) & 255, p & 255, 255)


SHEET_ROLES = ("scout", "coder", "reviewer")
SHEET_COLS = 20


def sheet(data: dict[str, list[int]], layout: dict[str, object], role: str, out: Path) -> None:
    w, h, count = cast("int", layout["w"]), cast("int", layout["h"]), cast("int", layout["count"])

    im = Image.new("RGBA", (SHEET_COLS * w, -(-count // SHEET_COLS) * h))
    i = 0
    for pose, spec in cast("dict[str, dict[str, object]]", layout["poses"]).items():
        n = cast("int", spec["intro"]) + cast("int", spec["loop"])
        for f in range(n):
            for suffix in ("", "b") if spec["blink"] else ("",):
                px = data[f"{role}-{pose}-{f}{suffix}.png"]
                tile = Image.new("RGBA", (w, h))
                tile.putdata([pixel(p) for p in px])
                im.paste(tile, (i % SHEET_COLS * w, i // SHEET_COLS * h))
                i += 1
    im.quantize(256, method=Image.Quantize.FASTOCTREE).save(str(out / f"sheet-{role}.png"), optimize=True)


def main(dump: Path, out: Path, layout: Path | None = None) -> None:
    data = cast("dict[str, list[int]]", json.loads(dump.read_text(encoding="utf-8")))
    width, height = data.pop("__size")
    out.mkdir(parents=True, exist_ok=True)
    for name, px in data.items():
        im = Image.new("RGBA", (width, height))
        im.putdata([pixel(p) for p in px])
        im.resize((width * UP, height * UP), Image.NEAREST).save(str(out / name), optimize=True)
    if layout is not None:
        spec = cast("dict[str, object]", json.loads(layout.read_text(encoding="utf-8")))
        spec["cols"] = SHEET_COLS
        for role in SHEET_ROLES:
            sheet(data, spec, role, out)
        _ = (out / "sheet.json").write_text(json.dumps(spec, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if sys.argv[3:] else None)
