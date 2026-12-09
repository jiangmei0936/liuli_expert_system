/* 训练任务视图：手动提交、轮询进度、取消、只读报告；永不自动触发训练。
 * 所有异步加载用单调令牌防竞态：晚到的响应不得覆盖当前视图。 */
(function (TT) {
  const MODEL_FAMILY = "siglip2_ordinal8_multisource";
  const BASELINE_MODEL = "baseline-siglip2";
  const ACTIVE = ["submitting", "queued", "running", "submission_unknown", "cancelling"];
  const STATE_LABELS = {
    submitting: "提交中", queued: "排队中", running: "执行中",
    submission_unknown: "提交结果未知", cancelling: "取消中",
    submission_failed: "提交被拒绝", succeeded: "已完成",
    failed: "失败", cancelled: "已取消", interrupted: "已中断",
  };
  const RECIPE_LABELS = {
    epochs: "训练轮数", batch_size: "训练批量", eval_batch_size: "评估批量",
    accumulation_steps: "梯度累积步数", learning_rate: "学习率",
    weight_decay: "权重衰减", warmup_ratio: "预热比例", patience: "早停耐心轮数",
    max_grad_norm: "梯度裁剪上限",
    trainable_layers: "可训练层数（0=仅融合层+评分头，-1=全放开）",
    head_dropout: "头部 dropout", device: "设备", precision: "训练精度",
    augmentation: "增广", head_policy: "头部策略", seed: "随机种子",
    num_workers: "数据加载进程数", cpu_threads: "CPU 线程数",
    grid: "切块网格", overlap: "切块重叠", global_patches: "整图 patch 数",
    tile_patches: "切块 patch 数",
  };
  // 仅评估模式不生效的字段：评估严格沿用父模型预处理与训练超参
  const TRAIN_ONLY = new Set([
    "epochs", "batch_size", "accumulation_steps", "learning_rate",
    "weight_decay", "warmup_ratio", "patience", "max_grad_norm",
    "trainable_layers", "head_dropout", "augmentation",
    "grid", "overlap", "global_patches", "tile_patches",
  ]);
  let recipeSchema = null;
  let recipeReady = null;    // 配方 schema 加载 Promise：提交/预填前必须就绪
  let optionsToken = 0;      // 数据集/模型下拉加载单调令牌
  let listToken = 0;         // 列表/worker 状态单调令牌：迟到响应不覆盖新视图
  let detailToken = 0;       // 详情/日志/报告/轮询单调令牌
  let pollTimer = null;
  const cancelBusy = new Set();  // 取消请求进行中（按任务 id）：跨 render/离开保持禁用态
  let submitting = false;
  let trainerReachable = null;   // null=状态未知（未确认前禁止提交），true/false=已知
  let optionsReady = false;      // 下拉选项是否就绪（未就绪/为空/失败时禁止提交）
  let optionsError = "";         // 选项加载失败的具体原因（可见 + 重试）
  let publishedCount = 0;
  let modelCount = 0;

  function stopPoll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  }

  TT.leaveJobs = function () {
    detailToken++;   // 使任何在途的详情/日志/报告回调全部失效，离开视图不重开旧任务
    optionsToken++;  // 在途下拉刷新结果全部作废
    listToken++;     // 在途列表/worker 响应全部作废
    stopPoll();
    // cancelBusy 保留：在途取消 POST 仍要跑完，回视图时按钮保持锁定
  };

  function inJobs(token) {
    return token === listToken && TT.state.view === "jobs";
  }

  function stateBadge(state) {
    const cls = ACTIVE.includes(state) ? "badge warn" :
      (state === "succeeded" ? "badge ok" : "badge off");
    return `<span class="${cls}">${TT.escape(STATE_LABELS[state] || state || "—")}</span>`;
  }

  async function fillCreateOptions() {
    /* 每次进入/刷新都重建下拉：新版本与候选模型必须立刻可见；
       选择在响应落地时（而非发起时）才读取并保留；晚到响应作废。
       原选择已失效时补只读占位项明示，不自动替用户改选。 */
    const token = ++optionsToken;
    const msgBox = document.getElementById("job-options-msg");
    optionsReady = false;
    optionsError = "";
    if (msgBox) { msgBox.className = "form-msg"; msgBox.textContent = ""; }
    try {
      const [datasets, models] = await Promise.all([
        TT.api("/api/admin/training/datasets"),
        TT.api("/api/admin/training/models"),
      ]);
      if (token !== optionsToken || TT.state.view !== "jobs") return;
      const dsSel = document.getElementById("job-dataset");
      const mdSel = document.getElementById("job-model");
      const dsValue = dsSel.value, mdValue = mdSel.value;
      dsSel.innerHTML = '<option value="">选择已发布数据版本</option>';
      publishedCount = 0;
      (datasets.items || []).forEach(function (ds) {
        if (ds.state === "published") publishedCount += 1;
        if (ds.state !== "published") return;
        const opt = document.createElement("option");
        opt.value = ds.id;
        opt.textContent = ds.name + "（" + ds.id.slice(0, 14) + "…）";
        dsSel.appendChild(opt);
      });
      if (dsValue && !dsSel.querySelector(`option[value="${dsValue}"]`)) {
        const opt = document.createElement("option");
        opt.value = dsValue;
        opt.textContent = dsValue + "（原选择已失效，按保留值显示）";
        dsSel.appendChild(opt);
      }
      dsSel.value = dsValue;
      mdSel.innerHTML = '<option value="">选择初始模型</option>';
      modelCount = 0;
      (models.items || []).forEach(function (m) {
        if (m.deleted_at || m.state === "deleting" || m.state === "deleted") return;
        if (m.id !== BASELINE_MODEL && m.family !== MODEL_FAMILY) return;
        modelCount += 1;
        const opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = m.name + "（" + m.id + "）";
        mdSel.appendChild(opt);
      });
      if (mdValue && !mdSel.querySelector(`option[value="${mdValue}"]`)) {
        const opt = document.createElement("option");
        opt.value = mdValue;
        opt.textContent = mdValue + "（原选择已失效，按保留值显示）";
        mdSel.appendChild(opt);
      }
      mdSel.value = mdValue;
      /* 无已发布版本时给明确去向，而不是让用户面对空下拉 */
      const hint = document.getElementById("job-dataset-hint");
      hint.textContent = "";
      if (!publishedCount) {
        hint.appendChild(TT.el("span", null,
          "尚无已发布数据版本：先到「样本库」选样并发布版本，再回到这里。"));
        const go = TT.el("button", "ghost", "去样本库选样");
        go.type = "button";
        go.addEventListener("click", function () {
          TT.navigate("samples").catch(function () {});
        });
        hint.appendChild(go);
      }
      optionsReady = true;
      syncSubmitState();
    } catch (error) {
      if (token !== optionsToken || TT.state.view !== "jobs") return;
      optionsError = error.message;
      optionsReady = false;
      if (msgBox) {
        msgBox.className = "form-msg error";
        msgBox.textContent = "";
        msgBox.appendChild(document.createTextNode(
          "版本/模型选项加载失败：" + error.message + " "));
        const retry = TT.el("button", "ghost", "重试");
        retry.type = "button";
        retry.addEventListener("click", function () {
          fillCreateOptions().catch(function () {});
        });
        msgBox.appendChild(retry);
      }
      syncSubmitState();
    }
  }

  function submitBlockReason() {
    if (submitting) return "提交中…";
    if (trainerReachable === null) return "正在确认训练 worker 状态…";
    if (!trainerReachable) return "训练服务离线：可查看历史与预填，恢复后手动提交";
    if (optionsError) return "版本/模型选项加载失败，请重试";
    if (!optionsReady) return "正在加载数据版本/模型选项…";
    if (!publishedCount) return "没有已发布数据版本，先到样本库发布一个";
    if (!modelCount) return "没有可用初始模型";
    return "";
  }

  function syncSubmitState() {
    const submit = document.getElementById("job-submit");
    const why = document.getElementById("job-submit-why");
    const reason = submitBlockReason();
    submit.disabled = !!reason;
    why.textContent = reason;
  }

  TT.prefillJobDataset = function (datasetId) {
    // 数据版本「去训练」入口：预选已发布版本并展开表单
    const sel = document.getElementById("job-dataset");
    const apply = function () {
      if (datasetId && !sel.querySelector('option[value="' + datasetId + '"]')) {
        const opt = document.createElement("option");
        opt.value = datasetId;
        opt.textContent = datasetId + "（已发布）";
        sel.appendChild(opt);
      }
      sel.value = datasetId;
      document.getElementById("jobs-create").open = true;
    };
    apply();
  };

  function currentMode() {
    return document.getElementById("job-mode").value;
  }

  function applyModeAndDevice() {
    /* CPU 必须配 float32（契约硬约束）；仅评估固定 float32 且禁用——
       评估推理统一 FP32，精度选项只作用于训练，不暗示 BF16 影响评估；
       仅评估同时禁用训练专属字段。 */
    const mode = currentMode();
    const evalOnly = mode === "evaluate";
    document.querySelectorAll("#job-recipe-fields [data-recipe]").forEach(function (field) {
      const name = field.dataset.recipe;
      if (name === "precision") return; // 精度跟随下方统一逻辑
      field.disabled = evalOnly && TRAIN_ONLY.has(name);
    });
    const device = document.querySelector('#job-recipe-fields [data-recipe="device"]');
    const precision = document.querySelector('#job-recipe-fields [data-recipe="precision"]');
    const cpu = !!device && device.value === "cpu";
    if (precision) {
      Array.prototype.forEach.call(precision.options, function (opt) {
        if (opt.value === "bfloat16") opt.disabled = cpu || evalOnly;
      });
      if (cpu || evalOnly) precision.value = "float32";
      precision.disabled = cpu || evalOnly;
    }
    const hint = document.getElementById("job-eval-hint");
    if (hint) {
      hint.textContent = evalOnly
        ? "仅评估：严格沿用父模型的预处理与推理路径（固定 FP32），训练相关字段不生效。"
        : "训练 + 评估：先在验证集选出固定策略，再在测试集出报告。CPU 训练仅支持 float32。";
    }
  }

  function recipeFields() {
    /* 幂等：返回同一个加载 Promise，提交/预填都先等它就绪，
       避免慢 schema 把已填字段覆盖回默认。 */
    if (!recipeReady) {
      recipeReady = TT.api("/api/admin/training/recipes").then(function (schema) {
        recipeSchema = schema;
        renderRecipeFields();
      }).catch(function (error) {
        recipeReady = null;
        throw error;
      });
    }
    return recipeReady;
  }

  const BASIC_RECIPE = new Set([
    "epochs", "batch_size", "eval_batch_size", "learning_rate", "device",
  ]);

  function renderRecipeFields() {
    const box = document.getElementById("job-recipe-fields");
    box.textContent = "";
    // 基础 5 项常显，其余按 schema 顺序收进默认折叠的「高级参数」
    const basicGrid = TT.el("div", "recipe-grid");
    const advanced = TT.el("details", "advanced-fields");
    advanced.appendChild(TT.el("summary", null, "高级参数（保持默认值可直接提交）"));
    const advancedGrid = TT.el("div", "recipe-grid");
    advanced.appendChild(advancedGrid);
    box.appendChild(basicGrid);
    box.appendChild(advanced);
    const props = (recipeSchema.schema || {}).properties || {};
    const defaults = recipeSchema.defaults || {};
    Object.keys(props).forEach(function (name) {
      if (name === "version") return; // 版本固定由契约决定
      const prop = props[name];
      if (prop.const !== undefined) return;
      const label = TT.el("label");
      label.appendChild(TT.el("span", null, RECIPE_LABELS[name] || name));
      const value = defaults[name];
      if (prop.enum) {
        const sel = document.createElement("select");
        sel.dataset.recipe = name;
        prop.enum.forEach(function (option) {
          const node = document.createElement("option");
          node.value = String(option);
          node.textContent = String(option);
          if (option === value) node.selected = true;
          sel.appendChild(node);
        });
        label.appendChild(sel);
        if (name === "device") {
          sel.addEventListener("change", applyModeAndDevice);
        }
      } else {
        const input = document.createElement("input");
        input.dataset.recipe = name;
        input.type = "number";
        if (prop.minimum !== undefined) input.min = prop.minimum;
        if (prop.maximum !== undefined) input.max = prop.maximum;
        if (prop.exclusiveMinimum !== undefined) input.min = prop.exclusiveMinimum;
        if (prop.exclusiveMaximum !== undefined) input.max = prop.exclusiveMaximum;
        input.step = prop.type === "integer" ? "1" : "any";
        input.value = value;
        label.appendChild(input);
      }
      (BASIC_RECIPE.has(name) ? basicGrid : advancedGrid).appendChild(label);
    });
    applyModeAndDevice();
  }

  function collectRecipe() {
    const recipe = {};
    document.querySelectorAll("#job-recipe-fields [data-recipe]").forEach(function (field) {
      const name = field.dataset.recipe;
      const raw = field.value;
      if (field.tagName === "SELECT") {
        recipe[name] = isNaN(Number(raw)) || raw === "" ? raw : Number(raw);
      } else {
        recipe[name] = raw === "" ? undefined : Number(raw);
      }
      if (recipe[name] === undefined) delete recipe[name];
    });
    return recipe;
  }

  function progressLine(job) {
    const progress = job.progress || {};
    if (progress.stage === "epoch") {
      return `第 ${progress.epoch} 轮 · 损失 ${Number(progress.train_loss).toFixed(4)}` +
        ` · 验证 ${progress.validation_correct}/${progress.validation_n}` +
        ` · ±1 ${progress.validation_pm1_correct}`;
    }
    if (progress.stage === "complete") return "已完成";
    if (job.state === "cancelling") return "正在取消…";
    if (job.state === "submitting") return "正在提交到 worker…";
    if (job.state === "submission_unknown") return "提交结果未知，正在按原 ID 确认（不会重复创建）";
    return job.state === "running" ? "执行中…" : "";
  }

  let openJobId = null;
  let openJobState = null;   // 最近渲染的详情状态：重进视图时只为活动任务恢复轮询

  function renderList(items) {
    const list = document.getElementById("jobs-list");
    list.textContent = "";
    if (!items.length) {
      list.appendChild(TT.el("p", "status-line", "尚无训练任务；提交是手动行为，系统不会自动发起。"));
      return;
    }
    items.forEach(function (job) {
      const item = TT.el("div", "item clickable");
      item.dataset.jobId = job.id;
      if (job.id === openJobId) item.classList.add("active");
      item.appendChild(TT.el("b", null,
        "#" + job.id.slice(6, 18) + " · " + (job.mode === "train" ? "训练" : "评估")));
      const line = TT.el("span");
      line.innerHTML = stateBadge(job.state) + " " + TT.escape(job.dataset_id) +
        " ← " + TT.escape(job.initial_model_id);
      item.appendChild(line);
      item.appendChild(TT.el("span", null,
        (job.cancel_requested ? "已请求取消 · " : "") +
        (job.error ? "⚠ " + TT.escape(String(job.error).slice(0, 60)) + " · " : "") +
        TT.fmtTime(job.created_at)));
      item.addEventListener("click", function () { TT.openJob(job.id); });
      list.appendChild(item);
    });
  }

  function renderDetail(job, token) {
    const panel = document.getElementById("job-detail");
    if (!panel) return;
    openJobState = job.state;
    panel.classList.remove("hidden");
    panel.textContent = "";
    const head = TT.el("div", "item-head");
    const title = TT.el("h2", null, "任务 " + job.id);
    const back = TT.el("button", "ghost", "返回列表");
    back.type = "button";
    back.addEventListener("click", function () {
      detailToken++;
      stopPoll();
      openJobId = null;
      openJobState = null;
      panel.classList.add("hidden");
      document.querySelectorAll("#jobs-list .item.active").forEach(function (n) {
        n.classList.remove("active");
      });
    });
    head.appendChild(back);
    panel.appendChild(head);
    title.style.wordBreak = "break-all";
    panel.appendChild(title);
    const kv = TT.el("dl", "kv");
    [
      ["状态", ""],
      ["类型", job.mode === "train" ? "训练" : "评估"],
      ["数据集", job.dataset_id],
      ["初始模型", job.initial_model_id],
      ["登记模型", job.model_id || "—"],
      ["创建", TT.fmtTime(job.created_at) + " · 更新 " + TT.fmtTime(job.updated_at)],
      ["输出目录", "training/runs/" + job.id],
      ["取消意图", job.cancel_requested ? "已记录（远端出现后立刻取消）" : "—"],
      ["错误", job.error || "—"],
    ].forEach(function (pair) {
      kv.appendChild(TT.el("dt", null, pair[0]));
      const dd = TT.el("dd");
      if (pair[0] === "状态") dd.innerHTML = stateBadge(job.state);
      else dd.textContent = pair[1];
      kv.appendChild(dd);
    });
    panel.appendChild(kv);
    panel.appendChild(TT.el("p", "status-line", progressLine(job)));

    const actions = TT.el("div", "btn-row");
    if (ACTIVE.includes(job.state)) {
      const busy = cancelBusy.has(job.id);
      const cancel = TT.el("button", "btn warn",
        busy ? "取消中…" : (job.cancel_requested ? "已请求取消" : "取消任务"));
      cancel.disabled = busy || !!job.cancel_requested;
      cancel.addEventListener("click", async function () {
        cancelBusy.add(job.id);
        cancel.disabled = true;
        cancel.textContent = "取消中…";
        try {
          await TT.api("/api/admin/training/jobs/" + job.id + "/cancel", { method: "POST" });
          TT.toast("取消意图已记录");
        } catch (error) {
          TT.toast("取消失败：" + error.message);
        } finally {
          cancelBusy.delete(job.id);  // 只清自己的忙态，不动其他任务的
          if (token === detailToken) TT.openJob(job.id);
        }
      });
      actions.appendChild(cancel);
    }
    if (["failed", "cancelled", "interrupted", "submission_failed"].includes(job.state)) {
      const retry = TT.el("button", "btn ghost", "以相同配置新建任务（新 ID）");
      retry.addEventListener("click", function () { prefillRetry(job); });
      actions.appendChild(retry);
    }
    if (job.state === "succeeded") {
      const reportBtn = TT.el("button", "btn ghost", "查看评估报告");
      reportBtn.addEventListener("click", function () { loadReport(job.id, token); });
      actions.appendChild(reportBtn);
    }
    const logBtn = TT.el("button", "btn ghost", "刷新日志");
    logBtn.addEventListener("click", function () { loadLog(job.id, token); });
    actions.appendChild(logBtn);
    panel.appendChild(actions);

    const spec = TT.el("details");
    spec.appendChild(TT.el("summary", null, "冻结任务规格（recipe 与输入哈希）"));
    const pre = TT.el("pre", "json-block");
    pre.textContent = JSON.stringify(job.spec, null, 2);
    spec.appendChild(pre);
    panel.appendChild(spec);

    panel.appendChild(TT.el("h3", null, "运行日志（截取上限 64KB，脱敏）"));
    const logPre = TT.el("pre", "job-log");
    logPre.id = "job-log";
    logPre.textContent = "加载中…";
    panel.appendChild(logPre);
    const reportBox = TT.el("div");
    reportBox.id = "job-report";
    panel.appendChild(reportBox);
  }

  async function loadLog(jobId, token) {
    const box = document.getElementById("job-log");
    if (!box) return;
    try {
      const data = await TT.api("/api/admin/training/jobs/" + jobId + "/log");
      if (token !== detailToken) return;
      const text = (data.chunks || []).map(function (chunk) {
        return (chunk.truncated ? "…（截取末尾 " + Math.round(data.cap_bytes / 1024) + "KB）…\n" : "") +
          "—— " + chunk.source + " ——\n" + chunk.text;
      }).join("\n");
      box.textContent = text || "暂无输出";
    } catch (error) {
      if (token === detailToken) box.textContent = "日志不可用：" + error.message;
    }
  }

  async function loadReport(jobId, token) {
    const box = document.getElementById("job-report");
    if (!box) return;
    try {
      const data = await TT.api("/api/admin/training/jobs/" + jobId + "/report");
      if (token !== detailToken) return;
      TT.renderReport(box, data.report);
    } catch (error) {
      if (token !== detailToken) return;
      box.textContent = "";
      box.appendChild(TT.el("p", "warn", "报告不可用：" + error.message));
    }
  }

  function schedulePoll(jobId, token) {
    stopPoll();
    /* 顺序 setTimeout：上一次轮询完成才排下一次，绝不重叠。 */
    pollTimer = setTimeout(async function () {
      if (token !== detailToken) return;
      try {
        const fresh = await TT.api("/api/admin/training/jobs/" + jobId);
        if (token !== detailToken) return;
        renderDetail(fresh.job, token);
        loadLog(jobId, token);
        if (ACTIVE.includes(fresh.job.state)) {
          schedulePoll(jobId, token);
        } else {
          /* 到达终态：刷新列表与候选下拉（新登记的模型要立即可见），
             但不动当前详情/报告视图。 */
          refreshLists().catch(function () {});
        }
      } catch (error) {
        /* 轮询失败保持现状稍后再试，不自动重建任务 */
        if (token === detailToken) schedulePoll(jobId, token);
      }
    }, 5000);
  }

  async function refreshLists() {
    /* 轻量刷新：只重建任务列表与下拉，不隐藏详情、不动 detailToken。
       列表失败抛给调用方决定如何提示（提交后场景要区分"已创建但刷新失败"）。 */
    const data = await TT.api("/api/admin/training/jobs");
    renderList(data.items || []);
    fillCreateOptions().catch(function () {});
  }

  async function prefillRetry(job) {
    /* 先等配方与下拉就绪再按冻结 spec 精确回填——
       慢 schema/选项加载不得覆盖成默认值。 */
    try {
      await recipeFields();
      await fillCreateOptions();
    } catch (error) {
      TT.toast("表单尚未就绪：" + error.message);
      return;
    }
    const spec = job.spec || {};
    setSelectExact(document.getElementById("job-dataset"),
      spec.dataset ? spec.dataset.id : "");
    setSelectExact(document.getElementById("job-model"),
      spec.initial_model ? spec.initial_model.id : "");
    document.getElementById("job-mode").value = spec.mode || "train";
    const recipe = spec.recipe || {};
    document.querySelectorAll("#job-recipe-fields [data-recipe]").forEach(function (field) {
      const value = recipe[field.dataset.recipe];
      if (value !== undefined) field.value = value;
    });
    applyModeAndDevice();
    TT.toast("已填入上次配置；提交将创建全新任务，不复用旧现场");
    document.getElementById("jobs-create").scrollIntoView({ behavior: "smooth" });
    document.getElementById("jobs-create").open = true;
  }

  function setSelectExact(sel, value) {
    /* 精确还原冻结值：选项已消失时补一个只读占位项，保持与 frozen spec 一致。 */
    if (value && !sel.querySelector('option[value="' + value + '"]')) {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = value + "（已不可用，按冻结配置保留）";
      sel.appendChild(opt);
    }
    sel.value = value;
  }

  TT.openJob = async function (jobId) {
    const token = ++detailToken;
    openJobId = jobId;
    document.querySelectorAll("#jobs-list .item").forEach(function (n) {
      n.classList.toggle("active", n.dataset.jobId === jobId);
    });
    try {
      const data = await TT.api("/api/admin/training/jobs/" + jobId);
      if (token !== detailToken) return;
      renderDetail(data.job, token);
      loadLog(jobId, token);
      if (ACTIVE.includes(data.job.state)) {
        schedulePoll(jobId, token);
      } else {
        stopPoll();
      }
    } catch (error) {
      if (token === detailToken) TT.toast("任务加载失败：" + error.message);
    }
  };

  TT.loadJobs = async function () {
    /* 刷新/重进：只刷新 worker 状态、任务列表与下拉选项；
       已打开的任务详情/日志/报告保持原样（详情由自己的 detailToken 守卫）。
       每个 await 前后都核对 listToken+view：离开再进入时旧链不得写回新 DOM。 */
    const token = ++listToken;
    const statusBox = document.getElementById("trainer-status");
    const list = document.getElementById("jobs-list");
    try {
      const status = await TT.api("/api/admin/training/trainer");
      if (!inJobs(token)) return;
      trainerReachable = !!status.reachable;
      statusBox.className = status.reachable ? "status-line" : "warn";
      statusBox.textContent = status.reachable
        ? "训练 worker 在线（独立服务，仅受管理员手动驱动）"
        : "训练服务离线：" + (status.error || "") + "。可查看历史与预填，恢复后手动提交。";
    } catch (error) {
      if (!inJobs(token)) return;
      trainerReachable = false;
      statusBox.className = "warn";
      statusBox.textContent = "训练 worker 状态查询失败：" + error.message;
    }
    if (!inJobs(token)) return;
    syncSubmitState();
    try {
      const data = await TT.api("/api/admin/training/jobs");
      if (!inJobs(token)) return;
      renderList(data.items || []);
    } catch (error) {
      if (!inJobs(token)) return;
      TT.retryLine(list, "任务列表加载失败：" + error.message, function () {
        TT.loadJobs().catch(function () {});
      });
    }
    fillCreateOptions().catch(function () {});
    recipeFields().catch(function (error) {
      if (!inJobs(token)) return;
      const box = document.getElementById("job-recipe-fields");
      box.textContent = "";
      TT.retryLine(box, "配方加载失败：" + error.message, function () {
        recipeReady = null;
        recipeFields().catch(function () {});
      });
    });
    // 已打开的活动任务详情恢复轮询（DOM/报告保持原样，不重渲染）
    if (openJobId && openJobState && ACTIVE.includes(openJobState)) {
      schedulePoll(openJobId, detailToken);
    }
  };

  TT.initJobs = function () {
    document.getElementById("job-mode").addEventListener("change", applyModeAndDevice);
    document.getElementById("job-submit").addEventListener("click", async function () {
      const button = this;
      if (submitting) return;    // 双击只 1 个 POST
      submitting = true;         // 同步置位：同一 tick 内的第二次 click 直接拒绝
      syncSubmitState();
      const msg = document.getElementById("job-submit-msg");
      msg.className = "form-msg";
      msg.textContent = "";
      /* 提交时刻的详情纪元：离开再回来（detailToken 已推进）后，
         旧 POST 的迟到完成不得重开旧任务详情。 */
      const epoch = detailToken;
      const stillHere = function () {
        return TT.state.view === "jobs" && epoch === detailToken;
      };
      try {
        /* 配方 schema 未就绪时禁止提交：collectRecipe 依赖生成的字段 */
        await recipeFields();
      } catch (error) {
        msg.className = "form-msg error";
        msg.textContent = "配方尚未就绪：" + error.message;
        submitting = false;
        syncSubmitState();
        return;
      }
      const body = {
        dataset_id: document.getElementById("job-dataset").value,
        initial_model_id: document.getElementById("job-model").value,
        mode: document.getElementById("job-mode").value,
        recipe: collectRecipe(),
      };
      if (!body.dataset_id || !body.initial_model_id) {
        msg.className = "form-msg error";
        msg.textContent = "请选择已发布的数据版本与初始模型";
        submitting = false;
        syncSubmitState();
        return;
      }
      TT.setBusy(button, true, "提交中…");
      try {
        const data = await TT.api("/api/admin/training/jobs",
          { method: "POST", body: JSON.stringify(body) });
        /* 已受理结果单独成句：随后的列表刷新失败不得伪装成创建失败 */
        msg.className = "form-msg ok";
        msg.textContent = "任务已创建：" + data.job.id;
        try {
          await refreshLists();
        } catch (e) {
          msg.textContent += "（列表刷新失败，可点上方「刷新」重试）";
        }
        if (stillHere()) {
          TT.openJob(data.job.id);   // 同视图才直接打开新任务详情
        } else {
          TT.toast("任务已创建：" + data.job.id); // 离开期间完成：只提示，不重开
        }
      } catch (error) {
        msg.className = "form-msg error";
        msg.textContent = error.status
          ? "创建失败：" + error.message
          : "请求无响应，任务可能已受理，请先刷新列表确认，不要重复提交：" + error.message;
      } finally {
        /* 只恢复忙态与可用性；msg 持久保留到下次提交，HTTP/网络错误不被 finally 抹掉 */
        submitting = false;
        TT.setBusy(button, false);
        syncSubmitState();
      }
    });
  };
})(window.TT);
