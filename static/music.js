/* ==========================================================================
   背景音乐 —— 三处发布入口共用的小工具
   （控制台发布表单 / 一键成片每组 / 选品卡片的「一键运行」）

   为什么单独放一个文件：这三处的 DOM 结构不一样（控制台和选品弹窗是固定 id，
   一键成片的组是动态渲染的、只能用 class），但**取值的规则、上传的接口、
   校验的文案**必须完全一致 —— 复制三份迟早会改漏一处。

   对外只暴露 window.MUSIC。
   ========================================================================== */
(function () {
  'use strict';

  /* 四种模式。value 要跟后端约定的一致：
       none   = 不配（默认）
       hot    = 用发布页当前的热门音乐
       search = 用下面填的关键词去搜，选第一首
       upload = 用自己上传的文件（music_file 是后端返回的本地路径） */
  var MODES = [
    { v: 'none', t: '不配音乐（默认）' },
    { v: 'hot', t: '用发布页的热门音乐' },
    { v: 'search', t: '搜索我指定的音乐' },
    { v: 'upload', t: '上传我的音乐文件' }
  ];

  var ACCEPT = '.mp3,.wav,.m4a,.aac,.flac,.ogg,audio/*';
  var MAX_MB = 50;

  /** 下拉的 option 列表（拼进 innerHTML 用） */
  function optionsHtml() {
    return MODES.map(function (m) {
      return '<option value="' + m.v + '">' + m.t + '</option>';
    }).join('');
  }

  /** 人类看得懂的大小 */
  function fmtSize(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  /**
   * 按当前模式显示/隐藏那两行。
   *
   * 约定：容器里带 `data-music-when="search"` / `"upload"` 的元素，
   * 只有模式对得上时才显示。这样三处用同一套 HTML 写法。
   */
  function sync(root) {
    if (!root) return;
    var sel = root.querySelector('[data-music-mode]');
    var mode = sel ? sel.value : 'none';
    var rows = root.querySelectorAll('[data-music-when]');
    for (var i = 0; i < rows.length; i++) {
      var want = rows[i].getAttribute('data-music-when');
      // 支持 "search upload" 这种多值写法
      var on = want.split(/\s+/).indexOf(mode) >= 0;
      rows[i].classList.toggle('hidden', !on);
    }
    // 选了"用热门音乐"时，顺手把热门是什么显示出来（拿不到就算了，不打扰用户）
    var tip = root.querySelector('[data-music-hot-tip]');
    if (tip && mode === 'hot') fillHotTip(tip);
  }

  var hotCache = null;
  function fillHotTip(tip) {
    if (hotCache) { tip.textContent = hotCache; return; }
    tip.textContent = '正在看当前热门音乐…';
    // 拿不到就静默留个普通说明，**不报错**（后端也可能没实现这个接口）
    api('/api/music/hot').then(function (d) {
      var list = (d && d.musics) || [];
      if (list.length) {
        var m = list[0];
        hotCache = '当前热门：' + (m.name || '（没名字）') +
                   (m.author ? ' - ' + m.author : '') + '（发布时自动选它）';
      } else {
        hotCache = '发布时会自动挑一首当前热门的';
      }
      tip.textContent = hotCache;
    }).catch(function () {
      hotCache = '发布时会自动挑一首当前热门的';
      tip.textContent = hotCache;
    });
  }

  /**
   * 上传音乐文件。
   * ⚠ 必须用 FormData + fetch —— 全局的 post() 发的是 JSON，传不了文件。
   */
  function upload(file) {
    return new Promise(function (resolve, reject) {
      if (!file) { reject(new Error('没选文件')); return; }
      if (file.size > MAX_MB * 1024 * 1024) {
        reject(new Error('文件太大了（' + fmtSize(file.size) + '），最多 ' + MAX_MB + ' MB'));
        return;
      }
      var fd = new FormData();
      fd.append('file', file);          // 字段名固定叫 file，后端按这个收
      fetch('/api/music/upload', { method: 'POST', body: fd })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (d) {
            if (!res.ok || !d || d.ok === false || !d.path) {
              throw new Error((d && (d.error || d.message)) || ('上传失败 ' + res.status));
            }
            return d;
          });
        })
        .then(resolve)
        .catch(reject);
    });
  }

  /**
   * 收数据。三个地方提交时都用这一份，保证字段名不会写歪。
   * filePath 是上传成功后后端给的路径。
   */
  function collect(mode, keyword, filePath) {
    var m = mode || 'none';
    var out = { music_mode: m, music_keyword: '', music_file: '' };
    if (m === 'search') out.music_keyword = (keyword || '').trim();
    if (m === 'upload') out.music_file = filePath || '';
    return out;
  }

  /**
   * 校验。返回错误文案；没问题返回空串。
   * prefix 用来区分是哪一处（比如「第 2 组：」）。
   */
  function validate(mode, keyword, filePath, prefix) {
    var p = prefix || '';
    var m = mode || 'none';
    if (m === 'search' && !(keyword || '').trim()) {
      return p + '选了「搜索我指定的音乐」，但还没填歌名';
    }
    if (m === 'upload' && !filePath) {
      return p + '选了「上传我的音乐文件」，但还没选文件';
    }
    return '';
  }

  /* ----------------------------------------------------------------------
     绑定：下拉一变就切换那两行的显示
     用事件委托挂在 document 上（只挂一次），这样**动态渲染出来的组**也能生效 ——
     一键成片的组是 innerHTML 重画的，直接绑元素会随旧元素一起消失。
     ---------------------------------------------------------------------- */
  var delegated = false;
  function bindDelegated() {
    if (delegated) return;
    delegated = true;
    document.addEventListener('change', function (ev) {
      var sel = ev.target.closest ? ev.target.closest('[data-music-mode]') : null;
      if (!sel) return;
      var root = sel.closest('[data-music-box]') || sel.parentNode;
      sync(root);
    });
  }

  bindDelegated();

  window.MUSIC = {
    MODES: MODES,
    ACCEPT: ACCEPT,
    MAX_MB: MAX_MB,
    optionsHtml: optionsHtml,
    fmtSize: fmtSize,
    sync: sync,
    upload: upload,
    collect: collect,
    validate: validate,
    bind: bindDelegated
  };
})();
