# 自博弈上手指南（队友版）

这份文档只讲一件事：**你拿到一片自博弈任务之后，从配置到把结果推上 GitHub，一步一步怎么做**。为什么这样设计、玩家性格怎么生成、各模型的比例，见 [selfplay.md](selfplay.md)；人工标注见 [annotation.md](annotation.md)。

先说整体：每一轮由负责人生成一份"清单"（每一局的人格、引擎配置、玩家模型、DM 策略、随机种子都已经定好），切成几片，每人领一片。

> **r1 起的变化（2026-11-30）**：引擎不再只用 DeepSeek。每片 70 局里大约 32 局由 Claude 订阅当引擎、31 局由 Codex 订阅当引擎、7 局由 DeepSeek 当引擎，哪一局用哪套，清单给了一个默认的搭配。所以按默认跑的话你主要花的是**订阅额度**，DeepSeek 只要够跑 7 局（约 $2）。
>
> **你也可以自己选模型**：想全用 Codex、全用 DeepSeek、用 Haiku，或者用清单里根本没有的模型，都可以，见 4.2 的"换模型"。跑出来的数据照常收，不会被拒。你要做的只有三步：**跑、打包、推送**。你不需要做任何选择，也不需要理解人格怎么抽样的。

```
负责人：生成清单 → 提交并打 tag → 通知大家
你：    检出 tag → 跑你那一片 → 打包 → 推送
负责人：校验整轮 → 出报告
```

## 1. 你需要有什么

| 项 | 要求 |
|---|---|
| 电脑 | Mac 或 Linux，能联网；跑的时候**不能休眠**（一片通常要跑几个小时，见第 8 节） |
| 软件 | git、[uv](https://docs.astral.sh/uv/)、Python 3.13（uv 会装）。不需要 Node，也不需要 git-lfs |
| 订阅（必需） | Claude（`claude` 命令行）和 GPT（`codex` 命令行），都要登录。每片约九成的局靠这两个订阅跑；缺哪一个，那一套引擎的局就会被跳过并列出来，见第 5 节 |
| API key | **DeepSeek** 一个，用你自己的，不要借别人的。只有每片 7 局的基线用得到，余额够 $2 到 3 即可 |
| 磁盘 | 一片 70 局大约 40 MB（压缩后约 4 MB） |
| 费用 | 订阅引擎的局不花 API 费，花订阅额度；DeepSeek 的 7 局约 $0.2 到 0.3 一局，见第 8 节 |

## 2. 一次性配置（约 10 分钟）

```bash
git pull
cd backend
uv sync
cp .env.selfplay.example .env       # 已经有 .env 的话，把里面那一行 key 加进去即可
```

打开 `backend/.env`，填一行：

```
DEEPSEEK_API_KEY=你的 key
```

`.env` 已被 gitignore，**不要提交，也不要发到群里**。模型的名字、端点、价格都在 `backend/selfplay/profiles.yaml`（提交进仓库的，全组一致），你不用也不要改它。

Claude 和 GPT 订阅各登录一次：

```bash
claude /login            # 选第 1 项 "Claude account with subscription"，不要选 API usage billing
codex login              # 用 ChatGPT 账号登录；codex login status 可以看状态
```

然后检查配置：

```bash
uv run python -m selfplay doctor --probe
```

`--probe` 会真的让 claude 和 codex 各回答一次（几秒钟，花一点点订阅额度）。**不加 `--probe`，doctor 只检查命令装没装，不验证登录**，登录过期时也会显示 ok。输出长这样：

```
  ok  profile: claude-haiku      2.1.x (Claude Code) answered in 3s
  ok  profile: deepseek-flash    reachable, key accepted
  NO  profile: gpt               codex did not answer: ...

  NO  engine: claude              cannot run here: fix gpt
  NO  engine: codex               cannot run here: fix gpt
  ok  engine: deepseek            its sessions can be played here
```

`engine:` 那几行说的是**这台电脑能跑哪几套引擎的局**。一套引擎要它用到的所有模型都通才算能跑：`claude` 和 `codex` 两套的局里，玩家可能是 Claude 也可能是 GPT，所以两个订阅缺一个，这两套就都标 NO。NO 的引擎不影响其他引擎的局，但要么修好它，要么跑完后把被跳过的局告诉负责人（第 5 节）。

## 3. 负责人做的事（你不用做）

负责人为每一轮做三件事，做完会在群里通知你，通知里有轮次名（下面以 `r1` 为例）：

1. `uv run python -m selfplay manifest --round r1 --n 420 --shards 6`：生成清单 `backend/selfplay/manifests/r1/`，其中 `shard-01.json` 到 `shard-06.json` 是每人的那一片。同一个轮次名永远生成同一份清单，已经存在会拒绝覆盖。
2. 提交清单并打 tag：`git tag selfplay-r1`，然后连 tag 一起推送（`git push` 和 `git push origin selfplay-r1`）。队友 `git fetch origin --tags --force` 之后才看得到这个 tag。
3. 全部跑完后：`uv run python -m selfplay check r1`（校验）和 `report r1`（统计报告）。

**在负责人通知你之前，不要自己运行 `manifest`。** 你的片是哪一个（`shard-03` 这样的编号），也在通知里。

## 4. 每一轮你要做的

### 4.1 检出这一轮的版本

```bash
git fetch origin --tags --force
git checkout selfplay-r1        # 会提示 detached HEAD，这是对的
cd backend
uv sync
```

`--force` 不能省：`selfplay-r1` 这个 tag 在 2026-11-30 重新打过（指向新规则的版本），不加 `--force` 你本地会留着旧的那个。

**建议所有人用同一个 tag 的代码跑**，不是 `main`。不在 tag 上或者工作区有改动，`run` 不会拒绝，只打印一行 `note:` 提示，跑出来的局照常收，只是会被标出来。如果你改的是 prompt、剧本数据或引擎代码，推送时在群里说一声，因为这会让你的局和别人的不一样。

### 4.2 跑

```bash
uv run python -m selfplay run --shard selfplay/manifests/r1/shard-03.json --budget-usd 4
```

把 `shard-03` 换成你的片。它会：

- **按引擎一组一组跑**：先跑这一片里 Claude 引擎的局，跑完再跑 Codex 引擎的，最后跑 DeepSeek 的 7 局。每组开始时打印一行 `engine claude: 32 sessions`；
- 每开始、结束一局打印一行：局号、引擎、玩家模型、DM 策略、状态、结局、回合数、耗时、花费；
- 在 `backend/data/selfplay_raw/r1/shard-03/` 下为每局建一个文件夹，所有记录都在里面（这个目录不进 git）；
- `--budget-usd` 只管 API 费用（也就是 DeepSeek 那 7 局），到了就不再开新局。订阅引擎的局显示 $0.000；
- 订阅引擎同时跑 3 局，DeepSeek 引擎同时跑 6 局。

**撞到订阅的用量上限怎么办**：这是预料之中的，不是出错。屏幕上会出现 `paused` 行，命令最后提示 `Usage limit reached for claude_cli`。这时已经跑完的局都保留着，撞到上限的那一局下次整局重跑。你可以：

- 等额度恢复后重跑**同一条命令**；
- 或者把剩下的局换到别的模型上跑，例如 Claude 的额度用完了：加 `--engine codex`（见下面的"换模型"）。

**换模型**：清单里每局的引擎和玩家只是默认搭配，你可以换成任何你有的模型。下面的选项对这一次要跑的局（也就是还没跑完的局）全部生效：

```bash
uv run python -m selfplay models                                   # 列出现成可选的配置和模型
uv run python -m selfplay run --shard ... --engine codex           # 引擎全用 Codex 那一套
uv run python -m selfplay run --shard ... --engine-model deepseek-flash   # 七个引擎角色都用同一个模型
uv run python -m selfplay run --shard ... --player claude-haiku    # 换玩家模型
```

三个选项可以组合，也可以配合 `--session`、`--max-sessions` 只换一部分局。想用列表里没有的模型（别的 API、别的 Claude 型号等）：把 `backend/selfplay/profiles.local.example.yaml` 复制成同目录的 `profiles.local.yaml`，照里面的例子加一个 profile，key 写在 `.env` 里。这个文件不进 git，所以不会让工作区变脏，也**不需要 `--allow-dirty`**。

每局实际用的模型都会记进这一局的记录，`check` 只统计、不拒收。唯一的请求：清单里分给 DeepSeek 的那 7 局如果你有余额，尽量按原样跑，它们是和旧数据对照用的基线。

常用选项：

| 选项 | 用途 |
|---|---|
| `--concurrency 3` | 同时跑几局。出现大量 429（限流）报错时调低 |
| `--max-sessions 5` | 这次只开始 5 局，用来先试一试速度 |
| `--retry-errors` | 重跑上次状态是 error 的局（见第 5 节） |
| `--session r1-0042` | 只跑某一局，可重复写多个 |
| `--engine codex` | 这一次要跑的局全部用这套引擎（`claude`、`codex`、`deepseek`，或你自己加的） |
| `--engine-model 模型` | 这一次要跑的局，七个引擎角色都用这一个模型 |
| `--player 模型` | 这一次要跑的局全部用这个玩家模型 |
| `--budget-usd N` | 费用上限，到了就停，不会多花 |

`--allow-dirty` 已经不需要了（加不加都能跑）。

**让电脑别休眠**：Mac 上在命令前面加 `caffeinate -i`：

```bash
caffeinate -i uv run python -m selfplay run --shard selfplay/manifests/r1/shard-03.json --budget-usd 8
```

终端窗口不要关；合上笔记本盖子等于休眠。

### 4.3 看进度、中断和续跑

- 屏幕上的 `ended` 行就是跑完一局。`max_turns` 也算完成（这一局打满了 60 回合），`error` 是出错了（第 5 节）。
- **中断了（Ctrl-C、断网、休眠）没关系**：重新运行**同一条命令**，已经完成的局会跳过，没跑完的局整局重跑，不会重复花钱（已经调用过的结果会缓存）。
- 跑完时会打印一段汇总，重点看 `statuses`（各状态各几局）、`unavailable`（被跳过的局）、`not_started_budget`（因为预算到了没开始的局）、`paused_usage_limit`（因为订阅额度到了留到下次的局）、`spent_usd`（花费）。这几个列表都是空的、`statuses` 里全是 `ended` 或 `max_turns`，就是完整跑完了。

屏幕上偶尔出现的 `llm ... failed` / `llm ... unusable` 警告行是正常的（模型偶尔超时或返回格式不对，系统会自动重试或换模型）。如果**连续刷屏**，才说明有问题，见第 5 节。

### 4.4 打包并推送

```bash
uv run python -m selfplay pack --shard selfplay/manifests/r1/shard-03.json
```

它会把已经跑完的局各压成一个 `.tar.gz`，写到 `backend/data/selfplay/r1/shard-03/`；没跑完的局不会打包，会列在输出里。然后**回到 main** 提交：

```bash
git switch main
git pull --rebase
git add backend/data/selfplay/r1/shard-03
git commit -m "selfplay r1 shard 03"
git push
```

打包的数据文件是新增的未跟踪文件，切回 main 时会原样保留；每个人只写自己那一片的目录，所以不会冲突。**推送成功之前，不要删 `backend/data/selfplay_raw/`**，那是你唯一的原始记录。

## 5. 出问题怎么办

| 你看到的 | 原因 | 怎么办 |
|---|---|---|
| `Failed to authenticate: OAuth session expired and could not be refreshed` | claude 或 codex 的登录过期了 | 重新登录（第 2 节），用 `doctor --probe` 确认后，用 `--retry-errors` 重跑 |
| `429 ... account ... is suspended due to insufficient balance` | DeepSeek 账户没钱了 | 充值；这条不会被 doctor 发现（key 是有效的，只是没余额）。充值后 `--retry-errors` |
| 某一局几秒钟就 `error`，`error` 字段写着 "the player model failed 3 turns in a row" | 玩家那个模型一直调不通（登录、余额、网络） | 看 `selfplay.json` 里的 `error`，修好原因后 `--retry-errors`。系统故意让它早停，不让它白跑一整局 |
| 汇总里有 `unavailable` | 清单里分给你的某些局，要用你电脑上没有的模型（比如没装 Codex，或 DeepSeek 没填 key） | 修好再重跑同一条命令，或者直接换成你有的模型跑（4.2 的"换模型"） |
| `paused` 行，汇总里有 `paused_usage_limit` | 订阅的用量上限到了 | 不是出错。等额度恢复后重跑同一条命令，或者用 `--engine` 等选项把剩下的局换到别的模型上 |
| 开头有一行 `note: this checkout is at ...` | 你不在本轮的 tag 上 | 不影响运行。想用标准版本就照提示切过去 |
| 汇总里有 `not_started_budget` | 预算到了，还有局没开始 | 想继续就调高 `--budget-usd`，用同一条命令重跑 |
| 开头有一行 `note: ... tracked files differ` | 你改过仓库里的文件 | 不影响运行。改的若是 prompt、剧本或引擎代码，推送时说明 |
| 一直刷 429 / 超时 | 并发太高被限流 | `--concurrency 3`，再不行 `--concurrency 2` |
| 负责人说你的局不在 tag 上 | 没有在 tag 上跑 | 数据照收；是否重跑由负责人看差了哪些改动再定 |
| 其他，或者你觉得是代码的 bug | | **不要自己改代码**。改了代码这一轮的数据就不可比了。把报错截图发给负责人，由负责人决定修了之后是否重新打 tag |

## 6. 想看看跑出来的内容

一局的所有记录在 `backend/data/selfplay_raw/r1/shard-03/<局号>/`，其中最有用的：

| 文件 | 内容 |
|---|---|
| `selfplay.json` | 状态、结局、回合数、各模型的 token 和费用、耗时、报错信息 |
| `persona.json` | 这一局玩家的人格卡、目标、立场、引擎配置、玩家模型和 DM 策略 |
| `player.jsonl` | 玩家每次尝试写了什么，被拒的原因 |
| `turns.jsonl` | 每回合的完整链路（玩家输入、世界规则、DM 选的 beat、叙述者的正文、guard 检查、耗时） |

直接读 JSON 不方便，可以生成可读的逐回合记录（加 `--zh` 同时生成中文版，用 deepseek 翻译，花费很少）：

```bash
uv run python -m selfplay transcript r1-0007 --round r1 --zh
```

生成的 `transcript.md` 和 `transcript.zh.md` 就在那一局的文件夹里。看整片的统计（结局分布、被拒率、费用等）：

```bash
uv run python -m selfplay report r1 --raw
```

## 7. 红线

- **不要提交 `.env`，也不要把 key 发给任何人。**
- **不要改 `backend/prompts/`、`backend/data/` 和引擎代码**。这是唯一真正要紧的一条：改了它们，你的局和别人的就不是同一种数据。真要改，先在群里说。
- **不要运行 `manifest`**。
- 换模型不用改任何文件：用 `--engine`、`--engine-model`、`--player`，自己的模型写进 `profiles.local.yaml`，见 4.2。你另存一份清单副本、改里面的引擎和玩家再用 `--shard` 指过去，也可以，效果一样。
- 不要在推送成功之前删 `selfplay_raw/`。
- 数据里没有真实个人信息（玩家的名字是随机的英文名，玩家是 LLM），可以放心提交；日志里也不会记录 key。

## 8. 时间和费用参考

来自 2026-11-09 的 10 局试跑（pilot）实测：

| 项 | 数字 |
|---|---|
| 每局时间 | 18 到 31 分钟（一局 12 到 37 回合，每回合平均约 28 秒） |
| 每局费用 | $0.12 到 0.31，平均约 $0.22，约 60 万 token |
| 同时跑 6 局 | 约每小时跑完 14 局 |
| 一片 100 局 | 约 7 小时，约 $22；建议晚上开着，用 `caffeinate -i` |
| Claude、GPT 的局 | 一次一局，每局约 20 到 30 分钟，订阅额度，不花 API 费（引擎部分仍用 DeepSeek，约 $0.2 一局） |

时间主要花在叙述者和 guard 上，不是你的电脑，换一台快的电脑不会明显更快。

## 9. 还有疑问

- 为什么用这些模型、为什么一局只用一个玩家模型、人格卡怎么来的：[selfplay.md](selfplay.md) §2 到 §6。
- 每一轮的目标和规模、什么时候进入下一轮：[selfplay.md](selfplay.md) §10。
- 数据拿来做什么（标注、训练）：[annotation.md](annotation.md)、[backend-design.md](backend-design.md)。
- 其他问题直接在群里问负责人。
