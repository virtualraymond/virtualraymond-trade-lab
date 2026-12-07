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
import math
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


# ---------------------------------------------------------------------------
# S3 3.5.0 forecast v3: import growth toward a subvention (replaces y_est for imports when the change gives traders
# more per unit, D > 0).  Rules from the game files (Victoria 3 1.15.3), validated offline on the UK run with
# tools/tl_world_model.import_ceiling + tools/tl_forecast_check.py.  Demand is taken exactly as it is at decision time
# (owner decision 2026-12-05: no demand range, no buy-order history).
#   desirability D = revenue per unit x traded quantity + 100 x subvention - 25 x tariff        (00_ai.txt:1127, 1129)
#   a trade grows only while D >= 50                                                           (00_ai.txt:1119)
#   home market price offset 0.75 x clamp((buy - sell) / min(buy, sell), -1, 1)                (00_defines.txt:418-419)
#   world price = base x (1 + 0.75 x clamp((I - E) / min(I, E), -1, 1)) x (1 + 0.2 x monopoly share)  (00_defines.txt:418, 717)
#   hub import price = world price / (1 + 0.25 x relative advantage)                            (00_defines.txt:464)
#     -> k = world price / (base x wf(I, E)) is kept fixed, so the hub import price moves in proportion to wf; the monopoly
#        factor and the advantage cancel: rise per lot = pin x (wf(I + tq, E) / wf(I, E) - 1), wf = 1 + 0.75 x clamp(..) >= 0.25.
#        World imports I as read from the game already include its inherent demand.
#   hub full: a new lot must have D >= 2 x D of the trade it replaces (stickiness 2.0)           (00_ai.txt:1116)
#   speed: one adjustment per Trade Center level (= 10 capacity) per week                     (production_methods/11_private_infrastructure.txt:361)
# ---------------------------------------------------------------------------
FC_GROW = 50.0        # 00_ai.txt:1119 increase threshold of desirability
FC_SUBV = 100.0       # 00_ai.txt:1127 desirability per 1.0 subvention
FC_TARIFF = 25.0      # 00_ai.txt:1129 desirability per 1.0 tariff (subtracted)
FC_STICKY = 2.0       # 00_ai.txt:1116 a swap needs twice the desirability of the replaced trade
FC_NEWGOOD = 20.0     # S3 3.12.0 (review H02 / E2) 00_ai.txt:1128 AUTONOMOUS_TRADE_DESIRE_SUBVENTIONS_FACTOR_NEW_GOODS_MULT: the subvention term x 20
                      # for importing a good that does not exist in the market (read here as: no sell orders at all, S <= 0)
FC_OPP = 1000.0       # S3 3.13.1 (review H02 / E3; miss audit: the top cause) 00_ai.txt AUTONOMOUS_TRADE_DESIRE_OPPOSITE_MARKET_SHARE_FACTOR = -1000:
                      # desire changes by -1000 x the share of opposite-direction world trade coming from the country. Input fc['osh'] = the
                      # MARKET's share (market_goods_export_share for imports): exact for a one-country market, an upper bound in a customs union.
FC_SHORT = 300.0      # S3 3.12.0 (E4) 00_ai.txt:1131 AUTONOMOUS_TRADE_DESIRE_SHORTAGE_FACTOR: + 300 x the severity of the shortage penalty.
                      # The scale of the game's severity against market_goods_shortage_ratio (our sh) is NOT proven by the game files, so
                      # sev = min(sh, 1) is used and a card that needs the term is marked unsure (short_unsure).
FC_WEEKS = 13         # the card's horizon
FC_ROOM_MAX = 10000   # lots of room when the revenue does not fall with volume (slope <= 0) or falls very slowly; keeps the script numbers small
                      # (speed cap/10 x 13 is below it for any hub under 7,600 capacity)


def fc_slope(P0, tq, B, S, I, E, pin):
    """Fall of the import revenue per unit when one more lot (tq units) is imported:
    home price falls (sell orders + tq) plus the hub import price rises (world imports + tq, k and advantage fixed)."""
    home = BAND * P0 * (g(B, S) - g(B, S + tq))
    wf0 = 1.0 + BAND * g(I, E)
    wf1 = 1.0 + BAND * g(I + tq, E)
    return home + pin * ((wf1 - wf0) / wf0)


def fc_fall(P0, tq, B, S, I, E, pin, j):
    """review H04: fall of the import revenue per unit after j MORE lots (j x tq units) are imported, from the exact piecewise
    price curves: home price falls (sell orders + j tq) plus the hub import price rises (world imports + j tq, k and advantage fixed).
    Non-decreasing in j. fc_slope is its value at j = 1."""
    y = j * tq
    home = -dP(B, S, P0, y, 'i')
    world = dP(I, E, pin / (1.0 + BAND * g(I, E)), y, 'e') if pin > 0 else 0.0
    return home + world


def fc_room(d, P0, tq, B, S, I, E, pin, n):
    """review H04: lots taken, at most n. Lot j + 1 is taken while the desirability of that lot, d - tq R(j), is still >= 50, R(j) = fc_fall
    after j lots (the price curves are re-evaluated per lot count, not extrapolated from the first lot's slope: a flat first step no longer
    means a flat curve). R(j) never falls, so this is the first j (1..n) where d - tq R(j) < 50 (n when none), found by integer bisection."""
    if n < 1:
        return 0
    lo, hi = 0, n                       # lot lo is taken (the d >= 50 gate), hi is the sentinel (not taken or the cap)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if d - tq * fc_fall(P0, tq, B, S, I, E, pin, mid) >= FC_GROW:
            lo = mid
        else:
            hi = mid
    return hi


def fc_hub_table(trades):
    """trades: list of (id, hub, D) of the watched trades with volume > 0 (D = revenue x tq at the trade's best hub).
    Returns {hub: [lowest D, id of lowest, second lowest D, count, highest D, id of highest, second highest D]} built in list order (strict < / >
    keeps the first). S3 3.14.1: the three highest-side fields feed the replacement risk of a cut at a full hub (fc_strongest)."""
    t = {}
    for tid, hub, d in trades:
        e = t.setdefault(hub, [0.0, 0, 0.0, 0, 0.0, 0, 0.0])
        if e[3] == 0 or d > e[4]:
            if e[3] >= 1:
                e[6] = e[4]
            e[4], e[5] = d, tid
        elif e[3] == 1 or d > e[6]:
            e[6] = d
        if e[3] == 0 or d < e[0]:
            if e[3] >= 1:
                e[2] = e[0]
            e[0], e[1] = d, tid
        elif e[3] == 1 or d < e[2]:
            e[2] = d
        e[3] += 1
    return t


def fc_weakest(table, hub, myid):
    """Lowest D among the OTHER trades at the hub (None = no other trade known)."""
    e = table.get(hub)
    if e is None:
        return None
    if e[1] == myid:
        return e[2] if e[3] >= 2 else None
    return e[0] if e[3] >= 1 else None


def fc_strongest(table, hub, myid):
    """S3 3.14.1: highest D among the OTHER trades at the hub (None = no other trade known); the candidate's own trade is excluded"""
    e = table.get(hub)
    if e is None:
        return None
    if e[5] == myid:
        return e[6] if e[3] >= 2 else None
    return e[4] if e[3] >= 1 else None


def fc_envelope(fc, d):
    """S3 3.12.0 (review C06): most lots the hub can physically carry within FC_WEEKS weeks, whatever the shortage says:
    0 when the hub is unknown; else the speed limit, cut to the whole free capacity when there is any; a full hub only by a verified
    swap (another trade at the hub, and desirability d at least twice the weakest one)."""
    if not fc.get('hok'):
        return 0
    speed = math.floor(fc['cap'] / 10.0 * FC_WEEKS)
    free = fc['cap'] - fc['capu']
    if free >= 1:
        return min(speed, math.floor(free))
    w = fc.get('weak')
    if w is None or d < FC_STICKY * max(w, 0.0):
        return 0
    return min(speed, fc_swap_cap(fc))


def fc_swap_cap(fc):
    """S3 3.13.1 (review H03): a full hub frees at most its whole capacity less the candidate's own lots (fc['own'] = V0 / tq)"""
    return max(math.floor(fc['cap'] - fc.get('own', 0.0)), 0)


def fc_bonus(r1, S, osh=0.0):
    """desirability terms of the level itself: + 100 x subvention (x 20 for a good not in the market, E2), - 25 x tariff,
    S3 3.13.1: - 1000 x the opposite-direction world share (E3)"""
    m = FC_NEWGOOD if S <= 0 else 1.0
    return FC_SUBV * m * max(-r1, 0.0) - FC_TARIFF * max(r1, 0.0) - FC_OPP * max(osh or 0.0, 0.0)


def shortage_grows(d, fc, tq):
    """S3 3.12.0 shortage hint: would one more lot be imported at desirability d? (hub known, d >= 50, the hub can carry a lot).
    Returns (grows, why): why 3 no trade hub, 1 traders still lose money (d < 50), 2 no free trade capacity (full, no 2x swap), 0 grows."""
    if not fc.get('hok'):
        return False, 3
    if d < FC_GROW:
        return False, 1
    if fc_envelope(fc, d) < 1:
        return False, 2
    return True, 0


def forecast_v3(rev1, r1, P0, tq, B, S, fc):
    """Lots (whole traded-quantity steps) an import can gain within FC_WEEKS weeks after the change.
    rev1 trader revenue per unit after the change, r1 signed rate after the change (tariff +, subvention -).
    fc: I, E world imports / exports, pin hub import price now, hok hub known, cap / capu hub capacity / used, weak (None or
    lowest D of the other trades at the hub). Returns (lots, reason)."""
    tq = tq if tq and tq > 0 else 1.0
    d = rev1 * tq + fc_bonus(r1, S, fc.get('osh', 0.0))
    if d < FC_GROW:
        return 0, "desirability under 50"
    if not fc.get('hok'):
        return 0, "hub unknown"
    speed = math.floor(fc['cap'] / 10.0 * FC_WEEKS)
    cap = min(FC_ROOM_MAX, speed)
    free = fc['cap'] - fc['capu']
    if free >= 1:
        why = "free capacity"
        cap = min(cap, math.floor(free))
    else:
        w = fc.get('weak')
        if w is None or d < FC_STICKY * max(w, 0.0):
            return 0, "hub full"
        why = "hub full, swap allowed"
        cap = min(cap, fc_swap_cap(fc))
    # review H04: the room comes from the price curves lot by lot (was floor((d - 50) / tq / slope of the first lot) + 1)
    return fc_room(d, P0, tq, B, S, fc['I'], fc['E'], fc['pin'], cap), why


# ---------------------------------------------------------------------------
# S3 3.5.1 forecast v3 shrink: imports after a change that gives traders less per unit (toward tariff, or a smaller / no
# subvention).  Same sources as forecast_v3 above, plus:
#   keep line: a trade is kept while D >= 25, reduced below                                     (00_ai.txt:1118)
#   each lot removed raises the trader revenue per unit: the home price rises (sell orders - tq) and the hub import price
#   falls (world imports - tq, monopoly factor and advantage cancel as in fc_slope)
#   8 weeks without reduction after an increase (00_ai.txt:1117): NOT modelled (only shifts the first weeks; see the report)
# Conservative choice when a guard trips (world term unknown: min(I, E) <= tq or no hub price) or the slope is <= 0:
#   target a tariff or None (r1 >= 0): all lots lost  -> smaller tariff income (r1 > 0) and the larger home price rise (r1 = 0)
#   target still a subvention (r1 < 0): nothing lost  -> the smaller subsidy-bill saving (the bill is paid on what remains)
# ---------------------------------------------------------------------------
FC_KEEP = 25.0        # 00_ai.txt:1118 keep threshold of desirability
# S3 3.14.1 replacement risk (00_ai.txt:1116 AUTONOMOUS_TRADE_STICKYNESS = 2.0, "a new trade has to generate at least this many times more revenue to
# replace an older trade when trade capacity is fully used up"): a CUT (a change that lowers the desirability of an import that is traded now) at a FULL
# hub exposes the trade to replacement: if the strongest OTHER watched trade at the hub has D >= FC_STICKY x max(D after the cut, 0), the game may swap it
# in for lots of this trade. The risk enters the DOWNSIDE only (the low end yl of the range), never the central forecast: at most the hub speed
# (floor(capacity / 10 x 13) lots in 13 weeks, the same speed limit as growth) and never more lots than the trade has. See shrink_repl.


def fc_shrink_slope(P0, tq, B, S, I, E, pin):
    """Rise of the import revenue per unit when one lot (tq units) is removed. Returns (slope, world_known).
    Home: 0.75 P0 (g(B, S') - g(B, S)), S' = max(S - tq, 1). World: pin (1 - wf(I - tq, E) / wf(I, E)) when min(I, E) > tq and pin > 0."""
    home = BAND * P0 * (g(B, max(S - tq, 1.0)) - g(B, S))
    if min(I, E) > tq and pin > 0:
        wf0 = 1.0 + BAND * g(I, E)
        wf1 = 1.0 + BAND * g(I - tq, E)
        return home + pin * ((wf0 - wf1) / wf0), True
    return home, False


def fc_rise(P0, tq, B, S, I, E, pin, j, wok):
    """review H04: rise of the import revenue per unit after j lots (j x tq units) are removed, from the exact piecewise curves: home price rises
    (sell orders - j tq, clamped at 1 as in fc_shrink_slope), hub import price falls (world imports - j tq, floor 0; only when wok).
    Non-decreasing in j. fc_shrink_slope is its value at j = 1."""
    home = BAND * P0 * (g(B, max(S - j * tq, 1.0)) - g(B, S))
    if not wok:
        return home
    wf0 = 1.0 + BAND * g(I, E)
    wf1 = 1.0 + BAND * g(max(I - j * tq, 0.0), E)
    return home + pin * ((wf0 - wf1) / wf0)


def shrink_v3(rev1, r1, P0, tq, B, S, V0, fc):
    """Lots an import loses after the change. Returns (lost lots, all lost?, reason). lots now = V0 / tq (may be fractional).
    review H04: lots lost = the first j (1 .. lots now) where the desirability of the trade, d1 + tq x rise(j), is back at 25, found by integer
    bisection on the exact price curves (was ceil(gap / tq / slope of the first lot): a flat first step read as 'revenue never recovers')."""
    tq = tq if tq and tq > 0 else 1.0
    lots0 = V0 / tq
    bonus = shrink_d1(rev1, r1, fc)   # + subvention - tariff - E3 opposite share (S3 3.13.1) + E4 shortage term (S3 3.13.1, review H02: it keeps a trade too)
    d1 = rev1 * tq + bonus
    if d1 >= FC_KEEP:
        return 0, False, "keeps: desirability %.1f >= 25" % d1
    I, E, pin = fc['I'], fc['E'], fc['pin']
    wok = min(I, E) > tq and pin > 0
    m = math.floor(lots0)                      # whole lots that can be removed
    rm = fc_rise(P0, tq, B, S, I, E, pin, max(m, 1), wok)     # the whole recovery within the lots at stake: 0 = revenue never recovers
    if r1 < 0 and (rm <= 0 or not wok):
        return 0, False, "still subsidised, slope unknown: assume it keeps (smaller saving)"
    if rm <= 0:
        return lots0, True, "revenue does not recover: stops"
    lo, hi = 0, m + 1                          # lo: not back at 25 (d1 < 25), hi: sentinel (back at 25 or more lots than there are)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if d1 + tq * fc_rise(P0, tq, B, S, I, E, pin, mid, wok) >= FC_KEEP:
            hi = mid
        else:
            lo = mid
    if hi >= lots0:
        return lots0, True, "stops"
    return hi, False, "shrinks"


def shrink_d1(rev1, r1, fc):
    """desirability of the trade after the change (the d1 of shrink_v3): revenue x tq is added by the caller as rev1 x tq"""
    return FC_SUBV * max(-r1, 0.0) - FC_TARIFF * max(r1, 0.0) - FC_OPP * max(fc.get('osh', 0.0) or 0.0, 0.0) + FC_SHORT * fc.get('shv', 0.0)


def shrink_repl(rev1, r1, tq, V0, fc):
    """S3 3.14.1 replacement risk. Returns the volume change of the low end of the range (<= 0), or None when the rule does not apply.
    Applies to a cut of a traded import (the caller: classify shrink branch, D < 0, V0 >= tq / 2) when the hub is known and FULL (free capacity < 1) and the
    strongest other watched trade at the hub has D_s >= FC_STICKY x max(D after, 0). fc['strong'] None (no other trade, or a log line without it) = off.
    The trade can then be replaced lot by lot, at most the hub speed per 13 weeks and never more than it has: change = -min(V0, speed x tq)."""
    tq = tq if tq and tq > 0 else 1.0
    st = fc.get('strong')
    if st is None or not fc.get('hok') or fc['cap'] - fc['capu'] >= 1:
        return None
    d1 = rev1 * tq + shrink_d1(rev1, r1, fc)
    if st < FC_STICKY * max(d1, 0.0):
        return None
    speed = math.floor(fc['cap'] / 10.0 * FC_WEEKS)
    return -min(V0, speed * tq)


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
    fc = inp.get('fc')
    if fc is not None:   # S3 3.13.1: own lots (H03 swap cap) and the clamped shortage severity (shrink keeps with E4)
        fc = dict(fc, own=V0 / tq, shv=min(max(sh, 0.0), 1.0))
    if direction == 'i' and D > 0 and fc is not None:
        # S3 3.5.0 forecast v3 (imports toward subvention): whole lots within 13 weeks at today's demand
        lots, why = forecast_v3(e1, r1, P0, tq, B, S, fc)
        y = float(lots * tq)
        ex['fc_lots'], ex['fc_why'] = lots, why
        # S3 3.12.0 shortage hint: desirability with and without the shortage term E4; the envelope uses the one with it
        d0 = e1 * tq + fc_bonus(r1, S, fc.get('osh', 0.0))
        d1 = d0 + FC_SHORT * min(max(sh, 0.0), 1.0)
        ex['fc_env'] = fc_envelope(fc, d1) * tq
        if sh > 0:
            ex['sg1'], ex['sw1'] = shortage_grows(d1, fc, tq)
            ex['sg0'], _ = shortage_grows(d0, fc, tq)
    elif direction == 'i' and D < 0 and fc is not None and traded:
        # S3 3.5.1 forecast v3 shrink: keep line 25, lots lost until D is back at 25; all lost -> row 4, none -> row 6, else row 7
        lost, alll, why = shrink_v3(e1, r1, P0, tq, B, S, V0, fc)
        y = -V0 if alll else -float(lost * tq)
        ex['fc_lost'], ex['fc_all'], ex['fc_why'] = lost, alll, why
        ylr = shrink_repl(e1, r1, tq, V0, fc)      # S3 3.14.1: replacement risk at a full hub (downside only)
        if ylr is not None:
            ex['fc_repl_yl'] = ylr
    elif traded:
        # exports, changes toward tariff, and SELFCHK lines of builds before S3 3.5.0 (no fc inputs): v2 heading volume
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
    # row 4 (shrink v3: all lots lost; else the old test traders lose money)
    alive = (not ex['fc_all']) if 'fc_all' in ex else e1 > 0
    if traded and not alive:
        return _fmt(out("B", 4, central=0.0, lo=0.0, hi=V0))
    # row 5
    if traded and alive and sh > 0:
        return _fmt(out("C", 5, central=V0, lo=V0, hi=V0 + max(0.5 * B - S, 0.0) + tq))
    if traded and alive and sh == 0:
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
    # row 9 (S3 3.12.0: not when the shortage term makes the game start the import: then row 10)
    if (not traded) and e1 <= 0 and not ex.get('sg1'):
        return _fmt(out("A0", 9, central=0.0, lo=0.0, hi=0.0, rate=0.01))
    # row 10
    if (not traded) and (e1 > 0 or ex.get('sg1')):
        rate = e1_rate_band(e1 / P0)
        d = out("E", 10, central=None, lo=0.0, hi=2 * y, rate=rate,
                scenarios=(0.0, float(y), float(2 * y)))
        return _fmt(d, e1=e1, rate=rate)
    # row 11
    return _fmt(out("cannot_say", 11, reason="no row matched"))


# ---------------------------------------------------------------------------
# Stage B part 2: money math, verdicts, reasons, the "country as a whole" line W
# (plan sections 4.5 to 4.8 and 8.4).  The in-game script (tools/tl_v2_ir.py) mirrors this exactly.
# ---------------------------------------------------------------------------
SHORT_WHY = {1: "traders still lose money", 2: "no free trade capacity", 3: "no trade hub", 4: "the law doesn't allow it"}
SH_GROW = (0.2, 0.35, 0.5, 4.55)          # share of the heading volume reached at weeks 1, 7, 13 and the sum over weeks 1..13
SH_STOP = (0.08333, 0.58333, 1.0, 7.5)    # case B: linear to zero over 12 weeks (sum over weeks 1..13 = 7.5)
P_ASSUMED = (0.6, 0.8, 1.0)               # assumed pass-through: low, central, high (labelled "assumed, not measured yet")
P_DOWNSIDE = 0.25                         # downside when the change lowers the home price
SIMPSON = 2.16667                         # 13/6: the sum over weeks 1..13 of a smooth weekly price change, from weeks 1, 7, 13
G_PAD = 0.1                               # government use plus or minus 10 %
SIZE_MAX = 2000000.0                      # script guard: B, V0 or home production above this -> cannot say (fixed-point headroom)
E_BASE = 0.125                            # traders act from 12.5 % of the base price per unit

# verdict ranks (vr) and reason codes (R); R 51..54 = a card exists
V_SAVES, V_EXPERIMENT, V_STRATEGIC, V_TRAP = 5, 4, 3, 2
VERDICT_NAME = {5: "Saves money now", 4: "Worth an experiment", 3: "Costs money, strategic", 2: "Trap", 0: "No"}
CARD_CODE = {5: 51, 4: 52, 3: 53, 2: 54}
REASON = {
    11: "The game does not let you move toward more trade right now (law, treaty or waiting time).",
    12: "Traders would still lose money, so no trade would start.",
    13: "Nothing would change in how much is traded.",
    14: "It does not pay for itself inside the range I expect, and it is not needed for a shortage or for building.",
    15: "It does not fit inside your experiment budget.",
    16: "Better changes are ahead of it; only the best few are shown.",
    17: "The other direction of this good has a better card.",
    22: "The gain is too small to matter.",
    25: "There is a shortage, so I cannot say how much trade would drop. I will not advise it.",
    26: "In a bad case this would lose money, so I do not advise it.",
    32: "I have no trader information for this good yet.",
    33: "I cannot say: the price does not follow the usual rule.",
    34: "I cannot say: a trade exists although traders seem to lose.",
    35: "I cannot say what this would do.",
    36: "Advice for this good is muted.",
    37: "Advice on exports is switched off.",
    38: "You changed the level this week. I will check again next week.",
    27: "It would cost the country more than it gains (Net below 0).",
    28: "Even maximum subsidies would not bring more imports.",
    29: "I cannot tell how much trade would change, so I will not advise it.",   # S3 3.12.2
}


def pass_through(samples):
    """Measured pass-through from the last 4 SPRICE samples (values 0.25..1, None = not measured).
    Stable = 4 samples whose spread is at most 0.2.  Returns (p, measured_flag)."""
    s = [x for x in samples if x is not None][-4:]
    if len(s) == 4 and max(s) - min(s) <= 0.2 + 1e-9:
        return sum(s) / 4.0, True
    return None, False


def p_range(pm):
    """(low, central, high) pass-through. S3 3.12.0 (review C05): always the assumed 0.6 / 0.8 / 1.0. The old "measured" value was a ratio
    of price levels, not of changes, so it is ignored (pm stays in the inputs for old log lines)."""
    return P_ASSUMED


def trend_per_week(ring, tq, V0):
    """4-week trend of the volume ring [now, 1 week ago, 2, 3]: steady = all three steps share one sign and none is zero.
    Capped at one trade step per week; never so negative that volume reaches zero inside 13 weeks."""
    if ring is None or len(ring) < 4 or any(x is None for x in ring):
        return 0.0
    d = [ring[0] - ring[1], ring[1] - ring[2], ring[2] - ring[3]]
    if not (all(x > 0 for x in d) or all(x < 0 for x in d)):
        return 0.0
    t = (ring[0] - ring[3]) / 3.0
    t = max(min(t, tq), -tq)
    return max(t, -V0 / 13.0)


def _price_up(direction, D):
    """True when the change raises the home price."""
    return D < 0 if direction == 'i' else D > 0


def _dpx(B, S, P0, y, direction):
    """Home price change after a volume change y (volume never below zero)."""
    return dP(B, S, P0, y, direction)


def downside_points(d, B, S, P0, z0, yl, yh, u1, K):
    """S3 3.12.0 (C04): volume changes strictly inside (min(yl, yh), max(yl, yh)) where the weekly result u1 x ys - K x dP(z0 + ys) can be
    lower than at both ends: the kinks of g (the moving side at half, equal to and twice the other side) and, for exports on the part where
    g = 1 - S / B (convex in B), the stationary point B = sqrt(K x 0.75 P0 x S / u1). Imports: g is concave or linear between kinks."""
    lo, hi = min(yl, yh), max(yl, yh)
    if hi - lo <= 0:
        return []
    if d == 'i':
        base, other = S, B
    else:
        base, other = B, S
    pts = [0.5 * other - base - z0, other - base - z0, 2 * other - base - z0]
    if d == 'e' and u1 > 0 and K > 0 and S > 0:
        bs = math.sqrt(K * BAND * P0 * S / u1)
        if 0.5 * S < bs < S:
            pts.append(bs - B - z0)
    return [y for y in pts if lo < y < hi]


def money_candidate(c, r1, cl):
    """Money numbers of one candidate whose classification is cl (the dict from classify()).
    c: dict with dir,P0,B,S,V0,tq,r0,sh,G,Gc,Q (home production),k,pm,tr,mat.
    Returns dict with the central scenario volumes, N numbers, verdict, W parts."""
    d = c['dir']
    P0, B, S, V0 = c['P0'], c['B'], c['S'], c['V0']
    r0 = c['r0']
    tq = cl.get('tq_used', 1.0)
    G = c.get('G', 0.0)
    k = c.get('k', 1.0)
    row = cl['row']
    D = cl['D']
    rev = r1 > r0
    c1 = k if r1 > 0 else 1.0
    c0 = k if r0 > 0 else 1.0
    u1 = c1 * r1 * P0
    u0 = c0 * r0 * P0
    out = dict(row=row, rev=rev, u1=u1, u0=u0)
    # scenario volume changes (lo, central, high) and the time path
    y = cl.get('y_est', 0.0)
    kind = 'grow'
    if row == 4:
        yl, yc, yh, kind = -V0, -V0, 0.0, 'stop'
    elif row == 5:
        yl, yc, yh = 0.0, 0.0, max(0.5 * B - S, 0.0) + tq
        if 'fc_env' in cl:
            yh = min(yh, cl['fc_env'])      # S3 3.12.0 (C06): no more than the hub can carry
    elif row == 7:
        yl, yc, yh = max(2 * y, -V0), y, 0.5 * y
    elif row == 8:
        yl, yc, yh = 0.0, y, 1.5 * y
    elif row == 10:
        gap = max(0.5 * B - S, 0.0) + tq
        if 'fc_env' in cl:
            gap = min(gap, cl['fc_env'])    # S3 3.12.0 (C06): the shortage gap only as far as the hub can carry
        s1 = gap if c['sh'] > 0 else y
        s1 = max(s1, 0.0)
        yl, yc, yh = 0.0, s1, 2 * s1
    else:
        yl = yc = yh = 0.0
    repl = 0
    if row in (6, 7) and 'fc_repl_yl' in cl and cl['fc_repl_yl'] < yl:    # S3 3.14.1: the trade can be replaced at a full hub: the low end loses lots
        yl, repl = cl['fc_repl_yl'], 1
    out['repl'] = repl
    tr = c.get('tr', 0.0)
    if row in (4, 7):
        tr = 0.0
    sh = SH_STOP if kind == 'stop' else SH_GROW
    # without-forecast price changes at weeks 1, 7, 13
    b = (tr * 1, tr * 7, tr * 13)
    dpb = tuple(_dpx(B, S, P0, x, d) if tr != 0 else 0.0 for x in b)
    base13 = 13 * V0 + 91 * tr
    pl, pc, ph = p_range(c.get('pm'))
    G_lo, G_hi = G * (1 - G_PAD), G * (1 + G_PAD)

    def scen(ys):
        """13-week T sum, price sum (Simpson over weeks 1, 7, 13), steady T and steady price change for a final volume change ys"""
        if ys == 0:
            sT = u1 * base13 - u0 * base13
            return sT, 0.0, u1 * (V0 + 13 * tr) - u0 * (V0 + 13 * tr), 0.0
        f1 = _dpx(B, S, P0, b[0] + ys * sh[0], d) - dpb[0]
        f7 = _dpx(B, S, P0, b[1] + ys * sh[1], d) - dpb[1]
        f13 = _dpx(B, S, P0, b[2] + ys * sh[2], d) - dpb[2]
        sP = SIMPSON * (f1 + 4 * f7 + f13)
        sT = u1 * (base13 + ys * sh[3]) - u0 * base13
        st = u1 * (V0 + 13 * tr + ys) - u0 * (V0 + 13 * tr)
        dps = _dpx(B, S, P0, 13 * tr + ys, d) - dpb[2]
        return sT, sP, st, dps

    sc = {}
    for nm, ys in (('lo', yl), ('c', yc), ('hi', yh)):
        sc[nm] = scen(ys)
    # totals: central p and G, and the lowest over p in {pl, ph} and G in {0.9G, 1.1G}
    Tc, Tlow = {}, {}
    for nm in ('lo', 'c', 'hi'):
        sT, sP = sc[nm][0], sc[nm][1]
        Tc[nm] = sT - G * pc * sP
        Tlow[nm] = sT - (G_hi * ph if sP > 0 else G_lo * pl) * sP
    Tmin = min(Tlow.values())
    lo_, hi_ = Tc['lo'], Tc['hi']
    inside = (min(lo_, hi_) < 0 < max(lo_, hi_))
    Imm = (u1 - u0) * V0
    # downside per week
    up = _price_up(d, D)
    if up:
        pdn, Gdn = 1.0, G_hi
    else:
        pdn, Gdn = P_DOWNSIDE, G
    far = []
    for nm in ('lo', 'hi'):
        far.append(sc[nm][2] - Gdn * pdn * sc[nm][3])
    # S3 3.12.0 (review C04): the weekly result is not linear in the volume change; check every kink of the price curve inside the range
    # and (exports, where the curve is convex) the interior minimum, so the reported downside is the worst point of the whole range
    for ys in downside_points(d, B, S, P0, b[2], yl, yh, u1, Gdn * pdn):
        st = u1 * (V0 + 13 * tr + ys) - u0 * (V0 + 13 * tr)
        far.append(st - Gdn * pdn * (_dpx(B, S, P0, b[2] + ys, d) - dpb[2]))
    Dn = min([Imm] + far)
    # settled weekly number and the country line (central scenario)
    st_c, dps_c = sc['c'][2], sc['c'][3]
    Sett = st_c - G * pc * dps_c
    B1 = B + yc if d == 'e' else B
    buyers = -dps_c * B1
    producers = dps_c * c.get('Q', 0.0)
    treasury = st_c
    out.update(yl=yl, yc=yc, yh=yh, kind=kind, Imm=Imm, Tc=Tc['c'], Tc_lo=Tc['lo'], Tc_hi=Tc['hi'], Tmin=Tmin,
               inside=inside, Dn=Dn, cost=max(-Dn, 0.0), Sett=Sett, buyers=buyers, producers=producers, treasury=treasury,
               W=buyers + producers + treasury, dps=dps_c, sh=sh, p_assumed=True)
    # S3 3.14.2 Wlo (display / log / tracking only, never a decision): the card's Net (the same W = buyers + producers + treasury) at the LOW end of the
    # range, for a row 6 (volume holds) card whose low end the replacement rule lowered (repl = 1): what the week looks like if the lots do get pushed out.
    # Same pieces as W, evaluated at the low-end volume change yl: its steady price change scen(yl) dps, treasury = its steady weekly money.
    out['Wlo'] = None
    if row == 6 and repl == 1:
        st_l, dps_l = sc['lo'][2], sc['lo'][3]
        B1l = B + yl if d == 'e' else B
        out['Wlo_buyers'] = -dps_l * B1l
        out['Wlo_producers'] = dps_l * c.get('Q', 0.0)
        out['Wlo_treasury'] = st_l
        out['Wlo'] = out['Wlo_buyers'] + out['Wlo_producers'] + out['Wlo_treasury']
    # ---- verdict ----
    mat = c['mat']
    vr, reason = 0, 0
    if row in (0, 2, 3, 11):
        reason = {0: 32, 2: 33, 3: 34, 11: 35}[row]
    elif row == 9:
        reason = 12
    else:
        saves = (row in (4, 6, 7, 8)) and Imm >= mat and Tmin >= 0 and Dn >= 0
        if saves:
            vr = V_SAVES
        elif rev:
            if row in (5, 10):
                reason = 25 if c['sh'] > 0 else 29    # S3 3.12.2 (Japan bug B2): 25 names a shortage; with none, 29
            elif Imm < mat:
                reason = 22
            elif Tc['c'] < 0:
                vr = V_TRAP
            else:
                reason = 26
        else:
            if row == 6 or (row == 10 and yc <= 0):
                reason = 13
            elif Tc['c'] >= 0 or inside:
                vr = V_EXPERIMENT
            elif c['sh'] > 0 or c.get('Gc', 0.0) > 0:
                vr = V_STRATEGIC
            else:
                reason = 14
    out['vr'] = vr
    out['reason'] = reason
    out['key'] = out['W'] if vr == V_STRATEGIC else Tc['c']
    # S3 3.15.0 (two labels, owner Dec 7 2026): Wl = the card's Net at the low end of the volume range (the same three parts as W at yl), never above W;
    # it decides "Good for the country" (Wl >= 0) against "Probably good" (Wl < 0). opt = the candidate is an option for the W ranking:
    # it has money numbers and is not a move toward tariffs whose trade change cannot be told (rows 5 / 10 toward tariffs: reasons 25 / 29).
    st_l, dps_l = sc['lo'][2], sc['lo'][3]
    B1l = B + yl if d == 'e' else B
    out['Wl'] = min(out['W'], -dps_l * B1l + dps_l * c.get('Q', 0.0) + st_l)
    out['opt'] = row in (4, 5, 6, 7, 8, 10) and not (rev and row in (5, 10))
    return out


# S3 3.15.0 labels: treasury 1 Saves money / 2 About even / 3 Costs money; country 1 Good / 2 Probably good / 3 About even / 4 Bad
T_LABEL = {1: "Saves money", 2: "About even", 3: "Costs money"}
C_LABEL = {1: "Good for the country", 2: "Probably good", 3: "About even", 4: "Bad for the country"}
WL_ZERO = -1.0          # "Wl >= 0" with one money unit of slack: Wl is often exactly 0 (the low end is "trade does not start"), the script sits a few 1e-4 off
FLOOR_MAX = 1000.0      # floor = min(1,000, 1 % of weekly income) a week (owner card Dec 7 2026), at least 1


def floor_of(income):
    if income is None:
        return FLOOR_MAX
    return max(1.0, min(FLOOR_MAX, 0.01 * income))


def labels(T, W, Wl, f):
    lt = 1 if T >= f else (3 if T <= -f else 2)
    if W >= f:
        lc = 1 if Wl >= WL_ZERO else 2
    elif W <= -f:
        lc = 4
    else:
        lc = 3
    return lt, lc


def qualifies(m, f):
    """a shown option needs a positive label (W >= f or T >= f) and must not be Bad for the country"""
    return (m['W'] >= f or m['Sett'] >= f) and m['W'] > -f


def import_valid_mask(valid, L, raise_on):
    """S3 3.5.1 (generate.py v2_glue mirrors it on the vl digits): with "Suggest raising tariffs" off, a tariff level (0, 1, 2) below the
    current import level is not a candidate, so the best card is chosen among the levels the player wants to see. Display rule (b)
    in v2_ui_import stays as a safety net and should never fire."""
    return [v and (raise_on or l >= 3 or l >= L) for l, v in enumerate(valid)]


def evaluate_good(inp):
    """One good, one direction: walk every other valid level, keep the best card (or the one reason).
    inp: dir,P0,mp,B,S,V0,tq,L,rates[7],valid[7],e0,sh,G,Gc,Q,k,pm,tr,mat,muted, optional bud (weekly experiment budget).
    Returns dict(R, best, opt_a, opt_b, reason_raise, reason_reduce, cands)."""
    P0, B, S = inp['P0'], inp['B'], inp['S']
    L = inp['L']
    res = dict(R=0, best=None, opt_a=None, opt_b=None, cands={})
    if inp.get('muted'):
        res['R'] = 36
        return res
    if inp.get('chg'):
        res['R'] = 38
        return res
    if inp.get('e0') is None:
        res['R'] = 32
        # S3 3.12.2 (Japan bug B3): with no trade hub at all, an import in shortage says so (shortage hint reason 3)
        res['short_none'] = 3 if (inp['dir'] == 'i' and inp['sh'] > 0 and inp.get('nohub')) else 0
        return res
    if inp['B'] > SIZE_MAX or inp['V0'] > SIZE_MAX or inp.get('Q', 0.0) > SIZE_MAX:
        res['R'] = 35          # numbers too large for the script's fixed-point arithmetic
        return res
    if inp['dir'] == 'e' and inp.get('xoff'):
        res['R'] = 37
        return res
    mp = inp.get('mp')
    pdo = (mp / P0 - 1.0) if mp is not None else None
    off = pdo is not None and abs(pdo - BAND * g(B, S)) > 0.03
    best = None
    oa = ob = None
    rz = {'raise': 0, 'reduce': 0}
    rz_short = [0]
    anyvalid = {'raise': False, 'reduce': False}
    r0 = inp['rates'][L]
    for l in range(7):
        if l == L or not inp['valid'][l]:
            continue
        r1 = inp['rates'][l]
        grp = 'raise' if r1 < r0 else 'reduce'
        # S3 3.14.6 HARD RULE (owner): an import in shortage never moves toward tariffs or less subsidy (r1 > r0). With the price at the cap
        # _dpx sees no buyer loss, so the cut looks free although the good is short. Blocked levels are not candidates; reason 25.
        if inp['dir'] == 'i' and inp['sh'] > 0 and r1 > r0:
            anyvalid['reduce'] = True
            rz['reduce'] = max(rz['reduce'], 25)
            res['sh_block'] = res.get('sh_block', 0) + 1
            continue
        ci = dict(inp)
        ci['r0'] = r0
        cl = classify(dict(dir=inp['dir'], P0=P0, B=B, S=S, V0=inp['V0'], tq=inp['tq'], r0=r0, r1=r1,
                           e0=inp['e0'], sh=inp['sh'], price_off_formula=off, fc=inp.get('fc')))
        if cl['row'] == 1:
            continue          # same rate as now: not a candidate
        anyvalid[grp] = True
        cl['tq_used'] = inp['tq'] if inp.get('tq') and inp['tq'] > 0 else 1.0
        m = money_candidate(ci, r1, cl)
        m.update(level=l, r1=r1, e1=cl['e1'], D=cl['D'], rate=cl.get('rate'), case=cl['case'], label=cl.get('label'),
                 y_est=cl.get('y_est'), traded=cl['traded'])
        # S3 3.12.0 shortage hint (owner Dec 5 2026): an import in shortage gets a card for the cheapest subvention step that brings imports;
        # it is always shown (tag FOR A SHORTAGE, honest Net, never taken by auto). A step that brings nothing is reason 28.
        shortmode = inp['dir'] == 'i' and inp['sh'] > 0 and inp.get('fc') is not None
        m['short'] = 0
        if shortmode and grp == 'raise':
            if 'sg1' in cl:
                rz_short[0] = cl['sw1'] if not cl['sg1'] else rz_short[0]
            if cl['row'] in (5, 10) and cl.get('sg1'):
                m['vr'], m['reason'], m['short'], m['key'] = V_STRATEGIC, 0, 1, m['W']
                m['short_unsure'] = 0 if cl.get('sg0') else 1
            elif cl['row'] in (5, 10):
                m['vr'], m['reason'] = 0, 28
        # S3 3.15.0: the old verdict (vr, reason) stays in the record for the logs; the choice uses the option flag and W / Sett.
        # In shortage mode the steps toward more trade are shortage cards or reason 28 (never options).
        if shortmode and grp == 'raise':
            m['opt'] = False
        res['cands'][l] = m
        if m['short']:
            if best is None or r1 > best['r1']:    # the cheapest shortage step wins over every other card
                best = m
        elif not m['opt']:
            if m['reason'] > rz[grp]:
                rz[grp] = m['reason']
    res.update(best=best, reason_raise=rz['raise'], reason_reduce=rz['reduce'], any_raise=anyvalid['raise'],
               any_reduce=anyvalid['reduce'])
    # S3 3.12.0 shortage hint: why no shortage card (the most subsidised step's reason; 4 = no step toward more trade allowed)
    res['short_none'] = 0
    if inp['dir'] == 'i' and inp['sh'] > 0 and inp.get('fc') is not None and (best is None or not best['short']):
        res['short_none'] = rz_short[0] if anyvalid['raise'] else 4
    # S3 3.15.0 (owner Dec 7 2026): rank the options by Net W. Near ties inside the floor go to the treasury: N = the options whose W is within the floor
    # of the best W; B = the best treasury (Sett) in N (then W, then the lower level index). A = the best treasury of all options.
    # Trade-off card (R 55): B qualifies, A is another level that saves money (T >= f), beats B's treasury by >= f, and B beats A's W by >= f.
    # Clean card (R 51): B if it qualifies (a positive label and not Bad for the country), else A if A qualifies. Otherwise no card:
    # 27 every option is Bad for the country, 22 too small to matter, 14 does not pay for itself.
    f = inp.get('flr')
    if f is None:
        f = inp['mat']
    res['flr'] = f
    res['opt_t'] = None
    opts = [res['cands'][l] for l in sorted(res['cands']) if res['cands'][l].get('opt') and not res['cands'][l]['short']]
    if best is not None:            # a shortage card
        best['lt'], best['lc'] = labels(best['Sett'], best['W'], best['Wl'], f)
        res['R'] = 53
    elif opts:
        def better(a, b, k1, k2):
            return b is None or a[k1] > b[k1] or (a[k1] == b[k1] and a[k2] > b[k2])
        wtop = None
        for o in opts:
            if better(o, wtop, 'W', 'Sett'):
                wtop = o
        B_, A_ = None, None
        for o in opts:
            if o['W'] >= wtop['W'] - f and better(o, B_, 'Sett', 'W'):
                B_ = o
            if better(o, A_, 'Sett', 'W'):
                A_ = o
        res['wtop'] = wtop['level']
        for o in (B_, A_):
            o['lt'], o['lc'] = labels(o['Sett'], o['W'], o['Wl'], f)
        if qualifies(B_, f):
            best = B_
            if A_ is not B_ and A_['Sett'] >= f and A_['Sett'] - B_['Sett'] >= f and B_['W'] - A_['W'] >= f:
                res['opt_t'] = A_
                res['R'] = 55
            else:
                res['R'] = 51
        elif qualifies(A_, f):
            best = A_
            res['R'] = 51
        else:
            if wtop['W'] <= -f:
                res['R'] = 27
            elif abs(B_['Sett']) < f and abs(B_['W']) < f:
                res['R'] = 13 if (B_['row'] == 6 or (B_['row'] == 10 and B_['yc'] <= 0)) else 22   # nothing would change / too small to matter
            else:
                res['R'] = 14
        res['best'] = best
    else:
        if anyvalid['raise']:
            res['R'] = rz['raise'] or 13
        elif anyvalid['reduce']:
            res['R'] = rz['reduce'] or 22
        else:
            res['R'] = 11
    return res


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

    # ---- Stage B part 2: money math / verdicts (plan 4.5-4.8, 8.x) ----
    RT = [0.5, 0.25, 0.1, 0.0, -0.1, -0.25, -0.5]

    def ev(**kw):
        base = dict(dir='i', P0=40.0, mp=None, B=14364.0, S=9337.0, V0=0.0, tq=5.0, L=3, rates=RT, valid=[True] * 7, e0=-0.196, sh=0.0,
                    G=0.0, Gc=0.0, Q=1000.0, k=1.0, pm=None, tr=0.0, mat=1.0)
        base.update(kw)
        return evaluate_good(base)

    # named regressions from the Sweden logs (never a "Saves money now" for the subvention cases)
    for nm, kw in (("copper high subvention", dict(P0=40.0, B=14364, S=9337, V0=0.0, e0=-0.196, G=300.0)),
                   ("copper max subvention", dict(P0=40.0, B=14364, S=9337, V0=0.0, e0=-0.196, G=2000.0)),
                   ("opium subvention", dict(P0=50.0, B=5770, S=5254, V0=5300.0, e0=7.77, G=0.0)),
                   ("opium subvention, big G", dict(P0=50.0, B=5770, S=5254, V0=5300.0, e0=7.77, G=4000.0))):
        r = ev(**kw)
        for l, m in r['cands'].items():
            ck(nm + " never Saves at level %d" % l, m['vr'] != V_SAVES or (m['Tmin'] >= 0 and m['Dn'] >= 0 and m['Imm'] >= 1.0), str(m['vr']))
    r = ev(P0=20.0, B=30183, S=31451, V0=1600.0, tq=10.0, e0=3.377, G=0.0)
    ck("fabric max tariff is case B (row 4)", r['cands'][0]['row'] == 4, str(r['cands'][0]['row']))
    ck("fabric max tariff: no Saves when volume stops and the tariff is a raise", r['cands'][0]['vr'] != V_SAVES or r['cands'][0]['Tmin'] >= 0)
    # a good with no information: reason 32; muted: 36; changed this week: 38; export advice off: 37; huge numbers: 35
    ck("no trader info -> 32", ev(e0=None)['R'] == 32)
    ck("muted -> 36", ev(muted=True)['R'] == 36)
    ck("changed this week -> 38", ev(chg=True)['R'] == 38)
    ck("export advice off -> 37", ev(dir='e', xoff=True)['R'] == 37)
    ck("huge B -> 35", ev(B=5e6)['R'] == 35)
    ck("no valid level -> 11", ev(valid=[False] * 7)['R'] == 11)
    ck("zero volume and zero price do not crash", ev(V0=0.0, P0=0.0001)['R'] > 0)

    # property test: the verdict rules hold for every random input, W never changes the verdict, measured p only widens/narrows the range
    rng2 = random.Random(2026)
    counts = {}
    for _ in range(4000):
        inp = dict(dir=rng2.choice('ie'), P0=float(rng2.choice([10, 20, 30, 40, 50, 75, 100])), B=rng2.uniform(300, 60000), V0=rng2.choice([0.0, rng2.uniform(0, 12000)]),
                   tq=rng2.choice([1.0, 2.0, 5.0, 10.0]), L=rng2.randrange(7), rates=RT, valid=[rng2.random() < 0.85 for _ in range(7)],
                   e0=rng2.choice([None, rng2.uniform(-12, 14)]), sh=rng2.choice([0.0, rng2.uniform(0, 4)]), G=rng2.choice([0.0, rng2.uniform(0, 3000)]),
                   Gc=rng2.choice([0.0, rng2.uniform(0, 50)]), Q=rng2.uniform(0, 4000), k=rng2.choice([1.0, 0.7, 0.4]),
                   pm=rng2.choice([None, rng2.uniform(0.25, 1.0)]), tr=0.0, mat=rng2.choice([1.0, 25.0, 760.0]))
        inp['S'] = inp['B'] * rng2.uniform(0.25, 2.6)
        inp['mp'] = None
        r = evaluate_good(inp)
        ck("R is a known code", r['R'] in REASON or r['R'] in (51, 53, 55), str(r['R']))
        counts[r['R']] = counts.get(r['R'], 0) + 1
        b = r['best']
        f = r.get('flr', inp['mat'])
        if r['R'] in (51, 55):
            # S3 3.15.0 rules: the shown option qualifies, is the best treasury among the options within the floor of the best W (or option A),
            # the labels follow the floor, a trade-off has both gaps and option A saves money
            opts = [m for m in r['cands'].values() if m.get('opt') and not m['short']]
            ck("shown option qualifies", qualifies(b, f), str((b['W'], b['Sett'], f)))
            ck("shown option is an option", b.get('opt') and not b['short'])
            wtop = max(m['W'] for m in opts)
            A = max(opts, key=lambda m: (m['Sett'], m['W'], -m['level']))
            nb = max([m for m in opts if m['W'] >= wtop - f], key=lambda m: (m['Sett'], m['W'], -m['level']))
            ck("shown = near-tie best, else option A", b is nb or (b is A and not qualifies(nb, f)))
            ck("labels follow the floor", (b['lt'], b['lc']) == labels(b['Sett'], b['W'], b['Wl'], f))
            ck("Wl never above W", b['Wl'] <= b['W'] + 1e-9)
            if r['R'] == 55:
                a = r['opt_t']
                ck("trade-off gaps", a is not b and a['Sett'] >= f and a['Sett'] - b['Sett'] >= f and b['W'] - a['W'] >= f)
            else:
                ck("no trade-off when the gaps are small", not (A is not b and A['Sett'] >= f and A['Sett'] - b['Sett'] >= f and b['W'] - A['W'] >= f and b is nb))
            ck("never Bad for the country", b['lc'] != 4)
            ck("W is the sum of its three parts", abs(b['W'] - (b['buyers'] + b['producers'] + b['treasury'])) < 1e-6 * (1 + abs(b['W'])))
        elif r['R'] in (27, 22, 14) and r.get('wtop') is not None:
            opts = [m for m in r['cands'].values() if m.get('opt') and not m['short']]
            ck("no shown option qualifies", not any(qualifies(m, f) and (m['W'] >= max(o['W'] for o in opts) - f or m is max(opts, key=lambda m: (m['Sett'], m['W'], -m['level']))) for m in opts))
    ck("property test covers cards and reasons", 51 in counts and 55 in counts and len(counts) >= 6, str(counts))

    # ---- S3 3.5.0 forecast v3 ----
    FC = dict(I=1000.0, E=1000.0, pin=40.0, hok=1, cap=200.0, capu=150.0, weak=None)
    f3 = lambda rev1, r1=-0.25, P0=40.0, tq=5.0, B=10000.0, S=10000.0, **kw: forecast_v3(rev1, r1, P0, tq, B, S, dict(FC, **kw))[0]
    ck("v3 under 50: no growth", f3(4.0, r1=0.0) == 0)                       # D = 20
    ck("v3 subvention bonus counts", f3(4.0, r1=-0.5) > 0)                   # D = 20 + 50 = 70
    ck("v3 tariff malus counts", f3(10.4, r1=0.1) == 0 and f3(10.6, r1=0.1) > 0)   # D = 52 - 2.5 = 49.5 no; 53 - 2.5 = 50.5 grows
    ck("v3 D exactly 50 gives one lot", f3(10.0, r1=0.0) == 1)
    ck("v3 hub unknown", f3(30.0, hok=0) == 0)
    ck("v3 free capacity limits", f3(300.0, r1=-0.5, capu=197.0) == 3)
    ck("v3 fractional free capacity = hub full", f3(300.0, capu=199.5) == 0)
    ck("v3 hub full, no other trade", f3(300.0, capu=200.0) == 0)
    ck("v3 hub full, weak trade allows swap", f3(300.0, capu=200.0, weak=100.0) > 0)
    ck("v3 hub full, strong trade blocks", f3(30.0, r1=0.0, capu=200.0, weak=100.0) == 0)   # D 150 < 200
    ck("v3 negative weakest counts as 0", f3(30.0, r1=0.0, capu=200.0, weak=-40.0) > 0)
    ck("v3 speed = cap/10 per week", f3(1e4, r1=0.0, cap=20.0, capu=0.0, E=0.0, B=0.0) == 20)   # flat prices -> room max, speed 26, free 20
    ck("v3 no capacity", f3(300.0, cap=0.0, capu=0.0) == 0)
    ck("v3 slope flat -> speed limit", f3(300.0, B=100.0, S=10.0, I=10.0, E=0.0, cap=30.0, capu=0.0) == 30)
    ck("v3 tiny tq", f3(5e6, tq=0.00001, r1=0.0) >= 0)
    ck("v3 pin near the advantage pole", f3(300.0, pin=40.0 / (1 + 0.25 * -3.9)) >= 1)
    # review H04: the review's example (zero first slope: the next lot sits on a plateau, later lots leave it) takes 14 lots, not 100
    ck("v3 H04 review example: 14 lots", forecast_v3(10.0, -0.25, 40.0, 5.0, 1000.0, 2010.0, dict(I=480.0, E=1000.0, pin=10.0, hok=1, cap=100.0, capu=0.0, weak=None))[0] == 14)
    ck("v3 H04 fc_fall(1) = the one-lot slope", abs(fc_fall(40, 5, 10000, 10000, 1000, 1000, 40, 1) - fc_slope(40, 5, 10000, 10000, 1000, 1000, 40)) < 1e-9)
    ck("v3 slope value", abs(fc_slope(40, 5, 10000, 10000, 1000, 1000, 40) - (0.75 * 40 * (0 - g(10000, 10005)) + 40 * 0.75 * g(1005, 1000))) < 1e-9)
    # room arithmetic against a step-by-step walk of the revenue
    for _ in range(3000):
        P0 = rng.choice([10.0, 20.0, 40.0, 75.0]); tq = rng.choice([1.0, 5.0, 10.0, 12.0])
        B = rng.uniform(100, 20000); S = B * rng.uniform(0.3, 2.5); I = rng.uniform(0, 5000); E = rng.uniform(0, 5000)
        pin = P0 * rng.uniform(0.5, 2.0); r1 = rng.choice([0.0, -0.25, -0.5, 0.1]); rev1 = rng.uniform(-5, 60)
        fc = dict(I=I, E=E, pin=pin, hok=1, cap=1e6, capu=0.0, weak=None)
        lots = forecast_v3(rev1, r1, P0, tq, B, S, fc)[0]
        sl = fc_slope(P0, tq, B, S, I, E, pin)
        bonus = 100 * max(-r1, 0) - 25 * max(r1, 0)
        if rev1 * tq + bonus < 50:
            ck("v3 walk zero", lots == 0)
        elif lots < FC_ROOM_MAX:
            # review H04: the room is read from the price curves lot by lot (the old walk used the first lot's slope for every lot, which
            # the knees of g break): the last lot still sees D >= 50 after lots - 1 more lots, the next one would not
            d_ = rev1 * tq + bonus
            fl = lambda j: d_ - tq * fc_fall(P0, tq, B, S, I, E, pin, j)
            ck("v3 walk last lot", fl(lots - 1) >= FC_GROW and fl(lots) < FC_GROW, str((rev1, sl, lots)))
            if lots <= 300:
                ck("v3 walk every lot before it is taken", all(fl(j) >= FC_GROW for j in range(lots)), str((rev1, lots)))
    # hub table: lowest D of the other trades = brute force
    for _ in range(2000):
        trades = [(rng.randrange(1, 30), rng.randrange(1, 4), rng.choice([rng.uniform(-50, 300), 50.0])) for _ in range(rng.randrange(0, 8))]
        ids = {}
        trades = [t for t in trades if not (t[0] in ids or ids.setdefault(t[0], 1) is None)]
        tab = fc_hub_table(trades)
        for hub in (1, 2, 3):
            for myid in [t[0] for t in trades] + [99]:
                want = [d for i, h, d in trades if h == hub and i != myid]
                ck("v3 weakest other trade", fc_weakest(tab, hub, myid) == (min(want) if want else None))
                ck("v3 strongest other trade", fc_strongest(tab, hub, myid) == (max(want) if want else None))
    # S3 3.14.1 replacement risk: a cut of a traded import at a FULL hub with a strong rival loses lots at the low end only
    rf = dict(FC, cap=55.0, capu=55.0, hok=1)
    base_i = dict(base, dir='i', P0=60.0, B=120.0, S=74.0, V0=44.0, tq=4.0, e0=25.0, r0=-0.125, r1=0.0)
    r_no = classify(dict(base_i, fc=dict(rf, strong=None)))
    r_lo = classify(dict(base_i, fc=dict(rf, strong=100.0)))
    r_hi = classify(dict(base_i, fc=dict(rf, strong=200.0)))
    r_fr = classify(dict(base_i, fc=dict(rf, strong=200.0, capu=40.0)))
    ck("repl: no rival = off", 'fc_repl_yl' not in r_no and r_no['row'] == 6)
    ck("repl: rival below 2 x D after = off", 'fc_repl_yl' not in r_lo)      # D after = (25 - 7.5) x 4 = 70 -> needs 140
    ck("repl: rival at 2 x D after = on", 'fc_repl_yl' in classify(dict(base_i, fc=dict(rf, strong=140.0))) and 'fc_repl_yl' not in classify(dict(base_i, fc=dict(rf, strong=139.9))))
    ck("repl: free hub = off", 'fc_repl_yl' not in r_fr)
    r_hi = classify(dict(base_i, fc=dict(rf, strong=400.0)))
    ck("repl: volume change = -min(V0, speed x tq), central unchanged", r_hi['fc_repl_yl'] == -44.0 and r_hi['row'] == 6 and r_hi['y_est'] == 0)
    r_s = classify(dict(base_i, fc=dict(dict(rf, cap=5.0, capu=5.0), strong=400.0)))
    ck("repl: slow hub caps the lots", r_s['fc_repl_yl'] == -4.0 * math.floor(5.0 / 10.0 * FC_WEEKS), str(r_s.get('fc_repl_yl')))
    ev_i = dict(dir='i', P0=60.0, mp=None, B=120.0, S=74.0, V0=44.0, tq=4.0, L=4, rates=[0.5, 0.25, 0.125, 0.0, -0.125, -0.25, -0.5], valid=[False, False, False, True, False, False, False],
                e0=25.0, sh=0.0, G=113.0, Gc=0.0, Q=30.0, k=1.0, pm=None, tr=0.0, mat=30.0)
    e_no = evaluate_good(dict(ev_i, fc=dict(rf, strong=None)))
    e_rv = evaluate_good(dict(ev_i, fc=dict(rf, strong=400.0)))
    ck("repl: without a rival the cut saves", e_no['best'] is not None and e_no['best']['vr'] == V_SAVES and e_no['best']['repl'] == 0, str(e_no['R']))
    ck("repl: with a rival the cut is not Saves and Dn < 0", e_rv['cands'][3]['vr'] != V_SAVES and e_rv['cands'][3]['Dn'] < 0 and e_rv['cands'][3]['repl'] == 1, str(e_rv['cands'][3]['Dn']))
    ck("repl: the central forecast is the same", e_rv['cands'][3]['yc'] == e_no['cands'][3]['yc'] == 0 and e_rv['cands'][3]['Tc'] == e_no['cands'][3]['Tc'])
    # S3 3.14.2 Wlo: the card's Net at the low end (display only): present only with repl = 1 on row 6, never changes W / the verdict / the key
    c3r, c3n = e_rv['cands'][3], e_no['cands'][3]
    ck("Wlo: absent without the rule (repl 0)", c3n['Wlo'] is None and all(m.get('Wlo') is None for m in e_no['cands'].values()))
    ck("Wlo: present with repl 1 on row 6, parts add up, below W (the lots lost cost money)",
       c3r['Wlo'] is not None and c3r['row'] == 6 and abs(c3r['Wlo'] - (c3r['Wlo_buyers'] + c3r['Wlo_producers'] + c3r['Wlo_treasury'])) < 1e-9 and c3r['Wlo'] < c3r['W'], str(c3r.get('Wlo')))
    ck("Wlo: W, Tc, key and Dn are what they were without it", c3r['W'] == c3n['W'] and c3r['Tc'] == c3n['Tc'] and c3r['yc'] == 0)
    _ym = dict(base_i, fc=dict(rf, strong=400.0), r1=0.0, mat=30.0, sh=0.0, G=113.0, Gc=0.0, Q=30.0, k=1.0, pm=None, tr=0.0)
    _cl = classify(_ym)
    _m = money_candidate(_ym, 0.0, _cl)
    ck("Wlo: treasury part = steady week at yl (u1 x (V0 + yl) - u0 x V0)", abs(_m['Wlo_treasury'] - (_m['u1'] * (44.0 + _m['yl']) - _m['u0'] * 44.0)) < 1e-9 and _m['yl'] == -44.0)
    # classify with fc: imports toward subvention use v3 (whole lots), y = 0 -> row 6 (traded) / reason 13 (not traded)
    r = classify(dict(base, V0=1600.0, e0=9.0, r1=-0.25, fc=dict(FC)))
    ck("v3 classify row 8 whole lots", r['row'] == 8 and r['y_est'] == r['fc_lots'] * 5 and r['y_est'] > 0, str(r))
    r = classify(dict(base, V0=1600.0, e0=9.0, r1=-0.25, fc=dict(FC, capu=200.0)))
    ck("v3 classify hub full -> row 6 nothing changes", r['row'] == 6 and r['y_est'] == 0, str(r))
    r = classify(dict(base, V0=1600.0, e0=9.0, r1=0.1, fc=dict(FC)))
    ck("v3 leaves the tariff side alone", r['row'] == 7 and 'fc_lots' not in r)
    r = classify(dict(base, dir='e', V0=1600.0, e0=9.0, r1=-0.25, fc=dict(FC)))
    ck("v3 leaves exports alone", 'fc_lots' not in r)
    r = ev(V0=0.0, e0=0.5, rates=RT, L=3, fc=dict(FC, capu=200.0))
    ck("v3 not traded, nothing grows -> reason 13", r['R'] == 13, str(r['R']))
    # evaluate_good property test with fc on every input
    for _ in range(3000):
        inp = dict(dir=rng2.choice('ie'), P0=float(rng2.choice([10, 20, 40, 75])), B=rng2.uniform(300, 60000), V0=rng2.choice([0.0, rng2.uniform(0, 12000)]),
                   tq=rng2.choice([1.0, 5.0, 10.0]), L=rng2.randrange(7), rates=RT, valid=[rng2.random() < 0.85 for _ in range(7)],
                   e0=rng2.uniform(-12, 40), sh=rng2.choice([0.0, 0.0, rng2.uniform(0, 4)]), G=rng2.choice([0.0, rng2.uniform(0, 3000)]),
                   Gc=0.0, Q=rng2.uniform(0, 4000), k=1.0, pm=None, tr=0.0, mat=rng2.choice([1.0, 25.0]), mp=None)
        inp['S'] = inp['B'] * rng2.uniform(0.25, 2.6)
        inp['fc'] = dict(I=rng2.uniform(0, 9000), E=rng2.uniform(0, 9000), pin=inp['P0'] * rng2.uniform(0.6, 1.6), hok=rng2.choice([1, 1, 0]),
                         cap=rng2.choice([0.0, 50.0, 300.0]), capu=0.0, weak=rng2.choice([None, rng2.uniform(-20, 300)]))
        inp['fc']['capu'] = inp['fc']['cap'] - rng2.choice([0.0, 0.5, 3.0, 40.0])
        r = evaluate_good(inp)
        ck("v3 R is a known code", r["R"] in REASON or r["R"] in (51, 53, 55), str(r["R"]))
        for l, m in r['cands'].items():
            if inp['dir'] == 'i' and m['D'] > 0 and m['row'] in (6, 8, 10):
                ck("v3 import growth is whole lots", abs(m['y_est'] / inp['tq'] - round(m['y_est'] / inp['tq'])) < 1e-9 and m['y_est'] >= 0)

    # ---- S3 3.5.1 forecast v3 shrink ----
    FS = dict(I=1000.0, E=1000.0, pin=40.0)
    sv3 = lambda rev1, r1=0.25, P0=40.0, tq=5.0, B=10000.0, S=10000.0, V0=500.0, **kw: shrink_v3(rev1, r1, P0, tq, B, S, V0, dict(FS, **kw))
    ck("shrink keep line: D1 exactly 25 holds", sv3(11.25)[:2] == (0, False))          # 56.25 - 6.25 + ... : 11.25 x 5 - 25 x 0.25 = 50 -> holds
    ck("shrink D1 = 25 exactly", sv3(6.25)[:2] == (0, False) and sv3(6.2)[0] >= 1)      # 31.25 - 6.25 = 25 holds; 6.2 -> 24.75 shrinks
    x = sv3(4.0)
    sl = fc_shrink_slope(40.0, 5.0, 10000.0, 10000.0, 1000.0, 1000.0, 40.0)[0]
    # review H04: the lots lost come from the price curves lot by lot (this case sits on the knee S = B: the curve is not a line, so
    # ceil(gap / slope of the first lot) would be wrong); x[0] = the first j where the desirability is back at 25
    dr = lambda j: (4.0 + fc_rise(40.0, 5.0, 10000.0, 10000.0, 1000.0, 1000.0, 40.0, j, True)) * 5 - 6.25
    ck("shrink lots = first j back at 25 (curves per lot)", x[0] >= 1 and not x[1] and dr(x[0]) >= 25 and dr(x[0] - 1) < 25 and all(dr(j) < 25 for j in range(x[0])), str((x, sl)))
    ck("shrink: the one-lot slope is the first step of the curve", abs(fc_rise(40.0, 5.0, 10000.0, 10000.0, 1000.0, 1000.0, 40.0, 1, True) - sl) < 1e-12)
    # on a straight stretch (S well inside B..2B) the lots are still ceil(gap / slope)
    x2 = sv3(4.0, S=14000.0, V0=5000.0, I=1000.0, E=3000.0)
    sl3 = fc_shrink_slope(40.0, 5.0, 10000.0, 14000.0, 1000.0, 3000.0, 40.0)[0]
    ck("shrink straight stretch: lots = ceil(gap / slope)", x2[0] == math.ceil(((25 + 6.25) / 5 - 4.0) / sl3) and not x2[1], str((x2, sl3)))
    # review H04 mirror: a flat first step (home sell orders far above 2 x buy orders, world imports below exports) is not a complete stop
    FSF = dict(I=480.0, E=1000.0, pin=10.0)
    ck("shrink H04: flat first step, tariff target shrinks (6 of 20 lots), not a stop", shrink_v3(4.4, 0.0, 40.0, 5.0, 1000.0, 2010.0, 100.0, FSF)[:2] == (6, False)
       and fc_shrink_slope(40.0, 5.0, 1000.0, 2010.0, 480.0, 1000.0, 10.0)[0] == 0.0)
    ck("shrink H04: flat first step, subsidy target shrinks too (was: holds)", shrink_v3(1.0, -0.125, 40.0, 5.0, 1000.0, 2010.0, 100.0, FSF)[:2] == (12, False))
    ck("shrink H04: flat throughout stays 'stops' (tariff) / 'holds' (subsidy)", shrink_v3(1.0, 0.0, 40.0, 5.0, 10000.0, 400.0, 100.0, dict(I=10000.0, E=100.0, pin=10.0))[:2] == (20.0, True)
       and shrink_v3(1.0, -0.125, 40.0, 5.0, 10000.0, 400.0, 100.0, dict(I=10000.0, E=100.0, pin=10.0))[:2] == (0, False))
    ck("shrink all lots -> stops", sv3(-50.0, V0=20.0)[1] is True)
    ck("shrink fractional lots: all lost returns V0 / tq", sv3(-50.0, V0=22.5)[0] == 4.5 and sv3(-50.0, V0=22.5)[1])
    ck("shrink zero lots", sv3(4.0, V0=0.0)[1] is True)
    ck("shrink sell <= tq: clamp at 1, no crash", sv3(4.0, S=3.0)[1] in (True, False))
    ck("shrink flat price zone, tariff target: slope <= 0 -> stops", sv3(4.0, B=10000.0, S=2000.0, I=1.0, E=1.0)[1] is True)
    ck("shrink flat price zone, subsidy target: keeps (smaller saving)", sv3(-6.0, r1=-0.125, B=10000.0, S=2000.0, I=1.0, E=1.0)[:2] == (0, False))
    ck("shrink world unknown (I <= tq), subsidy target keeps", sv3(-6.0, r1=-0.125, I=5.0)[:2] == (0, False))
    ck("shrink world unknown (I <= tq), tariff target: home slope only", sv3(4.0, I=5.0)[0] >= sv3(4.0)[0])
    ck("shrink slope home part", abs(fc_shrink_slope(40, 5, 10000, 9000, 0, 0, 40)[0] - 0.75 * 40 * (g(10000, 8995) - g(10000, 9000))) < 1e-12)
    r = classify(dict(base, V0=1600.0, e0=10.0, r1=0.1, fc=dict(FC)))
    ck("shrink classify: D1 = e1 x tq - 2.5 >= 25 -> row 6 holds", r['row'] == 6 and r['y_est'] == 0 and r['e1'] * 5 - 2.5 >= 25, str(r))
    r = classify(dict(base, V0=1600.0, e0=3.0, r1=0.25, fc=dict(FC)))
    ck("shrink classify: row 7 with whole lots", r['row'] == 7 and r['y_est'] < 0 and r['y_est'] % 5 == 0 and r['central'] == 1600 + r['y_est'], str(r))
    r = classify(dict(base, V0=1600.0, e0=3.0, r1=0.5, B=10000.0, S=2000.0, fc=dict(FC, I=1.0, E=1.0)))
    ck("shrink classify: stops -> row 4", r['row'] == 4, str(r))
    r = classify(dict(base, V0=1600.0, e0=-1.0, r1=0.25, fc=dict(FC)))
    ck("shrink classify: traders lose now -> row 3 as before", r['row'] == 3)
    r = classify(dict(base, dir='e', V0=1600.0, e0=3.0, r1=0.25, fc=dict(FC)))
    ck("shrink leaves exports alone", 'fc_all' not in r)

    # ---- S3 3.5.1 UK Aug 30 1839 wood imports (tl SELFCHK): at max subvention the best record was max TARIFF (row 4); with
    # "Suggest raising tariffs" off display rule (b) hid it and no card was shown. Tariff raises are now not candidates (import_valid_mask). ----
    wood = dict(dir='i', P0=20.0, mp=19.90865, B=7051.07918, S=7094.05860, V0=1280.0, tq=10.0, L=6, rates=[0.5, 0.25, 0.125, 0.0, -0.125, -0.25, -0.5],
                valid=[True] * 6 + [False], e0=2.50411, sh=0.0, G=180.0, Gc=360.0, Q=5814.0586, k=1.0, pm=0.25, tr=0.0, mat=41.71592,
                fc=dict(I=1430.0, E=1000.0, pin=27.40454, hok=1, cap=402.0, capu=402.0, weak=17.2828))
    r = evaluate_good(wood)
    ck("wood 1839, raise on: best is a tariff", r['R'] == 51 and r['best']['level'] < 3, str(r['best'] and r['best']['level']))
    ck("wood 1839: no level stops the trade any more except where all lots go", all(m['row'] in (4, 6, 7) for m in r['cands'].values()))
    ck("mask: raise off drops tariff levels below now", import_valid_mask([True] * 7, 6, 0) == [False, False, False, True, True, True, True]
       and import_valid_mask([True] * 7, 1, 0) == [False, True, True, True, True, True, True] and import_valid_mask([True] * 7, 6, 1) == [True] * 7)
    r = evaluate_good(dict(wood, valid=import_valid_mask(wood['valid'], 6, 0)))
    ck("wood 1839, raise off: a Saves card at a subsidy step-down / none", r['R'] == 51 and r['best']['level'] in (3, 4, 5) and r['best']['row'] == 7, str(r['R']))

    # ---- S3 3.12.0: the external review's critical cases (C01, C04, C05, C06), intended results ----
    rt = [.5, .25, .125, 0, -.125, -.25, -.5]

    def rv(B=1000, S=700, V=0, G=700, L=3, e0=0, allowed=(4, 5, 6), worlds=(1000, 1000), hub=(100, 0), shortage=0, pm=None):
        price = 40 * (1 + .75 * g(B, S))
        return dict(dir="i", P0=40, B=B, S=S, V0=V, G=G, Gc=0, Q=S - V, tq=5, L=L, rates=rt, valid=[i in allowed for i in range(7)],
                    e0=e0, sh=shortage, k=1, pm=pm, tr=0, mat=1, mp=price,
                    fc=dict(I=worlds[0], E=worlds[1], pin=price - rt[L] * 40 - e0, hok=1, cap=hub[0], capu=hub[1], hx=1, myid=1, weak=None, trades=[]))
    r = evaluate_good(rv())
    # S3 3.15.0: the C01 case now ranks by W: level 5 (Net > 0) wins, level 6 (Net < 0) is an option that loses
    ck("C01 (3.15.0) best W shown", r['R'] in (51, 55) and r['best']['level'] == 5 and r['best']['W'] > 0 and r['cands'][6]['W'] < r['best']['W'],
       str((r['R'], r['best'] and r['best']['level'])))
    m = evaluate_good(rv(S=550, V=370, G=790, L=6, e0=1, allowed=(5,), worlds=(10_000, 5_000), hub=(200, 80), pm=.8))['cands'][5]
    yy = -50
    inside = m['u1'] * (370 + yy) - m['u0'] * 370 - 1.1 * 790 * dP(1000, 550, 40, yy, "i")
    ck("C04 downside covers the kink inside the range", m['Dn'] <= inside + 1e-6 and not (m['vr'] == V_SAVES and inside < 0), str((m['vr'], m['Dn'], inside)))
    a5 = rv(S=600, V=5, G=80, e0=10, allowed=(4,), worlds=(5000, 5000), hub=(200, 80), pm=1)
    ck("C05 pass-through input ignored", evaluate_good(a5)['cands'][4]['Tc'] == evaluate_good(dict(a5, pm=.75))['cands'][4]['Tc'] == evaluate_good(dict(a5, pm=None))['cands'][4]['Tc'])
    m = evaluate_good(rv(S=460, G=500, e0=5, allowed=(4,), worlds=(15_000, 10_000), hub=(1, 1), shortage=.1, pm=.8))['cands'][4]
    ck("C06 shortage volume capped by the hub", m['yc'] == 0 and m['yh'] == 0 and m['vr'] == 0, str((m['yc'], m['vr'])))
    for sev in (0.1, 1.0, 4.0):
        for hub in ((1, 1), (60, 0), (300, 100)):
            for S_ in (300, 460, 499):
                m = evaluate_good(rv(S=S_, G=500, e0=5, allowed=(4,), worlds=(15_000, 10_000), hub=hub, shortage=sev))['cands'][4]
                env = fc_envelope(dict(hok=1, cap=hub[0], capu=hub[1], weak=None), 0) * 5
                ck("C06 never above the envelope", m['yc'] <= env + 1e-9 and m['yh'] <= 2 * env + 1e-9, str((sev, hub, S_, m['yc'], env)))
    # C04 brute force: the downside is never above the worst point of a fine grid of the range
    rng3 = random.Random(312)
    for _ in range(3000):
        d_ = rng3.choice(['i', 'e'])
        B_ = rng3.uniform(100, 5000)
        S_ = B_ * rng3.uniform(0.3, 2.4)
        inp = dict(dir=d_, P0=40.0, mp=None, B=B_, S=S_, V0=rng3.uniform(0, 1500), tq=5.0, L=rng3.randrange(7), rates=rt, valid=[True] * 7,
                   e0=rng3.uniform(-2, 12), sh=0.0, G=rng3.choice([0.0, rng3.uniform(0, 3000)]), Gc=0.0, Q=rng3.uniform(0, 3000), k=1.0, pm=None, tr=0.0, mat=1.0)
        res3 = evaluate_good(inp)
        for l, m in res3['cands'].items():
            if m['row'] not in (4, 5, 7, 8, 10) or m['yl'] == m['yh']:
                continue
            up = _price_up(d_, m['D'])
            K = (1.1 * inp['G']) if up else P_DOWNSIDE * inp['G']
            lo, hi = min(m['yl'], m['yh']), max(m['yl'], m['yh'])
            worst = min(m['u1'] * (inp['V0'] + lo + (hi - lo) * j / 400.0) - m['u0'] * inp['V0'] - K * dP(B_, S_, 40.0, lo + (hi - lo) * j / 400.0, d_) for j in range(401))
            ck("C04 grid", m['Dn'] <= worst + 1e-6 * max(1.0, abs(worst)) + 1e-6, str((d_, B_, S_, l, m['Dn'], worst)))

    print(f"TL_V2 OK {n[0]} checks")
    return n[0]


def selftest():
    return _selftest()


if __name__ == "__main__":
    selftest()
    sys.exit(0)
