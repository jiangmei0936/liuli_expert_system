#!/usr/bin/env python3
"""补充 after 截图：overview / samples 选样 / model dialog / feedback mobile / 旧 admin。
危险动作全部 route mock，不触真实 API。"""
import json, requests, sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:18091"
SHOTS = "/tmp/release_smoke/shots"
PASS = open("/tmp/liuli-ui-work/.admin-pass").read().strip()
MODEL = "model_" + "a" * 32
CAND = "candidate_" + "b" * 32
DEP_A = "deployment_" + "c" * 32


def login_ctx(p):
    s = requests.post(BASE + "/api/admin/auth/login",
                      json={"username": "admin", "password": PASS}, timeout=15)
    s.raise_for_status()
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_cookies([{"name": "eval_admin_session",
                      "value": s.cookies["eval_admin_session"],
                      "domain": "127.0.0.1", "path": "/"}])
    return b, ctx


def main():
    with sync_playwright() as p:
        b, ctx = login_ctx(p)
        pg = ctx.new_page()
        for pat in ["**/api/admin/training/**", "**/api/admin/score-items/bulk-delete",
                    "**/api/admin/generate-items/bulk-delete", "**/api/admin/scoring-service"]:
            pg.route(pat, lambda r: r.fulfill(status=200, content_type="application/json",
                     body='{"ok":true,"job":{"id":"j1"},"dataset":{"id":"d1"}}')
                     if r.request.method in ("POST", "PUT", "DELETE") else r.continue_())

        # overview
        pg.goto(BASE + "/admin/training?view=overview")
        pg.wait_for_selector("#console:not(.hidden)", timeout=10000)
        pg.wait_for_timeout(1200)
        pg.screenshot(path=SHOTS + "/after_overview.png")

        # samples 选样：进入选样模式 + 选一条
        pg.goto(BASE + "/admin/training?view=samples")
        pg.wait_for_selector("#sample-grid .sample-card", timeout=10000)
        pg.wait_for_timeout(600)
        pg.click("#btn-select-mode")
        pg.wait_for_timeout(300)
        cb = pg.query_selector("#sample-grid .pick-check")
        if cb:
            cb.click()
            pg.wait_for_timeout(400)
        pg.screenshot(path=SHOTS + "/after_samples_selection.png")

        # model 确认 dialog
        pg.goto(BASE + "/admin/training?view=models")
        pg.wait_for_selector("#console:not(.hidden)", timeout=10000)
        pg.wait_for_timeout(1200)
        det = pg.query_selector("#models-list .item button:has-text('详情')")
        if det:
            det.click()
            pg.wait_for_timeout(600)
            btn = pg.query_selector("#models-list button:has-text('部署候选')") or \
                  pg.query_selector("#models-list button:has-text('删除')")
            if btn:
                btn.click()
                try:
                    pg.wait_for_selector("dialog.confirm-dialog", timeout=4000)
                except Exception:
                    pass
                pg.wait_for_timeout(300)
        pg.screenshot(path=SHOTS + "/after_model_dialog.png")
        pg.keyboard.press("Escape")

        # feedback mobile 390
        pg.set_viewport_size({"width": 390, "height": 844})
        pg.goto(BASE + "/admin/training?view=feedback")
        pg.wait_for_selector("#console:not(.hidden)", timeout=10000)
        pg.wait_for_timeout(1200)
        item = pg.query_selector("#feedback-list .item")
        if item:
            item.click()
            pg.wait_for_timeout(800)
        pg.screenshot(path=SHOTS + "/after_feedback_mobile390.png")

        # legacy admin gallery
        pg.set_viewport_size({"width": 1280, "height": 900})
        pg2 = ctx.new_page()
        pg2.goto(BASE + "/admin?tab=overview")
        pg2.wait_for_selector("#console:not(.hidden)", timeout=10000)
        pg2.wait_for_timeout(1500)
        pg2.screenshot(path=SHOTS + "/after_legacy_admin.png")
        pg2.click('[data-tab="gallery"]')
        pg2.wait_for_timeout(1200)
        pg2.screenshot(path=SHOTS + "/after_legacy_gallery.png")

        b.close()
    print("done")


if __name__ == "__main__":
    main()
