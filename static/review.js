/* ==========================================================================
   审核台（2026-11-01）
   卡片 = 视频 + 发布号下拉 + 时间 + 发布 + 再加一个号发 + 取消
   · 发完不删卡；只有「取消发布」才删
   · ★ 修：不再每 5 秒整体重建卡片
       - 卡片按 id 复用，只原地更新"发布记录"
       - 有视频正在播放时**暂停自动刷新**，播完再恢复
       - 另加「↻ 刷新」按钮，想立刻看状态就点它
   ========================================================================== */
(function () {
  const $ = (id) => document.getElementById(id);

  async function api(path, opt) {
    const r = await fetch(path, Object.assign({headers: {'Content-Type': 'application/json'}}, opt || {}));
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  function toast(msg, kind) {
    if (window.toast) { window.toast(msg, kind); return; }
    console.log('[review]', msg);
  }

  let _timer = null;
  window.__reviewLibs = {captions: [], tags: []};
  const _nodes = new Map();     // id -> {box}
  let _playing = 0;             // 正在播放的视频数

  function fmtTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
      String(d.getDate()).padStart(2, '0') + ' ' +
      String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }

  function pubOptions(selected) {
    const sel = document.createElement('select');
    sel.className = 'pc-sel rv-pubsel';
    const pubs = (window.__reviewPubs || []);
    const o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = pubs.length ? '（选发布号）' : '（没有发布号）';
    sel.appendChild(o0);
    pubs.forEach((p) => {
      const o = document.createElement('option');
      o.value = p.id;
      o.textContent = p.name;
      if (selected && selected === p.id) o.selected = true;
      sel.appendChild(o);
    });
    if (!selected && pubs.length === 1) sel.value = pubs[0].id;
    return sel;
  }

  function statusText(e) {
    const st = String(e.status || '');
    if (st === 'success') return '✅ 已发布';
    if (st === 'publishing') return '⏳ 发布中';
    if (st === 'queued') return '🕒 等定时';
    if (st === 'failed') return '❌ 失败：' + (e.error || '');
    if (st === 'stopped') return '⏹ 已取消';
    return st;
  }

  function renderHist(box, it) {
    let hist = box.querySelector('.rv-hist');
    const list = it.publishes || [];
    if (!list.length) {
      if (hist) hist.remove();
      return;
    }
    if (!hist) {
      hist = document.createElement('div');
      hist.className = 'rv-hist';
      const v = box.querySelector('.rv-video');
      if (v && v.nextSibling) box.insertBefore(hist, v.nextSibling);
      else box.insertBefore(hist, box.firstChild);
    }
    if (hist.dataset.sig === JSON.stringify(list)) return;   // 没变化就不动 DOM
    hist.dataset.sig = JSON.stringify(list);
    hist.innerHTML = '';
    list.forEach((e, idx) => {
      const line = document.createElement('div');
      line.className = 'rv-hist-line';
      const at = e.at ? ('  ' + fmtTime(e.at)) : '';
      const txt = document.createElement('span');
      txt.textContent = (e.publish_name || e.publish_id || '') + '：' + statusText(e) + at;
      line.appendChild(txt);
      // ★ 只有「排队中 / 等定时 / 发布中」才给删除按钮
      const st = String(e.status || '');
      if (st === 'queued' || st === 'publishing') {
        const del = document.createElement('button');
        del.className = 'rv-hist-del';
        del.type = 'button';
        del.title = '删除这个发布号的定时/排队任务';
        del.textContent = '✕';
        del.addEventListener('click', async (ev) => {
          ev.stopPropagation();
          if (!confirm('删除这条定时发布任务？（视频保留）')) return;
          try {
            const r = await api('/api/reviews/' + it.id + '/publish/' + idx + '/delete',
                                {method: 'POST'});
            if (!r || r.ok === false) throw new Error((r && r.error) || '删除失败');
            toast('已删除该定时任务' + (r.stopped ? '（已停止）' : ''), 'ok');
            refresh(true);
          } catch (err) { toast('删除失败：' + (err.message || err), 'err'); }
        });
        line.appendChild(del);
      }
      hist.appendChild(line);
    });
  }

  /* ---------------- 批量选择 ---------------- */
  const _sel = new Set();

  function _selBar() {
    let bar = document.getElementById('rvSelBar');
    if (bar) return bar;
    bar = document.createElement('div');
    bar.id = 'rvSelBar';
    bar.className = 'rv-selbar hidden';
    bar.innerHTML =
      '<span class="rv-selcount">已选 <b id="rvSelN">0</b> 个</span>' +
      '<button type="button" class="btn btn-primary btn-sm" id="rvSelPublish">📤 发布</button>' +
      '<button type="button" class="btn btn-ghost btn-sm rv-sel-del" id="rvSelDelete">🗑 删除</button>' +
      '<button type="button" class="btn btn-ghost btn-sm" id="rvSelClear">取消</button>';
    document.body.appendChild(bar);
    document.getElementById('rvSelPublish').onclick = _selPublish;
    document.getElementById('rvSelDelete').onclick = _selDelete;
    document.getElementById('rvSelClear').onclick = function () {
      _sel.clear();
      document.querySelectorAll('.rv-card').forEach(function (c) {
        const cb = c.querySelector('.rv-pick');
        if (cb) cb.checked = false;
      });
      _syncSelBar();
    };
    return bar;
  }

  function _syncSelBar() {
    const bar = _selBar();
    const n = _sel.size;
    const el = document.getElementById('rvSelN');
    if (el) el.textContent = String(n);
    bar.classList.toggle('hidden', n === 0);
  }

  async function _selPublish() {
    const ids = Array.from(_sel);
    if (!ids.length) return;
    if (!confirm('发布勾选的 ' + ids.length + ' 个视频？\n（每个卡片按它自己选的发布号 / 时间 / 文案库）')) return;
    let ok = 0, fail = 0;
    for (const rid of ids) {
      const card = document.querySelector('.rv-card[data-rid="' + rid + '"]');
      const btn = card ? card.querySelector('.rv-pub') : null;
      if (!btn) { fail += 1; continue; }
      try {
        btn.click();
        ok += 1;
        await new Promise(function (r) { setTimeout(r, 600); });
      } catch (e) { fail += 1; }
    }
    toast('已发起发布：' + ok + ' 个' + (fail ? ('，失败 ' + fail + ' 个') : ''), fail ? 'err' : 'ok');
    _sel.clear();
    document.querySelectorAll('.rv-card').forEach(function (c) {
      const cb = c.querySelector('.rv-pick');
      if (cb) cb.checked = false;
    });
    _syncSelBar();
    refresh(true);
  }

  async function _selDelete() {
    const ids = Array.from(_sel);
    if (!ids.length) return;
    if (!confirm('删除勾选的 ' + ids.length + ' 个视频？（连同卡片一起删掉，不可恢复）')) return;
    let ok = 0, fail = 0;
    for (const rid of ids) {
      try {
        await api('/api/reviews/' + rid + '/cancel', {method: 'POST', body: '{}'});
        ok += 1;
      } catch (e) { fail += 1; }
    }
    toast('已删除：' + ok + ' 个' + (fail ? ('，失败 ' + fail + ' 个') : ''), fail ? 'err' : 'ok');
    _sel.clear();
    _syncSelBar();
    refresh(true);
  }

  function makeCard(it) {
    const box = document.createElement('div');
    box.className = 'rv-card';
    box.dataset.rid = it.id;

    const v = document.createElement('video');
    v.src = it.video_url + '?t=' + (it.created_at || Date.now());
    v.controls = true;
    v.preload = 'metadata';
    v.className = 'rv-video';
    v.addEventListener('play', () => { _playing += 1; });
    v.addEventListener('pause', () => { _playing = Math.max(0, _playing - 1); });
    v.addEventListener('ended', () => { _playing = Math.max(0, _playing - 1); });
    box.appendChild(v);

    // ★ 2026-11-04：右上角勾选框（批量发布 / 删除）
    const pick = document.createElement('label');
    pick.className = 'rv-pick-wrap';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'rv-pick';
    cb.checked = _sel.has(it.id);
    cb.addEventListener('change', function () {
      if (cb.checked) _sel.add(it.id); else _sel.delete(it.id);
      box.classList.toggle('rv-picked', cb.checked);
      _syncSelBar();
    });
    pick.appendChild(cb);
    const pickTxt = document.createElement('span');
    pickTxt.textContent = '选择';
    pick.appendChild(pickTxt);
    box.appendChild(pick);

    const hist = document.createElement('div');
    hist.className = 'rv-hist';
    box.appendChild(hist);

    // ★ 2026-11-05：三行布局（发布号 / 文案+标签 / 定时+发布）
    const rowPub = document.createElement('div');
    rowPub.className = 'rv-row rv-row-pub';
    const sel = pubOptions(it.publish_id || '');
    rowPub.appendChild(sel);
    box.appendChild(rowPub);

    const rowLib = document.createElement('div');
    rowLib.className = 'rv-row rv-row-lib';
    const row = document.createElement('div');
    row.className = 'rv-row rv-row-when';

    // ★ 文案库 / 标签库（发布时从所选库随机抽）
    function libSelect(kind, cur) {
      const s2 = document.createElement('select');
      s2.className = 'pc-sel';
      s2.style.maxWidth = '130px';
      const list = (window.__reviewLibs || {})[kind] || [];
      const o0 = document.createElement('option');
      o0.value = '';
      o0.textContent = kind === 'captions' ? '（文案库）' : '（标签库）';
      s2.appendChild(o0);
      list.forEach((n) => {
        const o = document.createElement('option');
        o.value = n;
        o.textContent = n;
        if (cur && cur === n) o.selected = true;
        s2.appendChild(o);
      });
      return s2;
    }
    // ★ 2026-11-13 用户要求：文案库 + 标签库**合并成一个品类选择**
    //   选「衣服」→ 自动用「衣服文案」+「穿搭标签」；选「食品」→ 食品那套。
    //   不再需要分别选两个库。
    const _libraries = window.__reviewLibs || {};
    const _caps = _libraries.captions || [];
    const _tags = _libraries.tags || [];
    const FAMILY = [
      {key: '衣服', kws: ['衣', '穿', '服装', '童装', '女装', '男装']},
      {key: '食品', kws: ['食', '吃', '美食', '零食', '酒']},
    ];
    function _familyOf(name) {
      for (const f of FAMILY) {
        if (f.kws.some((k) => String(name || '').indexOf(k) >= 0)) return f.key;
      }
      return String(name || '').replace(/(文案|标签|库)/g, '');
    }
    function _tagFor(capName) {
      const fam = _familyOf(capName);
      const hit = _tags.find((t) => _familyOf(t) === fam);
      return hit || _tags[0] || '';
    }
    const catSel = document.createElement('select');
    catSel.className = 'pc-sel rv-cat';
    catSel.style.maxWidth = 'none';
    catSel.style.width = '100%';
    catSel.title = '选一个品类：自动套用对应的文案库 + 标签库';
    {
      const o0 = document.createElement('option');
      o0.value = ''; o0.textContent = '（品类：文案+标签）';
      catSel.appendChild(o0);
      _caps.forEach((n) => {
        const o = document.createElement('option');
        o.value = n;
        o.textContent = n + ' + ' + (_tagFor(n) || '无标签库');
        if (it.caption_lib && it.caption_lib === n) o.selected = true;
        catSel.appendChild(o);
      });
    }
    // 隐藏字段：保持原有发布逻辑不变（publish 仍读 caption_lib / tag_lib）
    const capSel = document.createElement('input');
    capSel.type = 'hidden'; capSel.value = it.caption_lib || '';
    const tagSel = document.createElement('input');
    tagSel.type = 'hidden'; tagSel.value = it.tag_lib || '';
    // 选品类 → 同步两个隐藏字段
    const _syncFromCat = () => {
      const v = String(catSel.value || '');
      capSel.value = v;
      tagSel.value = v ? _tagFor(v) : '';
    };
    _syncFromCat();
    // 选完就存（刷新/重开页面不丢）
    const _saveFields = () => {
      try {
        api('/api/reviews/' + it.id + '/fields', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            publish_id: String(sel.value || ''),
            caption_lib: String(capSel.value || ''),
            tag_lib: String(tagSel.value || ''),
            delete_after: delAfterPublish(),
          }),
        });
      } catch (e) {}
    };
    sel.addEventListener('change', _saveFields);
    catSel.addEventListener('change', () => { _syncFromCat(); _saveFields(); });
    rowLib.appendChild(catSel);
    rowLib.appendChild(capSel);
    rowLib.appendChild(tagSel);
    box.appendChild(rowLib);

    // ★ 2026-11-04：时 / 分 用一个不换行的容器包住，永远在同一行
    const timeWrap = document.createElement('span');
    timeWrap.className = 'rv-time';
    const hh = document.createElement('input');
    hh.className = 'pc-num rv-hh'; hh.placeholder = '时'; hh.maxLength = 2;
    const mm = document.createElement('input');
    mm.className = 'pc-num rv-mm'; mm.placeholder = '分'; mm.maxLength = 2;
    timeWrap.appendChild(hh);
    timeWrap.appendChild(document.createTextNode(':'));
    timeWrap.appendChild(mm);
    row.appendChild(timeWrap);
    const hint = document.createElement('span');
    hint.className = 'pc-hint';
    hint.textContent = '不填=立即';
    row.appendChild(hint);

    const go = document.createElement('button');
    go.className = 'btn btn-primary btn-sm rv-pub';
    go.textContent = '发布';
    go.addEventListener('click', async () => {
      const pid = String(sel.value || '').trim();
      if (!pid) { toast('先选一个发布号', 'err'); return; }
      const h = String(hh.value || '').trim();
      const m = String(mm.value || '').trim();
      if (h) {
        const hv = parseInt(h, 10);
        const mv = parseInt(m || '0', 10);
        if (!isFinite(hv) || hv < 0 || hv > 23) { toast('小时要 0~23', 'err'); return; }
        if (!isFinite(mv) || mv < 0 || mv > 59) { toast('分钟要 0~59', 'err'); return; }
      }
      go.disabled = true;
      go.textContent = '提交…';
      try {
        const r = await api('/api/reviews/' + it.id + '/publish', {
          method: 'POST',
          body: JSON.stringify({
            publish_id: pid,
            hour: h === '' ? null : h,
            minute: m === '' ? null : m,
            caption_lib: String(capSel.value || ''),
            tag_lib: String(tagSel.value || ''),
            delete_after: delAfterPublish(),
          }),
        });
        if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
        toast(h ? ('已安排 ' + h + ':' + (m || '00') + ' 发到这个号') : '已开始发布', 'ok');
        hh.value = ''; mm.value = '';
        refresh(true);
      } catch (e) {
        toast('发布失败：' + (e.message || e), 'err');
      } finally {
        go.disabled = false;
        go.textContent = '发布';
      }
    });
    row.appendChild(go);
    box.appendChild(row);

    const row2 = document.createElement('div');
    row2.className = 'rv-row';
    const again = document.createElement('button');
    again.className = 'btn btn-ghost btn-sm';
    again.textContent = '＋ 再加一个号发';
    again.addEventListener('click', () => {
      const extra = document.createElement('div');
      extra.className = 'rv-row';
      const sel2 = pubOptions('');
      const h2 = document.createElement('input');
      h2.className = 'pc-num'; h2.placeholder = '时'; h2.maxLength = 2;
      const m2 = document.createElement('input');
      m2.className = 'pc-num'; m2.placeholder = '分'; m2.maxLength = 2;
      const b2 = document.createElement('button');
      b2.className = 'btn btn-primary btn-sm';
      b2.textContent = '发这个号';
      b2.addEventListener('click', async () => {
        const pid = String(sel2.value || '').trim();
        if (!pid) { toast('先选发布号', 'err'); return; }
        b2.disabled = true;
        try {
          const r = await api('/api/reviews/' + it.id + '/publish', {
            method: 'POST',
            body: JSON.stringify({
              publish_id: pid,
              hour: h2.value === '' ? null : h2.value,
              minute: m2.value === '' ? null : m2.value,
            }),
          });
          if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
          toast('已提交到这个号', 'ok');
          refresh(true);
        } catch (e) {
          toast('失败：' + (e.message || e), 'err');
        } finally {
          b2.disabled = false;
        }
      });
      extra.appendChild(sel2);
      extra.appendChild(h2);
      extra.appendChild(document.createTextNode(':'));
      extra.appendChild(m2);
      extra.appendChild(b2);
      row2.parentNode.insertBefore(extra, row2.nextSibling);
    });
    row2.appendChild(again);

    const del = document.createElement('button');
    del.className = 'btn btn-ghost btn-sm';
    del.textContent = '取消发布（删除视频）';
    del.addEventListener('click', async () => {
      if (!confirm('取消并删除这条视频？（正在发布的任务会一起停掉）')) return;
      try {
        const r = await api('/api/reviews/' + it.id + '/cancel', {method: 'POST'});
        toast('已取消' + (r && r.stopped ? ('，停掉 ' + r.stopped + ' 个任务') : ''), 'ok');
        refresh(true);
      } catch (e) { toast('取消失败：' + (e.message || e), 'err'); }
    });
    row2.appendChild(del);
    box.appendChild(row2);

    return {box};
  }

  /* ---------- 关键：原地更新，绝不重建正在看的卡片 ---------- */
  async function refresh(force) {
    const list = $('rvList');
    if (!list) return;
    if (!force && _playing > 0) return;      // 有视频在播 → 这次跳过

    let items = [], pubs = [];
    try {
      try {
        const lb = await api('/api/libraries');
        window.__reviewLibs = {captions: (lb && lb.captions) || [],
                               tags: (lb && lb.tags) || []};
      } catch (e) {}
      const d = await api('/api/reviews');
      items = (d && d.items) || [];
      pubs = (d && d.pubs) || [];
    } catch (e) {
      items = [];
    }
    if (pubs.length || !(window.__reviewPubs || []).length) {
      window.__reviewPubs = pubs;
    }

    const seen = new Set();
    let _added = false;
    items.forEach((it, idx) => {
      seen.add(it.id);
      let node = _nodes.get(it.id);
      if (!node) {
        node = makeCard(it);
        _nodes.set(it.id, node);
        // ★ 2026-11-05：新视频直接插到**最前面**（列表本身就是按时间倒序回来的）
        if (idx === 0 || list.childElementCount === 0) {
          list.insertBefore(node.box, list.firstElementChild);
        } else {
          list.appendChild(node.box);
        }
        _added = true;
      }
      renderHist(node.box, it);
    });

    // ★ 顺序校正：DOM 顺序必须和 items 顺序一致（最新的在最上面）
    if (_added || list.childElementCount !== items.length) {
      items.forEach((it) => {
        const nd = _nodes.get(it.id);
        if (nd && nd.box.parentNode === list) list.appendChild(nd.box);
      });
    }

    _nodes.forEach((node, id) => {
      if (!seen.has(id)) {
        try { node.box.remove(); } catch (e) {}
        _nodes.delete(id);
      }
    });

    const empty = $('rvEmpty');
    if (empty) empty.classList.toggle('hidden', items.length > 0);
    const badge = $('navReviewBadge');
    if (badge) {
      badge.textContent = String(items.length);
      badge.classList.toggle('hidden', items.length === 0);
    }
  }

  function start() {
    refresh(true);
    if (_timer) clearInterval(_timer);
    _timer = setInterval(() => {
      const v = $('viewReviews');
      if (!v || !v.classList.contains('is-active')) return;
      refresh(false);                       // 播放中自动跳过
    }, 5000);
  }

  function hostFor() {
    const ref = $('viewPickcart') || $('viewFangpin') || $('viewConsole');
    return ref ? ref.parentElement : document.body;
  }

  function show() {
    const me = $('viewReviews');
    if (!me) return;
    const host = hostFor();
    if (host && me.parentElement !== host) {
      try { host.appendChild(me); } catch (e) {}
    }
    if (typeof window.switchView === 'function') {
      try { window.switchView('reviews'); } catch (e) {}
    }
    me.removeAttribute('hidden');
    me.classList.add('is-active');
    me.style.display = '';
    document.querySelectorAll('.nav-btn').forEach((b) => {
      b.classList.toggle('is-active', b.dataset.view === 'reviews');
    });
    start();
  }

  function hideIfLeaving(ev) {
    const btn = ev.currentTarget;
    const me = $('viewReviews');
    if (!me) return;
    if (btn && btn.dataset && btn.dataset.view !== 'reviews') {
      me.classList.remove('is-active');
      me.style.display = 'none';
    }
  }

  window.reviewLoad = () => refresh(true);
  window.reviewStart = start;
  window.reviewShow = show;

  function bindNav() {
    const nav = $('navReviews');
    if (nav && !nav._bound) {
      nav._bound = true;
      nav.addEventListener('click', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        show();
      });
    }
    document.querySelectorAll('.nav-btn').forEach((b) => {
      if (b._leaveBound) return;
      b._leaveBound = true;
      b.addEventListener('click', hideIfLeaving);
    });
    const rf = $('rvRefresh');
    if (rf && !rf._bound) {
      rf._bound = true;
      rf.addEventListener('click', () => refresh(true));
    }
  }

  document.addEventListener('DOMContentLoaded', bindNav);
  if (document.readyState !== 'loading') bindNav();
})();

/* ★ 2026-11-11：审核台右上角「发布成功后删除该视频与文件」（默认不勾） */
function delAfterPublish() {
  const cb = document.getElementById('rvDeleteAfter');
  return !!(cb && cb.checked);
}
function _initDelAfter() {
  const cb = document.getElementById('rvDeleteAfter');
  if (!cb || cb.__bound) return;
  cb.__bound = true;
  try {
    cb.checked = localStorage.getItem('rv_delete_after') === '1';
  } catch (e) {}
  cb.addEventListener('change', () => {
    try { localStorage.setItem('rv_delete_after', cb.checked ? '1' : '0'); } catch (e) {}
  });
}
document.addEventListener('DOMContentLoaded', _initDelAfter);
setInterval(_initDelAfter, 1500);

