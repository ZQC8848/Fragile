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
