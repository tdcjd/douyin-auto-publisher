/* ==========================================================================
   工作台（2026-11-17 新功能）
   --------------------------------------------------------------------------
   结构：
     左列   发布账号（头像 + 昵称 + 待审数字 + 勾选框，自己滚动）
     右侧   当前账号的独立工作页（自己滚动）
              ① 选品池子（每个账号一份界面，池子公用）
              ② 固定预设卡片（全局预设 + 账号引用）
              ③ 审核台（只显示这个发布账号的产物）

   依赖后端：
     /api/workbench            整页状态
     /api/workbench/pool       池子商品
     /api/workbench/select     切池子 / 存勾选
     /api/workbench/settings   工作台设置
     /api/workbench/preset     新建/修改预设
     /api/workbench/ref        账号引用哪些预设
     /api/workbench/pick       抓取（自动 / 选品车）
     /api/workbench/probe      采集百应接口参数
     /api/workbench/preflight  开始工作前预检
     /api/workbench/run        一键工作
     /api/reviews?publish_id=  分账号审核台
   ========================================================================== */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };

  function api(url, opt) {
    var o = opt || {};
    o.headers = Object.assign({ 'Content-Type': 'application/json' }, o.headers || {});
    return fetch(url, o).then(function (r) {
      return r.text().then(function (t) {
        var d = null;
        try { d = JSON.parse(t); } catch (e) { d = null; }
        if (!r.ok || (d && d.ok === false)) {
          throw new Error((d && (d.error || d.message)) || ('请求失败 ' + r.status));
        }
        return d || {};
      });
    });
  }
  function post(url, body) {
    return api(url, { method: 'POST', body: JSON.stringify(body || {}) });
  }

  /**
   * 和 post 一样，但 **HTTP 400 + {ok:false} 也把 body 返回**。
   * 预检"不能开始"就是这种响应：需要把 errors 显示在弹窗里，不能当异常吞掉。
   */
  function postRaw(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }).then(function (r) {
      return r.text().then(function (t) {
        var d = null;
        try { d = JSON.parse(t); } catch (e) { d = null; }
        return { status: r.status, data: d || {} };
      });
    });
  }
  function toast(m, k) {
    if (window.toast) { window.toast(m, k); return; }
    try { console.log('[workbench]', m); } catch (e) {}
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function num(v, dflt) {
    var n = parseFloat(String(v == null ? '' : v).replace(/[^0-9.\-]/g, ''));
    return isFinite(n) ? n : (dflt || 0);
  }
  function intVal(v, dflt, lo, hi) {
    var n = parseInt(String(v == null ? '' : v).replace(/[^0-9]/g, ''), 10);
    if (!isFinite(n)) n = dflt;
    if (lo !== undefined) n = Math.max(lo, n);
    if (hi !== undefined) n = Math.min(hi, n);
    return n;
  }

  /* ---------------- 全局状态 ---------------- */
  var WB = {
    accounts: [], presets: [], refs: {}, settings: {}, pools: [], buyins: [],
    targets: [], captions: [], tags: [], globalChecked: [],
    cur: '',                       // 当前发布账号
    checkedAcc: new Set(),         // 左列勾选
    pool: null,                    // {id,title,meta}
    items: [],                     // 池子商品
    checkedKeys: new Set(),        // 当前账号（或全局）勾选的商品
    presetSel: {},                 // acc -> Set(presetId)
    presetNodes: {},               // presetId -> card
    pickMode: 'api',
    ready: false,
    editing: null,                 // 正在编辑的预设（null=新建）
    uploads: {},                   // 预设弹窗里的图/视频
    rvItems: [], rvSel: new Set(), rvPlaying: 0,
    poolByMode: { api: '', cart: '' },
    bootAt: Date.now() / 1000,
    // 任务日志抽屉
    logOpen: false, logFocus: '', logCache: {}, logFetching: false, lastJobs: [],
    pf: null,
    timers: {},
    lastJob: {},                   // jobId -> status（抓取完成检测）
  };

  /* ======================================================================
     一、加载 / 渲染
     ====================================================================== */
  function loadState(keepCur) {
    return api('/api/workbench').then(function (d) {
      WB.accounts = d.accounts || [];
      WB.presets = d.presets || [];
      WB.refs = d.refs || {};
      WB.sel = d.sel || {};
      WB.settings = d.settings || {};
      WB.pools = d.pools || [];
      WB.buyins = d.buyins || [];
      WB.captions = d.captions || [];
      WB.tags = d.tags || [];
      WB.targets = d.targets || [];
      WB.globalChecked = d.global_checked || [];
      WB.ready = true;
      if (!keepCur || !WB.cur) {
        var first = WB.accounts[0] ? WB.accounts[0].id : '';
        WB.cur = WB.cur && findAcc(WB.cur) ? WB.cur : first;
      }
      renderAccounts();
      renderBuyin();
      renderScope();
      if (WB.cur) selectAccount(WB.cur, true);
      renderRunning(d.running || []);
      return d;
    }).catch(function (e) {
      toast('工作台加载失败：' + (e.message || e), 'err');
    });
  }

  function findAcc(id) {
    for (var i = 0; i < WB.accounts.length; i++) {
      if (WB.accounts[i].id === id) return WB.accounts[i];
    }
    return null;
  }

  /* ---------------- 池子按「抓法」分家 ---------------- */
  // 自动抓取（ui/api/approx）和选品车（cart / 老批次没有 source）各自展示自己的池子。
  function poolMode(p) {
    // /api/workbench 的池子把 source 放在顶层；
    // /api/workbench/pool 只回 meta（source 在 meta 里）—— 两处都要认
    var s = String((p && (p.source || (p.meta && p.meta.source))) || '');
    return (s === 'ui' || s === 'api' || s === 'approx') ? 'api' : 'cart';
  }
  function poolsOfMode(mode) {
    return (WB.pools || []).filter(function (p) { return poolMode(p) === mode; });
  }
  function firstPoolOfMode(mode) {
    var l = poolsOfMode(mode);
    return l.length ? l[0].id : '';
  }
  function poolById(pid) {
    for (var i = 0; i < (WB.pools || []).length; i++) {
      if (WB.pools[i].id === pid) return WB.pools[i];
    }
    return null;
  }
  function isPoolOfMode(pid, mode) {
    var p = poolById(pid);
    return !!p && poolMode(p) === mode;
  }
  function presetsOf(acc) {
    var order = WB.refs[acc] || [];
    var map = {};
    WB.presets.forEach(function (p) { map[p.id] = p; });
    var out = [];
    order.forEach(function (pid) {
      if (map[pid]) out.push(map[pid]);
    });
    return out;
  }
  function presetById(pid) {
    for (var i = 0; i < WB.presets.length; i++) {
      if (WB.presets[i].id === pid) return WB.presets[i];
    }
    return null;
  }

  /** 哪些发布账号在引用这个预设（删除前提示影响面用） */
  function refAccounts(pid) {
    var out = [];
    Object.keys(WB.refs || {}).forEach(function (acc) {
      if ((WB.refs[acc] || []).indexOf(pid) < 0) return;
      var a = findAcc(acc);
      out.push(a ? (a.name || a.id) : acc);
    });
    return out;
  }

  /* ---------------- 左列：发布账号 ---------------- */
  function renderAccounts() {
    var box = $('wbAccList');
    if (!box) return;
    box.innerHTML = '';
    if (!WB.accounts.length) {
      box.appendChild(el('div', 'wb-empty', '账号库里还没有发布账号'));
    }
    WB.accounts.forEach(function (a) {
      var row = el('div', 'wb-acc' + (a.id === WB.cur ? ' on' : ''));
      row.dataset.aid = a.id;
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'wb-acc-cb';
      cb.checked = WB.checkedAcc.has(a.id);
      cb.title = '勾上 = 本次并行工作';
      cb.addEventListener('click', function (ev) { ev.stopPropagation(); });
      cb.addEventListener('change', function () {
        if (cb.checked) WB.checkedAcc.add(a.id); else WB.checkedAcc.delete(a.id);
        syncAccAll();
        syncStart();
      });
      row.appendChild(cb);

      if (a.avatar_url) {
        var img = document.createElement('img');
        img.src = a.avatar_url;
        img.alt = '';
        img.onerror = function () { img.remove(); };
        row.appendChild(img);
      } else {
        row.appendChild(el('div', 'wb-acc-ph', '👤'));
      }
      var meta = el('div', 'wb-acc-meta');
      meta.appendChild(el('div', 'wb-acc-name', a.name || a.id));
      var sub = el('div', 'wb-acc-sub');
      sub.textContent = a.status_text || (a.status === 'ready' ? '已登录' : (a.status || ''));
      meta.appendChild(sub);
      row.appendChild(meta);
      if (a.review_count) {
        row.appendChild(el('span', 'wb-acc-badge', a.review_count));
      }
      row.addEventListener('click', function () {
        if (WB.cur !== a.id) selectAccount(a.id);
      });
      box.appendChild(row);
    });
    var cnt = $('wbAccCount');
    if (cnt) cnt.textContent = WB.accounts.length;
    syncAccAll();
    syncStart();
  }

  function syncAccAll() {
    var all = $('wbAccAll');
    if (!all) return;
    var n = WB.checkedAcc.size;
    all.checked = n > 0 && n === WB.accounts.length;
  }
  function syncStart() {
    var btn = $('wbStart');
    var tip = $('wbStartTip');
    var n = WB.checkedAcc.size;
    if (btn) btn.disabled = n === 0;
    if (tip) {
      tip.textContent = n
        ? ('已勾选 ' + n + ' 个账号，点「开始工作」')
        : '先在左边勾选发布账号';
    }
  }

  function selectAccount(aid, noLoad) {
    WB.cur = aid;
    var acc = findAcc(aid);
    var av = $('wbCurAvatar');
    var nm = $('wbCurName');
    var hint = $('wbCurHint');
    if (av) {
      if (acc && acc.avatar_url) { av.src = acc.avatar_url; av.style.display = ''; }
      else { av.removeAttribute('src'); av.style.display = 'none'; }
    }
    if (nm) nm.textContent = acc ? (acc.name || acc.id) : '选一个发布账号';
    if (hint) hint.textContent = acc
      ? ('待审 ' + (acc.review_count || 0) + ' 条 · 引用了 ' + presetsOf(aid).length + ' 个预设')
      : '左边点一下账号，这里就是它独立的工作页';
    // 左列高亮
    document.querySelectorAll('.wb-acc').forEach(function (r) {
      r.classList.toggle('on', r.dataset.aid === aid);
    });
    if (!WB.presetSel[aid]) WB.presetSel[aid] = null;
    renderPresets();
    // 池子：自动抓取 / 选品车 各自记各自；优先用这个账号上次选的
    var sel = (WB.sel || {})[aid] || {};
    WB.poolByMode = {};
    ['api', 'cart'].forEach(function (m) {
      var saved = (sel.pool && isPoolOfMode(sel.pool, m)) ? sel.pool : '';
      WB.poolByMode[m] = saved || firstPoolOfMode(m);
    });
    var poolId = WB.poolByMode[WB.pickMode] || '';
    if (poolId) {
      WB.sel[aid] = { pool: poolId };
      post('/api/workbench/select', { account_id: aid, pool: poolId })
        .catch(function () {});
    }
    renderPools(poolId);
    if (poolId) loadPool(poolId);
    else { WB.pool = null; WB.items = []; renderProducts([]); }
    loadReviews();
  }

  /* ---------------- 选品区：百应号 / 粒度 ---------------- */
  function renderBuyin() {
    var sel = $('wbBuyinSel');
    if (sel) {
      var keep = sel.value;
      sel.innerHTML = '';
      if (!WB.buyins.length) {
        var o0 = document.createElement('option');
        o0.value = ''; o0.textContent = '（还没有百应号）';
        sel.appendChild(o0);
      }
      WB.buyins.forEach(function (b) {
        var o = document.createElement('option');
        o.value = b.id;
        o.textContent = b.name + (b.status && b.status !== 'ready' ? '（' + b.status + '）' : '');
        sel.appendChild(o);
      });
      if (keep) sel.value = keep;
      else if (WB.settings.buyin_account_id) sel.value = WB.settings.buyin_account_id;
    }
    var bs = $('wbSetBuyin');
    if (bs) {
      bs.innerHTML = '<option value="">（自动挑一个可用的）</option>';
      WB.buyins.forEach(function (b) {
        var o = document.createElement('option');
        o.value = b.id; o.textContent = b.name;
        bs.appendChild(o);
      });
      bs.value = WB.settings.buyin_account_id || '';
    }
  }

  function renderScope() {
    var cb = $('wbScopeAcc');
    if (cb) cb.checked = WB.settings.selection_scope === 'account';
  }

  /* ---------------- 池子 ---------------- */
  function poolMetaText(p) {
    var bits = [];
    if (p.source === 'cart') bits.push('选品车');
    else if (p.source === 'ui') bits.push('关键词精确·按销量');
    else if (p.source === 'approx') bits.push('近似结果');
    else if (p.source === 'api') bits.push('接口精确');
    if (p.keyword) bits.push('「' + p.keyword + '」');
    if (p.price_min || p.price_max) {
      bits.push('¥' + (p.price_min || 0) + '~' + (p.price_max || '不限'));
    }
    if (p.sales_min) bits.push('月销≥' + p.sales_min);
    bits.push(p.count + ' 个');
    return bits.join(' · ');
  }

  function renderPools(poolId) {
    var box = $('wbPools');
    if (!box) return;
    box.innerHTML = '';
    var mode = WB.pickMode;
    var list = poolsOfMode(mode);
    if (!list.length) {
      box.appendChild(el('span', 'wb-muted',
        mode === 'cart'
          ? '选品车还没有池子 —— 上面「选品车抓取」抓一次'
          : '自动抓取还没有池子 —— 上面填关键词抓一次'));
      // 这个模式没池子 → 商品区不能继续显示另一个模式的商品
      if (!WB.pool || poolMode(WB.pool) !== mode) {
        WB.pool = null;
        WB.items = [];
        renderProducts([]);
      }
      return;
    }
    var cur = poolId
      || ((WB.pool && poolMode(WB.pool) === mode) ? WB.pool.id : '')
      || WB.poolByMode[mode]
      || list[0].id;
    list.forEach(function (p) {
      var on = p.id === cur;
      var card = el('div', 'wb-pool' + (on ? ' on' : ''));
      card.dataset.pid = p.id;
      card.title = (p.title || p.id) + '\n' + poolMetaText(p);
      card.appendChild(el('div', 'wb-pool-title', p.title || p.id));
      var meta = el('div', 'wb-pool-meta');
      meta.textContent = poolMetaText(p);
      card.appendChild(meta);
      var del = el('button', 'wb-pool-del', '×');
      del.type = 'button';
      del.title = '删除这个池子（连同里面的商品）';
      del.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (!confirm('删掉池子「' + (p.title || p.id) + '」？里面的商品会一起删。')) return;
        post('/api/pickcart/delete', { set_id: p.id }).then(function () {
          toast('已删除池子', 'ok');
          loadState(true).then(function () {
            if (WB.cur) selectAccount(WB.cur, true);
          });
        }).catch(function (e) { toast('删除失败：' + (e.message || e), 'err'); });
      });
      card.appendChild(del);
      card.addEventListener('click', function () {
        if (WB.pool && WB.pool.id === p.id) return;
        switchPool(p.id);
      });
      box.appendChild(card);
    });
  }

  /** 切换抓取方式：只换界面 + 换到该模式自己的池子 */
  function setPickMode(mode) {
    mode = (mode === 'cart') ? 'cart' : 'api';
    WB.pickMode = mode;
    document.querySelectorAll('.wb-tab').forEach(function (x) {
      x.classList.toggle('on', x.dataset.mode === mode);
    });
    $('wbPickApi').classList.toggle('hidden', mode !== 'api');
    $('wbPickCart').classList.toggle('hidden', mode !== 'cart');
    var hint = $('wbPickHint');
    if (hint) {
      hint.textContent = (mode === 'cart')
        ? '选品车池子：点一个池子就用它工作'
        : '自动抓取池子：点一个池子就用它工作';
    }
    var id = WB.poolByMode[mode] || firstPoolOfMode(mode);
    renderPools(id);
    if (id) {
      // 如果当前显示的就是这个池子，不重复请求
      if (!WB.pool || WB.pool.id !== id) switchPool(id);
    } else {
      WB.pool = null;
      WB.items = [];
      renderProducts([]);
    }
  }

  function switchPool(poolId) {
    if (!WB.cur) { toast('先点左边选一个发布账号', 'err'); return; }
    var p = poolById(poolId);
    if (p) WB.poolByMode[poolMode(p)] = poolId;
    post('/api/workbench/select', { account_id: WB.cur, pool: poolId })
      .then(function (d) {
        if (d.global_checked) WB.globalChecked = d.global_checked;
        renderPools(poolId);
        return loadPool(poolId);
      })
      .catch(function (e) { toast('切池子失败：' + (e.message || e), 'err'); });
  }

  function loadPool(poolId) {
    if (!poolId) { WB.pool = null; WB.items = []; renderProducts([]); return Promise.resolve(); }
    return api('/api/workbench/pool?id=' + encodeURIComponent(poolId) +
               '&account_id=' + encodeURIComponent(WB.cur || ''))
      .then(function (d) {
        WB.pool = d.set || { id: poolId, title: poolId };
        WB.items = d.items || [];
        WB.checkedKeys = new Set(d.checked || []);
        WB.poolByMode[poolMode(WB.pool)] = poolId;
        renderPools(poolId);
        renderProducts(WB.items);
        var hint = $('wbPickHint');
        if (hint) {
          var m = (WB.pool.meta || {});
          hint.textContent = (poolMode(WB.pool) === 'cart'
            ? '选品车池子：点一个池子就用它工作'
            : '自动抓取池子：点一个池子就用它工作')
            + (m.approx ? '（这个池子是近似结果）' : '');
        }
      })
      .catch(function (e) {
        toast('池子加载失败：' + (e.message || e), 'err');
        WB.pool = null; WB.items = []; renderProducts([]);
      });
  }

  /* ---------------- 商品网格 ---------------- */
  function productImg(it) {
    var p = String(it.image || '');
    if (p) {
      var base = p.split(/[\\/]/).pop();
      return '/picks-img/' + encodeURIComponent(base);
    }
    var u = String(it.image_url || '');
    return u.indexOf('http') === 0 ? u : '';
  }

  function renderProducts(items) {
    var box = $('wbProdGrid');
    if (!box) return;
    box.innerHTML = '';
    if (!items || !items.length) {
      box.appendChild(el('div', 'wb-empty', WB.pool ? '这个池子里没有商品' : '先在上面抓一批商品'));
      syncProdBar();
      return;
    }
    items.forEach(function (it) {
      var key = it.key || it.product_id || '';
      var card = el('div', 'wb-prod' + (WB.checkedKeys.has(key) ? ' on' : ''));
      card.dataset.key = key;
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'wb-prod-cb';
      cb.checked = WB.checkedKeys.has(key);
      card.appendChild(cb);
      var src = productImg(it);
      if (src) {
        var img = document.createElement('img');
        img.src = src; img.loading = 'lazy'; img.alt = '';
        img.onerror = function () {
          var ph = el('div', 'wb-prod-ph', '图加载失败');
          if (img.parentNode) img.parentNode.replaceChild(ph, img);
        };
        card.appendChild(img);
      } else {
        card.appendChild(el('div', 'wb-prod-ph', '无图'));
      }
      card.appendChild(el('div', 'wb-prod-title', it.title || '（无标题）'));
      var bits = [];
      if (it.price) bits.push('¥' + it.price);
      if (it.sales) bits.push(String(it.sales));
      else if (it.sales_num) bits.push('月销 ' + it.sales_num);
      if (it.commission_rate) bits.push('佣金 ' + it.commission_rate + '%');
      card.appendChild(el('div', 'wb-prod-meta', bits.join(' · ') || '—'));
      card.addEventListener('click', function (ev) {
        if (ev.target && ev.target.tagName === 'INPUT') return;
        cb.checked = !cb.checked;
        toggleProd(key, cb.checked, card);
      });
      cb.addEventListener('change', function () { toggleProd(key, cb.checked, card); });
      box.appendChild(card);
    });
    syncProdBar();
  }

  var _selTimer = null;
  function toggleProd(key, on, card) {
    if (on) WB.checkedKeys.add(key); else WB.checkedKeys.delete(key);
    if (card) card.classList.toggle('on', on);
    syncProdBar();
    if (_selTimer) clearTimeout(_selTimer);
    _selTimer = setTimeout(saveChecked, 350);
  }

  function saveChecked() {
    if (!WB.cur) return;
    var keys = Array.from(WB.checkedKeys);
    post('/api/workbench/select', { account_id: WB.cur, checked: keys })
      .then(function (d) {
        if (d.global_checked) WB.globalChecked = d.global_checked;
      })
      .catch(function (e) { toast('保存勾选失败：' + (e.message || e), 'err'); });
  }

  function syncProdBar() {
    var n = WB.items.length;
    var m = 0;
    WB.items.forEach(function (it) {
      var key = it.key || it.product_id || '';
      if (WB.checkedKeys.has(key)) m += 1;
    });
    var t = $('wbProdSel');
    if (t) t.textContent = '已选 ' + m + ' / ' + n;
    var all = $('wbProdAll');
    if (all) all.checked = n > 0 && m === n;
  }
  function toggleAllProd(on) {
    WB.checkedKeys = new Set();
    if (on) {
      WB.items.forEach(function (it) {
        WB.checkedKeys.add(it.key || it.product_id || '');
      });
    }
    renderProducts(WB.items);
    saveChecked();
  }

  /* ---------------- 预设卡片 ---------------- */
  function renderPresets() {
    var box = $('wbPresetGrid');
    if (!box) return;
    box.innerHTML = '';
    WB.presetNodes = {};
    var list = WB.cur ? presetsOf(WB.cur) : [];
    var runAll = !!WB.settings.run_all_presets;
    if (!WB.cur) {
      box.appendChild(el('div', 'wb-empty', '先点左边选一个发布账号'));
      return;
    }
    if (!WB.presetSel[WB.cur]) {
      // 设置里「全部跑」→ 默认全勾；否则默认只勾第一个
      var init = list.map(function (p) { return p.id; });
      WB.presetSel[WB.cur] = new Set(runAll ? init : init.slice(0, 1));
    }
    var sel = WB.presetSel[WB.cur];
    list.forEach(function (p) {
      var g = p.group || {};
      var card = el('div', 'wb-preset');
      card.dataset.pid = p.id;
      var head = el('div', 'wb-preset-head');
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.title = '本次「开始工作」要跑这个预设';
      cb.checked = sel.has(p.id);
      cb.addEventListener('change', function () {
        if (cb.checked) sel.add(p.id); else sel.delete(p.id);
      });
      head.appendChild(cb);
      head.appendChild(el('b', '', p.name || '预设'));
      card.appendChild(head);
      var body = el('div', 'wb-preset-body');
      body.appendChild(el('div', '', '目标号：' + (p.target_douyin ? '@' + p.target_douyin : '（未设）')));
      body.appendChild(el('div', '', '文案：' + (p.caption_lib || '—') +
        ' ｜ 标签：' + (p.tag_lib || '—')));
      body.appendChild(el('div', '', '数量：做 ' + (g.count || 1) + ' 个商品' +
        (g.cart === false ? ' ｜ 不带车' : ' ｜ 带车')));
      var _states = ['FFmpeg：' + (g.opt_on === false ? '关' : '开')];
      if (g.opt_on !== false && g.use_dur === false) _states.push('不指定时长');
      if (g.tts_text) _states.push('口播：' + String(g.tts_text).slice(0, 10));
      body.appendChild(el('div', '', _states.join(' ｜ ')));
      var _users = refAccounts(p.id);
      if (_users.length) {
        body.appendChild(el('div', '', '被 ' + _users.length + ' 个账号引用'));
      }
      card.appendChild(body);
      var acts = el('div', 'wb-preset-acts');
      var bSet = el('button', 'btn btn-ghost btn-sm', '⚙ 设置');
      bSet.type = 'button';
      bSet.addEventListener('click', function () { openPreset(p.id); });
      acts.appendChild(bSet);
      var bRun = el('button', 'btn btn-ghost btn-sm', '▶ 只跑这个');
      bRun.type = 'button';
      bRun.addEventListener('click', function () { runOne(p.id); });
      acts.appendChild(bRun);
      var bCopy = el('button', 'btn btn-ghost btn-sm', '⧉ 复制');
      bCopy.type = 'button';
      bCopy.title = '复制一份同样的预设（做变体用）';
      bCopy.addEventListener('click', function () {
        if (!confirm('复制预设「' + (p.name || '') + '」？')) return;
        post('/api/workbench/preset/' + encodeURIComponent(p.id) + '/duplicate',
             { account_id: WB.cur })
          .then(function () {
            toast('已复制预设', 'ok');
            return loadState(true);
          })
          .then(function () { if (WB.cur) selectAccount(WB.cur, true); })
          .catch(function (e) { toast('复制失败：' + (e.message || e), 'err'); });
      });
      acts.appendChild(bCopy);
      var bDel = el('button', 'btn btn-ghost btn-sm', '✕ 移除');
      bDel.type = 'button';
      bDel.title = '只是这个账号不再引用，不会删掉全局预设';
      bDel.addEventListener('click', function () {
        if (!confirm('让「' + (findAcc(WB.cur) || {}).name + '」不再引用预设「' +
                     (p.name || p.id) + '」？\n（只是解除引用，全局预设还在）')) return;
        post('/api/workbench/ref', { account_id: WB.cur, remove: p.id })
          .then(function () { toast('已移除引用', 'ok'); return loadState(true); })
          .then(function () { if (WB.cur) selectAccount(WB.cur, true); })
          .catch(function (e) { toast('移除失败：' + (e.message || e), 'err'); });
      });
      acts.appendChild(bDel);
      card.appendChild(acts);
      box.appendChild(card);
      WB.presetNodes[p.id] = card;
    });

    var add = el('div', 'wb-preset-add');
    add.appendChild(el('div', 'wb-plus', '＋'));
    add.appendChild(el('div', '', '新建预设'));
    add.addEventListener('click', function () { openPreset(null); });
    box.appendChild(add);
  }

  /* ======================================================================
     二、预设弹窗
     ====================================================================== */
  function fillSelect(sel, list, cur, placeholder) {
    if (!sel) return;
    sel.innerHTML = '';
    var o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = placeholder || '（不选）';
    sel.appendChild(o0);
    (list || []).forEach(function (x) {
      var o = document.createElement('option');
      o.value = x;
      o.textContent = x;
      if (cur === x) o.selected = true;
      sel.appendChild(o);
    });
    sel.value = cur || '';
  }

  function openPreset(pid) {
    if (!WB.cur) { toast('先选一个发布账号', 'err'); return; }
    var p = pid ? presetById(pid) : null;
    WB.editing = p ? p.id : null;
    WB.uploads = {
      face_image: (p && p.group && p.group.face_image) || '',
      face_name: (p && p.group && p.group.face_name) || '',
      bg_image: (p && p.group && p.group.bg_image) || '',
      bg_name: (p && p.group && p.group.bg_name) || '',
      template_video: (p && p.group && p.group.template_video) || '',
      template_name: (p && p.group && p.group.template_name) || '',
    };
    $('wbPresetTitle').textContent = p ? ('修改预设 · ' + (p.name || '')) : '新建预设';
    $('wbPName').value = p ? (p.name || '') : '';
    $('wbPTarget').value = p ? (p.target_douyin || '') : '';
    fillSelect($('wbPCaptionLib'), WB.captions, p ? (p.caption_lib || '') : '', '（不用文案库）');
    fillSelect($('wbPTagLib'), WB.tags, p ? (p.tag_lib || '') : '', '（不用标签库）');
    var g = (p && p.group) || {};
    $('wbPCount').value = g.count || 1;
    $('wbPPrompt').value = g.prompt || '';
    $('wbPCart').checked = g.cart !== false;
    // ★ 默认值以「不填时」为准：FFmpeg 默认勾，AI 声明默认不勾
    $('wbPOpt').checked = g.opt_on !== false;
    $('wbPCrop').checked = !!g.wm_crop;
    $('wbPDeclare').checked = g.declare_ai === true;
    $('wbPOptLink').value = g.opt_link || '';
    $('wbPTts').value = g.tts_text || '';
    $('wbPKeep').checked = !!g.keep_prev_audio;
    $('wbPGenFirst').checked = !!g.video_generate_first;
    $('wbPUseDur').checked = g.use_dur !== false;
    $('wbPDur').value = g.opt_target_seconds || '8';
    $('wbPExtraShots').checked = !!g.extra_shots;
    $('wbPExtraAll').checked = !!g.extra_all_images;
    $('wbPTplHole').value = g.template_hole || '';
    $('wbPTplDur').value = g.template_dur_mode || 'video';
    $('wbPresetErr').textContent = '';
    $('wbPresetDel').style.display = p ? '' : 'none';
    fillTargetPick();
    syncUploadTip();
    syncPresetOptFields();
    $('wbPresetModal').classList.remove('hidden');
  }

  function fillTargetPick() {
    var sel = $('wbPTargetPick');
    if (!sel) return;
    sel.innerHTML = '<option value="">（从记录里选）</option>';
    (WB.targets || []).forEach(function (t) {
      var o = document.createElement('option');
      o.value = t.handle || '';
      o.textContent = (t.nickname || t.handle) + (t.handle ? '（' + t.handle + '）' : '');
      sel.appendChild(o);
    });
  }

  function syncUploadTip() {
    var t = $('wbPUploadTip');
    if (!t) return;
    var bits = [];
    if (WB.uploads.face_name) bits.push('脸：' + WB.uploads.face_name);
    if (WB.uploads.bg_name) bits.push('背景：' + WB.uploads.bg_name);
    if (WB.uploads.template_name) bits.push('模板：' + WB.uploads.template_name);
    t.textContent = bits.length ? bits.join(' ｜ ') : '没选就是不用';
  }

  /** 没勾 FFmpeg 优化时，音频链接/成品时长都不该能填（填了也不会用） */
  function syncPresetOptFields() {
    var on = !!($('wbPOpt') || {}).checked;
    var durOn = !!($('wbPUseDur') || {}).checked;
    var link = $('wbPOptLink'); if (link) link.disabled = !on;
    var useDur = $('wbPUseDur'); if (useDur) useDur.disabled = !on;
    var dur = $('wbPDur'); if (dur) dur.disabled = !on || !durOn;
  }

  function closePreset() {
    $('wbPresetModal').classList.add('hidden');
    WB.editing = null;
  }

  function collectGroup() {
    var count = intVal($('wbPCount').value, 1, 1, 20);
    return {
      count: count,
      prompt: String($('wbPPrompt').value || '').trim(),
      tags: '',
      cart: !!$('wbPCart').checked,
      opt_on: !!$('wbPOpt').checked,
      opt_link: String($('wbPOptLink').value || '').trim(),
      douyin_web: '',
      video_seconds: '',
      use_dur: !!$('wbPUseDur').checked,
      opt_target_seconds: $('wbPDur').value || '8',
      extra_shots: !!$('wbPExtraShots').checked,
      extra_all_images: !!$('wbPExtraAll').checked,
      tts_text: String($('wbPTts').value || '').trim(),
      keep_prev_audio: !!$('wbPKeep').checked,
      video_generate_first: !!$('wbPGenFirst').checked,
      wm_crop: !!$('wbPCrop').checked,
      declare_ai: !!$('wbPDeclare').checked,
      face_image: WB.uploads.face_image || '',
      face_name: WB.uploads.face_name || '',
      bg_image: WB.uploads.bg_image || '',
      bg_name: WB.uploads.bg_name || '',
      template_video: WB.uploads.template_video || '',
      template_name: WB.uploads.template_name || '',
      template_hole: String($('wbPTplHole').value || '').trim(),
      template_dur_mode: $('wbPTplDur').value || 'video',
      cart_short_title: ''
    };
  }

  function savePreset() {
    var name = String($('wbPName').value || '').trim();
    if (!name) {
      $('wbPresetErr').textContent = '先填预设名称';
      $('wbPName').focus();
      return;
    }
    var body = {
      id: WB.editing || '',
      account_id: WB.cur,
      name: name,
      target_douyin: String($('wbPTarget').value || '').trim(),
      caption_lib: $('wbPCaptionLib').value || '',
      tag_lib: $('wbPTagLib').value || '',
      group: collectGroup(),
    };
    var btn = $('wbPresetSave');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    var wasCreating = !WB.editing;
    post('/api/workbench/preset', body)
      .then(function (d) {
        // 新建后重置勾选 → 按设置重新默认（新预设排在最前，一定会被勾上）
        if (wasCreating && WB.cur) WB.presetSel[WB.cur] = null;
        toast(wasCreating ? '预设已创建' : '预设已保存', 'ok');
        closePreset();
        return loadState(true);
      })
      .then(function () { if (WB.cur) selectAccount(WB.cur, true); })
      .catch(function (e) {
        $('wbPresetErr').textContent = '保存失败：' + (e.message || e);
      })
      .finally(function () {
        if (btn) { btn.disabled = false; btn.textContent = '保存'; }
      });
  }

  function deletePreset() {
    if (!WB.editing) return;
    var p = presetById(WB.editing);
    if (!p) return;
    var users = refAccounts(p.id);
    var tail = users.length
      ? ('\n\n注意：' + users.length + ' 个账号正在引用它：\n' + users.join('、'))
      : '';
    if (!confirm('彻底删除全局预设「' + (p.name || p.id) + '」？' + tail +
                 '\n\n所有引用它的账号都会一起失去它。')) return;
    post('/api/workbench/preset/' + encodeURIComponent(p.id) + '/delete')
      .then(function () {
        toast('已删除预设', 'ok');
        closePreset();
        return loadState(true);
      })
      .then(function () { if (WB.cur) selectAccount(WB.cur, true); })
      .catch(function (e) { toast('删除失败：' + (e.message || e), 'err'); });
  }

  /* ---------------- 引用已有预设 ---------------- */
  function openRefModal() {
    if (!WB.cur) { toast('先选一个发布账号', 'err'); return; }
    var box = $('wbRefList');
    box.innerHTML = '';
    if (!WB.presets.length) {
      box.appendChild(el('div', 'wb-empty', '还没有全局预设 —— 先「新建预设」'));
    }
    var cur = new Set(WB.refs[WB.cur] || []);
    WB.presets.forEach(function (p) {
      var row = el('label', 'wb-ref-item' + (cur.has(p.id) ? ' on' : ''));
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = p.id;
      cb.checked = cur.has(p.id);
      cb.addEventListener('change', function () {
        if (cb.checked) cur.add(p.id); else cur.delete(p.id);
        row.classList.toggle('on', cb.checked);
      });
      row.appendChild(cb);
      row.appendChild(el('span', '', p.name || p.id));
      row.appendChild(el('span', 'wb-ref-meta',
        (p.target_douyin ? '@' + p.target_douyin + ' · ' : '') +
        ((p.group && p.group.count) || 1) + ' 条'));
      box.appendChild(row);
    });
    $('wbRefSave').dataset.acc = WB.cur;
    $('wbRefModal').classList.remove('hidden');
    $('wbRefSave')._cur = cur;
  }

  function saveRefs() {
    var box = $('wbRefModal');
    var set = $('wbRefSave')._cur || new Set();
    post('/api/workbench/ref', {
      account_id: box.dataset.acc || WB.cur,
      preset_ids: Array.from(set)
    }).then(function () {
      toast('引用已保存', 'ok');
      $('wbRefModal').classList.add('hidden');
      return loadState(true);
    }).then(function () { if (WB.cur) selectAccount(WB.cur, true); })
      .catch(function (e) { toast('保存失败：' + (e.message || e), 'err'); });
  }

  /* ======================================================================
     三、设置
     ====================================================================== */
  function openSettings() {
    $('wbSetConc').value = WB.settings.max_concurrent || 0;
    $('wbSetRunAll').value = WB.settings.run_all_presets ? '1' : '0';
    $('wbSetScope').value = WB.settings.selection_scope || 'global';
    renderBuyin();
    $('wbSetModal').classList.remove('hidden');
  }
  function saveSettings() {
    var body = {
      max_concurrent: intVal($('wbSetConc').value, 0, 0, 50),
      run_all_presets: $('wbSetRunAll').value === '1',
      selection_scope: $('wbSetScope').value,
      buyin_account_id: $('wbSetBuyin').value || '',
    };
    post('/api/workbench/settings', body).then(function (d) {
      WB.settings = d.settings || WB.settings;
      toast('设置已保存', 'ok');
      $('wbSetModal').classList.add('hidden');
      renderScope();
      renderPresets();
      renderBuyin();
    }).catch(function (e) { toast('保存失败：' + (e.message || e), 'err'); });
  }

  /* ======================================================================
     四、抓取（自动 / 选品车 / 采集接口）
     ====================================================================== */
  function startPickApi() {
    var kw = String($('wbKw').value || '').trim();
    if (!kw) { toast('先填关键词', 'err'); $('wbKw').focus(); return; }
    var pmin = num($('wbPriceMin').value, 0);
    var pmax = num($('wbPriceMax').value, 0);
    if (pmin && pmax && pmin > pmax) {
      toast('售价最低 ' + pmin + ' 比最高 ' + pmax + ' 还大，条件写反了', 'err');
      $('wbPriceMin').focus();
      return;
    }
    var body = {
      mode: 'api',
      keyword: kw,
      count: intVal($('wbPickN').value, 20, 1, 100),
      price_min: pmin,
      price_max: pmax,
      sales_min: num($('wbSalesMin').value, 0),
      buyin_account_id: $('wbBuyinSel').value || '',
    };
    doPick(body, '🔍 已开始自动抓取，进度看右上角');
  }
  function startPickCart() {
    var body = {
      mode: 'cart',
      count: intVal($('wbCartN').value, 10, 1, 60),
      buyin_account_id: $('wbBuyinSel').value || '',
    };
    if (!body.buyin_account_id) { toast('先选一个大百应号', 'err'); return; }
    doPick(body, '🛒 已开始选品车抓取（较慢，别关窗口）');
  }
  function doPick(body, okMsg) {
    var eb = $('wbPickError');
    if (eb) { eb.textContent = ''; eb.classList.add('hidden'); }
    var btn = body.mode === 'api' ? $('wbPickGo') : $('wbCartGo');
    if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
    post('/api/workbench/pick', body).then(function (d) {
      toast(okMsg, 'ok');
      if (d.job && d.job.id) WB.lastJob[d.job.id] = d.job.status || 'pending';
      pollJobs(true);
    }).catch(function (e) {
      toast('提交失败：' + (e.message || e), 'err');
    }).finally(function () {
      setTimeout(function () {
        if (btn) {
          btn.disabled = false;
          btn.textContent = body.mode === 'api' ? '开始抓取' : '抓取到池子';
        }
      }, 1200);
    });
  }
  function probeApi() {
    var btn = $('wbProbe');
    if (btn) { btn.disabled = true; btn.textContent = '采集中…'; }
    post('/api/workbench/probe', {
      buyin_account_id: $('wbBuyinSel').value || ''
    }).then(function (d) {
      toast('已开始采集百应接口参数（会弹一个百应窗口，别关）', 'ok');
      if (d.job && d.job.id) WB.lastJob[d.job.id] = d.job.status || 'pending';
      pollJobs(true);
    }).catch(function (e) {
      toast('采集失败：' + (e.message || e), 'err');
    }).finally(function () {
      setTimeout(function () {
        if (btn) { btn.disabled = false; btn.textContent = '🔧 采集接口'; }
      }, 1500);
    });
  }

  /* ---------------- 任务轮询（抓取 / 采集 / 工作） ---------------- */
  function jobKinds(j) {
    return j && (j.kind === 'wb_pick' || j.kind === 'wb_probe' ||
                 j.kind === 'workbench' || j.kind === 'pickcart');
  }

  /** 抓取/采集刚结束：统一刷新（自动抓取和选品车都要刷） */
  function onPickJobDone(j) {
    var isCart = (j.kind === 'pickcart');
    var isProbe = (j.kind === 'wb_probe');
    var label = isProbe ? '接口采集' : (isCart ? '选品车抓取' : '自动抓取');
    var okDone = (j.status === 'success');
    var rawMsg = String(j.message || '看日志');
    var shown = (rawMsg.indexOf('失败') >= 0) ? rawMsg : (label + '失败：' + rawMsg);
    toast(okDone ? (label + '完成') : shown, okDone ? 'ok' : 'err');
    if (!okDone) {
      // 失败原因留在页面上（单独一行，不会被后续刷新覆盖）
      var errBox = $('wbPickError');
      if (errBox) {
        errBox.textContent = shown;
        errBox.classList.remove('hidden');
      }
      loadState(true);
      return;
    }
    var errBox2 = $('wbPickError');
    if (errBox2) { errBox2.textContent = ''; errBox2.classList.add('hidden'); }
    var mode = isCart ? 'cart' : 'api';
    var sid = (j.result && j.result.set_id) || '';
    loadState(true).then(function () {
      if (isProbe) { selectAccount(WB.cur, true); return; }
      if (!WB.cur) return;
      if (sid) {
        WB.poolByMode[mode] = sid;
        if (WB.pickMode !== mode) setPickMode(mode);
        switchPool(sid);
      } else {
        selectAccount(WB.cur, true);
      }
    });
  }

  function pollJobs(once) {
    var v = $('viewWorkbench');
    if (!once && (!v || !v.classList.contains('is-active'))) return;
    api('/api/state').then(function (d) {
      var js = (d.jobs || []).filter(jobKinds);
      renderRunning(js);
      renderTaskLogs(js);
      js.forEach(function (j) {
        var prev = WB.lastJob[j.id];
        var terminal = (j.status === 'success' || j.status === 'failed' ||
                        j.status === 'stopped');
        // 页面刷新后第一次看到已结束的抓取任务：也补一次刷新（看创建时间）
        var fresh = (!prev && terminal && (j.created_at || 0) > (WB.bootAt || 0));
        if (terminal && ((prev && prev !== j.status) || fresh)) {
          if (j.kind === 'workbench') {
            loadReviews();
          } else if (j.kind === 'wb_pick' || j.kind === 'wb_probe' ||
                     j.kind === 'pickcart') {
            if (j.status !== 'stopped') onPickJobDone(j);
          }
        }
        WB.lastJob[j.id] = j.status;
      });
    }).catch(function () {});
  }
  function renderRunning(list) {
    var box = $('wbRunning');
    if (!box) return;
    var run = (list || []).filter(function (j) {
      return j.status === 'running' || j.status === 'pending';
    });
    if (!run.length) { box.textContent = ''; return; }
    var j = run[0];
    var msg = j.message || '';
    var pct = j.progress ? (' ' + j.progress + '%') : '';
    box.textContent = '运行中 ' + run.length + ' ｜ ' +
      (j.nickname || j.kind_text || '任务') + pct + (msg ? ' · ' + msg : '');
    box.title = box.textContent;
  }

  /* ---------------- 任务日志抽屉 ---------------- */
  var WB_JOB_STATUS = {
    pending: '排队中', running: '运行中', success: '完成',
    failed: '失败', stopped: '已停止'
  };

  function jobLines(j, full) {
    var arr = (full && WB.logCache[j.id]) ? WB.logCache[j.id] : (j.logs || []);
    return (arr || []).map(function (x) {
      return (x && x.msg !== undefined) ? x.msg : String(x);
    });
  }

  function stopJob(jid) {
    if (!jid) return;
    if (!confirm('停止这个任务？')) return;
    post('/api/jobs/' + encodeURIComponent(jid) + '/stop', {}).then(function () {
      toast('已请求停止', 'ok');
      pollJobs(true);
    }).catch(function (e) { toast('停止失败：' + (e.message || e), 'err'); });
  }

  function rerunJob(jid) {
    if (!jid) return;
    if (!confirm('重跑这个任务？\n（只重跑它；做完照旧进审核台，不自动发布）')) return;
    post('/api/jobs/' + encodeURIComponent(jid) + '/rerun', {}).then(function (d) {
      var nj = (d && d.job) || null;
      if (nj && nj.id) WB.logFocus = nj.id;
      toast('已开始重跑', 'ok');
      pollJobs(true);
    }).catch(function (e) { toast('重跑失败：' + (e.message || e), 'err'); });
  }

  function focusJob(jid) {
    WB.logFocus = jid || '';
    if (!jid) return;
    api('/api/jobs/' + encodeURIComponent(jid)).then(function (d) {
      var j = (d && d.job) || null;
      if (!j) return;
      WB.logCache[j.id] = j.logs || [];
      renderTaskLogs(WB.lastJobs);
    }).catch(function () {});
  }

  /** 只刷新「展开的那个任务」的完整日志（2.5 秒一次，不重绘整块） */
  function refreshFocusLog(force) {
    if (!WB.logOpen || !WB.logFocus || WB.logFetching) return;
    if (!force && (Date.now() - (WB.logFetchAt || 0) < 2400)) return;
    WB.logFetching = true;
    WB.logFetchAt = Date.now();
    api('/api/jobs/' + encodeURIComponent(WB.logFocus)).then(function (d) {
      var j = (d && d.job) || null;
      if (!j || j.id !== WB.logFocus) return;
      WB.logCache[j.id] = j.logs || [];
      var pre = document.querySelector('.wb-ljob pre[data-jid="' + j.id + '"]');
      if (!pre) return;
      var atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;
      var lines = jobLines(j, true);
      pre.textContent = lines.length ? lines.slice(-300).join('\n') : '（还没有日志）';
      if (atBottom) pre.scrollTop = pre.scrollHeight;
    }).catch(function () {}).finally(function () { WB.logFetching = false; });
  }

  function renderTaskLogs(jobs) {
    WB.lastJobs = jobs || [];
    var running = WB.lastJobs.filter(function (j) {
      return j.status === 'running' || j.status === 'pending';
    }).length;
    var btn = $('wbLogBtn');
    if (btn) {
      btn.textContent = '📜 任务日志' + (running ? (' (' + running + ')') : '');
      btn.classList.toggle('wb-log-on', running > 0);
    }
    var sum = $('wbLogSummary');
    if (sum) {
      sum.textContent = WB.lastJobs.length
        ? ('共 ' + WB.lastJobs.length + ' 个，运行中 ' + running)
        : '还没有工作台任务';
    }
    if (!WB.logOpen) return;
    var box = $('wbLogList');
    if (!box) return;

    // 记住每张日志的滚动位置（不在底部就别硬拉到底）
    var scrolls = {};
    box.querySelectorAll('pre[data-jid]').forEach(function (p) {
      scrolls[p.dataset.jid] = {
        top: p.scrollTop,
        bottom: (p.scrollHeight - p.scrollTop - p.clientHeight) < 24
      };
    });

    var openId = WB.logFocus;
    var list = WB.lastJobs.slice().sort(function (a, b) {
      return (b.created_at || 0) - (a.created_at || 0);
    }).slice(0, 10);
    box.innerHTML = '';
    if (!list.length) {
      box.appendChild(el('div', 'wb-empty',
        '还没有任务。抓取或开始工作后，这里会有实时日志。'));
      return;
    }
    list.forEach(function (j) {
      var card = el('div', 'wb-ljob');
      card.dataset.jid = j.id;
      var head = el('div', 'wb-ljob-head');
      head.appendChild(el('b', '', j.nickname || j.kind_text || j.id));
      head.appendChild(el('span', 'wb-ljob-st ' + (j.status || ''),
        WB_JOB_STATUS[j.status] || j.status || ''));
      if (j.progress) head.appendChild(el('span', 'wb-muted', j.progress + '%'));
      var acts = el('span', 'wb-ljob-acts');
      var fb = el('button', 'btn btn-ghost btn-xs' + (openId === j.id ? ' wb-on' : ''),
        openId === j.id ? '✓ 完整' : '完整日志');
      fb.type = 'button';
      fb.title = '拉取这个任务的完整日志（不受 15 行限制）';
      fb.addEventListener('click', function () { focusJob(j.id); });
      acts.appendChild(fb);
      if (j.can_rerun) {
        var rb = el('button', 'btn btn-ghost btn-xs', '重跑');
        rb.type = 'button';
        rb.title = '只重跑这一个失败/已停止的任务';
        rb.addEventListener('click', function () { rerunJob(j.id); });
        acts.appendChild(rb);
      }
      if (j.status === 'running' || j.status === 'pending') {
        var sb = el('button', 'btn btn-ghost btn-xs wb-ljob-stop', '停止');
        sb.type = 'button';
        sb.addEventListener('click', function () { stopJob(j.id); });
        acts.appendChild(sb);
      }
      head.appendChild(acts);
      card.appendChild(head);

      var meta = el('div', 'wb-ljob-meta');
      meta.textContent = (j.message || '') +
        (j.finished_at ? (' ｜ 结束 ' + fmtTime(j.finished_at)) : '');
      card.appendChild(meta);

      var pre = document.createElement('pre');
      pre.dataset.jid = j.id;
      var lines = jobLines(j, openId === j.id);
      pre.textContent = lines.length ? lines.slice(-300).join('\n') : '（还没有日志）';
      card.appendChild(pre);
      box.appendChild(card);

      var sc = scrolls[j.id];
      pre.scrollTop = (sc && !sc.bottom) ? sc.top : pre.scrollHeight;
    });

    if (!WB.logFocus) {
      WB.logFocus = list[0].id;
    }
    refreshFocusLog(false);
  }

  function toggleLogs(open) {
    WB.logOpen = (open === undefined) ? !WB.logOpen : !!open;
    var box = $('wbLogBox');
    if (box) box.classList.toggle('hidden', !WB.logOpen);
    if (WB.logOpen) {
      renderTaskLogs(WB.lastJobs);
      var b = $('wbLogList');
      if (b) b.scrollTop = b.scrollHeight;
      pollJobs(true);
    }
  }

  /* ======================================================================
     五、开始工作
     ====================================================================== */
  function checkedPresetIds(acc) {
    var list = presetsOf(acc).map(function (p) { return p.id; });
    var sel = WB.presetSel[acc];
    if (!sel) {
      // 还没点开过这个账号：按设置给默认（全部 / 只第一个）
      return WB.settings.run_all_presets ? list : list.slice(0, 1);
    }
    return Array.from(sel);
  }

  function preflightBody(extra) {
    var ids = Array.from(WB.checkedAcc);
    // ★ 永远按卡片上勾选的预设跑（勾几个跑几个）；设置只决定默认勾选
    var body = {
      account_ids: ids,
      run_all: false,
      preset_ids: {},
    };
    ids.forEach(function (aid) {
      body.preset_ids[aid] = checkedPresetIds(aid);
    });
    if (extra) Object.assign(body, extra);
    return body;
  }

  function startWork() {
    var ids = Array.from(WB.checkedAcc);
    if (!ids.length) { toast('先勾选发布账号', 'err'); return; }
    var btn = $('wbStart');
    if (btn) { btn.disabled = true; btn.textContent = '预检中…'; }
    postRaw('/api/workbench/preflight', preflightBody())
      .then(function (res) {
        // ★ 预检不通过时接口返回 HTTP 400 + {ok:false, errors:[...]}，
        //   这里要把它交给弹窗显示（不能当异常吞掉）
        openPreflight((res && res.data) || {});
      })
      .catch(function (e) {
        alert('预检失败：' + (e.message || e));
      })
      .finally(function () {
        if (btn) { btn.disabled = false; btn.textContent = '▶ 开始工作'; }
      });
  }

  /* ---------------- 开始工作 · 预检弹窗 ---------------- */
  function openPreflight(p) {
    WB.pf = p || {};
    var sum = $('wbPfSummary');
    if (sum) {
      sum.innerHTML = '';
      sum.appendChild(el('div', '', '本次预检出 ' + (p.task_n || 0) +
        ' 个任务（每个任务一个独立窗口）'));
      sum.appendChild(el('div', '', '豆包号：需要 ' + (p.need_doubao || 0) +
        '，可用 ' + (p.free_doubao || 0)));
      sum.appendChild(el('div', '', '豆包生成：需要 ' + (p.need_gen || 0) +
        ' 条，今日可用 ' + (p.free_gen || 0) + ' 次'));
      sum.appendChild(el('div', '', '抖音号：需要 ' + (p.need_douyin || 0) +
        '，可用 ' + (p.free_douyin || 0)));
    }
    var errBox = $('wbPfErr');
    if (errBox) {
      var errs = p.errors || [];
      errBox.textContent = errs.length ? ('不能开始：\n- ' + errs.join('\n- ')) : '';
      errBox.classList.toggle('hidden', !errs.length);
    }
    var list = $('wbPfList');
    if (list) {
      list.innerHTML = '';
      (p.tasks || []).forEach(function (t, i) {
        var row = el('label', 'wb-pf-task' + (p.ok ? ' on' : ''));
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = !!p.ok;
        cb.disabled = !p.ok;
        cb.dataset.idx = String(i);
        cb.addEventListener('change', function () {
          row.classList.toggle('on', cb.checked);
          syncPfGo();
        });
        row.appendChild(cb);
        var meta = el('div', '');
        meta.appendChild(el('div', '', t.account_name + ' · ' + t.preset_name +
          '（' + (t.count_eff || 0) + ' 个商品 = ' + (t.count_eff || 0) + ' 条视频）'));
        meta.appendChild(el('div', 'wb-pf-meta',
          '豆包：' + (t.doubao_name || '—') + ' ｜ 抖音：' +
          (t.douyin_name || '—') + ' ｜ 池子：' + (t.pool_title || '—')));
        row.appendChild(meta);
        list.appendChild(row);
      });
    }
    var warn = $('wbPfWarn');
    if (warn) {
      var ws = p.warnings || [];
      warn.textContent = ws.length ? ('⚠ ' + ws.join('\n⚠ ')) : '';
      warn.classList.toggle('hidden', !ws.length);
    }
    syncPfGo();
    $('wbPreflightModal').classList.remove('hidden');
  }

  function syncPfGo() {
    var go = $('wbPfGo');
    if (!go) return;
    var p = WB.pf || {};
    var n = document.querySelectorAll('#wbPfList input[type=checkbox]:checked').length;
    if (!p.ok) {
      go.disabled = true;
      go.textContent = '不能开始';
      return;
    }
    go.disabled = n === 0;
    go.textContent = n ? ('开始 ' + n + ' 个任务') : '先勾任务';
  }

  function closePreflight() {
    $('wbPreflightModal').classList.add('hidden');
    WB.pf = null;
  }

  function goPreflight() {
    var p = WB.pf || {};
    if (!p.ok) return;
    var byAcc = {};
    var n = 0;
    document.querySelectorAll('#wbPfList input[type=checkbox]').forEach(function (cb) {
      if (!cb.checked) return;
      var t = (p.tasks || [])[Number(cb.dataset.idx)];
      if (!t || !t.account_id || !t.preset_id) return;
      if (!byAcc[t.account_id]) byAcc[t.account_id] = [];
      if (byAcc[t.account_id].indexOf(t.preset_id) < 0) {
        byAcc[t.account_id].push(t.preset_id);
      }
      n += 1;
    });
    if (!n) { toast('至少勾一个任务', 'err'); return; }
    var go = $('wbPfGo');
    if (go) { go.disabled = true; go.textContent = '提交中…'; }
    post('/api/workbench/run', {
      account_ids: Object.keys(byAcc),
      run_all: false,
      preset_ids: byAcc,
    }).then(function (r) {
      toast(r.message || ('已开始 ' + n + ' 个任务'), 'ok');
      if ((r.warnings || []).length) {
        toast('注意：' + r.warnings.join('；'), 'err');
      }
      closePreflight();
      pollJobs(true);
    }).catch(function (e) {
      alert('提交失败：' + (e.message || e));
    }).finally(function () {
      syncPfGo();
    });
  }

  function runOne(pid) {
    var p = presetById(pid);
    if (!p) return;
    var accName = (findAcc(WB.cur) || {}).name || '';
    if (!confirm('只跑这一个预设？\n\n' + accName + ' · ' + (p.name || '') +
                 '\n做完进审核台，不自动发布。')) return;
    var body = {
      account_ids: [WB.cur],
      run_all: false,
      preset_ids: {},
    };
    body.preset_ids[WB.cur] = [pid];
    postRaw('/api/workbench/preflight', body).then(function (res) {
      var pf = (res && res.data) || {};
      if (!pf.ok) {
        alert('还不能开始：\n\n- ' + (pf.errors || []).join('\n- '));
        return;
      }
      if ((pf.warnings || []).length) {
        if (!confirm('注意：\n- ' + pf.warnings.join('\n- ') + '\n\n继续？')) return;
      }
      return post('/api/workbench/run', body).then(function (r) {
        toast(r.message || '已开始', 'ok');
        pollJobs(true);
      });
    }).catch(function (e) { alert('预检失败：' + (e.message || e)); });
  }

  /* ======================================================================
     六、分账号审核台
     ====================================================================== */
  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts * 1000);
    var p2 = function (n) { return String(n).padStart(2, '0'); };
    return d.getFullYear() + '-' + p2(d.getMonth() + 1) + '-' + p2(d.getDate()) +
      ' ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
  }

  function loadReviews() {
    var grid = $('wbRvGrid');
    if (!grid) return;
    if (!WB.cur) { grid.innerHTML = ''; return; }
    api('/api/reviews?publish_id=' + encodeURIComponent(WB.cur)).then(function (d) {
      WB.rvItems = d.items || [];
      renderReviews();
    }).catch(function () {
      WB.rvItems = [];
      renderReviews();
    });
  }

  function renderReviews() {
    var grid = $('wbRvGrid');
    if (!grid) return;
    grid.innerHTML = '';
    var items = WB.rvItems || [];
    var empty = $('wbRvEmpty');
    if (empty) empty.classList.toggle('hidden', items.length > 0);
    var hint = $('wbRvHint');
    if (hint) {
      hint.textContent = items.length
        ? ('这个账号的产物只在这里（' + items.length + ' 条待处理）')
        : '这个账号的产物只在这里（豆包做完自动送过来）';
    }
    if (!items.length) { syncRvBar(); return; }
    items.forEach(function (it) { grid.appendChild(rvCard(it)); });
    syncRvBar();
  }

  var RV_STATUS = {
    success: '✅ 已发布', publishing: '⏳ 发布中', queued: '🕒 等定时',
    failed: '❌ 失败', stopped: '⏹ 已取消'
  };

  function rvCard(it) {
    var box = el('div', 'wb-rv-card' + (WB.rvSel.has(it.id) ? ' on' : ''));
    box.dataset.rid = it.id;

    var v = document.createElement('video');
    v.src = it.video_url + '?t=' + (it.created_at || Date.now());
    v.controls = true; v.preload = 'metadata';
    v.addEventListener('play', function () { WB.rvPlaying += 1; });
    v.addEventListener('pause', function () { WB.rvPlaying = Math.max(0, WB.rvPlaying - 1); });
    v.addEventListener('ended', function () { WB.rvPlaying = Math.max(0, WB.rvPlaying - 1); });
    box.appendChild(v);

    var pick = el('label', 'wb-rv-pick');
    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = WB.rvSel.has(it.id);
    cb.addEventListener('change', function () {
      if (cb.checked) WB.rvSel.add(it.id); else WB.rvSel.delete(it.id);
      box.classList.toggle('on', cb.checked);
      syncRvBar();
    });
    pick.appendChild(cb);
    pick.appendChild(el('span', '', '选择'));
    box.appendChild(pick);

    // 是哪条预设做的（工作台的追溯信息）
    var info = el('div', 'wb-rv-name');
    var bits = [];
    if (it.preset_name) bits.push('预设：' + it.preset_name);
    if (it.product_title) bits.push('商品：' + String(it.product_title).slice(0, 24));
    if (it.doubao_name) bits.push('豆包：' + it.doubao_name);
    info.textContent = bits.join(' ｜ ') || '（无预设信息）';
    box.appendChild(info);

    // 文案库 / 标签库：预设已选 → 只读展示（省掉审核台这一步）
    if (it.caption_lib || it.tag_lib) {
      var lib = el('div', 'wb-rv-name');
      lib.textContent = '文案库：' + (it.caption_lib || '—') +
        ' ｜ 标签库：' + (it.tag_lib || '—') + '（预设已选）';
      box.appendChild(lib);
    } else {
      // 老卡片 / 非工作台产物没有预设 → 照旧给一个「品类（文案+标签）」下拉
      box.appendChild(rvLibSelect(it));
    }

    // 发布记录
    var hist = el('div', 'wb-rv-hist');
    (it.publishes || []).forEach(function (e) {
      var line = el('div', 'wb-rv-hist-line');
      line.textContent = (e.publish_name || e.publish_id || '') + '：' +
        (RV_STATUS[e.status] || e.status || '') +
        (e.at ? ('  ' + fmtTime(e.at)) : '') +
        (e.error ? ('  ' + e.error) : '');
      hist.appendChild(line);
    });
    if (hist.childElementCount) box.appendChild(hist);

    // 定时 + 发布
    var row = el('div', 'wb-rv-row');
    var when = el('span', 'wb-rv-time');
    var hh = document.createElement('input');
    hh.placeholder = '时'; hh.maxLength = 2; hh.inputMode = 'numeric';
    var mm = document.createElement('input');
    mm.placeholder = '分'; mm.maxLength = 2; mm.inputMode = 'numeric';
    when.appendChild(hh);
    when.appendChild(document.createTextNode(':'));
    when.appendChild(mm);
    row.appendChild(when);
    row.appendChild(el('span', 'wb-muted', '不填=立即'));

    var go = el('button', 'btn btn-primary btn-sm', '发布');
    go.type = 'button';
    go.addEventListener('click', function () {
      var h = String(hh.value || '').trim();
      var m = String(mm.value || '').trim();
      if (h !== '') {
        var hv = parseInt(h, 10), mv = parseInt(m || '0', 10);
        if (!isFinite(hv) || hv < 0 || hv > 23) { toast('小时 0~23', 'err'); return; }
        if (!isFinite(mv) || mv < 0 || mv > 59) { toast('分钟 0~59', 'err'); return; }
      }
      publishOne(it, h === '' ? null : h, m === '' ? null : m, go);
    });
    row.appendChild(go);
    box.appendChild(row);

    var row2 = el('div', 'wb-rv-row');
    var del = el('button', 'btn btn-ghost btn-sm', '取消发布（删视频）');
    del.type = 'button';
    del.addEventListener('click', function () {
      if (!confirm('取消并删除这条视频？（正在发布的任务会一起停掉）')) return;
      post('/api/reviews/' + encodeURIComponent(it.id) + '/cancel', {})
        .then(function () { toast('已删除', 'ok'); loadReviews(); })
        .catch(function (e) { toast('删除失败：' + (e.message || e), 'err'); });
    });
    row2.appendChild(del);
    box.appendChild(row2);
    return box;
  }

  var RV_FAMILY = [
    { key: '衣服', kws: ['衣', '穿', '服装', '童装', '女装', '男装'] },
    { key: '食品', kws: ['食', '吃', '美食', '零食', '酒'] },
  ];
  function rvFamily(name) {
    for (var i = 0; i < RV_FAMILY.length; i++) {
      var f = RV_FAMILY[i];
      for (var j = 0; j < f.kws.length; j++) {
        if (String(name || '').indexOf(f.kws[j]) >= 0) return f.key;
      }
    }
    return String(name || '').replace(/(文案|标签|库)/g, '');
  }
  function rvTagFor(capName) {
    var fam = rvFamily(capName);
    for (var i = 0; i < (WB.tags || []).length; i++) {
      if (rvFamily(WB.tags[i]) === fam) return WB.tags[i];
    }
    return (WB.tags || [])[0] || '';
  }

  /** 老审核台的那套「品类 = 文案库 + 标签库」下拉（没有预设信息时用） */
  function rvLibSelect(it) {
    var sel = document.createElement('select');
    sel.className = 'pc-sel';
    sel.style.width = '100%';
    sel.title = '选一个品类：自动套用对应的文案库 + 标签库';
    var o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = '（品类：文案+标签）';
    sel.appendChild(o0);
    (WB.captions || []).forEach(function (n) {
      var o = document.createElement('option');
      o.value = n;
      o.textContent = n + ' + ' + (rvTagFor(n) || '无标签库');
      if (it.caption_lib === n) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener('change', function () {
      var v = String(sel.value || '');
      var tl = v ? rvTagFor(v) : '';
      it.caption_lib = v;
      it.tag_lib = tl;
      post('/api/reviews/' + encodeURIComponent(it.id) + '/fields', {
        publish_id: it.publish_id || WB.cur,
        caption_lib: v,
        tag_lib: tl
      }).then(function () {
        toast(v ? ('已选：' + v + ' + ' + tl) : '已清空品类', 'ok');
      }).catch(function (e) {
        toast('保存失败：' + (e.message || e), 'err');
      });
    });
    return sel;
  }

  function publishOne(it, hour, minute, btn) {
    var body = {
      publish_id: it.publish_id || WB.cur,
      hour: hour, minute: minute,
      caption_lib: it.caption_lib || '',
      tag_lib: it.tag_lib || '',
      delete_after: !!($('wbRvDeleteAfter') || {}).checked,
    };
    if (!body.publish_id) { toast('这条没有发布号', 'err'); return Promise.resolve(); }
    if (btn) { btn.disabled = true; btn.textContent = '提交…'; }
    return post('/api/reviews/' + encodeURIComponent(it.id) + '/publish', body)
      .then(function () {
        toast(hour === null ? '已开始发布' : ('已安排 ' + hour + ':' + (minute || '00')), 'ok');
        setTimeout(loadReviews, 800);
      })
      .catch(function (e) { toast('发布失败：' + (e.message || e), 'err'); })
      .finally(function () {
        if (btn) { btn.disabled = false; btn.textContent = '发布'; }
      });
  }

  function syncRvBar() {
    var bar = $('wbRvBar');
    var n = WB.rvSel.size;
    if (bar) bar.classList.toggle('hidden', n === 0);
    var elN = $('wbRvN');
    if (elN) elN.textContent = String(n);
  }

  function rvName(it) {
    if (!it) return '（未知）';
    if (it.preset_name && it.product_title) {
      return it.preset_name + ' · ' + String(it.product_title).slice(0, 18);
    }
    if (it.preset_name) return it.preset_name;
    if (it.product_title) return String(it.product_title).slice(0, 24);
    return it.publish_name || it.id;
  }

  function showBatchResult(title, results) {
    var list = $('wbBatchList');
    if (list) list.innerHTML = '';
    var ok = 0, bad = 0;
    (results || []).forEach(function (r) {
      if (r.ok) ok += 1; else bad += 1;
      var line = el('div', 'wb-batch-item ' + (r.ok ? 'ok' : 'bad'));
      line.textContent = (r.ok ? '✅ ' : '❌ ') + r.name +
        (r.ok ? (' · ' + (r.note || '已提交')) : (' · ' + (r.error || '失败')));
      if (list) list.appendChild(line);
    });
    var t = $('wbBatchTitle');
    if (t) t.textContent = title + '：成功 ' + ok + ' 个，失败 ' + bad + ' 个';
    $('wbBatchModal').classList.remove('hidden');
  }

  function publishSelected() {
    var ids = Array.from(WB.rvSel);
    if (!ids.length) return;
    if (!confirm('发布勾选的 ' + ids.length + ' 条？\n（每条用它自己卡片上填的定时；没填=立即）')) return;
    var results = [];
    var i = 0;
    function next() {
      if (i >= ids.length) {
        WB.rvSel.clear(); syncRvBar(); loadReviews();
        showBatchResult('批量发布', results);
        return;
      }
      var id = ids[i++];
      var node = document.querySelector('.wb-rv-card[data-rid="' + id + '"]');
      var it = null;
      WB.rvItems.forEach(function (x) { if (x.id === id) it = x; });
      if (!it) {
        results.push({ ok: false, name: id, error: '审核台里找不到这条了' });
        setTimeout(next, 120);
        return;
      }
      var ins = node ? node.querySelectorAll('.wb-rv-time input') : [];
      var h = ins && ins[0] ? String(ins[0].value || '').trim() : '';
      var m = ins && ins[1] ? String(ins[1].value || '').trim() : '';
      var name = rvName(it);
      if (h !== '') {
        var hv = parseInt(h, 10), mv = parseInt(m || '0', 10);
        if (!isFinite(hv) || hv < 0 || hv > 23 || !isFinite(mv) || mv < 0 || mv > 59) {
          results.push({ ok: false, name: name, error: '定时填得不对（时 0~23 / 分 0~59）' });
          setTimeout(next, 120);
          return;
        }
      }
      post('/api/reviews/' + encodeURIComponent(id) + '/publish', {
        publish_id: it.publish_id || WB.cur,
        hour: h === '' ? null : h,
        minute: m === '' ? null : m,
        caption_lib: it.caption_lib || '',
        tag_lib: it.tag_lib || '',
        delete_after: !!($('wbRvDeleteAfter') || {}).checked,
      }).then(function () {
        results.push({
          ok: true, name: name,
          note: h === '' ? '已提交（立即发布）'
                         : ('已提交（定时 ' + h + ':' + (m || '00') + '）'),
        });
      }).catch(function (e) {
        results.push({ ok: false, name: name, error: (e.message || String(e)) });
      }).finally(function () {
        setTimeout(next, 350);
      });
    }
    next();
  }

  function deleteSelected() {
    var ids = Array.from(WB.rvSel);
    if (!ids.length) return;
    if (!confirm('删除勾选的 ' + ids.length + ' 条视频？（连同记录一起删，不可恢复）')) return;
    var results = [];
    var i = 0;
    function next() {
      if (i >= ids.length) {
        WB.rvSel.clear(); syncRvBar(); loadReviews();
        showBatchResult('批量删除', results);
        return;
      }
      var id = ids[i++];
      var it = null;
      WB.rvItems.forEach(function (x) { if (x.id === id) it = x; });
      post('/api/reviews/' + encodeURIComponent(id) + '/cancel', {})
        .then(function () {
          results.push({ ok: true, name: rvName(it), note: '已删除' });
        })
        .catch(function (e) {
          results.push({ ok: false, name: rvName(it), error: (e.message || String(e)) });
        })
        .finally(function () {
          setTimeout(next, 120);
        });
    }
    next();
  }

  /* ======================================================================
     七、上传（预设里的脸图 / 背景图 / 模板）
     ====================================================================== */
  function pickFile(accept, cb) {
    var f = document.createElement('input');
    f.type = 'file';
    f.accept = accept || '';
    f.style.display = 'none';
    document.body.appendChild(f);
    f.addEventListener('change', function () {
      var file = f.files && f.files[0];
      if (!file) { f.remove(); return; }
      var fd = new FormData();
      fd.append('file', file);
      fetch('/api/upload', { method: 'POST', body: fd })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          var one = (d.files && d.files[0]) || d;
          cb(one, file);
        })
        .catch(function () { toast('上传失败', 'err'); })
        .finally(function () { f.remove(); });
    });
    f.click();
  }

  /* ======================================================================
     八、事件绑定
     ====================================================================== */
  function bind() {
    if (WB._bound) return;
    WB._bound = true;

    var all = $('wbAccAll');
    if (all) all.addEventListener('change', function () {
      WB.checkedAcc = new Set();
      if (all.checked) WB.accounts.forEach(function (a) { WB.checkedAcc.add(a.id); });
      document.querySelectorAll('.wb-acc-cb').forEach(function (cb) {
        cb.checked = all.checked;
      });
      syncAccAll();
      syncStart();
    });
    var rf = $('wbAccRefresh');
    if (rf) rf.addEventListener('click', function () { loadState(true); });

    var st = $('wbStart');
    if (st) st.addEventListener('click', startWork);

    var tabs = $('wbPickTabs');
    if (tabs) tabs.addEventListener('click', function (ev) {
      var b = ev.target.closest('.wb-tab');
      if (!b) return;
      setPickMode(b.dataset.mode || 'api');
    });

    var pg = $('wbPickGo'); if (pg) pg.addEventListener('click', startPickApi);
    var cg = $('wbCartGo'); if (cg) cg.addEventListener('click', startPickCart);
    var pr = $('wbProbe'); if (pr) pr.addEventListener('click', probeApi);
    var clr = $('wbPickClear');
    if (clr) clr.addEventListener('click', function () {
      $('wbPriceMin').value = '';
      $('wbPriceMax').value = '';
      $('wbSalesMin').value = '';
      toast('已清空价格/月销条件', 'ok');
    });

    var pa = $('wbProdAll');
    if (pa) pa.addEventListener('change', function () { toggleAllProd(pa.checked); });
    var pi = $('wbProdInvert');
    if (pi) pi.addEventListener('click', function () {
      var old = new Set(WB.checkedKeys);
      WB.checkedKeys = new Set();
      WB.items.forEach(function (it) {
        var k = it.key || it.product_id || '';
        if (!old.has(k)) WB.checkedKeys.add(k);
      });
      renderProducts(WB.items);
      saveChecked();
    });
    var sa = $('wbScopeAcc');
    if (sa) sa.addEventListener('change', function () {
      post('/api/workbench/settings', {
        selection_scope: sa.checked ? 'account' : 'global'
      }).then(function (d) {
        WB.settings = d.settings || WB.settings;
        toast(sa.checked ? '已切换：每个账号各一份勾选' : '已切换：全局一份勾选', 'ok');
        if (WB.pool) loadPool(WB.pool.id);
      }).catch(function (e) { toast('切换失败：' + (e.message || e), 'err'); });
    });
    var prn = $('wbPoolRename');
    if (prn) prn.addEventListener('click', function () {
      if (!WB.pool || !WB.pool.id) { toast('先选一个池子', 'err'); return; }
      var t = prompt('给这个池子起个名字（比如：女装-30~80元）', WB.pool.title || '');
      if (t === null) return;
      post('/api/workbench/pool/rename', { id: WB.pool.id, title: String(t) })
        .then(function () {
          WB.pool.title = String(t);
          return loadState(true);
        })
        .then(function () { if (WB.pool) renderPools(WB.pool.id); })
        .catch(function (e) { toast('改名失败：' + (e.message || e), 'err'); });
    });
    var prf = $('wbPoolRefresh');
    if (prf) prf.addEventListener('click', function () {
      prf.disabled = true;
      loadState(true).then(function () {
        var id = WB.poolByMode[WB.pickMode] || firstPoolOfMode(WB.pickMode);
        if (id) { WB.poolByMode[WB.pickMode] = id; switchPool(id); }
        else { WB.pool = null; WB.items = []; renderPools(''); renderProducts([]); }
        toast('池子已刷新', 'ok');
      }).catch(function (e) {
        toast('刷新失败：' + (e.message || e), 'err');
      }).finally(function () { prf.disabled = false; });
    });

    var pn = $('wbPresetNew'); if (pn) pn.addEventListener('click', function () { openPreset(null); });
    var pf = $('wbPresetRef'); if (pf) pf.addEventListener('click', openRefModal);

    var sm = $('wbSettings'); if (sm) sm.addEventListener('click', openSettings);
    var lb = $('wbLogBtn');
    if (lb) lb.addEventListener('click', function () { toggleLogs(); });
    var lc = $('wbLogClose');
    if (lc) lc.addEventListener('click', function () { toggleLogs(false); });
    var lr = $('wbLogRefresh');
    if (lr) lr.addEventListener('click', function () {
      pollJobs(true);
      refreshFocusLog(true);
      toast('日志已刷新', 'ok');
    });
    var sx = $('wbSetX'); if (sx) sx.addEventListener('click', function () { $('wbSetModal').classList.add('hidden'); });
    var sc = $('wbSetCancel'); if (sc) sc.addEventListener('click', function () { $('wbSetModal').classList.add('hidden'); });
    var ss = $('wbSetSave'); if (ss) ss.addEventListener('click', saveSettings);

    var px = $('wbPresetX'); if (px) px.addEventListener('click', closePreset);
    var pc = $('wbPresetCancel'); if (pc) pc.addEventListener('click', closePreset);
    var ps = $('wbPresetSave'); if (ps) ps.addEventListener('click', savePreset);
    var pd = $('wbPresetDel'); if (pd) pd.addEventListener('click', deletePreset);
    var tp = $('wbPTargetPick');
    if (tp) tp.addEventListener('change', function () {
      if (tp.value) $('wbPTarget').value = tp.value;
    });
    var optCb = $('wbPOpt');
    if (optCb) optCb.addEventListener('change', syncPresetOptFields);
    var durCb = $('wbPUseDur');
    if (durCb) durCb.addEventListener('change', syncPresetOptFields);

    var rx = $('wbRefX'); if (rx) rx.addEventListener('click', function () { $('wbRefModal').classList.add('hidden'); });
    var rc = $('wbRefCancel'); if (rc) rc.addEventListener('click', function () { $('wbRefModal').classList.add('hidden'); });
    var rs = $('wbRefSave'); if (rs) rs.addEventListener('click', saveRefs);

    // 预检弹窗
    var pfx = $('wbPfX'); if (pfx) pfx.addEventListener('click', closePreflight);
    var pfc = $('wbPfCancel'); if (pfc) pfc.addEventListener('click', closePreflight);
    var pfg = $('wbPfGo'); if (pfg) pfg.addEventListener('click', goPreflight);
    // 批量结果弹窗
    var bmx = $('wbBatchX');
    if (bmx) bmx.addEventListener('click', function () { $('wbBatchModal').classList.add('hidden'); });
    var bmo = $('wbBatchOk');
    if (bmo) bmo.addEventListener('click', function () { $('wbBatchModal').classList.add('hidden'); });

    // 上传按钮
    var fb = $('wbPFace');
    if (fb) fb.addEventListener('click', function () {
      pickFile('image/*', function (one, file) {
        WB.uploads.face_image = one.path || '';
        WB.uploads.face_name = one.original_name || file.name || '已选';
        syncUploadTip();
      });
    });
    var bb = $('wbPBg');
    if (bb) bb.addEventListener('click', function () {
      pickFile('image/*', function (one, file) {
        WB.uploads.bg_image = one.path || '';
        WB.uploads.bg_name = one.original_name || file.name || '已选';
        syncUploadTip();
      });
    });
    var tb = $('wbPTpl');
    if (tb) tb.addEventListener('click', function () {
      pickFile('video/*', function (one, file) {
        WB.uploads.template_video = one.path || '';
        WB.uploads.template_name = one.original_name || file.name || '已选模板';
        syncUploadTip();
      });
    });
    var tc = $('wbPTplClear');
    if (tc) tc.addEventListener('click', function () {
      WB.uploads.template_video = '';
      WB.uploads.template_name = '';
      syncUploadTip();
    });

    // 审核台
    var rr = $('wbRvRefresh'); if (rr) rr.addEventListener('click', loadReviews);
    var rp = $('wbRvPublishSel'); if (rp) rp.addEventListener('click', publishSelected);
    var rd = $('wbRvDeleteSel'); if (rd) rd.addEventListener('click', deleteSelected);
    var rc2 = $('wbRvClearSel');
    if (rc2) rc2.addEventListener('click', function () {
      WB.rvSel.clear();
      document.querySelectorAll('.wb-rv-card').forEach(function (c) {
        c.classList.remove('on');
        var cb = c.querySelector('.wb-rv-pick input');
        if (cb) cb.checked = false;
      });
      syncRvBar();
    });

    // 弹窗点外面关闭
    ['wbPresetModal', 'wbRefModal', 'wbSetModal',
     'wbPreflightModal', 'wbBatchModal'].forEach(function (id) {
      var m = $(id);
      if (!m) return;
      m.addEventListener('click', function (ev) {
        if (ev.target === m) m.classList.add('hidden');
      });
    });
  }

  /* ======================================================================
     九、和主程序对接
     ====================================================================== */
  function ensureHost() {
    /* 很重要：选品车那段原始 HTML 多了一个 </div>，浏览器解析时会把
       main/.app 提前闭合，于是「审核台」「工作台」这些后面的 section
       落在 body 上（不在 .views 里），布局会跑到页面最底下。
       审核台是靠 review.js 的 hostFor() 搬回去的；工作台这里照做。 */
    var v = $('viewWorkbench');
    var views = document.querySelector('.views');
    if (v && views && v.parentElement !== views) {
      try { views.appendChild(v); } catch (e) {}
    }
  }

  function hookView() {
    var view = $('viewWorkbench');
    if (!view) return;
    var orig = window.switchView;
    window.switchView = function (name) {
      if (typeof orig === 'function') orig.apply(this, arguments);
      if (name === 'workbench') {
        ensureHost();
        document.querySelectorAll('.view').forEach(function (v) {
          if (v.id === 'viewWorkbench') {
            v.removeAttribute('hidden');
            v.classList.add('is-active');
          } else {
            v.classList.remove('is-active');
            v.setAttribute('hidden', '');
          }
        });
        bind();
        if (!WB.ready) loadState();
        else { loadReviews(); pollJobs(true); }
        startTimers();
      } else {
        view.classList.remove('is-active');
        view.setAttribute('hidden', '');
        stopTimers();
      }
    };
    document.querySelectorAll('.nav-btn[data-view="workbench"]').forEach(function (b) {
      b.addEventListener('click', function () {
        // 双保险：有的页面会自己接管 switchView
        setTimeout(function () {
          if (view.classList.contains('is-active')) bind();
        }, 30);
      });
    });
  }

  function startTimers() {
    stopTimers();
    WB.timers.rv = setInterval(function () {
      var v = $('viewWorkbench');
      if (!v || !v.classList.contains('is-active')) return;
      if (WB.rvPlaying > 0) return;   // 有视频在播就不刷新
      loadReviews();
    }, 5000);
    WB.timers.job = setInterval(function () { pollJobs(false); }, 2500);
  }
  function stopTimers() {
    Object.keys(WB.timers).forEach(function (k) {
      if (WB.timers[k]) clearInterval(WB.timers[k]);
      WB.timers[k] = null;
    });
  }

  // 首次进入（用户直接点导航）时会走 window.switchView，已经包好了
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      bind();
      hookView();
    });
  } else {
    bind();
    hookView();
  }

  window.WORKBENCH = { load: loadState, state: WB };
})();
