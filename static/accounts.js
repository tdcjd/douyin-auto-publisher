/* 账号库页面（独立视图）
 *
 * 显示每个账号的：头像 / 名称 / 角色 / 登录状态 / 最近使用 / 豆包今日额度 /
 *                 是否被限流（购物车限额）/ 是否正在运行
 * 操作：打开窗口 / 检测 / 改名 / 删除
 */
(function () {
  'use strict';

  var ROLE_META = [
    {key: 'publish', label: '发布号', cls: 'publish'},
    {key: 'doubao', label: '豆包号', cls: 'doubao'},
    {key: 'buyin', label: '百应号', cls: 'buyin'},
    {key: 'douyin', label: '抖音号', cls: 'douyin'},
    {key: 'qianchuan', label: '千川号', cls: 'qianchuan'}
  ];

  var S = {items: [], role: '', loaded: false};

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }

  function rolesOf(a) {
    var out = [];
    var rs = a.roles || a.role || [];
    if (typeof rs === 'string') rs = [rs];
    ROLE_META.forEach(function (r) {
      if (rs.indexOf(r.key) >= 0) out.push(r);
    });
    return out;
  }

  function statusOf(a) {
    if (a.running || a.busy) return {text: '运行中', cls: 'run'};
    if (a.status === 'logging_in') return {text: '登录中…', cls: 'run'};
    if (a.need_login || a.status === 'need_login') return {text: '需要登录', cls: 'bad'};
    if (a.status === 'ready') return {text: '已登录', cls: 'ok'};
    if (a.has_profile) return {text: '已登录', cls: 'ok'};
    return {text: '未检测', cls: 'run'};
  }

  /** 轮询一个检测任务，结束后提示结果并刷新列表 */
  function pollCheck(jid, btn) {
    var tries = 0;
    function tick() {
      tries += 1;
      api('/api/jobs/' + encodeURIComponent(jid)).then(function (d) {
        var j = (d && (d.job || d.item)) || {};
        var st = j.status || '';
        if (st === 'success' || st === 'failed' || st === 'stopped') {
          toast((j.message || (st === 'success' ? '检测完成' : '检测失败')), st === 'success' ? 'ok' : 'err');
          if (btn) btn.disabled = false;
          refresh(true);
          return;
        }
        if (tries > 60) { if (btn) btn.disabled = false; return; }
        setTimeout(tick, 1000);
      }).catch(function () {
        if (tries > 60) { if (btn) btn.disabled = false; return; }
        setTimeout(tick, 1500);
      });
    }
    setTimeout(tick, 800);
  }

  function card(a) {
    var st = statusOf(a);
    var roles = rolesOf(a);
    var el = document.createElement('div');
    el.className = 'acc-lib-card';
    el.dataset.id = a.id || '';   // 方便排查：这张卡是哪个账号

    var head = document.createElement('div');
    head.className = 'acc-lib-card-h';
    var av = document.createElement('div');
    av.className = 'acc-lib-av';
    var _av = a.avatar_url || a.avatar || "";
    if (_av) {
      var img = document.createElement('img');
      img.src = _av;
      img.alt = '';
      av.appendChild(img);
    } else {
      av.textContent = (a.display_name || a.id || '?').slice(0, 1);
    }
    head.appendChild(av);

    var meta = document.createElement('div');
    meta.className = 'acc-lib-meta';
    var nm = document.createElement('div');
    nm.className = 'acc-lib-name';
    nm.textContent = a.display_name || a.nickname || a.id || '未命名';
    meta.appendChild(nm);

    var badges = document.createElement('div');
    badges.className = 'acc-lib-badges';
    roles.forEach(function (r) {
      var b = document.createElement('span');
      b.className = 'acc-lib-badge ' + r.cls;
      b.textContent = r.label;
      badges.appendChild(b);
    });
    var sb = document.createElement('span');
    sb.className = 'acc-lib-status ' + st.cls;
    sb.textContent = st.text;
    badges.appendChild(sb);
    meta.appendChild(badges);
    head.appendChild(meta);
    el.appendChild(head);

    var rows = document.createElement('div');
    rows.className = 'acc-lib-rows';

    function row(k, v) {
      if (!v) return;
      var d = document.createElement('div');
      d.className = 'acc-lib-row';
      var kk = document.createElement('span');
      kk.className = 'k';
      kk.textContent = k;
      var vv = document.createElement('span');
      vv.className = 'v';
      vv.textContent = v;
      d.appendChild(kk);
      d.appendChild(vv);
      rows.appendChild(d);
    }
    // ★ 2026-11-04：去掉「账号ID / 最近登录」，只留豆包使用次数
    if (a.doubao_video_limit) {
      row('豆包今日', (a.doubao_video_count || 0) + ' / ' + a.doubao_video_limit +
        (a.doubao_quota_full ? '（已满）' : ''));
    }
    // ★ 2026-11-05：去掉「限流 …」提示（用户要求：卡片中间不要这个）
    el.appendChild(rows);

    var acts = document.createElement('div');
    acts.className = 'acc-lib-acts';

    // ★ 2026-11-04：角色下拉 —— 打开窗口/检测都按这里选的来
    //   （控制台是「每个角色一个按钮」，账号库用下拉等价实现）
    var roleSel = document.createElement('select');
    roleSel.className = 'acc-role-pick';
    roleSel.title = '按哪个角色打开 / 检测';
    var _pick = S.role && roles.some(function (r) { return r.key === S.role; })
      ? S.role : (roles[0] ? roles[0].key : '');
    roles.forEach(function (r) {
      var o = document.createElement('option');
      o.value = r.key;
      o.textContent = r.label;
      if (r.key === _pick) o.selected = true;
      roleSel.appendChild(o);
    });
    if (roles.length > 1) acts.appendChild(roleSel);

    function curRole() {
      return String(roleSel.value || _pick || S.role || '');
    }

    function roleLabel(r) {
      return ROLE_NAMES[r] || r || '账号';
    }

    function btn(text, fn, cls) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-ghost btn-sm ' + (cls || '');
      b.textContent = text;
      b.onclick = function (e) { e.stopPropagation(); fn(b); };
      acts.appendChild(b);
      return b;
    }

    var openBtn = btn('打开窗口', async function (b) {
      b.disabled = true;
      // ★ 2026-11-04：按当前分类（或账号自己的第一个角色）打开对应站点，
      //   以前不传 role → 一律打开抖音创作者中心（千川/豆包/百应都错）
      var role = curRole();
      try {
        await post('/api/accounts/' + encodeURIComponent(a.id) + '/open',
                   {role: role});
        toast('已打开窗口（' + (ROLE_NAMES[role] || '账号') + '）', 'ok');
      } catch (e) { toast('打开失败：' + (e.message || e), 'err'); }
      b.disabled = false;
      refresh(true);
    });
    openBtn.title = '按上面选的角色打开对应网站';

    var checkBtn = btn('检测', async function (b) {
      b.disabled = true;
      // ★ 2026-11-04：检测也要按分类来，否则多角色号会被挑到「抖音号」分支
      var role = curRole();
      try {
        var j = await post('/api/accounts/' + encodeURIComponent(a.id) + '/check',
                           {role: role});
        var label = ROLE_NAMES[role] || '账号';
        toast('已开始检测「' + label + '」…', 'ok');
        // 轮询这个检测任务，完成后给出结果
        var jid = (j && j.job && j.job.id) || (j && j.id) || '';
        if (jid) pollCheck(jid, b);
        else b.disabled = false;
      } catch (e) {
        toast('检测失败：' + (e.message || e), 'err');
        b.disabled = false;
      }
    });

    btn('改名', async function () {
      var nv = prompt('新的名字', a.display_name || a.nickname || '');
      if (nv == null) return;
      nv = String(nv).trim();
      if (!nv) return;
      try {
        await request('PATCH', '/api/accounts/' + encodeURIComponent(a.id),
                      {nickname: nv});
        toast('已改名', 'ok');
      } catch (e) { toast('改名失败：' + (e.message || e), 'err'); }
      refresh(true);
    });

    btn('删除', async function () {
      if (!confirm('确定删除账号「' + (a.display_name || a.id) + '」？\n（登录资料会进回收站，30 天后清除）')) return;
      try {
        await request('DELETE', '/api/accounts/' + encodeURIComponent(a.id));
        toast('已删除', 'ok');
      } catch (e) { toast('删除失败：' + (e.message || e), 'err'); }
      refresh(true);
    }, 'danger');

    el.appendChild(acts);
    return el;
  }

  function render() {
    var grid = $('accLibGrid');
    if (!grid) return;
    grid.innerHTML = '';
    var items = S.items.filter(function (a) {
      if (!S.role) return true;
      return (a.roles || []).indexOf(S.role) >= 0;
    });
    items.forEach(function (a) { grid.appendChild(card(a)); });
    var empty = $('accLibEmpty');
    if (empty) empty.classList.toggle('hidden', items.length > 0);
    var cnt = $('accLibCount');
    if (cnt) cnt.textContent = String(items.length);
    syncCategory();
  }

  async function refresh(force) {
    if (S.loaded && !force) { render(); return; }
    try {
      var d = await api('/api/accounts');
      S.items = (d && (d.items || d.accounts)) || [];
      S.loaded = true;
    } catch (e) {
      S.items = [];
    }
    render();
  }

  var ROLE_NAMES = {
    publish: '发布号', doubao: '豆包号', buyin: '百应号',
    douyin: '抖音号', qianchuan: '千川号'
  };

  function syncCategory() {
    var nameEl = $('accLibCatName');
    var hintEl = $('accLibCatHint');
    var addBtn = $('accLibAdd');
    var role = S.role || '';
    var label = role ? ROLE_NAMES[role] || role : '全部账号';
    if (nameEl) nameEl.textContent = label + '（' + S.items.filter(function (a) {
      return !role || (a.roles || []).indexOf(role) >= 0;
    }).length + '）';
    if (hintEl) {
      hintEl.textContent = role
        ? ('点右边「＋ 添加」，添加的就是「' + label + '」')
        : '点右边「＋ 添加」会问你加哪一类';
    }
    if (addBtn) {
      addBtn.textContent = '＋ 添加' + (role ? label : '账号');
      addBtn.disabled = false;
      addBtn.title = role
        ? ('新增一个' + label + '（会打开对应的登录页扫码）')
        : '点一下可以选要添加哪类账号';
    }
  }

  var ROLE_ORDER = ['publish', 'doubao', 'buyin', 'douyin', 'qianchuan'];

  function askRole() {
    var tip = ROLE_ORDER.map(function (r, i) {
      return (i + 1) + '=' + ROLE_NAMES[r];
    }).join('  ');
    var v = prompt('要添加哪一类账号？\n' + tip + '\n\n输入数字 1~5', '1');
    if (v == null) return '';
    var n = parseInt(String(v).trim(), 10);
    if (isFinite(n) && n >= 1 && n <= ROLE_ORDER.length) return ROLE_ORDER[n - 1];
    // 也允许直接输入中文名
    var t = String(v).trim();
    for (var i = 0; i < ROLE_ORDER.length; i++) {
      if (t === ROLE_NAMES[ROLE_ORDER[i]] || t === ROLE_ORDER[i]) return ROLE_ORDER[i];
    }
    return '';
  }

  /** 「全部」分类下点添加：弹一个页面内小菜单（不用 prompt，避免被浏览器拦） */
  function pickRoleMenu(anchorBtn) {
    var old = document.getElementById('accRoleMenu');
    if (old) { old.remove(); return; }
    var m = document.createElement('div');
    m.id = 'accRoleMenu';
    m.className = 'acc-role-menu';
    ROLE_ORDER.forEach(function (r) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = ROLE_NAMES[r] || r;
      b.onclick = function () {
        m.remove();
        doAdd(r);
      };
      m.appendChild(b);
    });
    document.body.appendChild(m);
    var rc = anchorBtn ? anchorBtn.getBoundingClientRect() : {left: 40, bottom: 120};
    m.style.left = Math.round(rc.left) + 'px';
    m.style.top = Math.round(rc.bottom + 6) + 'px';
    setTimeout(function () {
      document.addEventListener('click', function close(ev) {
        if (!m.contains(ev.target)) { m.remove(); document.removeEventListener('click', close); }
      });
    }, 0);
  }

  // 角色 → 控制台那个「＋ xx」按钮的 id（直接用控制台全套逻辑）
  var CONSOLE_ADD = {
    publish: 'btnAddAccount',
    buyin: 'btnAddBuyin',
    doubao: 'btnAddDoubao',
    douyin: 'btnAddDouyin',
    qianchuan: 'btnAddQianchuan'
  };

  async function doAdd(role) {
    if (!role) return;
    var label = ROLE_NAMES[role] || role;
    var btnId = CONSOLE_ADD[role] || '';
    var btn = btnId ? document.getElementById(btnId) : null;
    if (btn) {
      // ★ 和「控制台」用的是同一个按钮、同一段代码，行为完全一致
      try {
        btn.click();
        toast('已开始登录 ' + label + '，请在弹出的窗口扫码', 'ok');
        setTimeout(function () { refresh(true); }, 300);
        setTimeout(function () { refresh(true); }, 1200);
        setTimeout(function () { refresh(true); }, 3000);
        return;
      } catch (e) { /* 落到下面的 API 兜底 */ }
    }
    try {
      await post('/api/accounts/login', {kind: role, note: '账号库新增'});
      toast('已开始登录 ' + label + '，请在弹出的窗口扫码', 'ok');
      refresh(true);
      setTimeout(function () { refresh(true); }, 1200);
    } catch (e) {
      toast('添加失败：' + (e.message || e), 'err');
    }
  }

  function addAccount() {
    var role = S.role;
    if (role) { doAdd(role); return; }      // 有分类 → 直接加（和控制台一样，无确认）
    pickRoleMenu(document.getElementById('accLibAdd'));
  }

  function bind() {
    var tabs = $('accLibTabs');
    if (tabs && tabs.dataset.bound !== '1') {
      tabs.dataset.bound = '1';
      tabs.addEventListener('click', function (e) {
        var b = e.target.closest('.role-tab');
        if (!b) return;
        tabs.querySelectorAll('.role-tab').forEach(function (x) {
          x.classList.toggle('is-active', x === b);
        });
        S.role = b.dataset.role || '';
        render();
        syncCategory();
      });
    }
    var rf = $('accLibRefresh');
    if (rf && rf.dataset.bound !== '1') {
      rf.dataset.bound = '1';
      rf.onclick = function () { refresh(true); };
    }
    var ab = $('accLibAdd');
    if (ab && ab.dataset.bound !== '1') {
      ab.dataset.bound = '1';
      ab.onclick = addAccount;
    }
  }

  function boot() {
    bind();
    // 只有切到账号库页才拉数据（省请求）
    var v = $('viewAccounts');
    if (v && !v.hasAttribute('hidden') && !v.classList.contains('hidden')) refresh();
  }

  // 每 2 秒检查一次「是否在账号库页」，在就刷新（账号状态会变）
  setInterval(function () {
    var v = $('viewAccounts');
    if (!v) return;
    var on = !v.hasAttribute('hidden');
    if (on) { bind(); refresh(true); }   // ★ 强制刷新，状态/额度才会跟着变
  }, 1500);

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
  window.AccountsPage = {refresh: refresh};
})();
