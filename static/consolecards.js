/* 控制台右侧：把原来一整块「作品内容」拆成多张卡片
 *
 * 只是把现有的 DOM 节点**搬到新的卡片容器里**（节点本身不动，事件/绑定都保留），
 * 所以发布逻辑、字段 id 全部不变。
 *
 *   卡片① 作品素材：类型切换 / 上传区 / 文件列表 / 最近上传 / AI 文案
 *   卡片② 文案：    标题 / 描述 / 话题标签
 *   卡片③ 发布设置：购物车链接 / 封面 / 背景音乐 / 其它
 */
(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }

  var A_SEL = ['#typeTabs', '#dropzone', '#fileList', '#uploadBar', '#recentWrap', '.ai-copy-bar'];
  var B_IDS = ['titleInput', 'captionInput', 'tagBox'];

  function hasAny(el, sels) {
    for (var i = 0; i < sels.length; i++) {
      if (el.matches && el.matches(sels[i])) return true;
    }
    return false;
  }

  function hasId(el, ids) {
    for (var i = 0; i < ids.length; i++) {
      if (el.querySelector && el.querySelector('#' + ids[i])) return true;
    }
    return false;
  }

  function makeCard(title, sub) {
    var card = document.createElement('section');
    card.className = 'panel cons-card';
    var head = document.createElement('div');
    head.className = 'panel-head';
    var h = document.createElement('h2');
    h.textContent = title;
    head.appendChild(h);
    if (sub) {
      var s = document.createElement('span');
      s.className = 'head-hint';
      s.textContent = sub;
      head.appendChild(s);
    }
    var body = document.createElement('div');
    body.className = 'cons-card-body';
    card.appendChild(head);
    card.appendChild(body);
    return {card: card, body: body};
  }

  function run() {
    var ed = document.querySelector('#viewConsole .panel-editor');
    if (!ed || ed.dataset.consCards === '1') return;

    var col = ed.parentNode;
    var kids = Array.prototype.slice.call(ed.children);
    var oldHead = ed.querySelector(':scope > .panel-head');

    // 分类
    var gA = [], gB = [], gC = [], gD = [];
    kids.forEach(function (el) {
      if (el === oldHead) return;
      if (hasAny(el, A_SEL)) { gA.push(el); return; }
      if (hasId(el, B_IDS)) { gB.push(el); return; }
      if (hasId(el, ['musicBox', 'musicMode'])) { gD.push(el); return; }
      gC.push(el);
    });
    if (!gA.length && !gB.length && !gC.length) return;

    var typeHint = oldHead ? oldHead.querySelector('#typeHint') : null;

    var cA = makeCard('作品素材', typeHint ? typeHint.textContent : '');
    var cB = makeCard('文案', '标题 · 描述 · 话题标签');
    var cC = makeCard('购物车与封面', '商品链接 · 封面');
    var cD = makeCard('背景音乐', '可选');

    // 保持原顺序：素材 → 文案 → 发布设置 → 其它（按钮行等）
    ed.dataset.consCards = '1';
    ed.className = 'cons-stack';
    ed.innerHTML = '';

    gA.forEach(function (el) { cA.body.appendChild(el); });
    gB.forEach(function (el) { cB.body.appendChild(el); });
    gC.forEach(function (el) { cC.body.appendChild(el); });
    gD.forEach(function (el) { cD.body.appendChild(el); });

    ed.appendChild(cA.card);
    ed.appendChild(cB.card);
    ed.appendChild(cC.card);
    if (gD.length) ed.appendChild(cD.card);
  }

  function boot() {
    try { run(); } catch (e) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
  [300, 1000, 2500].forEach(function (ms) { setTimeout(boot, ms); });
  window.ConsoleCards = {refresh: boot};
})();
