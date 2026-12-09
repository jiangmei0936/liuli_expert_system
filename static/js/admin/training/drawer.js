/* 样本抽屉：原图、元数据、标注修订历史、版本归属、纠错表单（乐观锁 revision）。 */
(function (TT) {
  let current = null;
  let drawerToken = 0; // 单调请求序号：晚到的旧响应不能覆盖新打开的抽屉

  function kv(rows) {
    const dl = TT.el("dl", "kv");
    rows.forEach(function (row) {
      dl.appendChild(TT.el("dt", null, row[0]));
      dl.appendChild(TT.el("dd", null, row[1] == null || row[1] === "" ? "—" : String(row[1])));
    });
    return dl;
  }

  function historyList(history) {
    const box = TT.el("div");
    box.appendChild(TT.el("h3", null, "标注修订历史"));
    (history || []).forEach(function (record) {
      const item = TT.el("div", "hist-item");
      item.appendChild(TT.el("div", "rev",
        "r" + record.revision + " · " + (record.category || "—") + " / " + (record.label || "—") +
        " · " + (TT.QUALITY_LABELS[record.quality_status] || record.quality_status || "—")));
      const who = TT.el("div", "why", TT.fmtTime(record.created_at) + " · " + (record.created_by || "—") +
        (record.point_score != null ? " · 点分 " + record.point_score : ""));
      item.appendChild(who);
      item.appendChild(TT.el("div", "why", "原因：" + (record.reason || "—")));
      box.appendChild(item);
    });
    if (!(history || []).length) box.appendChild(TT.el("div", "status-line", "暂无修订记录"));
    return box;
  }

  function versionList(versions) {
    const box = TT.el("div");
    box.appendChild(TT.el("h3", null, "所属数据版本"));
    (versions || []).forEach(function (version) {
      const item = TT.el("div", "hist-item");
      item.appendChild(TT.el("div", "rev", (version.name || version.id) + " · " + (version.split || "—")));
      item.appendChild(TT.el("div", "why", "标注 " + TT.fmtSha(version.annotation_id)));
      box.appendChild(item);
    });
    if (!(versions || []).length) box.appendChild(TT.el("div", "status-line", "尚未进入任何数据集版本"));
    return box;
  }

  function editForm(sample, token) {
    const meta = TT.state.meta || {};
    const form = TT.el("form");
    form.innerHTML =
      '<h3>纠正标注</h3>' +
      '<div class="row"><label>类别</label><select name="category">' +
      (meta.categories || []).map(function (c) {
        return '<option value="' + TT.escape(c) + '"' + (c === sample.category ? " selected" : "") + ">" + TT.escape(c) + "</option>";
      }).join("") + "</select></div>" +
      '<div class="row"><label>八档标签</label><select name="label">' +
      (meta.bands || []).map(function (b) {
        return '<option value="' + TT.escape(b) + '"' + (b === sample.label ? " selected" : "") + ">" + TT.escape(b) + "</option>";
      }).join("") + "</select></div>" +
      '<div class="row"><label>真实点分（可选，需落在所选档内）</label>' +
      '<input name="point_score" type="number" min="0" max="100" step="0.01" placeholder="留空表示不填点分"></div>' +
      '<div class="row"><label>质量状态</label><select name="quality_status">' +
      (meta.quality_statuses || ["valid", "unclassified", "invalid", "disputed", "excluded"]).map(function (s) {
        return '<option value="' + s + '"' + (s === sample.quality_status ? " selected" : "") + ">" +
          TT.escape(TT.QUALITY_LABELS[s] || s) + "</option>";
      }).join("") + "</select></div>" +
      '<div class="row"><label>修订原因（必填，≤1000 字）</label><textarea name="reason" maxlength="1000" required></textarea></div>' +
      '<button type="submit" class="primary">保存新修订</button><div class="form-msg"></div>';

    // 已有真实点分必须回填，否则只改类别会把点分悄悄丢掉。
    if (sample.point_score !== null && sample.point_score !== undefined) {
      form.elements.namedItem("point_score").value = sample.point_score;
    }

    // 只从未分类改到已知类别时把质量自动归到有效；
    // invalid/disputed/excluded 是人工结论，不替管理员抹掉。
    form.elements.namedItem("category").addEventListener("change", function (event) {
      const quality = form.elements.namedItem("quality_status");
      if (quality.value === "unclassified" && event.target.value !== "未分类") {
        quality.value = "valid";
      }
    });

    let saving = false;
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      if (saving) return;
      saving = true;
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      const msg = form.querySelector(".form-msg");
      msg.className = "form-msg";
      const raw = form.elements.namedItem("point_score").value.trim();
      const body = {
        expected_annotation_id: sample.annotation_id,
        category: form.elements.namedItem("category").value,
        label: form.elements.namedItem("label").value,
        point_score: raw === "" ? null : Number(raw),
        quality_status: form.elements.namedItem("quality_status").value,
        reason: form.elements.namedItem("reason").value,
      };
      try {
        const data = await TT.api(
          "/api/admin/training/samples/" + encodeURIComponent(sample.id) + "/annotation",
          { method: "PUT", body: JSON.stringify(body) },
        );
        if (token !== drawerToken) return; // 抽屉已换样本：丢弃这条晚到的旧响应
        current = data.sample;
        TT.toast("修订已保存");
        TT.loadSamples();
        TT.loadOverview().catch(function (error) { TT.toast("概览刷新失败：" + error.message); });
        render(data.sample);
      } catch (error) {
        if (token !== drawerToken) return;
        msg.classList.add("error");
        msg.textContent = error.status === 409 ? "标注已被他人修改，请关闭抽屉重新打开。" : ("保存失败：" + error.message);
      } finally {
        saving = false;
        if (token === drawerToken) submit.disabled = false;
      }
    });
    return form;
  }

  function render(sample) {
    const box = document.getElementById("drawer-content");
    box.textContent = "";
    box.appendChild(TT.el("h3", null, "样本 " + sample.id));
    const img = TT.el("img", "full");
    img.loading = "lazy";
    img.alt = "";
    img.src = "/api/admin/training/samples/" + encodeURIComponent(sample.id) + "/image";
    box.appendChild(img);
    const sourceNames = (TT.state.meta && TT.state.meta.sources) || {};
    const raw = sample.raw || {};
    box.appendChild(kv([
      ["文件名", sample.original_name],
      ["类别 / 原始类别", (sample.category || "—") + " / " + (sample.category_raw || "—")],
      ["八档标签", sample.label],
      ["真实点分", sample.point_score],
      ["原始 score（未核实点分）", raw.score],
      ["标签类型", sample.label_type],
      ["来源", sourceNames[sample.source_group] || sample.source_group],
      ["原始划分", sample.initial_split],
      ["质量状态", TT.QUALITY_LABELS[sample.quality_status] || sample.quality_status],
      ["审核状态", sample.approval_status],
      ["可训练", sample.eligible ? "是" : "否"],
      ["权重", sample.weight],
      ["资产 SHA256", TT.fmtSha(sample.asset_sha256)],
    ]));
    box.appendChild(historyList(sample.history));
    box.appendChild(versionList(sample.versions));
    box.appendChild(editForm(sample, drawerToken));
  }

  let opener = null; // 焦点归还目标：打开前的活动元素
  let scrollLocked = false; // 抽屉自己持有的滚动锁：关闭只释放自己那份

  TT.openSample = async function (sampleId) {
    const token = ++drawerToken;
    const drawer = document.getElementById("drawer");
    if (!drawer.open) {
      opener = document.activeElement;
      drawer.showModal();            // 原生模态：顶层渲染、Esc、背景不可交互
      TT.lockScroll();               // 计数滚动锁：与确认弹层可叠加
      scrollLocked = true;
      document.getElementById("drawer-close").focus();
    }
    const box = document.getElementById("drawer-content");
    box.textContent = "加载中…";
    try {
      const data = await TT.api("/api/admin/training/samples/" + encodeURIComponent(sampleId));
      if (token !== drawerToken) return; // 已打开另一个样本或抽屉已关闭
      current = data.sample;
      render(current);
    } catch (error) {
      if (token !== drawerToken) return;
      box.textContent = "加载失败：" + error.message;
    }
  };

  TT.closeDrawer = function () {
    drawerToken += 1; // 作废在途请求，晚到的响应不再渲染
    const drawer = document.getElementById("drawer");
    if (drawer.open) drawer.close();
    if (scrollLocked) { TT.unlockScroll(); scrollLocked = false; } // 只释放自己的锁
    current = null;
    if (opener && opener.focus) opener.focus();
    opener = null;
  };

  TT.initDrawer = function () {
    const drawer = document.getElementById("drawer");
    document.getElementById("drawer-close").addEventListener("click", TT.closeDrawer);
    // 点击 dialog 元素本身（背板）= 关闭；dialog 内部点击不冒泡到此分支
    drawer.addEventListener("click", function (event) {
      if (event.target === drawer) TT.closeDrawer();
    });
    // 原生 dialog 的 Esc 触发 cancel 事件，统一走 closeDrawer 作废令牌并归还焦点
    drawer.addEventListener("cancel", function (event) {
      event.preventDefault();
      TT.closeDrawer();
    });
  };
})(window.TT);
