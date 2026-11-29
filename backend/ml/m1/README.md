# M1：学习式 beat 打分器（DM 的打分器 C）

从自博弈日志构造偏好数据，训练奖励模型 r(局面, 候选)，作为 DM 的打分器 C（backend-design.md §4.1）。
只读 `backend/data/selfplay/` 的压缩包，不改变自博弈流程；数据写在仓库外的 `$M1_DATA`（默认 `~/fragile_m1_data/`）。
跑自博弈前请看 [SELFPLAY_IMPACT.md](SELFPLAY_IMPACT.md)。

## 数据流程

| 阶段 | 模块 | 输出 |
|---|---|---|
| 1 | `extract.py` | `decision_points.jsonl`：DM 每次打分决策时的状态和候选 |
| 2 | `packet.py` | `packets.jsonl`：标注包（状态卡、剧情进展、最近几回合）和候选文本 |
| 3 | `pairs.py` | `pairs.jsonl`：同一决策的两个候选组成一对 |
| 4 | `judge.py` | `judge_labels.jsonl`：LLM judge 的判断，每对正反两种顺序各判一次 |
| 5 | `dataset.py` | `bt_{train,dev,test,nonstandard_test}.jsonl`：两次判断一致的对 |

候选文本不含 beat id、标题、斜率等标签；候选按每局对应的 commit 还原；mock 标签不进入训练集。

```bash
cd backend
uv run python -m ml.m1.run            # 全流程，judge 用 mock（不花钱）
uv run python -m ml.m1.run --live     # 调用真实 judge，需要 backend/.env 里的 DEEPSEEK_API_KEY
uv run python -m ml.m1.stats          # 各阶段计数，以及和上次相比的变化
uv run python -m ml.m1.eval           # A、B、C-linear 等方法的准确率
uv run pytest ml/m1/tests
```

**新的自博弈数据**：照常 `pack`、push 之后，执行 `ml.m1.run --live`。新轮次会被自动发现；已有数据的 id、标签和切分都不变，judge 只给新的对打标签。

## 训练

| 模型 | 代码 | 输入 |
|---|---|---|
| C-linear | `train/bt_linear.py` | 47 个数值特征，纯 Python |
| C-MLP | `train/bt_mlp.py` | 同上，需要 torch |
| C-LoRA | `train/lora_rm.py` | 标注包全文，Qwen2.5-0.5B + LoRA，需要 torch、transformers、peft |

torch 环境和项目的 `.venv` 分开建。下面以 Windows + CUDA 12.8 为例，路径随意：

```bash
python -m venv .venv-m1
.venv-m1/Scripts/python -m pip install torch --index-url https://download.pytorch.org/whl/cu128
.venv-m1/Scripts/python -m pip install transformers peft accelerate safetensors huggingface_hub

R=~/fragile_m1_data/runs
for s in 0 1 2; do
  .venv-m1/Scripts/python -m ml.m1.train.bt_mlp  --data ~/fragile_m1_data --out $R/c_mlp_s$s  --seed $s
  .venv-m1/Scripts/python -m ml.m1.train.lora_rm --data ~/fragile_m1_data --out $R/c_lora_s$s --seed $s
  .venv-m1/Scripts/python -m ml.m1.train.lora_rm --data ~/fragile_m1_data --out $R/c_lora_s$s --seed $s --cv
done
.venv-m1/Scripts/python -m ml.m1.train.compare --runs $R --mlp-cv     # 对比表 → $R/compare.md
```

`--cv` 表示按局留一交叉验证。一个 C-LoRA 模型在 8 GB 显卡上约 1 分钟。

**在 CARC 上跑（可选）**：`train/slurm/` 下有现成的脚本。
1. 上传 `ml/m1/__init__.py`、`ml/m1/train/` 和 `bt_*.jsonl`，分别放到 `/project2/yzhao010_1531/$USER/{code/m1,data/m1}`。
2. 执行 `sed -i 's/\r$//' *.sh *.sbatch`，然后 `bash env_setup.sh`（只需一次）。
3. 先 `mkdir -p .../logs`，再 `sbatch mlp_cpu.sbatch` 或 `sbatch lora_gpu.sbatch`。
4. 只能用 A100、A40 或 L40S，P100 和 V100 不受环境里的 torch 支持。

## 接入引擎

`engine/models/scorer.py` 的 `LearnedScorer` 从 `ml/registry/m1/<版本>/model.json` 加载 C-linear，按 exp(r) 打分。
启用方式：设置 `MODEL_SCORER=trained@v1`，或在 Console 里把 scorer 切到 C。默认仍然是 B；自博弈不使用 C。
C-LoRA 目前只做了离线评估。

- 当前版本：[v1 model card](../registry/m1/v1/model_card.md)
- 三种模型的比较：[comparison_2026-11-28.md](../registry/m1/comparison_2026-11-28.md)

## 版本号

- 标注包的格式改了：`common.PACKET_VERSION` 加 1。
- judge 提示词改了：新增 `backend/prompts/judge_v<N+1>.md`，不改旧文件。

这两种改动都会让受影响的对重新标注，旧标签不会被误用。
