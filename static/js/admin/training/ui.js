/* 公共交互层：实体级忙锁、内联消息、统一确认对话框（原生 <dialog>）。
   全部经 DOM/textContent 构建，不插 HTML、不引外部依赖。 */
(function (TT) {
  /* ---- 实体级忙锁：跨 rerender 仍然生效（按钮节点重绘后查 TT.busy.has） ---- */
  const busyKeys = new Set();
  TT.busy = {
    acquire(key) { if (busyKeys.has(key)) return false; busyKeys.add(key); return true; },
    release(key) { busyKeys.delete(key); },
    has(key) { return busyKeys.has(key); },
  };

  /* ---- 滚动锁计数：抽屉与确认弹层可叠加，全部释放才恢复 ---- */
  let scrollLocks = 0;
  TT.lockScroll = function () {
    scrollLocks += 1;
    document.body.style.overflow = "hidden";
  };
  TT.unlockScroll = function () {
    scrollLocks = Math.max(0, scrollLocks - 1);
    if (!scrollLocks) document.body.style.overflow = "";
  };

  /* ---- action dialog 统一管理：同时仅 1 个动作弹层；
     导航/popstate 时未提交的取消关闭，pending 的保持 busy 至完成后自动关 ---- */
  const actionDialogs = new Set();
  TT.closeActionDialogs = function () {
    actionDialogs.forEach(function (entry) {
      if (entry.pending()) entry.closeWhenDone = true; // 已提交的不能假装取消
      else entry.cancel();
    });
  };

  /* 按钮忙态：禁用 + 可见文案，原标签存 dataset 供恢复 */
  TT.setBusy = function (button, on, busyLabel) {
    if (!button) return;
    if (on) {
      if (button.dataset.idleLabel === undefined) button.dataset.idleLabel = button.textContent;
      button.disabled = true;
      if (busyLabel) button.textContent = busyLabel;
      button.classList.add("busy");
    } else {
      button.disabled = false;
      if (button.dataset.idleLabel !== undefined) {
        button.textContent = button.dataset.idleLabel;
        delete button.dataset.idleLabel;
      }
      button.classList.remove("busy");
    }
  };

  /* 内联消息：在指定容器渲染/替换一条可见消息（不传 host 则建独立节点） */
  TT.inlineMsg = function (host, text, kind) {
    let node = host;
    if (!(node instanceof Element) || !node.classList.contains("inline-msg")) {
      node = TT.el("div", "inline-msg");
    }
    node.className = "inline-msg" + (kind ? " " + kind : "");
    node.textContent = text || "";
    node.classList.toggle("hidden", !text);
    return node;
  };

  /* 失败行 + 手动重试入口：替代吞掉的 catch 与无声空白 */
  TT.retryLine = function (host, text, retry) {
    host.textContent = "";
    const line = TT.el("div", "status-line");
    line.appendChild(document.createTextNode(text + " "));
    const btn = TT.el("button", "ghost", "重试");
    btn.type = "button";
    btn.addEventListener("click", function () { retry(); });
    line.appendChild(btn);
    host.appendChild(line);
  };

  /* ---- 统一确认对话框 ----
     spec: { title, message, facts:[{label,value}], warnings:[], typedValue,
             typedLabel, confirmLabel, danger, onConfirm: async (typed)=>any }
     resolve(result) 确认并成功；resolve(undefined) 取消。pending 期间禁止取消。 */
  TT.confirmAction = function (spec) {
    TT.closeActionDialogs();   // 同时仅一个动作弹层
    return new Promise(function (resolve) {
      const entry = { pending: function () { return pending; },
                      cancel: function () { finish(undefined); },
                      closeWhenDone: false };
      actionDialogs.add(entry);
      const dialog = document.createElement("dialog");
      dialog.className = "confirm-dialog" + (spec.danger ? " danger" : "");
      const card = TT.el("div", "confirm-card");
      card.appendChild(TT.el("h3", null, spec.title || "确认操作"));
      if (spec.message) card.appendChild(TT.el("p", "confirm-msg", spec.message));
      (spec.facts || []).forEach(function (fact) {
        const row = TT.el("div", "confirm-fact");
        row.appendChild(TT.el("span", "cf-label", fact.label));
        row.appendChild(TT.el("span", "cf-value", String(fact.value == null ? "—" : fact.value)));
        card.appendChild(row);
      });
      (spec.warnings || []).forEach(function (w) {
        card.appendChild(TT.el("div", "warn-box", w));
      });
      let typed = null;
      if (spec.typedValue) {
        const label = TT.el("label", "confirm-typed");
        label.appendChild(TT.el("span", null,
          spec.typedLabel || ("输入 " + spec.typedValue + " 确认")));
        typed = document.createElement("input");
        typed.type = "text";
        typed.autocomplete = "off";
        typed.spellcheck = false;
        label.appendChild(typed);
        card.appendChild(label);
      }
      const err = TT.el("div", "inline-msg error hidden");
      card.appendChild(err);
      const row = TT.el("div", "btn-row confirm-actions");
      const cancel = TT.el("button", "ghost", "取消");
      cancel.type = "button";
      const ok = TT.el("button", spec.danger ? "danger" : "primary",
        spec.confirmLabel || "确认");
      ok.type = "button";
      row.appendChild(cancel);
      row.appendChild(ok);
      card.appendChild(row);
      dialog.appendChild(card);

      let pending = false;
      let settled = false;
      function finish(value) {
        if (settled) return;
        settled = true;
        actionDialogs.delete(entry);
        TT.unlockScroll();
        dialog.close();
        dialog.remove();
        resolve(value);
      }
      function syncConfirmState() {
        ok.disabled = pending || (spec.typedValue && typed.value !== spec.typedValue);
      }
      if (typed) {
        typed.addEventListener("input", syncConfirmState);
        syncConfirmState();
      }
      cancel.addEventListener("click", function () {
        if (!pending) finish(undefined);
      });
      // pending 期间禁用 Escape/backdrop：请求在途时不得假装取消
      dialog.addEventListener("cancel", function (event) {
        if (pending) { event.preventDefault(); return; }
        event.preventDefault();
        finish(undefined);
      });
      dialog.addEventListener("click", function (event) {
        if (event.target === dialog && !pending) finish(undefined);
      });
      ok.addEventListener("click", async function () {
        if (pending || ok.disabled) return;
        pending = true;
        TT.inlineMsg(err, "", "error");
        TT.setBusy(ok, true, "处理中…");
        cancel.disabled = true;
        try {
          const result = await spec.onConfirm(typed ? typed.value : undefined);
          finish(result === undefined ? true : result);
        } catch (error) {
          // 导航后完成的请求：静默关闭，不在新视图弹旧错误
          if (entry.closeWhenDone) { finish(undefined); return; }
          pending = false;
          cancel.disabled = false;
          TT.setBusy(ok, false);
          syncConfirmState();
          // 网络中断（无状态码）时不得假定失败：可能服务端已受理
          const text = error && error.status
            ? "操作被拒绝：" + error.message
            : "请求无响应，可能已受理，请先刷新状态不要重复提交：" +
              (error && error.message ? error.message : "");
          TT.inlineMsg(err, text, "error");
        }
      });
      document.body.appendChild(dialog);
      TT.lockScroll();
      dialog.showModal();
      (typed || cancel).focus();
    });
  };

  /* 只读提示弹层：用于"操作不可用"的可见原因（替代 alert）。 */
  TT.showNotice = function (title, lines) {
    TT.closeActionDialogs();
    const dialog = document.createElement("dialog");
    dialog.className = "confirm-dialog";
    const card = TT.el("div", "confirm-card");
    card.appendChild(TT.el("h3", null, title));
    (lines || []).forEach(function (line) {
      card.appendChild(TT.el("div", "warn-box", line));
    });
    const row = TT.el("div", "btn-row confirm-actions");
    const close = TT.el("button", "primary", "关闭");
    close.type = "button";
    row.appendChild(close);
    card.appendChild(row);
    dialog.appendChild(card);
    let settled = false;
    const entry = { pending: function () { return false; },
                    cancel: function () { done(); },
                    closeWhenDone: false };
    actionDialogs.add(entry);
    function done() {
      if (settled) return;
      settled = true;
      actionDialogs.delete(entry);
      TT.unlockScroll();
      dialog.close();
      dialog.remove();
    }
    close.addEventListener("click", done);
    dialog.addEventListener("cancel", function (event) { event.preventDefault(); done(); });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) done();
    });
    document.body.appendChild(dialog);
    TT.lockScroll();
    dialog.showModal();
    close.focus();
  };
})(window.TT);
