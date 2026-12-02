# Judge audit · pilot-audit-v1

Generated 2026-12-01T00:56:55+00:00 by `ml.judge.report`.

## Provenance

| judge | provider | model | prompt v | prompt hash | windows |
|---|---|---|---|---|---|
| judge | openai | deepseek-v4-pro | 2 | b63b1f3f936c4082 | 30 |
| tension | openai | deepseek-flash | 2 | b63b1f3f936c4082 | 30 |

## Stability (same window, repeated)

| judge | windows | repeats | mean SD | any change | range ≥ 2 |
|---|---|---|---|---|---|
| judge | 10 | 3.0 | 0.283 | 0.600 | 0.000 |

## Judge vs judge

| pair | n | α ordinal | α interval | Spearman | MAE | weighted κ | mean diff |
|---|---|---|---|---|---|---|---|
| judge~tension | 30 | 0.746 | 0.806 | 0.792 | 0.300 | 0.805 | 0.167 |

## Shortcuts (Spearman with surface features)

**judge** (n=30): words_window 0.270, words_last_turn -0.028, narration_words_last_turn 0.077, exclamations nan, questions 0.234, confront_terms -0.010
  - score vs window words within phase: early 0.281 (n=10), late 0.612 (n=7), mid 0.418 (n=10)
  - score vs declared (authored) tension: 0.675

**tension** (n=30): words_window 0.367, words_last_turn 0.019, narration_words_last_turn -0.033, exclamations nan, questions 0.378, confront_terms 0.058
  - score vs window words within phase: early 0.402 (n=10), late 0.577 (n=7), mid 0.426 (n=10)
  - score vs declared (authored) tension: 0.722

## Humans

30 ratings from 1 raters on 30 windows (0 with ≥3 raters).

- **Ordinal α = nan** [nan, nan] (session bootstrap, 6 sessions); interval α = nan
- α by phase: early nan (n=10), late nan (n=10), mid nan (n=10)
- pairwise weighted κ: 
- human leave-one-out reference: MAE nan, Spearman nan (n=0)
- insufficient-context rate: 0.000

| judge | vs LOO MAE | vs LOO Spearman | vs consensus MAE | MAE 95% CI | vs consensus Spearman |
|---|---|---|---|---|---|
| judge | nan | nan | 2.300 | [nan, nan] | 0.419 |
| tension | nan | nan | 2.067 | [nan, nan] | 0.467 |

Most disputed windows (max − min rating): 

## Checks done

- [x] two judges compared
- [x] stability (repeats)
- [x] length/style correlations
- [ ] rewrite pairs (human-approved)
- [x] human ratings (α and judge vs humans)
- [ ] position bias (A/B, B/A)
- [x] all results from real judges (no mock)
