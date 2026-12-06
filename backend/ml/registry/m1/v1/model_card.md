# M1 v1：C-linear

当前接入引擎的打分器 C。启用方式：设置 `MODEL_SCORER=trained@v1`，或在 Console 里把 scorer 切到 C。默认仍然是 B。

- **模型**：线性 Bradley–Terry 奖励，r = w · 标准化后的特征，引擎里按 exp(r) 打分。47 个特征（`ml/m1/train/features.py`）：12 个候选特征，加上候选 × 局面的交叉项。
- **数据**：30 对（base20、carc-test20，r1 之前的引擎），标签来自 DeepSeek-v4-pro judge（`judge_v2`），只用正反两种顺序判断一致的对。
- **结果**：当时按局留一交叉验证 0.74，A 为 0.63（[2026-11-28 比较](../comparison_2026-11-28.md)）。
- **局限**：在 r1 数据上，同样的 C-linear 主要是认出 beat，没有学会看局面；遇到没见过的 beat 时比随机还差（[2026-12-05 比较](../comparison_2026-12-05.md)）。读文本的 C-LoRA 能推广到新 beat，但还没有接入引擎。v1 没有用 r1 数据重训。
