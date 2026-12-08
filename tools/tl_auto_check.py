#!/usr/bin/env python3
"""Replay the automatic-changes rules (S3 3.8.0 rehearsal, S3 3.9.0 live) from the game log and confirm every weekly pick.

Reads `tl AUTO` (one per weekly check) and `tl AUTOC` (one per step-1 candidate: a Go import card with Net >= 0 and treasury >= 0,
IsValid target, not muted, market owner) lines, `tli WEEK` lines for the law / market-owner pause, and (S3 3.9.0) `tl AUTOAPPLY`,
`tl AUTOKILL` and `tl LVL` lines. For every week it recomputes:
  candidate reason r: 5 you changed an automatic change back: auto never steps this good in this direction again (k = lock bits, 1 toward
                        subsidies, 2 toward tariffs; S3 3.9.0),
                      1 changed in the last 26 weeks (chg = weeks since the last import level change),
                      2 a finished check said "no effect" / "costs money" for a step in the same direction < 52 weeks ago (nl = weeks since, nd = its direction),
                      3 a pick on this good < 26 weeks ago (rehearsal or live; replayed from earlier AUTO picks),
                      4 not the same target at the previous scan (hold = the remembered gen x 10 + target, logged as read before the update),
                      0 eligible;
  the pick: best Net among r = 0, ties to the first good in the list (AUTOC lines come in list order);
  why: 5 mode not rehearsal / live (or switched off by the kill switch this week), 4 paused (wk < pause), 3 four open, 0 pick,
       2 some candidate only waits for the hold, 1 otherwise;
  open: picks younger than 26 weeks (after the pick of this week);
  kill switch: ks = consecutive checks with open automatic evaluations (na > 0) whose summed Net per week anet < -4 x mat; at 2 a live
       save switches off (AUTOKILL live, logged mode 0, why 5, ks 0).
Live (mode 2) picks: exactly one AUTOAPPLY with the pick's good, from and level in the same check, and the next `tl LVL` line of that good's
imports must show from -> level (the weekly level check of the following week). Rehearsal / off weeks must have no AUTOAPPLY.
Step 1 itself (which cards qualify) is not in the log in full; the checker only confirms w >= 0, a >= 0 and to != L for every logged candidate.
After a save reload (the scan number goes back) the locks of the reloaded save are unknown to the checker until it has seen 26
continuous weeks or an AUTOINIT line; r = 3 / open are then accepted as logged and counted as "unverified".

S3 3.15.0 rules v9 (rv=9): candidates are only goods with country label 1 / 2 (lab = 100*rev + 10*country + treasury; 2 only in modes 1 / 3), card code 2..23;
r 7 = the option costs the treasury (a < 0) and -a > cap, r 8 = it costs and the weekly balance nfi < 0 (8 first); r 6 / fh / d1 are gone; x=1 exactly
when r = 0 and country = 2 (AUTOAPPLY exp=1 likewise; no single experiment slot: xf 1, xc 0); the AUTO line carries nfi and cap.

S3 3.16.0 rules v10 (rv=10): only the ORDER in which a week's eligible candidates (r = 0) are applied changes (eligibility, r 7 / 8, x / exp, lab, caps stay as v9).
Country label = tens digit of lab (1 Good, 2 Probably good). Good first, by Net w descending; then Probably good by tn ascending (AUTOC tn= = finished changes of the
candidate's situation type sy=, capped at 20, missing = 0), then w descending. Exact key (higher first, ties: AUTOC list order): Good w + 2500000;
Probably good w/100 - 2500000 - tn*100000. AUTOAPPLY lines carry key= (checked against the computed key within 0.02) and sy=.

Usage: python tools/tl_auto_check.py [LOG ...]   (default: logs/tl_capture.log; several logs oldest first, e.g. debug.5.log .. debug.log)
       python tools/tl_auto_check.py --selftest
"""
import os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
FULL_D = 100   # S3 3.14.17 full-hub stopgap bar (generate.py AU_FULL_D)
LINE = re.compile(r": (tli?) (AUTO|AUTOC|AUTOINIT|AUTOAPPLY|AUTOSKIP|AUTOKILL|AUTOBACK|SET|WEEK|LVL) ([A-Z][a-z]+ \d+, \d+) (.*)$")
LVL = re.compile(r"^(\w+) imp (-?\d+) -> (-?\d+)")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
LOCK_WK, NOFX_WK, MAX_OPEN, PAUSE_WK = 26, 52, 4, 4


def v10_key(c):
    """S3 3.16.0 rules v10 apply-order key (higher first): Good w + 2.5M; Probably good w/100 - 2.5M - tn*100000."""
    cty = (int(c.get("lab", 0)) // 10) % 10
    if cty == 1:
        return c["w"] + 2500000.0
    return c["w"] / 100.0 - 2500000.0 - min(int(c.get("tn", 0)), 20) * 100000.0


def kv(t):
    return {k: float(v) for k, v in KV.findall(t)}


def check(paths):
    weeks = []           # (date, auto kv, [(good, kv)], init_seen, [applies], kill_line, index)
    tliweek = {}         # date -> kv of tli WEEK
    lvls = []            # (index, date, good, from, to) import level changes seen by the weekly level check
    cands, init, applies, kill = [], False, [], None
    skips = []
    mchg = False         # S3 3.14.5: a chip press (tl SET) or the one-time AUTOBACK since the last AUTO line
    n = 0
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            if " tl" not in raw:
                continue
            m = LINE.search(raw.rstrip())
            if not m:
                continue
            n += 1
            src, tag, date, rest = m.groups()
            if src == "tli":
                if tag == "WEEK":
                    tliweek[date] = kv(rest)
                continue
            if tag == "LVL":
                lm = LVL.match(rest)
                if lm:
                    lvls.append((n, date, lm.group(1), int(lm.group(2)), int(lm.group(3))))
            elif tag == "AUTOINIT":
                init = True
            elif tag == "AUTOC":
                g = rest.split(" ", 1)[0]
                cands.append((g, kv(rest)))
            elif tag == "AUTOAPPLY":
                applies.append((rest.split(" ", 1)[0], kv(rest)))
            elif tag == "AUTOSKIP":   # S3 3.16.4: a live pick not applied because the real level was changed by hand since the weekly check
                skips.append((rest.split(" ", 1)[0], kv(rest)))
            elif tag == "AUTOKILL":
                kill = date + " " + rest
            elif tag in ("SET", "AUTOBACK"):
                mchg = True
            elif tag == "AUTO":
                a = kv(rest)
                a["_mchg"] = 1 if mchg else 0
                weeks.append((date, a, [c for c in cands if c[1].get("gen") == a.get("gen")], init,
                              [x for x in applies if x[1].get("gen") == a.get("gen")], kill, n,
                              [g for g, x in skips if x.get("gen") == a.get("gen")]))
                cands, init, applies, kill, mchg, skips = [], False, [], None, False, []
    st = dict(weeks=0, picks=0, bad=0, unverified=0, cand=0, applied=0, lvl_ok=0, lvl_pending=0, kills=0)
    msgs = []
    vlock = {}           # good -> (wk, target) of picks (rehearsal and live)
    known = False
    since = 0            # continuous weeks seen since the last reload
    last_gen = None
    prev_ks = None
    prev_md = None
    xw = None            # S3 3.14.19 rules v8: week of the open experimental full-hub cut (None = unknown / none seen)
    for date, a, cs, init_seen, aps, kill, idx, skipped in weeks:
        gen, wk = int(a["gen"]), int(a["wk"])
        if last_gen is not None and gen <= last_gen:      # reload: the save's locks are unknown
            vlock, known, since, prev_ks, prev_md = {}, False, 0, None, None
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
        rv = int(a.get("rv", 1))   # S3 3.11.0 rules version 2: only the 26-week locks (r 1 / 3), cap 8, Test cards, kill -> rehearsal
        cap = 8 if rv >= 2 else MAX_OPEN
        ccap, nfi = a.get("cap", 0.0), a.get("nfi", 0.0)   # S3 3.15.0 rules v9: weekly cost cap and weekly balance
        xset = set()   # v9: goods tagged as experiments this week
        if rv >= 9:
            if int(a.get("xf", -1)) != 1 or int(a.get("xc", -1)) != 0:
                bad.append("xf=%s xc=%s, expected 1 / 0 (no experiment slot in rules v9)" % (a.get("xf"), a.get("xc")))
            if "nfi" not in a or "cap" not in a:
                bad.append("AUTO line without nfi / cap in rules v9")
        # S3 3.14.5 rules v5 (Raymond: "switching to rehearsal should only be done by me ever"): the mode changes only after a chip press
        if rv >= 5 and prev_md is not None and md != prev_md and not a.get("_mchg"):
            bad.append("mode changed %d -> %d without a chip press" % (prev_md, md))
        prev_md = md
        # kill switch (runs before the decision; a live save it switches off logs mode 0)
        killed = bool(kill and kill.startswith(date) and ("live: switched off" in kill or "live: switched to rehearsal" in kill))
        if "na" in a and rv >= 5:   # S3 3.14.5: the kill switch only logs (would_fire=1) and starts counting again
            cond = a["na"] > 0 and a["anet"] < -4 * a["mat"]
            if kill and kill.startswith(date) and "switched" in kill:
                bad.append("the kill switch changed the mode (rules v5: log only)")
            if prev_ks is not None:
                exp_ks = prev_ks + 1 if cond else 0
                if exp_ks >= 2:
                    if not (kill and kill.startswith(date) and "would_fire=1" in kill):
                        bad.append("ks reached %d but no AUTOKILL would_fire line" % exp_ks)
                    exp_ks = 0
                if int(a["ks"]) != exp_ks:
                    bad.append("ks=%d, expected %d" % (int(a["ks"]), exp_ks))
            prev_ks = int(a["ks"])
        elif "na" in a:
            cond = a["na"] > 0 and a["anet"] < -4 * a["mat"]
            if prev_ks is not None:
                exp_ks = prev_ks + 1 if cond else 0
                if killed:
                    st["kills"] += 1
                    if exp_ks < 2:
                        bad.append("switched off with ks %d (expected 2 in a row)" % exp_ks)
                    exp_ks = 0
                    if md != (1 if rv >= 2 else 0):
                        bad.append("switched off but mode=%d" % md)
                elif exp_ks >= 2 and md >= 2:
                    bad.append("ks reached %d in live mode but no switch-off" % exp_ks)
                if int(a["ks"]) != exp_ks:
                    bad.append("ks=%d, expected %d" % (int(a["ks"]), exp_ks))
            prev_ks = int(a["ks"])
        best, pick, nh = -1.0, 0, 0
        # S3 3.14.19 rules v8: the experiment slot (one open experimental full-hub cut, 26 weeks)
        xfree = int(a.get("xf", 1)) == 1
        if rv == 8 and xw is not None:
            exp_xf = wk - xw >= LOCK_WK
            if exp_xf != xfree:
                bad.append("xf=%d, expected %d (experiment applied week %d)" % (int(a.get("xf", -1)), 1 if exp_xf else 0, xw))
            xfree = exp_xf
        xtaken = None
        order, elig = [], []
        for g, c in cs:
            st["cand"] += 1
            order.append(g)
            if rv == 3 and int(c.get("c", 2)) % 2 == 1:   # S3 3.11.1: Go cards only (rules v3; v4 = 3.12.3 takes Test cards again)
                bad.append("%s is a Test card (c=%d) but auto takes Go cards only" % (g, int(c["c"])))
            if c["w"] < 0 or (rv < 2 and c["a"] < 0) or int(c["to"]) == int(c["L"]):
                bad.append("%s is not a step-1 candidate (w=%s a=%s L=%s to=%s)" % (g, c["w"], c["a"], int(c["L"]), int(c["to"])))
            to, L = int(c["to"]), int(c["L"])
            d = 1 if to > L else 2
            cty = (int(c.get("lab", 0)) // 10) % 10
            if rv >= 9:
                if "lab" not in c:
                    bad.append("%s has no lab field" % g)
                elif cty not in (1, 2):
                    bad.append("%s country label %d is not a candidate (only 1 Good / 2 Probably good)" % (g, cty))
                elif cty == 2 and md not in (1, 3):
                    bad.append("%s Probably good but mode=%d (only modes 1 / 3)" % (g, md))
                if not 2 <= int(c.get("c", 0)) <= 23:
                    bad.append("%s card code c=%s outside 2..23" % (g, c.get("c")))
                if int(c.get("fh", -1)) != -1 or float(c.get("d1", 0)) != 0:
                    bad.append("%s fh=%s d1=%s, expected -1 / 0.00 in rules v9" % (g, c.get("fh"), c.get("d1")))
            chg, nl, nd = int(c["chg"]), int(c["nl"]), int(c["nd"])
            k = int(c.get("k", 0)) if rv < 2 else 0
            if (k // d) % 2 == 1:
                r = 5
            elif 0 <= chg < LOCK_WK:
                r = 1
            elif rv < 2 and nl >= 0 and nl < NOFX_WK and nd == d:
                r = 2
            elif g in vlock or (not known and int(c["r"]) == 3):
                r = 3
                if g not in vlock:
                    st["unverified"] += 1
            elif rv < 2 and int(c["hold"]) != (gen - 1) * 10 + to:
                r = 4
            elif 7 <= rv < 9 and d == 2 and int(c.get("fh", -1)) == 1 and float(c.get("d1", 0)) < FULL_D and not (rv >= 8 and xfree and xtaken is None):
                r = 6   # S3 3.14.17: toward tariff at a full hub with desirability after the change < 100
            else:
                r = 0
            if rv >= 9 and r == 0 and c["a"] < 0:
                r = 8 if nfi < 0 else (7 if -c["a"] > ccap else 0)   # S3 3.15.0: a costing option: 8 balance < 0, 7 over the cost cap
            if rv == 8 and r == 0 and d == 2 and int(c.get("fh", -1)) == 1 and float(c.get("d1", 0)) < FULL_D:
                xtaken = g   # S3 3.14.19: the week's experiment candidate (exempt from the stopgap)
            if rv == 8 and int(c.get("x", 0)) != (1 if xtaken == g else 0):
                bad.append("%s x=%s, expected %d" % (g, c.get("x"), 1 if xtaken == g else 0))
            if rv >= 9:
                if r == 0 and cty == 2:
                    xset.add(g)
                if int(c.get("x", 0)) != (1 if g in xset else 0):
                    bad.append("%s x=%s, expected %d (r=0 and Probably good)" % (g, c.get("x"), 1 if g in xset else 0))
            if int(c["dir"]) != d:
                bad.append("%s direction %d, expected %d" % (g, int(c["dir"]), d))
            if r != int(c["r"]):
                bad.append("%s r=%d, expected %d" % (g, int(c["r"]), r))
            if r == 4:
                nh += 1
            if r == 0:
                elig.append((g, c))
            if r == 0 and c["w"] > best:
                best, pick = c["w"], g
        n_open = len(vlock)
        # S3 3.14.16 rules v6: every unlocked candidate is applied the same week, best Net first (ties: list order), up to the open cap
        if rv >= 10:
            picks = [g for g, c in sorted(elig, key=lambda gc: -v10_key(gc[1]))][:max(0, cap - n_open)]
        elif rv >= 6:
            picks = [g for g, c in sorted(elig, key=lambda gc: -gc[1]["w"])][:max(0, cap - n_open)]
        else:
            picks = [pick] if pick else []
        if rv >= 10 and picks:
            pick = picks[0]   # S3 3.16.0: the AUTO line reports the first applied change (best key), not the best Net
        if md not in (1, 2, 3) or (killed and rv < 2):
            why = 5
        elif wk < int(a["pause"]):
            why = 4
        elif n_open >= cap:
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
        if (md in (1, 2, 3) or killed) and int(a["n1"]) != len(cs):
            bad.append("n1=%d but %d AUTOC lines" % (int(a["n1"]), len(cs)))
        tw = tliweek.get(date)
        if tw and (tw.get("lawchg") == 1 or tw.get("ownchg") == 1) and int(a["pause"]) != wk + PAUSE_WK:
            bad.append("law / owner change this week but pause=%d (expected %d)" % (int(a["pause"]), wk + PAUSE_WK))
        if why == 0:
            st["picks"] += len(picks)
            c = dict(cs)[pick]
            for g in picks:
                vlock[g] = (wk, int(dict(cs)[g]["to"]))
            if rv >= 6 and int(a.get("napp", -1)) != len(picks):
                bad.append("napp=%s, expected %d" % (a.get("napp"), len(picks)))
            if int(a["to"]) != int(c["to"]) or int(a["from"]) != int(c["L"]) or abs(a["net"] - c["w"]) > 0.02:
                bad.append("pick fields differ from %s's candidate line" % pick)
        # S3 3.9.0 live apply
        if why == 0 and md >= 2 and rv >= 6:
            if [g for g, x in aps] != [g for g in picks if g not in skipped]:
                bad.append("AUTOAPPLY %s, expected %s" % (",".join(g for g, x in aps) or "-", ",".join(g for g in picks if g not in skipped)))
            else:
                for g, x in aps:
                    k = picks.index(g)   # S3 3.16.4: k counts the picks, skipped ones included
                    c = dict(cs)[g]
                    st["applied"] += 1
                    if rv >= 8:
                        xe = (g in xset) if rv >= 9 else (xtaken == g)
                        if int(x.get("exp", 0)) != (1 if xe else 0):
                            bad.append("AUTOAPPLY %s exp=%s, expected %d" % (g, x.get("exp"), 1 if xe else 0))
                        if rv == 8 and xtaken == g:
                            xw = wk
                        if rv >= 10 and "key" in x and abs(x["key"] - v10_key(c)) > 0.02:
                            bad.append("AUTOAPPLY %s key=%s, expected %.2f" % (g, x["key"], v10_key(c)))
                        if rv >= 9 and int(x.get("lab", -1)) != int(c.get("lab", 0)):
                            bad.append("AUTOAPPLY %s lab=%s differs from its candidate's lab=%s" % (g, x.get("lab"), int(c.get("lab", 0))))
                    if int(x["from"]) != int(c["L"]) or int(x["lvl"]) != int(c["to"]) or int(x.get("batch", -1)) != wk or int(x.get("k", -1)) != k + 1:
                        bad.append("AUTOAPPLY %s from=%d lvl=%d batch=%s k=%s differs from its candidate (%d -> %d, batch %d, #%d)" % (
                            g, int(x["from"]), int(x["lvl"]), x.get("batch"), x.get("k"), int(c["L"]), int(c["to"]), wk, k + 1))
                    nxt = [v for v in lvls if v[0] > idx and v[2] == g]
                    if not nxt:
                        st["lvl_pending"] += 1
                    elif (nxt[0][3], nxt[0][4]) != (int(x["from"]), int(x["lvl"])):
                        bad.append("after AUTOAPPLY %s %d -> %d the next level check saw %d -> %d (%s)" % (g, int(x["from"]), int(x["lvl"]), nxt[0][3], nxt[0][4], nxt[0][1]))
                    else:
                        st["lvl_ok"] += 1
        elif why == 0 and md >= 2:
            if len(aps) != 1:
                bad.append("live pick but %d AUTOAPPLY lines" % len(aps))
            else:
                g, x = aps[0]
                st["applied"] += 1
                if g != pick or int(x["from"]) != int(a["from"]) or int(x["lvl"]) != int(a["to"]):
                    bad.append("AUTOAPPLY %s %d -> %d differs from the pick %s %d -> %d" % (g, int(x["from"]), int(x["lvl"]), pick, int(a["from"]), int(a["to"])))
                nxt = [v for v in lvls if v[0] > idx and v[2] == g]
                if not nxt:
                    st["lvl_pending"] += 1
                elif (nxt[0][3], nxt[0][4]) != (int(x["from"]), int(x["lvl"])):
                    bad.append("after AUTOAPPLY %s %d -> %d the next level check saw %d -> %d (%s)" % (g, int(x["from"]), int(x["lvl"]), nxt[0][3], nxt[0][4], nxt[0][1]))
                else:
                    st["lvl_ok"] += 1
        elif aps:
            bad.append("AUTOAPPLY although mode=%d why=%d" % (md, why))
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
    for w in weeks[-8:]:
        date, a, cs = w[0], w[1], w[2]
        print("%s mode=%d why=%d pick=%s candidates=%s" % (date, int(a["mode"]), int(a["why"]), a.get("_pick") or "-",
                                                         ",".join("%s:r%d" % (g, int(c["r"])) for g, c in cs) or "-"))
    print("weeks %d, picks %d (applied live %d: level confirmed %d, not yet checked %d), switched off %d, candidates %d, mismatches %d, unverified (after a reload) %d" % (
        st["weeks"], st["picks"], st["applied"], st["lvl_ok"], st["lvl_pending"], st["kills"], st["cand"], st["bad"], st["unverified"]))
    return 1 if st["bad"] else 0


def selftest():
    import tempfile
    D = ["January %d, 1850" % d for d in range(1, 29)]
    L, gen, wk = [], 100, 500

    def week(i, cands, why, pick=0, frm=0, to=0, net=0.0, op=0, pause=0, mode=1, n1=None, ks=0, anet=0.0, na=0):
        g_, w_ = gen + i, wk + i
        out = []
        for g, c in cands:
            out.append("[x]: tl AUTOC %s %s gen=%d L=%d to=%d w=%.2f a=%.2f r=%d chg=%d nl=%d nd=%d dir=%d hold=%d k=%d" % (
                D[i], g, g_, c["L"], c["to"], c["w"], c.get("a", 5.0), c["r"], c.get("chg", -1), c.get("nl", -1), c.get("nd", 0),
                1 if c["to"] > c["L"] else 2, c.get("hold", -1), c.get("k", 0)))
        if mode == 2 and why == 0:
            out.append("[x]: tl AUTOAPPLY %s %s i from=%d lvl=%d gen=%d net=%.2f tre=1.00" % (D[i], cands[pick - 1][0], frm, to, g_, net))
        out.append("[x]: tl AUTO %s mode=%d gen=%d wk=%d why=%d pick=%d from=%d to=%d net=%.2f tre=1.00 best=%d n1=%d nlock=0 nhold=0 open=%d pause=%d mat=1.00 ks=%d anet=%.2f na=%d" % (
            D[i], mode, g_, w_, why, pick, frm, to, net, pick, len(cands) if n1 is None else n1, op, pause, ks, anet, na))
        return out

    L.append("[x]: tl AUTOINIT %s set=16" % D[0])
    # week 0: two candidates, both first seen -> hold
    L += week(0, [("ammunition", dict(L=5, to=4, w=150, r=4)), ("paper", dict(L=4, to=3, w=90, r=4))], why=2)
    # week 1: both held -> ammunition (higher Net) picked (rehearsal)
    L += week(1, [("ammunition", dict(L=5, to=4, w=150, r=0, hold=(gen + 0) * 10 + 4)), ("paper", dict(L=4, to=3, w=90, r=0, hold=(gen + 0) * 10 + 3))],
              why=0, pick=1, frm=5, to=4, net=150, op=1)
    # week 2 (live from here): ammunition locked by its pick, paper eligible and applied; iron changed 3 weeks ago; tools has a no-effect lock;
    # glass was changed back by the player after an automatic step toward tariffs (k = 2)
    L.append("[x]: tl AUTOLIVE %s set=32" % D[2])
    L += week(2, [("ammunition", dict(L=5, to=4, w=150, r=3, hold=(gen + 1) * 10 + 4)), ("paper", dict(L=4, to=3, w=90, r=0, hold=(gen + 1) * 10 + 3)),
                  ("iron", dict(L=4, to=3, w=500, r=1, chg=3)), ("tools", dict(L=5, to=4, w=40, r=2, nl=10, nd=2)),
                  ("glass", dict(L=5, to=3, w=900, r=5, k=2, hold=(gen + 1) * 10 + 3))], why=0, pick=2, frm=4, to=3, net=90, op=2, mode=2)
    # week 3: the weekly level check sees paper 4 -> 3; law change -> paused; the open automatic change loses money (first check)
    L.append("[x]: tl LVL %s paper imp 4 -> 3" % D[3])
    L.append("[x]: tl AUTOSEEN %s paper 4 -> 3" % D[3])
    L.append("[x]: tli WEEK %s I 0.5.0 wk=9 law=1 lawchg=1 owner=1 ownchg=0 open=0" % D[3])
    L += week(3, [], why=4, pause=wk + 3 + 4, op=2, mode=2, ks=1, anet=-9.0, na=1)
    # week 4: second losing check -> switched off
    L.append("[x]: tl AUTOKILL %s live: switched off (net=-9.00 limit=-4.00 open=1)" % D[4])
    L += week(4, [], why=5, mode=0, op=2, pause=wk + 3 + 4, n1=0, ks=0, anet=-9.0, na=1)
    good = "\n".join(L) + "\n"
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write(good)
    st, msgs, _ = check([fh.name])
    os.unlink(fh.name)
    ok = st["weeks"] == 5 and st["picks"] == 2 and st["bad"] == 0 and st["applied"] == 1 and st["lvl_ok"] == 1 and st["kills"] == 1
    if not ok:
        print(st, msgs)
    # broken variants must be caught
    broken = [
        good.replace("ammunition gen=%d L=5 to=4 w=150.00 a=5.00 r=3" % (gen + 2), "ammunition gen=%d L=5 to=4 w=150.00 a=5.00 r=0" % (gen + 2)),   # lock ignored
        good.replace("tl AUTO %s mode=1 gen=%d wk=%d why=2" % (D[0], gen, wk), "tl AUTO %s mode=1 gen=%d wk=%d why=1" % (D[0], gen, wk)),   # wrong reason
        good.replace("pause=%d mat" % (wk + 7), "pause=0 mat", 1),                                                                       # pause missing
        good.replace("glass gen=%d L=5 to=3 w=900.00 a=5.00 r=5" % (gen + 2), "glass gen=%d L=5 to=3 w=900.00 a=5.00 r=0" % (gen + 2)),        # reversal lock ignored
        good.replace("AUTOAPPLY %s paper i from=4 lvl=3" % D[2], "AUTOAPPLY %s paper i from=4 lvl=2" % D[2]),                              # applied the wrong level
        good.replace("tl LVL %s paper imp 4 -> 3" % D[3], "tl LVL %s paper imp 4 -> 2" % D[3]),                                           # level did not become the target
        good.replace("[x]: tl AUTOAPPLY %s paper i from=4 lvl=3 gen=%d net=90.00 tre=1.00\n" % (D[2], gen + 2), ""),                          # live pick not applied
    ]
    caught = 0
    for i, b in enumerate(broken):
        assert b != good, i
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(b)
        s2, m2, _ = check([fh.name])
        os.unlink(fh.name)
        caught += 1 if s2["bad"] > 0 else 0
        if s2["bad"] == 0:
            print("not caught: variant", i)
    # S3 3.11.0 rules v2: no hold (a first-seen candidate is picked), a treasury < 0 card allowed, kill switch -> rehearsal (mode 1)
    D2 = ["March %d, 1860" % d for d in range(1, 29)]
    v2 = ["[x]: tl AUTOINIT %s set=48" % D2[0],
          "[x]: tl AUTOC %s glass gen=900 L=3 to=2 w=40.00 a=-5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0" % D2[0],
          "[x]: tl AUTOC %s tools gen=900 L=4 to=3 w=60.00 a=5.00 r=0 chg=-1 nl=3 nd=2 dir=2 hold=-1 k=0" % D2[0],
          "[x]: tl AUTOAPPLY %s tools i from=4 lvl=3 gen=900 net=60.00 tre=5.00" % D2[0],
          "[x]: tl AUTO %s mode=3 gen=900 wk=900 why=0 pick=2 from=4 to=3 net=60.00 tre=5.00 best=2 n1=2 nlock=0 nhold=0 open=1 pause=0 mat=1.00 ks=1 anet=-9.00 na=1 rv=2" % D2[0],
          "[x]: tl LVL %s tools imp 4 -> 3" % D2[1],
          "[x]: tl AUTOKILL %s live: switched to rehearsal until wk=914 (net=-9.00 limit=-4.00 open=1)" % D2[1],
          "[x]: tl AUTOC %s glass gen=901 L=3 to=2 w=40.00 a=-5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=9002 k=0" % D2[1],
          "[x]: tl AUTO %s mode=1 gen=901 wk=901 why=0 pick=1 from=3 to=2 net=40.00 tre=-5.00 best=1 n1=1 nlock=0 nhold=0 open=2 pause=0 mat=1.00 ks=0 anet=-9.00 na=1 rv=2" % D2[1]]
    good2 = "\n".join(v2) + "\n"
    res2 = []
    for txt in (good2, good2.replace("why=0 pick=2 from=4", "why=2 pick=0 from=4")):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s3, m3, _ = check([fh.name])
        os.unlink(fh.name)
        res2.append(s3["bad"])
    if res2[0] != 0:
        print("rules v2 good log:", res2[0])
    caught += 1 if res2[1] else 0
    ok = ok and res2[0] == 0 and res2[1] > 0
    broken += ["v2 hold"]
    # S3 3.14.5 rules v5: the mode never changes without a chip press; the kill switch only logs would_fire=1
    D5 = ["April %d, 1860" % d for d in range(1, 29)]
    def a5(i, mode, ks=0, anet=0.0, na=0):
        return ("[x]: tl AUTO %s mode=%d gen=%d wk=%d why=1 pick=0 from=0 to=0 net=0.00 tre=0.00 best=0 n1=0 nlock=0 nhold=0 open=0 pause=0 "
                "mat=1.00 ks=%d anet=%.2f na=%d rv=5" % (D5[i], mode, 950 + i, 950 + i, ks, anet, na))
    g5 = [a5(0, 3), a5(1, 3, ks=1, anet=-9.0, na=1),
          "[x]: tl AUTOKILL %s would_fire=1 mode=3 sum=-9.00 limit=-4.00 open=1" % D5[2], a5(2, 3, ks=0, anet=-9.0, na=1),
          "[x]: tl SET %s chip=10 set=16" % D5[3], a5(3, 1)]
    good5 = "\n".join(g5) + "\n"
    bad5 = good5.replace("[x]: tl SET %s chip=10 set=16\n" % D5[3], "")
    bad5b = good5.replace("would_fire=1 mode=3", "live: switched to rehearsal until wk=966 mode=3")
    res5 = []
    for txt in (good5, bad5, bad5b):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s5, m5, _ = check([fh.name])
        os.unlink(fh.name)
        res5.append(s5["bad"])
    if res5[0] != 0:
        print("rules v5 good log:", res5[0], m5)
    caught += (1 if res5[1] else 0) + (1 if res5[2] else 0)
    ok = ok and res5[0] == 0
    broken += ["v5 mode without chip", "v5 kill switch changed the mode"]
    # S3 3.14.16 rules v6: all unlocked candidates the same week, best Net first, up to the cap (open 6 of 8 -> 2 applied)
    D6 = ["May %d, 1860" % d for d in range(1, 29)]
    c6 = [("glass", 3, 2, 40.0, 0), ("tools", 4, 3, 60.0, 0), ("paper", 4, 3, 90.0, 0), ("iron", 4, 3, 99.0, 1)]
    g6 = ["[x]: tl AUTOINIT %s set=48" % D6[0]]
    g6 += ["[x]: tl AUTOC %s %s gen=990 L=%d to=%d w=%.2f a=5.00 r=%d chg=%d nl=-1 nd=0 dir=2 hold=-1 k=0 c=4" % (D6[0], g, L_, t_, w_, r_, 3 if r_ else -1) for g, L_, t_, w_, r_ in c6]
    g6 += ["[x]: tl AUTOAPPLY %s paper i from=4 lvl=3 gen=990 net=90.00 tre=5.00 batch=990 k=1" % D6[0],
           "[x]: tl AUTOAPPLY %s tools i from=4 lvl=3 gen=990 net=60.00 tre=5.00 batch=990 k=2" % D6[0],
           "[x]: tl AUTO %s mode=3 gen=990 wk=990 why=0 pick=3 from=4 to=3 net=90.00 tre=5.00 best=3 n1=4 nlock=1 nhold=0 open=2 pause=0 mat=1.00 ks=0 anet=0.00 na=0 rv=6 napp=2" % D6[0]]
    NL = chr(10)
    good6 = NL.join(g6) + NL
    # open was 0 before: all three unlocked are expected; make the good log apply three
    ap3 = "[x]: tl AUTOAPPLY %s glass i from=3 lvl=2 gen=990 net=40.00 tre=5.00 batch=990 k=3" % D6[0] + NL
    good6 = good6.replace("open=2 pause", "open=3 pause").replace("napp=2", "napp=3").replace("batch=990 k=2" + NL, "batch=990 k=2" + NL + ap3)
    bad6 = [good6.replace(ap3, ""),   # one left out
            good6.replace("paper i from=4 lvl=3 gen=990 net=90.00 tre=5.00 batch=990 k=1", "paper i from=4 lvl=3 gen=990 net=90.00 tre=5.00 batch=989 k=1"),   # wrong batch
            good6.replace("napp=3", "napp=1")]
    res6 = []
    for txt in [good6] + bad6:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s6, m6, _ = check([fh.name])
        os.unlink(fh.name)
        res6.append(s6["bad"])
        if txt is good6 and s6["bad"]:
            print("rules v6 good log:", m6)
    caught += sum(1 for x in res6[1:] if x)
    ok = ok and res6[0] == 0
    broken += ["v6 missing", "v6 batch", "v6 napp"]
    # S3 3.14.17 rules v7: toward tariff at a full hub (fh=1) with d1 < 100 is locked (r=6); d1 >= 100 or a free hub stays eligible
    g7 = good6.replace("rv=6", "rv=7").replace("k=0 c=4", "k=0 c=4 fh=-1 d1=0.00")
    g7 = g7.replace("paper gen=990 L=4 to=3 w=90.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=-1 d1=0.00",
                    "paper gen=990 L=4 to=3 w=90.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=1 d1=140.00")
    g7 = g7.replace("tools gen=990 L=4 to=3 w=60.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=-1 d1=0.00",
                    "tools gen=990 L=4 to=3 w=60.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=0 d1=0.00")
    b7 = g7.replace("glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=-1 d1=0.00",
                    "glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=1 d1=60.00")   # should be r=6 and not applied
    assert b7 != g7 and "fh=1 d1=140.00" in g7
    res7 = []
    for txt in (g7, b7):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s7, m7, _ = check([fh.name])
        os.unlink(fh.name)
        res7.append(s7["bad"])
        if txt is g7 and s7["bad"]:
            print("rules v7 good log:", m7)
    caught += 1 if res7[1] else 0
    ok = ok and res7[0] == 0
    broken += ["v7 full-hub lock ignored"]
    # S3 3.14.19 rules v8: the first full-hub d1 < 100 candidate is the experiment (x=1, exp=1) while the slot is free; a second one stays locked
    g8 = g7.replace("rv=7", "rv=8").replace(" napp=3", " napp=3 xf=1 xc=1").replace(" k=0 c=4 fh", " k=0 c=4 x=0 fh")
    g8 = g8.replace("glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 x=0 fh=-1 d1=0.00",
                    "glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 x=1 fh=1 d1=60.00")
    g8 = g8.replace("batch=990 k=1" + NL, "batch=990 k=1 exp=0" + NL).replace("batch=990 k=2" + NL, "batch=990 k=2 exp=0" + NL).replace("batch=990 k=3" + NL, "batch=990 k=3 exp=1" + NL)
    b8a = g8.replace("glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 x=1", "glass gen=990 L=3 to=2 w=40.00 a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 x=0")   # untagged
    b8b = g8.replace("batch=990 k=3 exp=1", "batch=990 k=3 exp=0")   # apply not tagged
    assert b8a != g8 and b8b != g8 and "x=1 fh=1 d1=60.00" in g8
    res8 = []
    for txt in (g8, b8a, b8b):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s8, m8, _ = check([fh.name])
        os.unlink(fh.name)
        res8.append(s8["bad"])
        if txt is g8 and s8["bad"]:
            print("rules v8 good log:", m8)
    caught += sum(1 for x in res8[1:] if x)
    ok = ok and res8[0] == 0
    broken += ["v8 experiment untagged", "v8 apply untagged"]
    # S3 3.15.0 rules v9: country labels 1 / 2 only, Probably good = experiment (x=1 / exp=1), r 7 cost cap, r 8 negative balance, no r 6
    D9 = ["June %d, 1860" % d for d in range(1, 29)]
    def c9(i, g, gen9, L_, to_, w_, a_, r_, lab, x=0):
        return ("[x]: tl AUTOC %s %s gen=%d L=%d to=%d w=%.2f a=%.2f r=%d chg=-1 nl=-1 nd=0 dir=%d hold=-1 k=0 c=4 fh=-1 d1=0.00 x=%d lab=%d" % (
            D9[i], g, gen9, L_, to_, w_, a_, r_, 1 if to_ > L_ else 2, x, lab))
    def ap9(i, g, gen9, L_, to_, w_, a_, k_, lab, exp=0):
        return "[x]: tl AUTOAPPLY %s %s i from=%d lvl=%d gen=%d net=%.2f tre=%.2f batch=%d k=%d exp=%d lab=%d" % (D9[i], g, L_, to_, gen9, w_, a_, gen9, k_, exp, lab)
    def au9(i, gen9, pickg, n1, nap, op, nfi9, cap9):
        return ("[x]: tl AUTO %s mode=3 gen=%d wk=%d why=0 pick=%d from=%d to=%d net=%.2f tre=%.2f best=%d n1=%d nlock=0 nhold=0 open=%d pause=0 mat=1.00 ks=0 anet=0.00 na=0 "
                "rv=9 napp=%d xf=1 xc=0 nfi=%.2f cap=%.2f" % (D9[i], gen9, gen9, 2, pickg[0], pickg[1], pickg[2], pickg[3], 2, n1, op, nap, nfi9, cap9))
    g9 = ["[x]: tl AUTOINIT %s set=48" % D9[0],
          # week 0: balance +10, cap 20: glass / paper good, tools Probably good (experiment), coal a costing option within the cap (r 0), iron costs 30 > cap (r 7)
          c9(0, "glass", 800, 3, 2, 40, 5, 0, 111), c9(0, "paper", 800, 4, 3, 90, 5, 0, 111), c9(0, "tools", 800, 4, 3, 60, 2, 0, 121, x=1),
          c9(0, "coal", 800, 4, 3, 75, -10, 0, 113), c9(0, "iron", 800, 4, 3, 70, -30, 7, 113),
          ap9(0, "paper", 800, 4, 3, 90, 5, 1, 111), ap9(0, "coal", 800, 4, 3, 75, -10, 2, 113), ap9(0, "tools", 800, 4, 3, 60, 2, 3, 121, exp=1),
          ap9(0, "glass", 800, 3, 2, 40, 5, 4, 111),
          au9(0, 800, (4, 3, 90.0, 5.0), 5, 4, 4, 10.0, 20.0),
          # week 1: balance -5: steel (a >= 0) applied, wood costs money -> r 8 (takes precedence over 7: -3 is within the cap anyway)
          c9(1, "steel", 801, 5, 4, 50, 4, 0, 111), c9(1, "wood", 801, 4, 3, 80, -3, 8, 113),
          ap9(1, "steel", 801, 5, 4, 50, 4, 1, 111),
          au9(1, 801, (5, 4, 50.0, 4.0), 2, 1, 5, -5.0, 20.0)]
    good9 = NL.join(g9) + NL
    c_tools = c9(0, "tools", 800, 4, 3, 60, 2, 0, 121, x=1)
    c_iron = c9(0, "iron", 800, 4, 3, 70, -30, 7, 113)
    c_glass = c9(0, "glass", 800, 3, 2, 40, 5, 0, 111)
    c_wood = c9(1, "wood", 801, 4, 3, 80, -3, 8, 113)
    bad9 = [good9.replace(c_tools, c_tools.replace("x=1", "x=0")),                                    # Probably good without x=1
            good9.replace(c_iron, c9(0, "iron", 800, 4, 3, 70, -10, 7, 113)),                          # r=7 although -a <= cap
            good9.replace(c_wood, c_wood.replace("r=8", "r=0")),                                       # costing option r=0 while nfi < 0
            good9.replace(c_glass, c_glass.replace("r=0", "r=6")),                                     # r=6 no longer exists
            good9.replace(c_wood, c9(1, "wood", 801, 4, 3, 80, -3, 8, 133)),                           # country label 3 is no candidate
            good9.replace(c_wood, c9(1, "wood", 801, 4, 3, 80, -3, 8, 143)),                           # country label 4 is no candidate
            good9.replace("exp=1 lab=121", "exp=0 lab=121"),                                           # experiment apply not tagged
            good9.replace("xf=1 xc=0 nfi=10.00", "xf=0 xc=1 nfi=10.00")]                               # experiment slot fields back
    res9 = []
    for txt in [good9] + bad9:
        assert txt == good9 or txt != good9
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s9, m9, _ = check([fh.name])
        os.unlink(fh.name)
        res9.append(s9["bad"])
        if txt is good9 and s9["bad"]:
            print("rules v9 good log:", m9)
        if txt is not good9 and not s9["bad"]:
            print("not caught: v9 variant", len(res9) - 2)
    assert all(b != good9 for b in bad9)
    caught += sum(1 for x in res9[1:] if x)
    ok = ok and res9[0] == 0
    broken += ["v9 variant %d" % i for i in range(len(bad9))]
    # S3 3.16.0 rules v10: Good first (Net desc), then Probably good by fewest finished changes (tn), then Net
    def c10(g, w_, lab, tn_, x=0):
        return ("[x]: tl AUTOC %s %s gen=700 L=4 to=3 w=%.2f a=5.00 r=0 chg=-1 nl=-1 nd=0 dir=2 hold=-1 k=0 c=4 fh=-1 d1=0.00 x=%d lab=%d sy=7 tn=%d" % (D9[0], g, w_, x, lab, tn_))
    def ap10(g, w_, lab, k_, key, exp=0):
        return "[x]: tl AUTOAPPLY %s %s i from=4 lvl=3 gen=700 net=%.2f tre=5.00 batch=700 k=%d exp=%d lab=%d key=%.2f sy=7" % (D9[0], g, w_, k_, exp, lab, key)
    cs10 = [c10("glass", 40, 111, 0), c10("paper", 90, 121, 5, 1), c10("tools", 60, 121, 2, 1), c10("coal", 75, 111, 0), c10("iron", 30, 121, 2, 1)]
    # order: coal (w75 Good), glass (w40 Good), then tn 2: tools (w60), iron (w30), then tn 5: paper (w90)
    def g10_(order):
        keyof = {"glass": (40, 111, 2500040.0, 0), "paper": (90, 121, -2500000 + 0.9 - 500000, 1), "tools": (60, 121, -2500000 + 0.6 - 200000, 1),
                 "coal": (75, 111, 2500075.0, 0), "iron": (30, 121, -2500000 + 0.3 - 200000, 1)}
        aps_ = [ap10(g, keyof[g][0], keyof[g][1], k + 1, keyof[g][2], keyof[g][3]) for k, g in enumerate(order)]
        pk = keyof[order[0]]   # the AUTO line reports the first applied change (the game copies k=1 into pick / from / to / net)
        au = ("[x]: tl AUTO %s mode=3 gen=700 wk=700 why=0 pick=%d from=4 to=3 net=%.2f tre=5.00 best=%d n1=5 nlock=0 nhold=0 open=5 pause=0 mat=1.00 ks=0 anet=0.00 na=0 "
              "rv=10 napp=5 xf=1 xc=0 nfi=10.00 cap=20.00" % (D9[0], 4, pk[0], 4))
        return NL.join(["[x]: tl AUTOINIT %s set=48" % D9[0]] + cs10 + aps_ + [au]) + NL
    good10 = g10_(["coal", "glass", "tools", "iron", "paper"])
    bad10 = [g10_(["coal", "tools", "glass", "iron", "paper"]),                                       # Probably good before a Good one
             g10_(["coal", "glass", "paper", "tools", "iron"]),                                       # Probably good in Net order, not fewest-cases order
             good10.replace("key=2500075.00", "key=2500070.00"),                                      # wrong key=
             good10.replace("net=75.00 tre=5.00 best=4", "net=90.00 tre=5.00 best=4")]                # AUTO line reports the best Net, not the first applied
    res10 = []
    for txt in [good10] + bad10:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s10, m10, _ = check([fh.name])
        os.unlink(fh.name)
        res10.append(s10["bad"])
        if txt is good10 and s10["bad"]:
            print("rules v10 good log:", m10)
    caught += sum(1 for x in res10[1:] if x)
    ok = ok and res10[0] == 0
    broken += ["v10 PG before Good", "v10 PG Net order", "v10 wrong key", "v10 AUTO pick best Net"]
    # S3 3.11.1 rules v3: a Test card (odd c) may not be a candidate
    g3 = good2.replace("rv=2", "rv=3").replace("k=0", "k=0 c=4")
    b3 = g3.replace("tools gen=900 L=4 to=3 w=60.00 a=5.00 r=0 chg=-1 nl=3 nd=2 dir=2 hold=-1 k=0 c=4", "tools gen=900 L=4 to=3 w=60.00 a=5.00 r=0 chg=-1 nl=3 nd=2 dir=2 hold=-1 k=0 c=5")
    res3 = []
    for txt in (g3, b3):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write(txt)
        s4, m4, _ = check([fh.name])
        os.unlink(fh.name)
        res3.append(s4["bad"])
    if res3[0] != 0:
        print("rules v3 good log:", res3[0])
    caught += 1 if res3[1] else 0
    ok = ok and res3[0] == 0 and res3[1] > 0
    broken += ["v3 test card"]
    ok = ok and caught == len(broken)
    print("SELFTEST", "PASSED" if ok else "FAILED", "(broken variants caught %d of %d)" % (caught, len(broken)))
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
