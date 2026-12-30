#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 电信好运连连大转盘
# cron: 50 6 * * *
"""
2026/12/28 至 12/31，北京时间。复用 TELEFEN_AUTH，按账号串行处理。
每次 10 金豆，每账号每日最多 3 次。--query-only 仅查询，不抽奖。
依赖 requests、pycryptodome、websocket-client、系统 Chromium、Xvfb 和青龙 notify.py。
基于 lcmovie 的 dxhyll.py 适配 12 月年终福利活动。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

import requests


CST = timezone(timedelta(hours=8))
ACTIVITY_CODE = "ACTCODE2026092442AURL8B"      # URL 上的 activityCode/yxai
ACTIVITY_ID = "ACTIVITY20261229TCP6MQEP"       # 业务接口的 activityId
START_DAY = "2026-12-28"
END_DAY = "2026-12-31"
DAILY_LIMIT = 3
DRAW_COST = 10
BASE = "https://wapmas.189.cn"
LOGIN_URL = "https://fnostelecomlogin.iepose.cn/api/step1_login"
TICKET_URL = "https://appgologin.189.cn:9031/map/clientXML"
ACTIVITY_URL = (
    "https://wapmas.189.cn/mas-pub-ui/spm/newActivity/" + ACTIVITY_CODE
    + "?activityCode=" + ACTIVITY_CODE + "&yxai=" + ACTIVITY_CODE
)
TICKET_TARGET_URL = ACTIVITY_URL + "&ticket=$ticket$&isshare=0"
DES_KEY = b"1234567`90koiuyhgtfrdews"
RECORD_PATTERN = re.compile(
    r"(?P<remark>[^#\r\n]+)#(?P<phone>1[3-9]\d{9})#(?P<password>[^#\r\n]+)#"
    r"(?P<client_type>#[^#\r\n]+#[^#\r\n]+#[^#\r\n]+#)#"
    r"(?P<encoded_id>[2-9:;c-h]{16})"
)


# ---------------------------------------------------------------- 异常
class WheelError(Exception):
    pass


class BusinessError(WheelError):
    pass


class AuthenticationError(Exception):
    """Only a fixed stage/type or a short validated server code is exposed."""

    def __init__(self, stage, code):
        self.stage = stage if stage in {"配置", "加密", "登录", "取票"} else "认证"
        value = str(code)
        self.code = value if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value) else "UNKNOWN"
        super().__init__(f"{self.stage}失败 [{self.code}]")


# ---------------------------------------------------------------- 工具
def today():
    return datetime.now(CST).date().isoformat()


def clean(value, account=None):
    text = str(value or "")
    if account is not None:
        for secret in (account.phone, account.password, account.encoded_id, account.client_type):
            if secret:
                text = text.replace(secret, "[隐藏]")
    text = re.sub(r"https?://[^\s<>]+", "[链接]", text)
    text = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[手机号]", text)
    text = re.sub(r"(?i)(?:ticket|token|cookie|password|authorization)\s*[:=]\s*\S+", "[鉴权信息]", text)
    text = re.sub(r"[A-Za-z0-9_+/=-]{24,}", "[长标识]", text)
    return re.sub(r"[\x00-\x1f\x7f]", " ", text)[:180]


class Log:
    def __init__(self, account=None):
        self.account = account

    def __call__(self, message):
        label = clean(self.account.remark, self.account) if self.account else "任务"
        print(f"[{datetime.now(CST):%H:%M:%S}] [{label or '账号'}] {clean(message, self.account)}", flush=True)


def integer(value, name, maximum=10**12):
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
        raise WheelError(name + "字段不是有效非负整数")
    result = int(value)
    if result > maximum:
        raise WheelError(name + "字段超出合理范围")
    return result


def atomic_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as stream:
            os.chmod(tmp, 0o600)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


@contextmanager
def state_lock(directory):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    stream = open(root / "run.lock", "a+b")
    acquired = False
    try:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            raise WheelError("已有实例运行；本次退出，避免重复抽奖") from None
        yield root
    finally:
        if acquired:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_UN)
        stream.close()


class DailyState:
    """同日防重跑：非幂等抽奖前先落盘 pending，结果未知则停抽。"""

    def __init__(self, directory, account, day):
        self.account, self.day = account, day
        root = Path(directory)
        salt_path = root / "salt.json"
        try:
            if not salt_path.exists():
                atomic_json(salt_path, {"salt": secrets.token_hex(32)})
            salt = json.loads(salt_path.read_text("utf-8"))["salt"]
            if not re.fullmatch(r"[a-f0-9]{64}", salt):
                raise ValueError()
            key = hashlib.sha256((salt + ACTIVITY_ID + account.phone).encode()).hexdigest()
            self.path = root / (key + ".json")
            data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else None
            if data is not None:
                if (not isinstance(data, dict) or data.get("version") != 1
                        or data.get("activity_id") != ACTIVITY_ID
                        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(data.get("day", "")))
                        or not isinstance(data.get("attempts"), list)
                        or len(data["attempts"]) > DAILY_LIMIT
                        or not isinstance(data.get("halt"), str)):
                    raise ValueError()
                if any(not isinstance(a, dict) or a.get("status") not in
                       ("pending", "success", "unknown", "rejected") for a in data["attempts"]):
                    raise ValueError()
                if data["day"] > day:
                    raise WheelError("本地状态日期晚于当前日期；请核对系统时间")
            self.data = data if data and data["day"] == day else {
                "version": 1, "activity_id": ACTIVITY_ID, "day": day, "attempts": [], "halt": ""}
        except (ValueError, KeyError, TypeError, OSError):
            raise WheelError("本地状态损坏或不可读；保留原文件并停止，避免重复扣豆") from None

    @property
    def used(self):
        return len(self.data["attempts"])

    @property
    def blocked(self):
        return bool(self.data["halt"] or any(a["status"] in ("pending", "unknown")
                                            for a in self.data["attempts"]))

    def save(self):
        atomic_json(self.path, self.data)

    def reserve(self):
        if self.used >= DAILY_LIMIT or self.blocked:
            raise WheelError("当日抽奖预算耗尽或存在待核验请求")
        self.data["attempts"].append({"status": "pending"})
        self.save()  # Must durably record before the non-idempotent GET is sent.

    def finish(self, status, prize=""):
        self.data["attempts"][-1] = {"status": status, "prize": clean(prize, self.account)}
        if status != "success":
            self.data["halt"] = status
        self.save()


# ---------------------------------------------------------------- 认证（APP 登录 + 换票）
@dataclass(frozen=True)
class Account:
    remark: str = field(repr=False)
    phone: str = field(repr=False)
    password: str = field(repr=False)
    client_type: str = field(repr=False)
    encoded_id: str = field(repr=False)

    @property
    def label(self):
        value = clean(self.remark, self)
        return re.sub(r"[\r\n\x00-\x1f]", "", value)[:32] or "账户"


@dataclass(frozen=True)
class TicketCredentials:
    ticket: str = field(repr=False)
    app_login: dict = field(repr=False)
    user_agent: str = field(repr=False)
    source: str = "fresh"


def parse_accounts(text):
    """Accept newline records and QingLong '&'-joined records, not split('&')."""
    result, phones = [], set()
    for number, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        position = 0
        while position < len(line):
            match = RECORD_PATTERN.match(line, position)
            if not match:
                raise AuthenticationError("配置", f"LINE_{number}_FORMAT")
            values = match.groupdict()
            value = values["encoded_id"]
            raw = "".join(chr(ord(c) - 2) for c in value)
            if not re.fullmatch(r"[0-9a-f]{16}", raw) or encode(raw) != value:
                raise AuthenticationError("配置", f"LINE_{number}_ANDROID_ID")
            if values["phone"] in phones:
                raise AuthenticationError("配置", f"LINE_{number}_DUPLICATE")
            phones.add(values["phone"])
            result.append(Account(**values))
            position = match.end()
            while position < len(line) and line[position].isspace():
                position += 1
            if position == len(line):
                break
            if line[position] != "&":
                raise AuthenticationError("配置", f"LINE_{number}_TRAILING")
            position += 1
            while position < len(line) and line[position].isspace():
                position += 1
            if position == len(line):
                raise AuthenticationError("配置", f"LINE_{number}_EMPTY")
    if not result:
        raise AuthenticationError("配置", "TELEFEN_AUTH_MISSING")
    return result


def encode(value):
    return "".join(chr(ord(c) + 2) for c in str(value))


def des(value, decrypt=False):
    """Protocol 3DES-CBC, zero IV, PKCS7, hex wire encoding (same as dxgy)."""
    try:
        from Crypto.Cipher import DES3
        from Crypto.Util.Padding import pad, unpad
    except ImportError:
        raise AuthenticationError("加密", "PYCRYPTODOME_MISSING") from None
    cipher = DES3.new(DES_KEY, DES3.MODE_CBC, b"\0" * 8)
    return (
        unpad(cipher.decrypt(bytes.fromhex(value)), 8).decode("utf-8")
        if decrypt else cipher.encrypt(pad(value.encode("utf-8"), 8)).hex()
    )


def build_user_agent(account):
    parts = account.client_type.split("#")
    rnd = lambda n: "".join(secrets.choice("0123456789abcdef") for _ in range(n))
    b64 = lambda text: base64.b64encode(text.encode()).decode()
    return f"CtClient;{parts[1]};Android;13;{parts[3]};{b64(rnd(12))}!#!{b64(rnd(8))}"


def build_ticket_xml(account, login, now=None):
    """Keep literal '$ticket$' inside the encrypted URL, just as dxgy did."""
    doc = ET.Element("Request")
    header = ET.SubElement(doc, "HeaderInfos")
    fields = {
        "Code": "getSingle", "Timestamp": (now or datetime.now(CST)).strftime("%Y%m%d%H%M%S"),
        "BroadAccount": "", "BroadToken": "", "ClientType": account.client_type,
        "ShopId": "20002", "Source": "110003", "SourcePassword": "Sid98s",
        "Token": login["token"], "UserLoginName": encode(account.phone),
    }
    for key, value in fields.items():
        ET.SubElement(header, key).text = str(value)
    content = ET.SubElement(doc, "Content")
    ET.SubElement(content, "Attach").text = "test"
    field_data = ET.SubElement(content, "FieldData")
    ET.SubElement(field_data, "TargetId").text = des(str(login["userId"]))
    ET.SubElement(field_data, "Url").text = des(TICKET_TARGET_URL)
    return ET.tostring(doc, encoding="utf-8")


def auth_request(session, stage, method, url, **kwargs):
    """No retries, no redirect-following, default certificate verification."""
    kwargs.setdefault("timeout", (5, 35) if stage == "登录" else (5, 20))
    kwargs["allow_redirects"] = False
    try:
        response = session.request(method, url, **kwargs)
    except requests.exceptions.SSLError:
        raise AuthenticationError(stage, "TLS_CERTIFICATE") from None
    except requests.exceptions.Timeout:
        raise AuthenticationError(stage, "TIMEOUT") from None
    except requests.RequestException:
        raise AuthenticationError(stage, "NETWORK") from None
    if response.status_code != 200:
        raise AuthenticationError(stage, "HTTP_" + str(response.status_code))
    return response


def _normalize_login(value):
    if not isinstance(value, dict):
        return None
    token, user_id = value.get("token"), value.get("userId")
    if not isinstance(token, str) or not token or not user_id:
        return None
    if len(token) > 8192 or len(str(user_id)) > 256:
        return None
    return {"token": token, "userId": str(user_id)}


def exchange_ticket(account, login, user_agent, session_factory=requests.Session):
    body = build_ticket_xml(account, login)
    with session_factory() as session:
        response = auth_request(session, "取票", "POST", TICKET_URL, data=body,
            headers={"Content-Type": "application/xml;charset=UTF-8", "User-Agent": user_agent})
    try:
        if len(response.content) > 1024 * 1024:
            raise AuthenticationError("取票", "RESPONSE_TOO_LARGE")
        xml = ET.fromstring(response.content)
    except (ET.ParseError, ValueError):
        raise AuthenticationError("取票", "INVALID_XML") from None
    node = next((n for n in xml.iter() if n.tag.rsplit("}", 1)[-1].lower() == "ticket" and n.text), None)
    if node is None:
        code_node = next((n for n in xml.iter() if n.tag.rsplit("}", 1)[-1].lower() in {"resultcode", "code"} and n.text), None)
        code = code_node.text.strip() if code_node is not None else "TICKET_MISSING"
        raise AuthenticationError("取票", code)
    try:
        ticket = des(node.text.strip(), decrypt=True)
    except (ValueError, UnicodeError):
        raise AuthenticationError("取票", "INVALID_TICKET") from None
    if not ticket or len(ticket) > 8192 or re.search(r"[\s\x00-\x1f]", ticket):
        raise AuthenticationError("取票", "INVALID_TICKET")
    return ticket


def login_ticket(account, cached_login=None, user_agent=None, session_factory=requests.Session):
    """Try cached APP auth once, then at most one service-password login.

    Return credentials in memory only. The caller must validate the new activity
    session and account before any lottery action; a returned ticket alone is not
    proof of activity login. Do not print the return value's fields.
    """
    ua = user_agent or build_user_agent(account)
    cached = _normalize_login(cached_login)
    if cached:
        try:
            ticket = exchange_ticket(account, cached, ua, session_factory)
            return TicketCredentials(ticket, cached, ua, "cached")
        except AuthenticationError as exc:
            if exc.stage == "加密" or exc.code in ("TIMEOUT", "NETWORK", "TLS_CERTIFICATE") or exc.code.startswith("HTTP_"):
                raise
    # Fail missing crypto dependencies before making the one password request.
    des("dependency-check")
    with session_factory() as session:
        response = auth_request(session, "登录", "POST", LOGIN_URL, json={
            "phone": account.phone, "password": account.password, "remark": account.remark,
            "clientType": account.client_type, "androidId": account.encoded_id,
            "androidVersion": "13", "userAgent": ua,
        })
    try:
        data = response.json()
    except ValueError:
        raise AuthenticationError("登录", "INVALID_JSON") from None
    if not isinstance(data, dict) or data.get("success") is not True:
        if isinstance(data, dict) and data.get("needVerifyCode"):
            raise AuthenticationError("登录", "MANUAL_VERIFICATION")
        raise AuthenticationError("登录", data.get("resultCode") or "FAILED" if isinstance(data, dict) else "INVALID_SHAPE")
    login = _normalize_login(data)
    if not login:
        raise AuthenticationError("登录", "TOKEN_FIELDS_MISSING")
    ticket = exchange_ticket(account, login, ua, session_factory)
    return TicketCredentials(ticket, login, ua, "fresh")


class TokenCache:
    """APP 登录 token 缓存：避免每次运行都走密码登录（登录桥有频率风控）。

    token 仅缓存在 state 目录（权限600）；换票 ticket 本身一次性，不缓存。
    """

    def __init__(self, directory):
        self.path = Path(directory) / "app_tokens.json"
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
        except Exception:
            data = {}
        self.data = data

    def get(self, account):
        own = _normalize_login(self.data.get(account.phone))
        if own:
            return own
        # 同一手机号且 CK 指纹相同才读取星享会员日/光耀网龄缓存，不改写原文件。
        parents = (Path(__file__).resolve().parent,
                   Path("/ql/data/scripts/lcmovie_YYB-GO-Script-i_main/idp-script"))
        for parent in parents:
            for name in (".dx_xxhyr_12_state", ".telefen_iage_202612"):
                root = parent / name
                try:
                    salt = (root / ".salt").read_bytes()
                    if len(salt) != 32:
                        continue
                    key = hmac.new(salt, account.phone.encode(), hashlib.sha256).hexdigest()
                    entry = json.loads((root / (key + ".auth.json")).read_text("utf-8"))
                    raw = "\0".join((account.phone, account.password, account.client_type, account.encoded_id))
                    fp = hmac.new(salt, raw.encode(), hashlib.sha256).hexdigest()
                    login = _normalize_login(entry.get("app_login"))
                    if login and entry.get("fingerprint") == fp:
                        return login
                except (OSError, ValueError, AttributeError):
                    continue
        return None

    def put(self, account, login):
        if not login:
            return
        self.data[account.phone] = {"token": login["token"], "userId": login["userId"]}
        atomic_json(self.path, self.data)


def obtain_ticket(account, cache=None):
    """登录 + getSingle 换票；返回 (ticket, user_agent)。优先用缓存 token 换票。"""
    cached = cache.get(account) if cache is not None else None
    credentials = login_ticket(account, cached_login=cached)
    if credentials.source == "fresh" and cache is not None:
        cache.put(account, credentials.app_login)
    return credentials.ticket, credentials.user_agent


# ---------------------------------------------------------------- 页内 XHR 客户端
# Use the page's XMLHttpRequest, not APIRequestContext/requests: the official
# protection script wraps XHR and produces fresh per-request protection data.
XHR = r"""({path, params, ticket, activityCode, environment}) => new Promise(resolve => {
    const xhr = new XMLHttpRequest();
    const url = '/mas-pub-web' + path + '?' + new URLSearchParams(params).toString();
    xhr.open('GET', url, true);
    xhr.withCredentials = true;
    xhr.timeout = 30000;
    const headers = {Accept: 'application/json, text/plain, */*', ticket,
        id: '', kdticket: '', activityId: '', activityCode, yxai: activityCode,
        wyDataStr: '', wyopenid: '', wycorpId: '', masEnv: environment};
    if (environment === 'wap') headers.wxFlag = '0';
    const phoneModel = sessionStorage.getItem('phoneModel');
    if (phoneModel && environment !== 'wap') headers.phoneModel = phoneModel;
    for (const [key, value] of Object.entries(headers)) xhr.setRequestHeader(key, value);
    xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (_) {}
        resolve({status: xhr.status, data});
    };
    xhr.onerror = () => resolve({status: 0, data: null});
    xhr.ontimeout = () => resolve({status: 0, data: null});
    xhr.onabort = () => resolve({status: 0, data: null});
    xhr.send();
})"""


def bridge_script(phone_model):
    """电信APP Android 原生桥 CtclientJS 的桩 + 预写 phoneModel。

    真实 webview 由原生注入 CtclientJS 并写入 sessionStorage.phoneModel；
    headless 环境缺失会让 Vue 根组件 beforeCreate 直接 ReferenceError，
    #app 永不挂载。此处按 app bundle 实际调用点逐一补 no-op。
    """
    return (
        "(function(){if(window.CtclientJS)return;"
        "var m=" + json.dumps(str(phone_model or "")) + ";"
        "try{sessionStorage.setItem('phoneModel',m)}catch(e){}"
        "function n(){}"
        "window.CtclientJS={goLink:n,share:n,closeWebView:n,makecall:n,"
        "updateHomePageFloor:n,getIsImmersion:n,getStatusBarHeight:n,"
        "getPhoneInformation:function(){try{sessionStorage.setItem('phoneModel',m)}catch(e){}}};"
        "})();"
    )


class CdpConnection:
    """极简 CDP 客户端：单线程同步收发，按 id 匹配响应，事件直接丢弃。"""

    def __init__(self, url):
        try:
            import websocket  # websocket-client
        except ImportError:
            raise WheelError("缺少 websocket-client") from None
        self.ws = websocket.create_connection(url, timeout=120, suppress_origin=True)
        self._id = 0

    def send(self, method, params=None, session_id=None):
        self._id += 1
        message = {"id": self._id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        self.ws.send(json.dumps(message))
        while True:
            raw = json.loads(self.ws.recv())
            if raw.get("id") == self._id:
                if "error" in raw:
                    raise WheelError(f"CDP调用失败：{method}")
                return raw.get("result", {})

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


class ChromiumDriver:
    """在虚拟显示中启动 Chromium；全部账号共用进程，每账号独立 BrowserContext（Cookie 隔离）。"""

    def __init__(self):
        executable = os.environ.get("TELECOM_WHEEL_BROWSER", "").strip()
        if not executable:
            executable = (shutil.which("chromium") or shutil.which("chromium-browser")
                          or shutil.which("google-chrome") or "")
        if not executable:
            raise WheelError("未找到 Chromium")
        self.profile = tempfile.mkdtemp(prefix="dxhyll-chrome-")
        try:
            self.xvfb = subprocess.Popen(
                ["Xvfb", "-displayfd", "1", "-screen", "0", "1280x900x24", "-nolisten", "tcp"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"PATH": os.environ["PATH"]})
            display = ":" + str(int(self.xvfb.stdout.readline()))
        except (OSError, ValueError):
            self.close()
            raise WheelError("Xvfb 虚拟显示启动失败") from None
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        command = [executable, "--no-sandbox", "--disable-gpu",
                   "--disable-dev-shm-usage",
                   "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
                   "--mute-audio",
                   f"--remote-debugging-port={port}",
                   "--user-data-dir=" + self.profile, "about:blank"]
        try:
            self.proc = subprocess.Popen(command, env={"DISPLAY":display, **{k: v for k, v in os.environ.items()
                if k in ("HOME", "PATH", "LANG", "TZ", "TMPDIR", "LD_LIBRARY_PATH")}}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError:
            self.close()
            raise WheelError("Chromium启动失败；检查路径与权限") from None
        endpoint, lines = None, queue.Queue()

        def pump():
            for raw in iter(self.proc.stderr.readline, b""):
                lines.put(raw)

        threading.Thread(target=pump, daemon=True).start()
        deadline = time.time() + 30
        while time.time() < deadline and endpoint is None:
            try:
                text = lines.get(timeout=1).decode("utf-8", "replace")
            except queue.Empty:
                if self.proc.poll() is not None:
                    break
                continue
            match = re.search(r"ws://\S+", text)
            if match:
                endpoint = match.group(0)
        if endpoint is None:
            self.close()
            raise WheelError("Chromium 未在 30 秒内暴露调试端口；检查 chromium 是否可运行")
        try:
            self.cdp = CdpConnection(endpoint)
        except Exception:
            self.close()
            raise

    def close(self):
        if getattr(self, "cdp", None) is not None:
            self.cdp.close()
            self.cdp = None
        if getattr(self, "proc", None) is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        if getattr(self, "xvfb", None):
            self.xvfb.terminate()
            try:
                self.xvfb.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.xvfb.kill()
                self.xvfb.wait()
            self.xvfb = None
        shutil.rmtree(self.profile, ignore_errors=True)


class BrowserClient:
    def __init__(self, driver, account, ticket, user_agent):
        self.driver, self.account, self.ticket = driver, account, ticket
        self.environment = "android" if ";Android;" in user_agent else "wap"
        self.context_id = driver.cdp.send("Target.createBrowserContext").get("browserContextId")
        target = driver.cdp.send("Target.createTarget",
                                 {"url": "about:blank", "browserContextId": self.context_id})
        self.session = driver.cdp.send("Target.attachToTarget",
                                       {"targetId": target.get("targetId"), "flatten": True}).get("sessionId")
        driver.cdp.send("Network.setUserAgentOverride", {"userAgent": user_agent}, session_id=self.session)
        parts = account.client_type.split("#")
        self.model = parts[3] if len(parts) > 3 else ""
        driver.cdp.send("Page.addScriptToEvaluateOnNewDocument",
                        {"source": bridge_script(self.model)}, session_id=self.session)

    def _evaluate(self, expression, await_promise=False):
        result = self.driver.cdp.send("Runtime.evaluate", {
            "expression": expression, "awaitPromise": await_promise,
            "returnByValue": True, "timeout": 45000}, session_id=self.session)
        if result.get("exceptionDetails"):
            raise WheelError("页内脚本执行异常")
        value = result.get("result", {})
        return value.get("value") if isinstance(value, dict) else None

    def open(self):
        ready = "location.origin === 'https://wapmas.189.cn' && !!window.config?.BASE_API && document.readyState === 'complete'"
        try:
            self.driver.cdp.send("Page.navigate", {"url": TICKET_TARGET_URL}, session_id=self.session)
        except Exception:
            raise WheelError("活动页导航失败；检查 Chromium、网络及站点防护，未发起抽奖") from None
        deadline = time.time() + 28
        while time.time() < deadline:
            try:
                if self._evaluate(ready) is True:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            raise WheelError("活动页未加载完成；检查 Chromium、网络及站点防护，未发起抽奖")
        self.validate()

    def call(self, path, params=None):
        allowed = {"/spm/restful", "/component/getUserPhone", "/component/queryType",
                   "/lotteryActivity/lottery", "/lotteryActivity/getGoodsByLotteryActId"}
        if path not in allowed:
            raise WheelError("业务路径不在当前活动白名单")
        payload = {"path": path, "params": params or {}, "ticket": self.ticket,
                   "activityCode": ACTIVITY_CODE, "environment": self.environment}
        if not self._evaluate("location.origin === 'https://wapmas.189.cn'"):
            raise WheelError("已离开活动页面，停止请求")
        expression = "(" + XHR + ")(" + json.dumps(payload, ensure_ascii=False) + ")"
        try:
            value = self._evaluate(expression, await_promise=True)
        except Exception:
            raise WheelError("页内请求中断，结果未知") from None
        if not isinstance(value, dict):
            raise WheelError("页内响应结构异常")
        status = value.get("status")
        if status == 401:
            raise WheelError("HTTP 401，请在电信 APP 内完成验证，本次停止")
        if status != 200:
            shown = status if isinstance(status, int) else "未知"
            raise WheelError(f"活动接口HTTP {shown}；请求未重试")
        body = value.get("data")
        if not isinstance(body, dict):
            raise WheelError("活动响应不是JSON；可能为防护页面")
        if str(body.get("code")) != "1":
            raise BusinessError("业务未成功：" + clean(body.get("msg", "未知原因"), self.account))
        return body

    def validate(self):
        body = self.call("/spm/restful", {"method": "setRedisPagesJson", "activityCode": ACTIVITY_CODE})
        if str(body.get("isLogin")).lower() != "true":
            raise WheelError("新票据未建立活动登录态；停止该账号，未抽奖")
        if body.get("activityId") != ACTIVITY_ID:
            raise WheelError("活动ID已变化；停止该账号，未抽奖")
        if str(body.get("currentTime", ""))[:10] != today():
            raise WheelError("活动服务器日期与北京时间不一致")
        rules = json.dumps(body.get("components"), ensure_ascii=False)
        if not all(item in rules for item in ("好运连连大转盘", "单次需消耗10金豆", "每日可参与3次", "2026年12月31日")):
            raise WheelError("活动规则、有效期或金豆单价不符，停止抽奖")
        phone = self.call("/component/getUserPhone").get("data")
        value = str(phone or "")
        if not (len(value) == 11 and value.count("*") <= 4
                and all(a == "*" or a == b for a, b in zip(value, self.account.phone))):
            raise WheelError("活动登录号码无法匹配当前账号；未抽奖")

    def remaining(self):
        return integer(self.call("/spm/restful", {"activityId": ACTIVITY_ID,
                       "method": "prizeRemainingTimes"}).get("data"), "剩余次数", DAILY_LIMIT)

    def balance(self):
        return integer(self.call("/component/queryType", {"queryType": "goldenBeans"}).get("data"), "金豆余额")

    def draw(self):
        body = self.call("/lotteryActivity/lottery", {"activityId": ACTIVITY_ID, "source": "JinDouMall"})
        data = body.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("goodsName"), str) or not data["goodsName"].strip():
            raise WheelError("抽奖响应缺少奖品名称，结果待核验")
        return data["goodsName"]

    def close(self):
        try:
            self.driver.cdp.send("Target.disposeBrowserContext",
                                 {"browserContextId": self.context_id})
        except Exception:
            pass


# ---------------------------------------------------------------- 主流程
def run_draws(client, state, log, query_only=False, day_fn=today, sleep=time.sleep):
    remaining, balance = client.remaining(), client.balance()
    log(f"服务端剩余 {remaining} 次，金豆 {balance}")
    if query_only:
        return True
    if state.blocked:
        raise WheelError("今日有待核验记录，暂停补抽")
    while remaining and state.used < DAILY_LIMIT:
        if day_fn() != state.day:
            raise WheelError("已跨日，停止抽奖")
        if balance < DRAW_COST:
            raise WheelError("余额不足 10 金豆，停止抽奖")
        state.reserve()
        try:
            prize = client.draw()
        except BusinessError:
            state.finish("rejected")
            raise
        except Exception as error:
            state.finish("unknown")
            reason = str(error) if isinstance(error, WheelError) else "网络异常"
            raise WheelError(reason + "，结果待核验，今日不重发") from None
        state.finish("success", prize)
        log(f"第 {DAILY_LIMIT - remaining + 1}/3 抽获得 {prize}")
        sleep(3)
        if day_fn() != state.day:
            raise WheelError("已跨日，无法核对上次结果")
        current = client.remaining()
        if current >= remaining:
            state.data["halt"] = "remaining_not_decreased"
            state.save()
            raise WheelError("领奖后剩余次数未减少，停止补抽")
        remaining = current
        balance = client.balance()
        log(f"回查剩余 {remaining} 次，金豆 {balance}")
    if remaining:
        raise WheelError("已达本地提交上限，仍有剩余次数")
    return True


class LoginGate:
    """密码登录失败熔断：3001（电信侧判定密码错误/风控伪装）当日不再重试，

    避免失败计数累积导致账号锁定；次日自动恢复。缓存 token 换票不受影响。
    """

    def __init__(self, directory):
        self.root = Path(directory)

    def _path(self, account):
        digest = hashlib.sha256(account.phone.encode()).hexdigest()[:16]
        return self.root / ("login_halt_" + digest + ".json")

    def blocked(self, account, day):
        try:
            return json.loads(self._path(account).read_text("utf-8")).get("day") == day
        except Exception:
            return False

    def block(self, account, day):
        atomic_json(self._path(account), {"day": day})


def load_notify():
    """加载青龙内置 notify.py（task 运行时必然在脚本目录可用）。"""
    import importlib.util
    for path in ("/ql/data/scripts/notify.py", "/ql/scripts/notify.py",
                 str(Path(__file__).resolve().parent / "notify.py")):
        try:
            if not os.path.exists(path):
                continue
            spec = importlib.util.spec_from_file_location("ql_notify", path)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                func = getattr(module, "send", None)
                if callable(func):
                    return func
        except Exception:
            continue
    return None


def process_account(account, root, driver, cache, query_only):
    log = Log(account)
    client = None
    lines = []
    gate = LoginGate(root)

    def record(message):
        log(message)
        lines.append(clean(message, account))

    ok = False
    try:
        state = DailyState(root, account, today())
        if not query_only and state.blocked:
            raise WheelError("今日有待核验或失败记录，已停止重发")
        if gate.blocked(account, state.day):
            raise WheelError("今日登录失败已暂停，次日再试")
        try:
            ticket, ua = obtain_ticket(account, cache)
        except AuthenticationError as error:
            if error.stage == "登录" and error.code in ("3001", "MANUAL_VERIFICATION"):
                gate.block(account, state.day)
            raise
        client = BrowserClient(driver, account, ticket, ua)
        client.open()
        log("活动登录及号码核对通过")
        ok = run_draws(client, state, record, query_only)
        if not query_only and len(lines) == 1:
            record("今日次数已用完，未重复抽奖")
    except (WheelError, AuthenticationError) as error:
        record(str(error))
    except Exception as error:
        record("处理失败（" + type(error).__name__ + "），未自动重试")
    finally:
        if client is not None:
            client.close()
    mark = "✅" if ok else "⚠️"
    # 过程日志保留每次回查，通知只显示开始、奖品、最后一次回查及异常。
    summary = [line for i, line in enumerate(lines)
               if not line.startswith("回查剩余") or i == len(lines) - 1]
    return ok, f"{mark} {account.label}\n" + "\n".join(summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description="电信好运连连大转盘，每账号每日最多3次，每次10金豆")
    parser.add_argument("--query-only", action="store_true", help="只核验登录、剩余次数、金豆，不抽奖")
    parser.add_argument("--no-notify", action="store_true", help="仅输出日志")
    parser.add_argument("--limit", type=int, default=4, choices=range(1, 5), help="按青龙顺序处理前 N 个账号")
    args = parser.parse_args(argv)
    log, results, failures = Log(), [], 0
    if not START_DAY <= today() <= END_DAY:
        log(f"活动期为 {START_DAY} 至 {END_DAY}，当前不在活动期内，退出")
        return 0
    directory = Path(__file__).resolve().parent / ".dxhyll12_state"
    try:
        accounts = parse_accounts(os.environ.get("TELEFEN_AUTH", ""))[:args.limit]
        log("只读核验" if args.query_only else "每账号每日最多 3 次，每次 10 金豆，按服务端剩余次数补抽")
        with state_lock(directory) as root:
            cache = TokenCache(root)
            driver = ChromiumDriver()
            try:
                for account in accounts:
                    ok, line = process_account(account, root, driver, cache, args.query_only)
                    results.append(line)
                    failures += int(not ok)
            finally:
                driver.close()
        title = f"电信好运连连大转盘 {today()} · {'查询' if args.query_only else '完成'} {len(accounts)-failures}/{len(accounts)}"
    except Exception as error:
        failures += 1
        title = "电信好运连连大转盘运行异常"
        results.append(str(error) if isinstance(error, (WheelError, AuthenticationError)) else type(error).__name__)
    body = "\n\n".join(results)
    print(title, body, sep="\n", flush=True)
    if not args.no_notify and not args.query_only:
        sender = load_notify()
        if sender:
            try:
                sender(title, body)
                log("青龙通知调用完成")
            except Exception:
                log("青龙通知调用失败，请检查通知配置")
                failures += 1
        else:
            log("未找到青龙 notify.py")
            failures += 1
    return int(failures > 0)


if __name__ == "__main__":
    sys.exit(main())
