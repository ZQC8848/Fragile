# 跑自博弈前请看：`judge_v2.md` 可能导致 `check` 拒收

M1 新增了 `backend/prompts/judge_v2.md`，它是离线标注用的提示词，游戏里不会调用。自博弈的步骤、清单和引擎都没有改动。

**问题**：`selfplay check` 会比较两个 judge 版本号：一个是清单里记录的，另一个是跑这一局时本机 `backend/prompts/` 下的最高版本。
已有轮次（r1、base20 等）的清单记录的是 `judge: 1`，所以如果跑这些轮次时磁盘上有 `judge_v2.md`，这些局会被拒收。

| 情况 | 结果 |
|---|---|
| 先 `git checkout selfplay-<轮次>`，再跑（quickstart 的做法） | 没问题 |
| 工作区里有未提交的 `judge_v2.md`，再切到 tag 去跑 | 会被拒收：未跟踪的文件会被带过去，`run` 也不会提醒 |
| 以后新建清单的轮次 | 没问题：清单会记录为 `judge: 2` |

**开跑前检查**：

```bash
git checkout selfplay-<轮次>
git status --short --untracked-files=all backend/prompts/    # 应当没有输出；有的话先 git stash -u
```

跑完照常 `pack`、push，数据会被 M1 自动并入。
