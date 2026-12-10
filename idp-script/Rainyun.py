#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 雨云自动签到
# cron: 44 8,21 * * *
# 环境变量名称：RAINYUN
# 单账户填写：账号#密码
# 多账户填写：账号1#密码1@账号2#密码2
#
# 新版签到固定领取 500 积分（reward=point），不参与抽奖。
# Cap 验证由官网组件在临时 Chromium 中完成，不再调用旧 OCR 服务。
# 依赖：requests, websocket-client；系统安装 chromium。
# 青龙 Alpine 可安装：apk add chromium；Python 依赖安装 websocket-client。

"""
雨云(Rainyun)自动签到脚本
依赖：requests, websocket-client；系统 Chromium
"""

from __future__ import annotations

import os
import sys
import json
import time
import random
from datetime import datetime
from typing import List, Tuple, Dict
from pathlib import Path

# Windows 终端 UTF-8 输出（避免 emoji 打印报错）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ============================================================
# 配置常量
# ============================================================

API_BASE      = "https://api.v2.rainyun.com"
APP_URL       = "https://app.rainyun.com"

# ====== 青龙面板配置区（直接修改这里）======
# 雨云账号列表（支持多账号，格式: [("备注名", "用户名", "密码"), ...]）
ACCOUNTS = [
    ("账号1", "用户名1", "用户名1密码"),
    ("账号2", "用户名2", "用户名2密码"),
]


def parse_rainyun_accounts(raw: str) -> List[Tuple[str, str, str]]:
    """解析 RAINYUN=账号#密码@账号#密码；兼容单账户。"""
    accounts: List[Tuple[str, str, str]] = []
    for index, entry in enumerate(str(raw or "").strip().split("@"), 1):
        entry = entry.strip()
        if not entry:
            continue
        if "#" not in entry:
            raise ValueError(f"RAINYUN 第 {index} 个账户格式错误：缺少 # 分隔符")
        username, password = entry.split("#", 1)
        username = username.strip()
        password = password.strip()
        if not username or not password:
            raise ValueError(f"RAINYUN 第 {index} 个账户格式错误：账号或密码为空")
        accounts.append((f"账号{len(accounts) + 1}", username, password))
    return accounts

SCRIPT_DIR     = os.path.dirname(os.path.abspath(__file__))
COOKIES_FILE   = os.path.join(SCRIPT_DIR, "rainyun_cookies.json")
LOG_FILE       = os.path.join(SCRIPT_DIR, "rainyun_sign.log")

# ====== 提现配置 ======
# 提现金额:
#   "all"  = 提现全部积分（需达到最低提现门槛 WITHDRAW_MIN_POINTS）
#   数字    = 总积分达到该值时提现对应积分，如 60000 = 提现 60000 积分
WITHDRAW_POINTS     = os.environ.get("WITHDRAW_POINTS", "60000")
# 最低提现门槛（平台要求，"all" 模式下必须达到才能提现）
WITHDRAW_MIN_POINTS = int(os.environ.get("WITHDRAW_MIN_POINTS", "60000"))
# 提现目标: alipay(支付宝)
WITHDRAW_TARGET     = os.environ.get("WITHDRAW_TARGET", "alipay")


def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        print(line.encode('utf-8', errors='replace').decode('utf-8'), flush=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def send_qinglong_notification(title: str, content: str) -> bool:
    """调用青龙 notify.py；通知失败不影响签到业务结果。"""
    search_dirs = [SCRIPT_DIR, "/ql/data/scripts", "/ql/scripts"]
    for directory in search_dirs:
        if directory and directory not in sys.path:
            sys.path.insert(0, directory)
    try:
        from notify import send
        send(title, content)
        print("青龙通知：发送请求成功", flush=True)
        return True
    except Exception as e:
        print(f"青龙通知：发送失败（{type(e).__name__}: {e}）", flush=True)
        return False


# ============================================================
# HTTP 会话
# ============================================================

class Session:
    def __init__(self, username: str = ""):
        self.s = requests.Session()
        self.s.verify = False
        self._set_headers()
        self.dev_code      = ""
        self.rain_session  = ""
        self.csrf_token    = ""
        self.cookies_data  = {}
        self.username      = username

    def _set_headers(self):
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0",
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": APP_URL,
            "Referer": APP_URL + "/",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })

    def post(self, path, data=None, params=None, extra_headers=None):
        url = API_BASE + path
        h = dict(self.s.headers)
        if extra_headers:
            h.update(extra_headers)
        try:
            r = self.s.post(url, json=data, params=params, headers=h, timeout=20)
            # 雨云会把业务错误（如账号错误、需要验证码）放在 4xx JSON 中。
            # 先解析响应体，避免 raise_for_status() 把真正的业务原因吞掉。
            result = r.json()
            if not r.ok and not isinstance(result, dict):
                r.raise_for_status()
            return result
        except Exception as e:
            log(f"  ❌ POST {path} 失败: {e}")
            return None

    def get(self, path, params=None, extra_headers=None):
        url = API_BASE + path
        h = dict(self.s.headers)
        if extra_headers:
            h.update(extra_headers)
        try:
            r = self.s.get(url, params=params, headers=h, timeout=20)
            result = r.json()
            if not r.ok and not isinstance(result, dict):
                r.raise_for_status()
            return result
        except Exception as e:
            log(f"  ❌ GET {path} 失败: {e}")
            return None

    def save_cookies(self):
        cookies = {}
        for c in self.s.cookies:
            if c.name in ("rain-session", "dev-code", "HMACCOUNT", "X-CSRF-Token"):
                cookies[c.name] = c.value
        cookies["csrf_token"] = self.csrf_token
        cookies["dev_code"]   = self.dev_code

        # 读取已有数据,按用户名保存
        all_data = {}
        if os.path.exists(COOKIES_FILE):
            try:
                with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                    all_data = json.load(f)
            except Exception:
                all_data = {}
        all_data[self.username] = cookies
        try:
            with open(COOKIES_FILE, "w", encoding="utf-8") as f:
                json.dump(all_data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        log(f"  💾 已保存 Cookies")

    def load_cookies(self) -> bool:
        if not os.path.exists(COOKIES_FILE):
            return False
        try:
            with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                all_data = json.load(f)
            cookies = all_data.get(self.username, {})
            if not cookies:
                return False
            for name, val in cookies.items():
                if name in ("rain-session", "dev-code", "HMACCOUNT", "X-CSRF-Token"):
                    self.s.cookies.set(name, val, domain=".rainyun.com")
            self.dev_code      = cookies.get("dev_code", cookies.get("dev-code", ""))
            self.rain_session  = cookies.get("rain-session", "")
            self.csrf_token    = cookies.get("csrf_token", "")
            log(f"  🔑 已加载 Cookies")
            return True
        except Exception as e:
            log(f"  ⚠️ 加载 Cookies 失败: {e}")
            return False


# ============================================================
# 签到主流程
# ============================================================

class RainyunBrowser:
    """通过官网正常登录、进入积分页并领取固定 500 积分。"""

    PAGE_STATE = r"""(() => {
        const visible = el => !!el && el.getClientRects().length > 0 &&
            getComputedStyle(el).visibility !== 'hidden' && !el.closest('[aria-hidden="true"]');
        const buttons = Array.from(document.querySelectorAll('[role=button],button,a')).filter(visible);
        const daily = buttons.filter(e => e.innerText.includes('每日签到'))
            .sort((a,b) => a.innerText.length - b.innerText.length)[0];
        const dailyText = daily?.innerText.replace(/\s+/g, ' ').trim() || '';
        const point = buttons.find(e => e.tagName === 'BUTTON' && /^500\s*积分/.test(e.innerText.trim()));
        const host = Array.from(document.querySelectorAll('cap-widget')).find(visible);
        const root = host?.shadowRoot;
        const trigger = root?.querySelector('.captcha-trigger,[role=button]');
        const box = root?.querySelector('.captcha');
        const rect = trigger?.getBoundingClientRect();
        const cap = host ? {status: box?.getAttribute('data-state') || 'idle',
            label: root?.querySelector('.label.active')?.textContent?.trim() || '',
            ready: !!trigger && !trigger.hasAttribute('disabled') && !!rect?.width && !!rect?.height,
            x: rect ? rect.x + rect.width/2 : 0, y: rect ? rect.y + rect.height/2 : 0} : null;
        const notice = Array.from(document.querySelectorAll('.toast-body,.toastification-content,.swal2-html-container,[role=alert]'))
            .filter(visible).map(e => e.innerText.trim()).filter(t => /失败|错误|取消|超时|Blocked/i.test(t)).join('; ').slice(0,200);
        const login = Array.from(document.querySelectorAll('input[type=password]')).some(visible);
        const authenticated = !!daily || (document.body?.innerText || '').includes('欢迎你');
        let state = 'loading';
        if (host) state = 'cap';
        else if (login) state = 'login';
        else if (daily && /已完成|已签到|已领取|明日再来/.test(dailyText)) state = 'done';
        else if (point) state = 'reward';
        else if (daily && /去签到|领取奖励|去完成/.test(dailyText)) state = 'task';
        else if (authenticated) state = 'authenticated';
        return {state,path:location.pathname,daily:dailyText,cap,notice};
    })()"""

    def __init__(self, sess):
        self.sess = sess
        self.proc = None
        self.ws = None
        self.profile = None
        self.seq = 0
        self.browser_error = ""
        self.last_failure = ""
        self.submit_ok = False
        self._requests = {}
        self._responses = []

    def __enter__(self):
        import shutil
        import subprocess
        import tempfile
        import websocket

        chrome = next((shutil.which(n) for n in
                       ("chromium", "chromium-browser", "google-chrome", "chrome")
                       if shutil.which(n)), None)
        if not chrome:
            raise RuntimeError("新版 Cap 验证需要 Chromium，请先安装 chromium")
        self.profile = tempfile.TemporaryDirectory(prefix="rainyun-cap-")
        try:
            self.proc = subprocess.Popen([
                chrome, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                "--user-data-dir=" + self.profile.name, "--window-size=1280,960", "about:blank",
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            active = Path(self.profile.name) / "DevToolsActivePort"
            deadline = time.monotonic() + 20
            while not active.exists():
                if self.proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Chromium 启动失败")
                time.sleep(0.2)
            port = int(active.read_text().splitlines()[0])
            local = requests.Session()
            local.trust_env = False
            try:
                pages = local.get(f"http://127.0.0.1:{port}/json/list", timeout=5).json()
            finally:
                local.close()
            page = next(p for p in pages if p.get("type") == "page")
            self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=20,
                suppress_origin=True, http_no_proxy=["localhost", "127.0.0.1"])
            self.call("Network.enable")
            ua = self.call("Browser.getVersion")["userAgent"].replace("HeadlessChrome/", "Chrome/")
            self.call("Network.setUserAgentOverride", {"userAgent": ua})
            self.sess.s.headers["User-Agent"] = ua
            self.call("Runtime.enable")
            cookies = [{"name": c.name, "value": c.value, "domain": c.domain or ".rainyun.com",
                        "path": c.path or "/", "secure": c.secure} for c in self.sess.s.cookies
                       if (c.domain or "").lstrip(".") in ("rainyun.com", "api.v2.rainyun.com", "app.rainyun.com")]
            if cookies:
                self.call("Network.setCookies", {"cookies": cookies})
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def _event(self, message):
        from urllib.parse import urlsplit
        method, event = message.get("method"), message.get("params", {})
        if method == "Network.requestWillBeSent":
            request = event.get("request", {})
            url = urlsplit(request.get("url", ""))
            kind = ""
            if url.hostname == "cap.rainyun.cn" and url.path.endswith(("/challenge", "/redeem")):
                kind = "Cap " + url.path.rsplit("/", 1)[-1]
            elif url.hostname == "api.v2.rainyun.com" and request.get("method") == "POST":
                if url.path.rstrip("/") in ("/user/reward/tasks", "/user/login"):
                    kind = "签到" if "reward" in url.path else "登录"
            if kind:
                self._requests[event["requestId"]] = {"kind": kind}
        elif method == "Network.responseReceived" and event.get("requestId") in self._requests:
            self._requests[event["requestId"]]["http"] = event.get("response", {}).get("status")
        elif method == "Network.loadingFinished" and event.get("requestId") in self._requests:
            self._responses.append(event["requestId"])
        elif method == "Network.loadingFailed" and event.get("requestId") in self._requests:
            request = self._requests.pop(event["requestId"])
            self.last_failure = request["kind"] + "网络失败: " + str(event.get("errorText", ""))[:100]
        elif method == "Runtime.consoleAPICalled" and event.get("type") == "error":
            values = [str(a.get("value", "")) for a in event.get("args", [])]
            if values and any("cap" in v.lower() for v in values):
                self.browser_error = "Cap: " + values[-1][:160]

    def call(self, method, params=None):
        self.seq += 1
        request_id = self.seq
        self.ws.send(json.dumps({"id": request_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            message = json.loads(self.ws.recv())
            self._event(message)
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError("浏览器命令失败: " + method)
                return message.get("result", {})
        raise TimeoutError("浏览器命令超时: " + method)

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if result.get("exceptionDetails"):
            raise RuntimeError("官网页面操作失败")
        return result.get("result", {}).get("value")

    def _read_responses(self):
        # 只保留错误码/错误信息，不记录请求体、Cookie 或 Cap token。
        for request_id in self._responses[:]:
            self._responses.remove(request_id)
            request = self._requests.pop(request_id, None)
            if request is None:
                continue
            try:
                body = self.call("Network.getResponseBody", {"requestId": request_id})
                text = body.get("body", "")
                if body.get("base64Encoded"):
                    import base64
                    text = base64.b64decode(text).decode("utf-8")
                result = json.loads(text)
            except Exception:
                if request.get("http", 0) >= 400:
                    self.last_failure = f"{request['kind']} HTTP {request['http']}"
                continue
            if not isinstance(result, dict):
                continue
            if request["kind"] == "签到" and result.get("code") == 200:
                self.submit_ok = True
            elif result.get("code") not in (None, 200) or result.get("success") is False or result.get("error"):
                msg = str(result.get("message") or result.get("error") or "请求失败")[:150]
                self.last_failure = f"{request['kind']} HTTP {request.get('http')} code={result.get('code')}: {msg}"

    def sync_cookies(self, save=True):
        cookies = self.call("Network.getCookies", {"urls": [APP_URL, API_BASE]})["cookies"]
        self.sess.s.cookies.clear()
        for c in cookies:
            self.sess.s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c.get("path", "/"))
            if c["name"] == "X-CSRF-Token":
                self.sess.csrf_token = c["value"]
                self.sess.s.headers["X-CSRF-Token"] = c["value"]
        if save:
            self.sess.save_cookies()

    def _confirm_done(self):
        self.sync_cookies(save=False)
        result = self.sess.get("/user/reward/tasks")
        tasks = result.get("data") if isinstance(result, dict) and result.get("code") == 200 else None
        return isinstance(tasks, list) and any(isinstance(t, dict) and t.get("Name") == "每日签到"
                   and str(t.get("Status")) == "2" for t in tasks)

    def _open_rewards(self):
        clicked = self.evaluate(r"""(() => {
            const links = Array.from(document.querySelectorAll('a[href]')).filter(a => {
                const u = new URL(a.href,location.href);
                return u.origin === location.origin && u.pathname === '/account/reward/earn' &&
                    (!a.target || a.target === '_self');
            });
            links.sort((a,b) => Number(b.getClientRects().length > 0)-Number(a.getClientRects().length > 0));
            if (!links.length) return false;
            links[0].click(); return true;
        })()""")
        if not clicked:
            self.call("Page.navigate", {"url": APP_URL + "/account/reward/earn"})

    def _click_cap(self, cap):
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", {"type": kind, "x": cap["x"], "y": cap["y"],
                      "button": "left", "clickCount": 1})

    def run(self, username, password, checkin=True):
        self.call("Page.navigate", {"url": APP_URL + "/account/reward/earn"})
        started = time.monotonic()
        deadline = started + 180
        login_sent = reward_sent = modal_opened = False
        navigation_count = cap_clicks = 0
        last_navigation = last_cap_click = claimed_at = 0
        snapshot = {}
        while time.monotonic() < deadline:
            snapshot = self.evaluate(self.PAGE_STATE) or {}
            self._read_responses()
            state = snapshot.get("state", "loading")
            now = time.monotonic()
            if self.submit_ok or state == "done":
                if checkin and self._confirm_done():
                    self.sess.save_cookies()
                    return True
                if checkin:
                    raise RuntimeError("页面显示完成，但雨云接口未确认每日签到成功")
            if not checkin and state in ("authenticated", "task", "done", "reward"):
                self.sync_cookies()
                return True
            if self.browser_error:
                raise RuntimeError(self.browser_error)
            if snapshot.get("notice"):
                raise RuntimeError(snapshot["notice"])
            if state == "cap":
                cap = snapshot.get("cap") or {}
                if cap.get("status") == "error":
                    raise RuntimeError("官网 Cap 验证失败: " + cap.get("label", "未知错误"))
                if cap.get("ready") and cap.get("status") not in ("verifying", "done") and now-last_cap_click > 10:
                    if cap_clicks >= 2:
                        raise RuntimeError("Cap 验证按钮点击后未进入验证阶段")
                    self._click_cap(cap)
                    cap_clicks += 1
                    last_cap_click = now
                    log("  🧩 已点击官网 Cap 验证按钮，等待验证结果")
            elif state == "login" and not login_sent:
                login_sent = bool(self.evaluate(r"""(() => {
                    const credentials = LOGIN_VALUES;
                    const user = document.querySelector('input#field,input[name=login-field]');
                    const pass = document.querySelector('input[type=password]');
                    const button = Array.from(document.querySelectorAll('button')).find(e =>
                        e.getClientRects().length && !e.disabled && e.innerText.replace(/\s/g,'') === '登录');
                    if (!user || !pass || !button) return false;
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
                    for (const [el,value] of [[user,credentials[0]],[pass,credentials[1]]]) {
                        setter.call(el,value); el.dispatchEvent(new Event('input',{bubbles:true}));
                    }
                    button.click(); return true;
                })()""".replace("LOGIN_VALUES", json.dumps([username, password]))))
            elif state == "authenticated" and checkin and now-last_navigation > 4:
                if navigation_count >= 3:
                    raise RuntimeError("登录后仍停留总览页，无法进入积分页")
                self._open_rewards()
                navigation_count += 1
                last_navigation = now
                log("  🧭 已登录，正在通过站内菜单进入积分页")
            elif state == "task" and not modal_opened:
                modal_opened = bool(self.evaluate(r"""(() => {
                    const el = Array.from(document.querySelectorAll('[role=button],button,a')).find(e =>
                        e.getClientRects().length && !e.closest('[aria-hidden="true"]') &&
                        e.innerText.includes('每日签到') && /去签到|领取奖励|去完成/.test(e.innerText));
                    if (!el) return false; el.click(); return true;
                })()"""))
            elif state == "reward" and not reward_sent:
                reward_sent = bool(self.evaluate(r"""(() => {
                    const el = Array.from(document.querySelectorAll('button')).find(e =>
                        e.getClientRects().length && !e.closest('[aria-hidden="true"]') &&
                        /^500\s*积分/.test(e.innerText.trim()) && !e.disabled);
                    if (!el) return false; el.click(); return true;
                })()"""))
                if reward_sent:
                    claimed_at = now
                    log("  🌐 已选择固定 500 积分，等待官网验证")
            elif reward_sent and state in ("task", "reward") and now-claimed_at > 20:
                raise RuntimeError(self.last_failure or "选择 500 积分后，官网未进入验证或完成阶段")
            elif state == "loading" and now-started > 45:
                raise TimeoutError("官网页面加载超时")
            time.sleep(0.5)
        cap = snapshot.get("cap") or {}
        detail = self.last_failure or f"页面={snapshot.get('path')} 阶段={snapshot.get('state')} Cap={cap.get('status','无')}"
        raise TimeoutError("官网登录/签到超时: " + detail)

    def __exit__(self, *args):
        if self.ws:
            try:
                # 先请求整个浏览器正常退出，等待子进程停止写入个人资料目录。
                self.ws.settimeout(2)
                self.call("Browser.close")
            except Exception:
                pass
            try:
                self.ws.close()
            except Exception:
                pass
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=5)
                except Exception:
                    try:
                        self.proc.kill()
                        self.proc.wait(timeout=5)
                    except Exception:
                        pass
        if self.profile:
            for attempt in range(5):
                try:
                    self.profile.cleanup()
                    break
                except OSError:
                    if attempt == 4:
                        log("  ⚠️ 浏览器临时目录清理未完成，不影响业务状态判定")
                    else:
                        time.sleep(0.2 * (attempt + 1))

class RainyunSigner:
    def __init__(self, username: str, password: str):
        self.username = username
        self.password = password
        self.sess     = Session(username=username)
        self.logged_in = False
        self.last_error = ""

    # ---------- 登录 ----------

    def login(self) -> bool:
        log("\n" + "=" * 50)
        log("🔐 登录雨云")
        log("=" * 50)

        # 尝试使用已有 cookies
        if self.sess.load_cookies():
            info = self.sess.get("/user/")
            if info and info.get("code") == 200:
                log("  ✅ 使用缓存会话登录成功")
                self.logged_in = True
                return True

        # 执行登录
        payload = {"field": self.username, "password": self.password}
        result = self.sess.post("/user/login", data=payload)
        if not result:
            log("  ❌ 登录请求失败")
            return False

        code = result.get("code")
        if code == 200:
            log("  ✅ 登录成功！")
            self.sess.save_cookies()
            self.logged_in = True
            return True
        elif code in (10001, 10004):
            log("  🌐 登录需要 Cap 验证，使用官网登录流程")
            try:
                with RainyunBrowser(self.sess) as browser:
                    browser.run(self.username, self.password, checkin=False)
                info = self.sess.get("/user/")
                self.logged_in = bool(info and info.get("code") == 200)
                return self.logged_in
            except Exception as e:
                log(f"  ❌ 官网登录失败: {type(e).__name__}: {e}")
                return False
        else:
            log(f"  ❌ 登录失败: {result.get('message', '未知错误')}")
            return False

    # ---------- CSRF Token ----------

    def fetch_csrf(self) -> bool:
        """获取 CSRF token 并更新请求头"""
        try:
            result = self.sess.get("/user/csrf")
            if result and result.get("code") == 200:
                token = result.get("data", "")
                if token:
                    self.sess.csrf_token = token
                    self.sess.s.headers["X-CSRF-Token"] = token
                    log(f"  🔑 CSRF Token 已获取")
                    return True
            log("  ⚠️ CSRF Token 获取失败或为空")
            return False
        except Exception as e:
            log(f"  ⚠️ CSRF 请求异常: {e}")
            return False

    # ---------- 签到状态 ----------

    def check_sign_status(self) -> bool:
        """检查今日签到状态"""
        log("\n📊 检查签到状态...")
        result = self.sess.get("/user/reward/tasks")
        if not isinstance(result, dict) or result.get("code") != 200 or not isinstance(result.get("data"), list):
            log("  ❌ 签到状态查询失败")
            return False

        tasks = result["data"]
        for task in tasks:
            if task.get("Name") == "每日签到" and str(task.get("Status")) == "2":
                log("  ✅ 今日已签到")
                return True

        log("  📌 今日未签到")
        return False

    # ---------- 积分查询 ----------

    def get_points(self) -> int:
        """获取当前积分"""
        result = self.sess.get("/user/")
        if result and result.get("code") == 200:
            points = result.get("data", {}).get("Points", 0)
            log(f"  💰 当前积分: {points}（约 ¥{points/2000:.2f}）")
            return points
        return 0

    # ---------- 自动提现 ----------

    def withdraw(self) -> Tuple[bool, int]:
        """按 WITHDRAW_POINTS 配置自动提现
        接口: POST /user/reward/withdraw  body: {"points": 60000, "target": "alipay"}
        返回: (是否成功, 实际提现积分数)
        """
        log("\n" + "=" * 50)
        log("💸 检查提现条件")
        log("=" * 50)

        points = self.get_points()

        # 解析提现配置
        cfg = str(WITHDRAW_POINTS).strip().lower()
        if cfg == "all":
            # 提现全部：需达到最低提现门槛
            if points < WITHDRAW_MIN_POINTS:
                log(f"  📌 当前积分 {points} 未达到最低提现门槛 {WITHDRAW_MIN_POINTS}，跳过提现")
                return False, 0
            amount = points
        else:
            try:
                amount = int(cfg)
            except ValueError:
                log(f"  ❌ WITHDRAW_POINTS 配置无效: {WITHDRAW_POINTS}（应为数字或 all）")
                return False, 0
            if amount <= 0:
                log(f"  ❌ WITHDRAW_POINTS 配置无效: {WITHDRAW_POINTS}（必须大于 0）")
                return False, 0
            if points < amount:
                log(f"  📌 当前积分 {points} 未达到提现积分 {amount}，跳过提现")
                return False, 0

        # 提现前刷新 CSRF Token
        if not self.fetch_csrf():
            log("  ⚠️ CSRF Token 获取失败，继续尝试提现...")

        log(f"  💰 当前积分 {points}，申请提现 {amount} 积分到 {WITHDRAW_TARGET}")
        result = self.sess.post(
            "/user/reward/withdraw",
            data={"points": amount, "target": WITHDRAW_TARGET},
            extra_headers={"X-CSRF-Token": self.sess.csrf_token},
        )

        if not result:
            log("  ❌ 提现请求失败")
            return False, 0

        code = result.get("code")
        log(f"  📮 提现响应: {json.dumps(result, ensure_ascii=False)}")

        if code == 200:
            log(f"  ✅ 提现成功！已申请 {amount} 积分提现到 {WITHDRAW_TARGET}")
            # 提现后查询最新积分
            self.get_points()
            return True, amount

        log(f"  ❌ 提现失败: {result.get('message', '未知错误')}")
        return False, 0

    # ---------- 执行签到 ----------

    def sign_in(self) -> bool:
        """固定领取 500 积分，需要 Cap 时由官网完成验证。"""
        ok, msg = self.do_checkin()
        if ok:
            return True
        if "验证码" in msg or "captcha" in msg.lower():
            return self.sign_in_with_captcha()
        log(f"  ❌ 签到失败: {msg}")
        return False

    # ---------- 自动过验证码并签到 ----------

    def sign_in_with_captcha(self) -> bool:
        """通过官网新版 Cap 验证领取固定 500 积分。"""
        log("\n📅 官网 Cap 签到（固定 500 积分）")
        try:
            with RainyunBrowser(self.sess) as browser:
                browser.run(self.username, self.password, checkin=True)
            # 以业务接口的每日任务状态复核，避免仅按页面点击判断成功。
            if self.check_sign_status():
                log("  ✅ 官网 Cap 签到完成，任务状态已核实")
                return True
            self.last_error = "官网流程结束，但任务接口未确认签到完成"
            log(f"  ❌ {self.last_error}")
        except Exception as e:
            # 页面响应丢失或退出清理异常时，以平台实际任务状态为准。
            if self.check_sign_status():
                self.last_error = ""
                log("  ✅ 页面流程出现异常，但任务接口已确认签到成功")
                return True
            self.last_error = f"官网 Cap 签到失败: {type(e).__name__}: {e}"
            log(f"  ❌ {self.last_error}")
        return False

    # ---------- 入口 ----------

    def do_checkin(self) -> Tuple[bool, str]:
        """提交新版固定积分奖励；需要 Cap 时交给官网流程。返回 (是否成功, 消息)"""
        if not self.fetch_csrf():
            log("  ⚠️ CSRF Token 获取失败，继续尝试...")

        payload = {
            "task_name": "每日签到",
            "reward": "point",
        }
        # 直接用 session 发请求（不走 raise_for_status，保留 400 响应体）
        try:
            resp = self.sess.s.post(
                API_BASE + "/user/reward/tasks",
                json=payload,
                timeout=20,
            )
            result = resp.json()
        except Exception as e:
            log(f"  ❌ 签到请求异常: {e}")
            return False, "签到请求失败"

        code = result.get("code")
        msg = result.get("message", "")
        log(f"  📮 签到响应: code={code}, msg={msg}")

        if code == 200:
            return True, "签到成功"
        elif code == 10004:
            return False, "需要验证码"
        elif code == 30002:
            return False, "登录已失效"
        else:
            return False, msg or str(result)

    def run(self) -> Dict:
        """完整入口：先执行签到流程，登录成功后再检查是否满足自动提现条件"""
        result = self._run_sign_flow()

        # 登录成功后检查提现（提现与签到状态无关，仅看总积分）
        if result["login_ok"]:
            ok, amount = self.withdraw()
            result["withdraw_ok"] = ok
            result["withdraw_amount"] = amount
            if ok:
                result["points"] = self.get_points()

        return result

    def _run_sign_flow(self) -> Dict:
        """执行完整签到流程：先直接签到，需要验证码时再自动求解"""
        result = {
            "username": self.username,
            "login_ok": False,
            "sign_ok":  False,
            "points":   0,
            "withdraw_ok": False,
            "error":    "",
        }

        # 1. 登录
        if not self.login():
            result["error"] = "登录失败"
            return result
        result["login_ok"] = True

        time.sleep(random.uniform(1, 3))

        # 2. 签到前积分
        points_before = self.get_points()
        result["points"] = points_before

        # 3. 检查是否已签到
        if self.check_sign_status():
            result["sign_ok"] = True
            result["points"] = points_before
            log("\n✅ 今日已签到，无需重复操作")
            return result

        # 4. 先直接尝试签到（不带验证码）
        log("\n" + "=" * 50)
        log("📅 执行签到")
        log("=" * 50)

        time.sleep(random.uniform(1, 3))
        ok, msg = self.do_checkin()

        if ok:
            log("  ✅ 签到成功！")
            result["sign_ok"] = True
            result["points"] = self.get_points()
            log("\n" + "=" * 50)
            log("✅ 签到流程完成！")
            log("=" * 50)
            return result

        # 5. 需要验证码时，走自动验证码求解流程
        if "验证码" in msg or "captcha" in msg.lower():
            log("  🔄 需要 Cap 验证，启动官网流程...")
            if self.sign_in_with_captcha():
                result["sign_ok"] = True
                result["points"] = self.get_points()
                log("\n" + "=" * 50)
                log("✅ 签到流程完成！")
                log("=" * 50)
                return result
            else:
                result["error"] = self.last_error or "官网 Cap 验证失败，签到未完成"
                result["points"] = self.get_points()
                return result

        # 6. 其他错误
        result["error"] = f"签到失败: {msg}"
        result["points"] = self.get_points()
        return result


# ============================================================
# 入口
# ============================================================

def main():
    import argparse
    parser = argparse.ArgumentParser(description="雨云自动签到脚本（支持多账号）")
    parser.add_argument("-u", "--username", help="登录账号（单账号模式）")
    parser.add_argument("-p", "--password", help="登录密码（单账号模式）")
    parser.add_argument("--config", help="配置文件路径（JSON）")
    parser.add_argument("--status", action="store_true", help="仅查询签到状态")
    parser.add_argument("--cookies", action="store_true", help="仅测试 cookies")
    args = parser.parse_args()

    # 确定账号列表: [(备注名, 用户名, 密码), ...]
    account_list = []
    if args.username and args.password:
        # 命令行指定单账号
        account_list = [(args.username, args.username, args.password)]
    elif os.environ.get("RAINYUN"):
        # 推荐格式：RAINYUN=账号#密码@账号#密码（单账户不需要 @）
        try:
            account_list = parse_rainyun_accounts(os.environ["RAINYUN"])
        except ValueError as e:
            print(f"环境变量配置错误：{e}")
            sys.exit(1)
    elif args.config or os.environ.get("RAINYUN_CONFIG"):
        # 配置文件
        config_path = args.config or os.environ.get("RAINYUN_CONFIG")
        if config_path and os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if "accounts" in cfg:
                for a in cfg["accounts"]:
                    account_list.append((a.get("name", a["username"]), a["username"], a["password"]))
            elif "username" in cfg:
                account_list.append((cfg.get("name", cfg["username"]), cfg["username"], cfg["password"]))
    elif os.environ.get("RAINYUN_USER") and os.environ.get("RAINYUN_PASS"):
        # 环境变量
        account_list = [(os.environ["RAINYUN_USER"], os.environ["RAINYUN_USER"], os.environ["RAINYUN_PASS"])]
    else:
        # 使用脚本内置 ACCOUNTS
        account_list = list(ACCOUNTS)

    # 示例模板不能作为真实账号执行，否则会产生误导性的 API 请求和结果。
    account_list = [
        item for item in account_list
        if not (
            str(item[1]).startswith("用户名")
            or "密码" in str(item[2])
            or str(item[1]).strip().lower() in {"username", "your_username"}
            or str(item[2]).strip().lower() in {"password", "your_password"}
        )
    ]

    if not account_list:
        print("未配置有效账号！请设置 RAINYUN=账号#密码（多账户用 @ 分隔），或使用兼容配置 RAINYUN_USER/RAINYUN_PASS")
        sys.exit(1)

    print(f"\n{'='*50}")
    print(f"雨云签到 - 共 {len(account_list)} 个账号")
    print(f"{'='*50}")

    all_results = []
    status_failed = False
    cookies_failed = False
    for idx, (name, username, password) in enumerate(account_list, 1):
        print(f"\n{'─'*40}")
        print(f"[{idx}/{len(account_list)}] {name} ({username})")
        print(f"{'─'*40}")

        if idx > 1:
            delay = random.uniform(15, 25)
            print(f"账号间延迟 {delay:.1f}s...")
            time.sleep(delay)

        signer = RainyunSigner(username, password)

        if args.status:
            if not signer.login():
                status_failed = True
                continue
            signer.check_sign_status()
            signer.get_points()
        elif args.cookies:
            if signer.sess.load_cookies():
                info = signer.sess.get("/user/")
                if info and info.get("code") == 200:
                    print("✅ Cookies 有效")
                    signer.get_points()
                else:
                    print("❌ Cookies 已失效，请重新登录")
                    cookies_failed = True
            else:
                print("❌ 未找到 Cookies 文件，请先运行签到")
                cookies_failed = True
        else:
            result = signer.run()
            result["name"] = name
            all_results.append(result)
            print(f"\n  {name} ({result['username']})")
            print(f"  登录: {'✅' if result['login_ok'] else '❌'}")
            print(f"  签到: {'✅' if result['sign_ok']  else '❌'}")
            print(f"  积分: {result['points']}")
            if result.get('withdraw_ok'):
                print(f"  提现: ✅ 已申请 {result.get('withdraw_amount', 0)} 积分提现到 {WITHDRAW_TARGET}")
            if result['error']:
                print(f"  错误: {result['error']}")

    # 汇总
    if all_results:
        print(f"\n{'='*50}")
        print("签到汇总")
        print(f"{'='*50}")
        for r in all_results:
            status = "✅" if r["sign_ok"] else "❌"
            withdraw_flag = "💸已提现" if r.get("withdraw_ok") else ""
            print(f"  {status} {r['name']}  积分:{r['points']} {withdraw_flag}  {r.get('error','')}")
        print(f"{'='*50}")

        notification_lines = []
        for r in all_results:
            login_text = "成功" if r["login_ok"] else "失败"
            sign_text = "成功/已签" if r["sign_ok"] else "失败"
            line = f"{r['name']}｜登录：{login_text}｜签到：{sign_text}｜积分：{r['points']}"
            if r.get("withdraw_ok"):
                line += f"｜提现：{r.get('withdraw_amount', 0)} 积分"
            elif r.get("error"):
                line += f"｜错误：{r['error']}"
            notification_lines.append(line)
        success_count = sum(1 for r in all_results if r["login_ok"] and r["sign_ok"])
        notification_lines.append(f"汇总：成功 {success_count} / 总计 {len(all_results)}")
        send_qinglong_notification("雨云自动签到", "\n".join(notification_lines))

    if status_failed or cookies_failed or any(not r["login_ok"] or not r["sign_ok"] for r in all_results):
        sys.exit(1)


if __name__ == "__main__":
    main()
