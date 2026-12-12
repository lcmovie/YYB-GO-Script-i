#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 雨云自动签到
# cron: 44 8,21 * * *
# 
# 版本号26.12.12
#
# 环境变量名称：RAINYUN
# 单账户填写：账号#密码[#代理]，方括号表示可选，无需输入。
# 多账户填写：账号1#密码1@账号2#密码2[#代理]，方括号表示可选，无需输入。
# 第三段省略或留空时，该账号走本机出口。填写后，仅该账号的雨云 API 和 Cap 验证走代理。
# 
# 代理支持 IP:端口、HTTP、HTTPS、SOCKS5、SOCKS5H 和星空代理提取链接。
# 星空代理地址：https://www.xkdaili.com/?ic=6sfqesfs
#
# 带认证的代理 URL 示例：socks5://代理用户:代理密码@proxy.example.com:1080
# 代理凭据或提取链接只填在青龙环境变量中；请勿将真实凭据写入脚本或提交到仓库。
# 
# 新版签到固定领取 500 积分（reward=point），不参与抽奖。
# 新版 Cap(format=2) 人机验证：hashwx PoW + 动态 instrumentation 探针。
# 探针会检测 headless/CDP/UA-platform 矛盾等自动化特征 → automated_browser。
# 解法：Xvfb 提供虚拟显示跑「有头」Chromium，指纹天然一致；本地 HTTPS+host-resolver
#       映射 app.rainyun.com 绕过 CORS，内联 JS 调 <cap-widget>.solve() 取 cap_token。
# 依赖：requests；系统 chromium + xvfb（Alpine: apk add chromium xvfb）。
# 注：不再使用 websocket-client/CDP。

"""
雨云(Rainyun)自动签到脚本
依赖：requests；系统 Chromium + Xvfb
"""

from __future__ import annotations

import os
import sys
import json
import base64
import hashlib
import ipaddress
import re
import time
import random
import ssl
import shutil
import socket
import subprocess
import tempfile
import threading
import http.server
import socketserver
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime
from typing import List, Tuple, Dict
from pathlib import Path

# ---- 自愈：确保 Cap 求解所需运行环境（Alpine、仅青龙内）----
# Cap 求解依赖：chromium + xvfb + openssl（生成自签证书）。缺失时尝试 apk 安装。
def _ensure_deps():
    try:
        import shutil as _sh
        need = []
        for b in ("chromium", "xvfb-run", "openssl"):
            if not _sh.which(b):
                need.append(b)
        if not need:
            return
        pkgs = []
        if "chromium" in need:
            pkgs.append("chromium")
        if "xvfb-run" in need:
            pkgs += ["xvfb", "xvfb-run"]
        if "openssl" in need:
            pkgs.append("openssl")
        print(f"[deps] 缺少 {need}，尝试 apk 安装 {pkgs} ...", flush=True)
        subprocess.run(["apk", "add", "--no-cache"] + pkgs,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    except Exception as e:
        print(f"[deps] 依赖自检跳过（{type(e).__name__}: {e}）", flush=True)

try:
    _ensure_deps()
except Exception:
    pass

# Windows 终端 UTF-8 输出（避免 emoji 打印报错）
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import requests

# ============================================================
# 配置常量
# ============================================================

API_BASE      = "https://api.v2.rainyun.com"
APP_URL       = "https://app.rainyun.com"

# ====== 青龙面板账号配置 ======
# 环境变量 RAINYUN 的单账号格式：账号#密码[#代理]，方括号表示可选，无需输入。
# 多账号用 @ 分隔。示例：RAINYUN=账号1#密码1@账号2#密码2#http://proxy.example.com:8080
# 第三段省略或留空时，该账号走本机出口。填写后，仅该账号的雨云 API 和 Cap 验证走代理。
# 代理支持 IP:端口、HTTP、HTTPS、SOCKS5、SOCKS5H 和星空代理提取链接。
# 带认证的代理 URL 示例：socks5://代理用户:代理密码@proxy.example.com:1080
# 代理凭据或提取链接只填在青龙环境变量中；请勿将真实凭据写入脚本或提交到仓库。
# 内置 ACCOUNTS 保留三元组格式：[(备注名, 用户名, 密码), ...]。
ACCOUNTS = [
    ("账号1", "用户名1", "用户名1密码"),
    ("账号2", "用户名2", "用户名2密码"),
]


def parse_rainyun_accounts(raw: str) -> List[Tuple[str, str, str, str]]:
    """解析 RAINYUN=账号#密码[#代理]，用 @ 分隔多个账号。"""
    accounts = []
    for entry in re.split(r"@(?=[^@#]+#)|@+$", (raw or "").strip()):
        entry = entry.strip().lstrip("@")
        if not entry:
            continue
        username, sep, rest = entry.partition("#")
        password, _, proxy = rest.partition("#")
        if not sep or not username.strip() or not password.strip() or "@" in password:
            raise ValueError(f"RAINYUN 第 {len(accounts) + 1} 个账户格式错误")
        accounts.append((f"账号{len(accounts) + 1}", username.strip(), password.strip(), proxy.strip()))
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
        print(f"青龙通知：发送失败（{type(e).__name__}）", flush=True)
        return False


# ============================================================
# HTTP 会话
# ============================================================

def resolve_proxy(value: str) -> str:
    if "://" not in value:
        value = "http://" + value
    try:
        url = urllib.parse.urlsplit(value)
        if (url.scheme not in {"http", "https", "socks5", "socks5h"}
                or not url.hostname or url.fragment):
            raise ValueError()
        api = url.hostname in {"api1.xkdaili.com", "api2.xkdaili.com", "www.xkdaili.com"} and url.path.lower() == "/tools/xapi.ashx"
        if not api:
            if url.port and url.path in {"", "/"} and not url.query:
                return value
            raise ValueError()
    except ValueError:
        raise ValueError("代理格式无效，请填写代理 URL 或 IP:端口") from None
    api_url = urllib.parse.urlunsplit(("https", "www.xkdaili.com", url.path, url.query, ""))
    try:
        response = requests.get(api_url, timeout=15, allow_redirects=False)
        response.raise_for_status()
        if response.is_redirect:
            raise requests.RequestException("Unexpected proxy API redirect")
    except requests.RequestException as exc:
        raise RuntimeError(f"星空代理提取失败（{type(exc).__name__}）") from None
    address, sep, port = response.text.strip().partition(":")
    try:
        ip = ipaddress.IPv4Address(address)
        if not sep or not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise ValueError()
    except ValueError:
        raise RuntimeError("星空代理未返回有效的 IP:端口") from None
    return f"http://{ip}:{int(port)}"


class Session:
    def __init__(self, username: str = "", proxy: str = ""):
        self.proxy_url = resolve_proxy(proxy) if proxy else None
        self.s = requests.Session()
        self.s.trust_env = False
        if self.proxy_url:
            self.s.proxies.update(http=self.proxy_url, https=self.proxy_url)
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
            log(f"  ❌ POST {path} 失败: {type(e).__name__}")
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
            log(f"  ❌ GET {path} 失败: {type(e).__name__}")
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
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=SCRIPT_DIR, delete=False,
            ) as f:
                temp_name = f.name
                json.dump(all_data, f, ensure_ascii=False, indent=2)
            os.replace(temp_name, COOKIES_FILE)
            log("  💾 已保存 Cookies")
        except OSError as exc:
            log(f"  ⚠️ Cookies 保存失败: {type(exc).__name__}")
        finally:
            if temp_name:
                Path(temp_name).unlink(missing_ok=True)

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

class CapSolver:
    """新版 Cap(format=2) 人机验证求解器（容器内 Xvfb 有头 Chromium）。

    原理：headless Chromium 的 UA 含 HeadlessChrome、outerWidth=0、UA 与 platform/brands
    自相矛盾，会被 Cap 的动态 instrumentation 探针判为 automated_browser。改用 Xvfb 提供
    虚拟显示，跑「有头」Chromium——UA/platform/brands/screen/窗口尺寸全部天然一致，
    探针无反检测补丁也不触发本地熔断；再由服务端对 instr 载荷评分放行。

    为绕过 Cap 端点的 CORS（仅对 https://app.rainyun.com 放行），本地起 HTTPS 服务，
    用 --host-resolver-rules 把 app.rainyun.com 映射到 127.0.0.1，页面 Origin 即官网同源；
    /cap/<sitekey>/challenge|redeem 由本地服务反代到 cap.rainyun.cn（补 UA/Origin）。
    全程不使用 CDP/远程调试，避开 navigator.webdriver 与 cdp_trap 检测。
    """

    SITEKEY = "d70bd4ba88"
    CAP_ENDPOINT = "https://cap.rainyun.cn"
    ORIGIN_HOST = "app.rainyun.com"
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 Edg/147.0.0.0")

    INDEX_HTML = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>cap</title><script src="/widget.js"></script></head><body>
<cap-widget id="cap" data-cap-api-endpoint="/cap/__SK__/" data-cap-lang="zh-cn"
  data-cap-i18n-initial-state="点击验证"></cap-widget>
<script>
(function(){
  function send(t){ if(t){ try{fetch('/tok?value='+encodeURIComponent(t));}catch(e){} } }
  var w=document.getElementById('cap');
  w.addEventListener('solve',function(e){ send(e.detail&&e.detail.token); });
  var tries=0;
  function kick(){
    tries++;
    try{ var p=w.solve(); if(p&&p.then)p.then(function(r){ if(r&&r.token)send(r.token); }).catch(function(){});}catch(e){}
    if(tries<90&&!window.__done) setTimeout(kick,1500);
  }
  setTimeout(kick,1000);
})();
</script></body></html>"""

    def __init__(self, timeout=120, proxy_url=None):
        self.timeout = timeout
        self.proxy_url = proxy_url
        self._state = {"token": None, "error": None, "done": False}
        self._workdir = tempfile.mkdtemp(prefix="capwork-")
        self._widget = None
        self._port = None

    # ---- 资源获取 ----
    def _fetch_widget(self):
        p = os.path.join(self._workdir, "widget.js")
        try:
            import urllib.request
            req = urllib.request.Request("https://unpkg.com/@cap.js/widget",
                                         headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=20).read()
            if len(data) > 5000:
                open(p, "wb").write(data)
                self._widget = data
                return
        except Exception as e:
            log(f"  ⚠️ widget.js 拉取失败: {e}")
        self._widget = None

    @staticmethod
    def _gen_cert(workdir):
        cert = os.path.join(workdir, "cert.pem")
        key = os.path.join(workdir, "key.pem")
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", key, "-out", cert, "-days", "2",
            "-subj", "/CN=" + CapSolver.ORIGIN_HOST,
            "-addext", "subjectAltName=DNS:%s,DNS:*.rainyun.com,IP:127.0.0.1" % CapSolver.ORIGIN_HOST,
        ], check=True, capture_output=True)
        return cert, key

    # ---- 本地服务 ----
    def _make_handler(self):
        state = self._state
        widget = self._widget
        proxy_url = self.proxy_url

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, body, ctype="text/html; charset=utf-8", code=200):
                if isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass

            def _proxy(self, method):
                tail = self.path[len("/cap/"):] if self.path.startswith("/cap/") else self.path.lstrip("/")
                target = CapSolver.CAP_ENDPOINT.rstrip("/") + "/" + tail
                length = int(self.headers.get("Content-Length", 0) or 0)
                body = self.rfile.read(length) if length else b""
                if method == "POST" and not body:
                    body = b"{}"
                import urllib.request
                req = urllib.request.Request(target, data=(body if method == "POST" else None), method=method)
                req.add_header("User-Agent", CapSolver.UA)
                req.add_header("Origin", "https://" + CapSolver.ORIGIN_HOST)
                req.add_header("Referer", "https://" + CapSolver.ORIGIN_HOST + "/")
                req.add_header("Accept", "application/json, text/plain, */*")
                req.add_header("Content-Type", "application/json")
                try:
                    if proxy_url:
                        with requests.Session() as session:
                            session.trust_env = False
                            response = session.request(
                                method, target, data=req.data, headers=dict(req.header_items()),
                                proxies={"http": proxy_url, "https": proxy_url},
                                timeout=25,
                            )
                            data, code = response.content, response.status_code
                    else:
                        opener = urllib.request.build_opener(
                            urllib.request.ProxyHandler({}),
                            urllib.request.HTTPSHandler(),
                        )
                        with opener.open(req, timeout=25) as resp:
                            data, code = resp.read(), resp.getcode()
                except urllib.error.HTTPError as e:
                    data = e.read(); code = e.code
                except Exception:
                    return self._send('{"error":"proxy_failed"}', "application/json", 502)
                return self._send(data, "application/json", code)

            def do_POST(self):
                if self.path.startswith("/cap/"):
                    return self._proxy("POST")
                return self._send("nf", code=404)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if u.path == "/":
                    return self._send(CapSolver.INDEX_HTML.replace("__SK__", CapSolver.SITEKEY))
                if u.path == "/widget.js":
                    if widget:
                        return self._send(widget, "application/javascript")
                    return self._send("/*x*/", "application/javascript", 404)
                if u.path == "/tok":
                    state["token"] = q.get("value", [""])[0]
                    state["done"] = True
                    return self._send("ok")
                if u.path.startswith("/cap/"):
                    return self._proxy("GET")
                return self._send("nf", code=404)

        return H

    def solve(self):
        """返回 cap_token 字符串；失败抛 RuntimeError。"""
        self._fetch_widget()
        cert, key = self._gen_cert(self._workdir)
        public_key = subprocess.run(
            ["openssl", "x509", "-in", cert, "-pubkey", "-noout"],
            check=True, capture_output=True,
        ).stdout
        spki = subprocess.run(
            ["openssl", "pkey", "-pubin", "-outform", "DER"],
            input=public_key, check=True, capture_output=True,
        ).stdout
        local_cert_pin = base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")

        # 选一个空闲端口
        import socket
        sk = socket.socket(); sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]; sk.close()
        self._port = port

        srv = CapSolver._ReuseServer(("127.0.0.1", port), self._make_handler())
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        profile = tempfile.mkdtemp(prefix="cpprof-")
        args = [
            "chromium", "--no-sandbox", "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run", "--no-default-browser-check",
            "--ignore-certificate-errors-spki-list=" + local_cert_pin,
            "--host-resolver-rules=MAP %s 127.0.0.1" % CapSolver.ORIGIN_HOST,
            "--user-data-dir=" + profile,
            "--window-size=1280,900", "--window-position=0,0",
            "--lang=zh-CN",
            "--proxy-server=direct://", "--proxy-bypass-list=*",
            "https://%s:%d/" % (CapSolver.ORIGIN_HOST, port),
        ]
        xvfb = ["xvfb-run", "-a", "-s", "-screen 0 1280x900x24"]
        proc = subprocess.Popen(xvfb + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        deadline = time.time() + self.timeout
        try:
            while time.time() < deadline:
                if self._state["done"]:
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.3)
        finally:
            try:
                proc.terminate(); proc.wait(timeout=5)
            except Exception:
                try: proc.kill()
                except Exception: pass
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                shutil.rmtree(profile, ignore_errors=True)
            except Exception:
                pass

        if self._state["token"]:
            return self._state["token"]
        raise RuntimeError("Cap 求解失败: %s" % (self._state.get("error") or "timeout"))

    class _ReuseServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True


class RainyunSigner:
    def __init__(self, username: str, password: str, proxy: str = ""):
        self.username = username
        self.password = password
        self.sess     = Session(username=username, proxy=proxy)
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
            log("  🌐 登录需要 Cap 验证，启动 Xvfb 求解 cap_token")
            try:
                cap_token = CapSolver(timeout=120, proxy_url=self.sess.proxy_url).solve()
                log("  ✅ cap_token 已获取，带 token 重试登录")
                result2 = self.sess.post("/user/login",
                                         data={"field": self.username,
                                               "password": self.password,
                                               "cap_token": cap_token})
                if result2 and result2.get("code") == 200:
                    self.sess.save_cookies()
                    self.logged_in = True
                    log("  ✅ 登录成功！")
                    return True
                log(f"  ❌ 带 cap_token 登录失败: {(result2 or {}).get('message', '未知')}")
                return False
            except Exception as e:
                log(f"  ❌ 登录 Cap 求解失败: {type(e).__name__}: {e}")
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
        log(f"  📮 提现响应状态: {code if isinstance(code, int) else '未知'}")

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
        """用 Xvfb 求 cap_token，带 token 调用签到接口，最后按任务状态复核。"""
        log("\n📅 官网 Cap 签到（固定 500 积分，Xvfb 求解）")
        try:
            cap_token = CapSolver(timeout=120, proxy_url=self.sess.proxy_url).solve()
            log("  🧩 cap_token 已获取")
        except Exception as e:
            # 求解失败前，先以任务状态为准（可能上一次已成功）
            if self.check_sign_status():
                self.last_error = ""
                log("  ✅ cap_token 求解异常，但任务接口已确认签到成功")
                return True
            self.last_error = f"Cap 求解失败: {type(e).__name__}: {e}"
            log(f"  ❌ {self.last_error}")
            return False

        ok, msg = self.do_checkin(cap_token=cap_token)
        if ok:
            log("  ✅ 带 cap_token 签到成功")
            return True

        # 接口可能已核销成功但响应异常，以任务状态复核
        if self.check_sign_status():
            log("  ✅ 接口响应异常，但任务接口已确认签到成功")
            return True
        self.last_error = f"带 cap_token 签到失败: {msg}"
        log(f"  ❌ {self.last_error}")
        return False

    # ---------- 入口 ----------

    def do_checkin(self, cap_token: str = "") -> Tuple[bool, str]:
        """提交新版权固定积分奖励；带 cap_token 时一并提交。返回 (是否成功, 消息)"""
        if not self.fetch_csrf():
            log("  ⚠️ CSRF Token 获取失败，继续尝试...")

        payload = {
            "task_name": "每日签到",
            "reward": "point",
        }
        if cap_token:
            payload["cap_token"] = cap_token
        # 直接用 session 发请求（不走 raise_for_status，保留 400 响应体）
        try:
            resp = self.sess.s.post(
                API_BASE + "/user/reward/tasks",
                json=payload,
                timeout=25,
            )
            result = resp.json()
        except Exception as e:
            log(f"  ❌ 签到请求异常: {type(e).__name__}")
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
        # 推荐格式：RAINYUN=账号#密码[#代理]@账号#密码[#代理]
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
    for idx, (name, username, password, *proxy) in enumerate(account_list, 1):
        print(f"\n{'─'*40}")
        print(f"[{idx}/{len(account_list)}] {name} ({username})")
        print(f"{'─'*40}")

        if idx > 1:
            delay = random.uniform(15, 25)
            print(f"账号间延迟 {delay:.1f}s...")
            time.sleep(delay)

        try:
            signer = RainyunSigner(username, password, proxy[0] if proxy else "")
        except (RuntimeError, ValueError) as exc:
            print(f"代理初始化失败：{exc}")
            if args.status:
                status_failed = True
            elif args.cookies:
                cookies_failed = True
            else:
                all_results.append({"name": name, "login_ok": False, "sign_ok": False, "points": 0, "error": str(exc)})
            continue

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
