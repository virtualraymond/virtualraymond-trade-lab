#!/usr/bin/env python3
"""Trade Lab v2 candidate evaluator as IR (Stage B part 2).

The in-game script of tools/tl_v2.py (classify, money, verdict, W) written in the tl_eval_ir DSL, so it is BOTH emitted as
script (generate.py puts the bodies into the reserved effect names tl_fx07..tl_fx17) and run by the CFixedPoint simulator
here against the oracle (tl_v2.evaluate_good).  `python tools/tl_v2_ir.py` runs the comparison.

Scratch variables are player variables tl_ae_<name>.  Existing evaluator inputs are reused under their own names:
P0 (base price), B (buy orders), Sl (sell orders), V0 (volume now), r0 (rate now), dirE (0 imports, 1 exports),
shortage, G, Gc, prod (home production), k (union share).  Everything new starts with v2_.

Effect names (all are reserved stubs in generate.py, filled here):
  tl_fx07 g(B, S)              tl_fx08 price change for a volume change      tl_fx09 one scenario (13-week sums)
  tl_fx10 classify (rows 1-11) tl_fx11 money + verdict                       tl_fx12 one candidate (+ bookkeeping)
  tl_fx13 the good x direction driver
  tl_fx14 y_est (rounded)      tl_fx15 / tl_fx16 / tl_fx17 copy the candidate into record b (best) / a (option a) / o (option b)
  S3 3.5.0 forecast v3 (tl_v2.forecast_v3): tl_fx30 hub table of the weakest trades, tl_fx31 per-good forecast constants, tl_fx32 lots of one candidate
  S3 3.14.1 replacement risk (tl_v2.shrink_repl): tl_fx30 also keeps the STRONGEST trades per hub (v2_hs / hj / ht), tl_fx31 reads the strongest other one (v2_sk), tl_fx34 sets v2_repl / v2_ryl
"""
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_eval_ir as ir
from tl_eval_ir import S, IF, CALL, FLOOR, LT, LE, GT, GE, EQ, NE, AND, OR, NOT, proc, PROCS
import tl_v2 as V2

FX = dict(g="tl_fx07", dpx="tl_fx08", scen="tl_fx09", classify="tl_fx10", money="tl_fx11", cand="tl_fx12", drive="tl_fx13",
          yest="tl_fx14", cpb="tl_fx15", cpa="tl_fx16", cpo="tl_fx17", pre="tl_fx18",
          fchub="tl_fx30", fcpre="tl_fx31", fccand="tl_fx32", fcshr="tl_fx34", fcprobe="tl_fx37")
HUBN = 6          # hub table size of generate.py (tl_hub1..6)
FC_GROW_ITERS = 14   # review H04: bisection steps of the growth room (lots <= FC_ROOM_MAX = 10,000 < 2^14)
FC_SHR_ITERS = 22    # review H04: bisection steps of the shrink (lots now <= SIZE_MAX / tq; 2^22 = 4.19 million lots; the loop skips the steps it does not need)

# fields copied into the three records (b best, a option a, o option b); candidate fields are v2_c_<f>
FIELDS = ["l", "row", "vr", "key", "e1", "D", "r1", "y", "yc", "yl", "yh", "kind", "Imm", "Tc", "Tc_lo", "Tc_hi", "Tmin", "inside",
          "Dn", "cost", "Sett", "buyers", "producers", "treasury", "W", "rate", "short", "sun", "repl", "Wlo", "Wl", "opt", "dps"]   # S3 3.16.0: dps = steady home price change x DPK (central scenario; 0 without money rows)   # S3 3.15.0: Wl, opt   # S3 3.12.0: shortage card, unsure (needs the shortage term); S3 3.14.1: replacement risk applied
KEYCLAMP = 400000000
DPK = 100         # S3 3.12.0 (review C03): price changes v2_dp / v2_dps / v2_sP are kept x DPK


def chain(pairs, other):
    """if c1 then b1 else if c2 then b2 ... else other"""
    out = list(other)
    for c, b in reversed(pairs):
        out = IF(c, b, out)
    return out


# ---------------------------------------------------------------------------
@proc(FX["g"], inputs=("v2_gB", "v2_gS"))
def _g():
    """g(B, S): price offset as a fraction of the band. in v2_gB v2_gS, out v2_gv"""
    b = S("v2_gx", ("*", "v2_gB", 0.5)) + S("v2_gx2", ("*", "v2_gB", 2))
    b += chain([(LE("v2_gS", "v2_gx"), S("v2_gv", 1)),
                (LT("v2_gS", "v2_gB"), S("v2_gv", ("/", ("-", "v2_gB", "v2_gS"), "v2_gS"))),
                (LT("v2_gS", "v2_gx2"), S("v2_gv", ("/", ("-", "v2_gB", "v2_gS"), "v2_gB")))], S("v2_gv", -1))
    return b


def _clamp(v, lo, hi):
    return IF(LT(v, lo), S(v, lo)) + IF(GT(v, hi), S(v, hi))


@proc(FX["dpx"], inputs=("v2_y",))
def _dpx():
    """home price change for a volume change v2_y (import adds to S, export adds to B). out v2_dp = the change x DPK (S3 3.12.0: kept x 100 so a
    small change keeps its digits; every user multiplies by a factor already divided by DPK: v2_gpK, v2_gphK, v2_gplK, v2_gdnK, B1 / DPK, prod / DPK).
    S3 3.12.0 (review C03): written out per sloped part of g instead of 0.75 P0 (g(new) - g(now)): two g values rounded to 5 decimals and
    multiplied by large order books turned small price changes into noise (and flipped signs). The moving side goes from a (now) to b; each
    part contributes with both ends clamped into it (g is continuous, the flat parts contribute 0):
      imports (S moves, B fixed):  B/2..B: g = B/S - 1 -> 0.75 P0 (a - b) / a x B / b;   B..2B: g = 1 - S/B -> 0.75 P0 (a - b) / B
      exports (B moves, S fixed):  S..2S: g = B/S - 1 -> 0.75 P0 (b - a) / S;            S/2..S: g = 1 - S/B -> 0.75 P0 (b - a) / a x S / b"""
    imp = S("v2_da", "Sl") + S("v2_db", ("+", "Sl", "v2_y")) + S("v2_dx", "B")
    exp_ = S("v2_da", "B") + S("v2_db", ("+", "B", "v2_y")) + S("v2_dx", "Sl")
    b = IF(EQ("dirE", 0), imp, exp_)
    b += S("v2_dp", 0) + S("v2_dxh", ("*", "v2_dx", 0.5)) + S("v2_dx2", ("*", "v2_dx", 2))
    # curved part (half .. equal): a2, b2 clamped into [dx/2, dx]
    b += S("v2_da2", "v2_da") + _clamp("v2_da2", "v2_dxh", "v2_dx") + S("v2_db2", "v2_db") + _clamp("v2_db2", "v2_dxh", "v2_dx")
    curved = IF(EQ("dirE", 0), S("v2_dt", ("-", "v2_da2", "v2_db2")), S("v2_dt", ("-", "v2_db2", "v2_da2")))
    curved += S("v2_dt", ("*", "v2_dt", "v2_bp0")) + S("v2_dr", ("/", "v2_dx", "v2_db2")) + S("v2_dt", ("*", "v2_dt", "v2_dr"))
    curved += S("v2_dak", ("*", "v2_da2", 1.0 / DPK)) + IF(GT("v2_dak", 0), S("v2_dt", ("/", "v2_dt", "v2_dak")) + S("v2_dp", "v2_dt"))
    b += IF(NE("v2_da2", "v2_db2"), curved)
    # straight part (equal .. twice): a3, b3 clamped into [dx, 2 dx]
    b += S("v2_da3", "v2_da") + _clamp("v2_da3", "v2_dx", "v2_dx2") + S("v2_db3", "v2_db") + _clamp("v2_db3", "v2_dx", "v2_dx2")
    straight = IF(EQ("dirE", 0), S("v2_dt", ("-", "v2_da3", "v2_db3")), S("v2_dt", ("-", "v2_db3", "v2_da3")))
    straight += S("v2_dt", ("*", "v2_dt", "v2_bp0")) + S("v2_dxk", ("*", "v2_dx", 1.0 / DPK))
    straight += IF(GT("v2_dxk", 0), S("v2_dt", ("/", "v2_dt", "v2_dxk")) + S("v2_dp", ("+", "v2_dp", "v2_dt")))
    b += IF(NE("v2_da3", "v2_db3"), straight)
    return b


@proc(FX["scen"], inputs=("v2_ys",))
def _scen():
    """one scenario with final volume change v2_ys. out v2_sT (13-week treasury sum), v2_sP (13-week price sum), v2_st (steady weekly
    treasury), v2_dps (steady price change)."""
    zero = S("v2_sT", ("*", ("-", "v2_u1", "v2_u0"), "v2_base13"))
    zero += S("v2_sP", 0) + S("v2_st", ("*", ("-", "v2_u1", "v2_u0"), "v2_st0")) + S("v2_dps", 0)
    full = []
    for w, bn, dn, fn, shn in (("1", "v2_b1", "v2_dpb1", "v2_f1", "v2_sh1"), ("7", "v2_b7", "v2_dpb7", "v2_f7", "v2_sh7"),
                               ("13", "v2_b13", "v2_dpb13", "v2_f13", "v2_sh13")):
        full += S("v2_y", ("+", bn, ("*", "v2_ys", shn))) + CALL(FX["dpx"]) + S(fn, ("-", "v2_dp", dn))
    full += S("v2_sP", ("*", "v2_f7", 4)) + S("v2_sP", ("+", "v2_sP", "v2_f1")) + S("v2_sP", ("+", "v2_sP", "v2_f13"))
    full += S("v2_sP", ("*", "v2_sP", V2.SIMPSON))
    full += S("v2_ta", ("*", "v2_ys", "v2_shs")) + S("v2_ta", ("+", "v2_ta", "v2_base13")) + S("v2_ta", ("*", "v2_ta", "v2_u1"))
    full += S("v2_tb", ("*", "v2_base13", "v2_u0")) + S("v2_sT", ("-", "v2_ta", "v2_tb"))
    full += S("v2_ta", ("+", "v2_st0", "v2_ys")) + S("v2_ta", ("*", "v2_ta", "v2_u1"))
    full += S("v2_tb", ("*", "v2_st0", "v2_u0")) + S("v2_st", ("-", "v2_ta", "v2_tb"))
    full += S("v2_y", ("+", "v2_b13", "v2_ys")) + CALL(FX["dpx"]) + S("v2_dps", ("-", "v2_dp", "v2_dpb13"))
    return IF(EQ("v2_ys", 0), zero, full)


@proc(FX["yest"], inputs=("v2_D", "v2_trd"))
def _yest():
    """y_est (rounded toward zero to whole trade steps, never below -V0). out v2_y"""
    b = IF(EQ("v2_trd", 1), S("v2_Dp", "v2_D"),
           S("v2_Dp", ("+", "v2_e0", "v2_D")) + IF(GT("v2_e0", 0), S("v2_Dp", ("-", "v2_Dp", "v2_e0"))) + IF(LT("v2_Dp", 0), S("v2_Dp", 0)))
    est = S("v2_t", ("/", "v2_Dp", "v2_bp0"))
    imp = S("v2_g1", ("-", "v2_g0", "v2_t"))
    exp_ = S("v2_g1", ("+", "v2_g0", "v2_t"))
    est += IF(EQ("dirE", 0), imp, exp_)
    est += IF(LT("v2_g1", -1), S("v2_g1", -1)) + IF(GT("v2_g1", 1), S("v2_g1", 1))
    imp2 = IF(GE("v2_g1", 0), S("v2_m1", ("/", "B", ("+", 1, "v2_g1"))), S("v2_m1", ("*", "B", ("-", 1, "v2_g1"))))
    imp2 += S("v2_y", ("-", "v2_m1", "Sl"))
    exp2 = IF(GE("v2_g1", 0), S("v2_m1", ("*", "Sl", ("+", 1, "v2_g1"))), S("v2_m1", ("/", "Sl", ("-", 1, "v2_g1"))))
    exp2 += S("v2_y", ("-", "v2_m1", "B"))
    est += IF(EQ("dirE", 0), imp2, exp2)
    est += IF(GT("v2_Dp", 0), IF(LT("v2_y", 0), S("v2_y", 0)))
    est += IF(LT("v2_Dp", 0), IF(GT("v2_y", 0), S("v2_y", 0)))
    # round toward zero to a whole number of trade steps
    est += S("v2_sg", 1) + S("v2_ay", "v2_y") + IF(LT("v2_y", 0), S("v2_ay", ("*", "v2_y", -1)) + S("v2_sg", -1))
    est += S("v2_n", ("/", "v2_ay", "v2_tq")) + FLOOR("v2_n", "v2_n") + S("v2_ay", ("*", "v2_n", "v2_tq"))
    est += S("v2_y", ("*", "v2_ay", "v2_sg"))
    est += S("v2_nv", ("*", "V0", -1)) + IF(LT("v2_y", "v2_nv"), S("v2_y", "v2_nv"))
    b += IF(EQ("v2_Dp", 0), S("v2_y", 0), est)
    return b


@proc(FX["classify"], inputs=("v2_r1",))
def _classify():
    """rows 1-11 of plan 4.4. in v2_r1 (+ good constants). out v2_row v2_D v2_e1 v2_trd v2_y v2_rate"""
    b = S("v2_D", ("*", ("-", "r0", "v2_r1"), "P0")) + S("v2_e1", ("+", "v2_e0", "v2_D"))
    b += S("v2_trd", 0) + IF(GE("V0", "v2_tqh"), S("v2_trd", 1))
    b += S("v2_y", 0) + S("v2_rate", 0) + S("v2_row", 11) + S("v2_sg1", 0) + S("v2_sg0", 0) + S("v2_sw1", 0) + S("v2_repl", 0) + S("v2_ryl", 0)
    rows = []
    rows.append((AND(EQ("v2_trd", 1), LT("v2_e0", 0)), S("v2_row", 3)))
    # row 4: S3 3.5.1 shrink v3 (v2_smode = 1): all lots lost (v2_sall); otherwise the old test, traders lose money
    rows.append((AND(EQ("v2_trd", 1), OR(AND(EQ("v2_smode", 1), EQ("v2_sall", 1)), AND(EQ("v2_smode", 0), LE("v2_e1", 0)))), S("v2_row", 4)))
    absy = S("v2_ay", "v2_y") + IF(LT("v2_y", 0), S("v2_ay", ("*", "v2_y", -1)))
    sub = absy + chain([(LT("v2_ay", "v2_tqh"), S("v2_row", 6)),
                        (LT("v2_D", 0), S("v2_row", 7)),
                        (GT("v2_D", 0), S("v2_row", 8))], S("v2_row", 11))
    rows.append((AND(EQ("v2_trd", 1), GT("shortage", 0)), S("v2_row", 5)))
    rows.append((EQ("v2_trd", 1), sub))
    rows.append((AND(LE("v2_e1", 0), OR(EQ("v2_sg1", 0), LE("shortage", 0), EQ("dirE", 1))), S("v2_row", 9) + S("v2_rate", 0.01)))   # S3 3.12.0
    other = S("v2_row", 10) + chain([(LE("v2_e1", "v2_eP1"), S("v2_rate", 0.1)), (LE("v2_e1", "v2_eP2"), S("v2_rate", 0.26))], S("v2_rate", 0.52))
    # S3 3.5.0: imports toward subvention (D > 0) use forecast v3 (tl_fx32); exports and the tariff side keep y_est
    # S3 3.5.1: traded imports toward tariff / less subvention (D < 0) use forecast v3 shrink (tl_fx34)
    body = S("v2_smode", 0) + S("v2_sall", 0)
    body += chain([(AND(EQ("dirE", 0), GT("v2_D", 0)), CALL(FX["fccand"])),
                   (AND(EQ("dirE", 0), LT("v2_D", 0), EQ("v2_trd", 1)), CALL(FX["fcshr"]) + S("v2_smode", 1))], CALL(FX["yest"])) + chain(rows, other)
    b += chain([(EQ("v2_r1", "r0"), S("v2_row", 1)), (EQ("v2_poff", 1), S("v2_row", 2))], body)
    return b


def _setset(prefix, vals):
    out = []
    for n, x in vals:
        out += S(prefix + n, x)
    return out


@proc(FX["money"], inputs=("v2_row",))
def _money():
    """scenario volumes, the three scenarios, N numbers, downside, W and the verdict for one candidate (rows 4-8 and 10).
    in: v2_row v2_y v2_D v2_r1 v2_u1 + good constants. out: v2_c_* fields (see FIELDS) and v2_reason"""
    b = S("v2_yl", 0) + S("v2_yc", 0) + S("v2_yh", 0) + S("v2_kind", 0)
    gap = S("v2_gap", ("-", "v2_Bh", "Sl")) + IF(LT("v2_gap", 0), S("v2_gap", 0)) + S("v2_gap", ("+", "v2_gap", "v2_tq"))
    r4 = S("v2_yl", ("*", "V0", -1)) + S("v2_yc", ("*", "V0", -1)) + S("v2_kind", 1)
    r5 = gap + S("v2_yh", "v2_gap") + IF(AND(EQ("v2_fev", 1), GT("v2_yh", "v2_fenv")), S("v2_yh", "v2_fenv"))   # S3 3.12.0 (C06)
    r7 = (S("v2_yl", ("*", "v2_y", 2)) + S("v2_nv", ("*", "V0", -1)) + IF(LT("v2_yl", "v2_nv"), S("v2_yl", "v2_nv"))
          + S("v2_yc", "v2_y") + S("v2_yh", ("*", "v2_y", 0.5)))
    r8 = S("v2_yc", "v2_y") + S("v2_yh", ("*", "v2_y", 1.5))
    r10 = gap + IF(AND(EQ("v2_fev", 1), GT("v2_gap", "v2_fenv")), S("v2_gap", "v2_fenv"))   # S3 3.12.0 (C06): only as far as the hub can carry
    r10 += IF(GT("shortage", 0), S("v2_s1", "v2_gap"), S("v2_s1", "v2_y")) + IF(LT("v2_s1", 0), S("v2_s1", 0))
    r10 += S("v2_yc", "v2_s1") + S("v2_yh", ("*", "v2_s1", 2))
    b += IF(EQ("v2_row", 4), r4, IF(EQ("v2_row", 5), r5, IF(EQ("v2_row", 7), r7, IF(EQ("v2_row", 8), r8, IF(EQ("v2_row", 10), r10, S("v2_kind", 0))))))
    # S3 3.14.1 (tl_v2.money_candidate): replacement risk at a full hub lowers the low end of a shrinking / holding trade (rows 6, 7); downside only
    b += S("v2_rpl", 0) + IF(AND(OR(EQ("v2_row", 6), EQ("v2_row", 7)), EQ("v2_repl", 1), LT("v2_ryl", "v2_yl")), S("v2_yl", "v2_ryl") + S("v2_rpl", 1))
    # shares and the without-forecast (trend is not applied to the shrinking rows 4 and 7)
    grow = _setset("v2_", [("sh1", V2.SH_GROW[0]), ("sh7", V2.SH_GROW[1]), ("sh13", V2.SH_GROW[2]), ("shs", V2.SH_GROW[3])])
    stop = _setset("v2_", [("sh1", V2.SH_STOP[0]), ("sh7", V2.SH_STOP[1]), ("sh13", V2.SH_STOP[2]), ("shs", V2.SH_STOP[3])])
    b += IF(EQ("v2_kind", 1), stop, grow)
    tzero = _setset("v2_", [("b1", 0), ("b7", 0), ("b13", 0), ("dpb1", 0), ("dpb7", 0), ("dpb13", 0)])
    tzero += S("v2_base13", "v2_base0") + S("v2_st0", "V0")
    tfull = _setset("v2_", [("b1", "v2_tr1"), ("b7", "v2_tr7"), ("b13", "v2_tr13"), ("dpb1", "v2_tdp1"), ("dpb7", "v2_tdp7"),
                            ("dpb13", "v2_tdp13"), ("base13", "v2_tbase"), ("st0", "v2_tst0")])
    b += IF(OR(EQ("v2_row", 4), EQ("v2_row", 7)), tzero, tfull)
    # scenarios: central first, lo and hi reuse it when the volume is the same
    b += S("v2_ys", "v2_yc") + CALL(FX["scen"])
    cs = _setset("v2_c", [("sT", "v2_sT"), ("sP", "v2_sP"), ("st", "v2_st"), ("dps", "v2_dps")])
    b += cs
    b += IF(EQ("v2_yl", "v2_yc"), _setset("v2_l", [("sT", "v2_csT"), ("sP", "v2_csP"), ("st", "v2_cst"), ("dps", "v2_cdps")]),
            S("v2_ys", "v2_yl") + CALL(FX["scen"]) + _setset("v2_l", [("sT", "v2_sT"), ("sP", "v2_sP"), ("st", "v2_st"), ("dps", "v2_dps")]))
    hi_same_c = _setset("v2_h", [("sT", "v2_csT"), ("sP", "v2_csP"), ("st", "v2_cst"), ("dps", "v2_cdps")])
    hi_same_l = _setset("v2_h", [("sT", "v2_lsT"), ("sP", "v2_lsP"), ("st", "v2_lst"), ("dps", "v2_ldps")])
    hi_new = S("v2_ys", "v2_yh") + CALL(FX["scen"]) + _setset("v2_h", [("sT", "v2_sT"), ("sP", "v2_sP"), ("st", "v2_st"), ("dps", "v2_dps")])
    b += chain([(EQ("v2_yh", "v2_yc"), hi_same_c), (EQ("v2_yh", "v2_yl"), hi_same_l)], hi_new)
    # totals: central and lowest
    for s in ("l", "c", "h"):
        b += S("v2_T" + s, ("-", "v2_%ssT" % s, ("*", "v2_gpK", "v2_%ssP" % s)))
        b += IF(GT("v2_%ssP" % s, 0), S("v2_Tw" + s, ("-", "v2_%ssT" % s, ("*", "v2_gphK", "v2_%ssP" % s))),
                S("v2_Tw" + s, ("-", "v2_%ssT" % s, ("*", "v2_gplK", "v2_%ssP" % s))))
    b += S("v2_Tmin", "v2_Twl") + IF(LT("v2_Twc", "v2_Tmin"), S("v2_Tmin", "v2_Twc")) + IF(LT("v2_Twh", "v2_Tmin"), S("v2_Tmin", "v2_Twh"))
    b += S("v2_inside", 0) + IF(OR(AND(LT("v2_Tl", 0), GT("v2_Th", 0)), AND(GT("v2_Tl", 0), LT("v2_Th", 0))), S("v2_inside", 1))
    b += S("v2_Imm", ("*", ("-", "v2_u1", "v2_u0"), "V0"))
    # downside per week: price-raising change -> p 1.0 and G +10 %, else p 0.25
    b += S("v2_up", 0)
    b += IF(EQ("dirE", 0), IF(LT("v2_D", 0), S("v2_up", 1)), IF(GT("v2_D", 0), S("v2_up", 1)))
    b += IF(EQ("v2_up", 1), S("v2_gdn", "v2_gup"), S("v2_gdn", "v2_gq"))
    b += S("v2_gdnK", ("*", "v2_gdn", 1.0 / DPK))
    b += S("v2_Dn", "v2_Imm")
    for s in ("l", "h"):
        b += S("v2_fa", ("-", "v2_%sst" % s, ("*", "v2_gdnK", "v2_%sdps" % s))) + IF(LT("v2_fa", "v2_Dn"), S("v2_Dn", "v2_fa"))
    b += CALL("tl_fx36")
    b += S("v2_cost", 0) + IF(LT("v2_Dn", 0), S("v2_cost", ("*", "v2_Dn", -1)))
    # settled weekly number and the country line (central scenario)
    b += S("v2_Sett", ("-", "v2_cst", ("*", "v2_gpK", "v2_cdps")))
    b += IF(EQ("dirE", 1), S("v2_B1", ("+", "B", "v2_yc")), S("v2_B1", "B"))
    b += S("v2_buyers", ("*", ("*", ("*", "v2_B1", 1.0 / DPK), "v2_cdps"), -1)) + S("v2_producers", ("*", ("*", "prod", 1.0 / DPK), "v2_cdps")) + S("v2_treasury", "v2_cst")
    b += S("v2_W", ("+", ("+", "v2_buyers", "v2_producers"), "v2_treasury"))
    # S3 3.14.2 Wlo (tl_v2.money_candidate; display / log / tracking only, no decision reads it): the card's Net at the LOW end of the range, only for a
    # row 6 card whose low end the replacement rule lowered (v2_rpl 1). The same three parts as W, evaluated at yl: steady treasury v2_lst, price change v2_ldps.
    b += S("v2_Wlo", 0)
    b += IF(AND(EQ("v2_row", 6), EQ("v2_rpl", 1)),
            IF(EQ("dirE", 1), S("v2_B1l", ("+", "B", "v2_yl")), S("v2_B1l", "B"))
            + S("v2_Wlo", ("*", ("*", ("*", "v2_B1l", 1.0 / DPK), "v2_ldps"), -1))
            + S("v2_Wlo", ("+", "v2_Wlo", ("*", ("*", "prod", 1.0 / DPK), "v2_ldps")))
            + S("v2_Wlo", ("+", "v2_Wlo", "v2_lst")))
    # S3 3.15.0 (tl_v2.money_candidate): Wl = Net at the low end of the range (yl: steady treasury v2_lst, price change v2_ldps), never above W;
    # opt = an option of the W ranking (money numbers, not a move toward tariffs on rows 5 / 10)
    b += IF(EQ("dirE", 1), S("v2_B1w", ("+", "B", "v2_yl")), S("v2_B1w", "B"))
    b += S("v2_Wl", ("*", ("*", ("*", "v2_B1w", 1.0 / DPK), "v2_ldps"), -1))
    b += S("v2_Wl", ("+", "v2_Wl", ("*", ("*", "prod", 1.0 / DPK), "v2_ldps"))) + S("v2_Wl", ("+", "v2_Wl", "v2_lst"))
    b += IF(GT("v2_Wl", "v2_W"), S("v2_Wl", "v2_W"))
    b += S("v2_opt", 1) + IF(AND(GT("v2_r1", "r0"), OR(EQ("v2_row", 5), EQ("v2_row", 10))), S("v2_opt", 0))
    # verdict
    b += S("v2_vr", 0) + S("v2_reason", 0)
    b += S("v2_saves", 0)
    b += IF(OR(EQ("v2_row", 4), EQ("v2_row", 6), EQ("v2_row", 7), EQ("v2_row", 8)),
            IF(AND(GE("v2_Imm", "v2_mat"), GE("v2_Tmin", 0), GE("v2_Dn", 0)), S("v2_saves", 1)))
    rev = [(OR(EQ("v2_row", 5), EQ("v2_row", 10)), IF(GT("shortage", 0), S("v2_reason", 25), S("v2_reason", 29))),   # S3 3.12.2 (B2)
           (LT("v2_Imm", "v2_mat"), S("v2_reason", 22)),
           (LT("v2_Tc", 0), S("v2_vr", 2))]
    notrev = [(OR(EQ("v2_row", 6), AND(EQ("v2_row", 10), LE("v2_yc", 0))), S("v2_reason", 13)),
              (OR(GE("v2_Tc", 0), EQ("v2_inside", 1)), S("v2_vr", 4)),
              (OR(GT("shortage", 0), GT("Gc", 0)), S("v2_vr", 3))]
    b += chain([(EQ("v2_saves", 1), S("v2_vr", 5)),
                (GT("v2_r1", "r0"), chain(rev, S("v2_reason", 26)))],
               chain(notrev, S("v2_reason", 14)))
    b += IF(EQ("v2_vr", 3), S("v2_key", "v2_W"), S("v2_key", "v2_Tc"))
    return b


def _cp(prefix):
    b = []
    for f in FIELDS:
        b += S("v2_%s_%s" % (prefix, f), "v2_c_" + f)
    return b


for _n, _p in (("cpb", "b"), ("cpa", "a"), ("cpo", "o")):
    proc(FX[_n])(lambda p=_p: _cp(p))


@proc("tl_fx36", inputs=())
def _dnin():
    """S3 3.12.0 (review C04, tl_v2.downside_points): lower v2_Dn to the weekly result at every kink of g strictly inside the range of the
    two far scenarios (yl, yh) and, for exports with the convex part 1 - S/B, at its interior minimum B = sqrt(gdn 0.75 P0 S / u1)
    (Newton from 0.75 S; only tried when the root lies in (S/2, S), tested without a product of two large numbers)."""
    b = S("v2_qlo", "v2_yl") + S("v2_qhi", "v2_yh") + IF(GT("v2_qlo", "v2_qhi"), S("v2_qlo", "v2_yh") + S("v2_qhi", "v2_yl"))
    b += IF(EQ("dirE", 0), S("v2_qb", "Sl") + S("v2_qo", "B"), S("v2_qb", "B") + S("v2_qo", "Sl"))
    one = (IF(AND(GT("v2_qy", "v2_qlo"), LT("v2_qy", "v2_qhi")),
              S("v2_ta", ("+", "v2_st0", "v2_qy")) + S("v2_ta", ("*", "v2_ta", "v2_u1")) + S("v2_tb", ("*", "v2_st0", "v2_u0"))
              + S("v2_qst", ("-", "v2_ta", "v2_tb"))
              + S("v2_y", ("+", "v2_b13", "v2_qy")) + CALL(FX["dpx"]) + S("v2_qdp", ("-", "v2_dp", "v2_dpb13"))
              + S("v2_fa", ("-", "v2_qst", ("*", "v2_gdnK", "v2_qdp"))) + IF(LT("v2_fa", "v2_Dn"), S("v2_Dn", "v2_fa"))))
    for mult in (0.5, 1, 2):
        b += S("v2_qy", ("*", "v2_qo", mult)) + S("v2_qy", ("-", "v2_qy", "v2_qb")) + S("v2_qy", ("-", "v2_qy", "v2_b13")) + one
    newton = S("v2_qx", ("*", "Sl", 0.75))
    for _ in range(8):
        newton += S("v2_qt", ("/", "v2_qq", "v2_qx")) + S("v2_qt", ("*", "v2_qt", "Sl")) + S("v2_qx", ("+", "v2_qx", "v2_qt")) + S("v2_qx", ("*", "v2_qx", 0.5))
    newton += S("v2_qh", ("*", "Sl", 0.5))
    newton += IF(AND(GT("v2_qx", "v2_qh"), LT("v2_qx", "Sl")), S("v2_qy", ("-", "v2_qx", "B")) + S("v2_qy", ("-", "v2_qy", "v2_b13")) + one)
    conv = (S("v2_qg", ("*", "v2_gdn", "v2_bp0")) + S("v2_qs", ("*", "Sl", "v2_u1")) + S("v2_qs4", ("*", "v2_qs", 0.25))
            + IF(AND(GT("v2_qg", "v2_qs4"), LT("v2_qg", "v2_qs")), S("v2_qq", ("/", "v2_qg", "v2_u1")) + newton))
    b += IF(AND(EQ("dirE", 1), GT("v2_u1", 0), GT("v2_gdn", 0), GT("Sl", 0)), conv)
    return b


@proc(FX["cand"], inputs=("v2_l", "v2_r1"))
def _cand():
    """one candidate level: classify, money, verdict, keep the best / options / group reasons. in v2_l v2_r1"""
    b = S("v2_fev", 0) + S("v2_rpl", 0) + CALL(FX["classify"])
    # rate of the candidate: c1 share (union share k for a tariff)
    mon = S("v2_c1", 1) + IF(GT("v2_r1", 0), S("v2_c1", "k")) + S("v2_u1", ("*", ("*", "v2_c1", "v2_r1"), "P0"))
    mon += CALL(FX["money"])
    nomon = S("v2_vr", 0) + S("v2_reason", 0)
    nomon += chain([(EQ("v2_row", 2), S("v2_reason", 33)), (EQ("v2_row", 3), S("v2_reason", 34)), (EQ("v2_row", 9), S("v2_reason", 12))],
                   S("v2_reason", 35))
    nomon += S("v2_yc", 0) + S("v2_yl", 0) + S("v2_yh", 0) + S("v2_kind", 0) + S("v2_Imm", 0) + S("v2_Tc", 0) + S("v2_Tl", 0) + S("v2_Th", 0)
    nomon += S("v2_Tmin", 0) + S("v2_inside", 0) + S("v2_Dn", 0) + S("v2_cost", 0) + S("v2_Sett", 0) + S("v2_buyers", 0)
    nomon += S("v2_producers", 0) + S("v2_treasury", 0) + S("v2_W", 0) + S("v2_key", 0) + S("v2_Wlo", 0) + S("v2_Wl", 0) + S("v2_opt", 0) + S("v2_cdps", 0)
    work = IF(OR(EQ("v2_row", 4), EQ("v2_row", 5), EQ("v2_row", 6), EQ("v2_row", 7), EQ("v2_row", 8), EQ("v2_row", 10)), mon, nomon)
    # record the candidate
    rec = S("v2_c_l", "v2_l")
    rec += (S("v2_c_row", "v2_row") + S("v2_c_vr", "v2_vr") + S("v2_c_key", "v2_key") + S("v2_c_e1", "v2_e1") + S("v2_c_D", "v2_D")
            + S("v2_c_r1", "v2_r1") + S("v2_c_y", "v2_y") + S("v2_c_yc", "v2_yc") + S("v2_c_yl", "v2_yl") + S("v2_c_yh", "v2_yh")
            + S("v2_c_kind", "v2_kind") + S("v2_c_Imm", "v2_Imm") + S("v2_c_Tc", "v2_Tc") + S("v2_c_Tc_lo", "v2_Tl") + S("v2_c_Tc_hi", "v2_Th")
            + S("v2_c_Tmin", "v2_Tmin") + S("v2_c_inside", "v2_inside") + S("v2_c_Dn", "v2_Dn") + S("v2_c_cost", "v2_cost")
            + S("v2_c_Sett", "v2_Sett") + S("v2_c_buyers", "v2_buyers") + S("v2_c_producers", "v2_producers")
            + S("v2_c_treasury", "v2_treasury") + S("v2_c_W", "v2_W") + S("v2_c_rate", "v2_rate") + S("v2_c_short", "v2_short") + S("v2_c_sun", "v2_sun") + S("v2_c_repl", "v2_rpl") + S("v2_c_Wlo", "v2_Wlo")
            + S("v2_c_Wl", "v2_Wl") + S("v2_c_opt", "v2_opt") + S("v2_c_dps", "v2_cdps"))   # S3 3.16.0
    track = []
    track += S("v2_grp", 0) + IF(LT("v2_r1", "r0"), S("v2_grp", 1))     # 1 = raise trade, 0 = reduce trade
    track += IF(EQ("v2_grp", 1), S("v2_anyr", 1), S("v2_anyd", 1))
    # S3 3.12.0 shortage hint: imports in shortage, steps toward more trade: rows 5 / 10 that the game would start or grow become shortage
    # cards (strategic verdict, key W, always shown); the others reason 28. v2_szr keeps the most subsidised step's why (the loop runs toward subsidy).
    short = S("v2_short", 0) + S("v2_sun", 0)
    short += IF(AND(EQ("dirE", 0), GT("shortage", 0), EQ("v2_grp", 1)),
                IF(EQ("v2_sg1", 0), S("v2_szr", "v2_sw1"))
                + IF(OR(EQ("v2_row", 5), EQ("v2_row", 10)),
                     IF(EQ("v2_sg1", 1), S("v2_vr", 3) + S("v2_reason", 0) + S("v2_short", 1) + S("v2_key", "v2_W") + IF(EQ("v2_sg0", 0), S("v2_sun", 1)),
                        S("v2_vr", 0) + S("v2_reason", 28)))
                + S("v2_opt", 0))    # S3 3.15.0: in shortage mode a step toward more trade is a shortage card or reason 28, never an option
    track += work + short + rec
    # S3 3.15.0: record b = the best W option (then Sett; ties keep the lower level), record a = the best treasury (Sett, then W);
    # every option's W / Sett also go into v2_ow<l> / v2_ot<l> (v2_ok<l> = 1) for the near-tie pass of the driver
    store = []
    for l in range(7):
        store += IF(EQ("v2_l", l), S("v2_ok%d" % l, 1) + S("v2_ow%d" % l, "v2_W") + S("v2_ot%d" % l, "v2_Sett"))
    keep = IF(EQ("v2_short", 1),
              IF(OR(EQ("v2_bsh", 0), GT("v2_r1", "v2_b_r1")), CALL(FX["cpb"]) + S("v2_bvr", "v2_vr") + S("v2_bkey", "v2_key") + S("v2_bsh", 1)),
              IF(AND(EQ("v2_bsh", 0), EQ("v2_opt", 1)),
                 IF(OR(EQ("v2_hasW", 0), GT("v2_W", "v2_bW"), AND(EQ("v2_W", "v2_bW"), GT("v2_Sett", "v2_bT"))),
                    CALL(FX["cpb"]) + S("v2_bW", "v2_W") + S("v2_bT", "v2_Sett") + S("v2_hasW", 1))
                 + IF(OR(EQ("v2_hasA", 0), GT("v2_Sett", "v2_aT"), AND(EQ("v2_Sett", "v2_aT"), GT("v2_W", "v2_aW"))),
                      CALL(FX["cpa"]) + S("v2_aT", "v2_Sett") + S("v2_aW", "v2_W") + S("v2_hasA", 1))
                 + store))
    track += keep
    track += IF(AND(EQ("v2_opt", 0), EQ("v2_short", 0), GT("v2_reason", 0)),
                IF(EQ("v2_grp", 1), IF(GT("v2_reason", "v2_rzr"), S("v2_rzr", "v2_reason")),
                   IF(GT("v2_reason", "v2_rzd"), S("v2_rzd", "v2_reason"))))
    # S3 3.15.0 re-run (v2_rr = 1, from the driver): only the numbers of this level into the candidate fields, no bookkeeping
    rerun = work + S("v2_short", 0) + S("v2_sun", 0) + rec
    return b + IF(NE("v2_row", 1), IF(EQ("v2_rr", 1), rerun, track))


@proc(FX["pre"], inputs=())
def _pre():
    """per-good constants of the v2 evaluation (price band, g now, price-off check, pass-through, G pads, trend sums). Also used by the forecast recorder."""
    pre = S("v2_bp0", ("*", "P0", 0.75)) + S("v2_Bh", ("*", "B", 0.5)) + S("v2_tqh", ("*", "v2_tq", 0.5))
    pre += S("v2_gB", "B") + S("v2_gS", "Sl") + CALL(FX["g"]) + S("v2_g0", "v2_gv")
    pre += S("v2_eP1", ("*", "P0", V2.E_BASE)) + S("v2_eP2", ("*", "P0", 0.25))
    # price off the usual rule?  |mp/P0 - 1 - 0.75 g0| > 0.03
    pre += S("v2_pd", ("/", "P", "P0")) + S("v2_pd", ("-", "v2_pd", 1)) + S("v2_pd", ("-", "v2_pd", ("*", "v2_g0", 0.75)))
    pre += S("v2_poff", 0) + IF(OR(GT("v2_pd", 0.03), LT("v2_pd", -0.03)), S("v2_poff", 1))
    # pass-through and the sums of the weekly numbers
    pre += S("v2_pl", V2.P_ASSUMED[0]) + S("v2_pc", V2.P_ASSUMED[1]) + S("v2_ph", V2.P_ASSUMED[2])   # S3 3.12.0 (C05): always assumed
    pre += S("v2_gp", ("*", "G", "v2_pc")) + S("v2_Gl", ("*", "G", 0.9)) + S("v2_Gh", ("*", "G", 1.1))
    pre += S("v2_gpl", ("*", "v2_Gl", "v2_pl")) + S("v2_gph", ("*", "v2_Gh", "v2_ph")) + S("v2_gup", "v2_Gh") + S("v2_gq", ("*", "G", V2.P_DOWNSIDE))
    pre += S("v2_gpK", ("*", "v2_gp", 1.0 / DPK)) + S("v2_gphK", ("*", "v2_gph", 1.0 / DPK)) + S("v2_gplK", ("*", "v2_gpl", 1.0 / DPK))
    pre += S("v2_c0", 1) + IF(GT("r0", 0), S("v2_c0", "k")) + S("v2_u0", ("*", ("*", "v2_c0", "r0"), "P0"))
    # without-forecast: trend per week, price effect of the trend at weeks 1, 7, 13
    pre += S("v2_tr1", "v2_tr") + S("v2_tr7", ("*", "v2_tr", 7)) + S("v2_tr13", ("*", "v2_tr", 13))
    pre += S("v2_base0", ("*", "V0", 13)) + S("v2_tbase", ("*", "v2_tr", 91)) + S("v2_tbase", ("+", "v2_tbase", "v2_base0"))
    pre += S("v2_tst0", ("+", "V0", "v2_tr13"))
    pre += S("v2_tdp1", 0) + S("v2_tdp7", 0) + S("v2_tdp13", 0)
    pre += IF(NE("v2_tr", 0), S("v2_y", "v2_tr1") + CALL(FX["dpx"]) + S("v2_tdp1", "v2_dp") + S("v2_y", "v2_tr7") + CALL(FX["dpx"])
              + S("v2_tdp7", "v2_dp") + S("v2_y", "v2_tr13") + CALL(FX["dpx"]) + S("v2_tdp13", "v2_dp"))
    pre += CALL(FX["fcpre"])
    return pre


# ---------------------------------------------------------------------------
# S3 3.5.0 forecast v3 (mirror of tl_v2.fc_hub_table / fc_weakest / fc_slope / forecast_v3; sources in tl_v2.py)
# ---------------------------------------------------------------------------
@proc(FX["fchub"], inputs=("v2_hv", "v2_hb", "v2_hid"))
def _fchub():
    """insert one watched trade (D = v2_hv, best hub v2_hb 1..6, id v2_hid) into the per-hub table: lowest v2_hm<k> (id v2_hi<k>),
    second lowest v2_hn<k>, count v2_hc<k>. S3 3.14.1 (tl_v2.fc_hub_table): also the highest v2_hs<k> (id v2_hj<k>) and the second highest v2_ht<k>
    (scratch like the others). The caller zeroes the table at the start of a run."""
    b = []
    for k in range(1, HUBN + 1):
        m, i, n, c = "v2_hm%d" % k, "v2_hi%d" % k, "v2_hn%d" % k, "v2_hc%d" % k
        hs, hj, ht = "v2_hs%d" % k, "v2_hj%d" % k, "v2_ht%d" % k
        ins = chain([(OR(EQ(c, 0), LT("v2_hv", m)), IF(GE(c, 1), S(n, m)) + S(m, "v2_hv") + S(i, "v2_hid")),
                     (OR(EQ(c, 1), LT("v2_hv", n)), S(n, "v2_hv"))], [])
        ins += chain([(OR(EQ(c, 0), GT("v2_hv", hs)), IF(GE(c, 1), S(ht, hs)) + S(hs, "v2_hv") + S(hj, "v2_hid")),
                      (OR(EQ(c, 1), GT("v2_hv", ht)), S(ht, "v2_hv"))], [])
        b += IF(EQ("v2_hb", k), ins + S(c, ("+", c, 1)))
    return b


@proc(FX["fcpre"], inputs=("v2_I", "v2_E", "v2_pin", "v2_hok", "v2_cap", "v2_capu", "v2_hx", "v2_myid"))
def _fcpre():
    """per-good constants of forecast v3: world price factor now v2_fw0 and the world price base v2_fbw = 0.75 pin / wf(I, E) (review H04: the
    probe tl_fx37 evaluates the price curves per lot count, so the one-lot slopes of earlier versions are gone), world term known for the shrink
    v2_fsw, lots now v2_flt, speed v2_fsp (lots in 13 weeks), free capacity v2_ffr (whole v2_ffl), weakest other trade at the hub v2_wk (v2_wok 1 = exists), S3 3.14.1 strongest other trade at the hub v2_sk (v2_sok 1 = exists).
    Uses v2_g0, v2_bp0 (0.75 P0), v2_tq, V0."""
    # wf now = 1 + 0.75 g(I, E)  (>= 0.25)
    b = S("v2_gB", "v2_I") + S("v2_gS", "v2_E") + CALL(FX["g"]) + S("v2_fw0", ("+", ("*", "v2_gv", V2.BAND), 1))
    b += S("v2_fbw", ("/", ("*", "v2_pin", V2.BAND), "v2_fw0"))
    # shrink: the world term is known when min(I, E) > tq and pin > 0 (as before)
    b += S("v2_fsw", 0) + IF(AND(GT("v2_I", "v2_tq"), GT("v2_E", "v2_tq"), GT("v2_pin", 0)), S("v2_fsw", 1))
    b += S("v2_flt", ("/", "V0", "v2_tq"))
    b += S("v2_fsp", ("*", "v2_cap", V2.FC_WEEKS / 10.0)) + FLOOR("v2_fsp", "v2_fsp")
    b += S("v2_ffr", ("-", "v2_cap", "v2_capu")) + FLOOR("v2_ffl", "v2_ffr")
    b += S("v2_wok", 0) + S("v2_wk", 0) + S("v2_sok", 0) + S("v2_sk", 0)
    for k in range(1, HUBN + 1):
        m, i, n, c = "v2_hm%d" % k, "v2_hi%d" % k, "v2_hn%d" % k, "v2_hc%d" % k
        hs, hj, ht = "v2_hs%d" % k, "v2_hj%d" % k, "v2_ht%d" % k
        b += IF(EQ("v2_hx", k), IF(EQ(i, "v2_myid"), IF(GE(c, 2), S("v2_wok", 1) + S("v2_wk", n)),
                                   IF(GE(c, 1), S("v2_wok", 1) + S("v2_wk", m))))
        # S3 3.14.1 (tl_v2.fc_strongest): the strongest OTHER trade at the candidate's hub, v2_sok 1 = exists
        b += IF(EQ("v2_hx", k), IF(EQ(hj, "v2_myid"), IF(GE(c, 2), S("v2_sok", 1) + S("v2_sk", ht)),
                                   IF(GE(c, 1), S("v2_sok", 1) + S("v2_sk", hs))))
    b += S("v2_fw2", 0) + IF(GT("v2_wk", 0), S("v2_fw2", ("*", "v2_wk", V2.FC_STICKY)))
    return b


@proc(FX["fcprobe"], inputs=("v2_zj", "v2_zmo"))
def _fcprobe():
    """review H04 (tl_v2.fc_fall / fc_rise): change of the import revenue per unit after v2_zj lots (v2_zj x tq units), from the price curves
    at that lot count, kept x DPK. v2_zmo 0: j more lots imported, out v2_zk = home price fall + hub import price rise (>= 0);
    v2_zmo 1: j lots removed, out v2_zk = home price rise + hub import price fall (sell orders - j tq, at least 1; world imports - j tq, at least 0,
    and only when the world term is known, v2_fsw). Precision as in tl_fx08: the price changes are written out per sloped part (the home side
    and, with I, E as the order books and pin / wf(I, E) as the price base, the world side), never as a difference of two rounded g values.
    The world call borrows B, Sl, dirE and v2_bp0 of tl_fx08 and gives them back."""
    b = S("v2_zjt", ("*", "v2_zj", "v2_tq"))
    shr = S("v2_zS", ("-", "Sl", "v2_zjt")) + IF(LT("v2_zS", 1), S("v2_zS", 1)) + S("v2_y", ("-", "v2_zS", "Sl"))
    b += IF(EQ("v2_zmo", 0), S("v2_y", "v2_zjt"), shr)
    # home: B = 0 has the jump g(0, 0) = 1 -> g(0, S > 0) = -1 that the written-out parts do not see: use the g difference there
    homeg = S("v2_gB", "B") + S("v2_gS", ("+", "Sl", "v2_y")) + CALL(FX["g"]) + S("v2_zh", ("*", ("*", ("-", "v2_gv", "v2_g0"), "v2_bp0"), DPK))
    b += IF(GT("B", 0), CALL(FX["dpx"]) + S("v2_zh", "v2_dp"), homeg)
    # world: books I (moves) and E, price base 0.75 pin / wf0, direction exports (the moving side is the first book)
    wy = S("v2_zy", "v2_zjt") + IF(EQ("v2_zmo", 1), IF(GT("v2_zy", "v2_I"), S("v2_zy", "v2_I")) + S("v2_zy", ("*", "v2_zy", -1)))
    world = (S("v2_zsB", "B") + S("v2_zsS", "Sl") + S("v2_zsD", "dirE") + S("v2_zsp", "v2_bp0")
             + wy + S("B", "v2_I") + S("Sl", "v2_E") + S("dirE", 1) + S("v2_bp0", "v2_fbw") + S("v2_y", "v2_zy") + CALL(FX["dpx"]) + S("v2_zw", "v2_dp")
             + S("B", "v2_zsB") + S("Sl", "v2_zsS") + S("dirE", "v2_zsD") + S("v2_bp0", "v2_zsp"))
    b += S("v2_zw", 0) + IF(EQ("v2_zmo", 0), IF(GT("v2_pin", 0), world), IF(EQ("v2_fsw", 1), world))
    b += IF(EQ("v2_zmo", 0), S("v2_zk", ("-", "v2_zw", "v2_zh")), S("v2_zk", ("-", "v2_zh", "v2_zw")))
    return b


def _bisect(iters, grow):
    """unrolled integer bisection over v2_zlo (0) .. v2_zhi (sentinel), threshold v2_zth: each step probes the midpoint (floor) while the interval is
    wider than 1. grow: v2_zlo moves up while the revenue fall is within the threshold (the lot is still taken), else v2_zhi comes down.
    shrink: v2_zhi comes down as soon as the revenue rise reaches the threshold. Out v2_zhi."""
    step = S("v2_zdf", ("-", "v2_zhi", "v2_zlo"))
    probe = S("v2_zj", ("+", "v2_zlo", "v2_zhi")) + S("v2_zj", ("*", "v2_zj", 0.5)) + FLOOR("v2_zj", "v2_zj") + S("v2_zmo", 0 if grow else 1) + CALL(FX["fcprobe"])
    if grow:
        probe += IF(LE("v2_zk", "v2_zth"), S("v2_zlo", "v2_zj"), S("v2_zhi", "v2_zj"))
    else:
        probe += IF(GE("v2_zk", "v2_zth"), S("v2_zhi", "v2_zj"), S("v2_zlo", "v2_zj"))
    step += IF(GT("v2_zdf", 1), probe)
    return step * iters


def _shr_search():
    """the bisection of the shrink: threshold (25 - D) / tq kept x DPK (the revenue rise per unit that brings D back to 25), 0 .. m + 1 lots,
    all lost when the first lot count back at 25 is not below the lots now"""
    thr = S("v2_zth", ("*", "v2_fD", -1)) + S("v2_zth", ("+", "v2_zth", V2.FC_KEEP)) + S("v2_zth", ("*", "v2_zth", DPK)) + S("v2_zth", ("/", "v2_zth", "v2_tq"))
    thr += S("v2_zlo", 0) + S("v2_zhi", ("+", "v2_zm", 1)) + _bisect(FC_SHR_ITERS, False)
    thr += IF(GE("v2_zhi", "v2_flt"), S("v2_sall", 1), S("v2_zn", "v2_zhi"))
    return thr


@proc(FX["fcshr"], inputs=("v2_e1", "v2_r1"))
def _fcshr():
    """S3 3.5.1 forecast v3 shrink of one candidate (tl_v2.shrink_v3): v2_sall = 1 all lots lost (row 4), else v2_y = -(lots lost x tq) (0 = holds).
    Review H04: the lots lost are the first j (1 .. lots now) where the desirability d1 + tq x rise(j) is back at 25, by bisection with tl_fx37 (the
    price curves per lot count); the whole recovery rise(max(lots now, 1)) = 0 means 'revenue never recovers' (tariff target: stops; subsidy target: holds)"""
    b = S("v2_fb", 0) + IF(LT("v2_r1", 0), S("v2_fb", ("*", "v2_r1", -V2.FC_SUBV))) + IF(GT("v2_r1", 0), S("v2_fb", ("*", "v2_r1", -V2.FC_TARIFF)))
    b += IF(GT("v2_osh", 0), S("v2_fb", ("-", "v2_fb", ("*", "v2_osh", V2.FC_OPP))))   # S3 3.13.1 E3
    b += S("v2_fsv", "shortage") + IF(GT("v2_fsv", 1), S("v2_fsv", 1)) + IF(LT("v2_fsv", 0), S("v2_fsv", 0))   # S3 3.13.1: E4 keeps a trade too
    b += S("v2_fsv", ("*", "v2_fsv", V2.FC_SHORT)) + S("v2_fb", ("+", "v2_fb", "v2_fsv"))
    b += S("v2_fD", ("*", "v2_e1", "v2_tq")) + S("v2_fD", ("+", "v2_fD", "v2_fb"))
    b += S("v2_sall", 0) + S("v2_zn", 0)
    # whole lots now (m) and the whole recovery within the lots at stake: the rise at max(m, 1) lots (v2_zk; 0 = revenue never recovers)
    b += IF(LT("v2_fD", V2.FC_KEEP), S("v2_zm", "v2_flt") + FLOOR("v2_zm", "v2_zm") + S("v2_zj", "v2_zm") + IF(LT("v2_zj", 1), S("v2_zj", 1))
            + S("v2_zmo", 1) + CALL(FX["fcprobe"]) + IF(AND(LT("v2_r1", 0), OR(LE("v2_zk", 0), EQ("v2_fsw", 0))), [], IF(LE("v2_zk", 0), S("v2_sall", 1), _shr_search())))
    b += S("v2_y", ("*", ("*", "v2_zn", "v2_tq"), -1))
    b += IF(EQ("v2_sall", 1), S("v2_y", ("*", "V0", -1)))
    # S3 3.14.1 (tl_v2.shrink_repl): replacement risk at a FULL hub (free capacity < 1): the strongest other trade has D >= 2 x max(D after, 0)
    # -> v2_repl 1, v2_ryl = -min(V0, speed lots x tq) (the low end of the range loses lots, downside only)
    b += S("v2_repl", 0) + S("v2_ryl", 0) + S("v2_frt", "v2_fD") + IF(LT("v2_frt", 0), S("v2_frt", 0)) + S("v2_frt", ("*", "v2_frt", V2.FC_STICKY))
    b += IF(AND(EQ("v2_hok", 1), LT("v2_ffr", 1), EQ("v2_sok", 1), GE("v2_sk", "v2_frt")),
            S("v2_repl", 1) + S("v2_ryl", ("*", "v2_fsp", "v2_tq")) + IF(GT("v2_ryl", "V0"), S("v2_ryl", "V0")) + S("v2_ryl", ("*", "v2_ryl", -1)))
    return b


@proc(FX["fccand"], inputs=("v2_e1", "v2_r1"))
def _fccand():
    """forecast v3 of one candidate: whole lots within 13 weeks (v2_fl), volume v2_y = lots x tq.
    S3 3.12.0: the subvention term x 20 for a good with no sell orders (E2); the shortage hint's grow tests with (v2_sg1, why v2_sw1) and
    without (v2_sg0) the shortage term E4 = 300 x min(shortage, 1); the hub envelope v2_fenv uses the desirability with it.
    Review H04: the room is read from the price curves per lot count (tl_fx37), by bisection over 0 .. the cap of speed / free capacity / swap"""
    b = S("v2_fb", 0) + IF(LT("v2_r1", 0), S("v2_fb", ("*", "v2_r1", -V2.FC_SUBV))) + IF(GT("v2_r1", 0), S("v2_fb", ("*", "v2_r1", -V2.FC_TARIFF)))
    b += IF(AND(LT("v2_r1", 0), LE("Sl", 0)), S("v2_fb", ("*", "v2_fb", V2.FC_NEWGOOD)))
    b += IF(GT("v2_osh", 0), S("v2_fb", ("-", "v2_fb", ("*", "v2_osh", V2.FC_OPP))))   # S3 3.13.1 E3 (after the x 20, which applies to the subvention term only)
    b += S("v2_fD", ("*", "v2_e1", "v2_tq")) + S("v2_fD", ("+", "v2_fD", "v2_fb"))
    # S3 3.13.1 (review H03, tl_v2.fc_swap_cap): a full hub frees at most its capacity less the candidate's own lots
    b += S("v2_fsc", ("/", "V0", "v2_tq")) + S("v2_fsc", ("*", "v2_fsc", -1)) + S("v2_fsc", ("+", "v2_fsc", "v2_cap")) + FLOOR("v2_fsc", "v2_fsc")
    b += IF(LT("v2_fsc", 0), S("v2_fsc", 0))
    b += S("v2_fl", 0)
    # the cap: room max, speed, free capacity (or a verified swap)
    room = S("v2_fl", V2.FC_ROOM_MAX)
    room += IF(GT("v2_fl", "v2_fsp"), S("v2_fl", "v2_fsp"))
    room += IF(GE("v2_ffr", 1), IF(GT("v2_fl", "v2_ffl"), S("v2_fl", "v2_ffl")),
               IF(OR(EQ("v2_wok", 0), LT("v2_fD", "v2_fw2")), S("v2_fl", 0), IF(GT("v2_fl", "v2_fsc"), S("v2_fl", "v2_fsc"))))
    # lots = the first j in 1 .. cap where D - tq x fall(j) < 50 (cap when none): fall(j) x DPK <= (D - 50) x DPK / tq keeps lot j + 1
    grow = (S("v2_zth", ("-", "v2_fD", V2.FC_GROW)) + S("v2_zth", ("*", "v2_zth", DPK)) + S("v2_zth", ("/", "v2_zth", "v2_tq"))
            + S("v2_zlo", 0) + S("v2_zhi", "v2_fl") + _bisect(FC_GROW_ITERS, True) + S("v2_fl", "v2_zhi"))
    room += IF(GE("v2_fl", 1), grow)
    b += IF(AND(GE("v2_fD", V2.FC_GROW), EQ("v2_hok", 1)), room)
    b += S("v2_y", ("*", "v2_fl", "v2_tq"))
    # S3 3.12.0 (review C06, tl_v2.fc_envelope): most lots the hub can carry within 13 weeks, whatever the shortage says
    b += S("v2_fsv", "shortage") + IF(GT("v2_fsv", 1), S("v2_fsv", 1)) + IF(LT("v2_fsv", 0), S("v2_fsv", 0))
    b += S("v2_fDs", ("*", "v2_fsv", V2.FC_SHORT)) + S("v2_fDs", ("+", "v2_fDs", "v2_fD"))
    for d_, e_ in (("v2_fDs", "v2_fen"), ("v2_fD", "v2_fe0")):
        env = S(e_, "v2_fsp") + IF(GE("v2_ffr", 1), IF(GT(e_, "v2_ffl"), S(e_, "v2_ffl")),
                                   IF(OR(EQ("v2_wok", 0), LT(d_, "v2_fw2")), S(e_, 0), IF(GT(e_, "v2_fsc"), S(e_, "v2_fsc"))))
        b += S(e_, 0) + IF(EQ("v2_hok", 1), env)
    b += S("v2_fenv", ("*", "v2_fen", "v2_tq")) + S("v2_fev", 1)
    # shortage hint (tl_v2.shortage_grows): why 3 no hub, 1 desirability under 50, 2 the hub cannot carry a lot
    b += chain([(NE("v2_hok", 1), S("v2_sg1", 0) + S("v2_sw1", 3)), (LT("v2_fDs", V2.FC_GROW), S("v2_sg1", 0) + S("v2_sw1", 1)),
                (LT("v2_fen", 1), S("v2_sg1", 0) + S("v2_sw1", 2))], S("v2_sg1", 1) + S("v2_sw1", 0))
    b += S("v2_sg0", 0) + IF(AND(EQ("v2_hok", 1), GE("v2_fD", V2.FC_GROW), GE("v2_fe0", 1)), S("v2_sg0", 1))
    return b


@proc(FX["drive"], inputs=())
def _drive():
    """one good x one direction. in: the tl_ae_ inputs plus v2_muted v2_e0ok v2_e0 v2_xoff v2_tq v2_tr v2_pm v2_mat v2_L v2_rt0..6 v2_vl0..6.
    out: v2_R, records b/a/o, v2_optA, v2_optB, v2_skey, v2_acost"""
    b = S("v2_R", 0) + S("v2_bvr", 0) + S("v2_bkey", -1000000000) + S("v2_hasA", 0) + S("v2_hasB", 0) + S("v2_rzr", 0) + S("v2_rzd", 0)
    b += S("v2_bsh", 0) + S("v2_szr", 0) + S("v2_snone", 0) + S("v2_b_r1", 0) + S("v2_b_short", 0) + S("v2_b_sun", 0)   # S3 3.12.0 shortage hint
    b += S("v2_hasW", 0) + S("v2_bW", 0) + S("v2_bT", 0) + S("v2_aT", 0) + S("v2_aW", 0) + S("v2_rr", 0) + S("v2_tof", 0) + S("v2_wtop", -1)   # S3 3.15.0
    b += S("v2_blt", 0) + S("v2_blc", 0) + S("v2_alt", 0) + S("v2_alc", 0)
    for l in range(7):
        b += S("v2_ok%d" % l, 0) + S("v2_ow%d" % l, 0) + S("v2_ot%d" % l, 0)
    for _n in FIELDS:      # S3 3.15.0: the labels read record b after the loop
        if _n not in ("r1", "row", "short", "sun", "cost"):
            b += S("v2_b_" + _n, 0)
    for _n in FIELDS:      # S3 3.15.0: the re-run copies the candidate fields (written by tl_fx12 for every level that reaches it)
        b += S("v2_c_" + _n, 0)
    for _n in ("b_row", "a_l", "o_l", "a_r1", "o_r1", "a_cost", "b_cost", "fenv"):
        b += S("v2_" + _n, 0)
    for _n in FIELDS:      # record a may be copied into b
        if _n not in ("l", "r1", "cost"):
            b += S("v2_a_" + _n, 0)
    b += S("v2_anyr", 0) + S("v2_anyd", 0) + S("v2_optA", 0) + S("v2_optB", 0) + S("v2_skey", 0) + S("v2_acost", 0)
    loop = []
    for l in range(7):
        # S3 3.14.6 HARD RULE: an import in shortage never moves toward tariffs / less subsidy (rate above the current one): not a candidate, reason 25
        blk = AND(EQ("dirE", 0), GT("shortage", 0), GT("v2_rt%d" % l, "r0"))
        loop += IF(AND(NE("v2_L", l), EQ("v2_vl%d" % l, 1)),
                   IF(blk, S("v2_anyd", 1) + S("v2_rzd", 25),
                      S("v2_l", l) + S("v2_r1", "v2_rt%d" % l) + CALL(FX["cand"])))
    a2b = []
    for f in FIELDS:
        a2b += S("v2_b_" + f, "v2_a_" + f)

    def labels(p):
        """S3 3.15.0 (tl_v2.labels) of record p: v2_<p>lt treasury 1 saves / 2 about even / 3 costs; v2_<p>lc country 1 good / 2 probably / 3 about even / 4 bad"""
        o = chain([(GE("v2_%s_Sett" % p, "v2_flr"), S("v2_%slt" % p, 1)), (LE("v2_%s_Sett" % p, "v2_nflr"), S("v2_%slt" % p, 3))], S("v2_%slt" % p, 2))
        o += chain([(GE("v2_%s_W" % p, "v2_flr"), IF(GE("v2_%s_Wl" % p, V2.WL_ZERO), S("v2_%slc" % p, 1), S("v2_%slc" % p, 2))),
                    (LE("v2_%s_W" % p, "v2_nflr"), S("v2_%slc" % p, 4))], S("v2_%slc" % p, 3))
        return o

    def qual(p, out):
        """tl_v2.qualifies: (W >= f or Sett >= f) and W > -f"""
        return S(out, 0) + IF(AND(OR(GE("v2_%s_W" % p, "v2_flr"), GE("v2_%s_Sett" % p, "v2_flr")), GT("v2_%s_W" % p, "v2_nflr")), S(out, 1))

    # near ties inside the floor go to the treasury: n = the best Sett (then W, lower level first) among the options with W >= best W - floor
    near = S("v2_thr", ("-", "v2_bW", "v2_flr")) + S("v2_nl", -1) + S("v2_nT", 0) + S("v2_nW", 0)
    for l in range(7):
        near += IF(AND(EQ("v2_ok%d" % l, 1), GE("v2_ow%d" % l, "v2_thr"),
                       OR(EQ("v2_nl", -1), GT("v2_ot%d" % l, "v2_nT"), AND(EQ("v2_ot%d" % l, "v2_nT"), GT("v2_ow%d" % l, "v2_nW")))),
                   S("v2_nl", l) + S("v2_nT", "v2_ot%d" % l) + S("v2_nW", "v2_ow%d" % l))
    near += S("v2_wtop", "v2_b_l")
    rt_of_nl = chain([(EQ("v2_nl", l), S("v2_r1", "v2_rt%d" % l)) for l in range(6)], S("v2_r1", "v2_rt6"))
    near += IF(NE("v2_nl", "v2_b_l"),
               IF(EQ("v2_nl", "v2_a_l"), a2b,
                  S("v2_l", "v2_nl") + rt_of_nl + S("v2_rr", 1) + CALL(FX["cand"]) + S("v2_rr", 0) + CALL(FX["cpb"])))
    near += labels("b") + labels("a") + qual("b", "v2_qb") + qual("a", "v2_qa")
    near += S("v2_dT", ("-", "v2_a_Sett", "v2_b_Sett")) + S("v2_dW", ("-", "v2_b_W", "v2_a_W"))
    pick = chain([(EQ("v2_qb", 1),
                   S("v2_R", 51) + IF(AND(NE("v2_a_l", "v2_b_l"), GE("v2_a_Sett", "v2_flr"), GE("v2_dT", "v2_flr"), GE("v2_dW", "v2_flr")),
                                      S("v2_R", 55) + S("v2_tof", 1))),
                  (EQ("v2_qa", 1), a2b + S("v2_blt", "v2_alt") + S("v2_blc", "v2_alc") + S("v2_R", 51))],
                 chain([(LE("v2_bW", "v2_nflr"), S("v2_R", 27)),
                        (AND(LT("v2_b_Sett", "v2_flr"), GT("v2_b_Sett", "v2_nflr"), LT("v2_b_W", "v2_flr"), GT("v2_b_W", "v2_nflr")),
                         IF(OR(EQ("v2_b_row", 6), AND(EQ("v2_b_row", 10), LE("v2_b_yc", 0))), S("v2_R", 13), S("v2_R", 22)))],
                       S("v2_R", 14)))
    near += pick
    card = (S("v2_ck", "v2_b_W") + IF(GT("v2_ck", KEYCLAMP), S("v2_ck", KEYCLAMP)) + IF(LT("v2_ck", -KEYCLAMP), S("v2_ck", -KEYCLAMP))
            + S("v2_skey", ("*", "v2_bvr", 1000000000)) + S("v2_skey", ("+", "v2_skey", "v2_ck")) + S("v2_skey", ("+", "v2_skey", KEYCLAMP))
            + S("v2_acost", "v2_b_cost"))
    fin = S("v2_nflr", ("*", "v2_flr", -1))
    fin += chain([(EQ("v2_bsh", 1), S("v2_R", 53) + S("v2_bvr", 3) + labels("b") + card),
                  (EQ("v2_hasW", 1), near + IF(OR(EQ("v2_R", 51), EQ("v2_R", 55)), S("v2_bvr", 5) + card))],
                 chain([(EQ("v2_anyr", 1), S("v2_R", "v2_rzr") + IF(EQ("v2_R", 0), S("v2_R", 13))),
                        (EQ("v2_anyd", 1), S("v2_R", "v2_rzd") + IF(EQ("v2_R", 0), S("v2_R", 22)))], S("v2_R", 11)))
    snone = IF(AND(EQ("dirE", 0), GT("shortage", 0), EQ("v2_bsh", 0)), IF(EQ("v2_anyr", 1), S("v2_snone", "v2_szr"), S("v2_snone", 4)))
    body = CALL(FX["pre"]) + loop + fin + snone
    b += chain([(EQ("v2_muted", 1), S("v2_R", 36)),
                (EQ("v2_chg", 1), S("v2_R", 38)),
                (EQ("v2_e0ok", 0), S("v2_R", 32) + IF(AND(EQ("dirE", 0), GT("shortage", 0), EQ("v2_nohub", 1)), S("v2_snone", 3))),   # S3 3.12.2 (B3)
                (OR(GT("B", V2.SIZE_MAX), GT("V0", V2.SIZE_MAX), GT("prod", V2.SIZE_MAX)), S("v2_R", 35)),
                (AND(EQ("v2_xoff", 1), EQ("dirE", 1)), S("v2_R", 37))], body)
    return b


@proc("tl_fx26", inputs=("v2_ra0", "v2_ra1", "v2_ra2", "v2_ra3", "v2_rn"))
def _trend():
    """4-week volume trend per week of the imports ring (now, 1, 2, 3 weeks ago): steady = three steps of one sign, none zero. Capped at one trade
    step per week and at -V0/13. in v2_ra0..ra3 v2_rn v2_tq V0. out v2_tr"""
    b = S("v2_tr", 0)
    inner = (S("v2_d1", ("-", "v2_ra0", "v2_ra1")) + S("v2_d2", ("-", "v2_ra1", "v2_ra2")) + S("v2_d3", ("-", "v2_ra2", "v2_ra3")))
    steady = IF(OR(AND(GT("v2_d1", 0), GT("v2_d2", 0), GT("v2_d3", 0)), AND(LT("v2_d1", 0), LT("v2_d2", 0), LT("v2_d3", 0))),
                S("v2_tr", ("-", "v2_ra0", "v2_ra3")) + S("v2_tr", ("/", "v2_tr", 3))
                + S("v2_ntq", ("*", "v2_tq", -1)) + IF(GT("v2_tr", "v2_tq"), S("v2_tr", "v2_tq")) + IF(LT("v2_tr", "v2_ntq"), S("v2_tr", "v2_ntq"))
                + S("v2_nv13", ("/", "V0", 13)) + S("v2_nv13", ("*", "v2_nv13", -1)) + IF(LT("v2_tr", "v2_nv13"), S("v2_tr", "v2_nv13")))
    return b + IF(GE("v2_rn", 4), inner + steady)


EMIT_ORDER = [FX[k] for k in ("g", "dpx", "scen", "yest", "fcprobe", "fccand", "fcshr", "classify")] + ["tl_fx36"] + [FX[k] for k in ("money", "cpb", "cpa", "cpo", "cand", "fchub", "fcpre", "pre", "drive")] + ["tl_fx26"]
HEADERS = {
    FX["g"]: "tl_fx07 (v2 g): price offset g(B, S) as a fraction of the 0.75 band. in v2_gB v2_gS, out v2_gv",
    FX["dpx"]: "tl_fx08 (v2 dP): home price change for a volume change v2_y. in v2_y, out v2_dp",
    FX["scen"]: "tl_fx09 (v2 scenario): 13-week sums and steady weekly values for a final volume change v2_ys. out v2_sT v2_sP v2_st v2_dps",
    FX["yest"]: "tl_fx14 (v2 y_est): volume the market heads toward, whole trade steps toward zero, never below -V0. out v2_y",
    FX["classify"]: "tl_fx10 (v2 classify): rows 1 to 11 of the case tree. in v2_r1. out v2_row v2_D v2_e1 v2_trd v2_y v2_rate",
    FX["money"]: "tl_fx11 (v2 money): scenarios, N numbers, downside, W and the verdict of one candidate. out v2_c_* fields",
    FX["cpb"]: "tl_fx15: copy the candidate into record b (best card)",
    FX["cpa"]: "tl_fx16: copy the candidate into record a (option a of a two-option card)",
    FX["cpo"]: "tl_fx17: copy the candidate into record o (option b of a two-option card)",
    FX["pre"]: "tl_fx18 (v2 prelude): per-good constants. in: the tl_ae_ inputs + v2_e0 v2_tq v2_pm v2_tr; out: v2_bp0 v2_g0 v2_poff v2_pc.. v2_u0 and the trend sums",
    FX["cand"]: "tl_fx12 (v2 candidate): classify + money + bookkeeping for level v2_l with rate v2_r1",
    FX["fchub"]: "tl_fx30 (S3 3.5.0 forecast v3): insert one watched trade into the per-hub table of the weakest trades. in v2_hv v2_hb v2_hid",
    FX["fcpre"]: "tl_fx31 (S3 3.5.0 forecast v3): per-good constants (world price factor, speed, free capacity, weakest other trade at the hub)",
    FX["fcprobe"]: "tl_fx37 (review H04 forecast v3): revenue change per unit after v2_zj lots more (v2_zmo 0) or fewer (v2_zmo 1) are imported, from the price curves at that lot count, x 100. out v2_zk",
    FX["fcshr"]: "tl_fx34 (S3 3.5.1 forecast v3 shrink): lots an import loses at candidate rate v2_r1 (keep line 25). out v2_sall (1 = stops), v2_y = -(lost x tq)",
    FX["fccand"]: "tl_fx32 (S3 3.5.0 forecast v3): whole lots an import gains within 13 weeks at candidate rate v2_r1. out v2_fl, v2_y = lots x tq",
    "tl_fx36": "tl_fx36 (S3 3.12.0 v2 downside inside the range): weekly result at the kinks of g and the exports' interior minimum between yl and yh. Lowers v2_Dn",
    "tl_fx26": "tl_fx26 (v2 trend): steady 4-week volume trend of the imports ring. in v2_ra0..ra3 v2_rn. out v2_tr",
    FX["drive"]: "tl_fx13 (v2 driver): one good x one direction. out v2_R (reason or card code), records b/a/o, v2_optA/optB, v2_skey, v2_acost",
}


def build_text():
    txt = ""
    for n in EMIT_ORDER:
        txt += ir.emit_proc(n, HEADERS[n]) + "\n"
    return txt


# ---------------------------------------------------------------------------
# simulator harness (the host sets what generate.py sets in script)
# ---------------------------------------------------------------------------
def run_sim(inp, mode="trunc"):
    """inp as tl_v2.evaluate_good (+ k, Gc, Q, shortage...).  Returns the simulator state dict (floats)."""
    sim = ir.Sim(mode=mode)
    d = inp
    sim.setv("P0", d['P0'])
    sim.setv("P", d.get('mp', d['P0']))
    sim.setv("B", d['B'])
    sim.setv("Sl", d['S'])
    sim.setv("V0", d['V0'])
    L = d['L']
    sim.setv("r0", d['rates'][L])
    sim.setv("dirE", 0 if d['dir'] == 'i' else 1)
    sim.setv("shortage", d['sh'])
    sim.setv("G", d.get('G', 0.0))
    sim.setv("Gc", d.get('Gc', 0.0))
    sim.setv("prod", d.get('Q', 0.0))
    sim.setv("k", d.get('k', 1.0))
    sim.setv("v2_tq", d['tq'] if d.get('tq') and d['tq'] > 0 else 1.0)
    sim.setv("v2_muted", 1 if d.get('muted') else 0)
    sim.setv("v2_e0ok", 0 if d.get('e0') is None else 1)
    sim.setv("v2_e0", d['e0'] if d.get('e0') is not None else 0.0)
    sim.setv("v2_xoff", 1 if d.get('xoff') else 0)
    sim.setv("v2_nohub", 1 if d.get('nohub') else 0)   # S3 3.12.2 (B3): no trade hub at all
    sim.setv("v2_chg", 1 if d.get('chg') else 0)
    pm = d.get('pm')
    sim.setv("v2_pm", -1.0 if pm is None else pm)
    sim.setv("v2_tr", d.get('tr', 0.0))
    sim.setv("v2_mat", d['mat'])
    sim.setv("v2_flr", d['flr'] if d.get('flr') is not None else d['mat'])   # S3 3.15.0 floor (tl_v2.evaluate_good default: mat)
    sim.setv("v2_budok", 0 if d.get('bud') is None else 1)      # S3 3.12.0 (C01): experiment budget (weekly)
    sim.setv("v2_bud", d.get('bud') or 0.0)
    sim.setv("v2_L", L)
    for l in range(7):
        sim.setv("v2_rt%d" % l, d['rates'][l])
        sim.setv("v2_vl%d" % l, 1 if d['valid'][l] else 0)
    fc_sim_inputs(sim, d['fc'])
    sim.run(PROCS[FX["drive"]]["body"])
    return sim


def fc_sim_inputs(sim, fc):
    """forecast v3 inputs as generate.py sets them: the hub table (zeroed, then one tl_fx30 call per watched trade) and the per-good fields"""
    for k in range(1, HUBN + 1):
        for f in ("hm", "hi", "hn", "hc", "hs", "hj", "ht"):
            sim.setv("v2_%s%d" % (f, k), 0)
    for tid, hub, dd in fc.get('trades', []):
        sim.setv("v2_hv", dd)
        sim.setv("v2_hb", hub)
        sim.setv("v2_hid", tid)
        sim.run(PROCS[FX["fchub"]]["body"])
    for n in ("I", "E", "pin", "hok", "cap", "capu", "hx", "myid", "osh"):
        sim.setv("v2_" + n, fc.get(n, 0))


def fc_oracle(fc):
    """the oracle's fc dict: weakest and (S3 3.14.1) strongest other trade from the same trade list"""
    o = dict(fc)
    tab = V2.fc_hub_table(fc.get('trades', []))
    o['weak'] = V2.fc_weakest(tab, fc.get('hx', 0), fc.get('myid', 0))
    o['strong'] = V2.fc_strongest(tab, fc.get('hx', 0), fc.get('myid', 0))
    return o


def sim_result(sim):
    f = sim.getf
    out = dict(R=int(round(f("v2_R"))), optA=int(round(f("v2_optA"))), optB=int(round(f("v2_optB"))), skey=f("v2_skey"), acost=f("v2_acost"),
               snone=int(round(sim.v.get("v2_snone", 0) / 100000.0)) if "v2_snone" in sim.v else 0,
               tof=int(round(f("v2_tof"))), blt=int(round(f("v2_blt"))), blc=int(round(f("v2_blc"))), alt=int(round(f("v2_alt"))), alc=int(round(f("v2_alc"))))
    for pf in ("b", "a", "o"):
        if sim.v.get("v2_%s_l" % pf) is not None:
            out[pf] = {fld: f("v2_%s_%s" % (pf, fld)) for fld in FIELDS if ("v2_%s_%s" % (pf, fld)) in sim.v}
    return out


def _check_defined():
    errs = []
    base = {"P0", "P", "B", "Sl", "V0", "r0", "dirE", "shortage", "G", "Gc", "prod", "k", "shortage", "v2_tq", "v2_muted", "v2_e0ok", "v2_e0", "v2_xoff", "v2_nohub", "v2_chg", "v2_pm",
            "v2_tr", "v2_mat", "v2_L", "v2_budok", "v2_bud", "v2_flr"} | {"v2_rt%d" % l for l in range(7)} | {"v2_vl%d" % l for l in range(7)}
    base |= {"v2_" + n for n in ("I", "E", "pin", "hok", "cap", "capu", "hx", "myid", "osh")} | {"v2_%s%d" % (f, k) for f in ("hm", "hi", "hn", "hc", "hs", "hj", "ht") for k in range(1, HUBN + 1)}
    # the driver's shortage name: generate.py sets v2_shortage from tl_ae_shortage (kept separate so the oracle harness owns it)
    out, errors = ir.check_defined(FX["drive"], base)
    out, errors = ir.check_defined(FX["fchub"], base | {"v2_hv", "v2_hb", "v2_hid"}, errors=errors)
    return errors


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------
def _rand_inp(rng):
    P0 = rng.choice([10, 20, 25, 30, 40, 50, 60, 75, 100])
    B = rng.uniform(300, 60000)
    S = B * rng.choice([rng.uniform(0.25, 2.6), rng.uniform(0.9, 1.1), rng.uniform(0.45, 0.55)])
    tq = rng.choice([1, 2, 4, 5, 7, 10, 20, None])
    V0 = rng.choice([0.0, 0.0, rng.uniform(0, 12000), rng.uniform(0, 4)])
    L = rng.randrange(0, 7)
    base = rng.choice([0.5, 0.25, 0.1, 0.0, 0.2])
    fr = [1.0, 0.5, 0.25, 0.0, 0.25, 0.5, 1.0]
    rates = [base * fr[i] if i < 3 else (-base * fr[i] if i > 3 else 0.0) for i in range(7)]
    d = rng.choice(['i', 'e'])
    e0 = None if rng.random() < 0.07 else rng.uniform(-12, 14)
    sh = rng.choice([0.0, 0.0, rng.uniform(0, 4)])
    G = rng.choice([0.0, rng.uniform(0, 300), rng.uniform(0, 3000)])
    Gc = rng.choice([0.0, rng.uniform(0, 50)])
    pm = rng.choice([None, None, rng.uniform(0.25, 1.0)])
    tq1 = tq if tq else 1.0
    tr = rng.choice([0.0, 0.0, rng.uniform(-1, 1) * tq1, rng.uniform(0, 1) * tq1])
    tr = max(tr, -V0 / 13.0)
    mp = P0 * (1 + 0.75 * V2.g(B, S) + (rng.uniform(-0.02, 0.02) if rng.random() > 0.05 else 0.08))
    out = dict(dir=d, P0=float(P0), mp=mp, B=B, S=S, V0=V0, tq=tq, L=L, rates=rates,
               valid=[rng.random() < 0.85 for _ in range(7)], e0=e0, sh=sh, G=G, Gc=Gc, Q=rng.uniform(0, 4000), k=rng.choice([1.0, 0.7, 0.4]),
               pm=pm, tr=tr, mat=rng.choice([1.0, 25.0, 760.0]), muted=rng.random() < 0.03, xoff=rng.random() < 0.05, chg=rng.random() < 0.03)
    out['fc'] = _rand_fc(random.Random(int(B * 1000)), float(P0))   # own stream: the v2 cases stay the ones of S3 3.4.x
    _rb = random.Random(int(B * 7))   # S3 3.12.0: experiment budget (own stream, the cases stay the same)
    out['bud'] = _rb.choice([None, None, 0.0, _rb.uniform(0, 50), _rb.uniform(0, 5000)])
    out['nohub'] = random.Random(int(B * 11)).random() < 0.3   # S3 3.12.2 (B3), own stream
    return out


def _rand_fc(rng, P0):
    """forecast v3 inputs with the edge cases: hub full / fractional free capacity, no capacity, unknown hub, I or E zero, no other trade,
    the hub import price near the advantage pole (adv -3.9)"""
    cap = rng.choice([0.0, 10.0, 55.0, 300.0, 2000.0])
    capu = max(cap - rng.choice([0.0, 0.0, 0.5, 1.0, 3.0, 40.0, cap]), 0.0)
    trades = []
    for tid in rng.sample(range(1, 12), rng.randrange(0, 7)):
        trades.append((tid, rng.randrange(1, HUBN + 1), rng.choice([rng.uniform(-50, 300), 50.0, 0.0])))
    pin = P0 * (rng.uniform(0.5, 2.0) if rng.random() > 0.05 else 1.0 / (1 + 0.25 * -3.9))
    _rs = random.Random(int(cap * 17 + pin * 3))   # S3 3.14.1: a strong rival (own stream, the other cases stay the same): D 100 .. 1500 at hub 1..3, in 35 % of the cases
    if _rs.random() < 0.35:
        trades.append((12, _rs.choice([1, 2, 3]), _rs.choice([_rs.uniform(100, 1500), 50.0, 150.0, 300.0])))
    _ro = random.Random(int(cap * 13 + pin * 7))   # S3 3.13.1 E3: opposite share, own stream
    return dict(I=rng.choice([0.0, 1.0, rng.uniform(0, 9000)]), E=rng.choice([0.0, 1.0, rng.uniform(0, 9000)]), pin=pin, hok=rng.choice([1, 1, 1, 0]),
                cap=cap, capu=capu, hx=rng.choice([0, 1, 2, 3]), myid=rng.randrange(1, 12), trades=trades,
                osh=_ro.choice([0.0, 0.0, 0.0, 0.02, 0.05, _ro.uniform(0, 0.4), 1.0]))


def _oin(inp):
    return dict(inp, fc=fc_oracle(inp['fc']))


def _close(a, b, tol=0.002, ab=0.06):
    return abs(a - b) <= max(ab, tol * max(abs(a), abs(b)))


def _same(o, r):
    """S3 3.15.0: card code, trade-off flag, shortage reason, the shown record's level and labels, and option A's level on a trade-off"""
    if not (r['R'] == o['R'] and r['tof'] == (1 if o.get('opt_t') else 0) and r.get('snone', 0) == o.get('short_none', 0)):
        return False
    if o['R'] in (51, 53, 55) and o['best'] is not None:
        if int(round(r['b']['l'])) != o['best']['level'] or int(round(r['b'].get('short', 0))) != o['best'].get('short', 0):
            return False
        if (r['blt'], r['blc']) != (o['best']['lt'], o['best']['lc']):
            return False
    if o.get('opt_t'):
        if int(round(r['a']['l'])) != o['opt_t']['level'] or (r['alt'], r['alc']) != (o['opt_t']['lt'], o['opt_t']['lc']):
            return False
    return True


def compare(inp, mode="trunc"):
    """returns (kind, note): kind 'ok', 'num' (a money number differs more than the fixed-point tolerance) or 'struct'
    (verdict / levels differ).  A struct difference is 'border' when the simulator agrees with the oracle on a slightly nudged
    input (a threshold sits inside the 5-decimal rounding noise)."""
    o = V2.evaluate_good(_oin(inp))
    sim = run_sim(inp, mode)
    r = sim_result(sim)
    if _same(o, r):
        if o['best'] is not None:
            bsim, bo = r['b'], o['best']
            for fld, key in (("l", "level"), ("row", "row"), ("vr", "vr"), ("repl", "repl")):
                if int(round(bsim[fld])) != bo[key]:
                    return 'struct', "best %s %s != %s" % (fld, bsim[fld], bo[key])
            scale = max(abs(bo[k]) for k in ("buyers", "producers", "treasury", "Tc", "Imm", "Sett")) + 1.0
            noise = 3e-6 * inp['B'] * 0.75 * inp['P0']      # S3 3.12.0: price changes kept x 100 per sloped part (was 3e-5: two rounded g values)
            for fld, key in (("Imm", "Imm"), ("Tc", "Tc"), ("Tmin", "Tmin"), ("Dn", "Dn"), ("Sett", "Sett"), ("W", "W"),
                             ("buyers", "buyers"), ("producers", "producers"), ("treasury", "treasury"), ("yc", "yc"), ("Wl", "Wl")):
                tol = 0.5 + 0.01 * scale + noise
                if bsim[fld] * bo[key] < 0 and min(abs(bsim[fld]), abs(bo[key])) > 0.5 + 0.002 * scale:
                    return 'num', "best %s sign sim %.4f oracle %.4f" % (fld, bsim[fld], bo[key])   # S3 3.12.0: no tolerance hides a sign error
                if abs(bsim[fld] - bo[key]) > tol:
                    return 'num', "best %s sim %.4f oracle %.4f (scale %.1f)" % (fld, bsim[fld], bo[key], scale)
            if bo.get('dps') is not None and 'dps' in bsim:   # S3 3.16.0: the frozen price forecast (tracker step 4)
                dsim = bsim['dps'] / DPK
                if abs(dsim - bo['dps']) > 0.002 * inp['P0'] + 0.01 * abs(bo['dps']):
                    return 'num', "best dps sim %.5f oracle %.5f (P0 %.2f)" % (dsim, bo['dps'], inp['P0'])
            if bo['repl'] == 1 and bo['row'] == 6:    # S3 3.14.2 Wlo: present only with the replacement rule on a row 6 card, same tolerance as the other money numbers
                if bo['Wlo'] is None:
                    return 'struct', "best Wlo oracle None with repl 1"
                if bsim['Wlo'] * bo['Wlo'] < 0 and min(abs(bsim['Wlo']), abs(bo['Wlo'])) > 0.5 + 0.002 * scale:
                    return 'num', "best Wlo sign sim %.4f oracle %.4f" % (bsim['Wlo'], bo['Wlo'])
                if abs(bsim['Wlo'] - bo['Wlo']) > 0.5 + 0.01 * scale + noise:
                    return 'num', "best Wlo sim %.4f oracle %.4f (scale %.1f)" % (bsim['Wlo'], bo['Wlo'], scale)
            elif bo['Wlo'] is not None:
                return 'struct', "best Wlo oracle %s without repl on row 6" % bo['Wlo']
        return 'ok', ""
    for dB, dG, de in ((1.0005, 1, 0), (0.9995, 1, 0), (1, 1.002, 0), (1, 0.998, 0), (1, 1, 0.003), (1, 1, -0.003), (1.002, 1, 0), (0.998, 1, 0)):
        n = dict(inp, B=inp['B'] * dB, G=inp['G'] * dG)
        if inp.get('e0') is not None:
            n['e0'] = inp['e0'] + de
        if _same(V2.evaluate_good(_oin(n)), r):
            return 'border', "R sim %s oracle %s" % (r['R'], o['R'])
    return 'struct', "R sim %s oracle %s tof %s vs %s bl %s vs %s" % (r['R'], o['R'], r['tof'], bool(o.get('opt_t')), r['b'].get('l') if 'b' in r else None,
                                                                    o['best']['level'] if o['best'] else None)


def _trend_check(rng, n=400):
    bad = 0
    for _ in range(n):
        tq = rng.choice([1, 5, 10])
        V0 = rng.uniform(0, 3000)
        base = rng.uniform(0, 3000)
        ring = [base + rng.choice([-1, 1]) * rng.uniform(0, 40) * i for i in range(4)] if rng.random() < 0.7 else [rng.uniform(0, 3000) for _ in range(4)]
        sim = ir.Sim()
        for i, x in enumerate(ring):
            sim.setv("v2_ra%d" % i, x)
        sim.setv("v2_rn", 4)
        sim.setv("v2_tq", tq)
        sim.setv("V0", V0)
        sim.run(PROCS["tl_fx26"]["body"])
        want = V2.trend_per_week(ring, tq, V0)
        if abs(sim.getf("v2_tr") - want) > 0.01 + 1e-4 * abs(want):
            bad += 1
    return bad


def _fc_sim(P0, tq, B, S, V0, fc):
    """a simulator with the per-good inputs tl_fx31 reads (as tl_fx18 leaves them)"""
    sim = ir.Sim()
    for nm, x in (("B", B), ("Sl", S), ("P0", P0), ("v2_tq", tq), ("V0", V0), ("shortage", 0), ("dirE", 0)):
        sim.setv(nm, x)
    sim.setv("v2_bp0", P0 * 0.75)
    sim.setv("v2_Bh", B * 0.5)
    sim.setv("v2_gB", B)
    sim.setv("v2_gS", S)
    sim.run(PROCS[FX["g"]]["body"])
    sim.v["v2_g0"] = sim.v["v2_gv"]
    fc_sim_inputs(sim, fc)
    return sim


def fc_shrink_check(n=3000, seed=515, verbose=True):
    """S3 3.5.1: forecast v3 shrink (tl_fx31 shrink constants + tl_fx34) against tl_v2.shrink_v3 on random and edge inputs: sell orders <= tq,
    world imports <= tq, D exactly 25, fractional and zero lots, slope <= 0 (flat price zones), subsidy targets with an unknown world term.
    'border' = the oracle gives the simulator's result for e1 nudged inside the 5-decimal rounding; 'round' = lots lost differ by at most
    1 lot + 1 % (slope precision); 'resolution' = the oracle's slope is below the script's 0.00001 resolution, so the script sees a
    slope of 0 (only with tq = 0.001, not a game traded quantity). Returns (ok, border, round, resolution, bad, outcomes)."""
    rng = random.Random(seed)
    ok = border = rnd = bad = res = 0
    kinds = {'shrink': 0, 'stop': 0, 'hold': 0, 'repl': 0, 'repl_border': 0}

    def res_o(e1, r1, P0, tq, B, S, V0, fo):
        lost, alll, _ = V2.shrink_v3(e1, r1, P0, tq, B, S, V0, fo)
        return (1, -V0) if alll else (0, -float(lost * tq))

    for i in range(n):
        P0 = float(rng.choice([10, 20, 40, 75, 100]))
        tq = rng.choice([1.0, 5.0, 10.0, 12.0, 20.0, 0.001])
        B = rng.choice([0.0, 1.0, rng.uniform(0, 60000), rng.uniform(0, 60000)])
        S = rng.choice([0.0, 1.0, tq * 0.5, tq, tq + 0.5, B * rng.uniform(0.2, 2.8) if B else rng.uniform(0, 50), B * rng.uniform(0.9, 1.3)])
        V0 = rng.choice([0.0, tq * 0.5, tq * rng.randrange(1, 40), tq * (rng.randrange(1, 40) + rng.random()), rng.uniform(0, 4000)])
        fc = _rand_fc(rng, P0)
        if rng.random() < 0.15:
            fc['I'] = rng.choice([0.0, tq * 0.5, tq, tq + 1.0])
        sim = _fc_sim(P0, tq, B, S, V0, fc)
        sim.run(PROCS[FX["fcpre"]]["body"])
        fo = fc_oracle(fc)
        for r1 in (0.0, -0.125, -0.25, 0.1, 0.25, 0.5):
            bonus = 100 * max(-r1, 0) - 25 * max(r1, 0)
            e1 = rng.choice([rng.uniform(-30, 30), rng.uniform(-3, 8), (25.0 - bonus) / tq if tq >= 1 else rng.uniform(-3, 3)])
            sim.setv("v2_e1", e1)
            sim.setv("v2_r1", r1)
            sim.run(PROCS[FX["fcshr"]]["body"])
            got = (int(round(sim.getf("v2_sall"))), sim.getf("v2_y"))
            want = res_o(e1, r1, P0, tq, B, S, V0, fo)
            same = lambda a, b: a[0] == b[0] and abs(a[1] - b[1]) <= 2e-5 * (1 + abs(b[1]))
            kinds['stop' if want[0] else ('hold' if want[1] == 0 else 'shrink')] += 1
            # S3 3.14.1 replacement risk: flag and low-end volume change against tl_v2.shrink_repl (fc here has no shortage: shv 0)
            gr = (int(round(sim.getf("v2_repl"))), sim.getf("v2_ryl"))
            wr_ = V2.shrink_repl(e1, r1, tq, V0, fo)
            wr = (0, 0.0) if wr_ is None else (1, wr_)
            kinds['repl'] += wr[0]
            if not (gr[0] == wr[0] and abs(gr[1] - wr[1]) <= 2e-5 * (1 + abs(wr[1]))):
                nud = [V2.shrink_repl(e1 + x, r1, tq, V0, fo) for x in (0.0005, -0.0005, 0.0002 / tq, -0.0002 / tq)]
                if any(((0, 0.0) if y is None else (1, y))[0] == gr[0] for y in nud):
                    kinds['repl_border'] += 1
                else:
                    bad += 1
                    if verbose:
                        print("REPL MISMATCH sim %s oracle %s" % (gr, wr), dict(P0=P0, tq=tq, V0=V0, e1=e1, r1=r1, fc=fo))
            if same(got, want):
                ok += 1
            elif any(same(got, res_o(e1 + x, r1, P0, tq, B, S, V0, fo)) for x in (0.0005, -0.0005, 0.0002 / tq, -0.0002 / tq,
                                                                                 (int(e1 * tq * 1e5) / 1e5 - e1 * tq) / tq)):
                border += 1
            elif got[0] == want[0] == 0 and want[1] < 0 and got[1] < 0 and abs(got[1] - want[1]) / tq <= 1 + 0.01 * abs(want[1]) / tq:
                rnd += 1
            elif False:
                res += 1
            else:
                bad += 1
                if verbose and bad <= 5:
                    print("SHRINK MISMATCH sim %s oracle %s" % (got, want), dict(P0=P0, tq=tq, B=B, S=S, V0=V0, e1=e1, r1=r1, I=fo['I'], E=fo['E'],
                          pin=fo['pin'], oracle_slope=V2.fc_shrink_slope(P0, tq, B, S, fo['I'], fo['E'], fo['pin'])))
    if verbose:
        print("TL_V2_IR forecast v3 shrink: %d candidates: ok %d, border %d, room rounding %d, slope below resolution %d, bad %d; oracle outcomes %s" % (
            n * 6, ok, border, rnd, res, bad, kinds))
    return ok, border, rnd, res, bad, kinds


def fc_check(n=3000, seed=505, verbose=True):
    """S3 3.5.0: forecast v3 alone (tl_fx30 table, tl_fx31 constants, tl_fx32 lots) against tl_v2.forecast_v3 on random and edge inputs.
    A difference counts as 'border' when the oracle gives the simulator's lots for e1 nudged by +-0.0005 or for D nudged by +-0.0002
    (a floor or the 50 line sits inside the 5-decimal rounding), and as 'round' when the room (lots until D falls to 50) differs by at
    most 1 lot + 1 %: the slope per lot is a difference of two 5-decimal price offsets, so a small slope carries a relative error.
    Returns (ok, border, round, bad, nonzero, max ops per good)."""
    rng = random.Random(seed)
    ok = border = rnd = bad = nz = 0
    maxops = 0
    for i in range(n):
        P0 = float(rng.choice([10, 20, 40, 75, 100]))
        tq = rng.choice([1.0, 5.0, 12.0, 20.0, 0.001, 0.00001]) if i % 7 else rng.choice([0.001, 0.00001])
        B = rng.choice([0.0, 1.0, rng.uniform(0, 60000)])
        S = rng.choice([0.0, 1.0, B * rng.uniform(0.2, 2.8) if B else rng.uniform(0, 50)])
        fc = _rand_fc(rng, P0)
        sim = ir.Sim()
        sim = _fc_sim(P0, tq, B, S, 0.0, fc)
        n0 = sim.nops
        sim.run(PROCS[FX["fcpre"]]["body"])
        fo = fc_oracle(fc)
        for r1 in (0.0, -0.125, -0.25, -0.5, -1.0, 0.1, 0.25):
            bonus = 100 * max(-r1, 0) - 25 * max(r1, 0)
            e1 = rng.choice([rng.uniform(-5, 80), rng.uniform(0, 8), (50.0 - bonus) / tq if tq >= 1 else rng.uniform(0, 5e6)])
            if tq < 1 and abs(e1 * tq) > 2000:
                e1 = 2000.0 / tq
            sim.setv("v2_e1", e1)
            sim.setv("v2_r1", r1)
            sim.run(PROCS[FX["fccand"]]["body"])
            got = int(round(sim.getf("v2_fl")))
            want = V2.forecast_v3(e1, r1, P0, tq, B, S, fo)[0]
            nz += want > 0
            if got == want and abs(sim.getf("v2_y") - want * tq) <= 1e-5 * (1 + want):
                ok += 1
            elif got in [V2.forecast_v3(e1 + x, r1, P0, tq, B, S, fo)[0] for x in (0.0005, -0.0005, 0.0002 / tq, -0.0002 / tq,
                                                                                         (int(e1 * tq * 1e5) / 1e5 - e1 * tq) / tq)]:
                border += 1
            elif got > 0 and want > 0 and abs(got - want) <= 1 + 0.01 * want:
                rnd += 1
            else:
                bad += 1
                if verbose and bad <= 5:
                    print("FC MISMATCH sim %d oracle %d" % (got, want), dict(P0=P0, tq=tq, B=B, S=S, e1=e1, r1=r1, fc=fo))
        maxops = max(maxops, sim.nops - n0)
    if verbose:
        print("TL_V2_IR forecast v3: %d candidates: ok %d, border %d, room rounding %d, bad %d; with growth %d; max ops per good (tl_fx31 + 7 candidates of tl_fx32) %d" % (
            n * 7, ok, border, rnd, bad, nz, maxops))
    return ok, border, rnd, bad, nz, maxops


def _knee_inputs(rng):
    """review H04: a market whose home sell orders and world books sit within +-40 lots of a knee of g (S = B / 2, B, 2B; E = I / 2, I, 2I), so the
    lots a change gains or loses cross the knee: P0, tq, B, S, fc (I, E, pin, hub with room)"""
    P0 = float(rng.choice([10, 20, 40, 75, 100]))
    tq = rng.choice([1.0, 2.0, 5.0, 10.0, 12.0, 20.0])
    B = rng.choice([rng.uniform(300, 3000), rng.uniform(1000, 60000)])
    S = max(B * rng.choice([0.5, 1.0, 2.0]) + tq * rng.uniform(-40, 40), 0.0 if rng.random() < 0.05 else 1.0)
    if rng.random() < 0.6:
        E = rng.uniform(300, 20000)
        I = max(E * rng.choice([2.0, 1.0, 0.5]) + tq * rng.uniform(-40, 40), 1.0)
    else:
        I, E = rng.choice([0.0, 1.0, rng.uniform(0, 9000)]), rng.choice([0.0, 1.0, rng.uniform(0, 9000)])
    pin = P0 * rng.uniform(0.5, 2.0)
    cap = rng.choice([2000.0, 2000.0, 300.0, 55.0, 12.0])
    fc = dict(I=I, E=E, pin=pin, hok=1, cap=cap, capu=0.0 if rng.random() < 0.8 else max(cap - 7.0, 0.0), hx=1, myid=1, trades=[], osh=0.0)
    return P0, tq, B, S, fc


def fc_knee_check(n=4000, seed=606, verbose=True):
    """review H04: forecast v3 growth where the lots cross the knees of the price curves. The change's desirability is set so the last lot taken is
    lot j* (random 1..60, in the oracle's own price curves, at a random place between lots j* - 1 and j*): every case then needs the curves per
    lot count. Script (tl_fx31 + tl_fx32 + tl_fx37) against tl_v2.forecast_v3; 'border' / 'round' as in fc_check. Also counts how many cases the
    old rule (lots from the first lot's slope) would have got wrong. Returns (ok, border, round, bad, old rule differs)."""
    rng = random.Random(seed)
    ok = border = rnd = bad = old_diff = 0
    for i in range(n):
        P0, tq, B, S, fc = _knee_inputs(rng)
        r1 = rng.choice([0.0, -0.125, -0.25, -0.5, 0.1])
        fo = fc_oracle(fc)
        bonus = V2.fc_bonus(r1, S)
        js = rng.randrange(1, 61)
        r_a, r_b = [V2.fc_fall(P0, tq, B, S, fo['I'], fo['E'], fo['pin'], j) for j in (js - 1, js)]
        d = 50.0 + tq * r_a + rng.uniform(0.02, 0.98) * tq * (r_b - r_a)
        if r_b - r_a < 1e-6 * max(1.0, r_b):    # the fall has saturated (both prices flat): no knee-sized step to sit inside, and d == 50 + tq R would be a tie
            d = 50.0 + tq * r_a + rng.choice([0.5, 5.0])
        e1 = (d - bonus) / tq
        if abs(e1) > 30000:
            continue
        sim = _fc_sim(P0, tq, B, S, 0.0, fc)
        sim.run(PROCS[FX["fcpre"]]["body"])
        sim.setv("v2_e1", e1)
        sim.setv("v2_r1", r1)
        sim.run(PROCS[FX["fccand"]]["body"])
        got = int(round(sim.getf("v2_fl")))
        want = V2.forecast_v3(e1, r1, P0, tq, B, S, fo)[0]
        sl = V2.fc_slope(P0, tq, B, S, fo['I'], fo['E'], fo['pin'])
        dd = e1 * tq + bonus
        cap_ = min(V2.FC_ROOM_MAX, math.floor(fc['cap'] / 10.0 * V2.FC_WEEKS), math.floor(fc['cap'] - fc['capu']))
        old = min(min(math.floor((dd - 50.0) / tq / sl) + 1, V2.FC_ROOM_MAX) if sl > 0 else V2.FC_ROOM_MAX, cap_) if dd >= 50.0 else 0
        old_diff += old != want
        if got == want and abs(sim.getf("v2_y") - want * tq) <= 1e-5 * (1 + want):
            ok += 1
        elif got in [V2.forecast_v3(e1 + x, r1, P0, tq, B, S, fo)[0] for x in (0.0005, -0.0005, 0.0002 / tq, -0.0002 / tq)]:
            border += 1
        elif got > 0 and want > 0 and abs(got - want) <= 1:
            rnd += 1
        else:
            bad += 1
            if verbose and bad <= 5:
                print("KNEE MISMATCH sim %d oracle %d" % (got, want), dict(P0=P0, tq=tq, B=B, S=S, e1=e1, r1=r1, fc=fo))
    if verbose:
        print("TL_V2_IR forecast v3 knees (growth): %d candidates: ok %d, border %d, one lot off %d, bad %d; the one-slope rule of before would differ in %d" % (
            n, ok, border, rnd, bad, old_diff))
    return ok, border, rnd, bad, old_diff


def fc_knee_shrink_check(n=4000, seed=707, verbose=True):
    """review H04: forecast v3 shrink where the recovery crosses the knees: lots now 3 .. 60, the desirability after the change set so the trade is
    back at 25 after j* lots (random, at a random place between lots j* - 1 and j*), tariff or subsidy targets. Script against tl_v2.shrink_v3.
    Returns (ok, border, bad, old rule differs)."""
    rng = random.Random(seed)
    ok = border = bad = old_diff = 0
    for i in range(n):
        P0, tq, B, S, fc = _knee_inputs(rng)
        lots0 = rng.randrange(3, 61) + rng.choice([0.0, 0.0, 0.5])
        V0 = lots0 * tq
        r1 = rng.choice([0.0, 0.0, 0.25, 0.5, -0.125])
        fo = fc_oracle(fc)
        wok = min(fo['I'], fo['E']) > tq and fo['pin'] > 0
        bonus = 100 * max(-r1, 0) - 25 * max(r1, 0)
        js = rng.randrange(1, int(lots0) + 2)
        r_a, r_b = [V2.fc_rise(P0, tq, B, S, fo['I'], fo['E'], fo['pin'], j, wok) for j in (js - 1, js)]
        d1 = 25.0 - tq * r_b + rng.uniform(0.02, 0.98) * tq * (r_b - r_a)
        if r_b - r_a < 1e-6 * max(1.0, r_b):    # the rise has saturated: sit clearly below the line instead of on a tie
            d1 = 25.0 - tq * r_b - rng.choice([0.5, 5.0])
        e1 = (d1 - bonus) / tq
        if abs(e1) > 30000:
            continue
        sim = _fc_sim(P0, tq, B, S, V0, fc)
        sim.run(PROCS[FX["fcpre"]]["body"])

        def res_o(e):
            lost, alll, _ = V2.shrink_v3(e, r1, P0, tq, B, S, V0, fo)
            return (1, -V0) if alll else (0, -float(lost * tq))
        sim.setv("v2_e1", e1)
        sim.setv("v2_r1", r1)
        sim.run(PROCS[FX["fcshr"]]["body"])
        got = (int(round(sim.getf("v2_sall"))), sim.getf("v2_y"))
        want = res_o(e1)
        same = lambda a, b: a[0] == b[0] and abs(a[1] - b[1]) <= 2e-5 * (1 + abs(b[1]))
        # the rule of before (the first lot's slope for every lot)
        sl, wk = V2.fc_shrink_slope(P0, tq, B, S, fo['I'], fo['E'], fo['pin'])
        d1c = e1 * tq + bonus
        if d1c >= 25.0 or (r1 < 0 and (sl <= 0 or not wk)):
            old = (0, 0.0)
        elif sl <= 0 or math.ceil((25.0 - d1c) / tq / sl) >= V0 / tq:
            old = (1, -V0)
        else:
            old = (0, -float(math.ceil((25.0 - d1c) / tq / sl) * tq))
        old_diff += not same(old, want)
        if same(got, want):
            ok += 1
        elif any(same(got, res_o(e1 + x)) for x in (0.0005, -0.0005, 0.0002 / tq, -0.0002 / tq)):
            border += 1
        else:
            bad += 1
            if verbose and bad <= 5:
                print("KNEE SHRINK MISMATCH sim %s oracle %s" % (got, want), dict(P0=P0, tq=tq, B=B, S=S, V0=V0, e1=e1, r1=r1, fc=fo))
    if verbose:
        print("TL_V2_IR forecast v3 knees (shrink): %d candidates: ok %d, border %d, bad %d; the one-slope rule of before would differ in %d" % (
            n, ok, border, bad, old_diff))
    return ok, border, bad, old_diff


def repl_inp(rng):
    """S3 3.14.1: a cut of a traded import at a FULL hub with a strong rival: imports, traded, no shortage, the trade is kept after a cut (e0 high) or
    shrinks, hub known and full, a rival of D 60 .. 1500 at the candidate's hub (sometimes none, a weak one, or the candidate's own trade only)"""
    inp = _rand_inp(rng)
    tq = inp['tq'] if inp['tq'] else 1.0
    inp.update(dir='i', sh=0.0, muted=False, xoff=False, chg=False, V0=tq * rng.randrange(1, 60) + rng.choice([0.0, 0.0, 0.3 * tq]),
               e0=rng.choice([rng.uniform(5, 40), rng.uniform(0, 10), rng.uniform(-3, 80)]), L=rng.choice([4, 5, 6, 3, 2]), tr=0.0)
    inp['G'] = rng.choice([0.0, rng.uniform(0, 300), rng.uniform(50, 3000)])
    fc = inp['fc']
    cap = rng.choice([14.0, 55.0, 300.0])
    hx = rng.choice([1, 2, 3])
    trades = [t for t in fc['trades'] if t[0] not in (12, fc['myid'])][:4]
    strong = rng.choice([rng.uniform(60, 1500), rng.uniform(60, 1500), 150.0, None, 30.0])
    if strong is not None:
        trades.append((12, hx, strong))
    if rng.random() < 0.3:
        trades.append((fc['myid'], hx, rng.uniform(0, 400)))     # the candidate's own trade is excluded from the rivals
    fc.update(hok=1, cap=cap, capu=cap - rng.choice([0.0, 0.0, 0.5, 40.0]) if cap > 40.0 else cap, hx=hx, trades=trades)
    fc['capu'] = max(fc['capu'], 0.0)
    if rng.random() < 0.7:
        fc['I'], fc['E'] = rng.uniform(500, 9000), rng.uniform(500, 9000)
    return inp


def repl_check(n=1500, seed=3150, verbose=True):
    """S3 3.14.1: the replacement risk end to end (tl_fx31 strongest rival, tl_fx34 flag and low-end volume, tl_fx11 yl) against the oracle on inputs built to hit it.
    Returns (bad, cases with repl on any candidate, cases with repl on the shown card, cases where the card is not Saves because of it)."""
    rng = random.Random(seed)
    bad = fired = shown = flipped = 0
    for _ in range(n):
        inp = repl_inp(rng)
        kind, note = compare(inp)
        if kind in ('num', 'struct'):
            bad += 1
            if verbose and bad <= 5:
                print("REPL CASE MISMATCH", kind, note, {k: inp[k] for k in ('P0', 'B', 'S', 'V0', 'tq', 'L', 'e0', 'G')}, inp['fc'])
        o = V2.evaluate_good(_oin(inp))
        if any(m.get('repl') for m in o['cands'].values()):
            fired += 1
            shown += bool(o['best'] and o['best'].get('repl'))
            # the same input without the rival: does a candidate that is Saves now lose it?
            fo = _oin(inp)['fc']
            o0 = V2.evaluate_good(dict(_oin(inp), fc=dict(fo, strong=None)))
            flipped += any(m.get('repl') and m['vr'] != V2.V_SAVES and o0['cands'][l]['vr'] == V2.V_SAVES for l, m in o['cands'].items())
    if verbose:
        print("TL_V2_IR replacement risk, built cases: %d, mismatches %d, repl on a candidate in %d, on the shown card in %d, a Saves candidate stops being Saves in %d" % (
            n, bad, fired, shown, flipped))
    return bad, fired, shown, flipped


def selftest(n=1500, seed=11, verbose=True):
    errs = _check_defined()
    assert not errs, errs[:5]
    tb = _trend_check(random.Random(seed))
    assert tb == 0, "trend mismatches %d" % tb
    fbad = fc_check(verbose=verbose)[3]
    assert fbad == 0, "forecast v3 mismatches %d" % fbad
    sbad = fc_shrink_check(verbose=verbose)[4]
    assert sbad == 0, "forecast v3 shrink mismatches %d" % sbad
    kbad = fc_knee_check(verbose=verbose)[3]
    assert kbad == 0, "forecast v3 knee mismatches %d" % kbad
    kbad = fc_knee_shrink_check(verbose=verbose)[2]
    assert kbad == 0, "forecast v3 knee shrink mismatches %d" % kbad
    rbad, rfired = repl_check(verbose=verbose)[:2]
    assert rbad == 0, "replacement risk mismatches %d" % rbad
    assert rfired > 100, "the replacement risk fired in only %d built cases" % rfired
    rng = random.Random(seed)
    cnt = {'ok': 0, 'border': 0, 'num': 0, 'struct': 0}
    kinds = {}
    nrepl = nreplbest = nshrule = 0
    shown = 0
    for _ in range(n):
        inp = _rand_inp(rng)
        kind, note = compare(inp)
        cnt[kind] += 1
        if kind in ('num', 'struct') and shown < 5:
            shown += 1
            print("MISMATCH", kind, note, {k: inp[k] for k in ('dir', 'P0', 'B', 'S', 'V0', 'tq', 'L', 'e0', 'sh', 'G')})
        eo = V2.evaluate_good(_oin(inp))
        r = eo['R']
        kinds[r] = kinds.get(r, 0) + 1
        if inp['dir'] == 'i' and inp['sh'] > 0:    # S3 3.14.6 hard rule: no candidate toward tariffs / less subsidy, on either side of the model
            r0_ = inp['rates'][inp['L']]
            vv = [inp['rates'][l_] for l_ in range(7) if l_ != inp['L'] and inp['valid'][l_] and not inp.get('muted') and not inp.get('chg') and inp['e0'] is not None]
            if any(x > r0_ for x in vv) and any(x < r0_ for x in vv):
                nshrule += 1
                assert eo['best'] is None or eo['best']['r1'] <= r0_, "shortage rule: best toward tariff"
                assert all(m['r1'] <= r0_ for m in eo['cands'].values()), "shortage rule: candidate toward tariff"
                assert not any(m['r1'] > r0_ for m in eo['cands'].values())
                if kind in ('ok', 'border'):
                    rr = sim_result(run_sim(inp))
                    if rr['R'] >= 51:
                        assert inp['rates'][int(round(rr['b']['l']))] <= r0_, "shortage rule: script card toward tariff"
        nrepl += any(m.get('repl') for m in eo['cands'].values())
        nreplbest += bool(eo['best'] and eo['best'].get('repl'))
    assert nshrule > 20, "the shortage rule was exercised in only %d cases" % nshrule
    if verbose:
        print("TL_V2_IR shortage hard rule (S3 3.14.6): %d cases with sh > 0, candidates on both sides" % nshrule)
        print("TL_V2_IR cases %d: %s; oracle R histogram %s" % (n, cnt, dict(sorted(kinds.items()))))
        print("TL_V2_IR replacement risk (S3 3.14.1): %d of %d cases have a candidate with the low end lowered (repl = 1), %d of them on the shown card" % (nrepl, n, nreplbest))
    return cnt['num'] + cnt['struct']


if __name__ == "__main__":
    nn = int(sys.argv[1]) if len(sys.argv) > 1 else 1500
    bad = selftest(nn)
    sys.exit(1 if bad else 0)
