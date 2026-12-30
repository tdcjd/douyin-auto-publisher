/* ==========================================================================
   选品车（2026-10-28 新功能）
   一个「大百应号」抓选品车 → 分组按排程发布（带车/不带车穿插）
   ========================================================================== */
(function () {
  'use strict';

  const PC = {
    sets: [],
    set: null,
    buyins: [],
    doubaos: [],
    douyins: [],
    pubs: [],
    groups: [],
    tagPool: [],
    uid: 0,
    ready: false,
  };

  const el = (id) => document.getElementById(id);
  const h = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  };

  function pickTags3() {
    const pool = (PC.tagPool || []).slice();
    const out = [];
    while (out.length < 3 && pool.length) {
      out.push(pool.splice(Math.floor(Math.random() * pool.length), 1)[0]);
    }
    return out.map(function (t) {
      return '#' + String(t || '').replace(/^#+/, '').trim();
    }).filter(function (t) { return t.length > 1; }).join(' ');
  }

  function tryAutoTags(tries) {
    tries = tries || 0;
    const fill = function () {
      if (!PC.groups.length) PC.groups.push(newGroup());
      let changed = false;
      PC.groups.forEach(function (g) {
        if (!String(g.tags || '').trim()) { g.tags = pickTags3(); changed = true; }
      });
      if (changed) renderGroups();
    };
    if (PC.tagPool && PC.tagPool.length) { fill(); return; }
    api('/api/pipeline/tags').then(function (d) {
      PC.tagPool = (d && (d.pool || d.tags)) || [];
      if (PC.tagPool.length) { fill(); return; }
      if (tries < 5) setTimeout(function () { tryAutoTags(tries + 1); }, 1200);
    }).catch(function () {
      if (tries < 5) setTimeout(function () { tryAutoTags(tries + 1); }, 1500);
    });
  }

  // 从上一组复制：除豆包号/发布号/抖音号外的所有填空、勾选、图片
  function clonePrev(prev) {
    const g = newGroup();
    if (!prev) return g;
    const keep = ['uid', 'doubao', 'publish', 'douyin_web'];
    Object.keys(prev).forEach(function (k) {
      if (keep.indexOf(k) >= 0) return;
      if (typeof prev[k] === 'object' && prev[k] !== null) {
        g[k] = JSON.parse(JSON.stringify(prev[k]));
      } else {
        g[k] = prev[k];
      }
    });
    return g;
  }

  function newGroup() {
    PC.uid += 1;
    return {
      uid: 'pcg' + PC.uid,
      doubao: '', publish: '', count: 2,
      prompt: '',
      tags: '',
      // ★ 和仿品一样的小功能（2026-10-29）
      opt_on: true, opt_link: '', douyin_web: '',
      video_seconds: '', use_dur: true, opt_target_seconds: '8',
    extra_shots: false,
    extra_all_images: false,
    tts_text: '',
    keep_prev_audio: false,   // 勾了 = 保留豆包原声，与口播混音   // ★ 勾了就回百应再截 2 张商品图
      video_generate_first: false,
      wm_crop: false,   // 默认不裁剪（用户要求）
      target_douyin: '',
      cart_auto: true,
      face_image: '', face_name: '', bg_image: '', bg_name: '',
      template_video: ((PC.groups[0] || {}).template_video || ''),
      template_name: ((PC.groups[0] || {}).template_name || ''),
    template_video: '', template_name: '',   // ★ 视频模板（每组各自一份）
    template_hole: '',  template_dur_mode: 'video',  // 手动区域 / 成品时长模式
      declare_ai: false,
    };
  }

  async function load() {
    try {
      const d = await api('/api/pickcart');
      PC.sets = d.sets || [];
      PC.set = d.set || null;
      PC.buyins = d.buyins || [];
      PC.doubaos = d.doubaos || [];
      PC.pubs = d.pubs || [];
      PC.douyins = d.douyins || [];
    } catch (e) {
      PC.sets = [];
    }
    if (!PC.groups.length) PC.groups.push(newGroup());
    PC.ready = true;
    renderAll();
    tryAutoTags();
  }

  function renderAll() {
    renderBuyin();
    renderBatches();
    renderGrid();
    renderGroups();
  }

  function renderBuyin() {
    const sel = el('pcBuyin');
    if (!sel) return;
    const keep = sel.value;
    sel.innerHTML = '';
    const o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = PC.buyins.length ? '（选一个大百应号）' : '（还没有百应号，先添加）';
    sel.appendChild(o0);
    PC.buyins.forEach((a) => {
      const o = document.createElement('option');
      o.value = a.id;
      o.textContent = a.name + (a.status === 'ready' || a.status === 'logged_in' ? '' : '（未登录）');
      sel.appendChild(o);
    });
    if (keep) sel.value = keep;
    else if (PC.buyins.length === 1) sel.value = PC.buyins[0].id;
  }

  function renderBatches() {
    const box = el('pcBatches');
    if (!box) return;
    box.innerHTML = '';
    if (!PC.sets.length) return;
    PC.sets.forEach((s) => {
      const wrap = h('span', 'pc-batch-wrap' + (PC.set && PC.set.id === s.id ? ' on' : ''));
      const b = h('button', 'pc-batch' +
        (PC.set && PC.set.id === s.id ? ' on' : ''),
        (s.title || s.id) + ' · ' + s.count + ' 个');
      b.type = 'button';
      b.addEventListener('click', async () => {
        try {
          const d = await api('/api/pickcart?set_id=' + encodeURIComponent(s.id));
          PC.set = d.set || null;
          renderBatches();
          renderGrid();
        } catch (e) { /* ignore */ }
      });
      wrap.appendChild(b);

      // ★ 删除整批（连下面所有商品一起删）
      const del = h('button', 'pc-batch-del', '×');
      del.type = 'button';
      del.title = '删掉这一整批（下面的商品也一起删）';
      del.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        const okDel = window.confirm
          ? window.confirm('删掉「' + (s.title || s.id) + '」这一整批？下面的 ' + s.count + ' 个商品会一起删除')
          : true;
        if (!okDel) return;
        try {
          const r = await post('/api/pickcart/delete', { set_id: s.id });
          if (!r || r.ok === false) throw new Error('删除失败');
          PC.sets = PC.sets.filter((x) => x.id !== s.id);
          if (PC.set && PC.set.id === s.id) PC.set = null;
          if (!PC.set && PC.sets.length) {
            try {
              const d = await api('/api/pickcart?set_id=' + encodeURIComponent(PC.sets[0].id));
              PC.set = d.set || null;
            } catch (e) { /* ignore */ }
          }
          renderBatches();
          renderGrid();
          toast('已删除这一批', 'ok');
        } catch (e) {
          toast('删除失败：' + (e.message || e), 'err');
        }
      });
      wrap.appendChild(del);
      box.appendChild(wrap);
    });
  }

  function renderGrid() {
    const box = el('pcGrid');
    if (!box) return;
    box.innerHTML = '';
    const items = (PC.set && PC.set.items) || [];
    if (!items.length) {
      box.appendChild(h('div', 'pc-empty',
        '还没有商品 —— 选好大百应号，点「抓取选品车商品」'));
      return;
    }
    items.forEach((it, i) => {
      const c = h('div', 'pc-card');
      const th = h('div', 'pc-thumb');
      const _src = it.image
        ? ('/picks-img/' + encodeURIComponent(String(it.image).split(/[\\/]/).pop()))
        : (it.image_url || '');
      if (_src) {
        const img = document.createElement('img');
        img.src = _src;
        img.loading = 'lazy';
        img.addEventListener('error', () => { th.textContent = '无图'; });
        th.appendChild(img);
      } else {
        th.textContent = it.product_id ? '图已丢失' : '无图';
        if (it.product_id) th.title = '这一批是旧版本抓的，删掉重抓一次就有图了';
      }
      c.appendChild(th);
      c.appendChild(h('div', 'pc-title', (i + 1) + '. ' + (it.title || '')));
      const b = h('button', 'pc-copy', '复制链接');
      b.type = 'button';
      b.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(it.url || '');
          toast('链接已复制', 'ok');
        } catch (e) {
          toast((it.url || '').slice(0, 80), 'ok');
        }
      });
      c.appendChild(b);
      // ★ 删除这个商品（用户要求：截取到的商品要能删）
      const del = h('button', 'pc-del', '删除');
      del.type = 'button';
      del.title = '从这个批次里删掉这个商品';
      del.addEventListener('click', async () => {
        if (!PC.set || !PC.set.id) return;
        try {
          const r = await post('/api/pickcart/item/delete',
                               { set_id: PC.set.id, index: i });
          if (!r || r.ok === false) throw new Error('删除失败');
          PC.set.items = (PC.set.items || []).filter((_, k) => k !== i);
          renderGrid();
          renderBatches();
          toast('已删除', 'ok');
        } catch (e) {
          toast('删除失败：' + (e.message || e), 'err');
        }
      });
      c.appendChild(del);
      box.appendChild(c);
    });
  }

  /**
   * 分组里的账号下拉。
   *   opts.usedBy：其他组已选的账号 id 集合（发布号/抖音号互斥用）
   *   opts.kind  ：'doubao' 时按今日额度禁用
   *   百应号不传这两个 → 不限制
   */
  function selOf(list, value, placeholder, opts) {
    const o = opts || {};
    const used = o.usedBy || null;
    const s = document.createElement('select');
    s.className = 'pc-sel';
    const o0 = document.createElement('option');
    o0.value = '';
    o0.textContent = placeholder;
    s.appendChild(o0);
    (list || []).forEach((a) => {
      const op = document.createElement('option');
      op.value = a.id;
      let label = a.name;
      let dis = false;
      // ① 豆包额度满 → 禁用
      if (o.kind === 'doubao' && a.doubao_quota_full && a.id !== value) {
        // ★ 2026-11-15：额度满不再禁用（否则一天跑满就"选不了账号"），
        //   只提示；真正要不要跑，运行前由后端额度判断兜底。
        label += '（今日额度已满 ' + (a.doubao_video_count || 0) + '/' +
                 (a.doubao_video_limit || 0) + '）';
      }
      // ② 发布号 / 抖音号：别的组选过 → 禁用
      if (used && used[a.id] && a.id !== value) {
        // ★ 2026-11-15：以前这里会 disabled，导致组多了以后所有账号都灰掉
        //   （用户反复反馈"选不了账号"）。现在只提示，仍然可以选。
        label += '（已在别的组）';
      }
      op.textContent = label;
      if (dis) op.disabled = true;
      s.appendChild(op);
    });
    // ★ 2026-11-12：如果一个能选的都没有，明确提示原因（别让人以为是坏了）
    try {
      const usable = [...s.options].filter((o, i) => i > 0 && !o.disabled).length;
      if (!usable) {
        const hint = document.createElement('option');
        hint.disabled = true;
        hint.textContent = '（没有可选账号：可能额度已满或被其它组占用）';
        s.appendChild(hint);
      }
    } catch (e) {}
    s.value = value || '';
    return s;
  }

  /** 收集「除当前组以外其它组」已选的某个角色 */
  function usedElsewhere(role, gi) {
    const used = {};
    (PC.groups || []).forEach((g, i) => {
      if (i === gi) return;
      if (g && g[role]) used[g[role]] = 1;
    });
    return used;
  }


  /** 在某个下拉旁边显示"可用 N 个 / 共 M 个"，0 个时红字说明原因 */
  function attachAvailHint(row, sel, roleName) {
    try {
      const opts = [...sel.options].slice(1);
      const usable = opts.filter((o) => !o.disabled).length;
      const quotaFull = opts.filter((o) => /额度已满/.test(o.textContent)).length;
      const usedOther = opts.filter((o) => /已在别的组/.test(o.textContent)).length;
      const sp = document.createElement('span');
      sp.className = 'pc-hint';
      if (usable === 0) {
        const why = [];
        if (quotaFull) why.push('额度已满 ' + quotaFull + ' 个');
        if (usedOther) why.push('被别的组占用 ' + usedOther + ' 个');
        sp.style.color = '#ff6b6b';
        sp.textContent = roleName + '：没有可选账号' + (why.length ? '（' + why.join('，') + '）' : '');
      } else {
        sp.textContent = roleName + '可用 ' + usable + '/' + opts.length;
      }
      row.appendChild(sp);
    } catch (e) {}
  }

  function renderGroups() {
    // 2026-11-11: 分组设置弹窗打开时绝不重建，否则会把弹窗里的下拉清掉
    const _m = document.getElementById('gcModal');
    if (_m && !_m.classList.contains('hidden')) { return; }
    const box = el('pcGroups');
    if (!box) return;
    box.innerHTML = '';
    PC.groups.forEach((g, gi) => {
      const c = h('div', 'pc-group');
      c.dataset.gi = String(gi);   // ★ 给分组块一个身份（卡片去重/排序用）
      const head = h('div', 'pc-group-head');
      head.appendChild(h('b', '', '第 ' + (gi + 1) + ' 组'));
      if (PC.groups.length > 1) {
        const del = h('button', 'pc-group-del', '✕');
        del.type = 'button';
        del.addEventListener('click', () => {
          PC.groups.splice(gi, 1);
          renderGroups();
        });
        head.appendChild(del);
      }
      {
        const runOne = h('button', 'pc-group-run', '▶ 运行');
        runOne.type = 'button';
        runOne.style.display = 'none';   // 真正的红按钮在卡片操作行里
        runOne.addEventListener('click', async () => {
          try {
            runOne.disabled = true;
            runOne.textContent = '提交中…';
            const one = {
              doubao: g.doubao, publish: g.publish,
              count: parseInt(String(g.count || '1'), 10) || 1,
              prompt: g.prompt || '',
              tags: String(g.tags || '').split(/[\s,，]+/).filter(Boolean),
              cart_auto: !!((el('pcAltCart') || {}).checked),
              face_image: g.face_image || '', bg_image: g.bg_image || '',
              opt_on: !!g.opt_on, opt_link: String(g.opt_link || '').trim(),
              douyin_web: String(g.douyin_web || '').trim(),
              tts_text: String(g.tts_text || '').trim(),
              keep_prev_audio: !!g.keep_prev_audio,
              template_video: g.template_video || '',
              template_hole: String(g.template_hole || '').trim(),
              template_dur_mode: String(g.template_dur_mode || 'video'),
      template_hole: String(g.template_hole || '').trim(),
      template_dur_mode: String(g.template_dur_mode || 'video'),
              extra_shots: !!g.extra_shots,
              extra_all_images: !!g.extra_all_images,
              video_seconds: parseFloat(String(g.video_seconds || '').replace(/[^0-9.]/g, '')) || 0,
              opt_target_seconds: g.use_dur ? (parseFloat(String(g.opt_target_seconds || '').replace(/[^0-9.]/g, '')) || 0) : 0,
              video_generate_first: !!g.video_generate_first,
              wm_crop: !!g.wm_crop,
              declare_ai: g.declare_ai !== false,
              schedule_on: false, start_hour: 9, per_hour: 1, end_hour: 18,
              // ★ 单组运行也先送审核台（用户要求：不直接发布）
              review_mode: true, review: true,
            };
            if (!one.publish || !one.doubao) { toast('这组要选豆包号和发布号', 'err'); return; }
            const r = await post('/api/pickcart/run', {
              set_id: PC.set.id, buyin_account_id: (el('pcBuyin') || {}).value || '',
              groups: [one],
              target_douyin: String((el('pcTargetInput') || {}).value || '').trim(),
              schedule_on: false, alt_cart: false,
              review_mode: true,
            });
            if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
            toast('已只提交这一组，进度看下面日志', 'ok');
            startLogPoll();
          } catch (e) {
            toast('提交失败：' + (e.message || e), 'err');
          } finally {
            runOne.disabled = false;
            runOne.textContent = '▶ 运行';
          }
        });
        head.appendChild(runOne);
      }
      c.appendChild(head);

      const row1 = h('div', 'pc-row');
      row1.appendChild(h('label', 'pc-lb', '豆包号'));
      const dsel = selOf(PC.doubaos, g.doubao, '（选豆包号）', {kind: 'doubao'});
      dsel.addEventListener('change', () => { g.doubao = dsel.value; });   // ★ 不要重渲染（会把弹窗内容清空）
      row1.appendChild(dsel);
      row1.appendChild(h('label', 'pc-lb', '发布号'));
      const psel = selOf(PC.pubs, g.publish, '（选发布号）',
                         {usedBy: usedElsewhere('publish', gi)});
      psel.addEventListener('change', () => { g.publish = psel.value; });   // ★ 同上
      row1.appendChild(psel);
      attachAvailHint(row1, dsel, '豆包号');
      attachAvailHint(row1, psel, '发布号');
      row1.appendChild(h('label', 'pc-lb', '数量'));
      const num = document.createElement('input');
      num.type = 'text';
      num.className = 'pc-num';
      num.value = g.count;
      num.addEventListener('input', () => { g.count = num.value; });
      row1.appendChild(num);
      c.appendChild(row1);

      // ★ 2026-11-05：额外截图（勾了才回百应再截 2 张，共 3 张发给豆包）
      const rowExtra = h('div', 'pc-row');
      const chkExtra = document.createElement('label');
      chkExtra.className = 'pc-chk';
      const cbExtra = document.createElement('input');
      cbExtra.type = 'checkbox';
      cbExtra.checked = !!g.extra_shots;
      cbExtra.addEventListener('change', () => { g.extra_shots = cbExtra.checked; });
      chkExtra.appendChild(cbExtra);
      chkExtra.appendChild(document.createTextNode(
        ' 额外到百应再截 2 张商品图（勾了豆包收 3 张图）'));
      rowExtra.appendChild(chkExtra);
      const chkAll = document.createElement('label');
      chkAll.className = 'pc-chk';
      chkAll.style.marginLeft = '10px';
      const cbAll = document.createElement('input');
      cbAll.type = 'checkbox';
      cbAll.checked = !!g.extra_all_images;
      cbAll.addEventListener('change', () => { g.extra_all_images = cbAll.checked; });
      chkAll.appendChild(cbAll);
      chkAll.appendChild(document.createTextNode(' 截取该商品全部图片（回百应全抓）'));
      rowExtra.appendChild(chkAll);
      c.appendChild(rowExtra);

      const row2 = h('div', 'pc-row');
      row2.appendChild(h('label', 'pc-lb', '提示词'));
      // ★ 2026-11-12：必须用 textarea，input[type=text] 会把换行直接吃掉
      const ta = document.createElement('textarea');
      ta.className = 'pc-inp pc-inp-wide';
      ta.rows = 8;
      ta.style.width = '100%';
      ta.style.minHeight = '120px';
      ta.style.resize = 'vertical';
      ta.placeholder = '给豆包的提示词（必填，可多段/带换行，例如：展示商品细节，自然微动作，5秒，竖版9:16）';
      ta.value = g.prompt || '';
      ta.addEventListener('input', () => { g.prompt = ta.value; });
      row2.appendChild(ta);
      c.appendChild(row2);

      // ★ 2026-11-04：标签改到审核台按标签库随机抽，这里不再填
      if (!g.tags) g.tags = '';

      // ---- 和仿品一样的：FFmpeg 优化 + 音频链接 + 秒数 + 成品时长 + 短标题 ----
      const rowF = h('div', 'pc-row');
      const chkOpt = document.createElement('label');
      chkOpt.className = 'pc-chk';
      const cbOpt = document.createElement('input');
      cbOpt.type = 'checkbox';
      cbOpt.checked = !!g.opt_on;
      const optLink = document.createElement('input');
      optLink.type = 'text';
      optLink.className = 'pc-inp pc-inp-wide';
      optLink.placeholder = '抖音音频链接（勾了 FFmpeg 才用到，留空=用豆包原声）';
      optLink.value = g.opt_link || '';
      optLink.disabled = !g.opt_on;
      cbOpt.addEventListener('change', () => {
        g.opt_on = cbOpt.checked;
        optLink.disabled = !g.opt_on;
      });
      optLink.addEventListener('input', () => { g.opt_link = optLink.value; });
      chkOpt.appendChild(cbOpt);
      chkOpt.appendChild(document.createTextNode(' 通过 FFmpeg 优化'));
      rowF.appendChild(chkOpt);
      rowF.appendChild(optLink);
      c.appendChild(rowF);

      // ★ 填了音频链接后，要指定用哪个「抖音号」去抖音取音频
      const rowDy = h('div', 'pc-row');
      rowDy.appendChild(h('label', 'pc-lb', '抖音号（取音频）'));
      const dySel = document.createElement('select');
      dySel.className = 'pc-sel';
      const o0 = document.createElement('option');
      o0.value = '';
      o0.textContent = (PC.douyins && PC.douyins.length)
        ? '（选一个抖音号去截音频）' : '（还没有抖音号，先到控制台添加）';
      dySel.appendChild(o0);
      // ★ 2026-11-09：抖音号跨组互斥（别的组选过就禁用）
      const _dyUsed = usedElsewhere('douyin_web', gi);
      (PC.douyins || []).forEach((a) => {
        const o = document.createElement('option');
        o.value = a.id;
        let label = a.name;
        if (_dyUsed[a.id] && a.id !== g.douyin_web) {
          // 同上：只提示不禁用
          label += '（已在别的组）';
        }
        o.textContent = label;
        dySel.appendChild(o);
      });
      dySel.value = g.douyin_web || '';
      dySel.disabled = !g.opt_on;
      dySel.addEventListener('change', () => { g.douyin_web = dySel.value; });   // ★ 不重渲染
      cbOpt.addEventListener('change', () => { dySel.disabled = !cbOpt.checked; });
      rowDy.appendChild(dySel);
      rowDy.appendChild(h('span', 'pc-hint', '不填音频链接就不需要用'));
      attachAvailHint(rowDy, dySel, '抖音号');
      c.appendChild(rowDy);

      // ★ 口播文案：没选抖音号时，用这段文字合成语音（qwen3-tts-flash）
      const rowTts = h('div', 'pc-row');
      rowTts.appendChild(h('label', 'pc-lb', '口播文案'));
      const ttsIn = document.createElement('input');
      ttsIn.type = 'text';
      ttsIn.className = 'pc-inp-wide';
      ttsIn.placeholder = '没选抖音号时用它生成语音（设置页可配音色/语速/秒数）';
      ttsIn.value = g.tts_text || '';
      ttsIn.addEventListener('input', () => { g.tts_text = ttsIn.value; });
      rowTts.appendChild(ttsIn);
      const chkPrev = document.createElement('label');
      chkPrev.className = 'pc-chk';
      chkPrev.style.marginLeft = '8px';
      const cbPrev = document.createElement('input');
      cbPrev.type = 'checkbox';
      cbPrev.checked = !!g.keep_prev_audio;
      cbPrev.addEventListener('change', () => { g.keep_prev_audio = cbPrev.checked; });
      chkPrev.appendChild(cbPrev);
      chkPrev.appendChild(document.createTextNode(' 保留豆包原声（与口播混在一起）'));
      rowTts.appendChild(chkPrev);
      c.appendChild(rowTts);



      // 新勾选：视频生成（勾了才先点「视频生成」再上传）
      const rowG = h('div', 'pc-row');
      const chkGen = document.createElement('label');
      chkGen.className = 'pc-chk';
      const cbGen = document.createElement('input');
      cbGen.type = 'checkbox';
      cbGen.checked = !!g.video_generate_first;
      cbGen.addEventListener('change', () => { g.video_generate_first = cbGen.checked; });
      chkGen.appendChild(cbGen);
      chkGen.appendChild(document.createTextNode(' 视频生成（先点「视频生成」再上传图片和提示词）'));
      rowG.appendChild(chkGen);
      c.appendChild(rowG);

      // ★ 独立勾选：裁剪去水印（默认不勾；不勾就绝不裁剪）
      const rowC = h('div', 'pc-row');
      const chkCrop = document.createElement('label');
      chkCrop.className = 'pc-chk';
      const cbCrop = document.createElement('input');
      cbCrop.type = 'checkbox';
      cbCrop.checked = !!g.wm_crop;
      cbCrop.addEventListener('change', () => { g.wm_crop = cbCrop.checked; });
      chkCrop.appendChild(cbCrop);
      chkCrop.appendChild(document.createTextNode(' ✂ 裁剪去水印（FFmpeg，勾了才裁）'));
      rowC.appendChild(chkCrop);
      c.appendChild(rowC);

      const rowV = h('div', 'pc-row');
      // ★ 豆包秒数已去掉（用默认）
      const chkDur = document.createElement('label');
      chkDur.className = 'pc-chk';
      const cbDur = document.createElement('input');
      cbDur.type = 'checkbox';
      cbDur.checked = !!g.use_dur;
      const durSec = document.createElement('input');
      durSec.type = 'text';
      durSec.className = 'pc-num';
      durSec.placeholder = '1~60';
      durSec.value = g.opt_target_seconds || '';
      durSec.disabled = !g.use_dur;
      cbDur.addEventListener('change', () => {
        g.use_dur = cbDur.checked;
        durSec.disabled = !g.use_dur;
      });
      durSec.addEventListener('input', () => { g.opt_target_seconds = durSec.value; });
      chkDur.appendChild(cbDur);
      chkDur.appendChild(document.createTextNode(' 指定成品时长(秒)'));
      rowV.appendChild(chkDur);
      rowV.appendChild(durSec);
      c.appendChild(rowV);

      // ★ 商品短标题不再手填（发布时自动按商品名生成）
      if (g.cart_short_title === undefined) g.cart_short_title = '';

      const row4 = h('div', 'pc-row');
      const chk2 = document.createElement('label');
      chk2.className = 'pc-chk';
      const cb2 = document.createElement('input');
      cb2.type = 'checkbox';
      cb2.checked = g.declare_ai !== false;
      cb2.addEventListener('change', () => { g.declare_ai = cb2.checked; });
      chk2.appendChild(cb2);
      chk2.appendChild(document.createTextNode(' 内容由 AI 生成（自主声明）'));
      row4.appendChild(chk2);
      c.appendChild(row4);

      // 参考图（脸 / 背景）
      const row5 = h('div', 'pc-row');
      [['face', '脸的图'], ['bg', '背景图']].forEach(([kind, label]) => {
        const wrap = h('label', 'pc-img');
        wrap.appendChild(document.createTextNode(label + '：'));
        const file = document.createElement('input');
        file.type = 'file';
        file.accept = 'image/*';
        file.style.display = 'none';
        const btn = h('button', 'btn btn-ghost btn-sm', g[kind + '_name'] || '选择图片');
        btn.type = 'button';
        btn.addEventListener('click', () => file.click());
        file.addEventListener('change', async () => {
          const f = file.files && file.files[0];
          if (!f) return;
          const fd = new FormData();
          fd.append('file', f);
          try {
            const r = await fetch('/api/upload', { method: 'POST', body: fd });
            const d = await r.json();
            const one = (d.files && d.files[0]) || d;
            // ★ 必须存**绝对路径**（后端要 os.path.isfile 直接判断）
            g[kind + '_image'] = one.path || one.name || '';
            g[kind + '_name'] = one.original_name || f.name || '已选';
            btn.textContent = g[kind + '_name'];
            toast(label + ' 已上传', 'ok');
          } catch (e) {
            toast('上传失败', 'err');
          }
        });
        wrap.appendChild(btn);
        wrap.appendChild(file);
        row5.appendChild(wrap);
      });
      c.appendChild(row5);

      // ★ 2026-11-11：视频模板（把成片嵌进模板中央的 16:9 位）
      const rowTpl = h('div', 'pc-row');
      const wrapTpl = h('label', 'pc-img');
      wrapTpl.appendChild(document.createTextNode('视频模板：'));
      const fileTpl = document.createElement('input');
      fileTpl.type = 'file';
      fileTpl.accept = 'video/*';
      fileTpl.style.display = 'none';
      const btnTpl = h('button', 'btn btn-ghost btn-sm', g.template_name || '选择模板视频');
      btnTpl.type = 'button';
      btnTpl.addEventListener('click', () => fileTpl.click());
      fileTpl.addEventListener('change', async () => {
        const f = fileTpl.files && fileTpl.files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append('file', f);
        btnTpl.textContent = '上传中…';
        try {
          const r = await fetch('/api/upload', { method: 'POST', body: fd });
          const d = await r.json();
          const one = (d.files && d.files[0]) || d;
          g.template_video = one.path || '';
          g.template_name = one.original_name || f.name || '已选模板';
          btnTpl.textContent = g.template_name;
          toast('视频模板已上传', 'ok');
        } catch (e) {
          btnTpl.textContent = '选择模板视频';
          toast('模板上传失败', 'err');
        }
      });
      wrapTpl.appendChild(btnTpl);
      wrapTpl.appendChild(fileTpl);
      const btnTplClear = h('button', 'btn btn-ghost btn-sm', '清除');
      btnTplClear.type = 'button';
      btnTplClear.addEventListener('click', () => {
        g.template_video = '';
        g.template_name = '';
        btnTpl.textContent = '选择模板视频';
      });
      wrapTpl.appendChild(btnTplClear);
      rowTpl.appendChild(wrapTpl);
      c.appendChild(rowTpl);

      // ★ 2026-11-15：模板高级选项（可选）—— 手动区域 / 成品时长
      const rowTplAdv = h('div', 'pc-row');
      rowTplAdv.appendChild(h('label', 'pc-lb', '模板区域'));
      const tplHole = document.createElement('input');
      tplHole.type = 'text';
      tplHole.className = 'pc-inp';
      tplHole.style.width = '170px';
      tplHole.placeholder = '自动识别；可填 x,y,w,h';
      tplHole.value = g.template_hole || '';
      tplHole.addEventListener('input', () => { g.template_hole = tplHole.value.trim(); });
      rowTplAdv.appendChild(tplHole);

      rowTplAdv.appendChild(h('label', 'pc-lb', '成品时长'));
      const tplDur = document.createElement('select');
      tplDur.className = 'pc-sel';
      [['video', '以豆包成片为准'], ['template', '以模板时长为准']].forEach(([v, t]) => {
        const o = document.createElement('option');
        o.value = v; o.textContent = t;
        if ((g.template_dur_mode || 'video') === v) o.selected = true;
        tplDur.appendChild(o);
      });
      tplDur.addEventListener('change', () => { g.template_dur_mode = tplDur.value; });
      rowTplAdv.appendChild(tplDur);
      c.appendChild(rowTplAdv);


      box.appendChild(c);
    });
  }

  async function scrape() {
    const buyin = (el('pcBuyin') || {}).value || '';
    const limit = parseInt((el('pcLimit') || {}).value || '10', 10) || 10;
    if (!buyin) { toast('先选一个大百应号', 'err'); return; }
    const btn = el('pcScrape');
    if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
    try {
      const r = await post('/api/pickcart/scrape', { buyin_account_id: buyin, limit });
      if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
      toast('已开始抓取，进度在下面「选品车日志」里看', 'ok');
      startLogPoll();      // ★ 留在选品车页面，不跳控制台
    } catch (e) {
      toast('抓取失败：' + (e.message || e), 'err');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '🛒 抓取选品车商品'; }
    }
  }

  async function run() {
    if (!PC.set || !PC.set.id) { toast('先抓一批选品车商品', 'err'); return; }
    const groups = PC.groups.map((g) => ({
      doubao: g.doubao, publish: g.publish,
      count: parseInt(String(g.count || '1'), 10) || 1,
      prompt: g.prompt || '', tags: String(g.tags || '').split(/[\\s,，]+/).filter(Boolean),
      cart_auto: !!((el('pcAltCart') || {}).checked),
      face_image: g.face_image || '', bg_image: g.bg_image || '',
      opt_on: !!g.opt_on,
      opt_link: String(g.opt_link || '').trim(),
      douyin_web: String(g.douyin_web || '').trim(),
      extra_shots: !!g.extra_shots,
      extra_all_images: !!g.extra_all_images,
      tts_text: String(g.tts_text || '').trim(),
      keep_prev_audio: !!g.keep_prev_audio,
      template_video: g.template_video || '',
      template_hole: String(g.template_hole || '').trim(),
      template_dur_mode: String(g.template_dur_mode || 'video'),
      video_seconds: parseFloat(String(g.video_seconds || '').replace(/[^0-9.]/g, '')) || 0,
      opt_target_seconds: g.use_dur
        ? (parseFloat(String(g.opt_target_seconds || '').replace(/[^0-9.]/g, '')) || 0)
        : 0,
      cart_short_title: String(g.cart_short_title || '').trim().slice(0, 10),
      video_generate_first: !!g.video_generate_first,
      wm_crop: !!g.wm_crop,
      declare_ai: g.declare_ai !== false,
      schedule_on: !!((el('pcSchedule') || {}).checked),
      start_hour: 9, per_hour: 1, end_hour: 18,
    }));
    const bad = groups.find((g) => !g.publish || !g.doubao);
    if (bad) { toast('每组都要选豆包号和发布号', 'err'); return; }
    const btn = el('pcRun');
    if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
    try {
      const r = await post('/api/pickcart/run', {
        set_id: PC.set.id,
        groups: groups,
        schedule_on: !!((el('pcSchedule') || {}).checked),
        alt_cart: !!((el('pcAltCart') || {}).checked),
        start_hour: 9,
        end_hour: 18,
        buyin_account_id: (el('pcBuyin') || {}).value || '',
        // ★ 目标抖音号（全局一个）：输入框 > 点选的卡片 > 库里第一个
        review_mode: !!(el('pcReviewMode') || {}).checked,
        serial_mode: (function () {
          const s1 = el('pcSerial1'), s2 = el('pcSerial2');
          if (s1 && s1.checked) return 1;
          if (s2 && s2.checked) return 2;
          return 0;
        })(),
        gap_minutes: (function () {
          const on = el('pcGapOn');
          if (!on || !on.checked) return 0;
          let v = parseInt((el('pcGapMin') || {}).value || '10', 10);
          if (!isFinite(v)) v = 10;
          return Math.max(10, Math.min(60, v));
        })(),
        // ★ 2026-11-05：**没有填/没有选就是空** —— 不再自动拿列表里第一个
        //   （以前会自动挑一个目标号，导致没填也会去抖音截音频）
        target_douyin: (function () {
          const typed = String((el('pcTargetInput') || {}).value || '').trim();
          if (typed) return typed;
          return PC.targetSel ? String(PC.targetSel) : '';
        })(),
      });
      if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
      toast('已提交，进度在下面「选品车日志」里看', 'ok');
      startLogPoll();      // ★ 留在选品车页面
    } catch (e) {
      toast('提交失败：' + (e.message || e), 'err');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '🚀 开始发布'; }
    }
  }

  var _bound = false;

  /* ---------------- 目标抖音号（取音频用） ---------------- */
  function renderTargets() {
    const items = PC.targets || [];
    const box = el('pcTargetList');
    if (!box) return;
    box.innerHTML = '';
    if (!items.length) {
      box.appendChild(h('div', 'pc-hint', '还没有目标抖音号 —— 上面输入抖音号点「＋ 加入」'));
      return;
    }
    items.forEach((t) => {
      const card = h('div', 'pc-tcard' + (PC.targetSel === t.handle ? ' on' : ''));
      card.title = '点一下填到上面的「目标抖音号」';
      const av = h('div', 'pc-tcard-av');
      if (t.avatar) {
        const im = document.createElement('img');
        im.src = t.avatar;
        im.onerror = function () { im.remove(); av.textContent = '@'; };
        av.appendChild(im);
      } else {
        av.textContent = '@';
      }
      card.appendChild(av);
      const meta = h('div', 'pc-tcard-meta');
      meta.appendChild(h('div', 'pc-tcard-nick', t.nickname || t.handle || ''));
      meta.appendChild(h('div', 'pc-tcard-id', t.handle || ''));
      card.appendChild(meta);
      const del = h('button', 'pc-tcard-del', '×');
      del.type = 'button';
      del.title = '从库里删掉';
      del.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        try {
          await post('/api/pickcart/targets/delete', { handle: t.handle });
          PC.targets = (PC.targets || []).filter((x) => x.handle !== t.handle);
          renderTargets();
          toast('已删除', 'ok');
        } catch (e) { toast('删除失败：' + (e.message || e), 'err'); }
      });
      card.appendChild(del);
      card.addEventListener('click', () => {
        const inp = el('pcTargetInput');
        if (inp) inp.value = t.handle || '';
        PC.targetSel = t.handle || '';
        renderTargets();
        toast('已填入目标抖音号：@' + (t.handle || ''), 'ok');
      });
      box.appendChild(card);
    });
  }

  function loadTargets() {
    api('/api/pickcart/targets').then((d) => {
      PC.targets = (d && d.items) || [];
      renderTargets();
    }).catch(() => {});
  }

  function bindSerial() {
    const s1 = el('pcSerial1');
    const s2 = el('pcSerial2');
    const gapOn = el('pcGapOn');
    const gapMin = el('pcGapMin');
    if (s1 && !s1._bound) {
      s1._bound = true;
      s1.addEventListener('change', () => {
        if (s1.checked && s2) s2.checked = false;   // 两个只能选一个
      });
    }
    if (s2 && !s2._bound) {
      s2._bound = true;
      s2.addEventListener('change', () => {
        if (s2.checked && s1) s1.checked = false;
      });
    }
    if (gapMin && !gapMin._bound) {
      gapMin._bound = true;
      gapMin.addEventListener('blur', () => {
        let v = parseInt(gapMin.value || '10', 10);
        if (!isFinite(v)) v = 10;
        v = Math.max(10, Math.min(60, v));      // 最低 10，最高 60
        gapMin.value = String(v);
      });
    }
    if (gapOn && !gapOn._bound) {
      gapOn._bound = true;
      gapOn.addEventListener('change', () => {
        if (gapOn.checked && gapMin) gapMin.focus();
      });
    }
  }

  function bindTargets() {
    const addBtn = el('pcTargetAdd');
    const inp = el('pcTargetInput');
    if (!addBtn || !inp || addBtn._bound) return;
    addBtn._bound = true;
    const doAdd = async () => {
      const handle = String(inp.value || '').trim();
      if (!handle) { toast('先填对方的抖音号', 'err'); return; }
      try {
        const r = await post('/api/pickcart/targets/add', { handle });
        if (!r || r.ok === false) throw new Error((r && r.error) || '添加失败');
        PC.targetSel = handle;
        await loadTargets();
        renderTargets();
        toast('已加入目标抖音号库：@' + handle, 'ok');
      } catch (e) { toast('添加失败：' + (e.message || e), 'err'); }
    };
    addBtn.addEventListener('click', doAdd);
    inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') doAdd(); });
    inp.addEventListener('input', () => { PC.targetSel = inp.value.trim(); });
  }

  function bind() {
    if (_bound) return;      // ★ 只绑一次，否则一次点击触发两次
    _bound = true;
    const add = el('pcAddGroup');
    if (add) add.addEventListener('click', () => {
      const prev = PC.groups.length ? PC.groups[PC.groups.length - 1] : null;
      PC.groups.push(clonePrev(prev));      // 复制上一组（账号除外）
      renderGroups();
    });
    const sc = el('pcScrape');
    if (sc) sc.addEventListener('click', scrape);
    const rn = el('pcRun');
    if (rn) rn.addEventListener('click', run);
    const ab = el('pcAddBuyin');
    if (ab) {
      ab.addEventListener('click', () => {
        toast('请在「控制台 → 账号」里添加百应号', 'ok');
        if (window.switchView) window.switchView('console');
      });
    }
  }

  // 接管页面切换
  let entered = false;
  const origSwitch = window.switchView;
  window.switchView = function (view) {
    const r = origSwitch ? origSwitch.apply(this, arguments) : undefined;
    // ★ 只显示目标页面，其余全部隐藏（避免选品车和别的页面并排，用户反馈过）
    const MAP = {
      chat: 'viewChat', video: 'viewVideo', console: 'viewConsole',
      picks: 'viewPicks', pipeline: 'viewPipeline', fangpin: 'viewFangpin',
      qianchuan: 'viewQianchuan', settings: 'viewSettings',
      pickcart: 'viewPickcart',
      reviews: 'viewReviews',
      accounts: 'viewAccounts',
    };
    const wantId = MAP[view] || '';
    document.querySelectorAll('.view').forEach((x) => {
      if (wantId && x.id === wantId) {
        x.removeAttribute('hidden');
        x.classList.add('is-active');
      } else {
        x.classList.remove('is-active');
        x.setAttribute('hidden', '');
      }
    });
    if (view === 'pickcart') {
      bind();
      load();
      startLogPoll();
      loadTargets();      // 目标抖音号库
      bindTargets();
      bindSerial();       // 串行模式 + 发布间隔
      tryAutoTags();      // 自动随机 3 个标签
    } else {
      stopLogPoll();
    }
    return r;
  };

  /* ==================== 选品车自己的日志（就在本页底部） ==================== */
  var _logTimer = null;

  function startLogPoll() {
    if (_logTimer) return;
    pollLogs();
    _logTimer = setInterval(pollLogs, 2000);
  }

  function stopLogPoll() {
    if (_logTimer) {
      clearInterval(_logTimer);
      _logTimer = null;
    }
  }

  async function pollLogs() {
    try {
      const d = await api('/api/state');
      const jobs = (d.jobs || []).filter(function (j) {
        return (j.kind === 'pickcart');
      });
      renderLogs(jobs);
    } catch (e) { /* 忽略 */ }
  }

  function renderLogs(jobs) {
    const box = el('pcLogs');
    if (!box) return;
    box.innerHTML = '';
    if (!jobs.length) {
      box.appendChild(h('div', 'pc-log-empty', '还没有选品车任务'));
      return;
    }
    jobs.slice(0, 3).forEach(function (j) {
      const wrap = h('div', 'pc-log-job');
      const head = h('div', 'pc-log-head');
      head.appendChild(h('b', '', (j.nickname || j.kind_text || '任务') + '  '));
      const st = h('span', 'pc-log-st ' + (j.status || ''), j.status || '');
      head.appendChild(st);
      wrap.appendChild(head);
      const pre = h('pre', 'pc-log-body');
      const lines = (j.logs || []).slice(-14).map(function (x) {
        return (x && x.msg) ? x.msg : String(x);
      });
      pre.textContent = lines.join('\n');
      wrap.appendChild(pre);
      box.appendChild(wrap);
    });
  }

  window.PICKCART = { load: load, groups: () => PC.groups, state: PC };
})();

/* close modal -> refresh card summary */
document.addEventListener('click', function (e) {
  const t = e.target;
  if (!t || !t.id) return;
  if (t.id === 'gcModalOk' || t.id === 'gcModalX') {
    setTimeout(function () { try { renderGroups(); } catch (err) {} }, 60);
  }
}, true);
