/* ==========================================================================
   界面优化：主题切换 + 面板折叠 + 视图内标签页
   ========================================================================== */

/* ---------------- 主题 ---------------- */
const THEMES = [
  { id: 'dark',   name: '深色',     dot: '#0e1117' },
  { id: 'light',  name: '浅色',     dot: '#f3f5f9' },
  { id: 'sepia',  name: '护眼绿',   dot: '#dde7d9' },
  { id: 'midnight', name: '午夜蓝', dot: '#0b1220' },
  { id: 'forest',   name: '墨绿',   dot: '#0e1512' },
  { id: 'sakura',   name: '樱花粉', dot: '#fdf6f8' },
  { id: 'system', name: '跟随系统', dot: 'linear-gradient(135deg,#0e1117 50%,#f3f5f9 50%)' },
];

function applyTheme(pref) {
  let actual = pref;
  if (pref === 'system') {
    actual = (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches)
      ? 'light' : 'dark';
  }
  // data-theme="" 表示深色（:root 默认值）
  document.documentElement.setAttribute('data-theme', actual === 'dark' ? '' : actual);
  const t = THEMES.find(x => x.id === pref) || THEMES[0];
  const nameEl = document.getElementById('themeName');
  if (nameEl) nameEl.textContent = t.name;
  const menu = document.getElementById('themeMenu');
  if (menu) {
    menu.innerHTML = THEMES.map(x =>
      '<div class="theme-item' + (x.id === pref ? ' on' : '') + '" data-theme-id="' + x.id + '">' +
        '<span class="theme-dot" style="background:' + x.dot + '"></span>' +
        '<span>' + x.name + '</span>' +
        (x.id === pref ? '<span style="margin-left:auto">✓</span>' : '') +
      '</div>').join('');
  }
  try { localStorage.setItem('dsh_theme', pref); } catch (e) {}
}

(function initTheme() {
  const btn = document.getElementById('btnTheme');
  const menu = document.getElementById('themeMenu');
  if (!btn || !menu) return;
  let pref = 'dark';
  try { pref = localStorage.getItem('dsh_theme') || 'dark'; } catch (e) {}
  applyTheme(pref);

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    menu.classList.toggle('hidden');
  });
  menu.addEventListener('click', (e) => {
    const it = e.target.closest('[data-theme-id]');
    if (!it) return;
    applyTheme(it.dataset.themeId);
    menu.classList.add('hidden');
    toast('已切换到「' + (THEMES.find(x => x.id === it.dataset.themeId) || {}).name + '」', 'ok');
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#themeMenu') && !e.target.closest('#btnTheme')) {
      menu.classList.add('hidden');
    }
  });
  // 跟随系统时，系统切换要跟着变
  if (window.matchMedia) {
    try {
      window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
        let p = 'dark';
        try { p = localStorage.getItem('dsh_theme') || 'dark'; } catch (e) {}
        if (p === 'system') applyTheme('system');
      });
    } catch (e) {}
  }
})();

/* ---------------- 面板折叠 ---------------- */
(function initFold() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('dsh_folded') || '{}'); } catch (e) {}

  document.querySelectorAll('.panel').forEach((panel) => {
    const head = panel.querySelector('.panel-head');
    const title = panel.querySelector('.panel-head h2');
    if (!head || !title) return;

    const key = (title.textContent || '').trim().slice(0, 24);
    panel.dataset.foldKey = key;

    if (!title.querySelector('.fold-arrow')) {
      const a = document.createElement('span');
      a.className = 'fold-arrow';
      a.textContent = '▼';
      title.appendChild(a);
    }
    if (saved[key]) panel.classList.add('folded');

    head.addEventListener('click', (e) => {
      // 点标题右侧的按钮不算折叠
      if (e.target.closest('button') || e.target.closest('a') || e.target.closest('input')) return;
      panel.classList.toggle('folded');
      saved[key] = panel.classList.contains('folded');
      try { localStorage.setItem('dsh_folded', JSON.stringify(saved)); } catch (err) {}
    });
  });
})();

/* ---------------- 「AI 生成」视图分标签页 ----------------
   原来 7 个面板一股脑堆在一起太乱，按用途分成 3 组。 */
const VIDEO_TABS = [
  { id: 'pick',   name: '🔍 选品抓图', keys: ['商品链接库', '从百应选品'] },
  { id: 'gen',    name: '🎬 生成视频', keys: ['AI 生成视频', '豆包网页版生成', '已生成的视频'] },
  { id: 'assets', name: '📚 素材与模板', keys: ['素材库', '文案'] },
];

(function initVideoTabs() {
  const view = document.getElementById('viewVideo');
  if (!view) return;
  // 面板不一定直接挂在 view 下（实际是包在 .settings-wrap / .layout 里），
  // 所以直接取所有后代面板，并把标签栏插到它们的共同父节点最前面。
  const panels = Array.from(view.querySelectorAll('.panel'));
  if (panels.length < 3) return;
  const container = panels[0].parentElement;

  // 给每个面板归组
  const groups = {};
  VIDEO_TABS.forEach(t => { groups[t.id] = []; });
  const ungrouped = [];
  panels.forEach((panel) => {
    const title = (panel.querySelector('h2') || {}).textContent || '';
    const tab = VIDEO_TABS.find(t => t.keys.some(k => title.indexOf(k) >= 0));
    if (tab) groups[tab.id].push(panel);
    else ungrouped.push(panel);
  });
  // 没归类到的放进最后一组，别丢
  ungrouped.forEach(p => groups[VIDEO_TABS[VIDEO_TABS.length - 1].id].push(p));

  // 标签栏
  const bar = document.createElement('div');
  bar.className = 'subtabs';
  bar.innerHTML = VIDEO_TABS.map(t =>
    '<button class="subtab" data-tab="' + t.id + '">' + t.name +
    '<span class="badge">' + (groups[t.id] || []).length + '</span></button>').join('');
  container.insertBefore(bar, container.firstChild);

  function show(tabId) {
    VIDEO_TABS.forEach((t) => {
      (groups[t.id] || []).forEach((p) => { p.hidden = (t.id !== tabId); });
    });
    bar.querySelectorAll('.subtab').forEach(b => b.classList.toggle('on', b.dataset.tab === tabId));
    try { localStorage.setItem('dsh_video_tab', tabId); } catch (e) {}
  }

  bar.addEventListener('click', (e) => {
    const b = e.target.closest('.subtab');
    if (b) show(b.dataset.tab);
  });

  let last = 'gen';
  try { last = localStorage.getItem('dsh_video_tab') || 'gen'; } catch (e) {}
  if (!groups[last] || !groups[last].length) last = VIDEO_TABS[0].id;
  show(last);
})();




/* ==========================================================================
   右上角的「强制停止」
   取消所有任务 + 关闭所有浏览器窗口 + 清理残留进程，**软件继续运行**。
   ========================================================================== */
(function initForceStop() {
  const btn = document.getElementById('btnForceStop');
  if (!btn) return;

  btn.addEventListener('click', async () => {
    if (!confirm('强制停止？\n\n会取消所有正在运行的任务、关闭所有浏览器窗口、' +
                 '并清理残留的浏览器进程。\n软件本身不会退出，可以接着用。')) return;
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '正在停止…';
    try {
      const res = await post('/api/force-stop');
      toast(res.message || '已强制停止', 'ok');
      // 刷新一下状态，让「运行中」归零、账号卡片状态更新
      try { await tick(); } catch (e) {}
    } catch (e) {
      toast('强制停止失败：' + e.message, 'err');
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  });
})();


/* ==========================================================================
   顶部栏：▶ 运行 / ■ 停止运行 / ⏱ 本次任务运行时间
   ========================================================================== */
(function initTopbar() {
  const runBtn = document.getElementById('btnTopRun');
  const stopBtn = document.getElementById('btnTopStop');
  const pEl = document.getElementById('pillElapsed');
  if (!runBtn && !stopBtn && !pEl) return;

  /* 每个页面的「主操作」—— 按 view 查表。
     ⚠ 触发方式是**点那个真实按钮**，不是直接调内部函数：
        这样原按钮自带的确认框、校验、禁用态、加载态统统保留，一步都不会被绕过。
     ⚠ settings 故意不列：那一页有两个并列的 primary（保存设置 / 保存视频设置），
        没有唯一的「主操作」，所以按钮置灰 + 点了给提示，绝不瞎点。 */
  const VIEW_RUN = {
    chat:     { id: 'btnSend',     label: '发送' },
    video:    { id: 'btnGenerate', label: '生成视频' },
    console:  { id: 'btnPublish',  label: '发布' },
    picks:    { id: 'btnPickRun',  label: '抓取热销商品' },
    pipeline: { id: 'btnPipeGo',   label: '开始发布' },
  };

  function curView() {
    const box = document.querySelector('.view.is-active');
    if (!box) return '';
    const m = (String(box.className) || '').match(/view-([a-z]+)/);
    return m ? m[1] : '';
  }

  /** 当前页面的主操作按钮（没有/被隐藏就返回 null） */
  function mainBtn() {
    const view = curView();
    const conf = VIEW_RUN[view] || null;
    if (!conf) return { view: view, btn: null, conf: null };
    const b = document.getElementById(conf.id);
    const ok = b && !b.classList.contains('hidden');
    return { view: view, btn: ok ? b : null, conf: conf };
  }

  /* ---------------- 运行时间 ----------------
     每秒自己走字。基准只在 app.js 的轮询回来时用 TOPBAR.sync() **校准**一次 ——
     不额外发请求，也不提高整页的轮询频率（那样会卡）。 */
  let base = 0;       // 本次任务开始时间（**服务器**时间，毫秒）
  let skew = 0;       // 服务器时间 - 本地时间（毫秒），抵消两边时钟差
  let live = false;   // 现在有没有在跑
  let lastDur = 0;    // 最近一次任务一共跑了多久（秒）

  function fmt(sec) {
    sec = Math.max(0, Math.floor(sec));
    const p = (n) => String(n).padStart(2, '0');
    return p(Math.floor(sec / 3600)) + ':' + p(Math.floor((sec % 3600) / 60)) +
           ':' + p(sec % 60);
  }

  window.TOPBAR = {
    /** 由 app.js 的 tick() 调用：只校准基准，不做别的 */
    sync: function (jobs, serverTime) {
      jobs = jobs || [];
      const st = Number(serverTime) || 0;
      if (st) skew = st * 1000 - Date.now();

      const act = jobs.filter((j) => j.status === 'running' || j.status === 'pending');
      if (act.length) {
        const t0 = Math.min.apply(null, act
          .map((j) => Number(j.created_at) || 0).filter((x) => x > 0));
        if (t0 > 0) { base = t0 * 1000; live = true; }
      } else {
        live = false;
        // 记下最近结束那个任务跑了多久，停之后还能看到
        const done = jobs.filter((j) => Number(j.finished_at) > 0 &&
                                        Number(j.created_at) > 0);
        if (done.length) {
          done.sort((a, b) => (b.finished_at || 0) - (a.finished_at || 0));
          const d = Number(done[0].finished_at) - Number(done[0].created_at);
          if (d > 0) lastDur = d;
        }
      }
      if (stopBtn) stopBtn.classList.toggle('is-off', !act.length);
    },
  };

  function paintElapsed() {
    if (!pEl) return;
    if (live && base) {
      pEl.textContent = '⏱ ' + fmt((Date.now() + skew - base) / 1000);
      pEl.title = '本次任务已运行的时间';
      pEl.classList.add('pill-live');
    } else if (lastDur > 0) {
      pEl.textContent = '⏱ 上次 ' + fmt(lastDur);
      pEl.title = '最近一次任务一共跑了多久';
      pEl.classList.remove('pill-live');
    } else {
      pEl.textContent = '⏱ —';
      pEl.title = '当前没有运行中的任务';
      pEl.classList.remove('pill-live');
    }
  }

  /** 每秒刷新运行按钮的可用态 + 提示语（也顺带把走字画出来） */
  function refresh() {
    if (!runBtn) return;
    const r = mainBtn();
    let off = false, tip = '';
    if (!r.conf) {
      off = true;
      tip = '当前页面（' + (r.view || '未知') + '）没有可运行的操作';
    } else if (!r.btn) {
      off = true;
      tip = '「' + r.conf.label + '」现在不可用';
    } else if (r.btn.disabled) {
      off = true;
      tip = '「' + r.conf.label + '」现在是禁用状态，先按页面上的提示处理';
    } else {
      tip = '运行当前页面的主操作：' + r.conf.label;
    }
    // 注意：**不用 disabled 属性** —— 那样点击事件都不会触发，用户不知道为什么点了没反应。
    // 用 is-off 做置灰外观，点了再明确告诉他原因。
    runBtn.classList.toggle('is-off', off);
    runBtn.title = tip;
    runBtn.dataset.act = r.conf ? r.conf.label : '';
  }

  if (runBtn) {
    runBtn.addEventListener('click', () => {
      const r = mainBtn();
      if (!r.conf) {
        toast('当前页面（' + (r.view || '未知') + '）没有可运行的操作', 'err');
        return;
      }
      if (!r.btn) { toast('「' + r.conf.label + '」现在不可用', 'err'); return; }
      if (r.btn.disabled) {
        toast('「' + r.conf.label + '」现在是禁用状态，先按页面上的提示处理', 'err');
        return;
      }
      // 点真实按钮，原逻辑（确认框/校验）原样跑
      r.btn.click();
    });
  }

  if (stopBtn) {
    stopBtn.addEventListener('click', async () => {
      // 只停任务、**不关浏览器** —— 跟右边那个「强制停止」区分开
      let running = [];
      try {
        running = (state.jobs || []).filter(
          (j) => j.status === 'running' || j.status === 'pending');
      } catch (e) { /* state 还没就绪就当没有 */ }
      if (!running.length) { toast('当前没有正在运行的任务'); return; }
      if (!confirm('确定停止全部 ' + running.length + ' 个运行中的任务吗？\n\n' +
                   '不会关闭浏览器窗口。要连浏览器一起关，请用右边的「强制停止」。')) return;
      try {
        const res = await post('/api/stop-all');
        toast('已发送停止指令（' + ((res && res.stopped) || 0) + ' 个任务）', 'ok');
        try { await tick(); } catch (e) { /* 刷新失败无所谓 */ }
      } catch (e) {
        toast('停止运行失败：' + e.message, 'err');
      }
    });
  }

  refresh();
  paintElapsed();
  setInterval(function () { refresh(); paintElapsed(); }, 1000);
})();
