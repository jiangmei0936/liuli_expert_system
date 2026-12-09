# 实施状态（随代码同步更新）

> 本文件记录当前真实进度，防止把规划当成已完成。业务决策见 [决策记录](decisions.md)，目标方案见 [架构方案](architecture.md)，指标口径见 [训练评估报告](evaluation-report.md)。

## 当前状态

- **业务决策**：v0.3 已全部确认（含 D02 本次上线后累计窗口）。允许按文档分阶段实施；不授权自动正式训练/替换/删除。
- **P1 基线与数据中心**：B0 已复制并登记（数据集 `B0`，12,981 样本 / 11,910 可训练；模型 `baseline-siglip2`），资产在 `data/training/`，导入报告 `/tmp/training_implementation/import/baseline_import.json`。后台页面与 API 已隔离验证，并随本次正式 Web 更新启用；正式没有训练任务或候选部署。
- **基线权重 SHA-256**：`20705ee62473ef34fdc9a74040c301b0f1562c8200ceba873018643859e245db`。冻结清单 SHA-256：`309ef0ee1ca6f6b66cc6790ef8777657778f958e6a3d0a1bab8304ec4bf3c0b0`。
- **P2 反馈治理**：代码已在隔离克隆环境完成**分段脚本+补充只读**浏览器验证（非一次全绿跑通）。正式环境已登记现有 Native 部署并保守回填 7,190 条预测快照、3,716 条历史反馈；原始评分与评审保留，缺少部署批次证据的历史反馈不计当前累计提醒。尚无正式训练或模型发布/切换/删除。
  - 隔离验证（合成夹具 `qa_p2_native`，克隆数据 `.p2_qa_only`，容器 `liuli_training_p1_browser` :8781）：100 张合成图 + 100 条教师反馈（40 不认同）触发累计监控 100 图 / 40 不认同 / 40% / alert；`/admin` 提醒横幅与监控页深链、提醒确认留痕、`automatic_training=false` 均已验证。逐条证据映射见 `/tmp/training_implementation/p1_browser/p2_evidence/INDEX.md`。
  - 核实工作流：不认同条目提案 62/60-64（权重 1.0）、认同条目 AGREE_ONLY（权重 0.5、点分 NULL）采纳成功；反馈原图/缩略图接口返回真实图像字节、`private, no-store`/`nosniff`；缩略图 JPEG 派生正常。
  - 教师修订治理：显式 `prediction_id` 绑定旧预测改判成功（未知 token→409）；监控随之回落 39/100 normal；旧反馈行核实→409；新修订可再采纳；样本注解指针 `ann_398056…`→`ann_2d17…`（rev3 pending 过渡态见审计 `annotation.source_revised`），已冻结版本成员/清单哈希不变。
  - 版本发布：「P2 QA snapshot」（parent=B0，train 1/0/0，保护 B0 测试集）冻结 manifest `8165a2eef08982eb…`；发布不触发训练。同图双标注预览返回重复组、发布→400；界面「保留这份标注」取舍后发布成功；失败发布后控件恢复。
  - 竞态防护：详情/参照版本切换单调令牌生效（晚到响应不覆盖当前视图）；不可训练样本勾选禁用、`eligible=false` 时不扩大选择集。
  - 权限：匿名与专家会话对新管理端点（含图片）均 401；B0 仍为 12,981；移动端 390px 无横向溢出。
  - 证据：`/tmp/training_implementation/p1_browser/p2_evidence/`（截图、网络/控制台日志、冻结成员、注解血缘）；窄域测试 `tests.unit.training.test_{feedback_media,feedback_api,score_provenance}` 30/30 通过（`narrow_tests_p2final.log`）。
- **P3 训练任务管线**：普通服务层代码已完成（worker/Web/UI/脚手架），正式 trainer 已接入（systemd 沙箱 `liuli-expert-trainer.service`，仍未跑任务）。普通（非数值）回归测试 `tests/unit/trainer/test_{worker_api,trainer_client}.py` + `tests/unit/training/test_training_jobs.py` 通过（日志 `/tmp/training_implementation/p3_review/`）；数值/golden 测试单独执行（见下条）。源码 diff 与快照在 `/tmp/training_implementation/p3_review/`。
  - **数值侧已验证**：真实 B0 权重对 1 张合成图做 CPU 迁移一致性——预处理（含增广）bitwise 相同、3 头 logit 差 0，冻结证据 `/tmp/training_implementation/p3_b0_parity.{json,log}`；核心首批 9 项数值测试通过（`p3_numerical_tests.log`），扩展 runner 3 项测试已执行（`p3_runner_final_tests.log`）。**以上不代表准确率、未训练真实模型、未做整集评估。**
  - worker：`services/trainer/{settings,worker,api}.py`——仅 env 配置（`TRAINER_DATA_DIR`/`TRAINER_TOKEN_FILE`/`TRAINER_BIND`/`TRAINER_PORT`/`TRAINER_PYTHON`），**全部 `/v1` 端点含 `/v1/ready` 都需 Bearer**（`hmac.compare_digest`、scheme 大小写不敏感），令牌缺失启动即失败；`fcntl` 单实例锁 `training/jobs/worker.lock`（与任务卷同挂载，容器间互斥）；`POST /v1/jobs` 幂等（同 id 同体返回、异体 409）；常驻单消费者一次一个 runner 子进程，经 `services.trainer.process_entry` 父亡即退包装（`--parent-pid/--request/--data-dir` 固定参数，拒任意命令）；重启把 queued/running/cancelling 标 interrupted 绝不自动恢复；取消先写 `training/runs/<id>/cancel.requested` 再宽限→SIGTERM→SIGKILL；受理前取消可带完整 spec 固化取消墓碑（同 id 同 spec 提交幂等回 cancelled、异 spec 409）；日志/events 脱敏后取尾部 64KiB 字节。
  - Web：`app/training/{jobs,job_routes,job_schemas,trainer_client}.py` + `schema_jobs.sql`，全部 `SingleAdmin`；创建只收 published 数据集 + `baseline-siglip2`/`siglip2_ordinal8_multisource` 初始模型（拒 deleting/deleted），catalog 路径/SHA 冻结进 `TrainingJobSpec` 并**先落库（state=submitting）再联网**；确定性 4xx→`submission_failed`，网络/5xx 不确定→`submission_unknown` 原地同 id 轮询不重建；`cancel_requested` 持久化取消意图，远端出现即同 id 取消；同步在 DB 锁外进行、远端 `spec` 必须逐字段等于冻结 spec、终态不可降级；succeeded 短回执（无 result）不落成功、补齐详情后才校验；succeeded 后经 `validate_completed` 一次性 `INSERT OR IGNORE` 登记（`protected=0`,`state='evaluated'`），不激活不删除；报告经 `read_saved_report` 哈希+身份校验，篡改→409；远端 succeeded 但 model 未登记不终态短路，继续同 id 同步补产物。
  - UI：`static/js/admin/training/{jobs,reports}.js` + `training.html`/`main.js`/CSS；配方字段全部来自 `/recipes`（`TrainingRecipe.model_json_schema()`+默认值，无自造阈值）；详情/轮询/取消用单调请求令牌防晚响应覆盖，离开视图停止轮询；评估模式明示沿用父级预处理并禁用无关训练字段；报告渲染已保存 JSON——「候选固定推理策略」（`selection.policy_source`）、「严格五分档子集（历史口径）」、全八档含零行、`synthetic_only` 显式警告、诊断分区标注；重试=新 ID（不宣称续训）。
  - 脚手架：`services/trainer/{Dockerfile,requirements.txt,run_host.sh,process_entry.py,healthcheck.py}` + `docs/training/worker-service.md`；CUDA 镜像独立于 CPU 评分镜像（torch 2.8.0-cu128 + torchvision 0.23.0 + transformers 4.57.6 + pillow-heif，含 `services/art_model` COPY），健康探针内读令牌带 Bearer；Docker GPU 受宿主 NVML 故障阻塞、不修驱动；主机降级用 `.venvs/trainer` 薄环境（`.pth` 只读继承研究栈，已验证 import）。
  - 验证状态：`py_compile`/`node --check` + 51 项普通回归通过（日志 `/tmp/training_implementation/p3_review/ordinary_tests_v4.log`）——worker：鉴权/幂等/同 id 并发恰好一次启动/取消墓碑/进程清理（真实假子进程父亡退出、shutdown-Popen 竞态仅杀自有进程组、阻塞 cancel 不饿死事件循环）/单实例锁/路径囚禁/prctl fail-closed/Unicode 字节上限日志；client：畸形响应/3xx/未知状态/id 不一致/字段类型强校验/重定向关闭；Web：先落库再提交/阻塞提交期间取消不落回/离线取消保持 cancelling 后墓碑收敛/短 succeeded（含提交应答与历史遗留行）补全登记/校验期间本地终态不被晚回执覆盖/锁外联网与哈希校验/终态不降级/报告篡改/真实 ASGI 匿名与专家拒绝；**数值 golden/synthetic/parity 测试已通过**：19 项核心/数值/主机 Tiny CUDA/发布累计窗口 golden 全部通过（证据 `/tmp/training_implementation/p3_core_and_activation_final.log`，含 GPU bf16 训练→FP32 评估→CPU 加载；仍无正式训练）。
- **P4 模型发布**：执行链路已实现并**在隔离同网 Docker QA 环境实测通过合成闭环**；Web 接口与页面已上线，正式 controller 已接入（`liuli_expert_model_control` 容器）。组件：`services/model_control/`（私网 Bearer、固定 Docker SDK、单实例锁 `training/control/controller.lock`、候选容器只读挂载+`--read-only`+CPU2/12G/并发1、无 GPU/宿主端口、≤3 并存自管实例、删除仅 unlink `model_files_plan` 两权重并留持久回执）、`services/scorer` `SCORER_MODEL_KIND=siglip2_ordinal8` 工厂 + `Dockerfile.siglip2`、`app/training/{lifecycle,lifecycle_routes,controller_client}.py` + `schema_lifecycle.sql`、模型库生命周期 UI、`/api/admin/scoring-service` PUT 改 SingleAdmin（受管 `model_` 前缀拒绝直切，有部署登记时经 `publication.activate` 记窗口）。
  - **已实测（合成 QA，`/tmp/training_implementation/p4_e2e/`，12 张合成图 + 随机小模型，仅流程验证不代表准确率）**：UI 提交冻结 recipe 训练→succeeded 并登记 `evaluated` 模型；UI 准备候选→controller 启动真实容器（owner/candidate/model/managed labels、仅模型目录+scorer token 两个 RO bind、`--read-only` 根、CPU 2（NanoCpus 2e9）、12G、tmpfs 缓存、同网 DNS `liuli-cand-*`）→ready；无 Bearer `/v1/ready`→401、带文件 `/v1/score`→401，带令牌返回正确 pinned 身份；UI 试评两张测试集图片各成功（八档、无伪点分、`siglip2_8band_v1` 快照）；UI 发布按钮对合成模型禁用且理由可见、admin POST publish→409 且指针不变；UI 停止→容器消失；UI 删除计划暴露两权重+警告→typed-ID 确认→仅 unlink `best.pt`/`last_state.pt`（report/request/result/bundle/backbone/清单/反馈均保留），同 plan+确认重复 POST 幂等 200、错误 ID/SHA 拒绝、受保护模型 409；64 项 source/band 行与两次 Docker 试评独立核对全绿 `/tmp/training_implementation/p4_e2e/independent_report_check.json`（冻结结果，不重算）。运维接口见 [model-control-service.md](model-control-service.md)。
  - **未实测**：真实（非合成）正向发布/回滚路径只经过隔离 mock/journal 单测，未做过真实模型上线切换；正式 B0 与生产评分服务不受影响。
  - **正式部署要求**：`SCORING_BACKEND_FILE` 指向控制目录内文件（如 `data/training/control/scoring_backend.json`，目录级挂载才能让 `os.replace` 的新 inode 生效；单文件 bind 无效）；切换到该路径前须先把旧选择文件原字节复制到新位置并校验，再确认 Web 与 controller 报告的相对路径一致（controller `/v1/ready` 暴露 `active_backend_relpath`/`active_backend_ok`，不一致时发布/停止/删除被禁用）。发布需 ≥1 次成功管理员试评；合成模型永远不能发布；删除受当前线上/立即回滚目标/未结束任务/活动候选保护。
  - 验证日志：controller 窄域 `controller_v3c_tests.log`（49/49 含 client case）、Web broker `web_broker_lead.log`（38/38）、最终 source-only 全套 `final_regression.log`（381/381）；v1→v3c 增量 diff 在 `/tmp/training_implementation/p4_review/`。
- **线上模型**：仍为现有 CLIP 评分服务（`art-score-clip`），未做任何切换或删除。
- **部署记录 1**：正式 Web 已重建重启（镜像 `liuli-expert-web:training-admin-20261116T124446Z`，SingleAdmin 归一化为唯一 `admin`，原 `qa_admin` 记录保留）。**本次仅 Web 上线**：无模型发布、无训练任务、评分链路不变（部署 smoke：`score_image` 返回 `ready`/`55-59`，模型指纹 `sha256:41c10dbf…` 未变）。
- **部署记录 2（控制面接入）**：正式 Trainer 与 model-control 已接入 Web——trainer 为宿主 `liuli-expert-trainer.service`（systemd 用户 `liuli-trainer` + TemporaryFileSystem/BindPaths 白名单沙箱，仅听 Docker 网桥 `172.22.0.1:8077`，CPU8 核/32G/Nice10，宿主 CUDA 可用、Docker GPU 被 NVML 阻断不修驱动）；controller 为 `liuli_expert_model_control`（`liuli-model-control:production-20261117T020231Z`，cap_drop ALL+仅 `DAC_OVERRIDE`、只读根、无宿主端口、仅挂 control/runs RW 与 models/versions/token RO）。`/api/admin/training/trainer` reachable=true、lifecycle `active_backend_ok=true`；现有 Native 经 bootstrap 登记为 `deployment_2c5dbdf02139495aaa5d89b6b6c49d96`（同 URL/ID/FP 非模型切换，来源证据不足历史不计当前累计）。token 于 `config/*.token`（700/600，`.gitignore`/`.dockerignore` 已排除）。**仍无正式训练/候选/发布/删除**；快照/登记证据 `data/backups/control-plane-*/{control_preservation_before,existing_scorer_registration}.json`。

## 模块职责

- 数据契约、统计和版本：`contracts/training.py`、`contracts/feedback.py`、`app/training/schema.sql`、`storage.py`、`catalog.py`、`baseline/`；对应的目标、反馈和存储测试固定语义边界。
- 管理员接口与界面：`app/training/{access,schemas,media,routes,bootstrap}.py`、`static/admin/training.html`、`static/css/admin-training.css`、`static/js/admin/training/`；仅通过领域接口操作数据。
- P2 领域与接口：`app/training/{adjudication,datasets,migration,predictions,deployments,feedback_events,monitor,feedback_store,feedback_media,feedback_routes,dataset_routes,live_bootstrap}.py`、`static/js/admin/monitor-banner.js`；核实、发布、迁移只走领域核心，界面/路由不做数值推导。

## 环境与资产

- 公共源码基线备份：`/tmp/training_implementation/before`；环境快照：`/tmp/training_implementation/environment.json`。
- GPU 可用性：`nvidia-smi` NVML 版本不匹配（595.99），主机侧未修复；训练 venv 内 `torch.cuda.is_available()=True`，Docker 已注册 `nvidia-container-runtime`。
- 文档中的基线数量（12,981 / 10,385 / 1,298 / 1,298 / 未分类 1,071）为冻结快照，不重新推导。

## 给后续执行者的提醒

- 正式 Web/Trainer/controller 均已上线且接入；仍无正式训练任务、候选部署、发布/回滚/删除记录，真实数据验收未做——不能把服务接入当作训练/发布已发生。
- B0 导入已在受控容器（ro /data/gj_research 挂载）执行完成，源数据未修改；如需重跑须先确认幂等语义。
- 此前隔离实施未重启正式服务；本次经管理员明确授权只重建并重启 Web，评分容器未动。应用代码上线与评分模型发布分别管理；评分模型仅在管理员通过 P4 明确确认后替换。
