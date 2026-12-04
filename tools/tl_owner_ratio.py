#!/usr/bin/env python3
"""One-off: in the Ukraine (non-owner) segment of tl_capture.log, compute tx / (bridged own-state rate x base x volume)
for every nonzero-tx scan and tabulate the ratios by side/sign. Usage: python tl_owner_ratio.py [capture] [game]"""
import re, sys, os, collections
CAP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser("~"), "OneDrive", "Documents",
      "Paradox Interactive", "Victoria 3", "logs", "tl_capture.log")
GAME = sys.argv[2] if len(sys.argv) > 2 else r"C:\Program Files (x86)\Steam\steamapps\common\Victoria 3\game"
base, cur = {}, None
for l in open(os.path.join(GAME, "common", "goods", "00_goods.txt"), encoding="utf-8-sig"):
    m = re.match(r"^([a-z_]+) = \{", l); cur = m.group(1) if m else cur
    m = re.match(r"^\s*cost = ([\d.]+)", l)
    if m and cur: base[cur] = float(m.group(1))
seg, seen, out = None, set(), collections.Counter()
ex = {}
for l in open(CAP, encoding="utf-8", errors="replace"):
    if l in seen: continue
    seen.add(l)
    m = re.search(r": tl (\w+) (.*)$", l.rstrip())
    if not m: continue
    tag, rest = m.groups()
    if tag == "BOOT": seg = rest
    if tag != "SCANROW" or not seg or not seg.startswith("December 13, 1935"): continue
    g = rest.split()[3]; d = dict(re.findall(r"(\w+)=(-?[\d.]+)", rest)); d = {k: float(v) for k, v in d.items()}
    if abs(d.get("tx", 0)) < 0.5 or g not in base: continue
    for side, r, v in (("imp", d.get("bir", 0), d.get("bim", 0)), ("exp", d.get("ber", 0), d.get("bex", 0))):
        if r and v:
            ratio = round(d["tx"] / (r * base[g] * v), 3)
            key = (side, "tariff" if r > 0 else "subv", r, ratio)
            out[key] += 1; ex.setdefault(key, g)
for k, n in sorted(out.items()):
    print("%s %-6s own_rate=%+.4f ratio=%s  n=%d  e.g. %s" % (k[0], k[1], k[2], k[3], n, ex[k]))
