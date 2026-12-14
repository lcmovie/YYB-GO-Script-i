#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 小米社区任务
# cron: 15 8,20 * * *
"""小米社区任务（YYB-Go-Enhanced）

作者：lcmovie https://github.com/lcmovie

环境变量：
  YYB_SERVER：每行一个 server@微信账号标识，例如 yyb-go:8000@1
  YYB_API_KEY / YYB_PROTOCOL_TOKEN       启用协议鉴权时配置，二选一

  TTOCR_APPKEY：填入 https://www.ttocr.com 中的 Key 后可完成 App 签到。
  使用 TTOCR 时，识别请求会携带内置的开发者分成参数 devkey。

  MI_COMMUNITY_NOTIFY：可选，默认 1；设为 0 可关闭青龙通知
  MI_COMMUNITY_REF：可选，仅运行指定微信账号标识，便于单账号测试

共四项任务，TTOCR_APPKEY 缺省跳过 App 签到。依赖：cryptography、requests、青龙自带 notify.py
"""

import os
import sys
import json
import uuid
import re
import base64
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    from notify import send as notify_send
    NOTIFY_IMPORT_ERROR = ""
except Exception as exc:
    notify_send = None
    NOTIFY_IMPORT_ERROR = str(exc)


APPID = os.getenv("MI_COMMUNITY_APPID", "wx240a4a764023c444")
BASE = "https://api.vip.miui.com"
ACCOUNT = "https://account.xiaomi.com"
SCRIPT_NAME = "小米社区每日任务"
NOTIFY_ENABLED = os.getenv("MI_COMMUNITY_NOTIFY", "1").strip().lower() not in {"0", "false", "off", "no"}
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73(0x18004939) NetType/WIFI Language/zh_CN"
TTOCR_DEVKEY = base64.b85decode('WMpPxIc76rHZ?V3WHw`DH#s(9Gcz|~GGS&pWHvQr').decode("ascii")
KEY_HINT = "💡 填入TTOCR_APPKEY=【https://www.ttocr.com中的key】可完成app签到。"

CACHE_PATH = Path(os.getenv("MI_COMMUNITY_CACHE", "/ql/data/config/mi_community_sessions.json"))
if not CACHE_PATH.parent.exists():
    CACHE_PATH = Path(__file__).resolve().with_name(".mi_community_sessions.json")


def send_notification(body):
    if not NOTIFY_ENABLED:
        log("🔕 已通过 MI_COMMUNITY_NOTIFY 关闭通知")
        return
    if notify_send is None:
        log(f"⚠️ 青龙通知模块 notify.py 导入失败，已跳过通知：{NOTIFY_IMPORT_ERROR}")
        return
    try:
        notify_send(SCRIPT_NAME, body)
        log("📨 通知调用完成")
    except Exception as exc:
        log(f"⚠️ 通知发送失败（不影响签到结果）：{type(exc).__name__}")


def load_cached_session(ref):
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}
    account = data.get(str(ref), {}) if isinstance(data, dict) else {}
    if not isinstance(account, dict):
        return {}
    return {
        name: str(account[name])
        for name in ("passToken", "userId", "cUserId")
        if account.get(name)
    }


def save_cached_session(ref, source):
    values = {
        name: str(source[name])
        for name in ("passToken", "userId", "cUserId")
        if source.get(name)
    }
    if not values.get("passToken") or not values.get("userId"):
        return
    try:
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (FileNotFoundError, ValueError, OSError):
            data = {}
        data[str(ref)] = values
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temp_path = CACHE_PATH.with_suffix(CACHE_PATH.suffix + ".tmp")
        temp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, CACHE_PATH)
        os.chmod(CACHE_PATH, 0o600)
    except OSError as exc:
        raise RuntimeError(f"小米会话票据保存失败：{type(exc).__name__}") from exc


def entries():
    result = []
    selected_ref = os.getenv("MI_COMMUNITY_REF", "").strip()
    for raw in os.getenv("YYB_SERVER", "").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        if "@" not in raw:
            log("❌ YYB_SERVER 格式应为 地址@微信账号标识，已跳过一行")
            continue
        server, ref = raw.rsplit("@", 1)
        if server and ref and (not selected_ref or ref == selected_ref):
            result.append((server.rstrip("/"), ref))
    return result


class SkipAccount(Exception):
    pass


def check_yyb(response):
    try:
        body = response.json()
    except ValueError:
        body = {}
    message = json.dumps(body, ensure_ascii=False) if body else response.text
    if "票据" in message and any(x in message for x in ("无", "没有", "缺少", "未", "过期", "失效","不存在")):
        raise SkipAccount("YYB 票据不可用，跳过全部任务")
    if not response.ok or body.get("code") != 0:
        raise SkipAccount(f"YYB 授权失败 HTTP {response.status_code}，跳过全部任务")


def get_code(server, ref):
    host = server if server.startswith(("http://", "https://")) else f"http://{server}"
    # 用户信息操作可能较慢，必须先完成，再最后获取短时有效的一次性 code。
    headers = {
            "Content-Type": "application/json"
        }
    api_key = os.getenv("YYB_API_KEY", "").strip() or os.getenv("YYB_PROTOCOL_TOKEN", "").strip()
    if api_key:
        headers["Authorization"] = api_key if " " in api_key else "Bearer " + api_key
    user_info = requests.post(
        f"{host}/wxapp/operateWxData",
        json={
            "ref": ref,
            "app_id": APPID,
            "payload": {
                "api_name": "webapi_getuserinfo",
                "data": {"lang": "zh_CN", "version": "3.10.3"},
                "from_component": True,
                "operate_directly": False,
                "with_credentials": True,
            },
        },
        timeout=20,
        headers=headers
    )
    check_yyb(user_info)
    user_body = user_info.json()
    user_result = user_body.get("data", {}).get("result")
    if user_body.get("code") != 0 or not isinstance(user_result, dict):
        raise RuntimeError(f"YYB 获取微信用户信息失败（响应码：{user_body.get('code')}）")
    if os.getenv("MI_COMMUNITY_DEBUG") == "1":
        log("调试：YYB用户信息字段=" + ",".join(
            f"{key}:{type(value).__name__}:{len(value) if isinstance(value, (str, list, dict)) else '-'}"
            for key, value in sorted(user_result.items())
        ))
    if not user_result.get("rawData") and isinstance(user_result.get("data"), str):
        try:
            try:
                decoded = json.loads(user_result["data"])
            except json.JSONDecodeError:
                decoded = json.loads(base64.b64decode(user_result["data"]).decode("utf-8"))
            profile = decoded.get("data", decoded)
            if isinstance(profile, str):
                profile = json.loads(profile)
            if isinstance(profile, dict):
                user_result["userInfo"] = profile
                user_result["rawData"] = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
                user_result.setdefault("errMsg", "getUserInfo:ok")
        except (ValueError, TypeError, UnicodeDecodeError):
            pass
    if user_result.get("cloud_id") and not user_result.get("cloudID"):
        user_result["cloudID"] = user_result["cloud_id"]
    if not user_result.get("rawData"):
        profile = user_result.get("userInfo") if isinstance(user_result.get("userInfo"), dict) else {}
        user_result["userInfo"] = profile
        user_result["rawData"] = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
        user_result.setdefault("errMsg", "getUserInfo:ok")
    required_user_fields = {"encryptedData", "iv", "rawData", "signature"}
    missing_user_fields = required_user_fields.difference(user_result)
    if missing_user_fields:
        raise RuntimeError(f"YYB 微信用户信息缺少字段：{','.join(sorted(missing_user_fields))}")
    user_result = {
        key: user_result[key]
        for key in ("cloudID", "encryptedData", "iv", "signature", "userInfo", "rawData", "errMsg")
        if key in user_result
    }
    response = requests.post(
        f"{host}/wxapp/getCode",
        json={"ref": ref, "app_id": APPID},
        timeout=20,
        headers=headers,
    )
    check_yyb(response)
    body = response.json()
    code = body.get("data", {}).get("result", {}).get("code")
    if body.get("code") != 0 or not code:
        raise RuntimeError(f"YYB 获取 code 失败（响应码：{body.get('code')}）")
    log("✅ YYB 微信授权成功")
    return code, user_result


def login_and_sign(code, wx_user_info, ref):
    session = requests.Session()
    session.mount(
        "https://",
        HTTPAdapter(max_retries=Retry(total=3, connect=3, read=3, backoff_factor=1, allowed_methods={"GET"})),
    )
    session.headers.update({"User-Agent": UA, "Referer": f"https://servicewechat.com/{APPID}/73/page-frame.html"})
    session.cookies.set("deviceId", f"wp_{uuid.uuid4()}", domain="account.xiaomi.com", path="/")
    login = session.post(
        f"{ACCOUNT}/pass/sns/wxapp/v2/code",
        data={"code": code, "appid": APPID, "sid": "wx_vip", "userInfo": "true", "_locale": "zh_CN"},
        timeout=20,
    )
    login.raise_for_status()
    body = login.json()
    if body.get("code") != 0:
        raise RuntimeError(f"小米登录失败（响应码：{body.get('code')}）")
    wx_token = body.get("data", {}).get("wxSToken")
    if not wx_token:
        raise RuntimeError("小米登录响应缺少 wxSToken")
    session.cookies.set("wxSToken", wx_token, domain="account.xiaomi.com", path="/")
    session.cookies.set(
        "userInfo",
        quote(json.dumps(wx_user_info, ensure_ascii=False, separators=(",", ":")), safe=""),
        domain="account.xiaomi.com",
        path="/",
    )
    token_login = session.post(
        f"{ACCOUNT}/pass/sns/wxapp/v3/tokenLogin",
        data={"sid": "wx_vip", "appid": APPID, "callback": "", "authType": "1", "wxSToken": wx_token, "_locale": "zh_CN"},
        timeout=20,
        allow_redirects=False,
    )
    token_login.raise_for_status()
    token_body = {}
    session_tokens = {}
    if token_login.is_redirect:
        # 已绑定且此前登录过的账号，tokenLogin 可能通过 302 直接进入
        # serviceLogin。响应中的 Set-Cookie 已由 Session 自动保存，因此
        # 这里只校验重定向目标，不能把这个正常分支一律判为失败。
        redirect_url = urljoin(token_login.url, token_login.headers.get("Location", ""))
        redirect_target = urlparse(redirect_url)
        if (
            redirect_target.scheme != "https"
            or redirect_target.hostname != "account.xiaomi.com"
            or redirect_target.path.rstrip("/") != "/pass/serviceLogin"
        ):
            raise RuntimeError(f"小米会话接口发生未知重定向（HTTP {token_login.status_code}）")
        session_tokens = load_cached_session(ref)
        if not session_tokens.get("passToken") or not session_tokens.get("userId"):
            raise SkipAccount("小米本地缺少首次登录票据，跳过全部任务")
    else:
        try:
            token_text = token_login.text.removeprefix("&&&START&&&")
            token_body = requests.models.complexjson.loads(token_text)
        except ValueError as exc:
            title_match = re.search(r"<title[^>]*>(.*?)</title>", token_login.text, re.I | re.S)
            html_title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else "无标题"
            raise RuntimeError(
                f"小米会话接口返回非 JSON（HTTP {token_login.status_code}，"
                f"类型 {token_login.headers.get('Content-Type', '未知')}，长度 {len(token_login.content)}，"
                f"页面 {html_title[:40]}）"
            ) from exc
        if not isinstance(token_body, dict) or not token_body.get("passToken"):
            raise SkipAccount("小米未签发有效票据，跳过全部任务")
        session_tokens = token_body
        save_cached_session(ref, token_body)


    account = {key: session_tokens.get(key) for key in ("userId","passToken","cUserId")}
    if not account["userId"] or not account["passToken"]:
        raise SkipAccount("缺少有效登录票据")
    log("✅ 小米账号登录成功")
    return daily(account, ref)

import sqlite3
import fcntl
import base64
import datetime
import hashlib
import http.cookiejar
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
TTOCR_ENV_NAME = "TTOCR_APPKEY"
TTOCR_BASE_ENV_NAME = "TTOCR_API_BASE"
SKIP_APP_CHECKIN_ENV_NAME = "XIAOMI_SKIP_APP_CHECKIN"
DEFAULT_APP_UA = (
    "Mozilla/5.0 (Linux; Android 17; 24129PN74C Build/CP2A.260605.016; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/152.0.7977.54 "
    "Mobile Safari/537.36 XiaoMi/MiuiBrowser/4.3 vipaccount/dev.260301"
)

DEFAULT_CAPTCHA_UA = (
    "Mozilla/5.0 (Linux; Android 17; 24129PN74C Build/CP2A.260605.016; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/152.0.7977.54 "
    "Mobile Safari/537.36XiaoMi/HybridView/ app/vipaccount/dev.260301"
)

DEFAULT_WX_UA = (
    "Mozilla/5.0 (Linux; Android 17; 24129PN74C Build/CP2A.260605.016; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/152.0.7977.54 "
    "Mobile Safari/537.36 XWEB/1300259 MMWEBSDK/20241103 MicroMessenger/8.0.55.2780 "
    "MiniProgramEnv/android"
)

# 小米安全中心（verify.sec.xiaomi.com）前端公开接入参数，非个人凭据
MI_CAPTCHA_KEY = "3dc42a135a8d45118034d1ab68213073"
MI_CAPTCHA_PUB_KEY = b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEArxfNLkuAQ/BYHzkzVwtu
g+0abmYRBVCEScSzGxJIOsfxVzcuqaKO87H2o2wBcacD3bRHhMjTkhSEqxPjQ/FE
XuJ1cdbmr3+b3EQR6wf/cYcMx2468/QyVoQ7BADLSPecQhtgGOllkC+cLYN6Md34
Uii6U+VJf0p0q/saxUTZvhR2ka9fqJ4+6C6cOghIecjMYQNHIaNW+eSKunfFsXVU
+QfMD0q2EM9wo20aLnos24yDzRjh9HJc6xfr37jRlv1/boG/EABMG9FnTm35xWrV
R0nw3cpYF7GZg13QicS/ZwEsSd4HyboAruMxJBPvK3Jdr4ZS23bpN0cavWOJsBqZ
VwIDAQAB
-----END PUBLIC KEY-----"""

MI_AES_KEY_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890!@#$%^&*()-=_+~`{}[]|:<>?/."
DEFAULT_TTOCR_API_BASE = "http://api.ttocr.com/api"
TTOCR_GEETEST_V3_ITEM_ID = 388




def log(msg: str) -> None:
    now_str = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{now_str}] {msg}", flush=True)


def mask_uid(uid: str) -> str:
    s = str(uid).strip()
    if len(s) <= 4:
        return s[:1] + "***"
    if len(s) <= 7:
        return f"{s[:2]}****{s[-2:]}"
    return f"{s[:3]}****{s[-3:]}"


def print_account_banner(idx: int, total: int, tag: str) -> None:
    prefix = f"-------- 账号 {idx}/{total} · {tag} "
    sep = "-" * max(15, 60 - len(prefix.encode("gbk", "ignore")))
    print(f"\n{prefix}{sep}", flush=True)


def sleep_random(min_s: float = 3.0, max_s: float = 6.0) -> None:
    time.sleep(random.uniform(min_s, max_s))


def sha256_short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def encode_multipart_formdata(fields: Dict[str, str]) -> Tuple[bytes, str]:
    boundary = "----WebKitFormBoundary" + "".join(
        random.choices(
            "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", k=16
        )
    )
    lines: List[str] = []
    for key, val in fields.items():
        lines.append(f"--{boundary}")
        lines.append(f'Content-Disposition: form-data; name="{key}"')
        lines.append("")
        lines.append(str(val))
    lines.append(f"--{boundary}--")
    lines.append("")
    return "\r\n".join(lines).encode("utf-8"), f"multipart/form-data; boundary={boundary}"


def http_post_form_json(
    url: str, form: Dict[str, Any], headers: Optional[Dict[str, str]] = None, timeout: int = 15
) -> Tuple[int, Dict[str, Any]]:
    data = urllib.parse.urlencode(form).encode("utf-8")
    req_hdrs = {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=req_hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(err_body)
        except Exception:
            return exc.code, {"message": f"HTTP {exc.code}"}


class XiaomiCommunityClient:


    def __init__(self, account: Dict[str, Any]) -> None:
        self.submissions = 0
        self.account = account
        self.user_id = str(account.get("userId", "")).strip()
        self.pass_token = str(account.get("passToken", "")).strip()
        self.device_id = str(account.get("deviceId") or f"wb_{uuid.uuid4().hex[:16]}").strip()
        self.device = str(account.get("device") or "dada").strip()
        self.model = str(account.get("model") or "Xiaomi 15").strip()
        self.oaid = str(account.get("oaid") or uuid.uuid4().hex[:16]).strip()
        self.app_ua = str(account.get("userAgent") or DEFAULT_APP_UA).strip()
        self.wx_ua = str(account.get("wxUserAgent") or DEFAULT_WX_UA).strip()
        self.daily_task_done: Dict[str, bool] = {}

        account["deviceId"] = self.device_id
        account["oaid"] = self.oaid

        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )
        self._seed_passport_cookies()

    def _seed_passport_cookies(self) -> None:
        for domain in (".account.xiaomi.com", "account.xiaomi.com", ".xiaomi.com"):
            self._set_cookie("userId", self.user_id, domain)
            self._set_cookie("passToken", self.pass_token, domain)
            self._set_cookie("deviceId", self.device_id, domain)

    def _set_cookie(self, name: str, value: str, domain: str, path: str = "/") -> None:
        ck = http.cookiejar.Cookie(
            version=0,
            name=name,
            value=value,
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=True,
            domain_initial_dot=domain.startswith("."),
            path=path,
            path_specified=True,
            secure=True,
            expires=None,
            discard=False,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        self.jar.set_cookie(ck)

    def get_cookie_value(self, name: str, domain_keyword: str = "") -> str:
        for ck in self.jar:
            if ck.name == name and (not domain_keyword or domain_keyword in ck.domain):
                if ck.value:
                    return ck.value
        return ""

    def _sync_refreshed_passtoken(self) -> bool:
        latest_ptk = self.get_cookie_value("passToken", "account.xiaomi.com")
        if latest_ptk and latest_ptk != self.pass_token:
            self.pass_token = latest_ptk
            self.account["passToken"] = latest_ptk
            return True
        return False

    def _request_json(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        data: Optional[bytes] = None,
        timeout: int = 15,
    ) -> Tuple[int, Dict[str, Any]]:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(err_body)
            except Exception:
                return exc.code, {"message": f"HTTP {exc.code}"}

    # ==================== 双端 SSO 登录 ====================

    def login_app_sso(self) -> bool:
        login_entry = (
            "https://api.vip.miui.com/page/login?"
            + urllib.parse.urlencode(
                {
                    "destUrl": "https://web.vip.miui.com/page/info/mio/mio/checkIn",
                    "time": str(int(time.time() * 1000)),
                }
            )
        )
        headers = {
            "User-Agent": self.app_ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://web.vip.miui.com/",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        try:
            req = urllib.request.Request(login_entry, headers=headers, method="GET")
            with self.opener.open(req, timeout=15) as resp:
                _ = resp.read(512)
            refreshed = self._sync_refreshed_passtoken()
            ph = self.get_cookie_value("miui_vip_ph", "miui.com")
            stk = self.get_cookie_value("miui_vip_serviceToken", "miui.com")
            if ph and stk:
                tip = "（passToken 已自动滚动续期 30 天）" if refreshed else ""
                log(f"✅ App 端会话获取成功{tip}")
                return True
            log("❌ App 端登录态失效: 未获取到 miui_vip_ph，请更新 passToken")
            return False
        except Exception as exc:
            log(f"❌ App 端 SSO 登录异常: {type(exc).__name__}")
            return False

    def login_wechat_sso(self) -> bool:
        sso_url = "https://account.xiaomi.com/pass/serviceLogin?sid=wx_vip&_locale=zh_CN"
        headers = {
            "User-Agent": self.wx_ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://servicewechat.com/wx240a4a764023c444/80/page-frame.html",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        try:
            req = urllib.request.Request(sso_url, headers=headers, method="GET")
            with self.opener.open(req, timeout=15) as resp:
                _ = resp.read(512)
            self._sync_refreshed_passtoken()
            wx_ph = self.get_cookie_value("wx_vip_ph", "miui.com")
            wx_stk = self.get_cookie_value("wx_vip_serviceToken", "miui.com")
            if wx_ph and wx_stk:
                log("✅ 小程序端会话获取成功 (sid=wx_vip)")
                return True
            log("⚠️ 小程序端未获取到 wx_vip_ph，请确认账号是否已在小程序登录过小米社区")
            return False
        except Exception as exc:
            log(f"❌ 小程序端 SSO 登录异常: {type(exc).__name__}")
            return False

    # ==================== 公共参数构造 ====================

    def _app_common_params(self, pathname: str = "/mio/detail") -> Dict[str, str]:
        app_ver = "dev.260301"
        if "vipaccount/" in self.app_ua:
            app_ver = self.app_ua.split("vipaccount/")[-1].split()[0]
        return {
            "ref": "vipAccountShortcut",
            "pathname": pathname,
            "version": app_ver,
            "miui_version": "OS4.0.4.0.XOCCNXM",
            "android_version": "17",
            "oaid": self.oaid,
            "device": self.device,
            "restrict_imei": "",
            "miui_big_version": "V816",
            "model": self.model,
            "androidVersion": "17",
            "miuiBigVersion": "V816",
            "miui_vip_ph": self.get_cookie_value("miui_vip_ph", "miui.com"),
        }

    def _app_headers(self, content_type: Optional[str] = None) -> Dict[str, str]:
        hdrs = {
            "User-Agent": self.app_ua,
            "Accept": "application/json",
            "Origin": "https://web.vip.miui.com",
            "Referer": "https://web.vip.miui.com/",
            "X-Requested-With": "com.xiaomi.vipaccount",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if content_type:
            hdrs["Content-Type"] = content_type
        return hdrs



    def refresh_daily_task_status(self) -> None:
        for attempt in range(3):
            try:
                self._read_daily_status()
            except (OSError, ValueError, AttributeError):
                self.daily_task_done.clear()
            if self.daily_task_done.keys() >= {"每日签到","浏览帖子超过10秒"}:
                return
            if attempt < 2:
                log("🔍 状态不完整，仅重查任务列表")
                time.sleep(2 + attempt)

    def _read_daily_status(self):

        self.daily_task_done.clear()
        qs = urllib.parse.urlencode({**self._app_common_params("/mio/checkIn"), "fromPop": "0"})
        url = f"https://api.vip.miui.com/mtop/planet/vip/member/getCheckinPageCakeList?{qs}"
        code, res = self._request_json("GET", url, self._app_headers())
        if code != 200 or res.get("status") != 200:
            return
        for block in (res.get("entity") or []):
            if (block.get("head") or {}).get("title") != "每日任务":
                continue
            for item in (block.get("data") or []):
                title = str(item.get("title") or "").strip()
                done = str(item.get("showType")) == "0" or item.get("jumpText") == "已签到" or str(item.get("jumpText") or "").strip() == "已完成"
                if title:
                    if not done and str(item.get("showType")) != "1":
                        continue
                    self.daily_task_done[title] = done

    def _build_captcha_sd(self, scene: str = "GROW_UP_CHECKIN") -> Tuple[str, str, int]:
        from cryptography.hazmat.primitives import padding as sym_pad, serialization
        from cryptography.hazmat.primitives.asymmetric import padding as asym_pad
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        aes_key = "".join(random.choice(MI_AES_KEY_CHARS) for _ in range(16))
        now_ms = int(time.time() * 1000)
        start_ms = now_ms - random.randint(1500, 3500)
        href = "https://web.vip.miui.com/page/info/mio/mio/checkIn?app_version=dev.260301"

        payload = {
            "type": 1,
            "startTs": start_ms,
            "endTs": now_ms,
            "env": {
                "p1": "0.1", "p2": "mobile", "p3": "Linux aarch64", "p4": "Gecko",
                "p5": "zh-CN", "p6": "Netscape", "p7": "Mozilla", "p8": True,
                "p9": DEFAULT_CAPTCHA_UA, "p10": 480, "p11": start_ms,
                "p12": 400, "p13": 889, "p14": 400, "p15": 889, "p16": 400, "p17": 889,
                "p18": href, "p19": "", "p20": hashlib.sha1(b"").hexdigest(),
                "p21": [], "p22": 0, "p23": hashlib.sha1(b"").hexdigest(), "p24": [],
                "p25": hashlib.sha1(b"canvas").hexdigest(),
                "p26": hashlib.sha1(b"webgl").hexdigest(),
                "p27": "", "p28": "", "p29": random.randint(8, 35), "p30": "", "p31": "",
                "p32": "0.74", "p33": [], "p34": href,
            },
            "action": {f"a{i}": ([400, 889] if i == 1 else []) for i in range(1, 15)},
            "force": False,
            "talkBack": False,
            "uid": "",
            "nonce": {"t": int(now_ms / 1000), "r": random.randint(0, 9007199254740991)},
            "version": "2.0",
            "scene": scene,
        }

        raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        padder = sym_pad.PKCS7(128).padder()
        padded = padder.update(raw_json) + padder.finalize()
        cipher = Cipher(algorithms.AES(aes_key.encode("utf-8")), modes.CBC(b"0102030405060708"))
        enc = cipher.encryptor()
        d_val = base64.b64encode(enc.update(padded) + enc.finalize()).decode("utf-8")

        pub = serialization.load_pem_public_key(MI_CAPTCHA_PUB_KEY)
        aes_b64 = base64.b64encode(aes_key.encode("utf-8"))
        s_val = base64.b64encode(pub.encrypt(aes_b64, asym_pad.PKCS1v15())).decode("utf-8")
        return s_val, d_val, now_ms

    def _solve_geetest_ttocr(self, gt: str, challenge: str, appkey: str) -> Optional[str]:
        """调用 TTOCR 极验三代 (itemid=388, sdk=2) 获取 seccode"""
        api_base = (os.environ.get(TTOCR_BASE_ENV_NAME, "").strip() or DEFAULT_TTOCR_API_BASE).rstrip("/")
        if not reserve(self,"打码"):
            log("🛡️ 今日已有打码提交记录，跳过打码")
            return None
        self.submissions += 1
        _, rec_res = http_post_form_json(
            f"{api_base}/recognize",
            {
                "devkey": TTOCR_DEVKEY,
                "appkey": appkey,
                "gt": gt,
                "challenge": challenge,
                "itemid": TTOCR_GEETEST_V3_ITEM_ID,
                "referer": "https://web.vip.miui.com/",
                "userAgent": DEFAULT_CAPTCHA_UA,
                "sdk": 2,
            },
            timeout=15,
        )
        if developer_error(rec_res):
            return None
        if rec_res.get("status") != 1 or not rec_res.get("resultid"):
            log(f"❌ TTOCR 提交失败: {rec_res.get('msg') or rec_res.get('status')}")
            return None

        result_id = rec_res["resultid"]
        log(f"🧩 已提交 TTOCR 极验识别，等待结果...")

        for _ in range(25):
            time.sleep(2.2)
            _, poll = http_post_form_json(
                f"{api_base}/results",
                {"appkey": appkey, "resultid": result_id},
                timeout=15,
            )
            if developer_error(poll):
                return None
            st = poll.get("status")
            if st == 1:
                data = poll.get("data") or {}
                seccode = data.get("seccode") or (f"{data['validate']}|jordan" if data.get("validate") else "")
                if seccode:
                    log(f"✅ TTOCR 极验识别成功（耗时 {poll.get('time', '-')} ms）")
                    return seccode
            elif st in (2, 3, 100) or "识别中" in str(poll.get("msg", "")):
                continue
            else:
                log(f"⚠️ TTOCR 识别未成功: {poll.get('msg') or st}")
                return None

        log("⚠️ TTOCR 识别轮询超时")
        return None

    def _get_app_checkin_captcha_token(self) -> Optional[str]:
        """获取 App 签到所需的 verify.sec.xiaomi.com 一次性 token"""
        try:
            s_val, d_val, ts_ms = self._build_captcha_sd("GROW_UP_CHECKIN")
        except Exception as exc:
            log(f"❌ 生成小米验证码风控参数失败（请确认已安装 cryptography）: {type(exc).__name__}")
            return None

        cap_hdrs = {
            "User-Agent": DEFAULT_CAPTCHA_UA,
            "Origin": "https://web.vip.miui.com",
            "Referer": "https://web.vip.miui.com/",
            "X-Requested-With": "com.xiaomi.vipaccount",
        }
        url1 = f"https://verify.sec.xiaomi.com/captcha/v2/data?k={MI_CAPTCHA_KEY}&locale=zh_CN&_t={ts_ms}"
        c1, res1 = http_post_form_json(
            url1, {"s": s_val, "d": d_val, "a": "GROW_UP_CHECKIN"}, headers=cap_hdrs
        )
        if c1 != 200 or res1.get("code") != 0:
            log(f"❌ 请求小米验证码初始化失败: {res1.get('msg') or c1}")
            return None

        d1 = res1.get("data") or {}
        if d1.get("result") and d1.get("token"):
            log("✅ 小米风控免验证直通，直接取得签到 token")
            return d1["token"]

        check_url = d1.get("url") or ""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(check_url).query)
        e_val = (qs.get("e") or [""])[0]
        gt_val = (qs.get("c") or [""])[0]
        ch_val = (qs.get("l") or [""])[0]
        if not (e_val and gt_val and ch_val):
            log("❌ 解析小米极验参数 (e/gt/challenge) 失败")
            return None

        appkey = os.environ.get(TTOCR_ENV_NAME, "").strip()
        if not appkey:
            log(f"⚠️ App 每日签到需过极验点选，未配置 {TTOCR_ENV_NAME}，已跳过")
            return None

        log("🧩 App 签到需要极验验证")
        seccode = self._solve_geetest_ttocr(gt_val, ch_val, appkey)
        if not seccode:
            return None

        url2 = (
            f"https://verify.sec.xiaomi.com/captcha/v2/gt/dk/verify"
            f"?k={MI_CAPTCHA_KEY}&locale=zh_CN&_t={int(time.time() * 1000)}"
        )
        c2, res2 = http_post_form_json(
            url2, {"e": e_val, "challenge": ch_val, "seccode": seccode}, headers=cap_hdrs
        )
        d2 = res2.get("data") or {}
        if c2 == 200 and res2.get("code") == 0 and d2.get("result") and d2.get("token"):
            return d2["token"]

        log(f"❌ 小米极验二次校验未通过: {res2.get('msg') or res2}")
        return None



    def task_app_checkin(self) -> str:
        if os.environ.get(SKIP_APP_CHECKIN_ENV_NAME, "").strip() == "1":
            log(f"⏭ App 签到: 已配置 {SKIP_APP_CHECKIN_ENV_NAME}=1，跳过")
            return "App签到(已跳过)"

        if self.daily_task_done.get("每日签到"):
            log("⏭ App 签到: 今日已完成（免打码跳过）")
            return "App签到(已签)"

        cap_token = self._get_app_checkin_captcha_token()
        if not cap_token:
            return "App签到(未过验)"

        qs = urllib.parse.urlencode(self._app_common_params("/mio/checkIn"))
        url = f"https://api.vip.miui.com/mtop/planet/vip/user/checkinV2?{qs}"
        body, ctype = encode_multipart_formdata({"token": cap_token})
        code, res = self._request_json("POST", url, self._app_headers(ctype), data=body)
        if code == 200 and res.get("status") == 200:
            score = res.get("entity")
            log(f"✅ App 签到成功: 成长值 +{score}")
            return f"App签到+{score}"
        msg = res.get("message") or f"HTTP {code}"
        log(f"⚠️ App 签到返回: {msg}")
        return f"App签到({msg})"

    def task_carrot_pull(self) -> str:
        """任务 1：拔萝卜领金币"""
        ph = self.get_cookie_value("miui_vip_ph", "miui.com")
        qs = urllib.parse.urlencode(self._app_common_params("/mio/carrot"))
        url = f"https://api.vip.miui.com/api/carrot/pull?{qs}"
        body, ctype = encode_multipart_formdata({"miui_vip_ph": ph})
        code, res = self._request_json("POST", url, self._app_headers(ctype), data=body)
        if code == 200 and res.get("status") == 200:
            ent = res.get("entity") or {}
            coin = ent.get("awardCoinCount", 0)
            tip = ent.get("message") or "已完成"
            money = (ent.get("header") or {}).get("moneyCount", "-")
            if coin and int(coin) > 0:
                log(f"✅ 拔萝卜成功: +{coin} 金币（当前金币: {money}）")
                return f"拔萝卜+{coin}金币"
            log(f"⏭ 拔萝卜: {tip}（当前金币: {money}）")
            return "已拔萝卜" if any(t in str(ent.get("message") or "") for t in ("已拔","已完成","已领取")) else "拔萝卜未确认"
        msg = res.get("message") or f"HTTP {code}"
        log(f"❌ 拔萝卜失败: {msg}")
        return f"拔萝卜失败({msg})"

    def task_browse_post_10s(self) -> str:

        if self.daily_task_done.get("浏览帖子超过10秒"):
            log("⏭ 浏览帖子: 今日已完成")
            return "浏览帖子(已完成)"

        ph = self.get_cookie_value("miui_vip_ph", "miui.com")

        valid_ids = []
        guess_params = self._app_common_params("/mio/homePage")
        guess_params.update({"aid": "", "after": "0", "limit": "10"})
        guess_url = "https://api.vip.miui.com/api/community/home/guesslike?" + urllib.parse.urlencode(
            guess_params
        )
        g_code, g_res = self._request_json("GET", guess_url, self._app_headers())
        if g_code == 200 and g_res.get("status") == 200:
            records = (g_res.get("entity") or {}).get("records") or []
            valid_ids = [str(r.get("id")) for r in records if r.get("id")]

        # 公开社区帖子仅作候选，使用前逐条核验详情。
        seeds = "53140680 47024604 44467437 43884478 40099664 39071991 36182907 28939690 26958618 24475920 23977025 23306574 22971080 19180994 18882483 18869159 18464849 18319030".split()
        now = int(time.time())
        db = self.state
        db.executemany("insert or ignore into posts values (?,?)",[(pid,now) for pid in seeds])
        db.execute("delete from posts where touched < ?", (now-604800,))
        db.executemany("insert or replace into posts values (?,?)",
                       [(pid,now) for pid in valid_ids if pid.isdecimal() and int(pid)>0])
        db.commit()
        candidates = db.execute("""select p.pid from posts p left join views v
            on p.pid=v.pid and v.uid=? where v.ts is null or v.ts<?
            order by coalesce(v.ts,0), random() limit 12""",(self.key, now-259200)).fetchall()
        log(f"📚 帖子池候选 {len(candidates)}，本轮推荐 {len(valid_ids)}")
        for post_id, in candidates:
            params = self._app_common_params("/mio/detail")
            params.update(postId=post_id, fromBoardId="")
            url = "https://api.vip.miui.com/api/community/post/v2/detail?" + urllib.parse.urlencode(params)
            code, detail = self._request_json("GET",url,self._app_headers())
            if code==200 and detail.get("status")==200 and str((detail.get("entity") or {}).get("id")) == post_id:
                db.execute("insert or replace into views values (?,?,?)",(self.key,post_id,now))
                db.commit()
                break
            if code==404 or detail.get("status")==404:
                db.execute("delete from posts where pid=?", (post_id,))
            db.commit()
        else:
            return "浏览跳过，暂无有效且近期未读的帖子"
        cnt_qs = urllib.parse.urlencode(self._app_common_params("/mio/detail"))
        cnt_url = f"https://api.vip.miui.com/api/community/post/detail/view/cnt?{cnt_qs}"
        cnt_body, cnt_ctype = encode_multipart_formdata({"postId": post_id, "miui_vip_ph": ph})
        view_code, view = self._request_json("POST", cnt_url, self._app_headers(cnt_ctype), data=cnt_body)

        if view_code != 200 or view.get("status") != 200:
            return f"浏览计数未确认 HTTP {view_code} 业务码 {view.get('status')}"
        wait_sec = 10.0 + random.uniform(2.2, 4.8)
        log(f"⏳ 正在浏览帖子 (postId={post_id})，停留 {wait_sec:.1f} 秒...")
        time.sleep(wait_sec)

        act_qs = urllib.parse.urlencode(self._app_common_params("/mio/detail"))
        act_url = (
            f"https://api.vip.miui.com/mtop/planet/vip/member/addCommunityGrowUpPointByActionV2?{act_qs}"
        )
        act_body, act_ctype = encode_multipart_formdata(
            {"action": "BROWSE_POST_10S", "miui_vip_ph": ph}
        )
        code, res = self._request_json("POST", act_url, self._app_headers(act_ctype), data=act_body)
        if code == 200 and res.get("status") == 200:
            ent = res.get("entity")
            if isinstance(ent, dict) and ent.get("score"):
                score = ent.get("score")
                log(f"✅ 浏览帖子完成: 成长值 +{score}")
                return f"浏览帖子+{score}"
            log("🔍 浏览未返回奖励，等待复查")
            return "浏览未确认"
        msg = res.get("message") or f"HTTP {code}"
        log(f"⚠️ 浏览帖子结算返回: {msg}")
        return f"浏览帖子({msg})"

    def task_wechat_checkin(self) -> str:

        wx_ph = self.get_cookie_value("wx_vip_ph", "miui.com")
        if not wx_ph:
            return "小程序签到(未登录)"

        headers = {
            "User-Agent": self.wx_ua,
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://servicewechat.com",
            "Referer": "https://servicewechat.com/wx240a4a764023c444/80/page-frame.html",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        qs = urllib.parse.urlencode({"wx_vip_ph": wx_ph})
        page_url = f"https://api.vip.miui.com/mtop/planet/wechat/checkin/mypagedata?{qs}"


        p_code, p_res = self._request_json("GET", page_url, headers)
        already_signed = None
        grow_txt = ""
        if p_code == 200 and p_res.get("status") == 200:
            for it in ((p_res.get("entity") or {}).get("data")) or []:
                if not isinstance(it, dict):
                    continue
                if it.get("title") == "每日签到":
                    btns = it.get("buttons") or []
                    if btns:
                        already_signed = False
                    if btns and (btns[0].get("showType") == 0 or btns[0].get("button") == "已签到"):
                        already_signed = True
                elif it.get("title") == "成长值" and it.get("jumpText"):
                    grow_txt = it["jumpText"]

        if already_signed is None:
            return "小程序状态未知，跳过"
        if already_signed:
            log("⏭ 小程序签到: 今日已签到")
            sign_tag = "小程序签到(已签)"
        else:
            sleep_random(1.8, 3.5)
            sign_url = (
                f"https://api.vip.miui.com/mtop/planet/wechat/member/addCommunityGrowUpPointByActionV2?{qs}"
            )
            body = urllib.parse.urlencode({"action": "WECHAT_CHECKIN_TASK"}).encode("utf-8")
            code, res = self._request_json("POST", sign_url, headers, data=body)

            if code == 200 and res.get("status") == 200:
                ent = res.get("entity")
                if isinstance(ent, dict) and ent.get("score"):
                    score = ent.get("score")
                    log(f"✅ 小程序签到成功: 成长值 +{score}")
                    sign_tag = f"小程序签到+{score}"
                else:
                    sign_tag = "小程序未确认"
            else:
                msg = res.get("message") or f"HTTP {code}"
                log(f"⚠️ 小程序签到返回: {msg}")
                sign_tag = f"小程序签到({msg})"

            # 签到后读取一次最新成长值进度
            sleep_random(1.2, 2.5)
            p2_code, p2_res = self._request_json("GET", page_url, headers)
            if p2_code == 200 and p2_res.get("status") == 200:
                for it in ((p2_res.get("entity") or {}).get("data")) or []:
                    if isinstance(it, dict) and it.get("title") == "每日签到" and any(b.get("showType")==0 or b.get("button")=="已签到" for b in it.get("buttons") or []):
                        if not sign_tag.startswith("小程序签到+"):
                            sign_tag = "小程序签到(已签)"
                    if isinstance(it, dict) and it.get("title") == "成长值" and it.get("jumpText"):
                        grow_txt = it["jumpText"]

        if grow_txt:
            log(f"📈 当前社区成长值进度: {grow_txt}")
            sign_tag += f" | 成长值:{grow_txt}"

        return sign_tag


# ==================== 主流程 ====================


def reserve(client, task):
    cursor = client.state.execute("insert or ignore into daily values(?,?,?)",
        (client.key, time.strftime("%F"), task))
    client.state.commit()
    return cursor.rowcount == 1



def developer_error(response):
    if any(str(response.get(k)) == "4011" for k in ("code", "status", "errcode")):
        log("❌ TTOCR = 4011：打码暂时错误，")
        log("⏭ 停止本次打码，继续其他任务")
        return True
    return False


def recorded(client, task):
    return bool(client.state.execute(
        "select 1 from daily where uid=? and day=? and task=?",
        (client.key, time.strftime("%F"), task)).fetchone())


def daily(account, ref):
    client = XiaomiCommunityClient(account)
    client.key = sha256_short(client.user_id)
    client.state = state
    if not client.login_app_sso():
        raise SkipAccount("缺少有效登录票据")
    save_cached_session(ref, client.account)
    log("🔍 正在查询今日任务状态")
    client.refresh_daily_task_status()
    status = dict(client.daily_task_done)
    manual = recorded(client, "人工完成")
    labels = []
    points = coins = count = 0
    progress = ""
    tasks = [
        ("每日签到", "App", "App已签", client.task_app_checkin),
        ("拔萝卜", "金币", "已拔萝卜", client.task_carrot_pull),
        ("浏览帖子超过10秒", "浏览", "已浏览", client.task_browse_post_10s),
        ("小程序签到", "小程序", "小程序已签", client.task_wechat_checkin),
    ]
    for name, short, done_label, action in tasks:
        done = manual or status.get(name, False)
        if short == "金币":
            done |= recorded(client, "拔萝卜完成") or any(v for k,v in status.items() if "萝卜" in k)
        label = done_label if done else short+"未确认"
        try:
            if done:
                log("⏭ "+done_label+"，今日已完成")
            elif short == "App" and not os.getenv(TTOCR_ENV_NAME, "").strip():
                label = "App未配置打码"
                log("⏭ App 签到：未配置打码，跳过")
            elif short in ("App","浏览") and name not in status:
                log(f"⚠️ {name}状态未知，跳过")
            elif short == "金币" and not reserve(client, name):
                done, label = True, done_label
                log("⏭ 今日已请求拔萝卜，按已完成统计，不重复提交")
            else:
                if short == "小程序":
                    if not client.login_wechat_sso():
                        raise RuntimeError("小程序登录失败")
                    save_cached_session(ref, client.account)
                result, _, growth = action().partition(" | 成长值:")
                if growth:
                    progress = growth
                award = re.fullmatch(r"(?:App签到|拔萝卜|浏览帖子|小程序签到)\+(\d+)(?:金币)?", result)
                if award and int(award[1]) > 0:
                    value = int(award[1])
                    done = True
                    label = f"{short} +{value}"
                    if short == "金币":
                        coins += value
                    else:
                        points += value
                elif result in ("已拔萝卜","小程序签到(已签)","App签到(已签)","浏览帖子(已完成)"):
                    done, label = True, done_label
                if short == "金币" and done:
                    reserve(client, "拔萝卜完成")
                if short in ("App", "浏览"):
                    time.sleep(1.5)
                    client.refresh_daily_task_status()
                    status.update(client.daily_task_done)
                    if client.daily_task_done.get(name):
                        log(f"✅ {name}复查已完成")
                        if not done:
                            done, label = True, done_label
                    else:
                        log(f"⚠️ {name}复查未确认")
                if not done:
                    log(f"⚠️ {result}")
        except Exception as exc:
            log(f"⚠️ {name}异常 {type(exc).__name__}")
        if short == "金币" and not done and recorded(client, name):
            done, label = True, done_label
            log("📌 拔萝卜已请求，按已完成统计")
        labels.append(label)
        count += int(done)
    icon = "✅" if count == 4 else "⚠️"
    log(f"{icon} 今日任务进度：{count}/4")
    text = f"{icon} {count}/4\n" + " | ".join(labels)
    if progress:
        text += f"\n📈 成长值 {progress}"
    return text, count, points, coins, client.submissions


def main():
    accounts = entries()
    multi = len({server for server, _ in accounts}) > 1
    has_key = bool(os.getenv(TTOCR_ENV_NAME, "").strip())
    print(f"\n{SCRIPT_NAME:=^48}")
    log(f"📋 共获取 {len(accounts)} 个 YYB 账号")
    log("✅ TTOCR 已配置" if has_key else "⚠️ 未配置 TTOCR_APPKEY")
    if not has_key:
        log(KEY_HINT)
    log("🛡️ 已开启每日任务查重及打码保护")
    lines = ["📊 任务执行汇总", ""]
    completed = partial = skipped = failed = points = coins = submits = 0
    if not accounts:
        lines.append("❌ 未配置 YYB_SERVER")
    for index, (server, ref) in enumerate(accounts, 1):
        print(f"\n================ 账号 {index}/{len(accounts)} · YYB {ref} ================")
        try:
            code, info = get_code(server, ref)
            cache_ref = sha256_short(server)+"-"+ref if multi else ref
            text, count, score, money, attempts = login_and_sign(code, info, cache_ref)
            points += score
            coins += money
            submits += attempts
            if count == 4:
                completed += 1
            elif count:
                partial += 1
            else:
                failed += 1
                text = "❌" + text[1:]
        except SkipAccount as exc:
            skipped += 1
            text = "⏭ " + str(exc).split("，")[0]
            log(text+"，跳过全部任务")
        except Exception as exc:
            failed += 1
            text = "❌ " + type(exc).__name__
            log(text)
        lines.extend([f"【账号{index}】{text}", ""])
    part = f"｜部分{partial}" if partial else ""
    lines.extend(["━━━━━━━━━━━━━━━━",
                  f"👤 共{len(accounts)}个账号｜完成{completed}{part}｜跳过{skipped}｜失败{failed}",
                  f"📈 新增成长值 +{points}", f"💰 新增金币 +{coins}", f"🧩 打码提交 {submits} 次"])
    if not has_key:
        lines.extend(["", KEY_HINT])
    body = "\n".join(lines)
    print(body, flush=True)
    send_notification(body)
    return int(not accounts or failed == len(accounts))


if __name__ == "__main__":
    with sqlite3.connect(CACHE_PATH.with_name("mi_daily.sqlite")) as state:
        lock = open(CACHE_PATH.with_name("mi_daily.lock"), "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("已有实例在运行")
        state.executescript("""
            create table if not exists daily(uid,day,task,primary key(uid,day,task));
            create table if not exists posts(pid primary key,touched);
            create table if not exists views(uid,pid,ts,primary key(uid,pid));
            delete from daily where day < date('now','-14 day');
            delete from views where ts < strftime('%s','now')-604800;
        """)
        sys.exit(main())
