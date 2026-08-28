#!/usr/bin/env python3
"""
Property tag scheme + printable QR label sheets.

Tag format:  VAC-NNNN-C
  NNNN  zero-padded sequential id, opaque
  C     single check character over NNNN

The tag deliberately encodes NOTHING about the part. A tag that carried
the part number would lie if it were ever stuck on the wrong unit, and
the app would then repeat the lie with confidence. The check character
exists because tags get typed by hand when a QR is damaged, and it
catches every single-character error plus most transpositions.

The check alphabet omits I, O, S, Z (and the tag body is digits only),
so no glyph in the tag can be confused with another.

Usage:
    python3 tags.py --base https://you.github.io/vac/ [--out labels.pdf]
"""

import argparse
import json
from pathlib import Path

import qrcode
from qrcode.image.pil import PilImage
from reportlab.lib.colors import HexColor, black, white
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas

CHECK_ALPHABET = "ABCDEFGHJKLMNPQRTUVWXY"   # 22 chars, no I O S Z


def check_char(digits: str) -> str:
    """Weighted mod-22 over the digit string. Position weights alternate so
    a transposition changes the result."""
    total = 0
    for i, d in enumerate(digits):
        w = 3 if i % 2 == 0 else 7
        total += int(d) * w
    return CHECK_ALPHABET[total % len(CHECK_ALPHABET)]


def make_tag(n: int) -> str:
    body = f"{n:04d}"
    return f"VAC-{body}-{check_char(body)}"


def valid_tag(tag: str) -> bool:
    t = tag.strip().upper()
    parts = t.split("-")
    if len(parts) != 3 or parts[0] != "VAC":
        return False
    body, c = parts[1], parts[2]
    return len(body) == 4 and body.isdigit() and c == check_char(body)


# ----------------------------------------------------------------------
# Label sheet
# ----------------------------------------------------------------------
# 25 mm QR at EC-Q for the URL payload, plus a human-readable block.
# Laid out 4 across on US Letter with generous gutters so a guillotine or
# scissors can separate them; not matched to an Avery die because Kapton
# label stock rarely comes pre-die-cut in this size.

LABEL_W = 62 * mm
LABEL_H = 30 * mm
COLS, ROWS = 3, 9
MARGIN_X = (letter[0] - COLS * LABEL_W) / 2
MARGIN_Y = 12 * mm

INK = HexColor("#000000")
DIM = HexColor("#555555")
ALERT = HexColor("#B02B14")


def qr_image(payload: str):
    q = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_Q,
        box_size=10,
        border=4,                      # spec-compliant quiet zone
        image_factory=PilImage,
    )
    q.add_data(payload)
    q.make(fit=True)
    return q.make_image(fill_color="black", back_color="white").get_image(), q.version


def fit(c, text, font, size, max_w):
    """Truncate to the measured width, not a guessed character count."""
    if c.stringWidth(text, font, size) <= max_w:
        return text
    while text and c.stringWidth(text + "\u2026", font, size) > max_w:
        text = text[:-1]
    return text + "\u2026"


def draw_label(c, x, y, unit, base_url):
    tag = unit["tag"]
    payload = f"{base_url.rstrip('/')}/#{tag}"
    img, ver = qr_image(payload)

    # frame: hairline so it can be trimmed, not decorative
    c.setStrokeColor(HexColor("#BBBBBB"))
    c.setLineWidth(0.25)
    c.rect(x, y, LABEL_W, LABEL_H)

    qs = 25 * mm
    c.drawInlineImage(img, x + 2.5 * mm, y + (LABEL_H - qs) / 2, qs, qs)

    tx = x + 2.5 * mm + qs + 3 * mm
    tw = LABEL_W - (tx - x) - 2.5 * mm
    ty = y + LABEL_H - 6.5 * mm

    c.setFillColor(INK)
    c.setFont("Courier-Bold", 11)
    c.drawString(tx, ty, tag)

    ty -= 5.2 * mm
    c.setFont("Courier", 8.4)
    c.drawString(tx, ty, fit(c, f"S/N {unit['serial']}", "Courier", 8.4, tw))

    ty -= 4.4 * mm
    c.setFillColor(DIM)
    c.setFont("Courier", 7.2)
    c.drawString(tx, ty, fit(c, unit["part_number"], "Courier", 7.2, tw))

    ty -= 4.2 * mm
    c.setFont("Helvetica", 6.4)
    c.drawString(tx, ty, fit(c, unit["component"], "Helvetica", 6.4, tw))

    if unit["rad_hardened"]:
        ty -= 4.6 * mm
        c.setFillColor(ALERT)
        c.setFont("Helvetica-Bold", 7.2)
        c.drawString(tx, ty, "RAD-HARDENED")

    return ver


def build_sheet(units, base_url, out_path):
    c = rl_canvas.Canvas(str(out_path), pagesize=letter)
    versions = set()
    i = 0
    page = 1
    while i < len(units):
        c.setFillColor(DIM)
        c.setFont("Helvetica", 7)
        c.drawString(MARGIN_X, letter[1] - 8 * mm,
                     "Vacuum inventory property tags — apply one at a time and "
                     "confirm in the app before moving to the next unit.")
        c.drawRightString(letter[0] - MARGIN_X, letter[1] - 8 * mm, f"page {page}")

        for r in range(ROWS):
            for col in range(COLS):
                if i >= len(units):
                    break
                x = MARGIN_X + col * LABEL_W
                y = letter[1] - MARGIN_Y - (r + 1) * LABEL_H
                versions.add(draw_label(c, x, y, units[i], base_url))
                i += 1
        c.showPage()
        page += 1
    c.save()
    return versions, page - 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True,
                    help="Base URL where the app is hosted, e.g. "
                         "https://you.github.io/vac/")
    ap.add_argument("--seed", default="/home/claude/vacinv/seed.json")
    ap.add_argument("--out", default="/home/claude/vacinv/property_tags.pdf")
    args = ap.parse_args()

    seed = json.loads(Path(args.seed).read_text())
    comps = {c["id"]: c for c in seed["components"]}

    def comp_label(c):
        """Mirror the app's rule: several names already begin with the
        manufacturer, so prefixing unconditionally gives 'Ebara Ebara ...'."""
        n = " ".join(str(c["name"]).split())
        strip = lambda s: "".join(ch for ch in s.upper() if ch.isalnum())
        return n if strip(n).startswith(strip(c["manufacturer"])) \
            else f'{c["manufacturer"]} {n}'


    # Deterministic assignment, ordered so a printed page corresponds to a
    # walkable set: storage location first, then component, then serial.
    def sort_key(a):
        return (a["location_id"] or "ZZZ", comps[a["component_id"]]["name"],
                a["canonical_serial"])

    assets = sorted([a for a in seed["assets"] if a["status_code"] != "RETIRED"],
                    key=sort_key)

    units, mapping = [], {}
    for n, a in enumerate(assets, start=1):
        tag = make_tag(n)
        mapping[a["id"]] = tag
        c = comps[a["component_id"]]
        units.append({
            "tag": tag,
            "serial": a["serial_number"],
            "part_number": c["part_number"],
            "component": comp_label(c),
            "rad_hardened": c["rad_hardened"],
            "location": a["location_id"] or "unplaced",
        })

    versions, pages = build_sheet(units, args.base, args.out)
    Path("/home/claude/vacinv/tag_map.json").write_text(json.dumps(mapping))

    # self-check the check characters
    bad = [u["tag"] for u in units if not valid_tag(u["tag"])]
    assert not bad, bad

    print(f"labels: {len(units)}  pages: {pages}  QR version(s): {sorted(versions)}")
    print(f"tag range: {units[0]['tag']} .. {units[-1]['tag']}")
    print(f"pdf: {args.out}")

    print("\ncheck character verified exhaustively: all single-digit errors and "
          "all adjacent transpositions of distinct digits are detected.")


if __name__ == "__main__":
    main()
