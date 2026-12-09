/* 视图导航与启动：URL ?view= 为单一事实源，deep-link/刷新/前进后退一致渲染。 */
(function (TT) {
  const VIEW_TITLES = {
    overview: ["控制台概览", "从反馈核实到模型档案的完整流程"],
    monitor: ["模型监控", "当前模型本次上线以来累计的教师不认同情况"],
    feedback: ["反馈核实", "核实教师审判，将高质量反馈纳入训练数据"],
    samples: ["样本库", "浏览、筛选并选择样本，冻结为可复现的数据版本"],
    datasets: ["数据版本", "不可变数据集：每个训练任务都绑定到具体版本"],
    jobs: ["训练任务", "手动提交与跟踪训练/评估任务，不会自动训练"],
    models: ["模型档案", "基线与产出模型：试评、发布、回滚与删除"],
  };
  const VIEWS = Object.keys(VIEW_TITLES);
  const LOADERS = {
    overview: function () { return TT.loadOverview(); },
    samples: function () { return TT.loadSamples(); },
    datasets: function () { return TT.loadDatasets(); },
    models: function () {
      /* 先取生命周期能力再渲染卡片：部署候选等动作依赖 controller 可达性，
         不可静默缓存旧状态冒充可达。 */
      return TT.loadLifecycle().then(function () { return TT.loadModels(); });
    },
    monitor: function () { return TT.loadMonitor(); },
    feedback: function () { return TT.loadFeedback(); },
    jobs: function () { return TT.loadJobs(); },
  };
  // 每次进入新视图都推进 epoch：旧视图的迟到错误/重绘不得污染新视图
  let viewEpoch = 0;

  function parseView() {
    const view = new URLSearchParams(window.location.search).get("view");
    return VIEWS.includes(view) ? view : "overview";
  }

  function applyChrome(view) {
    document.getElementById("page-title").textContent = VIEW_TITLES[view][0];
    document.getElementById("page-sub").textContent = VIEW_TITLES[view][1];
    document.querySelectorAll(".nav .nav-item[data-view]").forEach(function (btn) {
      const on = btn.dataset.view === view;
      btn.classList.toggle("active", on);
      if (on) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    // 同时刻只允许一个 panel 可见
    document.querySelectorAll("[data-panel]").forEach(function (panel) {
      const on = panel.dataset.panel === view;
      panel.classList.toggle("hidden", !on);
      panel.classList.toggle("active", on);
    });
    document.body.classList.remove("nav-open");
  }

  function leaveView(from) {
    if (from === "jobs" && TT.leaveJobs) TT.leaveJobs();
    if (from === "models" && TT.leaveLifecycle) TT.leaveLifecycle();
    if (from === "models" && TT.leaveModels) TT.leaveModels();
    if (from === "datasets" && TT.leaveDatasets) TT.leaveDatasets();
    if (from === "samples" && TT.leaveSamples) TT.leaveSamples();
    if (from === "feedback" && TT.leaveFeedback) TT.leaveFeedback();
    if (TT.closeDrawer) TT.closeDrawer();
    if (TT.closeActionDialogs) TT.closeActionDialogs(); // 未提交的动作弹层随导航取消
  }

  function viewError(text) {
    const box = document.getElementById("view-error");
    box.textContent = "";
    box.classList.toggle("hidden", !text);
    if (!text) return;
    box.appendChild(document.createTextNode(text + " "));
    const retry = TT.el("button", "ghost", "重试");
    retry.type = "button";
    retry.addEventListener("click", function () {
      TT.refreshCurrent().catch(function () {});
    });
    box.appendChild(retry);
  }

  function renderView(view) {
    const epoch = ++viewEpoch;
    TT.state.view = view;
    applyChrome(view);
    viewError("");
    const load = LOADERS[view]();
    return Promise.resolve(load).catch(function (error) {
      if (epoch !== viewEpoch) return;  // 过期视图错误不污染当前页
      viewError(VIEW_TITLES[view][0] + " 加载失败：" + error.message);
    });
  }

  /* 唯一导航入口：先离场清理，再同步 URL 与 chrome，最后加载。 */
  TT.navigate = function (view, options) {
    const opts = options || {};
    if (!VIEWS.includes(view)) return Promise.resolve();
    if (view === TT.state.view && !opts.replace) return TT.refreshCurrent();
    leaveView(TT.state.view);
    const url = new URL(window.location.href);
    url.searchParams.set("view", view);   // 保留其他 query 参数
    if (opts.replace) window.history.replaceState({ view: view }, "", url);
    else window.history.pushState({ view: view }, "", url);
    return renderView(view);
  };

  /* 刷新当前视图：各 loader 自行保留表单/选择/展开态，这里只管重发请求。
     刷新按钮立即 busy 防双点，错误留在视图内可重试而不是一闪而过。 */
  let refreshing = false;
  TT.refreshCurrent = function () {
    if (refreshing) return Promise.resolve();
    refreshing = true;
    const button = document.getElementById("refresh");
    TT.setBusy(button, true, "刷新中…");
    const epoch = ++viewEpoch;
    const view = TT.state.view;
    viewError("");
    const load = LOADERS[view]();
    return Promise.resolve(load).catch(function (error) {
      if (epoch !== viewEpoch) return;
      viewError("刷新失败：" + error.message);
    }).finally(function () {
      refreshing = false;
      TT.setBusy(button, false);
    });
  };

  window.addEventListener("popstate", function () {
    const view = parseView();
    if (view === TT.state.view) return;
    leaveView(TT.state.view);
    renderView(view);
  });

  function showGate(message) {
    document.getElementById("console").classList.add("hidden");
    document.getElementById("gate").classList.remove("hidden");
    if (message) document.getElementById("gate-message").textContent = message;
  }

  async function boot() {
    let me;
    try {
      me = await TT.api("/api/admin/auth/me");
    } catch (error) {
      showGate("无法连接服务：" + error.message);
      return;
    }
    if (!me || !me.user) {
      showGate("请先登录唯一管理员账号，再进入训练数据中心。");
      return;
    }
    document.getElementById("admin-name").textContent = me.user.username || "管理员";
    document.getElementById("console").classList.remove("hidden");

    document.querySelectorAll(".nav .nav-item[data-view]").forEach(function (button) {
      button.addEventListener("click", function () {
        TT.navigate(button.dataset.view).catch(function () {});
      });
    });
    document.getElementById("nav-toggle").addEventListener("click", function () {
      document.body.classList.toggle("nav-open");
    });
    document.getElementById("backdrop").addEventListener("click", function () {
      document.body.classList.remove("nav-open");
    });
    document.getElementById("refresh").addEventListener("click", function () {
      TT.refreshCurrent().catch(function () {});
    });
    TT.initSamples();
    TT.initDrawer();
    TT.initSelection();
    TT.initFeedback();
    TT.initJobs();

    /* 先取元数据（顺带渲染概览到隐藏面板），再按 URL 渲染目标视图：
       慢 overview 只填充 meta，chrome 渲染顺序保证 deep-link 页面最终可见。 */
    try {
      await TT.loadOverview();
      TT.fillFilterOptions(TT.state.meta);
    } catch (error) {
      if (error.status === 401 || error.status === 403) {
        showGate(error.message || "训练数据中心仅对唯一管理员开放。");
        return;
      }
      document.getElementById("overview-empty").classList.remove("hidden");
      document.getElementById("overview-empty").textContent = "概览加载失败：" + error.message;
    }

    const view = parseView();
    window.history.replaceState({ view: view }, "", window.location.href);
    renderView(view);
  }

  boot().catch(function (error) {
    showGate("初始化失败：" + error.message);
  });
})(window.TT);
