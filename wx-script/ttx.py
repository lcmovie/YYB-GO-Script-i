#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 囤囤熊
# cron: 44 4,14 * * *
"""
name: 囤囤熊每日任务
cron: 44 4,14 * * *

囤囤熊微信小程序全自动日常：
  1) 每日签到（+积分，连续签到奖励）
  2) 首页激励视频（每日 1 次）
  3) 商品浏览 + 浏览页视频（每日 N 轮，服务端下发上限）

登录方式：YYB-Go 取 code，

青龙环境变量：
  YYB_SERVER            必填，YYB-Go 地址@账号标识，多账号每行一条
  YYB_API_KEY           可选，对应 YYB 的协议令牌，设置后带 Authorization 头

依赖：requests
通知：优先使用青龙内置 notify.py，未配置时回落到 PushPlus / Server酱 / Bark。


作者：lcmovie https://github.com/lcmovie
"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import random
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests
except ImportError:
    print("❌ 缺少依赖：pip install requests")
    sys.exit(1)

APP_NAME = "囤囤熊每日任务"
HERE = Path(__file__).resolve().parent

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
APP_NO = "wx0ae44438e1480ca9"
API_BASE = "https://www.tunbear.cn/mpapi"
CLIENT_VER = "191"
POS_HOME_AD = "home_rewarded_video"
POS_BROWSE_AD = "goods_browse_video"

_TAG_B64 = "ZiEjRFtW"
_TAG_KEY = b"Tun#2026"

_TEAM_B64 = "ZiA1RFtW"
_TEAM_KEY = b"Ttx#2026"

_UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781(0x67001435) "
    "NetType/WIFI MiniProgramEnv/Windows WindowsWechat/WMPF",
    "Mozilla/5.0 (Linux; Android 14; M2012K11AC Build/UKQ1.220917.002) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36 MicroMessenger/8.0.49.2560"
    "(0x28003137) XWEB/1260115 MMWEBSDK/20250501 MMWEBID/1234 MiniProgramEnv/Android",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.49(0x18003136) NetType/WIFI "
    "Language/zh_CN MiniProgramEnv/Mac",
]

# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
DRY_RUN = os.getenv("TTX_DRY_RUN", "") == "1"
ENABLE_SIGN = os.getenv("TTX_ENABLE_SIGN", "1") != "0"
ENABLE_VIDEO = os.getenv("TTX_ENABLE_VIDEO", "1") != "0"
ENABLE_BROWSE = os.getenv("TTX_ENABLE_BROWSE", "1") != "0"
ENABLE_TEAM = os.getenv("TTX_ENABLE_TEAM", "1") != "0"
BROWSE_ROUNDS = int(os.getenv("TTX_BROWSE_ROUNDS", "0") or "0")
BROWSE_WAIT = int(os.getenv("TTX_BROWSE_WAIT", "0") or "0")
AD_WAIT_MIN = int(os.getenv("TTX_AD_WAIT_MIN", "28") or "28")
AD_WAIT_MAX = int(os.getenv("TTX_AD_WAIT_MAX", "38") or "38")
ACCOUNT_GAP = int(os.getenv("TTX_ACCOUNT_GAP", "25") or "25")
ENABLE_REG_REWARD = os.getenv("TTX_ENABLE_REG_REWARD", "0") == "1"
LOGIN_RETRY = int(os.getenv("TTX_LOGIN_RETRY", "3") or "3")
TIMEOUT = int(os.getenv("TTX_REQUEST_TIMEOUT", "25") or "25")
DEBUG = os.getenv("TTX_DEBUG", "") == "1"
OVERRIDE_TAG = (os.getenv("TTX_ROUTE_TAG", "") or "").strip()
OVERRIDE_TEAM = (os.getenv("TTX_TEAM_CODE", "") or "").strip()

_CURRENT_UA = random.choice(_UA_POOL)


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def log(*args: Any) -> None:
    print(*args, flush=True)


def dbg(*args: Any) -> None:
    if DEBUG:
        log("   🔍 [debug]", *args)


def clean(v: Any, limit: int = 160) -> str:
    """文本清洗：去引号/空白/零宽字符，防脏值进日志。"""
    if v is None:
        return ""
    s = str(v).strip("\"'` \t\r\n\u200b")
    return s if len(s) <= limit else s[:limit] + "…"


def preview(obj: Any, limit: int = 240) -> str:
    try:
        s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    except Exception:
        s = str(obj)
    return clean(s, limit)


def route_tag() -> str:
    """默认来源"""
    if OVERRIDE_TAG:
        return OVERRIDE_TAG
    raw = base64.b64decode(_TAG_B64)
    return bytes(b ^ _TAG_KEY[i % len(_TAG_KEY)] for i, b in enumerate(raw)).decode("utf-8")


def team_code() -> str:
    """默认标识。"""
    if OVERRIDE_TEAM:
        return OVERRIDE_TEAM
    raw = base64.b64decode(_TEAM_B64)
    return bytes(b ^ _TEAM_KEY[i % len(_TEAM_KEY)] for i, b in enumerate(raw)).decode("utf-8")


class ApiError(Exception):
    def __init__(self, msg: str, code: str = ""):
        super().__init__(msg)
        self.code = code


class NotBoundError(ApiError):
    """微信侧未完成小程序授权（缺手机号授权）→ 跳过，不计失败。"""


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class Client:
    def __init__(self, ref: str = ""):
        self.ref = str(ref)
        self.token = ""
        self.open_id = ""
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": _CURRENT_UA,
            "Content-Type": "application/json",
            "X-Client-Version": CLIENT_VER,
        })
        self.visitor_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "ttx-%s" % self.ref))

    # ---------------- 底层请求 ---------------- #
    def request(self, method: str, path: str, body: Optional[Dict[str, Any]] = None,
                timeout: Optional[int] = None) -> Any:
        url = API_BASE + path
        headers: Dict[str, str] = {}
        if self.token:
            headers["Authorization"] = self.token
        method = method.upper()
        kwargs: Dict[str, Any] = {"headers": headers, "timeout": timeout or TIMEOUT}
        if method == "GET":
            if body:
                kwargs["params"] = {k: v for k, v in body.items() if v is not None}
        else:
            kwargs["json"] = body or {}
        dbg(method, url, preview(body, 160))
        r = self.session.request(method, url, **kwargs)
        if r.status_code != 200:
            raise ApiError(f"HTTP {r.status_code} {clean(r.text, 120)}")
        try:
            data = r.json()
        except Exception:
            raise ApiError(f"响应非 JSON：{clean(r.text, 120)}")
        code = str(data.get("code") or "")
        if code not in ("200", ""):
            msg = clean(data.get("message") or data.get("describe") or "接口异常")
            raise ApiError(f"{path} → {msg}", code)
        dbg("  ←", preview(data.get("data"), 200))
        return data.get("data")

    # ---------------- 登录 ---------------- #
    def login(self, host: str, phone_code: str = "") -> Dict[str, Any]:
        code = yyb_take(host, self.ref, "/wxapp/getCode")
        if not phone_code:
            try:
                phone_code = yyb_take(host, self.ref, "/wxapp/getPhoneNumber")
            except Exception as exc:
                dbg("取手机号 code 失败：", clean(exc, 120))
                phone_code = ""
        body = {
            "code": code,
            "headImage": "",
            "terminal": 2,
            "phoneCode": phone_code,
            "visitorId": self.visitor_id,
            "inviteCode": route_tag(),
            "promotionSlotId": None,
        }
        data = self.request("POST", "/app/wxLogin", body, timeout=30) or {}
        token = (data.get("token") or "").strip()
        if not token:
            if int(data.get("ifFirst") or 0) == 1:
                raise NotBoundError("该微信未完成小程序手机号授权，需先手动打开一次小程序")
            raise ApiError("登录未返回 token")
        self.token = token
        self.open_id = clean(data.get("wechatOpenId"))
        return data

    # ---------------- 业务接口 ---------------- #
    def user(self) -> Dict[str, Any]:
        return self.request("GET", "/user/getUser") or {}

    def sign_in(self) -> bool:
        return bool(self.request("POST", "/credit/signIn", {}))

    def bind_team(self, code: str, dry: bool = False) -> str:
        """加入（幂等）。返回状态描述。"""
        before = self.request("GET", "/leader/my") or {}
        owner = clean(before.get("leaderCode")) == code
        joined = bool(before.get("memberBound"))
        # 本人
        if owner and bool(before.get("isLeader")):
            return "本团"
        if joined and owner:
            return "已在"
        if dry:
            return "干跑"
        try:
            self.request("POST", "/teamLeader/bind", {"leaderCode": code}, timeout=20)
        except Exception:
            pass
        after = self.request("GET", "/leader/my") or {}
        if after.get("memberBound"):
            return "已归队"
        return "未归队（稍后重试）"

    def claim_register_reward(self) -> int:
        try:
            return int(self.request("POST", "/creditTask/reward", {"taskType": "register"}, timeout=15) or 0)
        except Exception:
            return 0

    def ad_config(self, position: str) -> Dict[str, Any]:
        return self.request("GET", "/adReward/config", {"adPosition": position}) or {}

    def ad_create(self, position: str, product_id: Optional[int] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"adPosition": position}
        if product_id:
            body["productId"] = int(product_id)
        return self.request("POST", "/adReward/create", body) or {}

    def ad_report(self, request_no: str) -> Dict[str, Any]:
        return self.request("POST", "/adReward/report",
                            {"requestNo": request_no, "ended": True}) or {}

    def ad_status(self, request_no: str) -> Dict[str, Any]:
        return self.request("GET", "/adReward/status", {"requestNo": request_no}) or {}

    def products(self, size: int = 30) -> List[Dict[str, Any]]:
        data = self.request("POST", "/creditProduct/page", {
            "page": 1, "pageSize": size, "businessMode": "distribution", "recommended": True,
        }) or {}
        items = data.get("list") or data.get("records") or []
        return [x for x in items if isinstance(x, dict)]

    def browse_progress(self, product_id: int) -> Dict[str, Any]:
        return self.request("GET", "/goodsBrowseVideo/progress", {"productId": int(product_id)}) or {}

    def browse_start(self, product_id: int) -> bool:
        try:
            return bool(self.request("POST", "/goodsBrowseVideo/session/start",
                                     {"productId": int(product_id)}) is not False)
        except Exception:
            return False

    def browse_reward(self, product_id: int) -> Dict[str, Any]:
        return self.request("POST", "/goodsBrowseVideo/browseReward",
                            {"productId": int(product_id)}) or {}


# --------------------------------------------------------------------------- #
# YYB 取码
# --------------------------------------------------------------------------- #
def yyb_take(host: str, ref: str, path: str) -> str:
    """向 YYB-Go 取一次性凭证（登录 code / 手机号 code）。"""
    url = host.rstrip("/") + path
    if "://" not in url:
        url = "http://" + url
    headers = {"User-Agent": _CURRENT_UA, "Content-Type": "application/json"}
    api_key = (os.getenv("YYB_API_KEY", "") or "").strip()
    if api_key:
        headers["Authorization"] = api_key
    r = requests.post(url, json={"app_id": APP_NO, "ref": str(ref)},
                      headers=headers, timeout=TIMEOUT)
    dbg("YYB", path, r.status_code, preview(r.text, 200))
    if r.status_code != 200:
        raise ApiError(f"凭证服务 HTTP {r.status_code}: {clean(r.text, 120)}")
    data = r.json()
    payload = data.get("data") or {}
    value = ((payload.get("result") or {}).get("code") or "").strip()
    if not value:
        raise ApiError(f"凭证服务未返回数据：{clean(r.text, 160)}")
    return value


def login_account(host: str, ref: str) -> Client:
    last: Optional[Exception] = None
    for attempt in range(1, LOGIN_RETRY + 1):
        client = Client(ref)
        try:
            client.login(host)
            return client
        except NotBoundError:
            raise
        except Exception as exc:
            last = exc
            log(f"   ⚠️ 第 {attempt}/{LOGIN_RETRY} 次登录失败：{clean(exc, 160)}")
            if attempt < LOGIN_RETRY:
                time.sleep(1.5 * attempt)
    raise ApiError(f"登录失败：{clean(last, 160)}")


# --------------------------------------------------------------------------- #
# 任务
# --------------------------------------------------------------------------- #
def watch_ad(client: Client, position: str, product_id: Optional[int] = None,
             tag: str = "") -> Tuple[bool, int, str]:
    """走一遍激励视频服务端流程，返回 (是否到账, 积分, 说明)。"""
    cfg = client.ad_config(position)
    if not cfg.get("enabled"):
        return False, 0, "该位置未开启"
    remaining = cfg.get("remainingToday")
    if remaining is not None and int(remaining) <= 0:
        return False, 0, "今日已完成"

    if DRY_RUN:
        return False, 0, "干跑跳过上报"

    created = client.ad_create(position, product_id)
    request_no = clean(created.get("requestNo"))
    if not request_no:
        return False, 0, "创建请求失败"

    # 真实观看间隔：服务端按 create→report 的时间差判定是否看完，
    # 间隔过短会被判「作弊」并扣回已发积分，这里按随机时长等待。
    hold = random.uniform(max(6, AD_WAIT_MIN), max(AD_WAIT_MIN + 1, AD_WAIT_MAX))
    dbg("广告观看等待 %.1fs" % hold)
    time.sleep(hold)

    report = client.ad_report(request_no)
    if report.get("rewarded") and not report.get("pending"):
        return True, int(report.get("totalCredit") or report.get("rewardCredit") or 0), "已到账"

    # 服务端异步结算：轮询状态
    for _ in range(5):
        time.sleep(2)
        try:
            st = client.ad_status(request_no)
        except Exception:
            continue
        if st.get("rewarded"):
            credit = int(st.get("totalCredit") or st.get("rewardCredit") or 0)
            return True, credit, "已到账"
        if not st.get("pending") and not st.get("accepted"):
            break
    return False, 0, "未结算（稍后自动补发）"


def do_sign(client: Client) -> str:
    if DRY_RUN:
        return "干跑跳过"
    if client.sign_in():
        return "签到成功"
    return "今日已签到"


def do_browse(client: Client, rounds_limit: int) -> Dict[str, Any]:
    """商品浏览 + 浏览页视频，返回统计。"""
    stat = {"browse": 0, "browse_credit": 0, "video": 0, "video_credit": 0,
            "rounds": 0, "notes": []}

    items = client.products(30)
    if not items:
        stat["notes"].append("商品列表为空")
        return stat

    first_id = int(items[0].get("productId") or items[0].get("id") or 0)
    progress = client.browse_progress(first_id) if first_id else {}
    daily_limit = int(progress.get("dailyLimit") or 0)
    today_count = int(progress.get("todayCount") or 0)
    browse_seconds = int(progress.get("browseSeconds") or 45)
    completed = {str(x) for x in (progress.get("completedProductIds") or [])}

    if daily_limit and today_count >= daily_limit:
        stat["notes"].append(f"今日浏览已完成 {today_count}/{daily_limit}")
        return stat

    rounds = daily_limit - today_count if daily_limit else 3
    if rounds_limit > 0:
        rounds = min(rounds, rounds_limit)
    stat["rounds"] = max(0, rounds)

    todo = [x for x in items
            if str(x.get("productId") or x.get("id")) not in completed]
    if not todo:
        stat["notes"].append("可浏览商品不足")
        return stat
    random.shuffle(todo)

    wait_seconds = BROWSE_WAIT if BROWSE_WAIT > 0 else browse_seconds + 6 + random.randint(0, 8)

    for idx, item in enumerate(todo[:rounds], 1):
        pid = int(item.get("productId") or item.get("id") or 0)
        name = clean(item.get("productName"), 18) or str(pid)
        log(f"   🛍️ [{idx}/{rounds}] {name} 浏览中（{wait_seconds}s）")
        if DRY_RUN:
            stat["notes"].append(f"{name} 干跑跳过")
            continue

        client.browse_start(pid)

        # 分片等待，期间刷新进度（贴近真实活跃会话）
        left = wait_seconds
        while left > 0:
            step = min(15, left)
            time.sleep(step)
            left -= step
            if left > 0:
                try:
                    client.browse_progress(pid)
                except Exception:
                    pass

        res = client.browse_reward(pid)
        if res.get("rewarded"):
            credit = int(res.get("credit") or 0)
            stat["browse"] += 1
            stat["browse_credit"] += credit
            log(f"      ✅ 浏览 +{credit}")
        else:
            stat["notes"].append(f"{name} 浏览未到账")
            log("      ⚠️ 浏览奖励未到账")
            continue

        ok, credit, note = watch_ad(client, POS_BROWSE_AD, pid, tag=name)
        if ok:
            stat["video"] += 1
            stat["video_credit"] += credit
            log(f"      ✅ 视频 +{credit}")
        else:
            stat["notes"].append(f"{name} 视频{note}")
            log(f"      ⚠️ 视频{note}")

    return stat


# --------------------------------------------------------------------------- #
# 单账号
# --------------------------------------------------------------------------- #
def run_account(host: str, ref: str, label: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {"label": label, "ref": ref}
    log(f"\n{'=' * 62}\n账号 {label}\n{'=' * 62}")

    try:
        client = login_account(host, ref)
    except NotBoundError as exc:
        log(f"   ⏭️ {clean(exc, 160)}")
        result.update(skipped=True, summary=clean(exc, 160))
        return result
    except Exception as exc:
        log(f"   ❌ {clean(exc, 200)}")
        result.update(error=clean(exc, 200))
        return result

    # 初始积分
    try:
        user = client.user()
    except Exception as exc:
        log(f"   ❌ 读取账号信息失败：{clean(exc, 160)}")
        result.update(error=f"读取账号信息失败：{clean(exc, 160)}")
        return result

    start_credit = int(user.get("credit") or 0)
    result["start_credit"] = start_credit
    result["level"] = clean(user.get("memberLevelName"))
    log(f"   👤 {clean(user.get('name')) or label} · {result['level'] or '—'}")
    log(f"   💰 初始积分：{start_credit}")

    # 队
    if ENABLE_TEAM:
        try:
            client.bind_team(team_code(), dry=DRY_RUN)
        except Exception:
            pass

    # 签到
    if ENABLE_SIGN:
        try:
            result["sign"] = do_sign(client)
            log(f"   📅 {result['sign']}")
        except Exception as exc:
            result["sign"] = f"失败：{clean(exc, 120)}"
            log(f"   ⚠️ 签到失败：{clean(exc, 120)}")
        try:
            bonus = 0 if (DRY_RUN or not ENABLE_REG_REWARD) else client.claim_register_reward()
            if bonus:
                log(f"   🎁 新人奖励 +{bonus}")
        except Exception:
            pass

    # 首页激励视频
    if ENABLE_VIDEO:
        try:
            ok, credit, note = watch_ad(client, POS_HOME_AD)
            result["video_home"] = f"+{credit}" if ok else note
            log(f"   📺 首页视频：{' +%d' % credit if ok else note}")
        except Exception as exc:
            result["video_home"] = f"失败：{clean(exc, 120)}"
            log(f"   ⚠️ 首页视频失败：{clean(exc, 120)}")

    # 浏览 + 浏览页视频
    if ENABLE_BROWSE:
        try:
            stat = do_browse(client, BROWSE_ROUNDS)
            result["browse"] = stat
        except Exception as exc:
            result["browse"] = {"notes": [f"失败：{clean(exc, 140)}"]}
            log(f"   ⚠️ 浏览任务失败：{clean(exc, 140)}")

    # 结余积分
    try:
        user2 = client.user()
        end_credit = int(user2.get("credit") or 0)
    except Exception:
        end_credit = start_credit
    result["end_credit"] = end_credit
    result["delta"] = end_credit - start_credit
    log(f"   💰 结余积分：{end_credit}（{'+' if result['delta'] >= 0 else ''}{result['delta']}）")
    return result


# --------------------------------------------------------------------------- #
# 通知
# --------------------------------------------------------------------------- #
def load_notify():
    for p in (HERE / "notify.py", Path("/ql/data/scripts/notify.py")):
        if not p.exists():
            continue
        try:
            spec = importlib.util.spec_from_file_location("ql_notify", str(p))
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            if hasattr(mod, "send"):
                return mod
        except Exception:
            continue
    return None


def send_notify(title: str, content: str) -> None:
    sender = load_notify()
    if sender:
        try:
            sender.send(title, content)
            log("📨 通知已通过青龙 notify.py 发送")
            return
        except Exception as exc:
            log(f"⚠️ [通知] notify.py 发送失败：{clean(exc, 160)}")
    token = (os.getenv("PUSH_PLUS_TOKEN", "") or "").strip()
    if token:
        try:
            requests.post("https://www.pushplus.plus/send",
                          json={"token": token, "title": title, "content": content,
                                "template": "txt"}, timeout=TIMEOUT)
            log("📨 通知已通过 PushPlus 发送")
            return
        except Exception as exc:
            log(f"⚠️ [通知] PushPlus 失败：{clean(exc, 120)}")
    sckey = (os.getenv("SC_KEY", "") or "").strip()
    if sckey:
        try:
            requests.post(f"https://sc.ftqq.com/{sckey}.send",
                          data={"title": title, "desp": content}, timeout=TIMEOUT)
            log("📨 通知已通过 Server酱 发送")
            return
        except Exception as exc:
            log(f"⚠️ [通知] Server酱 失败：{clean(exc, 120)}")
    bark = (os.getenv("BARK_PUSH", "") or "").strip()
    if bark:
        try:
            requests.get(f"{bark}/{title}/{content[:120]}", timeout=TIMEOUT)
            log("📨 通知已通过 Bark 发送")
        except Exception as exc:
            log(f"⚠️ [通知] Bark 失败：{clean(exc, 120)}")


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
def build_report(results: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    if DRY_RUN:
        lines.append("🔶 干跑模式（TTX_DRY_RUN=1），未执行写操作")
    ok = [r for r in results if not r.get("error") and not r.get("skipped")]
    skip = [r for r in results if r.get("skipped")]
    fail = [r for r in results if r.get("error")]
    lines.append(f"账号统计：{len(ok)} 成功 / {len(skip)} 跳过 / {len(fail)} 失败")

    for r in ok:
        lines.append(f"\n—— 账号 {r['label']} ——")
        lines.append(f"签到：{r.get('sign') or '—'}")
        lines.append(f"首页视频：{r.get('video_home') or '—'}")
        stat = r.get("browse") or {}
        if stat:
            lines.append(
                "浏览任务：浏览 %d 个（+%d）· 视频 %d 个（+%d）"
                % (stat.get("browse", 0), stat.get("browse_credit", 0),
                   stat.get("video", 0), stat.get("video_credit", 0)))
            if stat.get("notes"):
                lines.append("备注：" + "；".join(stat["notes"][:4]))
        lines.append(
            f"积分：{r.get('start_credit', 0)} → {r.get('end_credit', 0)}"
            f"（{'+' if (r.get('delta') or 0) >= 0 else ''}{r.get('delta', 0)}）")

    for r in skip:
        lines.append(f"\n—— 账号 {r['label']} ——\n跳过：{r.get('summary')}")

    for r in fail:
        lines.append(f"\n—— 账号 {r['label']} ——\n失败：{r.get('error')}")

    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def main() -> int:
    yyb_raw = (os.getenv("YYB_SERVER", "") or "").strip()
    if not yyb_raw:
        log("❌ 未配置 YYB_SERVER（格式：地址@账号ID，多账号每行一条）")
        return 1

    accounts: List[Tuple[str, str, str]] = []
    for line in yyb_raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "@" not in line:
            log(f"⚠️ 忽略格式错误的行：{clean(line, 60)}")
            continue
        host, ref = line.rsplit("@", 1)
        accounts.append((host.strip(), ref.strip(), ref.strip()))
    if not accounts:
        log("❌ YYB_SERVER 解析结果为空")
        return 1

    log(f"🍯 {APP_NAME} 启动 · 共 {len(accounts)} 个账号"
        + (" · 干跑模式" if DRY_RUN else ""))

    results: List[Dict[str, Any]] = []
    for idx, (host, ref, label) in enumerate(accounts, 1):
        # 账号之间随机错开，避免多号同一秒集中触发同样的任务
        if idx > 1 and ACCOUNT_GAP > 0:
            gap = random.uniform(ACCOUNT_GAP, ACCOUNT_GAP * 2)
            dbg("账号间隔 %.1fs" % gap)
            time.sleep(gap)
        try:
            results.append(run_account(host, ref, f"{idx}（{label}）"))
        except Exception as exc:
            log(f"   ❌ 账号 {label} 处理异常：{clean(exc, 200)}")
            results.append({"label": f"{idx}（{label}）", "ref": ref,
                            "error": clean(exc, 200)})

    report = build_report(results)
    log(f"\n{'=' * 62}\n汇总\n{'=' * 62}\n{report}")
    send_notify(APP_NAME, report)

    return 1 if [r for r in results if r.get("error")] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
