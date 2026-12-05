#!/usr/bin/env python3
"""Score Trade Lab's predictions against what the tracker measured ("predict and measure", S3 3.6.0).

Reads `tli HIST` lines (one per finished or cut decision) from the game log. A row with pk 1 (Go card) or 2 (Test card)
carries the card numbers Trade Lab showed for exactly the level that was set:
  pt  Treasury per week (settled week), pw  Net per week, py  import change in units over 13 weeks.
S3 3.7.0 tracks 26 weeks ("6-month check") and keeps the numbers frozen at weeks 4, 9 and 13, so every row with a prediction
is scored up to twice, and the tally is kept per read:
  "week 13"  the frozen week-13 checkpoint (c13t = treasury per week, c13n = net per week, c13d = import change in units),
             only when it was reached (cf < 13 <= wk). py is a 13-week prediction, so it is compared with c13d here.
  "week 26"  the final values of a full run (end 0, wk >= 26): tre / wk, net / wk, v - i0. pt / pw are per week and are compared
             again; py is shown next to the final import change, labeled "(prediction was for 13 weeks)", not scored.
The tracker measured, over wk weeks after the change: tre / ind / net = sums since the change, i0 = imports before, v = imports now.
End codes: 0 full 26 weeks, 1 changed again, 2 cut short (all slots busy), 3 cannot judge: trade law changed,
4 cannot judge: market owner changed. Rows cut short or cannot-judge are listed; they are scored only at week 13 when it was reached.
Old rows (no c13 fields, or cf = 99: finished before 3.7.0, they are 13-week results) keep the old behaviour: scored once with
the final values when end is 0, counted under "week 13". Rows from builds before S3 3.6.0 have no pk and are skipped.

Usage: python tools/tli_score.py [LOG ...]      (default: the Trade Lab rotation-proof copy tl_capture.log)
       python tools/tli_score.py --selftest
"""
import os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli HIST ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
FULL_WEEKS = 26
CARD_WEEKS = 13
END_WORDS = {1: "changed again", 2: "all slots busy", 3: "cannot judge (trade law changed)", 4: "cannot judge (market owner changed)"}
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

    def one(read, tre_w, net_w, dv, h, out_lines, imp_scored=True, note=""):
        eps_m = max(1.0, 0.02 * max(abs(h["pt"]), abs(h["pw"])))
        vt = verdict(h["pt"], tre_w, eps_m)
        vn = verdict(h["pw"], net_w, eps_m)
        pairs = [("treasury", vt), ("net", vn)]
        out_lines.append("    treasury per week: predicted %+.0f, measured %+.0f  -> %s" % (h["pt"], tre_w, vt))
        out_lines.append("    net per week:      predicted %+.0f, measured %+.0f  -> %s" % (h["pw"], net_w, vn))
        if imp_scored:
            vv = verdict(h["py"], dv, 1.0)
            pairs.append(("imports", vv))
            out_lines.append("    imports (units):   predicted %+.0f over 13 weeks, measured %+.0f%s  -> %s" % (h["py"], dv, note, vv))
        else:
            out_lines.append("    imports (units):   measured %+.0f%s (prediction was for 13 weeks: %+.0f)" % (dv, note, h["py"]))
        for k, v in pairs:
            tally.setdefault(read, {}).setdefault(k, {}).setdefault(v, 0)
            tally[read][k][v] += 1

    for h in rows:
        pk, wk = int(h["pk"]), max(int(h.get("wk", 0)), 1)
        end = int(h.get("end", 0))
        cf = int(h.get("cf", 0))
        head = "%s %s %s: %s -> %s, %d weeks" % (h["date"], h["good"], "exports" if int(h.get("d", 0)) else "imports",
                                                LV[int(h["o"])] if 0 <= h.get("o", -1) <= 6 else "?", LV[int(h["n"])] if 0 <= h.get("n", -1) <= 6 else "?", wk)
        if pk not in (1, 2):
            out.append(head + ": no prediction (%s)" % {0: "no card", 3: "the card said another level"}.get(pk, "pk %d" % pk))
            continue
        card = " (%s card)" % ("Go" if pk == 1 else "Test")
        old_style = "c13d" not in h or cf == 99
        if old_style:
            # finished before 3.7.0: a 13-week result, scored once with the final values
            if end != 0:
                out.append(head + ": cut short (%s), not scored" % END_WORDS.get(end, "end %d" % end))
                continue
            out.append(head + card + " [13-week result]")
            one("week 13", h["tre"] / wk, h["net"] / wk, h.get("v", 0.0) - h.get("i0", 0.0), h, out,
                note=" after %d" % wk)
            continue
        if end in (3, 4):
            head = "%s %s %s: %s -> %s, %s after %d weeks" % (h["date"], h["good"], "exports" if int(h.get("d", 0)) else "imports",
                   LV[int(h["o"])] if 0 <= h.get("o", -1) <= 6 else "?", LV[int(h["n"])] if 0 <= h.get("n", -1) <= 6 else "?",
                   END_WORDS[end], wk)
        reach13 = cf < CARD_WEEKS <= wk
        final = end == 0 and wk >= FULL_WEEKS
        if not reach13 and not final:
            out.append(head + (": cut short (%s), not scored" % END_WORDS.get(end, "end %d" % end) if end in (1, 2)
                               else ", not scored (week 13 not reached)"))
            continue
        out.append(head + card + (" [cut short: %s]" % END_WORDS[end] if end in (1, 2) else ""))
        if reach13:
            out.append("  week 13:")
            one("week 13", h["c13t"], h["c13n"], h["c13d"], h, out)
        if final:
            out.append("  week 26:")
            one("week 26", h["tre"] / wk, h["net"] / wk, h.get("v", 0.0) - h.get("i0", 0.0), h, out, imp_scored=False,
                note=" after %d" % wk)
    return rows, out, tally


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "tl_capture.log")]
    rows, out, tally = score(paths)
    print("\n".join(out) if out else "no finished decisions with prediction fields (builds before S3 3.6.0 do not log them)")
    for read in ("week 13", "week 26"):
        for k in ("treasury", "net", "imports"):
            if read in tally and k in tally[read]:
                print("%-8s %-9s %s" % (read, k, ", ".join("%s %d" % kv for kv in sorted(tally[read][k].items()))))
    return 0


def selftest():
    import tempfile
    CK0 = "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00"
    L = [
        # old style (no c13 fields), Go card: treasury +500 a week predicted, measured 13 weeks summing to 6500 (500 a week);
        # net -100 vs -1300/13 = -100; imports -200 vs -450 (bigger). Counted as a "week 13" read
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=6 n=3 wk=13 tre=6500.00 ind=-7800.00 net=-1300.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0",
        # old style Test card cut short
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=3 n=4 wk=5 tre=-10.00 ind=5.00 net=-5.00 tag=0 end=1 i0=0.0 v=0.0 pk=2 pt=-50.00 pw=10.00 py=30.0",
        # no card
        "[x]: tli HIST March 3, 1840 d=1 g=23 o=3 n=2 wk=13 tre=10.00 ind=5.00 net=15.00 tag=2 end=0 i0=10.0 v=5.0 pk=0 pt=0.00 pw=0.00 py=0.0",
        # old build: no pk, skipped
        "[x]: tli HIST March 3, 1840 d=0 g=23 o=3 n=4 wk=13 tre=1.00 ind=1.00 net=2.00 tag=2 end=0",
        # 3.7.0 row marked 99 (finished before 3.7.0): old behaviour, a 13-week result (treasury 300/wk predicted vs 100/wk: smaller; net wrong way; imports close)
        "[x]: tli HIST March 3, 1840 d=0 g=24 o=3 n=4 wk=13 tre=1300.00 ind=0.00 net=1300.00 tag=2 end=0 i0=10.0 v=60.0 pk=1 pt=300.00 pw=-200.00 py=45.0 at=100.00 " + CK0 + " sw=0 oc=0 cf=99",
        # full 26 weeks: week 13 = treasury 480 (pred 500: close), net -90 (pred -100: close), imports -190 (pred -200: close);
        # week 26 = treasury 13000/26 = 500 (close), net -2600/26 = -100 (close), imports -450 shown, not scored
        "[x]: tli HIST March 3, 1841 d=0 g=25 o=3 n=4 wk=26 tre=13000.00 ind=-15600.00 net=-2600.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0 at=500.00 "
        "c4d=-50.0 c4t=100.00 c4n=0.00 c9d=-150.0 c9t=400.00 c9n=-50.00 c13d=-190.0 c13t=480.00 c13n=-90.00 sw=3 oc=2 cf=0",
        # trade law changed after 7 weeks: cannot judge, week 13 not reached
        "[x]: tli HIST March 3, 1841 d=0 g=25 o=3 n=2 wk=7 tre=10.00 ind=5.00 net=15.00 tag=6 end=3 i0=10.0 v=5.0 pk=2 pt=50.00 pw=10.00 py=30.0 at=1.43 "
        "c4d=1.0 c4t=2.00 c4n=3.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 sw=0 oc=1 cf=0",
        # market owner changed after 15 weeks: cannot judge, but week 13 was reached: scored there (treasury 10 vs 50: smaller; net 40 vs 10: bigger; imports 25 vs 30: close)
        "[x]: tli HIST March 3, 1841 d=1 g=25 o=3 n=2 wk=15 tre=10.00 ind=5.00 net=15.00 tag=6 end=4 i0=10.0 v=5.0 pk=2 pt=50.00 pw=10.00 py=30.0 at=0.67 "
        "c4d=1.0 c4t=2.00 c4n=3.00 c9d=5.0 c9t=6.00 c9n=7.00 c13d=25.0 c13t=10.00 c13n=40.00 sw=0 oc=0 cf=0",
        # slot that was open at the upgrade (cf=5): checkpoint 13 counts, full 26 weeks: week 13 treasury 100 vs 500 (smaller), week 26 close
        "[x]: tli HIST March 3, 1842 d=0 g=26 o=3 n=4 wk=26 tre=13000.00 ind=-15600.00 net=-2600.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0 at=500.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=-150.0 c9t=400.00 c9n=-50.00 c13d=-190.0 c13t=100.00 c13n=-100.00 sw=0 oc=0 cf=5",
        # changed again after 20 weeks (new style): week 13 scored, no week 26
        "[x]: tli HIST March 3, 1843 d=0 g=27 o=3 n=4 wk=20 tre=100.00 ind=0.00 net=100.00 tag=2 end=1 i0=0.0 v=0.0 pk=1 pt=5.00 pw=5.00 py=10.0 at=5.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=10.0 c13t=5.00 c13n=5.00 sw=0 oc=0 cf=0",
    ]
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    rows, out, tally = score([fh.name])
    os.unlink(fh.name)
    txt = "\n".join(out)
    t13, t26 = tally.get("week 13", {}), tally.get("week 26", {})
    ok = (len(rows) == 9
          # week 13 reads: old row, 99 row, new full row, owner-changed row, cf=5 row, changed-again row
          and t13["treasury"] == {"close": 3, "smaller": 3} and t13["net"] == {"close": 4, "bigger": 1, "wrong way": 1}
          and t13["imports"] == {"bigger": 1, "close": 5}
          # week 26 reads: the two full rows; imports are not scored there
          and t26["treasury"] == {"close": 2} and t26["net"] == {"close": 2} and "imports" not in t26
          and "(prediction was for 13 weeks: -200)" in txt and "measured -450 after 26" in txt
          and "cannot judge (trade law changed) after 7 weeks, not scored" in txt
          and "cannot judge (market owner changed) after 15 weeks" in txt
          and "cut short (changed again), not scored" in txt and "no card" in txt and "[13-week result]" in txt
          and "[cut short: changed again]" in txt)
    print("SELFTEST", "PASSED" if ok else "FAILED")
    if not ok:
        print(txt, tally)
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
