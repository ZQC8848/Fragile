"""Random sample (seed 566) of 20 first-draft premature_leak verdicts from the Claude and Codex engines of r1."""
import json, sys, tarfile, glob, os, random
root, out = sys.argv[1], sys.argv[2]
cands = []
for path in sorted(glob.glob(os.path.join(root, 'shard-*', '*.tar.gz'))):
    with tarfile.open(path) as tf:
        files = {m.name.split('/', 1)[1]: m for m in tf.getmembers() if m.isfile()}
        sp = json.loads(tf.extractfile(files['selfplay.json']).read())
        if sp.get('engine') not in ('claude', 'codex', 'all-gpt'):
            continue
        for line in tf.extractfile(files['turns.jsonl']).read().decode().splitlines():
            t = json.loads(line)
            g = t.get('guard') or []
            if not g: continue
            res = ((g[0].get('verdicts') or {}).get('result') or {}).get('verdicts') or []
            segs = g[0].get('segments') or (t.get('narrator') or {}).get('segments') or []
            for v in res:
                if v.get('label') == 'premature_leak':
                    i = v.get('index')
                    seg = segs[i] if isinstance(i, int) and i < len(segs) else None
                    cands.append(dict(session=sp['session'], engine=sp['engine'], turn=t.get('turn'), fact=v.get('fact'),
                        span=v.get('span'), confidence=v.get('confidence'), attempts=len(g),
                        revealed=(t.get('state') or {}).get('revealed'), phase=(t.get('state') or {}).get('story_phase'),
                        beat=(t.get('decision') or {}).get('chosen'), guard_keys=list(g[0].keys()),
                        segment=seg))
random.seed(566)
sample = random.sample(cands, 20)
json.dump({'n_candidates': len(cands), 'sample': sample}, open(out, 'w'), indent=1, ensure_ascii=False)
print(len(cands))
