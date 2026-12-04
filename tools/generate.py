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

BUILD = "S1 1.2 13:23"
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

def gread(rel):
    return open(os.path.join(GAME, rel), encoding="utf-8-sig").read()

def goods_keys():
    return re.findall(r"^([a-z_]+) = \{", gread("common/goods/00_goods.txt"), re.M)

ALL = goods_keys()
assert len(ALL) == 54, len(ALL)

def V(name, fmt="|2"):
    """loc-style variable read usable in debug_log (probe-proven)."""
    return "[THIS.GetCountry.MakeScope.Var('%s').GetValue%s]" % (name, fmt)

def sv(name, value):
    return "set_variable = { name = %s value = %s }" % (name, value)

def cv(name, add):
    return "change_variable = { name = %s add = %s }" % (name, add)

class Out:
    def __init__(self):
        self.s = []
        self.d = 0
    def l(self, t):
        self.s.append("\t" * self.d + t)
    def o(self, t):
        self.l(t + " = {")
        self.d += 1
    def c(self):
        self.d -= 1
        self.l("}")
    def text(self):
        assert self.d == 0, self.d
        return "\n".join(self.s) + "\n"

files = {}
RAW = {".metadata/metadata.json"}  # written without BOM

# ---------------- metadata ----------------
files[".metadata/metadata.json"] = json.dumps({
    "name": "Trade Lab", "id": "raymond.trade_lab", "version": "1.0.0",
    "supported_game_version": "1.15.*",
    "short_description": "Tariff/subvention observatory (read-only)",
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
    "".join("tl_v_%s = {\n\tvalue = 0\n\tscope:tl_mg = { add = %s }\n}\n" % (k, t) for k, t in VALS))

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
    w.l(sv(chg, "var:tl_wk"))
    w.c()
    w.l(sv(var, "var:tl_lv"))

def gen_week():
    """returns (effect text, set of names always set, names set per good, names set only when watched, level-change names)"""
    w = Out()
    w.l(table_comment().rstrip("\n"))
    w.o("tl_week")
    w.o("if")
    w.l("limit = { is_player = yes }")
    for v in ("tl_wk", "tl_scan_gen"):
        w.o("if")
        w.l("limit = { NOT = { has_variable = %s } }" % v)
        w.l(sv(v, 0))
        w.c()
    w.l(cv("tl_wk", 1))
    for v in ("tl_e_lvl", "tl_e_nomg", "tl_wn"):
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
    for i, lw in enumerate(LAWS):
        w.o("if" if i == 0 else "else_if")
        w.l("limit = { has_law_or_variant = law_type:%s }" % lw)
        w.l(sv("tl_law", i))
        w.l(sv("tl_rate_ok", 1))
        for var, key in (("tl_bti", "state_tariff_import_add"), ("tl_bte", "state_tariff_export_add"),
                         ("tl_bsi", "state_subvention_import_add"), ("tl_bse", "state_subvention_export_add")):
            w.l(sv(var, fnum(lawrate(lw, key))))
        w.c()
    w.o("else")
    w.l(sv("tl_law", 6))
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
    w.l("clear_global_variable_list = tl_watch")
    w.l("clear_variable_list = tl_watch_p")
    common_names, watched_names = [], []
    for g in ALL:
        cm, wt = good_block(w, g)
        common_names.append(cm)
        watched_names.append(wt)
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
    # ---- WEEK line (age = weeks since the last completed scan, -1 = none yet) ----
    w.l(sv("tl_age", -1))
    w.o("if")
    w.l("limit = { has_variable = tl_scan_done_wk }")
    w.l(sv("tl_age", "var:tl_wk"))
    w.l("change_variable = { name = tl_age subtract = var:tl_scan_done_wk }")
    w.c()
    w.o("if")
    w.l("limit = { has_variable = tl_not_owner }")
    w.l('debug_log = "tl WEEK %s %s wk=%s law=%s owner=no watched=%s age=%s"' % (D, BUILD, V("tl_wk", "|0"), V("tl_law", "|0"), V("tl_wn", "|0"), V("tl_age", "|0")))
    w.c()
    w.o("else")
    w.l('debug_log = "tl WEEK %s %s wk=%s law=%s owner=yes watched=%s age=%s"' % (D, BUILD, V("tl_wk", "|0"), V("tl_law", "|0"), V("tl_wn", "|0"), V("tl_age", "|0")))
    w.c()
    w.c()  # if is_player
    w.c()  # tl_week
    return w.text(), common_names, watched_names

def ring_names(g, k):
    return ["tl_%s_%s_r%d" % (g, k, i) for i in range(4)]

def good_block(w, g):
    """per-good sampling; returns (names set for every sampled good, names set only if watched)"""
    P = "tl_%s_" % g
    common = [P + "imp", P + "exp", P + "pd"]
    watched = [P + x for x in ("bo", "so", "cons", "prod", "sh", "rn", "ir", "er", "imp_m", "pd_m")]
    for k in ("imp", "pd"):  # export rings/mean dropped in step 3 (variable budget)
        watched += ring_names(g, k)
    w.l("# ---- %s" % g)
    w.o("if")
    w.l("limit = { scope:tl_m = { exists = mg:%s } }" % g)
    w.l("scope:tl_m = { mg:%s = { save_scope_as = tl_mg } }" % g)
    w.l(sv(P + "imp", "tl_v_imports"))
    w.l(sv(P + "exp", "tl_v_exports"))
    w.l(sv(P + "pd", "tl_v_pricier"))
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("scope:tl_mg = { tl_is_gov_good = yes }")
    w.l("AND = { has_variable = %sG var:%sG > 0 }" % (P, P))
    w.l("is_target_in_global_variable_list = { name = tl_pinned target = g:%s }" % g)
    w.c()
    w.c()
    w.l("add_to_global_variable_list = { name = tl_watch target = g:%s }" % g)
    w.l("add_to_variable_list = { name = tl_watch_p target = g:%s }" % g)
    w.l(cv("tl_wn", 1))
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
    row = ("tl ROW %s %s il=%s el=%s ir=%s er=%s imp=%s imp_m=%s exp=%s pd=%s pd_m=%s bo=%s so=%s cons=%s prod=%s sh=%s rn=%s mp=%s tx=%s bir=%s ber=%s rchk=%s G=%s gso=%s" % (
        D, g, V(P + "il", "|0"), V(P + "el", "|0"), V(P + "ir", "|3"), V(P + "er", "|3"),
        V(P + "imp", "|0"), V(P + "imp_m", "|0"), V(P + "exp", "|0"),
        V(P + "pd", "|3"), V(P + "pd_m", "|3"), V(P + "bo", "|0"), V(P + "so", "|0"),
        V(P + "cons", "|0"), V(P + "prod", "|0"), V(P + "sh", "|3"), V(P + "rn", "|0"),
        V("tl_r_mp", "|3"), V("tl_r_tx", "|3"), V("tl_r_bir", "|4"), V("tl_r_ber", "|4"), V("tl_rchk", "|0"), V("tl_r_g", "|2"), V("tl_r_gso", "|2")))
    w.l('debug_log = "%s"' % row)
    w.c()  # if watched
    w.o("else")
    w.o("if")
    w.l("limit = { has_variable = %srn }" % P)
    w.l(sv(P + "rn", 0))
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
    week_text + "\n" + boot_effect())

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

def _begin(w):
    w.o("if")
    w.l("limit = { has_variable = tl_scan_due }")
    w.o("if")
    w.o("limit")
    w.o("OR")
    w.l("NOT = { has_variable = tl_scan_run }")
    w.l("var:tl_scan_run != var:tl_scan_due")
    w.c()
    w.c()
    w.l(sv("tl_scan_run", "var:tl_scan_due"))
    w.l(sv("tl_scan_starts", 0))
    w.l(sv("tl_scan_items", 0))
    w.l(sv("tl_scan_gstarts", 0))
    for v in ("tl_rec1", "tl_rec2", "tl_rec3"):
        w.l(sv(v, 0))
    for g in ALL:  # G accumulators: removed (not zeroed) to save variable slots
        for a in ("ga", "ca", "sa"):
            w.o("if")
            w.l("limit = { has_variable = tl_%s_%s }" % (g, a))
            w.l("remove_variable = tl_%s_%s" % (g, a))
            w.c()
    w.c()
    # G widgets are gated on tl_scan_go, so every tl_g_add runs after this reset (race-free by construction)
    w.l(sv("tl_scan_go", "var:tl_scan_run"))
    w.l(cv("tl_scan_starts", 1))
    w.l('debug_log = "tl SCANBEGIN %s gen=%s starts=%s"' % (D, V("tl_scan_run", "|0"), V("tl_scan_starts", "|0")))
    w.c()

def _bridge_good(w):
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        w.l(sv(P + "mp", "scope:mp"))
        w.l(sv(P + "tx", "scope:tx"))
        w.l(sv(P + "bsh", "scope:bsh"))
        for nm, pre in (("vi", "v"), ("ve", "e")):
            w.l(sv(P + nm, "scope:%s0" % pre))
            for i in range(1, 7):
                w.l("change_variable = { name = %s%s add = { value = scope:%s%d multiply = %d } }" % (P, nm, pre, i, 2 ** i))
        w.l('debug_log = "tl SCANROW %s %s mp=%s bim=[SCOPE.GetValue(\'bim\')|3] bex=[SCOPE.GetValue(\'bex\')|3] tx=%s bsh=%s bir=%s ber=%s vi=%s ve=%s"' % (
            D, g, V(P + "mp", "|3"), V(P + "tx", "|3"), V(P + "bsh", "|3"), V(P + "bir", "|4"), V(P + "ber", "|4"),
            V(P + "vi", "|0"), V(P + "ve", "|0")))
        w.c()

def _srates(w):
    for g in ALL:
        P = "tl_%s_" % g
        w.o("if")
        w.l("limit = { scope:g = g:%s }" % g)
        for nm, t, sub in (("bir", "sit", "sis"), ("ber", "set", "ses")):
            w.l(sv(P + nm, "scope:%s" % t))
            w.l("change_variable = { name = %s%s add = { value = scope:%s multiply = -1 } }" % (P, nm, sub))
        w.c()

def _totals(w):
    w.l(sv("tl_cap", "scope:cap"))
    w.l(sv("tl_capu", "scope:capu"))
    w.l(sv("tl_bt_gov", "scope:gov"))
    w.l(sv("tl_bt_mil", "scope:mil"))
    w.l(sv("tl_bt_con", "scope:con"))
    w.l("# tl_bt_gcon omitted: GetGovernmentConstructionGoodsExpenses has no hit in game gui/localization (only GetConstructionGoodsExpenses)")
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

BGMAP = building_groups_map()
CLASS1 = sorted(b for b, (g, f) in BGMAP.items() if g in CLASS1_GROUPS)
for _b in ("building_government_administration", "building_university", "building_army_logistics_center",
           "building_naval_fortification", "building_naval_logistics_center"):
    assert _b in CLASS1, _b
assert "building_skyscraper" not in CLASS1 and "building_construction_sector" in BGMAP

def class_comment():
    c = ["# Building classes (generated from GAME common/buildings/*.txt building_group; mapping):",
         "#   class 1 (treasury: government/military) groups: " + ", ".join(CLASS1_GROUPS)]
    for b in CLASS1:
        c.append("#     %-40s %s (%s)" % (b, BGMAP[b][0], BGMAP[b][1]))
    c.append("#   class 2 (construction): " + ", ".join(CLASS2_TYPES) + " (%s)" % BGMAP["building_construction_sector"][0])
    c.append("#   class 3: everything else (railway, port, power plant, canal, skyscraper, trade center, monuments, ...)")
    return "\n".join(c) + "\n"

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
        # GROW line for watched goods with any G contribution; q = 2 when the number is reliable
        w.o("if")
        w.o("limit")
        w.l("is_target_in_global_variable_list = { name = tl_watch target = g:%s }" % g)
        w.o("OR")
        w.l("var:tl_pg > 0")
        w.l("var:tl_ps > 0")
        w.c()
        w.c()
        w.l(sv("tl_q", 1))
        w.o("if")
        w.o("limit")
        w.l("has_variable = %sga" % P)
        w.l("NOT = { has_variable = %sca }" % P)
        w.l("NOT = { has_variable = %ssa }" % P)
        w.c()
        w.l(sv("tl_q", 2))
        w.c()
        w.o("else_if")
        w.l("limit = { has_variable = %sca var:tl_share_raw > 0 var:tl_share_raw <= 1 }" % P)
        w.l(sv("tl_q", 2))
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
        w.c()
    w.c()
    w.o("else")
    w.l('debug_log = "tl REC %s gen=%s gstarts=0 items=%s (G scan did not run; G not published)"' % (D, V("tl_scan_run", "|0"), V("tl_scan_items", "|0")))
    w.c()

def _end(w):
    w.o("if")
    w.o("limit")
    w.l("has_variable = tl_scan_due")
    w.l("has_variable = tl_scan_run")
    w.l("var:tl_scan_run = var:tl_scan_due")
    w.c()
    _publish(w)
    w.o("if")
    w.l("limit = { has_variable = tl_scan_go }")
    w.l("remove_variable = tl_scan_go")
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
    w.o("if")
    w.l("limit = { has_variable = tl_scan_go }")
    w.l("remove_variable = tl_scan_go")
    w.c()
    w.l("remove_variable = tl_scan_due")
    w.l(sv("tl_scan_rearm", 1))
    w.c()

def _rearm(w):
    w.o("if")
    w.l("limit = { has_variable = tl_scan_rearm }")
    w.l("remove_variable = tl_scan_rearm")
    w.l(sv("tl_scan_due", "var:tl_scan_gen"))
    w.l('debug_log = "tl SCANREARM %s gen=%s"' % (D, V("tl_scan_gen", "|0")))
    w.c()

s += "\n# ---- step 2 scanner ----\n"
for _n, _f in (("tl_scan_begin", _begin), ("tl_bridge_good", _bridge_good), ("tl_bridge_srates", _srates),
               ("tl_bridge_totals", _totals), ("tl_scan_gstart", _gstart), ("tl_g_add", _g_add),
               ("tl_scan_end", _end), ("tl_scan_rearm", _rearm)):
    s += "\n" + sgui(_n, _f)
s = s.replace("\n# ---- step 2 scanner ----\n", "\n# ---- step 2/3 scanner ----\n" + class_comment(), 1)
SGUI_NAMES = ["tl_scan_begin", "tl_bridge_good", "tl_bridge_srates", "tl_bridge_totals", "tl_scan_gstart", "tl_g_add", "tl_scan_end", "tl_scan_rearm"]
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
    ".AddScope('bim', MakeScopeValue(Goods.GetMarketImports))"
    ".AddScope('bex', MakeScopeValue(Goods.GetMarketExports))"
    ".AddScope('tx', MakeScopeValue(Goods.GetMarketTariffsSubventionsBalance))"
    ".AddScope('bsh', MakeScopeValue(Goods.GetShortageRatioInMarket))"
    + _valid_scopes("v", "Import") + _valid_scopes("e", "Export") + ".End")
srates_call = _ex("tl_bridge_srates", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('sit', MakeScopeValue(Goods.GetStateImportTariffRate))"
    ".AddScope('sis', MakeScopeValue(Goods.GetStateImportSubventionRate))"
    ".AddScope('set', MakeScopeValue(Goods.GetStateExportTariffRate))"
    ".AddScope('ses', MakeScopeValue(Goods.GetStateExportSubventionRate)).End")
totals_call = _ex("tl_bridge_totals", _ROOT +
    ".AddScope('cap', MakeScopeValue(IntToFixedPoint(GetPlayer.GetMarket.GetTradeCapacity)))"
    ".AddScope('capu', MakeScopeValue(IntToFixedPoint(GetPlayer.GetMarket.GetTradeCapacityUsage)))"
    ".AddScope('gov', MakeScopeValue(GetPlayer.GetGovernmentGoodsExpenses))"
    ".AddScope('mil', MakeScopeValue(GetPlayer.GetMilitaryGoodsExpenses))"
    ".AddScope('con', MakeScopeValue(GetPlayer.GetConstructionGoodsExpenses)).End")
GO = "GetPlayer.MakeScope.Var('tl_scan_go').IsSet"
gstart_call = _ex("tl_scan_gstart", _ROOT + ".End")
gadd_call = _ex("tl_g_add", _ROOT + ".AddScope('g', Goods.MakeScope)"
    ".AddScope('v', MakeScopeValue(Building.GetConsumption(Goods.Self)))"
    ".AddScope('b', Building.MakeScope).End")
HUD_CALLS = [begin_call, end_call, rearm_call, bridge_call, srates_call, totals_call, gstart_call, gadd_call]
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
					}}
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

		# ---- scan close: 0.1 s after tl_scan_go appears, gated like the G scanner (SCSAB zwfit_scan_close pattern) ----
		flowcontainer = {{
			datamodel = "{_sel("And(" + SCAN + ", " + GO + ")")}"
			item = {{
				widget = {{
					size = {{ 1 1 }}
					alpha = 0
					state = {{
						name = tl_scan_close
						trigger_on_create = yes
						duration = 0.1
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
"""
files["gui/0000_tl_hud.gui"] = (
    "# Trade Lab HUD hook: vanilla tick_of_day_icon (gui/timemanip.gui:77-104, 1.15.3) + boot worker + step-2 scanner workers.\n"
    "types tl_hud_types\n{\n" + "\n".join(tick_body) + "\n" + workers + "\t}\n}\n")

# ---------------- level bar gui ----------------
bp = gread("gui/budget_panel.gui").splitlines()
SPAN_FIRST, SPAN_LAST = 1739, 2029
span = bp[SPAN_FIRST - 1:SPAN_LAST]
assert "SET LEVEL BAR (export" in span[0] and span[-1] == "\t}", (span[0], span[-1])
assert any(l.startswith("\ttype set_level_bar_export_tariffs") for l in span)
assert any(l.startswith("\ttype set_level_bar_import_tariffs") for l in span)
out = list(span)
out[-1:] = ["",
            "\t\t### TL build stamp (proves this override loaded)",
            "\t\ttextbox = {",
            "\t\t\traw_text = \"TL %s\"" % BUILD,
            "\t\t\tsize = { 44 12 }",
            "\t\t\talwaystransparent = yes",
            "\t\t\tusing = fontsize_xsmall",
            "\t\t}",
            "\t}"]
files["gui/000_tl_level_bar.gui"] = (
    "# Trade Lab: verbatim copy of vanilla set_level_bar_export/import_tariffs (gui/budget_panel.gui lines 1739-2029, 1.15.3)\n"
    "# plus a build stamp (fontsize_xsmall: gui/shared/defaults.gui:45). First-loaded wins, this file sorts early.\n"
    "types tl_level_bar_types\n{\n" + "\n".join(out) + "\n}\n")

# ---------------- journal widget ----------------
def GV(name):
    return "[JournalEntry.GetCountry.MakeScope.Var('%s').GetValue|0]" % name
files["gui/tl_widgets.gui"] = """# Trade Lab scorecard widget (shape: gui/journal_entry_widgets/rlit_widgets.gui:1-70; var read pattern: ep2_japan_widgets.gui:255-273)
@tl_widget_width = 504

types tl_widget_types
{
	type tl_row = widget {
		size = { @tl_widget_width 20 }
		block "row_visible" {}

		textbox = {
			size = { 100%% 100%% }
			align = nobaseline
			fontsize = 14
			block "row_text" {}
		}
	}
}

flowcontainer = {
	name = "tl_scorecard"
	direction = vertical
	parentanchor = hcenter
	visible = "[JournalEntry.GetCountry.IsValid]"
	spacing = 2
	margin = { 0 5 }

	divider_clean = {}

	tl_row = {
		blockoverride "row_text" {
			raw_text = "Trade Lab %(build)s"
		}
	}
	tl_row = {
		blockoverride "row_text" {
			raw_text = "Law index: %(law)s    Watched goods: %(wn)s    Week: %(wk)s"
		}
	}
	tl_row = {
		blockoverride "row_visible" {
			visible = "[JournalEntry.GetCountry.MakeScope.Var('tl_not_owner').IsSet]"
		}
		blockoverride "row_text" {
			raw_text = "Not market owner"
		}
	}
}
""" % {"build": BUILD, "law": GV("tl_law"), "wn": GV("tl_wn"), "wk": GV("tl_wk")}

# ---------------- localization ----------------
files["localization/english/tl_l_english.yml"] = (
    "l_english:\n"
    " je_tl_lab:0 \"Trade Lab\"\n"
    " je_tl_lab_reason:0 \"Read-only tariff and subvention observatory. Logs weekly levels and market samples; no gameplay effect. Build %s.\"\n" % BUILD)

# ---------------- repo docs ----------------
files["README.md"] = """# Trade Lab
Victoria 3 (1.15.3) tariff/subvention observatory mod (read-only so far). Adds a pinned journal entry whose weekly pulse
samples the player's market and tariff levels and writes `tl ` lines to `debug.log`.
Install: add the folder (Documents/Paradox Interactive/Victoria 3/mod/trade_lab) to a playset. Load after SCSAB, GORA UI+ and
Smart Treaties (metadata load_after). Disable the Stage-0 probe mod (`trade_lab_probe`): it shares gui file names.
Files: `.metadata/metadata.json`, `common/journal_entries/tl_journal.txt`, `common/script_values/tl_values.txt`,
`common/scripted_triggers/tl_triggers.txt`, `common/scripted_effects/tl_effects.txt`, `common/scripted_guis/tl_sguis.txt`,
`gui/0000_tl_hud.gui`, `gui/000_tl_level_bar.gui`, `gui/tl_widgets.gui`, `localization/english/tl_l_english.yml`.
Everything is generated by `python tools\\generate.py`; analyze logs with `python tools\\tl_analyze.py [logs_dir]`.
Build: %s
""" % BUILD

files["CLAUDE.md"] = """# Trade Lab repo rules
- The mod folder is hot-reloaded in place by the game: edit files in place, never checkout/switch/reset/stash/restore/merge/pull in the live folder, never delete files in it.
- All mod files are generated by `tools/generate.py` (only hand-written source besides `tools/tl_analyze.py`). Edit the generator, rerun it, never edit generated files by hand.
- Generator CLI: `python tools\\generate.py [--target DIR] [--prod] [--game GAMEDIR] [--only PREFIX]`. Writes only changed files.
- Commit after every change and `git push origin main prod`.
- prod = `--prod` build (no debug-log lines) generated into the `trade_lab_prod` git worktree (branch prod, outside mod/): `python tools\\generate.py --target <PRODWT> --prod`, commit there, push.
- Never modify trade_lab_probe, scsab_foreign_test, automatic_supporting_infrastructure or the game folder.
- Every game-script name used must be proven in game (probe) or have a grep hit in the game files.
- Build stamp: BUILD in generate.py = "S1 1.0 HH:MM" (Pacific time), shown in the JE widget and the level-bar stamp.
"""

files[".gitignore"] = "__pycache__/\n*.pyc\n"

# ---------------- write ----------------
def finish(rel, text):
    if PROD and rel.endswith((".txt", ".gui")):
        text = "".join(l for l in text.splitlines(True) if "debug_log" not in l)
    return text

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
_other = len(_names) - sum(len(v) for v in _per_good.values())
_wmax = max(len(v) for v in _per_good.values())
_always = set()
for _g, _v in _per_good.items():
    _always |= {n for n in _v if re.search(r"_(il|el|i_chg|e_chg|imp|exp|pd|ga|ca|sa|G|gso)$", n)}  # G accumulators/publish counted as always-present (upper bound)
_W = int(os.environ.get("TL_WATCHED", "32"))
print("variables: non-good %d, per-good max %d; all-54-watched upper bound %d; estimate with %d watched ~ %d" % (
    _other, _wmax, len(_names), _W, _other + len(_always) + _W * (_wmax - len(_always) // len(ALL))))
