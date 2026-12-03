
import json
import numpy as np
import torch

from pathlib import Path
from collections import Counter
from datasets import Dataset

from transformers import (
    AutoTokenizer,
    AutoModelForSequenceClassification,
    Trainer,
    TrainingArguments,
    DataCollatorWithPadding,
    set_seed
)

from sklearn.utils.class_weight import compute_class_weight
from ml.task3.pipeline import split

set_seed(42)

out = Path("task3_output")
model_dir = out / "deberta_ood"
model_dir.mkdir(parents=True, exist_ok=True)

rows = [
    json.loads(line)
    for line in (out / "ood.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    if line.strip()
]

train_ids, val_ids, test_ids = split(rows)

# Check group leakage
groups = [
    {rows[i]["group"] for i in ids}
    for ids in [train_ids, val_ids, test_ids]
]

assert not groups[0] & groups[1]
assert not groups[0] & groups[2]
assert not groups[1] & groups[2]

print("Group leakage check passed!")

for name, ids in [
    ("Train", train_ids),
    ("Validation", val_ids),
    ("Test", test_ids)
]:
    print(name, len(ids),
          Counter(rows[i]["label"] for i in ids))

model_name = "microsoft/deberta-v3-small"

tokenizer = AutoTokenizer.from_pretrained(
    model_name,
    use_fast=False
)

def make_dataset(ids):
    ds = Dataset.from_list([
        {
            "text": rows[i]["text"],
            "labels": int(rows[i]["label"])
        }
        for i in ids
    ])

    return ds.map(
        lambda batch: tokenizer(
            batch["text"],
            truncation=True,
            max_length=256
        ),
        batched=True,
        remove_columns=["text"]
    )

train_ds = make_dataset(train_ids)
val_ds = make_dataset(val_ids)
test_ds = make_dataset(test_ids)

# Handle class imbalance
train_labels = np.array([
    rows[i]["label"] for i in train_ids
])

weights = compute_class_weight(
    class_weight="balanced",
    classes=np.array([0, 1]),
    y=train_labels
)

class_weights = torch.tensor(
    weights, dtype=torch.float32
)

print("Class weights:", weights)

model = AutoModelForSequenceClassification.from_pretrained(
    model_name,
    num_labels=2,
    id2label={0: "ID", 1: "OOD"},
    label2id={"ID": 0, "OOD": 1}
)

class WeightedTrainer(Trainer):

    def compute_loss(
        self,
        model,
        inputs,
        return_outputs=False,
        num_items_in_batch=None
    ):
        labels = inputs.pop("labels")
        outputs = model(**inputs)
        logits = outputs.logits

        loss_fn = torch.nn.CrossEntropyLoss(
            weight=class_weights.to(logits.device)
        )

        loss = loss_fn(logits.float(), labels)

        return (loss, outputs) if return_outputs else loss

args = TrainingArguments(
    output_dir=str(model_dir),
    num_train_epochs=3,
    per_device_train_batch_size=8,
    per_device_eval_batch_size=16,
    learning_rate=2e-5,
    weight_decay=0.01,
    logging_steps=20,
    save_strategy="no",
    report_to="none",
    fp16=torch.cuda.is_available(),
    seed=42
)

trainer = WeightedTrainer(
    model=model,
    args=args,
    train_dataset=train_ds,
    data_collator=DataCollatorWithPadding(tokenizer)
)

print("\n===== Starting OOD Training =====")
print("CUDA available:", torch.cuda.is_available())

trainer.train()

trainer.save_model(str(model_dir))
tokenizer.save_pretrained(str(model_dir))

print("\n===== Extracting Raw Logits =====")

val_pred = trainer.predict(val_ds)
test_pred = trainer.predict(test_ds)

np.savez_compressed(
    out / "deberta_ood_predictions.npz",
    val_logits=val_pred.predictions,
    val_labels=val_pred.label_ids,
    test_logits=test_pred.predictions,
    test_labels=test_pred.label_ids,
    val_ids=np.asarray(val_ids),
    test_ids=np.asarray(test_ids)
)

print("Validation logits:", val_pred.predictions.shape)
print("Test logits:", test_pred.predictions.shape)

print("\nOOD model saved successfully!")
print("Raw logits saved successfully!")
print("OOD training completed!")
