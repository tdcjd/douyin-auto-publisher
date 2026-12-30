/* 豆包「为你推荐」防误触守卫 v2（2026-11-17 重写）
 *
 * 上一版的问题（用户实测：上传图片/提示词全废、还是点到推荐词条）：
 *   · 把"输入框上方一大片容器"整个 visibility:hidden，
 *     结果连输入框/工具栏一起隐藏 → Playwright 点不到 ＋、也聚焦不了输入框
 *   · 隐藏后又没有真正拦住 JS 合成点击 → 仍然会触发词条
 *
 * v2 原则：**只标记词条本身，绝不隐藏任何父容器、绝不改 visibility**
 *   ① 只给"输入框上方那一排可点的小块（词条）"打标记 data-dsh-sug="1"
 *   ② 只把这些小块自己设成 pointer-events:none（不影响布局、不影响工具栏）
 *   ③ 捕获阶段拦 click/mousedown/pointerdown，命中标记就阻断并记账
 *   ④ 明确排除：输入框、发送按钮、上传按钮、任何包含 input/textarea/
 *      contenteditable 的元素、任何按钮（<button>/role=button 带图标）
 */
(function () {
  if (window.__dshGuardInstalled) {
    try { window.__dshGuardRefresh && window.__dshGuardRefresh(); } catch (e) {}
    return;
  }
  window.__dshGuardInstalled = true;
  window.__dshBlocked = window.__dshBlocked || [];

  function norm(s) { return (s || '').replace(/\s+/g, ''); }

  function vis(el) {
    if (!el) return false;
    var r = el.getBoundingClientRect();
    if (r.width < 20 || r.height < 12) return false;
    var st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' &&
           parseFloat(st.opacity || '1') > 0.15;
  }

  function inputEl() {
    var el = document.querySelector('div[contenteditable="true"]');
    if (el && vis(el)) return el;
    el = document.querySelector('textarea');
    if (el && vis(el)) return el;
    return null;
  }

  /* 是否是"绝对不能碰"的元素（输入区/发送/上传/按钮） */
  function isProtected(el, inp) {
    if (!el) return true;
    if (inp && (el === inp || el.contains(inp) || inp.contains(el))) return true;
    if (el.isContentEditable) return true;
    var tag = (el.tagName || '').toUpperCase();
    if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (el.querySelector && el.querySelector('button,input,textarea,select,[contenteditable="true"]')) return true;
    try {
      if (el.closest('button,a,input,textarea,[role="button"]')) return true;
      if (el.closest('form')) return false;
    } catch (e) {}
    return false;
  }

  /* 找词条：输入框正上方、可点、短文字、无图标无输入控件 */
  function findChips() {
    var inp = inputEl();
    if (!inp) return [];
    var ir = inp.getBoundingClientRect();
    var out = [];
    var nodes = document.querySelectorAll('div,span,p,li');
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (el.dataset && el.dataset.dshSug === '1') { out.push(el); continue; }
      if (!vis(el)) continue;
      var r = el.getBoundingClientRect();
      // 必须在输入框"上方"一段范围内，且是横向小条
      if (r.bottom > ir.top - 2) continue;
      if (r.top < ir.top - 380) continue;
      if (r.width < 60 || r.width > 560) continue;
      if (r.height < 16 || r.height > 130) continue;
      var t = norm(el.innerText || el.textContent || '');
      if (t.length < 3 || t.length > 60) continue;
      try { if (getComputedStyle(el).cursor !== 'pointer') continue; } catch (e) { continue; }
      if (el.querySelector('svg,img')) continue;         // 带图标的按钮不是词条
      if (isProtected(el, inp)) continue;
      // 子元素不能有很长的文字（避免整段容器被当词条）
      var kids = el.children;
      var longKid = false;
      for (var k = 0; k < kids.length; k++) {
        if (norm(kids[k].innerText || '').length > 80) { longKid = true; break; }
      }
      if (longKid) continue;
      out.push(el);
    }
    return out;
  }

  /* 把词条所在的"行容器"也标记上（只禁指针，不隐藏）。
     为什么：只禁词条自身时，点击会"穿透"到父容器，
     而豆包有些版本把选择逻辑挂在父容器上 → 看起来还是点到了。 */
  function markRows(chips, inp) {
    var n = 0;
    var ir = inp.getBoundingClientRect();
    for (var i = 0; i < chips.length; i++) {
      var el = chips[i];
      for (var up = 0; up < 3 && el; up++) {
        el = el.parentElement;
        if (!el || el === document.body) break;
        try {
          if (el.querySelector('button,input,textarea,select,[contenteditable="true"]')) break;
          if (el.isContentEditable) break;
          var r = el.getBoundingClientRect();
          if (r.height > 240 || r.bottom > ir.top - 2) break;
          if (r.width < 120) break;
          el.dataset.dshSug = '1';
          el.style.setProperty('pointer-events', 'none', 'important');
          n++;
        } catch (e) { break; }
      }
    }
    return n;
  }

  function mark() {
    var chips = findChips();
    var n = 0;
    try {
      var inp0 = inputEl();
      if (inp0) markRows(chips, inp0);
    } catch (e) {}
    for (var i = 0; i < chips.length; i++) {
      var el = chips[i];
      try {
        if (!el.dataset.dshSug) el.dataset.dshSug = '1';
        // 只动自己，不动父容器；不隐藏、不改布局
        el.style.setProperty('pointer-events', 'none', 'important');
        n++;
      } catch (e) {}
    }
    window.__dshSugCount = n;
    return n;
  }

  function block(e) {
    try {
      var t = e.target;
      if (!t || !t.closest) return;
      var box = t.closest('[data-dsh-sug="1"]');
      if (!box) return;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      var txt = norm(t.innerText || t.textContent || '').slice(0, 24);
      if (txt) window.__dshBlocked.push(txt);
      if (window.__dshBlocked.length > 50) window.__dshBlocked.shift();
    } catch (err) {}
  }
  document.addEventListener('click', block, true);
  document.addEventListener('mousedown', block, true);
  document.addEventListener('pointerdown', block, true);

  window.__dshGuardRefresh = mark;

  try { setInterval(function () { try { mark(); } catch (e) {} }, 700); } catch (e) {}
  try {
    var mo = new MutationObserver(function () { try { mark(); } catch (e) {} });
    mo.observe(document.body, { childList: true, subtree: true });
  } catch (e) {}
  try { mark(); } catch (e) {}
})();
