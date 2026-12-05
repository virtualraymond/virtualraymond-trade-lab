#!/usr/bin/env python3
"""Trade Lab world model: replays the game's trade math on tl_capture.log and reports the error of every step.

Each step is one equation of the model in the plan doc, section 11. A step counts as KNOWN only when its replay
error is at rounding level. Sources (Victoria 3 1.15.3 game files):
  S1 market price   common/defines/00_defines.txt PRICE_RANGE=0.75, BUY_SELL_DIFF_AT_MAX_FACTOR=2
  S2 world price    PRICE_RANGE, MONOPOLY_PRICE_IMPACT=0.2 (00_defines.txt:717)
  S3 hub prices     TRADE_CENTER_ADVANTAGE_PRICE_MULTIPLIER=0.25 (00_defines.txt:464)
  S4 trader revenue tariffs and subventions are a share of the BASE price
  S7 bookkeeping    hub volumes are whole lots of traded_quantity (common/goods)
Usage: python tl_world_model.py [path to tl_capture.log]
"""
import collections, glob, os, re, sys

PRICE_RANGE = 0.75
MONOPOLY = 0.2
ADV_MULT = 0.25
GAME = r"C:/Program Files (x86)/Steam/steamapps/common/Victoria 3/game"
LOG = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs/tl_capture.log")


def goods_table():
    cost, tq = {}, {}
    for f in glob.glob(GAME + "/common/goods/*.txt"):
        t = open(f, encoding="utf-8-sig").read()
        for m in re.finditer(r"^(\w+)\s*=\s*\{(.*?)^\}", t, re.S | re.M):
            c = re.search(r"\bcost\s*=\s*([\d.]+)", m.group(2))
            q = re.search(r"traded_quantity\s*=\s*([\d.]+)", m.group(2))
            if c:
                cost[m.group(1)] = float(c.group(1))
                tq[m.group(1)] = float(q.group(1)) if q else 10.0
    return cost, tq


def clamp(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def market_offset(buy, sell):
    return PRICE_RANGE * clamp((buy - sell) / min(buy, sell))


def world_price(base, imports, exports, top_share):
    return base * (1 + PRICE_RANGE * clamp((imports - exports) / min(imports, exports))) * (1 + MONOPOLY * top_share)


def hub_import_price(pw, adv):
    return pw / (1 + ADV_MULT * adv)


def hub_export_price(pw, adv):
    return pw * (1 + ADV_MULT * adv)


def trader_revenue(direction, local, hub_price, rate, base):
    return (local - hub_price if direction == "i" else hub_price - local) - rate * base


# ---------------------------------------------------------------------------------------------------------------
# Weekly trade step and import forecast, written from the game files (plan doc section 12, rules E1-E9).
#   E1 profit per capacity D = (price difference + subvention - tariff) * traded quantity   (tooltip STATE_IMPORT_EXPORT_GOOD_TOOLTIP)
#   E5 grow only if D >= 50, shrink if D < 25                                               (00_ai.txt:1118-1119)
#   E6 no shrink for 8 weeks after an increase                                              (00_ai.txt:1117)
#   E7 hub full: a new lot needs D >= 2 * D of the trade it replaces                        (00_ai.txt:1116)
#   E9 at most "weekly trades" successful changes a week, one per Trade Center level        (PM file:361, 00_ai.txt:1136)
# The game picks goods with a random factor (00_ai.txt:1115), so volume is forecast as a range [0, ceiling].
GROW, KEEP, STICKY, NO_SHRINK_WEEKS = 50.0, 25.0, 2.0, 8


def lot_slope(base, tq, buy, sell, wim, wex, top_share, adv):
    """Fall in import revenue per unit when one more lot (tq units) is imported: home price falls (A1), import price rises (A4, A6)."""
    home = base * (market_offset(buy, sell + tq) - market_offset(buy, sell))
    pw0 = world_price(base, wim, wex, top_share)
    pw1 = world_price(base, wim + tq, wex, top_share)
    return -(home) + (hub_import_price(pw1, adv) - hub_import_price(pw0, adv))


def import_ceiling(rev_new, tq, slope, free_cap, weakest_d, weekly_trades, weeks, rate=0.0):
    """Most lots an import can gain in `weeks`. Returns (lots, reason).
    rate is signed (tariff +, subvention -). Rule E2 (00_ai.txt:1127,1129): desire +100 * subvention, -25 * tariff."""
    bonus = 100.0 * max(-rate, 0.0) - 25.0 * max(rate, 0.0)
    d = rev_new * tq + bonus
    if d < GROW:
        return 0, "desirability %.0f is under 50" % d
    room = int((rev_new - (GROW - bonus) / tq) / slope) + 1 if slope > 0 else 10 ** 6
    speed = int(weekly_trades * weeks)
    if free_cap >= 1:
        lots = min(room, int(free_cap), speed)
        return lots, "room %d, free capacity %d, speed %d" % (room, free_cap, speed)
    if weakest_d is None or d < STICKY * max(weakest_d, 0.0):
        return 0, "hub full and profit %.0f is under twice the weakest trade (%.0f)" % (d, weakest_d or 0)
    lots = min(room, speed)
    return lots, "hub full, swaps allowed: room %d, speed %d" % (room, speed)


class Stat:
    def __init__(self, name, tol):
        self.name, self.tol, self.e = name, tol, []

    def add(self, err):
        self.e.append(abs(err))

    def line(self):
        if not self.e:
            return "%-34s no data" % self.name
        e = sorted(self.e)
        q = lambda p: e[int(p * (len(e) - 1))]
        ok = sum(x <= self.tol for x in e)
        return "%-34s n=%6d  within %.3g: %5.1f%%  median %.4f  p90 %.4f  p99 %.4f  max %.3f" % (
            self.name, len(e), self.tol, 100.0 * ok / len(e), q(.5), q(.9), q(.99), e[-1])


def kv(s):
    return {k: float(v) for k, v in re.findall(r"(\w+)=(-?\d[\d.]*)", s)}


def main(path):
    cost, tq = goods_table()
    s1 = Stat("S1 market price offset", 0.01)
    s2 = Stat("S2 world price / base", 0.02)
    s3 = Stat("S3 hub import/export price / base", 0.002)
    s4 = Stat("S4 trader revenue / base", 0.002)
    s7 = Stat("S7 volume is whole lots", 0.01)
    world, top = {}, collections.defaultdict(lambda: [0.0, 0.0])
    names = {g.replace("_", " "): g for g in cost}
    for raw in open(path, encoding="utf-8", errors="replace"):
        i = raw.find(": tl ")
        if i < 0:
            continue
        ln = raw[i + 5:]
        tag = ln.split(" ", 1)[0]
        if tag == "ROW":
            m = re.match(r"ROW \w+ \d+, \d+ (\w+) ", ln)
            k = kv(ln)
            if m and "pd" in k and min(k.get("bo", 0), k.get("so", 0)) >= 100:
                s1.add(market_offset(k["bo"], k["so"]) - k["pd"])
        elif tag == "WMKT":
            m = re.match(r"WMKT (\w+ \d+, \d+) (.+?) imp=", ln)
            if m:
                parts = m.group(2).lower().split(" ")
                g = next((names[" ".join(parts[:n])] for n in (3, 2, 1) if " ".join(parts[:n]) in names), None)
                k = kv(ln)
                if g:
                    t = top[(m.group(1), g)]
                    t[0] += k.get("exp", 0)
                    t[1] = max(t[1], k.get("exp", 0))
        elif tag == "WORLD":
            m = re.match(r"WORLD (\w+ \d+, \d+) (\w+) ", ln)
            if m:
                world[(m.group(1), m.group(2))] = kv(ln)
        elif tag == "DES":
            m = re.match(r"DES (\w+ \d+, \d+) (\w+) ([ie]) hub=(.*?) rev=", ln)
            if not m:
                continue
            k = kv(ln[m.end() - 4:])
            g, d = m.group(2), m.group(3)
            base = k.get("p0") or cost.get(g)
            hp = k.get("pin" if d == "i" else "pout")
            if not base or hp is None:
                continue
            if k.get("pw", 0) > 0 and "adv" in k:
                f = hub_import_price if d == "i" else hub_export_price
                s3.add((f(k["pw"], k["adv"]) - hp) / base)
            if "p" in k and "r" in k and "rev" in k:
                s4.add((trader_revenue(d, k["p"], hp, k["r"], base) - k["rev"]) / base)
            if k.get("tq", 0) > 0 and "vol" in k:
                lots = k["vol"] / k["tq"]
                s7.add(lots - round(lots))
    for (d, g), w in world.items():
        t = top.get((d, g))
        if g in cost and t and t[0] > 0 and min(w.get("wim", 0), w.get("wex", 0)) > 0:
            s2.add(world_price(cost[g], w["wim"], w["wex"], min(1.0, t[1] / w["wex"])) / cost[g] - w["wp"] / cost[g])
    print("Trade Lab world model replay on", path)
    for s in (s1, s2, s3, s4, s7):
        print(" ", s.line())
    print("Open (not replayed yet): S5 desirability terms beyond revenue, S6 order of weekly adjustments, S8 economy reaction.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else LOG)
