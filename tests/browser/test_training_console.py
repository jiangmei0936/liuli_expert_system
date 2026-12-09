#!/usr/bin/env python3
"""训练数据中心 + 旧评价台 的浏览器交互回归（staging 隔离环境）。

用法: /tmp/pw-venv/bin/python tests/browser/test_training_console.py \
        [--base-url http://127.0.0.1:18091] [--password-file ...] \
        [--out-dir /tmp/liuli-ui-results] [--shots-dir /tmp/release_smoke/shots]
依赖: 隔离预览容器 liuli-ui-review（默认直连 18091，不经代理）。
所有危险 POST 一律 route mock 并记录；catch-all 兜底拦截未专门 mock 的
写请求（POST/PUT/PATCH/DELETE），测试结束断言零泄漏。
慢请求竞态一律用浏览器侧 fetch 延迟（__delays，非阻塞 setTimeout），
不在 route 里 time.sleep——可证实 A 发出未完成时 B 已完成。
"""
import argparse, json, os, sys, time
import requests
from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--base-url", default="http://127.0.0.1:18091")
ap.add_argument("--password-file", default="/tmp/liuli-ui-work/.admin-pass")
ap.add_argument("--out-dir", default="/tmp/liuli-ui-results")
ap.add_argument("--shots-dir", default="/tmp/release_smoke/shots")
ap.add_argument("--chrome",
                default="/root/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome")
ARGS = ap.parse_args()

BASE = ARGS.base_url.rstrip("/")
API = BASE
CHROME = ARGS.chrome
ADMIN_PASS = open(ARGS.password_file).read().strip()
SHOTS = ARGS.shots_dir
OUT = ARGS.out_dir
os.makedirs(SHOTS, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

# 浏览器内 fetch 延迟注入：页面脚本查 window.__delays 决定是否延迟。
# route 层立即 fulfill，重叠完全发生在浏览器侧，可证明"晚到响应"。
DELAY_INIT = """
window.__delays = window.__delays || [];
(function () {
  const orig = window.fetch;
  window.fetch = function (input, init) {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    const method = (init && init.method) || (input && input.method) || "GET";
    for (const d of window.__delays) {
      if (d.used) continue;
      if (url.includes(d.match) &&
          (!d.method || d.method.toUpperCase() === method.toUpperCase())) {
        if (d.once) d.used = true;
        return new Promise(function (resolve) {
          setTimeout(resolve, d.ms);
        }).then(function () { return orig(input, init); });
      }
    }
    return orig(input, init);
  };
})();
"""

MODEL = "model_" + "a" * 32
CAND = "candidate_" + "b" * 32
DEP_A = "deployment_" + "c" * 32
DEP_B = "deployment_" + "d" * 32
PLAN_SHA = "f" * 64

results = []
def check(name, cond, extra=""):
    results.append({"name": name, "ok": bool(cond), "extra": extra})
    print(("PASS " if cond else "FAIL ") + name + ((" | " + extra) if extra else ""))

def login_ctx(p):
    s = requests.post(API + "/api/admin/auth/login",
                      json={"username": "admin", "password": ADMIN_PASS})
    b = p.chromium.launch(executable_path=CHROME)
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_cookies([{"name": "eval_admin_session",
                      "value": s.cookies["eval_admin_session"],
                      "domain": "127.0.0.1", "path": "/"}])
    return b, ctx

def new_page(ctx, posts, leaks):
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.add_init_script(DELAY_INIT)

    # 兜底写守卫（先注册，后注册的具体 mock 优先匹配）：
    # 除只读的 selection/preview，任何未专门 mock 的写请求都被拦截并记 leak。
    def catch_all(route):
        req = route.request
        if req.method in ("POST", "PUT", "PATCH", "DELETE") and "/api/" in req.url:
            leaks.append((req.method, req.url))
            route.fulfill(status=200, content_type="application/json",
                          body='{"ok":true,"_intercepted_unexpected_write":true}')
        else:
            route.continue_()
    pg.route("**/*", catch_all)

    def recorder(route):
        posts.append((route.request.method, route.request.url,
                      route.request.post_data or ""))
        route.fulfill(status=200, content_type="application/json",
                      body='{"ok":true,"job":{"id":"job_mock000001"},"dataset":{"id":"ds1","name":"v1"}}')
    # 危险 mutation 全部拦在 route 层，绝不到真实后端
    for pat in ["**/api/admin/training/jobs", "**/api/admin/training/jobs/*/cancel",
                "**/api/admin/training/datasets", "**/api/admin/training/models/*/candidates",
                "**/api/admin/training/candidates/*/stop", "**/api/admin/training/candidates/*/publish",
                "**/api/admin/training/deployments/*/rollback", "**/api/admin/training/models/*/delete",
                "**/api/admin/training/candidates/*/trial", "**/api/admin/training/feedback/*/adjudicate",
                "**/api/admin/training/selection/preview",
                "**/api/admin/score-items/bulk-delete", "**/api/admin/generate-items/bulk-delete",
                "**/api/admin/scoring-service", "**/api/admin/score-items/retry-failed"]:
        pg.route(pat, lambda route, request: recorder(route)
                 if request.method in ("POST", "PUT", "DELETE")
                 else route.continue_())
    return pg

def set_delays(pg, delays):
    """立即生效 + 后续导航仍生效（init script 每次 document 创建重放）。"""
    pg.evaluate("(ds)=>{window.__delays=ds;}", delays)
    pg.add_init_script("window.__delays = " + json.dumps(delays) + ";")

# 冻结 taxonomy：与项目八档/画种/来源口径一致，不得凭空造类目
FIX_CATEGORY, FIX_LABEL, FIX_SOURCE = "素描头像", "80-84", "expert"

def sample(sid):
    return {"id": sid, "category": FIX_CATEGORY, "label": FIX_LABEL,
            "source_group": FIX_SOURCE, "initial_split": "train",
            "eligible": True, "quality_status": "valid"}

def fixture_samples(ids, total=None):
    return {"items": [sample(i) for i in ids], "total": total or len(ids)}

def lifecycle_payload(cands):
    return {
        "controller": {"reachable": True, "backend_consistent": True,
                       "active_backend_ok": True},
        "current": {"id": DEP_A, "model_id": "art-score-clip", "model_version": "1",
                    "service_url": "http://scorer:8011", "state": "active"},
        "history": [
            {"id": DEP_A, "model_id": "art-score-clip", "model_version": "1",
             "service_url": "http://scorer:8011", "state": "active",
             "activated_at": "2026-01-01T00:00:00Z"},
            {"id": DEP_B, "model_id": MODEL, "model_version": "9",
             "service_url": "http://scorer-old:8011", "state": "retired",
             "activated_at": "2025-01-01T00:00:00Z"},
        ],
        "candidates": cands,
    }

def ready_candidate():
    return {"id": CAND, "model_key": MODEL, "state": "ready", "trial_count": 1,
            "can_publish": True, "can_stop": True, "publish_blockers": [],
            "stop_blockers": [], "service_url": "http://cand:8021"}

def goto_training(pg, view="overview"):
    pg.goto(BASE + "/admin/training?view=" + view)
    pg.wait_for_selector("#console:not(.hidden)", timeout=10000)
    pg.wait_for_timeout(900)

def main():
    with sync_playwright() as p:
        b, ctx = login_ctx(p)
        posts = []
        leaks = []   # 未专门 mock 的写请求（测试末断言为空）
        pg = new_page(ctx, posts, leaks)

        # ── 1. 七视图导航：每次仅 1 panel、URL 同步、deep-link/前进后退 ──
        for v in ["overview", "monitor", "feedback", "samples", "datasets", "jobs", "models"]:
            goto_training(pg, v)
            vis = pg.eval_on_selector_all("[data-panel]:not(.hidden)",
                                          "els=>els.map(e=>e.dataset.panel)")
            check(f"nav deep-link {v}", vis == [v] and ("view=" + v) in pg.url)
        pg.click('.nav [data-view="samples"]'); pg.wait_for_timeout(400)
        pg.click('.nav [data-view="jobs"]'); pg.wait_for_timeout(400)
        pg.go_back(); pg.wait_for_timeout(500)
        check("nav back -> samples", "view=samples" in pg.url and
              pg.eval_on_selector_all("[data-panel]:not(.hidden)",
                                      "els=>els.map(e=>e.dataset.panel)") == ["samples"])
        pg.go_forward(); pg.wait_for_timeout(500)
        check("nav forward -> jobs", "view=jobs" in pg.url)
        aria = pg.eval_on_selector('.nav [data-view="jobs"]', "b=>b.getAttribute('aria-current')")
        check("aria-current", aria == "page")
        pg.reload(); pg.wait_for_selector("#console:not(.hidden)"); pg.wait_for_timeout(800)
        check("reload keeps jobs", "view=jobs" in pg.url and
              pg.eval_on_selector_all("[data-panel]:not(.hidden)",
                                      "els=>els.map(e=>e.dataset.panel)") == ["jobs"])
        goto_training(pg, "overview")
        pg.screenshot(path=SHOTS + "/after_overview.png")
        goto_training(pg, "monitor")
        check("monitor subtitle cumulative",
              "本次上线以来" in pg.text_content("#page-sub"))

        # ── 2. 抽屉：Esc / 焦点 ──
        goto_training(pg, "samples")
        pg.wait_for_selector("#sample-grid .sample-card", timeout=10000)
        pg.click("#sample-grid .sample-card")
        pg.wait_for_selector("dialog#drawer[open]", timeout=6000)
        check("drawer opens + focus inside",
              pg.evaluate("document.getElementById('drawer').contains(document.activeElement)"))
        check("drawer locks scroll", pg.evaluate("document.body.style.overflow") == "hidden")
        pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
        check("Esc closes drawer", not pg.eval_on_selector("#drawer", "d=>d.open"))
        # 背板关闭：点 dialog 自身（body 区域外）
        pg.click("#sample-grid .sample-card")
        pg.wait_for_selector("dialog#drawer[open]")
        pg.mouse.click(10, 400); pg.wait_for_timeout(300)
        check("backdrop closes drawer", not pg.eval_on_selector("#drawer", "d=>d.open"))

        # ── 3. 筛选：改动不发 GET，提交/Enter 恰好 1 GET ──
        reqs = []
        pg.on("request", lambda r: reqs.append(r.url)
              if "/api/admin/training/samples?" in r.url else None)
        pg.select_option('#sample-filters [data-filter="origin"]', "feedback")
        pg.fill('#sample-filters [data-filter="q"]', "abc")
        pg.wait_for_timeout(500)
        check("select/input change -> 0 GET", len(reqs) == 0)
        pg.click("#filter-apply"); pg.wait_for_timeout(700)
        check("apply -> exactly 1 GET", len(reqs) == 1)
        pg.fill('#sample-filters [data-filter="q"]', "xyz")
        pg.press('#sample-filters [data-filter="q"]', "Enter"); pg.wait_for_timeout(700)
        check("Enter -> exactly 1 GET", len(reqs) == 2)
        pg.click("#filter-reset"); pg.wait_for_timeout(600)
        check("reset -> 1 GET + filters cleared",
              len(reqs) == 3 and pg.eval_on_selector('#sample-filters [data-filter="q"]', "i=>i.value") == "")

        # ── 4. 冻结用例：跨筛选 union、previewVersion 守卫 ──
        posts.clear()
        pg.unroute("**/api/admin/training/selection/preview")
        preview_posts = []
        def mock_preview(route):
            body = json.loads(route.request.post_data or "{}")
            preview_posts.append(body)
            if "filters" in body:
                ids = ["sample-1", "sample-10", "sample-11"]  # 筛选内可训练集合
            else:
                ids = body.get("sample_ids") or []
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "sample_ids": ids,
                "summary": {"total": len(ids), "unique_images": len(ids),
                            "eligible": len(ids), "category": {FIX_CATEGORY: len(ids)},
                            "label": {FIX_LABEL: len(ids)}, "split": {"train": len(ids)},
                            "source_group": {FIX_SOURCE: len(ids)}},
                "duplicates": []}))
        pg.route("**/api/admin/training/selection/preview", mock_preview)
        pg.route("**/api/admin/training/samples?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(fixture_samples(
                ["sample-1", "sample-10", "sample-11"]
                if "q=sample-1" in r.request.url else
                ["sample-%d" % i for i in range(12)], total=12))))
        pg.route("**/api/admin/training/selection/changes**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body='{"reference":{"id":"B0","name":"B0"},"counts":{},"new_eligible_sample_ids":[]}'))
        def datasets_route(r):
            if r.request.method == "GET":
                r.fulfill(status=200, content_type="application/json", body='{"items":[]}')
            else:
                posts.append((r.request.method, r.request.url, r.request.post_data or ""))
                r.fulfill(status=200, content_type="application/json",
                          body='{"dataset":{"id":"ds1","name":"v1"}}')
        pg.route("**/api/admin/training/datasets", datasets_route)
        goto_training(pg, "samples")
        pg.wait_for_selector("#sample-grid .sample-card")
        pg.click("#btn-select-mode")
        # 勾选 sample-0
        pg.check('#sample-grid .pick-check[value="sample-0"]')
        # 切筛选 q=sample-1 并应用（1 GET），picked 保留
        pg.fill('#sample-filters [data-filter="q"]', "sample-1")
        pg.click("#filter-apply")
        pg.wait_for_selector('#sample-grid .pick-check[value="sample-10"]')
        check("picked survives filter", "已选 1 条" in pg.text_content("#selection-count"))
        pg.click("#sel-all")
        pg.wait_for_selector("#selection-preview:not(.hidden)", timeout=6000)
        check("cross-filter union: preview POST 4 ids",
              preview_posts and preview_posts[-1].get("sample_ids") ==
              ["sample-0", "sample-1", "sample-10", "sample-11"],
              str(preview_posts[-1] if preview_posts else None))
        check("UI total = 4", "共 4 条" in pg.text_content("#selection-preview"))
        pg.screenshot(path=SHOTS + "/after_samples_selection.png")
        # 勾掉 sample-1 → 旧预览隐藏 + 确认发布禁用
        pg.uncheck('#sample-grid .pick-check[value="sample-1"]')
        pg.wait_for_timeout(300)
        check("uncheck hides preview",
              "hidden" in (pg.get_attribute("#selection-preview", "class") or ""))
        check("confirm publish disabled after change",
              pg.eval_on_selector("#btn-publish", "b=>b.disabled"))
        pg.click("#sel-preview")
        pg.wait_for_selector("#selection-preview:not(.hidden)", timeout=6000)
        check("re-preview sends remaining 3 ids",
              preview_posts[-1].get("sample_ids") == ["sample-0", "sample-10", "sample-11"])
        check("publish enabled on fresh preview",
              not pg.eval_on_selector("#btn-publish", "b=>b.disabled"))
        # 零选择：禁用原因可见
        pg.click("#sel-clear")
        check("zero selection disables preview+publish",
              pg.eval_on_selector("#sel-preview", "b=>b.disabled") and
              pg.eval_on_selector("#btn-publish-open", "b=>b.disabled"))
        ds_posts = [u for m, u, _ in posts if u.endswith("/datasets")]
        check("no publish POST happened", len(ds_posts) == 0)

        # ── 4b. 慢预览立即失效 / pending 清空 / 发布期间全字段锁定 ──
        pg.check('#sample-grid .pick-check[value="sample-1"]')
        set_delays(pg, [{"match": "selection/preview", "ms": 800, "once": True}])
        pg.click("#sel-preview")
        pg.wait_for_timeout(200)  # 响应未回：旧预览必须已隐藏（不得显示"选4旧分布"）
        check("slow re-preview hides old preview",
              "hidden" in (pg.get_attribute("#selection-preview", "class") or ""))
        check("confirm disabled during pending preview",
              pg.eval_on_selector("#btn-publish", "b=>b.disabled"))
        pg.wait_for_selector("#selection-preview:not(.hidden)", timeout=5000)
        check("preview fresh after response",
              not pg.eval_on_selector("#btn-publish", "b=>b.disabled"))
        # pending 期间清空：0 选后预览/发布保持禁用，晚到响应不得复燃
        set_delays(pg, [{"match": "selection/preview", "ms": 800, "once": True}])
        pg.click("#sel-preview")
        pg.wait_for_timeout(150)
        pg.click("#sel-clear")
        check("clear during pending -> preview disabled",
              pg.eval_on_selector("#sel-preview", "b=>b.disabled"))
        pg.wait_for_timeout(1000)
        check("late preview response does not re-enable",
              pg.eval_on_selector("#sel-preview", "b=>b.disabled") and
              "hidden" in (pg.get_attribute("#selection-preview", "class") or ""))
        # 发布 POST pending：发布字段/参照/筛选/翻页/集合控件全部锁定
        pg.check('#sample-grid .pick-check[value="sample-1"]')
        pg.click("#btn-publish-open")
        pg.wait_for_selector("#selection-preview:not(.hidden)", timeout=5000)
        pg.fill("#pub-name", "v-lock")
        posts.clear()
        set_delays(pg, [{"match": "/api/admin/training/datasets", "method": "POST",
                         "ms": 900, "once": True}])
        pg.click("#btn-publish")
        pg.wait_for_timeout(200)
        locked_ids = ["sel-clear", "sel-reference", "btn-select-mode", "btn-publish-cancel",
                      "pub-name", "pub-mode", "pub-train", "pub-val", "pub-test",
                      "pub-seed", "pub-protect", "filter-apply", "filter-reset",
                      "page-prev", "page-next", "sel-page", "sel-all"]
        locked = all(pg.eval_on_selector("#" + i, "e=>e.disabled") for i in locked_ids)
        check("publish pending locks all fields", locked,
              str([i for i in locked_ids
                   if not pg.eval_on_selector("#" + i, "e=>e.disabled")]))
        pg.wait_for_timeout(1100)
        ds_posts = [u for m, u, _ in posts if u.endswith("/datasets")]
        check("publish -> exactly 1 POST", len(ds_posts) == 1)
        check("fields restored after publish",
              not pg.eval_on_selector("#pub-name", "e=>e.disabled"))
        # 取消发布面板：不产生任何 datasets POST
        posts.clear()
        pg.check('#sample-grid .pick-check[value="sample-1"]')
        pg.click("#btn-publish-open")
        pg.wait_for_timeout(600)
        pg.click("#btn-publish-cancel")
        pg.wait_for_timeout(300)
        check("publish cancel -> 0 POST",
              not [u for m, u, _ in posts if u.endswith("/datasets")])
        set_delays(pg, [])

        # 样本列表 GET 失败：旧行清空且筛选/翻页/批量圈选不可操作，可见重试
        pg.route("**/api/admin/training/samples?**", lambda r: r.fulfill(
            status=500, content_type="application/json", body='{"detail":"boom"}'))
        pg.click("#refresh"); pg.wait_for_timeout(700)
        check("samples error clears grid",
              pg.eval_on_selector_all("#sample-grid .sample-card", "e=>e.length") == 0)
        check("samples error disables controls",
              pg.eval_on_selector("#filter-apply", "e=>e.disabled") and
              pg.eval_on_selector("#page-prev", "e=>e.disabled") and
              pg.eval_on_selector("#sel-all", "e=>e.disabled"))
        check("samples error shows retry",
              "重试" in pg.text_content("#samples-status"))

        # ── 5. 数据集/模型详情：嵌套点击不收起 ──
        pg.unroute("**/api/admin/training/datasets")
        pg.route("**/api/admin/training/datasets", lambda r, req:
            r.fulfill(status=200, content_type="application/json", body=json.dumps({
                "items": [{"id": "ds1", "name": "B0", "state": "published",
                           "created_at": "2026-01-01T00:00:00Z",
                           "summary": {"total": 4, "unique_images": 4, "eligible": 4}}]}))
            if req.method == "GET" else r.fulfill(status=200, body='{"dataset":{}}'))
        pg.route("**/api/admin/training/datasets/ds1", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "dataset": {"id": "ds1", "state": "published", "manifest_sha256": "ab" * 32,
                            "created_at": "2026-01-01T00:00:00Z", "summary": {},
                            "selection": {}, "members": [{"sample_id": "sample-0",
                            "split": "train", "category": FIX_CATEGORY, "label": FIX_LABEL,
                            "annotation_id": "cd" * 16}]}})))
        goto_training(pg, "datasets")
        pg.wait_for_selector("#datasets-list .item button")
        pg.click("#datasets-list .item button")
        pg.wait_for_selector("#datasets-list .detail h3", timeout=6000)
        pg.click("#datasets-list .detail h3")
        pg.wait_for_timeout(300)
        check("dataset detail h3 click stays open",
              pg.is_visible("#datasets-list .detail"))
        check("dataset expand aria", pg.eval_on_selector(
            "#datasets-list .item button", "b=>b.getAttribute('aria-expanded')") == "true")
        pg.screenshot(path=SHOTS + "/after_datasets_detail.png")
        # 刷新保留展开状态，内容按新响应更新
        pg.click("#refresh"); pg.wait_for_timeout(900)
        check("dataset stays expanded after refresh",
              pg.is_visible("#datasets-list .detail"))

        # ── 6. 生命周期：mock 概览 + dialog 流 ──
        pg.route("**/api/admin/training/lifecycle", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(lifecycle_payload([ready_candidate()]))))
        pg.route("**/api/admin/training/models", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "items": [{"id": MODEL, "name": "候选模型", "state": "evaluated",
                           "family": "siglip2_ordinal8_multisource", "protected": False,
                           "checkpoint_sha256": "ef" * 32,
                           "created_at": "2026-01-01T00:00:00Z", "metadata": {}}]})))
        pg.route("**/api/admin/training/models/*/delete-plan", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "plan": {"eligible": True, "blockers": [], "warnings": ["权重文件将进入回收窗口"],
                         "files": [{"relpath": "best.pt"}, {"relpath": "config.json"}],
                         "plan_sha256": PLAN_SHA}})))
        goto_training(pg, "models")
        pg.wait_for_selector("[data-action='publish']", timeout=8000)
        # 发布：取消 → 0 POST
        posts.clear()
        pg.click("[data-action='publish']")
        pg.wait_for_selector("dialog.confirm-dialog", timeout=8000)
        pg.click("dialog.confirm-dialog .confirm-actions button.ghost")
        pg.wait_for_timeout(300)
        check("publish cancel -> 0 POST",
              not [u for m, u, _ in posts if "/publish" in u])
        # 发布：错误 typed id → 确认禁用，无 POST
        pg.click("[data-action='publish']")
        pg.wait_for_selector("dialog.confirm-dialog")
        pg.fill("dialog.confirm-dialog .confirm-typed input", "wrong-id")
        pg.wait_for_timeout(200)
        check("wrong typed id keeps confirm disabled",
              pg.eval_on_selector("dialog.confirm-dialog .confirm-actions button.danger",
                                  "b=>b.disabled"))
        pg.fill("dialog.confirm-dialog .confirm-typed input", MODEL)
        pg.click("dialog.confirm-dialog .confirm-actions button.danger")
        pg.wait_for_timeout(700)
        pub = [json.loads(bd) for m, u, bd in posts if u.endswith("/publish")]
        check("publish POST CAS payload",
              pub and pub[0].get("confirm_model_id") == MODEL and
              pub[0].get("expected_deployment_id") == DEP_A, str(pub))
        pg.screenshot(path=SHOTS + "/after_models.png")
        # 回滚：typed + CAS
        posts.clear()
        pg.wait_for_selector("[data-action='rollback']", timeout=8000)
        pg.click("[data-action='rollback']")
        pg.wait_for_selector("dialog.confirm-dialog")
        pg.fill("dialog.confirm-dialog .confirm-typed input", MODEL)
        pg.click("dialog.confirm-dialog .confirm-actions button.danger")
        pg.wait_for_timeout(700)
        rb = [json.loads(bd) for m, u, bd in posts if "/rollback" in u]
        check("rollback payload", rb and rb[0].get("expected_deployment_id") == DEP_A, str(rb))
        # 停止：dialog 确认
        posts.clear()
        pg.click("[data-action='stop']")
        pg.wait_for_selector("dialog.confirm-dialog")
        pg.click("dialog.confirm-dialog .confirm-actions button.danger")
        pg.wait_for_timeout(700)
        check("stop POST fired", any("/stop" in u for _, u, _ in posts))
        # 模型详情刷新保留展开
        pg.click("#models-list .item button:has-text('详情')")
        pg.wait_for_selector("#models-list .detail", timeout=6000)
        pg.click("#refresh"); pg.wait_for_timeout(1200)
        check("model stays expanded after refresh",
              pg.is_visible("#models-list .detail"))
        # 发布 409：inline 错误、0 自动重试、CAS 不变
        pg.unroute("**/api/admin/training/candidates/*/publish")
        pg.route("**/api/admin/training/candidates/*/publish", lambda r: (
            posts.append((r.request.method, r.request.url, r.request.post_data or "")),
            r.fulfill(status=409, content_type="application/json",
                      body='{"detail":"deployment changed"}'))[1])
        posts.clear()
        pg.click("[data-action='publish']")
        pg.wait_for_selector("dialog.confirm-dialog")
        pg.fill("dialog.confirm-dialog .confirm-typed input", MODEL)
        pg.click("dialog.confirm-dialog .confirm-actions button.danger")
        pg.wait_for_timeout(700)
        pub409 = [json.loads(bd) for m, u, bd in posts if u.endswith("/publish")]
        check("409 inline + no auto retry + CAS unchanged",
              len(pub409) == 1 and
              pub409[0].get("expected_deployment_id") == DEP_A and
              "拒绝" in pg.text_content("dialog.confirm-dialog"),
              str(pub409))
        pg.screenshot(path=SHOTS + "/after_model_dialog.png")
        pg.click("dialog.confirm-dialog .confirm-actions button.ghost")
        pg.wait_for_timeout(300)
        # delete-plan 慢返回时离开视图：不弹删除确认、0 POST
        posts.clear()
        pg.route("**/api/admin/training/samples?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(fixture_samples(["sample-0"], total=1))))
        set_delays(pg, [{"match": "delete-plan", "ms": 900, "once": True}])
        if not pg.is_visible("#models-list .detail"):
            pg.click("#models-list .item button:has-text('详情')")
            pg.wait_for_selector("#models-list .detail", timeout=6000)
        pg.click("#models-list button:has-text('删除权重')")
        pg.wait_for_timeout(200)
        pg.click('.nav [data-view="samples"]')
        pg.wait_for_timeout(1200)
        check("leave during delete-plan -> no dialog",
              pg.eval_on_selector_all("dialog.confirm-dialog", "e=>e.length") == 0)
        check("no delete POST after leave",
              not [u for _, u, _ in posts if u.endswith("/delete")])
        pg.click('.nav [data-view="models"]')
        pg.wait_for_selector("#models-list .item", timeout=8000)
        set_delays(pg, [])
        # 删除权重：typed + plan_sha256
        posts.clear()
        if not pg.is_visible("#models-list .detail"):
            pg.click("#models-list .item button:has-text('详情')")
            pg.wait_for_selector("#models-list .detail", timeout=6000)
        pg.click("#models-list button:has-text('删除权重')")
        pg.wait_for_selector("dialog.confirm-dialog")
        check("delete dialog lists files",
              "best.pt" in pg.text_content("dialog.confirm-dialog"))
        pg.fill("dialog.confirm-dialog .confirm-typed input", MODEL)
        pg.click("dialog.confirm-dialog .confirm-actions button.danger")
        pg.wait_for_timeout(700)
        dele = [json.loads(bd) for m, u, bd in posts if u.endswith("/delete")]
        check("delete payload typed+plan_sha",
              dele and dele[0].get("confirm_model_id") == MODEL and
              dele[0].get("plan_sha256") == PLAN_SHA, str(dele))
        # 候选准备：dialog + 1 POST（删除流刷新过列表，详情可能已恢复展开）
        posts.clear()
        if not pg.is_visible("#models-list .detail"):
            pg.click("#models-list .item button:has-text('详情')")
            pg.wait_for_selector("#models-list .detail", timeout=6000)
        pg.click("#models-list button:has-text('部署候选')")
        pg.wait_for_selector("dialog.confirm-dialog")
        pg.click("dialog.confirm-dialog .confirm-actions button.primary")
        pg.wait_for_timeout(700)
        check("prepare POST fired once",
              len([u for _, u, _ in posts if u.endswith("/candidates")]) == 1)
        # 试评：取消选图 → 0 POST；null 点分不虚构
        posts.clear()
        pg.wait_for_selector("[data-action='trial']", timeout=8000)
        pg.click("[data-action='trial']")
        pg.wait_for_timeout(500)
        check("trial cancel -> 0 POST",
              not [u for _, u, _ in posts if "/trial" in u])
        # 试评真实上传：set_input_files → trial POST，行置忙，band 真实 point:null 不造分
        pg.unroute("**/api/admin/training/candidates/*/trial")
        pg.route("**/api/admin/training/candidates/*/trial", lambda r: (
            posts.append((r.request.method, r.request.url, r.request.post_data or "")),
            r.fulfill(status=200, content_type="application/json", body=json.dumps({
                "trial": {"result": {"model": {"id": MODEL, "version": "9"},
                    "data": {"total_score": {"label": FIX_LABEL}, "score": None}}}})))[1])
        posts.clear()
        set_delays(pg, [{"match": "/trial", "method": "POST", "ms": 700, "once": True}])
        pg.click("[data-action='trial']")
        pg.wait_for_timeout(150)
        pg.set_input_files("#lifecycle-trial-file", {
            "name": "probe.png", "mimeType": "image/png",
            "buffer": b"\x89PNG\r\n\x1a\n"})
        pg.wait_for_timeout(150)
        check("trial upload locks row buttons",
              pg.eval_on_selector("[data-action='trial']", "b=>b.disabled"))
        pg.wait_for_selector(".trial-card", timeout=6000)
        ttxt = pg.text_content(".trial-card")
        check("trial card real band / no fake point",
              FIX_LABEL in ttxt and "无点分" in ttxt, ttxt[:120])
        check("trial POST fired once",
              len([u for _, u, _ in posts if "/trial" in u]) == 1)
        set_delays(pg, [])

        # ── 7. 训练任务：离线禁用 + 表单分区 + 双击 1 POST ──
        pg.unroute("**/api/admin/training/jobs")
        posts.clear()
        pg.route("**/api/admin/training/trainer", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body='{"reachable":false,"error":"offline"}'))
        pg.route("**/api/admin/training/recipes", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "schema": {"properties": {
                    "epochs": {"type": "integer"}, "batch_size": {"type": "integer"},
                    "eval_batch_size": {"type": "integer"},
                    "learning_rate": {"type": "number"},
                    "device": {"enum": ["cpu", "cuda"]},
                    "weight_decay": {"type": "number"}, "patience": {"type": "integer"}}},
                "defaults": {"epochs": 8, "batch_size": 4, "eval_batch_size": 4,
                             "learning_rate": 0.0001, "device": "cuda",
                             "weight_decay": 0.01, "patience": 2}})))
        pg.route("**/api/admin/training/datasets", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"items":[]}'))
        pg.route("**/api/admin/training/jobs", lambda r:
            r.fulfill(status=200, content_type="application/json", body='{"items":[]}')
            if r.request.method == "GET" else
            (posts.append((r.request.method, r.request.url, r.request.post_data or "")),
             r.fulfill(status=200, content_type="application/json",
                       body='{"job":{"id":"job_mock000001","state":"queued","mode":"train","spec":{}}}'))[1])
        pg.route("**/api/admin/training/models", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"items":[]}'))
        goto_training(pg, "jobs")
        pg.wait_for_timeout(800)
        check("offline disables submit",
              pg.eval_on_selector("#job-submit", "b=>b.disabled") and
              "训练服务离线" in pg.text_content("#job-submit-why"))
        check("no-version CTA", "样本库" in pg.text_content("#job-dataset-hint"))
        check("advanced collapsed by default",
              not pg.eval_on_selector("#job-recipe-fields details", "d=>d.open"))
        check("only 5 basic fields visible", pg.eval_on_selector_all(
            "#job-recipe-fields > .recipe-grid [data-recipe]", "els=>els.length") == 5)
        # worker 恢复后双击 = 1 POST
        pg.route("**/api/admin/training/trainer", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"reachable":true}'))
        pg.unroute("**/api/admin/training/datasets")
        pg.route("**/api/admin/training/datasets", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "items": [{"id": "ds1", "name": "v1", "state": "published",
                           "created_at": "2026-01-01", "summary": {}}]})))
        pg.unroute("**/api/admin/training/models")
        pg.route("**/api/admin/training/models", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "items": [{"id": MODEL, "name": "m", "state": "evaluated",
                           "family": "siglip2_ordinal8_multisource",
                           "checkpoint_sha256": "ab" * 32,
                           "created_at": "2026-01-01", "metadata": {}}]})))
        pg.click("#refresh"); pg.wait_for_timeout(900)
        pg.eval_on_selector("#jobs-create", "d=>d.open=true")
        pg.select_option("#job-dataset", "ds1")
        pg.select_option("#job-model", MODEL)
        # 创建成功后的详情/日志/报告 GET：成功必须显示新任务，不再是"任务不存在"toast
        pg.route("**/api/admin/training/jobs/job_mock000001/log", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body='{"chunks":[{"source":"stdout","text":"done","truncated":false}],'
                 '"cap_bytes":65536}'))
        pg.route("**/api/admin/training/jobs/job_mock000001/report", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"report":{"cohorts":[]}}'))
        pg.route("**/api/admin/training/jobs/job_mock000001", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({"job": {
                "id": "job_mock000001", "state": "succeeded", "mode": "train",
                "dataset_id": "ds1", "initial_model_id": MODEL,
                "created_at": "2026-01-01", "updated_at": "2026-01-01",
                "cancel_requested": False,
                "spec": {"dataset": {"id": "ds1", "name": "v1"},
                         "initial_model": {"id": MODEL},
                         "recipe": {"epochs": 8}}}})))
        posts.clear()
        pg.eval_on_selector("#job-submit", "b=>{b.click();b.click();}")
        pg.wait_for_timeout(800)
        check("double-click create -> 1 POST",
              len([u for m, u, _ in posts if u.endswith("/jobs") and m == "POST"]) == 1)
        pg.wait_for_selector("#job-detail:not(.hidden)", timeout=6000)
        check("created job detail opens (no fake toast)",
              "job_mock000001" in pg.text_content("#job-detail"))
        pg.screenshot(path=SHOTS + "/after_jobs_expanded.png")

        # ── 7b. 任务：手填保留 / 详情随刷新保留 / 错误持久 / 离开竞态 / 选项重试 ──
        # 手填值在刷新后保留（下拉与配方字段都不重建）
        pg.eval_on_selector('[data-recipe="epochs"]',
                            "i=>{i.value='3';i.dispatchEvent(new Event('input'))}")
        pg.click("#refresh"); pg.wait_for_timeout(1000)
        check("refresh keeps dataset/model selects",
              pg.eval_on_selector("#job-dataset", "s=>s.value") == "ds1" and
              pg.eval_on_selector("#job-model", "s=>s.value") == MODEL)
        check("refresh keeps recipe field",
              pg.eval_on_selector('[data-recipe="epochs"]', "i=>i.value") == "3")
        check("refresh keeps open job detail",
              "job_mock000001" in pg.text_content("#job-detail"))
        # HTTP 400：错误在 finally 后仍可见，不被 syncSubmitState 抹掉
        pg.unroute("**/api/admin/training/jobs")
        pg.route("**/api/admin/training/jobs", lambda r:
            r.fulfill(status=200, content_type="application/json", body='{"items":[]}')
            if r.request.method == "GET" else
            (posts.append((r.request.method, r.request.url, r.request.post_data or "")),
             r.fulfill(status=400, content_type="application/json",
                       body='{"detail":"bad spec"}'))[1])
        pg.click("#job-submit"); pg.wait_for_timeout(600)
        check("HTTP error stays after finally",
              "创建失败" in pg.text_content("#job-submit-msg"))
        pg.wait_for_timeout(400)
        check("HTTP error still visible later",
              "创建失败" in pg.text_content("#job-submit-msg"))
        # 提交中离开：迟到的成功不得重开旧任务详情（仍恰好 1 POST）
        pg.unroute("**/api/admin/training/jobs")
        pg.route("**/api/admin/training/jobs", lambda r:
            r.fulfill(status=200, content_type="application/json", body='{"items":[]}')
            if r.request.method == "GET" else
            (posts.append((r.request.method, r.request.url, r.request.post_data or "")),
             r.fulfill(status=200, content_type="application/json",
                       body='{"job":{"id":"job_mock000001","state":"queued",'
                            '"mode":"train","spec":{}}}'))[1])
        posts.clear()
        # 先收起已有详情：迟到成功不得"重开"旧任务
        pg.click("#job-detail button:has-text('返回列表')")
        pg.wait_for_timeout(200)
        set_delays(pg, [{"match": "/api/admin/training/jobs", "method": "POST",
                         "ms": 700, "once": True}])
        pg.click("#job-submit")
        pg.click('.nav [data-view="samples"]')
        pg.wait_for_timeout(1100)
        check("leave during POST -> exactly 1 POST",
              len([u for m, u, _ in posts if u.endswith("/jobs") and m == "POST"]) == 1)
        pg.click('.nav [data-view="jobs"]'); pg.wait_for_timeout(900)
        check("no stale job detail after return",
              "hidden" in (pg.get_attribute("#job-detail", "class") or ""))
        # 慢列表 GET 离开再进：旧响应不得覆盖新列表
        call_n = {"n": 0}
        def jobs_list_route(r):
            if r.request.method == "GET":
                call_n["n"] += 1
                stale = call_n["n"] == 1
                r.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "items": [{"id": "job-stale" if stale else "job-fresh",
                               "state": "succeeded", "mode": "train",
                               "dataset_id": "ds1", "initial_model_id": MODEL,
                               "created_at": "2026-01-01",
                               "updated_at": "2026-01-01", "spec": {}}]}))
            else:
                posts.append((r.request.method, r.request.url,
                              r.request.post_data or ""))
                r.fulfill(status=200, content_type="application/json",
                          body='{"job":{"id":"job_mock000001"}}')
        pg.unroute("**/api/admin/training/jobs")
        pg.route("**/api/admin/training/jobs", jobs_list_route)
        set_delays(pg, [{"match": "/api/admin/training/jobs", "method": "GET",
                         "ms": 900, "once": True}])
        pg.click("#refresh")
        pg.wait_for_timeout(150)
        pg.click('.nav [data-view="samples"]')
        pg.wait_for_timeout(1100)   # 旧响应在 samples 期间到达并被 token 丢弃
        pg.click('.nav [data-view="jobs"]')
        pg.wait_for_selector("#jobs-list .item", timeout=8000)
        jids = pg.eval_on_selector_all("#jobs-list .item",
                                       "els=>els.map(e=>e.dataset.jobId)")
        check("stale list response dropped",
              "job-fresh" in jids and "job-stale" not in jids, str(jids))
        set_delays(pg, [])
        # 选项加载失败：submit 禁用 + 内联重试；修复后重试恢复
        pg.unroute("**/api/admin/training/datasets")
        ds_fail = {"on": True}
        def ds_opt_route(r):
            if ds_fail["on"]:
                r.fulfill(status=500, content_type="application/json",
                          body='{"detail":"boom"}')
            else:
                r.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "items": [{"id": "ds1", "name": "v1", "state": "published",
                               "created_at": "2026-01-01", "summary": {}}]}))
        pg.route("**/api/admin/training/datasets", ds_opt_route)
        pg.click("#refresh"); pg.wait_for_timeout(1000)
        check("options failure disables submit",
              pg.eval_on_selector("#job-submit", "b=>b.disabled"))
        check("options failure shows inline retry",
              "重试" in pg.text_content("#job-options-msg"))
        ds_fail["on"] = False
        pg.click("#job-options-msg button"); pg.wait_for_timeout(900)
        check("options retry recovers submit",
              not pg.eval_on_selector("#job-submit", "b=>b.disabled"))
        # 展开表单在各宽度无横向溢出（含高级配方与 device select）
        pg.eval_on_selector("#jobs-create", "d=>d.open=true")
        pg.eval_on_selector("#job-recipe-fields details", "d=>d.open=true")
        for w in (1280, 360):
            pg.set_viewport_size({"width": w, "height": 900})
            pg.wait_for_timeout(400)
            sw = pg.evaluate("document.documentElement.scrollWidth")
            check(f"expanded jobs form no overflow {w}px", sw <= w + 1, str(sw))
        pg.set_viewport_size({"width": 1280, "height": 900})

        # ── 8. 反馈：详情随筛选关闭；保存冲突 inline ──
        fb_item = {"id": "fb1", "seq": 1, "username": "t1", "state": "pending",
                   "snapshot": {"score_verdict": "agree"}, "created_at": "2026-01-01",
                   "model_id": "art-score-clip", "review_category": FIX_CATEGORY}
        pg.route("**/api/admin/training/feedback?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": [fb_item], "total": 1})))
        pg.route("**/api/admin/training/feedback/fb1", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "feedback": {"id": "fb1", "seq": 1, "is_latest": True, "state": "pending",
                             "snapshot": {}, "proposal": {}, "revisions": [],
                             "adjudications": [], "receipts": []}})))
        pg.route("**/api/admin/training/feedback/fb1/adjudicate", lambda r: (
            posts.append((r.request.method, r.request.url, r.request.post_data or "")),
            r.fulfill(status=409, content_type="application/json",
                      body='{"detail":"seq mismatch"}'))[1])
        pg.route("**/api/admin/training/feedback/fb1/image", lambda r:
            r.fulfill(status=200, content_type="image/png",
                      body=b"\x89PNG\r\n\x1a\n"))
        pg.route("**/api/admin/training/deployments", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"history":[]}'))
        goto_training(pg, "feedback")
        pg.wait_for_selector("#feedback-list .item", timeout=8000)
        pg.click("#feedback-list .item")
        pg.wait_for_selector("#feedback-detail form", timeout=8000)
        pg.select_option("#fb-state", "accepted")
        pg.click("#fb-apply"); pg.wait_for_timeout(500)
        check("filter closes open detail",
              "hidden" in (pg.get_attribute("#feedback-detail", "class") or ""))
        pg.click("#feedback-list .item")
        pg.wait_for_selector("#feedback-detail form", timeout=8000)
        pg.fill('#feedback-detail textarea[name="reason"]', "r")
        pg.click('#feedback-detail button[type="submit"]')
        pg.wait_for_timeout(700)
        check("adjudicate 409 inline error",
              "记录已变化" in pg.text_content("#feedback-detail"))
        check("adjudicate POST was mocked (no leak)",
              any("/adjudicate" in u for _, u, _ in posts))
        pg.screenshot(path=SHOTS + "/after_feedback.png")
        # 反馈列表 GET 失败：旧行清空 + 筛选/翻页禁用 + 可见重试
        pg.unroute("**/api/admin/training/feedback?**")
        pg.route("**/api/admin/training/feedback?**", lambda r: r.fulfill(
            status=500, content_type="application/json", body='{"detail":"boom"}'))
        pg.click("#fb-apply"); pg.wait_for_timeout(700)
        check("feedback error clears list + disables controls",
              pg.eval_on_selector_all("#feedback-list .item", "e=>e.length") == 0 and
              pg.eval_on_selector("#fb-apply", "e=>e.disabled") and
              pg.eval_on_selector("#fb-prev", "e=>e.disabled"))
        check("feedback error shows retry",
              "重试" in pg.text_content("#feedback-status"))
        # 恢复后有详情的移动端截图（非空骨架）
        pg.unroute("**/api/admin/training/feedback?**")
        pg.route("**/api/admin/training/feedback?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": [fb_item], "total": 1})))
        pg.set_viewport_size({"width": 390, "height": 844})
        pg.click("#feedback-status button")   # 重试恢复列表
        pg.wait_for_selector("#feedback-list .item", timeout=8000)
        pg.click("#feedback-list .item")
        pg.wait_for_selector("#feedback-detail form", timeout=8000)
        pg.screenshot(path=SHOTS + "/after_feedback_mobile390.png")
        sw = pg.evaluate("document.documentElement.scrollWidth")
        check("feedback detail no overflow 390px", sw <= 391, str(sw))
        pg.set_viewport_size({"width": 1280, "height": 900})

        # ── 9. 溢出 + pageerror ──
        for w in (1280, 1440, 390, 360):
            pg.set_viewport_size({"width": w, "height": 900})
            for v in ("overview", "samples", "jobs", "models"):
                pg.goto(BASE + "/admin/training?view=" + v)
                pg.wait_for_timeout(900)
                sw = pg.evaluate("document.documentElement.scrollWidth")
                check(f"no h-overflow {w}px {v}", sw <= w + 1, str(sw))
        check("zero pageerror", not pg.errors, str(pg.errors[:3]))
        pg.screenshot(path=SHOTS + "/after_mobile390.png")

        # ── 10. 旧评价台：图库竞态 + tab URL + Esc + 用户详情竞态 ──
        pg2 = new_page(ctx, posts, leaks)
        # 竞态用浏览器侧 fetch 延迟（非阻塞 setTimeout），route 立即 fulfill：
        # score 响应 1200ms 后才回到页面，generate 50ms——可证实的重叠
        set_delays(pg2, [
            {"match": "/api/admin/score-items", "ms": 1200},
            {"match": "/api/admin/generate-items", "ms": 50},
            {"match": "/api/admin/users/1/summary", "ms": 1000},
        ])
        score_items = [{"id": "s1", "batch_date": "2026-01-01", "status": "ready",
                        "original_name": "score-fixture.png",
                        "image_view_url": "/x/score.png", "ai_score_total": 50}]
        gen_items = [{"id": "g1", "batch_date": "2026-01-01", "status": "ready",
                      "original_name": "history-fixture.png",
                      "original_url": "/x/history.png"}]
        pg2.route("**/api/admin/score-items?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": score_items})))
        pg2.route("**/api/admin/generate-items?**", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": gen_items})))
        def admin_user(uid, name):
            return {"user_id": uid, "username": name, "disabled": 0,
                    "reviewed": 0, "score_pending": 0, "change_rate": 0,
                    "score_change_rate": 0, "comment_change_rate": 0,
                    "score_delta": {"up_count": 0, "down_count": 0,
                                    "same_count": 0, "up_avg": 0, "down_avg": 0},
                    "generate_reviewed": 0}
        pg2.route("**/api/admin/users", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "users": [admin_user(1, "u1"), admin_user(2, "u2")]}))
            if r.request.method == "GET" else r.continue_())
        pg2.route("**/api/admin/users/1/summary", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"user": {"username": "u1"}, "day": "2026-01-01",
                             "today": {}, "total": {}})))
        pg2.route("**/api/admin/users/2/summary", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"user": {"username": "u2"}, "day": "2026-01-01",
                             "today": {}, "total": {}})))
        pg2.goto(BASE + "/admin")
        pg2.wait_for_selector("#console:not(.hidden)", timeout=10000)
        pg2.wait_for_timeout(500)
        # 图库竞态：score 慢（1.2s）+ generate 快（50ms）→ 最终只应显示 generate
        pg2.click('[data-tab="gallery"]')
        pg2.wait_for_timeout(200)
        pg2.select_option("#gallery-kind", "generate")
        pg2.wait_for_selector("#gallery-grid .shot", timeout=8000)
        pg2.wait_for_timeout(1400)
        names = pg2.eval_on_selector_all("#gallery-grid .shot .name",
                                         "els=>els.map(e=>e.textContent)")
        check("gallery race: only history-fixture visible",
              names == ["history-fixture.png"], str(names))
        check("history thumb uses original_url",
              pg2.eval_on_selector("#gallery-grid .shot img", "i=>i.src").endswith("history.png"))
        # tab URL + 后退
        pg2.click('[data-tab="users"]'); pg2.wait_for_timeout(300)
        check("tab -> ?tab=users", "tab=users" in pg2.url)
        pg2.go_back(); pg2.wait_for_timeout(400)
        check("tab back -> gallery", "tab=gallery" in pg2.url)
        pg2.reload(); pg2.wait_for_selector("#console:not(.hidden)"); pg2.wait_for_timeout(1500)
        check("tab reload keeps gallery", "tab=gallery" in pg2.url)
        # photo modal Esc
        pg2.wait_for_selector("#gallery-grid .shot", timeout=8000)
        pg2.click("#gallery-grid .shot .thumb")
        pg2.wait_for_selector("#photo-modal:not(.hidden)", timeout=5000)
        pg2.keyboard.press("Escape"); pg2.wait_for_timeout(300)
        check("Esc closes photo modal",
              "hidden" in (pg2.get_attribute("#photo-modal", "class") or ""))
        # 用户详情竞态：A 慢（1s）B 快（即时）→ 关闭 A 开 B 后，A 的迟到响应不得覆盖 B
        pg2.click('[data-tab="users"]'); pg2.wait_for_timeout(400)
        pg2.click("button[data-summary='1']")
        pg2.wait_for_selector("#detail-modal:not(.hidden)", timeout=5000)
        pg2.keyboard.press("Escape"); pg2.wait_for_timeout(200)
        pg2.click("button[data-summary='2']")
        pg2.wait_for_selector("#detail-modal:not(.hidden)", timeout=5000)
        pg2.wait_for_timeout(1600)
        check("slow A vs fast B -> B only",
              "u2" in pg2.text_content("#detail-title") and
              "u1" not in pg2.text_content("#detail-title"))
        pg2.keyboard.press("Escape"); pg2.wait_for_timeout(200)
        # 总览 scoring 区：只读 + 折叠高级
        pg2.click('[data-tab="overview"]'); pg2.wait_for_timeout(600)
        check("scoring advanced collapsed",
              not pg2.eval_on_selector("#scoring-service-advanced", "d=>d.open"))
        check("scoring link to models",
              "view=models" in (pg2.get_attribute("#scoring-service-line a", "href") or ""))
        check("legacy zero pageerror", not pg2.errors, str(pg2.errors[:3]))
        check("zero unexpected writes (leaks)", not leaks, str(leaks[:5]))

        b.close()

    ok = all(r["ok"] for r in results)
    summary = {"total": len(results), "passed": sum(1 for r in results if r["ok"]),
               "failed": [r for r in results if not r["ok"]], "results": results}
    with open(OUT + "/ui_regression.json", "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("\n%d/%d passed" % (summary["passed"], summary["total"]))
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()
