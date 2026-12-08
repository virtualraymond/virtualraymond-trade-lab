#!/usr/bin/env python3
"""Decision impact tracker ("Your changes"): part of Trade Lab since S3 3.6.0 (was the standalone mod Trade Lab Impact, I 0.2.1).
Imported by tools/generate.py, which merges `files` into its own output and writes everything (--prod strips debug_log lines).
Every name keeps the tli_ prefix and the journal entry key stays je_tli_changes, so saves made with the standalone mod load unchanged.
S3 3.6.0: at a detected import change the tracker also freezes Trade Lab's card prediction for that change (tli_pred, fields pk/pt/pw/py).

Measures what really happened after each IMPORT tariff/subvention level change: every week for 13 weeks,
treasury (import tariff line + cheaper government buying), industry (buyers + home producers) and net.
Same math as the offline checker `tools/tl_track.py --impact` in the Trade Lab repo (the oracle).
Game readers are copied from Trade Lab (tools/generate.py there): market-goods script values, import level
triggers, law base rates, market owner law, and the government-use building scan (GUI bridge).

Do not run this file: run tools/generate.py.
"""
import os, re, sys

# I 0.9.0 (S3 3.14.4, owner "in the finished card there are no industry?"): industry is split into Buyers (B) and Producers (Pr) everywhere it is stored or shown:
#   history rows buy / pro (totals), ab (Buyers per week), checkpoints c<X>b / c<X>p (per week, frozen like c<X>t / c<X>n); the finished card shows a 2 x 2 grid
#   Treasury / Buyers / Producers / Net (totals and per week) and the checkpoint table has Buyers and Producers rows. Rows and frozen checkpoints written
#   before the split carry BP_NA (no split known): the card shows the combined Industry and a grey dash for the split.
# I 0.7.0 (external review H13): (e) verdict NO EFFECT when |net per week since the change| < 1 (was the direct transfer |T| / wk);
#   (f) co-intervention: a change on a good while the other direction of the SAME good is open marks both slots cannot-attribute (ca = 999);
#   (g) a steady pre-change trend in the baseline ring (3 same-sign steps, |newest - oldest| >= tq) marks the new slot cannot-attribute.
BUILD = "I 0.11.2"   # tracker version in the tli WEEK line; the Trade Lab build stamp is BUILD in generate.py
DEFAULT_GAME = r"C:\Program Files (x86)\Steam\steamapps\common\Victoria 3\game"
GAME = getattr(sys.modules.get("__main__"), "GAME", None) or DEFAULT_GAME   # generate.py --game

BOM = "\ufeff"
D = "[TimeKeeper.GetCurrentDate.GetString]"
LEVELS = ["max_tariffs", "high_tariffs", "low_tariffs", "no_tariffs_or_subventions",
          "low_subventions", "high_subventions", "max_subventions"]
LAWS = "law_mercantilism law_protectionism law_free_trade law_isolationism law_canton_system law_sakoku".split()
# S3 3.12.1 (Japan bug B1): law_canton_system and law_sakoku have parent = law_isolationism, so has_law_or_variant on
# isolationism is true for them too: test the variants first, isolationism last (indexes unchanged)
# S3 3.14.7 (Qing error.log, every week): has_law_or_variant refuses a variant ("Given law is a variant, we expect the parent");
# vanilla tests canton_system / sakoku with has_law, so the variants use has_law and the parents keep has_law_or_variant
def law_trig(lw):
    return "has_law" if lw in ("law_canton_system", "law_sakoku") else "has_law_or_variant"
LAW_TEST = sorted(enumerate(LAWS), key=lambda t: t[1] == "law_isolationism")
WEEKS = 26          # tracking window (S3 3.7.0: was 13; final verdict at 26, week 13 is a "so far" read)
CKPTS = (4, 9, 13)  # S3 3.7.0 checkpoints frozen into the slot (week 26 = the history row's end values)
CKF = ["c%d%s" % (X, f) for X in CKPTS for f in "dtn"]   # c<X>d volume change vs baseline, c<X>t treasury / week, c<X>n net / week
CKFB = ["c%d%s" % (X, f) for X in CKPTS for f in "bp"]  # S3 3.14.4 (I 0.9.0): c<X>b Buyers / week, c<X>p Producers / week at the checkpoint
BP_NA = 99999999    # S3 3.14.4: "no Buyers / Producers split stored" (rows and frozen checkpoints written before I 0.9.0)
BASE_WEEKS = 4      # baseline ring
SPLIT = False       # S3 3.16.0: True = 8 automatic slots 1..8 + 8 yours 9..16; False = 12 shared, yours never cut short an automatic one (variable budget)
NS = 16 if SPLIT else 12   # open slots
NH = 24             # history rows (S3 3.16.0: 12 automatic 0..11 + 12 yours 12..23)
NA_AUTO = 8         # S3 3.16.0: slots 1..NA_AUTO hold automatic changes (origin 1), the rest your own
NH_AUTO = 12        # S3 3.16.0: history rows 0..NH_AUTO-1 hold automatic changes, the rest your own
PRICE_RANGE = 0.75  # common/defines/00_defines.txt PRICE_RANGE

def gread(rel):
    return open(os.path.join(GAME, rel), encoding="utf-8-sig").read()

# ---- goods: base price (cost) and traded_quantity from GAME common/goods/00_goods.txt ----
PRICE, TQ, _cur = {}, {}, None
for _l in gread("common/goods/00_goods.txt").splitlines():
    _m = re.match(r"^([a-z_]+) = \{", _l)
    if _m:
        _cur = _m.group(1)
    _m = re.match(r"^\s*cost = ([0-9.]+)", _l)
    if _m and _cur not in PRICE:
        PRICE[_cur] = _m.group(1)
    _m = re.match(r"^\s*traded_quantity = ([0-9.]+)", _l)
    if _m and _cur not in TQ:
        TQ[_cur] = _m.group(1)
ALL = list(PRICE)
assert len(ALL) == 54, len(ALL)
GOODS = [g for g in ALL if g in TQ]          # tradeable goods (services, transportation, electricity, gold have no traded_quantity)
assert len(GOODS) == 50, len(GOODS)
GI = {g: i + 1 for i, g in enumerate(GOODS)}  # good index 1..50 stored in slot/history variables

# ---- law base rates (copied from Trade Lab parse_laws / defines) ----
def parse_laws():
    out, cur = {}, None
    for l in gread("common/laws/01_trade_policy.txt").splitlines():
        m = re.match(r"^(law_\w+) = \{", l)
        if m:
            cur = m.group(1)
            out[cur] = {}
        m = re.match(r"^\t\t(state_(?:tariff|subvention)_(?:import|export)_add) = ([0-9.]+)", l)
        if m and cur:
            out[cur][m.group(1)] = float(m.group(2))
    return out
LAWTAB = parse_laws()
for _lw in LAWS:
    assert _lw in LAWTAB, _lw
assert LAWTAB["law_protectionism"]["state_subvention_import_add"] == 0.5
DEF = {}
for _l in gread("common/defines/00_defines.txt").splitlines():
    _m = re.match(r"^\s*((?:TARIFF|SUBVENTION)_LEVEL_EFFECT_(?:LOW|HIGH|MAXIMUM)) = ([0-9.]+)", _l)
    if _m:
        DEF[_m.group(1)] = float(_m.group(2))
    _m = re.match(r"^\s*PRICE_RANGE = ([0-9.]+)", _l)
    if _m:
        assert float(_m.group(1)) == PRICE_RANGE, _l
assert len(DEF) == 6, DEF
FR_T = [DEF["TARIFF_LEVEL_EFFECT_MAXIMUM"], DEF["TARIFF_LEVEL_EFFECT_HIGH"], DEF["TARIFF_LEVEL_EFFECT_LOW"]]
FR_S = [DEF["SUBVENTION_LEVEL_EFFECT_LOW"], DEF["SUBVENTION_LEVEL_EFFECT_HIGH"], DEF["SUBVENTION_LEVEL_EFFECT_MAXIMUM"]]

def fnum(x):
    return ("%.6f" % x).rstrip("0").rstrip(".")

def V(name, fmt="|2"):
    return "[THIS.GetCountry.MakeScope.Var('%s').GetValue%s]" % (name, fmt)

def sv(name, value):
    return "set_variable = { name = %s value = %s }" % (name, value)

def cv(name, add):
    return "change_variable = { name = %s add = %s }" % (name, add)

class Out:
    def __init__(self):
        self.s, self.d = [], 0
    def l(self, t):
        self.s.append("\t" * self.d + t)
    def o(self, t):
        self.l(t + " = {")
        self.d += 1
    def c(self):
        self.d -= 1
        self.l("}")
    def iff(self, cond):
        self.o("if")
        self.l("limit = { %s }" % cond)
    def text(self):
        assert self.d == 0, self.d
        return "\n".join(self.s) + "\n"

files = {}

# ---------------- journal entry (keys copied from Trade Lab je_tl_lab, which cites vanilla sources) ----------------
files["common/journal_entries/tli_journal.txt"] = """je_tli_changes = {
	icon = "gfx/interface/icons/event_icons/event_trade.dds"
	group = je_group_internal_affairs
	transferable = no
	can_revolution_inherit = no
	activation_description = {
		always = yes
	}
	possible = {
		always = yes
	}
	weight = 100
	should_be_pinned_by_default_uninvolved_or_context = yes
	outcome = {
		flags = { hidden invalid_outcome }
		conclusion_desc = je_standard_failure_conclusion_desc
		trigger = {
			always = yes
		}
	}
}
"""
# S3 3.6.0: "Your changes" is a tab of the Trade Lab entry (Raymond 2026-12-05 "okay"). The key je_tli_changes stays defined so saves made with
# the standalone mod load; its hidden invalid outcome (vanilla pattern: common/journal_entries/00_abolish_monarchy.txt, flags = { hidden invalid_outcome })
# removes the old entry quietly. tli_week now runs from Trade Lab's weekly pulse (tl_week), so it never runs twice in a week.

# ---------------- script values: market-goods readers over the saved scope scope:tli_mg (Trade Lab tl_v_*, probe-proven) ----------------
VALS = [("imports", "market_goods_imports"), ("buy_orders", "market_goods_buy_orders"),
        ("sell_orders", "market_goods_sell_orders"), ("pricier", "market_goods_pricier"),
        ("consumption", "market_goods_consumption"), ("production", "market_goods_production")]
files["common/script_values/tli_values.txt"] = (
    "# Trade Lab Impact readers (generated by tools/generate.py). Same pattern as Trade Lab tl_v_*.\n" +
    "".join("tli_v_%s = {\n\tvalue = 0\n\tscope:tli_mg = { add = %s }\n}\n" % (k, t) for k, t in VALS))

# ---------------- weekly effect ----------------
SLOTF = ["g", "o", "n", "wk", "nb", "law", "i0", "l0", "p0", "T", "Gv", "B", "Pr",
         "wT", "wGv", "wB", "wPr", "imp", "pd", "ca", "lim", "dq1", "dq2", "dq3", "tag",
         "st", "si", "sn", "wt", "wi", "wn", "pb", "pn", "d",   # display: since / this week treasury, industry, net; price before / now
         "pk", "pt", "pw", "py",   # S3 3.6.0 Trade Lab prediction frozen at the change (see tli_pred)
         "at", "an"] + CKF + [      # S3 3.6.0 treasury / net per week since the change (st / wk, sn / wk) for the comparison
         "sw", "oc", "cf",         # S3 3.7.0 settled weeks, other changes while open, pre-3.7 marker (weeks tracked before 3.7.0, 0 = new)
         "au",                     # S3 3.9.0 1 = the change was made by Trade Lab's automatic changes (card shows "Auto")
         "og", "cl", "cn",         # S3 3.10.0 origin (ORIGINS), the card's level (-1 none) and its predicted Net per week at the change
         "wl",                     # S3 3.14.2 (Trade Lab I 0.8.0) the card's Net per week at the LOW end (tl_<g>_vwl, replacement rule), WL_NA = none; slot only (history unchanged)
         "ab"] + CKFB + [          # S3 3.14.4 Buyers per week since the change (B / wk), and the Buyers / Producers checkpoints
         "c0", "cmn", "cmx", "cpv", "sh"]   # S3 3.14.20 (I 0.10.0) market shock: market trade capacity at the change (tl_cap), lowest 2-week-held
                                   # level (max of this and last week), highest 2-week-held level (min of the two), last week's level, sh 0 none / 1 drop / 2 rise
HISTF = ["g", "o", "n", "wk", "tre", "ind", "buy", "pro", "ab", "net", "tag", "end", "i0", "imp", "pb", "pn", "d", "pk", "pt", "pw", "py", "an",
         "at"] + CKF + ["sw", "oc", "cf", "au", "og", "cl", "cn"] + CKFB   # S3 3.7.0; au S3 3.9.0; buy / pro / ab / CKFB S3 3.14.4 (BP_NA on older rows); history cf 99 = finished before 3.7.0 (13-week result, no checkpoints)
EXTF = CKF + CKFB + ["ab", "sw", "oc", "cf", "au", "og", "cl", "cn"]   # S3 3.7.0 fields copied slot -> history (au S3 3.9.0; CKFB, ab S3 3.14.4)
# S3 3.16.0 (I 0.11.0) post-mortem, slot and history: pp card price change forecast (steady, money; FNA none), e1 traders' earnings after the change
# as forecast (revenue per traded quantity, the game's desirability base; FNA none), em the same measured at the last checkpoint, yr / mo date of the
# change (yr 0 = before the update), id unique change id (the open row), k2..k5 step marks (0 no forecast, 1 right, 2 wrong: earnings, imports,
# price, money), cz cause code (CAUSES), cx its factor, f1 / f2 the two main context flags (FLAGS). Slot only: sy situation type (1..10, 0 none),
# fz flags at the change (1 hub full, 2 short at the price cap, 4 a cut while trade was still rising, 8 the government buys > 25%), b0 / q0 buy orders
# and production at the change.
ROWF = ["pp", "e1", "em", "yr", "mo", "id", "k2", "k3", "k4", "k5", "cz", "cx", "f1", "f2"]
SLOTX = ["sy", "fz", "b0", "q0"]
SLOTF += ROWF + SLOTX
HISTF += ROWF
EXTF += ROWF
FNA = 9999999
ROWF_DEF = {"pp": FNA, "e1": FNA, "em": FNA}
MIG_S = ("pk", "pt", "pw", "py", "at", "an")   # set to 0 on slots / history rows written before S3 3.6.0
MIG_H = ("pk", "pt", "pw", "py", "an")
PREDF = ("pk", "pt", "pw", "py")
WL_NA = 9999999   # S3 3.14.2: "no low-end Net on the card" (money values are clamped to +-2,000,000 by Trade Lab)
# S3 3.10.0 origin of a change (og): who made it. 0 unknown, 1 Auto (Trade Lab on its own), 2 Apply (you pressed Apply on Trade Lab's card),
#   3 you set by hand exactly the level the card advised (pk 1 / 2), 4 you chose another level than the card (pk 3), 5 no card for it (pk 0; all exports).
#   Trade Lab's calls = 1..3, your own calls = 4..5. cl / cn = the card's level and predicted Net per week (tl_<g>_vwi) at the change (-1 / 0 without a card).
# S3 3.15.0: 6 Apply A on a trade-off card (the treasury's option), 7 Apply B (the country's option); both are Trade Lab's calls.
ORIGINS = {1: "Auto", 2: "Apply", 3: "You, as advised", 4: "You, other level", 5: "You, no advice", 6: "Trade-off, treasury pick", 7: "Trade-off, country pick"}
SCG = (0, 1, 2, 3, 4, 5, 6, 7)
SC_T, SC_Y = (1, 2, 3, 6, 7), (4, 5)   # Trade Lab's calls / your own calls
# pk: 0 Trade Lab had no card for this good (or exports, or the card is a trap / hold / muted / blocked), 1 Go card for exactly this level,
#     2 Test card ("~" estimate) for exactly this level, 3 the card pointed to a different level (no prediction for what was done).
# pt: card Treasury per week (tl_<g>_ani, v2 Sett, settled week), pw: card Net per week (tl_<g>_vwi, v2 W),
# py: card import change in units over 13 weeks (tl_<g>_vyi, v2 yc). All 0 unless pk is 1 or 2.
# d = direction: 0 imports, 1 exports (I 0.2.0). "i0" / "imp" hold the traded volume of that direction (names kept for saves).
# Per good and direction (prefix tli_<good>_): level il / el, slot pointer slot / eslot, ring count rn / ern,
# volume ring q / x, tariff line ring t / u; the price ring p is shared (counted by rn, and ern <= rn always).
DIRS = [
    dict(d=0, tok="imp", trig="import_tariff_level", lv="tli_lv", il="il", slot="slot", rn="rn", q="q", t="t",
         val="tli_v_imports", vol="tli_imp", rate="tli_ir", line="tli_li", bt="tli_bti", bs="tli_bsi"),
    dict(d=1, tok="exp", trig="export_tariff_level", lv="tli_elv", il="el", slot="eslot", rn="ern", q="x", t="u",
         val="tli_svx01", vol="tli_exp", rate="tli_er", line="tli_le", bt="tli_bte", bs="tli_bse"),
]
# tag codes: 0 too early, 1 no effect, 2 good (so far), 3 costs money, 4 cannot attribute, 5 no baseline, 6 cannot judge (S3 3.7.0, history only)
# history end codes: 0 full window (26 weeks; 13 before S3 3.7.0), 1 level changed again, 2 cut short (all slots busy),
#   S3 3.7.0: 3 cannot judge - the market owner's trade law changed, 4 cannot judge - the market owner changed (tag 6; checkpoints kept)
#   I 0.6.3 (S3 3.12.1, Japan bug B1): Sakoku / Canton system read as themselves, not as isolationism (a save that logged law 3
#     under them sees one law change and closes its open slots)
#   I 0.6.2 (S3 3.12.0 H08): 5 cannot judge - no data for the good (not in the market, or the level unreadable) for 2 weeks in a row;
#   end 3 also covers a rewritten rate table (the law's base rates differ from last week's without a law change; WEEK lawchg=2)
#   S3 3.14.20 (I 0.10.0): 7 cannot judge - market shock: while the slot was open, the market's trade capacity stayed (2 weeks running) at least
#     30% below its level at the change (drop, sh 1) or at least 50% above it (rise, sh 2), and by at least 25 capacity. Applies to a slot that
#     would end 0 / 1 / 2 (tag 6). Open shocked slots are left out of the live scorecard and the kill-switch sum at once.
SHOCK_DROP, SHOCK_RISE, SHOCK_MIN = 0.7, 1.5, 25   # design_shock_elasticity_2026-12-06 Part A (Raymond's yes 2026-12-06: drops and rises)
# S3 3.7.0 settled: sw = weeks since the traded volume of the slot's good and direction last changed (|change| < 0.01 counts as none).
# S3 3.7.0 other changes: oc = other level changes (any good / direction) detected while the slot was open; a new slot starts with the
#   decisions already detected earlier in the same scan (tli_decn), so changes in one scan count both ways.

def eff_rate(w, lv_var="tli_lv", out="tli_ir", bt="tli_bti", bs="tli_bsi"):
    """in var:<lv_var> (0..6), out var:<out> (signed share of the base price: tariff +, subvention -). Needs the law base rates."""
    w.l(sv(out, 0))
    for lv in (0, 1, 2):
        w.iff("var:%s = %d" % (lv_var, lv))
        w.l("change_variable = { name = %s add = { value = var:%s multiply = %s } }" % (out, bt, fnum(FR_T[lv])))
        w.c()
    for lv in (4, 5, 6):
        w.iff("var:%s = %d" % (lv_var, lv))
        w.l("change_variable = { name = %s add = { value = var:%s multiply = -%s } }" % (out, bs, fnum(FR_S[lv - 4])))
        w.c()

def law_chain(w, scope_owner):
    """base import rates of a trade law (Trade Lab owner_law_chain): market-wide tariffs use the market OWNER's law."""
    for k, (i, lw) in enumerate(LAW_TEST):
        w.o("if" if k == 0 else "else_if")
        w.l("limit = { %s = law_type:%s }" % (law_trig(lw), lw))
        w.o("ROOT")
        w.l(sv("tli_law", i))
        w.l(sv("tli_bti", fnum(LAWTAB[lw].get("state_tariff_import_add", 0.0))))
        w.l(sv("tli_bsi", fnum(LAWTAB[lw].get("state_subvention_import_add", 0.0))))
        w.l(sv("tli_bte", fnum(LAWTAB[lw].get("state_tariff_export_add", 0.0))))
        w.l(sv("tli_bse", fnum(LAWTAB[lw].get("state_subvention_export_add", 0.0))))
        w.c()
        w.c()
    w.o("else")
    w.o("ROOT")
    w.l(sv("tli_law", 6))
    w.l(sv("tli_bti", 0))
    w.l(sv("tli_bsi", 0))
    w.l(sv("tli_bte", 0))
    w.l(sv("tli_bse", 0))
    w.c()
    w.c()

def offset(w, out, b, s):
    """var:out = 0.75 x clamp((b - s) / min(b, s), -1, 1); b and s are variable names, both >= 1 (caller guarantees)."""
    w.l(sv("tli_mn", "var:%s" % b))
    w.iff("var:%s < var:%s" % (s, b))
    w.l(sv("tli_mn", "var:%s" % s))
    w.c()
    w.l(sv(out, "var:%s" % b))
    w.l("change_variable = { name = %s subtract = var:%s }" % (out, s))
    w.l("change_variable = { name = %s divide = var:tli_mn }" % out)
    w.iff("var:%s > 1" % out)
    w.l(sv(out, 1))
    w.c()
    w.iff("var:%s < -1" % out)
    w.l(sv(out, -1))
    w.c()
    w.l("change_variable = { name = %s multiply = %s }" % (out, fnum(PRICE_RANGE)))

def eff_calc():
    """tli_calc: one week of one open slot, on scratch variables.
    in: tli_x_* (slot, loaded; tli_x_d = direction), tli_vol tli_bo tli_so tli_cons tli_prod tli_G tli_ln tli_pd tli_base tli_tq
    out: tli_x_* updated (week count, sums, this-week values, flags, tag)."""
    w = Out()
    w.o("tli_calc")
    # S3 3.7.0 settled counter: compare this week's volume with the slot's last one (before it is replaced below)
    w.o("if")
    w.l("limit = { var:tli_x_wk >= 1 }")
    w.l(sv("tli_sd", "var:tli_vol"))
    w.l("change_variable = { name = tli_sd subtract = var:tli_x_imp }")
    w.iff("var:tli_sd < 0")
    w.l("change_variable = { name = tli_sd multiply = -1 }")
    w.c()
    w.o("if")
    w.l("limit = { var:tli_sd < 0.01 }")
    w.l(cv("tli_x_sw", 1))
    w.c()
    w.o("else")
    w.l(sv("tli_x_sw", 0))
    w.c()
    w.c()
    w.o("else")
    w.l(sv("tli_x_sw", 0))
    w.c()
    w.l(cv("tli_x_wk", 1))
    w.l(sv("tli_x_imp", "var:tli_vol"))
    w.l(sv("tli_x_pd", "var:tli_pd"))
    for f in ("wT", "wGv", "wB", "wPr"):
        w.l(sv("tli_x_" + f, 0))
    w.l(sv("tli_dP", 0))
    w.l(sv("tli_att", 0))
    w.iff("var:tli_x_nb = 0")
    # volume change and the tariff line of this direction
    w.l(sv("tli_dimp", "var:tli_vol"))
    w.l("change_variable = { name = tli_dimp subtract = var:tli_x_i0 }")
    w.l(sv("tli_x_wT", "var:tli_ln"))
    w.l("change_variable = { name = tli_x_wT subtract = var:tli_x_l0 }")
    # last three dImp (newest first) for the no-effect test
    w.l(sv("tli_x_dq3", "var:tli_x_dq2"))
    w.l(sv("tli_x_dq2", "var:tli_x_dq1"))
    w.l(sv("tli_x_dq1", "var:tli_dimp"))
    # price effect
    w.o("if")
    w.l("limit = { var:tli_bo >= 1 var:tli_so >= 1 }")
    w.l(sv("tli_att", 1))
    offset(w, "tli_on", "tli_bo", "tli_so")
    w.o("if")
    w.l("limit = { var:tli_x_d = 1 }")
    # exports: without the change the buy orders would differ by the export change
    w.l(sv("tli_scf", "var:tli_bo"))
    w.l("change_variable = { name = tli_scf subtract = var:tli_dimp }")
    w.o("if")
    w.l("limit = { var:tli_scf < 1 }")
    w.l(sv("tli_oc", "-" + fnum(PRICE_RANGE)))
    w.c()
    w.o("else")
    offset(w, "tli_oc", "tli_scf", "tli_so")
    w.c()
    w.c()
    w.o("else")
    # imports: without the change the sell orders would differ by the import change
    w.l(sv("tli_scf", "var:tli_so"))
    w.l("change_variable = { name = tli_scf subtract = var:tli_dimp }")
    w.o("if")
    w.l("limit = { var:tli_scf < 1 }")
    w.l(sv("tli_oc", fnum(PRICE_RANGE)))
    w.c()
    w.o("else")
    offset(w, "tli_oc", "tli_bo", "tli_scf")
    w.c()
    w.c()
    w.l(sv("tli_dP", "var:tli_on"))
    w.l("change_variable = { name = tli_dP subtract = var:tli_oc }")
    w.l("change_variable = { name = tli_dP multiply = var:tli_base }")
    # at the limit: |offset| >= 0.7499
    w.o("if")
    w.o("limit")
    w.o("OR")
    for v in ("tli_on", "tli_oc"):
        w.l("var:%s >= 0.7499" % v)
        w.l("var:%s <= -0.7499" % v)
    w.c()
    w.c()
    w.l(cv("tli_x_lim", 1))
    w.c()
    # Gv = -dP x G ; B = -dP x max(cons - G, 0) ; Pr = dP x prod
    w.l(sv("tli_x_wGv", "var:tli_dP"))
    w.l("change_variable = { name = tli_x_wGv multiply = var:tli_G }")
    w.l("change_variable = { name = tli_x_wGv multiply = -1 }")
    w.l(sv("tli_cb", "var:tli_cons"))
    w.l("change_variable = { name = tli_cb subtract = var:tli_G }")
    w.iff("var:tli_cb < 0")
    w.l(sv("tli_cb", 0))
    w.c()
    w.l(sv("tli_x_wB", "var:tli_dP"))
    w.l("change_variable = { name = tli_x_wB multiply = var:tli_cb }")
    w.l("change_variable = { name = tli_x_wB multiply = -1 }")
    w.l(sv("tli_x_wPr", "var:tli_dP"))
    w.l("change_variable = { name = tli_x_wPr multiply = var:tli_prod }")
    w.c()
    w.o("else")
    w.l(cv("tli_x_ca", 1))
    w.c()
    for f in ("T", "Gv", "B", "Pr"):
        w.l(cv("tli_x_" + f, "var:tli_x_w" + f))
    w.c()  # if baseline
    # ---- display values ----
    w.l(sv("tli_x_st", "var:tli_x_T"))
    w.l(cv("tli_x_st", "var:tli_x_Gv"))
    w.l(sv("tli_x_si", "var:tli_x_B"))
    w.l(cv("tli_x_si", "var:tli_x_Pr"))
    w.l(sv("tli_x_sn", "var:tli_x_st"))
    w.l(cv("tli_x_sn", "var:tli_x_si"))
    w.l(sv("tli_x_wt", "var:tli_x_wT"))
    w.l(cv("tli_x_wt", "var:tli_x_wGv"))
    w.l(sv("tli_x_wi", "var:tli_x_wB"))
    w.l(cv("tli_x_wi", "var:tli_x_wPr"))
    w.l(sv("tli_x_wn", "var:tli_x_wt"))
    w.l(cv("tli_x_wn", "var:tli_x_wi"))
    for f, src in (("at", "tli_x_st"), ("an", "tli_x_sn")):
        w.l(sv("tli_x_" + f, "var:" + src))
        w.l("change_variable = { name = tli_x_%s divide = var:tli_x_wk }" % f)   # wk >= 1 here (incremented at the top)
    w.l(sv("tli_x_ab", "var:tli_x_B"))   # S3 3.14.4 Buyers per week
    w.l("change_variable = { name = tli_x_ab divide = var:tli_x_wk }")
    # S3 3.7.0 checkpoints: freeze volume change vs baseline, treasury / week and net / week at weeks 4, 9, 13
    for X in CKPTS:
        w.iff("var:tli_x_wk = %d" % X)
        w.l(sv("tli_x_c%dd" % X, "var:tli_x_imp"))
        w.l("change_variable = { name = tli_x_c%dd subtract = var:tli_x_i0 }" % X)
        w.l(sv("tli_x_c%dt" % X, "var:tli_x_at"))
        w.l(sv("tli_x_c%dn" % X, "var:tli_x_an"))
        w.l(sv("tli_x_c%db" % X, "var:tli_x_ab"))   # S3 3.14.4
        w.l(sv("tli_x_c%dp" % X, "var:tli_x_Pr"))
        w.l("change_variable = { name = tli_x_c%dp divide = var:tli_x_wk }" % X)
        w.c()
    for f, src in (("pb", "tli_x_p0"), ("pn", "tli_pd")):
        w.l(sv("tli_x_" + f, "var:" + src))
        w.l(cv("tli_x_" + f, 1))
        w.l("change_variable = { name = tli_x_%s multiply = var:tli_base }" % f)
    # ---- tag ----
    w.o("if")
    w.l("limit = { var:tli_x_nb = 1 }")
    w.l(sv("tli_x_tag", 5))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_x_wk < 4 }")
    w.l(sv("tli_x_tag", 0))
    w.c()
    w.o("else")
    w.l(sv("tli_t2", "var:tli_x_ca"))
    w.l("change_variable = { name = tli_t2 multiply = 2 }")
    w.o("if")
    w.l("limit = { var:tli_t2 > var:tli_x_wk }")
    w.l(sv("tli_x_tag", 4))
    w.c()
    w.o("else")
    # mean of the last min(3, wk) dImp (wk >= 4 here, so always the last 3)
    w.l(sv("tli_md", "var:tli_x_dq1"))
    w.l(cv("tli_md", "var:tli_x_dq2"))
    w.l(cv("tli_md", "var:tli_x_dq3"))
    w.l("change_variable = { name = tli_md divide = 3 }")
    w.iff("var:tli_md < 0")
    w.l("change_variable = { name = tli_md multiply = -1 }")
    w.c()
    # I 0.7.0 (H13): NO EFFECT is judged on the NET per week since the change (an = sn / wk), not on the direct transfer
    w.l(sv("tli_mt", "var:tli_x_an"))
    w.iff("var:tli_mt < 0")
    w.l("change_variable = { name = tli_mt multiply = -1 }")
    w.c()
    w.l(sv("tli_net", "var:tli_x_T"))
    for f in ("Gv", "B", "Pr"):
        w.l(cv("tli_net", "var:tli_x_" + f))
    w.o("if")
    w.l("limit = { var:tli_mt < 1 }")   # zero net = no effect, whatever the volume did (the old "recent volume mean < tq and |net| < 1" case is inside this)
    w.l(sv("tli_x_tag", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_net > 0 }")
    w.l(sv("tli_x_tag", 2))
    w.c()
    w.o("else")
    w.l(sv("tli_x_tag", 3))
    w.c()
    w.c()
    w.c()
    w.c()  # tli_calc
    return w.text()

def eff_slot_io():
    w = Out()
    for name, frm, to in (("tli_slot_load", "tli_s{k}_{f}", "tli_x_{f}"), ("tli_slot_store", "tli_x_{f}", "tli_s{k}_{f}")):
        w.l("# %s: var:tli_k = slot 1..%d" % (name, NS))
        w.o(name)
        for k in range(1, NS + 1):
            w.o("if" if k == 1 else "else_if")
            w.l("limit = { var:tli_k = %d }" % k)
            for f in SLOTF:
                w.l(sv(to.format(k=k, f=f), "var:" + frm.format(k=k, f=f)))
            w.c()
        w.c()
    return w.text()

def grp_slots(gi):
    if not SPLIT:
        return list(range(1, NS + 1))
    return list(range(1, NA_AUTO + 1)) if gi == 0 else list(range(NA_AUTO + 1, NS + 1))

def is_auto(P):
    return "has_variable = %sog var:%sog = 1" % (P, P)

def grp_rows(gi):
    return list(range(0, NH_AUTO)) if gi == 0 else list(range(NH_AUTO, NH))

def write_row(w, r):
    """S3 3.16.0: write history row r from the loaded slot tli_x_* and var:tli_end (was row 0 only), with the HIST log line."""
    H = "tli_h%d_" % r
    for f in ("g", "o", "n", "wk", "tag", "i0", "imp", "pb", "pn", "d") + PREDF:
        w.l(sv(H + f, "var:tli_x_" + f))
    w.l(sv(H + "tre", "var:tli_x_T"))
    w.l(cv(H + "tre", "var:tli_x_Gv"))
    w.l(sv(H + "ind", "var:tli_x_B"))
    w.l(cv(H + "ind", "var:tli_x_Pr"))
    w.l(sv(H + "buy", "var:tli_x_B"))   # S3 3.14.4: industry split (ind stays B + Pr)
    w.l(sv(H + "pro", "var:tli_x_Pr"))
    w.l(sv(H + "net", "var:%stre" % H))
    w.l(cv(H + "net", "var:%sind" % H))
    w.l(sv(H + "an", "var:tli_x_an"))
    w.l(sv(H + "at", "var:tli_x_at"))
    for f in EXTF:
        w.l(sv(H + f, "var:tli_x_" + f))
    w.l(sv(H + "end", "var:tli_end"))
    w.l('debug_log = "tli HIST %s d=%s g=%s o=%s n=%s wk=%s tre=%s ind=%s buy=%s pro=%s net=%s tag=%s end=%s i0=%s v=%s pk=%s pt=%s pw=%s py=%s at=%s an=%s ab=%s %s sw=%s oc=%s cf=%s au=%s og=%s cl=%s cn=%s' % (
        D, V(H + "d", "|0"), V(H + "g", "|0"), V(H + "o", "|0"), V(H + "n", "|0"), V(H + "wk", "|0"),
        V(H + "tre", "|2"), V(H + "ind", "|2"), V(H + "buy", "|2"), V(H + "pro", "|2"), V(H + "net", "|2"), V(H + "tag", "|0"), V(H + "end", "|0"),
        V(H + "i0", "|1"), V(H + "imp", "|1"), V(H + "pk", "|0"), V(H + "pt", "|2"), V(H + "pw", "|2"), V(H + "py", "|1"),
        V(H + "at", "|2"), V(H + "an", "|2"), V(H + "ab", "|2"),
        " ".join("%s=%s" % (f, V(H + f, "|1" if f.endswith("d") else "|2")) for f in CKF + CKFB),
        V(H + "sw", "|0"), V(H + "oc", "|0"), V(H + "cf", "|0"), V(H + "au", "|0"), V(H + "og", "|0"), V(H + "cl", "|0"), V(H + "cn", "|2"))
        + ' sh=%s c0=%s cmn=%s cmx=%s row=%d"' % (V("tli_x_sh", "|0"), V("tli_x_c0", "|0"), V("tli_x_cmn", "|0"), V("tli_x_cmx", "|0"), r))   # S3 3.14.20; row S3 3.16.0

def eff_hist_push():
    """tli_hist_push: in tli_x_* (a loaded slot) and var:tli_end; shift history down one row, write row 0, free the slot (var:tli_k)."""
    w = Out()
    w.o("tli_hist_push")
    # S3 3.14.20: a shocked slot that would end normally (0 full, 1 changed again, 2 cut short) ends "cannot judge: market shock" (end 7, tag 6)
    w.iff("var:tli_end <= 2 has_variable = tli_x_sh var:tli_x_sh >= 1")
    w.l(sv("tli_end", 7))
    w.l(sv("tli_x_tag", 6))
    w.c()
    # S3 3.16.0: cause of a slot that cannot be judged (law, owner, no data, Trade Lab off, shock) or has no history; the steps are kept
    w.iff("OR = { var:tli_end >= 3 var:tli_x_tag = 6 }")
    w.l(sv("tli_x_cz", 1))
    w.c()
    w.iff("var:tli_x_tag = 5")
    w.l(sv("tli_x_cz", 2))
    w.c()
    w.l(sv("tli_grp", 1))
    w.iff("var:tli_x_og = 1")
    w.l(sv("tli_grp", 0))
    w.c()
    w.l("tli_fx05 = yes")   # S3 3.16.0: shift the rows of this group down one (the oldest of the group leaves)
    for gi in (0, 1):
        w.iff("var:tli_grp = %d" % gi)
        write_row(w, grp_rows(gi)[0])
        w.c()
    # S3 3.8.0: a full import check that ended "no effect" (tag 1) or "costs money" (tag 3) blocks automatic steps in the same direction on that good
    # for 52 weeks: tli_<g>_nl = tl_wk x 10 + direction (1 toward subsidies, 2 toward tariffs); read by Trade Lab's tl_fx34
    w.l(sv("tli_cnl", 0))
    w.o("if")
    w.l("limit = { var:tli_end = 0 var:tli_x_d = 0 OR = { var:tli_x_tag = 1 var:tli_x_tag = 3 } has_variable = tl_wk }")
    w.l(sv("tli_cnl", 2))
    w.iff("var:tli_x_n > var:tli_x_o")
    w.l(sv("tli_cnl", 1))
    w.c()
    w.c()
    sc_acc(w, "tli_x_", "tli_end")   # S3 3.10.0 scorecard, finished part
    w.l("tli_fx07 = yes")   # S3 3.16.0 track record by situation + the WHY line
    # free the slot and the good's pointer
    w.l(sv("tli_cg", "var:tli_x_g"))
    w.l(sv("tli_cd", "var:tli_x_d"))
    w.l("tli_clear_ptr = yes")
    w.l(sv("tli_x_g", 0))
    w.l("tli_slot_store = yes")
    w.c()
    w.o("tli_clear_ptr")
    for g in GOODS:
        w.iff("var:tli_cg = %d" % GI[g])
        w.o("if")
        w.l("limit = { var:tli_cd = 1 }")
        w.l(sv("tli_%s_eslot" % g, 0))
        w.c()
        w.o("else")
        w.l(sv("tli_%s_slot" % g, 0))
        w.iff("var:tli_cnl > 0")
        w.l("set_variable = { name = tli_%s_nl value = { value = var:tl_wk multiply = 10 add = var:tli_cnl } }" % g)
        w.l('debug_log = "tli NOFXLOCK %s %s nl=%s"' % (D, g, V("tli_%s_nl" % g, "|0")))
        w.c()
        w.c()
        w.c()
    w.c()
    return w.text()

def sc_acc(w, P, endv):
    """S3 3.10.0: add one finished evaluation (fields P + og / an / tag / pk / pw / cl / cn, end code var endv) to the lifetime scorecard.
    Counted in tli_scf<o>_c; averaged only when it can be judged (tag 5 no history and tag 6 cannot judge are left out): _e count, _m sum of
    measured Net per week (an); full 26-week checks that ended GOOD (_g) or COSTS MONEY (_b). Origin 4 with a card: tli_scf_dv += an - cn (_dn).
    Prediction accuracy (pk 1 / 2): tli_scf_pn count, _pm measured, _pp predicted, _pr same sign (both >= 0 or both < 0)."""
    w.iff("NOT = { has_variable = %sog }" % P)
    w.l(sv(P + "og", 0))
    w.c()
    for o in SCG:
        w.o("if")
        w.l("limit = { var:%sog = %d }" % (P, o))
        w.l(cv("tli_scf%d_c" % o, 1))
        w.o("if")
        w.l("limit = { NOT = { var:%stag = 5 } NOT = { var:%stag = 6 } }" % (P, P))
        w.l(cv("tli_scf%d_e" % o, 1))
        w.l(cv("tli_scf%d_m" % o, "var:%san" % P))
        w.iff("var:%s = 0 var:%stag = 2" % (endv, P))
        w.l(cv("tli_scf%d_g" % o, 1))
        w.c()
        w.iff("var:%s = 0 var:%stag = 3" % (endv, P))
        w.l(cv("tli_scf%d_b" % o, 1))
        w.c()
        if o == 4:
            w.iff("var:%scl >= 0" % P)
            w.l(cv("tli_scf_dv", "var:%san" % P))
            w.l("change_variable = { name = tli_scf_dv subtract = var:%scn }" % P)
            w.l(cv("tli_scf_dn", 1))
            w.c()
        w.c()
        w.c()
    w.o("if")
    w.l("limit = { NOT = { var:%stag = 5 } NOT = { var:%stag = 6 } var:%spk >= 1 var:%spk <= 2 }" % (P, P, P, P))
    w.l(cv("tli_scf_pn", 1))
    w.l(cv("tli_scf_pm", "var:%san" % P))
    w.l(cv("tli_scf_pp", "var:%spw" % P))
    w.iff("OR = { AND = { var:%san >= 0 var:%spw >= 0 } AND = { var:%san < 0 var:%spw < 0 } }" % (P, P, P, P))
    w.l(cv("tli_scf_pr", 1))
    w.c()
    w.c()

SCF = ["%d_%s" % (o, f) for o in SCG for f in ("c", "e", "m", "g", "b")] + ["_dv", "_dn", "_pn", "_pm", "_pp", "_pr"]

def shock_init(w, P):
    """S3 3.14.20: start the market-shock watch of a slot at the market's trade capacity now (tl_cap, last scan; 0 = unknown, set later)."""
    for f in ("c0", "cmn", "cmx", "cpv", "sh"):
        w.l(sv(P + f, 0))
    w.iff("has_variable = tl_cap")
    for f in ("c0", "cmn", "cmx", "cpv"):
        w.l(sv(P + f, "var:tl_cap"))
    w.c()

def shock_week(w, k):
    """S3 3.14.20: one week of the market-shock watch of open slot k. A level counts only when held 2 weeks running: drop side max(now, last week),
    rise side min(now, last week). A single cap = 0 reading (known glitch) is ignored that way; 2 weeks of 0 count as a drop (we cannot tell)."""
    P = "tli_s%d_" % k
    w.o("if")
    w.l("limit = { has_variable = %sg var:%sg > 0 has_variable = tl_cap }" % (P, P))
    w.iff("NOT = { has_variable = %sc0 }" % P)   # open before this build: watched from now on (partial window)
    shock_init(w, P)
    w.c()
    w.o("if")
    w.l("limit = { var:%sc0 <= 0 }" % P)          # no capacity known at the change: start at the first reading
    for f in ("c0", "cmn", "cmx", "cpv"):
        w.l(sv(P + f, "var:tl_cap"))
    w.c()
    w.o("else")
    w.l(sv("tli_shi", "var:tl_cap"))
    w.l(sv("tli_slo", "var:tl_cap"))
    w.iff("var:%scpv > var:tli_shi" % P)
    w.l(sv("tli_shi", "var:%scpv" % P))
    w.c()
    w.iff("var:%scpv < var:tli_slo" % P)
    w.l(sv("tli_slo", "var:%scpv" % P))
    w.c()
    w.iff("var:tli_shi < var:%scmn" % P)
    w.l(sv(P + "cmn", "var:tli_shi"))
    w.c()
    w.iff("var:tli_slo > var:%scmx" % P)
    w.l(sv(P + "cmx", "var:tli_slo"))
    w.c()
    w.l(sv(P + "cpv", "var:tl_cap"))
    w.o("if")
    w.l("limit = { var:%ssh = 0 }" % P)   # decided once; logged on the week it trips
    w.l("set_variable = { name = tli_sth value = { value = var:%sc0 multiply = %s } }" % (P, SHOCK_DROP))
    w.l("set_variable = { name = tli_sgp value = { value = var:%sc0 subtract = var:%scmn } }" % (P, P))
    w.iff("var:%scmn <= var:tli_sth var:tli_sgp >= %d" % (P, SHOCK_MIN))
    w.l(sv(P + "sh", 1))
    w.c()
    w.l("set_variable = { name = tli_sth value = { value = var:%sc0 multiply = %s } }" % (P, SHOCK_RISE))
    w.l("set_variable = { name = tli_sgp value = { value = var:%scmx subtract = var:%sc0 } }" % (P, P))
    w.iff("var:%ssh = 0 var:%scmx >= var:tli_sth var:tli_sgp >= %d" % (P, P, SHOCK_MIN))
    w.l(sv(P + "sh", 2))
    w.c()
    w.iff("var:%ssh >= 1" % P)   # inside the sh = 0 branch: only the tripping week
    w.l('debug_log = "tli SHOCK %s slot=%d g=%s d=%s sh=%s c0=%s cmn=%s cmx=%s cap=%s"' % (D, k, V(P + "g", "|0"), V(P + "d", "|0"), V(P + "sh", "|0"),
        V(P + "c0", "|0"), V(P + "cmn", "|0"), V(P + "cmx", "|0"), V("tl_cap", "|0")))
    w.c()
    w.c()
    w.c()  # else
    w.c()

def eff_open():
    """tli_open: in var:tli_gi (good index of the new decision), tli_dd direction, tli_o/tli_n levels, baseline scratch tli_b_*; picks a slot into var:tli_k.
    S3 3.16.0: automatic changes (origin 1) use slots 1..NA_AUTO, your own the rest; when the group is full its own oldest is cut short (end 2)."""
    w = Out()
    w.o("tli_open")
    w.l(sv("tli_k", 0))
    w.l(sv("tli_grp", 1))
    w.iff("var:tli_b_og = 1")
    w.l(sv("tli_grp", 0))
    w.c()
    for gi in (0, 1):
        w.iff("var:tli_grp = %d" % gi)
        for k in grp_slots(gi):
            w.o("if")
            w.o("limit")
            w.l("var:tli_k = 0")
            w.o("OR")
            w.l("NOT = { has_variable = tli_s%d_g }" % k)
            w.l("var:tli_s%d_g = 0" % k)
            w.c()
            w.c()
            w.l(sv("tli_k", k))
            w.c()
        w.o("if")
        w.l("limit = { var:tli_k = 0 }")
        # all busy: cut short the slot of this group tracked longest (ties: lowest slot number)
        w.l(sv("tli_best", -1))
        for k in grp_slots(gi):
            w.iff(("var:tli_s%d_wk > var:tli_best" % k) + ("" if SPLIT else " NOT = { %s }" % is_auto("tli_s%d_" % k)))
            w.l(sv("tli_best", "var:tli_s%d_wk" % k))
            w.l(sv("tli_k", k))
            w.c()
        if not SPLIT:   # every open slot automatic (cannot happen while automatic keeps at most 8 open): the oldest
            w.iff("var:tli_k = 0")
            for k in grp_slots(gi):
                w.iff("var:tli_s%d_wk > var:tli_best" % k)
                w.l(sv("tli_best", "var:tli_s%d_wk" % k))
                w.l(sv("tli_k", k))
                w.c()
            w.c()
        w.l(sv("tli_kn", "var:tli_k"))
        w.l("tli_slot_load = yes")
        w.l(sv("tli_end", 2))
        w.l("tli_hist_push = yes")
        w.l(sv("tli_k", "var:tli_kn"))
        w.c()
        w.c()
    for f in SLOTF:
        w.l(sv("tli_x_" + f, 0))
    w.l(sv("tli_x_g", "var:tli_gi"))
    w.l(sv("tli_x_o", "var:tli_o"))
    w.l(sv("tli_x_n", "var:tli_n"))
    w.l(sv("tli_x_law", "var:tli_lawchg"))
    w.l(sv("tli_x_nb", "var:tli_b_nb"))
    w.l(sv("tli_x_d", "var:tli_dd"))
    w.l(sv("tli_x_au", "var:tli_b_au"))
    for f in ("og", "cl", "cn", "wl"):   # S3 3.10.0; wl S3 3.14.2
        w.l(sv("tli_x_" + f, "var:tli_b_" + f))   # S3 3.9.0 automatic change marker (Trade Lab tl_<g>_aud, set by its level check this week)
    w.l(sv("tli_x_oc", "var:tli_decn"))   # S3 3.7.0 (cf stays 0: a new slot has every checkpoint)
    for f in ("i0", "l0", "p0") + PREDF:
        w.l(sv("tli_x_" + f, "var:tli_b_" + f))
    shock_init(w, "tli_x_")   # S3 3.14.20
    w.l("tli_slot_store = yes")
    w.c()
    return w.text()

def read_level(w, g, X):
    """var:<X lv> = this good's import or export level 0..6 at the capital (Trade Lab level_block), -1 if unreadable."""
    w.l(sv(X["lv"], -1))
    w.o("capital")
    w.o("sg:%s" % g)
    for i, lv in enumerate(LEVELS):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { %s = %s }" % (X["trig"], lv))
        w.l("ROOT = { %s }" % sv(X["lv"], i))
        w.c()
    w.c()
    w.c()

def pred_copy(w, g, X):
    """S3 3.6.0: copy Trade Lab's card for this good into scratch (tli_pa pack, tli_pT / tli_pW / tli_pY numbers) and run tli_pred.
    Trade Lab rewrites its cards in the weekly scan, which runs from the HUD after both weekly pulses, so at detection the card on
    the player is the one shown before the change. Imports only: Trade Lab gives no export advice (exports always pk 0)."""
    w.l(sv("tli_pa", -1))
    for f in ("pT", "pW", "pY"):
        w.l(sv("tli_" + f, 0))
    w.l(sv("tli_pL", WL_NA))   # S3 3.14.2
    if X["d"] == 0:
        P = "tl_%s_" % g
        w.iff("has_variable = tl_v2_on has_variable = %sapi" % P)
        w.l(sv("tli_pa", "var:%sapi" % P))
        w.c()
        for f, n in (("pT", "ani"), ("pW", "vwi"), ("pY", "vyi")):
            w.iff("has_variable = %s%s" % (P, n))
            w.l(sv("tli_" + f, "var:%s%s" % (P, n)))
            w.c()
        w.iff("has_variable = %svwl" % P)   # S3 3.14.2: Net at the low end, only while the card has it
        w.l(sv("tli_pL", "var:%svwl" % P))
        w.c()
    w.l("tli_pred = yes")
    if X["d"] == 0:
        # S3 3.15.0: Apply A of a trade-off card: the prediction frozen is option A's (level tl_<g>_vta, treasury vTa, Net vWa; no volume forecast)
        P = "tl_%s_" % g
        w.iff("has_variable = %sadi var:%sadi = 6 has_variable = %svta has_variable = %svTa has_variable = %svWa var:%svta = var:tli_n" % (P, P, P, P, P, P))
        w.l(sv("tli_pl", "var:%svta" % P))
        w.l(sv("tli_b_pk", 2))
        w.l(sv("tli_b_pt", "var:%svTa" % P))
        w.l(sv("tli_b_pw", "var:%svWa" % P))
        w.l(sv("tli_b_py", 0))
        w.l(sv("tli_b_wl", WL_NA))
        w.c()

# Trade Lab card code (digits 1e9.. of tl_<g>_api, generate.py V2_CODE_LVL) -> target level; even = Go, odd = Test
CODE_LVL = {2: 0, 3: 0, 4: 1, 5: 1, 6: 2, 7: 2, 12: 3, 13: 3, 18: 4, 19: 4, 20: 5, 21: 5, 22: 6, 23: 6}

def eff_pred():
    """tli_pred: in tli_pa (card pack, -1 none), tli_pT tli_pW tli_pY, tli_n (new level). out tli_b_pk tli_b_pt tli_b_pw tli_b_py, tli_pc (card code, log)."""
    w = Out()
    w.o("tli_pred")
    for f in PREDF:
        w.l(sv("tli_b_" + f, 0))
    w.l(sv("tli_pc", 0))
    w.l(sv("tli_b_wl", WL_NA))   # S3 3.14.2
    w.l(sv("tli_pl", -1))
    w.o("if")
    w.l("limit = { var:tli_pa > 0 }")
    # pack / 1e9 <= ~125 (stale digit 1e11 included), so floor and modulo stay far below 2^31 (Trade Lab S2 2.6 note)
    w.l("set_variable = { name = tli_pc value = { value = var:tli_pa divide = 1000000000 floor = yes modulo = 100 } }")
    for i, (c, lv) in enumerate(sorted(CODE_LVL.items())):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { var:tli_pc = %d }" % c)
        w.l(sv("tli_pl", lv))
        w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tli_pl >= 0 }")
    w.o("if")
    w.l("limit = { var:tli_pl = var:tli_n }")
    w.l("set_variable = { name = tli_b_pk value = { value = var:tli_pc modulo = 2 add = 1 } }")
    w.l(sv("tli_b_pt", "var:tli_pT"))
    w.l(sv("tli_b_pw", "var:tli_pW"))
    w.l(sv("tli_b_py", "var:tli_pY"))
    w.l(sv("tli_b_wl", "var:tli_pL"))   # S3 3.14.2: frozen with the card, like pw
    w.c()
    w.o("else")
    w.l(sv("tli_b_pk", 3))
    w.c()
    w.c()
    w.c()
    return w.text()

def ring_reset(w):
    """(review H08, S3 3.13.2): at a law change forget the baseline rings of every good (counts only; the ring values are overwritten as new weeks come in)."""
    w.iff("OR = { var:tli_lawchg >= 1 has_variable = tl_off_back }")   # S3 3.14.9: also after Trade Lab was off
    for g in GOODS:
        for X in DIRS:
            w.iff("has_variable = tli_%s_%s" % (g, X["rn"]))
            w.l(sv("tli_%s_%s" % (g, X["rn"]), 0))
            w.c()
    w.c()

def dir_block(w, g, X):
    """decision detection and weekly update of one direction of one good (before this week enters the rings)."""
    P = "tli_%s_" % g
    SL, RN = P + X["slot"], P + X["rn"]
    if X["d"] == 0:
        w.l(sv("tli_dcg", 0))
    # ---- decision: the level differs from last week's (market owner only; level readable both weeks)
    w.o("if")
    w.o("limit")
    w.l("has_variable = %s%s" % (P, X["il"]))
    w.l("var:%s >= 0" % X["lv"])
    w.l("var:%s%s >= 0" % (P, X["il"]))
    w.l("var:%s%s != var:%s" % (P, X["il"], X["lv"]))
    w.l("NOT = { has_variable = tli_not_owner }")
    w.c()
    # S3 3.16.3: a level that moved in the week the trade law itself changed (lawchg 1) was reset by the law (Japan, Sakoku -> protectionism
    # Sep 5 1839: 35 levels at once filled every slot with "no history" rows); no evaluation is opened, the week is logged as LAWSKIP.
    # A hand change in that same week cannot be told apart and is skipped too.
    w.o("if")
    w.l("limit = { var:tli_lawchg = 1 }")
    if X["d"] == 0:
        w.l(sv("tli_dcg", 1))
    w.l('debug_log = "tli LAWSKIP %s %s %s %s -> %s"' % (D, g, X["tok"], V("%s%s" % (P, X["il"]), "|0"), V(X["lv"], "|0")))
    w.c()
    w.o("else")
    # a running slot on this good and direction closes first (end 1: changed again)
    w.o("if")
    w.l("limit = { var:%s > 0 }" % SL)
    w.l(sv("tli_k", "var:%s" % SL))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_end", 1))
    w.l("tli_hist_push = yes")
    w.c()
    # baseline = mean of the ring (the scans before this one), before this week is pushed
    w.l(sv("tli_b_nb", 0))
    for f in ("i0", "l0", "p0"):
        w.l(sv("tli_b_" + f, 0))
    w.o("if")
    w.l("limit = { var:%s = 0 }" % RN)
    w.l(sv("tli_b_nb", 1))
    w.c()
    w.o("else")
    for f, r in (("i0", X["q"]), ("l0", X["t"]), ("p0", "p")):
        for i in range(BASE_WEEKS):
            if i == 0:
                w.l("change_variable = { name = tli_b_%s add = { value = var:%s%s0 divide = var:%s } }" % (f, P, r, RN))
            else:
                w.iff("var:%s >= %d" % (RN, i + 1))
                w.l("change_variable = { name = tli_b_%s add = { value = var:%s%s%d divide = var:%s } }" % (f, P, r, i, RN))
                w.c()
    w.c()
    w.l(sv("tli_gi", GI[g]))
    w.l(sv("tli_dd", X["d"]))
    w.l(sv("tli_o", "var:%s%s" % (P, X["il"])))
    w.l(sv("tli_n", "var:%s" % X["lv"]))
    pred_copy(w, g, X)
    eff_rate(w, "tli_o", "tli_fro", X["bt"], X["bs"])   # S3 3.16.0: the old level's signed rate (earnings before the change)
    w.l(sv("tli_b_au", 0))
    if X["d"] == 0:
        w.iff("has_variable = tl_%s_aud" % g)
        w.l(sv("tli_b_au", "var:tl_%s_aud" % g))   # S3 3.14.19: 1 automatic, 2 automatic experiment (full-hub cut exempt from the stopgap)
        w.c()
        w.l(sv("tli_dcg", 1))   # S3 3.10.0: something happened on this good's imports this week (missed-advice streak ends)
    # S3 3.10.0 origin: auto > Apply button (Trade Lab's level check saw the level Apply set: tl_<g>_ad<i|e>) > card match (pk)
    w.l(sv("tli_b_og", 5))
    w.iff("var:tli_b_pk = 3")
    w.l(sv("tli_b_og", 4))
    w.c()
    w.iff("var:tli_b_pk >= 1 var:tli_b_pk <= 2")
    w.l(sv("tli_b_og", 3))
    w.c()
    w.iff("has_variable = tl_%s_ad%s" % (g, "i" if X["d"] == 0 else "e"))
    w.l(sv("tli_b_og", 2))
    w.iff("var:tl_%s_ad%s >= 6" % (g, "i" if X["d"] == 0 else "e"))   # S3 3.15.0: Apply A / Apply B on a trade-off card
    w.l(sv("tli_b_og", "var:tl_%s_ad%s" % (g, "i" if X["d"] == 0 else "e")))
    w.c()
    w.c()
    w.iff("var:tli_b_au >= 1")
    w.l(sv("tli_b_og", 1))
    w.c()
    w.l(sv("tli_b_cl", -1))
    w.l(sv("tli_b_cn", 0))
    w.iff("var:tli_b_pk >= 1")
    w.l(sv("tli_b_cl", "var:tli_pl"))
    w.l(sv("tli_b_cn", "var:tli_pW"))
    w.c()
    w.l("tli_open = yes")
    w.l(sv(SL, "var:tli_k"))
    freeze_in(w, g, X)   # S3 3.16.0: freeze the situation at the change (tli_fx03, on the new slot)
    w.l("tli_fx03 = yes")
    # I 0.7.0 (H13 f, g): mark cannot-attribute with ca = 999 (rule 2 x ca > wk gives tag 4); no new variable (tli_t2 is the tag scratch)
    w.l(sv("tli_t2", 0))
    OX = DIRS[1 - X["d"]]
    w.o("if")
    w.l("limit = { var:%s%s > 0 }" % (P, OX["slot"]))   # other direction of this good is open (or opened this week)
    w.l(sv("tli_t2", 1))
    w.l(sv("tli_k", "var:%s%s" % (P, OX["slot"])))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_x_ca", 999))
    w.l("tli_slot_store = yes")
    w.l(sv("tli_k", "var:%s" % SL))
    w.c()
    # steady trend in the full pre-change ring (newest %s0 ... oldest %s3; the volumes of the weeks before this one): 3 steps all up or all down
    # and |newest - oldest| >= tq; a flat or noisy ring keeps the normal baseline
    w.o("if")
    w.l("limit = { var:%s = %d }" % (RN, BASE_WEEKS))
    for sgn, (hi, lo) in (("up", (0, BASE_WEEKS - 1)), ("down", (BASE_WEEKS - 1, 0))):
        w.l(sv("tli_md", "var:%s%s%d" % (P, X["q"], hi)))
        w.l("change_variable = { name = tli_md subtract = var:%s%s%d }" % (P, X["q"], lo))
        w.o("if")
        w.o("limit")
        w.l("var:tli_md >= var:tli_tq")
        for i in range(BASE_WEEKS - 1):
            a_, b_ = (i, i + 1) if sgn == "up" else (i + 1, i)
            w.l("var:%s%s%d > var:%s%s%d" % (P, X["q"], a_, P, X["q"], b_))
        w.c()
        w.l(sv("tli_t2", 1))
        w.c()
    w.c()
    w.iff("var:tli_t2 = 1")
    w.l("tli_slot_load = yes")
    w.l(sv("tli_x_ca", 999))
    w.l("tli_slot_store = yes")
    w.c()
    w.l("tli_fx01 = yes")   # S3 3.7.0: every other open slot counts this change (reserved name, hot-reloads)
    w.l(cv("tli_decn", 1))
    for _have in (1, 0):   # S3 3.14.2: wl = the slot's frozen low-end Net, or na (WL_NA)
        w.o("if" if _have else "else")
        if _have:
            w.l("limit = { var:tli_x_wl < %d }" % WL_NA)
        w.l('debug_log = "tli DEC %s %s %s %s -> %s slot=%s rn=%s i0=%s l0=%s p0=%s law=%s pk=%s pc=%s pt=%s pw=%s py=%s oc=%s au=%s og=%s cl=%s cn=%s wl=%s"' % (
            D, g, X["tok"], V("tli_o", "|0"), V("tli_n", "|0"), V("tli_k", "|0"), V(RN, "|0"),
            V("tli_b_i0", "|3"), V("tli_b_l0", "|3"), V("tli_b_p0", "|5"), V("tli_lawchg", "|0"),
            V("tli_b_pk", "|0"), V("tli_pc", "|0"), V("tli_b_pt", "|2"), V("tli_b_pw", "|2"), V("tli_b_py", "|1"), V("tli_x_oc", "|0"), V("tli_b_au", "|0"), V("tli_b_og", "|0"), V("tli_b_cl", "|0"), V("tli_b_cn", "|2"),
            V("tli_x_wl", "|2") if _have else "na"))   # x_oc = the new slot's starting count (tli_decn was already advanced)
        w.c()
    w.c()
    w.c()   # S3 3.16.3: end of the not-a-law-reset branch
    # ---- weekly update of this good's open slot in this direction (I 0.6.2: only with a readable level; line 0 would read as a lost tariff)
    w.o("if")
    w.l("limit = { var:%s > 0 var:%s >= 0 }" % (SL, X["lv"]))
    w.l(sv("tli_k", "var:%s" % SL))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_vol", "var:" + X["vol"]))
    w.l(sv("tli_ln", "var:" + X["line"]))
    w.l(sv("tli_rt", "var:" + X["rate"]))
    w.l("tli_calc = yes")
    hub_in(w, g, X)   # S3 3.16.0 step check at weeks 4, 9, 13 and 26 (tli_fx02, on the loaded slot; stored below)
    w.iff("OR = { %s }" % " ".join("var:tli_x_wk = %d" % X_ for X_ in CKPTS + (WEEKS,)))
    w.l("tli_fx02 = yes")
    w.c()
    w.l('debug_log = "tli W %s %s d=%s slot=%s k=%s v=%s bo=%s so=%s cons=%s prod=%s G=%s r=%s li=%s pd=%s att=%s dP=%s T=%s Gv=%s B=%s Pr=%s sT=%s sGv=%s sB=%s sPr=%s ca=%s lim=%s tag=%s sw=%s oc=%s"' % (
        D, g, X["d"], V("tli_k", "|0"), V("tli_x_wk", "|0"), V("tli_vol", "|2"), V("tli_bo", "|2"), V("tli_so", "|2"),
        V("tli_cons", "|2"), V("tli_prod", "|2"), V("tli_G", "|2"), V("tli_rt", "|4"), V("tli_ln", "|2"), V("tli_pd", "|5"),
        V("tli_att", "|0"), V("tli_dP", "|5"), V("tli_x_wT", "|2"), V("tli_x_wGv", "|2"), V("tli_x_wB", "|2"), V("tli_x_wPr", "|2"),
        V("tli_x_T", "|2"), V("tli_x_Gv", "|2"), V("tli_x_B", "|2"), V("tli_x_Pr", "|2"),
        V("tli_x_ca", "|0"), V("tli_x_lim", "|0"), V("tli_x_tag", "|0"), V("tli_x_sw", "|0"), V("tli_x_oc", "|0")))
    # S3 3.7.0 checkpoint log (weeks 4, 9, 13 frozen in the slot; week 26 = the HIST end values)
    w.o("if")
    w.l("limit = { OR = { %s } }" % " ".join("var:tli_x_wk = %d" % X for X in CKPTS + (WEEKS,)))
    w.l(sv("tli_cdv", "var:tli_x_imp"))
    w.l("change_variable = { name = tli_cdv subtract = var:tli_x_i0 }")
    w.l(sv("tli_cap", "var:tli_x_Pr"))   # S3 3.14.4 Producers per week
    w.l("change_variable = { name = tli_cap divide = var:tli_x_wk }")
    w.l('debug_log = "tli CKPT %s %s d=%s slot=%s k=%s dv=%s at=%s an=%s b=%s p=%s sw=%s oc=%s cf=%s og=%s cl=%s cn=%s"' % (
        D, g, X["d"], V("tli_k", "|0"), V("tli_x_wk", "|0"), V("tli_cdv", "|1"), V("tli_x_at", "|2"), V("tli_x_an", "|2"), V("tli_x_ab", "|2"), V("tli_cap", "|2"),
        V("tli_x_sw", "|0"), V("tli_x_oc", "|0"), V("tli_x_cf", "|0"), V("tli_x_og", "|0"), V("tli_x_cl", "|0"), V("tli_x_cn", "|2")))
    w.c()
    w.o("if")
    w.l("limit = { var:tli_x_wk >= %d }" % WEEKS)
    w.l(sv("tli_end", 0))
    w.l("tli_hist_push = yes")
    w.c()
    w.o("else")
    w.l("tli_slot_store = yes")
    w.c()
    w.c()

def missed_block(w, g):
    """S3 3.10.0 advice left unused. Trade Lab's import card on the player is the one from last week's scan. A Go card ("Saves money now":
    cell code 2..23 even, not stale, so not muted and not applied) whose target (rec digit) stayed the same and on which nothing happened (no
    import decision this week, tli_dcg) adds one week to the streak tli_<g>_ms (target tli_<g>_mt). From the 2nd week on the card's predicted
    Net per week (tl_<g>_vwi) is added for every week shown (the 2nd week adds both): to tli_ms_h when automatic changes are live (mode 2: a
    safety rule held it back) or tli_ms_n (nobody acted). Not counted: Test cards, not market owner, a trade law / owner change this week and
    auto's 4-week pause after one (tl_au_pause); any of those ends the streak, as does a different target."""
    T = "tl_%s_" % g
    P = "tli_%s_" % g
    w.l(sv("tli_mg_ok", 0))
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_v2_on has_variable = %sapi has_variable = %svwi" % (T, T))
    w.l("NOT = { has_variable = tli_not_owner }")
    w.l("var:tli_lawchg = 0 var:tli_ownchg = 0")
    w.l("var:%sapi >= 2000000000 var:%sapi < 24000000000" % (T, T))
    w.l("OR = { NOT = { has_variable = tl_au_pause } NOT = { has_variable = tl_wk } var:tl_wk >= var:tl_au_pause }")
    w.c()
    w.l("set_variable = { name = tli_mg_c value = { value = var:%sapi divide = 1000000000 floor = yes } }" % T)
    w.iff("var:tli_mg_c >= 2 var:tli_mg_c <= 23")
    w.l("set_variable = { name = tli_mg_e value = { value = var:tli_mg_c modulo = 2 } }")
    w.iff("var:tli_mg_e = 0")
    w.l(sv("tli_mg_ok", 1))
    w.l("set_variable = { name = tli_mg_l value = { value = var:%sapi subtract = { value = var:tli_mg_c multiply = 1000000000 } modulo = 10 } }" % T)
    w.c()
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { OR = { var:tli_dcg = 1 var:tli_mg_ok = 0 } }")
    w.iff("has_variable = %sms" % P)
    w.l("remove_variable = %sms" % P)
    w.c()
    w.c()
    w.o("else")
    w.o("if")
    w.l("limit = { has_variable = %sms has_variable = %smt var:%smt = var:tli_mg_l }" % (P, P, P))
    w.l(cv(P + "ms", 1))
    w.c()
    w.o("else")
    w.l(sv(P + "ms", 1))
    w.l(sv(P + "mt", "var:tli_mg_l"))
    w.c()
    w.o("if")
    w.l("limit = { var:%sms >= 2 }" % P)
    w.l(sv("tli_mg_a", "var:%svwi" % T))
    w.iff("var:%sms = 2" % P)
    w.l("change_variable = { name = tli_mg_a multiply = 2 }")
    w.c()
    w.l(sv("tli_mg_h", 0))
    w.iff("has_variable = tl_set var:tl_set >= 32 var:tl_set < 64")   # live: modes 2 and 3 (S3 3.11.0)
    w.l(sv("tli_mg_h", 1))
    w.c()
    w.o("if")
    w.l("limit = { var:tli_mg_h = 1 }")
    w.l(cv("tli_ms_h", "var:tli_mg_a"))
    w.c()
    w.o("else")
    w.l(cv("tli_ms_n", "var:tli_mg_a"))
    w.c()
    w.l('debug_log = "tli MISS %s %s lvl=%s w=%s ms=%s add=%s held=%s"' % (
        D, g, V("tli_mg_l", "|0"), V(T + "vwi", "|2"), V(P + "ms", "|0"), V("tli_mg_a", "|2"), V("tli_mg_h", "|0")))
    w.c()
    w.c()

def miss_dir(w, g, X):
    """I 0.6.2 (S3 3.12.0 H08): this week has no data for this good and direction (the good is not in the market, or its level is unreadable).
    An open slot is not touched (no week, no sums), so no Net is added from nothing. The first week marks the good's last level il / el
    +10 (readable levels are 0..6, the marker is stripped again as soon as data returns, before the level comparison); the second week in a
    row closes the slot as "cannot judge" (tag 6, end 5, checkpoints kept) because the market moved on without it."""
    P = "tli_%s_" % g
    SL, IL = P + X["slot"], P + X["il"]
    w.o("if")
    w.l("limit = { has_variable = %s var:%s > 0 }" % (SL, SL))
    w.o("if")
    w.l("limit = { has_variable = %s var:%s >= 0 var:%s < 10 }" % (IL, IL, IL))
    w.l(cv(IL, 10))
    w.c()
    w.o("else")
    w.l(sv("tli_k", "var:%s" % SL))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_x_tag", 6))
    w.l(sv("tli_end", 5))
    w.l("tli_hist_push = yes")
    w.c()
    w.c()

def good_block(w, g):
    P = "tli_%s_" % g
    base, tq = PRICE[g], TQ[g]
    w.l("# ---- %s (base %s, traded quantity %s)" % (g, base, tq))
    w.o("if")
    w.l("limit = { scope:tli_m = { exists = mg:%s } }" % g)
    w.l("scope:tli_m = { mg:%s = { save_scope_as = tli_mg } }" % g)
    for X in DIRS:
        read_level(w, g, X)
    for nm, val in (("imp", "tli_v_imports"), ("exp", "tli_svx01"), ("bo", "tli_v_buy_orders"), ("so", "tli_v_sell_orders"),
                    ("cons", "tli_v_consumption"), ("prod", "tli_v_production"), ("pd", "tli_v_pricier")):
        w.l(sv("tli_" + nm, val))
    w.l(sv("tli_base", base))
    w.l(sv("tli_tq", tq))
    w.l(sv("tli_G", 0))
    w.iff("has_variable = %sG" % P)
    w.l(sv("tli_G", "var:%sG" % P))
    w.c()
    for X in DIRS:
        # tariff line of this direction = signed rate x base price x volume
        eff_rate(w, X["lv"], X["rate"], X["bt"], X["bs"])
        w.l(sv(X["line"], "var:" + X["rate"]))
        w.l("change_variable = { name = %s multiply = %s }" % (X["line"], base))
        w.l("change_variable = { name = %s multiply = var:%s }" % (X["line"], X["vol"]))
        for f in (X["rn"], X["slot"]):
            w.iff("NOT = { has_variable = %s%s }" % (P, f))
            w.l(sv(P + f, 0))
            w.c()
    for X in DIRS:
        IL = P + X["il"]
        w.iff("has_variable = %s var:%s >= 0 var:%s >= 10" % (IL, X["lv"], IL))   # I 0.6.2: data is back, strip the no-data marker
        w.l("change_variable = { name = %s subtract = 10 }" % IL)
        w.c()
        w.iff("var:%s < 0" % X["lv"])
        miss_dir(w, g, X)
        w.c()
    for X in DIRS:
        dir_block(w, g, X)
    missed_block(w, g)
    # ---- push this week into the baseline rings (newest = 0); the price ring p rides with the import count rn
    for X in DIRS:
        RN = P + X["rn"]
        rings = (X["q"], X["t"]) + (("p",) if X["d"] == 0 else ())
        w.iff("var:%s >= 0" % X["lv"])   # I 0.6.2: an unreadable level (rate 0) must not enter the baseline rings
        for hold, src in ((3, 2), (2, 1), (1, 0)):
            w.iff("var:%s >= %d" % (RN, hold))
            for r in rings:
                w.l(sv("%s%s%d" % (P, r, src + 1), "var:%s%s%d" % (P, r, src)))
            w.c()
        w.l(sv(P + X["q"] + "0", "var:" + X["vol"]))
        w.l(sv(P + X["t"] + "0", "var:" + X["line"]))
        if X["d"] == 0:
            w.l(sv(P + "p0", "var:tli_pd"))
        w.iff("var:%s < %d" % (RN, BASE_WEEKS))
        w.l(cv(RN, 1))
        w.c()
        w.l(sv(P + X["il"], "var:" + X["lv"]))
        w.c()
    w.c()  # exists mg
    w.o("else")   # I 0.6.2: the good is not in the market this week
    for X in DIRS:
        miss_dir(w, g, X)
    w.c()

def sc_week(w):
    """S3 3.10.0 scorecard shown on Your changes: finished totals (tli_scf*) plus the open evaluations of this week (slot an so far).
    tli_sc<o>_c / _e / _m per origin; groups t (Trade Lab's calls, origins 1..3) and y (your calls, 4..5): count tli_sc{t,y}_n, judged count _e,
    sum _m, average _a = _m / _e (0 without any), finished GOOD _g / COSTS MONEY _b; tli_sc_dv other-level calls vs the card (estimate, _dn rows);
    tli_sc_pct = 100 x measured / predicted over finished checks with a prediction (tli_sc_pok 1 from 3 checks and a positive predicted sum);
    tli_ms_t = advice left unused (tli_ms_h auto held back + tli_ms_n nobody acted)."""
    for o in SCG:
        for f in ("c", "e", "m"):
            w.l(sv("tli_sc%d_%s" % (o, f), "var:tli_scf%d_%s" % (o, f)))
    w.l(sv("tli_sc_dv", "var:tli_scf_dv"))
    w.l(sv("tli_sc_dn", "var:tli_scf_dn"))
    for k in range(1, NS + 1):
        P = "tli_s%d_" % k
        for o in SCG:
            w.o("if")
            w.l("limit = { has_variable = %sg var:%sg > 0 has_variable = %sog var:%sog = %d }" % (P, P, P, P, o))
            w.l(cv("tli_sc%d_c" % o, 1))
            w.iff("NOT = { var:%stag = 5 } NOT = { var:%stag = 6 } OR = { NOT = { has_variable = %ssh } var:%ssh = 0 }" % (P, P, P, P))   # S3 3.14.20: not a shocked one
            w.l(cv("tli_sc%d_e" % o, 1))
            w.l(cv("tli_sc%d_m" % o, "var:%san" % P))
            if o == 4:
                w.iff("var:%scl >= 0" % P)
                w.l(cv("tli_sc_dv", "var:%san" % P))
                w.l("change_variable = { name = tli_sc_dv subtract = var:%scn }" % P)
                w.l(cv("tli_sc_dn", 1))
                w.c()
            w.c()
            w.c()
    for grp, os_ in (("t", SC_T), ("y", SC_Y)):
        for f, src in (("n", "c"), ("e", "e"), ("m", "m")):
            w.l(sv("tli_sc%s_%s" % (grp, f), 0))
            for o in os_:
                w.l(cv("tli_sc%s_%s" % (grp, f), "var:tli_sc%d_%s" % (o, src)))
        for f in ("g", "b"):
            w.l(sv("tli_sc%s_%s" % (grp, f), 0))
            for o in os_:
                w.l(cv("tli_sc%s_%s" % (grp, f), "var:tli_scf%d_%s" % (o, f)))
        w.l(sv("tli_sc%s_a" % grp, 0))
        w.iff("var:tli_sc%s_e > 0" % grp)
        w.l("set_variable = { name = tli_sc%s_a value = { value = var:tli_sc%s_m divide = var:tli_sc%s_e } }" % (grp, grp, grp))
        w.c()
    w.l(sv("tli_sc_pok", 0))
    w.l(sv("tli_sc_pct", 0))
    w.iff("var:tli_scf_pn >= 3 var:tli_scf_pp > 0")
    w.l(sv("tli_sc_pok", 1))
    w.l("set_variable = { name = tli_sc_pct value = { value = var:tli_scf_pm multiply = 100 divide = var:tli_scf_pp } }")
    w.c()
    w.l(sv("tli_ms_t", "var:tli_ms_h"))
    w.l(cv("tli_ms_t", "var:tli_ms_n"))
    vals = (["sc%d_%s" % (o, f) for o in SCG for f in ("c", "e", "m")] + ["sc%s_%s" % (g_, f) for g_ in "ty" for f in ("n", "e", "m", "a", "g", "b")]
            + ["sc_dv", "sc_dn", "sc_pok", "sc_pct", "ms_h", "ms_n", "ms_t"])
    w.l('debug_log = "tli SCORE %s %s %s"' % (D, " ".join("%s=%s" % (v, V("tli_" + v, "|2")) for v in vals),
                                             " ".join("f%s=%s" % (f, V("tli_scf" + f, "|2")) for f in SCF)))

def sc_more(w):
    """S3 3.16.0 summary cards. Automatic: open count (tli_open_a), weeks since the newest automatic change (tli_aus_lw, -1 none), finished
    automatic rows changed in the last 18 months (so finished within about a year): worked _w, cost money _b, about even _e, cannot judge _j,
    measured / forecast Net per week sums _m / _p over the judged ones with a forecast. Yours: following the advice (origins 2, 3, 6, 7) count
    tli_scp_n and average tli_scp_a (finished plus open, like the scorecard)."""
    floor_in(w)
    w.l("set_variable = { name = tli_qfn value = { value = var:tli_qf multiply = -1 } }")
    w.l(sv("tli_aus_lw", -1))
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g var:tli_s%d_g > 0 %s OR = { var:tli_aus_lw < 0 var:tli_s%d_wk < var:tli_aus_lw }" % (k, k, is_auto("tli_s%d_" % k), k))
        w.l(sv("tli_aus_lw", "var:tli_s%d_wk" % k))
        w.c()
    w.l("set_variable = { name = tli_nowm value = { value = var:tli_yr multiply = 12 add = var:tli_mo } }")
    for f in "wbejmp":
        w.l(sv("tli_aus_" + f, 0))
    for h in grp_rows(0):
        H = "tli_h%d_" % h
        w.l(sv("tli_rowm", 0))
        w.iff("has_variable = %syr" % H)
        w.l("set_variable = { name = tli_rowm value = { value = var:%syr multiply = 12 add = var:%smo add = 18 } }" % (H, H))
        w.c()
        w.iff("has_variable = %sg var:%sg > 0 has_variable = %syr var:%syr > 0 var:tli_nowm <= var:tli_rowm" % (H, H, H, H))
        w.o("if")
        w.l("limit = { OR = { var:%scz = 1 var:%scz = 2 var:%send >= 3 var:%swk < 4 } }" % (H, H, H, H))
        w.l(cv("tli_aus_j", 1))
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { var:%san >= var:tli_qf }" % H)
        w.l(cv("tli_aus_w", 1))
        w.c()
        w.o("else_if")
        w.l("limit = { var:%san <= var:tli_qfn }" % H)
        w.l(cv("tli_aus_b", 1))
        w.c()
        w.o("else")
        w.l(cv("tli_aus_e", 1))
        w.c()
        w.iff("var:%spk >= 1 var:%spk <= 2" % (H, H))
        w.l(cv("tli_aus_m", "var:%san" % H))
        w.l(cv("tli_aus_p", "var:%spw" % H))
        w.c()
        w.c()
        w.c()
    for f, src in (("n", "c"), ("e", "e"), ("m", "m")):
        w.l(sv("tli_scp_" + f, 0))
        for o in (2, 3, 6, 7):
            w.l(cv("tli_scp_" + f, "var:tli_sc%d_%s" % (o, src)))
    w.l(sv("tli_scp_a", 0))
    w.iff("var:tli_scp_e > 0")
    w.l("set_variable = { name = tli_scp_a value = { value = var:tli_scp_m divide = var:tli_scp_e } }")
    w.c()
    w.l('debug_log = "tli SUMM %s open_a=%s open_y=%s lw=%s w=%s b=%s e=%s j=%s m=%s p=%s scp_n=%s scp_a=%s"' % (
        D, V("tli_open_a", "|0"), V("tli_open_y", "|0"), V("tli_aus_lw", "|0"), V("tli_aus_w", "|0"), V("tli_aus_b", "|0"), V("tli_aus_e", "|0"),
        V("tli_aus_j", "|0"), V("tli_aus_m", "|2"), V("tli_aus_p", "|2"), V("tli_scp_n", "|0"), V("tli_scp_a", "|2")))

def rate_sum(w, out):
    """I 0.6.2: out = weighted sum of the four base rates (exact fixed-point constants), a checksum of the law's rate table."""
    w.l(sv(out, "var:tli_bti"))
    for n, k in (("tli_bsi", 2), ("tli_bte", 4), ("tli_bse", 8)):
        w.l("change_variable = { name = %s add = { value = var:%s multiply = %d } }" % (out, n, k))

def eff_week():
    w = Out()
    w.o("tli_week")
    w.o("if")
    w.l("limit = { is_player = yes }")
    w.iff("NOT = { has_variable = tli_wk }")
    w.l(sv("tli_wk", 0))
    w.c()
    w.l(cv("tli_wk", 1))
    w.l("tli_fx04 = yes")   # S3 3.16.0: today's year and month (tli_yr, tli_mo)
    # slots and history rows written before S3 3.6.0 have no prediction: pk 0 (none)
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g NOT = { has_variable = tli_s%d_pk }" % (k, k))
        for f in MIG_S:
            w.l(sv("tli_s%d_%s" % (k, f), 0))
        w.c()
    for k in range(1, NS + 1):   # S3 3.14.2: slots open before the upgrade have no frozen low-end Net
        w.iff("has_variable = tli_s%d_g NOT = { has_variable = tli_s%d_wl }" % (k, k))
        w.l(sv("tli_s%d_wl" % k, WL_NA))
        w.c()
    for h in range(NH):
        w.iff("has_variable = tli_h%d_g NOT = { has_variable = tli_h%d_pk }" % (h, h))
        for f in MIG_H:
            w.l(sv("tli_h%d_%s" % (h, f), 0))
        w.c()
    # S3 3.7.0: slots open at the upgrade keep counting with the checkpoints they can still reach (cf = weeks already tracked);
    # finished history rows stay 13-week results (cf 99, no checkpoints) and get treasury / week from their sums
    for k in range(1, NS + 1):
        P = "tli_s%d_" % k
        w.iff("has_variable = %sg NOT = { has_variable = %scf }" % (P, P))
        for f in CKF + ["sw", "oc"]:
            w.l(sv(P + f, 0))
        w.l(sv(P + "cf", 0))
        w.iff("has_variable = %swk var:%sg > 0" % (P, P))
        w.l(sv(P + "cf", "var:%swk" % P))
        w.c()
        w.c()
    for h in range(NH):
        P = "tli_h%d_" % h
        w.iff("has_variable = %sg NOT = { has_variable = %scf }" % (P, P))
        for f in CKF + ["sw", "oc", "at"]:
            w.l(sv(P + f, 0))
        w.l(sv(P + "cf", 99))
        w.iff("has_variable = %swk has_variable = %stre var:%swk > 0" % (P, P, P))
        w.l(sv(P + "at", "var:%stre" % P))
        w.l("change_variable = { name = %sat divide = var:%swk }" % (P, P))
        w.c()
        w.c()
    # S3 3.14.4 (I 0.9.0): slots open before the upgrade keep B / Pr sums (so ab = B / wk is exact) but their frozen checkpoints have no Buyers / Producers:
    # BP_NA for a checkpoint already passed (wk >= X), 0 for one still to come. History rows have no split at all: BP_NA everywhere (card: combined Industry).
    for k in range(1, NS + 1):
        P = "tli_s%d_" % k
        w.iff("has_variable = %sg NOT = { has_variable = %sab }" % (P, P))
        w.l(sv(P + "ab", 0))
        w.iff("has_variable = %swk has_variable = %sB var:%swk > 0" % (P, P, P))
        w.l(sv(P + "ab", "var:%sB" % P))
        w.l("change_variable = { name = %sab divide = var:%swk }" % (P, P))
        w.c()
        for X in CKPTS:
            for f in "bp":
                w.l(sv(P + "c%d%s" % (X, f), 0))
            w.iff("has_variable = %swk var:%swk >= %d" % (P, P, X))
            for f in "bp":
                w.l(sv(P + "c%d%s" % (X, f), BP_NA))
            w.c()
        w.c()
    for h in range(NH):
        P = "tli_h%d_" % h
        w.iff("has_variable = %sg NOT = { has_variable = %sbuy }" % (P, P))
        for f in ["buy", "pro", "ab"] + CKFB:
            w.l(sv(P + f, BP_NA))
        w.c()
    # S3 3.9.0: slots and history rows written before have no automatic-change marker: au 0 (made by the player)
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g NOT = { has_variable = tli_s%d_au }" % (k, k))
        w.l(sv("tli_s%d_au" % k, 0))
        w.c()
    for h in range(NH):
        w.iff("has_variable = tli_h%d_g NOT = { has_variable = tli_h%d_au }" % (h, h))
        w.l(sv("tli_h%d_au" % h, 0))
        w.c()
    # S3 3.10.0: origin of slots and history rows written before: Auto if marked, else from the card match (pk 1 / 2 as advised: Apply and by hand
    # cannot be told apart for the past; pk 3 other level, card unknown; pk 0 no advice)
    for P in ["tli_s%d_" % k for k in range(1, NS + 1)] + ["tli_h%d_" % h for h in range(NH)]:
        w.iff("has_variable = %sg NOT = { has_variable = %sog }" % (P, P))
        w.l(sv(P + "og", 5))
        w.iff("has_variable = %spk var:%spk = 3" % (P, P))
        w.l(sv(P + "og", 4))
        w.c()
        w.iff("has_variable = %spk var:%spk >= 1 var:%spk <= 2" % (P, P, P))
        w.l(sv(P + "og", 3))
        w.c()
        w.iff("has_variable = %sau var:%sau >= 1" % (P, P))
        w.l(sv(P + "og", 1))
        w.c()
        w.l(sv(P + "cl", -1))
        w.l(sv(P + "cn", 0))
        w.c()
    w.o("if")   # S3 3.15.0: origins 6 / 7 on a save whose scorecard was started before
    w.l("limit = { has_variable = tli_sc_init NOT = { has_variable = tli_scf7_c } }")
    for o in (6, 7):
        for f in ("c", "e", "m", "g", "b"):
            w.l(sv("tli_scf%d_%s" % (o, f), 0))
    w.l('debug_log = "tli SCOREMIG %s origins 6 7"' % D)
    w.c()
    w.o("if")
    w.l("limit = { NOT = { has_variable = tli_sc_init } }")
    w.l(sv("tli_sc_init", 1))
    for f in SCF:
        w.l(sv("tli_scf" + f, 0))
    for v in ("tli_ms_h", "tli_ms_n"):
        w.l(sv(v, 0))
    for h in range(NH):
        P = "tli_h%d_" % h
        w.o("if")
        w.l("limit = { has_variable = %sg var:%sg > 0 }" % (P, P))
        sc_acc(w, P, P + "end")
        w.c()
    w.l('debug_log = "tli SCOREINIT %s %s"' % (D, " ".join("f%s=%s" % (f, V("tli_scf" + f, "|2")) for f in SCF)))
    w.c()
    # slots and history rows written before I 0.2.0 have no direction: they are imports
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g NOT = { has_variable = tli_s%d_d }" % (k, k))
        w.l(sv("tli_s%d_d" % k, 0))
        w.c()
    for h in range(NH):
        w.iff("has_variable = tli_h%d_g NOT = { has_variable = tli_h%d_d }" % (h, h))
        w.l(sv("tli_h%d_d" % h, 0))
        w.c()
    w.l(sv("tli_decn", 0))   # S3 3.7.0 decisions detected so far in this scan
    w.l(sv("tli_ownprev", -1))
    w.iff("has_variable = tli_ownf")
    w.l(sv("tli_ownprev", "var:tli_ownf"))
    w.c()
    w.l(sv("tli_ownchg", 0))
    w.l(sv("tli_lawprev", -1))
    w.iff("has_variable = tli_law")
    w.l(sv("tli_lawprev", "var:tli_law"))
    w.c()
    # I 0.6.2 (H08): checksum of last week's base rate table (the law_chain below overwrites it); -1 = none stored yet
    w.l(sv("tli_mn", -1))
    w.iff("has_variable = tli_bti has_variable = tli_bsi has_variable = tli_bte has_variable = tli_bse")
    rate_sum(w, "tli_mn")
    w.c()
    w.o("if")
    w.l("limit = { exists = market }")
    w.o("market")
    w.l("save_scope_as = tli_m")
    w.o("owner")
    w.l("save_scope_as = tli_own")
    w.c()
    w.c()
    w.o("scope:tli_own")
    law_chain(w, True)
    w.c()
    w.l(sv("tli_lawchg", 0))
    w.o("if")
    w.l("limit = { var:tli_lawprev >= 0 var:tli_lawprev != var:tli_law }")
    w.l(sv("tli_lawchg", 1))
    w.c()
    # I 0.6.2 (H08): same law, but its base rates differ from last week's (rate table rewritten, e.g. a game or mod update): the same regime
    # break, marked lawchg = 2 (1 = the law itself changed); the baseline and the open evaluations were measured at the old rates
    w.o("if")
    w.l("limit = { var:tli_lawchg = 0 var:tli_mn >= 0 }")
    rate_sum(w, "tli_sd")
    w.iff("var:tli_sd != var:tli_mn")
    w.l(sv("tli_lawchg", 2))
    w.c()
    w.c()
    w.l(sv("tli_ownf", 0))
    w.o("if")
    w.l("limit = { scope:tli_own = THIS }")
    w.l(sv("tli_ownf", 1))
    w.iff("has_variable = tli_not_owner")
    w.l("remove_variable = tli_not_owner")
    w.c()
    w.c()
    w.o("else")
    w.l(sv("tli_not_owner", 1))
    w.c()
    w.o("if")
    w.l("limit = { var:tli_ownprev >= 0 var:tli_ownprev != var:tli_ownf }")
    w.l(sv("tli_ownchg", 1))
    w.c()
    for k in range(1, NS + 1):   # S3 3.14.20 market-shock watch of the open slots
        shock_week(w, k)
    # S3 3.7.0: a trade law change or a market owner change ends every open evaluation ("cannot judge"), before this week's
    # numbers enter; the checkpoints taken so far stay in the history row. Decisions found below (e.g. levels reset by the law) open new slots.
    w.o("if")
    w.l("limit = { OR = { var:tli_lawchg >= 1 var:tli_ownchg = 1 has_variable = tl_off_back } }")   # S3 3.14.9: + back after Trade Lab was off
    w.l(sv("tli_end", 3))
    w.iff("var:tli_ownchg = 1")
    w.l(sv("tli_end", 4))
    w.c()
    w.iff("has_variable = tl_off_back")
    w.l(sv("tli_end", 6))
    w.c()
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g var:tli_s%d_g > 0" % (k, k))
        w.l(sv("tli_k", k))
        w.l("tli_slot_load = yes")
        w.l(sv("tli_x_tag", 6))
        w.l("tli_hist_push = yes")
        w.c()
    w.c()
    w.iff("NOT = { has_variable = tli_v11 }")   # S3 3.16.0 (I 0.11.0): fields, history groups, slot groups
    w.l("tli_fx06 = yes")
    w.c()
    # I 0.7.0+ (review H08, S3 3.13.2): a trade law change (lawchg 1 = the law, 2 = its rate table) starts a fresh baseline: every good's ring counts rn / ern go to 0,
    # before the decisions of this week (a decision on the law change itself has no same-law baseline) and again after this week was pushed
    # (the change week's own volume still reflects the old law), so the first usable baseline weeks are the ones AFTER the change week.
    ring_reset(w)
    for g in GOODS:
        good_block(w, g)
    ring_reset(w)
    w.c()  # exists market
    sc_week(w)
    w.l(sv("tli_open_n", 0))
    w.l(sv("tli_open_a", 0))   # S3 3.16.0 open per origin group
    w.l(sv("tli_open_y", 0))
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g var:tli_s%d_g > 0" % (k, k))
        w.l(cv("tli_open_n", 1))
        w.o("if")
        w.l("limit = { %s }" % is_auto("tli_s%d_" % k))
        w.l(cv("tli_open_a", 1))
        w.c()
        w.o("else")
        w.l(cv("tli_open_y", 1))
        w.c()
        w.c()
    sc_more(w)
    w.l('debug_log = "tli WEEK %s %s wk=%s law=%s lawchg=%s owner=%s ownchg=%s open=%s"' % (
        D, BUILD, V("tli_wk", "|0"), V("tli_law", "|0"), V("tli_lawchg", "|0"),
        V("tli_ownf", "|0"), V("tli_ownchg", "|0"), V("tli_open_n", "|0")))
    # government-use scan request (consumed by the HUD workers)
    w.iff("NOT = { has_variable = tli_scan_gen }")
    w.l(sv("tli_scan_gen", 0))
    w.c()
    w.l(cv("tli_scan_gen", 1))
    w.l(sv("tli_scan_due", "var:tli_scan_gen"))
    w.c()
    w.c()
    return w.text()

def hub_in(w, g, X):
    """S3 3.16.0: hub price and hub index of this good and direction (Trade Lab tl_<g>_bpi / bxi, exports bpe / bxe; -1 / 0 when not read)"""
    bp, bx = ("bpi", "bxi") if X["d"] == 0 else ("bpe", "bxe")
    w.l(sv("tli_fhp", -1))
    w.l(sv("tli_fhx", 0))
    w.iff("has_variable = tl_%s_%s has_variable = tl_%s_%s" % (g, bp, g, bx))
    w.l(sv("tli_fhp", "var:tl_%s_%s" % (g, bp)))
    w.l(sv("tli_fhx", "var:tl_%s_%s" % (g, bx)))
    w.c()

def freeze_in(w, g, X):
    """S3 3.16.0 inputs of tli_fx03 for one good and direction (the rest is good scratch already set by good_block)"""
    P = "tli_%s_" % g
    hub_in(w, g, X)
    w.l(sv("tli_frn", "var:" + X["rate"]))
    w.l(sv("tli_fpp", FNA))
    if X["d"] == 0:
        w.iff("has_variable = tl_%s_vdp var:tli_b_pk >= 1 var:tli_b_pk <= 2 NOT = { var:tli_b_og = 6 }" % g)
        w.l(sv("tli_fpp", "var:tl_%s_vdp" % g))
        w.c()
    # a cut while trade was still rising: the volume rose by at least half a lot over the weeks before the change (the game keeps new trade 8 weeks)
    RN = P + X["rn"]
    w.l(sv("tli_frc", 0))
    w.iff("var:tli_n < var:tli_o var:%s >= 2" % RN)
    w.l(sv("tli_frs", "var:%s%s0" % (P, X["q"])))
    for i in (1, 2, 3):
        w.iff("var:%s = %d" % (RN, i + 1))
        w.l("change_variable = { name = tli_frs subtract = var:%s%s%d }" % (P, X["q"], i))
        w.c()
    w.iff("var:%s > %d" % (RN, BASE_WEEKS))
    w.l("change_variable = { name = tli_frs subtract = var:%s%s%d }" % (P, X["q"], BASE_WEEKS - 1))
    w.c()
    w.l("set_variable = { name = tli_frt value = { value = var:tli_tq multiply = 0.5 } }")
    w.iff("var:tli_frs >= var:tli_frt")
    w.l(sv("tli_frc", 1))
    w.c()
    w.c()

def sy_code(w, out, new, old, vol, tq, full):
    """S3 3.16.0 situation type (same rule as generate.py sy_code): actions 1 subsidy up, 2 subsidy cut, 3 tariff up, 4 tariff cut, 5 start trade
    (toward more trade with less than one lot traded); type = 2 x (action - 1) + 1 + hub full -> 1..10 (0 = the level did not move)."""
    w.l(sv(out, 0))
    w.o("if")
    w.l("limit = { var:%s > var:%s }" % (new, old))
    w.o("if")
    w.l("limit = { var:%s < var:%s }" % (vol, tq))
    w.l(sv(out, 9))
    w.c()
    w.o("else_if")
    w.l("limit = { var:%s > 3 }" % new)
    w.l(sv(out, 1))
    w.c()
    w.o("else")
    w.l(sv(out, 7))
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { var:%s < var:%s }" % (new, old))
    w.o("if")
    w.l("limit = { var:%s > 3 }" % old)
    w.l(sv(out, 3))
    w.c()
    w.o("else")
    w.l(sv(out, 5))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:%s >= 1 var:%s = 1 }" % (out, full))
    w.l(cv(out, 1))
    w.c()

SY_NAMES = {1: "subsidy up, hub has room", 2: "subsidy up, full hub", 3: "subsidy cut, hub has room", 4: "subsidy cut, full hub",
            5: "tariff up, hub has room", 6: "tariff up, full hub", 7: "tariff cut, hub has room", 8: "tariff cut, full hub",
            9: "start trade, hub has room", 10: "start trade, full hub"}
# S3 3.16.0 cause codes (cz) and context flags (f1 / f2); texts in the GUI section below
CAUSES = {0: "too early", 1: "cannot judge", 2: "no history", 10: "outside: demand moved", 11: "outside: production moved",
          12: "outside: another change on this good", 20: "hub space taken", 21: "traders never came", 22: "imports moved more", 26: "imports moved less",
          23: "price rose, government paid", 24: "trade could not shrink yet", 25: "short at the cap", 31: "unexplained: earnings", 32: "unexplained: imports",
          33: "unexplained: price", 34: "unexplained: money", 40: "as forecast", 41: "worked, other reason", 42: "about even, no forecast",
          43: "small, as forecast", 44: "no forecast, cost money",
          45: "no forecast, worked"}
FLAGS = {1: "market shock", 2: "another change on this good", 3: "demand moved", 4: "production moved", 5: "hub full", 6: "short at the price cap",
         7: "government buys a lot", 8: "trade was still rising", 9: "other changes",
         10: "price reached the cap after the change"}   # S3 3.16.2: f1 / f2 code 10 = q6 set by the check (lim) but not at the change (fz bit 2)

def absv(w, out, src):
    w.l(sv(out, src))
    w.iff("var:%s < 0" % out)
    w.l("change_variable = { name = %s multiply = -1 }" % out)
    w.c()

def floor_in(w):
    w.l(sv("tli_qf", 1000))
    w.iff("has_variable = tl_v2_flr var:tl_v2_flr >= 1")
    w.l(sv("tli_qf", "var:tl_v2_flr"))
    w.c()

def earn(w, out, rate):
    """traders' earnings per traded quantity on this week's prices: imports home price - hub price - rate x base, exports hub - home - rate x base; x tq"""
    w.l(sv(out, FNA))
    w.iff("var:tli_fhp >= 0")
    w.l(sv("tli_fP", "var:tli_pd"))
    w.l(cv("tli_fP", 1))
    w.l("change_variable = { name = tli_fP multiply = var:tli_base }")
    w.o("if")
    w.l("limit = { var:tli_x_d = 1 }")
    w.l(sv(out, "var:tli_fhp"))
    w.l("change_variable = { name = %s subtract = var:tli_fP }" % out)
    w.c()
    w.o("else")
    w.l(sv(out, "var:tli_fP"))
    w.l("change_variable = { name = %s subtract = var:tli_fhp }" % out)
    w.c()
    w.l("change_variable = { name = %s subtract = { value = var:%s multiply = var:tli_base } }" % (out, rate))
    w.l("change_variable = { name = %s multiply = var:tli_tq }" % out)
    w.c()

def ratio_ok(w, out, meas, fc, tol):
    """out = 1 when meas is within tol of fc, or between half and double fc (same sign); else 2"""
    w.l(sv(out, 2))
    w.l(sv("tli_qa", "var:" + meas))
    w.l("change_variable = { name = tli_qa subtract = var:%s }" % fc)
    absv(w, "tli_qa", "var:tli_qa")
    w.iff("var:tli_qa <= var:%s" % tol)
    w.l(sv(out, 1))
    w.c()
    w.l("set_variable = { name = tli_qh value = { value = var:%s multiply = 0.5 } }" % fc)
    w.l("set_variable = { name = tli_q2x value = { value = var:%s multiply = 2 } }" % fc)
    w.iff("var:%s > 0 var:%s >= var:tli_qh var:%s <= var:tli_q2x" % (fc, meas, meas))
    w.l(sv(out, 1))
    w.c()
    w.iff("var:%s < 0 var:%s <= var:tli_qh var:%s >= var:tli_q2x" % (fc, meas, meas))
    w.l(sv(out, 1))
    w.c()

def eff_fx02():
    """S3 3.16.0 tli_fx02: the step check of the loaded slot tli_x_* at weeks 4, 9, 13 and 26. in: good scratch (tli_pd tli_base tli_tq tli_bo tli_prod),
    tli_rt (rate now), tli_fhp (hub price now, -1 none). out: em, k2..k5, f1 f2, cz cx (the caller stores the slot)."""
    w = Out()
    w.o("tli_fx02")
    floor_in(w)
    # step 2: traders' earnings now, on the same side of the game's keep (25) and grow (50) lines as forecast, +-3
    earn(w, "tli_x_em", "tli_rt")
    w.l(sv("tli_x_k2", 0))
    w.iff("var:tli_x_e1 < %d var:tli_x_em < %d" % (FNA - 1, FNA - 1))
    w.l(sv("tli_x_k2", 1))
    w.iff("OR = { AND = { var:tli_x_e1 < 22 var:tli_x_em >= 28 } AND = { var:tli_x_e1 >= 28 var:tli_x_em < 22 } "
          "AND = { var:tli_x_e1 < 47 var:tli_x_em >= 53 } AND = { var:tli_x_e1 >= 53 var:tli_x_em < 47 } }")
    w.l(sv("tli_x_k2", 2))
    w.c()
    w.c()
    # step 3: imports (or exports) against the 13-week forecast: half to double, or within half a lot
    w.l(sv("tli_qd", "var:tli_x_imp"))
    w.l("change_variable = { name = tli_qd subtract = var:tli_x_i0 }")
    w.l(sv("tli_qx", 0))
    w.l(sv("tli_x_k3", 0))
    w.iff("var:tli_x_pk >= 1 var:tli_x_pk <= 2 NOT = { var:tli_x_og = 6 }")   # Apply A (og 6) froze no volume forecast
    w.l("set_variable = { name = tli_qt value = { value = var:tli_tq multiply = 0.5 } }")
    ratio_ok(w, "tli_x_k3", "tli_qd", "tli_x_py", "tli_qt")
    w.iff("OR = { var:tli_x_py >= 0.01 var:tli_x_py <= -0.01 }")
    w.l("set_variable = { name = tli_qx value = { value = var:tli_qd divide = var:tli_x_py } }")
    w.c()
    w.c()
    # step 4: home price change (now - before) against the card's forecast: half to double, or within 1% of the price before
    w.l(sv("tli_qm", "var:tli_x_pn"))
    w.l("change_variable = { name = tli_qm subtract = var:tli_x_pb }")
    w.l(sv("tli_qy", 0))
    w.l(sv("tli_x_k4", 0))
    w.iff("var:tli_x_pp < %d" % (FNA - 1))
    absv(w, "tli_qt", "var:tli_x_pb")
    w.l("change_variable = { name = tli_qt multiply = 0.01 }")
    ratio_ok(w, "tli_x_k4", "tli_qm", "tli_x_pp", "tli_qt")
    w.iff("OR = { var:tli_x_pp >= 0.0001 var:tli_x_pp <= -0.0001 }")
    w.l("set_variable = { name = tli_qy value = { value = var:tli_qm divide = var:tli_x_pp } }")
    w.c()
    w.c()
    # step 5: Net and treasury per week within the small-change floor of the forecast
    w.l(sv("tli_qn", 0))
    w.l(sv("tli_x_k5", 0))
    w.iff("var:tli_x_pk >= 1 var:tli_x_pk <= 2")
    w.l(sv("tli_x_k5", 1))
    w.l(sv("tli_qa", "var:tli_x_an"))
    w.l("change_variable = { name = tli_qa subtract = var:tli_x_pw }")
    absv(w, "tli_qa", "var:tli_qa")
    w.l(sv("tli_qb", "var:tli_x_at"))
    w.l("change_variable = { name = tli_qb subtract = var:tli_x_pt }")
    absv(w, "tli_qb", "var:tli_qb")
    w.iff("OR = { var:tli_qa > var:tli_qf var:tli_qb > var:tli_qf }")
    w.l(sv("tli_x_k5", 2))
    w.c()
    w.iff("OR = { var:tli_x_pw >= 1 var:tli_x_pw <= -1 }")
    w.l("set_variable = { name = tli_qn value = { value = var:tli_x_an divide = var:tli_x_pw } }")
    w.c()
    w.c()
    # context flags
    for i in range(1, 10):
        w.l(sv("tli_q%d" % i, 0))
    w.iff("has_variable = tli_x_sh var:tli_x_sh >= 1")
    w.l(sv("tli_q1", 1))
    w.c()
    w.iff("var:tli_x_ca >= 999")
    w.l(sv("tli_q2", 1))
    w.c()
    w.l(sv("tli_qr3", 0))   # S3 3.16.2: demand / production change ratios, the factor cx of causes 10 / 11 (the card says fell or rose)
    w.l(sv("tli_qr4", 0))
    w.iff("var:tli_x_b0 >= 1")   # demand: buy orders moved > 15% (> 30% when the forecast price move explains the direction)
    w.l(sv("tli_qr", "var:tli_bo"))
    w.l("change_variable = { name = tli_qr subtract = var:tli_x_b0 }")
    w.l("change_variable = { name = tli_qr divide = var:tli_x_b0 }")
    w.l(sv("tli_qr3", "var:tli_qr"))
    absv(w, "tli_qa", "var:tli_qr")
    w.iff("var:tli_qa > 0.15")
    w.l(sv("tli_q3", 1))
    w.iff("var:tli_qa <= 0.3 var:tli_x_pp < %d OR = { AND = { var:tli_x_pp < 0 var:tli_qr > 0 } AND = { var:tli_x_pp > 0 var:tli_qr < 0 } }" % (FNA - 1))
    w.l(sv("tli_q3", 0))
    w.c()
    w.c()
    w.c()
    w.iff("var:tli_x_q0 >= 1")   # production moved > 15% (another mod switching production methods, new factories)
    w.l(sv("tli_qr", "var:tli_prod"))
    w.l("change_variable = { name = tli_qr subtract = var:tli_x_q0 }")
    w.l("change_variable = { name = tli_qr divide = var:tli_x_q0 }")
    w.l(sv("tli_qr4", "var:tli_qr"))
    absv(w, "tli_qa", "var:tli_qr")
    w.iff("var:tli_qa > 0.15")
    w.l(sv("tli_q4", 1))
    w.c()
    w.c()
    for i, bit in ((5, 1), (6, 2), (8, 4), (7, 8)):
        w.iff("var:tli_x_fz >= 1")
        w.l("set_variable = { name = tli_qa value = { value = var:tli_x_fz divide = %d floor = yes modulo = 2 } }" % bit)
        w.iff("var:tli_qa = 1")
        w.l(sv("tli_q%d" % i, 1))
        w.c()
        w.c()
    w.l(sv("tli_qz6", "var:tli_q6"))   # S3 3.16.2: 1 = short at the price cap AT the change (fz bit 2); q6 stays "at the cap, then or later" for the cause
    w.iff("var:tli_x_lim >= 1")
    w.l(sv("tli_q6", 1))
    w.c()
    w.iff("var:tli_x_oc >= 1")
    w.l(sv("tli_q9", 1))
    w.c()
    w.l(sv("tli_x_f1", 0))
    w.l(sv("tli_x_f2", 0))
    for i in range(1, 10):
        w.iff("var:tli_q%d = 1" % i)
        w.l(sv("tli_qc", i))
        if i == 6:   # S3 3.16.2: the cap was reached only after the change -> display flag 10
            w.iff("var:tli_qz6 = 0")
            w.l(sv("tli_qc", 10))
            w.c()
        w.o("if")
        w.l("limit = { var:tli_x_f1 = 0 }")
        w.l(sv("tli_x_f1", "var:tli_qc"))
        w.c()
        w.o("else_if")
        w.l("limit = { var:tli_x_f2 = 0 }")
        w.l(sv("tli_x_f2", "var:tli_qc"))
        w.c()
        w.c()
    # cause: cannot judge > about even (no forecast: 42; forecast also under the floor: 43) > outside > as forecast > first broken step + flag > unexplained.
    # S3 3.16.2: about even no longer outranks the real causes when the forecast was at least the floor (signed compare via k5)
    w.l(sv("tli_x_cz", 0))
    w.l(sv("tli_x_cx", 0))
    absv(w, "tli_qa", "var:tli_x_an")
    absv(w, "tli_qpa", "var:tli_x_pw")
    w.l(sv("tli_qw", 0))
    w.iff("OR = { var:tli_x_k2 = 2 var:tli_x_k3 = 2 var:tli_x_k4 = 2 var:tli_x_k5 = 2 }")
    w.l(sv("tli_qw", 1))
    w.c()
    w.l(sv("tli_qp", 0))
    w.iff("var:tli_x_pk >= 1 var:tli_x_pk <= 2")
    w.l(sv("tli_qp", 1))
    w.c()
    w.l(sv("tli_qo", "var:tli_qw"))   # outside causes count where something went wrong (a step, or a loss without a forecast)
    w.iff("var:tli_qp = 0 var:tli_x_an < 0")
    w.l(sv("tli_qo", 1))
    w.c()
    chain = [("var:tli_x_tag = 5", [sv("tli_x_cz", 2)]),
             ("OR = { var:tli_x_tag = 6 var:tli_q1 = 1 }", [sv("tli_x_cz", 1)]),
             ("var:tli_qa < var:tli_qf var:tli_qp = 0", [sv("tli_x_cz", 42)]),
             ("var:tli_qa < var:tli_qf var:tli_qpa < var:tli_qf", [sv("tli_x_cz", 43)]),
             ("var:tli_qo = 1 var:tli_q2 = 1", [sv("tli_x_cz", 12)]),
             ("var:tli_qo = 1 var:tli_q3 = 1", [sv("tli_x_cz", 10), sv("tli_x_cx", "var:tli_qr3")]),
             ("var:tli_qo = 1 var:tli_q4 = 1", [sv("tli_x_cz", 11), sv("tli_x_cx", "var:tli_qr4")])]
    for i, (lim, body) in enumerate(chain):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { %s }" % lim)
        for b_ in body:
            w.l(b_)
        w.c()
    w.o("else_if")   # no forecast: the flags only
    w.l("limit = { var:tli_qp = 0 }")
    w.o("if")
    w.l("limit = { var:tli_x_an > 0 }")
    w.l(sv("tli_x_cz", 45))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_q5 = 1 var:tli_x_n < var:tli_x_o }")
    w.l(sv("tli_x_cz", 20))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_q6 = 1 }")
    w.l(sv("tli_x_cz", 25))
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 44))
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_qw = 0 }")
    w.l(sv("tli_x_cz", 40))
    w.c()
    w.o("else_if")   # a lucky hit: the money came, but not by the forecast's path
    w.l("limit = { var:tli_x_an >= var:tli_qf OR = { var:tli_x_k3 = 2 var:tli_x_k4 = 2 } NOT = { var:tli_x_k5 = 2 } }")
    w.l(sv("tli_x_cz", 41))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_x_k2 = 2 }")
    w.o("if")
    w.l("limit = { var:tli_x_n > var:tli_x_o }")
    w.l(sv("tli_x_cz", 21))
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 31))
    w.iff("OR = { var:tli_x_e1 >= 1 var:tli_x_e1 <= -1 }")
    w.l("set_variable = { name = tli_x_cx value = { value = var:tli_x_em divide = var:tli_x_e1 } }")
    w.c()
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_x_k3 = 2 }")
    w.o("if")
    w.l("limit = { var:tli_qd < var:tli_x_py var:tli_q5 = 1 }")
    w.l(sv("tli_x_cz", 20))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_x_n < var:tli_x_o var:tli_q8 = 1 var:tli_qd > var:tli_x_py }")
    w.l(sv("tli_x_cz", 24))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_q5 = 0 }")
    absv(w, "tli_qb", "var:tli_qx")
    w.o("if")
    w.l("limit = { var:tli_qb >= 1 }")
    w.l(sv("tli_x_cz", 22))
    w.l(sv("tli_x_cx", "var:tli_qx"))
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 26))
    w.iff("OR = { var:tli_qd >= 0.01 var:tli_qd <= -0.01 }")
    w.l("set_variable = { name = tli_x_cx value = { value = var:tli_x_py divide = var:tli_qd } }")
    w.c()
    w.c()
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 32))
    w.l(sv("tli_x_cx", "var:tli_qx"))
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_x_k4 = 2 }")
    w.o("if")
    w.l("limit = { var:tli_q7 = 1 var:tli_qm > var:tli_x_pp }")
    w.l(sv("tli_x_cz", 23))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tli_q6 = 1 }")
    w.l(sv("tli_x_cz", 25))
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 33))
    w.l(sv("tli_x_cx", "var:tli_qy"))
    w.c()
    w.c()
    w.o("else")   # money
    w.o("if")
    w.l("limit = { var:tli_q6 = 1 }")
    w.l(sv("tli_x_cz", 25))
    w.c()
    w.o("else")
    w.l(sv("tli_x_cz", 34))
    w.l(sv("tli_x_cx", "var:tli_qn"))
    w.c()
    w.c()
    w.iff("var:tli_x_cx > 999")
    w.l(sv("tli_x_cx", 999))
    w.c()
    w.iff("var:tli_x_cx < -999")
    w.l(sv("tli_x_cx", -999))
    w.c()
    w.l('debug_log = "tli STEP %s id=%s g=%s d=%s wk=%s e1=%s em=%s k2=%s py=%s dv=%s k3=%s pp=%s pm=%s k4=%s pw=%s an=%s pt=%s at=%s k5=%s flr=%s fl=%s f1=%s f2=%s cz=%s cx=%s pk=%s og=%s o=%s n=%s tag=%s pb=%s tq=%s fa=%s dr=%s qr=%s rv=2"' % (
        D, V("tli_x_id", "|0"), V("tli_x_g", "|0"), V("tli_x_d", "|0"), V("tli_x_wk", "|0"), V("tli_x_e1", "|2"), V("tli_x_em", "|2"), V("tli_x_k2", "|0"),
        V("tli_x_py", "|1"), V("tli_qd", "|1"), V("tli_x_k3", "|0"), V("tli_x_pp", "|3"), V("tli_qm", "|3"), V("tli_x_k4", "|0"),
        V("tli_x_pw", "|2"), V("tli_x_an", "|2"), V("tli_x_pt", "|2"), V("tli_x_at", "|2"), V("tli_x_k5", "|0"), V("tli_qf", "|0"),
        "".join(V("tli_q%d" % i, "|0") for i in range(1, 10)), V("tli_x_f1", "|0"), V("tli_x_f2", "|0"), V("tli_x_cz", "|0"), V("tli_x_cx", "|2"),
        V("tli_x_pk", "|0"), V("tli_x_og", "|0"), V("tli_x_o", "|0"), V("tli_x_n", "|0"), V("tli_x_tag", "|0"), V("tli_x_pb", "|3"), V("tli_tq", "|2"),
        V("tli_qz6", "|0"), V("tli_qr3", "|3"), V("tli_qr4", "|3")))
    w.c()
    return w.text()

def eff_fx03():
    """S3 3.16.0 tli_fx03: freeze the situation at a change on the slot just opened (tli_x_*). in: tli_o tli_n tli_dd, tli_fhp / tli_fhx (hub),
    tli_fro / tli_frn (old / new rate), tli_frc (cut while trade rose), tli_fpp (card price forecast), good scratch tli_pd tli_base tli_tq tli_bo tli_prod tli_cons tli_G."""
    w = Out()
    w.o("tli_fx03")
    w.l(sv("tli_x_yr", "var:tli_yr"))
    w.l(sv("tli_x_mo", "var:tli_mo"))
    w.iff("NOT = { has_variable = tli_cid }")
    w.l(sv("tli_cid", 0))
    w.c()
    w.l(cv("tli_cid", 1))
    w.l(sv("tli_x_id", "var:tli_cid"))
    w.l(sv("tli_x_pp", "var:tli_fpp"))
    # traders' earnings before (old rate) and after as forecast (the same prices, the new rate)
    earn(w, "tli_fe0", "tli_fro")
    w.l(sv("tli_x_e1", FNA))
    w.iff("var:tli_fe0 < %d" % (FNA - 1))
    w.l(sv("tli_x_e1", "var:tli_fro"))
    w.l("change_variable = { name = tli_x_e1 subtract = var:tli_frn }")
    w.l("change_variable = { name = tli_x_e1 multiply = var:tli_base }")
    w.l("change_variable = { name = tli_x_e1 multiply = var:tli_tq }")
    w.l(cv("tli_x_e1", "var:tli_fe0"))
    w.c()
    # hub full at the change (Trade Lab's hub table, tl_fx05)
    w.l(sv("tli_fhf", 0))
    w.iff("var:tli_fhx >= 1")
    w.l(sv("tl_ar_hx", "var:tli_fhx"))
    w.l("tl_fx05 = yes")
    w.iff("var:tl_ar_hok = 1 var:tl_ar_hcap > 0 var:tl_ar_hcapu >= var:tl_ar_hcap")
    w.l(sv("tli_fhf", 1))
    w.c()
    w.c()
    sy_code(w, "tli_x_sy", "tli_n", "tli_o", "tli_x_i0", "tli_tq", "tli_fhf")
    w.l(sv("tli_x_fz", "var:tli_fhf"))
    w.iff("var:tli_pd >= 0.7499")
    w.l(cv("tli_x_fz", 2))
    w.c()
    w.iff("var:tli_frc = 1")
    w.l(cv("tli_x_fz", 4))
    w.c()
    w.l("set_variable = { name = tli_frt value = { value = var:tli_cons multiply = 0.25 } }")
    w.iff("var:tli_cons > 0 var:tli_G > var:tli_frt")
    w.l(cv("tli_x_fz", 8))
    w.c()
    w.l(sv("tli_x_b0", "var:tli_bo"))
    w.l(sv("tli_x_q0", "var:tli_prod"))
    w.l(sv("tli_x_em", FNA))
    w.l("tli_slot_store = yes")
    w.l('debug_log = "tli FRZ %s id=%s slot=%s g=%s d=%s o=%s n=%s og=%s yr=%s mo=%s sy=%s fz=%s e0=%s e1=%s pp=%s b0=%s q0=%s hp=%s hx=%s"' % (
        D, V("tli_x_id", "|0"), V("tli_k", "|0"), V("tli_x_g", "|0"), V("tli_x_d", "|0"), V("tli_x_o", "|0"), V("tli_x_n", "|0"), V("tli_x_og", "|0"),
        V("tli_x_yr", "|0"), V("tli_x_mo", "|0"), V("tli_x_sy", "|0"), V("tli_x_fz", "|0"), V("tli_fe0", "|2"), V("tli_x_e1", "|2"), V("tli_x_pp", "|3"),
        V("tli_x_b0", "|1"), V("tli_x_q0", "|1"), V("tli_fhp", "|3"), V("tli_fhx", "|0")))
    w.c()
    return w.text()

def eff_fx04():
    """S3 3.16.0 tli_fx04: today's year and month (tli_yr, tli_mo), a game_date chain as Smart Tax's zwta_set_now"""
    w = Out()
    w.o("tli_fx04")
    w.l(sv("tli_yr", 1836))
    w.l(sv("tli_mo", 1))
    years = list(range(1960, 1835, -1))
    for i, y in enumerate(years):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { game_date >= %d.1.1 }" % y)
        w.l(sv("tli_yr", y))
        for j, m in enumerate(range(12, 1, -1)):
            w.l("%s = { limit = { game_date >= %d.%d.1 } %s }" % ("if" if j == 0 else "else_if", y, m, sv("tli_mo", m)))
        w.c()
    w.c()
    return w.text()

def eff_fx05():
    """S3 3.16.0 tli_fx05: shift the history rows of group var:tli_grp (0 automatic, 1 yours) down one; the group's last row leaves"""
    w = Out()
    w.o("tli_fx05")
    for gi in (0, 1):
        rows = grp_rows(gi)
        w.iff("var:tli_grp = %d" % gi)
        for h in reversed(rows[1:]):
            w.iff("has_variable = tli_h%d_g" % (h - 1))
            for f in HISTF:
                w.l(sv("tli_h%d_%s" % (h, f), "var:tli_h%d_%s" % (h - 1, f)))
            w.c()
        w.c()
    w.c()
    return w.text()

OLD_NS = 12
def eff_fx06():
    """S3 3.16.0 tli_fx06: one-time migration to I 0.11.0. New fields on every slot and history row (before the update: no forecast, yr 0, sy 0),
    history regrouped by origin (automatic rows 0..11, yours 12..23, newest first, at most 12 each), open slots moved to their group's slots."""
    w = Out()
    w.o("tli_fx06")
    w.l(sv("tli_v11", 1))
    w.iff("NOT = { has_variable = tli_cid }")
    w.l(sv("tli_cid", 0))
    w.c()
    for k in range(1, OLD_NS + 1):
        w.iff("has_variable = tli_s%d_g" % k)
        for f in ROWF + SLOTX:
            w.l(sv("tli_s%d_%s" % (k, f), ROWF_DEF.get(f, 0)))
        w.l(cv("tli_cid", 1))
        w.l(sv("tli_s%d_id" % k, "var:tli_cid"))
        w.c()
    for h in range(NH):
        w.iff("has_variable = tli_h%d_g" % h)
        for f in ROWF:
            w.l(sv("tli_h%d_%s" % (h, f), ROWF_DEF.get(f, 0)))
        w.l(cv("tli_cid", 1))
        w.l(sv("tli_h%d_id" % h, "var:tli_cid"))
        w.iff("var:tli_h%d_end >= 3" % h)
        w.l(sv("tli_h%d_cz" % h, 1))
        w.c()
        w.c()
    # history: copy to temporary rows, empty the rows, push them back oldest first into their group
    for h in range(NH):
        w.iff("has_variable = tli_h%d_g" % h)
        for f in HISTF:
            w.l(sv("tli_m%d_%s" % (h, f), "var:tli_h%d_%s" % (h, f)))
        w.l(sv("tli_h%d_g" % h, 0))
        w.c()
    w.l(sv("tli_mga", 0))
    w.l(sv("tli_mgy", 0))
    for h in range(NH - 1, -1, -1):
        M = "tli_m%d_" % h
        w.iff("has_variable = %sg var:%sg > 0" % (M, M))
        w.l(sv("tli_grp", 1))
        w.iff("has_variable = %sog var:%sog = 1" % (M, M))
        w.l(sv("tli_grp", 0))
        w.c()
        w.l("tli_fx05 = yes")
        for gi in (0, 1):
            r = grp_rows(gi)[0]
            w.iff("var:tli_grp = %d" % gi)
            for f in HISTF:
                w.l(sv("tli_h%d_%s" % (r, f), "var:%s%s" % (M, f)))
            w.l(cv("tli_mga" if gi == 0 else "tli_mgy", 1))
            w.c()
        w.c()
    for h in range(NH):
        w.iff("has_variable = tli_m%d_g" % h)
        for f in HISTF:
            w.l("remove_variable = tli_m%d_%s" % (h, f))
        w.c()
    # open slots: yours out of 1..8 first, then automatic ones out of 9..12
    w.l(sv("tli_mcut", 0))
    for gi, src, cond in () if not SPLIT else ((1, range(1, NA_AUTO + 1), "OR = { NOT = { has_variable = tli_s%d_og } NOT = { var:tli_s%d_og = 1 } }"),
                          (0, range(NA_AUTO + 1, OLD_NS + 1), "has_variable = tli_s%d_og var:tli_s%d_og = 1")):
        for k in src:
            w.iff(("has_variable = tli_s%d_g var:tli_s%d_g > 0 " % (k, k)) + cond % (k, k))
            w.l(sv("tli_k", k))
            w.l("tli_slot_load = yes")
            w.l(sv("tli_kn", 0))
            for j in grp_slots(gi):
                w.iff("var:tli_kn = 0 OR = { NOT = { has_variable = tli_s%d_g } var:tli_s%d_g = 0 }" % (j, j))
                w.l(sv("tli_kn", j))
                w.c()
            w.o("if")
            w.l("limit = { var:tli_kn > 0 }")
            w.l(sv("tli_k", "var:tli_kn"))
            w.l("tli_slot_store = yes")
            w.l(sv("tli_s%d_g" % k, 0))
            w.l(sv("tli_cg", "var:tli_x_g"))
            w.l(sv("tli_cd", "var:tli_x_d"))
            w.l("tli_fx08 = yes")
            w.c()
            w.o("else")
            w.l(sv("tli_k", k))
            w.l(sv("tli_end", 2))
            w.l("tli_hist_push = yes")
            w.l(cv("tli_mcut", 1))
            w.c()
            w.c()
    w.l('debug_log = "tli MIG %s I 0.11.0 auto_rows=%s your_rows=%s cut=%s ids=%s"' % (D, V("tli_mga", "|0"), V("tli_mgy", "|0"), V("tli_mcut", "|0"), V("tli_cid", "|0")))
    w.c()
    return w.text()

def eff_fx07():
    """S3 3.16.0 tli_fx07 (from tli_hist_push, slot loaded in tli_x_*, var:tli_end): the track record of the situation type and the WHY line.
    Counted: a type (sy >= 1, so changes made since the update), judged (not tag 5 / 6, end 0..2), at least 4 weeks, not about even.
    tli_tr<sy>_n finished, _w worked (Net per week at least the floor), _m / _f measured / forecast Net per week over those with a forecast, _r = 100 x m / f."""
    w = Out()
    w.o("tli_fx07")
    floor_in(w)
    w.l(sv("tli_qd", "var:tli_x_imp"))
    w.l("change_variable = { name = tli_qd subtract = var:tli_x_i0 }")
    w.l(sv("tli_qm", "var:tli_x_pn"))
    w.l("change_variable = { name = tli_qm subtract = var:tli_x_pb }")
    w.l(sv("tli_qt", 0))
    absv(w, "tli_qa", "var:tli_x_an")   # S3 3.16.2: about even = |Net| under the floor (whatever the cause says), left out
    w.iff("has_variable = tli_x_sy var:tli_x_sy >= 1 NOT = { var:tli_x_tag = 5 } NOT = { var:tli_x_tag = 6 } var:tli_end <= 2 var:tli_x_wk >= 4 "
          "var:tli_qa >= var:tli_qf NOT = { var:tli_x_cz = 1 }")
    w.l(sv("tli_qt", 1))
    for t in range(1, 11):
        T = "tli_tr%d_" % t
        w.iff("var:tli_x_sy = %d" % t)
        w.iff("NOT = { has_variable = %sn }" % T)
        for f in "nwmfr":
            w.l(sv(T + f, 0))
        w.c()
        w.l(cv(T + "n", 1))
        w.iff("var:tli_x_an >= var:tli_qf")
        w.l(cv(T + "w", 1))
        w.c()
        w.iff("var:tli_x_pk >= 1 var:tli_x_pk <= 2")
        w.l(cv(T + "m", "var:tli_x_an"))
        w.l(cv(T + "f", "var:tli_x_pw"))
        w.c()
        w.l(sv(T + "r", 0))
        w.iff("var:%sf >= 1" % T)
        w.l("set_variable = { name = %sr value = { value = var:%sm multiply = 100 divide = var:%sf } }" % (T, T, T))
        w.c()
        w.c()
    w.c()
    w.l('debug_log = "tli WHY %s id=%s g=%s d=%s o=%s n=%s og=%s au=%s sy=%s yr=%s mo=%s wk=%s end=%s tag=%s pk=%s e1=%s em=%s k2=%s py=%s dv=%s k3=%s pp=%s pm=%s k4=%s pw=%s an=%s pt=%s at=%s k5=%s fz=%s oc=%s sh=%s f1=%s f2=%s cz=%s cx=%s flr=%s track=%s rv=2"' % (
        D, V("tli_x_id", "|0"), V("tli_x_g", "|0"), V("tli_x_d", "|0"), V("tli_x_o", "|0"), V("tli_x_n", "|0"), V("tli_x_og", "|0"), V("tli_x_au", "|0"),
        V("tli_x_sy", "|0"), V("tli_x_yr", "|0"), V("tli_x_mo", "|0"), V("tli_x_wk", "|0"), V("tli_end", "|0"), V("tli_x_tag", "|0"), V("tli_x_pk", "|0"),
        V("tli_x_e1", "|2"), V("tli_x_em", "|2"), V("tli_x_k2", "|0"), V("tli_x_py", "|1"), V("tli_qd", "|1"), V("tli_x_k3", "|0"),
        V("tli_x_pp", "|3"), V("tli_qm", "|3"), V("tli_x_k4", "|0"), V("tli_x_pw", "|2"), V("tli_x_an", "|2"), V("tli_x_pt", "|2"), V("tli_x_at", "|2"),
        V("tli_x_k5", "|0"), V("tli_x_fz", "|0"), V("tli_x_oc", "|0"), V("tli_x_sh", "|0"), V("tli_x_f1", "|0"), V("tli_x_f2", "|0"), V("tli_x_cz", "|0"),
        V("tli_x_cx", "|2"), V("tli_qf", "|0"), V("tli_qt", "|0")))
    w.c()
    return w.text()

def eff_fx08():
    """S3 3.16.0 tli_fx08: point good var:tli_cg, direction var:tli_cd at slot var:tli_kn (a moved slot)"""
    w = Out()
    w.o("tli_fx08")
    for g in GOODS:
        w.iff("var:tli_cg = %d" % GI[g])
        w.o("if")
        w.l("limit = { var:tli_cd = 1 }")
        w.l(sv("tli_%s_eslot" % g, "var:tli_kn"))
        w.c()
        w.o("else")
        w.l(sv("tli_%s_slot" % g, "var:tli_kn"))
        w.c()
        w.c()
    w.c()
    return w.text()

def eff_fx01():
    """S3 3.7.0 tli_fx01 (reserved name, so it hot-reloads): a level change was just detected and opened slot var:tli_k;
    every other open slot counts it as an other change (oc)."""
    w = Out()
    w.o("tli_fx01")
    for k in range(1, NS + 1):
        w.iff("NOT = { var:tli_k = %d } has_variable = tli_s%d_g var:tli_s%d_g > 0 has_variable = tli_s%d_oc" % (k, k, k, k))
        w.l(cv("tli_s%d_oc" % k, 1))
        w.c()
    w.c()
    return w.text()

FX_BODY = {"tli_fx01": eff_fx01(), "tli_fx02": eff_fx02(), "tli_fx03": eff_fx03(), "tli_fx04": eff_fx04(), "tli_fx05": eff_fx05(),
           "tli_fx06": eff_fx06(), "tli_fx07": eff_fx07(), "tli_fx08": eff_fx08()}   # S3 3.16.0: fx02..fx08

def eff_boot():
    w = Out()
    w.o("tli_boot")
    w.l(sv("tli_booted", 1))
    w.l('debug_log = "tli BOOT %s %s"' % (D, BUILD))
    w.c()
    return w.text()

# reserved names (registered at the first game start, so later bodies hot-reload without a restart)
RESERVED_FX = ["tli_fx%02d" % i for i in range(1, 21)]
RESERVED_SV = ["tli_svx%02d" % i for i in range(1, 11)]
RESERVED_TR = ["tli_trx%02d" % i for i in range(1, 11)]

files["common/scripted_effects/tli_effects.txt"] = (
    "# Trade Lab Impact effects (generated by tools/generate.py - do not edit by hand). root = player country.\n\n" +
    eff_week() + "\n" + eff_calc() + "\n" + eff_slot_io() + "\n" + eff_hist_push() + "\n" + eff_open() + "\n" + eff_boot() + "\n" + eff_pred() +
    "\n# reserved (a filled one keeps its name so the body hot-reloads)\n" + "".join(FX_BODY.get(n, "%s = {\n}\n" % n) for n in RESERVED_FX))
# tli_svx01 = exports reader (reserved name reused so the new body hot-reloads without a restart)
SV_BODY = {"tli_svx01": "\tvalue = 0\n\tscope:tli_mg = { add = market_goods_exports }\n"}
files["common/script_values/tli_values.txt"] += "\n# reserved\n" + "".join("%s = {\n%s}\n" % (n, SV_BODY.get(n, "\tvalue = 0\n")) for n in RESERVED_SV)
files["common/scripted_triggers/tli_triggers.txt"] = "# reserved\n" + "".join("%s = {\n\talways = no\n}\n" % n for n in RESERVED_TR)

# ---------------- government-use scan (copied from Trade Lab: begin / gstart / g_add / tot2 / end + publish) ----------------
# Class 1 = buildings whose building_group resolves to is_government_funded = yes, minus construction (class 2).
def building_groups_map():
    import glob
    out = {}
    for f in sorted(glob.glob(os.path.join(GAME, "common", "buildings", "*.txt"))):
        t = open(f, encoding="utf-8-sig").read()
        ms = list(re.finditer(r"^(building_\w+) = \{", t, re.M))
        for i, m in enumerate(ms):
            seg = t[m.end():(ms[i + 1].start() if i + 1 < len(ms) else len(t))]
            g = re.search(r"^\tbuilding_group = (\w+)", seg, re.M)
            if g:
                out[m.group(1)] = g.group(1)
    return out

def group_funding():
    import glob
    par, own = {}, {}
    for f in sorted(glob.glob(os.path.join(GAME, "common", "building_groups", "*.txt"))):
        t = open(f, encoding="utf-8-sig").read()
        ms = list(re.finditer(r"^(bg_\w+) = \{", t, re.M))
        for i, m in enumerate(ms):
            seg = t[m.end():(ms[i + 1].start() if i + 1 < len(ms) else len(t))]
            p = re.search(r"^\s*parent_group = (\w+)", seg, re.M)
            v = re.search(r"^\s*is_government_funded = (yes|no)", seg, re.M)
            if p: par[m.group(1)] = p.group(1)
            if v: own[m.group(1)] = (v.group(1) == "yes")
    def funded(g, depth=0):
        if g in own: return own[g]
        if g in par and depth < 20: return funded(par[g], depth + 1)
        return False
    return funded

BGMAP = building_groups_map()
FUNDED = group_funding()
CLASS1 = sorted(b for b, g in BGMAP.items() if FUNDED(g) and b != "building_construction_sector")
for _b in ("building_government_administration", "building_university", "building_barrack"):
    assert _b in CLASS1, _b
for _b in ("building_railway", "building_port", "building_trade_center"):
    assert _b not in CLASS1, _b

def sgui(name, body):
    w = Out()
    w.o(name)
    w.l("scope = country")
    w.o("effect")
    body(w)
    w.c()
    w.c()
    return w.text()

def _boot_g(w):
    w.l("tli_boot = yes")

def _begin(w):
    w.o("if")
    w.l("limit = { has_variable = tli_scan_due }")
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("NOT = { has_variable = tli_scan_run }")
    w.l("var:tli_scan_run != var:tli_scan_due")
    w.c()
    w.c()
    w.l(sv("tli_scan_run", "var:tli_scan_due"))
    w.l(sv("tli_scan_gstarts", 0))
    w.l(sv("tli_scan_items", 0))
    for g in GOODS:
        for a in ("ga", "ca"):
            w.iff("has_variable = tli_%s_%s" % (g, a))
            w.l("remove_variable = tli_%s_%s" % (g, a))
            w.c()
    w.c()
    w.l(sv("tli_scan_go", "var:tli_scan_run"))
    w.c()

def _gstart(w):
    w.o("if")
    w.l("limit = { has_variable = tli_scan_go has_variable = tli_scan_due var:tli_scan_go = var:tli_scan_due }")
    w.l(cv("tli_scan_gstarts", 1))
    w.c()

def _g_add(w):
    # in: scope:g (goods), scope:v (units/week), scope:b (building)
    w.o("if")
    w.l("limit = { has_variable = tli_scan_go has_variable = tli_scan_due var:tli_scan_go = var:tli_scan_due }")
    w.o("if")
    w.o("limit")
    w.o("scope:b")
    w.o("OR")
    for b in CLASS1:
        w.l("is_building_type = %s" % b)
    w.c()
    w.c()
    w.c()
    w.l(sv("tli_cls", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { scope:b = { is_building_type = building_construction_sector } }")
    w.l(sv("tli_cls", 2))
    w.c()
    w.o("else")
    w.l(sv("tli_cls", 3))
    w.c()
    w.o("if")
    w.l("limit = { var:tli_cls < 3 }")
    for i, g in enumerate(GOODS):
        P = "tli_%s_" % g
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { scope:g = g:%s }" % g)
        for k, acc in ((1, "ga"), (2, "ca")):
            w.o("if")
            w.l("limit = { var:tli_cls = %d }" % k)
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, acc))
            w.l("change_variable = { name = %s%s add = scope:v }" % (P, acc))
            w.c()
            w.o("else")
            w.l(sv(P + acc, "scope:v"))
            w.c()
            w.c()
        w.c()
    w.c()
    w.l(cv("tli_scan_items", 1))
    w.c()

def _tot2(w):
    w.l(sv("tli_bt_gcon", "scope:gcon"))
    w.l(sv("tli_bt_pcon", "scope:pcon"))

def _end(w):
    w.o("if")
    w.l("limit = { has_variable = tli_scan_due has_variable = tli_scan_run var:tli_scan_run = var:tli_scan_due }")
    w.o("if")
    w.l("limit = { var:tli_scan_gstarts > 0 }")
    # government share of construction goods expenses (vanilla split gov / (gov + private)), as Trade Lab S2 2.2
    w.l(sv("tli_share", 0))
    w.l(sv("tli_gtot", 0))
    w.o("if")
    w.l("limit = { has_variable = tli_bt_gcon has_variable = tli_bt_pcon }")
    w.l(cv("tli_gtot", "var:tli_bt_gcon"))
    w.l(cv("tli_gtot", "var:tli_bt_pcon"))
    w.iff("var:tli_gtot > 0")
    w.l("change_variable = { name = tli_share add = { value = var:tli_bt_gcon divide = var:tli_gtot } }")
    w.c()
    w.c()
    for g in GOODS:
        P = "tli_%s_" % g
        w.l(sv("tli_pg", 0))
        w.iff("has_variable = %sga" % P)
        w.l("change_variable = { name = tli_pg add = { value = var:%sga divide = var:tli_scan_gstarts } }" % P)
        w.c()
        w.iff("has_variable = %sca var:tli_share > 0" % P)
        w.l("change_variable = { name = tli_pg add = { value = var:%sca divide = var:tli_scan_gstarts multiply = var:tli_share } }" % P)
        w.c()
        w.o("if")
        w.l("limit = { OR = { var:tli_pg > 0 has_variable = %sG } }" % P)
        w.l(sv(P + "G", "var:tli_pg"))
        w.c()
    w.l('debug_log = "tli SCAN %s gen=%s gstarts=%s items=%s share=%s"' % (
        D, V("tli_scan_run", "|0"), V("tli_scan_gstarts", "|0"), V("tli_scan_items", "|0"), V("tli_share", "|4")))
    w.c()
    w.o("else")
    w.l('debug_log = "tli SCAN %s gen=%s gstarts=0 (government use not published)"' % (D, V("tli_scan_run", "|0")))
    w.c()
    w.iff("has_variable = tli_scan_go")
    w.l("remove_variable = tli_scan_go")
    w.c()
    w.l("remove_variable = tli_scan_due")
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = tli_scan_due }")
    w.l('debug_log = "tli SCANSTALE %s"' % D)
    w.iff("has_variable = tli_scan_go")
    w.l("remove_variable = tli_scan_go")
    w.c()
    w.l("remove_variable = tli_scan_due")
    w.l(sv("tli_scan_rearm", 1))
    w.c()

def _rearm(w):
    w.o("if")
    w.l("limit = { has_variable = tli_scan_rearm }")
    w.l("remove_variable = tli_scan_rearm")
    w.l(sv("tli_scan_due", "var:tli_scan_gen"))
    w.c()

s = ("tli_boot = {\n\tscope = country\n\tis_shown = { NOT = { has_variable = tli_booted } }\n\teffect = {\n\t\ttli_boot = yes\n\t}\n}\n\n")
for nm, fn in (("tli_scan_begin", _begin), ("tli_scan_gstart", _gstart), ("tli_g_add", _g_add), ("tli_bridge_tot2", _tot2),
               ("tli_scan_end", _end), ("tli_scan_rearm", _rearm)):
    s += sgui(nm, fn) + "\n"
files["common/scripted_guis/tli_sguis.txt"] = s

# ---------------- HUD host: vanilla topbar_rank (gui/topbar.gui:672-688, 1.15.3, one instance in gui/ingame_hud.gui:270) + workers ----------------
# Trade Lab uses tick_of_day_icon and SCSAB uses pause_border; no enabled mod redefines topbar_rank (checked 2026-12-05).
_tb = gread("gui/topbar.gui").splitlines()
_i0 = next(i for i, l in enumerate(_tb) if l.strip().startswith("type topbar_rank = button"))
_i1 = next(i for i in range(_i0 + 1, len(_tb)) if _tb[i] == "\t}")
rank_body = _tb[_i0:_i1]           # without the closing brace
assert any("rank_badge" in l for l in rank_body), rank_body

def _sel(cond):
    return "[DataModelRepeatedItem(Select_int32(%s, '(int32)1', '(int32)0'))]" % cond
def _ex(name, scope_expr):
    return "[GetScriptedGui('%s').Execute(%s)]" % (name, scope_expr)
_ROOT = "GuiScope.SetRoot(GetPlayer.MakeScope)"
SCAN = "GetPlayer.MakeScope.Var('tli_scan_due').IsSet"
GO = "GetPlayer.MakeScope.Var('tli_scan_go').IsSet"
boot_call = _ex("tli_boot", _ROOT + ".End")
begin_call = _ex("tli_scan_begin", _ROOT + ".End")
tot2_call = _ex("tli_bridge_tot2", _ROOT +
    ".AddScope('gcon', MakeScopeValue(GetPlayer.GetGovernmentConstructionGoodsExpenses))"
    ".AddScope('pcon', MakeScopeValue(GetPlayer.GetPrivateConstructionGoodsExpenses)).End")
gstart_call = _ex("tli_scan_gstart", _ROOT + ".End")
gadd_call = _ex("tli_g_add", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('v', MakeScopeValue(Building.GetConsumption(Goods.Self)))"
    ".AddScope('b', Building.MakeScope).End")
end_call = _ex("tli_scan_end", _ROOT + ".End")
rearm_call = _ex("tli_scan_rearm", _ROOT + ".End")

def worker(name, call, dur=None):
    if dur is None:
        return ("widget = {\n size = { 1 1 }\n alpha = 0\n alwaystransparent = yes\n"
                " state = {\n  name = %s\n  trigger_on_create = yes\n  on_start = \"%s\"\n }\n}" % (name, call))
    return ("widget = {\n size = { 1 1 }\n alpha = 0\n alwaystransparent = yes\n"
            " state = {\n  name = %s\n  trigger_on_create = yes\n  duration = %s\n  on_finish = \"%s\"\n }\n}" % (name, dur, call))

def fc(datamodel, item):
    return "flowcontainer = {\n datamodel = \"%s\"\n item = {\n%s\n }\n}" % (datamodel, item)

def indent(t, n):
    return "\n".join("\t" * n + l if l else l for l in t.splitlines())

WORKERS = [
    "# boot: add the journal entry once",
    fc(_sel("Not(GetPlayer.MakeScope.Var('tli_booted').IsSet)"), worker("tli_boot_a", boot_call)),
    "# scan begin + construction split while a scan is due",
    fc(_sel(SCAN), "flowcontainer = {\n" + worker("tli_begin_a", begin_call) + "\n" + worker("tli_tot2_a", tot2_call) + "\n}"),
    "# government-use scan (route proven in Trade Lab: AccessPlayer.AccessStates -> State.GetBuildingsWithGovernmentExpenses -> Building.AccessConsumedGoods)",
    fc(_sel("And(%s, %s)" % (SCAN, GO)),
       "widget = {\n size = { 1 1 }\n alpha = 0\n alwaystransparent = yes\n"
       " state = {\n  name = tli_gstart_a\n  trigger_on_create = yes\n  on_start = \"%s\"\n }\n" % gstart_call +
       indent(fc("[AccessPlayer.AccessStates]",
                 fc("[State.GetBuildingsWithGovernmentExpenses]",
                    fc("[Building.AccessConsumedGoods]", worker("tli_gadd_a", gadd_call)))), 0) + "\n}"),
    "# scan close 0.2 s after the scan opened",
    fc(_sel("And(%s, %s)" % (SCAN, GO)), worker("tli_close_a", end_call, "0.2")),
    "# rearm after a stale close",
    fc(_sel("And(Not(%s), GetPlayer.MakeScope.Var('tli_scan_rearm').IsSet)" % SCAN), worker("tli_rearm_a", rearm_call)),
]
files["gui/0000_tli_hud.gui"] = (
    "# Trade Lab Impact HUD hook (generated): copy of vanilla topbar_rank (gui/topbar.gui, 1.15.3) + invisible workers.\n"
    "# GUI types are first-loaded-wins and this file sorts before topbar.gui, so this copy replaces the vanilla one.\n"
    "types tli_hud_types\n{\n" + "\n".join(rank_body) + "\n\n" + indent("\n".join(WORKERS), 2) + "\n\t}\n}\n")

# ---------------- journal panel (mock-up shown to Raymond 2026-12-05; not loaded until he says yes) ----------------
LVL_NAMES = ["Max tariff", "High tariff", "Low tariff", "None", "Low subvention", "High subvention", "Max subvention"]
LOC = {}
def JV(n): return "GetPlayer.MakeScope.Var('%s').GetValue" % n
def EQ(n, k): return "EqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (JV(n), k)
def GT(n, k): return "GreaterThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (JV(n), k)
def LTq(n, k): return "LessThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (JV(n), k)
def NOT(a): return "Not(%s)" % a
def OR(a, b): return "Or(%s, %s)" % (a, b)
def AND(a, b): return "And(%s, %s)" % (a, b)
def chain(var, keys, default):
    e = "'%s'" % default
    for i in range(len(keys) - 1, -1, -1):
        e = "SelectLocalization(%s, '%s', %s)" % (EQ(var, keys[i][0]), keys[i][1], e)
    return "[%s]" % e
for i, nm in enumerate(LVL_NAMES):
    LOC["tli_lv%d" % i] = nm
LOC["tli_q"] = "?"
def name_of(var):   # vanilla goods loc keys (localization/english/goods_l_english.yml)
    return chain(var, [(GI[g], g) for g in GOODS], "tli_q")
def lvl_of(var):
    return chain(var, [(i, "tli_lv%d" % i) for i in range(7)], "tli_q")
# Trade Lab design language (Raymond 2026-12-05: "use the same design language as the other mod"; mock-up approved with
# "import/export, tariff/subvention should have its own color ... make sure the text size matches too"):
# cards = flowcontainer + background entry_bg_simple, margin { 8 5 }, spacing 2, width @tli_widget_width 504 (inner 488);
# all text fontsize 19; header "#b Good#! <direction>" with the verdict top right (@green_checkmark! / @red_cross!);
# money "Label @arrow_up! #P @money![x|D]#!" / "@arrow_down! #N ..." / "#grey 0#!" in a 230 + 258 grid, rows 26 high;
# colors as Trade Lab tooltips: #blue import, #purple export, #gold tariff, #cyan subvention.
FS = 19
TAGS = {0: "#grey TOO EARLY#!", 1: "#grey NO EFFECT#!", 2: "@green_checkmark! #P GOOD SO FAR#!", 3: "@red_cross! #N COSTS MONEY#!",
        4: "#grey CANNOT TELL#!", 5: "#grey NO HISTORY#!", 6: "#grey CANNOT JUDGE#!"}
HTAGS = {0: "#grey TOO SHORT#!", 1: "#grey NO EFFECT#!", 2: "@green_checkmark! #P GOOD#!", 3: "@red_cross! #N COSTS MONEY#!",
         4: "#grey CANNOT TELL#!", 5: "#grey NO HISTORY#!", 6: "#grey CANNOT JUDGE#!"}
for k, t in TAGS.items():
    LOC["tli_tag%d" % k] = t
for k, t in HTAGS.items():
    LOC["tli_htag%d" % k] = t
LVL_COL = ["#gold Max tariff#!", "#gold High tariff#!", "#gold Low tariff#!", "None",
           "#cyan Low subvention#!", "#cyan High subvention#!", "#cyan Max subvention#!"]
for i, nm in enumerate(LVL_COL):
    LOC["tli_lvc%d" % i] = nm
def lvl_col(var):
    return chain(var, [(i, "tli_lvc%d" % i) for i in range(7)], "tli_q")

def money(key, var, label, extra=""):
    """'<label> @arrow_up! #P @money![x|D]#!' / arrow_down red / '#grey 0#!' (Trade Lab money line). extra = text after the number (S3 3.14.4: per week)."""
    neg = "Multiply_CFixedPoint(%s, '(CFixedPoint)-1')" % JV(var)
    LOC[key + "_p"] = "%s @arrow_up! #P @money![%s|D]#!%s" % (label, JV(var), extra)
    LOC[key + "_n"] = "%s @arrow_down! #N @money![%s|D]#!%s" % (label, neg, extra)
    LOC[key + "_z"] = "%s #grey 0#!%s" % (label, extra)
    LOC[key] = "[SelectLocalization(%s, '%s_p', SelectLocalization(%s, '%s_n', '%s_z'))]" % (
        GT(var, "0.5"), key, LTq(var, "-0.5"), key, key)
    return key

def tb(text, size="488 -1", fs=FS, align=None, pos=None, vis=None, tip=None, anchor=None, fit=False):
    o = "textbox = {\n"
    if pos: o += "\tposition = { %s }\n" % pos
    if anchor: o += "\tparentanchor = %s\n" % anchor
    if size == "auto":
        o += "\tautoresize = yes\n"
    elif "-1" in size:
        o += "\tminimumsize = { %s }\n\tmaximumsize = { %s }\n\tautoresize = yes\n\tmultiline = yes\n" % (size, size)
    else:
        o += "\tsize = { %s }\n" % size
    o += "\tfontsize = %d\n" % fs
    if fit: o += "\tfontsize_min = 12\n\telide = right\n"   # S3 3.14.4: long cells shrink to 12, then elide (vanilla textbox properties, as the checkpoint table)
    o += "\talign = %s\n" % (align or "left|nobaseline")
    if vis: o += "\tvisible = \"[%s]\"\n" % vis
    if tip: o += "\ttooltip = \"%s\"\n" % tip
    o += "\ttext = \"%s\"\n}" % text
    return o

def ind(t, n=1):
    return "\n".join("\t" * n + l if l else l for l in t.splitlines())

def dirword(var, style=""):
    """direction 0 / 1 as text. style "": imports / exports; "c": Imports / Exports; "col": #blue imports / #purple exports."""
    return "[SelectLocalization(%s, 'tli_wexp%s', 'tli_wimp%s')]" % (EQ(var, 1), style, style)
LOC["tli_wimp"] = "imports"
LOC["tli_wexp"] = "exports"
LOC["tli_wimpc"] = "Imports"
LOC["tli_wexpc"] = "Exports"
LOC["tli_wimpcol"] = "#blue imports#!"
LOC["tli_wexpcol"] = "#purple exports#!"

def card(vis, body, tip=None):
    return ("flowcontainer = {\n\tvisible = \"[%s]\"\n" % vis + ("\ttooltip = \"%s\"\n" % tip if tip else "") +
            "\tdirection = vertical\n\tignoreinvisible = yes\n\tspacing = 2\n\tmargin = { 8 5 }\n"
            "\tminimumsize = { @tli_widget_width -1 }\n\tbackground = {\n\t\tusing = entry_bg_simple\n\t}\n" +
            ind(body) + "\n}")

def header(P, tagkey):
    LOC[P + "head"] = "#b %s#! %s%s" % (name_of(P + "g"), dirword(P + "d", "col"), chain(P + "og", [(o, "tli_og%d" % o) for o in sorted(ORIGINS)], "tli_empty"))
    return ("widget = {\n\tsize = { 488 26 }\n" + ind(tb(P + "head", "auto")) + "\n" +
            ind(tb(tagkey, "auto", align="right|nobaseline", anchor="right")) + "\n}")

def cell(text, w, tip=None, fit=False):
    return "widget = {\n\tsize = { %d 26 }\n" % w + ("\ttooltip = \"%s\"\n" % tip if tip else "") + ind(tb(text, "100% 100%", fit=fit)) + "\n}"

def ISNA(n):
    """S3 3.14.4: the Buyers / Producers split was not stored (BP_NA)"""
    return GT(n, BP_NA - 0.5)
LOC["tli_buy_na"] = "Buyers #grey –#!"
LOC["tli_pro_na"] = "Producers #grey –#!"

def grid4(vis, tre, buy, pro, net, tip_tre, tip_buy, tip_pro, tip_net, wd=(230, 258), fit=False):
    """S3 3.14.4: the 2 x 2 grid of the advice card (Trade Lab S3 3.4.1 _grid): Treasury | Buyers over Producers | Net. Arguments are loc keys."""
    c = lambda t, w, tip: cell(t, w, tip, fit)
    return ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n" % vis +
            ind("flowcontainer = {\n" + ind(c(tre, wd[0], tip_tre)) + "\n" + ind(c(buy, wd[1], tip_buy)) + "\n}") + "\n" +
            ind("flowcontainer = {\n" + ind(c(pro, wd[0], tip_pro)) + "\n" + ind(c(net, wd[1], tip_net)) + "\n}") + "\n}")

def adv_line(P):
    """S3 3.10.0: on a change to another level than the card advised (origin 4), what the card said at the time."""
    LOC[P + "adv"] = "#grey Trade Lab advised %s then, predicted Net [%s|0+] a week#!" % (lvl_of(P + "cl"), JV(P + "cn"))
    return tb(P + "adv", vis=AND(EQ(P + "og", 4), GT(P + "cl", "-0.5")))

def slot_block(k):
    P = "tli_s%d_" % k
    LOC[P + "tag"] = chain(P + "tag", [(t, "tli_tag%d" % t) for t in range(7)], "tli_q")
    LOC[P + "lvl"] = "%s → #b %s#! #grey · week [%s|0] of %d#![SelectLocalization(%s, 'tli_law_note', 'tli_empty')]" % (
        lvl_col(P + "o"), lvl_col(P + "n"), JV(P + "wk"), WEEKS, EQ(P + "law", 1))
    LOC[P + "facts"] = "#grey Price [%s|1] → [%s|1], %s [%s|0] → [%s|0]#!" % (
        JV(P + "pb"), JV(P + "pn"), dirword(P + "d"), JV(P + "i0"), JV(P + "imp"))
    LOC[P + "tip_tre"] = ("Money on this good since the change:\\nTariff or subsidy: [%s|0+]\\nCheaper government buying: [%s|0+]" % (JV(P + "T"), JV(P + "Gv")))
    LOC[P + "tip_buy"] = ("Since the change:\\nWhat everyone who buys this good (factories and others, not your treasury) pays less or more: [%s|0+]" % JV(P + "B"))
    LOC[P + "tip_pro"] = ("Since the change:\\nWhat your own producers of this good earn more or less: [%s|0+]" % JV(P + "Pr"))
    LOC[P + "tip_net"] = ("Treasury plus buyers plus producers: the whole country.\\nThis week alone: treasury [%s|0+], buyers [%s|0+], producers [%s|0+], net [%s|0+]." % (
        JV(P + "wt"), JV(P + "wB"), JV(P + "wPr"), JV(P + "wn")))
    LOC[P + "flat"] = "#grey %s did not move, so it cost nothing.#!" % dirword(P + "d", "c")
    LOC[P + "nohist"] = "#grey There was no history before this change, so it cannot be measured.#!"
    full = NOT(OR(EQ(P + "tag", 1), EQ(P + "tag", 5)))
    # S3 3.14.4: Treasury / Buyers / Producers / Net like the advice card (Treasury = tariff line + cheaper government buying; "this week" moved into the Net hover)
    grid = ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n" % full +
            ind(grid4(full,
                      money(P + "st_k", P + "st", "Treasury"), money(P + "sb_k", P + "B", "Buyers"), money(P + "sp_k", P + "Pr", "Producers"),
                      money(P + "sn_k", P + "sn", "#b Net#!"), P + "tip_tre", P + "tip_buy", P + "tip_pro", P + "tip_net")) + "\n" +
            ind(tb(P + "facts")) + "\n}")
    body = "\n".join([header(P, P + "tag"), tb(P + "lvl"), adv_line(P), grid,
                      tb(P + "flat", vis=EQ(P + "tag", 1)), tb(P + "nohist", vis=EQ(P + "tag", 5)), ck_block(P, False), pred_block(P)])
    SLOT_DETAIL[k] = "\n".join([adv_line(P), grid, tb(P + "flat", vis=EQ(P + "tag", 1)), tb(P + "nohist", vis=EQ(P + "tag", 5)), pred_block(P), ck_block(P, False)])
    return card(GT(P + "g", "0.5"), body)
SLOT_DETAIL, HIST_DETAIL = {}, {}

# ---- S3 3.6.0: Trade Lab's prediction next to what really happened (mock-up approved by Raymond before loading) ----
def HASPRED(P):
    return OR(EQ(P + "pk", 1), EQ(P + "pk", 2))
LOC["tli_tilde"] = "~ "
def tilde(P):
    return "[SelectLocalization(%s, 'tli_tilde', 'tli_empty')]" % EQ(P + "pk", 2)
def money_in(key, var):
    """inline money: '@arrow_up! #P @money![x|D]#!' / arrow_down red / grey 0 (same as money(), no label)"""
    neg = "Multiply_CFixedPoint(%s, '(CFixedPoint)-1')" % JV(var)
    LOC[key + "_p"] = "@arrow_up! #P @money![%s|D]#!" % JV(var)
    LOC[key + "_n"] = "@arrow_down! #N @money![%s|D]#!" % neg
    LOC[key + "_z"] = "#grey 0#!"
    return "[SelectLocalization(%s, '%s_p', SelectLocalization(%s, '%s_n', '%s_z'))]" % (GT(var, "0.5"), key, LTq(var, "-0.5"), key, key)
LOC["tli_said"] = "#grey Trade Lab said#!"
LOC["tli_said_rough"] = "#grey Trade Lab said (rough)#!"
LOC["tli_real"] = "#grey Real so far#!"
LOC["tli_row_tre"] = "Treasury"
LOC["tli_row_net"] = "#b Net#!"
LOC["tli_row_imp"] = "Imports"
LOC["tli_np_exp"] = "#grey Trade Lab gives no advice on exports, so there is no prediction to compare.#!"
LOC["tli_np_other"] = "#grey Trade Lab suggested a different level, so there is no prediction to compare.#!"
LOC["tli_np_none"] = "#grey Trade Lab had no advice for this good when you changed it, so there is no prediction to compare.#!"
PW = (100, 198, 190)   # label, Trade Lab said, real so far (sum 488 = card text width)
def pred_block(P):
    LOC[P + "ph"] = "[SelectLocalization(%s, 'tli_said_rough', 'tli_said')]" % EQ(P + "pk", 2)
    LOC[P + "pt_c"] = "%s%s a week, settled" % (tilde(P), money_in(P + "pt_m", P + "pt"))
    LOC[P + "at_c"] = "%s a week" % money_in(P + "at_m", P + "at")
    LOC[P + "pw_c"] = "%s%s a week, settled" % (tilde(P), money_in(P + "pw_m", P + "pw"))
    LOC[P + "an_c"] = "%s a week" % money_in(P + "an_m", P + "an")
    LOC[P + "py_c"] = "%s[%s|0+] (heading)" % (tilde(P), JV(P + "py"))   # S3 3.14.5: shorter (overlapped the real column)
    LOC[P + "ry_c"] = "[Subtract_CFixedPoint(%s, %s)|0+] in [%s|0] weeks" % (JV(P + "imp"), JV(P + "i0"), JV(P + "wk"))
    LOC[P + "np"] = "[SelectLocalization(%s, 'tli_np_exp', SelectLocalization(%s, 'tli_np_other', 'tli_np_none'))]" % (
        EQ(P + "d", 1), EQ(P + "pk", 3))
    def row(a, b, c):
        return "flowcontainer = {\n" + "\n".join(ind(cell(x, wd, fit=True)) for x, wd in zip((a, b, c), PW)) + "\n}"   # S3 3.14.5: fixed widths, shrink, never overlap
    table = ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n" % HASPRED(P) +
             "\n".join(ind(r) for r in (row("tli_empty", P + "ph", "tli_real"), row("tli_row_tre", P + "pt_c", P + "at_c"),
                                         row("tli_row_net", P + "pw_c", P + "an_c"), row("tli_row_imp", P + "py_c", P + "ry_c"))) + "\n}")
    return "\n".join([table, tb(P + "np", vis=NOT(HASPRED(P)))])

# ---- S3 3.7.0: checkpoint table (Raymond 2026-12-05: 6-month check, checkpoints at weeks 4, 9, 13 and 26) ----
# Columns Wk 4 | Wk 9 | Wk 13 | Wk 26 | Now (finished cards: End). A checkpoint is shown when it was reached and frozen
# (cf < X <= wk; cf = weeks tracked before S3 3.7.0, 99 on rows finished before it), otherwise a grey dash.
# Wk 26 is the history row's end values (the slot closes at week 26). Table text is 16 (cards use 19) so five number columns fit 488.
CKW = (170, 56, 56, 62, 88, 56)   # label + 5 columns = 488
# a cell that is still too wide shrinks to fontsize_min 11, then elides (vanilla textbox properties: gui/*.gui "fontsize_min", "elide = right")
CKFS = 16
LOC["tli_dash"] = "#grey –#!"
LOC["tli_ck_h4"] = "#grey Wk 4#!"
LOC["tli_ck_h9"] = "#grey Wk 9#!"
LOC["tli_ck_h13"] = "#grey Wk 13#!"
LOC["tli_ck_h26"] = "#grey Wk 26#!"
LOC["tli_ck_hnow"] = "#grey Now#!"
LOC["tli_ck_hend"] = "#grey End#!"
CK_RD = "%s (vs before)"
LOC["tli_ck_rt"] = "Treasury per week"
LOC["tli_ck_rn"] = "#b Net#! per week"
LOC["tli_ck_rb"] = "Buyers per week"      # S3 3.14.4
LOC["tli_ck_rpr"] = "Producers per week"
LOC["tli_ck_rp"] = "#grey Trade Lab predicted (Net)#!"
LOC["tli_moving"] = "Still moving"
LOC["tli_oc0"] = "no other changes while this was checked"
LOC["tli_oc1"] = "1 other change while this was checked"
LOC["tli_pre37"] = "#grey Measured before the checkpoints existed (13-week result).#!"
LOC["tli_since37"] = " (counted since the update)"
def ck_block(P, hist):
    """S3 3.7.0 checkpoint table + one grey line (settled / still moving, other changes). Hidden when there was no baseline."""
    def reached(X):
        return AND(GT(P + "wk", X - 0.5), LTq(P + "cf", X - 0.5))
    # S3 3.14.4: Buyers / Producers per week. Producers now / end = Net - Treasury - Buyers (per week); BP_NA (rows and checkpoints written before) shows a dash
    pnow = "Subtract_CFixedPoint(Subtract_CFixedPoint(%s, %s), %s)" % (JV(P + "an"), JV(P + "at"), JV(P + "ab"))
    vals = {"d": "[Subtract_CFixedPoint(%s, %s)|0+]" % (JV(P + "imp"), JV(P + "i0")),
            "t": "[%s|0+]" % JV(P + "at"), "n": "[%s|0+]" % JV(P + "an"),
            "b": "[%s|0+]" % JV(P + "ab"), "p": "[%s|0+]" % pnow}
    for r in "dtn":
        LOC[P + "ck_now_" + r] = vals[r]
    for r in "bp":   # now / end column: a dash when the row has no split
        LOC[P + "ck_nowv_" + r] = vals[r]
        LOC[P + "ck_now_" + r] = "[SelectLocalization(%s, 'tli_dash', '%s')]" % (ISNA(P + "ab"), P + "ck_nowv_" + r)
    rows = []
    LOC[P + "ck_rd"] = CK_RD % dirword(P + "d", "c")
    for r, lab in (("d", P + "ck_rd"), ("t", "tli_ck_rt"), ("b", "tli_ck_rb"), ("p", "tli_ck_rpr"), ("n", "tli_ck_rn")):
        cells = [lab]
        for X in CKPTS:
            k = P + ("ck%d%s" if r in "dtn" else "ckx%d%s") % (X, r)   # ckx: the Buyers / Producers cells (P + "ck13p" / "ck26p" are the Trade Lab predicted cells)
            LOC[k + "_v"] = "[%s|0+]" % JV(P + "c%d%s" % (X, r))
            LOC[k] = "[SelectLocalization(%s, '%s_v', 'tli_dash')]" % (AND(reached(X), NOT(ISNA(P + "c%d%s" % (X, r)))) if r in "bp" else reached(X), k)
            cells.append(k)
        if hist:   # week 26 = the end values of a full window
            k = P + ("ck26" if r in "dtn" else "ckx26") + r
            LOC[k] = "[SelectLocalization(%s, '%s', 'tli_dash')]" % (reached(WEEKS), P + "ck_now_" + r)
            cells.append(k)
        else:
            cells.append("tli_dash")
        cells.append(P + "ck_now_" + r)
        rows.append(cells)
    # Trade Lab predicted Net (frozen pw): Wk 13, and Wk 26 marked (est.); empty unless the card was for exactly this level
    LOC[P + "ck13p"] = "[SelectLocalization(%s, '%s', 'tli_empty')]" % (HASPRED(P), P + "ck13p_v")
    LOC[P + "ck13p_v"] = "%s[%s|0+]" % (tilde(P), JV(P + "pw"))
    LOC[P + "ck26p"] = "[SelectLocalization(%s, '%s', 'tli_empty')]" % (HASPRED(P), P + "ck26p_v")
    LOC[P + "ck26p_v"] = "%s[%s|0+] #grey (est.)#!" % (tilde(P), JV(P + "pw"))
    rows.append(["tli_ck_rp", "tli_empty", "tli_empty", P + "ck13p", P + "ck26p", "tli_empty"])
    head = ["tli_empty", "tli_ck_h4", "tli_ck_h9", "tli_ck_h13", "tli_ck_h26", "tli_ck_hend" if hist else "tli_ck_hnow"]
    def ckcell(text, wd, right):
        lines = ["widget = {", "\tsize = { %d 24 }" % wd, "\ttextbox = {", "\t\tsize = { 100% 100% }", "\t\tfontsize = %d" % CKFS,
                 "\t\tfontsize_min = 11", "\t\telide = right", "\t\talign = %s" % ("right|nobaseline" if right else "left|nobaseline"),
                 "\t\ttext = \"%s\"" % text, "\t}", "}"]
        return "\n".join(lines)
    def row(cells):
        return "flowcontainer = {\n" + "\n".join(ind(ckcell(c, wd, i > 0)) for i, (c, wd) in enumerate(zip(cells, CKW))) + "\n}"
    table = ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n" % NOT(EQ(P + "tag", 5)) +
             "\n".join(ind(row(r)) for r in [head] + rows) + "\n}")
    LOC[P + "set_y"] = "Settled: no change in %s for [%s|0] weeks" % (dirword(P + "d"), JV(P + "sw"))
    LOC[P + "ocn"] = "[%s|0] other changes while this was checked" % JV(P + "oc")
    LOC[P + "settle"] = "#grey [SelectLocalization(%s, '%s', 'tli_moving')] · [SelectLocalization(%s, 'tli_oc0', SelectLocalization(%s, 'tli_oc1', '%s'))][SelectLocalization(%s, 'tli_since37', 'tli_empty')]#!" % (
        GT(P + "sw", 7.5), P + "set_y", EQ(P + "oc", 0), EQ(P + "oc", 1), P + "ocn", GT(P + "cf", 0.5))
    lines = [table, tb(P + "settle", vis=AND(NOT(EQ(P + "tag", 5)), LTq(P + "cf", 98.5)))]
    if hist:
        lines.append(tb("tli_pre37", vis=GT(P + "cf", 98.5)))
    return "\n".join(lines)

def hist_block(h):
    P = "tli_h%d_" % h
    LOC[P + "tag"] = chain(P + "tag", [(t, "tli_htag%d" % t) for t in range(7)], "tli_q")
    LOC[P + "end"] = "[%s]" % ("".join("SelectLocalization(%s, 'tli_end%d', " % (EQ(P + "end", e), e) for e in (1, 2, 3, 4, 5, 6, 7)) + "'tli_empty'" + ")" * 7)
    LOC[P + "lvl"] = "%s → #b %s#! #grey · [%s|0] weeks%s#!" % (lvl_col(P + "o"), lvl_col(P + "n"), JV(P + "wk"), LOC[P + "end"])
    LOC[P + "tip"] = ("After [%s|0] weeks. Treasury [%s|0+], industry [%s|0+].\\nPrice [%s|1] → [%s|1], %s [%s|0] → [%s|0]." % (
        JV(P + "wk"), JV(P + "tre"), JV(P + "ind"), JV(P + "pb"), JV(P + "pn"), dirword(P + "d"), JV(P + "i0"), JV(P + "imp")))
    LOC[P + "pline"] = "#grey Net a week: Trade Lab said#! %s%s #grey · real#! %s" % (
        tilde(P), money_in(P + "pw_m", P + "pw"), money_in(P + "an_m", P + "an"))
    # S3 3.14.4 (owner: "in the finished card there are no industry?"): the advice card's 2 x 2 grid, totals over the window and per week
    # (per week = total / weeks: at and ab are stored, Net = an, Producers = Net - Treasury - Buyers). Rows written before I 0.9.0 (buy = BP_NA) have no split:
    # Buyers / Producers are grey dashes and the combined Industry gets its own line.
    pnow = "Subtract_CFixedPoint(Subtract_CFixedPoint(%s, %s), %s)" % (JV(P + "an"), JV(P + "at"), JV(P + "ab"))
    inow = "Subtract_CFixedPoint(%s, %s)" % (JV(P + "an"), JV(P + "at"))
    wk_ = lambda e: " #grey ([%s|0+]/wk)#!" % e
    LOC[P + "tip_gt"] = "Tariff or subsidy plus cheaper government buying, over the whole window."
    LOC[P + "tip_gb"] = "Everyone who buys this good (factories and others, not your treasury): what the price change cost or saved them."
    LOC[P + "tip_gp"] = "Your own producers of this good: what the price change earned or cost them."
    LOC[P + "tip_gn"] = "Treasury plus buyers plus producers: the whole country."
    LOC[P + "tip_gi"] = "Buyers and producers together. This card was written before they were counted separately."
    new_ = grid4(NOT(ISNA(P + "buy")),
                 money(P + "g_t", P + "tre", "Treasury", wk_(JV(P + "at"))), money(P + "g_b", P + "buy", "Buyers", wk_(JV(P + "ab"))),
                 money(P + "g_p", P + "pro", "Producers", wk_(pnow)), money(P + "g_n", P + "net", "#b Net#!", wk_(JV(P + "an"))),
                 P + "tip_gt", P + "tip_gb", P + "tip_gp", P + "tip_gn", wd=(244, 244), fit=True)
    old_ = grid4(ISNA(P + "buy"),
                 money(P + "o_t", P + "tre", "Treasury", wk_(JV(P + "at"))), "tli_buy_na", "tli_pro_na",
                 money(P + "o_n", P + "net", "#b Net#!", wk_(JV(P + "an"))),
                 P + "tip_gt", P + "tip_gi", P + "tip_gi", P + "tip_gn", wd=(244, 244), fit=True)
    ind_old = ("flowcontainer = {\n\tvisible = \"[%s]\"\n" % ISNA(P + "buy") +
               ind(cell(money(P + "o_i", P + "ind", "Buyers and producers together", wk_(inow)), 488, P + "tip_gi", True)) + "\n}")
    LOC[P + "facts"] = "#grey %s [%s|0] → [%s|0] · Price [%s|1] → [%s|1]#!" % (dirword(P + "d", "c"), JV(P + "i0"), JV(P + "imp"), JV(P + "pb"), JV(P + "pn"))
    body = "\n".join([header(P, P + "tag"), tb(P + "lvl"), adv_line(P), new_, old_, ind_old, tb(P + "facts"),
                      tb(P + "pline", vis=HASPRED(P)), ck_block(P, True)])
    HIST_DETAIL[h] = "\n".join([adv_line(P), new_, old_, ind_old, tb(P + "facts"), tb(P + "pline", vis=HASPRED(P)), ck_block(P, True)])
    return card(GT(P + "g", "0.5"), body, P + "tip")

LOC["tli_empty"] = ""
LOC["tli_auto"] = " #grey · Auto#!"   # S3 3.9.0: made by Trade Lab's automatic changes
for _o, _t in ORIGINS.items():   # S3 3.10.0 origin tag after the direction
    LOC["tli_og%d" % _o] = " #grey · %s#!" % _t
LOC["tli_law_note"] = "#grey . A law change reset this level.#!"
LOC["tli_end1"] = ", changed again"
LOC["tli_end2"] = ", cut short"
LOC["tli_end3"] = ", cannot judge: the trade law (or its rates) changed"
LOC["tli_end4"] = ", cannot judge: the market owner changed"
LOC["tli_end5"] = ", cannot judge: no data for this good for two weeks"
LOC["tli_end6"] = ", cannot judge: Trade Lab was off"   # S3 3.14.9
LOC["tli_end7"] = ", cannot judge: the market's trade capacity swung too far"   # S3 3.14.20 market shock
LOC["tli_intro"] = "What really happened after each import or export change, next to what Trade Lab predicted. Checked every week for %d weeks (about 6 months), with checkpoints at weeks %s and %d. Hover a card for details." % (
    WEEKS, ", ".join(str(X) for X in CKPTS), WEEKS)
LOC["tli_none"] = "#grey No changes yet. Change an import or export tariff or subsidy and it shows up here the next week.#!"
LOC["tli_hist_title"] = "#b Finished#!"
_open_any = GT("tli_open_n", "0.5")
_hist_any = GT("tli_h0_g", "0.5")
# S3 3.6.0: the panel body is the "Your changes" tab of Trade Lab (generate.py puts TAB_GUI in a tab section of gui/tl_widgets.gui,
# which also defines @tli_widget_width). Card look unchanged from the standalone I 0.2.1.
# S3 3.10.0 scorecard ("Who did better"): numbers from sc_week, small font, tooltip on every line
SCFS = 16
LOC["tli_sc_tip"] = ("Measured numbers are real: Net per week since each change, averaged per change. Anything marked estimate uses Trade Lab's "
                     "prediction for the path not taken. Trade Lab's predictions tend to be too small because the world reacts, so these estimates "
                     "favour your own calls.")
LOC["tli_sc_h"] = "#b Who did better#! #grey (measured Net per week, average per change)#!"
LOC["tli_sc_t"] = "Trade Lab's calls: [%s|0] · [%s|0+] #grey (Auto [%s|0], Apply [%s|0], set by hand as advised [%s|0], trade-off picks [%s|0])#!" % (
    JV("tli_sct_n"), JV("tli_sct_a"), JV("tli_sc1_c"), JV("tli_sc2_c"), JV("tli_sc3_c"), "Subtract_CFixedPoint(%s, Multiply_CFixedPoint(%s, '(CFixedPoint)-1'))" % (JV("tli_sc6_c"), JV("tli_sc7_c")))   # S3 3.15.0
LOC["tli_sc_y"] = "Your own calls: [%s|0] · [%s|0+] #grey (other level than advised [%s|0], no advice [%s|0])#!" % (
    JV("tli_scy_n"), JV("tli_scy_a"), JV("tli_sc4_c"), JV("tli_sc5_c"))
LOC["tli_sc_f"] = "#grey Finished: Trade Lab's calls [%s|0] good, [%s|0] cost money · yours [%s|0] good, [%s|0] cost money#!" % (
    JV("tli_sct_g"), JV("tli_sct_b"), JV("tli_scy_g"), JV("tli_scy_b"))
LOC["tli_sc_d"] = "Your other-level calls vs what Trade Lab advised then: [%s|0+] a week #grey (estimate, [%s|0] changes)#!" % (JV("tli_sc_dv"), JV("tli_sc_dn"))
# S3 3.14.5: money format, and say what it is: a running total, each week a Go card sat unused adds one week of its Net
LOC["tli_sc_m"] = "Advice left unused: about @money![%s|D] in total since tracking began #grey (each unused week of a card adds one week of its Net: auto held back @money![%s|D], nobody acted @money![%s|D])#!" % (
    JV("tli_ms_t"), JV("tli_ms_h"), JV("tli_ms_n"))
LOC["tli_sc_p1"] = "#grey Trade Lab's predictions delivered [%s|0]%% so far ([%s|0] checks)#!" % (JV("tli_sc_pct"), JV("tli_scf_pn"))
LOC["tli_sc_p0"] = "#grey Trade Lab's predictions: not enough finished checks yet ([%s|0] of 3)#!" % JV("tli_scf_pn")
_SCV = "GetPlayer.MakeScope.Var('tli_sc_init').IsSet"
TAB_GUI_SCORE = ind(card(_SCV, "\n".join([
    tb("tli_sc_h", fs=SCFS, tip="tli_sc_tip"), tb("tli_sc_t", fs=SCFS, tip="tli_sc_tip"), tb("tli_sc_y", fs=SCFS, tip="tli_sc_tip"),
    tb("tli_sc_f", fs=SCFS, tip="tli_sc_tip"), tb("tli_sc_d", fs=SCFS, tip="tli_sc_tip", vis=GT("tli_sc_dn", "0.5")),
    tb("tli_sc_m", fs=SCFS, tip="tli_sc_tip"), tb("tli_sc_p1", fs=SCFS, tip="tli_sc_tip", vis=EQ("tli_sc_pok", 1)),
    tb("tli_sc_p0", fs=SCFS, tip="tli_sc_tip", vis=NOT(EQ("tli_sc_pok", 1)))]), "tli_sc_tip"))
TAB_GUI_INTRO = ind(tb("tli_intro"))   # S3 3.8.0: generate.py puts the automatic-changes line right after it
TAB_GUI = (
    TAB_GUI_INTRO + "\n" +
    ind(tb("tli_none", vis=AND(NOT(_open_any), NOT(_hist_any)))) + "\n" +
    "\tflowcontainer = {\n\t\tdirection = vertical\n\t\tignoreinvisible = yes\n\t\tspacing = 4\n" +
    "\n".join(ind(slot_block(k), 2) for k in range(1, NS + 1)) + "\n\t}\n" +
    "\tflowcontainer = {\n\t\tdirection = vertical\n\t\tignoreinvisible = yes\n\t\tspacing = 4\n\t\tvisible = \"[%s]\"\n\t\tdivider_clean = {}\n" % _hist_any +
    ind(tb("tli_hist_title"), 2) + "\n" +
    "\n".join(ind(hist_block(h), 2) for h in range(NH)) + "\n\t}\n")

# ======================= S3 3.16.0 (I 0.11.0): folded rows on the Automatic and Yours tabs =======================
# One open row at a time: the row button sends chip 100000 + slot (open evaluations) or 100100 + history row to Trade Lab's tl_set_chip;
# tl_settings_apply sets tli_oid to that row's change id (or clears it when it was the open one). A row is open while its id equals tli_oid.
ROW_CHIP_SLOT, ROW_CHIP_HIST = 100000, 100100
def JVV(a, b, fn): return "%s(%s, %s)" % (fn, JV(a), JV(b))
def NEG(n): return "Multiply_CFixedPoint(%s, '(CFixedPoint)-1')" % JV(n)
BADGES = {"auto": ("AUTO", (0.137, 0.255, 0.369), (0.812, 0.894, 1.0)),
          "applied": ("APPLIED", (0.420, 0.325, 0.125), (1.0, 0.945, 0.8)),
          "advised": ("AS ADVISED", (0.353, 0.290, 0.165), (0.953, 0.902, 0.769)),
          "call": ("YOUR CALL", (0.478, 0.243, 0.078), (1.0, 0.886, 0.784)),
          "none": ("NO ADVICE", (0.290, 0.267, 0.212), (0.91, 0.878, 0.8))}
BADGE_OG = {"auto": (1,), "applied": (2, 6, 7), "advised": (3,), "call": (4,), "none": (0, 5)}
BW = 92
def badge(P, which):
    t, bg, fg = BADGES[which]
    vis = EQ(P + "og", BADGE_OG[which][0])
    for o in BADGE_OG[which][1:]:
        vis = OR(vis, EQ(P + "og", o))
    if which == "none":
        vis = OR(vis, NOT("GetPlayer.MakeScope.Var('%sog').IsSet" % P))
    return ("widget = {\n\tvisible = \"[%s]\"\n\tposition = { 0 3 }\n\tsize = { %d 20 }\n\talwaystransparent = yes\n" % (vis, BW) +
            "\ticon = {\n\t\tsize = { 100%% 100%% }\n\t\talwaystransparent = yes\n\t\ttexture = \"gfx/interface/backgrounds/white.dds\"\n\t\tcolor = { %.3f %.3f %.3f 1 }\n\t}\n" % bg +
            "\ttextbox = {\n\t\tsize = { 100%% 100%% }\n\t\talwaystransparent = yes\n\t\talign = center|nobaseline\n\t\tfontsize = 13\n\t\tcolor = { %.3f %.3f %.3f 1 }\n\t\traw_text = \"#b %s#!\"\n\t}\n}" % (fg + (t,)))

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
for _i, _m in enumerate(MONTHS):
    LOC["tli_mon%d" % (_i + 1)] = _m
LOC["tli_before"] = "before the update"
def date_key(P):
    """'Mar 1861' without a thousands separator: the century is text, the rest a small number ([x|0] of 61 or 5)"""
    LOC[P + "y18"] = "%s 18[Subtract_CFixedPoint(%s, '(CFixedPoint)1800')|0]" % (chain(P + "mo", [(m, "tli_mon%d" % m) for m in range(1, 13)], "tli_q"), JV(P + "yr"))
    LOC[P + "y19"] = "%s 19[Subtract_CFixedPoint(%s, '(CFixedPoint)1900')|0]" % (chain(P + "mo", [(m, "tli_mon%d" % m) for m in range(1, 13)], "tli_q"), JV(P + "yr"))
    LOC[P + "y190"] = "%s 190[Subtract_CFixedPoint(%s, '(CFixedPoint)1900')|0]" % (chain(P + "mo", [(m, "tli_mon%d" % m) for m in range(1, 13)], "tli_q"), JV(P + "yr"))
    LOC[P + "date"] = "[SelectLocalization(%s, 'tli_before', SelectLocalization(%s, '%sy18', SelectLocalization(%s, '%sy190', '%sy19')))]" % (
        LTq(P + "yr", "0.5"), LTq(P + "yr", "1899.5"), P, LTq(P + "yr", "1909.5"), P, P)
    return P + "date"

CAUSE_LONG = {0: "Too early: the first check is at week 4.",
              1: "Cannot judge: something outside the change ended or spoiled the check, so it is left out of the record.",
              2: "There was no history before this change, so it cannot be measured.",
              10: "Outside cause: demand for this good moved more than the change explains.",
              11: "Outside cause: home production of this good moved by more than 15%.",
              12: "Outside cause: the other direction of this good changed too, so the effects are mixed.",
              20: "Other goods' traders took the hub space",
              21: "Traders never came; their earnings stayed below what they need",
              22: "Imports moved [%s|1] times more than expected",
              26: "Imports moved [%s|1] times less than expected",
              23: "The price rose and the government paid more",
              24: "Trade could not shrink yet; the game keeps new trade for 8 weeks",
              25: "The good was short, so unmet demand was not counted",
              31: "Unexplained: traders' earnings missed by [%s|1]x",
              32: "Unexplained: imports missed by [%s|1]x",
              33: "Unexplained: the price change missed by [%s|1]x",
              34: "Unexplained: Net missed by [%s|1]x",
              40: "It went as forecast.",
              41: "Worked, but not for the forecast's reason",
              42: "About even: the result is smaller than the small-change floor.",
              44: "No forecast to compare, and it cost money; none of the known causes fits.",
              45: "No forecast to compare; it worked."}
CAUSE_SHORT = {0: "first check at week 4", 1: "cannot judge", 2: "no history", 10: "demand moved", 11: "production moved", 12: "mixed with another change",
               20: "hub space taken", 21: "traders never came", 22: "imports [%s|1]x expected", 26: "imports 1/[%s|1] of expected", 23: "government paid more",
               24: "trade could not shrink yet", 25: "short at the cap", 31: "earnings off, unexplained", 32: "imports off, unexplained",
               33: "price off, unexplained", 34: "Net off, unexplained", 40: "as forecast", 41: "worked, other reason", 42: "about even",
               44: "no forecast", 45: "no forecast"}
FLAG_TXT = {1: "a market shock", 2: "another change on this good", 3: "demand moved", 4: "home production moved", 5: "hub full at the change",
            6: "short at the price cap", 7: "the government buys over a quarter", 8: "trade was still rising (a cut can wait 8 weeks)", 9: "other changes during the check"}
for _f, _t in FLAG_TXT.items():
    LOC["tli_fl%d" % _f] = _t
LOC["tli_dot"] = " · "
def cause_key(P, short):
    tag = "cs" if short else "cl"
    src = CAUSE_SHORT if short else CAUSE_LONG
    for c, t in src.items():
        LOC["%s%s%d" % (P, tag, c)] = (t % JV(P + "cx")) if "%s" in t else t
    return chain(P + "cz", [(c, "%s%s%d" % (P, tag, c)) for c in sorted(src)], "tli_empty")

MARK = {0: "#grey –#!", 1: "@green_checkmark!", 2: "@red_cross!"}
for _k, _t in MARK.items():
    LOC["tli_mk%d" % _k] = _t
def mark(P, k):
    return chain(P + k, [(0, "tli_mk0"), (1, "tli_mk1"), (2, "tli_mk2")], "tli_mk0")
def num_or_dash(key, var, fmt):
    LOC[key + "_v"] = "[%s|%s]" % (JV(var), fmt)
    return "[SelectLocalization(%s, 'tli_dash', '%s_v')]" % (GT(var, FNA - 1), key)

LOC["tli_why_h"] = "#b Why it went this way#!"
LOC["tli_exp1"] = "#grey Taken as Good for the country.#!"
LOC["tli_exp2"] = "#grey Experiment: labelled Probably good when taken.#!"
LOC["tli_cause_h"] = "#b Most likely cause:#!"
LOC["tli_row_tip"] = "Click to open or close this change. One change is open at a time."
LOC["tli_cut"] = " · cut short to make room"
LOC["tli_vd_ab"] = "#grey ABOUT EVEN#!"
LOC["tli_vd_cj"] = "#grey CANNOT JUDGE#!"
LOC["tli_vd_te"] = "#grey TOO EARLY#!"
LOC["tli_vd_gs"] = "@green_checkmark! #P GOOD SO FAR#!"
LOC["tli_vd_gd"] = "@green_checkmark! #P GOOD#!"
LOC["tli_vd_cm"] = "@red_cross! #N COSTS MONEY#!"
LOC["tli_vd_ca"] = "#grey CHANGED AGAIN#!"
FLR = "tl_v2_flr"
def verdict(P, hist):
    """line-1 verdict: Net per week against the small-change floor (the track record's rule), after the cannot-judge / too-early cases"""
    even = AND(JVV(P + "an", FLR, "LessThan_CFixedPoint"), "GreaterThan_CFixedPoint(%s, %s)" % (JV(P + "an"), NEG(FLR)))
    money = "SelectLocalization(%s, 'tli_vd_ab', SelectLocalization(%s, '%s', 'tli_vd_cm'))" % (even, GT(P + "an", 0), "tli_vd_gd" if hist else "tli_vd_gs")
    if hist:
        cj = OR(OR(EQ(P + "cz", 1), EQ(P + "cz", 2)), OR(GT(P + "end", 2.5), OR(EQ(P + "tag", 5), EQ(P + "tag", 6))))
        return "[SelectLocalization(%s, 'tli_vd_cj', SelectLocalization(%s, 'tli_vd_ca', SelectLocalization(%s, 'tli_vd_te', %s)))]" % (
            cj, EQ(P + "end", 1), LTq(P + "wk", 3.5), money)
    cj = OR(OR(EQ(P + "tag", 5), EQ(P + "tag", 6)), GT(P + "sh", 0.5))
    return "[SelectLocalization(%s, 'tli_vd_cj', SelectLocalization(%s, 'tli_vd_te', %s))]" % (cj, LTq(P + "wk", 3.5), money)

def why_steps(P, hist):
    """the five steps of the post-mortem with their marks (FNA = not measured / no forecast: a dash)"""
    o = []
    if hist:
        LOC[P + "s1ok"] = "@green_checkmark! 1. The level stayed at %s" % lvl_col(P + "n")
        LOC[P + "s1ch"] = "@red_cross! 1. The level changed again after [%s|0] weeks" % JV(P + "wk")
        LOC[P + "s1lw"] = "@red_cross! 1. The trade law or the market owner changed"
        LOC[P + "s1"] = "[SelectLocalization(%s, '%ss1ch', SelectLocalization(%s, '%ss1lw', '%ss1ok'))]" % (
            EQ(P + "end", 1), P, OR(EQ(P + "end", 3), EQ(P + "end", 4)), P, P)
    else:
        LOC[P + "s1"] = "@green_checkmark! 1. The level stays at %s" % lvl_col(P + "n")
    LOC[P + "s2"] = "%s 2. Traders' earnings a lot: forecast %s, measured %s #grey (the game keeps trade above 25, grows it above 50)#!" % (
        mark(P, "k2"), num_or_dash(P + "s2a", P + "e1", "0"), num_or_dash(P + "s2b", P + "em", "0"))
    LOC[P + "s3"] = "%s 3. %s: forecast [%s|0+], measured [Subtract_CFixedPoint(%s, %s)|0+]" % (
        mark(P, "k3"), dirword(P + "d", "c"), JV(P + "py"), JV(P + "imp"), JV(P + "i0"))
    LOC[P + "s3n"] = "#grey –#! 3. %s: no forecast, measured [Subtract_CFixedPoint(%s, %s)|0+]" % (dirword(P + "d", "c"), JV(P + "imp"), JV(P + "i0"))
    LOC[P + "s4"] = "%s 4. Home price: forecast %s, measured [Subtract_CFixedPoint(%s, %s)|2+]" % (
        mark(P, "k4"), num_or_dash(P + "s4a", P + "pp", "2+"), JV(P + "pn"), JV(P + "pb"))
    LOC[P + "s5"] = "%s 5. Net a week: forecast [%s|0+], measured [%s|0+]; treasury forecast [%s|0+], measured [%s|0+]" % (
        mark(P, "k5"), JV(P + "pw"), JV(P + "an"), JV(P + "pt"), JV(P + "at"))
    LOC[P + "s5n"] = "#grey –#! 5. Net a week: no forecast, measured [%s|0+]; treasury [%s|0+]" % (JV(P + "an"), JV(P + "at"))
    o.append(tb("tli_why_h", fs=16))
    o.append(tb(P + "s1", fs=16))
    o.append(tb(P + "s2", fs=16))
    o.append(tb(P + "s3", fs=16, vis=NOT(EQ(P + "k3", 0))))
    o.append(tb(P + "s3n", fs=16, vis=EQ(P + "k3", 0)))
    o.append(tb(P + "s4", fs=16))
    o.append(tb(P + "s5", fs=16, vis=NOT(EQ(P + "k5", 0))))
    o.append(tb(P + "s5n", fs=16, vis=EQ(P + "k5", 0)))
    LOC[P + "ctx2"] = " · %s" % chain(P + "f2", [(f, "tli_fl%d" % f) for f in FLAG_TXT], "tli_empty")
    LOC[P + "ctx"] = "#grey Context: %s[SelectLocalization(%s, '%sctx2', 'tli_empty')]#!" % (
        chain(P + "f1", [(f, "tli_fl%d" % f) for f in FLAG_TXT], "tli_empty"), GT(P + "f2", 0.5), P)
    o.append(tb(P + "ctx", fs=16, vis=GT(P + "f1", 0.5)))
    LOC[P + "cause"] = "#b Most likely cause:#! %s" % cause_key(P, False)
    o.append(tb(P + "cause", fs=16))
    return "\n".join(o)

# ======================= S3 3.16.2: clearer change cards (mock-up artboard 4 "Finished2", owner Dec 7 2026) =======================
# Folded row: line 1 badge, good, old -> new level, one outcome tag (coloured box); line 2 date, weeks, Net against the forecast, the forecast
# check (as forecast / a short reason / no forecast / too early; never the outcome again) and Show / Hide (the game font has no triangle glyph).
# Open card: one plain sentence from the data, one per-week table (Forecast | Wk 4 | Wk 9 | Wk 13 | Wk 26 / End / Now), a grey facts line,
# the steps with units, a context line, "Why:". Money: sign, @money! (the game's pound icon), thousands separators; K only on totals >= 100,000.
def EX(e): return e if "(" in e or "." in e else JV(e)
def GTe(e, k): return "GreaterThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (e, k)
def LTe(e, k): return "LessThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (e, k)
def SUB(a, b): return "Subtract_CFixedPoint(%s, %s)" % (a, b)
def NEGe(e): return "Multiply_CFixedPoint(%s, '(CFixedPoint)-1')" % e
def SL(c, a, b): return "SelectLocalization(%s, '%s', '%s')" % (c, a, b)
def SLx(c, a, rest): return "SelectLocalization(%s, '%s', %s)" % (c, a, rest)
def m_sign(key, e, col=True, suf=""):
    """+@money!1,050 / -@money!711 / @money!0 (sign before the pound icon, as vanilla COMPANY_TREND_PROFIT_BELOW_PEAK)"""
    p, n = ("#P ", "#!") if col else ("", "")
    q, r = ("#N ", "#!") if col else ("", "")
    LOC[key + "_p"] = "%s+@money![%s|0]%s%s" % (p, e, suf, n)
    LOC[key + "_n"] = "%s-@money![%s|0]%s%s" % (q, NEGe(e), suf, r)
    LOC[key + "_z"] = "@money!0%s" % suf
    return "[%s]" % SLx(GTe(e, 0.5), key + "_p", SL(LTe(e, -0.5), key + "_n", key + "_z"))
def m_abs(key, e):
    """@money!711 (no sign: the words say which way)"""
    LOC[key + "_p"] = "@money![%s|0]" % e
    LOC[key + "_n"] = "@money![%s|0]" % NEGe(e)
    return "[%s]" % SL(LTe(e, 0), key + "_n", key + "_p")
def m_total(key, e):
    """a total: thousands separators, K from 100,000 (keeps the mock-up's -18,400 in full)"""
    LOC[key + "_p"] = "#P +@money![%s|0]#!" % e
    LOC[key + "_n"] = "#N -@money![%s|0]#!" % NEGe(e)
    LOC[key + "_P"] = "#P +@money![%s|K]#!" % e
    LOC[key + "_N"] = "#N -@money![%s|K]#!" % NEGe(e)
    LOC[key + "_z"] = "@money!0"
    return "[%s]" % SLx(GTe(e, 99999.5), key + "_P", SLx(GTe(e, 0.5), key + "_p", SLx(LTe(e, -99999.5), key + "_N", SL(LTe(e, -0.5), key + "_n", key + "_z"))))
def n_abs(key, e):
    LOC[key + "_p"] = "[%s|0]" % e
    LOC[key + "_n"] = "[%s|0]" % NEGe(e)
    return "[%s]" % SL(LTe(e, 0), key + "_n", key + "_p")

TAGS2 = {"gd": ("GOOD", (0.122, 0.290, 0.165), (0.624, 0.878, 0.627)), "gs": ("GOOD SO FAR", (0.122, 0.290, 0.165), (0.624, 0.878, 0.627)),
         "ab": ("ABOUT EVEN", (0.204, 0.212, 0.231), (0.784, 0.784, 0.784)), "cm": ("COST MONEY", (0.227, 0.149, 0.149), (0.941, 0.627, 0.565)),
         "te": ("TOO EARLY", (0.204, 0.212, 0.231), (0.784, 0.784, 0.784)), "cj": ("CANNOT JUDGE", (0.204, 0.212, 0.231), (0.784, 0.784, 0.784)),
         "ca": ("CHANGED AGAIN", (0.204, 0.212, 0.231), (0.784, 0.784, 0.784))}
TW = 120          # outcome tag box; it ends 6 px inside the row (was a right-anchored textbox that clipped)
TX = 488 - 6 - TW
def outcome_conds(P, hist):
    """the outcome of verdict() as one GUI condition per tag (the same rules)"""
    even = AND(JVV(P + "an", FLR, "LessThan_CFixedPoint"), "GreaterThan_CFixedPoint(%s, %s)" % (JV(P + "an"), NEG(FLR)))
    if hist:
        cj = OR(OR(EQ(P + "cz", 1), EQ(P + "cz", 2)), OR(GT(P + "end", 2.5), OR(EQ(P + "tag", 5), EQ(P + "tag", 6))))
        ca = AND(NOT(cj), EQ(P + "end", 1))
        te = AND(AND(NOT(cj), NOT(EQ(P + "end", 1))), LTq(P + "wk", 3.5))
    else:
        cj = OR(OR(EQ(P + "tag", 5), EQ(P + "tag", 6)), GT(P + "sh", 0.5))
        ca = None
        te = AND(NOT(cj), LTq(P + "wk", 3.5))
    money = AND(NOT(cj), NOT(OR(te, ca) if ca else te))
    c = {"cj": cj, "te": te, "ab": AND(money, even), "gd" if hist else "gs": AND(money, AND(NOT(even), GT(P + "an", 0))),
         "cm": AND(money, AND(NOT(even), NOT(GT(P + "an", 0))))}
    if ca:
        c["ca"] = ca
    return c
def tagbox(vis, which):
    t, bg, fg = TAGS2[which]
    return ("widget = {\n\tvisible = \"[%s]\"\n\tposition = { %d 3 }\n\tsize = { %d 20 }\n\talwaystransparent = yes\n" % (vis, TX, TW) +
            "\ticon = {\n\t\tsize = { 100%% 100%% }\n\t\talwaystransparent = yes\n\t\ttexture = \"gfx/interface/backgrounds/white.dds\"\n\t\tcolor = { %.3f %.3f %.3f 1 }\n\t}\n" % bg +
            "\ttextbox = {\n\t\tsize = { 100%% 100%% }\n\t\talwaystransparent = yes\n\t\talign = center|nobaseline\n\t\tfontsize = 13\n\t\tfontsize_min = 10\n\t\telide = right\n\t\tcolor = { %.3f %.3f %.3f 1 }\n\t\traw_text = \"#b %s#!\"\n\t}\n}" % (fg + (t,)))
def rule_line(w=488):
    return ("widget = {\n\tsize = { %d 1 }\n\ticon = {\n\t\tsize = { 100%% 100%% }\n\t\ttexture = \"gfx/interface/backgrounds/white.dds\"\n"
            "\t\tcolor = { 0.231 0.247 0.278 1 }\n\t}\n}" % w)

LOC["tli_show"] = "#grey Show#!"
LOC["tli_hide"] = "#grey Hide#!"
LOC["tli_fc_early"] = " · #grey too early#!"
LOC["tli_fc_none"] = " · #grey – no forecast#!"
LOC["tli_fc_ok"] = " · @green_checkmark! as forecast"
LOC["tli_fc_small"] = " · @green_checkmark! small, as forecast"
FC_SHORT = {12: "mixed with another change", 20: "hub space taken by other goods", 21: "traders never came", 23: "price rose, the government paid more",
            24: "trade could not shrink yet", 25: "short at the price cap", 31: "traders' earnings off the forecast", 33: "price off the forecast",
            41: "good, but not for the forecast's reason", 22: "%s [%s|1]x the forecast", 26: "%s moved less than forecast", 32: "%s off the forecast"}
VOLC = (20, 22, 26, 32)   # volume causes: with no change forecast, the card says "imports fell, not forecast"
def dv_e(P): return SUB(JV(P + "imp"), JV(P + "i0"))
def nofc_vol(P): return AND(LTq(P + "py", 0.5), GT(P + "py", -0.5))
def fc_check(P):
    """line 2 forecast check: as forecast / a short reason / no forecast / too early; empty for cannot judge and rows from before the update"""
    for c, t in FC_SHORT.items():
        LOC["%sfx%d" % (P, c)] = " · @red_cross! " + ((t % (dirword(P + "d", "c"), JV(P + "cx"))) if c == 22 else (t % dirword(P + "d", "c")) if c in (26, 32) else t)
    LOC[P + "fx10"] = " · @red_cross! [%s]" % SL(GT(P + "cx", 0), "tli_dm_up", "tli_dm_dn")
    LOC[P + "fx11"] = " · @red_cross! [%s]" % SL(GT(P + "cx", 0), "tli_pr_up", "tli_pr_dn")
    LOC[P + "fx34"] = " · @red_cross! missed by %s" % m_abs(P + "fx34m", SUB(JV(P + "an"), JV(P + "pw")))
    LOC[P + "fxnv"] = " · @red_cross! %s [%s], not forecast" % (dirword(P + "d", "c"), SL(GTe(dv_e(P), 0), "tli_w_rose", "tli_w_fell"))
    reasons = "'tli_empty'"
    for c in sorted(FC_SHORT) + [10, 11, 34]:
        k = "%sfx%d" % (P, c)
        if c in VOLC:
            LOC[k + "v"] = "[%s]" % SL(nofc_vol(P), P + "fxnv", k)
            k = k + "v"
        reasons = SLx(EQ(P + "cz", c), k, reasons)
    LOC[P + "fxr"] = "[%s]" % reasons
    cj = OR(EQ(P + "cz", 1), EQ(P + "cz", 2))
    expr = SLx(LTq(P + "wk", 3.5), "tli_fc_early", SLx(OR(cj, EQ(P + "cz", 0)), "tli_empty", SLx(NOT(HASPRED(P)), "tli_fc_none",
           SLx(EQ(P + "cz", 40), "tli_fc_ok", SLx(EQ(P + "cz", 43), "tli_fc_small", "'%sfxr'" % P)))))
    return "[%s]" % expr
LOC["tli_dm_up"] = "demand rose"
LOC["tli_dm_dn"] = "demand fell"
LOC["tli_pr_up"] = "home production rose"
LOC["tli_pr_dn"] = "home production fell"
LOC["tli_w_rose"] = "rose"
LOC["tli_w_fell"] = "fell"

# ---- open card ----
LOC["tli_t_pw"] = "#grey Per week#!"
LOC["tli_t_fc"] = "#grey Forecast#!"
LOC["tli_t_tre"] = "Treasury"
LOC["tli_t_buy"] = "Buyers"
LOC["tli_t_pro"] = "Producers"
LOC["tli_t_net"] = "#b Net#!"
LOC["tli_t_zero"] = "#grey 0#!"
TBW = (88, 80, 80, 80, 80, 80)   # label + 5 columns = 488; cells shrink to 11 then elide (a 7-digit Net "+1,234,567" is ~80 px at 16)
TBFS = 16
def tcell(text, wd, right, bold=False):
    return "\n".join(["widget = {", "\tsize = { %d 24 }" % wd, "\ttextbox = {", "\t\tsize = { 100% 100% }", "\t\tfontsize = %d" % TBFS,
                      "\t\tfontsize_min = 11", "\t\telide = right", "\t\talign = %s" % ("right|nobaseline" if right else "left|nobaseline"),
                      "\t\ttext = \"%s\"" % text, "\t}", "}"])
def trow(cells):
    return "flowcontainer = {\n" + "\n".join(ind(tcell(c, wd, i > 0)) for i, (c, wd) in enumerate(zip(cells, TBW))) + "\n}"
def pnow_e(P): return SUB(SUB(JV(P + "an"), JV(P + "at")), JV(P + "ab"))
def week_table(P, hist):
    def reached(X):
        return AND(GT(P + "wk", X - 0.5), LTq(P + "cf", X - 0.5))
    def v(key, e, cond=None, fmt="0+", bold=False):
        LOC[key + "_v"] = ("#b [%s|%s]#!" if bold else "[%s|%s]") % (e, fmt)
        if cond is None:
            return key + "_v"
        LOC[key] = "[%s]" % SL(cond, key + "_v", "tli_dash")
        return key
    hp = HASPRED(P)
    eqbp = AND(hp, AND(LTe(SUB(JV(P + "pw"), JV(P + "pt")), 0.5), GTe(SUB(JV(P + "pw"), JV(P + "pt")), -0.5)))
    LOC[P + "tfb"] = "[%s]" % SL(eqbp, "tli_t_zero", "tli_dash")
    fc = {"t": v(P + "tft", JV(P + "pt"), hp), "b": P + "tfb", "p": P + "tfb", "n": v(P + "tfn", JV(P + "pw"), hp, bold=True),
          "d": v(P + "tfd", JV(P + "py"), AND(hp, NOT(EQ(P + "og", 6))))}
    last = {"t": JV(P + "at"), "b": JV(P + "ab"), "p": pnow_e(P), "n": JV(P + "an"), "d": dv_e(P)}
    LOC[P + "t_d"] = dirword(P + "d", "c")
    labels = {"t": "tli_t_tre", "b": "tli_t_buy", "p": "tli_t_pro", "n": "tli_t_net", "d": P + "t_d"}
    rows = {}
    for r in "tbpnd":
        cells = [labels[r], fc[r]]
        f = "d" if r == "d" else r
        for X in CKPTS:
            var = P + "c%d%s" % (X, f)
            cond = AND(reached(X), NOT(ISNA(var))) if r in "bp" else reached(X)
            cells.append(v(P + "tc%d%s" % (X, r), JV(var), cond, bold=(r == "n")))
        lc = NOT(ISNA(P + "ab")) if r in "bp" else None
        cells.append(v(P + "tl" + r, last[r], lc, bold=(r == "n")))
        rows[r] = cells
    if hist:
        LOC[P + "t_last"] = "[%s]" % SL(GT(P + "wk", WEEKS - 0.5), "tli_ck_h26", "tli_ck_hend")
        lasth = P + "t_last"
    else:
        lasth = "tli_ck_hnow"
    head = ["tli_t_pw", "tli_t_fc", "tli_ck_h4", "tli_ck_h9", "tli_ck_h13", lasth]
    body = [trow(head), trow(rows["t"]), trow(rows["b"]), trow(rows["p"]), rule_line(), trow(rows["n"]), trow(rows["d"])]
    return ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n" % NOT(EQ(P + "tag", 5)) + "\n".join(ind(b_) for b_ in body) + "\n}")

def sentence(P):
    """B1: 'The treasury saved X/wk, as forecast. But imports fell by 57 when no change was expected, so buyers paid Y/wk more and producers
    earned Z/wk more. The country lost W/wk.' Templates chosen by the data and the volume step."""
    hp = HASPRED(P)
    at, pt, an, ab = JV(P + "at"), JV(P + "pt"), JV(P + "an"), JV(P + "ab")
    LOC[P + "s_t1"] = "The treasury saved %s/wk" % m_abs(P + "s_ta", at)
    LOC[P + "s_t2"] = "The treasury paid %s/wk" % m_abs(P + "s_tb", at)
    LOC["tli_s_t3"] = "The treasury did not change"
    LOC[P + "s_t"] = "[%s]" % SLx(GTe(at, 0.5), P + "s_t1", SL(LTe(at, -0.5), P + "s_t2", "tli_s_t3"))
    d = SUB(at, pt)
    within = AND("LessThan_CFixedPoint(%s, %s)" % (d, JV(FLR)), "GreaterThan_CFixedPoint(%s, %s)" % (d, NEG(FLR)))
    LOC["tli_s_asfc"] = ", as forecast. "
    LOC[P + "s_tfc"] = " (forecast %s/wk). " % m_sign(P + "s_tfm", pt, col=False)
    LOC["tli_s_dot"] = ". "
    LOC[P + "s_tf"] = "[%s]" % SLx(NOT(hp), "tli_s_dot", SL(within, "tli_s_asfc", P + "s_tfc"))
    # volume clause
    dv = dv_e(P)
    LOC[P + "s_v0"] = "%s" % dirword(P + "d", "c")
    LOC[P + "s_vb"] = "But %s" % dirword(P + "d")
    LOC[P + "s_vw"] = "[%s]" % SL(AND(hp, EQ(P + "k3", 2)), P + "s_vb", P + "s_v0")
    LOC[P + "s_vr"] = " rose by %s" % n_abs(P + "s_vrn", dv)
    LOC[P + "s_vf"] = " fell by %s" % n_abs(P + "s_vfn", dv)
    LOC["tli_s_vn"] = " did not move"
    LOC[P + "s_vm"] = "[%s]" % SLx(GTe(dv, 0.5), P + "s_vr", SL(LTe(dv, -0.5), P + "s_vf", "tli_s_vn"))
    LOC["tli_s_nofc"] = " when no change was expected"
    LOC[P + "s_vfc"] = " (forecast [%s|0+])" % JV(P + "py")
    vfc_ok = AND(hp, NOT(EQ(P + "og", 6)))
    LOC[P + "s_vx"] = "[%s]" % SLx(NOT(vfc_ok), "tli_empty", SL(nofc_vol(P), "tli_s_nofc", P + "s_vfc"))
    # buyers / producers
    pe = pnow_e(P)
    LOC[P + "s_b1"] = "buyers paid %s/wk more" % m_abs(P + "s_b1m", ab)
    LOC[P + "s_b2"] = "buyers saved %s/wk" % m_abs(P + "s_b2m", ab)
    LOC[P + "s_p1"] = "producers earned %s/wk more" % m_abs(P + "s_p1m", pe)
    LOC[P + "s_p2"] = "producers earned %s/wk less" % m_abs(P + "s_p2m", pe)
    bz = AND(LTe(ab, 0.5), GTe(ab, -0.5))
    pz = AND(LTe(pe, 0.5), GTe(pe, -0.5))
    LOC[P + "s_b"] = "[%s]" % SL(LTe(ab, -0.5), P + "s_b1", P + "s_b2")
    LOC[P + "s_p"] = "[%s]" % SL(GTe(pe, 0.5), P + "s_p1", P + "s_p2")
    moved = OR(GTe(dv, 0.5), LTe(dv, -0.5))
    LOC["tli_s_so"] = ", so "
    LOC["tli_s_but"] = ", but "
    LOC[P + "s_cn"] = "[%s]" % SL(moved, "tli_s_so", "tli_s_but")
    LOC[P + "s_bp"] = "%s%s and %s. " % (LOC[P + "s_cn"], LOC[P + "s_b"], LOC[P + "s_p"])
    LOC[P + "s_bo"] = "%s%s. " % (LOC[P + "s_cn"], LOC[P + "s_b"])
    LOC[P + "s_po"] = "%s%s. " % (LOC[P + "s_cn"], LOC[P + "s_p"])
    LOC[P + "s_bpx"] = "[%s]" % SLx(ISNA(P + "ab"), "tli_s_dot", SLx(AND(NOT(bz), NOT(pz)), P + "s_bp", SLx(NOT(bz), P + "s_bo", SL(NOT(pz), P + "s_po", "tli_s_dot"))))
    LOC[P + "s_n1"] = "The country gained %s/wk." % m_abs(P + "s_n1m", an)
    LOC[P + "s_n2"] = "The country lost %s/wk." % m_abs(P + "s_n2m", an)
    LOC["tli_s_n3"] = "The country came out even."
    LOC[P + "s_n"] = "[%s]" % SLx(GTe(an, 0.5), P + "s_n1", SL(LTe(an, -0.5), P + "s_n2", "tli_s_n3"))
    LOC[P + "sent"] = "%s%s%s%s%s%s%s" % (LOC[P + "s_t"], LOC[P + "s_tf"], LOC[P + "s_vw"], LOC[P + "s_vm"], LOC[P + "s_vx"], LOC[P + "s_bpx"], LOC[P + "s_n"])
    return tb(P + "sent", fs=17, vis=NOT(EQ(P + "tag", 5)))

def facts_line(P, hist):
    tot = JV(P + ("net" if hist else "sn"))
    LOC[P + "fl2"] = "#grey %s [%s|0] → [%s|0] · price @money![%s|1] → @money![%s|1] · total over [%s|0] weeks: Net#! %s" % (
        dirword(P + "d", "c"), JV(P + "i0"), JV(P + "imp"), JV(P + "pb"), JV(P + "pn"), JV(P + "wk"), m_total(P + "fl2t", tot))
    return tb(P + "fl2", fs=15, vis=NOT(EQ(P + "tag", 5)))

LOC["tli_st_h"] = "#grey What happened, step by step#!"
LOC["tli_e_lo"] = "Under 25, so traders leave."
LOC["tli_e_mid"] = "Between 25 and 50: trade stays but does not grow."
LOC["tli_e_hi"] = "Over 50, so traders can add more."
LOC["tli_nofc"] = "no forecast"
LOC["tli_nochg"] = "forecast no change"
def steps2(P, hist):
    o = [tb("tli_st_h", fs=15)]
    if hist:
        LOC[P + "z1ok"] = "@green_checkmark! Level stayed at %s" % lvl_col(P + "n")
        LOC[P + "z1ch"] = "@red_cross! Level changed again after [%s|0] weeks" % JV(P + "wk")
        LOC[P + "z1lw"] = "@red_cross! The trade law or the market owner changed"
        LOC[P + "z1"] = "[SelectLocalization(%s, '%sz1ch', SelectLocalization(%s, '%sz1lw', '%sz1ok'))]" % (
            EQ(P + "end", 1), P, OR(EQ(P + "end", 3), EQ(P + "end", 4)), P, P)
    else:
        LOC[P + "z1"] = "@green_checkmark! Level stays at %s" % lvl_col(P + "n")
    o.append(tb(P + "z1", fs=16))
    # earnings
    em, e1 = JV(P + "em"), JV(P + "e1")
    LOC[P + "z2f"] = " (forecast [%s|0])" % e1
    LOC[P + "z2fx"] = "[%s]" % SL(GT(P + "e1", FNA - 1), "tli_empty", P + "z2f")
    LOC[P + "z2z"] = "[%s]" % SLx(LTq(P + "em", 25), "tli_e_lo", SL(LTq(P + "em", 50), "tli_e_mid", "tli_e_hi"))
    LOC[P + "z2"] = "%s Traders' earnings: [%s|0] per lot%s. %s" % (mark(P, "k2"), em, LOC[P + "z2fx"], LOC[P + "z2z"])
    LOC[P + "z2n"] = "#grey –#! Traders' earnings: not measured yet"
    o.append(tb(P + "z2", fs=16, vis=NOT(GT(P + "em", FNA - 1))))
    o.append(tb(P + "z2n", fs=16, vis=GT(P + "em", FNA - 1)))
    # volume
    LOC[P + "z3f"] = "forecast [%s|0+]" % JV(P + "py")
    LOC[P + "z3fx"] = "[%s]" % SLx(OR(NOT(HASPRED(P)), EQ(P + "og", 6)), "tli_nofc", SL(nofc_vol(P), "tli_nochg", P + "z3f"))
    LOC[P + "z3"] = "%s %s: [%s|0+] (%s)" % (mark(P, "k3"), dirword(P + "d", "c"), dv_e(P), LOC[P + "z3fx"])
    o.append(tb(P + "z3", fs=16))
    # home price in %
    pb = JV(P + "pb")
    LOC[P + "z4m"] = "[Divide_CFixedPoint(%s, %s)|%%1+]" % (SUB(JV(P + "pn"), pb), pb)
    LOC[P + "z4p"] = "forecast [Divide_CFixedPoint(%s, %s)|%%1+]" % (JV(P + "pp"), pb)
    LOC[P + "z4fx"] = "[%s]" % SLx(GT(P + "pp", FNA - 1), "tli_nofc", SL(AND(LTq(P + "pp", 0.005), GT(P + "pp", -0.005)), "tli_nochg", P + "z4p"))
    LOC[P + "z4"] = "%s Home price: [%s] (%s)" % (mark(P, "k4"), SL(GT(P + "pb", 0.001), P + "z4m", "tli_dash"), LOC[P + "z4fx"])
    o.append(tb(P + "z4", fs=16))
    # money
    LOC[P + "z5"] = "%s Net: %s/wk (forecast %s/wk)" % (mark(P, "k5"), m_sign(P + "z5a", JV(P + "an")), m_sign(P + "z5b", JV(P + "pw")))
    LOC[P + "z5n"] = "#grey –#! Net: %s/wk (no forecast)" % m_sign(P + "z5c", JV(P + "an"))
    o.append(tb(P + "z5", fs=16, vis=HASPRED(P)))
    o.append(tb(P + "z5n", fs=16, vis=NOT(HASPRED(P))))
    return "\n".join(o)

ORIGIN_CTX = {0: "Made before origins were recorded", 1: "Automatic", 2: "You pressed Apply", 3: "Set by hand as advised", 4: "Your call: another level than advised", 5: "No advice for it",
              6: "Trade-off, treasury pick", 7: "Trade-off, country pick"}
for _o, _t in ORIGIN_CTX.items():
    LOC["tli_oc_og%d" % _o] = _t
LOC["tli_oc_au1"] = "Taken as Good"
LOC["tli_oc_au2"] = "Experiment (Probably good)"
FLAG_TXT[5] = "hub full at the change"
FLAG_TXT[6] = "short at the price cap at the change"
FLAG_TXT[8] = "trade was still rising at the change (a cut can wait 8 weeks)"
FLAG_TXT[10] = "price reached the cap after the change"
for _f, _t in FLAG_TXT.items():
    LOC["tli_fl%d" % _f] = _t
LOC["tli_oc_one"] = " · 1 other change during the check"
LOC["tli_cut2"] = " · cut short to make room"
def context2(P, hist):
    fl = lambda k: chain(P + k, [(f, "tli_fl%d" % f) for f in FLAG_TXT], "tli_empty")
    LOC[P + "x_f2"] = " · %s" % fl("f2")
    LOC[P + "x_f"] = "%s[%s] · " % (fl("f1"), SL(GT(P + "f2", 0.5), P + "x_f2", "tli_empty"))
    who = chain(P + "og", [(o, "tli_oc_og%d" % o) for o in sorted(ORIGIN_CTX)], "tli_empty")
    LOC[P + "x_who"] = "[%s]" % SLx(EQ(P + "au", 1), "tli_oc_au1", SL(EQ(P + "au", 2), "tli_oc_au2", P + "x_whoo"))
    LOC[P + "x_whoo"] = who
    LOC[P + "x_sw"] = " · settled for [%s|0] weeks" % JV(P + "sw")
    LOC[P + "x_ocn"] = " · [%s|0] other changes during the check" % JV(P + "oc")
    tail = "[%s][%s]" % (SL(GT(P + "sw", 7.5), P + "x_sw", "tli_empty"), SLx(EQ(P + "oc", 1), "tli_oc_one", SL(GT(P + "oc", 1.5), P + "x_ocn", "tli_empty")))
    if hist:
        tail += "[%s]" % SL(EQ(P + "end", 2), "tli_cut2", "tli_empty")
    LOC[P + "ctx3"] = "#grey Context: [%s]%s%s#!" % (SL(GT(P + "f1", 0.5), P + "x_f", "tli_empty"), LOC[P + "x_who"], tail)
    return tb(P + "ctx3", fs=15)

CAUSE_LONG[10] = "Outside cause: demand for this good moved more than the change explains."
CAUSE_LONG[42] = "About even, and there was no forecast to compare."
CAUSE_LONG[43] = "Small, as forecast: the forecast and the result are both under the small-change floor."
CAUSE_SHORT[42] = "about even, no forecast"
CAUSE_SHORT[43] = "small, as forecast"
def why2(P):
    LOC[P + "w10u"] = "Outside cause: demand for this good rose by [%s|%%0], more than the change explains." % JV(P + "cx")
    LOC[P + "w10d"] = "Outside cause: demand for this good fell by [%s|%%0], more than the change explains." % NEG(P + "cx")
    LOC[P + "w11u"] = "Outside cause: home production of this good rose by [%s|%%0]." % JV(P + "cx")
    LOC[P + "w11d"] = "Outside cause: home production of this good fell by [%s|%%0]." % NEG(P + "cx")
    LOC[P + "wnv"] = "%s [%s] by %s though the forecast expected no change." % (dirword(P + "d", "c"), SL(GTe(dv_e(P), 0), "tli_w_rose", "tli_w_fell"), n_abs(P + "wnvn", dv_e(P)))
    base = cause_key(P, False)   # sets P + cl<c>
    for c in VOLC:
        LOC["%scl%dv" % (P, c)] = "[%s]" % SL(nofc_vol(P), P + "wnv", "%scl%d" % (P, c))
    LOC["%scl10v" % P] = "[%s]" % SLx(GT(P + "cx", 0.001), P + "w10u", SL(LT_(P + "cx", -0.001), P + "w10d", "%scl10" % P))
    LOC["%scl11v" % P] = "[%s]" % SLx(GT(P + "cx", 0.001), P + "w11u", SL(LT_(P + "cx", -0.001), P + "w11d", "%scl11" % P))
    keys = [(c, "%scl%d%s" % (P, c, "v" if c in VOLC + (10, 11) else "")) for c in sorted(CAUSE_LONG)]
    LOC[P + "why2"] = "#b Why:#! %s" % chain(P + "cz", keys, "tli_empty")
    return tb(P + "why2", fs=16)
def LT_(n, k): return LTq(n, k)

def open_card(P, hist, auto_tab):
    LOC[P + "nohist2"] = "#grey There was no history before this change, so it cannot be measured.#!"
    parts = [sentence(P), week_table(P, hist), facts_line(P, hist), tb(P + "nohist2", vis=EQ(P + "tag", 5)), adv_line(P),
             steps2(P, hist), context2(P, hist)]
    if hist:
        parts.append(tb("tli_pre37", vis=GT(P + "cf", 98.5)))
    parts.append(why2(P))
    return "\n".join(parts)

def row_card(P, chipk, hist, detail, vis, auto_tab):
    """a folded change (S3 3.16.2 layout): line 1 badge, good, levels, outcome tag; line 2 date, weeks, Net vs forecast, forecast check, Show / Hide.
    Opened in place while its id is tli_oid."""
    wkl = ("[%s|0] weeks" % JV(P + "wk")) if hist else ("week [%s|0] of %d" % (JV(P + "wk"), WEEKS))
    LOC[P + "l1"] = "#b %s#! %s  %s → #b %s#!" % (name_of(P + "g"), dirword(P + "d", "col"), lvl_col(P + "o"), lvl_col(P + "n"))
    LOC[P + "fcs"] = ", forecast %s" % m_sign(P + "fcm", JV(P + "pw"))
    LOC[P + "l2"] = "#grey %s · %s · Net#! %s#grey /wk#![SelectLocalization(%s, '%sfcs', 'tli_empty')]%s" % (
        LOC[date_key(P)], wkl, m_sign(P + "l2n", JV(P + "an")), HASPRED(P), P, fc_check(P))
    opened = AND(GT(P + "id", 0.5), JVV(P + "id", "tli_oid", "EqualTo_CFixedPoint"))
    LOC[P + "sh"] = "[%s]" % SL(opened, "tli_hide", "tli_show")
    badges = [badge(P, "auto")] if auto_tab else [badge(P, b_) for b_ in ("applied", "advised", "call", "none")]
    tags = [tagbox(c, k) for k, c in outcome_conds(P, hist).items()]
    btn = ("button = {\n\tsize = { 488 52 }\n\tusing = default_button_action\n\ttooltip = \"tli_row_tip\"\n" +
           "\tonclick = \"[GetScriptedGui('tl_set_chip').Execute(GuiScope.SetRoot(GetPlayer.MakeScope).AddScope('k', MakeScopeValue('(CFixedPoint)%d')).End)]\"\n" % chipk +
           "\n".join(ind(b_) for b_ in badges + tags) + "\n" +
           ind("textbox = {\n\tposition = { %d 0 }\n\tsize = { %d 26 }\n\talwaystransparent = yes\n\tfontsize = 18\n\tfontsize_min = 12\n\telide = right\n\talign = left|nobaseline\n\ttext = \"%sl1\"\n}" % (BW + 6, TX - BW - 6 - 6, P)) + "\n" +
           ind("textbox = {\n\tposition = { 6 26 }\n\tsize = { %d 24 }\n\talwaystransparent = yes\n\tfontsize = 15\n\tfontsize_min = 11\n\telide = right\n\talign = left|nobaseline\n\ttext = \"%sl2\"\n}" % (488 - 6 - 46 - 6, P)) + "\n" +
           ind("textbox = {\n\tposition = { %d 26 }\n\tsize = { 46 24 }\n\talwaystransparent = yes\n\tfontsize = 15\n\talign = right|nobaseline\n\ttext = \"%ssh\"\n}" % (488 - 6 - 46, P)) + "\n}")
    det = ("flowcontainer = {\n\tvisible = \"[%s]\"\n\tdirection = vertical\n\tignoreinvisible = yes\n\tspacing = 3\n" % opened +
           ind(open_card(P, hist, auto_tab)) + "\n}")
    return card(vis, btn + "\n" + det)

LOC["tli_meas_h"] = "#b Being measured ([%s|0])#!"
LOC["tli_meas_ha"] = "#b Being measured ([%s|0])#!" % JV("tli_open_a")
LOC["tli_meas_hy"] = "#b Being measured ([%s|0])#!" % JV("tli_open_y")
LOC["tli_fin_h"] = "#b Finished#! #grey · newest first#!"
LOC["tli_none_a"] = "#grey No automatic changes yet. Turn automatic changes on in Settings, or wait for the next weekly check.#!"
LOC["tli_none_y"] = "#grey None of your own changes yet. Change an import or export tariff or subsidy (or press Apply) and it shows up here the next week.#!"
def tab_rows(auto_tab):
    gi = 0 if auto_tab else 1
    isA = lambda P: "And(%s, %s)" % ("GetPlayer.MakeScope.Var('%sog').IsSet" % P, EQ(P + "og", 1))
    slots = []
    for k in range(1, NS + 1):
        P = "tli_s%d_" % k
        own = isA(P) if auto_tab else NOT(isA(P))
        slots.append(row_card(P, ROW_CHIP_SLOT + k, False, SLOT_DETAIL[k], AND(GT(P + "g", "0.5"), own), auto_tab))
    rows = [row_card("tli_h%d_" % h, ROW_CHIP_HIST + h, True, HIST_DETAIL[h], GT("tli_h%d_g" % h, "0.5"), auto_tab) for h in grp_rows(gi)]
    anyh = GT("tli_h%d_g" % grp_rows(gi)[0], "0.5")
    openn = "tli_open_a" if auto_tab else "tli_open_y"
    return ("\t" + tb("tli_none_a" if auto_tab else "tli_none_y", vis=AND(NOT(GT(openn, 0.5)), NOT(anyh))).replace("\n", "\n\t") + "\n" +
            "\tflowcontainer = {\n\t\tdirection = vertical\n\t\tignoreinvisible = yes\n\t\tspacing = 4\n\t\tvisible = \"[%s]\"\n" % GT(openn, 0.5) +
            ind(tb("tli_meas_ha" if auto_tab else "tli_meas_hy"), 2) + "\n" + "\n".join(ind(x, 2) for x in slots) + "\n\t}\n" +
            "\tflowcontainer = {\n\t\tdirection = vertical\n\t\tignoreinvisible = yes\n\t\tspacing = 4\n\t\tvisible = \"[%s]\"\n\t\tdivider_clean = {}\n" % anyh +
            ind(tb("tli_fin_h"), 2) + "\n" + "\n".join(ind(x, 2) for x in rows) + "\n\t}\n")
TAB_GUI_AUTO = tab_rows(True)
TAB_GUI_YOURS = tab_rows(False)

files["localization/english/tli_l_english.yml"] = "\n".join([
    "l_english:",
    ' je_tli_changes:0 "Your trade changes"',
    ' je_tli_changes_reason:0 "Measures what each import or export tariff or subsidy change really did to your treasury and industry. Build %s."' % BUILD,
] + [' %s:0 "%s"' % (k, v.replace('"', '\\"')) for k, v in LOC.items()]) + "\n"
