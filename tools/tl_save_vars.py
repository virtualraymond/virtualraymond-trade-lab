#!/usr/bin/env python3
"""Count Trade Lab variables in a plain-text Victoria 3 save (SAV0100 header).
Usage: python tl_save_vars.py <save.v3>. Prints unique tl_ variable names and a few context samples."""
import re, sys, collections
d = open(sys.argv[1], "rb").read()
names = re.findall(rb'(?<![A-Za-z0-9_])(tl_[A-Za-z0-9_]+)', d)
c = collections.Counter(names)
print("quoted tl_ occurrences:", len(names), "unique names:", len(c))
groups = collections.Counter(re.sub(rb"^tl_[a-z_]+?_(il|el|ir|er|imp|exp|pd|bo|so|cons|prod|sh|rn|mp|tx|bsh|bir|ber|vi|ve|G|gso|gq|ga|ca|sa|imp_r\d|pd_r\d|imp_m|pd_m|i_chg|e_chg)$", rb"<g>_\1", n) for n in c)
for k, v in groups.most_common(60):
    print("  %-22s %d" % (k.decode(), v))
i = d.find(b'tl_wk')
print(d[max(0, i - 250):i + 150].decode("ascii", "replace"))

