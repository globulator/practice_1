# Независимая сверка чисел из summary.json по сырому students.csv (модуль csv, без pandas). Запуск: python verify_numbers.py
import csv, json, os
from collections import defaultdict, Counter
from math import sqrt, erfc
S=json.load(open('summary.json',encoding='utf-8'))
LOG=next((p for p in ('students.csv','task/students.csv') if os.path.exists(p)),'students.csv')  # журнал рядом или в task/
rows=list(csv.DictReader(open(LOG,encoding='utf-8-sig')))
cases=defaultdict(list)
for r in rows: cases[r['ProcessInstanceId']].append(r)
for k in cases: cases[k].sort(key=lambda r:int(r['EventIndex']))
def chk(name,a,b):
    ok = (abs(a-b)<1e-9) if isinstance(a,float) or isinstance(b,float) else a==b
    print('OK  ' if ok else 'FAIL',name,a,b); assert ok
chk('n_cases',len(cases),S['n_cases']); chk('n_events',len(rows),S['n_events'])
ev=Counter(r['ActivityName'] for r in rows)
for a,n in S['activity_events'].items(): chk('events '+a,ev[a],n)
routes=Counter(tuple(e['ActivityName'] for e in v) for v in cases.values())
chk('variants',len(routes),S['n_variants'])
for i,(r,n) in enumerate(sorted(routes.items(),key=lambda kv:(-kv[1],kv[0])),1): chk(f'V{i}',n,S['variants'][f'V{i}']['n'])
tr=Counter()
for v in cases.values():
    for a,b in zip(v,v[1:]): tr[a['ActivityName']+' > '+b['ActivityName']]+=1
chk('transitions n',len(tr),S['n_transitions'])
for k,n in S['transitions'].items(): chk('tr '+k[:40],tr[k],n)
amt={k:float(v[0]['Amount']) for k,v in cases.items()}
bud=[k for k,v in cases.items() if any(e['ActivityName']=='Проверка бюджета' for e in v)]
leg=[k for k in bud if any(e['ActivityName']=='Дополнительное согласование' for e in cases[k])]
chk('n_budget',len(bud),S['n_budget']); chk('n_legal',len(leg),S['n_legal'])
chk('max_without',max(amt[k] for k in bud if k not in leg),S['amount_max_without']); chk('min_with',min(amt[k] for k in leg),S['amount_min_with'])
chk('rule',all((amt[k]>=150000)==(k in leg) for k in bud),True)
rc=Counter(sum(e['ActivityName']=='Доработка заявки' for e in v) for v in cases.values())
for k,n in S['returns_dist'].items(): chk('returns '+k,rc[int(k)],n)
# решения руководителя по номеру прохода
mg=defaultdict(Counter); first=[]
for k,v in cases.items():
    p=0
    for e in v:
        if e['ActivityName']=='Согласование руководителем':
            p+=1; mg[p][e['Result']]+=1
            if p==1: first.append((amt[k],e['Result']))
for p,d in S['mgr_pass_results'].items():
    for res,n in d.items(): chk(f'mgr pass{p} {res}',mg[int(p)][res],n)
lo=[r for a,r in first if a<150000]; hi=[r for a,r in first if a>=150000]
chk('ret_lt',lo.count('return')/len(lo),S['ret_rate_lt']); chk('ret_ge',hi.count('return')/len(hi),S['ret_rate_ge'])
pp=(lo.count('return')+hi.count('return'))/len(first); z=(lo.count('return')/len(lo)-hi.count('return')/len(hi))/sqrt(pp*(1-pp)*(1/len(lo)+1/len(hi)))
chk('z',round(z,6),round(S['ret_z'],6)); chk('p',round(erfc(abs(z)/sqrt(2)),6),round(S['ret_p'],6))
neg_first=(mg[1]['cancel']+mg[1]['reject'])/sum(mg[1].values()); later=sum(sum(mg[p].values()) for p in mg if p>=2)
chk('later',later,S['mgr_later']); chk('p_mgr',round((1-neg_first)**later,8),round(S['p_mgr_chance'],8))
ends=Counter(v[-1]['ActivityName'] for v in cases.values())
for k,n in S['ends'].items(): chk('end '+k,ends[k],n)
print('ALL OK')
