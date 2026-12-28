#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 同程旅行里程签到福利日常
# cron: 18 8 * * *
"""
每日签到、赚里程、出行挑战、打卡瓜分，按账号推送当日汇总。
按 YYB_SERVER 顺序运行，后续账号助力首个运行账号。
打卡瓜分默认每期自动扣 100 里程，次日 14:00 前签到，漏签不退。

青龙配置
  YYB_SERVER  必填，YYB-Go 地址@账号标识，每行一个账号
  YYB_API_KEY 可选，YYB 协议令牌

可选开关（设为 1 生效）
  TC_DRY_RUN            只读运行
  TC_SKIP_TASKS         跳过赚里程任务
  TC_SKIP_INVITE        跳过助力
  TC_SKIP_CHALLENGE     跳过出行挑战
  TC_SKIP_SHARE_MILEAGE 关闭打卡瓜分（旧版 TC_SHARE_MILEAGE=0 同效）

作者：lcmovie https://github.com/lcmovie
"""
from __future__ import annotations

import datetime
import http.cookiejar
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

APP_NAME = "同程旅行里程签到福利日常"
APP_ID = "wx336dcaf6a1ecf632"
BASE = "https://wx.17u.cn"
TIMEOUT = 25
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781(0x67001435) "
      "NetType/WIFI MiniProgramEnv/Windows WindowsWechat/WMPF")

TASK_SCHEME_MAIN = "task-2025-nflygijg"
TASK_SCHEME_PULLDOWN = "task-2026-gtfdfdit"
TASK_SCHEMES = (TASK_SCHEME_MAIN, TASK_SCHEME_PULLDOWN)

# 红线：需要付费/下单/点评/实名等产生交易的任务不做，且不在日志中展示
BLOCK_RE = re.compile(
    r"下单|订单|支付|付款|购买|预订|预定|入住|点评|评价|好评|晒单|充值|消费|开通|办理|实名|绑卡"
)

# 规则摘要（用于日志首屏）
RULE_SIGN_SUMMARY = "连签第 7 天起，每天最高 20 里程，跨平台不重复发放。"
RULE_MILEAGE_SUMMARY = "200 里程可抵 1 元，有效期 1 年。"
RULE_TASK_SUMMARY = "浏览可得 2～5 里程，任务奖励请当天领取。"
RULE_SHARE_MILEAGE = "报名扣 100 里程，次日 14:00 前签到，15:00 瓜分，漏签不退。"
RULE_INVITE = "后续账号助力首个运行账号，每天仅 1 次收益，奖励等于当天签到里程。"
RULE_CHALLENGE = "自动完成浏览任务，领取里程或立减券。"

CAT_MAP = {0: "浏览", 3: "小游戏", 4: "出行挑战", 5: "任务", 6: "订阅", 7: "短剧",
           10: "观看", 11: "加好友", 12: "观看", 13: "观看"}


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(msg, flush=True)


def clean(v: Any, n: int = 120) -> str:
    s = str(v if v is not None else "")
    s = s.replace("\r", " ").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "…"


def mask(s: str, keep: int = 6) -> str:
    s = str(s or "")
    if len(s) <= keep * 2:
        return s[:2] + "***"
    return s[:keep] + "***" + s[-3:]


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = (s.replace("&nbsp;", " ").replace("&amp;", "&")
         .replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def prize_num(v: Any) -> int:
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else 0


def _blocked_task(text: str) -> bool:
    return bool(BLOCK_RE.search(text or ""))


def http_json(url: str, payload: Any = None, headers: Optional[Dict[str, str]] = None,
              method: str = "POST", timeout: int = TIMEOUT) -> Dict[str, Any]:
    h = {"Content-Type": "application/json", "User-Agent": UA}
    if headers:
        h.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
                try:
                    return json.loads(raw)
                except Exception:
                    return {"__non_json__": raw[:300]}
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            last = "HTTP %s %s" % (e.code, clean(raw, 160))
            if e.code < 500:
                break
        except Exception as e:
            last = clean(e, 160)
        if attempt < 2:
            time.sleep(1.2 * (attempt + 1))
    return {"__err__": last}


def yyb_get_code(host: str, ref: str) -> str:
    url = host.strip().rstrip("/") + "/wxapp/getCode"
    if "://" not in url:
        url = "http://" + url
    headers: Dict[str, str] = {"Content-Type": "application/json", "User-Agent": UA}
    api_key = (os.getenv("YYB_API_KEY", "") or "").strip()
    if api_key:
        headers["Authorization"] = api_key
    r = http_json(url, {"app_id": APP_ID, "ref": str(ref)}, headers)
    code = ((((r.get("data") or {}).get("result") or {}).get("code")) or "").strip()
    if not code:
        raise RuntimeError("YYB 取 code 失败：%s" % clean(r.get("msg") or r, 160))
    return code


# --------------------------------------------------------------------------- #
# 同程会话
# --------------------------------------------------------------------------- #
class TCSession:
    def __init__(self, host: str, ref: str) -> None:
        self.host = host
        self.ref = str(ref)
        self.sec = ""
        self.oid = ""
        self.uid = ""
        self.headers: Dict[str, str] = {}
        self._h5_ck = ""
        self._h5_mid = ""

    def login(self) -> None:
        code = yyb_get_code(self.host, self.ref)
        r = http_json(BASE + "/wechatappapi/wxUser/login", {"code": code, "scene": 1001})
        if not r.get("isSucceed") or not (r.get("content") or {}).get("sectoken"):
            raise RuntimeError("登录失败：%s" % clean(r.get("retMsg") or r, 160))
        c = r["content"]
        self.sec = c["sectoken"]
        self.oid = c.get("openId", "")
        self.uid = c.get("unionId", "")
        self.headers = {
            "platform": "WX_MP",
            "osType": "0",
            "secToken": self.sec,
            "tcsectoken": self.sec,
            "TC-MALL-PLATFORM-CODE": "WX_MP",
            "TC-MALL-USER-TOKEN": self.sec,
            "tcuserid": self.uid,
            "tcunionid": self.uid,
            "tcopenid": self.oid,
            "tcplat": "WX_MP",
            "diysearch": "1",
            "tcversion": "969",
            "xcxVersion": "969",
            "appVersion": "969",
        }

    def body(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        b: Dict[str, Any] = {
            "openId": self.oid, "unionid": self.uid, "unionId": self.uid,
            "SecToken": self.sec, "secToken": self.sec, "plat": "WX_MP",
            "xcxVersion": "969", "refid": "2000100150",
        }
        if extra:
            b.update(extra)
        return b

    def call(self, path: str, data: Optional[Dict[str, Any]] = None,
             headers: Optional[Dict[str, str]] = None, method: str = "POST",
             extra_body: bool = True, timeout: int = TIMEOUT) -> Dict[str, Any]:
        url = path if path.startswith("http") else BASE + "/" + path.lstrip("/")
        h = dict(self.headers)
        if headers:
            h.update(headers)
        payload = self.body(data or {}) if extra_body else (data or {})
        return http_json(url, payload, h, method=method, timeout=timeout)

    # ---- 签到 / 里程 ---- #
    def home_top(self) -> Dict[str, Any]:
        return (self.call("wxmpsign/home/top").get("data") or {})

    def sign_info(self) -> Dict[str, Any]:
        return (self.call("wxmpsign/sign/getSignInfo").get("data") or {})

    def save_sign(self) -> Dict[str, Any]:
        return self.call("wxmpsign/sign/saveSignInfo")

    # ---- 裂变邀请 ---- #
    def fission_detail(self, share_guid: str = "") -> Dict[str, Any]:
        return self.call("qiushiinnerapi/fission/sign/detail", {"shareGuid": share_guid or ""})

    def fission_create(self, share_guid: str) -> Dict[str, Any]:
        return self.call("qiushiinnerapi/fission/sign/create", {"shareGuid": share_guid})

    def fission_help(self, share_guid: str) -> Dict[str, Any]:
        return self.call("qiushiinnerapi/fission/sign/help", {"shareGuid": share_guid})

    # ---- 秋实任务（做任务赚里程） ---- #
    def qiushi_list(self, scheme: str) -> List[Dict[str, Any]]:
        r = self.call("qiushiinnerapi/task/detailList",
                      {"detailGuid": "", "pageNum": 1, "pageSize": 999, "schemeGuid": scheme})
        return ((r.get("data") or {}).get("taskDetails") or [])

    def qiushi_detail(self, dg: str, scheme: str) -> Optional[Dict[str, Any]]:
        r = self.call("qiushiinnerapi/task/detail",
                      {"detailGuid": dg, "pageNum": 0, "pageSize": 1, "schemeGuid": scheme})
        ts = (r.get("data") or {}).get("taskDetails") or []
        return ts[0] if ts else None

    def qiushi_act(self, act: str, dg: str, scheme: str) -> Dict[str, Any]:
        return self.call("qiushiinnerapi/task/" + act,
                         {"detailGuid": dg, "pageNum": 1, "pageSize": 999, "schemeGuid": scheme})

    # ---- 短剧 / 小游戏平台 ---- #
    def flow(self, path: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        h = {
            "TC-OS-TYPE": "0", "TC-PLATFORM-CODE": "WX_MP",
            "TC-USER-TOKEN": self.sec, "TC-MALL-USER-TOKEN": self.sec,
        }
        return self.call("platformflowpool/" + path, data or {}, headers=h)

    # ---- 出行挑战（taskplat） ---- #
    def tp(self, path: str, data: Optional[Dict[str, Any]] = None,
           method: str = "POST") -> Dict[str, Any]:
        h = {"userToken": self.sec, "platform": "WX_MP"}
        return http_json(BASE + path, data or {}, h, method=method)

    # ---- 权益中心（cvg） ----
    def equity(self) -> List[Dict[str, Any]]:
        payload = {
            "actId": "db9c0011ad7299a96b9eb2202782f3a8", "pid": "501", "refId": "1000",
            "logId": "%s-%s" % (int(time.time()), self.ref), "displayVersion": "0",
            "unionId": self.uid, "brand": "Windows", "model": "Windows",
            "platform": "windows", "network": "wifi", "channel": "", "pop": "",
        }
        r = http_json("https://cvg.17usoft.com/activity/equityPage/detail", payload,
                      {"Content-Type": "application/json", "User-Agent": UA})
        return r.get("data") if isinstance(r.get("data"), list) else []

    # ---- 出行权益中心 H5（tripactivities，出行挑战） ----
    def h5_auth(self) -> Tuple[str, str]:
        """用小程序 sectoken 走 getwxxcxopenid 桥接，拿 WxXcxUser Cookie 与 userid(memberId)。"""
        if self._h5_ck and self._h5_mid:
            return self._h5_ck, self._h5_mid
        target = "https://wx.17u.cn/tripactivities/interest2/?project=train&refid=1449249345"
        bridge = ("https://wx.17u.cn/flight/getwxxcxopenid.html?sectoken=%s&url=%s&wxAppScene=1001"
                  % (self.sec, urllib.parse.quote(target, safe="")))
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        try:
            r = opener.open(urllib.request.Request(bridge, headers={"User-Agent": UA}), timeout=20)
            r.read()
        except Exception:
            pass
        wx = ""
        for ck in cj:
            if ck.name == "WxXcxUser":
                wx = ck.value
                break
        if not wx:
            raise RuntimeError("H5 桥接未返回 WxXcxUser")
        qs = urllib.parse.parse_qs(wx)
        mid = (qs.get("userid") or [""])[0]
        if not mid:
            raise RuntimeError("H5 桥接 Cookie 缺 userid")
        self._h5_ck = "WxXcxUser=%s" % wx
        self._h5_mid = mid
        return self._h5_ck, self._h5_mid

    def trip(self, api: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        ck, mid = self.h5_auth()
        body: Dict[str, Any] = {
            "channel": "852", "memberId": mid, "token": self.sec, "secToken": self.sec,
            "unionId": self.uid, "openId": self.oid,
        }
        if data:
            body.update(data)
        return http_json(BASE + "/tripactivities/api/interest/" + api, body,
                         {"Cookie": ck, "User-Agent": UA})


# --------------------------------------------------------------------------- #
# 打卡瓜分（每期自动支付 100 里程报名 + 次日自动打卡 + 收益清单）
# --------------------------------------------------------------------------- #
def run_share_mileage(s: TCSession, dry: bool, opts: Dict[str, bool],
                      signed_today: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "enrolled": False, "pay": 0, "pay_today": 0, "checkin": "-",
        "rows": [], "total_pay": 0, "total_get": 0, "settled": 0,
        "error": "", "end_expired": False,
    }
    cfg = s.call("wxmpsign/share/mileage/getShareMileageConfig", {}, method="GET").get("data") or {}
    if not cfg or not cfg.get("valid"):
        out["checkin"] = "活动未开启"
        return out
    pay = int(cfg.get("payMileageAmount") or 100)
    out["pay"] = pay
    today = datetime.date.today()
    yday = today - datetime.timedelta(days=1)

    def recs(date_str: str, limit: int = 30) -> List[Dict[str, Any]]:
        r = s.call("wxmpsign/share/mileage/getUserParticipationInfo", {
            "startDate": date_str + " 00:00:00", "endDate": date_str + " 23:59:59",
            "limitAmount": limit})
        return r.get("data") if isinstance(r.get("data"), list) else []

    today_recs = recs(today.isoformat())
    if today_recs:
        rc = today_recs[0]
        out["enrolled"] = True
        out["pay_today"] = int(rc.get("payMileageAmount") or pay)
    elif dry:
        out["checkin"] = "干跑未报名"
    elif not opts.get("allow_share_mileage"):
        out["checkin"] = "已按开关跳过报名"
    else:
        before = int(s.home_top().get("remainCoin") or 0)
        r = s.call("wxmpsign/share/mileage/participateInShareMileage")
        if r.get("code") == 200:
            after = int(s.home_top().get("remainCoin") or 0)
            spent = before - after if after < before else pay
            out["enrolled"] = True
            out["pay_today"] = spent
        else:
            out["error"] = clean(r.get("msg") or r.get("__err__"), 70)

    # 每日打卡：昨日报名 + 今日已签到 → finishSignInTime
    if dry:
        if out["checkin"] == "-":
            out["checkin"] = "干跑"
    else:
        y = s.call("wxmpsign/share/mileage/yesterdayParticipateInShareMileage", {}, method="GET")
        joined_y = bool(y.get("data"))
        if joined_y:
            if not signed_today:
                out["checkin"] = "今日未签到，未打卡"
            else:
                y_recs = recs(yday.isoformat())
                pending = any((rc.get("finishStatus") in (-1, 0)) for rc in y_recs) if y_recs else True
                if pending:
                    r2 = s.call("wxmpsign/share/mileage/finishSignInTime", {}, method="GET")
                    if r2.get("code") == 200:
                        out["checkin"] = "今日打卡成功"
                    elif r2.get("code") == 2001:
                        out["checkin"] = "无参与记录"
                    else:
                        out["checkin"] = "打卡失败:%s" % clean(r2.get("msg"), 40)
                else:
                    out["checkin"] = "今日已打卡"
        else:
            out["checkin"] = "今日无待打卡"

    # 收益清单（近 30 期）
    all_r = s.call("wxmpsign/share/mileage/getUserParticipationInfo",
                   {"startDate": "", "endDate": "", "limitAmount": 30})
    recs_all = all_r.get("data") if isinstance(all_r.get("data"), list) else []
    rows: List[Tuple[str, int, int, Any, Any]] = []
    total_pay = total_get = settled = 0
    for rc in recs_all:
        pay_i = int(rc.get("payMileageAmount") or 0)
        get_i = int(rc.get("getMileageAmount") or 0)
        fs = rc.get("finishStatus")
        ss = rc.get("sendMileageStatus")
        total_pay += pay_i
        total_get += get_i
        if get_i > 0 or ss == 1:
            settled += 1
        rows.append((str(rc.get("createTime") or "")[5:16], pay_i, get_i, fs, ss))
    out["rows"] = rows
    out["total_pay"] = total_pay
    out["total_get"] = total_get
    out["settled"] = settled
    if cfg.get("endTime"):
        try:
            end_dt = datetime.datetime.strptime(str(cfg["endTime"]), "%Y-%m-%d %H:%M:%S")
            out["end_expired"] = datetime.datetime.now() >= end_dt
        except Exception:
            pass
    return out


# --------------------------------------------------------------------------- #
# 任务：做任务赚里程（秋实）
# --------------------------------------------------------------------------- #
def _default_game_appid(s: TCSession, cache: Dict[str, str]) -> str:
    if cache.get("game_appid"):
        return cache["game_appid"]
    r = s.flow("minigame/getAggregationGame", {})
    d = r.get("data") or {}
    cand = ""
    for g in (d.get("popularity") or []) + (d.get("newGame") or []) + (d.get("friendPlay") or []):
        if isinstance(g, dict) and g.get("appId"):
            cand = str(g["appId"])
            break
    cache["game_appid"] = cand or "wx141bfb9b73c970a9"
    return cache["game_appid"]


def run_task_scheme(s: TCSession, scheme: str, cache: Dict[str, str], dry: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {"scheme": scheme, "records": [], "earned": 0, "hidden": 0}
    tasks = s.qiushi_list(scheme)
    for t in tasks:
        dg = t.get("detailGuid") or ""
        title = clean(t.get("title") or dg, 40)
        ttype = t.get("taskType")
        status = t.get("status")
        prize = clean(t.get("prizeTitle") or "", 14)
        cat = CAT_MAP.get(ttype, "任务")
        rec = {"cat": cat, "title": title, "prize": prize, "state": "wait", "why": "", "new": False}
        txt = " ".join([str(t.get("title") or ""), str(t.get("subtitle") or "")])

        # 红线：付费/下单/点评类任务直接隐藏，不展示
        if _blocked_task(txt) or status in (-1, 4):
            out["hidden"] += 1
            continue
        if status == 3:
            rec["state"] = "done"
            out["records"].append(rec)
            continue
        if ttype == 4:
            rec["why"] = "出行挑战任务（见出行挑战模块）"
            out["records"].append(rec)
            continue
        if ttype == 7:
            if status == 2 and not dry:
                r = s.qiushi_act("sendTaskPrize", dg, scheme)
                if r.get("code") == 0:
                    rec.update(state="done", new=True)
                    out["earned"] += prize_num(prize)
                else:
                    rec.update(state="fail", why=clean(r.get("msg"), 36))
            elif status == 0 and not dry:
                r = s.qiushi_act("startTask", dg, scheme)
                if r.get("code") == 0:
                    try:
                        ws = (t.get("extInfo") or {}).get("watchSeconds")
                    except Exception:
                        ws = ""
                    rec["why"] = "已领取，需真实观看≥%ss" % (ws or "?")
                else:
                    rec.update(state="fail", why=clean(r.get("msg"), 36))
            else:
                rec["why"] = "短剧需在短剧小程序真实观看"
            out["records"].append(rec)
            continue
        if dry:
            rec["why"] = "干跑未执行"
            out["records"].append(rec)
            continue

        if status == 0:
            r = s.qiushi_act("startTask", dg, scheme)
            if r.get("code") != 0:
                rec.update(state="fail", why=clean(r.get("msg") or r.get("__err__"), 36))
                out["records"].append(rec)
                continue
            time.sleep(0.3)
            cur = s.qiushi_detail(dg, scheme) or {}
            status = cur.get("status", 1)

        if ttype == 3 and status in (0, 1):
            appid = ""
            ext = t.get("extInfo")
            if isinstance(ext, dict):
                appid = str(ext.get("appId") or ext.get("gameAppId") or "")
            appid = appid or _default_game_appid(s, cache)
            s.flow("minigame/recordBrowseGame", {"appId": appid})
            time.sleep(0.35)
            cur = s.qiushi_detail(dg, scheme) or {}
            status = cur.get("status", 0)

        if status == 1:
            r = s.qiushi_act("finishTask", dg, scheme)
            if r.get("code") == 0:
                time.sleep(0.3)
                cur = s.qiushi_detail(dg, scheme) or {}
                status = cur.get("status", 0)
            else:
                rec.update(state="wait", why=clean(r.get("msg"), 36))
                out["records"].append(rec)
                continue

        if status == 2:
            r = s.qiushi_act("sendTaskPrize", dg, scheme)
            if r.get("code") == 0:
                rec.update(state="done", new=True)
                out["earned"] += prize_num(prize)
            else:
                rec.update(state="fail", why=clean(r.get("msg"), 36))
            time.sleep(0.3)
        elif status == 3:
            rec.update(state="done", new=True)
            out["earned"] += prize_num(prize)
        else:
            rec.update(state="wait", why="状态%s" % status)
        out["records"].append(rec)
    return out


# --------------------------------------------------------------------------- #
# 出行挑战（权益中心：taskplat + 我的页任务卡）
# --------------------------------------------------------------------------- #
def _claim_prize(s: TCSession, task_id: Any) -> bool:
    r = s.tp("/taskplat/api/receivePrize", {"taskId": task_id})
    return r.get("code") == 10000


def run_challenge(s: TCSession, dry: bool, refid_fallback: str = "") -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "grade": "-", "score": "-", "completed": [], "notes": [], "errors": [],
        "hidden": 0, "visible_tasks": 0,
    }
    info = s.tp("/taskplat/center/memberInfo", {})
    if info.get("code") == 10000:
        d = info.get("data") or {}
        cm = d.get("centerMember") or {}
        res["grade"] = "%s" % (cm.get("gradeName") or "-")
        res["score"] = str(cm.get("gradeScore") if cm.get("gradeScore") is not None else "-")
    else:
        res["errors"].append("memberInfo:%s" % clean(info.get("msg"), 40))

    def get_data(r: Dict[str, Any]) -> Any:
        return r.get("data") if r.get("code") == 10000 else None

    # 1) 升保级任务 center/memberTask
    data = get_data(s.tp("/taskplat/center/memberTask", {}))
    mtasks = (data or {}).get("tasks") if isinstance(data, dict) else None
    for t in (mtasks or []):
        label = clean(t.get("subTitle") or t.get("title") or t.get("id"), 30)
        txt = " ".join(str(t.get(k) or "") for k in ("title", "subTitle"))
        status = t.get("status")
        if status == 3:
            res["visible_tasks"] += 1
            res["completed"].append(label)
            continue
        if _blocked_task(txt):
            res["hidden"] += 1
            continue
        res["visible_tasks"] += 1
        if dry:
            continue
        if t.get("attrModel") == 1 and status != 3:
            r = s.tp("/taskplat/api/receiveTask", {"taskId": t.get("id"), "refid": refid_fallback})
            if r.get("code") == 10000 and _claim_prize(s, t.get("id")):
                res["completed"].append(label + "（领取即发）")
        elif status == 2 or t.get("taskItemFinished"):
            if _claim_prize(s, t.get("id")):
                res["completed"].append(label + "（领奖）")

    # 2) 浏览任务 center/memberBrowseTask
    data = get_data(s.tp("/taskplat/center/memberBrowseTask", {}))
    btasks = (data or {}).get("tasks") if isinstance(data, dict) else None
    for t in (btasks or []):
        tid = t.get("guid") or t.get("id")
        label = clean(t.get("title") or t.get("subTitle") or tid, 30)
        txt = " ".join(str(t.get(k) or "") for k in ("title", "subTitle", "desc"))
        status = t.get("status")
        if status == 4 or (t.get("action") or {}).get("buttonTitle") == "已领取":
            res["visible_tasks"] += 1
            res["completed"].append(label)
            continue
        if _blocked_task(txt):
            res["hidden"] += 1
            continue
        res["visible_tasks"] += 1
        if dry:
            continue
        try:
            s.tp("/taskplat/api/receiveTask", {"taskId": tid})
            time.sleep(0.35)
            r = s.tp("/taskplat/api/doTaskItem", {"taskId": tid})
            time.sleep(0.35)
            if _claim_prize(s, tid) or r.get("code") == 10000:
                res["completed"].append(label + "（浏览任务）")
        except Exception as e:
            res["errors"].append("%s:%s" % (label, clean(e, 40)))

    # 3) 挑战任务 listTaskByMember
    data = get_data(s.tp("/taskplat/api/listTaskByMember", {}))
    ctasks = (data or {}).get("tasks") if isinstance(data, dict) else None
    for t in (ctasks or []):
        tid = t.get("id")
        label = clean(t.get("subTitle") or t.get("title") or tid, 30)
        status = t.get("status")
        txt = " ".join(str(t.get(k) or "") for k in ("title", "subTitle", "desc"))
        for it in (t.get("itemList") or []):
            txt += " " + " ".join(str(x or "") for x in (it.get("projectName"), it.get("projectDesc")))
        if status == 3:
            res["visible_tasks"] += 1
            res["completed"].append(label)
            continue
        if _blocked_task(txt):
            res["hidden"] += 1
            continue
        res["visible_tasks"] += 1
        if dry:
            continue
        finished = bool(t.get("taskItemFinished"))
        items = t.get("itemList") or []
        if items and all(int(it.get("successCount") or 0) >= int(it.get("allCount") or 1)
                         for it in items if int(it.get("allCount") or 0) > 0):
            finished = True
        if finished or status == 2:
            if _claim_prize(s, tid):
                res["completed"].append(label + "（领奖）")
        elif t.get("attrModel") == 1 and status != 3:
            r = s.tp("/taskplat/api/receiveTask", {"taskId": tid, "refid": refid_fallback})
            if r.get("code") == 10000:
                res["notes"].append("%s 已领取（等待奖励）" % label)

    # 4) 阶梯任务 listLadderTaskByMember
    data = get_data(s.tp("/taskplat/api/listLadderTaskByMember", {}))
    if isinstance(data, list) and data:
        for entry in data:
            task = (entry or {}).get("task") or {}
            label = clean(task.get("subTitle") or task.get("title") or task.get("activityCode"), 30)
            status = task.get("status")
            if status == 3:
                res["visible_tasks"] += 1
                res["completed"].append(label + "（阶梯）")
                continue
            if _blocked_task(str(task.get("subTitle") or "")):
                res["hidden"] += 1
                continue
            res["visible_tasks"] += 1
            if task.get("status") == 1 and task.get("receiveModel") == 1 and not dry:
                r = s.tp("/taskplat/api/receiveLadderTask",
                         {"activityCode": task.get("activityCode"), "refid": refid_fallback})
                if r.get("code") == 10000:
                    res["completed"].append(label + "（阶梯自动到账）")
            else:
                res["notes"].append("%s 状态=%s" % (label, status))

    # 5) 我的页挑战任务卡 taskCard（同一 taskplat 任务体系的卡片入口）
    try:
        h = {"sectoken": s.sec, "Content-Type": "application/json"}
        r = s.call("wechatmypubapi/myInfo/taskCard", {
            "unionId": s.uid, "openId": s.oid, "aesOpenId": "", "aesUnionId": "",
            "sectoken": s.sec}, headers=h)
        card = ((r.get("content") or {}).get("taskCard") or {})
        if card and card.get("subTitle"):
            label = clean(card.get("subTitle"), 30)
            txt = " ".join([str(card.get("title") or ""), str(card.get("subTitle") or "")])
            status = card.get("status")
            if _blocked_task(txt):
                res["hidden"] += 1
            elif status == 3:
                res["visible_tasks"] += 1
                res["completed"].append(label + "（任务卡）")
            else:
                res["visible_tasks"] += 1
                if not dry and status == 1:
                    r2 = s.call("wechatmypubapi/myInfo/receiveTask", {
                        "unionId": s.uid, "openId": s.oid, "aesOpenId": "", "aesUnionId": "",
                        "taskId": card.get("guid")}, headers=h)
                    if (r2.get("content") is True) or r2.get("isSucceed"):
                        res["notes"].append("%s 任务卡已领取" % label)
                else:
                    res["notes"].append("%s 任务卡状态=%s" % (label, status))
    except Exception as e:
        res["errors"].append("taskCard:%s" % clean(e, 50))

    return res


# --------------------------------------------------------------------------- #
# 出行权益中心 · 出行挑战（H5 tripactivities；taskType=1/tcTaskType=BROWSE 浏览任务）
# --------------------------------------------------------------------------- #
TRIP_PROJECTS = ("train", "flight")


def _mileage_from_prizes(names: Any) -> int:
    total = 0
    for p in (names or []):
        m = re.search(r"(\d+)\s*里程", str(p))
        if m:
            total += int(m.group(1))
    return total


def run_trip_challenge(s: TCSession, dry: bool) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "completed": [], "earned_mileage": 0,
                           "hidden": 0, "wait": [], "errors": []}
    seen = set()
    for project in TRIP_PROJECTS:
        r = s.trip("home_bottom", {"project": project, "refid": "1449249345"})
        d = r.get("data") or {}
        if not r.get("success") or not isinstance(d, dict):
            out["errors"].append("%s:%s" % (project, clean(d.get("message") or r.get("message"), 30)))
            continue
        out["ok"] = True
        for t in (d.get("taskInfos") or []):
            cfg = t.get("configCode") or ""
            if not cfg or cfg in seen:
                continue
            seen.add(cfg)
            title = clean(t.get("tabShownTitle") or cfg, 28)
            sub = clean(t.get("tabSubTitle") or "", 22)
            tkey = title + "|" + sub
            if tkey in seen:
                continue
            seen.add(tkey)
            ttype = t.get("taskType")
            tct = str(t.get("tcTaskType") or "")
            status = t.get("status")
            # 红线：taskType=3（按订单金额达标升级）或文案命中交易类 → 隐藏不展示
            if ttype == 3 or _blocked_task(title + " " + sub):
                out["hidden"] += 1
                continue
            if status == 3:
                out["completed"].append("%s｜%s（已领奖）" % (title, sub) if sub else "%s（已领奖）" % title)
                continue
            if dry:
                out["wait"].append("%s(干跑)" % title)
                continue
            task_code = t.get("taskCode") or ""
            try:
                if status == 0:
                    rc = s.trip("task_claim", {"configCode": cfg})
                    if not rc.get("success"):
                        out["wait"].append("%s（%s）" % (title, clean(rc.get("message") or "领取失败", 26)))
                        continue
                    cd = rc.get("data") or {}
                    task_code = cd.get("taskCode") or task_code
                    if tct == "BROWSE" and task_code:
                        time.sleep(2.2)
                        rcomp = s.trip("task_completed", {"taskNo": task_code})
                        if rcomp.get("success"):
                            status = 2
                        else:
                            out["wait"].append("%s（浏览上报:%s）" % (title, clean(rcomp.get("message"), 22)))
                            continue
                    else:
                        out["wait"].append("%s（已领取，待完成）" % title)
                        continue
                elif status == 1 and tct == "BROWSE":
                    if not task_code:
                        rc = s.trip("task_claim", {"configCode": cfg})
                        if rc.get("success"):
                            task_code = (rc.get("data") or {}).get("taskCode") or ""
                    if task_code:
                        rcomp = s.trip("task_completed", {"taskNo": task_code})
                        if rcomp.get("success"):
                            status = 2
                if status == 2:
                    rp = s.trip("task_claim_prize", {"configCode": cfg, "taskNo": task_code})
                    if rp.get("success"):
                        pd = rp.get("data") or {}
                        names = pd.get("prizeNames") or []
                        earn = _mileage_from_prizes(names)
                        out["earned_mileage"] += earn
                        got = "、".join(str(x) for x in names[:3]) or "已领奖"
                        label = "%s +%d里程" % (title, earn) if earn else "%s（%s）" % (title, got)
                        if sub:
                            label += "｜%s" % sub
                        out["completed"].append(label)
                    else:
                        out["wait"].append("%s（领奖:%s）" % (title, clean(rp.get("message"), 22)))
                elif status != 3:
                    out["wait"].append("%s（状态%s）" % (title, status))
            except Exception as e:
                out["errors"].append("%s:%s" % (title, clean(e, 40)))
    return out


# --------------------------------------------------------------------------- #
# 单账号流程
# --------------------------------------------------------------------------- #
def run_account(host: str, ref: str, label: str, inviter_share: Optional[str],
                is_inviter: bool, dry: bool, opts: Dict[str, bool]) -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "label": label, "ref": ref, "openid": "", "start_coin": 0, "end_coin": 0,
        "sign": "-", "sign_gain": 0, "streak": 0,
        "task_modules": [], "task_earned": 0, "task_done": 0, "task_visible": 0,
        "pulldown_earned": 0,
        "invite": "-", "inviter_status": None, "share_guid": "",
        "bubbles": [], "challenge": {}, "errors": [], "share_mileage": {},
        "equity_travel": [],
    }
    s = TCSession(host, ref)
    s.login()
    res["openid"] = mask(s.oid, 6)
    log("👤 账号 %s｜openid %s" % (label, mask(s.oid, 8)))

    top0 = s.home_top()
    start_coin = int(top0.get("remainCoin") or 0)
    res["start_coin"] = start_coin
    info = s.sign_info()
    log("   💰 初始里程：%d｜签到：%s｜连签 %s 天｜今日奖励 %s" % (
        start_coin, "已签" if info.get("todaySigned") else "未签",
        info.get("periodContinuedSignDays"), info.get("signMileage")))

    # 助手先以邀请人 shareGuid 进入（必须在签到前）
    helper_mode = False
    if inviter_share and not is_inviter and not opts.get("skip_invite"):
        d = s.fission_detail(inviter_share)
        dd = d.get("data") or {}
        helper_mode = (d.get("code") == 0 and dd.get("isShareSelf") == 0)

    # ---------- 1) 签到 ----------
    sign_text = "今日已签"
    sign_gain = 0
    if info.get("todaySigned"):
        sign_text = "今日已签（连签 %s 天）" % (info.get("periodContinuedSignDays") or 0)
    elif dry:
        sign_text = "干跑跳过（可得 %s 里程）" % info.get("signMileage")
    else:
        r = s.save_sign()
        d = r.get("data") or {}
        if r.get("code") == 200 and d.get("todaySigned"):
            sign_gain = int(d.get("signMileage") or info.get("signMileage") or 0)
            extra = int(d.get("extraMileage") or 0)
            if extra:
                sign_gain += extra
            sign_text = "签到成功 +%d 里程（连签 %s 天%s）" % (
                sign_gain, d.get("periodContinuedSignDays") or 0,
                "，额外+%d" % extra if extra else "")
            info = s.sign_info()
        else:
            sign_text = "签到失败：%s" % clean(r.get("msg") or r.get("__err__"), 50)
            res["errors"].append(sign_text)
    res["sign"] = sign_text
    res["sign_gain"] = sign_gain
    res["streak"] = info.get("periodContinuedSignDays") or 0

    # ---------- 2) 打卡瓜分 ----------
    try:
        res["share_mileage"] = run_share_mileage(s, dry, opts, bool(info.get("todaySigned")))
    except Exception as e:
        res["errors"].append("share_mileage:%s" % clean(e, 70))

    # ---------- 3) 邀请裂变 ----------
    if opts.get("skip_invite"):
        res["invite"] = "已跳过"
    elif is_inviter:
        if dry:
            d = s.fission_detail("")
            res["share_guid"] = (d.get("data") or {}).get("shareGuid") or ""
            res["invite"] = "干跑（邀请账号分享令牌 %s）" % mask(res["share_guid"], 8)
        else:
            d = s.fission_detail("")
            dd = d.get("data") or {}
            sg = dd.get("shareGuid") or ""
            signed_today = bool(info.get("todaySigned")) or bool(dd.get("todaySignMileageCount"))
            if dd.get("isDisplay") and signed_today:
                if dd.get("status") == 0 and sg:
                    s.fission_create(sg)
                    time.sleep(0.35)
                    dd = s.fission_detail("").get("data") or {}
                    sg = dd.get("shareGuid") or sg
                res["share_guid"] = sg
                res["inviter_status"] = dd.get("status")
                res["invite"] = "邀请账号已就绪（status=%s，今日封顶=%s 里程）" % (
                    dd.get("status"), dd.get("todaySignMileageCount") or "-")
            else:
                res["invite"] = "未展示签到裂变或今日未签到，无分享令牌"
    else:
        if helper_mode and inviter_share:
            if dry:
                res["invite"] = "干跑跳过助力（首个运行账号邀请 %s）" % mask(inviter_share, 10)
            else:
                rh = s.fission_help(inviter_share)
                ok = rh.get("code") == 0
                res["invite"] = ("已使用首个运行账号邀请助力：成功" if ok else
                                 "已使用首个运行账号邀请，助力返回：%s" % clean(rh.get("msg"), 30))
                d = s.fission_detail("")
                dd = d.get("data") or {}
                if dd.get("newSendMileageCount"):
                    res["invite"] += "（待领 %s 里程）" % dd.get("newSendMileageCount")
        else:
            res["invite"] = "无可用的首个运行账号邀请令牌，跳过"

    # ---------- 4) 做任务赚里程 ----------
    if not opts.get("skip_tasks"):
        cache: Dict[str, str] = {}
        for scheme in TASK_SCHEMES:
            try:
                tr = run_task_scheme(s, scheme, cache, dry)
                res["task_modules"].append((scheme, tr))
                res["task_earned"] += int(tr.get("earned") or 0)
                res["task_done"] += sum(1 for x in tr.get("records") or [] if x.get("state") == "done")
                res["task_visible"] += len(tr.get("records") or [])
                if scheme == TASK_SCHEME_PULLDOWN:
                    res["pulldown_earned"] += int(tr.get("earned") or 0)
            except Exception as e:
                res["errors"].append("task:%s" % clean(e, 60))

    # ---------- 5) 里程气泡 ----------
    try:
        bub = s.call("wxmpsign/home/bubble", {"version": 1, "channelCode": ""})
        bubbles = (bub.get("data") or {}).get("bubbles") or []
        for b in bubbles:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            title = clean(b.get("title") or "气泡", 20)
            if bt in (1, 2, 5, 10) or dry:
                continue
            try:
                if bt == 8 and b.get("incomeBizType") and not b.get("state"):
                    r = s.call("wxmpsign/home/receiveIncomeTask", {"type": bt})
                else:
                    r = s.call("wxmpsign/home/receiveIncome", {
                        "incomeId": b.get("incomeId") or "", "type": bt, "channelCode": ""})
                if r.get("code") == 200:
                    res["bubbles"].append("%s（+%s）" % (title, b.get("coin") or "?"))
                time.sleep(0.35)
            except Exception:
                pass
    except Exception as e:
        res["errors"].append("bubble:%s" % clean(e, 50))

    # ---------- 6) 出行挑战（权益中心 taskplat + 出行权益中心 H5 tripactivities） ----------
    if not opts.get("skip_challenge"):
        ch: Dict[str, Any] = {}
        try:
            ch = run_challenge(s, dry, refid_fallback="2000100150")
        except Exception as e:
            ch = {"grade": "-", "score": "-", "completed": [], "notes": [], "errors": [],
                  "hidden": 0, "visible_tasks": 0}
            ch["errors"].append("taskplat:%s" % clean(e, 60))
        try:
            trip = run_trip_challenge(s, dry)
            ch["completed"] = (ch.get("completed") or []) + (trip.get("completed") or [])
            ch["hidden"] = int(ch.get("hidden") or 0) + int(trip.get("hidden") or 0)
            ch["earned_mileage"] = int(ch.get("earned_mileage") or 0) + int(trip.get("earned_mileage") or 0)
            ch["trip_wait"] = trip.get("wait") or []
            if trip.get("errors"):
                ch["errors"] = (ch.get("errors") or []) + ["trip:" + x for x in trip["errors"][:2]]
        except Exception as e:
            ch.setdefault("errors", []).append("trip:%s" % clean(e, 60))
        res["challenge"] = ch

    # ---------- 7) 权益中心出行权益（只读展示） ----------
    try:
        eq = s.equity()
        travel = []
        for m in eq:
            if m.get("code") == "siyuquanyiye-chuxingquanyi":
                travel = m.get("value") or []
        res["equity_travel"] = [clean(x.get("skuTitle") or "", 14)
                                for x in travel if isinstance(x, dict)]
    except Exception:
        pass

    # ---------- 8) 收尾 ----------
    res["end_coin"] = int(s.home_top().get("remainCoin") or 0)
    print_module_block(res)
    return res


# --------------------------------------------------------------------------- #
# 日志美化：任务模块 + 账号单日总结
# --------------------------------------------------------------------------- #
def print_module_block(res: Dict[str, Any]) -> None:
    log("   🧩 任务模块")
    mods: List[Tuple[str, str, List[str]]] = []

    mods.append(("签到赚里程", "✅ %s" % res.get("sign", "-"), []))

    # 打卡瓜分
    sm = res.get("share_mileage") or {}
    sm_children: List[str] = []
    if sm:
        if sm.get("enrolled"):
            head = "✅ 已报名（-%s 里程，待次日 00:00-14:00 打卡）" % sm.get("pay_today", 0)
        elif sm.get("error"):
            head = "❌ 报名失败（%s）" % sm.get("error")
        elif str(sm.get("checkin", "")).startswith("干跑"):
            head = "⏸ 干跑未报名（每期需 %s 里程）" % sm.get("pay", 0)
        else:
            head = "⏸ 今日未报名"
        chk = str(sm.get("checkin") or "-")
        if chk and chk != "-":
            if "成功" in chk or "已打卡" in chk:
                head += "｜✅ 今日打卡：%s" % chk
            elif "无待打卡" in chk or "无参与" in chk or "干跑" in chk:
                head += "｜ℹ️ 今日打卡：%s" % chk
            else:
                head += "｜⚠️ 今日打卡：%s" % chk
        if sm.get("rows"):
            head += "｜累计 %d 期：已结算 %d｜投入 %d｜收益 %d｜净 %+d" % (
                len(sm["rows"]), sm.get("settled", 0), sm.get("total_pay", 0),
                sm.get("total_get", 0), int(sm.get("total_get", 0)) - int(sm.get("total_pay", 0)))
            fs_txt = {-1: "待打卡", 1: "打卡成功", 0: "未打卡/失败"}
            ss_txt = {0: "待结算", 1: "已到账"}
            for tstr, p_, g_, fs_, ss_ in (sm.get("rows") or [])[:14]:
                sm_children.append("📊 %s 投入%d 收益%d %s/%s 净%+d" % (
                    tstr or "-", p_, g_, fs_txt.get(fs_, "状态%s" % fs_),
                    ss_txt.get(ss_, "状态%s" % ss_), g_ - p_))
            if sm.get("end_expired"):
                sm_children.append("🏁 打卡瓜分期满：累计投入 %d，累计收益 %d，净 %+d" % (
                    sm.get("total_pay", 0), sm.get("total_get", 0),
                    int(sm.get("total_get", 0)) - int(sm.get("total_pay", 0))))
        mods.append(("打卡瓜分", head, sm_children))

    # 做任务赚里程
    all_recs: List[Dict[str, Any]] = []
    for _scheme, tr in (res.get("task_modules") or []):
        all_recs += (tr.get("records") or [])
    if res.get("task_modules"):
        done_n = sum(1 for x in all_recs if x.get("state") == "done")
        head = "✅ 完成 %d/%d 项（本轮 +%d 里程）" % (done_n, len(all_recs), res.get("task_earned", 0))
        kids: List[str] = []
        for x in all_recs:
            if x.get("state") == "done":
                p = (" +%s" % x["prize"]) if prize_num(x.get("prize")) else ""
                kids.append("✅ %s｜%s%s" % (x.get("cat", "任务"), x.get("title"), p))
            elif x.get("state") == "wait":
                kids.append("⏳ %s｜%s（%s）" % (x.get("cat", "任务"), x.get("title"), x.get("why") or "待完成"))
            elif x.get("state") == "fail":
                kids.append("⚠️ %s｜%s（%s）" % (x.get("cat", "任务"), x.get("title"), x.get("why") or "失败"))
        mods.append(("做任务赚里程", head, kids))
    else:
        mods.append(("做任务赚里程", "— 已跳过", []))

    inv = res.get("invite") or "-"
    inv_icon = "✅" if ("成功" in inv or "就绪" in inv or "待领" in inv) else "ℹ️"
    mods.append(("邀请助力", "%s %s" % (inv_icon, inv), []))

    ch = res.get("challenge") or {}
    if not ch:
        mods.append(("出行挑战", "— 已跳过", []))
    else:
        comp = ch.get("completed") or []
        chk_kids = ["✅ %s" % clean(x, 64) for x in comp[:10]]
        em = int(ch.get("earned_mileage") or 0)
        if comp:
            head = "✅ %s｜等级分 %s｜完成 %d 项%s" % (
                ch.get("grade", "-"), ch.get("score", "-"), len(comp),
                "（+%d 里程）" % em if em else "")
        else:
            head = "— %s｜等级分 %s｜本轮无可自动完成任务（付费/订单类已按红线过滤）" % (
                ch.get("grade", "-"), ch.get("score", "-"))
        mods.append(("出行挑战", head, chk_kids))

    bub = res.get("bubbles") or []
    mods.append(("里程气泡", ("✅ " + "；".join(bub)) if bub else "— 无待领气泡", []))

    for i, (title, head, kids) in enumerate(mods):
        last = (i == len(mods) - 1)
        branch = "└" if last else "├"
        log("   %s─ %s：%s" % (branch, title, head))
        for k in kids[:24]:
            log("   %s   %s" % (" " if last else "│", k))
        if len(kids) > 24:
            log("   %s   … 其余 %d 项省略" % (" " if last else "│", len(kids) - 24))

    if res.get("equity_travel"):
        log("   🎫 权益中心·出行权益：%d 项（%s%s）" % (
            len(res["equity_travel"]), "、".join(res["equity_travel"][:6]),
            "…" if len(res["equity_travel"]) > 6 else ""))
    if res.get("errors"):
        log("   ⚠️ 提示：%s" % "；".join(res["errors"][:3]))


def build_summary(results: List[Dict[str, Any]], inviter_label: str) -> str:
    date_s = datetime.datetime.now().strftime("%Y-%m-%d")
    lines = ["📅 账号单日总结 · %s" % date_s, ""]
    for i, r in enumerate(results, 1):
        if r.get("error"):
            lines.append("%d️⃣ 账号 %s：异常 %s" % (i, r.get("label"), r.get("error")))
            continue
        sc, ec = int(r.get("start_coin") or 0), int(r.get("end_coin") or 0)
        lines.append("%d️⃣ 账号 %s｜里程 %d → %d（%+d）" % (i, r.get("label"), sc, ec, ec - sc))
        sm = r.get("share_mileage") or {}
        sm_parts = []
        if sm.get("enrolled"):
            sm_parts.append("已报名(-%s)" % sm.get("pay_today", 0))
        elif sm.get("error"):
            sm_parts.append("报名失败(%s)" % sm.get("error"))
        else:
            sm_parts.append("未报名")
        chk = str(sm.get("checkin") or "-")
        if chk and chk != "-":
            sm_parts.append(chk)
        if sm.get("rows"):
            sm_parts.append("累计%d期/投入%d/收益%d/净%+d" % (
                len(sm["rows"]), sm.get("total_pay", 0), sm.get("total_get", 0),
                int(sm.get("total_get", 0)) - int(sm.get("total_pay", 0))))
        lines.append("   签到 %s｜打卡瓜分 %s" % (r.get("sign", "-"), "，".join(sm_parts)))
        task_txt = "完成 %d/%d 项(+%d)" % (r.get("task_done", 0), r.get("task_visible", 0), r.get("task_earned", 0))
        if r.get("pulldown_earned"):
            task_txt += "，含下拉+%d" % r.get("pulldown_earned")
        ch = r.get("challenge") or {}
        if ch:
            em = int(ch.get("earned_mileage") or 0)
            ch_txt = "%s 等级分%s 完成%d项%s" % (
                ch.get("grade", "-"), ch.get("score", "-"), len(ch.get("completed") or []),
                " (+%d里程)" % em if em else "")
        else:
            ch_txt = "已跳过"
        inv = r.get("invite") or "-"
        inv_short = inv if len(inv) <= 34 else inv[:34] + "…"
        bub = ("气泡+%d" % len(r.get("bubbles") or [])) if r.get("bubbles") else "气泡无"
        lines.append("   任务 %s｜邀请 %s｜出行挑战 %s｜%s" % (task_txt, inv_short, ch_txt, bub))
    ok = [r for r in results if not r.get("error")]
    if ok:
        ts_ = sum(int(r.get("start_coin") or 0) for r in ok)
        te_ = sum(int(r.get("end_coin") or 0) for r in ok)
        lines.append("")
        lines.append("合计：里程 %d → %d（%+d）｜账号 %d/%d 正常" % (
            ts_, te_, te_ - ts_, len(ok), len(results)))
    return "\n".join(lines)


def send_notify(title: str, content: str) -> None:
    try:
        for path in ("/ql/data/scripts/notify.py", "/ql/scripts/notify.py", "notify.py"):
            if os.path.exists(path):
                spec = importlib.util.spec_from_file_location("ql_notify", path)
                mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
                spec.loader.exec_module(mod)  # type: ignore[union-attr]
                if hasattr(mod, "send"):
                    mod.send(title, content)
                    log("📨 通知已通过青龙 notify 发送")
                    return
    except Exception as exc:
        log("⚠️ [通知] 青龙 notify 失败：%s" % clean(exc, 120))
        return
    token = (os.getenv("PUSH_PLUS_TOKEN", "") or "").strip()
    if not token:
        return
    try:
        http_json("https://www.pushplus.plus/send",
                  {"token": token, "title": title, "content": content, "template": "txt"})
        log("📨 通知已通过 PushPlus 发送")
    except Exception as exc:
        log("⚠️ [通知] PushPlus 失败：%s" % clean(exc, 120))


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def print_rules() -> None:
    log("📖 活动规则摘要")
    for k, v in (("签到", RULE_SIGN_SUMMARY), ("里程", RULE_MILEAGE_SUMMARY),
                 ("做任务赚里程", RULE_TASK_SUMMARY), ("打卡瓜分", RULE_SHARE_MILEAGE),
                 ("邀请助力", RULE_INVITE), ("出行挑战", RULE_CHALLENGE)):
        log("   【%s】%s" % (k, v))
    log("")


def main() -> int:
    raw = (os.getenv("YYB_SERVER", "") or "").strip()
    if not raw:
        log("❌ 未配置 YYB_SERVER（格式：地址@账号ID，多账号每行一条）")
        return 1
    accounts: List[Tuple[str, str]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "@" not in line or not all(v.strip() for v in line.rsplit("@", 1)):
            log("⚠️ 忽略格式错误的行：%s" % clean(line, 60))
            continue
        host, ref = line.rsplit("@", 1)
        accounts.append((host.strip(), ref.strip()))
    if not accounts:
        log("❌ YYB_SERVER 解析结果为空")
        return 1

    dry = (os.getenv("TC_DRY_RUN", "") or "").strip() == "1"
    allow_sm = True
    if (os.getenv("TC_SKIP_SHARE_MILEAGE", "") or "").strip() == "1":
        allow_sm = False
    if (os.getenv("TC_SHARE_MILEAGE", "") or "").strip() == "0":
        allow_sm = False
    opts = {
        "skip_tasks": (os.getenv("TC_SKIP_TASKS", "") or "").strip() == "1",
        "skip_invite": (os.getenv("TC_SKIP_INVITE", "") or "").strip() == "1",
        "skip_challenge": (os.getenv("TC_SKIP_CHALLENGE", "") or "").strip() == "1",
        "allow_share_mileage": allow_sm,
    }

    inviter_label = "#1（ref=%s）" % accounts[0][1]

    log("🏠 %s 启动 · 共 %d 个账号%s" % (APP_NAME, len(accounts), " · 干跑模式" if dry else ""))
    if opts["skip_invite"]:
        log("🔗 已关闭邀请助力")
    else:
        log("🔗 本轮首个运行账号为邀请人：%s；其余账号自动使用该账号邀请（单账号单日助力收益封顶=当日签到里程）" % inviter_label)
    log("🚫 红线：下单/点评/支付/付费类任务不执行且不显示；打卡瓜分每期自动支付 100 里程报名%s" % (
        "（已按开关关闭）" if not allow_sm else ""))
    log("")
    print_rules()

    results: List[Dict[str, Any]] = []
    inviter_share: Optional[str] = None
    for i, (host, ref) in enumerate(accounts, 1):
        label = "%s（ref=%s）" % (i, ref)
        log("-" * 62)
        try:
            r = run_account(host, ref, label, inviter_share, i == 1, dry, opts)
            if i == 1:
                inviter_share = r.get("share_guid") or None
            results.append(r)
        except Exception as exc:
            log("   ❌ 账号 %s 处理异常：%s" % (label, clean(exc, 160)))
            results.append({"label": label, "ref": ref, "error": clean(exc, 160)})

    summary = build_summary(results, inviter_label)
    log("\n" + "=" * 62)
    log(summary)
    log("=" * 62)
    send_notify("同程旅行账号单日总结 · %s" % datetime.datetime.now().strftime("%Y-%m-%d"), summary)
    return 1 if any(r.get("error") for r in results) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
