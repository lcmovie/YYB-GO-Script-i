# YYB-GO-Script-i

青龙脚本订阅仓库，脚本按运行方式分为两类：

- `wx-script/`：对接 [YYB-Go-Enhanced](https://github.com/525815266/YYB-Go-Enhanced) 的微信小程序脚本。
- `idp-script/`：独立脚本。

## 青龙拉库命令

### 1. 只拉取微信小程序脚本

```bash
ql repo "https://github.com/lcmovie/YYB-GO-Script-i.git" "^wx-script/.*\.(js|py)$" "" "" "main" "js py"
```

### 2. 只拉取独立脚本

```bash
ql repo "https://github.com/lcmovie/YYB-GO-Script-i.git" "^idp-script/.*\.(js|py)$" "" "" "main" "js py"
```

### 3. 拉取全部脚本

```bash
ql repo "https://github.com/lcmovie/YYB-GO-Script-i.git" "^(wx-script|idp-script)/.*\.(js|py)$" "" "" "main" "js py"
```

参数顺序：

```text
仓库地址 | 白名单 | 黑名单 | 依赖文件 | 分支 | 文件后缀
```

不同青龙版本的 `ql repo` 参数可能存在差异。如果命令行筛选无效，请在青龙面板的“订阅管理”中填写相同的仓库地址、分支和白名单。

## 微信小程序脚本

目录：`wx-script/`

| 脚本 | 文件名 |
|---|---|
| 飞猪签到 | [`fzqd.py`](wx-script/fzqd.py) |
| 红色火箭 | [`hshj.js`](wx-script/hshj.js) |
| 华润通签到 | [`hrt.py`](wx-script/hrt.py) |
| 嘉立创签到 | [`jlc.py`](wx-script/jlc.py) |
| 君品荟签到 | [`jph.js`](wx-script/jph.js) |
| 微信支付提现笔笔省 | [`txbbs.py`](wx-script/txbbs.py) |
| 小米社区任务 | [`xiaomi.py`](wx-script/xiaomi.py) |
| 中通快递 | [`ztkd.py`](wx-script/ztkd.py) |
| 平安i动签到 | [`paid.js`](wx-script/paid.js) |
| 长虹智慧家 | [`chzhjj.py`](wx-script/chzhjj.py) |
| 创维 | [`cw.js`](wx-script/cw.js) |
| QQ音乐签到 | [`qqmusic.py`](wx-script/qqmusic.py) |
| 爱裹旧衣回收 | [`agyh.js`](wx-script/agyh.js) |
| 白鲸鱼旧衣服回收 | [`bjy.py`](wx-script/bjy.py) |
| 回收猿签到 | [`hsy.py`](wx-script/hsy.py) |
| 漓泉啤酒生态营地 | [`lqpj.py`](wx-script/lqpj.py) |
| 太平洋蓝医保 | [`tpylyb.py`](wx-script/tpylyb.py) |
| 丸丫甄选 | [`wyzx.js`](wx-script/wyzx.js) |
| Zippo会员 | [`zippo.js`](wx-script/zippo.js) |
| 神州车友会签到 | [`szcyh.py`](wx-script/szcyh.py) |
| 中华保签到 | [`zhb.py`](wx-script/zhb.py) |
| 中国移动10086+签到 | [`yd10086.py`](wx-script/yd10086.py) |
| 南方航空签到 | [`nfhk.py`](wx-script/nfhk.py) |
| 哈啰出行 | [`hlcx.py`](wx-script/hlcx.py) |
| WorkBuddy签到 | [`WorkBuddy_yyb.py`](wx-script/WorkBuddy_yyb.py) |
| elm_Cookie同步 | [`elm_cookie.py`](wx-script/elm_cookie.py) |
| 勇闯天涯签到 | [`ycty.py`](wx-script/ycty.py) |
| 众安健康签到 | [`zajk.py`](wx-script/zajk.py) |
| JD Cookie同步 | [`jd_cookie.py`](wx-script/jd_cookie.py) |
| 移动云盘（code版） | [`ydyp_code.py`](wx-script/ydyp_code.py) |
| 顺丰速运自动任务 | [`sfsy.py`](wx-script/sfsy.py) |
| 影视飓风 | [`YSJF.js`](wx-script/YSJF.js) |
| 海信爱家 | [`hxaj.js`](wx-script/hxaj.js) |
| 囤囤熊 | [`ttx.py`](wx-script/ttx.py) |
| 交个朋友签到 | [`jgpy.js`](wx-script/jgpy.js) |
| 绿蜜蜂签到 | [`lmf.py`](wx-script/lmf.py) |
| 乐学先锋领鸡蛋 | [`lxxf.py`](wx-script/lxxf.py) |
| 同程旅行里程签到福利日常 | [`tclx.py`](wx-script/tclx.py) |

## 独立脚本

目录：`idp-script/`

| 脚本 | 文件名 |
|---|---|
| 福利吧签到 | [`fulibasign.js`](idp-script/fulibasign.js) |
| 联通 | [`lt.py`](idp-script/lt.py) |
| 网易云音乐签到脚本 | [`netease_full.js`](idp-script/netease_full.js) |
| 微软积分 | [`microsoft_rewards.js`](idp-script/microsoft_rewards.js) |
| 雨云自动签到 | [`Rainyun.py`](idp-script/Rainyun.py) |
| 电信光耀网龄12月 | [`dxgy12.py`](idp-script/dxgy12.py) |
| 电信口令码12.11 | [`dxklm12.11.py`](idp-script/dxklm12.11.py) |
| 电信AI奇遇 | [`dxai.py`](idp-script/dxai.py) |
| 电信好运连连大转盘 | [`dxhyll12.py`](idp-script/dxhyll12.py) |

各脚本所需环境变量、依赖和定时规则请查看对应文件头部说明。

## 注意事项

- 微信登录 code 通常只能使用一次，多个微信任务请错开运行时间。
- 外部接口可能随时调整，语法检查通过不代表业务接口永久可用，请以青龙实际运行日志为准。
- 本仓库脚本仅供学习和个人测试，请遵守相关服务条款及当地法律法规。
