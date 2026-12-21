#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys
import time
from playwright.sync_api import sync_playwright

URL = "https://browser-compat.turnstile.workers.dev/"


def run_one(p, label, proxy):
    print(f"===== playwright firefox run: {label} proxy={proxy or 'none'} =====")
    os.makedirs("debug", exist_ok=True)
    launch_kwargs = {
        "headless": False,
        "firefox_user_prefs": {"dom.webdriver.enabled": False},
    }
    if proxy:
        launch_kwargs["proxy"] = {"server": proxy}
    browser = p.firefox.launch(**launch_kwargs)
    ctx = browser.new_context(viewport=None, locale="en-US")
    ctx.add_init_script(
        "try { Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false}); } catch (e) {}"
    )
    page = ctx.new_page()
    console = []
    page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))

    page.goto(URL, wait_until="domcontentloaded", timeout=90000)
    page.wait_for_timeout(10000)
    page.screenshot(path=f"debug/ff_{label}_before.png")
    print("UA:", page.evaluate("navigator.userAgent"))
    print("webdriver:", page.evaluate("navigator.webdriver"))
    print("metrics:", page.evaluate(
        "({iw:innerWidth,ih:innerHeight,ow:outerWidth,oh:outerHeight,"
        "sx:screenX,sy:screenY,dpr:devicePixelRatio})"
    ))
    flat = " | ".join(ln.strip() for ln in page.inner_text("body").splitlines() if ln.strip())
    print("text0:", flat[:1200])

    box = None
    for sel in [
        'iframe[src*="challenges.cloudflare.com"]',
        "#turnstile-container iframe",
        "#turnstile-container > div",
    ]:
        loc = page.locator(sel)
        cnt = loc.count()
        if cnt:
            b = loc.first.bounding_box()
            print("sel:", sel, "count:", cnt, "bbox:", b)
            if b and b["width"] >= 150 and b["height"] >= 25:
                box = b
                break
    if box:
        x = box["x"] + 23
        y = box["y"] + 30
        print("click at viewport:", round(x, 1), round(y, 1))
        page.mouse.move(x, y)
        page.wait_for_timeout(250)
        page.mouse.click(x, y)
        for i in range(1, 7):
            page.wait_for_timeout(5000)
            page.screenshot(path=f"debug/ff_{label}_t{i * 5}s.png")
            txt = page.inner_text("body")
            flat = " | ".join(ln.strip() for ln in txt.splitlines() if ln.strip())
            print(f"t{i * 5}s:", flat[:520])
            if "completed successfully" in flat or "All Clear" in flat or "Diagnostics passed" in flat:
                print("PASS detected")
                break
        page.screenshot(path=f"debug/ff_{label}_final.png")
    else:
        print("WARN: no turnstile widget found")
    print("console tail:", console[-15:])
    browser.close()


def main():
    with sync_playwright() as p:
        print("firefox exe:", p.firefox.executable_path)
        run_one(p, "direct", None)
        run_one(p, "socks", "socks5://127.0.0.1:1080")


if __name__ == "__main__":
    main()
