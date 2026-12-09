/* 版本发布选择流：勾选样本（跨页 Set 记忆）、参照版本增量、预览分布、冻结发布。
   预览新鲜度用 previewVersion 记录：集合一变旧预览立即隐藏，确认发布只认最新预览。 */
(function (TT) {
  const picked = new Set();
  let selecting = false;
  let publishing = false;
  let selectionToken = 0; // 单调序号：集合变化后在途的全选/预览响应一律作废
  let previewVersion = -1; // 当前展示的预览对应的 selectionToken；集合变化后重置为 -1
  let previewDuplicates = 0; // 最新预览报告的重复图片组数：未取舍前禁止发布
  let changesToken = 0;   // 单调序号：参照版本切换后旧增量响应不得回填
  let referenceId = null; // 发布时作为 parent_id 的参照版本
  let unseenIds = [];     // 参照版本后新增的可训练标注，由服务端给出

  function byId(id) { return document.getElementById(id); }

  function counter() {
    const count = picked.size;
    byId("selection-count").textContent = "已选 " + count + " 条（跨页保留）";
    const pubCount = byId("pub-count");
    if (pubCount) pubCount.textContent = String(count);
    // 0 选禁用预览/发布，原因写在计数文案里（不只靠 title）；发布中保持锁定
    byId("sel-preview").disabled = count === 0 || publishing;
    byId("btn-publish-open").disabled = count === 0 || publishing;
  }

  function syncChecks() {
    document.querySelectorAll("#sample-grid .pick-check").forEach(function (box) {
      box.checked = picked.has(box.value);
    });
  }
  TT.syncChecks = syncChecks;

  /* 网格加载/失败/发布冻结后，批量圈选按钮按当前资格刷新（samples.js 调用）。 */
  TT.syncSelectionEligibility = function () {
    const off = publishing || samplesOff();
    const page = byId("sel-page");
    const all = byId("sel-all");
    const unseen = byId("sel-unseen");
    if (page) page.disabled = off;
    if (all) all.disabled = off;
    if (unseen) unseen.disabled = off || !unseenIds.length;
  };

  /* 集合或筛选变化：作废在途响应、隐藏并清空旧预览、禁止带陈旧摘要发布。 */
  function markStale() {
    selectionToken++;
    previewVersion = -1;
    previewDuplicates = 0;
    const panel = byId("selection-preview");
    panel.classList.add("hidden");
    panel.textContent = "";
    const stale = byId("pub-preview-stale");
    if (stale && !byId("publish-panel").classList.contains("hidden")) {
      stale.classList.remove("hidden");
    }
    syncPublishState();
  }

  /* 样本筛选变化时调用：旧筛选的全选/预览响应一律作废，已选集合保留。 */
  TT.invalidateSelection = function () {
    markStale();
  };

  function currentFilters() {
    const filters = {};
    Object.keys(TT.state.filters).forEach(function (key) {
      const value = TT.state.filters[key];
      if (value !== "" && value != null) filters[key] = value;
    });
    return filters;
  }

  function setSelecting(on) {
    selecting = on;
    document.body.classList.toggle("selecting", selecting);
    byId("selection-bar").classList.toggle("selecting", selecting);
    byId("btn-select-mode").textContent = selecting ? "退出选样（保留已选）" : "进入选样";
    if (!selecting) {
      // 退出仅回到浏览模式：已选集合与参照版本保留，可再次进入继续
      byId("selection-preview").classList.add("hidden");
      byId("publish-panel").classList.add("hidden");
      previewVersion = -1;
    }
  }

  function syncPublishState() {
    /* 确认发布门槛：预览必须是当前集合的最新响应、集合非空、无重复组、未在发布中。 */
    const fresh = previewVersion === selectionToken;
    const ok = fresh && picked.size > 0 && previewDuplicates === 0 && !publishing;
    byId("btn-publish").disabled = !ok;
  }

  function samplesOff() {
    // 样本网格 loading/错误态：批量圈选按钮随之禁用（由 samples.js 暴露）
    return TT.samplesUnavailable ? TT.samplesUnavailable() : false;
  }

  /* 发布期间冻结的不只是集合：发布字段、参照、筛选、翻页全部锁住；
     恢复时按各自资格还原（0 选/0 未收录/网格不可用时保持禁用）。 */
  function setPublishEditing(enabled) {
    publishing = !enabled;
    ["sel-clear", "sel-reference", "btn-select-mode", "btn-publish-cancel",
     "pub-name", "pub-mode", "pub-train", "pub-val", "pub-test",
     "pub-seed", "pub-protect"]
      .forEach(function (id) {
        const node = byId(id);
        if (node) node.disabled = !enabled;
      });
    // 各自资格恢复：批量圈选还要服从网格 loading/错误态；未收录按钮服从数据
    ["sel-page", "sel-all"].forEach(function (id) {
      const node = byId(id);
      if (node) node.disabled = !enabled || samplesOff();
    });
    const unseen = byId("sel-unseen");
    if (unseen) unseen.disabled = !enabled || !unseenIds.length;
    // 筛选表单与翻页同样冻结：发布期间不允许改变已提交快照的上下文
    if (TT.lockSampleControls) TT.lockSampleControls(publishing);
    // 遍历全部勾选框（含当前已禁用的）：只有发布中或不可训练才禁用，
    // 否则此前发布周期禁用的复选框永远无法恢复
    document.querySelectorAll("#sample-grid .pick-check").forEach(function (box) {
      box.disabled = publishing || box.dataset.ineligible === "1";
    });
    // 发布期间重复图取舍按钮也锁住，避免冻结快照与集合不一致
    document.querySelectorAll("#selection-preview .dup-item button").forEach(function (button) {
      button.disabled = !enabled;
    });
    syncPublishState();
    counter();
  }

  /* 每张样本卡旁边挂一个勾选框（由 samples.js 在按钮外调用）。 */
  TT.bindPick = function (sample) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.className = "pick-check";
    box.value = sample.id;
    // 不可训练样本不可勾选：服务端仍然会硬性 400，这里先挡住误选
    box.disabled = !sample.eligible || publishing;
    if (!sample.eligible) box.dataset.ineligible = "1";
    box.checked = picked.has(sample.id);
    box.title = sample.eligible ? "选择该样本" : "不可训练样本不能进入数据版本";
    box.addEventListener("click", function (event) { event.stopPropagation(); });
    box.addEventListener("change", function () {
      if (box.checked) picked.add(sample.id);
      else picked.delete(sample.id);
      markStale(); // 集合已变：作废在途预览并隐藏旧预览
      counter();
    });
    return box;
  };

  function orderedEntries(distribution, order) {
    const dist = distribution || {};
    const keys = order || Object.keys(dist);
    return keys.map(function (key) { return { label: key, value: dist[key] || 0 }; });
  }

  const ORIGIN_NAMES = { baseline: "初始清单", feedback: "平台反馈" };

  function duplicatesPanel(result) {
    /* 同一图片有多份候选标注：管理员明确选择保留哪份，绝不替用户挑真值 */
    const groups = result.duplicates || [];
    if (!groups.length) return null;
    const box = TT.el("div", "preview-col");
    box.style.gridColumn = "1 / -1";
    box.appendChild(TT.el("h3", null, "重复图片警告（同一图片多份标注，发布前必须取舍）"));
    groups.forEach(function (group) {
      const line = TT.el("div", "dup-group");
      line.appendChild(TT.el("div", "status-line",
        "图片 " + TT.fmtSha(group.asset_sha256 || "") + "：" + group.samples.length + " 份标注候选"));
      (group.samples || []).forEach(function (sample) {
        const item = TT.el("div", "dup-item");
        item.appendChild(TT.el("span", null,
          sample.id + " · " + (ORIGIN_NAMES[sample.origin] || sample.origin || "—") +
          " · " + (sample.category || "—") + " / " + (sample.label || "—")));
        const keep = TT.el("button", "ghost", "保留这份标注");
        keep.type = "button";
        keep.addEventListener("click", async function () {
          // 明确取舍：从已选集合剔除同图其他候选，再按新集合重预览
          markStale();
          (group.samples || []).forEach(function (other) {
            if (other.id !== sample.id) picked.delete(other.id);
          });
          picked.add(sample.id);
          counter();
          syncChecks();
          await previewSelection(keep);
        });
        item.appendChild(keep);
        line.appendChild(item);
      });
      box.appendChild(line);
    });
    return box;
  }

  function renderPreview(result) {
    const panel = byId("selection-preview");
    panel.classList.remove("hidden");
    panel.textContent = "";
    panel.appendChild(TT.el("h2", null, "选中集分布预览"));
    const summary = result.summary || {};
    panel.appendChild(TT.el("div", "status-line",
      "共 " + (result.sample_ids || []).length + " 条 · 去重 " + (summary.unique_images || 0) +
      " 图 · 可训练 " + (summary.eligible || 0)));
    const bands = (TT.state.meta && TT.state.meta.bands) || null;
    const row = TT.el("div", "preview-row");
    [["类别", summary.category, null], ["八档", summary.label, bands],
     ["原始划分（非本次目标划分）", summary.split, null], ["来源", summary.source_group, null]]
      .forEach(function (part) {
        const box = TT.el("div", "preview-col");
        box.appendChild(TT.el("h3", null, part[0]));
        const bars = TT.el("div", "bars");
        TT.barChart(bars, orderedEntries(part[1], part[2]));
        box.appendChild(bars);
        row.appendChild(box);
      });
    panel.appendChild(row);
    const dup = duplicatesPanel(result);
    if (dup) panel.appendChild(dup);
  }

  async function loadChanges() {
    /* 参照版本增量读数：只展示领域接口给出的口径，不自动训练 */
    const token = ++changesToken;
    const requested = referenceId; // 冻结请求时的参照：晚到响应不得篡改已切换的版本
    const info = byId("changes-info");
    const pick = byId("sel-unseen");
    const why = byId("sel-unseen-why");
    const params = requested ? "?reference_id=" + encodeURIComponent(requested) : "";
    info.textContent = "参照版本增量统计加载中…";
    pick.classList.remove("hidden");
    pick.disabled = true;
    why.textContent = "";
    unseenIds = [];
    try {
      const data = await TT.api("/api/admin/training/selection/changes" + params);
      if (token !== changesToken) return; // 期间参照已切换，旧响应作废
      const ref = data.reference || {};
      referenceId = ref.id || referenceId; // 服务端决定默认参照（在线版本或 B0）
      const select = byId("sel-reference");
      if (select.value !== referenceId) select.value = referenceId;
      const counts = data.counts || {};
      info.textContent = "";
      info.appendChild(TT.el("div", "status-line", data.notice || ""));
      info.appendChild(TT.el("div", "status-line",
        "参照 " + (ref.name || ref.id || "—") + "：" +
        "新增图片 " + (counts.new_images || 0) +
        " · 未收录可训练标注 " + (counts.unseen_eligible_annotations || 0) +
        " · 旧图新标注 " + (counts.changed_existing_images || 0) +
        " · 待核实 " + (counts.pending_feedback || 0) +
        " · 有争议 " + (counts.disputed_feedback || 0) +
        " · 参照版本后采集/回填的反馈修订 " + (counts.new_feedback_revisions || 0)));
      unseenIds = data.new_eligible_sample_ids || [];
      if (unseenIds.length) {
        pick.textContent = "选择未收录可训练标注（" + unseenIds.length + " 条）";
        pick.disabled = publishing;
      } else {
        pick.textContent = "选择未收录可训练标注";
        pick.disabled = true;
        why.textContent = "相对参照版本没有新的可训练标注";
      }
    } catch (error) {
      if (token !== changesToken) return;
      info.textContent = error.status === 404
        ? "参照版本不可用：" + error.message
        : "增量统计加载失败：" + error.message;
      pick.disabled = true;
      why.textContent = "增量数据不可用";
    }
  }

  /* 增量口径属于 API 数据：核实、进入样本库、发布后都要重新拉取，不能本地算 */
  TT.refreshSelectionChanges = function () {
    return loadChanges();
  };

  async function loadReferences() {
    const select = byId("sel-reference");
    const keep = referenceId; // 刷新后保留用户已选参照，不重复追加选项
    select.textContent = "";
    try {
      const data = await TT.api("/api/admin/training/datasets");
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "自动参照（在线版本或 B0）";
      select.appendChild(placeholder);
      (data.items || []).forEach(function (dataset) {
        const option = document.createElement("option");
        option.value = dataset.id;
        option.textContent = (dataset.name || dataset.id) + "（" + dataset.id + "）";
        select.appendChild(option);
      });
      select.value = keep || "";
    } catch (error) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "版本列表不可用";
      select.appendChild(option);
    }
    await loadChanges();
  }

  async function publish() {
    const msg = byId("publish-msg");
    msg.className = "form-msg";
    msg.textContent = "";
    const name = byId("pub-name").value.trim();
    if (!name) { msg.textContent = "请填写版本名称"; return; }
    // 冻结本次提交的 ID 快照：发布期间新勾选的样本不受这次提交影响
    const ids = Array.from(picked);
    if (!ids.length) { msg.textContent = "已选集合为空"; return; }
    if (previewVersion !== selectionToken) {
      msg.textContent = "选择已变化，请先重新预览分布再发布";
      return;
    }
    const button = byId("btn-publish");
    const parent = referenceId || "B0"; // 发布期间冻结父版本：参照切换/晚到响应不得篡改
    selectionToken++; // 作废在途全选/预览，发布期间不许回填
    setPublishEditing(false);
    button.disabled = true;
    try {
      const data = await TT.api("/api/admin/training/datasets", {
        method: "POST",
        body: JSON.stringify({
          name: name,
          sample_ids: ids,
          mode: byId("pub-mode").value,
          ratios: {
            train: Number(byId("pub-train").value),
            val: Number(byId("pub-val").value),
            test: Number(byId("pub-test").value),
          },
          seed: Number(byId("pub-seed").value),
          protect_b0_test: byId("pub-protect").checked,
          parent_id: parent,
        }),
      });
      // 只移除本次提交的 ID：发布期间新勾选的样本保留
      ids.forEach(function (id) { picked.delete(id); });
      previewVersion = -1;
      byId("selection-preview").classList.add("hidden");
      counter();
      syncChecks();
      byId("publish-panel").classList.add("hidden");
      TT.toast("数据版本已冻结发布：" + ((data.dataset || {}).name || name));
      TT.loadDatasets().catch(function () {});
      TT.loadOverview().catch(function () {});
      // 新版本进参照下拉框（保留当前选择），增量口径随之刷新
      loadReferences().catch(function () {});
    } catch (error) {
      msg.className = "form-msg error";
      msg.textContent = error.status
        ? ((error.status === 409
          ? "选样期间标注或分组已变化，请重新预览后发布：" : "发布失败：") + error.message)
        : "请求无响应，可能已受理，请先刷新状态不要重复提交：" + error.message;
    } finally {
      button.disabled = false;
      setPublishEditing(true);
    }
  }

  async function selectAll(button) {
    const filters = currentFilters();
    if (filters.eligible === "false" || filters.eligible === false) {
      TT.toast("当前筛选为不可训练样本，不能加入数据版本");
      return;
    }
    filters.eligible = "true"; // 全选永远只圈定筛选内可训练样本
    const token = ++selectionToken;
    button.disabled = true;
    try {
      const data = await TT.api("/api/admin/training/selection/preview", {
        method: "POST",
        body: JSON.stringify({ filters: filters }),
      });
      if (token !== selectionToken) return; // 期间清空或改筛选，旧结果作废
      markStale(); // 集合即将合并变化：旧预览立即隐藏、确认发布立即禁用
      (data.sample_ids || []).forEach(function (id) { picked.add(id); });
      counter();
      syncChecks();
      // The filter result is only the newly matched subset. The displayed
      // summary must be fetched for the complete cross-filter selection.
      await previewSelection(button);
    } catch (error) {
      if (token === selectionToken) TT.toast("全选失败：" + error.message);
    } finally {
      // 按当前集合与发布锁状态恢复，不是按旧请求的按钮态硬解；
      // 网格 loading/错误态期间全选保持禁用
      counter();
      syncPublishState();
      button.disabled = publishing || samplesOff();
    }
  }

  async function previewSelection(button) {
    if (!picked.size) { TT.toast("先勾选样本"); return; }
    const ids = Array.from(picked);
    // 先作废并清空旧预览再发请求：慢响应期间不得显示"已选 N 但旧分布"
    markStale();
    const token = selectionToken;
    button.disabled = true;
    try {
      const data = await TT.api("/api/admin/training/selection/preview", {
        method: "POST",
        body: JSON.stringify({ sample_ids: ids }),
      });
      if (token !== selectionToken) return;
      previewDuplicates = (data.duplicates || []).length;
      renderPreview(data);
      // 只有响应仍对应最新集合时，预览才算新鲜可发布
      if (token === selectionToken) previewVersion = token;
      const stale = byId("pub-preview-stale");
      if (stale) stale.classList.add("hidden");
      syncPublishState();
    } catch (error) {
      if (token === selectionToken) TT.toast("预览失败：" + error.message);
    } finally {
      // 按当前集合与发布锁状态恢复：等预览期间清空后 0 选必须保持禁用。
      // counter() 必须最后执行：它会按 picked 为空重新禁用 sel-preview/btn-publish-open，
      // 不能先恢复按钮再被这里误启用
      button.disabled = publishing;
      counter();
      syncPublishState();
    }
  }

  TT.initSelection = function () {
    byId("btn-select-mode").addEventListener("click", function () {
      setSelecting(!selecting);
    });
    byId("sel-page").addEventListener("click", function () {
      // 本页全选只圈可训练样本：disabled 的不可训练卡不进入集合
      document.querySelectorAll("#sample-grid .pick-check:not(:disabled)").forEach(function (box) {
        picked.add(box.value);
      });
      markStale();
      counter();
      syncChecks();
    });
    byId("sel-all").addEventListener("click", function (event) {
      selectAll(event.target.closest("button"));
    });
    byId("sel-clear").addEventListener("click", function () {
      markStale(); // 作废任何在途全选/预览响应并隐藏旧预览
      picked.clear();
      counter();
      syncChecks();
    });
    byId("sel-preview").addEventListener("click", function (event) {
      previewSelection(event.target.closest("button"));
    });
    byId("sel-unseen").addEventListener("click", function () {
      if (!unseenIds.length) return;
      markStale();
      unseenIds.forEach(function (id) { picked.add(id); });
      counter();
      syncChecks();
      if (!selecting) setSelecting(true); // 有数据可入集合时自动进入选样模式
      TT.toast("已加入 " + unseenIds.length + " 条未收录可训练标注");
    });
    byId("sel-reference").addEventListener("change", function (event) {
      referenceId = event.target.value || null;
      changesToken++; // 旧参照的增量 ID 立即作废：上一版本的未收录集合不可混入
      unseenIds = [];
      loadChanges();
    });
    byId("btn-publish-open").addEventListener("click", function (event) {
      if (!picked.size) { TT.toast("先勾选样本"); return; }
      if (!selecting) setSelecting(true);
      byId("publish-panel").classList.remove("hidden");
      counter();
      // 打开发布面板先自动取一次当前完整集合的预览，再允许冻结
      previewSelection(event.target.closest("button"));
    });
    byId("btn-publish-cancel").addEventListener("click", function () {
      byId("publish-panel").classList.add("hidden");
      byId("pub-preview-stale").classList.add("hidden");
    });
    byId("pub-protect").addEventListener("change", function (event) {
      byId("pub-protect-warn").classList.toggle("hidden", event.target.checked);
    });
    byId("btn-publish").addEventListener("click", publish);
    counter();
    loadReferences();
  };
})(window.TT);
