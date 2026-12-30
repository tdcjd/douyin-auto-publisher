/* ==========================================================================
   千川投放（2026-11-01 全新版）
   · 空状态：一个虚线正方形「＋ 新建分组」
   · 点它弹窗：选千川号 / ROI(99) / 日预算(300) / 目标千川号（昵称+抖音号，存库）
   · 确定后生成分组卡片；卡片可编辑、可投放
   ========================================================================== */
(function () {
  const $ = (id) => document.getElementById(id);

  async function api(path, opt) {
    const r = await fetch(path, Object.assign({headers: {'Content-Type': 'application/json'}}, opt || {}));
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }
  function toast(m, k) {
    if (window.toast) { window.toast(m, k); return; }
    alert(m);
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  }

  const S = { groups: [], targets: [], accounts: [], tasks: [], editing: null, timer: null };

  /* ---------------- 账号 / 任务 ---------------- */
  async function loadAccounts() {
    try {
      const d = await api('/api/qianchuan');
      S.accounts = (d && d.accounts) || [];
      S.tasks = (d && d.tasks) || [];
    } catch (e) { S.accounts = []; }
  }

  function accOptions(cur) {
    if (!S.accounts.length) return '<option value="">（账号库里还没有千川号）</option>';
    return S.accounts.map((a) => (
      '<option value="' + esc(a.id) + '"' + (a.id === cur ? ' selected' : '') + '>' +
      esc(a.name || a.id) + '</option>')).join('');
  }

  function groupTask(g) {
    return (S.tasks || []).find((t) => t.account_id === g.qc_account_id
      && (t.small_nickname || '') === (g.target_nickname || '')) || null;
  }

  /* ---------------- 分组卡片 ---------------- */
  function renderGroups() {
    const box = $('qcGroupGrid');
    if (!box) return;
    const cards = S.groups.map((g) => {
      const t = groupTask(g);
      const st = t ? ({queued: '排队中', running: '投放中', success: '成功',
                       failed: '失败', stopped: '已停止'}[t.status] || t.status) : '未投放';
      const stColor = t && t.status === 'success' ? 'var(--ok-ink, #22c55e)'
        : t && t.status === 'failed' ? 'var(--danger-ink, #ef4444)'
        : t && t.status === 'running' ? '#3b82f6' : '#8b93a4';
      return '<div class="qc-gcard" data-gid="' + esc(g.id) + '">' +
        '<div class="qc-gcard-head">' +
          '<b>' + esc(g.name || g.qc_name || g.qc_account_id) + '</b>' +
          '<span class="qc-gcard-st" style="color:' + stColor + '">' + esc(st) + '</span>' +
        '</div>' +
        '<div class="qc-gcard-row">目标投放号：' + esc(g.target_nickname || '（未设）') +
          (g.target_douyin_id ? '（' + esc(g.target_douyin_id) + '）' : '') + '</div>' +
        
        (t && t.message ? '<div class="qc-gcard-msg">' + esc(String(t.message).slice(0, 60)) + '</div>' : '') +
        '<div class="qc-gcard-btns">' +
          '<button class="btn btn-primary btn-sm" data-go="' + esc(g.id) + '">🚀 投放</button>' +
          '<button class="btn btn-ghost btn-sm" data-edit="' + esc(g.id) + '">⚙ 修改</button>' +
          '<button class="btn btn-ghost btn-sm" data-del="' + esc(g.id) + '">🗑</button>' +
        '</div>' +
      '</div>';
    }).join('');

    const add = '<div class="qc-gcard qc-gcard-add" id="qcAddCard">' +
      '<div class="qc-add-plus">＋</div><div>新建分组</div></div>';

    box.innerHTML = cards + add;
    const tip = $('qcEmptyTip');
    if (tip) tip.style.display = S.groups.length ? 'none' : '';

    const addCard = $('qcAddCard');
    if (addCard) addCard.onclick = () => openModal(null);

    box.querySelectorAll('[data-go]').forEach((b) => {
      b.onclick = async () => {
        b.disabled = true;
        b.textContent = '提交中…';
        try {
          const r = await api('/api/qc/groups/' + b.dataset.go + '/run', {method: 'POST'});
          if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
          toast('已开始投放', 'ok');
          setTimeout(refresh, 1200);
        } catch (e) {
          toast('投放失败：' + (e.message || e), 'err');
        } finally {
          b.disabled = false;
          b.textContent = '🚀 投放';
        }
      };
    });
    box.querySelectorAll('[data-edit]').forEach((b) => {
      b.onclick = () => {
        const g = S.groups.find((x) => x.id === b.dataset.edit);
        openModal(g);
      };
    });
    box.querySelectorAll('[data-del]').forEach((b) => {
      b.onclick = async () => {
        if (!confirm('删除这个分组？')) return;
        try {
          await api('/api/qc/groups/' + b.dataset.del + '/delete', {method: 'POST'});
          toast('已删除', 'ok');
          refresh();
        } catch (e) { toast('删除失败：' + (e.message || e), 'err'); }
      };
    });
  }

  /* ---------------- 目标千川号库 ---------------- */
  function renderTargets() {
    const box = $('qcTargetList');
    if (!box) return;
    if (!S.targets.length) {
      box.innerHTML = '<span class="qc-hint">目标库里还没有号 —— 上面填昵称/抖音号点「＋ 存入目标库」</span>';
      return;
    }
    box.innerHTML = S.targets.map((t) => (
      '<span class="qc-tag" data-nick="' + esc(t.nickname || '') +
      '" data-dy="' + esc(t.douyin_id || '') + '">' +
      esc(t.nickname || t.douyin_id) +
      (t.douyin_id ? '（' + esc(t.douyin_id) + '）' : '') +
      '<i class="qc-tag-x" title="从库中删除">×</i></span>')).join('');

    box.querySelectorAll('.qc-tag').forEach((el) => {
      el.onclick = (ev) => {
        if (ev.target && ev.target.classList.contains('qc-tag-x')) return;
        $('qcTargetNick').value = el.dataset.nick || '';
        $('qcTargetDy').value = el.dataset.dy || '';
      };
      const x = el.querySelector('.qc-tag-x');
      if (x) x.onclick = async (ev) => {
        ev.stopPropagation();
        try {
          await post('/api/qc/targets/delete', {nickname: el.dataset.nick, douyin_id: el.dataset.dy});
          S.targets = S.targets.filter((t) =>
            !(t.nickname === el.dataset.nick && (t.douyin_id || '') === (el.dataset.dy || '')));
          renderTargets();
        } catch (e) { toast('删除失败：' + (e.message || e), 'err'); }
      };
    });
  }

  /* ---------------- 弹窗 ---------------- */
  function openModal(g) {
    S.editing = g;
    $('qcModalTitle').textContent = g ? '修改分组' : '新建分组';
    $('qcAccSel').innerHTML = accOptions(g ? g.qc_account_id : '');
    var _gn = document.getElementById('qcGroupName');
    if (_gn) _gn.value = g ? (g.name || '') : '';
    var _gc = document.getElementById('qcGroupCount');
    if (_gc) _gc.value = g ? (g.count || 1) : 1;
    $('qcRoi').value = g ? (g.roi || '') : '';
    $('qcBudget').value = g ? (g.budget || '') : '';
    $('qcTargetNick').value = g ? (g.target_nickname || '') : '';
    $('qcTargetDy').value = g ? (g.target_douyin_id || '') : '';
    $('qcModalErr').textContent = '';
    renderTargets();
    $('qcModal').classList.remove('hidden');
  }
  function closeModal() {
    $('qcModal').classList.add('hidden');
    S.editing = null;
  }

  async function saveModal() {
    const acc = String($('qcAccSel').value || '').trim();
    const nick = String($('qcTargetNick').value || '').trim();
    const dy = String($('qcTargetDy').value || '').trim();
    const roi = parseFloat(String($('qcRoi').value || '').replace(/[^0-9.]/g, '')) || 0;
    const budget = parseFloat(String($('qcBudget').value || '').replace(/[^0-9.]/g, '')) || 0;
    if (!acc) { $('qcModalErr').textContent = '先选一个千川号'; return; }
    const _cnt = Math.max(1, Math.min(50, parseInt(String((document.getElementById('qcGroupCount') || {}).value || '1'), 10) || 1));
    const body = {name: String((document.getElementById('qcGroupName') || {}).value || '').trim(),
                  count: _cnt,
                  qc_account_id: acc, target_nickname: nick, target_douyin_id: dy,
                  roi: roi, budget: budget};
    try {
      if (S.editing) {
        await api('/api/qc/groups/' + S.editing.id + '/update',
                  {method: 'POST', body: JSON.stringify(body)});
      } else {
        await post('/api/qc/groups', body);
      }
      if (nick || dy) {
        try { await post('/api/qc/targets', {nickname: nick, douyin_id: dy}); } catch (e) {}
      }
      closeModal();
      toast(S.editing ? '已保存' : '分组已创建', 'ok');
      refresh();
    } catch (e) {
      $('qcModalErr').textContent = '保存失败：' + (e.message || e);
    }
  }

  async function doAuthorize() {
    const acc = String($('qcAccSel').value || '').trim();
    const did = String($('qcAuthDy').value || '').trim();
    const code = String($('qcAuthCode').value || '').trim();
    const nick = String($('qcTargetNick').value || '').trim();
    const tip = $('qcAuthTip');
    if (!acc) { if (tip) tip.textContent = '先选一个千川号'; return; }
    if (!did) { if (tip) tip.textContent = '先填要授权的抖音号'; return; }
    const btn = $('qcAuthGo');
    if (btn) { btn.disabled = true; btn.textContent = '授权中…'; }
    if (tip) tip.textContent = '正在授权（看控制台日志）…';
    try {
      const r = await post('/api/qc/authorize', {account_id: acc, douyin_id: did, coop_code: code,
                              nickname: nick});
      if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
      // 同时把号记进目标库
      try { await post('/api/qc/targets', {nickname: nick || did, douyin_id: did}); } catch (e) {}
      S.targets = (await api('/api/qc/targets')).items || [];
      renderTargets();
      if (tip) tip.textContent = '授权任务已开始（默认 60 天），进度看控制台；成功后会自动记入目标库';
      toast('授权已开始', 'ok');
    } catch (e) {
      if (tip) tip.textContent = '授权失败：' + (e.message || e);
      toast('授权失败：' + (e.message || e), 'err');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '授权'; }
    }
  }

  async function addTarget() {
    const nick = String($('qcTargetNick').value || '').trim();
    const dy = String($('qcTargetDy').value || '').trim();
    if (!nick && !dy) { toast('昵称和抖音号至少填一个', 'err'); return; }
    try {
      await post('/api/qc/targets', {nickname: nick, douyin_id: dy});
      S.targets = (await api('/api/qc/targets')).items || [];
      renderTargets();
      toast('已存入目标库', 'ok');
    } catch (e) { toast('保存失败：' + (e.message || e), 'err'); }
  }

  /* ---------------- 加载 ---------------- */
  async function refresh() {
    try {
      const d = await api('/api/qc/groups');
      S.groups = (d && d.items) || [];
      S.targets = (d && d.targets) || [];
    } catch (e) { S.groups = []; }
    await loadAccounts();
    renderGroups();
    const _rs = $('qcRecAcc');
    if (_rs) { const keep = _rs.value; _rs.innerHTML = recOptions(keep); }
    recStatus();
  }

  /* ---------------- 演示录制 ---------------- */
  function recOptions(cur) {
    if (!S.accounts.length) return '<option value="">（还没有千川号）</option>';
    return S.accounts.map((a) => (
      '<option value="' + esc(a.id) + '"' + (a.id === cur ? ' selected' : '') + '>' +
      esc(a.name || a.id) + '</option>')).join('');
  }

  async function recStatus() {
    try {
      const d = await api('/api/qianchuan/record/status');
      const el2 = $('qcRecStatus');
      if (el2) {
        el2.textContent = (d && d.active ? '录制中… ' : '空闲') +
          (d && d.saved ? ('｜已保存 ' + d.saved + ' 步') : '｜还没录制');
      }
    } catch (e) {}
  }

  async function recStart() {
    const acc = String(($('qcRecAcc') || {}).value || '').trim();
    if (!acc) { toast('先选一个千川号', 'err'); return; }
    try {
      const r = await post('/api/qianchuan/record/start', {account_id: acc});
      if (!r || r.ok === false) throw new Error((r && r.error) || '开始失败');
      toast('开始录制：在弹出的千川窗口里点一遍', 'ok');
      recStatus();
    } catch (e) { toast('开始录制失败：' + (e.message || e), 'err'); }
  }

  async function recStop() {
    try {
      const r = await api('/api/qianchuan/record/stop', {method: 'POST'});
      toast((r && r.message) || '已保存', 'ok');
      recStatus();
    } catch (e) { toast('保存失败：' + (e.message || e), 'err'); }
  }

  async function recReplay() {
    const acc = String(($('qcRecAcc') || {}).value || '').trim();
    if (!acc) { toast('先选一个千川号', 'err'); return; }
    try {
      const r = await post('/api/qianchuan/replay', {account_id: acc});
      if (!r || r.ok === false) throw new Error((r && r.error) || '回放失败');
      toast('回放已开始（看控制台日志）', 'ok');
    } catch (e) { toast('回放失败：' + (e.message || e), 'err'); }
  }

  function bind() {
    const x = $('qcModalX'); if (x) x.onclick = closeModal;
    const c = $('qcModalCancel'); if (c) c.onclick = closeModal;
    const ok = $('qcModalOk'); if (ok) ok.onclick = saveModal;
    const at = $('qcTargetAdd'); if (at) at.onclick = addTarget;
    const ag = $('qcAuthGo'); if (ag) ag.onclick = doAuthorize;
    const rs = $('qcRecStart'); if (rs) rs.onclick = recStart;
    const rt = $('qcRecStop'); if (rt) rt.onclick = recStop;
    const rr = $('qcRecReplay'); if (rr) rr.onclick = recReplay;
    const modal = $('qcModal');
    if (modal) modal.addEventListener('click', (ev) => {
      if (ev.target === modal) closeModal();
    });
  }

  function start() {
    bind();
    refresh();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(() => {
      const v = document.getElementById('viewQianchuan');
      if (v && v.classList.contains('is-active')) refresh();
    }, 5000);
  }

  window.qcPageStart = start;
  document.addEventListener('DOMContentLoaded', () => {
    const nav = document.querySelector('.nav-btn[data-view="qianchuan"]');
    if (nav) nav.addEventListener('click', () => setTimeout(start, 80));
    start();
  });
  if (document.readyState !== 'loading') start();
})();
