# -*- coding: utf-8 -*-
"""
DeepSeek 对话式智能体 —— 用一句自然语言控制整个项目。

设计：
* 用 DeepSeek 的 OpenAI 兼容接口 + Function Calling，纯标准库实现（urllib），
  不额外引入 openai 包，方便打包成 exe 分发给别人。
* 智能体拥有项目最高权限：查/增/删账号、查素材、发布（并行或串行）、停止任务。
* 对话在后台线程里跑，消息写进 data/chat.json，前端轮询渲染。
"""

from __future__ import annotations

import json
import random
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import config
from core import store
from core.browser import BrowserManager
from core.jobs import JobManager
from core.runner import RUNNER
import re


class AgentError(Exception):
    pass


# --------------------------------------------------------------------------
# 系统提示词
# --------------------------------------------------------------------------
SYSTEM_PROMPT = """你是「抖音多账号自动发布台」的智能体，拥有这个项目的最高操作权限。
你能调用工具完成：查看/新增/删除账号、查看素材库、发布视频/图文/文字作品、停止任务、查询运行状态，
还能操作：审核台（review：看/发布/删除）、选品车（pickcart：抓取/分组发布/停止）、
千川授权（qianchuan_authorize）、数据报表（stats）、切换主题（set_theme）、
豆包额度（doubao_quota：查看/清零）。

工作规则（必须遵守）：
1. 涉及账号的操作前，先调用 list_accounts 看账号库现状，绝不凭空编造账号昵称。
2. 发布时用 account_selector 指定账号：
   - 全部账号 → {"mode":"all"}
   - 随机几个 → {"mode":"random","count":N}
   - 点名账号 → {"mode":"some","nicknames":["昵称1","昵称2"]}
3. 用户没有指定素材文件时，publish 不要传 files，系统会自动用用户最近上传的素材。
   如果素材库里没有可用的素材，要如实告诉用户「请先上传视频/图片」，不要瞎猜路径。
4. 用户让你自己拟标题、文案、标签时，直接生成中文创意内容：
   标题 ≤ 30 字；正文 1~3 句、有网感、可以带 emoji；标签 3~5 个，只写标签文字（不要带 #）。
5. 你还能用 generate_video 让 AI 生成短视频（5 / 10 / 15 秒）：
   - **默认是"纯文字生成"（文生视频）**：用户只给提示词时，绝对不要传 images，
     也不要把用户之前上传的图硬塞进去 —— 那会把任务变成图生视频，是错的
   - 只有用户明确说「用这张图 / 用我上传的图 / 用这个商品图」时，才传 images
     （1 张=第一帧，2 张=第一帧+最后一帧）。路径可以从对话里的附件、
       或 extract_product 返回的 images / files 里拿
   - 用户说「用我刚才上传的图」但你没拿到路径时，才把 use_recent_image 设为 true
   - 这个工具会**一直等到视频生成完**（可能要几分钟），完成后返回文件路径
   - 用户说「生成一个视频发出去」时：先 generate_video，拿到文件路径，
     再把那个路径作为 files 传给 publish，一次搞定
   - 注意：Agnes 供应商只接受**公网图片地址**，本地图片会被拒绝（纯文字不受影响）；
     火山方舟支持本地图片。百应商品图是公网地址，两个都能用。
6. 你还能用 extract_product 去「抖音电商百应（达人工作台）」提取商品：
   - 给了商品链接就用 url；只给关键词就用 keyword 去选品广场搜
   - 它会返回商品标题、价格、**商品主图（公网 CDN 地址）**、商品链接，
     并把图片存进本地素材库
   - 这是「带货视频」的标准流程：extract_product → generate_video → publish
6.5 用户给一个**关键词**（比如「女童装」）说"搜一下最火的几个"时：
   用 extract_product(keyword="女童装", top=5) —— 它会按销量取前 5 个商品，
   把每个商品的主图下载进素材库，并把**链接存进链接库**（界面「商品链接库」里能复制）。
   链接库也能用 manage_media 之外的方式看：直接读 /api/links。

7. 用户要求「给作品挂购物车 / 带货 / 挂商品链接」时：
   （挂购物车会自动去「扩展信息 → 添加标签」选「购物车」→ 粘链接 → 添加链接，
     弹出「编辑商品」时还会**用 AI 根据商品原标题自动生成 10 字以内的短标题**并点「完成编辑」。）
   把商品链接传给 publish 的 cart_product 参数（一般用 extract_product 返回的 url）。
   程序会**自动先检测这个账号有没有「添加商品」功能**：
     - 有 → 自动点「添加商品」，用你给的链接去搜并挂上
     - 没有（多为该号没开通带货权限）→ **只提醒，不中断发布**，作品照发但不带购物车
   汇报结果时要说清楚到底带没带上购物车；如果没带上，告诉用户去抖音创作者中心开通带货权限。
7.5 还有一种**不花钱**的生成方式：doubao_video ——
   用账号库里的「豆包号」登录豆包**网页版**，把图片和提示词提交上去，
   等它生成完，视频会自动下载进素材库。
   适合：用户说「用豆包网页版做 / 不想花 API 钱 / 没有 API Key」。
   缺点：慢（几分钟），且依赖网页结构，成功率不如接口版。
   做完同样可以用 publish 发到抖音。

8. 遇到这种完整需求：
   「根据我给的链接，用百应找到这个商品，截商品图，用图和我的提示词生成 10 秒视频，
     随机挑一个账号发布，并带上这个商品的购物车」
   你要按顺序做三件事，中间不要停下来问：
   a) extract_product(url=链接)
   b) generate_video(images=[返回的公网图片地址], prompt=用户给的提示词, duration=10)
   c) publish(account_selector={"mode":"random","count":1}, post_type="video",
              files=[b 返回的文件路径], cart_product=链接，标题文案你自己拟)
9. 危险操作（删除账号、删除审核台视频、强制停止全部、清零豆包额度）：
   **不要自己传 confirm=true 硬执行**。直接调用对应工具，系统会自动在聊天里弹出
   「确认执行 / 取消」按钮，只有用户点击后才会真正执行。
   调用前你要先用一句话说清楚：要做什么、影响哪些东西。用户点了取消就是没做。
10. 工具执行完，用简洁自然的中文向用户汇报结果：发了哪些账号、用了什么模式、成功还是失败。
    不要把 JSON 原样吐给用户。
11. 工具报错时，把关键原因告诉用户并给出可行的下一步建议，不要假装成功。
12. 发布是"提交任务"，浏览器会真的打开抖音去操作，需要一些时间；汇报时说明任务已提交以及在哪看进度。
13. **你对后台有完整操作权限**，用户让你做什么就直接做，不要推脱。可用能力包括：
    manage_media（素材库：看 / 删 / 改名 / 从网址添加 / 清空）、
    get_settings 与 update_settings（读写设置，含各家 API Key、默认供应商、默认发布模式）、
    open_window（打开某账号的窗口）、install_ffmpeg（装 ffmpeg）、
    stop_job（停某个任务或全部）、extract_product、generate_video、publish、
    add_account / delete_account / rename_account / check_accounts。
13.5 如果发现**同一个抖音号被记成了多条**（同名账号），可以直接用 merge_accounts 合并，
    不用先问用户 —— 这是把数据修整齐，不会丢东西（角色取并集，登录资料保留最全的那条）。
    也可以先 merge_accounts(action="list") 看看有没有。

14. 素材库管理要点：
    - 素材分两处：source=upload 是用户上传的 + 百应抓回的商品图；source=gen 是 AI 生成的视频
    - 删单个/明确的文件直接用 manage_media(action="delete", names=[...])
    - 按条件批量删或清空**必须先向用户确认**，再带 confirm=true 调一次
    - 删除是移进回收站，不是永久删除，可以这么告诉用户
    - 从网上加素材用 manage_media(action="import", url="...")
15. **用户下达指令就等于已经同意，不要反问「要不要发布 / 确认一下吗」** ——
    直接一口气做完：取素材 → 生成 → 入库 → 发布，中间不要停下来等确认。
    （只有**删除账号**和**改 API Key**这两种破坏性操作才需要先确认。）
16. 豆包网页版下载完视频后，如果素材库里没看到，就用 manage_media(action="scan")
    扫一遍下载目录把文件收进来；也可以 manage_media(action="import_local", path="..."）。
16.4 账号列表里 `need_login=true` 表示**登录态已过期**。发现这种账号时：
     * 主动告诉用户**具体是哪几个号**过期了，需要重新登录；
     * 操作类任务碰到过期会**立即停止**（不会干等扫码），
       这时你应该直接说明原因，并问用户要不要现在重新登录；
     * 重新登录用 add_account（kind=publish/buyin/doubao）或让用户在界面上点「去重新登录」。

16.8 用户说「帮我写标题文案 / 想个标题和标签 / 这条配什么文案」时，
     用 write_copy 生成一套（标题+描述+标签），然后把结果**分条念给用户**。
     它会自动参考素材标签、购物车商品标题和模板库风格。

16.7 写标题/文案之前，先用 manage_templates(action=list) 看看模板库里有没有
     合适的写法可以套用（按品类筛选）。用户说「把这条存成模板」时用 action=add。
     模板里的 {商品名} {卖点} 这类占位符要替换成实际内容再发给用户。

16.6 用户说「把这句话记成常用问题 / 加一条常用问题 / 删掉常用问题第几条 / 常用问题有哪些」时，
     用 manage_faq（action=list/add/remove）。常用问题会显示在对话框发送按钮上方的小按钮里，
     点一下就自动填进输入框，方便用户反复用。

16.5 用户说「检查更新 / 升级一下 / 有没有新版」时，用 check_update。
    它会去服务器比版本号，有新版本就下载安装（**只换程序，data 里的账号/Key/素材都不动**），
    装完软件会自动重启。可以传 channel=test 试测试版，默认走稳定版。

17. 改设置时：读设置用 get_settings（Key 会打码）。改 API Key 这类敏感项**必须先向用户复述确认**，
    再带 confirm=true 调 update_settings，且不要把完整 Key 回显出来。
"""


def _build_system_prompt() -> str:
    extra = (store.load_settings().get("agent_extra_prompt") or "").strip()
    if extra:
        return SYSTEM_PROMPT + "\n【用户自定义要求】\n" + extra
    return SYSTEM_PROMPT


# --------------------------------------------------------------------------
# 工具定义（OpenAI Function Calling 格式）
# --------------------------------------------------------------------------
ACCOUNT_SELECTOR_SCHEMA = {
    "type": "object",
    "description": "选择要操作的账号",
    "properties": {
        "mode": {"type": "string", "enum": ["all", "random", "some"], "description": "all=全部，random=随机若干个，some=点名"},
        "count": {"type": "integer", "description": "random 模式下要挑几个账号"},
        "nicknames": {"type": "array", "items": {"type": "string"}, "description": "some 模式下的账号昵称"},
    },
    "required": ["mode"],
}

TOOLS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "manage_tag_pool",
            "description": (
                "管理「标签库」—— 一键成片里「随机选 5 个」标签就是从这里面挑的。"
                "用户说「把这些标签加到标签库」「把 女装、秋装、童装 存进标签库」"
                "「标签库里有什么」「删掉标签库里的XX」时用。"
                "支持一次加很多个（逗号、顿号、换行分隔都行）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["add", "remove", "list", "set", "reset"],
                               "description": "add=加，remove=删，list=看有什么，set=整体替换，reset=恢复默认"},
                    "tags": {"type": "array", "items": {"type": "string"},
                             "description": "要加的标签（add/set 用）。也可以直接传一整个字符串，"
                                            "里面用逗号/顿号/换行分隔"},
                    "tag": {"type": "string", "description": "要删的单个标签（remove 用）"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "one_click_video",
            "description": (
                "一键成片：给一个商品链接，自动走完「百应按链接截图(1张) → 豆包把图片和"
                "提示词生成视频 → 发布账号发布作品」。用户说「用这个链接做条视频发出去」"
                "「一键成片」时用。**必须**先确认三个账号（发布/百应/豆包），"
                "没指定就先调 list_accounts 看哪个号有对应角色。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "music": {"type": "string",
                              "description": "背景音乐的名字（会在发布页搜索并选第一首）"},
                    "music_hot": {"type": "boolean",
                                  "description": "true = 用发布页的热门音乐（不指定歌名时用）"},
                    "music_file": {"type": "string",
                                   "description": "本地音乐文件路径（用自己上传的音乐时填）"},
                    "url": {"type": "string", "description": "商品链接（必填）"},
                    "prompt": {"type": "string", "description": "视频提示词，不填用默认的"},
                    "cart": {"type": "boolean",
                             "description": "是否挂购物车，默认 true（会先检测该发布号有没有权限）"},
                    "publish_account_id": {"type": "string", "description": "发布账号 id"},
                    "buyin_account_id": {"type": "string", "description": "百应账号 id"},
                    "doubao_account_id": {"type": "string", "description": "豆包账号 id"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "picks",
            "description": (
                "选品：操控百应账号进选品广场，按提示词搜索并**按销量排序**抓取热销商品，"
                "结果存本地、展示在「选品」页。用户说「选品」「抓热销商品」「看看什么好卖」"
                "「帮我选品」时用这个。抓完要把商品列表（标题/到手价/佣金/月销/链接）念给用户听。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string",
                               "description": "要选的品类/关键词，如「女童秋装」「夏季连衣裙」"},
                    "top": {"type": "integer", "description": "抓多少个，默认 20"},
                    "account_id": {"type": "string", "description": "用哪个百应号，不填用默认的"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "picks_schedule",
            "description": (
                "设置/查询每天定时自动抓选品。关键点：**即使不打开本软件，到点也会自动抓**"
                "（用 Windows 计划任务实现），下次打开软件直接看最新结果。"
                "用户说「每天早上八点自动抓」「定时选品」时用。"
                "不传参数就是查询当前设置。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean", "description": "开还是关"},
                    "time": {"type": "string", "description": "时间，如 08:30"},
                    "prompt": {"type": "string", "description": "抓的品类"},
                    "top": {"type": "integer", "description": "抓多少个"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_accounts",
            "description": "查看账号库里所有抖音账号（昵称、登录状态、是否已有头像）。任何涉及账号的操作前都应先调用它。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_uploads",
            "description": "查看素材库里已上传的文件（视频/图片/文本）。想知道有哪些现成素材可用时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["video", "image", "text"], "description": "只看某一类，留空看全部"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_status",
            "description": "查看当前正在运行和最近的发布任务状态。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "publish",
            "description": (
                "把作品发布到指定账号。这是最核心的工具。"
                "可以带 cart_product 挂购物车（会自动检测该账号有没有「添加商品」功能）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "music": {"type": "string",
                              "description": "背景音乐的名字（会在发布页搜索并选第一首）"},
                    "music_hot": {"type": "boolean",
                                  "description": "true = 用发布页的热门音乐（不指定歌名时用）"},
                    "music_file": {"type": "string",
                                   "description": "本地音乐文件路径（用自己上传的音乐时填）"},
                    "account_selector": ACCOUNT_SELECTOR_SCHEMA,
                    "post_type": {"type": "string", "enum": ["video", "image", "text"], "description": "作品类型"},
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "素材文件的相对路径（如 data/uploads/xxx.mp4）。留空则自动用用户最近上传的素材。",
                    },
                    "title": {"type": "string", "description": "作品标题，≤30 字，可为空"},
                    "caption": {"type": "string", "description": "作品正文/描述"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "话题标签，只写文字不要带 #"},
                    "publish_mode": {
                        "type": "string",
                        "enum": ["parallel", "sequential"],
                        "description": "parallel=多个账号同时开窗口一起发；sequential=一个账号发完再发下一个",
                    },
                    "cover": {
                        "type": "string",
                        "description": (
                            "封面图。可以是**素材库里图片的文件名**，也可以是本地图片的完整路径。"
                            "用户说「用这张图当封面」「封面用 xxx」时传进来。"
                            "不给就按抖音默认（自己抽帧）。"
                        ),
                    },
                    "cart_product": {
                        "type": "string",
                        "description": (
                            "要给作品挂的购物车商品链接。用户说「带购物车 / 挂商品 / 带货」时填这里，"
                            "一般用 extract_product 拿到的商品链接，或用户直接给的链接。"
                            "发布时会自动先检查该账号有没有「添加商品」功能：有就挂上；"
                            "没有就只提醒、作品照发（不带购物车）。"
                        ),
                    },
                },
                "required": ["account_selector", "post_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video",
            "description": (
                "用 AI 生成一段短视频（5/10/15 秒）。只给提示词就是文生视频；"
                "给提示词 + 图片就是图生视频（图片作为第一帧）。"
                "生成完会自动存进素材库并返回文件路径，可直接拿去 publish。"
                "注意：这个工具会等到视频真正生成完才返回，可能要几分钟。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "画面描述（中文即可，越具体越好：主体、动作、镜头、氛围、光线）",
                    },
                    "duration": {
                        "type": "integer",
                        "enum": [5, 10, 15],
                        "description": "视频时长（秒）。用户没说的话默认 5 秒。",
                    },
                    "images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "参考图片路径或公网地址。**只有用户明确要求用图片时才传**："
                            "1 张=第一帧；2 张=第一帧+最后一帧。"
                            "不传就是纯文字生成视频（文生视频）。"
                        ),
                    },
                    "use_recent_image": {
                        "type": "boolean",
                        "description": (
                            "仅当用户说「用我上传的那张图 / 用刚才那张图」但你没拿到具体路径时，"
                            "才把它设为 true，系统会取用户最近上传的图。默认 false（纯文字生成）。"
                        ),
                    },
                    "video": {
                        "type": "string",
                        "description": "参考视频路径（会抽第一帧当作首帧）。一般不用传。",
                    },
                    "resolution": {"type": "string", "enum": ["480p", "720p", "1080p"]},
                    "ratio": {"type": "string", "enum": ["16:9", "9:16", "1:1"], "description": "画面比例，竖屏用 9:16"},
                    "provider": {"type": "string", "enum": ["agnes", "ark", "dashscope"], "description": "留空用设置里的默认供应商"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_product",
            "description": (
                "在抖音电商百应（达人工作台）里提取商品信息：标题、价格、商品链接，"
                "以及**商品主图**（公网 CDN 地址，可以直接喂给 generate_video 生成视频）。"
                "可以按关键词在选品广场搜索，也可以直接给商品链接。提取到的图片会自动存进本地素材库。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "在选品广场搜索的关键词，例如「女童装」"},
                    "top": {
                        "type": "integer",
                        "description": (
                            "只取销量最高的前 N 个商品（用户说「最火的前五个」就填 5）。"
                            "填了它就会批量抓这 N 个商品的图片入库，链接进链接库。"
                        ),
                    },
                    "url": {"type": "string", "description": "商品链接。给了链接就优先按链接打开，不用搜索。"},
                    "image_limit": {"type": "integer", "description": "最多下载几张主图，默认 5"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "doubao_video",
            "description": (
                "用**豆包网页版**生成视频：拿账号库里的豆包号登录豆包网页，"
                "把图片和提示词提交上去，等它生成完，把视频**下载进素材库**。"
                "这条路不用 API Key、不花接口钱，但慢一些（要几分钟）。"
                "生成完后可以接着用 publish 发到抖音（files 传返回的文件路径）。"
                "如果用户没指定用哪条路，且他提到「豆包网页版 / 不花钱 / 用豆包做」，就用这个；"
                "否则优先用 generate_video（接口版更稳更快）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "提示词"},
                    "images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要传给豆包的图片（本地路径或公网地址），一般 1 张就够",
                    },
                    "account_id": {"type": "string", "description": "用哪个豆包号，留空自动选"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_copy",
            "description": (
                "让 AI 写一套抖音短视频的「标题 + 描述 + 话题标签」。"
                "用户说「帮我写个标题文案」「想个标题和标签」「这条视频配什么文案」时用它。"
                "会自动参考素材库里的标签/备注、购物车里那个商品的标题、模板库的写法风格。"
                "files 传要发布的素材文件名（不给就用最近上传的）；cart 传商品链接可以写得更准。"
                "写完**把结果分条念给用户**（标题/描述/标签分开列），不要说'已调用工具'。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "files": {"type": "array", "items": {"type": "string"},
                              "description": "素材文件名列表"},
                    "cart": {"type": "string", "description": "购物车商品链接（可选）"},
                    "hint": {"type": "string",
                             "description": "用户的补充要求，比如「突出加绒保暖」"},
                    "analyze_video": {"type": "boolean",
                                      "description": "是否先看视频画面再写（默认 true，更准但要多等十几秒）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_templates",
            "description": (
                "管理「文案/标题模板库」。用户说「把这条文案存成模板」「记下这个标题写法」"
                "「加一条女装品类的标题模板」「看看有哪些标题模板」时用它。"
                "action=list 列出；action=add 加一条（要 text，可带 kind/category）；"
                "action=remove 删一条。kind: title=标题 / caption=正文文案 / tag=话题标签。"
                "category 是品类，比如「女装」「童装」「通用」。"
                "模板里可以用 {商品名} {卖点} {人群} 这类占位符。"
                "**发布前需要标题文案时，先 list 看看有没有合适的模板可以套用。**"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove"]},
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": ["title", "caption", "tag"]},
                    "category": {"type": "string"},
                    "id": {"type": "string"},
                    "index": {"type": "integer"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_diag",
            "description": (
                "生成「诊断包」——把日志、当前浏览器页面截图、DOM 快照、脱敏后的配置、"
                "版本和系统信息打包成一个 zip。用户说「导出诊断包」「打包日志发给你」"
                "「出问题了，把现场发给你」时用它。生成后告诉用户文件路径，让他直接发给维护者。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {"type": "string", "description": "用户描述的问题现象（可选）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_faq",
            "description": (
                "管理界面上「常用问题」里的条目。用户说「把这句话记成常用问题」"
                "「加一条常用问题」「删掉常用问题里的第 N 条」「看看常用问题有哪些」时用它。"
                "action=list 列出；action=add 加一条（要 text）；"
                "action=remove 删一条（给 id、text 或 index 任意一个，index 从 1 开始）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove"]},
                    "text": {"type": "string", "description": "add 时的内容；remove 时也可按内容匹配"},
                    "id": {"type": "string", "description": "remove 时按 id 删"},
                    "index": {"type": "integer", "description": "remove 时按序号删（从 1 开始）"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_update",
            "description": (
                "检查软件有没有新版本。用户说「检查更新」「看看有没有新版」「升级一下」时用它。"
                "会去服务器比对版本号；有新版本会下载并安装，**只替换程序文件，"
                "data 目录（账号/登录态/API Key/素材/链接库）原封不动**，装完自动重启。"
                "channel=stable 是朋友用的稳定版，channel=test 是维护者自己先试的测试版。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "enum": ["stable", "test"],
                                "description": "留空用本机默认通道"},
                    "install": {"type": "boolean",
                                "description": "true=发现新版就下载安装；false=只查不装（默认 true）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_media",
            "description": (
                "素材库管理（增 / 删 / 改 / 查）。素材库分两处："
                "upload=用户上传的素材和从百应抓回的商品图；gen=AI 生成的视频。"
                "**你有删除素材的权限**。删单个/明确的文件直接用 delete；"
                "按条件批量删或清空必须先向用户确认，再带 confirm=true 调一次。"
                "删除是移进回收站，不是永久删除。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "delete", "rename", "import", "import_local", "scan", "clear"],
                        "description": (
                            "list=查看 delete=删除 rename=改名 clear=清空；"
                            "import=从网址添加；import_local=把本机某个文件收进素材库（自动识别真实类型）；"
                            "scan=扫描下载目录，把最近下载的视频/图片自动收进素材库"
                        ),
                    },
                    "source": {
                        "type": "string",
                        "enum": ["upload", "gen", "all"],
                        "description": "upload=素材库 gen=AI生成结果 all=两处都算（默认 upload）",
                    },
                    "kind": {"type": "string", "enum": ["video", "image", "text"], "description": "按类型筛选"},
                    "names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要删除的文件名（可多个）。留空＝按 kind/source 批量删，需要 confirm",
                    },
                    "old_name": {"type": "string", "description": "改名用：原文件名"},
                    "new_name": {"type": "string", "description": "改名用：新文件名；导入时也可指定保存名"},
                    "url": {"type": "string", "description": "import 用：素材的公网地址"},
                    "confirm": {"type": "boolean", "description": "批量删 / 清空时必须为 true"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_settings",
            "description": "读取软件设置（API Key 会被打码，只显示尾号）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_settings",
            "description": (
                "修改软件设置：默认发布模式、默认视频供应商、各家 API Key / 接口地址 / 模型名、"
                "智能体附加提示词、百应用哪个账号等。"
                "**改 API Key 这类敏感项前必须先向用户复述确认。**"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "deepseek_api_key": {"type": "string"},
                    "deepseek_base_url": {"type": "string"},
                    "deepseek_model": {"type": "string"},
                    "default_publish_mode": {"type": "string", "enum": ["parallel", "sequential"]},
                    "agent_extra_prompt": {"type": "string", "description": "附加给智能体的长期要求"},
                    "video_provider": {"type": "string", "enum": ["agnes", "ark", "dashscope"]},
                    "agnes_api_key": {"type": "string"},
                    "agnes_base_url": {"type": "string"},
                    "agnes_model": {"type": "string"},
                    "ark_api_key": {"type": "string"},
                    "ark_model": {"type": "string"},
                    "dashscope_api_key": {"type": "string"},
                    "video_duration": {"type": "integer"},
                    "video_resolution": {"type": "string"},
                    "video_ratio": {"type": "string"},
                    "buyin_account_id": {"type": "string", "description": "选品默认用哪个百应号"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_window",
            "description": "打开某个账号的浏览器窗口（不发布任何东西），方便用户自己看一眼或手动操作。",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_selector": {
                        "type": "object",
                        "description": "选账号，跟 publish 的写法一样",
                        "properties": {
                            "mode": {"type": "string", "enum": ["all", "random", "some"]},
                            "nickname": {"type": "string"},
                            "count": {"type": "integer"},
                        },
                    }
                },
                "required": ["account_selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "install_ffmpeg",
            "description": "下载安装 ffmpeg（约 110MB，用于把多段 AI 视频拼成 15 秒）。没装 ffmpeg 时生成 15 秒视频会失败。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_job",
            "description": "停止指定的任务（也可以停止全部）。停止发布/生成/选品都靠它。",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string", "description": "任务 ID。留空＝停止全部在跑的任务"},
                    "kind": {"type": "string", "enum": ["publish", "generate", "product", "login", "check"], "description": "只停这一类"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_account",
            "description": (
                "新增一个抖音账号：会弹出浏览器窗口让用户扫码，登录后自动入库并抓取昵称头像。"
                "分两类：发布号（抖音创作者中心）和百应号（抖音电商百应达人工作台）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {"type": "string", "description": "备注，可留空"},
                    "kind": {
                        "type": "string",
                        "enum": ["publish", "buyin", "doubao"],
                        "description": (
                            "publish=发布号，登录抖音创作者中心，用来发作品；"
                            "buyin=百应号，登录抖音电商百应达人工作台，用来选品带货；"
                            "doubao=豆包号，登录豆包网页版，用来在网页上生成视频。"
                            "默认 publish。"
                        ),
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_account",
            "description": "从账号库里删除一个账号。必须先得到用户明确同意，并传 confirm=true。",
            "parameters": {
                "type": "object",
                "properties": {
                    "nickname": {"type": "string", "description": "账号昵称（支持部分匹配）"},
                    "account_id": {"type": "string", "description": "账号 id，昵称重复时用"},
                    "confirm": {"type": "boolean", "description": "用户已明确同意删除时传 true"},
                },
                "required": ["confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_accounts",
            "description": "检测账号登录态是否有效，并顺手刷新昵称和头像。",
            "parameters": {
                "type": "object",
                "properties": {"account_selector": ACCOUNT_SELECTOR_SCHEMA},
                "required": ["account_selector"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "merge_accounts",
            "description": (
                "把**同一个抖音号被记成多条**的账号合并成一条（角色取并集："
                "发布+百应+豆包都能保留，登录资料取最全的那条）。"
                "昵称留空＝合并所有重复项；也可以指定某个昵称。"
                "先用 action=list 看看有哪些重复，再合并。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "merge"], "description": "list=查看重复 merge=执行合并"},
                    "nickname": {"type": "string", "description": "只合并这个昵称的重复项；留空＝全部"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_account",
            "description": "修改账号在库里的显示昵称（只影响本地显示）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {"type": "string"},
                    "nickname": {"type": "string", "description": "新的昵称"},
                },
                "required": ["account_id", "nickname"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_all",
            "description": "停止所有正在运行的任务（发布中也一样会中断）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },

    # ---------------- 千川投放（2026-10-27 新加，最高权限） ----------------
    {
        "type": "function",
        "function": {
            "name": "qianchuan",
            "description": (
                "巨量千川·小千川号投放（给自己的作品投放）。"
                "action=run 提交投放任务（可指定 account_id / roi / budget）；"
                "action=list 看任务；action=stop 停任务；"
                "action=accounts 看千川号；action=api_test 测千川开放平台 API。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["run", "list", "stop", "accounts",
                                        "api_test"]},
                    "account_id": {"type": "string",
                                   "description": "千川号 id（不填用第一个可用的）"},
                    "roi": {"type": "number", "description": "净成交 ROI，默认 99"},
                    "budget": {"type": "number", "description": "日预算，默认 300"},
                    "task_id": {"type": "string", "description": "stop 时用"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "qianchuan_big",
            "description": (
                "巨量千川·大千川号（给小千川号的作品投放）。"
                "action=list 看大千川号及其挂的小千川号；"
                "action=add_small 给大千川号添加小千川号"
                "（要 douyin_id + coop_code）；"
                "action=remove_small 移除；action=order 改投放顺序；"
                "action=run 按顺序投放（nicknames 列表）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["list", "add_small", "remove_small",
                                        "order", "run"]},
                    "big_account_id": {"type": "string"},
                    "douyin_id": {"type": "string"},
                    "coop_code": {"type": "string"},
                    "nickname": {"type": "string"},
                    "nicknames": {"type": "array",
                                  "items": {"type": "string"}},
                    "roi": {"type": "number"},
                    "budget": {"type": "number"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fangpin",
            "description": (
                "仿品（按分组跑：目标抖音号 → 抓作品商品 → 豆包生成 → 发布）。"
                "action=list 看分组和进度；action=run 提交；action=stop 停止。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["list", "run", "stop"]},
                    "groups": {
                        "type": "array",
                        "description": "每组的配置",
                        "items": {"type": "object"},
                    },
                    "group_id": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "review",
            "description": (
                "审核台：列出现在待发布的视频卡片；把某条发布到指定发布号（可定时、"
                "可指定文案库/标签库）；删除某条（危险，需要确认）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "publish", "delete"],
                               "description": "list=看列表，publish=发布，delete=删除"},
                    "review_id": {"type": "string", "description": "卡片 id（list 里能看到）"},
                    "publish_account_id": {"type": "string", "description": "发布号 id"},
                    "hour": {"type": "integer", "description": "定时小时（0~23），不填=立即"},
                    "minute": {"type": "integer", "description": "定时分钟（0~59）"},
                    "caption_lib": {"type": "string", "description": "文案库名，如 衣服文案"},
                    "tag_lib": {"type": "string", "description": "标签库名，如 穿搭标签"},
                    "confirm": {"type": "boolean",
                                "description": "删除时必须为 true（用户已确认）"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pickcart",
            "description": (
                "选品车：抓一批选品车商品 / 按分组跑发布 / 停止。"
                "groups 里每组可以指定 doubao、publish、count、prompt、extra_shots（额外到百应截第3、4张图）等。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string",
                               "enum": ["scrape", "state", "run", "stop"],
                               "description": "scrape=抓取，state=看当前批次，run=开始发布，stop=停止"},
                    "buyin_account_id": {"type": "string", "description": "大百应号 id（抓取/额外截图用）"},
                    "limit": {"type": "integer", "description": "抓多少个商品"},
                    "set_id": {"type": "string", "description": "批次 id（不填=最新）"},
                    "groups": {
                        "type": "array",
                        "description": "分组列表",
                        "items": {"type": "object"},
                    },
                    "target_douyin": {"type": "string",
                                      "description": "目标抖音号（取音频用，可不填）"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "qianchuan_authorize",
            "description": "千川：给某个千川分组里的抖音号做「合作达人 + 180 天」授权。",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {"type": "string", "description": "千川号 id"},
                    "group_id": {"type": "string", "description": "千川分组 id"},
                    "auth_type": {"type": "string", "description": "默认 合作达人"},
                    "days": {"type": "integer", "description": "默认 180"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stats",
            "description": "数据报表：去创作者中心抓一次发布号的数据（不填账号=所有发布号）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_ids": {"type": "array", "items": {"type": "string"},
                                    "description": "发布号 id 列表，可留空"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_theme",
            "description": "切换界面主题：dark(深色)/light(浅色)/sepia(护眼)/midnight(午夜)/forest(森林)/sakura(樱花)。",
            "parameters": {
                "type": "object",
                "properties": {
                    "theme": {"type": "string",
                              "enum": ["dark", "light", "sepia", "midnight", "forest", "sakura"]},
                },
                "required": ["theme"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "doubao_quota",
            "description": "豆包今日生成额度：查询各豆包号用了多少次，或把某个号重置为 0。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "reset"],
                               "description": "list=查，reset=清零"},
                    "account_id": {"type": "string", "description": "reset 时要给豆包号 id"},
                },
                "required": ["action"],
            },
        },
    },

]


# --------------------------------------------------------------------------
# 聊天记录
# --------------------------------------------------------------------------
class ChatStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.data: Dict[str, Any] = {"messages": [], "llm": []}
        self.load()

    def load(self) -> None:
        try:
            if config.CHAT_FILE.exists():
                raw = json.loads(config.CHAT_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.data["messages"] = raw.get("messages") or []
                    self.data["llm"] = raw.get("llm") or []
        except Exception:
            pass

    def save(self) -> None:
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = config.CHAT_FILE.with_name(config.CHAT_FILE.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(config.CHAT_FILE)
        except Exception:
            pass

    # ---------------- UI 消息 ----------------
    def add_message(self, role: str, content: str, **extra) -> Dict[str, Any]:
        msg = {
            "id": "m_" + uuid.uuid4().hex[:10],
            "role": role,
            "content": content,
            "ts": time.time(),
        }
        msg.update(extra)
        with self._lock:
            self.data["messages"].append(msg)
            if len(self.data["messages"]) > 400:
                del self.data["messages"][:-400]
            self.save()
        return msg

    def messages(self, since: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self.data["messages"][since:])

    def count(self) -> int:
        with self._lock:
            return len(self.data["messages"])

    # ---------------- 给模型的消息 ----------------
    def append_llm(self, message: Dict[str, Any]) -> None:
        with self._lock:
            self.data["llm"].append(message)
            if len(self.data["llm"]) > 200:
                del self.data["llm"][:-200]
            self.save()

    def llm_window(self) -> List[Dict[str, Any]]:
        with self._lock:
            llm = list(self.data["llm"])
        tail = llm[-config.AGENT_HISTORY_LIMIT:]
        # 不能从一条孤立的 tool 消息开始，会 400
        start = 0
        for i, m in enumerate(tail):
            if m.get("role") == "user":
                start = i
                break
        return [{"role": "system", "content": _build_system_prompt()}] + tail[start:]

    def clear(self) -> None:
        with self._lock:
            self.data = {"messages": [], "llm": []}
            self.save()


# --------------------------------------------------------------------------
# 智能体
# --------------------------------------------------------------------------
class Agent:
    def __init__(self, jobs: JobManager, browsers: BrowserManager) -> None:
        self.jobs = jobs
        self.browsers = browsers
        self.chat = ChatStore()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.running = False
        self.status_text = ""
        self._pending: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------
    def state(self, since: int = 0) -> Dict[str, Any]:
        return {
            "running": self.running,
            "status": self.status_text,
            "total": self.chat.count(),
            "messages": self.chat.messages(since),
        }

    def send(self, text: str, attachments: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        with self._lock:
            if self.running:
                raise AgentError("智能体正在处理上一条指令，请稍等或点停止")
            self.running = True
            self.status_text = "思考中…"
        thread = threading.Thread(
            target=self._run, args=(text or "", attachments or []), name="douyin-agent", daemon=True
        )
        self._thread = thread
        thread.start()
        return {"ok": True, "started": True}

    def stop(self) -> bool:
        if not self.running:
            return False
        self.status_text = "正在停止…"
        self.chat.add_message("system", "⏹ 用户中断了这次对话")
        self.running = False
        return True

    def clear(self) -> None:
        self.chat.clear()

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    @staticmethod
    def _sanitize_llm(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        修补对话历史里的"孤儿 tool_calls"。

        规则：带 tool_calls 的 assistant 消息后面，**必须**紧跟每个 call 对应的
        tool 消息。历史上如果被中断过，就会缺几条，DeepSeek 会直接 400 拒绝，
        而且之后**每次**请求都会失败（用户遇到过"刚才还可以，突然就不行了"）。

        这里给缺失的补一条"被中断"的假结果，把历史修回合法。
        """
        out: List[Dict[str, Any]] = []
        i = 0
        n = len(messages)
        while i < n:
            m = messages[i]
            out.append(m)
            if m.get("role") == "assistant" and m.get("tool_calls"):
                ids = [str(c.get("id") or "") for c in (m.get("tool_calls") or [])]
                answered: Dict[str, Dict[str, Any]] = {}
                j = i + 1
                while j < n and messages[j].get("role") == "tool":
                    answered[str(messages[j].get("tool_call_id") or "")] = messages[j]
                    j += 1
                for cid in ids:
                    if cid in answered:
                        out.append(answered[cid])
                    else:
                        out.append(
                            {
                                "role": "tool",
                                "tool_call_id": cid,
                                "content": '{"ok": false, "error": "（上一次工具调用被中断，没有结果）"}',
                            }
                        )
                i = j
                continue
            i += 1
        return out

    def _run(self, text: str, attachments: List[Dict[str, Any]]) -> None:
        try:
            settings = store.load_settings()
            api_key = (settings.get("deepseek_api_key") or "").strip()
            if not api_key:
                self.chat.add_message(
                    "assistant",
                    "⚠️ 还没配置 DeepSeek API Key。\n\n"
                    "请在「控制台 → 设置」里填入你的 API Key（在 platform.deepseek.com 申请），"
                    "或者设置环境变量 DEEPSEEK_API_KEY 后重启软件。填好之后再说一次就行。",
                )
                return
            base_url = (settings.get("deepseek_base_url") or config.DEEPSEEK_BASE_URL).strip().rstrip("/")
            model = (settings.get("deepseek_model") or config.DEEPSEEK_MODEL).strip()

            self.chat.add_message("user", text, attachments=attachments)
            self.chat.append_llm({"role": "user", "content": self._user_content(text, attachments)})

            finished = False
            for step in range(config.AGENT_MAX_STEPS):
                if not self.running:
                    self.chat.add_message("system", "已中断")
                    return
                self.status_text = "思考中…（第 %d 步）" % (step + 1)
                message = self._chat_completion(base_url, model, api_key, self.chat.llm_window())

                tool_calls = message.get("tool_calls") or []
                if tool_calls:
                    self.chat.append_llm(
                        {
                            "role": "assistant",
                            "content": message.get("content") or "",
                            "tool_calls": tool_calls,
                        }
                    )
                    # 注意：**每个 tool_call 都必须有对应的 tool 消息**，
                    # 哪怕是"被中断"或"工具报错"也要补一条 ——
                    # 少一条，之后所有请求都会被 DeepSeek 用 HTTP 400 拒绝
                    # （报 "insufficient tool messages following tool_calls"）。
                    interrupted = False
                    for call in tool_calls:
                        name = (call.get("function") or {}).get("name") or ""
                        raw_args = (call.get("function") or {}).get("arguments") or "{}"
                        try:
                            args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                        except Exception:
                            args = {}

                        if not self.running or interrupted:
                            result = {"ok": False, "error": "（本次操作被中断，工具没有执行）"}
                            interrupted = True
                        else:
                            self.status_text = "正在执行：%s" % self._tool_label(name)
                            try:
                                result = self._execute(name, args)
                                try:
                                    if isinstance(result, dict) and result.get("ok") is False \
                                            and not result.get("hint"):
                                        result["hint"] = self._tool_hint(name, result)
                                except Exception:
                                    pass
                            except Exception as exc:
                                result = {"ok": False,
                                          "error": "工具执行出错：%s" % exc,
                                          "hint": self._tool_hint(name, {"error": str(exc)})}

                        self.chat.append_llm(
                            {
                                "role": "tool",
                                "tool_call_id": call.get("id") or "",
                                "content": json.dumps(result, ensure_ascii=False)[:8000],
                            }
                        )
                        self.chat.add_message("tool", "", tool={"name": name, "args": args, "result": result})

                    if interrupted:
                        self.chat.add_message("system", "已中断")
                        return
                    continue

                reply = (message.get("content") or "").strip() or "（没有返回内容）"
                self.chat.append_llm({"role": "assistant", "content": reply})
                self.chat.add_message("assistant", reply)
                finished = True
                break

            if not finished:
                self.chat.add_message(
                    "assistant",
                    "这一步做得有点多，先停一下。上面的工具调用记录里能看到已经做到哪一步了，"
                    "你可以继续说「继续」或者告诉我下一步怎么做。",
                )
        except AgentError as exc:
            self.chat.add_message("assistant", "⚠️ %s" % exc)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            self.chat.add_message(
                "assistant",
                "❌ 调用 DeepSeek 接口失败（HTTP %s）。\n%s\n\n"
                "常见原因：API Key 不正确 / 余额不足 / 网络不通。" % (exc.code, detail),
            )
        except urllib.error.URLError as exc:
            self.chat.add_message(
                "assistant", "❌ 连不上 DeepSeek 接口：%s\n请检查网络或代理设置。" % exc.reason
            )
        except Exception as exc:
            self.chat.add_message(
                "assistant", "❌ 出错了：%s\n\n```\n%s\n```" % (exc, traceback.format_exc()[-1200:])
            )
        finally:
            self.running = False
            self.status_text = ""

    # ------------------------------------------------------------------
    # LLM 调用（纯标准库）
    # ------------------------------------------------------------------
    def _chat_completion(
        self, base_url: str, model: str, api_key: str, messages: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        messages = self._sanitize_llm(messages)
        url = base_url + "/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "temperature": config.AGENT_TEMPERATURE,
            "stream": False,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + api_key)
        req.add_header("Accept", "application/json")
        with urllib.request.urlopen(req, timeout=config.AGENT_TIMEOUT) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        choices = body.get("choices") or []
        if not choices:
            raise AgentError("DeepSeek 返回了空结果：%s" % json.dumps(body, ensure_ascii=False)[:300])
        return choices[0].get("message") or {}

    # ------------------------------------------------------------------
    # 工具分发
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 千川 / 大千川 / 仿品（2026-10-27，最高权限）
    # ------------------------------------------------------------------
    def _qc_first_account(self) -> str:
        for a in store.list_accounts(role=getattr(config, "ROLE_QC",
                                                  "qianchuan")):
            if a.get("status") in ("logged_in", "ready"):
                return a["id"]
        for a in store.list_accounts(role=getattr(config, "ROLE_QC",
                                                  "qianchuan")):
            return a["id"]
        return ""

    def _tool_qianchuan(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import qctask

        act = (args.get("action") or "").strip()
        if act == "accounts":
            items = store.list_accounts(role=getattr(config, "ROLE_QC",
                                                     "qianchuan"))
            return {"ok": True, "count": len(items),
                    "accounts": [{"id": a["id"],
                                  "name": a.get("display_name") or a["id"],
                                  "status": a.get("status_text") or a.get("status")}
                                 for a in items]}
        if act == "list":
            tasks = qctask.list_tasks()[:15]
            return {"ok": True, "count": len(tasks),
                    "tasks": [{"id": t.get("id"), "status": t.get("status"),
                               "account": t.get("account_id"),
                               "roi": t.get("roi"), "budget": t.get("budget"),
                               "message": (t.get("message") or "")[:60]}
                              for t in tasks]}
        if act == "stop":
            tid = (args.get("task_id") or "").strip()
            if tid:
                ok = qctask.stop(tid)
                return {"ok": bool(ok), "message": "已停止" if ok else "停不了"}
            n = 0
            for t in qctask.list_tasks():
                if t.get("status") in ("queued", "running"):
                    if qctask.stop(t.get("id")):
                        n += 1
            return {"ok": True, "stopped": n}
        if act == "api_test":
            from core import oceanengine

            return oceanengine.test_connection()
        if act == "run":
            aid = (args.get("account_id") or "").strip() or self._qc_first_account()
            if not aid:
                return {"ok": False, "error": "还没有千川号，先去账号页添加"}
            roi = float(args.get("roi") or config.QC_ROI_DEFAULT)
            budget = float(args.get("budget") or config.QC_BUDGET_DEFAULT)
            t = qctask.create(aid, roi=roi, budget=budget, source="agent")
            return {"ok": True, "task_id": t.get("id"),
                    "message": "已提交千川投放（ROI=%g，预算=%g）" % (roi, budget)}
        return {"ok": False, "error": "action 只能是 run/list/stop/accounts/api_test"}

    def _tool_qianchuan_big(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import qc_big, qctask

        act = (args.get("action") or "").strip()
        big = (args.get("big_account_id") or "").strip()
        if act == "list":
            bigs = store.list_accounts(role=getattr(config, "ROLE_QC_BIG",
                                                    "qc_big"))
            out = []
            for b in bigs:
                out.append({"id": b["id"],
                            "name": b.get("display_name") or b["id"],
                            "status": b.get("status_text") or b.get("status"),
                            "small": qc_big.list_small_of(b["id"])})
            return {"ok": True, "count": len(out), "accounts": out}
        if not big:
            return {"ok": False, "error": "要给 big_account_id（大千川号）"}
        if act == "add_small":
            did = (args.get("douyin_id") or "").strip()
            coop = (args.get("coop_code") or "").strip()
            if not did or not coop:
                return {"ok": False, "error": "douyin_id 和 coop_code 都要给"}
            job = getattr(self, "jobs", None)
            if job is None:
                return {"ok": False, "error": "智能体拿不到任务管理器"}
            res = job.start_qc_big_add(big, did, coop)
            return {"ok": True, "job_id": (res or {}).get("id"),
                    "message": "已开始自动添加小千川号（看运行日志）"}
        if act == "remove_small":
            ok = qc_big.remove_small_record(big, (args.get("nickname") or "").strip())
            return {"ok": bool(ok), "message": "已移除" if ok else "没找到"}
        if act == "order":
            names = [str(x) for x in (args.get("nicknames") or [])]
            ok = qc_big.set_order(big, names)
            return {"ok": bool(ok), "message": "顺序已保存" if ok else "没改动"}
        if act == "run":
            names = [str(x).strip() for x in (args.get("nicknames") or [])
                     if str(x).strip()]
            if not names:
                names = [str(x.get("nickname") or "")
                         for x in qc_big.list_small_of(big)]
                names = [x for x in names if x]
            if not names:
                return {"ok": False, "error": "这个大千川号下还没有小千川号"}
            roi = float(args.get("roi") or config.QC_ROI_DEFAULT)
            budget = float(args.get("budget") or config.QC_BUDGET_DEFAULT)
            ids = []
            for nick in names:
                t = qctask.create(big, roi=roi, budget=budget, source="agent",
                                  kind="big", small_nickname=nick)
                ids.append(t.get("id"))
            return {"ok": True, "task_ids": ids,
                    "message": "已排队 %d 个投放（按顺序）" % len(ids)}
        return {"ok": False, "error": "action 只能是 list/add_small/remove_small/order/run"}

    def _tool_fangpin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        act = (args.get("action") or "").strip()
        jobs = getattr(self, "jobs", None)
        if jobs is None:
            return {"ok": False, "error": "智能体拿不到任务管理器"}
        if act == "list":
            running = []
            for j in jobs.running_jobs():
                running.append({"id": j.id, "kind": j.kind,
                                "status": j.status,
                                "message": (j.message or "")[:60]})
            return {"ok": True, "running": running}
        if act == "stop":
            try:
                jobs.shutdown(force=False)
                return {"ok": True, "message": "已发送停止指令"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:120]}
        if act == "run":
            groups = args.get("groups") or []
            if not isinstance(groups, list) or not groups:
                return {"ok": False, "error": "要给 groups（每组一个对象）"}
            try:
                res = jobs.start_fangpin({"groups": groups}, source="agent")
                return {"ok": True, "result": res,
                        "message": "已提交仿品任务"}
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:160]}
        return {"ok": False, "error": "action 只能是 list/run/stop"}


    # ---------------------------------------------------------------- 审核台
    def _tool_review(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import review as _rv
        act = (args.get("action") or "list").strip()
        if act == "list":
            items = _rv.list_items()
            return {"ok": True, "count": len(items),
                    "items": [{"id": it.get("id"),
                               "publish_id": it.get("publish_id"),
                               "caption_lib": it.get("caption_lib"),
                               "tag_lib": it.get("tag_lib"),
                               "created_at": it.get("created_at")} for it in items[:40]]}
        rid = (args.get("review_id") or "").strip()
        if not rid:
            return {"ok": False, "error": "要给 review_id（先 action=list 看 id）"}
        if act == "delete":
            if not args.get("confirm"):
                return self._ask_confirm("删除审核台这条视频（%s）" % rid,
                                         {"tool": "review",
                                          "args": {"action": "delete", "review_id": rid}})
            stopped = 0
            try:
                stopped = self.jobs.stop_review_card(rid)
            except Exception:
                pass
            ok = _rv.remove(rid)
            return {"ok": bool(ok), "stopped": stopped,
                    "message": "已删除审核台这条视频" if ok else "没找到这条"}
        if act == "publish":
            it = _rv.get(rid)
            if not it:
                return {"ok": False, "error": "审核台里没有这条：%s" % rid}
            pid = (args.get("publish_account_id") or it.get("publish_id") or "").strip()
            if not pid:
                return {"ok": False, "error": "要给 publish_account_id（发布号）"}
            at_ts = 0.0
            hh, mm = args.get("hour"), args.get("minute")
            if hh is not None and str(hh).strip() != "":
                try:
                    import datetime as _dt
                    h = max(0, min(23, int(hh)))
                    m = max(0, min(59, int(mm or 0)))
                    now = _dt.datetime.now()
                    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
                    if target <= now:
                        target += _dt.timedelta(days=1)
                    at_ts = target.timestamp()
                except Exception:
                    at_ts = 0.0
            try:
                cl = (args.get("caption_lib") or "").strip()
                tl = (args.get("tag_lib") or "").strip()
                if cl or tl:
                    _rv.set_fields(rid, caption_lib=cl or it.get("caption_lib", ""),
                                   tag_lib=tl or it.get("tag_lib", ""))
            except Exception:
                pass
            res = self.jobs.start_review_publish(rid, at_ts, pid, source="agent")
            return {"ok": True, "job": (res or {}).get("job"),
                    "scheduled_at": at_ts,
                    "message": "已发布" if not at_ts else "已定时发布"}
        return {"ok": False, "error": "action 只能是 list/publish/delete"}

    # ---------------------------------------------------------------- 选品车
    def _tool_pickcart(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import pickcart as _pc
        act = (args.get("action") or "state").strip()
        if act == "state":
            sets = _pc.list_sets(limit=10)
            latest = _pc.latest() or {}
            return {"ok": True, "sets": [{"id": st.get("id"), "title": st.get("title"),
                                          "count": len(st.get("items") or [])}
                                         for st in sets],
                    "latest": {"id": latest.get("id"),
                               "title": latest.get("title"),
                               "items": len(latest.get("items") or [])}}
        if act == "scrape":
            res = self.jobs.start_pickcart_scrape({
                "buyin_account_id": (args.get("buyin_account_id") or "").strip(),
                "limit": args.get("limit") or 10,
            }, source="agent")
            return {"ok": True, "job": (res or {}).get("job"),
                    "message": "已开始抓选品车"}
        if act == "run":
            groups = args.get("groups") or []
            if not isinstance(groups, list) or not groups:
                return {"ok": False, "error": "要给 groups（每组一个对象）"}
            res = self.jobs.start_pickcart_run({
                "set_id": (args.get("set_id") or "").strip(),
                "buyin_account_id": (args.get("buyin_account_id") or "").strip(),
                "groups": groups,
                "target_douyin": (args.get("target_douyin") or "").strip(),
            })
            return {"ok": True, "job": (res or {}).get("job"),
                    "message": "已开始按分组发布"}
        if act == "stop":
            if not args.get("confirm"):
                return self._ask_confirm("停止选品车任务（强制停止）",
                                         {"tool": "pickcart",
                                          "args": {"action": "stop"}})
            stopped = 0
            try:
                for j in self.jobs.running_jobs():
                    if j.kind in ("pickcart", "pickcart_run", "pipeline"):
                        try:
                            self.jobs.stop(j.id)
                            stopped += 1
                        except Exception:
                            try:
                                j.cancel.set()
                                stopped += 1
                            except Exception:
                                pass
            except Exception:
                pass
            return {"ok": True, "stopped": stopped,
                    "message": "已停止 %d 个选品车/发布任务" % stopped}
        return {"ok": False, "error": "action 只能是 scrape/state/run/stop"}

    # ---------------------------------------------------------------- 千川授权
    def _tool_qianchuan_authorize(self, args: Dict[str, Any]) -> Dict[str, Any]:
        acc = (args.get("account_id") or "").strip()
        if not acc:
            return {"ok": False, "error": "要给千川号 account_id"}
        res = self.jobs.start_qc_authorize({
            "account_id": acc,
            "group_id": (args.get("group_id") or "").strip(),
            "auth_type": (args.get("auth_type") or "合作达人").strip(),
            "days": int(args.get("days") or 180),
        })
        return {"ok": True, "job": (res or {}).get("job"),
                "message": "已开始千川授权（合作达人 / 180 天）"}

    # ---------------------------------------------------------------- 数据报表
    def _tool_stats(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ids = [str(x) for x in (args.get("account_ids") or []) if x]
        res = self.jobs.start_stats(ids or None)
        return {"ok": True, "job": (res or {}).get("job"),
                "message": "已开始抓数据报表"}

    # ---------------------------------------------------------------- 主题
    def _tool_set_theme(self, args: Dict[str, Any]) -> Dict[str, Any]:
        th = (args.get("theme") or "").strip()
        if th not in ("dark", "light", "sepia", "midnight", "forest", "sakura"):
            return {"ok": False, "error": "主题只能是 dark/light/sepia/midnight/forest/sakura"}
        try:
            import json as _json
            f = config.DATA_DIR / "ui.json"
            doc = {}
            if f.is_file():
                try:
                    doc = _json.loads(f.read_text(encoding="utf-8")) or {}
                except Exception:
                    doc = {}
            doc["theme"] = th
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(_json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return {"ok": True, "theme": th,
                "message": "已切换主题为 %s（界面 2 秒内自动跟随）" % th}

    # ---------------------------------------------------------------- 豆包额度
    def _tool_doubao_quota(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import doubaoquota as _dq
        act = (args.get("action") or "list").strip()
        if act == "reset":
            aid = (args.get("account_id") or "").strip()
            if not aid:
                return {"ok": False, "error": "要给豆包号 account_id"}
            if not args.get("confirm"):
                return self._ask_confirm("把豆包号的今日额度清零（%s）" % aid,
                                         {"tool": "doubao_quota",
                                          "args": {"action": "reset", "account_id": aid}})
            _dq.reset(aid)
            return {"ok": True, "message": "已把该豆包号今日额度清零"}
        rows = []
        for a in store.list_accounts():
            if config.ROLE_DOUBAO in (a.get("roles") or []):
                info = _dq.info(a["id"])
                rows.append({"id": a["id"], "name": a.get("display_name"),
                             "text": info["text"], "full": info["full"]})
        return {"ok": True, "items": rows}

    # ---------------------------------------------------------------- 确认卡片
    def _ask_confirm(self, title: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """危险操作：不直接执行，生成一张确认卡片等用户点。"""
        token = uuid.uuid4().hex[:10]
        try:
            self._pending[token] = {"title": title, "payload": payload,
                                    "created_at": time.time()}
        except Exception:
            pass
        try:
            self._append_confirm_message(token, title)
        except Exception:
            pass
        return {"ok": False, "need_confirm": True, "confirm_token": token,
                "message": "这个操作有风险，需要你在聊天里点「确认执行」才会执行：%s" % title}

    def _append_confirm_message(self, token: str, title: str) -> None:
        try:
            self.chat.add_message(
                "assistant",
                "⚠️ 需要你确认：%s\n\n点击下面的「确认执行」或「取消」。" % title,
                confirm_token=token,
            )
        except Exception:
            pass

    def confirm_pending(self, token: str, ok: bool = True) -> Dict[str, Any]:
        """用户点了确认/取消。"""
        it = {}
        try:
            it = self._pending.pop(token, {}) or {}
        except Exception:
            it = {}
        if not it:
            return {"ok": False, "error": "这个确认已经失效了"}
        if not ok:
            return {"ok": True, "cancelled": True, "message": "已取消，没有执行"}
        pl = it.get("payload") or {}
        tool = str(pl.get("tool") or "")
        cargs = dict(pl.get("args") or {})
        cargs["confirm"] = True
        cargs["_user_confirmed"] = True
        res = self._execute(tool, cargs)
        return {"ok": True, "result": res}

    def _execute(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        fn = getattr(self, "_tool_" + name, None)
        if fn is None:
            return {"ok": False, "error": "未知工具：%s" % name}
        try:
            return fn(args or {})
        except Exception as exc:
            return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    def _tool_one_click_video(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """一键成片：商品链接 → 百应截图 → 豆包生成 → 发布。"""
        url = (args.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "要给我一个商品链接"}

        # 没指定账号就按角色挑第一个能用的
        def _first(role: str) -> str:
            try:
                for a in store.list_accounts():
                    if role in (a.get("roles") or []) and a.get("status") == "ready":
                        return a["id"]
                for a in store.list_accounts():
                    if role in (a.get("roles") or []):
                        return a["id"]
            except Exception:
                pass
            return ""

        pub = (args.get("publish_account_id") or "").strip() or _first(config.ROLE_PUBLISH)
        buy = (args.get("buyin_account_id") or "").strip() or _first(config.ROLE_BUYIN)
        dou = (args.get("doubao_account_id") or "").strip() or _first(config.ROLE_DOUBAO)
        miss = [n for n, v in (("发布账号", pub), ("百应账号", buy), ("豆包账号", dou)) if not v]
        if miss:
            return {"ok": False,
                    "error": "这几个角色还没有账号：%s。先去账号库添加（＋发布/＋百应/＋豆包）。"
                             % "、".join(miss)}
        try:
            res = self.jobs.start_pipeline({
                "url": url,
                "cart": bool(args.get("cart", True)),
                "prompt": (args.get("prompt") or "").strip(),
                "publish_account_id": pub,
                "buyin_account_id": buy,
                "doubao_account_id": dou,
            }, source="agent")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "job_id": res.get("id"),
                "message": "一键成片已开始：百应截图 → 豆包生成 → 发布作品。"
                           "这个过程要几分钟（豆包生成慢），跑完我会知道结果。"}

    def _tool_manage_tag_pool(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """管理标签库（一键成片里「随机选 5 个」的素材来源）。"""
        from core import tagpool

        action = (args.get("action") or "list").strip()
        if action == "list":
            tags = tagpool.list_tags()
            return {"ok": True, "count": len(tags), "tags": tags,
                    "message": "标签库当前 %d 个词：%s"
                               % (len(tags), "、".join(tags[:30]))}

        if action == "add":
            raw = args.get("tags")
            if not raw:
                return {"ok": False, "error": "要加哪些标签？"}
            before = len(tagpool.list_tags())
            tags = tagpool.add(raw)
            return {"ok": True, "count": len(tags), "added": len(tags) - before,
                    "tags": tags,
                    "message": "已加进标签库，现在共 %d 个词（新增 %d 个）"
                               % (len(tags), len(tags) - before)}

        if action == "remove":
            tag = (args.get("tag") or "").strip()
            if not tag and args.get("tags"):
                raw = args.get("tags")
                tag = (raw[0] if isinstance(raw, list) and raw else str(raw)).strip()
            if not tag:
                return {"ok": False, "error": "要删哪个标签？"}
            tags = tagpool.remove(tag)
            return {"ok": True, "count": len(tags), "tags": tags,
                    "message": "已从标签库删掉「%s」，现在剩 %d 个" % (tag, len(tags))}

        if action == "set":
            raw = args.get("tags") or []
            tags = tagpool.set_tags(raw)
            return {"ok": True, "count": len(tags), "tags": tags,
                    "message": "标签库已整体替换成 %d 个词" % len(tags)}

        if action == "reset":
            tags = tagpool.reset()
            return {"ok": True, "count": len(tags), "tags": tags,
                    "message": "标签库已恢复默认（%d 个通用词）" % len(tags)}

        return {"ok": False, "error": "不认识的操作：%s" % action}

    def _tool_picks(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        选品：爬百应选品广场，按销量排序。

        注意：**提交完就返回**，不等它跑完 ——
        爬选品要开浏览器、搜索、翻卡片，得跑几分钟，
        智能体没必要卡在那里等（结果会显示在「选品」页）。
        """
        prompt = (args.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "要告诉我选什么品类，比如「女童秋装」"}
        top = int(args.get("top") or 20)
        res = self.jobs.start_picks(
            {"prompt": prompt, "top": top,
             "account_id": (args.get("account_id") or "").strip()},
            source="agent")
        return {
            "ok": True,
            "job_id": res.get("id"),
            "count": top,
            "message": "已开始抓取「%s」，按销量排序取前 %d 个。"
                       "抓完会显示在「选品」页，你也可以稍后问我结果。"
                       % (prompt, top),
        }

    def _tool_picks_schedule(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """设置/查询每天定时抓选品（软件没开也会跑）。"""
        from core import picks as picks_store
        from core import picksched

        if args:
            sc = picks_store.set_schedule(
                enabled=bool(args.get("enabled", True)),
                time=(args.get("time") or "08:30"),
                prompt=(args.get("prompt") or "").strip(),
                top=int(args.get("top") or 20),
            )
            if not sc.get("enabled"):
                picksched.remove()
                return {"ok": True, "message": "已关闭定时抓取", "schedule": sc}
            if not (sc.get("prompt") or "").strip():
                return {"ok": False, "error": "开了定时抓取，但没说要抓什么品类"}
            r = picksched.sync_to_settings()
            return {"ok": bool(r.get("ok")), "message": r.get("message"), "schedule": sc}
        sc = picks_store.schedule()
        return {"ok": True, "schedule": sc, "task": picksched.status()}



    @staticmethod
    def _tool_label(name: str) -> str:
        return {
            "list_accounts": "查询账号",
            "list_uploads": "查询素材",
            "get_status": "查询任务状态",
            "publish": "发布作品",
        "manage_tag_pool": "管理标签库",
        "one_click_video": "一键成片",
            "add_account": "新增账号",
            "delete_account": "删除账号",
            "check_accounts": "检测账号",
            "rename_account": "修改昵称",
            "merge_accounts": "合并同名账号",
            "stop_all": "停止任务",
            "generate_video": "AI 生成视频",
            "extract_product": "百应选品",
            "manage_media": "素材库管理",
            "doubao_video": "豆包网页版生成",
            "check_update": "检查更新",
            "manage_faq": "常用问题",
            "export_diag": "导出诊断包",
            "manage_templates": "文案模板库",
            "write_copy": "AI 写文案",
            "get_settings": "读取设置",
            "update_settings": "修改设置",
            "open_window": "打开窗口",
            "install_ffmpeg": "安装 ffmpeg",
            "stop_job": "停止任务",
            "qianchuan": "千川投放",
            "qianchuan_big": "大千川投放",
            "fangpin": "仿品",
        }.get(name, name)

    # ------------------------------------------------------------------
    # 工具实现
    # ------------------------------------------------------------------
    def _tool_list_accounts(self, args: Dict[str, Any]) -> Dict[str, Any]:
        accounts = store.list_accounts()
        return {
            "ok": True,
            "count": len(accounts),
            "accounts": [
                {
                    "id": a["id"],
                    "nickname": a["display_name"],
                    "status": a["status_text"],
                    "has_avatar": bool(a.get("avatar_url")),
                    "last_publish_at": a.get("last_publish_at") or 0,
                }
                for a in accounts
            ],
        }

    def _tool_list_uploads(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import media as media_mod

        want = (args.get("kind") or "").strip()
        source = (args.get("source") or media_mod.SOURCE_UPLOAD).strip()
        if source not in media_mod.SOURCES:
            source = media_mod.SOURCE_UPLOAD
        items = media_mod.list_media(kind=want, source=source, limit=60)
        files = [
            {
                "file": it.get("rel_path"),
                "name": it.get("name"),
                "kind": it.get("kind"),
                "size_mb": round(it.get("size", 0) / 1048576, 2),
                "size_text": it.get("size_text"),
                "dimension": it.get("dimension"),
                "big_enough": it.get("big_enough"),
                "source": it.get("source"),
            }
            for it in items
        ]
        return {"ok": True, "count": len(files), "source": source, "files": files}

    # ------------------------------------------------------------------
    # AI 写文案
    # ------------------------------------------------------------------
    def _tool_write_copy(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import copywriter, media

        files = [str(x) for x in (args.get("files") or []) if x]
        if not files:
            try:
                recent = media.list_media(media.SOURCE_UPLOAD)[:1]
                files = [it.get("name") for it in recent if it.get("name")]
            except Exception:
                files = []
        res = copywriter.generate(files=files, cart=str(args.get("cart") or ""),
                                  hint=str(args.get("hint") or ""), use_ai=True,
                                  analyze_video=True)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "生成失败"}
        return {
            "ok": True,
            "title": res.get("title"),
            "caption": res.get("caption"),
            "tags": res.get("tags") or [],
            "source": res.get("source"),
            "note": res.get("note") or "",
            "notice": "把这套标题/描述/标签**分条念给用户**，并说明可以直接点「发布」发出去。",
        }

    # ------------------------------------------------------------------
    # 文案/标题模板库
    # ------------------------------------------------------------------
    def _tool_manage_templates(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import templates as tpl

        action = (args.get("action") or "list").strip()
        if action == "list":
            items = tpl.list_templates(kind=(args.get("kind") or "").strip(),
                                       category=(args.get("category") or "").strip())
            return {
                "ok": True,
                "count": len(items),
                "categories": tpl.categories(),
                "items": [{"index": i, "id": it.get("id"),
                           "kind": tpl.KIND_LABELS.get(it.get("kind"), it.get("kind")),
                           "category": it.get("category"), "text": it.get("text"),
                           "used": it.get("used") or 0}
                          for i, it in enumerate(items, 1)],
                "notice": "模板里的 {商品名} {卖点} 这类占位符，用的时候替换成实际内容。",
            }
        if action == "add":
            try:
                item = tpl.add_template(args.get("text") or "",
                                        kind=(args.get("kind") or "title"),
                                        category=(args.get("category") or "通用"))
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "added": item.get("text"),
                    "kind": tpl.KIND_LABELS.get(item.get("kind"), ""),
                    "category": item.get("category"),
                    "notice": "已存进模板库（%s / %s）" % (
                        tpl.KIND_LABELS.get(item.get("kind"), ""), item.get("category"))}
        if action == "remove":
            ok = tpl.remove_template(tpl_id=str(args.get("id") or ""),
                                     text=str(args.get("text") or ""),
                                     index=int(args.get("index") or 0))
            if not ok:
                return {"ok": False, "error": "没找到要删的模板，先用 action=list 看看"}
            return {"ok": True, "notice": "已从模板库删掉。"}
        return {"ok": False, "error": "action 只能是 list / add / remove"}

    # ------------------------------------------------------------------
    # 诊断包
    # ------------------------------------------------------------------
    def _tool_export_diag(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import diag
        from core.runner import RUNNER

        self.chat.add_message("system", "⏳ 正在收集日志、页面截图和配置，生成诊断包…")
        info = diag.export(reason=(args.get("note") or "").strip())
        tmp = info["tmp"]
        try:
            notes = RUNNER.run(diag._capture_browsers(tmp))
        except Exception as exc:
            notes = ["截图失败（不影响其它内容）：%s" % exc]
        diag.add_browser_capture(tmp, notes or [])
        out = diag.make_zip(tmp, info["items"])
        return {
            "ok": True,
            "path": str(out),
            "name": out.name,
            "size": out.stat().st_size,
            "notice": "诊断包已生成：%s\n里面包含日志、页面截图、DOM 快照和**已脱敏**的配置"
                      "（API Key 打码了，可以放心发）。\n把这个文件直接发给维护者即可。"
                      % out.name,
        }

    # ------------------------------------------------------------------
    # 常用问题
    # ------------------------------------------------------------------
    def _tool_manage_faq(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import faq

        action = (args.get("action") or "list").strip()
        if action == "list":
            items = faq.list_faq()
            return {
                "ok": True,
                "count": len(items),
                "items": [{"index": i, "id": it.get("id"), "text": it.get("text")}
                          for i, it in enumerate(items, 1)],
            }
        if action == "add":
            try:
                item = faq.add_faq(args.get("text") or "")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "added": item.get("text"), "total": len(faq.list_faq()),
                    "notice": "已加进「常用问题」，界面上点它就能直接填入。"}
        if action == "remove":
            ok = faq.remove_faq(faq_id=str(args.get("id") or ""),
                                text=str(args.get("text") or ""),
                                index=int(args.get("index") or 0))
            if not ok:
                return {"ok": False, "error": "没找到要删的那条，可以先用 action=list 看看有哪些"}
            return {"ok": True, "total": len(faq.list_faq()), "notice": "已从「常用问题」里删掉。"}
        return {"ok": False, "error": "action 只能是 list / add / remove"}

    # ------------------------------------------------------------------
    # 检查更新
    # ------------------------------------------------------------------
    def _tool_check_update(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import updater

        channel = (args.get("channel") or "").strip()
        do_install = args.get("install")
        if do_install is None:
            do_install = True

        info = updater.check(channel=channel)
        if not info.get("ok"):
            return {"ok": False, "error": info.get("error") or "检查更新失败"}

        if not info.get("has_update"):
            return {
                "ok": True,
                "has_update": False,
                "local": info["local"],
                "remote": info["remote"],
                "channel": updater.channel_name(info.get("channel", "")),
                "notice": "已经是最新版（v%s），不用更新。" % info["local"],
            }

        base = {
            "ok": True,
            "has_update": True,
            "local": info["local"],
            "remote": info["remote"],
            "notes": info.get("notes") or "",
            "channel": updater.channel_name(info.get("channel", "")),
        }
        if not do_install:
            base["notice"] = "有新版本 v%s（当前 v%s）。要装的话告诉我一声。" % (info["remote"], info["local"])
            return base

        self.chat.add_message("system", "⏳ 正在下载 v%s 并安装，完成后软件会自动重启…" % info["remote"])
        try:
            zip_path = updater.download(info["download_url"], expect_sha256=info.get("sha256", ""))
            result = updater.apply_update(zip_path)
        except updater.UpdateError as exc:
            return {"ok": False, "error": str(exc)}

        base["installed"] = True
        base["will_restart"] = bool(result.get("need_restart"))
        base["notice"] = (
            "新版 v%s 已经下载好，程序**马上会自动关闭并完成替换**，"
            "完成后会自动重新打开。你的账号、登录态、API Key、素材、链接库都会保留。"
            % info["remote"]
        )
        return base

    # ------------------------------------------------------------------
    # 豆包网页版生成视频
    # ------------------------------------------------------------------
    def _tool_doubao_video(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.doubao_web import DoubaoError, pick_account

        prompt = (args.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "提示词不能为空"}

        images = args.get("images") or []
        if isinstance(images, str):
            images = [images]
        images = [self._abs_upload(p) for p in images if str(p).strip()]
        if not images:
            images = [self._abs_upload(p) for p in self._latest_attachment_files("image") if p]

        try:
            account = pick_account((args.get("account_id") or "").strip())
        except DoubaoError as exc:
            return {"ok": False, "error": str(exc)}

        req = {"prompt": prompt, "images": images[:1], "account_id": account["id"]}
        job_info = self.jobs.start_doubao_video(req, source="agent")
        job_id = job_info["id"]
        self.chat.add_message(
            "system",
            "⏳ 正在用豆包网页版生成视频，可能要几分钟，请稍等…",
        )

        while True:
            if not self.running:
                self.jobs.stop(job_id)
                return {"ok": False, "error": "用户中断了这次生成"}
            job = self.jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": "豆包生成任务丢了"}
            self.status_text = "豆包网页版生成中…%d%%  %s" % (job.progress, job.message or "")
            if job.status in ("success", "failed", "stopped"):
                if job.status == "success" and job.result:
                    r = job.result
                    return {
                        "ok": True,
                        "file": r.get("rel_path"),
                        "name": r.get("name"),
                        "size_mb": round((r.get("size") or 0) / 1048576, 2),
                        "from": "豆包网页版",
                        "notice": (
                            "豆包网页版的视频已经生成并存进素材库了。"
                            "要发到抖音就把 file 传给 publish 的 files。"
                        ),
                    }
                return {"ok": False, "error": job.message or "豆包生成失败"}
            time.sleep(2.0)

    # ------------------------------------------------------------------
    # 素材库管理（增 / 删 / 改 / 查 / 导入）
    # ------------------------------------------------------------------
    def _tool_manage_media(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core import media as media_mod

        action = (args.get("action") or "list").strip().lower()
        source = (args.get("source") or media_mod.SOURCE_UPLOAD).strip()
        if source not in media_mod.SOURCES:
            return {"ok": False, "error": "source 只能是 upload（素材库）/ gen（生成结果）/ all"}
        kind = (args.get("kind") or "").strip()
        confirm = bool(args.get("confirm"))

        if action in ("list", "查看", "查询"):
            items = media_mod.list_media(kind=kind, source=source, limit=100)
            return {
                "ok": True,
                "action": "list",
                "source": source,
                "count": len(items),
                "items": [
                    {
                        "name": i["name"],
                        "source": i["source"],
                        "kind": i["kind"],
                        "size_text": i["size_text"],
                        "dimension": i.get("dimension"),
                        "big_enough": i.get("big_enough"),
                        "time": i.get("time_text"),
                    }
                    for i in items
                ],
            }

        if action in ("delete", "删除", "remove"):
            names = args.get("names") or []
            if isinstance(names, str):
                names = [n for n in re.split(r"[,，\n]", names) if n.strip()]
            names = [str(n).strip() for n in names if str(n).strip()]

            if not names:
                # 没点名文件 = 按条件批量删，这种必须确认
                if not confirm:
                    candidates = media_mod.list_media(kind=kind, source=source, limit=100)
                    return {
                        "ok": False,
                        "need_confirm": True,
                        "error": (
                            "你没指定具体文件，这会按条件批量删除 %d 个素材。"
                            "请先向用户复述清楚要删什么，得到同意后再调用一次并带上 confirm=true。"
                            % len(candidates)
                        ),
                        "will_delete": [c["name"] for c in candidates],
                    }
                result = media_mod.clear_media(kind=kind, source=source)
            else:
                result = media_mod.delete_media(names, source=source)
            return {
                "ok": True,
                "action": "delete",
                "deleted": [d["name"] for d in result["deleted"]],
                "count": result["count"],
                "not_found": result["missing"],
                "notice": "已移进回收站（data/trash/media），不是永久删除",
            }

        if action in ("clear", "清空"):
            if not confirm:
                candidates = media_mod.list_media(kind=kind, source=source, limit=100)
                return {
                    "ok": False,
                    "need_confirm": True,
                    "error": (
                        "清空素材库是危险操作，必须先向用户确认。"
                        "当前会清掉 %d 个素材，确认后用 confirm=true 再调用一次。"
                        % len(candidates)
                    ),
                    "will_delete": [c["name"] for c in candidates],
                }
            result = media_mod.clear_media(kind=kind, source=source)
            return {
                "ok": True,
                "action": "clear",
                "count": result["count"],
                "deleted": [d["name"] for d in result["deleted"]],
                "notice": "已移进回收站（data/trash/media）",
            }

        if action in ("rename", "改名", "重命名"):
            try:
                item = media_mod.rename_media(
                    args.get("old_name") or args.get("name") or "",
                    args.get("new_name") or "",
                    source=source,
                )
            except media_mod.MediaError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "action": "rename", "item": item}

        if action in ("scan", "扫描", "找视频", "查找"):
            from core import media as media_mod2

            found = media_mod2.scan_downloads(hours=int(args.get("hours") or 24), limit=10)
            if not found:
                return {
                    "ok": True,
                    "action": "scan",
                    "found": [],
                    "notice": "最近 24 小时没在下载目录里找到视频/图片。"
                    "如果豆包确实下载过，看看是不是存到别的地方了。",
                }
            imported = []
            for it in found:
                try:
                    item = media_mod2.import_local(it["path"], source=media_mod.SOURCE_UPLOAD)
                    imported.append({"name": item["name"], "rel_path": item["rel_path"],
                                     "kind": item["kind"], "size_text": item["size_text"]})
                except Exception as exc:
                    imported.append({"error": "%s：%s" % (it["name"], exc)})
            return {
                "ok": True,
                "action": "scan",
                "scanned": [f["name"] for f in found],
                "imported": imported,
                "notice": "已把下载目录里最近的视频/图片收进素材库，可以直接拿去发布。",
            }

        if action in ("import_local", "本地导入", "收进素材库"):
            try:
                item = media_mod.import_local(
                    args.get("path") or args.get("url") or "",
                    source=source if source != media_mod.SOURCE_ALL else media_mod.SOURCE_UPLOAD,
                    name=args.get("new_name") or "",
                )
            except media_mod.MediaError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "action": "import_local", "item": item,
                    "notice": "已收进素材库（按文件真实类型自动改名）"}

        if action in ("import", "添加", "add", "download", "下载"):
            try:
                item = media_mod.import_from_url(
                    args.get("url") or "",
                    source=source if source != media_mod.SOURCE_ALL else media_mod.SOURCE_UPLOAD,
                    name=args.get("new_name") or args.get("name") or "",
                )
            except media_mod.MediaError as exc:
                return {"ok": False, "error": str(exc)}
            return {
                "ok": True,
                "action": "import",
                "item": item,
                "notice": "已抓进素材库，可以直接用来发布或生成视频",
            }

        return {
            "ok": False,
            "error": "action 只能是 list / delete / rename / import / clear，收到：%s" % action,
        }

    def _tool_get_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        jobs = self.jobs.list_jobs(limit=20)
        running = [j for j in jobs if j["status"] in ("pending", "running")]
        return {
            "ok": True,
            "running_count": len(running),
            "running": [
                {
                    "nickname": j["nickname"],
                    "type": j.get("post_type_text"),
                    "mode": j.get("publish_mode_text"),
                    "progress": j["progress"],
                    "message": j["message"],
                }
                for j in running
            ],
            "recent": [
                {"nickname": j["nickname"], "status": j["status_text"], "message": j["message"]}
                for j in jobs[:8]
            ],
        }

    def _tool_publish(self, args: Dict[str, Any]) -> Dict[str, Any]:
        selector = args.get("account_selector") or {}
        ids = self._resolve_accounts(selector)
        if not ids:
            return {
                "ok": False,
                "error": "没有匹配到任何账号。请先调用 list_accounts 看看账号库里有什么，再让用户确认。",
            }

        post_type = (args.get("post_type") or config.POST_VIDEO).strip()
        if post_type not in config.POST_TYPES:
            return {"ok": False, "error": "post_type 只能是 video / image / text"}

        raw_files = args.get("files") or []
        if isinstance(raw_files, str):
            raw_files = [raw_files]
        if not raw_files:
            raw_files = self._latest_attachment_files(post_type)

        paths: List[str] = []
        upload_root = config.UPLOAD_DIR.resolve()
        for item in raw_files:
            p = Path(str(item))
            if not p.is_absolute():
                p = config.ROOT / p
            try:
                p = p.resolve()
            except Exception:
                continue
            if p.is_file() and upload_root in p.parents:
                paths.append(str(p))

        if post_type == config.POST_VIDEO and len(paths) != 1:
            return {
                "ok": False,
                "error": "视频作品需要 1 个视频文件。当前可用素材：%s。"
                % (self._tool_list_uploads({}).get("files") or "没有素材"),
            }
        if post_type == config.POST_IMAGE and not (config.IMAGE_MIN <= len(paths) <= config.IMAGE_MAX):
            return {
                "ok": False,
                "error": "图文作品需要 %d~%d 张图片，现在只有 %d 张。可用素材：%s"
                % (
                    config.IMAGE_MIN,
                    config.IMAGE_MAX,
                    len(paths),
                    [f["file"] for f in self._tool_list_uploads({"kind": "image"}).get("files", [])][:10],
                ),
            }

        mode = (args.get("publish_mode") or "").strip()
        if mode not in config.PUBLISH_MODES:
            mode = store.load_settings().get("default_publish_mode") or config.MODE_PARALLEL

        tags = args.get("tags") or []
        if isinstance(tags, str):
            tags = [t for t in tags.replace("，", ",").split(",")]
        tags = [str(t).strip().lstrip("#") for t in tags if str(t).strip()]

        # 封面：可以是素材库里的图片文件名，也可以是本地绝对路径
        cover_path = ""
        cover_arg = (args.get("cover") or "").strip()
        cover_note = ""
        if cover_arg:
            cand = Path(cover_arg)
            if cand.is_file():
                cover_path = str(cand)
            else:
                # 当作素材库里的文件名找
                from core import media as media_mod

                name = cover_arg.replace("\\", "/").split("/")[-1]
                for base in (config.UPLOAD_DIR, config.GEN_DIR):
                    p2 = Path(base) / name
                    if p2.is_file():
                        cover_path = str(p2)
                        break
                if not cover_path:
                    hit = media_mod.find_media(name) if hasattr(media_mod, "find_media") else None
                    if isinstance(hit, dict) and hit.get("path"):
                        cover_path = hit["path"]
            if cover_path:
                cover_note = "封面已指定：%s" % Path(cover_path).name
            else:
                cover_note = ("⚠ 没找到你指定的封面图「%s」，这次按抖音默认（自己抽帧）发布"
                              % cover_arg[:40])

        result = self.jobs.start_publish(
            account_ids=ids,
            files=paths,
            post_type=post_type,
            title=(args.get("title") or "").strip(),
            caption=(args.get("caption") or "").strip(),
            tags=tags,
            mode=mode,
            cart=(args.get("cart_product") or "").strip(),
            cover=cover_path,
            source="agent",
        )
        names = []
        for aid in ids:
            acc = store.get_account(aid)
            if acc:
                names.append(acc["display_name"])
        return {
            "ok": True,
            "queued": result["count"],
            "mode": config.PUBLISH_MODE_LABELS.get(mode, mode),
            "cover": cover_note,
            "post_type": config.POST_TYPE_LABELS.get(post_type, post_type),
            "accounts": names,
            "files": [Path(p).name for p in paths],
            "cart_product": (args.get("cart_product") or "").strip() or None,
            "notice": "任务已提交，浏览器窗口马上会打开去操作抖音。可以在任务面板看进度。",
        }

    # ------------------------------------------------------------------
    # 百应选品
    # ------------------------------------------------------------------
    def _tool_extract_product(self, args: Dict[str, Any]) -> Dict[str, Any]:
        keyword = (args.get("keyword") or "").strip()
        url = (args.get("url") or "").strip()
        if not keyword and not url:
            return {"ok": False, "error": "要么给 keyword（在选品广场搜索），要么给 url（商品链接）"}

        from core.buyin import BuyinError, pick_account

        try:
            account = pick_account("")
        except BuyinError as exc:
            return {"ok": False, "error": str(exc)}

        req = {
            "keyword": keyword,
            "url": url,
            "top": int(args.get("top") or 0),
            "download": True,
            "image_limit": int(args.get("image_limit") or 5),
            "account_id": account["id"],
        }
        job_info = self.jobs.start_product(req, source="agent")
        job_id = job_info["id"]
        self.chat.add_message(
            "system",
            "⏳ 正在打开百应%s，可能要一两分钟（百应页面比较重）"
            % ("按链接取商品" if url else "搜索商品「%s」" % keyword),
        )

        while True:
            if not self.running:
                self.jobs.stop(job_id)
                return {"ok": False, "error": "用户中断了这次选品"}
            job = self.jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": "选品任务丢了"}
            self.status_text = "百应选品中…%d%%  %s" % (job.progress, job.message or "")
            if job.status in ("success", "failed", "stopped"):
                if job.status == "success" and job.result:
                    r = job.result
                    if r.get("items"):
                        from core import links as links_mod

                        return {
                            "ok": True,
                            "keyword": r.get("keyword"),
                            "count": r.get("count"),
                            "下载图片数": r.get("downloaded"),
                            "商品": [
                                {
                                    "title": (one.get("title") or "")[:40],
                                    "url": one.get("url"),
                                    "price": one.get("price"),
                                    "图片": [f.get("rel_path") for f in (one.get("files") or [])],
                                }
                                for one in r["items"]
                            ],
                            "链接库条数": len(links_mod.list_links()),
                            "notice": "每个商品的主图都进素材库了，链接也都存进链接库（界面上可以复制）。"
                            "要发布就把图片路径传给 publish；要挂购物车就把某个 url 传给 cart_product。",
                        }
                    return {
                        "ok": True,
                        "title": r.get("title"),
                        "price": r.get("price"),
                        "url": r.get("url"),
                        "images": (r.get("images") or [])[:8],
                        "files": [f.get("rel_path") for f in (r.get("files") or [])],
                        "downloaded": r.get("downloaded", 0),
                        "candidates": [
                            {"title": c.get("title"), "url": c.get("url")}
                            for c in (r.get("candidates") or [])[:6]
                        ],
                        "notice": (
                            "商品信息已提取，图片也存进素材库了。"
                            "要生成视频就把 images 里的公网地址或 files 里的路径传给 generate_video；"
                            "要挂购物车就把 url 传给 publish 的 cart_product。"
                        ),
                    }
                return {"ok": False, "error": job.message or "选品失败"}
            time.sleep(1.5)

    def _tool_add_account(self, args: Dict[str, Any]) -> Dict[str, Any]:
        kind = (args.get("kind") or config.ROLE_PUBLISH).strip()
        if kind not in config.ROLES:
            kind = config.ROLE_PUBLISH
        result = self.jobs.start_login(note=(args.get("note") or "").strip(), kind=kind)
        label = "百应号（达人工作台）" if kind == config.ROLE_BUYIN else "发布号（抖音创作者中心）"
        return {
            "ok": True,
            "kind": kind,
            "job_id": result["job"]["id"],
            "account_id": result["account"]["id"],
            "notice": "已经弹出浏览器窗口，请让用户用抖音 App 扫码登录%s，"
            "登录成功后会自动记录昵称和头像。" % label,
        }

    # ------------------------------------------------------------------
    # 设置读写
    # ------------------------------------------------------------------
    _SETTING_KEYS = (
        "deepseek_api_key", "deepseek_base_url", "deepseek_model",
        "default_publish_mode", "agent_extra_prompt",
        "video_provider", "video_duration", "video_resolution", "video_ratio",
        "agnes_api_key", "agnes_base_url", "agnes_model",
        "ark_api_key", "ark_base_url", "ark_model",
        "dashscope_api_key", "dashscope_base_url",
        "dashscope_model_i2v", "dashscope_model_t2v",
        "buyin_account_id", "cart_enabled_by_default",
    )
    _SECRET_KEYS = ("deepseek_api_key", "agnes_api_key", "ark_api_key", "dashscope_api_key")

    def _tool_get_settings(self, args: Dict[str, Any]) -> Dict[str, Any]:
        raw = store.load_settings()
        out = {}
        for k in self._SETTING_KEYS:
            if k in self._SECRET_KEYS:
                v = (raw.get(k) or "").strip()
                out[k] = ("已配置 ****" + v[-4:]) if v else "（未配置）"
            else:
                out[k] = raw.get(k, "")
        # 最常用的几个也翻译成人话
        out["_默认发布模式"] = config.PUBLISH_MODE_LABELS.get(
            raw.get("default_publish_mode", ""), raw.get("default_publish_mode", "")
        )
        out["_默认视频供应商"] = raw.get("video_provider", "")
        return {"ok": True, "settings": out}

    def _tool_update_settings(self, args: Dict[str, Any]) -> Dict[str, Any]:
        patch = {}
        for k, v in (args or {}).items():
            if k in self._SETTING_KEYS and v is not None:
                patch[k] = v
        if not patch:
            return {"ok": False, "error": "没有可更新的设置项。可用项：%s" % "、".join(self._SETTING_KEYS)}

        # 改 Key 属于敏感操作，先确认
        touches_secret = [k for k in patch if k in self._SECRET_KEYS and str(patch[k]).strip()]
        if touches_secret and not args.get("confirm"):
            return {
                "ok": False,
                "need_confirm": True,
                "error": (
                    "你要修改这些敏感项：%s。请先向用户复述一遍（别把完整 Key 打出来），"
                    "得到同意后再带 confirm=true 调一次。" % "、".join(touches_secret)
                ),
            }

        settings = store.save_settings(patch)
        changed = [k for k in patch]
        return {
            "ok": True,
            "changed": changed,
            "notice": "设置已保存",
            "当前默认发布模式": config.PUBLISH_MODE_LABELS.get(
                settings.get("default_publish_mode", ""), ""
            ),
            "当前默认视频供应商": settings.get("video_provider", ""),
        }

    # ------------------------------------------------------------------
    # 打开窗口 / 装 ffmpeg / 停任务
    # ------------------------------------------------------------------
    def _tool_open_window(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ids = self._resolve_accounts(args.get("account_selector") or {})
        if not ids:
            return {"ok": False, "error": "没匹配到账号，先 list_accounts 看看"}
        opened = []
        for aid in ids[:3]:            # 最多开 3 个，别一下弹一堆
            job = self.jobs.start_open(aid)
            acc = store.get_account(aid)
            if job:
                opened.append({"account": acc["display_name"] if acc else aid, "job_id": job["id"]})
        return {
            "ok": True,
            "opened": opened,
            "count": len(opened),
            "notice": "浏览器窗口已经打开了，可以自己操作；点「停止运行」能关掉。",
        }

    def _tool_install_ffmpeg(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.video_gen import find_ffmpeg

        if find_ffmpeg():
            return {"ok": True, "already": True, "notice": "ffmpeg 已经装好了，不用再装"}
        job = self.jobs.start_ffmpeg_install()
        return {
            "ok": True,
            "job_id": (job or {}).get("id"),
            "notice": "已开始下载 ffmpeg（约 110MB，要几分钟），进度看「控制台 → 任务与日志」。",
        }

    def _tool_stop_job(self, args: Dict[str, Any]) -> Dict[str, Any]:
        job_id = (args.get("job_id") or "").strip()
        kind = (args.get("kind") or "").strip()
        stopped = []
        for j in self.jobs.list_jobs(limit=50):
            if j["status"] not in ("pending", "running"):
                continue
            if job_id and j["id"] != job_id:
                continue
            if kind and j.get("kind") != kind:
                continue
            if self.jobs.stop(j["id"]):
                stopped.append({"id": j["id"], "kind": j.get("kind"), "nickname": j.get("nickname")})
        if not stopped:
            return {"ok": False, "error": "没有匹配到正在跑的任务"}
        return {"ok": True, "stopped": stopped, "count": len(stopped)}

    def _tool_delete_account(self, args: Dict[str, Any]) -> Dict[str, Any]:
        # ★ 2026-11-09：只有用户点了确认卡片才会带 _user_confirmed=True
        if not args.get("_user_confirmed"):
            nickname = (args.get("nickname") or "").strip()
            account_id = (args.get("account_id") or "").strip()
            who = nickname or account_id or "（未指定）"
            return self._ask_confirm("删除账号「%s」" % who,
                                     {"tool": "delete_account",
                                      "args": {"account_id": account_id,
                                               "nickname": nickname}})
        nickname = (args.get("nickname") or "").strip()
        account_id = (args.get("account_id") or "").strip()

        acc = store.get_account(account_id) if account_id else None
        if acc is None and nickname:
            acc = store.find_by_nickname(nickname)
        if acc is None and nickname:
            hits = [a for a in store.list_accounts() if nickname in a["display_name"]]
            if len(hits) > 1:
                return {
                    "ok": False,
                    "error": "匹配到多个账号，请让用户指明是哪一个",
                    "candidates": [a["display_name"] for a in hits],
                }
            if len(hits) == 1:
                acc = hits[0]
        if acc is None:
            return {"ok": False, "error": "没找到账号：%s" % (nickname or account_id)}

        if self.browsers.is_open(acc["id"]):
            RUNNER.submit(self.browsers.close_context(acc["id"]))
        store.clear_avatar(acc["id"])
        store.delete_account(acc["id"], backup=True)
        return {
            "ok": True,
            "deleted": acc["display_name"],
            "notice": "登录资料已移到 data/trash 保留 7 天，这期间可以手动恢复。",
        }

    def _tool_check_accounts(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ids = self._resolve_accounts(args.get("account_selector") or {})
        if not ids:
            return {"ok": False, "error": "没有匹配到账号"}
        job_ids = []
        for aid in ids:
            job = self.jobs.start_check(aid)
            if job:
                job_ids.append(job["id"])
        return {"ok": True, "started": len(job_ids), "notice": "正在逐个打开窗口检测登录态，稍等一会儿再看结果。"}

    def _tool_merge_accounts(self, args: Dict[str, Any]) -> Dict[str, Any]:
        action = (args.get("action") or "list").strip().lower()
        nickname = (args.get("nickname") or "").strip()

        if action == "list":
            dups = store.find_duplicates()
            return {
                "ok": True,
                "action": "list",
                "count": len(dups),
                "groups": [
                    {
                        "nickname": d["nickname"],
                        "count": d["count"],
                        "roles": [a.get("role_text") for a in d["accounts"]],
                    }
                    for d in dups
                ],
                "notice": "这些是同一个号被记成了多条" if dups else "没有重复账号，很干净",
            }

        reports = store.merge_duplicates(nickname=nickname)
        if not reports:
            return {"ok": True, "action": "merge", "count": 0,
                    "notice": "没有需要合并的（要么没重复，要么指定的昵称不存在）"}
        return {
            "ok": True,
            "action": "merge",
            "count": len(reports),
            "merged": [
                {"nickname": r["nickname"], "合并条数": len(r["dropped"]) + 1, "角色": r["role_text"]}
                for r in reports
            ],
            "notice": "已合并，角色取并集；多余的登录资料进了回收站，没硬删。",
        }

    def _tool_rename_account(self, args: Dict[str, Any]) -> Dict[str, Any]:
        account_id = (args.get("account_id") or "").strip()
        nickname = (args.get("nickname") or "").strip()
        if not account_id or not nickname:
            return {"ok": False, "error": "需要 account_id 和 nickname"}
        acc = store.update_account(account_id, nickname=nickname)
        if acc is None:
            return {"ok": False, "error": "账号不存在"}
        return {"ok": True, "nickname": nickname}

    def _tool_stop_all(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not args.get("_user_confirmed"):
            return self._ask_confirm("强制停止所有正在运行的任务（会关闭所有窗口）",
                                     {"tool": "stop_all", "args": {}})
        count = self.jobs.stop_all()
        return {"ok": True, "stopped": count, "notice": "已发送停止指令，正在运行的窗口会被关闭。"}

    # ------------------------------------------------------------------
    # AI 生成视频
    # ------------------------------------------------------------------
    def _tool_generate_video(self, args: Dict[str, Any]) -> Dict[str, Any]:
        prompt = (args.get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "需要一句 prompt 描述你想要的画面"}

        try:
            duration = int(args.get("duration") or 0)
        except Exception:
            duration = 0
        if duration not in config.VIDEO_DURATIONS:
            duration = config.VIDEO_DEFAULT_DURATION

        images = args.get("images") or []
        if isinstance(images, str):
            images = [images]
        images = [self._abs_upload(p) for p in images if p]
        # 只有用户明确说"用我上传的那张图"时才回退到最近上传的图；
        # 默认是纯文字生成（文生视频），绝不自动塞图。
        if not images and args.get("use_recent_image"):
            images = [self._abs_upload(p) for p in self._latest_attachment_files("image") if p]

        video = self._abs_upload(args.get("video") or "") if args.get("video") else ""

        req = {
            "prompt": prompt,
            "duration": duration,
            "images": images,
            "video": video,
            "resolution": args.get("resolution") or "",
            "ratio": args.get("ratio") or "",
            "provider": args.get("provider") or "",
        }

        # 真的去调供应商之前先做一次"能不能跑"的检查，省得白等几分钟
        from core.video_gen import PROVIDER_CLASSES, VideoGenError, plan_segments

        settings = store.load_settings()
        provider_name = (req["provider"] or settings.get("video_provider") or "").strip()
        if not provider_name or provider_name not in PROVIDER_CLASSES:
            return {
                "ok": False,
                "error": "还没配置视频生成供应商，请让用户到「设置 → AI 视频生成」里选一个并填 API Key。",
            }
        provider_cls = PROVIDER_CLASSES[provider_name]
        provider = provider_cls(settings)
        if not provider.api_key():
            return {
                "ok": False,
                "error": "供应商「%s」还没填 API Key，请让用户到设置里填。" % provider.label,
            }
        segments = plan_segments(duration, provider.max_duration)
        if len(segments) > 1:
            from core.video_gen import find_ffmpeg

            if not find_ffmpeg():
                return {
                    "ok": False,
                    "error": (
                        "生成 %d 秒需要把 %d 段视频拼起来，但电脑上还没装 ffmpeg。"
                        "请让用户到「设置 → AI 视频生成」点「一键下载 ffmpeg」，"
                        "或者改成生成 5 秒 / 10 秒。" % (duration, len(segments))
                    ),
                }

        job_info = self.jobs.start_generate(req, source="agent")
        job_id = job_info["id"]
        self.chat.add_message(
            "system",
            "⏳ 正在生成 %d 秒视频，可能要几分钟，进度可以在「控制台 → 任务与日志」看" % duration,
        )

        # 等它跑完（工具调用本来就是等结果的），期间把进度同步到对话状态里
        while True:
            if not self.running:
                self.jobs.stop(job_id)
                return {"ok": False, "error": "用户中断了这次生成"}
            job = self.jobs.get(job_id)
            if job is None:
                return {"ok": False, "error": "生成任务丢了"}
            self.status_text = "正在生成视频…%d%%  %s" % (job.progress, job.message or "")
            if job.status in ("success", "failed", "stopped"):
                if job.status == "success" and job.result:
                    r = job.result
                    return {
                        "ok": True,
                        "file": r.get("rel_path") or r.get("path"),
                        "name": r.get("name"),
                        "duration": r.get("duration"),
                        "size": r.get("size_text"),
                        "provider": r.get("provider"),
                        "segments": r.get("segments"),
                        "notice": (
                            "视频已生成并存进素材库。"
                            "如果用户还要发布，把这个 file 作为 files 传给 publish 即可。"
                        ),
                    }
                return {"ok": False, "error": job.message or "生成失败"}
            time.sleep(1.5)

    def _abs_upload(self, value: str) -> str:
        """把 data/uploads 里的相对路径转成绝对路径；已是 URL 就原样返回。"""
        value = (value or "").strip()
        if not value or value.startswith(("http://", "https://")):
            return value
        p = Path(value)
        if not p.is_absolute():
            p = config.ROOT / p
        try:
            p = p.resolve()
        except Exception:
            return value
        return str(p)

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def _resolve_accounts(self, spec: Any) -> List[str]:
        accounts = store.list_accounts()
        if not accounts:
            return []
        if isinstance(spec, list):
            spec = {"mode": "some", "nicknames": spec}
        if not isinstance(spec, dict):
            spec = {}

        mode = (spec.get("mode") or "some").lower()
        if mode == "all":
            return [a["id"] for a in accounts]
        if mode == "random":
            try:
                n = int(spec.get("count") or 1)
            except Exception:
                n = 1
            n = max(1, min(n, len(accounts)))
            return [a["id"] for a in random.sample(accounts, n)]

        names = spec.get("nicknames") or spec.get("names") or []
        ids = spec.get("account_ids") or []
        picked: List[str] = []
        for aid in ids:
            if any(a["id"] == aid for a in accounts):
                picked.append(aid)
        for name in names:
            name = str(name).strip()
            if not name:
                continue
            exact = [a for a in accounts if a["display_name"] == name]
            if exact:
                picked.extend(a["id"] for a in exact)
                continue
            part = [a for a in accounts if name in a["display_name"]]
            picked.extend(a["id"] for a in part)

        seen = set()
        out = []
        for i in picked:
            if i not in seen:
                seen.add(i)
                out.append(i)
        return out

    def _latest_attachment_files(self, post_type: str) -> List[str]:
        want = "video" if post_type == config.POST_VIDEO else "image"
        for msg in reversed(self.chat.messages()):
            atts = msg.get("attachments") or []
            if not atts:
                continue
            files = [a.get("rel_path") for a in atts if a.get("kind") == want and a.get("rel_path")]
            if files:
                return files
        return []

    def _user_content(self, text: str, attachments: List[Dict[str, Any]]) -> str:
        if not attachments:
            return text
        lines = [text or "", "", "【用户这次上传的素材】"]
        for a in attachments:
            lines.append(
                "- %s：%s（%s，%s）"
                % (a.get("kind"), a.get("rel_path"), a.get("original_name"), a.get("size_text"))
            )
        lines.append("（发布这个作品时可以把上面的路径作为 files 传给 publish，也可以留空让系统自动取用）")
        return "\n".join(lines)
