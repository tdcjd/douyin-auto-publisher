/* ==========================================================================
   选品页 —— 抓热销商品 / 定时抓取 / 一键运行（截图 → 豆包生成 → 发布）

   说明几个「不能踩」的点（跟 app.js 共存）：
   * app.js 的 switchView / tick 是**函数声明**（挂在 window 上），
     所以这里用 window.switchView = ... 包一层就能接管，不用改 app.js
   * app.js 的 post / toast / api 是顶层 const / function，
     直接当全局用即可，**绝对不能在这里重新声明**（会 SyntaxError），
     所以整个文件包在 IIFE 里，内部变量都带 P_ 前缀
   ========================================================================== */
(function () {
  'use strict';

  /* ---------------- 页面状态 ---------------- */
  const P = {
    schedule: {},    // 定时设置
    accounts: [],    // 可选账号
    sets: [],        // 历史批次
    set: null,       // 当前展示的批次
    running: false,  // 选品任务在跑？
    progress: 0,     // 0~100
    wasRunning: false,
    menuItem: null,  // 菜单当前对应的商品
    ready: false,
    /** 排序方式：'' = 都不勾（按页面默认顺序抓，相当于随机） */
    sortBy: '',
    /** 批量一键发布：已勾选商品的序号（对应 P.set.items 的下标） */
    sel: new Set(),
  };

  /** 排序方式的候选项（跟界面上那 4 个复选框一一对应） */
  const SORT_LABELS = {
    sales: '销量', commission: '佣金率', price: '售价', creators: '月带货达人数',
  };

  const DOUBAO_DEFAULT = '展示商品细节，自然微动作，10秒，竖版9:16';

  const el = (id) => document.getElementById(id);

  /* ---------------- 小工具 ---------------- */
  function fmtNum(n) {
    if (n === null || n === undefined || n === '') return '';
    const v = Number(n);
    if (!isFinite(v)) return String(n);
    if (Math.abs(v) >= 10000) return (v / 10000).toFixed(2).replace(/\.?0+$/, '') + '万';
    return String(Math.round(v * 100) / 100);
  }

  /** 建元素：h('div', 'cls', '文字') */
  function h(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  /**
   * 商品图地址。
   *
   * 后端可能给两种值：
   *   · 完整网址 / 站内绝对路径（老数据）  -> 原样放行
   *   · 纯文件名，如 "card_1_ab12cd.png"   -> 拼成 /picks-img/<文件名>
   *
   * ⚠ 这里踩过一次坑：接口契约里写的是 "data/picks/img/xxx.jpg"，
   * 但真正服务图片的路由是 `/picks-img/<文件名>`（app.py 里只取 basename）。
   * 直接把这个相对路径丢给 img.src 会被浏览器解析成
   * http://127.0.0.1:5000/data/picks/img/xxx.jpg —— 404，图全挂。
   * 所以统一转成 /picks-img/xxx.jpg，后端无论给哪种写法都能显示。
   */
  
  /** 按教程的判断结果：一行结论 + 教程要看的那几个数字 */
  function judgeHtml(it) {
    const tag = (it && it.pick_tag) || '';
    if (!tag) return '';
    const key = (it && it.pick_key) || '';
    // 颜色：推荐=绿、观察=黄、别碰=灰
    let cls = 'pick-judge-mid';
    if (key === 'pre_hot' || key === 'follow_now') cls = 'pick-judge-good';
    else if (key === 'follow') cls = 'pick-judge-good';
    else if (key === 'skip_low' || key === 'skip_curve_down') cls = 'pick-judge-bad';
    else if (key === 'hot_fierce') cls = 'pick-judge-warn';
    const d = (it && it.pick_data) || {};
    const bits = [];
    if (d['销量'] || d['已售']) bits.push('销量 ' + (d['销量'] || d['已售']));
    if (d['带货人数']) bits.push('带货人数 ' + d['带货人数']);
    if (d['下单转化率']) bits.push('转化 ' + d['下单转化率']);
    if (d['出单达人数']) bits.push('出单达人 ' + d['出单达人数']);
    if (d['好评率']) bits.push('好评 ' + d['好评率']);
    bits.push(d['有曲线图'] ? ('有曲线' + (d['曲线'] ? '（' + ({up:'上升',down:'向下',flat:'平'}[d['曲线']] || d['曲线']) + '）' : '')) : '没有曲线');
    return '<div class="pick-judge ' + cls + '" title="' + String(it.pick_why || '').replace(/"/g, '') + '">' +
      '<b>' + tag + '</b>' +
      '<span class="pick-judge-nums">' + bits.join(' · ') + '</span>' +
      '</div>';
  }

function imgSrc(item) {
    // 新字段优先（后端截图后放的是相对文件名），老字段兜底
    const raw = (item && (item.image_url || item.image)) || '';
    const s = String(raw).trim();
    if (!s) return '';
    if (/^(https?:)?\/\//i.test(s) || s.charAt(0) === '/') return s;
    // 只是个文件名 —— 现在截图会存进**素材库**（/uploads/），
    // 但老数据还在 /picks-img/，所以先试素材库、挂了再退老的（见 imgFallback）。
    const base = baseName(s);
    return base ? '/uploads/' + encodeURIComponent(base) : '';
  }

  /** 文件名（去掉目录部分） */
  function baseName(s) {
    return String(s || '').replace(/\\/g, '/').split('/').pop() || '';
  }

  /**
   * 图的**备选地址**：老的 /picks-img/。
   *
   * 为什么需要：截图现在存素材库（/uploads/），但以前抓的数据在 /picks-img/。
   * 光看文件名分不出是哪种，所以第一个 404 就换成另一个（见 card 里的 error 处理）。
   * 完整 http 地址或带目录的路径不需要备选。
   */
  function imgFallback(item) {
    const raw = (item && (item.image_url || item.image)) || '';
    const s = String(raw).trim();
    if (!s) return '';
    if (/^(https?:)?\/\//i.test(s) || s.charAt(0) === '/') return '';
    const base = baseName(s);
    return base ? '/picks-img/' + encodeURIComponent(base) : '';
  }

  /**
   * 没有图/图挂了时显示的占位图标（内联 SVG）。
   *
   * 为什么不用 emoji（以前是 🛍）：emoji 在不同系统/字体下长得不一样，
   * 有的还会被渲染成彩色方块，跟"干净的灰底占位"完全不搭。
   * 内联 SVG 用 currentColor，跟着主题变量走，三主题都协调。
   */
  function placeholderIcon() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.6');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    // 一个购物袋：袋身 + 提手
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M6 8h12l-1 11.2a1.5 1.5 0 0 1-1.5 1.3H8.5A1.5 1.5 0 0 1 7 19.2Z');
    const handle = document.createElementNS(ns, 'path');
    handle.setAttribute('d', 'M9.2 8V6.4a2.8 2.8 0 0 1 5.6 0V8');
    svg.appendChild(path);
    svg.appendChild(handle);
    return svg;
  }

  /** 把某个缩略图切成"没有图"的占位状态 */
  function setNoImg(thumb) {
    if (!thumb) return;
    const old = thumb.querySelector('img');
    if (old) old.remove();
    thumb.classList.add('noimg');
    if (!thumb.querySelector('svg')) {
      // 插在排名徽标之前，别把 #1 那个角标顶掉
      thumb.insertBefore(placeholderIcon(), thumb.firstChild);
    }
  }

  /** 「到手价 ¥39.9」这种小片段 */
  function num(label, value, cls) {
    const s = h('span', 'pick-num' + (cls ? ' ' + cls : ''));
    s.appendChild(h('i', null, label));
    s.appendChild(h('b', null, value));
    return s;
  }

  /* ======================================================================
     渲染
     ====================================================================== */

  /** 账号下拉：只列百应号 */
  /** 需求2：抖音号下拉（只列账号库里可操控的抖音号） */
  function renderDouyinAccounts() {
    const sel = el('pickDouyinAcc');
    if (!sel) return;
    const keep = sel.value;
    const all = P.accounts || [];
    let list = all.filter((a) => a.is_douyin);
    if (!list.length) {
      list = all.filter((a) => (a.roles || []).indexOf('douyin') >= 0);
    }
    sel.innerHTML = '';
    if (!list.length) {
      const o = h('option', null, '（账号库里还没有抖音号）');
      o.value = '';
      sel.appendChild(o);
      return;
    }
    list.forEach((a) => {
      const o = h('option', null, a.name);
      o.value = a.id;
      sel.appendChild(o);
    });
    if (keep && list.some((a) => a.id === keep)) sel.value = keep;
    else sel.value = list[0].id;
  }

  /** 需求2：来源页签（关键词 / 抖音号） */
  const PICK_KIND_TIP = {
    keyword: '用百应号按品类搜热销商品',
    douyin: '用你选的抖音号，去目标号的作品里抓购物车商品',
  };

  function switchPickKind(kind) {
    P.kind = (kind === 'douyin') ? 'douyin' : 'keyword';
    document.querySelectorAll('.pick-kind-btn').forEach((b) => {
      b.classList.toggle('on', b.dataset.kind === P.kind);
    });
    const kw = el('pickBarKeyword');
    const dy = el('pickBarDouyin');
    if (kw) kw.style.display = (P.kind === 'keyword') ? '' : 'none';
    if (dy) dy.style.display = (P.kind === 'douyin') ? '' : 'none';
    const tip = el('pickKindTip');
    if (tip) tip.textContent = PICK_KIND_TIP[P.kind];
    renderDouyinAccounts();
  }

  function renderAccounts() {
    const sel = el('pickAccount');
    if (!sel) return;
    const keep = sel.value;
    const all = P.accounts || [];
    // 按约定只列百应号；万一后端没带 is_buyin 标记，就退回全部，别让下拉空着
    const buyins = all.filter((a) => a.is_buyin);
    const list = buyins.length ? buyins : all;
    sel.innerHTML = '';
    if (!list.length) {
      const o = h('option', null, '（账号库里还没有百应号）');
      o.value = '';
      sel.appendChild(o);
      return;
    }
    list.forEach((a) => {
      const o = h('option', null, a.name);
      o.value = a.id;
      o.title = a.is_buyin === false ? '这个号不是百应号' : '百应号';
      sel.appendChild(o);
    });
    if (keep && list.some((a) => a.id === keep)) sel.value = keep;
    else sel.value = list[0].id;
  }

  /**
   * 排序方式。
   *
   * 后端一次只按一种维度排，所以这组复选框做成**单选语义**：
   * 勾一个会自动取消其他；再点已勾的那个就是取消（变成"都不勾"）。
   * 都不勾 = 不点排序，按页面默认顺序抓（相当于随机）。
   */
  function renderSort() {
    const boxes = document.querySelectorAll('.pick-sort-cb');
    boxes.forEach((cb) => { cb.checked = (cb.value === P.sortBy); });
    const note = el('pickSortNote');
    if (note) {
      note.textContent = P.sortBy
        ? ('按「' + (SORT_LABELS[P.sortBy] || P.sortBy) + '」排序')
        : '都不勾 = 按页面默认顺序抓（相当于随机）';
      note.classList.toggle('is-random', !P.sortBy);
    }
  }

  function bindSort() {
    const box = el('pickSortOpts');
    if (!box || box.__sortBound) return;
    box.__sortBound = true;
    box.addEventListener('change', (ev) => {
      const cb = ev.target.closest('.pick-sort-cb');
      if (!cb) return;
      // 点已勾的那个 -> 取消（都不勾）；否则换成它
      P.sortBy = cb.checked ? cb.value : '';
      renderSort();
    });
  }

  /** 批次标签上显示的排序后缀：有排序标那个，没有标「随机」 */
  function sortSuffix(set) {
    if (!set) return '';
    const k = (set.sort_by || '').trim();
    return k ? (SORT_LABELS[k] || k) : '随机';
  }

  /** 历史批次小标签 */
  function renderSets() {
    const box = el('pickSets');
    if (!box) return;
    const sets = P.sets || [];
    box.innerHTML = '';
    if (!sets.length) return;
    const curId = P.set && P.set.id;
    sets.forEach((s) => {
      const b = h('button', 'pick-set' + (s.id === curId ? ' on' : ''),
                  (s.source === 'auto' ? '⏰ ' : '') + (s.prompt || s.id) +
                  ' · ' + sortSuffix(s) + ' · ' + (s.count || 0));
      b.title = (s.created_at || '') + ' · ' + (s.count || 0) + ' 个 · ' +
                '排序：' + sortSuffix(s) +
                (s.source === 'auto' ? ' · 定时抓的' : '');
      b.addEventListener('click', () => loadSet(s.id));

      // ---- 删除这一批的小 ✕ ----
      // 用 span 而不是 button：button 里面不能再套 button（HTML 不允许），
      // 而且 span 能完整继承 .pick-set 的配色，不会破坏已有的对比度修正。
      const x = h('span', 'pick-set-x', '✕');
      x.title = '删除这一批（' + (s.count || 0) + ' 个商品）';
      x.setAttribute('role', 'button');
      x.setAttribute('aria-label', '删除这一批');
      x.tabIndex = 0;
      const fire = (ev) => {
        // ⚠ 一定要拦住冒泡，不然点 ✕ 会顺带把这一批切到当前，白闪一下
        ev.stopPropagation();
        ev.preventDefault();
        askDeleteSet(s);
      };
      x.addEventListener('click', fire);
      x.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') fire(ev);
      });
      // 在 ✕ 上按下鼠标也别让按钮拿到焦点/触发点击
      x.addEventListener('mousedown', (ev) => ev.stopPropagation());
      b.appendChild(x);

      box.appendChild(b);
    });
  }

  /**
   * 删一批之前先问一句。
   *
   * 用户删掉的是抓了半天的心血，所以文案里要说清**删的是哪一批、有多少个**，
   * 光写「确定删除吗」用户根本不知道自己点中了哪个。
   */
  function askDeleteSet(s) {
    const name = s.prompt || s.id || '这一批';
    const n = s.count || 0;
    const ok = window.confirm(
      '确定删除「' + name + '」这一批吗？\n\n' +
      '里面有 ' + n + ' 个商品，删了不能恢复。'
    );
    if (!ok) return;
    doDeleteSet(s.id);
  }

  /** 真的去删，删完刷新列表 */
  async function doDeleteSet(id) {
    try {
      const d = await post('/api/picks/delete', { set: id });
      toast(d.message || '已删除这一批', 'ok');
      P.sets = d.sets || [];

      // 删掉的正好是当前正在看的那批 -> 自动切到剩下的第一批；
      // 一批都不剩就回到空状态（renderAll 会把 pickEmpty 露出来）
      const wasCurrent = !!(P.set && P.set.id === id);
      if (wasCurrent) {
        P.set = null;
        const first = P.sets[0];
        if (first) {
          await loadSet(first.id);   // loadSet 内部会重画
          renderSets();              // 顺便把标签的选中态刷新
          return;
        }
      }
      renderAll();
    } catch (e) {
      // 后端拒绝（比如这批正在被抓取）时，把真实原因原样说出来，别吞掉
      toast('删除失败：' + e.message, 'err');
    }
  }

  /** 一张商品卡片 */
  /** 当前筛选：all / good / pre / watch / bad */
  var _pickFilter = 'all';
  /** 当前密度：3 / 4 / 5 列 */
  var _pickCols = 4;
  /** 当前排序：rank（按销量，默认）/ earn（按佣金） */
  var _pickSort = 'rank';

  /** 结论分类 —— 用来筛选 */
  function judgeGroup(it) {
    var k = (it && it.pick_key) || '';
    if (k === 'pre_hot') return 'pre';
    if (k === 'follow_now' || k === 'follow') return 'good';
    if (k === 'hot_fierce') return 'watch';
    if (k === 'skip_low' || k === 'skip_curve_down') return 'bad';
    return 'watch';
  }

  /** 结论标签（图上那条彩色角标） */
  function judgeChip(it) {
    var tag = (it && it.pick_tag) || '';
    if (!tag) return null;
    var g = judgeGroup(it);
    var cls = g === 'good' ? 'good' : (g === 'pre' ? 'pre'
              : (g === 'bad' ? 'bad' : 'watch'));
    var d = h('div', 'pick-chip pick-chip-' + cls, tag);
    d.title = (it && it.pick_why) || '';
    return d;
  }

  /** 悬停浮层里的那几行数字 */
  function hoverNums(it) {
    var d = (it && it.pick_data) || {};
    var box = h('div', 'pick-hover-nums');
    function row(k, v) {
      if (!v) return;
      var r = h('div', 'pick-hover-row');
      r.appendChild(h('span', 'k', k));
      r.appendChild(h('span', 'v', String(v)));
      box.appendChild(r);
    }
    row('销量', d['销量'] || d['已售'] || it.sales || '');
    row('带货人数', d['带货人数']);
    row('转化率', d['下单转化率']);
    row('出单达人', d['出单达人数']);
    row('好评率', d['好评率']);
    row('佣金率', it.commission_rate !== undefined && it.commission_rate !== null
        ? fmtNum(it.commission_rate) + '%' : '');
    row('赚', it.commission_amount !== undefined && it.commission_amount !== null
        ? '¥' + fmtNum(it.commission_amount) : '');
    var curveWord = { up: '上升', down: '向下', flat: '平' }[d['曲线']] || d['曲线'];
    row('曲线', d['有曲线图'] ? ('有' + (curveWord ? '·' + curveWord : '')) : '没有');
    return box;
  }

  /** 一张商品卡：图为主，信息悬停才出 */
  function card(item, idx) {
    var c = h('div', 'pick-card pick-card-wall');

    // ---------- 图片区（统一 3:4） ----------
    var thumb = h('div', 'pick-thumb');
    var src = imgSrc(item);
    if (src) {
      var img = document.createElement('img');
      img.src = src;
      img.alt = item.title || '';
      img.loading = 'lazy';
      img.decoding = 'async';
      var fb = imgFallback(item);
      img.addEventListener('error', function () {
        if (fb && !img.dataset.triedFb) {
          img.dataset.triedFb = '1';
          img.src = fb;
          return;
        }
        setNoImg(thumb);
      });
      // 点图放大
      img.addEventListener('click', function (ev) {
        ev.stopPropagation();
        openLightbox(item);
      });
      img.title = '点一下看大图';
      thumb.appendChild(img);
    } else {
      setNoImg(thumb);
    }

    // ★ 批量勾选框（左上角）
    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'pick-sel-cb';
    cb.dataset.idx = String(idx);
    cb.checked = P.sel.has(idx);
    cb.title = '勾选后可以「批量一键发布」';
    cb.addEventListener('click', function (ev) { ev.stopPropagation(); });
    cb.addEventListener('change', function (ev) {
      ev.stopPropagation();
      if (cb.checked) P.sel.add(idx); else P.sel.delete(idx);
      renderBatchBar();
    });
    thumb.appendChild(cb);
    if (cb.checked) c.classList.add('is-selected');

    // 序号角标
    var rank = h('span', 'pick-rank' + (idx < 3 ? ' top' : ''), '#' + (idx + 1));
    rank.title = '按销量排第 ' + (idx + 1) + ' 名';
    thumb.appendChild(rank);

    // 结论角标压在图底
    var chip = judgeChip(item);
    if (chip) thumb.appendChild(chip);

    // 悬停浮层
    var hover = h('div', 'pick-hover');
    var ht = h('div', 'pick-hover-title', item.title || '（无标题）');
    hover.appendChild(ht);
    hover.appendChild(hoverNums(item));

    var acts = h('div', 'pick-acts');
    var bCopy = h('button', 'pick-act pick-act-copy', '📋 复制链接');
    bCopy.type = 'button';
    bCopy.dataset.act = 'copy-link';
    bCopy.dataset.idx = String(idx);
    bCopy.title = '把这个商品的链接复制到剪贴板';
    var bPub = h('button', 'pick-act pick-act-pub', '🚀 一键发布');
    bPub.type = 'button';
    bPub.dataset.act = 'publish';
    bPub.dataset.idx = String(idx);
    bPub.title = '跳到一键成片，新增一组并填好这个商品的链接';
    if (!(item && item.url)) {
      bCopy.classList.add('is-off');
      bPub.classList.add('is-off');
      bPub.title = '这个商品还没拿到链接';
    }
    acts.appendChild(bCopy);
    acts.appendChild(bPub);
    hover.appendChild(acts);

    thumb.appendChild(hover);
    c.appendChild(thumb);

    // ---------- 图下面：只留价格 ----------
    var foot = h('div', 'pick-foot');
    if (item.price !== null && item.price !== undefined) {
      foot.appendChild(h('span', 'pick-price', '¥' + fmtNum(item.price)));
    } else {
      foot.appendChild(h('span', 'pick-price pick-price-na', '—'));
    }
    if (item.commission_amount !== null && item.commission_amount !== undefined) {
      foot.appendChild(h('span', 'pick-earn', '赚¥' + fmtNum(item.commission_amount)));
    }
    c.appendChild(foot);

    if (item.url) {
      c.classList.add('has-url');
    }
    c.addEventListener('click', function (ev) {
      ev.stopPropagation();
      P.menuItem = item;
      openMenuAt(ev.clientX, ev.clientY);
    });
    return c;
  }

  // ============================ 点图放大 ============================
  var _lbItems = [];
  var _lbAt = 0;

  function openLightbox(item) {
    var box = el('pickLb');
    if (!box) {
      box = h('div', 'pick-lb');
      box.id = 'pickLb';
      box.innerHTML = '';
      var img = document.createElement('img');
      img.className = 'pick-lb-img';
      box.appendChild(img);
      var cap = h('div', 'pick-lb-cap');
      box.appendChild(cap);
      var prev = h('button', 'pick-lb-nav prev', '‹');
      prev.type = 'button';
      prev.dataset.lb = 'prev';
      var next = h('button', 'pick-lb-nav next', '›');
      next.type = 'button';
      next.dataset.lb = 'next';
      var closeBtn = h('button', 'pick-lb-close', '×');
      closeBtn.type = 'button';
      closeBtn.dataset.lb = 'close';
      box.appendChild(prev);
      box.appendChild(next);
      box.appendChild(closeBtn);
      box.addEventListener('click', function (ev) {
        var t = ev.target;
        if (t === box || (t.dataset && t.dataset.lb === 'close')) {
          box.classList.remove('on');
        } else if (t.dataset && t.dataset.lb === 'prev') {
          showLb(_lbAt - 1);
        } else if (t.dataset && t.dataset.lb === 'next') {
          showLb(_lbAt + 1);
        }
      });
      document.body.appendChild(box);
    }
    box.classList.add('on');
    showLb(0, item);
  }

  function showLb(at, item) {
    var box = el('pickLb');
    if (!box) return;
    if (item) {
      _lbItems = (P.set ? (P.set.items || []) : []).slice();
      _lbAt = Math.max(0, _lbItems.indexOf(item));
    } else {
      if (!_lbItems.length) _lbItems = (P.set ? (P.set.items || []) : []).slice();
      if (!_lbItems.length) return;
      _lbAt = (at + _lbItems.length) % _lbItems.length;
    }
    var it = _lbItems[_lbAt] || item || {};
    var img = box.querySelector('.pick-lb-img');
    var cap = box.querySelector('.pick-lb-cap');
    var src = imgSrc(it);
    if (img) img.src = src || '';
    if (cap) {
      cap.textContent = (it.title || '') +
        '   #' + (_lbAt + 1) + ' / ' + _lbItems.length +
        (it.pick_tag ? '   ' + it.pick_tag : '');
    }
  }

  document.addEventListener('keydown', function (ev) {
    var box = el('pickLb');
    if (!box || !box.classList.contains('on')) return;
    if (ev.key === 'Escape') box.classList.remove('on');
    else if (ev.key === 'ArrowLeft') showLb(_lbAt - 1);
    else if (ev.key === 'ArrowRight') showLb(_lbAt + 1);
  });

  // ============================ 筛选 / 排序 / 密度栏 ============================
  function ensureWallBar() {
    var grid = el('pickGrid');
    if (!grid) return null;
    var bar = el('pickWallBar');
    if (bar) return bar;
    bar = h('div', 'pick-wallbar');
    bar.id = 'pickWallBar';

    var chips = h('div', 'pick-chips');
    var defs = [
      ['all', '全部'], ['good', '可跟'], ['pre', '预爆品'],
      ['watch', '观察'], ['bad', '不跟'],
    ];
    defs.forEach(function (d) {
      var b = h('button', 'pick-chipbtn' + (d[0] === _pickFilter ? ' on' : ''), d[1]);
      b.type = 'button';
      b.dataset.pickFilter = d[0];
      chips.appendChild(b);
    });

    var right = h('div', 'pick-wallright');
    var sortSel = document.createElement('select');
    sortSel.className = 'pick-wallsort';
    [['rank', '按销量'], ['earn', '按佣金']].forEach(function (o) {
      var op = document.createElement('option');
      op.value = o[0];
      op.textContent = o[1];
      if (o[0] === _pickSort) op.selected = true;
      sortSel.appendChild(op);
    });
    sortSel.addEventListener('change', function () {
      _pickSort = sortSel.value;
      renderAll();
    });
    right.appendChild(sortSel);

    [3, 4, 5].forEach(function (n) {
      var b = h('button', 'pick-colsbtn' + (n === _pickCols ? ' on' : ''), n + '▦');
      b.type = 'button';
      b.dataset.pickCols = String(n);
      right.appendChild(b);
    });

    bar.appendChild(chips);
    bar.appendChild(right);

    bar.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t.dataset && t.dataset.pickFilter) {
        _pickFilter = t.dataset.pickFilter;
        renderAll();
      } else if (t.dataset && t.dataset.pickCols) {
        _pickCols = parseInt(t.dataset.pickCols, 10) || 4;
        renderAll();
      }
    });

    grid.parentNode.insertBefore(bar, grid);
    return bar;
  }

  /** 按当前筛选/排序整理商品 */
  function applyWall(items) {
    var list = (items || []).slice();
    if (_pickFilter !== 'all') {
      list = list.filter(function (it) { return judgeGroup(it) === _pickFilter; });
    }
    if (_pickSort === 'earn') {
      list.sort(function (a, b) {
        var x = a.commission_amount, y = b.commission_amount;
        x = (x === undefined || x === null) ? -1 : Number(x);
        y = (y === undefined || y === null) ? -1 : Number(y);
        return y - x;
      });
    }
    return list;
  }


  /** 商品网格 */
  /** 商品网格 */
  function renderGrid(items) {
    var grid = el('pickGrid');
    var empty = el('pickEmpty');
    if (!grid) return;

    ensureWallBar();

    var all = items || [];
    var list = applyWall(all);
    grid.innerHTML = '';
    grid.className = 'pick-grid pick-cols-' + _pickCols;
    list.forEach(function (it, i) { grid.appendChild(card(it, i)); });

    if (empty) {
      if (!all.length) {
        empty.textContent = '还没有抓取结果 —— 输入品类后点「抓取热销商品」';
        empty.classList.remove('hidden');
      } else if (!list.length) {
        empty.textContent = '这个筛选下没有商品，点「全部」看看';
        empty.classList.remove('hidden');
      } else {
        empty.classList.add('hidden');
      }
    }
  }


  function renderMeta() {
    const m = el('pickMeta');
    if (!m) return;
    const s = P.set;
    if (!s) { m.textContent = ''; return; }
    const parts = [];
    if (s.prompt) parts.push('「' + s.prompt + '」');
    if (s.account) parts.push(s.account);
    if (s.source === 'auto') parts.push('⏰ 定时抓的');
    if (s.created_at) parts.push(s.created_at);
    parts.push((s.items || []).length + ' 个');
    m.textContent = parts.join(' · ');
  }

  /** 定时设置区 */
  function renderSched() {
    const sc = P.schedule || {};
    if (el('pickSchedEnabled')) el('pickSchedEnabled').checked = !!sc.enabled;
    if (el('pickSchedTime') && sc.time) el('pickSchedTime').value = sc.time;
    // 提示词只有在输入框空着的时候才填，别把用户正在打的字冲掉
    if (el('pickPrompt') && !el('pickPrompt').value && sc.prompt) {
      el('pickPrompt').value = sc.prompt;
    }
    if (el('pickTop') && sc.top) el('pickTop').value = String(sc.top);
    // 账号
    if (el('pickAccount') && sc.account_id &&
        Array.from(el('pickAccount').options).some((o) => o.value === sc.account_id)) {
      el('pickAccount').value = sc.account_id;
    }
    const last = el('pickSchedLast');
    if (last) {
      last.textContent = sc.last_run
        ? ('上次抓取：' + sc.last_run + (sc.last_status ? ' · ' + sc.last_status : ''))
        : '上次抓取：—';
    }
  }

  /** 进度条 + 抓取按钮的文字 */
  function renderProgress() {
    const box = el('pickProgress');
    const btn = el('btnPickRun');
    if (box) box.classList.toggle('hidden', !P.running);
    if (P.running) {
      const pct = Math.max(0, Math.min(100, P.progress || 0));
      if (el('pickBarFill')) el('pickBarFill').style.width = pct + '%';
      if (el('pickProgressText')) el('pickProgressText').textContent = '抓取中… ' + pct + '%';
    }
    if (btn) {
      btn.disabled = !!P.running;
      btn.textContent = P.running ? ('抓取中… ' + (P.progress || 0) + '%') : '🔍 抓取热销商品';
    }
  }


  /* ======================================================================
     选品用过的抖音号：头像 + 昵称卡片，点一下自动录入（2026-10-28）
     ====================================================================== */
  P.dyHist = [];

  async function loadDyHistory() {
    try {
      const d = await api('/api/picks/douyin-history');
      P.dyHist = (d && d.items) || [];
    } catch (e) {
      P.dyHist = [];
    }
    renderDyHistory();
  }

  function renderDyHistory() {
    const bar = el('pickBarDouyin');
    if (!bar) return;
    let wrap = el('pickDyHist');
    if (!wrap) {
      wrap = h('div', 'pick-dy-hist');
      wrap.id = 'pickDyHist';
      bar.parentNode.insertBefore(wrap, bar.nextSibling);
    }
    wrap.innerHTML = '';
    if (!P.dyHist.length) {
      wrap.classList.remove('show');
      return;
    }
    wrap.classList.add('show');
    wrap.appendChild(h('span', 'pick-dy-hist-tip', '用过的抖音号：'));
    P.dyHist.forEach(function (it) {
      const card = h('div', 'pick-dy-card');
      card.title = '点一下：把这个抖音号填进输入框';

      const av = h('div', 'pick-dy-av');
      if (it.avatar_url) {
        const img = document.createElement('img');
        img.src = it.avatar_url;
        img.alt = it.nickname || it.id;
        img.loading = 'lazy';
        img.addEventListener('error', function () {
          av.textContent = (it.nickname || it.id || '?').slice(0, 1);
          av.classList.add('noimg');
        });
        av.appendChild(img);
      } else {
        av.textContent = (it.nickname || it.id || '?').slice(0, 1);
        av.classList.add('noimg');
      }
      card.appendChild(av);

      const meta = h('div', 'pick-dy-meta');
      meta.appendChild(h('div', 'pick-dy-name', it.nickname || '（未记录昵称）'));
      const idLine = h('div', 'pick-dy-id');
      const idStr = String(it.id || '');
      if (idStr.length > 4) {
        idLine.appendChild(document.createTextNode(idStr.slice(0, -4)));
        idLine.appendChild(h('b', 'pick-dy-id4', idStr.slice(-4)));
      } else {
        idLine.appendChild(h('b', 'pick-dy-id4', idStr));
      }
      meta.appendChild(idLine);
      card.appendChild(meta);

      const del = h('button', 'pick-dy-del', '×');
      del.type = 'button';
      del.title = '从历史里删掉这个号';
      del.addEventListener('click', async function (ev) {
        ev.stopPropagation();
        try {
          await post('/api/picks/douyin-history/remove', { id: it.id });
          P.dyHist = P.dyHist.filter(function (x) { return x.id !== it.id; });
          renderDyHistory();
        } catch (e2) {
          toast('删除失败', 'err');
        }
      });
      card.appendChild(del);

      card.addEventListener('click', function () { useDyHistory(it); });
      wrap.appendChild(card);
    });
  }

  /** 点卡片：切到「按抖音号」模式 + 填进输入框 */
  function useDyHistory(it) {
    switchPickKind('douyin');
    const box = el('pickTarget');
    if (box) {
      box.value = it.id || '';
      box.focus();
      box.dispatchEvent(new Event('input', { bubbles: true }));
    }
    toast('已填入抖音号：' + (it.nickname ? (it.nickname + '（' + it.id + '）') : it.id), 'ok');
  }

  function renderAll() {
    renderBatchBar();
    renderDyHistory();
    renderAccounts();
    renderDouyinAccounts();
    renderSets();
    renderGrid(P.set ? (P.set.items || []) : []);
    renderMeta();
    renderSched();
    renderProgress();
  }

  /* ======================================================================
     数据
     ====================================================================== */

  async function loadPicks() {
    try {
      const d = await api('/api/picks');
      P.schedule = d.schedule || {};
      P.accounts = d.accounts || [];
      P.sets = d.sets || [];
      P.set = d.set || null;
      // 运行时状态：/api/picks 和 /api/state 都可能给，两种字段名都认
      const run = d.picks_running !== undefined ? d.picks_running : d.running;
      const pct = d.picks_progress !== undefined ? d.picks_progress : d.progress;
      if (typeof run === 'boolean') P.running = run;
      if (typeof pct === 'number') P.progress = pct;
    } catch (e) {
      // 后端还没上线（或临时出错）时不要炸，静默显示空状态就行
      P.set = null;
    }
    P.ready = true;
    renderAll();
    loadDyHistory();
  }

  async function loadSet(id) {
    try {
      const d = await api('/api/picks/set?id=' + encodeURIComponent(id));
      P.set = d.set || null;
      if (d.set && d.set.items) {
        // 切批次时把已有那条的 prompt/时间也刷一下
        renderSets();
        renderGrid(d.set.items);
        renderMeta();
      }
    } catch (e) {
      toast('读取这批结果失败：' + e.message, 'err');
    }
  }

  /**
   * 抓多少个 —— 用户要求「可以自己填写」，所以是个 number 输入框。
   *
   * 返回解析出来的整数；不合法返回 null（调用方负责提示、并且**不发请求**）。
   * 规则：1~200 的整数。
   */
  function pickCount() {
    const box = el('pickTop');
    if (!box) return 20;                       // 控件不在就按默认值来
    const raw = String(box.value == null ? '' : box.value).trim();
    if (!raw) return 20;                       // 留空 = 用默认
    // 必须是纯数字（"20个" / "2 0" / "abc" / "1.5" 都不行）
    if (!/^\d+$/.test(raw)) return null;
    const n = parseInt(raw, 10);
    if (!(n >= 1 && n <= 200)) return null;
    return n;
  }

  /** 个数不对时给一句人话；没问题返回空串 */
  function pickCountError() {
    const box = el('pickTop');
    const raw = box ? String(box.value == null ? '' : box.value).trim() : '';
    let msg = '';
    if (!raw) {
      msg = '';                                // 留空是允许的（走默认 20）
    } else if (!/^\d+$/.test(raw)) {
      msg = '「抓多少个」要填整数（你填的是「' + raw + '」）';
    } else {
      const n = parseInt(raw, 10);
      if (n < 1) msg = '「抓多少个」至少填 1';
      else if (n > 200) msg = '「抓多少个」最多填 200（填太多百应那边也翻不了那么多页）';
    }
    // 描个红框 —— 只弹个 toast 的话，用户不一定看得到是哪一格不对
    if (box) box.classList.toggle('is-bad', !!msg);
    return msg;
  }

  /** 抓一次 */
  async function runPick() {
    const prompt = (el('pickPrompt') ? el('pickPrompt').value : '').trim();
    if (!prompt) {
      toast('先输入要选的品类，比如「女童秋装」', 'err');
      if (el('pickPrompt')) el('pickPrompt').focus();
      return;
    }
    // 个数不合法就地拦下，**不发请求**
    const cntErr = pickCountError();
    if (cntErr) {
      toast(cntErr, 'err');
      if (el('pickTop')) {
        el('pickTop').focus();
        if (el('pickTop').select) el('pickTop').select();
      }
      return;
    }
    const body = {
      prompt: prompt,
      account_id: el('pickAccount') ? el('pickAccount').value : '',
      top: pickCount(),
      sort_by: P.sortBy || '',        // 空串 = 都不勾 = 随机
    };
    P.running = true;
    P.progress = 0;
    renderProgress();
    try {
      const r = await post('/api/picks/run', body);
      toast(r.message || '已开始抓取', 'ok');
    } catch (e) {
      toast('抓取失败：' + e.message, 'err');
      P.running = false;
      renderProgress();
    }
  }

  /** 需求2：按抖音号抓商品 */
  async function runPickByDouyin() {
    const target = (el('pickTarget') ? el('pickTarget').value : '').trim();
    if (!target) {
      toast('请填目标抖音号', 'err');
      if (el('pickTarget')) el('pickTarget').focus();
      return;
    }
    const acc = el('pickDouyinAcc') ? el('pickDouyinAcc').value : '';
    if (!acc) { toast('请选一个用来操作的抖音号', 'err'); return; }
    let top = parseInt((el('pickDouyinTop') ? el('pickDouyinTop').value : '') || '0', 10);
    if (!isFinite(top)) top = 0;
    if (top < 1 || top > 50) {
      toast('要抓的商品数量请填 1~50', 'err');
      return;
    }
    const btn = el('btnPickRunDouyin');
    if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
    P.running = true;
    P.progress = 0;
    renderProgress();
    try {
      const r = await post('/api/picks/run', {
        source_kind: 'douyin',
        target_douyin: target,
        douyin_account_id: acc,
        top: top,
        prompt: '抖音号_' + target,
      });
      toast((r && r.message) || '已开始按抖音号抓取', 'ok');
    } catch (e) {
      toast('抓取失败：' + e.message, 'err');
      P.running = false;
      renderProgress();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '📱 按抖音号抓商品'; }
    }
  }

  /** 保存定时设置 */
  async function saveSched() {
    // 定时抓取也用同一个「抓多少个」，不合法一样拦下来
    const cntErr2 = pickCountError();
    if (cntErr2) {
      toast(cntErr2, 'err');
      return;
    }
    const body = {
      enabled: !!(el('pickSchedEnabled') && el('pickSchedEnabled').checked),
      time: (el('pickSchedTime') ? el('pickSchedTime').value : '') || '08:30',
      prompt: (el('pickPrompt') ? el('pickPrompt').value : '').trim(),
      account_id: el('pickAccount') ? el('pickAccount').value : '',
      top: pickCount(),
    };
    if (body.enabled && !body.prompt) {
      toast('要开定时抓取，得先填个品类（上面的输入框）', 'err');
      return;
    }
    const btn = el('btnPickSchedSave');
    if (btn) btn.disabled = true;
    try {
      const r = await post('/api/picks/schedule', body);
      toast(r.message || '已保存', 'ok');
      P.schedule = Object.assign({}, P.schedule, body);
      renderSched();
    } catch (e) {
      toast('保存失败：' + e.message, 'err');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ======================================================================
     卡片菜单（复制链接 / 一键运行 / 只截图）
     ====================================================================== */

  function buildMenu() {
    const m = el('pickMenu');
    if (!m || m.dataset.built) return;
    m.dataset.built = '1';
    m.innerHTML = '';

    const copy = h('button', 'pick-mi', '📋 复制链接');
    copy.dataset.act = 'copy';
    const one = h('button', 'pick-mi', '⚡ 一键运行');
    one.dataset.act = 'oneclick';
    const shot = h('button', 'pick-mi', '🖼 只截图');
    shot.dataset.act = 'shot';

    const box = h('div', 'pick-menu-prompt hidden');
    box.id = 'pickMenuPrompt';
    const lab = h('label', null, '豆包提示词');
    lab.setAttribute('for', 'pickDoubaoPrompt');
    const ta = document.createElement('textarea');
    ta.id = 'pickDoubaoPrompt';
    ta.rows = 3;
    ta.value = DOUBAO_DEFAULT;
    const go = h('button', 'btn btn-primary btn-sm', '开始：截图 → 豆包生成 → 发布');
    go.id = 'btnPickDoubaoGo';
    box.appendChild(lab);
    box.appendChild(ta);

    /* ---- 背景音乐（可选）----
       这里只能选"不配 / 热门 / 搜一首" —— 选品卡片是拿商品链接直接开跑的，
       没有上传文件的入口；要配自己的音乐请去「控制台」或「一键成片」发。 */
    const mbox = h('div', 'music-box-mini');
    mbox.id = 'pickMusicBox';
    mbox.setAttribute('data-music-box', '');
    const mlab = h('label', 'pick-music-lab', '背景音乐');
    mlab.setAttribute('for', 'pickMusicMode');
    const msel = document.createElement('select');
    msel.id = 'pickMusicMode';
    msel.setAttribute('data-music-mode', '');
    msel.innerHTML = window.MUSIC ? MUSIC.optionsHtml() : '';
    const mHot = h('div', 'music-row hidden');
    mHot.setAttribute('data-music-when', 'hot');
    const mHotTip = h('div', 'field-tip');
    mHotTip.setAttribute('data-music-hot-tip', '');
    mHot.appendChild(mHotTip);
    const mSearch = h('div', 'music-row hidden');
    mSearch.setAttribute('data-music-when', 'search');
    const mKw = document.createElement('input');
    mKw.type = 'text';
    mKw.id = 'pickMusicKeyword';
    mKw.placeholder = '歌名或歌手，如：起风了';
    mSearch.appendChild(mKw);
    const mUp = h('div', 'music-row hidden');
    mUp.setAttribute('data-music-when', 'upload');
    const mUpTip = h('div', 'field-tip',
      '这条走不了上传：选品卡片是拿商品链接直接开跑的。' +
      '要配自己的音乐文件，请到「控制台」或「一键成片」发布。');
    mUp.appendChild(mUpTip);

    mbox.appendChild(mlab);
    mbox.appendChild(msel);
    mbox.appendChild(mHot);
    mbox.appendChild(mSearch);
    mbox.appendChild(mUp);
    box.appendChild(mbox);

    box.appendChild(go);

    m.appendChild(copy);
    m.appendChild(one);
    m.appendChild(shot);
    m.appendChild(box);

    m.addEventListener('click', (ev) => {
      const b = ev.target.closest('[data-act]');
      if (b) {
        ev.stopPropagation();
        if (b.dataset.act === 'copy') return copyLink();
        if (b.dataset.act === 'oneclick') return revealPrompt();
        if (b.dataset.act === 'shot') return oneClick({ only_shot: true });
        return;
      }
      if (ev.target.closest('#btnPickDoubaoGo')) {
        ev.stopPropagation();
        const p = (el('pickDoubaoPrompt') ? el('pickDoubaoPrompt').value : '').trim();
        return oneClick({ prompt: p });
      }
      ev.stopPropagation();
    });
  }

  function openMenuAt(x, y) {
    const m = el('pickMenu');
    if (!m) return;
    buildMenu();
    const box = el('pickMenuPrompt');
    if (box) box.classList.add('hidden');   // 每次打开都先收起提示词区
    // 音乐也复位：换一个商品时不该沿用上一个的音乐设置
    const ms = el('pickMusicMode');
    if (ms) ms.value = 'none';
    const mk = el('pickMusicKeyword');
    if (mk) mk.value = '';
    if (window.MUSIC && el('pickMusicBox')) MUSIC.sync(el('pickMusicBox'));
    m.classList.remove('hidden');
    // 贴着鼠标放，超出视口就往回缩
    const r = m.getBoundingClientRect();
    const left = Math.max(8, Math.min(x, window.innerWidth - r.width - 8));
    const top = Math.max(8, Math.min(y, window.innerHeight - r.height - 8));
    m.style.left = left + 'px';
    m.style.top = top + 'px';
  }

  function closeMenu() {
    const m = el('pickMenu');
    if (m) m.classList.add('hidden');
    P.menuItem = null;
  }

  /** 「一键运行」先问提示词 */
  function revealPrompt() {
    const box = el('pickMenuPrompt');
    if (!box) return;
    box.classList.remove('hidden');
    // 展开后可能超出屏幕，重新贴一下位置
    const m = el('pickMenu');
    if (m) {
      const r = m.getBoundingClientRect();
      const top = Math.max(8, Math.min(parseFloat(m.style.top) || 0,
                                         window.innerHeight - r.height - 8));
      m.style.top = top + 'px';
    }
    if (el('pickDoubaoPrompt')) el('pickDoubaoPrompt').focus();
  }

  /**
   * 把百应的长链接转成官方 haohuo 商品链接。
   *
   * 为什么前端也要转一次：数据库里可能存的是**老的长链接**，
   * 后端虽然已经归一化了，但浏览器里可能还有旧缓存，这里再兜一层。
   */
  function officialLink(item) {
    var u = (item && item.url) || '';
    if (!u) return '';
    if (u.indexOf('haohuo.jinritemai.com') >= 0) return u;
    var m = u.match(/product_id=(\d{8,})/);
    if (!m) m = u.match(/[?&]id=(\d{8,})/);
    if (m && m[1]) {
      return 'https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html' +
        '?id=' + m[1] + '&origin_type=pc_buyin_selection_decision';
    }
    return u;
  }

  /** 把文本写进剪贴板：navigator.clipboard 不行就退老办法 */
  async function writeClipboard(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      // 非 https 或没权限时 navigator.clipboard 会失败，退回 execCommand
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        return !!ok;
      } catch (e2) {
        return false;
      }
    }
  }

  /** 卡片上「复制链接」 */
  async function copyItemLink(item) {
    const url = officialLink(item);
    if (!url) {
      toast('这个商品还没拿到链接，重抓一次选品试试', 'err');
      return false;
    }
    const ok = await writeClipboard(url);
    toast(ok ? '链接已复制' : '复制失败，请手动复制', ok ? 'ok' : 'err');
    return ok;
  }

  /**
   * 卡片上「一键发布」。
   *
   * 用户要求：点一下 -> 跳到一键成片页 -> **新增一组** -> 把链接填进那一组。
   * 已存在的组一律不动。
   */
  function publishItem(item) {
    // 一键成片里按链接截图那一步要用**百应决策页链接**，
    // 不能用 haohuo 那个抖音 C 端链接 —— 百应账号打开它会跳扫码登录页，
    // 商品图已经直接用选品主图了，所以链接要用**官方 haohuo**（购物车只认它）。
    const url = (item && officialLink(item)) || '';
    if (!url) {
      toast('这个商品还没拿到链接，重抓一次选品试试', 'err');
      return false;
    }
    const PL = window.PIPELINE;
    if (!PL || typeof PL.addGroup !== 'function' || typeof PL.groups !== 'function') {
      toast('一键成片还没准备好，稍后再试', 'err');
      return false;
    }
    if (typeof window.switchView !== 'function') {
      toast('切页面失败，请手动点「一键成片」', 'err');
      return false;
    }
    // 跟界面上按钮同一个上限（那边写死 6 组），先拦下来别让状态对不上
    const MAX = 6;
    if (PL.groups().length >= MAX) {
      toast('一键成片最多 ' + MAX + ' 组，先删掉一组再来', 'err');
      return false;
    }

    // ① 先进页面 —— enter() 如果首次加载会异步拉一次配置，
    //    但那条路**不会覆盖 P.groups**（applyFull 里只设 loaded），所以顺序是安全的。
    window.switchView('pipeline');

    // ② 新增一组，把链接填进**新那一组**
    const gi = PL.groups().length;
    const total = PL.addGroup();
    PL.setGroup(gi, { url: url });

    // ③ setGroup 只会同步"提示词"那个输入框，链接框不会自己变，手动补一下
    const inp = document.querySelector('.pipe-url[data-gi="' + gi + '"]');
    if (inp) inp.value = url;

    // ④ 把新那一组滚到视野里 —— 不然组多了用户根本看不见新加的那个，
    //    会以为没生效。（子agent 验证时标记的第 1 点）
    try {
      const card = document.querySelector('.pipe-group[data-gi="' + gi + '"]')
        || document.querySelector('[data-gi="' + gi + '"]');
      if (card && card.scrollIntoView) {
        card.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    } catch (e) { /* 滚不动就算了，不影响功能 */ }

    toast('已新增第 ' + total + ' 组并填入链接，填好图片和提示词就能发布', 'ok');
    return true;
  }

  /**
   * 网格上的委托（**捕获阶段**）。
   *
   * 为什么用捕获：卡片自己绑了"点一下开小菜单"，冒泡阶段的处理器排在它后面，
   * stopPropagation 已经来不及了。捕获阶段先拦下来，菜单就不会弹。
   */
  function onGridAct(ev) {
    const b = ev.target && ev.target.closest ? ev.target.closest('.pick-act') : null;
    if (!b) return;
    ev.preventDefault();
    ev.stopPropagation();
    const items = (P.set && P.set.items) || [];
    const item = items[parseInt(b.dataset.idx, 10)];
    if (!item) { toast('找不到这条商品，刷新一下再试', 'err'); return; }
    if (b.dataset.act === 'copy-link') {
      copyItemLink(item);
    } else if (b.dataset.act === 'publish') {
      publishItem(item);
    }
  }

  async function copyLink() {
    const item = P.menuItem;
    closeMenu();
    const url = (item && item.url) || '';
    if (!url) { toast('这个商品没有链接', 'err'); return; }
    // 和卡片上那个「复制链接」共用一份实现，别维护两套
    const ok = await writeClipboard(url);
    toast(ok ? '链接已复制' : '复制失败，请手动复制', ok ? 'ok' : 'err');
  }

  /** 一键运行（只截图 或 截图→生成→发布） */
  async function oneClick(opts) {
    const item = P.menuItem;
    if (!item || !item.pick_id) { toast('这条商品没有 pick_id，跑不了', 'err'); return; }
    const body = { pick_id: item.pick_id };
    if (opts && opts.only_shot) body.only_shot = true;
    if (opts && opts.prompt) body.doubao_prompt = opts.prompt;
    // 背景音乐（只有真正要发布的那条才需要；只截图不用管）
    if (!(opts && opts.only_shot) && window.MUSIC) {
      const mMode = el('pickMusicMode') ? el('pickMusicMode').value : 'none';
      const mKw = el('pickMusicKeyword') ? el('pickMusicKeyword').value : '';
      const mErr = MUSIC.validate(mMode, mKw, '', '');
      if (mErr) { toast(mErr, 'err'); return; }   // 拦下来，不发请求
      Object.assign(body, MUSIC.collect(mMode, mKw, ''));
    }
    const label = opts && opts.only_shot ? '只截图' : '一键运行';
    closeMenu();
    try {
      const r = await post('/api/picks/oneclick', body);
      toast(r.message || ('已开始：' + label), 'ok');
      P.running = true;
      P.progress = 0;
      renderProgress();
    } catch (e) {
      toast(label + '启动失败：' + e.message, 'err');
    }
  }

  /* ======================================================================
     跟 app.js 对接
     ====================================================================== */

  /** 接管视图切换：app.js 的 switchView 只认那几个视图，这里在外面补上新增的页 */
  function hookView() {
    const view = el('viewPicks');
    const viewPipe = el('viewPipeline');
    if (!view && !viewPipe) return;
    const orig = window.switchView;
    window.switchView = function (name) {
      if (typeof orig === 'function') orig.apply(this, arguments);
      if (view) view.classList.toggle('is-active', name === 'picks');
      if (viewPipe) viewPipe.classList.toggle('is-active', name === 'pipeline');
      if (name === 'picks') loadPicks();
      // 一键成片页：进页面才开始轮询，离开就停（别一直请求）
      try {
        if (window.PIPELINE) {
          if (name === 'pipeline') window.PIPELINE.enter();
          else window.PIPELINE.leave();
        }
      } catch (e) { /* 新页出错不影响选品页 */ }
    };
  }

  /** 从 /api/state 里读选品进度（app.js 的 tick 每秒拉一次，借它的数据用） */
  function hookState() {
    const orig = window.api;
    if (typeof orig !== 'function') return;
    window.api = function (url, options) {
      return orig.call(this, url, options).then((data) => {
        if (url === '/api/state') {
          try { applyServerState(data); } catch (e) { /* 状态解析出错不影响主流程 */ }
        }
        return data;
      });
    };
  }

  function applyServerState(data) {
    if (!data) return;
    const running = !!data.picks_running;
    const pct = parseInt(data.picks_progress, 10) || 0;
    if (running !== P.running || pct !== P.progress) {
      P.running = running;
      P.progress = pct;
      renderProgress();
    }
    // 刚跑完 → 自动拉一次最新结果
    if (P.wasRunning && !running) {
      P.wasRunning = false;
      loadPicks();
    }
    if (running) P.wasRunning = true;
  }

  /* ======================================================================
     初始化
     ====================================================================== */
  function init() {
    if (!el('viewPicks')) return;
    buildMenu();

    if (el('btnPickRun')) el('btnPickRun').addEventListener('click', runPick);
    // 需求2：来源页签 + 抖音号抓取
    document.querySelectorAll('.pick-kind-btn').forEach(function (b) {
      b.addEventListener('click', function () { switchPickKind(b.dataset.kind); });
    });
    if (el('btnPickRunDouyin')) {
      el('btnPickRunDouyin').addEventListener('click', runPickByDouyin);
    }
    // 「抓多少个」：边打边校验，只更新红框、不弹提示（弹提示太吵）
    if (el('pickTop')) {
      el('pickTop').addEventListener('input', () => { pickCountError(); });
      el('pickTop').addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); runPick(); }
      });
    }
    if (el('pickPrompt')) {
      el('pickPrompt').addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); runPick(); }
      });
    }
    if (el('btnPickSchedule')) {
      el('btnPickSchedule').addEventListener('click', () => {
        const box = el('pickScheduleBox');
        if (!box) return;
        box.classList.toggle('hidden');
        if (!box.classList.contains('hidden')) renderSched();
      });
    }
    if (el('btnPickSchedSave')) el('btnPickSchedSave').addEventListener('click', saveSched);

    bindSort();
    renderSort();

    // 点别处 / 按 Esc / 滚动 都关掉菜单
    document.addEventListener('click', (ev) => {
      if (!ev.target.closest('#pickMenu')) closeMenu();
    });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') closeMenu();
    });
    window.addEventListener('resize', closeMenu);

    // 卡片上的「复制链接 / 一键发布」——**捕获阶段**，抢在卡片的"开小菜单"前面
    const grid = el('pickGrid');
    if (grid) grid.addEventListener('click', onGridAct, true);

    hookView();
    hookState();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  /* ======================================================================
     给自动化测试/调试留的口子
     ====================================================================== */
  /** 直接塞一批数据渲染（页面自测用） */
  window.renderPicks = function (payload) {
    let set = payload;
    if (Array.isArray(payload)) set = { items: payload };
    else if (payload && payload.set) set = payload.set;
    else if (!payload || !payload.items) set = { items: [] };
    P.set = set;
    // 整页重画：账号 / 批次 / 网格 / 定时 / 进度 都跟着当前状态走
    renderAll();
    return (set.items || []).length;
  };


  /* ======================================================================
     批量一键发布：勾选多个商品 → 一组账号顺序发完（2026-10-28）
     ====================================================================== */

  /** 底部操作条（只建一次） */
  function ensureBatchBar() {
    let bar = el('pickBatchBar');
    if (bar) return bar;
    bar = h('div', 'pick-batch-bar');
    bar.id = 'pickBatchBar';

    const txt = h('span', 'pick-batch-count');
    txt.id = 'pickBatchCount';
    bar.appendChild(txt);

    const bAll = h('button', 'pick-batch-btn', '全选');
    bAll.type = 'button';
    bAll.addEventListener('click', function () {
      const items = (P.set && P.set.items) || [];
      const allOn = items.length > 0
        && items.every(function (_, i) { return P.sel.has(i); });
      P.sel.clear();
      if (!allOn) items.forEach(function (_, i) { P.sel.add(i); });
      renderGrid(items);
      renderBatchBar();
    });
    bar.appendChild(bAll);

    const bNone = h('button', 'pick-batch-btn', '清空');
    bNone.type = 'button';
    bNone.addEventListener('click', function () {
      P.sel.clear();
      renderGrid((P.set && P.set.items) || []);
      renderBatchBar();
    });
    bar.appendChild(bNone);

    const bGo = h('button', 'pick-batch-btn pick-batch-go', '🚀 批量一键发布');
    bGo.type = 'button';
    bGo.id = 'pickBatchGo';
    // ★ 用户要求（2026-10-28）：不再弹窗问账号，
    //   直接跳到「一键成片」新增一组，把商品清单塞进那一组
    bGo.addEventListener('click', publishSelected);
    bar.appendChild(bGo);

    document.body.appendChild(bar);
    return bar;
  }

  function renderBatchBar() {
    const bar = ensureBatchBar();
    const items = (P.set && P.set.items) || [];
    Array.from(P.sel).forEach(function (i) {
      if (i < 0 || i >= items.length) P.sel.delete(i);
    });
    const n = P.sel.size;
    if (bar) bar.classList.toggle('show', n > 0);
    const t = el('pickBatchCount');
    if (t) t.textContent = '已选 ' + n + ' 个商品';
    const go = el('pickBatchGo');
    if (go) {
      go.disabled = n <= 0;
      go.textContent = n > 0 ? ('🚀 批量一键发布（' + n + ' 个）') : '🚀 批量一键发布';
    }
  }

  function fillAccSel(sel, role, placeholder) {
    if (!sel) return 0;
    const all = (P.accounts || []).filter(function (a) {
      return (a.roles || []).indexOf(role) >= 0;
    });
    sel.innerHTML = '';
    const o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = placeholder || '（不选）';
    sel.appendChild(o0);
    all.forEach(function (a) {
      const o = document.createElement('option');
      o.value = a.id;
      o.textContent = (a.display_name || a.id)
        + ((a.status === 'ready' || a.status === 'logged_in') ? '' : '（未登录）');
      sel.appendChild(o);
    });
    return all.length;
  }

  let dlgBuilt = false;

  function buildBatchDialog() {
    if (dlgBuilt) return;
    dlgBuilt = true;
    const mask = h('div', 'pick-dlg-mask');
    mask.id = 'pickBatchMask';
    const box = h('div', 'pick-dlg');
    box.appendChild(h('div', 'pick-dlg-title', '批量一键发布'));
    box.appendChild(h('div', 'pick-dlg-tip',
      '按勾选顺序，一个商品发完再发下一个；某个失败会自动跳过继续。'));

    function row(label, selId, role, ph) {
      const r = h('div', 'pick-dlg-row');
      r.appendChild(h('label', 'pick-dlg-lb', label));
      const sel = document.createElement('select');
      sel.id = selId;
      sel.className = 'pick-dlg-sel';
      fillAccSel(sel, role, ph);
      r.appendChild(sel);
      box.appendChild(r);
      return sel;
    }

    row('发布号', 'pickBatchPub', 'publish', '（必须选一个发布号）');
    row('百应号', 'pickBatchBuy', 'buyin', '（可选，抓商品图用）');
    row('豆包号', 'pickBatchDoubao', 'doubao', '（必须选一个豆包号）');

    const cr = h('div', 'pick-dlg-row');
    cr.appendChild(h('label', 'pick-dlg-lb', '挂购物车'));
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.id = 'pickBatchCart';
    cb.checked = true;
    cr.appendChild(cb);
    box.appendChild(cr);

    const warn = h('div', 'pick-dlg-warn');
    warn.id = 'pickBatchWarn';
    box.appendChild(warn);

    const acts = h('div', 'pick-dlg-acts');
    const bCancel = h('button', 'pick-batch-btn', '取消');
    bCancel.type = 'button';
    bCancel.addEventListener('click', closeBatchDialog);
    const bStart = h('button', 'pick-batch-btn pick-batch-go', '开始发布');
    bStart.type = 'button';
    bStart.id = 'pickBatchStart';
    bStart.addEventListener('click', submitBatch);
    acts.appendChild(bCancel);
    acts.appendChild(bStart);
    box.appendChild(acts);

    mask.appendChild(box);
    mask.addEventListener('click', function (ev) {
      if (ev.target === mask) closeBatchDialog();
    });
    document.body.appendChild(mask);
  }

  function openBatchDialog() {
    if (!P.sel.size) { toast('先勾选商品', 'err'); return; }
    buildBatchDialog();
    fillAccSel(el('pickBatchPub'), 'publish', '（必须选一个发布号）');
    fillAccSel(el('pickBatchBuy'), 'buyin', '（可选，抓商品图用）');
    fillAccSel(el('pickBatchDoubao'), 'doubao', '（必须选一个豆包号）');
    const n = P.sel.size;
    const w = el('pickBatchWarn');
    if (w) w.textContent = '本次共 ' + n + ' 个商品，会消耗豆包 ' + n + ' 次生成额度。';
    const m = el('pickBatchMask');
    if (m) m.classList.add('show');
  }

  function closeBatchDialog() {
    const m = el('pickBatchMask');
    if (m) m.classList.remove('show');
  }

  async function submitBatch() {
    const pub = (el('pickBatchPub') || {}).value || '';
    const buy = (el('pickBatchBuy') || {}).value || '';
    const dbao = (el('pickBatchDoubao') || {}).value || '';
    const cartEl = el('pickBatchCart');
    const cart = !!(cartEl && cartEl.checked);
    if (!pub) { toast('请选一个发布号', 'err'); return; }
    if (!dbao) { toast('请选一个豆包号', 'err'); return; }

    const items = (P.set && P.set.items) || [];
    const picked = Array.from(P.sel).sort(function (a, b) { return a - b; })
      .map(function (i) { return items[i]; })
      .filter(function (it) { return it && it.url; })
      .map(function (it) {
        return { url: it.url, title: it.title || '', image: it.image || '' };
      });
    if (!picked.length) { toast('勾选的商品没有可用链接', 'err'); return; }

    const btn = el('pickBatchStart');
    if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
    try {
      const r = await post('/api/pipeline/picks-batch', {
        items: picked,
        publish_account_id: pub,
        buyin_account_id: buy,
        doubao_account_id: dbao,
        cart: cart,
      });
      if (!r || r.ok === false) {
        throw new Error((r && (r.error || r.message)) || '提交失败');
      }
      closeBatchDialog();
      P.sel.clear();
      renderGrid(items);
      renderBatchBar();
      toast('已提交批量发布：' + picked.length + ' 个商品，去「控制台」看进度', 'ok');
      if (window.switchView) window.switchView('console');
    } catch (e) {
      toast('提交失败：' + (e && e.message ? e.message : e), 'err');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '开始发布'; }
    }
  }


  /** 批量：把勾选的商品塞进「一键成片」新增的一组里（用户确认的做法） */
  function publishSelected() {
    const items = (P.set && P.set.items) || [];
    const picked = Array.from(P.sel).sort(function (a, b) { return a - b; })
      .map(function (i) { return items[i]; })
      .filter(function (it) { return it && officialLink(it); })
      .map(function (it) {
        return { url: officialLink(it), title: it.title || '',
                 image: it.image ? imgSrc(it) : '' };
      });
    if (!picked.length) {
      toast('勾选的商品没有可用链接，重抓一次选品试试', 'err');
      return;
    }
    const PL = window.PIPELINE;
    if (!PL || typeof PL.addGroup !== 'function' || typeof PL.groups !== 'function') {
      toast('一键成片还没准备好，稍后再试', 'err');
      return;
    }
    const MAX = 6;
    if (PL.groups().length >= MAX) {
      toast('一键成片最多 ' + MAX + ' 组，先删掉一组再来', 'err');
      return;
    }
    if (typeof window.switchView === 'function') window.switchView('pipeline');
    const gi = PL.groups().length;
    PL.addGroup();
    // ★ 顺手把「商品链接」框填成第 1 个商品的链接（用户要求）
    PL.setGroup(gi, { items: picked, url: picked[0].url });
    try {
      const card = document.querySelector('.pipe-group[data-gi="' + gi + '"]');
      if (card && card.scrollIntoView) {
        card.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    } catch (e) { /* 滚不动不影响功能 */ }
    P.sel.clear();
    renderGrid(items);
    renderBatchBar();
    toast('已新增一组，' + picked.length + ' 个商品会按顺序发布（先填好账号和提示词）', 'ok');
  }

  window.PICKS = {
    data: P,
    reload: loadPicks,
    render: (p) => window.renderPicks(p),
    showMenu: (item, x, y) => { P.menuItem = item; openMenuAt(x || 320, y || 260); },
    showPrompt: () => revealPrompt(),
    showSchedule: (on) => {
      const box = el('pickScheduleBox');
      if (box) box.classList.toggle('hidden', !on);
      if (on) renderSched();
    },
    setProgress: (running, pct) => {
      P.running = !!running;
      P.progress = pct || 0;
      renderProgress();
    },
    copyItemLink: (item) => copyItemLink(item),
    publishItem: (item) => publishItem(item),
    openSet: (set) => {
      P.set = set;
      P.sets = P.sets.length ? P.sets : [set];
      renderAll();
    },
  };
})();
