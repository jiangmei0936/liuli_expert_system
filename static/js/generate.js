/* 评价台：生图评价 */
/* ── 生图评价（原有流程） ───────────────────────── */

function renderWheel() {
  const pad = '<div class="wheel-pad"></div>';
  const items = SCORE_BANDS.map((band) => `<div class="wheel-item" data-band="${band}">${band}</div>`).join("");
  scoreWheel.innerHTML = pad + items + pad;
}

function syncWheelActive() {
  const items = [...scoreWheel.querySelectorAll(".wheel-item")];
  const center = scoreWheel.scrollTop + scoreWheel.clientHeight / 2;
  let nearest = items[0];
  let nearestDelta = Infinity;
  items.forEach((node) => {
    const itemCenter = node.offsetTop + node.offsetHeight / 2;
    const delta = Math.abs(itemCenter - center);
    if (delta < nearestDelta) { nearestDelta = delta; nearest = node; }
  });
  items.forEach((node) => node.classList.toggle("active", node === nearest));
  if (nearest) {
    state.selectedScore = nearest.dataset.band;
    document.getElementById("score-readout").textContent = "当前：" + state.selectedScore + " 分";
  }
}

function scrollWheelTo(band) {
  const node = scoreWheel.querySelector(`[data-band="${band}"]`);
  if (!node) return;
  scoreWheel.scrollTop = Math.max(
    0,
    node.offsetTop - scoreWheel.clientHeight / 2 + node.offsetHeight / 2,
  );
  state.selectedScore = band;
  syncWheelActive();
}

function categoryLabel(kind, category) {
  const pack = state.presets && state.presets[kind];
  return (pack && pack[category] && pack[category].label) || category;
}

function subcategoryLabel(kind, category, subcategory) {
  const pack = state.presets && state.presets[kind];
  const subs = pack && pack[category] && pack[category].subcategories;
  return (subs && subs[subcategory] && subs[subcategory].label) || subcategory;
}

function makeGenerateCard(item, thumbW) {
  const button = document.createElement("button");
  button.className = "card";
  button.type = "button";
  const kindText = KIND_LABEL[item.kind] || item.kind;
  const catText = categoryLabel(item.kind, item.category);
  const subText = subcategoryLabel(item.kind, item.category, item.subcategory);
  const thumb = item.generated_url || item.original_url;
  let badgeClass = "wait";
  let badgeText = "待评价";
  if (item.status === "pending" || item.status === "generating") {
    badgeText = item.status === "generating" ? "出图中" : "排队出图";
  } else if (item.status === "failed") {
    badgeText = "出图失败";
  } else if (item.evaluated) {
    badgeClass = "";
    badgeText = "已完成";
  }
  button.innerHTML = `
      <img src="${escapeHtml(thumbUrl(thumb, thumbW))}" alt="作品缩略图" loading="lazy" decoding="async" />
      <div class="meta">
        <div class="title">${escapeHtml(kindText)} · ${escapeHtml(catText)}/${escapeHtml(subText)}</div>
        <div class="sub">${item.evaluated ? "已评 " + escapeHtml((item.my_eval && item.my_eval.score_band) || "") : "待评"} · ${item.source === "upload" ? "上传入库" : "种子库"}</div>
        <span class="badge ${badgeClass}">${badgeText}</span>
      </div>`;
  button.addEventListener("click", () => openDetail(item.id).catch((error) => showToast(error.message)));
  return button;
}

function appendGenerateCards() {
  const slice = state.items.slice(state.generateRendered, state.generateRendered + LIST_PAGE_SIZE);
  const frag = document.createDocumentFragment();
  slice.forEach((item) => frag.appendChild(makeGenerateCard(item, state.generateThumbW)));
  grid.appendChild(frag);
  state.generateRendered += slice.length;
  if (state.generateRendered < state.items.length) observeListTail(grid, appendGenerateCards);
}

function renderGrid(payload, options) {
  state.items = payload.items || [];
  stats.textContent = `待评 ${payload.pending_count} · 已评 ${payload.done_count} · 共 ${payload.total} 张`;
  if (!options || options.updateHome) {
    document.getElementById("generate-entry-stat").innerHTML =
      `<span>待评 ${payload.pending_count}</span><span>已评 ${payload.done_count}</span>`;
  }
  grid.innerHTML = "";
  state.generateRendered = 0;
  if (!state.items.length) {
    empty.classList.remove("hidden");
    empty.textContent = state.view === "pending"
      ? "没有待评作品。管理员在后台上传生图图库，或点右上角上传出图。"
      : "这里还是空的。让管理员在后台按日上传生图图库即可。";
    return;
  }
  empty.classList.add("hidden");
  state.generateThumbW = gridThumbWidth();
  appendGenerateCards();
}

async function loadItems(options) {
  const ignoreDate = options && options.ignoreDate;
  const date = ignoreDate ? "" : state.generateDate;
  let path = "/api/items?view=" + encodeURIComponent(state.view);
  if (date) path += "&batch_date=" + encodeURIComponent(date);
  const payload = await api(path);
  const selected = fillDateSelect("generate-date", payload.dates, state.generateDate);
  if (!ignoreDate) state.generateDate = selected;
  renderGrid(payload, { updateHome: ignoreDate || !selected });
}

function fillSubcategories() {
  const kind = document.getElementById("upload-kind").value;
  const category = document.getElementById("upload-category").value;
  const subSelect = document.getElementById("upload-subcategory");
  const pack = state.presets && state.presets[kind];
  const subs = (pack && pack[category] && pack[category].subcategories) || { portrait: { label: "头像" } };
  subSelect.innerHTML = Object.entries(subs).map(([key, info]) => {
    const selected = key === "portrait" ? " selected" : "";
    return `<option value="${escapeHtml(key)}"${selected}>${escapeHtml(info.label)}</option>`;
  }).join("");
  if (![...subSelect.options].some((option) => option.value === subSelect.value)) {
    subSelect.selectedIndex = 0;
  }
}

function fillCategories() {
  const kind = document.getElementById("upload-kind").value;
  const catSelect = document.getElementById("upload-category");
  const pack = state.presets && state.presets[kind];
  const keys = pack ? Object.keys(pack) : ["sketch", "color", "speed_sketch"];
  const labels = { sketch: "素描", color: "色彩", speed_sketch: "速写" };
  catSelect.innerHTML = keys.map((key) => {
    const label = (pack && pack[key] && pack[key].label) || labels[key] || key;
    const selected = key === "sketch" ? " selected" : "";
    return `<option value="${escapeHtml(key)}"${selected}>${escapeHtml(label)}</option>`;
  }).join("");
  fillSubcategories();
}

async function loadPresets() {
  const payload = await api("/api/presets");
  state.presets = { generate: payload.generate, repaint: payload.repaint };
  fillCategories();
}


function syncEvalSubmitState() {
  const item = state.currentItem;
  const ready = !!(item && item.status === "ready" && item.generated_url);
  document.getElementById("submit-eval").disabled = !ready;
}

function fillDetail(item, options) {
  state.currentItem = item;
  const ready = item.status === "ready" && item.generated_url;
  const failed = item.status === "failed";
  document.getElementById("detail-title").textContent =
    (KIND_LABEL[item.kind] || item.kind) + "对比";
  const typeText = `${categoryLabel(item.kind, item.category)} / ${subcategoryLabel(item.kind, item.category, item.subcategory)}`;
  document.getElementById("detail-meta").textContent = ready
    ? `${typeText} · 点图可放大`
    : `${typeText} · 右侧是生成图，出图完成前这里是占位，不是原图`;
  document.getElementById("detail-original").src = item.original_url;
  const generatedImage = document.getElementById("detail-generated");
  const placeholder = document.getElementById("generated-placeholder");
  const caption = document.getElementById("generated-caption");
  if (ready) {
    generatedImage.src = item.generated_url;
    generatedImage.classList.remove("hidden");
    placeholder.classList.add("hidden");
    caption.textContent = "生成图 · 点击放大看细节";
  } else {
    generatedImage.removeAttribute("src");
    generatedImage.classList.add("hidden");
    placeholder.classList.remove("hidden");
    placeholder.textContent = failed
      ? ("出图失败：" + (item.error || "请稍后重试"))
      : (item.status === "generating" ? "正在按线上流程出图，大约 1–3 分钟…" : "排队出图中，完成后右侧会换成生成图");
    caption.textContent = "生成图 · 尚未完成";
  }
  // 轮询刷新出图状态时不要碰文字意见，否则专家正在打的内容每 8 秒被清一次
  if (!options || !options.keepComment) {
    document.getElementById("comment").value = (item.my_eval && item.my_eval.comment) || "";
  }
  syncEvalSubmitState();
}

async function openDetail(itemId) {
  const payload = await api("/api/items/" + itemId);
  fillDetail(payload.item);
  document.getElementById("detail-overlay").classList.remove("hidden");
  window.setTimeout(() => scrollWheelTo((payload.item.my_eval && payload.item.my_eval.score_band) || "80"), 50);
}

/* 全屏灯箱翻页：原图和生成图各走一条线，翻页时同步切换底下的对比弹层 */
function detailLightboxNav(kind) {
  const isGenerated = kind === "generated";
  const srcOf = (item) => (!item ? "" : (isGenerated ? (item.generated_url || "") : (item.original_url || "")));
  const title = isGenerated ? "生成图" : "原图";
  const indexNow = () => (state.items || []).findIndex(
    (row) => String(row.id) === String((state.currentItem && state.currentItem.id) || "")
  );
  return {
    pos: () => {
      const idx = indexNow();
      return idx < 0 ? "" : `第 ${idx + 1} / ${(state.items || []).length} 张`;
    },
    go: async (dir) => {
      if (itemNavBusy) return; // 上一张还在切，忽略这次，免得两次翻页互相覆盖
      const idx = indexNow();
      const row = idx < 0 ? null : state.items[idx + dir];
      if (!row) {
        showToast(dir > 0 ? "已经是最后一张" : "已经是第一张");
        return;
      }
      if (!srcOf(row)) {
        showToast(isGenerated ? "下一张还没有生成图" : "下一张没有原图");
        return;
      }
      setLightboxSource(srcOf(row), title);
      refreshLightboxPos();
      const ok = await goDetailNeighbor(dir, { fromLightbox: true });
      // 接口没跟上就把灯箱退回当前这一张，保持和下面的对比弹层一致
      const current = srcOf(state.currentItem);
      if (!ok && current) setLightboxSource(current, title);
      refreshLightboxPos();
    },
  };
}

let evalSubmitting = false;

async function submitEval() {
  if (!state.currentItem || evalSubmitting) return;
  const itemId = state.currentItem.id;
  const comment = document.getElementById("comment").value.trim();
  evalSubmitting = true;
  document.getElementById("submit-eval").disabled = true;
  try {
    await api("/api/items/" + itemId + "/eval", {
      method: "POST",
      body: JSON.stringify({ score_band: state.selectedScore, comment }),
    });
    const nextId = neighborId(state.items, itemId, 1);
    try {
      await loadItems();
    } catch (error) {
      // 分数已经落库，列表刷不动不该让专家以为白评了
      showToast("已保存，但列表刷新失败：" + error.message);
      return;
    }
    if (nextId) {
      showToast("已保存，下一张");
      await openDetail(nextId);
    } else {
      showToast("已保存，本批已评完");
      closeDetail();
    }
  } finally {
    evalSubmitting = false;
    syncEvalSubmitState();
  }
}

async function pollJob(jobId) {
  for (let attempt = 0; attempt < 240; attempt += 1) {
    const payload = await api("/api/jobs/" + jobId);
    if (payload.job.status === "done") return;
    if (payload.job.status === "failed") throw new Error(payload.job.error || "生成失败");
    await new Promise((resolve) => window.setTimeout(resolve, 2000));
  }
  throw new Error("生成超时，请稍后在评价库查看");
}

async function submitUpload() {
  const fileInput = document.getElementById("upload-file");
  if (!fileInput.files.length) { showToast("请先选择一张原图"); return; }
  const body = new FormData();
  body.append("file", fileInput.files[0]);
  body.append("kind", document.getElementById("upload-kind").value);
  body.append("category", document.getElementById("upload-category").value);
  body.append("subcategory", document.getElementById("upload-subcategory").value);
  body.append("custom_prompt", document.getElementById("upload-prompt").value.trim());
  const busy = document.getElementById("upload-busy");
  const submit = document.getElementById("submit-upload");
  busy.classList.remove("hidden");
  submit.disabled = true;
  try {
    const response = await fetch("/api/upload", { method: "POST", body, credentials: "include" });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "上传失败");
    await pollJob(data.job.id);
    showToast("生成完成，已进入评价库");
    document.getElementById("upload-overlay").classList.add("hidden");
    fileInput.value = "";
    await loadItems();
    await openDetail(data.item_id);
  } catch (error) {
    showToast(error.message);
  } finally {
    busy.classList.add("hidden");
    submit.disabled = false;
  }
}
