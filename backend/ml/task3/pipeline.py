"""Offline Task 3 baselines. No engine changes or API calls."""
import argparse
import json
import tarfile
from pathlib import Path
from collections import Counter
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupShuffleSplit
from sklearn.metrics import classification_report, roc_auc_score, average_precision_score
from sklearn.decomposition import TruncatedSVD
from sklearn.covariance import LedoitWolf
from sklearn.neighbors import NearestNeighbors
import joblib

LABELS = ('ok','npc_action','npc_speech','outcome','perception','invention','stride','absurd','out_of_scope','meta')

def read_archive(path):
    with tarfile.open(path) as t:
        return {Path(m.name).name:[json.loads(l) for l in t.extractfile(m) if l.strip()] for m in t.getmembers() if m.isfile() and Path(m.name).name in ('player.jsonl','turns.jsonl','decisions.jsonl')}

def render(x):
    return x.get('text') or ' '.join(f'{k}: {v}' for k,v in (x.get('channels') or {}).items() if v)

def extract(root):
    compliance, ood = [], []
    seen=set()
    for p in sorted(Path(root).rglob('*.tar.gz')):
        if p.name in seen: continue
        a=read_archive(p); seen.add(p.name); group=p.name.removesuffix('.tar.gz')
        turns={r['turn']:r for r in a.get('turns.jsonl',[])}
        for r in a.get('player.jsonl',[]):
            out=r.get('output') or {}; text=render(out)
            if not text: continue
            label=(r.get('review') or {}).get('category')
            if not label and r.get('outcome')=='played': label='ok'
            if label not in LABELS: continue
            prev=turns.get(r['turn']-1,{})
            state=prev.get('state') or {}
            visible={k:state[k] for k in ('revealed','player_room','player_holding','crate','player_phone') if k in state}
            dialogue=' '.join(s.get('text','') for s in (prev.get('narrator') or {}).get('segments',[]))
            compliance.append(dict(group=group,turn=r['turn'],attempt=r['attempt'],text=text,context=json.dumps(visible)+' '+dialogue,label=label,source='review_proxy'))
        for r in a.get('decisions.jsonl',[]):
            cs=r.get('candidates') or []; shelf=[c for c in cs if c.get('origin')=='authored']; gen=next((c for c in cs if c.get('beat_id')=='GENERATE_NEW'),None)
            if not shelf or not gen: continue
            scores=[(c.get('scores') or {}).get('B') for c in shelf]; g=(gen.get('scores') or {}).get('B')
            if g is None or any(s is None for s in scores) or g==max(scores): continue
            text=r.get('state_text','')+' CANDIDATES: '+' | '.join(c.get('title','') for c in shelf)
            ood.append(dict(group=group,decision=r['decision_idx'],text=text,label=int(g>max(scores)),source='B_score_proxy'))
    return compliance,ood

def split(rows):
    a,b=next(GroupShuffleSplit(n_splits=1,test_size=.3,random_state=42).split(rows,groups=[r['group'] for r in rows])); v,t=next(GroupShuffleSplit(n_splits=1,test_size=.5,random_state=43).split(b,groups=[rows[i]['group'] for i in b])); return a,b[v],b[t]

def metrics(y,p):
    y=np.asarray(y); p=np.asarray(p); return dict(false_rejection=float(np.mean(p[y==0])) if (y==0).any() else None,violation_recall=float(np.mean(p[y==1])) if (y==1).any() else None)

def compliance_train(rows,out):
    a,v,t=split(rows); x=[r['text']+' CONTEXT '+r['context'] for r in rows]; y=np.array([r['label'] for r in rows]); vec=TfidfVectorizer(ngram_range=(1,2),min_df=2,max_features=30000); X=vec.fit_transform([x[i] for i in a]); model=LogisticRegression(max_iter=1000,class_weight='balanced').fit(X,y[a]); ok=list(model.classes_).index('ok'); prob=lambda ids:1-model.predict_proba(vec.transform([x[i] for i in ids]))[:,ok]; pv=prob(v); legal=pv[y[v]=='ok']; threshold=float(np.quantile(legal,.98,method='higher')) if len(legal) else 1.; pt=prob(t); pred=model.predict(vec.transform([x[i] for i in t])); joblib.dump((vec,model,threshold),out/'compliance.joblib'); return dict(threshold=threshold,**metrics(y[t]!='ok',pt>threshold),classification=classification_report(y[t],pred,zero_division=0,output_dict=True),test_n=len(t))

def ood_train(rows,out):
    a,v,t=split(rows); y=np.array([r['label'] for r in rows]); x=[r['text'] for r in rows]; vec=TfidfVectorizer(min_df=2,ngram_range=(1,2)); X=vec.fit_transform([x[i] for i in a]); svd=TruncatedSVD(n_components=min(64,X.shape[0]-1,X.shape[1]-1),random_state=42).fit(X); Z=svd.transform(X); idz=Z[y[a]==0]; knn=NearestNeighbors(n_neighbors=min(5,len(idz))).fit(idz); cov=LedoitWolf().fit(idz); model=LogisticRegression(max_iter=1000).fit(Z,y[a]); result={};
    def scores(ids):
        z=svd.transform(vec.transform([x[i] for i in ids])); logits=model.decision_function(z); return {'knn':knn.kneighbors(z)[0].mean(1),'mahalanobis':cov.mahalanobis(z),'supervised_logit':logits}
    vs,ts=scores(v),scores(t)
    for k,s in ts.items():
        legal=vs[k][y[v]==0]; threshold=float(np.quantile(legal,.95,method='higher')) if len(legal) else float('inf'); result[k]=dict(threshold=threshold,auroc=float(roc_auc_score(y[t],s)) if len(set(y[t]))==2 else None,aupr=float(average_precision_score(y[t],s)) if len(set(y[t]))==2 else None,**metrics(y[t],s>threshold))
    joblib.dump((vec,svd,knn,cov,model,result),out/'ood.joblib'); return result

def main():
    p=argparse.ArgumentParser(); p.add_argument('--root',default='data/selfplay'); p.add_argument('--out',default='task3_output'); args=p.parse_args(); out=Path(args.out); out.mkdir(parents=True,exist_ok=True); c,o=extract(args.root); result={}
    for name,rows,train in [('compliance',c,compliance_train),('ood',o,ood_train)]:
        (out/f'{name}.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows),encoding='utf-8'); result[name]={'counts':dict(Counter(r['label'] for r in rows)),'groups':len(set(r['group'] for r in rows)),'metrics':train(rows,out)}
    (out/'metrics.json').write_text(json.dumps(result,indent=2)); print(json.dumps(result,indent=2))
if __name__=='__main__': main()
