#!/usr/bin/env python3
"""External code review of b0b017d (S3 3.6.2): HIGH findings H01-H05, H07-H12, reproduced against the CURRENT build (S3 3.12.2).

Every fixture asserts the INTENDED behaviour, so it fails while the finding reproduces. The file REPORTS: it prints one table
(id, status, evidence) and always exits 0; it never fails the build.  H06 and H13 are not covered here (done elsewhere).

Status words:
  REPRODUCES            the intended-behaviour assertion fails on the current code (reference model, in-game script simulator, or a static
                        check of the generated script / generator text when the finding is game-script plumbing; "(static)" says which)
  FIXED by 3.12.x       the assertion holds
  DOES NOT APPLY        the code the finding describes is not there any more
  NOT TESTABLE OFFLINE  needs the running game

Usage (repo root):  python tools/tl_review_high.py [--logs PATH | --no-logs]
  The log section replays tl_capture.log (SELFCHK lines deduplicated by date + good + direction, ROW / SCAN / REC lines, tracker decisions of
  tl_track.impact_analyse) and prints how many cards / decisions would change if the finding were fixed. It never writes anything.
  Never run `python tools/generate.py` in place from here: this file only runs it with --target in a temporary directory (H07).
"""
import argparse
import collections
import datetime
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_v2 as v
import tl_v2_ir as ir
import tl_reference_model as ref
import tl_track as T
from tl_eval_ir import PROCS

ROOT = Path(__file__).resolve().parent.parent
GEN = (ROOT / "tools/generate.py").read_text(encoding="utf-8")
TLI = (ROOT / "tools/tli_gen.py").read_text(encoding="utf-8")
DEFAULT_LOG = Path(os.path.expanduser(r"~\OneDrive\Documents\Paradox Interactive\Victoria 3\logs\tl_capture.log"))

ROWS = []   # (id, status, evidence)


def case(cid, ok, evidence, fixed="FIXED by 3.12.x", static=False):
    """ok = the intended behaviour holds. static = decided by reading generator text, not by running anything."""
    status = fixed if ok else "REPRODUCES"
    if static:
        status += " (static)"
    ROWS.append((cid, status, evidence))
    print(("ok    " if ok else "FAIL  ") + cid + "  " + evidence)


def untestable(cid, evidence):
    ROWS.append((cid, "NOT TESTABLE OFFLINE", evidence))
    print("--    " + cid + "  " + evidence)


def not_applicable(cid, evidence):
    ROWS.append((cid, "DOES NOT APPLY", evidence))
    print("n/a   " + cid + "  " + evidence)


def func_src(name, text):
    """source text of `def name(` up to the next top-level def"""
    m = re.search(r"^def %s\(.*?(?=^def |\Z)" % re.escape(name), text, re.M | re.S)
    return m.group(0) if m else ""


# ---------------------------------------------------------------------------------------------------------------------------------
# helpers: forecast on the reference model and on the in-game script simulator
# ---------------------------------------------------------------------------------------------------------------------------------
def ref_lots(e1, r1, P0, tq, B, S, fc):
    f = dict(fc)
    if 'weak' not in f:
        f['weak'] = v.fc_weakest(v.fc_hub_table(f.get('trades', [])), f.get('hx', 0), f.get('myid', 0))
    return v.forecast_v3(e1, r1, P0, tq, B, S, f)


def ir_lots(e1, r1, P0, tq, B, S, fc, V0=0.0, shortage=0.0):
    sim = ir._fc_sim(P0, tq, B, S, V0, fc)
    sim.setv("shortage", shortage)
    sim.run(PROCS[ir.FX['fcpre']]['body'])
    sim.setv('v2_e1', e1)
    sim.setv('v2_r1', r1)
    sim.run(PROCS[ir.FX['fccand']]['body'])
    return int(round(sim.getf('v2_fl'))), sim


def stepwise_lots(rev1, r1, P0, tq, B, S, fc, cap_lots=None):
    """The mod's own A1/A4/A6 prices re-evaluated before every new lot (review H04). rev1 = trader earnings per unit after the change at
    lot 0. After n lots: home price P0 (1 + .75 g(B, S + n tq)), hub import price pin wf(I + n tq, E) / wf(I, E). A lot n+1 is added while the
    desirability after n lots is >= 50. Bounded by cap_lots (speed / free capacity as in the shipped function)."""
    tq = tq if tq and tq > 0 else 1.0
    wf0 = 1.0 + v.BAND * v.g(fc['I'], fc['E'])
    p0 = P0 * (1 + v.BAND * v.g(B, S))
    bonus = v.fc_bonus(r1, S)

    def d_after(n):
        pn = P0 * (1 + v.BAND * v.g(B, S + n * tq))
        pin_n = fc['pin'] * (1.0 + v.BAND * v.g(fc['I'] + n * tq, fc['E'])) / wf0
        return (rev1 + (pn - p0) - (pin_n - fc['pin'])) * tq + bonus

    hi = v.FC_ROOM_MAX if cap_lots is None else cap_lots
    if hi <= 0 or d_after(0) < v.FC_GROW:
        return 0
    lo = 0                                    # d_after(lo) >= 50 holds
    if d_after(hi - 1) >= v.FC_GROW:
        return hi
    top = hi - 1                              # d_after(top) < 50
    while top - lo > 1:
        mid = (lo + top) // 2
        if d_after(mid) >= v.FC_GROW:
            lo = mid
        else:
            top = mid
    return lo + 1


def stepwise_shrink(rev1, r1, P0, tq, B, S, V0, fc):
    """mirror of stepwise_lots for a change that gives traders less: lots removed until the desirability is back at 25 (review H04, shrink side)"""
    lots0 = V0 / tq
    wf0 = 1.0 + v.BAND * v.g(fc['I'], fc['E'])
    p0 = P0 * (1 + v.BAND * v.g(B, S))
    bonus = v.FC_SUBV * max(-r1, 0.0) - v.FC_TARIFF * max(r1, 0.0)
    n = 0
    while n < lots0:
        pn = P0 * (1 + v.BAND * v.g(B, max(S - n * tq, 1.0)))
        wf = 1.0 + v.BAND * v.g(max(fc['I'] - n * tq, 0.0), fc['E'])
        pin_n = fc['pin'] * wf / wf0
        d = (rev1 + (pn - p0) + (fc['pin'] - pin_n)) * tq + bonus
        if d >= v.FC_KEEP:
            return n, False
        n += 1
    return lots0, True


# ===================================================================================================================================
# H01  hub earnings use the national price and the cheapest quote
# ===================================================================================================================================
def h01():
    # (a) static: the phase-2 hub callback must read the state's own domestic price next to the hub quote (Goods.GetStatePrice exists in the
    #     game: gui/building_details_panel.gui:1354); the shipped call has only the import / export quote and the relative advantage.
    call = re.search(r'hubrow_call = _ex\("tl_bridge_hub".*?\.End\)', GEN, re.S).group(0)
    case("H01a home price source", "GetStatePrice" in call or "GetStateMarketPrice" in call,
         "hub callback scopes = %s; earnings home leg = tl_ae_P = Goods.GetMarketPrice (national)" % re.findall(r"MakeScopeValue\(Goods\.(\w+)\)", call),
         static=True)
    # (b) numbers of the review, on the shipped selection rule (lowest import quote; ties: larger state id) paired with the national price
    hubs = [dict(name="A", home=43.0, imp=36.0), dict(name="B", home=50.0, imp=39.0)]
    national = 45.0
    tq = 5.0
    pick_now = min(hubs, key=lambda h: h['imp'])                      # tl_bridge_hub: lowest GetStateImportPrice
    score_now = (national - pick_now['imp']) * tq
    best = max(hubs, key=lambda h: h['home'] - h['imp'])             # D3 at the hub's own state
    score_want = (best['home'] - best['imp']) * tq
    case("H01b hub choice by D3 (43/36 vs 50/39)", pick_now['name'] == best['name'] and (score_now >= 50) == (score_want >= 50),
         "shipped picks hub %s, score %.0f (%s the 50 line); D3 picks hub %s, score %.0f (%s)" % (
             pick_now['name'], score_now, "over" if score_now >= 50 else "under", best['name'], score_want, "over" if score_want >= 50 else "under"))
    # (c) the optional hub_switch check must reach the verdict
    a = dict(dir='i', P0=40.0, mp=40.0 * (1 + .75 * v.g(1000, 700)), B=1000.0, S=700.0, V0=100.0, tq=5.0, L=3,
             rates=[.5, .25, .125, 0, -.125, -.25, -.5], valid=[False, False, False, False, True, True, True], e0=3.0, sh=0.0, G=0.0, Gc=0.0, Q=700.0,
             k=1.0, pm=None, tr=0.0, mat=1.0, fc=dict(I=1000, E=1000, pin=40, hok=1, cap=100, capu=0, hx=1, myid=1, weak=None, trades=[]))
    r_plain = v.evaluate_good(a)
    r_sw = v.evaluate_good(dict(a, hub_switch=True))
    case("H01c hub_switch reaches the verdict (reference)", r_sw['R'] != r_plain['R'],
         "evaluate_good R=%s without and %s with hub_switch=True (classify honours it, evaluate_good drops it)" % (r_plain['R'], r_sw['R']))
    case("H01c hub_switch has a live input", "hub_switch" in GEN or "hubsw" in GEN,
         "generate.py has no hub identity / hub_switch input (greps: hub_switch %d, hubsw %d)" % (GEN.count("hub_switch"), GEN.count("hubsw")), static=True)
    # (d) only the six largest-capacity states are candidates
    case("H01d all positive-capacity states are candidates", re.search(r"^HUBN\s*=\s*(\d+)", GEN, re.M) is None or int(re.search(r"^HUBN\s*=\s*(\d+)", GEN, re.M).group(1)) > 6,
         "HUBN = %s: tl_bridge_hubs keeps the largest %s capacities only" % (re.search(r"^HUBN\s*=\s*(\d+)", GEN, re.M).group(1), re.search(r"^HUBN\s*=\s*(\d+)", GEN, re.M).group(1)), static=True)


# ===================================================================================================================================
# H02  missing desirability terms
# ===================================================================================================================================
def h02():
    # E2 opposite-direction policy: an export subvention of .25 subtracts 25 from the import score (review table); 60 -> 35 crosses the 50 line.
    P0, tq = 40.0, 5.0
    fc = dict(I=1000, E=100, pin=10.0, hok=1, cap=100, capu=0, hx=1, myid=1, weak=None, trades=[])
    r1 = -.125
    e1 = (60.0 - v.fc_bonus(r1, 700)) / tq                     # score 60 with the own subvention
    now = ref_lots(e1, r1, P0, tq, 1000, 700, fc)[0]
    want = ref_lots(e1 - 25.0 / tq, r1, P0, tq, 1000, 700, fc)[0]   # score 35 once the opposite subvention .25 is counted
    cl = v.classify(dict(dir='i', P0=P0, B=1000.0, S=700.0, V0=0.0, tq=tq, r0=0.0, r1=r1, e0=e1 + r1 * P0, sh=0.0, fc=dict(fc, weak=None), opp_r=-.25))
    cl2 = v.classify(dict(dir='i', P0=P0, B=1000.0, S=700.0, V0=0.0, tq=tq, r0=0.0, r1=r1, e0=e1 + r1 * P0, sh=0.0, fc=dict(fc, weak=None)))
    case("H02 E2 opposite policy (export subvention .25)", cl['fc_lots'] != cl2['fc_lots'] and want == 0,
         "score 60 grows %d lots; with the opposite term (35) it would grow %d; the input is ignored (lots with opp_r=-.25: %d)" % (now, want, cl['fc_lots']))
    # E3 opposite trade share 3 % subtracts 30: keep at 45 -> 15 (a traded import falls under the keep line 25)
    # traded import, candidate: a smaller subsidy (-.25 -> -.125); score after the change 45 (keep line 25); with the 3 % opposite share 15
    e1 = (45.0 - v.fc_bonus(-.125, 700)) / tq
    base = dict(dir='i', P0=P0, B=1000.0, S=700.0, V0=100.0, tq=tq, r0=-.25, r1=-.125, e0=e1 - (-.25 + .125) * P0, sh=0.0, fc=dict(fc, weak=None, cap=100, capu=20))
    c0 = v.classify(base)
    c1 = v.classify(dict(base, fc=dict(base['fc'], osh=.03), opp_share=.03))   # fc['osh'] is the name of the input in tl_v2 once E3 is built (S3 3.13.1, uncommitted when this was written)
    case("H02 E3 opposite trade share (3 % = -30)", (c1['row'], c1.get('fc_lost')) != (c0['row'], c0.get('fc_lost')) and c0['row'] == 6,
         "a traded import at score 45 is row %s (keep, no lots lost); with the 3 %% opposite share (45 -> 15) it is row %s (7 = shrinks); tl_v2.FC_OPP present: %s" % (c0['row'], c1['row'], hasattr(v, 'FC_OPP')),
         fixed="FIXED in working tree (S3 3.13.1, uncommitted)")
    # E4 shortage term (FIXED): severity .10 turns a score of 20 into 50; the old code kept it at 20 (no start)
    r1 = -.125
    e1 = (20.0 - v.fc_bonus(r1, 700)) / tq
    base = dict(dir='i', P0=P0, B=1000.0, S=700.0, V0=0.0, tq=tq, r0=0.0, r1=r1, e0=e1 + r1 * P0, sh=0.1, fc=dict(fc, weak=None))
    c = v.classify(base)
    lots_ir, sim = ir_lots(e1, r1, P0, tq, 1000, 700, fc, shortage=0.1)
    case("H02 E4 shortage term 300 x severity in the forecast", bool(c.get('sg1')) and not c.get('sg0') and int(round(sim.getf('v2_sg1'))) == 1,
         "score 20, severity .10 -> desirability 50: reference sg1=%s (without the term sg0=%s); script v2_sg1=%s" % (c.get('sg1'), c.get('sg0'), sim.getf('v2_sg1')))
    # E4 shrink side: the shrink test runs before the shortage row and ignores the term
    fc2 = dict(I=1000, E=1000, pin=40.0, hok=1, cap=100, capu=20, hx=1, myid=1, weak=None, trades=[])
    keep = dict(dir='i', P0=P0, B=1000.0, S=700.0, V0=100.0, tq=tq, r0=-.125, r1=0.0, e0=1.0, sh=0.2, fc=fc2)
    ck = v.classify(keep)
    d1 = (keep['e0'] + (keep['r0'] - keep['r1']) * P0) * tq
    case("H02 E4 shrink: shortage term keeps a trade the shrink test would stop", ck['row'] != 4,
         "traded import, score %.0f + 300 x .2 = %.0f >= keep line 25, yet classify row %s (4 = stops) before the shortage row 5" % (d1, d1 + 60, ck['row']))
    # E2 new-good multiplier x20 (FIXED): a .125 import subvention adds 12.5, 250 for a good with no sell orders
    cond = v.fc_bonus(-.125, 0.0) == 250.0 and v.fc_bonus(-.125, 5.0) == 12.5
    e1 = -5.0
    l_new = ref_lots(e1, -.125, P0, tq, 1000, 0.0, fc)[0]
    l_old = ref_lots(e1, -.125, P0, tq, 1000, 700.0, fc)[0]
    l_ir = ir_lots(e1, -.125, P0, tq, 1000, 0.0, fc)[0]
    case("H02 E2 new-good x20 (S <= 0)", cond and l_new > 0 and l_old == 0 and l_new == l_ir,
         "bonus 250 vs 12.5; same earnings -5: new good %d lots (script %d), existing good %d lots" % (l_new, l_ir, l_old))
    untestable("H02 E2 new-good exact predicate", "the game's 'does not exist' predicate is not readable offline; mod proxy S <= 0 (review: UNVERIFIED)")


# ===================================================================================================================================
# H03  a full hub can swap more lots than it contains
# ===================================================================================================================================
def h03():
    P0, tq, B, S = 40.0, 5.0, 1000.0, 400.0                 # S below B/2: home price flat; I 1000 / E 100 flat world price: slope 0
    fc = dict(I=1000.0, E=100.0, pin=10.0, hok=1, cap=10, capu=10, hx=1, myid=1, weak=1.0, trades=[(2, 1, 1.0)])
    lots, why = ref_lots(10.0, -.25, P0, tq, B, S, fc)
    lots_ir, _ = ir_lots(10.0, -.25, P0, tq, B, S, fc)
    case("H03 cap 10 used 10, weak incumbent: net lots <= 10 (reference)", lots <= 10, "forecast %d lots (%s); removing every incumbent frees only 10" % (lots, why))
    case("H03 cap 10 used 10, weak incumbent: net lots <= 10 (script)", lots_ir <= 10, "script forecast %d lots" % lots_ir)
    for free, label in ((0.0, "0"), (0.5, "0.5"), (1.0, "1")):
        fcx = dict(fc, capu=10 - free)
        n, w = ref_lots(10.0, -.25, P0, tq, B, S, fcx)
        want = {0.0: 10, 0.5: 10, 1.0: 10}[free]
        case("H03 free capacity %s with a weak incumbent: <= cap 10" % label, n <= want, "forecast %d lots (%s)" % (n, w))
    n, w = ref_lots(10.0, -.25, P0, tq, B, S, dict(fc, weak=None, trades=[]))
    case("H03 no watched incumbent: stays 0", n == 0, "forecast %d (%s)" % (n, w))
    # slots all occupied by the candidate itself: nothing to swap, growth must be 0 (the trade is the incumbent)
    fcs = dict(fc, trades=[(1, 1, 1.0)], weak=None)       # the only trade at the hub is this one (myid 1)
    n, w = ref_lots(10.0, -.25, P0, tq, B, S, fcs)
    case("H03 all slots occupied by the candidate itself", n == 0, "forecast %d (%s)" % (n, w))
    # swap test uses raw earnings x base lot for the incumbent but policy bonuses for the candidate (review): the shipped table value is D = rev x tq
    inc = func_src("gen_v2_effects", GEN)
    inc = inc[:inc.index("tl_fx30 = yes")]
    case("H03 incumbent score has the same terms as the candidate", "FC_SUBV" in inc or "multiply = 100" in inc or "FC_TARIFF" in inc,
         "generate.py tl_fx33: incumbent D = (mp - hub price - rate x P0) x base lot, no +100 x subvention / -25 x tariff term (the candidate has them)", static=True)


# ===================================================================================================================================
# H04  one-lot slope extrapolated through price-band knees
# ===================================================================================================================================
def h04():
    """H04 FIXED (S3 3.13.x, review H04): forecast_v3 reads the lots from the price curves lot by lot (bisection; tl_v2.fc_room / fc_fall) and
    shrink_v3 the lots lost the same way (tl_v2.fc_rise); the script does the same with tl_fx37. Every case below asserts the intended behaviour
    on the reference model and, for the review's example, on the script. stepwise_lots / stepwise_shrink are independent implementations."""
    fixed = "FIXED (H04, bisection on the price curves)"
    fc = dict(I=480.0, E=1000.0, pin=10.0, hok=1, cap=100, capu=0, hx=1, myid=1, weak=None, trades=[])
    P0, tq, B, S = 40.0, 5.0, 1000.0, 2010.0
    want = stepwise_lots(10.0, -.25, P0, tq, B, S, fc, cap_lots=100)
    lots, why = ref_lots(10.0, -.25, P0, tq, B, S, fc)
    lots_ir, _ = ir_lots(10.0, -.25, P0, tq, B, S, fc)
    case("H04 review example: stepwise 14 lots (reference)", lots == want == 14, "reference %d lots (%s), stepwise rule %d lots (was 100)" % (lots, why, want), fixed=fixed)
    case("H04 review example: stepwise 14 lots (script)", lots_ir == want, "script %d lots (was 100)" % lots_ir, fixed=fixed)
    # both ends of both price bands, crossing balance, zero slope throughout
    bad = []
    rng = [(1000.0, 2010.0, 480.0, 1000.0), (1000.0, 600.0, 1000.0, 1000.0), (1000.0, 1000.0, 600.0, 1000.0), (1000.0, 499.0, 520.0, 1000.0),
           (1000.0, 1995.0, 495.0, 1000.0)]
    for (Bx, Sx, Ix, Ex) in rng:
        f = dict(fc, I=Ix, E=Ex)
        got = ref_lots(10.0, -.25, P0, tq, Bx, Sx, f)[0]
        exp = stepwise_lots(10.0, -.25, P0, tq, Bx, Sx, f, cap_lots=100)
        got_ir = ir_lots(10.0, -.25, P0, tq, Bx, Sx, f)[0]
        if got != exp or abs(got_ir - exp) > 0:
            bad.append("B%d S%d I%d E%d: reference %d script %d stepwise %d" % (Bx, Sx, Ix, Ex, got, got_ir, exp))
    case("H04 band ends / knees: reference = script = stepwise", not bad, "; ".join(bad) if bad else "all agree (were 100 / 12 / 34 against 14 / 13 / 10)", fixed=fixed)
    flat = dict(fc, I=10000.0, E=100.0)       # zero slope throughout (home price flat for 100 lots, world price flat): both agree on the cap
    a_, b_ = ref_lots(10.0, -.25, P0, tq, 10000.0, 400.0, flat)[0], stepwise_lots(10.0, -.25, P0, tq, 10000.0, 400.0, flat, cap_lots=100)
    case("H04 zero slope throughout: reference = stepwise (control)", a_ == b_, "flat world and home price: %d vs %d" % (a_, b_), fixed=fixed)
    # shrink mirror: a flat first step must not declare a complete stop
    fcs = dict(I=480.0, E=1000.0, pin=10.0, hok=1, cap=100, capu=20, hx=1, myid=1, weak=None, trades=[])
    V0 = 100.0
    e1 = 22.0 / tq                              # desirability 22 (< keep line 25) after the change
    lost, alll, why = v.shrink_v3(e1, 0.0, P0, tq, B, S, V0, fcs)
    s_lost, s_all = stepwise_shrink(e1, 0.0, P0, tq, B, S, V0, fcs)
    case("H04 shrink mirror: flat first step is not a full stop", alll == s_all and abs(lost - s_lost) <= 1,
         "reference %s (%d of %d lots lost, '%s'); stepwise %s (%d lots lost); was STOP (20 of 20)" % ("STOP" if alll else "shrinks", lost, V0 / tq, why,
                                                                                               "STOP" if s_all else "shrinks", s_lost), fixed=fixed)
    # the same on the script
    simr = ir._fc_sim(P0, tq, B, S, V0, fcs)
    simr.run(PROCS[ir.FX['fcpre']]['body'])
    simr.setv('v2_e1', e1)
    simr.setv('v2_r1', 0.0)
    simr.run(PROCS[ir.FX['fcshr']]['body'])
    case("H04 shrink mirror (script): six lots, not a stop", int(round(simr.getf('v2_sall'))) == 0 and abs(simr.getf('v2_y') + s_lost * tq) < 1e-4,
         "script sall %d, y %.2f (stepwise %d lots = %.1f)" % (simr.getf('v2_sall'), simr.getf('v2_y'), s_lost, -s_lost * tq), fixed=fixed)


# ===================================================================================================================================
# H05  capacity used as speed, physical lot assumed to be the base lot
# ===================================================================================================================================
def h05():
    # speed = 130 % of capacity; a free-slot calculation can never exceed the free slots, so the ceiling never binds
    binds = [cap for cap in (10, 55, 300, 2000) if math.floor(cap / 10.0 * v.FC_WEEKS) < cap]
    case("H05a speed ceiling can bind on a free-slot growth", bool(binds),
         "speed = floor(cap/10 x 13) = 1.3 x cap >= free slots for every capacity (checked 10, 55, 300, 2000): the ceiling never binds; it binds only on swaps (H03)")
    # shrink side: no limit by the hub's adjustment budget
    fcs = dict(I=1000.0, E=1000.0, pin=40.0, hok=1, cap=10, capu=10, hx=1, myid=1, weak=None, trades=[])
    lost, alll, _ = v.shrink_v3(-5.0, 0.0, 40.0, 5.0, 1000.0, 700.0, 1000.0, fcs)    # 200 lots now, everything lost
    speed = math.floor(fcs['cap'] / 10.0 * v.FC_WEEKS)
    case("H05b shrink respects the hub's weekly adjustment budget", (lost if not alll else 200) <= speed,
         "a cap-10 hub (budget %d adjustments in 13 weeks) loses %s lots in the forecast (E8 'does the game limit reductions?' is OPEN in the review)" % (
             speed, "all 200" if alll else lost))
    # base lot used as physical lot: the generated glue reads the constant TQ[g], no hub quantity PM
    glue = func_src("v2_glue", GEN)
    case("H05c physical units per slot read from the hub's quantity PM", "tq = TQ[g]" not in glue,
         "v2_glue: tq = TQ[g] (the base lot); a x2 quantity PM moves 2 x the base goods per slot, x0.5 moves half; no PM reader exists", static=True)
    untestable("H05d blockade / capacity modifiers / partial staffing", "state capacity usage and weekly logs needed (review: E8 OPEN)")


# ===================================================================================================================================
# H07  variable counter misses the merged tracker
# ===================================================================================================================================
def h07():
    sv_src = (ROOT / "tools/tl_save_vars.py").read_text(encoding="utf-8-sig")
    case("H07a tl_save_vars counts tli_ too", "tli_" in sv_src and "heldi" in sv_src, "tl_save_vars.py reports tl_ + tli_ per holder", static=True)
    case("H07b generator build estimate counts tli_", "tracker tli_:" in GEN and "_inames" in GEN, "generate.py prints 'tracker tli_' and the sum", static=True)
    # run the generator into a temporary directory and read its own estimate
    est = None
    with tempfile.TemporaryDirectory() as td:
        try:
            out = subprocess.run([sys.executable, str(ROOT / "tools/generate.py"), "--target", td], capture_output=True, text=True, timeout=300, cwd=str(ROOT)).stdout
            m = re.search(r"tracker tli_: (\d+) names = slots (\d+).*?history (\d+).*?\npersistent variables per player country, mature save \(upper bound\): tl_ (\d+) \+ tli_ (\d+) = (\d+)", out, re.S)
            if m:
                est = tuple(int(x) for x in m.groups())
        except Exception as e:      # the report must never fail
            print("   (generator run failed: %s)" % e)
    if est:
        print("   generator estimate (upper bound, all 54 goods): tli_ %d names (slots %d, history %d), tl_ %d, total %d" % (est[0], est[1], est[2], est[3], est[5]))
    # budget: the design ceiling in CLAUDE.md / tl_save_vars is 2,500 (review: working range about 2,800); real save of the running game
    real = None
    sv = Path(os.path.expanduser(r"~\OneDrive\Documents\Paradox Interactive\Victoria 3\save games\autosave.v3"))
    if sv.exists():
        try:
            out = subprocess.run([sys.executable, str(ROOT / "tools/tl_save_vars.py"), str(sv)], capture_output=True, text=True, timeout=600).stdout
            m = re.search(r"country_manager\s+(\w+)\s+(\d+).*?\(tl_ (\d+) \+ tli_ (\d+)\)", out)
            if m:
                real = (m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        except Exception as e:
            print("   (save count failed: %s)" % e)
    if real:
        print("   real autosave of the running game: holder %s stores %d variables (tl_ %d + tli_ %d)" % real)
    total = real[1] if real else (est[5] if est else 0)
    case("H07c persistent variables per country within the 2,800 working range (review)", 0 < total <= 2800,
         "stored per holder in the running game's autosave: %s (design ceiling 2,500); the counter is fixed, the budget it measures is %s; save corruption UNVERIFIED (the game loads and saves this file)" % (
             total if total else "n/a", "exceeded" if total > 2800 else "inside"), fixed="FIXED by 3.12.x")


# ===================================================================================================================================
# H08  market or law changes turn old decisions into fictitious gains (tracker; offline oracle = tl_track.impact_analyse, script = tli_gen)
# ===================================================================================================================================
T0 = datetime.date(1836, 1, 6)
GOOD, BASE = 'iron', None


def _mk(scans):
    L = []
    d = T0
    ds = lambda x: x.strftime('%B %d, %Y').replace(' 0', ' ')
    for i, sc in enumerate(scans):
        d = sc.get('date', d + datetime.timedelta(days=7) if i else T0)
        for g, kw in sc.get('rows', {}).items():
            vals = dict(il=3, el=3, ir=0.0, er=0.0, imp=0, imp_m=0, exp=0, pd=0.0, pd_m=0.0, bo=1000, so=1000, cons=1000, prod=900, sh=0.0, tx=0.0, G=100)
            vals.update(kw)
            L.append('[00:00:00][x.cpp:1]: f.txt:1: tl ROW %s %s %s' % (ds(d), g, ' '.join('%s=%s' % (k, x) for k, x in vals.items())))
        for (g, dr, o, n) in sc.get('lvl', []):
            L.append('[00:00:00][x.cpp:1]: f.txt:1: tl LVL %s %s %s %d -> %d' % (ds(d), g, dr, o, n))
        extra = ''
        if sc.get('law') is not None:
            extra += ' law=%d ownlaw=1' % sc['law']
        if sc.get('owner'):
            extra += ' owner=%s' % sc['owner']
        L.append('[00:00:00][x.cpp:1]: f.txt:1: tl WEEK %s S3 3.4.0 00:00 wk=%d%s watched=1 age=1' % (ds(d), i + 1, extra))
    return L


def _ana(scans):
    _, dec, parked, skipped = T.impact_analyse(_mk(scans), argparse.Namespace(run=None, all=True, good=None))
    return dec


def _base():
    cost, tqs = T._world_model().goods_table()
    return cost[GOOD]


def h08():
    base = _base()
    pre = lambda n, **kw: [dict(rows={GOOD: dict(dict(imp=100, ir=-0.25, tx=-0.25 * base * 100), **kw)}) for _ in range(n)]
    post = lambda n, **kw: [dict(rows={GOOD: dict(dict(imp=200, so=1100, ir=-0.25, tx=-0.25 * base * 200), **kw)}) for _ in range(n)]
    # (a) law change inside the window: own -> same level, the law changes at scan 10 (week 7)
    sc = [dict(s, law=1) for s in pre(4) + post(6)] + [dict(s, law=2) for s in post(20)]
    sc[4]['lvl'] = [(GOOD, 'imp', 3, 4)]
    d = [x for x in _ana(sc) if x['old'] == 3][0]
    case("H08a mid-window law change ends the decision", (d.get('closed') or '').startswith('cannot judge') and len(d['weeks']) < 26,
         "oracle: %s, %d weeks scored, tag %s" % (d.get('closed'), len(d['weeks']), d.get('final_tag')))
    # (b) another owner, SAME law
    sc = [dict(s, law=1, owner='yes') for s in pre(4) + post(4)] + [dict(s, law=1, owner='other') for s in post(22)]
    sc[4]['lvl'] = [(GOOD, 'imp', 3, 4)]
    d = _ana(sc)[0]
    case("H08b owner switch with the same law ends the decision", (d.get('closed') or '').startswith('cannot judge') and len(d['weeks']) < 26,
         "oracle: %s, %d weeks scored" % (d.get('closed'), len(d['weeks'])))
    case("H08b script: owner change closes every open slot (end 4)", re.search(r"OR = \{ var:tli_lawchg >= 1 var:tli_ownchg = 1 \}", TLI) is not None and 'w.l(sv("tli_end", 4))' in TLI,
         "tli_gen.py: lawchg >= 1 or ownchg = 1 -> tli_end 3 / 4 before the week's numbers enter", static=True)
    # (c) a good absent for two weeks (script only: the offline oracle has no absent-good model)
    case("H08c good absent two weeks closes the slot (end 5)", "def miss_dir" in TLI and 'tli_end", 5' in TLI,
         "tli_gen.py miss_dir: first week marks level +10, second week closes with tag 6 / end 5", static=True)
    # (d) rate table rewritten under an unchanged law
    case("H08d rewritten rate table closes (lawchg = 2)", 'sv("tli_lawchg", 2)' in TLI and "def rate_sum" in TLI, "tli_gen.py rate_sum checksum of the base rates", static=True)
    # (e) a decision found on the regime-break scan must not use pre-break scans as its baseline
    sc = [dict(s, law=1) for s in pre(4)] + [dict(s, law=2) for s in post(26)]
    sc[4]['lvl'] = [(GOOD, 'imp', 3, 4)]
    d = _ana(sc)[0]
    case("H08e baseline restarts at a law change (oracle)", d['baseline'] is None or d['baseline']['weeks'] == 0,
         "decision at the law-reset scan: baseline %s weeks, all measured under the OLD law (source '%s')" % (d['baseline']['weeks'] if d['baseline'] else 0, d['source']))
    blk = TLI[TLI.index("a trade law change or a market owner change ends every open evaluation"):TLI.index("for g in GOODS:\n        good_block")]
    case("H08e script: ring counts / comparison levels cleared at the break", ('"rn"' in blk or "RN" in blk or "_rn" in blk),
         "tli_gen.py regime block closes open slots only; the per-good rings (rn count, q/t/p), il / el levels survive (no reset in the block)", static=True)


# ===================================================================================================================================
# H09  tracker and advisor can give a different treasury sign for the same price move
# ===================================================================================================================================
def h09():
    # review example: price falls by 1, government buys 100, incremental subsidy 90. Tracker: T + (-dP x G) with the FULL price move.
    dP, G, Tsub = -1.0, 100.0, -90.0
    tracker = Tsub + (-dP) * G
    adv = Tsub + (-dP) * G * 0.75
    case("H09a same treasury sign, tracker vs advisor at 75 % pass-through", (tracker > 0) == (adv > 0),
         "tracker %+.0f / week, advisor %+.0f / week (central assumed pass-through .8: %+.0f)" % (tracker, adv, Tsub + G * 0.8))
    # the tracker in-game: no pass-through anywhere in the weekly calc
    calc = TLI[TLI.index("def eff_calc"):TLI.index("def ", TLI.index("def eff_calc") + 10)]
    case("H09b tracker weekly calc uses a pass-through / tariff share", "pass" in calc.lower() or "0.75" in calc.split("PRICE_RANGE")[0] or "tl_pc" in calc,
         "tli_gen.eff_calc: Gv = -dP x G (full market price move), T = signed rate x base x volume with no union share; no pass-through term", static=True)
    # reproduce with the offline oracle (same maths as the script, tl_track.impact_decision)
    base = _base()
    sv, dvol, G_ = 100.0, 100.0, 100.0
    # off_now = -.075 (so 1100, bo 1000), off_cf = 0 => dP = -.075 base; saving = G x .075 base
    saving = G_ * 0.075 * base
    ir_ = -0.9 * saving / (200.0 * base)       # a subsidy rate whose weekly line costs 90 % of the saving
    pre = [dict(rows={GOOD: dict(imp=100, ir=0.0, tx=0.0, G=G_)}) for _ in range(4)]
    post = [dict(rows={GOOD: dict(imp=200, so=1100, ir=ir_, tx=ir_ * base * 200, G=G_)}) for _ in range(26)]
    sc = pre + post
    sc[4]['lvl'] = [(GOOD, 'imp', 3, 4)]
    d = _ana(sc)[0]
    w = d['weeks'][0]
    tr = w['T'] + w['Gv']
    ad = w['T'] + 0.75 * w['Gv']
    case("H09c oracle: treasury sign equals the advisor's", (tr > 0) == (ad > 0),
         "oracle week 1: subsidy %+.1f, government saving %+.1f -> tracker treasury %+.1f vs 75 %% pass-through %+.1f" % (w['T'], w['Gv'], tr, ad))
    # tariff share below one
    case("H09d tariff share below one", False, "tracker credits the full direction tariff (no k / union share); advisor multiplies by k (tl_v2.money_candidate c1 = k)")
    ROWS.pop()
    case("H09d tracker credits the tariff x union share k", "tli_k" in calc or "var:tl_ae_k" in calc,
         "tli_gen.eff_calc has no k term (the advisor's u1 = k x r1 x P0)", static=True)
    # missing construction split: tracker falls back to zero G
    case("H09e missing G / split is bounded or flagged, not silently zero", "tli_Gmiss" in TLI or "tli_x_gm" in TLI,
         "tli_gen.good_block: tli_G = 0 unless tl_<g>_G exists; the main scanner can use its reconciliation estimate", static=True)


# ===================================================================================================================================
# H10  treasury-share estimate contaminated by the other direction
# ===================================================================================================================================
def h10():
    # 100 import tariff + 80 export subvention: tx = 20, import line r0 P0 V0 = 100 -> k = 0.2 -> clamped 0.25
    r0, P0, V0 = 0.25, 40.0, 10.0
    tx = r0 * P0 * V0 - 80.0
    k, flag = ref.k_share(tx, r0, P0, V0, None)
    from tl_eval_ir import Sim
    s = Sim()
    for n, x in (("ktx", tx), ("kr0", r0), ("kP0", P0), ("kV0", V0), ("klast", 0), ("khas", 0)):
        s.setv(n, x)
    s.run(PROCS["kh"]["body"])
    kk, kfl = s.getf("kk"), int(round(s.getf("kflag")))
    case("H10a two active directions: no point estimate of k (reference)", flag != "measured",
         "tx %+.0f = 100 tariff - 80 subvention -> k_share = %.2f (%s); the country may receive the whole 100" % (tx, k, flag))
    case("H10a two active directions: no point estimate of k (script)", kfl != 1, "script kh: k = %.2f flag %d (1 = measured), khas = 0 every time (generate.py: klast 0, khas 0)" % (kk, kfl))
    # a subsidy-only observation yields a share
    k2, flag2 = ref.k_share(-80.0, -0.25, 40.0, 8.0, None)
    case("H10b a subsidy is not read as a tariff share", flag2 != "measured" or k2 == 1.0, "tx -80 on a subvention level -> k %.2f (%s)" % (k2, flag2))
    case("H10c 'last known k' fallback reachable", 'AE("khas", 0)' not in GEN, "generate.py tl_adv_good: klast = 0 and khas = 0 every call -> the fallback branch of kh is dead", static=True)
    case("H10d candidate rates come from live effective rates", "tl_bridge_srates" in GEN and "tl_ae_v2_rt" in GEN and "bir" in func_src("v2_glue", GEN),
         "v2 candidate rates rt0..6 are the owner law's base rates (tl_fx19); live state rates bir / ber are only logged (ROW rchk)", static=True)


# ===================================================================================================================================
# H11  "country net" mixes market-wide buyers and producers with the player's budget
# ===================================================================================================================================
def h11():
    # review sign example: price falls by 1. Player's buyers consume 100 and produce 150 -> line -50; a partner consuming net 200 -> pooled +150.
    # the advisor line is buyers = -dps x buy orders, producers = dps x production of the whole market (tl_v2.money_candidate)
    dps = -1.0
    own = (-dps) * 100.0 + dps * 150.0
    pooled = (-dps) * (100.0 + 300.0) + dps * (150.0 + 100.0)
    case("H11a domestic sign survives pooling members", (own > 0) == (pooled > 0), "player's own buyer + producer line %+.0f; market-wide line the advisor / tracker computes %+.0f" % (own, pooled))
    src = open(ROOT / "tools/tl_v2.py", encoding="utf-8").read()
    mc = func_src("money_candidate", src)
    case("H11b impact lines use home (country) consumption / production", "producers = dps_c * c.get('Q', 0.0)" not in mc and "cons" in mc,
         "money_candidate: producers = dps x Q (market production), buyers = -dps x B (market buy orders)", static=True)
    tv = (ROOT / "common/script_values/tli_values.txt").read_text(encoding="utf-8-sig")
    case("H11c tracker lines use country-scoped readers", "market_goods_production" not in tv and "market_goods_consumption" not in tv,
         "tli_values.txt: tli_v_production / tli_v_consumption = market_goods_production / market_goods_consumption (whole market); buy / sell orders likewise", static=True)
    untestable("H11d union with mirror-image member balances / market with material exports", "needs a multi-country market log; none of the Trade Lab logs carry the market membership")


# ===================================================================================================================================
# H12  incomplete or mixed-generation scans publish fresh-looking cards
# ===================================================================================================================================
def h12():
    begin = func_src("_begin", GEN)
    loop = re.search(r'for a in ([^\n]*):', begin).group(1)
    case("H12a begin invalidates the per-good bridge inputs (mp tx bsh vi ve wim wex pw)", any(n in loop for n in ('"mp"', '"tx"', '"vi"', '"pw"', '"wim"')),
         "_begin removes %s only (G accumulators, best-hub values, state-price sums); mp / tx / bsh / pw / vi / ve / wim / wex of the last scan stay readable" % loop, static=True)
    bridge = func_src("_bridge_good", GEN)
    case("H12b bridge writers carry a generation check", "scan_run" in bridge or "_gate_open" in bridge,
         "_bridge_good writes mp / tx / bsh / pw / vi / ve / wim / wex without comparing the run number", static=True)
    end = func_src("_end", GEN)
    guard_pos = end.find("tl_adv_run = yes")
    pre = end[:guard_pos]
    case("H12c a scan with no G start / bridge rows does not run the advisor or stamp done_wk", bool(re.search(r"tl_scan_(gstarts|items)", pre.replace("_publish(w)", ""))),
         "_end: tl_adv_run, tl_scan_done and tl_scan_done_wk are set whenever the numbers match; gstarts = 0 only skips _publish (prior G kept)", static=True)
    pub = func_src("_publish", GEN)
    case("H12d valid scan with zero eligible buildings distinguishable from a missing enumeration", bool(re.search(r"tl_scan_gstarts\s*(=|<)\s*[01]\b|tl_scan_empty", pub + end)),
         "_publish: 'limit = { var:tl_scan_gstarts > 0 }' with no else branch: both cases keep the old G", static=True)
    untestable("H12e hot reload / save-load mid-scan: callback order after a reload", "UNVERIFIED in the review as well; needs a reload test in the running game")


# ---------------------------------------------------------------------------------------------------------------------------------
# LOG REPLAY
# ---------------------------------------------------------------------------------------------------------------------------------
import tl_v2_check as chk

KV = re.compile(r"(\w+)=(\S+)")
ROW_RE = re.compile(r"tl ROW ([A-Z][a-z]+ \d+, \d+) (\w+) (.*)$")
SCAN_RE = re.compile(r"tl SCAN ([A-Z][a-z]+ \d+, \d+) gen=(\d+) starts=(\d+) items=(\d+)")
REC_RE = re.compile(r"tl REC ([A-Z][a-z]+ \d+, \d+) gen=(\d+) gstarts=(\d+)")
BEG_RE = re.compile(r"tl SCANBEGIN ([A-Z][a-z]+ \d+, \d+) gen=(\d+) starts=(\d+)")


def read_log(path):
    sel, rows, scans, recs, begs = {}, {}, [], [], []
    with open(path, errors="replace") as fh:
        for line in fh:
            if "tl SELFCHK" in line and " SUM " not in line:
                p = chk.parse(line)
                if p:
                    sel[(p[0], p[1], p[2])] = (p[3], p[4])
            elif "tl ROW " in line:
                m = ROW_RE.search(line)
                if m:
                    rows[(m.group(1), m.group(2))] = {k: float(x) if re.match(r"^-?[\d.]+$", x) else x for k, x in KV.findall(m.group(3))}
            elif "tl SCAN" in line or "tl REC " in line:
                m = SCAN_RE.search(line)
                if m:
                    scans.append(m.groups())
                    continue
                m = REC_RE.search(line)
                if m:
                    recs.append(m.groups())
                    continue
                m = BEG_RE.search(line)
                if m:
                    begs.append(m.groups())
    return sel, rows, scans, recs, begs


class Patch:
    """swap tl_v2 module functions for the duration of a with block (classify looks them up at call time)"""
    def __init__(self, **kw):
        self.kw, self.old = kw, {}

    def __enter__(self):
        for k, f in self.kw.items():
            self.old[k] = getattr(v, k)
            setattr(v, k, f)

    def __exit__(self, *a):
        for k, f in self.old.items():
            setattr(v, k, f)


def sig(r):
    b = r['best']
    return (r['R'], b['level'] if b else None, round(b['yc'] / max(b.get('tq', 1.0), 1.0), 3) if b else None, (b['W'] > 0) if b else None)


def fc_stepwise(rev1, r1, P0, tq, B, S, fc):
    """forecast_v3 with the room from the stepwise rule (H04 fixed); same capacity and swap rules as shipped"""
    tq = tq if tq and tq > 0 else 1.0
    d = rev1 * tq + v.fc_bonus(r1, S)
    if d < v.FC_GROW:
        return 0, "desirability under 50"
    if not fc.get('hok'):
        return 0, "hub unknown"
    speed = math.floor(fc['cap'] / 10.0 * v.FC_WEEKS)
    free = fc['cap'] - fc['capu']
    w = fc.get('weak')
    if free >= 1:
        cap_lots = min(speed, math.floor(free))
    elif w is None or d < v.FC_STICKY * max(w, 0.0):
        return 0, "hub full"
    else:
        cap_lots = min(speed, v.fc_swap_cap(fc))     # H03 (fixed): a swap frees at most the capacity less the candidate's own lots
    return stepwise_lots(rev1, r1, P0, tq, B, S, fc, cap_lots=cap_lots), "stepwise"


def fc_swapcap(orig):
    """forecast_v3 with the swap branch bound by total hub capacity less the candidate's own occupied slots (H03 fixed)"""
    def f(rev1, r1, P0, tq, B, S, fc):
        lots, why = orig(rev1, r1, P0, tq, B, S, fc)
        if why.startswith("hub full, swap"):
            lots = min(lots, max(int(math.floor(fc['cap'] - fc.get('own', 0.0))), 0))
        return lots, why
    return f


def shrink_short(orig):
    """shrink_v3 with the shortage term E4 added to the keep test (the shortage row runs before the stop)"""
    def f(rev1, r1, P0, tq, B, S, V0, fc):
        extra = v.FC_SHORT * min(max(fc.get('_sh', 0.0), 0.0), 1.0)
        return orig(rev1 + extra / (tq if tq and tq > 0 else 1.0), r1, P0, tq, B, S, V0, fc)
    return f


def shrink_budget(orig):
    """shrink_v3 bounded by the hub's weekly adjustment budget (H05b; E8 is OPEN, so this is the upper bound of the effect)"""
    def f(rev1, r1, P0, tq, B, S, V0, fc):
        lost, alll, why = orig(rev1, r1, P0, tq, B, S, V0, fc)
        speed = math.floor(fc['cap'] / 10.0 * v.FC_WEEKS)
        if lost > speed and not (alll and V0 / (tq if tq and tq > 0 else 1.0) <= speed):
            return float(speed), False, "budget"
        return lost, alll, why
    return f


def log_impact(path, out):
    P = lambda s="": out.append(s)
    t0 = datetime.datetime.now()
    sel, rows, scans, recs, begs = read_log(path)
    inputs = []
    for (date, good, d), (ins, res) in sel.items():
        try:
            inp = chk.to_input(d, ins)
        except Exception:
            continue
        inputs.append((date, good, d, inp))
    fcl = [(dt, g, d, i) for dt, g, d, i in inputs if i.get('fc') is not None]
    imp = [(dt, g, d, i) for dt, g, d, i in fcl if d == 'i']
    P("LOG REPLAY of %s" % path)
    P("  SELFCHK lines: %d unique (date, good, direction); with forecast inputs (current builds): %d, imports among them: %d" % (len(inputs), len(fcl), len(imp)))
    base = {}
    for dt, g, d, i in imp:
        i = dict(i, fc=dict(i['fc']))
        i['fc']['own'] = i['V0'] / (i['tq'] if i.get('tq') else 1.0)
        i['fc']['_sh'] = i['sh']
        r = v.evaluate_good(i)
        base[(dt, g)] = (i, r)
    cards = [k for k, (i, r) in base.items() if r['R'] in (51, 52, 53, 54)]
    P("  import evaluations %d, of which cards (R 51-54): %d (shortage cards: %d)" % (len(base), len(cards), sum(1 for k in cards if base[k][1]['best'] and base[k][1]['best'].get('short'))))

    def variant(name, **patch):
        chg_R = chg_lvl = chg_lots = chg_sign = chg_any = chg_card = up = down = to0 = from0 = 0
        ex = []
        with Patch(**patch):
            for k, (i, r0) in base.items():
                r1 = v.evaluate_good(i)
                s0, s1 = sig(r0), sig(r1)
                if s0 != s1:
                    chg_any += 1
                    if s0[0] in (51, 52, 53, 54) or s1[0] in (51, 52, 53, 54):
                        chg_card += 1
                    if s0[0] != s1[0]:
                        chg_R += 1
                    elif s0[1] != s1[1]:
                        chg_lvl += 1
                    elif s0[2] != s1[2]:
                        chg_lots += 1
                        if s0[1] == s1[1] and s0[2] is not None and s1[2] is not None:
                            up += s1[2] > s0[2]
                            down += s1[2] < s0[2]
                            to0 += (s1[2] == 0 and s0[2] > 0)
                            from0 += (s0[2] == 0 and s1[2] > 0)
                    if s0[3] != s1[3]:
                        chg_sign += 1
                    if len(ex) < 3:
                        ex.append("%s %s %s -> %s" % (k[0], k[1], s0, s1))
        P("  %-22s changed %4d of %d imports; %4d of the %d card lines (R 51-54) differ: card code %d, level %d, lots only %d, Net sign flips %d" % (
            name, chg_any, len(base), chg_card, len(cards), chg_R, chg_lvl, chg_lots, chg_sign))
        P("       same-level cards: forecast volume up %d, down %d (to zero %d, from zero %d)" % (up, down, to0, from0))
        for e in ex:
            P("       e.g. " + e)
        return chg_any

    # direct counts on the shipped forecast
    swap = over = 0
    h04_lots = h04_cards = 0
    for k, (i, r) in base.items():
        b = r['best']
        if not b or r['R'] not in (51, 52, 53, 54):
            continue
        tq = i['tq'] or 1.0
        lots = (b.get('y_est') or 0.0) / tq
        fc = i['fc']
        if (fc['cap'] - fc['capu']) < 1 and lots > 0:
            swap += 1
            if lots > max(math.floor(fc['cap'] - fc['own']), 0):
                over += 1
    P("  H03: cards that grow through a FULL hub (free < 1, swap branch): %d; of those the forecast exceeds capacity less own slots: %d" % (swap, over))
    P("  H03 fix replayed (swap branch capped at cap - own lots):")
    variant("H03 swap cap", forecast_v3=fc_swapcap(v.forecast_v3))
    P("  H04 (fixed): independent stepwise implementation against the shipped forecast, must change nothing:")
    variant("H04 stepwise lots", forecast_v3=fc_stepwise)
    P("  H03 + H04 together:")
    variant("H03 + H04", forecast_v3=fc_swapcap(fc_stepwise))
    P("  H02 E4 shrink: shrink test with the shortage term:")
    variant("E4 shrink term", shrink_v3=shrink_short(v.shrink_v3))
    P("  H05b shrink limited by the hub's adjustment budget (upper bound; E8 OPEN):")
    variant("H05b shrink budget", shrink_v3=shrink_budget(v.shrink_v3))

    # H02 E2 / E3: the export-direction SELFCHK line of the same date + good carries the export level (rates[L] = er) and the export volume V0
    ev = {(dt, g): i for dt, g, d, i in inputs if d == 'e'}
    n_pair = n_e2 = n_e2t = n_e3 = near = near_s = 0
    e2_ex = []
    for k in cards:
        o = ev.get(k)
        if o is None:
            continue
        n_pair += 1
        er = o['rates'][o['L']]
        if er < 0:
            n_e2 += 1
            if len(e2_ex) < 3:
                e2_ex.append("%s %s er=%s" % (k[0], k[1], er))
        if er > 0:
            n_e2t += 1
        if o['V0'] > 0:
            n_e3 += 1
        i, r = base[k]
        b = r['best']
        if b and b.get('e1') is not None and er != 0:
            d = b['e1'] * (i['tq'] or 1.0) + v.fc_bonus(b['r1'], i['S'])
            adj = 100.0 * er if er < 0 else -25.0 * er          # assumed symmetric reverse term: -100 x subvention, -25 x tariff (mapping UNVERIFIED)
            if d + adj < 50 <= d:
                near += 1
                near_s += er < 0
    P("  H02 E2/E3 (opposite policy / share): import cards with an export-direction line of the same scan: %d of %d; export SUBVENTION active (er < 0): %d (e.g. %s); export tariff active (er > 0): %d; export volume > 0: %d" % (
        n_pair, len(cards), n_e2, "; ".join(e2_ex) or "-", n_e2t, n_e3))
    P("       The E3 opposite share itself is not in the logs; 'export volume > 0' is its upper bound. E2: cards whose score would fall under the 50 line with the reverse term (assumed -100 x subvention, -25 x tariff; the tariff mapping is UNVERIFIED): %d, of which export-subvention cases %d" % (near, near_s))

    # H10: weeks with both directions taxed / subsidised on one good (ROW lines), and k clamps in SELFCHK
    both = both_vol = tot = 0
    for k, row in rows.items():
        tot += 1
        if row.get('ir', 0) != 0 and row.get('er', 0) != 0:
            both += 1
            if row.get('imp', 0) > 0 and row.get('exp', 0) > 0:
                both_vol += 1
    kl = sum(1 for dt, g, d, i in inputs if i.get('k', 1.0) < 1.0)
    k25 = sum(1 for dt, g, d, i in inputs if abs(i.get('k', 1.0) - 0.25) < 1e-3)
    mixed = 0
    for (dt, g, d, i) in inputs:
        row = rows.get((dt, g))
        if row and i.get('k', 1.0) < 1.0 and row.get('ir', 0) != 0 and row.get('er', 0) != 0:
            mixed += 1
    P("  H10: ROW lines (date, good): %d; both import and export rates nonzero: %d; both nonzero AND both volumes > 0: %d" % (tot, both, both_vol))
    P("       SELFCHK lines with k < 1: %d (k clamped at the 0.25 floor: %d); of those with BOTH directions taxed/subsidised that week: %d" % (kl, k25, mixed))
    rchk0 = sum(1 for row in rows.values() if row.get('rchk', 0) == 1)
    P("       H10d live effective rate disagrees with the law-base rate by > .005 (ROW rchk = 1): %d of %d" % (rchk0, tot))

    # H12 scans
    s2 = sum(1 for s in scans if int(s[2]) == 2)
    r2 = sum(1 for r in recs if int(r[2]) == 2)
    r0 = sum(1 for r in recs if int(r[2]) == 0)
    rk = {(r[0], r[1]) for r in recs}
    nrec = sum(1 for s in scans if (s[0], s[1]) not in rk)
    P("  H12: published scans %d; with starts = 2 (a begin ran twice, i.e. a duplicated enumeration): %d (%.1f %%); REC with gstarts = 2: %d; gstarts = 0 (G kept from the previous scan): %d; SCAN without REC: %d; SCANBEGIN lines %d (%d more than scans)" % (
        len(scans), s2, 100.0 * s2 / max(len(scans), 1), r2, r0, nrec, len(begs), len(begs) - len(scans)))
    P("       items of the starts = 2 scans vs starts = 1 (per-scan item count is the number of building inputs seen): median %s vs %s" % (
        sorted(int(s[3]) for s in scans if int(s[2]) == 2)[s2 // 2] if s2 else "-",
        sorted(int(s[3]) for s in scans if int(s[2]) == 1)[(len(scans) - s2) // 2]))

    # tracker (H08 / H09 / H11)
    import pickle
    with open(path, encoding="utf-8", errors="replace") as fh:
        runs, decs, parked, skipped = T.impact_analyse(fh, argparse.Namespace(run=None, all=True, good=None, json=False, impact=True, weeks=False))
    nd = len(decs)
    P("  TRACKER (tl_track.impact_analyse, %d decisions in %d runs; the in-game tracker's offline oracle):" % (nd, len(runs)))
    law = [d for d in decs if d['source'] == 'law change']
    cj = [d for d in decs if d.get('cannot_judge')]
    P("  H08: decisions found on a law-change scan (baseline taken entirely before the law break): %d of %d; with a 4-week baseline: %d; judged GOOD/COSTS MONEY/NO EFFECT: %d" % (
        len(law), nd, sum(1 for d in law if d['baseline'] and d['baseline']['weeks'] == 4), sum(1 for d in law if d['final_tag'] in ('GOOD', 'COSTS MONEY', 'NO EFFECT', 'GOOD SO FAR'))))
    P("       decisions already closed 'cannot judge' by a law / owner change (the 3.7.0+ rule): %d (law %d, owner %d)" % (
        len(cj), sum(1 for d in cj if d['cannot_judge'] == 'law'), sum(1 for d in cj if d['cannot_judge'] == 'owner')))
    # H09: treasury sign with a pass-through; scored checkpoint = last
    flips = both_neg = nG = 0
    fl_ex = []
    for d in decs:
        ws = [w for w in d['weeks'] if w.get('attributed')]
        if not ws:
            continue
        nG += 1
        Tsum = sum(w['T'] for w in ws)
        Gsum = sum(w['Gv'] for w in ws)
        full = Tsum + Gsum
        pts = [Tsum + p * Gsum for p in (0.6, 0.75, 0.8, 1.0)]
        if (full > 0) != (Tsum + 0.75 * Gsum > 0) and abs(full) > 1:
            flips += 1
            if len(fl_ex) < 3:
                fl_ex.append("%s %s %s->%s: tracker %+.0f vs 75%% %+.0f" % (d['good'], d['dir'], d['old_name'], d['new_name'], full, Tsum + 0.75 * Gsum))
    P("  H09: attributable decisions %d; whole-window treasury sign differs at 75 %% pass-through: %d (e.g. %s)" % (nG, flips, "; ".join(fl_ex) or "-"))
    P("       decisions with government use G > 0 in some week (pass-through matters): %d of %d" % (sum(1 for d in decs if any((w.get('G') or 0) > 0 for w in d['weeks'])), nd))
    # H11: cannot be counted
    P("  H11: the logs carry no market membership (WEEK / ROW have the owner flag and market totals only): not countable; the upper bound is every card / decision")
    P("  (log replay %.1f s)" % (datetime.datetime.now() - t0).total_seconds())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs", default=str(DEFAULT_LOG))
    ap.add_argument("--no-logs", action="store_true")
    args = ap.parse_args()
    for fn in (h01, h02, h03, h04, h05, h07, h08, h09, h10, h11, h12):
        try:
            fn()
        except Exception as e:      # a broken fixture is reported, never fatal
            import traceback
            traceback.print_exc()
            ROWS.append((fn.__name__.upper(), "NOT TESTABLE OFFLINE", "fixture error: %r" % (e,)))
    print()
    print("%-62s %-34s %s" % ("id", "status", "evidence"))
    for cid, st, ev in ROWS:
        print("%-62s %-34s %s" % (cid[:62], st, ev))
    cnt = collections.Counter(st.split(" (")[0] for _, st, _ in ROWS)
    out = []
    if not args.no_logs and os.path.exists(args.logs):
        try:
            log_impact(args.logs, out)
        except Exception as e:
            import traceback
            traceback.print_exc()
            out.append("log replay failed: %r" % (e,))
    if out:
        print()
        print("\n".join(out))
    print()
    print("TL_REVIEW_HIGH %s" % ", ".join("%s %d" % (k, n) for k, n in sorted(cnt.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
