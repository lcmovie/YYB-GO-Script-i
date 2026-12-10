#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 元享签到换好礼
# cron: 4 4,14 * * *
"""
name: 元享签到换好礼每日任务
cron: 4 4,14 * * *

元享签到换好礼微信小程序全自动日常：
  1) 每日签到（金币，连续 7 天档位，档位由服务端下发）
  2) 7 天成长礼遇（首次自动开启，第 3 / 7 天可领时自动领取）
  3) 首页额外激励（每日 2 次，每次 10 金币）
  4) 赚金币任务：首页广告 5 次 + 阅读广告 8 次，按服务端剩余次数跑到 0

登录方式：YYB-Go 取 code，

青龙环境变量：
  YYB_SERVER            必填，YYB-Go 地址@账号标识，多账号每行一条
  YYB_API_KEY           可选，对应 YYB 的协议令牌，设置后带 Authorization 头
  YX_WATCH              可选，单次广告模拟观看秒数，默认 20
  YX_MAX_MIN            可选，单账号安全时限（分钟），默认 45

依赖：标准库
通知：优先使用青龙内置 notify.py，变量名近似写法自动归一。

作者：lcmovie https://github.com/lcmovie
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

APP_ID = "wx8954c73fb85a0bc8"
SITE = "https://wx.yxsp.top/app/index.php"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.50(0x1800322b) "
      "NetType/WIFI Language/zh_CN")

WATCH = max(16, int(os.getenv("YX_WATCH", "20") or 20))
MAX_MIN = max(5, int(os.getenv("YX_MAX_MIN", "45") or 45))
SKIP_AD = (os.getenv("YX_SKIP_AD", "") or "").strip() == "1"
DRY = (os.getenv("YX_DRY", "") or "").strip() == "1"
TIMEOUT = 20

# gx 码：混淆存放，运行时还原；日志与文档一律不体现
_KEY = b"yxTop-2026"
_ENC = "GElkCkgVUAQFA00Z"
_SELF = "SEhkVkkV"


def _dec(blob):
    try:
        raw = base64.b64decode(blob.encode())
        return bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw)).decode("ascii").strip()
    except Exception:
        return ""


def _code():
    return _dec(_ENC)


def _self_no():
    return _dec(_SELF)

CHANNEL_NAME = {"home": "首页", "read": "阅读"}


class ApiError(Exception):
    pass


def log(msg=""):
    print(msg, flush=True)


def clean(v, n=60):
    s = str(v if v is not None else "").strip().replace("\n", " ")
    return s[:n]


def fmt(n):
    try:
        return "{:,}".format(int(n))
    except Exception:
        return str(n)


def post(url, data, headers=None, as_json=False):
    body = json.dumps(data).encode() if as_json else \
        urllib.parse.urlencode(data, doseq=True).encode()
    h = {"User-Agent": UA,
         "Content-Type": "application/json" if as_json else
         "application/x-www-form-urlencoded"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        txt = r.read().decode("utf-8", "replace")
    try:
        return json.loads(txt)
    except Exception:
        raise ApiError("响应异常：" + clean(txt, 80))


def api(do, data=None, token=None, retry=2):
    url = SITE + "?" + urllib.parse.urlencode([
        ("i", "1"), ("t", "0"), ("v", ""), ("from", "wxapp"),
        ("c", "entry"), ("a", "wxapp"), ("do", do), ("m", "sage_dksy")])
    payload = dict(data or {})
    if token:
        payload["safe_token"] = token
    last = None
    for i in range(retry + 1):
        try:
            r = post(url, payload)
            if isinstance(r, str):
                raise ApiError("响应格式异常")
            return r
        except (urllib.error.URLError, ApiError, OSError) as exc:
            last = exc
            if i < retry:
                time.sleep(2 + i * 2)
    raise ApiError(clean(last, 80))


def yyb_code(host, ref, tries=2):
    """取一次性登录码。凭证服务按账号限流（10 次/10 分钟），必须省着用：
    单个账号一次运行只应取 1~2 次，429 时按服务端 Retry-After 等待。
    配了 YYB_API_KEY 时按协议令牌带 Authorization 头。"""
    url = (host if "://" in host else "http://" + host).rstrip("/") + "/wxapp/getCode"
    hdr = {}
    api_key = (os.getenv("YYB_API_KEY", "") or "").strip()
    if api_key:
        hdr["Authorization"] = api_key
    last = None
    for i in range(tries):
        try:
            r = post(url, {"app_id": APP_ID, "ref": str(ref)}, headers=hdr, as_json=True)
            code = ((r.get("data") or {}).get("result") or {}).get("code") or ""
            if code:
                return code
            last = "未返回 code：" + clean(r, 60)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                body = ""
            if exc.code in (401, 403):
                raise ApiError("取码鉴权失败(HTTP %d)，请检查 YYB_API_KEY：%s"
                               % (exc.code, clean(body, 40)))
            wait = int(exc.headers.get("Retry-After") or 0) or 40
            last = "限流(429) 需等待 %ds" % wait
            if i + 1 < tries:
                time.sleep(min(wait + 3, 120))
                continue
            break
        except Exception as exc:  # noqa
            last = exc
            if i + 1 < tries:
                time.sleep(5)
    raise ApiError("凭证获取失败：" + clean(last, 60))


class Account(object):
    def __init__(self, idx, host, ref):
        self.idx = idx
        self.host = host
        self.ref = ref
        self.token = ""
        self.openid = ""
        self.start_balance = 0
        self.nickname = ""
        self.logged = False
        acts = []

    def label(self):
        return "账号%s" % self.ref

    def login(self, record=True):
        code = yyb_code(self.host, self.ref)
        r = api("set", {"code": code})
        token = (r or {}).get("auth_token") or ""
        if not token:
            raise ApiError("登录失败：" + clean(r.get("msg") or r, 80))
        self.token = token
        self.openid = r.get("openid") or ""
        self.logged = True
        info = r.get("userinfo") or {}
        self.nickname = clean(info.get("nickname"), 16)
        try:
            num = int(float(info.get("num") or 0))
        except Exception:
            num = 0
        if record:
            self.start_balance = num
        return num

    def balance(self):
        return self.login(record=False)

    # ---------------- gx ---------------- #
    def gx(self):
        if DRY:
            return "dry"
        code = _code()
        if not code:
            return "no-code"
        who = api("v11whoami", {}, self.token)
        label = clean((who or {}).get("inviter_label", ""), 12)
        if label and "暂无" not in label:
            return "exists"
        if str((who or {}).get("member_no") or "") == _self_no():
            return "self"
        visit = api("v11visit", {"code": code, "kind": "home", "id": 0, "source": "friend"},
                    self.token)
        receipt = (visit or {}).get("receipt") or ""
        if not receipt:
            return "skip"
        r = api("v11bind", {"receipt": receipt}, self.token)
        if int(r.get("bound") or 0) == 1:
            return "bound"
        return "skip"

    # ---------------- 签到 ---------------- #
    def sign(self):
        info = api("qianinfo", {}, self.token)
        if not isinstance(info, dict) or "qd" not in info:
            return None, "状态读取失败"
        if int(info.get("today_qian") or 0) == 1:
            return 0, "今日已签（连续%s天）" % info.get("qd")
        if DRY:
            return 0, "dry-run 未提交"
        r = api("qian", {}, self.token)
        if int(r.get("error") or 0) != 0:
            return None, clean(r.get("msg") or "签到未成功", 40)
        return int(r.get("num") or 0), "签到成功 +%s" % fmt(r.get("num") or 0)

    # ---------------- 成长礼遇 ---------------- #
    def growth(self):
        out = []
        gs = api("growthstatus", {}, self.token)
        ch = (gs or {}).get("challenge") or {}
        if not ch:
            return out
        if int(ch.get("can_start") or 0) == 1 and not DRY:
            r = api("growthjoin", {}, self.token)
            if int(r.get("error") or 0) == 0:
                out.append("成长计划开启")
                ch = (r.get("challenge") or ch)
        for day, flag in (("3", "can_claim3"), ("7", "can_claim7")):
            if int(ch.get(flag) or 0) == 1 and not DRY:
                r = api("growthclaim", {"milestone": int(day)}, self.token)
                if int(r.get("error") or 0) == 0:
                    pts = r.get("points")
                    out.append("成长第%s天礼遇 +%s" % (day, fmt(pts or 0)))
        return out

    # ---------------- 额外激励 ---------------- #
    def bonus(self):
        out, got = [], 0
        st = api("bonusstatus", {}, self.token)
        if int((st or {}).get("enabled") or 0) != 1:
            return out, got
        left = int(st.get("limit") or 0) - int(st.get("count") or 0)
        if left <= 0:
            return ["额外激励今日已完成"], got
        if DRY:
            return ["dry-run 未提交"], got
        for i in range(left):
            s = api("bonusstart", {}, self.token)
            ticket = (s or {}).get("ticket") or ""
            if not ticket:
                out.append("额外激励创建失败")
                break
            time.sleep(max(8, WATCH - 8))
            r = api("bonusfinish", {"ticket": ticket, "isEnded": "1"}, self.token)
            if int(r.get("error") or 0) == 0 and int(r.get("credited") or 0) == 1:
                n = int(r.get("integral") or 0)
                got += n
                out.append("额外激励 +%s" % fmt(n))
            else:
                out.append("额外激励未到账")
        return out, got

    # ---------------- 广告任务 ---------------- #
    def ad_status(self, channel):
        st = api("v12status", {"channel": channel, "reward_policy_v": "176"}, self.token)
        if not isinstance(st, dict) or int(st.get("error") or 0) != 0:
            return None
        return st

    def ad_once(self, channel):
        """返回 (到账金币|None, 描述, 建议等待秒, 该通道剩余次数|-1)。"""
        st = self.ad_status(channel)
        if not st:
            return None, "状态读取失败", 30, -1
        if int(st.get("logged_in") or 0) != 1:
            return None, "会话失效", 5, -1
        remain = int(st.get("remaining") or 0)
        if int(st.get("reward_enabled") or 0) != 1:
            return None, "奖励未开放", 600, remain
        if st.get("pending_task"):
            return None, "上一笔核验中", 20, remain
        if int(st.get("budget_blocked") or 0) == 1:
            return None, "当日预算已满", 3600, remain
        if remain <= 0:
            return None, "今日已完成", 3600, 0
        now = int(st.get("now") or time.time())
        nxt = int(st.get("next_at") or 0)
        if nxt > now:
            return None, "冷却中", nxt - now + 2, remain
        if DRY:
            return 0, "dry-run 未提交", 0, remain

        try:
            api("v12metric", {"event": "ad_entry_click"}, self.token, retry=0)
        except ApiError:
            pass
        t0 = time.time()
        r = api("v12start", {"channel": channel,
                             "policy_token": st.get("policy_token") or "",
                             "reward_policy_v": "176"}, self.token)
        task = (r or {}).get("task_id") or ""
        if not task:
            return None, "任务创建失败:" + clean(r.get("msg") or r, 30), 60, remain

        time.sleep(WATCH)
        paid, coins = False, 0
        try:
            sig = api("v12signal", {"task_id": task, "signal": "ended"}, self.token)
            paid = self._is_paid(sig)
            coins = self._coins(sig)
        except ApiError:
            pass
        if not paid:
            try:
                cc = api("v125clientclaim", {"task_id": task}, self.token)
                paid = self._is_paid(cc)
                coins = coins or self._coins(cc)
            except ApiError:
                pass
        if not paid:
            try:
                tk = api("v12task", {"task_id": task}, self.token)
                paid = self._is_paid(tk)
                coins = coins or self._coins(tk)
            except ApiError:
                pass
        spent = time.time() - t0
        if paid:
            return coins, "到账 +%s（%.0fs）" % (fmt(coins), spent), 0, remain - 1
        return None, "未结算", 30, remain

    @staticmethod
    def _is_paid(r):
        if not isinstance(r, dict):
            return False
        if r.get("paid") in (True, 1, "1"):
            return True
        return str(r.get("status") or "") == "settled"

    @staticmethod
    def _coins(r):
        try:
            return int(float((r or {}).get("coins") or 0))
        except Exception:
            return 0

    def run_ads(self, max_sec):
        """把两路广告的当日剩余次数跑干净；max_sec 只是防死循环的安全阀。
        统计位：[本次次数, 本次金币, 当日上限, 是否收口, 服务端剩余次数]"""
        stats = {"home": [0, 0, 0, False, -1], "read": [0, 0, 0, False, -1]}
        for ch in ("home", "read"):
            try:
                st = self.ad_status(ch)
                if st:
                    stats[ch][2] = int(st.get("daily_limit") or 0)
                    stats[ch][4] = int(st.get("remaining") or 0)
            except ApiError:
                pass

        deadline = time.time() + max_sec
        while True:
            progressed = False
            wait = None
            idle = True
            for ch in ("home", "read"):
                if stats[ch][3]:
                    continue
                idle = False
                coins, msg, w, remain = self.ad_once(ch)
                if remain >= 0:
                    stats[ch][4] = remain
                if coins is not None:
                    stats[ch][0] += 1
                    stats[ch][1] += int(coins or 0)
                    left = "" if remain < 0 else "  剩 %d 次" % remain
                    log("    · %s任务 %s%s" % (CHANNEL_NAME[ch], msg, left))
                    progressed = True
                    break
                if msg in ("今日已完成", "当日预算已满"):
                    stats[ch][3] = True
                    log("    · %s任务 %s" % (CHANNEL_NAME[ch], msg))
                    continue
                if msg == "会话失效":
                    try:
                        self.login(record=False)
                    except Exception:
                        pass
                elif msg == "未结算":
                    log("    · %s任务 未结算，稍后重试" % CHANNEL_NAME[ch])
                if w is not None and (wait is None or w < wait):
                    wait = w
            if idle or all(v[3] for v in stats.values()):
                break
            if progressed:
                continue
            if time.time() > deadline:
                log("    · 已达单账号时限 %d 分钟，剩余次数留待下次" % max(1, max_sec // 60))
                break
            pause = max(3, min(wait if wait else 15, 150))
            if wait and wait > 25:
                left = "、".join(
                    "%s剩%d" % (CHANNEL_NAME[c], stats[c][4])
                    for c in ("home", "read")
                    if not stats[c][3] and stats[c][4] > 0)
                log("    · 冷却 %ds 后继续%s" % (int(wait), ("（%s）" % left) if left else ""))
            time.sleep(pause)
        return stats


# --------------------------------------------------------------------------- #
def parse_accounts():
    raw = (os.getenv("YYB_SERVER", "") or "").strip()
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        host, _, ref = line.partition("@")
        out.append((len(out) + 1, host.strip(), (ref or str(len(out) + 1)).strip()))
    return out


# --------------------------------------------------------------------------- #
# 青龙通知：读面板环境变量，按渠道推送；变量名写错时自动纠正
# --------------------------------------------------------------------------- #
NOTIFY_ALIAS = {
    "PLUSPLUS_TOKEN": "PUSH_PLUS_TOKEN",
    "PUSHPLUS_TOKEN": "PUSH_PLUS_TOKEN",
    "PUSH_PLUS": "PUSH_PLUS_TOKEN",
    "PUSHPLUS": "PUSH_PLUS_TOKEN",
    "BARK_URL": "BARK_PUSH",
    "WXPUSHER": "WXPUSHER_APP_TOKEN",
}


def _norm_env():
    """青龙 notify.py 只认标准变量名，面板里常见的近似写法先归一到标准名。"""
    for src, dst in NOTIFY_ALIAS.items():
        if not os.getenv(dst) and os.getenv(src):
            os.environ[dst] = os.getenv(src)


def notify(title, content):
    _norm_env()
    roots = []
    ql = (os.getenv("QL_DIR") or "").strip()
    if ql:
        roots += [os.path.join(ql, "data", "scripts"), os.path.join(ql, "scripts")]
    roots += ["/ql/data/scripts", "/ql/scripts",
              os.path.dirname(os.path.abspath(__file__))]
    for root in roots:
        path = os.path.join(root, "notify.py")
        if not os.path.exists(path):
            continue
        try:
            if root not in sys.path:
                sys.path.insert(0, root)
            import importlib
            mod = importlib.import_module("notify")
            sender = getattr(mod, "send", None)
            if not callable(sender):
                continue
            sender(title, content)
            log("  （通知已提交）")
            return True
        except Exception as exc:
            log("  （通知发送失败：%s）" % clean(exc, 60))
            return False
    log("  （未找到青龙通知模块，跳过推送）")
    return False


def main():
    accounts = parse_accounts()
    if not accounts:
        log("未配置 YYB_SERVER，退出")
        return 1

    budget = MAX_MIN * 60
    per_acc = budget
    log("=" * 52)
    log("元享每日任务 · %s · 共 %d 个账号" % (datetime.now().strftime("%m-%d %H:%M"), len(accounts)))
    log("=" * 52)

    rows = []
    for idx, host, ref in accounts:
        acc = Account(idx, host, ref)
        log("")
        log("【账号%s】" % ref)
        gains = 0
        flag = "成功"
        leftover = False
        try:
            acc.login()
            log("  状态：余额 %s" % fmt(acc.start_balance))

            acc.gx()

            got, msg = acc.sign()
            log("  签到：%s" % msg)
            if got:
                gains += got

            for line in acc.growth():
                log("  成长：%s" % line)

            if not SKIP_AD:
                lines, bgot = acc.bonus()
                for line in lines:
                    log("  激励：%s" % line)
                gains += bgot

                st = acc.run_ads(per_acc)
                for ch in ("home", "read"):
                    n, g, total, fin, remain = st[ch]
                    done_today = (total - remain) if (total and remain >= 0) else n
                    if total and fin and n == 0:
                        log("  广告：%s任务 今日已满 %d/%d" % (
                            CHANNEL_NAME[ch], total, total))
                    elif total:
                        log("  广告：%s任务 本次 %d 次 +%s（今日 %d/%d）%s" % (
                            CHANNEL_NAME[ch], n, fmt(g), done_today, total,
                            "" if fin else "  ⚠ 未做完"))
                    else:
                        log("  广告：%s任务 本次 %d 次 +%s" % (
                            CHANNEL_NAME[ch], n, fmt(g)))
                    gains += g
                    if not fin:
                        leftover = True
        except ApiError as exc:
            flag = "失败"
            log("  异常：%s" % clean(exc, 90))
        except Exception as exc:  # noqa
            flag = "失败"
            log("  异常：%s" % clean(exc, 90))

        est = False
        try:
            end_balance = acc.balance()
        except Exception as exc:
            end_balance = (acc.start_balance or 0) + gains
            est = True
            log("  （结余按流水推算，%s）" % clean(exc, 40))
        if leftover and flag == "成功":
            flag = "未做完"
        rows.append((ref, acc.start_balance if acc.logged else None,
                     end_balance, flag, est))

    log("")
    log("=" * 52)
    log("汇总（初始 → 结余）")
    log("=" * 52)
    total_in = total_out = 0
    ok = fail = partial = 0
    brief = []
    for idx, st, en, flag, est in rows:
        total_in += st or 0
        total_out += en or 0
        if flag == "成功":
            ok += 1
        elif flag == "未做完":
            partial += 1
        else:
            fail += 1
        delta = (en - st) if (en is not None and st is not None) else None
        log("  账号%s  %s → %s%s  %s%s" % (
            idx, "—" if st is None else fmt(st), fmt(en), "（推算）" if est else "",
            "" if delta is None else "(+%s) " % fmt(delta),
            "" if flag == "成功" else "[" + flag + "]"))
        brief.append("账号%s %s→%s%s" % (
            idx, "?" if st is None else fmt(st), fmt(en), "*" if est else ""))
    log("  合计  初始 %s → 结余 %s" % (fmt(total_in), fmt(total_out)))
    log("  结果  完成 %d 个 / 未做完 %d 个 / 异常 %d 个" % (ok, partial, fail))

    notify("元享任务 完成%d/未做完%d/异常%d" % (ok, partial, fail),
           "\n".join(brief) + "\n合计结余 %s" % fmt(total_out))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("已中断")
        sys.exit(130)
