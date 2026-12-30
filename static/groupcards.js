/* 分组卡片化（一键成片 / 仿品 / 选品车）
 *
 * 只把「分组」那一块变成千川投放那种卡片；分组里的输入项、页面其它部分
 * （大百应、目标抖音号…）都不动。
 *
 * 关键点（第一版踩过的坑）：
 *   · 页面会整块重绘分组容器 → 卡片区如果插在它旁边会被一起冲掉
 *     ⇒ 卡片区固定在**视图容器顶部**，跟分组容器解耦
 *   · 重绘很频繁 → 不用 MutationObserver 死磕，改成"每秒比对签名，变了才重建"
 *   · 点「设置」把真正的分组块**原样搬进弹窗**（DOM 移动，事件不丢），关掉再搬回去
 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }

  var CONF = [
    {key: 'pipe', view: 'viewPipeline', container: 'pipeGroups', block: '.pipe-group',
     title: '一键成片', addBtn: '', runBtn: '', delSel: '.pipe-group-del'},
    {key: 'fangpin', view: 'viewFangpin', container: 'fpGroups', block: '.fp-g',
     title: '仿品', addBtn: 'fpAddGroup', runBtn: '.fp-start', delSel: '.fp-del'},
    {key: 'pickcart', view: 'viewPickcart', container: 'pcGroups', block: '.pc-group',
     title: '选品车', addBtn: 'pcAddGroup', runBtn: '.pc-group-run', delSel: '.pc-group-del'}
  ];

  var modal, modalTitle, modalBody; // 弹窗
  var holding = null, holder = null; // 弹窗里暂存的分组块 / 它原来的容器
  var holdIndex = -1, holdKey = '';  // 原位置下标 + 内容签名（防重复/乱序）
  var state = {};                    // key -> {sig, grid}

  function buildModal() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'gc-modal hidden';
    modal.id = 'gcModal';
    modal.innerHTML =
      '<div class="gc-modal-box">' +
      '  <div class="gc-modal-head"><b id="gcModalTitle">分组设置</b>' +
      '    <button type="button" class="gc-x" id="gcModalX">✕</button></div>' +
      '  <div class="gc-modal-body" id="gcModalBody"></div>' +
      '  <div class="gc-modal-foot">' +
      '    <button type="button" class="btn btn-primary btn-sm" id="gcModalOk">完成</button>' +
      '  </div></div>';
    document.body.appendChild(modal);
    modalTitle = $('gcModalTitle');
    modalBody = $('gcModalBody');
    $('gcModalX').onclick = closeModal;
    $('gcModalOk').onclick = closeModal;
    modal.addEventListener('click', function (e) { if (e.target === modal) closeModal(); });
  }

  /** 把弹窗里所有输入框的当前值"回写"（触发事件，页面的监听器会写回数据对象） */
  function syncFields(block) {
    if (!block) return;
    var fields = block.querySelectorAll('input, select, textarea');
    for (var i = 0; i < fields.length; i++) {
      var el = fields[i];
      try {
        if (el.type === 'checkbox' || el.type === 'radio') {
          el.dispatchEvent(new Event('change', {bubbles: true}));
        } else {
          el.dispatchEvent(new Event('input', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
        }
      } catch (e) {}
    }
  }



  /** 按 data-gi 重新排好所有分组块（位置固定，前面的永远在前面） */
  function sortBlocks(holder) {
    if (!holder) return;
    var kids = Array.prototype.slice.call(holder.children).filter(function (el) {
      return el.dataset && el.dataset.gi !== undefined;
    });
    if (kids.length < 2) return;
    kids.sort(function (a, b) {
      return (parseInt(a.dataset.gi, 10) || 0) - (parseInt(b.dataset.gi, 10) || 0);
    });
    var frag = document.createDocumentFragment();
    kids.forEach(function (k) { frag.appendChild(k); });
    holder.appendChild(frag);
  }

  function closeModal() {
    if (!modal) return;
    var _h = holder;   // ★ 记住原始容器（后面排序用，state 里没有 holder）
    if (holding && holder) {
      try {
        // ★ ① 先把当前输入值同步回数据（这一步是"填的内容没丢"的关键）
        syncFields(holding);
        var key = holdKey || blockKey(holding);
        // ★ ② 容器里若已有"同一个分组"的新块 —— 那份是页面重绘出来的旧值，
        //      删掉它，把手里这份（带你刚改的值）插回原位。
        var kids = Array.prototype.slice.call(holder.children);
        for (var i = 0; i < kids.length; i++) {
          if (kids[i] !== holding && blockKey(kids[i]) === key) {
            try { holder.removeChild(kids[i]); } catch (e) {}
            break;
          }
        }
        var idx = Math.max(0, Math.min(holdIndex, holder.children.length));
        var ref = holder.children[idx] || null;
        holder.insertBefore(holding, ref);
      } catch (e) {}
    }
    holding = null; holder = null; holdIndex = -1; holdKey = '';
    modal.classList.add('hidden');
    if (modalBody) modalBody.innerHTML = '';
    // 关掉后立刻让卡片重建（值可能变了）
    Object.keys(state).forEach(function (k) { state[k].sig = ''; });
    try { tick(); } catch (e) {}
    // ★ 关闭后按 data-gi 排序，位置固定（用真实容器排序）
    try {
      sortBlocks(_h);
      Object.keys(state).forEach(function (k) {
        var g = state[k] && state[k].grid;
        if (g && g.parentNode) sortBlocks(g.parentNode);
      });
    } catch (e) {}
  }

  function openModal(block, box, title) {
    buildModal();
    holdIndex = Array.prototype.indexOf.call(box.children, block);
    if (holdIndex < 0) holdIndex = box.children.length;
    holdKey = blockKey(block);
    holding = block; holder = box;
    modalTitle.textContent = title || '分组设置';
    modalBody.innerHTML = '';
    modalBody.appendChild(block);
    modal.classList.remove('hidden');
  }

  /** 分组块的"身份"：优先 data-gi / data-uid，其次用标题 + 一段内容 */
  function blockKey(block) {
    if (!block) return '';
    var d = block.dataset || {};
    if (d.gi !== undefined && d.gi !== '') return 'gi:' + d.gi;
    if (d.uid) return 'uid:' + d.uid;
    var t = txtOf(block).replace(/\s+/g, '').slice(0, 120);
    return 'txt:' + t;
  }

  function txtOf(el) {
    return el ? String(el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  }

  function blockTitle(block, idx) {
    var head = block.querySelector('.fp-g-h b, .pc-group-head b, .pipe-group-title');
    var t = txtOf(head);
    return t || ('第 ' + (idx + 1) + ' 组');
  }

  function blockSummary(block) {
    var out = [];
    var sels = block.querySelectorAll('select');
    for (var i = 0; i < sels.length && out.length < 2; i++) {
      if (!sels[i].value) continue;
      var op = sels[i].options[sels[i].selectedIndex];
      var t = txtOf(op);
      if (t && t.indexOf('（') !== 0 && out.indexOf(t) < 0) out.push(t);
    }
    var items = block.querySelectorAll('.pipe-item').length;
    if (items) out.push(items + ' 个商品');
    return out.join(' · ');
  }

  function ensureGrid(cfg) {
    var box = $(cfg.container);
    if (!box || !box.parentNode) return null;
    var st = state[cfg.key];
    // ★ 卡片区紧贴在**原来的分组容器**前面（属于页面原本的位置/宽度），
    //   不再放到视图顶部 —— 否则会和页面布局对不齐、看着别扭。
    if (st && st.grid && st.grid.parentNode === box.parentNode) return st.grid;
    var g = document.createElement('div');
    g.className = 'gc-grid';
    g.id = 'gcGrid_' + cfg.key;
    g.dataset.key = cfg.key;
    box.parentNode.insertBefore(g, box);
    state[cfg.key] = {grid: g, sig: ''};
    return g;
  }

  function rebuild(cfg) {
    var box = $(cfg.container);
    if (!box) return;
    if (!box.classList.contains('gc-hidden')) box.classList.add('gc-hidden');
    var grid = ensureGrid(cfg);
    if (!grid) return;

    var blocks = Array.prototype.slice.call(box.querySelectorAll(cfg.block));
    var sig = blocks.map(function (b, i) {
      return blockTitle(b, i) + '|' + blockSummary(b) + '|' + (b.querySelectorAll('select').length);
    }).join('#') + '#' + blocks.length;

    var st = state[cfg.key];
    if (st.sig === sig) return;
    st.sig = sig;

    grid.innerHTML = '';
    blocks.forEach(function (blk, idx) {
      var card = document.createElement('div');
      card.className = 'gc-card';
      var name = blockTitle(blk, idx);
      var sum = blockSummary(blk);
      var html = '<div class="gc-card-h"><b></b></div>';
      card.innerHTML = html;
      card.querySelector('b').textContent = name;
      if (sum) {
        var row = document.createElement('div');
        row.className = 'gc-card-row';
        row.textContent = sum;
        card.appendChild(row);
      }
      var act = document.createElement('div');
      act.className = 'gc-card-actions';

      var bSet = document.createElement('button');
      bSet.type = 'button';
      bSet.className = 'gc-set';
      bSet.textContent = '⚙ 设置';
      bSet.onclick = function () {
        openModal(blk, box, cfg.title + ' · ' + name);
      };
      act.appendChild(bSet);

      if (cfg.runBtn) {
        var bRun = document.createElement('button');
        bRun.type = 'button';
        bRun.className = 'gc-run';
        bRun.textContent = '▶ 运行';
        bRun.onclick = function () {
          var b = blk.querySelector(cfg.runBtn);
          if (b && !b.disabled) b.click();
          else if (typeof window.toast === 'function') toast('这个分组没有单独的开始按钮', 'err');
        };
        act.appendChild(bRun);
      }

      var bDel = document.createElement('button');
      bDel.type = 'button';
      bDel.className = 'gc-del';
      bDel.textContent = '删除';
      bDel.onclick = function () {
        var d = blk.querySelector(cfg.delSel);
        if (d) d.click();
        else if (typeof window.toast === 'function') toast('只有一组时不能删', 'err');
      };
      act.appendChild(bDel);

      card.appendChild(act);
      grid.appendChild(card);
    });

    var add = document.createElement('div');
    add.className = 'gc-card gc-card-add';
    add.innerHTML = '<div class="gc-plus">＋</div><div>新建分组</div>';
    add.onclick = function () {
      var b = cfg.addBtn ? $(cfg.addBtn) : null;
      if (b) { b.click(); return; }
      // 一键成片没有"新增分组"按钮 → 找页面里的「+ 添加」
      var cands = document.querySelectorAll('#' + cfg.view + ' button');
      for (var i = 0; i < cands.length; i++) {
        var t = txtOf(cands[i]);
        if (t.indexOf('添加') >= 0 || t.indexOf('＋') >= 0 || t.indexOf('+') === 0) {
          cands[i].click();
          return;
        }
      }
      if (typeof window.toast === 'function') toast('没找到新增分组的按钮', 'err');
    };
    grid.appendChild(add);
  }

  function tick() {
    if (holding) return;   // 弹窗打开时不重建，避免把块抢回来
    CONF.forEach(function (cfg) {
      var v = $(cfg.view);
      if (!v || v.classList.contains('hidden')) return;
      try { rebuild(cfg); } catch (e) {}
    });
  }

  function boot() {
    buildModal();
    tick();
    setInterval(tick, 1000);
    window.GroupCards = {tick: tick, rebuildAll: tick};
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
