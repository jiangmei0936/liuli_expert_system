/* 评价台：评分审判（点卡片直接进全屏看图 → 点档位 → 确认并下一张） */

/* 分档已把 50 分以下收成一档「50以下」，老草稿 / 老审判里可能还留着合并前的细分档 */
const LEGACY_REVIEW_BANDS = {
  "45-49": "50以下", "40-44": "50以下", "35-39": "50以下", "30-34": "50以下",
};
function normalizeReviewBand(label) {
  const text = String(label == null ? "" : label).trim();
  return LEGACY_REVIEW_BANDS[text] || text;
}

/* 「95-98」→ [95, 98]、「50以下」→ [0, 49]，用于按模型数值落回标准档 */
function bandSpan(band) {
  const text = String(band == null ? "" : band).trim();
  const range = text.match(/^(\d+)\s*-\s*(\d+)$/);
  if (range) return [Number(range[1]), Number(range[2])];
  const below = text.match(/^(\d+)\s*以下$/);
  if (below) return [0, Number(below[1]) - 1];
  const single = text.match(/^(\d+)$/);
  if (single) return [Number(single[1]), Number(single[1])];
  return null;
}

/* 模型给的档位标签不一定是标准档（比如 78-82），拿模型数值兜底映射。
   注意 Number(null) === 0，没分数时必须先判空，否则会落成「50以下」 */
function bandByScore(value) {
  if (value === null || value === undefined || value === "") return "";
  const score = Number(value);
  if (!Number.isFinite(score)) return "";
  const hit = (state.reviewBands || []).find((band) => {
    const span = bandSpan(band);
    return span && spanContains(span, score);
  });
  return hit || "";
}

/* ── 评分队列列表 ──────────────────────────────── */
function makeScoreCard(item, thumbW) {
  const button = document.createElement("button");
  button.className = "card";
  button.type = "button";
  button.dataset.id = String(item.id); // 审判完要能按 id 找到这张卡把它换掉 / 摘掉
  const review = item.my_review;
  let badgeClass = "wait";
  let badgeText = "待审判";
  if (review) {
    const changed = review.score_verdict === "disagree" || review.comment_verdict === "disagree";
    badgeClass = changed ? "edit" : "";
    badgeText = changed ? "已提修改" : "已认同";
  }
  const typeText = [item.art_type_cn, item.detail_type].filter(Boolean).join(" · ") || "未识别画种";
  const subText = [item.batch_date, item.ai_grade].filter(Boolean).join(" · ");
  button.innerHTML = `
      <img src="${escapeHtml(thumbUrl(item.image_view_url, thumbW))}" alt="作品缩略图" loading="lazy" decoding="async" />
      <div class="meta">
        <div class="title">${escapeHtml(typeText)}</div>
        <div class="score-tag">${escapeHtml(item.ai_score_label || "未定档")}</div>
        <div class="sub">${escapeHtml(subText)}</div>
        <span class="badge ${badgeClass}">${badgeText}</span>
      </div>`;
  button.addEventListener("click", () => openJudge(item.id).catch((error) => showToast(error.message)));
  return button;
}

function appendScoreCards() {
  const slice = state.scoreItems.slice(state.scoreRendered, state.scoreRendered + LIST_PAGE_SIZE);
  const frag = document.createDocumentFragment();
  slice.forEach((item) => frag.appendChild(makeScoreCard(item, state.scoreThumbW)));
  scoreGrid.appendChild(frag);
  state.scoreRendered += slice.length;
  if (state.scoreRendered < state.scoreItems.length) observeListTail(scoreGrid, appendScoreCards);
}

function scoreStatsText() {
  const counts = state.scoreCounts || { pending: 0, done: 0, total: 0 };
  return `待审判 ${counts.pending} · 已审判 ${counts.done}`;
}

/* 七个画种类别，每类每天各推固定张数：已评/配额一眼能看出今天还剩哪些类别 */
function scoreQuotaHtml() {
  const quota = state.scoreQuota;
  if (!quota) return "";
  const cap = `今日配额 每类 ${quota.limit} 张 · 已评 ${quota.used}/${quota.daily_total}`;
  return `<div class="quota-cap">${escapeHtml(cap)}</div>`;
}

function renderScoreQuota() {
  const host = document.getElementById("score-quota");
  if (!host) return;
  host.innerHTML = scoreQuotaHtml();
  host.classList.toggle("hidden", !host.innerHTML);
}

/* 提交成功后在本地记一笔，配额条不用再拉一次整库列表 */
function markQuotaUsed(categoryKey) {
  const quota = state.scoreQuota;
  if (!quota || !categoryKey) return;
  const cat = (quota.categories || []).find((row) => row.key === categoryKey);
  if (!cat || cat.used >= cat.quota) return;
  cat.used += 1;
  quota.used = (quota.used || 0) + 1;
  renderScoreQuota();
}

function renderScoreGrid(payload, options) {
  state.scoreItems = payload.items || [];
  state.reviewBands = payload.score_bands || state.reviewBands;
  state.scoreCounts = {
    pending: payload.pending_count || 0,
    done: payload.done_count || 0,
    total: payload.total || 0,
  };
  state.scoreQuota = payload.quota || null;
  scoreStats.textContent = scoreStatsText();
  renderScoreQuota();
  if (!options || options.updateHome) {
    document.getElementById("score-entry-stat").innerHTML =
      `<span>待审判 ${payload.pending_count}</span><span>已审判 ${payload.done_count}</span>`;
  }
  scoreGrid.innerHTML = "";
  state.scoreRendered = 0;
  if (!state.scoreItems.length) {
    scoreEmpty.classList.remove("hidden");
    const quotaDone = state.scoreQuota &&
      (state.scoreQuota.categories || []).every((cat) => cat.used >= cat.quota);
    scoreEmpty.textContent = state.scoreView === "pending"
      ? (quotaDone
        ? `今天七个类别各 ${state.scoreQuota.limit} 张都已评满，明天再来。`
        : "没有待审判的作品。等管理员在后台上传评分图库并跑完 AI 评分即可。")
      : "这里还是空的。评分图库由管理员在后台按日上传。";
    return;
  }
  scoreEmpty.classList.add("hidden");
  state.scoreThumbW = gridThumbWidth();
  appendScoreCards();
}

async function loadScoreItems(options) {
  const ignoreDate = options && options.ignoreDate;
  const date = ignoreDate ? "" : state.scoreDate;
  let path = "/api/score/items?view=" + encodeURIComponent(state.scoreView);
  if (date) path += "&batch_date=" + encodeURIComponent(date);
  const payload = await api(path);
  const selected = fillDateSelect("score-date", payload.dates, state.scoreDate);
  if (!ignoreDate) state.scoreDate = selected;
  renderScoreGrid(payload, { updateHome: ignoreDate || !selected });
}

function scoreCardNode(itemId) {
  return [...scoreGrid.children].find((el) => el.dataset.id === String(itemId)) || null;
}

/* 审判完在本地把这张记账（待审判视图里直接摘掉卡片、计数减一），
   不再为每一张重拉一次整库列表（8665 条 ≈ 4.5MB，手机上就是好几秒的卡顿）。
   列表下次进「评分审判」或点「刷新」时再和服务端对齐。 */
function applyReviewLocally(itemId, review) {
  const list = state.scoreItems || [];
  const idx = list.findIndex((row) => String(row.id) === String(itemId));
  if (idx < 0) return;
  const row = list[idx];
  const firstTime = !row.reviewed;
  row.reviewed = true;
  row.my_review = review;
  if (firstTime && state.scoreCounts) {
    state.scoreCounts.pending = Math.max(0, state.scoreCounts.pending - 1);
    state.scoreCounts.done += 1;
    scoreStats.textContent = scoreStatsText();
    markQuotaUsed(row.review_category);
  }
  if (state.scoreView === "pending") {
    if (!firstTime) return; // 评过的本来就不在待审判列表里
    list.splice(idx, 1);
    // 只在这张卡片真挂在 DOM 上时才减计数：滑动到第 40 张以后卡片还没渲染，
    // 计数不减才和列表对得上（多挂一页时不会跳张 / 重复）
    const removed = scoreCardNode(itemId);
    if (removed) {
      removed.remove();
      state.scoreRendered = Math.max(0, state.scoreRendered - 1);
    }
    refreshLightboxPos(); // 列表少了一张，位置标签跟着对上
    // 今日配额已经全部用完：列表摘空后直接说清楚，别让人以为库是空的
    if (!list.length) {
      const quota = state.scoreQuota;
      const quotaDone = quota &&
        (quota.categories || []).every((cat) => cat.used >= cat.quota);
      scoreEmpty.textContent = quotaDone
        ? `今天七个类别各 ${quota.limit} 张都已评满，明天再来。`
        : "今天的待审判已经评完，等管理员后台上传新图库或明天再来。";
      scoreEmpty.classList.remove("hidden");
    }
    return;
  }
  // 已审判 / 全部视图：这张还在列表里，把卡片换成「已认同 / 已提修改」的样子
  const card = scoreCardNode(itemId);
  if (card) card.replaceWith(makeScoreCard(row, state.scoreThumbW));
}

/* 顺手把相邻那张的图取回来（媒体接口带 max-age=86400，浏览器会缓存），
   确认和翻页时图就不用等下载了 */
let judgePrefetch = null;
function prefetchJudgeNeighbor(dir) {
  const list = state.scoreItems || [];
  const idx = judgeIndexNow();
  const row = idx < 0 ? null : list[idx + dir];
  if (!row || !row.image_view_url) return;
  judgePrefetch = new Image();
  judgePrefetch.decoding = "async";
  judgePrefetch.src = row.image_view_url;
}

/* 数值落档：Siglip2 八档上界按下一整数开区间（100 档含 100），
   89.5/59.5 这类半分修正不会掉档；legacy 档保持闭区间口径 */
function spanContains(span, score) {
  if (!span || !Number.isFinite(score)) return false;
  if (state.currentScoreItem &&
      state.currentScoreItem.ai_score_band_schema === "siglip2_8band_v1") {
    return score >= span[0] && (span[1] === 100 ? score <= 100 : score < span[1] + 1);
  }
  return score >= span[0] && score <= span[1];
}

/* 具体分只可能落在它所属的档位里：越界的一律当没填（换档位时自动失效） */
function exactInBand(value, band) {
  if (value === null || value === undefined || value === "") return false;
  const span = bandSpan(band);
  const score = Number(value);
  return spanContains(span, score);
}

/* 档位里可以挑的具体分：5 分宽的档正好 5 个（90-94 → 90/91/92/93/94），
   95-98 只有 4 个整数；「50以下」区间太宽，取贴着上沿的 45-49 */
function bandExactChoices(band) {
  const span = bandSpan(band);
  if (!span) return [];
  const [low, high] = span;
  if (high - low + 1 <= 5) {
    return Array.from({ length: high - low + 1 }, (_, i) => low + i);
  }
  return Array.from({ length: 5 }, (_, i) => high - 4 + i);
}

/* ── 分档评分条（全屏灯箱底部） ────────────────── */
/* 所有档位平铺出来当按钮点，不再用原生下拉（手机上要点开一层才能看全）。
   AI 那一档带模型分数并上色，选中的档位实心高亮；选过具体分就标在档位上 */
function bandChipsHtml() {
  const ai = state.judge.aiBand || "";
  const aiScore = state.judge.aiScore;
  const hasScore = !(aiScore === null || aiScore === undefined || aiScore === "");
  const aiNote = ai ? ("AI" + (hasScore ? " " + aiScore : "")) : "";
  const selected = state.judge.band || "";
  const pickedExact = exactInBand(state.judge.exact, selected);
  return state.reviewBands.map((band) => {
    const classes = ["jq-band-chip"];
    if (band === ai) classes.push("is-ai");
    if (band === selected) classes.push("on");
    let note = "";
    if (band === selected && pickedExact) note = "已选 " + state.judge.exact;
    else if (band === ai && aiNote) note = aiNote;
    const mark = note ? `<em>${escapeHtml(note)}</em>` : "";
    return `<button type="button" class="${classes.join(" ")}" data-band="${escapeHtml(band)}">${escapeHtml(band)}${mark}</button>`;
  }).join("");
}

/* 没选档位时确认按钮置灰，防止空提交 */
function renderLightboxBandPicker() {
  const host = document.getElementById("lightbox-bands");
  if (!host) return;
  host.innerHTML = bandChipsHtml();
  const submit = document.getElementById("lightbox-band-submit");
  if (submit) submit.disabled = !state.judge.band;
}

/* ── 具体分气泡：点档位后在那个按钮上方弹出来挑分数 ── */
let scoreBubbleBand = ""; // 当前气泡挂在哪一档上（空 = 没开）

function scoreBubbleChip() {
  const host = document.getElementById("lightbox-bands");
  if (!host || !scoreBubbleBand) return null;
  return [...host.querySelectorAll(".jq-band-chip")]
    .find((el) => el.dataset.band === scoreBubbleBand) || null;
}

/* 气泡贴着按钮上沿，箭头指着按钮中心；左右顶到边就把气泡挪回来 */
function placeScoreBubble() {
  const host = document.getElementById("lightbox-score-bubble");
  const wrap = document.getElementById("lightbox-judge");
  const chip = scoreBubbleChip();
  if (!host || !wrap || !chip || host.classList.contains("hidden")) return;
  const wrapRect = wrap.getBoundingClientRect();
  const chipRect = chip.getBoundingClientRect();
  const hostRect = host.getBoundingClientRect();
  const center = chipRect.left - wrapRect.left + chipRect.width / 2;
  const half = hostRect.width / 2;
  const pad = 8;
  const minLeft = pad + half;
  const maxLeft = wrapRect.width - pad - half;
  const left = maxLeft < minLeft
    ? wrapRect.width / 2
    : Math.max(minLeft, Math.min(maxLeft, center));
  host.style.left = Math.round(left) + "px";
  host.style.bottom = Math.round(wrapRect.bottom - chipRect.top + 8) + "px";
  const arrow = host.querySelector(".arrow");
  if (arrow) arrow.style.left = Math.round(hostRect.width / 2 + (center - left) - 7) + "px";
}

function openScoreBubble(band) {
  const host = document.getElementById("lightbox-score-bubble");
  const values = bandExactChoices(band);
  if (!host || !values.length) return;
  const picked = exactInBand(state.judge.exact, band) ? Number(state.judge.exact) : null;
  host.innerHTML = `
    <span class="cap">具体分（再点一下取消）</span>
    <div class="row">${values.map((value) =>
      `<button type="button" data-exact="${value}"${value === picked ? ' class="on"' : ""}>${value}</button>`
    ).join("")}</div>
    <i class="arrow"></i>`;
  scoreBubbleBand = band;
  host.classList.remove("hidden");
  placeScoreBubble();
}

function closeScoreBubble() {
  const host = document.getElementById("lightbox-score-bubble");
  if (host) host.classList.add("hidden");
  scoreBubbleBand = "";
}

/* 点一下档位 = 选它，同时弹出它的具体分气泡；再点一下同一档 = 收起气泡 */
function chooseBand(band) {
  state.judge.band = band || "";
  // 换档位后原来挑的具体分就不在区间里了，直接作废，别把越界的分提交上去
  if (!exactInBand(state.judge.exact, state.judge.band)) state.judge.exact = null;
  renderLightboxBandPicker();
  if (scoreBubbleBand === state.judge.band) closeScoreBubble();
  else openScoreBubble(state.judge.band);
}

/* ── 全屏审判 ──────────────────────────────────── */
function judgeIndexNow() {
  return (state.scoreItems || []).findIndex(
    (row) => String(row.id) === String((state.currentScoreItem && state.currentScoreItem.id) || "")
  );
}

/* 位置按「今天推给你的这一批」算，不报整库序号：库里一万多张，报全局位置只会让人
   以为今天还要评一万多张。今日总量 = 今天已评 + 当前还推着的，也就是配额的日总量。
   待审判列表里评过的会被摘掉，所以用今日已评把列表序号补回这批的绝对位置。 */
function judgePositionText() {
  const list = state.scoreItems || [];
  const idx = judgeIndexNow();
  if (idx < 0) return "";
  const counts = state.scoreCounts || {};
  const done = counts.done || 0;
  if (state.scoreView !== "pending") {
    // 已评审 / 全部视图里列表本身就是整库顺序，序号即位置
    return `第 ${idx + 1} / ${list.length} 张\n已评 ${done} 张`;
  }
  const quota = state.scoreQuota;
  const row = list[idx];
  if (!quota) {
    const total = counts.pending || list.length;
    return `第 ${idx + 1} / ${total} 张`;
  }
  const used = quota.used || 0;
  const lines = [];
  const catKey = (row && row.review_category) || "";
  const cat = (quota.categories || []).find((item) => item.key === catKey);
  if (cat) {
    const inCat = list.filter((item) => item.review_category === catKey);
    const catIdx = inCat.findIndex((item) => String(item.id) === String(row.id));
    if (catIdx >= 0) {
      lines.push(`${catKey} 第 ${Math.min(cat.used + catIdx + 1, cat.quota)} / ${cat.quota} 张`);
    }
  }
  lines.push(`今日已评 ${used} / ${quota.daily_total} 张`);
  return lines.join("\n");
}

/* 分档选择直接带上分数：判过就用专家改的结果，没判过就用 AI 的（标签不标准时按模型数值落档） */
function fillJudge(item) {
  state.currentScoreItem = item;
  // 审判档按条目各自的分档版本渲染：新旧结果混排不粘错档
  if (item.score_bands && item.score_bands.length) state.reviewBands = item.score_bands;
  const review = item.my_review;
  const reviewedBand = normalizeReviewBand((review && review.score_label_fixed) || "");
  const aiBand = normalizeReviewBand(item.ai_score_label);
  const markBand = state.reviewBands.includes(aiBand) ? aiBand : (bandByScore(item.ai_score_total) || "");
  const baseBand = reviewedBand || markBand;
  state.judge.band = baseBand;
  state.judge.baseBand = baseBand;
  state.judge.reviewed = !!review;
  state.judge.aiBand = markBand;
  state.judge.aiScore = item.ai_score_total;
  // 上次自己挑过的具体分带回来（越界的丢掉；老数据里的 87.5 这类半分数也留着，别把人的修正弄没）
  const priorExact = review && review.score_value_fixed != null ? review.score_value_fixed : null;
  state.judge.exact = exactInBand(priorExact, baseBand) ? Number(priorExact) : null;
  closeScoreBubble();
  renderLightboxBandPicker();
}

/* 点卡片 → 直接进全屏灯箱，中间那层审判台已经取消 */
async function openJudge(itemId) {
  // 列表里已经有这张的全部字段，直接用，别再多跑一趟接口（点开就是眨眼的事）
  const local = (state.scoreItems || []).find((row) => String(row.id) === String(itemId));
  if (local) {
    fillJudge(local);
    openJudgeLightbox();
    return;
  }
  const payload = await api("/api/score/items/" + itemId);
  state.reviewBands = payload.score_bands || state.reviewBands;
  fillJudge(payload.item);
  openJudgeLightbox();
}

function openJudgeLightbox() {
  const item = state.currentScoreItem;
  if (!item || !item.image_view_url) return;
  lockJudgeChrome();
  // 灯箱关掉 = 这次审判收摊：清掉当前作品、解锁被盖住的列表
  lightboxCloseHook = endJudgeSession;
  const box = document.getElementById("lightbox");
  const shown = document.getElementById("lightbox-image").getAttribute("src");
  if (!box.classList.contains("hidden") && shown === item.image_view_url) {
    // 翻页时图已经先换好了，别再挂一遍（会白闪一下），只刷新位置和档位
    refreshLightboxPos();
  } else {
    openLightbox(item.image_view_url, "作品原图", judgeLightboxNav());
  }
  renderLightboxBandPicker();
  prefetchJudgeNeighbor(1);
}

/* 把全屏切到这一张（档位、位置、图）：提交后立刻换下一张用，不等接口 */
function showJudgeItem(row) {
  fillJudge(row);
  setLightboxSource(row.image_view_url, "作品原图");
  refreshLightboxPos();
  prefetchJudgeNeighbor(1);
}

/* 灯箱翻页：先按本地列表把图换掉（不等接口），再把审判会话切到同一张，
   灯箱一直开着，接着在全屏里评下一张 */
function judgeLightboxNav() {
  const itemsNow = () => state.scoreItems || [];
  return {
    judge: true, // 标记来自评分审判：灯箱里显示分档评分条
    pos: judgePositionText,
    go: async (dir) => {
      if (itemNavBusy) return; // 上一张还在切，忽略这次，免得两次翻页互相覆盖
      const idx = judgeIndexNow();
      const row = idx < 0 ? null : itemsNow()[idx + dir];
      if (!row) {
        showToast(dir > 0 ? "已经是最后一张" : "已经是第一张");
        return;
      }
      setLightboxSource(row.image_view_url, "作品原图");
      refreshLightboxPos();
      const ok = await goJudgeNeighbor(dir, { fromLightbox: true });
      // 接口没跟上（网络问题）就把灯箱退回当前这一张，别看着新图改旧图
      const current = state.currentScoreItem;
      if (!ok && current) setLightboxSource(current.image_view_url, "作品原图");
      refreshLightboxPos();
    },
  };
}

let judgeSubmitting = false;

function setJudgeSubmitDisabled(disabled) {
  const submit = document.getElementById("lightbox-band-submit");
  if (submit) submit.disabled = !!disabled || !state.judge.band;
}

/* 全屏里能改的只有档位和档内具体分：档位没动、也没挑具体分 = 认同 AI 的分；
   动了档位或挑了具体分 = 「分数不准确」，两者一起提交。
   评语这一项在这套界面里不判，统一记「认同」，不把没表态当成不认同 */
async function submitJudge() {
  if (!state.currentScoreItem || judgeSubmitting) return;
  const band = (state.judge.band || "").trim();
  if (!band) {
    showToast("请选择你认为正确的分档");
    return;
  }
  const exact = exactInBand(state.judge.exact, band) ? Number(state.judge.exact) : null;
  const current = state.currentScoreItem;
  const itemId = current.id;
  // 下一张先在本地列表里找好：这张提交后就要从待审判列表里摘掉了
  const nextId = neighborId(state.scoreItems, itemId, 1);
  const nextRow = nextId
    ? (state.scoreItems || []).find((row) => String(row.id) === String(nextId))
    : null;
  closeScoreBubble();
  const disagree = band !== (state.judge.aiBand || "") || exact !== null;
  const review = {
    score_verdict: disagree ? "disagree" : "agree",
    score_label_fixed: disagree ? band : "",
    score_value_fixed: disagree ? exact : null,
    score_reason: "",
    comment_verdict: "agree",
    comment_fixed: "",
    comment_reason: "",
    // 审判显式绑定教师实际所见的 AI 预测；未知/越权预测 ID 服务端 409
    prediction_id: current.prediction_id || null,
  };
  judgeSubmitting = true;
  setJudgeSubmitDisabled(true);
  // 点了确认就把下一张顶上来（本地数据，不用等接口）：接口再慢也不会卡在上一张上，
  // 下一张的图也从这一刻开始下载
  const advance = !!nextRow && lightboxOpen();
  if (advance) showJudgeItem(nextRow);
  try {
    await api("/api/score/items/" + itemId + "/review", {
      method: "POST",
      body: JSON.stringify(review),
    });
  } catch (error) {
    // 没提交成功就把刚才那张退回来，别让人以为评过了
    if (advance) showJudgeItem(current);
    throw error;
  } finally {
    judgeSubmitting = false;
    setJudgeSubmitDisabled(false);
  }
  applyReviewLocally(itemId, review);
  // 「今日评审全部完成」= 待评审列表已经清空，而不是「当前这张之后没有下一张」：
  // 专家跳着评时，最后一张之后可能还有前面没评的，此时不算完成。
  const allReviewed =
    state.scoreView === "pending" && (state.scoreItems || []).length === 0;
  if (!nextRow) {
    showToast(allReviewed ? "已提交，今日评审全部完成" : "已提交，本批已评完");
    closeJudge();
  } else {
    // 提交这几秒里专家自己把全屏关了：别再把它弹回来
    if (!advance) return;
    showToast("已提交，下一张");
  }
  if (allReviewed) maybeShowDailyDone();
}

function lockJudgeChrome() {
  document.documentElement.classList.add("judge-open");
}

function unlockJudgeChrome() {
  document.documentElement.classList.remove("judge-open");
}

/* 灯箱关掉时的收尾：这次审判结束，页面回到列表 */
function endJudgeSession() {
  closeScoreBubble();
  unlockJudgeChrome();
  state.currentScoreItem = null;
}

function closeJudge() {
  if (lightboxOpen()) { closeLightbox(); return; } // 关灯箱会走到 endJudgeSession
  endJudgeSession();
}

/* 灯箱里的分档条：点档位 = 选中并弹出具体分气泡，确认按钮提交并直接翻下一张 */
const lightboxBands = document.getElementById("lightbox-bands");
if (lightboxBands) {
  lightboxBands.addEventListener("click", (event) => {
    const chip = event.target.closest(".jq-band-chip");
    if (!chip) return;
    chooseBand(chip.dataset.band);
  });
}
/* 气泡里点一个具体分 = 选中它（再点一下已选的那个 = 取消具体分） */
const lightboxScoreBubble = document.getElementById("lightbox-score-bubble");
if (lightboxScoreBubble) {
  lightboxScoreBubble.addEventListener("click", (event) => {
    const button = event.target.closest("[data-exact]");
    if (!button) return;
    const value = Number(button.dataset.exact);
    const picked = exactInBand(state.judge.exact, state.judge.band) && Number(state.judge.exact) === value;
    state.judge.exact = picked ? null : value;
    renderLightboxBandPicker();
    closeScoreBubble();
  });
}
/* 点到别处（图、按钮、空白）就把气泡收起来，别让它挂在那儿挡图 */
document.addEventListener("pointerdown", (event) => {
  if (!scoreBubbleBand) return;
  if (event.target.closest && event.target.closest("#lightbox-score-bubble, #lightbox-bands")) return;
  closeScoreBubble();
}, true);
/* 转屏 / 改窗口大小后按钮位置变了，气泡跟着重新贴回去 */
window.addEventListener("resize", () => {
  if (scoreBubbleBand) placeScoreBubble();
});
const lightboxBandSubmit = document.getElementById("lightbox-band-submit");
if (lightboxBandSubmit) {
  lightboxBandSubmit.addEventListener("click", async () => {
    try { await submitJudge(); } catch (error) { showToast(error.message); }
  });
}

/* ── 完成今日评审的祝贺弹窗 ──────────────────────
   今天推给这位专家的待评审全部评完后弹一次：今天评了多少张、
   与 AI 分档相比同档 / 差 1 档 / 差 2 档 / 差 3 档以上各多少。 */
/* 一行分档差：名称 + 占比条 + 数量/百分比 */
function summaryBar(name, count, total, color) {
  const pct = total > 0 ? Math.round((count / total) * 100) : 0;
  return `<div class="summary-bar-row">
    <span class="name">${escapeHtml(name)}</span>
    <span class="track"><span class="fill" style="width:${pct}%;background:${color}"></span></span>
    <span class="num">${escapeHtml(count)}<small>${pct}%</small></span>
  </div>`;
}

/* 一张「今日 / 累计」卡片：总张数 + 认同/修改 + 分档差条 */
function summaryCard(title, block, isToday) {
  const data = block || {};
  const diff = data.band_diff || {};
  const total = data.reviewed || 0;
  return `<section class="summary-card${isToday ? " is-today" : ""}">
    <div class="summary-card-head">
      <span class="label">${escapeHtml(title)}</span>
      <span class="total">${escapeHtml(total)}<small>张</small></span>
    </div>
    <div class="summary-pills">
      <span class="summary-pill">认同 ${escapeHtml(data.agree_count || 0)}</span>
      <span class="summary-pill is-change">修改 ${escapeHtml(data.changed_count || 0)}</span>
    </div>
    <div class="summary-bars">
      ${summaryBar("同档", diff.same || 0, total, "#0f766e")}
      ${summaryBar("差 1 档", diff.diff1 || 0, total, "#d97706")}
      ${summaryBar("差 2 档", diff.diff2 || 0, total, "#ea580c")}
      ${summaryBar("差 3 档以上", diff.diff3plus || 0, total, "#b91c1c")}
    </div>
  </section>`;
}

function dailyDoneHtml(payload) {
  const total = payload.total || {};
  return `
    ${summaryCard("今日", payload.today, true)}
    <p class="summary-foot">累计已评 ${escapeHtml(total.reviewed || 0)} 张 · 累计修改 ${escapeHtml(total.changed_count || 0)} 张</p>
  `;
}

/* 前台「我的总结」：今日 + 累计都展开，专家随时能看自己的评审情况 */
function mySummaryHtml(payload) {
  const total = payload.total || {};
  if (!total.reviewed) {
    return '<div class="summary-empty">还没有评审记录，评完第一张后再来看看。</div>';
  }
  return summaryCard("今日", payload.today, true) + summaryCard("累计", payload.total, false);
}

async function openMySummary() {
  const overlay = document.getElementById("my-summary-overlay");
  const body = document.getElementById("my-summary-body");
  if (!overlay || !body) return;
  body.innerHTML = '<p class="hint">正在统计…</p>';
  overlay.classList.remove("hidden");
  try {
    const payload = await api("/api/score/my-summary");
    body.innerHTML = mySummaryHtml(payload);
  } catch (error) {
    body.innerHTML = `<div class="error">${escapeHtml(error.message)}</div>`;
  }
}

async function maybeShowDailyDone() {
  if (state.dailyDoneShown) return;
  try {
    const payload = await api("/api/score/my-summary");
    if (!payload || !payload.today || !payload.today.reviewed) return;
    const overlay = document.getElementById("daily-done-overlay");
    const body = document.getElementById("daily-done-body");
    if (!overlay || !body) return;
    state.dailyDoneShown = true;
    body.innerHTML = dailyDoneHtml(payload);
    overlay.classList.remove("hidden");
  } catch (error) {
    // 总结弹窗失败不影响评审本身
  }
}

const dailyDoneClose = document.getElementById("daily-done-close");
if (dailyDoneClose) {
  dailyDoneClose.addEventListener("click", () => {
    document.getElementById("daily-done-overlay").classList.add("hidden");
  });
}
const dailyDoneOverlay = document.getElementById("daily-done-overlay");
if (dailyDoneOverlay) {
  dailyDoneOverlay.addEventListener("click", (event) => {
    if (event.target.id === "daily-done-overlay") event.currentTarget.classList.add("hidden");
  });
}

/* 前台「我的总结」入口：首页和评分评审页各一个按钮 */
["my-summary", "score-summary"].forEach((id) => {
  const button = document.getElementById(id);
  if (button) button.addEventListener("click", openMySummary);
});

const mySummaryClose = document.getElementById("my-summary-close");
if (mySummaryClose) {
  mySummaryClose.addEventListener("click", () => {
    document.getElementById("my-summary-overlay").classList.add("hidden");
  });
}
const mySummaryOverlay = document.getElementById("my-summary-overlay");
if (mySummaryOverlay) {
  mySummaryOverlay.addEventListener("click", (event) => {
    if (event.target.id === "my-summary-overlay") event.currentTarget.classList.add("hidden");
  });
}
