# 在 CARC 上跑 C-LoRA 交叉验证（r1）

目标：按 [EVAL_PROTOCOL.md](../EVAL_PROTOCOL.md)，用 C-LoRA 回答"读文本的模型能不能看懂局面"。在 CARC 上做三种交叉验证：

| 留出方式 | 任务数（每个种子） | 回答什么 |
|---|---|---|
| `fold`（5 折） | 5 | 和 C-linear、"记住常胜方"直接比 |
| `pairing`（留一种 beat 组合） | 18 | 没见过的组合，"记住常胜方"在这里只有 0.5 |
| `beat`（留一个 beat） | 9 | 没见过的 beat |

每个任务训练一个模型：基座 Qwen2.5-0.5B，LoRA rank 8，3 个 epoch，约 460–570 对。下面的命令里，`<netid>` 换成你的 CARC 用户名。

## 0. 前提

- 环境已经按 `train/slurm/env_setup.sh` 建好（2026-11 建过一次，`/project2/yzhao010_1531/<netid>/envs/m1`）。没有的话先跑一次：
  `bash /project2/yzhao010_1531/<netid>/code/m1/train/slurm/env_setup.sh`
- GPU 只能用 A100、A40、L40S，P100 和 V100 不行。

## 1. 本机：准备数据

在 `backend/` 下运行（标注已经完成的话，这一步只是重新生成训练文件）：

```
uv run python -m ml.m1.run --stage dataset
```

要上传的数据是 `~/fragile_m1_data/bt_train.jsonl`、`bt_dev.jsonl`、`bt_test.jsonl`。C-LoRA 只用成对数据，不需要 `bt_gen_*`。

## 2. 本机：上传代码和数据（Git Bash）

```
cd "<仓库>/backend"
scp ml/m1/__init__.py <netid>@discovery.usc.edu:/project2/yzhao010_1531/<netid>/code/m1/
scp -r ml/m1/train <netid>@discovery.usc.edu:/project2/yzhao010_1531/<netid>/code/m1/
scp ~/fragile_m1_data/bt_{train,dev,test}.jsonl <netid>@discovery.usc.edu:/project2/yzhao010_1531/<netid>/data/m1/
```

在 PowerShell 里不能用 `bt_{train,dev,test}` 这种花括号写法（会报"参数列表中缺少参量"），`~` 也换成 `$HOME`，三个文件分开写：

```
scp "$HOME\fragile_m1_data\bt_train.jsonl" "$HOME\fragile_m1_data\bt_dev.jsonl" "$HOME\fragile_m1_data\bt_test.jsonl" <netid>@discovery.usc.edu:/project2/yzhao010_1531/<netid>/data/m1/
```

上传代码的两条在 PowerShell 里照原样可用。这会覆盖 CARC 上旧的代码和数据。旧数据只有几十对；如果想保留旧的运行结果，先把 `runs/m1` 改个名字。

## 3. CARC：登录并修正换行符

```
ssh <netid>@discovery.usc.edu
cd /project2/yzhao010_1531/$USER/code/m1/train/slurm
sed -i 's/\r$//' *.sh *.sbatch
```

Windows 上传的脚本带有 `\r`，不修正的话 bash 会报错。

## 4. CARC：先跑一个任务测时间

```
ONLY=0 bash submit_cv.sh fold 0
squeue -u $USER
```

跑完以后看日志 `/project2/yzhao010_1531/$USER/logs/m1_lora_cv-<作业号>_0.out`：
- 每个 epoch 一行，里面的 `s` 是累计秒数；
- 最后一行有 `train_pairs`、`test_pairs` 和总时间。

**确认三件事**：
1. 有没有报错；
2. 一个任务用了多久。预计 A100 上 10–30 分钟；超过 1.5 小时的话，要先改 `lora_cv.sbatch` 的 `--time`；
3. 显存没有溢出（OOM）。

## 5. CARC：排上全部任务

建议按这个顺序，先拿到最关键的结果：

```
bash submit_cv.sh fold "0 1 2"      # 15 个任务
bash submit_cv.sh pairing 0         # 18 个任务
bash submit_cv.sh beat 0            # 9 个任务
```

- 每个种子会提交一个数组作业，再加一个合并作业。合并作业等数组作业全部结束才运行，生成 `predictions_cv*.jsonl` 和 `metrics_cv*.json`。
- 第 4 步那个测时任务的结果会被重新算一遍，不影响。
- **算力**：按每个任务 20 分钟估，上面三条约 42 个任务、14 个 A100 小时。`pairing` 和 `beat` 先只跑种子 0，结果有意思再补种子 1、2。
- 要换配置（只在交叉验证上调参，不看 test）：
  `ARGS="--rank 16 --epochs 2" bash submit_cv.sh fold 0`
  - 不同配置要放在不同的输出目录里，否则会互相覆盖。最简单的做法是跑之前把 `runs/m1/c_lora_s0` 改个名字，比如 `c_lora_r16_s0`；
  - 报告按目录名里 `_s<种子>` 前面的部分来分组。
- 要换 GPU 类型：`GRES=gpu:a40:1 bash submit_cv.sh fold 0`。

## 6. CARC：检查合并结果

```
ls /project2/yzhao010_1531/$USER/runs/m1/c_lora_s*/
cat /project2/yzhao010_1531/$USER/logs/m1_lora_collect-*.out
```

- 合并作业会列出缺了哪些分组。
- 有任务失败的话，只重跑那几个：`ONLY=3,7 bash submit_cv.sh pairing 0`。然后手动合并：
  `source common.sh && python -m m1.train.lora_rm --data $DATA --out $RUNS/c_lora_s0 --seed 0 --cv --cv-by pairing --collect`

## 7. 本机：下载结果并生成报告

```
mkdir -p ~/fragile_m1_data/runs_carc
scp -r "<netid>@discovery.usc.edu:/project2/yzhao010_1531/<netid>/runs/m1/c_lora_s*" ~/fragile_m1_data/runs_carc/
uv run python -m ml.m1.eval --lora ~/fragile_m1_data/runs_carc
```

报告写在 `~/fragile_m1_data/runs_carc/lora_report.md`，内容包括：
- 每种留出方式的准确率：各种子的均值和标准差，以及多个种子取平均后的结果；
- 同一批行上 A 规则的准确率；
- 按折的结果里，还有"比记住常胜方高多少"和 balcony vs kitchen 组合内的结果。

要和 C-linear 比较，参照 `eval_report.md`（5 折 0.784、没见过的组合 0.661、没见过的 beat 0.460）和 `eval_ablation.md`。

## 8. 怎么判断结果

- **C-LoRA 看懂了局面**：按折的结果比"记住常胜方"高，配对置信区间不跨 0；同时，在没见过的组合或没见过的 beat 上，明显高于 A 规则（0.631）。
- **只有按折高**：它同样是在认 beat，只是认得更准。
- **全部和 A 差不多**：在这个数据量下，文本也没带来局面信号。这时要考虑更大的基座（1.5B），或者先增加数据的 beat 多样性。
