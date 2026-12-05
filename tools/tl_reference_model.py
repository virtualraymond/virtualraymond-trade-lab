#!/usr/bin/env python3
"""Trade Lab reference model (revision 1.2, 2026-12-04, Stage 2 Step 0).

Pure, dependency-free oracle for the fiscal arithmetic the mod must reproduce
in Paradox script.  Every constant below is tagged with where it comes from in
the installed Victoria 3 1.15.3 files; anything not so tagged is a modelling
assumption and says so.  v1.1 (Stage 0 findings) is kept unchanged; v1.2 adds
the Stage 2 layer: anchored two-direction price counterfactual, treasury share k,
required response x* / tolerance x+, G x m corners, a piecewise solver with a
property test, desirability plausibility and the posture decision order.

Run:  python tl_reference_model.py                      (all regression checks + property test)
      python tl_reference_model.py --emit-cases FILE    (also writes tools/tl_cases.json)

INTEGER CODES (identical copies live in tl_cases.json "meta"):
  posture      0 Unknown   1 Blocked   2 Go   3 Test   4 Avoid
  plausibility 0 n/a       1 likely    2 possible      3 unlikely
  code = posture * 10 + plausibility          (e.g. 31 = Test/likely, 43 = Avoid/unlikely)
  verb         1 Cut (toward neutral)   2 Try (toward subsidy)   3 Raise (toward tariff)
  direction    "i" imports   "e" exports
  mode         "req" required response x* (n0 < 0)   "tol" tolerance x+ (n0 >= 0)

Units: prices GBP/unit, quantities units/week, money GBP/week, rates as fractions
(0.05 = 5 %).  "pp" = percentage points of base price.
"""
from __future__ import annotations

import json
import math
import statistics
import sys
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Sequence

# ---------------------------------------------------------------------------
# Game constants (VERIFIED against installed files; keep file:line references)
# ---------------------------------------------------------------------------
PRICE_RANGE = 0.75                  # common/defines/00_defines.txt:418
BUY_SELL_DIFF_AT_MAX_FACTOR = 2     # 00_defines.txt:419 (buy = 2x sell -> max price)
TARIFF_LEVEL_COOLDOWN_GRACE_DAYS = 7    # 00_defines.txt:656
TARIFF_LEVEL_COOLDOWN_MONTHS = 3        # 00_defines.txt:657
LEVEL_FRACTION = {                  # 00_defines.txt:659-665 (tariff and subvention identical)
    "none": 0.0, "low": 0.25, "high": 0.5, "max": 1.0,
}
# Native level identifiers used by set_import_tariff_level / import_tariff_level
# (common/history/countries/*.txt, common/journal_entries/00_trade_route_event_missions.txt)
LEVELS = ["max_tariffs", "high_tariffs", "low_tariffs", "no_tariffs_or_subventions",
          "low_subventions", "high_subventions", "max_subventions"]
DEFAULT_LEVEL = "low_tariffs"      # 00_defines.txt:654-655 (both directions)

# Trade-policy law rates: common/laws/01_trade_policy.txt (state_*_add modifiers).
# key -> (import_tariff, export_tariff, import_subvention, export_subvention)
LAW_RATES = {
    "law_mercantilism":  (0.50, 0.20, 0.20, 0.50),   # lines 17-20
    "law_protectionism": (0.50, 0.50, 0.50, 0.50),   # lines 63-66
    "law_free_trade":    (0.00, 0.00, 0.50, 0.50),   # lines 135-136 (no tariff modifiers at all)
    "law_isolationism":  (0.00, 0.00, 0.00, 0.00),   # country_disallow_trade_bool = yes
    "law_canton_system": (0.50, 0.50, 0.20, 0.20),   # lines 256-259
    "law_sakoku":        (0.50, 0.50, 0.20, 0.20),   # lines 315-318
}

# Autonomous-trade desirability constants: common/defines/00_ai.txt:1115-1131.
# The *units* of "subventions as percentage" are NOT verified (5 or 0.05?), so
# the desirability helper below is a hypothesis generator, not an oracle.
AT_DESIRE_SUBVENTIONS_FACTOR = 100
AT_DESIRE_TARIFFS_FACTOR = 25
AT_MIN_DESIRABILITY_MAINTAIN = 25     # per base traded quantity
AT_MIN_DESIRABILITY_INCREASE = 50
AT_WEEKS_BEFORE_TRADE_REDUCTION = 8
AT_STICKYNESS = 2.0

# Goods: common/goods/00_goods.txt (cost = base price, traded_quantity)
GOODS = {
    "paper": (30, 7), "iron": (40, 5), "tools": (40, 5), "steel": (50, 4),
    "glass": (40, 5), "wood": (20, 10), "coal": (30, 7), "small_arms": (60, 4),
    "ammunition": (50, 5), "artillery": (70, 3), "grain": (20, 12),
}


# ---------------------------------------------------------------------------
# Price model (documented on vic3.paradoxwikis.com/Market, consistent with the
# two defines above; Stage 0 confirms it against one Goods-panel screenshot)
# ---------------------------------------------------------------------------
def price_deviation(buy: float, sell: float) -> Optional[float]:
    """Fractional deviation from base price, clamped to +-PRICE_RANGE.

    Returns None when both orders are zero (no price model)."""
    if buy <= 0 and sell <= 0:
        return None
    if sell <= 0:
        return PRICE_RANGE
    if buy <= 0:
        return -PRICE_RANGE
    raw = (buy - sell) / min(buy, sell) / (BUY_SELL_DIFF_AT_MAX_FACTOR - 1)
    return PRICE_RANGE * max(-1.0, min(1.0, raw))


def market_price(base: float, buy: float, sell: float) -> Optional[float]:
    d = price_deviation(buy, sell)
    return None if d is None else base * (1.0 + d)


def script_price(base: float, market_goods_pricier: float) -> float:
    """Market price as script can compute it.  VERIFIED Stage 0 (P1): in 1.15.3
    market_goods_pricier is the SIGNED fractional deviation from base and
    market_goods_cheaper = -pricier, so price = base x (1 + pricier).  It matched
    Goods.GetMarketPrice for all 15 watched goods on every sampled date (2-decimal
    log rounding), including grain, where the (B,S) formula above does NOT match
    (gui 17.998 vs formula 17.057 on 8 Apr 1933).  Use this for observed prices;
    use market_price() only for counterfactual order changes."""
    return base * (1.0 + market_goods_pricier)


def effective_rate(law: str, direction: str, level: str, state_modifier_add: float = 0.0) -> float:
    """Signed effective rate: + = treasury receives (tariff), - = treasury pays (subvention).

    rate = (law modifier + any state_*_add modifiers) * level fraction.
    The modifiers are *state* modifiers (common/modifier_type_definitions/00_modifier_types.txt:562-595),
    so an event modifier such as state_tariff_import_add = -0.10
    (common/static_modifiers/02_event_modifiers.txt:1856) changes the rate in that state only."""
    it, et, isub, esub = LAW_RATES[law]
    if level == "no_tariffs_or_subventions":
        return 0.0
    kind, _, size = level.partition("_")          # e.g. "low", "tariffs"
    frac = LEVEL_FRACTION[kind]
    if level.endswith("tariffs"):
        base = it if direction == "import" else et
        return (base + state_modifier_add) * frac
    base = isub if direction == "import" else esub
    return -(base + state_modifier_add) * frac


def weekly_transfer(rate: float, base_price: float, volume: float) -> float:
    """Treasury transfer £/week = rate x BASE price x units.
    VERIFIED in Stage 0 (probe P3, RaymondPC, 1.15.3, protectionism):
    Goods.GetMarketTariffsSubventionsBalance for rubber (import high_subventions,
    effective rate 0.25, base 40) was -125,500 at 12,550 imports (8 Feb 1934) and
    -123,400 at 12,340 imports (24 Feb 1934) - exact to the unit; the market-price
    basis (56.4) would give -176,817.  P2 (native tooltip, tools High export tariff
    25 %, ~15,600 exports) also matches the base-price basis."""
    return rate * base_price * volume


# ---------------------------------------------------------------------------
# Scenario: constant-basket direct fiscal effect of a policy change
# ---------------------------------------------------------------------------
@dataclass
class Scenario:
    good: str
    base_price: float
    buy_orders: float              # market buy orders B (includes export orders)
    sell_orders: float             # market sell orders S (includes import orders)
    imports_before: float          # gross world-market imports I0 (eligible)
    imports_after: float           # scenario I1
    rate_before: float             # signed effective rate on imports, current
    rate_after: float              # signed effective rate on imports, candidate
    gov_quantity: Optional[float]  # G: government-paid units/week (None = unknown)
    transmission: float = 1.0      # m: share of market-price change reaching the paid price
    other_orders_delta: float = 0.0  # change in non-trade orders held in the scenario (0 = static)

    def evaluate(self) -> Dict[str, Optional[float]]:
        P0 = self.base_price
        p_before = market_price(P0, self.buy_orders, self.sell_orders)
        # Imports enter the market as sell orders (vanilla: import routes create
        # sell orders in the importing market).  Hold every other order fixed.
        S1 = self.sell_orders + (self.imports_after - self.imports_before) + self.other_orders_delta
        p_after = market_price(P0, self.buy_orders, S1)
        if p_before is None or p_after is None:
            return {"status": "unknown_price"}
        d_market = p_after - p_before                       # £/unit, negative = cheaper
        d_paid = self.transmission * d_market
        t_before = weekly_transfer(self.rate_before, P0, self.imports_before)
        t_after = weekly_transfer(self.rate_after, P0, self.imports_after)
        d_transfer = t_after - t_before                      # + = more income to treasury
        out: Dict[str, Optional[float]] = {
            "price_before": p_before, "price_after": p_after,
            "d_price_pp": 100.0 * d_market / P0,
            "transfer_before": t_before, "transfer_after": t_after,
            "d_transfer": d_transfer,
        }
        if self.gov_quantity is None:
            out["procurement_saving"] = None
            out["net_direct"] = None
            # Government share needed for break-even, given this price response.
            if d_paid < 0 and d_transfer < 0:
                out["gov_quantity_breakeven"] = -d_transfer / (-d_paid)
            else:
                out["gov_quantity_breakeven"] = None
        else:
            saving = self.gov_quantity * (-d_paid)
            out["procurement_saving"] = saving
            out["net_direct"] = saving + d_transfer
        return out


def breakeven_import_increase(base_price: float, buy: float, sell: float, imports_before: float,
                              rate_after: float, gov_quantity: float, transmission: float = 1.0,
                              rate_before: float = 0.0, max_mult: float = 10.0) -> Optional[float]:
    """Smallest delta-I (units/week) at which the candidate policy's net_direct >= 0,
    found by bisection on the full nonlinear scenario.  None if no delta up to
    max_mult x max(I0, buy) achieves it."""
    limit = max(imports_before, buy, 1.0) * max_mult
    def net(dI: float) -> float:
        s = Scenario("x", base_price, buy, sell, imports_before, imports_before + dI,
                     rate_before, rate_after, gov_quantity, transmission)
        r = s.evaluate()
        return -math.inf if r.get("net_direct") is None else r["net_direct"]
    if net(0.0) >= 0:
        return 0.0
    # Net benefit is not monotone (the price floors at -75% while the subvention
    # keeps growing), so scan for the *first* crossing, then bisect inside it.
    lo, hi, step = 0.0, None, max(1.0, limit / 4096.0)
    x = step
    while x <= limit:
        if net(x) >= 0:
            hi = x
            break
        lo, x = x, x * 1.25
    if hi is None:
        return None
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if net(mid) >= 0:
            hi = mid
        else:
            lo = mid
    return hi


# ---------------------------------------------------------------------------
# Desirability hypothesis (00_ai.txt): used only to *rank plausibility* of a
# volume response, never to produce a point forecast.
# ---------------------------------------------------------------------------
def desirability_per_quantity(revenue_per_unit: float, traded_quantity: float,
                              subvention_rate: float, tariff_rate: float,
                              percent_units: float = 100.0) -> float:
    """Base desirability = revenue per traded quantity after tariffs/subventions,
    + subvention% x 100, - tariff% x 25 (00_ai.txt:1126-1129).  `percent_units`
    converts a fraction to the engine's 'percentage' (100 if 5 % is written as 5;
    1 if it is 0.05) - UNKNOWN until calibrated."""
    base = revenue_per_unit * traded_quantity
    return (base + AT_DESIRE_SUBVENTIONS_FACTOR * subvention_rate * percent_units
            - AT_DESIRE_TARIFFS_FACTOR * tariff_rate * percent_units)


# ---------------------------------------------------------------------------
# Ledger evaluation: difference-in-differences against untreated goods
# ---------------------------------------------------------------------------
def did_log_change(target_before: float, target_after: float,
                   controls_before: Sequence[float], controls_after: Sequence[float],
                   floor: float = 1.0) -> Dict[str, float]:
    """Log-change of the treated good minus the median log-change of control goods
    (same market, no policy change in the window).  `floor` avoids log(0)."""
    def lc(a: float, b: float) -> float:
        return math.log(max(b, floor)) - math.log(max(a, floor))
    t = lc(target_before, target_after)
    ctrl = [lc(a, b) for a, b in zip(controls_before, controls_after)]
    med = statistics.median(ctrl) if ctrl else 0.0
    return {"target_logchange": t, "control_median_logchange": med, "did": t - med,
            "n_controls": len(ctrl)}


def mean_or_none(xs: Sequence[Optional[float]]) -> Optional[float]:
    v = [x for x in xs if x is not None]
    return sum(v) / len(v) if v else None


# ===========================================================================
# v1.2 (Stage 2, Step 0): export direction, anchored counterfactual, tolerance,
# corners, treasury share k, piecewise solver, plausibility, postures.
# Everything below is a MODELLING layer on the verified v1.1 facts above.
# ===========================================================================
# SPEC-READING index (each is also marked where it is applied):
#  SR1  hubs are a list of {px, headroom, full}; px = Pin_h (imports) or Pout_h (exports); best hub = max D.
#  SR2  "percentage" in D = rate x u (u a priori 100); subvention term uses -r1 when r1 < 0, tariff term r1 when > 0.
#  SR3  uncalibrated ambiguous band: scale the (revenue + percentage) bundle by 0.25 and 4; thresholds that the
#       band straddles -> plausibility "possible (uncal.)", posture Avoid (Test withheld); revenue <= 0 is exempt.
#  SR4  untraded goods (V0 = 0): plausibility never "likely"; 25 <= D1 < 50 -> unlikely; Go impossible.
#  SR5  n0 = net(0) does not depend on G or m, so "pessimistic n0" = n0; cap ranking is n0 descending (cheapest first).
#  SR6  n0 >= 0 with revenue <= 0 after the step: judged by the tolerance rule (not auto-unlikely).
#  SR7  mode: n0 < 0 -> required response; n0 >= 0 -> tolerance; V0 = 0 with s = +1 -> required response (x -> 0+).
#  SR8  search limits: rise 10 x max(V0,B,S,1) (v1.1 max_mult); fall = V0; tolerance beyond reach -> None.
#  SR9  hyperbolic piece: Newton on M x net (an exact quadratic), start at the Fourier endpoint, 10 steps (6 miss the
#       0.1 bound on near-double roots), plus one sqrt to cut a root pair at the vertex.
#  SR10 Unknown/Blocked carry plausibility 0 (n/a); numbers are still computed and shown when prices exist.
#  SR11 worst case for n0 >= 0: min over the four corners of net at full volume loss (y = -V0).
#  SR12 other effects evaluated at the central x* (x = 0 when n0 >= 0 or x* does not exist).
#  SR13 no hubs at all -> unlikely.
#  SR14 required-response candidates need x*_pess to exist for Test (also for the untraded n0 = 0 case).
#  SR15 (Stage 3, v1.3) settle point: a step toward subsidy (s = +1) with best-hub revenue > 0 lets trade grow until the
#       trader's revenue per unit is zero (the home price has moved by the whole revenue); y_s is that volume change,
#       net_s the central net there. Hub headroom does NOT cap y_s (a full route is a queue: a better trade displaces
#       a weaker one - Raymond, 5 Dec 2026). A required response whose central x* exceeds y_s can never be reached -> Avoid.
#  SR16 ranking score inside one good x direction (all levels are candidates): net_s when y_s exists, else n0.
#  S3 3.1.1: SR15's Avoid rule and SR16's score are withdrawn (y_s / net_s are still computed and logged, but decide nothing).
ORACLE_VERSION = "1.4"
ORACLE_DATE = "2026-12-04"

# Integer codes (document identical copies in tl_cases.json "meta").
POSTURE_CODES = {"unknown": 0, "blocked": 1, "go": 2, "test": 3, "avoid": 4}
PLAUS_CODES = {"n/a": 0, "likely": 1, "possible": 2, "unlikely": 3}
VERB_CODES = {"cut": 1, "try": 2, "raise": 3}
POSTURE_UNKNOWN, POSTURE_BLOCKED, POSTURE_GO, POSTURE_TEST, POSTURE_AVOID = 0, 1, 2, 3, 4
PL_NA, PL_LIKELY, PL_POSSIBLE, PL_UNLIKELY = 0, 1, 2, 3
VERB_CUT, VERB_TRY, VERB_RAISE = 1, 2, 3

CORNER_M = (0.6, 1.0)              # design 2.5 (transmission corners)
G_LO_FACTOR, G_HI_FACTOR = 0.9, 1.1  # design 2.7
STALE_WEEKS = 2                    # design 4 (scan older than 2 weeks -> Unknown)
K_MIN = 0.25                       # design 2.3 (owner keeps >= 25 % of tariff income in a union)
ABSENT_FACTOR = 20                 # design 2.8 (x20 when the good is absent from the market)
AT_SHARE_FACTOR = 1000             # 00_ai.txt:1115-1131 (- 1000 x share)
AT_SHORTAGE_FACTOR = 300           # 00_ai.txt:1115-1131 (+ 300 x shortage severity)
AT_BASE_COST_FACTOR = 0.25         # AUTONOMOUS_TRADE_POTENTIAL_REVENUE_BASE_COST_FACTOR (00_ai.txt); a priori a = 1/(0.25 P0)
AT_APRIORI_U = 100.0               # a priori: 5 % is written as 5 (assumption, calibrated later)
SEP_CALIBRATED = 0.9               # separation score threshold (design 2.8)
UNCAL_BAND_SCALE = (0.25, 4.0)     # assumption: unknown scale of the revenue+percentage bundle
ROOT_EPS = 1e-9                    # sign tolerance for root predicates
NEWTON_STEPS = 10                  # design 2.6 says 6; 6 fails 0.1 unit on near-double roots (7 of 60k), 10 passes



# ---------------------------------------------------------------------------
# 2.2 anchored price counterfactual
# ---------------------------------------------------------------------------
def f_dev(B: float, S: float) -> float:
    """f(B,S) = 0.75 * clamp((B-S)/min(B,S), -1, 1) (the absolute formula; only
    its DIFFERENCE is used, anchored on the observed price - design 2.2).
    Degenerate order books (a side <= 0) go to the clamp, as in price_deviation."""
    if B <= 0 and S <= 0:
        return 0.0
    if S <= 0:
        return PRICE_RANGE
    if B <= 0:
        return -PRICE_RANGE
    return PRICE_RANGE * max(-1.0, min(1.0, (B - S) / min(B, S)))


def price_after(P: float, P0: float, B: float, S: float, y: float, direction: str) -> float:
    """P(y) = P + P0*(f(B',S') - f(B,S)); y = SIGNED volume change on the moving
    side.  Imports are sell orders (B, S+y); exports are buy orders (B+y, S)."""
    f0 = f_dev(B, S)
    f1 = f_dev(B, S + y) if direction == "i" else f_dev(B + y, S)
    return P + P0 * (f1 - f0)


def g_interval(G1: float, Gc: float, G_mid: float, g_con: int = 0):
    """design 2.7: G_lo = 0.9 G1, G_mid = G (S1 value), G_hi = 1.1 G1 + Gc."""
    # SR17 (Stage 3, v1.3): when the construction split is reliable (g_con = 1: scan quality q2, the government's share of construction
    # was measured), the cautious G keeps that construction part: G_lo = 0.9 G. Before, G_lo dropped ALL construction buying, so no
    # construction good (iron, tools, wood ...) could ever pass the pessimistic corner (Mexico 1839: iron G1 4, G 205, share 1.0).
    return (G_LO_FACTOR * (G_mid if g_con else G1), G_mid, G_HI_FACTOR * G1 + Gc)


# ---------------------------------------------------------------------------
# 2.3 net direct effect with treasury share k
# ---------------------------------------------------------------------------
def net_y(P0: float, B: float, S: float, V0: float, r0: float, r1: float, k: float,
          G: float, m: float, direction: str, y: float) -> float:
    """net(y) = G m (P(0)-P(y)) + k P0 (r1 (V0+y) - r0 V0)   (design 2.3, with the
    orchestrator note that k multiplies the WHOLE transfer term, so net(0) = n0).
    y is the signed volume change (y = s*x)."""
    f0 = f_dev(B, S)
    f1 = f_dev(B, S + y) if direction == "i" else f_dev(B + y, S)
    return G * m * P0 * (f0 - f1) + k * P0 * (r1 * (V0 + y) - r0 * V0)


def g_norm(fix: float, M: float) -> float:
    """normalised g(M) of the moving side (the IR's gn): f = 0.75 * sgn * g, sgn +1 imports / -1 exports."""
    if M <= 0.5 * fix:
        return 1.0
    if M < fix:
        return (fix - M) / M
    if M < 2.0 * fix:
        return (fix - M) / fix
    return -1.0


def settle_volume(P0: float, B: float, S: float, direction: str, rev: float) -> float:
    """SR15: volume change y_s >= 0 on the moving side at which the home price has moved by `rev` (trader revenue -> 0).
    Imports add sell orders (price falls), exports add buy orders (price rises); both lower g by rev / (0.75 P0)."""
    fix, M0 = (B, S) if direction == "i" else (S, B)
    g1 = max(g_norm(fix, M0) - rev / (0.75 * P0), -1.0)
    M1 = fix / (1.0 + g1) if g1 >= 0 else fix * (1.0 - g1)
    return max(M1 - M0, 0.0)


def n0_certain(P0: float, V0: float, r0: float, r1: float, k: float) -> float:
    """n0 = net(0) = k (r1 - r0) P0 V0 (the native 'change compared to current level' x k)."""
    return k * (r1 - r0) * P0 * V0


def k_share(tx: float, r0: float, P0: float, V0: float, last_k: Optional[float] = None):
    """Treasury share k.  r0 != 0: k = tx / (r0 P0 V0) clamped to [0.25, 1] (customs
    union floor).  Neutral (or V0 = 0, no information): last known k, else 1 with the
    flag 'split unverified'.  Returns (k, flag)."""
    d = r0 * P0 * V0
    if r0 != 0 and d != 0:
        return (max(K_MIN, min(1.0, tx / d)), "measured")
    if last_k is not None:
        return (last_k, "last known")
    return (1.0, "split unverified")


# ---------------------------------------------------------------------------
# 2.4 / 2.6 required response x*, tolerance x+, piecewise solver
# ---------------------------------------------------------------------------
def solve_limit(P0, B, S, V0, s, mode) -> float:
    """Search domain in x (units/week).  'req'/'tol' with s = +1 (a rise): up to 10 x max(V0,B,S,1)
    (same limit as v1.1's bisection max_mult).  s = -1 (a fall): up to V0 (volume cannot go below 0)."""
    big = 10.0 * max(V0, B, S, 1.0)
    return V0 if s < 0 else big    # a fall cannot exceed the current volume


def _pred(mode: str, v: float) -> bool:
    return v >= 0.0 if mode == "req" else v < -ROOT_EPS


def breakeven_piecewise(P0: float, B: float, S: float, V0: float, r0: float, r1: float,
                        k: float, G: float, m: float, direction: str, s: int, mode: str,
                        steps: int = NEWTON_STEPS) -> Optional[float]:
    """First root x > 0 of net(s x) = 0 (design 2.4, 2.6).
    mode 'req': first x at which net climbs to >= 0 (net(0) < 0).
    mode 'tol': first x at which net drops below 0 (net(0) >= 0).
    Returns None for 'never pays' (req) / 'pays even if all volume is lost' (tol).
    f is piecewise in the moving side M (S' for imports, B' for exports) with
    breakpoints fix/2, fix, 2 fix (fix = B for imports, S for exports): flat, hyperbolic,
    linear, flat.  Linear/flat pieces: closed form.  Hyperbolic piece: `steps` Newton
    iterations clamped to the piece, started from the endpoint on the side where
    Newton converges monotonically (Fourier condition; imports are concave, exports
    convex).  SPEC-READING: a hyperbolic piece whose two ends are both on the 'not yet'
    side can still contain a root pair (concave imports in 'req' / convex exports in
    'tol'); the first root lies before the vertex, found with one sqrt."""
    imp = direction == "i"
    X = solve_limit(P0, B, S, V0, s, mode)
    c = k * P0 * r1
    if imp:
        fix, mov0, A = B, S, G * m * P0 * PRICE_RANGE * B
    else:
        fix, mov0, A = S, B, G * m * P0 * PRICE_RANGE * S

    def Nx(x):
        return net_y(P0, B, S, V0, r0, r1, k, G, m, direction, s * x)

    def dNx(x):
        M = mov0 + s * x
        if M <= 0:
            return 0.0
        d = (A / (M * M) + c) if imp else (-A / (M * M) + c)
        return s * d

    lo0 = 0.0
    if _pred(mode, Nx(0.0)):
        if mode == "tol" or V0 > 0:
            return 0.0
        # V0 == 0 in 'req' mode (SPEC-READING): net(0) = 0 trivially; ask about x -> 0+.
        if _pred(mode, Nx(1e-6)):
            return 0.0
        lo0 = 1e-6
    bps = []
    for mult in (0.5, 1.0, 2.0):
        xb = (mult * fix - mov0) / s
        if lo0 < xb < X:
            bps.append(xb)
    edges = [lo0] + sorted(bps) + [X]
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        if hi <= lo:
            continue
        Nl, Nh = Nx(lo), Nx(hi)
        Mm = mov0 + s * 0.5 * (lo + hi)
        hyper = fix / 2.0 < Mm < fix
        if not hyper:
            if _pred(mode, Nh):
                return lo + (0.0 - Nl) / (Nh - Nl) * (hi - lo)
            continue
        a, b = lo, hi
        if not _pred(mode, Nh):
            # even number of roots possible only for concave/'req' and convex/'tol'
            if (imp and mode == "req" and c < 0 and A > 0) or ((not imp) and mode == "tol" and c > 0 and A > 0):
                Mv = math.sqrt(A / abs(c))
                xv = (Mv - mov0) / s
                if lo < xv < hi and _pred(mode, Nx(xv)):
                    b = xv
                else:
                    continue
            else:
                continue
        # Newton on h(M) = M * net, which is an exact quadratic in M on a hyperbolic
        # piece (net = alpha + c M -/+ A/M); h'' = 2c, so start at the endpoint where
        # sign(h) == sign(c) (Fourier condition: monotone convergence, no overshoot).
        Na, Nb = Nx(a), Nx(b)
        def hx(x):
            M = mov0 + s * x
            return M * Nx(x)
        def dhx(x):
            M = mov0 + s * x
            return s * (Nx(x) + M * dNx_y(M))
        def dNx_y(M):
            return (A / (M * M) + c) if imp else (-A / (M * M) + c)
        if c == 0.0:
            start = a if (Na < 0) == imp else b
        else:
            start = a if ((Na < 0) == (c < 0)) else b
        x = start
        for _ in range(steps):
            d = dhx(x)
            if d == 0.0:
                break
            x = min(max(x - hx(x) / d, a), b)
        return x
    return None


def breakeven_bisect(P0, B, S, V0, r0, r1, k, G, m, direction, s, mode) -> Optional[float]:
    """Direction-aware bisection reference (generalises breakeven_import_increase):
    geometric scan (ratio 1.03) for the first x where the root predicate holds, with
    ternary refinement at interior local extrema of the scan (a convex dip or concave
    bump narrower than a grid step would otherwise be skipped), then 60 bisections
    inside the first bracket."""
    X = solve_limit(P0, B, S, V0, s, mode)
    def N(x):
        return net_y(P0, B, S, V0, r0, r1, k, G, m, direction, s * x)
    if _pred(mode, N(0.0)) and (mode == "tol" or V0 > 0):
        return 0.0
    grid = [0.0]
    x = 1e-3
    while x < X:
        grid.append(x)
        x *= 1.03
    grid.append(X)
    vals = [N(g) for g in grid]
    hi_lo = None            # (lo, hi) bracket with pred(lo) False, pred(hi) True
    sign = -1.0 if mode == "tol" else 1.0   # we look for an extremum of sign*N that is > 0 side
    for i in range(1, len(grid)):
        if _pred(mode, vals[i]):
            hi_lo = (grid[i - 1], grid[i])
            break
        if 0 < i < len(grid) - 1 and sign * vals[i] > sign * vals[i - 1] and sign * vals[i] >= sign * vals[i + 1]:
            a, b = grid[i - 1], grid[i + 1]
            for _ in range(80):             # golden-ish ternary search for the extremum
                m1, m2 = a + (b - a) / 3.0, b - (b - a) / 3.0
                if sign * N(m1) < sign * N(m2):
                    a = m1
                else:
                    b = m2
            xe = 0.5 * (a + b)
            if _pred(mode, N(xe)):
                hi_lo = (grid[i - 1], xe)
                break
    if hi_lo is None:
        return None
    lo, hi = hi_lo
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if _pred(mode, N(mid)):
            hi = mid
        else:
            lo = mid
    return hi


# --- optional CFixedPoint mode (design 3.5): every intermediate rounded to 1e-5 ---
FX = 100000.0


def fxr(v: float) -> float:
    return round(v * FX) / FX


def net_fx(P0, B, S, V0, r0, r1, k, G, m, x) -> float:
    """Imports, s = +1, fixed-point arithmetic in the mandated order.  When both
    S0 = S and S1 = S + x lie on the hyperbolic piece the price term is
    ((G m P0 0.75)/S0) * (B/S1) * x (design 3.5); otherwise a rounded generic form."""
    S1 = S + x
    if B / 2.0 <= S <= B and B / 2.0 <= S1 <= B:
        t = fxr(fxr(fxr(G * m) * P0) * PRICE_RANGE)
        price = fxr(fxr(fxr(t / S) * fxr(B / S1)) * x)
    else:
        price = fxr(G * m * P0 * (f_dev(B, S) - f_dev(B, S1)))
    transfer = fxr(k * fxr(P0 * fxr(fxr(r1 * fxr(V0 + x)) - fxr(r0 * V0))))
    return fxr(price + transfer)


def breakeven_fx(P0, B, S, V0, r0, r1, k, G, m, hi=None) -> Optional[float]:
    """Bisection on net_fx (imports, 'req'); the solver the in-game self-test mirrors."""
    hi = (B - S) if hi is None else hi
    if net_fx(P0, B, S, V0, r0, r1, k, G, m, hi) < 0:
        return None
    lo = 0.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if net_fx(P0, B, S, V0, r0, r1, k, G, m, fxr(mid)) >= 0:
            hi = mid
        else:
            lo = mid
    return hi


# ---------------------------------------------------------------------------
# 2.8 plausibility
# ---------------------------------------------------------------------------
def hub_revenue(direction: str, P: float, P0: float, r1: float, px: float) -> float:
    """Revenue per unit at a hub after the step: imports P - Pin - r1 P0, exports
    Pout - P - r1 P0 (signed r1: tariff r1 > 0 cuts revenue, subvention r1 < 0 adds)."""
    return (P - px - r1 * P0) if direction == "i" else (px - P - r1 * P0)


def plausibility(c: Dict, n0: float, mode: str, x_pess: Optional[float]) -> Dict:
    """Class of the post-step best hub D1 (design 2.8).  Returns plaus code and the
    numbers behind it.  Does NOT apply posture logic."""
    P0, P, r1, V0 = c["P0"], c["P"], c["r1"], c["V0"]
    calibrated = c["sep"] >= SEP_CALIBRATED
    if calibrated:
        a, u = c["a"], c["u"]
    else:
        a, u = 1.0 / (AT_BASE_COST_FACTOR * P0), AT_APRIORI_U
    absent = (c["production"] + c["consumption"]) == 0
    sub, tar = max(-r1, 0.0), max(r1, 0.0)
    tail = -AT_SHARE_FACTOR * c["share"] + AT_SHORTAGE_FACTOR * c["shortage"]
    hubs = []
    for h in c["hubs"]:
        rev = hub_revenue(c["direction"], P, P0, r1, h["px"])
        bundle = (a * rev * c["tq"]
                  + AT_DESIRE_SUBVENTIONS_FACTOR * u * sub * (ABSENT_FACTOR if absent else 1)
                  - AT_DESIRE_TARIFFS_FACTOR * u * tar)
        hubs.append(dict(rev=rev, bundle=bundle, D=bundle + tail,
                         headroom=h["headroom"], full=bool(h["full"])))
    out = dict(plaus=PL_UNLIKELY, d1=None, d_lo=None, d_hi=None, rev_best=None,
               uncal=not calibrated, amb=False, a=a, u=u, headroom50=0.0)
    if not hubs:
        return out
    best = max(hubs, key=lambda h: h["D"])
    out["d1"] = best["D"]
    out["rev_best"] = max(h["rev"] for h in hubs)
    scaled = [max(h["bundle"] * sc + tail for h in hubs) for sc in UNCAL_BAND_SCALE]
    out["d_lo"], out["d_hi"] = min(scaled), max(scaled)
    D1 = best["D"]
    hubs50 = [h for h in hubs if h["D"] >= AT_MIN_DESIRABILITY_INCREASE]
    free50 = [h for h in hubs50 if not h["full"]]
    out["headroom50"] = sum(h["headroom"] for h in free50)
    traded = V0 > 0

    def cap_untraded(p):
        # SPEC-READING: nothing to keep alive on an untraded good -> never 'likely'.
        return PL_POSSIBLE if (not traded and p == PL_LIKELY) else p

    if mode == "req":
        if out["rev_best"] <= 0:
            out["plaus"] = PL_UNLIKELY               # needs no calibration
            return out
        if (not calibrated) and out["d_lo"] < AT_MIN_DESIRABILITY_INCREASE <= out["d_hi"] \
                and not (out["d_hi"] < AT_MIN_DESIRABILITY_MAINTAIN):
            out["plaus"], out["amb"] = PL_POSSIBLE, True   # 'possible (uncal.)'
            return out
        if D1 < AT_MIN_DESIRABILITY_MAINTAIN:
            p = PL_UNLIKELY
        elif D1 >= AT_MIN_DESIRABILITY_INCREASE:
            if not free50:
                p = PL_POSSIBLE                       # capacity full: 2x rule
            elif x_pess is not None and out["headroom50"] >= x_pess:
                p = PL_LIKELY
            else:
                p = PL_POSSIBLE                       # headroom short (or x* does not exist)
        else:
            p = PL_POSSIBLE if traded else PL_UNLIKELY
        out["plaus"] = cap_untraded(p)
        return out
    # mode 'tol': does the existing trade shrink?
    if (not calibrated) and out["d_lo"] < AT_MIN_DESIRABILITY_MAINTAIN <= out["d_hi"]:
        out["plaus"], out["amb"] = PL_POSSIBLE, True
        return out
    if D1 >= AT_MIN_DESIRABILITY_MAINTAIN and out["rev_best"] > 0:
        p = PL_LIKELY
    else:
        # SPEC-READING: revenue <= 0 after an n0 >= 0 step means the trade dies; judged
        # by the tolerance rule like D1 < 25 (not auto-unlikely).
        if x_pess is None or x_pess >= V0:
            p = PL_LIKELY
        elif x_pess >= 0.5 * V0:
            p = PL_POSSIBLE
        else:
            p = PL_UNLIKELY
    out["plaus"] = cap_untraded(p)
    return out


# ---------------------------------------------------------------------------
# 2.9 candidate evaluation
# ---------------------------------------------------------------------------
BASE_INPUTS = dict(
    good="paper", P0=30.0, P=33.0, B=45333.0, S=40000.0, V0=600.0, r0=0.0, r1=-0.125,
    k=1.0, G1=8000.0, Gc=1500.0, G=9000.0, direction="i", verb=VERB_TRY, s=1,
    valid=1, owner=1, muted=0, shortage=0.0, tq=7.0, share=0.0,
    production=20000.0, consumption=18000.0, sep=0.95, a=0.5, u=1.0,
    hubs=[dict(px=26.0, headroom=3000.0, full=0)],
    rates_known=1, g_q=2, scan_weeks=0, income=400000.0, raise_on=0, g_con=0)


def mk(**over) -> Dict:
    d = dict(BASE_INPUTS)
    d["hubs"] = [dict(h) for h in BASE_INPUTS["hubs"]]
    d.update(over)
    return d


def evaluate(inp: Dict) -> Dict:
    c = mk(**inp)
    P0, B, S, V0, r0, r1, k = c["P0"], c["B"], c["S"], c["V0"], c["r0"], c["r1"], c["k"]
    s, direction = c["s"], c["direction"]
    G_lo, G_mid, G_hi = g_interval(c["G1"], c["Gc"], c["G"], c["g_con"])
    out: Dict = dict(G_lo=G_lo, G_hi=G_hi, k=k)
    # --- Unknown (2.9 item 1) ---
    unknown = []
    if not c["rates_known"]:
        unknown.append("rates unknown")
    if c["g_q"] == 0:
        unknown.append("no G scan")
    if c["scan_weeks"] > STALE_WEEKS:
        unknown.append("scan stale")
    if B <= 0 or S <= 0:
        unknown.append("no price")
    n0 = n0_certain(P0, V0, r0, r1, k) + 0.0      # + 0.0 normalises -0.0
    out["n0"] = n0
    mode = "req" if (n0 < 0 or (V0 == 0 and s > 0)) else "tol"
    out["mode"] = mode
    out.update(x_c=None, x_p=None, outcome=None, worst=n0, dprice_pp=None,
               prod_rev=None, buyer_cost=None, d1=None, rev_best=None, uncal=None, y_s=None, net_s=None)
    plaus = dict(plaus=PL_NA, amb=False, d1=None, rev_best=None, uncal=None)
    if not (B <= 0 or S <= 0):
        corners = [(g, m) for g in (G_lo, G_hi) for m in CORNER_M]
        def sol(g, m):
            return breakeven_piecewise(P0, B, S, V0, r0, r1, k, g, m, direction, s, mode)
        x_c = sol(G_mid, 1.0)
        vals = [sol(g, m) for g, m in corners]
        if mode == "req":
            x_p = None if any(v is None for v in vals) else max(vals)
        else:
            fin = [v for v in vals if v is not None]
            x_p = min(fin) if fin else None
        out["x_c"], out["x_p"] = x_c, x_p
        if mode == "req":
            out["outcome"] = "never_pays" if x_p is None else "pays_if"
        else:
            out["outcome"] = (("pays_even_if_all_lost" if s < 0 else "pays_always")
                              if x_p is None else "pays_unless")
        if mode == "tol":
            out["worst"] = min(net_y(P0, B, S, V0, r0, r1, k, g, m, direction, -V0) for g, m in corners)
        # other effects (2.10): at central x* (or x = 0)
        xe = x_c if (mode == "req" and x_c is not None) else 0.0
        y = s * xe
        f0 = f_dev(B, S)
        f1 = f_dev(B, S + y) if direction == "i" else f_dev(B + y, S)
        dP = P0 * (f1 - f0)
        out["dprice_pp"] = 100.0 * (f1 - f0)
        out["prod_rev"] = c["production"] * dP
        out["buyer_cost"] = (c["consumption"] - G_mid) * dP
        plaus = plausibility(c, n0, mode, x_p)
        out["d1"], out["rev_best"], out["uncal"] = plaus["d1"], plaus["rev_best"], plaus["uncal"]
        if s > 0 and plaus["rev_best"] is not None and plaus["rev_best"] > 0:      # SR15
            out["y_s"] = settle_volume(P0, B, S, direction, plaus["rev_best"])
            out["net_s"] = net_y(P0, B, S, V0, r0, r1, k, G_mid, 1.0, direction, out["y_s"])
    out["worst_pct_income"] = (abs(out["worst"]) / c["income"]) if c["income"] > 0 else None
    # --- Blocked (2.9 item 2) ---
    blocked = []
    if not c["valid"]:
        blocked.append("native control rejects")
    if not c["owner"]:
        blocked.append("not market owner")
    if c["muted"]:
        blocked.append("muted")
    lowers_imports = direction == "i" and s < 0
    raises_exports = direction == "e" and s > 0
    if c["shortage"] > 0 and (lowers_imports or raises_exports):
        blocked.append("shortage")
    # --- recommendable by default / Raise setting ---
    verb = c["verb"]
    out["recommendable"] = int(verb == VERB_CUT or (verb == VERB_TRY and direction == "i")
                               or (verb == VERB_RAISE and bool(c["raise_on"])))
    out["rev_step"] = int(direction == "e" and verb == VERB_RAISE and n0 > 0
                          and plaus["d1"] is not None and plaus["d1"] >= AT_MIN_DESIRABILITY_MAINTAIN)
    # --- posture ---
    reason = ""
    if unknown:
        posture, pl, reason = POSTURE_UNKNOWN, PL_NA, "; ".join(unknown)
    elif blocked:
        posture, pl, reason = POSTURE_BLOCKED, PL_NA, "; ".join(blocked)
    elif c["r1"] == c["r0"]:
        # S2 2.3 rule: a step that leaves the rate unchanged (e.g. any tariff step under Free Trade) has no fiscal effect:
        # never Go/Test, never recommendable (plausibility n/a -> code 40)
        posture, pl, reason = POSTURE_AVOID, PL_NA, "no fiscal effect"
    else:
        pl = plaus["plaus"]
        x_ok = out["x_p"] is not None
        if plaus["amb"]:
            posture, reason = POSTURE_AVOID, "uncalibrated band (Test withheld)"
        elif mode == "tol" and n0 >= 0:
            if pl == PL_LIKELY:
                posture, reason = POSTURE_GO, "pays if nothing moves, trade survives"
            elif pl == PL_POSSIBLE:
                posture = POSTURE_TEST
            else:
                posture, reason = POSTURE_AVOID, "trade shrinks"
        else:   # mode 'req' (n0 < 0, or untraded Try with n0 = 0)
            if x_ok and pl in (PL_LIKELY, PL_POSSIBLE):
                # SR15 rejection removed in S3 3.1.1: trades hold steady at positive earnings (log evidence), so the settle point is not a growth limit
                posture = POSTURE_TEST
            else:
                posture = POSTURE_AVOID
                reason = "never pays" if not x_ok else "implausible response"
    out.update(posture=posture, plaus=pl, code=posture * 10 + pl, reason=reason)
    out["amb"] = int(bool(plaus["amb"]))
    out["score"] = n0                  # SR16 withdrawn in S3 3.1.1: ranking score is n0 again
    return out


# ---------------------------------------------------------------------------
# Scorecard: cap pass, per-direction recommendation, hidden revenue steps
# ---------------------------------------------------------------------------
def scorecard(cands: List[Dict], raise_on: int, cap: float, income: float) -> Dict:
    """cands: list of dicts {id, inputs}.  Total cost cap (design 2.9 item 4): Test
    candidates with n0 < 0 are ranked by pessimistic n0 (= n0: the certain part does
    not depend on the corner; SPEC-READING: cheapest first, i.e. n0 descending, ties by
    list order) and admitted while the running sum of |n0| <= cap x weekly income;
    the first one that would exceed it and every later one become Avoid 'over cap'."""
    res = []
    for cd in cands:
        inp = dict(cd["inputs"])
        inp["raise_on"] = raise_on
        inp["income"] = income
        r = evaluate(inp)
        r["id"], r["direction"], r["verb"] = cd["id"], inp.get("direction", "i"), inp.get("verb", VERB_TRY)
        res.append(r)
    tests = [r for r in res if r["posture"] == POSTURE_TEST and r["n0"] < 0]
    order = sorted(range(len(tests)), key=lambda i: (-tests[i]["n0"], i))
    budget, run, admitted, stopped = cap * income, 0.0, 0, False
    for i in order:
        r = tests[i]
        if not stopped and run + abs(r["n0"]) <= budget + 1e-9:
            run += abs(r["n0"])
            admitted += 1
        else:
            stopped = True
            r["posture"], r["code"], r["reason"] = POSTURE_AVOID, POSTURE_AVOID * 10 + r["plaus"], "over cap"
    rec = {}
    for d in ("i", "e"):
        pool = [r for r in res if r["direction"] == d and r["recommendable"]
                and r["posture"] in (POSTURE_GO, POSTURE_TEST)]
        pool.sort(key=lambda r: (r["posture"], -r["n0"]))
        rec[d] = pool[0]["id"] if pool else "Hold"
    hidden = sum(1 for r in res if r["rev_step"] and not raise_on)
    return dict(codes={r["id"]: r["code"] for r in res}, rec_i=rec["i"], rec_e=rec["e"],
                cap_n=admitted, cap_m=len(tests), hidden_rev=hidden,
                results=res)


# ---------------------------------------------------------------------------
# Property test: breakeven_piecewise vs bisection on random cases
# ---------------------------------------------------------------------------
def random_solver_case(rng) -> Dict:
    direction = rng.choice("ie")
    P0 = rng.uniform(10, 80)
    B = math.exp(rng.uniform(math.log(2000), math.log(100000)))
    S = math.exp(rng.uniform(math.log(2000), math.log(100000)))
    mover = S if direction == "i" else B
    V0 = 0.0 if rng.random() < 0.05 else rng.uniform(0, 0.6) * mover
    rates = [x * 0.0625 for x in range(-8, 9)]
    r0, r1 = rng.choice(rates), rng.choice(rates)
    k = rng.uniform(0.25, 1.0) if rng.random() < 0.5 else 1.0
    G = rng.uniform(0, 1.5) * max(B, S) * rng.choice([0.05, 0.3, 1.0])
    m = rng.choice(CORNER_M)
    s = rng.choice((1, -1))
    n0 = n0_certain(P0, V0, r0, r1, k)
    mode = "req" if (n0 < 0 or (V0 == 0 and s > 0)) else "tol"
    return dict(P0=P0, B=B, S=S, V0=V0, r0=r0, r1=r1, k=k, G=G, m=m,
                direction=direction, s=s, mode=mode)


def property_test(n: int = 10000, seed: int = 20261204, tol: float = 0.1) -> Dict:
    import random
    rng = random.Random(seed)
    worst, bad, none_agree, both_val = 0.0, [], 0, 0
    worst_case = None
    for i in range(n):
        p = random_solver_case(rng)
        a = breakeven_piecewise(**p)
        b = breakeven_bisect(**p)
        if a is None and b is None:
            none_agree += 1
            continue
        if a is None or b is None:
            bad.append((p, a, b))
            continue
        both_val += 1
        dlt = abs(a - b)
        if dlt > worst:
            worst, worst_case = dlt, (p, a, b)
        if dlt > tol:
            bad.append((p, a, b))
    return dict(n=n, worst=worst, bad=bad, none_agree=none_agree, both_val=both_val,
                worst_case=worst_case)


# ---------------------------------------------------------------------------
# v1.2 cases: shared by the offline tests and by tools/tl_cases.json (the in-game
# self-test reproduces every entry: codes exact, money max(0.5, 0.1 %), volumes
# max(0.5, 0.1 %)).
# ---------------------------------------------------------------------------
def H(px: float, headroom: float = 3000.0, full: int = 0) -> List[Dict]:
    return [dict(px=px, headroom=headroom, full=full)]


MONEY_KEYS = ("n0", "worst", "rev_best", "d1", "G_lo", "G_hi", "k", "net_s")
VOLUME_KEYS = ("x_c", "x_p", "y_s")
CODE_KEYS = ("code", "posture", "plaus", "mode", "outcome", "recommendable", "rev_step")
PP_KEYS = ("dprice_pp",)
CAND_KEYS = ["code", "posture", "plaus", "mode", "outcome", "recommendable", "rev_step",
             "n0", "x_c", "x_p", "worst", "dprice_pp", "d1", "rev_best", "G_lo", "G_hi", "k", "y_s", "net_s"]
TOL_RULES = {"money": "max(0.5, 0.001*|expected|)", "volume": "max(0.5, 0.001*|expected|)",
             "pp": "0.01", "codes": "exact"}


def tol_for(key: str, v):
    if v is None or key in CODE_KEYS:
        return "exact"
    if key in PP_KEYS:
        return 0.01
    return max(0.5, 0.001 * abs(v))


def build_cases() -> List[Dict]:
    cs: List[Dict] = []

    def cand(cid, desc, expect=None, **over):
        cs.append(dict(id=cid, type="candidate", description=desc, inputs=mk(**over),
                       expect=expect or {}))

    def solver(cid, desc, expect, **p):
        cs.append(dict(id=cid, type="solver", description=desc, inputs=p, expect=expect))

    def kcase(cid, desc, expect, **p):
        cs.append(dict(id=cid, type="k", description=desc, inputs=p, expect=expect))

    # 1. FIXED-POINT ANCHOR (paper, design 3.5): must be case 1.
    cand("S2-001-anchor", "Fixed-point anchor: paper P0 30, B 45333, S 40000, imports V0 600, "
         "Low tariffs under protectionism (r0 +12.5 %) -> No tariffs, G 9000, m 1, k 1: x* = 396.04",
         expect=dict(n0=(-2250.0, 0.01), mode="req", x_c=(396.0, 1.0), outcome="pays_if", code=32),
         verb=VERB_CUT, r0=0.125, r1=0.0, s=1, hubs=H(20.0))
    # 2-3. Try (import), central vs pessimistic corner, plausibility likely / headroom
    cand("S2-002-try-import-likely", "Import Try (neutral -> Low subvention), G 16000: x* central 353.8, pessimistic "
         "(G_lo 12960, m 0.6) 2439.9; hub headroom 3000 covers it -> Test, likely",
         expect=dict(x_c=(353.75, 1.0), x_p=(2439.89, 2.5), code=31, outcome="pays_if"),
         G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    cand("S2-003-try-headroom-short", "Same with V0 800: x*_pess 3926 exceeds headroom 3000 -> possible",
         expect=dict(x_p=(3926.35, 4.0), code=32), V0=800.0, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    cand("S2-004-try-pess-never", "G 12000: central x* 594 exists, pessimistic corner never pays -> Avoid",
         expect=dict(x_c=(593.98, 1.0), x_p=None, outcome="never_pays", code=42),
         G1=10800.0, Gc=1500.0, G=12000.0, hubs=H(24.0))
    cand("S2-005-try-capacity-full", "Try with every D>=50 hub full: 2x rule -> possible (Test)",
         expect=dict(code=32), G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0, 3000.0, 1))
    # 6. exports
    cand("S2-006-export-try", "Export Try (raises B, price up, transfer paid): never pays, not recommendable -> Avoid",
         expect=dict(x_c=None, x_p=None, outcome="never_pays", code=42, recommendable=0),
         direction="e", verb=VERB_TRY, r0=0.0, r1=-0.125, hubs=H(40.0))
    cand("S2-007-export-raise-revenue", "Export Raise (neutral -> Low tariff): revenue step, pays even if all volume lost, "
         "D1>=25 -> Go (not recommendable while Raise off, counted as hidden revenue step)",
         expect=dict(n0=(2250.0, 0.01), outcome="pays_even_if_all_lost", code=21, rev_step=1, recommendable=0),
         direction="e", verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, hubs=H(50.0))
    cand("S2-008-export-cut-subsidy", "Export Cut from Low subvention to neutral (s=-1): n0>0, tolerance mode",
         expect=dict(n0=(2250.0, 0.01), mode="tol"),
         direction="e", verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(50.0))
    # 9-10. tolerance
    cand("S2-009-cut-subvention-tolerance", "Import Cut Low subvention -> neutral: n0 +2250, tolerance x+ central 388.4 / "
         "pessimistic 339.8 (G_hi, m 1), D1 52.5 -> Go",
         expect=dict(n0=(2250.0, 0.01), mode="tol", x_c=(388.35, 1.0), x_p=(339.75, 1.0), code=21, outcome="pays_unless"),
         verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(18.0))
    cand("S2-010-raise-import-go", "Import Raise (neutral -> Low tariff) with the Raise setting on: Go, recommendable",
         expect=dict(x_c=(236.31, 1.0), x_p=(217.35, 1.0), code=21, recommendable=1),
         verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, raise_on=1, hubs=H(18.0))
    cand("S2-011-tolerance-all-lost", "G 0: tariff raise pays even if all volume is lost (x+ none)",
         expect=dict(x_c=None, x_p=None, outcome="pays_even_if_all_lost", worst=(0.0, 0.5)),
         verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, G1=0.0, Gc=0.0, G=0.0, hubs=H(18.0))
    # 12-13. Free Trade rows
    cand("S2-012-free-trade-cut", "Free Trade: Cut from a tariff level, rates 0 -> n0 = 0, price effect only, pays always",
         expect=dict(code=40, n0=(0.0, 0.01), outcome="pays_always", dprice_pp=(0.0, 0.01)),   # S2 2.3: code 40 (no fiscal effect)
         verb=VERB_CUT, r0=0.0, r1=0.0, s=1, hubs=H(18.0))
    cand("S2-013-free-trade-raise", "Free Trade: Raise shows +GBP 0 (n0 = 0); any fall of volume costs (x+ = 0)",
         expect=dict(code=40, n0=(0.0, 0.01), x_p=(0.0, 0.5), mode="tol"),   # S2 2.3: code 40 (no fiscal effect)
         verb=VERB_RAISE, r0=0.0, r1=0.0, s=-1, hubs=H(18.0))
    # 14. V0 = 0
    cand("S2-014-untraded-try", "V0 = 0 (untraded): n0 = 0, x* in absolute units, never Go (possible at best) -> Test",
         expect=dict(n0=(0.0, 0.01), mode="req", code=32),
         V0=0.0, G1=18000.0, Gc=1500.0, G=20000.0, hubs=H(24.0))
    # Stage 3: construction goods (SR17) and the settle point (SR15). Mexico May 1839 iron: P 70 (ceiling), hub 70, G1 4, G 205.
    IRON = dict(good="iron", P0=40.0, P=70.0, B=330.0, S=160.0, V0=75.0, r0=0.0, r1=-0.2, k=1.0, G1=4.0, Gc=201.0, G=205.0,
                tq=5.0, production=85.0, consumption=330.0, sep=0.0, hubs=H(70.0, 1675.0))
    cand("S3-001-construction-good-reliable", "Reliable construction split (g_con 1): the cautious G keeps construction -> Test",
         expect=dict(posture=POSTURE_TEST), g_con=1, **IRON)
    cand("S3-002-construction-good-unreliable", "Same good, split not reliable (g_con 0): G_lo = 0.9 G1 -> never pays -> Avoid",
         expect=dict(posture=POSTURE_AVOID), g_con=0, **IRON)
    cand("S3-003-settle-point-ignored", "Central x* 354 above the settle point 157 (revenue 0.1/unit): the settle point no longer rejects, Test (code 31)",
         expect=dict(code=31), G1=14400.0, Gc=1500.0, G=16000.0, sep=0.0, hubs=H(36.65))
    cand("S2-015-untraded-never-go", "V0 = 0 Cut-type step on untraded good with n0 = 0: never Go",
         expect=dict(posture=POSTURE_TEST),
         verb=VERB_CUT, V0=0.0, r0=0.125, r1=0.0, s=1, hubs=H(18.0))   # S2 2.3: was r0 = r1 = 0, which is now 'no fiscal effect'
    # 16. beyond the clamp
    cand("S2-016-beyond-clamp", "S >= 2B: price already at the -75 % floor, extra volume moves no price: pure cost -> never pays, Avoid",
         expect=dict(x_c=None, x_p=None, outcome="never_pays", dprice_pp=(0.0, 0.001), code=42),
         B=10000.0, S=25000.0, P=7.5, hubs=H(0.0))
    # 17-21. Blocked
    cand("S2-017-not-owner", "Not the market owner: Blocked, numbers still shown",
         expect=dict(code=10, x_c=(353.75, 1.0)), owner=0, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    cand("S2-018-isvalid", "Cooldown/grace: IsValid bit 0 -> Blocked", expect=dict(code=10),
         valid=0, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    cand("S2-019-muted", "Muted good: Blocked in the oracle", expect=dict(code=10), muted=1,
         G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    cand("S2-020-shortage-raise", "Shortage > 0 and the step lowers imports (Raise): Blocked",
         expect=dict(code=10), verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, shortage=0.2, hubs=H(18.0))
    cand("S2-021-shortage-try-ok", "Shortage > 0 but the step raises imports (Try): not blocked; +300 x shortage in D",
         expect=dict(code=31, d1=(117.12, 0.2)), shortage=0.2, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    # 22-26. Unknown
    cand("S2-022-b-zero", "B = 0: no price model -> Unknown, no numbers", expect=dict(code=0, x_c=None),
         B=0.0, hubs=H(24.0))
    cand("S2-023-s-zero", "S = 0: no price model -> Unknown", expect=dict(code=0), S=0.0, hubs=H(24.0))
    cand("S2-024-stale", "Scan older than 2 weeks -> Unknown", expect=dict(code=0), scan_weeks=3, hubs=H(24.0))
    cand("S2-025-g-q0", "No G scan (q0) -> Unknown", expect=dict(code=0), g_q=0, hubs=H(24.0))
    cand("S2-026-rates-unknown", "Rates unknown -> Unknown", expect=dict(code=0), rates_known=0, hubs=H(24.0))
    # 27. P6 paper negative
    cand("S2-027-p6-paper-negative", "P6 paper negative: 12.5 % subvention but revenue -GBP 9/unit (Pin 45.75): "
         "no hub can profit -> unlikely, Avoid regardless of calibration",
         expect=dict(rev_best=(-9.0, 0.01), code=43), G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(45.75))
    cand("S2-028-p6-uncalibrated", "Same, uncalibrated (separation 0): sign of revenue needs no calibration -> unlikely",
         expect=dict(code=43), sep=0.0, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(45.75))
    # 29-30. uncal band
    cand("S2-029-uncal-band", "Uncalibrated, D1 in the unknown band: Test withheld -> possible (uncal.), Avoid",
         expect=dict(code=42), sep=0.0, G1=14400.0, Gc=1500.0, G=16000.0, r1=-0.01, hubs=H(25.0))
    cand("S2-030-uncal-clear", "Uncalibrated but D1 far above the band (a priori constants): likely stands, 'uncal.'",
         expect=dict(code=31), sep=0.0, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    # 31-33. plausibility classes
    cand("S2-031-d-mid-traded", "25 <= D1 < 50 on a traded good: possible", expect=dict(code=32, d1=(45.5, 0.1)),
         verb=VERB_CUT, r0=0.125, r1=0.0, s=1, hubs=H(20.0))
    cand("S2-032-d-mid-untraded", "25 <= D1 < 50 on an untraded good: unlikely",
         expect=dict(code=43, d1=(37.3125, 0.01)), V0=0.0, r1=-0.0625, hubs=H(26.0))
    cand("S2-033-d-low", "D1 < 25: unlikely (volume response will not happen)", expect=dict(code=43),
         verb=VERB_CUT, r0=0.125, r1=0.0, s=1, hubs=H(27.0))
    cand("S2-034-tol-shrink-possible", "n0 >= 0, D1 < 25, x+ (339.8) >= V0/2: possible -> Test",
         expect=dict(code=32, x_p=(339.75, 1.0)), verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(28.0))
    cand("S2-035-tol-shrink-unlikely", "n0 >= 0, D1 < 25, x+ (217) < V0/2: unlikely -> Avoid",
         expect=dict(code=43), verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, hubs=H(22.0))
    cand("S2-036-tol-shrink-survives", "n0 >= 0, D1 < 25 but x+ >= V0 (pays even at zero volume): likely -> Go",
         expect=dict(code=21), verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, G1=0.0, Gc=0.0, G=0.0, hubs=H(22.0))
    cand("S2-037-absent-good", "Absent good (production + consumption = 0): x20 on the subvention term",
         expect=dict(d1=(294.625, 0.1)), production=0.0, consumption=0.0, V0=0.0, G1=14400.0, Gc=1500.0, G=16000.0,
         hubs=H(24.0))
    cand("S2-038-share-term", "Share of opposite-direction world trade 0.02: -1000 x share = -20 in D",
         expect=dict(d1=(37.12, 0.2)), share=0.02, G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    # 39-41. k
    cand("S2-039-customs-union-k", "Customs union: k = 0.25 (clamp) scales n0 to -562.5; anchor-like Cut",
         expect=dict(n0=(-562.5, 0.01), x_c=(98.28, 1.0), k=(0.25, 0.001)),
         verb=VERB_CUT, r0=0.125, r1=0.0, s=1, k=0.25, hubs=H(18.0))
    cand("S2-040-k-neutral-fallback", "Neutral current level, last known k 0.6 used: Try n0 = -1350",
         expect=dict(n0=(-1350.0, 0.01), k=(0.6, 0.001)), k=0.6, hubs=H(24.0))
    cand("S2-041-g-interval", "G interval: G1 8470 -> G_lo 7623, G_hi 1.1*8470 + Gc (tooltip-style numbers)",
         expect=dict(G_lo=(7623.0, 0.01), G_hi=(10817.0, 0.01)), G1=8470.0, Gc=1500.0, G=9000.0, hubs=H(24.0))
    cand("S2-060-no-fiscal-effect", "Free Trade, import Raise: the tariff step leaves the rate at 0 (r0 = r1 = 0) -> Avoid "
         "'no fiscal effect' (code 40), never Go/Test, not recommendable",
         expect=dict(code=40, posture=4, n0=(0.0, 0.01)), verb=VERB_RAISE, r0=0.0, r1=0.0, s=-1, V0=500.0, hubs=H(18.0))
    # k helper
    kcase("S2-042-k-measured", "k = tx/(r0 P0 V0): tx 2000 on 0.125*30*600 = 2250 -> 0.8889",
          dict(k=(0.8889, 0.0005), flag="measured"), tx=2000.0, r0=0.125, P0=30.0, V0=600.0, last_k=None)
    kcase("S2-043-k-union-floor", "Customs union: tx tiny -> clamped to 0.25", dict(k=(0.25, 1e-9), flag="measured"),
          tx=100.0, r0=0.125, P0=30.0, V0=600.0, last_k=None)
    kcase("S2-044-k-cap-one", "tx above rate x volume x base -> clamped to 1", dict(k=(1.0, 1e-9), flag="measured"),
          tx=5000.0, r0=0.125, P0=30.0, V0=600.0, last_k=None)
    kcase("S2-045-k-subsidy", "Subsidy side: tx -1500 on r0 -0.125 -> 0.6667", dict(k=(0.6667, 0.0005), flag="measured"),
          tx=-1500.0, r0=-0.125, P0=30.0, V0=600.0, last_k=None)
    kcase("S2-046-k-neutral-last", "Neutral: last known k 0.6 reused", dict(k=(0.6, 1e-9), flag="last known"),
          tx=0.0, r0=0.0, P0=30.0, V0=600.0, last_k=0.6)
    kcase("S2-047-k-neutral-none", "Neutral, never seen: k 1 tagged split unverified",
          dict(k=(1.0, 1e-9), flag="split unverified"), tx=0.0, r0=0.0, P0=30.0, V0=600.0, last_k=None)
    # solver fixtures (each piece type)
    solver("S2-048-solver-hyperbolic-import", "Paper worked example, hyperbolic piece (imports, B = S)",
           dict(x=(45.4545, 0.5)), P0=30.0, B=10000.0, S=10000.0, V0=500.0, r0=0.0, r1=-0.05, k=1.0, G=8000.0,
           m=1.0, direction="i", s=1, mode="req")
    solver("S2-049-solver-linear-import", "Linear piece (S > B): closed form", dict(x=(45.4545, 0.5)),
           P0=30.0, B=10000.0, S=12000.0, V0=500.0, r0=0.0, r1=-0.05, k=1.0, G=8000.0, m=1.0, direction="i", s=1,
           mode="req")
    solver("S2-050-solver-export-required", "Export required response (convex hyperbolic piece): tariff cut 25 -> 12.5 %, "
           "transfer gain per unit beats the price cost at x = 759.4",
           dict(x=(759.36, 0.76)), P0=30.0, B=9000.0, S=10000.0, V0=500.0, r0=0.25, r1=0.125, k=1.0, G=500.0,
           m=1.0, direction="e", s=1, mode="req")
    solver("S2-051-solver-first-root", "First root only: net climbs through 0 at 695.4, peaks, falls back through 0 near "
           "16167 once the price hits the -75 % floor; only the first crossing counts",
           dict(x=(695.38, 0.7)), P0=30.0, B=10000.0, S=9000.0, V0=500.0, r0=0.0, r1=-0.1, k=1.0, G=2000.0,
           m=1.0, direction="i", s=1, mode="req")
    solver("S2-052-solver-tolerance-import", "Import tolerance x+ (hyperbolic piece, s = -1)",
           dict(x=(32.37, 0.5)), P0=30.0, B=12000.0, S=10000.0, V0=500.0, r0=0.0, r1=0.05, k=1.0, G=8000.0,
           m=1.0, direction="i", s=-1, mode="tol")
    # scorecards
    def sc(cid, desc, expect, raise_on, cap, income, cands):
        cs.append(dict(id=cid, type="scorecard", description=desc, expect=expect,
                       inputs=dict(raise_on=raise_on, cap=cap, income=income,
                                   candidates=[dict(id=i, inputs=mk(**o)) for i, o in cands])))
    TRY = dict(G1=14400.0, Gc=1500.0, G=16000.0, hubs=H(24.0))
    sc("S2-053-cap-pass", "Total cap: 4 Test candidates, cap 1 % of income 400k = 4000; ranked by n0, admitted while the "
       "running sum <= 4000 -> 2 of 4 within cap, rest Avoid over cap",
       dict(codes={"v200": 31, "v400": 31, "v600": 41, "v800": 42}, rec_i="v200", rec_e="Hold", cap_n=2, cap_m=4,
            hidden_rev=0), 0, 0.01, 400000.0,
       [("v600", dict(TRY, V0=600.0)), ("v200", dict(TRY, V0=200.0)), ("v800", dict(TRY, V0=800.0)),
        ("v400", dict(TRY, V0=400.0))])
    sc("S2-054-raise-off", "Raise setting off: Go candidates exist (import Raise, export revenue Raise) but are not "
       "recommended; Cut (Go) is; header counts 1 hidden revenue step",
       dict(codes={"i_cut": 21, "i_raise": 21, "e_raise": 21}, rec_i="i_cut", rec_e="Hold", cap_n=0, cap_m=0,
            hidden_rev=1), 0, 0.02, 400000.0,
       [("i_cut", dict(verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(18.0))),
        ("i_raise", dict(verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, V0=500.0, hubs=H(18.0))),
        ("e_raise", dict(direction="e", verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, hubs=H(50.0)))])
    sc("S2-055-raise-on", "Raise setting on: the export revenue Raise is recommended (only Go in e); import Raise (n0 "
       "2250 x 500/600 = 1875) loses to Cut (n0 2250)",
       dict(codes={"i_cut": 21, "i_raise": 21, "e_raise": 21}, rec_i="i_cut", rec_e="e_raise", cap_n=0, cap_m=0,
            hidden_rev=0), 1, 0.02, 400000.0,
       [("i_cut", dict(verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(18.0))),
        ("i_raise", dict(verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, V0=500.0, hubs=H(18.0))),
        ("e_raise", dict(direction="e", verb=VERB_RAISE, r0=0.0, r1=0.125, s=-1, hubs=H(50.0)))])
    sc("S2-056-go-over-test", "Go beats Test: import Cut (Go) recommended over Try (Test); export Try never recommended",
       dict(codes={"i_try": 31, "i_cut": 21, "e_try": 42}, rec_i="i_cut", rec_e="Hold", cap_n=1, cap_m=1,
            hidden_rev=0), 0, 0.02, 400000.0,
       [("i_try", dict(TRY)), ("i_cut", dict(verb=VERB_CUT, r0=-0.125, r1=0.0, s=-1, hubs=H(18.0))),
        ("e_try", dict(direction="e", verb=VERB_TRY, r0=0.0, r1=-0.125, hubs=H(40.0)))])
    sc("S2-057-hold", "Nothing recommendable (all Avoid / Blocked): Hold in both directions",
       dict(codes={"i_p6": 43, "i_blocked": 10}, rec_i="Hold", rec_e="Hold", cap_n=0, cap_m=0, hidden_rev=0),
       0, 0.02, 400000.0,
       [("i_p6", dict(TRY, hubs=H(45.75))), ("i_blocked", dict(TRY, owner=0))])
    sc("S2-058-max-level-single", "At max subvention only one adjacent candidate (Cut): Test, recommended, rec_e Hold",
       dict(codes={"i_cut": 21}, rec_i="i_cut", rec_e="Hold", cap_n=0, cap_m=0, hidden_rev=0), 0, 0.02, 400000.0,
       [("i_cut", dict(verb=VERB_CUT, r0=-0.5, r1=-0.25, s=-1, hubs=H(18.0)))])
    sc("S2-059-tie-by-n0", "Two Test candidates: higher (less negative) n0 wins the direction",
       dict(codes={"a": 31, "b": 31}, rec_i="b", rec_e="Hold", cap_n=2, cap_m=2, hidden_rev=0), 0, 0.05, 400000.0,
       [("a", dict(TRY, V0=600.0)), ("b", dict(TRY, V0=400.0))])
    return cs


def candidate_outputs(r: Dict) -> Dict:
    return {k: r.get(k) for k in CAND_KEYS}


def eval_case(cs: Dict) -> Dict:
    """Run one case through the oracle; returns the expected-output block."""
    t = cs["type"]
    if t == "candidate":
        return candidate_outputs(evaluate(cs["inputs"]))
    if t == "k":
        kk, flag = k_share(**cs["inputs"])
        return dict(k=kk, flag=flag)
    if t == "solver":
        return dict(x=breakeven_piecewise(**cs["inputs"]))
    if t == "scorecard":
        i = cs["inputs"]
        sc = scorecard(i["candidates"], i["raise_on"], i["cap"], i["income"])
        return dict(codes=sc["codes"], rec_i=sc["rec_i"], rec_e=sc["rec_e"], cap_n=sc["cap_n"],
                    cap_m=sc["cap_m"], hidden_rev=sc["hidden_rev"])
    raise ValueError(t)


def _round(v):
    if isinstance(v, float):
        return round(v, 6) + 0.0
    if isinstance(v, dict):
        return {k: _round(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_round(x) for x in v]
    return v


def tolerances(t: str, exp: Dict) -> Dict:
    if t == "scorecard":
        return {"codes": "exact", "counts": "exact"}
    if t == "k":
        return {"k": 0.001, "flag": "exact"}
    if t == "solver":
        return {"x": tol_for("x_c", exp.get("x"))}
    return {k: tol_for(k, exp.get(k)) for k in CAND_KEYS}


def emit_cases(path: str) -> None:
    cases = build_cases()
    out = []
    for cs in cases:
        exp = eval_case(cs)
        out.append(dict(id=cs["id"], description=cs["description"], type=cs["type"],
                        inputs=_round(cs["inputs"]), expected=_round(exp),
                        tolerance=_round(tolerances(cs["type"], exp))))
    anchor_fx = breakeven_fx(30.0, 45333.0, 40000.0, 600.0, 0.125, 0.0, 1.0, 9000.0, 1.0)
    out[0]["expected"]["x_fixedpoint"] = round(anchor_fx, 6)
    out[0]["tolerance"]["x_fixedpoint"] = 1.0
    out[0]["tolerance"]["x_c"] = 1.0          # anchor: 396 +- 1
    meta = dict(
        version=ORACLE_VERSION, date=ORACLE_DATE, generated_by="tools/tl_reference_model.py --emit-cases",
        codes=dict(posture={str(v): k for k, v in POSTURE_CODES.items()},
                   plausibility={str(v): k for k, v in PLAUS_CODES.items()},
                   code="posture*10 + plausibility", verb={str(v): k for k, v in VERB_CODES.items()},
                   direction={"i": "imports", "e": "exports"}),
        tolerances=TOL_RULES,
        solver=dict(newton_steps=NEWTON_STEPS, corners_m=list(CORNER_M),
                    g_interval="G_lo = 0.9*G1, G_mid = G, G_hi = 1.1*G1 + Gc",
                    modes={"req": "x* : first x with net(s x) >= 0 (n0 < 0)",
                           "tol": "x+ : first x with net(s x) < 0 (n0 >= 0)"}),
        case_types=dict(candidate="full evaluate(); inputs are every scalar plus hubs[]", k="k_share()",
                        solver="breakeven_piecewise()", scorecard="scorecard(): cap pass, recommendations"),
        hubs="hubs[]: px = price of the other side at the hub (Pin_h = world price x advantage for imports, "
             "Pout_h for exports), headroom = free capacity units/week, full = 1 if capacity is full; "
             "revenue/unit = P - px - r1*P0 (imports) or px - P - r1*P0 (exports)",
        inputs="P0 base price, P observed price, B/S buy/sell orders, V0 current volume in the direction, r0/r1 signed "
               "effective rates (+ tariff, - subvention), k treasury share, G1/Gc/G class-1, construction, published G, "
               "s step direction (+1 toward subsidy, -1 toward tariff), verb 1/2/3, valid/owner/muted flags, shortage "
               "ratio, tq traded quantity, share, production/consumption, sep/a/u plausibility calibration "
               "(sep >= 0.9 uses a,u; else a priori a = 1/(0.25 P0), u = 100), rates_known, g_q, scan_weeks, "
               "income, raise_on",
        anchor="S2-001-anchor must be first; x_c 396.04 (float), x_fixedpoint 396.04 (1e-5 mandated order)")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(dict(meta=meta, cases=out), fh, indent=1, ensure_ascii=False, sort_keys=False)
        fh.write("\n")


# ---------------------------------------------------------------------------
# Regression cases
# ---------------------------------------------------------------------------
def approx(a: Optional[float], b: Optional[float], tol: float = 0.5) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol


CHECK_COUNT = [0]          # number of checks executed (v1.1 + v1.2)
PROPERTY_RESULT: Dict = {}


def run_tests() -> int:
    failures = 0
    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal failures
        CHECK_COUNT[0] += 1
        print(("PASS " if cond else "FAIL ") + name + (("  " + detail) if detail else ""))
        if not cond:
            failures += 1

    # 1. Price formula edge cases
    check("price: equal orders -> base", approx(market_price(30, 100, 100), 30.0, 1e-9))
    check("price: buy = 2x sell -> +75%", approx(market_price(30, 200, 100), 52.5, 1e-9))
    check("price: sell = 2x buy -> -75%", approx(market_price(30, 100, 200), 7.5, 1e-9))
    check("price: beyond 2x stays clamped", approx(market_price(30, 500, 100), 52.5, 1e-9))
    check("price: no sellers -> cap", approx(market_price(30, 100, 0), 52.5, 1e-9))
    check("price: no orders -> unknown", market_price(30, 0, 0) is None)

    # 2. Effective rates from law x level
    check("rate: mercantilism low import subvention = -5%",
          approx(effective_rate("law_mercantilism", "import", "low_subventions"), -0.05, 1e-9))
    check("rate: protectionism default low import tariff = +12.5%",
          approx(effective_rate("law_protectionism", "import", "low_tariffs"), 0.125, 1e-9))
    check("rate: free trade has no tariff even at max",
          approx(effective_rate("law_free_trade", "import", "max_tariffs"), 0.0, 1e-9))
    check("rate: free trade max import subvention = -50%",
          approx(effective_rate("law_free_trade", "import", "max_subventions"), -0.5, 1e-9))
    check("rate: state modifier -0.10 lowers protectionism low tariff to 10%",
          approx(effective_rate("law_protectionism", "import", "low_tariffs", -0.10), 0.10, 1e-9))

    # 3. Paper worked example (design doc 3.2): C=10,000 (B=S=10,000), G=8,000,
    #    imports 500 -> 600 under a 5% subvention, base 30, full transmission.
    s = Scenario("paper", 30, 10000, 10000, 500, 600, 0.0, -0.05, 8000)
    r = s.evaluate()
    check("paper: price falls 0.75 pp", approx(r["d_price_pp"], -0.75, 1e-6))
    check("paper: saving 1800", approx(r["procurement_saving"], 1800.0))
    check("paper: new cost 900", approx(r["d_transfer"], -900.0))
    check("paper: net +900", approx(r["net_direct"], 900.0))

    # 4. Same response, lower government share -> loss
    r = Scenario("paper", 30, 10000, 10000, 500, 600, 0.0, -0.05, 3000).evaluate()
    check("paper G=3000: net -225", approx(r["net_direct"], -225.0))

    # 5. Zero response: subvention paid on all existing units, no price gain
    r = Scenario("paper", 30, 10000, 10000, 500, 500, 0.0, -0.05, 8000).evaluate()
    check("zero response: net -750", approx(r["net_direct"], -750.0))

    # 6. Unknown G -> no point forecast, but a break-even share
    r = Scenario("paper", 30, 10000, 10000, 500, 600, 0.0, -0.05, None).evaluate()
    check("unknown G: net is None", r["net_direct"] is None)
    check("unknown G: break-even G = 4000", approx(r["gov_quantity_breakeven"], 4000.0))

    # 7. Incremental: 5% -> 10% must charge the *increment*, not the full new cost
    r = Scenario("paper", 30, 10000, 10000, 600, 700, -0.05, -0.10, 8000).evaluate()
    check("5->10%: transfer delta = -(0.10*30*700 - 0.05*30*600) = -1200",
          approx(r["d_transfer"], -1200.0))

    # 8. Tariff 12.5% -> 25% with volume collapsing 50%: revenue can fall
    r = Scenario("iron", 40, 5000, 5000, 1000, 500, 0.125, 0.25, 0).evaluate()
    check("tariff doubling with 50% volume loss: no extra revenue", approx(r["d_transfer"], 0.0))
    check("tariff doubling: price rises (fewer sell orders)", r["d_price_pp"] > 0)

    # 9. Break-even import increase (bisection on the nonlinear model)
    be = breakeven_import_increase(30, 10000, 10000, 500, -0.05, 8000)
    check("break-even dI for paper (G=8000) ~ 45.5 units", approx(be, 45.45, 0.2), f"got {be}")
    be2 = breakeven_import_increase(30, 10000, 10000, 500, -0.05, 3000)
    check("break-even dI for G=3000 ~ 142.9 units", approx(be2, 142.86, 0.3), f"got {be2}")
    check("break-even: impossible when G=0", breakeven_import_increase(30, 10000, 10000, 500, -0.05, 0) is None)

    # 10. Transmission 0.6 scales savings only
    r = Scenario("paper", 30, 10000, 10000, 500, 600, 0.0, -0.05, 8000, transmission=0.6).evaluate()
    check("transmission 0.6: saving 1080, net +180", approx(r["net_direct"], 180.0))

    # 11. Price cap: in a severe shortage extra imports may not move the price
    r = Scenario("steel", 50, 3000, 1000, 100, 200, 0.0, -0.10, 500).evaluate()
    check("shortage beyond cap: price unchanged, pure cost",
          approx(r["d_price_pp"], 0.0, 1e-9) and r["net_direct"] < 0)

    # 12. DiD: a 20% rise shared by all goods is not attributed to the policy
    d = did_log_change(500, 600, [100, 200, 300], [120, 240, 360])
    check("DiD: common shock removed", approx(d["did"], 0.0, 1e-9))
    d = did_log_change(500, 700, [100, 200, 300], [100, 210, 300])
    check("DiD: idiosyncratic rise retained", d["did"] > 0.25)

    # 13. Stage 0 observations (RaymondPC save, 1.15.3) - regression anchors
    r_rub = effective_rate("law_protectionism", "import", "high_subventions")
    check("P3 rubber: transfer = -125,500 (base basis)",
          approx(weekly_transfer(r_rub, 40, 12550), -125500.0, 0.01))
    check("P3 rubber 24 Feb: transfer = -123,400",
          approx(weekly_transfer(r_rub, 40, 12340), -123400.0, 0.01))
    check("P1 paper: formula price 23.694 (gui 23.694)",
          approx(market_price(30, 40390.452, 51709.433), 23.694, 0.002))
    check("P1 paper: script price from pricier -0.21 = 23.70",
          approx(script_price(30, -0.21), 23.70, 0.01))
    check("SRATES paper: protectionism low import subvention = 12.5 %",
          approx(effective_rate("law_protectionism", "import", "low_subventions"), -0.125, 1e-9))

    print(f"\n{failures} failure(s)")
    return failures




# ---------------------------------------------------------------------------
# v1.2 tests
# ---------------------------------------------------------------------------
def _match(got, want) -> bool:
    if isinstance(want, tuple):
        return got is not None and abs(got - want[0]) <= want[1]
    return got == want


def run_v12_tests() -> int:
    failures = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal failures
        CHECK_COUNT[0] += 1
        print(("PASS " if cond else "FAIL ") + name + (("  " + detail) if detail else ""))
        if not cond:
            failures += 1

    cases = build_cases()
    check("cases: anchor is case 1", cases[0]["id"] == "S2-001-anchor")
    check("cases: at least 25 new cases", len(cases) >= 25, f"{len(cases)} cases")
    check("cases: ids unique", len({c["id"] for c in cases}) == len(cases))

    for cs in cases:
        got = eval_case(cs)
        bad = [k for k, w in cs["expect"].items()
               if not _match(got.get(k) if cs["type"] != "solver" else got.get(k), w)]
        if cs["type"] == "scorecard":
            bad = [k for k, w in cs["expect"].items() if got.get(k) != w]
        detail = "" if not bad else " ".join(f"{k}: got {got.get(k)} want {cs['expect'][k]}" for k in bad)
        check(f"{cs['id']}: {cs['description'][:70]}", not bad, detail)
        # Independent cross-check of every solver number against the bisection reference.
        if cs["type"] == "candidate" and (got["x_c"] is not None or got["x_p"] is not None):
            c = mk(**cs["inputs"])
            Gl, Gm, Gh = g_interval(c["G1"], c["Gc"], c["G"], c["g_con"])
            base = dict(P0=c["P0"], B=c["B"], S=c["S"], V0=c["V0"], r0=c["r0"], r1=c["r1"], k=c["k"],
                        direction=c["direction"], s=c["s"], mode=got["mode"])
            ref_c = breakeven_bisect(G=Gm, m=1.0, **base)
            vals = [breakeven_bisect(G=g, m=m, **base) for g in (Gl, Gh) for m in CORNER_M]
            if got["mode"] == "req":
                ref_p = None if any(v is None for v in vals) else max(vals)
            else:
                fin = [v for v in vals if v is not None]
                ref_p = min(fin) if fin else None
            okc = (ref_c is None and got["x_c"] is None) or (ref_c is not None and got["x_c"] is not None
                                                            and abs(ref_c - got["x_c"]) <= 0.1)
            okp = (ref_p is None and got["x_p"] is None) or (ref_p is not None and got["x_p"] is not None
                                                            and abs(ref_p - got["x_p"]) <= 0.1)
            check(f"{cs['id']}: central and pessimistic x match bisection", okc and okp,
                  f"central {got['x_c']} ref {ref_c}; pess {got['x_p']} ref {ref_p}")

    for cs in cases:
        if cs["type"] != "solver":
            continue
        p = cs["inputs"]
        xs = eval_case(cs)["x"]
        Nf = lambda x: net_y(p["P0"], p["B"], p["S"], p["V0"], p["r0"], p["r1"], p["k"], p["G"], p["m"],
                             p["direction"], p["s"] * x)
        ref = breakeven_bisect(**p)
        okr = (xs is None and ref is None) or (xs is not None and ref is not None and abs(xs - ref) <= 0.1)
        okz = xs is None or (abs(Nf(xs)) < 1e-3 and (_pred(p["mode"], Nf(xs + 1e-3)) and not _pred(p["mode"], Nf(max(xs - 1e-3, 0.0)))))
        check(f"{cs['id']}: solver root is a first crossing and matches bisection", okr and okz,
              f"x {xs} ref {ref}")

    # structural identities
    c0 = mk(verb=VERB_CUT, r0=0.125, r1=0.0, s=1)
    n_a = net_y(30, 45333, 40000, 600, 0.125, 0.0, 1.0, 9000, 1.0, "i", 0.0)
    check("net(0) equals n0 = k (r1 - r0) P0 V0", approx(n_a, n0_certain(30, 600, 0.125, 0.0, 1.0), 1e-9))
    check("anchored price at y = 0 returns the observed price", approx(price_after(33.0, 30, 45333, 40000, 0.0, "i"), 33.0, 1e-9))
    check("imports lower the price, exports raise it",
          price_after(33.0, 30, 45333, 40000, 100.0, "i") < 33.0 < price_after(33.0, 30, 45333, 40000, 100.0, "e"))
    check("k multiplies the whole transfer term (n0 and slope)",
          approx(net_y(30, 45333, 40000, 600, 0.125, 0.0, 0.5, 0, 1.0, "i", 100.0),
                 0.5 * net_y(30, 45333, 40000, 600, 0.125, 0.0, 1.0, 0, 1.0, "i", 100.0), 1e-9))
    pe = breakeven_piecewise(30, 10000, 10000, 500, 0.0, -0.05, 1.0, 8000, 1.0, "i", 1, "req")
    check("paper G 8000: piecewise x* matches v1.1 bisection (45.45)",
          approx(pe, breakeven_import_increase(30, 10000, 10000, 500, -0.05, 8000), 0.01), f"got {pe}")
    check("G corners: G_lo/G_hi (G1 8000, Gc 1500)", g_interval(8000, 1500, 9000) == (7200.0, 9000, 10300.0))

    # anchor, float and fixed-point
    x = breakeven_piecewise(30, 45333, 40000, 600, 0.125, 0.0, 1.0, 9000, 1.0, "i", 1, "req")
    check("ANCHOR float x* = 396.04 (396 +- 1)", approx(x, 396.04, 1.0), f"got {x:.4f}")
    xf = breakeven_fx(30.0, 45333.0, 40000.0, 600.0, 0.125, 0.0, 1.0, 9000.0, 1.0)
    check("ANCHOR fixed-point (1e-5, mandated order) x* = 396 +- 1", approx(xf, 396.04, 1.0), f"got {xf:.5f}")
    check("fixed-point: net at x = 396.04 is ~0 (price term in the mandated order, vs transfer -2250)",
          approx(net_fx(30.0, 45333.0, 40000.0, 600.0, 0.125, 0.0, 1.0, 9000.0, 1.0, 396.04), 0.0, 2.0))

    # property test
    pt = property_test()
    check(f"property: piecewise vs bisection, {pt['n']} random cases, worst {pt['worst']:.2e} unit "
          f"({pt['both_val']} with roots, {pt['none_agree']} both None)", not pt["bad"] and pt["worst"] <= 0.1,
          f"{len(pt['bad'])} disagreements")
    PROPERTY_RESULT.update(worst=pt["worst"], n=pt["n"], both_val=pt["both_val"], none_agree=pt["none_agree"])
    n6 = 0
    import random as _random
    rng = _random.Random(20261204)
    for _ in range(10000):
        p = random_solver_case(rng)
        a, b = breakeven_piecewise(**p, steps=6), breakeven_bisect(**p)
        if not ((a is None and b is None) or (a is not None and b is not None and abs(a - b) <= 0.1)):
            n6 += 1
    print(f"INFO  with 6 Newton steps (design text) {n6} of 10000 cases of this seed exceed 0.1 unit; "
          f"NEWTON_STEPS = {NEWTON_STEPS} used")
    print(f"\n{failures} v1.2 failure(s)")
    return failures


def main(argv: Sequence[str]) -> int:
    emit = None
    if "--emit-cases" in argv:
        emit = argv[list(argv).index("--emit-cases") + 1]
    f = run_tests() + run_v12_tests()
    import tl_v2; f += 0 if tl_v2.selftest() else 1  # Stage B: v2 logic self-test (asserts on failure)
    print(f"\nTOTAL {CHECK_COUNT[0]} checks, {f} failure(s)")
    if f:
        return 1
    if emit:
        emit_cases(emit)
        print(f"wrote {emit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
