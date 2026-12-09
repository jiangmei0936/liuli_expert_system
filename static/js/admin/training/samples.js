/* 样本库视图：筛选、分页图片网格；缩略图走受控 API，点开样本抽屉。
   筛选是显式表单：改下拉/输入只编辑待应用条件，只有提交（按钮或 Enter）发一次 GET。 */
(function (TT) {
  let requestToken = 0; // 单调序号：晚到的旧列表响应不得覆盖新筛选结果
  let loading = false;
  let gridFailed = false;   // 上次加载失败：网格保持空白且批量操作禁用
  let publishLocked = false; // 发布期间由 selection 冻结筛选/翻页/批量圈选

  function query() {
    const params = new URLSearchParams();
    Object.keys(TT.state.filters).forEach(function (key) {
      const value = TT.state.filters[key];
      if (value !== "" && value != null) params.set(key, value);
    });
    params.set("offset", String(TT.state.offset));
    params.set("limit", String(TT.state.limit));
    return params.toString();
  }

  function card(sample) {
    const slot = TT.el("div", "sample-slot");
    const node = TT.el("button", "sample-card");
    node.type = "button";
    const img = TT.el("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = "/api/admin/training/samples/" + encodeURIComponent(sample.id) + "/image?thumbnail=true";
    node.appendChild(img);
    const meta = TT.el("div", "meta");
    const top = TT.el("div", "top");
    top.appendChild(TT.el("span", null, sample.category || "—"));
    top.appendChild(TT.el("span", null, sample.label || "—"));
    const sub = TT.el("div", "sub");
    const sourceNames = (TT.state.meta && TT.state.meta.sources) || {};
    sub.appendChild(TT.el("span", null, sourceNames[sample.source_group] || sample.source_group || "—"));
    sub.appendChild(TT.el("span", null, (sample.initial_split || "—") + (sample.eligible ? " · 可训练" : "")));
    meta.appendChild(top);
    meta.appendChild(sub);
    node.appendChild(meta);
    node.addEventListener("click", function () { TT.openSample(sample.id); });
    slot.appendChild(node);
    // 版本发布勾选框挂在卡片旁边而不是按钮内部，避免按钮里再嵌交互控件
    if (TT.bindPick) slot.appendChild(TT.bindPick(sample));
    return slot;
  }

  function updatePager() {
    const info = document.getElementById("page-info");
    const total = TT.state.total;
    const page = Math.floor(TT.state.offset / TT.state.limit) + 1;
    const pages = Math.max(1, Math.ceil(total / TT.state.limit));
    info.textContent = "第 " + page + " / " + pages + " 页 · 共 " + total + " 条";
    document.getElementById("page-prev").disabled = controlsOff() || TT.state.offset <= 0;
    document.getElementById("page-next").disabled =
      controlsOff() || TT.state.offset + TT.state.limit >= total;
  }

  /* 三种原因任一成立时筛选/翻页/批量圈选都不可用：加载中、上次失败、发布冻结 */
  function controlsOff() {
    return loading || gridFailed || publishLocked;
  }

  function syncControls() {
    const off = controlsOff();
    document.querySelectorAll("#sample-filters [data-filter]").forEach(function (input) {
      input.disabled = off;
    });
    document.getElementById("filter-apply").disabled = off;
    document.getElementById("filter-reset").disabled = off;
    updatePager();
    // 选样模块按同一口径刷新批量圈选按钮资格
    if (TT.syncSelectionEligibility) TT.syncSelectionEligibility();
  }

  /* 网格是否可交互：选样模块据此禁用批量圈选 */
  TT.samplesUnavailable = function () { return loading || gridFailed; };

  /* 发布期间冻结/解冻筛选表单与翻页（恢复时仍服从 loading/失败态） */
  TT.lockSampleControls = function (locked) {
    publishLocked = locked;
    syncControls();
  };

  function setLoading(on) {
    loading = on;
    const grid = document.getElementById("sample-grid");
    grid.classList.toggle("loading", on);
    syncControls();
  }

  TT.loadSamples = async function () {
    const token = ++requestToken;
    const status = document.getElementById("samples-status");
    const grid = document.getElementById("sample-grid");
    // 旧网格立即清空：加载中/加载失败都不允许误点与当前筛选不一致的旧行
    grid.textContent = "";
    setLoading(true);
    status.textContent = "加载中…";
    try {
      const data = await TT.api("/api/admin/training/samples?" + query());
      if (token !== requestToken) return; // 已发起更新的筛选/翻页请求
      gridFailed = false;
      TT.state.total = data.total || 0;
      grid.textContent = "";
      (data.items || []).forEach(function (sample) { grid.appendChild(card(sample)); });
      status.textContent = (data.items || []).length
        ? ""
        : (TT.state.total === 0 && !Object.keys(TT.state.filters).length
          ? "基线尚未导入，样本库为空。" : "当前筛选没有匹配的样本。");
      if (TT.syncChecks) TT.syncChecks(); // 重渲染后勾回跨页保留的已选集合
    } catch (error) {
      if (token !== requestToken) return;
      gridFailed = true;
      TT.retryLine(status, "样本列表加载失败：" + error.message, function () {
        TT.loadSamples().catch(function () {});
      });
    } finally {
      if (token === requestToken) setLoading(false);
    }
  };

  function applyFilters() {
    // 提交时一次性读取全部控件值：一次应用 = 一次 GET
    const filters = {};
    document.querySelectorAll("#sample-filters [data-filter]").forEach(function (input) {
      const value = input.dataset.filter === "q" ? input.value.trim() : input.value;
      filters[input.dataset.filter] = value;
    });
    TT.state.filters = filters;
    TT.state.offset = 0;
    if (TT.invalidateSelection) TT.invalidateSelection();
    return TT.loadSamples();
  }

  TT.leaveSamples = function () {
    requestToken++;   // 离开视图：迟到的列表响应全部作废
    loading = false;
  };

  TT.initSamples = function () {
    const form = document.getElementById("sample-filters");
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      applyFilters().catch(function () {});
    });
    document.getElementById("filter-reset").addEventListener("click", function () {
      form.querySelectorAll("[data-filter]").forEach(function (input) { input.value = ""; });
      TT.state.filters = {};
      TT.state.offset = 0;
      if (TT.invalidateSelection) TT.invalidateSelection();
      TT.loadSamples().catch(function () {});
    });
    document.getElementById("page-prev").addEventListener("click", function () {
      if (loading) return;
      TT.state.offset = Math.max(0, TT.state.offset - TT.state.limit);
      TT.loadSamples().catch(function () {});
    });
    document.getElementById("page-next").addEventListener("click", function () {
      if (loading) return;
      TT.state.offset += TT.state.limit;
      TT.loadSamples().catch(function () {});
    });
  };

  /* 用接口元数据填充满筛选下拉框（类别/八档/来源/划分）。 */
  TT.fillFilterOptions = function (meta) {
    if (!meta) return;
    const selects = document.querySelectorAll("#sample-filters select[data-filter]");
    selects.forEach(function (select) {
      const key = select.dataset.filter;
      let options = null;
      if (key === "category") options = meta.categories;
      if (key === "label") options = meta.bands;
      if (key === "split") options = meta.splits;
      if (key === "source_group") options = Object.keys(meta.sources || {});
      if (!options) return;
      options.forEach(function (value) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = key === "source_group" ? (meta.sources[value] || value) : value;
        select.appendChild(option);
      });
    });
  };
})(window.TT);
