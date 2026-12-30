# 抖音多账号自动发布台

一个 **DeepSeek 智能体驱动的抖音多账号自动发布工具**。

你可以像用豆包 / DeepSeek 那样，**说一句话就把作品发出去**：

> 「随机挑 3 个账号把这个视频发了，标题文案你自己想」
>
> 「用库里所有账号，串行发一遍刚上传的图文」

它同时是一个完整的**桌面软件**（可打包成 `.exe` 发给朋友），也保留了原有的**手动控制台**。

![对话界面](chat-preview.png)

![控制台](ui-preview.png)

---

## 一、两种用法

### ① 直接当桌面软件用（推荐给朋友）

拿到 `DouyinPublisher-win64.zip` 后解压，双击 **`DouyinPublisher.exe`** ——
会弹出一个没有地址栏、没有标签页的独立窗口，就是软件本体，**不需要打开浏览器输网址**。
账号、素材、聊天记录都存在 exe 旁边的 `data/` 目录里，属于绿色便携软件，卸载直接删文件夹。

> 第一次打开会在这个文件夹里生成 `data/`，需要先把抖音号扫码登录进去。

### ② 在 VSCode 里跑源码 / 自己改

```bat
:: 1) 建项目专属虚拟环境（强烈建议）
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

:: 2) 跑起来
.venv\Scripts\python.exe desktop.py     :: 桌面窗口模式
.venv\Scripts\python.exe app.py         :: 或者纯网页模式，浏览器开 http://127.0.0.1:5000
```

VSCode 里按 `F5` 也行（已配好 `.vscode/launch.json`，强制用项目 `.venv`）。
一键脚本：双击 **`start.bat`**（自动建环境 + 装依赖 + 启动网页版）。

> ⚠️ VSCode 若报 `ModuleNotFoundError: No module named 'flask'`，
> 是解释器选错了：`Ctrl+Shift+P` → `Python: Select Interpreter` → 选 `./.venv/Scripts/python.exe`。

### 自检

```bat
.venv\Scripts\python.exe selftest.py
```

22 项检查：账号库、上传（视频/图片/文本）、三种作品类型的发布校验、Playwright 真启动浏览器、
**以及智能体的完整工具调用链路**（用一个本地假 LLM 服务跑，不联网、不花钱）。全过会打印「全部自检通过 ✅」。

---

## 二、智能体怎么用

### 1. 配置 DeepSeek API Key

打开软件 → 顶部 **⚙ 设置** → 填入 API Key（在 <https://platform.deepseek.com/api_keys> 申请）→ 保存。

也可以设环境变量 `DEEPSEEK_API_KEY`。Key 只存在本机 `data/settings.json`，**接口永不回显明文**。

### 2. 说人话就行

点左下角 **＋** 上传要发布的视频 / 图片 / 文字，然后在输入框里说一句话：

| 你说 | 智能体做什么 |
| --- | --- |
| `用库里的所有账号把这个作品发出去，标题文案你随机生成` | 查账号 → 自己拟标题/正文/标签 → 并行发给全部账号 |
| `随机挑 3 个账号发布刚上传的作品` | 随机选 3 个账号发出去 |
| `用串行方式发到所有账号，一个发完再发下一个` | 串行发布，只开一个窗口轮流来 |
| `只发给 旅行日记 和 美食研究所` | 按昵称点名发布 |
| `库里现在有哪些账号？登录状态怎么样` | 调 `list_accounts` 汇报 |
| `把 美食研究所 这个账号删了` | **先跟你确认**，你同意后才删（资料进 `data/trash` 留 7 天） |
| `停掉所有任务` | 立即中断全部发布 |

**智能体拥有项目最高权限**，能调用的工具：

| 工具 | 作用 |
| --- | --- |
| `list_accounts` | 查账号（昵称 / 登录状态 / 有没有头像） |
| `list_uploads` | 查素材库 |
| `get_status` | 查正在跑的任务 |
| `publish` | **发布**：账号选择（全部 / 随机 N 个 / 点名）+ 作品类型 + 调度方式 |
| `add_account` | 弹出扫码窗口新增账号 |
| `delete_account` | 删账号（必须 `confirm=true`，未确认会被硬拦） |
| `check_accounts` | 检测登录态并刷新昵称头像 |
| `rename_account` | 改库里的显示昵称 |
| `stop_all` | 停止所有任务 |

### 3. 发布调度：并行 vs 串行

| 模式 | 行为 |
| --- | --- |
| **并行（多窗口）** | 每个账号开一个独立浏览器窗口，同时发 |
| **串行** | 一个账号发完再开下一个窗口，同时只占一个窗口 |

两种方式都能在**对话里用自然语言指定**，也能在控制台左下角手动切。

---

## 三、AI 生成视频（新增）

顶部 **🎬 AI 生成** 页：给一句提示词（可以再配 1~2 张图），AI 生成一段短视频，
**生成完自动进素材库，可以马上发布到抖音**。

| 能力 | 说明 |
| --- | --- |
| 时长 | **5 / 10 / 15 秒** |
| 文生视频 | 只写提示词。**这是默认行为**——不会自动把你上传过的图塞进去 |
| 图生视频 | 只有你明确说「用这张图 / 用这个商品图」时才带图：1 张（首帧）或 2 张（首帧 + 尾帧） |
| 画面比例 | 9:16 竖屏（抖音推荐）/ 16:9 / 1:1 |
| 清晰度 | 480p / 720p / 1080p |
| 供应商 | **Agnes AI · Agnes Video 2.5**、**火山方舟 · 豆包 Seedance**、**阿里云百炼 · 通义万相** |
| 生成结果 | 自动存进素材库，列表里可「预览」或「拿去发布」 |

### 三家供应商怎么选

| 供应商 | 单段时长 | 图片要求 | 特点 |
| --- | --- | --- | --- |
| **Agnes Video 2.5** | 4~12 秒 | **必须公网地址** | 支持首尾帧 / 多模态参考（图·音频·视频）；720P $0.025/秒 |
| **火山方舟 Seedance** | 5 或 10 秒 | 本地图片直接传（自动 base64） | 最省事，用本地图就选它 |
| **阿里云百炼 通义万相** | 5 秒 | 必须公网地址 | — |

> **关键点**：百应商品图本身就是**公网 CDN 地址**，所以「百应选品 → Agnes 生成视频」
> 这条链路天然打通，不用图床。本地图片交给 Agnes 会被明确拒绝并提示改用火山方舟。

### 15 秒是怎么做出来的

各家 API 单次都撑不到 15 秒，所以会**自动分段 + 拼接**：

| 供应商 | 15 秒切法 |
| --- | --- |
| Agnes（上限 12 秒） | 8 + 7 |
| 火山方舟（上限 10 秒） | 10 + 5 |
| 百炼（上限 5 秒） | 5 + 5 + 5 |

段与段之间用**尾帧串接**（拿上一段的最后一帧当下一段的起始帧）保证画面接得上，
最后用 **ffmpeg** 拼成完整视频。所以 15 秒需要 ffmpeg：
**设置 → AI 视频生成 → 下载 ffmpeg**（约 110MB，一键装好）。
没装的话选 15 秒会被**提前拦下并提示**，不会白等。

> 拼接处仍可能有细微跳变，这是分段生成的固有限制。

### 从百应选品（带货流程）

**第一步：登录一个「百应账号」**

控制台 → 账号库 → **「＋ 百应账号」** → 弹出窗口直接打开**抖音电商百应登录页**
（「欢迎来到百应 / 扫码登录」那页）→ 扫码 → 自动入库并打上橙色「百应」徽标。

> 账号库分两类角色：**发布号**（蓝色徽标，用来发布作品）和
> **百应号**（橙色徽标，用来选品带货）。一个号可以同时是两种，
> 卡片上点「＋百应」就能给已有账号补上角色。

**第二步：提取商品**

「🎬 AI 生成」页最上面是 **① 从百应选品** 面板：

- 给出**商品链接**（推荐）或**关键词**，点「提取商品图」
- 搜索时会**优先点开页面上那个「搜索商品」入口**（红色按钮），
  在它弹出的搜索框里输入；找不到才退回页面上方的搜索框
- 自动提取：商品标题、价格、**商品主图（公网 CDN 地址）**、商品链接，并把图下载进素材库
- 提取完商品图**自动填进参考图**，商品链接**自动填进控制台的购物车栏**

> 抓不到东西时点面板里的 **「探测页面」**：它会把百应当前页面上所有可见的
> 按钮/输入框/链接导出到任务日志并截图，方便定位该改哪个选择器。

### 带货购物车

控制台「作品内容」里有 **购物车商品链接** 栏。填上之后，程序发布抖音时会自动：
点「添加商品」→ 粘贴链接 → 搜索 → 选中商品 → 确定 → 校验是否出现「已添加」。

> ⚠️ 需要该账号有**带货权限**，否则抖音发布页不会出现「添加商品」入口。
> 留空 = 普通作品，不挂购物车。

### 一句话完成整个带货流程

> 「请你根据我给出的链接，在记录的电商百应账号里选一个进入百应，
> 搜索该链接代表的商品，截取商品图片，用商品图片和我提供的提示词
> 生成一段 10 秒左右的视频，在抖音账号库里随机挑一个账号发布，
> 发布的作品带上购物车，购物车商品链接就是我给你的链接」

智能体会自动连做三步：

```
extract_product  →  去百应提取商品图和商品链接
generate_video   →  用商品图（公网地址）+ 你的提示词生成 10 秒视频
publish          →  随机挑 1 个账号发布，并挂上该商品的购物车
```

你只要给链接和提示词，中间不用操作。

### 让智能体帮你生成

不用说参数，直接说人话就行：

> 「帮我生成一个 5 秒的视频，赛博朋克城市夜景，霓虹灯，镜头横移」
>
> 「用我刚上传的那张图生成 10 秒视频，让画面动起来」
>
> 「生成一个 15 秒的海边日落延时，然后发到所有账号」

智能体会自己决定用哪张图、自己写提示词和文案，**生成完直接接着发布**，一步到位。
生成期间智能体会等着并显示进度，不想等可以点「停止生成」。

---

## 四、控制台功能（原有功能全保留）

| 功能 | 说明 |
| --- | --- |
| 账号库 | 每个抖音号一个独立浏览器用户目录，登录一次后**下次不用再登** |
| 昵称 + 头像 | 登录/检测时自动抓取昵称**和头像**，头像落盘到 `data/avatars/`（抖音图片 URL 会过期，存本地更稳），卡片上直接显示 |
| 新增 / 切换 / 删除账号 | 卡片点一下切换；单账号模式互斥、多账号模式累加勾选 |
| 上传素材 | **视频 / 图片（可多张）/ 文本文件**，可点击可拖拽；`.txt` `.md` 自动识别编码（UTF-8 / GBK）填进正文 |
| 作品类型 | **视频**（1 个视频）、**图文**（1~30 张图片 + 文字）、**文字**（长文字，可配图） |
| 文案编辑 | 标题、正文、话题标签（回车成 chip），实时发布预览，字数上限按类型校验 |
| 发布 / 停止 | 「停止运行」在「发布」左边；每个任务卡片还有单独的停止 |
| 任务日志 | 实时滚动日志、进度条、失败自动截图（`data/logs/`），标注 🤖 的是智能体发起的 |
| **AI 生成视频** | 提示词 / 图片 → 5 / 10 / 15 秒短视频，生成完直接进素材库可发布（见第三节） |
| 误删保护 | 删除账号时登录资料先移进 `data/trash` 保留 7 天 |

---

## 五、打包成 .exe 发给朋友

```bat
双击 build_exe.bat
```

它会自动装 PyInstaller → 打包 → 生成：

```
dist\DouyinPublisher\DouyinPublisher.exe      主程序
dist\DouyinPublisher-win64.zip                直接发这个给朋友
```

朋友那边：**解压 → 双击 `DouyinPublisher.exe` → 完事**。

* 不需要装 Python，不需要装任何东西。
* **会让对方电脑上的 Edge 或 Chrome 来干活**，Windows 10/11 都自带 Edge，所以基本零依赖。
* 打包配置见 `douyin_publisher.spec`（已把 Playwright 的 node driver 一起打进去）。
* 想换名字 / 换图标：改 spec 里的 `name=`，图标加 `icon="xxx.ico"`。

包里已经放了一份 `使用说明.txt`（`build_exe.bat` 会自动拷进去），
朋友打开就知道该怎么点、被 SmartScreen 拦了怎么办。

### 发给朋友前，这几件事必须知道

| 事项 | 说明 |
| --- | --- |
| **必须先解压** | 别在压缩包里直接双击 exe，会报错。要"全部解压缩"后再运行 |
| **别放 Program Files** | 程序要在自己旁边写 `data/` 目录。放桌面或 D 盘，否则没写权限 |
| **Windows 会拦一下** | 没有数字签名证书的 exe 必然触发「Windows 已保护你的电脑」→ 点「更多信息」→「仍要运行」。想去掉警告只能买代码签名证书 |
| **杀毒可能误报** | PyInstaller 打包程序的通病，加信任即可 |
| **对方电脑要有 Edge 或 Chrome** | Win10/11 自带 Edge，一般没问题。真没有的话，让朋友装个 Chrome |
| **每人要有自己的 DeepSeek Key** | API 按用量收费。**不要把你自己带余额的 Key 发出去** |
| **账号各登各的** | 朋友扫码登录他自己的抖音号，和你的数据完全隔离 |

> 想做成**完全零依赖**（连 Edge 都不需要，自带浏览器内核）：
> 打包前先把 Chromium 下载到项目里，再重新打包，包体大约会涨到 250 MB 左右：
> ```bat
> set PLAYWRIGHT_BROWSERS_PATH=0
> .venv\Scripts\python.exe -m playwright install chromium
> ```
> 这样 `dist\DouyinPublisher` 里就会带上 Chromium，`desktop.py` 和自动化都会优先用它。


---

## 六、数据目录

```
data/
├── accounts.json     账号库（昵称、状态、登录时间）
├── settings.json     DeepSeek / 视频生成的 Key 等设置
├── chat.json         聊天记录
├── profiles/         每个账号的浏览器资料目录 —— 登录态在这里，删了要重新扫码
├── avatars/          账号头像（登录时抓下来的本地图）
├── trash/            删除账号时资料先挪到这里保留 7 天
├── uploads/          上传的视频 / 图片 / 文本素材 + AI 生成的视频
├── gen/              AI 生成视频时的中间分段（用完自动清理）
├── bin/              一键下载的 ffmpeg
├── logs/             失败截图
├── tmp/              临时目录（系统 %TEMP% 不可写时自动启用）
└── ui-profile/       桌面窗口用的浏览器配置（exe 模式才有）
```

> **备份 = 拷贝整个 `data/` 目录**。拷到另一台机器一样能免登录。
>
> **手滑删了账号**：`data/trash/` 里找 `acc_xxxxxxxx_1700000000` 这样的目录，
> 把末尾 `_时间戳` 去掉改回 `acc_xxxxxxxx`，移回 `data/profiles/`，再把账号加回来即可。

---

## 七、配置

所有可调项都在 [`config.py`](config.py)，常用环境变量：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `DOUYIN_PORT` | `5000` | 服务端口（桌面版会自动找空端口） |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek Key，也可在界面里填 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名 |
| `DOUYIN_BROWSER_CHANNEL` | `auto` | `auto` / `msedge` / `chrome` / `chromium` |
| `DOUYIN_KEEP_OPEN` | `0` | `1` = 任务结束后不关浏览器窗口（调试用） |
| `DOUYIN_MAX_PARALLEL` | `0` | 并行发布的账号数上限，`0` = 不限制 |
| `DOUYIN_AGENT_MAX_STEPS` | `8` | 一句话最多几轮工具调用 |
| `DOUYIN_HOME` | 空 | 自定义数据目录位置 |

---

## 八、抖音改版了怎么办

抖音前端会改版，页面元素一变自动化就可能找不到控件。
**所有选择器都集中在 [`config.py`](config.py)**，每个都是"按顺序尝试的列表"，
改版时把新选择器加到对应列表最前面即可，业务代码不用动：

- `FILE_INPUT_SELECTORS` / `IMAGE_INPUT_SELECTORS` 上传输入框
- `CAPTION_SELECTORS` / `IMAGE_CAPTION_SELECTORS` 正文编辑器
- `TITLE_SELECTORS` 标题输入框（含 `添加作品标题`）
- `IMAGE_TAB_SELECTORS` 「发布图文」标签页
- `TAG_SUGGEST_SELECTORS` 话题下拉建议、`TAG_MENTION_SELECTOR` 有效话题标记
- `PUBLISH_BUTTON_SELECTORS` 发布按钮、`PUBLISH_SUCCESS_MARKERS` 成功标志
- `AVATAR_SELECTORS` 头像、`NICKNAME_SELECTORS` 昵称

**排查技巧**：设 `DOUYIN_KEEP_OPEN=1` 后再跑一次（或 F5 选「有头调试」），任务结束后浏览器窗口不会关，
对着页面按 F12 找新选择器。失败时任务卡片上有「查看失败截图」。

---

## 九、项目结构

```
├── app.py                    Flask 服务入口 + 全部 HTTP API
├── desktop.py                桌面版启动器（起服务 + 开无地址栏窗口 + 心跳退出）
├── config.py                 配置与所有页面选择器（改版改这里）
├── selftest.py               自检脚本（22 项）
├── requirements.txt
├── 功能说明书.txt            功能清单：这个软件能做到什么（打包时一起发给朋友）
├── 使用说明.txt              上手说明：怎么装、怎么点（打包时一起发给朋友）
├── start.bat                 一键装依赖 + 启动（网页版）
├── build_exe.bat             一键打包成 exe
├── douyin_publisher.spec     PyInstaller 打包配置
├── .vscode/                  F5 调试配置
├── core/
│   ├── agent.py              DeepSeek 智能体：工具定义 + 对话循环（纯标准库，无需 openai 包）
│   ├── runner.py             常驻 asyncio 事件循环线程
│   ├── store.py              账号库 / 设置 / 头像 / 回收站 持久化
│   ├── browser.py            Playwright 管理：每账号一个持久化窗口
│   ├── douyin.py             抖音自动化：登录、昵称、头像、视频/图文发布
│   └── jobs.py               任务调度：登录 / 检测 / 发布（并行·串行）/ 停止
└── static/                   前端（原生 JS，无外部依赖）
    ├── index.html
    ├── style.css
    └── app.js
```

### 主要 API

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/state` | 账号 + 任务 + 智能体状态 + 设置（前端轮询） |
| POST | `/api/agent/send` | 给智能体发一句话（可带附件） |
| GET | `/api/agent/state` | 拉取对话新消息 |
| POST | `/api/agent/stop` / `clear` | 中断生成 / 清空记录 |
| GET/POST | `/api/settings` | 读写设置（Key 不回显） |
| POST | `/api/accounts/login` | 新增账号（弹扫码窗口） |
| POST | `/api/accounts/<id>/check` / `open` | 检测（刷新昵称头像）/ 打开窗口 |
| PATCH/DELETE | `/api/accounts/<id>` | 改昵称 / 删除（进回收站） |
| POST | `/api/upload` | 上传视频 / 图片 / 文本（可多文件） |
| GET | `/api/uploads` | 最近素材 |
| POST | `/api/publish` | 提交发布（`mode`: parallel / sequential） |
| POST | `/api/jobs/<id>/stop` · `/api/stop-all` | 停止任务 |
| GET | `/avatars/<name>` · `/uploads/<name>` | 头像 / 素材预览 |

---

## 十、常见问题

**Q：报 `ModuleNotFoundError: No module named 'flask'`？**
VSCode 选错解释器。`Ctrl+Shift+P` → `Python: Select Interpreter` → 选 `./.venv/Scripts/python.exe`。

**Q：pip 装依赖卡住 / 特别慢？**
PyPI 在国内经常这样，加清华镜像：
```bat
.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

**Q：报 `EPERM: operation not permitted, mkdtemp '...playwright-artifacts-...'`？**
系统 `%TEMP%` 不可写。项目已内置自愈：导入 config 时探测到不可写会自动把临时目录切到 `data/tmp`。

**Q：双击 exe 没反应 / 闪一下就没了？**
看 exe 旁边的 `data/error.log`。常见原因是杀毒软件拦截，或系统里既没有 Edge 也没有 Chrome
（这时先跑一次 `.venv\Scripts\python.exe -m playwright install chromium`，或者把 Chromium 一起打包）。

**Q：智能体说「还没配置 DeepSeek API Key」？**
去 ⚙ 设置里填。填完直接再发一遍那句话就行。

**Q：点「检测」说登录已失效，但账号明明登着？**
抖音创作者中心是单页应用，实测要 **十几秒**才渲染完，加载过程中页面会闪一下登录弹窗。
程序已经处理了这种情况：**只认正面证据**（能抓到昵称/头像就算登录），不会因为早期看到登录标记就误判。
如果真的报失效，等 30 秒再点一次「检测」即可。

**Q：智能体自己编了账号名 / 发错账号？**
它发布前会先调 `list_accounts`。如果它报「没有匹配到账号」，说明昵称对不上，
可以让它「先看看账号库」，或者你直接说准确昵称。

**Q：删错账号了？**
7 天内在 `data/trash/` 里，按第五节的方法恢复。

---

## 十一、免责声明

本项目仅用于**自动化操作你自己拥有并已登录的抖音账号**，简化本地重复操作。
请遵守抖音平台的用户协议与社区规范；因使用本工具产生的账号风险（限流、封禁等）由使用者自行承担。
把软件分享给朋友时，也请一并告知这一点。

## 公开版部署配置

原服务器地址已替换成不会实际连接的 `example.invalid` 占位域名。默认安装不连接原作者的更新服务器。自建部署时，请在本机环境中配置 `DOUYIN_DEPLOY_HOST`；更新通道通过 `DOUYIN_UPDATE_STABLE`、`DOUYIN_UPDATE_TEST`（兼容通道可选 `DOUYIN_UPDATE_LEGACY_STABLE`、`DOUYIN_UPDATE_LEGACY_TEST`）配置。小千川组件使用 `QCMINI_UPDATE_STABLE`、`QCMINI_UPDATE_TEST`。请勿提交实际 API Key、服务器密码、浏览器登录态或 .deploy 目录。
