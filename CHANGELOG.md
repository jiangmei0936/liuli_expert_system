# 版本说明（CHANGELOG）

本仓库保存评价台（liuli_expert_system）的**两个版本**，通过分支和 tag 标注：

| 版本 | 分支 | Tag | 说明 |
|---|---|---|---|
| **修改后版本**（当前使用） | `master` | `v1-modified-20261209` | 当前服务器上正在运行的评价台代码 |
| **初始版本** | `initial` | `v0-initial-20261204` | 2026-12-04 全量备份，**修改前的评价台代码** |

> 两个版本的差异可用 `git diff v0-initial-20261204 v1-modified-20261209` 查看。

## v0-initial-20261204（初始版本）

**这是评价台最初的版本**（2026-12-04 备份），不含以下改动。

## v1-modified-20261209（修改后版本）

相对初始版本的改动（共 6 个文件）：

| 文件 | 改动 |
|---|---|
| `app/review_quota.py` | 专家推荐逻辑重写：从「按画种配额」改为「按专家最终分数段缺档倾斜」——每档保底 + 剩余按缺档权重分配，每天 120 张，基准 = 专家上次评分（不含今天） |
| `app/db.py` | `score_reviews_on_day` 改为返回专家最终分数段字段（score_verdict / score_label_fixed 等）；新增 `latest_review_day_before`（取专家最近一次评分日） |
| `app/main.py` | 推送基准从「固定昨天」改为「专家上次评分」；`api_score_items` / `api_score_review`（每天 120 张卡控）/ `api_admin_quota`（加 base_day）相应调整 |
| `app/scoring/queue.py` | 评分队列逻辑调整 |
| `services/scorer/Dockerfile` | torch 安装源从 `download.pytorch.org`（海外）改为阿里云 `pytorch-wheels`（`--find-links`），加速构建 |
| `static/js/judge.js` | 专家端配额文案：去掉「每档固定配额」，改为「每日 120 张」等 |
