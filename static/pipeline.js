/* ==========================================================================
   一键成片（pipeline）—— 支持多组并发
   一个商品链接 → 百应截图 → 豆包生成视频 → 创作者中心发布

   · 商品链接 / 挂购物车是**整页共用**的（所有组用同一个链接）
   · 账号、提示词、标签**每组一套**（同一个链接，不同账号可以用不同话术）
   · 三种角色各自去重：第 1 组选了某个发布号，后面几组的发布账号下拉里就不再有它

   ⚠ 全部代码必须在 IIFE 里：app.js 顶层已经有 const post / api / toast /
     state / switchView / esc 等，在顶层再声明一次会直接把整页搞成 SyntaxError。
   ========================================================================== */
(function () {
  'use strict';

  const el = (id) => document.getElementById(id);

  /** 三个角色，顺序就是界面上的顺序 */
  const ROLES = [
    { key: 'publish', label: '发布账号', sub: '作品发到这个号' },
    { key: 'buyin', label: '百应账号', sub: '用它按链接截图' },
    { key: 'doubao', label: '豆包账号', sub: '用它生成视频' },
  ];

  /** 「随机选 3 个」时，标签不够用的兜底词 */
  const FALLBACK_TAGS = ['好物推荐', '种草', '日常分享', '必买', '推荐'];

  /** 每组最多几列（太多了也跑不动） */
  const MAX_GROUPS = 6;

  const P = {
    accounts: { publish: [], buyin: [], doubao: [] },
    defaults: {},
    /** 分组：[{ uid, publish, buyin, doubao, prompt, tags: [] }] */
    groups: [],
    /** 素材库里所有标签 */
    allTags: [],
    /** 标签库里的词（「随机选 3 个」的主来源，可在弹窗里管理） */
    pool: [],
    /** 根据链接猜的类目词 */
    tagHint: '',
    running: false,
    progress: 0,
    /** 在跑的任务（可能多个） */
    jobs: [],
    /** 刚跑完的任务（留着显示日志） */
    doneJobs: [],
    timer: null,        // 轮询定时器
    accTimer: null,     // 账号列表刷新定时器
    active: false,      // 当前是不是停在「一键成片」页
    logKey: '',         // 日志去重用的指纹
    loaded: false,      // 拉过账号列表没有
    wasRunning: false,
    uid: 1,
  };

  const STATUS_TEXT = {
    success: '成功', failed: '失败', stopped: '已停止',
    running: '运行中', pending: '排队中',
  };

  /* ======================================================================
     小工具
     ====================================================================== */

  /** 秒级时间戳 → HH:MM:SS */
  function hhmmss(ts) {
    const d = ts ? new Date(ts * 1000) : new Date();
    const p = (n) => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  /** 账号是不是「可用」（已登录） */
  function accReady(a) {
    return !!a && (a.status === 'ready' || a.status === 'ok');
  }

  /** 按 id 找账号 */
  function findAcc(role, id) {
    if (!id) return null;
    return (P.accounts[role] || []).find((a) => a.id === id) || null;
  }

  /** 账号显示名（找不到就返回空串） */
  function nameOf(role, id) {
    const a = findAcc(role, id);
    return a ? a.name : '';
  }

  function setStatus(msg, kind) {
    if (typeof toast === 'function') toast(msg, kind || 'ok');
  }

  /** 顶部那条内嵌提示（校验失败时比 toast 更好找） */
  function hint(msg) {
    const box = el('pipeHint');
    if (!box) return;
    if (!msg) { box.classList.add('hidden'); box.textContent = ''; return; }
    box.classList.remove('hidden');
    box.textContent = msg;
  }

  /* ======================================================================
     分组
     ====================================================================== */

  function newGroup() {
    P.uid += 1;
    // url / cart 是**每组各自**的：一组可以发 A 商品并挂车，另一组发 B 商品不挂车
    return { uid: 'g' + P.uid, url: '', cart: true,
             // ★ 批量：这一组可以带多个商品（从选品页批量过来的）
             items: [],
             publish: '', buyin: '', doubao: '', prompt: '', tags: [],
             // 背景音乐也是**每组各自**的：这组配热门、那组配自己上传的，互不影响
             music_mode: 'none', music_keyword: '', music_file: '', music_name: '',
             // 两张自己上传的图（每组各自）：
             //   face_image = 脸的图（让豆包生成的人物用这张脸）
             //   bg_image   = 背景图（视频的背景用这张）
             // 第三张是商品图，后端按链接自己截，前端不用管。
             face_image: '', face_name: '', face_url: '', face_size: '',
             bg_image: '', bg_name: '', bg_url: '', bg_size: '' };
  }

  function ensureGroups() {
    if (!P.groups.length) P.groups.push(newGroup());
  }

  /**
   * 某个角色在某一组里**能选**的账号。
   *
   * 去重规则（用户要求）：别组已经选过的账号，本组下拉里不再出现。
   * 注意本组自己当前选中的那个要保留 —— 否则下拉会变成空白。
   */
  function optionsFor(role, gi) {
    const usedByOthers = new Set();
    P.groups.forEach((g, i) => {
      if (i !== gi && g[role]) usedByOthers.add(g[role]);
    });
    return (P.accounts[role] || []).filter((a) => !usedByOthers.has(a.id));
  }

  /* ======================================================================
     渲染：分组卡片
     ====================================================================== */

  /** 页面级「通过 FFmpeg 优化」（一键发布用） */
  // 自主声明的勾选状态（按组 uid 存，重画整组也不会丢）
  P.declareMap = P.declareMap || {};

  window.PIPE_OPT = window.PIPE_OPT || { on: false, link: '', use_desc: false, short_title: '' };

  function ensureOptBox() {
    if (document.getElementById('pipeOptBox')) return;
    var host = document.getElementById('pipeGroups');
    if (!host || !host.parentElement) return;
    var box = document.createElement('div');
    box.id = 'pipeOptBox';
    box.className = 'pipe-opt-box';
    box.innerHTML =


      '<label class="pipe-opt-chk">' +
      '<input type="checkbox" id="pipeOptOn"> 通过 FFmpeg 优化' +
      '（下载抖音音频、视频变速适配音频、原声静音、1080P/60fps）</label>' +
      '<input type="text" id="pipeOptLink" class="pipe-opt-link" ' +
      'placeholder="粘贴抖音分享链接，如 https://v.douyin.com/xxxx/" disabled>';
    host.parentElement.insertBefore(box, host);
    var cb = document.getElementById('pipeOptOn');
    var inp = document.getElementById('pipeOptLink');
    cb.addEventListener('change', function () {
      window.PIPE_OPT.on = !!cb.checked;
      inp.disabled = !cb.checked;
      if (!cb.checked) { window.PIPE_OPT.link = ''; }
    });
    inp.addEventListener('input', function () {
      window.PIPE_OPT.link = cb.checked ? String(inp.value || '').trim() : '';
    });
    var inpShort = document.getElementById('pipeOptShort');
    if (inpShort) {
      inpShort.addEventListener('input', function () {
        window.PIPE_OPT.short_title = String(inpShort.value || '').trim().slice(0, 10);
      });
    }
    var cbDesc = document.getElementById('pipeOptDesc');
    if (cbDesc) {
      cbDesc.addEventListener('change', function () {
        window.PIPE_OPT.use_desc = !!cbDesc.checked;
      });
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    setTimeout(ensureOptBox, 900);
    // 「指定视频时长」勾选 -> 输入框启用
    setTimeout(function () {
      var cb = document.getElementById('pipeUseDur');
      var el = document.getElementById('pipeDurSec');
      if (!cb || !el) return;
      var sync = function () { el.disabled = !cb.checked; };
      cb.addEventListener('change', sync);
      sync();
    }, 950);
  });

    /* ============================================================
     需求1/2/3/4：**每组各自的设置**（放在这一组的下方，不再页面顶部共用）
       · 输入作品简介文案
       · 豆包生成视频秒数（4~15）
       · 指定视频时长（1~60）
       · 商品短标题
       · 通过 FFmpeg 优化（音频链接）
           —— 勾了之后**必须给这一组选一个抖音号**（需求2）
       · 自主声明（不勾就跳过这一步，需求4）
     ============================================================ */
  function groupSettingsBlock(gi) {
    const g = P.groups[gi] || {};
    const ff = !!g.use_ffmpeg;
    const dur = !!g.use_duration;
    const decl = (g.uid in P.declareMap) ? !!P.declareMap[g.uid] : (g.declare_ai !== false);

    // 抖音号下拉
    let dyOpts = '<option value="">（请选择抖音号）</option>';
    try {
      const _list = optionsFor('douyin', gi) || [];
      const _cur = g.ffmpeg_douyin || '';
      dyOpts += _list.map((a) => {
        const mark = accReady(a) ? '● ' : '○ ';
        return '<option value="' + esc(a.id) + '"' +
          (a.id === _cur ? ' selected' : '') + '>' +
          esc(mark + a.name) + '</option>';
      }).join('');
      if (_cur && !_list.some((a) => a.id === _cur)) {
        dyOpts += '<option value="' + esc(_cur) + '" selected>（当前已选）</option>';
      }
    } catch (e) { /* ignore */ }

    return '' +
      '<div class="pipe-gset" data-gset="' + gi + '">' +
        '<div class="pipe-gset-title">第 ' + (gi + 1) + ' 组的设置' +
          '<span class="opt">只影响这一组</span></div>' +

        '<div class="pipe-gset-grid">' +

          /* ★ 2026-11-04：作品简介/标签/豆包秒数都不在这里填了
             （文案与标签在审核台按库随机抽）*/
          /* 第 2 行：指定时长 */
          '<div class="field">' +
            '<label class="pipe-opt-chk"><input type="checkbox" ' +
              'data-gk="use_duration" data-gi="' + gi + '"' +
              (dur ? ' checked' : '') + '> 指定视频时长（勾了才生效）</label>' +
            '<input type="number" data-gk="duration_sec" data-gi="' + gi + '" ' +
              'min="1" max="60" step="0.5" value="' +
              esc(g.duration_sec || '') + '" placeholder="成品秒数，例如 8"' +
              (dur ? '' : ' disabled') + '>' +
          '</div>' +

          /* ★ 商品短标题不再手填（发布时自动生成）*/
          /* 第 4 行：FFmpeg 优化（勾了才解锁后面两个） */
          '<div class="field pipe-gset-ff">' +
            '<label class="pipe-opt-chk"><input type="checkbox" ' +
              'data-gk="use_ffmpeg" data-gi="' + gi + '"' +
              (ff ? ' checked' : '') + '> ' +
              '通过 FFmpeg 优化（换音频 / 变速 / 1080P）</label>' +
          '</div>' +

          '<div class="field">' +
            '<label>音频链接' + (ff ? ' <span class="opt">必填</span>' : '') +
              '</label>' +
            '<input type="text" data-gk="opt_link" data-gi="' + gi + '" ' +
              'value="' + esc(g.opt_link || '') + '" ' +
              'placeholder="抖音分享链接（留空=用原作品的声音）"' +
              (ff ? '' : ' disabled') + '>' +
          '</div>' +

          '<div class="field">' +
            '<label>用哪个抖音号识别视频' +
              (ff ? ' <span class="opt">必选</span>' : '') + '</label>' +
            '<select data-gk="ffmpeg_douyin" data-gi="' + gi + '"' +
              (ff ? '' : ' disabled') + '>' + dyOpts + '</select>' +
          '</div>' +

          /* 第 5 行：自主声明 */
          '<div class="field">' +
            '<label class="pipe-opt-chk"><input type="checkbox" ' +
              'data-gk="declare_ai" data-gi="' + gi + '"' +
              (decl ? ' checked' : '') + '> ' +
              '加自主声明（内容由 AI 生成）—— 不勾就跳过这一步</label>' +
          '</div>' +

        '</div>' +
      '</div>';
  }


  function handleGroupSetting(t, isChange) {
    if (!t || !t.dataset) return;
    const k = t.dataset.gk;
    const gi = parseInt(t.dataset.gi, 10);
    if (!k || !isFinite(gi) || !P.groups[gi]) return;
    const g = P.groups[gi];
    if (k === 'use_desc' || k === 'use_duration' ||
        k === 'use_ffmpeg' || k === 'declare_ai') {
      g[k] = !!t.checked;
      if (k === 'declare_ai') P.declareMap[g.uid] = !!t.checked;
      // ★ 直接改 disabled，不重渲染 —— 重渲染会闪、还可能丢焦点
      const _box = document.querySelector('.pipe-gset[data-gset="' + gi + '"]');
      if (_box) {
        if (k === 'use_ffmpeg') {
          _box.querySelectorAll(
            '[data-gk="opt_link"],[data-gk="ffmpeg_douyin"]'
          ).forEach(function (x) { x.disabled = !g.use_ffmpeg; });
        }
        if (k === 'use_duration') {
          _box.querySelectorAll('[data-gk="duration_sec"]')
            .forEach(function (x) { x.disabled = !g.use_duration; });
        }
      }
      return;
    }
    if (k === 'video_seconds') {
      const v = parseInt(String(t.value || '').replace(/[^0-9]/g, ''), 10);
      g.video_seconds = (isFinite(v) && v >= 4 && v <= 15) ? v : '';
      return;
    }
    if (k === 'duration_sec') { g.duration_sec = String(t.value || ''); return; }
    if (k === 'short_title') { g.short_title = String(t.value || ''); return; }
    if (k === 'opt_link') { g.opt_link = String(t.value || ''); return; }
    if (k === 'ffmpeg_douyin') { g.ffmpeg_douyin = String(t.value || ''); return; }
  }

function renderGroups() {
    const box = el('pipeGroups');
    if (!box) return;
    ensureGroups();

    box.innerHTML = P.groups.map((g, gi) => {
      const canDel = P.groups.length > 1;
      return '' +
        '<div class="pipe-group" data-gi="' + gi + '">' +
          '<div class="pipe-group-head">' +
            '<span class="pipe-group-title">第 ' + (gi + 1) + ' 组</span>' +
            '<span class="pipe-group-flow" data-flow="' + gi + '"></span>' +
            (canDel
              ? '<button class="pipe-group-del" data-del="' + gi + '" title="删掉这一组">✕</button>'
              : '') +
          '</div>' +

          /* ---- 这一组的两张上传图（脸 + 背景），放在最上面（用户要求）---- */
          imgBlock(gi) +

          /* ---- 批量商品清单（从选品页批量勾选过来的）---- */
          (g.items && g.items.length
            ? ('<div class="pipe-items"><div class="pipe-items-head">' +
                 '<b>待发布清单</b>（共 ' + g.items.length + ' 个，按顺序发）' +
               '</div>' +
               g.items.map(function (it, ii) {
                 return '<div class="pipe-item" data-gi="' + gi + '" data-ii="' + ii + '">' +
                   (it.image ? '<img src="' + esc(it.image) + '" alt="">' : '<span class="pipe-item-noimg"></span>') +
                   '<span class="pipe-item-t">' + (ii + 1) + '. ' + esc(String(it.title || it.url || '').slice(0, 40)) + '</span>' +
                   '<button class="pipe-item-del" data-item-del-gi="' + gi + '" data-item-del-ii="' + ii + '" title="从清单里去掉">×</button>' +
                 '</div>';
               }).join('') +
               '<div class="pipe-gap">' +
                 '<label>商品间隔（小时，最少 1）：' +
                   '<input type="number" class="pipe-gap-inp" data-gap-gi="' + gi + '" ' +
                     'min="1" max="336" step="1" value="' +
                     (g.schedule_hours ? esc(String(g.schedule_hours)) : '') + '" ' +
                     'placeholder="留空=立即发下一个">' +
                 '</label>' +
                 '<span class="pipe-gap-tip">第 1 个发完等这么久再发第 2 个（程序内等待，别关软件）</span>' +
               '</div>' +
               '</div>')
            : '') +

          /* ---- 这一组的商品链接（每组各自一个，可以发不同商品）---- */
          '<div class="field pipe-url-field">' +
            '<label>商品链接</label>' +
            '<div class="pipe-url-row">' +
              '<input type="text" class="pipe-url" data-gi="' + gi + '" ' +
                'value="' + esc(g.url || '') + '" ' +
                'placeholder="粘贴这个商品的链接">' +
              '<button class="btn btn-ghost btn-sm pipe-url-clear" data-clear-url="' + gi +
                '" title="清空这一组的链接">清空</button>' +
            '</div>' +
          '</div>' +

          /* ---- 这一组的挂购物车开关 ---- */
          '<div class="field pipe-cart-field">' +
            '<label class="pipe-switch" for="pipeCart' + gi + '">' +
              '<input type="checkbox" class="pipe-cart" data-gi="' + gi + '" ' +
                'id="pipeCart' + gi + '"' + (g.cart ? ' checked' : '') + '>' +
              '<span>挂购物车</span>' +
            '</label>' +
            '<div class="field-tip pipe-cart-tip" data-cart-tip="' + gi + '"></div>' +
          '</div>' +

          '<div class="pipe-accs">' +
            ROLES.map((r) => accBlock(r, gi)).join('') +
          '</div>' +
          '<div class="field pipe-prompt-field">' +
            '<label>豆包提示词</label>' +
            '<textarea class="pipe-prompt" data-gi="' + gi + '" rows="3" ' +
              'placeholder="描述你想要的视频效果，如：展示商品细节，自然微动作，10秒，竖版 9:16">' +
              esc(g.prompt || '') + '</textarea>' +
          '</div>' +
          (/* ★ 标签改到审核台抽，这里不显示 */ '') +
          musicBlock(gi) +
          groupSettingsBlock(gi) +
        '</div>';
    }).join('');

    // 下拉的选项要单独刷（这样改一组的选择不会把别的组重画、输入框不会失焦）
    refreshSelects();
    renderGroupCount();
    bindGroupEvents();
  }

  /**
   * 两张上传图（每组一份）：**脸图** + **背景图**。
   *
   * 用户原话：「对于每一小组的链接的最上方有两个上传图片的按钮」，
   * 并且说明这两张图 + 后端按链接截的商品图 = 一次发给豆包三张：
   *   ① 脸的图   -> 让生成的人物用这张脸
   *   ② 商品截图 -> 人物穿的衣服（后端截，前端不用管）
   *   ③ 背景图   -> 视频的背景用这张
   *
   * ⚠ 这里**只能用 class 不能用 id** —— 组是动态渲染的，渲染几组就有几份，
   *   同一页出现多个同名 id 是非法 HTML，而且 el() 只会拿到第一个。
   *   事件也全走 bindGroupEvents 的委托（挂到容器上，重画不会丢）。
   */
  function imgBlock(gi) {
    const g = P.groups[gi] || {};
    return '' +
      '<div class="field pipe-img-field" data-img-gi="' + gi + '">' +
        '<label>参考图 <span class="opt">可选。这两张 + 自动截的商品图，一共三张发给豆包</span></label>' +
        '<div class="pipe-img-row">' +

          // ---- 脸的图 ----
          '<div class="pipe-img-slot" data-img-kind="face">' +
            '<div class="pipe-img-head">😊 脸的图</div>' +
            '<div class="pipe-img-body">' +
              '<div class="pipe-img-thumb" data-img-thumb="face">' +
                thumbHtml(g.face_url, '脸图') +
              '</div>' +
              '<div class="pipe-img-meta">' +
                '<button type="button" class="btn btn-ghost btn-sm pipe-img-pick" ' +
                  'data-img-pick="face" data-gi="' + gi + '">选择图片</button>' +
                '<button type="button" class="pipe-img-x' + (g.face_url ? '' : ' hidden') + '" data-img-clear="face" ' +
                  'data-gi="' + gi + '" title="移除这张">✕</button>' +
                '<span class="field-tip pipe-img-status" data-img-status="face">' +
                  esc(imgStatusText(g, 'face')) + '</span>' +
              '</div>' +
            '</div>' +
            // accept 要限定图片，不然用户能选到视频，上传上去后端也不认
            '<input type="file" class="pipe-img-file" data-img-file="face" ' +
              'data-gi="' + gi + '" accept="image/*" hidden>' +
            '<div class="field-tip">让豆包生成的人物用这张脸</div>' +
          '</div>' +

          // ---- 背景图 ----
          '<div class="pipe-img-slot" data-img-kind="bg">' +
            '<div class="pipe-img-head">🏞 背景图</div>' +
            '<div class="pipe-img-body">' +
              '<div class="pipe-img-thumb" data-img-thumb="bg">' +
                thumbHtml(g.bg_url, '背景图') +
              '</div>' +
              '<div class="pipe-img-meta">' +
                '<button type="button" class="btn btn-ghost btn-sm pipe-img-pick" ' +
                  'data-img-pick="bg" data-gi="' + gi + '">选择图片</button>' +
                '<button type="button" class="pipe-img-x' + (g.bg_url ? '' : ' hidden') + '" data-img-clear="bg" ' +
                  'data-gi="' + gi + '" title="移除这张">✕</button>' +
                '<span class="field-tip pipe-img-status" data-img-status="bg">' +
                  esc(imgStatusText(g, 'bg')) + '</span>' +
              '</div>' +
            '</div>' +
            '<input type="file" class="pipe-img-file" data-img-file="bg" ' +
              'data-gi="' + gi + '" accept="image/*" hidden>' +
            '<div class="field-tip">视频的背景用这张</div>' +
          '</div>' +

        '</div>' +
      '</div>';
  }

  /** 缩略图：有图就显示图，没有就显示一个占位方框（不是破图） */
  function thumbHtml(url, alt) {
    if (!url) {
      return '<span class="pipe-img-holder">' + esc(alt) + '</span>';
    }
    return '<img src="' + esc(url) + '" alt="' + esc(alt) + '" loading="lazy" ' +
           'decoding="async">';
  }

  /** 「已选：xxx.jpg · 3.2 MB」这种状态文字 */
  function imgStatusText(g, kind) {
    const name = kind === 'face' ? g.face_name : g.bg_name;
    const size = kind === 'face' ? g.face_size : g.bg_size;
    if (!name) return '还没选';
    return '已选：' + name + (size ? ' · ' + size : '');
  }

  /**
   * 把某一组某一张图的显示刷一下（缩略图 + 状态 + ✕ 按钮的显隐）。
   * 不重画整块 —— 重画会让别处正在输入的框失焦。
   */
  function syncImg(gi, kind) {
    const g = P.groups[gi];
    if (!g) return;
    const url = kind === 'face' ? g.face_url : g.bg_url;
    const thumb = document.querySelector(
      '.pipe-img-field[data-img-gi="' + gi + '"] [data-img-thumb="' + kind + '"]');
    if (thumb) {
      thumb.innerHTML = thumbHtml(url, kind === 'face' ? '脸图' : '背景图');
    }
    const st = document.querySelector(
      '.pipe-img-field[data-img-gi="' + gi + '"] [data-img-status="' + kind + '"]');
    if (st) st.textContent = imgStatusText(g, kind);
    const x = document.querySelector(
      '.pipe-img-field[data-img-gi="' + gi + '"] [data-img-clear="' + kind + '"]');
    if (x) x.classList.toggle('hidden', !url);
  }

  /**
   * 上传一张图（脸图 / 背景图）。
   *
   * ⚠ 必须用 FormData + fetch —— 全局的 post() 发的是 JSON，传不了文件。
   * 走的是现有的 POST /api/upload（字段名 file），
   * 它返回 {ok, file:{name, rel_path, path, ...}, files:[...]}。
   * 提交给后端的是 **rel_path**（如 data/uploads/xxx.jpg）——
   * 后端 _upload_image 对相对路径会自己按项目根解析。
   */
  function uploadImg(file) {
    return new Promise((resolve, reject) => {
      if (!file) { reject(new Error('没选文件')); return; }
      if (file.type && file.type.indexOf('image/') !== 0) {
        reject(new Error('这不是图片文件（' + (file.type || '未知类型') + '）'));
        return;
      }
      if (file.size > 20 * 1024 * 1024) {
        reject(new Error('图片太大了（' + Math.round(file.size / 1048576) + ' MB），最多 20 MB'));
        return;
      }
      const fd = new FormData();
      fd.append('file', file);
      fetch('/api/upload', { method: 'POST', body: fd })
        .then((res) => res.json().catch(() => ({})).then((d) => {
          const one = (d && (d.file || (d.files && d.files[0]))) || null;
          if (!res.ok || !d || d.ok === false || !one) {
            throw new Error((d && (d.error || d.message)) || ('上传失败 ' + res.status));
          }
          if (one.kind && one.kind !== 'image') {
            throw new Error('这个接口说它不是图片（' + one.kind + '）');
          }
          return {
            path: one.rel_path || one.path || '',
            name: one.original_name || one.name || file.name,
            // 缩略图走 /uploads/<存下来的文件名>
            url: one.name ? ('/uploads/' + one.name) : '',
            size: one.size_text || '',
          };
        }))
        .then(resolve)
        .catch(reject);
    });
  }

  /** 一组里某一个角色的那块（label + 下拉 + 状态点） */
  function accBlock(role, gi) {
    return '' +
      '<div class="pipe-acc">' +
        '<label>第 ' + (gi + 1) + ' 组 · ' + role.label + '</label>' +
        '<div class="pipe-acc-sub">' + role.sub + '</div>' +
        '<select class="pipe-acc-sel" data-gi="' + gi + '" data-role="' + role.key + '"></select>' +
        '<div class="pipe-acc-state">' +
          '<span class="pipe-dot pipe-dot-off" data-dot="' + gi + '-' + role.key + '"></span>' +
          '<span class="pipe-acc-text" data-txt="' + gi + '-' + role.key + '">未选择</span>' +
        '</div>' +
      '</div>';
  }

  /** 标签区（★ 2026-11-04 起不再显示：标签改到审核台按库随机抽） */
  function tagBlock(gi) {
    return '';
  }
  function _tagBlockUnused(gi) {
    return '' +
      '<div class="field pipe-tag-field">' +
        '<label>视频标签</label>' +
        '<div class="pipe-tag-row">' +
          '<input type="text" class="pipe-tag-input" data-gi="' + gi + '" ' +
            'placeholder="输入标签后回车，如：女装">' +
          '<button class="btn btn-ghost btn-sm pipe-tag-rand" data-rand="' + gi + '" ' +
            'title="从标签库里随机挑 3 个词">🎲 随机选 3 个</button>' +
          '<button class="btn btn-ghost btn-sm pipe-tag-clear" data-clear="' + gi + '" ' +
            'title="清空这一组的标签">🗑 清空标签</button>' +
        '</div>' +
        '<div class="pipe-tag-list" data-tags="' + gi + '"></div>' +
        '<div class="field-tip">留空也可以；发布会把这些标签加进作品的话题里。' +
          '随机词来自「标签库」' +
          '<span class="pipe-pool-count"></span> · ' +
          // ⚠ 这里必须用 class 不能用 id —— 每组都会渲染一份，
          //   同一页出现多个同名 id 是非法 HTML，而且 el() 只会拿到第一个
          '<button type="button" class="pipe-link-btn pipe-tag-pool">管理标签库</button>' +
        '</div>' +
      '</div>';
  }

  /**
   * 背景音乐区（每组一份）。
   *
   * ⚠ 这里**只能用 class 不能用 id** —— 组是动态渲染的，渲染几组就有几份，
   *   同一页出现多个同名 id 是非法 HTML，而且 el() 只会拿到第一个。
   *   事件也全走 bindGroupEvents 的委托（挂到容器上，重画不会丢）。
   */
  function musicBlock(gi) {
    const g = P.groups[gi] || {};
    const label = g.music_file ? ('已选：' + (g.music_name || g.music_file)) : '还没选文件';
    return '' +
      '<div class="field pipe-music-field" data-music-box data-music-gi="' + gi + '">' +
        '<label>背景音乐 <span class="opt">可选。发布时抖音会把音乐加到作品上</span></label>' +
        '<select class="pipe-music-mode" data-gi="' + gi + '" data-music-mode>' +
          (window.MUSIC ? MUSIC.optionsHtml() : '') +
        '</select>' +

        '<div class="music-row hidden" data-music-when="hot">' +
          '<div class="field-tip" data-music-hot-tip></div>' +
        '</div>' +

        '<div class="music-row hidden" data-music-when="search">' +
          '<input type="text" class="pipe-music-keyword" data-gi="' + gi + '" ' +
            'value="' + esc(g.music_keyword || '') + '" ' +
            'placeholder="歌名或歌手，如：起风了">' +
          '<div class="field-tip">发布时去音乐库搜这个名字，用搜到的第一首。</div>' +
        '</div>' +

        '<div class="music-row hidden" data-music-when="upload">' +
          '<div class="music-bar">' +
            '<button type="button" class="btn btn-ghost btn-sm pipe-music-pick" ' +
              'data-music-pick="' + gi + '">🎵 选择音乐文件</button>' +
            // accept 也要带上：不然用户能选到视频/文档，上传上去后端也不认
            '<input type="file" class="pipe-music-file" data-gi="' + gi + '" ' +
              'accept="' + (window.MUSIC ? MUSIC.ACCEPT : 'audio/*') + '" hidden>' +
            '<span class="field-tip pipe-music-status" data-music-status="' + gi + '">' +
              esc(label) + '</span>' +
          '</div>' +
          '<div class="field-tip">支持 mp3 / wav / m4a / aac / flac / ogg，最大 50 MB。</div>' +
        '</div>' +

        '<div class="field-tip">留空就是不配音乐，抖音会给个默认的。</div>' +
      '</div>';
  }

  /** 把某一组音乐区的显示状态刷一下（不重画整块，免得输入框失焦） */
  function syncMusic(gi) {
    const box = document.querySelector('.pipe-music-field[data-music-gi="' + gi + '"]');
    if (box && window.MUSIC) MUSIC.sync(box);
    const st = document.querySelector('[data-music-status="' + gi + '"]');
    const g = P.groups[gi];
    if (st && g) {
      st.textContent = g.music_file
        ? ('已选：' + (g.music_name || g.music_file))
        : '还没选文件';
    }
  }

  /**
   * 只刷新下拉的选项（不重画整块）。
   *
   * 为什么不整块重画：改第 1 组的账号时，第 2、3 组的下拉要去掉那个账号 ——
   * 但重画整块会让正在输入的提示词失焦。所以选项单独刷。
   */
  function refreshSelects() {
    // 被「别组抢走账号」而被迫改选的，收集起来最后统一告诉用户一声 ——
    // 否则用户会发现「我明明选了 B，怎么自己变成 C 了」，却不知道是被别组占了
    const changed = [];

    P.groups.forEach((g, gi) => {
      ROLES.forEach((r) => {
        const sel = document.querySelector(
          '.pipe-acc-sel[data-gi="' + gi + '"][data-role="' + r.key + '"]');
        if (!sel) return;

        const list = optionsFor(r.key, gi);
        const cur = g[r.key] || '';

        if (!list.length) {
          sel.innerHTML = '<option value="">（没有更多可用账号）</option>';
          sel.value = '';
          if (cur) changed.push('第 ' + (gi + 1) + ' 组的' + r.label);
          g[r.key] = '';
        } else {
          sel.innerHTML = '<option value="">（请选择）</option>' + list.map((a) => {
            const mark = accReady(a) ? '● ' : '○ ';
            const tip = a.status_text ? '（' + a.status_text + '）' : '';
            // ★ 豆包号今日额度已满 -> 标出来并且不让选
            // ★ 购物车上限的发布号要标出来
            if (r.key === 'publish' && a.cart_limit) {
              return '<option value="' + esc(a.id) + '">' +
                esc(mark + a.name + tip + '（购物车上限）') + '</option>';
            }
            if (r.key === 'doubao' && a.doubao_quota_full) {
              return '<option value="' + esc(a.id) + '" disabled>' +
                esc(mark + a.name + '（今日额度已满 ' +
                    (a.doubao_quota_used || 0) + '/' +
                    (a.doubao_quota_limit || 0) + '，不能选）') +
                '</option>';
            }
            return '<option value="' + esc(a.id) + '">' + esc(mark + a.name + tip) + '</option>';
          }).join('');
          // 当前选的还在候选里就保留；否则退回第一个可用的
          if (cur && list.some((a) => a.id === cur)) {
            sel.value = cur;
          } else if (!cur) {
            sel.value = '';
          } else {
            sel.value = list[0].id;
            g[r.key] = list[0].id;
            changed.push('第 ' + (gi + 1) + ' 组的' + r.label + '（换成 ' + list[0].name + '）');
          }
        }
        paintDot(gi, r.key);
      });
      paintTags(gi);
      paintFlow(gi);
    });

    if (changed.length) {
      setStatus('这些账号被别的组占用了，已自动调整：' + changed.join('、'), 'err');
    }
  }

  /** 状态点：绿=已登录，红=要重登，灰=没选 */
  function paintDot(gi, role) {
    const dot = document.querySelector('[data-dot="' + gi + '-' + role + '"]');
    const txt = document.querySelector('[data-txt="' + gi + '-' + role + '"]');
    if (!dot || !txt) return;
    const acc = findAcc(role, P.groups[gi] ? P.groups[gi][role] : '');
    if (!acc) {
      dot.className = 'pipe-dot pipe-dot-off';
      txt.textContent = '未选择';
      return;
    }
    dot.className = 'pipe-dot ' + (accReady(acc) ? 'pipe-dot-ok' : 'pipe-dot-bad');
    txt.textContent = acc.status_text || (accReady(acc) ? '已登录' : '需要登录');
  }

  /** 这一组的流程说明（账号名跟着下拉实时更新） */
  function paintFlow(gi) {
    const box = document.querySelector('[data-flow="' + gi + '"]');
    if (!box || !P.groups[gi]) return;
    const g = P.groups[gi];
    const pub = nameOf('publish', g.publish) || '（发布账号）';
    const buy = nameOf('buyin', g.buyin) || '（百应账号）';
    const dou = nameOf('doubao', g.doubao) || '（豆包账号）';
    box.innerHTML = '① <strong>' + esc(buy) + '</strong> 截图 → ' +
                    '② <strong>' + esc(dou) + '</strong> 生成 → ' +
                    '③ <strong>' + esc(pub) + '</strong> 发布';
  }

  /** 标签 chips */
  function paintTags(gi) {
    const box = document.querySelector('[data-tags="' + gi + '"]');
    if (!box || !P.groups[gi]) return;
    const tags = P.groups[gi].tags || [];
    if (!tags.length) {
      box.innerHTML = '<span class="pipe-tag-empty">还没有标签</span>';
      return;
    }
    box.innerHTML = tags.map((t, ti) =>
      '<span class="pipe-tag">' + esc(t) +
      '<button class="pipe-tag-x" data-tagdel="' + gi + '-' + ti + '" title="删掉这个标签">✕</button>' +
      '</span>').join('');
  }

  function renderGroupCount() {
    const box = el('pipeGroupCount');
    if (box) {
      box.textContent = P.groups.length > 1
        ? ('共 ' + P.groups.length + ' 组，会同时跑')
        : '';
    }
    const add = el('btnPipeAddGroup');
    if (add) {
      const full = P.groups.length >= MAX_GROUPS;
      add.disabled = full;
      add.title = full ? ('最多 ' + MAX_GROUPS + ' 组') : '再加一组账号，多窗口同时发布';
    }
  }

  /* ======================================================================
     绑定（用事件委托，只绑一次）

     ⚠ 为什么必须用委托：标签 chips / 下拉选项这些是**动态重画**的
     （paintTags 直接换 innerHTML），绑在元素上的监听会随着旧元素一起没了。
     委托到容器上就永远不会丢。
     ====================================================================== */

  function bindGroupEvents() {
    const box = el('pipeGroups');
    if (!box || box.__pipeBound) return;
    box.__pipeBound = true;

    // ---- 需求1/2/3/4：每组设置区（data-gk）----
    //   ⚠ 必须放在 box 赋值**之后**：以前放前面会报
    //     "Cannot access 'box' before initialization"，监听器挂不上，
    //     而且会把后面音乐/标签的绑定一起打断。
    box.addEventListener('input', function (ev) {
      handleGroupSetting(ev.target, false);
    });
    box.addEventListener('change', function (ev) {
      handleGroupSetting(ev.target, true);
    });

    // ---- change：每组的音乐模式 ----
    box.addEventListener('change', (e) => {
      const mm = e.target.closest('.pipe-music-mode');
      if (mm) {
        const gi = parseInt(mm.dataset.gi, 10);
        if (P.groups[gi]) P.groups[gi].music_mode = mm.value || 'none';
        syncMusic(gi);
        hint('');
        return;
      }
      // 每组选了自己的音乐文件 -> 上传，把后端返回的路径存进这一组
      const mf = e.target.closest('.pipe-music-file');
      if (mf) {
        const gi = parseInt(mf.dataset.gi, 10);
        const f = mf.files && mf.files[0];
        if (!f || !P.groups[gi] || !window.MUSIC) return;
        const st = document.querySelector('[data-music-status="' + gi + '"]');
        if (st) st.textContent = '正在上传 ' + f.name + '…';
        // ⚠ 用 FormData（MUSIC.upload 里做的），post() 发的是 JSON 传不了文件
        MUSIC.upload(f).then((d) => {
          P.groups[gi].music_file = d.path;
          P.groups[gi].music_name = d.name || f.name;
          const bits = [P.groups[gi].music_name];
          if (d.size_text) bits.push(d.size_text);
          if (d.duration_text) bits.push(d.duration_text);
          if (st) st.textContent = '已选：' + bits.join(' · ');
          toast('第 ' + (gi + 1) + ' 组音乐已上传', 'ok');
          hint('');
        }).catch((err) => {
          P.groups[gi].music_file = '';
          P.groups[gi].music_name = '';
          if (st) st.textContent = '上传失败：' + err.message;
          toast(err.message, 'err');
        });
        return;
      }
      // 每组的两张参考图（脸 / 背景）—— 选了文件就上传，把后端返回的路径存进这一组
      const inf = e.target.closest('.pipe-img-file');
      if (inf) {
        const gi = parseInt(inf.dataset.gi, 10);
        const kind = inf.dataset.imgFile || 'face';
        const f = inf.files && inf.files[0];
        const g = P.groups[gi];
        if (!f || !g) return;
        const st = document.querySelector(
          '.pipe-img-field[data-img-gi="' + gi + '"] [data-img-status="' + kind + '"]');
        if (st) st.textContent = '正在上传 ' + f.name + '…';
        // ⚠ FormData（uploadImg 里做的），post() 发的是 JSON 传不了文件
        uploadImg(f).then((d) => {
          if (kind === 'face') {
            g.face_image = d.path; g.face_name = d.name;
            g.face_url = d.url; g.face_size = d.size;
          } else {
            g.bg_image = d.path; g.bg_name = d.name;
            g.bg_url = d.url; g.bg_size = d.size;
          }
          syncImg(gi, kind);
          toast('第 ' + (gi + 1) + ' 组' + (kind === 'face' ? '脸图' : '背景图') +
                '已上传', 'ok');
          hint('');
        }).catch((err) => {
          if (kind === 'face') {
            g.face_image = ''; g.face_name = ''; g.face_url = ''; g.face_size = '';
          } else {
            g.bg_image = ''; g.bg_name = ''; g.bg_url = ''; g.bg_size = '';
          }
          syncImg(gi, kind);
          toast(err.message, 'err');
        }).then(() => {
          // 让同一个文件能再选一次（不然第二次选同名文件不触发 change）
          try { inf.value = ''; } catch (e2) { /* 忽略 */ }
        });
        return;
      }
      // 购物车（每组各自一个）
      const cart = e.target.closest('.pipe-cart');
      if (cart) {
        const ci = parseInt(cart.dataset.gi, 10);
        if (P.groups[ci]) {
          P.groups[ci].cart = !!cart.checked;
          P.groups[ci].__cartTouched = true;
          renderCartTip(ci);
        }
        return;
      }
      const sel = e.target.closest('.pipe-acc-sel');
      if (!sel) return;
      const gi = parseInt(sel.dataset.gi, 10);
      const role = sel.dataset.role;
      if (!P.groups[gi]) return;
      P.groups[gi][role] = sel.value || '';
      refreshSelects();
      hint('');
    });

    // ---- input：每组的商品链接 / 提示词（边打边存，重画也不会丢）----
    box.addEventListener('input', (e) => {
      const url = e.target.closest('.pipe-url');
      if (url) {
        const ui = parseInt(url.dataset.gi, 10);
        if (P.groups[ui]) P.groups[ui].url = url.value;
        hint('');
        return;
      }
      const mk = e.target.closest('.pipe-music-keyword');
      if (mk) {
        const mi = parseInt(mk.dataset.gi, 10);
        if (P.groups[mi]) P.groups[mi].music_keyword = mk.value;
        hint('');
        return;
      }
      // ★ 批量间隔输入框
      const gap = e.target.closest('.pipe-gap-inp');
      if (gap) {
        const gi3 = parseInt(gap.dataset.gapGi, 10);
        if (P.groups[gi3]) P.groups[gi3].schedule_hours = gap.value;
        return;
      }
      const ta = e.target.closest('.pipe-prompt');
      if (!ta) return;
      const gi = parseInt(ta.dataset.gi, 10);
      if (P.groups[gi]) P.groups[gi].prompt = ta.value;
    });

    // ---- click：每组的「清空」链接按钮 / 「管理标签库」 ----
    box.addEventListener('click', (e) => {
      // ★ 批量清单：点 × 去掉某个商品（2026-10-28）
      const idel = e.target.closest('[data-item-del-gi]');
      if (idel) {
        e.preventDefault();
        e.stopPropagation();
        const gi0 = parseInt(idel.dataset.itemDelGi, 10);
        const g0 = P.groups[gi0];
        const ii0 = parseInt(idel.dataset.itemDelIi, 10);
        if (g0 && g0.items && g0.items[ii0]) {
          g0.items.splice(ii0, 1);
          // ★ 删掉第 1 个时，链接框自动换成新的第 1 个
          g0.url = (g0.items[0] && g0.items[0].url) || '';
          renderGroups();
          const ui = document.querySelector('.pipe-url[data-gi="' + gi0 + '"]');
          if (ui) ui.value = g0.url || '';
        }
        return;
      }
      // 标签库按钮在**动态渲染的组里**，所以必须走委托 ——
      // bind() 跑的时候这些元素还不存在，直接 addEventListener 会绑不上
      if (e.target.closest('.pipe-tag-pool')) { openTagPool(); return; }
      // 每组自己的「选择图片」（脸图 / 背景图）—— 点了就打开**这一组**的 file 框
      const ip = e.target.closest('[data-img-pick]');
      if (ip) {
        const ii = parseInt(ip.dataset.gi, 10);
        const kind = ip.dataset.imgPick || 'face';
        const inp = document.querySelector(
          '.pipe-img-file[data-gi="' + ii + '"][data-img-file="' + kind + '"]');
        if (inp) inp.click();
        return;
      }
      // 每组自己的「✕ 移除」—— 只清掉这一组的这一张
      const ic = e.target.closest('[data-img-clear]');
      if (ic) {
        const ii = parseInt(ic.dataset.gi, 10);
        const kind = ic.dataset.imgClear || 'face';
        const g2 = P.groups[ii];
        if (!g2) return;
        if (kind === 'face') {
          g2.face_image = ''; g2.face_name = ''; g2.face_url = ''; g2.face_size = '';
        } else {
          g2.bg_image = ''; g2.bg_name = ''; g2.bg_url = ''; g2.bg_size = '';
        }
        syncImg(ii, kind);
        toast('第 ' + (ii + 1) + ' 组' + (kind === 'face' ? '脸图' : '背景图') + '已移除', 'ok');
        return;
      }
      // 每组自己的「选择音乐文件」—— 点了就打开**这一组**的 file 框
      const mp = e.target.closest('[data-music-pick]');
      if (mp) {
        const pi = parseInt(mp.dataset.musicPick, 10);
        const inp = document.querySelector('.pipe-music-file[data-gi="' + pi + '"]');
        if (inp) inp.click();
        return;
      }
      const clr = e.target.closest('[data-clear-url]');
      if (!clr) return;
      const ci = parseInt(clr.dataset.clearUrl, 10);
      if (P.groups[ci]) P.groups[ci].url = '';
      const inp = document.querySelector('.pipe-url[data-gi="' + ci + '"]');
      if (inp) { inp.value = ''; inp.focus(); }
      hint('');
    });

    // ---- keydown：链接框回车直接发 ----
    box.addEventListener('keydown', (e) => {
      const url = e.target.closest('.pipe-url');
      if (url && e.key === 'Enter') { e.preventDefault(); go(); return; }
    });

    // ---- keydown：标签输入框回车添加 ----
    box.addEventListener('keydown', (e) => {
      const inp = e.target.closest('.pipe-tag-input');
      if (!inp || e.key !== 'Enter') return;
      e.preventDefault();
      const gi = parseInt(inp.dataset.gi, 10);
      const added = addTags(gi, splitTags(inp.value));
      if (added) hint('');
      inp.value = '';
    });

    // ---- blur：标签输入框失焦也顺手收一下（用户可能忘了回车）----
    // 用 focusout（会冒泡）而不是 blur（不冒泡），否则委托收不到
    box.addEventListener('focusout', (e) => {
      const inp = e.target.closest('.pipe-tag-input');
      if (!inp || !inp.value.trim()) return;
      const gi = parseInt(inp.dataset.gi, 10);
      addTags(gi, splitTags(inp.value));
      inp.value = '';
    });

    // ---- click：删除标签 / 随机 / 清空 / 删组 ----
    box.addEventListener('click', (e) => {
      const tagX = e.target.closest('[data-tagdel]');
      if (tagX) {
        const parts = String(tagX.dataset.tagdel).split('-');
        const gi = parseInt(parts[0], 10);
        const ti = parseInt(parts[1], 10);
        if (P.groups[gi] && P.groups[gi].tags) {
          P.groups[gi].tags.splice(ti, 1);
          paintTags(gi);
        }
        return;
      }
      const rand = e.target.closest('[data-rand]');
      if (rand) { randomTags(parseInt(rand.dataset.rand, 10)); return; }

      const clear = e.target.closest('[data-clear]');
      if (clear) {
        const gi = parseInt(clear.dataset.clear, 10);
        if (P.groups[gi]) { P.groups[gi].tags = []; paintTags(gi); }
        return;
      }
      const del = e.target.closest('[data-del]');
      if (del) {
        if (P.groups.length <= 1) return;
        const gi = parseInt(del.dataset.del, 10);
        P.groups.splice(gi, 1);
        renderGroups();          // 组数变了要整块重画（「第 N 组」标题要重排）
      }
    });
  }

  /* ======================================================================
     标签
     ====================================================================== */

  /** 把 "女装, 秋装 童装" 拆成 ['女装','秋装','童装'] */
  function splitTags(text) {
    return String(text || '')
      .split(/[,，、\s#]+/)
      .map((x) => x.trim().replace(/^#+/, ''))
      .filter(Boolean);
  }

  /** 往某一组加标签（自动去重，最多 10 个） */
  function addTags(gi, list) {
    const g = P.groups[gi];
    if (!g) return 0;
    if (!g.tags) g.tags = [];
    let added = 0;
    (list || []).forEach((t) => {
      if (!t) return;
      if (g.tags.indexOf(t) >= 0) return;
      if (g.tags.length >= 10) return;
      g.tags.push(t);
      added += 1;
    });
    paintTags(gi);
    return added;
  }

  /**
   * 随机选 3 个标签。
   *
   * 优先级：
   *   ① **标签库**（用户可以在「管理标签库」里增删，这是主来源）
   *   ② 素材库里已有的标签（补进来，用得上就用）
   *   ③ 不够 3 个就用「类目词 hint」补（女装 → 女装、女装推荐…）
   *   ④ 还不够就补通用的（好物推荐 / 种草 …）
   * 结果不能跟本组已有的重复。
   */
  function randomTags(gi) {
    const g = P.groups[gi];
    if (!g) return [];
    const have = g.tags || [];
    const pool = [];

    const push = (arr) => {
      const a = (arr || []).slice();
      shuffle(a);
      a.forEach((t) => {
        const w = String(t || '').trim();
        if (w && pool.indexOf(w) < 0) pool.push(w);
      });
    };

    // ① 标签库（主来源）
    push(P.pool);
    // ② 素材库标签
    push(P.allTags);
    // ③ 类目词
    const hintWord = (P.tagHint || '').trim();
    if (hintWord) {
      push([hintWord, hintWord + '推荐', hintWord + '穿搭', hintWord + '分享',
            hintWord + '好物']);
    }
    // ④ 通用词
    push(FALLBACK_TAGS);

    // 挑 3 个没在本组出现过的
    const picked = [];
    for (let i = 0; i < pool.length && picked.length < 3; i += 1) {
      const t = pool[i];
      if (have.indexOf(t) >= 0 || picked.indexOf(t) >= 0) continue;
      picked.push(t);
    }
    if (!picked.length) {
      setStatus('标签已经够多了，或者没有可用的标签来源', 'err');
      return [];
    }
    addTags(gi, picked);
    setStatus('已随机加入 ' + picked.length + ' 个标签', 'ok');
    return picked;
  }

  function shuffle(arr) {
    for (let i = arr.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      const t = arr[i]; arr[i] = arr[j]; arr[j] = t;
    }
    return arr;
  }

  function loadTags() {
    return api('/api/pipeline/tags').then((d) => {
      if (!d || !d.ok) return;
      P.allTags = Array.isArray(d.tags) ? d.tags : [];
      P.pool = Array.isArray(d.pool) ? d.pool : [];
      P.tagHint = d.hint || '';
      paintPoolCount();
    }).catch(() => { /* 拉不到就只用兜底词 */ });
  }

  /** 标签区那行小字里的「标签库当前 N 个词」（每组一份，都要刷） */
  function paintPoolCount() {
    const n = (P.pool || []).length;
    const txt = n ? '（当前 ' + n + ' 个词）' : '（还是空的）';
    document.querySelectorAll('.pipe-pool-count').forEach((box) => {
      box.textContent = txt;
    });
  }

  /* ======================================================================
     标签库弹窗（「🎲 随机选 3 个」就是从这里面挑词）
     ====================================================================== */

  function openTagPool() {
    const box = el('tagPoolModal');
    if (!box) return;
    box.classList.remove('hidden');
    loadTags().then(paintTagPool);
    const inp = el('tagPoolInput');
    if (inp) { inp.value = ''; setTimeout(() => inp.focus(), 50); }
  }

  function closeTagPool() {
    const box = el('tagPoolModal');
    if (box) box.classList.add('hidden');
  }

  function tagPoolOpen() {
    const box = el('tagPoolModal');
    return !!box && !box.classList.contains('hidden');
  }

  function paintTagPool() {
    const list = el('tagPoolList');
    const empty = el('tagPoolEmpty');
    const cnt = el('tagPoolCount');
    const pool = P.pool || [];
    if (cnt) cnt.textContent = '标签库当前 ' + pool.length + ' 个词';
    if (empty) empty.classList.toggle('hidden', pool.length > 0);
    if (!list) return;
    list.innerHTML = pool.map((t) =>
      '<span class="tagpool-chip">' + esc(t) +
        '<button class="tagpool-chip-x" data-pool-del="' + esc(t) +
        '" title="从标签库删掉">✕</button></span>').join('');
  }

  function tagPoolAdd() {
    const inp = el('tagPoolInput');
    if (!inp) return;
    const text = (inp.value || '').trim();
    if (!text) return;
    // 支持中文逗号 / 英文逗号 / 顿号 / 换行，一次加多个
    const words = text.split(/[,，、\n\r]+/).map((x) => x.trim()).filter(Boolean);
    if (!words.length) return;
    post('/api/pipeline/tags', { action: 'add', tags: words }).then((d) => {
      if (!d || d.ok === false) { toast((d && (d.error || d.message)) || '添加失败', 'err'); return; }
      inp.value = '';
      return loadTags().then(() => {
        paintTagPool();
        toast(d.message || '已加进标签库', 'ok');
      });
    }).catch((e) => toast(e.message, 'err'));
  }

  function tagPoolDel(tag) {
    if (!tag) return;
    post('/api/pipeline/tags', { action: 'remove', tag: tag }).then((d) => {
      if (!d || d.ok === false) { toast((d && (d.error || d.message)) || '删除失败', 'err'); return; }
      return loadTags().then(() => {
        paintTagPool();
        toast('已从标签库删掉', 'ok');
      });
    }).catch((e) => toast(e.message, 'err'));
  }

  function tagPoolReset() {
    if (!confirm('恢复成默认的标签词？\n\n你自己加的会被清掉。')) return;
    post('/api/pipeline/tags', { action: 'reset' }).then((d) => {
      if (!d || d.ok === false) { toast((d && (d.error || d.message)) || '恢复失败', 'err'); return; }
      return loadTags().then(() => {
        paintTagPool();
        toast(d.message || '已恢复默认', 'ok');
      });
    }).catch((e) => toast(e.message, 'err'));
  }

  /* ======================================================================
     进度 / 按钮
     ====================================================================== */

  function renderProgress() {
    const wrap = el('pipeProgressWrap');
    const bar = el('pipeProgressBar');
    const btn = el('btnPipeGo');
    const pct = Math.max(0, Math.min(100, parseInt(P.progress, 10) || 0));

    if (wrap) wrap.classList.toggle('hidden', !P.running && pct <= 0);
    if (bar) bar.style.width = pct + '%';

    if (btn) {
      btn.disabled = !!P.running;
      btn.textContent = P.running ? ('运行中… ' + pct + '%') : '🚀 开始发布';
    }
    const stop = el('btnPipeStop');
    if (stop) stop.classList.toggle('hidden', !P.running);
    const add = el('btnPipeAddGroup');
    if (add) add.disabled = !!P.running || P.groups.length >= MAX_GROUPS;
  }

  /* ======================================================================
     渲染：运行日志（可能有多个任务，按任务分组）
     ====================================================================== */

  /** 要显示的任务：在跑的 + 最近跑完的（最多 6 个） */
  function jobsToShow() {
    const list = [];
    const seen = {};
    (P.jobs || []).forEach((j) => {
      if (j && j.id && !seen[j.id]) { seen[j.id] = 1; list.push(j); }
    });
    (P.doneJobs || []).forEach((j) => {
      if (j && j.id && !seen[j.id]) { seen[j.id] = 1; list.push(j); }
    });
    return list.slice(0, 6);
  }

  function renderLogs() {
    const box = el('pipeLogs');
    const badge = el('pipeStatus');
    if (!box) return;

    const list = jobsToShow();
    if (!list.length) {
      box.innerHTML = '<div class="pipe-log-empty">还没有运行过 —— ' +
                      '填好下面的信息，点「开始发布」</div>';
      if (badge) { badge.className = 'pipe-state hidden'; badge.textContent = ''; }
      return;
    }

    const runningCount = list.filter((j) => j.status === 'running' || j.status === 'pending').length;
    if (badge) {
      const st = runningCount ? 'running' : (list[0].status || 'pending');
      badge.className = 'pipe-state pipe-state-' + st;
      badge.textContent = runningCount > 1
        ? (runningCount + ' 个任务在跑')
        : (STATUS_TEXT[st] || st);
      badge.classList.remove('hidden');
    }

    // 内容没变就别重画（不然滚动位置会跳、还会闪）
    const key = list.map((j) => j.id + ':' + j.status + ':' + (j.progress || 0) + ':' +
      ((j.logs || []).length) + ':' +
      ((j.logs || []).length ? j.logs[j.logs.length - 1].msg : '')).join('|');
    if (key === P.logKey) return;
    P.logKey = key;

    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    box.innerHTML = list.map((j) => {
      const st = j.status || 'pending';
      const pct = Math.max(0, Math.min(100, parseInt(j.progress, 10) || 0));
      const logs = j.logs || [];
      return '' +
        '<div class="pipe-log-group">' +
          '<div class="pipe-log-head">' +
            '<span class="pipe-log-name">' + esc(j.nickname || '一键成片') + '</span>' +
            '<span class="pipe-state pipe-state-' + st + '">' +
              (STATUS_TEXT[st] || st) + '</span>' +
            '<span class="pipe-log-pct">' + pct + '%</span>' +
            '<span class="pipe-log-msg">' + esc(j.message || '') + '</span>' +
          '</div>' +
          '<div class="pipe-track pipe-track-sm"><i style="width:' + pct + '%"></i></div>' +
          '<div class="pipe-log-body">' + (logs.length
            ? logs.map((r) =>
                '<div class="pipe-log-line"><span class="pipe-log-t">[' + hhmmss(r.t) + ']</span> ' +
                esc(r.msg) + '</div>').join('')
            : '<div class="pipe-log-empty">任务已提交，等日志…</div>') +
          '</div>' +
        '</div>';
    }).join('');
    if (atBottom) box.scrollTop = box.scrollHeight;
  }

  /* ======================================================================
     数据
     ====================================================================== */

  /** 从 /api/state 的 jobs 里挑出 pipeline 任务 */
  function pickJobsFromState(data) {
    if (!data || !Array.isArray(data.jobs)) return [];
    return data.jobs.filter((j) => j.kind === 'pipeline');
  }

  /** 从 /api/state 取进度（轮询用，便宜） */
  function applyState(data) {
    if (!data) return;
    const list = pickJobsFromState(data);
    const running = list.filter((j) => j.status === 'running' || j.status === 'pending');
    const pct = parseInt(data.pipeline_progress, 10) || 0;

    P.jobs = running;
    // 跑完的留在 doneJobs 里，日志不会突然消失
    const done = list.filter((j) => j.status !== 'running' && j.status !== 'pending');
    if (done.length) {
      done.forEach((j) => {
        const old = P.doneJobs.findIndex((x) => x.id === j.id);
        if (old >= 0) P.doneJobs[old] = j; else P.doneJobs.unshift(j);
      });
      P.doneJobs = P.doneJobs.slice(0, 5);
    }

    const nowRunning = running.length > 0;
    const changed = nowRunning !== P.running || pct !== P.progress;
    P.running = nowRunning;
    P.progress = pct;
    if (changed) renderProgress();
    renderLogs();

    // 刚跑完：账号状态可能变了，刷一遍
    if (P.wasRunning && !nowRunning) {
      P.wasRunning = false;
      reloadAll();
    } else if (nowRunning) {
      P.wasRunning = true;
    }
  }

  /** 拉完整信息（进页面时 / 跑完之后） */
  async function loadPipeline() {
    try {
      const data = await api('/api/pipeline');
      if (!data || !data.ok) return;
      applyFull(data);
    } catch (e) {
      /* 拉不到就保持现状，别把页面搞崩 */
    }
  }

  /** 把 /api/pipeline 的返回铺到界面上 */
  function applyFull(data) {
    if (!data) return;
    P.accounts = data.accounts || { publish: [], buyin: [], doubao: [] };
    P.defaults = data.defaults || {};
    P.running = !!(data.running || (data.running_count > 0));
    P.progress = parseInt(data.progress, 10) || 0;
    P.jobs = Array.isArray(data.jobs) ? data.jobs : [];
    if (data.job) P.jobs = P.jobs.concat([data.job]);
    P.loaded = true;

    fillLast(data.last);
    renderGroups();          // 组结构建起来（里面会刷下拉选项）
    renderProgress();
    P.logKey = '';
    renderLogs();
    renderCartTip();
  }

  /** 账号列表变了要整块刷（组结构不变，只刷选项） */
  function reloadAll() {
    return loadPipeline();
  }

  /** 回填上次填过的东西 */
  function fillLast(last) {
    if (!last) return;
    // 上次的链接/购物车填进第 1 组（链接现在是每组各自的）
    const g0 = P.groups[0];
    if (g0) {
      if (!g0.url && last.url) g0.url = last.url;
      if (typeof last.cart === 'boolean' && !g0.__cartTouched) g0.cart = last.cart;
    }
    // 上次的提示词填进第 1 组
    if (last.prompt && P.groups.length && !P.groups[0].prompt) {
      P.groups[0].prompt = last.prompt;
    }
    // 上次可能是多组，把每组的链接/购物车也还原回来
    if (Array.isArray(last.tasks)) {
      last.tasks.forEach((t, i) => {
        const g = P.groups[i];
        if (!g || !t) return;
        if (t.url && !g.url) g.url = t.url;
        if (typeof t.cart === 'boolean') g.cart = t.cart;
        if (t.prompt && !g.prompt) g.prompt = t.prompt;
      });
    }
  }

  /** 每组的购物车说明（跟着这一组的勾选状态变） */
  function renderCartTip(gi) {
    const idx = (typeof gi === 'number') ? [gi] : P.groups.map((_, i) => i);
    idx.forEach((i) => {
      const tip = document.querySelector('[data-cart-tip="' + i + '"]');
      const g = P.groups[i];
      if (!tip || !g) return;
      tip.textContent = g.cart
        ? '勾选后会先检测该发布账号有没有加购物车的权限，有就自动把这组的商品链接挂上去；'
          + '没有就跳过并提示，不影响发布'
        : '不挂购物车：这组作品发出去就是纯内容，不带商品链接';
    });
  }

  /* ======================================================================
     提交
     ====================================================================== */

  /**
   * 收数据。
   *
   * 链接 / 购物车是整页共用的；账号、提示词、标签每组各一份。
   */
  function collect() {
    // 链接和购物车都是**每组各自**的，所以放进每个 task 里。
    // 顶层也带一份（后端支持"task 里没有就用顶层的"），取第 1 组的，方便老逻辑兜底。
    const tasks = P.groups.map((g, gi) => ({
      url: (g.url || '').trim(),
      // ★ 批量商品（选品页勾选过来的）：有值就按这个清单顺序发
      // ★ 批量商品之间的间隔（小时），最少 1
      schedule_hours: (function () {
        const el2 = document.querySelector('.pipe-gap-inp[data-gap-gi="' + gi + '"]');
        const raw = el2 ? el2.value : (g.schedule_hours || '');
        const v = parseFloat(String(raw || '').replace(/[^0-9.]/g, ''));
        if (!isFinite(v) || v <= 0) return 0;
        return Math.max(1, v);
      })(),
      items: (g.items || []).map(function (x) {
        return {
      review_mode: !!(el('pipeReviewMode') || {}).checked, url: String(x.url || '').trim(),
                 title: String(x.title || ''),
                 image: String(x.image || '') };
      }).filter(function (x) { return x.url; }),
      cart: !!g.cart,
      publish_account_id: g.publish || '',
      buyin_account_id: g.buyin || '',
      doubao_account_id: g.doubao || '',
      prompt: (g.prompt || '').trim(),
      tags: (g.tags || []).slice(),
      // 音乐也是每组各自的（MUSIC.collect 保证字段名跟别的入口一致）
      ...(window.MUSIC
        ? MUSIC.collect(g.music_mode, g.music_keyword, g.music_file)
        : {}),
      // 两张自己上传的图（每组各自）。不填就是空串（**不能是 undefined**，
      // 后端拿到 undefined 会拼出字符串 "undefined" 那种脏值）。
      face_image: g.face_image || '',
      bg_image: g.bg_image || '',
      // ============ 需求1/2/3/4：优先用**这一组自己的设置** ============
      // 组里没填才退回页面级（兼容旧习惯）
      opt_link: (function () {
        if (g.use_ffmpeg) return String(g.opt_link || '').trim();
        return (window.PIPE_OPT && window.PIPE_OPT.link) || '';
      })(),
      use_ffmpeg: !!g.use_ffmpeg,
      // 需求2：勾了 FFmpeg 就必须带一个抖音号（识别视频用）
      douyin_web_account_id: (g.use_ffmpeg
        ? String(g.ffmpeg_douyin || '')
        : (window.PIPE_OPT && window.PIPE_OPT.douyin) || ''),
      use_desc: (function () {
        if (g.use_desc) return true;
        var el = document.getElementById("pipeUseDesc");
        if (el) return !!el.checked;
        return !!(window.PIPE_OPT && window.PIPE_OPT.use_desc);
      })(),
      cart_short_title: (function () {
        var own = String(g.short_title || '').trim();
        if (own) return own.slice(0, 10);
        var el = document.getElementById('pipeShortTitle');
        return el ? String(el.value || '').trim().slice(0, 10) : '';
      })(),
      video_seconds: (function () {
        var own = parseInt(String(g.video_seconds || '').replace(/[^0-9]/g, ''), 10);
        if (isFinite(own) && own >= 4 && own <= 15) return own;
        var el = document.getElementById('pipeVidSec');
        if (!el) return 0;
        var v = parseInt(String(el.value || '').replace(/[^0-9]/g, ''), 10);
        if (!isFinite(v) || v < 4 || v > 15) return 0;
        return v;
      })(),
      opt_target_seconds: (function () {
        if (g.use_duration) {
          var v2 = parseFloat(String(g.duration_sec || '').replace(/[^0-9.]/g, ''));
          if (isFinite(v2) && v2 >= 1 && v2 <= 60) return v2;
        }
        var cb = document.getElementById('pipeUseDur');
        var el = document.getElementById('pipeDurSec');
        if (!cb || !el || !cb.checked) return 0;
        var v = parseFloat(String(el.value || '').replace(/[^0-9.]/g, ''));
        if (!isFinite(v) || v < 1 || v > 60) return 0;
        return v;
      })(),
      // 需求4：这一组要不要做自主声明
      //   ★ 直接读页面上的勾选框 —— 随机选标签会重画整组，
      //     只信内存状态会出现取消了又自己勾上的问题。
      declare_ai: (function () {
        var el = document.querySelector(
          '.pipe-gset[data-gset="' + gi + '"] [data-gk="declare_ai"]');
        if (el) return !!el.checked;
        return (g.declare_ai !== false);
      })(),
    }));
    const first = tasks[0] || { url: '', cart: true };
    return { url: first.url, cart: first.cart, tasks: tasks };
  }

  function validate(req) {
    if (!req.tasks.length) return '至少要有一组';

    // 每组的链接和账号都要齐 —— 提示里必须说清是第几组，不然用户不知道改哪个
    for (let i = 0; i < req.tasks.length; i += 1) {
      const t = req.tasks[i];
      const no = i + 1;
      if (!t.url) return '第 ' + no + ' 组：请粘贴商品链接';
      if (!/^https?:\/\//i.test(t.url) && t.url.indexOf('.') < 0) {
        return '第 ' + no + ' 组：这个链接看起来不对，请粘贴完整的商品链接';
      }
      if (!t.publish_account_id) return '第 ' + no + ' 组：请选择发布账号';
      if (!t.buyin_account_id) return '第 ' + no + ' 组：请选择百应账号（用它按链接截图）';
      if (!t.doubao_account_id) return '第 ' + no + ' 组：请选择豆包账号（用它生成视频）';
      // 背景音乐：选了"搜索"没填歌名 / 选了"上传"没选文件 —— 都要拦下来
      if (window.MUSIC) {
        const mErr = MUSIC.validate(t.music_mode, t.music_keyword, t.music_file,
                                    '第 ' + no + ' 组：');
        if (mErr) return mErr;
      }
    }

    // 兜底：**同一个账号不能出现在两个组里**（下拉已经去重，这里再挡一道）
    //
    // ⚠ 判定范围是「跨组」，而且**不分角色** ——
    //   第 1 组的豆包号 = 第 2 组的发布号，一样会抢登录态，也要拦。
    //   但**同一组内**是允许的：一个号可以同时当发布号和豆包号
    //   （它本来就可能同时有这两个角色），之前这里没区分，把用户正常的选择也拦了。
    const ROLE_LABEL = { publish_account_id: '发布账号', buyin_account_id: '百应账号',
                         doubao_account_id: '豆包账号' };
    const firstUse = {};       // 账号id -> { group, role }
    for (let i = 0; i < req.tasks.length; i += 1) {
      const t = req.tasks[i];
      for (const role of ['publish_account_id', 'buyin_account_id', 'doubao_account_id']) {
        const id = t[role];
        if (!id) continue;
        const prev = firstUse[id];
        if (prev && prev.group !== i) {
          const nm = nameOf(role.replace('_account_id', ''), id) || id;
          return '「' + nm + '」被第 ' + (prev.group + 1) + ' 组的' + ROLE_LABEL[prev.role] +
                 ' 和第 ' + (i + 1) + ' 组的' + ROLE_LABEL[role] +
                 ' 同时选了 —— 同一个号开两个窗口会互相抢登录态，请换一个。' +
                 '（同一组里把一个号同时当两个角色是可以的）';
        }
        if (!prev) firstUse[id] = { group: i, role: role };
      }
    }
    return '';
  }

  /**
   * 提交。
   *
   * 用自己发一次而不是全局 post()：虽然 app.js 的 api() 现在 error/message
   * 都认了，这里再兜一层，保证失败原因一定能显示出来。
   */
  async function postPipeline(body) {
    const res = await fetch('/api/pipeline', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok || (data && data.ok === false)) {
      const why = (data && (data.message || data.error)) || ('请求失败 ' + res.status);
      throw new Error(why);
    }
    return data || {};
  }

  async function go() {
    let req;
    try {
      req = collect();
    } catch (e) {
      // 任何取值异常都要让用户看到，绝不"点了没反应"
      toast('读取表单失败：' + (e && e.message ? e.message : e), 'err');
      return;
    }
    const bad = validate(req);
    if (bad) {                       // 校验不过就直接拦下，不发请求
      hint(bad);
      setStatus(bad, 'err');
      return;
    }
    hint('');
    const btn = el('btnPipeGo');
    if (btn) btn.disabled = true;
    try {
      const res = await postPipeline(req);
      const n = (res && res.job_ids && res.job_ids.length) || req.tasks.length;
      setStatus((res && res.message) || ('已开始 ' + n + ' 个任务，会同时跑'), 'ok');
      P.running = true;
      P.progress = 0;
      P.jobs = [];
      P.doneJobs = [];
      P.logKey = '';
      renderProgress();
      renderLogs();
      startPolling();
    } catch (e) {
      setStatus(e.message || '提交失败', 'err');
      hint(e.message || '提交失败');
      if (btn) btn.disabled = false;
      renderProgress();
    }
  }

  /* ======================================================================
     轮询：只在停在这一页时跑
     ====================================================================== */
  function startPolling() {
    if (P.timer) return;
    P.timer = setInterval(async () => {
      if (!P.active) { stopPolling(); return; }
      try {
        const data = await api('/api/state');
        applyState(data);
      } catch (e) { /* 网络抖动就跳过这一轮 */ }
    }, 1500);
  }

  function stopPolling() {
    if (P.timer) { clearInterval(P.timer); P.timer = null; }
  }

  /* ======================================================================
     账号列表实时刷新
     用户反馈：在控制台新加了百应号，一键成片页的下拉里没有 —— 得关掉软件重开才有。
     所以：进页面刷一次 + 停留期间每 10 秒刷一次。刷新只动下拉选项，
     已经填好的提示词/标签不受影响。
     ====================================================================== */
  function startAccTimer() {
    if (P.accTimer) return;
    stopAccTimer();
    P.accTimer = setInterval(() => {
      if (!P.active) { stopAccTimer(); return; }
      api('/api/pipeline').then((data) => {
        if (!data || !data.ok) return;
        P.accounts = data.accounts || P.accounts;
        P.defaults = data.defaults || P.defaults;
        refreshSelects();          // 只刷选项，不重画整块（输入框不会失焦）
      }).catch(() => {});
    }, 10000);
  }

  function stopAccTimer() {
    if (P.accTimer) { clearInterval(P.accTimer); P.accTimer = null; }
  }

  /* ======================================================================
     进 / 出页面
     ====================================================================== */
  function enter() {
    P.active = true;
    ensureGroups();
    if (!P.loaded) {
      loadPipeline().then(loadTags);
    } else {
      refreshSelects();
      loadTags();
    }
    startPolling();
    startAccTimer();
  }

  function leave() {
    P.active = false;
    stopPolling();
    stopAccTimer();
  }

  /* ======================================================================
     绑定（整页级的，只绑一次）
     ====================================================================== */
  function bind() {
    const goBtn = el('btnPipeGo');
    if (goBtn) goBtn.addEventListener('click', go);

    const addBtn = el('btnPipeAddGroup');
    if (addBtn) {
      addBtn.addEventListener('click', () => {
        if (P.groups.length >= MAX_GROUPS) {
          setStatus('最多 ' + MAX_GROUPS + ' 组', 'err');
          return;
        }
        P.groups.push(newGroup());
        renderGroups();
        hint('');
      });
    }

    const stopBtn = el('btnPipeStop');
    if (stopBtn) {
      stopBtn.addEventListener('click', async () => {
        if (!confirm('停止当前所有一键成片任务？\n\n会取消任务并关闭相关浏览器窗口。')) return;
        try {
          const res = await post('/api/stop-all', {});
          setStatus((res && res.message) || '已发送停止指令', 'ok');
        } catch (e) {
          setStatus('停止失败：' + e.message, 'err');
        }
      });
    }

    // 链接框 / 购物车 / 清空 现在都在**每组里面**，事件统一由 bindGroupEvents 代理；
    // 「管理标签库」也在组里（动态渲染），同样走那边的委托 —— 这里不再直接绑它。
    // 这里只绑标签库**弹窗**（整页一个，静态存在）
    const poolClose = el('btnTagPoolClose');
    if (poolClose) poolClose.addEventListener('click', closeTagPool);
    const poolDone = el('btnTagPoolDone');
    if (poolDone) poolDone.addEventListener('click', closeTagPool);
    const poolReset = el('btnTagPoolReset');
    if (poolReset) poolReset.addEventListener('click', tagPoolReset);

    const poolAdd = el('btnTagPoolAdd');
    if (poolAdd) poolAdd.addEventListener('click', tagPoolAdd);
    const poolInp = el('tagPoolInput');
    if (poolInp) {
      poolInp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); tagPoolAdd(); }
      });
    }
    const poolList = el('tagPoolList');
    if (poolList) {
      poolList.addEventListener('click', (e) => {
        const b = e.target.closest('[data-pool-del]');
        if (b) tagPoolDel(b.dataset.poolDel);
      });
    }
    // 点遮罩（卡片外面）关；Esc 也关
    const mask = el('tagPoolModal');
    if (mask) {
      mask.addEventListener('click', (e) => { if (e.target === mask) closeTagPool(); });
      mask.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.stopPropagation(); closeTagPool(); }
      });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && tagPoolOpen()) closeTagPool();
    });
  }

  /* ======================================================================
     启动
     ====================================================================== */
  function init() {
    if (!el('viewPipeline')) return;
    bind();
    bindBulk();          // 批量录入（它现在在 IIFE 层，不在 bind() 里）
    ensureGroups();
    renderGroups();
    renderProgress();
    renderLogs();
    renderCartTip();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  /* --------------------------------------------------------------------------
     批量录入：把一大段文字里的标签一次性加进去
     -------------------------------------------------------------------------- */
function bindBulk() {
  const toggle = el('btnTagPoolBulkToggle');
  const body = el('tagPoolBulkBody');
  const go = el('btnTagPoolBulkAdd');
  const text = el('tagPoolBulkText');

  if (toggle && body) {
    toggle.addEventListener('click', function () {
      body.classList.toggle('hidden');
      if (!body.classList.contains('hidden') && text) text.focus();
    });
  }
  if (go) {
    go.addEventListener('click', async function () {
      const raw = (text && text.value) || '';
      if (!raw.trim()) { toast('先把标签贴进来', 'err'); return; }
      go.disabled = true;
      const old = go.textContent;
      go.textContent = '正在加…';
      try {
        const d = await post('/api/pipeline/tags', { action: 'bulk', text: raw });
        toast((d && d.message) || '批量录入完成', 'ok');
        if (text) text.value = '';
        // 重新拉一次标签库，刷新 chips
        // 重新拉一次标签库（loadTags 会写 P.pool / P.allTags），再重画弹窗里的 chips
        await loadTags();
        paintTagPool();
      } catch (e) {
        toast(e.message, 'err');
      } finally {
        go.disabled = false;
        go.textContent = old;
      }
    });
  }
}

  /* 给 picks.js 那层 switchView 包装调用；也给自动化测试用 */

  window.PIPELINE = {
    enter: enter,
    leave: leave,
    reload: loadPipeline,
    refreshAccounts: () => api('/api/pipeline').then((d) => {
      if (d && d.ok) { P.accounts = d.accounts || P.accounts; refreshSelects(); }
    }),
    data: P,
    groups: () => P.groups,
    /* ---- 下面这些是给自动化测试用的 ---- */
    addGroup: () => { P.groups.push(newGroup()); renderGroups(); return P.groups.length; },
    delGroup: (gi) => { if (P.groups.length > 1) { P.groups.splice(gi, 1); renderGroups(); } },
    setGroup: (gi, patch) => {
      if (!P.groups[gi]) return;
      Object.keys(patch || {}).forEach((k) => { P.groups[gi][k] = patch[k]; });
      // 提示词改了要同步回输入框（正常操作是用户打字→input 事件同步到 state，
      // 但程序化改的时候 DOM 不会自己变，那样界面和 state 就对不上了）
      if (patch && Object.prototype.hasOwnProperty.call(patch, 'items')) {
        renderGroups();          // 清单变了要重画
      }
      // ★ 链接框要跟着 state 走（程序化改 url 时 DOM 不会自己变）
      if (patch && Object.prototype.hasOwnProperty.call(patch, 'url')) {
        const ui = document.querySelector('.pipe-url[data-gi="' + gi + '"]');
        if (ui && ui.value !== (patch.url || '')) ui.value = patch.url || '';
      }
      if (patch && Object.prototype.hasOwnProperty.call(patch, 'prompt')) {
        const ta = document.querySelector('.pipe-prompt[data-gi="' + gi + '"]');
        if (ta && ta.value !== patch.prompt) ta.value = patch.prompt || '';
      }
      refreshSelects();
    },
    optionsFor: optionsFor,
    collect: collect,
    validate: validate,
    randomTags: randomTags,
    addTags: addTags,
    splitTags: splitTags,
    hint: hint,
    render: (payload) => {
      applyFull(payload);
      return P.groups.length;
    },
    applyState: applyState,
    setProgress: (run, pct) => {
      P.running = !!run;
      P.progress = parseInt(pct, 10) || 0;
      renderProgress();
    },
    setTags: (tags, hintWord) => {
      P.allTags = tags || [];
      P.tagHint = hintWord || '';
    },
    go: go,
  };



  // ==================================================================
  // 批量发布（按关键词）：每组一个关键词 + 作品个数，逐个跑一键发布流程
  // ==================================================================
  var BATCH = { groups: [], accounts: [] };

  function bGroupNew() {
    return {
      uid: 'b' + Math.random().toString(36).slice(2, 9),
      publish: '', buyin: '', doubao: '',
      keyword: '', count: 1,
      prompt: '', tags: [],
      face_image: '', bg_image: '', cart: false,
      face_name: '', bg_name: '',
      gap_on: false, gap_value: 30, gap_unit: 'min',
      use_desc: false,        // ★ 输入作品简介文案
      cart_short_title: '',   // ★ 商品短标题
      use_ffmpeg: false,      // ★ 需求1：通过 FFmpeg 优化
      opt_link: '',           //   音频链接
      douyin_web_account_id: '',  // ★ 需求2：用哪个抖音号识别视频
      video_seconds: '',      // ★ 豆包生成视频秒数
      declare_ai: true,       // ★ 需求4：加自主声明
    };
  }

  function bEsc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function bAccountOptions(role, cur, uid) {
    // ★ 2026-11-05：**允许同一个号在多个分组里用**（用户要求）
    //   额度满只在文字上提示，不再禁用
    var out = '<option value="">— 选一个 —</option>';
    (BATCH.accounts || []).forEach(function (a) {
      var roles = a.roles || [];
      if (roles.indexOf(role) < 0) return;
      var sel = (a.id === cur) ? ' selected' : '';
      var nm = a.display_name || a.id;
      var extra = '';
      if (role === 'doubao' && a.doubao_quota_full) {
        extra = '（今日额度已满 ' + (a.doubao_video_count || 0) + '/' +
          (a.doubao_video_limit || 0) + '）';
      }
      out += '<option value="' + bEsc(a.id) + '"' + sel + '>' +
        bEsc(nm + extra) + '</option>';
    });
    return out;
  }

  function bRender() {
    var box = document.getElementById('batchGroups');
    if (!box) return;
    var html = '';
    BATCH.groups.forEach(function (g, i) {
      html += '<div class="batch-g" data-uid="' + g.uid + '">' +
        '<div class="batch-g-h"><b>分组 ' + (i + 1) + '</b>' +
        '<button type="button" class="batch-del" data-uid="' + g.uid + '">删除</button></div>' +
        '<div class="batch-row">' +
          '<label>发布账号<select data-k="publish" data-uid="' + g.uid + '">' +
            bAccountOptions('publish', g.publish, g.uid) + '</select></label>' +
          '<label>百应账号<select data-k="buyin" data-uid="' + g.uid + '">' +
            bAccountOptions('buyin', g.buyin, g.uid) + '</select></label>' +
          '<label>豆包账号<select data-k="doubao" data-uid="' + g.uid + '">' +
            bAccountOptions('doubao', g.doubao, g.uid) + '</select></label>' +
        '</div>' +
        '<div class="batch-row">' +
          '<label>关键词<input data-k="keyword" data-uid="' + g.uid +
            '" value="' + bEsc(g.keyword) + '" placeholder="如：女装"></label>' +
          '<label>作品个数<select data-k="count" data-uid="' + g.uid + '">' +
            [1, 2, 3].map(function (n) {
              return '<option value="' + n + '"' +
                (Number(g.count) === n ? ' selected' : '') + '>' + n + ' 个</option>';
            }).join('') + '</select></label>' +
        '</div>' +
        '<div class="batch-row">' +
          '<label style="flex:1">提示词<textarea data-k="prompt" data-uid="' +
            g.uid + '" rows="2" placeholder="这一组生成视频用的提示词">' +
            bEsc(g.prompt) + '</textarea></label>' +
        '</div>' +
        '<div class="batch-row">' +
          '<label>脸的图（第 1 张）' +
            '<input type="file" accept="image/*" class="batch-file" ' +
            'data-kind="face" data-uid="' + g.uid + '">' +
            '<span class="batch-fname" data-fn="face" data-uid="' + g.uid + '">' +
            (g.face_name ? bEsc(g.face_name) : '未选') + '</span>' +
          '</label>' +
          '<label>背景图（第 3 张）' +
            '<input type="file" accept="image/*" class="batch-file" ' +
            'data-kind="bg" data-uid="' + g.uid + '">' +
            '<span class="batch-fname" data-fn="bg" data-uid="' + g.uid + '">' +
            (g.bg_name ? bEsc(g.bg_name) : '未选') + '</span>' +
          '</label>' +
        '</div>' +
        '<div class="batch-row">' +
          '<label class="batch-chk" style="flex:0 0 auto">' +
            '<input type="checkbox" data-k="gap_on" data-uid="' + g.uid + '"' +
            (g.gap_on ? ' checked' : '') + '> 商品之间设置间隔</label>' +
          '<label style="flex:0 0 110px">间隔时间' +
            '<input type="number" min="1" max="720" data-k="gap_value" data-uid="' +
            g.uid + '" value="' + (g.gap_value || 30) + '"' +
            (g.gap_on ? '' : ' disabled') + '></label>' +
          '<label style="flex:0 0 110px">单位' +
            '<select data-k="gap_unit" data-uid="' + g.uid + '"' +
            (g.gap_on ? '' : ' disabled') + '>' +
            '<option value="min"' + (g.gap_unit === 'min' ? ' selected' : '') +
            '>分钟</option>' +
            '<option value="hour"' + (g.gap_unit === 'hour' ? ' selected' : '') +
            '>小时</option>' +
            '</select></label>' +
          '<span class="batch-gaptip">第 1 个发布完 -> 等这么久 -> 第 2 个</span>' +
        '</div>' +
        /* ★ 2026-11-04：作品简介改到审核台按库随机抽 */
        /* ★ 商品短标题不再手填（发布时自动生成）*/
        '<div class="batch-row">' +
          '<label class="batch-chk"><input type="checkbox" data-k="cart" data-uid="' +
            g.uid + '"' + (g.cart ? ' checked' : '') + '> 挂购物车</label>' +
          '<span class="batch-tip">标签改到审核台按标签库随机抽</span>' +
        '</div>' +
        /* ---- 需求1/2/4：FFmpeg 优化 + 抖音号 + 自主声明 ---- */
        '<div class="batch-row">' +
          '<label class="batch-chk" style="flex:0 0 auto">' +
            '<input type="checkbox" data-k="use_ffmpeg" data-uid="' + g.uid + '"' +
            (g.use_ffmpeg ? ' checked' : '') + '> 通过 FFmpeg 优化</label>' +
          '<label style="flex:1">音频链接' +
            '<input data-k="opt_link" data-uid="' + g.uid + '" value="' +
            bEsc(g.opt_link || '') + '" placeholder="抖音分享链接（留空=用原作品的声音）"' +
            (g.use_ffmpeg ? '' : ' disabled') + '></label>' +
        '</div>' +
        '<div class="batch-row">' +
          '<label style="flex:1">用哪个抖音号识别视频' +
            '<select data-k="douyin_web_account_id" data-uid="' + g.uid + '"' +
            (g.use_ffmpeg ? '' : ' disabled') + '>' +
            bAccountOptions('douyin', g.douyin_web_account_id, g.uid) +
            '</select></label>' +
          /* ★ 豆包秒数已去掉（用默认）*/
        '</div>' +
        '<div class="batch-row">' +
          '<label class="batch-chk"><input type="checkbox" data-k="declare_ai" ' +
            'data-uid="' + g.uid + '"' +
            (g.declare_ai !== false ? ' checked' : '') +
            '> 加自主声明（内容由 AI 生成）</label>' +
        '</div>' +
      '</div>';
    });
    if (!BATCH.groups.length) {
      html = '<div class="batch-empty">还没有分组，点下面「+ 新增一组」</div>';
    }
    box.innerHTML = html;
  }

  function bOpen() {
    var mask = document.getElementById('batchMask');
    if (!mask) return;
    mask.classList.add('on');
    // 账号列表从 /api/accounts 拿
    api('/api/accounts').then(function (d) {
      BATCH.accounts = (d && d.accounts) ? d.accounts : (Array.isArray(d) ? d : []);
      if (!BATCH.groups.length) BATCH.groups.push(bGroupNew());
      bRender();
    }).catch(function () {
      toast('取账号失败，先刷新一下页面', 'err');
    });
  }

  function bClose() {
    var mask = document.getElementById('batchMask');
    if (mask) mask.classList.remove('on');
  }

  function bInstall() {
    if (document.getElementById('batchMask')) return;
    // 按钮：插在「一键发布」旁边
    var host = document.querySelector('.pipe-actions') ||
               document.querySelector('.pipeline-actions') ||
               document.querySelector('.pipe-runbar');
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'btnBatchGo';
    btn.className = 'btn btn-alt';
    btn.textContent = '📦 批量发布';
    btn.title = '按关键词批量：每组给关键词 + 个数，逐个生成并发布';
    btn.addEventListener('click', bOpen);
    if (host) host.appendChild(btn);

    // 弹窗
    var mask = document.createElement('div');
    mask.id = 'batchMask';
    mask.className = 'batch-mask';
    mask.innerHTML =
      '<div class="batch-card">' +
      '<div class="batch-h"><b>批量发布</b>' +
      '<button type="button" class="batch-x" id="batchX">×</button></div>' +
      '<div class="batch-tip">每组用百应号按关键词搜商品，' +
      '取前几个逐个「生成视频 → 发布」。一个发布完才做下一个。' +
      '最多 10 组，每组最多 3 个作品。</div>' +
      '<div id="batchGroups"></div>' +
      '<div class="batch-foot">' +
      '<button type="button" class="btn" id="batchAdd">+ 新增一组</button>' +
      '<div style="flex:1"></div>' +
      '<button type="button" class="btn" id="batchCancel">取消</button>' +
      '<button type="button" class="btn btn-go" id="batchStart">开始批量</button>' +
      '</div></div>';
    document.body.appendChild(mask);

    document.getElementById('batchX').addEventListener('click', bClose);
    document.getElementById('batchCancel').addEventListener('click', bClose);
    mask.addEventListener('click', function (ev) {
      if (ev.target === mask) bClose();
    });

    document.getElementById('batchAdd').addEventListener('click', function () {
      if (BATCH.groups.length >= 10) { toast('最多 10 组', 'err'); return; }
      BATCH.groups.push(bGroupNew());
      bRender();
    });

    mask.addEventListener('input', function (ev) {
      var t = ev.target;
      var k = t.dataset && t.dataset.k;
      var uid = t.dataset && t.dataset.uid;
      if (!k || !uid) return;
      var g = BATCH.groups.filter(function (x) { return x.uid === uid; })[0];
      if (!g) return;
      if (k === 'cart') g.cart = !!t.checked;
      else if (k === 'use_desc') { g.use_desc = !!t.checked; return; }
      else if (k === 'cart_short_title') { g.cart_short_title = String(t.value || '').trim().slice(0, 10); return; }
      else if (k === 'gap_on') { g.gap_on = !!t.checked; bRender(); return; }
      else if (k === 'gap_value') { g.gap_value = parseInt(t.value, 10) || 1; return; }
      else if (k === 'gap_unit') { g.gap_unit = t.value || 'min'; return; }
      else if (k === 'use_ffmpeg') { g.use_ffmpeg = !!t.checked; bRender(); return; }
      else if (k === 'declare_ai') { g.declare_ai = !!t.checked; return; }
      else if (k === 'video_seconds') { g.video_seconds = String(t.value || ''); return; }
      else if (k === 'opt_link') { g.opt_link = String(t.value || ''); return; }
      else if (k === 'douyin_web_account_id') { g.douyin_web_account_id = String(t.value || ''); return; }
      else if (k === 'count') g.count = parseInt(t.value, 10) || 1;
      else if (k === 'tags') g.tags = String(t.value || '').split(/[,，\s]+/)
        .map(function (x) { return x.trim(); }).filter(Boolean);
      else g[k] = t.value;
      if (k === 'publish' || k === 'buyin' || k === 'doubao') bRender();
    });

    // 选了图 -> 上传 -> 存 rel_path
    mask.addEventListener('change', function (ev) {
      var t = ev.target;
      if (t.classList && t.classList.contains('batch-file') && t.files && t.files[0]) {
        var kind = t.dataset.kind;
        var uid = t.dataset.uid;
        var g = BATCH.groups.filter(function (x) { return x.uid === uid; })[0];
        if (!g) return;
        var f = t.files[0];
        var lbl = document.querySelector(
          '.batch-fname[data-fn="' + kind + '"][data-uid="' + uid + '"]');
        if (lbl) lbl.textContent = '上传中…';
        uploadImg(f).then(function (d) {
          // uploadImg 返回的是 { path, name, url, size } —— 路径在 d.path
          var rel = (d && (d.path || d.rel_path)) || '';
          var nm = (d && d.name) || f.name;
          if (!rel) throw new Error('上传返回里没有路径');
          if (kind === 'face') { g.face_image = rel; g.face_name = nm; }
          else { g.bg_image = rel; g.bg_name = nm; }
          if (lbl) lbl.textContent = nm;
          toast('已上传：' + nm, 'ok');
        }).catch(function (e) {
          if (lbl) lbl.textContent = '上传失败';
          toast('上传失败：' + (e && e.message ? e.message : e), 'err');
        });
        return;
      }
      if (t.tagName === 'SELECT' && t.dataset && t.dataset.k) {
        var k = t.dataset.k, uid = t.dataset.uid;
        var g = BATCH.groups.filter(function (x) { return x.uid === uid; })[0];
        if (!g) return;
        if (k === 'count') g.count = parseInt(t.value, 10) || 1;
        else g[k] = t.value;
        if (k === 'publish' || k === 'buyin' || k === 'doubao') bRender();
      }
    });

    document.getElementById('batchStart').addEventListener('click', function () {
      var groups = BATCH.groups.map(function (g) {
        return {
          publish_account_id: g.publish,
          buyin_account_id: g.buyin,
          doubao_account_id: g.doubao,
          keyword: (g.keyword || '').trim(),
          count: Number(g.count) || 1,
          prompt: g.prompt || '',
          tags: g.tags || [],
          cart: !!g.cart,
          face_image: g.face_image || '',
          bg_image: g.bg_image || '',
          music: g.music || '',
          music_file: g.music_file || '',
          use_desc: !!g.use_desc,
          cart_short_title: (g.cart_short_title || '').trim(),
          gap_on: !!g.gap_on,
          gap_value: Number(g.gap_value) || 0,
          gap_unit: g.gap_unit || 'min',
        };
      });
      for (var i = 0; i < groups.length; i += 1) {
        var g = groups[i];
        if (!g.publish_account_id || !g.buyin_account_id || !g.doubao_account_id) {
          toast('分组 ' + (i + 1) + '：三个账号都要选', 'err');
          return;
        }
        if (!g.keyword) { toast('分组 ' + (i + 1) + '：要填关键词', 'err'); return; }
      }
      post('/api/batch', { groups: groups }).then(function (d) {
        var n = (d && d.jobs) ? d.jobs.length : groups.length;
        toast((d && d.message) || ('已开始：' + n + ' 组并行运行'), 'ok');
        bClose();
      }).catch(function (e) {
        toast('启动失败：' + (e && e.message ? e.message : e), 'err');
      });
    });

    // 随机选 3 个标签（和「一键发布」用同一个标签库 P.pool）
    function bRandomTags(uid) {
      var g = BATCH.groups.filter(function (x) { return x.uid === uid; })[0];
      if (!g) return;
      var pool = [];
      function push(arr) {
        (arr || []).forEach(function (t) {
          var w = String(t || '').trim().replace(/^#/, '');
          if (w && pool.indexOf(w) < 0) pool.push(w);
        });
      }
      // ① 标签库（主来源，和「一键发布」共用）
      push(window.PIPE && window.PIPE.pool ? window.PIPE.pool : (P.pool || []));
      // ② 素材库标签
      push(window.PIPE && window.PIPE.allTags ? window.PIPE.allTags : (P.allTags || []));
      // ③ 关键词衍生
      var kw = (g.keyword || '').trim();
      if (kw) push([kw, kw + '推荐', kw + '穿搭', kw + '分享', kw + '好物']);
      // ④ 兜底
      push(['好物推荐', '种草', '日常分享', '必买', '推荐', '穿搭']);
      // 打乱
      for (var i = pool.length - 1; i > 0; i -= 1) {
        var j = Math.floor(Math.random() * (i + 1));
        var tmp = pool[i];
        pool[i] = pool[j];
        pool[j] = tmp;
      }
      g.tags = pool.slice(0, 3);
      bRender();
    }

    mask.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t.classList && t.classList.contains('batch-rand') && t.dataset.rand) {
        bRandomTags(t.dataset.rand);
        return;
      }
    });

    // 删除组
    mask.addEventListener('click', function (ev) {
      var t = ev.target;
      if (!t.dataset || !t.dataset.uid || !t.classList.contains('batch-del')) return;
      BATCH.groups = BATCH.groups.filter(function (x) { return x.uid !== t.dataset.uid; });
      bRender();
    });
  }

  // 页面就绪后装上去
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bInstall);
  } else {
    setTimeout(bInstall, 400);
  }

})();
