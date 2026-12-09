/* 评分服务端点管理：显示当前模型身份，检查并切换候选服务。
 * 依赖 admin.html 里的 api / showToast（全局函数）。
 */
"use strict";

window.ScoringServiceUI = (() => {
  function modelText(endpoint, health) {
    const ep = endpoint || {};
    if (ep.model_id) {
      return `${ep.model_id}@${ep.model_version} · ${ep.service_url}`;
    }
    const model = (health && health.model) || {};
    if (model.id) {
      return `${model.id}@${model.version}（默认端点，未固化）`;
    }
    return "未选定（默认端点）";
  }

  function render(payload) {
    const modelEl = document.getElementById("scoring-service-model");
    if (payload.config_error) {
      modelEl.textContent = `评分服务配置异常：${payload.config_error}`;
      return;
    }
    modelEl.textContent = `当前评分模型：${modelText(payload.endpoint, payload.health)}`;
    const input = document.getElementById("scoring-service-url");
    const url = (payload.endpoint && payload.endpoint.service_url)
      || (payload.health && payload.health.url)
      || "";
    if (url && !input.value) input.value = url;
  }

  async function refresh() {
    try {
      const payload = await api("/api/admin/scoring-service");
      render(payload);
    } catch (error) {
      document.getElementById("scoring-service-model").textContent =
        `评分服务查询失败：${error.message}`;
    }
  }

  async function switchEndpoint(button) {
    const input = document.getElementById("scoring-service-url");
    const url = (input.value || "").trim();
    if (!url) {
      showToast("请输入评分服务地址");
      return;
    }
    button.disabled = true;
    try {
      const payload = await api("/api/admin/scoring-service", {
        method: "PUT",
        body: JSON.stringify({ service_url: url }),
      });
      const ep = payload.endpoint || {};
      showToast(`已切换评分服务：${ep.model_id}@${ep.model_version}`);
      await refresh();
    } catch (error) {
      showToast(`切换失败，保留当前服务：${error.message}`);
      await refresh();
    } finally {
      button.disabled = false;
    }
  }

  const button = document.getElementById("scoring-service-switch");
  if (button) {
    button.addEventListener("click", () => switchEndpoint(button));
  }
  return { refresh, switchEndpoint };
})();
