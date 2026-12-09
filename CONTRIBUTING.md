# 代码组织与贡献约定

改动保持聚焦、可评审：一个提交/补丁只做一件事。仓库纳入 Git 管理时遵循
原子提交约定；无需为此自动初始化版本库。

## 目录结构

```
app/                  # 平台服务（不含评分模型实现）
  scoring/            # 评分功能：HTTP 客户端 + 队列 + 解析
    __init__.py       #   只做包声明，无 import 副作用
    models.py         #   ArtEvalError / ScoreResult
    results.py        #   评分结果结构化（build_result）
    legacy.py         #   历史数据兼容解析（REC_MARKER / 档位兜底）
    settings.py       #   端点/令牌/选择文件配置
    endpoints.py      #   活动端点选择文件读写与候选探测切换
    service.py        #   scorer HTTP 客户端（score_image / health）
    routes.py         #   管理端切换 API（require_admin）
    categories.py     #   画种校验 + 管理端指派 API（本地模型不识别画种）
    runtime.py        #   兼容包装：run_local_evaluation 走 HTTP
    preflight.py      #   兼容包装：run_preflight 探所选端点 /v1/ready
    __main__.py       #   CLI 入口与 JSON 信封协议
    queue.py          #   后台评分队列 worker
  common/
    redact.py         # 通用诊断脱敏（与具体功能无关的工具放这里）
  art_eval_client.py  # 兼容门面（<=25 行，只 re-export，勿加实现）
  local_scoring.py    # 兼容门面（CLI 转发到 app.scoring，勿加实现）
  redact.py           # 兼容门面（re-export scrub）
  …其余为早期遗留模块（main.py / db.py 等）
contracts/
  scoring.py          # 平台↔scorer 的 v1 Pydantic 协议（不依赖任何一侧）
services/
  scorer/             # 独立评分服务（常驻本地 .pt 模型，单 uvicorn worker）
    settings.py       #   服务自有配置（不读 app.config / 平台 .env）
    engine.py         #   后端单例 + 并发闸门 + 在途计数
    api.py            #   FastAPI app 工厂 / 生命周期 / /v1/* 路由
    backends/
      network.py        # 模型网络定义：必须与 checkpoint 结构/coarse5 顺序一致，改动需明确确认
      bands.py          # 训练档位表：边界即训练约定，改动需数值对齐确认
      torch_model.py    # 原生 .pt 推理后端：算术改动必须经推理 parity 复验
requirements/         # 开发依赖分组；默认平台依赖仍在根 requirements.txt
tests/
  unit/
    support.py        # 共享夹具（READY_RESULT 合成评分卡）
    test_config.py    # 环境优先级（隔离解释器夹具）
    scoring/          # 平台侧按 app/scoring 的职责一一对应
    scorer/           # 独立服务侧（api / backend / engine）
    common/           # 通用工具测试
static/  data/  …
```

注：顶层 `runtime/`（旧内置评画 runtime）与 `scripts/`（历史维护/测试脚本）
已从代码树移除；`tests/run.py` 是唯一的隔离测试入口。

## 规则

- **改动放进对应功能目录**，不要再往 `app/` 根平铺新模块。
- **文件规模**：新/改造的生产模块目标 ≤250 行、测试模块 ≤300 行，
  一个文件一个职责；不要为凑行数压缩语句或删断言。遗留大文件
  （`main.py`、`db.py`、`static/admin.html` 等）在本次评分重构中豁免，
  只做必要的最小修改；将来要拆分它们应作为独立的、行为保持的改动，
  配测试单独评审，不在功能改动里顺手做。
- **import 无副作用**：模块被 import 时不得联网、起线程、读写 DB
  或加载外部 runtime；`services/scorer/backends/torch_model.py`
  对 `torch`/`transformers` 的惰性 import 是刻意的（web 与测试环境
  可以无这些重依赖 import 服务模块），是「import 放文件顶部」规则
  的唯一豁免。
- **兼容门面**（`art_eval_client.py` / `local_scoring.py` / `redact.py`）
  只为旧脚本与旧进程保留，只做显式 re-export，禁止复制实现或加
  `__getattr__` / `sys.modules` 别名技巧。
- **测试必须隔离**：不读真实 `.env`，不碰真实
  DB / OSS / 模型服务 / 共享任务库；用临时目录、桩模块与隔离解释器。
- **不把秘密与生成数据提交**：不写密钥到代码/测试/日志；
  `data/`、runtime env/数据/模型产物不进仓库与镜像（见 .gitignore /
  .dockerignore）。

## 常用命令

```bash
# 开发测试依赖
pip install -r requirements/development.txt

# 全部离线单元测试（一次性源码副本内运行，拒绝真实检出/私密配置）
python tests/run.py
# 只跑指定模块也可以：
python tests/run.py tests.unit.scorer.test_backend -v

# 编译检查（缓存写到 /tmp，不污染源码目录）
PYTHONPYCACHEPREFIX=/tmp/liuli-pycache python -m py_compile \
    app/scoring/*.py app/common/*.py services/scorer/*.py contracts/*.py

# lint（只覆盖新目录与门面，遗留文件不在范围内）
ruff check app/scoring app/common services/scorer contracts \
    app/art_eval_client.py app/local_scoring.py app/redact.py tests/unit

# 本地评分 CLI
python -m app.scoring --preflight --output /tmp/preflight.json
python -m app.scoring --image /abs/path.png --user-id audit-example --output /tmp/out.json
```
