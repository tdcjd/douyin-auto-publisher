/* ============================================================
   AI 写标题文案标签
   ============================================================ */
(function initAiCopy() {
  const btn = document.getElementById('btnAiCopy');
  if (!btn) return;

  btn.addEventListener('click', async () => {
    const files = (state.files || []).map(f => f.rel_path || f.path || f.name || f);
    if (!files.length) {
      toast('先在下面选一个作品，AI 才知道写什么', 'err');
      return;
    }
    const cart = document.getElementById('cartInput')
      ? document.getElementById('cartInput').value.trim() : '';
    const hint = document.getElementById('aiCopyHint')
      ? document.getElementById('aiCopyHint').value.trim() : '';
    const status = document.getElementById('aiCopyStatus');

    btn.disabled = true;
    if (status) status.textContent = '正在生成，稍等几秒…';
    try {
      const analyze = document.getElementById('aiAnalyzeVideo');
      const res = await post('/api/publish/ai_copy', {
        files, cart, hint, analyze_video: analyze ? analyze.checked : true,
      });
      if (!res.ok) throw new Error(res.error || '生成失败');

      const titleBox = document.getElementById('titleInput');
      const capBox = document.getElementById('captionInput');
      if (titleBox && res.title) {
        titleBox.value = res.title;
        titleBox.dispatchEvent(new Event('input', { bubbles: true }));
      }
      if (capBox && res.caption) {
        capBox.value = res.caption;
        capBox.dispatchEvent(new Event('input', { bubbles: true }));
      }
      if (res.tags && res.tags.length) {
        state.tags = res.tags.slice();
        if (typeof renderTags === 'function') {
          renderTags();
        } else {
          const tagBox = document.getElementById('tagInput');
          if (tagBox) {
            tagBox.value = res.tags.join(' ');
            tagBox.dispatchEvent(new Event('input', { bubbles: true }));
          }
        }
      }

      const how = res.source === 'ai'
        ? ('AI 生成' + (res.model ? '（' + res.model + '）' : ''))
        : '模板库生成（没配 DeepSeek Key）';
      if (status) {
        const vdesc = res.video_desc
          ? '<br>👁 看到的画面：' + esc(res.video_desc.slice(0, 70))
          : (res.vision_note ? '<br>👁 ' + esc(res.vision_note) : '');
        status.innerHTML = '✅ ' + esc(how) + vdesc +
          (res.note ? '<br>' + esc(res.note) : '') +
          '<br>标题：' + esc(res.title || '') +
          ' ｜ 标签：' + esc((res.tags || []).join(' '));
      }
      toast('标题文案标签已填好，可以直接发布', 'ok');
    } catch (e) {
      if (status) status.innerHTML = '⚠ ' + esc(e.message);
      toast(e.message, 'err');
    } finally {
      btn.disabled = false;
    }
  });
})();


/* ============================================================
   封面的另外两种来源：自己上传 / 素材库选
   （抽帧那条在 app.js 里，这里只补新入口）
   ============================================================ */
(function initCoverSources() {
  const up = document.getElementById('btnCoverUpload');
  const pick = document.getElementById('coverFile');
  const fromMedia = document.getElementById('btnCoverFromMedia');
  const status = document.getElementById('coverStatus');
  if (!up || !pick) return;

  function applyCover(res) {
    state.cover = {
      token: res.token, file: res.file, best: res.file, bestIndex: null, frames: [],
    };
    const panel = document.getElementById('coverPanel');
    if (panel) {
      panel.classList.remove('hidden');
      const list = document.getElementById('coverList');
      if (list) {
        list.innerHTML = '<div class="cover-item picked">' +
          '<img src="/api/cover/frame/' + encodeURIComponent(res.token) + '/' +
          encodeURIComponent(res.file) + '" loading="lazy">' +
          '<div class="cover-meta">已选封面</div></div>';
      }
    }
    if (status) status.innerHTML = '已选封面：<b>' + esc(res.file) + '</b>（发布时会设成竖版+横版）';
  }

  up.addEventListener('click', () => pick.click());
  pick.addEventListener('change', async () => {
    const f = (pick.files || [])[0];
    pick.value = '';
    if (!f) return;
    if (status) status.textContent = '正在上传…';
    try {
      const fd = new FormData();
      fd.append('file', f);
      const r = await fetch('/api/cover/upload', { method: 'POST', body: fd });
      const res = await r.json();
      if (!r.ok || !res.ok) throw new Error(res.error || '上传失败');
      applyCover(res);
      toast('封面图已上传', 'ok');
    } catch (e) {
      if (status) status.innerHTML = '⚠ ' + esc(e.message);
      toast(e.message, 'err');
    }
  });

  if (fromMedia) {
    fromMedia.addEventListener('click', async () => {
      try {
        const r = await api('/api/media/search?kind=image&sort=new');
        const items = (r.items || []).slice(0, 30);
        if (!items.length) return toast('素材库里还没有图片', 'err');
        const names = items.map((x, i) => (i + 1) + '. ' + x.name).join('\n');
        const pickIdx = prompt('素材库里的图片（输入序号）：\n\n' + names, '1');
        if (!pickIdx) return;
        const n = parseInt(pickIdx, 10);
        if (!(n >= 1 && n <= items.length)) return toast('序号不对', 'err');
        const res = await post('/api/cover/upload', { name: items[n - 1].name });
        if (!res.ok) throw new Error(res.error || '失败');
        applyCover(res);
        toast('已用素材库的图当封面', 'ok');
      } catch (e) { toast(e.message, 'err'); }
    });
  }
})();
