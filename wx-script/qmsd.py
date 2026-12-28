#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
name: 全棉时代签到+种棉花+棉花工厂
cron: 30 8 * * *
依赖: requests；通知可选青龙自带 notify.py

覆盖两个小游戏：
  1. 种棉花      sg01.purcotton.com      每日签到 / 逛甄选好棉品 / 浏览新人专区 / 领水滴
  2. 棉花工厂    cottonfactory.purcotton.com  签到打卡 / 三餐福袋 / 游戏任务(水刺、清洗烘干、答题PK) / 浏览任务(新人专区、棉花知多少) / 领棉力值

环境变量（仅 YYB 协议端方式，无需手工抓 H5 链接 / token）：
  PURCOTTON_YYB_SERVER  YYB 协议端：服务地址@账号标识，多账号换行，例如：
                   http://HOST:PORT@ACCOUNT_REF
                   脚本会请求 YYB /wxapp/getCode 拿 wx.login code，再调
                   GET nmp.pureh2b.com/api/wx/main/login?code=xxx 换回 token/code 自动填充。
                   YYB_API_KEY / YYB_PROTOCOL_TOKEN 可选，协议端开启鉴权时填。
                   未配置时自动回退读取通用变量 YYB_SERVER。
  PURCOTTON_APPID  默认 wxdfcaa44b1aa891a7
  PURCOTTON_PHONE  手机号（仅种棉花/工厂浏览任务上报 completetask 的表单参数，可留空：
                   YYB 登录会返回 member.phone 自动回填；留空时服务端按 token 识别用户）
  PURCOTTON_SIGN_ID 签到活动 ID，默认 QD26090003
  PURCOTTON_TIDS   额外补领水滴的 tid（逗号分隔，默认空）：任务列表里
                   「今日已完成但未领取」的任务会自动补领，此处一般无需填写
  PURCOTTON_DELAY  浏览任务之间的等待秒数，默认 5
  PURCOTTON_SG     默认 1，设 0 关闭「种棉花」
  PURCOTTON_SG_DAILY_WATER 默认 1；种棉花树旁「xx g 可领取」每日水滴（POST get-today-water，每天 1 次）
  PURCOTTON_SG_SUNSHINE 默认 1；种棉花自动收取页面上的阳光气泡（每次 +20，领到当日上限）
  PURCOTTON_SG_SUNSHINE_MAX 单次最多领取阳光次数，默认 20
  PURCOTTON_SG_USE_SUNSHINE 默认 1；收阳光后自动「使用阳光」：消耗 100 阳光换
                    speed_num 次双倍成长（默认 5 次浇水翻倍），仅 7:00-19:00 可用
  PURCOTTON_SG_USE_SUNSHINE_MAX 单次运行最多使用阳光次数，默认 0=不限（受阳光余额限制）
  PURCOTTON_SG_ANSWER   默认 1；种棉花自动做「庄园小课堂」每日 3 题（答案会缓存到同目录
                        .purcotton_answers.json，下次遇到同题直接答对；最后自动开宝箱）
  PURCOTTON_SG_WATER     默认 1；种棉花自动浇水（把现有水滴浇到树上，直到水滴不足或树成熟）
  PURCOTTON_SG_WATER_MAX 种棉花单次运行最多浇水次数，默认 0=不限
  PURCOTTON_CF     默认 1，设 0 关闭「棉花工厂」
  PURCOTTON_WATER  默认 1：任务完成后自动进入当前关卡「加棉力」，把现有棉力值花完（设 0 关闭）
  PURCOTTON_CF_WATER_MAX 棉花工厂单次运行最多加棉力次数，默认 0=不限
  PURCOTTON_NOTIFY 默认 1，设 0 关闭通知

种棉花任务覆盖（按 task/list 的 type 自动处理）：
  type 1  签到打卡      task/complete-task {tid}
  type 4  三餐福袋      task/complete-task {tid}（7-12 / 14-17 / 18-22 每时段 1 次，+5g）
  type 6  逛甄选好棉品  nmp completetask action=browse_venue + receive-task-water（每日 day_reward_num 次）
  type 13 浏览新人专区  nmp completetask action=browse_new_user_zone + receive-task-water（每日 day_reward_num 次）
  type 14 庄园小课堂    /api/answer 取题 -> /api/answer/complete 逐题提交 -> /api/answer/open-box 开宝箱
  type 15 棉花工厂领棉力 task/complete-manual-task {tid} -> receive-task-water {tid}（+15g）

棉花工厂额外：
  - 储压器「闪电」：tree.status>=2 且当日未领时 POST get-today-water（+50 棉力值，次日再领）

说明：token 由 YYB 协议端自动获取——每次运行先 /wxapp/getCode 取 wx.login code，
      再经 /api/wx/main/login 换取新 token，无需手工抓包，自动续期；两个游戏共用同一份登录态。
      已移除手工 H5 链接方式（PURCOTTON_URL / PURCOTTON_TOKEN / PURCOTTON_CODE）。
"""
import hashlib
import json
import os
import random
import re
import sys
import time
import uuid
from urllib.parse import urlsplit

import requests

# Windows 控制台 UTF-8 输出
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

APP_ID_DEFAULT = "wxdfcaa44b1aa891a7"
PHONE_DEFAULT = ""
SIGN_ID_DEFAULT = "QD26090003"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 "
    "MicroMessenger/7.0.20.1781(0x6700143B) NetType/WIFI MiniProgramEnv/Windows "
    "WindowsWechat/WMPF WindowsWechat(0x63090a13) UnifiedPCWindowsWechat(0xf254210b) XWEB/26318"
)
UA_MP = UA + " miniProgram/" + APP_ID_DEFAULT

NMP_BASE = "https://nmp.pureh2b.com"
SG_BASE = "https://sg01.purcotton.com"
WECHAT_REFERER = "https://servicewechat.com/%s/1393/page-frame.html"


def log(msg):
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ---- YYB 协议端：wx.login code -> nmp /api/wx/main/login 换 token ----
YYB_LOGIN_PATH = "/api/wx/main/login"


def is_yyb_line(line):
    """判断一行是否为 YYB 配置：服务地址@账号标识（无 ? & 等 URL query）"""
    line = line.strip()
    if not line or "@" not in line:
        return False
    if "?" in line or "&" in line or "/h5" in line:
        return False
    left, right = line.rsplit("@", 1)
    if not right or any(c in right for c in "/:?#& "):
        return False
    return left.startswith(("http://", "https://", "localhost", "127.0.0.1")) or "." in left or ":" in left


def mask_secret(value, keep=2):
    """日志脱敏：只保留首尾少量字符，其余用 * 代替"""
    s = str(value or "")
    if not s:
        return "(空)"
    if len(s) <= keep * 2:
        return "*" * len(s)
    return s[:keep] + "*" * (len(s) - keep * 2) + s[-keep:]


def mask_phone(value):
    """手机号脱敏：保留前 3 后 2，如 135****26"""
    s = str(value or "")
    if not s:
        return "(空)"
    if len(s) <= 5:
        return "*" * len(s)
    return s[:3] + "*" * (len(s) - 5) + s[-2:]


def parse_yyb_account(line):
    """解析 YYB 行 -> 账号 dict（token 运行时由 refresh_token_by_yyb 填充）"""
    server, ref = (x.strip() for x in line.strip().rsplit("@", 1))
    if not server.startswith(("http://", "https://")):
        server = "http://" + server
    u = urlsplit(server)
    if not u.hostname or not ref or u.query or u.fragment or u.username:
        log("警告：YYB_SERVER 格式应为 服务地址@账号标识，已跳过该行（长度 %d）" % len(line))
        return None
    return {
        "token": "",
        # 同一账号固定 UUID 作为会话 code（uuid5 派生）：避免每次运行换 code 把上一会话顶掉
        "code": str(uuid.uuid5(uuid.NAMESPACE_URL, "purcotton-yyb:" + ref)),
        "appid": os.environ.get("PURCOTTON_APPID", APP_ID_DEFAULT),
        "phone": os.environ.get("PURCOTTON_PHONE", PHONE_DEFAULT),
        "yyb_server": server.rstrip("/"),
        "yyb_ref": ref,
    }


def yyb_call(acc, endpoint, **extra):
    """调用 YYB 协议端：POST {server}/wxapp/{endpoint} {ref, app_id, ...}"""
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get("YYB_API_KEY", "").strip() or os.environ.get("YYB_PROTOCOL_TOKEN", "").strip()
    if api_key:
        headers["Authorization"] = api_key if " " in api_key else "Bearer " + api_key
    payload = {"ref": acc["yyb_ref"], "app_id": acc["appid"]}
    payload.update(extra)
    try:
        r = requests.post(acc["yyb_server"] + "/wxapp/" + endpoint, headers=headers,
                          json=payload, timeout=(10, 60))
    except requests.RequestException as e:
        raise RuntimeError("YYB %s 网络异常: %s" % (endpoint, type(e).__name__))
    if r.status_code != 200:
        raise RuntimeError("YYB %s HTTP %s" % (endpoint, r.status_code))
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError("YYB %s 响应非JSON" % endpoint)
    result = as_dict(body.get("data")).get("result")
    if body.get("code") != 0 or not isinstance(result, dict):
        raise RuntimeError("YYB %s 失败（检查账号授权与 YYB 日志）" % endpoint)
    return result


def yyb_get_code(acc):
    code = yyb_call(acc, "getCode").get("code")
    if not isinstance(code, str) or not code.strip():
        raise RuntimeError("YYB 未返回有效 wx.login code")
    return code.strip()


def wx_login_by_code(code, acc):
    """GET https://nmp.pureh2b.com/api/wx/main/login?code=<wx.login code> -> token"""
    headers = {
        "host": "nmp.pureh2b.com",
        "x-request-category": "internal",
        "xweb_xhr": "1",
        "code": acc.get("code") or str(uuid.uuid4()),
        "x-client-time": now_ms(),
        "tag": "v3.0",
        "user-agent": UA,
        "content-type": "application/json;charset=UTF-8",
        "accept": "*/*",
        "sec-fetch-site": "cross-site",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
        "referer": WECHAT_REFERER % acc["appid"],
        "accept-language": "zh-CN,zh;q=0.9",
        "priority": "u=1, i",
    }
    try:
        r = requests.get(NMP_BASE + YYB_LOGIN_PATH, params={"code": code},
                         headers=headers, timeout=20)
    except requests.RequestException as e:
        raise RuntimeError("登录请求异常: %s" % type(e).__name__)
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError("登录响应非JSON（HTTP %s）" % r.status_code)
    if not isinstance(body, dict):
        raise RuntimeError("登录响应格式异常")
    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        msg = body.get("message") or body.get("msg") or ("code=%s" % body.get("code"))
        raise RuntimeError("登录失败: %s" % str(msg)[:80])
    return token, body


def refresh_token_by_yyb(acc):
    """YYB getCode -> nmp wx/main/login 换新 token，并回填账号手机号"""
    for attempt in (1, 2):
        try:
            code = yyb_get_code(acc)
            token, body = wx_login_by_code(code, acc)
            acc["token"] = token
            member = as_dict(body.get("member"))
            if member.get("phone"):
                acc["phone"] = str(member["phone"])
            # 会员积分（积分页显示可用积分 availablePoint；accountAllPoint 为累计积分）
            if member.get("availablePoint") is not None or member.get("accountAllPoint") is not None:
                acc["points"] = member.get("availablePoint")
                acc["points_all"] = member.get("accountAllPoint")
            log("YYB 登录成功: phone=%s nickname=%s token=***（长度 %d）" %
                (mask_phone(member.get("phone") or acc.get("phone")), member.get("nickname") or "", len(token)))
            return True
        except Exception as e:
            log("YYB 换取 token 失败(第%d次): %s" % (attempt, e))
            time.sleep(1.5)
    return False


def parse_account(line):
    """解析一行账号配置：仅支持 YYB 协议端方式（服务地址@账号标识）"""
    line = line.strip()
    if not line:
        return None
    if not is_yyb_line(line):
        log("警告：配置行不是 YYB 格式（应为 服务地址@账号标识），已跳过（长度 %d）" % len(line))
        return None
    return parse_yyb_account(line)


def now_ms():
    return str(int(time.time() * 1000))


def make_headers_nmp(acc):
    """nmp.pureh2b.com 站点（内部接口，x-request-category: internal）"""
    return {
        "host": "nmp.pureh2b.com",
        "x-request-category": "internal",
        "xweb_xhr": "1",
        "code": acc["code"],
        "x-client-time": now_ms(),
        "tag": "v3.0",
        "user-agent": UA,
        "content-type": "application/json;charset=UTF-8",
        "token": acc["token"],
        "accept": "*/*",
        "sec-fetch-site": "cross-site",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
        "referer": WECHAT_REFERER % acc["appid"],
        "accept-language": "zh-CN,zh;q=0.9",
    }


def make_headers_sg(acc):
    """sg01.purcotton.com 游戏站点"""
    return {
        "host": "sg01.purcotton.com",
        "user-agent": UA_MP,
        "accept": "application/json, text/plain, */*",
        "code": acc["code"],
        "app-id": acc["appid"],
        "token": acc["token"],
        "origin": SG_BASE,
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
        "referer": (
            SG_BASE + "/h5/?token=" + acc["token"].replace("/", "%2F").replace("=", "%3D")
            + "&code=" + acc["code"] + "&app_id=" + acc["appid"]
            + "&aegisNavTime=" + now_ms()
        ),
        "accept-language": "zh-CN,zh;q=0.9",
    }


def http_request(method, url, headers, data=None, json_body=None, retry=2, timeout=20):
    last_err = None
    for attempt in range(1, retry + 2):
        try:
            if json_body is not None:
                headers = dict(headers)
                headers["content-type"] = "application/json;charset=UTF-8"
                resp = requests.request(method, url, headers=headers,
                                        data=json.dumps(json_body, ensure_ascii=False).encode("utf-8"),
                                        timeout=timeout)
            else:
                resp = requests.request(method, url, headers=headers, data=data, timeout=timeout)
            text = resp.text
            try:
                body = resp.json()
            except ValueError:
                body = {"_raw": text[:500]}
            if not isinstance(body, dict):
                # 接口偶尔返回 JSON 数组/字符串等非对象顶层结构，统一包成 dict，避免调用方 .get 崩溃
                body = {"_raw": body}
            return resp.status_code, body
        except Exception as e:
            last_err = e
            if attempt <= retry:
                time.sleep(1.5 * attempt)
    return -1, {"_error": str(last_err)}


def is_ok(body):
    """兼容 code=0 / code=200 / success=true 等返回格式"""
    if not isinstance(body, dict):
        return False
    if body.get("success") is True:
        return True
    code = body.get("code")
    if code in (0, 200, "0", "200"):
        return True
    if code is None and ("data" in body or "result" in body):
        return True
    return False


def as_dict(obj):
    """安全取 dict：接口 data 可能是 [] / None / 非 dict，统一转成 dict"""
    return obj if isinstance(obj, dict) else {}


_SENSITIVE_KEY_HINTS = ("token", "phone", "mobile", "openid", "unionid", "secret", "session_key", "cookie")


def _redact(obj):
    """递归脱敏响应中的敏感键（token/phone/openid 等），仅用于日志输出"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if not isinstance(v, (dict, list)) and any(h in str(k).lower() for h in _SENSITIVE_KEY_HINTS):
                out[k] = "***"
            else:
                out[k] = _redact(v)
        return out
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    return obj


def brief(body, limit=400):
    s = json.dumps(_redact(body), ensure_ascii=False)
    return s if len(s) <= limit else s[:limit] + "..."


_SIGNED_HINTS = ("已签到", "已经签到", "重复签", "不用重复", "今日已签", "签到成功")
_CAP_HINTS = ("达到上限", "已达上限", "已达今日上限", "次数已用完")


def _msg_of(resp):
    """取接口返回里的提示文案（兼容 message / msg / error）"""
    if not isinstance(resp, dict):
        return ""
    return str(resp.get("message") or resp.get("msg") or resp.get("error") or "")


def do_sign_in(acc):
    url = NMP_BASE + "/api/new/member/sign/signIn"
    sign_id = os.environ.get("PURCOTTON_SIGN_ID", SIGN_ID_DEFAULT)
    body = {"signType": 1, "signInId": sign_id}
    status, resp = http_request("POST", url, make_headers_nmp(acc), json_body=body)
    msg = _msg_of(resp)
    if any(h in msg for h in _SIGNED_HINTS):
        log("签到 -> 今日已签到 | %s" % brief(resp))
        return True, resp
    if is_ok(resp):
        log("签到 signInId=%s -> HTTP %s OK | %s" % (sign_id, status, brief(resp)))
        return True, resp
    # 首次请求判失败时重试一次：若首次其实已签成功但返回异常，重试会返回「当天已经签到」即可判成功
    time.sleep(random.uniform(1.5, 2.5))
    status2, resp2 = http_request("POST", url, make_headers_nmp(acc), json_body=body)
    msg2 = _msg_of(resp2)
    if any(h in msg2 for h in _SIGNED_HINTS):
        log("签到 signInId=%s -> 重试后确认今日已签到 | %s" % (sign_id, brief(resp2)))
        return True, resp2
    if is_ok(resp2):
        log("签到 signInId=%s -> 重试 HTTP %s OK | %s" % (sign_id, status2, brief(resp2)))
        return True, resp2
    log("签到 signInId=%s -> HTTP %s FAIL | %s | 重试仍失败: %s" %
        (sign_id, status, brief(resp), brief(resp2)))
    return False, resp2


def do_complete_task(acc, action, source="guoyuan"):
    url = NMP_BASE + "/api/purcotton/completetask"
    headers = make_headers_nmp(acc)
    # completetask 用表单编码
    headers["content-type"] = "application/x-www-form-urlencoded;charset=UTF-8"
    data = {"action": action, "phone": acc["phone"], "from": source}
    status, resp = http_request("POST", url, headers, data=data)
    msg = _msg_of(resp)
    if any(h in msg for h in _CAP_HINTS):
        log("浏览任务 action=%s(%s) -> 今日已达上限（视为已完成） | %s" %
            (action, source, brief(resp)))
        return True, resp
    ok = is_ok(resp)
    log("浏览任务 action=%s(%s) -> HTTP %s %s | %s" %
        (action, source, status, "OK" if ok else "FAIL", brief(resp)))
    return ok, resp


def do_task_list(acc):
    url = SG_BASE + "/api/task/list"
    status, resp = http_request("GET", url, make_headers_sg(acc))
    log("任务列表 -> HTTP %s | %s" % (status, brief(resp, 800)))
    return resp


def find_receivable_tids(task_resp):
    """从任务列表的 task_user_info 中找出：今日已完成、但今日尚未领取的任务 id"""
    today = time.strftime("%Y-%m-%d")
    found = []
    data = as_dict(task_resp.get("data")) if isinstance(task_resp, dict) else {}
    infos = data.get("task_user_info") or []
    if isinstance(infos, list):
        for info in infos:
            if not isinstance(info, dict):
                continue
            if str(info.get("complete_date", "")) == today and str(info.get("receive_date", "")) != today:
                tid = info.get("task_id")
                if tid is not None and str(tid).isdigit():
                    found.append(str(tid))
    return found


def do_receive_water(acc, tid):
    url = SG_BASE + "/api/task/receive-task-water"
    headers = make_headers_sg(acc)
    status, resp = http_request("POST", url, headers, json_body=sg_sign_body({"tid": int(tid)}))
    ok = is_ok(resp)
    log("领取水滴 tid=%s -> HTTP %s %s | %s" % (tid, status, "OK" if ok else "FAIL", brief(resp)))
    return ok, resp


# ---- 种棉花：浇水（sg01 接口签名 timestamp + sign） ----
SG_WATER_SECRET = "z0hQTvC21f8SXlLbL9Hv"


def sg_sign_body(body):
    """sg01 写接口签名：参数按 key 排序拼 k=v&k=v，尾部接 +SECRET 取 MD5 大写"""
    e = {k: v for k, v in body.items() if v not in (None, "")}
    e["timestamp"] = int(time.time() * 1000)
    raw = "&".join("%s=%s" % (k, v) for k, v in sorted(e.items()))
    e["sign"] = hashlib.md5((raw + SG_WATER_SECRET).encode("utf-8")).hexdigest().upper()
    return e


# ---- 种棉花：任务列表统一处理（签到 / 三餐福袋 / 领棉力 / 小课堂答题 / 浏览） ----
ANSWER_BANK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".purcotton_answers.json")


def sg_post(acc, path, body):
    """sg01 写接口：自动补 timestamp + sign（MD5 大写）"""
    status, resp = http_request("POST", SG_BASE + path, make_headers_sg(acc), json_body=sg_sign_body(body))
    return status, resp, is_ok(resp)


def sg_login(acc):
    """种棉花进入游戏先登记会话：POST /api/login（无需签名，body invite_source/channel）
    新账号 / 换设备未调该接口时，sg01 其他接口会返回 403「当前游戏已经登录了哦」"""
    status, resp = http_request("POST", SG_BASE + "/api/login", make_headers_sg(acc),
                                json_body={"invite_source": "normal", "channel": ""})
    ok = is_ok(resp)
    d = as_dict(resp.get("data")) if isinstance(resp, dict) else {}
    log("种棉花会话登录 -> HTTP %s %s | user_id=%s phone=%s%s" % (
        status, "OK" if ok else "FAIL", d.get("id"), mask_phone(d.get("phone")),
        "" if ok else (" | " + brief(resp, 200))))
    return ok, d


def sg_ensure_tree(acc):
    """种棉花初始种树：账号还没有树时自动选第一个种子种下（否则无法浇水/成长）
    前端流程：GET /api/prize/home 取种子列表 -> POST /api/watch-anime -> POST /api/gain-tree {prize_id}
    返回 True=已有树或种树成功"""
    headers = make_headers_sg(acc)
    _, idx = http_request("GET", SG_BASE + "/api/index", headers)
    tree = as_dict(idx.get("data")).get("tree")
    if tree:
        return True
    _, ph = http_request("GET", SG_BASE + "/api/prize/home", headers)
    seeds = [s for s in (as_dict(ph.get("data")).get("list") or [])
             if isinstance(s, dict) and s.get("id") is not None]
    if not seeds:
        log("种棉花种树: 未取到可选种子 | %s" % brief(ph, 200))
        return False
    seed = seeds[0]
    _, wr = http_request("POST", SG_BASE + "/api/watch-anime", headers, json_body={})
    log("种棉花种树: watch-anime -> %s | %s" % ("OK" if is_ok(wr) else "FAIL", brief(wr, 160)))
    time.sleep(random.uniform(1.0, 2.0))
    _, gr = http_request("POST", SG_BASE + "/api/gain-tree", headers, json_body={"prize_id": seed["id"]})
    ok = is_ok(gr)
    log("种棉花种树: gain-tree prize_id=%s(%s) -> %s | %s" % (
        seed["id"], seed.get("title") or "", "OK" if ok else "FAIL", brief(gr, 220)))
    return ok


def sg_task_list(acc):
    status, resp = http_request("GET", SG_BASE + "/api/task/list", make_headers_sg(acc))
    ok = is_ok(resp)
    log("种棉花任务列表 -> HTTP %s %s" % (status, "OK" if ok else ("FAIL " + brief(resp, 200))))
    return as_dict(as_dict(resp).get("data"))


def in_time_window(task, hour):
    """三餐福袋 type=4 等按时间窗开启：hour 是否落在 first/second/three 任一区间"""
    windows = ((task.get("first_start"), task.get("first_end")),
               (task.get("second_start"), task.get("second_end")),
               (task.get("three_start"), task.get("three_end")))
    for s, e in windows:
        try:
            s_i, e_i = int(str(s)), int(str(e))
        except (TypeError, ValueError):
            continue
        if e_i > s_i and s_i <= hour < e_i:
            return True
    return False


def fubao_state(task, info, today):
    """三餐福袋状态：open=当前时段可领 / done=当前时段已领 / closed=不在开启时段。
    以 complete_time 所在小时判断上次领取属于哪个时段，过时段后可再次领取。"""
    hour = int(time.strftime("%H"))
    if not in_time_window(task, hour):
        return "closed"
    if str(info.get("complete_date") or "") == today:
        try:
            ch = int(time.strftime("%H", time.localtime(int(info.get("complete_time") or 0))))
        except (TypeError, ValueError, OSError):
            ch = -1
        if ch >= 0 and in_time_window(task, ch):
            return "done"
    return "open"


def task_progress(task, info, today):
    """返回 (今日完成次数, 今日领取次数, 每日上限)"""
    limit = int(task.get("day_reward_num") or 1)
    done_n = int(info.get("complete_num") or 0) if str(info.get("complete_date") or "") == today else 0
    recv_n = int(info.get("receive_num") or 0) if str(info.get("receive_date") or "") == today else 0
    return done_n, recv_n, limit


def do_sg_sign_task(acc, task, info, today):
    """签到打卡（type 1）：task/complete-task {tid}，完成即自动到账"""
    tid = int(task.get("id"))
    title = task.get("title") or ("task%s" % tid)
    done_n, _, limit = task_progress(task, info, today)
    if done_n >= limit:
        log("  种棉花[%s] 今日已完成" % title)
        return False
    _, r, ok = sg_post(acc, "/api/task/complete-task", {"tid": tid})
    gw = as_dict(r.get("data")).get("get_water")
    log("  种棉花[%s] -> %s%s | %s" % (title, "OK" if ok else "FAIL",
                                       (" +%s水滴" % gw) if ok and gw else "", brief(r, 200)))
    if ok:
        time.sleep(random.uniform(1.0, 2.0))
    return ok


def do_sg_fubao(acc, task, info, today):
    """三餐福袋（type 4）：7-12 / 14-17 / 18-22 每时段可领 1 次，+5g 水滴"""
    tid = int(task.get("id"))
    title = task.get("title") or ("task%s" % tid)
    state = fubao_state(task, info, today)
    if state == "closed":
        log("  种棉花[%s] 不在开启时段，跳过" % title)
        return False
    if state == "done":
        log("  种棉花[%s] 本时段已领取" % title)
        return False
    _, r, ok = sg_post(acc, "/api/task/complete-task", {"tid": tid})
    gw = as_dict(r.get("data")).get("get_water")
    log("  种棉花[%s] -> %s%s | %s" % (title, "OK" if ok else "FAIL",
                                       (" +%s水滴" % gw) if ok and gw else "", brief(r, 200)))
    if ok:
        time.sleep(random.uniform(1.0, 2.0))
    return ok


def do_sg_factory_power(acc, task, info, today):
    """【趣】棉花工厂领棉力（type 15）：先去完成（complete-manual-task）再领 15g 水滴"""
    tid = int(task.get("id"))
    title = task.get("title") or ("task%s" % tid)
    done_n, recv_n, limit = task_progress(task, info, today)
    if done_n >= limit and recv_n >= limit:
        log("  种棉花[%s] 今日已完成" % title)
        return False
    if done_n < limit:
        _, r, ok = sg_post(acc, "/api/task/complete-manual-task", {"tid": tid, "relate_id": 0})
        log("  种棉花[%s] 去完成上报 -> %s | %s" % (title, "OK" if ok else "FAIL", brief(r, 200)))
        if not ok:
            return False
        time.sleep(random.uniform(1.0, 2.0))
    if recv_n < limit:
        ok, _ = do_receive_water(acc, tid)
        return ok
    return False


def sg_browse_action(title, tid):
    """种棉花浏览任务 -> nmp completetask 的 action"""
    t = title or ""
    if str(tid) == "6" or "甄选" in t:
        return "browse_venue"
    if str(tid) == "13" or "新人专区" in t:
        return "browse_new_user_zone"
    return None


def do_sg_browse(acc, task, info, today):
    """种棉花浏览类（type 6 逛甄选好棉品 / type 13 浏览新人专区）：
    每日可做 day_reward_num 次：nmp completetask(action, from=guoyuan) 上报 + 逐次领水滴"""
    tid = int(task.get("id"))
    title = task.get("title") or ("task%s" % tid)
    delay = float(os.environ.get("PURCOTTON_DELAY", "5"))
    action = sg_browse_action(title, tid)
    if not action:
        log("  种棉花[%s] 未识别的浏览任务，跳过" % title)
        return 0
    done_n, recv_n, limit = task_progress(task, info, today)
    got = 0
    # 先补领：今日已完成但没领水的
    while recv_n < done_n and recv_n < limit:
        if do_receive_water(acc, tid):
            recv_n += 1
            got += 1
            time.sleep(random.uniform(1.0, 2.0))
        else:
            break
    if done_n >= limit and recv_n >= limit:
        log("  种棉花[%s] 今日已完成(%d/%d)" % (title, recv_n, limit))
        return got
    # 循环上报 + 领奖，直到做满 day_reward_num 次
    while done_n < limit and recv_n < limit:
        ok, _ = do_complete_task(acc, action, "guoyuan")
        if not ok:
            break
        done_n += 1
        time.sleep(random.uniform(1.0, 2.0))
        if do_receive_water(acc, tid):
            recv_n += 1
            got += 1
        time.sleep(random.uniform(delay, delay + 2))
    log("  种棉花[%s] 浏览进度 %d/%d（本轮领到 %d 次）" % (title, recv_n, limit, got))
    return got


def load_answer_bank():
    try:
        with open(ANSWER_BANK_FILE, "r", encoding="utf-8") as f:
            bank = json.load(f)
        return bank if isinstance(bank, dict) else {}
    except Exception:
        return {}


def save_answer_bank(bank):
    try:
        with open(ANSWER_BANK_FILE, "w", encoding="utf-8") as f:
            json.dump(bank, f, ensure_ascii=False, indent=1)
    except Exception as e:
        log("答案库保存失败: %s" % e)


def guess_exam_choice(exam):
    """首次遇到的题目猜答案：解析文本命中选项优先，其次是非题正向规则，兜底选 A"""
    opts = {}
    for k in ("A", "B", "C", "D"):
        v = exam.get(k)
        if v not in (None, ""):
            opts[k] = str(v).strip()
    if not opts:
        return "A"
    parsing = str(exam.get("parsing") or "")
    if parsing:
        hits = [(l, parsing.count(v)) for l, v in opts.items() if v and v in parsing]
        if hits:
            hits.sort(key=lambda x: (-x[1], x[0]))
            return hits[0][0]
        if any(w in parsing for w in ("不建议", "不宜", "不能", "不要", "不可以", "错误")):
            for l, v in opts.items():
                if any(v == w or v.startswith(w) for w in ("错", "不能", "不可以", "否", "错误", "不对")):
                    return l
    if len(opts) == 2:
        title = str(exam.get("title") or "")
        for l, v in opts.items():
            if any(v == w or v.startswith(w) for w in ("对", "能", "可以", "是", "正确")):
                return l
        if any(w in title for w in ("不要", "不能", "不可以", "对吗", "是不是", "是否正确", "需要")):
            for l, v in opts.items():
                if v.startswith(("对", "能", "可以", "是", "正确")):
                    return l
    return "A"


def do_sg_quiz(acc, task, info, today):
    """庄园小课堂（type 14）：GET /api/answer 取题 -> /api/answer/complete 逐题提交 -> open-box 开宝箱
    答案缓存于 .purcotton_answers.json（按题干文本），答完后记录服务端返回的正确答案，下次必对"""
    tid = int(task.get("id") or 14)
    title = task.get("title") or "庄园小课堂"
    done_task, _, limit = task_progress(task, info, today)
    if done_task >= limit:
        log("  种棉花[%s] 今日已完成(%d/%d)" % (title, done_task, limit))
        return 0, 0
    status, r = http_request("GET", SG_BASE + "/api/answer", make_headers_sg(acc))
    if not is_ok(r):
        log("  种棉花[%s] 取题失败: %s" % (title, brief(r, 200)))
        return 0, 0
    d = as_dict(r.get("data"))
    exams = d.get("exams") or []
    done_n = int(d.get("complete_num") or 0)
    bank = load_answer_bank()
    bank_changed = False
    cnt = 0
    water = 0
    box_id = 0
    for idx, e in enumerate(exams):
        if idx < done_n:
            continue
        key = str(e.get("title") or "").strip()
        choice = bank.get(key)
        if choice not in ("A", "B", "C", "D") or not e.get(choice):
            choice = guess_exam_choice(e)
        _, rr, ok = sg_post(acc, "/api/answer/complete",
                            {"answer": choice, "exam_id": e.get("id"), "tid": tid})
        if not ok:
            log("  种棉花[%s] 第%d题提交失败: %s" % (title, idx + 1, brief(rr, 200)))
            break
        dd = as_dict(rr.get("data"))
        cnt += 1
        gw = int(dd.get("get_water") or 0)
        water += gw
        right = dd.get("answer")
        if isinstance(right, str) and right in ("A", "B", "C", "D") and bank.get(key) != right:
            bank[key] = right
            bank_changed = True
        if dd.get("box_id"):
            box_id = dd.get("box_id")
        log("  种棉花[%s] 第%d题「%s」选%s -> %s +%d水" %
            (title, idx + 1, key[:20], choice, "正确" if dd.get("win") else "错误(答案%s)" % right, gw))
        time.sleep(random.uniform(1.0, 2.0))
    if box_id:
        time.sleep(random.uniform(0.8, 1.6))
        _, rb, okb = sg_post(acc, "/api/answer/open-box", {"box_id": box_id})
        if okb:
            gw = int(as_dict(rb.get("data")).get("get_water") or 0)
            water += gw
            log("  种棉花[%s] 开宝箱 +%d水" % (title, gw))
        else:
            log("  种棉花[%s] 开宝箱失败: %s" % (title, brief(rb, 200)))
    if bank_changed:
        save_answer_bank(bank)
    log("  种棉花[%s] 共答 %d 题，得水 %d" % (title, cnt, water))
    return cnt, water


def do_sg_use_sunshine(acc):
    """种棉花「使用阳光」加速生长：POST /api/sunshine-task/complete-task {tid}（sign）
    消耗 use_sunshine_num(100) 阳光 -> 获得 speed_num(5) 次双倍成长（接下来每次浇水成长翻倍）。
    规则：仅白天 7:00-19:00 可用；阳光不足 100 返回 code 400「阳光不足」。
    返回 (使用次数, 累计获得加速次数, 剩余阳光)"""
    hour = int(time.strftime("%H"))
    if not (7 <= hour < 19):
        log("种棉花使用阳光: 当前时段(19:00-次日7:00)不可使用，跳过")
        return 0, 0, None
    hs = make_headers_sg(acc)
    status, lst = http_request("GET", SG_BASE + "/api/sunshine-task/list", hs)
    if not is_ok(lst):
        log("种棉花使用阳光: 取阳光任务失败 | %s" % brief(lst))
        return 0, 0, None
    tasks = as_dict(lst.get("data")).get("tasks") or []
    task = None
    for t in tasks:
        if isinstance(t, dict) and t.get("type") == 1:
            task = t
            break
    if not task:
        log("种棉花使用阳光: 未找到加速任务(type=1)，跳过")
        return 0, 0, None
    tid = task.get("id")
    need = int(task.get("use_sunshine_num") or 100)
    max_n = int(os.environ.get("PURCOTTON_SG_USE_SUNSHINE_MAX", "0") or 0)
    cnt = 0
    boosted = 0
    balance = None
    last_msg = ""
    while True:
        if max_n > 0 and cnt >= max_n:
            break
        _, idx = http_request("GET", SG_BASE + "/api/index", hs)
        balance = as_dict(as_dict(idx.get("data")).get("user")).get("sunshine")
        try:
            cur = int(balance or 0)
        except (TypeError, ValueError):
            cur = 0
        if cur < need:
            last_msg = "阳光不足(%s<%d)" % (balance, need)
            break
        _, r, ok = sg_post(acc, "/api/sunshine-task/complete-task", {"tid": int(tid)})
        if not ok:
            last_msg = str(as_dict(r).get("msg") or as_dict(r).get("message") or brief(r, 120))
            break
        rd = as_dict(r.get("data"))
        cnt += 1
        try:
            boosted += int(rd.get("speed_num") or task.get("speed_num") or 0)
        except (TypeError, ValueError):
            pass
        if rd.get("sy_sunshine") is not None:
            balance = rd.get("sy_sunshine")
        log("  种棉花使用阳光 第%d次 -> 消耗%s 阳光 | 当前阳光 %s | 剩余双倍加速 %s 次" %
            (cnt, rd.get("use_sunshine", need), rd.get("sy_sunshine"), rd.get("sy_sunshine_speed_cnt")))
        time.sleep(random.uniform(0.8, 1.6))
    log("种棉花使用阳光: 共 %d 次，获得 %d 次双倍浇水，当前阳光 %s%s" %
        (cnt, boosted, balance if balance is not None else "?", (" | " + last_msg) if last_msg else ""))
    return cnt, boosted, balance


def do_sg_daily_water(acc):
    """种棉花每日水滴：树旁「xx g 可领取」气泡（POST /api/get-today-water，无需签名）
    每天 1 次，index.today != user_info.get_water_date 表示今日未领；次日可再领。
    返回 1=本次领取成功, 0=今日已领或失败"""
    headers = make_headers_sg(acc)
    _, idx = http_request("GET", SG_BASE + "/api/index", headers)
    if not is_ok(idx):
        log("种棉花每日水滴: 首页获取失败 | %s" % brief(idx))
        return 0
    d = as_dict(idx.get("data"))
    today = str(d.get("today") or "")
    gwd = str(as_dict(d.get("user_info")).get("get_water_date") or "")
    if today and gwd == today:
        log("种棉花每日水滴: 今日已领（%s）" % gwd)
        return 0
    st, r = http_request("POST", SG_BASE + "/api/get-today-water", headers, json_body={})
    ok = is_ok(r)
    log("种棉花每日水滴 -> HTTP %s %s | %s" % (st, "OK" if ok else "FAIL", brief(r, 260)))
    return 1 if ok else 0


def do_sg_collect_sunshine(acc):
    """种棉花收取阳光（页面上的阳光气泡）：POST /api/get-sunshine {time, timestamp, sign}
    每次 +sunshine_value（默认 20），直到返回「没有可领取的阳光」/ 非 200 / 达到上限。
    返回 (次数, 获得总数, 当前阳光)"""
    headers = make_headers_sg(acc)
    cnt = 0
    gained = 0
    balance = None
    last_msg = ""
    limit = int(os.environ.get("PURCOTTON_SG_SUNSHINE_MAX", "20") or 20)
    for _ in range(limit):
        body = sg_sign_body({"time": int(time.time() * 1000)})
        status, r = http_request("POST", SG_BASE + "/api/get-sunshine", headers, json_body=body)
        if not is_ok(r):
            last_msg = str((r or {}).get("msg") or (r or {}).get("message") or brief(r))
            break
        rd = as_dict((r or {}).get("data"))
        cnt += 1
        try:
            gained += int(rd.get("get_sunshine") or 0)
        except (TypeError, ValueError):
            pass
        if rd.get("sy_sunshine") is not None:
            balance = rd.get("sy_sunshine")
        time.sleep(random.uniform(0.8, 1.6))
    log("种棉花收阳光: 共领取 %d 次 | 获得 %d | 当前阳光 %s%s" %
        (cnt, gained, balance if balance is not None else "?",
         (" | 末次: " + last_msg) if last_msg else ""))
    return cnt, gained, balance


def do_sg_watering(acc):
    """种棉花自动浇水：把现有水滴全部浇到树上
    每次 POST watering {tree_user_id, water_cnt:1}
      -> 消耗 one_water_interval(默认10) 水滴
      -> 成长 drop_cnt +10（有阳光加速时 +20，并消耗 1 次加速）
      -> 直到水滴不足、树成熟(milestone) 或达到 PURCOTTON_SG_WATER_MAX
    返回 (浇水次数, 水滴前, 水滴后, 成长前, 成长后)"""
    headers = make_headers_sg(acc)
    _, resp = http_request("GET", SG_BASE + "/api/index", headers)
    if not is_ok(resp):
        log("种棉花浇水: 首页获取失败 | %s" % brief(resp))
        return 0, 0, 0, 0, 0
    data = as_dict(resp.get("data"))
    user = data.get("user") or {}
    tree = data.get("tree") or {}
    water = int(user.get("water") or 0)
    before_water = water
    interval = int(tree.get("one_water_interval") or 10)
    drop_cnt = int(tree.get("drop_cnt") or 0)
    before_drop = drop_cnt
    milestone = int(tree.get("milestone") or 0)
    tree_id = tree.get("id")

    if tree.get("is_finish"):
        log("种棉花浇水: 树已成熟，无需浇水")
        return 0, before_water, before_water, before_drop, before_drop
    if not tree_id:
        log("种棉花浇水: 未取到 tree_user_id，跳过")
        return 0, before_water, before_water, before_drop, before_drop

    max_cnt = int(os.environ.get("PURCOTTON_SG_WATER_MAX", "0") or 0)
    cnt = 0
    last_msg = ""
    while water >= interval and (milestone <= 0 or drop_cnt < milestone):
        if max_cnt > 0 and cnt >= max_cnt:
            break
        body = sg_sign_body({"tree_user_id": tree_id, "water_cnt": 1})
        status, r = http_request("POST", SG_BASE + "/api/watering", headers, json_body=body)
        if not is_ok(r):
            last_msg = brief(r)
            log("种棉花浇水 第%d次失败: HTTP %s | %s" % (cnt + 1, status, last_msg))
            break
        rd = as_dict(r.get("data"))
        cnt += 1
        info = rd.get("info") or {}
        tu = rd.get("tree_user") or {}
        if info.get("sy_water") is not None:
            water = int(info["sy_water"])
        else:
            water = max(0, water - interval)
        if tu.get("drop_cnt") is not None:
            drop_cnt = int(tu["drop_cnt"])
        if tu.get("milestone"):
            milestone = int(tu["milestone"])
        if tu.get("is_finish"):
            break
        time.sleep(random.uniform(0.8, 1.6))

    log("种棉花浇水: 共浇 %d 次 | 水滴 %d -> %d | 成长 %d -> %d/%d%s" %
        (cnt, before_water, water, before_drop, drop_cnt, milestone,
         (" | 末次失败: " + last_msg) if last_msg else ""))
    return cnt, before_water, water, before_drop, drop_cnt


# ============================================================
# 棉花工厂（cottonfactory.purcotton.com）
#   接口来自 H5 前端 app.js / chunk 与两个 cocos 小游戏：
#   - 请求头：TOKEN / CODE / APP-ID（大写）
#   - 任务列表：task/list（POST，tasks[].id 即 tid）
#   - 浏览/签到/福袋：task/complete-task {tid}
#   - 游戏任务（水刺 20 / 清洗烘干 21）：game/task/begin {task_id} -> game/task/end {gid,is_complete}
#   - 答题任务（质检知识PK 22）：begin -> game/answer-info（返回正确答答案）-> end {gid,is_complete,win_exam_ids,lose_exam_ids}
#   - 领奖励：task/receive-task-water {tid}
#   - 浇水（可选）：watering {tree_user_id, water_cnt}
# ============================================================
CF_BASE = "https://cottonfactory.purcotton.com/api/"
CF_ORIGIN = "https://cottonfactory.purcotton.com"
BROWSE_TYPES = {5, 6, 13}            # 浏览类（可能要求真实浏览 15 秒）
GAME_TYPES = {20, 21}                # 水刺 / 清洗烘干
QUIZ_TYPE = 22                       # 质检知识PK
SKIP_TYPES = {2, 3, 7, 8, 10, 12, 16, 17}  # 邀请/下单/直播/订阅/评论 等需真人


def cf_headers(acc):
    return {
        "TOKEN": acc["token"],
        "CODE": acc["code"],
        "APP-ID": acc["appid"],
        "origin": CF_ORIGIN,
        "referer": CF_ORIGIN + "/h5/",
        "user-agent": UA + " miniProgram/" + acc["appid"],
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "accept-language": "zh-CN,zh;q=0.9",
    }


def cf_post(acc, path, body=None):
    status, resp = http_request("POST", CF_BASE + path, cf_headers(acc),
                                json_body=body if body is not None else {})
    if resp is None:
        resp = {}
    return status, resp, is_ok(resp)


def cf_msg(resp):
    return str((resp or {}).get("msg") or (resp or {}).get("message") or "")


def cf_in_window(task, hour=None):
    """三餐福袋等按时间窗开启的任务：是否处于任意一个时间窗内"""
    if hour is None:
        hour = int(time.strftime("%H"))
    windows = ((task.get("first_start"), task.get("first_end")),
               (task.get("second_start"), task.get("second_end")),
               (task.get("three_start"), task.get("three_end")))
    for s, e in windows:
        try:
            s_i, e_i = int(str(s)), int(str(e))
        except (TypeError, ValueError):
            continue
        if s_i <= hour < e_i:
            return True
    return False


def cf_do_game_task(acc, tid, kind):
    """棉花工厂小游戏任务：begin 开局 -> 上报完成 -> 服务端记完成任务
    kind: 'game'（水刺/清洗烘干）或 'quiz'（答题PK）"""
    _, begin, ok = cf_post(acc, "game/task/begin", {"task_id": int(tid)})
    if not ok:
        log("  棉花工厂游戏 tid=%s 开局失败: %s | %s" % (tid, cf_msg(begin) or brief(begin)))
        return False
    gid = as_dict(begin.get("data")).get("gid")
    if not gid:
        log("  棉花工厂游戏 tid=%s 未返回 gid: %s" % (tid, brief(begin)))
        return False
    time.sleep(random.uniform(1.2, 2.2))
    if kind == "quiz":
        _, ans_resp, ans_ok = cf_post(acc, "game/answer-info")
        if not ans_ok:
            log("  棉花工厂答题 tid=%s 取题失败: %s" % (tid, brief(ans_resp)))
            return False
        exams = as_dict(ans_resp.get("data")).get("exams") or []
        # answer-info 直接返回每题正确答案，按 5 题全对提交
        win_ids = [e.get("id") for e in exams if e.get("id") is not None]
        end_body = {"is_complete": 1, "gid": gid, "win_exam_ids": win_ids, "lose_exam_ids": []}
    else:
        end_body = {"is_complete": "1", "gid": gid}
    _, end_resp, end_ok = cf_post(acc, "game/task/end", end_body)
    log("  棉花工厂游戏 tid=%s 结束上报 -> %s | %s" % (tid, "OK" if end_ok else "FAIL", brief(end_resp)))
    return end_ok


def cf_browse_report(acc, action):
    """棉花工厂浏览任务上报：走 nmp.pureh2b.com 的统一 completetask，from=factory
    action=browse_new_user_zone -> 浏览新人专区(tid=9)；action=browse_venue -> 棉花知多少(tid=5)"""
    url = NMP_BASE + "/api/purcotton/completetask"
    headers = make_headers_nmp(acc)
    headers["content-type"] = "application/x-www-form-urlencoded;charset=UTF-8"
    data = {"action": action, "phone": acc["phone"], "from": "factory"}
    status, resp = http_request("POST", url, headers, data=data)
    ok = is_ok(resp)
    log("  棉花工厂浏览上报 action=%s -> HTTP %s %s | %s" %
        (action, status, "OK" if ok else "FAIL", brief(resp)))
    if ok:
        time.sleep(random.uniform(0.8, 1.5))
    return ok, resp


def cf_browse_action_for(title, tid):
    """按任务标题/ID 选 completetask 的 action"""
    t = title or ""
    if "新人专区" in t or str(tid) == "9":
        return "browse_new_user_zone"
    if "知多少" in t or str(tid) == "5":
        return "browse_venue"
    return None


def cf_receive_ex(acc, tid, title, prefix="领取"):
    """领取任务奖励，返回 (ok, resp)"""
    _, resp, ok = cf_post(acc, "task/receive-task-water", {"tid": tid})
    log("  棉花工厂%s[%s] -> %s | %s" % (prefix, title, "OK" if ok else "FAIL", brief(resp)))
    return ok, resp


def cf_receive(acc, tid, title, prefix="领取"):
    ok, _ = cf_receive_ex(acc, tid, title, prefix)
    return ok


CF_LEVEL_NAMES = {1: "第一关 分离棉籽", 2: "第二关 梳理铺网", 3: "第三关 还原柔韧",
                  4: "第四关 净化烘干", 5: "第五关 质检包装", 6: "第六关 包装出货"}


def cf_do_watering(acc):
    """任务完成后进入当前关卡「加棉力」：每次 watering(water_cnt=1) 消耗 one_water_interval 棉力值、进度 +interval，
    直到棉力值不足 / 树成熟 / 需要小游戏(code 340) / 达到单次上限。"""
    _, idx, ok = cf_post(acc, "index")
    if not ok:
        log("  棉花工厂加棉力：首页获取失败 %s" % brief(idx))
        return None
    d = as_dict(idx.get("data"))
    user = d.get("user") or {}
    tree = d.get("tree") or {}
    if not tree:
        log("  棉花工厂加棉力：未取到当前树，跳过")
        return None
    water = int(user.get("water") or 0)
    interval = int(tree.get("one_water_interval") or 10)
    status0 = int(tree.get("status") or 0)
    drop0 = int(tree.get("drop_cnt") or 0)
    milestone = int(tree.get("milestone") or 0)
    tree_id = tree.get("id")
    if tree.get("is_finish"):
        log("  棉花工厂加棉力：本棵树已成熟，跳过")
        return None
    if water < interval:
        log("  棉花工厂加棉力：当前%s 棉力值 %d 不足 %d，跳过" % (CF_LEVEL_NAMES.get(status0, "关卡%d" % status0), water, interval))
        return None
    max_n = int(os.environ.get("PURCOTTON_CF_WATER_MAX", "0") or 0)
    log("  棉花工厂进入当前关卡: %s | 棉力值=%d | 进度=%d/%d" %
        (CF_LEVEL_NAMES.get(status0, "关卡%d" % status0), water, drop0, milestone))
    n = 0
    up_levels = []
    while True:
        if max_n and n >= max_n:
            break
        if water < interval:
            break
        _, resp, wok = cf_post(acc, "watering", {"tree_user_id": tree_id, "water_cnt": 1})
        if not wok:
            if resp.get("code") == 340:
                log("  棉花工厂加棉力：当前关卡需先完成对应小游戏/答题(code 340)，停止")
            else:
                log("  棉花工厂加棉力失败: %s" % brief(resp))
            break
        rd = as_dict(resp.get("data"))
        info = rd.get("info") or {}
        tu = rd.get("tree_user") or {}
        if info.get("sy_water") is not None:
            water = int(info["sy_water"])
        else:
            water -= interval
        n += 1
        prev_status = status0
        if tu:
            if tu.get("drop_cnt") is not None:
                drop0 = int(tu["drop_cnt"])
            if tu.get("status") is not None:
                status0 = int(tu["status"])
            if tu.get("milestone") is not None:
                milestone = int(tu["milestone"])
            if info.get("upgrade") or (prev_status and status0 > prev_status):
                up_levels.append(status0)
                log("  棉花工厂过关升级 -> %s（已加棉力 %d 次）" %
                    (CF_LEVEL_NAMES.get(status0, "关卡%d" % status0), n))
            if tu.get("is_finish"):
                log("  棉花工厂：本棵树已成熟/通关（is_finish=1）")
                break
        time.sleep(random.uniform(0.6, 1.2))
    log("  棉花工厂加棉力完成: 共 %d 次 | 关卡 %s -> %s | 棉力值 -> %d | 进度 %d/%d" %
        (n, CF_LEVEL_NAMES.get(int(tree.get("status") or 0), "关卡%s" % tree.get("status")),
         CF_LEVEL_NAMES.get(status0, "关卡%d" % status0), water, drop0, milestone))
    return n


def run_factory(acc):
    """棉花工厂：登录 -> 首页 -> 自动任务（签到/福袋/游戏/答题/浏览）-> 领奖 -> 可选浇水 -> 汇总"""
    log("----- 棉花工厂 -----")
    _, login_resp, ok = cf_post(acc, "login")
    if not ok:
        log("棉花工厂登录失败（token/code 可能失效）: %s" % brief(login_resp))
        return "棉花工厂:登录失败"
    ldata = as_dict(login_resp.get("data"))
    log("棉花工厂用户: phone=%s crm_id=%s" % (mask_phone(ldata.get("phone")), ldata.get("crm_id")))

    _, home_resp, home_ok = cf_post(acc, "index")
    if home_ok and not as_dict(home_resp.get("data")).get("tree"):
        # 工厂初始种树：首次进入先看引导再 POST gain-tree（无参数），否则没有树可加棉力
        _, gr, gok = cf_post(acc, "gain-tree", {})
        log("棉花工厂初始种树 -> %s | %s" % ("OK" if gok else "FAIL", brief(gr, 220)))
        time.sleep(random.uniform(1.0, 2.0))
        _, home_resp, home_ok = cf_post(acc, "index")
    user, tree, user_info = {}, {}, {}
    water_before = None
    coin_before = None
    if home_ok:
        hdata = as_dict(home_resp.get("data"))
        user = hdata.get("user") or {}
        tree = hdata.get("tree") or {}
        user_info = hdata.get("user_info") or {}
        water_before = user.get("water")
        coin_before = user.get("balance")
        log("棉花工厂首页: 棉力值=%s | 树id=%s 等级=%s 进度=%s/%s" %
            (water_before, tree.get("id"), tree.get("status"), tree.get("drop_cnt"), tree.get("milestone")))
        # 储压器「闪电」每日棉力：tree.status>=2 且今日未领时 POST get-today-water
        cf_today = str(hdata.get("today") or time.strftime("%Y-%m-%d"))
        if int(tree.get("status") or 0) >= 2 and str(user_info.get("get_water_date") or "") != cf_today:
            _, tw_resp, tw_ok = cf_post(acc, "get-today-water", {})
            if tw_ok:
                td = as_dict(tw_resp.get("data"))
                if td.get("sy_water") is not None:
                    water_before = td.get("sy_water")
                log("  棉花工厂储压器(闪电)领取 -> +%s棉力值 | 现有 %s | 明日可领 %s" %
                    (td.get("get_water"), td.get("sy_water"), td.get("tomorrow_get_water_num")))
            else:
                log("  棉花工厂储压器(闪电)领取失败: %s" % brief(tw_resp))
    else:
        log("棉花工厂首页获取失败: %s" % brief(home_resp))

    _, task_resp, task_ok = cf_post(acc, "task/list")
    if not task_ok:
        log("棉花工厂任务列表失败: %s" % brief(task_resp))
        return "棉花工厂:任务列表失败"
    tdata = as_dict(task_resp.get("data"))
    tasks = tdata.get("tasks") or []
    infos = tdata.get("task_user_info") or []
    info_map = {}
    for it in infos:
        if isinstance(it, dict):
            info_map[it.get("task_id")] = it
    today = time.strftime("%Y-%m-%d")

    done_count = 0
    manual = []
    skipped = 0

    for task in sorted(tasks, key=lambda x: x.get("sort", 99)):
        tid = task.get("id")
        ttype = task.get("type")
        title = task.get("title", "") or ("task%s" % tid)
        info = info_map.get(tid) or {}
        done_today = str(info.get("complete_date", "")) == today
        recv_today = str(info.get("receive_date", "")) == today

        # 1) 签到打卡（type 18）：complete-task 直接给棉力值
        if ttype == 18:
            if done_today:
                log("  任务[签到打卡] 今日已签")
                continue
            _, resp, ok = cf_post(acc, "task/complete-task", {"tid": tid})
            log("  任务[签到打卡] -> %s | %s" % ("OK" if ok else "FAIL", brief(resp)))
            if ok:
                done_count += 1
            time.sleep(random.uniform(1.0, 2.0))
            continue

        # 2) 三餐福袋（type 4）：每个开启时段可领 1 次（7-12 / 14-17 / 18-22，+5 棉力值）
        if ttype == 4:
            state = fubao_state(task, info, today)
            if state == "closed":
                log("  任务[三餐福袋] 不在开启时段，跳过")
                continue
            if state == "done":
                log("  任务[三餐福袋] 本时段已领")
                continue
            _, resp, ok = cf_post(acc, "task/complete-task", {"tid": tid})
            log("  任务[三餐福袋] -> %s | %s" % ("OK" if ok else "FAIL", brief(resp)))
            if ok:
                done_count += 1
            time.sleep(random.uniform(1.0, 2.0))
            continue

        # 3) 游戏任务（水刺 20 / 清洗烘干 21 / 答题PK 22）
        if ttype in GAME_TYPES or ttype == QUIZ_TYPE:
            if done_today:
                if not recv_today:
                    if cf_receive(acc, tid, title, "补领"):
                        done_count += 1
                else:
                    log("  任务[%s] 今日已完成" % title)
                continue
            if cf_do_game_task(acc, tid, "quiz" if ttype == QUIZ_TYPE else "game"):
                time.sleep(random.uniform(1.0, 2.0))
                if cf_receive(acc, tid, title):
                    done_count += 1
                else:
                    done_count += 1  # 游戏已通过，补水失败不影响任务完成
            time.sleep(random.uniform(1.0, 2.0))
            continue

        # 4) 浏览类任务（type 5/6/13）：走 nmp completetask 上报（from=factory），每日可做 day_reward_num 次
        if ttype in BROWSE_TYPES:
            limit = int(task.get("day_reward_num") or 1)
            done_n = int(info.get("complete_num") or 0) if done_today else 0
            recv_n = int(info.get("receive_num") or 0) if recv_today else 0
            # 先补领已上报但未领取的奖励
            while recv_n < done_n:
                if cf_receive(acc, tid, title, "补领"):
                    recv_n += 1
                    done_count += 1
                    time.sleep(random.uniform(1.0, 2.0))
                else:
                    break
            if done_n >= limit and recv_n >= limit:
                log("  任务[%s] 今日已完成(%d/%d)" % (title, recv_n, limit))
                continue
            action = cf_browse_action_for(title, tid)
            if not action:
                manual.append(title)
                log("  任务[%s] 未识别的浏览任务，跳过" % title)
                continue
            acts = [action, "browse_venue" if action == "browse_new_user_zone" else "browse_new_user_zone"]
            got = 0
            while recv_n < limit:
                step_ok = False
                for act in acts:
                    cf_browse_report(acc, act)
                    time.sleep(random.uniform(1.0, 2.0))
                    recv_ok, recv_resp = cf_receive_ex(acc, tid, title)
                    if recv_ok:
                        step_ok = True
                        break
                    if "达到上限" in cf_msg(recv_resp):
                        break
                if not step_ok:
                    break
                recv_n += 1
                got += 1
                done_count += 1
                time.sleep(random.uniform(1.0, 2.0))
            if recv_n >= limit:
                log("  任务[%s] 今日已做满(%d/%d)" % (title, recv_n, limit))
            elif got == 0:
                manual.append(title)
            time.sleep(random.uniform(1.0, 2.0))
            continue

        # 5) 其余（邀请/下单/直播/订阅/评论等）需真人操作，跳过
        if ttype in SKIP_TYPES:
            skipped += 1
            continue
        skipped += 1

    if manual:
        log("  棉花工厂需手动浏览（接口未认可）：%s" % "、".join(manual))

    # 6) 任务完成后：进入当前关卡自动「加棉力」（PURCOTTON_WATER 默认 1，设 0 关闭）
    if os.environ.get("PURCOTTON_WATER", "1") != "0" and tree:
        try:
            cf_do_watering(acc)
        except Exception as e:
            log("  棉花工厂加棉力异常: %s" % e)

    # 7) 结束状态汇总
    _, home2, ok2 = cf_post(acc, "index")
    water_after = water_before
    coin_after = coin_before
    if ok2:
        user2 = (as_dict(home2.get("data")).get("user") or {})
        water_after = user2.get("water")
        coin_after = user2.get("balance")
        tree2 = (as_dict(home2.get("data")).get("tree") or {})
        log("棉花工厂完成: 自动处理 %d 个任务，跳过 %d 个需手动任务 | 棉力值 %s -> %s | 棉棉币 %s -> %s | 树进度 %s/%s" %
            (done_count, skipped, water_before, water_after, coin_before, coin_after,
             tree2.get("drop_cnt"), tree2.get("milestone")))
    else:
        log("棉花工厂完成: 自动处理 %d 个任务，跳过 %d 个需手动任务" % (done_count, skipped))
    coin_txt = ("%s->%s" % (coin_before, coin_after)) if str(coin_before) != str(coin_after) else str(coin_after)
    return "棉花工厂:%d任务 棉力值%s->%s 棉棉币:%s" % (
        done_count, water_before, water_after, coin_txt)


def run_account(line, index):
    acc = parse_account(line)
    if not acc:
        return
    if acc.get("yyb_server"):
        log("===== 账号 %d 开始 | 模式=YYB | appid=%s =====" % (index, acc["appid"]))
        if not refresh_token_by_yyb(acc):
            log("账号 %d 未能通过 YYB 获取 token，跳过" % index)
            return
    log("===== 账号 %d 开始 | appid=%s | token=***（长度 %d）=====" %
        (index, acc["appid"], len(acc["token"])))
    delay = float(os.environ.get("PURCOTTON_DELAY", "5"))
    summary = []
    # 会员积分（来自 YYB 登录响应 member.availablePoint / accountAllPoint）
    if acc.get("points") is not None or acc.get("points_all") is not None:
        pts = acc.get("points") if acc.get("points") is not None else acc.get("points_all")
        summary.append("积分:%s" % pts)
        log("会员积分: 可用=%s 累计=%s" % (acc.get("points"), acc.get("points_all")))

    if os.environ.get("PURCOTTON_SG", "1") != "0":
        log("----- 种棉花 -----")
        # 0. 登记 sg01 游戏会话（POST /api/login）：未登记直接调 index/task 会 403「当前游戏已经登录了哦」
        try:
            sg_login(acc)
        except Exception as e:
            log("种棉花会话登录异常: %s" % e)
        time.sleep(random.uniform(0.6, 1.2))

        # 0.5 初始种树：新账号没有树时自动选种子种下（否则后面浇水会跳过）
        try:
            sg_ensure_tree(acc)
        except Exception as e:
            log("种棉花初始种树异常: %s" % e)
        time.sleep(random.uniform(0.6, 1.2))

        # 0.6 每日水滴：树旁「xx g 可领取」气泡（每天 1 次，POST get-today-water）
        if os.environ.get("PURCOTTON_SG_DAILY_WATER", "1") != "0":
            try:
                if do_sg_daily_water(acc):
                    summary.append("每日水滴:已领")
            except Exception as e:
                log("种棉花每日水滴异常: %s" % e)
            time.sleep(random.uniform(1.0, 1.8))

        # 1. 每日签到
        ok, _ = do_sign_in(acc)
        summary.append("签到:%s" % ("成功" if ok else "失败"))
        time.sleep(random.uniform(1.0, 2.5))

        # 1.5 收取阳光（页面上的阳光气泡，每天可领若干次，每次 +20）
        if os.environ.get("PURCOTTON_SG_SUNSHINE", "1") != "0":
            try:
                scnt, sgain, _ = do_sg_collect_sunshine(acc)
                summary.append("收阳光:%d次+%d" % (scnt, sgain))
            except Exception as e:
                log("种棉花收阳光异常: %s" % e)
                summary.append("收阳光:异常(%s)" % e)
            time.sleep(random.uniform(1.0, 2.0))

        # 1.6 领取完成后使用阳光：消耗 100 阳光换 5 次双倍成长（7:00-19:00）
        if os.environ.get("PURCOTTON_SG_USE_SUNSHINE", "1") != "0":
            try:
                ucnt, uboost, _ = do_sg_use_sunshine(acc)
                if ucnt:
                    summary.append("用阳光:%d次 加速%d次" % (ucnt, uboost))
            except Exception as e:
                log("种棉花使用阳光异常: %s" % e)
                summary.append("用阳光:异常(%s)" % e)
            time.sleep(random.uniform(1.0, 2.0))

        # 2. 拉取种棉花任务列表，按类型逐个处理
        tdata = sg_task_list(acc)
        sg_tasks = tdata.get("tasks") or []
        sg_infos = {}
        for it in tdata.get("task_user_info") or []:
            if isinstance(it, dict):
                sg_infos[it.get("task_id")] = it
        today = time.strftime("%Y-%m-%d")
        sg_done = 0
        sg_extra_water = 0
        for task in sorted(sg_tasks, key=lambda x: x.get("sort", 99)):
            tid = task.get("id")
            ttype = task.get("type")
            info = sg_infos.get(tid) or {}
            try:
                if ttype == 1:      # 签到打卡
                    if do_sg_sign_task(acc, task, info, today):
                        sg_done += 1
                    time.sleep(random.uniform(1.0, 2.0))
                elif ttype == 4:    # 三餐福袋
                    if do_sg_fubao(acc, task, info, today):
                        sg_done += 1
                    time.sleep(random.uniform(1.0, 2.0))
                elif ttype == 15:   # 【趣】棉花工厂领棉力
                    if do_sg_factory_power(acc, task, info, today):
                        sg_done += 1
                    time.sleep(random.uniform(1.0, 2.0))
                elif ttype == 14:   # 庄园小课堂
                    if os.environ.get("PURCOTTON_SG_ANSWER", "1") != "0":
                        cnt, gw = do_sg_quiz(acc, task, info, today)
                        sg_done += cnt
                        sg_extra_water += gw
                        time.sleep(random.uniform(1.0, 2.0))
                elif ttype in (6, 13):  # 逛甄选好棉品 / 浏览新人专区（每日多次）
                    got = do_sg_browse(acc, task, info, today)
                    sg_done += got
                # type 2/3/8/10/12 等需邀请/下单/订阅，跳过
            except Exception as e:
                log("  种棉花任务[%s] 异常: %s" % (task.get("title") or tid, e))
        summary.append("种棉花任务:%d次 额外得水%d" % (sg_done, sg_extra_water))

        # 3. 兜底补领：任务列表里今日已完成但未领取的（含 PURCOTTON_TIDS 指定的额外 tid）
        tdata2 = sg_task_list(acc)
        tids = [t.strip() for t in os.environ.get("PURCOTTON_TIDS", "").split(",") if t.strip()]
        for t in find_receivable_tids({"data": tdata2}):
            if t not in tids:
                tids.append(t)
        recv_ok = 0
        for tid in tids:
            ok, _ = do_receive_water(acc, tid)
            if ok:
                recv_ok += 1
            time.sleep(random.uniform(1.0, 2.0))
        if tids:
            summary.append("补领水滴:%d/%d" % (recv_ok, len(tids)))

        # 6. 自动浇水（PURCOTTON_SG_WATER，默认开）：把水滴浇到树上
        if os.environ.get("PURCOTTON_SG_WATER", "1") != "0":
            try:
                time.sleep(random.uniform(1.0, 2.0))
                cnt, w0, w1, d0, d1 = do_sg_watering(acc)
                summary.append("浇水:%d次 水%d->%d 成长%d->%d" % (cnt, w0, w1, d0, d1))
            except Exception as e:
                log("种棉花浇水异常: %s" % e)
                summary.append("浇水:异常(%s)" % e)

        # 7. 输出种棉花累计收获棉花重量（页面顶部 user.balance/1000 = kg）
        try:
            _, idx_resp = http_request("GET", SG_BASE + "/api/index", make_headers_sg(acc))
            sg_u = as_dict(as_dict(idx_resp.get("data")).get("user")) if isinstance(idx_resp, dict) else {}
            if sg_u.get("balance") is not None:
                kg = float(sg_u.get("balance") or 0) / 1000.0
                summary.append("种棉花:%gkg" % kg)
                log("种棉花资产: 棉花=%gkg | 水滴=%s" % (kg, sg_u.get("water")))
        except Exception as e:
            log("种棉花资产读取异常: %s" % e)

    if os.environ.get("PURCOTTON_CF", "1") != "0":
        try:
            cf_summary = run_factory(acc)
            if cf_summary:
                summary.append(cf_summary)
        except Exception as e:
            log("棉花工厂异常: %s" % e)
            summary.append("棉花工厂:异常(%s)" % e)

    log("账号 %d 完成 | %s" % (index, " | ".join(summary)))
    return "账号%d: %s" % (index, " | ".join(summary))


def notify(title, content):
    if os.environ.get("PURCOTTON_NOTIFY", "1") == "0":
        return
    try:
        import notify as ql_notify  # 青龙面板内置通知
        ql_notify.send(title, content)
    except Exception:
        pass


def split_lines(raw):
    return [x.strip() for x in re.split(r"[\r\n]+", raw) if x.strip() and not x.strip().startswith("#")]


def collect_account_lines():
    """汇总账号配置行：仅 YYB 协议端方式（PURCOTTON_YYB_SERVER / PURCOTTON_YYB，回退通用 YYB_SERVER）"""
    yyb = (os.environ.get("PURCOTTON_YYB_SERVER", "").strip()
           or os.environ.get("PURCOTTON_YYB", "").strip()
           or os.environ.get("YYB_SERVER", "").strip())
    return split_lines(yyb)


def main():
    lines = collect_account_lines()
    if not lines:
        log("未配置 PURCOTTON_YYB_SERVER / PURCOTTON_YYB / YYB_SERVER（格式：服务地址@账号标识），退出")
        return
    results = []
    for i, line in enumerate(lines, 1):
        try:
            r = run_account(line, i)
            if r:
                results.append(r)
        except Exception as e:
            log("账号 %d 异常: %s" % (i, e))
        if i < len(lines):
            time.sleep(random.uniform(2, 5))
    log("全部完成")
    if results:
        notify("全棉时代签到+种棉花+棉花工厂", "\n".join(results))


if __name__ == "__main__":
    main()
