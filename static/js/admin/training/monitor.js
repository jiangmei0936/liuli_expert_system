/* 模型监控视图：当前部署激活以来的累计教师不认同统计与提醒记录。 */
(function (TT) {
  let monitorToken = 0; // 单调序号：手动刷新期间晚到的旧响应不得覆盖新快照

  function statCard(title, value, note) {
    const card = TT.el("div", "stat-card");
    card.appendChild(TT.el("div", "stat-title", title));
    card.appendChild(TT.el("div", "stat-value", value == null ? "—" : String(value)));
    if (note) card.appendChild(TT.el("div", "stat-note", note));
    return card;
  }

  function kvBox(rows) {
    const dl = TT.el("dl", "kv");
    rows.forEach(function (row) {
      dl.appendChild(TT.el("dt", null, row[0]));
      dl.appendChild(TT.el("dd", null, row[1] == null || row[1] === "" ? "—" : String(row[1])));
    });
    return dl;
  }

  function statusBadge(status) {
    const text = {
      alert: "达到提醒阈值", normal: "正常", insufficient_samples: "样本不足",
    }[status] || status || "—";
    const kind = status === "alert" ? "warn" : "ok";
    return TT.badge(text, kind);
  }

  function reminderItem(reminder) {
    const item = TT.el("div", "item");
    const snap = reminder.snapshot || {};
    item.appendChild(TT.el("b", null,
      "不认同率 " + (snap.rate == null ? "—" : Math.round(snap.rate * 100) + "%") +
      "（" + (snap.disagree_count || 0) + "/" + (snap.review_count || 0) + "）"));
    item.appendChild(TT.el("span", null,
      "图片 " + (snap.image_count || 0) + " 张 · " + TT.fmtTime(reminder.created_at)));
    const tail = TT.el("span");
    if (reminder.acknowledged_at) {
      tail.textContent = "已确认 " + TT.fmtTime(reminder.acknowledged_at);
    } else {
      const button = TT.el("button", "ghost", "确认提醒");
      button.type = "button";
      button.addEventListener("click", async function () {
        button.disabled = true;
        try {
          await TT.api("/api/admin/training/reminders/" +
            encodeURIComponent(reminder.id) + "/acknowledge", { method: "POST" });
          TT.toast("已确认；提醒记录保留，不会重新触发本周期");
          TT.loadMonitor();
        } catch (error) {
          button.disabled = false;
          TT.toast("确认失败：" + error.message);
        }
      });
      tail.appendChild(button);
    }
    item.appendChild(tail);
    return item;
  }

  function deploymentRow(deployment) {
    const item = TT.el("div", "item");
    const name = (deployment.model_id || "—") + " @ " + TT.fmtSha(deployment.model_version || "");
    item.appendChild(TT.el("b", null, name));
    item.appendChild(TT.el("span", null,
      (deployment.state || "—") + " · 激活 " + TT.fmtTime(deployment.activated_at) +
      " · " + (deployment.service_url || "—")));
    return item;
  }

  TT.loadMonitor = async function () {
    const token = ++monitorToken;
    const root = document.getElementById("monitor-content");
    root.textContent = "";
    try {
      const [monitorData, deploymentData] = await Promise.all([
        TT.api("/api/admin/training/monitor"),
        TT.api("/api/admin/training/deployments"),
      ]);
      if (token !== monitorToken) return;
      const deployment = monitorData.deployment;
      const stats = monitorData.statistics;

      const head = TT.el("div", "panel");
      head.appendChild(TT.el("h2", null, "当前部署"));
      if (!deployment) {
        head.appendChild(TT.el("div", "status-line",
          monitorData.message || "尚未登记线上部署来源"));
        head.appendChild(TT.el("div", "status-line",
          "登记现有服务使用 live_bootstrap CLI；这里不做来源猜测。"));
      } else {
        head.appendChild(kvBox([
          ["模型", deployment.model_id + " @ " + TT.fmtSha(deployment.model_version)],
          ["服务地址", deployment.service_url],
          ["激活时间（UTC）", deployment.activated_at],
          ["状态", deployment.state],
        ]));
      }
      root.appendChild(head);

      const statsPanel = TT.el("div", "panel");
      statsPanel.appendChild(TT.el("h2", null, "累计教师判定（自部署激活，UTC）"));
      if (!stats) {
        statsPanel.appendChild(TT.el("div", "status-line", "暂无统计。"));
      } else {
        const cards = TT.el("div", "stat-row");
        cards.appendChild(statCard("唯一图片", stats.image_count, "阈值 " + stats.minimum_images + " 张"));
        cards.appendChild(statCard("最新教师判定", stats.review_count));
        cards.appendChild(statCard("不认同", stats.disagree_count));
        cards.appendChild(statCard("不认同率",
          stats.rate == null ? "—" : Math.round(stats.rate * 1000) / 10 + "%",
          "提醒线 " + Math.round(stats.threshold * 100) + "%"));
        cards.appendChild(statCard("已核实判定", stats.verified_review_count,
          "其中不认同 " + stats.verified_disagree_count));
        statsPanel.appendChild(cards);
        const line = TT.el("div", "status-line");
        line.innerHTML = statusBadge(stats.status) + " " + TT.escape(monitorData.message || "");
        statsPanel.appendChild(line);
        if (monitorData.unknown_source_reviews) {
          statsPanel.appendChild(TT.el("div", "status-line",
            monitorData.unknown_source_reviews + " 条历史审判来源未知：可见、可人工核实，但不计入当前部署指标。"));
        }
      }
      root.appendChild(statsPanel);

      const remindersPanel = TT.el("div", "panel");
      remindersPanel.appendChild(TT.el("h2", null, "提醒记录"));
      const list = TT.el("div", "mini-list");
      (monitorData.reminders || []).forEach(function (reminder) {
        list.appendChild(reminderItem(reminder));
      });
      if (!list.children.length) list.appendChild(TT.el("div", "status-line", "暂无提醒记录。"));
      remindersPanel.appendChild(list);
      root.appendChild(remindersPanel);

      const historyPanel = TT.el("div", "panel");
      historyPanel.appendChild(TT.el("h2", null, "部署历史"));
      const history = TT.el("div", "mini-list");
      (deploymentData.history || []).forEach(function (row) {
        history.appendChild(deploymentRow(row));
      });
      if (!history.children.length) history.appendChild(TT.el("div", "status-line", "尚未登记任何部署。"));
      historyPanel.appendChild(history);
      root.appendChild(historyPanel);
    } catch (error) {
      if (token !== monitorToken) return;
      root.appendChild(TT.el("div", "panel")).appendChild(
        TT.el("div", "status-line", "加载失败：" + error.message));
    }
  };
})(window.TT);
