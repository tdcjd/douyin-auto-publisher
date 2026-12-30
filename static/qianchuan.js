/* 千川投放（独立功能）—— 三个页签：投放任务 / 素材与商品 / 账号与授权 */
(function () {
  'use strict';

  const Q = {
    tab: 'tasks',
    accounts: [],
    tasks: [],
    media: [],
    defaults: { roi: 99, budget: 300, max_products: 30 },
  };

  function el(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  async function api(path, opts) {
    const r = await fetch(path, Object.assign(
      { headers: { 'Content-Type': 'application/json' } }, opts || {}));
    const d = await r.json().catch(() => ({}));
    if (!r.ok && d && !d.ok) throw new Error(d.error || d.message || ('HTTP ' + r.status));
    return d;
  }
  function toast(msg, kind) {
    if (typeof window.toast === 'function') { window.toast(msg, kind); return; }
    console.log(msg);
  }

  const STATUS = {
    queued: ['排队中', '#f0a020'],
    running: ['投放中', '#3b82f6'],
    success: ['成功', 'var(--ok-ink, #22c55e)'],
    failed: ['失败', 'var(--danger-ink, #ef4444)'],
    stopped: ['已停止', '#9ca3af'],
  };

  function renderTabs() {
    document.querySelectorAll('#qcTabs .qc-tab').forEach(function (b) {
      b.classList.toggle('on', b.dataset.tab === Q.tab);
    });
    ['tasks', 'media', 'accounts'].forEach(function (t) {
      const box = el('qcTab_' + t);
      if (box) box.style.display = (Q.tab === t) ? '' : 'none';
    });
  }

  function accOptions(cur) {
    if (!Q.accounts.length) {
      return '<option value="">（账号库里还没有千川号）</option>';
    }
    return Q.accounts.map(function (a) {
      const sel = (a.id === cur) ? ' selected' : '';
      const bad = (a.status_text || '').indexOf('重新登录') >= 0;
      return '<option value="' + esc(a.id) + '"' + sel + '>' +
        esc(a.name + (bad ? '（需重新登录）' : '')) + '</option>';
    }).join('');
  }

  function renderTasks() {
    const box = el('qcTasks');
    if (!box) return;
    if (!Q.tasks.length) {
      box.innerHTML = '<div class="qc-empty">还没有投放任务 —— 上面填好参数点「🚀 提交投放任务」</div>';
      return;
    }
    box.innerHTML = Q.tasks.slice(0, 8).map(function (t) {
      const st = STATUS[t.status] || ['未知', '#888'];
      const found = Q.accounts.filter(function (a) { return a.id === t.account_id; })[0] || {};
      const rep = t.report || {};
      const repText = (rep.cost || rep.roi || rep.gmv)
        ? ('消耗 ' + (rep.cost || '-') + ' ｜ ROI ' + (rep.roi || '-') +
           ' ｜ 成交 ' + (rep.gmv || '-'))
        : '';
      const running = (t.status === 'running' || t.status === 'queued');
      return '<div class="qc-task">' +
        '<div class="qc-task-top">' +
          '<span class="qc-status" style="color:' + st[1] + '">● ' + st[0] + '</span>' +
          '<span class="qc-task-title">' +
            esc(t.plan_name || t.product_title || '(读取中…)') + '</span>' +
          '<span class="qc-task-meta">' + esc(found.name || t.account_id) +
            ' · ' + esc(t.created_at) +
            ' · ROI ' + (t.roi || Q.defaults.roi) +
            ' · 预算 ' + (t.budget || Q.defaults.budget) + ' 元</span>' +
          '<span class="qc-task-btns">' +
            (running
              ? '<button class="btn btn-ghost btn-sm" data-qc-stop="' + esc(t.id) + '">停止</button>'
              : '<button class="btn btn-ghost btn-sm" data-qc-retry="' + esc(t.id) + '">再投一次</button>') +
            '<button class="btn btn-ghost btn-sm" data-qc-log="' + esc(t.id) + '">日志</button>' +
            (running ? '' : '<button class="btn btn-ghost btn-sm" data-qc-del="' + esc(t.id) + '">删除</button>') +
          '</span>' +
        '</div>' +
          '<details class="qc-task-detail">' +
            '<summary>详情' + (t.message ? ('：' + esc(t.message).slice(0, 40)) : '') + '</summary>' +
            (t.message ? '<div class="qc-task-msg">' + esc(t.message) + '</div>' : '') +
            (repText ? '<div class="qc-task-rep">' + esc(repText) + '</div>' : '') +
            '<pre class="qc-task-log">' + esc((t.log || []).join('\n')) + '</pre>' +
          '</details>' +
      '</div>';
    }).join('');

    box.querySelectorAll('[data-qc-stop]').forEach(function (b) {
      b.onclick = function () {
        api('/api/qianchuan/task/' + b.dataset.qcStop + '/stop', { method: 'POST' })
          .then(function () { toast('已请求停止', 'ok'); load(); })
          .catch(function (e) { toast(e.message, 'err'); });
      };
    });
    box.querySelectorAll('[data-qc-retry]').forEach(function (b) {
      b.onclick = function () {
        api('/api/qianchuan/task/' + b.dataset.qcRetry + '/retry', { method: 'POST' })
          .then(function () { toast('已重新排队', 'ok'); load(); })
          .catch(function (e) { toast(e.message, 'err'); });
      };
    });
    box.querySelectorAll('[data-qc-del]').forEach(function (b) {
      b.onclick = function () {
        if (!confirm('删除这条投放记录？')) return;
        api('/api/qianchuan/task/' + b.dataset.qcDel + '/delete', { method: 'POST' })
          .then(function (r) { toast((r && r.message) || '已删除', 'ok'); load(); })
          .catch(function (e) { toast(e.message, 'err'); });
      };
    });
    box.querySelectorAll('[data-qc-log]').forEach(function (b) {
      b.onclick = function () {
        const pre = el('qcLog_' + b.dataset.qcLog);
        if (pre) pre.style.display = (pre.style.display === 'none') ? '' : 'none';
      };
    });
  }


  function accSubText(a) {
    const bits = [];
    if (a.status_text) bits.push(a.status_text);
    if (a.today_count != null) bits.push('今日 ' + a.today_count + ' 条');
    else if (a.publish_today != null) bits.push('今日 ' + a.publish_today + ' 条');
    if (a.advertiser_id) bits.push('ID ' + a.advertiser_id);
    return bits.join(' · ') || '千川号';
  }

  function renderAccCards() {
    const box = el('qcAccCards');
    if (!box) return;
    const cur = el('qcAccount') ? el('qcAccount').value : '';
    if (!Q.accounts.length) {
      box.innerHTML = '<div class="qc-empty">账号库里还没有千川号 —— 去「控制台 → 添加千川号」扫码登录</div>';
      return;
    }
    box.innerHTML = Q.accounts.map(function (a) {
      const on = (a.id === cur) ? ' on' : '';
      const av = a.avatar_url
        ? '<img src="' + esc(a.avatar_url) + '" onerror="this.remove()">'
        : '<span>' + esc((a.name || '@').slice(0, 1)) + '</span>';
      return '<div class="qc-acc-card' + on + '" data-acc="' + esc(a.id) + '">' +
        '<div class="qc-acc-av">' + av + '</div>' +
        '<div class="qc-acc-meta">' +
          '<div class="qc-acc-name">' + esc(a.name || a.id) + '</div>' +
          '<div class="qc-acc-sub">' + esc(accSubText(a)) + '</div>' +
          '<div class="qc-acc-btns">' +
            '<button class="btn btn-ghost btn-sm" data-qc-set="' + esc(a.id) + '">⚙ 设置</button>' +
            '<button class="btn btn-primary btn-sm" data-qc-go="' + esc(a.id) + '">▶ 投放</button>' +
            '<button class="btn btn-ghost btn-sm" data-qc-log2="' + esc(a.id) + '">📄 日志</button>' +
            '<button class="btn btn-danger btn-sm" data-qc-del2="' + esc(a.id) + '">🗑</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    }).join('');

    box.querySelectorAll('[data-qc-set]').forEach(function (b) {
      b.onclick = function (ev) {
        ev.stopPropagation();
        const sel = el('qcAccount');
        if (sel) { sel.value = b.dataset.qcSet; }
        renderAccCards();
        const f = document.querySelector('.qc-form-clean');
        if (f) f.scrollIntoView({block: 'center'});
        toast('已选这个千川号，下面改 ROI / 预算 再点「提交投放」', 'ok');
      };
    });
    box.querySelectorAll('[data-qc-go]').forEach(function (b) {
      b.onclick = function (ev) {
        ev.stopPropagation();
        const sel = el('qcAccount');
        if (sel) { sel.value = b.dataset.qcGo; }
        const btn = el('qcSubmit');
        if (btn) btn.click();
      };
    });
    box.querySelectorAll('[data-qc-log2]').forEach(function (b) {
      b.onclick = function (ev) {
        ev.stopPropagation();
        const j = (Q.tasks || []).find(function (t) { return t.account_id === b.dataset.qcLog2; });
        if (!j) { toast('这个号还没有投放记录', 'err'); return; }
        toast((j.message || '') + '（完整日志在控制台）', 'ok');
      };
    });
    box.querySelectorAll('[data-qc-del2]').forEach(function (b) {
      b.onclick = async function (ev) {
        ev.stopPropagation();
        const a = Q.accounts.find(function (x) { return x.id === b.dataset.qcDel2; });
        if (!confirm('删除千川号「' + ((a && a.name) || b.dataset.qcDel2) + '」？会删掉登录态')) return;
        try {
          const r = await fetch('/api/accounts/' + encodeURIComponent(b.dataset.qcDel2),
                                {method: 'DELETE'}).then(function (x) { return x.json(); });
          if (!r || r.ok === false) throw new Error((r && r.error) || '删除失败');
          toast('已删除', 'ok');
          load();
        } catch (e) { toast('删除失败：' + (e.message || e), 'err'); }
      };
    });
  }

  function renderForm() {
    const sel = el('qcAccount');
    if (sel) {
      const keep = sel.value;
      sel.innerHTML = accOptions(keep);
    }
    if (el('qcRoi') && !el('qcRoi').value) {
      el('qcRoi').placeholder = String(Q.defaults.roi || 99);
    }
    if (el('qcBudget') && !el('qcBudget').value) {
      el('qcBudget').placeholder = String(Q.defaults.budget || 300);
    }
    renderAccCards();
  }

  function renderMedia() {
    const box = el('qcMedia');
    if (!box) return;
    if (!Q.media.length) {
      box.innerHTML = '<div class="qc-empty">素材库里还没有视频（data/uploads）</div>';
      return;
    }
    box.innerHTML = Q.media.map(function (m) {
      return '<div class="qc-media-item"><div class="qc-media-name">' + esc(m.name) +
        '</div><div class="qc-media-meta">' + m.size_mb + ' MB · ' + esc(m.mtime) +
        '</div></div>';
    }).join('');
  }

  function renderAccounts() {
    const box = el('qcAccounts');
    if (!box) return;
    if (!Q.accounts.length) {
      box.innerHTML = '<div class="qc-empty">还没有千川号 —— 到「账号」页给任意账号点「＋千川」扫码登录</div>';
      return;
    }
    box.innerHTML = Q.accounts.map(function (a) {
      const bad = (a.status_text || '').indexOf('重新登录') >= 0;
      return '<div class="qc-acc"><div class="qc-acc-name">' + esc(a.name) +
        '</div><div class="qc-acc-meta" style="color:' +
        (bad ? 'var(--danger-ink, #ef4444)' : 'var(--ok-ink, #22c55e)') + '">' +
        (bad ? '需重新登录' : '已登录') + '</div></div>';
    }).join('');
  }

  function renderAll() {
    renderTabs();
    renderForm();
    renderTasks();
    renderMedia();
    renderAccounts();
    if (el('qcAccCount')) el('qcAccCount').textContent = Q.accounts.length;
  }

  let loading = false;
  async function load() {
    if (loading) return;
    loading = true;
    try {
      const d = await api('/api/qianchuan');
      Q.accounts = d.accounts || [];
      Q.tasks = d.tasks || [];
      Q.defaults = d.defaults || Q.defaults;
      renderAll();
    } catch (e) {
      const box = el('qcTasks');
      if (box) box.innerHTML = '<div class="qc-empty">加载失败：' + esc(e.message) + '</div>';
    } finally {
      loading = false;
    }
    try {
      const m = await api('/api/qianchuan/media');
      Q.media = m.media || [];
      renderMedia();
    } catch (e) { /* 忽略 */ }
  }

  async function submit() {
    const acc = el('qcAccount') ? el('qcAccount').value : '';
    if (!acc) { toast('请先选一个千川号', 'err'); return; }
    const roi = parseFloat((el('qcRoi') || {}).value || '0') || 0;
    const budget = parseFloat((el('qcBudget') || {}).value || '0') || 0;
    try {
      const r = await api('/api/qianchuan/task', {
        method: 'POST',
        body: JSON.stringify({ account_id: acc, roi: roi, budget: budget,
          dry_run: !!(el('qcDryRun') || {}).checked }),
      });
      toast((r && r.message) || '已提交', 'ok');
      if (el('qcRoi')) el('qcRoi').value = '';
      if (el('qcBudget')) el('qcBudget').value = '';
      load();
    } catch (e) {
      toast('提交失败：' + e.message, 'err');
    }
  }

  async function pollRec() {
    try {
      const d = await api('/api/qianchuan/record/status');
      const box = el('qcRecordStatus');
      if (box) {
        box.textContent = (d.active ? '● 录制中' : '空闲') +
          ' · 本次 ' + (d.count || 0) + ' 步 · 已保存 ' + (d.saved || 0) + ' 步';
      }
      if (d.active) setTimeout(pollRec, 2000);
    } catch (e) { /* 忽略 */ }
  }

  function bind() {
    document.querySelectorAll('#qcTabs .qc-tab').forEach(function (b) {
      b.onclick = function () { Q.tab = b.dataset.tab; renderTabs(); };
    });
    if (el('qcSubmit')) el('qcSubmit').onclick = submit;
    if (el('qcRefresh')) el('qcRefresh').onclick = load;
    const clr = el('qcClear');
    if (clr) clr.onclick = async function () {
      if (!confirm('清空所有已结束的投放记录？')) return;
      try {
        const r = await api('/api/qianchuan/tasks/clear', { method: 'POST' });
        toast((r && r.message) || '已清空', 'ok');
        load();
      } catch (e) { toast('清空失败：' + e.message, 'err'); }
    };

    // ── 点击录制 ──
    const recBtn = el('qcRecordBtn');
    if (recBtn) recBtn.onclick = async function () {
      const acc = el('qcAccount') ? el('qcAccount').value : '';
      if (!acc) { toast('请先选一个千川号', 'err'); return; }
      try {
        const r = await api('/api/qianchuan/record/start', {
          method: 'POST', body: JSON.stringify({ account_id: acc }) });
        toast((r && r.message) || '开始录制', 'ok');
        pollRec();
      } catch (e) { toast('开始录制失败：' + e.message, 'err'); }
    };
    const recStop = el('qcRecordStop');
    if (recStop) recStop.onclick = async function () {
      try {
        const r = await api('/api/qianchuan/record/stop', { method: 'POST' });
        toast((r && r.message) || '已保存', 'ok');
        pollRec();
      } catch (e) { toast('保存失败：' + e.message, 'err'); }
    };
    const repBtn = el('qcReplayBtn');
    if (repBtn) repBtn.onclick = async function () {
      const acc = el('qcAccount') ? el('qcAccount').value : '';
      if (!acc) { toast('请先选一个千川号', 'err'); return; }
      try {
        const r = await api('/api/qianchuan/replay', {
          method: 'POST', body: JSON.stringify({ account_id: acc }) });
        toast((r && r.message) || '开始回放', 'ok');
      } catch (e) { toast('回放失败：' + e.message, 'err'); }
    };
  }

  /** ★ 接管视图切换：app.js 的 switchView 只认原来那 4 个视图
   *  两个保险：① 包一层 window.switchView ② 直接给导航按钮绑点击
   *  （app.js 里点导航调的是文件内的 switchView，包 window 不一定生效） */
  function hookView() {
    const view = el('viewQianchuan');
    if (!view) return;
    const orig = window.switchView;
    window.switchView = function (name) {
      if (typeof orig === 'function') orig.apply(this, arguments);
      view.classList.toggle('is-active', name === 'qianchuan');
      if (name === 'qianchuan') load();
    };
    document.querySelectorAll('.nav-btn[data-view="qianchuan"]').forEach(function (b) {
      b.addEventListener('click', function () {
        document.querySelectorAll('.view').forEach(function (v) {
          v.classList.toggle('is-active', v.id === 'viewQianchuan');
        });
        load();
      });
    });
  }

  window.QC = { load: load, Q: Q };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { bind(); hookView(); });
  } else {
    bind();
    hookView();
  }

  // 页面上有千川视图在显示时，5 秒刷一次
  setInterval(function () {
    const v = el('viewQianchuan');
    if (v && v.classList.contains('is-active')) load();
  }, 5000);
})();
