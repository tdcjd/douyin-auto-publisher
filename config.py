# -*- coding: utf-8 -*-
"""
全局配置。

抖音（创作者中心）会不定期改版，改版后页面元素会变，
**优先只需要修改本文件里的选择器列表**，不需要动业务代码。
所有选择器都写成"列表"，代码会按顺序逐个尝试，命中第一个可用的。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# 目录
#   BUNDLE_DIR：程序自带资源（static/ 等）。打包成 exe 后指向解包目录。
#   ROOT      ：运行数据目录。打包后指向 exe 所在文件夹，做到"绿色便携"。
# --------------------------------------------------------------------------
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))

if getattr(sys, "frozen", False):
    ROOT = Path(os.getenv("DOUYIN_HOME") or Path(sys.executable).resolve().parent)
else:
    ROOT = Path(os.getenv("DOUYIN_HOME") or Path(__file__).resolve().parent)

STATIC_DIR = BUNDLE_DIR / "static"

# --------------------------------------------------------------------------
# 运行数据目录
# --------------------------------------------------------------------------
DATA_DIR = ROOT / "data"
PROFILE_DIR = DATA_DIR / "profiles"      # 每个账号一个浏览器用户目录（登录态存在这里）
UPLOAD_DIR = DATA_DIR / "uploads"        # 上传的视频
LOG_DIR = DATA_DIR / "logs"              # 失败截图 / 日志
TRASH_DIR = DATA_DIR / "trash"           # 删除账号时，登录资料先挪到这里保留几天
AVATAR_DIR = DATA_DIR / "avatars"        # 账号头像落盘
GEN_DIR = DATA_DIR / "gen"               # AI 生成视频的中间分段文件
BIN_DIR = DATA_DIR / "bin"               # 自动下载的 ffmpeg 放这里
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
CHAT_FILE = DATA_DIR / "chat.json"

# 删除账号后，登录资料在 data/trash 里保留多少天（删掉就要重新扫码，留个后悔药）
# 用户丢过三次号，所以从 7 天提到 30 天。
TRASH_KEEP_DAYS = int(os.getenv("DOUYIN_TRASH_DAYS", "30"))

# --------------------------------------------------------------------------
# DeepSeek 智能体
# --------------------------------------------------------------------------
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")   # 也可以在界面里填，存 data/settings.json
AGENT_MAX_STEPS = int(os.getenv("DOUYIN_AGENT_MAX_STEPS", "8"))   # 一句话最多几轮工具调用
AGENT_TEMPERATURE = float(os.getenv("DOUYIN_AGENT_TEMP", "0.7"))
AGENT_TIMEOUT = int(os.getenv("DOUYIN_AGENT_TIMEOUT", "180"))     # 单次请求超时（秒）
AGENT_HISTORY_LIMIT = 30                                          # 带给模型的历史消息条数

# --------------------------------------------------------------------------
# AI 视频生成
# --------------------------------------------------------------------------
VIDEO_DURATIONS = (5, 10, 15)            # 可选时长（秒）
VIDEO_DEFAULT_DURATION = 5
VIDEO_DEFAULT_RESOLUTION = "720p"
VIDEO_DEFAULT_RATIO = "16:9"
VIDEO_POLL_INTERVAL = 5                  # 轮询生成进度间隔（秒）
VIDEO_POLL_TIMEOUT = int(os.getenv("DOUYIN_VIDEO_POLL_TIMEOUT", "1800"))   # 单段最长等待（秒）
VIDEO_SEGMENT_SECONDS = 5                # 超过供应商上限时，按这个长度切段

# 供应商元信息（前端展示用）
#   allowed_durations：供应商单次接受的离散时长（None = 连续可调）
#   min_duration     ：单段最短秒数，分段时要避开
VIDEO_PROVIDERS = {
    "agnes": {
        "label": "Agnes AI · Agnes Video 2.5",
        "note": "支持首尾帧 / 多模态参考，单段 4~12 秒，图片需公网地址",
        "max_duration": 12,
        "min_duration": 4,
        "allowed_durations": None,
        "key_field": "agnes_api_key",
    },
    "ark": {
        "label": "火山方舟 · 豆包 Seedance 1.5 Pro",
        "note": "本地图片可直接用（base64），单段 4~12 秒，可生成音频",
        "max_duration": 12,
        "min_duration": 4,
        "allowed_durations": None,
        "key_field": "ark_api_key",
    },
    "dashscope": {
        "label": "阿里云百炼 · 通义万相",
        "note": "图片需要公网地址；单段 5 秒",
        "max_duration": 5,
        "min_duration": 5,
        "allowed_durations": [5],
        "key_field": "dashscope_api_key",
    },
}

# ffmpeg 下载源（用于把多段视频拼起来，做 15 秒）。按顺序尝试，谁快用谁。
FFMPEG_DOWNLOAD_URLS = [
    u for u in [
        os.getenv("DOUYIN_FFMPEG_URL", "").strip(),
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ] if u
]

# --------------------------------------------------------------------------
# 账号角色：同一个抖音号可以既是发布号又是百应号
# --------------------------------------------------------------------------
ROLE_PUBLISH = "publish"     # 用来发布作品（登录抖音创作者中心）
ROLE_BUYIN = "buyin"         # 用来登录百应选品（登录抖音电商百应）
ROLE_DOUBAO = "doubao"       # 用来登录豆包网页版，靠网页生成视频
ROLE_DOUYIN = "douyin"       # 抖音号：登录 www.douyin.com，用来搜别人、看别人作品（仿品用）
ROLE_QC = "qianchuan"        # 巨量千川·小千川号（给自己作品投放）
ROLE_QC_BIG = "qc_big"        # 巨量千川·大千川号（给小千川号的作品投放）
ROLES = (ROLE_PUBLISH, ROLE_BUYIN, ROLE_DOUBAO, ROLE_DOUYIN,
         ROLE_QC, ROLE_QC_BIG)

# ---- 千川全域投放（需求2）----
QC_HOME = "https://qianchuan.jinritemai.com/"
QC_LOGIN_ENTRY = ["抖音", "抖音登录", "抖音APP扫码"]      # 登录页底部第一个抖音按钮
QC_ROI_DEFAULT = 99          # 净成交ROI目标，不填默认 99
QC_BUDGET_DEFAULT = 300      # 投放日预算（元），不填默认 300
QC_MAX_PRODUCTS = 30
# 一个大千川号最多能挂多少个小千川号（用户要求 30）
QC_BIG_MAX_SMALL = 30         # 页面「已添加 x/30」上限
QC_RETRY = 2                 # 单步失败重试次数
ROLE_LABELS = {ROLE_PUBLISH: "发布号", ROLE_BUYIN: "百应号", ROLE_DOUBAO: "豆包号",
               ROLE_DOUYIN: "抖音号", ROLE_QC: "小千川号",
               ROLE_QC_BIG: "大千川号"}
ROLE_SHORT = {ROLE_PUBLISH: "发布", ROLE_BUYIN: "百应", ROLE_DOUBAO: "豆包",
              ROLE_DOUYIN: "抖音", ROLE_QC: "小千川", ROLE_QC_BIG: "大千川"}

# --------------------------------------------------------------------------
# 豆包网页版（用浏览器登录，靠网页版生成视频）
# --------------------------------------------------------------------------
# 豆包号的登录页（打开它，没登录会要求扫码/手机号登录）
# ★ 2026-11-10：水印开关没确认时，是否仍然下载视频
#   False（默认）= 继续下载并在日志提醒；True = 严格拒绝（宁可不发）
DOUBAO_REQUIRE_NO_WATERMARK = False

DOUBAO_HOME = "https://www.doubao.com/"
DOUBAO_LOGIN_URL_HINTS = ["login", "passport", "sso", "signin", "account"]
DOUBAO_LOGIN_PAGE_MARKERS = [
    'text=登录',
    'text=扫码登录',
    'text=验证码登录',
    'text=手机号登录',
    'text=立即登录',
    '[class*="login"]',
    '[class*="qrcode"]',
]
DOUBAO_LOGGED_IN_MARKERS = [
    'text=新对话',
    'text=新建对话',
    'text=我的',
    'text=历史对话',
    '[class*="conversation"]',
    '[class*="chat-input"]',
    '[contenteditable="true"]',
    'textarea',
]
# --------------------------------------------------------------------------
# 豆包：每日生成次数 + 首次的验证码
# --------------------------------------------------------------------------
# 用户要求：一个豆包号**一天最多生成 5 次视频**，用完了要明确提示。
# 选品车页面地址（带 universal_page_params_id 时列表接口才会重新拉）
BUYIN_PICKCART_URL = (
    "https://buyin.jinritemai.com/dashboard/merch-picking-cart"
    "?btm_ppre=a10091.b089178.c809509.d0&btm_pre=a10091.b24215.c809509.d0"
    "&btm_show_id=f15a9f38-248b-4c86-b9b4-d2de1c3c6eb4"
    "&pre_universal_page_params_id=&universal_page_params_id=41008a1f-55bb-421c-8f78-382543b2d3b2"
)

# FFmpeg 优化的超时（秒）：拿不到音频/转码太久就跳过，绝不干等
FFMPEG_AUDIO_TIMEOUT = 180      # 用浏览器取音频最多等多久
FFMPEG_OPT_TIMEOUT = 300        # 转码最多等多久
FFMPEG_WINDOW_WAIT = 45         # 等抖音号窗口最多多久（拿不到就跳过优化）

# 豆包每个号每天的生成次数上限（用户要求：从 10 次改成 5 次）
DOUBAO_DAILY_LIMIT = int(os.getenv("DOUBAO_DAILY_LIMIT", "5"))

# 定时发布相关
#   抖音的「定时发布」有范围限制（太近/太远都不行），这里按常见规则给个安全带
SCHEDULE_MIN_HOURS = float(os.getenv("SCHEDULE_MIN_HOURS", "2"))    # 至少 2 小时后
SCHEDULE_MAX_DAYS = float(os.getenv("SCHEDULE_MAX_DAYS", "14"))    # 最多 14 天内
SCHEDULE_DEFAULT_HOURS = float(os.getenv("SCHEDULE_DEFAULT_HOURS", "1"))

# FFmpeg 优化：指定时长时，**前 N 秒保持不变速**，只对后面部分变速
# ★ 方案A（用户确认）：豆包水印会出现在**右下**也可能出现在**左上**，
#   所以在 FFmpeg 优化时把上下各裁掉这么多比例，贴边水印必然消失。
# ★ 2026-11-10 用户要求：**不要裁剪**（画面原样）。
#   想让 FFmpeg 优化时裁掉上下贴边，把这两个值改回 0.07 / 0.10 即可。
WATERMARK_CROP_TOP = float(os.getenv("DOUYIN_WM_TOP", "0"))
WATERMARK_CROP_BOTTOM = float(os.getenv("DOUYIN_WM_BOTTOM", "0"))

# ★ 用户要求（2026-10-30）：**前 2 秒不变速**，2 秒之后才开始变速
FFMPEG_KEEP_ORIGINAL_SECONDS = float(
    os.getenv("FFMPEG_KEEP_ORIGINAL_SECONDS", "2"))
# 目标时长的允许范围（秒）
FFMPEG_TARGET_MIN = 1.0
FFMPEG_TARGET_MAX = 60.0
# 次数记在哪（按 日期 + 账号id）
DOUBAO_QUOTA_FILE = "doubao_quota.json"
# --------------------------------------------------------------------------
# 验证码的新处理方案（用户明确要求的）
# --------------------------------------------------------------------------
# 用户原话：「如果遇到需要拖动的验证码，就自动把那个豆包浏览器窗口提到最前面，
# 之后是每二十秒弹一次窗口，如果三次都没有通过就自动关闭页面停止该窗口的工作。
# 当完成验证码时，项目软件会再次发给豆包图片和提示词以及 15 秒后的确认」
#
# ⚠ 旧的"只要是当天第一次用豆包就无条件等 60 秒"那套**已废除**。
# 验证码给用户多久（秒）：到时间不管过没过，都关窗重开重传
DOUBAO_CAPTCHA_WAIT = float(os.getenv("DOUBAO_CAPTCHA_WAIT", "60"))
# 弹几次（兼容旧配置，现在按 WAIT/INTERVAL 自动算）
DOUBAO_CAPTCHA_ROUNDS = int(os.getenv("DOUBAO_CAPTCHA_ROUNDS", "3"))
# 每几秒把窗口提到最前面提醒一次
DOUBAO_CAPTCHA_INTERVAL = float(os.getenv("DOUBAO_CAPTCHA_EVERY", "15"))
# 验证码过了之后：重发图+提示词，等这么多秒再点确认
DOUBAO_CONFIRM_AFTER_CAPTCHA = float(
    os.getenv("DOUBAO_CONFIRM_AFTER_CAPTCHA", "15"))
# 用户要求：豆包消息发送失败（截图里那个红色感叹号，通常是弹了验证码）时，
# 不要再点确认 —— 先等这么多秒让用户把验证码弄完，
# 然后把图片+提示词重发一遍，再等 DOUBAO_CONFIRM_AFTER_CAPTCHA 秒才点确认。
DOUBAO_FAIL_WAIT = float(os.getenv("DOUBAO_FAIL_WAIT", "60"))
# 用户实测（截图对比）：豆包这个流程要**确认两次**才真的开始渲染。
#   只发 1 次 -> 它回「正在生成，请稍等片刻」然后就卡住，永远出不来；
#   第 1 次 -> 等 20 秒 -> 第 2 次 -> 它才回「本次使用 Seedance 2.0 Mini
#   生成，预计等待 5 分钟」，视频才开始渲染。
DOUBAO_CONFIRM_TWICE_GAP = float(os.getenv("DOUBAO_CONFIRM_TWICE_GAP", "20"))
# 用户要求（第二次澄清）：图片上传完**立刻**开始输提示词，
# **输的过程大约这么多秒（用户要求 30 秒，长提示词也够）**（不是先干等），输完再和图片一起发出去。
DOUBAO_TYPE_PROMPT_SECONDS = float(os.getenv("DOUBAO_TYPE_PROMPT_SECONDS", "30"))
# 兼容老名字（有地方还在读它）
DOUBAO_AFTER_UPLOAD_WAIT = float(os.getenv("DOUBAO_AFTER_UPLOAD_WAIT", "1"))


# 用户描述：**当天第一次**生成视频时，发完消息会弹验证码，
# 导致第一次发送失败。正确做法是——发完别急着点确认，
# **等大约一分钟**再重新发一次图片和提示词，然后再确认。
DOUBAO_FIRST_WAIT = float(os.getenv("DOUBAO_FIRST_WAIT", "60"))     # 等多久
DOUBAO_FIRST_RETRY = int(os.getenv("DOUBAO_FIRST_RETRY", "2"))      # 重发几次

# 昵称：这个字样的都不是昵称（按钮/菜单文字），抓到就丢
# --------------------------------------------------------------------------
# 从**网络响应**里认用户信息（比猜 DOM 可靠得多）
# --------------------------------------------------------------------------
# 为什么改成这样：豆包前端是 React，class 名是构建时生成的哈希，
# 每次发版都变，靠 class 猜根本不稳。但它加载时**一定会调用户信息接口**，
# 那里的昵称/头像是最准的。
DOUBAO_USER_API_HINTS = [
    "user_info", "userinfo", "user/profile", "profile", "account",
    "self_info", "get_user", "user/detail", "passport", "member",
    "space", "user",
]
# JSON 里这些字段名装的就是昵称
DOUBAO_NICK_JSON_KEYS = [
    "nickname", "nick_name", "nickName", "user_name", "userName",
    "display_name", "displayName", "screen_name", "screenName", "name",
]
# 这些字段名装的是头像
DOUBAO_AVATAR_JSON_KEYS = [
    "avatar_url", "avatarUrl", "avatar", "head_url", "headUrl",
    "head_img", "headImg", "avatar_thumb", "avatarThumb", "portrait",
]
# 昵称绝不可能是这些（接口里别的字段会误命中 name）
DOUBAO_NICK_JSON_BLOCK = [
    "doubao", "\u8c46\u5305", "volc", "bytedance", "\u5b57\u8282",
    "http", "null", "undefined", "guest", "visitor", "anonymous",
]

DOUBAO_NICKNAME_BLACKLIST = [
    "新对话", "新建对话", "下载", "客户端", "登录", "注册", "帮助", "反馈",
    "设置", "更多", "历史", "搜索", "发现", "AI", "写作", "图像", "视频",
    "翻译", "编程", "学习", "插件", "升级", "会员", "订阅", "分享", "邀请",
    "首页", "全部", "我的", "对话", "智能体", "语音", "发送", "停止",
]
# 找头像用（右上角那个小圆图）
DOUBAO_AVATAR_JS = """
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 16 || r.height < 16) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden'
           && parseFloat(s.opacity || '1') > 0.3;
  };
  // 候选：右上角的**小方图**（头像一般是方的且接近正方形）
  const out = [];
  document.querySelectorAll('img').forEach((el) => {
    if (!vis(el)) return;
    const r = el.getBoundingClientRect();
    if (r.top > window.innerHeight * 0.25) return;      // 要在页面顶部
    if (r.left < window.innerWidth * 0.55) return;      // 要在右侧
    if (r.width < 20 || r.width > 90) return;           // 头像不会太大
    const ratio = r.width / Math.max(1, r.height);
    if (ratio < 0.7 || ratio > 1.4) return;             // 接近正方形
    if (!el.src || !el.src.startsWith('http')) return;
    out.push({src: el.src, x: Math.round(r.x), y: Math.round(r.y),
              w: Math.round(r.width), h: Math.round(r.height),
              right: Math.round(r.right), bottom: Math.round(r.bottom)});
  });
  out.sort((a, b) => (b.right - a.right) || (a.y - b.y));
  return out.length ? out[0] : null;
}
"""
# 找"紧挨着头像"的昵称：头像左边/下边的短文字，且不在黑名单里
DOUBAO_NICKNAME_NEAR_AVATAR_JS = """
(args) => {
  const [av, blacklist] = args;
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden'
           && parseFloat(s.opacity || '1') > 0.3;
  };
  const bad = (t) => blacklist.some((b) => t.indexOf(b) >= 0);
  const out = [];
  document.querySelectorAll('span, div, p, a').forEach((el) => {
    if (!vis(el)) return;
    // 只要"叶子"（里面没别的元素），免得抓到一大块容器
    if (el.querySelector('span, div, p, a, button, img')) return;
    const t = (el.innerText || '').trim();
    if (!t || t.length < 2 || t.length > 24) return;
    if (/[\n\r]/.test(t)) return;
    if (bad(t)) return;
    const r = el.getBoundingClientRect();
    // 跟头像的距离：横向贴近（头像左边）或纵向贴近（头像下方）
    const dx = av.x - r.right;          // >0 表示在头像左边
    const dy = r.y - av.bottom;         // >0 表示在头像下方
    const nearLeft = dx >= -8 && dx <= 160
                     && Math.abs((r.y + r.height / 2) - (av.y + av.h / 2)) < 24;
    const nearBelow = dy >= -8 && dy <= 60 && Math.abs(r.x - av.x) < 120;
    if (!nearLeft && !nearBelow) return;
    const score = (nearLeft ? 100 : 50) - Math.min(Math.abs(dx), 160) / 16;
    out.push({text: t, score: score,
              x: Math.round(r.x), y: Math.round(r.y)});
  });
  out.sort((a, b) => b.score - a.score);
  return out.slice(0, 5);
}
"""

DOUBAO_NICKNAME_SELECTORS = [
    '[class*="user-name"]', '[class*="userName"]', '[class*="nickname"]',
    '[class*="nickName"]', '[class*="user_info"] [class*="name"]',
    '[class*="userInfo"] [class*="name"]', '[class*="account"] [class*="name"]',
    '[class*="avatar"] + span', '[class*="avatar"] + div',
    '[class*="profile"] [class*="name"]', 'header [class*="name"]',
]
DOUBAO_AVATAR_SELECTORS = [
    # 豆包是 React，class 名是哈希（每次发版都变），能用属性就别用 class
    '[data-testid*="avatar" i] img',
    '[data-testid*="user" i] img',
    'img[alt*="\u5934\u50cf"]',
    'img[alt*="avatar" i]',
    '[aria-label*="\u5934\u50cf"] img',
    '[aria-label*="\u4e2a\u4eba"] img',
    '[aria-label*="\u8d26\u53f7"] img',
    'aside img[src^="http"]',
    'nav img[src^="http"]',
    '[class*="sidebar" i] img[src^="http"]',
    '[class*="sider" i] img[src^="http"]',
    '[class*="avatar" i] img',
    'img[class*="avatar" i]',
    'header img[src^="http"]',
    '[class*="user" i] img[src^="http"]',
    '[class*="profile" i] img[src^="http"]',
    '[class*="user"] img[src^="http"]', 'header img[src^="http"]',
    '[class*="profile"] img', 'img[src*="avatar"]',
]
# 进豆包后可能先弹一个弹窗（活动/引导），要先点右上角的 × 关掉，
# 否则那个「登录」按钮可能被挡住点不到。
DOUBAO_POPUP_CLOSE_SELECTORS = [
    '[class*="modal"] [class*="close"]',
    '[class*="dialog"] [class*="close"]',
    '[class*="popup"] [class*="close"]',
    '[class*="guide"] [class*="close"]',
    '[class*="mask"] + [class*="close"]',
    '[aria-label*="关闭"]',
    '[aria-label*="close"]',
    'button:has-text("×")',
    'div[role="button"]:has-text("×")',
    'text=×',
    '[class*="close-icon"]',
    '[class*="closeIcon"]',
]

# 豆包页左上角的「扫码登录」入口：进页面后要先点它，才会弹二维码
DOUBAO_SCAN_LOGIN_SELECTORS = [
    'text=扫码登录',
    'button:has-text("扫码登录")',
    'div[role="button"]:has-text("扫码登录")',
    '[class*="scan-login"]',
    '[class*="scanLogin"]',
    'text=登录/注册',
    'button:has-text("登录")',
    'text=立即登录',
    'text=登录',
]
# 豆包登录单独给更长的等待（要扫码 + 可能还要在手机上确认）
DOUBAO_LOGIN_TIMEOUT = int(os.getenv("DOUYIN_DOUBAO_LOGIN_TIMEOUT", "600"))

# ★ 发布号登录态失效时，给用户多少秒重新扫码（用户要求：1 分钟）
PUBLISH_LOGIN_WAIT = float(os.getenv("PUBLISH_LOGIN_WAIT", "60"))
# 「还没登录」的正面证据：页面上还挂着登录入口
DOUBAO_NOT_LOGGED_MARKERS = [
    'text=扫码登录',
    'text=登录/注册',
    'text=立即登录',
    'text=手机号登录',
    'text=验证码登录',
    'text=登录后可',
    'button:has-text("登录")',
    'div[role="button"]:has-text("登录")',
]
# 「已经登录」的正面证据：有头像/昵称/历史对话这些登录后才有的东西
DOUBAO_LOGGED_IN_STRONG = [
    '[class*="avatar"] img',
    'img[class*="avatar"]',
    'text=新对话',
    'text=新建对话',
    'text=历史对话',
    '[class*="conversation-list"]',
    '[class*="chat-history"]',
    '[class*="user-info"]',
]

# 聊天输入框（豆包是 contenteditable 的富文本框）
DOUBAO_INPUT_SELECTORS = [
    'div[contenteditable="true"]',
    'textarea[placeholder]',
    'textarea',
    '[class*="chat-input"] [contenteditable="true"]',
    '[class*="input"] textarea',
]
# 发送按钮
DOUBAO_SEND_SELECTORS = [
    'button[class*="send"]',
    '[class*="send-btn"]',
    'button:has-text("发送")',
    '[aria-label*="发送"]',
]
# 「视频生成」技能/入口
DOUBAO_VIDEO_ENTRY_SELECTORS = [
    'text=视频生成',
    'button:has-text("视频生成")',
    '[class*="video-generat"]',
    'text=AI 视频',
    'text=生成视频',
]
# 「视频生成」按钮：在聊天输入区，点了它才会走视频生成流程（关键一步）
DOUBAO_VIDEO_MODE_SELECTORS = [
    'button:has-text("视频生成")',
    'div[role="button"]:has-text("视频生成")',
    '[class*="video-generate"]',
    '[class*="videoGenerate"]',
    '[class*="video-generat"]',
    'text=视频生成',
    'button:has-text("生成视频")',
    'text=生成视频',
]
# 点了之后豆包会问「是否确认生成」，必须回复确认才会真的开始
DOUBAO_CONFIRM_MARKERS = [
    'text=是否确认',
    'text=确认生成',
    'text=确定要生成',
    'text=是否继续',
    'text=将消耗',
    'text=消耗一次',
    'text=确认后开始',
    'text=确认后我再开始',
    'text=确认后再开始',
]
DOUBAO_CONFIRM_SELECTORS = [
    'button:has-text("确认生成")',
    'button:has-text("确认")',
    'button:has-text("确定")',
    'button:has-text("继续生成")',
    'button:has-text("开始生成")',
    'div[role="button"]:has-text("确认")',
    '[class*="confirm"] button',
    'text=确认生成',
]
# 发完提示词后先等几秒，再在对话框里发「确认」
# 人工过完验证码之后，如果豆包 1 分钟还没开始回应，就**重新发一遍**
# 图片和提示词（用户反馈：验证框人工解决后会出现"消息没发出去"的情况）
# 一键运行（选品 → 截图 → 豆包生成 → 发布）的默认提示词
ONECLICK_DOUBAO_PROMPT = "展示商品细节，自然微动作，10秒，竖版 9:16"
DOUBAO_RESEND_AFTER = 60.0
DOUBAO_RESEND_MAX = 3          # 最多重发几次
DOUBAO_CONFIRM_WAIT = 20      # 用户要求：至少等 20 秒再判断要不要发确认
# 发完「确认」后再等几秒，让豆包开始干活
DOUBAO_CONFIRM_SETTLE = 5
# 兜底：等确认按钮最多等多久（没有就靠直接发「确认」）
DOUBAO_CONFIRM_TIMEOUT = 40

# 对话框**左边**的「＋」按钮
DOUBAO_PLUS_BUTTON_SELECTORS = [
    '[class*="upload"] button',
    'button[class*="plus"]',
    '[class*="add-btn"]',
    '[class*="addBtn"]',
    '[aria-label*="上传"]',
    '[aria-label*="添加"]',
    'button:has-text("+")',
    'div[role="button"]:has-text("+")',
]
# 点了「＋」之后菜单里的「上传图片 / 图片」
DOUBAO_PLUS_MENU_IMAGE_SELECTORS = [
    'text=上传图片',
    'text=上传图片/文件',
    'text=图片',
    'text=上传文件',
    'li:has-text("图片")',
    'div[role="option"]:has-text("图片")',
]
# 出现这些 = 豆包要人机验证，必须让人来点
DOUBAO_CAPTCHA_MARKERS = [
    'text=请完成验证',
    'text=安全验证',
    'text=拖动滑块',
    'text=请拖动',
    'text=点击完成验证',
    'text=验证码',
    'text=人机验证',
    '[class*="captcha"]',
    '[class*="slider-verify"]',
    '[class*="verify-slider"]',
    '[id*="captcha"]',
]
# 出现验证码后最多等人工处理多久
DOUBAO_CAPTCHA_TIMEOUT = 300
# 右侧预览面板**右上角那个蓝色下载按钮** —— 它是找「...」的参照物。
# 用户截图确认：面板右上角是 [ 三个点 ] [ 蓝色下载 ]，三个点就在下载**左边**。
DOUBAO_DOWNLOAD_BTN_SELECTORS = [
    'button:has-text("下载")',
    '[class*="download"]',
    'div[role="button"]:has-text("下载")',
    'a:has-text("下载")',
    '[aria-label*="下载"]',
]
# 视频（聊天里的缩略图 + 右侧面板里放大的那个）都算
DOUBAO_VIDEO_BOX_SELECTORS = [
    'video',
    '[class*="video"] video',
    '[class*="video-card"]',
    '[class*="videoCard"]',
    'img[src*="video"]',
    '[class*="player"]',
]
# 右侧面板出现的标志（出现了才说明"点视频"成功了）
DOUBAO_SIDE_PANEL_MARKERS = [
    "创建画布", "AI 生成水印设置", "下载", "保存",
]
# 生成完之后，每隔多久去"点一下视频"试着打开右边栏（用户建议 5 分钟；
# 但我们要尽早发现，所以默认 45 秒试一次，试到打开为止）
DOUBAO_TAP_VIDEO_EVERY = float(os.getenv("DOUBAO_TAP_EVERY", "45"))
# 用户要求：生成过程中定时点一下那个视频的位置，
# 把右边的视频面板弹出来 —— 不然软件看不到视频
# （用户反馈：得他自己把鼠标移上去才监测得到）。默认 300 秒（5 分钟）点一次。
DOUBAO_TAP_PERIOD = float(os.getenv("DOUBAO_TAP_PERIOD", "300"))


# 上传图片的入口 / 隐藏的 file input
DOUBAO_UPLOAD_BUTTON_SELECTORS = [
    'button[class*="upload"]',
    '[class*="upload"]',
    '[aria-label*="上传"]',
    'input[type="file"] + *',
    'text=上传',
    'text=添加图片',
]
DOUBAO_FILE_INPUT_SELECTORS = [
    'input[type="file"][accept*="image"]',
    'input[type="file"]',
]
# 生成中 / 已完成
DOUBAO_GENERATING_MARKERS = [
    'text=预计等待',
    'text=生成好后',
    'text=正在生成',
    'text=生成中',
    'text=请稍候',
    'text=排队中',
    'text=正在努力',
    'text=视频生成参数确认',
    'text=确认后我再开始生成',
    '[class*="generating"]',
    '[class*="loading"]',
    '[class*="progress"]',
]
# 「视频已经生成好了」的正面证据（豆包的原话是"你的视频生成好了。"）
DOUBAO_DONE_MARKERS = [
    'text=你的视频生成好了',
    'text=视频生成好了',
    'text=视频已生成',
    'text=生成完成',
    'text=已完成生成',
]
# 聊天里的视频卡片（生成好之后出现，需要点开才能拿到视频）
DOUBAO_VIDEO_CARD_SELECTORS = [
    '[class*="video-card"]',
    '[class*="videoCard"]',
    '[class*="video-card-container"]',
    '[class*="message"] video',
    '[class*="msg"] video',
    '[class*="video-wrap"]',
    'video',
]
DOUBAO_RESULT_VIDEO_SELECTORS = [
    'video[src]',
    'video source[src]',
    '[class*="video"] video',
    '[class*="video-card"] video',
]
# 注意：**绝对不能用 text=下载 这种宽泛写法** —— 豆包页面右上角有
# 「下载电脑版」，会被匹配到，结果下回来的是豆包客户端安装包（7MB 的 .exe）。
# 这里只保留明确指向"保存这段视频"的写法。
DOUBAO_DOWNLOAD_SELECTORS = [
    # ⚠ 这些按钮**只有鼠标悬停在视频上才会出现**，所以点之前必须先 hover。
    # 文字确实就是「下载」（用户截图确认），不能因为怕误匹配就把它去掉 ——
    # 改成在代码里**限定在视频卡片附近**找，这样就不会匹配到右上角的「下载电脑版」。
    'button:has-text("下载")',
    '[role="button"]:has-text("下载")',
    'div:has-text("下载")',
    'text=下载',
    'button:has-text("保存视频")',
    'text=保存视频',
    'button:has-text("下载视频")',
    'text=下载视频',
    '[aria-label*="下载"]',
    '[title*="下载"]',
    '[class*="download"]',
    '[class*="video-download"]',
]
# 这些字样出现就说明是"下载客户端/App"，绝不能点
DOUBAO_DOWNLOAD_AVOID = [
    "下载电脑版", "下载客户端", "下载App", "下载 APP", "电脑版", "客户端",
    "下载手机版", "获取客户端",
    # 用户日志里出现过点了「下载豆包工作」（那是广告按钮，下回来一个是 exe/安装包）：
    "豆包工作", "下载豆包", "桌面版", "立即下载", "安装", "插件", "扩展",
    # 面板里的「保存」是**保存水印设置**，不是下载视频，也别当下载按钮点
    "保存设置",
]
# 豆包生成的视频默认带「豆包AI生成」水印。这里尝试在生成前把
# "AI 生成内容标识 / 添加水印" 这类开关关掉（豆包设置里的项名可能变，
# 所以给的是候选列表；关不掉也不影响生成，只是视频上会有水印）。
DOUBAO_WATERMARK_OFF = True
DOUBAO_SETTINGS_SELECTORS = [
    '[class*="setting"]',
    '[aria-label*="设置"]',
    'text=设置',
    '[class*="avatar"]',
    '[class*="Avatar"]',
]
# ✅ 用户实测的真实路径（电脑端 / 网页版才有这个开关）：
#     生成好视频 → 点视频卡片**右上角的「…」**（在保存按钮**左边**）
#     → 选「AI 生成水印设置」→ 关掉，视频上就没有「AI 生成」小字了。
# ✅ 用户截图确认的**准确步骤**（网页版）：
#   ① 生成好的视频**点一下** → 右边弹出预览面板
#   ② 点面板**右上角的「...」**
#   ③ 菜单里选「AI 生成水印设置」
#   ④ 弹窗里把「去除"AI 生成"水印」开关**打开**（注意：目标是"打开"，
#      因为这个开关叫"去除水印"，打开才是去掉水印）
#   ⑤ 点蓝色「保存」
#   ⑥ 然后再保存/下载视频
DOUBAO_WATERMARK_MENU_TEXT = "AI 生成水印设置"
DOUBAO_WATERMARK_MODAL_MARKERS = [
    "AI 生成水印设置",
    "去除",
    "水印设置",
    "显式标识",
]
# 弹窗里那一行的文字（要打开的是它右边的开关）
DOUBAO_WATERMARK_ROW_TEXTS = [
    '去除"AI 生成"水印',
    "去除“AI 生成”水印",
    "去除AI生成水印",
    "去除 AI 生成 水印",
    "去除",
]
DOUBAO_WATERMARK_SAVE_SELECTORS = [
    'button:has-text("保存")',
    'button:has-text("确 定")',
    'button:has-text("确定")',
    '[class*="primary"]:has-text("保存")',
    'div[role="button"]:has-text("保存")',
]
# 预览面板：点了视频之后右边出现的那块
DOUBAO_PREVIEW_PANEL_SELECTORS = [
    '[class*="preview"]',
    '[class*="Preview"]',
    '[class*="side-panel"]',
    '[class*="detail"]',
    '[class*="canvas"]',
]
DOUBAO_MORE_BUTTON_SELECTORS = [
    '[aria-label*="更多"]',
    '[title*="更多"]',
    'button:has-text("…")',
    'div:has-text("…")',
    'text=…',
    'text=...',
    '[class*="more"]',
    '[class*="More"]',
    '[class*="ellipsis"]',
]
# 菜单里那一项
DOUBAO_WATERMARK_MENU_TEXT = "AI 生成水印设置"
DOUBAO_WATERMARK_MENU_SELECTORS = [
    'text=AI 生成水印设置',
    'text=AI生成水印设置',
    'text=水印设置',
    'li:has-text("水印")',
    '[role="menuitem"]:has-text("水印")',
]
# 弹窗里那个开关（关掉它）
DOUBAO_WATERMARK_SWITCH_SELECTORS = [
    '[role="switch"]',
    '[class*="switch"]',
    '[class*="Switch"]',
    'input[type="checkbox"]',
]
# 关完之后点确定/保存
DOUBAO_WATERMARK_CONFIRM_SELECTORS = [
    'button:has-text("确定")',
    'button:has-text("确认")',
    'button:has-text("保存")',
    'button:has-text("完成")',
    '[class*="confirm"]:has-text("确定")',
]
# 兼容旧名字
DOUBAO_WATERMARK_TOGGLE_TEXTS = [
    "AI生成内容标识", "AI 生成内容标识", "添加水印", "生成水印", "AI 生成水印设置",
]
# 豆包生成视频通常要等挺久
DOUBAO_GEN_TIMEOUT = 1500
DOUBAO_GEN_POLL = float(os.getenv("DOUBAO_GEN_POLL", "1"))
# 用户要求"再快一点"：2 秒 -> 1 秒。检测本身很轻
# （先读 <video>，再看网络截获），1 秒一轮不会拖慢页面。
# 用户反馈"视频生成好几分钟才检测到" —— 原来是每 8 秒才看一次，
# 改 2 秒看一次（检测本身很轻：先看网络截获，再 hover，再扫 DOM）。

# --------------------------------------------------------------------------
# 抖音电商百应（buyin.jinritemai.com）—— 选品 / 提取商品图
# --------------------------------------------------------------------------
# ⚠ 这个深链**会失效**（用户遇到过"链接失效啦，检查地址或再点一次试试"），
# 所以只当第一选择，失效就退回下面的地址，再靠点顶部「选品」导航进去。
# ✅ 用户给的真实选品广场地址。
# 之前多写了一段 /merch-picking-hall，导致页面显示"链接失效啦"（404）。
# 后面那一串 ?btm_... 只是埋点参数，不带也能打开，所以去掉。
BUYIN_HOME = "https://buyin.jinritemai.com/dashboard/merch-picking-library"
# 兜底入口：先进百应首页/工作台，再点导航
BUYIN_HOME_FALLBACKS = [
    "https://buyin.jinritemai.com/dashboard/merch-picking-library?btm_ppre=a0.b0.c0.d0",
    "https://buyin.jinritemai.com/dashboard",
    "https://buyin.jinritemai.com/",
]
# 页面上出现这些字样 = 这个地址失效了，要换入口
BUYIN_INVALID_PAGE_MARKERS = [
    'text=链接失效',
    'text=检查地址',
    'text=再点一次试试',
    'text=页面不存在',
]
# 顶部导航里的「选品」（点它进选品广场）
BUYIN_NAV_PICKING_SELECTORS = [
    'text=选品',
    'a:has-text("选品")',
    'li:has-text("选品")',
    'div[role="menuitem"]:has-text("选品")',
    '[class*="menu"] :text("选品")',
    '[class*="nav"] :text("选品")',
]
# 进入了选品广场的正面证据
BUYIN_HALL_MARKERS = [
    'text=选品广场',
    'text=为你推荐以下商品',
    'text=为你找到以下商品',
]
BUYIN_LOGIN_URL_HINTS = ["login", "passport", "sso", "signin"]

# 百应（达人工作台）登录页 —— 就是「登录 → 达人工作台」之后落到的那一页
BUYIN_LOGIN_URL = "https://buyin.jinritemai.com/mpa/account/login?type=24"
BUYIN_LOGIN_URL_FORCE = "https://buyin.jinritemai.com/mpa/account/login?log_out=1&type=24"
# 按顺序尝试，谁先到百应登录页就用谁
BUYIN_LOGIN_ENTRY_URLS = [
    BUYIN_LOGIN_URL,
    BUYIN_LOGIN_URL_FORCE,
    "https://buyin.jinritemai.com/",
]
# 落到这些域说明走错页面了（比如跑到了抖音创作者中心，那是发布号用的）
BUYIN_WRONG_PAGE_HINTS = ["creator.douyin.com", "creator-micro", "creator.douyin"]

# 抖音电商首页（注意是 douyinec.com）
DOUDIAN_HOME = "https://www.douyinec.com/"
DOUDIAN_LOGIN_BUTTON_SELECTORS = [
    'button:has-text("登录")',
    'a:has-text("登录")',
    '[class*="login"] button',
    '[class*="login-btn"]',
    'text=登录',
]
DOUDIAN_TALENT_ENTRY_SELECTORS = [
    'text=达人工作台',
    'a:has-text("达人工作台")',
    'li:has-text("达人工作台")',
    '[class*="talent"]',
]
# 百应首页/工作台（用来判断是否已登录）
BUYIN_DASHBOARD = "https://buyin.jinritemai.com/dashboard"
BUYIN_LOGIN_PAGE_MARKERS = [
    'text=欢迎来到百应',
    'text=轻松带货赚佣金',
    'text=扫码登录',
    'text=验证码登录',
    'text=抖音手机号登录',
    '[class*="qrcode"]',
    '[class*="qr-code"]',
]
# 只有百应登录页才有的强特征（用来跟抖音创作者中心的登录页区分开）
BUYIN_LOGIN_STRONG_MARKERS = [
    'text=欢迎来到百应',
    'text=轻松带货赚佣金',
    'text=抖音电商·百应',
]
BUYIN_LOGGED_IN_MARKERS = [
    'text=选品广场',
    'text=选品中心',
    'text=我的橱窗',
    'text=达人工作台',
    'text=合作管理',
    'text=选品车',
    'text=带货设置',
]
# 百应上抓昵称/头像（截图里右上角就是昵称 + 头像）
BUYIN_NICKNAME_SELECTORS = [
    '[class*="user-name"]',
    '[class*="userName"]',
    '[class*="nickname"]',
    '[class*="nickName"]',
    '[class*="avatar"] + span',
    'header [class*="name"]',
    '[class*="account"] [class*="name"]',
]
BUYIN_AVATAR_SELECTORS = [
    '[class*="avatar"] img',
    'img[class*="avatar"]',
    'header img[src^="http"]',
]

BUYIN_SEARCH_BUTTON_SELECTORS = [
    'button:has-text("搜索")',
    'button:has-text("搜 索")',
    'div[role="button"]:has-text("搜索")',
    'span:has-text("搜索")',
    '[class*="search-btn"]',
    '[class*="searchBtn"]',
    '[class*="search"] button',
    '[class*="search"] [class*="btn"]',
]
# 搜索框的 placeholder 其实是「超600位达人正在搜：xxx」，**不含"搜索"两个字**，
# 所以要多给几种匹配方式（用户反馈过输入没生效）
BUYIN_SEARCH_INPUT_SELECTORS = [
    # 用户截图确认：选品广场最上方那个搜索框的 placeholder 是
    # 「猜你想搜: 女童冲锋衣」这种形式，必须按它匹配 ——
    # 之前没这条，导致「搜索框找不到 / 搜了没反应」。
    'input[placeholder*="猜你想搜"]',
    'input[placeholder*="想搜"]',
    'input[placeholder*="搜索商品"]',
    'input[placeholder*="搜商品"]',
    '[class*="search"] input[type="text"]',
    '[class*="Search"] input',
    'input[placeholder*="达人正在搜"]',
    'input[placeholder*="正在搜"]',
    'input[placeholder*="搜索"]',
    'input[placeholder*="商品"]',
    'input[placeholder*="请输入"]',
    '.auxo-input input',
    'input[type="text"]',
]
# 搜索结果区域的正面证据
# 网络/加载出问题时的页面特征。用户反馈过"选品会因为网络导致无法加载"，
# 有这些字就说明是网络问题，不是"这个词太窄"，提示要分开说。
BUYIN_NET_ERROR_MARKERS = [
    'text=网络异常',
    'text=网络错误',
    'text=加载失败',
    'text=请求失败',
    'text=服务器开小差了',
    'text=请检查网络',
    'text=重新加载',
    'text=点击重试',
    'text=页面不见了',
    'text=系统繁忙',
]
# 进选品广场失败时重试几次（网络抖一下很正常）
BUYIN_GOTO_RETRIES = 3
BUYIN_GOTO_GAP = 2.5
# --------------------------------------------------------------------------
# 类目筛选：**搜索超时时的退路**
# --------------------------------------------------------------------------
# 用户描述的操作步骤（配截图）：
#   搜索超时 -> 不要关任务 -> 点一级类目「服饰内衣」
#   -> 在弹出的选项里选「服装」
#   -> 用关键词跟「服装」右边那些选项（儿童配饰/内衣裤袜/功能性运动服/
#      奢品服饰/女装…）比对，选最像的 -> 点它 -> 抓下面的商品
#
# ⚠ 三级选项**优先从页面上实时读**（比我写死一份列表抗改版），
#   下面这份只是"读不到时的兜底"。

# 一级类目行（截图里那一排）—— 用来给关键词挑一个一级类目
BUYIN_TOP_CATEGORIES = [
    "全部", "智能家居", "服饰内衣", "生鲜", "3C数码家电", "食品饮料",
    "个护家清", "鞋靴箱包", "珠宝文玩", "运动户外", "美妆", "钟表配饰",
    "母婴宠物", "图书教育", "家用电器", "汽车用品", "本地生活",
]

# 二级类目兜底（读不到时用）
BUYIN_MID_CATEGORIES = ["不限", "服装", "鞋", "箱包", "内衣", "配饰"]

# 三级类目兜底（截图里看到的那几个 + 常见的）
BUYIN_LEAF_CATEGORIES = [
    "不限", "女装", "男装", "童装", "儿童配饰", "内衣裤袜",
    "功能性运动服", "奢品服饰", "家居服", "汉服", "中老年服装", "大码服装",
]

# 关键词 -> 类目 的同义词表。用来算"哪个选项跟你给的关键词最像"。
# 左边是页面上的类目名，右边是可能出现在关键词里的词。
BUYIN_CATEGORY_SYNONYMS = {
    "女装": ["女装", "女士", "女", "women", "woman", "lady", "连衣裙", "裙子",
             "半身裙", "上衣", "衬衫", "衬衣", "毛衣", "针织", "外套", "风衣",
             "大衣", "羽绒", "棉服", "卫衣", "t恤", "T恤", "打底", "吊带",
             "西装", "小西装", "阔腿裤", "牛仔裤", "休闲裤", "裤子", "套装",
             "秋装", "春装", "夏装", "冬装", "新中式", "旗袍", "背心", "马甲"],
    "男装": ["男装", "男士", "男", "men", "man", "夹克", "polo", "POLO",
             "商务", "爸爸装", "爷爷装"],
    "童装": ["童装", "儿童", "宝宝", "婴儿", "幼儿", "小孩", "女童", "男童",
             "亲子", "学生", "中大童", "幼童"],
    "儿童配饰": ["儿童配饰", "童帽", "童鞋", "儿童帽子", "儿童围巾", "儿童手套"],
    "内衣裤袜": ["内衣", "文胸", "胸罩", "内裤", "袜子", "袜", "保暖内衣",
                 "睡衣", "家居内衣", "打底裤", "丝袜"],
    "功能性运动服": ["运动", "健身", "瑜伽", "跑步", "速干", "冲锋衣", "户外",
                     "球服", "运动服", "泳衣", "滑雪"],
    "奢品服饰": ["奢品", "大牌", "轻奢", "高端", "名牌", "奢侈品", "设计师"],
    "家居服": ["家居服", "居家", "睡袍", "浴袍"],
    "汉服": ["汉服", "古装", "马面裙", "襦裙"],
    "中老年服装": ["中老年", "老年", "妈妈装", "奶奶装", "奶奶", "妈妈"],
    "大码服装": ["大码", "加大", "胖mm", "胖MM", "宽松大码"],
    "鞋靴箱包": ["鞋", "靴", "包", "箱包", "皮鞋", "运动鞋", "靴子", "背包"],
    "美妆": ["美妆", "化妆品", "口红", "面膜", "护肤", "精华", "眼影", "粉底"],
    "个护家清": ["个护", "洗发", "沐浴", "牙膏", "纸巾", "家清", "洗衣"],
    "食品饮料": ["食品", "零食", "饮料", "茶", "咖啡", "水果", "生鲜", "米", "油"],
    "智能家居": ["智能家居", "家电", "扫地机", "空气炸锅", "电饭煲"],
    "母婴宠物": ["母婴", "宠物", "猫", "狗", "猫粮", "狗粮", "尿不湿", "奶粉"],
}

# 类目筛选相关
# ★ 顺序：先走「类目筛选」，还是先用搜索框？
#   用户实测反馈：搜索框那条路经常"跑通了但一个卡片都没有"（页面停在选品广场），
#   而类目筛选那条路稳定得多。所以默认**先走类目**，搜索框当备用。
BUYIN_CATEGORY_FIRST = os.getenv("DOUYIN_CATEGORY_FIRST", "1") != "0"

BUYIN_CATEGORY_WAIT = 12.0        # 等类目面板出来的秒数
BUYIN_CATEGORY_RETRY = 2          # 类目路径失败重试次数
# 类目行 / 弹出面板的选择器
BUYIN_CATEGORY_ROW_SELECTORS = [
    '[class*="category"]', '[class*="cate-"]', '[class*="filter"]',
    '[class*="screen"]', '[class*="condition"]',
]
BUYIN_CATEGORY_POPUP_SELECTORS = [
    '[class*="popup"]', '[class*="popover"]', '[class*="dropdown"]',
    '[class*="panel"]', '[class*="menu"]', '[class*="cascader"]',
    '[class*="option-list"]',
]


BUYIN_RESULT_MARKERS = [
    'text=为你找到以下商品',
    'text=为你推荐以下商品',
    'text=已筛选',
]
# 「搜索商品」入口按钮（页面上那个红色的），点开后才出现搜索框
BUYIN_SEARCH_ENTRY_SELECTORS = [
    'button:has-text("搜索商品")',
    'text=搜索商品',
    'a:has-text("搜索商品")',
    '[class*="search-goods"]',
    '[class*="searchGoods"]',
]
# 搜索输入框出现的位置（点开「搜索商品」之后的弹窗里）
BUYIN_SEARCH_PANEL_INPUT_SELECTORS = [
    '[class*="modal"] input[placeholder*="搜索"]',
    '[class*="dialog"] input[placeholder*="搜索"]',
    '[class*="popover"] input',
    '[role="dialog"] input',
    '[class*="modal"] input',
    '[class*="dialog"] input',
]
# 选品广场的排序控件：按「销量」排（要取最火的商品）
# 选品排序方式（用户要求：可以选按什么排，都不勾就是随机抓）
# value -> 页面上要点的那个词
BUYIN_SORT_OPTIONS = {
    "sales": "销量",
    "commission": "佣金率",
    "price": "售价",
    "creators": "月带货达人数",
}
BUYIN_SORT_SALES_SELECTORS = [
    'text=销量',
    'div:has-text("销量")',
    '[class*="sort"]:has-text("销量")',
    '[class*="order"]:has-text("销量")',
]
# 这一行排序里的其他项（用来确认「销量」旁边就是排序栏，避免误点商品卡片里的"月销"）
BUYIN_SORT_ROW_HINTS = ["佣金率", "售价", "月带货达人数", "销量"]
# 销量那一列的销量文本（商品卡片里）
BUYIN_SALES_TEXT_SELECTORS = [
    '[class*="sales"]',
    '[class*="sold"]',
    '[class*="sale-count"]',
]

BUYIN_PRODUCT_CARD_SELECTORS = [
    '[class*="product-card"]',
    '[class*="goods-card"]',
    '[class*="commodity-card"]',
    'a[href*="merch-promoting"]',
    'a[href*="commodity_id"]',
]
BUYIN_PRODUCT_TITLE_SELECTORS = [
    'h1',
    '[class*="title"] h1',
    '[class*="goods-title"]',
    '[class*="product-title"]',
    '[class*="commodity-title"]',
]
BUYIN_PRODUCT_IMAGE_SELECTORS = [
    '[class*="gallery"] img',
    '[class*="carousel"] img',
    '[class*="swiper"] img',
    '[class*="slider"] img',
    '[class*="main-image"] img',
    '[class*="mainImage"] img',
    '[class*="product"] img',
    '[class*="goods"] img',
    '[class*="commodity"] img',
    '[class*="detail"] img',
    '[class*="thumb"] img',
    'img[src*="ecombdimg"]',
    'img[src*="douyinpic"]',
    'img[src*="jinritemai"]',
    'img[src*="byteimg"]',
]

# 这些关键词命中 = 铁定是装饰图，直接丢（横幅/图标/二维码等）
BUYIN_IMAGE_HARD_DECOR = [
    "rank", "ranking", "banner", "coupon", "award", "medal",
    "qrcode", "qr-code", "watermark", "sprite", "arrow",
    "icon_", "_icon", "icons/", "/icon", "logo", "loading", "placeholder",
]
# 这些只是"可能性较低"，只扣分不删除
# （注意别把 shop/store/brand 这类当铁证 —— 商品图的 class 里也常带这些词）
BUYIN_IMAGE_SOFT_DECOR = [
    "store", "shop", "seller", "brand", "default", "mask", "shadow",
    "tab", "btn", "background", "bg_", "bg-", "decoration", "empty", "header",
]
# 兼容旧名字
BUYIN_IMAGE_DECOR_HINTS = BUYIN_IMAGE_HARD_DECOR

# 这些关键词命中的图更可能是商品主图，优先选
BUYIN_IMAGE_PRODUCT_HINTS = [
    "gallery", "carousel", "swiper", "slider", "product", "goods",
    "commodity", "item", "detail", "main", "thumb", "album", "pic", "preview",
]
# 显式的商品图画廊容器（商品详情页左上角那块）
BUYIN_GALLERY_SELECTORS = [
    '[class*="gallery"]', '[class*="swiper"]', '[class*="carousel"]',
    '[class*="slider"]', '[class*="preview"]', '[class*="product-img"]',
    '[class*="goods-img"]', '[class*="main-img"]', '[class*="mainImage"]',
    '[class*="detail-img"]', '[class*="thumb"]',
]
# 商品主图一般是大图且接近方形；横幅/长条/小图标会被这两个门槛滤掉
BUYIN_DEFAULT_TOP = 6          # 默认取销量前几个商品
BUYIN_IMAGE_MIN_SIDE = 300        # 原始像素的短边下限
BUYIN_IMAGE_MAX_RATIO = 2.2       # 长边/短边上限（超过就是横幅）
# 商品主图基本都在页面左上角那块：命中这个区域的图额外加分
BUYIN_MAIN_IMAGE_REGION = (0.60, 0.55)   # (横向占比, 纵向占比)
BUYIN_PRICE_SELECTORS = [
    '[class*="price"]',
    '[class*="Price"]',
]
# 「复制链接 / 分享」按钮（点了会尝试从剪贴板读推广链接）
# 商品页**右上角**有个「复制链接」按钮（用户截图圈出来了），点它就拿到商品链接。
# ⚠ 但**绝不能放「分享」或「点击此获取投放链接」** —— 那些会跳到百应页面
#    （用户反馈过"抓图前又打开了百应"）。所以这里只认"复制链接"四个字。
# 抓完商品后，要不要**逐个点图片去把商品链接拿回来**？
# 拿链接要点开详情（每个约 3~5 秒），商品多的时候会慢，
# 但链接是"一键运行"必需的（没链接就没法截图/发布）。
# 抓完商品后**对每张卡片截图**当商品图（用户要求：「截取商品图片来放在这里」）。
# 比"猜哪张 img 是商品图"可靠 —— 实测经常猜到「双11」「奖杯」这类装饰图。
# 抓完商品后**逐个点开商品**，把【商品图】和【链接】都拿回来（用户要求）。
# 比"截列表卡片"准 —— 卡片上经常是「双11」「奖杯」这类装饰图。
# 每个商品要点开+截图+关闭，约 4~6 秒；嫌慢可以关掉或调小上限。
BUYIN_CAPTURE_PRODUCTS = os.getenv("DOUYIN_CAPTURE_PRODUCTS", "1") != "0"
BUYIN_CAPTURE_MAX = int(os.getenv("DOUYIN_CAPTURE_MAX", "40"))

BUYIN_SHOOT_CARDS = os.getenv("DOUYIN_SHOOT_CARDS", "1") != "0"
BUYIN_SHOOT_CARDS_MAX = int(os.getenv("DOUYIN_SHOOT_CARDS_MAX", "30"))

# 单独补链接那一趟已取消 —— 取图和取链接在同一个循环里做；
# 再补一趟会让每个商品被点开两次（慢一倍，坐标还会失效点到别的商品）。
BUYIN_FILL_LINKS = False
# 一次最多给几个商品补链接（防止几十个商品时卡太久）
BUYIN_FILL_LINKS_MAX = int(os.getenv("DOUYIN_FILL_LINKS_MAX", "20"))
# 等商品详情弹出来的秒数
# 点进商品后**在商品页停留多久**再取图和链接（用户要求：约 10 秒）。
# 用户反馈："点击商品后停留时间太短，几乎一秒，根本复制不到链接、截不到图"。
# 商品页（尤其百应的商品详情）要拉不少数据，图也不是立刻就有的。
BUYIN_PRODUCT_DWELL = float(os.getenv("DOUYIN_PRODUCT_DWELL", "12"))
# 等"商品页真的打开"的最长时间（等不到就不硬等，直接按当前页面处理）
BUYIN_PRODUCT_OPEN_WAIT = float(os.getenv("DOUYIN_PRODUCT_OPEN_WAIT", "20"))
# 商品页打开的标志 —— 用户截图确认：页面**右上角**有个「复制链接」按钮
# （旁边还有个 ID）。它出现就等于商品页出来了。
# ★ 决定性标志：只有**商品决策页**才有「复制链接」这四个字。
# 列表页（选品广场）每个卡片都有「加选品车」，所以光靠它区分不了列表页和详情页
# —— 之前就是因此在**列表页**上就判定"详情已打开"，然后找不到复制链接、
# 又把列表页地址当成了商品链接。
BUYIN_PRODUCT_DECISIVE_MARKER = os.getenv("DOUYIN_DECISIVE_MARKER", "复制链接")

BUYIN_PRODUCT_PAGE_MARKERS = [
    "复制链接", "加选品车", "带货人数", "申请样品", "联系商家", "商品详情",
]

BUYIN_DETAIL_WAIT = 15.0
# 点了复制之后等剪贴板的秒数
BUYIN_CLIPBOARD_WAIT = 3.0

BUYIN_ALLOW_CLICK_COPY = True
BUYIN_COPY_LINK_SELECTORS = [
    'button:has-text("复制链接")',
    'div[role="button"]:has-text("复制链接")',
    '[class*="copy"] :text("复制链接")',
    'text=复制链接',
]

# --------------------------------------------------------------------------
# 发布抖音时挂购物车（商品）
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 购物车（真实位置：发布页「扩展信息 → 添加标签」下拉里选「购物车」）
# --------------------------------------------------------------------------
# 「添加标签」那一行里的下拉框。
#
# ⚠ 注意：**不能只用 [class*="semi-select"] / div[role="combobox"] 这种通用写法** ——
# 发布页上「添加合集」「自主声明」也是同类控件，而且在 DOM 里排在前面，
# 按"第一个可见的"去点就会点到「添加合集」（用户反馈过）。
# 正确做法：先按文字「添加标签」定位到那一行，再在行内找控件（见 douyin._cart_row）。
CART_TAG_LABEL_TEXT = "添加标签"
# 行内下拉控件的候选（只在那一行里找，范围小，通用写法也安全了）
CART_TAG_DROPDOWN_SELECTORS = [
    '[class*="select"]',
    '[role="combobox"]',
    '[class*="Select"]',
    '[class*="picker"]',
]
# 同一行里用来确认"找对行了"的其他标签
CART_TAG_ROW_SIBLINGS = ["关联热点", "添加共创", "添加标签"]

# 「扩展信息」在发布页下半部分，是**滚动到才渲染**的。
# 所以不能一上来就判断"没有购物车"，要先滚过去 + 反复重试等待。
CART_DETECT_TRIES = int(os.getenv("DOUYIN_CART_TRIES", "10"))
CART_DETECT_GAP = float(os.getenv("DOUYIN_CART_GAP", "2.0"))
# 用来把页面滚到这一块（等它渲染出来）
CART_SECTION_TEXT = "扩展信息"
# 下拉里的「购物车」选项
CART_TAG_CART_OPTION_SELECTORS = [
    'div[role="option"]:has-text("购物车")',
    'li:has-text("购物车")',
    '[class*="option"]:has-text("购物车")',
    'text=购物车',
]
# 选完「购物车」后出现的链接输入框
CART_LINK_INPUT_SELECTORS = [
    'input[placeholder*="粘贴商品链接"]',
    'input[placeholder*="商品链接"]',
    'input[placeholder*="粘贴"]',
    'input[placeholder*="链接"]',
]
CART_ADD_LINK_BUTTON_SELECTORS = [
    'button:has-text("添加链接")',
    'text=添加链接',
    '[class*="add-link"]',
    '[class*="addLink"]',
]

# 点「添加链接」后会弹「编辑商品」，里面要求填「商品短标题」（10 字以内，必填）
CART_EDIT_MODAL_MARKERS = [
    'text=编辑商品',
    'text=商品短标题',
    'text=商品原标题',
]
CART_SHORT_TITLE_INPUT_SELECTORS = [
    'input[placeholder*="商品短标题"]',
    'input[placeholder*="短标题"]',
    'input[placeholder*="请输入商品"]',
]
CART_ORIGINAL_TITLE_LABEL = "商品原标题"
CART_FINISH_EDIT_SELECTORS = [
    'button:has-text("完成编辑")',
    'text=完成编辑',
    '[class*="confirm"] button:has-text("完成")',
]
# 短标题最多几个字（抖音限制 10）
CART_SHORT_TITLE_MAX = 10
CART_ENTRY_SELECTORS = [
    'text=添加商品',
    'text=添加购物车',
    'text=购物车',
    '[class*="cart-entry"]',
    '[class*="add-goods"]',
]
CART_INPUT_SELECTORS = [
    'input[placeholder*="商品"]',
    'input[placeholder*="链接"]',
    'input[placeholder*="搜索"]',
    'input[placeholder*="请输入"]',
    '.semi-input',
]
CART_SEARCH_BUTTON_SELECTORS = [
    'button:has-text("搜索")',
    'button:has-text("查询")',
]
CART_PICK_FIRST_SELECTORS = [
    '[class*="goods-item"]',
    '[class*="product-item"]',
    '[class*="search-result"] li',
    '.semi-table-row',
]
CART_CONFIRM_SELECTORS = [
    'button:has-text("确定")',
    'button:has-text("添加")',
    'button:has-text("完成")',
    'button:has-text("确认")',
]
CART_ADDED_MARKERS = [
    'text=已添加',
    'text=已选择',
    'text=删除商品',
    '[class*="cart-goods"]',
    '[class*="goods-tag"]',
    '[class*="selected-goods"]',
    '[class*="added"]',
]
# 页面上出现这些字样 = 这个账号没有带货/添加商品权限
CART_NO_PERMISSION_MARKERS = [
    'text=暂无权限',
    'text=无权限',
    'text=未开通',
    'text=暂未获得',
    'text=没有权限',
    'text=去开通',
    'text=开通带货',
    'text=申请开通',
    'text=暂无可用商品',
    'text=没有可添加的商品',
    'text=请先开通',
]

# --------------------------------------------------------------------------
# 让 AI 看懂视频画面（用来写文案）
# --------------------------------------------------------------------------
# 抽几帧交给视觉模型描述画面 → 描述喂给文案生成器。
# 默认复用你火山方舟的 Key。**模型名要填方舟控制台上真实存在的视觉模型**，
# 填错了不会影响发布，只是退回用素材标签写文案，日志里会说明原因。
VISION_MODEL = os.getenv("DOUYIN_VISION_MODEL", "doubao-1.5-vision-pro-32k")
VISION_FRAMES = 3                 # 抽几帧给模型看
COPY_TITLE_MAX = 15               # 标题最多几个字（用户要求 15 以内，因为还要带标签）
COPY_ANALYZE_VIDEO = True         # 生成文案前默认先分析画面

# --------------------------------------------------------------------------
# 维护者模式
# --------------------------------------------------------------------------
# 只有"主体"（你自己）才看得到并使用「测试版」通道。
# 判定方式（任一命中即为维护者）：
#   * 环境变量 DOUYIN_MAINTAINER=1
#   * 程序目录下有 maintainer.flag（这个文件**不会**打进分发包）
#   * data/maintainer.flag 存在（data 目录从来不进包）
# 朋友拿到的干净安装包里没有这些，所以只会有「稳定版」。
def _detect_maintainer() -> bool:
    import os as _os

    if str(_os.getenv("DOUYIN_MAINTAINER", "")).strip() in ("1", "true", "yes"):
        return True
    for f in (BUNDLE_DIR / "maintainer.flag", DATA_DIR / "maintainer.flag"):
        try:
            if f.is_file():
                return True
        except Exception:
            continue
    return False


IS_MAINTAINER = _detect_maintainer()

# 允许的通道：朋友只有 stable
ALLOWED_CHANNELS = ("stable", "test") if IS_MAINTAINER else ("stable",)

# --------------------------------------------------------------------------
# 数据报表（创作者中心 → 数据中心）
# --------------------------------------------------------------------------
STATS_URL = "https://creator.douyin.com/creator-micro/data/overview"
# 出现这些字样 = 登录失效
STATS_LOGIN_MARKERS = ['text=扫码登录', 'text=手机号登录', 'text=登录后查看']
# 概览页要抓的指标。**这套 DOM 未在真实登录态下验证过**，
# 抓不到会明确报错并让你导诊断包，我再按实际改。
STATS_METRIC_SELECTORS = {
    "播放量": ['text=播放量', '[class*="play"] [class*="num"]', '[class*="playCount"]'],
    "点赞量": ['text=点赞量', '[class*="like"] [class*="num"]', '[class*="likeCount"]'],
    "评论量": ['text=评论量', '[class*="comment"] [class*="num"]'],
    "分享量": ['text=分享量', '[class*="share"] [class*="num"]'],
    "粉丝数": ['text=粉丝数', '[class*="fans"] [class*="num"]', '[class*="follower"]'],
    "新增粉丝": ['text=新增粉丝', 'text=涨粉'],
    "主页访问": ['text=主页访问'],
}

# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 背景音乐（发布页的「作品音乐」区域）
# --------------------------------------------------------------------------
# 发布视频时可以配背景音乐，三种方式：
#   hot    = 用发布页热门里的第一首
#   search = 按关键词搜一首（取第一首）
#   upload = 上传本地音乐文件
# 抖音这套界面的文字大概率是这些，改版了看日志里的探测输出再调。
MUSIC_ENTRY_SELECTORS = [
    'text=添加音乐', 'button:has-text("添加音乐")',
    'text=选择音乐', 'button:has-text("选择音乐")',
    'text=作品音乐', 'text=背景音乐',
    '[class*="music"]',
    '[class*="audio"]',
]
# 音乐面板打开后的标志
MUSIC_PANEL_MARKERS = [
    "推荐音乐", "热门音乐", "我的音乐", "收藏", "搜索音乐", "添加音乐",
]
MUSIC_PANEL_SELECTORS = [
    '[class*="music-panel"]', '[class*="musicPanel"]',
    '[class*="modal"]:has-text("音乐")', '[class*="dialog"]:has-text("音乐")',
    '[role="dialog"]:has-text("音乐")',
]
# 面板里「推荐/热门」那个标签
MUSIC_HOT_TAB_SELECTORS = [
    'text=推荐音乐', 'text=热门音乐', 'text=推荐', 'text=热门',
    '[class*="tab"]:has-text("推荐")',
]
# 搜索框
MUSIC_SEARCH_INPUT_SELECTORS = [
    'input[placeholder*="搜索音乐"]', 'input[placeholder*="搜索歌曲"]',
    'input[placeholder*="搜索"]', 'input[placeholder*="歌名"]',
    '[class*="music"] input[type="text"]',
    '[class*="search"] input',
]
# 列表里每一首（取第一首点「使用」）
MUSIC_ITEM_SELECTORS = [
    '[class*="music-item"]', '[class*="musicItem"]', '[class*="song-item"]',
    '[class*="audio-item"]',
]
MUSIC_USE_BUTTON_SELECTORS = [
    'button:has-text("使用")', 'text=使用', 'button:has-text("添加")',
    'button:has-text("选择")', '[class*="use"]:has-text("使用")',
]
# 上传自己的音乐
MUSIC_UPLOAD_ENTRY_SELECTORS = [
    'text=上传音乐', 'text=本地上传', 'text=上传音频', 'button:has-text("上传")',
    '[class*="upload"]:has-text("音乐")',
]
MUSIC_UPLOAD_INPUT_SELECTORS = [
    'input[type="file"][accept*="audio"]',
    'input[type="file"][accept*="mp3"]',
    'input[type="file"]',
]
# 确认/完成
MUSIC_CONFIRM_SELECTORS = [
    'button:has-text("确定")', 'button:has-text("完成")', 'button:has-text("确认")',
    'button:has-text("保存")',
]
# 已经配上音乐的标志（用来验证到底生效没有）
MUSIC_APPLIED_MARKERS = [
    "已添加", "更换音乐", "替换音乐", "删除音乐", "音乐已添加",
]
MUSIC_WAIT_PANEL = 20.0
MUSIC_WAIT_LIST = 15.0
MUSIC_WAIT_DONE = 15.0
MUSIC_UPLOAD_MAX_MB = 50
MUSIC_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")

# 封面（发布页「设置封面」区域）
# --------------------------------------------------------------------------
# 默认抽几帧做候选（用户要求 5~9）
COVER_DEFAULT_FRAMES = 7
# 竖封面 3:4 与横封面 4:3 的「选择封面」入口
# ⚠ 这套 DOM 还没在真实页面上验证过，所以选择器给得多、并且每一步都会记日志；
#   如果点不上，把日志发我，我按实际情况改。
# ⚠ 用户截图确认：发布页上两个「选择封面」的**左右顺序是反的** ——
#      [选择封面]   [选择封面]
#       横封面4:3     竖封面3:4     ← 左边是横，右边才是竖
# 之前我按"第1个竖、第2个横"来，正好装反了。
COVER_SLOT_ORDER = ("horizontal", "vertical")
# ⚠ 用户反馈封面老是失败，怀疑是"停留时间太短"。
# 所以这里全部改成**轮询等待**（等条件满足，不是睡死固定秒数），并且每个槽位会重试。
COVER_WAIT_MODAL = 25.0        # 点「选择封面」后等编辑器弹出来
COVER_WAIT_CHOOSER = 15.0      # 点「上传封面」后等文件选择框
COVER_WAIT_IMAGE = 30.0        # 选完图后等图片在编辑器里加载好
COVER_WAIT_DONE = 20.0         # 等「完成」可点
COVER_SLOT_RETRIES = 2         # 每个槽位最多试几次
COVER_VERTICAL_LABEL = "竖封面"
COVER_HORIZONTAL_LABEL = "横封面"
COVER_PICK_SELECTORS = [
    # ⚠ 用户截图确认：这块布局是
    #     设置封面 ⓘ
    #     [选择封面] [选择封面]  [AI智能推荐…]
    #      竖封面3:4  横封面4:3
    #   标签在**按钮下面**，所以不能靠"同行标签"匹配 ——
    #   代码里改成把所有「选择封面」按 x 坐标从左到右排：第1个竖、第2个横。
    'button:has-text("选择封面")',
    '[role="button"]:has-text("选择封面")',
    'div:has-text("选择封面")',
    'text=选择封面',
    '[class*="cover"] button',
    '[class*="Cover"] button',
    '[class*="Cover"] :text("选择封面")',
]
# 点「选择封面」后会弹出封面编辑器（顶部有「设置竖封面/设置横封面」两个页签），
# 里面要点这个「＋ 上传封面」才会出文件选择框（用户截图圈的就是它）
COVER_MODAL_UPLOAD_SELECTORS = [
    'button:has-text("上传封面")',
    'div:has-text("上传封面")',
    'text=上传封面',
    '[class*="upload"]:has-text("上传封面")',
    '[class*="Upload"]:has-text("上传封面")',
]
# 编辑器右下角的「完成」
COVER_MODAL_DONE_SELECTORS = [
    'button:has-text("完成")',
    '[role="button"]:has-text("完成")',
    'text=完成',
    '[class*="done"]:has-text("完成")',
]
# 编辑器弹出的标志（顶部页签）
COVER_MODAL_MARKERS = [
    'text=设置竖封面',
    'text=设置横封面',
    'text=上传封面',
    'text=封面检测',
]
COVER_UPLOAD_INPUT_SELECTORS = [
    'input[type="file"][accept*="image"]',
    'input[type="file"]',
]
COVER_DIALOG_MARKERS = [
    'text=上传封面',
    'text=设置封面',
    'text=选择封面',
    'text=本地上传',
    'text=从相册选择',
]
COVER_UPLOAD_TAB_SELECTORS = [
    'text=上传封面',
    'text=本地上传',
    'text=上传图片',
    'text=本地上传',
]
COVER_CONFIRM_SELECTORS = [
    'button:has-text("确定")',
    'button:has-text("完成")',
    'button:has-text("确认")',
    'button:has-text("保存")',
    '[class*="confirm"]:has-text("确定")',
]
# 封面裁切弹窗（选了图之后抖音会让你裁一下）
COVER_CROP_MARKERS = ['text=裁剪', 'text=裁切', 'text=拖动']
COVER_CROP_CONFIRM_SELECTORS = [
    'button:has-text("确定")',
    'button:has-text("完成")',
    'button:has-text("下一步")',
]

# --------------------------------------------------------------------------
# 自动更新（服务器 / 客户端分离）
# --------------------------------------------------------------------------
# 本软件版本号。发新版时改这里，重新打包上传即可。
# ══════════════════════════════════════════════════════════════════
# 三号体系（更新系统用，别混用）：
#   APP_VERSION      界面/显示用的版本（可以随便编，例如 1.30）
#   CHANNEL_VERSION  通道版本，**每次发布必须严格大于上一版**
#                    用来让"只比版本号"的老客户端也能判出更新
#   RELEASE_NO       整数发布序号，**每次 +1**；新客户端优先用它判断
#   比较规则：先比 RELEASE_NO；服务端没有该字段时退回比 CHANNEL_VERSION
# ══════════════════════════════════════════════════════════════════
APP_VERSION = os.getenv("DOUYIN_APP_VERSION", "1.30.52")      # 显示用
CHANNEL_VERSION = os.getenv("DOUYIN_CHANNEL_VERSION", "1.30.52")  # 通道版本
RELEASE_NO = int(os.getenv("DOUYIN_RELEASE_NO", "1352"))

# 两个更新通道：
#   stable = 稳定版，发给朋友用的；只有你确认没问题才推上去
#   test   = 测试版，你自己先在这个通道验证，**不会影响朋友的稳定版**
# ★ 2026-10-27：本项目专用通道 = 端口 8090/8091 + 目录 /srv/douyinpublisher。
#   另一个项目（douyin-auto）用 8787/8788 + /opt/douyin-update，互不影响。
UPDATE_SERVERS = {
    "stable": os.getenv("DOUYIN_UPDATE_STABLE", "http://example.invalid:8090"),
    "test": os.getenv("DOUYIN_UPDATE_TEST", "http://example.invalid:8091"),
}

# 兼容镜像（老客户端写死的地址，别删）
UPDATE_SERVERS_LEGACY = {
    "stable": os.getenv("DOUYIN_UPDATE_LEGACY_STABLE", "http://example.invalid:8090"),
    "test": os.getenv("DOUYIN_UPDATE_LEGACY_TEST", "http://example.invalid:8091"),
}
# 本机默认走哪个通道：你自己用 test，发给朋友的包用 stable
UPDATE_CHANNEL = os.getenv("DOUYIN_UPDATE_CHANNEL", "stable")
# 启动时静默检查更新（只提示，不自动装）
UPDATE_CHECK_ON_START = True
# 启动检查的延迟（秒），别拖慢启动
UPDATE_CHECK_DELAY = 8.0

# --------------------------------------------------------------------------
# Web 服务
# --------------------------------------------------------------------------
HOST = os.getenv("DOUYIN_HOST", "127.0.0.1")
PORT = int(os.getenv("DOUYIN_PORT", "5000"))
DEBUG = os.getenv("DOUYIN_DEBUG", "0") == "1"
MAX_UPLOAD_MB = int(os.getenv("DOUYIN_MAX_UPLOAD_MB", "4096"))

# --------------------------------------------------------------------------
# 浏览器
# --------------------------------------------------------------------------
# auto = 依次尝试 msedge -> chrome -> playwright 自带 chromium
# 也可以写死： "msedge" / "chrome" / "chromium"
BROWSER_CHANNEL = os.getenv("DOUYIN_BROWSER_CHANNEL", "auto")

# 用一个正常的 Chrome UA —— 有些站看到自动化痕迹会降级加载（更慢、甚至超时）
# 创作者中心首页（发布任务先预热这个页面）
PUBLISH_HOME = "https://creator.douyin.com/"

BROWSER_USER_AGENT = os.getenv(
    "DOUYIN_UA",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
# 兼容模式：如果某些站确实需要老参数（禁用站点隔离），把它设成 1
BROWSER_LEGACY_COMPAT = os.getenv("DOUYIN_BROWSER_LEGACY", "") == "1"

# --------------------------------------------------------------------------
# 并发与限流（解决"选品老是网络错误"）
# --------------------------------------------------------------------------
# ⚠ 用户开 3 组一键成片 = 3 个浏览器同时猛打百应 → 被限流 → 网络错误。
#   所以给所有"要开浏览器访问站点"的任务加一道**全局闸**：
#   同一时刻最多几个任务在跑，其余排队。
#   设 1 = 完全串行（最稳、最慢）；2~3 = 兼顾速度和稳定。
# 同时最多开几个浏览器窗口
#   用户反馈：5 开的时候抖音窗口能一次开 5 个，豆包却只能先开 2 个
#   —— 就是因为这个闸默认只放 2 个。改成 5（可用环境变量覆盖）。
BROWSER_MAX_CONCURRENT = int(os.getenv("DOUYIN_MAX_CONCURRENT", "8"))

# 每个任务在真正开始前，随机等 0~N 秒 —— 错开启动，别同时打过去
PIPELINE_STAGGER = float(os.getenv("DOUYIN_STAGGER", "6.0"))

# 遇到网络错误时的重试次数和退避基数（秒）
NET_RETRY_TIMES = int(os.getenv("DOUYIN_NET_RETRY", "3"))
NET_RETRY_BACKOFF = float(os.getenv("DOUYIN_NET_BACKOFF", "4.0"))
# 自动化操作之间的最小间隔（太快会被当成机器人限流）
ACTION_MIN_GAP = float(os.getenv("DOUYIN_ACTION_GAP", "0.8"))

# 页面导航超时（毫秒）。百应/抖音这种重页面，默认 30 秒经常不够
BROWSER_NAV_TIMEOUT = 90_000
# 等页面"基本安静下来"的超时（网络空闲）
BROWSER_IDLE_TIMEOUT = 45_000
# 打开后预热几秒（让首页 JS/接口先跑一轮，后面搜索就快了）
BROWSER_WARMUP_SECONDS = 6.0
# 单次操作（点搜索、等结果）超时
BROWSER_ACTION_TIMEOUT = 45_000
# 同一账号被别的任务占用时，最多排队等多久（秒）；超时才强制接管
BROWSER_ACCOUNT_WAIT = 600.0

# 必须看着浏览器扫码，所以默认有头模式
HEADLESS = os.getenv("DOUYIN_HEADLESS", "0") == "1"

WINDOW_WIDTH = int(os.getenv("DOUYIN_WIN_W", "1920"))
WINDOW_HEIGHT = int(os.getenv("DOUYIN_WIN_H", "1080"))

# 发布/登录结束后是否保留浏览器窗口（调试用）
KEEP_BROWSER_OPEN = os.getenv("DOUYIN_KEEP_OPEN", "0") == "1"

# 每个动作之间的额外延迟（毫秒），机器慢可以调大
SLOW_MO = int(os.getenv("DOUYIN_SLOW_MO", "0"))

# 同时并发发布的最大账号数，0 = 不限制（选了几个账号就开几个窗口）
MAX_PARALLEL = int(os.getenv("DOUYIN_MAX_PARALLEL", "0"))

# --------------------------------------------------------------------------
# 抖音相关地址
# --------------------------------------------------------------------------
CREATOR_HOME = "https://creator.douyin.com/creator-micro/home"
CREATOR_UPLOAD = "https://creator.douyin.com/creator-micro/content/upload"
CREATOR_MANAGE = "https://creator.douyin.com/creator-micro/content/manage"

# --------------------------------------------------------------------------
# 超时（秒）
# --------------------------------------------------------------------------
LOGIN_TIMEOUT = int(os.getenv("DOUYIN_LOGIN_TIMEOUT", "600"))   # 等待扫码登录
UPLOAD_WAIT_SECONDS = int(os.getenv("DOUYIN_UPLOAD_WAIT", "600"))  # 等待视频上传+解析出编辑页
PUBLISH_RESULT_TIMEOUT = int(os.getenv("DOUYIN_RESULT_WAIT", "180"))  # 等待发布结果
PAGE_TIMEOUT_MS = 60_000

# --------------------------------------------------------------------------
# 选择器
# --------------------------------------------------------------------------

# 「未登录」判断：出现下面任意一个就认为停在登录页
LOGIN_PAGE_MARKERS = [
    'text=扫码登录',
    'text=验证码登录',
    'text=密码登录',
    'text=请使用抖音APP扫码',
    'text=登录后即可发布作品',
    'text=登录抖音',
    '[class*="qrcode"]',
    '[class*="qr-code"]',
    'img[src*="qrcode"]',
]

# 登录页 URL 特征
LOGIN_URL_HINTS = ["login", "passport", "sso"]

# 「已登录」辅助判断：能看到创作者中心的菜单
LOGGED_IN_MARKERS = [
    'text=发布作品',
    'text=作品管理',
    'text=互动管理',
    'text=数据中心',
    'text=创作灵感',
    'text=退出登录',
]

# 抓昵称的接口（按顺序尝试，会递归查找 nickname 字段）
NICKNAME_APIS = [
    "https://creator.douyin.com/web/api/media/user/info/",
    "https://creator.douyin.com/aweme/v1/creator/user/info/",
    "https://creator.douyin.com/web/api/creator/user/info/",
]

# 从接口 JSON 里找昵称的候选字段名
NICKNAME_JSON_KEYS = ["nickname", "nickName", "user_nickname", "author_name"]

# 抓昵称的 DOM 选择器
NICKNAME_SELECTORS = [
    '[class*="nickname"]',
    '[class*="nickName"]',
    '[class*="user-name"]',
    '[class*="userName"]',
    '[class*="user-info"] [class*="name"]',
    'header [class*="name-"]',
    'aside [class*="name"]',
]

# 抓头像的选择器（取第一个能拿到 src 的图片）
AVATAR_SELECTORS = [
    '[class*="avatar"] img',
    'img[class*="avatar"]',
    '.semi-avatar img',
    '[class*="user-info"] img',
    '[class*="userInfo"] img',
    'header img[src^="http"]',
    'aside img[src^="http"]',
    'img[src*="aweme-avatar"]',
    'img[src*="douyinpic"]',
]

# 上传页的文件输入框
FILE_INPUT_SELECTORS = [
    'input[type="file"][accept*="video"]',
    'input[type="file"][accept*="mp4"]',
    'input[type="file"]',
]

# 发布页：作品描述编辑器
CAPTION_SELECTORS = [
    'div[data-placeholder*="作品简介"]',
    'div[data-placeholder*="简介"]',
    'div[data-placeholder*="标题"]',
    'div.zone-container[contenteditable="true"]',
    'div[contenteditable="true"]',
    '.editor-kit-container [contenteditable="true"]',
]

# 发布页：作品标题输入框（部分类型作品才有）
TITLE_SELECTORS = [
    'input[placeholder*="标题"]',
    'input[placeholder*="添加作品标题"]',
    'input[placeholder*="填写作品标题"]',
    '.title-input input',
    'input.semi-input',
]

# --------------------------------------------------------------------------
# 图文 / 长图文
# --------------------------------------------------------------------------
# 侧边栏「作品发布」入口（比反复跳 URL 稳）
PUBLISH_MENU_SELECTORS = [
    'text=作品发布',
    'text=发布作品',
    '[class*="publish"]',
]

# 「发布图文」标签页
IMAGE_TAB_SELECTORS = [
    'text=发布图文',
    'div[class*="tab"]:has-text("图文")',
    '[role="tab"]:has-text("图文")',
    'text=图文',
]

# 图文上传输入框（一次把全部图片塞进去）
IMAGE_INPUT_SELECTORS = [
    'input[type="file"][accept*="image"]',
    'input[type="file"][accept*="png"]',
    'input[type="file"][multiple]',
    'input[type="file"]',
]

# 图文上传按钮（有些版本要先点它才出现 input）
IMAGE_UPLOAD_BUTTON_SELECTORS = [
    'text=上传图文',
    'text=点击上传',
    'text=上传图片',
    '[class*="upload"] button',
]

# 图文正文编辑器：取**最后一个** contenteditable（标题框不是 contenteditable）
IMAGE_CAPTION_SELECTORS = [
    'div[data-placeholder*="作品简介"]',
    'div[data-placeholder*="正文"]',
    'div[data-placeholder*="添加正文"]',
    'div.zone-container[contenteditable="true"]',
    'div[contenteditable="true"]',
]

# 有效话题的标记（用来校验标签是否真的生效）
TAG_MENTION_SELECTOR = '[data-mention="#"]'
TAG_MENTION_FALLBACK_SELECTORS = [
    '[data-mention="#"]',
    '[data-mention]',
    'span[class*="mention"]',
]

# 话题标签下拉建议
TAG_SUGGEST_SELECTORS = [
    '.semi-popover li',
    '.semi-popover-content li',
    '[class*="mention"] li',
    '[class*="suggest"] li',
    '[class*="dropdown"] li',
    'ul[role="listbox"] li',
]

# 「发布」按钮
PUBLISH_BUTTON_SELECTORS = [
    'button:has-text("发布")',
    '.content-confirm-container button',
    'button[class*="primary"]',
]

# 「发布成功」标志（必须包含"成功"/"完成"字样才算，避免误判）
PUBLISH_SUCCESS_MARKERS = [
    'text=发布成功',
    'text=作品发布成功',
    'text=发布完成',
    'text=已发布成功',
]
PUBLISH_SUCCESS_WORDS = ("发布成功", "发布完成", "已发布", "成功发布")

# 发布失败 / 校验提示
ERROR_TOAST_SELECTORS = [
    '.semi-toast-content',
    '[class*="toast"]',
    '[class*="error-tip"]',
]

# --------------------------------------------------------------------------
# 作品类型
# --------------------------------------------------------------------------
POST_VIDEO = "video"   # 视频作品
POST_IMAGE = "image"   # 图文作品（1~30 张图片，可配长文字）
POST_TEXT = "text"     # 纯文字作品（长图文，抖音通常要求至少 1 张配图）

POST_TYPES = (POST_VIDEO, POST_IMAGE, POST_TEXT)

# 发布调度方式
MODE_PARALLEL = "parallel"        # 多账号同时开多个窗口一起发
MODE_SEQUENTIAL = "sequential"    # 一个账号发完，再发下一个
PUBLISH_MODES = (MODE_PARALLEL, MODE_SEQUENTIAL)
PUBLISH_MODE_LABELS = {MODE_PARALLEL: "多窗口并行", MODE_SEQUENTIAL: "逐个串行"}

POST_TYPE_LABELS = {
    POST_VIDEO: "视频",
    POST_IMAGE: "图文",
    POST_TEXT: "文字",
}

# 抖音图文限制（超出会在发布前就被拦下，省得白跑一趟）
IMAGE_MIN = 1
IMAGE_MAX = 30
TEXT_MAX_CHARS = 8000   # 长图文正文上限

# 允许上传的文件后缀
ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".flv", ".webm", ".wmv"}
ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
ALLOWED_TEXT_EXT = {".txt", ".md", ".markdown", ".text"}
ALLOWED_EXT = ALLOWED_VIDEO_EXT | ALLOWED_IMAGE_EXT | ALLOWED_TEXT_EXT


def kind_of_ext(ext: str) -> str:
    """根据后缀判断文件类型：video / image / text / other"""
    ext = (ext or "").lower()
    if ext in ALLOWED_VIDEO_EXT:
        return "video"
    if ext in ALLOWED_IMAGE_EXT:
        return "image"
    if ext in ALLOWED_TEXT_EXT:
        return "text"
    return "other"


def ensure_dirs() -> None:
    """确保所有运行目录存在。"""
    # ★ 必须包含 TMP_DIR ——
    #   以前这里漏了它，而打包时 data 目录是**不带的**（个人数据不能带），
    #   于是新装的软件根本没有 data/tmp；
    #   第一次更新时 download() 往 data/tmp 写文件就报
    #   [Errno 2] No such file or directory -> 更新永远失败。
    for d in (DATA_DIR, TMP_DIR, PROFILE_DIR, UPLOAD_DIR, LOG_DIR,
              TRASH_DIR, AVATAR_DIR, GEN_DIR, BIN_DIR):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass


# --------------------------------------------------------------------------
# 临时目录
# --------------------------------------------------------------------------
TMP_DIR = DATA_DIR / "tmp"


def _dir_writable(path) -> bool:
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ("dsh-write-probe-%d" % os.getpid())
        probe.mkdir(exist_ok=True)
        probe.rmdir()
        return True
    except Exception:
        return False


def ensure_writable_temp() -> str:
    """
    保证有一个可写的临时目录。

    Playwright 启动浏览器时会在系统 %TEMP% 下创建 playwright-artifacts-* 目录。
    如果 %TEMP% 不可写（企业安全策略、受限沙箱、权限异常等），就会抛出
    `EPERM: operation not permitted, mkdtemp ...` 这种很难看懂的错。
    这里提前探测一次，不可写就把 TMP/TEMP 指到项目内的 data/tmp。
    """
    for var in ("TEMP", "TMP"):
        value = os.environ.get(var)
        if value and _dir_writable(value):
            return value

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["TMP"] = str(TMP_DIR)
    os.environ["TEMP"] = str(TMP_DIR)
    return str(TMP_DIR)


# 导入 config 时就检查一次：Playwright 启动 driver 时会用到临时目录，
# 提前修正可以避免后面抛出难懂的 EPERM mkdtemp 错误。
# 系统临时目录可写时这里什么都不做。
ensure_writable_temp()


# --------------------------------------------------------------------------
# 「打开窗口」时，每个账号该打开自己的哪个页面
# --------------------------------------------------------------------------
# 每个角色对应的首页
# ---------------------------------------------------------------------------
# 抖音网页版（第四种角色「抖音号」用）—— 登录 www.douyin.com，不是创作者中心
# ---------------------------------------------------------------------------
DOUYIN_WEB_SELF_URL = "https://www.douyin.com/user/self"   # 用户指定的登录地址
DOUYIN_WEB_HOME = "https://www.douyin.com/"
DOUYIN_WEB_LOGIN_TIMEOUT = int(os.getenv("DOUYIN_WEB_LOGIN_TIMEOUT", "300"))
# 主页上「作品 / 喜欢 / 关注」这些 tab 的文字，用来判断是否已登录
DOUYIN_WEB_PROFILE_MARKERS = ["作品", "喜欢", "抖音号"]
# 「仿品」功能里，解析购物车商品链接时要看的页面文字线索
DOUYIN_WEB_CART_LABEL_HINTS = ["购物", "视频同款", "商品", "小黄车", "橱窗"]

ROLE_HOME_URLS = {
    ROLE_PUBLISH: "https://creator.douyin.com/creator-micro/home",
    ROLE_BUYIN: None,      # 用 BUYIN_HOME（定义在上面）
    ROLE_DOUBAO: None,     # 用 DOUBAO_HOME
    ROLE_DOUYIN: "https://www.douyin.com/user/self",   # 抖音网页版（仿品用）
    ROLE_QC_BIG: QC_HOME,
}


def role_home_url(role: str) -> str:
    if role == ROLE_BUYIN:
        return BUYIN_HOME
    if role == ROLE_DOUBAO:
        return DOUBAO_HOME
    if role == globals().get("ROLE_QC", "qianchuan"):
        return globals().get("QC_HOME", "https://qianchuan.jinritemai.com/")
    return ROLE_HOME_URLS.get(role) or "https://creator.douyin.com/creator-micro/home"


def account_home_url(account, prefer_role: str = "") -> str:
    """
    按账号角色决定「打开窗口」打开哪个页面。

      * 发布号 -> 抖音创作者中心
      * 百应号 -> 抖音电商百应（选品广场）
      * 豆包号 -> 豆包网页版

    prefer_role：界面当前筛选的分类。用户点了「百应号」分类再点打开窗口，
    哪怕这个号同时是发布号，也应该开百应窗口 —— 按用户当下的意图来。
    没指定或该号没有这个角色时，回退到 发布 > 百应 > 豆包 的优先级。
    """
    roles = (account or {}).get("roles") or []
    if prefer_role and prefer_role in config_roles() and prefer_role in roles:
        return role_home_url(prefer_role)
    for r in (ROLE_PUBLISH, ROLE_BUYIN, ROLE_DOUBAO,
              globals().get("ROLE_QC", "qianchuan")):
        if r in roles:
            return role_home_url(r)
    return "https://creator.douyin.com/creator-micro/home"


def config_roles():
    return ROLES


def account_home_label(account, prefer_role: str = "") -> str:
    """给日志用的人话说明。"""
    labels = {ROLE_PUBLISH: "抖音创作者中心", ROLE_BUYIN: "抖音电商百应",
              ROLE_DOUBAO: "豆包网页版",
              globals().get("ROLE_QC", "qianchuan"): "巨量千川"}
    roles = (account or {}).get("roles") or []
    # 注意：分类要**这个号真的有**才算数，否则回退到优先级
    if prefer_role and prefer_role in labels and prefer_role in roles:
        return labels[prefer_role]
    for r in (ROLE_PUBLISH, ROLE_BUYIN, ROLE_DOUBAO,
              globals().get("ROLE_QC", "qianchuan")):
        if r in roles:
            return labels[r]
    return "抖音创作者中心"

# ==================== 口播语音合成（通义 qwen3-tts-flash）====================
# ★ 2026-11-10：选品车分组里没选抖音号、但填了「口播文案」时，
#   用这段文案合成语音，再和豆包视频一起合成（替代"去抖音截音频"）
TTS_ENABLED = False                       # 默认关（设置页里打开才生效）
TTS_MODEL = "qwen3-tts-flash"
TTS_VOICE = "Cherry"                      # 音色，可在设置页改
TTS_LANGUAGE = "Chinese"                  # Chinese / English / Auto
TTS_TARGET_SECONDS = 0.0                  # 成品目标时长（0 = 不控长）
TTS_RATE = 1.0                            # 语速倍率（1.0=原速；用 ffmpeg atempo 实现）
TTS_MAX_CHARS = 600                       # 官方上限 600 字
TTS_FAIL_FALLBACK = True                  # 失败时退回豆包原声（不影响发布）
# ★ 2026-11-17：口播混音电平（用户反馈口播被原声盖住）
#   口播先做 loudnorm 到 -16 LUFS，再加 TTS_VOICE_GAIN_DB；
#   保留原声时，原声压到 TTS_BG_GAIN（0.35 = 35%），最后 alimiter 防削顶。
TTS_VOICE_GAIN_DB = 2.0
TTS_BG_GAIN = 0.35
TTS_API_BASE = "https://ws-knbyvs2au3gvjwy0.cn-beijing.maas.aliyuncs.com/api/v1"
TTS_VOICES = [
    "Cherry", "Serena", "Ethan", "Chelsie", "Dylan", "Jada", "Sunny",
    "Nofish", "Kiki", "Elias", "Liora", "Momo", "Nina", "Peter",
    "Tina", "Tina-English", "Cherry-English",
]

# ==================== 火山豆包语音 2.0 ====================
TTS_PROVIDER = "volc"          # qwen / volc
VOLC_TTS_URL = "https://openspeech.bytedance.com/api/v3/tts/unidirectional"
VOLC_RESOURCE_ID = "seed-tts-2.0"
VOLC_API_KEY = ""
VOLC_VOICES = [
    "zh_male_guanggaojieshuo_uranus_bigtts",
    "zh_female_vv_uranus_bigtts",
    "zh_female_roumeinvyou_uranus_bigtts",
    "zh_male_m191_uranus_bigtts",
]
