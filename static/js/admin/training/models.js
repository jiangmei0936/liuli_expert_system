/* 模型档案视图：登记模型的身份、状态与保护标记。
   展开由显式按钮控制，详情内部点击（含生命周期动作）不再误收起。 */
(function (TT) {
  let detailSeq = 0;
  let requestToken = 0; // 单调序号：晚到的旧列表响应不得覆盖最新
  const expandedIds = new Set(); // 当前展开的模型 ID：刷新后保持展开
  const STATE_LABELS = {
    registered: "已登记", evaluated: "已评估", retired: "已退役", deleted: "已删除",
  };
  const STATE_BADGE = { registered: "info", evaluated: "ok", retired: "mut", deleted: "mut" };

  function flagsEl(model) {
    const span = TT.el("span");
    span.appendChild(TT.el("span", "badge " + (STATE_BADGE[model.state] || "mut"),
      STATE_LABELS[model.state] || model.state || "—"));
    const parts = [model.family || "—"];
    if (model.protected) parts.push("受保护");
    if (model.deleted_at) parts.push("权重已删除");
    span.appendChild(document.createTextNode(" · " + parts.join(" · ")));
    return span;
  }

  function metadataBlock(metadata) {
    const wrap = TT.el("details");
    wrap.appendChild(TT.el("summary", null, "完整元数据"));
    const pre = TT.el("pre", "json-block");
    pre.style.whiteSpace = "pre-wrap";
    pre.style.wordBreak = "break-all";
    pre.textContent = JSON.stringify(metadata || {}, null, 2);
    wrap.appendChild(pre);
    return wrap;
  }

  function toggle(button, item, model) {
    if (item.dataset.open === "1") {
      item.dataset.open = "";
      expandedIds.delete(model.id);
      button.setAttribute("aria-expanded", "false");
      button.textContent = "详情";
      const detail = document.getElementById(button.getAttribute("aria-controls"));
      if (detail) detail.remove();
      return;
    }
    item.dataset.open = "1";
    expandedIds.add(model.id);
    button.setAttribute("aria-expanded", "true");
    button.textContent = "收起";
    const detailId = "model-detail-" + (++detailSeq);
    button.setAttribute("aria-controls", detailId);
    const detail = TT.el("div", "detail");
    detail.id = detailId;
    detail.style.width = "100%";
    const id = TT.el("div", "status-line");
    id.textContent = "模型 ID：" + model.id + " · checkpoint " +
      TT.fmtSha(model.checkpoint_sha256);
    id.title = "checkpoint sha256：" + (model.checkpoint_sha256 || "—");
    detail.appendChild(id);
    detail.appendChild(metadataBlock(model.metadata));
    if (TT.modelLifecycleActions) {
      detail.appendChild(TT.modelLifecycleActions(model, TT.loadModels));
    }
    item.appendChild(detail);
  }

  TT.loadModels = async function () {
    const token = ++requestToken;
    const list = document.getElementById("models-list");
    list.textContent = "加载中…";
    try {
      const data = await TT.api("/api/admin/training/models");
      if (token !== requestToken) return; // 晚到的旧响应不得覆盖最新列表
      list.textContent = "";
      const present = new Set();
      const restore = [];
      (data.items || []).forEach(function (model) {
        present.add(model.id);
        const item = TT.el("div", "item");
        const head = TT.el("div", "item-head");
        head.appendChild(TT.el("b", null, model.name || model.id));
        const expandBtn = TT.el("button", "ghost", "详情");
        expandBtn.type = "button";
        expandBtn.setAttribute("aria-expanded", "false");
        expandBtn.addEventListener("click", function (event) {
          event.stopPropagation();
          toggle(expandBtn, item, model);
        });
        head.appendChild(expandBtn);
        item.appendChild(head);
        item.appendChild(flagsEl(model));
        item.appendChild(TT.el("span", null,
          "checkpoint " + TT.fmtSha(model.checkpoint_sha256) + " · " + TT.fmtTime(model.created_at)));
        list.appendChild(item);
        // 记录刷新前已展开的模型：渲染完成后按新响应重新展开
        if (expandedIds.has(model.id)) restore.push([expandBtn, item, model]);
      });
      Array.from(expandedIds).forEach(function (id) {
        if (!present.has(id)) expandedIds.delete(id);
      });
      restore.forEach(function (args) { toggle(args[0], args[1], args[2]); });
      if (!list.children.length) {
        list.appendChild(TT.el("div", "status-line", "基线尚未导入，暂无模型档案。"));
      }
    } catch (error) {
      if (token !== requestToken) return;
      list.textContent = "";
      TT.retryLine(list, "模型档案加载失败：" + error.message, function () {
        TT.loadModels().catch(function () {});
      });
    }
  };

  /* 离开视图：迟到的列表响应全部作废 */
  TT.leaveModels = function () {
    requestToken++;
  };
})(window.TT);
