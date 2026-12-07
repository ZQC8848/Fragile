"""Table 1 of the final report: LLM calls per turn and their latency in self-play round r1.

    python3 report/final/calls_table.py backend/data/selfplay/r1
"""
import tarfile, json, glob, collections, sys
root=sys.argv[1]; fam=lambda e:{'all-gpt':'codex'}.get(e,e)
def q(xs,p):
    xs=sorted(xs); return xs[min(len(xs)-1,int(p*len(xs)))]
lat=collections.defaultdict(list); calls=collections.Counter(); turns=collections.Counter(); sess=collections.Counter(); tt=collections.defaultdict(list); unc=collections.Counter()
for f in sorted(glob.glob(root+'/shard-*/*.tar.gz')):
    with tarfile.open(f) as t:
        m={n.name.split('/')[-1]:n for n in t.getmembers()}
        e=fam(json.load(t.extractfile(m['selfplay.json'])).get('engine')); sess[e]+=1
        for line in t.extractfile(m['turns.jsonl']):
            r=json.loads(line); turns[e]+=1; turns['all']+=1
            tot=(r.get('latency_ms') or {}).get('total')
            if tot: tt[e].append(tot/1000); tt['all'].append(tot/1000)
            for c in r.get('llm_calls') or []:
                if c.get('cached'): continue
                for k in (e,'all'):
                    calls[(k,c['role'])]+=1; unc[k]+=1
                    if c.get('latency_ms'): lat[(k,c['role'])].append(c['latency_ms']/1000)
print('sessions',dict(sess),'total',sum(sess.values()),'turns',turns['all'])
for e in ['all','deepseek','claude','codex']:
    print(f"{e}: turn median {q(tt[e],.5):.1f} p90 {q(tt[e],.9):.1f}; uncached calls/turn {unc[e]/turns[e]:.2f}")
for role in ['review','narrator','guard','scorer','proposer']:
    print(role, f"all/turn {calls[('all',role)]/turns['all']:.2f} share {calls[('all',role)]/unc['all']:.1%}", ' '.join(f"{e}:{q(lat[(e,role)],.5):.1f}/{q(lat[(e,role)],.9):.1f}" for e in ['deepseek','claude','codex']))
