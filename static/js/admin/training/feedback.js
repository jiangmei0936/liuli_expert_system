/* 反馈核实视图：教师审判列表 + 详情核实（采纳/更正/排除/争议，乐观锁 expected_seq）。 */
(function (TT) {
  let requestToken = 0;
  let detailToken = 0;      // 单调序号：旧详情响应不得覆盖新打开的详情
  let currentDetailId = null; // 正在查看的反馈 ID：A 的保存完成不得重开 A 覆盖 B
  let loading = false;
  let listFailed = false;   // 上次加载失败：列表保持空白且筛选/翻页禁用
  const state = { state: "", deployment_id: "", offset: 0, limit: 40, total: 0 };
  const STATE_LABELS = {
    pending: "待核实", accepted: "已采纳", corrected: "已更正",
    excluded: "已排除", disputed: "有争议",
  };

  function verdictBadge(verdict) {
    if (verdict !== "agree" && verdict !== "disagree") return TT.badge("判定未知", "warn");
    return TT.badge(verdict === "agree" ? "认同" : "不认同", verdict === "agree" ? "ok" : "warn");
  }

  function stateBadge(value) {
    const kinds = {
      pending: "warn", accepted: "ok", corrected: "ok",
      excluded: "mut", disputed: "warn",
    };
    return TT.badge(STATE_LABELS[value] || "待核实", kinds[value] || "warn");
  }

  function aiLine(detail) {
    /* 未知模型来源也要如实展示教师当时看到的 AI 快照值，不能丢成“来源未知” */
    const snap = detail.snapshot || {};
    const total = detail.prediction_score != null ? detail.prediction_score : snap.ai_score_total;
    const label = detail.prediction_label || snap.ai_score_label || "—";
    // 点分缺失时仍展示已知八档，绝不虚构中间值
    const score = total == null ? label : total + " / " + label;
    const model = detail.model_id
      ? detail.model_id + "@" + TT.fmtSha(detail.model_version || "")
      : "来源未知";
    return score + "（" + model + "）";
  }

  function closeDetail() {
    detailToken++;            // 旧详情响应与保存回调全部作废
    currentDetailId = null;
    document.getElementById("feedback-detail").classList.add("hidden");
    document.querySelectorAll("#feedback-list .item.active").forEach(function (n) {
      n.classList.remove("active");
    });
  }

  /* 离开反馈视图：筛选/翻页/切走的迟到详情不得重开 */
  TT.leaveFeedback = function () {
    requestToken++;
    closeDetail();
  };

  function listItem(row) {
    const item = TT.el("div", "item clickable");
    if (row.id === currentDetailId) item.classList.add("active");
    const model = row.model_id ? row.model_id + "@" + TT.fmtSha(row.model_version) : "来源未知";
    item.appendChild(TT.el("b", null, "#" + row.seq + " · " + (row.username || row.user_id || "—")));
    const line = TT.el("span");
    const verdict = (row.snapshot || {}).score_verdict;
    line.innerHTML = verdictBadge(verdict) + " " + stateBadge(row.state) +
      " " + TT.escape(model);
    item.appendChild(line);
    item.appendChild(TT.el("span", null,
      (row.review_category || "—") + " · " + TT.fmtTime(row.created_at)));
    item.addEventListener("click", function () { openFeedback(row.id); });
    return item;
  }

  function kv(rows) {
    const dl = TT.el("dl", "kv");
    rows.forEach(function (row) {
      dl.appendChild(TT.el("dt", null, row[0]));
      dl.appendChild(TT.el("dd", null, row[1] == null || row[1] === "" ? "—" : String(row[1])));
    });
    return dl;
  }

  function teacherRevisions(detail) {
    /* 教师审判的全部修订历史（含快照），管理员能看到自己审的是哪一版 */
    const box = TT.el("div");
    box.appendChild(TT.el("h3", null, "教师审判历史"));
    (detail.revisions || []).forEach(function (record) {
      const snap = record.snapshot || {};
      const item = TT.el("div", "hist-item");
      item.appendChild(TT.el("div", "rev",
        "#" + record.seq + " · " + (snap.score_verdict === "agree" ? "认同" : "不认同") +
        (snap.ai_score_total != null ? " · AI " + snap.ai_score_total : "") +
        (record.id === detail.id ? " · 当前" : "")));
      item.appendChild(TT.el("div", "why",
        TT.fmtTime(record.created_at) +
        (snap.score_label_fixed ? " · 修正档 " + snap.score_label_fixed : "") +
        (snap.score_value_fixed != null ? " · " + snap.score_value_fixed + " 分" : "")));
      box.appendChild(item);
    });
    if (!(detail.revisions || []).length) {
      box.appendChild(TT.el("div", "status-line", "暂无审判修订"));
    }
    return box;
  }

  function adjudicationsBox(detail) {
    const box = TT.el("div");
    box.appendChild(TT.el("h3", null, "核实历史"));
    (detail.adjudications || []).forEach(function (record) {
      const item = TT.el("div", "hist-item");
      item.appendChild(TT.el("div", "rev",
        (STATE_LABELS[record.state] || record.state) +
        (record.label ? " · " + record.label : "") +
        (record.point_score != null ? " · " + record.point_score + " 分" : "")));
      item.appendChild(TT.el("div", "why",
        TT.fmtTime(record.created_at) + " · " + (record.actor_id || "—") + " · " + (record.reason || "—")));
      box.appendChild(item);
    });
    if (!(detail.adjudications || []).length) {
      box.appendChild(TT.el("div", "status-line", "暂无核实记录"));
    }
    return box;
  }

  function adjudicateForm(detail) {
    const form = TT.el("form");
    const meta = TT.state.meta || {};
    const options = function (values) {
      return values.map(function (value) {
        return '<option value="' + TT.escape(value) + '">' + TT.escape(value) + "</option>";
      }).join("");
    };
    form.innerHTML =
      '<h3>核实结论</h3>' +
      '<div class="row"><label>结论</label><select name="state">' +
      '<option value="accepted">采纳教师提案</option>' +
      '<option value="corrected">更正后采纳</option>' +
      '<option value="excluded">排除</option>' +
      '<option value="disputed">存争议</option></select></div>' +
      '<div class="row"><label>画种（更正时必填，可明确未分类）</label><select name="category">' +
      '<option value="">沿用提案</option>' + options(meta.categories || []) + "</select></div>" +
      '<div class="row"><label>八档（更正时必填）</label><select name="label">' +
      '<option value="">沿用提案</option>' + options(meta.bands || []) + "</select></div>" +
      '<div class="row"><label>真实点分（可选，0-100；仅真实核实分数，不编造）</label>' +
      '<input name="point_score" type="number" min="0" max="100" step="0.01"></div>' +
      '<div class="row"><label>核实原因（必填，≤1000 字）</label>' +
      '<textarea name="reason" maxlength="1000" required></textarea></div>' +
      '<button type="submit" class="primary">提交核实</button><div class="form-msg"></div>';
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      const msg = form.querySelector(".form-msg");
      const submit = form.querySelector('button[type="submit"]');
      const raw = form.elements.namedItem("point_score").value.trim();
      msg.className = "form-msg";
      msg.textContent = "";
      submit.disabled = true;
      try {
        await TT.api("/api/admin/training/feedback/" + encodeURIComponent(detail.id) + "/adjudicate", {
          method: "POST",
          body: JSON.stringify({
            expected_seq: detail.seq,
            state: form.elements.namedItem("state").value,
            category: form.elements.namedItem("category").value || null,
            label: form.elements.namedItem("label").value || null,
            point_score: raw === "" ? null : Number(raw),
            reason: form.elements.namedItem("reason").value,
          }),
        });
        TT.toast("核实已记录");
        // 只有仍在看同一条详情时才重开：A 的迟来完成不得顶掉正在看的 B
        if (currentDetailId === detail.id) openFeedback(detail.id);
        TT.loadFeedback().catch(function () {});
        // 核实会改变未收录标注口径：刷新选样页的增量读数
        if (TT.refreshSelectionChanges) TT.refreshSelectionChanges().catch(function () {});
      } catch (error) {
        msg.className = "form-msg error";
        msg.textContent = (error.status === 409 ? "记录已变化，请重新打开：" : "提交失败：") + error.message;
      } finally {
        submit.disabled = false;
      }
    });
    return form;
  }

  async function openFeedback(id) {
    const token = ++detailToken;
    currentDetailId = id;
    const panel = document.getElementById("feedback-detail");
    panel.classList.remove("hidden");
    panel.textContent = "加载中…";
    try {
      const data = await TT.api("/api/admin/training/feedback/" + encodeURIComponent(id));
      if (token !== detailToken) return; // 已打开更新的详情
      const detail = data.feedback;
      panel.textContent = "";
      const head = TT.el("div", "item-head");
      head.appendChild(TT.el("h2", null, "反馈核实"));
      const back = TT.el("button", "ghost", "返回列表");
      back.type = "button";
      back.addEventListener("click", closeDetail);
      head.appendChild(back);
      panel.appendChild(head);
      if (!detail.is_latest) {
        const warn = TT.el("div", "empty",
          "该审判已有更新的教师修订，本条为历史记录，仅供查看，不能核实。");
        warn.style.marginBottom = "12px";
        panel.appendChild(warn);
      }
      const link = TT.el("a", null, "查看原图");
      link.href = "/api/admin/training/feedback/" + encodeURIComponent(id) + "/image";
      link.target = "_blank";
      link.rel = "noopener";
      link.style.display = "inline-block";
      link.style.marginBottom = "8px";
      const img = TT.el("img", "full");
      img.loading = "lazy";
      img.alt = "";
      img.addEventListener("error", function () {
        img.replaceWith(TT.el("div", "empty", "原图加载失败，可点上方链接重试。"));
      });
      // 核实要看清原图质量：详情用完整图（受控接口仍限速），缩略图仅列表用
      img.src = "/api/admin/training/feedback/" + encodeURIComponent(id) + "/image";
      panel.appendChild(link);
      panel.appendChild(img);
      const snap = detail.snapshot || {};
      const proposal = detail.proposal || {};
      // 画种来源：提交时快照 vs 历史回填时的当前值，必须如实区分
      const categoryOrigin = detail.review_category_origin === "review_time"
        ? "提交时快照" : "历史回填时当前值";
      panel.appendChild(kv([
        ["AI 预测", aiLine(detail)],
        ["教师判定", (snap.score_verdict === "agree" ? "认同" : "不认同") +
          (snap.score_label_fixed ? " · 修正档 " + snap.score_label_fixed : "") +
          (snap.score_value_fixed != null ? " · " + snap.score_value_fixed + " 分" : "") +
          (snap.score_reason ? " · " + snap.score_reason : "")],
        ["教师提案", (proposal.category || "—") + " / " + (proposal.label || "—") +
          " · " + (proposal.label_type || "—") + " · 权重 " + (proposal.weight == null ? "—" : proposal.weight)],
        ["画种（" + categoryOrigin + "）", detail.review_category || "—"],
        ["审判人", detail.username || detail.user_id || "—"],
        ["当前状态", STATE_LABELS[detail.state] || "待核实"],
        ["部署归属", detail.deployment_id || "来源未知（不计入当前指标）"],
      ]));
      // 旧预测是回填重建的：快照没记录教师当时看到的预测版本，档位需独立核对
      if (detail.prediction_id &&
          detail.prediction_source_type !== "direct_inference") {
        panel.appendChild(TT.el("div", "status-line",
          "该记录由历史卡片重建预测快照，未记录教师当时看到的预测版本：请独立核对 AI 档位再核实。"));
      }
      panel.appendChild(teacherRevisions(detail));
      panel.appendChild(adjudicationsBox(detail));
      if (detail.is_latest) {
        panel.appendChild(adjudicateForm(detail));
      }
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (error) {
      if (token !== detailToken) return;
      panel.textContent = "加载失败：" + error.message;
    }
  }

  function controlsOff() {
    return loading || listFailed;
  }

  function updatePager() {
    const page = Math.floor(state.offset / state.limit) + 1;
    const pages = Math.max(1, Math.ceil(state.total / state.limit));
    document.getElementById("fb-page-info").textContent =
      "第 " + page + " / " + pages + " 页 · 共 " + state.total + " 条";
    document.getElementById("fb-prev").disabled = controlsOff() || state.offset <= 0;
    document.getElementById("fb-next").disabled =
      controlsOff() || state.offset + state.limit >= state.total;
  }

  function syncControls() {
    // 加载中/失败后：筛选条件与翻页都禁用，旧行已清空不可误点
    const off = controlsOff();
    ["fb-state", "fb-deployment", "fb-apply"].forEach(function (id) {
      document.getElementById(id).disabled = off;
    });
    updatePager();
  }

  TT.loadFeedback = async function () {
    const token = ++requestToken;
    const status = document.getElementById("feedback-status");
    const list = document.getElementById("feedback-list");
    // 旧行立即清空：新筛选/翻页响应到达前不得再点开与新列表不一致的旧反馈
    list.textContent = "";
    loading = true;
    listFailed = false;
    status.textContent = "加载中…";
    syncControls();
    const params = new URLSearchParams();
    if (state.state) params.set("state", state.state);
    if (state.deployment_id) params.set("deployment_id", state.deployment_id);
    params.set("offset", String(state.offset));
    params.set("limit", String(state.limit));
    try {
      const data = await TT.api("/api/admin/training/feedback?" + params.toString());
      if (token !== requestToken) return;
      state.total = data.total || 0;
      (data.items || []).forEach(function (row) { list.appendChild(listItem(row)); });
      status.textContent = (data.items || []).length ? "" : "当前筛选没有反馈记录。";
    } catch (error) {
      if (token !== requestToken) return;
      listFailed = true;
      TT.retryLine(status, "反馈列表加载失败：" + error.message, function () {
        TT.loadFeedback().catch(function () {});
      });
    } finally {
      if (token === requestToken) {
        loading = false;
        syncControls();
      }
    }
  };

  TT.initFeedback = function () {
    TT.api("/api/admin/training/deployments").then(function (data) {
      const select = document.getElementById("fb-deployment");
      (data.history || []).forEach(function (deployment) {
        const option = document.createElement("option");
        option.value = deployment.id;
        option.textContent = (deployment.model_id || "—") + " · " + TT.fmtTime(deployment.activated_at);
        select.appendChild(option);
      });
      const unknown = document.createElement("option");
      unknown.value = "unknown";
      unknown.textContent = "来源未知";
      select.appendChild(unknown);
    }).catch(function () {});
    document.getElementById("fb-apply").addEventListener("click", function () {
      closeDetail(); // 新筛选不得与旧反馈表单并存
      state.state = document.getElementById("fb-state").value;
      state.deployment_id = document.getElementById("fb-deployment").value;
      state.offset = 0;
      TT.loadFeedback();
    });
    document.getElementById("fb-prev").addEventListener("click", function () {
      closeDetail();
      state.offset = Math.max(0, state.offset - state.limit);
      TT.loadFeedback();
    });
    document.getElementById("fb-next").addEventListener("click", function () {
      closeDetail();
      state.offset += state.limit;
      TT.loadFeedback();
    });
  };
})(window.TT);
