
import os
os.environ["USE_TF"] = "0"
os.environ["USE_TORCH"] = "1"
os.environ["USE_FLAX"] = "0"
os.environ["TOKENIZERS_PARALLELISM"] = "false"

import json
import torch
import numpy as np
from pathlib import Path
from tqdm import tqdm
from transformers import (
    AutoTokenizer,
    AutoModelForSequenceClassification
)
from transformers.utils import logging
from ml.task3.pipeline import LABELS, split

logging.set_verbosity_error()

MODEL_DIR = Path("task3_output/deberta")

device = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

print("Device:", device, flush=True)

tokenizer = AutoTokenizer.from_pretrained(
    "microsoft/deberta-v3-small",
    use_fast=False
)

model = AutoModelForSequenceClassification.from_pretrained(
    MODEL_DIR
).to(device)

model.eval()

rows = [
    json.loads(line)
    for line in Path(
        "task3_output/compliance.jsonl"
    ).read_text(encoding="utf-8").splitlines()
]

a, v, t = split(rows)

def predict_logits(ids, batch_size=16):
    outputs = []

    for start in tqdm(range(0, len(ids), batch_size)):
        batch = [
            rows[i]
            for i in ids[start:start + batch_size]
        ]

        inputs = tokenizer(
            [r["text"] for r in batch],
            [r["context"] for r in batch],
            padding=True,
            truncation="longest_first",
            max_length=384,
            return_tensors="pt"
        ).to(device)

        with torch.inference_mode():
            logits = model(**inputs).logits

        outputs.append(logits.cpu().numpy())

    return np.concatenate(outputs)

val_logits = predict_logits(v)
test_logits = predict_logits(t)

val_labels = np.array([
    LABELS.index(rows[i]["label"]) for i in v
])

test_labels = np.array([
    LABELS.index(rows[i]["label"]) for i in t
])

np.savez_compressed(
    "task3_output/deberta_predictions.npz",
    val_logits=val_logits,
    test_logits=test_logits,
    val_labels=val_labels,
    test_labels=test_labels
)

print("Validation:", val_logits.shape)
print("Test:", test_logits.shape)
print("Predictions saved successfully!")
