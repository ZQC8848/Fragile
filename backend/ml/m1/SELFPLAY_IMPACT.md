# M1 和自博弈：跑之前要知道的

M1 只读 `backend/data/selfplay/` 下打包好的数据，不改动自博弈的步骤、清单和引擎。跑完照常 `pack`、push，新数据会被自动并入。

## 提示词版本：不会再导致 `check` 拒收

`selfplay check` 会比较每局记录的 prompt 版本。M1 的 judge 提示词放在两个位置：

| 版本 | 位置 | 对自博弈的影响 |
|---|---|---|
| judge v2 | `backend/prompts/judge_v2.md` | r1 的清单已记录为 `judge: 2`，和仓库一致 |
| judge fit v1（单独问"适不适合现在演"） | `backend/ml/m1/prompts/` | 没有影响：不在 `backend/prompts/`，不会进入自博弈记录的版本 |

以后新增或修改 judge 提示词，都只在 `ml/m1/prompts/` 里加新版本，不动 `backend/prompts/`。

## 本地改了文件会怎样

每局都会记录跑的时候本地改了哪些文件（`selfplay.json` 的 `git.changed`）。M1 按 `rounds.yaml` 处理：
- 改的是 prompt、故事数据、引擎代码或 schema：这一局进入 `excluded`，不用于训练和评估；
- 改了这些文件，但改动已经看过、确认不影响内容：写进 `allowed_edits`，照常使用。目前只有 `backend/engine/llm/client.py`（Windows 上让 codex 找到登录信息的环境变量）；
- 改的是其他文件（如 `.claude/`、`backend/selfplay/`）：照常使用。

所以能在 tag 上不改文件跑，就不要改。不得不改时，记下改了什么、为什么改，并告诉负责 M1 的人。

## 清单不分切分也没关系

r1 的清单把切分记为 `unassigned`。M1 会按引擎、玩家、DM 策略分层，自动分成 train / dev / test 和 5 个交叉验证折（`rounds.yaml` 的 `assign_split`）。新轮次也是一样，在 `rounds.yaml` 里加一条就行。

## 对下一轮的建议（需要改引擎，待组长决定）

现在的日志只记录现场生成场景（`GENERATE_NEW`）的 id，不记录内容。生成的场景因此没法事后还原，不能参与比较。r1 的约 2,400 个决策点里只有约 620 个能组成比较对。如果引擎把生成场景的完整内容也记进日志：
- 能用于训练的数据会明显增加；
- judge 能直接比较"现场生成的场景"和"现成场景"，M1 也就能学会什么时候该生成。
