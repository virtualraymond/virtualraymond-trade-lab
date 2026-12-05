#!/usr/bin/env python3
"""Trade Lab experiment reader (Stage A). Offline analysis of tl_capture.log; no third-party imports.

Usage: python tools/tl_xp.py <tl_capture.log> [--good iron] [--from "19:38:00"] [--to "20:10:00"] [--compare A B]

Parses the lines `tl ROW`, `tl DES`, `tl SPRICE`, `tl ECON`, `tl SUBV`, `tl LVL`, `tl WEEK`, `tl WORLD` (`tl WMKT` is ignored). Each log line starts with a real-time
stamp `[HH:MM:SS]`, then a source ref, then `tl <KIND> <game date> ...` (key=value tokens; tokens without '=' are skipped).
The log is split into segments wherever the game date goes backward (a save was reloaded). Per segment and selected good a
week-by-week table is printed. SPRICE / SUBV are logged once per scanner run, so their values are carried forward to the following
weeks (latest value at or before the row date); ECON is weekly (exact date, carried forward if the line is missing).
--compare A B: for weeks 8 and 13 after each segment's start (week = Nth distinct game date of the good's ROW lines, 0 = first)
prints B minus A for imp, exp, pd, sp, con, gspend, cspend and the SUBV total, and whether the volume difference exceeds one trade step
(tq from the latest `tl DES` line of that good, default 5). The --from / --to filters compare the real-time stamp only (no day rollover).
"""
import re, sys

MONTHS = {m: i for i, m in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\].*?\btl (ROW|DES|SPRICE|ECON|SUBV|LVL|WEEK|WORLD) ([A-Z][a-z]+ \d+, \d+) ?(.*)$")
DASH = "-"


def parse_date(s):
    m = re.match(r"([A-Za-z]+) (\d+), (\d+)", s)
    if not m or m.group(1) not in MONTHS:
        return None
    return (int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))


def kv(tokens):
    out = {}
    for t in tokens:
        if "=" in t:
            k, v = t.split("=", 1)
            out[k] = v
    return out


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse(path, tfrom, tto):
    data = open(path, "rb").read().decode("utf-8", errors="replace")
    recs = []
    for line in data.splitlines():
        m = LINE.match(line)
        if not m:
            continue
        stamp, kind, ds, rest = m.groups()
        if tfrom and stamp < tfrom:
            continue
        if tto and stamp > tto:
            continue
        d = parse_date(ds)
        if d is None:
            continue
        toks = rest.split()
        good, extra = None, None
        if kind in ("ROW", "SPRICE", "DES", "LVL", "WORLD") and toks:
            good = toks[0]
            if kind == "DES" and len(toks) > 1:
                extra = toks[1]
            if kind == "LVL" and len(toks) > 1:
                extra = " ".join(toks[1:])
        recs.append({"t": stamp, "kind": kind, "date": d, "ds": ds, "good": good, "extra": extra, "kv": kv(toks)})
    return recs


def split_segments(recs):
    segs, cur, prev = [], [], None
    for r in recs:
        if prev is not None and r["date"] < prev:
            segs.append(cur)
            cur = []
        cur.append(r)
        prev = r["date"]
    if cur:
        segs.append(cur)
    return segs


def carried(series, d):
    """latest (date, kv) at or before d from a date-sorted list"""
    best = None
    for dd, v in series:
        if dd <= d:
            best = v
        else:
            break
    return best


def seg_index(seg, good):
    rows = {}
    for r in seg:
        if r["kind"] == "ROW" and r["good"] == good:
            rows[r["date"]] = r
    sp = sorted(((r["date"], r["kv"]) for r in seg if r["kind"] == "SPRICE" and r["good"] == good), key=lambda x: x[0])
    econ = sorted(((r["date"], r["kv"]) for r in seg if r["kind"] == "ECON"), key=lambda x: x[0])
    subv = sorted(((r["date"], r["kv"]) for r in seg if r["kind"] == "SUBV"), key=lambda x: x[0])
    lvl = [r for r in seg if r["kind"] == "LVL" and r["good"] == good]
    world = sorted(((r["date"], r["kv"]) for r in seg if r["kind"] == "WORLD" and r["good"] == good), key=lambda x: x[0])
    tq = 5.0
    for r in seg:
        if r["kind"] == "DES" and r["good"] == good and num(r["kv"].get("tq")) is not None:
            tq = num(r["kv"]["tq"])
    return {"rows": rows, "dates": sorted(rows), "world": world, "sp": sp, "econ": econ, "subv": subv, "lvl": lvl, "tq": tq}


def week_values(ix, d):
    row = ix["rows"][d]["kv"]
    s = carried(ix["sp"], d) or {}
    e = carried(ix["econ"], d) or {}
    b = carried(ix["subv"], d) or {}
    wd = carried(ix["world"], d) or {}
    return {
        "il": row.get("il"), "el": row.get("el"), "imp": row.get("imp"), "exp": row.get("exp"), "pd": row.get("pd"),
        "mp": row.get("mp"), "bo": row.get("bo"), "so": row.get("so"), "sh": row.get("sh"), "G": row.get("G"),
        "sp": s.get("sp"), "p": s.get("p"),
        "con": e.get("con"), "gspend": e.get("gspend"), "cspend": e.get("cspend"), "mil": e.get("mil"), "inc": e.get("inc"),
        "subv": b.get("total"),
        "wim": wd.get("wim"), "wex": wd.get("wex"), "wbal": wd.get("wbal"),   # S3 3.2.1: `tl WORLD` (world totals), carried forward like SPRICE
    }


COLS = ["il", "el", "imp", "exp", "pd", "mp", "bo", "so", "sh", "G", "sp", "p", "con", "gspend", "cspend", "mil", "inc", "subv", "wim", "wex", "wbal"]


def fmt_date(d):
    return "%04d-%02d-%02d" % d


def print_table(n, seg, good):
    ix = seg_index(seg, good)
    t0, t1 = seg[0]["t"], seg[-1]["t"]
    d0, d1 = seg[0], seg[-1]
    print("Segment %d  real %s - %s  game %s .. %s  (%d lines, %d %s weeks)" % (
        n, t0, t1, d0["ds"], d1["ds"], len(seg), len(ix["dates"]), good))
    if not ix["dates"]:
        print("  (no tl ROW lines for %s in this segment)" % good)
        return
    print("  " + "wk".rjust(3) + " " + "date".ljust(10) + " " + " ".join(c.rjust(9) for c in COLS))
    for i, d in enumerate(ix["dates"]):
        v = week_values(ix, d)
        print("  " + str(i).rjust(3) + " " + fmt_date(d).ljust(10) + " " + " ".join(str(v[c] if v[c] is not None else DASH).rjust(9) for c in COLS))
    for r in ix["lvl"]:
        print("  LVL %s %s %s" % (r["ds"], good, r["extra"]))
    print("  tq=%g (latest tl DES, default 5)" % ix["tq"])


def compare(segs, a, b, good):
    for label, k in (("A", a), ("B", b)):
        if not (1 <= k <= len(segs)):
            sys.exit("segment %s=%d out of range 1..%d" % (label, k, len(segs)))
    ia, ib = seg_index(segs[a - 1], good), seg_index(segs[b - 1], good)
    tq = ib["tq"] if ib["dates"] else ia["tq"]
    print("Compare %s: segment %d (A) vs segment %d (B), difference = B - A, trade step tq=%g" % (good, a, b, tq))
    keys = ["imp", "exp", "pd", "sp", "con", "gspend", "cspend", "subv"]
    for wk in (8, 13):
        print("week %d:" % wk)
        va = week_values(ia, ia["dates"][wk]) if len(ia["dates"]) > wk else None
        vb = week_values(ib, ib["dates"][wk]) if len(ib["dates"]) > wk else None
        if va is None or vb is None:
            print("  missing week %d in segment %s" % (wk, "A" if va is None else "B"))
            continue
        print("  dates A %s  B %s" % (fmt_date(ia["dates"][wk]), fmt_date(ib["dates"][wk])))
        for k in keys:
            x, y = num(va[k]), num(vb[k])
            diff = DASH if x is None or y is None else "%.4f" % (y - x)
            flag = ""
            if k in ("imp", "exp") and x is not None and y is not None:
                flag = "  > one trade step" if abs(y - x) > tq else "  within one trade step"
            print("  %-7s A=%-10s B=%-10s diff=%s%s" % (k, va[k] if va[k] is not None else DASH, vb[k] if vb[k] is not None else DASH, diff, flag))


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    path, good, tfrom, tto, cmp_ = argv[0], "iron", None, None, None
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--good":
            good = argv[i + 1]; i += 2
        elif a == "--from":
            tfrom = argv[i + 1]; i += 2
        elif a == "--to":
            tto = argv[i + 1]; i += 2
        elif a == "--compare":
            cmp_ = (int(argv[i + 1]), int(argv[i + 2])); i += 3
        else:
            sys.exit("unknown argument %s" % a)
    recs = parse(path, tfrom, tto)
    if not recs:
        print("no matching tl lines")
        return 0
    kinds = {}
    for r in recs:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    segs = split_segments(recs)
    print("lines: " + ", ".join("%s %d" % (k, kinds.get(k, 0)) for k in ("ROW", "DES", "SPRICE", "ECON", "SUBV", "LVL", "WEEK")) + "; segments: %d" % len(segs))
    for n, seg in enumerate(segs, 1):
        print_table(n, seg, good)
    if cmp_:
        compare(segs, cmp_[0], cmp_[1], good)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
