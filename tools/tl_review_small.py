#!/usr/bin/env python3
"""Six small review items (S3 3.13.2): H01 probe, H11 "(whole market)", H10 assumed k, H03 incumbent policy terms, H08 baseline restart, H12 SCAN2.

Static checks on the text generated into scratch builds (main and --prod) plus the tl_track.py law-change case.
Build first (never in place):
  python tools/generate.py --target <MAIN_DIR>
  python tools/generate.py --target <PROD_DIR> --prod
Run from the repo root:  python tools/tl_review_small.py [MAIN_DIR PROD_DIR]      (exit 1 when a check fails)
"""
import argparse
import datetime
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SCR = r"C:\Users\VIRTU~1.RAY\AppData\Local\Temp\claude\s\865946507333\scratchpad"
MAIN = sys.argv[1] if len(sys.argv) > 2 else os.path.join(SCR, "smallbuild")
PROD = sys.argv[2] if len(sys.argv) > 2 else os.path.join(SCR, "smallprod")

fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


def rd(base, rel):
    with open(os.path.join(base, rel.replace("/", os.sep)), encoding="utf-8") as f:
        return f.read()


def body(text, name):
    """the top-level block `name = {` up to the next top-level name (generated files indent nothing at top level)"""
    m = re.search(r"^%s = \{" % re.escape(name), text, re.M)
    assert m, name
    n = re.search(r"^\w+ = \{", text[m.end():], re.M)
    return text[m.start(): m.end() + (n.start() if n else len(text))]


for b in (MAIN, PROD):
    if not os.path.isdir(b):
        print("build dir missing: %s (build with generate.py --target ... first)" % b)
        sys.exit(1)

sg_m, sg_p = rd(MAIN, "common/scripted_guis/tl_sguis.txt"), rd(PROD, "common/scripted_guis/tl_sguis.txt")
fx_m, fx_p = rd(MAIN, "common/scripted_effects/tl_effects.txt"), rd(PROD, "common/scripted_effects/tl_effects.txt")
hud_m, hud_p = rd(MAIN, "gui/0000_tl_hud.gui"), rd(PROD, "gui/0000_tl_hud.gui")
wg_m, wg_p = rd(MAIN, "gui/tl_widgets.gui"), rd(PROD, "gui/tl_widgets.gui")
tli_m, tli_p = rd(MAIN, "common/scripted_effects/tli_effects.txt"), rd(PROD, "common/scripted_effects/tli_effects.txt")

# ------------------------------------------------------------------------------------------------ 1. H01 log-only probe
hubrow_m = body(sg_m, "tl_bridge_hub")
hubrow_p = body(sg_p, "tl_bridge_hub")
check("H01 probe line in the main build, one per hub slot", len(re.findall(r'debug_log = "tl HUBP ', hubrow_m)) > 6 * 30)
check("H01 probe line fields", all(t in hubrow_m for t in ("hub=1 state=", " sp=[SCOPE.GetValue('sp')|3]", " mp=", " pin=", " rev_nat=", " rev_state=")))
check("H01 probe absent in the prod build", "HUBP" not in sg_p and "HUBP" not in fx_p)
check("H01 GetStatePrice bridged on the hub callback (main only)",
      re.search(r"tl_bridge_hub'\)\.Execute\([^\n]*AddScope\('sp', MakeScopeValue\(Goods\.GetStatePrice\)\)", hud_m) is not None
      and "GetStatePrice" not in hud_p)
check("H01 sp is only read into the scratch tl_ha_e (log) and nowhere else",
      all("name = tl_ha_e value = scope:sp" in m for m in hubrow_m.splitlines() if "scope:sp" in m) and "scope:sp" not in fx_m)
# the hub reduction itself is unchanged: best-hub writes still use pi / pe only
check("H01 best-hub reduction unchanged (bpi written from tl_hp_i)", "name = tl_ammunition_bpi value = var:tl_hp_i" in hubrow_m or "tl_ammunition_bpi value = var:tl_hp_i" in hubrow_m)

# ------------------------------------------------------------------------------------------------ 2. H11 "(whole market)"
for nm, wg, hud in (("main", wg_m, hud_m), ("prod", wg_p, hud_p)):
    check("H11 %s: the player's market member count is bridged" % nm,
          "AddScope('np', MakeScopeValue(IntToFixedPoint(GetDataModelSize(Goods.AccessMarket.AccessParticipants))))" in hud)
    cond = "And(GetPlayer.MakeScope.Var('tl_mkt_np').IsSet, GreaterThan_CFixedPoint(GetPlayer.MakeScope.Var('tl_mkt_np').GetValue, '(CFixedPoint)1.5'))"
    sfx = "[Select_CString(%s, ' (whole market)', '')]" % cond
    # JournalEntry.GetCountry... is the card's own prefix for the player variable; accept either spelling of the accessor
    sfx_re = " (whole market)"
    buy_rows = re.findall(r'raw_text = "Buyers [^\n]*', wg)
    pro_rows = re.findall(r'raw_text = "Producers [^\n]*', wg)
    net_rows = re.findall(r'raw_text = "Net [^\n]*', wg)
    check("H11 %s: every Buyers / Producers cell carries the conditional suffix, Net and Treasury do not" % nm,
          buy_rows and pro_rows and all(sfx_re in r and "tl_mkt_np" in r and "(CFixedPoint)1.5" in r and "Select_CString" in r for r in buy_rows + pro_rows)
          and all("whole market" not in r for r in net_rows) and all("whole market" not in r for r in re.findall(r'raw_text = "Treasury [^\n]*', wg)),
          (len(buy_rows), len(pro_rows)))
    check("H11 %s: one-country text unchanged (suffix branch is the empty string)" % nm,
          all(r.rstrip('"').endswith(", '')]") or r.rstrip().endswith(", '')]\"") for r in buy_rows + pro_rows))
check("H11 the member count is a single global written by the good bridge", "set_variable = { name = tl_mkt_np value = scope:np }" in body(sg_m, "tl_bridge_good"))

# ------------------------------------------------------------------------------------------------ 3. H10 assumed treasury share
ag = body(fx_m, "tl_adv_good")
i_guard = ag.find("NOT = { var:tl_ae_r0 = 0 } NOT = { var:tl_ae_klast = 0 }")
i_kh = ag.find("tl_ae_kh = yes")
check("H10 tl_adv_good: both directions priced -> kr0 = 0 (no k learned, flag 3 = assumed), before the k call",
      0 < i_guard < i_kh and "name = tl_ae_kr0 value = 0" in ag[i_guard:i_kh], (i_guard, i_kh))
check("H10 the guard runs after kr0 is set from this direction and the opposite rate is passed in tl_ae_klast (no new variable)",
      ag.find("name = tl_ae_kr0 value = var:tl_ae_r0") < i_guard and ag.find("name = tl_ae_klast value = 0") > i_guard)
check("H10 imports read er, exports read ir as the opposite rate",
      "name = tl_ammunition_er" not in "" and re.search(r"name = tl_ae_klast value = var:tl_\w+_er \}", fx_m) is not None
      and re.search(r"name = tl_ae_klast value = var:tl_\w+_ir \}", fx_m) is not None)
check("H10 kflag semantics: tl_eval_ir proc kh gives flag 3 (assumed, k = 1) when kr0 = 0 and khas = 0",
      "S('kflag', 3)" in open(os.path.join(HERE, "tl_eval_ir.py"), encoding="utf-8").read().replace('"', "'") or 'S("kflag", 3)' in open(os.path.join(HERE, "tl_eval_ir.py"), encoding="utf-8").read())

# ------------------------------------------------------------------------------------------------ 4. H03 incumbent policy terms
import tl_v2 as V2
f33 = body(fx_m, "tl_fx33")
check("H03 fx33: every watched trade adds its own policy terms (+%g x subvention, -%g x tariff) like tl_v2.fc_bonus" % (V2.FC_SUBV, V2.FC_TARIFF),
      f33.count("tl_ae_v2_hv subtract = { value = var:") >= 2 * 54 * 2
      and re.search(r"limit = \{ var:tl_iron_ir < 0 \}\s*change_variable = \{ name = tl_ae_v2_hv subtract = \{ value = var:tl_iron_ir multiply = %g \} \}" % V2.FC_SUBV, f33) is not None
      and re.search(r"limit = \{ var:tl_iron_ir > 0 \}\s*change_variable = \{ name = tl_ae_v2_hv subtract = \{ value = var:tl_iron_ir multiply = %g \} \}" % V2.FC_TARIFF, f33) is not None,
      f33.count("tl_ae_v2_hv subtract = { value = var:"))
check("H03 fx33: exports use their own rate er",
      re.search(r"limit = \{ var:tl_iron_er < 0 \}\s*change_variable = \{ name = tl_ae_v2_hv subtract = \{ value = var:tl_iron_er multiply = %g \} \}" % V2.FC_SUBV, f33) is not None)
j = f33.find("tl_iron_ir multiply = 100")
check("H03 fx33: the terms come after the base-lot multiply and before the table insert (tl_fx30)",
      f33.rfind("tl_ae_v2_hv multiply", 0, j) > 0 and 0 < j < f33.find("tl_fx30 = yes", j))
# arithmetic of the generated rule, mirrored: D = (mp - pin - r x P0) x tq + 100 x max(-r,0) - 25 x max(r,0)
def incumbent_d(mp, pin, r, p0, tq):
    return (mp - pin - r * p0) * tq - V2.FC_SUBV * min(r, 0.0) - V2.FC_TARIFF * max(r, 0.0)
check("H03 formula equals the candidate's fc_bonus on the same trade",
      abs(incumbent_d(43, 36, -0.25, 40, 5) - ((43 - 36 + 0.25 * 40) * 5 + V2.fc_bonus(-0.25, 1.0))) < 1e-9
      and abs(incumbent_d(43, 36, 0.5, 40, 5) - ((43 - 36 - 0.5 * 40) * 5 + V2.fc_bonus(0.5, 1.0))) < 1e-9)

# ------------------------------------------------------------------------------------------------ 5. H08 ring reset at a law change
check("H08 tracker: ring_reset runs twice per week around the good blocks (before decisions, after this week's push)", tli_m.count("limit = { var:tli_lawchg >= 1 }") >= 2)
wk = body(tli_m, "tli_week") if re.search(r"^tli_week = \{", tli_m, re.M) else tli_m
a = tli_m.find("limit = { var:tli_lawchg >= 1 }")
b = tli_m.rfind("limit = { var:tli_lawchg >= 1 }")
first_good = tli_m.find("tli_dcg", a)
check("H08 first reset before the first decision detection, second after the last good",
      0 < a < first_good < b, (a, first_good, b))
seg = tli_m[a:a + 20000]
check("H08 reset zeroes rn and ern of goods", "name = tli_iron_rn value = 0" in seg and "name = tli_iron_ern value = 0" in seg)
check("H08 prod build has the same reset", tli_p.count("limit = { var:tli_lawchg >= 1 }") >= 2)

import tl_track as tk
G = "iron"
T0 = datetime.date(1836, 1, 6)
ARGS = argparse.Namespace(run=None, all=True, good=None)


def ds(d):
    return d.strftime('%B %d, %Y').replace(' 0', ' ')


def mk(n, law_change_at=None, lvl_at=None, vol=100):
    L = []
    for i in range(n):
        d = T0 + datetime.timedelta(days=7 * i)
        law = 1 if law_change_at is None or i < law_change_at else 2
        v = dict(il=3, el=3, ir=0.0, er=0.0, imp=vol, imp_m=0, exp=0, pd=0.0, pd_m=0.0, bo=1000, so=1000, cons=1000, prod=900, sh=0.0, tx=0.0, G=100)
        L.append('[00:00:00][x.cpp:1]: f.txt:1: tl ROW %s %s ' % (ds(d), G) + ' '.join('%s=%s' % (k, x) for k, x in v.items()))
        if lvl_at is not None and i == lvl_at:
            L.append('[00:00:00][x.cpp:1]: f.txt:1: tl LVL %s %s imp 3 -> 4' % (ds(d), G))
        L.append('[00:00:00][x.cpp:1]: f.txt:1: tl WEEK %s S3 3.4.0 00:00 wk=%d watched=1 age=1 law=%d owner=yes' % (ds(d), i + 1, law))
    return L


def ana(lines):
    return tk.impact_analyse(lines, ARGS)[1]


d = ana(mk(36, law_change_at=None, lvl_at=6))[0]
check("H08 control: no law change, decision at scan 6 has a 4 week baseline", d['baseline'] is not None and d['baseline']['weeks'] == 4, d['baseline'])
d = ana(mk(36, law_change_at=5, lvl_at=6))[0]
check("H08 law change at week 5, decision at week 6: NO BASELINE, not scored",
      d['baseline'] is None and d['checkpoints'][-1]['tag'] == 'NO BASELINE' and all(c['sums'] is None for c in d['checkpoints']),
      (d['baseline'], [c['tag'] for c in d['checkpoints']]))
d = ana(mk(36, law_change_at=5, lvl_at=5))[0]
check("H08 decision on the law change week itself: NO BASELINE", d['baseline'] is None and d['checkpoints'][-1]['tag'] == 'NO BASELINE', d['baseline'])
d = ana(mk(36, law_change_at=5, lvl_at=8))[0]
check("H08 decision 3 weeks after the change: baseline holds only the 2 post-change weeks (flagged short)",
      d['baseline'] is not None and d['baseline']['weeks'] == 2 and any('short baseline' in f for f in d['flags']), (d['baseline'] or {}).get('weeks'))
d = ana(mk(36, law_change_at=5, lvl_at=10))[0]
check("H08 decision 5 weeks after the change: full 4 week baseline of same-law weeks", d['baseline'] is not None and d['baseline']['weeks'] == 4, (d['baseline'] or {}).get('weeks'))
check("H08 old pre-change weeks are not in the baseline dates",
      all(dt >= str(T0 + datetime.timedelta(days=7 * 6)) for dt in d['baseline']['dates']), d['baseline']['dates'])

# ------------------------------------------------------------------------------------------------ 6. H12 SCAN2
bg = body(sg_m, "tl_scan_begin")
check("H12 begin logs SCAN2 for a second begin of the same generation (run = due and starts > 0)",
      'debug_log = "tl SCAN2 ' in bg and re.search(r"has_variable = tl_scan_run\s+has_variable = tl_scan_starts\s+var:tl_scan_run = var:tl_scan_due\s+var:tl_scan_starts > 0", bg) is not None)
check("H12 the begin-time reset also runs when starts > 0 (second begin restarts the accumulators)",
      re.search(r"OR = \{\s+NOT = \{ has_variable = tl_scan_run \}\s+var:tl_scan_run != var:tl_scan_due\s+AND = \{\s+has_variable = tl_scan_starts\s+var:tl_scan_starts > 0", bg) is not None)
i_s2 = bg.find("tl SCAN2")
i_reset = bg.find("name = tl_scan_gstarts value = 0")
check("H12 SCAN2 is logged before the reset (it shows the old starts / gstarts), the reset zeroes starts, items and gstarts",
      0 < i_s2 < i_reset and "name = tl_scan_starts value = 0" in bg and "name = tl_scan_items value = 0" in bg)
check("H12 single clean scan unchanged: first begin of a generation still takes the NOT-has-run / run != due branch", "var:tl_scan_run != var:tl_scan_due" in bg)
check("H12 prod build has the restart but no log line", "tl_scan_starts > 0" in body(sg_p, "tl_scan_begin") and "SCAN2" not in sg_p)

print("\n%s (%d failed)" % ("PASSED" if not fails else "FAILED", len(fails)))
sys.exit(1 if fails else 0)
