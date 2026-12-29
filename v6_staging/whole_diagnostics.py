"""Offline multilingual retrieval diagnostic; no translation or provider claims."""
from builder import corpus, digest, rank
from collections import defaultdict

def evaluate(s,p,rows):
    s.check(p)
    if not isinstance(rows,list) or not 1<=len(rows)<=100: raise ValueError('rows')
    sources=s.sources(p); chunks=corpus(sources); ids={c['id'] for c in chunks}; seen=set(); groups=defaultdict(list)
    for r in rows:
        if not isinstance(r,dict) or set(r)!={'id','query','gold','query_language','document_language'}: raise ValueError('row')
        if any(not isinstance(v,str) or not v.strip() for v in r.values()) or r['id'] in seen or r['gold'] not in ids: raise ValueError('input')
        seen.add(r['id']); groups[(r['query_language'],r['document_language'])].append(r)
    out=[]
    for (ql,dl),items in sorted(groups.items()):
        cases=[]
        for r in items:
            scores={}
            for method in ('overlap','weighted'):
                ranked=[c['id'] for c in rank(chunks,r['query'],method)]
                scores[method]=ranked.index(r['gold'])+1 if r['gold'] in ranked else None
            cases.append(dict(id=r['id'],ranks=scores))
        out.append(dict(query_language=ql,document_language=dl,total=len(items),cases=cases,recall_at_5={m:sum(c['ranks'][m] is not None for c in cases)/len(cases) for m in ('overlap','weighted')}))
    if digest(s.sources(p))!=digest(sources): raise ValueError('stale sources')
    result=dict(project=p,snapshot=digest(sources),input_hash=digest(rows),groups=out,language_labels='USER_SUPPLIED',independent=False,translation=False,external_calls=0,production_adopt=False)
    return dict(result,hash=digest(result))
