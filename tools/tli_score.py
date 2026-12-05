#!/usr/bin/env python3
"""Score Trade Lab's predictions against what the tracker measured ("predict and measure", S3 3.6.0).

Reads `tli HIST` lines (one per finished or cut decision) from the game log. A row with pk 1 (Go card) or 2 (Test card)
carries the card numbers Trade Lab showed for exactly the level that was set:
  pt  Treasury per week (settled week), pw  Net per week, py  import change in units over 13 weeks.
The tracker measured, over wk weeks after the change: tre / ind / net = sums since the change, i0 = imports before, v = imports now.
Compared per week (money) and in units (imports). Rows cut short (end 1 changed again, end 2 all slots busy) are listed but not scored.
Rows from builds before S3 3.6.0 have no pk and are skipped.

Usage: python tools/tli_score.py [LOG ...]      (default: the Trade Lab rotation-proof copy tl_capture.log)
       python tools/tli_score.py --selftest
"""
import os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli HIST ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
FULL_WEEKS = 13
LV = ["max tariff", "high tariff", "low tariff", "none", "low subvention", "high subvention", "max subvention"]


def goods_order():
    """good index 1..50 as in tli_gen.py (common/goods/00_goods.txt order, goods with a traded_quantity)."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import tli_gen
        return {i: g for g, i in tli_gen.GI.items()}
    except Exception:
        return {}


def sign(x, eps):
    return 0 if abs(x) <= eps else (1 if x > 0 else -1)


def verdict(pred, meas, eps):
    """same direction and size within a factor 2 -> close; same direction -> right way; else wrong way. eps = 'about zero'."""
    sp, sm = sign(pred, eps), sign(meas, eps)
    if sp == 0 and sm == 0:
        return "close"
    if sp != sm:
        return "wrong way"
    r = abs(meas) / abs(pred) if pred else float("inf")
    return "close" if 0.5 <= r <= 2.0 else ("bigger" if r > 2.0 else "smaller")


def score(paths):
    names = goods_order()
    rows = []
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            m = LINE.search(raw.rstrip())
            if not m:
                continue
            date, rest = m.groups()
            h = {k: float(v) for k, v in KV.findall(rest)}
            if "pk" not in h:
                continue
            h["date"] = date
            h["good"] = names.get(int(h.get("g", 0)), "good %d" % int(h.get("g", 0)))
            rows.append(h)
    out, tally = [], {}
    for h in rows:
        pk, wk = int(h["pk"]), max(int(h.get("wk", 0)), 1)
        head = "%s %s %s: %s -> %s, %d weeks" % (h["date"], h["good"], "exports" if int(h.get("d", 0)) else "imports",
                                                LV[int(h["o"])] if 0 <= h.get("o", -1) <= 6 else "?", LV[int(h["n"])] if 0 <= h.get("n", -1) <= 6 else "?", wk)
        if pk not in (1, 2):
            out.append(head + ": no prediction (%s)" % {0: "no card", 3: "the card said another level"}.get(pk, "pk %d" % pk))
            continue
        if int(h.get("end", 0)) != 0:
            out.append(head + ": cut short (%s), not scored" % ("changed again" if int(h["end"]) == 1 else "all slots busy"))
            continue
        tre_w, net_w = h["tre"] / wk, h["net"] / wk
        dv = h.get("v", 0.0) - h.get("i0", 0.0)
        eps_m = max(1.0, 0.02 * max(abs(h["pt"]), abs(h["pw"])))
        vt = verdict(h["pt"], tre_w, eps_m)
        vn = verdict(h["pw"], net_w, eps_m)
        vv = verdict(h["py"], dv, 1.0)
        for k, v in (("treasury", vt), ("net", vn), ("imports", vv)):
            tally.setdefault(k, {}).setdefault(v, 0)
            tally[k][v] += 1
        out.append(head + " (%s card)" % ("Go" if pk == 1 else "Test"))
        out.append("    treasury per week: predicted %+.0f, measured %+.0f  -> %s" % (h["pt"], tre_w, vt))
        out.append("    net per week:      predicted %+.0f, measured %+.0f  -> %s" % (h["pw"], net_w, vn))
        out.append("    imports (units):   predicted %+.0f over 13 weeks, measured %+.0f after %d  -> %s" % (h["py"], dv, wk, vv))
    return rows, out, tally


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "tl_capture.log")]
    rows, out, tally = score(paths)
    print("\n".join(out) if out else "no finished decisions with prediction fields (builds before S3 3.6.0 do not log them)")
    for k in ("treasury", "net", "imports"):
        if k in tally:
            print("%-9s %s" % (k, ", ".join("%s %d" % kv for kv in sorted(tally[k].items()))))
    return 0


def selftest():
    import tempfile
    L = [
        # Go card: treasury +500 a week predicted, measured 13 weeks summing to 6500 (500 a week); net -100 vs -1300/13 = -100; imports -200 vs -450 (bigger)
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=6 n=3 wk=13 tre=6500.00 ind=-7800.00 net=-1300.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0",
        # Test card cut short
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=3 n=4 wk=5 tre=-10.00 ind=5.00 net=-5.00 tag=0 end=1 i0=0.0 v=0.0 pk=2 pt=-50.00 pw=10.00 py=30.0",
        # no card
        "[x]: tli HIST March 3, 1840 d=1 g=23 o=3 n=2 wk=13 tre=10.00 ind=5.00 net=15.00 tag=2 end=0 i0=10.0 v=5.0 pk=0 pt=0.00 pw=0.00 py=0.0",
        # old build: no pk, skipped
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=3 n=4 wk=13 tre=1.00 ind=1.00 net=2.00 tag=2 end=0",
    ]
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    rows, out, tally = score([fh.name])
    os.unlink(fh.name)
    ok = (len(rows) == 3 and tally["treasury"] == {"close": 1} and tally["net"] == {"close": 1} and tally["imports"] == {"bigger": 1}
          and any("cut short" in o for o in out) and any("no card" in o for o in out))
    print("SELFTEST", "PASSED" if ok else "FAILED")
    if not ok:
        print("\n".join(out), tally)
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
