#!/usr/bin/env python3
"""Trade Lab generator (Stage 1). The only hand-written source for mod files.
Writes every generated file in place, only when its content changed.

Usage: python tools\\generate.py [--target DIR] [--prod] [--game GAMEDIR] [--only PREFIX]
  --target DIR   output root (default: repo root containing tools/)
  --prod         drop every line containing `debug_log` from generated .txt/.gui files
  --game DIR     installed game's `game` folder (read-only reference)
  --only PREFIX  only write files whose relative path starts with PREFIX
"""
import os, re, sys, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_eval_ir as EV      # Stage 2 step 1: evaluator IR (emitted as script here, simulated by tl_eval_sim.py)
import tl_eval_sim as SIM    # case -> scratch mapping and SELF log fields shared with the offline simulator/checker

BUILD = "S3 3.16.4 11:02"
LOGFULL_AUTO = False   # S3 3.14.17 turned on, 3.14.18 off after the thread check (see gen_week)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_GAME = r"C:\Program Files (x86)\Steam\steamapps\common\Victoria 3\game"

_a = sys.argv[1:]
def _opt(name, has_val=True):
    if name in _a:
        i = _a.index(name)
        if has_val:
            v = _a[i + 1]
            del _a[i:i + 2]
            return v
        del _a[i]
        return True
    return None
TARGET = _opt("--target") or REPO
PROD = bool(_opt("--prod", False))
GAME = _opt("--game") or DEFAULT_GAME
ONLY = _opt("--only")
if _a:
    sys.exit("unknown arguments: %s" % _a)

BOM = "\ufeff"
D = "[TimeKeeper.GetCurrentDate.GetString]"
LEVELS = ["max_tariffs", "high_tariffs", "low_tariffs", "no_tariffs_or_subventions",
          "low_subventions", "high_subventions", "max_subventions"]
SUFFIX = ["Max", "High", "Low", "None", "SubventionsLow", "SubventionsHigh", "SubventionsMax"]
LAWS = "law_mercantilism law_protectionism law_free_trade law_isolationism law_canton_system law_sakoku".split()
# S3 3.12.1 (Japan bug B1): law_canton_system and law_sakoku have parent = law_isolationism, so has_law_or_variant on
# isolationism is true for them too: test the variants first, isolationism last (indexes unchanged)
# S3 3.14.7 (Qing error.log, every week): has_law_or_variant refuses a variant ("Given law is a variant, we expect the parent");
# vanilla tests canton_system / sakoku with has_law, so the variants use has_law and the parents keep has_law_or_variant
def law_trig(lw):
    return "has_law" if lw in ("law_canton_system", "law_sakoku") else "has_law_or_variant"
LAW_TEST = sorted(enumerate(LAWS), key=lambda t: t[1] == "law_isolationism")

def gread(rel):
    return open(os.path.join(GAME, rel), encoding="utf-8-sig").read()

def goods_keys():
    return re.findall(r"^([a-z_]+) = \{", gread("common/goods/00_goods.txt"), re.M)

ALL = goods_keys()
ADV_B = 6                                   # S3 3.14.15: goods of ALL per advice batch (tl_ab = ALL index // ADV_B)
ADV_NB = (len(ALL) + ADV_B - 1) // ADV_B
assert len(ALL) == 54, len(ALL)

# base price per good (GAME common/goods/00_goods.txt `cost`)
PRICE = {}
_cur = None
for _l in gread("common/goods/00_goods.txt").splitlines():
    _m = re.match(r"^([a-z_]+) = \{", _l)
    if _m:
        _cur = _m.group(1)
    _m = re.match(r"^\s*cost = ([0-9.]+)", _l)
    if _m and _cur and _cur not in PRICE:
        PRICE[_cur] = _m.group(1)
assert all(g in PRICE for g in ALL)

# traded quantity per good (GAME common/goods/00_goods.txt `traded_quantity`); goods without it (not tradeable) -> 0
TQ = {}
_cur = None
for _l in gread("common/goods/00_goods.txt").splitlines():
    _m = re.match(r"^([a-z_]+) = \{", _l)
    if _m:
        _cur = _m.group(1)
    _m = re.match(r"^\s*traded_quantity = ([0-9.]+)", _l)
    if _m and _cur and _cur not in TQ:
        TQ[_cur] = _m.group(1)
for _g in ALL:
    TQ.setdefault(_g, "0")

def V(name, fmt="|2"):
    """loc-style variable read usable in debug_log (probe-proven)."""
    return "[THIS.GetCountry.MakeScope.Var('%s').GetValue%s]" % (name, fmt)

def sv(name, value):
    return "set_variable = { name = %s value = %s }" % (name, value)

def cv(name, add):
    return "change_variable = { name = %s add = %s }" % (name, add)

# S3 3.14.14 C (owner, perf): bulky research log lines are written only while the global variable tl_logfull is set
# (The console cannot run effects, and since S3 3.14.18 tl_week removes tl_logfull every week: full logging needs LOGFULL_AUTO = True and a rebuild.)
# Kept always: WEEK, ROW (tli_check oracle), SELFCHK, CAND, WHY, ADV, scan summaries, errors.
QUIET_TAGS = ("WMKT", "HUBP", "DES", "SPRICE", "WORLD", "SCANROW", "GROW", "CAND", "WHY")   # S3 3.14.19: CAND / WHY detail lines only with full logging (SELFCHK stays)
_QUIET_RE = re.compile(r'^debug_log = "tl (%s) ' % "|".join(QUIET_TAGS))

class Out:
    def __init__(self):
        self.s = []
        self.d = 0
    def l(self, t):
        if _QUIET_RE.match(t):
            t = "if = { limit = { has_global_variable = tl_logfull } %s }" % t
        self.s.append("\t" * self.d + t)
    def o(self, t):
        self.l(t + " = {")
        self.d += 1
    def c(self):
        self.d -= 1
        self.l("}")
    def iff(self, cond):   # S3 3.9.0 (as in tli_gen.py): open "if = { limit = { cond }"; close with c()
        self.o("if")
        self.l("limit = { %s }" % cond)
    def text(self):
        assert self.d == 0, self.d
        return "\n".join(self.s) + "\n"

# ---- S3 3.3.2 v2 engine (main build only, logs only, no UI) ----
import tl_v2_ir as V2I
import tl_v2 as V2
import tli_gen   # S3 3.16.0: imported early (track record names on the advice cards); the tab is built further down
KS = 16                                   # sorted card list (all good x direction cards of one scan)
SLOT_GROUPS = {"A": (1, 4), "S": (5, 6), "T": (7, 8)}   # the old display limits, kept so the SUM line counts what the cards would have shown
NFC = 16                                  # persistent forecast table: one entry per sorted card (pack f, yc fy, Tc fT, Imm fI, Dn fD)
RCODES = sorted(V2.REASON)               # tallied reason codes (the Why-not list)

files = {}
RAW = {".metadata/metadata.json"}  # written without BOM

# ---------------- metadata ----------------
files[".metadata/metadata.json"] = json.dumps({
    "name": "Trade Lab", "id": "raymond.trade_lab", "version": "1.0.0",
    "supported_game_version": "1.15.*",
    "short_description": "Tariff and subsidy advice for imports, with optional automatic changes",
    "tags": ["Utilities"],
    "relationships": [
        {"rel_type": "load_after", "id": "3357811223", "display_name": "Supply Chain Semi-Auto Builder", "resource_type": "mod"},
        {"rel_type": "load_after", "id": "3724865565", "display_name": "GORA UI+", "resource_type": "mod"},
        {"rel_type": "load_after", "id": "3814823352", "display_name": "Smart Treaties", "resource_type": "mod"}],
    "game_custom_data": {"multiplayer_synchronized": True}}, indent=2) + "\n"

# ---------------- journal entry ----------------
# Key set copied from vanilla: common/journal_entries/00_rlit_journal_entries.txt:3-12 (icon, group, transferable,
# can_revolution_inherit, activation_description, weight, should_be_pinned_by_default_uninvolved_or_context),
# 00_abolish_monarchy.txt:7-9 (activation_description = { always = yes }), 00_alaska.txt:28 (possible),
# 00_acw_entries.txt:436 (on_weekly_pulse), 00_rlit_journal_entries.txt:48-52 (widget block).
files["common/journal_entries/tl_journal.txt"] = """je_tl_lab = {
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
	on_weekly_pulse = {
		effect = {
			tl_week = yes
		}
	}
	widget = {
		gui = "gui/tl_widgets.gui"
		name = "tl_scorecard"
		container = "custom_widget_container_4"
	}
}
"""

# ---------------- script values (probe-proven market readers) ----------------
VALS = [("imports", "market_goods_imports"), ("exports", "market_goods_exports"),
        ("buy_orders", "market_goods_buy_orders"), ("sell_orders", "market_goods_sell_orders"),
        ("pricier", "market_goods_pricier"), ("consumption", "market_goods_consumption"),
        ("production", "market_goods_production"), ("shortage_ratio", "market_goods_shortage_ratio")]
files["common/script_values/tl_values.txt"] = (
    "# Readers over the saved market-goods scope scope:tl_mg (probe-proven pattern). cheaper = -pricier (settled), no reader.\n" +
    "".join("tl_v_%s = {\n\tvalue = 0\n\tscope:tl_mg = { add = %s }\n}\n" % (k, t) for k, t in VALS) +
    "\n# Step 5: 1 if the current GOODS scope (called from GUI as Goods.MakeScope.ScriptValue('tl_sv_watched')) is on the watchlist.\n"
    "# Form: value = 0 then if = { limit = {...} value = 1 } (workshop Smart Treaties common/script_values/smart_trade_values.txt:55-57);\n"
    "# list test as tl_is_watched / the scanner limits (global list of goods scopes, compared with this = goods scope).\n"
    "tl_sv_watched = {\n\tvalue = 0\n\tif = {\n\t\tlimit = {\n\t\t\tis_target_in_global_variable_list = { name = tl_watch target = this }\n\t\t}\n\t\tvalue = 1\n\t}\n}\n")

# ---------------- scripted triggers ----------------
files["common/scripted_triggers/tl_triggers.txt"] = """# Evidence: is_consumed_by_government_buildings / is_consumed_by_military_buildings are used in
# common/alert_types/00_alert_types.txt:1004 and :1020 with script_context = player_market_goods,
# i.e. in MARKET-GOODS scope. tl_week therefore evaluates tl_is_gov_good inside scope:tl_mg.
tl_is_gov_good = {
	OR = {
		is_consumed_by_government_buildings = yes
		is_consumed_by_military_buildings = yes
	}
}

# goods scope: is this good on the current watchlist (global list rebuilt by tl_week)
tl_is_watched = {
	is_target_in_global_variable_list = {
		name = tl_watch
		target = this
	}
}
"""

# ---------------- rate tables parsed from the game ----------------
def parse_laws():
    lines = gread("common/laws/01_trade_policy.txt").splitlines()
    out, cur = {}, None
    for i, l in enumerate(lines, 1):
        m = re.match(r"^(law_\w+) = \{", l)
        if m:
            cur = m.group(1)
            out[cur] = {"line": i, "rates": {}}
        m = re.match(r"^\t\t(state_(?:tariff|subvention)_(?:import|export)_add) = ([0-9.]+)", l)
        if m and cur:
            out[cur]["rates"][m.group(1)] = (float(m.group(2)), i)
    return out

LAWTAB = parse_laws()
for _lw in LAWS:
    assert _lw in LAWTAB, _lw
# verified facts from the lead (check against the game files)
_p = LAWTAB["law_protectionism"]["rates"]
assert _p["state_tariff_export_add"][0] == 0.5 and _p["state_subvention_import_add"][0] == 0.5, _p

def lawrate(lw, key):
    return LAWTAB[lw]["rates"].get(key, (0.0, None))[0]

_defs = gread("common/defines/00_defines.txt").splitlines()
DEF = {}
for _i, _l in enumerate(_defs, 1):
    _m = re.match(r"^\s*((?:TARIFF|SUBVENTION)_LEVEL_EFFECT_(?:LOW|HIGH|MAXIMUM)) = ([0-9.]+)", _l)
    if _m:
        DEF[_m.group(1)] = (float(_m.group(2)), _i)
assert len(DEF) == 6, DEF
assert DEF["TARIFF_LEVEL_EFFECT_HIGH"][0] == 0.5 and DEF["TARIFF_LEVEL_EFFECT_MAXIMUM"][0] == 1.0
FR_T = [DEF["TARIFF_LEVEL_EFFECT_MAXIMUM"][0], DEF["TARIFF_LEVEL_EFFECT_HIGH"][0], DEF["TARIFF_LEVEL_EFFECT_LOW"][0]]
FR_S = [DEF["SUBVENTION_LEVEL_EFFECT_LOW"][0], DEF["SUBVENTION_LEVEL_EFFECT_HIGH"][0], DEF["SUBVENTION_LEVEL_EFFECT_MAXIMUM"][0]]

def fnum(x):
    return ("%.6f" % x).rstrip("0").rstrip(".")

def table_comment():
    c = ["# Effective rate = law base rate x level fraction (tariff +, subvention -). Fraction = share of the base rate.",
         "# Level fractions: common/defines/00_defines.txt:%d-%d (tariff low/high/max %s/%s/%s), :%d-%d (subvention low/high/max %s/%s/%s)." % (
             DEF["TARIFF_LEVEL_EFFECT_LOW"][1], DEF["TARIFF_LEVEL_EFFECT_MAXIMUM"][1], fnum(FR_T[2]), fnum(FR_T[1]), fnum(FR_T[0]),
             DEF["SUBVENTION_LEVEL_EFFECT_LOW"][1], DEF["SUBVENTION_LEVEL_EFFECT_MAXIMUM"][1], fnum(FR_S[0]), fnum(FR_S[1]), fnum(FR_S[2])),
         "# Law base rates: common/laws/01_trade_policy.txt (modifier blocks) - imp tariff / exp tariff / imp subvention / exp subvention:"]
    for lw in LAWS:
        r = LAWTAB[lw]["rates"]
        c.append("#   %-18s law line %-3d  %s / %s / %s / %s   (lines %s)" % (
            lw, LAWTAB[lw]["line"], fnum(lawrate(lw, "state_tariff_import_add")), fnum(lawrate(lw, "state_tariff_export_add")),
            fnum(lawrate(lw, "state_subvention_import_add")), fnum(lawrate(lw, "state_subvention_export_add")),
            ",".join(str(v[1]) for v in r.values()) or "none: no tariff modifiers (isolationism disallows trade)"))
    c.append("# Law base only: techs/events/other modifiers adding state_tariff_*_add are NOT included (verified in probe: protectionism export 50% x 0.5 = 25%).")
    return "\n".join(c) + "\n"

# ---------------- scripted effects ----------------
def level_block(w, g, kind, s):
    trig = "%s_tariff_level" % kind
    var, chg = "tl_%s_%sl" % (g, s), "tl_%s_%s_chg" % (g, s)
    w.l("# %s %s" % (g, kind))
    if s == "i":   # S3 3.9.0: this week's "the change was the automatic one" marker (read by tli DEC in the same pulse)
        w.iff("has_variable = tl_%s_aud" % g)
        w.l("remove_variable = tl_%s_aud" % g)
        w.c()
    # S3 3.10.0: this week's "the change was made with the Apply button" marker tl_<g>_ad<i|e> (read by tli DEC in the same pulse)
    w.iff("has_variable = tl_%s_ad%s" % (g, s))
    w.l("remove_variable = tl_%s_ad%s" % (g, s))
    w.c()
    w.l(sv("tl_lv", -1))
    w.o("capital")
    w.o("sg:%s" % g)
    for i, lv in enumerate(LEVELS):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { %s = %s }" % (trig, lv))
        w.l("ROOT = { %s }" % sv("tl_lv", i))
        w.c()
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_lv < 0 }")
    w.l(cv("tl_e_lvl", 1))
    w.c()
    w.o("if")
    w.o("limit")
    w.l("has_variable = %s" % var)
    w.l("var:%s != var:tl_lv" % var)
    w.c()
    w.l('debug_log = "tl LVL %s %s %s %s -> %s"' % (D, g, "imp" if s == "i" else "exp", V(var, "|0"), V("tl_lv", "|0")))
    if s == "i":
        auto_seen_block(w, g, var)
    # S3 3.15.0: the Apply marker is level + 10 x pick (0 a plain card, 6 option A of a trade-off, 7 option B); ad = 1 or the pick (tracker origin 6 / 7)
    w.iff("has_variable = tl_%s_ab%s" % (g, s))
    w.l("set_variable = { name = tl_lvt value = { value = var:tl_%s_ab%s modulo = 10 } }" % (g, s))
    w.iff("var:tl_lvt = var:tl_lv")
    w.l("set_variable = { name = tl_%s_ad%s value = { value = var:tl_%s_ab%s divide = 10 floor = yes } }" % (g, s, g, s))
    w.iff("var:tl_%s_ad%s < 1" % (g, s))
    w.l(sv("tl_%s_ad%s" % (g, s), 1))
    w.c()
    w.c()
    w.c()
    w.l(sv(chg, "var:tl_wk"))
    if not PROD:
        # S3 3.3.2 `tl FCAST` (main build only): the player changed this level; tl_fx27 looks this good x direction up in the forecast table of the last scan
        # (the v2 best candidate: target level, verdict, central volume change yc, 13-week total Tc, right-now number Imm, bad case Dn, admission result x, age in weeks)
        w.l(sv("tl_fc_id", 1 + 2 * ALL.index(g) + (0 if s == "i" else 1)))
        w.l("tl_fx27 = yes")
        w.o("if")
        w.l("limit = { var:tl_fc_hit = 1 }")
        w.l('debug_log = "tl FCAST %s %s %s from=%s to=%s target=%s vr=%s x=%s age=%s yc=%s Tc=%s Imm=%s Dn=%s"' % (
            D, g, "imp" if s == "i" else "exp", V(var, "|0"), V("tl_lv", "|0"), V("tl_fc_pl", "|0"), V("tl_fc_vr", "|0"), V("tl_fc_x", "|0"), V("tl_fc_age", "|0"),
            V("tl_fc_yc", "|2"), V("tl_fc_Tc", "|2"), V("tl_fc_Imm", "|2"), V("tl_fc_Dn", "|2")))
        w.c()
        w.l(sv("tl_fc_id", 0))
        w.l("tl_fx27 = yes")
    w.c()
    w.l(sv(var, "var:tl_lv"))
    w.iff("has_variable = tl_%s_ab%s" % (g, s))   # an Apply marker lives until the next weekly level check
    w.l("remove_variable = tl_%s_ab%s" % (g, s))
    w.c()

def auto_seen_block(w, g, var):
    """S3 3.9.0: an import level change of a good that Trade Lab changed automatically (tl_<g>_aua = week x 1000 + state x 100 + from x 10 + to;
    state 1 applied, not yet seen; 2 seen). The first change from -> to after the apply is the automatic one: state 2 and the marker tl_<g>_aud
    (the tracker tags its evaluation "Auto"). Any other change, at any time later, was made by someone else: automatic steps in that direction
    on this good are locked for good (tl_<g>_auk bit 1 toward subsidies, 2 toward tariffs; player list tl_au_klist; Settings can clear it)."""
    A = "tl_%s_aua" % g
    w.o("if")
    w.l("limit = { has_variable = %s }" % A)
    w.l("set_variable = { name = tl_au_vs value = { value = var:%s modulo = 1000 } }" % A)
    w.l("set_variable = { name = tl_au_vf value = { value = var:tl_au_vs divide = 10 floor = yes modulo = 10 } }")
    w.l("set_variable = { name = tl_au_vt value = { value = var:tl_au_vs modulo = 10 } }")
    w.l("set_variable = { name = tl_au_vs value = { value = var:tl_au_vs divide = 100 floor = yes } }")
    w.o("if")
    w.l("limit = { var:tl_au_vs = 1 var:%s = var:tl_au_vf var:tl_lv = var:tl_au_vt }" % var)
    w.l("change_variable = { name = %s add = 100 }" % A)
    w.l(sv("tl_%s_aud" % g, 1))
    w.o("if")   # S3 3.14.19: an experimental full-hub cut: the tracker tags it au=2
    w.l("limit = { has_variable = tl_%s_aue }" % g)
    w.l(sv("tl_%s_aud" % g, 2))
    w.l("remove_variable = tl_%s_aue" % g)
    w.c()
    w.l('debug_log = "tl AUTOSEEN %s %s %s -> %s"' % (D, g, V("tl_au_vf", "|0"), V("tl_au_vt", "|0")))
    w.c()
    w.o("else")   # S3 3.11.0: someone else changed it: a new change like any other (its own 26-week lock and evaluation), no lock on auto
    w.l("remove_variable = %s" % A)
    w.o("if")
    w.l("limit = { has_variable = tl_%s_aue }" % g)
    w.l("remove_variable = tl_%s_aue" % g)
    w.c()
    w.l('debug_log = "tl AUTOOTHER %s %s auto=%s -> %s now=%s -> %s"' % (D, g, V("tl_au_vf", "|0"), V("tl_au_vt", "|0"), V(var, "|0"), V("tl_lv", "|0")))
    w.c()
    w.c()

def owner_law_chain(w):
    """Market-wide tariff/subvention revenue uses the MARKET OWNER's trade-policy law (acceptance evidence, Ukraine non-owner run).
    Overrides tl_law / base rates set from the player's own law above; falls back to the own law if the owner scope is missing."""
    w.o("if")
    w.l("limit = { exists = scope:tl_own }")
    w.o("scope:tl_own")
    for k, (i, lw) in enumerate(LAW_TEST):
        w.o("if" if k == 0 else "else_if")
        w.l("limit = { %s = law_type:%s }" % (law_trig(lw), lw))
        w.o("ROOT")
        w.l(sv("tl_law", i))
        w.l(sv("tl_rate_ok", 1))
        for var, key in (("tl_bti", "state_tariff_import_add"), ("tl_bte", "state_tariff_export_add"),
                         ("tl_bsi", "state_subvention_import_add"), ("tl_bse", "state_subvention_export_add")):
            w.l(sv(var, fnum(lawrate(lw, key))))
        w.c()
        w.c()
    w.o("else")
    w.o("ROOT")
    w.l(sv("tl_law", 6))
    w.l(sv("tl_rate_ok", 0))
    w.l('debug_log = "tl ERR %s rate-unknown owner"' % D)
    w.c()
    w.c()
    w.c()
    w.c()
    w.o("else")
    w.l('debug_log = "tl ERR %s law-owner-missing"' % D)
    w.c()

def gen_week():
    """returns (effect text, set of names always set, names set per good, names set only when watched, level-change names)"""
    w = Out()
    w.l(table_comment().rstrip("\n"))
    w.o("tl_week")
    # S3 3.14.9 (owner): master switch. While tl_off is set the week does nothing but count the weeks spent off (tl_off_n).
    w.o("if")
    w.l("limit = { is_player = yes has_variable = tl_off }")
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_off_n } }")
    w.l(sv("tl_off_n", 0))
    w.c()
    w.l(cv("tl_off_n", 1))
    w.c()
    w.o("if")
    w.l("limit = { is_player = yes NOT = { has_variable = tl_off } }")
    if LOGFULL_AUTO and not PROD:   # S3 3.14.17 (Raymond "yes to both"): the development copy keeps full logging on by itself; the release copy never does. tl_logfull_off (console/later chip) keeps it off
        w.o("if")
        w.l("limit = { NOT = { has_global_variable = tl_logfull } NOT = { has_global_variable = tl_logfull_off } }")
        w.l("set_global_variable = { name = tl_logfull value = 1 }")
        w.c()
    else:   # S3 3.14.18: the thread check failed (logic thread >= 400 ms while the screen thread < 60 ms, twice in ~104 weeks), so full logging is cleared again, in both copies
        w.o("if")
        w.l("limit = { has_global_variable = tl_logfull }")
        w.l("remove_global_variable = tl_logfull")
        w.c()
    for v in ("tl_wk", "tl_scan_gen"):
        w.o("if")
        w.l("limit = { NOT = { has_variable = %s } }" % v)
        w.l(sv(v, 0))
        w.c()
    w.l(cv("tl_wk", 1))
    for v in ("tl_e_lvl", "tl_e_nomg", "tl_wn", "tl_nsh"):   # S3 3.14.8: + short goods
        w.l(sv(v, 0))
    # ---- one-shot (step 3 / v1.2): shed the export rings + export mean so existing saves free their variables ----
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_s1_v12 } }")
    w.l(sv("tl_s1_v12", 1))
    for g in ALL:
        for nm in ring_names(g, "exp") + ["tl_%s_exp_m" % g]:
            w.o("if")
            w.l("limit = { has_variable = %s }" % nm)
            w.l("remove_variable = %s" % nm)
            w.c()
    w.c()
    # ---- levels (all goods x import/export) ----
    for g in ALL:
        level_block(w, g, "import", "i")
        level_block(w, g, "export", "e")
    w.o("if")
    w.l("limit = { var:tl_e_lvl > 0 }")
    w.l('debug_log = "tl ERR %s level-unreadable count=%s"' % (D, V("tl_e_lvl", "|0")))
    w.c()
    # ---- law + base rates ----
    for k, (i, lw) in enumerate(LAW_TEST):
        w.o("if" if k == 0 else "else_if")
        w.l("limit = { %s = law_type:%s }" % (law_trig(lw), lw))
        w.l(sv("tl_law", i))
        w.l(sv("tl_ownlaw", i))
        w.l(sv("tl_rate_ok", 1))
        for var, key in (("tl_bti", "state_tariff_import_add"), ("tl_bte", "state_tariff_export_add"),
                         ("tl_bsi", "state_subvention_import_add"), ("tl_bse", "state_subvention_export_add")):
            w.l(sv(var, fnum(lawrate(lw, key))))
        w.c()
    w.o("else")
    w.l(sv("tl_law", 6))
    w.l(sv("tl_ownlaw", 6))
    w.l(sv("tl_rate_ok", 0))
    w.l('debug_log = "tl ERR %s rate-unknown other"' % D)
    w.c()
    # ---- market block ----
    w.o("if")
    w.l("limit = { exists = market }")
    w.o("market")
    w.l("save_scope_as = tl_m")
    w.o("owner")
    w.l("save_scope_as = tl_own")
    w.c()
    w.c()
    owner_law_chain(w)
    w.o("if")
    w.l("limit = { scope:tl_own = THIS }")
    w.o("if")
    w.l("limit = { has_variable = tl_not_owner }")
    w.l("remove_variable = tl_not_owner")
    w.c()
    w.c()
    w.o("else")
    w.l(sv("tl_not_owner", 1))
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_mkt_changed }")
    w.l("remove_variable = tl_mkt_changed")
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_mkt_owner }")
    w.o("if")
    w.l("limit = { NOT = { var:tl_mkt_owner = scope:tl_own } }")
    w.l(sv("tl_mkt_changed", 1))
    for g in ALL:
        w.l(sv("tl_%s_rn" % g, 0))
    w.l('debug_log = "tl MKT-OWNER-CHANGED %s rings reset"' % D)
    w.c()
    w.c()
    w.l(sv("tl_mkt_owner", "scope:tl_own"))
    w.o("if")   # S3 3.14.9: back from off: the 4-week rings are stale
    w.l("limit = { has_variable = tl_off_back }")
    for g in ALL:
        w.l(sv("tl_%s_rn" % g, 0))
    w.c()
    w.o("if")   # S3 3.14.15: last week's advice chain still open (screen steps did not finish) -> finish it now, before the lists change
    w.l("limit = { has_variable = tl_adv_k }")
    w.l("set_variable = { name = tl_adv_dn value = { value = var:tl_adv_k subtract = 1 } }")   # S3 3.16.4: steps finished by the screen before the week changed
    w.l('debug_log = "tl ADVSYNC %%s step=%%s chain finished %%s of %d steps before the week changed"' % (2 * ADV_NB + 2) % (D, V("tl_adv_k", "|0"), V("tl_adv_dn", "|0")))
    w.l("tl_fx39 = yes")
    w.c()
    w.l("clear_global_variable_list = tl_watch")
    w.l("clear_variable_list = tl_watch_p")
    # S3 3.14.11 (owner, perf): tl_watch_p = goods READ IN DETAIL this week (HUD bridge + hub phase 2, the heavy GUI work). Every week: government goods,
    # goods the government buys, pins, short goods, goods with an open tracked change; S3 3.14.14 B: cards, never-read goods and the rest oldest first up to
    # a weekly cap (heavy_fill). tl_rot (week mod 4) now only gates the monthly world-market rows (A).
    w.l("set_variable = { name = tl_rot value = { value = var:tl_wk modulo = 4 } }")
    w.l(sv("tl_nheavy", 0))
    common_names, watched_names = [], []
    for g in ALL:
        cm, wt = good_block(w, g)
        common_names.append(cm)
        watched_names.append(wt)
    heavy_fill(w)
    w.o("if")
    w.l("limit = { var:tl_e_nomg > 0 }")
    w.l('debug_log = "tl ERR %s nomg %s"' % (D, V("tl_e_nomg", "|0")))
    w.c()
    w.c()  # if exists = market
    w.o("else")
    w.l(sv("tl_not_owner", 1))
    w.l('debug_log = "tl ERR %s no-market"' % D)
    w.c()
    # ---- scan request (consumed in step 2) ----
    w.l(cv("tl_scan_gen", 1))
    w.l(sv("tl_scan_due", "var:tl_scan_gen"))
    # ---- S3 3.2.0 A0: one-shot cleanup of the retired Stage A probe variables (tl_pr_*) ----
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_a0_clean } }")
    w.l(sv("tl_a0_clean", 1))
    for _v in ("iron", "tools", "wood", "ma", "con", "mil", "nfi", "inc"):
        w.o("if")
        w.l("limit = { has_variable = tl_pr_%s }" % _v)
        w.l("remove_variable = tl_pr_%s" % _v)
        w.c()
    w.c()
    # ---- S3 3.2.0 A2: tl ECON weekly economy line (proven readers: modifier:country_construction_add, military_expenses, net_fixed_income, income).
    # gspend / cspend = last published scanner totals tl_c1 (class 1 treasury goods spend) / tl_c2 (class 2 construction sector goods spend), units x price per week, gstarts-normalised (_publish).
    if not PROD:
        w.l("# tl ECON <date> con mil nfi inc (country readers, 2 decimals) gspend cspend (tl_c1 / tl_c2 published by the last scan; na if never published)")
        w.l(sv("tl_ec_con", "modifier:country_construction_add"))
        w.l(sv("tl_ec_mil", "military_expenses"))
        w.l(sv("tl_ec_nfi", "net_fixed_income"))
        w.l(sv("tl_ec_inc", "income"))
        _ec = "tl ECON %s con=%s mil=%s nfi=%s inc=%s" % (D, V("tl_ec_con", "|2"), V("tl_ec_mil", "|2"), V("tl_ec_nfi", "|2"), V("tl_ec_inc", "|2"))
        w.o("if")
        w.l("limit = { has_variable = tl_c1 has_variable = tl_c2 }")
        w.l('debug_log = "%s gspend=%s cspend=%s"' % (_ec, V("tl_c1", "|2"), V("tl_c2", "|2")))
        w.c()
        w.o("else")
        w.l('debug_log = "%s gspend=na cspend=na"' % _ec)
        w.c()
    # ---- WEEK line (age = weeks since the last completed scan, -1 = none yet) ----
    w.l(sv("tl_age", -1))
    w.o("if")
    w.l("limit = { has_variable = tl_scan_done_wk }")
    w.l(sv("tl_age", "var:tl_wk"))
    w.l("change_variable = { name = tl_age subtract = var:tl_scan_done_wk }")
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_not_owner }")
    w.l('debug_log = "tl WEEK %s %s wk=%s law=%s ownlaw=%s owner=no watched=%s age=%s short=%s heavy=%s"' % (D, BUILD, V("tl_wk", "|0"), V("tl_law", "|0"), V("tl_ownlaw", "|0"), V("tl_wn", "|0"), V("tl_age", "|0"), V("tl_nsh", "|0"), V("tl_nheavy", "|0")))
    w.c()
    w.o("else")
    w.l('debug_log = "tl WEEK %s %s wk=%s law=%s ownlaw=%s owner=yes watched=%s age=%s short=%s heavy=%s hcap=%s"' % (D, BUILD, V("tl_wk", "|0"), V("tl_law", "|0"), V("tl_ownlaw", "|0"), V("tl_wn", "|0"), V("tl_age", "|0"), V("tl_nsh", "|0"), V("tl_nheavy", "|0"), V("tl_hcap", "|0")))
    w.c()
    w.l("tli_week = yes")   # S3 3.6.0: decision impact tracker (tools/tli_gen.py); its own journal entry is gone
    w.o("if")   # S3 3.14.9: the first week back after Trade Lab was off is done (tli ended the open evaluations, rings restarted)
    w.l("limit = { has_variable = tl_off_back }")
    w.l('debug_log = "tl OFFBACK %s done"' % D)
    w.l("remove_variable = tl_off_back")
    w.c()
    w.c()  # if is_player
    w.c()  # tl_week
    return w.text(), common_names, watched_names

def add_heavy(w, g):
    w.l("add_to_variable_list = { name = tl_watch_p target = g:%s }" % g)
    w.l(sv("tl_%s_rd" % g, "var:tl_wk"))
    w.l(cv("tl_nheavy", 1))

HEAVY_CAP, HEAVY_MIN_EXTRA = 12, 3

def heavy_fill(w):
    """S3 3.14.14 B (owner, perf): after the always-read goods, fill tl_watch_p up to tl_hcap = max(12, always-read + 3), in passes:
    never read; any watched good not read for 8+ weeks; cards read 3+ / 2+ / 1+ weeks ago; any watched good read 4+ / 3+ / 2+ / 1+ weeks ago.
    Inside a pass goods go in the fixed ALL order. Also builds tl_wm_p (main build): goods with a card, once every 4 weeks (A)."""
    w.l(sv("tl_hcap", "{ value = var:tl_nheavy add = %d min = %d }" % (HEAVY_MIN_EXTRA, HEAVY_CAP)))
    for k in (1, 2, 3, 4, 8):
        w.l(sv("tl_hage%d" % k, "{ value = var:tl_wk subtract = %d }" % k))
    card = "AND = { has_variable = tl_%s_api var:tl_%s_api >= 2000000000 var:tl_%s_api < 26000000000 }"
    passes = [("new", None), ("any", 8), ("card", 3), ("card", 2), ("card", 1), ("any", 4), ("any", 3), ("any", 2), ("any", 1)]
    for kind, k in passes:
        w.o("if")
        w.l("limit = { var:tl_nheavy < var:tl_hcap }")
        for g in ALL:
            P = "tl_%s_" % g
            w.o("if")
            w.o("limit")
            w.l("var:tl_nheavy < var:tl_hcap")
            w.l("is_target_in_global_variable_list = { name = tl_watch target = g:%s }" % g)
            w.l("NOT = { is_target_in_variable_list = { name = tl_watch_p target = g:%s } }" % g)
            if kind == "new":
                w.l("NOT = { has_variable = %srd }" % P)
            else:
                w.l("has_variable = %srd" % P)
                w.l("var:%srd <= var:tl_hage%d" % (P, k))
                if kind == "card":
                    w.l(card % (g, g, g))
            w.c()
            add_heavy(w, g)
            w.c()
        w.c()
    w.l("clear_variable_list = tl_wm_p")
    if not PROD:
        w.o("if")
        w.l("limit = { var:tl_rot = 0 }")
        for g in ALL:
            w.o("if")
            w.o("limit")
            w.l("is_target_in_global_variable_list = { name = tl_watch target = g:%s }" % g)
            w.l(card % (g, g, g))
            w.c()
            w.l("add_to_variable_list = { name = tl_wm_p target = g:%s }" % g)
            w.c()
        w.c()

def ring_names(g, k):
    return ["tl_%s_%s_r%d" % (g, k, i) for i in range(4)]

def good_block(w, g):
    """per-good sampling; returns (names set for every sampled good, names set only if watched)"""
    P = "tl_%s_" % g
    common = [P + "imp", P + "exp", P + "pd"]
    watched = [P + x for x in ("bo", "so", "cons", "prod", "sh", "rn", "ir", "er", "imp_m", "pd_m", "expp")]
    for k in ("imp", "pd"):  # export rings/mean dropped in step 3 (variable budget)
        watched += ring_names(g, k)
    w.l("# ---- %s" % g)
    w.o("if")
    w.l("limit = { scope:tl_m = { exists = mg:%s } }" % g)
    w.l("scope:tl_m = { mg:%s = { save_scope_as = tl_mg } }" % g)
    # S2 2.2: previous week's export volume (kept as tl_<g>_expp for watched goods only, for the DES dvol field)
    w.o("if")
    w.l("limit = { has_variable = %sexp }" % P)
    w.l(sv("tl_xp_prev", "var:%sexp" % P))
    w.c()
    w.o("else")
    w.l(sv("tl_xp_prev", -1))
    w.c()
    w.l(sv(P + "imp", "tl_v_imports"))
    w.l(sv(P + "exp", "tl_v_exports"))
    w.l(sv(P + "pd", "tl_v_pricier"))
    # S3 3.14.8 (owner): every tradeable good is watched (a card or a reason line for every good, shortages included);
    # goods without traded_quantity (services, transportation, electricity, gold) keep the old rule. tl_nsh counts short goods.
    if float(TQ[g]) > 0:
        w.o("if")
        w.l("limit = { tl_v_shortage_ratio > 0 }")
        w.l(cv("tl_nsh", 1))
        w.c()
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("scope:tl_mg = { tl_is_gov_good = yes }")
    w.l("AND = { has_variable = %sG var:%sG > 0 }" % (P, P))
    w.l("is_target_in_global_variable_list = { name = tl_pinned target = g:%s }" % g)
    if float(TQ[g]) > 0:
        w.l("NOT = { has_variable = tl_wall_off }")   # S3 3.14.9: Watch all goods can be switched off
    w.c()
    w.c()
    w.l("add_to_global_variable_list = { name = tl_watch target = g:%s }" % g)
    common.append(P + "rd")
    # S3 3.14.14 B: always read in detail (uncapped): government goods, G > 0, pins, Watch all off, short goods, open tracked changes.
    # Cards, never-read goods and the rest are added after the loop, oldest first, up to the weekly cap (heavy_fill).
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("scope:tl_mg = { tl_is_gov_good = yes }")
    w.l("AND = { has_variable = %sG var:%sG > 0 }" % (P, P))
    w.l("is_target_in_global_variable_list = { name = tl_pinned target = g:%s }" % g)
    w.l("has_variable = tl_wall_off")
    w.l("tl_v_shortage_ratio > 0")
    w.l("AND = { has_variable = tli_%s_slot var:tli_%s_slot > 0 }" % (g, g))
    w.l("AND = { has_variable = tli_%s_eslot var:tli_%s_eslot > 0 }" % (g, g))
    w.c()
    w.c()
    add_heavy(w, g)
    w.c()
    w.l(cv("tl_wn", 1))
    w.o("if")
    w.l("limit = { var:tl_xp_prev >= 0 }")
    w.l(sv(P + "expp", "var:tl_xp_prev"))
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = %sexpp }" % P)
    w.l("remove_variable = %sexpp" % P)
    w.c()
    for nm, val in (("bo", "tl_v_buy_orders"), ("so", "tl_v_sell_orders"), ("cons", "tl_v_consumption"),
                    ("prod", "tl_v_production"), ("sh", "tl_v_shortage_ratio")):
        w.l(sv(P + nm, val))
    w.o("if")
    w.l("limit = { NOT = { has_variable = %srn } }" % P)
    w.l(sv(P + "rn", 0))
    w.c()
    for hold, src in ((3, 2), (2, 1), (1, 0)):
        w.o("if")
        w.l("limit = { var:%srn >= %d }" % (P, hold))
        for k in ("imp", "pd"):
            w.l(sv("%s%s_r%d" % (P, k, src + 1), "var:%s%s_r%d" % (P, k, src)))
        w.c()
    for k in ("imp", "pd"):
        w.l(sv("%s%s_r0" % (P, k), "var:%s%s" % (P, k)))
    w.o("if")
    w.l("limit = { var:%srn < 4 }" % P)
    w.l(cv(P + "rn", 1))
    w.c()
    for k in ("imp", "pd"):
        m = "%s%s_m" % (P, k)
        w.l(sv(m, 0))
        for i in range(4):
            if i == 0:
                w.l("change_variable = { name = %s add = { value = var:%s%s_r0 divide = var:%srn } }" % (m, P, k, P))
            else:
                w.o("if")
                w.l("limit = { var:%srn >= %d }" % (P, i + 1))
                w.l("change_variable = { name = %s add = { value = var:%s%s_r%d divide = var:%srn } }" % (m, P, k, i, P))
                w.c()
    for kind, lv, rt in (("imp", "il", "ir"), ("exp", "el", "er")):
        w.o("if")
        w.o("limit")
        w.l("var:tl_rate_ok = 1")
        w.l("var:%s%s >= 0" % (P, lv))
        w.c()
        w.l(sv("tl_cur_lvl", "var:%s%s" % (P, lv)))
        w.l("tl_rate_%s = yes" % kind)
        w.l(sv(P + rt, "var:tl_cur_rate"))
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { has_variable = %s%s }" % (P, rt))
        w.l("remove_variable = %s%s" % (P, rt))
        w.c()
        w.c()
    # step 2: published bridged values (sentinel -999 = never published) and rate cross-check
    for sc, nm in (("tl_r_mp", "mp"), ("tl_r_tx", "tx"), ("tl_r_bir", "bir"), ("tl_r_ber", "ber"),
                   ("tl_r_g", "G"), ("tl_r_gso", "gso")):
        w.o("if")
        w.l("limit = { has_variable = %s%s }" % (P, nm))
        w.l(sv(sc, "var:%s%s" % (P, nm)))
        w.c()
        w.o("else")
        w.l(sv(sc, -999))
        w.c()
    w.l(sv("tl_rchk", -1))
    w.l(sv("tl_r_effr", -999))
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_not_owner } }")
    for rt, brt in (("ir", "bir"), ("er", "ber")):
        w.o("if")
        w.o("limit")
        w.l("has_variable = %s%s" % (P, rt))
        w.l("has_variable = %s%s" % (P, brt))
        w.c()
        w.l(sv("tl_r_d", "var:%s%s" % (P, rt)))
        w.l("change_variable = { name = tl_r_d subtract = var:%s%s }" % (P, brt))
        w.o("if")
        w.l("limit = { var:tl_rchk < 0 }")
        w.l(sv("tl_rchk", 0))
        w.c()
        w.o("if")
        w.o("limit")
        w.o("OR")
        w.l("var:tl_r_d > 0.005")
        w.l("var:tl_r_d < -0.005")
        w.c()
        w.c()
        w.l(sv("tl_rchk", 1))
        w.c()
        w.c()
    w.c()  # if owner
    # non-owner: effective market rate = tx / (base price x script volume on the side with a nonzero rate)
    w.o("if")
    w.l("limit = { has_variable = tl_not_owner has_variable = %stx }" % P)
    w.l(sv("tl_r_vol", 0))
    w.o("if")
    w.o("limit")
    w.l("has_variable = %sir" % P)
    w.l("var:%sir != 0" % P)
    w.c()
    w.l(sv("tl_r_vol", "var:%simp" % P))
    w.c()
    w.o("else_if")
    w.o("limit")
    w.l("has_variable = %ser" % P)
    w.l("var:%ser != 0" % P)
    w.c()
    w.l(sv("tl_r_vol", "var:%sexp" % P))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_r_vol > 0 }")
    w.l("change_variable = { name = tl_r_vol multiply = %s }" % PRICE[g])
    w.l(sv("tl_r_effr", 0))
    w.l("change_variable = { name = tl_r_effr add = { value = var:%stx divide = var:tl_r_vol } }" % P)
    w.c()
    w.c()
    row = ("tl ROW %s %s il=%s el=%s ir=%s er=%s imp=%s imp_m=%s exp=%s pd=%s pd_m=%s bo=%s so=%s cons=%s prod=%s sh=%s rn=%s mp=%s tx=%s bir=%s ber=%s rchk=%s effr=%s G=%s gso=%s" % (
        D, g, V(P + "il", "|0"), V(P + "el", "|0"), V(P + "ir", "|3"), V(P + "er", "|3"),
        V(P + "imp", "|0"), V(P + "imp_m", "|0"), V(P + "exp", "|0"),
        V(P + "pd", "|3"), V(P + "pd_m", "|3"), V(P + "bo", "|0"), V(P + "so", "|0"),
        V(P + "cons", "|0"), V(P + "prod", "|0"), V(P + "sh", "|3"), V(P + "rn", "|0"),
        V("tl_r_mp", "|3"), V("tl_r_tx", "|3"), V("tl_r_bir", "|4"), V("tl_r_ber", "|4"), V("tl_rchk", "|0"), V("tl_r_effr", "|4"), V("tl_r_g", "|2"), V("tl_r_gso", "|2")))
    w.l('debug_log = "%s"' % row)
    w.c()  # if watched
    w.o("else")
    w.o("if")
    w.l("limit = { has_variable = %srn }" % P)
    w.l(sv(P + "rn", 0))
    w.c()
    w.o("if")
    w.l("limit = { has_variable = %sexpp }" % P)
    w.l("remove_variable = %sexpp" % P)
    w.c()
    w.c()
    w.c()  # if exists mg
    w.o("else")
    w.l(cv("tl_e_nomg", 1))
    w.c()
    return common, watched

week_text, _common_names, _watched_names = gen_week()

def rate_effect(kind, tariff_base, subv_base):
    w = Out()
    w.l("# in: var:tl_cur_lvl (0..6); out: var:tl_cur_rate (signed fraction: tariff +, subvention -); needs tl_%s / tl_%s" % (tariff_base[3:], subv_base[3:]))
    w.o("tl_rate_%s" % kind)
    w.l(sv("tl_cur_rate", 0))
    fr = FR_T + [None] + FR_S
    for lv in (0, 1, 2, 4, 5, 6):
        w.o("if")
        w.l("limit = { var:tl_cur_lvl = %d }" % lv)
        if lv < 3:
            w.l("change_variable = { name = tl_cur_rate add = { value = var:%s multiply = %s } }" % (tariff_base, fnum(FR_T[lv])))
        else:
            w.l("change_variable = { name = tl_cur_rate add = { value = var:%s multiply = -%s } }" % (subv_base, fnum(FR_S[lv - 4])))
        w.c()
    w.c()
    return w.text()

def boot_effect():
    w = Out()
    w.o("tl_boot")
    w.l("clear_variable_list = tl_goods")
    w.l(sv("tl_s1_booted", 1))
    for v in ("tl_wk", "tl_scan_gen"):
        w.o("if")
        w.l("limit = { NOT = { has_variable = %s } }" % v)
        w.l(sv(v, 0))
        w.c()
    for g in ALL:
        w.l("add_to_variable_list = { name = tl_goods target = g:%s }" % g)
    w.o("if")
    w.l("limit = { NOT = { has_journal_entry = je_tl_lab } }")
    w.l("add_journal_entry = { type = je_tl_lab }")
    w.c()
    w.l('debug_log = "tl BOOT %s %s"' % (D, BUILD))
    w.l("tl_week = yes")
    w.c()
    return w.text()

files["common/scripted_effects/tl_effects.txt"] = (
    "# Trade Lab effects (generated by tools/generate.py - do not edit by hand)\n"
    "# Evidence/provenance: see CLAUDE.md and the build report. root = player country.\n\n" +
    rate_effect("imp", "tl_bti", "tl_bsi") + "\n" + rate_effect("exp", "tl_bte", "tl_bse") + "\n" +
    week_text + "\n" + boot_effect() +
    "\n# ======== Stage 2 step 1: candidate evaluator (script port of tools/tl_reference_model.py evaluate; generated from tools/tl_eval_ir.py) ========\n"
    "# Scratch in -> scratch out on the player country (variables tl_ae_*). Fixed-point order, 10 Newton steps, no loops. Called by tl_adv_run (step 3).\n\n" +
    EV.build_scripted_effects_text())

# ---------------- scripted guis ----------------
s = ""
s += "tl_boot = {\n\tscope = country\n\tis_shown = { NOT = { has_variable = tl_s1_booted } }\n\teffect = {\n\t\ttl_boot = yes\n\t}\n}\n\n"
s += "tl_pin = {\n\tscope = country\n\teffect = {\n"
s += "\t\tif = {\n\t\t\tlimit = { NOT = { is_target_in_global_variable_list = { name = tl_pinned target = scope:g } } }\n"
s += "\t\t\tadd_to_global_variable_list = { name = tl_pinned target = scope:g }\n\t\t}\n"
s += "\t\tdebug_log = \"tl PIN %s [SCOPE.sGoods('g').GetName]\"\n\t}\n}\n\n" % D
# No vanilla evidence for a remove-from-global-list effect (only remove_list_variable for non-global lists,
# 00_victoria_ip3_scripted_effects.txt:146), so unpin rebuilds the list: flag the goods to keep, clear, re-add.
s += "tl_unpin = {\n\tscope = country\n\teffect = {\n"
for g in ALL:
    s += "\t\tif = {\n\t\t\tlimit = {\n\t\t\t\tis_target_in_global_variable_list = { name = tl_pinned target = g:%s }\n\t\t\t\tNOT = { scope:g = g:%s }\n\t\t\t}\n\t\t\t%s\n\t\t}\n" % (g, g, sv("tl_pk_%s" % g, 1))
s += "\t\tclear_global_variable_list = tl_pinned\n"
for g in ALL:
    s += "\t\tif = {\n\t\t\tlimit = { has_variable = tl_pk_%s }\n\t\t\tadd_to_global_variable_list = { name = tl_pinned target = g:%s }\n\t\t\tremove_variable = tl_pk_%s\n\t\t}\n" % (g, g, g)
s += "\t\tdebug_log = \"tl UNPIN %s [SCOPE.sGoods('g').GetName]\"\n\t}\n}\n" % D
# ---- step 2: generation-tagged scanner scripted GUIs ----
# Evidence: patterns proven in MODS/trade_lab_probe (tl_probe_bridge / _valid / _srates / _scan_start / _scan_done).
def sgui(name, body_fn, extra=""):
    w = Out()
    w.o(name)
    w.l("scope = country")
    w.o("effect")
    body_fn(w)
    w.c()
    w.c()
    return w.text()

# S3 3.2.0 A1: per-good state-price scratch accumulators (class 1 + class 2 inputs), removed at scan begin and after the SPRICE log
SPVARS = ("spu", "spx", "spn") if PROD else ("spu", "spx", "spn", "spm")   # S3 3.4.0: prod needs spu/spx (spn = set marker) for the measured pass-through of the v2 engine; spm (misses) is log-only
# S3 3.2.0 A3 (main build only): SCANCHK scanner check. Keys confirmed in GAME common/buildings: 07_government.txt:2 building_government_administration,
# 13_construction.txt:3 building_construction_sector, 05_military.txt:3 building_barrack (the game key has no trailing s).
CKTYPES = [("ga", "building_government_administration"), ("cs", "building_construction_sector"), ("ba", "building_barrack")]
CKGOODS = ["iron", "tools", "wood", "paper", "fabric", "steel", "small_arms", "ammunition"]
for _g in CKGOODS:
    assert _g in ALL, _g

def _begin(w):
    w.o("if")
    w.l("limit = { has_variable = tl_scan_due }")
    # S3 3.13.2 (review H12): a SECOND begin of the same generation (HUD widgets recreated after a hot reload / load, or a rearm that reuses the number)
    # restarts the per-scan accumulators exactly like a new generation (all begin-time resets below), instead of adding a second, possibly partial, pass
    # on top of the first. A single clean scan has one begin (starts = 0 before it) and behaves as before. Logged as SCAN2.
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_run")
    w.l("has_variable = tl_scan_starts")
    w.l("var:tl_scan_run = var:tl_scan_due")
    w.l("var:tl_scan_starts > 0")
    w.c()
    w.l('debug_log = "tl SCAN2 %s gen=%s starts=%s gstarts=%s"' % (D, V("tl_scan_run", "|0"), V("tl_scan_starts", "|0"), V("tl_scan_gstarts", "|0")))
    w.c()
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("NOT = { has_variable = tl_scan_run }")
    w.l("var:tl_scan_run != var:tl_scan_due")
    w.o("AND")
    w.l("has_variable = tl_scan_starts")
    w.l("var:tl_scan_starts > 0")
    w.c()
    w.c()
    w.c()
    w.l(sv("tl_scan_run", "var:tl_scan_due"))
    w.l(sv("tl_scan_starts", 0))
    w.l(sv("tl_scan_items", 0))
    w.l(sv("tl_scan_gstarts", 0))
    for v in ("tl_rec1", "tl_rec2", "tl_rec3") + tuple("tl_rec3_" + n for n in REC3_NAMES):
        w.l(sv(v, 0))
    for g in ALL:  # G accumulators: removed (not zeroed) to save variable slots
        for a in ("ga", "ca", "sa") + SPVARS:   # S3 3.14.13: pass-through sums are G-scan sums over every good: always reset
            w.o("if")
            w.l("limit = { has_variable = tl_%s_%s }" % (g, a))
            w.l("remove_variable = tl_%s_%s" % (g, a))
            w.c()
        # S3 3.14.11: hub / pass-through values are re-read only for goods read in detail this week; a watched good read in an earlier week keeps them
        w.o("if")
        w.o("limit")
        w.o("OR")
        w.l("is_target_in_variable_list = { name = tl_watch_p target = g:%s }" % g)
        w.l("NOT = { is_target_in_global_variable_list = { name = tl_watch target = g:%s } }" % g)
        w.c()
        w.c()
        for a in HUBVARS:
            w.o("if")
            w.l("limit = { has_variable = tl_%s_%s }" % (g, a))
            w.l("remove_variable = tl_%s_%s" % (g, a))
            w.c()
        w.c()
    w.l(sv("tl_hub_nh", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_scan_hubs }")
    w.l("remove_variable = tl_scan_hubs")
    w.c()
    if not PROD:   # A3 SCANCHK accumulators: set to 0 here so unset prints as 0 and _g_add can use plain change_variable
        for _k, _bt in CKTYPES:
            w.l(sv("tl_ck%s_items" % _k, 0))
            for _g in CKGOODS:
                w.l(sv("tl_ck%s_%s" % (_k, _g), 0))
    w.c()
    # G widgets are gated on tl_scan_go, so every tl_g_add runs after this reset (race-free by construction)
    w.l(sv("tl_scan_go", "var:tl_scan_run"))
    w.l(cv("tl_scan_starts", 1))
    w.l('debug_log = "tl SCANBEGIN %s gen=%s starts=%s"' % (D, V("tl_scan_run", "|0"), V("tl_scan_starts", "|0")))
    w.c()

def _bridge_good(w):
    w.l(sv("tl_mkt_np", "scope:np"))
    w.o("if")   # S3 3.14.5: log once per scan (on the first good): countries in the market as the game counts them (the grey whole-market line shows above 1)
    w.l("limit = { scope:g = g:%s }" % ALL[0])
    w.l('debug_log = "tl MKTNP %s np=%s"' % (D, V("tl_mkt_np", "|0")))
    w.c()
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        w.l(sv(P + "mp", "scope:mp"))
        w.l(sv(P + "tx", "scope:tx"))
        w.l(sv(P + "bsh", "scope:bsh"))
        w.l(sv(P + "pw", "scope:pw"))
        # S3 3.5.0 forecast v3: world imports / exports of the good (both builds; the hub import price rises with world imports)
        w.l(sv(P + "wim", "scope:wim"))
        w.l(sv(P + "wex", "scope:wex"))
        for nm, pre in (("vi", "v"), ("ve", "e")):
            w.l(sv(P + nm, "scope:%s0" % pre))
            for i in range(1, 7):
                w.l("change_variable = { name = %s%s add = { value = scope:%s%d multiply = %d } }" % (P, nm, pre, i, 2 ** i))
        w.l('debug_log = "tl SCANROW %s %s mp=%s bim=[SCOPE.GetValue(\'bim\')|3] bex=[SCOPE.GetValue(\'bex\')|3] tx=%s bsh=%s bir=%s ber=%s vi=%s ve=%s pw=%s"' % (
            D, g, V(P + "mp", "|3"), V(P + "tx", "|3"), V(P + "bsh", "|3"), V(P + "bir", "|4"), V(P + "ber", "|4"),
            V(P + "vi", "|0"), V(P + "ve", "|0"), V(P + "pw", "|3")))
        if not PROD:
            # S3 3.2.1 W1: world totals of the good (scope values from bridge_call), logged straight from the scopes (no variables)
            w.l('debug_log = "tl WORLD %s %s wp=%s wim=[SCOPE.GetValue(\'wim\')|0] wex=[SCOPE.GetValue(\'wex\')|0] wbal=[SCOPE.GetValue(\'wbal\')|0]"' % (D, g, V(P + "pw", "|3")))
        w.c()

def _srates(w):
    if not PROD:
        # S3 3.2.1 W2: tl_bridge_srates doubles as the per-market world-trade row logger (marker scope wm > 0, passed only by wmkt_call; srates_call passes wm = 0).
        # The zero/duplicate test is the first thing evaluated. wm 1 = row from the exporters list, 2 = from the importers list (skipped when the market also exports).
        w.o("if")
        w.o("limit")
        w.l("scope:wm > 0")
        w.c()
        w.o("if")      # S3 3.2.2: skipped market rows must NOT fall through to the tariff-reading branch below
        w.o("limit")
        w.o("OR")
        w.o("AND")
        w.l("scope:wm = 1")
        w.l("scope:wmx > 0")
        w.c()
        w.o("AND")
        w.l("scope:wm = 2")
        w.l("scope:wmi > 0")
        w.l("NOT = { scope:wmx > 0 }")
        w.c()
        w.c()
        w.c()
        w.l('debug_log = "tl WMKT %s [SCOPE.sGoods(\'g\').GetNameNoFormatting] [SCOPE.sCountry(\'o\').GetNameNoFormatting] imp=[SCOPE.GetValue(\'wmi\')|0] exp=[SCOPE.GetValue(\'wmx\')|0] iadv=[SCOPE.GetValue(\'wai\')|3] eadv=[SCOPE.GetValue(\'wax\')|3] ic=[SCOPE.GetValue(\'wci\')|2] ec=[SCOPE.GetValue(\'wcx\')|2]"' % D)
        w.c()
        w.c()
        w.o("else")
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        for nm, t, sub in (("bir", "sit", "sis"), ("ber", "set", "ses")):
            w.l(sv(P + nm, "scope:%s" % t))
            w.l("change_variable = { name = %s%s add = { value = scope:%s multiply = -1 } }" % (P, nm, sub))
        w.c()
    if not PROD:
        w.c()   # closes the `else` opened above

def _totals(w):
    w.l(sv("tl_cap", "scope:cap"))
    w.l(sv("tl_capu", "scope:capu"))
    w.l(sv("tl_bt_gov", "scope:gov"))
    w.l(sv("tl_bt_mil", "scope:mil"))
    w.l(sv("tl_bt_con", "scope:con"))
    w.l("# government/private construction split and weekly income are bridged by tl_bridge_tot2 (separate scripted GUI, so a bad accessor cannot break these totals)")
    w.l('debug_log = "tl SCANTOT %s cap=%s capu=%s gov=%s mil=%s gcon=na con=%s"' % (
        D, V("tl_cap", "|0"), V("tl_capu", "|0"), V("tl_bt_gov", "|2"), V("tl_bt_mil", "|2"), V("tl_bt_con", "|2")))

# ---- step 3: building classes (G classification) ----
# is_building_type exists in vanilla building-scope script: common/buildings/07_government.txt:102
# (inside any_scope_building = { is_building_type = building_university }); also 01_industry.txt:742, 06_urban_center.txt:122.
# Class 1 = treasury-paid government/military buildings, by common/building_groups/00_building_groups.txt group key.
# bg_government (:462) children: bg_technology (:481), bg_bureaucracy (:485), bg_monuments (:670), bg_skyscraper (:756);
# bg_military (:681) children: bg_army (:699), bg_conscription (:703), bg_navy (:710), bg_naval_administration (:489),
# bg_naval_fortification (:497), bg_naval_logistics_center (:714), bg_army_logistics_center (:735).
# Monuments and skyscraper are children of bg_government but are NOT treasury-run: class 3 (probe saw skyscraper consuming 70 paper).
CLASS1_GROUPS = ["bg_government", "bg_technology", "bg_bureaucracy", "bg_military", "bg_army", "bg_conscription", "bg_navy",
                 "bg_naval_administration", "bg_naval_fortification", "bg_naval_logistics_center", "bg_army_logistics_center"]
CLASS2_TYPES = ["building_construction_sector"]

def building_groups_map():
    out = {}
    import glob
    for f in sorted(glob.glob(os.path.join(GAME, "common", "buildings", "*.txt"))):
        t = open(f, encoding="utf-8-sig").read()
        ms = list(re.finditer(r"^(building_\w+) = \{", t, re.M))
        for i, m in enumerate(ms):
            seg = t[m.end():(ms[i + 1].start() if i + 1 < len(ms) else len(t))]
            g = re.search(r"^\tbuilding_group = (\w+)", seg, re.M)
            if g:
                out[m.group(1)] = (g.group(1), os.path.basename(f))
    return out

def group_funding():
    """Resolve `is_government_funded` per building group from common/building_groups/*.txt, inheriting through
    parent_group (documented flag; e.g. 00_building_groups.txt: bg_government :467 yes, bg_public_infrastructure :628 yes,
    bg_construction :640 yes, bg_private_infrastructure :652 NO (railway, port), bg_canals :664 yes, bg_military :686 yes)."""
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
GROUP_FUNDED = group_funding()
# S1 1.7: class 1 = every building whose group is government-funded per the game's own flag (not a hand-picked list),
# except construction (class 2). The old CLASS1_GROUPS hand list (kept above for history) left canals, skyscrapers and
# monuments (bg_government children) in class 3.
CLASS1 = sorted(b for b, (g, f) in BGMAP.items() if GROUP_FUNDED(g) and b not in CLASS2_TYPES)
for _b in ("building_government_administration", "building_university", "building_army_logistics_center",
           "building_naval_fortification", "building_naval_logistics_center", "building_suez_canal", "building_skyscraper"):
    assert _b in CLASS1, _b
for _b in ("building_railway", "building_port", "building_power_plant", "building_trade_center"):
    assert _b not in CLASS1, _b
assert "building_construction_sector" in BGMAP and GROUP_FUNDED(BGMAP["building_construction_sector"][0])

def class_comment():
    c = ["# Building classes (generated from GAME common/buildings/*.txt building_group; mapping):",
         "#   class 1 (treasury): every building whose building_group resolves to is_government_funded = yes (inherited via parent_group), minus construction"]
    for b in CLASS1:
        c.append("#     %-40s %s (%s)" % (b, BGMAP[b][0], BGMAP[b][1]))
    c.append("#   class 2 (construction): " + ", ".join(CLASS2_TYPES) + " (%s)" % BGMAP["building_construction_sector"][0])
    c.append("#   class 3: everything not government-funded (railway, port, power plant, trade center, ...)")
    return "\n".join(c) + "\n"


# REC3: class-3 sub-buckets by building key (cites: common/buildings/11_private_infrastructure.txt:3 building_port, :51 building_railway,
# :338 building_trade_center; 06_urban_center.txt:96 building_power_plant; 07_government.txt:163 building_skyscraper;
# 10_canals.txt:1/:50/:99 building_suez_canal/building_panama_canal/building_kiel_canal).
# S1 1.7: skyscraper and canals are class 1 now (their groups are is_government_funded), so no REC3 buckets for them.
REC3_TYPES = [("rail", ["building_railway"]), ("port", ["building_port"]), ("power", ["building_power_plant"]),
              ("trade", ["building_trade_center"])]
REC3_NAMES = [n for n, _ in REC3_TYPES] + ["other"]
for _n, _ts in REC3_TYPES:
    for _b in _ts:
        assert _b in BGMAP and _b not in CLASS1, _b

def _gstart(w):
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_go")
    w.l("has_variable = tl_scan_due")
    w.l("var:tl_scan_go = var:tl_scan_due")
    w.c()
    w.l(cv("tl_scan_gstarts", 1))
    w.l('debug_log = "tl GSTART %s gen=%s gstarts=%s"' % (D, V("tl_scan_go", "|0"), V("tl_scan_gstarts", "|0")))
    w.c()

def _g_add(w):
    # in: scope:g (goods), scope:v (units/week), scope:b (building)
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_go")
    w.l("has_variable = tl_scan_due")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_scan_go = var:tl_scan_due }")
    w.o("if")
    w.o("limit")
    w.o("scope:b")
    w.o("OR")
    for b in CLASS1:
        w.l("is_building_type = %s" % b)
    w.c()
    w.c()
    w.c()
    w.l(sv("tl_cls", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { scope:b = { is_building_type = building_construction_sector } }")
    w.l(sv("tl_cls", 2))
    w.c()
    w.o("else")
    w.l(sv("tl_cls", 3))
    w.c()
    if not PROD:   # A3 SCANCHK: per watched building type, items and units of the check goods (3 `if` tests per non-matching input)
        for _i, (_k, _bt) in enumerate(CKTYPES):
            w.o("if" if _i == 0 else "else_if")
            w.l("limit = { scope:b = { is_building_type = %s } }" % _bt)
            w.l(cv("tl_ck%s_items" % _k, 1))
            for _j, _g in enumerate(CKGOODS):
                w.o("if" if _j == 0 else "else_if")
                w.l("limit = { scope:g = g:%s }" % _g)
                w.l(cv("tl_ck%s_%s" % (_k, _g), "scope:v"))
                w.c()
            w.c()
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        w.l(sv("tl_px", PRICE[g]))
        w.o("if")
        w.l("limit = { has_variable = %spd }" % P)
        w.l("change_variable = { name = tl_px add = { value = %s multiply = var:%spd } }" % (PRICE[g], P))
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %smp }" % P)
        w.l(sv("tl_px", "var:%smp" % P))
        w.c()
        for k, (acc, rec) in enumerate((("ga", "tl_rec1"), ("ca", "tl_rec2"), ("sa", "tl_rec3")), 1):
            w.o("if" if k == 1 else ("else_if" if k == 2 else "else"))
            if k < 3:
                w.l("limit = { var:tl_cls = %d }" % k)
            # change_variable on an unset variable errors ("Variable not of the 'value' scope type. Type: empty") -> set on first add
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, acc))
            w.l("change_variable = { name = %s%s add = scope:v }" % (P, acc))
            w.c()
            w.o("else")
            w.l(sv("%s%s" % (P, acc), "scope:v"))
            w.c()
            w.l("change_variable = { name = %s add = { value = scope:v multiply = var:tl_px } }" % rec)
            w.c()
        if True:   # S3 3.4.0: both builds (the v2 engine's measured pass-through needs these sums); the miss counter spm stays main-only
            # A1 SPRICE (class 1 + 2 only): units and units x (state-goods price offset of the building's state). Proven: building scope `state = { sg:<good> = { state_goods_pricier ...
            # (GAME common/buildings/11_private_infrastructure.txt:321-323); value read through a saved state scope as proven by the Stage A probe.
            w.o("if")
            w.l("limit = { var:tl_cls < 3 }")
            w.o("scope:b")
            w.o("state")
            w.l("save_scope_as = tl_bst")
            w.c()
            w.c()
            w.o("if")
            w.l("limit = { NOT = { has_variable = %sspn } }" % P)
            for _a in SPVARS:
                w.l(sv(P + _a, 0))
            w.c()
            w.o("if")
            w.l("limit = { scope:tl_bst = { exists = sg:%s } }" % g)
            w.l("set_variable = { name = tl_spo value = { value = 0 scope:tl_bst = { sg:%s = { add = state_goods_pricier } } } }" % g)
            w.l(cv(P + "spu", "scope:v"))
            w.l(cv(P + "spx", "{ value = scope:v multiply = var:tl_spo }"))
            w.l(cv(P + "spn", 1))
            w.c()
            if not PROD:
                w.o("else")
                w.l(cv(P + "spm", 1))
                w.c()
            w.c()
        w.c()
    # REC3: class-3 value (units x price, same tl_px as tl_rec3) split by building type; accumulators guarded against unset (hot reload mid-scan)
    w.o("if")
    w.l("limit = { var:tl_cls = 3 }")
    w.l(sv("tl_amt", 0))
    w.l("change_variable = { name = tl_amt add = { value = scope:v multiply = var:tl_px } }")
    for k, (nm, types) in enumerate(REC3_TYPES + [("other", None)]):
        acc = "tl_rec3_" + nm
        w.o("if" if k == 0 else ("else_if" if types else "else"))
        if types:
            w.o("limit")
            w.o("scope:b")
            w.o("OR")
            for b in types:
                w.l("is_building_type = %s" % b)
            w.c()
            w.c()
            w.c()
        w.o("if")
        w.l("limit = { has_variable = %s }" % acc)
        w.l("change_variable = { name = %s add = var:tl_amt }" % acc)
        w.c()
        w.o("else")
        w.l(sv(acc, "var:tl_amt"))
        w.c()
        w.c()
    w.c()
    w.l(cv("tl_scan_items", 1))
    w.c()
    w.c()

def _publish(w):
    """gstarts-normalised G publish + reconciliation; runs inside the generation-matched branch of tl_scan_end"""
    w.o("if")
    w.l("limit = { var:tl_scan_gstarts > 0 }")
    w.l(sv("tl_c1", 0))
    w.l(sv("tl_c2", 0))
    w.l(sv("tl_c3", 0))
    for i, c in ((1, "tl_c1"), (2, "tl_c2"), (3, "tl_c3")):
        w.l("change_variable = { name = %s add = { value = var:tl_rec%d divide = var:tl_scan_gstarts } }" % (c, i))
    w.l(sv("tl_gm", 0))
    for bt in ("tl_bt_gov", "tl_bt_mil"):
        w.o("if")
        w.l("limit = { has_variable = %s }" % bt)
        w.l(cv("tl_gm", "var:%s" % bt))
        w.c()
    w.l(sv("tl_con", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_bt_con }")
    w.l(sv("tl_con", "var:tl_bt_con"))
    w.c()
    w.l(sv("tl_share_raw", 0))
    w.l(sv("tl_share", 0))
    w.o("if")
    w.l("limit = { var:tl_c2 > 0 var:tl_con > 0 }")
    w.l("change_variable = { name = tl_share_raw add = { value = var:tl_con divide = var:tl_c2 } }")
    w.l(sv("tl_share", "var:tl_share_raw"))
    w.o("if")
    w.l("limit = { var:tl_share > 1 }")
    w.l(sv("tl_share", 1))
    w.c()
    w.c()
    # S2 2.2: government share of construction goods expenses from the vanilla split (gov / (gov + private)); the old estimate is kept in the log
    w.l(sv("tl_share_old", "var:tl_share"))
    w.l(sv("tl_share_raw_old", "var:tl_share_raw"))
    w.l(sv("tl_split_ok", 0))
    w.l(sv("tl_gshare", 0))
    w.l(sv("tl_gtot", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_bt_gcon has_variable = tl_bt_pcon }")
    w.l(cv("tl_gtot", "var:tl_bt_gcon"))
    w.l(cv("tl_gtot", "var:tl_bt_pcon"))
    w.o("if")
    w.l("limit = { var:tl_gtot > 0 }")
    w.l("change_variable = { name = tl_gshare add = { value = var:tl_bt_gcon divide = var:tl_gtot } }")
    w.l(sv("tl_split_ok", 1))
    w.l(sv("tl_share", "var:tl_gshare"))
    w.l(sv("tl_share_raw", "var:tl_gshare"))
    w.c()
    w.c()
    w.l('debug_log = "tl SPLIT %s gen=%s ok=%s gcon=%s pcon=%s gshare=%s share_old=%s share_raw_old=%s inc=%s"' % (
        D, V("tl_scan_run", "|0"), V("tl_split_ok", "|0"), V("tl_bt_gcon", "|2"), V("tl_bt_pcon", "|2"), V("tl_gshare", "|4"),
        V("tl_share_old", "|4"), V("tl_share_raw_old", "|4"), V("tl_inc", "|2")))
    w.l(sv("tl_scan_share", "var:tl_share"))
    # reconciliation ratios (-1 when the budget total is unavailable)
    w.l(sv("tl_r1", -1))
    w.l(sv("tl_r13", -1))
    w.l(sv("tl_c13", "var:tl_c1"))
    w.l(cv("tl_c13", "var:tl_c3"))
    w.o("if")
    w.l("limit = { var:tl_gm > 0 }")
    w.l(sv("tl_r1", 0))
    w.l(sv("tl_r13", 0))
    w.l("change_variable = { name = tl_r1 add = { value = var:tl_c1 divide = var:tl_gm } }")
    w.l("change_variable = { name = tl_r13 add = { value = var:tl_c13 divide = var:tl_gm } }")
    w.c()
    w.l('debug_log = "tl REC %s gen=%s gstarts=%s items=%s c1=%s gov_mil=%s r1=%s c2=%s con=%s share_raw=%s share=%s c3=%s r13=%s"' % (
        D, V("tl_scan_run", "|0"), V("tl_scan_gstarts", "|0"), V("tl_scan_items", "|0"), V("tl_c1", "|2"), V("tl_gm", "|2"),
        V("tl_r1", "|4"), V("tl_c2", "|2"), V("tl_con", "|2"), V("tl_share_raw", "|4"), V("tl_share", "|4"), V("tl_c3", "|2"), V("tl_r13", "|4")))
    for nm in REC3_NAMES:
        acc = "tl_rec3_" + nm
        w.o("if")
        w.l("limit = { NOT = { has_variable = %s } }" % acc)
        w.l(sv(acc, 0))
        w.c()
        w.l("change_variable = { name = %s divide = var:tl_scan_gstarts }" % acc)
    _f3 = "tl REC3 %s gen=%s " + " ".join("%s=%%s" % n for n in REC3_NAMES) + " gov_mil=%s c1=%s"
    w.l('debug_log = "%s"' % (_f3 % (D, V("tl_scan_run", "|0"), *[V("tl_rec3_" + n, "|2") for n in REC3_NAMES], V("tl_gm", "|2"), V("tl_c1", "|2"))))
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.o("limit")
        w.o("OR")
        for a in ("ga", "ca", "sa"):
            w.l("has_variable = %s%s" % (P, a))
        w.c()
        w.c()
        w.l(sv("tl_pg", 0))
        w.l(sv("tl_ps", 0))
        w.o("if")
        w.l("limit = { has_variable = %sga }" % P)
        w.l("change_variable = { name = tl_pg add = { value = var:%sga divide = var:tl_scan_gstarts } }" % P)
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %sca var:tl_share > 0 }" % P)
        w.l("change_variable = { name = tl_pg add = { value = var:%sca divide = var:tl_scan_gstarts multiply = var:tl_share } }" % P)
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %ssa }" % P)
        w.l("change_variable = { name = tl_ps add = { value = var:%ssa divide = var:tl_scan_gstarts } }" % P)
        w.c()
        w.l(sv(P + "G", "var:tl_pg"))
        w.l(sv(P + "gso", "var:tl_ps"))
        # S2 2.2: class sums kept for the advisor: G1 = class 1 (treasury-paid), Gc = construction sector raw (both per week, gstarts-normalised)
        w.l(sv(P + "G1", 0))
        w.o("if")
        w.l("limit = { has_variable = %sga }" % P)
        w.l("change_variable = { name = %sG1 add = { value = var:%sga divide = var:tl_scan_gstarts } }" % (P, P))
        w.c()
        w.l(sv(P + "Gc", 0))
        w.o("if")
        w.l("limit = { has_variable = %sca }" % P)
        w.l("change_variable = { name = %sGc add = { value = var:%sca divide = var:tl_scan_gstarts } }" % (P, P))
        w.c()
        # q rule (gso is shown separately and never affects G): q2 = G is gstarts-normalised treasury use only (no construction part),
        # or the construction share is known (0 < share_raw <= 1); q1 = construction part present and share_raw > 1 (clamped) or 0/unknown.
        # Stored per good as tl_<g>_gq (1 or 2) at publish so the scorecard badge survives the next scan's begin (which removes ga/ca/sa).
        w.l(sv("tl_q", 2))
        w.o("if")
        w.o("limit")
        w.l("has_variable = %sca" % P)
        w.l("var:%sca > 0" % P)
        w.l("var:tl_split_ok = 0")
        w.o("OR")
        w.l("var:tl_share_raw <= 0")
        w.l("var:tl_share_raw > 1")
        w.c()
        w.c()
        w.l(sv("tl_q", 1))
        w.c()
        w.l(sv(P + "gq", "var:tl_q"))
        # GROW line for watched goods with any G contribution; q = 2 when the number is reliable
        w.o("if")
        w.o("limit")
        w.l("is_target_in_global_variable_list = { name = tl_watch target = g:%s }" % g)
        w.o("OR")
        w.l("var:tl_pg > 0")
        w.l("var:tl_ps > 0")
        w.c()
        w.c()
        w.l('debug_log = "tl GROW %s %s G=%s so=%s q=%s"' % (D, g, V(P + "G", "|2"), V(P + "gso", "|2"), V("tl_q", "|0")))
        w.c()
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { has_variable = %sG }" % P)
        w.l(sv(P + "G", 0))
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %sgso }" % P)
        w.l(sv(P + "gso", 0))
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %sgq }" % P)
        w.l(sv(P + "gq", 0))
        w.c()
        for _nm in ("G1", "Gc"):
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, _nm))
            w.l(sv(P + _nm, 0))
            w.c()
        w.c()
    w.c()
    w.o("else")
    w.l('debug_log = "tl REC %s gen=%s gstarts=0 items=%s (G scan did not run; G not published)"' % (D, V("tl_scan_run", "|0"), V("tl_scan_items", "|0")))
    w.c()

def _sprice(w):
    """A1: one `tl SPRICE` line per watched good (state price the government pays vs the market offset), then drop the scratch for every good"""
    w.l("# tl SPRICE <date> <good> sp=<spx/spu> mp=<tl_<g>_pd market offset> use=<spu> n=<spn> miss=<spm> p=<sp/mp clamped .25-1> praw=<unclamped> gst=<gstarts> (spu/spn/spm are raw sums over all gstarts passes)")
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { is_target_in_global_variable_list = { name = tl_watch target = g:%s } }" % g)
        w.l(sv("tl_sp_u", 0))
        w.l(sv("tl_sp_n", 0))
        w.l(sv("tl_sp_m", 0))
        w.l(sv("tl_sp_mp", 0))
        for _a, _s in (("spu", "tl_sp_u"), ("spn", "tl_sp_n"), ("spm", "tl_sp_m"), ("pd", "tl_sp_mp")):
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, _a))
            w.l(sv(_s, "var:%s%s" % (P, _a)))
            w.c()
        _hd = "tl SPRICE %s %s" % (D, g)
        _tl = "mp=%s use=%s n=%s miss=%s" % (V("tl_sp_mp", "|4"), V("tl_sp_u", "|2"), V("tl_sp_n", "|0"), V("tl_sp_m", "|0"))
        w.o("if")
        w.l("limit = { has_variable = %sspu var:tl_sp_u > 0 }" % P)
        w.l(sv("tl_sp_sp", 0))
        w.l("change_variable = { name = tl_sp_sp add = { value = var:%sspx divide = var:tl_sp_u } }" % P)
        w.o("if")
        w.o("limit")
        w.l("var:tl_sp_mp < 0.05")
        w.l("var:tl_sp_mp > -0.05")
        w.c()
        w.l('debug_log = "%s sp=%s %s p=na gst=%s"' % (_hd, V("tl_sp_sp", "|4"), _tl, V("tl_scan_gstarts", "|0")))
        w.c()
        w.o("else")
        w.l(sv("tl_sp_raw", 0))
        w.l("change_variable = { name = tl_sp_raw add = { value = var:tl_sp_sp divide = var:tl_sp_mp } }")
        w.l(sv("tl_sp_p", "var:tl_sp_raw"))
        w.o("if")
        w.l("limit = { var:tl_sp_p < 0.25 }")
        w.l(sv("tl_sp_p", 0.25))
        w.c()
        w.o("else_if")
        w.l("limit = { var:tl_sp_p > 1 }")
        w.l(sv("tl_sp_p", 1))
        w.c()
        w.l('debug_log = "%s sp=%s %s p=%s praw=%s gst=%s"' % (_hd, V("tl_sp_sp", "|4"), _tl, V("tl_sp_p", "|3"), V("tl_sp_raw", "|3"), V("tl_scan_gstarts", "|0")))
        w.c()
        w.c()
        w.o("else")
        w.l('debug_log = "%s sp=na mp=%s use=0 n=%s miss=%s p=na gst=%s"' % (_hd, V("tl_sp_mp", "|4"), V("tl_sp_n", "|0"), V("tl_sp_m", "|0"), V("tl_scan_gstarts", "|0")))
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { has_variable = %sspn }" % P)
        for _a in SPVARS:
            w.l("remove_variable = %s%s" % (P, _a))
        w.c()

def _pm_clear(w):
    """S3 3.12.0 (review C05): remove the pass-through rings of the old measurement (one-off in effect: nothing writes them any more)"""
    for g in ALL:
        w.o("if")
        w.l("limit = { has_variable = tl_%s_pmr }" % g)
        w.l("remove_variable = tl_%s_pmr" % g)
        w.c()


def _pm_update(w):
    """S3 3.3.0: per watched good, push the pass-through sample p = (spx/spu)/pd of this scan into the ring tl_<g>_pmr (tl_fx22), 4 samples; prod build drops the sums here"""
    w.l("# measured pass-through sample = state price offset the government pays / market price offset; only when the market offset is at least 5 % (else no sample)")
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { is_target_in_global_variable_list = { name = tl_watch target = g:%s } has_variable = %sspu has_variable = %spd has_variable = %sspx }" % (g, P, P, P))
        w.o("if")
        w.l("limit = { var:%sspu > 0 }" % P)
        w.l(sv("tl_pms", -1))
        w.l(sv("tl_pm_mp", "var:%spd" % P))
        w.o("if")
        w.o("limit")
        w.o("OR")
        w.l("var:tl_pm_mp >= 0.05")
        w.l("var:tl_pm_mp <= -0.05")
        w.c()
        w.c()
        w.l(sv("tl_pm_sp", 0))
        w.l("change_variable = { name = tl_pm_sp add = { value = var:%sspx divide = var:%sspu } }" % (P, P))
        w.l(sv("tl_pm_p", 0))
        w.l("change_variable = { name = tl_pm_p add = { value = var:tl_pm_sp divide = var:tl_pm_mp } }")
        w.o("if")
        w.l("limit = { var:tl_pm_p < 0.25 }")
        w.l(sv("tl_pm_p", 0.25))
        w.c()
        w.o("else_if")
        w.l("limit = { var:tl_pm_p > 1 }")
        w.l(sv("tl_pm_p", 1))
        w.c()
        w.l("change_variable = { name = tl_pm_p subtract = 0.25 }")
        w.l("change_variable = { name = tl_pm_p multiply = 100 }")
        w.l("set_variable = { name = tl_pms value = { value = var:tl_pm_p floor = yes } }")
        w.c()
        w.l(sv("tl_pmv", 0))
        w.o("if")
        w.l("limit = { has_variable = %spmr }" % P)
        w.l(sv("tl_pmv", "var:%spmr" % P))
        w.c()
        w.l("tl_fx22 = yes")
        w.o("if")
        w.l("limit = { var:tl_pms >= 0 }")
        w.l(sv("%spmr" % P, "var:tl_pmv"))
        w.c()
        w.c()
        w.c()
    for _n in ("tl_pms", "tl_pmv", "tl_pm_mp", "tl_pm_sp", "tl_pm_p", "tl_pn", "tl_ps1", "tl_ps2", "tl_ps3"):   # S3 3.3.2: scratch of this update (and of tl_fx22), not left behind
        w.o("if")
        w.l("limit = { has_variable = %s }" % _n)
        w.l("remove_variable = %s" % _n)
        w.c()

def _scanchk(w):
    """A3 (main build only): one `tl SCANCHK` line per building type, then drop the accumulators"""
    w.l("# tl SCANCHK <date> <type> items=<inputs counted> <good>=<units> ... gst=<gstarts> (raw sums over all gstarts passes)")
    for _k, _bt in CKTYPES:
        w.l('debug_log = "tl SCANCHK %s %s items=%s %s gst=%s"' % (
            D, _bt, V("tl_ck%s_items" % _k, "|0"), " ".join("%s=%s" % (_g, V("tl_ck%s_%s" % (_k, _g), "|2")) for _g in CKGOODS), V("tl_scan_gstarts", "|0")))
        w.l("remove_variable = tl_ck%s_items" % _k)
        for _g in CKGOODS:
            w.l("remove_variable = tl_ck%s_%s" % (_k, _g))

def _subv(w):
    """A4: weekly import + export subvention bill over all goods = sum of -rate x volume x base price where the current level is a subvention level (4..6).
    rate from the existing tl_rate_imp / tl_rate_exp effects (level -> signed fraction, subvention negative); volume = tl_<g>_imp / tl_<g>_exp (this week's sample); price = base price."""
    w.l("# tl SUBV <date> total=<sum_g sum_dir (-rate x volume x base price), pounds per week> n=<goods with a subvention bill> (rates and volumes of the last tl_week sample)")
    w.l(sv("tl_sb_t", 0))
    w.l(sv("tl_sb_n", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_rate_ok has_variable = tl_bsi has_variable = tl_bse }")
    w.o("if")
    w.l("limit = { var:tl_rate_ok = 1 }")
    for g in ALL:
        P = "tl_%s_" % g
        w.l(sv("tl_sb_g", 0))
        for kind, lv, vol in (("imp", "il", "imp"), ("exp", "el", "exp")):
            w.o("if")
            w.o("limit")
            w.l("has_variable = %s%s" % (P, lv))
            w.l("has_variable = %s%s" % (P, vol))
            w.l("var:%s%s >= 4" % (P, lv))
            w.c()
            w.l(sv("tl_cur_lvl", "var:%s%s" % (P, lv)))
            w.l("tl_rate_%s = yes" % kind)
            w.o("if")
            w.l("limit = { var:tl_cur_rate < 0 }")
            w.l("change_variable = { name = tl_sb_g add = { value = var:tl_cur_rate multiply = var:%s%s multiply = -%s } }" % (P, vol, PRICE[g]))
            w.c()
            w.c()
        w.o("if")
        w.l("limit = { var:tl_sb_g > 0 }")
        w.l("change_variable = { name = tl_sb_t add = var:tl_sb_g }")
        w.l(cv("tl_sb_n", 1))
        w.c()
    w.c()
    w.c()
    w.l('debug_log = "tl SUBV %s total=%s n=%s"' % (D, V("tl_sb_t", "|0"), V("tl_sb_n", "|0")))

def _end(w):
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_due")
    w.l("has_variable = tl_scan_run")
    w.l("var:tl_scan_run = var:tl_scan_due")
    w.c()
    _publish(w)
    _pm_clear(w)    # S3 3.12.0 (review C05): no measured pass-through any more; old rings go
    if PROD:   # S3 3.4.0: prod has no SPRICE log, so drop the state-price sums here
        for g in ALL:
            w.o("if")
            w.l("limit = { has_variable = tl_%s_spn }" % g)
            for _a in SPVARS:
                w.l("remove_variable = tl_%s_%s" % (g, _a))
            w.c()
    if not PROD:   # Stage A logging (main build only)
        _sprice(w)
        _scanchk(w)
        _subv(w)
        _hl_log(w)
    w.l("tl_des_log = yes")
    w.l("tl_adv_run = yes")
    for _f in ("tl_scan_go", "tl_scan_hubs"):
        w.o("if")
        w.l("limit = { has_variable = %s }" % _f)
        w.l("remove_variable = %s" % _f)
        w.c()
    w.l(sv("tl_scan_done", "var:tl_scan_run"))
    w.l(sv("tl_scan_done_wk", "var:tl_wk"))
    w.l('debug_log = "tl SCAN %s gen=%s starts=%s items=%s"' % (D, V("tl_scan_run", "|0"), V("tl_scan_starts", "|0"), V("tl_scan_items", "|0")))
    w.l("remove_variable = tl_scan_due")
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = tl_scan_due }")
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_scan_run } }")
    w.l(sv("tl_scan_run", 0))
    w.c()
    w.l('debug_log = "tl SCANSTALE %s run=%s due=%s"' % (D, V("tl_scan_run", "|0"), V("tl_scan_due", "|0")))
    for _f in ("tl_scan_go", "tl_scan_hubs"):
        w.o("if")
        w.l("limit = { has_variable = %s }" % _f)
        w.l("remove_variable = %s" % _f)
        w.c()
    w.l("remove_variable = tl_scan_due")
    w.l(sv("tl_scan_rearm", 1))
    w.c()

def _rearm(w):
    # S3 3.14.15: also the advice step runner (no new scripted GUI name: hot reload). The step widgets call it while tl_adv_k is set.
    w.o("if")
    w.l("limit = { has_variable = tl_adv_k }")
    w.l("tl_fx38 = yes")
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_scan_rearm }")
    w.l("remove_variable = tl_scan_rearm")
    w.l(sv("tl_scan_due", "var:tl_scan_gen"))
    w.l('debug_log = "tl SCANREARM %s gen=%s"' % (D, V("tl_scan_gen", "|0")))
    w.c()

HUBN = 6   # hub states kept (largest trade capacity first; ties keep the earlier-seen state)
HUBVARS = ("bpi", "bxi", "bpe", "bxe") + (() if PROD else ("bai", "bae"))   # per-good best-hub scratch/persist; bai/bae (advantage) only in the main build (DES log)

def _tot2(w):
    w.l(sv("tl_bt_gcon", "scope:gcon"))
    w.l(sv("tl_bt_pcon", "scope:pcon"))
    w.l(sv("tl_inc", "scope:inc"))
    w.l('debug_log = "tl SCANTOT2 %s gcon=%s pcon=%s inc=%s"' % (D, V("tl_bt_gcon", "|2"), V("tl_bt_pcon", "|2"), V("tl_inc", "|2")))

def _gate_open(w, extra=()):
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_go")
    w.l("has_variable = tl_scan_due")
    w.l("var:tl_scan_go = var:tl_scan_due")
    for e in extra:
        w.l(e)
    w.c()

def _hubs(w):
    """phase 1 (one call per market state with trade capacity > 0): insertion into the hub table sorted by capacity, max HUBN.
    in: scope:s (state), scope:c (capacity), scope:u (usage). Table: tl_hub<k>_cap / _capu / _st, count tl_hub_nh (reset by tl_scan_begin)."""
    _gate_open(w, ("has_variable = tl_hub_nh",))
    w.l(sv("tl_hs_c", "scope:c"))
    w.l(sv("tl_hs_u", "scope:u"))
    w.l(sv("tl_hs_dup", 0))
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_hub_nh >= %d }" % k)
        w.o("if")
        w.l("limit = { var:tl_hub%d_st = scope:s }" % k)
        w.l(sv("tl_hs_dup", 1))
        w.c()
        w.c()
    w.o("if")
    w.l("limit = { var:tl_hs_dup = 0 }")
    w.l(sv("tl_hs_done", 0))
    for k in range(1, HUBN + 1):
        w.l(sv("tl_hs_here", 0))
        w.o("if")
        w.l("limit = { var:tl_hs_done = 0 }")
        w.o("if")
        w.l("limit = { var:tl_hub_nh < %d }" % k)
        w.l(sv("tl_hs_here", 1))
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { var:tl_hub%d_cap < var:tl_hs_c }" % k)
        w.l(sv("tl_hs_here", 1))
        w.c()
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { var:tl_hs_here = 1 }")
        for j in range(HUBN, k, -1):
            w.o("if")
            w.l("limit = { var:tl_hub_nh >= %d }" % (j - 1))
            for f in ("cap", "capu", "st"):
                w.l(sv("tl_hub%d_%s" % (j, f), "var:tl_hub%d_%s" % (j - 1, f)))
            w.c()
        w.l(sv("tl_hub%d_cap" % k, "var:tl_hs_c"))
        w.l(sv("tl_hub%d_capu" % k, "var:tl_hs_u"))
        w.l(sv("tl_hub%d_st" % k, "scope:s"))
        w.l(sv("tl_hs_done", 1))
        w.c()
    w.o("if")
    w.l("limit = { var:tl_hs_done = 1 var:tl_hub_nh < %d }" % HUBN)
    w.l(cv("tl_hub_nh", 1))
    w.c()
    w.c()
    w.c()

def _hubsdone(w):
    """timer end of phase 1: the hub table is final -> phase 2 (per good x hub) and the scan close may start; logs one HUB line per slot"""
    _gate_open(w)
    w.l(sv("tl_scan_hubs", "var:tl_scan_due"))
    w.l('debug_log = "tl HUBS %s gen=%s n=%s"' % (D, V("tl_scan_due", "|0"), V("tl_hub_nh", "|0")))
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_hub_nh >= %d }" % k)
        w.l('debug_log = "tl HUB %s %d [THIS.GetCountry.MakeScope.Var(\'tl_hub%d_st\').GetState.GetStateRegion.GetNameNoFormatting] cap=%s capu=%s"' % (D, k, k, V("tl_hub%d_cap" % k, "|0"), V("tl_hub%d_capu" % k, "|0")))
        w.c()
    w.c()

def _hubrow(w):
    """phase 2 (one call per watched good x hub-candidate state): reduce to the best hub per direction.
    imports: lowest import price (GetStateImportPrice); exports: highest export price. Rate terms are equal across hubs, so the best hub does not
    depend on the candidate tariff/subvention level. in: scope:g, scope:s, scope:pi/pe (prices), scope:ai/ae (relative advantage)."""
    _gate_open(w, ("has_variable = tl_scan_hubs", "has_variable = tl_hub_nh"))
    w.l(sv("tl_hh", 0))
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_hub_nh >= %d }" % k)
        w.o("if")
        w.l("limit = { var:tl_hub%d_st = scope:s }" % k)
        w.l(sv("tl_hh", k))
        w.c()
        w.c()
    w.o("if")
    w.l("limit = { var:tl_hh > 0 }")
    w.l(sv("tl_hp_i", "scope:pi"))
    w.l(sv("tl_hp_e", "scope:pe"))
    w.l(sv("tl_ha_i", "scope:ai"))
    w.l(sv("tl_ha_e", "scope:ae"))
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        for d, hp, ha, cmp_, pv, xv, av in (("i", "tl_hp_i", "tl_ha_i", ">", "bpi", "bxi", "bai"), ("e", "tl_hp_e", "tl_ha_e", "<", "bpe", "bxe", "bae")):
            w.o("if")
            w.l("limit = { var:%s > 0 }" % hp)
            w.l(sv("tl_hb", 0))
            w.o("if")
            w.l("limit = { NOT = { has_variable = %s%s } }" % (P, pv))
            w.l(sv("tl_hb", 1))
            w.c()
            w.o("else")
            w.o("if")
            w.l("limit = { var:%s%s %s var:%s }" % (P, pv, cmp_, hp))
            w.l(sv("tl_hb", 1))
            w.c()
            w.o("else_if")
            w.l("limit = { var:%s%s = var:%s var:%s%s > var:tl_hh }" % (P, pv, hp, P, xv))
            w.l(sv("tl_hb", 1))
            w.c()
            w.c()
            w.o("if")
            w.l("limit = { var:tl_hb = 1 }")
            w.l(sv(P + pv, "var:%s" % hp))
            w.l(sv(P + xv, "var:tl_hh"))
            if not PROD:
                w.l(sv(P + av, "var:%s" % ha))
            w.c()
            w.c()
        if not PROD:
            # S3 3.14.19 hub log (Raymond "yes, add the hub log"): this good's trade at this hub, per direction where it trades (amount > 0):
            # desirability d = revenue per unit after the CURRENT rate x lot + 100 x subsidy - 25 x tariff (same formula as the stopgap / backtest).
            # Candidates go into tl_hlc_* and the generic insertion after the goods loop keeps the top HL_N per hub x direction for the month.
            for d, pr, q, rt in (("i", "tl_hp_i", "qi", "ir"), ("e", "tl_hp_e", "qe", "er")):
                w.l(sv("tl_hlc_q", "scope:%s" % q))
                w.o("if")
                w.l("limit = { var:tl_hlc_q > 0 var:%s > 0 has_variable = %s%s }" % (pr, P, rt))
                w.l(sv("tl_hlc_d", PRICE[g]))
                w.o("if")
                w.l("limit = { has_variable = %smp }" % P)
                w.l(sv("tl_hlc_d", "var:%smp" % P))
                w.c()
                if d == "i":
                    w.l("change_variable = { name = tl_hlc_d subtract = var:%s }" % pr)
                else:
                    w.l("set_variable = { name = tl_hlc_d value = { value = var:%s subtract = var:tl_hlc_d } }" % pr)
                w.l("change_variable = { name = tl_hlc_d add = { value = var:%s%s multiply = -%s } }" % (P, rt, PRICE[g]))
                w.l("change_variable = { name = tl_hlc_d multiply = %s }" % TQ[g])
                w.o("if")
                w.l("limit = { var:%s%s < 0 }" % (P, rt))
                w.l("change_variable = { name = tl_hlc_d add = { value = var:%s%s multiply = -100 } }" % (P, rt))
                w.c()
                w.o("else")
                w.l("change_variable = { name = tl_hlc_d add = { value = var:%s%s multiply = -25 } }" % (P, rt))
                w.c()
                w.l(sv("tl_hlc_%s" % d, 1))
                w.l(sv("tl_hlc_%sd" % d, "var:tl_hlc_d"))
                w.l(sv("tl_hlc_%sq" % d, "var:tl_hlc_q"))
                w.c()
            # S3 3.13.2 H01 probe, log only (no decision reads these): national price mp vs the hub state's own price sp, both against the hub import price pin.
            # tl_ha_i / tl_ha_e (advantage scratch of this call, already consumed above) are reused as rev_nat / rev_state; sp is read straight from the scope.
            w.o("if")
            w.l("limit = { var:tl_hp_i > 0 has_variable = %smp }" % P)
            w.l(sv("tl_ha_i", "var:%smp" % P))
            w.l("change_variable = { name = tl_ha_i subtract = var:tl_hp_i }")
            w.l(sv("tl_ha_e", "scope:sp"))
            w.l("change_variable = { name = tl_ha_e subtract = var:tl_hp_i }")
            for k in range(1, HUBN + 1):
                w.o("if")
                w.l("limit = { var:tl_hh = %d }" % k)
                w.l('debug_log = "tl HUBP %s %s hub=%d state=[THIS.GetCountry.MakeScope.Var(\'tl_hub%d_st\').GetState.GetStateRegion.GetNameNoFormatting] sp=[SCOPE.GetValue(\'sp\')|3] mp=%s pin=%s rev_nat=%s rev_state=%s"' % (
                    D, g, k, k, V(P + "mp", "|3"), V("tl_hp_i", "|3"), V("tl_ha_i", "|3"), V("tl_ha_e", "|3")))
                w.c()
            w.c()
        w.c()
    if not PROD:
        _hl_insert(w)
    w.c()
    w.c()

HL_N = 3   # S3 3.14.19 hub log: top trades kept per hub x direction
HL_F = ("g", "d", "q", "w")
def _hl_v(k, x, s_, f): return "tl_hl%d%s%d%s" % (k, x, s_, f)
def _rm(n): return "if = { limit = { has_variable = %s } remove_variable = %s }" % (n, n)
def _hl_insert(w):
    """S3 3.14.19 (main build): put this call's candidates (tl_hlc_i / tl_hlc_e, set by the good's branch above) into the hub table of slot tl_hh.
    Per hub slot and direction the HL_N highest desirabilities of the month, one entry per good (a good read again replaces its entry).
    The table remembers the hub's state; if the slot now holds another state (hub order changed), the slot's table restarts."""
    w.l(sv("tl_hlc_g", 0))
    for gi, g in enumerate(ALL):
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        w.l(sv("tl_hlc_g", gi + 1))
        w.c()
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_hh = %d }" % k)
        w.o("if")
        w.l("limit = { has_variable = tl_hl%d_st NOT = { var:tl_hl%d_st = var:tl_hub%d_st } }" % (k, k, k))
        for x in ("i", "e"):
            for s_ in range(1, HL_N + 1):
                for f in HL_F:
                    w.l(_rm(_hl_v(k, x, s_, f)))
        w.c()
        w.l(sv("tl_hl%d_st" % k, "var:tl_hub%d_st" % k))
        for x in ("i", "e"):
            w.o("if")
            w.l("limit = { has_variable = tl_hlc_%s var:tl_hlc_g > 0 }" % x)
            # a good already in the table: drop its old entry (shift the lower slots up)
            for s_ in range(1, HL_N + 1):
                w.o("if")
                w.l("limit = { has_variable = %s var:%s = var:tl_hlc_g }" % (_hl_v(k, x, s_, "g"), _hl_v(k, x, s_, "g")))
                for t in range(s_, HL_N):
                    w.o("if")
                    w.l("limit = { has_variable = %s }" % _hl_v(k, x, t + 1, "g"))
                    for f in HL_F:
                        w.l(sv(_hl_v(k, x, t, f), "var:" + _hl_v(k, x, t + 1, f)))
                    w.c()
                    w.o("else")
                    for f in HL_F:
                        w.l(_rm(_hl_v(k, x, t, f)))
                    w.c()
                for f in HL_F:
                    w.l(_rm(_hl_v(k, x, HL_N, f)))
                w.c()
            # insert by desirability (an empty slot counts as lowest)
            for s_ in range(1, HL_N + 1):
                w.o("if" if s_ == 1 else "else_if")
                w.l("limit = { OR = { NOT = { has_variable = %s } var:tl_hlc_%sd > var:%s } }" % (_hl_v(k, x, s_, "g"), x, _hl_v(k, x, s_, "d")))
                for t in range(HL_N, s_, -1):
                    w.o("if")
                    w.l("limit = { has_variable = %s }" % _hl_v(k, x, t - 1, "g"))
                    for f in HL_F:
                        w.l(sv(_hl_v(k, x, t, f), "var:" + _hl_v(k, x, t - 1, f)))
                    w.c()
                w.l(sv(_hl_v(k, x, s_, "g"), "var:tl_hlc_g"))
                w.l(sv(_hl_v(k, x, s_, "d"), "var:tl_hlc_%sd" % x))
                w.l(sv(_hl_v(k, x, s_, "q"), "var:tl_hlc_%sq" % x))
                w.l(sv(_hl_v(k, x, s_, "w"), "var:tl_wk"))
                w.c()
            w.c()
        w.c()
    for x in ("i", "e"):
        w.o("if")
        w.l("limit = { has_variable = tl_hlc_%s }" % x)
        w.l("remove_variable = tl_hlc_%s" % x)
        w.c()

def _hl_log(w):
    """S3 3.14.19 (main build): every 4th week (tl_rot = 2, off the heavy week), at the scan end: one `tl HUBL` line per FULL hub
    (free capacity < 1) with its top imports / exports of the last 4 weeks (g = index into the goods list, d = desirability, q = amount, w = week read),
    then the whole table restarts."""
    w.o("if")
    w.l("limit = { has_variable = tl_rot var:tl_rot = 2 has_variable = tl_hub_nh }")
    w.l(sv("tl_hl_nf", 0))
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_hub_nh >= %d has_variable = tl_hub%d_st has_variable = tl_hl%d_st }" % (k, k, k))
        w.l("set_variable = { name = tl_hl_free value = { value = var:tl_hub%d_cap subtract = var:tl_hub%d_capu } }" % (k, k))
        w.o("if")
        w.l("limit = { var:tl_hl_free < 1 }")
        w.l(cv("tl_hl_nf", 1))
        parts = []
        for x in ("i", "e"):
            for s_ in range(1, HL_N + 1):
                parts.append("%s%d=%s:%s:%s:%s" % (x, s_, V(_hl_v(k, x, s_, "g"), "|0"), V(_hl_v(k, x, s_, "d"), "|1"), V(_hl_v(k, x, s_, "q"), "|1"), V(_hl_v(k, x, s_, "w"), "|0")))
        w.l('debug_log = "tl HUBL %s %d [THIS.GetCountry.MakeScope.Var(\'tl_hub%d_st\').GetState.GetStateRegion.GetNameNoFormatting] cap=%s capu=%s %s"' % (
            D, k, k, V("tl_hub%d_cap" % k, "|0"), V("tl_hub%d_capu" % k, "|0"), " ".join(parts)))
        w.c()
        w.c()
    w.l('debug_log = "tl HUBLS %s wk=%s hubs=%s full=%s n=%d"' % (D, V("tl_wk", "|0"), V("tl_hub_nh", "|0"), V("tl_hl_nf", "|0"), len(ALL)))
    for k in range(1, HUBN + 1):
        w.l(_rm("tl_hl%d_st" % k))
        for x in ("i", "e"):
            for s_ in range(1, HL_N + 1):
                for f in HL_F:
                    w.l(_rm(_hl_v(k, x, s_, f)))
    w.c()

s += "\n# ---- step 2 scanner ----\n"
for _n, _f in (("tl_scan_begin", _begin), ("tl_bridge_good", _bridge_good), ("tl_bridge_srates", _srates),
               ("tl_bridge_totals", _totals), ("tl_scan_gstart", _gstart), ("tl_g_add", _g_add),
               ("tl_scan_end", _end), ("tl_scan_rearm", _rearm),
               ("tl_bridge_tot2", _tot2), ("tl_bridge_hubs", _hubs), ("tl_hubs_done", _hubsdone), ("tl_bridge_hub", _hubrow)):
    s += "\n" + sgui(_n, _f)
s = s.replace("\n# ---- step 2 scanner ----\n", "\n# ---- step 2/3 scanner ----\n" + class_comment(), 1)
# ---- step 5: click-intent hook (second onclick on the 14 vanilla tariff/subvention setters, probe P5-proven) ----
# Sets only three global scratch variables on root (no per-good variables); the weekly poll stays authoritative.
def _intent(w):
    w.l(sv("tl_int_dir", "scope:dir"))
    w.l(sv("tl_int_lvl", "scope:lvl"))
    w.l(sv("tl_int_wk", "var:tl_wk"))
    w.l('debug_log = "tl INTENT %s [SCOPE.sGoods(\'g\').GetName] dir=%s lvl=%s wk=%s"' % (
        D, V("tl_int_dir", "|0"), V("tl_int_lvl", "|0"), V("tl_wk", "|0")))
    w.l("tl_stale_mark = yes")
s += "\n" + sgui("tl_intent", _intent)
# S2 2.5: settings chips (scope:k 1..4 cost cap 0.5 / 1 / 2 / 5 %, 5 Raise toggle, 6 export advice toggle) and per-row mute (scope:k = index of the good in ALL).
# The GUI passes a number (MakeScopeValue, same form as tl_intent's lvl / dir) because a hard-coded scorecard row has no Goods datacontext.
def _set_chip(w):
    w.l(sv("tl_int_lvl", "scope:k"))
    w.l("tl_settings_apply = yes")
def _mute_btn(w):
    w.l(sv("tl_int_lvl", "scope:k"))
    w.l("tl_mute_apply = yes")
s += "\n" + sgui("tl_set_chip", _set_chip)
s += "\n" + sgui("tl_mute_btn", _mute_btn)
SGUI_NAMES = ["tl_scan_begin", "tl_bridge_good", "tl_bridge_srates", "tl_bridge_totals", "tl_scan_gstart", "tl_g_add", "tl_scan_end", "tl_scan_rearm", "tl_intent", "tl_set_chip", "tl_mute_btn", "tl_bridge_tot2", "tl_bridge_hubs", "tl_hubs_done", "tl_bridge_hub"]

# ---------------- Stage 2 step 1: in-game self-test (MAIN build only; the prod build never contains it) ----------------
def gen_selftest():
    """tl_selftest scripted GUI: every candidate / solver / k case of tools/tl_cases.json through tl_adv_eval, one `tl SELF` line each
    (scorecard cases: S2 2.3, `cid#k code=` per candidate + one summary line), then SELFNUM (fixed-point precision / range probe) and SELFGV (goods-scope variable test).
    Order matters: anchor first; the goods-scope test last, so a script error there cannot disturb the numeric lines."""
    cases = json.load(open(os.path.join(REPO, "tools", "tl_cases.json"), encoding="utf-8"))["cases"]
    assert cases[0]["id"] == "S2-001-anchor"
    w = Out()
    w.l("# tl_selftest: Stage 2 step 1 self-test (main build only). Inputs are embedded from tools/tl_cases.json; outputs are logged as `tl SELF <case> ...`.")
    w.o("tl_selftest")
    w.l("scope = country")
    w.o("effect")
    R = V("tl_st_run", "|0")
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_st_run } }")
    w.l(sv("tl_st_run", 0))
    w.c()
    w.l(cv("tl_st_run", 1))
    w.l(sv("tl_st_n", 0))
    w.l('debug_log = "tl SELFBEGIN %s %s run=%s"' % (D, BUILD, R))
    for c in cases:
        t, cid = c["type"], c["id"]
        w.l("# ---- %s" % cid)
        if t == "candidate":
            vs = SIM.case_vars(c["inputs"])
            for k in sorted(vs):
                w.l(sv("tl_ae_" + k, EV.fmt_lit(vs[k])))
            w.l("tl_adv_eval = yes")
            fields = " ".join("%s=%s" % (k, V("tl_ae_" + v, "|%d" % d)) for k, v, d in SIM.LOG_FIELDS)
            w.l('debug_log = "tl SELF %s %s run=%s"' % (cid, fields, R))
        elif t == "solver":
            p = c["inputs"]
            for k, x in dict(P0=p["P0"], B=p["B"], Sl=p["S"], V0=p["V0"], r0=p["r0"], r1=p["r1"], k=p["k"],
                             dirE=0 if p["direction"] == "i" else 1, sd=p["s"], sG=p["G"], sm=p["m"]).items():
                w.l(sv("tl_ae_" + k, EV.fmt_lit(x)))
            w.l("tl_ae_solvecase = yes")
            w.l(sv("tl_st_t", 1))
            w.l("change_variable = { name = tl_st_t subtract = var:tl_ae_xfound }")
            w.l('debug_log = "tl SELF %s xs=%s none=%s run=%s"' % (cid, V("tl_ae_xr", "|3"), V("tl_st_t", "|0"), R))
        elif t == "k":
            p = c["inputs"]
            for k, x in dict(ktx=p["tx"], kr0=p["r0"], kP0=p["P0"], kV0=p["V0"], klast=p["last_k"] or 0,
                             khas=0 if p["last_k"] is None else 1).items():
                w.l(sv("tl_ae_" + k, EV.fmt_lit(x)))
            w.l("tl_ae_kh = yes")
            w.l('debug_log = "tl SELF %s k=%s flag=%s run=%s"' % (cid, V("tl_ae_kk", "|4"), V("tl_ae_kflag", "|0"), R))
        else:   # scorecard: pass 1 (costs) -> tl_adv_cap -> pass 2 (imports group, then exports group; list order kept inside a group)
            inp = c["inputs"]
            cands = inp["candidates"]
            def fill(cd):
                ci = dict(cd["inputs"])
                ci["raise_on"] = inp["raise_on"]
                vs = SIM.case_vars(ci)
                for k in sorted(vs):
                    w.l(sv("tl_ae_" + k, EV.fmt_lit(vs[k])))
                w.l("tl_adv_eval = yes")
            w.l("tl_fx06 = yes")
            w.l(sv("tl_ar_budget", EV.fmt_lit(round(inp["cap"] * inp["income"], 5))))
            w.l(sv("tl_ar_pass", 1))
            for cd in cands:
                fill(cd)
                w.l(sv("tl_ar_cs", 0))
                w.l("tl_adv_pick = yes")
            w.l("tl_adv_cap = yes")
            w.l(sv("tl_ar_pass", 2))
            for d in ("i", "e"):
                w.l("tl_adv_dir = yes")
                for idx, cd in enumerate(cands, 1):
                    if cd["inputs"].get("direction", "i") != d:
                        continue
                    fill(cd)
                    w.l(sv("tl_ar_cs", 0))
                    w.l(sv("tl_ar_lc", idx))
                    w.l("tl_adv_pick = yes")
                    w.l('debug_log = "tl SELF %s#%d code=%s run=%s"' % (cid, idx, V("tl_ae_code", "|0"), R))
                w.l(sv("tl_st_r" + d, 0))
                w.o("if")
                w.l("limit = { var:tl_ar_bkey < 10 }")
                w.l(sv("tl_st_r" + d, "var:tl_ar_blc"))
                w.c()
            w.l('debug_log = "tl SELF %s rec_i=%s rec_e=%s cap_n=%s cap_m=%s hid=%s run=%s"' % (
                cid, V("tl_st_ri", "|0"), V("tl_st_re", "|0"), V("tl_adv_n", "|0"), V("tl_ar_mtot", "|0"), V("tl_ar_hid", "|0"), R))
        w.l(cv("tl_st_n", 1))
    # ---- SELFNUM: CFixedPoint precision / rounding / range probe ----
    def setv(n, x):
        w.l(sv("tl_sn_" + n, x))
    def mul(n, x):
        w.l("change_variable = { name = tl_sn_%s multiply = %s }" % (n, x))
    def div(n, x):
        w.l("change_variable = { name = tl_sn_%s divide = %s }" % (n, x))
    probe_vars = []
    def pv(n):
        probe_vars.append("tl_sn_" + n)
        return n
    for n, num, den in (("p13", 1, 3), ("p23", 2, 3), ("n23", -2, 3), ("n72", -7, 2), ("n73", -7, 3)):
        setv(pv(n), num); div(n, den)
    setv(pv("mh1"), "0.00003"); mul("mh1", "0.5")
    setv(pv("mh2"), "0.00001"); mul("mh2", "0.5")
    prev = None
    LAD = list(range(3, 16))
    for e in LAD:
        n = pv("l%d" % e)
        if prev is None:
            setv(n, 1000)
        else:
            setv(n, "var:tl_sn_" + prev); mul(n, 10)
        prev = n
    w.l('debug_log = "tl SELFNUM %s run=%s part=prec prec=%s p23=%s negp23=%s negdiv=%s neg73=%s mulh=%s mulh2=%s"' % (
        D, R, V("tl_sn_p13", "|5"), V("tl_sn_p23", "|5"), V("tl_sn_n23", "|5"), V("tl_sn_n72", "|5"), V("tl_sn_n73", "|5"),
        V("tl_sn_mh1", "|5"), V("tl_sn_mh2", "|5")))
    w.l('debug_log = "tl SELFNUM %s run=%s part=ladder %s"' % (D, R, " ".join("l%d=%s" % (e, V("tl_sn_l%d" % e, "|0")) for e in LAD)))
    # largest k whose ladder value equals 10^k by the script's own comparison (naive: a clamped literal would compare equal to a clamped result; the offline checker re-derives it from the printed ladder)
    setv(pv("rexp"), 0)
    # S2 2.6: compare only up to 1e13 - literals >= 1e14 do not parse ("Invalid right side during comparison 'none'" in error.log,
    # the only non-lint tl_ error of the acceptance run); the ladder line above still prints every rung for the offline checker.
    for e in [e for e in LAD if e <= 13]:
        w.o("if")
        w.l("limit = { var:tl_sn_l%d = %d }" % (e, 10 ** e))
        w.l(sv("tl_sn_rexp", e))
        w.c()
    LIT = [21474, 21475, 100000, 1000000, 1000000000, 3000000000, 10000000000, 1000000000000, 10000000000000, 90000000000000]
    for i, x in enumerate(LIT):
        setv(pv("u%d" % i), x)
    w.l('debug_log = "tl SELFNUM %s run=%s part=literals %s"' % (D, R, " ".join("u%d=%s" % (i, V("tl_sn_u%d" % i, "|0")) for i in range(len(LIT)))))
    for n, a, b in (("pa", 100000, 100000), ("pb", 50000, 50000), ("pc", 30000, 30000), ("pd", 31000, 31000)):
        setv(pv(n), a); mul(n, b)
    for e in (7, 8, 9, 10):
        n = pv("dv%d" % e)
        setv(n, 10 ** e); div(n, 3)
    w.l('debug_log = "tl SELFNUM %s run=%s part=prod pa=%s pb=%s pc=%s pd=%s dv7=%s dv8=%s dv9=%s dv10=%s rexp=%s"' % (
        D, R, V("tl_sn_pa", "|0"), V("tl_sn_pb", "|0"), V("tl_sn_pc", "|0"), V("tl_sn_pd", "|0"),
        V("tl_sn_dv7", "|2"), V("tl_sn_dv8", "|2"), V("tl_sn_dv9", "|2"), V("tl_sn_dv10", "|2"), V("tl_sn_rexp", "|0")))
    w.l('debug_log = "tl SELFNUM %s run=%s part=summary prec=%s range=%s negdiv=%s"' % (
        D, R, V("tl_sn_p13", "|5"), V("tl_sn_rexp", "|0"), V("tl_sn_n72", "|5")))
    for n in probe_vars:   # free the probe slots (the values are in the log)
        w.l("remove_variable = %s" % n)
    # ---- SELFGV: goods-scope variable (UNPROVEN: no vanilla set_variable on a goods scope; last on purpose) ----
    # S2 2.3: the old script read-back (`scope:tl_gvt_g = { has_variable }` / `scope:tl_gvt_g.var:`) logged 'Failed to parse wild card ... Link: MISSING'
    # (a goods scope saved with save_scope_as cannot be read back as a scope link): proven impossible, so the line is constant and only the
    # GUI-side read of tl_gvt (set below) is still a test.
    w.l('debug_log = "tl SELFGV %s run=%s script=none proof=proven-none"' % (D, R))
    w.o("if")
    w.l("limit = { has_variable = tl_wk }")
    w.l(sv("tl_st_wk", "var:tl_wk"))
    w.c()
    w.l(sv("tl_st_year", "year"))
    w.l('debug_log = "tl SELFEND %s run=%s n=%s"' % (D, R, V("tl_st_n", "|0")))
    w.c()
    w.c()
    return w.text()

if not PROD:
    s += "\n" + gen_selftest()
files["common/scripted_guis/tl_sguis.txt"] = s

# ---------------- HUD gui ----------------
vanilla_tick = gread("gui/timemanip.gui").splitlines()
tick = vanilla_tick[76:104]  # lines 77-104 (type body + its closing brace)
assert tick[0].strip().startswith("type tick_of_day_icon") and tick[-1] == "\t}", (tick[0], tick[-1])
tick_body = tick[:-1]
boot_call = "[GetScriptedGui('tl_boot').Execute(GuiScope.SetRoot(GetPlayer.MakeScope).End)]"
boot_sel = "[DataModelRepeatedItem(Select_int32(Not(GetPlayer.MakeScope.Var('tl_s1_booted').IsSet), '(int32)1', '(int32)0'))]"
workers = """
		# ---- tl boot worker (invisible, one shot while tl_s1_booted is unset) ----
		flowcontainer = {
			datamodel = "%s"
			item = {
				widget = {
					size = { 1 1 }
					alpha = 0
					state = {
						name = tl_boot_a
						trigger_on_create = yes
						on_start = "%s"
					}
				}
			}
		}
""" % (boot_sel, boot_call)
def _sel(cond):
    return "[DataModelRepeatedItem(Select_int32(%s, '(int32)1', '(int32)0'))]" % cond
def _ex(name, scope_expr):
    return "[GetScriptedGui('%s').Execute(%s)]" % (name, scope_expr)
_ROOT = "GuiScope.SetRoot(GetPlayer.MakeScope)"
def _setters(kind):
    return ["Set%s%s" % (kind, x) for x in ["TariffsMax", "TariffsHigh", "TariffsLow", "TariffsNone", "SubventionsLow", "SubventionsHigh", "SubventionsMax"]]
def _valid_scopes(prefix, kind):
    # probe-proven (tl_probe_valid): 0/1 per setter, level order Max,High,Low,None,SubvLow,SubvHigh,SubvMax = 0..6
    return "".join(".AddScope('%s%d', MakeScopeValue(Select_CFixedPoint(IsValid(GetPlayer.%s(Goods.Self)), '(CFixedPoint)1', '(CFixedPoint)0')))" % (prefix, i, n)
                   for i, n in enumerate(_setters(kind)))
SCAN = "GetPlayer.MakeScope.Var('tl_scan_due').IsSet"
begin_call = _ex("tl_scan_begin", _ROOT + ".End")
end_call = _ex("tl_scan_end", _ROOT + ".End")
rearm_call = _ex("tl_scan_rearm", _ROOT + ".End")
bridge_call = _ex("tl_bridge_good", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('mp', MakeScopeValue(Goods.GetMarketPrice))"
    # S3 3.13.2 (review H11): number of countries in the market. Goods.AccessMarket: gui/custom_tooltip.gui:2296,5006; Market.AccessParticipants: gui/market_states_panel.gui:36,
    # gui/right_click_menu.gui:13233 (a list of Country incl. the owner, :55 ObjectsEqual(Market.GetOwner, Country.Self)); GetDataModelSize(Access chain): custom_tooltip.gui:5063.
    ".AddScope('np', MakeScopeValue(IntToFixedPoint(GetDataModelSize(Goods.AccessMarket.AccessParticipants))))"
    ".AddScope('bim', MakeScopeValue(Goods.GetMarketImports))"
    ".AddScope('bex', MakeScopeValue(Goods.GetMarketExports))"
    ".AddScope('tx', MakeScopeValue(Goods.GetMarketTariffsSubventionsBalance))"
    ".AddScope('bsh', MakeScopeValue(Goods.GetShortageRatioInMarket))"
    ".AddScope('pw', MakeScopeValue(Goods.GetWorldMarketBasePrice))"
    # S3 3.2.1 W1: world totals. Goods.GetWorldMarketImports/Exports/ExportsAndImportsBalance: gui/world_market_panel.gui:823,837,774 (all CFixedPoint)
    # S3 3.5.0: wim / wex in both builds (forecast v3 input, stored as tl_<g>_wim / tl_<g>_wex); wbal stays main-build only (log)
    ".AddScope('wim', MakeScopeValue(Goods.GetWorldMarketImports))"
    ".AddScope('wex', MakeScopeValue(Goods.GetWorldMarketExports))"
    + ("" if PROD else
       ".AddScope('wbal', MakeScopeValue(Goods.GetWorldMarketExportsAndImportsBalance))")
    + _valid_scopes("v", "Import") + _valid_scopes("e", "Export") + ".End")
srates_call = _ex("tl_bridge_srates", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('sit', MakeScopeValue(Goods.GetStateImportTariffRate))"
    ".AddScope('sis', MakeScopeValue(Goods.GetStateImportSubventionRate))"
    ".AddScope('set', MakeScopeValue(Goods.GetStateExportTariffRate))"
    ".AddScope('ses', MakeScopeValue(Goods.GetStateExportSubventionRate))"
    + ("" if PROD else ".AddScope('wm', MakeScopeValue('(CFixedPoint)0'))") + ".End")
# S3 3.2.1 W2 (main build only): per-market world-trade rows. Same scripted GUI as srates (no new name); marker wm = 1 (exporters list) / 2 (importers list).
# Datamodels Goods.GetWorldMarketExporters / GetWorldMarketImporters (items are Market): gui/world_market_panel.gui:837 / :874 (small_market_flag items).
# Per-market functions as used by the Markets table in gui/goods_world_market_panel.gui:297 GetImportedAmount, :358 GetExportedAmount, :308 GetRelativeImportAdvantage,
# :369 GetRelativeExportAdvantage, :330 GetImportAdvantage, :382 GetExportAdvantage; Market.GetOwner: gui/market_states_panel.gui:55 ObjectsEqual(Market.GetOwner, Country.Self); Country.MakeScope: JournalEntry.GetCountry.MakeScope.
def _wmkt_call(m):
    return _ex("tl_bridge_srates", _ROOT + ".AddScope('g', Goods.MakeScope).AddScope('o', Market.GetOwner.MakeScope)"
        ".AddScope('wm', MakeScopeValue('(CFixedPoint)%d'))" % m +
        ".AddScope('wmi', MakeScopeValue(Market.GetImportedAmount(Goods.Self)))"
        ".AddScope('wmx', MakeScopeValue(Market.GetExportedAmount(Goods.Self)))"
        ".AddScope('wai', MakeScopeValue(Market.GetRelativeImportAdvantage(Goods.Self)))"
        ".AddScope('wax', MakeScopeValue(Market.GetRelativeExportAdvantage(Goods.Self)))"
        ".AddScope('wci', MakeScopeValue(Market.GetImportAdvantage(Goods.Self)))"
        ".AddScope('wcx', MakeScopeValue(Market.GetExportAdvantage(Goods.Self))).End")
wmx_call, wmi_call = _wmkt_call(1), _wmkt_call(2)
WM_WIDGETS = "" if PROD else """
									flowcontainer = {{
										datamodel = "[Goods.GetWorldMarketExporters]"
										item = {{
											widget = {{
												size = {{ 1 1 }}
												alpha = 0
												state = {{
													name = tl_wmx_a
													trigger_on_create = yes
													on_start = "{wmx_call}"
												}}
											}}
										}}
									}}
									flowcontainer = {{
										datamodel = "[Goods.GetWorldMarketImporters]"
										item = {{
											widget = {{
												size = {{ 1 1 }}
												alpha = 0
												state = {{
													name = tl_wmi_a
													trigger_on_create = yes
													on_start = "{wmi_call}"
												}}
											}}
										}}
									}}""".format(wmx_call=wmx_call, wmi_call=wmi_call)
# S3 3.14.14 A (owner, perf): world-market rows only for goods in tl_wm_p (goods with a card, every 4th week; built by heavy_fill),
# no longer for every good read in detail every week.
WM_FC = "" if PROD else """
					flowcontainer = {
						datamodel = "[GetPlayer.MakeScope.GetList('tl_wm_p')]"
						item = {
							widget = {
								size = { 1 1 }
								alpha = 0
								datacontext = "[Scope.GetGoods.WithMarketContext(GetPlayer.GetMarket.Self)]"%s
							}
						}
					}""" % WM_WIDGETS
totals_call = _ex("tl_bridge_totals", _ROOT +
    ".AddScope('cap', MakeScopeValue(IntToFixedPoint(GetPlayer.GetMarket.GetTradeCapacity)))"
    ".AddScope('capu', MakeScopeValue(IntToFixedPoint(GetPlayer.GetMarket.GetTradeCapacityUsage)))"
    ".AddScope('gov', MakeScopeValue(GetPlayer.GetGovernmentGoodsExpenses))"
    ".AddScope('mil', MakeScopeValue(GetPlayer.GetMilitaryGoodsExpenses))"
    ".AddScope('con', MakeScopeValue(GetPlayer.GetConstructionGoodsExpenses)).End")
GO = "GetPlayer.MakeScope.Var('tl_scan_go').IsSet"
HUBS = "GetPlayer.MakeScope.Var('tl_scan_hubs').IsSet"
tot2_call = _ex("tl_bridge_tot2", _ROOT +
    ".AddScope('gcon', MakeScopeValue(GetPlayer.GetGovernmentConstructionGoodsExpenses))"
    ".AddScope('pcon', MakeScopeValue(GetPlayer.GetPrivateConstructionGoodsExpenses))"
    ".AddScope('inc', MakeScopeValue(GetPlayer.PredictWeeklyIncome)).End")
hubs_call = _ex("tl_bridge_hubs", _ROOT + ".AddScope('s', State.MakeScope)"
    ".AddScope('c', MakeScopeValue(IntToFixedPoint(State.GetTradeCapacity)))"
    ".AddScope('u', MakeScopeValue(IntToFixedPoint(State.GetTradeCapacityUsage))).End")
hubsdone_call = _ex("tl_hubs_done", _ROOT + ".End")
hubrow_call = _ex("tl_bridge_hub", _ROOT + ".AddScope('g', Goods.MakeScope).AddScope('s', State.MakeScope)"
    ".AddScope('pi', MakeScopeValue(Goods.GetStateImportPrice))"
    ".AddScope('pe', MakeScopeValue(Goods.GetStateExportPrice))"
    ".AddScope('ai', MakeScopeValue(Goods.GetStateRelativeImportAdvantage))"
    + ("" if PROD else
       # S3 3.13.2 H01 log-only probe (main build): the state's own price of the good on the same callback.
       # Goods.GetStatePrice: gui/building_details_panel.gui:1354,2309 (same panel and Goods + state context as GetStateImportPrice :2294), gui/goods_local_prices_panel.gui:454
       ".AddScope('sp', MakeScopeValue(Goods.GetStatePrice))"
       # S3 3.14.19 hub log: the good's import / export amount at this hub state (gui/goods_local_prices_panel.gui:310-349, same context)
       ".AddScope('qi', MakeScopeValue(Goods.GetStateImports))"
       ".AddScope('qe', MakeScopeValue(Goods.GetStateExports))")
    + ".AddScope('ae', MakeScopeValue(Goods.GetStateRelativeExportAdvantage)).End")
gstart_call = _ex("tl_scan_gstart", _ROOT + ".End")
gadd_call = _ex("tl_g_add", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('v', MakeScopeValue(Building.GetConsumption(Goods.Self)))"
    ".AddScope('b', Building.MakeScope).End")
# S3 3.14.15: advice step widgets: one per step value of tl_adv_k (exists only while tl_adv_k = k); each calls tl_scan_rearm, which runs tl_fx38 (one step).
# S3 3.16.4 (review 8 Dec 2026): step timer 0.03 -> 0.01 s. At the owner's speed the chain was cut by the next week in 69% of weeks (tl ADVSYNC), and automatic
# changes see no card in a cut week. A timer above 0 still ends on a later frame than the one that created the widget, so every step keeps its own frame
# (on_start was not used: nothing proves the next step's widget would wait for a new frame).
ADV_WIDGETS = "".join("""
		flowcontainer = {
			datamodel = "%s"
			item = {
				widget = {
					size = { 1 1 }
					alpha = 0
					state = {
						name = tl_adv_s%d
						trigger_on_create = yes
						duration = 0.01
						on_finish = "%s"
					}
				}
			}
		}""" % (_sel("EqualTo_CFixedPoint(GetPlayer.MakeScope.Var('tl_adv_k').GetValue, '(CFixedPoint)%d')" % k), k, rearm_call) for k in range(1, 2 * ADV_NB + 3))
HUD_CALLS = [begin_call, end_call, rearm_call, bridge_call, srates_call, totals_call, gstart_call, gadd_call, tot2_call, hubs_call, hubsdone_call, hubrow_call]
workers += f"""
		# ---- scanner (step 2): begin + totals + per-watched-good bridge while tl_scan_due is set ----
		# Global-list GUI accessor: none in game gui (grep GetGlobalList/GlobalVariable = 0 hits), so tl_week mirrors the watchlist
		# into the player variable list tl_watch_p (probe-proven GetPlayer.MakeScope.GetList pattern).
		flowcontainer = {{
			datamodel = "{_sel(SCAN)}"
			item = {{
				flowcontainer = {{
					widget = {{
						size = {{ 1 1 }}
						alpha = 0
						state = {{
							name = tl_scan_begin_a
							trigger_on_create = yes
							on_start = "{begin_call}"
						}}
					}}
					widget = {{
						size = {{ 1 1 }}
						alpha = 0
						state = {{
							name = tl_scan_tot_a
							trigger_on_create = yes
							on_start = "{totals_call}"
						}}
					}}
					widget = {{
						size = {{ 1 1 }}
						alpha = 0
						state = {{
							name = tl_scan_tot2_a
							trigger_on_create = yes
							on_start = "{tot2_call}"
						}}
					}}
					flowcontainer = {{
						datamodel = "[GetPlayer.MakeScope.GetList('tl_watch_p')]"
						item = {{
							widget = {{
								size = {{ 1 1 }}
								alpha = 0
								datacontext = "[Scope.GetGoods.WithMarketContext(GetPlayer.GetMarket.Self)]"
								state = {{
									name = tl_bridge_a
									trigger_on_create = yes
									on_start = "{bridge_call}"
								}}
								widget = {{
									size = {{ 1 1 }}
									alpha = 0
									datacontext = "[Goods.WithStateContext(GetPlayer.GetCapital.Self)]"
									state = {{
										name = tl_srates_a
										trigger_on_create = yes
										on_start = "{srates_call}"
									}}
								}}
							}}
						}}
					}}{WM_FC}
				}}
			}}
		}}

		# ---- G scanner (step 3): exists only after tl_scan_begin set tl_scan_go, so begin's reset always precedes every add ----
		# Nested route proven in MODS/trade_lab_probe (AccessPlayer.AccessStates -> State.GetBuildingsWithGovernmentExpenses ->
		# Building.AccessConsumedGoods). gstart counts per-instance G containers (pause toggle mid-scan -> 2 -> divided out at publish).
		flowcontainer = {{
			datamodel = "{_sel("And(" + SCAN + ", " + GO + ")")}"
			item = {{
				widget = {{
					size = {{ 1 1 }}
					alpha = 0
					state = {{
						name = tl_scan_gstart_a
						trigger_on_create = yes
						on_start = "{gstart_call}"
					}}
					flowcontainer = {{
						datamodel = "[AccessPlayer.AccessStates]"
						item = {{
							flowcontainer = {{
								datamodel = "[State.GetBuildingsWithGovernmentExpenses]"
								item = {{
									flowcontainer = {{
										datamodel = "[Building.AccessConsumedGoods]"
										item = {{
											widget = {{
												size = {{ 1 1 }}
												alpha = 0
												state = {{
													name = tl_gadd_a
													trigger_on_create = yes
													on_start = "{gadd_call}"
												}}
											}}
										}}
									}}
								}}
							}}
						}}
					}}
				}}
			}}
		}}

		# ---- scan close: 0.15 s after the hub phase flag tl_scan_hubs appears (0.05 s after tl_scan_go), gated like the G scanner (SCSAB zwfit_scan_close pattern) ----
		flowcontainer = {{
			datamodel = "{_sel("And(And(" + SCAN + ", " + GO + "), " + HUBS + ")")}"
			item = {{
				widget = {{
					size = {{ 1 1 }}
					alpha = 0
					state = {{
						name = tl_scan_close
						trigger_on_create = yes
						duration = 0.15
						on_finish = "{end_call}"
					}}
				}}
			}}
		}}

		# ---- rearm: a pulse arrived mid-scan (stale close) -> re-request the scan ----
		flowcontainer = {{
			datamodel = "{_sel("And(Not(" + SCAN + "), GetPlayer.MakeScope.Var('tl_scan_rearm').IsSet)")}"
			item = {{
				widget = {{
					size = {{ 1 1 }}
					alpha = 0
					state = {{
						name = tl_scan_rearm_a
						trigger_on_create = yes
						on_start = "{rearm_call}"
					}}
				}}
			}}
		}}
{ADV_WIDGETS}
"""
_capsel = _sel("GreaterThan_int32(State.GetTradeCapacity, '(int32)0')")
workers += """
		# ---- hub phase 1 (S2 2.2): market states with trade capacity > 0 -> sorted hub table; a timer then raises tl_scan_hubs ----
		# Market.AccessMarketStates: gui/market_states_panel.gui:112; AccessPlayer.AccessFirstMarket: gui/budget_panel.gui:296, country_panel.gui:105 (datacontext);
		# State.GetTradeCapacity with GreaterThan_int32: gui/building_details_panel.gui:643, custom_tooltip.gui:6735.
		flowcontainer = {
			datamodel = "%(go)s"
			item = {
				widget = {
					size = { 1 1 }
					alpha = 0
					state = {
						name = tl_hubs_t
						trigger_on_create = yes
						duration = 0.05
						on_finish = "%(done)s"
					}
				}
			}
		}
		flowcontainer = {
			datamodel = "%(go)s"
			item = {
				widget = {
					size = { 1 1 }
					alpha = 0
					datacontext = "[AccessPlayer.AccessFirstMarket]"
					flowcontainer = {
						datamodel = "[Market.AccessMarketStates]"
						item = {
							flowcontainer = {
								datamodel = "%(cap)s"
								item = {
									widget = {
										size = { 1 1 }
										alpha = 0
										state = {
											name = tl_hubs_a
											trigger_on_create = yes
											on_start = "%(hubs)s"
										}
									}
								}
							}
						}
					}
				}
			}
		}

		# ---- hub phase 2 (S2 2.2): per watched good x hub-candidate state, after the hub table is final (tl_scan_hubs) ----
		# Goods.WithStateContext(State.Self): gui/map_markers.gui:5694 (StateMarker.GetGoods.WithStateContext( State.Self )).
		flowcontainer = {
			datamodel = "%(ph2)s"
			item = {
				flowcontainer = {
					datamodel = "[GetPlayer.MakeScope.GetList('tl_watch_p')]"
					item = {
						widget = {
							size = { 1 1 }
							alpha = 0
							datacontext = "[Scope.GetGoods.WithMarketContext(GetPlayer.GetMarket.Self)]"
							widget = {
								size = { 1 1 }
								alpha = 0
								datacontext = "[AccessPlayer.AccessFirstMarket]"
								flowcontainer = {
									datamodel = "[Market.AccessMarketStates]"
									item = {
										flowcontainer = {
											datamodel = "%(cap)s"
											item = {
												widget = {
													size = { 1 1 }
													alpha = 0
													datacontext = "[Goods.WithStateContext(State.Self)]"
													state = {
														name = tl_hubs2_a
														trigger_on_create = yes
														on_start = "%(row)s"
													}
												}
											}
										}
									}
								}
							}
						}
					}
				}
			}
		}
""" % dict(go=_sel("And(" + SCAN + ", " + GO + ")"), done=hubsdone_call, cap=_capsel, hubs=hubs_call,
           ph2=_sel("And(And(" + SCAN + ", " + GO + "), " + HUBS + ")"), row=hubrow_call)
files["gui/0000_tl_hud.gui"] = (
    "# Trade Lab HUD hook: vanilla tick_of_day_icon (gui/timemanip.gui:77-104, 1.15.3) + boot worker + step-2 scanner workers.\n"
    "types tl_hud_types\n{\n" + "\n".join(tick_body) + "\n" + workers + "\t}\n}\n")

DESIRE_CAL = 0     # 0 = uncalibrated, 1 = calibrated (a, u used); defined here so the marker tooltip can read it
# ---------------- Stage 2 step 4: level-bar marker, per-good field readers (tl_gvf*), stale mark ----------------
# READ PATH (a'): a GUI-called script value on a GOODS scope cannot see player-country variables directly, but a script value may iterate
# `every_country = { limit = { is_player = yes } add = var:<x> }` (iterator in a script value: common/script_values/00_diplomacy_values.txt:737,
# ip5_je_values.txt:485; `add = <script value>` inside it) and the goods scope is selected with `if = { limit = { this = g:<key> } }`
# (`this = g:opium`: common/scripted_triggers/00_victoria_scripted_triggers.txt:458). No variable is moved or added.
# Arithmetic in script values: divide / modulo / floor / min / max / round: common/script_values/script_values.md (modulo also
# common/scripted_effects/05_russian_civil_war_scripted_effects.txt:171, floor command_values.txt:211). A script value as trigger left side:
# common/script_values/01_power_bloc_values.txt:487. Loc: AddTextIf / Localize('KEY') / Select_CString / SelectLocalization with plain strings:
# localization/english (CHARACTER_INTERACTION_ERRORS, ACCEPTANCE_STATUS_SEGMENT_SIMPLE_TEXT_TOOLTIP, alert_invalid_naval_mission_grace_period_alert_desc).
_SLOT_POOL = ["tl_gvf%02d" % i for i in range(1, 33)] + ["tl_svx%02d" % i for i in range(3, 17)]
# S3 3.4.0: the four readers mp / pw / imp / exp (tl_gvf07..10) were never read by any GUI or script; their names now read the v2 import card fields
# vw (country line W), vb (buyers), vpm (measured pass-through, 0 = not measured), vy (yc or the trap's treasury). Same names, new bodies: no restart.
_SLOT_KEYS = (["pack_i", "pack_e", "n0_i", "n0_e", "x_i", "x_e", "vw", "vb", "vlb", "vy", "G1", "Gc", "L_i", "L_e", "pct", "inc", "glo", "ghi"] +
              ["%s_%s" % (k, d) for d in "ie" for k in ("rec", "shown", "cm", "cp", "verb", "mode", "cmP", "cmL", "cpP", "cpL", "ms", "abs", "y")])
assert len(_SLOT_KEYS) <= len(_SLOT_POOL), (len(_SLOT_KEYS), len(_SLOT_POOL))
SLOT = dict(zip(_SLOT_KEYS, _SLOT_POOL))
def S(d, k): return SLOT["%s_%s" % (k, d)]
def SV(slot): return "Goods.MakeScope.ScriptValue('%s')" % slot
def EQ(slot, k): return "EqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (SV(slot), k)
def LT(slot, k): return "LessThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (SV(slot), k)
def GE(slot, k): return "GreaterThanOrEqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (SV(slot), k)
def AND(a, b): return "And(%s, %s)" % (a, b)
def OR(a, b): return "Or(%s, %s)" % (a, b)
def NOT(a): return "Not(%s)" % a
WATCHED = "And(Not(GetPlayer.MakeScope.Var('tl_off').IsSet), GreaterThan_CFixedPoint(Goods.MakeScope.ScriptValue('tl_sv_watched'), '(CFixedPoint)0'))"   # S3 3.14.10: no tariff-bar marks while Trade Lab is off

def _sv_reader(slot, per_good, default=0, comment=""):
    """per_good(g) -> list of body lines run inside every_country (is_player) for goods g, or None for a goods-independent reader."""
    o = ["# %s" % comment, "%s = {" % slot, "\tvalue = %s" % default]
    first = True
    for g in ALL:
        o.append("\t%s = {" % ("if" if first else "else_if"))
        o.append("\t\tlimit = { this = g:%s }" % g)
        o.append("\t\tevery_country = {")
        o.append("\t\t\tlimit = { is_player = yes }")
        o += ["\t\t\t" + l for l in per_good(g)]
        o += ["\t\t}", "\t}"]
        first = False
    o.append("}")
    return "\n".join(o) + "\n"
def _add_var(vn, extra=None):
    def f(g):
        n = "tl_%s_%s" % (g, vn)
        return ["if = {", "\tlimit = { has_variable = %s }" % n, "\tadd = var:%s" % n, "}"]
    return f
def _add_var_v2(vn):
    """S3 3.4.0: like _add_var, but only once the v2 engine has written the packs (player variable tl_v2_on): an older save shows 'no advice yet' until the first scan"""
    def f(g):
        n = "tl_%s_%s" % (g, vn)
        return ["if = {", "	limit = { has_variable = %s has_variable = tl_v2_on }" % n, "	add = var:%s" % n, "}"]
    return f
def _pct(g):
    n = "tl_%s_mp" % g
    return ["if = {", "\tlimit = { has_variable = %s }" % n, "\tadd = {", "\t\tvalue = var:%s" % n, "\t\tdivide = %s" % PRICE[g], "\t\tsubtract = 1", "\t\tmultiply = 100", "\t}", "}"]

_svt = "\n# ======== Stage 2 step 4: per-good field readers for the level-bar marker (generated; GUI calls them on a goods scope) ========\n"
for _d in "ie":
    _svt += _sv_reader(SLOT["pack_" + _d], _add_var_v2("ap" + _d) if _d == "i" else _add_var("ap" + _d), comment="packed advisor result (0 = none) of the goods scope, direction %s%s" % (_d, " (S3 3.4.0: 0 until the first v2 scan of this build, has_variable tl_v2_on)" if _d == "i" else ""))
    _svt += _sv_reader(SLOT["n0_" + _d], _add_var("an" + _d), comment="n0 of the shown candidate, direction %s" % _d)
    _svt += _sv_reader(SLOT["x_" + _d], _add_var("ax" + _d), comment="pessimistic x (-1 none), direction %s" % _d)
    _svt += _sv_reader(SLOT["L_" + _d], _add_var("il" if _d == "i" else "el"), comment="current level index, direction %s" % _d)
# S3 3.15.0: the vpm reader (pass-through, always assumed since 3.12.0, read by no GUI) now reads the card labels tl_<g>_vlb (same name, new body)
for _vn, _k in (("vwi", "vw"), ("vbi", "vb"), ("vlb", "vlb"), ("vyi", "vy"), ("G1", "G1"), ("Gc", "Gc")):
    _svt += _sv_reader(SLOT[_k], _add_var(_vn), comment="bridged variable tl_<g>_%s" % _vn)
_svt += _sv_reader(SLOT["pct"], _pct, comment="bridged price vs base price, percent")
_svt += "# weekly income (player variable tl_inc)\n%s = {\n\tvalue = 0\n\tevery_country = {\n\t\tlimit = { is_player = yes has_variable = tl_inc }\n\t\tadd = var:tl_inc\n\t}\n}\n" % SLOT["inc"]
_svt += "# G interval (design 3.2): G_lo = 0.9 G1, G_hi = 1.1 G1 + Gc\n%s = {\n\tvalue = %s\n\tmultiply = 0.9\n}\n" % (SLOT["glo"], SLOT["G1"])
_svt += "%s = {\n\tvalue = %s\n\tmultiply = 1.1\n\tadd = %s\n}\n" % (SLOT["ghi"], SLOT["G1"], SLOT["Gc"])
# S2 2.6: `modulo` (and possibly `floor`) work on a 32-bit integer: a pack >= 2^31 (any cell code >= 3 at digit 1e9, or the stale
# digit 1e11) wrapped, e.g. paper imports pack 19002323244 -> rec 0 "Max tariffs" in the marker tooltip (screenshot Oct 24 1865;
# 19002323244 - 4*2^32 = 1822454060, mod 10 = 0). Strip the digits >= 1e9 first (pack / 1e9 <= ~150), so every later step stays < 1e9.
def _dig(src, div, mod, default, name, cmt):
    return ("# %s\n%s = {\n\tvalue = %s\n\tif = {\n\t\tlimit = { %s > 0 }\n\t\tvalue = %s\n"
            "\t\tsubtract = {\n\t\t\tvalue = %s\n\t\t\tdivide = 1000000000\n\t\t\tfloor = yes\n\t\t\tmultiply = 1000000000\n\t\t}\n"
            "\t\tdivide = %s\n\t\tfloor = yes\n\t\tmodulo = %s\n\t}\n}\n") % (cmt, name, default, src, src, src, div, mod)
for _d in "ie":
    _pk = SLOT["pack_" + _d]
    _svt += _dig(_pk, 1, 10, 7, S(_d, "rec"), "recommended level index, 7 = Hold / none (dir %s)" % _d)
    _svt += _dig(_pk, 10, 10, 7, S(_d, "shown"), "level of the shown candidate, 7 = none")
    _svt += _dig(_pk, 100, 100, 99, S(_d, "cm"), "final code of candidate L-1, 99 = none")
    _svt += _dig(_pk, 10000, 100, 99, S(_d, "cp"), "final code of candidate L+1, 99 = none")
    _svt += _dig(_pk, 1000000, 10, 0, S(_d, "verb"), "verb of the shown candidate 1 Cut 2 Try 3 Raise")
    _svt += _dig(_pk, 10000000, 10, 0, S(_d, "mode"), "mode 0 required rise x*, 1 tolerance x+")
    for _c in ("cm", "cp"):
        _svt += "# posture / plausibility of the %s code\n%s = {\n\tvalue = %s\n\tdivide = 10\n\tfloor = yes\n}\n" % (_c, S(_d, _c + "P"), S(_d, _c))
        _svt += "%s = {\n\tvalue = %s\n\tmodulo = 10\n}\n" % (S(_d, _c + "L"), S(_d, _c))
    _L = SLOT["L_" + _d]
    _pkk, _rc = _pk, S(_d, "rec")
    _svt += "# marker state: 0 plain, 1 Go, 2 Test, 3 stale (stale digit 1e11 of the pack)\n%s = {\n\tvalue = 0\n" % S(_d, "ms")
    _svt += "\tif = {\n\t\tlimit = { %s >= 100000000000 }\n\t\tvalue = 3\n\t}\n" % _pkk
    for _cmp, _pp, _pv, _val in (("<", S(_d, "cmP"), 2, 1), ("<", S(_d, "cmP"), 3, 2), (">", S(_d, "cpP"), 2, 1), (">", S(_d, "cpP"), 3, 2)):
        _svt += "\telse_if = {\n\t\tlimit = { %s > 0 %s < 7 %s %s %s %s = %d }\n\t\tvalue = %d\n\t}\n" % (_pkk, _rc, _rc, _cmp, _L, _pp, _pv, _val)
    _svt += "}\n"
    _n0 = SLOT["n0_" + _d]
    _svt += "# |n0| of the shown candidate\n%s = {\n\tvalue = %s\n\tif = {\n\t\tlimit = { %s < 0 }\n\t\tmultiply = -1\n\t}\n}\n" % (S(_d, "abs"), _n0, _n0)
    _svt += "# |n0| as percent of weekly income\n%s = {\n\tvalue = 0\n\tif = {\n\t\tlimit = { %s > 0 }\n\t\tvalue = %s\n\t\tdivide = %s\n\t\tmultiply = 100\n\t}\n}\n" % (S(_d, "y"), SLOT["inc"], S(_d, "abs"), SLOT["inc"])
files["common/script_values/tl_values.txt"] += _svt

# stale mark: tl_stale_mark (reserved name, now defined). Called from tl_intent (root = player country, scope:g goods, scope:dir 1 import 2 export).
_w = Out()
_w.l("# tl_stale_mark: a level was clicked on a watched good -> add the stale digit (1e11) to the pack tl_<g>_ap<i|e>; the next tl_adv_run rewrites the pack and clears it.")
_w.o("tl_stale_mark")
for _dv, _dc in ((1, "i"), (2, "e")):
    _w.o("if")
    _w.l("limit = { scope:dir = %d }" % _dv)
    for _g in ALL:
        _n = "tl_%s_ap%s" % (_g, _dc)
        _w.o("if")
        _w.l("limit = { scope:g = g:%s has_variable = %s }" % (_g, _n))
        _w.o("if")
        _w.l("limit = { var:%s < 100000000000 }" % _n)
        _w.l("change_variable = { name = %s add = 100000000000 }" % _n)
        _w.l('debug_log = "tl STALE %s %s %s"' % (D, _g, _dc))
        _w.c()
        _w.c()
    _w.c()
_w.c()
files["common/scripted_effects/tl_effects.txt"] += "\n" + _w.text()

# S2 2.5 settings. tl_set = cap code + 4 x Raise on + 8 x export advice off; cap code 0 = 1 % (default), 1 = 0.5 %, 2 = 2 %, 3 = 5 %. Unset = all defaults.
# Decoded with floor / modulo (script-value syntax as in _dig). Called from sgui tl_set_chip with var:tl_int_lvl = chip number. Applies at the next weekly scan
# (tl_adv_run is not re-run from a click: it would clear the stale marks of clicked levels, and it must not run while a scan is rewriting the per-good inputs).
_w = Out()
_w.l("# tl_settings_apply: var:tl_int_lvl 1..4 cost cap 0.5 / 1 / 2 / 5 %, 5 toggle Raise, 6 toggle export advice, 7 automatic changes off, 8 rehearsal (S3 3.8.0), 9 live safe only, 10 clear the reversal locks (S3 3.9.0)")
_w.o("tl_settings_apply")
_w.o("if")
_w.l("limit = { NOT = { has_variable = tl_set } }")
_w.l(sv("tl_set", 0))
_w.c()
_w.o("if")
_w.l("limit = { var:tl_int_lvl >= 1 var:tl_int_lvl <= 4 }")
_w.l("set_variable = { name = tl_int_dir value = { value = var:tl_set modulo = 4 } }")
_w.l("change_variable = { name = tl_set subtract = var:tl_int_dir }")
for _k, _c in ((1, 1), (3, 2), (4, 3)):
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d }" % _k)
    _w.l("change_variable = { name = tl_set add = %d }" % _c)
    _w.c()
_w.c()
for _k, _dv, _b in ((5, 4, 4), (6, 8, 8)):
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d }" % _k)
    _w.l("set_variable = { name = tl_int_dir value = { value = var:tl_set divide = %d floor = yes modulo = 2 } }" % _dv)
    _w.o("if")
    _w.l("limit = { var:tl_int_dir = 1 }")
    _w.l("change_variable = { name = tl_set subtract = %d }" % _b)
    _w.c()
    _w.o("else")
    _w.l("change_variable = { name = tl_set add = %d }" % _b)
    _w.c()
    _w.c()
# S3 3.8.0 automatic changes: mode bits 16 x mode (0 off, 1 rehearsal; live modes are not reachable in this build). A click also marks the save as having stored a mode.
# S3 3.9.0: chip 9 live (safe only) = mode 2; any mode chip also sets tl_au_m2 (the one-time move to live never overrides a choice) and clears the
# "switched themselves off" notice. Chip 10 clears the reversal locks ("Auto won't touch").
_w.o("if")
_w.l("limit = { var:tl_int_lvl >= 7 var:tl_int_lvl <= 9 }")
_w.l("set_variable = { name = tl_int_dir value = { value = var:tl_set divide = 16 floor = yes modulo = 4 } }")
_w.l("change_variable = { name = tl_set subtract = { value = var:tl_int_dir multiply = 16 } }")
_w.o("if")
_w.l("limit = { var:tl_int_lvl = 8 }")
_w.l("change_variable = { name = tl_set add = 16 }")
_w.c()
_w.o("if")
_w.l("limit = { var:tl_int_lvl = 9 }")
_w.l("change_variable = { name = tl_set add = 48 }")   # S3 3.11.0: Live = mode 3 (with experiments)
_w.c()
_w.l(sv("tl_au_init", 1))
_w.l(sv("tl_au_m2", 1))
_w.l(sv("tl_au_m3", 1))
for _n in ("tl_au_killed", "tl_au_kret"):
    _w.o("if")
    _w.l("limit = { has_variable = %s }" % _n)
    _w.l("remove_variable = %s" % _n)
    _w.c()
_w.c()
_w.o("if")
_w.l("limit = { var:tl_int_lvl = 10 }")
for _g in ALL:
    _w.o("if")
    _w.l("limit = { has_variable = tl_%s_auk }" % _g)
    _w.l("remove_variable = tl_%s_auk" % _g)
    _w.c()
_w.l("clear_variable_list = tl_au_klist")
_w.l('debug_log = "tl AUTOUNLOCK %s"' % D)
_w.c()
# S2 2.7.2 Apply (Raymond, Dec 4 2026: "buttons next to each worth a try to let me implement their advice"). Chip k = 1000 + 2 x (index in ALL) + (0 import,
# 1 export). Applies the persisted recommendation (pack rec digit) only while the pack is a live Try (cell code 2..23, not stale), with the game's own effect
# set_import_tariff_level / set_export_tariff_level = { goods = g:x level = <key> } (common/treaty_articles/21_no_tariffs.txt:96-104; level keys
# common/journal_entries/00_trade_route_event_missions.txt:79-81). Then adds the stale digit so the card disappears until the next weekly check.
_LVKEY = ["max_tariffs", "high_tariffs", "low_tariffs", "no_tariffs_or_subventions", "low_subventions", "high_subventions", "max_subventions"]
_w.o("if")
_w.l("limit = { var:tl_int_lvl >= 1000 NOT = { has_variable = tl_off } }")   # S3 3.14.10: Apply does nothing while Trade Lab is off
for _gi, _g in enumerate(ALL):
    for _dv, _dc, _eff in ((0, "i", "set_import_tariff_level"), (1, "e", "set_export_tariff_level")):
        _n = "tl_%s_ap%s" % (_g, _dc)
        _w.o("if")
        _w.l("limit = { var:tl_int_lvl = %d has_variable = %s var:%s >= 2000000000 var:%s < 24000000000 }" % (1000 + 2 * _gi + _dv, _n, _n, _n))
        _w.l("set_variable = { name = tl_int_dir value = { value = var:%s subtract = { value = var:%s divide = 1000000000 floor = yes multiply = 1000000000 } modulo = 10 } }" % (_n, _n))
        for _lv in range(7):
            _w.o("if" if _lv == 0 else "else_if")
            _w.l("limit = { var:tl_int_dir = %d }" % _lv)
            _w.l("%s = { goods = g:%s level = %s }" % (_eff, _g, _LVKEY[_lv]))
            _w.c()
        _w.l("change_variable = { name = %s add = 100000000000 }" % _n)
        _w.l(sv("tl_%s_ab%s" % (_g, _dc), "var:tl_int_dir"))   # S3 3.10.0: Apply marker (level set), read by the next weekly level check
        if _dc == "i":   # S3 3.15.0: option B of a trade-off card (Apply B) = marker + 70 (tracker origin 7)
            _w.iff("has_variable = tl_%s_vta" % _g)
            _w.l("change_variable = { name = tl_%s_abi add = 70 }" % _g)
            _w.c()
        _w.l('debug_log = "tl APPLY %s %s %s lvl=%s pick=%s"' % (D, _g, _dc, V("tl_int_dir", "|0"), V("tl_%s_ab%s" % (_g, _dc), "|0")))
        _w.c()
    # S3 3.15.0 Apply A: chip 3000 + good index sets option A of a trade-off card (tl_<g>_vta) while the card is live; marker + 60 (tracker origin 6)
    _n = "tl_%s_api" % _g
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d has_variable = %s var:%s >= 2000000000 var:%s < 24000000000 has_variable = tl_%s_vta }" % (3000 + _gi, _n, _n, _n, _g))
    _w.l(sv("tl_int_dir", "var:tl_%s_vta" % _g))
    for _lv in range(7):
        _w.o("if" if _lv == 0 else "else_if")
        _w.l("limit = { var:tl_int_dir = %d }" % _lv)
        _w.l("set_import_tariff_level = { goods = g:%s level = %s }" % (_g, _LVKEY[_lv]))
        _w.c()
    _w.l("change_variable = { name = %s add = 100000000000 }" % _n)
    _w.l(sv("tl_%s_abi" % _g, "var:tl_int_dir"))
    _w.l("change_variable = { name = tl_%s_abi add = 60 }" % _g)
    _w.l('debug_log = "tl APPLY %s %s i lvl=%s pick=%s"' % (D, _g, V("tl_int_dir", "|0"), V("tl_%s_abi" % _g, "|0")))
    _w.c()
_w.c()
# S3 3.16.0: a click on a folded change (tracker rows): tli_oid = that change's id, or none when it was already open
_w.o("if")
_w.l("limit = { var:tl_int_lvl >= %d var:tl_int_lvl < %d }" % (tli_gen.ROW_CHIP_SLOT, tli_gen.ROW_CHIP_HIST + tli_gen.NH))
_w.l(sv("tli_oidn", 0))
for _k in range(1, tli_gen.NS + 1):
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d has_variable = tli_s%d_id }" % (tli_gen.ROW_CHIP_SLOT + _k, _k))
    _w.l(sv("tli_oidn", "var:tli_s%d_id" % _k))
    _w.c()
for _h in range(tli_gen.NH):
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d has_variable = tli_h%d_id }" % (tli_gen.ROW_CHIP_HIST + _h, _h))
    _w.l(sv("tli_oidn", "var:tli_h%d_id" % _h))
    _w.c()
_w.o("if")
_w.l("limit = { has_variable = tli_oid var:tli_oid = var:tli_oidn }")
_w.l(sv("tli_oid", 0))
_w.c()
_w.o("else")
_w.l(sv("tli_oid", "var:tli_oidn"))
_w.c()
_w.c()
# S3 3.14.9 (owner): chip 11 = Trade Lab on/off (master switch), chip 12 = Watch all goods on/off
_w.o("if")
_w.l("limit = { var:tl_int_lvl = 11 }")
_w.o("if")
_w.l("limit = { has_variable = tl_off }")
_w.o("if")   # off for at least one weekly pulse: end open evaluations, restart rings, Automatic waits 1 week
_w.l("limit = { has_variable = tl_off_n var:tl_off_n >= 1 }")
_w.l(sv("tl_off_back", 1))
_w.o("if")
_w.l("limit = { has_variable = tl_wk }")
_w.l(sv("tl_au_pause", "var:tl_wk"))
_w.l(cv("tl_au_pause", 2))
_w.c()
_w.c()
_w.l('debug_log = "tl ONOFF %s on weeks_off=%s"' % (D, V("tl_off_n", "|0")))
_w.l("remove_variable = tl_off")
_w.o("if")
_w.l("limit = { has_variable = tl_off_n }")
_w.l("remove_variable = tl_off_n")
_w.c()
_w.c()
_w.o("else")
_w.l(sv("tl_off", 1))
_w.l(sv("tl_off_n", 0))
_w.l('debug_log = "tl ONOFF %s off"' % D)
_w.c()
_w.c()
_w.o("if")
_w.l("limit = { var:tl_int_lvl = 12 }")
_w.o("if")
_w.l("limit = { has_variable = tl_wall_off }")
_w.l("remove_variable = tl_wall_off")
_w.c()
_w.o("else")
_w.l(sv("tl_wall_off", 1))
_w.c()
_w.c()
_w.l('debug_log = "tl SET %s chip=%s set=%s"' % (D, V("tl_int_lvl", "|0"), V("tl_set", "|0")))
_w.c()
files["common/scripted_effects/tl_effects.txt"] += "\n" + _w.text()

# S2 2.5 mute: var:tl_int_lvl = index of the good in ALL. Toggles membership of the player list tl_mute_list and patches the cell code (digits 1e9..1e10)
# of both packs at once (muted = 99; unmute = 0 plus the stale digit, the advisor rewrites it at the next scan).
_w = Out()
_w.l("# tl_mute_apply: toggle the mute of one good (var:tl_int_lvl = its index in the goods list of generate.py)")
_w.o("tl_mute_apply")
for _i, _g in enumerate(ALL):
    _w.o("if")
    _w.l("limit = { var:tl_int_lvl = %d }" % _i)
    for _on in (True, False):
        _w.o("if" if _on else "else")
        if _on:
            _w.l("limit = { NOT = { is_target_in_variable_list = { name = tl_mute_list target = g:%s } } }" % _g)
            _w.l("add_to_variable_list = { name = tl_mute_list target = g:%s }" % _g)
        else:
            _w.l("remove_list_variable = { name = tl_mute_list target = g:%s }" % _g)
        _w.l('debug_log = "tl MUTE %s %s %s"' % (D, _g, "on" if _on else "off"))
        for _d in "ie":
            _n = "tl_%s_ap%s" % (_g, _d)
            _w.o("if")
            _w.l("limit = { has_variable = %s }" % _n)
            _w.l("set_variable = { name = tl_int_dir value = { value = var:%s divide = 1000000000 floor = yes modulo = 100 } }" % _n)
            _w.l("change_variable = { name = %s add = { value = var:tl_int_dir multiply = -1000000000 } }" % _n)
            if _on:
                _w.l("change_variable = { name = %s add = 99000000000 }" % _n)
            else:
                _w.o("if")
                _w.l("limit = { var:%s < 100000000000 }" % _n)
                _w.l("change_variable = { name = %s add = 100000000000 }" % _n)
                _w.c()
            _w.c()
        _w.c()
    _w.c()
_w.c()
files["common/scripted_effects/tl_effects.txt"] += "\n" + _w.text()
# decoders of the advisor summary tl_adv_pk = Go + 100 x Test (the GUI has no modulo); the free reserved slots svx15 / svx16
files["common/script_values/tl_values.txt"] += (
    "\n# S2 2.5: Go count / Test count of the last advisor run (player variable tl_adv_pk = Go + 100 x Test)\n"
    "tl_svx15 = {\n\tvalue = 0\n\tevery_country = {\n\t\tlimit = { is_player = yes has_variable = tl_adv_pk }\n\t\tadd = { value = var:tl_adv_pk modulo = 100 }\n\t}\n}\n"
    "tl_svx16 = {\n\tvalue = 0\n\tevery_country = {\n\t\tlimit = { is_player = yes has_variable = tl_adv_pk }\n\t\tadd = { value = var:tl_adv_pk divide = 100 floor = yes modulo = 100 }\n\t}\n}\n")

# ---- marker tooltip loc keys (localization/english/tl_l_english.yml) ----
_PSET = "GetPlayer.MakeScope.Var('tl_set').GetValue"
# ---- S3 3.4.1: ALL wording of the import cards, their hover and the import tariff-bar hover (card spec v3, owner 2026-12-04, not yet approved).
# Proven pieces (GAME = the game folder):
#   formats: #P green bold gui/textformatting.gui:197 (positive_value :193), #N red bold :188 (negative_value :184), #blue_value :227, #grey :35, #b :312
#   text icons: @green_checkmark! gui/map_list_panel.gui:1240 + localization/english/companies_l_english.yml:41; @red_cross! gui/construction_queue.gui:771 (raw_text);
#               @arrow_up! / @arrow_down! gui/map_markers.gui:812 / :820 (raw_text), localization/english/interfaces_l_english.yml:832 / :833
#   glyphs: the arrow "→" localization/english/interfaces_l_english.yml:7065 and :2168; "~" (about) interfaces_l_english.yml:4876
#   number format |D (whole number; vanilla money lines use it: gui/budget_panel.gui:253 "@money![GetPlayer.GetIncomeTaxIncome|D+=]")
#   Not used (0 hits in vanilla loc and gui): a gear glyph or icon (FOR INDUSTRY has colour only), "≈", "▲", "▼", "✓", "➜".
CARD_WORDS = dict(
    lv=["Max tariff", "High tariff", "Low tariff", "None", "Low subvention", "High subvention", "Max subvention"],
    title="#b %s#! imports",
    tag_saves="@green_checkmark! #P SAVES MONEY#!",
    tag_ind="#blue_value FOR INDUSTRY#!",
    tag_short="#blue_value FOR A SHORTAGE#!",   # S3 3.12.0 shortage hint
    short_none="%s is short. Even maximum subsidies would not bring more imports: %s.",
    short_why={1: "traders still lose money", 2: "no free trade capacity", 3: "no trade hub", 4: "the law doesn't allow it"},
    tag_trap="@red_cross! #N TRAP#!",
    # S3 3.15.0 two labels per option (owner Dec 7 2026, mock-up "1. Advice tab"): country (Net W, bad case W_low) and treasury (settled treasury T),
    # each against the floor min(1,000, 1% of weekly income)
    lab_c={1: "#P GOOD FOR THE COUNTRY#!", 2: "#blue_value PROBABLY GOOD FOR THE COUNTRY#!", 3: "#grey ABOUT EVEN FOR THE COUNTRY#!", 4: "#N BAD FOR THE COUNTRY#!"},
    lab_t={1: "#P SAVES MONEY#!", 2: "#grey ABOUT EVEN#!", 3: "#N COSTS MONEY#!"},
    lab_tip="Two labels, each against a floor of @money!1,000 a week or 1% of your weekly income, the lower.\n"
            "#b Country#! (Net: buyers, producers and treasury together): Good = Net above the floor, and not negative even in the bad case. "
            "Probably good = Net above the floor, but negative in the bad case. About even = within the floor either way. Bad = Net below minus the floor.\n"
            "#b Treasury#! (settled week): Saves money, About even or Costs money, against the same floor.",
    tof_tag="#b TRADE-OFF: YOU PICK#!",
    tof_note="#grey The best option for the treasury and the best for the country are different. Automatic changes leave this to you.#!",
    tof_line="Treasury %s a week · #b Net#! %s a week",
    floor_note="#grey Changes under @money!1,000 a week (or 1% of income, the lower) are not shown.#!",
    arrow="→",
    about="~",
    up="@arrow_up!", down="@arrow_down!", zero="#grey 0#!",
    # reason phrases (one per card; mapping in the S3 3.4.1 card section)
    ph_tar_hold="Tariff income. Imports hold.",
    ph_tar_shrink="Tariff income. Imports shrink.",
    ph_tar_stop="Tariff income for a while, then imports stop.",
    ph_sub_hold="Subsidy ends. Imports hold.",
    ph_sub_shrink="Subsidy ends. Imports shrink.",
    ph_sub_stop="Subsidy ends. Imports stop in about 12 weeks.",
    ph_cheap_rng="Cheaper %s. Imports grow by up to %s.",   # S3 3.5.0: X = forecast v3 ceiling (yc, 13 weeks, demand as now)
    ph_cheap="Cheaper %s. Imports may grow.",
    ph_strat="Treasury pays so buyers get cheaper %s.",
    ph_start="Nobody imports this yet. A subsidy may start it.",
    ph_start_rng="Nobody imports this yet. If traders start it, imports can reach up to %s in 13 weeks.",   # S3 3.6.2: X = yc (forecast v3 ceiling, or shortage gap)
    ph_short="Fills a shortage.",
    # S3 3.5.1 trap cards: the line that names the losing number (owner Dec 5 2026: a trap card showed a green Net and no reason)
    tr_tre="Treasury loses %s a week.",
    tr_gov=" The government buys %s and pays more.",
    tr_ind="Your industry loses more than the treasury gains.",
    tr_13="Treasury loses over the first 13 weeks.",
    g_even="#grey about even#!",
    # S3 3.14.2: one grey line under the Net row of a card whose volume holds but whose low end the replacement rule lowered (tl_<g>_vwl = Net at the low end)
    lo_imp="#grey If imports get pushed out by other trade: Net about#!",
    lo_exp="#grey If exports get pushed out by other trade: Net about#!",   # exports have no cards yet (paused); kept so the wording is fixed
    lo_wk="#grey a week#!",   # Net under a tenth of one of its three parts
    # the 2 x 2 grid
    g_whole="#grey Buyers and producers are for the whole market, including other countries.#!",   # S3 3.14.5 (review H11)
    g_tre="Treasury", g_buy="Buyers", g_pro="Producers", g_net="Net", g_week=" a week",
    # hover of a card
    tt_wtrap="Treasury gains for a while, but your industry loses more.",
    tt_now="Right now the game shows %s a week.",
    tt_split="%s %s   Government buying %s",
    tt_tariff="Tariff income", tt_bill="Subsidy bill", tt_mixed="Tariffs and subsidies",
    tt_gov="Government buys about %s a week.",
    tt_bad="Bad case: treasury %s a week.",
    tt_bad0="Bad case: the treasury does not lose.",
    tt_pm="Reaches industry: %s (measured).",
    tt_pm0="Reaches industry: assumed 60 to 100%.",
    tt_end="This week's money. Estimate, not a promise.",
    # tariff-bar hover (import direction)
    bar_head="#b Trade Lab#!",
    bar_money="Treasury %s   Net %s a week",
)
def cw_signed(x, negx, pre=""):
    """(positive, negative, zero) texts of a coloured money number with an up / down marker"""
    W = CARD_WORDS
    return ("%s #P %s@money![%s|D]#!" % (W["up"], pre, x), "%s #N %s@money![%s|D]#!" % (W["down"], pre, negx), W["zero"])
# S3 3.4.0 / 3.4.1: pack range tests of the v2 import pack (see v2_ui_import). Flag digit 1e8:
#   on a Go code or the trap code 25: 1 treasury-gains-but-country-loses trap, 4 trade stops (5 = both)
#   on a Test code: 2 strategic, 3 strategic for a shortage (S3 3.12.0: always shown, never taken by automatic changes)
# Trap packs (code 25) carry the trap's target level in the "shown" digit: 25e9 + F x 1e8 + 994007 + 10 x target (tl_fx29, wl < wL always).
V2_GO_CODES = [2, 4, 6, 12, 18, 20, 22]
V2_TEST_CODES = [3, 5, 7, 13, 19, 21, 23]
V2_CODE_LVL = {2: 0, 3: 0, 4: 1, 5: 1, 6: 2, 7: 2, 12: 3, 13: 3, 18: 4, 19: 4, 20: 5, 21: 5, 22: 6, 23: 6}
V2_LVL_START = [2, 4, 6, 12, 18, 20, 22]   # first cell code of each target level
_E9, _E8 = 1000000000, 100000000
def _orl(xs):
    e = xs[0]
    for x in xs[1:]:
        e = "Or(%s, %s)" % (e, x)
    return e
def _merge(rs):
    rs = sorted(rs)
    o = [list(rs[0])]
    for lo, hi in rs[1:]:
        if lo == o[-1][1]:
            o[-1][1] = hi
        else:
            o.append([lo, hi])
    return [tuple(r) for r in o]
def v2_ranges(kind):
    """list of [lo, hi) pack ranges for kind go, test, strat, stop, wtrap, ttlt3 (trap target a tariff), ttgtK (trap target K)"""
    if kind == "go":
        return _merge([(c * _E9, (c + 1) * _E9) for c in V2_GO_CODES])
    if kind == "test":
        return _merge([(c * _E9, (c + 1) * _E9) for c in V2_TEST_CODES])
    if kind == "strat":   # S3 3.12.0: flag 2 strategic, 3 strategic for a shortage
        return [(c * _E9 + 2 * _E8, c * _E9 + 4 * _E8) for c in V2_TEST_CODES]
    if kind == "short":
        return [(c * _E9 + 3 * _E8, c * _E9 + 4 * _E8) for c in V2_TEST_CODES]
    if kind == "stop":
        return [(c * _E9 + 4 * _E8, (c + 1) * _E9) for c in V2_GO_CODES + [25]]
    if kind == "wtrap":
        return [(25 * _E9 + _E8, 25 * _E9 + 2 * _E8), (25 * _E9 + 5 * _E8, 25 * _E9 + 6 * _E8)]
    if kind == "ttlt3":
        return [(25 * _E9 + f * _E8 + 994007 - 0.5, 25 * _E9 + f * _E8 + 994027 + 0.5) for f in (0, 1, 4, 5)]
    if kind.startswith("ttgt"):
        k = int(kind[4:])
        return [(25 * _E9 + f * _E8 + 994007 + 10 * k - 0.5, 25 * _E9 + f * _E8 + 994007 + 10 * k + 0.5) for f in (0, 1, 4, 5)]
    if kind.startswith("tgt"):
        k = int(kind[3:])
        return _merge([(c * _E9, (c + 1) * _E9) for c in V2_CODE_LVL if V2_CODE_LVL[c] == k])
    raise KeyError(kind)
def _num(k): return ("%d" % k) if k == int(k) else ("%.1f" % k)
def v2_in(ge_f, lt_f, kind):
    return _orl(["And(%s, %s)" % (ge_f(_num(lo)), lt_f(_num(hi))) for lo, hi in v2_ranges(kind)])
def _v2_bar_tt():
    """S3 3.4.1: tariff-bar hover of the import direction (goods scope), the card's wording in short: tag, level change, Treasury and Net"""
    W = CARD_WORDS
    pk, n0, vw = SLOT["pack_i"], SLOT["n0_i"], SLOT["vw"]
    g_ = lambda k: GE(pk, k)
    l_ = lambda k: LT(pk, k)
    go, test, strat, wtrap = v2_in(g_, l_, "go"), v2_in(g_, l_, "test"), v2_in(g_, l_, "strat"), v2_in(g_, l_, "wtrap")
    rec, shown, L = S("i", "rec"), S("i", "shown"), SLOT["L_i"]
    def lvl(slot):
        e = "'?'"
        for k in range(6, -1, -1):
            e = "Select_CString(%s, '%s', %s)" % (EQ(slot, k), W["lv"][k], e)
        return e
    def signed(slot, key, pre):
        p, n, z = cw_signed(SV(slot), _mul(slot, -1), pre)
        _k(key + "_p", p)
        _k(key + "_n", n)
        return "[SelectLocalization(%s, '%s_p', SelectLocalization(%s, '%s_n', 'tl_tt_z'))]" % (GE(slot, 0.5), key, LT(slot, -0.5), key)
    pre = "[Select_CString(%s, '%s', '')]" % (test, W["about"])
    saves = "Or(%s, And(%s, %s))" % (go, "Not(%s)" % strat, GE(n0, 0))
    # S3 3.15.0: the two labels of the card (tl_<g>_vlb via the goods-scope reader) replace SAVES MONEY / FOR INDUSTRY
    lb = SV(SLOT["vlb"])
    ec, et = "'tl_lab_none'", "'tl_lab_none'"
    for c in (4, 3, 2, 1):
        ec = "SelectLocalization(%s, 'tl_lab_c%d', %s)" % (OR(AND(GT_(lb, 10 * c - 0.5), LT_(lb, 10 * c + 9.5)), AND(GT_(lb, 100 + 10 * c - 0.5), LT_(lb, 100 + 10 * c + 9.5))), c, ec)
    for t in (3, 2, 1):
        e = None
        for v in [r + 10 * c + t for r in (0, 100) for c in (1, 2, 3, 4)]:
            x = "EqualTo_CFixedPoint(%s, '(CFixedPoint)%d')" % (lb, v)
            e = x if e is None else OR(e, x)
        et = "SelectLocalization(%s, 'tl_lab_t%d', %s)" % (e, t, et)
    _k("tl_tt_rec_i", "%s [%s]  [%s]\\n[%s] %s #b [%s]#!\\n%s" % (
        W["bar_head"], ec, et, lvl(L), W["arrow"], lvl(rec), W["bar_money"] % (signed(n0, "tl_tt_tre", pre), signed(vw, "tl_tt_net", pre))))
    _k("tl_tt_trap_i", "%s %s\\n[%s] %s #N [%s]#![AddLocalizationIf(%s, 'tl_tt_wtrap')]\\n%s" % (
        W["bar_head"], W["tag_trap"], lvl(L), W["arrow"], lvl(shown), wtrap, W["bar_money"] % (signed(n0, "tl_tt_xtre", ""), signed(vw, "tl_tt_xnet", ""))))
    _k("tl_tt_tag_s", W["tag_saves"])
    _k("tl_tt_tag_f", W["tag_ind"])
    _k("tl_tt_z", W["zero"])
    _k("tl_tt_wtrap", "\\n" + W["tt_wtrap"])
def GT_(v, k): return "GreaterThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (v, k)
def LT_(v, k): return "LessThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (v, k)
def _geq(v, k): return "GreaterThanOrEqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (v, k)
def _ltq(v, k): return "LessThan_CFixedPoint(%s, '(CFixedPoint)%s')" % (v, k)
def _orl16(xs):
    e = xs[0]
    for x in xs[1:]:
        e = "Or(%s, %s)" % (e, x)
    return e
# S3 3.8.0: tl_set = low bits (cap code + 4 x Raise + 8 x export off, < 16) + 16 x auto mode (0..3); the GUI has no modulo, so test each 16-block
RAISE_ON_L = _orl16(["And(%s, %s)" % (_geq(_PSET, 16 * m + lo), _ltq(_PSET, 16 * m + lo + 4)) for m in range(4) for lo in (4, 12)])
EXPOFF_L = _orl16(["And(%s, %s)" % (_geq(_PSET, 16 * m + 8), _ltq(_PSET, 16 * m + 16)) for m in range(4)])
_LV = ["Max tariffs", "High tariffs", "Low tariffs", "No tariffs", "Low subventions", "High subventions", "Max subventions"]
def SELL(slot, mapping, default):
    e = "'%s'" % default
    for k in sorted(mapping, reverse=True):
        e = "SelectLocalization(%s, '%s', %s)" % (EQ(slot, k), mapping[k], e)
    return e
def LVL(slot, off):  # level name of (value of slot + off)
    return SELL(slot, {k: _LV[k + off] for k in range(7) if 0 <= k + off <= 6}, "?")
_POST = {0: "Unknown", 1: "Blocked", 2: "Go", 3: "Test", 4: "Avoid"}
_PLA = {1: " · likely", 2: " · possible", 3: " · unlikely"}
def _plaus(P, Lp):
    e = SELL(Lp, _PLA, "")
    return "SelectLocalization(%s, ' · no fiscal effect', %s)" % (AND(EQ(P, 4), EQ(Lp, 0)), e)
_AGE = "Subtract_CFixedPoint(GetPlayer.MakeScope.Var('tl_wk').GetValue, GetPlayer.MakeScope.Var('tl_scan_done_wk').GetValue)"
_SCAN = "GetPlayer.MakeScope.Var('tl_scan_done_wk').IsSet"
_TT = []
def _k(name, text):
    assert '"' not in text
    _TT.append(' %s:0 "%s"\n' % (name, text))
_cm = lambda x: x
# S2 2.7: plain-language hover (Raymond, Dec 4 2026: "ELI5, no acronyms"). Three lines: what to do / why in money and goods / how sure.
# The numbers and the decision are unchanged; the S2 2.6 technical lines are in the journal entry details (Show details).
_ELI = ["the highest tariff", "a high tariff", "a low tariff", "no tariff", "a small subsidy", "a big subsidy", "the biggest subsidy"]
def ELVL(slot):
    return SELL(slot, {k: _ELI[k] for k in range(7)}, "?")
def _mul(slot, k): return "Multiply_CFixedPoint(%s, '(CFixedPoint)%s')" % (SV(slot), k)
for _d in "ie":
    _nm = "imports" if _d == "i" else "exports"
    _pk = SLOT["pack_" + _d]; _rec = S(_d, "rec"); _L = SLOT["L_" + _d]
    _cmP, _cpP = S(_d, "cmP"), S(_d, "cpP")
    _ms = S(_d, "ms"); _x = SLOT["x_" + _d]; _n0 = SLOT["n0_" + _d]
    _blk = AND(AND(OR(EQ(_cmP, 1), EQ(_cmP, 9)), OR(EQ(_cpP, 1), EQ(_cpP, 9))), NOT(AND(EQ(_cmP, 9), EQ(_cpP, 9))))
    _trap = AND(GE(_pk, 25000000000), LT(_pk, 26000000000))
    # state order: no data, export advice off, changed since the check, blocked, suggestion, trap, nothing to do
    _body = "SelectLocalization(%s, 'tl_tt_nodata', SelectLocalization(%s, 'tl_tt_stale', SelectLocalization(%s, 'tl_tt_blocked', SelectLocalization(%s, 'tl_tt_rec_%s', SelectLocalization(%s, 'tl_tt_trap_%s', 'tl_tt_hold')))))" % (
        EQ(_pk, 0), EQ(_ms, 3), _blk, LT(_rec, 7), _d, _trap, _d)
    if _d == "e":
        # S3 3.4.0 (owner, 2026-12-04): export advice is paused; the export marker always says so (no old or new export advice anywhere)
        _k("tl_tt_e", "#b Trade Lab: export advice is paused for now.#!\\nOnly imports get advice at the moment.")
    else:
        _k("tl_tt_" + _d, "[%s][AddLocalizationIf(%s, 'tl_tt_late')]" % (_body, AND(_SCAN, _geq(_AGE, 3))))
    if _d == "i":
        _v2_bar_tt()
        continue
    _k("tl_tt_rec_" + _d, "#b Trade Lab: change to#! [SelectLocalization(%s, 'tl_tt_lvt_%s', SelectLocalization(%s, 'tl_tt_lvn_%s', 'tl_tt_lvs_%s'))]\\n[SelectLocalization(%s, 'tl_tt_cost_%s', SelectLocalization(%s, 'tl_tt_earn_%s', 'tl_tt_free_%s'))][AddLocalizationIf(%s, 'tl_tt_g')]\\n[SelectLocalization(%s, 'tl_tt_sure', 'tl_tt_maybe')]" % (
        LT(_rec, 3), _d, EQ(_rec, 3), _d, _d, LT(_n0, -0.5), _d, GE(_n0, 0.5), _d, _d, GE(SLOT["ghi"], 0.5), EQ(_ms, 1)))
    _radj = SELL(_rec, {0: "max", 1: "high", 2: "low", 4: "low", 5: "high", 6: "max"}, "")
    _dw = "#blue import#!" if _d == "i" else "#purple export#!"
    _k("tl_tt_lvt_" + _d, "[%s] %s #gold tariff#!" % (_radj, _dw))
    _k("tl_tt_lvn_" + _d, "no %s #gold tariff#! or #cyan subvention#!" % _dw)
    _k("tl_tt_lvs_" + _d, "[%s] %s #cyan subvention#!" % (_radj, _dw))
    _k("tl_tt_cost_" + _d, "It costs the treasury about @money![%s|0] a week. [SelectLocalization(%s, 'tl_tt_never', 'tl_tt_need_%s')]" % (_mul(_n0, -1), LT(_x, 0), _d))
    _k("tl_tt_need_" + _d, "It pays for itself if %s grow by about [%s|0] a week or more." % (_nm, SV(_x)))
    _k("tl_tt_earn_" + _d, "It brings in about @money![%s|0] a week. [SelectLocalization(%s, 'tl_tt_alls_%s', 'tl_tt_tol_%s')]" % (SV(_n0), LT(_x, 0), _d, _d))
    _k("tl_tt_tol_" + _d, "It stays worth it unless %s drop by more than [%s|0] a week." % (_nm, SV(_x)))
    _k("tl_tt_alls_" + _d, "It stays worth it even if all %s stop." % _nm)
    _k("tl_tt_free_" + _d, "It costs nothing today, because you %s almost none right now." % ("import" if _d == "i" else "export"))
    _k("tl_tt_trap_" + _d, "#b Trade Lab: keep it as it is#!\\n[SelectLocalization(%s, 'tl_tt_trapadd_%s', SelectLocalization(%s, 'tl_tt_trapraise_%s', 'tl_tt_trapcut_%s'))] would show about @money![%s|0] a week more, but your government and army would pay more for what they buy: overall you could lose up to @money![%s|0] a week.\\nHow sure: fairly sure." % (
        EQ(_L, 3), _d, LT(_L, 3), _d, _d, SV(_n0), SV(_x)))
    _k("tl_tt_trapadd_" + _d, "Adding an %s #gold tariff#!" % _dw)
    _k("tl_tt_trapraise_" + _d, "A higher %s #gold tariff#!" % _dw)
    _k("tl_tt_trapcut_" + _d, "Cutting the %s #cyan subvention#!" % _dw)
_k("tl_tt_trapadd", "Adding a tariff")
_k("tl_tt_trapraise", "A higher tariff")
_k("tl_tt_trapcut", "Cutting the subsidy")
_k("tl_tt_g", " Your government and army use about [%s|0] to [%s|0] a week." % (SV(SLOT["glo"]), SV(SLOT["ghi"])))
_k("tl_tt_never", "It may never pay for itself.")
_k("tl_tt_sure", "How sure: fairly sure.")
_k("tl_tt_maybe", "Experiment: this is an untested estimate. Try it and check again in a few weeks.")
_k("tl_tt_hold", "#b Trade Lab: no change needed#!\\nNo change would earn or save you enough to matter.")
_k("tl_tt_expoff", "#b Trade Lab: advice on exports is off#!\\nTurn it on in the Trade Lab journal entry.")
_k("tl_tt_nodata", "#b Trade Lab: no advice yet#!\\nI check your market once a week; the first check runs soon.")
_k("tl_tt_stale", "#b Trade Lab: you changed this#!\\nI will look at it again at next week's check.")
_k("tl_tt_blocked", "#b Trade Lab: no advice#!\\n[Select_CString(GetPlayer.MakeScope.Var('tl_not_owner').IsSet, 'You trade inside another country market, so its tariffs apply.', 'This good is muted, or its level cannot be changed.')]")
_k("tl_tt_late", "\\n(Last check was [%s|0] weeks ago; the weekly check may have stopped.)" % _AGE)
TT_LOC = "".join(_TT)

# ---------------- level bar gui ----------------
bp = gread("gui/budget_panel.gui").splitlines()
SPAN_FIRST, SPAN_LAST = 1739, 2029
span = bp[SPAN_FIRST - 1:SPAN_LAST]
assert "SET LEVEL BAR (export" in span[0] and span[-1] == "\t}", (span[0], span[-1])
assert any(l.startswith("\ttype set_level_bar_export_tariffs") for l in span)
assert any(l.startswith("\ttype set_level_bar_import_tariffs") for l in span)
# Step 5. (a) intent hook: a SECOND onclick after each of the 14 vanilla setter onclicks (probe P5 PASS: vanilla click still applies;
# vanilla precedent gui/add_wargoal_panel.gui:465-466). (b) trailing tracked-marker icon in both bar types.
# GUI ScriptValue on a scope: gui/journal_entry_widgets/ep2_japan_widgets.gui:159 (Character.GetHomeState.MakeScope.ScriptValue('..')
# inside LessThan_CFixedPoint) and workshop 3814823352 gui/00_smart_trade.gui:45 (Article.MakeScope.ScriptValue('..') in GreaterThan_CFixedPoint).
# Texture checkmark.dds: gui/add_wargoal_panel.gui:139 (icon in a type). raw_tooltip: gui/console.gui:189.
out = []
counts = {"Export": 0, "Import": 0}
cur = None
_last_enabled = None
_vanilla_setters = []
for l in span:
    if l.startswith("\ttype set_level_bar_export_tariffs"): cur = "Export"
    if l.startswith("\ttype set_level_bar_import_tariffs"): cur = "Import"
    m = re.match(r"^(\t+)onclick = \"\[Execute\( (GetPlayer\.Set%sTariffs\w+|GetPlayer\.Set%sSubventions\w+)\(Goods\.Self\) \)\]\"$" % (cur, cur), l) if cur else None
    out.append(l)
    _me = re.match(r"^\t+enabled = \"\[(.*)\]\"$", l)
    if _me: _last_enabled = _me.group(1)
    _ma = re.match(r"^(\t+)alpha = \"\[TransparentIfFalse\(", l)
    if _ma and cur == "Import":   # S3 3.4.0: no gold mark on the export bar (export advice paused)
        _bd = "i" if cur == "Import" else "e"
        _lv = counts[cur] - 1
        _vis = "And(And(%s, %s), And(Not(%s), %s))" % (WATCHED, EQ(S(_bd, "rec"), _lv), EQ(S(_bd, "ms"), 3), _last_enabled)
        _ti = _ma.group(1)
        out += [_ti + "icon = {", _ti + "\tsize = { 22 2 }", _ti + "\tparentanchor = bottom|hcenter", _ti + "\talwaystransparent = yes",
                _ti + "\ttexture = \"gfx/interface/backgrounds/white.dds\"", _ti + "\tcolor = { 1 0.85 0.2 1 }",
                _ti + "\tvisible = \"[%s]\"" % _vis, _ti + "}"]
    if m:
        lvl = counts[cur]; counts[cur] += 1
        assert m.group(2) == "GetPlayer." + _setters(cur)[lvl], (m.group(2), cur, lvl)
        _vanilla_setters.append(l)
        out.append(("%sonclick = \"[GetScriptedGui('tl_intent').Execute(GuiScope.SetRoot(GetPlayer.MakeScope)"
                    ".AddScope('g', Goods.MakeScope).AddScope('lvl', MakeScopeValue('(CFixedPoint)%d'))"
                    ".AddScope('dir', MakeScopeValue('(CFixedPoint)%d')).End)]\"") % (m.group(1), lvl, 1 if cur == "Import" else 2))
assert counts == {"Export": 7, "Import": 7}, counts
assert len(_vanilla_setters) == 14
def _tl_icons(d):
    ms = S(d, "ms")
    conds = [("clock.dds", EQ(ms, 3)), ("upgrade_arrow.dds", EQ(ms, 1)), ("trend_up.dds", EQ(ms, 2)),
             ("checkmark.dds", AND(NOT(EQ(ms, 1)), AND(NOT(EQ(ms, 2)), NOT(EQ(ms, 3)))))]
    o = []
    for tex, c in conds:
        o += ["\t\t\ticon = {", "\t\t\t\tsize = { 14 14 }",
              "\t\t\t\ttexture = \"gfx/interface/icons/generic_icons/%s\"" % tex,
              "\t\t\t\tvisible = \"[And(%s, %s)]\"" % (WATCHED, c),
              "\t\t\t\ttooltip = \"tl_tt_%s\"" % d,
              "\t\t\t}"]
    return o
_stamp = [
    "\t\t\ttextbox = {",
    "\t\t\t\traw_text = \"TL %s\"" % BUILD.split()[-1],
    "\t\t\t\tsize = { 36 14 }",
    "\t\t\t\talwaystransparent = yes",
    "\t\t\t\tusing = fontsize_xsmall",
    "\t\t\t}",
]
# trailing item of each bar type: small horizontal container (import also carries the build stamp: proves the override loaded)
_tail_imp = ["", "\t\t### TL tracked marker", "\t\tflowcontainer = {", "\t\t\tignoreinvisible = yes"] + _tl_icons("i") + ["\t\t}", "\t}"]
_tail_exp = ["", "\t\t### TL tracked marker", "\t\tflowcontainer = {", "\t\t\tignoreinvisible = yes"] + _tl_icons("e") + ["\t\t}", "\t}"]
_closes = [i for i, l in enumerate(out) if l == "\t}"]
assert len(_closes) == 2, _closes   # export type close, import type close
out[_closes[1]:_closes[1] + 1] = _tail_imp
out[_closes[0]:_closes[0] + 1] = _tail_exp
files["gui/000_tl_level_bar.gui"] = (
    "# Trade Lab: verbatim copy of vanilla set_level_bar_export/import_tariffs (gui/budget_panel.gui lines 1739-2029, 1.15.3)\n"
    "# plus a second onclick per setter (tl_intent), a tracked marker icon and a build stamp. First-loaded wins, this file sorts early.\n"
    "types tl_level_bar_types\n{\n" + "\n".join(out) + "\n}\n")

# ---------------- journal widget (step 4: scorecard) ----------------
# Evidence for every GUI function used (all grep hits in GAME gui):
#  Var('x').GetValue / .IsSet via JournalEntry.GetCountry.MakeScope : gui/journal_entry_widgets/ep2_japan_widgets.gui:255,273 (MakeScope.Var) and :506 (MakeScope.GetList)
#  GreaterThan_CFixedPoint/LessThan_/EqualTo_ : gui/add_wargoal_panel.gui:64, battle.gui:1386, battle.gui:1464; Subtract_/Multiply_CFixedPoint : politics_panel_types.gui:1420
#  Select_CString : gui/character_panel.gui:367; And/Or/Not : journal_entry_widgets/custom_widgets.gui:30; formats |0 battle.gui:455, |%0 building_details_panel.gui:346,
#  |+K building_details_panel.gui:1363, |+%1 budget_panel.gui:1152 ; raw_tooltip : gui/console.gui:189 ; block/blockoverride in types : rlit_widgets.gui:13,28
#  Row visibility: no GUI list-membership function exists in game gui (0 hits), so rows test tl_<g>_rn > 0 (tl_week sets rn >= 1 only while watched, 0 otherwise).
#  No goods-from-key accessor in game gui (0 hits for GetGoods('..')) -> no per-row pin buttons.
import glob as _glob
_LOC = "".join(open(_f, encoding="utf-8-sig", errors="ignore").read() for _f in _glob.glob(os.path.join(GAME, "localization", "english", "*.yml")))
for _g in ALL:
    assert re.search(r"^ %s:\d* " % re.escape(_g), _LOC, re.M), _g

def JV(n): return "JournalEntry.GetCountry.MakeScope.Var('%s')" % n
def isset(n): return JV(n) + ".IsSet"
def val(n): return JV(n) + ".GetValue"
def _cf(x): return "'(CFixedPoint)%s'" % x
def gt(a, x): return "GreaterThan_CFixedPoint(%s, %s)" % (a, _cf(x))
def lt(a, x): return "LessThan_CFixedPoint(%s, %s)" % (a, _cf(x))
def eq(a, x): return "EqualTo_CFixedPoint(%s, %s)" % (a, _cf(x))
def sub(a, b): return "Subtract_CFixedPoint(%s, %s)" % (a, b)
def AND(a, b): return "And(%s, %s)" % (a, b)
def OR(a, b): return "Or(%s, %s)" % (a, b)
def NOT(a): return "Not(%s)" % a
def SEL(c, a, b): return "Select_CString(%s, %s, %s)" % (c, a, b)
def Q(t): return "'%s'" % t
def fmt(n, f): return "[%s|%s]" % (val(n), f)
def GV(name): return fmt(name, "0")

LVL_NAMES = ["Max", "High", "Low", "None", "S-Low", "S-High", "S-Max"]
def lvl_expr(var):
    e = Q("?")
    for i in range(6, -1, -1):
        e = SEL(eq(val(var), i), Q(LVL_NAMES[i]), e)
    return e
def mism(r, b):
    d = sub(val(r), val(b))
    return SEL(isset(b), SEL(OR(gt(d, "0.005"), lt(d, "-0.005")), Q("!"), Q("")), Q(""))

DASH = "—"
def cell(w, tip, cond=None, ta="", tb=DASH, static=None):
    o = ["\t\ttl_cell = {",
         "\t\t\tblockoverride \"cell_size\" { size = { %d 16 } }" % w,
         "\t\t\tblockoverride \"cell_tip\" { raw_tooltip = \"%s\" }" % tip]
    if static is not None:
        o.append("\t\t\tblockoverride \"cell_text_a\" { %s }" % static)
        o.append("\t\t\tblockoverride \"cell_vis_b\" { visible = no }")
    else:
        o.append("\t\t\tblockoverride \"cell_vis_a\" { visible = \"[%s]\" }" % cond)
        o.append("\t\t\tblockoverride \"cell_text_a\" { raw_text = \"%s\" }" % ta)
        o.append("\t\t\tblockoverride \"cell_vis_b\" { visible = \"[%s]\" }" % NOT(cond))
        o.append("\t\t\tblockoverride \"cell_text_b\" { raw_text = \"%s\" }" % tb)
    o.append("\t\t}")
    return o

# column widths (sum 504 <= 504). Cells use fontsize 10; each column = widest header/value text + >= 6 px gap. Age column dropped (the Last scan header row shows it).
# S2 2.5: two advice columns (56 px) and a 14 px mute column added; the others narrowed so the table stays within the 504 px widget width.
W = dict(mute=14, name=48, imp=52, exp=52, iadv=56, eadv=56, imw=36, exw=34, pd=24, tx=30, g=40, gso=20, sh=18, blk=24)   # S2 2.5.1: G 34->40 ("1045 q2"), Nat 32->30, Sh 22->18
assert sum(W.values()) <= 504, sum(W.values())

TIP = {
 "name": "Goods. A row is shown only while the good is on the watchlist (government/military use, estimated G above 0, or pinned).",
 "imp": "Import tariff or subvention level and effective rate. Level: observed by script (tariff level triggers). Rate: estimated (law base rate x level fraction). ! = differs from the game UI rate by more than 0.5 points (bridged from GetStateImportTariffRate and GetStateImportSubventionRate).",
 "exp": "Export tariff or subvention level and effective rate. Level: observed by script (tariff level triggers). Rate: estimated (law base rate x level fraction). ! = differs from the game UI rate by more than 0.5 points (bridged from GetStateExportTariffRate and GetStateExportSubventionRate).",
 "imw": "Imports per week, then the 4-week mean. Observed by script (market data).",
 "exw": "Exports per week. Observed by script (market data).",
 "pd": "Price versus base price. Observed by script (market data).",
 "tx": "Native currency per week from tariffs and subventions on this good, whole pounds with sign, as reported by the game. Bridged from the game UI (GetMarketTariffsSubventionsBalance).",
 "g": "G: units per week consumed by buildings the state pays for. Estimated: government and military buildings read from the game UI, plus construction sector use scaled by the construction share. q2 = reliable (no construction part, or construction share known between 0 and 1), q1 = rough (construction part with the share above 1 or unknown). Gso is shown separately and does not affect G or q.",
 "gso": "Estimated: units per week used by other buildings with government expenses (railways, ports, power plants and similar). Read from the game UI.",
 "sh": "Shortage ratio in the market. Bridged from the game UI (GetShortageRatioInMarket).",
 "blk": "Bridged from the game UI (IsValid of the level setters). none = neither imports nor exports can change (the good is not tradeable, e.g. electricity). lock = exactly one of the two is locked. A dash = changes are possible for both.",
 "mute": "Mute advice for this good (the scorecard shows muted and the advisor treats it as blocked from the next weekly scan; observation continues). Click again to unmute.",
 "iadv": "Advisor result for imports: verb, target level and Go (G) or Test (T), e.g. Cut->None G; Hold = no step recommended; stale = the level changed since the scan; muted = advice off for this good; a dash = no advice. Hover the level-bar marker in the tariff panel for the full numbers. Estimated (uncalibrated advisor).",
 "eadv": "Advisor result for exports: verb, target level and Go (G) or Test (T), e.g. Try->S-Low T; Hold = no step recommended; stale = the level changed since the scan; muted = advice off for this good; a dash = no advice, or export advice is off in the settings. Hover the level-bar marker in the tariff panel for the full numbers. Estimated (uncalibrated advisor).",
 "age": "Weeks since the last completed scan (same value for every row, see the header).",
}
HDR = dict(mute="M", name="Good", imp="Imp lvl", exp="Exp lvl", iadv="Imp adv", eadv="Exp adv", imw="Imp/wk", exw="Exp/wk", pd="Px", tx="Nat", g="G", gso="Gso", sh="Sh", blk="Blk", age="Age")
HDRTIP = dict(
    mute="Per-good mute button", iadv="Import advice. " + TIP["iadv"], eadv="Export advice. " + TIP["eadv"],
    name="Goods name", imp="Import level and rate. " + TIP["imp"], exp="Export level and rate. " + TIP["exp"],
    imw="Imports per week and 4-week mean", exw="Exports per week", pd="Price versus base price", tx="Native currency per week from tariffs and subventions",
    g="G: government-paid consumption (units per week) with q2/q1 reliability", gso="Other state-paid building use (units per week)",
    sh="Shortage ratio", blk="Blocked: no trade when neither side can change, locked when one side cannot", age="Weeks since the last scan")

def header_cells():
    o = []
    for k in ("mute", "name", "imp", "exp", "iadv", "eadv", "imw", "exw", "pd", "tx", "g", "gso", "sh", "blk"):
        o += cell(W[k], HDRTIP[k], static="raw_text = \"%s\"" % HDR[k])
    return o

# ---- S2 2.5: advice cells (read the cell code digits of the persisted pack by range tests; no Goods datacontext in a hard-coded row), settings, mute ----
SETV = val("tl_set")
SETSET = isset("tl_set")
def ge(a, x): return "GreaterThanOrEqualTo_CFixedPoint(%s, %s)" % (a, _cf(x))
def _ors(xs):
    e = xs[0]
    for x in xs[1:]:
        e = OR(e, x)
    return e
# S3 3.8.0: + 16 x auto mode (0..3) on top of the low bits; every test repeats per 16-block
RAISE_ON = AND(SETSET, _ors([AND(ge(SETV, 16 * m + lo), lt(SETV, 16 * m + lo + 4)) for m in range(4) for lo in (4, 12)]))
EXP_OFF = AND(SETSET, _ors([AND(ge(SETV, 16 * m + 8), lt(SETV, 16 * m + 16)) for m in range(4)]))
AUTO_REH = AND(SETSET, AND(ge(SETV, 16), lt(SETV, 32)))   # auto mode 1 (rehearsal)
AUTO_LIVE = AND(SETSET, AND(ge(SETV, 32), lt(SETV, 64)))  # auto modes 2 (live, safe only; S3 3.9.0) and 3 (live with experiments; S3 3.11.0)
def cap_is(c):   # cap code c: tl_set mod 4 = c
    e = _ors([eq(SETV, c + 4 * j) for j in range(16)])
    return OR(NOT(SETSET), e) if c == 0 else AND(SETSET, e)
CAP_TEXT = SEL(cap_is(1), Q("0.5"), SEL(cap_is(2), Q("2"), SEL(cap_is(3), Q("5"), Q("1"))))
_CELLTXT = {0: DASH, 1: "Hold"}
for _lc in range(0, 3): _CELLTXT.update({2 + 2 * _lc: "Raise\u2192%s G" % LVL_NAMES[_lc], 3 + 2 * _lc: "Raise\u2192%s T" % LVL_NAMES[_lc]})
for _lc in range(1, 6): _CELLTXT.update({6 + 2 * _lc: "Cut\u2192%s G" % LVL_NAMES[_lc], 7 + 2 * _lc: "Cut\u2192%s T" % LVL_NAMES[_lc]})
for _lc in range(4, 7): _CELLTXT.update({10 + 2 * _lc: "Try\u2192%s G" % LVL_NAMES[_lc], 11 + 2 * _lc: "Try\u2192%s T" % LVL_NAMES[_lc]})
assert len(_CELLTXT) == 2 + 6 + 10 + 6 and max(_CELLTXT) == 23, sorted(_CELLTXT)
_CELLIV = [(c, _CELLTXT[c]) for c in range(0, 24)] + [(24, DASH), (99, "muted")]   # (first code of the interval, text); interval ends at the next start
def _tree(p, lo, hi):
    if hi - lo == 1:
        return Q(_CELLIV[lo][1])
    mid = (lo + hi) // 2
    return SEL(lt(p, "%d000000000" % _CELLIV[mid][0]), _tree(p, lo, mid), _tree(p, mid, hi))
def adv_expr(P, d):
    p = val(P + "ap" + d)
    e = SEL(isset(P + "ap" + d), SEL(gt(p, "99999999999"), Q("stale"), _tree(p, 0, len(_CELLIV))), Q(DASH))
    if d == "e":
        e = SEL(EXP_OFF, Q(DASH), e)
    return e
def acell(w, tip, expr):
    return ["\t\ttl_acell = {",
            "\t\t\tblockoverride \"cell_size\" { size = { %d 16 } }" % w,
            "\t\t\tblockoverride \"cell_tip\" { raw_tooltip = \"%s\" }" % tip,
            "\t\t\tblockoverride \"acell_text\" { raw_text = \"[%s]\" }" % expr,
            "\t\t}"]
def muted_cond(P):
    p = val(P + "api")
    return AND(isset(P + "api"), AND(gt(p, "98999999999"), lt(p, "100000000000")))
def chip(w, k, text, tip, hl, h=18, sg="tl_set_chip", fs=None, click=None):
    o = ["\t\ttl_chipbtn = {"]
    if fs:
        o.append("\t\t\tblockoverride \"chip_font\" { fontsize = %d }" % fs)
    if click:
        o.append("\t\t\tblockoverride \"chip_click\" { onclick = \"[%s]\" }" % click)
    return o + [
            "\t\t\tblockoverride \"chip_size\" { size = { %d %d } }" % (w, h),
            ("\t\t\tblockoverride \"chip_click\" { onclick = \"[GetScriptedGui('%s').Execute(GuiScope.SetRoot(GetPlayer.MakeScope).AddScope('k', MakeScopeValue('(CFixedPoint)%d')).End)]\" }" % (sg, k)) if not click else "",
            "\t\t\tblockoverride \"chip_tip\" { raw_tooltip = \"%s\" }" % tip,
            "\t\t\tblockoverride \"chip_text\" { raw_text = \"%s\" }" % text,
            "\t\t\tblockoverride \"chip_hl\" { visible = \"[%s]\" }" % hl,
            "\t\t}"]

# S2 2.5.1: vanilla English names longer than ~9 characters clip in the 48-px Good column (Ammunition seen at 1920x1080)
SHORTNAME = {"ammunition": "Ammo", "aeroplanes": "Planes", "transportation": "Transport", "electricity": "Electric",
             "merchant_marine": "Merch.Mar.", "fertilizer": "Fertiliz.", "explosives": "Explosive", "automobiles": "Autos",
             "telephones": "Phones", "luxury_clothes": "Lux.Cloth", "luxury_furniture": "Lux.Furn."}

def good_row(g):
    P = "tl_%s_" % g
    o = ["\tflowcontainer = {", "\t\tvisible = \"[%s]\"" % gt(val(P + "rn"), 0), "\t\tspacing = 0"]
    o += chip(W["mute"], ALL.index(g), "m", TIP["mute"], muted_cond(P), h=16, sg="tl_mute_btn")
    o += cell(W["name"], TIP["name"], static=("raw_text = \"%s\"" % SHORTNAME[g]) if g in SHORTNAME else ("text = \"%s\"" % g))
    for k, lv, rt, br in (("imp", "il", "ir", "bir"), ("exp", "el", "er", "ber")):
        o += ["\t\ttl_lvcell = {",
              "\t\t\tblockoverride \"cell_tip\" { raw_tooltip = \"%s\" }" % TIP[k],
              "\t\t\tblockoverride \"lv_text\" { raw_text = \"[%s]\" }" % lvl_expr(P + lv),
              "\t\t\tblockoverride \"rate_vis_a\" { visible = \"[%s]\" }" % isset(P + rt),
              "\t\t\tblockoverride \"rate_text_a\" { raw_text = \"[%s|%%0][%s]\" }" % (val(P + rt), mism(P + rt, P + br)),
              "\t\t\tblockoverride \"rate_vis_b\" { visible = \"[%s]\" }" % NOT(isset(P + rt)),
              "\t\t}"]
    o += acell(W["iadv"], TIP["iadv"], adv_expr(P, "i"))
    o += acell(W["eadv"], TIP["eadv"], adv_expr(P, "e"))
    o += cell(W["imw"], TIP["imw"], isset(P + "imp"), "%s/%s" % (fmt(P + "imp", "0"), fmt(P + "imp_m", "0")))
    o += cell(W["exw"], TIP["exw"], isset(P + "exp"), fmt(P + "exp", "0"))
    o += cell(W["pd"], TIP["pd"], isset(P + "pd"), fmt(P + "pd", "+%0"))
    o += cell(W["tx"], TIP["tx"], isset(P + "tx"), fmt(P + "tx", "0+"))
    badge = SEL(AND(isset(P + "gq"), gt(val(P + "G"), 0)), SEL(eq(val(P + "gq"), 2), Q(" q2"), Q(" q1")), Q(""))
    o += cell(W["g"], TIP["g"], isset(P + "G"), "%s[%s]" % (fmt(P + "G", "0"), badge))
    o += cell(W["gso"], TIP["gso"], isset(P + "gso"), fmt(P + "gso", "0"))
    o += cell(W["sh"], TIP["sh"], isset(P + "bsh"), fmt(P + "bsh", "%0"))
    o += cell(W["blk"], TIP["blk"], AND(isset(P + "vi"), isset(P + "ve")),
              "[%s]" % SEL(AND(eq(val(P + "vi"), 0), eq(val(P + "ve"), 0)), Q("none"),
                           SEL(OR(eq(val(P + "vi"), 0), eq(val(P + "ve"), 0)), Q("lock"), Q(DASH))))
    o.append("\t}")
    return o

def hrow(cond, text, tip=""):
    o = ["\ttl_row = {"]
    if cond:
        o.append("\t\tblockoverride \"row_visible\" { visible = \"[%s]\" }" % cond)
    if tip:
        o.append("\t\tblockoverride \"row_tip\" { raw_tooltip = \"%s\" }" % tip)
    o.append("\t\tblockoverride \"row_text\" { raw_text = \"%s\" }" % text)
    o.append("\t}")
    return o

def pair(cond, text, fallback, tip):
    return hrow(cond, text, tip) + hrow(NOT(cond), fallback, tip)

_age = sub(val("tl_wk"), val("tl_scan_done_wk"))
_lines = []
_lines += hrow(None, "Trade Lab " + BUILD)
_lines += hrow(None, "Law index: %s    Watched goods: %s    Week: %s" % (GV("tl_law"), GV("tl_wn"), GV("tl_wk")))
_lname = Q("law index " + "?")
for _i, _nm in reversed(list(enumerate(["mercantilism", "protectionism", "free trade", "isolationism", "canton system", "sakoku"]))):
    _lname = SEL(eq(val("tl_law"), _i), Q(_nm), _lname)
_lines += hrow(isset("tl_not_owner"), "Not market owner " + DASH + " levels and rates are the market owner's ([%s])" % _lname)
_lines += pair(isset("tl_scan_done_wk"), "Last scan: [%s|0] weeks ago[%s]" % (_age, SEL(gt(_age, 2), Q("  " + DASH + "  scanner stale"), Q(""))),
               "Last scan: none yet", "Observed by script: weeks since the scanner last completed (weekly pulse counter minus the week of the last scan). Scanner stale = more than 2 weeks.")
_lines += pair(isset("tl_cap"), "Trade capacity used / total: [%s|0] / [%s|0]" % (val("tl_capu"), val("tl_cap")),
               "Trade capacity used / total: " + DASH, "Bridged from the game UI (GetTradeCapacityUsage and GetTradeCapacity of the player market).")
_lines += pair(isset("tl_scan_share"), "Construction share: [%s|%%0]" % val("tl_scan_share"),
               "Construction share: " + DASH, "Government share of construction goods expenses: GetGovernmentConstructionGoodsExpenses / (government + private), bridged from the game UI. Falls back to the old estimate (GetConstructionGoodsExpenses over the sampled construction-sector consumption, capped at 100%) when the split is unavailable.")
_lines += pair(AND(isset("tl_r1"), NOT(lt(val("tl_r1"), 0))), "Reconciliation r1: [%s|%%0]" % val("tl_r1"),
               "Reconciliation r1: " + DASH, "Estimated: sampled treasury-building consumption value divided by the budget total (government plus military goods expenses). Near 100% means the sample matches the budget.")
_GO = "JournalEntry.GetCountry.MakeScope.ScriptValue('tl_svx15')"
_TE = "JournalEntry.GetCountry.MakeScope.ScriptValue('tl_svx16')"
_uc = " \u00b7 uncal." if DESIRE_CAL == 0 else ""
_lines += pair(isset("tl_adv_m"), "Advisor: [%s|0] Go \u00b7 [%s|0] Test \u00b7 cap [%s] of [%s] within [%s]%% of income%s" % (_GO, _TE, fmt("tl_adv_n", "0")[1:-1], fmt("tl_adv_m", "0")[1:-1], CAP_TEXT, _uc),
               "Advisor: no scan yet%s" % _uc, "Advisor result of the last weekly scan: recommendations Go and Test, how many of the Test candidates (m) fit the total cost cap (n) of the chosen share of weekly income. Estimated; uncalibrated while uncal. is shown.")
_lines += hrow(AND(isset("tl_adv_hid"), AND(gt(val("tl_adv_hid"), 0), NOT(RAISE_ON))), "[%s] revenue steps hidden (Raise off)" % fmt("tl_adv_hid", "0")[1:-1].replace("|0", "|0"),
               "Export Raise steps that would raise revenue are not advised while the Raise setting is off (design 2.8).")
_chips = ["\tflowcontainer = {", "\t\tspacing = 3"]
_chips += cell(40, "Worst-case weekly cost the advisor may recommend, as a share of weekly income. Applies at the next weekly scan.", static="raw_text = \"Cost cap\"")
for _lab, _c, _k in (("0.5%", 1, 1), ("1%", 0, 2), ("2%", 2, 3), ("5%", 3, 4)):
    _chips += chip(30, _k, _lab, "Cost cap %s of weekly income. Applies at the next weekly scan." % _lab, cap_is(_c))
_chips += chip(54, 5, "[%s]" % SEL(RAISE_ON, Q("Raise: on"), Q("Raise: off")), "Recommend tariff raises (revenue steps). Default off. Applies at the next weekly scan.", RAISE_ON)
_chips += chip(78, 6, "[%s]" % SEL(EXP_OFF, Q("Export adv.: off"), Q("Export adv.: on")), "Show advice for the export direction. Off: the export advice cells and the export marker say so; the advisor still evaluates and logs. Default on.", EXP_OFF)
_chips += ["\t}"]
_hdr = "\n".join(_lines) + "\n\n" + "\n".join(_chips)
_cols = "\n".join(["\tflowcontainer = {", "\t\tspacing = 0"] + header_cells() + ["\t}"])
_rows = "\n".join("\n".join(good_row(g)) for g in ALL)


# ---- Stage 2 step 1: self-test button + result lines + goods-scope GUI read test (MAIN build only) ----
_st_tail = ""
if not PROD:
    _o = []
    _o += hrow(NOT(isset("tl_st_run")), "Self-test (S2): not run yet. Click the button below; one tl SELF line per case is written to the game log.",
               "Stage 2 step 1: runs the evaluator on the embedded test cases. Judge the log with tools tl_selfcheck.py.")
    _o += hrow(AND(isset("tl_st_n"), isset("tl_st_year")), "Self-test ran in year [%s|0], week [%s|0] (run [%s|0]): [%s|0] cases logged. Judge them with tl_selfcheck.py" % (
        val("tl_st_year"), val("tl_st_wk"), val("tl_st_run"), val("tl_st_n")))
    _o += hrow(AND(isset("tl_st_n"), NOT(isset("tl_st_year"))), "Self-test ran in week [%s|0] (run [%s|0]): [%s|0] cases logged. Judge them with tl_selfcheck.py" % (
        val("tl_st_wk"), val("tl_st_run"), val("tl_st_n")))
    _o += ["\tbutton = {",
           "\t\tsize = { 260 26 }",
           "\t\tparentanchor = hcenter",
           "\t\tonclick = \"[GetScriptedGui('tl_selftest').Execute(GuiScope.SetRoot(GetPlayer.MakeScope).End)]\"",
           "\t\tusing = default_button_action",
           "\t\traw_tooltip = \"Runs the Trade Lab candidate evaluator on 52 embedded test cases (41 candidate, 5 solver, 6 k) and writes one tl SELF line per case to the game log, plus tl SELFNUM (fixed-point precision and range). No gameplay effect. Judge the log with tools tl_selfcheck.py.\"",
           "",
           "\t\tbackground = {",
           "\t\t\tusing = paper_bg",
           "\t\t}",
           "",
           "\t\ttextbox = {",
           "\t\t\tparentanchor = center",
           "\t\t\tautoresize = yes",
           "\t\t\talign = center|nobaseline",
           "\t\t\traw_text = \"Run Trade Lab self-test (S2)\"",
           "\t\t}",
           "\t}"]
    _st_tail = "\n\n" + "\n".join(_o)

# ---- S2 2.7: plain-language advice list (Raymond approved option A + hover, Dec 4 2026). The S2 2.5 table moved behind "Show details". ----
# Show/hide uses the GUI variable system (no script, not saved): GetVariableSystem.Toggle/Exists, gui/building_browser_panel.gui:84, battle.gui:1411-1419.
# Wrapping text: textbox multiline + autoresize + minimumsize/maximumsize { w -1 }, gui/add_wargoal_panel.gui:278. Background entry_bg_simple
# (building_browser_panel.gui:3712). Formatting #b / #P / #N ... #! and @money! in raw_text: gui (raw_text "#BOLD ...#!", "#variable @money![..]#!").
ELI = ["the highest tariff", "a high tariff", "a low tariff", "no tariff", "a small subsidy", "a big subsidy", "the biggest subsidy"]
ENAME = {}
for _g in ALL:
    _m = re.search(r'^ %s:\d* "(.*)"' % re.escape(_g), _LOC, re.M)
    ENAME[_g] = _m.group(1).replace("'", "") if _m else _g
def eli_lvl(var):
    e = Q("?")
    for i in range(6, -1, -1):
        e = SEL(eq(val(var), i), Q(ELI[i]), e)
    return e
def MUL(a, k): return "Multiply_CFixedPoint(%s, %s)" % (a, _cf(k))
_TGT = {}
for _c in range(2, 24):
    _lc = (_c - 2) // 2 if _c < 8 else ((_c - 6) // 2 if _c < 18 else (_c - 10) // 2)
    _TGT[_c] = ELI[_lc]
assert _TGT[19] == "a small subsidy" and _TGT[2] == "the highest tariff" and _TGT[8] == "a high tariff" and _TGT[17] == "a big subsidy" and _TGT[23] == "the biggest subsidy"
def _ptree(p, iv, lo, hi):
    if hi - lo == 1:
        return Q(iv[lo][1])
    mid = (lo + hi) // 2
    return SEL(lt(p, "%d000000000" % iv[mid][0]), _ptree(p, iv, lo, mid), _ptree(p, iv, mid, hi))
_IV_TGT = [(c, _TGT[c]) for c in range(2, 24) if c == 2 or _TGT[c] != _TGT[c - 1]]   # Go/Test pairs share a target: merged intervals
_IV_SURE = [(c, "How sure: fairly sure." if c % 2 == 0 else "Experiment: this is an untested estimate. Try it and check again in a few weeks.") for c in range(2, 24)]
_SEEN = lambda P: gt(val(P + "rn"), 0)
def code_in(P, d, lo, hi):
    pk = P + "ap" + d
    e = AND(AND(isset(pk), _SEEN(P)), AND(ge(val(pk), "%d000000000" % lo), lt(val(pk), "%d000000000" % hi)))
    return AND(NOT(EXP_OFF), e) if d == "e" else e
def is_stale(P, d): return AND(AND(isset(P + "ap" + d), _SEEN(P)), gt(val(P + "ap" + d), "99999999999"))
CW = 488   # text width inside a card (504 - 2 x 8 margin)
def tb(text, cond=None, w=CW, ind="\t\t", fs=19):   # S2 2.7.2: 19 (Raymond: "slightly bigger")
    o = [ind + "textbox = {"]
    if cond:
        o.append(ind + "\tvisible = \"[%s]\"" % cond)
    o += [ind + "\tminimumsize = { %d -1 }" % w, ind + "\tmaximumsize = { %d -1 }" % w, ind + "\tmultiline = yes", ind + "\tautoresize = yes",
          ind + "\talign = left|nobaseline", ind + "\tfontsize = %d" % fs, ind + "\traw_text = \"%s\"" % text, ind + "}"]
    return o
def card(cond, body, tip=None):
    # S3 3.4.0: optional hover box on the whole card (tooltip = "KEY" on a flowcontainer: GAME gui/battle.gui:595-597)
    return (["\tflowcontainer = {", "\t\tvisible = \"[%s]\"" % cond] + (["\t\ttooltip = \"%s\"" % tip] if tip else []) + ["\t\tdirection = vertical", "\t\tignoreinvisible = yes", "\t\tspacing = 2",
             "\t\tmargin = { 8 5 }", "\t\tminimumsize = { @tl_widget_width -1 }", "\t\tbackground = {", "\t\t\tusing = entry_bg_simple", "\t\t}"]
            + body + ["\t}"])
def why_lines(P, d):
    """the 'why' sentences of a Try card: cost/earn now and the break-even volume change (n0 = an<d>, x = ax<d>, G)."""
    vol = "imports" if d == "i" else "exports"
    n0, x = val(P + "an" + d), val(P + "ax" + d)
    neg, pos = lt(n0, "-0.5"), gt(n0, "0.5")
    xneg = lt(x, "0")
    o = []
    o += tb("It costs the treasury about @money![%s|0] a week. It pays for itself if %s grow by about [%s|0] a week or more." % (MUL(n0, -1), vol, x), AND(neg, NOT(xneg)))
    o += tb("It costs the treasury about @money![%s|0] a week, and it may never pay for itself." % MUL(n0, -1), AND(neg, xneg))
    o += tb("It brings in about @money![%s|0] a week. It stays worth it unless %s drop by more than [%s|0] a week." % (n0, vol, x), AND(pos, NOT(xneg)))
    o += tb("It brings in about @money![%s|0] a week, and stays worth it even if all %s stop." % (n0, vol), AND(pos, xneg))
    o += tb("It costs nothing today, because you %s almost none right now." % ("import" if d == "i" else "export"), AND(NOT(neg), NOT(pos)))
    o += tb("Your government and army use about [%s|0] a week." % val(P + "G"), AND(isset(P + "G"), gt(val(P + "G"), "0.5")))
    return o
# S2 2.7.4 (Raymond: "there are 2x2 of import/export x tariff/subvention ... use color on those words"): game terms, coloured.
# Colour codes are kept out of Select_CString literals: one textbox per kind (tariff / none / subvention), the adjective is plain text.
CW_DIR = {"i": "#blue import#!", "e": "#purple export#!"}
CW_DIRS = {"i": "#blue imports#!", "e": "#purple exports#!"}
CW_T, CW_S = "#gold tariff#!", "#cyan subvention#!"
ADJ = {0: "max", 1: "high", 2: "low", 4: "low", 5: "high", 6: "max"}
def lvl_phrase(d, kind, adj):
    if kind == "t": return "%s %s %s" % (adj, CW_DIR[d], CW_T)
    if kind == "s": return "%s %s %s" % (adj, CW_DIR[d], CW_S)
    return "no %s %s or %s" % (CW_DIR[d], CW_T, CW_S)
def adj_of_var(v):
    return SEL(lt(v, "0.5"), Q("max"), SEL(lt(v, "1.5"), Q("high"), SEL(lt(v, "3"), Q("low"), SEL(lt(v, "4.5"), Q("low"), SEL(lt(v, "5.5"), Q("high"), Q("max"))))))
_IV_ADJ = [(c, ADJ[(c - 2) // 2 if c < 8 else ((c - 6) // 2 if c < 18 else (c - 10) // 2)]) for c in range(2, 24) if not 12 <= c <= 13]
_IV_ADJ = [iv for i, iv in enumerate(_IV_ADJ) if i == 0 or iv[1] != _IV_ADJ[i - 1][1]]
def lines_by_kind(d, prefix, var=None, pk=None, P=None):
    """three textboxes (tariff / none / subvention); the level comes from a level variable (var) or from the pack's cell code (pk)."""
    o = []
    if var is not None:
        lv = val(var)
        conds = {"t": lt(lv, "2.5"), "n": AND(gt(lv, "2.5"), lt(lv, "3.5")), "s": gt(lv, "3.5")}
        adj = "[%s]" % adj_of_var(lv)
    else:
        conds = {"t": lt(pk, "12000000000"), "n": AND(ge(pk, "12000000000"), lt(pk, "14000000000")), "s": ge(pk, "14000000000")}
        adj = "[%s]" % _ptree(pk, _IV_ADJ, 0, len(_IV_ADJ))
    for k in ("t", "n", "s"):
        o += tb(prefix + lvl_phrase(d, k, adj) + ".", conds[k])
    return o
# ---- S3 3.4.1: concise import cards (card spec v3, owner 2026-12-04; not yet approved; wording in CARD_WORDS). Exports are paused: no export cards. ----
# Card: line 1 the good + verdict tag (right): SAVES MONEY (Go card, or an experiment whose Treasury >= 0), FOR INDUSTRY (strategic, or an experiment
# whose Treasury < 0), TRAP; line 2 current level → target level; line 3 one reason phrase; a 2 x 2 grid Treasury / Buyers / Producers / Net; the Apply chip.
# Grid (stored values, no new variables): Treasury = tl_<g>_ani (v2 Sett, settled week), Net = vwi (W), Producers = vwi - vbi - vti,
# Buyers = Net - Treasury - Producers = vbi - (ani - vti) (private buyers; the government's part is in Treasury). "~" marks the Test-code cards (experiments
# and strategic cards: volume forecast). Same card box, visibility, tabs and order (strategic cards after the others) as S3 3.4.0.
# Reason phrase mapping (v2 row / verdict -> phrase; rev = toward tariff, the only direction of Saves and traps):
#   Saves / trap, target a tariff:       stop (row 4, or row 7 reaching zero) ph_tar_stop; row 7 ph_tar_shrink; row 6 ph_tar_hold
#   Saves / trap, target None (from a subsidy): ph_sub_stop / ph_sub_shrink / ph_sub_hold
#   Saves / trap, target a smaller subsidy: no phrase (none fits; line left out)
#   Experiment / strategic, row 5: ph_short; row 10 with a subsidy target: ph_start; row 10 with a tariff / None target: no phrase (none fits)
#   S3 3.6.2 (owner Dec 5 2026 "continue" = yes): row 10 with yc >= 2, any target: ph_start_rng with yc (the volume the card's Net already assumes);
#   "up to", not "at least": the game picks goods with a random factor (00_ai.txt AUTONOMOUS_TRADE_RANDOM_FACTOR), so the floor is 0
#   Experiment, row 8: ph_cheap_rng (yc >= 2) or ph_cheap; strategic, row 8: ph_strat
V2ON = isset("tl_v2_on")
def _pkin(pk, kind): return v2_in(lambda k: ge(pk, k), lambda k: lt(pk, k), kind)
_CT = []
def _ck(name, text):
    assert '"' not in text, name
    _CT.append(' %s:0 "%s"\n' % (name, text))
_PV = lambda n: "GetPlayer.MakeScope.Var('%s').GetValue" % n
CWD = CARD_WORDS
def lv_cur(x):
    e = Q(CWD["lv"][6])
    for k in range(5, -1, -1):
        e = SEL(lt(x, "%s" % (k + 0.5)), Q(CWD["lv"][k]), e)
    return e
def lv_card(pk):
    e = Q(CWD["lv"][6])
    for k in range(5, -1, -1):
        e = SEL(lt(pk, "%d" % (V2_LVL_START[k + 1] * _E9)), Q(CWD["lv"][k]), e)
    return e
def lv_trap(pk):
    e = Q("?")
    for k in range(6, -1, -1):
        e = SEL(_pkin(pk, "ttgt%d" % k), Q(CWD["lv"][k]), e)
    return e
def _card_tip(g, trap):
    """hover of an import card: (trap: country-loses sentence, right-now gain) the treasury split, government use, bad case, pass-through, caveat"""
    P = "tl_%s_" % g
    key = ("tl_cx_" if trap else "tl_ct_") + g
    b = key + "_"
    pk, L = _PV(P + "api"), _PV(P + "il")
    St, t = _PV(P + "ani"), _PV(P + "vti")
    if trap:
        tlt3 = _pkin(pk, "ttlt3")
    else:
        tlt3 = lt(pk, "%d" % (8 * _E9))
    lab = "SelectLocalization(%s, 'tl_ct_lt', SelectLocalization(%s, 'tl_ct_lb', 'tl_ct_lm'))" % (AND(tlt3, lt(L, "3.5")), AND(NOT(tlt3), gt(L, "2.5")))
    def s3(x, sk):
        p, n, z = cw_signed(x, MUL(x, -1))
        _ck(sk + "1", p)
        _ck(sk + "2", n)
        return "[SelectLocalization(%s, '%s1', SelectLocalization(%s, '%s2', 'tl_ct_z'))]" % (gt(x, "0.5"), sk, lt(x, "-0.5"), sk)
    lines = ""
    if trap:
        lines += "[AddLocalizationIf(%s, 'tl_ct_wt')]" % _pkin(pk, "wtrap")
        lines += CWD["tt_now"] % s3(_PV(P + "axi"), b + "i") + "\\n"
    lines += CWD["tt_split"] % ("[%s]" % lab, s3(t, b + "t"), s3(sub(St, t), b + "o"))
    lines += "[AddLocalizationIf(%s, '%sg')]" % (AND("GetPlayer.MakeScope.Var('%sG').IsSet" % P, gt(_PV(P + "G"), "0.5")), b)
    _ck(b + "g", "\\n" + CWD["tt_gov"] % ("[%s|D]" % _PV(P + "G")))
    if not trap:
        dn = _PV(P + "axi")
        lines += "\\n[SelectLocalization(%s, '%sd', 'tl_ct_d0')]" % (lt(dn, "-0.5"), b)
        _ck(b + "d", CWD["tt_bad"] % cw_signed(dn, MUL(dn, -1))[1])
    lines += "\\n[SelectLocalization(%s, '%sm', 'tl_ct_m0')]\\n%s" % ("GetPlayer.MakeScope.Var('%svpm').IsSet" % P, b, CWD["tt_end"])
    _ck(b + "m", CWD["tt_pm"] % ("[%s|%%0]" % _PV(P + "vpm")))
    _ck(key, lines)
    return key
_ck("tl_ct_z", CWD["zero"])
_ck("tl_ct_lt", CWD["tt_tariff"])
_ck("tl_ct_lb", CWD["tt_bill"])
_ck("tl_ct_lm", CWD["tt_mixed"])
_ck("tl_ct_wt", CWD["tt_wtrap"] + "\\n")
_ck("tl_ct_d0", CWD["tt_bad0"])
_ck("tl_ct_m0", CWD["tt_pm0"])
GW1, GW2 = 230, CW - 230   # grid columns (font 19, no shrinking)
def _row1(title, tags):
    o = ["\t\twidget = {", "\t\t\tsize = { %d 26 }" % CW,
         "\t\t\ttextbox = {", "\t\t\t\tautoresize = yes", "\t\t\t\talign = left|nobaseline", "\t\t\t\tfontsize = 19", "\t\t\t\traw_text = \"%s\"" % title, "\t\t\t}"]
    for txt, cond in tags:
        o += ["\t\t\ttextbox = {"] + (["\t\t\t\tvisible = \"[%s]\"" % cond] if cond else []) + [
              "\t\t\t\tparentanchor = right", "\t\t\t\tautoresize = yes", "\t\t\t\talign = right|nobaseline", "\t\t\t\tfontsize = 19", "\t\t\t\traw_text = \"%s\"" % txt, "\t\t\t}"]
    return o + ["\t\t}"]
WHOLE_MKT = " (whole market)"   # S3 3.13.2 (review H11): Buyers / Producers are market-wide orders / production; shown when the market has more than one country
def _multi_mkt():
    return AND(isset("tl_mkt_np"), gt(val("tl_mkt_np"), "1.5"))
def _gcell(w, label, x, est, suffix="", even=None, wm=False):
    pre = CWD["about"] if est else ""
    p, n, z = cw_signed(x, MUL(x, -1), pre)
    big, small = gt(x, "0.5"), lt(x, "-0.5")
    o = ["\t\t\twidget = {", "\t\t\t\tsize = { %d 26 }" % w]
    cells = ((p, big), (n, small), (z, AND(NOT(big), NOT(small))))
    if even:   # S3 3.5.1: "about even" replaces the number
        cells = tuple((t, AND(c, NOT(even))) for t, c in cells) + ((CWD["g_even"], even),)
    # S3 3.14.5: fixed cell width, shrink to 12 then elide, so a cell never runs into its neighbour. "(whole market)" is no longer
    # in the cells (3.13.2 / 3.14.3: it overflowed); _grid adds one grey line under the grid instead.
    for txt, c in cells:
        o += ["\t\t\t\ttextbox = {", "\t\t\t\t\tvisible = \"[%s]\"" % c, "\t\t\t\t\tsize = { 100% 100% }", "\t\t\t\t\talign = left|nobaseline",
              "\t\t\t\t\tfontsize = 19", "\t\t\t\t\tfontsize_min = 12", "\t\t\t\t\telide = right", "\t\t\t\t\traw_text = \"%s %s%s\"" % (label, txt, suffix), "\t\t\t\t}"]
    return o + ["\t\t\t}"]
def _ltx(a, b): return "LessThan_CFixedPoint(%s, %s)" % (a, b)
def _grid(P, est):
    St, Wn, bv, tv = val(P + "ani"), val(P + "vwi"), val(P + "vbi"), val(P + "vti")
    prod = sub(sub(Wn, bv), tv)
    buy = sub(bv, sub(St, tv))
    # S3 3.5.1: Net is "about even" when 10 x |Net| is under |one of its parts| (all four are shown on the card)
    _w10 = MUL(Wn, 10)
    def _under(x):
        nx = MUL(x, -1)
        return OR(AND(_ltx(_w10, x), _ltx(nx, _w10)), AND(_ltx(_w10, nx), _ltx(x, _w10)))
    even = OR(_under(St), OR(_under(buy), _under(prod)))
    return (["\t\tflowcontainer = {"] + _gcell(GW1, CWD["g_tre"], St, est) + _gcell(GW2, CWD["g_buy"], buy, est, wm=True) + ["\t\t}"]
            + ["\t\tflowcontainer = {"] + _gcell(GW1, CWD["g_pro"], prod, est, wm=True) + _gcell(GW2, CWD["g_net"], Wn, est, CWD["g_week"], even) + ["\t\t}"]
            + tb(CWD["g_whole"], _multi_mkt(), fs=16))   # S3 3.14.5: one grey line, only when the market has more than one country
def _lo_lines(P):
    """S3 3.14.2: grey line under the Net row: the card's Net if the lots get pushed out by other trade (tl_<g>_vwl, only set on a row 6 card whose low end the
    replacement rule lowered). Three copies (up / down / zero, like the grid cells); the number is the same coloured signed money as the card's Net."""
    x = val(P + "vwl")
    p, n, z = cw_signed(x, MUL(x, -1))
    big, small = gt(x, "0.5"), lt(x, "-0.5")
    c = isset(P + "vwl")
    o = []
    for txt, cc in ((p, big), (n, small), (z, AND(NOT(big), NOT(small)))):
        o += tb("%s %s %s" % (CWD["lo_imp"], txt, CWD["lo_wk"]), AND(c, cc), fs=16)
    return o
def _rev_phrase(is_tar, stop, shrink):
    W = CWD
    return SEL(is_tar, SEL(stop, Q(W["ph_tar_stop"]), SEL(shrink, Q(W["ph_tar_shrink"]), Q(W["ph_tar_hold"]))),
               SEL(stop, Q(W["ph_sub_stop"]), SEL(shrink, Q(W["ph_sub_shrink"]), Q(W["ph_sub_hold"]))))
def _age_line(P):
    """S3 3.14.11: grey line on a card whose market data was read in an earlier week (3.14.14: goods outside the always-read group are read in turn, oldest first)."""
    a = sub(val("tl_wk"), val(P + "rd"))
    return tb("#grey Market data read [%s|0] week(s) ago; goods are read in turn, a few each week.#!" % a, AND(isset(P + "rd"), ge(a, "1")), fs=16)
_tries, _tries_s, _traps = [], [], []
# S3 3.16.0: the track record of the card's situation type (tracker tli_tr<type>_*, type tl_<g>_vsy / vsa written by v2_ui_import)
for _t in range(1, 11):
    _ck("tl_sim%d" % _t, "#grey Similar past changes: [%s|0] of [%s|0] worked (%s)#!" % (_PV("tli_tr%d_w" % _t), _PV("tli_tr%d_n" % _t), tli_gen.SY_NAMES[_t]))
    _ck("tl_sim%dz" % _t, "#grey Similar past changes: none finished yet (%s)#!" % tli_gen.SY_NAMES[_t])
def _sim(n):
    e = "''"
    for _t in range(10, 0, -1):
        e = "SelectLocalization(%s, 'tl_sim%d', SelectLocalization(%s, 'tl_sim%dz', %s))" % (
            AND(eq(val(n), "%d" % _t), gt(_PV("tli_tr%d_n" % _t), "0.5")), _t, eq(val(n), "%d" % _t), _t, e)
    return tb("[%s]" % e, AND(isset(n), gt(val(n), "0.5")), fs=15)
# S3 3.15.0 label digits: tl_<g>_vlb / vla = 100 x rev + 10 x country label + treasury label (written by v2_ui_import)
def lab_c(x, c):
    return OR(AND(gt(x, "%s" % (10 * c - 0.5)), lt(x, "%s" % (10 * c + 9.5))), AND(gt(x, "%s" % (100 + 10 * c - 0.5)), lt(x, "%s" % (100 + 10 * c + 9.5))))
def lab_t(x, t):
    return _ors([eq(x, "%d" % (r + 10 * c + t)) for r in (0, 100) for c in (1, 2, 3, 4)])
for _c, _t in CWD["lab_c"].items():
    _ck("tl_lab_c%d" % _c, _t)
for _c, _t in CWD["lab_t"].items():
    _ck("tl_lab_t%d" % _c, _t)
_ck("tl_lab_none", "")
_ck("tl_lab_tip", CWD["lab_tip"])
def lab_text(x):
    """the two tags of one option (country, treasury), as one text"""
    ec, et = "'tl_lab_none'", "'tl_lab_none'"
    for c in (4, 3, 2, 1):
        ec = "SelectLocalization(%s, 'tl_lab_c%d', %s)" % (lab_c(x, c), c, ec)
    for t in (3, 2, 1):
        et = "SelectLocalization(%s, 'tl_lab_t%d', %s)" % (lab_t(x, t), t, et)
    return "[%s]  [%s]" % (ec, et)
def _tags_row(left, tags_text, tw, fs_l=19):
    """S3 3.15.0: a line with text on the left and the two tags on the right (tags shrink to 11 and elide when the line is tight)"""
    return ["\t\twidget = {", "\t\t\tsize = { %d 26 }" % CW,
            "\t\t\ttextbox = {", "\t\t\t\tautoresize = yes", "\t\t\t\talign = left|nobaseline", "\t\t\t\tfontsize = %d" % fs_l, "\t\t\t\traw_text = \"%s\"" % left, "\t\t\t}",
            "\t\t\ttextbox = {", "\t\t\t\tparentanchor = right", "\t\t\t\tsize = { %d 26 }" % max(150, CW - tw), "\t\t\t\talign = right|nobaseline",
            "\t\t\t\tfontsize = 15", "\t\t\t\tfontsize_min = 11", "\t\t\t\telide = right", "\t\t\t\ttooltip = \"tl_lab_tip\"", "\t\t\t\traw_text = \"%s\"" % tags_text, "\t\t\t}",
            "\t\t}"]
def _signed_key(key, x):
    """coloured signed money of x as a per-good loc key choice (up / down / zero)"""
    p, n, z = cw_signed(x, MUL(x, -1))
    _ck(key + "1", p)
    _ck(key + "2", n)
    return "[SelectLocalization(%s, '%s1', SelectLocalization(%s, '%s2', 'tl_ct_z'))]" % (gt(x, "0.5"), key, lt(x, "-0.5"), key)
# Card copies per good (S3 3.15.0): clean winner with a Go code (no "~"), clean winner with a Test code ("~": Probably good, or a shortage card), trade-off card.
for _g in ALL:
    _P = "tl_%s_" % _g
    _pk, _L, _vy, _St = val(_P + "api"), val(_P + "il"), val(_P + "vyi"), val(_P + "ani")
    _lb = val(_P + "vlb")
    _shrink = lt(_vy, "-0.5")
    _nml = ENAME[_g].lower()
    _title = CWD["title"] % ENAME[_g]
    _tw = int(len(ENAME[_g] + " imports") * 9.5) + 12
    _change = tb("[%s] %s #b [%s]#!" % (lv_cur(_L), CWD["arrow"], lv_card(_pk)))
    _apply = ["\t\t" + l for l in chip(200, 1000 + 2 * ALL.index(_g), "Apply this change",
              "Sets this level for you now, the same as clicking it on the tariff bar. You can change it back on the tariff bar.", "GetVariableSystem.Exists('tl_never')", h=34, fs=18)]
    _tip = _card_tip(_g, False)
    _tof = isset(_P + "vta")
    _vis = AND(AND(V2ON, code_in(_P, "i", 2, 24)), NOT(_tof))
    _r10 = lt(val(_P + "imp"), "%s" % (float(TQ[_g]) / 2.0 if float(TQ[_g]) > 0 else 0.5))
    _r5 = AND(NOT(_r10), lt(_vy, "0.5"))
    _subt = ge(_pk, "%d" % (18 * _E9))          # target is a subvention (codes 18..23)
    _rev = gt(_lb, "99.5")                      # target below the current level (toward tariffs / less subsidy)
    _short = _pkin(_pk, "short")
    for _est in (False, True):
        _b = _tags_row(_title, lab_text(_lb), _tw) + _change
        # toward tariffs / less subsidy: the hold / shrink / stop phrase (target a tariff or None; none fits a smaller subsidy)
        _b += tb("[%s]" % _rev_phrase(lt(_pk, "%d" % (8 * _E9)), _pkin(_pk, "stop"), _shrink), AND(_rev, lt(_pk, "%d" % (14 * _E9))))
        # toward subsidy: shortage / start / cheaper phrases
        _b += tb(CWD["ph_short"], AND(NOT(_rev), _short))
        _ns = AND(NOT(_rev), NOT(_short))
        _b += tb("[%s]" % SEL(_r5, Q(CWD["ph_short"]), SEL(_r10, Q(CWD["ph_start"]), Q(CWD["ph_cheap"] % _nml))),
                 AND(_ns, OR(_r5, OR(AND(_r10, AND(_subt, lt(_vy, "2"))), AND(NOT(_r10), lt(_vy, "2"))))))
        _b += tb(CWD["ph_cheap_rng"] % (_nml, "[%s|D]" % _vy), AND(_ns, AND(NOT(_r5), AND(NOT(_r10), ge(_vy, "2")))))
        _b += tb(CWD["ph_start_rng"] % ("[%s|D]" % _vy), AND(_ns, AND(_r10, ge(_vy, "2"))))
        _b += _grid(_P, _est) + _lo_lines(_P) + _sim(_P + "vsy") + _age_line(_P) + _apply
        _tries += card(AND(_vis, _pkin(_pk, "test" if _est else "go")), _b, _tip)
    # trade-off card (owner "Leave trade-offs to me"): A = best for the treasury (tl_<g>_vta / vTa / vWa / vla), B = the shown option (best for the country)
    _la = val(_P + "vla")
    _b = _tags_row("%s #grey · now [%s]#!" % (_title, lv_cur(_L)), CWD["tof_tag"], _tw + 150)
    _b += tb(CWD["tof_note"], fs=16)
    _b += _tags_row("A. %s #b [%s]#!" % (CWD["arrow"], lv_cur(val(_P + "vta"))), lab_text(_la), 150, fs_l=18)
    _b += tb(CWD["tof_line"] % (_signed_key("tl_ta_%s_t" % _g, val(_P + "vTa")), _signed_key("tl_ta_%s_w" % _g, val(_P + "vWa"))), fs=17)
    _b += _sim(_P + "vsa")
    _b += ["\t\t" + l for l in chip(200, 3000 + ALL.index(_g), "Apply A",
           "Sets option A (best for the treasury) for you now, the same as clicking it on the tariff bar.", "GetVariableSystem.Exists('tl_never')", h=34, fs=18)]
    _b += _tags_row("B. %s #b [%s]#!" % (CWD["arrow"], lv_card(_pk)), lab_text(_lb), 150, fs_l=18)
    _b += tb(CWD["tof_line"] % (_signed_key("tl_tb_%s_t" % _g, _St), _signed_key("tl_tb_%s_w" % _g, val(_P + "vwi"))), fs=17)
    _b += _sim(_P + "vsy")
    _b += _age_line(_P)
    _b += ["\t\t" + l for l in chip(200, 1000 + 2 * ALL.index(_g), "Apply B",
           "Sets option B (best for the country) for you now, the same as clicking it on the tariff bar.", "GetVariableSystem.Exists('tl_never')", h=34, fs=18)]
    _tries_s += card(AND(AND(V2ON, code_in(_P, "i", 2, 24)), _tof), _b, _tip)
_tries += _tries_s
CT_LOC = "".join(_CT)
_NTRY = val("tl_v2_ny")    # S3 3.4.0: counts of the v2 import cards shown (written by v2_ui_import / tl_fx24)
_NTRAP = val("tl_v2_nx")
_SCANNED = isset("tl_adv_m")
_names_fine, _names_chg, _names_mut = [], [], []
_chg_c, _mut_c = [], []
for _g in ALL:
    _P = "tl_%s_" % _g
    # S3 3.5.2 (owner Dec 5 2026: "trap screen is not needed ... what's not recommended clearly is a trap"): no Traps tab; an import trap (code 25) is listed under Fine
    _anyc = OR(OR(code_in(_P, "i", 2, 25), code_in(_P, "e", 2, 26)), OR(is_stale(_P, "i"), is_stale(_P, "e")))
    _fine = AND(AND(_SEEN(_P), isset(_P + "api")), AND(NOT(_anyc), NOT(muted_cond(_P))))
    _names_fine.append(SEL(_fine, Q("  \u2022 " + ENAME[_g]), Q("")))
    _names_chg.append(SEL(OR(is_stale(_P, "i"), is_stale(_P, "e")), Q("  \u2022 " + ENAME[_g]), Q("")))
    _names_mut.append(SEL(AND(_SEEN(_P), muted_cond(_P)), Q("  \u2022 " + ENAME[_g]), Q("")))
    _chg_c.append(OR(is_stale(_P, "i"), is_stale(_P, "e")))
    _mut_c.append(AND(_SEEN(_P), muted_cond(_P)))
_any_chg = _chg_c[0]
for _c in _chg_c[1:]: _any_chg = OR(_any_chg, _c)
_any_mut = _mut_c[0]
for _c in _mut_c[1:]: _any_mut = OR(_any_mut, _c)
# S2 2.7.1 (Raymond, screenshot Dec 4 2026: "text is way too small ... segment them ... scroll or tabs"): regular text size (17, the
# journal entry reason text) and four tabs. Tabs use the GUI variable system (GetVariableSystem.Set / HasValue: gui/diplomatic_overview.gui:900-913);
# unset = first tab. Not saved with the game.
_TV = "GetVariableSystem.HasValue('tl_tab', '%s')"
TAB = {"try": OR(OR(OR(NOT("GetVariableSystem.Exists('tl_tab')"), _TV % "try"), _TV % "trap"), _TV % "fine"), "trap": _TV % "trap", "set": _TV % "set",
       "chg": _TV % "chg", "auto": _TV % "auto"}   # S3 3.6.0: "Your changes" (tracker); S3 3.16.0: Fine removed (an old 'fine' shows Advice), Automatic added
def section(cond, items):
    return (["\tflowcontainer = {", "\t\tvisible = \"[%s]\"" % cond, "\t\tdirection = vertical", "\t\tignoreinvisible = yes", "\t\tspacing = 4", ""]
            + ["\t" + l for l in items] + ["\t}"])
_adv = []
_adv += tb("Tariff advice, checked once a week. Suggestions are also marked in gold on each tariff bar.", ind="\t")
_adv += tb("Last checked: this week.", AND(isset("tl_scan_done_wk"), lt(_age, 1)), ind="\t")
_adv += tb("Last checked: [%s|0] weeks ago." % _age, AND(isset("tl_scan_done_wk"), AND(ge(_age, 1), lt(_age, 3))), ind="\t")
_adv += tb("Last checked: [%s|0] weeks ago. That is late: the weekly check may have stopped (try saving and loading)." % _age, AND(isset("tl_scan_done_wk"), ge(_age, 3)), ind="\t")
_adv += tb("No check yet. The first one runs within a week.", NOT(isset("tl_scan_done_wk")), ind="\t")
_adv += tb("You trade inside another country's market, so its tariffs apply to you. I have no advice while that is so.", isset("tl_not_owner"), ind="\t")
_adv += tb("Advice on exports is paused for now. Only imports get advice.", ind="\t")
_adv += tb("Trade Lab was updated. The new advice appears after the next weekly check.", AND(_SCANNED, NOT(V2ON)), ind="\t")
_LIST = AND(AND(_SCANNED, V2ON), NOT(isset("tl_not_owner")))
_tabs = ["\tflowcontainer = {", "\t\tspacing = 3"]
for _key, _lab, _tip, _w in (("try", "Advice ([%s|0])" % _NTRY, "Changes worth making this week.", 100),
                             ("auto", "Automatic ([%s|0] open)" % val("tli_open_a"), "What Trade Lab's automatic changes really did, and why.", 150),
                             ("chg", "Yours ([%s|0] open)" % val("tli_open_y"), "What your own tariff and subsidy changes really did, next to the advice.", 135),
                             ("set", "Settings", "Limits and options, the muted goods and the detailed numbers.", 110)):   # S3 3.16.0: 495 + 3 x 3 spacing = 504
    _tabs += chip(_w, 0, _lab, _tip, TAB[_key], h=30, fs=16, click="GetVariableSystem.Set('tl_tab', '%s')" % _key)
_tabs += ["\t}"]
_s_try = []
_s_try += tb("Nothing worth trying this week.", AND(_LIST, lt(_NTRY, "0.5")), ind="\t")
_s_try += _tries
# S3 3.12.0 shortage hint: a good in shortage with no card says why (tl_<g>_vsr 1..4, written by v2_ui_import)
for _g in ALL:
    _vs = val("tl_%s_vsr" % _g)
    for _k, _t in CWD["short_why"].items():
        _s_try += tb(CWD["short_none"] % (ENAME[_g], _t), AND(_LIST, AND(isset("tl_%s_vsr" % _g), AND(gt(_vs, "%s" % (_k - 0.5)), lt(_vs, "%s" % (_k + 0.5))))), ind="\t")
_s_try += tb(CWD["floor_note"], _LIST, ind="\t", fs=16)   # S3 3.15.0 floor line (mock-up footer)
_s_try += tb("#grey [%s|0] tariff raises would earn money. Turn on Suggest raising tariffs in Settings to see them.#!" % val("tl_adv_hid"),
             AND(_LIST, AND(isset("tl_adv_hid"), AND(gt(val("tl_adv_hid"), 0), NOT(RAISE_ON)))), ind="\t", fs=16)   # S3 3.16.0: moved from Fine
_s_trap = []
_s_trap += tb("These changes would show more money in the game, but cost you more than they bring in. Leave them as they are.", AND(_LIST, gt(_NTRAP, "0.5")), ind="\t")
_s_trap += tb("No traps this week.", AND(_LIST, lt(_NTRAP, "0.5")), ind="\t")
_s_trap += _traps
_s_fine = []
_s_fine += tb("No change would earn or save you enough to matter for these goods:", _LIST, ind="\t")
_s_fine += tb("[%s]" % "][".join(_names_fine), _LIST, ind="\t")
_s_fine += tb("You changed these since the last check, so I will look again next week:[%s]" % "][".join(_names_chg), AND(_LIST, _any_chg), ind="\t")
_s_fine += tb("Muted (no advice):[%s]" % "][".join(_names_mut), AND(_LIST, _any_mut), ind="\t")
_s_fine += tb("[%s|0] tariff raises would earn money. Turn on Suggest raising tariffs in Settings to see them." % val("tl_adv_hid"),
              AND(_LIST, AND(isset("tl_adv_hid"), AND(gt(val("tl_adv_hid"), 0), NOT(RAISE_ON)))), ind="\t")
_DET = "GetVariableSystem.Exists('tl_details')"
_s_set = []
_s_set += tb("The most a suggested change may cost the treasury each week, as a share of your weekly income:", ind="\t")
_s_set += ["\tflowcontainer = {", "\t\tspacing = 3"]
for _lab, _c, _k in (("0.5%", 1, 1), ("1%", 0, 2), ("2%", 2, 3), ("5%", 3, 4)):
    _s_set += chip(70, _k, _lab, "At most %s of weekly income. Applies at the next weekly check." % _lab, cap_is(_c), h=34, fs=18)
_s_set += ["\t}"]
_s_set += chip(300, 5, "[%s]" % SEL(RAISE_ON, Q("Suggest raising tariffs: on"), Q("Suggest raising tariffs: off")),
               "When on, I also suggest raising tariffs that would earn money without hurting your own buildings. Off by default. Applies at the next weekly check.", RAISE_ON, h=34, fs=18)
_s_set += chip(300, 6, "[%s]" % SEL(EXP_OFF, Q("Advice on exports: off"), Q("Advice on exports: on")),
               "When off, I only give advice on imports. Applies right away.", EXP_OFF, h=34, fs=18)
_s_set += tb("Automatic changes: [%s]" % SEL(AUTO_LIVE, Q("On (up to 8 open changes, experiments included; never a trade-off). Only you can switch it off or to rehearsal."),
                                             SEL(AUTO_REH, Q("Rehearsal (shows what it would do, changes nothing)"), Q("Off"))), ind="\t")   # S3 3.8.0 / 3.11.0
# S3 3.14.5: no kill-switch notice (the kill switch no longer changes the mode)
_s_set += ["\tflowcontainer = {", "\t\tspacing = 3"]
_s_set += chip(110, 7, "Off", "Trade Lab makes no automatic changes. Changes already made stay and keep being checked. Applies at the next weekly check.", AND(NOT(AUTO_REH), NOT(AUTO_LIVE)), h=34, fs=18)
_s_set += chip(150, 8, "Rehearsal", "Each week Trade Lab picks the changes it would make on its own (up to 8 open) and shows the first one on the Automatic tab. It changes nothing. Applies at the next weekly check.", AUTO_REH, h=34, fs=18)
_s_set += chip(110, 9, "Live", "Up to 8 open changes at a time, best Net first: import changes labelled Good for the country, and Probably good ones as experiments. Never a trade-off card (you pick those). A change that costs the treasury must fit the cost limit above, and while your weekly balance is negative only changes that do not cost the treasury are made. Never on a good changed in the last 26 weeks. Each change is checked on the Automatic tab and marked Auto. Applies at the next weekly check.", AUTO_LIVE, h=34, fs=18)
_s_set += chip(108, 11, "[%s]" % SEL(isset("tl_off"), Q("Trade Lab: off"), Q("Trade Lab: on")), "Off: Trade Lab stops all weekly work (checks, cards, automatic changes, tracking) and costs no speed. Your saved data and tariff levels stay. Turning it back on starts fresh: changes still being measured end as cannot judge, and automatic changes wait one week. Applies at the next weekly check.", NOT(isset("tl_off")), h=34, fs=15)   # S3 3.14.9 (fits the 488-px row: 110+150+110+108+3x3)
_s_set += ["\t}"]
_s_set += chip(300, 0, "[%s]" % SEL(_DET, Q("Hide detailed numbers"), Q("Show detailed numbers")),
               "The numbers behind the advice, for checking it. Not needed to use Trade Lab.", _DET, h=34, fs=18, click="GetVariableSystem.Toggle('tl_details')")
_s_set += chip(300, 12, "[%s]" % SEL(isset("tl_wall_off"), Q("Watch all goods: off"), Q("Watch all goods: on")), "On: every tradeable good gets a card or a reason line. Off: only government goods, goods the government buys and pinned goods (faster). Changes being measured keep being measured. Applies at the next weekly check.", NOT(isset("tl_wall_off")), h=34, fs=18)   # S3 3.14.9
_details = (["\tflowcontainer = {", "\t\tvisible = \"[%s]\"" % _DET, "\t\tdirection = vertical", "\t\tignoreinvisible = yes", "\t\tspacing = 1", ""]
            + _lines + [""] + _cols.splitlines() + [""] + _rows.splitlines() + _st_tail.splitlines() + ["\t}"])
_s_set += tb("Muted (no advice):[%s]" % "][".join(_names_mut), AND(_LIST, _any_mut), ind="\t")   # S3 3.16.0: moved from Fine
_s_set += _details
import tli_gen   # S3 3.6.0 decision impact tracker: its panel is the "Your changes" tab
TLI_TAB = tli_gen.TAB_GUI.splitlines()
# S3 3.8.0: one grey line under the tracker intro (loc keys tl_au_* in tl_l_english.yml)
_n_intro = len(tli_gen.TAB_GUI_INTRO.splitlines())
AU_GUI = ["\ttextbox = {", "\t\tvisible = \"[GetPlayer.MakeScope.Var('tl_au_why').IsSet]\"", "\t\tminimumsize = { 488 -1 }", "\t\tmaximumsize = { 488 -1 }",
          "\t\tmultiline = yes", "\t\tautoresize = yes", "\t\talign = left|nobaseline", "\t\tfontsize = 19", "\t\ttext = \"tl_au_line\"", "\t}"]
# S3 3.16.0 (tracker I 0.11.0) summary cards (mock-up artboards 2 and 3)
def _pvv(n): return "GetPlayer.MakeScope.Var('%s').GetValue" % n
_AUMODE = SEL(AUTO_LIVE, Q("Live"), SEL(AUTO_REH, Q("Rehearsal"), Q("Off")))
_s_auto = []
_b = tb("#b Automatic:#! [%s] · [%s|0] of 8 open" % (_AUMODE, val("tli_open_a")), fs=18)
_b += tb("#grey Last change [%s|0] weeks ago#!" % val("tli_aus_lw"), gt(val("tli_aus_lw"), "-0.5"), fs=16)
_b += tb("Finished in the last year: #P [%s|0] worked#!, #N [%s|0] cost money#!, [%s|0] about even, #grey [%s|0] cannot judge#!" % (
    val("tli_aus_w"), val("tli_aus_b"), val("tli_aus_e"), val("tli_aus_j")), fs=16)
_b += tb("Measured Net [%s|0+] a week against a forecast of [%s|0+] #grey (those finished with a forecast)#!" % (val("tli_aus_m"), val("tli_aus_p")),
         OR(gt(val("tli_aus_p"), "0.5"), lt(val("tli_aus_p"), "-0.5")), fs=16)
_s_auto += card(isset("tli_v11"), _b)
_LEARN = "GetVariableSystem.Exists('tli_learn')"
_s_auto += ["	" + l for l in chip(300, 0, "[%s]" % SEL(_LEARN, Q("Hide what Trade Lab has learned"), Q("Show what Trade Lab has learned")),   # S3 3.16.2: the game font has no triangle glyph
            "Finished changes by situation since this update: how many worked (Net a week at least the small-change floor) and measured Net against the forecast. Cannot-judge and about-even changes are left out.",
            _LEARN, h=30, fs=16, click="GetVariableSystem.Toggle('tli_learn')")]
_b = []
_anytr = isset("tli_tr1_n")
for _t in range(1, 11):
    _T = "tli_tr%d_" % _t
    _anytr = OR(_anytr, isset(_T + "n")) if _t > 1 else _anytr
    _b += tb("%s: [%s|0] of [%s|0] worked · measured [%s|0]%% of forecast" % (tli_gen.SY_NAMES[_t], val(_T + "w"), val(_T + "n"), val(_T + "r")),
             AND(isset(_T + "n"), gt(val(_T + "f"), "0.5")), fs=16)
    _b += tb("%s: [%s|0] of [%s|0] worked" % (tli_gen.SY_NAMES[_t], val(_T + "w"), val(_T + "n")),
             AND(isset(_T + "n"), NOT(gt(val(_T + "f"), "0.5"))), fs=16)
_b += tb("#grey Nothing finished since the update yet.#!", NOT(_anytr), fs=16)
_s_auto += card(_LEARN, _b)
_s_auto += AU_GUI
_s_yours = []
_b = tb("#b Your changes against the advice#!", fs=18)
_b += tb("Following the advice (Apply, or the advised level by hand): [%s|0] · average Net [%s|0+] a week" % (val("tli_scp_n"), val("tli_scp_a")), fs=16)
_b += tb("Your own calls (another level, or no advice): [%s|0] · average Net [%s|0+] a week" % (val("tli_scy_n"), val("tli_scy_a")), fs=16)
_b += tb("Advice left unused: about @money![%s|D] in total" % val("tli_ms_t"), fs=16)
_b += tb("#grey Badges: APPLIED you pressed Apply · AS ADVISED you set the advised level by hand · YOUR CALL another level than advised · NO ADVICE no card for it#!", fs=14)
_s_yours += card(isset("tli_v11"), _b)
_s_yours += tli_gen.TAB_GUI_SCORE.splitlines()
_hdr = "\n".join(_adv + _tabs +["", "\tdivider_clean = {}", ""] + tb("#grey Trade Lab is off. Turn it on in Settings.#!", AND(isset("tl_off"), TAB["try"]), ind="	")   # S3 3.14.10
                 + section(AND(AND(_LIST, NOT(isset("tl_off"))), TAB["try"]), _s_try)
                 + section(TAB["auto"], _s_auto + tli_gen.TAB_GUI_AUTO.splitlines())
                 + section(TAB["chg"], _s_yours + tli_gen.TAB_GUI_YOURS.splitlines()) + section(TAB["set"], _s_set))

files["gui/tl_widgets.gui"] = (
"# Trade Lab scorecard widget (shape: gui/journal_entry_widgets/rlit_widgets.gui:1-70; var read pattern: ep2_japan_widgets.gui:255-273; generated)\n"
"@tl_widget_width = 504\n@tli_widget_width = 504\n\n"
"types tl_widget_types\n{\n"
"\ttype tl_row = widget {\n\t\tsize = { @tl_widget_width 18 }\n\t\tblock \"row_visible\" {}\n\t\tblock \"row_tip\" {}\n\n"
"\t\ttextbox = {\n\t\t\tsize = { 100% 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 13\n\t\t\tblock \"row_text\" {}\n\t\t}\n\t}\n\n"
"\ttype tl_lvcell = widget {\n\t\tsize = { 52 16 }\n\t\tblock \"cell_tip\" {}\n\n"
"\t\ttextbox = {\n\t\t\tsize = { 28 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 10\n\t\t\tblock \"lv_text\" {}\n\t\t}\n"
"\t\ttextbox = {\n\t\t\tposition = { 28 0 }\n\t\t\tsize = { 24 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 10\n\t\t\tblock \"rate_vis_a\" {}\n\t\t\tblock \"rate_text_a\" {}\n\t\t}\n"
"\t\ttextbox = {\n\t\t\tposition = { 28 0 }\n\t\t\tsize = { 24 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 10\n\t\t\tblock \"rate_vis_b\" {}\n\t\t\traw_text = \"—\"\n\t\t}\n\t}\n\n"
"\ttype tl_acell = widget {\n\t\tblock \"cell_size\" { size = { 56 16 } }\n\t\tblock \"cell_tip\" {}\n\n"
"\t\ttextbox = {\n\t\t\tsize = { 100% 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 9\n\t\t\tblock \"acell_text\" {}\n\t\t}\n\t}\n\n"
"\ttype tl_chipbtn = button {\n\t\tblock \"chip_size\" { size = { 30 18 } }\n\t\tblock \"chip_click\" {}\n\t\tblock \"chip_tip\" {}\n\t\tusing = default_button_action\n\n"
"\t\tbackground = {\n\t\t\tusing = paper_bg\n\t\t}\n\n"
"\t\ticon = {\n\t\t\tsize = { 100% 100% }\n\t\t\talwaystransparent = yes\n\t\t\ttexture = \"gfx/interface/backgrounds/white.dds\"\n\t\t\tcolor = { 1 0.85 0.2 0.5 }\n\t\t\tblock \"chip_hl\" {}\n\t\t}\n\n"
"\t\ttextbox = {\n\t\t\tparentanchor = center\n\t\t\tautoresize = yes\n\t\t\talign = center|nobaseline\n\t\t\tblock \"chip_font\" { fontsize = 10 }\n\t\t\tblock \"chip_text\" {}\n\t\t}\n\t}\n\n"
"\ttype tl_cell = widget {\n\t\tblock \"cell_size\" { size = { 30 16 } }\n\t\tblock \"cell_tip\" {}\n\n"
"\t\ttextbox = {\n\t\t\tsize = { 100% 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 10\n\t\t\tblock \"cell_vis_a\" {}\n\t\t\tblock \"cell_text_a\" {}\n\t\t}\n"
"\t\ttextbox = {\n\t\t\tsize = { 100% 100% }\n\t\t\talign = nobaseline\n\t\t\tfontsize = 10\n\t\t\tblock \"cell_vis_b\" {}\n\t\t\tblock \"cell_text_b\" {}\n\t\t}\n\t}\n}\n\n"
"flowcontainer = {\n\tname = \"tl_scorecard\"\n\tdirection = vertical\n\tparentanchor = hcenter\n\tignoreinvisible = yes\n"
"\tvisible = \"[JournalEntry.GetCountry.IsValid]\"\n\tspacing = 3\n\tmargin = { 0 5 }\n\n\tdivider_clean = {}\n\n"
+ _hdr + "\n}\n")

AU_GOODS = ALL
# S3 3.9.0 plain names in _LVKEY order 0..6 (the game: Maximum Tariffs ... No Tariffs or Subventions ... Maximum Subventions)
AU_LV = ["maximum tariffs", "high tariffs", "low tariffs", "no tariff or subsidy", "low subsidies", "high subsidies", "maximum subsidies"]
# S3 3.11.0 (Raymond: "you need to make decisions ... bad outcomes generate good logs"): no hold, no no-effect lock, no reversal lock; cap 8
AU_REASON = {1: "no card that qualifies", 2: "waiting a second week to confirm", 3: "limit of 8 open", 4: "paused after a law change", 5: "switched off"}
AU_LOCK_WK, AU_NOFX_WK, AU_MAX_OPEN, AU_PAUSE_WK = 26, 52, 8, 4
AU_FULL_D = 100   # S3 3.14.17: full-hub stopgap bar (design_fullhub B1: cuts held only at desirability >= 100)
AU_BACK_WK = 13   # S3 3.11.0: the kill switch moves live to rehearsal for 13 weeks, then back to live

# ---------------- S3 3.8.0: loc of the automatic-changes line (player variables; keys used as text = so SelectLocalization nests) ----------------
def _pv(n): return "GetPlayer.MakeScope.Var('%s').GetValue" % n
def _peq(n, k): return "EqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (_pv(n), k)
def _pge(n, k): return "GreaterThanOrEqualTo_CFixedPoint(%s, '(CFixedPoint)%s')" % (_pv(n), k)
def _pchain(n, pairs, default):
    e = "'%s'" % default
    for k, key in reversed(pairs):
        e = "SelectLocalization(%s, '%s', %s)" % (_peq(n, k), key, e)
    return "[%s]" % e
AU_LOCD = {"tl_au_q": "?"}
for _i, _t in enumerate(AU_LV):
    AU_LOCD["tl_au_lv%d" % _i] = _t
for _k, _t in AU_REASON.items():
    AU_LOCD["tl_au_r%d" % _k] = _t
_AU_G = _pchain("tl_au_pg", [(i + 1, g) for i, g in enumerate(AU_GOODS)], "tl_au_q")
_AU_F = _pchain("tl_au_pf", [(i, "tl_au_lv%d" % i) for i in range(7)], "tl_au_q")
_AU_T = _pchain("tl_au_pt", [(i, "tl_au_lv%d" % i) for i in range(7)], "tl_au_q")
_AU_R = _pchain("tl_au_why", [(k, "tl_au_r%d" % k) for k in sorted(AU_REASON)], "tl_au_q")
# S3 3.9.0: rehearsal (mode 1) and live (mode 2) wording; off (why 5) and the kill switch get their own sentence
AU_LOCD["tl_au_l0"] = "#grey Auto (rehearsal) would change: %s imports: %s → %s#!" % (_AU_G, _AU_F, _AU_T)
AU_LOCD["tl_au_l1"] = "#grey Auto (rehearsal): nothing to change this week (%s)#!" % _AU_R
AU_LOCD["tl_au_l2"] = "#grey Auto changed: %s imports: %s → %s#!" % (_AU_G, _AU_F, _AU_T)
AU_LOCD["tl_au_l3"] = "#grey Auto: nothing to change this week (%s)#!" % _AU_R
AU_LOCD["tl_au_l4"] = "#grey Automatic changes are off (Settings).#!"
AU_LOCD["tl_au_l5"] = "#N Automatic changes switched to rehearsal for 13 weeks: changes so far are losing money#!"
AU_LOCD["tl_au_line"] = ("[SelectLocalization(GetPlayer.MakeScope.Var('tl_au_killed').IsSet, 'tl_au_l5', SelectLocalization(%s, 'tl_au_l4', "
                         "SelectLocalization(%s, SelectLocalization(%s, 'tl_au_l2', 'tl_au_l0'), SelectLocalization(%s, 'tl_au_l3', 'tl_au_l1'))))]"
                         % (_peq("tl_au_why", 5), _peq("tl_au_why", 0), _pge("tl_au_md", 2), _pge("tl_au_md", 2)))
AU_LOC = "".join(' %s:0 "%s"\n' % (k, v.replace('"', '\\"')) for k, v in AU_LOCD.items())

# ---------------- localization ----------------
files["localization/english/tl_l_english.yml"] = (
    "l_english:\n"
    " je_tl_lab:0 \"Trade Lab\"\n"
    " je_tl_lab_reason:0 \"Trade Lab changes a tariff or subsidy when you press Apply, or on its own (up to 8 open import changes, experiments included) while Automatic changes are on in Settings. Build %s.\"\n" % BUILD + TT_LOC + CT_LOC + AU_LOC)

# ---------------- repo docs ----------------
files["README.md"] = """# Trade Lab
Victoria 3 (1.15.3) tariff / subsidy advisor for imports. A pinned journal entry shows weekly advice cards (Apply buttons), can make
import changes on its own (Automatic, Settings) and measures every change for 26 weeks (tracker, `tli_` names). Main build writes `tl ` / `tli ` lines to `debug.log`.
Install: add the folder (Documents/Paradox Interactive/Victoria 3/mod/trade_lab) to a playset. Load after SCSAB, GORA UI+ and
Smart Treaties (metadata load_after). Disable the Stage-0 probe mod (`trade_lab_probe`): it shares gui file names.
Files: `.metadata/metadata.json`, `common/journal_entries/tl_journal.txt`, `common/script_values/tl_values.txt`,
`common/scripted_triggers/tl_triggers.txt`, `common/scripted_effects/tl_effects.txt`, `common/scripted_guis/tl_sguis.txt`,
`gui/0000_tl_hud.gui`, `gui/000_tl_level_bar.gui`, `gui/tl_widgets.gui`, `localization/english/tl_l_english.yml`, plus the tracker's `tli_` files
(`common/.../tli_*.txt`, `gui/0000_tli_hud.gui`, `localization/english/tli_l_english.yml`).
Everything is generated by `python tools\\generate.py`; analyze logs with `python tools\\tl_analyze.py [logs_dir]`.
Build: %s
""" % BUILD

files["CLAUDE.md"] = """# Trade Lab repo rules
- The mod folder is hot-reloaded in place by the game: edit files in place, never checkout/switch/reset/stash/restore/merge/pull in the live folder, never delete files in it.
- All mod files are generated by `tools/generate.py` (only hand-written source besides `tools/tl_analyze.py`). Edit the generator, rerun it, never edit generated files by hand.
- Generator CLI: `python tools\\generate.py [--target DIR] [--prod] [--game GAMEDIR] [--only PREFIX]`. Writes only changed files.
- Commit after every change and `git push origin main prod`.
- Git dir (since 2026-12-05): `C:/Users/virtu.RAYMONDPC/git/trade_lab.git` (outside the mod folder and OneDrive; `.git` in trade_lab and trade_lab_prod are one-line pointers). Run git from the mod folder as usual; never put a `.git` folder back into mod/.
- prod = `--prod` build (no debug-log lines) generated into the `trade_lab_prod` git worktree (branch prod, outside mod/): `python tools\\generate.py --target <PRODWT> --prod`, commit there, push.
- Never modify trade_lab_probe, scsab_foreign_test, automatic_supporting_infrastructure or the game folder.
- Every game-script name used must be proven in game (probe) or have a grep hit in the game files.
- Build stamp: BUILD in generate.py = "S1 1.0 HH:MM" (Pacific time), shown in the JE widget and the level-bar stamp.

## Learnings (Stage 2, Dec 2026) — read before changing anything
- Handover/state: `docs/HANDOVER_S2.md` (Stage 2 closed 4 Dec 2026; "Settled" and "Open" lists there).
- **Hot reload does NOT register NEW scripted-effect / script-value / scripted-trigger names** — calls to them are silent no-ops until a game restart. Existing names reload fine; new scripted GUIs and GUI widgets reload fine. Reserved stubs exist near the end of generate.py (`RESERVED_FX/SV/TR`): fill one by defining its body under the same name and removing it from the list. Still free: effects `tl_adv_log, tl_hub_scan, tl_hub_row, tl_hub_best, tl_gsplit, tl_fx07..tl_fx40` (grep first; some tl_fx may be used), script values none spare after 2.5 (check), triggers `tl_trx01..tl_trx20`. Anything else new needs a restart — batch such names and ask Raymond for one restart.
- **Goods-scope variables don't exist** ("This scope doesn't support variables. Scope: Goods"). There is no goods-from-key GUI accessor. Per-good values are player variables `tl_<good>_<field>`; the GUI reads them via script values on the goods scope (`this = g:<key>` 54-way chains).
- **GUI loc rule:** data functions see the widget's datacontext only when the key is used as `tooltip = "KEY"` / `text = "KEY"` or nested via `SelectLocalization(cond, 'A', 'B')` / `AddLocalizationIf(cond, 'KEY')`. `Localize('KEY')` LOSES the context (blank `[Goods.GetName]`). A pair of `£` in loc is an icon marker — write amounts as plain numbers.
- **CFixedPoint:** 5 decimals, truncates; safe to 1e13, wraps at 1e14; literals ≥ 1e14 fail to parse ("Failed to parse wild card … Link: MISSING"). Money order is mandatory: `((G×P0×0.75)/S0) × (B/S1) × x` (self-test anchor: paper break-even 396 ± 1).
- **Variables:** the old ceiling (≈2,480 at 32 watched goods) is long gone; the generator prints the current upper bound at the end of a run (8,470 per player country in S3 3.16.3, tracker included). Still prefer packing digits into existing variables over new per-good ones.
- Scorecard rows are hard-coded per good (no goods datacontext); the tariff bar has a Goods context.
- Evaluator changes: edit `tools/tl_eval_ir.py` (one op list → script + fixed-point simulator), keep `tools/tl_reference_model.py` (oracle = spec) and `tools/tl_cases.json` in sync; `python tools/tl_eval_sim.py` must pass all cases before building; then one in-game self-test click and `python tools/tl_selfcheck.py --logs <logs dir>`.
- error.log is rewritten on every hot reload (compare timestamps, not size). Ignore jomini "set but never used / used but never set" lint.
- Commit messages: write a BOM-free UTF-8 file and `git commit -F` (PowerShell `Set-Content` adds a BOM).
- Workflow that worked: grep + read line ranges of generate.py (≈160 KB), patch it with a small Python script (`newline=''`), run the generator, check error.log after the reload, commit main + prod build + prod commit + push in one go.

## Decision impact tracker ("Your changes", merged S3 3.6.0; was the standalone mod trade_lab_impact)
- Source: `tools/tli_gen.py`, imported by generate.py (which writes its files). Every name keeps the `tli_` prefix and the journal entry key stays `je_tli_changes`, so saves from the standalone mod load unchanged. Never run the standalone mod together with Trade Lab (same names).
- Screen: the "Your changes" tab of the Trade Lab entry (`TAB_GUI`, tab key `chg`); `tli_week` runs from `tl_week`. The old entry `je_tli_changes` stays defined only so old saves load; a hidden invalid outcome removes it.
- It measures every import/export level change for 26 weeks (S3 3.7.0; was 13) against a 4-scan baseline, with checkpoints frozen at weeks 4, 9, 13 (slot fields c<X>d/t/n; week 26 = the history row's end values), a settled counter `sw`, an other-changes count `oc` (stub `tli_fx01`) and pre-3.7 marker `cf` (99 = finished before 3.7.0). A trade law or market owner change ends every open slot (end 3 / 4, tag 6 "cannot judge"). No value packing: the GUI cannot unpack safely, so the fields are plain variables; HUD host is vanilla `topbar_rank` (Trade Lab owns tick_of_day_icon, SCSAB owns pause_border). Reserved stubs for restart-free bodies: effects `tli_fx01..20`, values `tli_svx02..10` (svx01 = exports reader), triggers `tli_trx01..10`.
- Prediction: at a detected import change `tli_pred` freezes Trade Lab's card for that good (pack `tl_<g>_api` code -> target level, `ani` treasury/week, `vwi` net/week, `vyi` 13-week import change) into slot fields pk/pt/pw/py (pk 0 no card, 1 Go, 2 Test, 3 card said another level). Keep `tli_gen.CODE_LVL` equal to `V2_CODE_LVL` (asserted).
- Logs: `tli DEC / W / CKPT / HIST / WEEK / SCAN` (tl_capture.py captures them). Checks: `python tools/tli_check.py <log>` (script vs offline math, 0 mismatches), `python tools/tli_score.py <log>` (predicted vs measured), oracle `python tools/tl_track.py --impact`.

## Automatic changes (S3 3.8.0 rehearsal, S3 3.9.0 live, S3 3.11.0 decisive)
- **Current rules = the \"Two labels\" section below (AUTO rv=10).** Retired since the notes in this section were written: one change a week (3.14.16: every eligible card, up to 8 open), the kill switch changing the mode (3.14.5: it only logs `AUTOKILL would_fire=1`), the reversal locks and chip 10 (3.11.0; `tl_<g>_auk` is now the order key).
- S3 3.16.4 (review 8 Dec 2026): `tl_fx35` does nothing while `tl_off` is set; a live apply first tests that the real level still equals the stored level (`tl AUTOSKIP` otherwise; the 26-week mark is still set, counts and the AUTO line are unchanged). Advice step timer 0.03 -> 0.01 s; `tl ADVSYNC` says how many of the 20 steps finished before the week changed. Known (not fixed, owner's call): in a week cut by ADVSYNC the automatic step sees no candidate (`rd = tl_wk` fails after the week counter moved) and logs why=1.
- S3 3.11.0 (Raymond: "you need to make decisions. it's just a game"): Live = mode 3: Go and admitted Test import cards with Net >= 0; limits only 1 a week, 8 open, the 26-week lock per good after any change (AUTOC r 1, or r 3 a pick younger than 26 weeks), IsValid, the 4-week law / owner pause, and the kill switch, which now moves live to rehearsal for 13 weeks (`tl_au_kret`, AUTOKILL / AUTOBACK). No two-week hold, no no-effect lock, no reversal lock (another change of an auto-changed good: AUTOOTHER). Saves in mode 2 move to 3 once (`tl_au_m3`). AUTO lines carry `rv=2`. S3 3.11.1: Test cards held back from auto (Go cards only) until the external review's C01 / C02 are fixed; AUTOC lines carry `c=` (card code), AUTO lines `rv=3`. S3 3.12.3: experiments back (C01 / C02 fixed in 3.12.0), AUTO lines `rv=4`. The notes below describe 3.8.0 - 3.9.0.
- `tl_fx35` (end of `tl_adv_run`): each published scan picks at most one import change. Mode = floor(`tl_set` / 16) mod 4: 0 off, 1 rehearsal (decides, changes nothing), 2 live safe only (calls set_import_tariff_level like the Apply button and marks the card stale). Mode 3 (experiments) is not built: it acts as off. Settings chips 7 Off / 8 Rehearsal / 9 Live / 10 clear the reversal locks.
- One-time flags: `tl_au_init` (first run: mode 1), `tl_au_m2` (3.9.0 first run: a stored mode 1 becomes 2; any mode chip sets it so the choice sticks). Rehearsal's virtual locks (`tl_<g>_auv`) carry over as real 26-week locks.
- `tl_<g>_aua` = week x 1000 + state x 100 + from x 10 + to (state 1 applied, 2 seen by the weekly level check). The level check (`auto_seen_block`) sets `tl_<g>_aud` for the tracker (tli DEC `au=1`, card "Auto") or, on any other change, locks the direction for good (`tl_<g>_auk` bits 1 toward subsidies / 2 toward tariffs, list `tl_au_klist`, AUTOC r=5). An apply not seen a week later is dropped (AUTOFAIL).
- Kill switch: sum of tracker slot `an` over open slots with `au` = 1 below -4 x materiality at 2 checks in a row: live -> off, `tl_au_killed` (cleared by any mode chip).
- Rules and codes: see the comment above `gen_auto` in generate.py. State: `tl_<g>_auh` (two-week hold), `tl_<g>_auv` (26-week lock), `tli_<g>_nl` (52-week no-effect lock, written by the tracker), globals `tl_au_*`.
- Logs `tl AUTO` / `AUTOC` / `AUTOINIT` / `AUTOLIVE` / `AUTOAPPLY` / `AUTOSEEN` / `AUTOLOCK` / `AUTOFAIL` / `AUTOKILL` / `AUTOUNLOCK`; replay: `python tools/tl_auto_check.py <logs>` (0 mismatches; give debug.5.log .. debug.log oldest first, the log rotates quickly), `--selftest`.
## Who made each change and the scorecard (S3 3.10.0, tracker I 0.6.0)
- Tracker slot / history fields `og` (origin: 0 unknown, 1 Auto, 2 Apply, 3 by hand as advised, 4 other level than the card, 5 no card), `cl` / `cn` (card level and predicted Net per week at the change). Apply marker: `tl_<g>_ab<i|e>` (level set by Apply, until the next level check) -> `tl_<g>_ad<i|e>` (seen this week, read by tli DEC).
- Advice left unused: per good streak `tli_<g>_ms` / target `tli_<g>_mt` (Go card, same target, nothing done); from week 2 the card's Net per week goes to `tli_ms_h` (auto live) or `tli_ms_n`; log `tli MISS`.
- Scorecard: finished totals `tli_scf*` (added at every history push; seeded once from the history rows, `tli SCOREINIT`), weekly `tli_sc*` with the open evaluations (`tli SCORE`). Checker: `python tools/tli_score.py --judgement <logs>` (0 mismatches), `--selftest`.
- `tl_fx34` is used by the v2 IR (tools/tl_v2_ir.py): grep the generated tl_effects.txt, not only generate.py, before taking a stub. `tl_fx36` = v2 downside inside the range (S3 3.12.0), `tl_fx37` = v2 price probe for the stepwise lots (S3 3.14.0, review H04). tl_fx38 / tl_fx39 = the advice steps; free: tl_fx40.

## Two labels, ranking by Net, trade-offs (S3 3.15.0, owner Dec 7 2026)
- Floor `tl_v2_flr` = min(1,000, 1% of weekly income), at least 1 (tl_v2.floor_of); IR input `tl_ae_v2_flr`. Every valid level is evaluated; each option carries T = Sett (settled treasury / week), W = Net / week, W_low = `Wl` (Net at the low end of the volume range, never above W).
- Labels (tl_v2.labels): treasury 1 Saves money (T >= f), 2 About even, 3 Costs money (T <= -f); country 1 Good (W >= f and Wl >= -1), 2 Probably good (W >= f, Wl < -1), 3 About even, 4 Bad (W <= -f).
- Choice (tl_v2.evaluate_good): B = best treasury among the options whose W is within the floor of the best W (near ties go to the treasury); A = best treasury overall. B must qualify ((W >= f or T >= f) and W > -f), else A if it qualifies, else no card (27 / 13 / 22 / 14). Trade-off (R 55) when A != B, A saves money, A.T - B.T >= f and B.W - A.W >= f. Shortage card (R 53) unchanged. Card codes 51 / 53 / 55.
- Per good while it has a card: `tl_<g>_vlb` = 100 x rev (target below the current level) + 10 x country + treasury; trade-off option A: `vta` (level), `vTa`, `vWa`, `vla` (labels). Go code = country Good or About even; Test code ("~") = Probably good or shortage. The goods-scope reader of the old `vpm` slot now reads `vlb` (tariff-bar hover).
- Apply A = chip 3000 + good index (sets `vta`); Apply B = the normal Apply chip. Apply marker `tl_<g>_abi` = level + 10 x pick (6 A, 7 B); the level check writes `tl_<g>_adi` = 1 or the pick. Tracker origins 6 (trade-off, treasury pick: prediction frozen from option A) and 7 (country pick); both count as Trade Lab's calls (`tli_gen.SC_T`).
- Automatic (AUTO `rv=9`, `rv=10` since 3.16.0 = Good first by Net, then Probably good by fewest finished cases of its situation type; the AUTO line reports the first applied change): candidates = clean winners (no `vta`, no shortage flag) whose country label is Good or Probably good (Probably good = experiment, x=1 / exp=1 / tracker au=2, modes 1 and 3 only); up to 8 open, best Net first; a costing option (Sett < 0) needs -Sett <= cost cap (`tl_ar_budget`, AUTOC r=7) and a non-negative weekly balance (`net_fixed_income`, r=8). The 3.14.17 full-hub stopgap and the 3.14.19 single experiment slot are retired. AUTOC / AUTOAPPLY carry `lab=`, AUTO carries `nfi=` / `cap=`.
- Logs: WHY adds tof / lab / al / alab / asett / aw / flr / wl; SELFCHK adds input `flr=` and results `tof bWl blt blc aSett aW alt alc` (optA / optB removed). Checker: `python tools/tl_v2_check.py <logs>`.

## Post-mortem and screen redesign (S3 3.16.0, tracker I 0.11.0, owner Dec 7 2026; design https://claude.ai/artifact/JyNoumGK6QX3CkAXvkcYJR)
- New tracker fields (`tli_gen.ROWF`, slot and history): `pp` card price change forecast (v2 `dps` / DPK, Trade Lab `tl_<g>_vdp`), `e1` / `em` traders' earnings a lot (revenue x tq, the game's desirability base) forecast / measured, `yr` / `mo` date (0 = before the update), `id` change id (`tli_cid`), `k2..k5` step marks (0 none, 1 right, 2 wrong), `cz` / `cx` cause and factor (`tli_gen.CAUSES`), `f1` / `f2` main context flags (`tli_gen.FLAGS`). Slot only (`SLOTX`): `sy` situation type 1..10 (`sy_code`, same in both generators, asserted), `fz` flags at the change, `b0` / `q0` buy orders / production at the change. FNA = 9999999 = none.
- Stubs: `tli_fx02` step check (weeks 4/9/13/26), `tli_fx03` freeze at the change, `tli_fx04` date chain (game_date, as Smart Tax), `tli_fx05` history shift of a group, `tli_fx06` one-time migration (`tli_v11`), `tli_fx07` track record + `tli WHY`, `tli_fx08` slot pointer. No new script values or triggers: hot reload only.
- Slots: `SPLIT = False` = 12 shared open slots, yours never cut short an automatic one (the variable budget: 8 + 8 cost +1,158 against +810). History rows 0..11 automatic, 12..23 yours (`grp_rows`).
- Track record `tli_tr<sy>_n/w/m/f/r` (finished judged, worked = Net >= floor, measured / forecast Net sums, r = 100 m / f); cannot judge, about even, pre-update and < 4 weeks are left out. Advice cards: one grey "Similar past changes" line per option (`tl_<g>_vsy`, trade-off A `vsa`). Automatic (rv=10): Good first by Net, then Probably good by fewest finished cases of its type (key `tl_<g>_auk`).
- Screen: tabs Advice / Automatic / Yours / Settings (Fine removed; raises line to Advice, muted list to Settings). Folded rows (button, chip 100000 + slot / 100100 + row -> `tli_oid`), opened in place with "Why it went this way". Year printed as century text + small number (no thousands separator).
- Logs: `tli FRZ` (at the change), `tli STEP` (each checkpoint), `tli WHY` (finished), `tli SUMM` (weekly summary), `tli MIG` (once). Checker: `python tools/tli_why_check.py <logs>` (`--selftest`).
- S3 3.16.2 (tracker I 0.11.1, mock-up artboard 4 "Finished2", owner Dec 7 2026): cause rule: about even outranks the chain only without a forecast (cz 42) or with a forecast also under the floor (cz 43 "small, as forecast"); a forecast >= the floor runs the normal chain (k5 compares signed). Track record leaves out |Net| < floor (not cz 42). cx of causes 10 / 11 = demand / production ratio (tli_qr3 / tli_qr4). Display flag 10 = the price reached the cap only after the change (q6 from lim, fz bit 2 clear); q6 still feeds the cause. STEP adds `fa dr qr rv=2`, WHY `rv=2`; tli_why_check applies the new rules to rv=2 lines only. S3 3.16.3 (I 0.11.2): a level that moved in the week the trade law changed (lawchg 1) opens no evaluation (log `tli LAWSKIP`); a hand change that same week is skipped too.
- Cards (tli_gen row_card / open_card): line 1 badge, good, levels, coloured outcome box (TAGS2); line 2 date · weeks · Net vs forecast · forecast check (fc_check) and Show / Hide (no triangle glyph in the game font, also the learned toggle). Open: sentence, per-week table (Forecast | Wk 4 | Wk 9 | Wk 13 | Wk 26 / End / Now), grey facts line, steps with units (price in %, Divide_CFixedPoint), context line (flags + who + settled / other changes / cut short), Why. Money: sign + @money! + separators, K from 100,000 on totals. slot_block / hist_block / why_steps are no longer on screen (TAB_GUI unused).
"""

files[".gitignore"] = "__pycache__/\n*.pyc\n"

# ---------------- Stage 2 step 2: share readers + DES calibration log ----------------
# market_goods_export_share / market_goods_import_share: market-goods scope triggers (common/achievements/ip4_iberian_twilight_achievements.txt:12
# `mg:sugar = { market_goods_export_share >= 0.25 }`; trigger_localization 00_trigger_localization.txt:3118-3129). They give the MARKET's share of GLOBAL
# exports / imports of the good, not a per-country share: that is the closest script source (no country-level share trigger exists). Read into a script value the
# same way as tl_v_imports (probe-proven `scope:tl_mg = { add = <market goods trigger> }` form); the form for the share triggers is unproven until the first DES line.
files["common/script_values/tl_values.txt"] += (
    "\n# S2 2.2: share of global exports / imports of the saved market-goods scope scope:tl_mg (see generate.py comment).\n"
    "tl_svx01 = {\n\tvalue = 0\n\tscope:tl_mg = { add = market_goods_export_share }\n}\n"
    "tl_svx02 = {\n\tvalue = 0\n\tscope:tl_mg = { add = market_goods_import_share }\n}\n")

def gen_des():
    """tl_des_log (called from tl_scan_end after the publish): one `tl DES` line per watched good x direction at the best hub. Main build only."""
    w = Out()
    w.l("# S2 2.2 calibration log (main build only): rev = revenue per unit at the best hub after the CURRENT level's rate")
    w.l("# imports: P - Pin - r*P0 ; exports: Pout - P - r*P0 (r signed: tariff +, subvention -). Fitted by tools/tl_desire_fit.py.")
    w.o("tl_des_log")
    w.o("if")
    w.l("limit = { exists = market }")
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.o("limit")
        w.l("is_target_in_variable_list = { name = tl_watch_p target = g:%s }" % g)   # S3 3.14.13: goods read in detail this week
        w.o("market")
        w.l("exists = mg:%s" % g)
        w.c()
        w.c()
        w.o("market")
        w.o("mg:%s" % g)
        w.l("save_scope_as = tl_mg")
        w.c()
        w.c()
        w.l(sv("tl_d_sx", "tl_svx01"))
        w.l(sv("tl_d_sm", "tl_svx02"))
        w.l(sv("tl_d_p", PRICE[g]))
        w.o("if")
        w.l("limit = { has_variable = %smp }" % P)
        w.l(sv("tl_d_p", "var:%smp" % P))
        w.c()
        w.l(sv("tl_d_abs", 0))
        w.o("if")
        w.l("limit = { has_variable = %sprod has_variable = %scons }" % (P, P))
        w.l(sv("tl_d_pc", "var:%sprod" % P))
        w.l(cv("tl_d_pc", "var:%scons" % P))
        w.o("if")
        w.l("limit = { var:tl_d_pc = 0 }")
        w.l(sv("tl_d_abs", 1))
        w.c()
        w.c()
        w.l(sv("tl_d_pw", 0))
        w.o("if")
        w.l("limit = { has_variable = %spw }" % P)
        w.l(sv("tl_d_pw", "var:%spw" % P))
        w.c()
        w.l(sv("tl_d_sh", 0))
        w.o("if")
        w.l("limit = { has_variable = %ssh }" % P)
        w.l(sv("tl_d_sh", "var:%ssh" % P))
        w.c()
        for d, xv, pv, av, rt, vol, share in (("i", "bxi", "bpi", "bai", "ir", "imp", "tl_d_sx"), ("e", "bxe", "bpe", "bae", "er", "exp", "tl_d_sm")):
            w.o("if")
            w.l("limit = { has_variable = %s%s has_variable = %s%s }" % (P, xv, P, pv))
            w.l(sv("tl_d_ok", 0))
            for k in range(1, HUBN + 1):
                w.o("if")
                w.l("limit = { var:%s%s = %d }" % (P, xv, k))
                w.o("if")
                w.l("limit = { has_variable = tl_hub%d_st }" % k)
                w.l(sv("tl_d_hs", "var:tl_hub%d_st" % k))
                w.l(sv("tl_d_cap", "var:tl_hub%d_cap" % k))
                w.l(sv("tl_d_capu", "var:tl_hub%d_capu" % k))
                w.l(sv("tl_d_ok", 1))
                w.c()
                w.c()
            w.o("if")
            w.l("limit = { var:tl_d_ok = 1 }")
            w.l(sv("tl_d_r", 0))
            w.l(sv("tl_d_rok", 0))
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, rt))
            w.l(sv("tl_d_r", "var:%s%s" % (P, rt)))
            w.l(sv("tl_d_rok", 1))
            w.c()
            if d == "i":
                w.l(sv("tl_d_rev", "var:tl_d_p"))
                w.l(cv("tl_d_rev", "-var:%s%s" % (P, pv)) if False else "change_variable = { name = tl_d_rev subtract = var:%s%s }" % (P, pv))
            else:
                w.l(sv("tl_d_rev", "var:%s%s" % (P, pv)))
                w.l("change_variable = { name = tl_d_rev subtract = var:tl_d_p }")
            w.l("change_variable = { name = tl_d_rev add = { value = var:tl_d_r multiply = -%s } }" % PRICE[g])
            w.l(sv("tl_d_vol", "var:%s%s" % (P, vol)))
            w.l(sv("tl_d_dv", 0))
            w.l(sv("tl_d_dok", 0))
            if d == "i":
                w.o("if")
                w.l("limit = { has_variable = %srn }" % P)
                w.o("if")
                w.l("limit = { var:%srn >= 2 has_variable = %simp_r1 }" % (P, P))
                w.l(sv("tl_d_dv", "var:%simp" % P))
                w.l("change_variable = { name = tl_d_dv subtract = var:%simp_r1 }" % P)
                w.l(sv("tl_d_dok", 1))
                w.c()
                w.c()
            else:
                w.o("if")
                w.l("limit = { has_variable = %sexpp }" % P)
                w.l(sv("tl_d_dv", "var:%sexp" % P))
                w.l("change_variable = { name = tl_d_dv subtract = var:%sexpp }" % P)
                w.l(sv("tl_d_dok", 1))
                w.c()
            w.l(sv("tl_d_adv", 0))
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, av))
            w.l(sv("tl_d_adv", "var:%s%s" % (P, av)))
            w.c()
            pk = "pin" if d == "i" else "pout"
            w.l('debug_log = "tl DES %s %s %s hub=[THIS.GetCountry.MakeScope.Var(\'tl_d_hs\').GetState.GetStateRegion.GetNameNoFormatting] rev=%s tq=%s r=%s share=%s sh=%s vol=%s dvol=%s cap=%s capu=%s %s=%s pw=%s adv=%s p=%s abs=%s p0=%s dok=%s rok=%s"' % (
                D, g, d, V("tl_d_rev", "|3"), TQ[g], V("tl_d_r", "|4"), V(share, "|4"), V("tl_d_sh", "|3"), V("tl_d_vol", "|2"), V("tl_d_dv", "|2"),
                V("tl_d_cap", "|0"), V("tl_d_capu", "|0"), pk, V(P + pv, "|3"), V("tl_d_pw", "|3"), V("tl_d_adv", "|4"), V("tl_d_p", "|3"),
                V("tl_d_abs", "|0"), PRICE[g], V("tl_d_dok", "|0"), V("tl_d_rok", "|0")))
            w.c()
            w.c()
        for av in ("bai", "bae"):
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, av))
            w.l("remove_variable = %s%s" % (P, av))
            w.c()
        w.c()
    w.c()
    w.c()
    return w.text()

if not PROD:
    files["common/scripted_effects/tl_effects.txt"] += "\n" + gen_des()

# ---------------- Stage 2 step 3: advisor (tl_adv_run) ----------------
# Calibration is NOT done yet (first fit separation 0.893 < 0.9): the advisor runs the evaluator uncalibrated, exactly what the oracle's
# uncal mode expects (a = 1/(0.25 P0), u = 100, cal = 0 -> the evaluator ignores a/u and uses its a-priori constants and the +-band).
# A later fit replaces these three constants (and sets DESIRE_CAL = 1 once separation >= 0.9).
DESIRE_K = 1.0     # a = DESIRE_K / (0.25 * P0)   (a-priori slope of revenue -> desirability)
DESIRE_U = 100     # a-priori u (units of the subvention/tariff terms)
ADV_K = SIM.ADV_K  # sorted cost slots of the total-cap pass (see tl_eval_sim.scorecard_script)
# S3 3.1 group cap (tl_adv_good / tl_adv_run): one winner per good x direction; winners with a cost are kept in GRP_K slots sorted by the
# oracle score (SR16, best first: tl_ar_gs<i> score, tl_ar_gc<i> cost > 0, tl_ar_ga<i> admitted) and admitted best-value-first while the running
# cost stays <= cap x weekly income (a winner that does not fit is skipped, later cheaper ones may still fit). Cheapest-first (Stage 2) would
# admit the weakest advice first once every level is a candidate (Mexico 1839: tools +220 a week before paper +902).
GRP_K = 16
# Packed result per good x direction (player variable tl_<g>_ap<i|e>), decimal digits, all integers (< 1e13):
#   pack = rec + 10*shown + 100*cm + 10000*cp + 1000000*(verb + 10*mode)
#   rec   0..6 recommended level index (0 Max tariff .. 3 None .. 6 Max subvention), 7 = Hold
#   shown 0..6 level index of the candidate whose numbers are stored (= rec, or the better-ranked candidate when Hold), 7 = none
#   cm/cp final code (posture*10+plausibility, after the cap pass) of candidate L-1 / L+1, 99 = candidate does not exist
#   verb  1 Cut 2 Try 3 Raise of the shown candidate (0 none); mode 0 required response x*, 1 tolerance x+ (n0 >= 0) of the shown candidate
#   + 1e9 x cell code (scorecard advice text, see tl_adv_good: 0 none, 1 Hold, 2..23 verb/target/Go|Test, 99 muted); + 1e11 = stale (tl_stale_mark)
# plus tl_<g>_an<d> = n0 of the shown candidate and tl_<g>_ax<d> = pessimistic x (x* or x+; -1 = none). x central, worst, D1,
# other effects and the G interval are NOT persisted (ADV log lines only).
def gen_adv():
    SV = lambda n, v: sv("tl_ar_" + n, v)
    AE = lambda n, v: sv("tl_ae_" + n, v)
    out = ""
    # ---- tl_fx06: reset the cap pass (array + counters) ----
    w = Out()
    w.l("# tl_fx06: reset the total-cap pass (sorted cost array, counters)")
    w.o("tl_fx06")
    for i in range(1, ADV_K + 1):
        w.l(SV("s%d" % i, 0))
    for n, v in (("mtot", 0), ("hid", 0), ("ovf", 0), ("T", -1), ("tie", 0), ("grp", 0)):
        w.l(SV(n, v))
    for i in range(1, GRP_K + 1):
        for a in ("gs", "gc", "ga"):
            w.l(SV("%s%d" % (a, i), 0))
    w.l(sv("tl_adv_n", 0))
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx01: sorted insert of tl_ar_ins (> 0) into the ADV_K smallest costs ----
    w = Out()
    w.l("# tl_fx01: insert var:tl_ar_ins (> 0) into the sorted array tl_ar_s1..s%d (ascending, 0 = empty); larger values fall off the end" % ADV_K)
    w.o("tl_fx01")
    for i in range(1, ADV_K + 1):
        w.o("if")
        w.o("limit")
        w.l("var:tl_ar_ins > 0")
        w.o("OR")
        w.l("var:tl_ar_s%d = 0" % i)
        w.l("var:tl_ar_ins < var:tl_ar_s%d" % i)
        w.c()
        w.c()
        w.l(SV("tmp", "var:tl_ar_s%d" % i))
        w.l(SV("s%d" % i, "var:tl_ar_ins"))
        w.l(SV("ins", "var:tl_ar_tmp"))
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx02: IsValid bit of level tl_ar_lc in the bit mask tl_ar_vb -> tl_ae_valid ----
    w = Out()
    w.l("# tl_fx02: in var:tl_ar_vb (sum of 2^level over IsValid levels), out tl_ae_valid = bit of level var:tl_ar_lc")
    w.o("tl_fx02")
    w.l(SV("tmp", "var:tl_ar_vb"))
    w.l(AE("valid", 0))
    for i in range(6, -1, -1):
        w.o("if")
        w.l("limit = { var:tl_ar_tmp >= %d }" % (2 ** i))
        w.l("change_variable = { name = tl_ar_tmp subtract %d }" % (2 ** i) if False else "change_variable = { name = tl_ar_tmp subtract = %d }" % (2 ** i))
        w.o("if")
        w.l("limit = { var:tl_ar_lc = %d }" % i)
        w.l(AE("valid", 1))
        w.c()
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx05: hub row of index tl_ar_hx ----
    w = Out()
    w.l("# tl_fx05: in var:tl_ar_hx (hub index 1..%d); out tl_ar_hok, tl_ar_hcap, tl_ar_hcapu" % HUBN)
    w.o("tl_fx05")
    w.l(SV("hok", 0))
    w.l(SV("hcap", 0))
    w.l(SV("hcapu", 0))
    for k in range(1, HUBN + 1):
        w.o("if")
        w.l("limit = { var:tl_ar_hx = %d has_variable = tl_hub%d_st has_variable = tl_hub%d_cap has_variable = tl_hub%d_capu }" % (k, k, k, k))
        w.l(SV("hcap", "var:tl_hub%d_cap" % k))
        w.l(SV("hcapu", "var:tl_hub%d_capu" % k))
        w.l(SV("hok", 1))
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_adv_dir: start a direction group (reset the best-candidate tracker) ----
    w = Out()
    w.l("# tl_adv_dir: new direction group (one good x one direction, or one direction of a scorecard): reset the best-candidate tracker")
    w.o("tl_adv_dir")
    for n, v in (("bkey", 99), ("bn0", 0), ("bxp", -1), ("blc", 7), ("bverb", 0), ("bmode", 0), ("cm", 99), ("cp", 99),
                 ("bsc", 0), ("bw", 0), ("bpl", 0), ("bcost", 0), ("bcs", -1), ("ovc", 0), ("bys", -1), ("ncand", 0), ("nbig", 0)):
        w.l(SV(n, v))
    for pf in ("m", "p"):
        for n, v in (("code", -1), ("n0", 0), ("xs", -1), ("xp", -1), ("w", 0), ("cap", -1)):
            if PROD and n not in ("n0", "w"):
                continue
            w.l(SV("%s_%s" % (pf, n), v))
    w.c()
    out += w.text() + "\n"
    # ---- tl_adv_pick: one evaluated candidate (tl_ae_* outputs) ----
    w = Out()
    w.l("# tl_adv_pick: in the tl_ae_* outputs of one candidate, var:tl_ar_pass (1 = collect costs, 2 = decide), var:tl_ar_cs (0 = L-1, 1 = L+1),")
    w.l("# var:tl_ar_lc (candidate id: level index, or the scorecard position). Pass 1: sort the cost of Test n0 < 0 candidates into the array, count hidden")
    w.l("# revenue steps. Pass 2: total cap (admitted while the running sum <= cap x income, cheapest first) -> over-cap candidates become Avoid")
    w.l("# (40 + plausibility); the best recommendable Go/Test candidate (Go over Test, then higher n0, first listed wins) is tracked per direction group;")
    w.l("# when nothing is recommendable the best-ranked candidate is tracked as the one to show (key >= 10).")
    # S3 3.1 group mode (var:tl_ar_grp = 1, set by tl_adv_good; 0 = the self-test scorecards, unchanged): every level of one good x direction is a
    # candidate (slots tl_ar_cs 0 = L-1, 1 = L+1, 2.. = the other levels). The best one is tracked WITHOUT the cap in both passes (ranked by the
    # oracle score SR16 = central net at the settle point, else n0); tl_adv_good puts only that winner through the total cap.
    w.o("tl_adv_pick")
    w.o("if")
    w.l("limit = { var:tl_ar_grp = 1 var:tl_ae_posture = 3 var:tl_ae_n0 < 0 }")
    w.l(SV("cost", 0))
    w.l("change_variable = { name = tl_ar_cost subtract = var:tl_ae_n0 }")
    w.o("if")
    w.l("limit = { var:tl_ar_cost > var:tl_ar_budget }")
    w.l(AE("posture", 4))
    w.l(AE("code", 40))
    w.l("change_variable = { name = tl_ae_code add = var:tl_ae_pl }")
    w.l("change_variable = { name = tl_ar_nbig add = 1 }")
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_pass = 1 }")
    w.o("if")
    w.l("limit = { var:tl_ae_posture = 3 var:tl_ae_n0 < 0 var:tl_ar_grp = 0 }")
    w.l("change_variable = { name = tl_ar_mtot add = 1 }")
    w.l(SV("ins", 0))
    w.l("change_variable = { name = tl_ar_ins add = { value = var:tl_ae_n0 multiply = -1 } }")
    w.l("tl_fx01 = yes")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ae_revs = 1 var:tl_ae_raise_on = 0 OR = { var:tl_ar_grp = 0 var:tl_ar_cs = 0 } }")
    w.l("change_variable = { name = tl_ar_hid add = 1 }")
    w.c()
    w.c()
    w.o("else")
    w.l(SV("cf", -1))
    w.o("if")
    w.l("limit = { var:tl_ae_posture = 3 var:tl_ae_n0 < 0 var:tl_ar_grp = 0 }")
    w.l(SV("cost", 0))
    w.l("change_variable = { name = tl_ar_cost add = { value = var:tl_ae_n0 multiply = -1 } }")
    w.o("if")
    w.l("limit = { var:tl_ar_cost < var:tl_ar_T }")
    w.l(SV("cf", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ar_cost = var:tl_ar_T var:tl_ar_tie > 0 }")
    w.l("change_variable = { name = tl_ar_tie subtract = 1 }")
    w.l(SV("cf", 1))
    w.c()
    w.o("else")
    w.l(SV("cf", 0))
    w.l(AE("posture", 4))
    w.l(AE("code", 40))
    w.l("change_variable = { name = tl_ae_code add = var:tl_ae_pl }")
    w.c()
    w.c()
    # candidate record (n0 / worst in both builds: trap + "changes nothing" filter; the rest is log scratch, main build only) and the final code
    # of the two adjacent candidates
    w.o("if")
    w.l("limit = { var:tl_ar_cs = 0 }")
    w.l(SV("cm", "var:tl_ae_code"))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ar_cs = 1 }")
    w.l(SV("cp", "var:tl_ae_code"))
    w.c()
    for cs, pf in ((0, "m"), (1, "p")):
        w.o("if")
        w.l("limit = { var:tl_ar_cs = %d }" % cs)
        w.l(SV(pf + "_n0", "var:tl_ae_n0"))
        w.l(SV(pf + "_w", "var:tl_ae_worst"))
        if not PROD:
            w.l(SV(pf + "_code", "var:tl_ae_code"))
            w.l(SV(pf + "_xs", -1))
            w.o("if")
            w.l("limit = { var:tl_ae_xcok = 1 }")
            w.l(SV(pf + "_xs", "var:tl_ae_xc"))
            w.c()
            w.l(SV(pf + "_xp", -1))
            w.o("if")
            w.l("limit = { var:tl_ae_xpok = 1 }")
            w.l(SV(pf + "_xp", "var:tl_ae_xp"))
            w.c()
            w.l(SV(pf + "_cap", "var:tl_ar_cf"))
        w.c()
    w.c()   # else (pass 2)
    # ---- ranking (pass 2 always; pass 1 only in group mode, to find the winner whose cost enters the cap) ----
    w.o("if")
    w.l("limit = { OR = { var:tl_ar_pass = 2 var:tl_ar_grp = 1 } }")
    # ranking key: tier 0 = recommendable Go/Test, tier 1 = everything else; then Go < Test < Avoid < Blocked < Unknown
    w.l(SV("key", 10))
    w.o("if")
    w.l("limit = { var:tl_ae_recm = 1 }")
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("var:tl_ae_posture = 2")
    w.l("var:tl_ae_posture = 3")
    w.c()
    w.c()
    w.l(SV("key", 0))
    w.c()
    w.c()
    for post, rank in ((2, 0), (3, 1), (4, 2), (1, 3), (0, 4)):
        w.o("if")
        w.l("limit = { var:tl_ae_posture = %d }" % post)
        w.l("change_variable = { name = tl_ar_key add = %d }" % rank)
        w.c()
    # tie-break value: n0 (self-test scorecards) or the oracle score SR16 (group mode). A non-adjacent level only competes when it is
    # recommendable Go/Test (key < 10): the candidate shown for a Hold / trap stays one of the two adjacent ones.
    w.l(SV("rk", "var:tl_ae_n0"))
    w.o("if")
    w.l("limit = { var:tl_ar_grp = 1 }")
    w.l(SV("rk", "var:tl_ae_sc"))
    w.c()
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("var:tl_ar_cs < 2")
    w.l("var:tl_ar_key < 10")
    w.c()
    w.o("OR")
    w.l("var:tl_ar_key < var:tl_ar_bkey")
    w.o("AND")
    w.l("var:tl_ar_key = var:tl_ar_bkey")
    w.l("var:tl_ar_rk > var:tl_ar_bsc")
    w.c()
    w.c()
    w.c()
    w.l(SV("bkey", "var:tl_ar_key"))
    w.l(SV("bsc", "var:tl_ar_rk"))
    w.l(SV("bn0", "var:tl_ae_n0"))
    w.l(SV("bw", "var:tl_ae_worst"))
    w.l(SV("bpl", "var:tl_ae_pl"))
    w.l(SV("bcs", "var:tl_ar_cs"))
    w.l(SV("bcost", 0))
    w.o("if")
    w.l("limit = { var:tl_ae_posture = 3 var:tl_ae_n0 < 0 }")
    w.l("change_variable = { name = tl_ar_bcost subtract = var:tl_ae_n0 }")
    w.c()
    w.l(SV("bys", -1))
    w.o("if")
    w.l("limit = { var:tl_ae_ysok = 1 }")
    w.l(SV("bys", "var:tl_ae_ys"))
    w.c()
    w.l(SV("bxp", -1))
    w.o("if")
    w.l("limit = { var:tl_ae_xpok = 1 }")
    w.l(SV("bxp", "var:tl_ae_xp"))
    w.c()
    w.l(SV("blc", "var:tl_ar_lc"))
    w.l(SV("bverb", "var:tl_ae_verb"))
    w.l(SV("bmode", "var:tl_ae_mode"))
    w.c()
    w.c()   # ranking
    w.c()
    out += w.text() + "\n"
    # ---- tl_adv_cap: threshold from the sorted array ----
    w = Out()
    w.l("# tl_adv_cap: after pass 1. Admit the cheapest costs while the running sum <= var:tl_ar_budget (cap x weekly income); stop at the first overflow.")
    w.l("# out: tl_adv_n (admitted), tl_ar_T (largest admitted cost, -1 = none), tl_ar_tie (admitted slots equal to T), tl_ar_run, tl_ar_ovf (array too small)")
    w.o("tl_adv_cap")
    for n, v in (("run", 0), ("stop", 0), ("T", -1), ("tie", 0), ("ovf", 0)):
        w.l(SV(n, v))
    w.l(sv("tl_adv_n", 0))
    for i in range(1, ADV_K + 1):
        w.o("if")
        w.l("limit = { var:tl_ar_stop = 0 var:tl_ar_s%d > 0 }" % i)
        w.l(SV("tmp", "var:tl_ar_run"))
        w.l("change_variable = { name = tl_ar_tmp add = var:tl_ar_s%d }" % i)
        w.o("if")
        w.l("limit = { var:tl_ar_tmp <= var:tl_ar_budget }")
        w.l(SV("run", "var:tl_ar_tmp"))
        w.l("change_variable = { name = tl_adv_n add = 1 }")
        w.o("if")
        w.l("limit = { var:tl_ar_s%d = var:tl_ar_T }" % i)
        w.l("change_variable = { name = tl_ar_tie add = 1 }")
        w.c()
        w.o("else")
        w.l(SV("tie", 1))
        w.c()
        w.l(SV("T", "var:tl_ar_s%d" % i))
        w.c()
        w.o("else")
        w.l(SV("stop", 1))
        w.c()
        w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_stop = 0 var:tl_ar_mtot > %d }" % ADV_K)
    w.l(SV("ovf", 1))
    w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_adv_good: one good x direction (inputs set by tl_fx04) ----
    w = Out()
    w.l("# tl_adv_good: one good x one direction. In: tl_ae_* common inputs (P0 P B Sl V0 r0 k-inputs G1 Gc G dirE shortage tq share prod cons cal a u")
    w.l("# rates_known g_q stale raise_on owner muted), tl_ar_L (current level), tl_ar_vb (IsValid bit mask), hub: tl_ar_hok/hcap/hcapu + tl_ae_h1px.")
    w.l("# Evaluates the candidates L-1 and L+1; pass 2 also packs the result into tl_ar_opack (see generate.py).")
    w.o("tl_adv_good")
    w.l(AE("kr0", "var:tl_ae_r0"))
    # S3 3.13.2 (review H10): the market tariff / subvention balance (tx) is the whole good's, so a week with BOTH directions priced cannot be split:
    # no learning of k from that week (kr0 = 0 -> tl_eval_ir proc kh gives k = 1, flag 3 = assumed, "split unverified"; flag 1 = measured needs one priced direction)
    w.o("if")
    w.l("limit = { NOT = { var:tl_ae_r0 = 0 } NOT = { var:tl_ae_klast = 0 } }")
    w.l(AE("kr0", 0))
    w.c()
    w.l(AE("kP0", "var:tl_ae_P0"))
    w.l(AE("kV0", "var:tl_ae_V0"))
    w.l(AE("klast", 0))
    w.l(AE("khas", 0))
    w.l("tl_ae_kh = yes")
    w.l(AE("k", "var:tl_ae_kk"))
    w.l(AE("nh", 0))
    w.l(AE("h1hr", 0))
    w.l(AE("h1fu", 0))
    w.o("if")
    w.l("limit = { var:tl_ar_hok = 1 }")
    w.l(AE("nh", 1))
    w.o("if")
    w.l("limit = { var:tl_ar_hcapu >= var:tl_ar_hcap }")
    w.l(AE("h1fu", 1))
    w.c()
    w.o("else")
    w.l(AE("h1hr", "var:tl_ar_hcap"))
    w.l("change_variable = { name = tl_ae_h1hr subtract = var:tl_ar_hcapu }")
    w.l("change_variable = { name = tl_ae_h1hr multiply = var:tl_ae_tq }")
    w.c()
    w.c()
    w.l("tl_adv_dir = yes")
    w.l(SV("grp", 1))
    # S3 3.1 (Raymond, 5 Dec 2026: "sometimes moving more than 1 step is what we want"): slots 0 / 1 = L-1 / L+1 as before, 2..8 = levels 0..6
    # (tl_fx03 drops L and its two neighbours, and the levels that cannot be recommended).
    for cs in range(0, 9):
        w.l(SV("cs", cs))
        w.l("tl_fx03 = yes")
        w.o("if")
        w.l("limit = { var:tl_ar_exist = 1 }")
        w.l("change_variable = { name = tl_ar_ncand add = 1 }")
        w.l("tl_adv_pick = yes")
        if not PROD:
            w.o("if")
            w.l("limit = { var:tl_ar_pass = 2 }")
            w.l('debug_log = "tl CAND %s e=%s cs=%s lc=%s code=%s r1=%s n0=%s xc=%s/%s xp=%s/%s ys=%s/%s ns=%s sc=%s rev=%s d1=%s w=%s"' % (
                D, V("tl_ae_dirE", "|0"), V("tl_ar_cs", "|0"), V("tl_ar_lc", "|0"), V("tl_ae_code", "|0"), V("tl_ae_r1", "|4"), V("tl_ae_n0", "|2"),
                V("tl_ae_xc", "|1"), V("tl_ae_xcok", "|0"), V("tl_ae_xp", "|1"), V("tl_ae_xpok", "|0"), V("tl_ae_ys", "|1"), V("tl_ae_ysok", "|0"),
                V("tl_ae_nets", "|2"), V("tl_ae_sc", "|2"), V("tl_ae_revb", "|2"), V("tl_ae_d1", "|1"), V("tl_ae_worst", "|2")))
            w.c()
        w.c()
    # the winner (and only the winner) goes through the total cap: pass 1 inserts its cost, pass 2 tests it against the threshold
    w.o("if")
    w.l("limit = { var:tl_ar_pass = 1 var:tl_ar_bkey < 10 var:tl_ar_bcost > 0 }")
    w.l("change_variable = { name = tl_ar_mtot add = 1 }")
    w.l(SV("ins", "var:tl_ar_bsc"))
    w.l(SV("inc", "var:tl_ar_bcost"))
    for i in range(1, GRP_K + 1):   # sorted insert (score descending; gc = 0 marks an empty slot)
        w.o("if")
        w.l("limit = { var:tl_ar_inc > 0 OR = { var:tl_ar_gc%d = 0 var:tl_ar_ins > var:tl_ar_gs%d } }" % (i, i))
        w.l(SV("tmp", "var:tl_ar_gs%d" % i))
        w.l(SV("gs%d" % i, "var:tl_ar_ins"))
        w.l(SV("ins", "var:tl_ar_tmp"))
        w.l(SV("tmp", "var:tl_ar_gc%d" % i))
        w.l(SV("gc%d" % i, "var:tl_ar_inc"))
        w.l(SV("inc", "var:tl_ar_tmp"))
        w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_inc > 0 }")
    w.l(SV("ovf", 1))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_pass = 2 var:tl_ar_bkey < 10 var:tl_ar_bcost > 0 }")
    w.l(SV("tmp", 0))
    for i in range(1, GRP_K + 1):
        w.o("if")
        w.l("limit = { var:tl_ar_ga%d = 1 var:tl_ar_gc%d = var:tl_ar_bcost var:tl_ar_gs%d = var:tl_ar_bsc }" % (i, i, i))
        w.l(SV("tmp", 1))
        w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_tmp = 0 }")
    w.l(SV("ovc", 1))
    w.l(SV("bkey", 12))
    for cs, cv in ((0, "cm"), (1, "cp")):
        w.o("if")
        w.l("limit = { var:tl_ar_bcs = %d }" % cs)
        w.l(SV(cv, 40))
        w.l("change_variable = { name = tl_ar_%s add = var:tl_ar_bpl }" % cv)
        w.c()
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_pass = 2 }")
    w.l(SV("rec", -1))
    w.o("if")
    w.l("limit = { var:tl_ar_bkey < 10 }")
    w.l(SV("rec", "var:tl_ar_blc"))
    w.c()
    # S2 2.7.3 (Raymond, Dec 4 2026, new game log): no suggestion that changes nothing - the shown step earns / costs under 1 a week now
    # (|n0| < 1) and its worst case is also under 1 (no effect on state purchases), e.g. a tariff raise on a good with zero imports. -> Hold.
    # S3 3.0.1: only the tariff-side step (m) is filtered. A subsidy-side step (p) with n0 = 0 is an untraded good whose trade is predicted
    # to start (the evaluator already returned Go/Test for it) - hiding it was a 2.7.3 regression (1 hit in the 1836 log).
    w.l(SV("nofx", 0))
    w.o("if")
    w.l("limit = { var:tl_ar_rec >= 0 var:tl_ar_blc < var:tl_ar_L var:tl_ar_bn0 > -1 var:tl_ar_bn0 < 1 var:tl_ar_bw > -1 var:tl_ar_bw < 1 }")
    w.l(SV("rec", -1))
    w.l(SV("nofx", 1))
    w.c()
    w.l(SV("opack", 7))
    w.o("if")
    w.l("limit = { var:tl_ar_rec >= 0 }")
    w.l(SV("opack", "var:tl_ar_rec"))
    w.c()
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_blc multiply = 10 } }")
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_cm multiply = 100 } }")
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_cp multiply = 10000 } }")
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_bverb multiply = 1000000 } }")
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_bmode multiply = 10000000 } }")
    # scorecard cell code (digits 1e9..1e10 of the pack, GUI reads it by range tests): 0 none / blocked, 1 Hold, 2..23 verb x target x Go|Test, 99 muted
    #   code = 2 + 2*lc + t + {Raise 0, Cut 4, Try 8}   (t 0 Go, 1 Test; Raise lc 0..2, Cut lc 1..5, Try lc 4..6)
    # tl_ar_key is a scratch of tl_adv_pick, free here.
    w.o("if")
    w.l("limit = { var:tl_ar_rec >= 0 }")
    w.l(SV("key", 2))
    w.l("change_variable = { name = tl_ar_key add = { value = var:tl_ar_blc multiply = 2 } }")
    w.l("change_variable = { name = tl_ar_key add = var:tl_ar_bkey }")
    w.o("if")
    w.l("limit = { var:tl_ar_bverb = 1 }")
    w.l("change_variable = { name = tl_ar_key add = 4 }")
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ar_bverb = 2 }")
    w.l("change_variable = { name = tl_ar_key add = 8 }")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ae_dirE = 1 var:tl_ar_xoff = 1 }")   # S2 2.7: export advice off -> not counted (the journal list hides it)
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ar_bkey = 0 }")
    w.l("change_variable = { name = tl_adv_pk add = 1 }")
    w.c()
    w.o("else")
    w.l("change_variable = { name = tl_adv_pk add = 100 }")
    w.c()
    w.c()
    w.o("else")
    w.l(SV("key", 1))
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.o("AND")
    w.l("var:tl_ar_cm >= 10")
    w.l("var:tl_ar_cm < 20")
    w.c()
    w.l("var:tl_ar_cm = 99")
    w.c()
    w.o("OR")
    w.o("AND")
    w.l("var:tl_ar_cp >= 10")
    w.l("var:tl_ar_cp < 20")
    w.c()
    w.l("var:tl_ar_cp = 99")
    w.c()
    w.o("NOT")
    w.o("AND")
    w.l("var:tl_ar_cm = 99")
    w.l("var:tl_ar_cp = 99")
    w.c()
    w.c()
    w.c()
    w.l(SV("key", 0))
    w.c()
    # S2 2.7 "trap" (journal advice list): no recommendation, the shown candidate is L-1 (the revenue step: one step toward
    # tariffs always raises treasury income), it earns money now (n0 > 0) and its final posture is Avoid (code 40..49).
    # The trap persists its worst-case weekly result as a positive loss in tl_<g>_ax<d> (via tl_ar_bxp; x itself is not shown for a trap).
    w.o("if")
    w.l("limit = { var:tl_ar_key = 1 var:tl_ar_cm >= 40 var:tl_ar_cm < 50 var:tl_ar_m_n0 > 0 var:tl_ar_m_w < 0 var:tl_ar_bcs = 0 }")
    w.l(SV("key", 25))
    w.l(SV("bxp", "var:tl_ar_m_w"))
    w.l("change_variable = { name = tl_ar_bxp multiply = -1 }")
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ae_muted = 1 }")
    w.l(SV("key", 99))
    w.c()
    # S2 2.7: trap count (x 10000 in tl_adv_pk, read by the journal entry); exports are not counted while export advice is off
    w.o("if")
    w.l("limit = { var:tl_ar_key = 25 OR = { var:tl_ae_dirE = 0 var:tl_ar_xoff = 0 } }")
    w.l("change_variable = { name = tl_adv_pk add = 10000 }")
    w.c()
    w.l("change_variable = { name = tl_ar_opack add = { value = var:tl_ar_key multiply = 1000000000 } }")
    w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx03: one candidate (slot tl_ar_cs of level tl_ar_L) -> inputs + tl_adv_eval ----
    w = Out()
    w.l("# tl_fx03: candidate var:tl_ar_cs (0 = L-1, 1 = L+1) of level var:tl_ar_L. out: tl_ar_exist, tl_ar_lc, tl_ae_r1/valid/verb/sd, tl_adv_eval outputs.")
    w.l("# verb: toward neutral (level 3) = Cut 1, away toward subsidy = Try 2, away toward tariff = Raise 3. sd: +1 toward subsidy (volume up), -1 toward tariff.")
    w.o("tl_fx03")
    w.l(SV("exist", 0))
    w.o("if")
    w.l("limit = { var:tl_ar_cs = 0 var:tl_ar_L >= 1 }")
    w.l(SV("exist", 1))
    w.l(SV("lc", "var:tl_ar_L"))
    w.l("change_variable = { name = tl_ar_lc subtract = 1 }")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_cs = 1 var:tl_ar_L <= 5 }")
    w.l(SV("exist", 1))
    w.l(SV("lc", "var:tl_ar_L"))
    w.l("change_variable = { name = tl_ar_lc add = 1 }")
    w.c()
    # S3 3.1: slot 2 + j = level j when it is at least two steps away from L
    w.o("if")
    w.l("limit = { var:tl_ar_cs >= 2 }")
    w.l(SV("lc", "var:tl_ar_cs"))
    w.l("change_variable = { name = tl_ar_lc subtract = 2 }")
    w.l(SV("dl", "var:tl_ar_lc"))
    w.l("change_variable = { name = tl_ar_dl subtract = var:tl_ar_L }")
    w.o("if")
    w.l("limit = { OR = { var:tl_ar_dl >= 2 var:tl_ar_dl <= -2 } }")
    w.l(SV("exist", 1))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_exist = 1 }")
    w.l("tl_fx02 = yes")
    w.l(sv("tl_cur_lvl", "var:tl_ar_lc"))
    w.o("if")
    w.l("limit = { var:tl_ae_dirE = 0 }")
    w.l("tl_rate_imp = yes")
    w.c()
    w.o("else")
    w.l("tl_rate_exp = yes")
    w.c()
    w.l(AE("r1", "var:tl_cur_rate"))
    w.o("if")
    w.l("limit = { var:tl_ar_lc = 3 }")
    w.l(AE("verb", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ar_lc < 3 }")
    w.o("if")
    w.l("limit = { var:tl_ar_lc > var:tl_ar_L }")
    w.l(AE("verb", 1))
    w.c()
    w.o("else")
    w.l(AE("verb", 3))
    w.c()
    w.c()
    w.o("else")
    w.o("if")
    w.l("limit = { var:tl_ar_lc < var:tl_ar_L }")
    w.l(AE("verb", 1))
    w.c()
    w.o("else")
    w.l(AE("verb", 2))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_lc > var:tl_ar_L }")
    w.l(AE("sd", 1))
    w.c()
    w.o("else")
    w.l(AE("sd", -1))
    w.c()
    # S3 3.1: a non-adjacent level is only worth a full evaluation when it could be recommended: the game allows it (valid), and
    #   toward subsidy: imports only (an export Try is never recommendable), a hub exists and the trader's revenue per unit after the step is > 0
    #   toward tariff:  a Cut, or Raise advice is on.
    w.o("if")
    w.l("limit = { var:tl_ar_cs >= 2 }")
    w.o("if")
    w.l("limit = { var:tl_ae_valid = 0 }")
    w.l(SV("exist", 0))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ae_sd = 1 }")
    w.l(SV("rv", "var:tl_ae_P"))
    w.l("change_variable = { name = tl_ar_rv subtract = var:tl_ae_h1px }")
    w.l("change_variable = { name = tl_ar_rv subtract = { value = var:tl_ae_r1 multiply = var:tl_ae_P0 } }")
    w.o("if")
    w.l("limit = { OR = { var:tl_ae_dirE = 1 var:tl_ar_hok = 0 var:tl_ar_rv <= 0 } }")
    w.l(SV("exist", 0))
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { NOT = { var:tl_ae_verb = 1 } var:tl_ae_raise_on = 0 }")
    w.l(SV("exist", 0))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ar_exist = 1 }")
    w.l("tl_adv_eval = yes")
    w.c()
    w.c()
    w.c()
    out += w.text() + "\n"
    return out


# ---------------- S3 3.3.2: v2 engine, main build only (script mirror of tools/tl_v2.py, IR in tools/tl_v2_ir.py) ----------------
# No UI: the engine only writes `tl WHY`, `tl SELFCHK` (+ SUM) and, at a level change, `tl FCAST`. Effect names are the reserved stubs tl_fx07..tl_fx28:
# fx07..fx18 + fx26 are IR procs of tl_v2_ir.py (g, dP, scenario, y_est, classify, money, record copies, candidate, prelude, driver, trend), fx19 rates + valid bits,
# fx20 sorted insert, fx21 admission walk, fx22 / fx23 pass-through ring update / decode, fx25 reset, fx27 forecast lookup (level change), fx28 reason tally.
# fx24 (the slot writer of 3.3.0) stays an empty stub.
# S3 3.5.0 forecast v3 (tl_v2.forecast_v3): fx30 / fx31 / fx32 are IR procs (hub table insert, per-good constants, lots per candidate), fx33 fills the
# per-hub table of the weakest watched trades at the start of pass 2. New per-good variables tl_<g>_wim / tl_<g>_wex (world imports / exports, bridge).
# S3 3.5.1 forecast v3 shrink (tl_v2.shrink_v3): fx34 is an IR proc (import lots lost when D < 0: holds / stops / whole lots); the import glue drops
# tariff levels below the current level from the candidates when tl_ae_raise_on = 0 (tl_v2.import_valid_mask).
# Persistent variables of the engine: tl_v2_f1..16, tl_v2_fy1..16, tl_v2_fT1..16, tl_v2_fI1..16, tl_v2_fD1..16 (forecast table, 80) and tl_<g>_pmr (ring, one per watched good).
# Everything else (tl_ae_v2_*, tl_v2_*, tl_fc_*, tl_pn ..) is scratch and is removed again before tl_adv_run ends (see gen_adv_run) / inside the writer.
FTAB = ("f", "fy", "fT", "fI", "fD")
FT_PERSIST = ["tl_v2_%s%d" % (a, i) for a in FTAB + ("i",) for i in range(1, KS + 1)]   # S3 3.12.0: + the card id tl_v2_i<n> (tl_fx27 matches on it, C02)


def gen_v2_effects():
    out = ""
    # ---- tl_fx33 (S3 3.5.0 forecast v3): per-hub table of the weakest watched trades (tl_fx30 per trade) ----
    # A trade = one watched good x direction with volume > 0 and a known rate at its best hub (tl_<g>_bxi / bxe, hub index 1..HUBN);
    # its desirability D = trader revenue x traded quantity, revenue as v2's e0: imports mp - bpi - ir x P0, exports bpe - mp - er x P0.
    w = Out()
    w.l("# tl_fx33 (S3 3.5.0 forecast v3): run start of pass 2: zero the per-hub table tl_ae_v2_hm/hi/hn/hc (lowest side) and hs/hj/ht (S3 3.14.1 strongest side) <1..%d> and insert every watched trade with volume > 0 (tl_fx30)" % HUBN)
    w.o("tl_fx33")
    for k in range(1, HUBN + 1):
        for f in ("hm", "hi", "hn", "hc", "hs", "hj", "ht"):
            w.l(sv("tl_ae_v2_%s%d" % (f, k), 0))
    for gi, g in enumerate(ALL):
        P = "tl_%s_" % g
        for dE, pv, xv, rt, vol in ((0, "bpi", "bxi", "ir", "imp"), (1, "bpe", "bxe", "er", "exp")):
            w.o("if")
            w.l("limit = { is_target_in_global_variable_list = { name = tl_watch target = g:%s } has_variable = %smp has_variable = %s%s has_variable = %s%s has_variable = %s%s has_variable = %s%s var:%s%s > 0 }" % (
                g, P, P, pv, P, xv, P, rt, P, vol, P, vol))
            if dE == 0:
                w.l(sv("tl_ae_v2_hv", "var:%smp" % P))
                w.l("change_variable = { name = tl_ae_v2_hv subtract = var:%s%s }" % (P, pv))
            else:
                w.l(sv("tl_ae_v2_hv", "var:%s%s" % (P, pv)))
                w.l("change_variable = { name = tl_ae_v2_hv subtract = var:%smp }" % P)
            w.l("change_variable = { name = tl_ae_v2_hv subtract = { value = var:%s%s multiply = %s } }" % (P, rt, PRICE[g]))
            w.l("change_variable = { name = tl_ae_v2_hv multiply = %s }" % (TQ[g] if float(TQ[g]) > 0 else "1"))
            # S3 3.13.2 (review H03 incumbent): the trade's own policy terms exactly like the candidate (tl_v2.fc_bonus without E2 / E3):
            # + FC_SUBV x subvention (rate < 0), - FC_TARIFF x tariff (rate > 0); the rate is this trade's own direction (ir / er)
            w.o("if")
            w.l("limit = { var:%s%s < 0 }" % (P, rt))
            w.l("change_variable = { name = tl_ae_v2_hv subtract = { value = var:%s%s multiply = %s } }" % (P, rt, fnum(V2.FC_SUBV)))
            w.c()
            w.o("else_if")
            w.l("limit = { var:%s%s > 0 }" % (P, rt))
            w.l("change_variable = { name = tl_ae_v2_hv subtract = { value = var:%s%s multiply = %s } }" % (P, rt, fnum(V2.FC_TARIFF)))
            w.c()
            w.l(sv("tl_ae_v2_hb", "var:%s%s" % (P, xv)))
            w.l(sv("tl_ae_v2_hid", 1 + 2 * gi + dE))
            w.l("tl_fx30 = yes")
            w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx25: reset of the sorted list, the forecast table and the tallies (start of a v2 run) ----
    w = Out()
    w.l("# tl_fx25: v2 run start: clear the sorted card list (key / id / cost / override), the persistent forecast table and the reason tallies")
    w.o("tl_fx25")
    for i in range(1, KS + 1):
        for a in "kicx":
            w.l(sv("tl_v2_%s%d" % (a, i), 0))
        for a in (FTAB if not PROD else ("f",)):   # prod: only the pack f (target level + verdict for the admission walk); the forecast fields are log-only
            w.l(sv("tl_v2_%s%d" % (a, i), 0))
    if not PROD:
        for c in RCODES:
            w.l(sv("tl_v2_rc%d" % c, 0))
        for n in ("nbad", "nev", "ncard"):
            w.l(sv("tl_v2_" + n, 0))
    for n in ("nA", "nS", "nT"):
        w.l(sv("tl_v2_" + n, 0))
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx19: rates of the 7 levels and the IsValid bits ----
    w = Out()
    w.l("# tl_fx19: in tl_ae_dirE, var:tl_ar_vb (sum of 2^level over IsValid levels); out tl_ae_v2_rt0..6 (signed rate of each level), tl_ae_v2_vl0..6 (1 = IsValid)")
    w.o("tl_fx19")
    for l in range(7):
        w.l(sv("tl_cur_lvl", l))
        w.o("if")
        w.l("limit = { var:tl_ae_dirE = 0 }")
        w.l("tl_rate_imp = yes")
        w.c()
        w.o("else")
        w.l("tl_rate_exp = yes")
        w.c()
        w.l(sv("tl_ae_v2_rt%d" % l, "var:tl_cur_rate"))
    w.l(sv("tl_v2_vb", "var:tl_ar_vb"))
    for i in range(6, -1, -1):
        w.o("if")
        w.l("limit = { var:tl_v2_vb >= %d }" % (2 ** i))
        w.l("change_variable = { name = tl_v2_vb subtract = %d }" % (2 ** i))
        w.l(sv("tl_ae_v2_vl%d" % i, 1))
        w.c()
        w.o("else")
        w.l(sv("tl_ae_v2_vl%d" % i, 0))
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx20: sorted insert (key descending) ----
    w = Out()
    w.l("# tl_fx20: insert the card (key var:tl_v2_ik, id var:tl_v2_ii = 1 + 2 x good index + direction, cost var:tl_v2_ic, forecast pack tl_v2_ip = good index (0..53) + 100 x target level + 1000 x verdict + 1e6 x week,")
    w.l("# yc / Tc / Imm / Dn of the shown option in tl_v2_iy / iT / iI / iD) into the list sorted by key, best first; the last one falls off. The forecast fields travel with the card (persistent entries).")
    w.o("tl_fx20")
    for i in range(1, KS + 1):
        w.o("if")
        w.o("limit")
        w.l("var:tl_v2_ii > 0")
        w.o("OR")
        w.l("var:tl_v2_i%d = 0" % i)
        w.l("var:tl_v2_ik > var:tl_v2_k%d" % i)
        w.c()
        w.c()
        for a, b in (("k", "ik"), ("i", "ii"), ("c", "ic"), ("f", "ip")) + ((("fy", "iy"), ("fT", "iT"), ("fI", "iI"), ("fD", "iD")) if not PROD else ()):
            w.l(sv("tl_v2_tmp", "var:tl_v2_%s%d" % (a, i)))
            w.l(sv("tl_v2_%s%d" % (a, i), "var:tl_v2_%s" % b))
            w.l(sv("tl_v2_%s" % b, "var:tl_v2_tmp"))
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx21: admission walk ----
    w = Out()
    w.l("# tl_fx21: after the scan: walk the sorted list best first. A good keeps only its better direction (reason 17 for the other). Experiments (rank 4) are admitted while")
    w.l("# 13 x their weekly downside fits 13 x the weekly budget (reason 15 otherwise). The admitted ones fill the (virtual) display places of their group (advice 1-4, strategic 5-6, traps 7-8);")
    w.l("# no place left = reason 16. Counts only: tl_v2_nA/nS/nT and the reason tallies rc15/16/17. The override reason x is added to the forecast pack (x 10000).")
    w.o("tl_fx21")
    for n in ("nA", "nS", "nT"):
        w.l(sv("tl_v2_" + n, 0))
    w.l(sv("tl_v2_run", 0))
    w.l(sv("tl_v2_bud", "var:tl_ar_budget"))
    w.l("change_variable = { name = tl_v2_bud multiply = 13 }")
    for i in range(1, KS + 1):
        w.o("if")
        w.l("limit = { var:tl_v2_i%d > 0 }" % i)
        w.l("set_variable = { name = tl_v2_vr value = { value = var:tl_v2_k%d divide = 1000000000 floor = yes } }" % i)
        w.l(sv("tl_v2_gd%d" % i, "var:tl_v2_i%d" % i))
        w.l("change_variable = { name = tl_v2_gd%d subtract = 1 }" % i)
        w.l("set_variable = { name = tl_v2_gd%d value = { value = var:tl_v2_gd%d divide = 2 floor = yes } }" % (i, i))
        w.l(sv("tl_v2_dup", 0))
        for j in range(1, i):
            w.o("if")
            w.l("limit = { var:tl_v2_i%d > 0 var:tl_v2_x%d = 0 var:tl_v2_gd%d = var:tl_v2_gd%d }" % (j, j, j, i))
            w.l(sv("tl_v2_dup", 1))
            w.c()
        w.o("if")
        w.l("limit = { var:tl_v2_dup = 1 }")
        w.l(sv("tl_v2_x%d" % i, 17))
        if not PROD:
            w.l(cv("tl_v2_rc17", 1))
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { var:tl_v2_vr = 4 }")
        w.l(sv("tl_v2_cost13", "var:tl_v2_c%d" % i))
        w.l("change_variable = { name = tl_v2_cost13 multiply = 13 }")
        w.l(sv("tl_v2_tmp", "var:tl_v2_run"))
        w.l("change_variable = { name = tl_v2_tmp add = var:tl_v2_cost13 }")
        w.o("if")
        w.l("limit = { var:tl_v2_tmp <= var:tl_v2_bud }")
        w.l(sv("tl_v2_run", "var:tl_v2_tmp"))
        w.c()
        w.o("else")
        w.l(sv("tl_v2_x%d" % i, 15))
        if not PROD:
            w.l(cv("tl_v2_rc15", 1))
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { var:tl_v2_x%d = 0 }" % i)
        for grp, (lo, hi), cond, cnt in (("A", SLOT_GROUPS["A"], "OR = { var:tl_v2_vr = 5 var:tl_v2_vr = 4 }", "tl_v2_nA"),
                                         ("S", SLOT_GROUPS["S"], "var:tl_v2_vr = 3", "tl_v2_nS"),
                                         ("T", SLOT_GROUPS["T"], "var:tl_v2_vr = 2", "tl_v2_nT")):
            w.o("if")
            w.l("limit = { %s }" % cond)
            w.o("if")
            w.l("limit = { var:%s < %d }" % (cnt, hi - lo + 1))
            w.l(cv(cnt, 1))
            w.c()
            w.o("else")
            w.l(sv("tl_v2_x%d" % i, 16))
            if not PROD:
                w.l(cv("tl_v2_rc16", 1))
            w.c()
            w.c()
        w.c()
        w.c()
        w.l("change_variable = { name = tl_v2_f%d add = { value = var:tl_v2_x%d multiply = 10000 } }" % (i, i))
        w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx22 / tl_fx23: pass-through ring (4 samples, packed) ----
    w = Out()
    w.l("# tl_fx22: push one pass-through sample into the packed ring. in var:tl_pmv (n x 1e8 + s4 x 1e6 + s3 x 1e4 + s2 x 100 + s1), var:tl_pms (sample 0..75 = (p - 0.25) x 100, or -1 = none). out tl_pmv")
    w.o("tl_fx22")
    w.o("if")
    w.l("limit = { var:tl_pms >= 0 }")
    w.l("set_variable = { name = tl_pn value = { value = var:tl_pmv divide = 100000000 floor = yes } }")
    w.l("set_variable = { name = tl_ps1 value = { value = var:tl_pmv modulo = 100 } }")
    w.l("set_variable = { name = tl_ps2 value = { value = var:tl_pmv divide = 100 floor = yes modulo = 100 } }")
    w.l("set_variable = { name = tl_ps3 value = { value = var:tl_pmv divide = 10000 floor = yes modulo = 100 } }")
    w.o("if")
    w.l("limit = { var:tl_pn < 4 }")
    w.l(cv("tl_pn", 1))
    w.c()
    w.l("set_variable = { name = tl_pmv value = { value = var:tl_pn multiply = 100000000 } }")
    w.l("change_variable = { name = tl_pmv add = { value = var:tl_ps3 multiply = 1000000 } }")
    w.l("change_variable = { name = tl_pmv add = { value = var:tl_ps2 multiply = 10000 } }")
    w.l("change_variable = { name = tl_pmv add = { value = var:tl_ps1 multiply = 100 } }")
    w.l("change_variable = { name = tl_pmv add = var:tl_pms }")
    w.c()
    w.c()
    out += w.text() + "\n"
    w = Out()
    w.l("# tl_fx23: in var:tl_pmv; out tl_ae_v2_pm = measured pass-through (mean of 4 samples spread <= 0.2) or -1 (assumed)")
    w.o("tl_fx23")
    w.l(sv("tl_ae_v2_pm", -1))
    w.l("set_variable = { name = tl_pn value = { value = var:tl_pmv divide = 100000000 floor = yes } }")
    w.o("if")
    w.l("limit = { var:tl_pn = 4 }")
    w.l("set_variable = { name = tl_ps1 value = { value = var:tl_pmv modulo = 100 } }")
    w.l("set_variable = { name = tl_ps2 value = { value = var:tl_pmv divide = 100 floor = yes modulo = 100 } }")
    w.l("set_variable = { name = tl_ps3 value = { value = var:tl_pmv divide = 10000 floor = yes modulo = 100 } }")
    w.l("set_variable = { name = tl_ps4 value = { value = var:tl_pmv divide = 1000000 floor = yes modulo = 100 } }")
    w.l(sv("tl_pmx", "var:tl_ps1"))
    w.l(sv("tl_pmn", "var:tl_ps1"))
    for k in (2, 3, 4):
        w.o("if")
        w.l("limit = { var:tl_ps%d > var:tl_pmx }" % k)
        w.l(sv("tl_pmx", "var:tl_ps%d" % k))
        w.c()
        w.o("if")
        w.l("limit = { var:tl_ps%d < var:tl_pmn }" % k)
        w.l(sv("tl_pmn", "var:tl_ps%d" % k))
        w.c()
    w.l("change_variable = { name = tl_pmx subtract = var:tl_pmn }")
    w.o("if")
    w.l("limit = { var:tl_pmx <= 20 }")
    w.l(sv("tl_ae_v2_pm", "var:tl_ps1"))
    for k in (2, 3, 4):
        w.l("change_variable = { name = tl_ae_v2_pm add = var:tl_ps%d }" % k)
    w.l("change_variable = { name = tl_ae_v2_pm divide = 400 }")
    w.l("change_variable = { name = tl_ae_v2_pm add = 0.25 }")
    w.c()
    w.c()
    w.c()
    out += w.text() + "\n"
    out += gen_v2_ui_effects()
    if PROD:
        return out   # fx27 (forecast lookup for the FCAST log) and fx28 (reason tally for the SUM log) are log-only: stubs in prod
    # ---- tl_fx27: forecast lookup at a level change (main build) ----
    w = Out()
    w.l("# tl_fx27: in var:tl_fc_id (1 + 2 x good index + direction; 0 = clean up). out tl_fc_hit (1 = this good x direction has an entry in the forecast table of the last scan),")
    w.l("# S3 3.12.0 (review C02): matched on the card id tl_v2_i<n> (persistent in the main build), the week is taken off the pack before any digit is read")
    w.l("# tl_fc_pl (target level) tl_fc_vr (verdict 2 trap, 3 strategic, 4 experiment, 5 saves) tl_fc_x (0 admitted, 15 over budget, 16 no place, 17 other direction better)")
    w.l("# tl_fc_age (weeks since that scan) tl_fc_yc tl_fc_Tc tl_fc_Imm tl_fc_Dn. The caller logs `tl FCAST` and calls again with tl_fc_id = 0 (removes the tl_fc_* scratch).")
    w.o("tl_fx27")
    w.o("if")
    w.l("limit = { var:tl_fc_id = 0 }")
    for n in ("tl_fc_hit", "tl_fc_pl", "tl_fc_vr", "tl_fc_x", "tl_fc_wk", "tl_fc_age", "tl_fc_yc", "tl_fc_Tc", "tl_fc_Imm", "tl_fc_Dn", "tl_fc_t", "tl_fc_id"):
        w.o("if")
        w.l("limit = { has_variable = %s }" % n)
        w.l("remove_variable = %s" % n)
        w.c()
    w.c()
    w.o("else")
    w.l(sv("tl_fc_hit", 0))
    for i in range(1, KS + 1):
        w.o("if")
        w.l("limit = { var:tl_fc_hit = 0 has_variable = tl_v2_f%d has_variable = tl_v2_i%d }" % (i, i))
        w.o("if")
        w.l("limit = { var:tl_v2_i%d = var:tl_fc_id }" % i)
        w.l(sv("tl_fc_hit", 1))
        w.l("set_variable = { name = tl_fc_wk value = { value = var:tl_v2_f%d divide = 1000000 floor = yes } }" % i)
        w.l("set_variable = { name = tl_fc_t value = { value = var:tl_v2_f%d subtract = { value = var:tl_fc_wk multiply = 1000000 } } }" % i)
        w.l("set_variable = { name = tl_fc_pl value = { value = var:tl_fc_t divide = 100 floor = yes modulo = 10 } }")
        w.l("set_variable = { name = tl_fc_vr value = { value = var:tl_fc_t divide = 1000 floor = yes modulo = 10 } }")
        w.l("set_variable = { name = tl_fc_x value = { value = var:tl_fc_t divide = 10000 floor = yes modulo = 100 } }")
        w.l(sv("tl_fc_age", "var:tl_wk"))
        w.l("change_variable = { name = tl_fc_age subtract = var:tl_fc_wk }")
        w.l(sv("tl_fc_yc", "var:tl_v2_fy%d" % i))
        w.l(sv("tl_fc_Tc", "var:tl_v2_fT%d" % i))
        w.l(sv("tl_fc_Imm", "var:tl_v2_fI%d" % i))
        w.l(sv("tl_fc_Dn", "var:tl_v2_fD%d" % i))
        w.c()
        w.c()
    w.c()
    w.c()
    out += w.text() + "\n"
    # ---- tl_fx28: tally of the reason codes (non-card results) ----
    w = Out()
    w.l("# tl_fx28: in tl_ae_v2_R: count it for the Why-not tally (card codes 51..54 are counted as cards; anything else = no reason: counted as bad)")
    w.o("tl_fx28")
    w.l(cv("tl_v2_nev", 1))
    w.o("if")
    w.l("limit = { var:tl_ae_v2_R >= 51 var:tl_ae_v2_R <= 55 }")   # S3 3.15.0: 55 trade-off card
    w.l(cv("tl_v2_ncard", 1))
    w.c()
    for c in RCODES:
        w.o("else_if")
        w.l("limit = { var:tl_ae_v2_R = %d }" % c)
        w.l(cv("tl_v2_rc%d" % c, 1))
        w.c()
    w.o("else")
    w.l(cv("tl_v2_nbad", 1))
    w.c()
    w.c()
    out += w.text() + "\n"
    return out


# ---------------- S3 3.4.0: v2 drives the import cards (both builds). Exports are paused (no advice shown). ----------------
# The UI is the S2 2.7 card set, unchanged in look; what changes is where its three per-good inputs come from:
#   tl_<g>_api  pack (layout of tl_adv_good, see "Packed result" above): rec / shown digits = the v2 target level, cm or cp = posture 20 Go / 30 Test / 40 trap
#               (so the tariff-bar gold mark and icon follow v2), digit 1e8 = display flag F (1 treasury-gains-but-country-loses trap, 2 strategic, 4 trade stops),
#               1e9 x cell code (2..23 card: target and Go/Test parity; 25 trap; 1 hold; 99 muted) + 1e11 stale.
#   tl_<g>_ani  treasury overall per week (v2 `Sett`: subsidy / tariff money plus what the government saves or pays more on its own purchases, central, settled); S3 3.4.1: traps too
#   tl_<g>_axi  card: bad case per week Dn; trap (S3 3.4.1): right-now gain Imm (hover)
# and four new per-good variables (only while the good has a card; removed otherwise): tl_<g>_vwi country line W, tl_<g>_vbi buyers,
# tl_<g>_vyi central volume change yc (line 2 of an experiment), tl_<g>_vti subsidy / tariff money (v2 `treasury`, the third part of W), tl_<g>_vpm measured pass-through (only when measured).
# Display rules on top of the engine verdict (they do NOT change tools/tl_v2.py; owner request 2026-12-04):
#   (a) "Saves money now" is shown only if W >= -materiality; otherwise it becomes a trap card ("Treasury gains for a while, but your industry loses more.").
#   (b) a pure tariff raise (target below the current level and below "no tariff") that saves money is hidden while "Suggest raising tariffs" is off (counted in tl_adv_hid).
#   (c) experiments (verdict 4) are shown only when the v2 admission walk (tl_fx21) admits them (budget); tl_fx24 promotes them after the walk.
#   (e) S3 3.6.1: no recommendation of any kind (Go, experiment, strategic) is shown when its Net W is below 0; (a) and (d) used minus materiality before.
#       A hidden experiment still used its place in the admission budget (the walk is engine logic shared with tools/tl_v2.py and is not changed).
V2_HOLD = 1000999977          # rec 7, shown 7, cm 99, cp 99, code 1 (hold / fine)
V2_MUTED = 99000999977        # same, code 99
V2_STALE = 101000999977       # hold + stale digit (changed this week, v2 reason 38)
V2_BLOCK = 101077             # cm 10, cp 10 (posture 1 = blocked: not the market owner), code 0
V2_PAUSE_E = 999977           # exports: rec 7, shown 7, cm 99, cp 99, code 0 (no advice)
V2_KEEP = ("tl_v2_ny", "tl_v2_nx", "tl_v2_on", "tl_v2_flr")   # persistent: tab counts and the "v2 packs written" marker; S3 3.16.1 the floor (the tracker rows' verdict and the post-mortem read it between scans)
V2_UI_FIELDS = ("l", "row", "Imm", "Tc", "Dn", "Sett", "treasury", "W", "buyers", "yc", "repl", "Wlo", "dps")   # S3 3.16.0 dps   # S3 3.14.2: repl, Wlo (display line under the Net row)
V2_CLAMP = 2000000
TOF_VARS = ("vta", "vTa", "vWa", "vla", "vsa")   # S3 3.15.0 trade-off option A (only while the card is a trade-off); vsa S3 3.16.0
# S3 3.16.0 situation type of a change (tracker I 0.11.0 track record): action x hub. Actions 1 subsidy up, 2 subsidy cut, 3 tariff up, 4 tariff cut,
# 5 start trade (toward more trade while the traded volume is below one lot); type = 2 x (action - 1) + 1 + hub full (1 room, 2 full) -> 1..10.
# Same rule in tools/tli_gen.py (sy_code); keep them equal.
SY_NAMES = {1: "subsidy up", 3: "subsidy cut", 5: "tariff up", 7: "tariff cut", 9: "start trade"}
def _sy_code_check():
    import tli_gen as _T
    a, b = Out(), _T.Out()
    sy_code(a, "o", "n", "l", "v", "q", "f")
    _T.sy_code(b, "o", "n", "l", "v", "q", "f")
    assert a.s == b.s, "sy_code differs between generate.py and tli_gen.py"
def sy_code(w, out, new, old, vol, tq, full):
    """write var:out = situation type 1..10 from levels new / old (0 max tariff .. 6 max subsidy), traded volume, lot size and hub-full flag (0 / 1); all var names"""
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



def _v2_clamp(w, n):
    w.o("if")
    w.l("limit = { var:%s > %d }" % (n, V2_CLAMP))
    w.l(sv(n, V2_CLAMP))
    w.c()
    w.o("else_if")
    w.l("limit = { var:%s < -%d }" % (n, V2_CLAMP))
    w.l(sv(n, -V2_CLAMP))
    w.c()


def gen_v2_ui_effects():
    out = ""
    w = Out()
    w.l("# tl_fx29 (S3 3.4.0): build an import card pack. in tl_v2_wl (target level), tl_v2_wL (current level), tl_v2_wk (1 Go card, 2 Test card, 3 trap), tl_v2_wF (flag digit). out tl_v2_wpk")
    w.o("tl_fx29")
    w.o("if")
    w.l("limit = { var:tl_v2_wk = 3 }")
    w.l(sv("tl_v2_wc", 25))
    w.l(sv("tl_v2_wpk", 7))
    w.l(sv("tl_v2_wP", 40))
    w.c()
    w.o("else")
    w.l(sv("tl_v2_wt", "var:tl_v2_wk"))
    w.l("change_variable = { name = tl_v2_wt subtract = 1 }")
    w.l(sv("tl_v2_wpk", "var:tl_v2_wl"))
    w.l(sv("tl_v2_wP", 20))
    w.o("if")
    w.l("limit = { var:tl_v2_wk = 2 }")
    w.l(sv("tl_v2_wP", 30))
    w.c()
    w.l(sv("tl_v2_wc", "var:tl_v2_wl"))
    w.l("change_variable = { name = tl_v2_wc multiply = 2 }")
    w.l("change_variable = { name = tl_v2_wc add = var:tl_v2_wt }")
    w.o("if")
    w.l("limit = { var:tl_v2_wl < 3 }")
    w.l("change_variable = { name = tl_v2_wc add = 2 }")
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_v2_wl = 3 }")
    w.l("change_variable = { name = tl_v2_wc add = 6 }")
    w.c()
    w.o("else")
    w.l("change_variable = { name = tl_v2_wc add = 10 }")
    w.c()
    w.c()
    w.l("change_variable = { name = tl_v2_wpk add = { value = var:tl_v2_wl multiply = 10 } }")
    w.o("if")
    w.l("limit = { var:tl_v2_wl < var:tl_v2_wL }")
    w.l("change_variable = { name = tl_v2_wpk add = { value = var:tl_v2_wP multiply = 100 } }")
    w.l("change_variable = { name = tl_v2_wpk add = 990000 }")
    w.c()
    w.o("else")
    w.l("change_variable = { name = tl_v2_wpk add = 9900 }")
    w.l("change_variable = { name = tl_v2_wpk add = { value = var:tl_v2_wP multiply = 10000 } }")
    w.c()
    w.l("change_variable = { name = tl_v2_wpk add = { value = var:tl_v2_wF multiply = 100000000 } }")
    w.l("change_variable = { name = tl_v2_wpk add = { value = var:tl_v2_wc multiply = 1000000000 } }")
    w.c()
    out += w.text() + "\n"
    w = Out()
    w.l("# tl_fx24 (S3 3.4.0): promote an admitted experiment card (import) after the admission walk. in tl_v2_wid (1 + 2 x good index), tl_v2_wl (target level).")
    w.l("# S3 3.6.1 rule (e) (owner Dec 5 2026: \"fix the recommended giving net negative\"): an experiment whose Net (tl_<g>_vwi, v2 W) is below 0 is not shown (tl_v2_hid).")
    w.o("tl_fx24")
    w.l(sv("tl_v2_wL", -1))
    w.l(sv("tl_v2_wt", -1))
    for gi, g in enumerate(ALL):
        w.o("if" if gi == 0 else "else_if")
        w.l("limit = { var:tl_v2_wid = %d has_variable = tl_%s_il }" % (1 + 2 * gi, g))
        w.l(sv("tl_v2_wL", "var:tl_%s_il" % g))
        w.o("if")
        w.l("limit = { has_variable = tl_%s_vwi }" % g)
        w.l(sv("tl_v2_wt", "var:tl_%s_vwi" % g))
        w.c()
        w.c()
    w.o("if")
    w.l("limit = { var:tl_v2_wL >= 0 var:tl_v2_wt < 0 }")
    w.l(cv("tl_v2_hid", 1))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_v2_wL >= 0 }")
    w.l(sv("tl_v2_wk", 2))
    w.l(sv("tl_v2_wF", 0))
    w.l("tl_fx29 = yes")
    for gi, g in enumerate(ALL):
        w.o("if" if gi == 0 else "else_if")
        w.l("limit = { var:tl_v2_wid = %d }" % (1 + 2 * gi))
        w.l(sv("tl_%s_api" % g, "var:tl_v2_wpk"))
        w.c()
    w.l(cv("tl_v2_ny", 1))
    w.c()
    w.c()
    out += w.text() + "\n"
    return out


_sy_code_check()

def v2_ui_import(w, g, P):
    """S3 3.4.0 (both builds, pass 2, after the v2 driver of the import direction): write the import pack and the card numbers from the v2 result.
    S3 3.15.0: the shown option is always the record b (best for the country, near ties to the treasury; on a trade-off card R 55 it is option B and
    the record a is option A, the best for the treasury). Two labels per option: tl_<g>_vlb = 100 x rev (target below the current level) + 10 x country
    label (1 Good, 2 Probably good, 3 About even, 4 Bad) + treasury label (1 Saves money, 2 About even, 3 Costs money). Go code = country label Good or
    About even, Test code ("~") = Probably good or a shortage card. Trade-off: tl_<g>_vta (A level), vTa (A treasury), vWa (A Net), vla (A labels)."""
    w.l("# ---- S3 3.15.0: import card of %s from the v2 result (shown = record b; a trade-off card also carries record a as option A)" % g)
    for f in V2_UI_FIELDS:
        w.l(sv("tl_v2_s" + f, 0))
    w.o("if")
    w.l("limit = { var:tl_ae_v2_R >= 51 }")
    for f in V2_UI_FIELDS:
        w.l(sv("tl_v2_s" + f, "var:tl_ae_v2_b_%s" % f))
    w.c()
    w.l(sv("tl_v2_wl", "var:tl_v2_sl"))
    w.l(sv("tl_v2_wL", "var:%sil" % P))
    w.l(sv("tl_v2_wF", 0))
    w.o("if")
    w.l("limit = { var:tl_v2_srow = 4 }")
    w.l(sv("tl_v2_wF", 4))
    w.c()
    w.o("else_if")   # row 7 (trade shrinks) whose central volume reaches zero: also "imports will likely stop"
    w.l("limit = { var:tl_v2_srow = 7 }")
    w.l(sv("tl_v2_wt", "var:tl_ae_V0"))
    w.l("change_variable = { name = tl_v2_wt add = var:tl_v2_syc }")
    w.o("if")
    w.l("limit = { var:tl_v2_wt < var:tl_ae_v2_tqh }")
    w.l(sv("tl_v2_wF", 4))
    w.c()
    w.c()
    w.l(sv("tl_v2_wpk", V2_HOLD))
    w.l(sv("tl_v2_kv", 0))   # numbers written: 0 none, 1 card
    w.o("if")
    w.l("limit = { var:tl_ae_owner = 0 }")
    w.l(sv("tl_v2_wpk", V2_BLOCK))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ae_v2_R = 36 }")
    w.l(sv("tl_v2_wpk", V2_MUTED))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ae_v2_R = 38 }")
    w.l(sv("tl_v2_wpk", V2_STALE))
    w.c()
    w.o("else_if")
    w.l("limit = { OR = { var:tl_ae_v2_R = 51 var:tl_ae_v2_R = 55 } }")
    w.o("if")
    w.l("limit = { var:tl_v2_sl < 3 var:tl_v2_sl < var:tl_v2_wL var:tl_ae_raise_on = 0 }")   # rule (b): a tariff raise while "Suggest raising tariffs" is off
    w.l(cv("tl_v2_hid", 1))
    w.c()
    w.o("else")
    w.l(sv("tl_v2_wk", 2))
    w.o("if")
    w.l("limit = { OR = { var:tl_ae_v2_blc = 1 var:tl_ae_v2_blc = 3 } }")
    w.l(sv("tl_v2_wk", 1))
    w.c()
    w.l("tl_fx29 = yes")
    w.l(sv("tl_v2_kv", 1))
    w.l(cv("tl_v2_ny", 1))
    w.c()
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_ae_v2_R = 53 var:tl_ae_v2_bsh = 1 }")   # S3 3.12.0 shortage hint: always shown with its honest Net, flag 3 (FOR A SHORTAGE; auto skips it)
    w.l(sv("tl_v2_wk", 2))
    w.l("change_variable = { name = tl_v2_wF add = 3 }")
    w.l("tl_fx29 = yes")
    w.l(sv("tl_v2_kv", 1))
    w.l(cv("tl_v2_ny", 1))
    w.c()
    w.l(sv("%sapi" % P, "var:tl_v2_wpk"))
    w.o("if")
    w.l("limit = { var:tl_v2_kv = 1 }")
    w.l(sv("%sani" % P, "var:tl_v2_sSett"))
    w.l(sv("%saxi" % P, "var:tl_v2_sDn"))
    w.l(sv("%svyi" % P, "var:tl_v2_syc"))   # S3 3.4.1: every card (hold / shrink phrase)
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_v2_kv = 2 }")
    w.l(sv("%sani" % P, "var:tl_v2_sSett"))   # S3 3.4.1: traps show the same Treasury number as cards (Sett); the right-now gain Imm goes to axi (hover)
    w.l(sv("%saxi" % P, "var:tl_v2_sImm"))
    w.l(sv("%svyi" % P, "var:tl_v2_syc"))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_v2_kv > 0 }")
    w.l(sv("%svwi" % P, "var:tl_v2_sW"))
    w.l(sv("%svbi" % P, "var:tl_v2_sbuyers"))
    w.l(sv("%svti" % P, "var:tl_v2_streasury"))
    for n in ("ani", "axi", "vyi", "vwi", "vbi", "vti"):
        _v2_clamp(w, P + n)
    # S3 3.16.0 (tracker I 0.11.0): the card's steady home price change (v2 dps, kept x DPK in the IR) and its situation type (track record line, tracker)
    w.l("set_variable = { name = %svdp value = { value = var:tl_v2_sdps divide = %d } }" % (P, V2I.DPK))
    _v2_clamp(w, P + "vdp")
    w.l(sv("tl_v2_sfu", 0))
    w.o("if")
    w.l("limit = { var:tl_ae_h1fu = 1 }")
    w.l(sv("tl_v2_sfu", 1))
    w.c()
    sy_code(w, P + "vsy", "tl_v2_sl", "tl_v2_wL", "tl_ae_V0", "tl_ae_v2_tq", "tl_v2_sfu")
    # S3 3.14.2: Net at the low end (replacement rule fired on a row 6 card); display only. Set only while that holds, removed otherwise (like vpm / vsr)
    w.o("if")
    w.l("limit = { var:tl_v2_srow = 6 var:tl_v2_srepl = 1 }")
    w.l(sv("%svwl" % P, "var:tl_v2_sWlo"))
    _v2_clamp(w, P + "vwl")
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = %svwl }" % P)
    w.l("remove_variable = %svwl" % P)
    w.c()
    # S3 3.15.0 labels of the shown option (+ 100 when the target is below the current level: toward tariffs / less subsidy)
    w.l(sv("%svlb" % P, "var:tl_ae_v2_blt"))
    w.l("change_variable = { name = %svlb add = { value = var:tl_ae_v2_blc multiply = 10 } }" % P)
    w.o("if")
    w.l("limit = { var:tl_v2_sl < var:tl_v2_wL }")
    w.l("change_variable = { name = %svlb add = 100 }" % P)
    w.c()
    # S3 3.15.0 trade-off: option A (best for the treasury) next to the shown option B
    w.o("if")
    w.l("limit = { var:tl_ae_v2_R = 55 var:tl_ae_v2_tof = 1 }")
    w.l(sv("%svta" % P, "var:tl_ae_v2_a_l"))
    w.l(sv("%svTa" % P, "var:tl_ae_v2_a_Sett"))
    w.l(sv("%svWa" % P, "var:tl_ae_v2_a_W"))
    w.l(sv("%svla" % P, "var:tl_ae_v2_alt"))
    w.l("change_variable = { name = %svla add = { value = var:tl_ae_v2_alc multiply = 10 } }" % P)
    _v2_clamp(w, P + "vTa")
    _v2_clamp(w, P + "vWa")
    sy_code(w, P + "vsa", "tl_ae_v2_a_l", "tl_v2_wL", "tl_ae_V0", "tl_ae_v2_tq", "tl_v2_sfu")   # S3 3.16.0
    w.c()
    w.o("else")
    for n in TOF_VARS:
        w.o("if")
        w.l("limit = { has_variable = %s%s }" % (P, n))
        w.l("remove_variable = %s%s" % (P, n))
        w.c()
    w.c()
    w.c()
    w.o("else")
    w.l(sv("%sani" % P, 0))
    w.l(sv("%saxi" % P, 0))
    for n in ("vyi", "vwi", "vbi", "vti", "vwl", "vlb", "vdp", "vsy") + TOF_VARS:
        w.o("if")
        w.l("limit = { has_variable = %s%s }" % (P, n))
        w.l("remove_variable = %s%s" % (P, n))
        w.c()
    w.c()
    w.o("if")
    w.l("limit = { var:tl_ae_v2_pm >= 0 }")
    w.l(sv("%svpm" % P, "var:tl_ae_v2_pm"))
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = %svpm }" % P)
    w.l("remove_variable = %svpm" % P)
    w.c()
    # S3 3.12.0 shortage hint: why a good in shortage has no card (1 traders lose money, 2 no free capacity, 3 no hub, 4 law)
    w.o("if")
    w.l("limit = { var:tl_ae_owner = 1 var:tl_ae_v2_snone > 0 }")
    w.l(sv("%svsr" % P, "var:tl_ae_v2_snone"))
    w.c()
    w.o("else_if")
    w.l("limit = { has_variable = %svsr }" % P)
    w.l("remove_variable = %svsr" % P)
    w.c()


def v2_glue(w, g, d, P, il, vol, rt, bpv, bxv, myid):
    """inputs of the v2 evaluation for one good x direction (runs inside tl_fx04 pass 2 after the common and direction inputs are set; reads only)"""
    tq = TQ[g] if float(TQ[g]) > 0 else "1"
    w.l(sv("tl_ae_v2_tq", tq))
    # S3 3.5.0 forecast v3 inputs: world imports / exports, hub import price (best hub, as e0), hub capacity (tl_fx05 of this direction), hub index and own id
    for n, src in (("I", "wim"), ("E", "wex")):
        w.l(sv("tl_ae_v2_" + n, 0))
        w.o("if")
        w.l("limit = { has_variable = %s%s }" % (P, src))
        w.l(sv("tl_ae_v2_" + n, "var:%s%s" % (P, src)))
        w.c()
    w.l(sv("tl_ae_v2_pin", 0))
    w.l(sv("tl_ae_v2_hx", 0))
    w.o("if")
    w.l("limit = { has_variable = %s%s has_variable = %s%s }" % (P, bpv, P, bxv))
    w.l(sv("tl_ae_v2_pin", "var:tl_ae_h1px"))
    w.l(sv("tl_ae_v2_hx", "var:%s%s" % (P, bxv)))
    w.c()
    w.l(sv("tl_ae_v2_hok", "var:tl_ar_hok"))
    w.l(sv("tl_ae_v2_cap", "var:tl_ar_hcap"))
    w.l(sv("tl_ae_v2_capu", "var:tl_ar_hcapu"))
    w.l(sv("tl_ae_v2_myid", myid))
    w.l(sv("tl_ae_v2_muted", "var:tl_ae_muted"))
    w.l(sv("tl_ae_v2_xoff", "var:tl_ar_xoff"))
    w.l(sv("tl_ae_v2_osh", "var:tl_ae_share"))   # S3 3.13.1 E3: the market's share of opposite-direction world trade (set above for this direction)
    w.l(sv("tl_ae_v2_nohub", 0))   # S3 3.12.2 (Japan bug B3): the hub table of the last scan is complete and empty
    w.o("if")
    w.l("limit = { has_variable = tl_scan_hubs has_variable = tl_hub_nh var:tl_hub_nh = 0 }")
    w.l(sv("tl_ae_v2_nohub", 1))
    w.c()
    w.l(sv("tl_ae_v2_L", "var:tl_ar_L"))
    w.l(sv("tl_ae_v2_mat", "var:tl_v2_mat"))
    w.l(sv("tl_ae_v2_flr", "var:tl_v2_flr"))   # S3 3.15.0 floor
    w.l(sv("tl_ae_v2_budok", 1))                       # S3 3.12.0 (review C01): an experiment's weekly cost must fit the budget before it is ranked
    w.l(sv("tl_ae_v2_bud", "var:tl_ar_budget"))
    w.l(sv("tl_ae_v2_chg", 0))
    w.o("if")
    w.l("limit = { has_variable = %s%s_chg }" % (P, d))
    w.o("if")
    w.l("limit = { var:%s%s_chg = var:tl_wk }" % (P, d))
    w.l(sv("tl_ae_v2_chg", 1))
    w.c()
    w.c()
    # trader earnings now at the best hub (log field `rev` of tl DES)
    w.l(sv("tl_ae_v2_e0ok", 0))
    w.l(sv("tl_ae_v2_e0", 0))
    w.o("if")
    w.l("limit = { has_variable = %s%s has_variable = %s%s var:tl_ae_rates_known = 1 }" % (P, bpv, P, bxv))
    w.l(sv("tl_ae_v2_e0ok", 1))
    if d == "i":
        w.l(sv("tl_ae_v2_e0", "var:tl_ae_P"))
        w.l("change_variable = { name = tl_ae_v2_e0 subtract = var:tl_ae_h1px }")
    else:
        w.l(sv("tl_ae_v2_e0", "var:tl_ae_h1px"))
        w.l("change_variable = { name = tl_ae_v2_e0 subtract = var:tl_ae_P }")
    w.l("change_variable = { name = tl_ae_v2_e0 subtract = { value = var:tl_ae_r0 multiply = var:tl_ae_P0 } }")
    w.c()
    # volume trend of the last 4 weeks (imports only: the export ring was dropped)
    w.l(sv("tl_ae_v2_tr", 0))
    if d == "i":
        w.o("if")
        w.l("limit = { has_variable = %srn has_variable = %simp_r0 has_variable = %simp_r1 has_variable = %simp_r2 has_variable = %simp_r3 }" % ((P,) * 5))
        w.l(sv("tl_ae_v2_rn", "var:%srn" % P))
        for k in range(4):
            w.l(sv("tl_ae_v2_ra%d" % k, "var:%simp_r%d" % (P, k)))
        w.l("tl_fx26 = yes")
        w.c()
    w.l("tl_fx19 = yes")
    if d == "i":
        # S3 3.5.1 (tl_v2.import_valid_mask): with "Suggest raising tariffs" off, tariff levels 0..2 below the current level are not candidates,
        # so the best import card is picked among the levels the player wants to see (display rule (b) in v2_ui_import stays as a safety net)
        w.o("if")
        w.l("limit = { var:tl_ae_raise_on = 0 }")
        for l in range(3):
            w.o("if")
            w.l("limit = { var:tl_ae_v2_L > %d }" % l)
            w.l(sv("tl_ae_v2_vl%d" % l, 0))
            w.c()
        w.c()
    w.l("tl_fx13 = yes")


def v2_pm_read(w, P):
    """S3 3.12.0 (review C05): pass-through is always the assumed range (tl_ae_v2_pm = -1). The old "measured" value was a ratio of price
    levels, not of changes; its ring tl_<g>_pmr is removed (here and in _pm_update) and the "measured" label goes with tl_<g>_vpm."""
    w.l(sv("tl_ae_v2_pm", -1))
    w.o("if")
    w.l("limit = { has_variable = %spmr }" % P)
    w.l("remove_variable = %spmr" % P)
    w.c()


def v2_dir(w, g, d, P, il, vol, rt, bpv, bxv, gi):
    """everything v2 does for one good x direction inside tl_fx04 pass 2: evaluate, log, insert the card into the sorted list (with its forecast fields)"""
    dE = 0 if d == "i" else 1
    myid = 1 + 2 * gi + dE
    w.l("# ---- v2 %s %s (main build only; writes tl_ae_v2_*, tl_v2_*, tl_pmv/tl_pn/tl_ps*/tl_pm*, tl_cur_lvl/tl_cur_rate/tl_rate scratch of tl_fx19)" % (g, "imports" if d == "i" else "exports"))
    w.o("if")
    w.l("limit = { var:tl_ar_pass = 2 }")
    v2_pm_read(w, P)
    v2_glue(w, g, d, P, il, vol, rt, bpv, bxv, myid)
    if not PROD:
        w.l("tl_fx28 = yes")
        w.o("if")
        w.l("limit = { var:tl_ae_v2_R = 0 }")
        w.l('debug_log = "tl SELFCHK %s BAD %s %s R=0"' % (D, g, d))
        w.c()
        _v2_logs(w, g, d)
    if d == "i":   # S3 3.4.0: exports are paused; only import cards enter the sorted list (admission walk)
        _v2_insert(w, myid, gi)
        v2_ui_import(w, g, P)
    w.c()


def _v2_insert(w, myid, gi):
    w.o("if")
    w.l("limit = { var:tl_ae_v2_R >= 51 }")
    w.l(sv("tl_v2_ii", myid))
    w.l(sv("tl_v2_ik", "var:tl_ae_v2_skey"))
    w.l(sv("tl_v2_ic", "var:tl_ae_v2_acost"))
    # forecast fields of the shown option (S3 3.15.0: always the record b)
    for src, cond in (("b", "always = yes"),):
        w.o("if")
        w.l("limit = { %s }" % cond)
        if not PROD:
            w.l(sv("tl_v2_iy", "var:tl_ae_v2_%s_yc" % src))
            w.l(sv("tl_v2_iT", "var:tl_ae_v2_%s_Tc" % src))
            w.l(sv("tl_v2_iI", "var:tl_ae_v2_%s_Imm" % src))
            w.l(sv("tl_v2_iD", "var:tl_ae_v2_%s_Dn" % src))
        w.l(sv("tl_v2_ip", gi))   # S3 3.12.0 (review C02): good index 0..53 (the id 1 + 2 x index + direction reached 107 and spilled into the level digit)
        w.l("change_variable = { name = tl_v2_ip add = { value = var:tl_ae_v2_%s_l multiply = 100 } }" % src)
        w.c()
    w.l("change_variable = { name = tl_v2_ip add = { value = var:tl_ae_v2_bvr multiply = 1000 } }")
    w.l("change_variable = { name = tl_v2_ip add = { value = var:tl_wk multiply = 1000000 } }")
    w.l("tl_fx20 = yes")
    w.c()


def _v2_logs(w, g, d):
    """main build: tl WHY (human line) and tl SELFCHK (everything tools/tl_v2_check.py needs to recompute the result)"""
    f = lambda n, k: V(n, "|%d" % k)
    # S3 3.14.2: Wlo of the best card (present only on a row 6 card with the replacement rule); lgw = value or -999, lgk = 1 when present (display / log only)
    w.l(sv("tl_ae_v2_lgw", -999))
    w.l(sv("tl_ae_v2_lgk", 0))
    w.o("if")
    w.l("limit = { var:tl_ae_v2_R >= 51 var:tl_ae_v2_b_repl = 1 var:tl_ae_v2_b_row = 6 }")
    w.l(sv("tl_ae_v2_lgw", "var:tl_ae_v2_b_Wlo"))
    w.l(sv("tl_ae_v2_lgk", 1))
    w.c()
    for _have in (1, 0):
        w.o("if" if _have else "else")
        if _have:
            w.l("limit = { var:tl_ae_v2_lgk = 1 }")
        w.l('debug_log = "tl WHY %s %s %s R=%s row=%s vr=%s l=%s tof=%s lab=%s%s al=%s alab=%s%s asett=%s aw=%s flr=%s imm=%s tc=%s tmin=%s dn=%s sett=%s w=%s wl=%s e0=%s p=%s reason_up=%s reason_dn=%s wlo=%s"' % (
            D, g, d, f("tl_ae_v2_R", 0), f("tl_ae_v2_b_row", 0), f("tl_ae_v2_bvr", 0), f("tl_ae_v2_b_l", 0), f("tl_ae_v2_tof", 0), f("tl_ae_v2_blc", 0), f("tl_ae_v2_blt", 0),
            f("tl_ae_v2_a_l", 0), f("tl_ae_v2_alc", 0), f("tl_ae_v2_alt", 0), f("tl_ae_v2_a_Sett", 0), f("tl_ae_v2_a_W", 0), f("tl_ae_v2_flr", 0),
            f("tl_ae_v2_b_Imm", 0), f("tl_ae_v2_b_Tc", 0), f("tl_ae_v2_b_Tmin", 0), f("tl_ae_v2_b_Dn", 0), f("tl_ae_v2_b_Sett", 0), f("tl_ae_v2_b_W", 0), f("tl_ae_v2_b_Wl", 0),
            f("tl_ae_v2_e0", 3), f("tl_ae_v2_pm", 3), f("tl_ae_v2_rzr", 0), f("tl_ae_v2_rzd", 0), f("tl_ae_v2_lgw", 0) if _have else "na"))
        w.c()
    rts = " ".join("rt%d=%s" % (l, f("tl_ae_v2_rt%d" % l, 5)) for l in range(7))
    vls = "".join(f("tl_ae_v2_vl%d" % l, 0) for l in range(7))
    ins = ("L=%s P0=%s mp=%s B=%s S=%s V0=%s tq=%s e0ok=%s e0=%s sh=%s G=%s Gc=%s Q=%s k=%s pm=%s tr=%s mat=%s xoff=%s muted=%s chg=%s vl=%s %s" % (
        f("tl_ae_v2_L", 0), f("tl_ae_P0", 5), f("tl_ae_P", 5), f("tl_ae_B", 5), f("tl_ae_Sl", 5), f("tl_ae_V0", 5), f("tl_ae_v2_tq", 5), f("tl_ae_v2_e0ok", 0),
        f("tl_ae_v2_e0", 5), f("tl_ae_shortage", 5), f("tl_ae_G", 5), f("tl_ae_Gc", 5), f("tl_ae_prod", 5), f("tl_ae_k", 5), f("tl_ae_v2_pm", 5), f("tl_ae_v2_tr", 5),
        f("tl_ae_v2_mat", 5), f("tl_ae_v2_xoff", 0), f("tl_ae_v2_muted", 0), f("tl_ae_v2_chg", 0), vls, rts))
    ins += " bud=%s" % f("tl_ae_v2_bud", 5)   # S3 3.12.0 (C01 gate)
    ins += " flr=%s" % f("tl_ae_v2_flr", 5)   # S3 3.15.0 floor
    ins += " nohub=%s" % f("tl_ae_v2_nohub", 0)   # S3 3.12.2 (B3)
    ins += " fosh=%s" % f("tl_ae_v2_osh", 5)   # S3 3.13.1 (E3)
    # S3 3.5.0 forecast v3 inputs (tl_v2_check.py rebuilds the oracle's fc from them; wok/wk = weakest other trade at the hub from tl_fx31)
    ins += " fI=%s fE=%s fpin=%s fhok=%s fcap=%s fcapu=%s fwok=%s fwk=%s" % (f("tl_ae_v2_I", 2), f("tl_ae_v2_E", 2), f("tl_ae_v2_pin", 5), f("tl_ae_v2_hok", 0),
        f("tl_ae_v2_cap", 2), f("tl_ae_v2_capu", 2), f("tl_ae_v2_wok", 0), f("tl_ae_v2_wk", 4))
    # S3 3.14.1 replacement risk: the strongest OTHER watched trade at the candidate's hub (fsok 1 = exists; tl_v2_check reads it as fc['strong'], lines without it = rule off)
    ins += " fsok=%s fstr=%s" % (f("tl_ae_v2_sok", 0), f("tl_ae_v2_sk", 4))
    res = ("R=%s tof=%s bl=%s brow=%s bvr=%s bImm=%s bTc=%s bTmin=%s bDn=%s bSett=%s bW=%s bbuy=%s bprod=%s btre=%s byc=%s al=%s ol=%s skey=%s" % (
        f("tl_ae_v2_R", 0), f("tl_ae_v2_tof", 0), f("tl_ae_v2_b_l", 0), f("tl_ae_v2_b_row", 0), f("tl_ae_v2_bvr", 0),
        f("tl_ae_v2_b_Imm", 3), f("tl_ae_v2_b_Tc", 3), f("tl_ae_v2_b_Tmin", 3), f("tl_ae_v2_b_Dn", 3), f("tl_ae_v2_b_Sett", 3), f("tl_ae_v2_b_W", 3),
        f("tl_ae_v2_b_buyers", 3), f("tl_ae_v2_b_producers", 3), f("tl_ae_v2_b_treasury", 3), f("tl_ae_v2_b_yc", 3), f("tl_ae_v2_a_l", 0), f("tl_ae_v2_o_l", 0),
        f("tl_ae_v2_skey", 0)))
    res += " bsh=%s sun=%s snone=%s" % (f("tl_ae_v2_bsh", 0), f("tl_ae_v2_b_sun", 0), f("tl_ae_v2_snone", 0))   # S3 3.12.0 shortage hint
    res += " brepl=%s" % f("tl_ae_v2_b_repl", 0)   # S3 3.14.1: the shown card's low end was lowered by the replacement risk (full hub, strong rival)
    res += " bWl=%s blt=%s blc=%s aSett=%s aW=%s alt=%s alc=%s" % (f("tl_ae_v2_b_Wl", 3), f("tl_ae_v2_blt", 0), f("tl_ae_v2_blc", 0), f("tl_ae_v2_a_Sett", 3),
                                                                 f("tl_ae_v2_a_W", 3), f("tl_ae_v2_alt", 0), f("tl_ae_v2_alc", 0))   # S3 3.15.0 labels and option A
    res += " bwlo=%s" % f("tl_ae_v2_lgw", 3)   # S3 3.14.2: Net at the low end of the best card (row 6 with the replacement rule), -999 = absent
    w.l('debug_log = "tl SELFCHK %s %s %s %s | %s"' % (D, g, d, ins, res))


def gen_adv_all():
    """tl_fx04: one pass over the watched goods of batch tl_ab (tl_ar_pass 1 = collect costs, 2 = decide / persist / log)."""
    w = Out()
    w.l("# tl_fx04: one pass over every watched good x direction (var:tl_ar_pass 1 = collect costs for the total cap, 2 = decide, persist, log).")
    w.l("# Pass 2 persists tl_<g>_ap<i|e> (packed result, see generate.py), tl_<g>_an<i|e> (n0 of the shown candidate), tl_<g>_ax<i|e> (pessimistic x, -1 = none).")
    w.o("tl_fx04")
    for g in ALL:
        P = "tl_%s_" % g
        a_val = fnum(round(DESIRE_K / (0.25 * float(PRICE[g])), 5))
        w.o("if")   # S3 3.14.15: only the goods of this step's batch (all three branches below)
        w.l("limit = { var:tl_ab = %d }" % (ALL.index(g) // ADV_B))
        w.o("if")
        w.o("limit")
        w.l("is_target_in_variable_list = { name = tl_watch_p target = g:%s }" % g)   # S3 3.14.13 (owner, perf): advice only for goods read in detail this week
        w.l("has_variable = %sil" % P)
        w.l("has_variable = %sel" % P)
        w.l("has_variable = %svi" % P)
        w.l("has_variable = %sve" % P)
        w.l("has_variable = %smp" % P)
        w.l("has_variable = %sbo" % P)
        w.l("has_variable = %sso" % P)
        w.l("var:%sil >= 0" % P)
        w.l("var:%sel >= 0" % P)
        w.o("market")
        w.l("exists = mg:%s" % g)
        w.c()
        w.c()
        w.o("market")
        w.o("mg:%s" % g)
        w.l("save_scope_as = tl_mg")
        w.c()
        w.c()
        # common inputs
        w.l(sv("tl_ae_P0", PRICE[g]))
        w.l(sv("tl_ae_P", "var:%smp" % P))
        w.l(sv("tl_ae_B", "var:%sbo" % P))
        w.l(sv("tl_ae_Sl", "var:%sso" % P))
        for f, src in (("G1", "G1"), ("Gc", "Gc"), ("G", "G"), ("shortage", "sh"), ("prod", "prod"), ("cons", "cons")):
            w.l(sv("tl_ae_" + f, 0))
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, src))
            w.l(sv("tl_ae_" + f, "var:%s%s" % (P, src)))
            w.c()
        w.l(sv("tl_ae_tq", TQ[g]))
        # G quality: 0 = G scan never published / did not run this scan; the stored gq (1 clamped split, 2 reliable) else 2 (published, no contribution)
        w.l(sv("tl_ae_g_q", 0))
        w.o("if")
        w.l("limit = { var:tl_scan_gstarts > 0 has_variable = %sgq }" % P)
        w.l(sv("tl_ae_g_q", 2))
        w.o("if")
        w.l("limit = { var:%sgq > 0 }" % P)
        w.l(sv("tl_ae_g_q", "var:%sgq" % P))
        w.c()
        w.c()
        # S3 3.1 (oracle SR17): reliable construction split (q2) -> the cautious G keeps the government's construction buying
        w.l(sv("tl_ae_gcr", 0))
        w.o("if")
        w.l("limit = { var:tl_ae_g_q = 2 }")
        w.l(sv("tl_ae_gcr", 1))
        w.c()
        w.l(sv("tl_ae_owner", 1))
        w.o("if")
        w.l("limit = { has_variable = tl_not_owner }")
        w.l(sv("tl_ae_owner", 0))
        w.c()
        w.l(sv("tl_ae_muted", 0))
        w.o("if")
        w.l("limit = { is_target_in_variable_list = { name = tl_mute_list target = g:%s } }" % g)
        w.l(sv("tl_ae_muted", 1))
        w.c()
        w.l(sv("tl_ae_cal", DESIRE_CAL))
        w.l(sv("tl_ae_a", fnum(round(DESIRE_K / (0.25 * float(PRICE[g])), 5)) if float(PRICE[g]) > 0 else 0))
        w.l(sv("tl_ae_u", DESIRE_U))
        w.l(sv("tl_ae_stale", 0))
        for d, dE, il, vi, vol, rt, bpv, bxv, shr in (("i", 0, "il", "vi", "imp", "ir", "bpi", "bxi", "tl_svx01"), ("e", 1, "el", "ve", "exp", "er", "bpe", "bxe", "tl_svx02")):
            w.l("# -- %s" % ("imports" if d == "i" else "exports"))
            w.l(sv("tl_ae_dirE", dE))
            w.l(sv("tl_ae_V0", "var:%s%s" % (P, vol)))
            w.l(sv("tl_ae_r0", 0))
            w.l(sv("tl_ae_rates_known", 0))
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, rt))
            w.l(sv("tl_ae_r0", "var:%s%s" % (P, rt)))
            w.l(sv("tl_ae_rates_known", 1))
            w.c()
            w.l(sv("tl_ae_share", shr))
            # S3 3.13.2 (review H10): the opposite direction's rate; both rates nonzero -> tl_adv_good does not learn k from this week (assumed)
            w.l(sv("tl_ae_klast", 0))   # existing scratch name (tl_adv_good clears it again; khas stays 0): carries the opposite rate, no new variable
            w.o("if")
            w.l("limit = { has_variable = %s%s }" % (P, "er" if d == "i" else "ir"))
            w.l(sv("tl_ae_klast", "var:%s%s" % (P, "er" if d == "i" else "ir")))
            w.c()
            w.l(sv("tl_ae_ktx", 0))
            w.o("if")
            w.l("limit = { has_variable = %stx }" % P)
            w.l(sv("tl_ae_ktx", "var:%stx" % P))
            w.c()
            w.l(sv("tl_ar_L", "var:%s%s" % (P, il)))
            w.l(sv("tl_ar_vb", "var:%s%s" % (P, vi)))
            w.l(sv("tl_ar_hok", 0))
            w.o("if")
            w.l("limit = { has_variable = %s%s has_variable = %s%s }" % (P, bpv, P, bxv))
            w.l(sv("tl_ae_h1px", "var:%s%s" % (P, bpv)))
            w.l(sv("tl_ar_hx", "var:%s%s" % (P, bxv)))
            w.l("tl_fx05 = yes")
            w.c()
            w.l("tl_adv_good = yes")
            w.o("if")
            w.l("limit = { var:tl_ar_pass = 2 }")
            w.l(sv("%sap%s" % (P, d), "var:tl_ar_opack"))
            w.l(sv("%san%s" % (P, d), "var:tl_ar_bn0"))
            w.l(sv("%sax%s" % (P, d), "var:tl_ar_bxp"))
            fm = lambda n, k: V(n, "|%d" % k)
            w.l('debug_log = "tl ADV %s %s %s L=%s rec=%s m:%s %s %s %s %s p:%s %s %s %s %s G=%s/%s/%s Pw=%s H=%s/%s/%s cap=%s/%s k=%s kf=%s vb=%s pack=%s best=%s/%s/%s sc=%s bn0=%s ys=%s ovc=%s nofx=%s nc=%s big=%s"' % (
                D, g, d, fm("tl_ar_L", 0), fm("tl_ar_rec", 0),
                fm("tl_ar_m_code", 0), fm("tl_ar_m_n0", 2), fm("tl_ar_m_xs", 1), fm("tl_ar_m_xp", 1), fm("tl_ar_m_w", 2),
                fm("tl_ar_p_code", 0), fm("tl_ar_p_n0", 2), fm("tl_ar_p_xs", 1), fm("tl_ar_p_xp", 1), fm("tl_ar_p_w", 2),
                fm("tl_ae_glo", 0), fm("tl_ae_G", 0), fm("tl_ae_ghi", 0), V(P + "pw", "|3") if True else "",
                fm("tl_ae_h1px", 2), fm("tl_ae_h1hr", 0), fm("tl_ae_h1fu", 0), fm("tl_ar_m_cap", 0), fm("tl_ar_p_cap", 0),
                fm("tl_ae_k", 4), fm("tl_ae_kflag", 0), fm("tl_ar_vb", 0), fm("tl_ar_opack", 0),
                fm("tl_ar_bcs", 0), fm("tl_ar_blc", 0), fm("tl_ar_bkey", 0), fm("tl_ar_bsc", 2), fm("tl_ar_bn0", 2), fm("tl_ar_bys", 1),
                fm("tl_ar_ovc", 0), fm("tl_ar_nofx", 0), fm("tl_ar_ncand", 0), fm("tl_ar_nbig", 0)))
            w.c()
            if d == "i" or not PROD:
                v2_dir(w, g, d, P, il, vol, rt, bpv, bxv, ALL.index(g))   # S3 3.4.0: imports drive the cards (both builds); exports log only (main build)
            if d == "e":
                # S3 3.4.0 (owner, 2026-12-04): export advice is paused. The old advisor's export pack is replaced by a "no advice" pack (no card, no gold mark, no Apply).
                w.o("if")
                w.l("limit = { var:tl_ar_pass = 2 }")
                w.l(sv("%sape" % P, V2_PAUSE_E))
                w.c()
        w.c()
        # S3 3.14.13: a watched good not read this week keeps last week's card (packs untouched); pass 2 counts it for the tab counts
        w.o("else_if")
        w.o("limit")
        w.l("is_target_in_global_variable_list = { name = tl_watch target = g:%s }" % g)
        w.l("has_variable = %srd" % P)
        w.c()
        w.o("if")
        w.l("limit = { var:tl_ar_pass = 2 has_variable = %sapi }" % P)
        w.o("if")
        w.l("limit = { var:%sapi >= %d var:%sapi < %d }" % (P, 2 * _E9, P, 24 * _E9))
        w.l(cv("tl_v2_ny", 1))
        w.c()
        w.o("else_if")
        w.l("limit = { var:%sapi >= %d var:%sapi < %d }" % (P, 25 * _E9, P, 26 * _E9))
        w.l(cv("tl_v2_nx", 1))
        w.c()
        w.c()
        w.c()
        w.o("else")
        w.o("if")
        w.l("limit = { var:tl_ar_pass = 2 }")
        for d in ("i", "e"):
            for f in ("ap", "an", "ax") + (("vw", "vb", "vy", "vt") if d == "i" else ()):
                w.o("if")
                w.l("limit = { has_variable = %s%s%s }" % (P, f, d))
                w.l("remove_variable = %s%s%s" % (P, f, d))
                w.c()
        w.o("if")
        w.l("limit = { has_variable = %svpm }" % P)
        w.l("remove_variable = %svpm" % P)
        w.c()
        w.c()
        w.c()
        w.c()   # batch
    w.c()
    return w.text()


def gen_adv_run():
    w = Out()
    w.l("# tl_adv_run (called once per generation-matched scan publish by tl_scan_end): pass 1 collects the costs of Test candidates, tl_adv_cap fixes the")
    w.l("# total cap threshold, pass 2 decides, persists and logs. Settings read when set (default otherwise): tl_set_cap (fraction of weekly income, 0.01),")
    w.l("# tl_set = cap code (0 = 1 %, 1 = 0.5 %, 2 = 2 %, 3 = 5 %) + 4 x Raise on + 8 x export advice off (unset = 0: 1 %, Raise off, export on), and the player")
    w.l("# variable list tl_mute_list (muted goods). Decoded with floor / modulo into the scratch tl_int_dir / tl_int_wk.")
    w.o("tl_adv_run")
    w.o("if")
    w.l("limit = { has_variable = tl_scan_run exists = market }")
    w.l(sv("tl_ae_raise_on", 0))
    w.l(sv("tl_int_dir", 0))
    w.l(sv("tl_int_wk", 0))
    w.l(sv("tl_ar_xoff", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_set }")
    w.l("set_variable = { name = tl_int_dir value = { value = var:tl_set modulo = 4 } }")
    w.l("set_variable = { name = tl_int_wk value = { value = var:tl_set divide = 4 floor = yes modulo = 2 } }")
    w.l("set_variable = { name = tl_ar_xoff value = { value = var:tl_set divide = 8 floor = yes modulo = 2 } }")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_int_wk = 1 }")
    w.l(sv("tl_ae_raise_on", 1))
    w.c()
    w.l(sv("tl_ar_budget", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_inc }")
    w.l(sv("tl_ar_budget", "var:tl_inc"))
    w.o("if")
    w.l("limit = { var:tl_int_dir = 1 }")
    w.l("change_variable = { name = tl_ar_budget multiply = 0.005 }")
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_int_dir = 2 }")
    w.l("change_variable = { name = tl_ar_budget multiply = 0.02 }")
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_int_dir = 3 }")
    w.l("change_variable = { name = tl_ar_budget multiply = 0.05 }")
    w.c()
    w.o("else")
    w.l("change_variable = { name = tl_ar_budget multiply = 0.01 }")
    w.c()
    w.c()
    w.l("tl_fx06 = yes")
    w.l(sv("tl_ar_pass", 1))
    # S3 3.14.15 (owner, perf: the weekly advice froze the screen 1-1.5 s in one block): the rest runs in steps. tl_adv_k = next step (1-based);
    # the HUD calls tl_fx38 once per step (via tl_scan_rearm, ~0.03 s apart): steps 1..NB pass 1 per batch of goods, NB+1 the cap and pass-2 setup,
    # NB+2..2NB+1 pass 2 per batch, 2NB+2 the finish (ADVSUM, admission, automatic changes, SUM, scratch removal). tl_fx39 runs what is left at once
    # (next tl_week while a chain is still open). Same order of work as one block, so the same results.
    w.l(sv("tl_adv_k", 1))
    w.l('debug_log = "tl ADVSTART %s gen=%s steps=%d"' % (D, V("tl_scan_run", "|0"), 2 * ADV_NB + 2))
    w.c()
    w.c()
    w.o("tl_fx38")
    w.o("if")
    w.l("limit = { has_variable = tl_adv_k NOT = { exists = market } }")
    w.l("remove_variable = tl_adv_k")
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_adv_k }")
    for b in range(ADV_NB):
        w.o("if")
        w.l("limit = { var:tl_adv_k = %d }" % (b + 1))
        w.l(sv("tl_ab", b))
        w.l("tl_fx04 = yes")
        w.c()
    w.o("if")
    w.l("limit = { var:tl_adv_k = %d }" % (ADV_NB + 1))
    w.l("tl_adv_cap = yes")
    # S3 3.1 group cap: admit the winners best-value-first while the running cost fits the budget
    w.l(sv("tl_ar_run", 0))
    w.l(sv("tl_adv_n", 0))
    for i in range(1, GRP_K + 1):
        w.o("if")
        w.l("limit = { var:tl_ar_gc%d > 0 }" % i)
        w.l(sv("tl_ar_tmp", "var:tl_ar_run"))
        w.l("change_variable = { name = tl_ar_tmp add = var:tl_ar_gc%d }" % i)
        w.o("if")
        w.l("limit = { var:tl_ar_tmp <= var:tl_ar_budget }")
        w.l(sv("tl_ar_run", "var:tl_ar_tmp"))
        w.l(sv("tl_ar_ga%d" % i, 1))
        w.l("change_variable = { name = tl_adv_n add = 1 }")
        w.c()
        w.c()
    w.l(sv("tl_ar_pass", 2))
    w.l(sv("tl_adv_pk", 0))   # Go count + 100 x Test count of the recommendations of this run (counted in tl_adv_good pass 2); read by tl_svx15 / tl_svx16
    if True:
        # S3 3.3.2 v2 engine: materiality = the larger of 1 and 0.02 % of weekly income, and the reset of the sorted list / forecast table / tallies
        # S3 3.4.0: both builds (v2 drives the import cards); tab counts, hidden raises and -materiality (display rule a) start here
        for _n in ("tl_v2_ny", "tl_v2_nx", "tl_v2_hid"):
            w.l(sv(_n, 0))
        w.l(sv("tl_v2_mat", 1))
        w.o("if")
        w.l("limit = { has_variable = tl_inc }")
        w.l(sv("tl_v2_mt", "var:tl_inc"))
        w.l("change_variable = { name = tl_v2_mt multiply = 0.0002 }")
        w.o("if")
        w.l("limit = { var:tl_v2_mt > 1 }")
        w.l(sv("tl_v2_mat", "var:tl_v2_mt"))
        w.c()
        w.c()
        w.l(sv("tl_v2_nmat", "var:tl_v2_mat"))
        w.l("change_variable = { name = tl_v2_nmat multiply = -1 }")
        # S3 3.15.0 floor (owner Dec 7 2026: "1,000 or 1% of income, lower"): labels, ranking ties and the trade-off gaps use it; at least 1
        w.l(sv("tl_v2_flr", 1000))
        w.o("if")
        w.l("limit = { has_variable = tl_inc }")
        w.l(sv("tl_v2_ft", "var:tl_inc"))
        w.l("change_variable = { name = tl_v2_ft multiply = 0.01 }")
        w.o("if")
        w.l("limit = { var:tl_v2_ft < 1000 }")
        w.l(sv("tl_v2_flr", "var:tl_v2_ft"))
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { var:tl_v2_flr < 1 }")
        w.l(sv("tl_v2_flr", 1))
        w.c()
        w.l("tl_fx25 = yes")
        w.l("tl_fx33 = yes")   # S3 3.5.0 forecast v3: per-hub table of the weakest trades (read by tl_fx31 for every good)
    w.c()   # step NB+1
    for b in range(ADV_NB):
        w.o("if")
        w.l("limit = { var:tl_adv_k = %d }" % (ADV_NB + 2 + b))
        w.l(sv("tl_ab", b))
        w.l("tl_fx04 = yes")
        w.c()
    w.o("if")
    w.l("limit = { var:tl_adv_k = %d }" % (2 * ADV_NB + 2))
    w.l(sv("tl_adv_m", "var:tl_ar_mtot"))
    w.l(sv("tl_adv_hid", "var:tl_ar_hid"))
    w.l('debug_log = "tl ADVSUM %s gen=%s n=%s m=%s hid=%s T=%s tie=%s run=%s budget=%s ovf=%s raise=%s"' % (
        D, V("tl_scan_run", "|0"), V("tl_adv_n", "|0"), V("tl_ar_mtot", "|0"), V("tl_ar_hid", "|0"), V("tl_ar_T", "|2"), V("tl_ar_tie", "|0"),
        V("tl_ar_run", "|2"), V("tl_ar_budget", "|2"), V("tl_ar_ovf", "|0"), V("tl_ae_raise_on", "|0")))
    # S3 3.3.2 v2 engine: admission walk over the sorted cards (counts + override reason into the forecast pack), the SUM line, then every scratch variable of the engine goes
    w.l("tl_fx21 = yes")
    # S3 3.4.0: promote the admitted experiments (verdict 4, admission x 0 or 16 = only the old display-place limit, which the card list does not have)
    for i in range(1, KS + 1):
        w.o("if")
        w.l("limit = { var:tl_v2_i%d > 0 }" % i)
        w.l("set_variable = { name = tl_v2_wf value = { value = var:tl_v2_f%d subtract = { value = var:tl_v2_f%d divide = 1000000 floor = yes multiply = 1000000 } } }" % (i, i))
        w.l("set_variable = { name = tl_v2_wl value = { value = var:tl_v2_wf divide = 100 floor = yes modulo = 10 } }")
        w.l("set_variable = { name = tl_v2_wv value = { value = var:tl_v2_wf divide = 1000 floor = yes modulo = 10 } }")
        w.o("if")
        w.l("limit = { var:tl_v2_wv = 4 OR = { var:tl_v2_x%d = 0 var:tl_v2_x%d = 16 } }" % (i, i))
        w.l(sv("tl_v2_wid", "var:tl_v2_i%d" % i))
        w.l("tl_fx24 = yes")
        w.c()
        w.c()
    w.l(sv("tl_adv_hid", "var:tl_v2_hid"))
    w.l(sv("tl_v2_on", 1))
    w.l("tl_fx35 = yes")   # S3 3.8.0: automatic changes, rehearsal (after the cards are written; the scratch removal below does not touch tl_au_*)
    if True:
        w.l('debug_log = "tl SELFCHK %s SUM gen=%s ev=%s cards=%s bad=%s A=%s S=%s T=%s mat=%s budget=%s ' % (D, V("tl_scan_run", "|0"), V("tl_v2_nev", "|0"), V("tl_v2_ncard", "|0"), V("tl_v2_nbad", "|0"), V("tl_v2_nA", "|0"), V("tl_v2_nS", "|0"), V("tl_v2_nT", "|0"), V("tl_v2_mat", "|2"), V("tl_ar_budget", "|2")) + " ".join("r%d=%s" % (c, V("tl_v2_rc%d" % c, "|0")) for c in RCODES) + '"')
        for _n in V2_SCRATCH:
            w.o("if")
            w.l("limit = { has_variable = %s }" % _n)
            w.l("remove_variable = %s" % _n)
            w.c()
    w.l("remove_variable = tl_adv_k")
    w.l('debug_log = "tl ADVEND %s gen=%s"' % (D, V("tl_scan_run", "|0")))
    w.c()   # finish step
    w.o("if")
    w.l("limit = { has_variable = tl_adv_k }")
    w.l(cv("tl_adv_k", 1))
    w.c()
    w.c()   # has tl_adv_k
    w.c()   # tl_fx38
    w.o("tl_fx39")
    w.o("while")
    w.l("limit = { has_variable = tl_adv_k }")
    w.l("tl_fx38 = yes")
    w.c()
    w.c()
    return w.text()


_ADV_ALL_TXT = gen_adv_all()
_V2_EFF_TXT = gen_v2_effects()
_v2txt = V2I.build_text() + _V2_EFF_TXT + _ADV_ALL_TXT
_names2 = set(re.findall(r"name = (tl_ae_v2_\w+|tl_v2_\w+)", _v2txt)) | {"tl_pmv", "tl_pn", "tl_ps1", "tl_ps2", "tl_ps3", "tl_ps4", "tl_pmx", "tl_pmn", "tl_pms", "tl_v2_mat", "tl_v2_mt",
                                                                       "tl_v2_nmat", "tl_v2_hid", "tl_v2_wf", "tl_v2_wl", "tl_v2_wv", "tl_v2_wid", "tl_v2_flr", "tl_v2_ft"}
V2_SCRATCH = sorted(_names2 - (set() if PROD else set(FT_PERSIST)) - set(V2_KEEP))   # S3 3.4.0: prod keeps no forecast table (log-only); both builds keep V2_KEEP
files["common/scripted_effects/tl_effects.txt"] += (
    "\n# ======== Stage 2 step 3: advisor (tl_adv_run; generated by gen_adv in tools/generate.py) ========\n" + gen_adv() + "\n" + _ADV_ALL_TXT + "\n" + gen_adv_run() +
    "\n# ======== S3 3.3.2 / 3.4.0: v2 engine (tl_fx07..tl_fx29; IR procs of tools/tl_v2_ir.py + hand-written effects); drives the import cards ========\n" + V2I.build_text() + "\n" + _V2_EFF_TXT)

# ---------------- S3 3.8.0 / 3.9.0: automatic changes, rehearsal and live (design https://claude.ai/artifact/W7nir2BHwddzaT17d5xt8d section 4, Build B) ----------------
# NOTE (S3 3.16.4): the comment lines below describe the 3.8.0 rehearsal build and are history. Current rules (rv=10): CLAUDE.md, "Two labels" section, and the code of gen_auto.
# tl_fx35 runs at the end of tl_adv_run (once per published, non-stale scan; after the advisor wrote the cards and after this week's tracker run in tl_week).
# It decides every week which single import change it WOULD make and never calls set_import_tariff_level / set_export_tariff_level (rehearsal).
# Mode = floor(tl_set / 16) mod 4: 0 off, 1 rehearsal (2 live safe, 3 live safe + experiments are NOT reachable in this build: any mode other than 1 acts as off).
# First run in a save without tl_au_init: mode 1 once (an Off click also sets tl_au_init, so it is never switched back on by itself).
# Step 1 candidates (import cards only): Go card ("Saves money now": cell code 2..23 even, below the stale digit 1e11), Net tl_<g>_vwi >= 0, treasury tl_<g>_ani >= 0,
#   not muted (tl_mute_list), market owner (no tl_not_owner), target = rec digit of tl_<g>_api, IsValid this week (bit of tl_<g>_vi), target != current level.
#   The negative-weekly-balance cap ("only picks with treasury >= 0") is therefore always met: every candidate already has treasury >= 0.
# Reasons a step-1 candidate is rejected (tl AUTOC r=): 1 changed in the last 26 weeks (tl_<g>_i_chg, any change, manual or not),
#   2 a finished check of this good said "no effect" / "costs money" for a step in the same direction less than 52 weeks ago (tli_<g>_nl, written by the tracker),
#   3 a rehearsal pick on this good less than 26 weeks ago (virtual lock tl_<g>_auv = week x 10 + target), 4 not yet the same target at the previous scan (two-week hold, tl_<g>_auh = scan x 10 + target).
# Week result tl_au_why: 0 pick, 1 no safe card, 2 waiting a second week to confirm, 3 limit of 4 open, 4 paused after a law or market owner change (4 weekly checks), 5 switched off.
# Kill switch: sum of measured Net of open REAL auto changes (none exist in rehearsal, so 0) below -4 x materiality at 2 checks in a row -> logged as "would switch off".
# Reversal lock (an auto change undone by the player) applies to real auto changes only: none exist in rehearsal (Build C).


def gen_auto():
    w = Out()
    w.l("# tl_fx35 (S3 3.8.0): automatic changes, rehearsal (see generate.py)")
    w.o("tl_fx35")
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_run")
    w.l("NOT = { has_variable = tl_off }")   # S3 3.16.4: Trade Lab switched off while this week's advice chain was running: no automatic step
    w.o("OR")
    w.l("NOT = { has_variable = tl_au_gen }")
    w.l("var:tl_au_gen != var:tl_scan_run")
    w.c()
    w.c()
    w.l(sv("tl_au_gen", "var:tl_scan_run"))
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_set } }")
    w.l(sv("tl_set", 0))
    w.c()
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_au_init } }")
    w.l(sv("tl_au_init", 1))
    w.o("if")
    w.l("limit = { var:tl_set < 16 }")
    w.l(cv("tl_set", 16))
    w.l('debug_log = "tl AUTOINIT %s set=%s"' % (D, V("tl_set", "|0")))
    w.c()
    w.c()
    # S3 3.9.0: once per save, a stored mode 1 (rehearsal, set by 3.8.0) becomes mode 2 (live, safe only). Any mode chip also sets tl_au_m2, so a later choice sticks.
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_au_m2 } }")
    w.l(sv("tl_au_m2", 1))
    w.o("if")
    w.l("limit = { var:tl_set >= 16 var:tl_set < 32 }")
    w.l(cv("tl_set", 16))
    w.l('debug_log = "tl AUTOLIVE %s set=%s"' % (D, V("tl_set", "|0")))
    w.c()
    w.c()
    # S3 3.11.0: once per save, mode 2 (live, safe only) becomes mode 3 (live with experiments). Any mode chip sets tl_au_m3 too.
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_au_m3 } }")
    w.l(sv("tl_au_m3", 1))
    w.o("if")
    w.l("limit = { var:tl_set >= 32 var:tl_set < 48 }")
    w.l(cv("tl_set", 16))
    w.l('debug_log = "tl AUTOLIVE %s mode=3 set=%s"' % (D, V("tl_set", "|0")))
    w.c()
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_au_kret }")   # S3 3.14.5 (Raymond: "switching to rehearsal should only be done by me ever"): a kill-switch rehearsal ends at once
    w.l("remove_variable = tl_au_kret")
    w.o("if")
    w.l("limit = { has_variable = tl_au_killed }")
    w.l("remove_variable = tl_au_killed")
    w.c()
    w.o("if")
    w.l("limit = { var:tl_set >= 16 var:tl_set < 32 }")
    w.l(cv("tl_set", 32))
    w.l('debug_log = "tl AUTOBACK %s live again: the kill switch no longer changes the mode set=%s"' % (D, V("tl_set", "|0")))
    w.c()
    w.c()
    w.l("set_variable = { name = tl_au_md value = { value = var:tl_set divide = 16 floor = yes modulo = 4 } }")
    # S3 3.9.0: an automatic change still "applied, not seen" a week later did not take (the level check saw no change from -> to): forget it (its 26-week lock stays)
    for g in AU_GOODS:
        A = "tl_%s_aua" % g
        w.o("if")
        w.l("limit = { has_variable = %s }" % A)
        w.l("set_variable = { name = tl_au_t value = { value = var:%s modulo = 1000 divide = 100 floor = yes } }" % A)
        w.l("set_variable = { name = tl_au_u value = { value = var:%s divide = 1000 floor = yes } }" % A)
        w.o("if")
        w.l("limit = { var:tl_au_t = 1 var:tl_au_u < var:tl_wk }")
        w.l('debug_log = "tl AUTOFAIL %s %s aua=%s il=%s"' % (D, g, V(A, "|0"), V("tl_%s_il" % g, "|0")))
        w.l("remove_variable = %s" % A)
        w.o("if")   # S3 3.14.19 (3.15.0: no experiment slot any more)
        w.l("limit = { has_variable = tl_%s_aue }" % g)
        w.l("remove_variable = tl_%s_aue" % g)
        w.c()
        w.c()
        w.c()
    # pause after a trade law or market owner change (the tracker flags them in tli_week, which runs before this scan in the same week)
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("AND = { has_variable = tli_lawchg var:tli_lawchg = 1 }")
    w.l("AND = { has_variable = tli_ownchg var:tli_ownchg = 1 }")
    w.c()
    w.c()
    w.l(sv("tl_au_pause", "var:tl_wk"))
    w.l(cv("tl_au_pause", AU_PAUSE_WK))
    w.c()
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_au_pause } }")
    w.l(sv("tl_au_pause", 0))
    w.c()
    # open virtual changes (expired locks are removed)
    w.l(sv("tl_au_open", 0))
    for g in AU_GOODS:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { has_variable = %sauv }" % P)
        w.l("set_variable = { name = tl_au_t value = { value = var:%sauv divide = 10 floor = yes } }" % P)
        w.l("set_variable = { name = tl_au_t value = { value = var:tl_wk subtract = var:tl_au_t } }")
        w.o("if")
        w.l("limit = { var:tl_au_t < %d }" % AU_LOCK_WK)
        w.l(cv("tl_au_open", 1))
        w.c()
        w.o("else")
        w.l("remove_variable = %sauv" % P)
        w.c()
        w.c()
    for n in ("tl_au_pg", "tl_au_pf", "tl_au_pt", "tl_au_pn", "tl_au_pa", "tl_au_n1", "tl_au_nh", "tl_au_nl"):
        w.l(sv(n, 0))
    w.l(sv("tl_au_best", -1))
    w.l("set_variable = { name = tl_au_prev value = { value = var:tl_scan_run subtract = 1 } }")
    # S3 3.15.0: the single experiment slot (3.14.19) and the full-hub stopgap (3.14.17) are retired: every clean winner labelled Good or
    # Probably good for the country may be taken, up to the open cap. Old saves: the slot week goes.
    w.l(sv("tl_au_xc", 0))
    w.l(sv("tl_au_xf", 1))
    w.o("if")
    w.l("limit = { has_variable = tl_au_xw }")
    w.l("remove_variable = tl_au_xw")
    w.c()
    # weekly balance (proven reader net_fixed_income, as tl ECON): below 0 = only options that do not cost the treasury (Sett >= 0)
    w.l(sv("tl_au_nfi", "net_fixed_income"))
    # cost cap: an option that costs the treasury must fit the weekly cost cap of Settings (tl_ar_budget, the same cap as the advice)
    w.l(sv("tl_au_cap", 0))
    w.o("if")
    w.l("limit = { has_variable = tl_ar_budget }")
    w.l(sv("tl_au_cap", "var:tl_ar_budget"))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_au_md >= 1 var:tl_au_md <= 3 }")
    for gi, g in enumerate(AU_GOODS):
        P = "tl_%s_" % g
        w.l(sv("tl_au_ok", 0))
        w.o("if")
        w.o("limit")
        for n in ("api", "vwi", "ani", "il", "vi", "vlb"):
            w.l("has_variable = %s%s" % (P, n))
        w.l("NOT = { has_variable = tl_not_owner }")
        w.l("var:%sapi >= 2000000000 var:%sapi < 24000000000" % (P, P))
        w.l("NOT = { has_variable = %svta }" % P)   # S3 3.15.0: never a trade-off (owner: "Leave trade-offs to me")
        w.l("has_variable = %srd var:%srd = var:tl_wk" % (P, P))   # S3 3.14.11: only goods read in detail this week
        w.l("NOT = { is_target_in_variable_list = { name = tl_mute_list target = g:%s } }" % g)
        w.c()
        w.l("set_variable = { name = tl_au_c value = { value = var:%sapi divide = 1000000000 floor = yes } }" % P)
        w.l("set_variable = { name = tl_au_f value = { value = var:%sapi divide = 100000000 floor = yes modulo = 10 } }" % P)   # S3 3.12.0: flag digit
        # S3 3.15.0: country label (tens digit of tl_<g>_vlb) 1 Good or 2 Probably good (an experiment, tagged as before)
        w.l("set_variable = { name = tl_au_lc value = { value = var:%svlb divide = 10 floor = yes modulo = 10 } }" % P)
        w.o("if")
        w.l("limit = { var:tl_au_c >= 2 var:tl_au_c <= 23 var:tl_au_f != 3 var:tl_au_lc >= 1 var:tl_au_lc <= 2 }")   # S3 3.12.0: a shortage card (flag 3) is never taken by auto
        w.l("set_variable = { name = tl_au_e value = { value = var:tl_au_lc subtract = 1 } }")
        w.o("if")
        w.l("limit = { OR = { var:tl_au_e = 0 var:tl_au_md = 1 var:tl_au_md = 3 } }")   # Probably good (experiment) in modes 1 / 3 only, as Test cards before
        # target = rec digit (the digits below 1e9 fit 32-bit math; same decode as the Apply button)
        w.l("set_variable = { name = tl_au_l value = { value = var:%sapi subtract = { value = var:tl_au_c multiply = 1000000000 } modulo = 10 } }" % P)
        w.l(sv("tl_au_b", 0))
        for t in range(7):
            w.o("if")
            w.l("limit = { var:tl_au_l = %d }" % t)
            w.l("set_variable = { name = tl_au_b value = { value = var:%svi divide = %d floor = yes modulo = 2 } }" % (P, 2 ** t))
            w.c()
        w.o("if")
        w.l("limit = { var:tl_au_b = 1 var:tl_au_l != var:%sil }" % P)
        w.l(sv("tl_au_ok", 1))
        w.c()
        w.c()
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { var:tl_au_ok = 1 }")
        w.l(cv("tl_au_n1", 1))
        w.l(sv("tl_au_tn", 0))   # S3 3.16.0 (set below for a candidate that survives)
        w.l(sv("tl_au_dir", 2))
        w.o("if")
        w.l("limit = { var:tl_au_l > var:%sil }" % P)
        w.l(sv("tl_au_dir", 1))
        w.c()
        w.l(sv("tl_au_r", 0))
        w.l(sv("tl_au_x", -1))
        w.l(sv("tl_au_y", -1))
        w.l(sv("tl_au_z", 0))
        w.o("if")
        w.l("limit = { has_variable = %si_chg }" % P)
        w.l("set_variable = { name = tl_au_x value = { value = var:tl_wk subtract = var:%si_chg } }" % P)
        w.c()
        w.o("if")
        w.l("limit = { has_variable = tli_%s_nl }" % g)
        w.l("set_variable = { name = tl_au_y value = { value = var:tli_%s_nl divide = 10 floor = yes } }" % g)
        w.l("set_variable = { name = tl_au_y value = { value = var:tl_wk subtract = var:tl_au_y } }")
        w.l("set_variable = { name = tl_au_z value = { value = var:tli_%s_nl modulo = 10 } }" % g)
        w.c()
        w.l(sv("tl_au_hp", -1))
        w.o("if")
        w.l("limit = { has_variable = %sauh }" % P)
        w.l(sv("tl_au_hp", "var:%sauh" % P))
        w.c()
        w.l(sv("tl_au_k", 0))   # S3 3.11.0: the reversal lock is gone (tl_<g>_auk / tl_au_klist stay in old saves, unused)
        w.o("if")
        w.l("limit = { var:tl_au_x >= 0 var:tl_au_x < %d }" % AU_LOCK_WK)
        w.l(sv("tl_au_r", 1))
        w.c()
        w.o("else_if")
        w.l("limit = { has_variable = %sauv }" % P)
        w.l(sv("tl_au_r", 3))
        w.c()
        w.l(sv("tl_au_fh", -1))   # S3 3.15.0: the full-hub stopgap is retired (log fields fh / d1 kept, always -1 / 0)
        w.l(sv("tl_au_d1", 0))
        w.l(sv("tl_au_x1", 0))
        w.o("if")
        w.l("limit = { var:tl_au_r = 0 var:%sani < 0 }" % P)
        w.l("set_variable = { name = tl_au_cst value = { value = var:%sani multiply = -1 } }" % P)
        w.o("if")   # r 8: the weekly balance is negative: only options that do not cost the treasury
        w.l("limit = { var:tl_au_nfi < 0 }")
        w.l(sv("tl_au_r", 8))
        w.c()
        w.o("else_if")   # r 7: the option costs more than the weekly cost cap
        w.l("limit = { var:tl_au_cst > var:tl_au_cap }")
        w.l(sv("tl_au_r", 7))
        w.c()
        w.c()
        w.o("if")   # Probably good = experiment: tagged (AUTOC x=1, AUTOAPPLY exp=1, tracker au=2)
        w.l("limit = { var:tl_au_r = 0 var:tl_au_lc = 2 }")
        w.l(sv("tl_au_x1", 1))
        w.l(sv("%saux" % P, 1))
        w.c()
        w.o("if")
        w.l("limit = { var:tl_au_r > 0 }")
        w.l(cv("tl_au_nl", 1))
        w.c()
        w.l("set_variable = { name = %sauh value = { value = var:tl_scan_run multiply = 10 add = var:tl_au_l } }" % P)
        w.o("if")   # S3 3.14.16 (Raymond: "no need for 1 card only at a time rule"): every unlocked candidate is marked; the decision applies them all, best Net first, up to the open cap
        w.l("limit = { var:tl_au_r = 0 }")
        w.l("set_variable = { name = %sauq value = { value = var:tl_au_l add = 1 } }" % P)
        # S3 3.16.0 (tracker I 0.11.0) order key tl_<g>_auk (the old reversal-lock name, unused since 3.11.0): Good options first by Net
        # (vwi + 2.5 million), then Probably good ones by the fewest finished changes of their situation type (track record, capped at 20), then Net
        w.l(sv("tl_au_tn", 0))
        for _t in range(1, 11):
            w.iff("has_variable = %svsy var:%svsy = %d has_variable = tli_tr%d_n" % (P, P, _t, _t))
            w.l(sv("tl_au_tn", "var:tli_tr%d_n" % _t))
            w.c()
        w.iff("var:tl_au_tn > 20")
        w.l(sv("tl_au_tn", 20))
        w.c()
        w.o("if")
        w.l("limit = { var:tl_au_lc = 2 }")
        w.l("set_variable = { name = %sauk value = { value = var:%svwi divide = 100 subtract = 2500000 subtract = { value = var:tl_au_tn multiply = 100000 } } }" % (P, P))
        w.c()
        w.o("else")
        w.l("set_variable = { name = %sauk value = { value = var:%svwi add = 2500000 } }" % (P, P))
        w.c()
        w.c()
        w.o("if")
        w.l("limit = { var:tl_au_r = 0 var:%svwi > var:tl_au_best }" % P)
        w.l(sv("tl_au_best", "var:%svwi" % P))
        w.l(sv("tl_au_pg", gi + 1))
        w.l(sv("tl_au_pf", "var:%sil" % P))
        w.l(sv("tl_au_pt", "var:tl_au_l"))
        w.l(sv("tl_au_pn", "var:%svwi" % P))
        w.l(sv("tl_au_pa", "var:%sani" % P))
        w.c()
        w.l('debug_log = "tl AUTOC %s %s gen=%s L=%s to=%s w=%s a=%s r=%s chg=%s nl=%s nd=%s dir=%s hold=%s k=%s c=%s fh=%s d1=%s x=%s lab=%s sy=%s tn=%s"' % (
            D, g, V("tl_scan_run", "|0"), V(P + "il", "|0"), V("tl_au_l", "|0"), V(P + "vwi", "|2"), V(P + "ani", "|2"), V("tl_au_r", "|0"),
            V("tl_au_x", "|0"), V("tl_au_y", "|0"), V("tl_au_z", "|0"), V("tl_au_dir", "|0"), V("tl_au_hp", "|0"), V("tl_au_k", "|0"), V("tl_au_c", "|0"), V("tl_au_fh", "|0"), V("tl_au_d1", "|2"), V("tl_au_x1", "|0"), V(P + "vlb", "|0"), V(P + "vsy", "|0"), V("tl_au_tn", "|0")))
        w.c()
        w.o("else_if")
        w.l("limit = { has_variable = %sauh }" % P)
        w.l("remove_variable = %sauh" % P)
        w.c()
    w.c()  # mode 1
    # kill switch, before the decision so a switched-off week applies nothing (S3 3.9.0 live: mode -> off; rehearsal has no real automatic change open)
    w.l(sv("tl_au_mat", 1))
    w.o("if")
    w.l("limit = { has_variable = tl_inc }")
    w.l("set_variable = { name = tl_au_t value = { value = var:tl_inc multiply = 0.0002 } }")
    w.o("if")
    w.l("limit = { var:tl_au_t > 1 }")
    w.l(sv("tl_au_mat", "var:tl_au_t"))
    w.c()
    w.c()
    # S3 3.9.0: measured Net per week (tracker slot field an) summed over the open evaluations of automatic changes (au = 1), from the first tracked week on
    w.l(sv("tl_au_net", 0))
    w.l(sv("tl_au_na", 0))
    for k in range(1, tli_gen.NS + 1):
        Q_ = "tli_s%d_" % k
        w.o("if")
        # S3 3.14.20: an evaluation in a market shock (tracker sh >= 1) is left out of the sum
        w.l("limit = { has_variable = %sg has_variable = %sau has_variable = %san var:%sg > 0 var:%sau >= 1 OR = { NOT = { has_variable = %ssh } var:%ssh = 0 } }" % (Q_, Q_, Q_, Q_, Q_, Q_, Q_))
        w.l(cv("tl_au_net", "var:%san" % Q_))
        w.l(cv("tl_au_na", 1))
        w.c()
    w.l("set_variable = { name = tl_au_t value = { value = var:tl_au_mat multiply = -4 } }")
    w.o("if")
    w.l("limit = { NOT = { has_variable = tl_au_ks } }")
    w.l(sv("tl_au_ks", 0))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_au_na > 0 var:tl_au_net < var:tl_au_t }")
    w.l(cv("tl_au_ks", 1))
    w.c()
    w.o("else")
    w.l(sv("tl_au_ks", 0))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_au_ks >= 2 }")
    # S3 3.14.5 (Raymond 2026-12-05: "switching to rehearsal should only be done by me ever. I don't care if it's losing money. we need that to collect data"):
    # the kill switch never changes the mode; it only logs that it would have fired
    w.l(sv("tl_au_ks", 0))
    w.l('debug_log = "tl AUTOKILL %s would_fire=1 mode=%s sum=%s limit=%s open=%s"' % (D, V("tl_au_md", "|0"), V("tl_au_net", "|2"), V("tl_au_t", "|2"), V("tl_au_na", "|0")))
    w.c()
    # decide
    w.l(sv("tl_au_bg", "var:tl_au_pg"))   # best surviving candidate before the caps (log / checker)
    w.o("if")
    w.l("limit = { OR = { var:tl_au_md < 1 var:tl_au_md > 3 } }")
    w.l(sv("tl_au_why", 5))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_wk < var:tl_au_pause }")
    w.l(sv("tl_au_why", 4))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_au_open >= %d }" % AU_MAX_OPEN)
    w.l(sv("tl_au_why", 3))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_au_pg > 0 }")
    w.l(sv("tl_au_why", 0))
    w.l(sv("tl_au_nap", 0))
    for _n in ("tl_au_p1", "tl_au_f1", "tl_au_t1", "tl_au_n1v", "tl_au_a1"):
        w.l(sv(_n, 0))
    for rnd in range(AU_MAX_OPEN):
      w.o("if")
      w.l("limit = { var:tl_au_open < %d }" % AU_MAX_OPEN)
      w.l(sv("tl_au_best", -9000000))
      w.l(sv("tl_au_pg", 0))
      for gi, g in enumerate(AU_GOODS):
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { has_variable = %sauq has_variable = %sauk var:%sauk > var:tl_au_best }" % (P, P, P))   # S3 3.16.0: order key auk
        w.l(sv("tl_au_best", "var:%sauk" % P))
        w.l(sv("tl_au_pg", gi + 1))
        w.l(sv("tl_au_pf", "var:%sil" % P))
        w.l("set_variable = { name = tl_au_pt value = { value = var:%sauq subtract = 1 } }" % P)
        w.l(sv("tl_au_pn", "var:%svwi" % P))
        w.l(sv("tl_au_pa", "var:%sani" % P))
        w.c()
      w.o("if")
      w.l("limit = { var:tl_au_pg > 0 }")
      w.l(cv("tl_au_nap", 1))
      w.o("if")
      w.l("limit = { var:tl_au_nap = 1 }")
      for _a, _b in (("tl_au_p1", "tl_au_pg"), ("tl_au_f1", "tl_au_pf"), ("tl_au_t1", "tl_au_pt"), ("tl_au_n1v", "tl_au_pn"), ("tl_au_a1", "tl_au_pa")):
          w.l(sv(_a, "var:" + _b))
      w.c()
      for gi, g in enumerate(AU_GOODS):
        P = "tl_%s_" % g
        w.o("if" if gi == 0 else "else_if")
        w.l("limit = { var:tl_au_pg = %d }" % (gi + 1))
        w.l("remove_variable = %sauq" % P)
        w.l("set_variable = { name = %sauv value = { value = var:tl_wk multiply = 10 add = var:tl_au_pt } }" % P)
        w.o("if")
        w.l("limit = { has_variable = %sauh }" % P)
        w.l("remove_variable = %sauh" % P)
        w.c()
        # S3 3.9.0 live (mode 2): the same game effect as the Apply button, then the card goes stale (as after Apply) until the next weekly check
        # S3 3.16.4 (review 8 Dec 2026): the real level right now (the weekly level check's trigger, level_block) must still be the stored level the
        # card was made for; a hand change since that check is never overwritten (tl AUTOSKIP; the 26-week mark above stays, the next level check sees his change)
        w.l(sv("tl_au_rl", 0))
        for lv in range(7):
            w.o("if")
            w.l("limit = { var:tl_au_pf = %d capital = { sg:%s = { import_tariff_level = %s } } }" % (lv, g, _LVKEY[lv]))
            w.l(sv("tl_au_rl", 1))
            w.c()
        w.o("if")
        w.l("limit = { var:tl_au_md >= 2 var:tl_au_rl = 0 }")
        w.l('debug_log = "tl AUTOSKIP %s %s i from=%s lvl=%s gen=%s k=%s the level was changed by hand since the weekly check"' % (
            D, g, V("tl_au_pf", "|0"), V("tl_au_pt", "|0"), V("tl_scan_run", "|0"), V("tl_au_nap", "|0")))
        w.c()
        w.o("if")
        w.l("limit = { var:tl_au_md >= 2 var:tl_au_rl = 1 }")
        for lv in range(7):
            w.o("if" if lv == 0 else "else_if")
            w.l("limit = { var:tl_au_pt = %d }" % lv)
            w.l("set_import_tariff_level = { goods = g:%s level = %s }" % (g, _LVKEY[lv]))
            w.c()
        w.o("if")
        w.l("limit = { var:%sapi < 100000000000 }" % P)
        w.l("change_variable = { name = %sapi add = 100000000000 }" % P)
        w.c()
        w.l("set_variable = { name = %saua value = { value = var:tl_wk multiply = 1000 add = 100 add = { value = var:tl_au_pf multiply = 10 } add = var:tl_au_pt } }" % P)
        w.l(sv("tl_au_xe", 0))
        w.o("if")
        w.l("limit = { has_variable = %saux }" % P)
        w.l(sv("tl_au_xe", 1))
        w.l(sv("%saue" % P, 1))   # read by the level check: the tracker tags this change au=2 (experiment)
        w.c()
        w.l('debug_log = "tl AUTOAPPLY %s %s i from=%s lvl=%s gen=%s net=%s tre=%s batch=%s k=%s exp=%s lab=%s key=%s sy=%s"' % (
            D, g, V("tl_au_pf", "|0"), V("tl_au_pt", "|0"), V("tl_scan_run", "|0"), V("tl_au_pn", "|2"), V("tl_au_pa", "|2"), V("tl_wk", "|0"), V("tl_au_nap", "|0"), V("tl_au_xe", "|0"), V(P + "vlb", "|0"),
            V(P + "auk", "|2"), V(P + "vsy", "|0")))
        w.c()
        w.c()
      w.l(cv("tl_au_open", 1))
      w.c()   # pg > 0
      w.c()   # open < cap
    # the AUTO line reports the first (best) change of the week
    for _a, _b in (("tl_au_pg", "tl_au_p1"), ("tl_au_pf", "tl_au_f1"), ("tl_au_pt", "tl_au_t1"), ("tl_au_pn", "tl_au_n1v"), ("tl_au_pa", "tl_au_a1")):
        w.l(sv(_a, "var:" + _b))
    w.c()
    w.o("else_if")
    w.l("limit = { var:tl_au_nh > 0 }")
    w.l(sv("tl_au_why", 2))
    w.c()
    w.o("else")
    w.l(sv("tl_au_why", 1))
    w.c()
    w.o("if")
    w.l("limit = { var:tl_au_why > 0 }")
    w.l(sv("tl_au_pg", 0))
    w.l(sv("tl_au_nap", 0))
    w.c()
    for g in AU_GOODS:   # S3 3.14.16: marks not applied this week (cap, pause, mode) go
        w.o("if")
        w.l("limit = { has_variable = tl_%s_auq }" % g)
        w.l("remove_variable = tl_%s_auq" % g)
        w.c()
        w.o("if")   # S3 3.14.19
        w.l("limit = { has_variable = tl_%s_aux }" % g)
        w.l("remove_variable = tl_%s_aux" % g)
        w.c()
    w.l('debug_log = "tl AUTO %s mode=%s gen=%s wk=%s why=%s pick=%s from=%s to=%s net=%s tre=%s best=%s n1=%s nlock=%s nhold=%s open=%s pause=%s mat=%s ks=%s anet=%s na=%s rv=10 napp=%s xf=%s xc=%s nfi=%s cap=%s"' % (
        D, V("tl_au_md", "|0"), V("tl_scan_run", "|0"), V("tl_wk", "|0"), V("tl_au_why", "|0"), V("tl_au_pg", "|0"), V("tl_au_pf", "|0"), V("tl_au_pt", "|0"),
        V("tl_au_pn", "|2"), V("tl_au_pa", "|2"), V("tl_au_bg", "|0"), V("tl_au_n1", "|0"), V("tl_au_nl", "|0"), V("tl_au_nh", "|0"),
        V("tl_au_open", "|0"), V("tl_au_pause", "|0"), V("tl_au_mat", "|2"), V("tl_au_ks", "|0"), V("tl_au_net", "|2"), V("tl_au_na", "|0"), V("tl_au_nap", "|0"), V("tl_au_xf", "|0"), V("tl_au_xc", "|0"), V("tl_au_nfi", "|2"), V("tl_au_cap", "|2")))
    w.c()
    w.c()
    return w.text()


files["common/scripted_effects/tl_effects.txt"] += "\n# ======== S3 3.8.0: automatic changes, rehearsal (tl_fx35) ========\n" + gen_auto()


# ---------------- Stage 2 reserved names (S2 2.1.1) ----------------
# Hot reload does not register NEW scripted-effect names (S2 2.1 self-test: all 13 new tl_ae_* effects were no-ops
# until a restart). Every name a later Stage 2 step may need is declared here once, so steps 2-5 fill bodies in place
# and hot-reload without another restart. Rename = new name = restart: use these names (keep the list, replace a stub
# by defining the real body under the same name and removing it from the RESERVED_* list).
RESERVED_FX = ["tl_adv_run", "tl_adv_pick", "tl_adv_cap", "tl_adv_log", "tl_adv_dir", "tl_adv_good",
               "tl_hub_scan", "tl_hub_row", "tl_hub_best", "tl_des_log", "tl_gsplit", "tl_mute_apply",
               "tl_stale_mark", "tl_settings_apply"] + ["tl_fx%02d" % i for i in range(1, 41)]
RESERVED_SV = ["tl_gvf%02d" % i for i in range(1, 33)] + ["tl_svx%02d" % i for i in range(1, 17)]
RESERVED_TR = ["tl_trx%02d" % i for i in range(1, 21)]
_defined_fx = set(re.findall(r"^(tl_\w+) = \{", files["common/scripted_effects/tl_effects.txt"], re.M))
_defined_sv = set(re.findall(r"^(tl_\w+) = \{", files["common/script_values/tl_values.txt"], re.M))
_defined_tr = set(re.findall(r"^(tl_\w+) = \{", files["common/scripted_triggers/tl_triggers.txt"], re.M))
files["common/scripted_effects/tl_effects.txt"] += (
    "\n# ======== Reserved effect names (stubs; filled by later Stage 2 steps without a restart) ========\n" +
    "".join("%s = {\n}\n" % n for n in RESERVED_FX if n not in _defined_fx))
files["common/script_values/tl_values.txt"] += (
    "\n# ======== Reserved script-value names (stubs; GUI fallback fields per design 3.3 and later steps) ========\n" +
    "".join("%s = {\n\tvalue = 0\n}\n" % n for n in RESERVED_SV if n not in _defined_sv))
files["common/scripted_triggers/tl_triggers.txt"] += (
    "\n# ======== Reserved trigger names (stubs) ========\n" +
    "".join("%s = {\n\talways = no\n}\n" % n for n in RESERVED_TR if n not in _defined_tr))

# ---------------- write ----------------
def finish(rel, text):
    if PROD and rel.endswith((".txt", ".gui")):
        text = "".join(l for l in text.splitlines(True) if "debug_log" not in l)
    return text

# ---------------- S3 3.6.0: decision impact tracker "Your changes" (was the standalone mod Trade Lab Impact, tools/tli_gen.py) ----------------
import tli_gen
assert tli_gen.CODE_LVL == V2_CODE_LVL, "tli_pred decodes Trade Lab card codes: keep tli_gen.CODE_LVL in step with V2_CODE_LVL"
for _rel, _txt in tli_gen.files.items():
    assert _rel not in files, _rel
    files[_rel] = _txt

nvars_note = None
for rel in sorted(files):
    text = finish(rel, files[rel])
    data = (text if (rel in RAW or rel == ".gitignore") else BOM + text).encode("utf-8")
    path = os.path.join(TARGET, rel)
    if ONLY is not None and not rel.startswith(ONLY):
        print("skipped  ", rel)
        continue
    old = open(path, "rb").read() if os.path.exists(path) else None
    if old == data:
        print("unchanged", rel)
        continue
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    print("written  ", rel)

# variable-count report (informational): distinct names written by set_variable/change_variable in effects + scripted guis
_vtxt = files["common/scripted_effects/tl_effects.txt"] + files["common/scripted_guis/tl_sguis.txt"]
_names = set(re.findall(r"(?:set_variable|change_variable) = \{\s*name = (tl_\w+)", _vtxt))
_gp = re.compile(r"^tl_(%s)_" % "|".join(sorted(ALL, key=len, reverse=True)))
_per_good = {}
for _n in _names:
    _m = _gp.match(_n)
    if _m:
        _per_good.setdefault(_m.group(1), set()).add(_n)
_names.add("tl_mute_list")   # S2 2.5: player variable list (add_to_variable_list), counted as one variable
if True:   # S3 3.3.2: the engine's scratch is removed again at the end of every run / call, so it does not count as persistent (S3 3.4.0: both builds)
    _scr = set(V2_SCRATCH) | {"tl_pm_mp", "tl_pm_sp", "tl_pm_p", "tl_pms", "tl_pmv", "tl_pn", "tl_ps1", "tl_ps2", "tl_ps3", "tl_fc_hit", "tl_fc_pl", "tl_fc_vr", "tl_fc_x", "tl_fc_wk", "tl_fc_age",
                              "tl_fc_yc", "tl_fc_Tc", "tl_fc_Imm", "tl_fc_Dn", "tl_fc_t", "tl_fc_id"}
    _nscr = len(_names & _scr)
    _names -= _scr
    print("S3 3.3.2 v2 engine: persistent %d forecast table + %d pass-through rings (one per watched good) = %d at %s watched goods; scratch removed again: %d names" % (
        0 if PROD else len(FT_PERSIST), int(os.environ.get("TL_WATCHED", "32")), (0 if PROD else len(FT_PERSIST)) + int(os.environ.get("TL_WATCHED", "32")), os.environ.get("TL_WATCHED", "32"), _nscr))
    _v2new = sorted(n for n in _names if re.search(r"_(vwi|vbi|vyi|vti|vpm|vwl)$", n)) + [n for n in V2_KEEP if n in _names]
    print("S3 3.4.0 v2 import cards: new persistent names %d (per good vwi/vbi/vyi/vti/vpm/vwl: %d at %s watched, only while the good has a card / a measured pass-through / a low-end Net, S3 3.14.2 added vwl) + globals %s" % (
        len(_v2new), 6 * int(os.environ.get("TL_WATCHED", "32")), os.environ.get("TL_WATCHED", "32"), ", ".join(V2_KEEP)))
_other = len(_names) - sum(len(v) for v in _per_good.values())
_wmax = max(len(v) for v in _per_good.values())
_always = set()
for _g, _v in _per_good.items():
    _always |= {n for n in _v if re.search(r"_(il|el|i_chg|e_chg|imp|exp|pd|ga|ca|sa|G|gso)$", n)}  # G accumulators/publish counted as always-present (upper bound)
_W = int(os.environ.get("TL_WATCHED", "32"))
_NEW_PG = ["pw", "G1", "Gc", "expp", "bpi", "bxi", "bpe", "bxe", "wim", "wex"]
_NEW_TR = [] if PROD else ["bai", "bae"]
_NEW_GL = ["tl_hub%d_%s" % (k, f) for k in range(1, HUBN + 1) for f in ("cap", "capu", "st")] + ["tl_hub_nh", "tl_inc", "tl_bt_gcon", "tl_bt_pcon", "tl_gshare", "tl_split_ok", "tl_gtot", "tl_share_old", "tl_share_raw_old"]
for _s in _NEW_PG + _NEW_TR:
    assert any(("tl_%s_" % _g + _s) in _vtxt for _g in ALL), _s
print("S2 2.2 new variables at %d watched goods: persistent per-good %d x %d = %d + global %d = %d; transient (main build, removed after the DES log) %d x %d = %d; peak %d" % (
    _W, len(_NEW_PG), _W, len(_NEW_PG) * _W, len(_NEW_GL), len(_NEW_PG) * _W + len(_NEW_GL), len(_NEW_TR), _W, len(_NEW_TR) * _W,
    len(_NEW_PG) * _W + len(_NEW_GL) + len(_NEW_TR) * _W))
print("variables: non-good %d, per-good max %d; all-54-watched upper bound %d; estimate with %d watched ~ %d" % (
    _other, _wmax, len(_names), _W, _other + len(_always) + _W * (_wmax - len(_always) // len(ALL))))
# H07 (S3 3.12.0): the impact tracker's tli_ names live on the same player country but were not counted above.
# Mature save = NS slots and NH history rows fully populated, every optional per-good name present (G ms mt nl ga ca: upper bound).
_ivt = _vtxt + "".join(files.get(_k, "") for _k in ("common/scripted_effects/tli_effects.txt", "common/scripted_guis/tli_sguis.txt"))
_inames = set(re.findall(r"(?:set_variable|change_variable) = \{\s*name = (tli_\w+)", _ivt))
_inames -= {"tli_not_owner", "tli_scan_due", "tli_scan_go", "tli_scan_rearm"}   # removed again in the same run
_inames = {n for n in _inames if not re.match(r"tli_m\d+_", n)}   # S3 3.16.0: the one-time migration's temporary rows (removed in the same run)
_i_slot = {n for n in _inames if re.match(r"tli_s\d+_", n)}
_i_hist = {n for n in _inames if re.match(r"tli_h\d+_", n)}
_i_good = {n for n in _inames if re.match(r"tli_(%s)_" % "|".join(sorted(ALL, key=len, reverse=True)), n)}
_i_core = {n for n in _i_good if not re.search(r"_(G|ms|mt|nl|ga|ca)$", n)}
_i_est = _other + len(_always) + _W * (_wmax - len(_always) // len(ALL))
print("tracker tli_: %d names = slots %d (%d x %d) + history %d (%d x %d) + per good %d (core %d + optional G/ms/mt/nl/ga/ca %d) + other %d" % (
    len(_inames), len(_i_slot), tli_gen.NS, len(tli_gen.SLOTF), len(_i_hist), tli_gen.NH, len(tli_gen.HISTF), len(_i_good), len(_i_core),
    len(_i_good) - len(_i_core), len(_inames) - len(_i_slot) - len(_i_hist) - len(_i_good)))
print("persistent variables per player country, mature save (upper bound): tl_ %d + tli_ %d = %d%s" % (
    _i_est, len(_inames), _i_est + len(_inames), "   (prod build: no forecast table)" if PROD else ""))
