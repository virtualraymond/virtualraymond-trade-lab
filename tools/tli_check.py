#!/usr/bin/env python3
"""Check the in-game Trade Lab Impact numbers against the offline math.

Reads `tli DEC` / `tli W` / `tli HIST` lines from the game log (debug.log, or Trade Lab's rotation-proof copy
tl_capture.log), recomputes every logged week from the logged inputs with the same formulas as the oracle
(`tools/tl_track.py --impact` in the Trade Lab repo), and reports mismatches. When Trade Lab's own `tl ROW`
line for the same good and date is in the log, the inputs are compared with it too.

Usage: python tools/tli_check.py [LOG ...]
"""
import os, re, sys

PRICE_RANGE = 0.75
LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli? (DEC|W|HIST|ROW|WEEK) ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")


def kv(t):
    return {k: float(v) for k, v in KV.findall(t)}


def offset(b, s):
    return PRICE_RANGE * max(-1.0, min(1.0, (b - s) / min(b, s)))


def close(a, b, tol):
    return abs(a - b) <= tol


def check(paths):
    dec = {}          # (good) -> baseline of the open slot
    st = dict(weeks=0, bad=0, rows=0, rowbad=0, decs=0, hist=0)
    sums = {}
    rows = {}
    msgs = []
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            if " tl" not in raw:
                continue
            m = LINE.search(raw.rstrip())
            if not m:
                continue
            tag, date, rest = m.groups()
            is_tli = ": tli " in raw
            if tag == "ROW" and not is_tli:
                g = rest.split(" ", 1)[0]
                rows[(date, g)] = kv(rest)
                continue
            if not is_tli:
                continue
            if tag == "DEC":
                g, tok = rest.split(" ", 2)[:2]
                key = (g, 1 if tok == "exp" else 0)
                d = kv(rest)
                dec[key] = d
                sums[key] = dict(T=0.0, Gv=0.0, B=0.0, Pr=0.0)
                st["decs"] += 1
            elif tag == "W":
                g = rest.split(" ", 1)[0]
                w = kv(rest)
                # I 0.2.0: v = volume of the direction, r = its rate, d = direction (0 imports, 1 exports); older: imp, ir
                if "v" in w:
                    w["imp"] = w["v"]
                if "r" in w:
                    w["ir"] = w["r"]
                di = int(w.get("d", 0))
                key = (g, di)
                b = dec.get(key)
                if b is None:
                    continue          # slot opened before the log started
                need = ("k", "imp", "bo", "so", "cons", "prod", "G", "li", "dP", "T", "Gv", "B", "Pr", "sT", "sGv", "sB", "sPr")
                if any(f not in w for f in need):
                    st["cut"] = st.get("cut", 0) + 1     # the game cuts very long log lines
                    continue
                st["weeks"] += 1
                base_li = w["li"] / w["ir"] / w["imp"] if w.get("ir") and w.get("imp") else None
                exp = {}
                dimp = w["imp"] - b["i0"]
                exp["T"] = w["li"] - b["l0"]
                if w["bo"] >= 1 and w["so"] >= 1:
                    on = offset(w["bo"], w["so"])
                    if di == 1:       # exports: the change moved buy orders
                        bcf = w["bo"] - dimp
                        oc = -PRICE_RANGE if bcf < 1 else offset(bcf, w["so"])
                    else:             # imports: the change moved sell orders
                        scf = w["so"] - dimp
                        oc = PRICE_RANGE if scf < 1 else offset(w["bo"], scf)
                    # base price: from li when possible, else from dP / (on - oc)
                    base = base_li if base_li else (w["dP"] / (on - oc) if on != oc else None)
                    dP = None if base is None else base * (on - oc)
                    if dP is not None:
                        exp["dP"] = dP
                    # the three money lines are checked against the game's own (fixed-point) dP, which the line logs to 5 decimals
                    exp["Gv"] = -w["dP"] * w["G"]
                    exp["B"] = -w["dP"] * max(w["cons"] - w["G"], 0.0)
                    exp["Pr"] = w["dP"] * w["prod"]
                else:
                    exp.update(Gv=0.0, B=0.0, Pr=0.0)
                s = sums[key]
                for f in ("T", "Gv", "B", "Pr"):
                    s[f] += w[f]          # running sums are checked against the game's own weekly values
                bad = []
                for f, tol in (("T", 0.02), ("dP", 0.002), ("Gv", 0.1), ("B", 0.1), ("Pr", 0.1)):
                    # inputs logged with 0 decimals by build I 0.1.0 (2 from 0.1.1): allow half a unit of rounding per factor
                    rt = 0.5 * abs(w["dP"]) + 0.01 if f in ("Gv", "B", "Pr") else 0.0
                    if f in exp and not close(exp[f], w[f], max(tol, 1e-4 * abs(exp[f])) + rt):
                        bad.append("%s game %.4f vs %.4f" % (f, w[f], exp[f]))
                for f in ("T", "Gv", "B", "Pr"):
                    if not close(s[f], w["s" + f], max(0.05 * w["k"], 1e-4 * abs(s[f]))):
                        bad.append("sum %s game %.2f vs %.2f" % (f, w["s" + f], s[f]))
                if bad:
                    st["bad"] += 1
                    msgs.append("%s %s %s week %d: %s" % (date, g, "exports" if di else "imports", int(w["k"]), "; ".join(bad)))
                r = rows.get((date, g))
                if r:
                    st["rows"] += 1
                    vk = "exp" if di else "imp"
                    rb = [f for f in ("bo", "so", "cons", "prod") if f in r and abs(r[f] - w[f]) > 1]
                    if vk in r and abs(r[vk] - w["imp"]) > 1:
                        rb.append(vk)
                    if "G" in r and r["G"] >= 0 and abs(r["G"] - w["G"]) > max(0.5, 0.01 * r["G"]):
                        rb.append("G")
                    if rb:
                        st["rowbad"] += 1
                        msgs.append("%s %s: differs from Trade Lab ROW in %s" % (date, g, ", ".join(rb)))
            elif tag == "HIST":
                st["hist"] += 1
    return st, msgs


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "debug.log")]
    st, msgs = check(paths)
    for m in msgs[:60]:
        print(m)
    print("decisions %d, weeks checked %d, mismatches %d; weeks with a Trade Lab ROW %d, input differences %d; history rows %d; cut lines skipped %d" % (
        st["decs"], st["weeks"], st["bad"], st["rows"], st["rowbad"], st["hist"], st.get("cut", 0)))
    return 1 if st["bad"] else 0


def selftest():
    b = dict(i0=100.0, l0=-1000.0)
    base = 40.0
    on, oc = offset(1000, 1100), offset(1000, 1000)
    dP = base * (on - oc)
    w = "tli W March 3, 1836 iron slot=1 k=1 imp=200 bo=1000 so=1100 cons=1000 prod=900 G=100 ir=-0.25 li=-2000 pd=0 att=1 dP=%.5f T=-1000 Gv=%.2f B=%.2f Pr=%.2f sT=-1000 sGv=%.2f sB=%.2f sPr=%.2f ca=0 lim=0 tag=0" % (
        dP, -dP * 100, -dP * 900, dP * 900, -dP * 100, -dP * 900, dP * 900)
    # export: tariff raised, exports 300 -> 200, buy orders 1100 -> 1000 (now bo = so)
    eon, eoc = offset(1000, 1000), offset(1100, 1000)
    edP = base * (eon - eoc)
    we = "tli W March 3, 1836 iron d=1 slot=2 k=1 v=200 bo=1000 so=1000 cons=1000 prod=900 G=100 r=0.25 li=2000 pd=0 att=1 dP=%.5f T=2000 Gv=%.2f B=%.2f Pr=%.2f sT=2000 sGv=%.2f sB=%.2f sPr=%.2f ca=0 lim=0 tag=0" % (
        edP, -edP * 100, -edP * 900, edP * 900, -edP * 100, -edP * 900, edP * 900)
    L = ["[x]: tli DEC March 3, 1836 iron imp 3 -> 4 slot=1 rn=4 i0=100 l0=-1000 p0=0 law=0", "[x]: " + w,
         "[x]: tli DEC March 3, 1836 iron exp 3 -> 2 slot=2 rn=4 i0=300 l0=0 p0=0 law=0", "[x]: " + we]
    import tempfile
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    st, msgs = check([fh.name])
    os.unlink(fh.name)
    ok = st["weeks"] == 2 and st["bad"] == 0 and abs(dP + 3.0) < 1e-9 and abs(edP + 3.0) < 1e-9
    print("SELFTEST", "PASSED" if ok else "FAILED", msgs)
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
