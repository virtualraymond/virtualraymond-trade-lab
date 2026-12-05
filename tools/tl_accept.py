#!/usr/bin/env python3
"""Stage 1 acceptance summary per country segment (segments split at BOOT lines) from logs/tl_capture.log.
Checks: rate (ROW rchk, owner segments only; -1 = not comparable is excluded), price (ROW pd vs SCANROW mp),
balance (SCANROW tx vs rate*base*volume; owner=yes uses bridged bir/ber, owner=no uses the script rates ir/er of the latest ROW
of the same good, because the market charges the market owner's law), LVL counts, REC ranges, REC3 per-type reconciliation.
Usage: python tl_accept.py [capture_log] [game_dir]"""
import re, sys, os, collections, itertools
CAP = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser("~"), "OneDrive", "Documents",
      "Paradox Interactive", "Victoria 3", "logs", "tl_capture.log")
GAME = sys.argv[2] if len(sys.argv) > 2 else r"C:\Program Files (x86)\Steam\steamapps\common\Victoria 3\game"
base = {}
cur = None
for l in open(os.path.join(GAME, "common", "goods", "00_goods.txt"), encoding="utf-8-sig"):
    m = re.match(r"^([a-z_]+) = \{", l)
    if m: cur = m.group(1)
    m = re.match(r"^\s*cost = ([\d.]+)", l)
    if m and cur: base[cur] = float(m.group(1))
kv = lambda s: {k: v for k, v in re.findall(r"(\w+)=(-?[\d.]+)", s)}
REC3_T = ["rail", "port", "power", "sky", "canal", "trade", "other"]
segs, seg = [], None
seen = set()
for l in open(CAP, encoding="utf-8", errors="replace"):
    if l in seen: continue
    seen.add(l)
    m = re.search(r": tl (\w+) (.*)$", l.rstrip())
    if not m: continue
    tag, rest = m.groups()
    # a line cut by the log capture (partial write): dated rows need "Month D, YYYY <good> key=value" (S2 step 6)
    if tag == "WEEK" and not re.search(r"owner=\S+ watched=", rest): continue
    if tag in ("ROW", "SCANROW") and not re.match(r"\w+ \d+, \d+ \S+ \w+=", rest): continue
    if tag == "BOOT" or seg is None:
        seg = {"boot": rest, "weeks": [], "row": collections.defaultdict(list), "scan": collections.defaultdict(list),
               "lvl": 0, "rec": [], "rec3": [], "law": set(), "ownlaw": set(), "owner": set(), "intent": 0, "last": {}}
        segs.append(seg)
    if tag == "WEEK":
        d = kv(rest); seg["weeks"].append(rest.split(" S1")[0]); seg["law"].add(d.get("law")); seg["ownlaw"].add(d.get("ownlaw"))
        seg["owner"].add(rest.split("owner=")[1].split()[0])
    elif tag == "ROW":
        g = rest.split()[3] if re.match(r"\w+ \d+, \d+", rest) else rest.split()[1]
        d = kv(rest)
        seg["row"][g].append(d)
        seg["last"][g] = d
    elif tag == "SCANROW":
        g = rest.split()[3]
        d = kv(rest)
        lr = seg["last"].get(g, {})
        d["_ir"] = float(lr.get("ir", 0)); d["_er"] = float(lr.get("er", 0)); d["_hasrow"] = g in seg["last"]
        seg["scan"][g].append(d)
    elif tag == "LVL": seg["lvl"] += 1
    elif tag == "INTENT": seg["intent"] += 1
    elif tag == "REC": seg["rec"].append(kv(rest))
    elif tag == "REC3": seg["rec3"].append(kv(rest))
for i, s in enumerate(segs):
    nonowner = s["owner"] == {"no"}
    print("== segment %d: boot=%s weeks=%d (%s .. %s) law=%s ownlaw=%s owner=%s LVL=%d INTENT=%d" % (
        i, s["boot"][:30], len(s["weeks"]), s["weeks"][0] if s["weeks"] else "-", s["weeks"][-1] if s["weeks"] else "-",
        sorted(x for x in s["law"] if x), sorted(x for x in s["ownlaw"] if x), sorted(s["owner"]), s["lvl"], s["intent"]))
    allr = [r for v in s["row"].values() for r in v]
    rk = collections.Counter(r.get("rchk") for r in allr if r.get("rchk") not in ("-1", "-1.0", None))
    print("   rate check rchk counts (excluding -1 = not comparable; %d rows with -1):" % sum(1 for r in allr if r.get("rchk") in ("-1", "-1.0")), dict(rk))
    bad = [(g, r.get("ir"), r.get("er")) for g, v in s["row"].items() for r in v if r.get("rchk") == "1"]
    if bad: print("   rchk=1 samples:", bad[:8])
    ef = [(g, r) for g, v in s["row"].items() for r in v if "effr" in r and float(r["effr"]) != -999]
    if ef:
        print("   effr rows: %d valid of %d; sample: %s" % (len(ef), len(allr), [(g, r["effr"], r.get("ir"), r.get("er")) for g, r in ef[:5]]))
    pf = [0, 0]; worst = 0
    for g, v in s["scan"].items():
        rows = s["row"].get(g, [])
        if not rows or g not in base: continue
        sr = v[-1]; rr = rows[-1]
        if "pd" in rr and "mp" in sr:
            px = base[g] * (1 + float(rr["pd"])); e = abs(px - float(sr["mp"])) / max(1e-9, float(sr["mp"]))
            worst = max(worst, e); pf[0 if e <= 0.005 else 1] += 1
    print("   price check (last scan): PASS %d FAIL %d worst %.3f%%" % (pf[0], pf[1], worst * 100))
    bp = []
    src = "script ir/er (market owner's law)" if nonowner else "bridged bir/ber"
    for g, v in s["scan"].items():
        for sr in v:
            tx = float(sr.get("tx", 0))
            if abs(tx) < 0.5 or g not in base: continue
            if nonowner:
                if not sr["_hasrow"]: continue
                ri, re_ = sr["_ir"], sr["_er"]
            else:
                ri, re_ = float(sr.get("bir", 0)), float(sr.get("ber", 0))
            bim, bex = float(sr.get("bim", 0)), float(sr.get("bex", 0))
            # importer pays tariff (+ to treasury) / receives subvention (- for treasury): balance = rate*base*volume
            c = ri * base[g] * bim + re_ * base[g] * bex
            bp.append((g, tx, c, abs(tx - c)))
    np_ = sum(1 for b in bp if b[3] <= 1)
    print("   balance check (rates: %s): %d PASS, %d FAIL of %d nonzero tx scans" % (src, np_, len(bp) - np_, len(bp)))
    for b in [b for b in bp if b[3] > 1][:6]:
        print("     FAIL %s tx=%.1f expected=%.1f diff=%.1f" % b)
    for b in [b for b in bp if b[3] <= 1][:4]:
        print("     PASS %s tx=%.1f expected=%.1f" % b[:3])
    if s["rec"]:
        f = lambda k: [float(r[k]) for r in s["rec"] if k in r]
        for k in ("r1", "r13", "share_raw"):
            x = f(k); print("   REC %-9s min %.3f max %.3f (n=%d)" % (k, min(x), max(x), len(x)))
        c1 = f("c1"); c3 = f("c3"); gm = f("gov_mil")
        print("   REC mean c1 %.0f c3 %.0f gov+mil %.0f" % (sum(c1)/len(c1), sum(c3)/len(c3), sum(gm)/len(gm)))
    r3 = [r for r in s["rec3"] if all(k in r for k in REC3_T + ["gov_mil", "c1"])]
    if r3:
        mean = lambda k: sum(float(r[k]) for r in r3) / len(r3)
        print("   REC3 (n=%d) mean: %s  gov_mil %.0f c1 %.0f" % (len(r3), " ".join("%s=%.0f" % (t, mean(t)) for t in REC3_T), mean("gov_mil"), mean("c1")))
        rr = [r for r in r3 if float(r["gov_mil"]) > 0]
        if rr:
            res = []
            for mask in range(1 << len(REC3_T)):
                sub = [t for j, t in enumerate(REC3_T) if mask >> j & 1]
                err = sum(abs(1 - (float(r["c1"]) + sum(float(r[t]) for t in sub)) / float(r["gov_mil"])) for r in rr) / len(rr)
                res.append((err, sub))
            res.sort(key=lambda x: x[0])
            print("   REC3 subsets (mean |1-(c1+sum)/gov_mil| over %d samples; %d subsets); best 5:" % (len(rr), len(res)))
            for err, sub in res[:5]:
                print("     %.4f  c1 + {%s}" % (err, ",".join(sub) or "-"))
