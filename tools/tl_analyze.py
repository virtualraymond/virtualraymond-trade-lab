#!/usr/bin/env python3
"""Trade Lab analyzer (pure stdlib), adapted from tl_probe_analyze.py.
Usage: python tl_analyze.py [logs_dir]
Reads debug*.log and error*.log, extracts ` tl ` lines (WEEK LVL ROW ERR BOOT SCAN SCANBEGIN SCANROW SCANTOT SCANTOT2 SCANSTALE SCANREARM REC SPLIT HUBS HUB DES), de-duplicates identical lines and prints:
weeks seen (dates + build), boot lines, LVL changes, per-good ROW table of the last week, ERR counts, and EVERY error*.log line that
mentions tl_, trade_lab or one of our file names. Exit code 1 if any error.log line matched (except the benign "set but is never used" variable warnings, which are only counted)."""
import glob, os, re, sys, collections

DEFAULT_LOGS = r"C:\Users\virtu.RAYMONDPC\OneDrive\Documents\Paradox Interactive\Victoria 3\logs"
TAGS = "WEEK LVL ROW ERR BOOT SCAN SCANBEGIN SCANROW SCANTOT SCANSTALE SCANREARM REC GROW GSTART PIN UNPIN MKT-OWNER-CHANGED SELFBEGIN SELFEND SELFNUM SELFGV SELF SCANTOT2 SPLIT HUBS HUB DES ADVSUM ADV".split()
GAME_DIR = r"C:\Program Files (x86)\Steam\steamapps\common\Victoria 3\game"
BENIGN_RE = re.compile(r"is set but is never used|is used but is never set|used but never set|set but never used|is never set|is never used")

def base_prices():
    """goods key -> base cost parsed from common/goods/00_goods.txt (top-level `key = {` blocks, `cost = N`)."""
    out, cur = {}, None
    try:
        with open(os.path.join(GAME_DIR, "common", "goods", "00_goods.txt"), encoding="utf-8-sig") as fh:
            for l in fh:
                m = re.match(r"^([a-z_]+) = \{", l)
                if m:
                    cur = m.group(1)
                    continue
                m = re.match(r"^\s*cost = ([0-9.]+)", l)
                if m and cur and cur not in out:
                    out[cur] = float(m.group(1))
    except OSError:
        pass
    return out
TAG_RE = re.compile(r"\btl (%s)\b" % "|".join(re.escape(t) for t in TAGS))
ERR_RE = re.compile(r"\btl_|trade_lab|0000_tl|000_tl|tl_widgets|tl_journal|tl_effects|tl_sguis|tl_triggers|tl_values|tl_l_english|je_tl")
MONTHS = {m: i + 1 for i, m in enumerate("January February March April May June July August September October November December".split())}
DATE_RE = re.compile(r"^(tl [\w-]+ )([A-Z][a-z]+)\s+(\d+),?\s+(\d{4})")

def normdate(s):
    """'tl X February 3, 1934 ...' -> 'tl X 1934-02-03 ...'"""
    m = DATE_RE.match(s)
    if m and m.group(2) in MONTHS:
        return "%s%04d-%02d-%02d%s" % (m.group(1), int(m.group(4)), MONTHS[m.group(2)], int(m.group(3)), s[m.end():])
    return s

def dkey(d):
    """ISO 'YYYY-MM-DD' or text 'Month D, YYYY' (also 'Month D YYYY') -> (Y, M, D); never compares month names as strings"""
    m = re.match(r"^\s*([A-Z][a-z]+)\.?\s+(\d+),?\s+(\d{4})", d)
    if m and m.group(1) in MONTHS:
        return (int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    return tuple(int(x) for x in re.findall(r"\d+", d))

def files_by_mtime(d, patterns):
    fs = []
    for p in patterns:
        fs += glob.glob(os.path.join(d, p))
    return sorted(set(fs), key=os.path.getmtime)

def read_lines(files, rx=None):
    out, seen = [], set()
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                for l in fh:
                    if rx is None:
                        m = TAG_RE.search(l)
                        if not m:
                            continue
                        s = normdate(re.sub(r"[\x00-\x08\x0b-\x1f]", "", l[m.start():].rstrip()).replace("\xa0", " "))
                    else:
                        if not rx.search(l):
                            continue
                        s = re.sub(r"^\[[0-9:]+\]\[[^\]]*\]:\s*", "", l.rstrip())
                    if s in seen:
                        continue
                    seen.add(s)
                    out.append(s)
        except OSError:
            pass
    return out

def kv(s):
    return {m.group(1): m.group(2) for m in re.finditer(r"([A-Za-z0-9_]+)=(-?[0-9.]+)", s)}

def kvf(s):
    return {k: float(v) for k, v in kv(s).items()}

def scan_report(by, rows):
    print("\n== Scanner (step 2) ==")
    begins = by["SCANBEGIN"]
    ends = by["SCAN"]
    stale = by["SCANSTALE"]
    rearm = by["SCANREARM"]
    print("  SCANBEGIN %d  SCAN(close) %d  SCANSTALE %d  SCANREARM %d  SCANROW %d  SCANTOT %d" % (
        len(begins), len(ends), len(stale), len(rearm), len(by["SCANROW"]), len(by["SCANTOT"])))
    gens = collections.OrderedDict()
    for l in begins:
        d = kvf(l)
        g = gens.setdefault(int(d.get("gen", -1)), {"starts": 0, "items": None, "closed": False, "date": l.split()[2]})
        g["starts"] = max(g["starts"], int(d.get("starts", 0)))
    for l in ends:
        d = kvf(l)
        g = gens.setdefault(int(d.get("gen", -1)), {"starts": 0, "items": None, "closed": False, "date": l.split()[2]})
        g["closed"] = True
        g["items"] = int(d.get("items", 0))
        g["starts"] = max(g["starts"], int(d.get("starts", 0)))
    stale_runs = {int(kvf(l).get("run", -1)) for l in stale}
    print("  %-6s %-11s %6s %6s %s" % ("gen", "date", "starts", "items", "result"))
    for gen, g in list(gens.items())[-20:]:
        print("  %-6d %-11s %6d %6s %s" % (gen, g["date"], g["starts"], g["items"] if g["items"] is not None else "-",
              "closed" if g["closed"] else ("STALE" if gen in stale_runs else "open")))
    for l in stale[-5:] + rearm[-5:]:
        print("   ", l[:160])
    tots = by["SCANTOT"]
    if tots:
        print("  last SCANTOT:", tots[-1][:200])

    srows = by["SCANROW"]
    if not srows:
        print("  (no SCANROW lines yet)")
        return
    last = {}
    for i, l in enumerate(srows):
        p = l.split()
        k = (dkey(p[2]), i)
        if p[3] not in last or k >= (last[p[3]][0], last[p[3]][1]):
            last[p[3]] = (k[0], i, l)   # newest by real date, not by file order
    cols = "mp bim bex tx bsh bir ber vi ve".split()
    print("\n  last SCANROW per good (%d goods)" % len(last))
    print("  %-12s %-11s" % ("good", "date") + "".join("%10s" % c for c in cols))
    for g in sorted(last):
        d = kvf(last[g][2])
        print("  %-12s %-11s" % (g, last[g][2].split()[2]) + "".join("%10s" % d.get(c, "-") for c in cols))

    base = base_prices()
    # ROW lines per good: (date, kv) for price check
    rowby = collections.defaultdict(list)
    for l in rows:
        p = l.split()
        rowby[p[3]].append((dkey(p[2]), kvf(l)))
    print("\n  balance check: |tx - rate*base*volume| <= 1 (volume = bim if import rate != 0 else bex)")
    npass = nfail = 0
    for g in sorted(last):
        d = kvf(last[g][2])
        tx = d.get("tx", 0.0)
        if abs(tx) < 1e-9 or g not in base:
            continue
        bir, ber = d.get("bir", 0.0), d.get("ber", 0.0)
        if abs(bir) > 1e-9:
            rate, vol, side = bir, d.get("bim", 0.0), "imp"
        else:
            rate, vol, side = ber, d.get("bex", 0.0), "exp"
        exp_ = rate * base[g] * vol
        both = (bir * d.get("bim", 0.0) + ber * d.get("bex", 0.0)) * base[g]
        diff = tx - exp_
        ok = abs(diff) <= 1.0
        npass += ok
        nfail += (not ok)
        note = ""
        if not ok and abs(tx - both) <= 1.0:
            note = "  (matches imp+exp combined)"
        elif not ok and abs(abs(tx) - abs(exp_)) <= 1.0:
            note = "  (sign differs)"
        print("   %-5s %-12s tx=%12.3f rate=%8.4f(%s) base=%6.1f vol=%10.1f expected=%12.3f diff=%9.3f%s" % (
            "PASS" if ok else "FAIL", g, tx, rate, side, base[g], vol, exp_, diff, note))
    print("  balance check: %d PASS, %d FAIL" % (npass, nfail))

    print("\n  price check: base*(1+pd) vs bridged mp, within 0.5%% (pd from latest ROW on/before the scan date)")
    pp = pf = 0
    for g in sorted(last):
        d = kvf(last[g][2])
        if g not in base or "mp" not in d:
            continue
        cands = [r for r in rowby.get(g, []) if r[0] <= last[g][0] and "pd" in r[1]]
        if not cands:
            continue
        pd = max(cands, key=lambda r: r[0])[1]["pd"]
        exp_ = base[g] * (1 + pd)
        err = abs(d["mp"] - exp_) / max(exp_, 1e-9)
        ok = err <= 0.005
        pp += ok
        pf += (not ok)
        print("   %-5s %-12s mp=%9.3f base*(1+pd)=%9.3f err=%.3f%%" % ("PASS" if ok else "FAIL", g, d["mp"], exp_, err * 100))
    print("  price check: %d PASS, %d FAIL" % (pp, pf))

    if rows:
        lastd = max(dkey(l.split()[2]) for l in rows)
        mism = []
        n = 0
        for l in rows:
            p = l.split()
            if dkey(p[2]) != lastd:
                continue
            d = kvf(l)
            if d.get("rchk", -1) >= 0:
                n += 1
                if d["rchk"] == 1:
                    mism.append("%s(ir=%s bir=%s er=%s ber=%s)" % (p[3], d.get("ir"), d.get("bir"), d.get("er"), d.get("ber")))
        print("\n  rchk (script rate vs bridged rate), last ROW week: %d rows checked, %d mismatches %s" % (n, len(mism), "; ".join(mism)))

def g_report(by, rows):
    """step 3: REC reconciliation table, last GROW table, flags (gstarts != 1, items == 0, raw share > 1, G zeros regression)"""
    print("\n== G reconciliation (REC) ==")
    recs = sorted(by["REC"], key=lambda l: (dkey(l.split()[2]), kvf(l).get("gen", 0)))
    if not recs:
        print("  (no REC lines yet)")
        return
    print("  %-11s %5s %7s %7s %12s %12s %8s %12s %12s %9s %9s %12s %8s" % (
        "date", "gen", "gstarts", "items", "c1", "gov_mil", "r1", "c2", "con", "share_raw", "share", "c3", "r13"))
    flags = []
    for l in recs[-30:]:
        d = kvf(l)
        print("  %-11s %5d %7d %7d %12.1f %12.1f %8.4f %12.1f %12.1f %9.4f %9.4f %12.1f %8.4f" % (
            l.split()[2], d.get("gen", -1), d.get("gstarts", -1), d.get("items", -1), d.get("c1", 0), d.get("gov_mil", 0),
            d.get("r1", -1), d.get("c2", 0), d.get("con", 0), d.get("share_raw", 0), d.get("share", 0), d.get("c3", 0), d.get("r13", -1)))
        tag = "gen %d (%s)" % (d.get("gen", -1), l.split()[2])
        if d.get("gstarts", -1) != 1:
            flags.append("%s: gstarts=%d (expected 1)" % (tag, d.get("gstarts", -1)))
        if d.get("items", -1) == 0:
            flags.append("%s: items == 0" % tag)
        if d.get("share_raw", 0) > 1:
            flags.append("%s: raw share %.4f > 1 (clamped to 1)" % (tag, d["share_raw"]))
    grows = by["GROW"]
    print("\n== GROW, last scan (G / gso = other-class units/week; q=2 reliable) ==")
    if grows:
        last = max(dkey(l.split()[2]) for l in grows)
        for l in sorted(grows, key=lambda l: l.split()[3]):
            p = l.split()
            if dkey(p[2]) == last:
                d = kvf(l)
                print("  %-12s G=%12.2f so=%12.2f q=%d" % (p[3], d.get("G", 0), d.get("so", 0), d.get("q", 0)))
        print("  date:", "-".join(str(x) for x in last))
    else:
        print("  (no GROW lines)")
    # zeros regression: published G in consecutive ROW weeks, G>0 -> 0
    perg = collections.defaultdict(list)
    for l in rows:
        p = l.split()
        d = kvf(l)
        if "G" in d and d["G"] != -999:
            perg[p[3]].append((dkey(p[2]), d["G"]))
    for g, v in sorted(perg.items()):
        v.sort()
        for (d0, g0), (d1, g1) in zip(v, v[1:]):
            if g0 > 0 and g1 == 0:
                flags.append("zeros regression: %s G %.2f -> 0 (%s -> %s)" % (g, g0, "-".join(map(str, d0)), "-".join(map(str, d1))))
    print("\n  G flags: %s" % ("none" if not flags else ""))
    for f in flags:
        print("   FLAG", f)

def des_report(by):
    """S2 step 2: hub table, construction split, and DES calibration lines (price = world x (1 + advantage) first-hour check)"""
    print("\n== Hubs / split / DES (S2 2.2) ==")
    for t in ("HUBS", "SCANTOT2", "SPLIT"):
        if by[t]:
            print("  last %-8s %s" % (t, by[t][-1][:220]))
    hubs = by["HUB"]
    if hubs:
        lastd = max(dkey(l.split()[2]) for l in hubs)
        for l in sorted((l for l in hubs if dkey(l.split()[2]) == lastd), key=lambda l: int(l.split()[3])):
            print("  HUB  ", l[:160])
    des = by["DES"]
    print("  DES lines: %d" % len(des))
    if not des:
        return
    lastd = max(dkey(l.split()[2]) for l in des)
    chk = []
    for l in des:
        p = l.split()
        if dkey(p[2]) != lastd:
            continue
        d = kvf(l)
        pk = d.get("pin") if p[4] == "i" else d.get("pout")
        if pk is not None and d.get("pw") and d.get("adv") is not None:
            chk.append((p[3], p[4], pk, d["pw"], d["adv"], pk / d["pw"] - 1.0))
    print("  price vs world (last DES week %s): price/pw - 1 against the advantage value" % "-".join(map(str, lastd)))
    for g, di, pk, pw, adv, rel in sorted(chk)[:40]:
        print("   %-12s %s price=%9.3f pw=%9.3f adv=%8.4f price/pw-1=%8.4f" % (g, di, pk, pw, adv, rel))
    for l in des[-3:]:
        print("  ", l[:300])

ADV_RE = re.compile(r"^tl ADV (.+?) (\S+) ([ie]) L=(-?\d+) rec=(-?\d+) m:(\S+) (\S+) (\S+) (\S+) (\S+) p:(\S+) (\S+) (\S+) (\S+) (\S+) "
                    r"G=(\S+)/(\S+)/(\S+) Pw=(\S+) H=(\S+)/(\S+)/(\S+) cap=(\S+)/(\S+) k=(\S+) kf=(\S+) vb=(\d+) pack=(\d+)")
POSTURE = {0: "Unknown", 1: "Blocked", 2: "Go", 3: "Test", 4: "Avoid"}

def decode_pack(p):
    """tl_<g>_ap<d>: pack = rec + 10*shown + 100*cm + 10000*cp + 1000000*verb + 10000000*mode (generate.py, Stage 2 step 3)"""
    p = int(round(p))
    rec, shown = p % 10, (p // 10) % 10
    cm, cp = (p // 100) % 100, (p // 10000) % 100
    verb, mode = (p // 1000000) % 10, (p // 10000000) % 10
    return dict(rec=None if rec == 7 else rec, shown=None if shown == 7 else shown, cm=cm, cp=cp, verb=verb, mode=mode)

def adv_report(by):
    """S2 step 3: ADV lines. Acceptance 5.3: no recommendation may sit on a level whose IsValid bit (vb) is 0; the packed result must agree with rec=."""
    print("\n== Advisor (S2 2.3) ==")
    adv = by["ADV"]
    sums = by["ADVSUM"]
    print("  ADV lines: %d, ADVSUM lines: %d" % (len(adv), len(sums)))
    for l in sums[-3:]:
        print("   ", l[:200])
    viol, recs, bad_pack, n, unparsed = [], 0, [], 0, 0
    last = {}
    for l in adv:
        m = ADV_RE.match(l)
        if not m:
            unparsed += 1   # lines cut by the log capture (partial write)
            continue
        n += 1
        date, g, d, L, rec = m.group(1), m.group(2), m.group(3), int(m.group(4)), int(m.group(5))
        vb, pack = int(m.group(27)), int(m.group(28))
        dec = decode_pack(pack)
        last[(g, d)] = (date, L, rec, m.group(6), m.group(11), dec)
        if rec >= 0:
            recs += 1
            if not (vb >> rec) & 1:
                viol.append((date, g, d, L, rec, vb))
        if (dec["rec"] if dec["rec"] is not None else -1) != rec:
            bad_pack.append((date, g, d, rec, pack))
    print("  parsed %d; recommendations %d; IsValid violations (rec on a level whose bit is 0): %d; pack/rec mismatches: %d; truncated lines skipped: %d" % (n, recs, len(viol), len(bad_pack), unparsed))
    for v in viol[:20]:
        print("   VIOLATION", v)
    for v in bad_pack[:5]:
        print("   PACK MISMATCH", v)
    for (g, d), (date, L, rec, mc, pc, dec) in sorted(last.items())[:12]:
        print("   last %-12s %s %s L=%d rec=%d m code %s p code %s  pack cm/cp %d/%d" % (g, d, date, L, rec, mc, pc, dec["cm"], dec["cp"]))
    return len(viol) + len(bad_pack)

def main(logs):
    lfiles = files_by_mtime(logs, ["tl_capture.log", "debug*.log"])  # capture survives log rotation; identical lines de-duplicated
    efiles = files_by_mtime(logs, ["error*.log"])
    lines = read_lines(lfiles)
    print("%d unique tl lines from %d debug logs (%s)" % (len(lines), len(lfiles), logs))
    by = collections.defaultdict(list)
    for l in lines:
        p = l.split()
        # dated tags need "tl TAG YYYY-MM-DD ..." (normdate); a line cut by the log capture (partial write) is dropped here
        if len(p) < 3 or (not p[1].startswith("SELF") and (len(p) < 4 or not re.match(r"^\d{4}-\d{2}-\d{2}$", p[2]))):  # SELF lines are undated
            by["(truncated)"].append(l)
            continue
        by[p[1]].append(l)
    for t, v in sorted(by.items()):
        print("  %-18s %d" % (t, len(v)))

    print("\n== WEEK lines (date, build, wk, law, owner, watched) ==")
    weeks = sorted(by["WEEK"], key=lambda l: dkey(l.split()[2]))
    for l in weeks[-30:]:
        print("  ", l[:200])
    if not weeks:
        print("  (none)")
    builds = sorted({" ".join(l.split()[3:6]) for l in weeks})
    print("  builds seen:", builds)

    adv_report(by)
    print("\n== BOOT ==")
    for l in by["BOOT"]:
        print("  ", l[:200])
    if not by["BOOT"]:
        print("  (none)")

    print("\n== LVL changes ==")
    for l in sorted(by["LVL"], key=lambda l: dkey(l.split()[2])):
        print("  ", l[:200])
    if not by["LVL"]:
        print("  (none)")

    print("\n== ROW table, last week ==")
    rows = by["ROW"]
    if rows:
        last = max(dkey(l.split()[2]) for l in rows)
        cols = "il el ir er imp imp_m exp pd pd_m bo so cons prod sh rn G gso".split()
        print("  %-12s" % "good" + "".join("%11s" % c for c in cols))
        for l in sorted(rows, key=lambda l: l.split()[3]):
            p = l.split()
            if dkey(p[2]) != last:
                continue
            d = kv(l)
            print("  %-12s" % p[3] + "".join("%11s" % d.get(c, "-") for c in cols))
        print("  date:", "-".join(str(x) for x in last))
    else:
        print("  (none)")

    scan_report(by, rows)
    g_report(by, rows)
    des_report(by)

    print("\n== ERR counts ==")
    cnt = collections.Counter(re.sub(r"^tl ERR \S+ ", "", l)[:60] for l in by["ERR"])
    for k, v in cnt.most_common(20):
        print("  %4d  %s" % (v, k))
    if not cnt:
        print("  (none)")

    hits = read_lines(efiles, ERR_RE)
    print("\n== error*.log lines mentioning tl_/trade_lab/our files (%d files): %d ==" % (len(efiles), len(hits)))
    # "Variable 'x' is set but is never used" is the engine's static warning for variables only read in loc/GUI/logs.
    # It is expected for observability variables, so it is counted and summarised, not listed line by line (use --all to list).
    benign = [h for h in hits if BENIGN_RE.search(h)]
    real = [h for h in hits if not BENIGN_RE.search(h)]
    for h in real:
        print("   ", h[:400])
    print("  (+ %d variable-usage warnings (set-never-used / used-never-set), expected for logged/GUI-only variables%s)" % (
        len(benign), "" if "--all" in sys.argv else "; --all lists them"))
    if "--all" in sys.argv:
        for h in benign:
            print("   ", h[:200])
    return 1 if real else 0

if __name__ == "__main__":
    _pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(main(_pos[0] if _pos else DEFAULT_LOGS))
