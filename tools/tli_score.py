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
       python tools/tli_score.py --judgement [LOG ...]   (origins of decisions + replay check of the logged scorecard)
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


# ---------------------------------------------------------------------------------------------------------------------
# --judgement: who made the calls (origins), how they turned out, and a replay check of the logged scorecard
# ---------------------------------------------------------------------------------------------------------------------
JLINE = re.compile(r": tli (HIST|SCORE|SCOREINIT|MISS|DEC) ([A-Z][a-z]+ \d+, \d+) (.*)$")
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
ORIGINS = ["unknown (migrated)", "Auto", "Apply", "you, as advised", "you, other level", "you, no advice"]
FKEYS = ["f%d_%s" % (o, s) for o in range(6) for s in "cemgb"] + ["f_dv", "f_dn", "f_pn", "f_pm", "f_pp", "f_pr"]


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
    return {"og": og if 0 <= og <= 5 else 0, "tag": int(kv.get("tag", 0)), "end": int(kv.get("end", 0)), "an": kv.get("an", 0.0),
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
                        for pre, grp in (("sct", (1, 2, 3)), ("scy", (4, 5))):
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
                        for o in range(6):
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
    for o in range(6):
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
    for name, grp in (("Trade Lab's calls (1-3)", (1, 2, 3)), ("Your calls (4-5)", (4, 5))):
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
        for o in range(6):
            d["sc%d_c" % o] = F["f%d_c" % o] + 1
            d["sc%d_e" % o] = F["f%d_e" % o] + 1
            d["sc%d_m" % o] = F["f%d_m" % o] + 0.5
        for pre, grp in (("sct", (1, 2, 3)), ("scy", (4, 5))):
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
