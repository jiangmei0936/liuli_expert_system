/* 评价台：页面生命周期与事件绑定 */

// 生图评价入口已关闭（内置生图执行已移除）；历史数据仍可查看
const GENERATE_ENTRY_OPEN = false;
const GENERATE_CLOSED_TIP = "生图评价已停止开放，请先用「评分审判」";

function closeUpload() { document.getElementById("upload-overlay").classList.add("hidden"); }
function closeDetail() {
  document.getElementById("detail-overlay").classList.add("hidden");
  state.currentItem = null;
}
async function enterGenerate() {
  showPage("generate");
  if (!state.presets) await loadPresets();
  await loadItems();
}

async function enterScore() {
  showPage("score");
  await loadScoreItems();
}

async function enterCritique() {
  showPage("critique");
  if (typeof window.loadCritiqueWorkspace === "function") {
    await window.loadCritiqueWorkspace();
  }
}

async function enterApp(user) {
  state.user = user;
  const label = user.username;
  document.getElementById("home-user-chip").textContent = label;
  document.getElementById("user-chip").textContent = label;
  document.getElementById("score-user-chip").textContent = label;
  const crtChip = document.getElementById("critique-user-chip");
  if (crtChip) crtChip.textContent = label;
  showPage("home");
  if (typeof window.loadCritiqueHomeStat === "function") {
    window.loadCritiqueHomeStat();
  }
  // 首页要显示待办数；任一块拉不动也不该卡住首页
  try {
    await loadScoreItems({ ignoreDate: true });
  } catch (error) {
    document.getElementById("score-entry-stat").innerHTML = "<span>暂时读不到评分库</span>";
  }
  window.clearInterval(enterApp.refreshTimer);
  if (!GENERATE_ENTRY_OPEN) return;
  try {
    await loadPresets();
    await loadItems({ ignoreDate: true });
  } catch (error) {
    document.getElementById("generate-entry-stat").innerHTML = "<span>暂时读不到生图库</span>";
  }
  let polling = false;
  enterApp.refreshTimer = window.setInterval(async () => {
    if (state.page !== "generate" || polling) return;
    polling = true;
    try {
      const hasUnready = state.items.some((item) => item.status === "pending" || item.status === "generating");
      if (hasUnready) await loadItems();
      if (state.currentItem && (state.currentItem.status === "pending" || state.currentItem.status === "generating")) {
        const payload = await api("/api/items/" + state.currentItem.id);
        fillDetail(payload.item, { keepComment: true });
      }
    } catch (error) {
      // 后台刷新失败不打扰专家，下一轮再试
    } finally {
      polling = false;
    }
  }, 8000);
}

async function doLogout() {
  await api("/api/auth/logout", { method: "POST", body: "{}" });
  state.user = null;
  window.clearInterval(enterApp.refreshTimer);
  homeView.classList.add("hidden");
  appView.classList.add("hidden");
  scoreView.classList.add("hidden");
  if (critiqueView) critiqueView.classList.add("hidden");
  if (typeof window.stopCritiquePolling === "function") window.stopCritiquePolling();
  authView.classList.remove("hidden");
}
document.getElementById("tab-login").addEventListener("click", () => setAuthMode("login"));
document.getElementById("tab-register").addEventListener("click", () => setAuthMode("register"));
document.getElementById("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorBox = document.getElementById("auth-error");
  errorBox.textContent = "";
  const username = document.getElementById("username").value.trim();
  const password = document.getElementById("password").value;
  try {
    const path = state.authMode === "login" ? "/api/auth/login" : "/api/auth/register";
    const payload = await api(path, { method: "POST", body: JSON.stringify({ username, password }) });
    await enterApp(payload.user);
  } catch (error) {
    errorBox.textContent = error.message;
  }
});
document.getElementById("home-logout").addEventListener("click", doLogout);
document.getElementById("enter-score").addEventListener("click", async () => {
  try { await enterScore(); } catch (error) { showToast(error.message); }
});
const enterCritiqueBtn = document.getElementById("enter-critique");
if (enterCritiqueBtn) {
  enterCritiqueBtn.addEventListener("click", async () => {
    try { await enterCritique(); } catch (error) { showToast(error.message); }
  });
}
document.getElementById("enter-generate").addEventListener("click", async () => {
  if (!GENERATE_ENTRY_OPEN) { showToast(GENERATE_CLOSED_TIP); return; }
  try { await enterGenerate(); } catch (error) { showToast(error.message); }
});
document.querySelectorAll("[data-back]").forEach((button) => {
  button.addEventListener("click", () => showPage("home"));
});
document.getElementById("score-refresh").addEventListener("click", async () => {
  try { await loadScoreItems(); showToast("已刷新"); } catch (error) { showToast(error.message); }
});
document.querySelectorAll(".filters button[data-view]").forEach((button) => {
  button.addEventListener("click", async () => {
    document.querySelectorAll(".filters button[data-view]").forEach((node) => node.classList.remove("active"));
    button.classList.add("active");
    state.view = button.dataset.view;
    try { await loadItems(); } catch (error) { showToast(error.message); }
  });
});
document.querySelectorAll(".filters button[data-score-view]").forEach((button) => {
  button.addEventListener("click", async () => {
    document.querySelectorAll(".filters button[data-score-view]").forEach((node) => node.classList.remove("active"));
    button.classList.add("active");
    state.scoreView = button.dataset.scoreView;
    try { await loadScoreItems(); } catch (error) { showToast(error.message); }
  });
});

document.getElementById("open-upload").addEventListener("click", () => {
  fillCategories();
  document.getElementById("upload-overlay").classList.remove("hidden");
});
document.getElementById("close-upload").addEventListener("click", closeUpload);
document.getElementById("close-detail").addEventListener("click", closeDetail);
document.getElementById("upload-overlay").addEventListener("click", (event) => {
  if (event.target.id === "upload-overlay") closeUpload();
});
document.getElementById("detail-overlay").addEventListener("click", (event) => {
  if (event.target.id === "detail-overlay") closeDetail();
});
document.getElementById("lightbox").addEventListener("click", (event) => {
  if (event.target.id === "lightbox") closeLightbox();
});
document.getElementById("upload-kind").addEventListener("change", fillCategories);
document.getElementById("upload-category").addEventListener("change", fillSubcategories);
document.getElementById("submit-upload").addEventListener("click", submitUpload);
document.getElementById("submit-eval").addEventListener("click", async () => {
  try { await submitEval(); } catch (error) { showToast(error.message); }
});
document.getElementById("detail-original").closest("figure").addEventListener("click", () => {
  if (itemNavSwiped) return;
  openLightbox(document.getElementById("detail-original").src, "原图", detailLightboxNav("original"));
});
document.getElementById("detail-generated").closest("figure").addEventListener("click", () => {
  if (itemNavSwiped) return;
  const img = document.getElementById("detail-generated");
  const src = img.getAttribute("src");
  if (src && !img.classList.contains("hidden")) openLightbox(src, "生成图", detailLightboxNav("generated"));
});
document.getElementById("close-lightbox").addEventListener("click", closeLightbox);
document.getElementById("lightbox-prev").addEventListener("click", () => lightboxStep(-1));
document.getElementById("lightbox-next").addEventListener("click", () => lightboxStep(1));
document.getElementById("toggle-native").addEventListener("click", () => {
  if (window.lightboxZoom) window.lightboxZoom.toggleNative();
});
document.addEventListener("keydown", (event) => {
  // 输入法组合态下的 Esc / 方向键是在选候选词，不能当成快捷键
  if (isImeComposing(event)) return;
  const target = event.target;
  const inField = !!(target && typeof target.closest === "function" &&
    target.closest("input, textarea, select"));
  if (event.key === "Escape") {
    // 键盘正弹着时，第一次 Esc 只收键盘，避免把刚打的字连着弹窗一起丢掉
    if (inField && document.documentElement.classList.contains("kbd-open")) {
      target.blur();
      return;
    }
    if (lightboxOpen()) { closeLightbox(); return; }
    if (typeof window.critiqueModalOpen === "function" && window.critiqueModalOpen()) {
      window.closeCritiqueModal();
      return;
    }
    if (!document.getElementById("detail-overlay").classList.contains("hidden")) { closeDetail(); return; }
    if (!document.getElementById("upload-overlay").classList.contains("hidden")) closeUpload();
    return;
  }
  if (lightboxOpen()) {
    // 全屏看图时方向键也用来翻页，和左右滑动一致
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      lightboxStep(event.key === "ArrowRight" ? 1 : -1);
    }
    return;
  }
  if (inField) return;
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  const dir = event.key === "ArrowRight" ? 1 : -1;
  if (!document.getElementById("detail-overlay").classList.contains("hidden")) {
    event.preventDefault();
    goDetailNeighbor(dir).catch((error) => showToast(error.message));
  }
});
attachSwipeNav(
  document.getElementById("detail-overlay"),
  (dir) => goDetailNeighbor(dir).catch((error) => showToast(error.message)),
  () => lightboxOpen(),
);
scoreWheel.addEventListener("scroll", () => {
  window.clearTimeout(scoreWheel.snapTimer);
  scoreWheel.snapTimer = window.setTimeout(syncWheelActive, 80);
});

document.getElementById("score-date").addEventListener("change", async (event) => {
  state.scoreDate = event.target.value;
  try { await loadScoreItems(); } catch (error) { showToast(error.message); }
});
document.getElementById("generate-date").addEventListener("change", async (event) => {
  state.generateDate = event.target.value;
  try { await loadItems(); } catch (error) { showToast(error.message); }
});
// 页面上的版本号由 js 填，看到它才知道手机加载的是哪一版前端
// （BUILD_LABEL 没定义时直接回退 FRONTEND_BUILD，不能让整个 boot 抛错停住）
document.querySelectorAll(".build-tag").forEach((node) => {
  node.textContent = (typeof BUILD_LABEL !== "undefined" && BUILD_LABEL) ||
    (typeof FRONTEND_BUILD !== "undefined" ? FRONTEND_BUILD : "");
});
renderWheel();
if (typeof window.initCritique === "function") window.initCritique();
window.lightboxZoom = attachImageZoom(
  document.getElementById("lightbox-stage"),
  document.getElementById("lightbox-image"),
  document.getElementById("lightbox-meta"),
  closeLightbox,
  (dir) => lightboxStep(dir),
);
(async () => {
  try {
    const payload = await api("/api/auth/me");
    if (payload.user) await enterApp(payload.user);
  } catch (error) {
    showToast("无法连接服务");
  }
})();
