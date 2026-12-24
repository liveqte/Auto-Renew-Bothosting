#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, json, random, requests, subprocess
import urllib.request, urllib.parse, urllib.error
from datetime import datetime
from seleniumbase import SB
from selenium.webdriver.common.action_chains import ActionChains

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱,只用于通知使用，可随意填写
SESSION_TOKEN = os.environ.get("SESSION_TOKEN") or ""   # session token，默认登录方式,非必须
DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN") or ""   # Discord Token 备用登录方式, 失败时才使用,必须填写
GH_TOKEN      = os.environ.get("GH_TOKEN") or ""        # GitHub PAT token,用于自动更新session token,可选
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token

BASE_URL = "https://bot-hosting.net"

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


def sanitize_url(url: str) -> str:
    """隐藏 URL 中可能包含的 OAuth code / state / token 等敏感参数"""
    url = str(url or "")
    return re.sub(r"([?&](?:code|state|session_token|token)=)[^&#]+", r"\1***", url, flags=re.I)


# 获取cookie到期时间
def get_cookie_info(sb, name):
    try:
        cookies = sb.get_cookies()
    except Exception:
        cookies = []
    for c in cookies:
        if c.get("name") == name:
            value = c.get("value")
            expiry_ts = c.get("expiry")
            expiry_dt = None
            try:
                if expiry_ts and float(expiry_ts) > 0:
                    expiry_dt = datetime.fromtimestamp(float(expiry_ts))
            except Exception:
                expiry_dt = None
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


# ---------- 页面基础工具 (SeleniumBase UC Chrome) ----------
def js(sb, script, default=None):
    """在页面主世界执行脚本 (script 内可使用 return)，兼容 CDP 模式"""
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception:
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception:
            return default


def goto(sb, url, reconnect=4):
    try:
        sb.uc_open_with_reconnect(url, reconnect_time=reconnect)
    except Exception as e:
        print(f"⚠️ 打开页面异常({type(e).__name__}: {str(e)[:120]})，回退普通打开")
        try:
            sb.open(url)
        except Exception as e2:
            print(f"⚠️ 普通打开也失败: {type(e2).__name__}: {str(e2)[:120]}")


def wait_document_ready(sb, timeout=20) -> bool:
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


def page_text(sb) -> str:
    try:
        return js(sb, "return document.body ? (document.body.innerText || '') : '';", "") or ""
    except Exception:
        return ""


def page_source(sb) -> str:
    try:
        return sb.get_page_source() or ""
    except Exception:
        return ""


def real_click_element(sb, element) -> bool:
    """真实点击元素，失败时回退 ActionChains / JS 点击"""
    try:
        sb.driver.execute_script(
            "arguments[0].scrollIntoView({block:'center',inline:'nearest'});", element)
        time.sleep(0.2)
    except Exception:
        pass
    try:
        element.click()
        return True
    except Exception:
        pass
    try:
        ActionChains(sb.driver).move_to_element(element).pause(
            random.uniform(0.2, 0.5)).click().perform()
        return True
    except Exception:
        pass
    try:
        sb.driver.execute_script("arguments[0].click();", element)
        return True
    except Exception:
        return False


# ---------- Turnstile 处理 ----------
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


def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""


# Turnstile 脚本异步渲染，轮询等待组件出现
def wait_turnstile_present(sb, timeout=15) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(0.5)
    return False


def locate_turnstile(sb, locate_timeout=10):
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None)
        if coords:
            return coords
        time.sleep(0.5)
    return None


def reset_turnstile(sb) -> str:
    res = js(sb, TURNSTILE_RESET_JS, "")
    return res if isinstance(res, str) else str(res)


def cdp_click_turnstile(sb, coords) -> bool:
    """通过 CDP 派发真实鼠标事件点击 Turnstile 复选框"""
    try:
        x = float(coords["cx"])
        y = float(coords["cy"])
    except Exception:
        return False
    print(f"🎯 Turnstile 组件 ({coords.get('wx')},{coords.get('wy')} "
          f"{coords.get('ww')}x{coords.get('wh')}) 视口({int(x)},{int(y)})")
    try:
        for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
            sb.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                "type": typ, "x": x, "y": y, "button": "left",
                "clickCount": 0 if typ == "mouseMoved" else 1,
                "buttons": 1 if typ == "mousePressed" else 0,
                "pointerType": "mouse",
            })
            time.sleep(0.06)
        print("🖱️ 已点击 Turnstile 复选框, 等待验证结果...")
        return True
    except Exception as e:
        print(f"⚠️ CDP 点击 Turnstile 异常: {type(e).__name__}: {str(e)[:160]}")
        return False


def _selenium_click_turnstile(sb) -> bool:
    """回退：用 SeleniumBase 自带的图形界面点击"""
    try:
        sb.uc_gui_click_captcha()
        print("🖱️ 已通过 uc_gui_click_captcha 点击 Turnstile")
        return True
    except Exception as e:
        print(f"⚠️ uc_gui_click_captcha 异常: {type(e).__name__}: {str(e)[:160]}")
        return False


def solve_turnstile(sb, timeout=100, tag="Turnstile", first_wait=6) -> bool:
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
            print(f"🖱️ 第 {clicks} 次处理 Turnstile 验证框...")
            coords = locate_turnstile(sb, locate_timeout=10)
            clicked = False
            if coords:
                clicked = cdp_click_turnstile(sb, coords)
            if not clicked:
                clicked = _selenium_click_turnstile(sb)
            if clicked:
                time.sleep(0.5)
                poll_until = min(deadline, time.time() + 15)
                while time.time() < poll_until:
                    if turnstile_token(sb):
                        print(f"✅ {tag}已通过(已获取 token)")
                        return True
                    time.sleep(0.8)
                print("⚠️ 本次点击后尚未获得 Turnstile token")
            else:
                print("⚠️ 未找到 Turnstile 组件坐标且 GUI 点击失败")
            res = reset_turnstile(sb)
            print(f"🔄 已尝试重置 Turnstile: {res}")
            time.sleep(2)
            next_click = time.time() + random.uniform(1.5, 3.0)
        time.sleep(0.5)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok


def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=100, tag="Turnstile", first_wait=6)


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


def wait_enabled_renew_button(sb, timeout=25) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, RENEW_BTN_READY_JS, False):
            return True
        time.sleep(1)
    return False


def _visible_elements(sb, selector, limit=40):
    try:
        elements = sb.find_elements(selector)
    except Exception:
        return []
    out = []
    for el in elements[:limit]:
        try:
            if el.is_displayed():
                out.append(el)
        except Exception:
            continue
    return out


def find_outer_renew_control(sb):
    """查找账单页外部续期按钮; 返回 (可点击的 WebElement, 冷却倒计时文本或 None, 按钮文本)"""
    possible_selectors = [
        'button',
        'a',
        '[role="button"]',
        '[class*="renew"]',
        '[class*="Renew"]',
    ]
    seen = set()
    for selector in possible_selectors:
        for item in _visible_elements(sb, selector, limit=60):
            try:
                button_text = (item.text or "").strip()
            except Exception:
                continue
            if not button_text or len(button_text) > 200:
                continue
            key = (item.id, button_text)
            if key in seen:
                continue
            seen.add(key)
            cooldown = find_cooldown(button_text)
            if cooldown:
                return None, cooldown, button_text
            if "renew" in button_text.lower():
                return item, None, button_text
    return None, None, None


def click_modal_renew_button(sb) -> bool:
    """点击弹窗中的续期按钮 (等待 Turnstile 回调解锁后)"""
    selectors = [
        'div[role="dialog"] button.btn-primary:not([disabled])',
        '#renew-dialog button.btn-primary:not([disabled])',
        'button.btn-primary:not([disabled])',
        'button',
    ]
    for selector in selectors:
        for item in _visible_elements(sb, selector, limit=10 if selector != 'button' else 60):
            try:
                txt = (item.text or "").strip()
                if "renew" not in txt.lower():
                    continue
                if not real_click_element(sb, item):
                    continue
                print(f"✅ 已点击续期按钮 ({selector}: {txt[:40]})")
                return True
            except Exception as e:
                print(f"续期按钮点击失败 ({selector}): {str(e)[:160]}")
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
    except Exception:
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
def extract_expiry_date(page_source_text: str) -> str:
    candidates = [
        RENEWAL_DUE_RE.search(page_source_text),                            # freeRenewalDueAt: 2026-11-15T...
        re.search(r"[Ee]xpires\s*[:\-]?\s*" + ANY_DATE_RE, page_source_text),  # Expires 15 Nov 2026
        re.search(DATE_RE, page_source_text),                               # 兜底: 纯数字日期
        re.search(ANY_DATE_RE, page_source_text),
    ]
    for m in candidates:
        if m:
            return normalize_any_date(m.group(1))
    return None


# 优先从 DOM 的 st-meta 元素提取到期日期 (不依赖页面语言)
def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            for el in sb.find_elements(selector)[:20]:
                try:
                    text = el.text or ""
                except Exception:
                    continue
                match = re.search(ANY_DATE_RE, text)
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

# Discord OAuth 登录（SESSION_TOKEN 失效时的备用方案）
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
    try:
        goto(sb, f"{BASE_URL}/login/discord", reconnect=4)
    except Exception as e:
        print(f"⚠️ 打开 Discord 登录入口异常: {type(e).__name__}")
    deadline = time.time() + 15
    url = sb.get_current_url()
    while time.time() < deadline:
        url = sb.get_current_url()
        if "discord.com" in url and STATE_RE.search(url):
            break
        time.sleep(0.5)

    if "discord.com" not in url:
        print(f"⚠️ 未跳转到 Discord 相关页面，当前 URL：{sanitize_url(url)}")
        return ""

    m = STATE_RE.search(url)
    if not m:
        print(f"❌ 未能从 URL 中解析出 state，当前 URL：{sanitize_url(url)}")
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
        return False

    location = discord_authorize(state)
    if not location:
        return False

    print("↩️ 携带授权码打开回调链接...")
    try:
        goto(sb, urllib.parse.urljoin(BASE_URL, location), reconnect=4)
        wait_document_ready(sb, 15)
    except Exception as e:
        print(f"❌ 打开授权回调失败: {type(e).__name__}")
        return False
    sb.sleep(3)

    url = sb.get_current_url()

    if "/error/banned" in url:
        print("🚫 账号已被封禁")
        return False

    if "bot-hosting.net" not in url:
        print(f"❌ 回调后未跳转至 bot-hosting.net，当前 URL：{sanitize_url(url)}")
        return False

    body_text = page_text(sb).lower()
    if "fraud" in body_text:
        print("🚫 触发风控（fraud attempt），可能是 IP 被拦截")
        return False

    for _ in range(30):
        url = sb.get_current_url()
        path = urllib.parse.urlparse(url).path
        if "bot-hosting.net" in url and path != "/login" and not path.startswith("/login/discord"):
            print(f"✅ Discord OAuth 登录成功！当前页面：{sanitize_url(url)}")
            return True
        time.sleep(0.5)

    print(f"❌ 登录超时或未跳转成功，最终停留在：{sanitize_url(url)}")
    return False


# 读取账单页的完整文本(text+source)并提取到期日期/冷却/下次可续期时间
def read_billings_state(sb):
    combined = page_text(sb) + "\n" + page_source(sb)
    expiry = get_expiry_from_dom(sb) or extract_expiry_date(combined)
    cooldown = find_cooldown(combined)
    m = RENEWAL_OPENS_RE.search(combined)
    opens_at = m.group(1)[:16].replace('T', ' ') if m else None
    return combined, expiry, cooldown, opens_at


def wait_billings_loaded(sb, timeout=15):
    """等待账单页主要内容/按钮渲染完成"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ready = js(sb, """
            if (document.readyState !== 'complete') return false;
            var txt = document.body ? (document.body.innerText || '') : '';
            if (!txt) return false;
            return /renew|cooldown|expires|billing/i.test(txt);
        """, False)
        if ready:
            return True
        time.sleep(0.5)
    return False


# 主流程
def main():
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
    else:
        print("🍭 未使用代理，直连访问")

    try:
        ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
        print(f"📍 当前出口IP: {ip}")
    except Exception as e:
        print(f"⚠️ 获取出口 IP 失败: {type(e).__name__}")

    global _LOGIN_METHOD
    _LOGIN_METHOD = "SESSION_TOKEN"

    chromium_args = (
        "--disable-blink-features=AutomationControlled,"
        "--no-sandbox,--disable-dev-shm-usage,"
        "--window-size=1920,1080"
    )
    sb_kwargs = {
        "uc": True,
        "xvfb": True,
        "headed": True,
        "incognito": True,
        "headless": False,
        "locale_code": "en-US",
        "chromium_arg": chromium_args,
    }
    if IS_PROXY:
        sb_kwargs["proxy"] = PROXY_SERVER

    with SB(**sb_kwargs) as sb:
        try:
            sb.driver.set_window_rect(0, 0, 1920, 1080)
        except Exception:
            pass
        try:
            return run_flow(sb, IS_PROXY)
        except Exception as e:
            print(f"🔥 流程崩溃: {type(e).__name__}: {str(e)[:300]}")
            try:
                sb.save_screenshot("crash.png")
            except Exception:
                pass
            return 1


def run_flow(sb, IS_PROXY):
    global _LOGIN_METHOD
    login_ok = False

    # 方式1: SESSION_TOKEN Cookie 登录（默认）
    if SESSION_TOKEN:
        print("🚀 启动浏览器...")
        try:
            goto(sb, f"{BASE_URL}/", reconnect=4)
            wait_document_ready(sb, 20)
            sb.sleep(2)

            print("📝 注入 Cookie...")
            for name, value in COOKIES.items():
                if not value:
                    continue
                try:
                    sb.add_cookie({
                        "name": name,
                        "value": value,
                        "domain": "bot-hosting.net",
                        "path": "/",
                    })
                except Exception as e:
                    print(f"⚠️ 注入 Cookie 失败 {name}: {type(e).__name__}: {str(e)[:120]}")

            print(f"🌐 访问 {BASE_URL}/dash/billings ...")
            goto(sb, f"{BASE_URL}/dash/billings", reconnect=4)
            wait_document_ready(sb, 20)
            wait_billings_loaded(sb, 15)
            sb.sleep(2)
            current_url = sb.get_current_url()
            current_title = sb.get_title()
            print(f"📝 当前URL: {sanitize_url(current_url)}, Title: {current_title}")

            # 站点路由已从 /a/billings 迁移到 /dash/billings, 断言用通用 billings 路径
            if "billings" in current_url.lower() and "/login" not in current_url and "error=" not in current_url:
                login_ok = True
                print("✅ SESSION_TOKEN 登录成功, 当前已到达账单页")
            else:
                print(f"❌ SESSION_TOKEN 登录失败，当前URL: {sanitize_url(current_url)}, 当前标题: {current_title}")
        except Exception as e:
            print(f"❌ SESSION_TOKEN 登录异常: {type(e).__name__}: {str(e)[:200]}")

    # 方式2: Discord OAuth 登录（备用）
    if not login_ok and DC_TOKEN:
        _LOGIN_METHOD = "Discord Token"
        print("\n🔄 SESSION_TOKEN 登录失败或未配置，尝试 Discord OAuth 登录...")
        if do_discord_login(sb):
            print(f"🌐 访问 {BASE_URL}/dash/billings ...")
            try:
                goto(sb, f"{BASE_URL}/dash/billings", reconnect=4)
                wait_document_ready(sb, 20)
                wait_billings_loaded(sb, 15)
                sb.sleep(2)
                current_url = sb.get_current_url()
                current_title = sb.get_title()
                print(f"📝 当前URL: {sanitize_url(current_url)}, Title: {current_title}")

                if "billings" in current_url.lower():
                    login_ok = True
                    print("✅ Discord OAuth 登录成功,当前已到达账单页")
                else:
                    print(f"❌ Discord OAuth 登录后仍未到达账单页，当前URL: {sanitize_url(current_url)}")
            except Exception as e:
                print(f"❌ 打开账单页异常: {type(e).__name__}: {str(e)[:200]}")
        else:
            print("❌ Discord OAuth 登录失败")

    if not login_ok:
        error_msg = "Cookie 已失效或页面异常"
        if not SESSION_TOKEN and DC_TOKEN:
            error_msg = "Discord OAuth 登录失败"
        elif SESSION_TOKEN and DC_TOKEN:
            error_msg = "SESSION_TOKEN 和 Discord OAuth 均失败"
        send_telegram_message(format_notification("❌ 登录失败", error=error_msg))
        return 1

    if _LOGIN_METHOD == "Discord Token":
        print("ℹ️ 本次使用 Discord OAuth 登录，新的 SESSION_TOKEN 将自动更新到 Secrets")

    # 提取当前到期日期 (DOM st-meta 优先 + 页面全文/后端数据兜底)
    sb.sleep(3)
    page_content, current_expiry, current_cooldown, opens_at = read_billings_state(sb)
    if current_expiry:
        print(f"📅 当前到期日期: {current_expiry}")
    else:
        print("⚠️ 未能提取当前到期日期")
    if current_cooldown:
        print(f"ℹ️ 页面当前冷却状态: {current_cooldown}")

    # 寻找外部续期按钮
    outer_renew_loc, outer_cooldown, outer_text = find_outer_renew_control(sb)
    countdown_text = outer_cooldown
    if countdown_text:
        print(f"⏳ 续期冷却中, 未到续期时间: '{outer_text.strip()}'")
    elif outer_renew_loc is not None:
        print(f"✅ 续期按钮可用: '{outer_text.strip()}'")
    else:
        # 兜底: 页面文本中查找冷却倒计时
        countdown_text = current_cooldown

    # 点击外部续期按钮等待弹窗
    if outer_renew_loc is not None:
        print("🔄 点击外部续期按钮，等待验证窗口...")
        try:
            sb.sleep(0.5)
            if not real_click_element(sb, outer_renew_loc):
                raise RuntimeError("元素点击失败")
        except Exception as e:
            print(f"❌ 点击外部按钮失败: {str(e)[:200]}")
            send_telegram_message(format_notification("❌ 续期失败", error="点击外部续期按钮出错"))
            return 1

        # 等待弹窗中的 Turnstile 组件加载
        turnstile_passed = True  # 未检测到 Turnstile 时视为无需验证
        if wait_turnstile_present(sb, timeout=20):
            turnstile_passed = handle_turnstile(sb)
        else:
            print("ℹ️ 未检测到 Turnstile")

        if not turnstile_passed:
            print("❌ Turnstile 验证最终未通过，脚本退出")
            send_telegram_message(format_notification("❌ 续期失败", error="Turnstile 验证未通过"))
            return 1

        # 点击续期按钮 (等待 Turnstile 回调解锁按钮, 上游新选择器优先, 文本选择器兜底)
        print("⏳ 等待续期按钮可用并点击...")
        if not wait_enabled_renew_button(sb, timeout=25):
            print("⚠️ 等待续期按钮解除禁用超时, 仍尝试点击...")

        if not click_modal_renew_button(sb):
            print("❌ 未能点击续期按钮，脚本退出")
            send_telegram_message(format_notification("❌ 续期失败", error="未能点击续期按钮"))
            return 1

        print("⏳ 等待新的过期时间...")
        sb.sleep(6)

        # 提取新的到期日期和冷却倒计时
        new_page, new_expiry, new_cooldown, _ = read_billings_state(sb)

        # 兜底: 刷新页面再读一次 (有些前端需要刷新后才显示新的到期时间)
        if not new_cooldown and not (new_expiry and new_expiry != current_expiry):
            print("🔄 首次读取未见变化, 刷新页面重新确认...")
            try:
                goto(sb, f"{BASE_URL}/dash/billings", reconnect=3)
                wait_document_ready(sb, 20)
                wait_billings_loaded(sb, 15)
                sb.sleep(3)
                new_page, new_expiry2, new_cooldown, _ = read_billings_state(sb)
                if new_expiry2:
                    new_expiry = new_expiry2
            except Exception as e:
                print(f"⚠️ 刷新确认失败: {str(e)[:200]}")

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
            print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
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
            print("ℹ️ 未找到续期按钮或倒计时，状态未知")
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
