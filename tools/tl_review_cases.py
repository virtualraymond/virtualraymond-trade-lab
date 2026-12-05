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
check("C01 reference: level 5, Worth an experiment, Net > 0", r['R'] == 52 and r['best']['level'] == 5 and r['best']['W'] > 0, (r['R'], r['best'] and r['best']['level']))
check("C01 reference: level 6 rejected for Net < 0 (reason 27)", r['cands'][6]['vr'] == 0 and r['cands'][6]['reason'] == 27)
check("C01 script: same card (R 52, level 5, verdict 4)", rs['R'] == 52 and int(rs['b']['l']) == 5 and int(rs['b']['vr']) == 4, (rs['R'], rs.get('b', {}).get('l')))
check("C01 script: the shown option is the selected record", rs['optA'] == 0 or (int(rs['a']['l']) == int(rs['b']['l']) and int(rs['a']['vr']) == int(rs['b']['vr'])))
check("C01 script: forecast pack level / verdict = 5 / 4 (what Apply, auto and the tracker read)",
      int(s.getf("v2_b_l")) == 5 and int(s.getf("v2_bvr")) == 4)
r0 = v.evaluate_good(dict(a, bud=0.0))
s0, rs0 = sim_card(dict(a, bud=0.0))
check("C01 budget 0: no experiment that costs money", (r0['best'] is None or r0['best']['cost'] <= 0) and r0['R'] == rs0['R'], (r0['R'], rs0['R']))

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

print("TL_REVIEW_CASES %s (%d failed)" % ("PASSED" if not fails else "FAILED", len(fails)))
sys.exit(1 if fails else 0)
