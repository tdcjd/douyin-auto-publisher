/* 小千川投放助手 —— 前端 */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const S = { acc: [], tasks: [], lastLog: '' };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  async function api(url, opt) {
    const r = await fetch(url, Object.assign({
      headers: { 'Content-Type': 'application/json' } }, opt || {}));
    const d = await r.json().catch(() => ({}));
    if (!r.ok || d.ok === false) throw new Error(d.error || d.message || ('HTTP ' + r.status));
    return d;
  }
  function toast(msg, kind) {
    let box = document.getElementById('toast');
    if (!box) {
      box = document.createElement('div');
      box.id = 'toast';
      box.style.cssText = 'position:fixed;right:18px;bottom:18px;padding:10px 14px;' +
        'border-radius:10px;font-size:13px;z-index:99;max-width:420px;' +
        'box-shadow:0 6px 20px rgba(0,0,0,.4);transition:opacity .2s';
      document.body.appendChild(box);
    }
    box.style.background = kind === 'err' ? '#3a1d1d' : '#14321f';
    box.style.color = kind === 'err' ? '#ffb4b4' : '#b7f7cd';
    box.textContent = msg;
    box.style.opacity = '1';
    clearTimeout(box._t);
    box._t = setTimeout(() => { box.style.opacity = '0'; }, 3600);
  }

  /* ---------------- 渲染 ---------------- */
  function render() {
    if ($('ver') && S.version) $('ver').textContent = 'v' + S.version;
    if ($('accCount')) $('accCount').textContent = S.acc.length + ' 个';

    const list = $('accList');
    if (list) {
      list.innerHTML = S.acc.length ? S.acc.map((a) => {
        const ok = a.status === 'logged_in';
        return '<div class="acc">'
          + (a.avatar ? '<img src="' + esc(a.avatar) + '" alt="">'
                      : '<img alt="">')
          + '<span class="nm">' + esc(a.name) + '</span>'
          + '<span class="st ' + (ok ? 'ok' : 'bad') + '">'
          + esc(ok ? '已登录' : (a.status_text || '未登录')) + '</span>'
          + '<button class="btn btn-sm" data-check="' + esc(a.id) + '">检测</button>'
          + '<button class="btn btn-sm btn-danger" data-del="' + esc(a.id) + '">删除</button>'
          + '</div>';
      }).join('') : '<div class="empty">还没有千川号，点上面「＋ 添加千川号」</div>';
      list.querySelectorAll('[data-check]').forEach((b) => {
        b.onclick = async () => {
          b.disabled = true;
          try {
            const d = await api('/api/accounts/' + b.dataset.check + '/check',
              { method: 'POST', body: '{}' });
            toast(d.message || '检测完成', d.ok ? 'ok' : 'err');
            load();
          } catch (e) { toast('检测失败：' + e.message, 'err'); }
          b.disabled = false;
        };
      });
      list.querySelectorAll('[data-del]').forEach((b) => {
        b.onclick = async () => {
          if (!confirm('删除这个千川号？（不影响平台上的账号）')) return;
          try {
            await api('/api/accounts/' + b.dataset.del, { method: 'DELETE' });
            toast('已删除', 'ok');
            load();
          } catch (e) { toast('删除失败：' + e.message, 'err'); }
        };
      });
    }

    const sel = $('selAcc');
    if (sel) {
      const cur = sel.value;
      sel.innerHTML = S.acc.map((a) => (
        '<option value="' + esc(a.id) + '">' + esc(a.name)
        + (a.status === 'logged_in' ? '' : '（未登录）') + '</option>'
      )).join('') || '<option value="">（先添加千川号）</option>';
      if (cur) sel.value = cur;
    }

    const logs = $('logs');
    if (logs) {
      const t = S.tasks[0];
      if (!t) {
        logs.innerHTML = '<div class="empty">还没有任务 —— 选好千川号后点「开始投放」</div>';
      } else {
        const head = '[任务 ' + t.id + '] ' + statusText(t) + '\n' +
          '账号：' + nameOf(t.account_id) + '　ROI ' + t.roi +
          '　预算 ' + t.budget + '　作品 ' + (t.done || 0) + '/' + t.works + '\n' +
          '────────────────────────\n';
        logs.textContent = head + (t.log || []).join('\n');
        logs.scrollTop = logs.scrollHeight;
      }
    }
    if ($('runState')) {
      const t = S.tasks[0];
      $('runState').textContent = t ? statusText(t) : '空闲';
    }
  }

  function statusText(t) {
    const m = { queued: '排队中', running: '运行中', success: '已完成',
      failed: '失败', stopped: '已停止' };
    return (m[t.status] || t.status) + (t.message ? '　' + t.message : '');
  }
  function nameOf(id) {
    const a = S.acc.find((x) => x.id === id);
    return a ? a.name : id;
  }

  /* ---------------- 数据 ---------------- */
  async function load() {
    try {
      const d = await api('/api/state');
      S.acc = d.accounts || [];
      S.tasks = d.tasks || [];
      S.version = d.version;
      render();
    } catch (e) { /* 忽略网络抖动 */ }
  }

  /* ---------------- 事件 ---------------- */
  function bind() {
    if ($('btnRefresh')) $('btnRefresh').onclick = () => load().then(() => toast('已刷新', 'ok'));
    if ($('btnAdd')) $('btnAdd').onclick = async () => {
      try {
        const d = await api('/api/accounts/login', { method: 'POST', body: '{}' });
        toast(d.message || '已打开登录页', 'ok');
        setTimeout(load, 6000);
        setTimeout(load, 20000);
      } catch (e) { toast('添加失败：' + e.message, 'err'); }
    };
    if ($('btnRun')) $('btnRun').onclick = async () => {
      const aid = ($('selAcc') || {}).value;
      if (!aid) { toast('先添加并选择一个千川号', 'err'); return; }
      const works = parseInt(($('works') || {}).value || '1', 10);
      if (!confirm('给这个千川号投放 ' + works + ' 个作品？')) return;
      try {
        const d = await api('/api/run', { method: 'POST', body: JSON.stringify({
          account_id: aid,
          roi: parseFloat(($('roi') || {}).value || '99'),
          budget: parseFloat(($('budget') || {}).value || '300'),
          works: works,
        }) });
        toast(d.message || '已开始', 'ok');
        load();
      } catch (e) { toast('开始失败：' + e.message, 'err'); }
    };
    if ($('btnStop')) $('btnStop').onclick = async () => {
      try {
        const d = await api('/api/stop', { method: 'POST', body: '{}' });
        toast(d.message || '已停止', 'ok');
        load();
      } catch (e) { toast('停止失败：' + e.message, 'err'); }
    };
    if ($('btnUpdate')) $('btnUpdate').onclick = async () => {
      try {
        const d = await api('/api/update/check');
        if (d.has_update) {
          toast('有新版本 ' + d.remote + '，请重新下载新包', 'ok');
        } else {
          toast('已是最新版本 v' + (d.local || ''), 'ok');
        }
      } catch (e) { toast('检查更新失败：' + e.message, 'err'); }
    };
  }

  /* ---------------- 启动 ---------------- */
  document.addEventListener('DOMContentLoaded', () => {
    bind();
    load();
    setInterval(load, 2000);
  });
})();
