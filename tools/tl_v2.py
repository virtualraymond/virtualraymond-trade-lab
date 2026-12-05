#!/usr/bin/env python3
"""Trade Lab v2 logic: what happens to one good's trade in one direction when
the tariff / subvention level changes.  Pure functions, no third-party imports.

Symbols (one good, one direction 'i' import or 'e' export, one candidate level):
  P0 base price; B buy orders; S sell orders; V0 traded volume now in this direction;
  tq size of one trade step; r0, r1 rate now / at the candidate (tariff positive,
  subvention negative, fractions of P0); e0 trader earnings per unit now at the best hub
  (log field `rev`); sh the game's shortage figure.

Run `python tools/tl_v2.py` for the self-tests.
"""
import random
import sys

BAND = 0.75          # price band: +-75 %


def g(B, S):
    """Price offset as a fraction of the +-75% band.  Market price = P0*(1+0.75*g)."""
    if S <= 0.5 * B:
        return 1.0
    if S < B:
        return (B - S) / S
    if S < 2 * B:
        return (B - S) / B
    return -1.0


def dP(B, S, P0, y, direction):
    """Price change when the volume changes by y (import adds y to S, export adds y to B)."""
    if direction == 'i':
        return BAND * P0 * (g(B, S + y) - g(B, S))
    return BAND * P0 * (g(B + y, S) - g(B, S))


def _clamp(x):
    return max(-1.0, min(1.0, x))


def _round_to_tq(y, tq):
    """Round toward zero to a whole multiple of tq."""
    n = int(abs(y) // tq)
    return float(n * tq) if y >= 0 else float(-n * tq)


def y_est_import_raw(B, S, D, P0):
    if D == 0:
        return 0.0
    g0 = g(B, S)
    g1 = _clamp(g0 - D / (BAND * P0))
    S1 = B / (1 + g1) if g1 >= 0 else B * (1 - g1)
    return S1 - S


def y_est_import(B, S, D, P0):
    """Volume change (unrounded) an import market heads toward when traders gain D per unit.
    Judgement call: the raw formula can return a change of the wrong sign when the price
    is already in a flat zone on the far side (g0=-1 with D>0, or g0=+1 with D<0); the
    result is limited to the sign of D (D>0 -> >=0, D<0 -> <=0)."""
    y = y_est_import_raw(B, S, D, P0)
    if D > 0:
        y = max(y, 0.0)
    elif D < 0:
        y = min(y, 0.0)
    return y


def y_est_export_raw(B, S, D, P0):
    if D == 0:
        return 0.0
    g0 = g(B, S)
    g1 = _clamp(g0 + D / (BAND * P0))
    B1 = S * (1 + g1) if g1 >= 0 else S / (1 - g1)
    return B1 - B


def y_est_export(B, S, D, P0):
    """Mirror for exports: the gain D raises B until the home price has risen by D.
    Same sign limit as y_est_import (D>0 -> >=0, D<0 -> <=0)."""
    y = y_est_export_raw(B, S, D, P0)
    if D > 0:
        y = max(y, 0.0)
    elif D < 0:
        y = min(y, 0.0)
    return y


def ramp_share(week):
    """Expected share of the heading volume reached by a given week (growth):
    0 at week 0, 0.20 at week 1, linear to 0.50 at week 13 (held at 0.50 after)."""
    if week <= 0:
        return 0.0
    if week >= 13:
        return 0.5
    return 0.20 + 0.30 * (week - 1) / 12.0


def ramp(y, week):
    """Expected volume change by `week` for a heading change y (growth ramp)."""
    return y * ramp_share(week)


def ramp_stop(V0, week):
    """Case B (stop): volume falls linearly from V0 to 0 over 12 weeks."""
    return max(V0 * (1.0 - week / 12.0), 0.0)


NEEDED = ('P0', 'B', 'S', 'V0', 'tq', 'r0', 'r1', 'e0', 'sh')

LABELS = {
    "B": "This trade will likely shrink and may stop within about 12 weeks.",
    "C": "There is a shortage. Imports may grow, but I cannot say by how much.",
    "A": "This will not change how much is traded.",
    "D": "Trade is heading toward about {central:.0f} a week. Expect about half of the change by week 13.",
    "A0": "Traders would still lose money, so this is unlikely to start a trade.",
    "E": "Traders would earn about {e1:.1f} a unit. In past logs, trades in this situation started within 8 weeks about {rate:.0%} of the time.",
    "F": "I cannot say what this would do.",
    "cannot_say": "I cannot say what this would do.",
}


def _res(case, row, central=None, lo=None, hi=None, rate=None, reason=None, **extra):
    d = dict(case=case, row=row, central=central, lo=lo, hi=hi, rate=rate, label=None, reason=reason)
    d.update(extra)
    return d


def _fmt(d, **kw):
    t = LABELS.get(d['case'])
    if t is not None:
        d['label'] = t.format(**kw)
    return d


def e1_rate_band(x):
    """Past start rate by e1/P0."""
    if x <= 0.125:
        return 0.10
    if x <= 0.25:
        return 0.26
    return 0.52


def classify(inp):
    """inp keys: dir ('i'/'e', default 'i'), P0,B,S,V0,tq,r0,r1,e0,sh and optional flags
    price_off_formula, hub_switch.  Returns dict(case,row,central,lo,hi,label,rate,...)."""
    # row 0
    for k in NEEDED:
        if k == 'tq':
            continue
        if inp.get(k) is None:
            return _fmt(_res("unknown", 0, reason="missing input " + k,
                             label="I cannot say what this would do."))
    P0, B, S, V0 = inp['P0'], inp['B'], inp['S'], inp['V0']
    r0, r1, e0, sh = inp['r0'], inp['r1'], inp['e0'], inp['sh']
    tq = inp.get('tq')
    tq_guess = False
    if tq is None or tq <= 0:
        tq = 1.0
        tq_guess = True
    direction = inp.get('dir', 'i')
    est = y_est_import if direction == 'i' else y_est_export
    D = (r0 - r1) * P0
    e1 = e0 + D
    traded = V0 >= tq / 2.0
    ex = dict(D=D, e1=e1, traded=traded, tq_guess=tq_guess)

    def out(case, row, **kw):
        d = _res(case, row, **kw)
        d.update(ex)
        return d

    # row 1
    if r1 == r0:
        return _fmt(out("none", 1, reason="not a candidate"), )
    # row 2
    if inp.get('price_off_formula') or inp.get('hub_switch'):
        d = out("cannot_say", 2, reason="price or hub does not follow the model")
        return _fmt(d)
    if traded:
        y = _round_to_tq(est(B, S, D, P0), tq)
        y = max(y, -V0)
    else:
        D2 = max(e0 + D - max(e0, 0.0), 0.0)
        y = _round_to_tq(est(B, S, D2, P0), tq)
        y = max(y, -V0)
    ex['y_est'] = y
    # row 3
    if traded and e0 < 0:
        return _fmt(out("F", 3, reason="trade exists though traders seem to lose"))
    # row 4
    if traded and e1 <= 0:
        return _fmt(out("B", 4, central=0.0, lo=0.0, hi=V0))
    # row 5
    if traded and e1 > 0 and sh > 0:
        return _fmt(out("C", 5, central=V0, lo=V0, hi=V0 + max(0.5 * B - S, 0.0) + tq))
    if traded and e1 > 0 and sh == 0:
        # row 6
        if abs(y) < tq / 2.0:
            return _fmt(out("A", 6, central=V0, lo=V0, hi=V0))
        # row 7
        if D < 0:
            c = max(V0 + y, 0.0)
            lo = max(V0 + 2 * y, 0.0)
            hi = max(V0 + 0.5 * y, 0.0)
            return _fmt(out("D", 7, central=c, lo=min(lo, hi), hi=max(lo, hi)), central=c)
        # row 8
        if D > 0:
            c = V0 + y
            return _fmt(out("D", 8, central=c, lo=V0, hi=V0 + 1.5 * y), central=c)
    # row 9
    if (not traded) and e1 <= 0:
        return _fmt(out("A0", 9, central=0.0, lo=0.0, hi=0.0, rate=0.01))
    # row 10
    if (not traded) and e1 > 0:
        rate = e1_rate_band(e1 / P0)
        d = out("E", 10, central=None, lo=0.0, hi=2 * y, rate=rate,
                scenarios=(0.0, float(y), float(2 * y)))
        return _fmt(d, e1=e1, rate=rate)
    # row 11
    return _fmt(out("cannot_say", 11, reason="no row matched"))


# ---------------------------------------------------------------------------
# self-tests
# ---------------------------------------------------------------------------
def _selftest():
    n = [0]

    def ck(name, cond, detail=""):
        n[0] += 1
        if not cond:
            print("FAIL " + name + " " + detail)
            raise AssertionError(name + " " + detail)

    # price function
    ck("g flat top", g(100, 50) == 1.0 and g(100, 10) == 1.0)
    ck("g continuity at S=0.5B", abs(g(100, 50.0000001) - 1.0) < 1e-6)
    ck("g zero at S=B", g(100, 100) == 0.0)
    ck("g continuity at S=B", abs(g(100, 99.999999) - g(100, 100)) < 1e-6)
    ck("g flat bottom", g(100, 200) == -1.0 and g(100, 500) == -1.0)
    ck("g continuity at S=2B", abs(g(100, 199.999999) + 1.0) < 1e-6)
    ck("dP none", dP(100, 100, 40, 0, 'i') == 0)

    # y_est round trip, imports and exports, inside and outside flat zones
    rng = random.Random(7)
    cnt = 0
    for _ in range(20000):
        B = rng.uniform(100, 40000)
        S = B * rng.choice([rng.uniform(0.2, 2.6), rng.uniform(0.45, 0.55), rng.uniform(0.95, 1.05),
                            rng.uniform(1.95, 2.05)])
        P0 = rng.uniform(10, 120)
        D = rng.uniform(-1.5, 1.5) * 0.75 * P0 * rng.choice([0.1, 1, 3])
        g0 = g(B, S)
        # imports (raw)
        yi = y_est_import_raw(B, S, D, P0)
        g1 = _clamp(g0 - D / (BAND * P0))
        ck("import reproduces g1", abs(g(B, S + yi) - g1) < 1e-9, f"{B} {S} {D} {P0}")
        # exports (raw)
        ye = y_est_export_raw(B, S, D, P0)
        g1e = _clamp(g0 + D / (BAND * P0))
        ck("export reproduces g1", abs(g(B + ye, S) - g1e) < 1e-9, f"{B} {S} {D} {P0}")
        cnt += 1
        # sign-limited versions never have the wrong sign
        yl = y_est_import(B, S, D, P0)
        ck("import sign", (D >= 0 and yl >= 0) or (D <= 0 and yl <= 0))
        yl = y_est_export(B, S, D, P0)
        ck("export sign", (D >= 0 and yl >= 0) or (D <= 0 and yl <= 0))

    # flat zones: price change exactly 0 while before and after both in the flat zone
    # import, top flat zone (S <= 0.5B): S grows but stays <= 0.5B
    ck("flat top import grow", dP(1000, 200, 40, 100, 'i') == 0)      # S 200->300 <= 500
    ck("flat top import shrink", dP(1000, 400, 40, -300, 'i') == 0)   # S 400->100
    ck("flat bottom import grow", dP(1000, 2500, 40, 700, 'i') == 0)  # S 2500->3200 >= 2000
    ck("flat bottom import shrink", dP(1000, 3000, 40, -900, 'i') == 0)  # 3000->2100
    ck("flat top export grow", dP(1000, 4000, 40, 300, 'e') == 0)     # B 1000->... S=4000: B=1000 -> g=-1
    ck("flat bottom export shrink", dP(1000, 400, 40, 300, 'e') == 0)  # S<=.5B stays top
    ck("flat top export shrink", dP(1000, 400, 40, -100, 'e') == 0)    # B 900, S<=450 ok top
    ck("flat bottom export", dP(1000, 3000, 40, -400, 'e') == 0)       # B 600, S>=1200 bottom
    ck("dP nonzero crossing", dP(1000, 600, 40, 300, 'i') != 0)
    ck("dP value", abs(dP(1000, 1000, 40, 100, 'i') - 0.75 * 40 * (g(1000, 1100) - 0)) < 1e-12)

    # rounding
    ck("round pos", _round_to_tq(17.9, 5) == 15 and _round_to_tq(4.9, 5) == 0)
    ck("round neg toward zero", _round_to_tq(-17.9, 5) == -15 and _round_to_tq(-4.9, 5) == 0)
    ck("round exact", _round_to_tq(20, 5) == 20 and _round_to_tq(-20, 5) == -20)
    ck("ramp", ramp_share(0) == 0 and abs(ramp_share(1) - 0.2) < 1e-12 and abs(ramp_share(13) - 0.5) < 1e-12
       and abs(ramp_share(7) - 0.35) < 1e-12 and ramp(100, 13) == 50)
    ck("ramp_stop", ramp_stop(100, 0) == 100 and ramp_stop(100, 12) == 0 and ramp_stop(100, 6) == 50)

    base = dict(dir='i', P0=40.0, B=14364.0, S=9337.0, V0=0.0, tq=5.0, r0=0.0, r1=0.0, e0=-0.196, sh=0.0)

    def c(**kw):
        d = dict(base)
        d.update(kw)
        return classify(d)

    # one named case per row 0-11
    r = c(S=None)
    ck("row 0 unknown", r['row'] == 0 and r['case'] == "unknown")
    r = c(r1=0.0)
    ck("row 1 none", r['row'] == 1 and r['case'] == "none")
    r = c(r1=-0.25, price_off_formula=True)
    ck("row 2 price formula", r['row'] == 2 and r['case'] == "cannot_say")
    r = c(r1=-0.25, hub_switch=True)
    ck("row 2 hub switch", r['row'] == 2)
    r = c(V0=1600.0, e0=-1.0, r1=-0.25)
    ck("row 3 F", r['row'] == 3 and r['case'] == "F" and r['central'] is None)
    r = c(V0=1600.0, e0=3.0, r1=0.5)
    ck("row 4 B", r['row'] == 4 and r['case'] == "B" and r['central'] == 0 and r['hi'] == 1600
       and "12 weeks" in r['label'])
    r = c(V0=1600.0, e0=3.0, r1=-0.25, sh=2.0)
    ck("row 5 C", r['row'] == 5 and r['case'] == "C" and r['central'] == 1600
       and r['hi'] == 1600 + max(0.5 * 14364 - 9337, 0) + 5)
    r = c(V0=1600.0, e0=3.0, r1=0.00001)  # tiny step: estimate below one trade step
    ck("row 6 A", r['row'] == 6 and r['case'] == "A" and r['central'] == 1600 and "not change" in r['label'])
    r = c(V0=1600.0, e0=9.0, r1=0.1, B=14364.0, S=9337.0)
    ck("row 7 D toward tariff", r['row'] == 7 and r['case'] == "D" and r['central'] < 1600
       and r['lo'] <= r['central'] <= r['hi'] and r['lo'] >= 0, str(r))
    r = c(V0=1600.0, e0=9.0, r1=-0.25)
    ck("row 8 D toward subvention", r['row'] == 8 and r['case'] == "D" and r['central'] > 1600
       and r['lo'] == 1600 and r['hi'] >= r['central'], str(r))
    r = c(V0=0.0, e0=-20.0, r1=-0.25)
    ck("row 9 A0", r['row'] == 9 and r['case'] == "A0" and r['rate'] == 0.01 and r['central'] == 0)
    r = c(V0=0.0, e0=-0.196, r1=-0.25)
    ck("row 10 E", r['row'] == 10 and r['case'] == "E" and r['central'] is None, str(r))
    ck("row 11 reachable only by broken input",
       classify(dict(base, r1=-0.25, V0=0.0, e0=float('nan')))['row'] == 11)
    ck("tq guess flag", c(tq=None, r1=-0.25)['tq_guess'] is True)

    # property test: 20000 valid random inputs land in exactly one row 1..10
    prng = random.Random(20261204)
    rows = {}
    for _ in range(20000):
        P0 = prng.uniform(5, 150)
        B = prng.uniform(50, 40000)
        S = B * prng.uniform(0.2, 2.6)
        tq = prng.choice([1, 2, 4, 5, 7, 10, 20, None])
        V0 = prng.choice([0.0, 0.0, prng.uniform(0, 20000), prng.uniform(0, 3)])
        r0 = prng.choice([0.0, -0.25, 0.5, 0.125, 0.25, -0.5])
        r1 = prng.choice([0.0, -0.25, 0.5, 0.125, 0.25, -0.5, -0.125, 0.75, -0.75])
        e0 = prng.uniform(-30, 30)
        sh = prng.choice([0.0, 0.0, prng.uniform(0, 5)])
        dd = prng.choice(['i', 'e'])
        r = classify(dict(dir=dd, P0=P0, B=B, S=S, V0=V0, tq=tq, r0=r0, r1=r1, e0=e0, sh=sh,
                          price_off_formula=prng.random() < 0.1, hub_switch=prng.random() < 0.05))
        ck("property row in 1..10", 1 <= r['row'] <= 10, str(r))
        rows[r['row']] = rows.get(r['row'], 0) + 1
    ck("property: every row 1-10 occurs", all(k in rows for k in range(1, 11)), str(rows))
    ck("property: row 11 never", 11 not in rows)

    # export mirror through classify
    r = classify(dict(base, dir='e', V0=1600.0, e0=9.0, r1=-0.25))
    ck("export row 8", r['row'] == 8 and r['central'] >= 1600, str(r))

    # regression cases from real runs (Sweden 1936)
    r = classify(dict(dir='i', B=14364, S=9337, P0=40, V0=0, tq=5, e0=-0.196, r0=0, sh=0, r1=-0.25))
    ck("Sweden copper -0.25 row 10 E", r['row'] == 10 and r['case'] == "E")
    ck("Sweden copper y -0.25", abs(r['scenarios'][1] - 2530) <= 60, str(r['scenarios']))
    ck("Sweden copper rate 0.26", r['rate'] == 0.26 and abs(r['e1'] / 40 - 0.245) < 0.001, str(r))
    r = classify(dict(dir='i', B=14364, S=9337, P0=40, V0=0, tq=5, e0=-0.196, r0=0, sh=0, r1=-0.50))
    ck("Sweden copper -0.50 row 10", r['row'] == 10 and r['case'] == "E")
    ck("Sweden copper y -0.50", abs(r['scenarios'][1] - 6780) <= 120, str(r['scenarios']))
    ck("Sweden copper rate 0.52", r['rate'] == 0.52)
    r = classify(dict(dir='i', B=5770, S=5254, P0=50, V0=5300, tq=5, e0=7.77, r0=0, r1=-0.25, sh=0))
    ck("Sweden opium row 8 D", r['row'] == 8 and r['case'] == "D")
    ck("Sweden opium y", abs(r['y_est'] - 1870) <= 60, str(r['y_est']))
    r = classify(dict(dir='i', B=30183, S=31451, P0=20, V0=1600, tq=10, e0=3.377, r0=0, r1=0.5, sh=0))
    ck("Sweden fabric row 4 B", r['row'] == 4 and r['case'] == "B")

    print(f"TL_V2 OK {n[0]} checks")
    return n[0]


def selftest():
    return _selftest()


if __name__ == "__main__":
    selftest()
    sys.exit(0)
