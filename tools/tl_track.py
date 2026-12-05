#!/usr/bin/env python3
"""Trade Lab tracker: follow every tariff/subvention level change in tl_capture.log and
compare what really happened with what the advisor forecast.

Usage:
  python tools/tl_track.py [LOG] [--run N | --all] [--good NAME] [--json]
  python tools/tl_track.py [LOG] --impact [--run N | --all] [--good NAME] [--weeks] [--json]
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

LINE = re.compile(r'^\[\d\d:\d\d:\d\d\].*?: tl (ROW|DES|LVL|WEEK|WORLD|FCAST|APPLY) '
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
        self.lvls = []        # impact mode: dict(date, good, dir, old, new, scan)
        self.applies = []     # impact mode: dict(date, good, dir, lvl)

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
    pend_lvl, pend_apply = [], []   # impact mode: attach to the run of the next WEEK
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
                pend_lvl.append(dict(date=d, good=mm.group(1), dir=mm.group(2),
                                     old=int(mm.group(3)), new=int(mm.group(4))))
        elif kind == 'APPLY':
            mm = re.match(r'(\S+) (i|e) lvl=(-?\d+)', rest)
            if mm:
                pend_apply.append(dict(date=d, good=mm.group(1), dir=mm.group(2), lvl=int(mm.group(3))))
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
            for e in pend_lvl:
                e['scan'] = len(cur.weeks)
                cur.lvls.append(e)
            for e in pend_apply:
                cur.applies.append(e)
            pend_lvl, pend_apply = [], []
            mlaw = re.search(r'\blaw=(-?[\d.]+)', rest)
            mown = re.search(r'\bowner=(\w+)', rest)
            cur.weeks.append(dict(date=d, rows=compact_rows(rows), des=compact_des(des),
                                  world={g: v.get('wp') for g, v in world.items()},
                                  law=num(mlaw.group(1)) if mlaw else None,
                                  owner=mown.group(1) if mown else None))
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


ROW_KEYS = ('imp', 'exp', 'pd', 'tx', 'sh', 'bo', 'so', 'cons', 'prod', 'G', 'ir', 'il', 'er', 'el')


def compact_rows(rows):
    out = {}
    for g, kv in rows.items():
        out[g] = {k: kv.get(k) for k in ROW_KEYS}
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
        p0s = [x.get('p0') for x in lst if x.get('p0') is not None]
        out[key] = dict(rev=rev, vol=vol, p0=(p0s[0] if p0s else None),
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


# ---------------------------------------------------------------- impact mode

IMPACT_WEEKS = 26
IMPACT_CHECKPOINTS = (4, 9, 13, 26)
LIMIT_TOL = 0.7499


def _world_model():
    import tl_world_model
    return tl_world_model


def dstr(d):
    return '%d %s %d' % (d.day, d.strftime('%B'), d.year)


def sg(x):
    """signed, thousands separators, no currency symbol"""
    if x is None:
        return 'n/a'
    x = round(x)
    if x == 0:
        x = 0
    return '{:+,.0f}'.format(x)


def un(x, f='{:,.0f}'):
    return 'n/a' if x is None else f.format(x)


def impact_decision(run, runs, ev, cost, tqs):
    """Measure one import or export level change. No forecast involved.
    Imports add sell orders at home, exports add buy orders: the counterfactual removes the volume change from that side."""
    wm = _world_model()
    g = ev['good']
    di = ev['dir']                       # 'imp' or 'exp'
    vk = di                              # volume key in the ROW line
    rk = 'ir' if di == 'imp' else 'er'   # signed rate key (tariff +, subvention -)
    dk = 'i' if di == 'imp' else 'e'     # APPLY / DES direction letter
    other = 'exp' if di == 'imp' else 'imp'
    word = 'imports' if di == 'imp' else 'exports'
    oword = 'exports' if di == 'imp' else 'imports'
    s = ev['scan']
    W = run.weeks
    D = ev['date']
    scan = W[s]
    prev = W[s - 1] if s > 0 else None
    dec = dict(run=run.n, good=g, dir=di, old=ev['old'], new=ev['new'], old_name=lvl(ev['old']),
               new_name=lvl(ev['new']), detect_date=str(D), notes=[], flags=[], weeks=[],
               checkpoints=[], baseline=None, base_price=None, closed=None)
    # source and decision date
    ap = [a for a in run.applies if a['good'] == g and a['dir'] == dk and a['lvl'] == ev['new']
          and a['date'] <= D and (prev is None or a['date'] > prev['date'])]
    if ap:
        dd = min(a['date'] for a in ap)
        dec['source'] = 'Trade Lab button'
    elif prev is not None and scan.get('law') is not None and prev.get('law') is not None \
            and scan['law'] != prev['law']:
        dd = D
        dec['source'] = 'law change'
    else:
        dd = D
        dec['source'] = 'changed outside Trade Lab'
        dec['notes'].append('happened during the week before')
    dec['date'] = str(dd)
    dec['date_obj'] = dd
    # baseline
    # baseline = the 4 scans before the detection scan (all of them still had the old level; same rule as the in-game tracker)
    # S3 3.13.2 (review H08): a trade law change resets the in-game ring counts (rn / ern = 0, before the week's decisions and again after the change week
    # was pushed), so the baseline only holds weeks AFTER the last law change at or before the detection scan: W[c + 1 : s], c = the scan that shows the new law.
    c_law = None
    for j in range(s, 0, -1):
        if W[j - 1].get('law') is not None and W[j].get('law') is not None and W[j - 1]['law'] != W[j]['law']:
            c_law = j
            break
    bw = [w for w in W[(c_law + 1 if c_law is not None else 0):s] if w['rows'].get(g) is not None][-BASE_WEEKS:]
    base = cost.get(g)
    if base is None:
        p0s = [(w['des'].get((g, dk)) or {}).get('p0') for w in bw]
        base = mean(p0s)
    dec['base_price'] = base
    b = None
    if bw:
        b = dict(weeks=len(bw), dates=[str(w['date']) for w in bw],
                 vol0=mean([w['rows'][g].get(vk) for w in bw]),
                 tx0=mean([w['rows'][g].get('tx') for w in bw]) or 0.0,
                 li0=mean([(w['rows'][g].get(rk) or 0.0) * (base or 0.0) * (w['rows'][g].get(vk) or 0.0) for w in bw]) or 0.0,
                 pd0=mean([w['rows'][g].get('pd') for w in bw]))
        if b['vol0'] is None:
            b['vol0'] = 0.0
        dec['baseline'] = b
        if len(bw) < BASE_WEEKS:
            dec['flags'].append('short baseline (%d weeks)' % len(bw))
    # window
    nxt = [e for e in run.lvls if e['good'] == g and e['dir'] == di and e['scan'] > s]
    s2 = min(e['scan'] for e in nxt) if nxt else None
    # (end scan, priority, reason); reason 0 full window, 1 changed again, 2 log ends, 3 law changed, 4 owner changed.
    # The in-game tracker closes for "cannot judge" before anything else in that week, so it wins ties.
    ends = [(s + IMPACT_WEEKS - 1, 1, 0), (len(W) - 1, 1, 2)]
    if s2 is not None:
        ends.append((s2 - 1, 1, 1))
    for j in range(s + 1, min(s + IMPACT_WEEKS, len(W))):
        a, c = W[j - 1], W[j]
        if a.get('owner') is not None and c.get('owner') is not None and a['owner'] != c['owner']:
            ends.append((j - 1, 0, 4))     # market owner changed (wins over a law change in the same week)
            break
        if a.get('law') is not None and c.get('law') is not None and a['law'] != c['law']:
            ends.append((j - 1, 0, 3))     # trade law changed
            break
    end, _, why = min(ends)
    if why in (3, 4):
        # the closing scan is not part of the window; checkpoints before it stay
        dec['closed'] = 'cannot judge: %s at week %d' % (
            'trade law changed' if why == 3 else 'market owner changed', end - s + 2)
        dec['cannot_judge'] = 'law' if why == 3 else 'owner'
    elif end == s + IMPACT_WEEKS - 1:
        pass            # full window, no closing note
    elif why == 1:
        e2 = [e for e in nxt if e['scan'] == s2][0]
        dec['closed'] = 'closed: %s level changed again on %s (%s -> %s)' % (word,
            e2['date'], lvl(e2['old']), lvl(e2['new']))
    else:
        reloaded = any(r.n > run.n for r in runs)
        dec['closed'] = 'closed: save reloaded' if reloaded else 'log ends'
    k_end = end - s + 1
    dec['k_end'] = k_end
    # I 0.7.0 (H13 f): another slot of this good in the OTHER direction open at the opening (or opening the same scan), or opened
    # later inside this window, makes this one CANNOT ATTRIBUTE from that week on (in game: ca = 999 on both slots).
    # Offline "open" = the other change is at most IMPACT_WEEKS - 1 scans old and not followed by another change of its own direction.
    ca_from = None
    for e in run.lvls:
        if e['good'] == g and e['dir'] == other and e['scan'] <= end:
            if e['scan'] >= s:
                kk = e['scan'] - s + 1
            else:
                again = any(x['good'] == g and x['dir'] == other and e['scan'] < x['scan'] <= s for x in run.lvls)
                if again or s - e['scan'] >= IMPACT_WEEKS:
                    continue
                kk = 1
            ca_from = kk if ca_from is None else min(ca_from, kk)
            dec['notes'].append('%s level of this good also changed on %s' % (oword[:-1], e['date']))
    dec['ca_reasons'] = []
    if ca_from is not None:
        dec['ca_reasons'].append('%s level of this good also changed' % oword[:-1])
    # I 0.7.0 (H13 g): a full 4-week pre-change ring that is a steady trend (3 steps all up or all down) with |newest - oldest| >= tq
    # is not a baseline: CANNOT ATTRIBUTE from the first week
    ring = [w['rows'][g].get(vk) for w in bw]
    if len(ring) == BASE_WEEKS and all(x is not None for x in ring):
        up = all(ring[i] < ring[i + 1] for i in range(BASE_WEEKS - 1))
        down = all(ring[i] > ring[i + 1] for i in range(BASE_WEEKS - 1))
        if (up or down) and abs(ring[-1] - ring[0]) >= tqs.get(g, 10.0):
            ca_from = 1
            dec['ca_reasons'].append('volume was already trending before the change (%s)' % ', '.join('%.0f' % x for x in ring))
    dec['ca_from'] = ca_from
    for r_ in dec['ca_reasons']:
        dec['flags'].append('cannot attribute: ' + r_)
    # weeks
    facts_only = b is None or base is None
    if b is None:
        dec['tag_reason'] = 'NO BASELINE'
    elif base is None:
        dec['tag_reason'] = 'NO BASE PRICE'
    missing = 0
    mism = 0
    for j in range(s, end + 1):
        k = j - s + 1
        row = W[j]['rows'].get(g)
        if row is None or row.get(vk) is None:
            missing += 1
            continue
        w = dict(k=k, date=str(W[j]['date']), vol=row.get(vk), imp=row.get('imp'), exp=row.get('exp'),
                 tx=row.get('tx'), il=row.get('il'), ir=row.get('ir'), el=row.get('el'), er=row.get('er'), pd=row.get('pd'), bo=row.get('bo'), so=row.get('so'),
                 cons=row.get('cons'), prod=row.get('prod'), G=row.get('G'), flags=[],
                 attributed=False)
        if facts_only:
            dec['weeks'].append(w)
            continue
        tx = row.get('tx')
        if tx is None:
            tx = 0.0
            w['flags'].append('tariff balance missing')
        dvol = w['vol'] - b['vol0']
        # Treasury line of THIS direction only: rate x base price x volume.
        # On tl_capture.log weeks where volume moved and only one direction traded, the game's tx equals this line
        # one week later in 74% (imports) / 59% (exports) of weeks and the same week in 13% / 15%; 7% / 18% match neither.
        # The game's tx (GetMarketTariffsSubventionsBalance) contains both directions of the good, so it is a fact, not the line.
        if row.get(rk) is None:
            w['flags'].append('%s rate unknown' % word[:-1])
        txc = (row.get(rk) or 0.0) * base * w['vol']
        w['tx_calc'] = txc
        T = txc - b['li0']
        w.update(dVol=dvol, T=T)
        if (row.get(other) or 0) == 0 and abs(tx - txc) > max(1.0, 0.01 * abs(txc)):
            mism += 1
            w['flags'].append('game tariff balance differs from rate x base x %s with no %s' % (word, oword))
        bo, so = row.get('bo'), row.get('so')
        Gk = row.get('G')
        if Gk is None:
            Gk = 0.0
            w['flags'].append('government use unknown')
        cons = row.get('cons')
        prod = row.get('prod')
        if cons is None or prod is None:
            w['flags'].append('consumption or production missing')
            cons = cons or 0.0
            prod = prod or 0.0
        w.update(dP=None, Gv=None, B=None, Pr=None, off_now=None, off_cf=None, s_cf=None, b_cf=None)
        if bo is None or so is None or bo < 1 or so < 1:
            w['flags'].append('cannot attribute')
        else:
            off_now = wm.market_offset(bo, so)
            if di == 'imp':
                # without the change: fewer (or more) sell orders
                s_cf = so - dvol
                off_cf = 0.75 if s_cf < 1 else wm.market_offset(bo, s_cf)
                w['s_cf'] = s_cf
            else:
                # without the change: fewer (or more) buy orders
                b_cf = bo - dvol
                off_cf = -0.75 if b_cf < 1 else wm.market_offset(b_cf, so)
                w['b_cf'] = b_cf
            dP = base * (off_now - off_cf)
            w.update(attributed=True, off_now=off_now, off_cf=off_cf, dP=dP,
                     Gv=-dP * Gk, B=-dP * max(cons - Gk, 0.0), Pr=dP * prod)
            if abs(off_now) >= LIMIT_TOL or abs(off_cf) >= LIMIT_TOL:
                w['flags'].append('price at its limit')
        w['treasury'] = T + (w['Gv'] or 0.0)
        w['industry'] = (w['B'] or 0.0) + (w['Pr'] or 0.0)
        w['net'] = w['treasury'] + w['industry']
        dec['weeks'].append(w)
    dec['missing_weeks'] = missing
    dec['tx_mismatch_weeks'] = mism
    # settled weeks: same rule as the in-game sw (first tracked week 0; +1 when the volume moved < 0.01, else back to 0)
    sw, pv = 0, None
    for w in dec['weeks']:
        sw = sw + 1 if pv is not None and abs(w['vol'] - pv) < 0.01 else 0
        pv = w['vol']
        w['sw'] = sw
    dec['settled_weeks'] = sw
    # other changes: level changes of any good/direction inside the window, except this good and direction
    dec['other_changes'] = sum(1 for e in run.lvls
                               if s <= e['scan'] <= end and not (e['good'] == g and e['dir'] == di))
    cps = [c for c in IMPACT_CHECKPOINTS if c <= k_end]
    if k_end < IMPACT_WEEKS and k_end not in cps and why not in (3, 4):
        cps.append(k_end)
    for c in cps:
        dec['checkpoints'].append(impact_checkpoint(dec, c, tqs.get(g, 10.0)))
    dec['final_tag'] = dec['checkpoints'][-1]['tag'] if dec['checkpoints'] else None
    if why in (3, 4):
        dec['final_tag'] = 'CANNOT JUDGE'
    return dec


def impact_checkpoint(dec, k, tq):
    ws = [w for w in dec['weeks'] if w['k'] <= k]
    n = len(ws)
    b = dec['baseline']
    cp = dict(week=k, tracked=n, date=ws[-1]['date'] if ws else None, tag=None, sums=None,
              this_week=None, facts=None)
    if ws:
        last = ws[-1]
        cp['facts'] = dict(
            price_before=(dec['base_price'] * (1 + b['pd0'])
                          if b and dec['base_price'] is not None and b['pd0'] is not None else None),
            price_now=(dec['base_price'] * (1 + last['pd'])
                       if dec['base_price'] is not None and last.get('pd') is not None else None),
            vol_before=b['vol0'] if b else None, vol_now=last['vol'])
    if b is None:
        cp['tag'] = 'NO BASELINE'
        return cp
    if dec['base_price'] is None:
        cp['tag'] = 'NO BASE PRICE'
        return cp
    cur = [w for w in ws if w['k'] == k]
    if cur:
        w = cur[0]
        cp['this_week'] = dict(treasury=w['treasury'], industry=w['industry'], net=w['net'])
    sm = dict(T=0.0, Gv=0.0, B=0.0, Pr=0.0)
    cannot = 0
    for w in ws:
        sm['T'] += w['T']
        if w['attributed']:
            sm['Gv'] += w['Gv']
            sm['B'] += w['B']
            sm['Pr'] += w['Pr']
        else:
            cannot += 1
    sm['treasury'] = sm['T'] + sm['Gv']
    sm['industry'] = sm['B'] + sm['Pr']
    sm['net'] = sm['treasury'] + sm['industry']
    sm['cannot_attribute_weeks'] = cannot
    # S3 3.14.4 (I 0.9.0): Buyers (B) and Producers (Pr) are stored and shown apart; per week = total / weeks tracked (the in-game c<X>t / c<X>b / c<X>p / c<X>n, ab, at, an)
    sm['per_week'] = dict(treasury=sm['treasury'] / n, buyers=sm['B'] / n, producers=sm['Pr'] / n, net=sm['net'] / n)
    cp['sums'] = sm
    if n < 4:
        tag = 'TOO EARLY'
    elif dec.get('ca_from') is not None and dec['ca_from'] <= k or cannot * 2 > n:
        tag = 'CANNOT ATTRIBUTE'     # (H13 f, g: in game ca = 999 from the week it was set; rule 2 x ca > wk)
    else:
        # I 0.7.0 (H13 e): NO EFFECT is judged on the NET per week since the change, not on the direct transfer
        if abs(sm['net']) / n < 1.0:
            tag = 'NO EFFECT'
        elif sm['net'] > 0:
            tag = 'GOOD' if k == IMPACT_WEEKS else 'GOOD SO FAR'
        else:
            tag = 'COSTS MONEY'
    cp['tag'] = tag
    return cp


def impact_analyse(lines, args):
    runs = parse_log(lines)
    cost, tqs = _world_model().goods_table()
    decisions, parked = [], []     # parked stays empty: exports are tracked since 2026-12-05
    skipped = 0
    for r in choose(runs, args):
        for ev in r.lvls:
            if args.good and ev['good'] != args.good:
                continue
            if r.weeks[ev['scan']].get('owner') == 'no':
                skipped += 1
                continue
            decisions.append(impact_decision(r, runs, ev, cost, tqs))
    return runs, decisions, parked, skipped


def impact_summary(decs):
    tags = {}
    tot = dict(treasury=0.0, buyers=0.0, producers=0.0, industry=0.0, net=0.0)
    for d in decs:
        tags[d['final_tag']] = tags.get(d['final_tag'], 0) + 1
        cps = [c for c in d['checkpoints'] if c.get('sums')]
        if cps:
            s = cps[-1]['sums']
            for k, src in (('treasury', 'treasury'), ('buyers', 'B'), ('producers', 'Pr'), ('industry', 'industry'), ('net', 'net')):
                tot[k] += s[src]
    return dict(decisions=len(decs), by_tag=tags, totals=tot)


def impact_render(decs, parked, skipped, weeks=False):
    out = []
    for d in sorted(decs, key=lambda d: (d['date_obj'], d['run']), reverse=True):
        word = 'imports' if d['dir'] == 'imp' else 'exports'
        out.append('%s %s: %s -> %s, %s (%s), run %d' % (
            d['good'].capitalize(), word, d['old_name'], d['new_name'], dstr(d['date_obj']), d['source'], d['run']))
        b = d['baseline']
        if b:
            out.append('  before (%d weeks): %s %s, %s line %s a week, game tariff balance %s a week' % (
                b['weeks'], word, un(b['vol0']), word[:-1], sg(b['li0']), sg(b['tx0'])))
        else:
            out.append('  before: no baseline (NO BASELINE)')
        for cp in d['checkpoints']:
            if cp['sums'] is None:
                f = cp['facts']
                out.append('  week %d: %s%s' % (cp['week'], cp['tag'],
                           (' | facts: %s now %s' % (word, un(f['vol_now']))) if f else ''))
                continue
            sm = cp['sums']
            tw = cp['this_week']
            head = '  week %d:  ' % cp['week']
            if tw:
                head += 'this week  treasury %s  industry %s  net %s | ' % (
                    sg(tw['treasury']), sg(tw['industry']), sg(tw['net']))
            out.append(head + 'since change  treasury %s (tariff line %s, government purchases %s)  '
                       'industry %s (buyers %s, producers %s)  net %s  %s' % (
                           sg(sm['treasury']), sg(sm['T']), sg(sm['Gv']), sg(sm['industry']),
                           sg(sm['B']), sg(sm['Pr']), sg(sm['net']), cp['tag']))
            pw = sm['per_week']
            out.append('           per week: treasury %s  buyers %s  producers %s  net %s' % (
                sg(pw['treasury']), sg(pw['buyers']), sg(pw['producers']), sg(pw['net'])))
            f = cp['facts']
            if f:
                out.append('           facts: price %s -> %s, %s %s -> %s' % (
                    un(f['price_before'], '{:,.1f}'), un(f['price_now'], '{:,.1f}'), word,
                    un(f['vol_before']), un(f['vol_now'])))
        sw = d.get('settled_weeks', 0)
        out.append('  ' + ('Settled: no change in %s for %d weeks' % (word, sw) if sw >= 8 else 'Still moving'))
        oc = d.get('other_changes', 0)
        if oc:
            out.append('  %d other change%s while this was checked' % (oc, '' if oc == 1 else 's'))
        notes = list(d['flags'])
        lim = sum(1 for w in d['weeks'] if 'price at its limit' in w['flags'])
        if lim:
            notes.append('price at its limit in %d weeks' % lim)
        ca = sum(1 for w in d['weeks'] if 'cannot attribute' in w['flags'])
        if ca:
            notes.append('price effect could not be attributed in %d weeks' % ca)
        gu = sum(1 for w in d['weeks'] if 'government use unknown' in w['flags'])
        if gu:
            notes.append('government use unknown in %d weeks' % gu)
        if d.get('tx_mismatch_weeks'):
            notes.append('game tariff balance differs from rate x base x %s in %d weeks with no %s'
                         % (word, d['tx_mismatch_weeks'], 'exports' if d['dir'] == 'imp' else 'imports')
                         + ' (the game usually books it a week late)')
        if d.get('missing_weeks'):
            notes.append('missing weeks: %d' % d['missing_weeks'])
        if d.get('base_price') is None and d['baseline']:
            notes.append('no base price')
        notes += d['notes']
        if d['closed']:
            notes.append(d['closed'])
        if notes:
            out.append('  notes: ' + '; '.join(notes))
        if weeks:
            out.append('  week-by-week:')
            for w in d['weeks']:
                if 'dVol' not in w:
                    out.append('    %2d %s %s %s tariff balance %s' % (
                        w['k'], w['date'], word, un(w['vol']), sg(w['tx'])))
                    continue
                out.append('    %2d %s %s %s change %s T %s dP %s Gv %s B %s Pr %s net %s %s' % (
                    w['k'], w['date'], word, un(w['vol']), sg(w['dVol']), sg(w['T']),
                    un(w['dP'], '{:+,.3f}'), sg(w['Gv']), sg(w['B']), sg(w['Pr']), sg(w['net']),
                    '[' + ', '.join(w['flags']) + ']' if w['flags'] else ''))
        out.append('')
    if parked:
        out.append('Export level changes: exports are not tracked yet (parked)')
        for p in parked:
            out.append('  %s exports: %s -> %s, %s, run %d' % (
                p['good'], lvl(p['old']), lvl(p['new']), p['date'], p['run']))
        out.append('')
    if skipped:
        out.append('%d decision(s) skipped: the player did not own the country at the time (owner=no)' % skipped)
    sm = impact_summary(decs)
    ni = sum(1 for d in decs if d['dir'] == 'imp')
    out.append('SUMMARY: %d decisions (%d imports, %d exports)' % (sm['decisions'], ni, sm['decisions'] - ni))
    for t, c in sorted(sm['by_tag'].items(), key=lambda x: -x[1]):
        out.append('  %-17s %d' % (t, c))
    out.append('  total at last tracked week: treasury %s, buyers %s, producers %s, net %s' % (
        sg(sm['totals']['treasury']), sg(sm['totals']['buyers']), sg(sm['totals']['producers']), sg(sm['totals']['net'])))
    return out


def impact_json(decs, parked, skipped):
    clean = []
    for d in decs:
        c = {k: v for k, v in d.items() if k != 'date_obj'}
        clean.append(c)
    return dict(decisions=clean, parked_exports=parked, skipped_not_owner=skipped,
                summary=impact_summary(decs))


def impact_main(args):
    if not os.path.isfile(args.log):
        print('log not found: %s' % args.log, file=sys.stderr)
        return 1
    with open(args.log, 'r', encoding='utf-8', errors='replace') as fh:
        runs, decs, parked, skipped = impact_analyse(fh, args)
    if args.json:
        print(json.dumps(impact_json(decs, parked, skipped), indent=1, default=str))
        return 0
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    sel = choose(runs, args)
    print('Decision impact tracker. Showing %s.' % ('; '.join('run %d (%s to %s)' % (
        r.n, r.span()[0], r.span()[1]) for r in sel) or 'nothing'))
    print('\n'.join(impact_render(decs, parked, skipped, args.weeks)))
    return 0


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
    ap.add_argument('--impact', action='store_true')
    ap.add_argument('--weeks', action='store_true')
    ap.add_argument('--selftest', action='store_true')
    args = ap.parse_args(argv)
    if args.selftest:
        r1 = selftest()
        r2 = impact_selftest()
        print('ALL SELFTESTS %s' % ('PASSED' if r1 == 0 and r2 == 0 else 'FAILED'))
        return 0 if r1 == 0 and r2 == 0 else 1
    if args.impact:
        return impact_main(args)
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


def impact_selftest():
    wm = _world_model()
    cost, tqs = wm.goods_table()
    good = 'iron'
    base = cost[good]
    tq = tqs[good]
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print('%-22s %s' % (name, 'ok' if cond else 'FAIL'))

    def close(a, b):
        return a is not None and abs(a - b) < 1e-6

    def ds(d):
        return d.strftime('%B %d, %Y').replace(' 0', ' ')

    def line(kind, d, rest):
        return '[00:00:00][x.cpp:1]: f.txt:1: tl %s %s %s' % (kind, ds(d), rest)

    def row(g, **kw):
        v = dict(il=3, el=3, ir=0.0, er=0.0, imp=0, imp_m=0, exp=0, pd=0.0, pd_m=0.0, bo=1000,
                 so=1000, cons=1000, prod=900, sh=0.0, tx=0.0, G=100)
        v.update(kw)
        return '%s ' % g + ' '.join('%s=%s' % (k, x) for k, x in v.items())

    T0 = datetime.date(1836, 1, 6)

    def mk(scans):
        """scans: list of dict(rows={good: kw}, lvl=[(good,dir,old,new)], apply=[(date,good,lvl)],
        law, owner, date). Dates step 7 days unless given."""
        L = []
        d = T0
        for i, sc in enumerate(scans):
            d = sc.get('date', d + datetime.timedelta(days=7) if i else T0)
            for ap in sc.get('apply', []):
                ad, g, lv = ap[:3]
                dr = ap[3] if len(ap) > 3 else 'i'
                L.append(line('APPLY', ad(d) if callable(ad) else ad, '%s %s lvl=%d' % (g, dr, lv)))
            for g, kw in sc.get('rows', {}).items():
                L.append(line('ROW', d, row(g, **kw)))
            for (g, dr, o, n) in sc.get('lvl', []):
                L.append(line('LVL', d, '%s %s %d -> %d' % (g, dr, o, n)))
            extra = ''
            if sc.get('law') is not None:
                extra += ' law=%d ownlaw=1' % sc['law']
            if sc.get('owner'):
                extra += ' owner=%s' % sc['owner']
            L.append(line('WEEK', d, 'S3 3.4.0 00:00 wk=%d%s watched=1 age=1' % (i + 1, extra)))
        return L

    A = argparse.Namespace(run=None, all=True, good=None)

    def ana(scans):
        _, dec, parked, skipped = impact_analyse(mk(scans), A)
        return dec, parked, skipped

    def pre(n=4, **kw):
        r = dict(imp=100, ir=-0.25, tx=-0.25 * base * 100)
        r.update(kw)
        return [dict(rows={good: dict(r)}) for _ in range(n)]

    def post(n, **kw):
        r = dict(imp=200, so=1100, ir=-0.25, tx=-0.25 * base * 200)
        r.update(kw)
        return [dict(rows={good: dict(r)}) for _ in range(n)]

    # 1 hand computed
    sc = pre(4) + post(26)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    dec, _, _ = ana(sc)
    d = dec[0]
    w = d['weeks']
    c1 = len(dec) == 1 and len(w) == 26 and d['baseline']['weeks'] == 4
    for x in w:
        c1 = c1 and close(x['dVol'], 100) and close(x['off_now'], -0.075) and close(x['off_cf'], 0.0) \
            and close(x['dP'], -0.075 * base) and close(x['Gv'], 0.075 * base * 100) \
            and close(x['B'], 0.075 * base * 900) and close(x['Pr'], -0.075 * base * 900) \
            and close(x['T'], -0.25 * base * 100) and 'cannot attribute' not in x['flags'] \
            and not [f for f in x['flags'] if 'tariff balance' in f]
    check('1 hand computed', c1)
    last = d['checkpoints'][-1]
    check('1 tag', [c['week'] for c in d['checkpoints']] == [4, 9, 13, 26] and last['tag'] == 'COSTS MONEY'
          and close(last['sums']['net'], 26 * (-0.25 * base * 100 + 0.075 * base * 100)))
    # S3 3.14.4: Net = Treasury + Buyers + Producers at every checkpoint, per week = total / weeks, and the mirror's split equals the hand numbers
    pwk = all(close(c['sums']['net'], c['sums']['treasury'] + c['sums']['B'] + c['sums']['Pr'])
              and close(c['sums']['per_week']['net'],
                        c['sums']['per_week']['treasury'] + c['sums']['per_week']['buyers'] + c['sums']['per_week']['producers'])
              and close(c['sums']['per_week']['buyers'], c['sums']['B'] / c['tracked']) for c in d['checkpoints'])
    check('1 buyers/producers', pwk and close(last['sums']['per_week']['buyers'], 0.075 * base * 900)
          and close(last['sums']['per_week']['producers'], -0.075 * base * 900)
          and close(last['sums']['per_week']['treasury'], -0.25 * base * 100 + 0.075 * base * 100))
    check('1 settled', d['settled_weeks'] == 25 and d['other_changes'] == 0 and d['closed'] is None)
    txt = '\n'.join(impact_render(dec, [], 0))
    check('1 render settled', 'Settled: no change in imports for 25 weeks' in txt and 'other change' not in txt
          and 'week 26' in txt)

    # 1b a tariff that brings money: GOOD SO FAR before week 26, GOOD at 26
    sc = pre(4) + post(26, ir=0.25, tx=0.25 * base * 200)
    sc[4]['lvl'] = [(good, 'imp', 3, 2)]
    d = ana(sc)[0][0]
    check('1b good only at 26', [c['tag'] for c in d['checkpoints']] == ['GOOD SO FAR'] * 3 + ['GOOD']
          and d['final_tag'] == 'GOOD')

    # 2 apply
    sc = pre(4) + post(26)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    ap_date = T0 + datetime.timedelta(days=7 * 3 + 3)
    sc[4]['apply'] = [(ap_date, good, 4), (T0 + datetime.timedelta(days=7 * 4 - 1), good, 4)]
    d = ana(sc)[0][0]
    check('2 apply', d['source'] == 'Trade Lab button' and d['date'] == str(ap_date)
          and d['weeks'][0]['date'] == str(T0 + datetime.timedelta(days=28)) and d['baseline']['weeks'] == 4
          and d['baseline']['dates'][-1] == str(T0 + datetime.timedelta(days=21)))

    # 3 second import change closes the first
    sc = pre(4) + post(16)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    sc[9]['lvl'] = [(good, 'imp', 4, 5)]
    dec, _, _ = ana(sc)
    d1 = [x for x in dec if x['old'] == 3][0]
    d2 = [x for x in dec if x['old'] == 4][0]
    check('3 closes', d1['k_end'] == 5 and len(d1['weeks']) == 5 and d1['checkpoints'][-1]['week'] == 5
          and any(n.startswith('closed: imports level changed again on') for n in [d1['closed']])
          and d2['baseline']['weeks'] == 4 and d2['baseline']['dates'][0] == str(T0 + datetime.timedelta(days=7 * 5)))

    # 4 export inside window
    sc = pre(4) + post(26)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    sc[7]['lvl'] = [(good, 'exp', 3, 2)]
    dec, parked, _ = ana(sc)
    di = [x for x in dec if x['dir'] == 'imp']
    check('4 export note', len(di) == 1 and len(di[0]['weeks']) == 26 and di[0]['closed'] is None
          and di[0]['other_changes'] == 1
          and any('export level of this good also changed' in n for n in di[0]['notes']) and len(dec) == 2)

    # 5 short baseline / no baseline
    sc = pre(1) + post(26)
    sc[1]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('5 short baseline', d['baseline']['weeks'] == 1 and 'short baseline (1 weeks)' in d['flags'])
    sc = post(26)
    sc[0]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('5 no baseline', d['baseline'] is None and d['checkpoints'][-1]['tag'] == 'NO BASELINE'
          and 'dP' not in d['weeks'][0])

    # 6 untraded
    sc = pre(4, imp=0, tx=0.0, ir=0.0) + post(26, imp=0, so=1000, tx=0.0, ir=0.0)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('6 no effect', d['checkpoints'][-1]['tag'] == 'NO EFFECT')

    # 6b export-side money in the game's tariff balance must not count as an import effect
    sc = pre(4, imp=0, exp=100, tx=270.0, ir=0.0) + post(26, imp=0, exp=150, so=1000, tx=500.0, ir=-0.25)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('6b export tx ignored', d['checkpoints'][-1]['tag'] == 'NO EFFECT' and close(d['weeks'][0]['T'], 0.0))

    # 7 bo = 0
    sc = pre(4) + post(26, bo=0)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('7 cannot attribute', d['checkpoints'][-1]['tag'] == 'CANNOT ATTRIBUTE'
          and d['weeks'][0]['dP'] is None and close(d['weeks'][0]['T'], -0.25 * base * 100))

    # 8 s_cf < 1
    sc = pre(4, imp=0, tx=0.0, ir=0.0) + post(26, imp=100, so=100, ir=0.0, tx=0.0)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    x = d['weeks'][0]
    check('8 supply vanishes', close(x['off_cf'], 0.75) and 'price at its limit' in x['flags'])

    # 9 reload
    sc = pre(4) + post(3)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    sc2 = sc + [dict(rows={good: dict(imp=1)}, date=datetime.date(1830, 1, 6)),
                dict(rows={good: dict(imp=1)})]
    d = ana(sc2)[0][0]
    c = d['checkpoints'][-1]
    check('9 reload', d['closed'] == 'closed: save reloaded' and c['week'] == 3 and c['tag'] == 'TOO EARLY')
    d = ana(sc)[0][0]
    check('9 log ends', d['closed'] == 'log ends')

    # 10 law change
    sc = [dict(s, law=1) for s in pre(4)] + [dict(s, law=2) for s in post(26)]
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('10 law change', d['source'] == 'law change')
    sc = [dict(s, law=1) for s in pre(4) + post(26)]
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('10 outside', d['source'] == 'changed outside Trade Lab' and 'happened during the week before' in d['notes'])

    # 11 export tariff raised: exports fall from 300 to 200, buy orders fall by 100 (bo 1100 -> 1000), rate 0 -> +0.25
    def epre(n=4, **kw):
        r = dict(imp=0, exp=300, bo=1100, er=0.0, tx=0.0)
        r.update(kw)
        return [dict(rows={good: dict(r)}) for _ in range(n)]

    def epost(n, **kw):
        r = dict(imp=0, exp=200, bo=1000, er=0.25, tx=0.25 * base * 200)
        r.update(kw)
        return [dict(rows={good: dict(r)}) for _ in range(n)]
    sc = epre(4) + epost(26)
    sc[4]['lvl'] = [(good, 'exp', 3, 2)]
    sc[4]['apply'] = [(T0 + datetime.timedelta(days=7 * 3 + 2), good, 2, 'e')]
    dec, parked, _ = ana(sc)
    d = dec[0]
    on, oc = 0.0, wm.market_offset(1100, 1000)        # now bo=so; without the change bo would be 1100
    c11 = len(dec) == 1 and d['dir'] == 'exp' and not parked and d['source'] == 'Trade Lab button'
    for x in d['weeks']:
        c11 = c11 and close(x['dVol'], -100) and close(x['b_cf'], 1100) and close(x['off_cf'], oc) \
            and close(x['dP'], base * (on - oc)) and close(x['T'], 0.25 * base * 200) \
            and close(x['Gv'], -x['dP'] * 100) and close(x['B'], -x['dP'] * 900) and close(x['Pr'], x['dP'] * 900) \
            and not [f for f in x['flags'] if 'tariff balance' in f]
    check('11 export hand computed', c11 and close(oc, 0.075) and close(d['weeks'][0]['dP'], -0.075 * base))
    text = '\n'.join(impact_render(dec, parked, 0))
    check('11 export render', 'Iron exports: ' in text and '0 imports, 1 exports' in text and 'parked' not in text)

    # 11b export subvention so large the buy orders without it would vanish
    sc = epre(4, exp=0, bo=100, so=1000, cons=100) + epost(26, exp=900, bo=1000, so=1000, cons=100, er=-0.25,
                                                         tx=-0.25 * base * 900)
    sc[4]['lvl'] = [(good, 'exp', 3, 4)]
    d = ana(sc)[0][0]
    x = d['weeks'][0]
    check('11b buy orders vanish', close(x['b_cf'], 100) and close(x['off_cf'], -0.75) and close(x['dP'], 0.75 * base)
          and 'price at its limit' in x['flags'] and close(x['T'], -0.25 * base * 900))

    # 11c imports present: the game's tx carries both sides, the export line ignores the import side
    sc = epre(4, imp=50, ir=-0.25, tx=-0.25 * base * 50) + epost(26, imp=50, ir=-0.25, tx=0.25 * base * 200 - 0.25 * base * 50)
    sc[4]['lvl'] = [(good, 'exp', 3, 2)]
    d = ana(sc)[0][0]
    check('11c import side ignored', close(d['weeks'][0]['T'], 0.25 * base * 200) and d['tx_mismatch_weeks'] == 0)

    # 11d export decision closed by a later export change, not by an import change
    sc = epre(4) + epost(16)
    sc[4]['lvl'] = [(good, 'exp', 3, 2)]
    sc[8]['lvl'] = [(good, 'imp', 3, 4)]
    sc[10]['lvl'] = [(good, 'exp', 2, 1)]
    dec, _, _ = ana(sc)
    e1 = [x for x in dec if x['dir'] == 'exp' and x['old'] == 3][0]
    check('11d closes on exports', e1['k_end'] == 6 and e1['closed'].startswith('closed: exports level changed again'))

    # owner = no
    sc = pre(4) + post(26)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    sc[4]['owner'] = 'no'
    dec, _, skipped = ana(sc)
    check('owner no skipped', not dec and skipped == 1)

    # render / json smoke
    sc = pre(4) + post(26)
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    dec, parked, skipped = ana(sc)
    txt = '\n'.join(impact_render(dec, parked, skipped, True))
    js = json.dumps(impact_json(dec, parked, skipped), default=str)
    check('render/json', 'week 13' in txt and 'SUMMARY' in txt and 'dVol' in js and '"settled_weeks"' in js
          and '"other_changes"' in js)

    # 12 trade law changes at scan 10 (week 7 of the window): closed as cannot judge, checkpoint 4 stays,
    # the law reset decision of that scan opens a fresh window (and the cannot-judge close wins over "changed again")
    sc = [dict(s, law=1) for s in pre(4) + post(6)] + [dict(s, law=2) for s in post(20)]
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    sc[10]['lvl'] = [(good, 'imp', 4, 3)]
    dec, _, _ = ana(sc)
    d = [x for x in dec if x['old'] == 3][0]
    d2 = [x for x in dec if x['old'] == 4][0]
    check('12 law cannot judge', d['closed'] == 'cannot judge: trade law changed at week 7' and d['k_end'] == 6
          and len(d['weeks']) == 6 and [c['week'] for c in d['checkpoints']] == [4] and d['final_tag'] == 'CANNOT JUDGE'
          and d['other_changes'] == 0 and d2['closed'] == 'log ends' and len(d2['weeks']) == 20)
    txt = '\n'.join(impact_render(dec, [], 0))
    check('12 render', 'cannot judge: trade law changed at week 7' in txt and 'CANNOT JUDGE' in txt)

    # 12b owner change (takes precedence over a law change in the same scan); a window cut before week 4 has no checkpoint
    sc = [dict(s, law=1, owner='yes') for s in pre(4) + post(2)] + [dict(s, law=2, owner='other') for s in post(24)]
    sc[4]['lvl'] = [(good, 'imp', 3, 4)]
    d = ana(sc)[0][0]
    check('12b owner cannot judge', d['closed'] == 'cannot judge: market owner changed at week 3'
          and d['checkpoints'] == [] and d['final_tag'] == 'CANNOT JUDGE' and len(d['weeks']) == 2)

    # 13 settled weeks and other changes: volumes 200 x5, 250 x3 -> the run of equal volumes at the end is 2 settled weeks
    vols = [200] * 5 + [250] * 3
    sc = pre(4) + [dict(rows={good: dict(imp=v_, so=1100, ir=-0.25, tx=-0.25 * base * v_)}) for v_ in vols]
    sc[4]['lvl'] = [(good, 'imp', 3, 4), ('coal', 'imp', 3, 2)]
    sc[6]['lvl'] = [(good, 'exp', 3, 2)]
    sc[9]['lvl'] = [('coal', 'exp', 2, 3)]
    dec, _, _ = ana(sc)
    d = [x for x in dec if x['good'] == good and x['dir'] == 'imp'][0]
    ws = [w['sw'] for w in d['weeks']]
    txt = '\n'.join(impact_render([d], [], 0))
    check('13 settled/other', ws == [0, 1, 2, 3, 4, 0, 1, 2] and d['settled_weeks'] == 2
          and d['other_changes'] == 3 and 'Still moving' in txt and '3 other changes while this was checked' in txt)
    print('IMPACT SELFTEST %s' % ('PASSED' if all(ok) else 'FAILED'))
    return 0 if all(ok) else 1


if __name__ == '__main__':
    sys.exit(main())
