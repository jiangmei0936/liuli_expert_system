/* 概览视图：总量卡片 + 类别/八档/来源分布条形图 + 类别×八档矩阵 + 版本/模型摘要。 */
(function (TT) {
  function statCard(label, value) {
    const card = TT.el("div", "stat-card");
    card.appendChild(TT.el("b", null, String(value)));
    card.appendChild(TT.el("span", null, label));
    return card;
  }

  function toEntries(counter) {
    return Object.keys(counter || {}).map(function (key) {
      return { label: key, value: counter[key] };
    }).sort(function (a, b) { return b.value - a.value; });
  }

  /* 八档按登记的降序档序展示（含零样本档），不按数量重排。 */
  function bandEntries(summary, meta) {
    const counts = summary.label || {};
    return ((meta && meta.bands) || Object.keys(counts)).map(function (band) {
      return { label: band, value: counts[band] || 0 };
    });
  }

  function sourceEntries(summary, meta) {
    const names = (meta && meta.sources) || {};
    return Object.keys(summary.source_group || {}).map(function (key) {
      return { label: names[key] || key, value: summary.source_group[key] };
    });
  }

  function qualityEntries(summary) {
    return Object.keys(summary.quality_status || {}).map(function (key) {
      return { label: TT.QUALITY_LABELS[key] || key, value: summary.quality_status[key] };
    });
  }

  function renderMatrix(container, matrix) {
    container.textContent = "";
    const categories = Object.keys(matrix || {});
    if (!categories.length) {
      container.appendChild(TT.el("div", "status-line", "暂无数据"));
      return;
    }
    const bands = (TT.state.meta && TT.state.meta.bands) || [];
    const table = TT.el("table");
    const head = TT.el("tr");
    head.appendChild(TT.el("th", null, "类别"));
    bands.forEach(function (band) { head.appendChild(TT.el("th", "num", band)); });
    head.appendChild(TT.el("th", "num", "合计"));
    table.appendChild(head);
    categories.forEach(function (category) {
      const row = TT.el("tr");
      row.appendChild(TT.el("td", null, category));
      let total = 0;
      bands.forEach(function (band) {
        const count = (matrix[category] || {})[band] || 0;
        total += count;
        row.appendChild(TT.el("td", "num", count ? String(count) : "—"));
      });
      row.appendChild(TT.el("td", "num", String(total)));
      table.appendChild(row);
    });
    container.appendChild(table);
  }

  function renderLists(container, models, datasets) {
    container.textContent = "";
    (datasets || []).slice(0, 5).forEach(function (dataset) {
      const item = TT.el("div", "item");
      item.appendChild(TT.el("b", null, dataset.name || dataset.id));
      item.appendChild(TT.el("span", null, "数据版本 · " + (dataset.state || "—") + " · " + TT.fmtTime(dataset.created_at)));
      container.appendChild(item);
    });
    (models || []).slice(0, 5).forEach(function (model) {
      const item = TT.el("div", "item");
      item.appendChild(TT.el("b", null, model.name || model.id));
      const flags = [model.state || "—", model.family || "—"];
      if (model.protected) flags.push("受保护");
      if (model.deleted_at) flags.push("权重已删除");
      item.appendChild(TT.el("span", null, "模型 · " + flags.join(" · ") + " · " + TT.fmtSha(model.checkpoint_sha256)));
      container.appendChild(item);
    });
    if (!container.children.length) {
      container.appendChild(TT.el("div", "status-line", "暂无数据版本或模型档案"));
    }
  }

  TT.loadOverview = async function () {
    const data = await TT.api("/api/admin/training/overview");
    TT.state.meta = data.metadata || TT.state.meta;
    const summary = data.summary || {};
    const empty = document.getElementById("overview-empty");
    empty.classList.toggle("hidden", (summary.total || 0) > 0);

    const cards = document.getElementById("stat-cards");
    cards.textContent = "";
    cards.appendChild(statCard("样本总数", summary.total || 0));
    cards.appendChild(statCard("去重图片", summary.unique_images || 0));
    cards.appendChild(statCard("可训练样本", summary.eligible || 0));

    TT.barChart(document.getElementById("chart-category"), toEntries(summary.category));
    TT.barChart(document.getElementById("chart-category-raw"), toEntries(summary.category_raw));
    TT.barChart(document.getElementById("chart-label"), bandEntries(summary, TT.state.meta));
    TT.barChart(
      document.getElementById("chart-meta"),
      sourceEntries(summary, TT.state.meta)
        .concat(toEntries(summary.split).map(function (e) { return { label: "划分·" + e.label, value: e.value }; }))
        .concat(qualityEntries(summary).map(function (e) { return { label: "质量·" + e.label, value: e.value }; })),
    );
    renderMatrix(document.getElementById("matrix-wrap"), summary.category_bands);
    renderLists(document.getElementById("overview-lists"), data.models, data.datasets);
    renderNextSteps();
  };

  /* 概览下一步：按「数据准备 → 训练发布」顺序给出清晰入口，不新增统计口径 */
  function renderNextSteps() {
    const host = document.getElementById("overview-next");
    if (!host) return;
    host.textContent = "";
    [
      ["反馈核实", "feedback", "核实教师审判，积累可训练标注"],
      ["样本库", "samples", "浏览并勾选样本，冻结数据版本"],
      ["数据版本", "datasets", "查看不可变版本与成员样本"],
      ["训练任务", "jobs", "用已发布版本手动提交训练/评估"],
      ["模型档案", "models", "候选试评、发布、回滚与删除"],
    ].forEach(function (step, i) {
      const btn = TT.el("button", "ghost next-step");
      btn.type = "button";
      btn.appendChild(TT.el("span", "step-num", String(i + 1)));
      const body = TT.el("span", "step-body");
      body.appendChild(TT.el("b", null, step[0]));
      body.appendChild(TT.el("span", null, step[2]));
      btn.appendChild(body);
      btn.appendChild(TT.el("span", "step-arrow", "→"));
      btn.addEventListener("click", function () {
        TT.navigate(step[1]).catch(function () {});
      });
      host.appendChild(btn);
    });
  }
})(window.TT);
