
import json
import torch
import numpy as np
import pandas as pd

from pathlib import Path
from scipy.special import softmax
from sklearn.metrics import confusion_matrix
from transformers import (
    AutoTokenizer,
    AutoModelForSequenceClassification
)
from ml.task3.pipeline import LABELS

out = Path("task3_output")
model_path = out / "deberta"

# 1. Load independent diagnostic dataset
rows = [
    json.loads(line)
    for line in (
        out / "independent_hard_cases.jsonl"
    ).read_text(encoding="utf-8").splitlines()
    if line.strip()
]

# 2. Load trained model
device = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

print("Device:", device)

tokenizer = AutoTokenizer.from_pretrained(
    model_path,
    use_fast=False
)

model = AutoModelForSequenceClassification.from_pretrained(
    model_path
).to(device)

model.eval()

# Verify class mapping
for i, label in enumerate(LABELS):
    assert model.config.id2label[i] == label

# 3. Recover original validation threshold
saved = np.load(
    out / "deberta_predictions.npz"
)

ok_id = LABELS.index("ok")

val_probs = softmax(
    saved["val_logits"].astype(np.float64),
    axis=1
)

val_scores = 1 - val_probs[:, ok_id]
val_labels = saved["val_labels"]

threshold = float(
    np.quantile(
        val_scores[val_labels == ok_id],
        0.98,
        method="higher"
    )
)

print("Threshold:", threshold)

# 4. Run inference
all_logits = []

batch_size = 8

with torch.inference_mode():

    for start in range(0, len(rows), batch_size):

        batch = rows[start:start + batch_size]

        inputs = tokenizer(
            [r["text"] for r in batch],
            [r["context"] for r in batch],
            padding=True,
            truncation="longest_first",
            max_length=384,
            return_tensors="pt"
        )

        inputs = {
            k: v.to(device)
            for k, v in inputs.items()
        }

        logits = model(**inputs).logits

        all_logits.append(
            logits.cpu().numpy()
        )

logits = np.concatenate(all_logits, axis=0)

probs = softmax(
    logits.astype(np.float64),
    axis=1
)

scores = 1 - probs[:, ok_id]

# 5. Generate predictions
results = []

for i, row in enumerate(rows):

    raw_label = LABELS[
        int(np.argmax(probs[i]))
    ]

    actual_violation = row["label"] != "ok"
    predicted_violation = bool(scores[i] > threshold)

    violation_label = max(
        [j for j in range(len(LABELS)) if j != ok_id],
        key=lambda j: probs[i, j]
    )

    final_label = (
        LABELS[violation_label]
        if predicted_violation
        else "ok"
    )

    results.append({
        "id": row["id"],
        "true_label": row["label"],
        "raw_prediction": raw_label,
        "final_prediction": final_label,
        "violation_score": float(scores[i]),
        "actual_violation": actual_violation,
        "predicted_violation": predicted_violation,
        "binary_correct": (
            actual_violation == predicted_violation
        ),
        "category_correct": (
            row["label"] == final_label
        ),
        "text": row["text"]
    })

df = pd.DataFrame(results)

# 6. Calculate metrics
tn, fp, fn, tp = confusion_matrix(
    df["actual_violation"],
    df["predicted_violation"],
    labels=[False, True]
).ravel()

metrics = {
    "threshold": threshold,
    "total_samples": len(df),
    "true_negative": int(tn),
    "false_positive": int(fp),
    "false_negative": int(fn),
    "true_positive": int(tp),
    "false_rejection_rate": float(fp / (fp + tn)),
    "violation_recall": float(tp / (tp + fn)),
    "binary_accuracy": float(
        df["binary_correct"].mean()
    ),
    "category_accuracy": float(
        df["category_correct"].mean()
    )
}

print("\n===== Independent Hard Case Results =====")

for key, value in metrics.items():
    print(f"{key}: {value}")

# 7. Per-category performance
summary = df.groupby("true_label").agg(
    samples=("id", "count"),
    binary_accuracy=("binary_correct", "mean"),
    category_accuracy=("category_correct", "mean"),
    mean_score=("violation_score", "mean"),
    min_score=("violation_score", "min"),
    max_score=("violation_score", "max")
).reindex(LABELS)

print("\n===== Per-Category Results =====")
print(summary.round(4).to_string())

# 8. Save all results
df.to_csv(
    out / "independent_hard_case_predictions.csv",
    index=False
)

summary.to_csv(
    out / "independent_hard_case_summary.csv"
)

(out / "independent_hard_case_metrics.json").write_text(
    json.dumps(metrics, indent=2),
    encoding="utf-8"
)

print("\nAll independent hard case results saved!")
