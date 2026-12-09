/* 画种类别：本地评分模型不识别画种，分类由管理员上传/手动指派。
 * 提供上传选择器填充与问题列表的画种下拉（PUT /api/admin/score-items/{id}/category）。 */
(function () {
  "use strict";

  // 与服务端 REVIEW_CATEGORIES 一致；正常情况用 /api/presets 的 review_categories
  const FALLBACK_CATEGORIES = [
    "素描头像", "素描静物", "色彩静物", "色彩风景", "单人速写", "多人速写", "场景速写",
  ];

  function categories(presets) {
    const list = presets && presets.review_categories;
    return Array.isArray(list) && list.length ? list : FALLBACK_CATEGORIES;
  }

  function fillScoreCategory(selectEl, presets) {
    if (!selectEl) return;
    const opts = ['<option value="" selected disabled>请选择画种</option>']
      .concat(categories(presets).map((label) => `<option value="${label}">${label}</option>`));
    selectEl.innerHTML = opts.join("");
  }

  function categoryCell(row, presets) {
    const current = categories(presets).includes(row.art_type_cn) ? row.art_type_cn : "";
    const opts = ['<option value=""' + (current ? "" : " selected") + '>未分类</option>']
      .concat(categories(presets).map((label) =>
        `<option value="${label}"${label === current ? " selected" : ""}>${label}</option>`));
    return `<select data-category-for="${row.id}">${opts.join("")}</select>`;
  }

  function bindCategorySelects(tbody, deps) {
    // deps: {api, presets, onDone, onError}
    tbody.querySelectorAll("[data-category-for]").forEach((select) => {
      select.addEventListener("change", async () => {
        const value = select.value;
        if (!value) { select.value = select.dataset.prev || ""; return; }
        select.disabled = true;
        try {
          await deps.api(`/api/admin/score-items/${select.dataset.categoryFor}/category`, {
            method: "PUT",
            body: JSON.stringify({ review_category: value }),
          });
          // PUT 已提交：新值成为基准，先恢复可用再刷新列表
          select.dataset.prev = value;
          select.disabled = false;
          try {
            deps.onDone && await deps.onDone();
          } catch (refreshError) {
            select.value = select.dataset.prev;
            deps.onError && deps.onError(refreshError);
          }
        } catch (error) {
          select.value = select.dataset.prev || "";
          select.disabled = false;
          deps.onError && deps.onError(error);
        }
      });
      select.dataset.prev = select.value;
    });
  }

  window.ScoringCategoryUI = { categories, fillScoreCategory, categoryCell, bindCategorySelects };
})();
