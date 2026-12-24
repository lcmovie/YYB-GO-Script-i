#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
name: 大融城签到
cron: 25 8 * * *
依赖: requests；通知使用青龙自带 notify.py。
YYB_SERVER: 服务地址@账号ID或OpenID，多账号换行；可直接复用现有变量。
YYB_API_KEY / YYB_PROTOCOL_TOKEN: 启用协议鉴权时配置，二选一
DR_APPID: 可选，小程序登录用 appid，默认 0af4654470625f46bd07b9a2c432b975
DR_APP_SECRET: 可选，app_sign 密钥，默认 AE859F714A309237
DR_BUILDING_ID: 可选，商场ID，默认 80014（大融城）
DR_TOKEN: 可选，已有 access_token 时跳过 YYB 取 code，仅用于单账号调试
DR_NOTIFY: 默认1，设0关闭通知。
DR_IPV4_ONLY: 默认1；规避部分容器AAAA解析失败，设0恢复双栈解析。
DR_TOKEN: 直接填签到抓包里的 Authorization Bearer 值；有效期约1小时，
          过期后若配了 YYB_SERVER 会自动改走 code 续期，未配则提示重新抓取。
"""
import base64
import hashlib
import importlib
import json
import os
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests
import urllib3.util.connection

APP_ID = "wx24d80b0b74d12b46"
BASE = "https://memberv5.imixpark.com"
TITLE = "大融城签到"
APP_KEY_ID = "api.app.member"
APP_SECRET = "AE859F714A309237"
CLIENT_APPID = "0af4654470625f46bd07b9a2c432b975"
BUILDING_ID = "80014"

PATH_TOKEN = "/fzapi/ApiScrmApp/Token/Login"
PATH_QUERY = "/fzapi/ApiScrmCusApp/IMIX/Sign/QueryBsActivitySignInfoIMIX"
PATH_SIGN = "/fzapi/ApiScrmCusApp/IMIX/Sign/DailySignInLineUpIMIX"

# 与 2026-12 抓包保持一致：UnifiedPCWindowsWechat 构建号与 XWEB 版本会随微信客户端升级，
# 服务端据此做小程序环境校验，旧值会导致签到被拒。可按需用 DR_UA / DR_PAGE_VER 覆盖。
MINI_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/144.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781(0x6700143B) NetType/WIFI "
    "MiniProgramEnv/Windows WindowsWechat/WMPF WindowsWechat(0x63090a13) "
    "UnifiedPCWindowsWechat(0xf254210b) XWEB/26318"
)
PAGE_VER = "183"

OK_CODES = {"0", "200", "000000", "200000"}
SIGNED_WORDS = ("已签", "签到成功", "重复签到")
QUEUE_WORDS = ("排队", "已受理", "处理中")


def configure_network():
    # ql2 实测：AF_UNSPEC/AAAA解析EAI_AGAIN，A记录及IPv4 HTTPS正常。
    # 仅影响当前脚本进程；不硬编码IP、不关闭TLS验证。
    if os.getenv("DR_IPV4_ONLY", "1") != "0":
        urllib3.util.connection.allowed_gai_family = lambda: socket.AF_INET


class TaskError(Exception):
    pass


def request(session, method, url, label, **kwargs):
    try:
        response = session.request(method, url, timeout=(10, 35),
                                   allow_redirects=False, **kwargs)
        if response.status_code != 200:
            raise TaskError(f"{label}：HTTP {response.status_code}")
        result = response.json()
        if not isinstance(result, dict):
            raise TaskError(f"{label}：响应格式异常")
        return result
    except (requests.RequestException, ValueError) as exc:
        # 不打印可能含 URL、凭据或个人信息的原始异常及服务端原文。
        detail = str(exc)
        reason = "DNS解析失败" if "NameResolutionError" in detail or "Failed to resolve" in detail else type(exc).__name__
        raise TaskError(f"{label}：网络或JSON异常（{reason}）") from None


def parse_entry(line):
    if "@" not in line:
        raise TaskError("YYB_SERVER 格式应为 服务地址@账号标识")
    server, ref = (part.strip() for part in line.rsplit("@", 1))
    if not server.startswith(("http://", "https://")):
        server = "http://" + server
    u = urlsplit(server)
    if not u.hostname or not ref or u.query or u.fragment or u.username:
        raise TaskError("YYB_SERVER 地址或账号标识无效")
    return server.rstrip("/"), ref


def deep_find(value, *keys):
    """在任意层级的响应里取第一个命中的字段，兼容服务端字段位置变动。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys and item not in (None, "", []):
                return item
        for item in value.values():
            if isinstance(item, (dict, list)):
                found = deep_find(item, *keys)
                if found not in (None, "", []):
                    return found
    elif isinstance(value, list):
        for item in value:
            found = deep_find(item, *keys)
            if found not in (None, "", []):
                return found
    return None


def flag_of(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "y", "yes", "signed"}


def jwt_exp(token, skew=0):
    """返回 JWT 的 exp 时间戳；无法解析返回 None。skew 为提前量（秒）。"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        exp = int(claims["exp"])
        return exp - skew
    except Exception:
        return None


def normalize_token(value):
    """兼容 'Bearer xxx' 与 'xxx' 两种填法。"""
    value = value.strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


class Darongcheng:
    def __init__(self, server, ref):
        self.server, self.ref = server, ref
        self.appid = os.getenv("DR_APPID", "").strip() or CLIENT_APPID
        self.secret = os.getenv("DR_APP_SECRET", "").strip() or APP_SECRET
        self.building = os.getenv("DR_BUILDING_ID", "").strip() or BUILDING_ID
        self.ua = os.getenv("DR_UA", "").strip() or MINI_UA
        self.page_ver = os.getenv("DR_PAGE_VER", "").strip() or PAGE_VER
        self.yyb = requests.Session()
        self.yyb.trust_env = False
        self.web = requests.Session()
        self.web.headers.update({
            "content-type": "application/json",
            "buildingid": self.building,
            "xweb_xhr": "1",
            "Referer": f"https://servicewechat.com/{APP_ID}/{self.page_ver}/page-frame.html",
            "User-Agent": self.ua,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })

    def close(self):
        self.yyb.close()
        self.web.close()

    def yyb_call(self, endpoint, **extra):
        headers = {
            "Content-Type": "application/json"
        }
        api_key = os.getenv("YYB_API_KEY", "").strip() or os.getenv("YYB_PROTOCOL_TOKEN", "").strip()
        if api_key:
            headers["Authorization"] = api_key if " " in api_key else "Bearer " + api_key
        body = request(self.yyb, "POST", self.server + "/wxapp/" + endpoint,
                       "YYB " + endpoint,
                       json={"ref": self.ref, "app_id": APP_ID, **extra}, headers=headers)
        result = (body.get("data") or {}).get("result")
        if body.get("code") != 0 or not isinstance(result, dict):
            raise TaskError(f"YYB {endpoint}失败，请检查账号授权及YYB日志")
        return result

    @staticmethod
    def _ok(body):
        success = body.get("success")
        if isinstance(success, bool):
            return success
        code = body.get("code")
        if code is None:
            return "data" in body
        return str(code).strip() in OK_CODES

    @staticmethod
    def _message(body):
        for key in ("msg", "message", "errmsg", "errorMsg", "error_msg"):
            text = body.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()[:80]
        return "业务请求失败，请检查小程序登录/授权/活动状态"

    def api(self, method, path, _retry_auth=True, with_meta=False, **kwargs):
        label = path.split("/")[-1]
        body = request(self.web, method, BASE + path, path, **kwargs)
        if not self._ok(body):
            msg = self._message(body)
            # 服务端可能在本地 exp 尚未到期时就判令牌失效（风控/授权刷新/服务端时间差）。
            # 配了 YYB_SERVER 时强制用新 code 续期一次再重试，避免整脚本因一枚旧 token 失败。
            if (_retry_auth and os.getenv("YYB_SERVER", "").strip()
                    and any(w in msg for w in ("未授权", "授权已失效", "登录", "token", "1106"))):
                self.ensure_token(force=True)
                return self.api(method, path, _retry_auth=False, with_meta=with_meta, **kwargs)
            raise TaskError(f"{label}：{msg}")
        data = body.get("data")
        if data is None:
            raise TaskError(f"{label}：响应 data 为空")
        if with_meta:
            return data, body.get("timestamp")
        return data

    def token(self, code):
        # app_sign = md5(按字典序拼接的明文参数)，服务端校验时间窗，过期即失败。
        app_time = datetime.now().strftime("%Y%m%d%H%M%S")
        plain = (f"app_id={APP_KEY_ID}&app_secret={self.secret}&app_time={app_time}"
                 f"&appid={self.appid}&jscode={code}&roles=member&source=wx")
        app_sign = hashlib.md5(plain.encode("utf-8")).hexdigest().upper()
        headers = {
            "app_sign": app_sign,
            "app_time": app_time,
            "app_id": APP_KEY_ID,
            "xweb_xhr": "1",
            "content-type": "application/json",
            "User-Agent": self.ua,
            "Accept": "*/*",
            "Referer": f"https://servicewechat.com/{APP_ID}/{self.page_ver}/page-frame.html",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }
        body = request(self.web, "POST", BASE + PATH_TOKEN, "Token/Login", headers=headers,
                       json={"source": "wx", "roles": "member",
                             "appid": self.appid, "jscode": code})
        access = deep_find(body.get("data"), "access_token", "accessToken")
        if not isinstance(access, str) or not access.strip():
            raise TaskError(f"登录未返回access_token（{self._message(body)}）")
        self.web.headers.update({"Authorization": "Bearer " + access.strip()})
        return access.strip()

    def info(self):
        # 同一账号的积分、签到状态、排队描述都在这一个接口里。
        data, ts = self.api("POST", PATH_QUERY, with_meta=True, json={})
        if not isinstance(data, dict):
            raise TaskError("签到信息格式异常")
        score = deep_find(data, "member_current_bonus", "memberCurrentBonus", "bonus", "point")
        desc = deep_find(data, "orderstatusdesc", "statusDesc", "statusdesc", "signStatusDesc")
        # 今日签到状态的权威来源是 sign_calendar 中「服务端当天」那一条 is_sign。
        # 两个坑：
        #   1) 不能用 deep_find 全局找 is_sign，会命中历史某天的 "1" 而误判已签、从不提交 POST；
        #   2) memberinfo.istodaysign 在签到成功后仍可能滞后返回 false，不能单独作为否定依据。
        # 服务端 timestamp 与 sign_calendar 同源，用它取当天日期可避开本机/服务端时钟偏移。
        try:
            server_date = datetime.fromtimestamp(float(ts) / 1000).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OverflowError, OSError):
            server_date = datetime.now().strftime("%Y-%m-%d")
        signed = None
        if isinstance(data.get("sign_calendar"), list):
            for item in data["sign_calendar"]:
                if isinstance(item, dict) and item.get("calendar_date") == server_date:
                    value = item.get("is_sign", item.get("istodaysign"))
                    if value is not None:
                        signed = flag_of(value)
                    break
        if not signed:
            # 日历无当天记录时再看 memberinfo.istodaysign；只在明确为 true 时采信。
            member = data.get("memberinfo")
            if isinstance(member, dict):
                for key in ("istodaysign", "is_today_sign", "isTodaySign"):
                    if key in member and member[key] is not None:
                        if flag_of(member[key]):
                            signed = True
                        break
        if not signed:
            signed = flag_of(deep_find(data, "issign", "signflag", "signFlag", "isSignin"))
        text = str(desc or "")
        if not signed and any(word in text for word in SIGNED_WORDS):
            signed = True
        return {"score": score, "desc": text, "signed": signed}

    def sign(self):
        error = None
        try:
            data = self.api("POST", PATH_SIGN, json={})
        except TaskError as exc:
            # 已签到/重复签到也走异常分支，交给复查判定，不盲目重提。
            error, data = exc, {}
        text = str(deep_find(data, "orderstatusdesc", "statusDesc", "statusdesc") or "")
        # 服务端明确回“请勿重复签到”时，判定为当日已签，不再二次提交。
        if error and any(word in str(error) for word in SIGNED_WORDS):
            return "今日已签到"
        if any(word in text for word in QUEUE_WORDS):
            return "签到成功（排队签到中）"
        # 签到POST超时也只查询结果，不重复提交。
        after = self.info()
        if after["signed"]:
            return "签到成功（已复查）"
        raise TaskError(str(error) if error else f"签到后状态未变为已签到（{text or '无状态描述'}）")

    def ensure_token(self, force=False):
        """优先用 DR_TOKEN；无/过期/服务端拒绝时回退 YYB code 换取新令牌。"""
        if not force:
            raw = os.getenv("DR_TOKEN", "").strip()
            access = normalize_token(raw) if raw else ""
            if access:
                exp = jwt_exp(access, skew=60)
                if exp is None or time.time() < exp:
                    self.web.headers.update({"Authorization": "Bearer " + access})
                    return
                # 静态令牌已过期/即将过期：有 YYB 就自动续期，否则给出明确指引。
                if not os.getenv("YYB_SERVER", "").strip():
                    deadline = datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M:%S") if isinstance(exp, int) else "已过期"
                    raise TaskError(
                        f"DR_TOKEN 已过期（{deadline}）；请重新抓包更新 DR_TOKEN，或配置 YYB_SERVER 自动续期"
                    )
        code = self.yyb_call("getCode").get("code")
        if not isinstance(code, str) or not code.strip():
            raise TaskError("YYB未返回有效的wx.login code")
        self.token(code)

    def run(self):
        self.ensure_token()

        before = self.info()
        if before["signed"]:
            status = "今日已签到"
        else:
            status = self.sign()

        try:
            points = self.info()["score"]
            # 实测刚签到时可能暂返0，稍后查询恢复实际余额。
            if not before["signed"] and points in (0, "0", None):
                for delay in (2, 4):
                    time.sleep(delay)
                    points = self.info()["score"]
                    if points not in (0, "0", None):
                        break
            if isinstance(points, (int, float)) and not isinstance(points, bool):
                status += f"，当前积分：{points}"
                if not before["signed"] and points == 0:
                    status += "（接口可能尚未更新，请稍后查看）"
            elif isinstance(points, str) and points.strip():
                status += f"，当前积分：{points.strip()}"
            else:
                status += "，积分格式无法识别"
        except TaskError:
            status += "，积分查询失败"
        return status


def notify(message):
    if os.getenv("DR_NOTIFY", "1") == "0":
        return
    for folder in (Path(__file__).resolve().parent, Path("/ql/data/scripts"), Path("/ql/scripts")):
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
    try:
        importlib.import_module("notify").send(TITLE, message)
        print("青龙通知模块调用完成（送达情况以通知渠道为准）")
    except Exception as exc:
        print(f"青龙通知不可用或调用失败（{type(exc).__name__}），不影响签到结果")


def main():
    configure_network()
    lines = [x.strip() for x in os.getenv("YYB_SERVER", "").splitlines() if x.strip()]
    # 仅用 DR_TOKEN 单账号调试时，没有 YYB_SERVER 也要能跑；占位 server 不会被访问。
    if not lines and os.getenv("DR_TOKEN", "").strip():
        lines = ["http://local.invalid@token"]
    results, failed = [], False
    if not lines:
        results.append("未配置 YYB_SERVER")
        failed = True
    for index, line in enumerate(lines, 1):
        client = None
        try:
            client = Darongcheng(*parse_entry(line))
            result = client.run()
        except TaskError as exc:
            result, failed = str(exc), True
        except Exception as exc:
            result, failed = f"处理异常（{type(exc).__name__}）", True
        finally:
            if client:
                client.close()
        results.append(f"账号{index}：{result}")
        print(results[-1])
    if not lines:
        print(results[0])
    notify("\n".join(results))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
