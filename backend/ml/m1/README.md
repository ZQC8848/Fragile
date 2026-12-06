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

不放在成对题里一起问：r1 试标时（v3 成对提示词）"适不适合"跟着位置和输赢走，20 个答案里有 10 个随正反顺序翻转。所以成对题仍用 v2，只比较哪个更好。

C-linear 因此多学一个只看局面的"生成分" r₀(局面)，和成对损失一起训练：只有 r(局面, 候选) > r₀(局面) 时才值得演这个候选（`train/bt_linear.py`）。`ml.m1.eval` 的 generate 部分把它和 A、B 日志里"候选分是否高于 GENERATE_NEW 的分"比较，按候选和按决策分别报告。这只是离线评估，引擎里的 C 仍然给 GENERATE_NEW 一个固定比例。fit 提示词为什么放在 `ml/m1/prompts/`，见 [SELFPLAY_IMPACT.md](SELFPLAY_IMPACT.md)。

## 训练

| 模型 | 代码 | 输入 |
|---|---|---|
| C-linear | `train/bt_linear.py` | 47 个数值特征，纯 Python |
| C-MLP | `train/bt_mlp.py` | 同上，需要 torch |
| C-LoRA | `train/lora_rm.py` | 标注包全文，Qwen2.5-0.5B + LoRA，需要 torch、transformers 4.x、peft |

torch 环境和项目的 `.venv` 分开建（例如 conda 环境，装 CUDA 版 torch 和 `transformers<5 peft accelerate safetensors`）。在 Windows 上 transformers 5.x 会去加载需要 triton 的 kernel，所以用 4.x。下面的 `python` 指这个环境：

```bash
D=~/fragile_m1_data; R=$D/runs_r1
python -m ml.m1.train.lora_rm --data $D --out $R/c_lora_final_s0 --seed 0          # 在 train 上训练，评估各切分
python -m ml.m1.train.lora_rm --data $D --out $R/c_lora_s0 --seed 0 --cv --cv-by fold   # 交叉验证
python -m ml.m1.train.latency --data $D --run $R/c_lora_final_s0 --device cuda     # 一次决策的打分延迟
```

`--cv-by` 可选：`fold`（5 折，默认）、`session`（按局留一）、`engine`（留一个引擎家族）、`pairing`（留一种 beat 组合）、`beat`（留一个 beat，一对含两个 beat，会被测两次）。`ml.m1.eval` 另外报告按引擎、玩家、DM 策略、打分模型分组的结果。

**怎么读结果**：r1 只有 18 种 beat 组合，"记住这对谁常赢"（`pair majority`）在 5 折上就有 0.78。任何模型都要和它并列报告，并且看三项它过不了的指标：比它高多少（`situational`）、没见过的组合、没见过的 beat。规则见 [EVAL_PROTOCOL.md](EVAL_PROTOCOL.md)。C-linear 的特征消融：`uv run python -m ml.m1.eval --ablation`。

**跑交叉验证**：`python -m ml.m1.train.run_queue --data <数据> --runs <结果> --job fold:0,1,2 --job pairing:0 ...` 在一张卡上按顺序跑完各个留出分组。已有结果的分组会跳过，所以中断后可以接着跑；不同的 `--job` 也可以分给几台机器，最后把结果文件夹合并。Colab 用 [train/colab_lora_cv.ipynb](train/colab_lora_cv.ipynb)，上传包用 `uv run python -m ml.m1.train.colab_bundle --data ~/fragile_m1_data --out <文件夹>` 生成，不要用 T4（不支持 bf16）。CARC 见 [train/CARC.md](train/CARC.md)。`uv run python -m ml.m1.eval --lora <结果>` 汇总三种交叉验证，并在没见过的组合和没见过的 beat 上和 A、C-linear 做配对比较。

**张力弧和 B 的成本**：`uv run python -m ml.m1.arc_report` 只读自博弈日志，按 DM 策略和引擎统计每局的张力弧误差（M4 测出的张力和目标弧的差），以及 DM 决策的构成和打分器 B 每次调用的延迟、花费。

## 接入引擎

`engine/models/scorer.py` 的 `LearnedScorer` 从 `ml/registry/m1/<版本>/model.json` 加载 C-linear，按 exp(r) 打分。启用方式：设置 `MODEL_SCORER=trained@v1`，或在 Console 里把 scorer 切到 C。默认仍然是 B；自博弈不使用 C。C-LoRA 只做了离线评估。

- 当前版本：[v1 model card](../registry/m1/v1/model_card.md)
- r1 上的比较：[comparison_2026-12-05.md](../registry/m1/comparison_2026-12-05.md)

## 版本号

- 标注包的格式改了：`common.PACKET_VERSION` 加 1。
- judge 提示词改了：新增 `backend/prompts/judge_v<N+1>.md`，不改旧文件。

这两种改动都会让受影响的对重新标注，旧标签不会被误用。
