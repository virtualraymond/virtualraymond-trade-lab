#!/usr/bin/env python3
"""S3 3.12.0: acceptance cases of the external code review of b0b017d (S3 3.6.2), critical findings C01-C06 (+ the high finding H04).

The review's fixture script asserted the BAD behaviour; here every case asserts the intended result, on the reference model
(tl_v2.evaluate_good) AND the in-game fixed-point script (tl_v2_ir.run_sim), plus the forecast pack decoding of the generated script (C02).
Run from the repo root:  python tools/tl_review_cases.py      (exit 1 when a case fails)
"""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_v2 as v
import tl_v2_ir as ir

ROOT = Path(__file__).resolve().parent.parent
rates = [.5, .25, .125, 0, -.125, -.25, -.5]
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


def sample(B=1000, S=700, V=0, G=700, L=3, e0=0, allowed=(4, 5, 6), worlds=(1000, 1000), hub=(100, 0), shortage=0, pm=None):
    price = 40 * (1 + .75 * v.g(B, S))
    return dict(dir="i", P0=40, B=B, S=S, V0=V, G=G, Gc=0, Q=S - V, tq=5, L=L, rates=rates, valid=[i in allowed for i in range(7)],
                e0=e0, sh=shortage, k=1, pm=pm, tr=0, mat=1, mp=price,
                fc=dict(I=worlds[0], E=worlds[1], pin=price - rates[L] * 40 - e0, hok=1, cap=hub[0], capu=hub[1], hx=1, myid=1, weak=None, trades=[]))


def sim_card(a):
    s = ir.run_sim(a)
    r = ir.sim_result(s)
    return s, r


# C01: one selected record; an experiment with Net < 0 is not eligible, so level 5 (+357 a week) is the card at every stage
a = sample()
r = v.evaluate_good(a)
s, rs = sim_card(a)
# S3 3.15.0 (owner Dec 7 2026, two labels): options are ranked by Net W. Level 5 (+387 a week) is the best W and is shown; level 6 (Net < 0,
# more treasury) is an option that loses on W (with the test floor = materiality 1 it is the treasury side of a trade-off card).
check("C01 reference (3.15.0): level 5 shown, Net > 0, level 6 Net < 0 loses", r['R'] in (51, 55) and r['best']['level'] == 5 and r['best']['W'] > 0
      and r['cands'][6]['W'] < 0, (r['R'], r['best'] and r['best']['level']))
check("C01 script: same card (R, level 5, labels)", rs['R'] == r['R'] and int(rs['b']['l']) == 5 and (rs['blt'], rs['blc']) == (r['best']['lt'], r['best']['lc']),
      (rs['R'], rs.get('b', {}).get('l')))
check("C01 script: forecast pack level / rank = 5 / 5 (what Apply, auto and the tracker read)", int(s.getf("v2_b_l")) == 5 and int(s.getf("v2_bvr")) == 5)
r0 = v.evaluate_good(dict(a, bud=0.0))
s0, rs0 = sim_card(dict(a, bud=0.0))
check("C01 (3.15.0) the experiment budget no longer gates a card (the cost cap is automatic's)", r0['R'] == r['R'] == rs0['R'], (r0['R'], rs0['R']))

# C02: every good x direction x level x verdict x override round-trips through the forecast pack as the script decodes it
effects = (ROOT / "common/scripted_effects/tl_effects.txt").read_text(encoding="utf-8-sig")
goods = re.findall(r"^\s*# (\w+) import$", effects, re.M)
check("C02 goods list found", len(goods) >= 50, len(goods))
gen = (ROOT / "tools/generate.py").read_text(encoding="utf-8")
check("C02 generator packs the good index, not the id", 'w.l(sv("tl_v2_ip", gi))' in gen)
bad = 0
for gi, good in enumerate(goods):
    for dE in (0, 1):
        gid = 1 + 2 * gi + dE
        for lvl in range(7):
            for vr in (2, 3, 4, 5):
                for x in (0, 15, 16, 17):
                    for wk in (1, 900, 2100, 3000):
                        pack = gi + 100 * lvl + 1000 * vr + 10000 * x + 1000000 * wk
                        # tl_fx27 / promotion: week off first, then the digits (32-bit safe: the remainder is < 1e6)
                        wf = pack - (pack // 1000000) * 1000000
                        if (wf // 100 % 10, wf // 1000 % 10, wf // 10000 % 100, wf % 100) != (lvl, vr, x, gi):
                            bad += 1
check("C02 pack round trip (54 goods x 2 directions x 7 levels x 4 verdicts x 4 overrides x 4 weeks)", bad == 0, bad)
for good in ("luxury_clothes", "luxury_furniture", "fine_art"):
    if good in goods:
        gi = goods.index(good)
        pack = gi + 100 * 4 + 1000 * 4 + 7_000_000
        wf = pack % 1_000_000
        check("C02 %s level-4 experiment decodes as level 4" % good, wf // 100 % 10 == 4 and wf % 100 == gi)
check("C02 forecast lookup matches the card id", "var:tl_v2_i%d = var:tl_fc_id" in gen)

# C03: the script's money keeps the sign (price changes per sloped part, kept x 100)
a = sample(B=1_200_000, S=950_000, G=240_000, e0=8, allowed=(4,), worlds=(1_000_000, 1_000_000), hub=(100, 99), pm=.8)
py = v.evaluate_good(a)
s = ir.run_sim(a)
check("C03 same card code", py["R"] == int(s.getf("v2_R")), (py["R"], s.getf("v2_R")))
check("C03 treasury forecast within 1 %% + 0.5 (reference %.2f, script %.2f)" % (py["cands"][4]["Tc"], s.getf("v2_c_Tc")),
      abs(py["cands"][4]["Tc"] - s.getf("v2_c_Tc")) <= 0.5 + 0.01 * abs(py["cands"][4]["Tc"]))

# C04: no Saves card that loses money inside its own range; the reported downside covers the kink
a = sample(S=550, V=370, G=790, L=6, e0=1, allowed=(5,), worlds=(10_000, 5_000), hub=(200, 80), pm=.8)
m = v.evaluate_good(a)["cands"][5]
y = -50
inside = m["u1"] * (370 + y) - m["u0"] * 370 - 1.1 * 790 * v.dP(1000, 550, 40, y, "i")
check("C04 downside <= the loss at the kink (%.1f <= %.1f)" % (m["Dn"], inside), m["Dn"] <= inside + 1e-6)
check("C04 not Saves money now", m["vr"] != 5, m["vr"])
s = ir.run_sim(a)
check("C04 script downside covers the kink too (%.1f)" % s.getf("v2_c_Dn"), s.getf("v2_c_Dn") <= inside + 0.5 + 0.01 * abs(inside))

# C05: pass-through is the assumed range whatever the old measurement said
a = sample(S=600, V=5, G=80, e0=10, allowed=(4,), worlds=(5000, 5000), hub=(200, 80), pm=1)
t1 = v.evaluate_good(a)["cands"][4]["Tc"]
t2 = v.evaluate_good(dict(a, pm=.75))["cands"][4]["Tc"]
check("C05 same treasury forecast for any stored pass-through", t1 == t2, (t1, t2))
check("C05 script ignores it too", abs(ir.run_sim(a).getf("v2_c_Tc") - ir.run_sim(dict(a, pm=.75)).getf("v2_c_Tc")) < 1e-9)
check("C05 generator: no pass-through sample is written", "_pm_update(w)" not in gen.replace("def _pm_update(w)", ""))

# C06: a shortage card never promises more than the hub can carry
a = sample(S=460, G=500, e0=5, allowed=(4,), worlds=(15_000, 10_000), hub=(1, 1), shortage=.1, pm=.8)
m = v.evaluate_good(a)["cands"][4]
s, rs = sim_card(a)
check("C06 reference: no volume through a full hub with no swap", m["yc"] == 0 and m["vr"] == 0, (m["yc"], m["vr"]))
check("C06 script: no card", rs["R"] < 51, rs["R"])
for sev in (0.05, 0.5, 2.0, 4.0):
    m2 = v.evaluate_good(dict(a, sh=sev, fc=dict(a["fc"], cap=60, capu=0)))["cands"][4]
    check("C06 severity %.2f: volume within the free capacity (%s <= 60)" % (sev, m2["yc"]), m2["yc"] <= 60 and m2["yh"] <= 120)

# ---- S3 3.12.0 shortage hint (owner Dec 5 2026): the cheapest subvention step that brings imports, always shown; else the reason ----
def short_case(name, e0, sh, V=0, hub=(100, 0), allowed=(4, 5, 6), want_level=None, want_none=0, want_unsure=None, want_neg=None):
    a = sample(S=600, V=V, G=300, e0=e0, allowed=allowed, hub=hub, shortage=sh)
    r = v.evaluate_good(a)
    s, rs = sim_card(a)
    b = r['best']
    if want_level is not None:
        ok = b is not None and b['short'] == 1 and b['level'] == want_level and r['R'] == 53
        check("shortage %s: card at level %s (reference)" % (name, want_level), ok, (r['R'], b and b['level'], b and b.get('short')))
        check("shortage %s: script agrees" % name, rs['R'] == 53 and int(rs['b']['l']) == want_level and int(round(rs['b']['short'])) == 1, (rs['R'], rs.get('b', {}).get('l')))
        if want_unsure is not None:
            check("shortage %s: unsure marker %s" % (name, want_unsure), b['short_unsure'] == want_unsure and int(round(rs['b']['sun'])) == want_unsure)
        if want_neg is not None:
            check("shortage %s: Net below 0 (%.1f), still a card" % (name, b['W']), (b['W'] < 0) == want_neg)
    else:
        check("shortage %s: no card, reason %d (%s)" % (name, want_none, v.SHORT_WHY.get(want_none)), (b is None or not b['short']) and r['short_none'] == want_none, (r['R'], r['short_none']))
        check("shortage %s: script agrees" % name, rs['snone'] == want_none, rs['snone'])


short_case("low subsidies suffice", e0=3, sh=0.1, want_level=4, want_unsure=0)
short_case("only max works", e0=-8, sh=0.02, want_level=6)
short_case("only with the shortage term (unsure)", e0=-22, sh=0.1, want_level=6, want_unsure=1)
short_case("nothing works", e0=-30, sh=0.02, want_none=1)
short_case("negative Net, traded", e0=3, sh=0.1, V=200, want_level=4, want_neg=True)
short_case("full hub", e0=3, sh=0.1, hub=(100, 100), want_none=2)
short_case("law allows no subsidy", e0=3, sh=0.1, allowed=(), want_none=4)
r = v.evaluate_good(dict(sample(S=600, G=300, e0=3, shortage=0.1), fc=dict(sample()["fc"], hok=0)))
check("shortage no trade hub: reason 3", r['short_none'] == 3, r['short_none'])
# S3 3.12.2 Japan bug B3: no trade hub at all and no trader information: an import in shortage says "no trade hub"
a = dict(sample(S=600, G=300, e0=3, shortage=0.5), e0=None, nohub=True)
r = v.evaluate_good(a); s3, rs3 = sim_card(a)
check("no hub at all: R 32 with shortage reason 3 (reference and script)", r['R'] == 32 and r['short_none'] == 3 and rs3['R'] == 32 and rs3['snone'] == 3, (r['R'], r.get('short_none'), rs3['R'], rs3['snone']))
r = v.evaluate_good(dict(a, nohub=False))
check("hubs exist, no trader information: no shortage reason", r['R'] == 32 and r['short_none'] == 0)
# S3 3.12.2 Japan bug B2: reason 25 (a shortage) only with a shortage
check("reason 29 exists", 29 in v.REASON)
# S3 3.13.1 review H02 / E3 (miss audit, ammunition 1837-06-08: raw desirability ~120, opposite share 0.33, no import in 26 weeks)
a = sample(S=600, G=300, e0=20, allowed=(4, 5, 6), hub=(100, 0))
r0 = v.evaluate_good(a)
a3 = dict(a, fc=dict(a['fc'], osh=0.33))
r3 = v.evaluate_good(a3); s3, rs3 = sim_card(a3)
check("E3 without the opposite share: imports start (reference)", r0['best'] is not None and r0['best']['yc'] > 0, (r0['R'], r0['best'] and r0['best']['yc']))
check("E3 share 0.33: no import start forecast (reference)", r3['best'] is None or r3['best']['yc'] <= 0, (r3['R'], r3['best'] and r3['best']['yc']))
check("E3 share 0.33: script agrees", rs3['R'] == r3['R'], (rs3['R'], r3['R']))
gen2 = (ROOT / "tools/generate.py").read_text(encoding="utf-8")
check("auto skips shortage cards (flag 3)", "tl_au_f" in gen2 and "var:tl_au_f != 3" in gen2)

# ---- review H04: lots from the price curves lot by lot, not from the first lot's slope (growth and the shrink mirror) ----
from tl_eval_ir import PROCS


def fc_script(kind, e1, r1, P0, tq, B, S, V0, fc):
    """forecast v3 on the script: 'grow' -> lots (v2_fl), 'shrink' -> (all lost?, lots lost)"""
    sim = ir._fc_sim(P0, tq, B, S, V0, fc)
    sim.run(PROCS[ir.FX["fcpre"]]["body"])
    sim.setv("v2_e1", e1)
    sim.setv("v2_r1", r1)
    if kind == "grow":
        sim.run(PROCS[ir.FX["fccand"]]["body"])
        return int(round(sim.getf("v2_fl")))
    sim.run(PROCS[ir.FX["fcshr"]]["body"])
    return int(round(sim.getf("v2_sall"))), -sim.getf("v2_y") / tq


h4 = dict(I=480.0, E=1000.0, pin=10.0, hok=1, cap=100.0, capu=0.0, hx=1, myid=1, trades=[], osh=0.0)
h4o = dict(h4, weak=None)
lots_ref, why = v.forecast_v3(10.0, -.25, 40.0, 5.0, 1000.0, 2010.0, h4o)
check("H04 review example: 14 lots on the reference model (shipped before: 100)", lots_ref == 14, (lots_ref, why))
check("H04 review example: 14 lots on the script", fc_script("grow", 10.0, -.25, 40.0, 5.0, 1000.0, 2010.0, 0.0, h4) == 14)


def d_after(n):
    """the review's own numbers: the mod's A1 / A4 / A6 prices re-evaluated after n lots"""
    pn = 40 * (1 + .75 * v.g(1000.0, 2010.0 + 5 * n))
    pin_n = 10.0 * (1 + .75 * v.g(480.0 + 5 * n, 1000.0)) / (1 + .75 * v.g(480.0, 1000.0))
    return (10.0 + (pn - 10.0) - (pin_n - 10.0)) * 5 + 25.0


check("H04 review example: score 50.23 after 13 lots, 47.73 after 14 (the 14th lot is the last)", abs(d_after(13) - 50.23) < 0.01 and abs(d_after(14) - 47.73) < 0.01 and d_after(13) >= 50 > d_after(14),
      (d_after(13), d_after(14)))
a = sample(B=1000, S=2010, V=0, G=700, L=3, e0=0, allowed=(5,), worlds=(480, 1000), hub=(100, 0))
r = v.evaluate_good(a)
s = ir.run_sim(a)
check("H04 review example as a card candidate: 14 lots = 70 units (reference and script)", r["cands"][5]["yc"] == 70 and abs(s.getf("v2_c_yc") - 70) < 1e-4, (r["cands"][5]["yc"], s.getf("v2_c_yc")))
# a zero first slope with the curve bending later: the old rule gave the cap, the stepwise one a few lots; more such cases around every knee
for (Bx, Sx, Ix, Ex) in ((1000.0, 2010.0, 480.0, 1000.0), (1000.0, 600.0, 1000.0, 1000.0), (1000.0, 1000.0, 600.0, 1000.0), (1000.0, 499.0, 520.0, 1000.0), (1000.0, 1995.0, 495.0, 1000.0)):
    f = dict(h4, I=Ix, E=Ex)
    lo = v.forecast_v3(10.0, -.25, 40.0, 5.0, Bx, Sx, dict(f, weak=None))[0]
    check("H04 knee B %d S %d I %d E %d: reference %d = script" % (Bx, Sx, Ix, Ex, lo), fc_script("grow", 10.0, -.25, 40.0, 5.0, Bx, Sx, 0.0, f) == lo)
# shrink mirror: a flat first step (home price flat, world price flat for the first lot) must not be a complete stop
fs = dict(h4, capu=20.0)
lost, alll, why = v.shrink_v3(22.0 / 5.0, 0.0, 40.0, 5.0, 1000.0, 2010.0, 100.0, dict(fs, weak=None))
check("H04 shrink mirror (reference): 6 of 20 lots lost, not 'stops' (shipped before: all 20)", not alll and lost == 6, (lost, alll, why))
sa, sl = fc_script("shrink", 22.0 / 5.0, 0.0, 40.0, 5.0, 1000.0, 2010.0, 100.0, fs)
check("H04 shrink mirror (script): 6 lots lost, not 'stops'", sa == 0 and sl == 6, (sa, sl))
a = sample(B=1000, S=2010, V=100, G=700, L=3, e0=15.65, allowed=(1,), worlds=(480, 1000), hub=(100, 20))
r = v.evaluate_good(a)
s = ir.run_sim(a)
check("H04 shrink mirror as a card candidate: row 7 (shrinks), not row 4 (stops); -30 units on both", r["cands"][1]["row"] == 7 and int(round(s.getf("v2_c_row"))) == 7
      and r["cands"][1]["yc"] == -30 and abs(s.getf("v2_c_yc") + 30) < 1e-4, (r["cands"][1]["row"], int(round(s.getf("v2_c_row"))), r["cands"][1]["yc"], s.getf("v2_c_yc")))
# a flat price curve throughout is still a stop (tariff target) / a hold (subsidy target)
ff = dict(h4, I=10000.0, E=100.0, capu=20.0)
check("H04 flat throughout: tariff target stops, subsidy target holds (reference and script)",
      v.shrink_v3(1.0, 0.0, 40.0, 5.0, 10000.0, 400.0, 100.0, dict(ff, weak=None))[1] is True and fc_script("shrink", 1.0, 0.0, 40.0, 5.0, 10000.0, 400.0, 100.0, ff)[0] == 1
      and v.shrink_v3(1.0, -.125, 40.0, 5.0, 10000.0, 400.0, 100.0, dict(ff, weak=None))[:2] == (0, False) and fc_script("shrink", 1.0, -.125, 40.0, 5.0, 10000.0, 400.0, 100.0, ff) == (0, 0))
# the bisection stays within its bounds: the speed / free capacity cap still binds, and a 10,000-lot room needs no more than 14 steps
fcap = dict(h4, I=10000.0, E=100.0, cap=20.0)
check("H04 cap still binds on a flat curve (free capacity 20)", v.forecast_v3(10.0, -.25, 40.0, 5.0, 10000.0, 400.0, dict(fcap, weak=None))[0] == 20 == fc_script("grow", 10.0, -.25, 40.0, 5.0, 10000.0, 400.0, 0.0, fcap))
check("H04 bisection steps: 14 cover the room cap (2^14 > 10,000), 22 the shrink (2^22 > 2e6 lots)", 2 ** ir.FC_GROW_ITERS > v.FC_ROOM_MAX and 2 ** ir.FC_SHR_ITERS > v.SIZE_MAX)

# ---- S3 3.14.1: replacement risk of a cut at a FULL hub (00_ai.txt:1116 stickyness 2.0), the live small_arms case of 2 May 1861 ----
# The SELFCHK line of the live run (Go card "Saves money now", level 4 -> 3, V0 44, tq 4, e0 25.3, hub Tohoku full 55 / 55, weakest other D 0); the
# reality: imports fell 44 -> 24-32 in two weeks, hub capacity fell, the home price rose, about -840 a week against the card's +330.
import tl_v2_check as chk

SC_LINE = ("tl SELFCHK May 2, 1861 small_arms i L=4 P0=60.00000 mp=87.81495 B=120.22575 S=74.30000 V0=44.00000 tq=4.00000 e0ok=1 e0=25.30721 sh=0.00000 "
           "G=113.26600 Gc=0.00000 Q=30.30000 k=1.00000 pm=-1.00000 tr=0.00000 mat=30.22781 xoff=0 muted=0 chg=0 vl=0001011 rt0=0.50000 rt1=0.25000 "
           "rt2=0.12500 rt3=0.00000 rt4=-0.12500 rt5=-0.25000 rt6=-0.50000 bud=1511.39073 nohub=0 fI=742.00 fE=648.00 fpin=70.00774 fhok=1 fcap=55.00 "
           "fcapu=55.00 fwok=1 fwk=0.0000%s | R=51 optA=0 optB=0 bl=3 brow=6 bvr=5 bImm=330.000 bTc=4290.000 bTmin=4290.000 bDn=330.000 bSett=330.000 "
           "bW=330.000 bbuy=0.000 bprod=0.000 btre=330.000 byc=0.000 al=0 ol=0 skey=5400004290 bsh=0 sun=0 snone=0")


def repl_case(extra="", capu=None):
    line = SC_LINE % extra
    if capu is not None:
        line = line.replace("fcapu=55.00", "fcapu=%.2f" % capu)
    _, _, _, ins, _ = chk.parse(line)
    inp = chk.to_input("i", ins)
    o = v.evaluate_good(inp)
    # the script: the same inputs, the hub table built from a trade list (the candidate's own trade, the weakest rival D 0, the strongest rival)
    fc = dict(inp["fc"])
    st = fc.pop("strong")
    fc.pop("weak")
    tr = [(1, 1, 90.0), (3, 1, 0.0)] + ([(2, 1, st)] if st is not None else [])
    sin = dict(inp, fc=dict(fc, trades=tr, hx=1, myid=1))
    rs = ir.sim_result(ir.run_sim(sin))
    return inp, o, rs, ir.run_sim(sin)


i0, o0, rs0, s0 = repl_case("")
check("repl fixture (3.15.0): the old line (no fstr): the best Net is the subsidy step to level 5 (Net +1361), not the cut (+330)",
      i0["fc"]["strong"] is None and o0["R"] == 51 and o0["best"]["level"] == 5 and o0["cands"][3]["W"] < o0["best"]["W"] and o0["cands"][3]["repl"] == 0, (o0["R"], o0["best"]["level"]))
check("repl fixture: the old line, script agrees", rs0["R"] == 51 and int(rs0["b"]["l"]) == 5 and abs(rs0["b"]["W"] - o0["best"]["W"]) < 1, (rs0["R"], rs0["b"]["W"]))
for fstr, name in ((58.4, "the real rival (fabric D 58.4)"), (141.0, "just below 2 x D after (D after = 71.2)")):
    i1, o1, rs1, _ = repl_case(" fsok=1 fstr=%.4f" % fstr)
    check("repl fixture, %s: unchanged, the cut keeps Saves, no replacement" % name, i1["fc"]["strong"] == fstr and o1["R"] == 51 and o1["cands"][3]["vr"] == v.V_SAVES and o1["cands"][3]["repl"] == 0
          and rs1["R"] == 51 and int(rs1["b"]["l"]) == o1["best"]["level"], (o1["R"], rs1["R"]))
for fstr in (143.0, 300.0, 1500.0):
    i2, o2, rs2, s2 = repl_case(" fsok=1 fstr=%.4f" % fstr)
    c3 = o2["cands"][3]
    check("repl fixture, strong rival D %g: not Saves (vr %s), Dn %.0f < 0, central forecast and Tc unchanged (reference)" % (fstr, c3["vr"], c3["Dn"]),
          c3["vr"] != v.V_SAVES and c3["Dn"] < 0 and c3["repl"] == 1 and c3["yc"] == 0 and abs(c3["Tc"] - 4290.0) < 1e-6 and c3["yl"] == -44.0, (c3["vr"], c3["Dn"], c3["yl"]))
    b2 = o2["best"]
    l3 = v.labels(c3["Sett"], c3["W"], c3["Wl"], o2["flr"])
    check("repl fixture, strong rival D %g (3.15.0): the cut's bad case is negative (Probably good at best), the card is not the cut (R %d, level %s), script agrees" % (fstr, o2["R"], b2 and b2["level"]),
          c3["Wl"] < 0 and l3[1] != 1 and (b2 is None or b2["level"] != 3) and rs2["R"] == o2["R"], (o2["R"], rs2["R"]))
    sc3 = ir.run_sim(dict(i2, fc=dict({k: x for k, x in i2["fc"].items() if k not in ("strong", "weak")}, trades=[(1, 1, 90.0), (3, 1, 0.0), (2, 1, fstr)], hx=1, myid=1), valid=[False, False, False, True, False, False, False]))
    check("repl fixture, strong rival D %g: the script prices candidate 3 like the reference (yl -44, Dn %.0f, flag 1)" % (fstr, c3["Dn"]),
          abs(sc3.getf("v2_c_yl") + 44.0) < 1e-4 and abs(sc3.getf("v2_c_Dn") - c3["Dn"]) <= 1.0 + 0.01 * abs(c3["Dn"]) and int(sc3.getf("v2_c_repl")) == 1 and int(round(sc3.getf("v2_c_vr"))) != 5
          and abs(sc3.getf("v2_c_yc")) < 1e-4, (sc3.getf("v2_c_yl"), sc3.getf("v2_c_Dn"), c3["Dn"]))
i3, o3, rs3, s3 = repl_case(" fsok=1 fstr=400.0000", capu=40.0)
check("repl fixture: a free hub (55 / 40) with the same rival is unchanged: Saves, no replacement (reference and script)",
      o3["R"] == 51 and o3["cands"][3]["repl"] == 0 and rs3["R"] == 51 and int(rs3["b"]["repl"]) == 0, (o3["R"], rs3["R"]))
i4, o4, rs4, s4 = repl_case(" fsok=0 fstr=0.0000")
check("repl fixture: fsok=0 (no other trade known) = rule off", i4["fc"]["strong"] is None and o4["R"] == 51)

# ---- S3 3.14.2: Wlo, the card's Net at the low end (display only), the live glass case of 1 December 1872 (R 51, row 6, repl 1, yl -397.5, W +1987.5) ----
# Measured afterwards in game: treasury +1997, buyers -10059, producers +3285 a week (net -4777; imports fell to 195 of 397.5).
GL_LINE = ("tl SELFCHK December 1, 1872 glass i L=4 P0=40.00000 mp=64.69810 B=1517.18742 S=832.12400 V0=397.50000 tq=5.00000 e0ok=1 e0=11.78439 sh=0.00000 G=0.00000 "
           "Gc=1467.00000 Q=434.62400 k=1.00000 pm=-1.00000 tr=0.00000 mat=82.21972 xoff=0 muted=0 chg=0 vl=0001011 rt0=0.50000 rt1=0.25000 rt2=0.12500 rt3=0.00000 "
           "rt4=-0.12500 rt5=-0.25000 rt6=-0.50000 bud=4110.98635 nohub=0 fosh=0.00000 fI=517.50 fE=355.00 fpin=57.91371 fhok=1 fcap=83.00 fcapu=83.00 fwok=1 "
           "fwk=25.2288 fsok=1 fstr=%s | R=51 optA=0 optB=0 bl=3 brow=6 bvr=5 bImm=1987.500 bTc=25837.500 bTmin=25837.500 bDn=1987.500 bSett=1987.500 "
           "bW=1987.500 bbuy=0.000 bprod=0.000 btre=1987.500 byc=0.000 al=0 ol=0 skey=5400025837 bsh=0 sun=0 snone=0 brepl=1")


def glass_case(fstr, capu=None):
    line = GL_LINE % fstr
    if capu is not None:
        line = line.replace("fcapu=83.00", "fcapu=%.2f" % capu)
    _, _, _, ins, _ = chk.parse(line)
    inp = chk.to_input("i", ins)
    o = v.evaluate_good(inp)
    fc = dict(inp["fc"])
    st, wk = fc.pop("strong"), fc.pop("weak")
    tr = [(1, 1, 90.0), (3, 1, wk)] + ([(2, 1, st)] if st is not None else [])
    rs = ir.sim_result(ir.run_sim(dict(inp, fc=dict(fc, trades=tr, hx=1, myid=1))))
    return inp, o, rs


gi, go, grs = glass_case("143.6017")
gb = go["best"]
check("Wlo glass: R 51, level 3, row 6, repl 1, yl -397.5, W +1987.5 (the live line)", go["R"] == 51 and gb["level"] == 3 and gb["row"] == 6 and gb["repl"] == 1 and gb["yl"] == -397.5 and abs(gb["W"] - 1987.5) < 1e-6,
      (go["R"], gb["row"], gb["repl"], gb["yl"], gb["W"]))
check("Wlo glass: Wlo is present and strongly negative (several thousand a week), treasury part +1987.5, buyers lose more than producers gain",
      gb["Wlo"] is not None and gb["Wlo"] < -2000 and abs(gb["Wlo_treasury"] - 1987.5) < 1e-6 and gb["Wlo_buyers"] < -gb["Wlo_producers"] > -1e9 and gb["Wlo_producers"] > 0
      and abs(gb["Wlo"] - (gb["Wlo_buyers"] + gb["Wlo_producers"] + gb["Wlo_treasury"])) < 1e-9, (gb.get("Wlo"), gb.get("Wlo_buyers"), gb.get("Wlo_producers"), gb.get("Wlo_treasury")))
print("     glass Wlo %.1f = buyers %.1f + producers %.1f + treasury %.1f   (W %.1f)" % (gb["Wlo"], gb["Wlo_buyers"], gb["Wlo_producers"], gb["Wlo_treasury"], gb["W"]))
check("Wlo glass: the script agrees (flag, row, Wlo within the usual tolerance)",
      grs["R"] == 51 and int(grs["b"]["repl"]) == 1 and int(round(grs["b"]["row"])) == 6 and abs(grs["b"]["Wlo"] - gb["Wlo"]) <= 0.5 + 0.01 * abs(gb["Wlo"]) and abs(grs["b"]["W"] - gb["W"]) <= 1.0,
      (grs["b"].get("Wlo"), gb["Wlo"]))
check("Wlo glass: the tracker-side checker accepts the live line with the oracle's number and rejects a missing / wrong one",
      not chk.check_line(chk.parse(GL_LINE % "143.6017" + " bwlo=%.3f" % gb["Wlo"])) and bool(chk.check_line(chk.parse(GL_LINE % "143.6017" + " bwlo=-999.000")))
      and bool(chk.check_line(chk.parse(GL_LINE % "143.6017" + " bwlo=%.3f" % (gb["Wlo"] / 2)))))
gi2, go2, grs2 = glass_case("60.0000")      # D after = (e0 - 5) x tq = 33.9: needs 67.8, so the rule is off
gb2 = go2["best"]
check("Wlo glass, fstr below 2 x D after (rule off): repl 0, Wlo absent (oracle and script reports 0 flag), card and W unchanged",
      go2["R"] == 51 and gb2["repl"] == 0 and gb2["Wlo"] is None and gb2["level"] == gb["level"] and gb2["W"] == gb["W"] and gb2["vr"] == gb["vr"] and gb2["Tc"] == gb["Tc"] and gb2["Dn"] == gb["Dn"]
      and int(grs2["b"]["repl"]) == 0, (go2["R"], gb2["repl"], gb2["Wlo"]))
check("Wlo glass: card numbers with the rule on are the same as with it off (W, Tc, Dn, Sett, Imm, key, verdict, level)",
      all(gb[k] == gb2[k] for k in ("W", "Tc", "Dn", "Sett", "Imm", "vr", "level", "key", "yc", "yh")) and gb["yl"] == -397.5 and gb2["yl"] == 0, ([k for k in ("W", "Tc", "Dn", "Sett", "Imm", "vr", "level", "key", "yc", "yh") if gb[k] != gb2[k]]))
gi3, go3, grs3 = glass_case("400.0000", capu=40.0)     # free hub: the rule is off whatever the rival
check("Wlo glass, a free hub (83 / 40) with a strong rival: Wlo absent, no replacement", go3["R"] in (51, 55) and go3["best"]["repl"] == 0 and go3["best"]["Wlo"] is None and int(grs3["b"]["repl"]) == 0, (go3["R"], go3["best"]["Wlo"]))

# ---- S3 3.14.6: HARD RULE, an import in shortage never moves toward tariffs / less subsidy (Qing, June 1, 1838 iron: R 51, bl 0 = max tariff, sh 0.11, price at the cap) ----
IRON_JUN = ("tl SELFCHK June 1, 1838 iron i L=6 P0=40.00000 mp=70.00000 B=830.90938 S=369.80240 V0=10.00000 tq=5.00000 e0ok=1 e0=24.10937 sh=0.10990 G=512.46480 Gc=649.94100 Q=359.80240 k=1.00000 pm=-1.00000 tr=0.00000 mat=60.06167 xoff=0 muted=0 chg=0 vl=1111110 rt0=0.50000 rt1=0.25000 rt2=0.12500 rt3=0.00000 rt4=-0.05000 rt5=-0.10000 rt6=-0.20000 bud=15015.41848 nohub=0 fosh=0.00000 fI=505.00 fE=400.00 fpin=53.89063 fhok=1 fcap=288.00 fcapu=288.00 fwok=1 fwk=-42.3519 fsok=1 fstr=74.5888 | R=51 optA=0 optB=0 bl=0 brow=4 bvr=5 bImm=280.000 bTc=2140.000 bTmin=2140.000 bDn=80.000 bSett=80.000 bW=80.000 bbuy=0.000 bprod=0.000 btre=80.000 byc=-10.000 al=0 ol=0 skey=5400002140 bsh=0 sun=0 snone=4 brepl=0 bwlo=-999.000")
IRON_MAY = ("tl SELFCHK May 25, 1838 iron i L=6 P0=40.00000 mp=64.00270 B=667.96484 S=371.07240 V0=10.00000 tq=5.00000 e0ok=1 e0=18.10087 sh=0.00000 G=511.90305 Gc=649.19200 Q=361.07240 k=1.00000 pm=-1.00000 tr=0.00000 mat=59.93950 xoff=0 muted=0 chg=0 vl=1111110 rt0=0.50000 rt1=0.25000 rt2=0.12500 rt3=0.00000 rt4=-0.05000 rt5=-0.10000 rt6=-0.20000 bud=14984.87680 nohub=0 fosh=0.00000 fI=515.00 fE=405.00 fpin=53.90183 fhok=1 fcap=288.00 fcapu=288.00 fwok=1 fwk=73.8193 fsok=1 fstr=140.6941 | R=54 optA=0 optB=0 bl=0 brow=4 bvr=2 bImm=280.000 bTc=-2356.045 bTmin=-4042.065 bDn=-762.172 bSett=-532.488 bW=-378.993 bbuy=-999.019 bprod=540.025 btre=80.000 byc=-10.000 al=0 ol=0 skey=2399997643 bsh=0 sun=0 snone=0 brepl=0 bwlo=-999.000")


def both(line, dr="i", **kw):
    _, _, _, ins, _ = chk.parse(line)
    inp = dict(chk.to_input(dr, ins), **kw)
    fc = dict(inp["fc"])
    st, wk = fc.pop("strong"), fc.pop("weak")
    tr = [(1, 1, 90.0), (3, 1, wk)] + ([(2, 1, st)] if st is not None else [])
    rs = ir.sim_result(ir.run_sim(dict(inp, fc=dict(fc, trades=tr, hx=1, myid=1))))
    return inp, v.evaluate_good(inp), rs


def toward_tariff(inp, o, rs):
    r0_ = inp["rates"][inp["L"]]
    bo = o["best"] is not None and o["best"]["r1"] > r0_
    bs = rs["R"] >= 51 and inp["rates"][int(round(rs["b"]["l"]))] > r0_
    return bo, bs, any(m["r1"] > r0_ for m in o["cands"].values())


ji, jo, jrs = both(IRON_JUN)
check("shortage rule: June 1, 1838 iron (sh 0.11, L 6): no card toward tariff, no Go cut (oracle R %s, script R %s)" % (jo["R"], jrs["R"]),
      jo["best"] is None and jo["R"] == 25 and jrs["R"] == 25 and not jo["cands"] and toward_tariff(ji, jo, jrs) == (False, False, False), (jo["R"], jrs["R"]))
ji2, jo2, jrs2 = both(IRON_JUN, **{"L": 3})     # level 3 (rate 0): subsidy steps (4..6) stay candidates, tariff steps (0..2) do not
check("shortage rule: same good from level 3 (candidates on both sides): the card, if any, is toward subsidy; no candidate toward tariff",
      toward_tariff(ji2, jo2, jrs2) == (False, False, False) and set(jo2["cands"]) <= {4, 5, 6} and len(jo2["cands"]) > 0 and jo2["R"] == jrs2["R"], (jo2["R"], jrs2["R"], sorted(jo2["cands"])))
mi, mo, mrs = both(IRON_MAY)
check("shortage rule: May 25, 1838 iron (sh 0) (3.15.0): tariff candidates evaluated, the max-tariff trap (Bad, Net -379) is not the card, script agrees",
      len(mo["cands"]) >= 4 and (mo["best"] is None or mo["best"]["level"] != 0) and mo["cands"][0]["W"] < 0 and mrs["R"] == mo["R"]
      and (mo["best"] is None or int(round(mrs["b"]["l"])) == mo["best"]["level"]), (mo["R"], mrs["R"]))
ei, eo_, ers = both(IRON_JUN, "e", L=3)
check("shortage rule: an EXPORT with sh > 0 is untouched: candidates on both sides still evaluated, script agrees",
      ei["dir"] == "e" and ei["sh"] > 0 and set(eo_["cands"]) == {0, 1, 2, 4, 5} and eo_["R"] == ers["R"], (eo_["R"], ers["R"], sorted(eo_["cands"])))

print("TL_REVIEW_CASES %s (%d failed)" % ("PASSED" if not fails else "FAILED", len(fails)))
sys.exit(1 if fails else 0)
