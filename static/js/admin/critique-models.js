// 管理后台「评语模型」标签页：多模型配置（模型选择、思考强度、默认提示词、脱敏 Key、连通测试）+ 专家反馈总览
(function () {
  let modelsCache = [];
  let thinkingLabels = {};
  let defaultPromptTemplate = "";
  let loadToken = 0;

  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[ch]);
  }

  async function req(path, options) {
    const resp = await fetch(path, {
      credentials: "include",
      headers: { "Content-Type": "application/json", ...(options && options.headers || {}) },
      ...options,
    });
    let data = {};
    try { data = await resp.json(); } catch (_e) { data = {}; }
    if (!resp.ok) {
      const detail = typeof data.detail === "string"
        ? data.detail
        : (Array.isArray(data.detail) && data.detail[0] && data.detail[0].msg) || data.message || "请求失败";
      const err = new Error(detail);
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function toast(msg) {
    if (typeof window.showToast === "function") window.showToast(msg);
  }

  function keyStatusBadge(m) {
    if (m.api_key_source === "config") {
      return `<span class="tag ok">后台已配 ${esc(m.api_key_masked)}</span>`;
    }
    if (m.api_key_source === "env") {
      return `<span class="tag ok">环境变量 ${esc(m.api_key_masked)}</span>`;
    }
    return `<span class="tag warn">未配置 Key</span>`;
  }

  function renderModelCard(m) {
    const presetOpts = (m.model_presets || []).map((id) =>
      `<option value="${esc(id)}" ${id === m.model ? "selected" : ""}>${esc(id)}</option>`
    ).join("");
    const presetSelect = (m.model_presets || []).length
      ? `<select class="cm-preset" data-slot="${esc(m.slot)}">
          <option value="">常用预设快速填入…</option>
          ${presetOpts}
        </select>`
      : "";

    const thinkingOpts = (m.thinking_options || []).map((lvl) => {
      const lbl = thinkingLabels[lvl] ? `${thinkingLabels[lvl]} (${lvl})` : lvl;
      return `<option value="${esc(lvl)}" ${lvl === m.thinking_level ? "selected" : ""}>${esc(lbl)}</option>`;
    }).join("");

    const readyTag = m.ready
      ? '<span class="tag ok">就绪</span>'
      : `<span class="tag warn">${esc(m.ready_reason || "未就绪")}</span>`;

    const envHint = (m.env_key_vars || []).length
      ? `环境变量回退：${m.env_key_vars.join(" / ")}`
      : "";

    const isSelf = m.protocol === "custom_self";
    const artTypeOpts = [
      ["auto", "自动识别 (auto)"],
      ["sketch", "素描 (sketch)"],
      ["color", "色彩 (color)"],
      ["sketch_drawing", "速写 (sketch_drawing)"],
    ].map(([v, txt]) =>
      `<option value="${v}" ${(m.art_type || "auto") === v ? "selected" : ""}>${txt}</option>`
    ).join("");

    const promptBlock = m.needs_prompt
      ? `<div style="margin-top:12px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px">
            <label for="cm-prompt-${esc(m.slot)}" style="margin:0">默认提示词（Markdown 格式要求）</label>
            <button type="button" class="ghost cm-reset-prompt" data-slot="${esc(m.slot)}" style="padding:3px 9px;font-size:12px">恢复推荐模板</button>
          </div>
          <textarea id="cm-prompt-${esc(m.slot)}" class="cm-prompt" rows="6" style="width:100%;font-family:inherit;line-height:1.5;padding:8px 10px;border:1px solid var(--line);border-radius:8px;resize:vertical">${esc(m.default_prompt || "")}</textarea>
        </div>`
      : `<div style="margin-top:12px;background:#f8fafc;border:1px dashed var(--line);border-radius:10px;padding:12px">
          <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
            自研正式评语接口（<code>POST /api/creation/commentary</code>）：自动先调用本系统当前评分模型打分，再以 <code>multipart/form-data</code> 生成正式 Markdown 评语，<strong>无需配置默认提示词</strong>。
          </div>
          <div class="form-row">
            <div>
              <label>评语模板 (template_id)</label>
              <input type="text" class="cm-template-id" value="${esc(m.template_id || "1")}" placeholder="1 / T01 / exam_classic / random" maxlength="64" />
            </div>
            <div>
              <label>画种口径 (art_type)</label>
              <select class="cm-art-type">${artTypeOpts}</select>
            </div>
            <div>
              <label>省份口径 (province，选填)</label>
              <input type="text" class="cm-province" value="${esc(m.province || "")}" placeholder="如：重庆（留空不限定）" maxlength="32" />
            </div>
            <div style="display:flex;align-items:flex-end;padding-bottom:6px">
              <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:13px">
                <input type="checkbox" class="cm-include-score" ${m.include_score !== false ? "checked" : ""} />
                <span>评语包含分数标题 (include_score)</span>
              </label>
            </div>
          </div>
        </div>`;

    return `<div class="panel cm-card" data-cm-slot="${esc(m.slot)}">
      <div class="panel-head" style="margin-bottom:12px">
        <div>
          <h2 style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span>${esc(m.label)}</span>
            <code style="font-size:12px;font-weight:500;color:var(--muted)">${esc(m.slot)}</code>
            ${readyTag}
            ${keyStatusBadge(m)}
          </h2>
          <p class="desc">${esc(envHint || "自定义协议槽位")}</p>
        </div>
        <label style="display:inline-flex;align-items:center;gap:6px;font-weight:600;cursor:pointer">
          <input type="checkbox" class="cm-enabled" ${m.enabled ? "checked" : ""} style="width:16px;height:16px" />
          <span>前台启用</span>
        </label>
      </div>

      <div class="form-row">
        <div>
          <label>显示名称</label>
          <input type="text" class="cm-label" value="${esc(m.label)}" maxlength="40" />
        </div>
        <div>
          <label>${isSelf ? "服务地址（自动拼接 /api/creation/commentary）" : "接口地址 (Base URL)"}</label>
          <input type="text" class="cm-base-url" value="${esc(m.base_url)}" placeholder="${isSelf ? "http://47.108.67.130:8000" : "https://.../v1"}" />
        </div>
        <div>
          <label>${isSelf ? "接口标识（仅用于展示）" : "模型 ID（可下拉选预设或直接手填）"}</label>
          <div style="display:flex;flex-direction:column;gap:6px">
            ${presetSelect}
            <input type="text" class="cm-model" value="${esc(m.model)}" placeholder="${isSelf ? "formal-commentary" : "例如 gpt-6.2-astra / gpt-6.3-astra"}" />
          </div>
        </div>
        <div>
          <label>思考强度</label>
          <select class="cm-thinking">${thinkingOpts}</select>
        </div>
        <div>
          <label>最大输出 Token</label>
          <input type="number" class="cm-max-tokens" value="${esc(m.max_tokens)}" min="64" max="32768" />
        </div>
        <div>
          <label>超时（秒）</label>
          <input type="number" class="cm-timeout" value="${esc(m.timeout_sec)}" min="10" max="600" />
        </div>
      </div>

      <div class="form-row" style="margin-top:10px">
        <div style="grid-column:span 2">
          <label>API Key（留空保存表示保持当前密钥不变，绝不回显明文）</label>
          <input type="password" class="cm-api-key" autocomplete="new-password" placeholder="输入新的 API Key 以覆盖后台配置" />
        </div>
        <div style="display:flex;align-items:flex-end;padding-bottom:6px">
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:13px;color:var(--muted)">
            <input type="checkbox" class="cm-clear-key" />
            <span>清空后台 Key（回退环境变量）</span>
          </label>
        </div>
      </div>

      ${promptBlock}

      <div style="margin-top:14px;display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <button type="button" class="primary cm-save">保存配置</button>
        <button type="button" class="ghost cm-test">连通性测试</button>
        <span class="cm-msg" style="font-size:13px;color:var(--muted)"></span>
      </div>
    </div>`;
  }

  function bindCardEvents(container) {
    container.querySelectorAll(".cm-card").forEach((card) => {
      const slot = card.dataset.cmSlot;
      const preset = card.querySelector(".cm-preset");
      const modelInput = card.querySelector(".cm-model");
      const msgEl = card.querySelector(".cm-msg");

      if (preset && modelInput) {
        preset.addEventListener("change", () => {
          if (preset.value) modelInput.value = preset.value;
        });
      }

      const resetBtn = card.querySelector(".cm-reset-prompt");
      if (resetBtn) {
        resetBtn.addEventListener("click", () => {
          const ta = card.querySelector(".cm-prompt");
          if (ta) ta.value = defaultPromptTemplate;
        });
      }

      const saveBtn = card.querySelector(".cm-save");
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        msgEl.textContent = "保存中…";
        msgEl.style.color = "var(--muted)";
        try {
          const body = {
            label: card.querySelector(".cm-label").value.trim(),
            enabled: card.querySelector(".cm-enabled").checked,
            base_url: card.querySelector(".cm-base-url").value.trim(),
            model: modelInput.value.trim(),
            thinking_level: card.querySelector(".cm-thinking").value,
            max_tokens: Number(card.querySelector(".cm-max-tokens").value),
            timeout_sec: Number(card.querySelector(".cm-timeout").value),
            clear_api_key: card.querySelector(".cm-clear-key").checked,
          };
          const newKey = card.querySelector(".cm-api-key").value.trim();
          if (newKey && !body.clear_api_key) body.api_key = newKey;
          const promptEl = card.querySelector(".cm-prompt");
          if (promptEl) body.default_prompt = promptEl.value;
          const tplEl = card.querySelector(".cm-template-id");
          if (tplEl) body.template_id = tplEl.value.trim() || "1";
          const artEl = card.querySelector(".cm-art-type");
          if (artEl) body.art_type = artEl.value;
          const provEl = card.querySelector(".cm-province");
          if (provEl) body.province = provEl.value.trim();
          const incEl = card.querySelector(".cm-include-score");
          if (incEl) body.include_score = incEl.checked;

          await req(`/api/admin/critique/models/${encodeURIComponent(slot)}`, {
            method: "PUT",
            body: JSON.stringify(body),
          });
          toast(`${slot} 配置已保存`);
          await loadModels();
        } catch (err) {
          msgEl.textContent = err.message;
          msgEl.style.color = "#dc2626";
        } finally {
          saveBtn.disabled = false;
        }
      });

      const testBtn = card.querySelector(".cm-test");
      testBtn.addEventListener("click", async () => {
        testBtn.disabled = true;
        msgEl.textContent = "正在探测连通性…";
        msgEl.style.color = "var(--muted)";
        try {
          const res = await req(`/api/admin/critique/models/${encodeURIComponent(slot)}/test`, {
            method: "POST",
            body: "{}",
          });
          msgEl.textContent = `连通正常（${res.latency_ms}ms，返回：${res.sample_reply || "OK"}）`;
          msgEl.style.color = "#166534";
        } catch (err) {
          msgEl.textContent = `测试失败：${err.message}`;
          msgEl.style.color = "#dc2626";
        } finally {
          testBtn.disabled = false;
        }
      });
    });
  }

  async function loadModels() {
    const token = ++loadToken;
    const host = document.getElementById("critique-models-host");
    if (!host) return;
    const payload = await req("/api/admin/critique/models");
    if (token !== loadToken) return;
    modelsCache = payload.models || [];
    thinkingLabels = payload.thinking_labels || {};
    defaultPromptTemplate = payload.default_prompt_template || "";
    host.innerHTML = modelsCache.map(renderModelCard).join("");
    bindCardEvents(host);
  }

  async function loadOverview() {
    const slot = (document.getElementById("critique-ov-slot") || {}).value || "";
    const vote = (document.getElementById("critique-ov-vote") || {}).value || "";
    const qs = new URLSearchParams();
    if (slot) qs.set("slot", slot);
    if (vote) qs.set("vote", vote);
    qs.set("limit", "100");
    const payload = await req("/api/admin/critique/overview?" + qs.toString());

    const statsBody = document.getElementById("critique-stats-body");
    if (statsBody) {
      statsBody.innerHTML = (payload.stats || []).map((row) => {
        const lat = row.avg_latency_ms != null ? `${(row.avg_latency_ms / 1000).toFixed(1)}s` : "—";
        return `<tr>
          <td><b>${esc(row.slot)}</b></td>
          <td class="num">${row.total || 0}</td>
          <td class="num">${row.done || 0}</td>
          <td class="num">${row.failed || 0}</td>
          <td class="num">${lat}</td>
          <td class="num">${row.up_count || 0}</td>
          <td class="num">${row.down_count || 0}</td>
        </tr>`;
      }).join("");
    }

    const recent = payload.recent || [];
    const recentBody = document.getElementById("critique-recent-body");
    const emptyEl = document.getElementById("critique-recent-empty");
    if (emptyEl) emptyEl.classList.toggle("hidden", recent.length > 0);
    if (recentBody) {
      recentBody.innerHTML = recent.map((r, idx) => {
        const voteTxt = r.feedback_vote === "up"
          ? '<span class="tag ok">👍 满意</span>'
          : r.feedback_vote === "down"
            ? '<span class="tag warn">👎 不满意</span>'
            : "—";
        const lat = r.latency_ms != null ? `${(r.latency_ms / 1000).toFixed(1)}s` : "—";
        return `<tr>
          <td>${esc((r.created_at || "").replace("T", " "))}</td>
          <td>${esc(r.username || "—")}</td>
          <td>${esc(r.model_label)}<div style="font-size:11px;color:var(--muted)">${esc(r.model_id)} · ${esc(r.thinking_level || "")}</div></td>
          <td>${esc(r.status)}</td>
          <td class="num">${lat}</td>
          <td>${voteTxt}</td>
          <td class="wrap">${esc(r.feedback_note || r.error || "—")}</td>
          <td><button type="button" class="ghost cm-view-md" data-idx="${idx}">查看评语</button></td>
        </tr>`;
      }).join("");

      recentBody.querySelectorAll(".cm-view-md").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = recent[Number(btn.dataset.idx)];
          if (!item) return;
          const modal = document.getElementById("detail-modal");
          const title = document.getElementById("detail-title");
          const sub = document.getElementById("detail-sub");
          const body = document.getElementById("detail-body");
          if (!modal || !body) return;
          title.textContent = `${item.model_label} · ${item.original_name || ""}`;
          sub.textContent = `专家：${item.username || "—"} · 模型：${item.model_id} · 思考：${item.thinking_level || "默认"} · 状态：${item.status}`;
          const rendered = typeof window.renderMarkdown === "function"
            ? window.renderMarkdown(item.content_md || item.error || "")
            : `<pre>${esc(item.content_md || item.error || "")}</pre>`;
          body.innerHTML = `
            <div style="margin-bottom:12px">
              <img src="${esc(item.image_view_url)}?w=600" alt="" style="max-height:260px;border-radius:10px;border:1px solid var(--line)" />
            </div>
            ${item.feedback_note ? `<div class="status-line" style="margin-bottom:10px"><b>专家简评：</b>${esc(item.feedback_note)}</div>` : ""}
            <div class="md-body" style="line-height:1.7;font-size:14px">${rendered}</div>`;
          modal.classList.remove("hidden");
        });
      });
    }
  }

  function bindFiltersOnce() {
    if (bindFiltersOnce.done) return;
    bindFiltersOnce.done = true;
    ["critique-ov-slot", "critique-ov-vote"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener("change", () => loadOverview().catch((e) => toast(e.message)));
    });
  }

  window.CritiqueAdminUI = {
    async load() {
      bindFiltersOnce();
      await Promise.all([loadModels(), loadOverview()]);
    },
  };
})();
