/* 评价台：共享状态、请求、工具、灯箱缩放、翻页滑动 */

const SCORE_BANDS = ["50", "55", "60", "65", "70", "75", "80", "85", "90", "95-98"];
/* 前端构建号：页面上会显示，用来确认手机跑的是不是最新代码（改了 js/css 就顺手改这里） */
const FRONTEND_BUILD = "v2026-12-15.critique3";
const KIND_LABEL = { generate: "作画", repaint: "改画" };
const state = {
  user: null,
  page: "home",
  view: "pending",
  scoreView: "pending",
  scoreDate: "",
  generateDate: "",
  items: [],
  scoreItems: [],
  scoreCounts: null,
  scoreQuota: null,
  presets: null,
  currentItem: null,
  currentScoreItem: null,
  selectedScore: "80",
  reviewBands: [],
  judge: { score: "", comment: "", band: "" },
  authMode: "login",
};

const authView = document.getElementById("auth-view");
const homeView = document.getElementById("home-view");
const appView = document.getElementById("app-view");
const scoreView = document.getElementById("score-view");
const critiqueView = document.getElementById("critique-view");
const grid = document.getElementById("grid");
const empty = document.getElementById("empty");
const stats = document.getElementById("stats");
const scoreGrid = document.getElementById("score-grid");
const scoreEmpty = document.getElementById("score-empty");
const scoreStats = document.getElementById("score-stats");
const scoreWheel = document.getElementById("score-wheel");

/* 软键盘补偿：iOS 的布局视口不会因键盘变矮，position:fixed 的弹层底边会压在键盘下面，
   于是「看不到自己在打什么」。这里把可视视口的高度/偏移写到 --vvh/--vvo/--vvi，
   弹层用它们贴合真正可见的区域；Android 有 interactive-widget=resizes-content 兜底，
   inset 恒为 0，等于不做改动。 */
const rootStyle = document.documentElement.style;
const visualViewport = window.visualViewport;

function isTextField(el) {
  if (!el || !el.tagName) return false;
  if (el.tagName === "TEXTAREA") return true;
  if (el.tagName !== "INPUT") return false;
  return !/^(button|submit|reset|checkbox|radio|file|range|image|color)$/i.test(el.type || "text");
}

function isImeComposing(event) {
  return !!(event && (event.isComposing || event.keyCode === 229));
}

function keyboardInset() {
  if (!visualViewport) return 0;
  return window.innerHeight - (visualViewport.offsetTop + visualViewport.height);
}

function syncViewport() {
  if (!visualViewport) return;
  const inset = keyboardInset();
  const shrunk = visualViewport.scale <= 1.01 && inset > 100;
  document.documentElement.classList.toggle("kbd-open", shrunk);
  if (shrunk) {
    rootStyle.setProperty("--vvh", Math.round(visualViewport.height) + "px");
    rootStyle.setProperty("--vvo", Math.round(visualViewport.offsetTop) + "px");
    rootStyle.setProperty("--vvi", Math.round(inset) + "px");
  } else {
    rootStyle.setProperty("--vvh", "100%");
    rootStyle.setProperty("--vvo", "0px");
    rootStyle.setProperty("--vvi", "0px");
  }
}

function scrollParentOf(el) {
  for (let node = el.parentElement; node && node !== document.documentElement; node = node.parentElement) {
    if (!/(auto|scroll)/.test(window.getComputedStyle(node).overflowY)) continue;
    if (node.scrollHeight > node.clientHeight + 1) return node;
  }
  return null;
}

/** 只滚最近的可滚容器，不动 document，避免 iOS 把整页顶走 */
function revealField(el) {
  if (!el || !el.isConnected) return;
  const box = scrollParentOf(el);
  if (!box) {
    try { el.scrollIntoView({ block: "center", inline: "nearest" }); } catch (error) { el.scrollIntoView(true); }
    return;
  }
  const field = el.getBoundingClientRect();
  const view = box.getBoundingClientRect();
  const viewTop = view.top + box.clientTop;
  const delta = (field.top + field.height / 2) - (viewTop + box.clientHeight / 2);
  if (Math.abs(delta) < 2) return;
  const max = box.scrollHeight - box.clientHeight;
  const top = Math.max(0, Math.min(max, box.scrollTop + delta));
  if (typeof box.scrollTo === "function") box.scrollTo({ top, behavior: "smooth" });
  else box.scrollTop = top;
}

let revealTimers = [];
function scheduleReveal(el) {
  revealTimers.forEach((timer) => window.clearTimeout(timer));
  window.requestAnimationFrame(() => revealField(el));
  // 键盘有动画，落位高度要等它结束才知道
  revealTimers = [120, 320].map((delay) => window.setTimeout(() => revealField(el), delay));
}

document.addEventListener("focusin", (event) => {
  syncViewport();
  if (isTextField(event.target)) scheduleReveal(event.target);
});
document.addEventListener("focusout", (event) => {
  if (!isTextField(event.target)) return;
  window.setTimeout(() => {
    if (isTextField(document.activeElement)) return;
    syncViewport();
  }, 120);
});
if (visualViewport) {
  visualViewport.addEventListener("resize", () => {
    syncViewport();
    if (isTextField(document.activeElement)) revealField(document.activeElement);
  });
  visualViewport.addEventListener("scroll", syncViewport);
}
window.addEventListener("resize", syncViewport);
window.addEventListener("orientationchange", () => window.setTimeout(syncViewport, 240));
syncViewport();

function showToast(message) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 3200);
}

async function api(path, options) {
  const response = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(options && options.headers || {}) },
    ...options,
  });
  let data = {};
  try { data = await response.json(); } catch (error) { data = {}; }
  if (!response.ok) {
    throw new Error(formatApiError(data) || "请求失败");
  }
  return data;
}

function formatApiError(data) {
  const detail = data && data.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0];
    if (typeof first === "string") return first;
    if (first && first.msg) return first.msg;
  }
  return (data && data.message) || "";
}

function escapeHtml(text) {
  return String(text == null ? "" : text).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

/* 列表卡片只要一张小图，原图库里单张能到 8MB，直出会把页面拖卡。
   /media/* 支持 w 参数，后端缩好落盘缓存；其他来源的地址原样返回。 */
function thumbUrl(src, width) {
  const url = String(src == null ? "" : src);
  if (!url || url.indexOf("/media/") !== 0) return url;
  return url + (url.indexOf("?") === -1 ? "?" : "&") + "w=" + (width || 400);
}

/* 按卡片真实显示宽度 × DPR 取图：既不为 176px 的格子解 4000px 的原图，也不让高分屏发糊 */
function gridThumbWidth() {
  const columns = window.innerWidth >= 860 ? 4 : 2;
  const cssWidth = (window.innerWidth - 28 - (columns - 1) * 10) / columns;
  const dpr = window.devicePixelRatio || 1;
  return Math.max(240, Math.min(1200, Math.round(cssWidth * dpr)));
}

/* 列表一次只挂一页 DOM：六千多条全建出来，手机 webview 会卡到滑不动。
   观察最后一张卡片，接近视口就挂下一页；没有 IntersectionObserver 就一次挂完。 */
const LIST_PAGE_SIZE = 40;
/* 审判台 / 对比弹层上横滑多少算翻页（轻扫另有速度判据） */
const SWIPE_NAV_MIN = 40;
/* 全屏灯箱里横滑才算「切换作品」：慢拖看距离，轻扫看速度，满足其一就翻页 */
const LIGHTBOX_SWIPE_MIN = 24;
const LIGHTBOX_FLICK_MIN = 18;
const LIGHTBOX_FLICK_SPEED = 0.4;
/* 放大后贴着左右边界继续横拖，攒够这么多才翻页 */
const LIGHTBOX_EDGE_MIN = 36;
function observeListTail(grid, appendMore) {
  if (typeof IntersectionObserver === "undefined") { appendMore(); return; }
  if (grid.__listObserver) grid.__listObserver.disconnect();
  const last = grid.lastElementChild;
  if (!last) return;
  grid.__listObserver = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    grid.__listObserver.disconnect();
    grid.__listObserver = null;
    appendMore();
  }, { rootMargin: "600px 0px" });
  grid.__listObserver.observe(last);
}

function formatDateLabel(date) {
  const parts = String(date || "").split("-");
  if (parts.length !== 3) return date || "";
  return `${Number(parts[1])}月${Number(parts[2])}日`;
}

function fillDateSelect(selectId, dates, current) {
  const select = document.getElementById(selectId);
  if (!select) return current || "";
  const values = dates || [];
  const keep = values.includes(current) ? current : "";
  select.innerHTML = `<option value="">全部日期</option>` + values.map((date) =>
    `<option value="${escapeHtml(date)}">${escapeHtml(formatDateLabel(date))}</option>`
  ).join("");
  select.value = keep;
  return keep;
}

function attachImageZoom(stage, img, metaEl, onClose, onSwipe) {
  const z = {
    scale: 1, x: 0, y: 0, fit: 1, native: false,
    pointers: new Map(), lastTap: 0, lastTapX: 0, lastTapY: 0,
    moved: false, pinchDist: 0, pinchScale: 1, singleTimer: 0,
    downX: 0, downY: 0, pinched: false,
    // 未放大时的跟手位移；放大后贴着左右边界继续拖的富余量，用来触发翻页
    dragX: 0, overX: 0,
    // 抬手瞬间的横向速度（px/ms），用来识别「距离短但甩得快」的轻扫
    vx: 0, lastMoveX: 0, lastMoveT: 0,
  };
  function atFit() {
    return z.scale <= z.fit * 1.08;
  }

  function apply() {
    img.style.transform = `translate(${z.x + z.dragX}px, ${z.y}px) scale(${z.scale})`;
  }

  /* 放大后图片在横向还能不能平移：不能平移说明横拖全都是翻页意图 */
  function xLimits() {
    const sw = stage.clientWidth;
    const w = (img.naturalWidth || 1) * z.scale;
    if (w <= sw + 0.5) return { free: false, min: 0, max: 0 };
    return { free: true, min: sw - w, max: 0 };
  }

  function snapBack() {
    if (z.dragX || z.overX) {
      z.overX = 0;
      if (z.dragX) {
        img.style.transition = "transform .18s ease-out";
        z.dragX = 0;
        apply();
        window.setTimeout(() => { img.style.transition = ""; }, 220);
      }
    }
  }

  /* 拖到「松手就翻页」的距离时把图压暗一下，让用户知道这一下能翻过去 */
  function markArmed(armed) {
    stage.classList.toggle("swipe-armed", !!armed);
  }

  function clamp() {
    const sw = stage.clientWidth;
    const sh = stage.clientHeight;
    const w = (img.naturalWidth || 1) * z.scale;
    const h = (img.naturalHeight || 1) * z.scale;
    if (w <= sw) z.x = (sw - w) / 2;
    else z.x = Math.min(0, Math.max(sw - w, z.x));
    if (h <= sh) z.y = (sh - h) / 2;
    else z.y = Math.min(0, Math.max(sh - h, z.y));
  }

  function fit() {
    const sw = Math.max(stage.clientWidth, 1);
    const sh = Math.max(stage.clientHeight, 1);
    const nw = img.naturalWidth || 1;
    const nh = img.naturalHeight || 1;
    z.fit = Math.min(sw / nw, sh / nh);
    if (!isFinite(z.fit) || z.fit <= 0) z.fit = 1;
    z.scale = z.native ? 1 : z.fit;
    z.x = (sw - nw * z.scale) / 2;
    z.y = (sh - nh * z.scale) / 2;
    z.dragX = 0;
    z.overX = 0;
    markArmed(false);
    apply();
    if (metaEl) {
      const pct = Math.round((z.scale / Math.max(z.fit, 0.0001)) * 100);
      metaEl.textContent = `${nw} × ${nh} 原图像素 · ${pct}% · 双击放大缩小`;
    }
  }

  function zoomAt(cx, cy, nextScale) {
    const maxScale = Math.max(4, z.fit * 6, (img.naturalWidth || 1) / Math.max(stage.clientWidth, 1) * 3);
    nextScale = Math.min(maxScale, Math.max(z.fit, nextScale));
    const ratio = nextScale / z.scale;
    z.x = cx - (cx - z.x) * ratio;
    z.y = cy - (cy - z.y) * ratio;
    z.scale = nextScale;
    z.native = Math.abs(z.scale - 1) < 0.03;
    clamp();
    apply();
    if (metaEl) {
      const nw = img.naturalWidth || 0;
      const nh = img.naturalHeight || 0;
      const pct = Math.round((z.scale / Math.max(z.fit, 0.0001)) * 100);
      metaEl.textContent = `${nw} × ${nh} 原图像素 · ${pct}% · 双击放大缩小`;
    }
  }

  function zoomInAt(cx, cy) {
    if (atFit()) zoomAt(cx, cy, Math.max(z.fit * 2.5, 1));
    else zoomAt(cx, cy, z.scale * 1.8);
  }
  function zoomOut() {
    z.native = false;
    fit();
  }

  function point(event) {
    const rect = stage.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  img.addEventListener("load", () => { z.native = false; fit(); });
  window.addEventListener("resize", () => {
    if (stage.offsetParent === null) return;
    fit();
  });

  stage.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (z.singleTimer) {
      clearTimeout(z.singleTimer);
      z.singleTimer = 0;
    }
    // 个别内置浏览器会在指针已释放时报错，抓不到指针也不该让手势整个失效
    try { stage.setPointerCapture(event.pointerId); } catch (error) { /* 忽略 */ }
    z.pointers.set(event.pointerId, point(event));
    z.moved = false;
    if (z.pointers.size === 1) {
      const start = z.pointers.get(event.pointerId);
      z.downX = start.x;
      z.downY = start.y;
      z.pinched = false;
      z.dragX = 0;
      z.overX = 0;
      z.vx = 0;
      z.lastMoveT = Date.now();
      z.lastMoveX = z.downX;
    }
    if (z.pointers.size === 2) {
      z.pinched = true;
      const pts = [...z.pointers.values()];
      z.pinchDist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1;
      z.pinchScale = z.scale;
    }
  });

  stage.addEventListener("pointermove", (event) => {
    if (!z.pointers.has(event.pointerId)) return;
    const next = point(event);
    const prev = z.pointers.get(event.pointerId);
    z.pointers.set(event.pointerId, next);
    if (z.pointers.size === 2) {
      const pts = [...z.pointers.values()];
      const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1;
      const mid = { x: (pts[0].x + pts[1].x) / 2, y: (pts[0].y + pts[1].y) / 2 };
      zoomAt(mid.x, mid.y, z.pinchScale * (dist / z.pinchDist));
      z.moved = true;
      return;
    }
    const moved = Date.now() - z.lastMoveT;
    if (moved > 0) z.vx = (next.x - z.lastMoveX) / moved;
    z.lastMoveX = next.x;
    z.lastMoveT = Date.now();
    const dx = next.x - prev.x;
    const dy = next.y - prev.y;
    if (Math.abs(dx) + Math.abs(dy) > 10) z.moved = true;
    if (atFit()) {
      // 未放大：横拖让图跟手走（看得见才有反馈），松手时按位移 / 速度决定翻页还是弹回
      const totalX = next.x - z.downX;
      const totalY = next.y - z.downY;
      const horizontal = Math.abs(totalX) > Math.abs(totalY);
      z.dragX = horizontal ? Math.max(-140, Math.min(140, totalX)) : 0;
      markArmed(horizontal && Math.abs(totalX) >= LIGHTBOX_SWIPE_MIN);
      apply();
      return;
    }
    const raw = z.x + dx;
    z.x = raw;
    z.y += dy;
    clamp();
    apply();
    // 已经贴到左右边界还继续拖的部分记下来，攒够一段就翻页
    const box = xLimits();
    let extra = 0;
    if (!box.free) extra = dx;
    else if (raw > box.max) extra = raw - box.max;
    else if (raw < box.min) extra = raw - box.min;
    if (Math.abs(extra) > 0.5) {
      z.overX = (Math.sign(extra) === Math.sign(z.overX) ? z.overX : 0) + extra;
    } else {
      z.overX = 0;
    }
  });

  function endPointer(event) {
    if (!z.pointers.has(event.pointerId)) return;
    const loc = z.pointers.get(event.pointerId);
    z.pointers.delete(event.pointerId);
    if (z.pointers.size === 1) {
      z.pinchDist = 0;
      z.pinchScale = z.scale;
    }
    // 未放大：横向滑动 = 切换作品；放大后：贴着左右边界还继续横滑 = 切换作品
    const totalX = loc.x - z.downX;
    const totalY = loc.y - z.downY;
    const horizontal = Math.abs(totalX) > Math.abs(totalY);
    let dir = 0;
    if (!z.pointers.size && !z.pinched && horizontal) {
      if (atFit()) {
        if (Math.abs(totalX) >= LIGHTBOX_SWIPE_MIN) dir = totalX < 0 ? 1 : -1;
        // 轻扫：距离不够但甩得够快，也认
        else if (Math.abs(z.vx) >= LIGHTBOX_FLICK_SPEED && Math.abs(totalX) >= LIGHTBOX_FLICK_MIN) {
          dir = z.vx < 0 ? 1 : -1;
        }
      } else if (Math.abs(z.overX) >= LIGHTBOX_EDGE_MIN) {
        dir = z.overX > 0 ? -1 : 1;
      }
    }
    markArmed(false);
    if (dir && typeof onSwipe === "function") {
      z.moved = true;
      z.lastTap = 0;
      z.dragX = 0;
      z.overX = 0;
      onSwipe(dir);
      return;
    }
    snapBack();
    if (z.pointers.size || z.moved) return;
    const now = Date.now();
    const dx = loc.x - z.lastTapX;
    const dy = loc.y - z.lastTapY;
    if (now - z.lastTap < 300 && dx * dx + dy * dy < 1600) {
      if (z.singleTimer) {
        clearTimeout(z.singleTimer);
        z.singleTimer = 0;
      }
      zoomInAt(loc.x, loc.y);
      z.lastTap = 0;
    } else {
      z.lastTap = now;
      z.lastTapX = loc.x;
      z.lastTapY = loc.y;
      z.singleTimer = window.setTimeout(() => {
        z.singleTimer = 0;
        if (!atFit()) { zoomOut(); return; }
        // 评分审判把全屏当主界面：点一下图不该把审判关掉（要退有「关闭」）
        const tapCloses = !(lightboxNav && lightboxNav.judge);
        if (tapCloses && typeof onClose === "function") onClose();
      }, 280);
    }
  }

  stage.addEventListener("pointerup", endPointer);
  stage.addEventListener("pointercancel", endPointer);
  stage.addEventListener("wheel", (event) => {
    event.preventDefault();
    const loc = point(event);
    const factor = event.deltaY < 0 ? 1.12 : 0.89;
    zoomAt(loc.x, loc.y, z.scale * factor);
  }, { passive: false });
  stage.addEventListener("dblclick", (event) => event.preventDefault());

  return {
    reset() { z.native = false; fit(); },
    toggleNative() {
      const cx = stage.clientWidth / 2;
      const cy = stage.clientHeight / 2;
      if (Math.abs(z.scale - 1) < 0.04) {
        z.native = false;
        fit();
      } else {
        z.native = true;
        zoomAt(cx, cy, 1);
      }
    },
  };
}

function showPage(page) {
  state.page = page;
  authView.classList.add("hidden");
  homeView.classList.toggle("hidden", page !== "home");
  scoreView.classList.toggle("hidden", page !== "score");
  appView.classList.toggle("hidden", page !== "generate");
  if (critiqueView) critiqueView.classList.toggle("hidden", page !== "critique");
  if (page !== "critique") {
    if (typeof window.closeCritiqueModal === "function") window.closeCritiqueModal();
    if (typeof window.stopCritiquePolling === "function") window.stopCritiquePolling();
  }
  window.scrollTo(0, 0);
}

function setAuthMode(mode) {
  state.authMode = mode;
  document.getElementById("tab-login").classList.toggle("active", mode === "login");
  document.getElementById("tab-register").classList.toggle("active", mode === "register");
  document.getElementById("auth-submit").textContent = mode === "login" ? "登录" : "注册并进入";
}


/* 灯箱导航：灯箱自己只管换图，换完通知调用方（评分审判 / 对比弹层）也切到同一张。
   nav = { go(dir), pos() } */
let lightboxNav = null;
/* 灯箱关闭后的收尾钩子：评分审判用它结束审判会话，关一次只跑一次 */
let lightboxCloseHook = null;

function setLightboxSource(src, title) {
  if (!src || document.getElementById("lightbox").classList.contains("hidden")) return;
  const image = document.getElementById("lightbox-image");
  image.removeAttribute("src");
  document.getElementById("lightbox-meta").textContent = "正在载入原图…";
  if (title) document.getElementById("lightbox-title").textContent = title;
  image.src = src;
  if (window.lightboxZoom) window.setTimeout(() => window.lightboxZoom.reset(), 30);
}

function refreshLightboxPos() {
  const node = document.getElementById("lightbox-pos");
  if (!node) return;
  node.textContent = (lightboxNav && typeof lightboxNav.pos === "function" && lightboxNav.pos()) || "";
}

function lightboxStep(dir) {
  if (!lightboxNav || typeof lightboxNav.go !== "function") {
    showToast("这里只有这一张图");
    return;
  }
  const result = lightboxNav.go(dir);
  if (result && typeof result.catch === "function") {
    result.catch((error) => showToast(error.message));
  }
}

function openLightbox(src, title, nav) {
  lightboxNav = nav || null;
  const image = document.getElementById("lightbox-image");
  image.removeAttribute("src");
  document.getElementById("lightbox-title").textContent = title;
  document.getElementById("lightbox-meta").textContent = "正在载入原图…";
  // 评分条只在从审判台打开（nav.judge）时显示；对比弹层等场景不出现
  const judgeBar = document.getElementById("lightbox-judge");
  if (judgeBar) judgeBar.classList.toggle("hidden", !(nav && nav.judge));
  document.getElementById("lightbox").classList.remove("hidden");
  image.src = src;
  if (window.lightboxZoom) window.setTimeout(() => window.lightboxZoom.reset(), 30);
  refreshLightboxPos();
}


function closeLightbox() {
  lightboxNav = null;
  document.getElementById("lightbox").classList.add("hidden");
  const hook = lightboxCloseHook;
  lightboxCloseHook = null;
  if (typeof hook === "function") hook();
}

function neighborId(items, currentId, dir) {
  const list = items || [];
  const idx = list.findIndex((item) => String(item.id) === String(currentId));
  if (idx < 0) return "";
  const next = list[idx + dir];
  return next ? next.id : "";
}
function lightboxOpen() {
  return !document.getElementById("lightbox").classList.contains("hidden");
}
let itemNavBusy = false;
let itemNavSwiped = false;
async function goJudgeNeighbor(dir, options) {
  const fromLightbox = !!(options && options.fromLightbox);
  if (itemNavBusy || (!fromLightbox && lightboxOpen())) return false;
  if (!state.currentScoreItem) return false;
  const nextId = neighborId(state.scoreItems, state.currentScoreItem.id, dir);
  if (!nextId) {
    showToast(dir > 0 ? "已经是最后一张" : "已经是第一张");
    return false;
  }
  itemNavBusy = true;
  try {
    // 从灯箱里翻页时灯箱不能关，否则看着看着就掉回列表
    if (!fromLightbox) closeLightbox();
    await openJudge(nextId);
    return true;
  } catch (error) {
    showToast(error.message);
    return false;
  } finally {
    itemNavBusy = false;
  }
}
async function goDetailNeighbor(dir, options) {
  const fromLightbox = !!(options && options.fromLightbox);
  if (itemNavBusy || (!fromLightbox && lightboxOpen())) return false;
  if (!state.currentItem) return false;
  const nextId = neighborId(state.items, state.currentItem.id, dir);
  if (!nextId) {
    showToast(dir > 0 ? "已经是最后一张" : "已经是第一张");
    return false;
  }
  itemNavBusy = true;
  try {
    if (!fromLightbox) closeLightbox();
    await openDetail(nextId);
    return true;
  } catch (error) {
    showToast(error.message);
    return false;
  } finally {
    itemNavBusy = false;
  }
}
function attachSwipeNav(el, handler, isBlocked) {
  let startX = 0;
  let startY = 0;
  let tracking = false;
  el.addEventListener("touchstart", (event) => {
    if (isBlocked && isBlocked()) return;
    if (event.target.closest("input, textarea, select")) return;
    if (event.touches.length !== 1) { tracking = false; return; }
    const touch = event.touches[0];
    startX = touch.clientX;
    startY = touch.clientY;
    tracking = true;
  }, { passive: true });
  el.addEventListener("touchend", (event) => {
    if (!tracking) return;
    tracking = false;
    if (isBlocked && isBlocked()) return;
    const touch = event.changedTouches[0];
    const dx = touch.clientX - startX;
    const dy = touch.clientY - startY;
    if (Math.abs(dx) < 64) return;
    if (Math.abs(dx) <= Math.abs(dy) * 1.25) return;
    itemNavSwiped = true;
    window.setTimeout(() => { itemNavSwiped = false; }, 400);
    handler(dx < 0 ? 1 : -1);
  }, { passive: true });
}
