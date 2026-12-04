"""Extract tagged line strokes + station labels from map. """


import json
import sys

import pymupdf
import math
import re


PDF = sys.argv[1] if len(sys.argv) > 1 else "/Users/wpp18471/Downloads/london_frequency_map.pdf"
LEGEND_TOP = 2700  # everything below this y is key/legend, not map

# Frequency key (bottom centre of the map): stroke width -> "at least N tph"
TPH_BY_WIDTH = [(1.5, 1), (4.5, 2), (7.5, 4), (15.0, 8), (22.5, 24)]


def hexcol(rgb):
    return None if rgb is None else "#%02x%02x%02x" % tuple(round(v * 255) for v in rgb)


def tph_for(width):
    tier = None
    for w, tph in TPH_BY_WIDTH:
        if width >= w - 0.01:
            tier = tph
    return tier


def to_d(items):
    """PyMuPDF drawing items -> SVG path data."""
    d, cur = [], None
    for it in items:
        kind = it[0]
        if kind == "re":
            r = it[1]
            d.append(f"M{r.x0:.2f} {r.y0:.2f}H{r.x1:.2f}V{r.y1:.2f}H{r.x0:.2f}Z")
            cur = None
            continue
        start = it[1]
        if cur is None or abs(cur.x - start.x) > 0.01 or abs(cur.y - start.y) > 0.01:
            d.append(f"M{start.x:.2f} {start.y:.2f}")
        if kind == "l":
            p = it[2]
            d.append(f"L{p.x:.2f} {p.y:.2f}")
        elif kind == "c":
            c1, c2, p = it[2], it[3], it[4]
            d.append(f"C{c1.x:.2f} {c1.y:.2f} {c2.x:.2f} {c2.y:.2f} {p.x:.2f} {p.y:.2f}")
        cur = p
    return "".join(d)


def read_legend(page, drawings):
    """Legend = vertical colour swatches with rotated labels just to their left."""
    labels = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            if l["bbox"][1] < LEGEND_TOP or abs(l["dir"][0]) > 0.1:
                continue  # keep only rotated (vertical) legend text
            text = "".join(s["text"] for s in l["spans"]).strip()
            if text:
                labels.append((l["bbox"][0], text))

    palette = {}
    for d in drawings:
        r = d["rect"]
        if d["type"] != "s" or r.y0 < LEGEND_TOP or abs(r.x1 - r.x0) > 1 or r.height < 100:
            continue
        x = r.x0
        name = " ".join(t for lx, t in sorted(labels) if x - 35 <= lx <= x - 5)
        if not name:
            continue
        col = hexcol(d["color"])
        # thin (3.0) swatch over a thick one = Overground-style inner stripe
        role = "inner" if d["width"] < 7 else "main"
        palette[col] = {"line": name, "role": role}
    return palette


def samples(items, step=2.0):
    """Points along a path, every ~step pt on straight bits, 13 per curve."""
    pts = []
    for it in items:
        if it[0] == "l":
            a, b = it[1], it[2]
            n = max(1, int(abs(b - a) / step))
            pts += [(a.x + (b.x - a.x) * k / n, a.y + (b.y - a.y) * k / n) for k in range(n + 1)]
        elif it[0] == "c":
            p0, c1, c2, p3 = it[1:5]
            for k in range(13):
                t = k / 12
                m = 1 - t
                pts.append((m**3 * p0.x + 3 * m * m * t * c1.x + 3 * m * t * t * c2.x + t**3 * p3.x,
                            m**3 * p0.y + 3 * m * m * t * c1.y + 3 * m * t * t * c2.y + t**3 * p3.y))
    return pts


def inside(pt, poly):
    """Ray-casting point-in-polygon test."""
    x, y = pt
    result = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            result = not result
    return result


def axis(items):
    """Unit direction of a capsule marker's long side (None for round markers)."""
    for it in items:
        if it[0] == "l":
            dx, dy = it[2].x - it[1].x, it[2].y - it[1].y
            n = math.hypot(dx, dy)
            if n > 0.5:
                return dx / n, dy / n
    return None

def nearest_line(col, palette, max_dist=20):
    """Map off-legend colours (e.g. #004c45) to the closest legend colour."""
    rgb = [int(col[i:i + 2], 16) for i in (1, 3, 5)]
    best, best_d = None, max_dist + 1
    for k in palette:
        krgb = [int(k[i:i + 2], 16) for i in (1, 3, 5)]
        dist = sum(abs(a - b) for a, b in zip(rgb, krgb))
        if dist < best_d:
            best, best_d = k, dist
    return best if best_d <= max_dist else None


def crosses_square(pts, poly, r, ax, tol=0.26):
    """True if the stroke passes through the marker at ~90 degrees to avoid high density areas being picked up (station wise)."""
    for i, (x, y) in enumerate(pts):
        if not (r.x0 <= x <= r.x1 and r.y0 <= y <= r.y1 and inside((x, y), poly)):
            continue
        if ax is None or i in (0, len(pts) - 1):
            return True  # round marker, or the line ends here (terminus / branch end)
        (x1, y1), (x2, y2) = pts[max(i - 1, 0)], pts[min(i + 1, len(pts) - 1)]
        dx, dy = x2 - x1, y2 - y1
        n = math.hypot(dx, dy)
        if n and abs(dx * ax[0] + dy * ax[1]) / n < tol:
            return True
    return False    


def main():
    page = pymupdf.open(PDF)[0]
    drawings = page.get_drawings()
    palette = read_legend(page, drawings)

    lines, unknown = [], {}
    for d in drawings:
        if d["type"] != "s" or d["rect"].y0 >= LEGEND_TOP:
            continue
        col, width = hexcol(d["color"]), round(d["width"], 2)
        if col in ("#ffffff", None):
            continue  # white = gaps between parallel strokes / station ticks
        if col == "#000000" and width < 3:
            continue  # black hairlines = station tick outlines, not Northern line
        key = col if col in palette else nearest_line(col, palette)
        if key is None:
            unknown[col] = unknown.get(col, 0) + 1
            continue
        entry = palette[key]
        lines.append({
            "id": f"s{d['seqno']}",
            "line": entry["line"],
            "role": entry["role"],
            "colour": col,
            "width": width,
            "tph": tph_for(width) if entry["role"] == "main" else None,
            "bbox": [round(v, 1) for v in d["rect"]],
            "d": to_d(d["items"]),
        })


    # off-legend colours are guessed by nearest colour; if such a stroke instead joins end-to-end onto
    # another line's exact-colour strokes (e.g. Avanti's #004c45 bends near Euston), it belongs to that line
    def tips(s):
        nums = [float(n) for n in re.findall(r"-?\d+\.?\d*", s["d"])]
        return (nums[0], nums[1]), (nums[-2], nums[-1])
    for s in lines:
        if s["colour"] in palette:
            continue
        near = {}
        for t in lines:
            if t is s or t["colour"] not in palette or t["role"] != s["role"] or abs(t["width"] - s["width"]) > 0.01:
                continue
            hits = sum(math.dist(p, q) < 1.5 for p in tips(s) for q in tips(t))
            if hits:
                near[t["line"]] = near.get(t["line"], 0) + hits
        if near and s["line"] not in near:
            s["line"] = max(near, key=near.get)

    # individual line parse: join strokes whose ends touch (within 1pt) into routes
    def ends(s):
        nums = [float(n) for n in re.findall(r"-?\d+\.?\d*", s["d"])]
        return (nums[0], nums[1]), (nums[-2], nums[-1])

    parent = list(range(len(lines)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    pts = [ends(s) for s in lines]
    for a in range(len(lines)):
        for b in range(a + 1, len(lines)):
            if lines[a]["line"] == lines[b]["line"] and any(
                math.dist(p, q) < 1 for p in pts[a] for q in pts[b]
            ):
                parent[root(a)] = root(b)

    route_no = {}
    for i, s in enumerate(lines):
        per_line = route_no.setdefault(s["line"], {})
        r = root(i)
        if r not in per_line:
            per_line[r] = len(per_line) + 1
        s["route"] = f'{s["line"]} {per_line[r]}'


    stations = []
    for b in page.get_text("dict")["blocks"]:
        if b["bbox"][1] >= LEGEND_TOP or "lines" not in b:
            continue
        text = " ".join("".join(s["text"] for s in l["spans"]).strip() for l in b["lines"]).strip()
        if text:
            stations.append({"name": text, "bbox": [round(v, 1) for v in b["bbox"]]})



    by_id = {s["id"]: s for s in lines}
    route_strokes = [
        (by_id[f"s{d['seqno']}"], d["rect"] + (-1, -1, 1, 1), samples(d["items"]))
        for d in drawings if f"s{d['seqno']}" in by_id
    ]
    markers = []
    for d in drawings:
        if (d["type"] != "fs" or d["rect"].y0 >= LEGEND_TOP or hexcol(d["fill"]) != "#ffffff"
                or hexcol(d["color"]) not in ("#000000", "#ff0000", "#aeaeae")):
            continue
        r, poly = d["rect"], samples(d["items"], 1.0)
        ax = axis(d["items"])
        hits = [s for s, sr, pts in route_strokes
                if sr.intersects(r) and crosses_square(pts, poly, r, ax)]
        if hits:
            markers.append({
                "id": f"m{d['seqno']}",
                "routes": sorted({s["route"] for s in hits}),
                "lines": sorted({s["line"] for s in hits}),
                "stroke": hexcol(d["color"]),
                "width": d["width"],
                "d": to_d(d["items"]) + "Z",
            })
    json.dump(markers, open("markers.json", "w"))
    print(f"markers.json: {len(markers)} station markers")



    json.dump(palette, open("palette.json", "w"), indent=1)
    json.dump(lines, open("lines.json", "w"))
    json.dump(stations, open("stations.json", "w"), indent=1)

    by_line = {}
    for s in lines:
        by_line[s["line"]] = by_line.get(s["line"], 0) + 1
    print(f"palette: {len(palette)} colours from legend")
    print(f"lines.json: {len(lines)} strokes across {len(by_line)} lines")
    for name, n in sorted(by_line.items(), key=lambda kv: -kv[1]):
        print(f"  {n:4d}  {name}")
    print(f"stations.json: {len(stations)} labels")
    print(f"skipped non-legend colours: {unknown}")


if __name__ == "__main__":
    main()
