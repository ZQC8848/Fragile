
import json
import torch
import numpy as np
import pandas as pd

from pathlib import Path
from scipy.special import softmax
from sklearn.metrics import (
    roc_auc_score,
    average_precision_score
)
from transformers import (
    AutoTokenizer,
    AutoModelForSequenceClassification
)
from ml.task3.pipeline import LABELS, split

out = Path("task3_output")

# 1. Load original dataset
rows = [
    json.loads(line)
    for line in (out / "compliance.jsonl")
    .read_text(encoding="utf-8").splitlines()
    if line.strip()
]

train_ids, val_ids, test_ids = split(rows)

print("Train:", len(train_ids))
print("Validation:", len(val_ids))
print("Test:", len(test_ids))

ok_id = LABELS.index("ok")

# 2. Verify original split alignment
saved = np.load(
    out / "deberta_predictions.npz"
)

for name, ids in [
    ("val", val_ids),
    ("test", test_ids)
]:
    expected = np.array([
        LABELS.index(rows[i]["label"])
        for i in ids
    ])

    assert np.array_equal(
        expected,
        saved[f"{name}_labels"]
    ), f"{name} label alignment mismatch"

print("Label alignment verified!")

# 3. Load trained model
device = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

print("Device:", device)

tokenizer = AutoTokenizer.from_pretrained(
    out / "deberta",
    use_fast=False
)

model = AutoModelForSequenceClassification.from_pretrained(
    out / "deberta"
).to(device)

model.eval()

for i, label in enumerate(LABELS):
    assert model.config.id2label[i] == label

# 4. Inference function
def predict(ids, mode):

    subset = [rows[i] for i in ids]

    texts = [r["text"] for r in subset]
    contexts = [r["context"] for r in subset]

    if mode == "Text Only":
        contexts = [""] * len(subset)

    elif mode == "Context Only":
        texts = [""] * len(subset)

    elif mode == "Shuffled Context":
        rng = np.random.default_rng(42)
        order = rng.permutation(len(contexts))
        contexts = [contexts[i] for i in order]

    all_logits = []
    batch_size = 16

    with torch.inference_mode():

        for start in range(
            0, len(subset), batch_size
        ):

            inputs = tokenizer(
                texts[start:start + batch_size],
                contexts[start:start + batch_size],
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

    logits = np.concatenate(
        all_logits, axis=0
    )

    probs = softmax(
        logits.astype(np.float64),
        axis=1
    )

    scores = 1 - probs[:, ok_id]

    labels = np.array([
        r["label"] != "ok"
        for r in subset
    ])

    return scores, labels


# 5. Run ablation experiments
modes = [
    "Full Input",
    "Text Only",
    "Context Only",
    "Shuffled Context"
]

results = []

original_val_scores = 1 - softmax(
    saved["val_logits"].astype(np.float64),
    axis=1
)[:, ok_id]

original_threshold = float(
    np.quantile(
        original_val_scores[
            saved["val_labels"] == ok_id
        ],
        0.98,
        method="higher"
    )
)

for mode in modes:

    print("\nRunning:", mode, flush=True)

    if mode == "Full Input":

        val_scores = original_val_scores

        test_scores = 1 - softmax(
            saved["test_logits"].astype(np.float64),
            axis=1
        )[:, ok_id]

        val_y = saved["val_labels"] != ok_id
        test_y = saved["test_labels"] != ok_id

    else:

        val_scores, val_y = predict(
            val_ids, mode
        )

        test_scores, test_y = predict(
            test_ids, mode
        )

    # Recalibrate on validation set only
    threshold = float(
        np.quantile(
            val_scores[~val_y],
            0.98,
            method="higher"
        )
    )

    pred = test_scores > threshold
    fixed_pred = test_scores > original_threshold

    result = {
        "experiment": mode,
        "AUROC": float(
            roc_auc_score(test_y, test_scores)
        ),
        "AUPRC": float(
            average_precision_score(
                test_y, test_scores
            )
        ),
        "threshold": threshold,
        "val_FRR": float(
            np.mean(
                val_scores[~val_y] > threshold
            )
        ),
        "test_FRR": float(
            pred[~test_y].mean()
        ),
        "violation_recall": float(
            pred[test_y].mean()
        ),
        "fixed_threshold_FRR": float(
            fixed_pred[~test_y].mean()
        ),
        "fixed_threshold_recall": float(
            fixed_pred[test_y].mean()
        ),
        "mean_legal_score": float(
            test_scores[~test_y].mean()
        ),
        "mean_violation_score": float(
            test_scores[test_y].mean()
        )
    }

    results.append(result)

    print(result, flush=True)

# 6. Display results
df = pd.DataFrame(results)

print("\n===== Compliance Ablation Results =====")
print(df.round(4).to_string(index=False))

# 7. Save results
df.to_csv(
    out / "compliance_ablation.csv",
    index=False
)

(out / "compliance_ablation_metrics.json").write_text(
    json.dumps(results, indent=2),
    encoding="utf-8"
)

print("\nAblation study completed!")
print("All results saved successfully!")
