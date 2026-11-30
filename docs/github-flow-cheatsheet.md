# GitHub 协作流程速查

## 一条主线

不在 main 上直接改代码 → 开分支 → 提交 → 推送 → 开 Pull Request → 审查 + CI 全绿 → 合并回 main

## 核心概念

- **分支 branch**：从 main 拉出的平行线，随便改不影响主线。命名写清目的，如 `feature/xxx`、`fix/xxx`、`practice/xxx`。
- **提交 commit**：一次存档点，说明写清做了什么。
- **推送 push**：把本地提交传到 GitHub。
- **Pull Request**：分支并回 main 的申请单，含改动列表、改动原因、CI 结果。
- **审查 review**：逐行看 diff，评论、要求修改或批准。
- **合并 merge**：批准后并入 main，产生合并提交。
- **Issue**：任务与 bug 单。PR 里写 `Fixes #编号`，合并后自动关闭对应 Issue。

## GitHub Actions（CI）

- 配置在 `.github/workflows/*.yml`：写明什么时候触发、在哪台云端机器上、依次跑哪些命令。
- 常见触发：push 到 main、开或更新 PR。
- job 可以并行；step 顺序执行，一步失败整个 job 标红。
- CI 的机器是全新的：本地有的目录、装好的依赖、改过的文件，CI 上都没有。本项目 uploads 目录事件就是这个坑。
- PR 上的红叉/绿勾就是 checks；可设置分支保护，要求全绿才能合并。

## 日常操作

1. 开分支改代码，小步提交。
2. 开 PR，描述写清：改了什么、为什么、怎么验证的。
3. 看 CI：仓库页 Actions → 失败的那次 → 红叉 step 看日志。
4. 全绿 + 审查通过 → 合并（新手默认用 merge）。

## 本文件是怎么来的

这是一次实训练习的产物：练习分支 `practice/git-flow-demo` 上的一个提交，通过 PR 并回 main。看完整个流程后，本文件可以保留作速查，也可以删掉。
