"""Find line strokes that were restyled in an Illustrator export of the map and save them to overrides.json.

Usage: python3 overrides.py "base copy.svg" [more.svg ...]   (add --reset to forget earlier edits)
       python3 overrides.py "base copy.svg" --redo Northern     (replace a line that was saved before)
       python3 overrides.py "base copy.svg" --only Central      (take just this line; ignore stray edits elsewhere)

Edits are kept per line: new lines found in these files are added to overrides.json, lines saved by
an earlier run are left alone unless named with --redo. So each line can be drawn on a fresh copy of the map,
and leftovers from an incomplete undo can't overwrite earlier work.

Each stroke in lines.json is matched to the export path of the same colour whose ends line up.
- width or shape changed -> the viewer draws the new version whenever that stroke is lit
- deleted                -> hidden when lit (only if that line also has new paths or width changes;
                            a lone deletion on another line is treated as a mistake and ignored)
- new path               -> drawn when lit; it belongs to the routes whose strokes its ends touch or overlap
"""
import json
import re
import statistics
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "base copy.svg"
TOL = 0.8  # pt: how far matched ends may sit apart after removing the export's overall shift
TOUCH = 2.0  # pt: a new path's end this close to a stroke's end counts as connected
CHAIN = 4.0  # pt: new pieces this close end-to-end form one strand (parallel strands sit 9pt+ apart)
LEGEND_TOP = 2700
VERBOSE = set()  # lines to report dropped strands for (filled from --only)


def hexcol(c):
    c = c.strip().lower()
    return "#" + "".join(ch * 2 for ch in c[1:]) if re.fullmatch(r"#[0-9a-f]{3}", c) else c


def styles(svg):
    """Illustrator class name -> {property: value} from the <style> block."""
    css = svg[svg.index("<style>"):svg.index("</style>")]
    out = {}
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        props = dict((k.strip(), v.strip()) for k, v in re.findall(r"([\w-]+)\s*:\s*([^;]+);", body))
        for c in re.findall(r"\.([\w-]+)", sel):
            out.setdefault(c, {}).update(props)
    return out


def parse(d):
    """SVG path data -> list of absolute segments ('L', p0, p1) / ('C', p0, c1, c2, p1); subpaths are kept as one list."""
    toks = re.findall(r"[MmLlHhVvCcSsQqZz]|-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?", d)
    segs, i, cmd, cur, start, last_c = [], 0, None, (0, 0), (0, 0), None
    num = lambda: float(toks[i])
    while i < len(toks):
        if re.match(r"[A-Za-z]", toks[i]):
            cmd = toks[i]; i += 1
            if cmd in "Zz":
                if cur != start: segs.append(("L", cur, start))
                cur = start; last_c = None
                continue
        rel = cmd.islower(); c = cmd.upper()
        ox, oy = cur if rel else (0, 0)
        if c == "M":
            cur = start = (ox + num(), oy + float(toks[i + 1])); i += 2
            cmd = "l" if rel else "L"; last_c = None
        elif c in "LHV":
            if c == "L": p = (ox + num(), oy + float(toks[i + 1])); i += 2
            elif c == "H": p = ((ox if rel else 0) + num(), cur[1]); i += 1
            else: p = (cur[0], (oy if rel else 0) + num()); i += 1
            segs.append(("L", cur, p)); cur = p; last_c = None
        elif c in "CS":
            if c == "C":
                v = [float(t) for t in toks[i:i + 6]]; i += 6
                c1 = (ox + v[0], oy + v[1]); v = v[2:]
            else:
                v = [float(t) for t in toks[i:i + 4]]; i += 4
                c1 = (2 * cur[0] - last_c[0], 2 * cur[1] - last_c[1]) if last_c else cur
            c2, p = (ox + v[0], oy + v[1]), (ox + v[2], oy + v[3])
            segs.append(("C", cur, c1, c2, p)); cur = p; last_c = c2
        elif c == "Q":
            v = [float(t) for t in toks[i:i + 4]]; i += 4
            q, p = (ox + v[0], oy + v[1]), (ox + v[2], oy + v[3])
            c1 = (cur[0] + 2 / 3 * (q[0] - cur[0]), cur[1] + 2 / 3 * (q[1] - cur[1]))
            c2 = (p[0] + 2 / 3 * (q[0] - p[0]), p[1] + 2 / 3 * (q[1] - p[1]))
            segs.append(("C", cur, c1, c2, p)); cur = p; last_c = None
        else:
            raise ValueError(f"unsupported path command {cmd!r}")
    return segs


def to_d(segs, dx, dy):
    f = lambda p: f"{p[0] - dx:.2f} {p[1] - dy:.2f}"
    out, at = [], None
    for s in segs:
        if s[1] != at: out.append("M" + f(s[1]))
        out.append(("L" if s[0] == "L" else "C") + " ".join(f(p) for p in s[2:]))
        at = s[-1]
    return "".join(out)


def near_line(t, pts):
    """Distance from point t to the polyline pts."""
    best = dist(t, pts[0])
    for a, b in zip(pts, pts[1:]):
        vx, vy = b[0] - a[0], b[1] - a[1]
        l2 = vx * vx + vy * vy
        k = max(0, min(1, ((t[0] - a[0]) * vx + (t[1] - a[1]) * vy) / l2)) if l2 else 0
        best = min(best, dist(t, (a[0] + k * vx, a[1] + k * vy)))
    return best


def sample(segs, n=8):
    pts = []
    for s in segs:
        if s[0] == "L": pts += [s[1], s[2]]
        else:
            p0, c1, c2, p1 = s[1:]
            for k in range(n + 1):
                t = k / n; u = 1 - t
                pts.append(tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * e
                                 for a, b, c, e in zip(p0, c1, c2, p1)))
    return pts


def dist(a, b): return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def main():
    lines = json.load(open("lines.json"))
    line_of = {s["id"]: s["line"] for s in lines}
    argv = sys.argv[1:]
    redo = {argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--redo"}
    redo |= {l + " Line" for l in redo}
    only = {argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--only"}
    only |= {l + " Line" for l in only}
    VERBOSE.update(only)
    flags = ("--redo", "--only")
    args = [a for i, a in enumerate(argv) if a != "--reset" and a not in flags and (i == 0 or argv[i - 1] not in flags)]
    strokes, extra = {}, []
    for src in args or [SRC]:
        st, ex = diff(src, lines)
        strokes.update(st); extra += ex
    try:
        old = {} if "--reset" in sys.argv else json.load(open("overrides.json"))
    except FileNotFoundError:
        old = {}
    # a line only counts as redrawn if it gained strands or changed width; deletions alone are usually stray clicks
    edited = {line_of[i] for i, o in strokes.items() if not o.get("hide")} | {e["line"] for e in extra}
    # lines saved by an earlier run stay as they are (leftovers from an incomplete undo would otherwise overwrite them)
    saved = {line_of[i] for i in old.get("strokes", {})} | {e["line"] for e in old.get("extra", [])}
    for l in sorted(edited & saved - redo):
        print(f"  skipped: {l} is already saved - edits for it in this file ignored (use --redo \"{l}\" to replace)")
    edited -= saved - redo
    if only:
        for l in sorted(edited - only): print(f"  skipped: {l} (not named with --only)")
        edited &= only
    for i in sorted(i for i in strokes if line_of[i] not in edited):
        if line_of[i] not in saved and (not only or line_of[i] in only):
            print(f"  ignored: {i} ({line_of[i]}) deleted but nothing drawn for that line")
        del strokes[i]
    extra = [e for e in extra if e["line"] in edited]
    for i, o in old.get("strokes", {}).items():
        if line_of.get(i) not in edited: strokes.setdefault(i, o)
    extra += [e for e in old.get("extra", []) if e["line"] not in edited]
    kept = sorted({line_of[i] for i in strokes} | {e["line"] for e in extra})
    print("lines with edits:", ", ".join(kept) or "none", f"(this run: {', '.join(sorted(edited)) or 'none'})")
    json.dump({**old, "strokes": strokes, "extra": extra}, open("overrides.json", "w"), indent=1)
    route = {s["id"]: s["route"] for s in lines}
    for i in sorted(strokes): print(" ", i, route[i], strokes[i])
    for e in extra: print("  new", e["line"], e["width"], "->", ", ".join(e["routes"]) or "NOT CONNECTED")


def diff(src, lines):
    svg = open(src).read()
    cls = styles(svg)
    colours = {s["colour"].lower() for s in lines}

    # every stroked path in the export that uses a line colour
    paths = []
    for attrs in re.findall(r"<path\b([^>]*)>", svg):
        st = {}
        for c in (re.search(r'class="([^"]*)"', attrs) or [None, ""])[1].split(): st.update(cls.get(c, {}))
        for k in ("stroke", "stroke-width"):
            m = re.search(rf'\b{k}="([^"]*)"', attrs)
            if m: st[k] = m.group(1)
        col = hexcol(st.get("stroke", ""))
        d = re.search(r'\bd="([^"]*)"', attrs)
        if col in colours and d:
            segs = parse(d.group(1))
            if segs:
                paths.append({"colour": col, "width": float(st.get("stroke-width", "1").replace("px", "")),
                              "cap": st.get("stroke-linecap", "butt"), "segs": segs, "pts": sample(segs), "used": False})

    def ends_of(pts): return pts[0], pts[-1]

    orig = {s["id"]: sample(parse(s["d"])) for s in lines}
    by_col = {}
    for p in paths: by_col.setdefault(p["colour"], []).append(p)

    # the export is shifted slightly as a whole; measure it from close pairs
    shifts = []
    for s in lines:
        a0, a1 = ends_of(orig[s["id"]])
        for p in by_col.get(s["colour"].lower(), []):
            b0, b1 = ends_of(p["pts"])
            if dist(a0, b0) < 1 and dist(a1, b1) < 1: shifts.append((b0[0] - a0[0], b0[1] - a0[1]))
    dx = statistics.median(x for x, _ in shifts) if shifts else 0
    dy = statistics.median(y for _, y in shifts) if shifts else 0

    out, missing = {}, []
    for s in lines:
        a = orig[s["id"]]
        best, bd = None, TOL
        for p in by_col.get(s["colour"].lower(), []):
            if p["used"]: continue
            b0, b1 = [(x - dx, y - dy) for x, y in ends_of(p["pts"])]
            d = min(max(dist(a[0], b0), dist(a[-1], b1)), max(dist(a[0], b1), dist(a[-1], b0)))
            if d < bd: best, bd = p, d
        if not best:
            missing.append(s["id"]); continue
        best["used"] = True
        moved = max(min(dist((x - dx, y - dy), q) for q in a) for x, y in best["pts"]) > 0.5
        if abs(best["width"] - s["width"]) > 0.05 or moved:
            o = {"width": round(best["width"], 2)}
            if moved: o["d"] = to_d(best["segs"], dx, dy)
            out[s["id"]] = o

    for i in missing: out[i] = {"hide": True}

    # new paths: chain touching pieces of the same colour and width, then take routes from the strokes at the chain's ends
    new = [p for p in paths if not p["used"] and max(y for _, y in p["pts"]) - dy < LEGEND_TOP]
    for p in new: p["pts"] = [(x - dx, y - dy) for x, y in p["pts"]]
    parent = list(range(len(new)))
    def root(i):
        while parent[i] != i: parent[i] = parent[parent[i]]; i = parent[i]
        return i
    # square caps stick out half the width past the path's end, so pieces drawn with them can sit further apart
    reach = lambda p: p["width"] / 2 if p["cap"] == "square" else 0
    for i, a in enumerate(new):
        for j in range(i):
            b = new[j]
            if a["colour"] == b["colour"] and abs(a["width"] - b["width"]) < 0.05 and \
               min(dist(p, q) for p in ends_of(a["pts"]) for q in ends_of(b["pts"])) < CHAIN + reach(a) + reach(b):
                parent[root(i)] = root(j)
    kept = [s for s in lines if s["id"] not in missing]
    extra = []
    for r in sorted({root(i) for i in range(len(new))}):
        chain = [p for i, p in enumerate(new) if root(i) == r]
        tips = [(q, reach(p)) for p in chain for q in ends_of(p["pts"])]
        # an end counts as connected if it lands on a stroke - at its end, or overlapping along it
        routes = sorted({s["route"] for s in kept if s["colour"].lower() == chain[0]["colour"]
                         for t, r in tips if near_line(t, orig[s["id"]]) < TOUCH + r})
        line = next(s["line"] for s in lines if s["colour"].lower() == chain[0]["colour"])
        widths = {s["width"] for s in lines if s["line"] == line}
        if not routes or not any(abs(chain[0]["width"] - w) < 0.05 for w in widths):
            # connectors, outlines and other artwork that happen to share a line colour
            if any(abs(chain[0]["width"] - w) < 0.05 for w in widths) and line in VERBOSE:
                xs = [x for p in chain for x, _ in p["pts"]]; ys = [y for p in chain for _, y in p["pts"]]
                print(f"  dropped (touches no {line} stroke): {len(chain)} piece(s) {chain[0]['width']}pt "
                      f"x {min(xs):.0f}-{max(xs):.0f} y {min(ys):.0f}-{max(ys):.0f}")
            continue
        for p in chain:
            extra.append({"line": line, "routes": routes, "colour": p["colour"], "width": round(p["width"], 2),
                          "d": to_d(p["segs"], dx, dy), **({"cap": p["cap"]} if p["cap"] != "butt" else {})})
    print(f"{src}: shift {dx:+.2f},{dy:+.2f}  matched {len(lines) - len(missing)}/{len(lines)}  "
          f"changed {len(out) - len(missing)}  deleted {len(missing)}  new {len(extra)}")
    return out, extra


if __name__ == "__main__":
    main()
