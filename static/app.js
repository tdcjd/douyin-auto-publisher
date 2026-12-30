/* ============================================================
   抖音多账号自动发布台 —— 前端逻辑（原生 JS，无外部依赖）
   ① 智能体对话  ② 控制台  ③ 设置
   ============================================================ */
'use strict';

const TTS_QWEN_VOICES = ["Cherry","Serena","Ethan","Chelsie","Dylan","Jada","Sunny",
  "Nofish","Kiki","Elias","Liora","Momo","Nina","Peter","Tina","Tina-English","Cherry-English"];
const TTS_VOLC_VOICES = ["zh_male_guanggaojieshuo_uranus_bigtts", "zh_female_vv_uranus_bigtts",
  "zh_female_roumeinvyou_uranus_bigtts", "zh_male_m191_uranus_bigtts",
  "zh_female_wanwanxiaohe_moon_bigtts"];


const $ = (id) => document.getElementById(id);

const TYPE_RULES = {
  video: {
    label: '视频作品：1 个视频文件',
    accepts: ['video'],
    accept: 'video/*,.mp4,.mov,.m4v,.mkv,.webm,.flv,.wmv',
    min: 1, max: 1,
    dropText: '<b>点击选择视频</b>，或把视频拖到这里',
    dropHint: '支持 mp4 / mov / mkv / webm / flv 等，1 个视频',
    captionLabel: '作品描述',
    captionPlaceholder: '想说的话…换行、emoji 都支持',
  },
  image: {
    label: '图文作品：1~30 张图片 + 文字',
    accepts: ['image'],
    accept: 'image/*,.jpg,.jpeg,.png,.webp,.bmp,.gif',
    min: 1, max: 30,
    dropText: '<b>点击选择图片</b>（可多选），或把图片拖到这里',
    dropHint: '支持 jpg / png / webp / gif，最多 30 张',
    captionLabel: '图文正文',
    captionPlaceholder: '给这组图片配一段文字…',
  },
  text: {
    label: '文字作品：长文字（建议配图）',
    accepts: ['image', 'text'],
    accept: 'image/*,.txt,.md',
    min: 0, max: 30,
    dropText: '<b>点击选择 .txt / .md</b> 自动填入正文（也可以选配图）',
    dropHint: '文本文件会自动读进正文；抖音长图文通常需要至少 1 张配图',
    captionLabel: '正文（长文字）',
    captionPlaceholder: '写下正文…也可以上传 .txt / .md 自动填入',
  },
};

const state = {
  accounts: [],
  jobs: [],
  settings: {},
  video: { providers: [], ffmpeg: false, durations: [5, 10, 15] },
  roleFilter: '',           // '' = 全部 / 'publish' / 'buyin'
  selected: new Set(),
  mode: 'single',          // single | multi
  sched: 'parallel',       // parallel | sequential
  postType: 'video',
  files: [],
  tags: [],
  recent: [],
  // 聊天
  chatCount: 0,
  chatItems: [],
  attachments: [],
  agentRunning: false,
  agentStatus: '',
  pending: false,
};

const jobNodes = new Map();
let accSignature = '';

/* ============================================================
   基础工具
   ============================================================ */
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function renderMd(text) {
  let s = esc(text || '');
  s = s.replace(/```[a-zA-Z0-9_-]*\n?([\s\S]*?)```/g, (m, code) => '<pre><code>' + code + '</code></pre>');
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
  s = s.replace(/^#{1,4}\s*(.+)$/gm, '<b>$1</b>');
  return s;
}

const _recentToasts = new Map();

function toast(msg, type) {
  // 同一条消息短时间内只提示一次，避免轮询把提示刷屏
  const key = (type || '') + '|' + msg;
  const now = Date.now();
  if (_recentToasts.has(key) && now - _recentToasts.get(key) < 8000) return;
  _recentToasts.set(key, now);
  if (_recentToasts.size > 60) _recentToasts.clear();

  const el = document.createElement('div');
  el.className = 'toast ' + (type || '');
  el.textContent = msg;
  $('toasts').appendChild(el);
  setTimeout(() => {
    el.style.transition = 'opacity .25s ease';
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 260);
  }, 3800);
}

async function api(url, options) {
  const res = await fetch(url, options);
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok || (data && data.ok === false)) {
    // 失败原因：后端有的接口用 error、有的用 message，两个都认，
    // 不然「请先粘贴商品链接」这种真实原因会被吞掉，只剩「请求失败 400」
    throw new Error(
      (data && (data.error || data.message)) || ('请求失败 ' + res.status)
    );
  }
  return data || {};
}

const post = (url, body) => api(url, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

/** 需要指定方法（比如 DELETE）时用这个 */
const request = (method, url, body) => api(url, {
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtClock(ts) {
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

const kindIcon = (k) => (k === 'video' ? '🎬' : k === 'image' ? '🖼' : '📄');

/* ============================================================
   视图切换
   ============================================================ */
function switchView(name) {
  document.querySelectorAll('.nav-btn').forEach((b) => b.classList.toggle('is-active', b.dataset.view === name));
  $('viewChat').classList.toggle('is-active', name === 'chat');
  $('viewVideo').classList.toggle('is-active', name === 'video');
  $('viewConsole').classList.toggle('is-active', name === 'console');
  $('viewSettings').classList.toggle('is-active', name === 'settings');
  if (name === 'chat') {
    // 切回对话页：直接跳到最新一条
    scrollChatToBottom(true);
    setTimeout(() => scrollChatToBottom(true), 120);
    $('chatInput').focus();
  }
  if (name === 'settings') loadSettingsForm();
  if (name === 'video') { renderVideoPage(); renderProductAccounts(); renderDoubaoAccounts(); refreshDoubaoImages(); renderLinks(); }
}

document.querySelectorAll('.nav-btn').forEach((b) => {
  b.addEventListener('click', () => {
    // ⚠ 必须有 data-view 才切页 —— 否则 switchView(undefined) 会把所有 view
    //    都隐藏掉、整页变空白。以前顶部的「检查更新」就带 .nav-btn 又没 data-view，
    //    点一下正是这个后果（用户报过）。加这个守卫，以后再加按钮也不会踩。
    if (!b.dataset.view) return;
    switchView(b.dataset.view);
  });
});

/* ============================================================
   智能体对话
   ============================================================ */
const chatScroll = () => $('chatScroll');

/* 是否"贴在底部"：用户往上翻就暂停自动滚动，翻回底部自动恢复 */
let stickBottom = true;

function atBottom() {
  const el = chatScroll();
  return el.scrollHeight - el.scrollTop - el.clientHeight < 60;
}

function snapToBottom() {
  const el = chatScroll();
  el.scrollTop = el.scrollHeight;
}

/**
 * 滚到最底部。
 * force=true 时无视用户当前滚动位置，直接回到底部（打开软件/切回对话页时用）。
 */
function scrollChatToBottom(force) {
  if (!force && !stickBottom) return;
  stickBottom = true;
  snapToBottom();
  requestAnimationFrame(snapToBottom);
  setTimeout(snapToBottom, 60);
  setTimeout(snapToBottom, 220);
}

/** 素材缩略图是异步加载的，加载完高度会变，需要再贴一次底 */
function watchImagesForBottom(root) {
  (root || document).querySelectorAll('img').forEach((img) => {
    if (img.complete || img.dataset.stickWatched) return;
    img.dataset.stickWatched = '1';
    const again = () => { if (stickBottom) snapToBottom(); };
    img.addEventListener('load', again, { once: true });
    img.addEventListener('error', again, { once: true });
  });
}

function renderChatEmpty() {
  $('chatMessages').innerHTML = `
    <div class="chat-empty">
      <h3>👋 我是这个发布台的智能体</h3>
      <p>
        我能直接操作这个项目：查账号、加账号、删账号、看素材，<br>
        也能一句话把作品发到指定账号 —— 并行多窗口，或者一个发完接着下一个。<br><br>
        先点左下角的 <b>＋</b> 上传视频 / 图片 / 文字，然后告诉我怎么发。
      </p>
    </div>`;
}

function attachmentHtml(atts) {
  if (!atts || !atts.length) return '';
  const items = atts.map((a) => {
    const thumb = a.kind === 'image' && a.name
      ? `<img src="/uploads/${encodeURIComponent(a.name)}" alt="">`
      : `<span>${kindIcon(a.kind)}</span>`;
    return `<span class="mini">${thumb}${esc(a.original_name || a.name)}</span>`;
  }).join('');
  return `<div class="msg-attach">${items}</div>`;
}

function toolSummary(name, result) {
  if (!result) return '';
  if (result.ok === false) return result.error || '执行失败';
  if (name === 'list_accounts') return `共 ${result.count} 个账号`;
  if (name === 'list_uploads') return `共 ${result.count} 个素材`;
  if (name === 'publish') return `已提交 ${result.queued} 个任务（${result.mode || ''}）`;
  if (name === 'add_account') return '已打开扫码登录窗口';
  if (name === 'delete_account') return `已删除 ${result.deleted || ''}`;
  if (name === 'check_accounts') return `开始检测 ${result.started} 个账号`;
  if (name === 'stop_all') return `已停止 ${result.stopped} 个任务`;
  if (name === 'get_status') return `运行中 ${result.running_count} 个任务`;
  if (name === 'rename_account') return `已改名为 ${result.nickname || ''}`;
  return result.notice || '完成';
}

const TOOL_LABELS = {
  list_accounts: '查询账号', list_uploads: '查询素材', get_status: '查询任务状态',
  publish: '发布作品', add_account: '新增账号', delete_account: '删除账号',
  check_accounts: '检测账号', rename_account: '修改昵称', stop_all: '停止任务',
};

function buildMessageEl(msg) {
  const wrap = document.createElement('div');

  if (msg.role === 'tool' && msg.tool) {
    const t = msg.tool;
    const res = t.result || {};
    const ok = res.ok !== false;
    wrap.className = 'msg';
    wrap.innerHTML = `
      <div class="msg-avatar bot">🛠</div>
      <div class="msg-body">
        <div class="tool-card">
          <div class="tool-head">
            <span class="tool-icon">${kindToolIcon(t.name)}</span>
            <span class="tool-name">${esc(TOOL_LABELS[t.name] || t.name)}</span>
            <span class="tool-sum">${esc(toolSummary(t.name, res))}</span>
            <span class="tool-state ${ok ? 'ok' : 'bad'}">${ok ? '成功' : '失败'}</span>
          </div>
          <div class="tool-body"><pre>${esc(JSON.stringify({ 参数: t.args, 结果: res }, null, 2))}</pre></div>
        </div>
      </div>`;
    wrap.querySelector('.tool-head').addEventListener('click', () => {
      wrap.querySelector('.tool-card').classList.toggle('is-open');
    });
    return wrap;
  }

  if (msg.role === 'system') {
    wrap.className = 'msg';
    wrap.innerHTML = `<div class="msg-body" style="text-align:center;color:var(--text-dim);font-size:12px">${esc(msg.content)}</div>`;
    return wrap;
  }

  const isUser = msg.role === 'user';
  wrap.className = 'msg ' + (isUser ? 'user' : 'assistant');
  // ★ 2026-11-09：智能体的危险操作 → 聊天里出现「确认执行 / 取消」按钮
  if (!isUser && msg.confirm_token) {
    wrap.dataset.confirmToken = String(msg.confirm_token);
  }
  wrap.innerHTML = `
    <div class="msg-avatar ${isUser ? 'me' : 'bot'}">${isUser ? '我' : 'AI'}</div>
    <div class="msg-body">
      <div class="msg-name">${isUser ? '你' : '智能体'} · ${esc(fmtClock(msg.ts))}</div>
      <div class="msg-text">${renderMd(msg.content)}</div>
      ${attachmentHtml(msg.attachments)}
    </div>`;
  return wrap;
}

function kindToolIcon(name) {
  return {
    list_accounts: '📋', list_uploads: '📁', get_status: '📊', publish: '🚀',
    add_account: '➕', delete_account: '🗑', check_accounts: '🔍',
    rename_account: '✏️', stop_all: '⏹',
  }[name] || '🛠';
}

function appendChatMessages(msgs) {
  const box = $('chatMessages');
  if (!state.chatItems.length && !msgs.length) { renderChatEmpty(); return; }

  // 第一批 = 刚打开软件时把历史记录一次性铺出来
  const isFirstBatch = state.chatItems.length === 0;
  if (isFirstBatch && msgs.length) box.innerHTML = '';

  msgs.forEach((m) => {
    state.chatItems.push(m);
    box.appendChild(buildMessageEl(m));
  });

  if (msgs.length) {
    watchImagesForBottom(box);
    // 关键：第一次加载必须强制贴底，否则会停在最上面让人从头翻
    scrollChatToBottom(isFirstBatch);
    // ★ 危险操作的确认按钮
    try { renderAgentConfirmButtons(box); } catch (e) {}
  }
}

function renderThinking() {
  const box = $('chatMessages');
  let el = $('thinkingBar');
  if (!state.agentRunning) {
    if (el) el.remove();
    return;
  }
  if (!el) {
    el = document.createElement('div');
    el.id = 'thinkingBar';
    el.className = 'thinking';
    el.innerHTML = `<span class="dots"><i></i><i></i><i></i></span><span class="thinking-text"></span>`;
    box.appendChild(el);
  }
  el.querySelector('.thinking-text').textContent = state.agentStatus || '思考中…';
  scrollChatToBottom(false);
}

/* ---------------- 附件 ---------------- */
function renderAttachments() {
  const wrap = $('attachList');
  wrap.innerHTML = '';
  state.attachments.forEach((a, idx) => {
    const chip = document.createElement('span');
    chip.className = 'attach-chip';
    const thumb = a.kind === 'image'
      ? `<img src="/uploads/${encodeURIComponent(a.name)}" alt="">`
      : `<span>${kindIcon(a.kind)}</span>`;
    chip.innerHTML = `${thumb}${esc(a.original_name || a.name)}<b>×</b>`;
    chip.querySelector('b').addEventListener('click', () => {
      state.attachments.splice(idx, 1);
      renderAttachments();
      updateSendBtn();
    });
    wrap.appendChild(chip);
  });
}

function uploadChatFiles(files) {
  if (!files.length) return;
  const form = new FormData();
  files.forEach((f) => form.append('file', f));
  toast('正在上传 ' + files.length + ' 个文件…');
  fetch('/api/upload', { method: 'POST', body: form })
    .then((r) => r.json())
    .then((data) => {
      if (!data.ok) throw new Error(data.error || '上传失败');
      (data.files || [data.file]).forEach((f) => state.attachments.push(f));
      renderAttachments();
      updateSendBtn();
      toast(`已添加 ${(data.files || []).length || 1} 个素材`, 'ok');
    })
    .catch((e) => toast(e.message, 'err'));
}

function updateSendBtn() {
  $('btnSend').disabled = state.agentRunning || state.pending ||
    (!$('chatInput').value.trim() && !state.attachments.length);
  $('btnAgentStop').classList.toggle('hidden', !state.agentRunning);
}

async function sendChat() {
  const text = $('chatInput').value.trim();
  if (!text && !state.attachments.length) return;
  if (state.agentRunning) return toast('智能体正在处理上一条指令', 'err');

  const attachments = state.attachments.slice();
  $('chatInput').value = '';
  $('chatInput').style.height = 'auto';
  state.attachments = [];
  renderAttachments();
  state.pending = true;
  updateSendBtn();

  // 用户既然发了消息，就是要看最新回复 ——
  // 强行取消"上翻暂停自动滚动"，直接贴到底部（否则得自己往下翻）。
  stickBottom = true;
  scrollChatToBottom(true);
  setTimeout(() => scrollChatToBottom(true), 120);

  try {
    await post('/api/agent/send', { text, attachments });
    scrollChatToBottom(true);
  } catch (e) {
    toast(e.message, 'err');
    // 失败就把附件还回去
    state.attachments = attachments;
    renderAttachments();
    $('chatInput').value = text;
  } finally {
    state.pending = false;
    updateSendBtn();
  }
}

document.addEventListener('click', (e) => {
  if (!faqOpen) return;
  if (e.target.closest('#faqPanel') || e.target.closest('#btnFaq')) return;
  toggleFaq(false);
});

$('btnPlus').addEventListener('click', () => $('chatFileInput').click());
$('chatFileInput').addEventListener('change', () => {
  const fs = Array.from($('chatFileInput').files || []);
  $('chatFileInput').value = '';
  uploadChatFiles(fs);
});
$('btnSend').addEventListener('click', sendChat);
$('btnAgentStop').addEventListener('click', async () => {
  try { await post('/api/agent/stop'); toast('已请求中断'); } catch (e) { toast(e.message, 'err'); }
});

const chatInput = $('chatInput');
chatInput.addEventListener('input', () => {
  chatInput.style.height = 'auto';
  chatInput.style.height = Math.min(chatInput.scrollHeight, 180) + 'px';
  updateSendBtn();
});
chatInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    sendChat();
  }
});

document.querySelectorAll('.hint-chip').forEach((c) => {
  c.addEventListener('click', () => {
    chatInput.value = c.dataset.tpl;
    chatInput.dispatchEvent(new Event('input'));
    chatInput.focus();
  });
});

/* ============================================================
   账号库
   ============================================================ */
/** 当前分类下，「打开窗口」会开哪个页面（跟着上方选的分类走） */
function openTargetRole(acc) {
  const want = state.roleFilter;
  const roles = acc.roles || [];
  if (want && roles.includes(want)) return want;
  for (const r of ['publish', 'buyin', 'doubao']) {
    if (roles.includes(r)) return r;
  }
  return 'publish';
}
function openTargetShort(acc) {
  return { publish: '创作者', buyin: '百应', doubao: '豆包' }[openTargetRole(acc)] || '默认';
}
function openTargetName(acc) {
  return '打开' + ({ publish: '抖音创作者中心', buyin: '抖音电商百应', doubao: '豆包网页版' }[openTargetRole(acc)] || '默认页面')
    + '（切换上方分类可改）';
}

/**
 * 豆包号的「今日生成次数」标记。
 *
 * 后端会给这几个字段（只有豆包号才有）：
 *   doubao_video_count / doubao_video_limit / doubao_video_left
 *   doubao_quota_text（直接可显示的文案，如 "今日 3/5"）
 *   doubao_quota_full（true = 今天用完了）
 *
 * 规则：
 *   · 没有 limit（不是豆包号 / 老版本后端没这字段）-> 返回空串，什么都不显示。
 *     **绝不能退成 0/0** —— 那会让人以为额度用完了。
 *   · 用完了 -> 警示色 + 「今日额度已用完 5/5」
 *   · 只剩 1 次 -> 提醒色
 *   · 其他 -> 中性色
 */
function renderQuotaBadge(acc) {
  const limit = Number(acc && acc.doubao_video_limit);
  // 没有上限或上限 <= 0 就当"没有额度这回事"，不显示
  if (!isFinite(limit) || limit <= 0) return '';

  const count = Math.max(0, Number(acc.doubao_video_count) || 0);
  const left = (acc.doubao_video_left === null || acc.doubao_video_left === undefined)
    ? Math.max(0, limit - count)
    : Math.max(0, Number(acc.doubao_video_left) || 0);
  // 后端没算 full 的话自己判一下（两边都认，防止字段缺失）
  const full = (acc.doubao_quota_full === true) || (acc.doubao_quota_full === undefined && left <= 0);

  let cls = 'quota-badge';
  let text;
  let title;
  if (full) {
    cls += ' is-full';
    text = '🎬 今日额度已用完 ' + count + '/' + limit;
    title = '这个豆包号今天已经生成 ' + count + ' 次，达到上限 ' + limit +
            ' 次了。换一个豆包号，或等明天额度重置。';
  } else {
    if (left <= 1) cls += ' is-low';
    // 优先用后端给的文案，没有就自己拼
    text = '🎬 ' + (acc.doubao_quota_text || ('今日 ' + count + '/' + limit));
    title = '这个豆包号今天已生成 ' + count + ' 次，还剩 ' + left + ' 次' +
            (left <= 1 ? '（快用完了）' : '');
  }
  return `<span class="${cls}" title="${esc(title)}">${esc(text)}</span>`;
}

function renderAccounts() {
  const list = $('accountList');
  const all = state.accounts;
  // 角色筛选（发布号 / 百应号）
  const accounts = state.roleFilter
    ? all.filter((a) => (a.roles || []).includes(state.roleFilter))
    : all;

  $('accCount').textContent = all.length;
  $('accountEmpty').classList.toggle('hidden', all.length > 0);
  $('selCount').textContent = state.selected.size;

  // ⚠ 额度相关的字段也要进签名 —— 不然"生成次数"变了但卡片不重绘，
  //   用户会看到过期的「今日 3/5」（列表本身没变、只有次数变了）。
  const sig = accounts.map((a) => [a.id, a.nickname, a.status, a.has_profile, a.last_login_at, a.avatar_url, (a.roles || []).join('+'), a.doubao_video_count, a.doubao_video_limit, a.doubao_quota_full].join(':')).join('|')
    + '#' + Array.from(state.selected).join(',') + '@' + state.roleFilter;
  if (sig === accSignature) { updatePublishButton(); return; }
  accSignature = sig;

  list.innerHTML = '';
  accounts.forEach((acc) => {
    const isSel = state.selected.has(acc.id);
    const dotClass = acc.status === 'ready' ? 'dot-ok' : acc.status === 'logging_in' ? 'dot-wait' : 'dot-bad';
    const initial = (acc.display_name || '抖').trim().charAt(0) || '抖';
    const avatarInner = acc.avatar_url
      ? `<img src="${esc(acc.avatar_url)}" alt="" onerror="this.replaceWith(document.createTextNode('${esc(initial)}'))">`
      : esc(initial);
    const ROLE_NAMES = { publish: '发布', buyin: '百应', doubao: '豆包' };
    const badges = (acc.roles || []).map((r) =>
      `<span class="role-badge ${esc(r)}">${ROLE_NAMES[r] || esc(r)}</span>`).join('');

    // 豆包号的「今日生成次数」。
    // · 只有后端给了额度字段才显示 —— 不是豆包号、或者老版本后端没有这些字段时，
    //   什么都不显示（**绝不能显示成 0/0**，那会让人以为额度用完了）
    // · 用完（doubao_quota_full）变警示色；只剩 1 次用提醒色
    const quotaBadge = renderQuotaBadge(acc);
    const addPublish = acc.is_publish ? '' :
      '<button class="icon-btn" data-act="addpublish" title="把这个号也标记为发布号（用来发布作品）">＋发布</button>';
    const addBuyin = acc.is_buyin ? '' :
      '<button class="icon-btn" data-act="addbuyin" title="把这个号也标记为百应号（用于选品）">＋百应</button>';
    const addDoubao = acc.is_doubao ? '' :
      '<button class="icon-btn" data-act="adddoubao" title="把这个号也标记为豆包号（用于网页版生成视频）">＋豆包</button>';
    const addQc = acc.is_qianchuan ? '' :
      '<button class="icon-btn" data-act="addqc" title="把这个号也标记为千川号（用于全域投放）">＋千川</button>';

    const el = document.createElement('div');
    el.className = 'acc' + (isSel ? ' is-selected' : '');
    el.dataset.id = acc.id;
    el.innerHTML = `
      <div class="acc-top">
        <div class="acc-check">✓</div>
        <div class="acc-avatar">${avatarInner}</div>
        <div class="acc-main">
          <div class="acc-name"><span class="dot ${dotClass}"></span>${esc(acc.display_name)}${badges}${quotaBadge}</div>
          <div class="acc-meta">${esc(acc.status_text)} · 最近登录 ${esc(fmtTime(acc.last_login_at))}</div>
        </div>
      </div>
      <div class="acc-ops">
        <button class="icon-btn" data-act="open" title="${openTargetName(acc)}">打开窗口(${openTargetShort(acc)})</button>
        <button class="icon-btn" data-act="check" title="检测登录态并刷新头像">检测</button>
        <button class="icon-btn" data-act="rename" title="修改昵称">改名</button>
        ${addPublish}
        ${addBuyin}
        ${addDoubao}
      ${addQc}
        <button class="icon-btn del" data-act="del" title="删除账号">删除</button>
      </div>`;

    el.addEventListener('click', (e) => {
      if (e.target.closest('.acc-ops')) return;
      toggleSelect(acc.id);
    });
    el.querySelectorAll('button[data-act]').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        accountAction(btn.dataset.act, acc);
      });
    });

    list.appendChild(el);
  });

  updatePublishButton();
}

function toggleSelect(id) {
  if (state.mode === 'single') {
    state.selected.clear();
    state.selected.add(id);
  } else {
    if (state.selected.has(id)) state.selected.delete(id);
    else state.selected.add(id);
  }
  accSignature = '';
  renderAccounts();
}

async function accountAction(act, acc) {
  try {
    if (act === 'open') {
      await post(`/api/accounts/${acc.id}/open`, { role: state.roleFilter || '' });
      toast(`已打开「${acc.display_name}」的浏览器窗口`, 'ok');
    } else if (act === 'check') {
      await post(`/api/accounts/${acc.id}/check`, { role: state.roleFilter || '' });
      toast(`正在检测「${acc.display_name}」（会顺便刷新头像）…`);
    } else if (act === 'rename') {
      const name = prompt('请输入该账号的昵称（用于分辨账号）', acc.nickname || acc.display_name);
      if (name === null || !name.trim()) return;
      await api(`/api/accounts/${acc.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ nickname: name.trim() }),
      });
      toast('已改名', 'ok');
    } else if (act === 'addpublish') {
      await post(`/api/accounts/${acc.id}/roles/publish`);
      accSignature = '';
      toast(`已把「${acc.display_name}」标记为发布号`, 'ok');
    } else if (act === 'addbuyin') {
      await post(`/api/accounts/${acc.id}/roles/buyin`);
      accSignature = '';
      toast(`已把「${acc.display_name}」标记为百应号`, 'ok');
    } else if (act === 'adddoubao') {
      await post(`/api/accounts/${acc.id}/roles/doubao`);
      accSignature = '';
      toast(`已把「${acc.display_name}」标记为豆包号`, 'ok');
    } else if (act === 'addqc') {
      await post(`/api/accounts/${acc.id}/roles/qianchuan`);
      accSignature = '';
      toast(`已把「${acc.display_name}」标记为千川号`, 'ok');
    } else if (act === 'del') {
      if (!confirm(`确定删除账号「${acc.display_name}」吗？\n\n它的登录资料会先放进 data/trash 保留 7 天，\n这 7 天内还能手动恢复；过期后需要重新扫码登录。`)) return;
      await api(`/api/accounts/${acc.id}`, { method: 'DELETE' });
      state.selected.delete(acc.id);
      accSignature = '';
      toast('已删除', 'ok');
    }
    await tick();
  } catch (err) {
    toast(err.message, 'err');
  }
}

$('btnAddAccount').addEventListener('click', async () => {
  try {
    await post('/api/accounts/login', { kind: 'publish' });
    toast('已打开抖音创作者中心登录窗口，请扫码（这是「发布号」）', 'ok');
    await tick();
  } catch (err) { toast(err.message, 'err'); }
});

$('btnAddBuyin').addEventListener('click', async () => {
  try {
    await post('/api/accounts/login', { kind: 'buyin' });
    toast('已打开抖音电商百应登录页，请扫码（这是「百应号」）', 'ok');
    await tick();
  } catch (err) { toast(err.message, 'err'); }
});

$('btnMergeDup').addEventListener('click', async () => {
  try {
    const info = await api('/api/accounts/duplicates');
    if (!info.count) return toast('没有同名重复的账号，很干净', 'ok');
    const lines = info.groups.map((g) => `  「${g.nickname}」有 ${g.count} 条`).join('\n');
    if (!confirm('发现这些重复账号：\n' + lines + '\n\n要合并吗？\n' +
                 '（角色会取并集，登录资料保留最全的那条，多余的进回收站）')) return;
    const res = await post('/api/accounts/merge', {});
    accSignature = '';
    await tick();
    toast('已合并 ' + res.count + ' 组同名账号', 'ok');
  } catch (e) { toast(e.message, 'err'); }
});

$('btnAddDoubao').addEventListener('click', async () => {
  try {
    await post('/api/accounts/login', { kind: 'doubao' });
    toast('已打开豆包网页版登录页，请扫码（这是「豆包号」）', 'ok');
    await tick();
  } catch (err) { toast(err.message, 'err'); }
});

// 抖音号：登录 www.douyin.com/user/self（抖音网页版，不是创作者中心）
// 用途：仿品功能里用它去搜别人的抖音号、进别人主页看作品
$('btnAddQianchuan').addEventListener('click', async () => {
  try {
    await post('/api/accounts/login', { kind: 'qianchuan' });
    toast('已打开巨量千川登录页，请点登录页底部的抖音按钮扫码（这是「千川号」）', 'ok');
    await tick();
  } catch (err) { toast(err.message, 'err'); }
});

$('btnAddDouyin').addEventListener('click', async () => {
  try {
    await post('/api/accounts/login', { kind: 'douyin' });
    toast('已打开抖音网页版登录页，请扫码（这是「抖音号」）', 'ok');
    await tick();
  } catch (err) { toast(err.message, 'err'); }
});

document.querySelectorAll('.role-tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    state.roleFilter = tab.dataset.role || '';
    document.querySelectorAll('.role-tab').forEach((t) => t.classList.toggle('is-active', t === tab));
    accSignature = '';
    renderAccounts();
  });
});

$('btnClearSel').addEventListener('click', () => {
  state.selected.clear();
  accSignature = '';
  renderAccounts();
});

document.querySelectorAll('input[name="pubmode"]').forEach((radio) => {
  radio.addEventListener('change', () => {
    state.mode = radio.value;
    document.querySelectorAll('.mode-opt').forEach((l) => l.classList.toggle('is-active', l.querySelector('input').checked));
    if (state.mode === 'single' && state.selected.size > 1) {
      const first = Array.from(state.selected)[0];
      state.selected.clear();
      state.selected.add(first);
    }
    accSignature = '';
    renderAccounts();
  });
});

document.querySelectorAll('input[name="sched"]').forEach((radio) => {
  radio.addEventListener('change', () => {
    state.sched = radio.value;
    document.querySelectorAll('.sched-opt').forEach((l) => l.classList.toggle('is-active', l.querySelector('input').checked));
    updatePublishButton();
  });
});

/* ============================================================
   作品类型
   ============================================================ */
function applyTypeUI() {
  const rule = TYPE_RULES[state.postType];
  document.querySelectorAll('.type-tab').forEach((t) => t.classList.toggle('is-active', t.dataset.type === state.postType));
  $('typeHint').textContent = rule.label;
  $('dzText').innerHTML = rule.dropText;
  $('dzHint').textContent = rule.dropHint;
  $('captionLabel').textContent = rule.captionLabel;
  captionInput.placeholder = rule.captionPlaceholder;
  fileInput.accept = rule.accept;
}

function setPostType(type, opts) {
  opts = opts || {};
  if (!TYPE_RULES[type]) return;
  state.postType = type;
  applyTypeUI();
  if (!opts.keepFiles) {
    const rule = TYPE_RULES[type];
    state.files = state.files.filter((f) => rule.accepts.includes(f.kind));
    if (state.files.length > rule.max) state.files = state.files.slice(0, rule.max);
  }
  renderFiles();
  renderPreview();
  updateCounter();
  updatePublishButton();
}

document.querySelectorAll('.type-tab').forEach((tab) => {
  tab.addEventListener('click', () => setPostType(tab.dataset.type));
});

/* ============================================================
   素材上传（控制台）
   ============================================================ */
const dropzone = $('dropzone');
const fileInput = $('fileInput');

dropzone.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => {
  const fs = Array.from(fileInput.files || []);
  fileInput.value = '';
  if (fs.length) uploadConsoleFiles(fs);
});

['dragenter', 'dragover'].forEach((ev) => dropzone.addEventListener(ev, (e) => {
  e.preventDefault(); dropzone.classList.add('is-over');
}));
['dragleave', 'drop'].forEach((ev) => dropzone.addEventListener(ev, (e) => {
  e.preventDefault(); dropzone.classList.remove('is-over');
}));
dropzone.addEventListener('drop', (e) => {
  const fs = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
  if (fs.length) uploadConsoleFiles(fs);
});

function uploadConsoleFiles(fileArray) {
  const bar = $('uploadBar');
  const inner = $('uploadBarInner');
  bar.classList.remove('hidden');
  inner.style.width = '0%';

  const form = new FormData();
  fileArray.forEach((f) => form.append('file', f));

  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/upload');
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) inner.style.width = Math.round(e.loaded / e.total * 100) + '%';
  };
  xhr.onload = () => {
    bar.classList.add('hidden');
    let data = null;
    try { data = JSON.parse(xhr.responseText); } catch (err) { data = null; }
    if (xhr.status === 200 && data && data.ok) {
      acceptUploaded(data.files || [data.file]);
      loadRecent();
    } else {
      toast((data && data.error) || '上传失败', 'err');
    }
  };
  xhr.onerror = () => { bar.classList.add('hidden'); toast('上传失败（网络错误）', 'err'); };
  xhr.send(form);
}

function acceptUploaded(items) {
  const texts = items.filter((i) => i.kind === 'text');
  const videos = items.filter((i) => i.kind === 'video');
  const images = items.filter((i) => i.kind === 'image');

  texts.forEach((t) => {
    const content = (t.text || '').trim();
    if (!content) { toast(`${t.original_name} 是空文件`, 'err'); return; }
    const cur = captionInput.value.trim();
    captionInput.value = cur ? cur + '\n' + content : content;
    toast(`已把 ${t.original_name} 的内容填入正文（${content.length} 字）`, 'ok');
  });

  if (videos.length) {
    state.postType = 'video';
    state.files = [videos[0]];
    if (videos.length > 1) toast('视频作品只能有 1 个视频，已取第一个', 'err');
    else toast(`已添加视频：${videos[0].original_name}`, 'ok');
  } else if (images.length) {
    if (state.postType !== 'text') state.postType = 'image';
    state.files = state.files.filter((f) => f.kind === 'image');
    const max = TYPE_RULES[state.postType].max;
    const add = images.slice(0, Math.max(0, max - state.files.length));
    state.files = state.files.concat(add);
    if (add.length < images.length) toast(`最多 ${max} 张图片，多余的已忽略`, 'err');
    else if (add.length) toast(`已添加 ${add.length} 张图片`, 'ok');
  } else if (texts.length && state.postType !== 'text') {
    state.postType = 'text';
    state.files = state.files.filter((f) => f.kind === 'image');
  }

  applyTypeUI();
  updateCounter();
  renderFiles();
  renderPreview();
  updatePublishButton();
}

function renderFiles() {
  const wrap = $('fileList');
  const rule = TYPE_RULES[state.postType];
  wrap.innerHTML = '';

  if (state.postType === 'image' || (state.postType === 'text' && state.files.length)) {
    const c = document.createElement('div');
    c.className = 'img-count';
    const n = state.files.length;
    const ok = state.postType !== 'image' || n >= rule.min;
    c.innerHTML = `已选图片 <b>${n}</b> / ${rule.max} 张` + (ok ? '' : ` · 至少需要 ${rule.min} 张`);
    wrap.appendChild(c);
  }

  state.files.forEach((f, idx) => {
    const item = document.createElement('div');
    item.className = 'file-item is-ok';
    const thumb = f.kind === 'image'
      ? `<img src="/uploads/${encodeURIComponent(f.name)}" alt="">` : '🎬';
    item.innerHTML = `
      <div class="file-thumb">${thumb}</div>
      <div class="file-main">
        <div class="file-name">${esc(f.original_name || f.name)}</div>
        <div class="file-meta">${esc(f.size_text || '')} · ${esc(f.name)}</div>
      </div>
      <span class="file-badge ${esc(f.kind)}">${f.kind === 'video' ? '视频' : '图片'}</span>
      <button class="btn btn-ghost btn-sm">移除</button>`;
    item.querySelector('button').addEventListener('click', () => {
      state.files.splice(idx, 1);
      renderFiles(); renderPreview(); updatePublishButton();
    });
    wrap.appendChild(item);
  });
}

async function loadRecent() {
  try {
    const data = await api('/api/uploads');
    state.recent = data.uploads || [];
    renderRecent();
    // AI 生成页开着的时候，素材/结果列表也要跟着更新
    if ($('viewVideo').classList.contains('is-active')) {
      renderGenImages();
      renderGenResults();
    }
  } catch (err) { /* 忽略 */ }
}

function renderRecent() {
  const wrap = $('recentWrap');
  const list = $('recentList');
  const items = state.recent || [];
  if (!items.length) { wrap.classList.add('hidden'); return; }
  wrap.classList.remove('hidden');
  list.innerHTML = '';
  items.slice(0, 14).forEach((it) => {
    const el = document.createElement('div');
    el.className = 'recent-item';
    el.dataset.name = it.name;
    el.title = `${it.original_name || it.name} · ${it.size_text}`;
    el.textContent = `${kindIcon(it.kind)} ${it.name}`;
    el.addEventListener('click', () => {
      if (it.kind === 'text') {
        api(`/api/uploads/${encodeURIComponent(it.name)}/text`).then((res) => {
          const content = (res.text || '').trim();
          if (!content) return toast('该文本文件是空的', 'err');
          const cur = captionInput.value.trim();
          captionInput.value = cur ? cur + '\n' + content : content;
          if (state.postType !== 'text') { state.postType = 'text'; applyTypeUI(); }
          updateCounter(); renderPreview(); updatePublishButton();
          toast(`已把 ${it.name} 的内容填入正文`, 'ok');
        }).catch((e) => toast(e.message, 'err'));
        return;
      }
      const f = { name: it.name, path: it.path, rel_path: it.rel_path, size_text: it.size_text,
                  original_name: it.name, kind: it.kind };
      if (it.kind === 'video') {
        state.postType = 'video';
        state.files = [f];
        applyTypeUI();
      } else {
        if (state.postType === 'video') { state.postType = 'image'; applyTypeUI(); }
        state.files = state.files.filter((x) => x.kind === 'image');
        const max = TYPE_RULES[state.postType].max;
        if (state.files.length >= max) return toast(`最多 ${max} 张图片`, 'err');
        state.files = state.files.concat([f]);
      }
      renderFiles(); renderPreview(); updateCounter(); updatePublishButton();
      toast('已添加：' + it.name);
    });
    list.appendChild(el);
  });
}

/* ============================================================
   文案 / 标签
   ============================================================ */
const captionInput = $('captionInput');
const titleInput = $('titleInput');
const tagInput = $('tagInput');

function updateCounter() {
  const limit = state.postType === 'text' ? 8000 : 1000;
  const n = captionInput.value.length;
  $('captionCounter').textContent = `${n} / ${limit} 字`;
  $('captionCounter').style.color = n > limit ? 'var(--danger)' : '';
}

function renderTags() {
  const box = $('tagBox');
  box.querySelectorAll('.chip').forEach((c) => c.remove());
  state.tags.forEach((tag, idx) => {
    const chip = document.createElement('span');
    chip.className = 'chip';
    chip.innerHTML = `#${esc(tag)} <b data-idx="${idx}">×</b>`;
    chip.querySelector('b').addEventListener('click', () => {
      state.tags.splice(idx, 1); renderTags();
    });
    box.insertBefore(chip, tagInput);
  });
  renderPreview();
}

function addTag(raw) {
  const tag = String(raw || '').replace(/^#+/, '').replace(/\s+/g, '').trim();
  if (!tag) return;
  if (!state.tags.includes(tag)) {
    state.tags.push(tag);
    saveRecentTags(tag);
    renderTags();
    renderQuickTags();
  }
  tagInput.value = '';
}

tagInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' || e.key === ',' || e.key === '，') {
    e.preventDefault(); addTag(tagInput.value);
  } else if (e.key === 'Backspace' && !tagInput.value && state.tags.length) {
    state.tags.pop(); renderTags();
  }
});
tagInput.addEventListener('blur', () => { if (tagInput.value.trim()) addTag(tagInput.value); });

function saveRecentTags(tag) {
  try {
    const key = 'dy_recent_tags';
    let arr = JSON.parse(localStorage.getItem(key) || '[]');
    arr = [tag].concat(arr.filter((t) => t !== tag)).slice(0, 12);
    localStorage.setItem(key, JSON.stringify(arr));
  } catch (e) { /* ignore */ }
}

function renderQuickTags() {
  const wrap = $('tagQuick');
  let recent = [];
  try { recent = JSON.parse(localStorage.getItem('dy_recent_tags') || '[]'); } catch (e) { recent = []; }
  wrap.innerHTML = '';
  recent.filter((t) => !state.tags.includes(t)).slice(0, 10).forEach((t) => {
    const el = document.createElement('span');
    el.className = 'tag-tip';
    el.textContent = '#' + t;
    el.addEventListener('click', () => addTag(t));
    wrap.appendChild(el);
  });
}

function renderPreview() {
  const cap = captionInput.value.trim();
  const tags = state.tags.map((t) => `<span class="pv-tag">#${esc(t)}</span>`).join(' ');
  const title = titleInput.value.trim();
  const typeName = { video: '视频', image: '图文', text: '文字' }[state.postType];
  const n = state.files.length;
  const media = state.postType === 'video'
    ? (n ? `🎬 ${esc(state.files[0].original_name || state.files[0].name)}` : '（还没选视频）')
    : (n ? `🖼 ${n} 张图片` : (state.postType === 'image' ? '（还没选图片）' : '（无配图）'));

  $('previewType').textContent = `· ${typeName}作品`;
  const parts = [media];
  if (title) parts.push('【标题】' + esc(title));
  if (cap) parts.push(esc(cap));
  if (tags) parts.push(tags);
  const cart = ($('cartInput') ? $('cartInput').value.trim() : '');
  if (cart) parts.push('🛒 购物车：' + esc(cart));
  $('previewBody').innerHTML = parts.join('\n');
}

captionInput.addEventListener('input', () => { updateCounter(); renderPreview(); });
titleInput.addEventListener('input', renderPreview);

/* ============================================================
   发布 / 停止（控制台）
   ============================================================ */
function validate() {
  const rule = TYPE_RULES[state.postType];
  const n = state.files.length;
  const picked = state.accounts.filter((a) => state.selected.has(a.id));
  const notPublish = picked.filter((a) => !a.is_publish);
  if (notPublish.length) {
    return `「${notPublish[0].display_name}」不是发布号，不能用来发布`;
  }
  if (state.postType === 'video') {
    if (n !== 1) return '请先选择 1 个视频文件';
  } else if (state.postType === 'image') {
    if (n < rule.min) return `图文作品至少需要 ${rule.min} 张图片`;
    if (n > rule.max) return `图文作品最多 ${rule.max} 张图片`;
  } else {
    if (!captionInput.value.trim()) return '文字作品需要填写正文';
    if (captionInput.value.length > 8000) return '正文超过 8000 字上限';
  }
  if (!captionInput.value.trim() && !titleInput.value.trim()) return '标题和正文至少要填一个';
  if (!state.selected.size) return '请先选择要发布的账号';
  // 背景音乐：选了"搜索"却没填歌名 / 选了"上传"却没选文件 —— 都要拦下来说清楚
  const mErr = musicError();
  if (mErr) return mErr;
  return '';
}

/* ----------------------------------------------------------------------------
   背景音乐（控制台）
   ---------------------------------------------------------------------------- */
state.music = state.music || { mode: 'none', keyword: '', file: '', name: '' };

function musicError() {
  if (!window.MUSIC) return '';
  return MUSIC.validate(state.music.mode, state.music.keyword, state.music.file);
}

function syncMusicUI() {
  const box = $('musicBox');
  if (box && window.MUSIC) MUSIC.sync(box);
  const st = $('musicStatus');
  if (st) {
    st.textContent = state.music.file
      ? ('已选：' + (state.music.name || state.music.file))
      : '还没选文件';
  }
}

function initMusic() {
  const sel = $('musicMode');
  if (!sel || !window.MUSIC) return;
  if (!sel.options.length) sel.innerHTML = MUSIC.optionsHtml();
  sel.value = state.music.mode || 'none';

  if ($('musicKeyword')) {
    $('musicKeyword').addEventListener('input', () => {
      state.music.keyword = $('musicKeyword').value;
      updatePublishButton();
    });
  }

  // 下拉一变：存进 state、切换显示、重新校验按钮
  sel.addEventListener('change', () => {
    state.music.mode = sel.value;
    syncMusicUI();
    updatePublishButton();
  });

  if ($('btnMusicPick')) {
    $('btnMusicPick').addEventListener('click', () => $('musicFile').click());
  }

  if ($('musicFile')) {
    $('musicFile').setAttribute('accept', MUSIC.ACCEPT);
    $('musicFile').addEventListener('change', async (ev) => {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      const st = $('musicStatus');
      st.textContent = '正在上传 ' + f.name + '…';
      try {
        // ⚠ 这里必须走 FormData（MUSIC.upload 里做的），post() 发的是 JSON 传不了文件
        const d = await MUSIC.upload(f);
        state.music.file = d.path;
        state.music.name = d.name || f.name;
        const bits = [state.music.name];
        if (d.size_text) bits.push(d.size_text);
        if (d.duration_text) bits.push(d.duration_text);
        st.textContent = '已选：' + bits.join(' · ');
        toast('音乐已上传', 'ok');
      } catch (e) {
        state.music.file = '';
        state.music.name = '';
        st.textContent = '上传失败：' + e.message;
        toast(e.message, 'err');
      }
      updatePublishButton();
    });
  }

  syncMusicUI();
}

function updatePublishButton() {
  const btn = $('btnPublish');
  const err = validate();
  btn.disabled = !!err;
  if (err) {
    btn.textContent = err;
  } else {
    const names = state.selected.size > 1 ? `${state.selected.size} 个账号` : '该账号';
    btn.textContent = `发布到${names}（${state.sched === 'sequential' ? '串行' : '并行'}）`;
  }
}

$('btnPublish').addEventListener('click', async () => {
  const err = validate();
  if (err) return toast(err, 'err');

  const accounts = state.accounts.filter((a) => state.selected.has(a.id));
  const needLogin = accounts.filter((a) => a.status !== 'ready');
  if (needLogin.length) {
    if (!confirm(`以下账号登录状态异常，可能发布失败：\n${needLogin.map((a) => a.display_name).join('、')}\n\n仍要继续吗？`)) return;
  }
  if (state.postType === 'text' && state.files.length === 0) {
    if (!confirm('文字作品没有配图。抖音长图文通常要求至少 1 张配图，\n没有配图可能会发布失败。\n\n仍要继续吗？')) return;
  }

  const btn = $('btnPublish');
  btn.disabled = true;
  try {
    const res = await post('/api/publish', {
      account_ids: Array.from(state.selected),
      post_type: state.postType,
      files: state.files.map((f) => f.rel_path || f.path),
      title: titleInput.value.trim(),
      caption: captionInput.value.trim(),
      tags: state.tags,
      mode: state.sched,
      cart: ($('cartInput') ? $('cartInput').value.trim() : ''),
      cover: (state.cover && state.cover.file) || '',
      cover_token: (state.cover && state.cover.token) || '',
      // 背景音乐：字段名跟后端约定的一致（MUSIC.collect 保证三处写法一样）
      ...(window.MUSIC
        ? MUSIC.collect(state.music.mode, state.music.keyword, state.music.file)
        : {}),
    });
    toast(`已提交 ${res.count} 个发布任务（${res.mode === 'sequential' ? '串行' : '并行'}）`, 'ok');
    await tick();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    updatePublishButton();
  }
});

($('btnStop') || {addEventListener(){}}).addEventListener('click', async () => {
  const running = state.jobs.filter((j) => j.status === 'running' || j.status === 'pending');
  if (!running.length) return toast('当前没有正在运行的任务');
  if (!confirm(`确定停止全部 ${running.length} 个运行中的任务吗？`)) return;
  try {
    const res = await post('/api/stop-all');
    toast(`已发送停止指令（${res.stopped} 个任务）`, 'ok');
    await tick();
  } catch (e) { toast(e.message, 'err'); }
});

$('btnClearJobs').addEventListener('click', async () => {
  try { await post('/api/jobs/clear-finished'); await tick(); }
  catch (e) { toast(e.message, 'err'); }
});

/* ============================================================
   任务渲染
   ============================================================ */
function fmtCountdown(sec) {
  const n = Math.max(0, Math.round(sec));
  const m = Math.floor(n / 60);
  const ss = n % 60;
  return String(m).padStart(2, '0') + ':' + String(ss).padStart(2, '0');
}

function applyCountdown() {
  const jobs = (state.jobs || []);
  jobs.forEach((job) => {
    const node = jobNodes.get(job.id);
    if (!node || !node.cd) return;
    const na = Number(job.next_at || 0);
    const left = na ? (na - Date.now() / 1000) : 0;
    if (left > 0) {
      node.cd.textContent = '⏳ 下一条 ' + fmtCountdown(left);
      node.cd.style.display = '';
    } else {
      node.cd.textContent = '';
      node.cd.style.display = 'none';
    }
  });
}

setInterval(() => { try { applyCountdown(); } catch (e) {} }, 1000);

function renderJobs() {
  const list = $('jobList');
  const jobs = state.jobs;
  $('jobEmpty').classList.toggle('hidden', jobs.length > 0);

  const seen = new Set();
  jobs.forEach((job) => {
    seen.add(job.id);
    let node = jobNodes.get(job.id);
    if (!node) {
      const el = document.createElement('div');
      el.className = 'job';
      el.innerHTML = `
        <div class="job-head">
          <span class="dot"></span>
          <b class="job-name"></b>
          <span class="job-kind"></span>
          <span class="job-status"></span>
          <span class="job-cd"></span>
        </div>
        <div class="job-bar"><i></i></div>
        <div class="job-msg"></div>
        <div class="job-log"></div>
        <div class="job-actions"></div>`;
      list.appendChild(el);
      node = {
        el,
        name: el.querySelector('.job-name'),
        kind: el.querySelector('.job-kind'),
        status: el.querySelector('.job-status'),
        cd: el.querySelector('.job-cd'),
        bar: el.querySelector('.job-bar i'),
        msg: el.querySelector('.job-msg'),
        log: el.querySelector('.job-log'),
        actions: el.querySelector('.job-actions'),
        logCount: -1,
        hasStop: false,
      };
      jobNodes.set(job.id, node);
    }

    node.name.textContent = job.nickname || job.account_id || '任务';
    const src = job.source === 'agent' ? '🤖 ' : '';
    node.kind.textContent = job.kind === 'publish'
      ? `${src}${job.kind_text}·${job.post_type_text || ''}·${job.publish_mode_text || ''}`
      : `${src}${job.kind_text}`;
    node.status.textContent = job.status_text;
    node.status.className = 'job-status st-' + job.status;
    node.el.querySelector('.dot').className = 'dot ' + (
      job.status === 'success' ? 'dot-ok'
        : job.status === 'failed' ? 'dot-bad'
          : job.status === 'running' || job.status === 'pending' ? 'dot-wait' : ''
    );
    node.bar.style.width = (job.progress || 0) + '%';
    node.msg.textContent = job.message || '';

    const canStop = job.status === 'running' || job.status === 'pending';
    if (canStop && !node.hasStop) {
      const btn = document.createElement('button');
      btn.className = 'btn btn-ghost btn-sm';
      btn.textContent = '停止';
      btn.addEventListener('click', async () => {
        try { await post(`/api/jobs/${job.id}/stop`); toast('已发送停止指令'); }
        catch (e) { toast(e.message, 'err'); }
      });
      node.actions.appendChild(btn);
      node.hasStop = true;
    } else if (!canStop && node.hasStop) {
      node.actions.querySelectorAll('button').forEach((b) => b.remove());
      node.hasStop = false;
    }

    const existingLink = node.actions.querySelector('a');
    if (job.screenshot && !existingLink) {
      const a = document.createElement('a');
      a.href = job.screenshot; a.target = '_blank'; a.textContent = '查看失败截图';
      node.actions.appendChild(a);
    }

    const logs = job.logs || [];
    if (logs.length !== node.logCount) {
      const atBottom = node.log.scrollHeight - node.log.scrollTop - node.log.clientHeight < 30;
      node.log.textContent = logs.map((l) => `[${fmtClock(l.t)}] ${l.msg}`).join('\n');
      node.logCount = logs.length;
      if (atBottom || job.status === 'running') node.log.scrollTop = node.log.scrollHeight;
    }
  });

  Array.from(jobNodes.keys()).forEach((id) => {
    if (!seen.has(id)) { jobNodes.get(id).el.remove(); jobNodes.delete(id); }
  });
}

/* ============================================================
   百应选品（提取商品图和商品链接）
   ============================================================ */
async function renderProductAccounts() {
  const sel = $('prodAccount');
  if (!sel) return;
  try {
    const data = await api('/api/product/accounts');
    const accounts = data.accounts || [];
    const cur = sel.value || data.picked || '';
    sel.innerHTML = '';
    if (!accounts.length) {
      const o = document.createElement('option');
      o.value = '';
      o.textContent = '（还没有百应号）';
      sel.appendChild(o);
      $('btnExtractProduct').disabled = true;
      $('prodTip').innerHTML =
        '⚠ 账号库里还没有<strong>百应号</strong>。<br>' +
        '请点控制台左上角的「<strong>＋ 百应账号</strong>」登录一次抖音电商百应（达人工作台），' +
        '登录成功后账号卡片上会出现橙色的「百应」徽标。<br>' +
        '（如果某个号只是漏标了，可以在它的卡片上点「＋百应」补上）';
      return;
    }
    $('btnExtractProduct').disabled = false;
    accounts.forEach((a) => {
      const o = document.createElement('option');
      o.value = a.id;
      o.textContent = a.nickname + '（' + a.status + '）';
      sel.appendChild(o);
    });
    if (cur && accounts.some((a) => a.id === cur)) sel.value = cur;
  } catch (e) { /* 忽略 */ }
}

$('btnProbeBuyin').addEventListener('click', async () => {
  if (!confirm('「探测页面」会打开百应并把它当前页面上可见的按钮/输入框/链接导出来，\n用来排查选择器对不对。\n\n现在开始吗？')) return;
  try {
    await post('/api/product/extract', {
      probe: true,
      account_id: $('prodAccount').value,
    });
    toast('已提交探测任务，结果看「控制台 → 任务与日志」', 'ok');
    switchView('console');
    await tick();
  } catch (e) { toast(e.message, 'err'); }
});

$('btnExtractProduct').addEventListener('click', async () => {
  const url = $('prodUrl').value.trim();
  const keyword = $('prodKeyword').value.trim();
  if (!url && !keyword) return toast('请填写商品链接，或者填一个搜索关键词', 'err');
  const btn = $('btnExtractProduct');
  btn.disabled = true;
  try {
    await post('/api/product/extract', {
      url, keyword,
      account_id: $('prodAccount').value,
      image_limit: parseInt($('prodImageLimit').value, 10),
    });
    toast('已提交选品任务，会打开百应页面去提取', 'ok');
    switchView('console');
    await tick();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    btn.disabled = false;
  }
});

/** 选品任务完成后：把商品图自动放进参考图，并记住商品链接 */
function consumeProductResult(job) {
  // 用 Set 记已处理的任务，轮询多少次都只处理一次（之前用单个变量会被刷屏）
  if (!state.consumedProducts) state.consumedProducts = new Set();
  if (state.consumedProducts.has(job.id)) return;
  state.consumedProducts.add(job.id);
  if (state.consumedProducts.size > 40) state.consumedProducts.clear();

  const r = job.result || {};
  const files = (r.files || []).map((f) => ({
    name: f.name, rel_path: f.rel_path, path: f.path,
    original_name: f.original_name, size_text: f.size_text,
    dimension: f.dimension || '', kind: 'image', source_url: f.source_url || '',
  }));
  files.forEach((f) => { if (genImages.length < 2) genImages.push(f); });
  if (r.url) {
    state.lastProductUrl = r.url;
    if (!$('cartInput').value.trim()) $('cartInput').value = r.url;
  }
  const title = (r.title || '').trim() || '商品';
  const dims = files.map((f) => f.dimension).filter(Boolean);
  const tooSmall = files.filter((f) => {
    const m = /(\d+)×(\d+)/.exec(f.dimension || '');
    return m && Math.min(parseInt(m[1], 10), parseInt(m[2], 10)) < 256;
  });
  $('prodTip').innerHTML =
    '✅ 已提取：<strong>' + esc(title.slice(0, 40)) + '</strong>' +
    (r.price ? '（' + esc(r.price) + '）' : '') +
    '<br>商品图 ' + files.length + ' 张已加入下面的参考图' +
    (dims.length ? '（尺寸 ' + esc(dims.join('、')) + '）' : '') +
    '；商品链接已填进控制台的购物车栏。' +
    (r.url ? '<br>链接：<code>' + esc(r.url) + '</code>' : '') +
    (tooSmall.length
      ? '<br>⚠ 有 ' + tooSmall.length + ' 张图边长不足 256 像素，AI 生成视频可能会拒收，建议换更清晰的商品图。'
      : '');
  toast('商品已提取，图片已加入参考图，链接已填进购物车', 'ok');
  loadRecent();
  renderVideoPage();
}







async function loadRollbacks() {
  try {
    const res = await api('/api/update/rollbacks');
    const sel = $('rollbackList');
    if (!sel) return;
    const items = res.items || [];
    if (!items.length) {
      sel.innerHTML = '<option value="">（还没有回滚点，成功更新一次后就会有）</option>';
      return;
    }
    sel.innerHTML = items.map(it =>
      '<option value="' + esc(it.name) + '">v' + esc(it.version) + ' · ' +
      esc((it.at || '').replace('_', ' ')) + ' · ' + (it.size / 1048576).toFixed(1) + ' MB</option>'
    ).join('');
  } catch (e) { /* 忽略 */ }
}

if ($('btnRollback')) {
  $('btnRollback').addEventListener('click', async () => {
    const name = $('rollbackList').value;
    if (!name) return toast('还没有可回滚的版本', 'err');
    if (!confirm('确定回滚？\n\n程序会关闭并替换成旧版本，然后自动重新打开。\n' +
                 '你的账号、登录态、API Key、素材、链接库都不会变。')) return;
    try {
      const res = await post('/api/update/rollback', { name });
      $('updateResult').innerHTML = '✅ ' + esc(res.message || '正在回滚');
      toast('正在回滚，程序稍后会自动重启', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
}


if ($('btnDiag')) {
  $('btnDiag').addEventListener('click', async () => {
    const btn = $('btnDiag');
    btn.disabled = true;
    $('diagResult').textContent = '正在收集（截图可能慢几秒）…';
    try {
      const res = await post('/api/diag/export', {});
      $('diagResult').innerHTML =
        '✅ 已生成：<b>' + esc(res.name) + '</b>（' + (res.size / 1048576).toFixed(2) + ' MB）<br>' +
        '<a href="/api/diag/download/' + encodeURIComponent(res.name) + '" download>点这里保存</a>' +
        ' · 位置：' + esc(res.path);
      toast('诊断包已生成', 'ok');
    } catch (e) {
      $('diagResult').innerHTML = '⚠ ' + esc(e.message);
    } finally { btn.disabled = false; }
  });
}

/* ============================================================
   登录态过期提醒
   ============================================================ */
let loginAlertHidden = false;

// 购物车限额提示：启动时拉一次，之后每 30 秒看一次
if (typeof window !== "undefined") {
  document.addEventListener("DOMContentLoaded", () => {
    try { renderCartLimitAlert(); } catch (e) {}
    setInterval(() => { try { renderCartLimitAlert(); } catch (e) {} }, 30000);
  });
}


/* 购物车额度用完的发布号：顶部提示 */
async function renderCartLimitAlert() {
  try {
    const res = await api('/api/accounts/cart-limit');
    const box = cartAlert;
    if (!box) return;
    const list = (res && res.accounts) || [];
    if (!list.length) { box.classList.add('hidden'); return; }
    cartAlertText.textContent =
      '有 ' + list.length + ' 个发布号的购物车额度已用完（这些号发作品会带不了购物车）';
    cartAlertList.innerHTML = list.map(a =>
      '<span class="login-alert-item">' +
        '<span class="who">' + esc(a.name || a.id) + '</span>' +
        '<span class="role">购物车已限额</span>' +
        '<button data-cartclear="' + esc(a.id) + '">额度恢复了</button>' +
      '</span>').join('');
    box.classList.remove('hidden');
    box.querySelectorAll('[data-cartclear]').forEach((b) => {
      b.onclick = async () => {
        try {
          await api('/api/accounts/' + b.dataset.cartclear + '/cart-limit/clear', {method: 'POST'});
          renderCartLimitAlert();
        } catch (e) { toast(e.message, 'err'); }
      };
    });
    const x = cartAlertX;
    if (x && !x._bound) { x._bound = true; x.onclick = () => box.classList.add('hidden'); }
  } catch (e) { /* 静默 */ }
}

async function renderLoginAlert() {
  try {
    const res = await api('/api/accounts/need-login');
    const box = $('loginAlert');
    if (!box) return;
    const list = (res && res.accounts) || [];
    if (!list.length) { box.classList.add('hidden'); return; }
    if (loginAlertHidden) return;

    $('loginAlertText').textContent =
      '有 ' + list.length + ' 个账号登录态已过期，需要重新登录才能继续发布';
    $('loginAlertList').innerHTML = list.map(a =>
      '<span class="login-alert-item">' +
        '<span class="who">' + esc(a.display_name || a.id) + '</span>' +
        '<span class="role">' + esc(a.role_short || '') + '</span>' +
        '<button data-relogin="' + esc(a.id) + '" data-role="' +
          esc((a.roles && a.roles[0]) || 'publish') + '">去重新登录</button>' +
      '</span>').join('');
    box.classList.remove('hidden');
  } catch (e) { /* 静默 */ }
}

document.addEventListener('click', async (e) => {
  const close = e.target.closest('#btnLoginAlertClose');
  if (close) { loginAlertHidden = true; $('loginAlert').classList.add('hidden'); return; }
  const btn = e.target.closest('[data-relogin]');
  if (!btn) return;
  const id = btn.dataset.relogin;
  const role = btn.dataset.role || 'publish';
  try {
    await post('/api/accounts/' + id + '/roles/' + role);
    toast('已打开登录窗口，请完成登录', 'ok');
    loginAlertHidden = true;
    $('loginAlert').classList.add('hidden');
  } catch (err) { toast(err.message, 'err'); }
});



/* ============================================================
   素材库：搜索 / 标签 / 分组 / 批量
   ============================================================ */
state.mediaPicked = state.mediaPicked || new Set();
state.mediaTagFilter = state.mediaTagFilter || [];
state.mediaFacets = { tags: [], groups: [] };

async function loadMedia() {
  try {
    const p = new URLSearchParams();
    if ($('mediaSearch').value.trim()) p.set('q', $('mediaSearch').value.trim());
    if ($('mediaKind').value) p.set('kind', $('mediaKind').value);
    if ($('mediaSort').value) p.set('sort', $('mediaSort').value);
    if (state.mediaTagFilter.length) p.set('tags', state.mediaTagFilter.join(','));
    const res = await api('/api/media/search?' + p.toString());
    state.mediaFacets = res.facets || { tags: [], groups: [] };
    renderMediaGrid(res.items || []);
    renderMediaTags();
  } catch (e) { /* 静默 */ }
}

function renderMediaTags() {
  const box = $('mediaTagBar');
  if (!box) return;
  const tags = state.mediaFacets.tags || [];
  const groups = state.mediaFacets.groups || [];
  box.innerHTML =
    tags.map(([t, n]) =>
      '<span class="media-tag' + (state.mediaTagFilter.includes(t) ? ' on' : '') +
      '" data-tag="' + esc(t) + '">' + esc(t) + ' ' + n + '</span>').join('') +
    groups.map(([g, n]) =>
      '<span class="media-tag" data-group="' + esc(g) + '">📁 ' + esc(g) + ' ' + n + '</span>').join('');
}

function renderMediaGrid(items) {
  const box = $('mediaGrid');
  $('mediaCount').textContent = items.length + ' 个';
  $('mediaEmpty').style.display = items.length ? 'none' : '';
  box.innerHTML = items.map((it) => {
    const on = state.mediaPicked.has(it.name);
    const thumb = it.kind === 'image'
      ? '<img class="thumb" src="/uploads/' + encodeURIComponent(it.name) + '" loading="lazy">'
      : '<div class="ph">' + kindIcon(it.kind) + '</div>';
    const tags = (it.tags || []).map(t => '<span>' + esc(t) + '</span>').join('');
    return '<div class="media-card' + (on ? ' on' : '') + '" data-name="' + esc(it.name) + '">' +
      thumb + '<div class="chk"></div>' +
      (tags ? '<div class="tg">' + tags + '</div>' : '') +
      '<div class="nm" title="' + esc(it.name) + '">' + esc(it.name) + '</div>' +
    '</div>';
  }).join('');
  renderMediaBatch();
}

function renderMediaBatch() {
  const n = state.mediaPicked.size;
  $('mediaBatchBar').classList.toggle('hidden', n === 0);
  $('mediaBatchCount').textContent = '已选 ' + n + ' 个';
}

async function mediaBatch(action, extra) {
  const names = Array.from(state.mediaPicked);
  if (!names.length) return;
  if (action === 'delete' && !confirm('删除选中的 ' + names.length + ' 个素材？（会移到回收站，不是彻底删）')) return;
  try {
    const res = await post('/api/media/batch', Object.assign({ names, action }, extra || {}));
    state.mediaFacets = res.facets || state.mediaFacets;
    toast('完成 ' + res.done + ' 个' + (res.failed.length ? ('，失败 ' + res.failed.length) : ''), 'ok');
    if (action === 'delete') state.mediaPicked.clear();
    await loadMedia();
    if (typeof refreshUploads === 'function') refreshUploads();
  } catch (e) { toast(e.message, 'err'); }
}

if ($('mediaGrid')) {
  $('mediaGrid').addEventListener('click', (e) => {
    const card = e.target.closest('.media-card');
    if (!card) return;
    const name = card.dataset.name;
    if (state.mediaPicked.has(name)) state.mediaPicked.delete(name);
    else state.mediaPicked.add(name);
    card.classList.toggle('on');
    renderMediaBatch();
  });
  $('mediaTagBar').addEventListener('click', (e) => {
    const t = e.target.closest('[data-tag]');
    if (t) {
      const tag = t.dataset.tag;
      const i = state.mediaTagFilter.indexOf(tag);
      if (i >= 0) state.mediaTagFilter.splice(i, 1); else state.mediaTagFilter.push(tag);
      return loadMedia();
    }
    const g = e.target.closest('[data-group]');
    if (g) { $('mediaSearch').value = g.dataset.group; loadMedia(); }
  });
  let mediaTimer = null;
  const debounce = () => { clearTimeout(mediaTimer); mediaTimer = setTimeout(loadMedia, 350); };
  $('mediaSearch').addEventListener('input', debounce);
  $('mediaKind').addEventListener('change', loadMedia);
  $('mediaSort').addEventListener('change', loadMedia);
  $('btnMediaTag').addEventListener('click', () => {
    const tags = $('mediaBatchTags').value.split(',').map(x => x.trim()).filter(Boolean);
    if (!tags.length) return toast('先填标签，逗号分隔', 'err');
    mediaBatch('add_tags', { tags });
  });
  $('btnMediaGroup').addEventListener('click', () => {
    const g = $('mediaBatchTags').value.trim();
    if (!g) return toast('先在输入框里填分组名', 'err');
    mediaBatch('set_group', { group: g });
  });
  $('btnMediaDelete').addEventListener('click', () => mediaBatch('delete'));
  $('btnMediaClear').addEventListener('click', () => {
    state.mediaPicked.clear(); loadMedia();
  });
}

/* ============================================================
   文案 / 标题模板库
   ============================================================ */
async function loadTemplates() {
  try {
    const p = new URLSearchParams();
    if ($('tplKind').value) p.set('kind', $('tplKind').value);
    if ($('tplCategory').value) p.set('category', $('tplCategory').value);
    const res = await api('/api/templates?' + p.toString());
    const items = res.items || [];
    $('tplCount').textContent = items.length + ' 条';
    const cats = res.categories || [];
    const cur = $('tplCategory').value;
    $('tplCategory').innerHTML = '<option value="">全部品类</option>' +
      cats.map(c => '<option value="' + esc(c.category) + '">' + esc(c.category) +
                    ' (' + c.count + ')</option>').join('');
    $('tplCategory').value = cur;
    $('tplList').innerHTML = items.length ? items.map(it =>
      '<div class="tpl-item" data-id="' + esc(it.id) + '">' +
        '<span class="tpl-badge">' + esc(({title:'标题',caption:'正文',tag:'标签'})[it.kind] || it.kind) + '</span>' +
        '<span class="tpl-text">' + esc(it.text) + '</span>' +
        '<span class="tpl-cat">' + esc(it.category || '') + '</span>' +
        '<button class="tpl-del" data-del="' + esc(it.id) + '" title="删除">✕</button>' +
      '</div>').join('') : '<div class="empty">还没有模板</div>';
  } catch (e) { /* 静默 */ }
}

if ($('tplList')) {
  $('tplList').addEventListener('click', async (e) => {
    const del = e.target.closest('[data-del]');
    if (del) {
      e.stopPropagation();
      if (!confirm('删除这条模板？')) return;
      await request('DELETE', '/api/templates', { id: del.dataset.del });
      return loadTemplates();
    }
    const it = e.target.closest('.tpl-item');
    if (!it) return;
    const text = it.querySelector('.tpl-text').textContent;
    const isTitle = it.querySelector('.tpl-badge').textContent === '标题';
    const box = isTitle ? document.querySelector('#titleInput') : document.querySelector('#captionInput');
    if (box) {
      box.value = text;
      box.dispatchEvent(new Event('input', { bubbles: true }));
      toast('已填入' + (isTitle ? '标题' : '文案') + '框，占位符记得替换', 'ok');
    } else {
      await navigator.clipboard.writeText(text).catch(() => {});
      toast('已复制到剪贴板', 'ok');
    }
  });
  $('tplKind').addEventListener('change', loadTemplates);
  $('tplCategory').addEventListener('change', loadTemplates);
  $('btnTplAdd').addEventListener('click', async () => {
    const box = document.querySelector('#titleInput');
    const text = (box && box.value.trim()) || prompt('要存成模板的内容：');
    if (!text) return;
    const kind = prompt('类型？title=标题 / caption=正文 / tag=话题标签', 'title') || 'title';
    const category = prompt('品类？（比如 女装 / 童装 / 通用）', '通用') || '通用';
    try {
      await post('/api/templates', { text, kind, category });
      toast('已存进模板库', 'ok');
      loadTemplates();
    } catch (err) { toast(err.message, 'err'); }
  });
}

/* ============================================================
   封面选区
   ============================================================ */
state.cover = state.cover || { token: '', file: '', path: '', frames: [], best: '' };

function coverVideoName() {
  // 用当前选中的视频（发布预览里的第一个视频）
  const files = (state.selectedFiles || state.files || []);
  const list = Array.isArray(files) ? files : [];
  const v = list.find(f => (f.kind === 'video')) ||
            list.find(f => /\.(mp4|mov|webm|mkv|avi)$/i.test(f.name || f));
  return v ? (v.name || v) : '';
}

function renderCoverPanel() {
  const box = $('coverList');
  const c = state.cover;
  if (!c.frames.length) { $('coverPanel').classList.add('hidden'); return; }
  $('coverPanel').classList.remove('hidden');
  box.innerHTML = c.frames.map(f =>
    '<div class="cover-item' + (f.file === c.file ? ' picked' : '') + '" data-file="' + esc(f.file) + '">' +
      '<img src="/api/cover/frame/' + encodeURIComponent(c.token) + '/' + encodeURIComponent(f.file) + '" loading="lazy">' +
      '<div class="cover-meta">' +
        '<span class="' + (f.index === c.bestIndex ? 'cover-best' : '') + '">' +
        (f.index === c.bestIndex ? '★ ' : '') + f.at.toFixed(1) + 's · ' + f.score.toFixed(0) + '分' +
        '</span>' +
      '</div>' +
    '</div>').join('');
  if (c.file) {
    $('coverStatus').innerHTML = '已选封面：<b>' + esc(c.file) + '</b>（发布时会自动设成竖版+横版）';
  }
}

// 背景音乐（要放在封面之后，DOM 已经就绪）
if (window.MUSIC) {
  try {
    initMusic();
    window.__musicInitOk = true;
  } catch (e) {
    // 不静默吞掉 —— 之前就是吞掉了才查不出为什么下拉是空的
    window.__musicInitErr = String(e && e.message);
    if (window.console) console.error('音乐区初始化失败：', e);
  }
}

if ($('btnCoverPick')) {
  $('btnCoverPick').addEventListener('click', async () => {
    const name = coverVideoName();
    if (!name) return toast('先在下面选一个视频作品', 'err');
    const btn = $('btnCoverPick');
    btn.disabled = true;
    $('coverStatus').textContent = '正在抽帧（要几秒）…';
    try {
      const res = await post('/api/cover/candidates', { name, count: 7 });
      state.cover = {
        token: res.token, frames: res.frames || [], bestIndex: res.best_index,
        best: res.best_file || '', file: res.best_file || '', path: '',
      };
      renderCoverPanel();
      toast('抽了 ' + (res.frames || []).length + ' 帧，已自动选中评分最高的一张', 'ok');
    } catch (e) {
      $('coverStatus').innerHTML = '⚠ ' + esc(e.message);
    } finally { btn.disabled = false; }
  });

  $('coverList').addEventListener('click', (e) => {
    const it = e.target.closest('.cover-item');
    if (!it) return;
    state.cover.file = it.dataset.file;
    renderCoverPanel();
  });

  $('btnCoverAuto').addEventListener('click', () => {
    if (!state.cover.frames.length) return toast('先抽帧', 'err');
    state.cover.file = state.cover.best;
    renderCoverPanel();
    toast('已选中评分最高的一张', 'ok');
  });

  $('btnCoverClear').addEventListener('click', () => {
    state.cover = { token: '', file: '', path: '', frames: [], best: '' };
    $('coverPanel').classList.add('hidden');
    $('coverStatus').textContent = '已清除封面（抖音会自己抽帧）';
  });
}

/* ============================================================
   常用问题
   ============================================================ */
let faqItems = [];
let faqOpen = false;

async function loadFaq() {
  try {
    const res = await api('/api/faq');
    faqItems = (res && res.items) || [];
  } catch (e) {
    faqItems = [];
  }
  renderFaq();
}

function renderFaq() {
  const box = $('faqList');
  if (!box) return;
  if (!faqItems.length) {
    box.innerHTML = '<div class="faq-empty">还没有常用问题。在输入框写好一句话，' +
      '点上面的「＋ 存为常用问题」就能存起来。</div>';
    return;
  }
  box.innerHTML = faqItems.map((it, i) =>
    '<div class="faq-item" data-i="' + i + '">' +
      '<span class="faq-item-text">' + esc(it.text) + '</span>' +
      '<button class="faq-del" data-del="' + esc(it.id || '') + '" title="删除这条">✕</button>' +
    '</div>').join('');
}

function toggleFaq(force) {
  faqOpen = (force === undefined) ? !faqOpen : !!force;
  $('faqPanel').classList.toggle('hidden', !faqOpen);
  $('btnFaq').classList.toggle('active', faqOpen);
  if (faqOpen) loadFaq();
}

if ($('btnFaq')) {
  $('btnFaq').addEventListener('click', () => toggleFaq());

  // 点条目 -> 填进输入框（不是直接发送，用户可以改完再发）
  $('faqList').addEventListener('click', (e) => {
    const del = e.target.closest('.faq-del');
    if (del) {
      e.stopPropagation();
      deleteFaq(del.dataset.del);
      return;
    }
    const row = e.target.closest('.faq-item');
    if (!row) return;
    const it = faqItems[Number(row.dataset.i)];
    if (!it) return;
    const input = $('chatInput');
    input.value = it.text;
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 160) + 'px';
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
    toggleFaq(false);
    toast('已填入输入框，可以直接发送', 'ok');
  });

  // 把当前输入框的内容存成常用问题
  $('btnFaqManage').addEventListener('click', async () => {
    const text = $('chatInput').value.trim();
    if (!text) {
      toast('先在输入框里写好一句话', 'err');
      $('chatInput').focus();
      return;
    }
    try {
      const res = await post('/api/faq', { text });
      faqItems = res.items || faqItems;
      renderFaq();
      toast('已存为常用问题', 'ok');
    } catch (e) { toast(e.message, 'err'); }
  });
}

async function deleteFaq(id) {
  if (!confirm('删除这条常用问题？')) return;
  try {
    const res = await request('DELETE', '/api/faq', { id });
    faqItems = res.items || [];
    renderFaq();
    toast('已删除', 'ok');
  } catch (e) { toast(e.message, 'err'); }
}

/* ============================================================
   检查更新
   ============================================================ */
async function loadUpdateChannels() {
  // 非维护者只会拿到「稳定版」，测试版选项根本不会渲染出来
  try {
    const info = await api('/api/update/channels');
    const sel = $('updateChannel');
    if (!sel || !info || !info.channels) return;
    sel.innerHTML = info.channels.map(c =>
      '<option value="' + esc(c.value) + '">' + esc(c.label) + '</option>').join('');
    sel.value = info.current || 'stable';
    const tip = $('maintainerTip');
    if (tip) tip.style.display = info.maintainer ? '' : 'none';
  } catch (e) { /* 忽略 */ }
}

async function showVersion() {
  try {
    const info = await api('/api/update/check');
    $('versionHint').textContent = 'v' + (info.local || '-');
    if (info.channel) $('updateChannel').value = info.channel;
  } catch (e) { /* 忽略 */ }
}


/* ⚠ 这里原本有一整套「检查更新 -> 确认 -> 下载」的逻辑，已删除。
   原因：它只调 /api/update/install 下载，**从不调 /api/update/apply**，
   所以文件下下来了但**软件永远不重启、更新不生效**。
   而且它和 static/update.js 那套抢同一个按钮，两边打架。
   现在统一由 update.js 负责整条链路：
     检查 -> 下载进度条 -> 立即更新 -> 关软件 -> 独立更新窗口 -> 问是否重启
   showVersion / silentUpdateCheck 这两个只读提示的函数保留。 */

/** 启动时静默检查：有新版本只提示一次，不打扰 */
async function silentUpdateCheck() {
  try {
    const info = await api('/api/update/startup');
    if (!info || !info.enabled || !info.has_update) return;
    toast('发现新版本 v' + info.remote + '，可在「设置 → 版本与更新」里升级', 'ok');
    $('updateResult').innerHTML =
      '🎉 发现新版本 <strong>v' + esc(info.remote) + '</strong>（当前 v' + esc(info.local) + '）' +
      (info.notes ? '<br>更新说明：' + esc(info.notes) : '') +
      '<br>点上面的「检查更新」即可升级，<strong>数据会保留</strong>。';
  } catch (e) { /* 静默失败 */ }
}

/* ============================================================
   商品链接库
   ============================================================ */
async function renderLinks() {
  const box = $('linksList');
  if (!box) return;
  try {
    const data = await api('/api/links');
    const links = data.links || [];
    $('linksCount').textContent = links.length + ' 条';
    if (!links.length) {
      box.innerHTML = '<div class="field-tip">还没有链接。用百应选品抓商品时会自动存进来。</div>';
      return;
    }
    box.innerHTML = '';
    links.forEach((l) => {
      const row = document.createElement('div');
      row.className = 'link-row';
      const thumb = l.image
        ? '<img class="lk-thumb" src="/uploads/' + encodeURIComponent(l.image) + '" alt="" loading="lazy">'
        : '<span class="lk-thumb lk-thumb-empty">无图</span>';
      row.innerHTML = thumb +
        '<span class="lk-title" title="' + esc(l.url) + '">' + esc(l.title || l.url) + '</span>' +
        (l.price ? '<span class="lk-price">' + esc(l.price) + '</span>' : '') +
        (l.keyword ? '<span class="lk-kw">' + esc(l.keyword) + '</span>' : '') +
        '<button class="btn btn-ghost btn-sm" data-copy>复制链接</button>' +
        '<button class="icon-btn del" data-del>删除</button>';
      row.querySelector('[data-copy]').addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(l.url);
          toast('链接已复制', 'ok');
        } catch (e) {
          window.prompt('复制这个链接：', l.url);
        }
      });
      row.querySelector('[data-del]').addEventListener('click', async () => {
        try {
          await api('/api/links/' + l.id, { method: 'DELETE' });
          renderLinks();
        } catch (e) { toast(e.message, 'err'); }
      });
      box.appendChild(row);
    });
  } catch (e) { /* 忽略 */ }
}

$('btnLinksRefresh').addEventListener('click', renderLinks);
$('btnLinksClear').addEventListener('click', async () => {
  if (!confirm('确定清空商品链接库吗？')) return;
  try {
    await post('/api/links/clear', {});
    renderLinks();
    toast('链接库已清空', 'ok');
  } catch (e) { toast(e.message, 'err'); }
});

/* ============================================================
   豆包网页版生成视频
   ============================================================ */
async function renderDoubaoAccounts() {
  const sel = $('doubaoAccount');
  if (!sel) return;
  try {
    const data = await api('/api/doubao/accounts');
    const accounts = data.accounts || [];
    const cur = sel.value;
    sel.innerHTML = '';
    if (!accounts.length) {
      const o = document.createElement('option');
      o.value = '';
      o.textContent = '（还没有豆包号）';
      sel.appendChild(o);
      $('btnDoubaoGen').disabled = true;
      $('doubaoHint').textContent = '需要先登录一个豆包号';
      return;
    }
    $('btnDoubaoGen').disabled = false;
    accounts.forEach((a) => {
      const o = document.createElement('option');
      o.value = a.id;
      o.textContent = a.nickname + '（' + a.status + '）';
      sel.appendChild(o);
    });
    if (cur && accounts.some((a) => a.id === cur)) sel.value = cur;
  } catch (e) { /* 忽略 */ }
}

function refreshDoubaoImages() {
  const sel = $('doubaoImage');
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = '<option value="">（不用图片，纯文字）</option>';
  (state.recent || []).filter((f) => f.kind === 'image').slice(0, 20).forEach((f) => {
    const o = document.createElement('option');
    o.value = f.rel_path || f.name;
    o.textContent = (f.original_name || f.name) + (f.dimension ? '  ' + f.dimension : '');
    sel.appendChild(o);
  });
  if (cur) sel.value = cur;
}

$('btnDoubaoGen').addEventListener('click', async () => {
  const prompt = $('doubaoPrompt').value.trim();
  if (!prompt) return toast('请先写提示词', 'err');
  const btn = $('btnDoubaoGen');
  btn.disabled = true;
  try {
    const img = $('doubaoImage').value;
    await post('/api/doubao/generate', {
      prompt,
      images: img ? [img] : [],
      account_id: $('doubaoAccount').value,
    });
    toast('已提交豆包网页版生成任务，会打开豆包页面', 'ok');
    switchView('console');
    await tick();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    btn.disabled = false;
  }
});

$('btnDoubaoProbe').addEventListener('click', async () => {
  if (!confirm('「探测页面」会打开豆包网页版并把它当前页面上可见的按钮/输入框导出来，\n用来排查选择器对不对。\n\n现在开始吗？')) return;
  try {
    await post('/api/doubao/generate', { probe: true, account_id: $('doubaoAccount').value });
    toast('已提交探测任务（豆包版），结果看任务日志', 'ok');
    switchView('console');
    await tick();
  } catch (e) { toast(e.message, 'err'); }
});

/* ============================================================
   AI 生成视频
   ============================================================ */
const genImages = [];   // 选中的参考图（最多 2 张）

function currentGenProvider() {
  const list = (state.video && state.video.providers) || [];
  const name = $('genProvider').value;
  return list.find((p) => p.name === name) || list[0] || null;
}

function renderVideoPage() {
  const v = state.video || {};
  const providers = v.providers || [];
  const sel = $('genProvider');
  const wanted = sel.value || state.settings.video_provider || '';
  sel.innerHTML = '';
  providers.forEach((p) => {
    const opt = document.createElement('option');
    opt.value = p.name;
    opt.textContent = p.label + (p.key_set ? ' ✓已配置Key' : '（未配置 Key）');
    sel.appendChild(opt);
  });
  if (wanted && providers.some((p) => p.name === wanted)) sel.value = wanted;

  const durations = v.durations || [5, 10, 15];
  const durSel = $('genDuration');
  const sig = durations.join(',');
  if (durSel.dataset.filled !== sig) {
    durSel.innerHTML = '';
    durations.forEach((d) => {
      const o = document.createElement('option');
      o.value = d;
      o.textContent = d + ' 秒';
      durSel.appendChild(o);
    });
    durSel.dataset.filled = sig;
    if (String(state.settings.video_duration || '')) durSel.value = String(state.settings.video_duration);
  }

  const chosen = currentGenProvider();
  const hasFf = !!(state.video && state.video.ffmpeg);
  const dur = parseInt(durSel.value || '5', 10);
  const needFf = chosen ? dur > chosen.max_duration : false;

  $('providerNote').textContent = chosen ? chosen.note : '还没有可用的供应商';
  $('durationNote').textContent = needFf
    ? (hasFf ? '会自动分段生成再拼接' : '⚠ 需要先安装 ffmpeg')
    : (chosen ? '单次上限 ' + chosen.max_duration + ' 秒' : '');
  $('ffmpegHint').textContent = hasFf ? 'ffmpeg：已就绪 ✅' : 'ffmpeg：未安装（只有要拼接长视频时才需要）';
  $('btnFfmpeg').classList.toggle('hidden', hasFf);
  updateGenButton();

  renderGenImages();
  renderGenResults();
}

function renderGenImages() {
  const list = $('genImageList');
  list.innerHTML = '';
  genImages.forEach((f, idx) => {
    const el = document.createElement('div');
    el.className = 'file-item is-ok';
    el.innerHTML = `
      <div class="file-thumb"><img src="/uploads/${encodeURIComponent(f.name)}" alt=""></div>
      <div class="file-main">
        <div class="file-name">${esc(f.original_name || f.name)}</div>
        <div class="file-meta">${idx === 0 ? '作为第一帧' : '作为最后一帧'}${f.dimension ? ' · ' + esc(f.dimension) : ''}</div>
      </div>
      <button class="btn btn-ghost btn-sm">移除</button>`;
    el.querySelector('button').addEventListener('click', () => {
      genImages.splice(idx, 1);
      renderGenImages();
    });
    list.appendChild(el);
  });

  const pick = $('genImagePick');
  pick.innerHTML = '';
  const imgs = (state.recent || []).filter((r) => r.kind === 'image');
  $('genImageHead').classList.toggle('hidden', !imgs.length);
  imgs.slice(0, 12).forEach((it) => {
    const picked = genImages.some((g) => g.name === it.name);
    const el = document.createElement('div');
    el.className = 'recent-item' + (picked ? ' is-picked' : '');
    el.textContent = '🖼 ' + it.name;
    el.title = it.size_text;
    el.addEventListener('click', () => {
      if (picked) {
        const i = genImages.findIndex((g) => g.name === it.name);
        if (i >= 0) genImages.splice(i, 1);
      } else {
        if (genImages.length >= 2) return toast('最多选 2 张参考图（首帧 + 尾帧）', 'err');
        genImages.push({ name: it.name, rel_path: it.rel_path, path: it.path,
                         original_name: it.name, size_text: it.size_text, kind: 'image' });
      }
      renderGenImages();
    });
    pick.appendChild(el);
  });
}

function renderGenResults() {
  const wrap = $('genResultList');
  const items = (state.recent || []).filter((r) => r.kind === 'video' && r.name.startsWith('ai_'));
  $('genResultEmpty').classList.toggle('hidden', items.length > 0);
  wrap.innerHTML = '';
  items.forEach((it) => {
    const el = document.createElement('div');
    el.className = 'file-item is-ok';
    el.innerHTML = `
      <div class="gen-thumb"><video src="/uploads/${encodeURIComponent(it.name)}" preload="metadata" muted></video></div>
      <div class="file-main">
        <div class="file-name">${esc(it.name)}</div>
        <div class="file-meta">${esc(it.size_text)} · ${esc(fmtTime(it.mtime))}</div>
      </div>
      <div class="gen-actions">
        <button class="btn btn-ghost btn-sm" data-act="preview">预览</button>
        <button class="btn btn-primary btn-sm" data-act="use">拿去发布</button>
      </div>`;
    el.querySelector('[data-act="preview"]').addEventListener('click', () => {
      window.open('/uploads/' + encodeURIComponent(it.name), '_blank');
    });
    el.querySelector('[data-act="use"]').addEventListener('click', () => {
      state.postType = 'video';
      state.files = [{ name: it.name, rel_path: it.rel_path, path: it.path,
                       original_name: it.name, size_text: it.size_text, kind: 'video' }];
      applyTypeUI();
      renderFiles();
      renderPreview();
      updateCounter();
      updatePublishButton();
      switchView('console');
      toast('已放进「作品内容」，选好账号就能发布', 'ok');
    });
    wrap.appendChild(el);
  });
}

function updateGenButton() {
  const chosen = currentGenProvider();
  const hasFf = !!(state.video && state.video.ffmpeg);
  const dur = parseInt($('genDuration').value || '5', 10);
  const needFf = chosen ? dur > chosen.max_duration : false;
  const ready = chosen && chosen.key_set && !(needFf && !hasFf) && $('genPrompt').value.trim();
  $('btnGenerate').disabled = !ready;
}

$('genProvider').addEventListener('change', () => { state.settings.video_provider = $('genProvider').value; renderVideoPage(); });
$('genDuration').addEventListener('change', renderVideoPage);
$('genPrompt').addEventListener('input', updateGenButton);
$('btnRefreshGen').addEventListener('click', loadRecent);
$('btnGenUpload').addEventListener('click', () => $('genFileInput').click());
$('genFileInput').addEventListener('change', () => {
  const fs = Array.from($('genFileInput').files || []);
  $('genFileInput').value = '';
  if (!fs.length) return;
  const form = new FormData();
  fs.forEach((f) => form.append('file', f));
  toast('正在上传图片…');
  fetch('/api/upload', { method: 'POST', body: form })
    .then((r) => r.json())
    .then((data) => {
      if (!data.ok) throw new Error(data.error || '上传失败');
      (data.files || [data.file]).forEach((f) => {
        if (genImages.length < 2) genImages.push(f);
      });
      loadRecent();
      renderGenImages();
      toast('已加入参考图', 'ok');
    })
    .catch((e) => toast(e.message, 'err'));
});

$('btnFfmpeg').addEventListener('click', async () => {
  if (!confirm('下载 ffmpeg 大约 90MB，只有生成 15 秒（或供应商上限更短的时长）时才需要。\n\n现在开始下载吗？')) return;
  try {
    const res = await post('/api/tools/ffmpeg/install');
    if (res.already) return toast('ffmpeg 已经装好了', 'ok');
    toast('已开始下载 ffmpeg，进度看「控制台 → 任务与日志」', 'ok');
    switchView('console');
    await tick();
  } catch (e) { toast(e.message, 'err'); }
});

$('btnGenerate').addEventListener('click', async () => {
  const prompt = $('genPrompt').value.trim();
  if (!prompt) return toast('请先写一句提示词', 'err');
  const btn = $('btnGenerate');
  btn.disabled = true;
  try {
    const provider = $('genProvider').value;
    await post('/api/video/generate', {
      prompt,
      duration: parseInt($('genDuration').value, 10),
      resolution: $('genResolution').value,
      ratio: $('genRatio').value,
      provider,
      // Agnes 只认公网地址，所以从百应选品来的图优先用它的原始 CDN 链接
      images: genImages.map((g) => (provider === 'agnes' && g.source_url) ? g.source_url : (g.rel_path || g.path)),
    });
    toast('已提交生成任务，进度看「控制台 → 任务与日志」', 'ok');
    switchView('console');
    await tick();
  } catch (e) {
    toast(e.message, 'err');
  } finally {
    renderVideoPage();
  }
});

/* ============================================================
   设置
   ============================================================ */
function loadSettingsForm() {
  const s = state.settings || {};
  $('setBaseUrl').value = s.deepseek_base_url || '';
  $('setModel').value = s.deepseek_model || '';
  $('setMode').value = s.default_publish_mode || 'parallel';
  $('setPrompt').value = s.agent_extra_prompt || '';
  $('setApiKey').value = '';
  $('setApiKey').placeholder = s.has_api_key ? `已配置 ${s.api_key_hint}（留空不修改）` : 'sk-xxxxxxxx';
  $('keyState').textContent = s.has_api_key ? '✅ 已配置 ' + s.api_key_hint : '⚠️ 未配置';

  // ---- 千川 API（巨量引擎开放平台）----
  if ($('setOeAppId')) $('setOeAppId').value = s.oceanengine_app_id || '';
  if ($('setOeAdvId')) $('setOeAdvId').value = s.oceanengine_advertiser_id || '';
  if ($('setOeAuthCode')) $('setOeAuthCode').value = '';
  if ($('setOeSecret')) {
    $('setOeSecret').value = '';
    $('setOeSecret').placeholder = s.oceanengine_secret_set
      ? '已配置（留空不修改）' : '开放平台 → 我的应用 → Secret';
  }
  if ($('oeSecretState')) {
    $('oeSecretState').textContent = s.oceanengine_secret_set
      ? '✅ 已配置' : '⚠️ 未配置';
  }

  // ---- AI 视频生成 ----
  $('setVideoProvider').value = s.video_provider || '';
  $('setAgnesBase').value = s.agnes_base_url || '';
  $('setAgnesModel').value = s.agnes_model || '';
  $('setArkBase').value = s.ark_base_url || '';
  $('setArkModel').value = s.ark_model || '';
  $('setVisionModel').value = s.vision_model || '';
  $('setDsBase').value = s.dashscope_base_url || '';
  $('setDsI2V').value = s.dashscope_model_i2v || '';
  $('setAgnesKey').value = '';
  $('setArkKey').value = '';
  $('setDsKey').value = '';
  $('setAgnesKey').placeholder = s.agnes_api_key_set ? `已配置 ${s.agnes_api_key_hint}（留空不修改）` : '留空表示不修改';
  $('setArkKey').placeholder = s.ark_api_key_set ? `已配置 ${s.ark_api_key_hint}（留空不修改）` : '留空表示不修改';
  $('setDsKey').placeholder = s.dashscope_api_key_set ? `已配置 ${s.dashscope_api_key_hint}（留空不修改）` : '留空表示不修改';
  $('agnesKeyState').textContent = s.agnes_api_key_set ? '✅ 已配置 ' + s.agnes_api_key_hint : '⚠️ 未配置';
  $('arkKeyState').textContent = s.ark_api_key_set ? '✅ 已配置 ' + s.ark_api_key_hint : '⚠️ 未配置';
  $('dsKeyState').textContent = s.dashscope_api_key_set ? '✅ 已配置 ' + s.dashscope_api_key_hint : '⚠️ 未配置';

  const cfg = (state.serverConfig || {});
  $('kvData').textContent = cfg.data_dir || 'data/';
  $('kvProfile').textContent = cfg.profile_dir || '';
  $('kvUpload').textContent = cfg.upload_dir || '';
}

$('btnSaveVideoSettings').addEventListener('click', async () => {
  try {
    const res = await post('/api/settings', {
      video_provider: $('setVideoProvider').value,
      agnes_api_key: $('setAgnesKey').value.trim(),
      agnes_base_url: $('setAgnesBase').value.trim(),
      agnes_model: $('setAgnesModel').value.trim(),
      ark_api_key: $('setArkKey').value.trim(),
      ark_base_url: $('setArkBase').value.trim(),
      ark_model: $('setArkModel').value.trim(),
    vision_model: ($('setVisionModel') ? $('setVisionModel').value.trim() : ''),
      dashscope_api_key: $('setDsKey').value.trim(),
      dashscope_base_url: $('setDsBase').value.trim(),
      dashscope_model_i2v: $('setDsI2V').value.trim(),
      buyin_account_id: $('prodAccount') ? $('prodAccount').value : undefined,
    });
    state.settings = res.settings;
    loadSettingsForm();
    renderVideoPage();
    toast('视频设置已保存', 'ok');
  } catch (e) { toast(e.message, 'err'); }
});

$('btnSaveSettings').addEventListener('click', async () => {
  try {
    const res = await post('/api/settings', {
      deepseek_api_key: $('setApiKey').value.trim(),
      deepseek_base_url: $('setBaseUrl').value.trim(),
      deepseek_model: $('setModel').value.trim(),
      default_publish_mode: $('setMode').value,
      agent_extra_prompt: $('setPrompt').value,
      oceanengine_app_id: ($('setOeAppId') || {}).value
        ? $('setOeAppId').value.trim() : undefined,
      oceanengine_secret: ($('setOeSecret') || {}).value
        ? $('setOeSecret').value.trim() : undefined,
      oceanengine_advertiser_id: ($('setOeAdvId') || {}).value
        ? $('setOeAdvId').value.trim() : undefined,
      oceanengine_auth_code: ($('setOeAuthCode') || {}).value
        ? $('setOeAuthCode').value.trim() : undefined,
    });
    state.settings = res.settings;
    loadSettingsForm();
    toast('设置已保存', 'ok');
  } catch (e) { toast(e.message, 'err'); }
});

/* 千川 API：测试连接 */
(function bindOeTest() {
  const btn = document.getElementById('btnOeTest');
  if (!btn) return;
  btn.addEventListener('click', async () => {
    const out = document.getElementById('oeTestResult');
    btn.disabled = true;
    if (out) out.textContent = '测试中…';
    try {
      // 先把当前填的保存一下，再测
      await post('/api/settings', {
        oceanengine_app_id: (($('setOeAppId') || {}).value || '').trim() || undefined,
        oceanengine_secret: (($('setOeSecret') || {}).value || '').trim() || undefined,
        oceanengine_advertiser_id: (($('setOeAdvId') || {}).value || '').trim() || undefined,
        oceanengine_auth_code: (($('setOeAuthCode') || {}).value || '').trim() || undefined,
      });
      const r = await post('/api/qianchuan/api/test', {});
      if (r && r.ok) {
        const bits = [];
        if (r.name) bits.push('账户：' + r.name);
        if (r.advertiser_id) bits.push('ID：' + r.advertiser_id);
        if (r.how) bits.push('Token 来源：' + r.how);
        if (r.hint) bits.push(r.hint);
        if (out) out.textContent = '✅ ' + (bits.join('　') || '连接成功');
        toast('千川 API 连接成功', 'ok');
      } else {
        if (out) out.textContent = '❌ ' + ((r && (r.error || r.message)) || '失败');
        toast(((r && (r.error || r.message)) || '连接失败'), 'err');
      }
    } catch (e) {
      if (out) out.textContent = '❌ ' + e.message;
      toast('测试失败：' + e.message, 'err');
    } finally {
      btn.disabled = false;
      loadSettingsForm();
    }
  });
})();

$('btnClearChat').addEventListener('click', async () => {
  if (!confirm('确定清空全部聊天记录吗？')) return;
  try {
    await post('/api/agent/clear');
    state.chatCount = 0;
    state.chatItems = [];
    $('chatMessages').innerHTML = '';
    renderChatEmpty();
    await tick();
    toast('聊天记录已清空', 'ok');
  } catch (e) { toast(e.message, 'err'); }
});

/* ============================================================
   轮询
   ============================================================ */
let polling = false;

async function tick() {
  if (polling) return;
  polling = true;
  try {
    const data = await api('/api/state');
    state.accounts = data.accounts || [];
    state.jobs = data.jobs || [];
    state.settings = data.settings || {};
    try { loadTtsSettings(state.settings); } catch (e) {}
    state.video = data.video || state.video;
    state.serverConfig = data.config || {};
    if (data.config && data.config.profile_dir) {
      state.serverConfig.data_dir = (data.config.profile_dir || '').replace(/profiles\s*$/, '');
    }

    // 选品任务跑完了：自动把商品图放进参考图、链接填进购物车
    state.jobs.forEach((j) => {
      if (j.kind === 'product' && j.status === 'success' && j.result) consumeProductResult(j);
    });

    const ids = new Set(state.accounts.map((a) => a.id));
    Array.from(state.selected).forEach((id) => { if (!ids.has(id)) state.selected.delete(id); });
    if (state.mode === 'single' && state.selected.size === 0 && state.accounts.length) {
      // 单账号默认选一个「发布号」，别默认选到只能用于百应的账号
      const preferred = state.accounts.find((a) => a.is_publish) || state.accounts[0];
      state.selected.add(preferred.id);
      accSignature = '';
    }

    const running = state.jobs.filter((j) => j.status === 'running' || j.status === 'pending').length;
    const pill = $('pillRunning');
    pill.textContent = '运行中 ' + running;
    pill.className = 'pill' + (running ? ' pill-run' : '');
    const sp = $('pillServer');
    sp.textContent = '服务正常';
    sp.className = 'pill pill-ok';

    // 顶部的「本次任务运行时间」：只在轮询回来时**校准**一次基准，
    // 之后由 ui.js 自己每秒走字 —— 不额外发请求、也不提高轮询频率。
    if (window.TOPBAR && typeof window.TOPBAR.sync === 'function') {
      try { window.TOPBAR.sync(state.jobs, data.server_time); } catch (e) { /* 无所谓 */ }
    }

    renderAccounts();
    renderJobs();

    // 素材列表定期刷新（生成完的视频、新上传的图都要能及时出现）
    if (Date.now() - (state.lastRecentAt || 0) > 4000) {
      state.lastRecentAt = Date.now();
      loadRecent();
    }
    // AI 生成页开着的时候，跟着刷新（比如 ffmpeg 刚装好）
    if ($('viewVideo').classList.contains('is-active')) renderVideoPage();

    // ---- 智能体状态 + 新消息 ----
    const ag = data.agent || {};
    const wasRunning = state.agentRunning;
    state.agentRunning = !!ag.running;
    state.agentStatus = ag.status || '';
    if (wasRunning !== state.agentRunning) updateSendBtn();

    const chat = await api(`/api/agent/state?since=${state.chatCount}`);
    if (chat.messages && chat.messages.length) {
      appendChatMessages(chat.messages);
      state.chatCount = chat.total;
    } else if (typeof chat.total === 'number') {
      state.chatCount = chat.total;
    }
    if (!state.chatItems.length && state.chatCount === 0) renderChatEmpty();
    renderThinking();
  } catch (err) {
    const sp = $('pillServer');
    sp.textContent = '服务已断开';
    sp.className = 'pill pill-bad';
  } finally {
    polling = false;
  }
}

/* ============================================================
   启动
   ============================================================ */
(function init() {
  // 用户手动往上翻时暂停自动贴底，翻回底部再恢复
  chatScroll().addEventListener('scroll', () => {
    stickBottom = atBottom();
  }, { passive: true });

  setPostType('video', { keepFiles: true });
  updateCounter();
  renderTags();
  renderQuickTags();
  renderPreview();
  updatePublishButton();
  renderAttachments();
  loadRecent();
  loadSettingsForm();
  renderVideoPage();
  renderProductAccounts();
  renderDoubaoAccounts();
  refreshDoubaoImages();
  renderLinks();
  $('cartInput').addEventListener('input', renderPreview);
  tick();
  setInterval(tick, 1200);
  switchView('chat');
})();

/* ============================================================
   「更多」下拉（AI 生成 / 控制台 / 选品 / 一键成片 / 仿品）
   ★ 2026-11-04 修：菜单原本在 .nav-scroll（overflow:auto）里被裁掉，
     点了像没反应。现在打开时用 position:fixed 贴到按钮下方，并防裁切。
   ============================================================ */
(function () {
  const wrap = document.getElementById('navMoreWrap');
  const btn = document.getElementById('navMore');
  const menu = document.getElementById('navMoreMenu');
  if (!wrap || !btn || !menu) return;

  function place() {
    const r = btn.getBoundingClientRect();
    menu.style.position = 'fixed';
    menu.style.left = Math.round(r.left) + 'px';
    menu.style.top = Math.round(r.bottom + 6) + 'px';
    menu.style.zIndex = '9999';
  }
  function open() {
    place();
    menu.classList.remove('hidden');
    btn.classList.add('is-open');
  }
  function close() {
    menu.classList.add('hidden');
    btn.classList.remove('is-open');
  }
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (menu.classList.contains('hidden')) open(); else close();
  });
  menu.addEventListener('click', (e) => {
    const it = e.target.closest('.nav-more-item');
    if (!it) return;
    const v = it.dataset.view;
    close();
    if (v && typeof window.switchView === 'function') window.switchView(v);
  });
  document.addEventListener('click', (e) => {
    if (!wrap.contains(e.target) && !menu.contains(e.target)) close();
  });
  window.addEventListener('resize', close);
  window.addEventListener('scroll', close, true);
  window.__closeNavMore = close;
  window.__openNavMore = open;
})();

/* ============================================================
   智能体的「确认执行」按钮 + 主题跟随
   ============================================================ */
async function confirmAgentAction(token, ok) {
  try {
    const r = await post('/api/agent/confirm', {token: token, ok: !!ok});
    toast(ok ? '已确认，正在执行…' : '已取消', ok ? 'ok' : 'warn');
    if (r && r.result && r.result.ok === false && r.result.error) {
      toast(r.result.error, 'err');
    }
    await tick();
  } catch (e) {
    toast('操作失败：' + (e.message || e), 'err');
  }
}
window.confirmAgentAction = confirmAgentAction;

function renderAgentConfirmButtons(root) {
  (root || document).querySelectorAll('[data-confirm-token]').forEach((el) => {
    if (el.dataset.bound === '1') return;
    el.dataset.bound = '1';
    const token = el.dataset.confirmToken;
    const wrap = document.createElement('div');
    wrap.className = 'agent-confirm-actions';
    const b1 = document.createElement('button');
    b1.className = 'btn btn-primary btn-sm';
    b1.textContent = '确认执行';
    b1.onclick = () => { wrap.remove(); confirmAgentAction(token, true); };
    const b2 = document.createElement('button');
    b2.className = 'btn btn-ghost btn-sm';
    b2.textContent = '取消';
    b2.onclick = () => { wrap.remove(); confirmAgentAction(token, false); };
    wrap.appendChild(b1);
    wrap.appendChild(b2);
    el.appendChild(wrap);
  });
}
window.renderAgentConfirmButtons = renderAgentConfirmButtons;

let _lastTheme = '';
async function syncThemeFromServer() {
  try {
    const r = await api('/api/ui/theme');
    const th = (r && r.theme) || '';
    if (!th || th === _lastTheme) return;
    _lastTheme = th;
    document.documentElement.setAttribute('data-theme', th === 'dark' ? '' : th);
    try { localStorage.setItem('dsh_theme', th); } catch (e) {}
  } catch (e) {}
}
setInterval(syncThemeFromServer, 3000);


/* ---------- 音色试听列表（每个音色：试听 / 下载） ---------- */
const TTS_VOICES_ALL = TTS_QWEN_VOICES;
function ensureVoiceListBox() {
  const pnl = document.getElementById('ttsPanel');
  if (!pnl) return null;
  let box = document.getElementById('ttsVoiceList');
  if (box) return box;
  box = document.createElement('div');
  box.id = 'ttsVoiceList';
  box.style.cssText = 'margin:8px 0 4px;display:flex;flex-direction:column;gap:6px';
  const tip = document.createElement('div');
  tip.className = 'field-tip';
  tip.textContent = '下面每个音色都可以直接试听、下载（第一次点会调用接口，之后走缓存不再花钱）：';
  box.appendChild(tip);
  pnl.querySelector('.settings-body').appendChild(box);
  return box;
}

function renderVoiceList(force) {
  const box = ensureVoiceListBox();
  if (!box) return;
  if (box.dataset.done === '1' && !force) return;
  box.innerHTML = '';
  box.dataset.done = '1';
  const audio = document.createElement('audio');
  audio.id = 'ttsPreviewAudio';
  audio.style.cssText = 'width:100%;height:34px;margin-top:4px';
  ttsVoices().forEach((v) => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;font-size:12.5px';
    const name = document.createElement('span');
    name.textContent = v;
    name.style.cssText = 'min-width:110px;color:var(--text)';
    const bPlay = document.createElement('button');
    bPlay.type = 'button'; bPlay.className = 'btn btn-ghost btn-sm'; bPlay.textContent = '试听';
    const bDl = document.createElement('button');
    bDl.type = 'button'; bDl.className = 'btn btn-ghost btn-sm'; bDl.textContent = '下载';
    bDl.disabled = true;
    let url = '';
    bPlay.onclick = async () => {
      bPlay.disabled = true; bPlay.textContent = '生成中…';
      try {
        const r = await post('/api/tts/preview', {voice: v});
        if (!r.ok) throw new Error(r.error || '失败');
        url = r.url; audio.src = url; audio.play().catch(() => {});
        bDl.disabled = false; bPlay.textContent = '再听';
      } catch (e) {
        bPlay.textContent = '失败';
        toast('试听失败：' + (e.message || e), 'err');
        setTimeout(() => { bPlay.textContent = '试听'; }, 1500);
      } finally { bPlay.disabled = false; }
    };
    bDl.onclick = () => {
      if (!url) return;
      const a = document.createElement('a');
      a.href = url; a.download = 'tts_' + v + '.m4a';
      document.body.appendChild(a); a.click(); a.remove();
    };
    row.appendChild(name); row.appendChild(bPlay); row.appendChild(bDl);
    box.appendChild(row);
  });
  box.appendChild(audio);
}
window.renderVoiceList = renderVoiceList;

/* ==================== 口播语音（自包含面板） ==================== */
const TTS_DEMO_TEXT = "取五谷菁华，承百年古窖。以匠心慢酿浓香，以和美承载雅韵。一杯入盏，香韵悠长；举杯相逢，情谊绵长。大国浓香，和美五粮，中国的五粮液，世界的五粮液。";

let _ttsBuilt = false, _ttsPreviewUrl = '';

function ttsProvider() {
  const el = document.getElementById('ttsProvider');
  return (el && el.value) || 'volc';
}
function ttsVoiceList() {
  return ttsProvider() === 'volc' ? TTS_VOLC_VOICES : TTS_QWEN_VOICES;
}

function syncInstructVisibility() {
  const w = document.getElementById('ttsInstructWrap');
  if (w) w.style.display = (ttsProvider() === 'volc') ? '' : 'none';
}

function buildTtsPanel() {
  const pnl = document.getElementById('ttsPanel');
  if (!pnl) return;
  if (!_ttsBuilt) {
    pnl.innerHTML = `
      <div class="panel-head"><h2>🔊 口播语音（文字转语音）</h2></div>
      <div class="settings-body">
        <div class="two-col">
          <div class="field">
            <label>供应商</label>
            <select id="ttsProvider">
              <option value="volc">火山豆包语音 2.0（带货感更强·默认）</option>
              <option value="qwen">qwen3-tts-flash（便宜、平稳）</option>
            </select>
          </div>
          <div class="field">
            <label>音色</label>
            <select id="ttsVoice"></select>
          </div>
        </div>

        <div class="field" id="ttsQwenKeyWrap">
          <label>DashScope API Key（qwen 用）</label>
          <input type="password" id="ttsKey" placeholder="sk-xxxxxxxx（留空表示不修改）" autocomplete="off">
        </div>

        <div class="field" id="ttsVolcKeyWrap">
          <label>火山 API Key（X-Api-Key）</label>
          <input type="password" id="volcKey" placeholder="点「API Key 管理」里复制的 Key（留空表示不修改）" autocomplete="off">
          <div class="field-tip">Resource Id 固定 <code>seed-tts-2.0</code>；火山额度：语音合成 2.0 实例的字数包。</div>
        </div>

        <div class="two-col">
          <div class="field">
            <label>语速</label>
            <input type="number" id="ttsRate" step="0.05" min="0.5" max="2" value="1">
          </div>
          <div class="field">
            <label>成品秒数（0 = 不控长）</label>
            <input type="number" id="ttsSecs" step="0.5" min="0" max="60" value="0">
          </div>
        </div>

        <div class="two-col">
          <div class="field">
            <label>口播音量（dB）</label>
            <input type="number" id="ttsGainDb" step="1" min="-12" max="18" value="2">
            <div class="field-tip">混音时口播提升多少；默认 +2 dB（先统一到 -16 LUFS）</div>
          </div>
          <div class="field">
            <label>保留原声时，原声音量</label>
            <input type="number" id="ttsBgGain" step="0.05" min="0" max="1" value="0.35">
            <div class="field-tip">0.35 = 原声降到 35%；越小口播越突出；0 = 原声静音</div>
          </div>
        </div>

        <div class="field" id="ttsInstructWrap">
          <label>语音指令（火山 2.0 专用：控制语气 / 停顿 / 带货感）</label>
          <input type="text" id="ttsInstruct" placeholder="例：视频广告带货，声音要铿锵有力，抑扬顿挫，该停顿的停顿，要有带货的感觉">
          <div class="field-tip">留空 = 按音色默认语气朗读；填了以后这一段会随请求发给火山</div>
          <div style="margin-top:6px;display:flex;gap:8px;align-items:center">
            <button class="btn btn-ghost btn-sm" id="ttsMatOpen" type="button">📚 语音指令素材库</button>
            <button class="btn btn-ghost btn-sm" id="ttsMatSave" type="button">把当前指令存为素材</button>
            <span class="field-tip" id="ttsMatHint"></span>
          </div>
        </div>
        <div class="field">
          <label>试听文字</label>
          <textarea id="ttsText" rows="4" style="width:100%;resize:vertical"></textarea>
          <div class="field-tip">用这段文字调一次接口，直接听效果（会按上面选的音色/语速生成）</div>
        </div>

        <div class="field">
          <button class="btn btn-primary btn-sm" id="ttsTest" type="button">试听这段文字</button>
          <button class="btn btn-ghost btn-sm" id="ttsSave" type="button">保存设置</button>
          <a class="btn btn-ghost btn-sm" id="ttsDl" style="display:none" download>下载这段音频</a>
          <span class="field-tip" id="ttsHint"></span>
        </div>
        <audio id="ttsAudio" controls style="width:100%;height:36px;margin-top:6px;display:none"></audio>

        <div class="field">
          <label>各音色试听 / 下载</label>
          <div id="ttsVoiceList" style="display:flex;flex-direction:column;gap:6px"></div>
        </div>
      </div>`;
    _ttsBuilt = true;
    document.getElementById('ttsText').value = TTS_DEMO_TEXT;
    document.getElementById('ttsProvider').addEventListener('change', () => {
      fillTtsVoices();
      renderVoiceList();
      syncInstructVisibility();
      try { bindTtsMaterials(); } catch (e) {}
    });
    document.getElementById('ttsTest').addEventListener('click', () => previewText());
    document.getElementById('ttsSave').addEventListener('click', () => saveTts());
    fillTtsVoices();
  }
  renderVoiceList();
  syncInstructVisibility();
}

function fillTtsVoices() {
  const sel = document.getElementById('ttsVoice');
  if (!sel) return;
  const cur = sel.value;
  const list = ttsVoiceList();
  sel.innerHTML = '';
  list.forEach((v) => {
    const o = document.createElement('option');
    o.value = v; o.textContent = v;
    sel.appendChild(o);
  });
  sel.value = (cur && list.indexOf(cur) >= 0) ? cur : list[0];
}

function renderVoiceList() {
  const box = document.getElementById('ttsVoiceList');
  if (!box) return;
  const list = ttsVoiceList();
  const sig = ttsProvider() + '|' + list.join(',');
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = '';
  list.forEach((v) => {
    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:8px;font-size:12.5px';
    const nm = document.createElement('span');
    nm.textContent = v;
    nm.style.cssText = 'min-width:230px;color:var(--text)';
    const bPlay = document.createElement('button');
    bPlay.type = 'button'; bPlay.className = 'btn btn-ghost btn-sm'; bPlay.textContent = '试听';
    const bDl = document.createElement('button');
    bDl.type = 'button'; bDl.className = 'btn btn-ghost btn-sm'; bDl.textContent = '下载';
    bDl.disabled = true;
    let url = '';
    bPlay.onclick = async () => {
      bPlay.disabled = true; bPlay.textContent = '生成中…';
      try {
        const r = await post('/api/tts/preview', {voice: v, provider: ttsProvider()});
        if (!r.ok) throw new Error(r.error || '失败');
        url = r.url; showAudio(url);
        bDl.disabled = false; bPlay.textContent = '再听';
      } catch (e) {
        bPlay.textContent = '失败';
        toast('试听失败：' + (e.message || e), 'err');
        setTimeout(() => { bPlay.textContent = '试听'; }, 1500);
      } finally { bPlay.disabled = false; }
    };
    bDl.onclick = () => { if (url) { const a2 = document.createElement('a'); a2.href = url; a2.download = 'tts_' + v + '.mp3'; document.body.appendChild(a2); a2.click(); a2.remove(); } };
    row.append(nm, bPlay, bDl);
    box.appendChild(row);
  });
}

function showAudio(url) {
  _ttsPreviewUrl = url;
  const au = document.getElementById('ttsAudio');
  if (au) { au.src = url; au.style.display = 'block'; au.play().catch(() => {}); }
  const dl = document.getElementById('ttsDl');
  if (dl) { dl.href = url; dl.download = 'tts.mp3'; dl.style.display = 'inline-flex'; }
}

async function previewText() {
  const hint = document.getElementById('ttsHint');
  const box = document.getElementById('ttsText');
  const text = (box && box.value || '').trim() || TTS_DEMO_TEXT;
  const btn = document.getElementById('ttsTest');
  if (btn) { btn.disabled = true; btn.textContent = '生成中…'; }
  if (hint) hint.textContent = '正在调用 ' + ttsProvider() + ' …';
  try {
    await saveTts(true);
    const r = await post('/api/tts/test', {
      text: text, voice: (document.getElementById('ttsVoice') || {}).value || '',
      provider: ttsProvider(),
    });
    if (!r.ok) throw new Error(r.error || '失败');
    showAudio(r.url);
    if (hint) hint.textContent = '已生成：' + (r.file || r.url || '');
  } catch (e) {
    if (hint) hint.textContent = '失败：' + (e.message || e);
    toast('试听失败：' + (e.message || e), 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '试听这段文字'; }
  }
}

async function saveTts(quiet) {
  const _num = (id, dflt) => {
    const v = parseFloat((document.getElementById(id) || {}).value || '');
    return isFinite(v) ? v : dflt;
  };
  const patch = {
    tts_provider: ttsProvider(),
    tts_voice: String((document.getElementById('ttsVoice') || {}).value || ''),
    tts_rate: parseFloat((document.getElementById('ttsRate') || {}).value || '1') || 1,
    tts_seconds: parseFloat((document.getElementById('ttsSecs') || {}).value || '0') || 0,
    // ★ 2026-11-17：口播混音电平
    tts_gain_db: _num('ttsGainDb', 2),
    tts_bg_gain: Math.max(0, Math.min(1, _num('ttsBgGain', 0.35))),
    tts_enabled: true,
    volc_speaker: String((document.getElementById('ttsVoice') || {}).value || ''),
    tts_instruct: String((document.getElementById('ttsInstruct') || {}).value || '').trim(),
  };
  const k = String((document.getElementById('ttsKey') || {}).value || '').trim();
  if (k) patch.tts_api_key = k;
  const vk = String((document.getElementById('volcKey') || {}).value || '').trim();
  if (vk) patch.volc_api_key = vk;
  try {
    await post('/api/settings', patch);
    const hint = document.getElementById('ttsHint');
    if (hint && !quiet) hint.textContent = '已保存';
    if (!quiet) toast('语音设置已保存', 'ok');
    ['ttsKey', 'volcKey'].forEach((id) => { const e2 = document.getElementById(id); if (e2) e2.value = ''; });
  } catch (e) { if (!quiet) toast('保存失败：' + (e.message || e), 'err'); }
}

function loadTtsValues(st) {
  const s2 = st || {};
  const p = document.getElementById('ttsProvider');
  if (p && s2.tts_provider) p.value = s2.tts_provider;
  fillTtsVoices();
  const v = document.getElementById('ttsVoice');
  if (v && s2.tts_voice && [...v.options].some(o => o.value === s2.tts_voice)) v.value = s2.tts_voice;
  const r = document.getElementById('ttsRate');
  if (r && s2.tts_rate) r.value = s2.tts_rate;
  const sec = document.getElementById('ttsSecs');
  if (sec && s2.tts_seconds != null) sec.value = s2.tts_seconds;
  const gdb = document.getElementById('ttsGainDb');
  if (gdb && s2.tts_gain_db != null) gdb.value = s2.tts_gain_db;
  const bgg = document.getElementById('ttsBgGain');
  if (bgg && s2.tts_bg_gain != null) bgg.value = s2.tts_bg_gain;
  const ins = document.getElementById('ttsInstruct');
  if (ins && s2.tts_instruct != null) ins.value = s2.tts_instruct;
  const qk = document.getElementById('ttsKey');
  if (qk) qk.placeholder = s2.tts_api_key_set ? ('已配置 ' + (s2.tts_api_key_hint || '****') + '（留空不改）') : 'sk-xxxxxxxx';
  const vk = document.getElementById('volcKey');
  if (vk) vk.placeholder = s2.volc_api_key_set ? ('已配置 ' + (s2.volc_api_key_hint || '****') + '（留空不改）') : '火山 API Key';
  renderVoiceList();
}
window.buildTtsPanel = buildTtsPanel;
window.loadTtsValues = loadTtsValues;
window.__ttsDemo = TTS_DEMO_TEXT;

/* ---------- 语音指令素材库 ---------- */
async function openTtsMaterials() {
  let ov = document.getElementById('ttsMatOverlay');
  if (!ov) {
    ov = document.createElement('div');
    ov.id = 'ttsMatOverlay';
    ov.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:9999;'
      + 'display:flex;align-items:center;justify-content:center';
    ov.innerHTML = `
      <div style="width:680px;max-width:94vw;max-height:80vh;overflow:auto;background:var(--panel,#151a24);
                  border:1px solid var(--line,rgba(255,255,255,.16));border-radius:14px;padding:16px 18px">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
          <b style="font-size:15px">📚 语音指令素材库</b>
          <span class="field-tip">点一条 → 自动填入语音指令</span>
          <span style="flex:1"></span>
          <button class="btn btn-ghost btn-sm" id="ttsMatUpload" type="button">上传文档</button>
          <button class="btn btn-ghost btn-sm" id="ttsMatClose" type="button">关闭</button>
        </div>
        <div id="ttsMatList" style="display:flex;flex-direction:column;gap:6px"></div>
      </div>`;
    document.body.appendChild(ov);
    ov.addEventListener('click', (e) => { if (e.target === ov) ov.remove(); });
    ov.querySelector('#ttsMatClose').onclick = () => ov.remove();
    const file = document.createElement('input');
    file.type = 'file'; file.accept = '.txt,.md,text/plain'; file.style.display = 'none';
    ov.appendChild(file);
    ov.querySelector('#ttsMatUpload').onclick = () => file.click();
    file.onchange = async () => {
      const f = file.files && file.files[0];
      if (!f) return;
      const fd = new FormData(); fd.append('file', f);
      try {
        const r = await fetch('/api/tts/materials', {method: 'POST', body: fd});
        const d = await r.json();
        if (!d.ok) throw new Error(d.error || '上传失败');
        toast('已保存素材：' + d.name, 'ok');
        await openTtsMaterials();
      } catch (e) { toast('上传失败：' + (e.message || e), 'err'); }
    };
  }
  const list = ov.querySelector('#ttsMatList');
  list.innerHTML = '<div class="field-tip">加载中…</div>';
  try {
    const d = await api('/api/tts/materials');
    const items = (d && d.items) || [];
    if (!items.length) {
      list.innerHTML = '<div class="field-tip">还没有素材：可以点右上「上传文档」，或先填好指令再点「把当前指令存为素材」</div>';
      return;
    }
    list.innerHTML = '';
    items.forEach((it) => {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;gap:8px;align-items:flex-start;padding:8px;border-radius:10px;'
        + 'border:1px solid var(--line,rgba(255,255,255,.1));cursor:pointer';
      const box = document.createElement('div');
      box.style.cssText = 'flex:1;min-width:0';
      box.innerHTML = '<div style="font-size:12.5px;color:var(--text)"><b>' + it.name + '</b>'
        + ' <span class="field-tip">' + it.chars + ' 字</span></div>'
        + '<div class="field-tip" style="margin-top:2px">' + (it.text || '').slice(0, 70) + '…</div>';
      const del = document.createElement('button');
      del.className = 'btn btn-ghost btn-sm'; del.textContent = '删除';
      del.onclick = async (e) => {
        e.stopPropagation();
        await post('/api/tts/materials/delete', {name: it.name});
        openTtsMaterials();
      };
      row.onclick = () => {
        const inp = document.getElementById('ttsInstruct');
        if (inp) { inp.value = it.text; inp.dispatchEvent(new Event('input', {bubbles: true})); }
        toast('已填入语音指令：' + it.name, 'ok');
        ov.remove();
      };
      row.appendChild(box); row.appendChild(del);
      list.appendChild(row);
    });
  } catch (e) {
    list.innerHTML = '<div class="field-tip">加载失败：' + (e.message || e) + '</div>';
  }
}

async function saveCurrentInstructAsMaterial() {
  const inp = document.getElementById('ttsInstruct');
  const text = (inp && inp.value || '').trim();
  if (!text) { toast('语音指令是空的', 'err'); return; }
  const name = prompt('素材名称', '广告指令_' + new Date().toISOString().slice(5, 16).replace('T', '_'));
  if (!name) return;
  try {
    const r = await post('/api/tts/materials', {name: name, text: text});
    if (!r.ok) throw new Error(r.error || '失败');
    toast('已保存素材：' + r.name, 'ok');
  } catch (e) { toast('保存失败：' + (e.message || e), 'err'); }
}

/* 绑定到面板（每次重建面板后调用） */
function bindTtsMaterials() {
  const o = document.getElementById('ttsMatOpen');
  if (o && !o.__bound) { o.__bound = true; o.addEventListener('click', openTtsMaterials); }
  const sv = document.getElementById('ttsMatSave');
  if (sv && !sv.__bound) { sv.__bound = true; sv.addEventListener('click', saveCurrentInstructAsMaterial); }
}
window.openTtsMaterials = openTtsMaterials;
window.bindTtsMaterials = bindTtsMaterials;

/* ==================== 账号健康总览（2026-11-15） ==================== */
async function renderAccountHealth() {
  const el = document.getElementById('accHealthLine');
  if (!el) return;
  try {
    const d = await api('/api/accounts/health');
    if (!d || d.ok === false) return;
    const R = d.roles || {};
    const names = {doubao: '豆包', publish: '发布', douyin: '抖音',
                   buyin: '百应', qianchuan: '千川'};
    const parts = [];
    Object.keys(names).forEach((k) => {
      const r = R[k] || {};
      if (!r.total) return;
      let s = names[k] + ' ' + (r.usable || 0) + '/' + r.total;
      if (r.quota_full) s += '（额度满 ' + r.quota_full + '）';
      if (r.need_login) s += '（待登录 ' + r.need_login + '）';
      parts.push(s);
    });
    el.textContent = parts.join('　·　') +
      (d.quota_limit ? '　|　豆包每日上限 ' + d.quota_limit + ' 次/号' : '');
    el.style.color = '';
  } catch (e) {}
}
window.renderAccountHealth = renderAccountHealth;
setInterval(function () {
  try { renderAccountHealth(); } catch (e) {}
}, 8000);
document.addEventListener('DOMContentLoaded', function () {
  try { renderAccountHealth(); } catch (e) {}
});
