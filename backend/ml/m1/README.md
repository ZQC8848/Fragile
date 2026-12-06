# M1：学习式 beat 打分器（DM 的打分器 C）

从自博弈日志构造偏好数据，训练奖励模型 r(局面, 候选)，作为 DM 的打分器 C（backend-design.md §4.1）。
只读 `backend/data/selfplay/` 的压缩包，不改变自博弈流程；数据写在仓库外的 `$M1_DATA`（默认 `~/fragile_m1_data/`）。
跑自博弈前请看 [SELFPLAY_IMPACT.md](SELFPLAY_IMPACT.md)。

## 数据流程

| 阶段 | 模块 | 输出 |
|---|---|---|
| 1 | `extract.py` | `decision_points.jsonl`：DM 每次打分决策时的状态和候选 |
| 2 | `packet.py` | `packets.jsonl`：标注包（状态卡、剧情进展、最近几回合）和候选文本 |
| 3 | `pairs.py` | `pairs.jsonl`：同一决策的两个候选组成一对；`fit_items.jsonl`：每个决策里的每个现成候选 |
| 4 | `judge.py` | `judge_labels.jsonl`：每对正反两种顺序各判一次；`judge_fit_labels.jsonl`：每个现成候选单独判一次"适不适合现在演" |
| 5 | `dataset.py` | `bt_<split>.jsonl`：两次判断一致的对；`bt_gen_<split>.jsonl`：每个候选"适不适合现在演"的一致判断 |

候选文本不含 beat id、标题、斜率等标签；候选按每局对应的 commit 还原；mock 标签不进入训练集。

### 切分（`rounds.yaml`）

| 切分 | 来源 | 用途 |
|---|---|---|
| train / dev / test | r1（标准轮次） | 训练、调参、最终测试 |
| legacy | base20、carc-test20（r1 之前的引擎，narrator、proposer、review 的 prompt 是 v1） | 额外的分布外测试，不训练 |
| nonstandard_test | r1-haosen（非标准设置） | 分布外测试，不训练 |
| excluded | 本地改过会影响内容的文件的局（`content_paths`，`allowed_edits` 里的除外） | 不用，只在报告里列出 |

r1 的清单不分切分（`unassigned`），由 `extract.py` 的 `assign_splits` 按局分配：先按引擎家族、玩家、DM 策略排序，组内按（seed, 局 id）的哈希排序，再依次发牌，每组都接近 70/15/15。每局同时分到一个交叉验证折（0–4），方法相同但用另一个哈希。

每条数据的 `meta` 都带着这局的元数据：`engine_family`（claude、gpt、deepseek，按叙述者的模型判断）、`narrator_model`、`scorer_model`、`player_profile`、`dm_policy`、`fold`。旧轮次的记录没有各角色的模型，引擎家族由用过的模型推断（`engine_source: inferred`）。这些字段只用于评估和分组，不能作为模型输入。

```bash
cd backend
uv run python -m ml.m1.run            # 全流程，judge 用 mock（不花钱）
uv run python -m ml.m1.run --live     # 调用真实 judge，需要 backend/.env 里的 DEEPSEEK_API_KEY
uv run python -m ml.m1.stats          # 各阶段计数，以及和上次相比的变化
uv run python -m ml.m1.eval           # A、B、C-linear 等方法的准确率
uv run pytest ml/m1/tests
```

**新的自博弈数据**：照常 `pack`、push 之后，执行 `ml.m1.run --live`。新轮次会被自动发现；已有数据的 id 和标签都不变，judge 只给新的对打标签。由 `assign_splits` 分配切分的轮次加入新局时，少数相邻的局可能换到别的切分；标签按对保存，不会丢失。

### 演现成场景，还是现场生成（judge fit v1）

导演每次除了现成场景，还可以选 `GENERATE_NEW`，也就是现场写一个新场景。只学"哪个更好"的模型回答不了"都不该演"，所以 judge 还要对每个现成候选**单独**回答一次："现在演它合适吗？还是这一刻更适合现场生成？"（`prompts/judge_fit_v1.md`）。范围包括成对决策里的每个候选，以及只有一个现成候选的决策（r1 里约 1,800 个，大多数决策属于这类）。

为什么不放在成对题里一起问：r1 试标时试过（v3 成对提示词），"适不适合"跟着"哪个更好"走，而"哪个更好"又受位置影响。同一个候选放在前面、赢了就"适合"，放在后面、输了就"不适合"，20 个答案里有 10 个随正反顺序翻转。所以成对题仍用 v2，只比较哪个更好。

C-linear 因此多学一个只看局面的"生成分" r₀(局面)，和成对损失一起训练：只有 r(局面, 候选) > r₀(局面) 时才值得演这个候选（`train/bt_linear.py`）。`ml.m1.eval` 的 generate 部分，把它和 A、B 日志里"候选分是否高于 GENERATE_NEW 的分"做比较，按候选和按决策分别报告。这一轮只做离线评估，引擎里的 C 仍然给 GENERATE_NEW 一个固定比例。

fit 提示词放在 `ml/m1/prompts/`，不放 `backend/prompts/`：放在那里会改变每局自博弈记录的 prompt 版本，`selfplay check` 会拒收版本不一致的轮次。旧轮次已有的 v2 成对标签照常复用。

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

`--cv` 表示在 train + dev + test 上交叉验证，默认按 5 个折（`--cv-by fold`）；`--cv-by session` 是按局留一，`--cv-by engine` 是留一个引擎家族，`--cv-by pairing` 是留一种 beat 组合，`--cv-by beat` 是留一个 beat（一对含两个 beat，会被测两次）。`ml.m1.eval` 另外报告按引擎、玩家、DM 策略、打分模型分组的结果，以及留一引擎（用其他引擎的数据训练，在这个引擎上测试）。一个 C-LoRA 模型在 8 GB 显卡上约 1 分钟（旧数据量）。

**怎么读结果**：r1 只有约 20 种 beat 组合，"记住这对谁常赢"（`pair majority`）在按折交叉验证上就能到 0.78。所以任何模型都要和它并列报告，并看三项它过不了的指标：比它高多少（`situational`）、没见过的组合、没见过的 beat。完整的规则见 [EVAL_PROTOCOL.md](EVAL_PROTOCOL.md)。C-linear 的特征消融：`uv run python -m ml.m1.eval --ablation`（特征组见 `train/features.py` 的 `FEATURE_SETS`）。

**在本机或 Colab 上跑**：`python -m ml.m1.train.run_queue --data <数据> --runs <结果> --job fold:0,1,2 --job pairing:0 ...` 在一张卡上按顺序跑完各个留出分组。已经有结果的分组会跳过，所以中断后可以接着跑。也可以把不同的 `--job` 分给几台机器，最后把结果文件夹合并到一起。Colab 用 [train/colab_lora_cv.ipynb](train/colab_lora_cv.ipynb)，上传包用 `uv run python -m ml.m1.train.colab_bundle --data ~/fragile_m1_data --out <文件夹>` 生成。不要用 T4（不支持 bf16）。在 Windows 上，transformers 要用 4.x：5.x 会去加载需要 triton 的 kernel。`ml.m1.eval --lora <结果>` 汇总三种交叉验证，并在没见过的组合和没见过的 beat 上和 A、C-linear 做配对比较。

**在 CARC 上跑**：r1 的 C-LoRA 交叉验证（按折、留一种组合、留一个 beat，每个分组一个数组任务）一步步见 [train/CARC.md](train/CARC.md)。下面是单次训练的旧流程，`train/slurm/` 下有现成的脚本。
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
