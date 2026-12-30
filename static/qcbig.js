/* ==========================================================================
   大千川号（新功能，2026-10-27）
   · 左栏两个列表：小千川号 / 大千川号（登录入口也在这里）
   · 点大千川号 → 进入大千川操作页：选大千川号 → 管理/排序小千川号 →
     填抖音号ID+达人合作码添加 → 开始投放（按顺序，每次只投一个）
   ========================================================================== */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const P = { acc: [], big: [], smallOf: {}, curBig: '', sel: null, max: 30 };

  function api(url, opt) {
    return fetch(url, Object.assign({ headers: { 'Content-Type': 'application/json' } },
      opt || {})).then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.ok === false) {
        throw new Error((d && (d.error || d.message)) || ('HTTP ' + r.status));
      }
      return d;
    });
  }
  function toast(msg, kind) {
    if (typeof window.toast === 'function') window.toast(msg, kind || 'ok');
    else console.log('[qcbig]', msg);
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  const avatarOf = (a) => (a && (a.avatar || a.avatar_url || a.avatar_path)) || '';
  function avatarHtml(a) {
    const u = avatarOf(a);
    return u ? '<img src="' + esc(u) + '" alt="">' : '<img alt="">';
  }

  /* ---------------- 数据 ---------------- */
  async function load() {
    try {
      const [qc, big] = await Promise.all([
        api('/api/qianchuan'),
        api('/api/qianchuan/big'),
      ]);
      P.acc = (qc.accounts || qc.qc_accounts || []);
      P.big = big.accounts || [];
      P.smallOf = big.small_of || {};
      P.max = big.max || 30;
      if ($('qcSmallCount')) $('qcSmallCount').textContent = P.acc.length;
      if ($('qcBigCount')) $('qcBigCount').textContent = P.big.length;
      renderBigSelect();
      renderBigSmall();
    } catch (e) {
      console.warn('[qcbig] 加载失败', e.message);
    }
  }

  /* ---------------- 面板切换（两个按钮） ---------------- */
  function showPane(which) {
    const small = $('qcPaneSmall');
    const big = $('qcPaneBig');
    const bS = $('qcModeSmall');
    const bB = $('qcModeBig');
    const isBig = which === 'big';
    // ★ 2026-11-01 用户要求：不分大小千川号，两页内容都常显
    if (small) small.classList.remove('hidden');
    if (big) big.classList.remove('hidden');
    if (bS) bS.classList.toggle('on', !isBig);
    if (bB) bB.classList.toggle('on', isBig);
    if (isBig) {
      if (!P.curBig && P.big.length) P.curBig = P.big[0].id;
      renderBigSelect();
      renderBigSmall();
      const who = P.big.find((a) => a.id === P.curBig);
      if ($('qcBigWho')) {
        $('qcBigWho').textContent = who
          ? (who.display_name || who.note || who.id) : '未选择';
      }
    }
  }

  function renderBigSelect() {
    const sel = $('qcBigSel');
    if (!sel) return;
    sel.innerHTML = P.big.map((a) => (
      '<option value="' + esc(a.id) + '">'
      + esc(a.display_name || a.note || a.id) + '</option>'
    )).join('') || '<option value="">（还没有大千川号）</option>';
    if (P.curBig) sel.value = P.curBig;
  }

  /* ---------------- 小千川号列表（可排序/删除） ---------------- */
  function curSmall() {
    return (P.smallOf[P.curBig] || []).slice();
  }

  function renderBigSmall() {
    const box = $('qcBigSmallList');
    if (!box) return;
    const list = curSmall();
    if (!list.length) {
      box.innerHTML = '<div class="field-tip">还没挂小千川号 —— 用下面「添加小千川号」加一个</div>';
      return;
    }
    box.innerHTML = list.map((x, i) => (
      '<div class="qc-big-small-item" data-i="' + i + '">'
      + '<span class="idx">' + (i + 1) + '</span>'
      + '<input type="checkbox" data-pick="' + i + '"' + (x._checked ? ' checked' : '') + '>'
      + avatarHtml(x)
      + '<span class="nm">' + esc(x.nickname || '') + '</span>'
      + '<span class="st">' + esc(x.douyin_id || '') + '　' + esc(x.status || '') + '</span>'
      + '</div>'
    )).join('');
    box.querySelectorAll('[data-pick]').forEach((cb) => {
      cb.onchange = () => {
        const i = parseInt(cb.dataset.pick, 10);
        P.smallOf[P.curBig][i]._checked = cb.checked;
      };
    });
  }

  function moveSel(delta) {
    const list = P.smallOf[P.curBig] || [];
    const idx = list.findIndex((x) => x._checked);
    if (idx < 0) { toast('先勾选一个小千川号', 'err'); return; }
    const to = idx + delta;
    if (to < 0 || to >= list.length) return;
    const tmp = list[idx];
    list[idx] = list[to];
    list[to] = tmp;
    renderBigSmall();
    saveOrder();
  }

  function saveOrder() {
    const names = (P.smallOf[P.curBig] || []).map((x) => x.nickname);
    api('/api/qianchuan/big/order', {
      method: 'POST',
      body: JSON.stringify({ big_account_id: P.curBig, names: names }),
    }).catch((e) => console.warn('[qcbig] 保存顺序失败', e.message));
  }

  /* ---------------- 事件 ---------------- */
  function bind() {
    const sAdd = $('qcSmallAdd');
    if (sAdd) sAdd.onclick = async () => {
      try {
        await api('/api/accounts/login', {
          method: 'POST',
          body: JSON.stringify({ kind: 'qianchuan' }),
        });
        toast('已打开巨量千川登录页，请扫码（这是「小千川号」）', 'ok');
        setTimeout(load, 4000);
      } catch (e) { toast('打开登录页失败：' + e.message, 'err'); }
    };
    const bAdd = $('qcBigAdd');
    if (bAdd) bAdd.onclick = async () => {
      try {
        await api('/api/accounts/login', {
          method: 'POST',
          body: JSON.stringify({ kind: 'qc_big' }),
        });
        toast('已打开巨量千川登录页，请扫码（这是「大千川号」）', 'ok');
        setTimeout(load, 4000);
      } catch (e) { toast('打开登录页失败：' + e.message, 'err'); }
    };
    const sel = $('qcBigSel');
    if (sel) sel.onchange = () => {
      P.curBig = sel.value;
      const who = P.big.find((a) => a.id === P.curBig);
      if (qcBigWho) qcBigWho.textContent = who ? (who.display_name || who.note || who.id) : '未选择';
      renderBigSmall();
    };
    const bS = $('qcModeSmall');
    if (bS) bS.onclick = () => showPane('small');
    const bB = $('qcModeBig');
    if (bB) bB.onclick = () => showPane('big');
    const bR = $('qcBigRefresh');
    if (bR) bR.onclick = () => { load().then(() => toast('已刷新', 'ok')); };
    const up = $('qcBigUp');
    if (up) up.onclick = () => moveSel(-1);
    const down = $('qcBigDown');
    if (down) down.onclick = () => moveSel(1);

    const rm = $('qcBigRemove');
    if (rm) rm.onclick = async () => {
      const list = P.smallOf[P.curBig] || [];
      const it = list.find((x) => x._checked);
      if (!it) { toast('先勾选一个小千川号', 'err'); return; }
      if (!confirm('把「' + it.nickname + '」从这个大千川号的列表里移除？\n（只删本地记录，不动平台的授权）')) return;
      try {
        await api('/api/qianchuan/big/small/remove', {
          method: 'POST',
          body: JSON.stringify({ big_account_id: P.curBig,
            nickname: it.nickname, douyin_id: it.douyin_id }),
        });
        toast('已移除', 'ok');
        load();
      } catch (e) { toast('移除失败：' + e.message, 'err'); }
    };

    const as = $('qcBigAddSmall');
    if (as) as.onclick = async () => {
      const dyId = ($('qcBigDyId') || {}).value || '';
      const coop = ($('qcBigCoop') || {}).value || '';
      if (!P.curBig) { toast('先选一个大千川号', 'err'); return; }
      if (!dyId.trim() || !coop.trim()) {
        toast('抖音号ID 和 达人合作码 都要填', 'err');
        return;
      }
      try {
        const d = await api('/api/qianchuan/big/small', {
          method: 'POST',
          body: JSON.stringify({ big_account_id: P.curBig,
            douyin_id: dyId.trim(), coop_code: coop.trim() }),
        });
        toast(d.message || '已开始自动添加', 'ok');
        setTimeout(load, 6000);
        setTimeout(load, 20000);
      } catch (e) { toast('添加失败：' + e.message, 'err'); }
    };

    const run = $('qcBigRun');
    if (run) run.onclick = async () => {
      const list = P.smallOf[P.curBig] || [];
      const picked = list.filter((x) => x._checked).map((x) => x.nickname);
      const names = picked.length ? picked : list.map((x) => x.nickname);
      if (!names.length) { toast('还没有小千川号可投', 'err'); return; }
      const roi = parseFloat(($('qcBigRoi') || {}).value || '99');
      const budget = parseFloat(($('qcBigBudget') || {}).value || '300');
      if (!confirm('按顺序给 ' + names.length + ' 个小千川号投放？\n每个投完会关闭窗口再投下一个。')) return;
      try {
        const d = await api('/api/qianchuan/big/run', {
          method: 'POST',
          body: JSON.stringify({ big_account_id: P.curBig, nicknames: names,
            roi: roi, budget: budget }),
        });
        toast(d.message || '已排队', 'ok');
      } catch (e) { toast('投放失败：' + e.message, 'err'); }
    };
  }

  /* ---------------- 入口 ---------------- */
  let timer = null;
  function start() {
    if (!$('qcPaneBig')) return;
    bind();
    load();
    if (timer) clearInterval(timer);
    timer = setInterval(() => {
      const view = document.querySelector('.view.is-active');
      const on = view && view.id === 'viewQianchuan';
      if (!on) return;
      load();
    }, 8000);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
  // 切到千川页时立刻刷一次（其他 js 可能覆盖 switchView）
  const oldSwitch = window.switchView;
  window.switchView = function (name) {
    if (typeof oldSwitch === 'function') oldSwitch.apply(this, arguments);
    if (name === 'qianchuan') setTimeout(load, 300);
  };
})();

  // 申请商品全域投放权限（按抖音号昵称）
  (function bindPerm() {
    const btn = document.getElementById('qcPermGo');
    if (!btn || btn._bound) return;
    btn._bound = true;
    btn.addEventListener('click', async () => {
      const nick = String((document.getElementById('qcPermNick') || {}).value || '').trim();
      const sel = document.getElementById('qcBigSel');
      const acc = sel ? String(sel.value || '') : '';
      if (!acc) { alert('先在左边选一个大千川号'); return; }
      btn.disabled = true;
      try {
        const r = await fetch('/api/qianchuan/perm', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({account_id: acc, nickname: nick}),
        }).then((x) => x.json());
        if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
        const tip = document.getElementById('qcPermTip');
        if (tip) tip.textContent = '已开始申请（进度看「控制台」里的任务日志）';
      } catch (e) {
        alert('申请失败：' + (e.message || e));
      } finally {
        btn.disabled = false;
      }
    });
  })();

  // 删除这个千川号（整条账号，含登录态）
  (function bindDelBig() {
    const b = document.getElementById('qcBigDel');
    if (!b || b._bound) return;
    b._bound = true;
    b.addEventListener('click', async () => {
      const sel = document.getElementById('qcBigSel');
      const acc = sel ? String(sel.value || '') : '';
      if (!acc) { alert('先在左边选一个千川号'); return; }
      const nm = sel.options[sel.selectedIndex] ? sel.options[sel.selectedIndex].textContent : acc;
      if (!confirm('确定删除千川号「' + nm + '」？\n（会删除它的登录态和配置，删了要重新扫码）')) return;
      b.disabled = true;
      try {
        const r = await fetch('/api/accounts/' + encodeURIComponent(acc),
                              {method: 'DELETE'}).then((x) => x.json());
        if (!r || r.ok === false) throw new Error((r && r.error) || '删除失败');
        alert('已删除');
        if (window.location && window.location.reload) window.location.reload();
      } catch (e) {
        alert('删除失败：' + (e.message || e));
      } finally { b.disabled = false; }
    });
  })();
