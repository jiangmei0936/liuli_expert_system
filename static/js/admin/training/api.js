/* 训练数据中心共用：API 封装、转义、提示与全局状态。 */
window.TT = window.TT || {};

(function (TT) {
  TT.state = {
    meta: null,
    view: "overview",
    filters: {},
    offset: 0,
    limit: 40,
    total: 0,
  };

  TT.escape = function (text) {
    return String(text == null ? "" : text).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };

  TT.el = function (tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };

  TT.toast = function (message) {
    const node = document.getElementById("toast");
    node.textContent = message;
    node.classList.remove("hidden");
    clearTimeout(TT.toast.timer);
    TT.toast.timer = setTimeout(function () { node.classList.add("hidden"); }, 3200);
  };

  function formatDetail(data) {
    const detail = data && data.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0];
      if (typeof first === "string") return first;
      if (first && first.msg) return first.msg;
    }
    return (data && data.message) || "";
  }

  TT.api = async function (path, options) {
    const response = await fetch(path, {
      credentials: "include",
      headers: { "Content-Type": "application/json", ...((options && options.headers) || {}) },
      ...options,
    });
    let data = {};
    try { data = await response.json(); } catch (e) { data = {}; }
    if (!response.ok) {
      const error = new Error(formatDetail(data) || "请求失败");
      error.status = response.status;
      throw error;
    }
    return data;
  };

  TT.badge = function (text, kind) {
    return '<span class="badge ' + (kind || "") + '">' + TT.escape(text) + "</span>";
  };

  TT.fmtSha = function (value) {
    const text = String(value || "");
    return text.length > 12 ? text.slice(0, 12) + "…" : text;
  };

  TT.fmtTime = function (value) {
    return value ? String(value).replace("T", " ").slice(0, 19) : "—";
  };

  TT.QUALITY_LABELS = {
    valid: "有效", unclassified: "未分类", invalid: "无效",
    disputed: "有异议", excluded: "已排除",
  };

  TT.qualityBadge = function (status) {
    const kind = status === "valid" ? "ok" : (status === "unclassified" ? "warn" : "off");
    return TT.badge(TT.QUALITY_LABELS[status] || status || "—", kind);
  };

  /* CSS 条形图：一组 {label, value}，按最大值换算宽度，无任何外部库。 */
  TT.barChart = function (container, entries) {
    container.textContent = "";
    const max = Math.max(1, ...entries.map(function (e) { return e.value; }));
    entries.forEach(function (entry) {
      const row = TT.el("div", "bar-row");
      row.appendChild(TT.el("span", "bar-label", entry.label));
      const track = TT.el("div", "bar-track");
      const fill = TT.el("div", "bar-fill");
      fill.style.width = Math.max(1, Math.round(entry.value * 100 / max)) + "%";
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(TT.el("span", "bar-num", String(entry.value)));
      container.appendChild(row);
    });
    if (!entries.length) container.appendChild(TT.el("div", "status-line", "暂无数据"));
  };
})(window.TT);
