#!/usr/bin/env python3
"""Replay the in-game post-mortem ("why did this change go this way") from its log lines and confirm the game
computed the step marks, context flags and cause exactly by the rules.

Reads `tli STEP` / `tli WHY` / `tli FRZ` lines from the game log (debug.log, or Trade Lab's rotation-proof copy
tl_capture.log; several logs oldest first are fine).

  STEP  (weeks 4, 9, 13, 26 of an open evaluation): k2 (traders' earnings), k3 (volume), k4 (price), k5 (money) marks,
        f1 / f2 (first and second flag q_i = 1 of the 9-character string fl), and the cause cz / cx are recomputed from
        the logged inputs and compared. Values are logged rounded, so when a recomputed value differs only because an
        input sits within rounding distance of a threshold the line counts as "border", not as a mismatch.
        cx is compared within 0.02 + 0.5 %.
  WHY   (one per finished evaluation): must agree with the last STEP of the same id (k2..k5, f1, f2, cz, cx), except
        tag 5 -> cz must be 2 (the game sets it last), else end >= 3 or tag 6 -> cz must be 1. No earlier STEP for the id -> comparison skipped
        ("no step"). track is recomputed: 1 iff sy >= 1, tag not 5 / 6, end <= 2, wk >= 4 and cz not 42 / 1
        (lines with rv=2, S3 3.16.2: |an| >= flr and cz not 1).
  rv=2 lines (S3 3.16.2): about even outranks the chain only without a forecast (42) or with a forecast also under the floor (43);
        cx of causes 10 / 11 = the demand / production ratio dr / qr; display flag 10 replaces 6 when fa = 0 (the cap was reached
        only after the change). Lines without rv are checked by the old rules.
  FRZ   (at the change): counted; sy is 0 when n == o, else 1..10, and (sy odd) iff (fz even) when sy > 0.
FNA = 9999999 ("no forecast / not measured"): any value >= 9999998.

Usage: python tools/tli_why_check.py [LOG ...]      (default: the Trade Lab rotation-proof copy tl_capture.log)
       python tools/tli_why_check.py --selftest
Exit code 1 when anything mismatches.
"""
import itertools, os, re, sys

LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli (STEP|WHY|FRZ) ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
FLS = re.compile(r"(?<!\w)fl=(\d+)")
FNA = 9999998
MAX_PRINT = 40
EPS = {0: 0.5, 1: 0.05, 2: 0.01, 3: 0.001}   # rounding distance by number of printed decimals

STEP_NEED = "id g d wk e1 em k2 py dv k3 pp pm k4 pw an pt at k5 flr f1 f2 cz cx pk og o n tag pb tq".split()
WHY_NEED = ("id g d o n og au sy yr mo wk end tag pk e1 em k2 py dv k3 pp pm k4 pw an pt at k5 fz oc sh f1 f2 cz cx "
            "flr track").split()
FRZ_NEED = "id slot g d o n og yr mo sy fz e0 e1 pp b0 q0 hp hx".split()
MARKS = ("k2", "k3", "k4", "k5")


def fna(x):
    return x >= FNA


def kv(t):
    return {k: float(v) for k, v in KV.findall(t)}


def eps_of(t, name):
    m = re.search(r"(?<!\w)%s=-?\d+(?:\.(\d+))?" % name, t)
    d = len(m.group(1)) if m and m.group(1) else 0
    return EPS.get(d, 0.5 * 10 ** -d)


def flag_string(t):
    m = FLS.search(t)
    if not m:
        return None
    return m.group(1).zfill(9)


def ratio_ok(meas, fc, tol):
    if abs(meas - fc) <= tol or (fc > 0 and 0.5 * fc <= meas <= 2 * fc) or (fc < 0 and 2 * fc <= meas <= 0.5 * fc):
        return 1
    return 2


def marks(v):
    e1, em = v["e1"], v["em"]
    if fna(e1) or fna(em):
        k2 = 0
    elif (e1 < 22 and em >= 28) or (e1 >= 28 and em < 22) or (e1 < 47 and em >= 53) or (e1 >= 53 and em < 47):
        k2 = 2
    else:
        k2 = 1
    pk = v["pk"] in (1, 2)
    k3 = ratio_ok(v["dv"], v["py"], 0.5 * v["tq"]) if (pk and v["og"] != 6) else 0
    k4 = 0 if fna(v["pp"]) else ratio_ok(v["pm"], v["pp"], 0.01 * abs(v["pb"]))
    if not pk:
        k5 = 0
    else:
        k5 = 2 if (abs(v["an"] - v["pw"]) > v["flr"] or abs(v["at"] - v["pt"]) > v["flr"]) else 1
    return k2, k3, k4, k5


def cause(v, k, q):
    """cz, cx from the inputs v, the marks k = (k2, k3, k4, k5) and the flags q (q[0] = q1)."""
    k2, k3, k4, k5 = k
    q1, q2, q3, q4, q5, q6, q7, q8 = q[0], q[1], q[2], q[3], q[4], q[5], q[6], q[7]
    an, flr, dv, py, pm, pp, pw = v["an"], v["flr"], v["dv"], v["py"], v["pm"], v["pp"], v["pw"]
    n, o, tag = v["n"], v["o"], v["tag"]
    qa = abs(an)
    new = v.get("rv", 0) >= 2
    qw = 1 if 2 in k else 0
    qp = 1 if v["pk"] in (1, 2) else 0
    qo = 1 if (qw or (qp == 0 and an < 0)) else 0
    qx = dv / py if abs(py) >= 0.01 else 0
    qy = pm / pp if abs(pp) >= 0.0001 else 0
    qn = an / pw if abs(pw) >= 1 else 0
    cx = 0
    if tag == 5:
        cz = 2
    elif tag == 6 or q1:
        cz = 1
    elif qa < flr and (not new or qp == 0):
        cz = 42
    elif new and qa < flr and abs(pw) < flr:
        cz = 43
    elif qo and q2:
        cz = 12
    elif qo and q3:
        cz = 10
        cx = v.get("dr", 0.0) if new else 0
    elif qo and q4:
        cz = 11
        cx = v.get("qr", 0.0) if new else 0
    elif qp == 0:
        if an > 0:
            cz = 45
        elif q5 and n < o:
            cz = 20
        elif q6:
            cz = 25
        else:
            cz = 44
    elif qw == 0:
        cz = 40
    elif an >= flr and (k3 == 2 or k4 == 2) and k5 != 2:
        cz = 41
    elif k2 == 2:
        if n > o:
            cz = 21
        else:
            cz = 31
            if abs(v["e1"]) >= 1:
                cx = v["em"] / v["e1"]
    elif k3 == 2:
        if dv < py and q5:
            cz = 20
        elif n < o and q8 and dv > py:
            cz = 24
        elif not q5:
            if abs(qx) >= 1:
                cz, cx = 22, qx
            else:
                cz = 26
                cx = py / dv if abs(dv) >= 0.01 else 0
        else:
            cz, cx = 32, qx
    elif k4 == 2:
        if q7 and pm > pp:
            cz = 23
        elif q6:
            cz = 25
        else:
            cz, cx = 33, qy
    else:
        if q6:
            cz = 25
        else:
            cz, cx = 34, qn
    return cz, max(-999.0, min(999.0, cx))


def cx_close(a, b):
    return abs(a - b) <= 0.02 + 0.005 * abs(b)


def perturbed(v, eps, fields):
    """every copy of v with each of `fields` moved by -eps, 0 or +eps (the unmoved copy first)"""
    es = [eps.get(f, 0.5) for f in fields]
    for ds in itertools.product((0, -1, 1), repeat=len(fields)):
        w = dict(v)
        for f, e, d in zip(fields, es, ds):
            w[f] = v[f] + d * e
        yield w


MARK_IN = {"k2": ("e1", "em"), "k3": ("dv", "py", "tq"), "k4": ("pm", "pp", "pb"),
           "k5": ("an", "pw", "at", "pt", "flr")}
CAUSE_IN = ("an", "flr", "dv", "py", "pm", "pp", "pw", "e1", "em")
WHY_TRACK_IN = ("an", "flr")


class Report:
    def __init__(self):
        self.step = dict(n=0, ok=0, border=0, bad=0)
        self.why = dict(n=0, ok=0, nostep=0, bad=0)
        self.frz = dict(n=0, ok=0, bad=0)
        self.msgs = []
        self.last = {}     # id -> logged fields of the last STEP

    def add(self, date, ident, field, logged, recomputed):
        self.msgs.append("%s id=%s %s: logged %s, recomputed %s" % (date, ident, field, logged, recomputed))


def fmt(x):
    return ("%d" % x) if float(x) == int(x) else ("%.4g" % x)


def do_step(rep, date, rest):
    rep.step["n"] += 1
    v = kv(rest)
    fl = flag_string(rest)
    miss = [f for f in STEP_NEED if f not in v] + (["fl"] if fl is None else [])
    ident = fmt(v["id"]) if "id" in v else "?"
    if miss:
        rep.add(date, ident, "missing fields", ",".join(miss), "-")
        rep.step["bad"] += 1
        return
    eps = {f: eps_of(rest, f) for f in set(sum(MARK_IN.values(), ())) | set(CAUSE_IN)}
    q = [int(c) for c in fl]
    q += [0] * (9 - len(q))
    idx = [i + 1 for i, x in enumerate(q) if x == 1]
    if v.get("rv", 0) >= 2 and v.get("fa", 1) == 0:   # S3 3.16.2: at the cap only after the change
        idx = [10 if i == 6 else i for i in idx]
    f1, f2 = (idx + [0, 0])[:2]
    bad = border = 0
    rk = marks(v)
    eff = []
    for name, got in zip(MARKS, rk):
        log = v[name]
        if log == got:
            eff.append(got)
            continue
        ok = any(marks(w)[MARKS.index(name)] == log for w in perturbed(v, eps, MARK_IN[name]))
        if ok:
            border += 1
            eff.append(int(log))
        else:
            bad += 1
            rep.add(date, ident, name, fmt(log), got)
            eff.append(got)
    for name, got in (("f1", f1), ("f2", f2)):
        if v[name] != got:
            bad += 1
            rep.add(date, ident, name, fmt(v[name]), got)
    cz0, cx0 = cause(v, tuple(eff), q)
    czl, cxl = v["cz"], v["cx"]
    if not (cz0 == czl and cx_close(cxl, cx0)):
        cands = [cause(w, tuple(eff), q) for w in perturbed(v, eps, CAUSE_IN)]
        if any(c[0] == czl and cx_close(cxl, c[1]) for c in cands):
            border += 1
        elif any(c[0] == czl for c in cands):
            bad += 1
            rep.add(date, ident, "cx", "%.2f" % cxl, "%.2f" % next(c[1] for c in cands if c[0] == czl))
        else:
            bad += 1
            rep.add(date, ident, "cz", fmt(czl), cz0)
    if bad:
        rep.step["bad"] += 1
    elif border:
        rep.step["border"] += 1
    else:
        rep.step["ok"] += 1
    rep.last[v["id"]] = {k: v[k] for k in MARKS + ("f1", "f2", "cz", "cx")}


def do_why(rep, date, rest):
    rep.why["n"] += 1
    v = kv(rest)
    miss = [f for f in WHY_NEED if f not in v]
    ident = fmt(v["id"]) if "id" in v else "?"
    if miss:
        rep.add(date, ident, "missing fields", ",".join(miss), "-")
        rep.why["bad"] += 1
        return
    bad = 0
    forced = 2 if v["tag"] == 5 else (1 if (v["end"] >= 3 or v["tag"] == 6) else None)   # the game sets tag 5 last
    if forced is not None and v["cz"] != forced:
        bad += 1
        rep.add(date, ident, "cz (forced)", fmt(v["cz"]), forced)
    st = rep.last.pop(v["id"], None)
    nostep = st is None
    if not nostep:
        for k in MARKS + ("f1", "f2"):
            if v[k] != st[k]:
                bad += 1
                rep.add(date, ident, k + " vs STEP", fmt(v[k]), fmt(st[k]))
        if forced is None:
            if v["cz"] != st["cz"]:
                bad += 1
                rep.add(date, ident, "cz vs STEP", fmt(v["cz"]), fmt(st["cz"]))
            elif not cx_close(v["cx"], st["cx"]):
                bad += 1
                rep.add(date, ident, "cx vs STEP", "%.2f" % v["cx"], "%.2f" % st["cx"])
    def track_of(w):
        base = w["sy"] >= 1 and w["tag"] not in (5, 6) and w["end"] <= 2 and w["wk"] >= 4 and w["cz"] != 1
        if w.get("rv", 0) >= 2:
            return 1 if (base and abs(w["an"]) >= w["flr"]) else 0
        return 1 if (base and w["cz"] != 42) else 0
    track = track_of(v)
    if v["track"] != track and any(track_of(w) == v["track"] for w in perturbed(v, {f: eps_of(rest, f) for f in WHY_TRACK_IN}, WHY_TRACK_IN)):
        track = v["track"]   # border: |an| within rounding distance of the floor
    if v["track"] != track:
        bad += 1
        rep.add(date, ident, "track", fmt(v["track"]), track)
    if bad:
        rep.why["bad"] += 1
    elif nostep:
        rep.why["nostep"] += 1
    else:
        rep.why["ok"] += 1


def do_frz(rep, date, rest):
    rep.frz["n"] += 1
    v = kv(rest)
    miss = [f for f in FRZ_NEED if f not in v]
    ident = fmt(v["id"]) if "id" in v else "?"
    if miss:
        rep.add(date, ident, "missing fields", ",".join(miss), "-")
        rep.frz["bad"] += 1
        return
    bad = 0
    sy, fz = int(v["sy"]), int(v["fz"])
    if v["n"] == v["o"]:
        if sy != 0:
            bad += 1
            rep.add(date, ident, "sy (n == o)", sy, 0)
    elif not 1 <= sy <= 10:
        bad += 1
        rep.add(date, ident, "sy range (n != o)", sy, "1..10")
    if sy > 0 and (sy % 2 == 1) != (fz % 2 == 0):
        bad += 1
        rep.add(date, ident, "sy parity vs fz", "sy %d fz %d" % (sy, fz), "sy odd iff fz even")
    rep.frz["bad" if bad else "ok"] += 1


def check_lines(lines, rep=None):
    rep = rep or Report()
    for raw in lines:
        if " tli " not in raw:
            continue
        m = LINE.search(raw.rstrip("\r\n"))
        if not m:
            continue
        {"STEP": do_step, "WHY": do_why, "FRZ": do_frz}[m.group(1)](rep, m.group(2), m.group(3))
    return rep


def check(paths):
    rep = Report()
    for p in paths:
        if not os.path.exists(p):
            print("log not found: %s" % p)
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            check_lines(f, rep)
    return rep


def summary(rep):
    s, w, f = rep.step, rep.why, rep.frz
    out = ["STEP lines %d: ok %d, border %d, mismatches %d" % (s["n"], s["ok"], s["border"], s["bad"]),
           "WHY lines %d: ok %d, no step %d, mismatches %d" % (w["n"], w["ok"], w["nostep"], w["bad"]),
           "FRZ lines %d: ok %d, mismatches %d" % (f["n"], f["ok"], f["bad"])]
    for m in rep.msgs[:MAX_PRINT]:
        out.append("  MISMATCH " + m)
    if len(rep.msgs) > MAX_PRINT:
        out.append("  ... %d more mismatches" % (len(rep.msgs) - MAX_PRINT))
    return out


def total_bad(rep):
    return rep.step["bad"] + rep.why["bad"] + rep.frz["bad"]


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "tl_capture.log")]
    rep = check(paths)
    print("\n".join(summary(rep)))
    return 1 if total_bad(rep) else 0


# ---------------------------------------------------------------------------------------------------------------- selftest

PFX = "[12:00:00][jomini_effect.cpp(1)]: tli "
BASE = dict(g=1, d=1, wk=4, e1=40.0, em=40.0, py=10.0, dv=10.0, pp=1.0, pm=1.0, pw=100.0, an=100.0, pt=50.0, at=50.0,
            flr=10.0, pk=1, og=1, o=3, n=4, tag=0, pb=1.0, tq=10.0, fa=1, dr=0.0, qr=0.0, rv=2)
STEP_ORDER = "id g d wk e1 em k2 py dv k3 pp pm k4 pw an pt at k5 flr fl f1 f2 cz cx pk og o n tag pb tq fa dr qr rv".split()
K1 = (1, 1, 1, 1)


def f2s(x):
    return str(x) if isinstance(x, int) else "%.2f" % x


def step_line(c):
    d = dict(c)
    d["fl"] = c.get("flraw") or "".join("1" if i in c["flags"] else "0" for i in range(1, 10))
    idx = sorted(c["flags"])
    if c.get("rv", 0) >= 2 and c.get("fa", 1) == 0:
        idx = [10 if i == 6 else i for i in idx]
    d["f1"], d["f2"] = (idx + [0, 0])[:2]
    d["k2"], d["k3"], d["k4"], d["k5"] = c["k"]
    d["cz"], d["cx"] = c["cz"], c["cx"]
    order = STEP_ORDER if c.get("rv", 0) >= 2 else STEP_ORDER[:-4]
    return PFX + "STEP Mar 5, 1861 " + " ".join("%s=%s" % (k, d[k] if k == "fl" else f2s(d[k])) for k in order)


def why_line(c, **over):
    d = dict(c)
    idx = sorted(c["flags"])
    if c.get("rv", 0) >= 2 and c.get("fa", 1) == 0:
        idx = [10 if i == 6 else i for i in idx]
    d["f1"], d["f2"] = (idx + [0, 0])[:2]
    d["k2"], d["k3"], d["k4"], d["k5"] = c["k"]
    d.update(au=0, sy=1, yr=1861, mo=9, wk=26, end=0, fz=0, oc=0, sh=0)
    if c.get("rv", 0) >= 2:
        d["track"] = 1 if (d["tag"] not in (5, 6) and d["cz"] != 1 and abs(d["an"]) >= d["flr"]) else 0
    else:
        d["track"] = 1 if (d["tag"] not in (5, 6) and d["cz"] not in (42, 1)) else 0
    d.update(over)
    order = ("id g d o n og au sy yr mo wk end tag pk e1 em k2 py dv k3 pp pm k4 pw an pt at k5 fz oc sh f1 f2 cz cx "
             "flr track").split() + (["rv"] if c.get("rv", 0) >= 2 else [])
    return PFX + "WHY Sep 3, 1861 " + " ".join("%s=%s" % (k, f2s(d[k])) for k in order)


def frz_line(i, o, n, sy, fz):
    return (PFX + "FRZ Mar 5, 1861 id=%d slot=1 g=1 d=1 o=%d n=%d og=1 yr=1861 mo=3 sy=%d fz=%d e0=1.00 e1=2.00 "
            "pp=1.00 b0=1.00 q0=1.00 hp=0 hx=0" % (i, o, n, sy, fz))


def cases():
    """(name, overrides, flags, marks, cz, cx, extra) hand-written expectations, one per branch of the chain"""
    P = dict(pw=50.0)                       # k5 = 2 (|an - pw| = 50 > flr)
    E = dict(e1=10.0, em=60.0)              # k2 = 2
    NG = dict(pk=0)                         # no card: k3 = k5 = 0
    NGN = dict(pk=0, an=-100.0)
    L = [
        ("tag5", dict(tag=5), set(), K1, 2, 0),
        ("tag6", dict(tag=6), set(), K1, 1, 0),
        ("q1", {}, {1, 2}, K1, 1, 0),
        ("small", dict(an=5.0, pw=5.0), set(), K1, 43, 0),                            # S3 3.16.2: forecast also small
        ("small_old", dict(an=5.0, pw=5.0, rv=0), set(), K1, 42, 0),                  # a line of an older build: about even first
        ("small_nofc", dict(pk=0, an=5.0), set(), (1, 0, 1, 0), 42, 0),
        ("small_negfc", dict(an=5.0, pw=-5.0), set(), K1, 43, 0),
        ("even_bigfc", dict(an=5.0, pw=50.0), set(), (1, 1, 1, 2), 34, 0.1),          # forecast >= floor: the chain runs
        ("even_bigfc_q6", dict(an=-5.0, pw=50.0, fa=0), {6}, (1, 1, 1, 2), 25, 0),     # cap reached only later: display flag 10
        ("even_negfc", dict(an=5.0, pw=-50.0, at=50.0, pt=50.0), set(), (1, 1, 1, 2), 34, -0.1),
        ("q2", E, {2}, (2, 1, 1, 1), 12, 0),
        ("q2q3", E, {2, 3}, (2, 1, 1, 1), 12, 0),
        ("q3", dict(E, dr=-0.4), {3}, (2, 1, 1, 1), 10, -0.4),
        ("q3_old", dict(E, dr=-0.4, rv=0), {3}, (2, 1, 1, 1), 10, 0),
        ("q4q3", dict(E, dr=0.3, qr=0.5), {3, 4}, (2, 1, 1, 1), 10, 0.3),
        ("q4", dict(E, qr=0.5), {4}, (2, 1, 1, 1), 11, 0.5),
        ("nocard_pos", NG, set(), (1, 0, 1, 0), 45, 0),
        ("nocard_q5", dict(NGN, n=2, o=3), {5}, (1, 0, 1, 0), 20, 0),
        ("nocard_q6", NGN, {6}, (1, 0, 1, 0), 25, 0),
        ("nocard_q5q6", dict(NGN, n=4, o=3), {5, 6}, (1, 0, 1, 0), 25, 0),
        ("nocard_neg", NGN, set(), (1, 0, 1, 0), 44, 0),
        ("nocard_q2", NGN, {2}, (1, 0, 1, 0), 12, 0),
        ("clean", {}, set(), K1, 40, 0),
        ("clean_q5q7", {}, {5, 7}, K1, 40, 0),
        ("fna", dict(e1=9999999.0, pp=9999999.0), set(), (0, 1, 0, 1), 40, 0),
        ("og6", dict(og=6), set(), (1, 0, 1, 1), 40, 0),
        ("k3_41", dict(dv=100.0), set(), (1, 2, 1, 1), 41, 0),
        ("k4_41", dict(pm=3.0), set(), (1, 1, 2, 1), 41, 0),
        ("k2_21", dict(E, n=4, o=3), set(), (2, 1, 1, 1), 21, 0),
        ("k2_21b", dict(e1=60.0, em=40.0), set(), (2, 1, 1, 1), 21, 0),
        ("k2_21c", dict(e1=40.0, em=60.0), set(), (2, 1, 1, 1), 21, 0),
        ("k2_31", dict(E, n=3, o=4), set(), (2, 1, 1, 1), 31, 6.0),
        ("k2_31b", dict(e1=30.0, em=15.0, n=3, o=3), set(), (2, 1, 1, 1), 31, 0.5),
        ("k2_31c", dict(e1=0.5, em=60.0, n=3, o=4), set(), (2, 1, 1, 1), 31, 0),
        ("k1_edge", dict(e1=22.0, em=28.0), set(), K1, 40, 0),
        ("k3_22", dict(P, dv=100.0, n=4, o=3), set(), (1, 2, 1, 2), 22, 10.0),
        ("k3_22clamp", dict(P, dv=100000.0, n=4, o=3), set(), (1, 2, 1, 2), 22, 999.0),
        ("k3_26", dict(P, dv=1.0, n=4, o=3), set(), (1, 2, 1, 2), 26, 10.0),
        ("k3_26z", dict(P, dv=0.0, n=4, o=3), set(), (1, 2, 1, 2), 26, 0),
        ("k3_32", dict(P, dv=100.0, n=4, o=3), {5}, (1, 2, 1, 2), 32, 10.0),
        ("k3_20", dict(P, dv=1.0), {5}, (1, 2, 1, 2), 20, 0),
        ("k3_20neg", dict(P, dv=-30.0, py=-10.0), {5}, (1, 2, 1, 2), 20, 0),
        ("k3_24", dict(P, dv=100.0, n=2, o=3, flraw="10"), {8}, (1, 2, 1, 2), 24, 0),
        ("k4_23", dict(P, pm=3.0), {7}, (1, 1, 2, 2), 23, 0),
        ("k4_25", dict(P, pm=3.0), {6}, (1, 1, 2, 2), 25, 0),
        ("k4_33hi", dict(P, pm=3.0), set(), (1, 1, 2, 2), 33, 3.0),
        ("k4_33lo", dict(P, pm=0.2), set(), (1, 1, 2, 2), 33, 0.2),
        ("k5_25", P, {6}, (1, 1, 1, 2), 25, 0),
        ("k5_34", P, set(), (1, 1, 1, 2), 34, 2.0),
        ("k5_34z", dict(pw=0.5), set(), (1, 1, 1, 2), 34, 0),
        ("k5_34at", dict(at=80.0), set(), (1, 1, 1, 2), 34, 1.0),
    ]
    out = []
    for i, (name, ov, flags, k, cz, cx) in enumerate(L):
        c = dict(BASE)
        c.update(ov)
        c.update(id=100 + i, name=name, flags=set(flags), k=k, cz=cz, cx=cx)
        out.append(c)
    return out


def selftest():
    fails = 0
    cs = cases()
    byname = {c["name"]: c for c in cs}

    def run(lines):
        return check_lines(lines)

    # 1) every good case: STEP and its WHY pass
    lines = []
    for c in cs:
        lines += [step_line(c), why_line(c)]
    lines += [frz_line(1, 3, 4, 1, 0), frz_line(2, 3, 4, 2, 1), frz_line(3, 3, 4, 10, 3), frz_line(4, 3, 3, 0, 5),
              frz_line(5, 4, 3, 9, 0)]
    # WHY variants that are fine: forced cz, tag 5 / 6, no earlier STEP
    c = dict(byname["clean"], id=900)
    lines += [step_line(c), why_line(c, end=3, cz=1, track=0)]
    c = dict(byname["clean"], id=901)
    lines += [step_line(c), why_line(c, end=4, cz=1, track=0)]
    c = dict(byname["clean"], id=902)
    lines += [why_line(c)]
    rep = run(lines)
    print("good log:", " | ".join(summary(rep)[:3]))
    exp_codes = {2, 1, 42, 43, 12, 10, 11, 45, 20, 25, 44, 40, 41, 21, 31, 22, 26, 32, 24, 23, 33, 34}
    got_codes = {c["cz"] for c in cs}
    got_marks = {i: {c["k"][i] for c in cs} for i in range(4)}
    if rep.msgs or rep.step["bad"] or rep.why["bad"] or rep.frz["bad"]:
        fails += 1
        print("FAIL good log reported mismatches:")
        print("\n".join("  " + m for m in rep.msgs[:MAX_PRINT]))
    if rep.step["n"] != len(cs) + 2 or rep.step["border"] != 0:
        fails += 1
        print("FAIL STEP tally", rep.step)
    if rep.why["nostep"] != 1 or rep.frz["n"] != 5:
        fails += 1
        print("FAIL WHY / FRZ tally", rep.why, rep.frz)
    if got_codes != exp_codes:
        fails += 1
        print("FAIL cause codes not all covered, missing", sorted(exp_codes - got_codes), "extra", sorted(got_codes - exp_codes))
    for i, name in enumerate(MARKS):
        if got_marks[i] != {0, 1, 2}:
            fails += 1
            print("FAIL mark %s values covered %s" % (name, sorted(got_marks[i])))

    # 2) border: an input within rounding distance of a threshold is not a mismatch
    c = dict(byname["clean"], id=950, e1=21.99, em=28.0, k=(1, 1, 1, 1))       # e1 could be 22.00 -> k2 1; recompute 2
    rep = run([step_line(c)])
    if rep.step["border"] != 1 or rep.step["bad"]:
        fails += 1
        print("FAIL border case", rep.step, rep.msgs)

    # 3) broken variants, each must be caught
    def setf(line, key, val):
        pat = r"(?<!\w)%s=\S+" % key
        assert re.search(pat, line), (key, line)
        return re.sub(pat, "%s=%s" % (key, val), line, count=1)

    broken = []
    base = byname["clean"]
    sl, wl = step_line(base), why_line(base)
    broken.append(("wrong mark k5", [setf(sl, "k5", "2")]))
    broken.append(("wrong mark k2 (FNA case)", [setf(step_line(byname["fna"]), "k2", "1")]))
    broken.append(("wrong mark k3 (og 6)", [setf(step_line(byname["og6"]), "k3", "1")]))
    broken.append(("wrong cause", [setf(sl, "cz", "44")]))
    broken.append(("wrong cause (forced tag)", [setf(step_line(byname["tag5"]), "cz", "40")]))
    broken.append(("wrong cx", [setf(step_line(byname["k3_22"]), "cx", "12.00")]))
    broken.append(("wrong cx (clamp)", [setf(step_line(byname["k3_22clamp"]), "cx", "10000.00")]))
    two = byname["clean_q5q7"]
    broken.append(("wrong f1 order", [setf(setf(step_line(two), "f1", "7"), "f2", "5")]))
    broken.append(("wrong f2", [setf(step_line(two), "f2", "0")]))
    broken.append(("wrong track", [sl, setf(wl, "track", "0")]))
    broken.append(("wrong track (cz 42)", [step_line(byname["small_old"]), setf(why_line(byname["small_old"]), "track", "1")]))
    broken.append(("wrong track (about even, rv 2)", [step_line(byname["even_bigfc"]), setf(why_line(byname["even_bigfc"]), "track", "1")]))
    broken.append(("about even outranks a big forecast (rv 2)", [setf(step_line(byname["even_bigfc"]), "cz", "42")]))
    broken.append(("small forecast not 43", [setf(step_line(byname["small"]), "cz", "42")]))
    broken.append(("flag 6 kept though the cap came later", [setf(step_line(byname["even_bigfc_q6"]), "f1", "6")]))
    broken.append(("demand factor missing", [setf(step_line(byname["q3"]), "cx", "0.00")]))
    broken.append(("WHY cz differs from last STEP", [sl, setf(wl, "cz", "25")]))
    broken.append(("WHY mark differs from last STEP", [sl, setf(wl, "k3", "2")]))
    broken.append(("WHY cx differs from last STEP", [step_line(byname["k3_22"]), setf(why_line(byname["k3_22"]), "cx", "5.00")]))
    broken.append(("WHY end 3 keeps cz", [sl, why_line(base, end=3, track=0)]))
    broken.append(("WHY tag 5 wrong cz", [step_line(byname["tag5"]), why_line(byname["tag5"], cz=40, track=0)]))
    broken.append(("WHY vs a later STEP", [sl, step_line(dict(byname["k5_34"], id=base["id"])), wl]))
    broken.append(("FRZ sy 0 though n != o", [frz_line(7, 3, 4, 0, 0)]))
    broken.append(("FRZ sy too big", [frz_line(7, 3, 4, 11, 1)]))
    broken.append(("FRZ sy > 0 though n == o", [frz_line(7, 3, 3, 1, 0)]))
    broken.append(("FRZ parity", [frz_line(7, 3, 4, 1, 1)]))
    caught = 0
    for name, ls in broken:
        r = run(ls)
        if total_bad(r) > 0:
            caught += 1
        else:
            fails += 1
            print("FAIL not caught: %s" % name)
    if fails:
        print("TLI_WHY_CHECK SELFTEST FAILED (%d problems, broken variants caught %d of %d)" % (fails, caught, len(broken)))
        return 1
    print("TLI_WHY_CHECK SELFTEST PASSED (broken variants caught %d of %d)" % (caught, len(broken)))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
