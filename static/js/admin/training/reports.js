/* 已保存训练报告的只读渲染：不重新计算任何指标。 */
(function (TT) {
  const SOURCE_LABELS = {
    yuanlun: "远伦教育", expert: "专家来源", dir_other: "其他目录分档", mixed: "全部",
  };
  const POLICY_SOURCE_LABELS = {
    validation_selected: "候选固定推理策略（验证集选出）",
    administrator_fixed: "候选固定推理策略（管理员固定）",
  };

  function rate(value) {
    return value == null ? "—" : (value * 100).toFixed(1) + "%";
  }

  function cohortBlock(name, cohort) {
    const block = TT.el("div", "cohort-block");
    const total = cohort.total || {};
    block.appendChild(TT.el("h3", null,
      (SOURCE_LABELS[name] || name) +
      ` · n=${total.n} · 命中 ${total.correct}（${rate(total.accuracy)}） · ±1 ${total.pm1_correct}（${rate(total.accuracy_pm1)}）`));
    const wrap = TT.el("div", "table-wrap");
    const table = TT.el("table", "table");
    const head = TT.el("tr");
    ["真值档", "n", "命中 n", "命中率", "±1 n", "±1 率"].forEach(function (text) {
      head.appendChild(TT.el("th", null, text));
    });
    table.appendChild(head);
    const bands = cohort.by_band || {};
    /* 渲染全部档位（含 n=0）：缺档本身就是信息，不允许隐藏 */
    Object.keys(bands).forEach(function (band) {
      const m = bands[band] || {};
      const row = TT.el("tr");
      [band, m.n || 0, m.correct || 0, m.n ? rate(m.accuracy) : "—",
       m.pm1_correct || 0, m.n ? rate(m.accuracy_pm1) : "—"]
        .forEach(function (value) { row.appendChild(TT.el("td", null, value)); });
      table.appendChild(row);
    });
    wrap.appendChild(table);
    block.appendChild(wrap);
    return block;
  }

  function reportTabs(container, evaluation) {
    const wrap = TT.el("div");
    const bar = TT.el("div", "tab-bar");
    const body = TT.el("div");
    const tabs = [
      ["full_eight_band", "全八档"],
      ["strict_five_point", "严格五分档子集（历史口径）"],
    ];
    tabs.forEach(function (entry, index) {
      const key = entry[0], label = entry[1];
      const button = TT.el("button", "btn ghost" + (index === 0 ? " active" : ""), label);
      button.addEventListener("click", function () {
        bar.querySelectorAll("button").forEach(function (b) { b.classList.remove("active"); });
        button.classList.add("active");
        body.textContent = "";
        const cohorts = (evaluation || {})[key] || {};
        Object.keys(SOURCE_LABELS).forEach(function (source) {
          if (cohorts[source]) body.appendChild(cohortBlock(source, cohorts[source]));
        });
      });
      bar.appendChild(button);
    });
    wrap.appendChild(bar);
    wrap.appendChild(body);
    bar.querySelector("button").click();
    container.appendChild(wrap);
  }

  function curvesBlock(curves) {
    const block = TT.el("div", "cohort-block");
    block.appendChild(TT.el("h3", null, "验证曲线（保存的事件，非实时计算）"));
    if (!curves || !curves.length) {
      block.appendChild(TT.el("p", "status-line", "无记录"));
      return block;
    }
    const wrap = TT.el("div", "table-wrap");
    const table = TT.el("table", "table");
    const head = TT.el("tr");
    ["轮次", "训练损失", "验证命中", "±1", "n", "策略", "最佳", "耗时(s)"].forEach(function (t) {
      head.appendChild(TT.el("th", null, t));
    });
    table.appendChild(head);
    curves.forEach(function (point) {
      const row = TT.el("tr");
      [point.epoch, point.train_loss != null ? Number(point.train_loss).toFixed(4) : "—",
       point.validation_correct, point.validation_pm1_correct, point.validation_n,
       point.policy || "—", point.is_best ? "★" : "",
       point.elapsed_seconds != null ? Math.round(point.elapsed_seconds) : "—"]
        .forEach(function (v) { row.appendChild(TT.el("td", null, v)); });
      table.appendChild(row);
    });
    wrap.appendChild(table);
    block.appendChild(wrap);
    return block;
  }

  TT.renderReport = function (container, report) {
    container.textContent = "";
    if (report.synthetic_only) {
      container.appendChild(TT.el("div", "warn",
        "合成/玩具产物：以下数字仅用于流程验证，不代表任何真实模型效果。"));
    }
    const selection = report.selection || {};
    const policyLabel = POLICY_SOURCE_LABELS[selection.policy_source] ||
      "候选固定推理策略";
    container.appendChild(TT.el("p", "status-line",
      policyLabel + "：" + (selection.policy || "—") +
      " · 标准 " + (selection.criterion || "—") +
      " · 最佳轮次 " + (report.best_epoch ?? "—") +
      " · 测试同型 SHA " + TT.fmtSha(report.test_cohort_sha256 || "")));
    container.appendChild(curvesBlock(report.curves));
    const val = TT.el("div", "cohort-block");
    val.appendChild(TT.el("h3", null, "验证集评估（固定策略）"));
    reportTabs(val, report.validation);
    container.appendChild(val);
    const test = TT.el("div", "cohort-block");
    test.appendChild(TT.el("h3", null, "测试集评估（固定策略，冻结后才查看）"));
    reportTabs(test, report.test);
    container.appendChild(test);
    const diag = TT.el("div", "cohort-block diagnostic");
    diag.appendChild(TT.el("h3", null, "研究诊断：按真实来源路由（不冒充线上成绩）"));
    diag.appendChild(TT.el("p", "status-line", report.diagnostic_note || ""));
    reportTabs(diag, report.diagnostic_source_routed_test);
    container.appendChild(diag);
    if (report.test_truth_types) {
      const pre = TT.el("pre", "json-block");
      pre.textContent = "弱标注构成: " + JSON.stringify(report.test_truth_types);
      container.appendChild(pre);
    }
  };
})(window.TT);
