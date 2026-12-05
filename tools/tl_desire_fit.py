#!/usr/bin/env python3
"""Trade Lab desire-constant fit (Stage 2 step 2). Pure stdlib.

Usage: python tl_desire_fit.py [logs_dir] [--selftest] [--p0-paper N] [--min-obs N]
Reads `tl DES` lines (tl_capture.log + debug*.log, same discovery and de-duplication as tl_analyze.py), builds one observation per watched
good x direction x weekly scan at the best hub, and fits the two free constants of the trade-desire model by maximising how many observations
the model classifies consistently with the facts in STAGE2_DESIGN.md section 2.8 (Calibration):
    D = a*rev*tq + u*(100*subvention*(20 if absent from market) - 25*tariff) - 1000*share + 300*shortage        a = K / (0.25 * P0)
    increased (dvol > 0)                      -> D >= 50
    traded and not reduced (vol > 0, dvol >= 0) -> D >= 25
    reduced (dvol < 0), outside the 8-week lock after an increase -> D < 25
    untraded (vol = 0) with free hub capacity (cap > capu)        -> D < 50
    P6: paper, 12.5 % subvention, -9 per unit margin, no trade for 21 weeks -> must be classified unlikely (D < 50)
Constants: K (dimensionless; a-priori 1, so a = 1/(0.25*P0)) and u (a-priori 100). Search: log grid over K, u in {1, 100} plus a continuous log grid,
then a coordinate refinement. Score = fraction of observations classified consistently; ties are broken by the mean clipped margin (centres the fit
inside the feasible region). r (signed: tariff +, subvention -) is taken from the line. Prints a ready-to-paste generator constant block.
--selftest generates synthetic DES lines from known constants, runs the same parser and fit, and reports the recovery."""
import os, re, sys, math, random, datetime, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_analyze as A

LOCK_WEEKS = 8
THR_UP, THR_KEEP = 50.0, 25.0
K_APRIORI, U_APRIORI = 1.0, 100.0

DES_RE = re.compile(r"^tl DES (\S+) (\S+) ([ie]) hub=(.*?) rev=")

def parse_des(lines):
    out = []
    for l in lines:
        m = DES_RE.match(l)
        if not m:
            continue
        d = A.kvf(l)
        try:
            date = tuple(int(x) for x in m.group(1).split("-"))
            day = datetime.date(*date).toordinal()
        except Exception:
            continue
        need = ("rev", "tq", "r", "share", "sh", "vol", "dvol", "cap", "capu", "p0")
        if any(k not in d for k in need):
            continue
        out.append(dict(good=m.group(2), dir=m.group(3), hub=m.group(4), day=day, week=day // 7, rev=d["rev"], tq=d["tq"], r=d["r"],
                        share=d["share"], sh=d["sh"], vol=d["vol"], dvol=d["dvol"], cap=d["cap"], capu=d["capu"], p0=d["p0"],
                        absent=d.get("abs", 0.0) >= 0.5, dok=d.get("dok", 1.0) >= 0.5, pw=d.get("pw"), adv=d.get("adv"),
                        p=d.get("p"), pin=d.get("pin"), pout=d.get("pout")))
    return out

def build_obs(rows):
    """label every row: up / kept / down / untraded (or None = not usable), honouring the 8-week lock"""
    series = {}
    for r in rows:
        series.setdefault((r["good"], r["dir"]), {})[r["day"]] = r     # same date: last wins
    obs = []
    for key, byday in series.items():
        last_up = None
        for day in sorted(byday):
            r = dict(byday[day])
            lab = None
            if r["tq"] <= 0:
                lab = None
            elif r["vol"] <= 0:
                if r["cap"] > r["capu"]:
                    lab = "untraded"
            elif r["dok"]:
                locked = last_up is not None and (r["week"] - last_up) < LOCK_WEEKS
                if r["dvol"] > 1e-9:
                    lab = "up"
                elif locked:
                    lab = None          # inside the 8-week lock after an increase: neither "kept" nor "down" can be asserted
                elif r["dvol"] >= -1e-9:
                    lab = "kept"
                else:
                    lab = "down"
            if r["dok"] and r["dvol"] > 1e-9:
                last_up = r["week"]
            if lab:
                r["label"] = lab
                obs.append(r)
    return obs

def desire(o, K, u):
    a = K / (0.25 * o["p0"])
    sub = max(-o["r"], 0.0)
    tar = max(o["r"], 0.0)
    sterm = 100.0 * sub * (20.0 if o["absent"] else 1.0)
    return a * o["rev"] * o["tq"] + u * (sterm - 25.0 * tar) - 1000.0 * o["share"] + 300.0 * o["sh"]

def margin(o, D):
    lab = o["label"]
    if lab == "up":
        return (D - THR_UP) / THR_UP
    if lab == "kept":
        return (D - THR_KEEP) / THR_KEEP
    if lab == "down":
        return (THR_KEEP - D) / THR_KEEP
    return (THR_UP - D) / THR_UP          # untraded

def score(obs, K, u):
    if not obs:
        return 0.0, 0.0
    ok = 0
    mm = 0.0
    for o in obs:
        m = margin(o, desire(o, K, u))
        ok += m >= 0
        mm += max(-1.0, min(1.0, m))
    return ok / len(obs), mm / len(obs)

def frange_log(lo, hi, n):
    return [lo * (hi / lo) ** (i / (n - 1)) for i in range(n)]

def fit(obs):
    Ks = frange_log(0.01, 100.0, 81)
    Us = sorted(set([1.0, 100.0] + frange_log(0.1, 1000.0, 61)))
    best = None
    for K in Ks:
        for u in Us:
            sc = score(obs, K, u)
            if best is None or sc > best[0]:
                best = (sc, K, u)
    (sc, K, u) = best
    gridbest = sc[0]
    step_k, step_u = 1.15, 1.15            # coordinate refinement (multiplicative)
    for _ in range(60):
        improved = False
        for nk, nu in ((K * step_k, u), (K / step_k, u), (K, u * step_u), (K, u / step_u)):
            s2 = score(obs, nk, nu)
            if s2 > sc:
                sc, K, u, improved = s2, nk, nu, True
        if not improved:
            step_k = 1 + (step_k - 1) / 2
            step_u = 1 + (step_u - 1) / 2
            if step_k < 1.002:
                break
    # feasible-region summary: all grid points within 1e-9 of the best fraction
    feas = [(k, uu) for k in Ks for uu in Us if score(obs, k, uu)[0] >= gridbest - 1e-12]
    return sc, K, u, feas

def p6_check(K, u, p0, tq):
    o = dict(rev=-9.0, tq=tq, r=-0.125, share=0.0, sh=0.0, absent=False, p0=p0)
    D = desire(o, K, u)
    return D, D < THR_UP

def counts(obs):
    c = {}
    for o in obs:
        c[o["label"]] = c.get(o["label"], 0) + 1
    return c

def p6_obs(paper_p0, tq):
    """P6 as a pseudo-observation: untraded for 21 weeks with free capacity -> D < 50 (paper, 12.5 % subvention, -9 per unit margin)"""
    return dict(good="paper", dir="i", label="untraded", rev=-9.0, tq=tq, r=-0.125, share=0.0, sh=0.0, absent=False, p0=paper_p0, vol=0.0, dvol=0.0, cap=1, capu=0)

def report(obs, rows, paper_p0, min_obs, use_p6=True):
    c = counts(obs)
    print("DES rows %d, usable observations %d %s" % (len(rows), len(obs), c))
    if len(obs) < min_obs:
        print("too few observations (< %d): the fit would be meaningless; keep the a-priori constants K=%g, u=%g" % (min_obs, K_APRIORI, U_APRIORI))
        return None
    tq6 = next((o["tq"] for o in obs if o["good"] == "paper"), 3.0)
    if use_p6:   # P6 is a known negative: add it with ~1 % weight so the fit cannot ignore it
        obs = obs + [p6_obs(paper_p0, tq6)] * max(1, int(0.01 * len(obs)))
        print("P6 pseudo-observation added x%d" % max(1, int(0.01 * (len(obs) - max(1, int(0.01 * len(obs)))))))
    pri = score(obs, K_APRIORI, U_APRIORI)
    (sep, mm), K, u, feas = fit(obs)
    print("a-priori (K=1, u=100): separation %.4f (mean margin %.3f)" % pri)
    print("best fit: K=%.4g  u=%.4g   separation %.4f (%d of %d observations consistent), mean margin %.3f" % (K, u, sep, round(sep * len(obs)), len(obs), mm))
    ks = [k for k, _ in feas]
    us = [x for _, x in feas]
    print("grid points with the same separation: %d  (K %.3g..%.3g, u %.3g..%.3g)" % (len(feas), min(ks), max(ks), min(us), max(us)))
    for lab in ("up", "kept", "down", "untraded"):
        sub = [o for o in obs if o["label"] == lab]
        if sub:
            good = sum(margin(o, desire(o, K, u)) >= 0 for o in sub)
            print("  %-9s %5d  consistent %5d (%.1f%%)" % (lab, len(sub), good, 100.0 * good / len(sub)))
    tq = tq6
    D6, ok6 = p6_check(K, u, paper_p0, tq)
    print("P6 check (paper, p0=%g, tq=%g, 12.5%% subvention, rev -9, untraded 21 weeks): D=%.2f -> %s" % (paper_p0, tq, D6, "classified UNLIKELY (pass)" if ok6 else "classified LIKELY (FAIL)"))
    print("\n# ---- paste into tools/generate.py (desire constants) ----")
    print("DESIRE_K = %.4g      # a = DESIRE_K / (0.25 * P0)" % K)
    print("DESIRE_U = %.4g" % u)
    print("DESIRE_FIT = (%r, %.4f, %d)   # (fit date, separation, observations)" % (datetime.date.today().isoformat(), sep, len(obs)))
    return K, u, sep, ok6

# ---------------- synthetic self-test ----------------
def synth_lines(K, u, n_goods=10, weeks=140, seed=7):
    """simulate the volume reaction rule (increase if D >= 50, reduce if D < 25 outside the 8-week lock, else keep) and emit DES lines in the game's format"""
    rnd = random.Random(seed)
    lines = []
    start = datetime.date(1840, 1, 6)
    goods = []
    for gi in range(n_goods):
        goods.append(dict(name="good%d" % gi, p0=rnd.choice([12, 20, 30, 40, 60, 80]), tq=rnd.choice([2, 3, 3.5, 4, 5]), absent=(gi % 5 == 4)))
    for g in goods:
        for d in "ie":
            vol = rnd.choice([0.0, 0.0, 10.0, 25.0])
            last_up = -99
            rev = rnd.uniform(-12, 12)
            r = rnd.choice([0.0, 0.0, 0.25, 0.1, -0.0625, -0.125, -0.25, 0.5])
            share = rnd.choice([0.0, 0.0, 0.02, 0.1, 0.3])
            for w in range(weeks):
                if w % 13 == 0:
                    rev = rnd.uniform(-12, 12)
                if w % 17 == 0:
                    r = rnd.choice([0.0, 0.0, 0.25, 0.1, -0.0625, -0.125, -0.25, 0.5])
                if w % 23 == 0:
                    share = rnd.choice([0.0, 0.0, 0.02, 0.1, 0.3])
                sh = rnd.choice([0.0, 0.0, 0.0, 0.05, 0.2])
                cap, capu = 100, rnd.choice([20, 60, 100])
                o = dict(rev=rev, tq=g["tq"], r=r, share=share, sh=sh, absent=g["absent"], p0=float(g["p0"]))
                D = desire(o, K, u)
                prev = vol
                if D >= THR_UP and capu < cap:
                    vol += g["tq"] * rnd.choice([1, 2, 3])
                    last_up = w
                elif D < THR_KEEP and vol > 0 and (w - last_up) >= LOCK_WEEKS:
                    vol = max(0.0, vol - g["tq"] * rnd.choice([1, 2]))
                dv = vol - prev
                date = (start + datetime.timedelta(days=7 * w)).strftime("%B %-d, %Y") if os.name != "nt" else (start + datetime.timedelta(days=7 * w)).strftime("%B %d, %Y")
                pk = "pin" if d == "i" else "pout"
                lines.append("[12:00:00][jomini_effect_impl.cpp:459]: common/scripted_effects/tl_effects.txt:1: tl DES %s %s %s hub=Test State rev=%.3f tq=%g r=%.4f share=%.4f sh=%.3f vol=%.2f dvol=%.2f cap=%d capu=%d %s=40.000 pw=40.000 adv=0.0000 p=40.000 abs=%d p0=%d dok=1 rok=1" % (
                    date, g["name"], d, rev, g["tq"], r, share, sh, vol, dv, cap, capu, pk, 1 if g["absent"] else 0, g["p0"]))
    return lines

def selftest(K_true=2.0, u_true=30.0):
    lines = synth_lines(K_true, u_true)
    tmp = tempfile.mkdtemp(prefix="tl_fit_")
    path = os.path.join(tmp, "tl_capture.log")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    got = A.read_lines([path])
    rows = parse_des(got)
    obs = build_obs(rows)
    print("selftest: true K=%g u=%g; %d synthetic lines -> %d parsed rows -> %d observations %s" % (K_true, u_true, len(lines), len(rows), len(obs), counts(obs)))
    res = report(obs, rows, 30.0, 50, use_p6=False)
    if res:
        K, u, sep, ok6 = res
        okK = K_true / 1.6 <= K <= K_true * 1.6
        okU = u_true / 1.6 <= u <= u_true * 1.6
        print("recovery: K %.4g vs %.4g (%s), u %.4g vs %.4g (%s), separation %.4f" % (K, K_true, "ok" if okK else "OFF", u, u_true, "ok" if okU else "OFF", sep))
        print("selftest %s" % ("PASS" if (sep >= 0.999 and okK and okU) else "CHECK"))
        # true constants must themselves score 1.0 on this data (sanity of the generator/labeller pair)
        print("true constants separation: %.4f" % score(obs, K_true, u_true)[0])
    return 0

def main(argv):
    pos = [a for a in argv if not a.startswith("--")]
    opt = lambda n, d: (argv[argv.index(n) + 1] if n in argv else d)
    if "--selftest" in argv:
        return selftest()
    pos = [a for a in pos if a not in (opt("--p0-paper", None), opt("--min-obs", None))]
    logs = pos[0] if pos else A.DEFAULT_LOGS
    lfiles = A.files_by_mtime(logs, ["tl_capture.log", "debug*.log"])
    lines = A.read_lines(lfiles)
    rows = parse_des(lines)
    obs = build_obs(rows)
    print("logs: %s (%d files)" % (logs, len(lfiles)))
    report(obs, rows, float(opt("--p0-paper", 30.0)), int(opt("--min-obs", 200)))
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
