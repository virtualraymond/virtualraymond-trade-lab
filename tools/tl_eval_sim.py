#!/usr/bin/env python3
"""Offline check of the script evaluator: runs the SAME IR that generate.py emits as Paradox script through a CFixedPoint
simulator (5 decimals, every intermediate rounded to 1e-5) and compares with the oracle (tl_reference_model.py) on every
case in tl_cases.json (candidate + solver + k-helper cases; scorecard cases belong to step 3).

Usage: python tl_eval_sim.py [--mode trunc|round|both] [--property N] [--emit-selflines FILE] [--run-id N] [-v]
Exit code 1 on any failed case.
Tolerances (design 5.2): money max(0.5, 0.1 %), volumes max(0.5, 0.1 %), codes exact; dprice_pp 0.01; k 0.001."""
import json, os, random, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tl_eval_ir as ir
import tl_reference_model as ref

CASES = os.path.join(HERE, "tl_cases.json")

# ---- field map: oracle key -> (ir var, ok var, none bit, decimals in the log line) ----
OUTCOME_NAME = {0: None, 1: "pays_if", 2: "never_pays", 3: "pays_unless", 4: "pays_even_if_all_lost", 5: "pays_always"}
LOG_FIELDS = [  # (log key, ir var, decimals)
    ("code", "code", 0), ("n0", "n0", 2), ("mode", "mode", 0), ("xs", "xc", 3), ("xp", "xp", 3), ("w", "worst", 2),
    ("dpp", "dpp", 4), ("d1", "d1", 3), ("rb", "revb", 2), ("glo", "glo", 2), ("ghi", "ghi", 2), ("k", "k", 4),
    ("out", "outc", 0), ("rec", "recm", 0), ("rv", "revs", 0), ("verb", "verb", 0), ("none", "nonem", 0),
    ("ysok", "ysok", 0), ("ys", "ys", 3), ("ns", "nets", 2)]


def case_vars(c):
    """oracle inputs -> evaluator scratch (identical mapping to the generator's embedded literals)."""
    i = ref.mk(**c)
    v = dict(P0=i["P0"], P=i["P"], B=i["B"], Sl=i["S"], V0=i["V0"], r0=i["r0"], r1=i["r1"], k=i["k"], G1=i["G1"],
             Gc=i["Gc"], G=i["G"], dirE=0 if i["direction"] == "i" else 1, verb=i["verb"], sd=i["s"],
             valid=i["valid"], owner=i["owner"], muted=i["muted"], shortage=i["shortage"], tq=i["tq"],
             share=i["share"], prod=i["production"], cons=i["consumption"], cal=1 if i["sep"] >= ref.SEP_CALIBRATED else 0,
             a=i["a"], u=i["u"], rates_known=i["rates_known"], g_q=i["g_q"],
             stale=1 if i["scan_weeks"] > ref.STALE_WEEKS else 0, raise_on=i["raise_on"], nh=len(i["hubs"]), gcr=i["g_con"])
    for h in range(1, ir.NHUBS + 1):
        hub = i["hubs"][h - 1] if h <= len(i["hubs"]) else dict(px=0, headroom=0, full=0)
        v["h%dpx" % h], v["h%dhr" % h], v["h%dfu" % h] = hub["px"], hub["headroom"], hub["full"]
    return v


def run_candidate(inputs, mode):
    s = ir.Sim(mode)
    for k, x in case_vars(inputs).items():
        s.setv(k, x)
    s.run(ir.PROCS["eval"]["body"])
    return s


def cand_result(s):
    g = s.getf
    r = dict(code=int(g("code")), posture=int(g("posture")), plaus=int(g("pl")), mode="req" if g("mode") == 0 else "tol",
             outcome=OUTCOME_NAME[int(g("outc"))], recommendable=int(g("recm")), rev_step=int(g("revs")),
             n0=g("n0"), x_c=g("xc") if g("xcok") else None, x_p=g("xp") if g("xpok") else None, worst=g("worst"),
             dprice_pp=g("dpp") if g("dppok") else None, d1=g("d1") if g("d1ok") else None,
             rev_best=g("revb") if g("revbok") else None, G_lo=g("glo"), G_hi=g("ghi"), k=None,
             y_s=g("ys") if g("ysok") else None, net_s=g("nets") if g("ysok") else None)
    return r


def tol_of(key, want):
    if want is None or key in ref.CODE_KEYS:
        return 0.0
    if key in ref.PP_KEYS:
        return 0.01
    if key == "k":
        return 0.001
    return max(0.5, 0.001 * abs(want))


def compare(expect, got, keys):
    """-> list of (key, want, got, err, tol, ok)"""
    out = []
    for k in keys:
        if k not in expect:
            continue
        w, g = expect[k], got.get(k)
        if k == "k":
            continue
        if w is None or g is None or isinstance(w, str):
            ok = (w == g)
            out.append((k, w, g, 0.0 if ok else float("inf"), 0.0, ok))
        else:
            t = tol_of(k, w)
            e = abs(w - g)
            out.append((k, w, g, e, t, e <= t))
    return out


def run_solver(inputs, mode):
    s = ir.Sim(mode)
    p = inputs
    s.run(_solver_setup(s, p))
    return (s.getf("xr") if s.getf("xfound") else None), s


def _solver_setup(s, p):
    for k, x in dict(P0=p["P0"], B=p["B"], Sl=p["S"], V0=p["V0"], r0=p["r0"], r1=p["r1"], k=p["k"],
                     dirE=0 if p["direction"] == "i" else 1, sd=p["s"], sG=p["G"], sm=p["m"]).items():
        s.setv(k, x)
    return ir.PROCS["solvecase"]["body"]


def run_k(p, mode):
    s = ir.Sim(mode)
    for k, x in dict(ktx=p["tx"], kr0=p["r0"], kP0=p["P0"], kV0=p["V0"], klast=p["last_k"] or 0,
                     khas=0 if p["last_k"] is None else 1).items():
        s.setv(k, x)
    s.run(ir.PROCS["kh"]["body"])
    return s.getf("kk"), int(s.getf("kflag")), s


ADV_K = 8   # sorted cost slots of the cap pass (generate.py ADV_K must match)


def scorecard_script(inputs, mode):
    """Mirror of the in-game scorecard pass (generate.py: tl_adv_pick / tl_adv_cap / tl_fx01 / tl_fx06): pass 1 evaluates every candidate
    and inserts the cost -n0 of each Test n0 < 0 candidate into a sorted array of ADV_K slots; the cap pass admits slots while the running sum
    stays <= cap x income (T = largest admitted cost, tie = admitted slots equal to T); pass 2 (candidates grouped imports first, list order
    kept) demotes the rest to Avoid 'over cap' (40 + plausibility) and tracks the best candidate per direction.
    -> dict(codes=[final code per candidate in list order], rec_i, rec_e (1-based index, 0 = Hold), cap_n, cap_m, hid)"""
    cands = inputs["candidates"]
    res = []
    for cd in cands:
        inp = dict(cd["inputs"])
        inp["raise_on"] = inputs["raise_on"]
        s = run_candidate(inp, mode)
        res.append(dict(dir=inp.get("direction", "i"), posture=int(s.getf("posture")), code=int(s.getf("code")), pl=int(s.getf("pl")),
                        n0=s.getf("n0"), recm=int(s.getf("recm")), revs=int(s.getf("revs")), raise_on=inp["raise_on"]))
    arr, mtot, hid = [], 0, 0
    for r in res:
        if r["posture"] == 3 and r["n0"] < 0:
            mtot += 1
            arr.append(-r["n0"])
            arr.sort()
            arr = arr[:ADV_K]
        if r["revs"] == 1 and r["raise_on"] == 0:
            hid += 1
    budget = round(inputs["cap"] * inputs["income"], 5)
    run, n, T, tie, stop = 0.0, 0, -1.0, 0, False
    for c in arr:
        if stop:
            break
        if run + c <= budget + 1e-9:
            run += c
            n += 1
            tie = tie + 1 if c == T else 1
            T = c
        else:
            stop = True
    out = dict(codes=[None] * len(res), rec_i=0, rec_e=0, cap_n=n, cap_m=mtot, hid=hid)
    for d in ("i", "e"):
        bkey, bn0, bidx = 99, 0.0, 0
        for idx, r in enumerate(res):
            if r["dir"] != d:
                continue
            post, code = r["posture"], r["code"]
            if post == 3 and r["n0"] < 0:
                cost = -r["n0"]
                if cost < T:
                    ok = True
                elif cost == T and tie > 0:
                    tie -= 1
                    ok = True
                else:
                    ok = False
                if not ok:
                    post, code = 4, 40 + r["pl"]
            out["codes"][idx] = code
            tier = 0 if (r["recm"] == 1 and post in (2, 3)) else 1
            key = tier * 10 + {2: 0, 3: 1, 4: 2, 1: 3, 0: 4}[post]
            if key < bkey or (key == bkey and r["n0"] > bn0):
                bkey, bn0, bidx = key, r["n0"], idx + 1
        out["rec_" + d] = bidx if bkey < 10 else 0
    return out


def scorecard_expect(case):
    """expected block of a scorecard case in the same terms (ids -> list positions)."""
    ids = [cd["id"] for cd in case["inputs"]["candidates"]]
    e = case["expected"]
    return dict(codes=[e["codes"][i] for i in ids],
                rec_i=0 if e["rec_i"] == "Hold" else ids.index(e["rec_i"]) + 1,
                rec_e=0 if e["rec_e"] == "Hold" else ids.index(e["rec_e"]) + 1,
                cap_n=e["cap_n"], cap_m=e["cap_m"], hid=e["hidden_rev"])


def fmt(v, dec):
    return ("%." + str(dec) + "f") % v


def self_lines(cases, mode, run_id=1):
    """SELF lines exactly as the in-game test prints them (same fields / decimals)."""
    out = []
    for c in cases:
        t, cid = c["type"], c["id"]
        if t == "candidate":
            s = run_candidate(c["inputs"], mode)
            f = " ".join("%s=%s" % (k, fmt(s.getf(v), d)) for k, v, d in LOG_FIELDS)
            out.append("tl SELF %s %s run=%d" % (cid, f, run_id))
        elif t == "solver":
            x, s = run_solver(c["inputs"], mode)
            out.append("tl SELF %s xs=%s none=%d run=%d" % (cid, fmt(s.getf("xr"), 3), 0 if s.getf("xfound") else 1, run_id))
        elif t == "k":
            kk, fl, _ = run_k(c["inputs"], mode)
            out.append("tl SELF %s k=%s flag=%d run=%d" % (cid, fmt(kk, 4), fl, run_id))
        else:   # scorecard
            r = scorecard_script(c["inputs"], mode)
            for k, code in enumerate(r["codes"], 1):
                out.append("tl SELF %s#%d code=%d run=%d" % (cid, k, code, run_id))
            out.append("tl SELF %s rec_i=%d rec_e=%d cap_n=%d cap_m=%d hid=%d run=%d" % (
                cid, r["rec_i"], r["rec_e"], r["cap_n"], r["cap_m"], r["hid"], run_id))
    return out


def run_all(mode, verbose=False):
    cases = json.load(open(CASES, encoding="utf-8"))["cases"]
    worst = {}
    fails, n = [], 0
    stat = dict(maxraw=0, maxprod=0, maxdivnum=0, nops=0)

    def upd(sim):
        stat["maxraw"] = max(stat["maxraw"], sim.maxraw)
        stat["maxprod"] = max(stat["maxprod"], sim.maxprod)
        stat["maxdivnum"] = max(stat["maxdivnum"], sim.maxdivnum)
        stat["nops"] = max(stat["nops"], sim.nops)

    def note(cid, rows):
        for k, w, g, e, t, ok in rows:
            if e != float("inf"):
                if k not in worst or e > worst[k][0]:
                    worst[k] = (e, cid, w, g, t)
            if not ok:
                fails.append((cid, k, w, g, t))
    anchor = None
    for c in cases:
        t = c["type"]
        if t == "candidate":
            s = run_candidate(c["inputs"], mode)
            upd(s)
            got = cand_result(s)
            n += 1
            note(c["id"], compare(c["expected"], got, ref.CAND_KEYS))
            if c["id"] == "S2-001-anchor":
                anchor = got["x_c"]
        elif t == "solver":
            x, s = run_solver(c["inputs"], mode)
            upd(s)
            n += 1
            e = c["expected"]["x"]
            note(c["id"], [("x", e, x, abs(e - x) if x is not None and e is not None else (0.0 if x is e else float("inf")),
                            max(0.5, 0.001 * abs(e)) if e is not None else 0.0,
                            (x is not None and e is not None and abs(e - x) <= max(0.5, 0.001 * abs(e))) or (x is None and e is None))])
        elif t == "k":
            kk, fl, s = run_k(c["inputs"], mode)
            n += 1
            e = c["expected"]
            note(c["id"], [("k", e["k"], kk, abs(e["k"] - kk), 0.001, abs(e["k"] - kk) <= 0.001),
                           ("flag", e["flag"], {1: "measured", 2: "last known", 3: "split unverified"}[fl],
                            0.0 if e["flag"] == {1: "measured", 2: "last known", 3: "split unverified"}[fl] else float("inf"), 0.0,
                            e["flag"] == {1: "measured", 2: "last known", 3: "split unverified"}[fl])])
        elif t == "scorecard":
            n += 1
            got, want = scorecard_script(c["inputs"], mode), scorecard_expect(c)
            for k in ("codes", "rec_i", "rec_e", "cap_n", "cap_m", "hid"):
                if got[k] != want[k]:
                    fails.append((c["id"], k, want[k], got[k], 0))
    return n, worst, fails, anchor, stat


def property_run(n, mode, seed=20261204, tol=0.5):
    rng = random.Random(seed)
    worst, bad, none_agree, both = 0.0, [], 0, 0
    rel_worst = 0.0
    for _ in range(n):
        p = ref.random_solver_case(rng)
        want = ref.breakeven_piecewise(**p)
        s = ir.Sim(mode)
        try:
            x, s = run_solver(p, mode)
        except ir.SimError as ex:
            bad.append((p, want, "ERR " + str(ex)))
            continue
        if want is None and x is None:
            none_agree += 1
            continue
        if want is None or x is None:
            bad.append((p, want, x))
            continue
        both += 1
        e = abs(want - x)
        lim = max(tol, 0.001 * abs(want))
        if e / lim > rel_worst:
            rel_worst, wc = e / lim, (p, want, x)
        worst = max(worst, e)
        if e > lim:
            bad.append((p, want, x))
    return dict(n=n, both=both, none_agree=none_agree, worst=worst, rel_worst=rel_worst, bad=bad)


def random_candidate(rng):
    """a random full candidate (oracle input dict) for the fuzz test."""
    d = rng.choice("ie")
    P0 = round(rng.uniform(10, 80), 2)
    B = round(rng.uniform(2000, 100000), 1)
    S = round(rng.uniform(2000, 100000), 1)
    mover = S if d == "i" else B
    V0 = 0.0 if rng.random() < 0.08 else round(rng.uniform(0, 0.5) * mover, 1)
    rates = [x * 0.0625 for x in range(-8, 9)]
    r0, r1 = rng.choice(rates), rng.choice(rates)
    s = rng.choice((1, -1))
    verb = rng.choice((1, 2, 3))
    k = round(rng.uniform(0.25, 1.0), 3) if rng.random() < 0.4 else 1.0
    G1 = round(rng.uniform(0, 1.2) * max(B, S) * rng.choice([0.05, 0.3, 1.0]), 1)
    Gc = round(rng.uniform(0, 2000), 1) if rng.random() < 0.6 else 0.0
    G = round(G1 + rng.uniform(0, 1) * Gc, 1)
    nh = rng.choice((0, 1, 1, 2, 3, 4))
    hubs = [dict(px=round(rng.uniform(0.3, 1.8) * P0, 2), headroom=round(rng.uniform(0, 6000), 1), full=int(rng.random() < 0.25))
            for _ in range(nh)]
    return ref.mk(good="x", P0=P0, P=round(P0 * (1 + rng.uniform(-0.75, 0.75)), 2), B=B, S=S, V0=V0, r0=r0, r1=r1, k=k, G1=G1, Gc=Gc,
                  G=G, direction=d, verb=verb, s=s, valid=int(rng.random() > 0.05), owner=int(rng.random() > 0.05),
                  muted=int(rng.random() < 0.05), shortage=rng.choice([0.0, 0.0, 0.0, 0.1, 0.5]), tq=rng.choice([3.0, 4.0, 5.0, 7.0, 10.0, 12.0]),
                  share=rng.choice([0.0, 0.0, 0.01, 0.05, 0.2]), production=rng.choice([0.0, 20000.0]),
                  consumption=rng.choice([0.0, 18000.0]), sep=rng.choice([0.0, 0.95]), a=round(rng.uniform(0.05, 1.0), 3),
                  u=rng.choice([0.5, 1.0, 2.0]), hubs=hubs, rates_known=int(rng.random() > 0.03), g_q=rng.choice([0, 1, 2, 2, 2]),
                  scan_weeks=rng.choice([0, 0, 1, 3]), raise_on=int(rng.random() < 0.5))


def fuzz_run(n, mode, seed=4242):
    rng = random.Random(seed)
    bad, field_worst, counts = [], {}, {}
    for _ in range(n):
        c = random_candidate(rng)
        want = ref.candidate_outputs(ref.evaluate(c))
        try:
            s = run_candidate(c, mode)
        except ir.SimError as ex:
            bad.append((c, "SimError " + str(ex), None))
            continue
        got = cand_result(s)
        rows = compare(want, got, ref.CAND_KEYS)
        for k, w, g, e, t, ok in rows:
            if e != float("inf") and (k not in field_worst or e > field_worst[k][0]):
                field_worst[k] = (e, w, g)
            if not ok:
                counts[k] = counts.get(k, 0) + 1
        if any(not r[5] for r in rows):
            bad.append((c, [r for r in rows if not r[5]], got))
    return dict(n=n, bad=bad, counts=counts, worst=field_worst)


def main(argv):
    mode = "both"
    prop = 0
    emit = None
    run_id = 1
    verbose = "-v" in argv
    if "--mode" in argv:
        mode = argv[argv.index("--mode") + 1]
    if "--property" in argv:
        prop = int(argv[argv.index("--property") + 1])
    fuzz = int(argv[argv.index("--fuzz") + 1]) if "--fuzz" in argv else 0
    if "--emit-selflines" in argv:
        emit = argv[argv.index("--emit-selflines") + 1]
    if "--run-id" in argv:
        run_id = int(argv[argv.index("--run-id") + 1])
    modes = ["trunc", "round"] if mode == "both" else [mode]
    rc = 0
    for m in modes:
        n, worst, fails, anchor, stat = run_all(m, verbose)
        print("== CFixedPoint mode: %s  | %d cases run (candidate + solver + k + scorecard)" % (m, n))
        print("   anchor S2-001 x* = %.5f (oracle 396.0425, spec 396 +- 1)" % anchor)
        print("   worst error per field (abs; tol; case; want; got):")
        for k in sorted(worst):
            e, cid, w, g, t = worst[k]
            print("     %-12s %.5f  tol %.5f  %s  want %s got %s" % (k, e, t, cid, w, g))
        print("   int64 range check: max |value| raw %d (= %.1f), max |a*b| of a multiplication %.3e (limit 9.22e18 if the engine multiplies raw int64), max a*1e5 of a division %.3e, max ops in one eval %d" % (
            stat["maxraw"], stat["maxraw"] / ir.FXS, stat["maxprod"], stat["maxdivnum"], stat["nops"]))
        if fails:
            rc = 1
            print("   FAILED: %d" % len(fails))
            for f in fails:
                print("     FAIL", f)
        else:
            print("   all cases within tolerance")
        if prop:
            r = property_run(prop, m)
            print("   property (%d random solver cases vs oracle breakeven_piecewise): both-root %d, both-None %d, mismatches %d, worst abs err %.4f, worst err/tol %.3f" % (
                r["n"], r["both"], r["none_agree"], len(r["bad"]), r["worst"], r["rel_worst"]))
            for b in r["bad"][:5]:
                print("     BAD", b)
    if fuzz:
        for m in modes:
            r = fuzz_run(fuzz, m)
            print("== fuzz (%s): %d random full candidates vs oracle evaluate(): %d with a field outside tolerance %s" % (m, r["n"], len(r["bad"]), r["counts"]))
            print("   worst error per field: " + "; ".join("%s %.4f" % (k, v[0]) for k, v in sorted(r["worst"].items())))
            for b in r["bad"][:int(os.environ.get("TL_FUZZ_SHOW", "4"))]:
                print("   BAD", {k: b[0][k] for k in ("P0", "P", "B", "S", "V0", "r0", "r1", "k", "G1", "Gc", "G", "direction", "verb", "s")}, b[1])
            if r["bad"]:
                rc = 1
    if emit:
        cases = json.load(open(CASES, encoding="utf-8"))["cases"]
        with open(emit, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(self_lines(cases, modes[0], run_id)) + "\n")
        print("wrote", emit)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
