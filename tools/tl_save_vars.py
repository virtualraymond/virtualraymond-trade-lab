#!/usr/bin/env python3
"""Count Trade Lab variables in a plain-text Victoria 3 save (SAV0100 header).
Usage: python tl_save_vars.py <save.v3>. Prints unique tl_ variable names (and, separately, the impact tracker's tli_ names;
the per-holder count and the ceiling check use tl_ + tli_ together, because both live on the same player country), a few context samples, and
(S2 step 6) the number of stored tl_ variables per holder (save section / object id / country tag), so variables
left on a former player country after `play XXX` are visible. Ceiling (design): 2,500 per player country."""
import re, sys, collections, bisect
CEILING = 2500
d = open(sys.argv[1], "rb").read()
names = re.findall(rb'(?<![A-Za-z0-9_])(tl_[A-Za-z0-9_]+)', d)
c = collections.Counter(names)
inames = re.findall(rb'(?<![A-Za-z0-9_])(tli_[A-Za-z0-9_]+)', d)   # H07 (S3 3.12.0): the tracker's names were not counted
ic = collections.Counter(inames)
print("quoted tl_ occurrences:", len(names), "unique names:", len(c))
print("quoted tli_ occurrences:", len(inames), "unique names:", len(ic), " (tl_ + tli_ unique names: %d)" % (len(c) + len(ic)))
groups = collections.Counter(re.sub(rb"^tl_[a-z_]+?_(il|el|ir|er|imp|exp|pd|bo|so|cons|prod|sh|rn|mp|tx|bsh|bir|ber|vi|ve|G|gso|gq|ga|ca|sa|imp_r\d|pd_r\d|imp_m|pd_m|i_chg|e_chg)$", rb"<g>_\1", n) for n in c)
for k, v in groups.most_common(60):
    print("  %-22s %d" % (k.decode(), v))
i = d.find(b'tl_wk')
print(d[max(0, i - 250):i + 150].decode("ascii", "replace"))

# ---- per-holder count of stored variables (one `flag=tl_...` entry = one stored variable or variable list) ----
sec = [(m.start(), m.group(1).decode()) for m in re.finditer(rb'\n([A-Za-z_][A-Za-z0-9_]*)=\{', d)]  # column-0 sections
# Countries are country_manager/database/<id>={ with `\tdefinition="TAG"` near the top of each object, and objects are
# sequential, so the owner of a variable inside country_manager is the last definition= before it.
defs = [(m.start(), m.group(1).decode()) for m in re.finditer(rb'\n\tdefinition="([A-Z0-9_]+)"', d)]
sec_pos = [p for p, _ in sec]
def_pos = [p for p, _ in defs]
held = collections.Counter()
heldi = collections.Counter()
for m in re.finditer(rb'flag=(tli?_[A-Za-z0-9_]+)', d):
    p = m.start()
    si = bisect.bisect_right(sec_pos, p) - 1
    sname, sstart = (sec[si][1], sec[si][0]) if si >= 0 else ("?", 0)
    tag = ""
    if sname == "country_manager":
        di = bisect.bisect_right(def_pos, p) - 1
        tag = defs[di][1] if di >= 0 and defs[di][0] > sstart else "?"
    held[(sname, tag)] += 1
    if m.group(1).startswith(b"tli_"):
        heldi[(sname, tag)] += 1
print("\nstored tl_ + tli_ variables per holder (ceiling %d per player country):" % CEILING)
tot = 0
for (sname, tag), n in held.most_common():
    tot += n
    print("  %-22s %-5s %5d%s   (tl_ %d + tli_ %d)" % (sname, tag, n, "  OVER CEILING" if n > CEILING else "", n - heldi[(sname, tag)], heldi[(sname, tag)]))
toti = sum(heldi.values())
print("  total stored variables: %d = tl_ %d + tli_ %d" % (tot, tot - toti, toti))
