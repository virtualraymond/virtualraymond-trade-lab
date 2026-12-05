#!/usr/bin/env python3
"""Trade Lab replay: score tl_v2.classify against the level changes seen in tl_capture.log.

Usage: python tools/tl_replay.py <tl_capture.log> [--csv out.csv]
Offline only; reads the log, touches nothing else.
"""
import csv
import datetime
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tl_v2  # noqa: E402

LINE = re.compile(r'^\[(\d\d:\d\d:\d\d)\].*?: tl (ROW|DES|LVL|WEEK|WORLD) ([A-Z][a-z]+ \d+, \d+) (.*)$')
KV = re.compile(r'(\w+)=(\S*)')
HUB = re.compile(r'hub=(.*?)\s+rev=')
DAY_LIMIT = 120       # judgement call: a DES older than this many game days is not used


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_date(s):
    return datetime.datetime.strptime(s, '%B %d, %Y')


def read_records(path):
    data = open(path, 'rb').read().decode('utf-8', 'replace')
    recs = []
    for i, line in enumerate(data.split('\n')):
        if ' tl ' not in line:
            continue
        m = LINE.match(line.rstrip('\r'))
        if not m:
            continue
        t, kind, ds, rest = m.groups()
        try:
            d = parse_date(ds)
        except ValueError:
            continue
        recs.append((i, t, kind, d, rest))
    return recs


def parse_row(rest):
    parts = rest.split(None, 1)
    if len(parts) < 2:
        return None
    good = parts[0]
    kv = {k: num(v) for k, v in KV.findall(parts[1])}
    for need in ('il', 'el', 'imp', 'exp', 'bo', 'so'):
        if kv.get(need) is None:
            return None
    kv['good'] = good
    return kv


def parse_des(rest):
    parts = rest.split(None, 2)
    if len(parts) < 3 or parts[1] not in ('i', 'e'):
        return None
    good, dr, tail = parts
    kv = {k: num(v) for k, v in KV.findall(tail)}
    mh = HUB.search(tail)
    kv['hubname'] = mh.group(1) if mh else None
    kv['good'] = good
    kv['dir'] = dr
    if kv.get('rev') is None or kv.get('r') is None:
        return None
    return kv


class Run:
    def __init__(self, n):
        self.n = n
        self.weeks = []          # dict(date, idx, time, rows{good:kv})
        self.des = []            # (idx, date, kv)
        self.t0 = None
        self.t1 = None

    def span(self):
        return self.weeks[0]['date'], self.weeks[-1]['date']

    def week_on(self, date):
        for w in self.weeks:
            if w['date'] == date:
                return w
        return None


def build_runs(recs):
    runs = []
    cur = None
    prev = None
    buf_rows, buf_des, buf_t = {}, [], None
    buf_world = {}
    for (i, t, kind, d, rest) in recs:
        if kind == 'WORLD':
            # S3 3.2.1: `tl WORLD <date> <good> wp= wim= wex= wbal=` (tl WMKT lines do not match LINE and are skipped)
            parts = rest.split(None, 1)
            if len(parts) == 2:
                buf_world[parts[0]] = {k: num(v) for k, v in KV.findall(parts[1])}
        elif kind == 'ROW':
            r = parse_row(rest)
            if r:
                buf_rows[r['good']] = r
            if buf_t is None:
                buf_t = t
        elif kind == 'DES':
            r = parse_des(rest)
            if r:
                buf_des.append((i, d, r))
            if buf_t is None:
                buf_t = t
        elif kind == 'WEEK':
            for gname, wv in buf_world.items():
                if gname in buf_rows:
                    for k in ('wp', 'wim', 'wex', 'wbal'):
                        buf_rows[gname][k] = wv.get(k)
            buf_world = {}
            new = prev is None or d <= prev or (d - prev).days > 60
            if new:
                cur = Run(len(runs) + 1)
                runs.append(cur)
                cur.t0 = buf_t or t
            cur.weeks.append(dict(date=d, idx=i, time=t, rows=buf_rows))
            cur.des.extend(buf_des)
            cur.t1 = t
            prev = d
            buf_rows, buf_des, buf_t = {}, [], None
    return runs


def chain_root(runs, k):
    """Earliest run of the unbroken chain of preceding runs that contain run k's first date."""
    d = runs[k].weeks[0]['date']
    j = k - 1
    root = None
    while j >= 0:
        a, b = runs[j].span()
        if a <= d <= b and runs[j].week_on(d) is not None:
            root = j
            j -= 1
        else:
            break
    return root


def find_des(run, good, dr, before_idx, r0, date, maxdays=DAY_LIMIT):
    best = None
    for (i, d, kv) in run.des:
        if i >= before_idx or kv['good'] != good or kv['dir'] != dr:
            continue
        if abs(kv['r'] - r0) > 0.0006:
            continue
        if d > date or (date - d).days > maxdays:
            continue
        if best is None or (d, i) > (best[1], best[0]):
            best = (i, d, kv)
    return best[2] if best else None


def level_key(dr):
    return 'il' if dr == 'i' else 'el'


def rate_key(dr):
    return 'ir' if dr == 'i' else 'er'


def vol_key(dr):
    return 'imp' if dr == 'i' else 'exp'


def find_events(runs):
    evs = []
    for k, run in enumerate(runs):
        W = run.weeks
        # in-run changes
        for c in range(1, len(W)):
            for good, row in W[c]['rows'].items():
                prow = W[c - 1]['rows'].get(good)
                if not prow:
                    continue
                for dr in ('i', 'e'):
                    lk = level_key(dr)
                    if row.get(lk) is not None and prow.get(lk) is not None and row[lk] != prow[lk]:
                        evs.append(dict(run=run, k=k, c=c, good=good, dir=dr, before=prow, after=row,
                                        base_run=run, base_w=c - 1, branch=False))
        # save-branch: first week vs the root of the preceding chain
        if k > 0 and W:
            prev_run = runs[k - 1]
            root = chain_root(runs, k)
            if root is not None:
                bw = prev_run.week_on(W[0]['date'])
                rw = runs[root].week_on(W[0]['date'])
                if bw is not None and rw is not None:
                    for good, row in W[0]['rows'].items():
                        brow, rrow = bw['rows'].get(good), rw['rows'].get(good)
                        if not brow or not rrow:
                            continue
                        for dr in ('i', 'e'):
                            lk = level_key(dr)
                            if None in (row.get(lk), brow.get(lk), rrow.get(lk)):
                                continue
                            if row[lk] != brow[lk] and row[lk] != rrow[lk]:
                                evs.append(dict(run=run, k=k, c=0, good=good, dir=dr, before=rrow, after=row,
                                                base_run=runs[root], base_w=runs[root].weeks.index(rw),
                                                branch=True))
    return evs


def mark_week(W, c, n, minn):
    """Week index for the n-week mark; falls back to the last week >= minn; None if absent."""
    if c + n < len(W):
        return c + n
    if len(W) - 1 >= c + minn:
        return len(W) - 1
    return None


def process(ev):
    run, c, good, dr = ev['run'], ev['c'], ev['good'], ev['dir']
    W = run.weeks
    lk, rk, vk = level_key(dr), rate_key(dr), vol_key(dr)
    b, a = ev['before'], ev['after']
    out = dict(run=run.n, date=W[c]['date'].strftime('%Y-%m-%d'), good=good, dir=dr,
               l0=int(b[lk]), l1=int(a[lk]), branch=ev['branch'])
    out.update(row=None, case='', y_est=None, e0=None, e1=None, pw_p0=None, adv=None, V0=None, tq=None,
               obs8=None, obs13=None, confounded=None, correct='', rate=None, label='', no_trader=False,
               central=None, lo=None, hi=None, scen=None, mark8=None, mark13=None,
               wim=b.get('wim'), wex=b.get('wex'), wbal=b.get('wbal'), ywr=None)
    r0, r1 = b.get(rk), a.get(rk)
    V0 = b.get(vk)
    # DES: baseline run, before the change
    base = ev['base_run']
    bw = base.weeks[ev['base_w']]          # the "before" week (root run's week for a save branch)
    cut = W[0]['idx'] if ev['branch'] else W[c]['idx']
    des = find_des(base, good, dr, cut, r0, bw['date']) if r0 is not None else None
    if des is None or des.get('p0') in (None, 0):
        out['no_trader'] = True
        return out
    P0, tq = des['p0'], des.get('tq')
    pw = des.get('pw')
    out['pw_p0'] = (pw / P0) if (pw and P0) else None
    out['adv'] = des.get('adv')
    out['V0'] = V0
    out['tq'] = tq
    B, S = b['bo'], b['so']
    flag = False
    if b.get('pd') is not None and abs(b['pd'] - 0.75 * tl_v2.g(B, S)) > 0.03:
        flag = True
    inp = dict(dir=dr, P0=P0, B=B, S=S, V0=V0, tq=tq, r0=r0, r1=r1, e0=des['rev'], sh=b.get('sh'),
               price_off_formula=flag)
    res = tl_v2.classify(inp)
    if res.get('y_est') is not None and out['wex'] is not None:
        out['ywr'] = res['y_est'] / max(out['wex'], 1)      # heading volume as a share of what the world sells
    out.update(row=res['row'], case=res['case'], y_est=res.get('y_est'), e0=des['rev'], e1=res.get('e1'),
               rate=res.get('rate'), label=res.get('label'), central=res['central'], lo=res['lo'], hi=res['hi'],
               scen=res.get('scenarios'))
    if res['case'] in ('none', 'unknown'):
        return out
    # outcomes
    i8 = mark_week(W, c, 8, 6)
    i13 = c + 13 if c + 13 < len(W) else None
    if i8 is not None:
        v = W[i8]['rows'].get(good)
        if v and v.get(vk) is not None:
            out['obs8'] = v[vk] - V0
            out['mark8'] = i8 - c
    if i13 is not None:
        v = W[i13]['rows'].get(good)
        if v and v.get(vk) is not None:
            out['obs13'] = v[vk] - V0
            out['mark13'] = 13
    # confounding
    last = i13 if i13 is not None else i8
    conf = False
    if last is not None:
        for key in ('bo', 'prod'):
            x0 = b.get(key)
            if x0:
                for j in range(max(c - 1, 0) if not ev['branch'] else 0, last + 1):
                    r = W[j]['rows'].get(good)
                    if r and r.get(key) is not None and abs(r[key] / x0 - 1) > 0.15:
                        conf = True
        for j in range(c + 1, last + 1):
            r, pr = W[j]['rows'].get(good), W[j - 1]['rows'].get(good)
            if r and pr and (r.get('il') != pr.get('il') or r.get('el') != pr.get('el')):
                conf = True
    out['confounded'] = conf
    # scoring
    chg = out['obs13'] if out['obs13'] is not None else out['obs8']
    case = res['case']
    tqv = tq if tq and tq > 0 else 1.0
    if chg is None:
        return out
    lastvol = V0 + chg
    if case == 'B':
        out['correct'] = lastvol <= 0.5 * V0
    elif case == 'A':
        out['correct'] = abs(chg) <= tqv
    elif case == 'A0':
        out['correct'] = abs(chg) <= tqv and lastvol < tqv / 2
    elif case == 'D':
        y = out['y_est']
        out['correct'] = (chg * y > 0) and abs(chg) >= tqv
    elif case == 'E':
        v8 = out['obs8']
        out['correct'] = ''     # scored separately
        out['started'] = (v8 is not None and V0 + v8 >= tqv)
    return out


def fmt(x, n=1):
    if x is None:
        return '-'
    if isinstance(x, bool):
        return 'Y' if x else 'n'
    if isinstance(x, float):
        return f'{x:.{n}f}'
    return str(x)


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def main(argv):
    if len(argv) < 1:
        print(__doc__)
        return 2
    path = argv[0]
    csvp = argv[argv.index('--csv') + 1] if '--csv' in argv else None
    recs = read_records(path)
    runs = build_runs(recs)
    print(f'{len(recs)} tl records, {len(runs)} runs')
    print('run  real start-end       game first..last         weeks')
    for r in runs:
        a, b = r.span()
        print(f'{r.n:>3}  {r.t0}-{r.t1}  {a:%Y-%m-%d}..{b:%Y-%m-%d}  {len(r.weeks)}')
    evs = find_events(runs)
    results = [process(e) for e in evs]
    nt = sum(1 for r in results if r['no_trader'])
    print(f'\nevents: {len(results)}; no trader data: {nt}')
    shown = [r for r in results if not r['no_trader']]
    hdr = ('run date       good           d lv   row case  y_est   e0     e1     pw/p0 adv    V0     '
           'obs8   obs13  conf wim    wex    wbal   ywr    ok')
    print(hdr)
    for r in shown:
        print(f"{r['run']:>3} {r['date']} {r['good'][:14]:<14} {r['dir']} {r['l0']}>{r['l1']} "
              f"{fmt(r['row']):>3} {r['case']:<10} {fmt(r['y_est'],0):>6} {fmt(r['e0'],2):>6} "
              f"{fmt(r['e1'],2):>6} {fmt(r['pw_p0'],2):>5} {fmt(r['adv'],2):>5} {fmt(r['V0'],0):>6} "
              f"{fmt(r['obs8'],0):>6} {fmt(r['obs13'],0):>6} {fmt(r['confounded']):>3} "
              f"{fmt(r['wim'],0):>6} {fmt(r['wex'],0):>6} {fmt(r['wbal'],0):>6} {fmt(r['ywr'],3):>6} "
              f"{fmt(r['correct']) if r['correct'] != '' else ''}"
              + ('  [branch]' if r['branch'] else ''))
    nd = [r for r in results if r['no_trader']]
    if nd:
        print('no trader data: ' + ', '.join(f"{r['run']}:{r['good']}/{r['dir']}/{r['l0']}>{r['l1']}" for r in nd[:40])
              + (' ...' if len(nd) > 40 else ''))

    # hit rates
    def label(r):
        if r['case'] == 'D':
            return f"D{r['row']}"
        return r['case']
    print('\nHit rate by case (scored = has outcome; B, A, A0, D)')
    print('case   all: n ok rate   |  not confounded: n ok rate')
    for cs in ('B', 'A', 'A0', 'D7', 'D8'):
        a = [r for r in shown if label(r) == cs and r['correct'] != '']
        b = [r for r in a if not r['confounded']]
        def f(l):
            ok = sum(1 for r in l if r['correct'])
            return f'{len(l):>3} {ok:>3} {(ok / len(l) if l else float("nan")):5.0%}'
        print(f'{cs:<5}  {f(a)}   |  {f(b)}')
    others = {}
    for r in shown:
        if r['case'] in ('C', 'F', 'cannot_say', 'E', 'none', 'unknown'):
            others[r['case']] = others.get(r['case'], 0) + 1
    print('not scored for hit rate: ' + ', '.join(f'{k}={v}' for k, v in sorted(others.items())))
    for r in shown:
        if r['case'] == 'C':
            print(f"  C observed: run {r['run']} {r['date']} {r['good']} {r['dir']} chg8={fmt(r['obs8'],0)} chg13={fmt(r['obs13'],0)}")

    # case E bands
    print('\nCase E: started (volume >= tq at the 8-week mark) by rate band')
    print('band(e1/P0)   predicted  n  started  freq  | not confounded n started')
    bands = [('(0,0.125]', 0.10), ('(0.125,0.25]', 0.26), ('>0.25', 0.52)]
    es = [r for r in shown if r['case'] == 'E' and r['obs8'] is not None]
    for nm, rate in bands:
        a = [r for r in es if r['rate'] == rate]
        s = sum(1 for r in a if r.get('started'))
        b = [r for r in a if not r['confounded']]
        sb = sum(1 for r in b if r.get('started'))
        print(f'{nm:<13} {rate:>8.2f} {len(a):>3} {s:>7} {(s / len(a) if a else float("nan")):6.0%}  | {len(b)} {sb}')
    for r in es:
        print(f"  E: run {r['run']} {r['date']} {r['good']} {r['dir']} {r['l0']}>{r['l1']} "
              f"e1={fmt(r['e1'],2)} rate={r['rate']} y_est={fmt(r['scen'][1],0) if r['scen'] else '-'} "
              f"obs8={fmt(r['obs8'],0)} obs13={fmt(r['obs13'],0)} started={fmt(r.get('started'))} "
              f"conf={fmt(r['confounded'])}")

    # two worlds
    print('\nTwo worlds: ratio = observed change at last mark / y_est (row 8 and case E, y_est > 0)')
    pts = []
    for r in shown:
        if r['row'] == 8 or r['case'] == 'E':
            y = r['y_est'] if r['row'] == 8 else (r['scen'][1] if r['scen'] else None)
            chg = r['obs13'] if r['obs13'] is not None else r['obs8']
            if y and y > 0 and chg is not None:
                pts.append((r['pw_p0'], r['adv'], chg / y, r))
    pts.sort(key=lambda p: (p[0] is None, p[0] if p[0] is not None else 0))
    print('pw/p0   adv     ratio   run date       good           case conf wim    wex    wbal   ywr')
    for pw, adv, ra, r in pts:
        print(f"{fmt(pw,2):>6} {fmt(adv,3):>7} {ra:7.2f}  {r['run']:>3} {r['date']} {r['good'][:14]:<14} "
              f"{r['case']:<4} {fmt(r['confounded']):>4} {fmt(r['wim'],0):>6} {fmt(r['wex'],0):>6} {fmt(r['wbal'],0):>6} {fmt(r['ywr'],3):>6}")
    for nm, sel in (('all', pts), ('not confounded', [p for p in pts if not p[3]['confounded']])):
        a = [p for p in sel if p[0] is not None]
        b = [p for p in sel if p[1] is not None]
        c1 = pearson([p[0] for p in a], [p[2] for p in a])
        c2 = pearson([p[1] for p in b], [p[2] for p in b])
        print(f'{nm}: n(pw/p0)={len(a)} corr={fmt(c1,2)}; n(adv)={len(b)} corr={fmt(c2,2)}')
    if len(pts) < 8:
        print(f'Only {len(pts)} points (< 8): too few to conclude anything about two worlds.')

    if csvp:
        cols = ['run', 'date', 'good', 'dir', 'l0', 'l1', 'branch', 'row', 'case', 'y_est', 'e0', 'e1', 'pw_p0',
                'adv', 'V0', 'tq', 'obs8', 'mark8', 'obs13', 'confounded', 'correct', 'started', 'rate', 'no_trader',
                'label', 'wim', 'wex', 'wbal', 'ywr']
        with open(csvp, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(cols)
            for r in results:
                w.writerow([r.get(c, '') if r.get(c) is not None else '' for c in cols])
        print(f'wrote {csvp}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
