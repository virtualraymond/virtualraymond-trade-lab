#!/usr/bin/env python3
"""Trade Lab self-test checker (Stage 2 step 1).

Reads the `tl SELF*` lines the in-game button "Run Trade Lab self-test (S2)" writes, takes the LATEST run, compares every
SELF line with tools/tl_cases.json using the design tolerances (money and volumes max(0.5, 0.1 %), codes exact, dprice 0.01 pp,
k 0.001; the anchor uses its own +-1 on x*), prints PASS/FAIL per case and a summary, and interprets SELFNUM (fixed-point
precision, rounding mode, range) and SELFGV (goods-scope variable).

Usage: python tl_selfcheck.py [logs_dir] [--file LOG ...] [--cases tl_cases.json] [-q]
       python tl_selfcheck.py --selftest         (offline: feeds lines produced by the fixed-point simulator, tools/tl_eval_sim.py)
File discovery as tl_analyze.py: <logs_dir>\\tl_capture.log first (rotation-proof copy), then debug*.log by mtime.
Exit code 0 = every candidate/solver/k case passed (scorecards are judged from the cid#k / cid lines of step 3)."""
import glob, json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DEFAULT_LOGS = r"C:\Users\virtu.RAYMONDPC\OneDrive\Documents\Paradox Interactive\Victoria 3\logs"
CASES = os.path.join(HERE, "tl_cases.json")
LINE_RE = re.compile(r"\btl (SELFBEGIN|SELFEND|SELFNUM|SELFGV|SELF) (.*)$")
KV_RE = re.compile(r"([A-Za-z0-9_]+)=(\S+)")
OUTCOME = {0: None, 1: "pays_if", 2: "never_pays", 3: "pays_unless", 4: "pays_even_if_all_lost", 5: "pays_always"}
KFLAG = {1: "measured", 2: "last known", 3: "split unverified"}
NEED_MAX_VALUE = 2.0e6        # largest |value| the evaluator holds (simulator: 1.9e6)
NEED_MAX_PRODUCT = 1.7e6      # largest |a*b| of a multiplication in value units (simulator: raw 1.7e16)


def num(s):
    s = s.strip().rstrip(",;)")
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def files_by_mtime(d, patterns):
    fs = []
    for p in patterns:
        fs += glob.glob(os.path.join(d, p))
    return sorted(set(fs), key=os.path.getmtime)


def read_self(files):
    """-> list of (tag, rest, raw) in file order, de-duplicated within the source."""
    out, seen = [], set()
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for l in fh:
                    m = LINE_RE.search(l)
                    if not m:
                        continue
                    key = (m.group(1), m.group(2).strip())
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append((m.group(1), m.group(2).strip()))
        except OSError:
            pass
    return out


def latest_run(lines):
    """lines after the last SELFBEGIN (and with its run id)."""
    idx = [i for i, (t, _) in enumerate(lines) if t == "SELFBEGIN"]
    if not idx:
        return None, []
    i0 = idx[-1]
    begin = lines[i0][1]
    m = re.search(r"run=(\d+)", begin)
    run = int(m.group(1)) if m else None
    body = []
    for t, r in lines[i0 + 1:]:
        if t == "SELFBEGIN":
            break
        mm = re.search(r"run=(\d+)", r)
        if run is not None and mm and int(mm.group(1)) != run:
            continue
        body.append((t, r))
    return (run, begin), body


def kvs(rest):
    return {k: v for k, v in KV_RE.findall(rest)}


# ---------------------------------------------------------------------------
def numeric_tol(case, key, want):
    """tolerance for a numeric field: the case's own tolerance entry if present, else max(0.5, 0.1 %); dprice 0.01; codes exact."""
    if want is None:
        return 0.0
    t = case.get("tolerance", {}).get(key)
    if isinstance(t, (int, float)):
        return float(t)
    if key == "dprice_pp":
        return 0.01
    return max(0.5, 0.001 * abs(want))


def check_candidate(case, kv):
    exp = case["expected"]
    miss = [k for k in ("code", "n0", "mode", "xs", "xp", "w", "dpp", "d1", "rb", "glo", "ghi", "out", "rec", "rv", "none") if k not in kv]
    if miss:
        return [("fields", None, "missing " + ",".join(miss), float("inf"), 0, False)]
    v = {k: num(x) for k, x in kv.items() if k != "run"}
    none = int(v["none"])
    code = int(v["code"])
    got = dict(code=code, posture=code // 10, plaus=code % 10, mode="req" if v["mode"] == 0 else "tol",
               outcome=OUTCOME.get(int(v["out"]), "?"), recommendable=int(v["rec"]), rev_step=int(v["rv"]),
               n0=v["n0"], x_c=None if none & 1 else v["xs"], x_p=None if none & 2 else v["xp"], worst=v["w"],
               dprice_pp=None if none & 16 else v["dpp"], d1=None if none & 4 else v["d1"],
               rev_best=None if none & 8 else v["rb"], G_lo=v["glo"], G_hi=v["ghi"])
    rows = []
    for k in ("code", "posture", "plaus", "mode", "outcome", "recommendable", "rev_step", "n0", "x_c", "x_p", "worst",
              "dprice_pp", "d1", "rev_best", "G_lo", "G_hi"):
        if k not in exp:
            continue
        w, g = exp[k], got[k]
        if w is None or g is None or isinstance(w, str) or k in ("code", "posture", "plaus", "recommendable", "rev_step"):
            ok = (w == g)
            rows.append((k, w, g, 0.0 if ok else float("inf"), 0.0, ok))
        else:
            t = numeric_tol(case, k, w)
            e = abs(w - g)
            # the log prints finite decimals: allow the print resolution on top of the tolerance
            rows.append((k, w, g, e, t, e <= t + 1e-9))
    return rows


def check_solver(case, kv):
    if "xs" not in kv or "none" not in kv:
        return [("fields", None, "missing xs/none", float("inf"), 0, False)]
    w = case["expected"]["x"]
    g = None if int(num(kv["none"])) else num(kv["xs"])
    t = numeric_tol(case, "x", w)
    if w is None or g is None:
        ok = (w is None and g is None)
        return [("x", w, g, 0.0 if ok else float("inf"), 0.0, ok)]
    e = abs(w - g)
    return [("x", w, g, e, t, e <= t + 1e-9)]


def check_k(case, kv):
    if "k" not in kv or "flag" not in kv:
        return [("fields", None, "missing k/flag", float("inf"), 0, False)]
    e = case["expected"]
    k, fl = num(kv["k"]), KFLAG.get(int(num(kv["flag"])), "?")
    return [("k", e["k"], k, abs(e["k"] - k), 0.001, abs(e["k"] - k) <= 0.001 + 1e-9),
            ("flag", e["flag"], fl, 0.0 if fl == e["flag"] else float("inf"), 0.0, fl == e["flag"])]


def check_scorecard(case, by):
    """scorecard case: one `cid#k code=` line per candidate (list order) + one `cid rec_i= rec_e= cap_n= cap_m= hid=` line."""
    import tl_eval_sim as SIM
    cid = case["id"]
    want = SIM.scorecard_expect(case)
    rows = []
    if cid not in by:
        return (cid, "FAIL", [("line", None, "no SELF line in this run", float("inf"), 0, False)], None)
    kv = kvs(by[cid])
    for k in ("rec_i", "rec_e", "cap_n", "cap_m", "hid"):
        g = num(kv.get(k, ""))
        rows.append((k, want[k], g, 0.0 if g == want[k] else float("inf"), 0.0, g == want[k]))
    for i, w in enumerate(want["codes"], 1):
        line = by.get("%s#%d" % (cid, i))
        g = num(kvs(line).get("code", "")) if line else None
        rows.append(("code#%d" % i, w, g, 0.0 if g == w else float("inf"), 0.0, g == w))
    return (cid, "PASS" if all(r[5] for r in rows) else "FAIL", rows, by[cid])


def check_cases(cases, body):
    by = {}
    for t, rest in body:
        if t == "SELF":
            cid = rest.split()[0]
            by[cid] = rest
    results = []
    for c in cases:
        cid, t = c["id"], c["type"]
        if t == "scorecard":
            results.append(check_scorecard(c, by))
            continue
        if cid not in by:
            results.append((cid, "FAIL", [("line", None, "no SELF line in this run", float("inf"), 0, False)], None))
            continue
        kv = kvs(by[cid])
        rows = {"candidate": check_candidate, "solver": check_solver, "k": check_k}[t](c, kv)
        results.append((cid, "PASS" if all(r[5] for r in rows) else "FAIL", rows, by[cid]))
    return results


# ---------------------------------------------------------------------------
def classify_ladder(vals):
    """vals: [(exp, value or None)] for 10^exp ladder. -> (largest surviving exponent, verdict text)."""
    ok_exp = None
    first_bad = None
    for e, v in vals:
        if v is not None and abs(v - 10.0 ** e) <= max(1.0, 1e-9 * 10.0 ** e):
            if first_bad is None:
                ok_exp = e
        elif first_bad is None:
            first_bad = e
    if first_bad is None:
        return ok_exp, "no overflow up to 1e%d" % ok_exp
    tail = [v for e, v in vals if e >= first_bad]
    if len(tail) >= 2 and all(v is not None and v == tail[0] for v in tail):
        return ok_exp, "SATURATES / CLAMPS at %s from 1e%d on" % (("%.5f" % tail[0]), first_bad)
    if any(v is not None and v < 0 for v in tail):
        return ok_exp, "WRAPS (negative / garbage values from 1e%d on)" % first_bad
    return ok_exp, "WRAPS or loses precision from 1e%d on (values %s)" % (first_bad, ", ".join("%.0f" % v for v in tail[:3] if v is not None))


def interpret_selfnum(body):
    parts = {}
    for t, rest in body:
        if t == "SELFNUM":
            kv = kvs(rest)
            if "part" in kv:
                parts[kv["part"]] = {k: num(v) for k, v in kv.items() if k not in ("part", "run")}
    out, ok = [], True
    if not parts:
        return ["SELFNUM: no lines in this run"], False
    p = parts.get("prec")
    if p:
        prec, p23, n23, n72, n73, mh1, mh2 = (p.get(k) for k in ("prec", "p23", "negp23", "negdiv", "neg73", "mulh", "mulh2"))
        out.append("precision: 1/3 stored as %.5f -> %s" % (prec, "5 decimals (1e-5) as designed" if abs(prec - 0.33333) < 1e-9 else "NOT 5 decimals"))
        if abs(prec - 0.33333) >= 1e-9:
            ok = False
        mode = "round-to-nearest" if abs(p23 - 0.66667) < 1e-9 else ("truncation" if abs(p23 - 0.66666) < 1e-9 else "unknown")
        neg = ("toward zero" if abs(n23 + 0.66666) < 1e-9 else ("half away / floor" if abs(n23 + 0.66667) < 1e-9 else "unknown"))
        out.append("rounding: 2/3 -> %.5f (%s), -2/3 -> %.5f (%s), -7/3 -> %.5f (%s), -7/2 -> %.5f" % (
            p23, mode, n23, neg, n73, "floor" if abs(n73 + 2.33334) < 1e-9 else ("toward zero / nearest" if abs(n73 + 2.33333) < 1e-9 else "unknown"), n72))
        out.append("multiply rounding: 0.00003*0.5 = %.5f (%s), 0.00001*0.5 = %.5f (%s)" % (
            mh1, "truncates" if mh1 == 0.00001 else ("rounds half up" if abs(mh1 - 0.00002) < 1e-9 else "?"),
            mh2, "truncates" if mh2 == 0.0 else ("rounds half up" if abs(mh2 - 0.00001) < 1e-9 else "?")))
        out.append("   (the simulator tools/tl_eval_sim.py passes every case under BOTH truncation and round-to-nearest)")
    ld = parts.get("ladder")
    if ld:
        vals = [(e, ld.get("l%d" % e)) for e in range(3, 16)]
        ok_exp, verdict = classify_ladder(vals)
        out.append("range (x10 multiply ladder from 1e3): largest value that survives 1e%d; past it: %s" % (ok_exp, verdict))
        if ok_exp is None or 10.0 ** ok_exp < NEED_MAX_VALUE:
            ok = False
            out.append("   PROBLEM: the evaluator needs values up to ~%.0e" % NEED_MAX_VALUE)
        else:
            out.append("   OK for the evaluator (needs values up to ~%.0e, products up to ~%.1e)" % (NEED_MAX_VALUE, NEED_MAX_PRODUCT))
    lit = parts.get("literals")
    if lit:
        LIT = [21474, 21475, 100000, 1000000, 1000000000, 3000000000, 10000000000, 1000000000000, 10000000000000, 90000000000000, 100000000000000, 1000000000000000]
        good = [x for i, x in enumerate(LIT) if lit.get("u%d" % i) is not None and abs(lit["u%d" % i] - x) <= 1]
        bad = [(x, lit.get("u%d" % i)) for i, x in enumerate(LIT) if not (lit.get("u%d" % i) is not None and abs(lit["u%d" % i] - x) <= 1)]
        out.append("storage of literals: largest stored exactly %s; first mismatch %s" % (("%.0e" % max(good)) if good else "none",
                   ("%.0e -> %s" % bad[0]) if bad else "none (all 12 literals up to 1e15 held)"))
    pr = parts.get("prod")
    if pr:
        out.append("products: 1e5*1e5 = %.0f (want 1e10), 5e4*5e4 = %.0f (2.5e9), 3e4*3e4 = %.0f (9e8), 3.1e4*3.1e4 = %.0f (9.61e8)" % (
            pr.get("pa", float("nan")), pr.get("pb", float("nan")), pr.get("pc", float("nan")), pr.get("pd", float("nan"))))
        good = abs(pr.get("pa", 0) - 1e10) < 1 and abs(pr.get("pb", 0) - 2.5e9) < 1
        out.append("   multiplication keeps its intermediate wide enough: %s" % ("yes" if good else "NO: raw int64 product overflow (the evaluator's largest product is ~1.7e6 value units, i.e. raw 1.7e16 vs 9.2e18)"))
        out.append("divisions: 1e7/3 = %s, 1e8/3 = %s, 1e9/3 = %s, 1e10/3 = %s (want 3333333.33, 33333333.33, 333333333.33, 3333333333.33)" % tuple(
            "%.2f" % pr[k] if pr.get(k) is not None else "?" for k in ("dv7", "dv8", "dv9", "dv10")))
    s = parts.get("summary")
    if s:
        out.append("SELFNUM summary line: prec=%s range=1e%s negdiv=%s (range = script-side naive count, see the ladder above for the true one)" % (
            s.get("prec"), int(s["range"]) if s.get("range") is not None else "?", s.get("negdiv")))
    return out, ok


def interpret_selfgv(body):
    gv = [rest for t, rest in body if t == "SELFGV"]
    if not gv:
        return ["SELFGV: no line in this run (the goods-scope block did not reach its log, check error.log for a script error there)"], False
    r = gv[-1]
    kv = kvs(r)
    val = kv.get("script")
    if val == "7" or (num(val) == 7.0):
        return ["SELFGV script=7: g:paper = { set_variable }, has_variable on the goods scope and scope:x.var: read-back all WORK in script (labelled unproven: no vanilla grep hit)"], True
    return ["SELFGV script=%s: the script read-back of a goods-scope variable did NOT work (value 7 expected). Check error.log for the first tl_ lines after the run;"
            " fall back to the design's player-variable route (design 3.3)" % val], False


# ---------------------------------------------------------------------------
def report(cases, body, header, quiet=False):
    results = check_cases(cases, body)
    npass = sum(1 for r in results if r[1] == "PASS")
    nfail = sum(1 for r in results if r[1] == "FAIL")
    nskip = sum(1 for r in results if r[1] == "SKIP")
    print("Self-test run: %s" % header)
    for cid, st, rows, raw in results:
        if st == "SKIP":
            if not quiet:
                print("SKIP  %s (step 3)" % cid)
            continue
        if st == "PASS":
            worst = max((r for r in rows if r[3] != float("inf")), key=lambda r: (r[3] / r[4]) if r[4] else r[3], default=None)
            if not quiet:
                print("PASS  %s%s" % (cid, ("   worst %s err %.4f (tol %.4f)" % (worst[0], worst[3], worst[4])) if worst and worst[4] else ""))
        else:
            print("FAIL  %s" % cid)
            for k, w, g, e, t, ok in rows:
                if not ok:
                    print("      %-12s want %s got %s (err %s, tol %s)" % (k, w, g, e, t))
            if raw:
                print("      line:", raw[:240])
    print("\nSUMMARY: %d PASS, %d FAIL, %d skipped of %d cases" % (npass, nfail, nskip, len(results)))
    anchor = [r for r in results if r[0] == "S2-001-anchor"]
    if anchor and anchor[0][3]:
        kv = kvs(anchor[0][3])
        if "xs" in kv:
            x = num(kv["xs"])
            print("ANCHOR S2-001: x* = %.3f (paper break-even 396 +- 1 at G 9000, m 1): %s" % (x, "PASS" if abs(x - 396.0) <= 1.0 else "FAIL"))
            if abs(x - 396.0) > 1.0:
                nfail += 1
    lines, ok_num = interpret_selfnum(body)
    print("\nSELFNUM")
    for l in lines:
        print("  " + l)
    lines, ok_gv = interpret_selfgv(body)
    print("\nSELFGV")
    for l in lines:
        print("  " + l)
    print("\nGUI goods-variable test (read it in the Trade Lab journal widget, below the scorecard rows):")
    print("  'GV test, GUI read Goods.MakeScope.Var: paper tl_gvt = 7  (7 = OK)'  -> the GUI path Goods.MakeScope.Var('x') works on goods scope (design 3.3 first choice).")
    print("  '... paper tl_gvt is NOT SET on the goods scope  (FAIL)'              -> the GUI read ran but the variable was not there.")
    print("  no 'GV test, GUI read' line at all                                    -> the list item / Scope.GetGoods / Var read failed in the GUI (look for gui errors in error.log).")
    print("  'GV test, script read of paper tl_gvt: 7' belongs to the script side and should match SELFGV script=7.")
    return nfail == 0 and npass > 0, ok_num, ok_gv


def main(argv):
    cases_path = CASES
    files = []
    quiet = "-q" in argv
    logs = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--file":
            files.append(argv[i + 1]); i += 2; continue
        if a == "--cases":
            cases_path = argv[i + 1]; i += 2; continue
        if a in ("-q", "--selftest"):
            i += 1; continue
        logs = a
        i += 1
    if "--selftest" in argv:
        return selftest()
    cases = json.load(open(cases_path, encoding="utf-8"))["cases"]
    if not files:
        logs = logs or DEFAULT_LOGS
        sources = [files_by_mtime(logs, ["tl_capture.log"]), files_by_mtime(logs, ["debug*.log"])]
    else:
        sources = [files]
    for src in sources:
        lines = read_self(src)
        head, body = latest_run(lines)
        if head:
            print("source: %s" % ", ".join(src))
            ok_cases, ok_num, ok_gv = report(cases, body, head[1][:80], quiet)
            return 0 if (ok_cases and ok_num) else 1
    print("no 'tl SELFBEGIN' line found in %s: click the self-test button in the journal widget first" % (logs or files))
    return 2


# ---------------------------------------------------------------------------
def synth_lines(mode, run_id=7, corrupt=False, ladder="ok"):
    """lines as the game would write them (from the fixed-point simulator), for the offline test."""
    import tl_eval_sim as SIM
    cases = json.load(open(CASES, encoding="utf-8"))["cases"]
    L = ["tl SELFBEGIN February 3, 1934 S2 2.1 00:00 run=%d" % run_id]
    L += SIM.self_lines(cases, mode, run_id)
    if corrupt:   # break the anchor (x* off by 3) and one code
        L = [l.replace("xs=396.0", "xs=399.0").replace("xs=395.", "xs=399.") if "S2-001-anchor" in l else l for l in L]
        L = [l.replace("code=31 ", "code=21 ", 1) if "S2-002" in l else l for l in L]
    rnd = mode == "round"
    p13, p23 = 0.33333, (0.66667 if rnd else 0.66666)
    L.append("tl SELFNUM February 3, 1934 run=%d part=prec prec=%.5f p23=%.5f negp23=%.5f negdiv=-3.50000 neg73=-2.33333 mulh=%.5f mulh2=%.5f" % (
        run_id, p13, p23, -p23, 0.00002 if rnd else 0.00001, 0.00001 if rnd else 0.0))
    lad = {e: float(10 ** e) for e in range(3, 16)}
    if ladder == "saturate":
        for e in range(12, 16):
            lad[e] = 92233720368547.75807
    if ladder == "wrap":
        for e, v in zip(range(9, 16), (-1.2e6, 5.5e5, -3e7, 9e3, -77.0, 1.0, 4.0)):
            lad[e] = v
    L.append("tl SELFNUM February 3, 1934 run=%d part=ladder %s" % (run_id, " ".join("l%d=%.0f" % (e, lad[e]) for e in range(3, 16))))
    LIT = [21474, 21475, 100000, 1000000, 1000000000, 3000000000, 10000000000, 1000000000000, 10000000000000, 90000000000000, 100000000000000, 1000000000000000]
    L.append("tl SELFNUM February 3, 1934 run=%d part=literals %s" % (run_id, " ".join("u%d=%d" % (i, x if x < 1e14 else 92233720368547) for i, x in enumerate(LIT))))
    L.append("tl SELFNUM February 3, 1934 run=%d part=prod pa=10000000000 pb=2500000000 pc=900000000 pd=961000000 dv7=3333333.33 dv8=33333333.33 dv9=333333333.33 dv10=3333333333.33 rexp=15" % run_id)
    L.append("tl SELFNUM February 3, 1934 run=%d part=summary prec=0.33333 range=15 negdiv=-3.50000" % run_id)
    L.append("tl SELFGV February 3, 1934 run=%d script=none proof=proven-none" % run_id)
    L.append("tl SELFEND February 3, 1934 run=%d n=60" % run_id)
    return L


def selftest():
    import tempfile
    cases = json.load(open(CASES, encoding="utf-8"))["cases"]
    rc = 0
    for mode in ("trunc", "round"):
        lines = synth_lines(mode)
        # an older run before it (must be ignored) and noise lines
        old = ["tl SELFBEGIN January 1, 1934 S2 2.1 00:00 run=6", "tl SELF S2-001-anchor code=0 n0=0 run=6"]
        raw = ["[10:00:00][x.cpp:1]: " + l for l in old + lines]
        path = os.path.join(tempfile.gettempdir(), "tl_selfcheck_test_%s.log" % mode)
        open(path, "w", encoding="utf-8").write("\n".join(raw) + "\n")
        print("##### offline test, simulator mode %s (expect all PASS)" % mode)
        ok = main(["--file", path, "-q"])
        print("exit code", ok)
        rc |= (ok != 0)
    bad = synth_lines("trunc", corrupt=True)
    path = os.path.join(tempfile.gettempdir(), "tl_selfcheck_test_bad.log")
    open(path, "w", encoding="utf-8").write("\n".join(bad) + "\n")
    print("##### offline test with a corrupted anchor and code (expect FAIL, exit 1)")
    ok = main(["--file", path, "-q"])
    print("exit code", ok)
    rc |= (ok != 1)
    for ladder in ("saturate", "wrap"):
        path = os.path.join(tempfile.gettempdir(), "tl_selfcheck_test_%s.log" % ladder)
        open(path, "w", encoding="utf-8").write("\n".join(synth_lines("trunc", ladder=ladder)) + "\n")
        print("##### ladder variant %s (classification only)" % ladder)
        main(["--file", path, "-q"])
    print("\nselftest %s" % ("FAILED" if rc else "OK"))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
