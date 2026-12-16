/* 评价台：评语生成板块（独立上传生成 / 历史记录切换 + 固定高度左右分栏 Tab 弹窗） */

(function () {
  const HISTORY_PAGE_SIZE = 12;
  const TARGET_MAX_UPLOAD_BYTES = 820 * 1024;

  const crtState = {
    models: [],
    selectedSlots: new Set(),
    filterSlots: new Set(), // 空表示全部模型
    file: null,
    previewUrl: "",
    tab: "compose", // compose | history
    history: [],
    historyTotal: 0,
    historyPage: 1,
    modalTask: null,
    activeSlot: "",
    noteDrafts: {}, // result_id -> string
    pollTimer: null,
    pollToken: 0,
    submitting: false,
  };

  function getVisibleResults(results) {
    const list = results || [];
    if (!crtState.filterSlots.size) return list;
    return list.filter((r) => crtState.filterSlots.has(r.slot));
  }

  function setFilterMenuOpen(open) {
    const menu = document.getElementById("critique-filter-menu");
    const btn = document.getElementById("critique-filter-btn");
    if (!menu || !btn) return;
    menu.classList.toggle("hidden", !open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function shortFilterModelName(slot) {
    const found = crtState.models.find((m) => m.slot === slot);
    const raw = String((found && found.label) || slot || "").trim();
    const cleaned = raw.replace(/\s*[（(][^）)]*[）)]\s*/g, "").trim();
    return cleaned || raw || slot;
  }

  function updateFilterButtonLabel() {
    const btn = document.getElementById("critique-filter-btn");
    const lbl = document.getElementById("critique-filter-label");
    if (!btn || !lbl) return;
    const count = crtState.filterSlots.size;
    btn.classList.toggle("active", count > 0);
    if (count === 0) {
      lbl.textContent = "筛选模型";
      btn.title = "按模型筛选";
    } else if (count === 1) {
      const slot = [...crtState.filterSlots][0];
      const found = crtState.models.find((m) => m.slot === slot);
      lbl.textContent = `筛选·${shortFilterModelName(slot)}`;
      btn.title = `当前筛选：${(found && found.label) || slot}`;
    } else {
      const names = [...crtState.filterSlots].map((s) => shortFilterModelName(s)).join("、");
      lbl.textContent = `筛选 (${count})`;
      btn.title = `当前筛选：${names}`;
    }
  }

  function renderModelFilter() {
    const host = document.getElementById("critique-filter-options");
    updateFilterButtonLabel();
    if (!host) return;
    const items = [];
    const seen = new Set();
    crtState.models.forEach((m) => {
      seen.add(m.slot);
      items.push({ slot: m.slot, label: m.label || m.slot });
    });
    crtState.history.forEach((t) => {
      (t.results || []).forEach((r) => {
        if (!seen.has(r.slot)) {
          seen.add(r.slot);
          items.push({ slot: r.slot, label: r.model_label || r.slot });
        }
      });
    });
    if (!items.length) {
      host.innerHTML = '<div style="font-size:12.5px;color:var(--muted);padding:4px 6px">暂无可选模型</div>';
      return;
    }
    host.innerHTML = items.map((item) => {
      const checked = crtState.filterSlots.has(item.slot) ? "checked" : "";
      return `<label class="critique-filter-opt">
        <input type="checkbox" data-filter-slot="${escapeHtml(item.slot)}" ${checked} />
        <span>${escapeHtml(item.label)}</span>
      </label>`;
    }).join("");
    host.querySelectorAll("input[data-filter-slot]").forEach((box) => {
      box.addEventListener("change", () => {
        const slot = box.dataset.filterSlot;
        if (box.checked) crtState.filterSlots.add(slot);
        else crtState.filterSlots.delete(slot);
        updateFilterButtonLabel();
        if (crtState.tab !== "history" && crtState.filterSlots.size > 0) {
          setCritiqueTab("history", { skipLoad: true });
        }
        loadCritiqueHistory(1).catch((err) => showToast(err.message));
        if (crtState.modalTask) renderCritiqueModal();
      });
    });
  }

  function setCritiqueTab(tab, options) {
    const opts = options || {};
    crtState.tab = tab === "history" ? "history" : "compose";
    document.querySelectorAll("[data-critique-tab]").forEach((btn) => {
      btn.classList.toggle("on", btn.dataset.critiqueTab === crtState.tab);
    });
    const composePanel = document.getElementById("critique-compose-panel");
    const historyPanel = document.getElementById("critique-history-panel");
    if (composePanel) composePanel.classList.toggle("hidden", crtState.tab !== "compose");
    if (historyPanel) historyPanel.classList.toggle("hidden", crtState.tab !== "history");
    if (crtState.tab === "history" && !opts.skipLoad) {
      loadCritiqueHistory(crtState.historyPage).catch((err) => showToast(err.message));
    }
  }

  function stopCritiquePolling() {
    crtState.pollToken += 1;
    if (crtState.pollTimer) {
      window.clearTimeout(crtState.pollTimer);
      crtState.pollTimer = null;
    }
  }

  function statusLabel(status) {
    if (status === "running") return "生成中";
    if (status === "done") return "已完成";
    if (status === "partial") return "部分完成";
    if (status === "failed") return "失败";
    return status || "";
  }

  function shortModelBadge(m) {
    if (m.slot === "self") return `思考:${m.thinking_level || "disabled"}`;
    const id = String(m.model || "");
    const compact = id.replace(/^doubao-seed-/, "").replace(/-\d{6}$/, "");
    return compact || m.slot;
  }

  function updateSubmitButton() {
    const btn = document.getElementById("critique-submit");
    const note = document.getElementById("critique-submit-note");
    if (!btn) return;
    const readySelected = [...crtState.selectedSlots].filter((slot) => {
      const m = crtState.models.find((x) => x.slot === slot);
      return m && m.ready;
    });
    btn.disabled = crtState.submitting || !crtState.file || readySelected.length === 0;
    btn.textContent = crtState.submitting ? "正在提交…" : "评语生成";
    if (note) {
      if (!crtState.file) note.textContent = "请先上传作品图片";
      else if (!readySelected.length) note.textContent = "请至少勾选 1 个可用模型";
      else note.textContent = `已选 ${readySelected.length} 个模型`;
    }
  }

  function renderModelPicker() {
    const host = document.getElementById("critique-model-list");
    if (!host) return;
    if (!crtState.models.length) {
      host.innerHTML = '<div style="font-size:13px;color:var(--muted)">后台暂未启用任何评语模型，请在后台「评语模型」开启。</div>';
      updateSubmitButton();
      return;
    }
    host.innerHTML = crtState.models.map((m) => {
      const checked = m.ready && crtState.selectedSlots.has(m.slot) ? "checked" : "";
      const disabled = m.ready ? "" : "disabled";
      const cls = m.ready ? "critique-model-chip" : "critique-model-chip disabled";
      const tip = `${m.label} · ${m.model || ""} · 思考:${m.thinking_label || m.thinking_level || "默认"}${m.ready ? "" : " · " + (m.ready_reason || "未就绪")}`;
      const rightTag = m.ready
        ? `<span class="m-tag">${escapeHtml(shortModelBadge(m))}</span>`
        : `<span class="m-warn">${escapeHtml(m.ready_reason || "未就绪")}</span>`;
      return `<label class="${cls}" title="${escapeHtml(tip)}">
        <input type="checkbox" data-critique-slot="${escapeHtml(m.slot)}" ${checked} ${disabled} />
        <span class="m-name">${escapeHtml(m.label)}</span>
        ${rightTag}
      </label>`;
    }).join("");

    host.querySelectorAll("input[data-critique-slot]").forEach((box) => {
      box.addEventListener("change", () => {
        const slot = box.dataset.critiqueSlot;
        if (box.checked) crtState.selectedSlots.add(slot);
        else crtState.selectedSlots.delete(slot);
        updateSubmitButton();
      });
    });
    updateSubmitButton();
  }

  function clearSelectedFile() {
    if (crtState.previewUrl) {
      URL.revokeObjectURL(crtState.previewUrl);
      crtState.previewUrl = "";
    }
    crtState.file = null;
    const fileInput = document.getElementById("critique-file");
    const preview = document.getElementById("critique-preview");
    const hint = document.getElementById("critique-dz-hint");
    const nameEl = document.getElementById("critique-dz-name");
    if (fileInput) fileInput.value = "";
    if (preview) { preview.removeAttribute("src"); preview.classList.add("hidden"); }
    if (hint) hint.classList.remove("hidden");
    if (nameEl) { nameEl.textContent = ""; nameEl.classList.add("hidden"); }
    updateSubmitButton();
  }

  function setSelectedFile(file) {
    if (!file) return;
    if (crtState.previewUrl) {
      URL.revokeObjectURL(crtState.previewUrl);
      crtState.previewUrl = "";
    }
    crtState.file = file;
    crtState.previewUrl = URL.createObjectURL(file);
    const zone = document.getElementById("critique-dropzone");
    const preview = document.getElementById("critique-preview");
    const hint = document.getElementById("critique-dz-hint");
    const nameEl = document.getElementById("critique-dz-name");
    if (preview) {
      preview.src = crtState.previewUrl;
      preview.classList.remove("hidden");
    }
    if (hint) hint.classList.add("hidden");
    if (nameEl) {
      const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
      nameEl.textContent = `${file.name} (${sizeMb} MB)`;
      nameEl.classList.remove("hidden");
    }
    if (zone) zone.classList.remove("drag");
    updateSubmitButton();
  }

  // 客户端智能渐进压缩：确保上传体积稳定控制在 1MB 以下（目标 ≤ 820KB）
  async function compressImageIfNeeded(file) {
    if (!file || file.size <= TARGET_MAX_UPLOAD_BYTES) return file;
    const lower = (file.name || "").toLowerCase();
    if (lower.endsWith(".heic") || lower.endsWith(".heif")) {
      if (file.size > 950 * 1024) {
        throw new Error("HEIC 原图超过 1MB 且当前浏览器无法压缩，请先转为 JPG 后再上传");
      }
      return file;
    }
    const bitmapUrl = URL.createObjectURL(file);
    try {
      const img = await new Promise((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error("图片解码失败，请换一张 JPG/PNG 图片"));
        el.src = bitmapUrl;
      });
      const nw = img.naturalWidth || img.width;
      const nh = img.naturalHeight || img.height;
      if (!nw || !nh) return file;

      const steps = [
        { maxEdge: 1920, quality: 0.86 },
        { maxEdge: 1600, quality: 0.80 },
        { maxEdge: 1400, quality: 0.72 },
        { maxEdge: 1200, quality: 0.64 },
        { maxEdge: 1024, quality: 0.54 },
      ];
      let bestBlob = null;
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");

      for (const step of steps) {
        let w = nw;
        let h = nh;
        if (Math.max(w, h) > step.maxEdge) {
          const ratio = step.maxEdge / Math.max(w, h);
          w = Math.max(64, Math.round(w * ratio));
          h = Math.max(64, Math.round(h * ratio));
        }
        canvas.width = w;
        canvas.height = h;
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", step.quality));
        if (!blob) continue;
        bestBlob = blob;
        if (blob.size <= TARGET_MAX_UPLOAD_BYTES) break;
      }

      if (!bestBlob) return file;
      const stem = (file.name || "artwork").replace(/\.[^.]+$/, "");
      return new File([bestBlob], `${stem}.jpg`, { type: "image/jpeg" });
    } finally {
      URL.revokeObjectURL(bitmapUrl);
    }
  }

  /* ── 弹窗（固定高度左右分栏 + 模型 Tab 切换，不展示思考过程） ── */

  function critiqueModalOpen() {
    const modal = document.getElementById("critique-modal");
    return !!(modal && !modal.classList.contains("hidden"));
  }

  function resetModalRenderCache() {
    ["crt-modal-status", "crt-model-tabs", "crt-tab-content", "crt-fb-bar"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) delete el.dataset.sig;
    });
  }

  function closeCritiqueModal() {
    const modal = document.getElementById("critique-modal");
    if (modal) modal.classList.add("hidden");
    crtState.modalTask = null;
    crtState.activeSlot = "";
    resetModalRenderCache();
    document.body.style.overflow = "";
    ensurePollingIfNeeded();
  }

  function saveDraftIfFocused() {
    const input = document.querySelector("#critique-modal .critique-fb-note");
    if (input && input.dataset.noteId) {
      crtState.noteDrafts[input.dataset.noteId] = input.value;
    }
  }

  function renderCritiqueModal() {
    const modal = document.getElementById("critique-modal");
    const task = crtState.modalTask;
    if (!modal || !task) return;

    const allResults = task.results || [];
    const filteredResults = getVisibleResults(allResults);
    const results = filteredResults.length ? filteredResults : allResults;
    if (!results.some((r) => r.slot === crtState.activeSlot)) {
      const firstDone = results.find((r) => r.status === "done");
      crtState.activeSlot = (firstDone || results[0] || {}).slot || "";
    }
    const active = results.find((r) => r.slot === crtState.activeSlot) || results[0] || null;

    const titleEl = document.getElementById("crt-modal-title");
    const nextTitle = task.original_name || "作品评语";
    if (titleEl.textContent !== nextTitle) titleEl.textContent = nextTitle;

    const statusBadge = document.getElementById("crt-modal-status");
    const statusSig = `${task.id}|${task.status}`;
    if (statusBadge.dataset.sig !== statusSig) {
      statusBadge.dataset.sig = statusSig;
      statusBadge.className = `critique-status ${task.status}`;
      statusBadge.innerHTML = task.status === "running"
        ? `<span class="critique-spinner"></span>${escapeHtml(statusLabel(task.status))}`
        : escapeHtml(statusLabel(task.status));
    }

    const timeEl = document.getElementById("crt-modal-time");
    const nextTime = (task.created_at || "").replace("T", " ");
    if (timeEl.textContent !== nextTime) timeEl.textContent = nextTime;

    const artImg = document.getElementById("crt-modal-img");
    if (artImg.dataset.taskId !== task.id) {
      artImg.dataset.taskId = task.id;
      artImg.src = thumbUrl(task.image_view_url, 960);
    }

    // 模型 Tab 栏（仅状态或当前激活 Tab 变化时重绘，避免轮询闪烁）
    const tabsHost = document.getElementById("crt-model-tabs");
    const tabsSig = `${task.id}|${active ? active.slot : ""}|` + results.map((r) => `${r.slot}:${r.status}:${r.model_label}`).join(",");
    if (tabsHost.dataset.sig !== tabsSig) {
      tabsHost.dataset.sig = tabsSig;
      tabsHost.innerHTML = results.map((r) => {
        const on = active && r.slot === active.slot ? "active" : "";
        const indicator = r.status === "running"
          ? '<span class="critique-spinner"></span>'
          : `<span class="crt-tab-dot ${escapeHtml(r.status)}"></span>`;
        return `<button type="button" class="crt-tab-btn ${on}" data-crt-tab="${escapeHtml(r.slot)}">
          ${indicator}<span>${escapeHtml(r.model_label)}</span>
        </button>`;
      }).join("");
      tabsHost.querySelectorAll("[data-crt-tab]").forEach((btn) => {
        btn.addEventListener("click", () => {
          saveDraftIfFocused();
          crtState.activeSlot = btn.dataset.crtTab;
          renderCritiqueModal();
        });
      });
    }

    const contentEl = document.getElementById("crt-tab-content");
    const fbBar = document.getElementById("crt-fb-bar");

    if (!active) {
      if (contentEl.dataset.sig !== "empty") {
        contentEl.dataset.sig = "empty";
        contentEl.innerHTML = '<div class="empty">暂无模型结果</div>';
      }
      fbBar.classList.add("hidden");
      delete fbBar.dataset.sig;
      return;
    }

    // 正文（仅当前 Tab 内容/状态变化时重绘，保留滚动位置与选中态）
    const contentSig = `${task.id}|${active.id}|${active.status}|${active.content_md || ""}|${active.error || ""}`;
    if (contentEl.dataset.sig !== contentSig) {
      contentEl.dataset.sig = contentSig;
      if (active.status === "running") {
        contentEl.innerHTML = `<div class="critique-loading"><span class="critique-spinner lg"></span>${escapeHtml(active.model_label)} 正在生成评语，请稍候…</div>`;
      } else if (active.status === "failed") {
        contentEl.innerHTML = `<div class="critique-error-box">${escapeHtml(active.error || "生成失败")}</div>`;
      } else {
        const rendered = typeof window.renderMarkdown === "function"
          ? window.renderMarkdown(active.content_md || "")
          : escapeHtml(active.content_md || "");
        contentEl.innerHTML = `<div class="md-body">${rendered}</div>`;
      }
    }

    // 底部简评输入栏（两行输入框 + 最右侧等高两行保存反馈按钮；同 Tab 轮询时不重建，避免输入失焦）
    if (active.status === "done") {
      fbBar.classList.remove("hidden");
      const fbSig = `${task.id}|${active.id}|done`;
      if (fbBar.dataset.sig !== fbSig) {
        fbBar.dataset.sig = fbSig;
        const draftVal = Object.prototype.hasOwnProperty.call(crtState.noteDrafts, active.id)
          ? crtState.noteDrafts[active.id]
          : (active.feedback_note || "");
        fbBar.innerHTML = `
          <textarea class="critique-fb-note" rows="2" data-note-id="${escapeHtml(active.id)}"
                    placeholder="简评（选填，例如：定档偏高/构图点评很准）" maxlength="1000">${escapeHtml(draftVal)}</textarea>
          <button type="button" class="critique-fb-save" id="crt-fb-save">保存<br />反馈</button>`;
        const noteInput = fbBar.querySelector(".critique-fb-note");
        const doSave = () => {
          const note = noteInput ? noteInput.value.trim() : "";
          submitFeedback(active.id, "", note);
        };
        if (noteInput) {
          noteInput.addEventListener("input", () => {
            crtState.noteDrafts[active.id] = noteInput.value;
          });
          noteInput.addEventListener("keydown", (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              doSave();
            }
          });
        }
        const saveBtn = document.getElementById("crt-fb-save");
        if (saveBtn) saveBtn.addEventListener("click", doSave);
      }
    } else {
      fbBar.classList.add("hidden");
      if (fbBar.dataset.sig) {
        delete fbBar.dataset.sig;
        fbBar.innerHTML = "";
      }
    }
  }

  async function openTaskModal(taskId) {
    const payload = await api("/api/critique/tasks/" + encodeURIComponent(taskId));
    crtState.modalTask = payload.task;
    crtState.activeSlot = "";
    crtState.noteDrafts = {};
    resetModalRenderCache();
    const modal = document.getElementById("critique-modal");
    if (modal) modal.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    renderCritiqueModal();
    ensurePollingIfNeeded();
  }

  async function submitFeedback(resultId, vote, note) {
    try {
      const payload = await api(`/api/critique/results/${encodeURIComponent(resultId)}/feedback`, {
        method: "POST",
        body: JSON.stringify({ vote, note }),
      });
      delete crtState.noteDrafts[resultId];
      if (crtState.modalTask && crtState.modalTask.results) {
        const idx = crtState.modalTask.results.findIndex((x) => x.id === resultId);
        if (idx >= 0) {
          crtState.modalTask.results[idx] = { ...crtState.modalTask.results[idx], ...payload.result };
        }
      }
      renderCritiqueModal();
      loadCritiqueHistory().catch(() => {});
      showToast("反馈已保存");
    } catch (err) {
      showToast(err.message);
    }
  }

  /* ── 历史网格与翻页 ── */

  function renderHistoryPager() {
    const pager = document.getElementById("critique-history-pager");
    if (!pager) return;
    const total = crtState.historyTotal;
    const totalPages = Math.max(1, Math.ceil(total / HISTORY_PAGE_SIZE));
    if (total <= HISTORY_PAGE_SIZE) {
      pager.classList.add("hidden");
      if (pager.dataset.sig) {
        delete pager.dataset.sig;
        pager.innerHTML = "";
      }
      return;
    }
    pager.classList.remove("hidden");
    const cur = Math.min(Math.max(1, crtState.historyPage), totalPages);
    const sig = `${cur}/${totalPages}/${total}`;
    if (pager.dataset.sig === sig) return;
    pager.dataset.sig = sig;
    pager.innerHTML = `
      <button type="button" class="ghost" id="critique-hist-prev" ${cur <= 1 ? "disabled" : ""}>‹ 上一页</button>
      <span class="pager-info">第 <b>${cur}</b> / ${totalPages} 页 · 共 ${total} 条</span>
      <button type="button" class="ghost" id="critique-hist-next" ${cur >= totalPages ? "disabled" : ""}>下一页 ›</button>`;
    const prevBtn = document.getElementById("critique-hist-prev");
    const nextBtn = document.getElementById("critique-hist-next");
    if (prevBtn) {
      prevBtn.addEventListener("click", () => {
        if (cur > 1) loadCritiqueHistory(cur - 1).catch((err) => showToast(err.message));
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        if (cur < totalPages) loadCritiqueHistory(cur + 1).catch((err) => showToast(err.message));
      });
    }
  }

  function patchHistoryCard(card, task) {
    const results = task.results || [];
    const shownResults = getVisibleResults(results);
    const tagResults = shownResults.length ? shownResults : results;
    const doneCnt = results.filter((r) => r.status === "done").length;
    card.classList.toggle("is-running", task.status === "running");

    const badgeEl = card.querySelector(".critique-hist-badge");
    const badgeSig = `${task.status}|${doneCnt}/${results.length}`;
    if (badgeEl && badgeEl.dataset.sig !== badgeSig) {
      badgeEl.dataset.sig = badgeSig;
      badgeEl.className = `critique-status ${task.status} critique-hist-badge`;
      badgeEl.innerHTML = task.status === "running"
        ? `<span class="critique-spinner"></span>生成中 ${doneCnt}/${results.length}`
        : escapeHtml(statusLabel(task.status));
    }

    const tagsEl = card.querySelector(".critique-hist-tags");
    const tagsSig = tagResults.map((r) => `${r.slot}:${r.status}:${r.model_label}`).join("|");
    if (tagsEl && tagsEl.dataset.sig !== tagsSig) {
      tagsEl.dataset.sig = tagsSig;
      tagsEl.innerHTML = tagResults.map((r) => {
        const icon = r.status === "running" ? "…" : r.status === "failed" ? "!" : "";
        return `<span class="critique-hist-tag ${escapeHtml(r.status)}">${escapeHtml(r.model_label)}${icon}</span>`;
      }).join("");
    }
  }

  function createHistoryCard(task) {
    const card = document.createElement("article");
    card.className = "critique-hist-card";
    card.dataset.openTask = task.id;
    card.innerHTML = `
      <div class="critique-hist-thumb">
        <img src="${escapeHtml(thumbUrl(task.image_view_url, 420))}" alt="" decoding="async" />
        <span class="critique-status critique-hist-badge"></span>
      </div>
      <div class="critique-hist-body">
        <div class="critique-hist-title">${escapeHtml(task.original_name || "未命名作品")}</div>
        <div class="critique-hist-time">${escapeHtml((task.created_at || "").replace("T", " "))}</div>
        <div class="critique-hist-tags"></div>
      </div>`;
    card.addEventListener("click", () => {
      openTaskModal(task.id).catch((err) => showToast(err.message));
    });
    patchHistoryCard(card, task);
    return card;
  }

  function renderHistory() {
    const gridEl = document.getElementById("critique-history-grid");
    const emptyEl = document.getElementById("critique-history-empty");
    const badge = document.getElementById("critique-history-count");
    if (badge) {
      const nextCount = String(crtState.historyTotal);
      if (badge.textContent !== nextCount) badge.textContent = nextCount;
    }
    if (!gridEl || !emptyEl) return;
    emptyEl.textContent = crtState.filterSlots.size
      ? "当前筛选的模型下暂无历史记录，可点击右上角「筛选模型」切换或点「全部」重置。"
      : "还没有评语生成记录，去「上传生成」传一张作品试试吧。";
    emptyEl.classList.toggle("hidden", crtState.history.length > 0);

    const existing = new Map();
    Array.from(gridEl.children).forEach((el) => {
      if (el.dataset && el.dataset.openTask) existing.set(el.dataset.openTask, el);
    });
    const wantedIds = new Set(crtState.history.map((t) => t.id));
    existing.forEach((el, id) => {
      if (!wantedIds.has(id)) el.remove();
    });

    crtState.history.forEach((task, idx) => {
      let card = existing.get(task.id);
      if (card) {
        patchHistoryCard(card, task);
      } else {
        card = createHistoryCard(task);
      }
      if (gridEl.children[idx] !== card) {
        gridEl.insertBefore(card, gridEl.children[idx] || null);
      }
    });
    renderHistoryPager();
  }

  /* ── 统一轮询（历史中有生成中任务，或当前弹窗任务生成中） ── */

  function hasActiveWork() {
    if (crtState.modalTask && crtState.modalTask.status === "running") return true;
    return crtState.history.some((t) => t.status === "running");
  }

  function ensurePollingIfNeeded() {
    if (state.page !== "critique" || !hasActiveWork()) {
      stopCritiquePolling();
      return;
    }
    if (crtState.pollTimer) return;
    const token = ++crtState.pollToken;
    const tick = async () => {
      if (token !== crtState.pollToken || state.page !== "critique") return;
      crtState.pollTimer = null;
      try {
        const jobs = [loadCritiqueHistory(crtState.historyPage, { silentPoll: true })];
        if (crtState.modalTask && crtState.modalTask.status === "running") {
          const modalId = crtState.modalTask.id;
          jobs.push(
            api("/api/critique/tasks/" + encodeURIComponent(modalId)).then((p) => {
              if (crtState.modalTask && crtState.modalTask.id === modalId) {
                saveDraftIfFocused();
                crtState.modalTask = p.task;
                renderCritiqueModal();
              }
            }),
          );
        }
        await Promise.all(jobs);
      } catch (_err) {
        // 下轮继续
      }
      if (token === crtState.pollToken && state.page === "critique" && hasActiveWork()) {
        crtState.pollTimer = window.setTimeout(tick, 1800);
      }
    };
    crtState.pollTimer = window.setTimeout(tick, 1500);
  }

  async function submitGeneration() {
    if (!crtState.file || crtState.submitting) return;
    const slots = [...crtState.selectedSlots].filter((slot) => {
      const m = crtState.models.find((x) => x.slot === slot);
      return m && m.ready;
    });
    if (!slots.length) {
      showToast("请至少选择一个可用模型");
      return;
    }
    crtState.submitting = true;
    updateSubmitButton();
    try {
      const uploadFile = await compressImageIfNeeded(crtState.file);
      const body = new FormData();
      body.append("file", uploadFile);
      body.append("slots", JSON.stringify(slots));
      const response = await fetch("/api/critique/tasks", {
        method: "POST",
        body,
        credentials: "include",
      });
      let data = {};
      try { data = await response.json(); } catch (_e) { data = {}; }
      if (!response.ok) {
        if (response.status === 413) {
          throw new Error("图片体积超出服务器上传限制，请换小一点的图片后重试");
        }
        throw new Error(formatApiError(data) || `提交评语生成失败 (HTTP ${response.status})`);
      }
      clearSelectedFile();
      setCritiqueTab("history", { skipLoad: true });
      await loadCritiqueHistory(1);
      ensurePollingIfNeeded();
      showToast("已开始生成，在第一条历史记录中可实时查看");
    } catch (err) {
      showToast(err.message);
    } finally {
      crtState.submitting = false;
      updateSubmitButton();
    }
  }

  async function loadCritiqueModels() {
    const payload = await api("/api/critique/models");
    crtState.models = payload.models || [];
    const readySlots = crtState.models.filter((m) => m.ready).map((m) => m.slot);
    if (!crtState.selectedSlots.size) {
      readySlots.forEach((s) => crtState.selectedSlots.add(s));
    } else {
      const valid = new Set(readySlots);
      [...crtState.selectedSlots].forEach((s) => {
        if (!valid.has(s)) crtState.selectedSlots.delete(s);
      });
      if (!crtState.selectedSlots.size) readySlots.forEach((s) => crtState.selectedSlots.add(s));
    }
    renderModelPicker();
    renderModelFilter();
    return crtState.models;
  }

  async function loadCritiqueHistory(page, options) {
    const opts = options || {};
    const targetPage = Math.max(1, Number(page || crtState.historyPage || 1));
    const offset = (targetPage - 1) * HISTORY_PAGE_SIZE;
    const qs = new URLSearchParams({
      limit: String(HISTORY_PAGE_SIZE),
      offset: String(offset),
    });
    if (crtState.filterSlots.size) {
      qs.set("slots", [...crtState.filterSlots].join(","));
    }
    const payload = await api(`/api/critique/tasks?${qs.toString()}`);
    let tasks = payload.tasks || [];
    let total = Number(payload.total != null ? payload.total : tasks.length);
    if (crtState.filterSlots.size && !Array.isArray(payload.filtered_slots)) {
      tasks = tasks.filter((t) => (t.results || []).some((r) => crtState.filterSlots.has(r.slot)));
      total = tasks.length;
    }
    const totalPages = Math.max(1, Math.ceil(total / HISTORY_PAGE_SIZE));
    if (targetPage > totalPages && total > 0) {
      return loadCritiqueHistory(totalPages, opts);
    }
    crtState.historyPage = targetPage;
    crtState.historyTotal = total;
    crtState.history = tasks;
    renderHistory();
    if (!opts.silentPoll) ensurePollingIfNeeded();
    return crtState.history;
  }

  async function loadCritiqueHomeStat() {
    const stat = document.getElementById("critique-entry-stat");
    if (!stat) return;
    try {
      const [mRes, tRes] = await Promise.all([
        api("/api/critique/models"),
        api("/api/critique/tasks?limit=1&offset=0"),
      ]);
      const readyCount = (mRes.models || []).filter((m) => m.ready).length;
      const histCount = Number(tRes.total != null ? tRes.total : (tRes.tasks || []).length);
      stat.innerHTML = `<span>可用模型 <b>${readyCount}</b> 个</span><span>历史记录 <b>${histCount}</b> 条</span>`;
    } catch (_err) {
      stat.innerHTML = "<span>上传作品生成多模型评语</span>";
    }
  }

  async function loadCritiqueWorkspace() {
    await Promise.all([loadCritiqueModels(), loadCritiqueHistory(crtState.historyPage)]);
    ensurePollingIfNeeded();
  }

  function initCritique() {
    const dropzone = document.getElementById("critique-dropzone");
    const fileInput = document.getElementById("critique-file");
    if (dropzone && fileInput) {
      dropzone.addEventListener("click", () => fileInput.click());
      fileInput.addEventListener("change", () => {
        if (fileInput.files && fileInput.files[0]) setSelectedFile(fileInput.files[0]);
      });
      dropzone.addEventListener("dragover", (e) => {
        e.preventDefault();
        dropzone.classList.add("drag");
      });
      dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag"));
      dropzone.addEventListener("drop", (e) => {
        e.preventDefault();
        dropzone.classList.remove("drag");
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
          setSelectedFile(e.dataTransfer.files[0]);
        }
      });
    }

    document.querySelectorAll("[data-critique-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setCritiqueTab(btn.dataset.critiqueTab));
    });

    // 右上角模型筛选下拉
    const filterWrap = document.getElementById("critique-filter-wrap");
    const filterBtn = document.getElementById("critique-filter-btn");
    const filterMenu = document.getElementById("critique-filter-menu");
    const filterReset = document.getElementById("critique-filter-reset");
    if (filterBtn && filterMenu) {
      filterBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const willOpen = filterMenu.classList.contains("hidden");
        if (willOpen) renderModelFilter();
        setFilterMenuOpen(willOpen);
      });
    }
    if (filterReset) {
      filterReset.addEventListener("click", () => {
        crtState.filterSlots.clear();
        renderModelFilter();
        setFilterMenuOpen(false);
        loadCritiqueHistory(1).catch((err) => showToast(err.message));
        if (crtState.modalTask) renderCritiqueModal();
      });
    }
    document.addEventListener("click", (e) => {
      if (filterWrap && filterMenu && !filterMenu.classList.contains("hidden") && !filterWrap.contains(e.target)) {
        setFilterMenuOpen(false);
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && filterMenu && !filterMenu.classList.contains("hidden")) {
        setFilterMenuOpen(false);
      }
    });

    const selectAll = document.getElementById("critique-select-all");
    if (selectAll) {
      selectAll.addEventListener("click", () => {
        crtState.models.filter((m) => m.ready).forEach((m) => crtState.selectedSlots.add(m.slot));
        renderModelPicker();
      });
    }
    const clearAll = document.getElementById("critique-clear-all");
    if (clearAll) {
      clearAll.addEventListener("click", () => {
        crtState.selectedSlots.clear();
        renderModelPicker();
      });
    }
    const submitBtn = document.getElementById("critique-submit");
    if (submitBtn) submitBtn.addEventListener("click", submitGeneration);

    const refreshBtn = document.getElementById("critique-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", async () => {
        try {
          await loadCritiqueWorkspace();
          showToast("已刷新");
        } catch (err) {
          showToast(err.message);
        }
      });
    }

    // 弹窗交互
    const modal = document.getElementById("critique-modal");
    if (modal) {
      modal.addEventListener("click", (e) => {
        if (e.target === modal) closeCritiqueModal();
      });
    }
    const closeBtn = document.getElementById("crt-modal-close");
    if (closeBtn) closeBtn.addEventListener("click", closeCritiqueModal);

    const artFrame = document.getElementById("crt-art-frame");
    if (artFrame) {
      artFrame.addEventListener("click", () => {
        if (crtState.modalTask) {
          openLightbox(crtState.modalTask.image_view_url, crtState.modalTask.original_name || "作品原图");
        }
      });
    }

    const delBtn = document.getElementById("crt-modal-delete");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        if (!crtState.modalTask) return;
        if (!window.confirm("删除这条评语生成记录及其全部模型结果？")) return;
        const targetId = crtState.modalTask.id;
        try {
          await api("/api/critique/tasks/" + encodeURIComponent(targetId), { method: "DELETE" });
          closeCritiqueModal();
          showToast("已删除");
          await loadCritiqueHistory(crtState.historyPage);
        } catch (err) {
          showToast(err.message);
        }
      });
    }
  }

  window.initCritique = initCritique;
  window.loadCritiqueWorkspace = loadCritiqueWorkspace;
  window.loadCritiqueHomeStat = loadCritiqueHomeStat;
  window.stopCritiquePolling = stopCritiquePolling;
  window.critiqueModalOpen = critiqueModalOpen;
  window.closeCritiqueModal = closeCritiqueModal;
})();
