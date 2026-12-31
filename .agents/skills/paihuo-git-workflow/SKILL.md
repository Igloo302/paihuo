---
name: paihuo-git-workflow
description: Use when creating branches/worktrees, opening or updating PRs, checking CI and conflicts, merging, or cleaning up branches and worktrees in the paihuo repository. Enforces short-lived branches, CI gatekeeping, Python 3.9 compatibility checks, and clean post-merge cleanup.
---

# paihuo Git & PR Workflow

面向「双人 + 多 Agent 高频并行开发」的精简 GitHub Flow 规范。

## 1. 开始工作（短命分支 + 隔离 worktree）

- 唯一长期分支是 `main`，**不要直接向 `main` 提交或推送**（文档与配置改动同样走小 PR）。
- 先同步远端并清理无效引用：
  ```bash
  git fetch --prune origin
  git worktree prune
  ```
- 分支命名：`feat/<slug>`、`fix/<slug>`、`docs/<slug>`、`chore/<slug>`、`refactor/<slug>`、`test/<slug>`。
- 多 Agent 并行时，每个任务使用独立 worktree：
  ```bash
  git worktree add ../paihuo-<slug> -b feat/<slug> origin/main
  ```
- 开工前在对应 GitHub Issue 留言认领，避免重复开发。

## 2. 提交前自检（小 PR、零意外）

- 控制单个 PR 聚焦一件事（建议 300–500 行内）；文档结构大改尽量单独拆 `docs:` PR。
- 仓库支持 **Python 3.9+**（CI 含 `ubuntu-24.04 / 3.9`）：新 `.py` 文件若使用 `X | Y`、`dict | None` 等新式类型注解，必须加上 `from __future__ import annotations`。
- 禁止提交密钥、`api-key.txt`、个人绝对路径（如 `/Users/<name>/...`）或运行态数据；推送前做一次快速检查：
  ```bash
  git diff --cached | grep -E "(/Users/|api-key\.txt|BEGIN .* KEY)" || true
  ```
- 临时目录或工作流文件（如 `.vibeall/`）保持统一策略，不要在每个 worktree 残留无主的未跟踪文件。

## 3. 提 PR 与合并前门禁

- 推送后使用 `gh pr create` 创建 PR，并在正文关联对应 Issue（`Closes #N` 或 `Refs #N`）。
- 合并前必须同时确认：
  1. `mergeable` 为 `MERGEABLE`（无冲突；如有冲突，由**后合入方**先 `merge`/`rebase` 最新 `origin/main` 并重跑受影响测试）；
  2. 所有 Required CI checks 通过（`gh pr checks <num>`）；
  3. 对依赖前置 PR 的 Stacked PR（如 `A -> B`），严格**从底向上**合并，底层合入后立刻将上层追齐到最新 `main`。
- 仓库已开启 `delete_branch_on_merge`，推荐优先使用 `gh pr merge <num> --squash`（或按需 `--merge`）。

## 4. 合并后清理（立刻收尾）

- 切回 `main` 并快进更新：
  ```bash
  git checkout main
  git pull --ff-only origin main
  git fetch --prune origin
  ```
- 移除对应 worktree 与已合并本地分支（先确认 `git status --short` 无重要未提交文件，**严禁对未确认目录盲目强删**）：
  ```bash
  git worktree remove ../paihuo-<slug>
  git branch -d feat/<slug>
  git worktree prune
  ```
- 如远端仍有历史已合并分支，核对 PR 状态为 `MERGED` 后再删除：
  ```bash
  git push origin --delete <branch>
  ```
