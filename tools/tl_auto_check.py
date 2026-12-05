#!/usr/bin/env python3
"""Replay the automatic-changes rules (S3 3.8.0, rehearsal) from the game log and confirm every weekly pick.

Reads `tl AUTO` (one per weekly check) and `tl AUTOC` (one per step-1 candidate: a Go import card with Net >= 0 and treasury >= 0,
IsValid target, not muted, market owner) lines, and `tli WEEK` lines for the law / market-owner pause. For every week it recomputes:
  candidate reason r: 1 changed in the last 26 weeks (chg = weeks since the last import level change),
                      2 a finished check said "no effect" / "costs money" for a step in the same direction < 52 weeks ago (nl = weeks since, nd = its direction),
                      3 a rehearsal pick on this good < 26 weeks ago (virtual lock; replayed from earlier AUTO picks),
                      4 not the same target at the previous scan (hold = the remembered gen x 10 + target, logged as read before the update),
                      0 eligible;
  the pick: best Net among r = 0, ties to the first good in the list (AUTOC lines come in list order);
  why: 5 mode not rehearsal, 4 paused (wk < pause), 3 four open, 0 pick, 2 some candidate only waits for the hold, 1 otherwise;
  open: virtual picks younger than 26 weeks (after the pick of this week).
Step 1 itself (which cards qualify) is not in the log in full; the checker only confirms w >= 0, a >= 0 and to != L for every logged candidate.
After a save reload (the scan number goes back) the virtual locks of the reloaded save are unknown to the checker until it has seen 26
continuous weeks or an AUTOINIT line; r = 3 / open are then accepted as logged and counted as "unverified".

Usage: python tools/tl_auto_check.py [LOG ...]   (default: logs/tl_capture.log)
       python tools/tl_auto_check.py --selftest
"""
import os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": (tli?) (AUTO|AUTOC|AUTOINIT|WEEK) ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
LOCK_WK, NOFX_WK, MAX_OPEN, PAUSE_WK = 26, 52, 4, 4


def kv(t):
    return {k: float(v) for k, v in KV.findall(t)}


def check(paths):
    weeks = []           # (date, auto kv, [(good, kv)], init_seen)
    tliweek = {}         # date -> kv of tli WEEK
    cands, init = [], False
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            if " tl" not in raw:
                continue
            m = LINE.search(raw.rstrip())
            if not m:
                continue
            src, tag, date, rest = m.groups()
            if src == "tli":
                if tag == "WEEK":
                    tliweek[date] = kv(rest)
                continue
            if tag == "AUTOINIT":
                init = True
            elif tag == "AUTOC":
                g = rest.split(" ", 1)[0]
                cands.append((g, kv(rest)))
            elif tag == "AUTO":
                a = kv(rest)
                weeks.append((date, a, [c for c in cands if c[1].get("gen") == a.get("gen")], init))
                cands, init = [], False
    st = dict(weeks=0, picks=0, bad=0, unverified=0, cand=0)
    msgs = []
    vlock = {}           # good -> (wk, target) of rehearsal picks
    known = False
    since = 0            # continuous weeks seen since the last reload
    last_gen = None
    for date, a, cs, init_seen in weeks:
        gen, wk = int(a["gen"]), int(a["wk"])
        if last_gen is not None and gen <= last_gen:      # reload: the save's locks are unknown
            vlock, known, since = {}, False, 0
        if init_seen:
            vlock, known = {}, True
        last_gen = gen
        since += 1
        if since > LOCK_WK:
            known = True
        st["weeks"] += 1
        bad = []
        vlock = {g: v for g, v in vlock.items() if wk - v[0] < LOCK_WK}
        md = int(a["mode"])
        best, pick, nh = -1.0, 0, 0
        order = []
        for g, c in cs:
            st["cand"] += 1
            order.append(g)
            if c["w"] < 0 or c["a"] < 0 or int(c["to"]) == int(c["L"]):
                bad.append("%s is not a step-1 candidate (w=%s a=%s L=%s to=%s)" % (g, c["w"], c["a"], int(c["L"]), int(c["to"])))
            to, L = int(c["to"]), int(c["L"])
            d = 1 if to > L else 2
            chg, nl, nd = int(c["chg"]), int(c["nl"]), int(c["nd"])
            if 0 <= chg < LOCK_WK:
                r = 1
            elif nl >= 0 and nl < NOFX_WK and nd == d:
                r = 2
            elif g in vlock or (not known and int(c["r"]) == 3):
                r = 3
                if g not in vlock:
                    st["unverified"] += 1
            elif int(c["hold"]) != (gen - 1) * 10 + to:
                r = 4
            else:
                r = 0
            if int(c["dir"]) != d:
                bad.append("%s direction %d, expected %d" % (g, int(c["dir"]), d))
            if r != int(c["r"]):
                bad.append("%s r=%d, expected %d" % (g, int(c["r"]), r))
            if r == 4:
                nh += 1
            if r == 0 and c["w"] > best:
                best, pick = c["w"], g
        n_open = len(vlock)
        if md != 1:
            why = 5
        elif wk < int(a["pause"]):
            why = 4
        elif n_open >= MAX_OPEN:
            why = 3
        elif pick:
            why = 0
        elif nh > 0:
            why = 2
        else:
            why = 1
        if not known and int(a["why"]) == 3 and why != 3:
            why = 3
            st["unverified"] += 1
        if why != int(a["why"]):
            bad.append("why=%d, expected %d" % (int(a["why"]), why))
        if md == 1 and int(a["n1"]) != len(cs):
            bad.append("n1=%d but %d AUTOC lines" % (int(a["n1"]), len(cs)))
        tw = tliweek.get(date)
        if tw and (tw.get("lawchg") == 1 or tw.get("ownchg") == 1) and int(a["pause"]) != wk + PAUSE_WK:
            bad.append("law / owner change this week but pause=%d (expected %d)" % (int(a["pause"]), wk + PAUSE_WK))
        if why == 0:
            st["picks"] += 1
            c = dict(cs)[pick]
            vlock[pick] = (wk, int(c["to"]))
            if int(a["to"]) != int(c["to"]) or int(a["from"]) != int(c["L"]) or abs(a["net"] - c["w"]) > 0.02:
                bad.append("pick fields differ from %s's candidate line" % pick)
        exp_open = len(vlock)
        if known and int(a["open"]) != exp_open:
            bad.append("open=%d, expected %d" % (int(a["open"]), exp_open))
        if not known and why == 0 and int(a["open"]) < exp_open:
            bad.append("open=%d below the replayed %d" % (int(a["open"]), exp_open))
        lp = int(a["pick"])
        if why == 0 and (lp <= 0 or not order or pick not in order):
            bad.append("pick index %d but no eligible candidate" % lp)
        if why != 0 and lp != 0:
            bad.append("pick=%d although why=%d" % (lp, why))
        a["_pick"] = pick if why == 0 else None
        if bad:
            st["bad"] += 1
            msgs.append("%s gen %d: %s" % (date, gen, "; ".join(bad)))
    return st, msgs, weeks


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "tl_capture.log")]
    st, msgs, weeks = check(paths)
    for m in msgs[:60]:
        print(m)
    for date, a, cs, _ in weeks[-8:]:
        print("%s why=%d pick=%s candidates=%s" % (date, int(a["why"]), a.get("_pick") or "-", ",".join("%s:r%d" % (g, int(c["r"])) for g, c in cs) or "-"))
    print("weeks %d, picks %d, candidates %d, mismatches %d, unverified (after a reload) %d" % (
        st["weeks"], st["picks"], st["cand"], st["bad"], st["unverified"]))
    return 1 if st["bad"] else 0


def selftest():
    import tempfile
    D = ["January %d, 1850" % d for d in range(1, 29)]
    L, gen, wk = [], 100, 500

    def week(i, cands, why, pick=0, frm=0, to=0, net=0.0, op=0, pause=0, mode=1, n1=None):
        g_, w_ = gen + i, wk + i
        out = []
        for g, c in cands:
            out.append("[x]: tl AUTOC %s %s gen=%d L=%d to=%d w=%.2f a=%.2f r=%d chg=%d nl=%d nd=%d dir=%d hold=%d" % (
                D[i], g, g_, c["L"], c["to"], c["w"], c.get("a", 5.0), c["r"], c.get("chg", -1), c.get("nl", -1), c.get("nd", 0),
                1 if c["to"] > c["L"] else 2, c.get("hold", -1)))
        out.append("[x]: tl AUTO %s mode=%d gen=%d wk=%d why=%d pick=%d from=%d to=%d net=%.2f tre=1.00 best=%d n1=%d nlock=0 nhold=0 open=%d pause=%d mat=1.00 ks=0" % (
            D[i], mode, g_, w_, why, pick, frm, to, net, pick, len(cands) if n1 is None else n1, op, pause))
        return out

    L.append("[x]: tl AUTOINIT %s set=16" % D[0])
    # week 0: two candidates, both first seen -> hold
    L += week(0, [("ammunition", dict(L=5, to=4, w=150, r=4)), ("paper", dict(L=4, to=3, w=90, r=4))], why=2)
    # week 1: both held -> ammunition (higher Net) picked
    L += week(1, [("ammunition", dict(L=5, to=4, w=150, r=0, hold=(gen + 0) * 10 + 4)), ("paper", dict(L=4, to=3, w=90, r=0, hold=(gen + 0) * 10 + 3))],
              why=0, pick=1, frm=5, to=4, net=150, op=1)
    # week 2: ammunition locked by its virtual pick, paper eligible and picked; iron changed 3 weeks ago; tools has a no-effect lock in the same direction
    L += week(2, [("ammunition", dict(L=5, to=4, w=150, r=3, hold=(gen + 1) * 10 + 4)), ("paper", dict(L=4, to=3, w=90, r=0, hold=(gen + 1) * 10 + 3)),
                  ("iron", dict(L=4, to=3, w=500, r=1, chg=3)), ("tools", dict(L=5, to=4, w=40, r=2, nl=10, nd=2))], why=0, pick=2, frm=4, to=3, net=90, op=2)
    # week 3: law change -> paused
    L.append("[x]: tli WEEK %s I 0.4.0 wk=9 law=1 lawchg=1 owner=1 ownchg=0 open=0" % D[3])
    L += week(3, [], why=4, pause=wk + 3 + 4, op=2)
    # week 4: switched off
    L += week(4, [], why=5, mode=0, op=2, pause=wk + 3 + 4, n1=0)
    good = "\n".join(L) + "\n"
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write(good)
    st, msgs, _ = check([fh.name])
    os.unlink(fh.name)
    ok = st["weeks"] == 5 and st["picks"] == 2 and st["bad"] == 0
    if not ok:
        print(st, msgs)
    # broken variants must be caught
    broken = [
        good.replace("ammunition gen=%d L=5 to=4 w=150.00 a=5.00 r=3" % (gen + 2), "ammunition gen=%d L=5 to=4 w=150.00 a=5.00 r=0" % (gen + 2)),   # lock ignored
        good.replace("tl AUTO %s mode=1 gen=%d wk=%d why=2" % (D[0], gen, wk), "tl AUTO %s mode=1 gen=%d wk=%d why=1" % (D[0], gen, wk)),   # wrong reason
        good.replace("pause=%d mat" % (wk + 7), "pause=0 mat", 1),                                                                       # pause missing
    ]
    caught = 0
    for b in broken:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(b)
        s2, m2, _ = check([fh.name])
        os.unlink(fh.name)
        caught += 1 if s2["bad"] > 0 else 0
    ok = ok and caught == len(broken)
    print("SELFTEST", "PASSED" if ok else "FAILED", "(broken variants caught %d of %d)" % (caught, len(broken)))
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
