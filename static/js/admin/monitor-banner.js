/* 后台页轻量提醒：每 60 秒轮询训练监控快照，达到不认同阈值时显示横幅。
   普通角色、未部署版本（401/403/404）或接口不可用时保持静默。 */
(function () {
  let timer = null;

  function banner() {
    return document.getElementById("training-monitor-alert");
  }

  function hide() {
    const el = banner();
    if (el) el.classList.add("hidden");
  }

  async function poll() {
    try {
      const response = await fetch("/api/admin/training/monitor", { credentials: "include" });
      if (response.status === 401 || response.status === 403 || response.status === 404) {
        hide();
        return;
      }
      if (!response.ok) return; // 其他错误静默保留现状
      const data = await response.json();
      const el = banner();
      if (!el) return;
      const stats = data.statistics || {};
      if (stats.status !== "alert") {
        hide();
        return;
      }
      const rate = stats.rate == null ? "—" : (stats.rate * 100).toFixed(1) + "%";
      const text = el.querySelector('[data-role="text"]');
      if (text) {
        text.textContent = "教师不认同提醒：" + (stats.disagree_count || 0) + "/" +
          (stats.review_count || 0) + " 条审判不认同（" + rate + "，涉及 " +
          (stats.image_count || 0) + " 张不同图片），达到监控阈值，请前往核实。";
      }
      el.classList.remove("hidden");
    } catch (error) {
      /* 网络失败等一律静默，不打扰后台日常操作 */
    }
  }

  window.TrainingMonitorBanner = {
    start: function () {
      if (timer) return;
      poll();
      timer = window.setInterval(poll, 60000);
    },
  };
})();
