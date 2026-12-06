"""Build the folder to upload to Google Drive for colab_lora_cv.ipynb: m1_code.zip (ml/m1/__init__.py and ml/m1/train,
as package m1) and data/bt_{train,dev,test}.jsonl. Upload the folder's contents to MyDrive/fragile_m1/.

    uv run python -m ml.m1.train.colab_bundle --data ~/fragile_m1_data --out ~/fragile_m1_data/colab_upload
"""

from __future__ import annotations

import argparse
import shutil
import zipfile
from pathlib import Path

M1 = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    (a.out / "data").mkdir(parents=True, exist_ok=True)
    files = [M1 / "__init__.py", *(p for p in sorted((M1 / "train").rglob("*"))
                                   if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".ipynb")]
    with zipfile.ZipFile(a.out / "m1_code.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, Path("m1") / p.relative_to(M1))
    for s in ("train", "dev", "test"):
        shutil.copy2(a.data / f"bt_{s}.jsonl", a.out / "data" / f"bt_{s}.jsonl")
    print(f"{len(files)} code files -> {a.out / 'm1_code.zip'}; data -> {a.out / 'data'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
