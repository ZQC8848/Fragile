# Task 3 — offline prototype
Run from backend with Python 3.12:

```sh
python -m pip install numpy scikit-learn joblib
python -m ml.task3.pipeline
python -m pip install torch transformers datasets accelerate sentencepiece protobuf
python -m ml.task3.train_deberta
```
Outputs go to task3_output; do not commit them. No API calls or engine changes. The baseline was run on the supplied ZIP; DeBERTa has not been trained here.

Labels follow rule_encoder.py. player.refused describes the PREVIOUS attempt; use current review.category instead, including rewrite_accepted originals. Played is a weak accepted label, not human truth. Context is previous turn's state and narration, not post-action state. Archive basenames are deduplicated. Split by session, calibrate on validation only. OOD uses scorer B's relative preference for GENERATE_NEW over authored candidates as a weak proxy, never sampled choice. Excludes ties and missing scores. Candidate titles and state are available, not full candidate content. kNN and shrinkage Mahalanobis use TF-IDF/SVD features; supervised logit is a comparison, NOT energy score. Human labels, energy experiment, synthetic contrast pairs, multilingual tests, CPU latency and runtime integration remain pending. Do not deploy the current low-recall guard.

## Final Task 3 Experimental Results

### 1. Dataset

| Task | Total | Train | Validation | Test |
|---|---:|---:|---:|---:|
| Compliance | 10072 | 6991 | 1469 | 1612 |
| OOD | 1165 | 813 | 184 | 168 |

Compliance includes one legal category and nine violation categories.

Data splitting is group-based to reduce leakage between
samples from the same game.

Compliance labels are weak labels derived from self-play.
OOD labels are derived from the B_score_proxy.
Neither should be treated as human-verified ground truth.

### 2. Model Comparison

| Task | Method | AUROC | AUPRC |
|---|---|---:|---:|
| Compliance | TF-IDF + LR | 0.6609 | 0.2211 |
| Compliance | DeBERTa | 0.6664 | 0.2020 |
| OOD | KNN | 0.7058 | 0.2470 |
| OOD | Mahalanobis | 0.6902 | 0.2030 |
| OOD | Supervised LR | 0.8407 | 0.4070 |
| OOD | DeBERTa Probability | 0.7333 | 0.2926 |
| OOD | DeBERTa MSP | 0.7333 | 0.2926 |
| OOD | DeBERTa Energy | 0.7335 | 0.2523 |

The traditional models remain competitive with DeBERTa
on the current dataset.

Supervised Logistic Regression achieves the strongest
overall OOD ranking performance on the current test split.

### 3. Selected Inference Models

Compliance:
- TF-IDF + Logistic Regression
- Validation target false rejection rate: 2%
- Test false rejection rate: 1.98%
- Test violation recall: 4.98%

OOD:
- Supervised Logistic Regression
- Validation target false positive rate: 5%
- Test false positive rate: 6.04%
- Test OOD recall: 31.58%

Both models are selected for experimental shadow-mode use,
not autonomous enforcement.

### 4. Compliance Ablation Study

| Input | AUROC | AUPRC |
|---|---:|---:|
| Full Input | 0.6664 | 0.2020 |
| Text Only | 0.4307 | 0.1001 |
| Context Only | 0.5969 | 0.1740 |
| Shuffled Context | 0.6619 | 0.2068 |

The small difference between full and shuffled context
suggests that the model may rely on contextual shortcuts
rather than robust text-context reasoning.

This is a hypothesis supported by the ablation results,
not a proven causal explanation.

### 5. Independent Hard Case Evaluation

The independent challenge set contains 40 samples:
- 4 legal samples
- 36 violation samples
- 4 samples per category

DeBERTa results at the selected validation threshold:

- False rejection rate: 0%
- Violation recall: 0%
- Binary accuracy: 10%
- Category accuracy: 10%

All 36 violation samples were missed.

This indicates poor generalization to the constructed
challenge cases. The small, violation-heavy challenge set
is not representative of natural gameplay.

### 6. CPU Latency

Environment:
- Intel Xeon CPU @ 2.00 GHz
- 2 logical CPUs
- Native thread limit: 1
- 50 warmup runs
- 1000 measured inference runs per module

| Module | Mean | P50 | P95 | P99 |
|---|---:|---:|---:|---:|
| Compliance | 4.80 ms | 4.56 ms | 10.19 ms | 13.58 ms |
| OOD | 2.58 ms | 1.57 ms | 5.45 ms | 7.33 ms |

Mean model loading time: 306.24 ms.

These results measure local model inference rather than
end-to-end game engine or API latency.

### 7. Backend Inference Interface

The standalone inference interface is located at:

    ml/task3/inference.py

The interface supports offline CPU inference in shadow mode.

Shadow-mode behavior:
- No automatic player rejection.
- No automatic external API calls.
- No automatic narrative state changes.
- OOD predictions are advisory only.

Offline consistency tests passed:
- Compliance maximum score error: 0.0
- OOD maximum score error: 8.88e-16

The interface has not been integrated into the live game engine.

### 8. Reproduction

Run from the backend directory.

Traditional baseline:

    python -m ml.task3.pipeline

DeBERTa compliance training:

    python -m ml.task3.train_deberta

Additional experimental scripts:

    task3_predict.py
    task3_train_ood.py
    task3_independent_test.py
    task3_ablation.py

Generated artifacts are stored in task3_output/.

Large model checkpoints and generated datasets should not
be committed directly to GitHub.

### 9. Limitations and Future Work

- Low compliance recall under strict false rejection constraints.
- Poor generalization on independent challenge cases.
- Weak supervision rather than human-verified annotations.
- Class imbalance in both datasets.
- Possible reliance on contextual shortcuts.
- OOD proxy labels may not represent genuine novel game states.
- Small OOD test set.
- No live gameplay evaluation yet.

Future work should prioritize human-verified annotations,
contrastive legal/illegal examples, improved contextual
reasoning, and evaluation on real player interactions.

### 10. Final Recommendation

Use TF-IDF + Logistic Regression for compliance and
Supervised Logistic Regression for OOD as lightweight
experimental shadow-mode models.

Do not enable autonomous rejection or API triggering
until stronger generalization and human-verified
evaluation results are available.
