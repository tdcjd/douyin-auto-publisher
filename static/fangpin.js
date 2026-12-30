/* ============================================================================
 * 仿品（fangpin.js）
 *
 * 用户要求：
 *   「在项目软件的顶部新开一个功能，叫做仿品……这个仿品页面有着选取发布账号、
 *     百应账号、豆包账号，和抖音账号四种，跟一键发布的分组规则一样，
 *     这个页面是每组选四个种类的账号，选择账号后，下面会有目标抖音号的选项……
 *     对于进入这个目标抖音的主页后，有一个选择作品个数的选项……
 *     别忘了这个根据链接截取的图片是第二种类的图片，在这个功能的那里
 *     留下可以上传第一种类和第三种类以及提示词的地方，还有标签，
 *     另外再添加一个作品简介，作品简介和标签都是在发布那里标题下面的
 *     文本框中输入，作品简介输完后再输入标签，作品简介的内容根据你在后面
 *     设置一个.txt 的文档，后续我把文案上传到文档，你随机抽取文档中的文案来填写」
 *
 * 本文件只负责**界面**（第 2 步）。真正的抓取/生成/发布在第 3、4 步。
 * ========================================================================== */
(function () {
  'use strict';

  var FP = {
    short_title: '',   // ★ 商品短标题（页面级，所有组共用）
    vid_sec: '',       // ★ 豆包生成视频秒数（4~15）
    use_dur: false,    // ★ 指定视频时长
    dur_sec: '',       //   成品时长（秒）
    groups: [],
    accounts: [],          // /api/accounts 返回的原始数组
    running: false,
    jobs: [],
    logTimer: null,
    maxGroups: 10,
  };

  var ROLE_META = [
    { key: 'publish', label: '发布账号', short: '发布' },
    { key: 'buyin',   label: '百应账号', short: '百应' },
    { key: 'doubao',  label: '豆包账号', short: '豆包' },
    { key: 'douyin',  label: '抖音账号', short: '抖音' },
  ];

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  function toast(msg, kind) {
    if (window.toast) { window.toast(msg, kind); return; }
    try { alert(msg); } catch (e) {}
  }
  function api(url, opt) {
    var o = opt || {};
    return fetch(url, o).then(function (r) {
      return r.text().then(function (t) {
        var d = null;
        try { d = JSON.parse(t); } catch (e) { d = null; }
        if (!r.ok || (d && d.ok === false)) {
          throw new Error((d && (d.error || d.message)) || ('请求失败 ' + r.status));
        }
        return d || {};
      });
    });
  }
  function post(url, body) {
    return api(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
  }

  /* ======================== 分组数据 ======================== */
  function newGroup() {
    return {
      uid: 'fp' + Math.random().toString(36).slice(2, 9),
      publish: '', buyin: '', doubao: '', douyin: '',
      target: '',            // 目标抖音号（输入抖音号或昵称）
      count: 1,              // 作品个数
      face_image: '', bg_image: '', face_name: '', bg_name: '',
      prompt: '',
      tags: [],
      use_desc: false,       // ★ 是否随机抽「作品简介文案」
      cart: true,            // 默认挂购物车
      opt_on: false,         // ★ 通过 FFmpeg 优化（代替剪映那套手工流程）
      opt_link: '',          //   抖音音频链接
    };
  }

  /* ======================== 渲染 ======================== */
  function accOptions(role, cur, uid) {
    // ★ 2026-11-05：允许同一个号在多个分组里用；额度满只提示不禁用
    var out = '<option value="">— 选一个 —</option>';
    (FP.accounts || []).forEach(function (a) {
      var roles = a.roles || [];
      if (roles.indexOf(role) < 0) return;
      var sel = (a.id === cur) ? ' selected' : '';
      var nm = a.display_name || a.nickname || a.id;
      var extra = '';
      if (role === 'doubao' && a.doubao_quota_full) {
        extra = '（今日额度已满 ' + (a.doubao_video_count || 0) + '/' +
          (a.doubao_video_limit || 0) + '）';
      }
      out += '<option value="' + esc(a.id) + '"' + sel + '>' +
             esc(nm + extra) + '</option>';
    });
    return out;
  }

  function render() {
    var box = $('fpGroups');
    if (!box) return;
    var html = '';

    FP.groups.forEach(function (g, i) {
      html += '<div class="fp-g" data-uid="' + g.uid + '">' +
        '<div class="fp-g-h"><b>分组 ' + (i + 1) + '</b>' +
        '<button type="button" class="fp-del" data-uid="' + g.uid + '">删除</button></div>';

      // ---- 四种账号 ----
      html += '<div class="fp-row">';
      ROLE_META.forEach(function (r) {
        html += '<label>' + r.label +
          '<select data-k="' + r.key + '" data-uid="' + g.uid + '">' +
          accOptions(r.key, g[r.key], g.uid) + '</select></label>';
      });
      html += '</div>';

      // ---- 目标抖音号 + 作品个数 ----
      html += '<div class="fp-row">' +
        '<label style="flex:2">目标抖音号' +
          '<input data-k="target" data-uid="' + g.uid + '" value="' +
          esc(g.target) + '" placeholder="输入目标抖音号，如 1699187155"></label>' +
        '<label class="fp-start">从第几个作品' +
          '<input type="number" min="1" max="200" data-k="start" data-uid="' +
          g.uid + '" value="' + (g.start || 1) + '" placeholder="1"></label>' +
        '<label style="flex:0 0 150px">作品个数' +
          '<select data-k="count" data-uid="' + g.uid + '">' +
          [1, 2, 3, 4, 5].map(function (n) {
            return '<option value="' + n + '"' +
              (Number(g.count) === n ? ' selected' : '') + '>' + n + ' 个</option>';
          }).join('') + '</select></label>' +
        '</div>';
      html += '<div class="fp-starttip">从第 ' + (g.start || 1) +
        ' 个作品开始，取 ' + (g.count || 1) + ' 个（到第 ' +
        ((Number(g.start) || 1) + (Number(g.count) || 1) - 1) + ' 个）</div>';

      // ---- 三张图（第 2 张是抓来的商品图，不用传）----
      html += '<div class="fp-row">' +
        '<label>脸的图（第 1 张）' +
          '<input type="file" accept="image/*" class="fp-file" data-kind="face" ' +
          'data-uid="' + g.uid + '">' +
          '<span class="fp-fname" data-fn="face" data-uid="' + g.uid + '">' +
          (g.face_name ? esc(g.face_name) : '未选') + '</span></label>' +
        '<label>背景图（第 3 张）' +
          '<input type="file" accept="image/*" class="fp-file" data-kind="bg" ' +
          'data-uid="' + g.uid + '">' +
          '<span class="fp-fname" data-fn="bg" data-uid="' + g.uid + '">' +
          (g.bg_name ? esc(g.bg_name) : '未选') + '</span></label>' +
        '<label class="fp-note" style="flex:0 0 160px">第 2 张（商品图）' +
          '<span>程序从作品里抓，不用传</span></label>' +
        '</div>';

      // ---- 提示词 ----
      html += '<div class="fp-row">' +
        '<label style="flex:1">提示词' +
          '<textarea data-k="prompt" data-uid="' + g.uid + '" rows="2" ' +
          'placeholder="这一组生成视频用的提示词">' + esc(g.prompt) +
          '</textarea></label></div>';

      // ---- FFmpeg 优化（可选）----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" data-k="opt_on" ' +
        'data-uid="' + g.uid + '"' + (g.opt_on ? ' checked' : '') +
        '> 通过 FFmpeg 优化</label>' +
        '<label style="flex:1">抖音音频链接（勾了才用到）' +
          '<input data-k="opt_link" data-uid="' + g.uid + '" value="' +
          esc(g.opt_link || '') +
          '" placeholder="粘贴抖音分享链接，如 https://v.douyin.com/xxxx/"' +
          (g.opt_on ? '' : ' disabled') + '></label>' +
        '</div>';

      // ★ 2026-11-04：商品短标题不再手填
    // ---- 发布间隔（每组各自）：填了就定时发布 ----
      html += '<div class="fp-row">' +
        '<label style="flex:1">发布间隔（小时，留空=立即发布）' +
        '<input type="number" id="fpSchedHours' + i + '" ' +
        'data-k="schedule_hours" data-uid="' + g.uid + '" ' +
        'min="1" max="336" step="1" ' +
        'value="' + (g.schedule_hours || '') + '" ' +
        'placeholder="例如 1 = 一小时后发布"></label>' +
        '<span class="fp-tip">组内间隔：第1个发完等这么久再发第2个</span>' +
        '</div>';

      // ---- 截取作品文案（每组各自）----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" id="fpSaveCap' + i +
        '" data-k="save_caption" data-uid="' + g.uid + '"' +
        (g.save_caption ? ' checked' : '') +
        '> 截取作品文案存进素材库（去掉 #标签）</label>' +
        '</div>';

      // ---- 自主声明（每组各自，需求4）----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" id="fpDeclare' + i +
        '" data-k="declare_ai" data-uid="' + g.uid + '"' +
        (g.declare_ai !== false ? ' checked' : '') +
        '> 加自主声明（内容由 AI 生成）</label>' +
        '</div>';

      // ---- 千川全域投放（需求2）：勾了才做 ----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" id="fpQcOn' + i +
        '" data-k="qianchuan_enabled" data-uid="' + g.uid + '"' +
        (g.qianchuan_enabled ? ' checked' : '') +
        '> 千川全域投放（每发一个作品投一次）</label>' +
        '</div>';
      if (g.qianchuan_enabled) {
        html += '<div class="fp-row">' +
          '<label style="flex:1">千川号' +
          '<select data-k="qianchuan_account_id" data-uid="' + g.uid + '">' +
          fpQcOptions(g.qianchuan_account_id) + '</select></label>' +
          '<label style="width:120px">净成交ROI' +
          '<input type="number" data-k="qc_roi" data-uid="' + g.uid + '" ' +
          'min="0" step="0.01" value="' + (g.qc_roi || '') +
          '" placeholder="默认99"></label>' +
          '<label style="width:140px">日预算(元)' +
          '<input type="number" data-k="qc_budget" data-uid="' + g.uid + '" ' +
          'min="0" step="1" value="' + (g.qc_budget || '') +
          '" placeholder="默认300"></label>' +
          '</div>';
      }

      // ★ 豆包秒数已去掉（用默认）
    // ---- 指定视频时长（页面级）----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" id="fpUseDur" ' +
          'data-k="__use_dur" data-uid="__page" ' +
        (FP.use_dur ? 'checked' : '') + '> 指定视频时长</label>' +
        '<label style="flex:1">成品时长（秒，1~60）' +
          '<input type="number" id="fpDurSec" data-k="__dur_sec" ' +
          'data-uid="__page" min="1" max="60" step="0.5" ' +
          'value="' + (FP.dur_sec || '') + '" placeholder="例如 8" ' +
          (FP.use_dur ? '' : 'disabled') + '></label>' +
        '</div>';

      // ---- 挂购物车（★ 2026-11-04：作品简介/标签改到审核台按库随机抽，这里不再填）----
      html += '<div class="fp-row">' +
        '<label class="fp-chk"><input type="checkbox" data-k="cart" ' +
          'data-uid="' + g.uid + '"' + (g.cart ? ' checked' : '') +
          '> 挂购物车</label>' +
        '</div>';

      html += '</div>';
    });

    if (!FP.groups.length) {
      html = '<div class="fp-empty">还没有分组，点下面「+ 新增一组」</div>';
    }
    box.innerHTML = html;
  }

  /* ======================== 随机标签（和标签库共用）======================== */
  function randomTags(uid) {
    var g = byUid(uid);
    if (!g) return;
    var pool = [];
    function push(arr) {
      (arr || []).forEach(function (t) {
        var w = String(t || '').trim().replace(/^#/, '');
        if (w && pool.indexOf(w) < 0) pool.push(w);
      });
    }
    try {
      if (window.PIPE && window.PIPE.pool) push(window.PIPE.pool);
      if (window.P && P.pool) push(P.pool);
      if (window.PIPE && window.PIPE.allTags) push(window.PIPE.allTags);
      if (window.P && P.allTags) push(P.allTags);
    } catch (e) {}
    push(['好物推荐', '种草', '日常分享', '必买', '推荐', '穿搭']);
    for (var i = pool.length - 1; i > 0; i -= 1) {
      var j = Math.floor(Math.random() * (i + 1));
      var t = pool[i]; pool[i] = pool[j]; pool[j] = t;
    }
    g.tags = pool.slice(0, 3);
    // 只重画标签输入框，不重画整页（否则刚才的勾选会"变回去"）
    var _inp = document.querySelector(
      '[data-k="tags"][data-uid="' + g.uid + '"]');
    if (_inp) _inp.value = g.tags.join(',');
  }

  /** 指定时长勾选后，只切换那两个输入框的可用状态（不重画整页） */
  function syncDurInputs() {
    var cb = document.getElementById('fpUseDur');
    var el = document.getElementById('fpDurSec');
    if (cb && el) el.disabled = !cb.checked;
  }

  function byUid(uid) {
    for (var i = 0; i < FP.groups.length; i += 1) {
      if (FP.groups[i].uid === uid) return FP.groups[i];
    }
    return null;
  }

  /* ======================== 上传图片 ======================== */
  function uploadImg(file) {
    return new Promise(function (resolve, reject) {
      if (!file) { reject(new Error('没选文件')); return; }
      if (file.type && file.type.indexOf('image/') !== 0) {
        reject(new Error('这不是图片文件')); return;
      }
      if (file.size > 20 * 1024 * 1024) {
        reject(new Error('图片太大（最多 20 MB）')); return;
      }
      var fd = new FormData();
      fd.append('file', file);
      fetch('/api/upload', { method: 'POST', body: fd })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (d) {
            var one = (d && d.files && d.files[0]) || (d && d.file) || d;
            if (!res.ok || !one || one.ok === false) {
              throw new Error((d && (d.error || d.message)) || ('上传失败 ' + res.status));
            }
            resolve({
              path: one.rel_path || one.path || '',
              name: one.original_name || one.name || file.name,
            });
          });
        })
        .catch(reject);
    });
  }

  /* ======================== 事件 ======================== */
  /** 按 uid 找组对象（勾选/输入的共用工具） */
  /** 千川号下拉（需求2） */
  function fpQcOptions(cur) {
    var list = (FP.qcAccounts || []);
    if (!list.length) {
      return '<option value="">（账号库里还没有千川号）</option>';
    }
    return list.map(function (a) {
      var sel = (a.id === cur) ? ' selected' : '';
      var tip = a.qc_limit ? '（已到添加上限）' : '';
      return '<option value="' + a.id + '"' + sel + '>' +
        esc(a.name + tip) + '</option>';
    }).join('');
  }

  function groupOf(uid) {
    if (!uid) return null;
    return (FP.groups || []).filter(function (x) { return x.uid === uid; })[0] || null;
  }

  function bind() {
    var box = $('fpGroups');
    if (!box || box.dataset.bound === '1') return;
    box.dataset.bound = '1';

    box.addEventListener('input', function (ev) {
      var t = ev.target;
      var k = t.dataset && t.dataset.k;
      var uid = t.dataset && t.dataset.uid;
      if (!k || !uid) return;
      // 页面级：指定时长
      if (t.id === 'fpUseDur') {
        FP.use_dur = !!t.checked;
        syncDurInputs();          // 只切输入框，不重画
        return;
      }
      if (t.id === 'fpDurSec') {
        FP.dur_sec = String(t.value || '');
        return;
      }
      // ★ 指定视频时长（页面级）
      if (k === '__use_dur') {
        FP.use_dur = !!t.checked;
        syncDurInputs();
        return;
      }
      if (k === '__dur_sec') {
        FP.dur_sec = String(t.value || '');
        return;
      }
      if (k === 'schedule_hours') {
        var _g3 = groupOf(uid);
        if (_g3) _g3.schedule_hours = String(t.value || '');
        return;
      }
      if (k === 'save_caption') {
        var _g2 = groupOf(uid);
        if (_g2) _g2.save_caption = !!t.checked;
        return;
      }
      if (k === 'qianchuan_enabled') {
      var _gq = groupOf(t.getAttribute('data-uid'));
      if (_gq) _gq.qianchuan_enabled = !!t.checked;
      render();          // 勾了就把「千川号/ROI/预算」显示出来
      return;
    }
    if (k === 'qianchuan_account_id') {
      var _gq2 = groupOf(t.getAttribute('data-uid'));
      if (_gq2) _gq2.qianchuan_account_id = t.value || '';
      return;
    }
    if (k === 'qc_roi') {
      var _gq3 = groupOf(t.getAttribute('data-uid'));
      if (_gq3) _gq3.qc_roi = String(t.value || '');
      return;
    }
    if (k === 'qc_budget') {
      var _gq4 = groupOf(t.getAttribute('data-uid'));
      if (_gq4) _gq4.qc_budget = String(t.value || '');
      return;
    }
    if (k === 'declare_ai') {
        var _gg = groupOf(uid);
        if (_gg) _gg.declare_ai = !!t.checked;
        return;
      }
      if (k === '__vid_sec') {
        FP.vid_sec = String(t.value || '');
        return;
      }
      // ★ 页面级字段（data-uid="__page"）不走组对象
      if (k === '__short_title') {
        FP.short_title = String(t.value || '').trim().slice(0, 10);
        return;
      }
      var g = byUid(uid);
      if (!g) return;
      if (k === 'tags') {
        g.tags = String(t.value || '').split(/[,，\s]+/)
          .map(function (x) { return x.trim(); }).filter(Boolean);
      } else if (k === 'use_desc' || k === 'cart') {
        g[k] = !!t.checked;
      } else if (k === '__short_title') {
        FP.short_title = String(t.value || '').trim().slice(0, 10);
        return;
      } else if (k === 'opt_on') {
        g.opt_on = !!t.checked;
        // 只切本组的音频链接输入，不重画整页
        var _u = t.dataset.uid;
        var _in = document.querySelector(
          '[data-k="opt_link"][data-uid="' + _u + '"]');
        if (_in) _in.disabled = !g.opt_on;
        var _dy = document.querySelector(
          '[data-k="douyin"][data-uid="' + _u + '"]');
        if (_dy) _dy.disabled = !g.opt_on;
        return;
      } else if (k === 'opt_link') {
        g.opt_link = String(t.value || '').trim();
        return;
      } else if (k === 'start') {
        g.start = Math.max(1, parseInt(t.value, 10) || 1);
        return;
      } else {
        g[k] = t.value;
      }
    });

    box.addEventListener('change', function (ev) {
      var t = ev.target;

      // 上传图片
      if (t.classList && t.classList.contains('fp-file') && t.files && t.files[0]) {
        var kind = t.dataset.kind;
        var uid0 = t.dataset.uid;
        var g0 = byUid(uid0);
        if (!g0) return;
        var lbl = box.querySelector('.fp-fname[data-fn="' + kind + '"][data-uid="' + uid0 + '"]');
        if (lbl) lbl.textContent = '上传中…';
        uploadImg(t.files[0]).then(function (d) {
          if (!d.path) throw new Error('上传返回里没有路径');
          if (kind === 'face') { g0.face_image = d.path; g0.face_name = d.name; }
          else { g0.bg_image = d.path; g0.bg_name = d.name; }
          if (lbl) lbl.textContent = d.name;
          toast('已上传：' + d.name, 'ok');
        }).catch(function (e) {
          if (lbl) lbl.textContent = '上传失败';
          toast('上传失败：' + (e && e.message ? e.message : e), 'err');
        });
        return;
      }

      // select
      if (t.tagName === 'SELECT' && t.dataset && t.dataset.k) {
        var k2 = t.dataset.k, uid2 = t.dataset.uid;
        var g2 = byUid(uid2);
        if (!g2) return;
        if (k2 === 'count') g2.count = parseInt(t.value, 10) || 1;
        else g2[k2] = t.value;
        if (k2 === 'publish' || k2 === 'buyin' || k2 === 'doubao' || k2 === 'douyin') {
          render();
        }
      }
    });

    box.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t.classList && t.classList.contains('fp-rand') && t.dataset.uid) {
        randomTags(t.dataset.uid);
        return;
      }
      if (t.classList && t.classList.contains('fp-del') && t.dataset.uid) {
        FP.groups = FP.groups.filter(function (x) { return x.uid !== t.dataset.uid; });
        render();
      }
    });
  }

  /* ======================== 提交 ======================== */
  function collect() {
    return FP.groups.map(function (g) {
      return {
      review_mode: !!(document.getElementById('fpReviewMode') || {}).checked,
        publish_account_id: g.publish,
        buyin_account_id: g.buyin,
        doubao_account_id: g.doubao,
        douyin_account_id: g.douyin,
        target_douyin: (g.target || '').trim(),
        count: Number(g.count) || 1,
        start: Number(g.start) || 1,
        opt_link: (g.opt_on ? (g.opt_link || '').trim() : ''),
        cart_short_title: (FP.short_title || '').trim(),
        // ★ 直接从页面上的输入框读（不信内存状态 —— 之前就是状态丢了导致传 0）
        declare_ai: (g.declare_ai !== false),
    // ★ 需求2：千川全域投放
    qianchuan_enabled: !!g.qianchuan_enabled,
    qianchuan_account_id: g.qianchuan_account_id || '',
    qc_roi: (function () {
      var v = parseFloat(String(g.qc_roi || '').replace(/[^0-9.]/g, ''));
      return isFinite(v) ? v : 0;
    })(),
    qc_budget: (function () {
      var v = parseFloat(String(g.qc_budget || '').replace(/[^0-9.]/g, ''));
      return isFinite(v) ? v : 0;
    })(),
        save_caption: !!g.save_caption,
        schedule_hours: (function () {
          var v = parseFloat(String(g.schedule_hours || '').replace(/[^0-9.]/g, ''));
          if (!isFinite(v) || v <= 0) return 0;
          return Math.min(336, Math.max(1, v));
        })(),
        video_seconds: (function () {
          var el = document.getElementById('fpVidSec');
          var raw = el ? String(el.value || '') : String(FP.vid_sec || '');
          var v = parseInt(raw.replace(/[^0-9]/g, ''), 10);
          if (!isFinite(v) || v < 4 || v > 15) return 0;
          return v;
        })(),
        opt_target_seconds: (function () {
          if (!FP.use_dur) return 0;
          var v = parseFloat(String(FP.dur_sec || '').replace(/[^0-9.]/g, ''));
          if (!isFinite(v) || v <= 0) return 0;
          return Math.min(60, Math.max(1, v));
        })(),
        face_image: g.face_image || '',
        bg_image: g.bg_image || '',
        prompt: g.prompt || '',
        tags: g.tags || [],
        use_desc: !!g.use_desc,
        cart: !!g.cart,
      };
    });
  }

  function validate(gs) {
    for (var i = 0; i < gs.length; i += 1) {
      var g = gs[i], no = i + 1;
      if (!g.publish_account_id || !g.buyin_account_id ||
          !g.doubao_account_id || !g.douyin_account_id) {
        return '分组 ' + no + '：四个账号都要选';
      }
      if (!g.target_douyin) return '分组 ' + no + '：要填目标抖音号';
      if (!g.prompt) return '分组 ' + no + '：要填提示词';
      if (g.opt_on && !(g.opt_link || '').trim()) {
        return '分组 ' + no + '：勾了「FFmpeg 优化」就要填抖音音频链接';
      }
      if (!g.face_image || !g.bg_image) {
        return '分组 ' + no + '：脸的图和背景图都要上传（第 2 张程序自己抓）';
      }
    }
    return '';
  }

  function start() {
    var gs = collect();
    if (!gs.length) { toast('先加一组', 'err'); return; }
    var err = validate(gs);
    if (err) { toast(err, 'err'); return; }
    var btn = $('fpStart');
    if (btn) { btn.disabled = true; btn.textContent = '启动中…'; }
    post('/api/fangpin', { groups: gs }).then(function (d) {
      toast((d && d.message) || '已开始', 'ok');
      pollLog();
    }).catch(function (e) {
      toast('启动失败：' + (e && e.message ? e.message : e), 'err');
    }).then(function () {
      if (btn) { btn.disabled = false; btn.textContent = '开始仿品'; }
    });
  }

  /* ======================== 日志 ======================== */
  function pollLog() {
    if (FP.logTimer) return;
    FP.logTimer = setInterval(function () {
      api('/api/fangpin/log').then(function (d) {
        var pre = $('fpLog');
        if (!pre) return;
        var txt = (d && d.text) || '';
        pre.textContent = txt || '还没有运行过';
        pre.scrollTop = pre.scrollHeight;
      }).catch(function () {});
    }, 1500);
  }

  /* ======================== 切页 ======================== */
  function showFangpin() {
    document.querySelectorAll('.nav-btn').forEach(function (b) {
      b.classList.toggle('is-active', b.dataset.view === 'fangpin');
    });
    // 其它 view 全部收起来 —— **只用 is-active**，别碰 hidden。
    // （用户反馈点仿品整页变黑：因为我之前给别的 view 设了 hidden，
    //   而 .view 的显示规则靠的是 .is-active，两套机制打架就全黑了。）
    document.querySelectorAll('.view').forEach(function (v) {
      if (v.id === 'viewFangpin') return;
      v.classList.remove('is-active');
    });
    var me = $('viewFangpin');
    if (!me) return;
    me.removeAttribute('hidden');
    me.classList.add('is-active');
    me.style.display = 'block';
    if (!FP.groups.length) FP.groups.push(newGroup());
    bindTargets();
    loadTargets();
    bindBlocked();
    loadBlocked();
    // 拉账号
    api('/api/accounts').then(function (d) {
      FP.accounts = (d && d.accounts) ? d.accounts : (Array.isArray(d) ? d : []);
    // ★ 需求2：千川号（角色含 qianchuan 的账号）
    FP.qcAccounts = FP.accounts.filter(function (a) {
      return a.is_qianchuan || (a.roles || []).indexOf('qianchuan') >= 0;
    });
    try { render(); } catch (e) {}
      render();
      bind();
    }).catch(function () {
      render();
      bind();
    });
  }

  /* ======================== 目标抖音号库 ======================== */
  var FP_TARGETS = [];

  function renderTargets() {
    var box = $('fpTargets');
    if (!box) return;
    if (!FP_TARGETS.length) {
      box.innerHTML = '<div class="fp-empty">还没有记录的目标抖音号</div>';
      return;
    }
    var html = '';
    FP_TARGETS.forEach(function (t) {
      var av = t.avatar
        ? '<img class="fp-tgt-av" src="' + esc(t.avatar) + '" alt="">'
        : '<div class="fp-tgt-av ph">👤</div>';
      html += '<div class="fp-tgt" data-key="' + esc(t.key) + '" ' +
        'data-id="' + esc(t.douyin_id) + '" ' +
        'title="点一下 -> 填到上面的目标抖音号框">' +
        av +
        '<div class="fp-tgt-meta">' +
          '<div class="fp-tgt-nm">' + esc(t.nickname || '（还没抓到昵称）') + '</div>' +
          '<div class="fp-tgt-id">' + esc(t.douyin_id || t.key) + '</div>' +
        '</div>' +
        '<button type="button" class="fp-tgt-del" data-key="' + esc(t.key) +
        '" title="删除">×</button>' +
        '</div>';
    });
    box.innerHTML = html;
  }

  function loadTargets() {
    return api('/api/fangpin/targets').then(function (d) {
      FP_TARGETS = (d && d.targets) ? d.targets : [];
      renderTargets();
    }).catch(function () {
      FP_TARGETS = [];
      renderTargets();
    });
  }

  function addTarget() {
    var inp = $('fpTgtInput');
    if (!inp) return;
    var v = String(inp.value || '').trim();
    if (!v) { toast('先填一个抖音号', 'err'); return; }
    post('/api/fangpin/targets', { douyin_id: v }).then(function (d) {
      inp.value = '';
      toast((d && d.message) || '已添加', 'ok');
      return loadTargets();
    }).catch(function (e) {
      toast('添加失败：' + (e && e.message ? e.message : e), 'err');
    });
  }

  function delTarget(key) {
    api('/api/fangpin/targets/' + encodeURIComponent(key), { method: 'DELETE' })
      .then(function () { return loadTargets(); })
      .catch(function (e) {
        toast('删除失败：' + (e && e.message ? e.message : e), 'err');
      });
  }

  /** 点卡片 -> 填到**最后一个/当前**分组的「目标抖音号」 */
  function pickTarget(dyid) {
    if (!FP.groups.length) FP.groups.push(newGroup());
    var g = FP.groups[FP.groups.length - 1];
    g.target = dyid;
    render();
    toast('已选目标抖音号：' + dyid + '（分组 ' + FP.groups.length + '）', 'ok');
    // 聚焦一下那个输入框，方便确认
    try {
      var el = document.querySelector('input[data-k="target"][data-uid="' + g.uid + '"]');
      if (el) { el.focus(); el.select && el.select(); }
    } catch (e) {}
  }

  function bindTargets() {
    var box = $('fpTargets');
    if (box && box.dataset.bound !== '1') {
      box.dataset.bound = '1';
      box.addEventListener('click', function (ev) {
        var t = ev.target;
        if (t.classList && t.classList.contains('fp-tgt-del')) {
          ev.stopPropagation();
          delTarget(t.dataset.key);
          return;
        }
        var card = t.closest ? t.closest('.fp-tgt') : null;
        if (card) pickTarget(card.dataset.id || card.dataset.key);
      });
    }
    var add = $('fpTgtAdd');
    if (add && add.dataset.bound !== '1') {
      add.dataset.bound = '1';
      add.addEventListener('click', addTarget);
    }
    var inp = $('fpTgtInput');
    if (inp && inp.dataset.bound !== '1') {
      inp.dataset.bound = '1';
      inp.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') addTarget();
      });
    }
  }

  /* ======================== 不可发布名单 ======================== */
  var FP_BLOCKED = [];

  function renderBlocked() {
    var box = $('fpBlockedGrid');
    if (!box) return;
    if (!FP_BLOCKED.length) {
      box.innerHTML = '<div class="fp-empty">名单是空的</div>';
      return;
    }
    var html = '';
    FP_BLOCKED.forEach(function (it) {
      var img = it.image_url
        ? '<img class="fp-blk-img" src="' + esc(it.image_url) + '" alt="">'
        : '<div class="fp-blk-img ph">🚫</div>';
      html += '<div class="fp-blk">' +
        '<button type="button" class="fp-blk-del" data-pid="' +
          esc(it.product_id) + '" title="从名单移除（允许重新尝试）">×</button>' +
        img +
        '<div class="fp-blk-meta">' +
          '<div class="fp-blk-t">' + esc(it.title || '（没有商品标题）') + '</div>' +
          '<div class="fp-blk-id">' + esc(it.product_id) + '</div>' +
          '<div class="fp-blk-r">' + esc(it.reason || '不可发布') + '</div>' +
        '</div>' +
        '</div>';
    });
    box.innerHTML = html;
  }

  function loadBlocked() {
    return api('/api/fangpin/blocked').then(function (d) {
      FP_BLOCKED = (d && d.blocked) ? d.blocked : [];
      renderBlocked();
    }).catch(function () {
      FP_BLOCKED = [];
      renderBlocked();
    });
  }

  function delBlocked(pid) {
    api('/api/fangpin/blocked/' + encodeURIComponent(pid), { method: 'DELETE' })
      .then(function () {
        toast('已从名单移除', 'ok');
        return loadBlocked();
      })
      .catch(function (e) {
        toast('移除失败：' + (e && e.message ? e.message : e), 'err');
      });
  }

  function bindBlocked() {
    var box = $('fpBlockedGrid');
    if (box && box.dataset.bound !== '1') {
      box.dataset.bound = '1';
      box.addEventListener('click', function (ev) {
        var t = ev.target;
        if (t.classList && t.classList.contains('fp-blk-del')) {
          delBlocked(t.dataset.pid);
        }
      });
    }
    var rl = $('fpBlockedReload');
    if (rl && rl.dataset.bound !== '1') {
      rl.dataset.bound = '1';
      rl.addEventListener('click', loadBlocked);
    }
  }

  function install() {
    if (!$('viewFangpin')) return;
    bindTargets();
    loadTargets();

    // 顶部 tab
    document.querySelectorAll('.nav-btn').forEach(function (b) {
      if (b.dataset.view !== 'fangpin') return;
      if (b.dataset.fpBound === '1') return;
      b.dataset.fpBound = '1';
      b.addEventListener('click', showFangpin);
    });

    // 离开仿品时要恢复别的页（点别的 tab 时把我们的 hidden 去掉）
    document.querySelectorAll('.nav-btn').forEach(function (b) {
      if (b.dataset.view === 'fangpin') return;
      if (b.dataset.fpLeave === '1') return;
      b.dataset.fpLeave = '1';
      b.addEventListener('click', function () {
        var me = $('viewFangpin');
        if (me) {
          me.classList.remove('is-active');
          me.setAttribute('hidden', '');
          me.style.display = '';
        }
      });
    });

    var add = $('fpAddGroup');
    if (add && add.dataset.bound !== '1') {
      add.dataset.bound = '1';
      add.addEventListener('click', function () {
        if (FP.groups.length >= FP.maxGroups) {
          toast('最多 ' + FP.maxGroups + ' 组', 'err'); return;
        }
        FP.groups.push(newGroup());
        render();
      });
    }
    var st = $('fpStart');
    if (st && st.dataset.bound !== '1') {
      st.dataset.bound = '1';
      st.addEventListener('click', start);
    }
    var cc = $('fpCancel');
    if (cc && cc.dataset.bound !== '1') {
      cc.dataset.bound = '1';
      cc.addEventListener('click', function () {
        FP.groups = [newGroup()];
        render();
        var pre = $('fpLog');
        if (pre) pre.textContent = '还没有运行过';
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', install);
  } else {
    setTimeout(install, 500);
  }

  window.FP = FP;
})();
