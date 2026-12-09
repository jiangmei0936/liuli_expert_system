/* 模型库生命周期：候选准备/就绪同步/管理员试评/确认发布/历史回滚/停止与删除。
   全部确认走统一 dialog（typed ID + 自动 CAS）；迟到的响应不会覆盖之后选中的模型。 */
(function (TT) {
  let loadToken = 0;   // 渲染竞态：只有最新一次 render 的响应写 DOM
  let viewToken = 0;   // 视图纪元：离开视图使在途试评/动作失效（重绘不杀在途请求）
  let pendingTrial = null;
  let capability = null; // 仅成功概览写入：失败/未知不得冒充可达
  const trialResults = {}; // candidateId → {file, model, band, point, error}：重绘后仍展示
  const busyActions = {};  // 实体 ID → 进行中的动作名：重绘后本行仍显示"处理中…"

  const CANDIDATE_STATES = {
    starting: "启动中", preparing: "准备中", ready: "就绪", stopping: "停止中",
    stopped: "已停止", failed: "失败", published: "已发布（当前线上）",
  };
  const DEPLOYMENT_STATES = { active: "当前线上", retired: "已退役", deleted: "已删除" };
  const CAND_BADGE = {
    starting: "info", preparing: "info", ready: "ok", stopping: "info",
    failed: "off", stopped: "mut", published: "ok",
  };
  const DEP_BADGE = { active: "ok", retired: "mut", deleted: "mut" };

  function badgeEl(text, kind) {
    return TT.el("span", "badge " + (kind || "mut"), text);
  }

  /* 概览能力：模型卡片按钮在 render 前就要读 controller 可达性/合成候选开关。
     失败不再吞错返回旧缓存：capability=null，部署候选按"状态未知"禁用。 */
  TT.lifecycleOverview = function () {
    return TT.api("/api/admin/training/lifecycle").then(function (data) {
      capability = data.controller || null;
      return data;
    }).catch(function (error) {
      capability = null;
      throw error;
    });
  };

  /* 同实体的 mutation/试评共享实体锁：一行同时只有一个动作在进行；
     busyActions 记录动作名供重绘恢复按钮文案。 */
  function rowLock(id, action) {
    const key = "act:" + id;
    if (!TT.busy.acquire(key)) return false;
    busyActions[id] = action;
    return true;
  }
  function rowUnlock(id) {
    TT.busy.release("act:" + id);
    delete busyActions[id];
  }
  /* 不递增 loadToken、不发 GET：仅把 DOM 里本行按钮立即置忙（在途试评不被取消）。 */
  function setRowBusyDom(id, action) {
    document.querySelectorAll("#lifecycle-root [data-id]").forEach(function (btn) {
      if (btn.dataset.id !== id) return;
      btn.disabled = true;
      if (btn.dataset.action === action) btn.textContent = "处理中…";
    });
  }

  TT.leaveLifecycle = function () {
    // 不清 TT.busy：在途请求仍可完成，防止离开后重复触发
    viewToken += 1;
    loadToken += 1;
    pendingTrial = null;
    capability = null;   // 重进视图重新取，不拿旧状态冒充可达
  };

  function trialFileInput() {
    let input = document.getElementById("lifecycle-trial-file");
    if (!input) {
      input = document.createElement("input");
      input.dataset.owner = "lifecycle";
      input.type = "file";
      input.id = "lifecycle-trial-file";
      input.accept = "image/*";
      input.className = "hidden";
      document.body.appendChild(input);
      /* 不监听 cancel：再次点击"上传图片试评"打开新文件框时，浏览器会先对
         上一个文件框派发 cancel，误清新的 pendingTrial。pendingTrial 残留
         无害——每次点击都会覆盖它，只有真的选到文件才会消费它。 */
      input.addEventListener("change", async function () {
        const file = input.files && input.files[0];
        const candidateId = pendingTrial;
        pendingTrial = null;
        input.value = "";
        if (!file || !candidateId) return; // 用户取消选图：静默清状态
        const v = viewToken;
        if (!rowLock(candidateId, "trial")) return;
        setRowBusyDom(candidateId, "trial"); // 上传期间本行动作全部置忙
        try {
          const form = new FormData();
          form.append("file", file, file.name || "trial");
          const response = await fetch(
            "/api/admin/training/candidates/" + candidateId + "/trial",
            { method: "POST", credentials: "include", body: form });
          const data = await response.json().catch(function () { return {}; });
          if (v !== viewToken) return;      // 离开视图后的迟到回执不渲染
          if (!response.ok) throw new Error((data && data.detail) || ("HTTP " + response.status));
          const result = data.trial.result || {};
          const model = result.model || {};
          const tdata = result.data || {};
          trialResults[candidateId] = {
            file: file.name,
            model: (model.id || "—") + "@" + (model.version || "—"),
            band: (tdata.total_score || {}).label || "—",
            // point 为 null 时保持 null：UI 不虚构点分
            point: tdata.score ? tdata.score.total : null,
            error: null,
          };
        } catch (error) {
          if (v === viewToken) {
            trialResults[candidateId] = { file: file.name, error: error.message };
          }
        } finally {
          rowUnlock(candidateId);
        }
        if (v === viewToken) render();
      });
    }
    return input;
  }

  function reasonLine(reasons) {
    const text = (reasons || []).filter(Boolean).join("；");
    if (!text) return null;
    return TT.el("div", "status-line reason", "不可用原因：" + text);
  }

  function trialCard(record) {
    const t = trialResults[record.id];
    if (!t) return null;
    const card = TT.el("div", "trial-card");
    if (t.error) {
      card.appendChild(TT.el("div", "inline-msg error", "试评失败：" + t.error));
      return card;
    }
    card.appendChild(TT.el("div", "status-line",
      "试评 " + (t.file || "") + " · 模型 " + t.model +
      " · 分档 " + (t.band || "—") +
      (t.point == null ? "（无点分数据）" : " · 点分 " + t.point)));
    return card;
  }

  function deploymentRow(dep, currentId) {
    const row = TT.el("div", "item");
    row.appendChild(TT.el("b", null, (dep.model_id || "—") + "@" + (dep.model_version || "—")));
    const meta = TT.el("span");
    meta.appendChild(badgeEl(DEPLOYMENT_STATES[dep.state] || dep.state,
      DEP_BADGE[dep.state]));
    const flags = [dep.service_url, TT.fmtTime(dep.activated_at)];
    if (dep.id === currentId) flags.push("当前线上");
    meta.appendChild(document.createTextNode(" · " + flags.join(" · ")));
    row.appendChild(meta);
    row.appendChild(TT.el("span", "status-line", "部署 " + dep.id));
    if (dep.state === "retired") {
      const actions = TT.el("div", "btn-row");
      const locked = TT.busy.has("act:" + dep.id);
      const btn = TT.el("button", "ghost",
        locked ? "处理中…" : "回滚到此版本");
      btn.type = "button";
      btn.disabled = locked;
      btn.dataset.action = "rollback";
      btn.dataset.id = dep.id;
      btn.dataset.model = dep.model_id || "";
      actions.appendChild(btn);
      row.appendChild(actions);
    }
    return row;
  }

  function candidateRow(record, currentUrl) {
    const row = TT.el("div", "item");
    row.appendChild(TT.el("b", null, record.id + " · " + record.model_key));
    const meta = TT.el("span");
    meta.appendChild(badgeEl(CANDIDATE_STATES[record.state] || record.state,
      CAND_BADGE[record.state]));
    const parts = ["试评 " + (record.trial_count || 0) + " 次"];
    if (record.service_url) parts.push(record.service_url);
    if (record.service_url && record.service_url === currentUrl) parts.push("线上服务");
    meta.appendChild(document.createTextNode(" · " + parts.join(" · ")));
    row.appendChild(meta);
    if (record.error) row.appendChild(TT.el("span", "warn", record.error));
    const reasons = [];
    const actions = TT.el("div", "btn-row");
    // 实体锁：本候选有任何动作在途时整行按钮禁用，进行中的那个显示"处理中…"
    const rowBusy = TT.busy.has("act:" + record.id);
    const add = function (label, action, disabled, reason) {
      const btn = TT.el("button", "ghost", label);
      btn.type = "button";
      btn.dataset.action = action;
      btn.dataset.id = record.id;
      btn.dataset.model = record.model_key || "";
      if (disabled || rowBusy) {
        btn.disabled = true;
        if (rowBusy && busyActions[record.id] === action) btn.textContent = "处理中…";
        else if (!rowBusy && reason) reasons.push(label + "：" + reason);
      }
      actions.appendChild(btn);
    };
    if (["starting", "preparing"].includes(record.state)) {
      add("同步状态", "sync", false, null);
      add("停止候选", "stop", false, null);
    }
    if (record.state === "ready") {
      add("上传图片试评", "trial", false, null);
      const canPublish = record.can_publish === true;
      add("发布上线", "publish", !canPublish,
        (record.publish_blockers || []).join("；") || "服务端条件不满足");
      add("停止候选", "stop", record.can_stop === false,
        (record.stop_blockers || []).join("；") || "当前状态不允许停止");
    }
    if (record.state === "stopping") {
      add("重试停止", "stop", record.can_stop === false,
        (record.stop_blockers || []).join("；") || "停止仍在进行中");
    }
    if (record.state === "published") {
      const btn = TT.el("button", "ghost", "线上候选（发布即保留）");
      btn.type = "button";
      btn.disabled = true;
      reasons.push("已发布候选即当前线上服务");
      actions.appendChild(btn);
    }
    if (["failed", "stopped"].includes(record.state)) {
      const btn = TT.el("button", "ghost", record.state === "failed" ? "已失败" : "已停止");
      btn.type = "button";
      btn.disabled = true;
      actions.appendChild(btn);
      if (record.state === "failed" || record.container_id) {
        add("重试停止", "stop", record.can_stop === false,
          (record.stop_blockers || []).join("；") || "清理残留资源");
      }
    }
    row.appendChild(actions);
    const why = reasonLine(reasons);
    if (why) row.appendChild(why);
    const trial = trialCard(record);
    if (trial) row.appendChild(trial);
    return row;
  }

  async function render() {
    const root = document.getElementById("lifecycle-root");
    if (!root) return;
    const token = ++loadToken;
    try {
      const data = await TT.lifecycleOverview();
      if (token !== loadToken || !document.getElementById("lifecycle-root")) return;
      root.textContent = "";
      const panel = TT.el("div", "panel");
      panel.appendChild(TT.el("h2", null, "评分服务生命周期"));
      const ctl = data.controller || {};
      const status = TT.el("div", "status-line");
      status.textContent = ctl.reachable
        ? "controller 可达 · 配置一致性：" + (ctl.backend_consistent ? "一致" : "不一致（发布/停止/删除被禁用）" +
          (ctl.active_backend_error ? " · " + ctl.active_backend_error : ""))
        : "controller 不可达" + (ctl.error ? " · " + ctl.error : "") +
          "（可浏览档案，候选操作暂不可用）";
      panel.appendChild(status);

      panel.appendChild(TT.el("h3", null, "当前线上"));
      const current = data.current;
      const curWrap = TT.el("div", "mini-list");
      if (current) {
        const item = TT.el("div", "item");
        item.appendChild(TT.el("b", null,
          current.model_id + "@" + current.model_version));
        item.appendChild(TT.el("span", null, current.service_url +
          (current.model_key ? "" : "（未托管外部服务）")));
        item.appendChild(TT.el("span", "status-line", "部署 " + current.id));
        curWrap.appendChild(item);
      } else {
        curWrap.appendChild(TT.el("div", "status-line", "尚未登记（请先完成现有服务登记）"));
      }
      panel.appendChild(curWrap);

      panel.appendChild(TT.el("h3", null, "候选服务"));
      const candWrap = TT.el("div", "mini-list");
      (data.candidates || []).forEach(function (record) {
        candWrap.appendChild(candidateRow(record, current && current.service_url));
      });
      if (!candWrap.children.length) {
        candWrap.appendChild(TT.el("div", "status-line", "暂无候选"));
      }
      panel.appendChild(candWrap);

      panel.appendChild(TT.el("h3", null, "部署历史"));
      const historyWrap = TT.el("div", "mini-list");
      (data.history || []).forEach(function (dep) {
        historyWrap.appendChild(deploymentRow(dep, current && current.id));
      });
      if (!historyWrap.children.length) {
        historyWrap.appendChild(TT.el("div", "status-line", "暂无历史部署"));
      }
      panel.appendChild(historyWrap);
      root.appendChild(panel);
    } catch (error) {
      if (token !== loadToken) return;
      root.textContent = "";
      TT.retryLine(root, "生命周期加载失败：" + error.message, function () {
        render().catch(function () {});
      });
    }
  }

  async function act(action, id, model, btn) {
    if (action === "trial") {
      /* 文件框必须直接在用户手势里打开：先 await 会被浏览器当非手势拦截。
         input.click() 可能进入嵌套消息循环直到选图/取消才返回，绝不能持
         实体锁跨过去（取消时 finally 永不执行、行永久置忙）。上传在途的
         实体锁由 change 回调的 rowLock 获取。 */
      if (TT.busy.has("act:" + id)) return; // 本候选上传在途
      pendingTrial = id;
      try { trialFileInput().click(); }
      catch (error) { pendingTrial = null; }
      return;
    }
    // 同候选的 mutation 共享实体锁：一行同时只有一个动作（双击只 1 个请求）
    if (!rowLock(id, action)) return;
    const v = viewToken;
    setRowBusyDom(id, action);   // 本行按钮立即置忙，不再等待重绘
    try {
      // 确认语义必须新鲜概览，禁用陈旧缓存冒充当前部署
      const current = await TT.api("/api/admin/training/lifecycle");
      if (v !== viewToken) return; // 离开期间到达：不再弹确认
      const currentDep = (current && current.current) || {};
      if (action === "sync") {
        await TT.api("/api/admin/training/candidates/" + id);
        TT.toast("已同步候选状态");
      } else if (action === "stop") {
        const done = await TT.confirmAction({
          title: "停止候选",
          message: "将停止独立候选服务 " + id + "（不影响线上评分）。",
          facts: [{ label: "候选", value: id }, { label: "当前线上", value: currentDep.id || "（无登记）" }],
          confirmLabel: "停止候选",
          danger: true,
          onConfirm: function () {
            return TT.api("/api/admin/training/candidates/" + id + "/stop", { method: "POST" });
          },
        });
        if (done) TT.toast("候选已停止");
      } else if (action === "publish" || action === "rollback") {
        const isPublish = action === "publish";
        const label = isPublish ? "发布上线" : "回滚";
        const url = isPublish
          ? "/api/admin/training/candidates/" + id + "/publish"
          : "/api/admin/training/deployments/" + id + "/rollback";
        // 打开确认前冻结当前部署 ID：提交时作 CAS，不再让用户手敲 UUID
        const expectedDep = currentDep.id || null;
        const done = await TT.confirmAction({
          title: label + "：切换线上评分服务",
          message: "将把线上评分切到目标模型，切换前请确认目标身份。",
          facts: [
            { label: "目标模型", value: model || "—" },
            { label: isPublish ? "候选" : "目标部署", value: id },
            { label: "当前线上部署", value: expectedDep || "（无登记）" },
          ],
          warnings: ["切换立即生效，影响线上评分。"],
          typedValue: model,
          typedLabel: "输入目标模型 ID " + model + " 确认",
          confirmLabel: label,
          danger: true,
          onConfirm: function (typed) {
            return TT.api(url, {
              method: "POST",
              body: JSON.stringify({
                confirm_model_id: typed,
                expected_deployment_id: expectedDep,
              }),
            });
          },
        });
        // 409 冲突由 confirmAction 内联展示，不自动换 expected 重试
        if (done) TT.toast(label + "完成");
      }
    } catch (error) {
      if (v === viewToken) TT.toast("操作失败：" + error.message);
    } finally {
      rowUnlock(id);
    }
    // 已提交的请求离开后仅 toast 结果；仅仍在视图内才重绘
    if (v === viewToken) render();
  }

  /* 模型档案详情里的生命周期动作：候选准备 + 权重删除（typed ID + plan CAS）。
     两者共享同一实体锁：prepare/delete 不得并行，跨重绘冲突仍被挡住。 */
  TT.modelLifecycleActions = function (model, refresh) {
    const wrap = TT.el("div");
    const row = TT.el("div", "btn-row");
    const reasons = [];
    const managed = /^model_[0-9a-f]{32}$/.test(model.id || "");
    const synthetic = !!(model.metadata || {}).synthetic_only;
    if (model.deleted_at || model.state === "deleted") {
      return wrap;
    }

    // capability 为 null = 生命周期未加载或加载失败：候选操作一律按"状态未知"禁用
    const entityBusy = TT.busy.has("act:" + model.id);
    const ctl = capability;
    let prepareDisabled = entityBusy || !managed || model.state !== "evaluated";
    let prepareReason = null;
    if (!entityBusy) {
      if (!managed || model.state !== "evaluated") {
        prepareReason = "部署候选：仅已完成固定策略评估的受管模型可候选";
      } else if (!ctl) {
        prepareDisabled = true;
        prepareReason = "部署候选：controller 状态未知（生命周期未加载或加载失败），请刷新后重试";
      } else if (ctl.reachable === false) {
        prepareDisabled = true;
        prepareReason = "部署候选：controller 不可达，候选服务暂不可用";
      } else if (synthetic && !ctl.synthetic_prepare_allowed) {
        prepareDisabled = true;
        prepareReason = "部署候选：合成模型只能在合成验证环境候选";
      } else if (synthetic) {
        prepareReason = "合成模型仅可在本验证环境候选/试评，永远不能发布";
      }
    }
    const prepareBtn = TT.el("button", "ghost",
      entityBusy && busyActions[model.id] === "prepare" ? "处理中…" : "部署候选（不替换线上）");
    prepareBtn.type = "button";
    prepareBtn.disabled = prepareDisabled;
    if (prepareReason) reasons.push(prepareReason);
    prepareBtn.addEventListener("click", async function (event) {
      event.stopPropagation();
      if (!rowLock(model.id, "prepare")) return;
      TT.setBusy(prepareBtn, true, "处理中…");
      const v = viewToken;
      const done = await TT.confirmAction({
        title: "部署候选（不替换线上）",
        message: "仅为该模型启动独立候选服务用于试评与发布，不影响当前线上评分。",
        facts: [{ label: "模型", value: model.id }],
        confirmLabel: "部署候选",
        onConfirm: function () {
          return TT.api("/api/admin/training/models/" + model.id + "/candidates",
            { method: "POST" });
        },
      });
      rowUnlock(model.id);
      TT.setBusy(prepareBtn, false);
      if (done) TT.toast("候选已开始准备"); // 已提交的结果离开后仍提示
      if (v === viewToken) render();
    });
    row.appendChild(prepareBtn);

    const deleteBtn = TT.el("button", "ghost",
      entityBusy && busyActions[model.id] === "delete" ? "处理中…" : "删除权重");
    deleteBtn.type = "button";
    deleteBtn.disabled = entityBusy || !managed || model.protected;
    if (deleteBtn.disabled && !entityBusy) {
      reasons.push("删除权重：受保护/非受管模型不能删除");
    }
    deleteBtn.addEventListener("click", async function (event) {
      event.stopPropagation();
      if (!rowLock(model.id, "delete")) return;
      TT.setBusy(deleteBtn, true, "处理中…");
      const v = viewToken;
      try {
        // 先取新鲜删除计划：阻断与保留警告在确认前可见
        const plan = (await TT.api("/api/admin/training/models/" + model.id + "/delete-plan")).plan;
        // 离开视图后到达：GET 未提交任何修改，不弹删除确认
        if (v !== viewToken || TT.state.view !== "models") return;
        if (plan.eligible === false || (plan.blockers || []).length) {
          TT.showNotice("该模型当前不可删除",
            (plan.blockers || []).length ? plan.blockers : ["删除计划不可用"]);
          return;
        }
        const names = (plan.files || []).map(function (f) { return f.relpath; });
        const done = await TT.confirmAction({
          title: "删除模型权重（不可恢复）",
          message: "仅删除列出的权重文件；模型档案、反馈与评估报告全部保留。",
          facts: [
            { label: "模型", value: model.id },
            { label: "将删除的文件", value: names.join("、") || "（无文件）" },
          ],
          warnings: (plan.warnings || []).concat(
            ["删除不可恢复，但训练数据 / 反馈 / 报告不受影响。"]),
          typedValue: model.id,
          typedLabel: "输入模型 ID " + model.id + " 确认",
          confirmLabel: "永久删除权重",
          danger: true,
          onConfirm: function (typed) {
            return TT.api("/api/admin/training/models/" + model.id + "/delete", {
              method: "POST",
              body: JSON.stringify({
                confirm_model_id: typed,
                plan_sha256: plan.plan_sha256,
              }),
            });
          },
        });
        if (done) {
          TT.toast("权重已删除，档案保留删除标记。");
          if (v === viewToken && typeof refresh === "function") refresh();
        }
      } catch (error) {
        if (v === viewToken) TT.toast("删除流程失败：" + error.message);
      } finally {
        rowUnlock(model.id);
        TT.setBusy(deleteBtn, false);
      }
      if (v === viewToken) render();
    });
    row.appendChild(deleteBtn);
    wrap.appendChild(row);
    const why = reasonLine(reasons);
    if (why) wrap.appendChild(why);
    return wrap;
  };

  document.addEventListener("click", function (event) {
    const btn = event.target.closest("[data-action]");
    if (!btn || btn.disabled || btn.dataset.action === "noop") return;
    if (!btn.closest("#lifecycle-root")) return;
    act(btn.dataset.action, btn.dataset.id, btn.dataset.model, btn);
  });

  TT.loadLifecycle = render;
})(window.TT);
