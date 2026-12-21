#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, json, random, requests, subprocess
import urllib.request, urllib.parse, urllib.error
from datetime import datetime
from seleniumbase import SB

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱,只用于通知使用，可随意填写
SESSION_TOKEN = os.environ.get("SESSION_TOKEN") or ""   # session token，默认登录方式,非必须
DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN") or ""   # Discord Token 备用登录方式, 失败时才使用,必须填写
GH_TOKEN      = os.environ.get("GH_TOKEN") or ""        # GitHub PAT token,用于自动更新session token,可选
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token

BASE_URL = "https://bot-hosting.net"
DEBUG_DIR = "debug"

# 解析 DISCORD_TOKEN
DC_TOKEN = ""
if DISCORD_TOKEN:
    _parts = DISCORD_TOKEN.split(",", 1)
    DC_TOKEN = _parts[-1].strip()

if not SESSION_TOKEN and not DC_TOKEN:
    print("ℹ️ 未配置 SESSION_TOKEN 和 DISCORD_TOKEN,脚本终止。")
    sys.exit(1)

# 构造cookie
COOKIES = {
    "session_token": SESSION_TOKEN,
    "login": "true",
    "theme": "system",
}

# 记录本次登录方式（用于通知）
_LOGIN_METHOD = "SESSION_TOKEN"

# ---------- 调试现场导出 ----------
def dump_debug(sb, tag: str):
    """保存页面文本/源码/截图到 debug/ 目录, 供 workflow artifact 上传"""
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        text = ""
        source = ""
        try:
            text = sb.get_page_text()
        except Exception:
            pass
        try:
            source = sb.get_page_source()
        except Exception:
            pass
        with open(os.path.join(DEBUG_DIR, f"{tag}.txt"), "w", encoding="utf-8") as f:
            f.write(text or "")
        with open(os.path.join(DEBUG_DIR, f"{tag}.html"), "w", encoding="utf-8") as f:
            f.write(source or "")
        sb.save_screenshot(os.path.join(DEBUG_DIR, f"{tag}.png"))
        print(f"🗂️ 已导出调试现场: {DEBUG_DIR}/{tag}.(txt|html|png)")
    except Exception as e:
        print(f"⚠️ 导出调试现场失败: {e}")

# 获取cookie到期时间
def get_cookie_info(sb, name):
    cookies = sb.get_cookies()
    for c in cookies:
        if c.get('name') == name:
            value = c.get('value')
            expiry_ts = c.get('expiry')
            expiry_dt = datetime.fromtimestamp(expiry_ts) if expiry_ts else None
            return value, expiry_dt
    return None, None

# 检查是否需要更新cookie
def should_update_cookie(new_value, old_value, expiry_dt, days_threshold=3):
    if new_value is None:
        return False
    if new_value != old_value:
        return True
    if expiry_dt:
        remaining = (expiry_dt - datetime.now()).total_seconds()
        if remaining < days_threshold * 24 * 3600:
            return True
    return False

# 更新cookie到secrets
def update_github_secret(secret_name, new_value):
    if not new_value:
        print(f"⚠️ 跳过更新 {secret_name}：新值为空")
        return False
    masked = new_value[:4] + "..." + new_value[-4:] if len(new_value) > 8 else "***"
    print(f"🔄 更新 Secret: {secret_name} (新值: {masked})")
    try:
        env = os.environ.copy()
        if GH_TOKEN:
            env["GH_TOKEN"] = GH_TOKEN
        proc = subprocess.run(
            ["gh", "secret", "set", secret_name, "--body", new_value],
            capture_output=True, text=True, timeout=30, check=False,
            env=env
        )
        if proc.returncode == 0:
            return True
        else:
            print(f"❌ 更新失败: {proc.stderr.strip()}")
            return False
    except Exception as e:
        print(f"❌ 异常: {e}")
        return False

# 发送tg通知
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

# 通知格式
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****'

    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if _LOGIN_METHOD != "SESSION_TOKEN":
        lines.append(f"🔐 登录方式: {_LOGIN_METHOD}")
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- 基础工具 (同步自上游 eooce 版) ----------
def _driver_connected(driver) -> bool:
    """判断 chromedriver(WebDriver) 当前是否处于连接状态 (CDP 模式下通常为 False)"""
    if hasattr(driver, "_is_connected"):
        return bool(getattr(driver, "_is_connected"))
    try:
        return bool(driver.is_connected())
    except Exception:
        return False

def js(sb, script, default=None, errors=None):
    try:
        driver = sb.driver
        if getattr(driver, "_is_using_cdp", False) and not _driver_connected(driver):
            # CDP 模式下直接走 cdp.evaluate, 避免每次先触发 WebDriver execute_script 报错
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default


def wait_document_ready(sb, timeout=15) -> bool:
    """用 CDP/JS 轮询 readyState, 避免 sb.wait_for_ready_state_complete() 在 CDP 模式下重连 WebDriver"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            state = js(sb, "return document.readyState || '';", "")
            if state == "complete":
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False

# Turnstile 定位失败时的现场诊断快照
def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

# 页面注入脚本
# Turnstile token（官方 JS 接口 或 表单隐藏域），未通过时为空串
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width >= 150 && r.height >= 25) return els[i];
    }
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    if (!el) return null;
    var cur = el.previousElementSibling;
    if (cur) {
        var r = cur.getBoundingClientRect();
        if (r.width >= 150 && r.width <= 600 && r.height >= 30 && r.height <= 120) return cur;
    }
    cur = el.parentElement;
    for (var k = 0; k < 4 && cur; k++) {
        var r2 = cur.getBoundingClientRect();
        if (r2.width >= 150 && r2.width <= 600 && r2.height >= 30 && r2.height <= 120) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = boxFromTokenInput() || findWidget(document);
if (!hit) return null;
var hr = hit.getBoundingClientRect();
// Turnstile 复选框中心约在组件左上角 (20, 32)
return {
    cx: Math.round(hr.x + 20),
    cy: Math.round(hr.y + 32),
    wx: Math.round(hr.x), wy: Math.round(hr.y),
    ww: Math.round(hr.width), wh: Math.round(hr.height)
};
"""

# Turnstile 脚本异步渲染，轮询等待组件出现
def wait_turnstile_present(sb, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False

def _activate_window():
    if os.name == "nt":
        return

    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls], capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]], timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"], timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def _windows_mouse_click(x: int, y: int):
    try:
        user32 = __import__('ctypes').windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return True

    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.12)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        ret = os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")
        return ret == 0

def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""

def _locate_turnstile(sb, locate_timeout=10):
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            return coords
        time.sleep(1)
    print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
    diag_turnstile_dom(sb, errors)
    return None

def _pyautogui_click_x_y(x: int, y: int):
    """用 PyAutoGUI 原生鼠标移动+点击 (必须在 chromedriver 断开后进行)"""
    import pyautogui
    try:
        from seleniumbase.core.browser_launcher import get_configured_pyautogui
        pyautogui = get_configured_pyautogui(pyautogui)
    except Exception:
        pass
    screen_w, screen_h = pyautogui.size()
    if x < 0 or y < 0 or x >= screen_w or y >= screen_h:
        raise RuntimeError(f"点击坐标超出屏幕: ({x},{y}) 屏幕 {screen_w}x{screen_h}")
    # CI/Xvfb 下鼠标初始可能停在屏幕角落, 会触发 fail-safe 导致点击失败; 坐标已校验在屏幕内, 安全关闭
    pyautogui.FAILSAFE = False
    pyautogui.moveTo(x, y, 0.32, pyautogui.easeOutQuad)
    time.sleep(0.056)
    pyautogui.click(x=x, y=y)


def _native_click_x_y(x: int, y: int):
    """优先 PyAutoGUI, 失败时退回 xdotool (两者均为系统级原生输入)"""
    try:
        _pyautogui_click_x_y(x, y)
        return True, "PyAutoGUI"
    except Exception as e:
        print(f"⚠️ PyAutoGUI 点击失败: {e}")
    try:
        if _xdotool_click(x, y):
            return True, "xdotool"
    except Exception as e:
        print(f"⚠️ xdotool 点击失败: {e}")
    return False, ""


def _turnstile_screen_xy(sb, coords):
    """把页面视口坐标换算为系统屏幕坐标 (对齐 SeleniumBase UC 算法, 兼容 WebDriver 已连接/已断开 CDP 两种状态)"""
    driver = sb.driver
    inner_h = float(js(sb, "return window.innerHeight || 0;", 0) or 0)
    rect = None
    if _driver_connected(driver):
        try:
            r = driver.get_window_rect()
            rect = {
                "x": float(r.get("x", 0)), "y": float(r.get("y", 0)),
                "width": float(r.get("width", 0)), "height": float(r.get("height", 0)),
                "source": "webdriver",
            }
        except Exception as e:
            print(f"⚠️ 读取 WebDriver 窗口位置失败, 改用 JS 几何: {e}")
    if rect is None:
        # CDP 模式/WebDriver 断开时不能调用 get_window_rect(), 用页面内几何计算
        info = js(sb, """
            return (window.screenX || window.screenLeft || 0) + '|' +
                   (window.screenY || window.screenTop || 0) + '|' +
                   (window.outerWidth || window.innerWidth || 0) + '|' +
                   (window.outerHeight || window.innerHeight || 0);
        """, "")
        parts = str(info).split("|")
        if len(parts) < 4:
            raise RuntimeError(f"无法通过 JS 获取窗口几何信息: {info!r}")
        wx, wy, ww, wh = [float(p or 0) for p in parts[:4]]
        rect = {"x": wx, "y": wy, "width": ww, "height": wh, "source": "js"}
    if inner_h <= 0:
        inner_h = rect["height"]
    sx = rect["x"] + float(coords["cx"])
    sy = rect["y"] + rect["height"] - inner_h + float(coords["cy"])
    # Windows 高 DPI 缩放时 WebDriver/CSS 坐标与物理屏幕坐标存在比例差
    if os.name == "nt":
        try:
            import pyautogui
            screen_w, _ = pyautogui.size()
            css_screen_w = float(js(sb, "return window.screen.width || 0;", 0) or 0)
            if screen_w > 0 and css_screen_w > 0:
                scale = float(screen_w) / css_screen_w
                if abs(scale - 1.0) > 0.01:
                    sx *= scale
                    sy *= scale
                    rect = dict(rect, scale=round(scale, 3))
        except Exception:
            pass
    return int(round(sx)), int(round(sy)), rect, inner_h


def click_turnstile(sb, hold=6.0):
    """断开 chromedriver 后用原生鼠标点击 Turnstile 复选框, 保持断开等待挑战完成"""
    coords = _locate_turnstile(sb)
    if not coords:
        return False
    try:
        ax, ay, rect, inner_h = _turnstile_screen_xy(sb, coords)
    except Exception as e:
        print(f"⚠️ 计算 Turnstile 屏幕坐标失败: {e}")
        return False
    print(f"🎯 Turnstile 组件 ({coords.get('wx')},{coords.get('wy')} "
          f"{coords.get('ww')}x{coords.get('wh')}) 视口({coords['cx']},{coords['cy']})")
    print(f"🖥️ 窗口位置={rect}, innerHeight={inner_h} -> 屏幕点击 ({ax},{ay})")

    driver = sb.driver
    was_connected = _driver_connected(driver)
    disconnected = False
    clicked = False
    backend = ""
    try:
        if was_connected and hasattr(driver, "disconnect"):
            driver.disconnect()
            disconnected = True
            print("🔌 已断开 chromedriver 连接...")
            time.sleep(0.25)
        elif not was_connected:
            print("ℹ️ chromedriver 当前未连接(CDP 模式), 直接原生鼠标点击")
        if os.name != "nt":
            # 尽量把浏览器窗口置前, 避免原生点击落到别的窗口
            try:
                cdp_obj = getattr(driver, "cdp", None)
                if cdp_obj is not None and hasattr(cdp_obj, "bring_active_window_to_front"):
                    cdp_obj.bring_active_window_to_front()
                    time.sleep(0.15)
            except Exception:
                pass
            _activate_window()
        clicked, backend = _native_click_x_y(ax, ay)
        if clicked:
            print(f"🖱️ 原生鼠标点击({backend})完成, 保持断开 {hold:.1f}s 等待 Turnstile 挑战...")
        else:
            print("❌ 原生鼠标点击失败")
    finally:
        if disconnected:
            try:
                driver.reconnect(float(hold) if clicked else 1.0)
                print("🔗 chromedriver 已重连")
            except Exception as e:
                print(f"⚠️ chromedriver 重连失败: {e}")
        elif clicked and hold > 0:
            time.sleep(float(hold))
    return coords if clicked else False

def _turnstile_diag(sb, label, cx=None, cy=None):
    try:
        if cx is not None and cy is not None:
            script = """
                var e = document.elementFromPoint(%d, %d);
                var ae = document.activeElement;
                var inp = document.querySelector('input[name="cf-turnstile-response"]');
                var btn = document.querySelector('#renew-dialog button.btn-primary, div[role="dialog"] button.btn-primary');
                return JSON.stringify({
                    at: e ? (e.tagName + '#' + (e.id || '') + '.' + String(e.className || '').slice(0, 60)) : null,
                    atHtml: e ? e.outerHTML.slice(0, 160) : null,
                    active: ae ? (ae.tagName + '#' + (ae.id || '') + '.' + String(ae.className || '').slice(0, 60)) : null,
                    clicks: (window.__tsClickLog || []),
                    tokenLen: inp ? (inp.value || '').length : -1,
                    btnDisabled: btn ? !!btn.disabled : null
                });
            """ % (int(cx), int(cy))
        else:
            script = """
                return JSON.stringify({
                    tokenLen: ((document.querySelector('input[name="cf-turnstile-response"]') || {}).value || '').length,
                    clicks: (window.__tsClickLog || [])
                });
            """
        print(f"   [ts-diag:{label}] {js(sb, script, '{}')}")
    except Exception as e:
        print(f"   [ts-diag:{label}] 失败: {e}")
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        sb.save_screenshot(os.path.join(DEBUG_DIR, f"turnstile_{label}.png"))
    except Exception:
        pass
    try:
        if _driver_connected(sb.driver):
            logs = sb.driver.get_log("browser")
            for entry in (logs or [])[-8:]:
                print(f"   [browser-log:{label}] {entry.get('level')}: {str(entry.get('message'))[:240]}")
        else:
            print(f"   [browser-log:{label}] CDP 模式(WebDriver 未连接), 跳过日志读取")
    except Exception as e:
        print(f"   [browser-log:{label}] 不可用: {e}")

TURNSTILE_RESET_JS = """
try {
    if (window.turnstile && typeof window.turnstile.reset === 'function') {
        var inp = document.querySelector('input[name="cf-turnstile-response"]');
        var m = inp && String(inp.id || '').match(/^cf-chl-widget-([^_]+)_response$/);
        var wid = m ? m[1] : null;
        if (wid) {
            try { window.turnstile.reset(wid); return 'reset:' + wid; } catch (e) {}
        }
        window.turnstile.reset();
        return 'reset:all';
    }
} catch (e) {
    return 'err:' + e;
}
return 'no-turnstile-api';
"""

def reset_turnstile(sb) -> str:
    res = js(sb, TURNSTILE_RESET_JS, "")
    return res if isinstance(res, str) else str(res)

def solve_turnstile(sb, timeout=100, tag="Turnstile", first_wait=8) -> bool:
    if turnstile_token(sb):
        print(f"✅ {tag}已通过(已获取 token)")
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            print(f"🖱️ 第 {clicks} 次处理 Turnstile 验证框 (断开驱动 + 原生鼠标点击)...")
            coords = click_turnstile(sb, hold=6.0)
            if coords:
                # 重连后轮询 token, 给挑战足够时间完成
                poll_until = min(deadline, time.time() + 12)
                while time.time() < poll_until:
                    if turnstile_token(sb):
                        print(f"✅ {tag}已通过(已获取 token)")
                        return True
                    time.sleep(1.0)
                _turnstile_diag(sb, f"click{clicks}_failed", coords["cx"], coords["cy"])
            # 失败后重置控件, 避免停留在 Verification failed 状态
            res = reset_turnstile(sb)
            print(f"🔄 已尝试重置 Turnstile: {res}")
            time.sleep(2.0)
            next_click = time.time() + random.uniform(1.5, 3.0)
        time.sleep(1.0)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok

# ---------- Turnstile 调试辅助 (TS_DEBUG=1 时启用, 成功后清理) ----------
_CDP_CONSOLE = []

def _install_cdp_console(sb):
    try:
        import mycdp
        def _fmt_arg(a):
            v = getattr(a, "value", None)
            if v is None:
                v = getattr(a, "description", None) or getattr(a, "unserializable_value", None)
            return str(v)
        def _on_console(event, *args):
            try:
                text = " ".join(_fmt_arg(a) for a in (getattr(event, "args", []) or []))
                _CDP_CONSOLE.append(f"console[{getattr(event, 'type_', '?')}]: {text[:300]}")
                if len(_CDP_CONSOLE) > 60:
                    del _CDP_CONSOLE[:-60]
            except Exception:
                pass
        def _on_exc(event, *args):
            try:
                _CDP_CONSOLE.append(f"exception: {str(getattr(event, 'exception_details', event))[:300]}")
            except Exception:
                pass
        sb.cdp.add_handler(mycdp.runtime.ConsoleAPICalled, _on_console)
        sb.cdp.add_handler(mycdp.runtime.ExceptionThrown, _on_exc)
        print("   [cdp-console] 已注册控制台监听")
    except Exception as e:
        print(f"   [cdp-console] 注册失败: {e}")

def _ts_state(sb, label):
    try:
        state = js(sb, """
            var inp = document.querySelector('input[name="cf-turnstile-response"]');
            var ifr = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
            var dlg = document.querySelector('#renew-dialog, div[role="dialog"]');
            var btn = document.querySelector('#renew-dialog button.btn-primary, div[role="dialog"] button.btn-primary');
            return JSON.stringify({
                tokenLen: inp ? (inp.value || '').length : -1,
                hasIframe: !!ifr,
                hasDialog: !!dlg,
                hasDialogBtn: !!btn,
                btnDisabled: btn ? !!btn.disabled : null,
                hasFocus: document.hasFocus(),
                visibility: document.visibilityState,
                readyState: document.readyState,
                active: (document.activeElement ? document.activeElement.tagName : null)
            });
        """, "{}")
    except Exception as e:
        state = f"err:{e}"
    print(f"   [state:{label}] connected={_driver_connected(sb.driver)} "
          f"cdp={getattr(sb.driver, '_is_using_cdp', None)} {state}")

def _fp_diag(sb):
    try:
        raw = js(sb, """
            var out = {
                ua: navigator.userAgent,
                webdriver: navigator.webdriver,
                platform: navigator.platform,
                langs: navigator.languages,
                hc: navigator.hardwareConcurrency,
                dm: navigator.deviceMemory,
                screen: [screen.width, screen.height, screen.availWidth, screen.availHeight, window.devicePixelRatio],
                outer: [window.outerWidth, window.outerHeight, window.innerWidth, window.innerHeight],
                tz: (Intl.DateTimeFormat().resolvedOptions().timeZone || ''),
                plugins: navigator.plugins ? navigator.plugins.length : -1,
                chrome: !!window.chrome,
                perm: (navigator.permissions ? 'yes' : 'no')
            };
            try {
                var c = document.createElement('canvas');
                var gl = c.getContext('webgl');
                var ext = gl && gl.getExtension('WEBGL_debug_renderer_info');
                out.webglVendor = ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : (gl ? gl.getParameter(gl.VENDOR) : null);
                out.webglRenderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : (gl ? gl.getParameter(gl.RENDERER) : null);
            } catch (e) { out.webglErr = String(e); }
            return JSON.stringify(out);
        """, "{}")
        print(f"   [fp] {raw}")
    except Exception as e:
        print(f"   [fp] 失败: {e}")

def _x11_diag(tag):
    if os.name == "nt":
        return
    print(f"   [x11-diag:{tag}] DISPLAY={os.environ.get('DISPLAY')}")
    for cmd in (["xdotool", "getmouselocation", "--shell"],
                ["xdotool", "getwindowfocus", "getwindowname"],
                ["xdotool", "getactivewindow", "getwindowname"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=5)
            print(f"   [x11] {' '.join(cmd[:2])} rc={r.returncode} "
                  f"out={(r.stdout or '').strip()[:200]!r} err={(r.stderr or '').strip()[:120]!r}")
        except Exception as e:
            print(f"   [x11] {' '.join(cmd[:2])} 异常: {e}")
    try:
        r = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=5)
        lines = (r.stdout or "").splitlines()
        print(f"   [x11] xwininfo -root -tree rc={r.returncode} lines={len(lines)}")
        for ln in lines[:25]:
            print("      " + ln[:200])
    except Exception as e:
        print(f"   [x11] xwininfo 异常: {e}")
    try:
        import pyautogui
        print(f"   [x11] pyautogui.size={pyautogui.size()} pos={pyautogui.position()}")
    except Exception as e:
        print(f"   [x11] pyautogui 信息失败: {e}")

def _root_screenshot(name):
    if os.name == "nt":
        return
    os.makedirs(DEBUG_DIR, exist_ok=True)
    path = os.path.join(DEBUG_DIR, name)
    for args in (["scrot", "-p", "-o", path], ["scrot", "-o", path]):
        try:
            r = subprocess.run(args, capture_output=True, timeout=8)
            if r.returncode == 0 and os.path.exists(path):
                print(f"   [root-shot] {path}")
                return
        except Exception:
            pass
    print(f"   [root-shot] 失败: {path}")

def _x11_focus_chrome():
    if os.name == "nt":
        return None
    wids = []
    for cls in ("chrome", "chromium", "google-chrome", "Google-chrome"):
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls],
                               capture_output=True, text=True, timeout=5)
            wids += [w.strip() for w in (r.stdout or "").splitlines() if w.strip()]
        except Exception:
            pass
    wids = list(dict.fromkeys(wids))
    print(f"   [x11-focus] chrome wids={wids}")
    target = None
    for wid in wids:
        try:
            r = subprocess.run(["xdotool", "getwindowgeometry", "--shell", wid],
                               capture_output=True, text=True, timeout=3)
            geom = (r.stdout or "").strip().replace("\n", " ")
            rn = subprocess.run(["xdotool", "getwindowname", wid],
                                capture_output=True, text=True, timeout=3)
            name = (rn.stdout or "").strip()
            print(f"   [x11-focus] wid={wid} name={name!r} {geom}")
            if target is None or "BOT-HOSTING" in name.upper() or "BILLING" in name.upper():
                target = wid
        except Exception as e:
            print(f"   [x11-focus] wid={wid} 查询失败: {e}")
    if target:
        for cmd in (["xdotool", "windowraise", target],
                    ["xdotool", "windowfocus", "--sync", target],
                    ["xdotool", "windowactivate", "--sync", target]):
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
                print(f"   [x11-focus] {' '.join(cmd[:2])} rc={r.returncode} "
                      f"{((r.stderr or '') or (r.stdout or '')).strip()[:140]!r}")
            except Exception as e:
                print(f"   [x11-focus] {' '.join(cmd[:2])} 异常: {e}")
        time.sleep(0.3)
    return target

def _xdotool_click_ex(x, y, hold=0.08):
    _x11_focus_chrome()
    subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3,
                   capture_output=True)
    time.sleep(0.12)
    subprocess.run(["xdotool", "mousedown", "1"], timeout=2, capture_output=True)
    time.sleep(hold)
    subprocess.run(["xdotool", "mouseup", "1"], timeout=2, capture_output=True)

def _cdp_click_viewport(sb, x, y, hold=0.08):
    import asyncio
    import mycdp.input_ as cdp_input
    cdp = sb.cdp
    page = cdp.page
    loop = cdp.loop
    async def _go():
        MX = cdp_input.MouseButton
        await page.send(cdp_input.dispatch_mouse_event(
            "mouseMoved", x=float(x), y=float(y), button=MX.NONE, buttons=0))
        await asyncio.sleep(0.08)
        await page.send(cdp_input.dispatch_mouse_event(
            "mousePressed", x=float(x), y=float(y), button=MX.LEFT, buttons=1, click_count=1))
        await asyncio.sleep(hold)
        await page.send(cdp_input.dispatch_mouse_event(
            "mouseReleased", x=float(x), y=float(y), button=MX.LEFT, buttons=0, click_count=1))
    loop.run_until_complete(_go())

def _wait_token(sb, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        tok = turnstile_token(sb)
        if tok:
            print(f"   [token] len={len(tok)}")
            return True
        time.sleep(0.5)
    return False

def _grab_browser_logs(sb):
    driver = sb.driver
    was_disc = not _driver_connected(driver)
    try:
        if was_disc and hasattr(driver, "connect"):
            print("🔌 临时连接 chromedriver 读取 browser log...")
            driver.connect()
            time.sleep(0.8)
        logs = driver.get_log("browser")
        print(f"   [browser-log] 共 {len(logs or [])} 条, 最近:")
        for entry in (logs or [])[-20:]:
            print(f"      {entry.get('level')}: {str(entry.get('message'))[:260]}")
    except Exception as e:
        print(f"   [browser-log] 读取失败: {e}")
    finally:
        if was_disc and _driver_connected(driver):
            try:
                driver.disconnect()
                print("🔌 已再次断开 chromedriver")
            except Exception as e:
                print(f"   [browser-log] 断开失败: {e}")

def solve_turnstile_debug(sb, timeout=120, tag="Turnstile", first_wait=6) -> bool:
    if turnstile_token(sb):
        print(f"✅ {tag}已通过(已获取 token)")
        return True
    print("ℹ️ [TS_DEBUG] 启用 Turnstile 多策略诊断")
    if os.environ.get("TS_CDP_CONSOLE", "") == "1":
        _install_cdp_console(sb)
    _ts_state(sb, "init")
    _fp_diag(sb)
    time.sleep(first_wait)
    coords = _locate_turnstile(sb)
    if not coords:
        print("❌ 未能定位 Turnstile 组件")
        return False
    try:
        ax, ay, rect, inner_h = _turnstile_screen_xy(sb, coords)
    except Exception as e:
        print(f"❌ 计算屏幕坐标失败: {e}")
        return False
    print(f"🎯 Turnstile 组件 ({coords.get('wx')},{coords.get('wy')} "
          f"{coords.get('ww')}x{coords.get('wh')}) 视口({coords['cx']},{coords['cy']})")
    print(f"🖥️ 窗口位置={rect}, innerHeight={inner_h} -> 屏幕点击 ({ax},{ay})")
    _x11_diag("before")
    _root_screenshot("debug_root_before.png")

    # Attempt 1: PyAutoGUI move + root screenshot + click
    print("🧪 [Attempt 1] PyAutoGUI move + click (WebDriver 保持断开)")
    try:
        import pyautogui
        from seleniumbase.core.browser_launcher import get_configured_pyautogui
        pyautogui = get_configured_pyautogui(pyautogui)
        pyautogui.FAILSAFE = False
        print(f"   [pyautogui] size={pyautogui.size()} pos_before={pyautogui.position()}")
        pyautogui.moveTo(ax, ay, 0.32, pyautogui.easeOutQuad)
        time.sleep(0.15)
        print(f"   [pyautogui] pos_after_move={pyautogui.position()}")
        _x11_diag("after_move")
        _root_screenshot("debug_root_after_move.png")
        time.sleep(0.3)
        pyautogui.click(x=ax, y=ay)
        print("   [pyautogui] click sent")
        _root_screenshot("debug_root_after_click.png")
    except Exception as e:
        print(f"   ⚠️ PyAutoGUI 尝试异常: {type(e).__name__}: {e}")
    for i in range(9):
        if _wait_token(sb, 5):
            print(f"✅ {tag}已通过(已获取 token) [Attempt 1 PyAutoGUI]")
            _ts_state(sb, "attempt1_ok")
            return True
        _ts_state(sb, f"attempt1_wait{(i + 1) * 5}s")
        _root_screenshot(f"debug_root_t{(i + 1) * 5}s.png")
    _turnstile_diag(sb, "debug_click1_failed", coords["cx"], coords["cy"])
    print(f"   [cdp-console] {_CDP_CONSOLE[-10:]}")

    # Attempt 1b: 600010 失败后 widget 自动恢复为复选框, 不 reset, 直接再次点击触发重试
    print("🧪 [Attempt 1b] 失败恢复后再次点击当前 widget (不 reset)")
    _ts_state(sb, "retry_before")
    _root_screenshot("debug_root_retry_before.png")
    try:
        import pyautogui
        from seleniumbase.core.browser_launcher import get_configured_pyautogui
        pyautogui = get_configured_pyautogui(pyautogui)
        pyautogui.FAILSAFE = False
        pyautogui.moveTo(ax, ay, 0.3, pyautogui.easeOutQuad)
        time.sleep(0.2)
        pyautogui.click(x=ax, y=ay)
        print("   [pyautogui] retry click sent")
        _root_screenshot("debug_root_retry_after_click.png")
    except Exception as e:
        print(f"   ⚠️ PyAutoGUI 重试点击异常: {type(e).__name__}: {e}")
    for i in range(6):
        if _wait_token(sb, 5):
            print(f"✅ {tag}已通过(已获取 token) [Attempt 1b 恢复后重点]")
            _ts_state(sb, "attempt1b_ok")
            return True
        _ts_state(sb, f"retry_wait{(i + 1) * 5}s")
        _root_screenshot(f"debug_root_retry_t{(i + 1) * 5}s.png")
    _turnstile_diag(sb, "debug_retry_failed", coords["cx"], coords["cy"])

    # Attempt 2: pure CDP mouse events (no WebDriver connection)
    res = reset_turnstile(sb)
    print(f"🔄 reset: {res}")
    time.sleep(2.5)
    print("🧪 [Attempt 2] 纯 CDP 鼠标事件 (viewport 坐标)")
    try:
        _cdp_click_viewport(sb, coords["cx"], coords["cy"])
        print("   [cdp-input] click sent")
    except Exception as e:
        print(f"   ⚠️ CDP 点击异常: {type(e).__name__}: {e}")
    if _wait_token(sb, 8):
        print(f"✅ {tag}已通过(已获取 token) [Attempt 2 CDP]")
        _ts_state(sb, "attempt2_ok")
        return True
    _ts_state(sb, "attempt2_failed")
    _turnstile_diag(sb, "debug_click2_failed", coords["cx"], coords["cy"])
    print(f"   [cdp-console] {_CDP_CONSOLE[-10:]}")

    # Attempt 3: xdotool with explicit X11 focus/raise
    res = reset_turnstile(sb)
    print(f"🔄 reset: {res}")
    time.sleep(2.5)
    print("🧪 [Attempt 3] xdotool 显式聚焦 + 鼠标点击")
    try:
        _x11_focus_chrome()
        _x11_diag("after_focus")
        _root_screenshot("debug_root_after_focus.png")
        _xdotool_click_ex(ax, ay)
        print("   [xdotool] click sent")
    except Exception as e:
        print(f"   ⚠️ xdotool 点击异常: {type(e).__name__}: {e}")
    if _wait_token(sb, 8):
        print(f"✅ {tag}已通过(已获取 token) [Attempt 3 xdotool]")
        _ts_state(sb, "attempt3_ok")
        return True
    _ts_state(sb, "attempt3_failed")
    _turnstile_diag(sb, "debug_click3_failed", coords["cx"], coords["cy"])
    print(f"   [cdp-console] {_CDP_CONSOLE[-10:]}")

    _grab_browser_logs(sb)
    _root_screenshot("debug_root_final.png")
    return bool(turnstile_token(sb))

def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    if os.environ.get("TS_DEBUG", "") == "1":
        return solve_turnstile_debug(sb, timeout=100, tag="Turnstile", first_wait=6)
    return solve_turnstile(sb, timeout=100, tag="Turnstile", first_wait=8)

# 等待弹窗中的续期按钮解除 disabled (Turnstile 通过后前端回调解锁)
RENEW_BTN_READY_JS = """
var btns = document.querySelectorAll('div[role="dialog"] button.btn-primary, #renew-dialog button.btn-primary');
if (!btns.length) btns = document.querySelectorAll('button.btn-primary');
for (var i = 0; i < btns.length; i++) {
    var b = btns[i];
    if (b.disabled) continue;
    var txt = (b.textContent || '');
    if (txt.indexOf('Renew') < 0) continue;
    var r = b.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) return true;
}
return false;
"""

def wait_enabled_renew_button(sb, timeout=20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, RENEW_BTN_READY_JS, False):
            return True
        time.sleep(1)
    return False

# 获取当前出口ip
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

# 时间格式化
def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(':')
        h = int(h)
        m = int(m)
        if h > 0:
            return f"{h}h{m}min"
        else:
            return f"{m}min"
    except:
        return countdown_str

# 归一化日期为 YYYY/MM/DD (支持 2026/11/15, 11/15/2026, 2026-11-15, 15 Nov 2026, Nov 15 2026)
_MONTH_NUM = {}
for _i, _name in enumerate(["january", "february", "march", "april", "may", "june",
                            "july", "august", "september", "october", "november", "december"], 1):
    _MONTH_NUM[_name] = _i
    _MONTH_NUM[_name[:3]] = _i

def normalize_any_date(s: str) -> str:
    s = s.strip()
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m:
        return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}"
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{4})$", s)          # MM/DD/YYYY
    if m:
        return f"{m.group(3)}/{int(m.group(1)):02d}/{int(m.group(2)):02d}"
    m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})$", s)  # 15 Nov 2026
    if m and m.group(2).lower()[:3] in _MONTH_NUM:
        return f"{m.group(3)}/{_MONTH_NUM[m.group(2).lower()[:3]]:02d}/{int(m.group(1)):02d}"
    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$", s)  # Nov 15, 2026
    if m and m.group(1).lower()[:3] in _MONTH_NUM:
        return f"{m.group(3)}/{_MONTH_NUM[m.group(1).lower()[:3]]:02d}/{int(m.group(2)):02d}"
    return s

DATE_RE = r"(\d{4}/\d{1,2}/\d{1,2}|\d{1,2}/\d{1,2}/\d{4})"
# 数字日期 + 英文月份日期 (站点当前显示 "Expires 15 Nov 2026. Renew manually to extend it for 4 days.")
ANY_DATE_RE = (r"(\d{4}/\d{1,2}/\d{1,2}|\d{1,2}/\d{1,2}/\d{4}"
               r"|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})")

# 页面内嵌 SvelteKit 后端数据 (最精确)
RENEWAL_DUE_RE   = re.compile(r'freeRenewalDueAt"\s*:\s*"(\d{4}-\d{2}-\d{2})')
RENEWAL_OPENS_RE = re.compile(r'freeRenewalOpensAt"\s*:\s*"(\d{4}-\d{2}-\d{2}T[\d:.]+Z)')

# 获取过期日期
def extract_expiry_date(page_source: str) -> str:
    candidates = [
        RENEWAL_DUE_RE.search(page_source),                            # freeRenewalDueAt: 2026-11-15T...
        re.search(r"[Ee]xpires\s*[:\-]?\s*" + ANY_DATE_RE, page_source),  # Expires 15 Nov 2026
        re.search(DATE_RE, page_source),                               # 兜底: 纯数字日期
        re.search(ANY_DATE_RE, page_source),
    ]
    for m in candidates:
        if m:
            return normalize_any_date(m.group(1))
    return None

# 优先从 DOM 的 st-meta 元素提取到期日期 (不依赖页面语言)
def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            if sb.is_element_present(selector):
                match = re.search(ANY_DATE_RE, sb.get_text(selector))
                if match:
                    return normalize_any_date(match.group(1))
        except Exception:
            pass
    return None

# 续期冷却/倒计时识别 (同步自上游: "Renewal cooldown HH:MM:SS" / "Renew in HH:MM:SS", 兼容 "3d " 前缀)
COOLDOWN_RE = re.compile(
    r"(?:Renewal cooldown|Renew in)\s*[:\-]?\s*(?:(\d{1,4})\s*(?:d|days?)\s*)?(\d{1,3}:\d{2}:\d{2})", re.I)

def find_cooldown(text: str):
    m = COOLDOWN_RE.search(text)
    if not m:
        return None
    days, hms = m.group(1), m.group(2)
    if days:
        total_h = int(days) * 24 + int(hms.split(':')[0])
        return f"{total_h:02d}:{hms.split(':', 1)[1]}"
    return hms

# 续期成功提示识别 (兜底)
SUCCESS_RE = re.compile(r"renew\w*\s*(?:success|successful|successfully)|has been renewed|renewed successfully", re.I)

#   Discord OAuth 登录（SESSION_TOKEN 失效时的备用方案）
DISCORD_CLIENT_ID   = "884382422530158623"
OAUTH_REDIRECT_URI  = "https://bot-hosting.net/login"
OAUTH_SCOPE         = "identify email guilds"
DISCORD_API         = "https://discord.com/api/v9/oauth2/authorize"
DISCORD_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)
STATE_RE = re.compile(r"[?&]state=([^&]+)")


def capture_discord_state(sb) -> str:
    """打开 /login/discord，从落地页 URL 里提取本次会话的 state"""
    print("🔎 获取 Discord OAuth state...")
    sb.uc_open_with_reconnect("https://bot-hosting.net/login/discord", reconnect_time=4)
    time.sleep(2)

    url = sb.get_current_url()
    if "discord.com" not in url:
        print(f"⚠️ 未跳转到 Discord 相关页面，当前 URL：{url}")
        return ""

    m = STATE_RE.search(url)
    if not m:
        print(f"❌ 未能从 URL 中解析出 state，当前 URL：{url}")
        return ""

    state = urllib.parse.unquote(m.group(1))
    print(f"✅ 已捕获 state（当前落地页：{urllib.parse.urlparse(url).path}）")
    return state


def discord_authorize(state: str) -> str:
    """用 DC_TOKEN 直接完成 Discord 侧授权，返回跳转回 bot-hosting.net 的 location"""
    query = urllib.parse.urlencode({
        "client_id":     DISCORD_CLIENT_ID,
        "response_type": "code",
        "redirect_uri":  OAUTH_REDIRECT_URI,
        "scope":         OAUTH_SCOPE,
        "state":         state,
    })
    authorize_url = f"{DISCORD_API}?{query}"

    referer = (
        "https://discord.com/oauth2/authorize?" +
        urllib.parse.urlencode({
            "client_id":     DISCORD_CLIENT_ID,
            "redirect_uri":  OAUTH_REDIRECT_URI,
            "response_type": "code",
            "scope":         OAUTH_SCOPE,
            "state":         state,
        })
    )

    headers = {
        "accept":           "*/*",
        "authorization":    DC_TOKEN,
        "content-type":     "application/json",
        "origin":           "https://discord.com",
        "referer":          referer,
        "user-agent":       DISCORD_UA,
        "x-discord-locale": "zh-CN",
    }

    body = json.dumps({
        "permissions": "0",
        "authorize": True,
        "integration_type": 0,
        "location_context": {
            "guild_id": "10000",
            "channel_id": "10000",
            "channel_type": 10000,
        },
    })

    # 如果配置了代理，Discord API 请求也走代理
    proxies = None
    _is_proxy = os.environ.get("IS_PROXY", "false").lower() == "true"
    _proxy_server = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    if _is_proxy:
        proxies = {"http": _proxy_server, "https": _proxy_server}

    try:
        resp = requests.post(authorize_url, headers=headers, data=body, proxies=proxies, timeout=20)
        if resp.status_code != 200:
            print(f"❌ Discord OAuth2 授权失败: HTTP {resp.status_code} - {resp.text[:300]}")
            return ""
        resp_data = resp.json()
    except Exception as e:
        print(f"❌ Discord OAuth2 授权异常: {e}")
        return ""

    location = resp_data.get("location", "")
    if not location:
        print(f"❌ 授权响应中未找到 location 字段: {resp_data}")
        return ""

    masked = re.sub(r"code=[^&]+", "code=***", location)
    print(f"✅ 拿到回调 URL: {masked}")
    return location


def do_discord_login(sb) -> bool:
    """通过 Discord Token 走完整 OAuth 流程登录 bot-hosting.net"""
    print("\n🔑 通过 Discord Token 登录...")

    state = capture_discord_state(sb)
    if not state:
        dump_debug(sb, "login_no_state")
        return False

    location = discord_authorize(state)
    if not location:
        return False

    print("↩️ 携带授权码打开回调链接...")
    sb.uc_open_with_reconnect(location, reconnect_time=4)
    time.sleep(3)

    url = sb.get_current_url()

    if "/error/banned" in url:
        print("🚫 账号已被封禁")
        dump_debug(sb, "login_banned")
        return False

    if "bot-hosting.net" not in url:
        print(f"❌ 回调后未跳转至 bot-hosting.net，当前 URL：{url}")
        dump_debug(sb, "login_no_redirect")
        return False

    try:
        body_text = sb.get_text("body")
    except Exception:
        body_text = ""
    if "fraud" in body_text.lower():
        print("🚫 触发风控（fraud attempt），可能是 IP 被拦截")
        dump_debug(sb, "login_fraud")
        return False

    for _ in range(30):
        url = sb.get_current_url()
        path = urllib.parse.urlparse(url).path
        if "bot-hosting.net" in url and path != "/login" and not path.startswith("/login/discord"):
            print(f"✅ Discord OAuth 登录成功！当前页面：{url}")
            return True
        time.sleep(0.5)

    print(f"❌ 登录超时或未跳转成功，最终停留在：{url}")
    dump_debug(sb, "login_timeout")
    return False


# 读取账单页的完整文本(text+source)并提取到期日期/冷却/下次可续期时间
def read_billings_state(sb):
    try:
        page = sb.get_page_text() + "\n" + sb.get_page_source()
    except Exception:
        page = sb.get_page_source()
    expiry = get_expiry_from_dom(sb) or extract_expiry_date(page)
    cooldown = find_cooldown(page)
    m = RENEWAL_OPENS_RE.search(page)
    opens_at = m.group(1)[:16].replace('T', ' ') if m else None
    return page, expiry, cooldown, opens_at


PROBE_COORDS_JS = """
function _mk(el) {
    if (!el) return null;
    var b = el.getBoundingClientRect();
    if (!b || b.width < 120 || b.width > 600 || b.height < 25 || b.height > 120) return null;
    return {cx: Math.round(b.x + 20), cy: Math.round(b.y + b.height / 2),
            wx: Math.round(b.x), wy: Math.round(b.y),
            ww: Math.round(b.width), wh: Math.round(b.height)};
}
var inp = document.querySelector('input[name="cf-turnstile-response"]');
if (inp) {
    var c0 = _mk(inp.previousElementSibling);
    if (c0) return c0;
}
var sels = ['#turnstile-container > *', 'iframe[src*="challenges.cloudflare.com"]', '.cf-turnstile'];
for (var si = 0; si < sels.length; si++) {
    var els = document.querySelectorAll(sels[si]);
    for (var i = 0; i < els.length; i++) {
        var c1 = _mk(els[i]);
        if (c1) return c1;
    }
}
var demo = document.querySelector('div[style*="width:300px"]');
if (demo) return _mk(demo);
return null;
"""

def _probe_page_text(sb):
    try:
        return str(js(sb, "return document.body ? (document.body.innerText || '') : '';", "") or "")
    except Exception as e:
        return f"<text error: {e}>"

def _probe_dump(sb, tag, max_print=1800):
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        txt = _probe_page_text(sb)
        with open(os.path.join(DEBUG_DIR, f"probe_{tag}.txt"), "w", encoding="utf-8") as f:
            f.write(txt)
        sb.save_screenshot(os.path.join(DEBUG_DIR, f"probe_{tag}.png"))
        print(f"   [probe:{tag}] text_len={len(txt)}")
        print("   ----- probe text begin -----")
        print(txt[:max_print])
        print("   ----- probe text end -----")
    except Exception as e:
        print(f"   [probe:{tag}] dump 失败: {e}")

def _probe_find_coords(sb, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        c = js(sb, PROBE_COORDS_JS, None)
        if c:
            return c
        time.sleep(0.5)
    return None

def debug_probe_official(sb):
    print("🧪 [TS_PROBE] 官方 Turnstile 诊断页/演示页环境对照测试")
    _fp_diag(sb)
    targets = [
        ("troubleshooter", "https://browser-compat.turnstile.workers.dev/", 6, 35),
        ("demo_managed", "https://turnstile-demo.pages.dev/", 4, 30),
    ]
    for name, url, first_wait, total_wait in targets:
        print(f"🌐 [TS_PROBE] 打开 {name}: {url}")
        try:
            sb.open(url)
            wait_document_ready(sb)
            time.sleep(first_wait)
            _probe_dump(sb, f"{name}_initial", 1000)
            coords = _probe_find_coords(sb, 15)
            print(f"   [probe:{name}] coords={coords}")
            if coords:
                ax, ay, rect, inner_h = _turnstile_screen_xy(sb, coords)
                print(f"   [probe:{name}] click=({ax},{ay}) rect={rect} innerH={inner_h}")
                _root_screenshot(f"probe_root_{name}_before.png")
                import pyautogui
                from seleniumbase.core.browser_launcher import get_configured_pyautogui
                pyautogui = get_configured_pyautogui(pyautogui)
                pyautogui.FAILSAFE = False
                pyautogui.moveTo(ax, ay, 0.3, pyautogui.easeOutQuad)
                time.sleep(0.2)
                pyautogui.click(x=ax, y=ay)
                print("   [probe] click sent")
            steps = max(1, total_wait // 5)
            for i in range(steps):
                time.sleep(5)
                tok = turnstile_token(sb)
                txt = _probe_page_text(sb)
                flat = " | ".join([ln.strip() for ln in txt.splitlines() if ln.strip()])
                print(f"   [probe:{name}] t{(i+1)*5}s tokenLen={len(tok)} text={flat[:320]!r}")
                _root_screenshot(f"probe_root_{name}_t{(i+1)*5}s.png")
            _probe_dump(sb, f"{name}_final", 3500)
        except Exception as e:
            print(f"⚠️ [TS_PROBE] {name} 异常: {type(e).__name__}: {e}")
    return 0


# 主流程
def main():
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        sb_kwargs["proxy"] = PROXY_SERVER
    else:
        print("🍭 未使用代理，直连访问")

    global _LOGIN_METHOD

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        if os.environ.get("TS_PROBE", "") == "1":
            return debug_probe_official(sb)

        login_ok = False

        # 方式1: SESSION_TOKEN Cookie 登录（默认）
        if SESSION_TOKEN:
            print("🚀 启动浏览器...")
            sb.open(f"{BASE_URL}/")
            sb.wait_for_ready_state_complete()
            sb.sleep(2)

            print("📝 注入 Cookie...")
            for name, value in COOKIES.items():
                if value:
                    sb.add_cookie({"name": name, "value": value, "domain": "bot-hosting.net"})

            print(f"🌐 访问 {BASE_URL}/dash/billings ...")
            sb.open(f"{BASE_URL}/dash/billings")
            wait_document_ready(sb)
            sb.sleep(3)
            current_url = sb.get_current_url()
            current_title = sb.get_title()
            print(f"📝 当前URL: {current_url}, Title: {current_title}")
            if os.environ.get("TS_DEBUG", "") == "1":
                print(f"   [dbg] billings loaded: connected={_driver_connected(sb.driver)} "
                      f"cdp={getattr(sb.driver, '_is_using_cdp', None)}")

            # 站点路由已从 /a/billings 迁移到 /dash/billings, 断言用通用 billings 路径
            if "billings" in current_url.lower() and "/login" not in current_url and "error=" not in current_url:
                login_ok = True
                print("✅ SESSION_TOKEN 登录成功, 当前已到达账单页")
            else:
                print(f"❌ SESSION_TOKEN 登录失败，当前URL: {current_url}, 当前标题: {current_title}")

        # 方式2: Discord OAuth 登录（备用）
        if not login_ok and DC_TOKEN:
            _LOGIN_METHOD = "Discord Token"
            print("\n🔄 SESSION_TOKEN 登录失败或未配置，尝试 Discord OAuth 登录...")
            if do_discord_login(sb):
                print(f"🌐 访问 {BASE_URL}/dash/billings ...")
                sb.open(f"{BASE_URL}/dash/billings")
                wait_document_ready(sb)
                sb.sleep(3)
                current_url = sb.get_current_url()
                current_title = sb.get_title()
                print(f"📝 当前URL: {current_url}, Title: {current_title}")

                if "billings" in current_url.lower():
                    login_ok = True
                    print("✅ Discord OAuth 登录成功,当前已到达账单页")
                else:
                    print(f"❌ Discord OAuth 登录后仍未到达账单页，当前URL: {current_url}")
            else:
                print("❌ Discord OAuth 登录失败")

        if not login_ok:
            error_msg = "Cookie 已失效或页面异常"
            if not SESSION_TOKEN and DC_TOKEN:
                error_msg = "Discord OAuth 登录失败"
            elif SESSION_TOKEN and DC_TOKEN:
                error_msg = "SESSION_TOKEN 和 Discord OAuth 均失败"
            dump_debug(sb, "login_failed")
            send_telegram_message(format_notification("❌ 登录失败", error=error_msg))
            return 1

        if _LOGIN_METHOD == "Discord Token":
            print("ℹ️ 本次使用 Discord OAuth 登录，新的 SESSION_TOKEN 将自动更新到 Secrets")

        # 提取当前到期日期 (DOM st-meta 优先 + 页面全文/后端数据兜底)
        sb.sleep(3)
        page, current_expiry, current_cooldown, opens_at = read_billings_state(sb)
        dump_debug(sb, "billings_login")
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}")
        else:
            print("⚠️ 未能提取当前到期日期")
        if current_cooldown:
            print(f"ℹ️ 页面当前冷却状态: {current_cooldown}")

        # 寻找外部续期按钮
        outer_renew_selector = None
        countdown_text = None
        possible_selectors = [
            'button:contains("Renew")',
            'button:contains("Renew free plan")',
            'a:contains("Renew")',
            '[class*="renew"]',
            '[class*="Renew"]',
        ]

        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    button_text = sb.get_text(selector)
                    # "Renew in HH:MM:SS" / "Renewal cooldown HH:MM:SS" 都表示冷却中
                    cooldown = find_cooldown(button_text)
                    if cooldown:
                        countdown_text = cooldown
                        print(f"⏳ 续期冷却中, 未到续期时间: '{button_text.strip()}'")
                        break
                    elif "Renew" in button_text:
                        outer_renew_selector = selector
                        print(f"✅ 续期按钮可用: '{button_text.strip()}'")
                        break
            except Exception:
                pass

        # 点击外部续期按钮等待弹窗
        if outer_renew_selector:
            print("🔄 点击外部续期按钮，等待验证窗口...")
            try:
                sb.sleep(2)
                driver = sb.driver
                if _driver_connected(driver) and hasattr(driver, "disconnect"):
                    driver.disconnect()
                    print("🔌 外部按钮点击前断开 chromedriver")
                if os.environ.get("TS_DEBUG", "") == "1":
                    print(f"   [dbg] before outer click: connected={_driver_connected(driver)} "
                          f"cdp={getattr(driver, '_is_using_cdp', None)}")
                sb.click(outer_renew_selector)
                if os.environ.get("TS_DEBUG", "") == "1":
                    print(f"   [dbg] after outer click: connected={_driver_connected(driver)} "
                          f"cdp={getattr(driver, '_is_using_cdp', None)}")
            except Exception as e:
                print(f"❌ 点击外部按钮失败: {e}")
                dump_debug(sb, "renew_outer_click_failed")
                send_telegram_message(format_notification("❌ 续期失败", error="点击外部续期按钮出错"))
                return 1

            # 弹窗加载期间保持 WebDriver 断开，让 Turnstile 脚本在无驱动连接状态下加载
            try:
                time.sleep(0.5)
                driver = sb.driver
                is_cdp = bool(getattr(driver, "_is_using_cdp", False))
                if _driver_connected(driver):
                    if hasattr(driver, "disconnect"):
                        driver.disconnect()
                        print("🔌 弹窗加载期间断开 chromedriver (12s)...")
                        time.sleep(12.0)
                        if not is_cdp and hasattr(driver, "reconnect"):
                            driver.reconnect(0.1)
                            print("🔗 chromedriver 已重连")
                        else:
                            print("ℹ️ 保持 CDP 模式(WebDriver 断开)继续")
                    else:
                        sb.sleep(12)
                else:
                    print("ℹ️ chromedriver 已断开/CDP 模式, 等待弹窗加载 (12s)...")
                    time.sleep(12.0)
                    if not is_cdp and hasattr(driver, "connect"):
                        driver.connect()
                        print("🔗 chromedriver 已重连")
                sb.sleep(3)
            except Exception as e:
                print(f"⚠️ 弹窗加载期间断开/等待失败: {e}")
                try:
                    if not getattr(sb.driver, "_is_using_cdp", False) and not _driver_connected(sb.driver):
                        sb.driver.connect()
                except Exception:
                    pass

            # 处理弹窗中的 Turnstile (断开驱动 + 原生点击 + token 轮询 + 重置重试)
            turnstile_passed = True  # 未检测到 Turnstile 时视为无需验证
            if wait_turnstile_present(sb):
                turnstile_passed = handle_turnstile(sb)
            else:
                print("ℹ️ 未检测到 Turnstile")

            if not turnstile_passed:
                print("❌ Turnstile 验证最终未通过，脚本退出")
                dump_debug(sb, "renew_turnstile_failed")
                send_telegram_message(format_notification("❌ 续期失败", error="Turnstile 验证未通过"))
                return 1

            # 点击续期按钮 (等待 Turnstile 回调解锁按钮, 上游新选择器优先, 文本选择器兜底)
            print("⏳ 等待续期按钮可用并点击...")
            if not wait_enabled_renew_button(sb, timeout=20):
                print("⚠️ 等待续期按钮解除禁用超时, 仍尝试点击...")

            modal_button_clicked = False
            for selector in ['div[role="dialog"] button.btn-primary:not([disabled])',
                             'button.btn-primary:not([disabled])',
                             'button:contains("Renew for 4 days")']:
                try:
                    sb.click(selector, timeout=8)
                    modal_button_clicked = True
                    print(f"✅ 已点击续期按钮 ({selector})")
                    break
                except Exception as e:
                    print(f"续期按钮点击失败 ({selector}): {e}")

            if not modal_button_clicked:
                print("❌ 未能点击续期按钮，脚本退出")
                dump_debug(sb, "renew_button_click_failed")
                send_telegram_message(format_notification("❌ 续期失败", error="未能点击续期按钮"))
                return 1

            print("⏳ 等待新的过期时间...")
            sb.sleep(6)

            # 提取新的到期日期和冷却倒计时
            new_page, new_expiry, new_cooldown, _ = read_billings_state(sb)
            dump_debug(sb, "billings_after_renew")

            # 兜底: 刷新页面再读一次 (有些前端需要刷新后才显示新的到期时间)
            if not new_cooldown and not (new_expiry and new_expiry != current_expiry):
                print("🔄 首次读取未见变化, 刷新页面重新确认...")
                try:
                    sb.refresh()
                    wait_document_ready(sb)
                    sb.sleep(4)
                    new_page, new_expiry2, new_cooldown, _ = read_billings_state(sb)
                    if new_expiry2:
                        new_expiry = new_expiry2
                    dump_debug(sb, "billings_after_refresh")
                except Exception as e:
                    print(f"⚠️ 刷新确认失败: {e}")

            success_hit = bool(SUCCESS_RE.search(new_page))
            if new_cooldown:
                print(f"✅ 续期成功！新的冷却倒计时: {new_cooldown}")
                if new_expiry:
                    print(f"📅 新的到期日期: {new_expiry}")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra=f"⏱️ 可续期时间: {format_countdown(new_cooldown)}后",
                        expiry_date=new_expiry or "（未获取到）"
                    )
                )
            elif new_expiry and current_expiry and new_expiry != current_expiry:
                print(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra="到期日期已更新",
                        expiry_date=new_expiry
                    )
                )
            elif success_hit:
                print("✅ 页面显示续期成功提示")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra="页面显示续期成功",
                        expiry_date=new_expiry or "（未获取到）"
                    )
                )
            else:
                print("⚠️ 续期结果未知，到期日期未变化，请手动检查（已导出 debug 现场）")
                send_telegram_message(
                    format_notification(
                        "⚠️ 续期可能未成功",
                        extra="请登录后台检查",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
                return 1

        else:
            if countdown_text:
                friendly = format_countdown(countdown_text)
                print(f"⏳ 未到续期时间，倒计时: {countdown_text} ({friendly})")
                extra = f"⏱️ 可续期时间: {friendly}后"
                if opens_at:
                    extra += f"（约 {opens_at} UTC 开放）"
                send_telegram_message(
                    format_notification(
                        "⏳ 未到续期时间",
                        extra=extra,
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            else:
                print("ℹ️ 未找到续期按钮或倒计时，状态未知（已导出 debug 现场）")
                dump_debug(sb, "billings_no_button")
                send_telegram_message(
                    format_notification(
                        "ℹ️ 无需续期",
                        extra="当前状态未知，请手动检查",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
                return 1

        # 更新SESSION_TOKEN
        print("🔄 检查 SESSION_TOKEN 是否需要更新")
        new_token, token_expiry = get_cookie_info(sb, "session_token")
        old_token = SESSION_TOKEN

        if should_update_cookie(new_token, old_token, token_expiry):
            print("🔄 SESSION_TOKEN 需要更新")
            if GH_TOKEN:
                if update_github_secret("SESSION_TOKEN", new_token):
                    print("✅ SESSION_TOKEN 更新成功")
                else:
                    print("⚠️ 更新失败，请检查 GH_TOKEN 权限")
            else:
                print("⚠️ 未设置 GH_TOKEN，无法自动更新")
                print(f"📋 请手动设置 SESSION_TOKEN = {new_token[:4]}...{new_token[-4:]}")
        else:
            print("✅ SESSION_TOKEN 无需更新")

        print("🏁 脚本执行完毕")
        return 0

if __name__ == "__main__":
    sys.exit(main())
