/* update.js */

  /** 状态提示：全局没有就自己写一行到顶部状态条（避免 ReferenceError） */
  function setStatus(text, kind) {
    try {
      if (typeof window.setStatus === 'function' && window.setStatus !== setStatus) {
        window.setStatus(text, kind);
        return;
      }
    } catch (e) {}
    try {
      var el2 = document.getElementById('updateHint') ||
                document.getElementById('versionHint');
      if (el2) { el2.textContent = text || ''; }
    } catch (e) {}
  }

/* ==========================================================================
   更新流程（弹窗式）

   用户要的流程：
     点「检查更新」-> **弹窗**（不是跳页面）
       · 正在检查…
       · 已是最新版本 vX            -> [知道了]
       · 发现新版本 vX（含更新说明）-> [确定更新] [取消]
     点「确定更新」-> 软件**立刻关闭** -> 一个**独立的进度条窗口**接着
       下载 + 解压 + 替换（它不会跟着软件一起关）-> 跑完问是否重启

   之前为什么坏：app.js 那套只调 install（下载）、从不调 apply，
   所以文件下下来了但软件不重启、版本永远不变；
   而 update.js 那套是"等 1.2 秒 -> 正则匹配提示文字 -> 匹配上才下载"，
   检测慢一点就什么都不发生。现在合成一套，全部直接调接口，不猜任何文字。
   ========================================================================== */
(function () {
  'use strict';

  var busy = false;
  var modal = null;

  function el(id) { return document.getElementById(id); }

  function build() {
    if (modal) return modal;
    var mask = document.createElement('div');
    mask.className = 'upd-mask';
    mask.id = 'updMask';
    mask.innerHTML =
      '<div class="upd-card" role="dialog" aria-label="检查更新">' +
        '<div class="upd-head"><b id="updTitle">检查更新</b>' +
          '<button class="upd-x" id="updX" type="button" title="关闭">✕</button></div>' +
        '<div class="upd-body" id="updBody"></div>' +
        '<div class="upd-foot" id="updFoot"></div>' +
      '</div>';
    document.body.appendChild(mask);
    mask.addEventListener('click', function (e) { if (e.target === mask) close(); });
    modal = mask;
    return mask;
  }

  function close() { if (modal) modal.classList.remove('on'); }

  function open(bodyHtml, footHtml, title) {
    var m = build();
    el('updTitle').textContent = title || '检查更新';
    el('updBody').innerHTML = bodyHtml || '';
    el('updFoot').innerHTML = footHtml || '';
    m.classList.add('on');
    var x = el('updX');
    if (x && !x.__b) { x.__b = 1; x.addEventListener('click', close); }
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function bindOk() {
    var o = el('updOk');
    if (o) o.addEventListener('click', close);
  }

  function check() {
    if (busy) return;
    busy = true;
    var btn = el('btnCheckUpdate'), top = el('btnTopUpdate');
    [btn, top].forEach(function (b) { if (b) b.disabled = true; });

    open('<div class="upd-loading">正在检查有没有新版本…</div>', '', '检查更新');

    api('/api/update/check').then(function (d) {
      // ★ 存下来：apply 直接用里面的 download_url，不再联网
      if (d && d.ok !== false) { window.__UPD_LAST = d; }
      if (d && d.ok === false) {
        open('<div class="upd-err">检查失败：'
      + esc(d.error || d.message || '未知原因')
      + (d.hint ? '<br><span style="opacity:.75">' + esc(d.hint) + '</span>' : '') +
             '</div><div class="upd-tip">可能是网络问题，过一会儿再试。</div>',
             '<button class="btn" id="updOk" type="button">知道了</button>', '检查更新');
        bindOk();
        return;
      }
      var local = (d && d.local) || '-';
      var has = d && (d.has_update || (d.remote && d.remote !== d.local));
  var hint = (d && d.hint) || (d && d.stamp_mismatch
    ? ('更新没完全生效：文件 v' + (d.stamp || '?') + '，程序 v' + (d.local || '?') + '，请再点一次更新')
    : '');
      if (!has) {
        open('<div class="upd-ok">已经是最新版本</div>' +
             '<div class="upd-tip">当前版本 v' + esc(local) + '</div>' +
    (hint ? '<div class="upd-tip" style="color:#ffb454">' + esc(hint) + '</div>' : ''),
             '<button class="btn" id="updOk" type="button">知道了</button>', '检查更新');
        bindOk();
        return;
      }
      var notes = (d && d.notes) ? '<div class="upd-notes">' + esc(d.notes) + '</div>' : '';
      open(
        '<div class="upd-new">发现新版本 <b>v' + esc(d.remote) + '</b>' +
        '<span class="upd-tip">（当前 v' + esc(local) + '）</span></div>' + notes +
        '<div class="upd-tip">更新只会替换程序文件，' +
        '<b>账号、登录态、Key、素材、链接库都会保留</b>。<br>' +
        '点「确定更新」后软件会关闭，接着会出现一个进度条窗口，' +
        '它不会跟着软件一起关。</div>',
        '<button class="btn" id="updCancel" type="button">取消</button>' +
        '<button class="btn btn-primary" id="updGo" type="button">确定更新</button>',
        '发现新版本');
      var c = el('updCancel'), g = el('updGo');
      if (c) c.addEventListener('click', close);
      if (g) g.addEventListener('click', doApply);
    }).catch(function (e) {
      open('<div class="upd-err">检查失败：' + esc(e.message) + '</div>' +
           '<div class="upd-tip">可能是网络问题，过一会儿再试。</div>',
           '<button class="btn" id="updOk" type="button">知道了</button>', '检查更新');
      bindOk();
    }).then(function () {
      busy = false;
      [btn, top].forEach(function (b) { if (b) b.disabled = false; });
    });
  }

  function doApply() {
    var g = el('updGo');
    if (g) { g.disabled = true; g.textContent = '正在下载…'; }
    open(
      '<div class="upd-new">正在下载更新包…</div>' +
      '<div style="height:10px;background:#1b1f28;border-radius:6px;overflow:hidden;margin:10px 0">' +
      '<div id="updBar" style="height:100%;width:0%;background:#2ecc71;transition:width .25s"></div></div>' +
      '<div class="upd-tip" id="updPct">0%</div>' +
      '<div class="upd-tip">下载好之后会自动替换文件、重启软件。' +
      '账号、登录态、Key、素材都会保留。</div>',
      '', '更新中');
    setStatus('正在下载更新包…', 'ok');

    function setBar(pct, text) {
      var b = el('updBar'), t = el('updPct');
      if (b) b.style.width = Math.max(0, Math.min(100, pct || 0)) + '%';
      if (t) t.textContent = text || ((pct || 0) + '%');
    }

    function pollProgress() {
      return new Promise(function (resolve, reject) {
        var t0 = Date.now();
        var iv = setInterval(function () {
          fetch('/api/update/progress').then(function (r) { return r.json(); })
            .then(function (d) {
              var st = (d && (d.progress || d)) || {};
              var pct = parseInt(st.percent || 0, 10) || 0;
              setBar(pct, (st.message || '') + '  ' + pct + '%');
              if (st.error) {
                clearInterval(iv);
                reject(new Error(st.error));
                return;
              }
              var staged = st.staged || '';
              var done = (pct >= 100) || st.phase === 'done' || st.finished === true;
              if (done && staged) { clearInterval(iv); resolve(staged); return; }
              if (Date.now() - t0 > 15 * 60 * 1000) {
                clearInterval(iv);
                reject(new Error('下载超时（15 分钟）'));
              }
            })
            .catch(function () { /* 网络抖动就继续轮询 */ });
        }, 900);
      });
    }

    fetch('/api/update/install', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    }).then(function (r) { return r.json().catch(function () { return {}; }); })
      .then(function (d) {
        if (d && d.ok === false) {
          var msg = (d.error || d.message || '');
          if (/已经是最新|已下载|已经在下载|staged/i.test(msg)) return 'continue';
          throw new Error(msg || '下载失败');
        }
        return pollProgress();
      })
      .then(function (staged) {
        setBar(100, '正在替换文件…');
        return fetch('/api/update/apply', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ restarts: true })
        });
      })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) {
        return { ok: r.ok, data: d || {} };
      }); })
      .then(function (x) {
        if (!x.ok || (x.data && x.data.ok === false)) {
          throw new Error((x.data && (x.data.error || x.data.message)) || '替换失败');
        }
        open('<div class="upd-new">正在替换文件</div>' +
             '<div class="upd-tip">软件马上关闭，替换完成后会自动重新打开。<br><br>' +
             '如果 2 分钟后还没自动打开，手动双击一次 DouyinPublisher.exe 即可' +
             '（文件此时已经替换完）。</div>', '', '更新中');
        setStatus('正在替换文件，软件即将关闭…', 'ok');
      })
      .catch(function (e) {
        showManual((e && e.message) || '更新失败');
      });

    function showManual(reason) {
      if (g) { g.disabled = false; g.textContent = '再试一次'; }
      setStatus('更新失败：' + reason, 'err');
      api('/api/update/log').then(function (rr) {
        var lg = (rr && rr.log) || {};
        var lines = (lg.apply || []).slice(-15);
        open(
          '<div class="upd-err">这次更新没成功</div>' +
          '<div class="upd-tip">原因：' + esc(reason) + '<br><br>' +
          '可以再点一次「检查更新」重试；如果反复失败，把下面日志文件发给我：<br>' +
          '<b>' + esc(lg.apply_path || 'data/logs/update_apply.log') + '</b><br>' +
          '<b>data/logs/update_bat.log</b>、<b>data/logs/update_result.txt</b></div>' +
          '<div class="upd-tip" style="text-align:left">最后几行：<br>' +
          '<div style="max-height:150px;overflow:auto;background:#111;color:#ddd;' +
          'padding:8px;border-radius:6px;font-family:Consolas,monospace;font-size:11px;' +
          'white-space:pre-wrap">' + (lines.length ? esc(lines.join('\n')) : '（空）') + '</div></div>',
          '<button class="btn" id="updOk" type="button">知道了</button>',
          '更新失败');
        bindOk();
      }).catch(function () {
        open('<div class="upd-err">这次更新没成功</div><div class="upd-tip">' + esc(reason) + '</div>',
             '<button class="btn" id="updOk" type="button">知道了</button>', '更新失败');
        bindOk();
      });
    }
  }

  function init() {
    var retry = el('btnRetryUpdate');
    if (retry && !retry.__updBound) {
      retry.__updBound = true;
      retry.addEventListener('click', async function () {
        var hint = el('retryUpdateHint');
        try {
          if (hint) hint.textContent = '正在检查…';
          var d = await api('/api/update/check');
          if (!d || !d.has_update) {
            if (hint) hint.textContent = '服务器上就是最新版本，请手动覆盖安装包一次';
            return;
          }
          if (hint) hint.textContent = '开始更新…';
          await doApply(d);
        } catch (e) {
          if (hint) hint.textContent = '更新失败：' + (e.message || e);
        }
      });
    }
    var check1 = el('btnCheckUpdate'), top = el('btnTopUpdate');
    [check1, top].forEach(function (b) {
      if (b && !b.__updBound3) {
        b.__updBound3 = true;
        b.addEventListener('click', function (e) { e.preventDefault(); check(); });
      }
    });
    api('/api/update/verify').then(function (d) {
      var r = (d && d.result) || {};
      if (r.checked && !r.ok) {
        var box = el('updFail'), txt = el('updFailText');
        if (box && txt) { box.style.display = ''; txt.textContent = r.message || ''; }
      }
    }).catch(function () {});
  }

  window.UPDATE = { check: check, apply: doApply };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
