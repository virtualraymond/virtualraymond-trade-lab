#!/usr/bin/env python3
"""External review findings H06 (forecast scored against a different quantity than it predicts) and H13 (tracker verdict rules).

Every case asserts the INTENDED result (the review's examples), on tools/tli_score.py (H06 + the scorer part of H13) and the offline
reference tools/tl_track.py (the in-game tracker's verdict rules, mirrored in tli_gen.py I 0.7.0).
Run from the repo root:  python tools/tl_review_h06_h13.py      (exit 1 when a case fails)
"""
import argparse
import datetime
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_track as tk
import tli_score as sc

fails = []


def ds(d):
    return d.strftime('%B %d, %Y').replace(' 0', ' ')


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


# ---------------------------------------------------------------------------------------------------------------- scorer (H06, H13 d)
GOOD = sc.goods_order().get(2, "ammunition")
GCK0 = "c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00"


def hist(date="March 3, 1841", g=2, o=3, n=4, wk=26, tre=0.0, net=0.0, tag=2, end=0, i0=100.0, v=150.0, pk=1, pt=0.0, pw=0.0, py=0.0,
         c13d=0.0, c13t=0.0, c13n=0.0, cf=0):
    return ("[x]: tli HIST %s d=0 g=%d o=%d n=%d wk=%d tre=%.2f ind=0.00 net=%.2f tag=%d end=%d i0=%.1f v=%.1f pk=%d pt=%.2f pw=%.2f py=%.1f "
            "at=0.00 an=0.00 %s c13d=%.1f c13t=%.2f c13n=%.2f sw=0 oc=0 cf=%d" % (
                date, g, o, n, wk, tre, net, tag, end, i0, v, pk, pt, pw, py, GCK0, c13d, c13t, c13n, cf))


def fcast(date, tc, to=4, good=GOOD, d="imp"):
    return "[x]: tl FCAST %s %s %s from=3 to=%d target=%d vr=4 x=0 age=1 yc=100.00 Tc=%.2f Imm=0.00 Dn=0.00" % (date, good, d, to, to, tc)


def back(weeks, date=datetime.date(1841, 3, 3)):
    """the game date string `weeks` weeks before the HIST date used below (March 3, 1841)"""
    return ds(date - datetime.timedelta(days=7 * weeks))


def run_score(lines):
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    try:
        return sc.score([fh.name])
    finally:
        os.unlink(fh.name)


# H06: the run follows the forecast exactly: heading +100 units (growth), the model has 50 of them at week 13, its 13-week treasury
# average is 35 a week (Tc = 455), the card's SETTLED treasury is 100 a week. Week-13 read must say "close" for treasury and imports.
rows, out, tally = run_score([
    fcast(back(13), 455.0),
    hist(wk=13, tre=455.0, net=300.0, pt=100.0, pw=80.0, py=100.0, c13d=50.0, c13t=35.0, c13n=23.0, tag=2, v=150.0),
])
txt = "\n".join(out)
t13 = tally.get("week 13", {})
check("H06 follows the forecast: treasury close (13-week average vs Tc/13, not the settled 100)", t13.get("treasury") == {"close": 1}, (t13, txt))
check("H06 imports: week-13 expectation 50, not the heading 100", t13.get("imports") == {"close": 1} and "heading +100" in txt
      and "expected at week 13 +50" in txt, txt)
check("H06 net not scored with volume change", "net" not in t13 and "the Net forecast is the settled week, not a 13-week average" in txt, txt)
check("H06 old comparison would have said smaller", sc.verdict(100.0, 35.0, sc.eps_for(100.0, 35.0)) == "smaller")
# no FCAST logged and a volume change: treasury is not scored
rows, out, tally = run_score([hist(wk=13, pt=100.0, pw=80.0, py=100.0, c13d=50.0, c13t=35.0, c13n=23.0)])
check("H06 no FCAST and py != 0: treasury not scored", "not scored: no 13-week treasury forecast logged" in "\n".join(out)
      and "treasury" not in tally.get("week 13", {}), out)
# FCAST must be the one of this decision: wrong target level, or outside the 7-day window, does not join
rows, out, tally = run_score([fcast(back(13), 455.0, to=5), fcast(back(15), 455.0),
                              hist(wk=13, pt=100.0, pw=80.0, py=100.0, c13d=50.0, c13t=35.0, c13n=23.0)])
check("H06 FCAST join: other level / too old does not match", "treasury" not in tally.get("week 13", {}), out)
# a just-increased flow (py == 0): settled equals average, scored normally on all three
rows, out, tally = run_score([hist(wk=26, pt=100.0, pw=90.0, py=0.0, c13d=0.0, c13t=105.0, c13n=95.0, tre=2700.0, net=2400.0)])
t13 = tally.get("week 13", {})
check("H06 py == 0 scored normally", t13.get("treasury") == {"close": 1} and t13.get("net") == {"close": 1} and t13.get("imports") == {"close": 1}, (tally, out))
# week 26: weeks 14..26 average = (tre - 13 c13t) / 13
rows, out, tally = run_score([hist(wk=26, pt=100.0, pw=90.0, py=0.0, c13t=50.0, c13n=40.0, tre=650.0 + 1300.0, net=520.0 + 1170.0)])
t26 = tally.get("week 26", {})
check("H06 week 26 = average of weeks 14..26 (treasury 100 vs 100, net 90 vs 90)", t26.get("treasury") == {"close": 1} and t26.get("net") == {"close": 1}
      and "(the forecast is a heading, no week-26 figure" in "\n".join(out), (tally, out))
# legacy row (cf 99): scored as before, labelled
leg = hist(wk=13, tre=1300.0, net=1300.0, pt=100.0, pw=100.0, py=45.0, v=145.0, cf=99)
rows, out, tally = run_score([leg])
check("H06 legacy row labelled and scored", "legacy: settled forecast vs average since change" in "\n".join(out)
      and tally.get("week 13", {}).get("treasury") == {"close": 1}, out)
# H13 d: tag 4 / 5 / 6 rows with end = 0 and nothing measured are not scored, whatever the forecast
for tg, why in ((4, "cannot attribute"), (5, "no baseline"), (6, "cannot judge")):
    rows, out, tally = run_score([hist(tag=tg, end=0, wk=26, tre=0.0, net=0.0, pt=100.0, pw=100.0, py=0.0)])
    check("H13 tag %d not scored" % tg, ("not scored: " + why) in "\n".join(out) and not tally, (out, tally))
# H13 d: per-metric 'about zero': treasury +5 predicted vs -5 measured with predicted net 10000 is a wrong way (eps of treasury is its own)
rows, out, tally = run_score([hist(wk=13, pt=5.0, pw=10000.0, py=0.0, c13t=-5.0, c13n=10000.0, tre=-65.0, net=130000.0)])
t13 = tally.get("week 13", {})
check("H13 treasury +5 vs -5 with net 10000: wrong way (per-metric eps)", t13.get("treasury") == {"wrong way": 1} and t13.get("net") == {"close": 1}, (tally, out))
check("H13 eps helper ignores the other metric", sc.eps_for(5.0, -5.0) == 1.0 and sc.eps_for(10000.0, 9000.0) == 200.0)

# ---------------------------------------------------------------------------------------------------------------- tracker (H13 e, f, g)
wm = tk._world_model()
COST, TQS = wm.goods_table()
G = "iron"
BASE = COST[G]
TQ = TQS[G]
T0 = datetime.date(1836, 1, 6)
ARGS = argparse.Namespace(run=None, all=True, good=None)


def mk(scans):
    L = []
    for i, scn in enumerate(scans):
        d = T0 + datetime.timedelta(days=7 * i)
        for g, kw in scn.get('rows', {}).items():
            v = dict(il=3, el=3, ir=0.0, er=0.0, imp=0, imp_m=0, exp=0, pd=0.0, pd_m=0.0, bo=1000, so=1000, cons=1000, prod=900, sh=0.0, tx=0.0, G=100)
            v.update(kw)
            L.append('[00:00:00][x.cpp:1]: f.txt:1: tl ROW %s %s ' % (ds(d), g) + ' '.join('%s=%s' % (k, x) for k, x in v.items()))
        for (g, dr, o, n) in scn.get('lvl', []):
            L.append('[00:00:00][x.cpp:1]: f.txt:1: tl LVL %s %s %s %d -> %d' % (ds(d), g, dr, o, n))
        L.append('[00:00:00][x.cpp:1]: f.txt:1: tl WEEK %s S3 3.4.0 00:00 wk=%d watched=1 age=1' % (ds(d), i + 1))
    return L


def ana(scans):
    return tk.impact_analyse(mk(scans), ARGS)[1]


def rows_of(vols, **kw):
    return [dict(rows={G: dict(imp=v, **kw)}) for v in vols]


def last_tag(d):
    return d['checkpoints'][-1]['tag']


# g: the review's example: 100, 110, 120, 130, then 140 must NOT be credited +25 (tq of iron is 5, the ring spans 30)
sc_ = rows_of([100, 110, 120, 130] + [140] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
d = ana(sc_)[0]
check("H13 g trend 100,110,120,130 -> 140: CANNOT ATTRIBUTE", last_tag(d) == 'CANNOT ATTRIBUTE' and d['ca_from'] == 1, (last_tag(d), d.get('ca_from')))
sc_ = rows_of([130, 120, 110, 100] + [90] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 2)]
check("H13 g falling trend: CANNOT ATTRIBUTE", last_tag(ana(sc_)[0]) == 'CANNOT ATTRIBUTE')
for nm, ring in (("flat", [100, 100, 100, 100]), ("noisy", [100, 120, 110, 130]), ("small steady trend (< tq)", [100, 101, 102, 103])):
    sc_ = rows_of(ring + [140] * 26)
    sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
    d = ana(sc_)[0]
    check("H13 g %s ring keeps the normal baseline" % nm, last_tag(d) != 'CANNOT ATTRIBUTE' and d['ca_from'] is None, (last_tag(d), d.get('ca_from')))

# f: co-intervention: an export change on the same good while the import slot is open marks both CANNOT ATTRIBUTE
sc_ = rows_of([100] * 4 + [140] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
sc_[8]['lvl'] = [(G, 'exp', 3, 4)]
for s_ in sc_:
    s_['rows'][G]['exp'] = 50
dec = ana(sc_)
tags = {x['dir']: last_tag(x) for x in dec}
check("H13 f import then export change: both CANNOT ATTRIBUTE", tags == {'imp': 'CANNOT ATTRIBUTE', 'exp': 'CANNOT ATTRIBUTE'}, tags)
sc_ = rows_of([100] * 4 + [140] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 4), (G, 'exp', 3, 4)]
for s_ in sc_:
    s_['rows'][G]['exp'] = 50
tags = {x['dir']: last_tag(x) for x in ana(sc_)}
check("H13 f both opened the same week: both CANNOT ATTRIBUTE", tags == {'imp': 'CANNOT ATTRIBUTE', 'exp': 'CANNOT ATTRIBUTE'}, tags)
sc_ = rows_of([100] * 4 + [140] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
sc_[8]['lvl'] = [(G, 'exp', 3, 4)]
for s_ in sc_:
    s_['rows'][G]['exp'] = 50
sc_[6]['lvl'] = [(G, 'exp', 3, 2)]   # the earlier export slot was closed (changed again) before the later import change? control: export first, then close
d_imp = [x for x in ana(sc_) if x['dir'] == 'imp'][0]
check("H13 f the import slot is marked from the week the export change appeared", d_imp['ca_from'] == 3, d_imp.get('ca_from'))
sc_ = rows_of([100] * 4 + [140] * 26)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
check("H13 f no other direction: normal verdict", last_tag(ana(sc_)[0]) != 'CANNOT ATTRIBUTE')

# e: zero net with volume movement is NO EFFECT (price pinned at its limit on both sides: no price effect, no tariff line)
sc_ = rows_of([100] * 4 + [200] * 26, so=100)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
d = ana(sc_)[0]
check("H13 e zero net with volume movement: NO EFFECT", last_tag(d) == 'NO EFFECT' and abs(d['checkpoints'][-1]['sums']['net']) < 1e-6
      and abs(d['weeks'][-1]['dVol']) >= TQ, (last_tag(d), d['checkpoints'][-1]['sums']))
# e: a first-ten-weeks benefit then a flat tail (volume back at the baseline) is not NO EFFECT: net per week >= 1
sc_ = rows_of([100] * 4 + [200] * 10 + [100] * 16)
sc_[4]['lvl'] = [(G, 'imp', 3, 4)]
d = ana(sc_)[0]
cp = d['checkpoints'][-1]
check("H13 e early gain then flat tail: not NO EFFECT, net per week >= 1", cp['tag'] in ('GOOD', 'COSTS MONEY') and abs(cp['sums']['net']) / 26 >= 1.0,
      (cp['tag'], cp['sums']))
check("H13 e flat run at the baseline: still NO EFFECT", last_tag(ana([dict(rows={G: dict(imp=100)}) for _ in range(4)] +
                                                                       [dict(rows={G: dict(imp=100)}, lvl=[(G, 'imp', 3, 4)])] + rows_of([100] * 25))[0]) == 'NO EFFECT')

# in-game script: the generated tracker carries the same rules (text check on the generator output)
import tli_gen
gen = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tli_gen.py'), encoding='utf-8').read()
check("tli_gen BUILD I 0.9.0 (S3 3.14.4: Buyers / Producers split)", tli_gen.BUILD == "I 0.9.0")
fx = tli_gen.eff_calc()
check("tli_gen verdict uses net per week (tli_x_an)", 'name = tli_mt value = var:tli_x_an' in fx.replace('{ ', '').replace('set_variable = ', ''), fx[fx.index('tli_mt') - 80:fx.index('tli_mt') + 120])
check("tli_gen no longer tests the direct transfer T for NO EFFECT", 'value = var:tli_x_T }' not in fx.split('tli_mt')[1][:80] and 'tli_mt divide' not in fx)
check("tli_gen marks cannot-attribute with ca = 999 (co-intervention and trend)", gen.count('"tli_x_ca", 999') == 2 and 'var:tli_md >= var:tli_tq' in gen)

print("TL_REVIEW_H06_H13 %s (%d failed)" % ("PASSED" if not fails else "FAILED", len(fails)))
sys.exit(1 if fails else 0)
