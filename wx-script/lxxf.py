#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# name: 乐学先锋领鸡蛋
# cron: 5 10 * * *
"""
name: 乐学先锋领鸡蛋
cron: 5 10 * * *

企鹅乐学先锋（wx6a227859dbec4a88）每日领鸡蛋：
  1) 每日打卡签到（doSign，签到周期阶梯奖励，首签/连签额外奖励）
  2) 学习课程领鸡蛋（studyAccumulatedTime，每满 studyInterval 秒 +0.01 蛋，直至今日上限）
  3) 乐学先锋答题挑战（百万答题，每日 10:00-22:00 场次，答对 6 题后抽奖，奖池含鸡蛋加倍）
  4) 分享到群（shareToGroup，每日首次 +0.5 蛋）
  5) 喂小鸡（feedChicken，每次运行把剩余可喂次数全部用完）

登录方式：YYB-Go 取 wx.login code → /miniApp/student/login，全程无抓包。
Token 有效期 7 天，本地缓存避免频繁取码（YYB /wxapp/getCode 每账号 10 次/600s）。

青龙环境变量：
  YYB_SERVER        必填，YYB-Go 地址@账号标识，多账号每行一条（如 yyb-go:8000@1）
  YYB_API_KEY       可选，YYB 协议令牌
  LXXF_MAIN_REF     建议，主号账号标识（默认 1），自动排到最后执行：先由其他账号探路写入当日答案库，主号直接一次通关
  LXXF_NOTIFY_OFF   可选，置 1 关闭通知推送

依赖：无（纯标准库）
通知：优先青龙内置 notify.py，未配置时静默跳过。

活动规则摘要（详见 乐学先锋活动规则）：
  - 活动时间 2026-07-01 ~ 2027-02-21，30 个鸡蛋兑换 1 箱实物鸡蛋（微信小店蓝包领取）
  - 签到：每日 1 次，基础 0.01~0.50 蛋 + 额外奖励 0.05~2 蛋，按签到周期阶梯发放
  - 学习：每分钟 0.01~0.10 蛋（当前实测 1 分钟/轮，每轮 +0.01），分阶段领取
  - 分享到群：每日最多 1~3 次，每次 0.01~0.5 蛋（实测本账号每日 1 次 0.5 蛋）
  - 喂食：每次喂小鸡可得鸡蛋（每日可喂次数以页面展示为准）
  - 添加到桌面：首次 0.5 蛋（每个用户限 1 次）
  - 答题挑战：每日 10:00-22:00 一场，6 题每人每场 1 次机会，全对可抽奖（鸡蛋/京东卡/实物）
  - 连续 30 个自然日未登录，未兑换鸡蛋将清零

作者：lcmovie https://github.com/lcmovie
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

APP_NAME = "乐学先锋领鸡蛋"
APP_ID = "wx6a227859dbec4a88"
API_ROOT = "https://yinlingclass.qq.com"
REST = "/restApi"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0.0.0 Safari/537.36 MicroMessenger/8.0.50 NetType/WIFI "
      "MiniProgramEnv/Windows WindowsWechat/WMPF")
TIMEOUT = 25

# 平台固定签名（小程序 utils/config.js 明文常量）
SIGN_KEY = "Td4oGed1RuS1yrCrWBa3mIZ0A21"

# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
DRY_RUN = os.getenv("LXXF_DRY_RUN", "") == "1"
DO_SIGN = os.getenv("LXXF_SIGN", "1") != "0"
DO_STUDY = os.getenv("LXXF_STUDY", "1") != "0"
DO_ANSWER = os.getenv("LXXF_ANSWER", "1") != "0"
DO_SHARE = os.getenv("LXXF_SHARE", "1") != "0"
DO_FEED = os.getenv("LXXF_FEED", "1") != "0"
STUDY_ROUNDS = int(os.getenv("LXXF_STUDY_ROUNDS", "30") or 30)

TOKEN_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".lxxf_tokens.json")
ANSWER_BANK = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".lxxf_answer_bank.json")

# 内置题库（2026-12-17 场次真题，questionId -> 正确选项）
KNOWN_ANSWERS = {
    "2117514176124596224": "D",  # 重阳节又叫什么节？ -> 老人节
    "2117514176439169024": "C",  # 老年人听力下降正确做法 -> 检查或配助听器
    "2117514176749547520": "B",  # 说明书要求饭前服药 -> 须按说明书要求服用
    "2117514175814217728": "B",  # 手机拍的照片 -> 可通过微信发给亲友看
    "2117514177064120320": "A",  # 常晒太阳 -> 促进钙吸收
    "2117514175499644928": "A",  # 突然口角歪斜 -> 脑卒中
}
# 题面关键词兜底（防止同题不同 ID）
KNOWN_BY_TITLE = {
    "重阳节又叫什么节": "D",
    "听力下降": "C",
    "饭前服药": "B",
    "手机拍的照片": "B",
    "晒太阳": "A",
    "口角歪斜": "A",
}


# --------------------------------------------------------------------------- #
# 日志 / 工具
# --------------------------------------------------------------------------- #
def log(msg: str = "") -> None:
    print(msg, flush=True)


def clean(v: Any, limit: int = 160) -> str:
    s = " ".join(str(v).split()) if v is not None else ""
    return s[:limit]


class ApiError(Exception):
    def __init__(self, code: str, msg: str, path: str = ""):
        self.code = str(code or "")
        self.msg = str(msg or "")
        self.path = path
        super().__init__("%s %s" % (self.code, self.msg))


class NotBoundError(Exception):
    """账号未注册/未绑定等，按跳过处理。"""


# --------------------------------------------------------------------------- #
# HTTP（纯 urllib）
# --------------------------------------------------------------------------- #
def _http(method: str, url: str, body: Optional[Dict[str, Any]] = None,
          headers: Optional[Dict[str, str]] = None, timeout: int = TIMEOUT) -> Dict[str, Any]:
    h = {"content-type": "application/json", "User-Agent": UA}
    if headers:
        h.update(headers)
    data = json.dumps(body if body is not None else {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    last = ""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                txt = resp.read().decode("utf-8", "replace")
                try:
                    js = json.loads(txt)
                except Exception:
                    raise ApiError("BADJSON", txt[:120], url)
                if not isinstance(js, dict):
                    raise ApiError("BADJSON", txt[:120], url)
                return js
        except urllib.error.HTTPError as exc:
            txt = exc.read().decode("utf-8", "replace")
            # 网关 567/404 偶发，重试
            last = "HTTP %s %s" % (exc.code, txt[:80])
            if exc.code in (404, 500, 502, 503, 504, 567):
                time.sleep(1.5 * (attempt + 1))
                continue
            raise ApiError("HTTP%s" % exc.code, txt[:120], url)
        except urllib.error.URLError as exc:
            last = "URLError %s" % exc
            time.sleep(1.5 * (attempt + 1))
        except ApiError:
            raise
        except Exception as exc:
            last = str(exc)
            time.sleep(1.5 * (attempt + 1))
    raise ApiError("NET", clean(last, 120), url)


def _yyb_code(host: str, ref: str) -> str:
    url = host.rstrip("/") + "/wxapp/getCode"
    if "://" not in url:
        url = "http://" + url
    body = {"app_id": APP_ID, "ref": str(ref)}
    hdrs: Dict[str, str] = {"User-Agent": UA}
    api_key = (os.getenv("YYB_API_KEY", "") or "").strip()
    if api_key:
        hdrs["Authorization"] = api_key
    last = ""
    for attempt in range(3):
        try:
            d = _http("POST", url, body, hdrs, timeout=20)
            if isinstance(d, dict) and d.get("code") == 0:
                code = (((d.get("data") or {}).get("result") or {}).get("code") or "").strip()
                if code:
                    return code
            last = clean(d.get("msg") if isinstance(d, dict) else d, 80)
        except ApiError as exc:
            last = exc.msg
            if exc.code == "HTTP429":
                time.sleep(20)
                continue
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise ApiError("YYB", last or "取码失败")


# --------------------------------------------------------------------------- #
# Token 缓存
# --------------------------------------------------------------------------- #
def _load_cache() -> Dict[str, Any]:
    try:
        with open(TOKEN_CACHE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_cache(d: Dict[str, Any]) -> None:
    try:
        with open(TOKEN_CACHE, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class Lxxf:
    def __init__(self, token: str = "", uid: str = "", openid: str = "",
                 new_user_tag: str = "", ref: str = "", host: str = ""):
        self.token = token
        self.uid = uid
        self.openid = openid
        self.new_user_tag = new_user_tag
        self.ref = ref
        self.host = host

    # ---- 底层 ----
    def call(self, path: str, body: Optional[Dict[str, Any]] = None,
             method: str = "POST", timeout: int = TIMEOUT) -> Dict[str, Any]:
        if path.startswith("/gameApi"):
            url = API_ROOT + path
        else:
            url = API_ROOT + REST + path
        js = _http(method, url, body if method == "POST" else None,
                   {"Token": self.token}, timeout)
        code = str(js.get("Code", ""))
        if code != "200":
            raise ApiError(code, clean(js.get("Msg"), 80), path)
        return js

    def try_call(self, path: str, body: Optional[Dict[str, Any]] = None,
                 method: str = "POST") -> Tuple[bool, Any, str]:
        try:
            js = self.call(path, body, method)
            return True, js.get("Data"), ""
        except ApiError as exc:
            return False, None, exc.msg
        except Exception as exc:
            return False, None, clean(exc, 80)

    # ---- 登录 ----
    @staticmethod
    def login(host: str, ref: str) -> "Lxxf":
        cache = _load_cache()
        ent = cache.get(ref) if isinstance(cache.get(ref), dict) else None
        if ent and ent.get("token"):
            cli = Lxxf(ent["token"], str(ent.get("uid") or ""), ent.get("openid") or "",
                       ent.get("new_user_tag") or "", ref, host)
            ok, data, _ = cli.try_call("/miniApp/student/me/info", {})
            if ok and isinstance(data, dict) and data.get("AccountWechatId"):
                cli.uid = str(data.get("AccountWechatId"))
                cli.openid = data.get("OpenId") or cli.openid
                return cli

        code = _yyb_code(host, ref)
        tok = _http("POST", API_ROOT + REST + "/common/getToken",
                    {"Signature": SIGN_KEY})["Data"]["Token"]
        js = _http("POST", API_ROOT + REST + "/miniApp/student/login",
                   {"JSCode": code}, {"Token": tok})
        if str(js.get("Code")) != "200":
            raise ApiError(str(js.get("Code")), clean(js.get("Msg"), 80), "login")
        d = js.get("Data") or {}
        cli = Lxxf(d.get("Token") or tok, str(d.get("AccountWechatId") or ""),
                   d.get("Openid") or "", d.get("NewUserTag") or "", ref, host)
        cache[ref] = {"token": cli.token, "uid": cli.uid, "openid": cli.openid,
                      "new_user_tag": cli.new_user_tag, "ts": int(time.time())}
        _save_cache(cache)
        return cli

    # ---- 状态 ----
    def chicken(self) -> float:
        try:
            d = self.call("/gameApi/miniAppApi/student/v1/eggGame/getChickenInfo", {})["Data"] or {}
            return float(d.get("reward") or 0)
        except Exception:
            return 0.0

    def sign_info(self) -> Dict[str, Any]:
        return self.call("/gameApi/miniAppApi/student/v1/eggGame/getSignInfo", {})["Data"] or {}

    def mission(self) -> Dict[str, Any]:
        return self.call("/gameApi/miniAppApi/student/v2/eggGame/getMissionInfo", {})["Data"] or {}

    def study_progress(self) -> Dict[str, Any]:
        return self.call("/gameApi/miniAppApi/student/v1/eggGame/getStudyEggProgress", {})["Data"] or {}

    def me(self) -> Dict[str, Any]:
        return self.call("/miniApp/student/me/info", {})["Data"] or {}

    # ---- 1) 打卡 ----
    def do_sign(self) -> str:
        info = self.sign_info()
        if int(info.get("todaySignStatus") or 0) == 1:
            return "今日已签到"
        if DRY_RUN:
            return "干跑（今日未签到，可领 %.2f 蛋）" % self._today_sign_reward(info)
        try:
            d = self.call("/gameApi/miniAppApi/student/v1/eggGame/doSign", {})["Data"] or {}
        except ApiError as exc:
            if "已签" in exc.msg or "重复" in exc.msg:
                return "今日已签到"
            return "失败：%s" % exc.msg
        reward = float(d.get("reward") or 0)
        extra = float(d.get("extraReward") or 0)
        return "签到成功 +%.2f 蛋%s" % (reward, ("（含额外 +%.2f）" % extra) if extra else "")

    @staticmethod
    def _today_sign_reward(info: Dict[str, Any]) -> float:
        for it in info.get("dailyRewardList") or []:
            if int(it.get("signedStatus") or 0) == 0:
                return float(it.get("reward") or 0)
        return 0.0

    # ---- 2) 学习 ----
    def _audio_id(self) -> str:
        ok, data, _ = self.try_call("/miniApp/student/audio/list", {"Page": 1, "PageSize": 1})
        if ok and isinstance(data, dict):
            items = data.get("Items") or []
            if items and items[0].get("Id"):
                return str(items[0].get("Id"))
        return "263864"

    def _study_interval(self) -> Tuple[int, int]:
        interval, speed = 60, 1
        ok, d, _ = self.try_call("/gameApi/miniAppApi/student/v1/eggGame/getStudyInterval", {})
        if ok and isinstance(d, dict) and d.get("studyInterval"):
            interval = int(d.get("studyInterval") or 60)
        ok, d, _ = self.try_call("/gameApi/miniAppApi/student/v1/eggGame/getTimeAcceleratorConfig", {})
        if ok and isinstance(d, dict) and d.get("timeAcceleratorSpeed"):
            speed = max(1, int(d.get("timeAcceleratorSpeed") or 1))
        return max(1, interval), speed

    def do_study(self, rounds: int) -> str:
        prog = self.study_progress()
        status = int(prog.get("taskStatus") or 0)
        if status == 2:
            return "今日学习奖励已领完（%s 分钟 / %.2f 蛋）" % (
                prog.get("userStudyDailyDuration"), float(prog.get("dailyStudyScore") or 0))
        if DRY_RUN:
            return "干跑（已学 %s 分钟 / %.2f 蛋，state=%s）" % (
                prog.get("userStudyDailyDuration"), float(prog.get("dailyStudyScore") or 0), status)

        aid = self._audio_id()
        interval, speed = self._study_interval()
        gap = max(2, int(round(interval / float(speed))) + 2)
        gained = 0.0
        done = 0
        note = ""
        for i in range(rounds):
            t0 = time.time()
            try:
                d = self.call("/gameApi/miniAppApi/student/v3/eggGame/studyAccumulatedTime",
                              {"sessionId": aid, "sessionType": 1})["Data"] or {}
            except ApiError as exc:
                if exc.code == "10307" or "间隔" in exc.msg:
                    time.sleep(gap)
                    continue
                if exc.code == "10301":
                    aid = self._audio_id()
                    note = "音频ID刷新"
                    time.sleep(2)
                    continue
                note = "异常 %s %s" % (exc.code, exc.msg)
                break
            inc = float(d.get("scoreIncrease") or 0)
            gained += inc
            done += 1
            if str(d.get("taskStatus")) == "2":
                note = "今日学习已完成"
                break
            wait = gap - (time.time() - t0)
            if wait > 0 and i < rounds - 1:
                time.sleep(wait)

        # 阶段奖励（学习任务列表）
        extra = self._claim_learning_tasks()
        tail = " · " + note if note else ""
        txt = "学习 %d 轮 +%.2f 蛋%s" % (done, gained, tail)
        if extra:
            txt += " · 阶段奖励：" + extra
        return txt

    def _claim_learning_tasks(self) -> str:
        ok, mi, _ = self.try_call("/gameApi/miniAppApi/student/v2/eggGame/getMissionInfo", {})
        if not ok or not isinstance(mi, dict):
            return ""
        got: List[str] = []
        for it in mi.get("learningTaskList") or []:
            if isinstance(it, dict) and int(it.get("status") or 0) == 1:
                sid = it.get("id")
                ok2, d, _ = self.try_call("/gameApi/miniAppApi/student/v2/eggGame/studyCollectScoreByManual",
                                          {"scoreAccumulationId": sid})
                if ok2 and isinstance(d, dict):
                    got.append("+%.2f" % float(d.get("scoreIncrease") or 0))
        return " ".join(got)

    # ---- 3) 答题挑战（百万答题） ----
    def do_answer(self) -> str:
        ok, sb, err = self.try_call("/gameApi/miniAppApi/student/v3/million/sessionBanner", {})
        if not ok or not isinstance(sb, dict):
            return "场次查询失败：%s" % clean(err, 40)
        now = time.time()
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        sessions = sb.get("dataList") or []
        cur = None
        for s in sessions:
            st = str(s.get("startTime") or "")
            if st[:10] == today:
                cur = s
                break
        if not cur:
            return "今日无进行中场次（已完成/已结束/未开场）"
        sid = str(cur.get("sessionId") or "")
        if not sid:
            return "场次ID为空"
        if DRY_RUN:
            return "干跑（命中场次 %s %s~%s）" % (sid, cur.get("startTime"), cur.get("endTime"))

        try:
            d = self.call("/gameApi/miniAppApi/student/v1/million/startGame", {"sessionId": sid})["Data"] or {}
        except ApiError as exc:
            return "开始答题失败：%s %s" % (exc.code, exc.msg)

        game_id = str(d.get("gameId") or "")
        game_status = int(d.get("gameStatus") or 0)
        if game_status == 2:
            return self._smart_draw(sid)
        if game_status == 3:
            return "本场已失败（需帮帮卡/好友助力复活），跳过"

        qlist = d.get("questionList") or []
        answers = self._load_answers()
        idx = 0
        cur_qid = str(d.get("currentQuestionId") or "")
        for i, q in enumerate(qlist):
            if str(q.get("questionId")) == cur_qid:
                idx = i
                break
        score_inc = 0.0
        correct = 0
        for q in qlist[idx:]:
            qid = str(q.get("questionId") or "")
            title = str(q.get("questionContent") or "")
            options = self._parse_options(q.get("options"))
            ans = self._pick_answer(qid, title, options, answers)
            if not ans:
                return "题目无答案可用，已答对 %d 题后暂停（题：%s）" % (correct, clean(title, 30))
            try:
                self.call("/gameApi/miniAppApi/student/v1/million/startAnswer",
                          {"gameId": game_id, "questionId": qid})
            except ApiError:
                pass
            js_code = ""
            okv, ctrl, _ = self.try_call("/gameApi/miniAppApi/student/v1/million/getWxLoginVerifyCtrl", {})
            if okv and isinstance(ctrl, dict) and ctrl.get("needVerify"):
                # 风控要求 wx.login code，尝试老 code 缓存不可用则用 YYB 取一次
                try:
                    js_code = _yyb_code(self.host, self.ref)
                except Exception:
                    js_code = ""
            try:
                r = self.call("/gameApi/miniAppApi/student/v2/million/submitAnswer",
                              {"sessionId": sid, "gameId": game_id, "questionId": qid,
                               "userAnswer": ans, "answerTime": 80, "jsCode": js_code})["Data"] or {}
            except ApiError as exc:
                return "提交失败：%s %s（已答对 %d 题）" % (exc.code, exc.msg, correct)
            is_ok = bool(r.get("isCorrect"))
            right_opt = str(r.get("correctAnswer") or "").strip().upper()
            if is_ok:
                correct += 1
                self._save_answer(qid, title, ans)
                answers[qid] = ans
                answers[clean(title, 60)] = ans
            if not is_ok:
                if right_opt:
                    self._save_answer(qid, title, right_opt)
                return "第 %d 题答错（%s -> %s），本场失败，正确答案 %s%s" % (
                    correct + 1, clean(title, 24), ans, right_opt or "未知",
                    "，已写入当日答案库供其他账号使用" if right_opt else "")
            if bool(r.get("isCompleted")) or str(r.get("gameStatus")) == "2":
                break
            time.sleep(0.8)

        # 通关 -> 抽奖
        if correct >= len(qlist[idx:]) or correct >= len(qlist):
            draw = self._smart_draw(sid)
            return "答题通关 %d/%d 题 → %s" % (correct, len(qlist[idx:]), draw)
        return "已答对 %d 题，未通关" % correct

    def _smart_draw(self, sid: str) -> str:
        ok, gp, _ = self.try_call("/gameApi/miniAppApi/student/v1/million/gameProgress", {"sessionId": sid})
        if ok and isinstance(gp, dict):
            gs = int(gp.get("gameStatus") or 0)
            chance = int(gp.get("hasDrawChance") or 0)
            if gs == 2 and chance == 0:
                return "本场已通关且已抽奖"
            if gs != 2:
                return "本场未通关（gameStatus=%s）" % gs
        try:
            d = self.call("/gameApi/miniAppApi/student/v1/eggGame/millionQuestionDraw",
                          {"SessionId": sid})["Data"] or {}
        except ApiError as exc:
            return "抽奖失败：%s %s" % (exc.code, exc.msg)
        pi = d.get("PrizeInfo") or {}
        name = clean(pi.get("PrizeName"), 30)
        vnum = pi.get("VirtualNum")
        extra = ""
        if name and "鸡蛋" in name and vnum:
            extra = "+%s 蛋" % vnum
        return "抽奖得「%s」%s" % (name or "未知", (" " + extra) if extra else "")

    @staticmethod
    def _parse_options(raw: Any) -> Dict[str, str]:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k).upper(): str(v) for k, v in raw.items()}

    def _pick_answer(self, qid: str, title: str, options: Dict[str, str],
                     answers: Dict[str, str]) -> str:
        # 1) 当日/历史答案库优先（供其他账号直接复用，含第一账号试错所得正确答案）
        for k in (qid, clean(title, 60)):
            if k and k in answers and answers[k] in options:
                return answers[k]
        # 2) 内置题库（历史场次）
        if qid in KNOWN_ANSWERS and KNOWN_ANSWERS[qid] in options:
            return KNOWN_ANSWERS[qid]
        # 3) 题面关键词兜底
        for kw, ans in KNOWN_BY_TITLE.items():
            if kw in title and ans in options:
                return ans
        if len(options) == 1:
            return next(iter(options))
        scored: List[Tuple[float, str]] = []
        for k, v in options.items():
            scored.append((self._score_option(v), k))
        scored.sort(key=lambda x: x[0], reverse=True)  # 同分保持 A→D 原顺序
        if not scored:
            return ""
        return scored[0][1]

    @staticmethod
    def _score_option(text: str) -> float:
        t = str(text)
        pos = ["正确", "检查", "就医", "咨询", "遵医嘱", "按说明书", "按说明", "及时", "正规",
               "助听器", "老人节", "重阳", "促进钙吸收", "钙吸收", "微信", "报警", "拨打",
               "医院", "医生", "均衡", "适量", "适度", "运动", "蔬菜", "水果", "戒烟", "限酒",
               "核对", "保存", "注意", "安全", "先确认", "送医", "脑卒中", "理性", "冷静",
               "不轻信", "核实", "正规渠道", "家人", "沟通", "规律", "坚持", "保暖", "洗手",
               "通风", "睡眠", "体检", "复查", "健康", "遵医", "科学", "专业", "正规医院",
               "识别", "防范", "警惕", "妥善", "按需", "逐步", "温和", "循序渐进",
               "积极", "社区", "活动", "参加", "搭配", "合适", "恰当", "不点", "陌生",
               "帮忙", "子女", "重置", "长辈版", "适老化", "无障碍", "政务", "求助", "结伴",
               "心肺", "呼吸", "休息", "120", "急救", "控制中心", "下拉屏幕", "点亮",
               "玉米", "粗粮", "杂粮", "燕麦", "荞麦", "红薯"]
        neg = ["随便", "不用管", "将就", "自己买", "偏方", "立刻转", "马上转", "立刻汇款",
               "大额", "无效", "只会", "容易得", "没什么", "无法", "只能当面", "不相信",
               "无所谓", "越贵越好", "越多越好", "包治", "根治", "秘方", "不管", "忍着",
               "硬扛", "随意", "立即停药", "自己停", "不用检查", "不用治疗", "靠运气",
               "封闭", "胡思乱想", "闷在家", "焦虑", "不好的事", "全换成", "只吃", "只喝",
               "卸载", "重新安装", "注册新", "试着", "输几个", "点开", "看看能领", "转发",
               "输入信息", "先转一点", "筹钱", "按要求", "未设", "拉黑", "卸载重装",
               "付费", "另下载", "下载", "需另", "咬牙", "带病", "硬撑", "干活",
               "白面", "精白", "糯米", "点网址", "另装", "夜间", "没有此功能"]
        s = 0.0
        for w in pos:
            if w in t:
                s += 3.0
        for w in neg:
            if w in t:
                s -= 4.0
        if "不" in t and any(x in t for x in ("不可", "不能", "不要", "不会", "不宜")):
            s += 0.5
        return s

    # ---- 当日答案库（按日分区，多账号共享：先答题账号写入，后续账号直接使用）----
    @staticmethod
    def _today_str() -> str:
        return time.strftime("%Y-%m-%d", time.localtime())

    @staticmethod
    def _read_bank() -> Dict[str, Any]:
        try:
            with open(ANSWER_BANK, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _write_bank(bank: Dict[str, Any]) -> None:
        try:
            with open(ANSWER_BANK, "w", encoding="utf-8") as fh:
                json.dump(bank, fh, ensure_ascii=False, indent=1)
        except Exception:
            pass

    @classmethod
    def _load_answers(cls) -> Dict[str, str]:
        """返回 {qid: 答案, 题面: 答案}：当日答案最后写入保证最高优先，历史/旧格式兜底。"""
        bank = cls._read_bank()
        days = bank.get("days") if isinstance(bank.get("days"), dict) else {}
        out: Dict[str, str] = {}
        # 旧扁平格式 {qid: "D"}
        for k, v in bank.items():
            if k != "days" and isinstance(v, str):
                out[k] = v
        today = cls._today_str()
        for day in sorted(days.keys()):
            if day == today:
                continue
            qs = days.get(day) if isinstance(days.get(day), dict) else {}
            for qid, ent in qs.items():
                if isinstance(ent, dict) and ent.get("a"):
                    out[qid] = str(ent.get("a"))
                    if ent.get("t"):
                        out[str(ent.get("t"))] = str(ent.get("a"))
        qs = days.get(today) if isinstance(days.get(today), dict) else {}
        for qid, ent in qs.items():
            if isinstance(ent, dict) and ent.get("a"):
                out[qid] = str(ent.get("a"))
                if ent.get("t"):
                    out[str(ent.get("t"))] = str(ent.get("a"))
        return out

    @classmethod
    def _save_answer(cls, qid: str, title: str, ans: str) -> None:
        """把正确答案写入「当日答案」（days[today][qid]），供其他账号直接使用。"""
        ans = str(ans or "").strip().upper()
        if not qid or not ans:
            return
        bank = cls._read_bank()
        days = bank.get("days") if isinstance(bank.get("days"), dict) else {}
        # 迁移旧扁平格式
        legacy = {k: v for k, v in bank.items() if k != "days" and isinstance(v, str)}
        if legacy:
            lg = days.setdefault("legacy", {})
            for k, v in legacy.items():
                if isinstance(lg, dict):
                    lg.setdefault(k, {"a": v, "t": "", "ts": 0})
        today = cls._today_str()
        qs = days.get(today)
        if not isinstance(qs, dict):
            qs = {}
            days[today] = qs
        qs[qid] = {"a": ans, "t": clean(title, 60), "ts": int(time.time())}
        cls._write_bank({"days": days})

    # ---- 4) 分享 ----
    def do_share(self) -> str:
        mi = self.mission()
        for it in mi.get("gameInfos") or []:
            if it.get("gameType") == "share_group" and int(it.get("gameStatus") or 0) == 2:
                return "今日分享任务已完成"
        if DRY_RUN:
            return "干跑（可分享领蛋）"
        try:
            d = self.call("/gameApi/miniAppApi/student/v1/eggGame/shareToGroup",
                          {"remark": "gamePackage/game/index"})["Data"] or {}
        except ApiError as exc:
            if exc.code == "10206":
                return "今日分享次数已用完"
            return "失败：%s %s" % (exc.code, exc.msg)
        return "分享成功 +%.2f 蛋" % float(d.get("score") or 0)

    # ---- 5) 喂食（每次运行用完剩余次数） ----
    def do_feed(self) -> str:
        ok, info, err = self.try_call("/gameApi/miniAppApi/student/v1/eggGame/getChickenInfo", {})
        if not ok or not isinstance(info, dict):
            return "状态查询失败：%s" % clean(err, 30)
        remain = int(info.get("remainFeedNum") or 0)
        if remain <= 0:
            return "今日无可喂次数"
        if DRY_RUN:
            return "干跑（剩余可喂 %d 次）" % remain
        fed = 0
        gained = 0.0
        note = ""
        left = remain
        for _ in range(remain):
            try:
                d = self.call("/gameApi/miniAppApi/student/v1/eggGame/feedChicken", {})["Data"] or {}
            except ApiError as exc:
                note = "（第 %d 次失败：%s %s）" % (fed + 1, exc.code, exc.msg)
                break
            fed += 1
            gained += float(d.get("reward") or 0)
            try:
                left = int(d.get("remainFeedNum"))
            except Exception:
                left = 0
            if left <= 0:
                break
            time.sleep(0.6)
        tail = note or (("（剩余 %d 次）" % left) if left > 0 else "")
        return "喂食 %d 次 +%.2f 蛋%s" % (fed, gained, tail)


# --------------------------------------------------------------------------- #
# 单账号
# --------------------------------------------------------------------------- #
def run_account(host: str, ref: str, label: str) -> Dict[str, Any]:
    log("\n%s\n👤 账号 %s" % ("—" * 62, label))
    cli = Lxxf.login(host, ref)
    log("   登录成功 uid=%s openid=%s" % (cli.uid, clean(cli.openid, 12)))

    start_egg = cli.chicken()
    log("   初始鸡蛋：%.2f" % start_egg)

    res: Dict[str, Any] = {"label": label, "uid": cli.uid, "start_egg": start_egg,
                           "sign": "", "study": "", "answer": "", "share": "", "feed": ""}

    if DO_SIGN:
        res["sign"] = cli.do_sign()
        log("   打卡：" + res["sign"])

    if DO_ANSWER:
        try:
            res["answer"] = cli.do_answer()
        except Exception as exc:
            res["answer"] = "异常：%s" % clean(exc, 80)
        log("   答题挑战：" + res["answer"])

    if DO_SHARE:
        try:
            res["share"] = cli.do_share()
        except Exception as exc:
            res["share"] = "异常：%s" % clean(exc, 80)
        log("   分享：" + res["share"])

    if DO_FEED:
        try:
            res["feed"] = cli.do_feed()
        except Exception as exc:
            res["feed"] = "异常：%s" % clean(exc, 80)
        log("   喂食：" + res["feed"])

    if DO_STUDY:
        try:
            res["study"] = cli.do_study(STUDY_ROUNDS)
        except Exception as exc:
            res["study"] = "异常：%s" % clean(exc, 80)
        log("   学习：" + res["study"])

    end_egg = cli.chicken()
    res["end_egg"] = end_egg
    res["delta"] = round(end_egg - start_egg, 2)
    log("   最终鸡蛋：%.2f（%+.2f）" % (end_egg, res["delta"]))
    return res


# --------------------------------------------------------------------------- #
# 汇总 / 通知
# --------------------------------------------------------------------------- #
def build_report(results: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    if DRY_RUN:
        lines.append("🔶 干跑模式，未执行任何写操作")
    ok = [r for r in results if not r.get("error")]
    fail = [r for r in results if r.get("error")]
    lines.append("账号统计：%d 正常 / %d 异常" % (len(ok), len(fail)))
    for r in ok:
        lines.append("\n—— 账号 %s（uid %s）——" % (r["label"], r.get("uid")))
        lines.append("打卡：%s" % (r.get("sign") or "—"))
        lines.append("学习：%s" % (r.get("study") or "—"))
        lines.append("答题挑战：%s" % (r.get("answer") or "—"))
        lines.append("分享：%s" % (r.get("share") or "—"))
        lines.append("喂食：%s" % (r.get("feed") or "—"))
        d = r.get("delta")
        arrow = ("%+.2f" % d) if isinstance(d, (int, float)) else "—"
        lines.append("鸡蛋：%.2f → %.2f（%s）" % (r.get("start_egg") or 0, r.get("end_egg") or 0, arrow))
    for r in fail:
        lines.append("\n—— 账号 %s ——\n异常：%s" % (r["label"], r.get("error")))
    if ok:
        s = sum(r.get("start_egg") or 0 for r in ok)
        e = sum(r.get("end_egg") or 0 for r in ok)
        lines.append("\n合计鸡蛋：%.2f → %.2f（%+.2f）" % (s, e, e - s))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 通知模块（适配青龙内置 notify.py + 面板「系统设置→消息推送」）
# --------------------------------------------------------------------------- #
QL_CONFIG_SH = "/ql/data/config/config.sh"
QL_NOTIFY_PATHS = ("/ql/data/scripts/notify.py", "/ql/scripts/notify.py", "/ql/shell/notify.py", "notify.py")
NOTIFY_OFF = os.getenv("LXXF_NOTIFY_OFF", "") == "1"


def _load_ql_config() -> Dict[str, str]:
    """解析青龙 config.sh 中 export 的推送变量（系统设置→消息推送 落盘位置）。"""
    try:
        with open(QL_CONFIG_SH, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read()
    except Exception:
        return {}
    cfg: Dict[str, str] = {}
    for m in re.finditer(r'''export\s+([A-Za-z0-9_]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\n]*))''', src):
        k = m.group(1)
        v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else (m.group(4) or ""))
        cfg[k] = (v or "").strip().strip('"').strip("'")
    return cfg


def _ensure_ql_env() -> None:
    """把 config.sh 的推送变量补齐到进程环境（task 环境下已注入，缺才补）。"""
    for k, v in _load_ql_config().items():
        if v and k not in os.environ:
            os.environ[k] = v


def _notify_via_ql(title: str, content: str) -> bool:
    """调用青龙内置 notify.py 的 send()，兼容 panel 全部推送渠道。"""
    _ensure_ql_env()
    for path in QL_NOTIFY_PATHS:
        if not os.path.exists(path):
            continue
        try:
            import contextlib
            import importlib.util
            spec = importlib.util.spec_from_file_location("ql_notify", path)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                spec.loader.exec_module(mod)  # type: ignore[union-attr]
                if not hasattr(mod, "send"):
                    continue
                mod.send(title, content)
            out = buf.getvalue()
            if "无推送渠道" in out or "请检查通知变量" in out:
                log("⚠️ [通知] 青龙 notify 未配置任何推送渠道")
                return False
            log("📨 通知已通过青龙 notify 发送")
            return True
        except Exception as exc:
            log("⚠️ [通知] 青龙 notify 异常：%s" % clean(exc, 120))
    return False


def _notify_via_own(title: str, content: str) -> Optional[str]:
    """青龙 notify 不可用/未配置渠道时的内置直推：PushPlus / 企微机器人 / Bark / Server酱。"""
    _ensure_ql_env()
    # 1) PushPlus
    tok = (os.getenv("PUSH_PLUS_TOKEN") or os.getenv("PLUSPLUS_TOKEN") or "").strip()
    if tok:
        try:
            tpl = (os.getenv("PUSH_PLUS_TEMPLATE") or "txt").strip() or "txt"
            js = _http("POST", "https://www.pushplus.plus/send",
                       {"token": tok, "title": title, "content": content, "template": tpl}, timeout=20)
            if isinstance(js, dict) and int(js.get("code") or 0) == 200:
                return "PushPlus"
        except Exception:
            pass
    # 2) 企业微信机器人
    hook = (os.getenv("WEWORK_WEBHOOK_URL") or os.getenv("QYWX_WEBHOOK_URL") or "").strip()
    if hook:
        try:
            js = _http("POST", hook, {"msgtype": "text", "text": {"content": title + "\n" + content}}, timeout=20)
            if isinstance(js, dict) and int(js.get("errcode") or 0) == 0:
                return "企业微信机器人"
        except Exception:
            pass
    # 3) Bark
    bark = (os.getenv("BARK_PUSH") or os.getenv("BARK_URL") or "").strip()
    if bark:
        try:
            if "://" not in bark:
                bark = "https://api.day.app/" + bark
            url = "%s/%s/%s" % (bark.rstrip("/"), urllib.parse.quote(title), urllib.parse.quote(content))
            _http("GET", url, None, timeout=20)
            return "Bark"
        except Exception:
            pass
    # 4) Server酱
    sckey = (os.getenv("SERVERCHAN_SCKEY") or os.getenv("PUSH_KEY") or "").strip()
    if sckey:
        try:
            js = _http("POST", "https://sctapi.ftqq.com/%s.send" % sckey,
                       {"title": title, "desp": content}, timeout=20)
            if isinstance(js, dict) and int(js.get("code") or 0) == 0:
                return "Server酱"
        except Exception:
            pass
    return None


def send_notify(title: str, content: str) -> None:
    if NOTIFY_OFF:
        log("🔕 通知已关闭（LXXF_NOTIFY_OFF=1）")
        return
    if _notify_via_ql(title, content):
        return
    channel = _notify_via_own(title, content)
    if channel:
        log("📨 通知已通过 %s 发送" % channel)
        return
    log("⚠️ [通知] 无可用推送渠道（青龙 系统设置→消息推送 未配置，或设置 PUSH_PLUS_TOKEN）")


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def main() -> int:
    raw = (os.getenv("YYB_SERVER", "") or "").strip()
    if not raw:
        log("❌ 未配置 YYB_SERVER（格式：地址@账号ID，多账号每行一条）")
        return 1
    accounts: List[Tuple[str, str, str]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "@" not in line:
            log("⚠️ 忽略格式错误的行：%s" % clean(line, 60))
            continue
        host, ref = line.rsplit("@", 1)
        accounts.append((host.strip(), ref.strip(), ref.strip()))
    if not accounts:
        log("❌ YYB_SERVER 解析结果为空")
        return 1

    # 主号收尾：主号排到最后，前面的账号先答题探路（错题答案写当日答案库），主号直接一次通关
    main_ref = (os.getenv("LXXF_MAIN_REF", "1") or "1").strip()
    if main_ref and len(accounts) > 1:
        mains = [a for a in accounts if a[1] == main_ref]
        if mains:
            accounts = [a for a in accounts if a[1] != main_ref] + mains
            log("📌 主号（ref=%s）排到最后执行：前面的账号先探路写当日答案库" % main_ref)

    log("🏠 %s 启动 · 共 %d 个账号%s" % (APP_NAME, len(accounts), " · 干跑模式" if DRY_RUN else ""))
    results: List[Dict[str, Any]] = []
    for idx, (host, ref, label) in enumerate(accounts, 1):
        try:
            results.append(run_account(host, ref, "%d（%s）" % (idx, label)))
        except Exception as exc:
            log("   ❌ 账号 %s 处理异常：%s" % (label, clean(exc, 160)))
            results.append({"label": "%d（%s）" % (idx, label), "error": clean(exc, 160)})

    report = build_report(results)
    log("\n%s\n汇总\n%s\n%s" % ("=" * 62, "=" * 62, report))
    send_notify(APP_NAME, report)
    return 1 if [r for r in results if r.get("error")] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
