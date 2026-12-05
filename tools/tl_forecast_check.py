"""Trade Lab forecast check: scores tl_world_model.import_ceiling against every tl FCAST of the LAST run in tl_capture.log.
For each accepted import change it prints the old v2 forecast, the new range (demand as now .. demand at its recent high) and the real
13-week change in lots. Uses existing logs only. Usage: python tl_forecast_check.py [log]
Demand high = max(buy orders over the last 26 weeks, buy orders now + their rise over the last 12 weeks)."""
import re,collections,datetime,sys
import tl_world_model as M
Mo={m:i+1 for i,m in enumerate("January February March April May June July August September October November December".split())}
def pd(s):
    m=re.match(r"(\w+) (\d+), (\d+)",s); return datetime.date(int(m.group(3)),Mo[m.group(1)],int(m.group(2))).toordinal()
des=collections.defaultdict(dict); row=collections.defaultdict(dict); wo=collections.defaultdict(dict); top=collections.defaultdict(lambda:collections.defaultdict(float)); fc=[]; hub={}
def _lines(path):
    rows=[]
    for raw in open(path,encoding='utf-8',errors='replace'):
        i=raw.find(': tl ')
        ln=raw[i+5:] if i>=0 else raw
        if ln.startswith('WEEK ') and ' wk=1 ' in ln: rows=[]   # keep only the last run in the log
        rows.append(ln)
    return rows
for ln in _lines(sys.argv[1] if len(sys.argv)>1 else M.LOG):
    t=ln.split(' ',1)[0]
    if t=='DES':
        m=re.match(r"DES (\w+ \d+, \d+) (\w+) ([ie]) hub=(.*?) rev=",ln)
        if not m: continue
        des[pd(m.group(1))][(m.group(2),m.group(3),m.group(4))]=M.kv(ln[m.end()-4:])
    elif t=='ROW':
        m=re.match(r"ROW (\w+ \d+, \d+) (\w+) ",ln)
        if m: row[m.group(2)][pd(m.group(1))]=M.kv(ln)
    elif t=='WORLD':
        m=re.match(r"WORLD (\w+ \d+, \d+) (\w+) ",ln); wo[m.group(2)][pd(m.group(1))]=M.kv(ln)
    elif t=='WMKT':
        m=re.match(r"WMKT (\w+ \d+, \d+) (\w+)",ln)
        if not m: continue
        k=M.kv(ln); g=m.group(2).lower(); d=pd(m.group(1)); top[g][d]=max(top[g][d],k.get('exp',0))
    elif t=='HUB':
        m=re.match(r"HUB (\w+ \d+, \d+) \d+ (.*?) cap=(\d+)",ln)
        if not m: continue
        hub[(pd(m.group(1)),m.group(2))]=float(m.group(3))
    elif t=='FCAST':
        m=re.match(r"FCAST (\w+ \d+, \d+) (\w+) (imp|exp) from=(\d) to=(\d).*yc=(-?[\d.]+)",ln)
        if not m: continue
        fc.append((pd(m.group(1)),m.group(1),m.group(2),float(m.group(6))))
days=sorted(des)
def last(dd,d):
    c=[x for x in dd if x<=d]; return dd[max(c)] if c else None
ok=0;n=0
for d,ds,g,yc in fc:
    d0=max(x for x in days if x<=d); d1=min(x for x in days if x>=d+7); c13=[x for x in days if x>=d+91]
    if not c13: continue
    k,v=max(((k,v) for k,v in des[d0].items() if k[0]==g and k[1]=='i'),key=lambda kv:kv[1]['vol'])
    a=des[d1][k]; e=des[c13[0]][k]
    revn=v['rev']+(v['r']-a['r'])*v['p0']
    r=last(row[g],d); w=last(wo[g],d); tp=last(top[g.split('_')[0]],d) or 0
    hist=[(dd,x) for dd,x in row[g].items() if d-182<=dd<=d and 'bo' in x]
    bo_hi=max(x['bo'] for _,x in hist); past=[x['bo'] for dd,x in hist if dd<=d-84]
    trend=max(0,r['bo']-(past[-1] if past else r['bo']))
    bo_s=max(bo_hi,r['bo']+trend)
    others=[x['rev']*x['tq'] for kk,x in des[d0].items() if kk[2]==k[2] and x['vol']>0 and kk!=k and x['tq']>0]
    res=[]
    for bo in (r['bo'],bo_s):
        # revenue shift from higher home demand: home price at bo vs now
        shift=v['p0']*(M.market_offset(bo,r['so'])-M.market_offset(r['bo'],r['so']))
        sl=M.lot_slope(v['p0'],v['tq'],bo,r['so'],w['wim'],w['wex'],min(1,tp/max(w['wex'],1)),v['adv'])
        lots,why=M.import_ceiling(revn+shift,v['tq'],sl,v['cap']-v['capu'],min(others) if others else None,v['cap']/10.0,13,a['r'])
        res.append(lots)
    act=(e['vol']-v['vol'])/v['tq']
    good=act<=res[1]+2; n+=1; ok+=good
    print("%-17s %-10s old %+5.0f | now-demand %3d  high-demand %3d (bo %d -> %d) | actual %+5.1f %s"%(ds,g,yc/v['tq'],res[0],res[1],r['bo'],bo_s,act,"inside" if good else "ABOVE"))
print(ok,n)
