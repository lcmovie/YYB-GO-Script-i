#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# cron: @once
# name: 电信口令码12.11
"""
电信公众号口令码兑换（wapact 口令红包）
活动页：https://wapact.189.cn:9001/flcj/index.html?welfareId=<活动ID>


环境变量：
必填 TELEFEN_AUTH：备注#手机号#服务密码#clientType#androidId（与其他电信脚本共用，多账号换行）
可选 DXKLM_CODE：口令码，多个用 | 或 , 或换行分隔（默认「电信年末福利|羊帆电信|福羊添翼」）
     DXKLM_WELFARE_ID：活动ID（默认 6b0d3286a9dc3c1d8cf9dcf9，12月公众号口令码活动）
     DXKLM_SOURCE：渠道码（默认 P201020101）
     DXKLM_CONCURRENCY：并发账号数（默认 3）
     DXKLM_LOOP：轮询轮数（默认 1；每轮间隔随机 3~8 秒，用于口令刚放出时连抢）
     DXKLM_STATE_DIR：状态目录（默认脚本同级 .telecom_code_state）
     DXKLM_FORCE=1：忽略本地成功记录，强制再跑
     DXKLM_NO_NOTIFY=1：不推送通知

依赖：requests、pycryptodome（或 pyDes）。通知复用青龙 notify.py。
本期活动：2026-12-11 至 2026-12-31
仅执行口令核销，不调用 reward/submit；奖励发放及到账以活动方为准。
多个口令逐个核销，按账号和口令分别记录结果，已完成的口令自动跳过。
口令核销后需要在电信app中，我的奖券中，使用该产品，奖品才生效到账。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import secrets
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import requests

CST = timezone(timedelta(hours=8))
LOGIN_URL = "https://fnostelecomlogin.iepose.cn/api/step1_login"
TICKET_URL = "https://appgologin.189.cn:9031/map/clientXML"
BASE = "https://wapact.189.cn:9001"
WELFARE_ID = "6b0d3286a9dc3c1d8cf9dcf9"
SOURCE = "P201020101"
DEFAULT_CODE = "电信年末福利|羊帆电信|福羊添翼"
DES_KEY = b"1234567`90koiuyhgtfrdews"

# TELEFEN_AUTH 记录格式：备注#手机号#服务密码#clientType(含 4 个 # 段)#androidId(16位hex偏移+2)
RECORD_PATTERN = re.compile(
    r"(?P<remark>[^#\r\n]+)#(?P<phone>1[3-9]\d{9})#(?P<password>[^#\r\n]+)#"
    r"(?P<client_type>#[^#\r\n]+#[^#\r\n]+#[^#\r\n]+#)#"
    r"(?P<encoded_id>[2-9:;c-h]{16})"
)
UA_TEMPLATE = "CtClient;{ver};Android;13;{model};{tag}!#!{suffix}"


# ------------------------------------------------------------------ 异常
class TaskError(Exception):
    """统一异常，stage 用于定位失败环节，code 只输出短标识。"""

    def __init__(self, stage: str, code: str):
        self.stage = stage
        self.code = str(code)[:48] if re.fullmatch(r"[A-Za-z0-9_\-\u4e00-\u9fa5]{1,48}", str(code)) else "UNKNOWN"
        super().__init__("%s失败 [%s]" % (stage, self.code))


# ------------------------------------------------------------------ 基础工具
@dataclass(frozen=True)
class Account:
    remark: str = field(repr=False)
    phone: str = field(repr=False)
    password: str = field(repr=False)
    client_type: str = field(repr=False)
    encoded_id: str = field(repr=False)

    @property
    def masked(self) -> str:
        return self.phone[:3] + "****" + self.phone[-4:]

    @property
    def label(self) -> str:
        name = re.sub(r"[\r\n\x00-\x1f]", "", self.remark or "")[:24]
        # 备注里若带手机号/密码，一律替换掉，避免日志泄露
        name = name.replace(self.phone, "账号").replace(self.password, "***")
        return name or self.masked


def encode(value: str) -> str:
    """电信登录名混淆：每字符 +2。"""
    return "".join(chr(ord(c) + 2) for c in str(value))


def des(value: str, decrypt: bool = False) -> str:
    """3DES/CBC/零 IV，与官方 App 一致；解密返回明文，加密返回 hex。"""
    try:
        from Crypto.Cipher import DES3
        from Crypto.Util.Padding import pad, unpad
    except ImportError:  # 老环境只有 pyDes
        import pyDes  # type: ignore

        cipher = pyDes.triple_des(DES_KEY, pyDes.CBC, b"\0" * 8, padmode=pyDes.PAD_PKCS5)
        try:
            return cipher.decrypt(bytes.fromhex(value)).decode("utf-8") if decrypt \
                else cipher.encrypt(value.encode("utf-8")).hex()
        except Exception:
            raise TaskError("加密", "DES_FAILED") from None
    cipher = DES3.new(DES_KEY, DES3.MODE_CBC, b"\0" * 8)  # 低层 API，直接 encrypt/decrypt
    if decrypt:
        return unpad(cipher.decrypt(bytes.fromhex(value)), 8).decode("utf-8")
    return cipher.encrypt(pad(value.encode("utf-8"), 8)).hex()


def build_user_agent(account: Account) -> str:
    """clientType 形如 ##13#华为#16#，取版本与机型拼 App UA。"""
    parts = account.client_type.split("#")
    ver = parts[1] if len(parts) > 1 and parts[1] else "13.5.0"
    model = parts[3] if len(parts) > 3 and parts[3] else "iPhone 13 Pro Max"
    tag = base64.b64encode("".join(secrets.choice("0123456789abcdef") for _ in range(12)).encode()).decode()
    suffix = base64.b64encode("".join(secrets.choice("0123456789abcdef") for _ in range(8)).encode()).decode()
    return UA_TEMPLATE.format(ver=ver, model=model, tag=tag, suffix=suffix)


def parse_accounts(text: str) -> list[Account]:
    """兼容青龙单行 & 拼接与多行两种写法，逐段严格校验。"""
    result, phones = [], set()
    for lineno, line in enumerate(str(text or "").replace("\r", "").split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        pos = 0
        while pos < len(line):
            match = RECORD_PATTERN.match(line, pos)
            if not match:
                raise TaskError("配置", "LINE_%d_FORMAT" % lineno)
            values = match.groupdict()
            raw = "".join(chr(ord(c) - 2) for c in values["encoded_id"])
            if not re.fullmatch(r"[0-9a-f]{16}", raw):
                raise TaskError("配置", "LINE_%d_ANDROID_ID" % lineno)
            if values["phone"] in phones:
                raise TaskError("配置", "LINE_%d_DUPLICATE" % lineno)
            phones.add(values["phone"])
            result.append(Account(**values))
            pos = match.end()
            while pos < len(line) and line[pos].isspace():
                pos += 1
            if pos >= len(line):
                break
            if line[pos] != "&":
                raise TaskError("配置", "LINE_%d_TRAILING" % lineno)
            pos += 1
            while pos < len(line) and line[pos].isspace():
                pos += 1
    if not result:
        raise TaskError("配置", "TELEFEN_AUTH_MISSING")
    return result


def resolve_auth(text: str) -> str:
    """青龙命令行手工运行时 env 不在容器环境里，兜底从数据库取同名变量。"""
    if str(text or "").strip():
        return text
    for db in ("/ql/data/db/database.sqlite", "/ql/data/db/database.sqlite3"):
        if not os.path.isfile(db):
            continue
        try:
            import sqlite3
            conn = sqlite3.connect(db)
            rows = [v for (v,) in conn.execute(
                "select value from Envs where name='TELEFEN_AUTH' and status=0 order by id")]
            conn.close()
        except Exception:
            continue
        if rows:
            return "\n".join(rows)
    return ""


def atomic_json(path: Path, data: dict):
    """先写临时文件再替换，避免中断产生半截 json。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


# ------------------------------------------------------------------ 日志
class Logger:
    def __init__(self):
        self.lines: list[str] = []
        self.lock = threading.Lock()

    def __call__(self, message: str, account: Optional[Account] = None):
        text = str(message)
        if account is not None:
            text = text.replace(account.phone, account.masked).replace(account.password, "***")
        text = re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "手机号", text)          # 兜底脱敏
        text = re.sub(r"[A-Za-z0-9_+/=]{40,}", "[长标识]", text)
        line = "[%s] %s" % (datetime.now(CST).strftime("%m-%d %H:%M:%S"), text)
        with self.lock:
            print(line, flush=True)
            self.lines.append(line)


# ------------------------------------------------------------------ 认证：登录 + 取票
class TokenCache:
    """App 登录 token 缓存。登录桥有频率风控，能复用就不重新密码登录。

    读取时兼容同目录其它电信脚本（dxhyll/dxgy）留下的 app_tokens.json，
    首次运行即可复用既有登录态，避免刚上手就被 3001 拦住。
    """

    def __init__(self, directory: Path):
        self.path = Path(directory) / "app_tokens.json"
        self.lock = threading.Lock()
        self.fallback: list[Path] = [Path(directory) / "app_tokens.json"]
        for other in (".telecom_wheel_state", ".telefen_login", ".telefen_iage_202611"):
            self.fallback.append(Path(__file__).resolve().parent / other / "app_tokens.json")
        self.fallback.append(Path(__file__).resolve().parent / "app_tokens.json")
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self.data = data if isinstance(data, dict) else {}
        except Exception:
            self.data = {}

    def _search(self, account: Account) -> Optional[dict]:
        for path in self.fallback:
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text("utf-8"))
            except Exception:
                continue
            entry = data.get(account.phone) if isinstance(data, dict) else None
            if isinstance(entry, dict) and entry.get("token") and entry.get("userId"):
                return {"token": entry["token"], "userId": str(entry["userId"])}
        return None

    def get(self, account: Account) -> Optional[dict]:
        entry = self.data.get(account.phone)
        if isinstance(entry, dict):
            token, user_id = entry.get("token"), entry.get("userId")
            if isinstance(token, str) and token and user_id:
                return {"token": token, "userId": str(user_id)}
        return self._search(account)

    def put(self, account: Account, login: dict):
        if not login:
            return
        with self.lock:
            self.data[account.phone] = {"token": login["token"], "userId": str(login["userId"])}
            atomic_json(self.path, self.data)


def password_login(account: Account, ua: str) -> dict:
    payload = {
        "phone": account.phone, "password": account.password, "remark": account.remark,
        "clientType": account.client_type, "androidId": account.encoded_id,
        "androidVersion": "13", "userAgent": ua,
    }
    try:
        resp = requests.post(LOGIN_URL, json=payload, timeout=(5, 35), allow_redirects=False)
    except requests.RequestException:
        raise TaskError("登录", "NETWORK") from None
    if resp.status_code != 200:
        raise TaskError("登录", "HTTP_%d" % resp.status_code)
    try:
        data = resp.json()
    except ValueError:
        raise TaskError("登录", "INVALID_JSON") from None
    if data.get("success") is not True:
        if data.get("needVerifyCode"):
            raise TaskError("登录", "MANUAL_VERIFICATION")
        raise TaskError("登录", data.get("resultCode") or "FAILED")
    return {"token": data["token"], "userId": str(data["userId"])}


def exchange_ticket(account: Account, login: dict, ua: str, activity_url: str) -> str:
    """用 App 登录态换一次性 ticket，Url 字段必须带字面量 $ticket$ 占位。"""
    doc = ET.Element("Request")
    header = ET.SubElement(doc, "HeaderInfos")
    fields = {
        "Code": "getSingle",
        "Timestamp": datetime.now(CST).strftime("%Y%m%d%H%M%S"),
        "BroadAccount": "", "BroadToken": "",
        "ClientType": account.client_type,
        "ShopId": "20002", "Source": "110003", "SourcePassword": "Sid98s",
        "Token": login["token"], "UserLoginName": encode(account.phone),
    }
    for key, value in fields.items():
        ET.SubElement(header, key).text = str(value)
    content = ET.SubElement(doc, "Content")
    ET.SubElement(content, "Attach").text = "test"
    field_data = ET.SubElement(content, "FieldData")
    ET.SubElement(field_data, "TargetId").text = des(str(login["userId"]))
    ET.SubElement(field_data, "Url").text = des(activity_url)
    try:
        resp = requests.post(TICKET_URL, data=ET.tostring(doc, encoding="utf-8"),
                             timeout=(5, 20), allow_redirects=False,
                             headers={"Content-Type": "application/xml;charset=UTF-8",
                                      "User-Agent": ua})
    except requests.RequestException:
        raise TaskError("取票", "NETWORK") from None
    if resp.status_code != 200:
        raise TaskError("取票", "HTTP_%d" % resp.status_code)
    match = re.search(r"<Ticket>(.*?)</Ticket>", resp.text, re.S)
    if not match:
        code = re.search(r"<ResultCode>(.*?)</ResultCode>", resp.text)
        raise TaskError("取票", code.group(1) if code else "TICKET_MISSING")
    try:
        ticket = des(match.group(1).strip(), decrypt=True)
    except Exception:
        raise TaskError("取票", "INVALID_TICKET") from None
    if not ticket or len(ticket) > 8192 or re.search(r"[\s\x00-\x1f]", ticket):
        raise TaskError("取票", "INVALID_TICKET")
    return ticket


def obtain_ticket(account: Account, cache: TokenCache, activity_url: str) -> tuple[str, str]:
    """先缓存 token 换票，失败才走密码登录（只登一次，避免触发风控）。"""
    ua = build_user_agent(account)
    cached = cache.get(account)
    note = ""
    if cached:
        try:
            return exchange_ticket(account, cached, ua, activity_url), ua
        except TaskError as exc:
            note = str(exc)  # token 过期/失效，落回密码登录并保留原因
    try:
        login = password_login(account, ua)
    except TaskError as exc:
        if note:
            raise TaskError(exc.stage, "%s|%s" % (exc.code, note)) from None
        raise
    cache.put(account, login)
    return exchange_ticket(account, login, ua, activity_url), ua


# ------------------------------------------------------------------ 活动接口
class ActivitySession:
    """一次活动会话：持 sessionKey/userId 头，接口语义集中在这里。"""

    def __init__(self, ua: str, referer: str, source: str = SOURCE):
        self.http = requests.Session()
        self.source = source
        self.headers = {
            "appType": "02",
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh-Hans;q=0.9",
            "Origin": BASE,
            "Referer": referer,
            "Content-Type": "application/json;charset=utf-8",
            "X-Requested-With": "XMLHttpRequest",
            "sessionKey": "",
            "userId": "",
        }
        self.info: dict = {}

    def _call(self, method: str, path: str, group: str, **kwargs):
        kwargs.setdefault("timeout", (5, 20))
        kwargs["headers"] = dict(self.headers)
        try:
            resp = self.http.request(method, BASE + path, **kwargs)
        except requests.RequestException:
            raise TaskError(group, "NETWORK") from None
        if resp.status_code != 200:
            raise TaskError(group, "HTTP_%d" % resp.status_code)
        try:
            data = resp.json()
        except ValueError:
            raise TaskError(group, "INVALID_JSON") from None
        if not isinstance(data, dict):
            raise TaskError(group, "INVALID_RESPONSE")
        return data

    def dispatch_login(self, ticket: str) -> dict:
        """loginType=1 走 ticket 授权；4 是页面分享 id，两者不通用。"""
        data = self._call("POST", "/yzf/dispatch/login", "活动登录",
                          json={"appType": "02", "authCode": ticket, "loginType": "1"})
        result = data.get("result") or {}
        if data.get("success") is not True or not result.get("sessionKey"):
            raise TaskError("活动登录", data.get("errorCode") or "NO_SESSION")
        self.info = result
        self.headers["sessionKey"] = result["sessionKey"]
        self.headers["userId"] = result["userId"]
        return result

    def welfare(self, welfare_id: str) -> dict:
        data = self._call("GET", "/yzf/welfare/findOne", "活动信息", params={"id": welfare_id})
        if data.get("code") != 0 or not isinstance(data.get("biz"), dict):
            raise TaskError("活动信息", data.get("err") or data.get("code"))
        return data["biz"]

    def code_check(self, code: str, welfare_id: str) -> dict:
        data = self._call("POST", "/yzf/welfare/code/check", "口令校验",
                          json={"code": code, "welfareId": welfare_id, "userId": self.info["userId"]})
        if data.get("code") != 0:
            raise TaskError("口令校验", data.get("err") or data.get("code"))
        biz = data.get("biz") or {}
        if not isinstance(biz, dict):
            raise TaskError("口令校验", "INVALID_RESPONSE")
        return biz

    def code_write_off(self, code: str) -> tuple[int, str]:
        body = {
            "code": code, "userId": self.info["userId"], "mob": self.info["productNo"],
            "provinceCode": self.info["provinceCode"], "provinceName": self.info["province"],
            "cityCode": self.info["cityCode"], "cityName": self.info["city"],
            "isNewUser": str(self.info.get("isNewUser", "0")), "source": self.source,
        }
        data = self._call("POST", "/yzf/code/writeOff", "口令核销", json=body)
        value = data.get("code") if isinstance(data, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise TaskError("口令核销", "INVALID_RESPONSE")
        if isinstance(value, str) and not re.fullmatch(r"-?\d+", value):
            raise TaskError("口令核销", "INVALID_RESPONSE")
        try:
            code_rc = int(value)
        except (TypeError, ValueError):
            raise TaskError("口令核销", "INVALID_RESPONSE") from None
        # 缺失 code 或登录失效不能误当成 code=0 的核销成功。
        if data.get("success") is False:
            raise TaskError("口令核销", data.get("errorCode") or "FAILED")
        return code_rc, str(data.get("err") or "")


# ------------------------------------------------------------------ 状态
class State:
    """按手机号及口令记录结果，兼容旧版单口令成功记录。"""

    def __init__(self, directory: Path, welfare_id: str):
        self.path = Path(directory) / ("%s.json" % welfare_id)
        self.lock = threading.Lock()
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self.data = data if isinstance(data, dict) and "accounts" in data else {}
        except Exception:
            self.data = {}
        self.data.setdefault("version", 1)
        self.data.setdefault("welfare_id", welfare_id)
        self.data.setdefault("accounts", {})

    def get(self, phone: str) -> dict:
        with self.lock:
            return dict(self.data["accounts"].get(phone) or {})

    def put(self, phone: str, entry: dict):
        with self.lock:
            self.data["accounts"][phone] = entry
            atomic_json(self.path, self.data)

    def get_code(self, phone: str, code: str) -> dict:
        record = self.get(phone)
        codes = record.get("codes")
        if isinstance(codes, dict) and isinstance(codes.get(code), dict):
            return dict(codes[code])
        if record.get("code") == code:
            return {k: v for k, v in record.items() if k != "codes"}
        return {}

    def put_code(self, phone: str, code: str, entry: dict):
        with self.lock:
            record = dict(self.data["accounts"].get(phone) or {})
            codes = dict(record.get("codes") or {})
            old_code = record.get("code")
            if old_code and old_code not in codes:
                codes[old_code] = {k: v for k, v in record.items() if k != "codes"}
            saved = dict(entry, code=code)
            codes[code] = saved
            record.update(saved)
            record["codes"] = codes
            self.data["accounts"][phone] = record
            self.data["version"] = 2
            atomic_json(self.path, self.data)


# ------------------------------------------------------------------ 单账号执行
@dataclass
class Outcome:
    account: Account
    status: str = "pending"     # success / done / failed / skipped
    prize: str = ""
    detail: str = ""

    @property
    def text(self) -> str:
        tail = self.prize or self.detail
        return "%s %s%s" % (self.account.label, self.status_text, ("：" + tail) if tail else "")

    @property
    def status_text(self) -> str:
        return {"success": "核销成功", "partial": "部分完成", "done": "已兑换过", "skipped": "跳过",
                "failed": "未成功", "pending": "待定"}.get(self.status, self.status)


def codes_from_rule(rule: str) -> list[str]:
    """活动规则里写着「口令内容：xxx」，运营换口令时规则会同步改，优先采信。"""
    import html as _html
    text = _html.unescape(re.sub(r"<[^>]+>", "", str(rule or "")))
    found = re.findall(r"口令内容[：:]\s*([^\s，。、；;<>]{2,20}?)(?=\d{1,2}[、\.．]|\s|$|<)", text)
    return [c.strip() for c in found if c.strip()]


def parse_time(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text).strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
    except Exception:
        return None


def run_account(account: Account, cfg: "Config", cache: TokenCache, state: State,
                log: Logger) -> Outcome:
    result = Outcome(account)
    if not cfg.force and all(state.get_code(account.phone, code).get("status") in ("success", "done")
                             for code in cfg.codes):
        result.status, result.detail = "done", "所选口令均已完成"
        log("%s 所选口令均已完成，跳过" % account.label, account)
        return result

    activity_url = "%s/flcj/index.html?ticket=$ticket$&welfareId=%s&cmpid=" % (BASE, cfg.welfare_id)
    try:
        ticket, ua = obtain_ticket(account, cache, activity_url)
    except TaskError as exc:
        result.status, result.detail = "failed", str(exc)
        log("%s %s" % (account.label, exc), account)
        return result

    session = ActivitySession(ua, activity_url.replace("$ticket$", ticket), cfg.source)
    try:
        try:
            session.dispatch_login(ticket)
        except TaskError:
            # ticket 一次性：换一张再试一次，仍失败才放弃
            ticket, ua = obtain_ticket(account, cache, activity_url)
            session = ActivitySession(ua, activity_url.replace("$ticket$", ticket), cfg.source)
            session.dispatch_login(ticket)
        log("%s 活动登录成功（%s%s）" % (account.label, session.info.get("province", ""),
                                    session.info.get("city", "")), account)
    except TaskError as exc:
        result.status, result.detail = "failed", str(exc)
        log("%s %s" % (account.label, exc), account)
        return result

    try:
        welfare = session.welfare(cfg.welfare_id)
    except TaskError as exc:
        result.status, result.detail = "failed", str(exc)
        log("%s 活动信息读取失败 %s" % (account.label, exc), account)
        return result

    log("%s 活动：%s（%s 至 %s）" % (account.label, welfare.get("name") or cfg.welfare_id,
                                       welfare.get("startTime", "未知"), welfare.get("endTime", "未知")), account)
    start, end = parse_time(welfare.get("startTime", "")), parse_time(welfare.get("endTime", ""))
    now = datetime.now(CST)
    if end and now > end:
        result.status, result.detail = "skipped", "活动已结束（%s）" % welfare.get("endTime")
        log("%s %s" % (account.label, result.detail), account)
        return result
    if start and now < start:
        result.status, result.detail = "skipped", "活动未开始（%s）" % welfare.get("startTime")
        log("%s %s" % (account.label, result.detail), account)
        return result

    new_successes, already_done, errors = [], [], []
    for code in list(dict.fromkeys(cfg.codes + codes_from_rule(welfare.get("rule", "")))):
        if not cfg.force and state.get_code(account.phone, code).get("status") in ("success", "done"):
            already_done.append(code)
            log("%s 口令[%s]已有完成记录，跳过" % (account.label, code), account)
            continue
        try:
            checked = session.code_check(code, cfg.welfare_id)
        except TaskError as exc:
            errors.append("口令[%s]：%s" % (code, exc))
            log("%s 口令[%s]校验失败 %s" % (account.label, code, exc), account)
            continue
        if checked.get("result") is not True:
            errors.append("口令[%s]无效或已失效" % code)
            log("%s 口令[%s]无效或已失效" % (account.label, code), account)
            continue
        # 核销即完成；奖励由活动自动发放，不主动调用发奖接口。
        try:
            code_rc, code_err = session.code_write_off(code)
        except TaskError as exc:
            errors.append("口令[%s]：%s" % (code, exc))
            log("%s 口令[%s]核销失败 %s" % (account.label, code, exc), account)
            continue
        if code_rc != 0:
            if "已使用" in code_err:
                log("%s 口令[%s]核销提示：%s（视为已兑换过）" % (account.label, code, code_err), account)
                state.put_code(account.phone, code, {"status": "done", "detail": code_err,
                                                     "at": now.strftime("%Y-%m-%d %H:%M:%S")})
                already_done.append(code)
                continue
            log("%s 口令[%s]核销失败：%s" % (account.label, code, code_err), account)
            errors.append("口令[%s]核销失败：%s" % (code, code_err or code_rc))
            continue
        log("%s 口令[%s]核销成功，奖励由活动自动发放" % (account.label, code), account)
        state.put_code(account.phone, code, {"status": "success", "stage": "write_off",
                                            "detail": "口令已核销，奖励由活动自动发放",
                                            "at": now.strftime("%Y-%m-%d %H:%M:%S")})
        new_successes.append(code)

    if errors:
        result.status = "partial" if new_successes or already_done else "failed"
        parts = (["核销成功：" + "、".join(new_successes)] if new_successes else [])
        if already_done:
            parts.append("已完成：" + "、".join(already_done))
        result.detail = "；".join(parts + errors)
    elif new_successes:
        result.status = "success"
        result.detail = "本次核销成功 %d 个口令：%s" % (len(new_successes), "、".join(new_successes))
    else:
        result.status, result.detail = "done", "所选口令均已完成"
    return result


# ------------------------------------------------------------------ 配置
@dataclass
class Config:
    auth: str
    codes: list[str]
    welfare_id: str = WELFARE_ID
    source: str = SOURCE
    concurrency: int = 3
    loop: int = 1
    force: bool = False
    state_dir: Path = Path(__file__).resolve().parent / ".telecom_code_state"
    notify: bool = True


def split_codes(text: str) -> list[str]:
    parts = re.split(r"[|,\n;]+", str(text or ""))
    seen, result = set(), []
    for item in parts:
        value = item.strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


# ------------------------------------------------------------------ 通知
def push_notice(logger: Logger):
    message = "\n".join(logger.lines)
    try:
        import importlib
        try:
            module = importlib.import_module("notify")
        except ImportError:
            import importlib.util
            module = None
            for path in (Path(__file__).resolve().parent / "notify.py",
                         Path("/ql/data/scripts/notify.py"),
                         Path("/ql/scripts/notify.py")):
                if path.is_file():
                    spec = importlib.util.spec_from_file_location("telefen_ql_notify", path)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    break
            if module is None:
                raise ImportError("notify absent")
        module.send("电信口令码兑换", message)
        logger("已调用青龙通知模块")
        return True
    except ImportError:
        logger("未找到青龙 notify.py，结果仅打印")
    except Exception:
        logger("青龙通知发送失败，不影响兑换结果")
    return False


# ------------------------------------------------------------------ 入口
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="电信公众号口令码兑换")
    parser.add_argument("--code", default=os.getenv("DXKLM_CODE", DEFAULT_CODE),
                        help="口令码，多个用 | 或 , 分隔")
    parser.add_argument("--auth", default=os.getenv("TELEFEN_AUTH", ""),
                        help="账号串，默认读 TELEFEN_AUTH")
    parser.add_argument("--welfare-id", default=os.getenv("DXKLM_WELFARE_ID", WELFARE_ID))
    parser.add_argument("--concurrency", type=int,
                        default=int(os.getenv("DXKLM_CONCURRENCY", "3") or 3))
    parser.add_argument("--loop", type=int, default=int(os.getenv("DXKLM_LOOP", "1") or 1),
                        help="轮询轮数，每轮间隔 3~8 秒")
    parser.add_argument("--state-dir", default=os.getenv("DXKLM_STATE_DIR", ""))
    parser.add_argument("--force", action="store_true",
                        default=os.getenv("DXKLM_FORCE", "0") == "1",
                        help="忽略本地成功记录强制再跑")
    parser.add_argument("--no-notify", action="store_true",
                        default=os.getenv("DXKLM_NO_NOTIFY", "0") == "1")
    parser.add_argument("--only", default="", help="只跑指定手机号，逗号分隔，便于单号测试")
    args = parser.parse_args(argv)

    log = Logger()
    auth_text = resolve_auth(args.auth)
    if auth_text is not args.auth and not args.auth:
        log("TELEFEN_AUTH 未注入，已从青龙数据库读取")
    try:
        accounts = parse_accounts(auth_text)
    except TaskError as exc:
        log(str(exc))
        return 2
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        accounts = [a for a in accounts if a.phone in wanted]
        if not accounts:
            log("--only 未匹配到账号")
            return 2

    codes = split_codes(args.code)
    if not codes:
        log("未配置口令码（DXKLM_CODE）")
        return 2

    state_dir = Path(args.state_dir) if args.state_dir else \
        Path(__file__).resolve().parent / ".telecom_code_state"
    cfg = Config(auth=args.auth, codes=codes, welfare_id=args.welfare_id,
                 source=os.getenv("DXKLM_SOURCE", SOURCE).strip() or SOURCE,
                 concurrency=max(1, args.concurrency), loop=max(1, args.loop),
                 force=args.force, state_dir=state_dir,
                 notify=not args.no_notify)
    cache, state = TokenCache(state_dir), State(state_dir, cfg.welfare_id)

    log("电信口令码兑换启动：账号 %d，口令 %s，活动 %s"
        % (len(accounts), "/".join(codes), cfg.welfare_id))
    log("口令核销后需要在电信app中，我的奖券中，使用该产品，奖品才生效到账。")
    outcomes: list[Outcome] = []
    for round_no in range(1, cfg.loop + 1):
        def need_run(phone: str) -> bool:
            if cfg.force:
                return True
            return any(state.get_code(phone, code).get("status") not in ("success", "done")
                       for code in cfg.codes)

        pending = [a for a in accounts if need_run(a.phone)]
        if not pending:
            log("全部账号已兑换，结束轮询")
            break
        if round_no > 1:
            log("第 %d/%d 轮，剩余账号 %d" % (round_no, cfg.loop, len(pending)))
        with ThreadPoolExecutor(max_workers=cfg.concurrency) as pool:
            futures = [pool.submit(run_account, a, cfg, cache, state, log) for a in pending]
            for account, fut in zip(pending, futures):
                try:
                    outcomes.append(fut.result())
                except Exception as exc:  # 单账号异常不影响其它账号
                    log("%s 账号执行异常：%s" % (account.label, type(exc).__name__), account)
                    outcomes.append(Outcome(account, status="failed", detail="执行异常：%s" % type(exc).__name__))
        if round_no < cfg.loop:
            time.sleep(random.uniform(3, 8))

    latest: dict[str, Outcome] = {}
    for item in outcomes:
        latest[item.account.phone] = item
    success = [o for o in latest.values() if o.status == "success"]
    log("完成：本次核销成功 %d / 共 %d" % (len(success), len(accounts)))
    for item in latest.values():
        log("· " + item.text, item.account)
    if cfg.notify:
        push_notice(log)
    return 0 if all(o.status in ("success", "done", "skipped") for o in latest.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
