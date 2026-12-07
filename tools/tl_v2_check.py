#!/usr/bin/env python3
"""Offline checker of the `tl SELFCHK` lines of the Trade Lab v2 cards (Stage B part 2).

The main build logs, for every watched good x direction and every scan, the inputs of the in-game evaluation and its result:
  tl SELFCHK <date> <good> <i|e> L=.. P0=.. mp=.. B=.. S=.. V0=.. tq=.. e0ok=.. e0=.. sh=.. G=.. Gc=.. Q=.. k=.. pm=.. tr=.. mat=.. xoff=.. muted=.. chg=..
             vl=<7 bits> rt0=.. .. rt6=.. | R=.. optA=.. optB=.. bl=.. brow=.. bvr=.. bImm=.. bTc=.. bTmin=.. bDn=.. bSett=.. bW=.. bbuy=.. bprod=.. btre=.. byc=.. al=.. ol=.. skey=..
S3 3.14.1: the inputs add fsok=.. fstr=.. (strongest other watched trade at the hub, replacement risk; none = rule off), the results brepl=..
S3 3.14.2: the results add bwlo=.. (the card's Net at the low end of the range, only on a row 6 card with the replacement rule; -999 = absent).
S3 3.15.0: the inputs add flr=.. (the floor); the results drop optA / optB and add tof=.. (1 = trade-off card, R 55), bWl blt blc (shown option's bad-case
Net and its treasury / country labels) and aSett aW alt alc (option A of a trade-off). Card codes 51 (clean winner), 53 (shortage), 55 (trade-off).
This tool rebuilds the inputs, runs the oracle tl_v2.evaluate_good and compares the card code R, the level and the money numbers
(tolerance: the game's fixed-point arithmetic keeps 5 decimals; numbers must agree within 1 % + 0.5 or a few thousandths of B x P0).
Usage: python tl_v2_check.py <debug.log or a file of SELFCHK lines> [more files]      (exit 1 when a line disagrees)
Also prints the `tl SELFCHK ... SUM` lines it sees (counts of cards and reasons per scan).
"""
import re
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_v2 as V2

LINE = re.compile(r"tl SELFCHK (?P<date>.*?) (?P<good>[a-z_]+) (?P<dir>[ie]) (?P<ins>L=.*?) \| (?P<res>R=.*)$")
KV = re.compile(r"(\w+)=(\S+)")


def parse(line):
    m = LINE.search(line)
    if not m:
        return None
    ins = {k: v for k, v in KV.findall(m.group("ins"))}
    res = {k: v for k, v in KV.findall(m.group("res"))}
    return m.group("date"), m.group("good"), m.group("dir"), ins, res


def to_input(d, ins):
    f = lambda k: float(ins[k])
    pm = f("pm")
    return dict(dir=d, P0=f("P0"), mp=f("mp"), B=f("B"), S=f("S"), V0=f("V0"), tq=f("tq"), L=int(f("L")),
                rates=[f("rt%d" % i) for i in range(7)], valid=[ins["vl"][i] == "1" for i in range(7)],
                e0=(f("e0") if int(f("e0ok")) == 1 else None), sh=f("sh"), G=f("G"), Gc=f("Gc"), Q=f("Q"), k=f("k"),
                pm=(None if pm < 0 else pm), tr=f("tr"), mat=f("mat"), muted=int(f("muted")) == 1, xoff=int(f("xoff")) == 1,
                chg=int(f("chg")) == 1, bud=(f("bud") if "bud" in ins else None), nohub=("nohub" in ins and int(f("nohub")) == 1),   # S3 3.12.0: experiment budget (C01 gate)
                flr=(f("flr") if "flr" in ins else None),   # S3 3.15.0 floor (lines of older builds: the oracle uses mat)
                # S3 3.5.0 forecast v3 inputs; lines of older builds have none -> the oracle uses the v2 heading volume (fc None)
                fc=(dict(I=f("fI"), E=f("fE"), pin=f("fpin"), hok=int(f("fhok")), cap=f("fcap"), capu=f("fcapu"),
                         weak=(f("fwk") if int(f("fwok")) == 1 else None), osh=(f("fosh") if "fosh" in ins else 0.0),
                         # S3 3.14.1 replacement risk: strongest other trade at the hub; lines of older builds have none -> None (rule off)
                         strong=(f("fstr") if "fstr" in ins and int(f("fsok")) == 1 else None)) if "fI" in ins else None))


def close(a, b, scale=1.0):
    """S3 3.12.0 (review C03): the in-game price changes are written out per sloped part and kept x 100, so the noise term is 10x smaller
    (0.0003 x B x 0.75 P0, was 0.003), and a sign difference beyond a few units is always a mismatch."""
    if a * b < 0 and min(abs(a), abs(b)) > 0.5 + 0.002 * max(abs(a), abs(b)):
        return False
    return abs(a - b) <= 0.5 + 0.01 * max(abs(a), abs(b)) + 0.0003 * scale


BORDER = [0]


def _label_border(m, fl):
    """S3 3.15.0: a label may flip when a number sits within the fixed-point noise of the floor (or of 0 for the bad case)"""
    eps = 0.5 + 0.01 * fl
    return (min(abs(abs(m["Sett"]) - fl), abs(abs(m["W"]) - fl)) <= eps) or abs(m["Wl"] - V2.WL_ZERO) <= 0.5 + 0.01 * abs(m["Wl"])


def check_line(parsed):
    """S3 3.14.2: a mismatch that disappears when S moves by up to 2e-4 (relative) is a whole-lot tie inside the game's 5-decimal rounding
    (e.g. explosives exports 1875: S/6 = exactly 45 lots of 4, game 44, oracle 45): counted as border, not as a mismatch
    (the same border rule as tl_v2_ir.compare)."""
    bad = _check_once(parsed)
    if not bad:
        return bad
    date, good, d, ins, res = parsed
    if "S" in ins:
        for ds in (-3e-5, 3e-5, -1e-4, 1e-4, -2e-4, 2e-4):   # S3 3.14.7: up to 2e-4 (Qing iron exports Dec 18 1841: 75.005 units, game 14 lots, oracle 15)
            n = dict(ins, S=repr(float(ins["S"]) * (1 + ds)))
            if not _check_once((date, good, d, n, res)):
                BORDER[0] += 1
                return []
    return bad


def _check_once(parsed):
    date, good, d, ins, res = parsed
    inp = to_input(d, ins)
    r = V2.evaluate_good(inp)
    bad = []
    R = int(float(res["R"]))
    if R != r["R"]:
        # the game may have found the same card at a neighbouring trade step: report as a number problem only when the reason differs
        bad.append("R game=%d oracle=%d" % (R, r["R"]))
    if "snone" in res and int(float(res["snone"])) != r.get("short_none", 0):   # S3 3.12.0 shortage hint
        bad.append("shortage reason game=%s oracle=%d" % (res["snone"], r.get("short_none", 0)))
    b = r["best"]
    if "bsh" in res and b is not None and int(float(res["bsh"])) != b.get("short", 0):
        bad.append("shortage card game=%s oracle=%d" % (res["bsh"], b.get("short", 0)))
    if b is not None and R in (51, 52, 53, 54, 55) and R == r["R"] and "bl" in res:   # S3 3.14.2: a cut log line (no bl) is not checked
        scale = inp["B"] * inp["P0"] * 0.75
        if int(float(res["bl"])) != b["level"]:
            bad.append("level game=%s oracle=%d" % (res["bl"], b["level"]))
        for key, fld in (("bImm", "Imm"), ("bTc", "Tc"), ("bTmin", "Tmin"), ("bDn", "Dn"), ("bSett", "Sett"), ("bW", "W"), ("bbuy", "buyers"),
                         ("bprod", "producers"), ("btre", "treasury")):
            if key in res and not close(float(res[key]), b[fld], scale):
                bad.append("%s game=%s oracle=%.3f" % (key, res[key], b[fld]))
        if "bwlo" in res:     # S3 3.14.2: Net at the low end of the card (row 6 with the replacement rule); -999 = absent and must match an oracle None
            gw, ow = float(res["bwlo"]), b.get("Wlo")
            if abs(gw + 999.0) < 1e-6:
                if ow is not None:
                    bad.append("bwlo game=absent oracle=%.3f" % ow)
            elif ow is None:
                bad.append("bwlo game=%s oracle=absent" % res["bwlo"])
            elif not close(gw, ow, scale):
                bad.append("bwlo game=%s oracle=%.3f" % (res["bwlo"], ow))
        if "tof" in res:   # S3 3.15.0: trade-off flag, labels, bad-case Net and option A
            fl = r["flr"]
            if int(float(res["tof"])) != (1 if r["R"] == 55 else 0):
                bad.append("tof game=%s oracle R=%d" % (res["tof"], r["R"]))
            if "bWl" in res and not close(float(res["bWl"]), b["Wl"], scale):
                bad.append("bWl game=%s oracle=%.3f" % (res["bWl"], b["Wl"]))
            lt, lc = V2.labels(b["Sett"], b["W"], b["Wl"], fl)
            if "blt" in res and (int(float(res["blt"])), int(float(res["blc"]))) != (lt, lc) and not _label_border(b, fl):
                bad.append("labels game=%s/%s oracle=%d/%d" % (res["blt"], res["blc"], lt, lc))
            a = r.get("opt_t")
            if r["R"] == 55 and a is not None:
                if int(float(res.get("al", -1))) != a["level"]:
                    bad.append("A level game=%s oracle=%d" % (res.get("al"), a["level"]))
                for key, fld in (("aSett", "Sett"), ("aW", "W")):
                    if key in res and not close(float(res[key]), a[fld], scale):
                        bad.append("%s game=%s oracle=%.3f" % (key, res[key], a[fld]))
                at, ac = V2.labels(a["Sett"], a["W"], a["Wl"], fl)
                if "alt" in res and (int(float(res["alt"])), int(float(res["alc"]))) != (at, ac) and not _label_border(a, fl):
                    bad.append("A labels game=%s/%s oracle=%d/%d" % (res["alt"], res["alc"], at, ac))
    return bad


def main(paths):
    n = nbad = 0
    for p in paths:
        with open(p, "r", errors="replace") as fh:
            for line in fh:
                if "tl SELFCHK" in line and " SUM " in line:
                    print(line.strip())
                    continue
                parsed = parse(line)
                if not parsed:
                    if "tl SELFCHK" in line and " BAD " in line:
                        nbad += 1
                        print("BAD  " + line.strip())
                    continue
                n += 1
                bad = check_line(parsed)
                if bad:
                    nbad += 1
                    print("MISMATCH %s %s %s: %s" % (parsed[0], parsed[1], parsed[2], "; ".join(bad)))
    print("TL_V2_CHECK lines %d, mismatches %d, border (whole-lot tie) %d" % (n, nbad, BORDER[0]))
    return 1 if nbad else 0


def selftest():
    """round trip on a synthetic line: build the line from the oracle, parse it, check it"""
    inp = dict(dir="i", P0=40.0, mp=40.0 * (1 + 0.75 * V2.g(14364.0, 9337.0)), B=14364.0, S=9337.0, V0=5300.0, tq=5.0, L=3, rates=[0.5, 0.25, 0.1, 0.0, -0.1, -0.25, -0.5],
               valid=[True] * 7, e0=7.77, sh=0.0, G=120.0, Gc=0.0, Q=900.0, k=1.0, pm=None, tr=0.0, mat=1.0)
    r = V2.evaluate_good(inp)
    b = r["best"]
    ins = "L=3 P0=40 mp=%.5f B=14364 S=9337 V0=5300 tq=5 e0ok=1 e0=7.77 sh=0 G=120 Gc=0 Q=900 k=1 pm=-1 tr=0 mat=1 xoff=0 muted=0 chg=0 vl=1111111 " + ""
    ins = ins % inp["mp"] + " ".join("rt%d=%s" % (i, x) for i, x in enumerate(inp["rates"]))
    res = "R=%d tof=%d bl=%d" % (r["R"], 1 if r["R"] == 55 else 0, b["level"] if b else 0)
    if b:
        res += " " + " ".join("%s=%.5f" % (k, b[f]) for k, f in (("bImm", "Imm"), ("bTc", "Tc"), ("bTmin", "Tmin"), ("bDn", "Dn"), ("bSett", "Sett"), ("bW", "W"),
                                                              ("bbuy", "buyers"), ("bprod", "producers"), ("btre", "treasury")))
        lt, lc = V2.labels(b["Sett"], b["W"], b["Wl"], r["flr"])
        res += " bWl=%.5f blt=%d blc=%d" % (b["Wl"], lt, lc)
        a = r.get("opt_t")
        if r["R"] == 55 and a is not None:   # option A of a trade-off
            at, ac = V2.labels(a["Sett"], a["W"], a["Wl"], r["flr"])
            res += " al=%d aSett=%.5f aW=%.5f alt=%d alc=%d" % (a["level"], a["Sett"], a["W"], at, ac)
    line ="tl SELFCHK 1836.1.1 opium i %s | %s" % (ins, res)
    parsed = parse(line)
    assert parsed and not check_line(parsed), check_line(parsed)
    if b:   # S3 3.14.2: bwlo -999 = absent matches the oracle's None; a number where the oracle has none (and the reverse) is a mismatch
        assert r["R"] in (51, 53, 55), r["R"]
        assert check_line(parse(line.replace("blc=%d" % lc, "blc=%d" % (lc % 4 + 1)))), "a wrong country label must be reported"
        assert b.get("Wlo") is None
        assert not check_line(parse(line + " bwlo=-999.000")), "absent Wlo must match"
        assert check_line(parse(line + " bwlo=-3752.116")), "a Wlo the oracle does not have must be reported"
    bad = line.replace("R=%d" % r["R"], "R=11")
    assert check_line(parse(bad)), "a wrong R must be reported"
    print("TL_V2_CHECK selftest OK (card code %d)" % r["R"])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        selftest()
        sys.exit(0)
    sys.exit(main(sys.argv[1:]))
