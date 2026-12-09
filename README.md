# 美术评价台

平台包含两类评价业务，当前专家端仅开放评分审判：

1. **评分审判** — 看作品原图和本地模型给出的分数（老记录还带历史评语），判断准不准。不认同就写出你认为正确的分数 / 评语和原因。这是喂回模型的反馈数据。
2. **生图评价**（内置生图执行已移除，仅保留历史数据查看与评价）— 对比「参考原图 vs 线上流程生成图」，打分 + 写意见。

外加一个 `/admin` 后台：管理专家账号、按日上传评分图库、查看历史生图数据，看谁评了多少、修改率多少、模型分整体偏高还是偏低。

**专家和管理员是两套完全独立的身份。** 管理员只能从 `/admin` 登录，进不了评价页，也不参与任何评价统计；专家只能从前台登录，进不了后台。两边 Cookie 名不同，同一浏览器可以同时开着互不顶号。

## 评分架构：独立 scorer 服务 + 版本化 HTTP 契约

- **评分**由独立的 `scorer` 容器执行：`services/scorer`（单 uvicorn worker 常驻，
  本地加载 `.pt` 评分模型做原生推理），平台 `app/scoring/service.py` 只做 HTTP
  客户端。双端共享 `contracts/scoring.py` 的 v1 协议：`GET /v1/health`、
  `GET /v1/ready`、`POST /v1/score`（multipart 上传字节）。详情见
  [docs/scoring-service.md](docs/scoring-service.md)。
- **热插拔**是蓝绿换服务：管理员在后台输入候选地址「检查并切换」，平台先探
  `/v1/ready` 再把 `{service_url, model_id, model_version}` 原子写进
  `data/config/scoring_backend.json`；在途评分沿用调用起点的旧端点快照，
  失败不改动现有配置。换掉哪个后端实现平台代码不用动。
- `SCORING_SERVICE_TIMEOUT` 是客户端 HTTP 读超时：超时只是这次调用失败重试，
  常驻模型不会被杀；服务侧并发占满（`SCORER_MAX_CONCURRENCY`，默认 2）回 429。
- 后台「评分系统」健康标 = 对活动端点 `/v1/ready` 的查询结果；scorer 的就绪 =
  模型网络、权重与预处理器初始化完成（启动不做推理探针）。
- **本地推理**：评分完全离线，不调用任何模型提供商接口、不上传 OSS、不依赖
  旧 runtime。模型资产只有 `./data/scorer/model/`（`best.pt` checkpoint +
  `backbone/` 配置），compose 只读挂到 scorer 的 `/models`。
- 模型只出分数：不识别画种、不生成评语、不门控照片。画种由上传时人工选定
  （七个评审类别）；未分类的老条目可在后台问题列表里指派后再重新评分。
- **生图执行已移除**：平台只保留原生 .pt 评分执行；生图创建接口
  `POST /api/upload` 与 `POST /api/admin/library/generate` 已删除（404），
  历史生图条目、评价与媒体仍可查看。web 不携带旧 runtime 及
  provider/OSS SDK，`docker-compose.generation.yml` 已删除。

## 反馈重训练平台（实施中）

专家反馈核实、数据治理、训练评估和人工发布的目标方案见
[架构方案](docs/training/architecture.md)，业务答复与剩余问题见
[决策记录](docs/training/decisions.md)，每轮评估指标与截图口径见
[训练评估报告](docs/training/evaluation-report.md)。B0 初始数据与权重已独立复制、校验并登记；
数据中心及反馈、训练、发布闭环代码已完成隔离验证，管理 Web 已正式上线；正式 Trainer（systemd 低权限沙箱 worker）与模型控制器（私网容器）已接入管理后台——仍全部手动驱动，尚无正式训练/候选/发布/删除。真实交付状态见
[实施状态](docs/training/implementation-status.md)，不表示已启动训练或替换线上模型。
训练 worker 与受管候选执行器的运维接口分别见
[worker-service](docs/training/worker-service.md) 与
[model-control-service](docs/training/model-control-service.md)。

## 启动

```bash
cd /data/liuli_expert_system
[ -f .env ] || cp .env.example .env   # 只在 .env 不存在时复制；别把已配好的 .env 覆盖掉
chmod +x run.sh
./run.sh -d              # 等价于 docker compose up --build -d
```

开发测试环境：`pip install -r requirements/development.txt`——核心
`requirements.txt` 之外只加测试用的 `httpx<0.28`。默认 web 镜像不带
provider/OSS/测试依赖。

专家评价台 `http://<host>:8766/`，管理后台 `http://<host>:8766/admin`。

**部署用的 compose 文件**在 `.devin/deploy/compose.remote.yml`（固定镜像 +
migration 路径），校验/查看时用 `--project-directory` 指到项目根，相对路径才对得上：

```bash
docker compose --project-directory /data/liuli_expert_system \
    -f .devin/deploy/compose.remote.yml config -q
```

不要另起第二套 stack：改动通过正在运行的那套部署配置生效。

评分不再需要模型提供商 / OSS 凭据。scorer 只读这些环境变量
（compose 已配好默认值）：

| 变量 | 用途 |
|---|---|
| `SCORER_CHECKPOINT` / `SCORER_BACKBONE` | checkpoint 与 backbone 配置路径（默认 `/models/best.pt`、`/models/backbone`） |
| `SCORER_DEVICE` | `cpu`（默认）或 `cuda` |
| `SCORER_TTA` / `SCORER_THREADS` / `SCORER_MAX_CONCURRENCY` | 镜像翻转 TTA、CPU 线程数、并发上限 |
| `SCORER_MODEL_ID` | 部署身份 id（默认 `art-score-clip`）；版本是权重+配置+TTA 的自动 sha256 指纹 |

compose 已把 `./data/scorer/model` → `/models` 只读挂载给 **scorer**。旧
`runtime/art_eval.env` 随内置 runtime 一并移除，平台与 scorer 都不读它。

必填变量：

| 变量 | 说明 |
|---|---|
| `ADMIN_USERNAMES` | 逗号分隔的用户名，只有这些账号能进 `/admin`，且它们不能用作专家账号 |
| `ADMIN_PASSWORD` | 名单里的账号在启动时若不存在，用这个密码自动建号。上线前务必改掉 |

平台 web 侧只配 `SCORING_SERVICE_URL` / `SCORING_SERVICE_TOKEN` /
`SCORING_SERVICE_TIMEOUT`；scorer 侧变量见上表。旧远程评分字段
（`ART_EVAL_BASE_URL` / `ART_EVAL_API_KEY` / `ART_EVAL_POLL_INTERVAL` /
`ART_EVAL_UPLOAD_TIMEOUT` / `ART_EVAL_PROMPT` / `ART_EVAL_PROVINCE` /
`ART_EVAL_CHAT_TIMEOUT`）已废弃移除或改名。各变量的归属与已移除字段见
[docs/configuration.md](docs/configuration.md)。

改完 `ADMIN_USERNAMES` 要重启容器，权限在启动时同步：名单里缺的账号会被建出来，名单外的账号一律降为专家并踢掉后台会话。

忘记管理员密码时，把 `ADMIN_PASSWORD_RESET` 置为 `1` 重启一次，密码会被强制写回 `ADMIN_PASSWORD`，然后记得改回 `0`。

## 管理员：管理专家账号

后台「用户管理」页：

- **新建账号** — 给专家开号并设初始密码。专家也可以自己在前台注册，权限一样
- **改密码** — 重置后该账号的登录态立即失效
- **停用 / 启用** — 停用会立刻把人踢下线并挡住再次登录，已提交的审判数据保留
- **删除** — 连同该账号的全部审判和评价记录一起清掉，不可恢复
- **明细** — 看这个人审判过哪些图、把分数改成了多少、理由是什么

管理员账号本身不出现在这张表里，也改不了：它由 `ADMIN_USERNAMES` 决定。

## 管理员：上传图片库

后台「图片库上传」页，两种库都以**日**为单位归档：

- **评分图库**：传手绘作品原作并**选定画种**（七个评审类别，必填）→ 落到
  `data/scores/{日期}/` → 后台线程通过 HTTP 调用常驻 scorer 的本地模型评分 →
  拿到分数才进专家的审判池。单张耗时取决于部署硬件与队列并发，可以关页面。
- **生图图库**：上传接口已随内置生图执行删除（404）；历史条目仍可在
  「图片库管理」查看与删除。

评分条目的状态：

| 状态 | 含义 |
|---|---|
| `pending` / `scoring` | 在评分队列里 |
| `ready` | 拿到分数（老记录可能还带历史评语），进入审判池 |
| `gated` | 返回里没有任何分数/档位（空评分卡），不进审判池 |
| `failed` | 模型加载 / 评分服务报错或未选画种，后台可指派画种后点「重新评分」重试 |

注意评分图库要传**手绘作品**并选对画种；本地模型不拒评照片，传错图会照常出分但无意义。

## 专家：每日评审配额

「待评审」不再把整库摊开，而是按**七个画种类别**分推：
素描头像、素描静物、色彩静物、色彩风景、单人速写、多人速写、场景速写。

- 每个专家**每天每个类别只推 15 张**（合计 105 张），可用 `REVIEW_DAILY_QUOTA` 调整
- 当天评满某一类就不再往下发，第二天按「权重 → 批次 → 入库时间」的顺序继续
- 画种在建库时人工选定（本地模型不识别画种）；老「未分类」批次不参与推送，可在后台问题列表指派画种后重新评分
- 配额按**首次提交**时间算，改判已判过的条目不占新名额

## 管理员：统计口径

- **审判覆盖率** = 有人审判过的图 / 已评分的图
- **修改率** = 分数或评语至少一项被判为不正确 / 该账号的审判条数
- **分数修改率**、**评价修改率** 同理，分开算
- **调高 / 调低** = 用户修正分 − AI 分。修正分优先取用户填的精确分，没填就取所选分档的中点
- **平均净偏移** 为正说明模型整体给低了，为负说明整体给高了
- **AI 分档准确度分布** 按 AI 给出的分档聚合，哪一档修改率高就是该调的地方

审判记录会快照当时的 AI 分数，之后重新评分不影响历史反馈的可比性。

## 专家怎么用

在前台 `http://<host>:8766/` 自助注册或用管理员开的号登录。

**评分审判**：首页点「评分审判」→ 点卡片直接进全屏看图（双击 / 捏合放大，左右滑动翻页）→ 底部点你认为正确的分档（AI 那一档标着模型分数），点了档位会在按钮上方弹出气泡，可以在里面挑该档的具体分（可以不挑，再点一下已选的那个数就取消）→ 「确认并下一张」提交并自动翻下一张。档位没动、也没挑具体分就是认同 AI 的分；动了档位或挑了具体分，算「分数不准确」并一起提交。同一张可以重复提交，覆盖上一次。

全屏左上角的位置标签按「这个账号打到第几张」算：`第 N / 共 M 张`（N = 已评张数 + 列表里的序号 + 1，M = 该批次已评完的图库总数），下面再跟一行 `已评 K 张`。已评张数就是服务端的审判条数，提交一张本地立刻 +1，所以打完一张数字就往前走一格，不会停在「第 1 张」；下次进来待审判列表还是从没打过的那张开始，接着上次的位置继续。

**生图评价**：入口已关闭（内置生图执行已移除）。历史条目仍保留在库里，「上传出图」接口已删除（404）。

每页左上角都有「返回」回到首页。

## 数据

SQLite `data/app.db`：

| 表 | 用途 |
|---|---|
| `users` / `sessions` | 账号与登录态。`is_admin` 由 `ADMIN_USERNAMES` 同步，`disabled` 由后台控制；`sessions.scope` 区分前台和后台会话 |
| `score_items` | 评分库条目 + AI 分数、评语、完整评分卡 |
| `score_reviews` | 人工审判，每人每图一条，可覆盖 |
| `items` | 生图库条目，`batch_date` 记入库日 |
| `evaluations` | 生图评价，每人每图一条 |
| `jobs` | 前台单张上传出图的任务态 |

图片：评分库 `data/scores/{日期}/`，生图原图 `data/originals/{画种}/{题材}/`，生成图 `data/generated/{作画|改画}/{画种}/{题材}/`。

## 开发

目录结构、文件规模、lint 与测试约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。
评分排障 CLI 是 `python -m app.scoring`（`--preflight` 探所选端点就绪 /
`--image` 发一张本地图），旧入口 `python -m app.local_scoring` 仍转发兼容，
两者都只走 HTTP 不在本机加载模型。离线单元测试：

```bash
python tests/run.py           # 在一次性源码副本里跑，绝不碰真实库
```
