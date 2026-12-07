# Task 2 notes for the final report (M2, M3)

Status 2026-12-06 (report written, §6). Owner: Haosen Cao (branch `m3-guard`). This file collects what the final report and the
contribution statement need from task 2 that is **not** already in [`FINAL.md`](FINAL.md): who did what, the
corrections the report should not inherit from the poster, numbers measured after the poster, and where each
piece fits a paper-style report. Results, training details and limitations stay in `FINAL.md`; figures in
`figures.html` (numbers in `figures_data.json`).

## 1. Contribution record (for the one-page contribution statement)

Haosen Cao owned task 2: the two input/output checks of the engine, distilled into local encoders.

| Work | Evidence |
|---|---|
| **M2 input understanding + compliance**: data generator (self-play with live player and review teacher), teacher relabelling, example builder, baselines (rules, TF-IDF, frozen e5), multi-head mDeBERTa training, compliance heads, evaluation | branch `task2-nlu`, merged into `main` as `4b1c1f6` (2026-11-17); compliance heads in `bc56c2f` |
| **M3 narration guard**: export of logged narration, Claude teacher labels, second-teacher agreement, synthetic rewrites + verification, logged blocked drafts, perception heads + rules, DeepSeek-guard and rule baselines, seed ensemble, final write-up and poster figures | branch `m3-guard`, merged into `main` as `bc56c2f` (2026-11-29) |
| **Self-play round `r1-haosen`**: 20 sessions with every role on Claude Sonnet; it is the M3 test set | merged with `task2-nlu` (`4b1c1f6`) |
| **Self-play r1, shard-02**: 70 sessions, all on the DeepSeek engine | `main` `47c2c3f` (2026-12-01) |
| Poster: M2 and M3 numbers and figures (`figures.html`, `figures_data.json`, `FINAL.md`) | `m3-guard` `b1839ee` |

Commit history: 24 commits under the owner's identity, 2026-10-25 to 2026-12-01, all reachable from `main`;
about 8,100 lines added under `backend/ml/task2/`. GPU training ran on the owner's own Windows PC (RTX 4070 Ti);
run outputs live in the owner's handoff repo, not here.

## 2. Corrections: do not copy these from the poster

| Poster says | Correct statement | Source |
|---|---|---|
| M3 results title: catches more bad passages than the LLM guard **and** sends back fewer clean ones | True for the **self-play-only** ensemble (5.5% vs 8.3% clean sent back; 66.5% vs 41.2% bad caught). The ensemble trained with rewrites + logged drafts sends back **17.0%**: say "two operating points". | `FINAL.md` §6 table |
| M3: "54 self-play sessions, 12,772 narration segments … training **adds** 850 rewrites and 166 drafts" | 12,772 already includes the additions. Self-play segments: **11,580** (train 6,295 / val 1,137 / test 4,148). Added on top: rewrites 850 train + 144 val, logged drafts 166 train + 32 val (+131 `test_logged`, a separate test set). | `figures_data.json` `m3.data_stats` |
| M2: "a 103-turn **hand-written** seed set" | 39 hand-written review checks + the 32 inputs of the lead's Sonnet playthrough + their 32 Chinese translations. | `gen/import_seeds.py` docstring |
| Self-play band: "56 sessions so far … whole sessions through the unmodified engine", next to M2's "250 self-play sessions" | M2's 250 sessions come from a **lighter** self-play (`gen/run_selfplay.py`): only the player (Kimi k2.6 on even games, DeepSeek on odd ones, each falling back to the other) and the review teacher are live; narrator, guard, scorer and the other roles are offline mocks. The 56 full-engine sessions are where M3's data comes from (54 of them). | `gen/run_selfplay.py` |
| Centre figure: "M2 reads it: …", "M3 … 8 of 8 pass" | These are the logged LLM calls on that turn. M2 and M3 are not wired into the engine. | `FINAL.md` §7 item 8 |
| (M1, for its author) "lead over B (+0.07)" next to C-LoRA 0.82 and B 0.70 | The +0.07 is on the 27 pairs B scored; say so, or the two numbers look inconsistent. | `backend/ml/registry/m1/comparison_2026-11-28.md` (branch `jingruiym1`) |

## 3. Numbers measured after the poster

### 3.1 Latency of the LLM calls M2 and M3 would replace

From the logged per-call `latency_ms` in `turns.jsonl` (uncached calls only). Our encoders' own latency has
**not** been measured; do not report one.

| Round (engine models) | Sessions | Call | Calls | Median | p90 |
|---|---|---|---|---|---|
| `base20` + `carc-test20` (DeepSeek, the production setup) | 34 | review (M2's call) | 2,907 | **10.5 s** | 19.3 s |
| | | guard (M3's call) | 2,490 | **8.7 s** | 24.9 s |
| | | narrator (not replaced, for scale) | 2,270 | 8.7 s | 16.3 s |
| `r1-haosen` (Claude Sonnet) | 20 | review | 1,440 | 18.3 s | 49.9 s |
| | | guard | 1,270 | 10.2 s | 25.6 s |

The guard runs about 1.1 times per narration (2,490 guard calls for 2,270 narrations), so a rewrite follows in
roughly one passage in ten. Safe wording: "the two calls M2 and M3 replace take 9–11 s each at the median with
DeepSeek; an encoder forward pass is expected to be far below that, but in-engine latency is future work."

### 3.2 Self-play r1, shard-02 (new data, not used for training yet)

| | |
|---|---|
| Sessions | 70 of 70 ended, no errors |
| Models | engine `deepseek` for all 70 (7 as planned; 63 moved off their planned Claude/Codex setups with `--engine deepseek`); players `deepseek-flash` 54, `deepseek-v4-pro` 16 (planned Sonnet players → v4-pro, planned Haiku/GPT players → flash) |
| Commit | played at `a331f97`, clean tree; `selfplay check r1`: ok, no problems, no warnings |
| Cost / time | $17.53, 48.2 M tokens; about 5.5 h at 6 sessions at once (2026-11-30 23:30 to 2026-12-01 05:05 PT) |
| Per session | 12 to 40 turns, about 12 to 39 min, $0.11 to $0.39 |

## 4. Where task 2 fits a paper-style report

The course asks for a report that "should resemble a research paper: motivate the problem, present the approach,
describe the experiments, discuss the results".

| Report part | Task 2 content | Take it from |
|---|---|---|
| Motivation | Every turn calls an LLM to review the input and to guard the narration; each call is 9–11 s at the median (§3.1). | §3.1 here |
| Approach: data | Self-play logs labelled by LLM teachers, no human labels. M2: lighter self-play, DeepSeek review teacher. M3: full-engine self-play, Claude Sonnet labels perception only; rare positives from teacher-verified rewrites and logged blocked drafts, train/val only. | `FINAL.md` §3, §2 here |
| Approach: models | mDeBERTa-v3-base, multi-head. M3 = perception heads + the engine's rules (`compose`), so the allowed-fact list can change without retraining. | `FINAL.md` §4; `figures.html` Fig. 1 |
| Experiments | Baselines (rules, TF-IDF, frozen e5, the production DeepSeek guard), splits by session, M3 test = a later round with a different player model, second-teacher ceiling. Training table. | `FINAL.md` §5, §6 |
| Results | M3 trade-off (Fig. 2), headline bars (Fig. 3), real blocked drafts (Fig. 5), localisation (Fig. 6); M2 compliance (Fig. 8) and understanding (Fig. 9). | `figures.html`, `FINAL.md` main table |
| Discussion | Two operating points; selection and thresholds on real data only (batch 8 → 9); contradiction not learned and ill-defined even between teachers (F1 0.32); M2 compliance does not transfer to the seed set. | `FINAL.md` §5 "Two things that mattered", §7 |
| Limitations / future work | LLM teachers not humans; allowed facts approximated; one test round; not integrated, latency unmeasured; r1 data (420 sessions, 3 engine families) not yet used. | `FINAL.md` §7, §3.2 here |

Method statement to keep accurate: this is **hard-label** distillation (supervised training on the teacher's
final answers), not soft-label distillation on teacher probabilities.

## 5. Metric definitions (for the report's experiments section)

| Metric | Used for | One-line definition |
|---|---|---|
| char-F1 | M2 segmentation, span heads | F1 over characters inside predicted vs gold spans |
| micro-F1 | multi-label heads (acts, topics, claims, facts) | F1 pooled over all labels |
| QWK | M2 suspicion (0–3) | quadratic weighted kappa: agreement beyond chance, larger disagreements cost quadratically more |
| AUROC | M2 compliance | probability a random violation scores above a random valid input; threshold-free; 0.5 = chance |
| AP | M3 overreach, contradiction | area under the precision–recall curve; chance = positive rate (contradiction ≈ 0.02), so it is the honest score for rare positives |
| verdict macro-F1 | M3 game-level | macro-F1 over consistent / premature_leak / contradiction / player_overreach after the rules |
| passage false reject / caught | M3 game-level | share of clean passages sent back / of bad passages sent back; a passage is sent back if any segment fails |

## 6. Final report (done 2026-12-06)

M2, M3, the abstract and intro sentences, the M2/M3 discussion paragraph, the RQ2/RQ3 conclusion sentences and
appendix A.3 (training settings) are in the Overleaf report; the source is [`report/m2_m3.tex`](report/m2_m3.tex).
A fact-check against the sources fixed, among others: the 131 `test_logged` drafts were blocked by the
**Sonnet** guard of round `r1-haosen` (not DeepSeek); the second-teacher row scores **Sonnet against Opus**; 20 of
M3's 54 sessions are `r1-haosen`, so they are not all "before r1".

## 7. Still open

- M2 and M3 are not wired into the engine (`TrainedEncoderPath`, `TrainedGuardPath`); no in-engine latency or cost.
- The r1 round (420 sessions) is not used for training; Jingrui splits it after all shards are in.
- No human labels to calibrate the teachers.
- The midterm report's M2 table cited 35 review checks; the seed set's 39 hand-written checks come from the same
  file (`backend/prompts/evals/review.jsonl`), but whether the 35 are a subset has not been checked.
