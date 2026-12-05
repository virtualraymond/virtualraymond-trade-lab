#!/usr/bin/env python3
"""Check the in-game Trade Lab Impact numbers against the offline math.

Reads `tli DEC` / `tli W` / `tli CKPT` / `tli HIST` / `tli WEEK` lines from the game log (debug.log, or Trade Lab's
rotation-proof copy tl_capture.log), recomputes every logged week from the logged inputs with the same formulas as
the oracle (`tools/tl_track.py --impact` in the Trade Lab repo), and reports mismatches. When Trade Lab's own `tl ROW`
line for the same good and date is in the log, the inputs are compared with it too.

S3 3.7.0 ("6-month check", 26 tracked weeks) adds, all checked here:
  CKPT lines   dv / at / an recomputed from the W line of the same week and the DEC baseline (k = 4, 9, 13, 26)
  sw           settled weeks: consecutive W lines of one slot, first week 0, +1 when the volume moved < 0.01, else 0
  oc           other changes: must lie in the range the DEC lines allow (the closing scan of an end-0 slot is order
               dependent, so the range is accepted; slots opened before the log started are skipped)
  HIST rows    checkpoint fields equal the CKPT values logged for that slot (zero when not reached: cf < X <= wk),
               at = tre / wk, end 0 means wk = 26 and the CKPT 26 values equal the HIST end values
  S3 3.14.4 (tracker I 0.9.0) splits industry into Buyers (B) and Producers (Pr), also checked here when the line has the fields (older lines skip):
               CKPT b / p = sB / k, sPr / k of the W line of the same week; HIST ind = buy + pro, Net = tre + buy + pro, ab = buy / wk, the frozen
               c<X>b / c<X>p equal the CKPT b / p (0 or BP_NA when not reached), CKPT 26 b / p equal ab and pro / wk, buy / pro equal the last W line's sums.
               BP_NA (99999999) = "no split stored" (rows and checkpoints written before the update): skipped, never counted as a mismatch
  cannot judge end 3 (trade law changed) / end 4 (market owner changed): tag 6, and no W line of the closed slot in
               or after that week (WEEK lawchg=1 / ownchg=1: no slot that was open before may log a W line)

Usage: python tools/tli_check.py [LOG ...]
       python tools/tli_check.py --selftest
"""
import copy, datetime, math, os, re, sys

PRICE_RANGE = 0.75
LOGDIR = os.path.expanduser(r"~/OneDrive/Documents/Paradox Interactive/Victoria 3/logs")
LINE = re.compile(r": tli? (DEC|W|HIST|ROW|WEEK|CKPT) ([A-Z][a-z]+ \d+, \d+) (.*)$")
KV = re.compile(r"(\w+)=(-?[\d.]+)")
CKPTS = (4, 9, 13, 26)
FULL_WEEKS = 26
BP_NA = 9e7   # tracker I 0.9.0: buy / pro / ab / c<X>b / c<X>p at or above this = no Buyers / Producers split stored


def isna(x):
    return x >= BP_NA


def kv(t):
    return {k: float(v) for k, v in KV.findall(t)}


def prec(t, name):
    """number of decimals the line prints for field `name` (0 when it is an integer)"""
    m = re.search(r"(?<![\w])%s=-?\d+(?:\.(\d+))?" % name, t)
    return len(m.group(1)) if m and m.group(1) else 0


def pdate(s):
    return datetime.datetime.strptime(s, "%B %d, %Y").toordinal()


def offset(b, s):
    return PRICE_RANGE * max(-1.0, min(1.0, (b - s) / min(b, s)))


def close(a, b, tol):
    return abs(a - b) <= tol


def tol2(x):
    return max(0.02, 1e-4 * abs(x))


def check(paths):
    dec = {}          # (good) -> baseline of the open slot
    st = dict(weeks=0, bad=0, rows=0, rowbad=0, decs=0, hist=0,
              ckpt=0, ckpt_bad=0, sw=0, sw_bad=0, oc=0, oc_bad=0, hc=0, hc_bad=0, stale=0,
              cj3=0, cj4=0, nbad=0, sp=0, sp_na=0)
    st["ends"] = {}
    sums = {}
    rows = {}
    msgs = []
    recs = []
    for p in paths:
        for raw in open(p, encoding="utf-8", errors="replace"):
            if " tl" not in raw:
                continue
            m = LINE.search(raw.rstrip())
            if m:
                recs.append((m.groups(), ": tli " in raw))

    # pass 0: every decision in file order (scan = date)
    decs = []         # (date ordinal, sequence, key)
    for (tag, date, rest), is_tli in recs:
        if is_tli and tag == "DEC":
            p = rest.split(" ", 2)
            try:
                decs.append((pdate(date), len(decs), (p[0], 1 if p[1] == "exp" else 0)))
            except (ValueError, IndexError):
                pass

    slots = []
    cur = {}          # key -> newest slot of that good and direction
    hists = []
    flags = {}        # date ordinal -> (lawchg, ownchg)
    ndec = 0

    def get_slot(key, dord):
        s = cur.get(key)
        if s is None:
            s = dict(key=key, dec=None, ws=[], ck={}, dord=dord, seq=None, hasoc=False, hist=None)
            cur[key] = s
            slots.append(s)
        return s

    def bad_new(msg):
        st["nbad"] += 1
        msgs.append(msg)

    for (tag, date, rest), is_tli in recs:
        if tag == "ROW" and not is_tli:
            g = rest.split(" ", 1)[0]
            rows[(date, g)] = kv(rest)
            continue
        if not is_tli:
            continue
        try:
            dord = pdate(date)
        except ValueError:
            continue
        if tag == "WEEK":
            f = kv(rest)
            flags[dord] = (int(f.get("lawchg", 0)), int(f.get("ownchg", 0)))
        elif tag == "DEC":
            p = rest.split(" ", 4)
            g, tok = p[0], p[1]
            key = (g, 1 if tok == "exp" else 0)
            d = kv(rest)
            dec[key] = d
            sums[key] = dict(T=0.0, Gv=0.0, B=0.0, Pr=0.0)
            st["decs"] += 1
            lv = re.search(r"(-?\d+) -> (-?\d+)", rest)
            s = dict(key=key, dec=d, ws=[], ck={}, dord=dord, seq=ndec, hasoc="oc" in d, hist=None,
                     o=int(lv.group(1)) if lv else None, n=int(lv.group(2)) if lv else None,
                     i0=d.get("i0"), date=date)
            ndec += 1
            cur[key] = s
            slots.append(s)
            if s["hasoc"]:
                st["oc"] += 1
                earlier = sum(1 for (d_, q, k_) in decs if d_ == dord and q < s["seq"])
                if int(d["oc"]) != earlier:
                    st["oc_bad"] += 1
                    bad_new("%s %s: DEC oc=%d, but %d decisions came earlier in this scan" % (date, g, int(d["oc"]), earlier))
        elif tag == "CKPT":
            g = rest.split(" ", 1)[0]
            c = kv(rest)
            key = (g, int(c.get("d", 0)))
            s = get_slot(key, dord)
            if "k" in c:
                s["ck"][int(c["k"])] = dict(c=c, dord=dord, date=date, good=g, rest=rest)
        elif tag == "W":
            g = rest.split(" ", 1)[0]
            w = kv(rest)
            # I 0.2.0: v = volume of the direction, r = its rate, d = direction (0 imports, 1 exports); older: imp, ir
            if "v" in w:
                w["imp"] = w["v"]
            if "r" in w:
                w["ir"] = w["r"]
            di = int(w.get("d", 0))
            key = (g, di)
            slot = get_slot(key, dord)
            if "k" in w and "imp" in w:
                e = dict(dord=dord, date=date, k=int(w["k"]), v=w["imp"], vp=prec(rest, "v"), sw=w.get("sw"),
                         oc=w.get("oc"), w=w, good=g)
                prev = slot["ws"][-1] if slot["ws"] else None
                if e["sw"] is not None:
                    exp_sw = None            # None = cannot tell
                    if e["k"] == 1:
                        exp_sw = (0,)
                    elif prev is not None and prev["k"] == e["k"] - 1 and prev["sw"] is not None:
                        diff = abs(e["v"] - prev["v"])
                        err = 10.0 ** -min(e["vp"], prev["vp"])
                        if diff + err <= 0.01 + 1e-9:
                            exp_sw = (int(prev["sw"]) + 1,)
                        elif diff - err >= 0.01 - 1e-9:
                            exp_sw = (0,)
                        else:
                            exp_sw = (0, int(prev["sw"]) + 1)
                    if exp_sw is not None:
                        st["sw"] += 1
                        if int(e["sw"]) not in exp_sw:
                            st["sw_bad"] += 1
                            bad_new("%s %s %s week %d: sw=%d, expected %s" % (
                                date, g, "exports" if di else "imports", e["k"], int(e["sw"]), "/".join(map(str, exp_sw))))
                if prev is not None and prev.get("oc") is not None and e["oc"] is not None and e["oc"] < prev["oc"]:
                    st["oc_bad"] += 1
                    bad_new("%s %s week %d: oc=%d went down from %d" % (date, g, e["k"], int(e["oc"]), int(prev["oc"])))
                slot["ws"].append(e)
            b = dec.get(key)
            if b is None:
                continue          # slot opened before the log started
            need = ("k", "imp", "bo", "so", "cons", "prod", "G", "li", "dP", "T", "Gv", "B", "Pr", "sT", "sGv", "sB", "sPr")
            if "tag" in w:
                st["tagseen"] = 1
            if st.get("tagseen"):
                need += ("tag",)   # S3 3.14.2: once lines carry tag=, a W line without it was cut while the game wrote it (counted twice before)
            if any(f not in w for f in need):
                st["cut"] = st.get("cut", 0) + 1     # the game cuts very long log lines
                continue
            st["weeks"] += 1
            base_li = w["li"] / w["ir"] / w["imp"] if w.get("ir") and w.get("imp") else None
            exp = {}
            dimp = w["imp"] - b["i0"]
            exp["T"] = w["li"] - b["l0"]
            if w["bo"] >= 1 and w["so"] >= 1:
                on = offset(w["bo"], w["so"])
                if di == 1:       # exports: the change moved buy orders
                    bcf = w["bo"] - dimp
                    oc = -PRICE_RANGE if bcf < 1 else offset(bcf, w["so"])
                else:             # imports: the change moved sell orders
                    scf = w["so"] - dimp
                    oc = PRICE_RANGE if scf < 1 else offset(w["bo"], scf)
                # base price: from li when possible, else from dP / (on - oc)
                base = base_li if base_li else (w["dP"] / (on - oc) if on != oc else None)
                dP = None if base is None else base * (on - oc)
                if dP is not None:
                    exp["dP"] = dP
                # the three money lines are checked against the game's own (fixed-point) dP, which the line logs to 5 decimals
                exp["Gv"] = -w["dP"] * w["G"]
                exp["B"] = -w["dP"] * max(w["cons"] - w["G"], 0.0)
                exp["Pr"] = w["dP"] * w["prod"]
            else:
                exp.update(Gv=0.0, B=0.0, Pr=0.0)
            s = sums[key]
            for f in ("T", "Gv", "B", "Pr"):
                s[f] += w[f]          # running sums are checked against the game's own weekly values
            bad = []
            for f, tol in (("T", 0.02), ("dP", 0.002), ("Gv", 0.1), ("B", 0.1), ("Pr", 0.1)):
                # inputs logged with 0 decimals by build I 0.1.0 (2 from 0.1.1): allow half a unit of rounding per factor
                rt = 0.5 * abs(w["dP"]) + 0.01 if f in ("Gv", "B", "Pr") else 0.0
                if f in exp and not close(exp[f], w[f], max(tol, 1e-4 * abs(exp[f])) + rt):
                    bad.append("%s game %.4f vs %.4f" % (f, w[f], exp[f]))
            for f in ("T", "Gv", "B", "Pr"):
                if not close(s[f], w["s" + f], max(0.05 * w["k"], 1e-4 * abs(s[f]))):
                    bad.append("sum %s game %.2f vs %.2f" % (f, w["s" + f], s[f]))
            if bad:
                st["bad"] += 1
                msgs.append("%s %s %s week %d: %s" % (date, g, "exports" if di else "imports", int(w["k"]), "; ".join(bad)))
            r = rows.get((date, g))
            if r:
                st["rows"] += 1
                vk = "exp" if di else "imp"
                rb = [f for f in ("bo", "so", "cons", "prod") if f in r and abs(r[f] - w[f]) > 1]
                if vk in r and abs(r[vk] - w["imp"]) > 1:
                    rb.append(vk)
                if "G" in r and r["G"] >= 0 and abs(r["G"] - w["G"]) > max(0.5, 0.01 * r["G"]):
                    rb.append("G")
                if rb:
                    st["rowbad"] += 1
                    msgs.append("%s %s: differs from Trade Lab ROW in %s" % (date, g, ", ".join(rb)))
        elif tag == "HIST":
            st["hist"] += 1
            h = kv(rest)
            hists.append(dict(h=h, dord=dord, date=date, rest=rest))
            e = int(h.get("end", -1))
            st["ends"][e] = st["ends"].get(e, 0) + 1
            if e == 3:
                st["cj3"] += 1
            elif e == 4:
                st["cj4"] += 1

    # ---- other-change range a slot may show at scan `dord`
    def oc_range(slot, dord, closing=False):
        d0, ks = slot["dord"], slot["key"]
        if dord <= d0:
            lo = sum(1 for (d_, q, k_) in decs if d_ == d0 and q < slot["seq"])
            hi = sum(1 for (d_, q, k_) in decs if d_ == d0 and k_ != ks)
            return lo, hi
        lo = sum(1 for (d_, q, k_) in decs if d0 <= d_ < dord and k_ != ks)
        hi = lo + sum(1 for (d_, q, k_) in decs if d_ == dord and k_ != ks)
        return lo, (lo if closing else hi)

    # ---- oc of every W line (only slots opened inside the log by a 3.7 DEC line)
    for s in slots:
        if not s["hasoc"]:
            continue
        for e in s["ws"]:
            if e["oc"] is None:
                continue
            lo, hi = oc_range(s, e["dord"])
            st["oc"] += 1
            if not lo <= int(e["oc"]) <= hi:
                st["oc_bad"] += 1
                bad_new("%s %s week %d: oc=%d, the decisions in the log allow %d..%d" % (
                    e["date"], e["good"], e["k"], int(e["oc"]), lo, hi))

    # ---- CKPT lines against the W line of the same week and the DEC baseline
    for s in slots:
        for k, ck in sorted(s["ck"].items()):
            c = ck["c"]
            st["ckpt"] += 1
            bad = []
            if k not in CKPTS:
                bad.append("k=%d is not a checkpoint week" % k)
            e = next((x for x in s["ws"] if x["k"] == k and x["dord"] == ck["dord"]), None)
            if e is not None and all(f in e["w"] for f in ("sT", "sGv", "sB", "sPr")):
                w = e["w"]
                at = (w["sT"] + w["sGv"]) / k
                an = (w["sT"] + w["sGv"] + w["sB"] + w["sPr"]) / k
                if "at" in c and not close(c["at"], at, tol2(at)):
                    bad.append("at %.2f vs %.2f" % (c["at"], at))
                if "an" in c and not close(c["an"], an, tol2(an)):
                    bad.append("an %.2f vs %.2f" % (c["an"], an))
                for f, name in (("b", "sB"), ("p", "sPr")):   # S3 3.14.4: Buyers / Producers per week
                    if f in c and name in w:
                        v = w[name] / k
                        if not close(c[f], v, tol2(v)):
                            bad.append("%s %.2f vs %.2f" % (f, c[f], v))
                if s["dec"] is not None and s["i0"] is not None and "dv" in c:
                    dv = e["v"] - s["i0"]
                    tol = 0.11 + 0.5 * 10.0 ** -e["vp"] + 1e-4 * abs(dv)
                    if not close(c["dv"], dv, tol):
                        bad.append("dv %.1f vs %.1f" % (c["dv"], dv))
                if e["sw"] is not None and "sw" in c and int(c["sw"]) != int(e["sw"]):
                    bad.append("sw %d vs W line %d" % (int(c["sw"]), int(e["sw"])))
            if s["hasoc"]:
                if int(c.get("cf", 0)) != 0:
                    bad.append("cf=%d on a slot opened by a 3.7 DEC line" % int(c.get("cf", 0)))
                if "oc" in c:
                    lo, hi = oc_range(s, ck["dord"])
                    if not lo <= int(c["oc"]) <= hi:
                        bad.append("oc=%d outside %d..%d" % (int(c["oc"]), lo, hi))
            if int(c.get("cf", 0)) >= k:
                bad.append("cf=%d but checkpoint %d logged" % (int(c.get("cf", 0)), k))
            if bad:
                st["ckpt_bad"] += 1
                bad_new("%s %s CKPT week %d: %s" % (ck["date"], ck["good"], k, "; ".join(bad)))
        # a slot opened by a 3.7 DEC line logs every checkpoint it reaches
        if s["hasoc"]:
            for e in s["ws"]:
                if e["k"] in CKPTS and e["k"] not in s["ck"] and all(f in e["w"] for f in ("sT", "sGv", "sB", "sPr")):
                    st["ckpt_bad"] += 1
                    bad_new("%s %s: no CKPT line for week %d" % (e["date"], e["good"], e["k"]))

    # ---- HIST rows
    for hr in hists:
        h, dord = hr["h"], hr["dord"]
        wk = int(h.get("wk", 0))
        end = int(h.get("end", -1))
        lawchg, ownchg = flags.get(dord, (None, None))
        if end in (3, 4) and lawchg is not None:
            st["hc"] += 1
            if (end == 4 and not ownchg) or (end == 3 and (not lawchg or ownchg)):
                st["hc_bad"] += 1
                bad_new("%s HIST end=%d but WEEK lawchg=%d ownchg=%d" % (hr["date"], end, lawchg, ownchg))
        if end in (3, 4, 6) and "tag" in h and int(h["tag"]) != 6:   # S3 3.14.9: end 6 = Trade Lab was off
            st["hc_bad"] += 1
            bad_new("%s HIST end=%d should carry tag 6, has tag %d" % (hr["date"], end, int(h["tag"])))
        cands = [s for s in slots if s["dec"] is not None and s["hist"] is None and s.get("o") == h.get("o")
                 and s.get("n") == h.get("n") and s["key"][1] == int(h.get("d", 0)) and s["i0"] is not None
                 and abs(s["i0"] - h.get("i0", 1e9)) <= 0.15 and s["dord"] <= dord
                 and (not s["ws"] or s["ws"][-1]["k"] == wk)]
        if len(cands) > 1 and "v" in h:
            cands.sort(key=lambda s: abs(s["ws"][-1]["v"] - h["v"]) if s["ws"] else 1e9)
        if not cands:
            continue
        s = cands[0]
        s["hist"] = hr
        bad = []
        for X in (4, 9, 13):
            if not all(("c%d%s" % (X, f)) in h for f in "dtn"):
                continue
            reached = int(h.get("cf", 0)) < X <= wk
            ck = s["ck"].get(X)
            if reached and ck is not None:
                for f, name, tol in (("d", "dv", 0.15), ("t", "at", 0.02), ("n", "an", 0.02)):
                    if name in ck["c"] and not close(h["c%d%s" % (X, f)], ck["c"][name], tol):
                        bad.append("c%d%s %.2f vs CKPT %.2f" % (X, f, h["c%d%s" % (X, f)], ck["c"][name]))
            elif not reached:
                for f in "dtn":
                    if abs(h["c%d%s" % (X, f)]) > 1e-9:
                        bad.append("c%d%s=%.2f but checkpoint %d is not reached (cf=%d, wk=%d)" % (
                            X, f, h["c%d%s" % (X, f)], X, int(h.get("cf", 0)), wk))
        if s["hasoc"] and "cf" in h and int(h["cf"]) != 0:
            bad.append("cf=%d on a slot opened by a 3.7 DEC line" % int(h["cf"]))
        if "at" in h and wk > 0 and "tre" in h and not close(h["at"], h["tre"] / wk, tol2(h["at"])):
            bad.append("at %.2f vs tre/wk %.2f" % (h["at"], h["tre"] / wk))
        # S3 3.14.4: Buyers / Producers split (lines without it, and rows marked BP_NA, skip these checks)
        if "buy" in h and "pro" in h:
            if isna(h["buy"]) or isna(h["pro"]):
                st["sp_na"] += 1
            else:
                st["sp"] += 1
                tolb = max(0.05, 1e-4 * abs(h.get("net", 0.0)))
                if "ind" in h and not close(h["ind"], h["buy"] + h["pro"], tolb):
                    bad.append("ind %.2f vs buy + pro %.2f" % (h["ind"], h["buy"] + h["pro"]))
                if "tre" in h and "net" in h and not close(h["net"], h["tre"] + h["buy"] + h["pro"], tolb):
                    bad.append("net %.2f vs tre + buy + pro %.2f" % (h["net"], h["tre"] + h["buy"] + h["pro"]))
                if "ab" in h and wk > 0 and not isna(h["ab"]) and not close(h["ab"], h["buy"] / wk, tol2(h["ab"])):
                    bad.append("ab %.2f vs buy/wk %.2f" % (h["ab"], h["buy"] / wk))
                if s["ws"] and s["ws"][-1]["k"] == wk and end != 1 and all(f in s["ws"][-1]["w"] for f in ("sB", "sPr")):
                    lw = s["ws"][-1]["w"]
                    for f, name in (("buy", "sB"), ("pro", "sPr")):
                        if not close(h[f], lw[name], max(0.05 * wk, 1e-4 * abs(lw[name]))):
                            bad.append("%s %.2f vs last W line %s %.2f" % (f, h[f], name, lw[name]))
            for X in (4, 9, 13):
                reached = int(h.get("cf", 0)) < X <= wk
                ck = s["ck"].get(X)
                for f in "bp":
                    key = "c%d%s" % (X, f)
                    if key not in h:
                        continue
                    if not reached:
                        if abs(h[key]) > 1e-9 and not isna(h[key]):
                            bad.append("%s=%.2f but checkpoint %d is not reached (cf=%d, wk=%d)" % (key, h[key], X, int(h.get("cf", 0)), wk))
                    elif ck is not None and f in ck["c"] and not isna(h[key]) and not close(h[key], ck["c"][f], 0.02):
                        bad.append("%s %.2f vs CKPT %.2f" % (key, h[key], ck["c"][f]))
        if end == 0:
            if wk != FULL_WEEKS:
                bad.append("end 0 needs wk=%d, has %d" % (FULL_WEEKS, wk))
            c26 = s["ck"].get(26)
            if c26 is not None:
                c = c26["c"]
                if "dv" in c and "v" in h and not close(c["dv"], h["v"] - h["i0"], 0.25):
                    bad.append("CKPT 26 dv %.1f vs HIST v - i0 %.1f" % (c["dv"], h["v"] - h["i0"]))
                if "at" in c and "at" in h and not close(c["at"], h["at"], tol2(h["at"]) + 0.01):
                    bad.append("CKPT 26 at %.2f vs HIST at %.2f" % (c["at"], h["at"]))
                if "an" in c and "net" in h and not close(c["an"], h["net"] / wk, tol2(c["an"]) + 0.01):
                    bad.append("CKPT 26 an %.2f vs HIST net/wk %.2f" % (c["an"], h["net"] / wk))
                if "b" in c and "ab" in h and not isna(h["ab"]) and not close(c["b"], h["ab"], tol2(h["ab"]) + 0.01):
                    bad.append("CKPT 26 b %.2f vs HIST ab %.2f" % (c["b"], h["ab"]))
                if "p" in c and "pro" in h and not isna(h["pro"]) and not close(c["p"], h["pro"] / wk, tol2(c["p"]) + 0.01):
                    bad.append("CKPT 26 p %.2f vs HIST pro/wk %.2f" % (c["p"], h["pro"] / wk))
        if s["ws"] and "sw" in h and s["ws"][-1]["sw"] is not None and s["ws"][-1]["k"] == wk and end != 1 \
                and int(h["sw"]) != int(s["ws"][-1]["sw"]):
            bad.append("sw=%d vs last W line %d" % (int(h["sw"]), int(s["ws"][-1]["sw"])))
        if s["hasoc"] and "oc" in h:
            lo, hi = oc_range(s, dord, closing=end in (3, 4, 6))
            if not lo <= int(h["oc"]) <= hi:
                bad.append("oc=%d outside %d..%d" % (int(h["oc"]), lo, hi))
        if end in (3, 4, 6):
            late = [e for e in s["ws"] if e["dord"] >= dord]
            if late:
                st["stale"] += 1
                bad.append("W line for the closed slot in week %d, after the cannot-judge close" % late[0]["k"])
            elif s["ws"] and s["ws"][-1]["k"] != wk:
                bad.append("wk=%d but the last W line is week %d" % (wk, s["ws"][-1]["k"]))
        st["hc"] += 1
        if bad:
            st["hc_bad"] += 1
            bad_new("%s HIST %s %s: %s" % (hr["date"], s["key"][0], "exports" if s["key"][1] else "imports", "; ".join(bad)))

    # ---- no W line of a slot that was open before a week in which the trade law or the market owner changed
    for s in slots:
        if not s["ws"]:
            continue
        first = s["ws"][0]["dord"]
        for e in s["ws"]:
            f = flags.get(e["dord"])
            if f and (f[0] or f[1]) and first < e["dord"]:
                if s["hist"] is not None and e["dord"] >= s["hist"]["dord"] and int(s["hist"]["h"].get("end", 0)) in (3, 4):
                    continue          # already reported with its HIST row
                st["stale"] += 1
                bad_new("%s %s: W line (week %d) in a week with lawchg/ownchg, the slot should have closed (cannot judge)" % (
                    e["date"], e["good"], e["k"]))
    return st, msgs


def main(argv):
    paths = argv or [os.path.join(LOGDIR, "debug.log")]
    st, msgs = check(paths)
    for m in msgs[:60]:
        print(m)
    print("decisions %d, weeks checked %d, mismatches %d; weeks with a Trade Lab ROW %d, input differences %d; history rows %d; cut lines skipped %d" % (
        st["decs"], st["weeks"], st["bad"], st["rows"], st["rowbad"], st["hist"], st.get("cut", 0)))
    print("3.14.4: history rows with the Buyers / Producers split %d (checked), without %d (marked no split; older rows are skipped)" % (st["sp"], st["sp_na"]))
    print("3.7.0: checkpoints checked %d (bad %d); settled-week checks %d (bad %d); other-change checks %d (bad %d); "
          "history checks %d (bad %d); end codes %s; cannot judge: law changed %d, owner changed %d, W lines after a close %d" % (
              st["ckpt"], st["ckpt_bad"], st["sw"], st["sw_bad"], st["oc"], st["oc_bad"], st["hc"], st["hc_bad"],
              ", ".join("%d: %d" % kvp for kvp in sorted(st["ends"].items())) or "none", st["cj3"], st["cj4"], st["stale"]))
    return 1 if st["bad"] or st["nbad"] else 0


# ---------------------------------------------------------------- selftest

def _ds(d):
    return d.strftime("%B %d, %Y").replace(" 0", " ")


def _tr(x, nd):
    f = 10 ** nd
    return "%.*f" % (nd, math.trunc(x * f) / f)


class _Slot:
    """builds consistent import W / CKPT lines for one slot: i0 = 100, l0 = -1000, base price 40"""

    def __init__(self, good, slot, i0=100.0):
        self.good, self.slot, self.i0 = good, slot, i0
        self.s = dict(T=0.0, Gv=0.0, B=0.0, Pr=0.0)
        self.k = 0
        self.sw = 0
        self.pv = None

    def week(self, date, v, oc):
        self.k += 1
        self.sw = self.sw + 1 if self.pv is not None and abs(v - self.pv) < 0.01 else 0
        self.pv = v
        li = -10.0 * v
        T = float("%.2f" % (li + 10.0 * self.i0))
        dP = float("%.5f" % (40.0 * (offset(1000, 1100) - offset(1000, 1100 - (v - self.i0)))))
        part = dict(T=T, Gv=float("%.2f" % (-dP * 100)), B=float("%.2f" % (-dP * 900)), Pr=float("%.2f" % (dP * 900)))
        for f in part:
            self.s[f] = float("%.2f" % (self.s[f] + part[f]))
        self.v = v
        self.oc = oc
        return ("tli W %s %s d=0 slot=%d k=%d v=%.2f bo=1000 so=1100 cons=1000 prod=900 G=100 r=-0.25 li=%.2f pd=0 att=1 "
                "dP=%.5f T=%.2f Gv=%.2f B=%.2f Pr=%.2f sT=%.2f sGv=%.2f sB=%.2f sPr=%.2f ca=0 lim=0 tag=0 sw=%d oc=%d" % (
                    date, self.good, self.slot, self.k, v, li, dP, part["T"], part["Gv"], part["B"], part["Pr"],
                    self.s["T"], self.s["Gv"], self.s["B"], self.s["Pr"], self.sw, oc))

    def vals(self):
        k, s = self.k, self.s
        return (self.v - self.i0, (s["T"] + s["Gv"]) / k, (s["T"] + s["Gv"] + s["B"] + s["Pr"]) / k, s["B"] / k, s["Pr"] / k)

    def ckpt(self, date, cf=0):
        dv, at, an, b, p = self.vals()
        return "tli CKPT %s %s d=0 slot=%d k=%d dv=%s at=%s an=%s b=%s p=%s sw=%d oc=%d cf=%d" % (
            date, self.good, self.slot, self.k, _tr(dv, 1), _tr(at, 2), _tr(an, 2), _tr(b, 2), _tr(p, 2), self.sw, self.oc, cf)


Z6 = "c4b=0.00 c4p=0.00 c9b=0.00 c9p=0.00 c13b=0.00 c13p=0.00"   # unreached checkpoints
NA6 = " ".join("c%d%s=99999999.00" % (X, f) for X in (4, 9, 13) for f in "bp")   # frozen before I 0.9.0


def _scenarios():
    """returns the line groups and a few handles used for the negative tests"""
    P = "[x]: "
    L = []
    D1 = datetime.date(1840, 1, 6)
    dt = lambda k: _ds(D1 + datetime.timedelta(days=7 * (k - 1)))
    # --- scenario 1: a full 26-week slot with checkpoints, a settled run, other decisions inside the window
    sl = _Slot("iron", 1)
    ck = {}
    hist_extra = ""
    for k in range(1, 27):
        d = dt(k)
        L.append("tli WEEK %s I 0.4.0 wk=%d law=0 lawchg=0 owner=1 ownchg=0 open=1" % (d, k))
        if k == 1:
            L.append("tli DEC %s iron imp 3 -> 4 slot=1 rn=4 i0=100 l0=-1000 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
        if k == 3:
            L.append("tli DEC %s coal imp 3 -> 2 slot=2 rn=4 i0=50 l0=-500 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
        if k == 26:
            L.append("tli DEC %s coal exp 3 -> 4 slot=3 rn=4 i0=50 l0=-500 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
        v = 200.0 if k <= 3 else (210.0 if k <= 14 else 215.0)      # settled 0 1 2 | 0 1 .. 10 | 0 1 .. 11
        oc = 0 if k < 3 else (1 if k < 26 else 2)
        L.append(sl.week(d, v, oc))
        if k in CKPTS:
            L.append(sl.ckpt(d))
            ck[k] = sl.vals()
    tre = sl.s["T"] + sl.s["Gv"]
    ind = sl.s["B"] + sl.s["Pr"]
    cf = " ".join("c%d%s=%s" % (X, f, _tr(ck[X][i], 1 if f == "d" else 2)) for X in (4, 9, 13) for i, f in enumerate("dtn"))
    cf += " " + " ".join("c%d%s=%s" % (X, f, _tr(ck[X][3 + i], 2)) for X in (4, 9, 13) for i, f in enumerate("bp"))
    hist1 = ("tli HIST %s d=0 g=23 o=3 n=4 wk=26 tre=%.2f ind=%.2f buy=%.2f pro=%.2f net=%.2f tag=2 end=0 i0=100.0 v=215.0 pk=0 pt=0.00 pw=0.00 "
             "py=0.0 at=%s an=%s ab=%s %s sw=%d oc=2 cf=0" % (dt(26), tre, ind, sl.s["B"], sl.s["Pr"], tre + ind, _tr(tre / 26, 2), _tr((tre + ind) / 26, 2),
                                                                _tr(sl.s["B"] / 26, 2), cf, sl.sw))
    L.append(hist1)
    # --- scenario 2: the trade law changes in week 4 of two open slots (cannot judge, end 3), the law reset opens fresh slots
    E1 = datetime.date(1850, 1, 6)
    et = lambda k: _ds(E1 + datetime.timedelta(days=7 * (k - 1)))
    a, b = _Slot("iron", 1), _Slot("coal", 2)
    stale_line = None
    for k in range(1, 5):
        d = et(k)
        L.append("tli WEEK %s I 0.4.0 wk=%d law=%d lawchg=%d owner=1 ownchg=0 open=2" % (d, k, 0 if k < 4 else 1, 1 if k == 4 else 0))
        if k == 1:
            L.append("tli DEC %s iron imp 3 -> 4 slot=1 rn=4 i0=100 l0=-1000 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
            L.append("tli DEC %s coal imp 3 -> 2 slot=2 rn=4 i0=100 l0=-1000 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=1" % d)
        if k <= 3:
            L.append(a.week(d, 200.0, 1))
            L.append(b.week(d, 200.0 + k, 1))
        else:
            sw_a, sw_b = a.sw, b.sw
            stale_line = copy.deepcopy(a).week(d, 200.0, 1)         # what a slot that did not close would log (negative test)
            L.append("tli HIST %s d=0 g=23 o=3 n=4 wk=3 tre=%.2f ind=%.2f buy=%.2f pro=%.2f net=%.2f tag=6 end=3 i0=100.0 v=200.0 pk=0 pt=0.00 pw=0.00 "
                     "py=0.0 at=%s ab=%s c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 %s sw=%d oc=1 cf=0" % (
                         d, a.s["T"] + a.s["Gv"], a.s["B"] + a.s["Pr"], a.s["B"], a.s["Pr"], sum(a.s.values()), _tr((a.s["T"] + a.s["Gv"]) / 3, 2),
                         _tr(a.s["B"] / 3, 2), Z6, sw_a))
            L.append("tli HIST %s d=0 g=24 o=3 n=2 wk=3 tre=%.2f ind=%.2f buy=%.2f pro=%.2f net=%.2f tag=6 end=3 i0=100.0 v=203.0 pk=0 pt=0.00 pw=0.00 "
                     "py=0.0 at=%s ab=%s c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 %s sw=%d oc=1 cf=0" % (
                         d, b.s["T"] + b.s["Gv"], b.s["B"] + b.s["Pr"], b.s["B"], b.s["Pr"], sum(b.s.values()), _tr((b.s["T"] + b.s["Gv"]) / 3, 2),
                         _tr(b.s["B"] / 3, 2), Z6, sw_b))
            L.append("tli DEC %s iron imp 4 -> 3 slot=1 rn=3 i0=200 l0=-2000 p0=0 law=1 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
            L.append("tli DEC %s coal imp 2 -> 3 slot=2 rn=3 i0=203 l0=-2030 p0=0 law=1 pk=0 pc=0 pt=0 pw=0 py=0 oc=1" % d)
            a2, b2 = _Slot("iron", 1, 200.0), _Slot("coal", 2, 203.0)
            L.append(a2.week(d, 200.0, 1))
            L.append(b2.week(d, 203.0, 1))
    # --- scenario 3: the market owner changes (end 4 takes precedence over lawchg)
    F1 = datetime.date(1860, 1, 6)
    ft = lambda k: _ds(F1 + datetime.timedelta(days=7 * (k - 1)))
    c = _Slot("steel", 1)
    for k in range(1, 4):
        d = ft(k)
        L.append("tli WEEK %s I 0.4.0 wk=%d law=0 lawchg=%d owner=%d ownchg=%d open=1" % (d, k, 1 if k == 3 else 0, 0 if k == 3 else 1, 1 if k == 3 else 0))
        if k == 1:
            L.append("tli DEC %s steel imp 3 -> 4 slot=1 rn=4 i0=100 l0=-1000 p0=0 law=0 pk=0 pc=0 pt=0 pw=0 py=0 oc=0" % d)
        if k <= 2:
            L.append(c.week(d, 150.0, 0))
        else:
            # a row written before I 0.9.0: no split stored (BP_NA everywhere), the checks skip it
            L.append("tli HIST %s d=0 g=30 o=3 n=4 wk=2 tre=%.2f ind=%.2f buy=99999999.00 pro=99999999.00 net=%.2f tag=6 end=4 i0=100.0 v=150.0 pk=0 pt=0.00 pw=0.00 "
                     "py=0.0 at=%s ab=99999999.00 c4d=0.0 c4t=0.00 c4n=0.00 c9d=0.0 c9t=0.00 c9n=0.00 c13d=0.0 c13t=0.00 c13n=0.00 %s sw=%d oc=0 cf=0" % (
                         d, c.s["T"] + c.s["Gv"], c.s["B"] + c.s["Pr"], sum(c.s.values()), _tr((c.s["T"] + c.s["Gv"]) / 2, 2), NA6, c.sw))
    return [P + x for x in L], stale_line, hist1


def selftest():
    import tempfile
    base = 40.0
    on, oc = offset(1000, 1100), offset(1000, 1000)
    dP = base * (on - oc)
    w = "tli W March 3, 1836 iron slot=1 k=1 imp=200 bo=1000 so=1100 cons=1000 prod=900 G=100 ir=-0.25 li=-2000 pd=0 att=1 dP=%.5f T=-1000 Gv=%.2f B=%.2f Pr=%.2f sT=-1000 sGv=%.2f sB=%.2f sPr=%.2f ca=0 lim=0 tag=0" % (
        dP, -dP * 100, -dP * 900, dP * 900, -dP * 100, -dP * 900, dP * 900)
    # export: tariff raised, exports 300 -> 200, buy orders 1100 -> 1000 (now bo = so)
    eon, eoc = offset(1000, 1000), offset(1100, 1000)
    edP = base * (eon - eoc)
    we = "tli W March 3, 1836 iron d=1 slot=2 k=1 v=200 bo=1000 so=1000 cons=1000 prod=900 G=100 r=0.25 li=2000 pd=0 att=1 dP=%.5f T=2000 Gv=%.2f B=%.2f Pr=%.2f sT=2000 sGv=%.2f sB=%.2f sPr=%.2f ca=0 lim=0 tag=0" % (
        edP, -edP * 100, -edP * 900, edP * 900, -edP * 100, -edP * 900, edP * 900)
    L = ["[x]: tli DEC March 3, 1836 iron imp 3 -> 4 slot=1 rn=4 i0=100 l0=-1000 p0=0 law=0", "[x]: " + w,
         "[x]: tli DEC March 3, 1836 iron exp 3 -> 2 slot=2 rn=4 i0=300 l0=0 p0=0 law=0", "[x]: " + we]

    def run(lines):
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        try:
            return check([fh.name])
        finally:
            os.unlink(fh.name)

    st, msgs = run(L)
    ok = st["weeks"] == 2 and st["bad"] == 0 and st["nbad"] == 0 and abs(dP + 3.0) < 1e-9 and abs(edP + 3.0) < 1e-9
    res = {"old build": ok}
    # 3.7.0 scenarios
    S, stale, hist1 = _scenarios()
    st, msgs = run(S)
    res["3.7.0 clean log"] = (st["bad"] == 0 and st["nbad"] == 0 and st["ckpt"] == 4 and st["ckpt_bad"] == 0 and st["sw_bad"] == 0
                              and st["oc_bad"] == 0 and st["hc_bad"] == 0 and st["cj3"] == 2 and st["cj4"] == 1 and st["stale"] == 0
                              and st["ends"] == {0: 1, 3: 2, 4: 1} and st["sw"] > 30 and st["oc"] > 30)
    if not res["3.7.0 clean log"]:
        res["msgs"] = msgs

    def mutate(pred, fn):
        out, hit = [], 0
        for x in S:
            if pred(x) and not hit:
                x, hit = fn(x), 1
            out.append(x)
        assert hit
        return out

    def broken(lines, key):
        s2, m2 = run(lines)
        return s2[key] > 0
    res["bad CKPT dv"] = broken(mutate(lambda x: "CKPT" in x and " k=9 " in x, lambda x: re.sub(r"dv=[-\d.]+", "dv=999.0", x)), "ckpt_bad")
    res["bad CKPT at"] = broken(mutate(lambda x: "CKPT" in x and " k=13 " in x, lambda x: re.sub(r"at=[-\d.]+", "at=1.00", x)), "ckpt_bad")
    res["bad sw"] = broken(mutate(lambda x: " W " in x and "iron" in x and " k=6 " in x, lambda x: re.sub(r"sw=\d+", "sw=7", x)), "sw_bad")
    res["bad oc"] = broken(mutate(lambda x: " W " in x and "iron" in x and " k=10 " in x, lambda x: re.sub(r"oc=\d+", "oc=5", x)), "oc_bad")
    res["bad HIST ckpt"] = broken(mutate(lambda x: "HIST" in x and "wk=26" in x, lambda x: re.sub(r"c13d=[-\d.]+", "c13d=1.0", x)), "hc_bad")
    # S3 3.14.4 split checks
    res["bad CKPT b"] = broken(mutate(lambda x: "CKPT" in x and " k=9 " in x, lambda x: re.sub(r" b=[-\d.]+", " b=999.00", x)), "ckpt_bad")
    res["bad CKPT p"] = broken(mutate(lambda x: "CKPT" in x and " k=4 " in x, lambda x: re.sub(r" p=[-\d.]+", " p=-999.00", x)), "ckpt_bad")
    res["bad HIST buy"] = broken(mutate(lambda x: "HIST" in x and "wk=26" in x, lambda x: re.sub(r" buy=[-\d.]+", " buy=1.00", x)), "hc_bad")
    res["bad HIST ab"] = broken(mutate(lambda x: "HIST" in x and "wk=26" in x, lambda x: re.sub(r" ab=[-\d.]+", " ab=1.00", x)), "hc_bad")
    res["bad HIST c13b"] = broken(mutate(lambda x: "HIST" in x and "wk=26" in x, lambda x: re.sub(r" c13b=[-\d.]+", " c13b=1.00", x)), "hc_bad")
    res["bad HIST c9p"] = broken(mutate(lambda x: "HIST" in x and "wk=26" in x, lambda x: re.sub(r" c9p=[-\d.]+", " c9p=1.00", x)), "hc_bad")
    res["bad HIST b unreached"] = broken(mutate(lambda x: "HIST" in x and "end=3" in x and "g=23" in x, lambda x: x.replace("c4b=0.00", "c4b=5.00")), "hc_bad")
    res["no split rows counted"] = (st["sp"] == 3 and st["sp_na"] == 1)
    old_style = [re.sub(r" (buy|pro|ab)=[-\d.]+| c\d+[bp]=[-\d.]+", "", x) if "HIST" in x or "CKPT" in x else x for x in S]
    old_style = [re.sub(r" [bp]=[-\d.]+", "", x) if "CKPT" in x else x for x in old_style]
    s3, m3 = run(old_style)
    res["lines without the split pass"] = s3["nbad"] == 0 and s3["bad"] == 0 and s3["sp"] == 0 and s3["sp_na"] == 0
    res["bad HIST unreached"] = broken(mutate(lambda x: "HIST" in x and "end=4" in x, lambda x: x.replace("c4t=0.00", "c4t=5.00")), "hc_bad")
    res["bad end 3 tag"] = broken(mutate(lambda x: "HIST" in x and "g=24" in x, lambda x: x.replace("tag=6", "tag=2")), "hc_bad")
    # a slot that keeps logging W lines in the week the trade law changed
    idx = next(i for i, x in enumerate(S) if "DEC" in x and "iron imp 4 -> 3" in x)
    res["W after cannot judge"] = broken(S[:idx] + ["[x]: " + stale] + S[idx:], "stale")
    fails = {k: v for k, v in res.items() if v is not True}
    print(("SELFTEST FAILED %s" % fails) if fails else "SELFTEST PASSED")
    if "msgs" in res:
        print("\n".join(res["msgs"]))
    return 1 if fails else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(main(sys.argv[1:]))
