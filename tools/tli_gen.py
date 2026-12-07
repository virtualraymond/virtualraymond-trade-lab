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
BUILD = "I 0.10.0"   # tracker version in the tli WEEK line; the Trade Lab build stamp is BUILD in generate.py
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
NS = 12             # open slots
NH = 24             # history rows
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

def eff_hist_push():
    """tli_hist_push: in tli_x_* (a loaded slot) and var:tli_end; shift history down one row, write row 0, free the slot (var:tli_k)."""
    w = Out()
    w.o("tli_hist_push")
    # S3 3.14.20: a shocked slot that would end normally (0 full, 1 changed again, 2 cut short) ends "cannot judge: market shock" (end 7, tag 6)
    w.iff("var:tli_end <= 2 has_variable = tli_x_sh var:tli_x_sh >= 1")
    w.l(sv("tli_end", 7))
    w.l(sv("tli_x_tag", 6))
    w.c()
    for h in range(NH - 1, 0, -1):
        w.iff("has_variable = tli_h%d_g" % (h - 1))
        for f in HISTF:
            w.l(sv("tli_h%d_%s" % (h, f), "var:tli_h%d_%s" % (h - 1, f)))
        w.c()
    for f in ("g", "o", "n", "wk", "tag", "i0", "imp", "pb", "pn", "d") + PREDF:
        w.l(sv("tli_h0_" + f, "var:tli_x_" + f))
    w.l(sv("tli_h0_tre", "var:tli_x_T"))
    w.l(cv("tli_h0_tre", "var:tli_x_Gv"))
    w.l(sv("tli_h0_ind", "var:tli_x_B"))
    w.l(cv("tli_h0_ind", "var:tli_x_Pr"))
    w.l(sv("tli_h0_buy", "var:tli_x_B"))   # S3 3.14.4: industry split (ind stays B + Pr)
    w.l(sv("tli_h0_pro", "var:tli_x_Pr"))
    w.l(sv("tli_h0_net", "var:tli_h0_tre"))
    w.l(cv("tli_h0_net", "var:tli_h0_ind"))
    w.l(sv("tli_h0_an", "var:tli_x_an"))
    w.l(sv("tli_h0_at", "var:tli_x_at"))
    for f in EXTF:
        w.l(sv("tli_h0_" + f, "var:tli_x_" + f))
    w.l(sv("tli_h0_end", "var:tli_end"))
    # final tag at 13 weeks drops "so far" (GUI reads end = 0 and tag 2 as GOOD)
    w.l('debug_log = "tli HIST %s d=%s g=%s o=%s n=%s wk=%s tre=%s ind=%s buy=%s pro=%s net=%s tag=%s end=%s i0=%s v=%s pk=%s pt=%s pw=%s py=%s at=%s an=%s ab=%s %s sw=%s oc=%s cf=%s au=%s og=%s cl=%s cn=%s' % (
        D, V("tli_h0_d", "|0"), V("tli_h0_g", "|0"), V("tli_h0_o", "|0"), V("tli_h0_n", "|0"), V("tli_h0_wk", "|0"),
        V("tli_h0_tre", "|2"), V("tli_h0_ind", "|2"), V("tli_h0_buy", "|2"), V("tli_h0_pro", "|2"), V("tli_h0_net", "|2"), V("tli_h0_tag", "|0"), V("tli_h0_end", "|0"),
        V("tli_h0_i0", "|1"), V("tli_h0_imp", "|1"), V("tli_h0_pk", "|0"), V("tli_h0_pt", "|2"), V("tli_h0_pw", "|2"), V("tli_h0_py", "|1"),
        V("tli_h0_at", "|2"), V("tli_h0_an", "|2"), V("tli_h0_ab", "|2"),
        " ".join("%s=%s" % (f, V("tli_h0_" + f, "|1" if f.endswith("d") else "|2")) for f in CKF + CKFB),
        V("tli_h0_sw", "|0"), V("tli_h0_oc", "|0"), V("tli_h0_cf", "|0"), V("tli_h0_au", "|0"), V("tli_h0_og", "|0"), V("tli_h0_cl", "|0"), V("tli_h0_cn", "|2"))
        + ' sh=%s c0=%s cmn=%s cmx=%s"' % (V("tli_x_sh", "|0"), V("tli_x_c0", "|0"), V("tli_x_cmn", "|0"), V("tli_x_cmx", "|0")))   # S3 3.14.20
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
    """tli_open: in var:tli_gi (good index of the new decision), tli_dd direction, tli_o/tli_n levels, baseline scratch tli_b_*; picks a slot into var:tli_k."""
    w = Out()
    w.o("tli_open")
    w.l(sv("tli_k", 0))
    for k in range(1, NS + 1):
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
    # all busy: cut short the slot tracked longest (ties: lowest slot number)
    w.l(sv("tli_best", -1))
    for k in range(1, NS + 1):
        w.iff("var:tli_s%d_wk > var:tli_best" % k)
        w.l(sv("tli_best", "var:tli_s%d_wk" % k))
        w.l(sv("tli_k", k))
        w.c()
    w.l(sv("tli_kn", "var:tli_k"))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_end", 2))
    w.l("tli_hist_push = yes")
    w.l(sv("tli_k", "var:tli_kn"))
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
    # ---- weekly update of this good's open slot in this direction (I 0.6.2: only with a readable level; line 0 would read as a lost tariff)
    w.o("if")
    w.l("limit = { var:%s > 0 var:%s >= 0 }" % (SL, X["lv"]))
    w.l(sv("tli_k", "var:%s" % SL))
    w.l("tli_slot_load = yes")
    w.l(sv("tli_vol", "var:" + X["vol"]))
    w.l(sv("tli_ln", "var:" + X["line"]))
    w.l(sv("tli_rt", "var:" + X["rate"]))
    w.l("tli_calc = yes")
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
    for k in range(1, NS + 1):
        w.iff("has_variable = tli_s%d_g var:tli_s%d_g > 0" % (k, k))
        w.l(cv("tli_open_n", 1))
        w.c()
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

FX_BODY = {"tli_fx01": eff_fx01()}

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
    return card(GT(P + "g", "0.5"), body)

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

files["localization/english/tli_l_english.yml"] = "\n".join([
    "l_english:",
    ' je_tli_changes:0 "Your trade changes"',
    ' je_tli_changes_reason:0 "Measures what each import or export tariff or subsidy change really did to your treasury and industry. Build %s."' % BUILD,
] + [' %s:0 "%s"' % (k, v.replace('"', '\\"')) for k, v in LOC.items()]) + "\n"
