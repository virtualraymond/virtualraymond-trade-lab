#!/usr/bin/env python3
"""Trade Lab analyzer (pure stdlib), adapted from tl_probe_analyze.py.
Usage: python tl_analyze.py [logs_dir]
Reads debug*.log and error*.log, extracts ` tl ` lines (WEEK LVL ROW ERR BOOT SCAN REC), de-duplicates identical lines and prints:
weeks seen (dates + build), boot lines, LVL changes, per-good ROW table of the last week, ERR counts, and EVERY error*.log line that
mentions tl_, trade_lab or one of our file names. Exit code 1 if any error.log line matched (except the benign "set but is never used" variable warnings, which are only counted)."""
import glob, os, re, sys, collections

DEFAULT_LOGS = r"C:\Users\virtu.RAYMONDPC\OneDrive\Documents\Paradox Interactive\Victoria 3\logs"
TAGS = "WEEK LVL ROW ERR BOOT SCAN REC PIN UNPIN MKT-OWNER-CHANGED".split()
TAG_RE = re.compile(r"\btl (%s)\b" % "|".join(re.escape(t) for t in TAGS))
ERR_RE = re.compile(r"\btl_|trade_lab|0000_tl|000_tl|tl_widgets|tl_journal|tl_effects|tl_sguis|tl_triggers|tl_values|tl_l_english|je_tl")
MONTHS = {m: i + 1 for i, m in enumerate("January February March April May June July August September October November December".split())}
DATE_RE = re.compile(r"^(tl [\w-]+ )([A-Z][a-z]+) (\d+), (\d+)")

def normdate(s):
    """'tl X February 3, 1934 ...' -> 'tl X 1934-02-03 ...'"""
    m = DATE_RE.match(s)
    if m and m.group(2) in MONTHS:
        return "%s%04d-%02d-%02d%s" % (m.group(1), int(m.group(4)), MONTHS[m.group(2)], int(m.group(3)), s[m.end():])
    return s

def dkey(d):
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
    return {m.group(1): m.group(2) for m in re.finditer(r"([a-z0-9_]+)=(-?[0-9.]+)", s)}

def main(logs):
    lfiles = files_by_mtime(logs, ["debug*.log"])
    efiles = files_by_mtime(logs, ["error*.log"])
    lines = read_lines(lfiles)
    print("%d unique tl lines from %d debug logs (%s)" % (len(lines), len(lfiles), logs))
    by = collections.defaultdict(list)
    for l in lines:
        by[l.split()[1]].append(l)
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
        cols = "il el ir er imp imp_m exp exp_m pd pd_m bo so cons prod sh rn".split()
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
    benign = [h for h in hits if "is set but is never used" in h]
    real = [h for h in hits if "is set but is never used" not in h]
    for h in real:
        print("   ", h[:400])
    print("  (+ %d 'set but never used' warnings, expected for logged/GUI-only variables%s)" % (
        len(benign), "" if "--all" in sys.argv else "; --all lists them"))
    if "--all" in sys.argv:
        for h in benign:
            print("   ", h[:200])
    return 1 if real else 0

if __name__ == "__main__":
    _pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    sys.exit(main(_pos[0] if _pos else DEFAULT_LOGS))
