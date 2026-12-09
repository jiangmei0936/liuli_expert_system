/* 数据版本视图：版本列表 + 详情展开（摘要分布与成员预览，均只读）。
   展开由显式按钮控制（aria-expanded），详情内部点击不再误收起。 */
(function (TT) {
  let detailSeq = 0; // 每条详情自己的序号：重复展开后旧响应不得回填
  let requestToken = 0; // 单调序号：晚到的旧列表响应不得覆盖最新
  const expandedIds = new Set(); // 当前展开的版本 ID：刷新后保持展开

  function summaryLine(summary) {
    if (!summary || !summary.total) return "暂无成员统计";
    return summary.total + " 条 · " + (summary.unique_images || 0) + " 图 · 可训练 " + (summary.eligible || 0);
  }

  function memberTable(members) {
    const wrap = TT.el("div", "table-wrap");
    const table = TT.el("table");
    const head = TT.el("tr");
    ["样本", "划分", "类别", "八档", "标注", ""].forEach(function (name) {
      head.appendChild(TT.el("th", null, name));
    });
    table.appendChild(head);
    (members || []).forEach(function (member) {
      const row = TT.el("tr");
      row.appendChild(TT.el("td", null, member.sample_id));
      row.appendChild(TT.el("td", null, member.split));
      row.appendChild(TT.el("td", null, member.category));
      row.appendChild(TT.el("td", null, member.label));
      row.appendChild(TT.el("td", null, TT.fmtSha(member.annotation_id)));
      const action = TT.el("td");
      const view = TT.el("button", "ghost", "查看样本");
      view.type = "button";
      view.addEventListener("click", function (event) {
        event.stopPropagation();
        TT.openSample(member.sample_id);
      });
      action.appendChild(view);
      row.appendChild(action);
      table.appendChild(row);
    });
    wrap.appendChild(table);
    return wrap;
  }

  const STATE_LABELS = { draft: "草稿", published: "已发布", archived: "已归档" };
  const DS_BADGE = { draft: "mut", published: "ok", archived: "mut" };
  const SPLIT_LABELS = { train: "训练", val: "验证", test: "测试" };

  function stateLabel(value) {
    return STATE_LABELS[value] || value || "—";
  }

  function kvBox(rows) {
    const dl = TT.el("dl", "kv");
    rows.forEach(function (row) {
      dl.appendChild(TT.el("dt", null, row[0]));
      dl.appendChild(TT.el("dd", null, row[1] == null ? "—" : String(row[1])));
    });
    return dl;
  }

  function statCard(title, value) {
    const card = TT.el("div", "stat-card");
    card.appendChild(TT.el("div", "stat-title", title));
    card.appendChild(TT.el("div", "stat-value", value == null ? "—" : String(value)));
    return card;
  }

  function toEntries(dist, names) {
    return Object.keys(dist || {}).map(function (key) {
      return { label: (names && names[key]) || SPLIT_LABELS[key] || key, value: dist[key] };
    });
  }

  /* 服务端摘要原值直接上图：统计卡 + 分布条形图，不在前端派生任何数字。 */
  function summaryPanel(summary) {
    const box = TT.el("div");
    const cards = TT.el("div", "stat-row");
    cards.appendChild(statCard("样本总数", summary.total));
    cards.appendChild(statCard("去重图片", summary.unique_images));
    cards.appendChild(statCard("可训练样本", summary.eligible));
    box.appendChild(cards);
    const sourceNames = (TT.state.meta && TT.state.meta.sources) || {};
    [["类别分布", summary.category, null],
     ["八档分布", summary.label, null],
     ["来源分布", summary.source_group, sourceNames],
     ["划分分布", summary.split, null]]
      .forEach(function (part) {
        if (!part[1] || !Object.keys(part[1]).length) return;
        box.appendChild(TT.el("h3", null, part[0]));
        const bars = TT.el("div", "bars");
        box.appendChild(bars);
        TT.barChart(bars, toEntries(part[1], part[2]));
      });
    return box;
  }

  async function expand(button, item, dataset) {
    if (item.dataset.open === "1") {
      item.dataset.open = "";
      expandedIds.delete(dataset.id);
      button.setAttribute("aria-expanded", "false");
      button.textContent = "详情";
      const detail = document.getElementById(button.getAttribute("aria-controls"));
      if (detail) detail.remove();
      return;
    }
    item.dataset.open = "1";
    expandedIds.add(dataset.id);
    button.setAttribute("aria-expanded", "true");
    button.textContent = "收起";
    const seq = ++detailSeq;
    const detailId = "dataset-detail-" + seq;
    button.setAttribute("aria-controls", detailId);
    const detail = TT.el("div", "detail");
    detail.id = detailId;
    detail.style.width = "100%";
    detail.appendChild(TT.el("div", "status-line", "加载中…"));
    item.appendChild(detail);
    try {
      const data = await TT.api("/api/admin/training/datasets/" + encodeURIComponent(dataset.id));
      if (!item.isConnected || item.dataset.open !== "1") return; // 已收起/重绘：不回填
      detail.textContent = "";
      const info = data.dataset || {};
      detail.appendChild(kvBox([
        ["清单 SHA256", TT.fmtSha(info.manifest_sha256)],
        ["状态", stateLabel(info.state)],
        ["创建时间", TT.fmtTime(info.created_at)],
      ]));
      detail.appendChild(TT.el("h3", null, "摘要（服务端冻结值）"));
      detail.appendChild(summaryPanel(info.summary || {}));
      // 完整摘要与选择规则收进默认折叠的技术详情，不再作为主视图大块 JSON
      const tech = TT.el("details", "tech-details");
      tech.appendChild(TT.el("summary", null, "技术详情（完整摘要与选择规则）"));
      const pre = TT.el("pre", "json-block",
        JSON.stringify({ selection: info.selection || {}, summary: info.summary || {} }, null, 2));
      tech.appendChild(pre);
      detail.appendChild(tech);
      // 成员表默认收起：最多 100 行的表格不撑开整个详情
      const members = TT.el("details", "tech-details");
      members.appendChild(TT.el("summary", null,
        "成员预览（前 100，共 " + (info.members || []).length + " 条已取回）"));
      members.appendChild(memberTable(info.members));
      detail.appendChild(members);
      if (info.state === "published") {
        const row = TT.el("div", "btn-row");
        const goJobs = TT.el("button", "primary", "用此版本去训练");
        goJobs.type = "button";
        goJobs.addEventListener("click", function () {
          if (TT.prefillJobDataset) TT.prefillJobDataset(info.id);
          TT.navigate("jobs").catch(function () {});
        });
        row.appendChild(goJobs);
        detail.appendChild(row);
      }
    } catch (error) {
      if (!item.isConnected || item.dataset.open !== "1") return;
      detail.textContent = "加载失败：" + error.message;
    }
  }

  TT.loadDatasets = async function () {
    const token = ++requestToken;
    const list = document.getElementById("datasets-list");
    list.textContent = "加载中…";
    try {
      const data = await TT.api("/api/admin/training/datasets");
      if (token !== requestToken) return; // 晚到的旧响应不得覆盖最新列表
      list.textContent = "";
      const present = new Set();
      const restore = [];
      (data.items || []).forEach(function (dataset) {
        present.add(dataset.id);
        const item = TT.el("div", "item");
        const head = TT.el("div", "item-head");
        head.appendChild(TT.el("b", null, dataset.name || dataset.id));
        const expandBtn = TT.el("button", "ghost", "详情");
        expandBtn.type = "button";
        expandBtn.setAttribute("aria-expanded", "false");
        expandBtn.addEventListener("click", function (event) {
          event.stopPropagation();
          expand(expandBtn, item, dataset);
        });
        head.appendChild(expandBtn);
        item.appendChild(head);
        const meta = TT.el("span");
        meta.appendChild(TT.el("span", "badge " + (DS_BADGE[dataset.state] || "mut"),
          stateLabel(dataset.state)));
        meta.appendChild(document.createTextNode(" · " + TT.fmtTime(dataset.created_at)));
        item.appendChild(meta);
        item.appendChild(TT.el("span", null, summaryLine(dataset.summary)));
        list.appendChild(item);
        // 记录刷新前已展开的版本：渲染完成后按新响应重新展开
        if (expandedIds.has(dataset.id)) restore.push([expandBtn, item, dataset]);
      });
      // 服务端已不存在的版本不再试图恢复展开
      Array.from(expandedIds).forEach(function (id) {
        if (!present.has(id)) expandedIds.delete(id);
      });
      restore.forEach(function (args) { expand(args[0], args[1], args[2]); });
      if (!list.children.length) {
        list.appendChild(TT.el("div", "status-line", "基线尚未导入，暂无数据版本。"));
      }
      const hint = TT.el("div", "status-line",
        "在样本库勾选样本可冻结发布新版本；发布只冻结标注，不启动训练。");
      hint.id = "datasets-hint";
      const row = TT.el("div", "btn-row");
      const goSamples = TT.el("button", "ghost", "去样本库选样创建版本");
      goSamples.type = "button";
      goSamples.addEventListener("click", function () {
        TT.navigate("samples").catch(function () {});
      });
      row.appendChild(goSamples);
      hint.appendChild(row);
      list.appendChild(hint);
    } catch (error) {
      if (token !== requestToken) return;
      list.textContent = "";
      TT.retryLine(list, "数据版本加载失败：" + error.message, function () {
        TT.loadDatasets().catch(function () {});
      });
    }
  };

  /* 离开视图：迟到的列表响应全部作废 */
  TT.leaveDatasets = function () {
    requestToken++;
  };
})(window.TT);
