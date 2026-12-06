"""Per-session summary of self-play r1 packs (read-only). Usage (repo root): python3 report/selfplay_r1/collect.py backend/data/selfplay/r1 report/selfplay_r1/sessions.json"""
import json, sys, tarfile, glob, os, statistics as st
from collections import Counter
root, out = sys.argv[1], sys.argv[2]
rows = []
for path in sorted(glob.glob(os.path.join(root, 'shard-*', '*.tar.gz'))):
    with tarfile.open(path) as tf:
        files = {m.name.split('/', 1)[1]: m for m in tf.getmembers() if m.isfile()}
        rd = lambda n: tf.extractfile(files[n]).read().decode('utf-8') if n in files else ''
        sp = json.loads(rd('selfplay.json'))
        turns = [json.loads(l) for l in rd('turns.jsonl').splitlines() if l.strip()]
    labels = Counter(); seg_n = 0; rewrite_turns = 0; narr_words = []; gen_turns = 0
    for t in turns:
        g = t.get('guard') or []
        if len(g) > 1: rewrite_turns += 1
        if g:
            res = ((g[0].get('verdicts') or {}).get('result') or {}).get('verdicts') or []
            for v in res:
                labels[v.get('label')] += 1; seg_n += 1
        segs = (t.get('narrator') or {}).get('segments') or []
        narr_words.append(sum(len((s.get('text') or '').split()) for s in segs))
        if t.get('generated'): gen_turns += 1
    pl = sp.get('player') or {}
    rows.append(dict(
        session=sp['session'], shard=sp.get('shard'), engine=sp.get('engine'), engine_roles=sp.get('engine_roles'),
        player=sp.get('player_profile'), planned=sp.get('planned'), dm=(sp.get('dm') or {}).get('policy'),
        scorer=(sp.get('dm') or {}).get('scorer'), ending=sp.get('ending'), turns=len(turns), turns_field=sp.get('turns'),
        wall_s=sp.get('wall_s'), dirty=(sp.get('git') or {}).get('dirty'), commit=(sp.get('git') or {}).get('commit'),
        cost=sum(m.get('cost_usd', 0) for m in ((sp.get('usage') or {}).get('by_model') or {}).values()) if isinstance(sp.get('usage'), dict) else None,
        rewrite_turns=rewrite_turns, gen_turns=gen_turns, guard_labels=dict(labels), guard_segments=seg_n,
        narr_words_mean=st.mean(narr_words) if narr_words else 0,
        player_attempts=pl.get('attempts'), player_rejected=pl.get('rejected'),
    ))
json.dump(rows, open(out, 'w'), indent=0)
print(len(rows))
