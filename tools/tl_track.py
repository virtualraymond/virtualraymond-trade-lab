#!/usr/bin/env python3
"""Trade Lab tracker: follow every tariff/subvention level change in tl_capture.log and
compare what really happened with what the advisor forecast.

Usage:
  python tools/tl_track.py [LOG] [--run N | --all] [--good NAME] [--json]
  python tools/tl_track.py --selftest

Offline only. Reads the log (streamed, line by line) and writes nothing.
LOG defaults to the Victoria 3 logs folder (tl_capture.log).
"""
import argparse
import datetime
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    from tl_v2 import ramp_share  # same expected ramp as the forecast engine
except Exception:  # keep the tool usable on its own
    def ramp_share(week):
        if week <= 0:
            return 0.0
        if week >= 13:
            return 0.5
        return 0.20 + 0.30 * (week - 1) / 12.0

DEFAULT_LOG = os.path.expanduser(
    r'~\OneDrive\Documents\Paradox Interactive\Victoria 3\logs\tl_capture.log')
CHECKPOINTS = (4, 8, 13)
BASE_WEEKS = 4
RUN_GAP_DAYS = 60
UNSTABLE = 0.3          # std/mean of baseline volume above this = unstable
BAND_LO, BAND_HI = 0.5, 1.5
LEVEL_NAMES = {0: 'max tariff', 1: 'high tariff', 2: 'low tariff', 3: 'no tariff',
               4: 'low subvention', 5: 'high subvention', 6: 'max subvention'}

LINE = re.compile(r'^\[\d\d:\d\d:\d\d\].*?: tl (ROW|DES|LVL|WEEK|WORLD|FCAST) '
                  r'([A-Z][a-z]+ \d+, \d+) (.*)$')
KV = re.compile(r'(\w+)=(\S*)')


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def kvs(text):
    return {k: num(v) for k, v in KV.findall(text)}


def pdate(s):
    return datetime.datetime.strptime(s, '%B %d, %Y').date()


def money(x):
    return '%s%s' % ('-' if x < 0 else '', '\u00a3{:,.0f}'.format(abs(x)))


def lvl(n):
    return LEVEL_NAMES.get(int(n), 'level %d' % n) if n is not None else '?'


# ---------------------------------------------------------------- parsing

class Run:
    def __init__(self, n):
        self.n = n
        self.weeks = []       # dict(date, rows, des, world)
        self.events = []      # dict(date, good, dir, old, new, fc)

    def span(self):
        return self.weeks[0]['date'], self.weeks[-1]['date']


def parse_log(lines):
    """Stream lines; return list of Run. Rows/DES/WORLD are buffered until their WEEK line."""
    runs = []
    cur = None
    prev = None
    rows, des, world = {}, {}, {}
    pend = []          # LVL events waiting for the next WEEK to know their run
    pend_fc = []
    for line in lines:
        if ' tl ' not in line:
            continue
        m = LINE.match(line.rstrip('\r\n'))
        if not m:
            continue
        kind, ds, rest = m.groups()
        try:
            d = pdate(ds)
        except ValueError:
            continue
        if kind == 'ROW':
            p = rest.split(None, 1)
            if len(p) == 2:
                rows[p[0]] = kvs(p[1])
        elif kind == 'DES':
            p = rest.split(None, 2)
            if len(p) == 3 and p[1] in ('i', 'e'):
                kv = kvs(p[2])
                if kv.get('rev') is not None:
                    des.setdefault((p[0], p[1]), []).append(kv)
        elif kind == 'WORLD':
            p = rest.split(None, 1)
            if len(p) == 2:
                world[p[0]] = kvs(p[1])
        elif kind == 'LVL':
            mm = re.match(r'(\S+) (imp|exp) (-?\d+) -> (-?\d+)', rest)
            if mm:
                pend.append(dict(date=d, good=mm.group(1), dir=mm.group(2),
                                 old=int(mm.group(3)), new=int(mm.group(4)), fc=None))
        elif kind == 'FCAST':
            p = rest.split(None, 2)
            if len(p) == 3 and p[1] in ('imp', 'exp'):
                kv = kvs(p[2])
                kv.update(date=d, good=p[0], dir=p[1])
                pend_fc.append(kv)
        elif kind == 'WEEK':
            new = prev is None or d <= prev or (d - prev).days > RUN_GAP_DAYS
            if new:
                # events logged just after the last week of the old run belong to it
                if cur is not None and pend:
                    stay = [e for e in pend if 0 <= (e['date'] - prev).days <= 7]
                    cur.events.extend(stay)
                    pend = [e for e in pend if e not in stay]
                attach(cur, pend_fc, only_cur=True)
                cur = Run(len(runs) + 1)
                runs.append(cur)
            cur.events.extend(pend)
            pend = []
            attach(cur, pend_fc)
            pend_fc = []
            cur.weeks.append(dict(date=d, rows=compact_rows(rows), des=compact_des(des),
                                  world={g: v.get('wp') for g, v in world.items()}))
            rows, des, world = {}, {}, {}
            prev = d
    if cur is not None and pend:
        cur.events.extend(pend)
        attach(cur, pend_fc)
    return runs


def attach(run, fcs, only_cur=False):
    """Give each FCAST to the matching level change (same good, direction, day)."""
    if run is None:
        return
    for fc in list(fcs):
        for e in run.events:
            if (e['fc'] is None and e['good'] == fc['good'] and e['dir'] == fc['dir']
                    and e['date'] == fc['date']):
                e['fc'] = fc
                fcs.remove(fc)
                break


def compact_rows(rows):
    out = {}
    for g, kv in rows.items():
        out[g] = {k: kv.get(k) for k in ('imp', 'exp', 'pd', 'tx', 'sh')}
    return out


def compact_des(des):
    """Merge several hubs of one good/direction into one record."""
    out = {}
    for key, lst in des.items():
        vol = sum((x.get('vol') or 0) for x in lst)
        if vol > 0:
            rev = sum((x.get('rev') or 0) * (x.get('vol') or 0) for x in lst) / vol
        else:
            rev = sum((x.get('rev') or 0) for x in lst) / len(lst)
        out[key] = dict(rev=rev, vol=vol,
                        tq=max((x.get('tq') or 0) for x in lst),
                        cap=max((x.get('cap') or 0) for x in lst) if any(x.get('cap') is not None for x in lst) else None,
                        capu=max((x.get('capu') or 0) for x in lst) if any(x.get('capu') is not None for x in lst) else None)
    return out


# ---------------------------------------------------------------- analysis

def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def std(xs):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def vol_of(w, good, d):
    r = w['rows'].get(good)
    return None if r is None else r.get('imp' if d == 'imp' else 'exp')


def des_of(w, good, d):
    return w['des'].get((good, 'i' if d == 'imp' else 'e'))


def track(run, runs, ev):
    g, d = ev['good'], ev['dir']
    D = ev['date']
    before = [w for w in run.weeks if w['date'] < D][-BASE_WEEKS:]
    after = [w for w in run.weeks if w['date'] > D]
    fc = ev['fc']
    out = dict(run=run.n, good=g, dir=d, date=str(D), old=ev['old'], new=ev['new'],
               old_name=lvl(ev['old']), new_name=lvl(ev['new']),
               forecast=None, baseline=None, checkpoints=[], note=None)
    if fc:
        out['forecast'] = {k: fc.get(k) for k in ('yc', 'Tc', 'Imm', 'Dn', 'target', 'vr')}

    vols = [vol_of(w, g, d) for w in before]
    vols = [v for v in vols if v is not None]
    base = None
    base_problem = None
    if len(vols) < 2:
        base_problem = 'there were fewer than 2 weeks of history before the change'
    else:
        m = mean(vols)
        s = std(vols)
        if (m == 0 and s > 0) or (m > 0 and s / m > UNSTABLE):
            base_problem = 'the volume was unstable in the 4 weeks before the change'
        base = dict(vol=m, vol_std=s, weeks=len(vols),
                    tx=mean([w['rows'].get(g, {}).get('tx') for w in before]),
                    pd=mean([w['rows'].get(g, {}).get('pd') for w in before]),
                    rev=mean([(des_of(w, g, d) or {}).get('rev') for w in before]),
                    wp=mean([w['world'].get(g) for w in before]),
                    tq=mean([(des_of(w, g, d) or {}).get('tq') for w in before]))
        out['baseline'] = base

    later = [e for e in run.events if e is not ev and e['good'] == g and e['date'] >= D
             and not (e['date'] == D and e['dir'] == d and run.events.index(e) < run.events.index(ev))]
    reloaded = any(r.n > run.n for r in runs)

    cum_prev = 0.0
    cum_ramp = 0.0
    last = 0
    for n in CHECKPOINTS:
        cp = dict(week=n, verdict=None, why=None)
        if len(after) < n:
            cp['verdict'] = 'not reached'
            cp['why'] = ('the run was cut by a save reload before week %d' % n) if reloaded \
                else 'the log ends before week %d' % n
            out['checkpoints'].append(cp)
            continue
        win = after[:n]
        end = win[-1]['date']
        tail = [w for w in win[-3:] if w['rows'].get(g)] or win[-2:]
        # actuals
        a = dict()
        if base is not None:
            v_now = mean([vol_of(w, g, d) for w in tail])
            a['vol_now'] = v_now
            a['vol_change'] = None if v_now is None else v_now - base['vol']
            txs = [w['rows'].get(g, {}).get('tx') for w in win]
            have = [t for t in txs if t is not None]
            if base['tx'] is not None and len(have) * 2 >= n:
                a['tx_per_week'] = mean(have[-4:]) - base['tx']
                # weeks the log skipped are filled in with the average of the weeks we have
                a['treasury_cum'] = (mean(have) - base['tx']) * n
            pds = mean([w['rows'].get(g, {}).get('pd') for w in tail])
            a['pd_change'] = None if (pds is None or base['pd'] is None) else pds - base['pd']
            revs = mean([(des_of(w, g, d) or {}).get('rev') for w in tail])
            a['rev_now'] = revs
            a['rev_before'] = base['rev']
            wps = mean([w['world'].get(g) for w in tail])
            a['wp_now'] = wps
            a['wp_change_pct'] = (None if (wps is None or not base['wp']) else 100.0 * (wps - base['wp']) / base['wp'])
            caps = [des_of(w, g, d) for w in tail]
            capfull = [c for c in caps if c and c.get('cap') and c.get('capu') is not None]
            a['cap_full'] = bool(capfull) and mean([c['capu'] / c['cap'] for c in capfull]) >= 0.9
            a['shortage'] = (mean([w['rows'].get(g, {}).get('sh') for w in tail]) or 0) > 0.05
        cp['actual'] = a
        cp['date'] = str(end)

        # blockers, in order
        inwin = [e for e in later if D < e['date'] <= end or (e['date'] == D)]
        same_dir = [e for e in inwin if e['dir'] == d]
        other_dir = [e for e in inwin if e['dir'] != d]
        blocker = None
        if same_dir:
            e = same_dir[0]
            blocker = 'another %s change on %s happened on %s (%s to %s)' % (
                'import' if d == 'imp' else 'export', g, e['date'], lvl(e['old']), lvl(e['new']))
        elif base_problem:
            blocker = base_problem
        elif not fc:
            blocker = 'no forecast was logged'
        elif fc.get('yc') is None:
            blocker = 'the forecast had no volume number'
        if blocker:
            cp['verdict'] = 'cannot tell'
            cp['why'] = blocker
        else:
            step = base['tq'] or (des_of(win[-1], g, d) or {}).get('tq') or 1.0
            step = max(step, 1.0)
            yc = fc['yc']
            exp_v = yc * ramp_share(n)
            act = a.get('vol_change')
            cp['expected_vol_change'] = exp_v
            if act is None:
                cp['verdict'] = 'cannot tell'
                cp['why'] = 'volume data is missing after the change'
            elif abs(yc) < 1e-9:
                if abs(act) < step:
                    cp['verdict'] = 'as predicted: no change'
                else:
                    cp['verdict'] = 'unexpected move'
                    cp['why'] = 'no change was forecast but volume moved by %+.0f' % act
            elif act * yc < 0 and abs(act) > step:
                cp['verdict'] = 'wrong direction'
            else:
                ratio = act / exp_v if exp_v else 0
                cp['ratio'] = ratio
                cp['verdict'] = 'behind' if ratio < BAND_LO else ('ahead' if ratio > BAND_HI else 'on track')
            if cp['verdict'] in ('behind', 'wrong direction'):
                cp['reasons'] = reasons(d, a)
        # treasury
        tr = None
        if fc and fc.get('Tc') is not None and a.get('treasury_cum') is not None and not same_dir and not base_problem:
            if other_dir:
                tr = dict(verdict='cannot tell', why='the %s side of %s also changed on %s' % (
                    'export' if d == 'imp' else 'import', g, other_dir[0]['date']))
            else:
                share = sum(ramp_share(k) for k in range(1, n + 1)) / sum(ramp_share(k) for k in range(1, 14))
                exp_cum = fc['Tc'] * share
                diff = a['treasury_cum'] - exp_cum
                tol = max(0.1 * abs(exp_cum), 1.0)
                if abs(diff) <= tol:
                    word = 'treasury about as predicted'
                elif diff > 0:
                    word = 'treasury better than predicted by %s' % money(diff)
                else:
                    word = 'treasury worse than predicted by %s' % money(-diff)
                tr = dict(verdict=word, expected_cum=exp_cum, actual_cum=a['treasury_cum'], diff=diff)
        cp['treasury'] = tr
        out['checkpoints'].append(cp)
    return out


def reasons(d, a):
    r = []
    rev, rev0 = a.get('rev_now'), a.get('rev_before')
    if rev is not None and (rev <= 0 or (rev0 is not None and rev0 > 0 and rev < 0.1 * rev0)):
        r.append('traders earn almost nothing or lose money on this good now')
    wpc = a.get('wp_change_pct')
    if wpc is not None and ((d == 'imp' and wpc > 3) or (d == 'exp' and wpc < -3)):
        r.append('the world price moved against us (%+.0f%%)' % wpc)
    if a.get('cap_full'):
        r.append('trade capacity is full')
    if a.get('shortage'):
        r.append('there is a shortage')
    return r or ['unknown']


# ---------------------------------------------------------------- output

def fnum(x, f='%.0f'):
    return '-' if x is None else f % x


def render(tracked, runs_info):
    out = []
    for t in sorted(tracked, key=lambda t: (t['date'], t['run']), reverse=True):
        head = '%s %s: %s -> %s on %s (run %d)' % (
            t['good'], 'imports' if t['dir'] == 'imp' else 'exports', t['old_name'], t['new_name'], t['date'], t['run'])
        out.append(head)
        f = t['forecast']
        if f:
            out.append('  forecast: volume change %s, treasury over 13 weeks %s, advisor wanted %s' % (
                fnum(f.get('yc'), '%+.1f'), money(f['Tc']) if f.get('Tc') is not None else '-',
                lvl(f['target']) if f.get('target') is not None else '-'))
        else:
            out.append('  forecast: none logged')
        b = t['baseline']
        if b:
            out.append('  before (avg of %d weeks): volume %s, tariff balance %s a week, price offset %s' % (
                b['weeks'], fnum(b['vol']), money(b['tx']) if b['tx'] is not None else '-', fnum(b['pd'], '%+.3f')))
        else:
            out.append('  before: not enough history')
        for cp in t['checkpoints']:
            n = cp['week']
            if cp['verdict'] == 'not reached':
                out.append('  week %d: not reached (%s)' % (n, cp['why']))
                continue
            a = cp['actual']
            if not a:
                out.append('  week %d: cannot tell (%s)' % (n, cp.get('why')))
                continue
            bits = []
            if a.get('vol_change') is not None:
                bits.append('volume %+.0f' % a['vol_change'])
            if a.get('tx_per_week') is not None:
                bits.append('treasury %s a week, %s so far' % (money(a['tx_per_week']), money(a['treasury_cum'])))
            if a.get('pd_change') is not None:
                bits.append('price offset %+.3f' % a['pd_change'])
            if a.get('rev_now') is not None:
                bits.append('trader earnings %s' % fnum(a['rev_now'], '%.1f'))
            if a.get('wp_change_pct') is not None:
                bits.append('world price %+.1f%%' % a['wp_change_pct'])
            v = cp['verdict']
            line = '  week %d: %s' % (n, '; '.join(bits) if bits else 'no data')
            out.append(line)
            word = v + (' (%s)' % cp['why'] if cp.get('why') and v in ('cannot tell', 'unexpected move') else '')
            if 'expected_vol_change' in cp:
                word += ' [expected volume %+.1f]' % cp['expected_vol_change']
            tr = cp.get('treasury')
            if tr:
                word += '; ' + (tr['verdict'] + (' (%s)' % tr['why'] if tr.get('why') else ''))
            out.append('     verdict: ' + word)
            if cp.get('reasons'):
                out.append('     likely reason: ' + '; '.join(cp['reasons']))
        out.append('')
    return out


# ---------------------------------------------------------------- main

def choose(runs, args):
    if args.all:
        return runs
    if args.run is not None:
        return [r for r in runs if r.n == args.run]
    return runs[-1:]


def analyse(lines, args):
    runs = parse_log(lines)
    tracked = []
    for r in choose(runs, args):
        for ev in r.events:
            if args.good and ev['good'] != args.good:
                continue
            tracked.append(track(r, runs, ev))
    return runs, tracked


def run_label(r):
    a, b = r.span()
    return 'run %d: %s to %s, %d weeks, %d level changes' % (r.n, a, b, len(r.weeks), len(r.events))


def main(argv=None):
    ap = argparse.ArgumentParser(description='Track Trade Lab level changes against their forecasts.')
    ap.add_argument('log', nargs='?', default=DEFAULT_LOG)
    ap.add_argument('--run', type=int)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--good')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--selftest', action='store_true')
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    if not os.path.isfile(args.log):
        print('log not found: %s' % args.log, file=sys.stderr)
        return 1
    with open(args.log, 'r', encoding='utf-8', errors='replace') as fh:
        runs, tracked = analyse(fh, args)
    if args.json:
        print(json.dumps(dict(runs=[dict(run=r.n, start=str(r.span()[0]), end=str(r.span()[1]),
                                         weeks=len(r.weeks), changes=len(r.events)) for r in runs],
                              changes=tracked), indent=1, default=str))
        return 0
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if not runs:
        print('No weekly data found in the log.')
        return 0
    sel = choose(runs, args)
    print('Level change tracker. Showing %s.' % ('; '.join('run %d (%s to %s)' % (r.n, r.span()[0], r.span()[1]) for r in sel) or 'nothing'))
    if not tracked:
        print('No level changes found in the selected run(s). Runs with changes:')
        for r in runs:
            if r.events:
                print('  ' + run_label(r))
        print('Use --run N or --all.')
        return 0
    print('\n'.join(render(tracked, runs)))
    return 0


# ---------------------------------------------------------------- selftest

def selftest():
    """Synthetic log: one run of 20 weeks plus a second run (a reload) cutting a late change."""
    L = []
    t0 = datetime.date(1900, 1, 6)
    goods = {
        # good: (direction, base volume, per-week volume series after change(week index n -> volume))
        'ahead':   ('imp', 100, lambda n: 100 + 30 * min(n, 13) / 13 * 2.0),
        'behind':  ('imp', 100, lambda n: 100 + 2),
        'ontrack': ('imp', 100, lambda n: 100 + 40 * ramp_share(min(n, 13))),
        'wrong':   ('imp', 100, lambda n: 100 - 15),
        'overlap': ('imp', 100, lambda n: 100 + 20),
        'nofc':    ('imp', 100, lambda n: 100 + 20),
        'noisy':   ('imp', 100, lambda n: 100 + 20),
        'flat':    ('imp', 100, lambda n: 100 + 1),
    }
    change_wk = 6   # change happens after week 6
    total = 20

    def date(i):
        return t0 + datetime.timedelta(days=7 * i)

    def ds(d):
        return d.strftime('%B %d, %Y').replace(' 0', ' ')

    def pre(kind, d, rest):
        return '[00:00:00][x.cpp:1]: f.txt:1: tl %s %s %s' % (kind, ds(d), rest)

    for i in range(1, total + 1):
        d = date(i)
        for g, (dr, b, f) in goods.items():
            n = i - change_wk
            if g == 'noisy' and i <= change_wk:
                v = [100, 30, 180, 60][i % 4]
            else:
                v = f(n) if n > 0 else b
            if g == 'behind' and n > 0:
                revx, wp = -1.0, 60.0 * 1.08
            else:
                revx, wp = 5.0, 60.0
            tx = 10.0 if n <= 0 else 10.0 + (v - b) * 0.5
            L.append(pre('ROW', d, '%s il=3 el=3 imp=%d exp=0 pd=0.1 tx=%.2f sh=0.000' % (g, v, tx)))
            L.append(pre('DES', d, '%s i hub=x y rev=%.2f tq=4 r=0.1 vol=%d cap=100 capu=40' % (g, revx, v)))
            L.append(pre('WORLD', d, '%s wp=%.2f wim=1 wex=1 wbal=0' % (g, wp)))
        L.append(pre('WEEK', d, 'S1 1.3 00:00 wk=%d' % i))
        if i == change_wk:
            for g, (dr, b, f) in goods.items():
                L.append(pre('LVL', d + datetime.timedelta(days=2), '%s imp 3 -> 2' % g))
                if g != 'nofc':
                    yc = {'flat': 0.0, 'wrong': 40.0}.get(g, 40.0)
                    L.append(pre('FCAST', d + datetime.timedelta(days=2),
                                 '%s imp from=3 to=2 target=2 vr=1 x=1 age=0 yc=%.2f Tc=%.2f Imm=1.00 Dn=0.00' % (g, yc, 100.0)))
        if i == change_wk + 3:
            L.append(pre('LVL', d + datetime.timedelta(days=1), 'overlap imp 2 -> 1'))
        if i == 18:
            L.append(pre('LVL', d + datetime.timedelta(days=1), 'ahead exp 3 -> 4'))
    # second run, a reload far later
    for i in range(1, 4):
        d = datetime.date(1905, 1, 6) + datetime.timedelta(days=7 * i)
        L.append(pre('ROW', d, 'ahead il=3 el=3 imp=100 exp=0 pd=0.1 tx=1 sh=0'))
        L.append(pre('WEEK', d, 'S1 1.3 00:00 wk=%d' % i))
        if i == 1:
            L.append(pre('LVL', d + datetime.timedelta(days=1), 'ahead imp 3 -> 2'))
    runs = parse_log(L)
    ok = []

    def check(name, cond):
        ok.append(cond)
        print('%-12s %s' % (name, 'ok' if cond else 'FAIL'))

    a = argparse.Namespace(run=1, all=False, good=None)
    _, tr = analyse(L, a)
    by = {}
    for t in tr:
        by.setdefault(t['good'], []).append(t)

    def v(g, wk, idx=0):
        for cp in by[g][idx]['checkpoints']:
            if cp['week'] == wk:
                return cp
    check('runs', len(runs) == 2)
    check('ahead', v('ahead', 13)['verdict'] == 'ahead')
    check('behind', v('behind', 4)['verdict'] == 'behind' and 'unknown' not in v('behind', 4)['reasons'])
    check('on track', v('ontrack', 13)['verdict'] == 'on track')
    check('wrong dir', v('wrong', 8)['verdict'] == 'wrong direction')
    ov = [t for t in by['overlap'] if t['old'] == 3][0]
    check('overlap', [c for c in ov['checkpoints'] if c['week'] == 8][0]['verdict'] == 'cannot tell'
          and 'another import change' in [c for c in ov['checkpoints'] if c['week'] == 8][0]['why'])
    _, tr2 = analyse(L, argparse.Namespace(run=2, all=False, good=None))
    c2 = tr2[0]['checkpoints'][0]
    check('too early', c2['verdict'] == 'not reached' and 'log ends' in c2['why'])
    check('no forecast', v('nofc', 4)['verdict'] == 'cannot tell' and 'no forecast' in v('nofc', 4)['why'])
    check('noisy base', v('noisy', 4)['verdict'] == 'cannot tell' and 'unstable' in v('noisy', 4)['why'])
    check('as predicted', v('flat', 4)['verdict'] == 'as predicted: no change')
    check('treasury', v('ahead', 13)['treasury'] is not None)
    # reload cut: run 1 has 20 weeks, change at 6 reaches week 13. Make a late change cut by reload.
    cutc = [c for c in [t for t in by['ahead'] if t['dir'] == 'exp'][0]['checkpoints'] if c['week'] == 4][0]
    check('reload cut', cutc['verdict'] == 'not reached' and 'reload' in cutc['why'])
    text = '\n'.join(render(tr, runs))
    check('render', 'ahead' in text and '\u2014' not in text)
    print('SELFTEST %s' % ('PASSED' if all(ok) else 'FAILED'))
    return 0 if all(ok) else 1


if __name__ == '__main__':
    sys.exit(main())
