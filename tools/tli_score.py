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

Review fixes H06 / H13 (compare like with like): the card's Treasury / Net are the SETTLED week at the heading volume, py is a heading.
  week 13: treasury vs the model's 13-week average Tc/13 from the decision's `tl FCAST` line (same good, direction, to = new level, dated 0..7 days
  before the change; else scored only when py = 0), net only when py = 0, imports vs share13 x py (0.5 growth, SH_STOP[2] stop / shrink).
  week 26: settled forecast vs the average of weeks 14..26 = (tre - 13 c13t) / (wk - 13). Old rows (no c13, cf 99): labelled legacy.
  Rows with tag 4 / 5 / 6 (cannot attribute / no baseline / cannot judge) are listed "not scored"; the 'about zero' eps is per metric.

Usage: python tools/tli_score.py [LOG ...]      (default: the Trade Lab rotation-proof copy tl_capture.log)
       python tools/tli_score.py --selftest
       python tools/tli_score.py --judgement [LOG ...]   (origins of decisions + replay check of the logged scorecard)
"""
import os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli HIST ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
FULL_WEEKS = 26
CARD_WEEKS = 13
END_WORDS = {1: "changed again", 2: "all slots busy", 3: "cannot judge (trade law changed)", 4: "cannot judge (market owner changed)", 6: "cannot judge (Trade Lab was off)", 7: "cannot judge (market shock)"}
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


MONTH_N = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
DEC_LINE = re.compile(r": tli DEC ([A-Z][a-z]+ \d+, \d+) (\w+) (imp|exp) (\d+) -> (\d+) ")
FCAST_LINE = re.compile(r": tl FCAST ([A-Z][a-z]+ \d+, \d+) (\w+) (imp|exp) from=(\d+) to=(\d+) .*?\bTc=(-?[\d.]+)")
# share of the heading volume change reached at week 13 (tl_v2.py SH_GROW[2] growth, SH_STOP[2] stop / shrink)
SH13_GROW, SH13_STOP = 0.5, 1.0
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import tl_v2 as _v2
    SH13_GROW, SH13_STOP = _v2.SH_GROW[2], _v2.SH_STOP[2]
except Exception:
    pass
NOSCORE_TAG = {4: "cannot attribute", 5: "no baseline", 6: "cannot judge"}


def gdate(s):
    """'March 31, 1836' -> datetime.date (None if unreadable)"""
    import datetime
    m = re.match(r"([A-Za-z]+) (\d+), (\d+)", s)
    if not m or m.group(1)[:3].lower() not in MONTH_N:
        return None
    try:
        return datetime.date(int(m.group(3)), MONTH_N.index(m.group(1)[:3].lower()) + 1, int(m.group(2)))
    except ValueError:
        return None


def eps_for(pred, meas):
    """'about zero' for ONE metric: only that metric's own forecast and measured value (never another metric's)"""
    return max(1.0, 0.02 * max(abs(pred), abs(meas)))


def fcast_tc(h, decs, fcs):
    """13-week treasury SUM Tc the model logged for this decision: FCAST of the same good and direction with to = the new level,
    dated within 7 days before or on the change date (change date = the matching DEC line, else HIST date - wk weeks); the latest."""
    import datetime
    hd = gdate(h["date"])
    if hd is None:
        return None
    tok = "exp" if int(h.get("d", 0)) else "imp"
    wk = max(int(h.get("wk", 0)), 1)
    best = None
    for dd, g, t, o, n in decs:
        if g == h["good"] and t == tok and o == int(h.get("o", -1)) and n == int(h.get("n", -1)) and dd <= hd:
            gap = abs((hd - dd).days - 7 * wk)
            if best is None or gap < best[0]:
                best = (gap, dd)
    chg = best[1] if best and best[0] <= 14 else hd - datetime.timedelta(days=7 * wk)
    cand = [(fd, tc) for fd, g, t, n, tc in fcs if g == h["good"] and t == tok and n == int(h.get("n", -1))
            and chg - datetime.timedelta(days=7) <= fd <= chg]
    return max(cand, key=lambda c: c[0])[1] if cand else None


def read_rows(paths):
    names = goods_order()
    rows, decs, fcs = [], [], []
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            raw = raw.rstrip()
            m = LINE.search(raw)
            if m:
                date, rest = m.groups()
                h = {k: float(v) for k, v in KV.findall(rest)}
                if "pk" not in h:
                    continue
                h["date"] = date
                h["good"] = names.get(int(h.get("g", 0)), "good %d" % int(h.get("g", 0)))
                rows.append(h)
                continue
            m = DEC_LINE.search(raw)
            if m and gdate(m.group(1)):
                decs.append((gdate(m.group(1)), m.group(2), m.group(3), int(m.group(4)), int(m.group(5))))
                continue
            m = FCAST_LINE.search(raw)
            if m and gdate(m.group(1)):
                fcs.append((gdate(m.group(1)), m.group(2), m.group(3), int(m.group(5)), float(m.group(6))))
    return rows, decs, fcs


BP_NA = 9e7   # S3 3.14.4 (tracker I 0.9.0): buy / pro / ab / c<X>b / c<X>p at or above this = "no Buyers / Producers split stored" (rows written before)


def split_note(h, wk):
    """S3 3.14.4: the Buyers / Producers split of a finished row, and the check Net = Treasury + Buyers + Producers. None for rows without it."""
    if "buy" not in h or "pro" not in h or h["buy"] >= BP_NA or h["pro"] >= BP_NA:
        return None
    bad = abs(h["tre"] + h["buy"] + h["pro"] - h["net"]) > max(0.05 * wk, 1e-4 * abs(h["net"])) if "tre" in h and "net" in h else False
    return "    split since the change: buyers %+.0f, producers %+.0f over %d weeks (%+.0f / %+.0f a week)%s" % (
        h["buy"], h["pro"], wk, h["buy"] / wk, h["pro"] / wk, "  [Net mismatch: treasury + buyers + producers differs from Net]" if bad else "")


def score(paths):
    rows, decs, fcs = read_rows(paths)
    out, tally = [], {}

    def tl(read, key, verdict_word):
        tally.setdefault(read, {}).setdefault(key, {}).setdefault(verdict_word, 0)
        tally[read][key][verdict_word] += 1

    def metric(read, key, label, pred, meas, out_lines, pred_note="", note=""):
        v = verdict(pred, meas, eps_for(pred, meas))
        out_lines.append("    %s predicted %+.0f%s, measured %+.0f%s  -> %s" % (label, pred, pred_note, meas, note, v))
        tl(read, key, v)

    def imports13(h, dv, out_lines):
        py = h["py"]
        exp13 = (SH13_GROW if py >= 0 else SH13_STOP) * py
        v = verdict(exp13, dv, 1.0)
        out_lines.append("    imports (units):   heading %+.0f (about %d%% of it by week 13), expected at week 13 %+.0f, measured %+.0f  -> %s" % (
            py, round(100 * (SH13_GROW if py >= 0 else SH13_STOP)), exp13, dv, v))
        tl("week 13", "imports", v)

    for h in rows:
        pk, wk = int(h["pk"]), max(int(h.get("wk", 0)), 1)
        end = int(h.get("end", 0))
        cf = int(h.get("cf", 0))
        tag = int(h.get("tag", 0))
        head = "%s %s %s: %s -> %s, %d weeks" % (h["date"], h["good"], "exports" if int(h.get("d", 0)) else "imports",
                                                LV[int(h["o"])] if 0 <= h.get("o", -1) <= 6 else "?", LV[int(h["n"])] if 0 <= h.get("n", -1) <= 6 else "?", wk)
        if pk not in (1, 2):
            out.append(head + ": no prediction (%s)" % {0: "no card", 3: "the card said another level"}.get(pk, "pk %d" % pk))
            continue
        if tag in NOSCORE_TAG:
            out.append(head + ": not scored: %s (tracker verdict %d)" % (NOSCORE_TAG[tag], tag))
            continue
        card = " (%s card)" % ("Go" if pk == 1 else "Test")
        old_style = "c13d" not in h or cf == 99
        if old_style:
            # finished before 3.7.0: a 13-week result, scored once with the final values
            if end != 0:
                out.append(head + ": cut short (%s), not scored" % END_WORDS.get(end, "end %d" % end))
                continue
            out.append(head + card + " [13-week result; legacy: settled forecast vs average since change]")
            tre_w, net_w, dv = h["tre"] / wk, h["net"] / wk, h.get("v", 0.0) - h.get("i0", 0.0)
            metric("week 13", "treasury", "treasury per week:", h["pt"], tre_w, out)
            metric("week 13", "net", "net per week:     ", h["pw"], net_w, out)
            v = verdict(h["py"], dv, 1.0)
            out.append("    imports (units):   predicted %+.0f over 13 weeks, measured %+.0f after %d  -> %s" % (h["py"], dv, wk, v))
            tl("week 13", "imports", v)
            continue
        if end in (3, 4, 6):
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
            out.append("  week 13 (average of the first 13 weeks):")
            py0 = abs(h["py"]) < 0.5      # no volume change: the settled week equals the average
            tc = fcast_tc(h, *(decs, fcs))
            if tc is not None:
                metric("week 13", "treasury", "treasury per week:", tc / 13.0, h["c13t"], out, pred_note=" (model's 13-week average)")
            elif py0:
                metric("week 13", "treasury", "treasury per week:", h["pt"], h["c13t"], out, pred_note=" (settled = average, no volume change)")
            else:
                out.append("    treasury per week: not scored: no 13-week treasury forecast logged (card says %+.0f settled), measured %+.0f" % (h["pt"], h["c13t"]))
            if py0:
                metric("week 13", "net", "net per week:     ", h["pw"], h["c13n"], out, pred_note=" (settled = average, no volume change)")
            else:
                out.append("    net per week:      not scored: the Net forecast is the settled week, not a 13-week average (card %+.0f settled), measured %+.0f" % (h["pw"], h["c13n"]))
            imports13(h, h["c13d"], out)
        if final:
            out.append("  week 26 (average of weeks 14..26 vs the settled forecast):")
            n2 = wk - CARD_WEEKS
            if cf < CARD_WEEKS and n2 > 0:
                metric("week 26", "treasury", "treasury per week:", h["pt"], (h["tre"] - 13 * h["c13t"]) / n2, out, pred_note=" settled")
                metric("week 26", "net", "net per week:     ", h["pw"], (h["net"] - 13 * h["c13n"]) / n2, out, pred_note=" settled")
            else:
                metric("week 26", "treasury", "treasury per week:", h["pt"], h["tre"] / wk, out, pred_note=" settled",
                       note=" (average since change: week 13 checkpoint not complete)")
                metric("week 26", "net", "net per week:     ", h["pw"], h["net"] / wk, out, pred_note=" settled",
                       note=" (average since change: week 13 checkpoint not complete)")
            out.append("    imports (units):   measured %+.0f after %d (the forecast is a heading, no week-26 figure: heading %+.0f)" % (
                h.get("v", 0.0) - h.get("i0", 0.0), wk, h["py"]))
        sn = split_note(h, wk)
        if sn:
            out.append(sn)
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
        "[x]: tli HIST March 3, 1841 d=0 g=25 o=3 n=4 wk=26 tre=13000.00 ind=-15600.00 buy=-8000.00 pro=-7600.00 net=-2600.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0 at=500.00 "
        "c4d=-50.0 c4t=100.00 c4n=0.00 c9d=-150.0 c9t=400.00 c9n=-50.00 c13d=-190.0 c13t=480.00 c13n=-90.00 sw=3 oc=2 cf=0",
        # trade law changed after 7 weeks: cannot judge, week 13 not reached
        "[x]: tli HIST March 3, 1841 d=0 g=25 o=3 n=2 wk=7 tre=10.00 ind=5.00 net=15.00 tag=6 end=3 i0=10.0 v=5.0 pk=2 pt=50.00 pw=10.00 py=30.0 at=1.43 "
        "c4d=1.0 c4t=2.00 c4n=3.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 sw=0 oc=1 cf=0",
        # market owner changed after 15 weeks: cannot judge, but week 13 was reached: scored there (treasury 10 vs 50: smaller; net 40 vs 10: bigger; imports 25 vs 30: close)
        "[x]: tli HIST March 3, 1841 d=1 g=25 o=3 n=2 wk=15 tre=10.00 ind=5.00 net=15.00 tag=6 end=4 i0=10.0 v=5.0 pk=2 pt=50.00 pw=10.00 py=30.0 at=0.67 "
        "c4d=1.0 c4t=2.00 c4n=3.00 c9d=5.0 c9t=6.00 c9n=7.00 c13d=25.0 c13t=10.00 c13n=40.00 sw=0 oc=0 cf=0",
        # slot that was open at the upgrade (cf=5): checkpoint 13 counts, full 26 weeks: week 13 treasury 100 vs 500 (smaller), week 26 close
        "[x]: tli HIST March 3, 1842 d=0 g=26 o=3 n=4 wk=26 tre=13000.00 ind=-15600.00 buy=99999999.00 pro=99999999.00 net=-2600.00 tag=3 end=0 i0=640.0 v=190.0 pk=1 pt=500.00 pw=-100.00 py=-200.0 at=500.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=-150.0 c9t=400.00 c9n=-50.00 c13d=-190.0 c13t=100.00 c13n=-100.00 sw=0 oc=0 cf=5",
        # changed again after 20 weeks (new style): week 13 scored, no week 26
        "[x]: tli HIST March 3, 1843 d=0 g=27 o=3 n=4 wk=20 tre=100.00 ind=0.00 net=100.00 tag=2 end=1 i0=0.0 v=0.0 pk=1 pt=5.00 pw=5.00 py=10.0 at=5.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=10.0 c13t=5.00 c13n=5.00 sw=0 oc=0 cf=0",
    ]
    L += [
        # H06: the model logged a FCAST for the copper change (Tc/13 = 480): week-13 treasury is scored against it
        "[x]: tl FCAST September 2, 1840 copper imp from=3 to=4 target=4 vr=4 x=0 age=1 yc=-200.00 Tc=6240.00 Imm=0.00 Dn=0.00",
        "[x]: tli DEC September 2, 1840 copper imp 3 -> 4 slot=1 rn=4 i0=640.0",
        # no volume change (py = 0): the settled week equals the average, scored normally (treasury 100 vs 105, net 100 vs 95)
        "[x]: tli HIST March 3, 1844 d=0 g=28 o=3 n=4 wk=13 tre=1365.00 ind=0.00 net=1235.00 tag=2 end=0 i0=10.0 v=10.0 pk=1 pt=100.00 pw=100.00 py=0.0 at=105.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=105.00 c13n=95.00 sw=5 oc=0 cf=0",
        # tag 4 (cannot attribute), end 0: never scored
        "[x]: tli HIST March 3, 1845 d=0 g=29 o=3 n=4 wk=26 tre=0.00 ind=0.00 net=0.00 tag=4 end=0 i0=10.0 v=10.0 pk=1 pt=100.00 pw=100.00 py=0.0 at=0.00 "
        "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 sw=0 oc=0 cf=0",
    ]
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    rows, out, tally = score([fh.name])
    os.unlink(fh.name)
    txt = "\n".join(out)
    t13, t26 = tally.get("week 13", {}), tally.get("week 26", {})
    ok = (len(rows) == 11
          # week 13 treasury: legacy x2 (close, smaller), copper via FCAST (close), no-volume-change row (close); the rest not scored
          and t13["treasury"] == {"close": 3, "smaller": 1} and t13["net"] == {"close": 2, "wrong way": 1}
          and t13["imports"] == {"bigger": 1, "close": 5}
          # week 26 reads: the two full rows (average of weeks 14..26)
          and t26["treasury"] == {"close": 2} and t26["net"] == {"close": 2} and "imports" not in t26
          and "(the forecast is a heading, no week-26 figure: heading -200)" in txt
          and "not scored: no 13-week treasury forecast logged" in txt
          and "not scored: the Net forecast is the settled week, not a 13-week average" in txt
          and "(model's 13-week average)" in txt and "(settled = average, no volume change)" in txt
          and "cannot judge (tracker verdict 6)" in txt and "not scored: cannot attribute" in txt
          and "cut short (changed again), not scored" in txt and "no card" in txt and "[13-week result; legacy" in txt
          and "[cut short: changed again]" in txt
          # S3 3.14.4: the split is printed for the row that has it, not for the row marked "no split" (BP_NA), and Net agrees
          and txt.count("split since the change") == 1 and "buyers -8000, producers -7600 over 26 weeks (-308 / -292 a week)" in txt
          and "Net mismatch" not in txt)
    bad_row = [x.replace("pro=-7600.00", "pro=-5000.00") if "g=25 o=3 n=4 wk=26" in x else x for x in L]
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh2:
        fh2.write(chr(10).join(bad_row) + chr(10))
    ok = ok and "Net mismatch" in chr(10).join(score([fh2.name])[1])
    os.unlink(fh2.name)
    print("SELFTEST", "PASSED" if ok else "FAILED")
    if not ok:
        print(txt, tally)
    return 0 if ok else 1


# ---------------------------------------------------------------------------------------------------------------------
# --judgement: who made the calls (origins), how they turned out, and a replay check of the logged scorecard
# ---------------------------------------------------------------------------------------------------------------------
JLINE = re.compile(r": tli (HIST|SCORE|SCOREINIT|MISS|DEC) ([A-Z][a-z]+ \d+, \d+) (.*)$")
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
ORIGINS = ["unknown (migrated)", "Auto", "Apply", "you, as advised", "you, other level", "you, no advice", "trade-off, treasury pick", "trade-off, country pick"]   # 6 / 7: S3 3.15.0
SC_T, SC_Y = (1, 2, 3, 6, 7), (4, 5)
FKEYS = ["f%d_%s" % (o, s) for o in range(8) for s in "cemgb"] + ["f_dv", "f_dn", "f_pn", "f_pm", "f_pp", "f_pr"]


def jfloat(s):
    try:
        return float(s)
    except ValueError:
        return 0.0


def jdate(s):
    mo, d, y = re.match(r"([A-Za-z]+) (\d+), (\d+)", s).groups()
    return (int(y), MONTHS.index(mo[:3]) if mo[:3] in MONTHS else 0, int(d))


def jrow(kv, date):
    og = int(kv.get("og", 0))
    return {"og": og if 0 <= og <= 7 else 0, "tag": int(kv.get("tag", 0)), "end": int(kv.get("end", 0)), "an": kv.get("an", 0.0),
            "pk": int(kv.get("pk", 0)), "pw": kv.get("pw", 0.0), "cl": int(kv.get("cl", -1)), "cn": kv.get("cn", 0.0), "date": date}


def replay_row(F, h):
    """add one finished row to the replayed accumulators (same rules as the game)"""
    o = h["og"]
    F["f%d_c" % o] += 1
    if h["tag"] in (5, 6):
        return
    F["f%d_e" % o] += 1
    F["f%d_m" % o] += h["an"]
    if h["end"] == 0 and h["tag"] == 2:
        F["f%d_g" % o] += 1
    if h["end"] == 0 and h["tag"] == 3:
        F["f%d_b" % o] += 1
    if o == 4 and h["cl"] >= 0:
        F["f_dv"] += h["an"] - h["cn"]
        F["f_dn"] += 1
    if h["pk"] in (1, 2):
        F["f_pn"] += 1
        F["f_pm"] += h["an"]
        F["f_pp"] += h["pw"]
        if (h["an"] >= 0 and h["pw"] >= 0) or (h["an"] < 0 and h["pw"] < 0):
            F["f_pr"] += 1


def judge_log(paths):
    R = {"hist": [], "scores": 0, "resynced": 0, "miss": 0, "mism": [], "last": None, "unreadable": []}
    F = {k: 0.0 for k in FKEYS}
    st = {"msh": 0.0, "msn": 0.0, "rows": 0, "miss": 0, "init": False, "prev": None}
    wk_dec, wk_miss = set(), []

    def bad(date, msg):
        R["mism"].append("%s: %s" % (date, msg))

    def flush():
        for date, good in wk_miss:
            if (date, good) in wk_dec:
                bad(date, "MISS for %s but %s had an import change (DEC) that same week" % (good, good))
        del wk_miss[:]
        wk_dec.clear()

    for p in paths:
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            R["unreadable"].append(p)
            continue
        with fh:
            for raw in fh:
                m = JLINE.search(raw.rstrip())
                if not m:
                    continue
                tag, date, rest = m.groups()
                s = {k: jfloat(v) for k, v in KV.findall(rest)}
                if tag == "HIST":
                    h = jrow(s, date)
                    R["hist"].append(h)
                    if st["init"]:
                        replay_row(F, h)
                        st["rows"] += 1
                elif tag == "SCOREINIT":
                    for k in FKEYS:
                        F[k] = s.get(k, 0.0)
                    st.update(msh=0.0, msn=0.0, rows=0, miss=0, init=True)
                elif tag == "DEC":
                    toks = rest.split()
                    if len(toks) >= 2 and toks[1] == "imp":
                        wk_dec.add((date, toks[0]))
                elif tag == "MISS":
                    R["miss"] += 1
                    toks = rest.split()
                    good = toks[0] if toks else "?"
                    wk_miss.append((date, good))
                    ms, w, add = s.get("ms", 0.0), s.get("w", 0.0), s.get("add", 0.0)
                    if ms < 2:
                        bad(date, "MISS %s ms=%g is below 2" % (good, ms))
                    want = w * 2 if round(ms) == 2 else w
                    if abs(add - want) > 0.02:
                        bad(date, "MISS %s add=%.2f, expected %.2f (w=%.2f ms=%g)" % (good, add, want, w, ms))
                    if st["init"]:
                        if s.get("held", 0.0) >= 0.5:
                            st["msh"] += add
                        else:
                            st["msn"] += add
                        st["miss"] += 1
                elif tag == "SCORE":
                    flush()
                    R["scores"] += 1
                    R["last"] = s
                    msgs = []
                    d = jdate(date)
                    reload_ = st["prev"] is not None and d < st["prev"]
                    st["prev"] = d
                    g = lambda k: s.get(k, 0.0)
                    # 2: totals add up
                    if "sct_n" in s:
                        for pre, grp in (("sct", SC_T), ("scy", SC_Y)):
                            for fld, src in (("n", "c"), ("e", "e"), ("m", "m")):
                                tot = sum(g("sc%d_%s" % (o, src)) for o in grp)
                                if abs(g("%s_%s" % (pre, fld)) - tot) > 0.05:
                                    msgs.append("%s_%s=%.2f, parts add to %.2f" % (pre, fld, g("%s_%s" % (pre, fld)), tot))
                            for fld in ("g", "b"):
                                tot = sum(g("f%d_%s" % (o, fld)) for o in grp)
                                if abs(g("%s_%s" % (pre, fld)) - tot) > 0.05:
                                    msgs.append("%s_%s=%.2f, f parts add to %.2f" % (pre, fld, g("%s_%s" % (pre, fld)), tot))
                            # 3: average
                            e, mm = g(pre + "_e"), g(pre + "_m")
                            avg = mm / e if e > 0 else 0.0
                            if abs(g(pre + "_a") - avg) > 0.02:
                                msgs.append("%s_a=%.2f, expected %.2f" % (pre, g(pre + "_a"), avg))
                    # 5: prediction read
                    if "sc_pok" in s:
                        pn, pp, pm = g("f_pn"), g("f_pp"), g("f_pm")
                        want = 1 if (pn >= 3 and pp > 0) else 0
                        if int(round(g("sc_pok"))) != want:
                            msgs.append("sc_pok=%g but f_pn=%g f_pp=%.2f" % (g("sc_pok"), pn, pp))
                        elif want and abs(g("sc_pct") - 100 * pm / pp) > 0.5:
                            msgs.append("sc_pct=%.2f, expected %.2f" % (g("sc_pct"), 100 * pm / pp))
                    if not st["init"] or reload_:
                        for k in FKEYS:
                            F[k] = g(k)
                        st.update(msh=g("ms_h"), msn=g("ms_n"), rows=0, miss=0)
                        R["resynced"] += 1
                    else:
                        tol = 0.02 * (st["rows"] + 1)
                        for k in FKEYS:
                            if k in s and abs(s[k] - F[k]) > tol:
                                msgs.append("%s=%.2f, replay gives %.2f" % (k, s[k], F[k]))
                        mt = 0.02 * (st["miss"] + 1)
                        if "ms_h" in s and abs(s["ms_h"] - st["msh"]) > mt:
                            msgs.append("ms_h=%.2f, replay gives %.2f" % (s["ms_h"], st["msh"]))
                        if "ms_n" in s and abs(s["ms_n"] - st["msn"]) > mt:
                            msgs.append("ms_n=%.2f, replay gives %.2f" % (s["ms_n"], st["msn"]))
                        if "ms_t" in s and abs(s["ms_t"] - (g("ms_h") + g("ms_n"))) > 0.02:
                            msgs.append("ms_t=%.2f, ms_h+ms_n=%.2f" % (s["ms_t"], g("ms_h") + g("ms_n")))
                        for o in range(8):
                            for f in "ce":
                                if "sc%d_%s" % (o, f) in s and g("sc%d_%s" % (o, f)) < g("f%d_%s" % (o, f)) - 0.001:
                                    msgs.append("sc%d_%s=%g is below f%d_%s=%g" % (o, f, g("sc%d_%s" % (o, f)), o, f, g("f%d_%s" % (o, f))))
                    if msgs:
                        bad(date, "SCORE " + "; ".join(msgs))
    flush()
    return R


def judgement(paths):
    R = judge_log(paths)
    rows = R["hist"]
    for p in R["unreadable"]:
        print("cannot read %s" % p)

    def avg(xs):
        return "%+.2f" % (sum(xs) / len(xs)) if xs else "-"

    print("Decisions by origin (finished rows: %d)" % len(rows))
    for o in range(8):
        ro = [h for h in rows if h["og"] == o]
        jd = [h for h in ro if h["tag"] not in (5, 6)]
        pr = [h for h in jd if h["pk"] in (1, 2)]
        hit = sum(1 for h in pr if (h["an"] >= 0 and h["pw"] >= 0) or (h["an"] < 0 and h["pw"] < 0))
        good = sum(1 for h in jd if h["end"] == 0 and h["tag"] == 2)
        cost = sum(1 for h in jd if h["end"] == 0 and h["tag"] == 3)
        print("  origin %d %-20s finished %3d, judged %3d, avg measured %s | with prediction %3d: predicted %s vs measured %s, "
              "right direction %s | GOOD %d, COSTS MONEY %d" % (
                  o, ORIGINS[o], len(ro), len(jd), avg([h["an"] for h in jd]), len(pr), avg([h["pw"] for h in pr]),
                  avg([h["an"] for h in pr]), ("%d%%" % round(100.0 * hit / len(pr))) if pr else "-", good, cost))
    for name, grp in (("Trade Lab's calls (1-3, 6-7)", SC_T), ("Your calls (4-5)", SC_Y)):
        jd = [h for h in rows if h["og"] in grp and h["tag"] not in (5, 6)]
        print("%s: %d judged, avg measured %s" % (name, len(jd), avg([h["an"] for h in jd])))
    od = [h for h in rows if h["og"] == 4 and h["cl"] >= 0 and h["tag"] not in (5, 6)]
    print("Other-level calls vs Trade Lab's advice: sum(an - cn) %+.2f (%d rows)" % (sum(h["an"] - h["cn"] for h in od), len(od)))
    L = R["last"]
    if L:
        print("Advice left unused: %.2f (held back %.2f, nobody acted %.2f)" % (L.get("ms_t", 0.0), L.get("ms_h", 0.0), L.get("ms_n", 0.0)))
        if L.get("sc_pok", 0.0) >= 0.5:
            print("Predictions delivered: %.1f%% (%d checks)" % (L.get("sc_pct", 0.0), int(L.get("f_pn", 0))))
        else:
            print("Predictions delivered: not enough checks yet")
    else:
        print("No SCORE line in this log yet.")
    for msg in R["mism"]:
        print("MISMATCH " + msg)
    print("judgement: SCORE lines %d, resynced %d, MISS lines %d, mismatches %d" % (R["scores"], R["resynced"], R["miss"], len(R["mism"])))
    return 1 if R["mism"] else 0


def judgement_selftest():
    import tempfile
    W1, W2, W3 = "March 3, 1840", "March 10, 1840", "March 17, 1840"
    F = {k: 0.0 for k in FKEYS}
    ms = {"h": 0.0, "n": 0.0}
    lines = []

    def put(tag, date, body):
        lines.append("[12:00:00][jomini_effect.cpp:99]: common/scripted_effects/x.txt:%d: tli %s %s %s" % (len(lines) + 1, tag, date, body))

    def fmt(d):
        return " ".join("%s=%.2f" % (k, v) for k, v in d.items())

    def init(date):
        F.update(f0_c=2, f0_e=2, f0_m=1.5, f0_g=1, f3_c=1, f3_e=1, f3_m=4.0, f3_g=1, f_pn=1, f_pm=4.0, f_pp=3.0, f_pr=1)
        put("SCOREINIT", date, fmt({k: F[k] for k in FKEYS}))

    def hist(date, og, tag, end, an, pk=0, pw=0.0, cl=-1, cn=0.0):
        put("HIST", date, "d=0 g=3 o=3 n=4 wk=26 tre=1.00 ind=1.00 net=%.2f tag=%d end=%d i0=1.0 v=2.0 pk=%d pt=0.00 pw=%.2f py=0.0 at=0.00 "
            "an=%.2f c4d=0.0 sw=0 oc=0 cf=0 au=0 og=%d cl=%d cn=%.2f" % (an, tag, end, pk, pw, an, og, cl, cn))
        F["f%d_c" % og] += 1
        if tag not in (5, 6):
            F["f%d_e" % og] += 1
            F["f%d_m" % og] += an
            if end == 0 and tag == 2:
                F["f%d_g" % og] += 1
            if end == 0 and tag == 3:
                F["f%d_b" % og] += 1
            if og == 4 and cl >= 0:
                F["f_dv"] += an - cn
                F["f_dn"] += 1
            if pk in (1, 2):
                F["f_pn"] += 1
                F["f_pm"] += an
                F["f_pp"] += pw
                F["f_pr"] += 1 if (an >= 0) == (pw >= 0) else 0

    def miss(date, good, w, s, held):
        add = w * 2 if s == 2 else w
        put("MISS", date, "%s lvl=3 w=%.2f ms=%d add=%.2f held=%d" % (good, w, s, add, held))
        ms["h" if held else "n"] += add

    def dec(date, good, au, og):
        put("DEC", date, "%s imp 3 -> 4 slot=1 au=%d og=%d cl=3 cn=1.00" % (good, au, og))

    def score(date):
        d = {}
        for o in range(8):
            d["sc%d_c" % o] = F["f%d_c" % o] + 1
            d["sc%d_e" % o] = F["f%d_e" % o] + 1
            d["sc%d_m" % o] = F["f%d_m" % o] + 0.5
        for pre, grp in (("sct", SC_T), ("scy", SC_Y)):
            d[pre + "_n"] = sum(d["sc%d_c" % o] for o in grp)
            d[pre + "_e"] = sum(d["sc%d_e" % o] for o in grp)
            d[pre + "_m"] = sum(d["sc%d_m" % o] for o in grp)
            d[pre + "_a"] = d[pre + "_m"] / d[pre + "_e"] if d[pre + "_e"] > 0 else 0.0
            d[pre + "_g"] = sum(F["f%d_g" % o] for o in grp)
            d[pre + "_b"] = sum(F["f%d_b" % o] for o in grp)
        d["sc_dv"], d["sc_dn"] = F["f_dv"], F["f_dn"]
        ok = F["f_pn"] >= 3 and F["f_pp"] > 0
        d["sc_pok"] = 1 if ok else 0
        d["sc_pct"] = 100 * F["f_pm"] / F["f_pp"] if ok else 0.0
        d["ms_h"], d["ms_n"], d["ms_t"] = ms["h"], ms["n"], ms["h"] + ms["n"]
        d.update({k: F[k] for k in FKEYS})
        put("SCORE", date, fmt(d))

    init(W1)
    # week 1: Auto + Apply rows, auto DEC on grain (no MISS for grain), MISS streak starts on iron
    hist(W1, 1, 2, 0, 2.0)
    hist(W1, 2, 3, 0, -1.0, pk=1, pw=-2.0)
    dec(W1, "grain", 1, 1)
    miss(W1, "iron", 1.5, 2, 0)
    score(W1)
    # week 2: advised row reaches 3 prediction checks, other-level row (feeds f_dv), no-advice row cut short, tag 6 row, streak continues
    hist(W2, 3, 2, 0, 5.0, pk=2, pw=4.0)
    hist(W2, 4, 2, 0, 3.0, pk=3, cl=2, cn=1.0)
    hist(W2, 5, 3, 1, -0.5)
    hist(W2, 2, 6, 3, 9.0, pk=1, pw=1.0)
    miss(W2, "iron", 1.5, 3, 1)
    score(W2)
    snap, snapms = dict(F), dict(ms)
    # week 3: iron acted on (DEC, no MISS for iron)
    dec(W3, "iron", 0, 4)
    score(W3)
    # reload: date goes back, baseline is the earlier state; then one more row
    F.update(snap)
    ms.update(snapms)
    score(W2)
    hist(W3, 1, 2, 0, 1.25)
    score(W3)

    def run(ls):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write("\n".join(ls) + "\n")
        try:
            return judge_log([fh.name])
        finally:
            os.unlink(fh.name)

    def setkv(line, key, val):
        return re.sub(r"\b%s=-?[\d.]+" % key, "%s=%s" % (key, val), line, count=1)

    def nth_score(ls, n):
        return [i for i, x in enumerate(ls) if " tli SCORE " in x][n]

    def getkv(line, key):
        return float(re.search(r"\b%s=(-?[\d.]+)" % key, line).group(1))

    base = run(lines)
    good_ok = (not base["mism"] and base["scores"] == 5 and base["resynced"] == 1 and base["miss"] == 2
               and abs(base["last"]["f_dv"]) < 99 and lines[nth_score(lines, 1)].count("sc_pok=1") == 1)
    if not good_ok:
        print("good log: mismatches %s, scores %d, resynced %d" % (base["mism"], base["scores"], base["resynced"]))
    caught = 0
    variants = {}
    v = list(lines)
    i = next(i for i, x in enumerate(v) if "tli MISS March 10, 1840 iron" in x)
    v.insert(i + 1, "[12:00:00][jomini_effect.cpp:99]: x.txt:1: tli DEC March 10, 1840 iron imp 3 -> 4 slot=1 au=0 og=4 cl=3 cn=1.00")
    variants["a: MISS and DEC imp on the same good the same week"] = v
    v = list(lines)
    i = nth_score(v, 2)
    v[i] = setkv(v[i], "f4_m", "%.2f" % (getkv(v[i], "f4_m") + 10))
    variants["b: SCORE f4_m off by 10"] = v
    v = list(lines)
    i = next(i for i, x in enumerate(v) if " tli MISS " in x and "ms=3" in x)
    v[i] = setkv(v[i], "add", "9.99")
    variants["c: MISS with wrong add"] = v
    v = list(lines)
    i = nth_score(v, 2)
    v[i] = setkv(v[i], "ms_t", "%.2f" % (getkv(v[i], "ms_t") + 1))
    variants["d: ms_t != ms_h + ms_n"] = v
    v = list(lines)
    i = nth_score(v, 2)
    v[i] = setkv(v[i], "sct_a", "99.00")
    variants["e: sct_a wrong"] = v
    v = list(lines)
    i = nth_score(v, 0)
    v[i] = setkv(setkv(v[i], "sc_pok", "1"), "sc_pct", "50.00")
    variants["f: sc_pok=1 with f_pn=2"] = v
    for name, ls in sorted(variants.items()):
        r = run(ls)
        if r["mism"]:
            caught += 1
        else:
            print("NOT CAUGHT: " + name)
    ok = good_ok and caught == len(variants)
    print("JUDGEMENT SELFTEST %s (broken variants caught %d of %d)" % ("PASSED" if ok else "FAILED", caught, len(variants)))
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        a = selftest()
        b = judgement_selftest()
        if a or b:
            print("SELFTEST FAILED")
        sys.exit(1 if (a or b) else 0)
    if sys.argv[1:2] == ["--judgement"]:
        sys.exit(judgement(sys.argv[2:] or [os.path.join(LOGDIR, "tl_capture.log")]))
    sys.exit(main(sys.argv[1:]))
