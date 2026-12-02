/* ==========================================================================
   共享答疑视图工厂（学生端「AI 智能答疑」/ 教师端「智能助手」共用）
   --------------------------------------------------------------------------
   用法：AgentChatView.create(config) 返回一个 Chat 对象，各端在自己的视图模块里注册：

       const Chat = AgentChatView.create({ viewKey: 'ai', containerId: '#view-ai', ... });
       Router.register('ai', { title: 'AI 智能答疑', mount: () => Chat.render() });

   三端差异全部由 config 提供（容器、顶部徽标、欢迎语、推荐问题、界面动作白名单），
   渲染与流式解析只有这一份实现，避免各端各写一遍后行为漂移。
   依赖全局：U / Toast / Router / API / Auth / icon。
   ========================================================================== */
window.AgentChatView = (function () {
  'use strict';
  const chatRequestScope = window.RequestScope || { guard: (_view, fn) => fn, capture: () => () => true, wait: value => value };

  /* ---------- 打字机动画 + 粒子飞溅（欢迎区） ---------- */

  /** 每轮显示 welcome 标题时的打字机效果（只播放一次）。标题隐藏 → 逐字显出 → 停留 */
  function startTypewriter(el) {
    if (!el) return;
    const text = el.dataset.text || el.textContent || '';
    if (!text) return;
    el.textContent = '';

    const PHASE = {
      TYPO: 55,     // 打字速度 ms/字
      HOLD: 3000,    // 打完后停留 ms
    };

    let i = 0;
    const typeIn = () => {
      if (i < text.length) {
        el.textContent += text[i++];
        setTimeout(typeIn, PHASE.TYPO);
      } else {
        // 打完 + 停留后永久显示，不再擦除
      }
    };

    typeIn();
  }

  /** 在指定元素上方触发粒子飞溅（<6 个粒子，弹性缩放） */
  function burstParticles(el) {
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const colors = ['#3b82f6', '#06b6d4', '#8b5cf6', '#ec4899', '#f59e0b', '#10b981'];
    const N = Math.floor(Math.random() * 4) + 3;  // 3~6 个

    const canvas = document.createElement('canvas');
    canvas.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;pointer-events:none;z-index:9999;';
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight;
    document.body.appendChild(canvas);

    const ctx = canvas.getContext('2d');
    const particles = Array.from({ length: N }, (_, k) => ({
      x: cx, y: cy,
      vx: (Math.random() - 0.5) * 6,
      vy: (Math.random() - 0.5) * 6 - 2,
      r: Math.random() * 5 + 3,
      color: colors[k % colors.length],
      alpha: 1,
      decay: Math.random() * 0.025 + 0.018,
    }));

    let raf;
    const draw = () => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      let alive = false;
      for (const p of particles) {
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.15;
        p.alpha -= p.decay;
        if (p.alpha <= 0) continue;
        alive = true;
        ctx.save();
        ctx.globalAlpha = Math.max(0, p.alpha);
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
      if (alive) {
        raf = requestAnimationFrame(draw);
      } else {
        cancelAnimationFrame(raf);
        canvas.remove();
      }
    };
    raf = requestAnimationFrame(draw);
  }

  /**
   * 轻量 Markdown → HTML 渲染（讲解 Agent 输出为 Markdown）。
   * 支持：**加粗** / *斜体* / `行内代码` / ```代码块``` / #~###### 标题 /
   *       - 无序列表 / 1. 有序列表 / > 引用 / **| 表格 |** / 空行分段。
   * 表格会渲染成真 `<table>`（不再是原始竖线文本），见下方 tableHtml()。
   * 所有角色与历史正文都先转义 HTML；只生成本渲染器控制的 Markdown 标签。
   */
  function mdToHtml(src) {
    if (src == null) return '';
    let text = String(src)
      .replace(/[；，]?\s*开始作答和提交由你自己完成。?/g, '')
      .replace(/[；，]?\s*作答和提交由你自己完成。?/g, '');
    // 原始 HTML 永不执行；代码围栏也在转义后提取。仅恢复行首 Markdown 引用标记。
    text = U.esc(text).replace(/^(\s*)&gt;/gm, '$1>');
    // 1) 先摘出 fenced 代码块，避免块内语法被二次转换
    const fences = [];
    text = text.replace(/```[a-zA-Z0-9_-]*\r?\n?([\s\S]*?)```/g, (_, code) => {
      fences.push('<pre class="md-pre"><code>' + code.replace(/\n$/, '') + '</code></pre>');
      return '\n\u0000F' + (fences.length - 1) + '\u0000\n';
    });
    // 2) 行内语法
    const inline = (s) => {
      const fragments = [];
      const keep = html => '\u0000I' + (fragments.push(html) - 1) + '\u0000';
      // 代码和链接先摘出，避免粗体等语法改写 URL，代码中的链接也不应变成按钮。
      let value = s.replace(/`([^`]+)`/g, (_, code) => keep('<code>' + code + '</code>'));
      value = value.replace(/\\(.)/g, (match, punctuation) =>
        punctuation.charCodeAt(0) < 128 && /[^a-zA-Z0-9\s]/.test(punctuation) ? keep(punctuation) : match);
      value = value.replace(/(?<!!)\[([^\]\n]+)\]\((https?:\/\/[^\s<>]+)\)/gi, (match, label, href) => {
        const raw = href.replace(/&(amp|quot|#39|lt|gt);/g,
          entity => ({ '&amp;': '&', '&quot;': '"', '&#39;': "'", '&lt;': '<', '&gt;': '>' }[entity]));
        try {
          const url = new URL(raw);
          if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password
              || raw.length > 2048 || /[\s<>"'\\\x00-\x1f]/.test(raw)) return match;
          return keep('<a class="md-link" href="' + U.esc(url.href) + '" target="_blank" rel="noopener noreferrer">'
            + label + '</a>');
        } catch (_) { return match; }
      });
      return value.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
        .replace(/\u0000I(\d+)\u0000/g, (_, index) => fragments[Number(index)]);
    };

    // 2.5) 表格：先整体摘出「表头 + |---|---| 分隔行 + 数据行」的连续块，
    //      换成占位符，避免被下面的逐行逻辑当成普通段落（那样只会得到一排竖线）。
    const tables = [];
    const isRow = (l) => /^\s*\|.*\|\s*$/.test(l || '');
    const cellsOf = (l) => String(l).trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
    // 分隔行：每格只由 - 和可选的对齐冒号组成（GFM 允许单横线，如 |:-:|）
    const isSep = (l) => isRow(l) && cellsOf(l).every(c => /^:?-+:?$/.test(c));
    // 列对齐：分隔行写了 :--- / :---: / ---: 就按它，没写就**默认居中**。
    // 关键：**同一列的表头与数据行共用一份对齐** —— 早前表头左对齐、数字列却右对齐，
    // 于是出现「内容对不上标题列」的错位观感。
    const alignOf = (l) => cellsOf(l).map(c => (/^:-+:$/.test(c) ? 'center' : (/-+:$/.test(c) ? 'right' : (/^:-+/.test(c) ? 'left' : ''))));
    const alignAttr = (a) => ' class="md-' + (a || 'center') + '"';
    const tableHtml = (head, aligns, rows) => {
      const colAlign = head.map((_, i) => aligns[i] || 'center');
      const th = head.map((h, i) => '<th' + alignAttr(colAlign[i]) + '>' + inline(h) + '</th>').join('');
      const body = rows.map(r => '<tr>' + head.map((_, i) => {
        const t = r[i] == null ? '' : r[i];
        return '<td' + alignAttr(colAlign[i]) + '>' + inline(t) + '</td>';
      }).join('') + '</tr>').join('');
      return '<div class="md-table-wrap"><table class="md-table"><thead><tr>' + th +
        '</tr></thead><tbody>' + body + '</tbody></table></div>';
    };
    {
      const out = [];
      const lines = text.split('\n');
      let i = 0;
      while (i < lines.length) {
        // 表头行的下一行必须是分隔行，才算一张表（否则只是普通带竖线的句子）
        if (isRow(lines[i]) && isSep(lines[i + 1] || '')) {
          const head = cellsOf(lines[i]);
          const aligns = alignOf(lines[i + 1]);
          i += 2;
          const rows = [];
          while (i < lines.length && isRow(lines[i])) { rows.push(cellsOf(lines[i])); i++; }
          tables.push(tableHtml(head, aligns, rows));
          out.push('\u0000T' + (tables.length - 1) + '\u0000');
        } else {
          out.push(lines[i]);
          i++;
        }
      }
      text = out.join('\n');
    }

    // 3) 块级：按空行分段，段内识别标题/列表/引用/表格
    const html = text.split(/\n{2,}/).map(par => {
      const blocks = [];
      let list = null;
      const textLines = [];
      const flushText = () => {
        if (!textLines.length) return;
        blocks.push('<p>' + textLines.join('<br>') + '</p>');
        textLines.length = 0;
      };
      const flushList = () => { if (list) { blocks.push('</' + list + '>'); list = null; } };
      const flushBlocks = () => { flushText(); flushList(); };
      par.split('\n').forEach(raw => {
        const line = raw.replace(/\r$/, '');
        const fence = line.match(/^\s*\u0000F(\d+)\u0000\s*$/);
        if (fence) { flushBlocks(); blocks.push(fences[+fence[1]]); return; }
        const tbl = line.match(/^\s*\u0000T(\d+)\u0000\s*$/);
        if (tbl) { flushBlocks(); blocks.push(tables[+tbl[1]]); return; }
        const h = line.match(/^(#{1,6})\s+(.*)/);
        if (h) { flushBlocks(); blocks.push('<div class="md-h md-h' + h[1].length + '">' + inline(h[2]) + '</div>'); return; }
        const ul = line.match(/^\s*[-*•]\s+(.*)/);
        if (ul) { flushText(); if (list !== 'ul') { flushList(); blocks.push('<ul class="md-list">'); list = 'ul'; } blocks.push('<li>' + inline(ul[1]) + '</li>'); return; }
        const ol = line.match(/^\s*\d+[.、)]\s+(.*)/);
        if (ol) { flushText(); if (list !== 'ol') { flushList(); blocks.push('<ol class="md-list">'); list = 'ol'; } blocks.push('<li>' + inline(ol[1]) + '</li>'); return; }
        const bq = line.match(/^\s*>\s?(.*)/);
        if (bq) { flushBlocks(); blocks.push('<blockquote class="md-quote">' + inline(bq[1]) + '</blockquote>'); return; }
        if (!line.trim()) { flushBlocks(); return; }
        flushList();
        textLines.push(inline(line));
      });
      flushBlocks();
      return blocks.join('');
    }).join('');
    return html.replace(/(<br>\s*)+$/, '');   // 去掉末尾多余换行
  }

  function navigationChoiceHtml(value, attribute) {
    const label = value.target === 'teacher.question.create' ? '生成题目草稿（完成后可预览）' : String(value.label || '打开操作界面');
    return `<div class="agent-navigation-choice" role="group" aria-label="确认界面操作"><p>是否继续：${U.esc(label)}？</p><div class="row"><button type="button" class="btn btn--sm btn--primary" ${attribute}="${U.esc(JSON.stringify(value))}">确认${label.startsWith('打开') ? '打开' : '继续'}</button><button type="button" class="btn btn--sm btn--outline" data-agent-cancel>取消</button></div><span class="fz-12 t-dim" data-agent-choice-status>选择后才会执行，取消将留在当前界面。</span></div>`;
  }

  function questionImageControls(fullscreen = false) {
    return `<div class="question-image-controls" role="group" aria-label="图片大小"><button type="button" class="btn btn--sm btn--outline" data-image-minus aria-label="缩小图片">−</button><label>缩放 <input type="range" min="50" max="${fullscreen ? '400' : '300'}" step="10" value="100" data-image-scale aria-label="图片缩放比例"></label><output data-image-percent>100%</output><button type="button" class="btn btn--sm btn--outline" data-image-plus aria-label="放大图片">＋</button><button type="button" class="btn btn--sm btn--outline" data-image-fit>${fullscreen ? '适应窗口' : '适应宽度'}</button>${fullscreen ? '' : '<button type="button" class="btn btn--sm btn--outline" data-image-open>查看大图</button>'}</div>`;
  }

  let questionImageSequence = 0;
  function openQuestionImage(source) {
    if (!source.complete || !source.naturalWidth) return;
    const dialog = document.createElement('dialog');
    const titleId = 'question-image-title-' + (++questionImageSequence);
    dialog.className = 'question-image-dialog';
    dialog.setAttribute('aria-labelledby', titleId);
    dialog.innerHTML = `<header><h3 id="${titleId}"></h3><button type="button" class="btn btn--sm btn--outline" data-image-close aria-label="关闭大图">关闭 ✕</button></header>${questionImageControls(true)}<p class="question-image-dialog__hint">滚轮缩放 · 按住拖动查看 · 双击恢复适应窗口 · Esc 关闭</p><div class="question-image-dialog__stage" tabindex="0" aria-label="大图查看区域，可拖动或滚动查看"><img alt="" draggable="false"></div>`;
    dialog.querySelector('h3').textContent = source.alt || '题目配图';
    const image = dialog.querySelector('img'), stage = dialog.querySelector('.question-image-dialog__stage');
    image.src = source.currentSrc || source.src;
    image.alt = source.alt;
    const slider = dialog.querySelector('[data-image-scale]'), percent = dialog.querySelector('[data-image-percent]');
    const events = new AbortController(), options = { signal: events.signal };
    const overflow = document.body.style.overflow;
    document.body.append(dialog);
    dialog.showModal();
    document.body.style.overflow = 'hidden';
    let zoom = 100, fittedWidth = 1;
    const setZoom = (value, point) => {
      const x = point?.x ?? stage.clientWidth / 2, y = point?.y ?? stage.clientHeight / 2;
      const relativeX = (stage.scrollLeft + x - image.offsetLeft) / (image.offsetWidth || 1);
      const relativeY = (stage.scrollTop + y - image.offsetTop) / (image.offsetHeight || 1);
      zoom = Math.max(50, Math.min(400, Math.round(value / 10) * 10));
      image.style.width = fittedWidth * zoom / 100 + 'px';
      slider.value = String(zoom); percent.textContent = zoom + '%';
      dialog.querySelector('[data-image-minus]').disabled = zoom <= 50;
      dialog.querySelector('[data-image-plus]').disabled = zoom >= 400;
      stage.scrollLeft = image.offsetLeft + relativeX * image.offsetWidth - x;
      stage.scrollTop = image.offsetTop + relativeY * image.offsetHeight - y;
    };
    const fit = () => {
      fittedWidth = Math.max(1, Math.min(stage.clientWidth - 32, (stage.clientHeight - 32) * source.naturalWidth / source.naturalHeight));
      setZoom(zoom);
    };
    dialog.querySelector('[data-image-close]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => dialog.close()), options);
    slider.addEventListener('input', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setZoom(Number(slider.value))), options);
    dialog.querySelector('[data-image-minus]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setZoom(zoom - 10)), options);
    dialog.querySelector('[data-image-plus]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setZoom(zoom + 10)), options);
    dialog.querySelector('[data-image-fit]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { zoom = 100; fit(); stage.scrollTo(0, 0); }), options);
    stage.addEventListener('dblclick', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { zoom = 100; fit(); stage.scrollTo(0, 0); }), options);
    stage.addEventListener('wheel', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
      event.preventDefault();
      const box = stage.getBoundingClientRect();
      setZoom(zoom + (event.deltaY < 0 ? 10 : -10), { x: event.clientX - box.left, y: event.clientY - box.top });
    }), { ...options, passive: false });
    let drag;
    stage.addEventListener('pointerdown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
      if (event.button !== 0 || event.pointerType === 'touch') return;
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: stage.scrollLeft, top: stage.scrollTop };
      stage.setPointerCapture(event.pointerId); stage.classList.add('is-dragging'); event.preventDefault();
    }), options);
    stage.addEventListener('pointermove', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
      if (drag?.id !== event.pointerId) return;
      stage.scrollLeft = drag.left + drag.x - event.clientX;
      stage.scrollTop = drag.top + drag.y - event.clientY;
    }), options);
    const stopDrag = () => { drag = null; stage.classList.remove('is-dragging'); };
    stage.addEventListener('pointerup', stopDrag, options);
    stage.addEventListener('pointercancel', stopDrag, options);
    stage.addEventListener('lostpointercapture', stopDrag, options);
    dialog.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
      const box = dialog.getBoundingClientRect();
      if (event.target === dialog && (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)) dialog.close();
    }), options);
    const observer = new ResizeObserver(fit);
    observer.observe(stage);
    dialog.addEventListener('close', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
      observer.disconnect(); events.abort(); dialog.remove(); document.body.style.overflow = overflow;
      if (source.isConnected) source.focus({ preventScroll: true });
    }), { once: true });
    fit();
    dialog.querySelector('[data-image-close]').focus();
  }

  function bindQuestionImage(figure, image) {
    const slider = figure.querySelector('[data-image-scale]'), viewport = figure.querySelector('.web-question__image-viewport');
    // 视口随可用宽度调整，但不随缩放后的图片增高，否则只会出现横向滚动。
    viewport.style.aspectRatio = image.naturalWidth + ' / ' + image.naturalHeight;
    const setScale = value => {
      const zoom = Math.max(50, Math.min(300, value));
      image.style.width = zoom + '%';
      slider.value = String(zoom); figure.querySelector('[data-image-percent]').textContent = zoom + '%';
      figure.querySelector('[data-image-minus]').disabled = zoom <= 50;
      figure.querySelector('[data-image-plus]').disabled = zoom >= 300;
    };
    slider.addEventListener('input', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setScale(Number(slider.value))));
    figure.querySelector('[data-image-minus]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setScale(Number(slider.value) - 10)));
    figure.querySelector('[data-image-plus]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => setScale(Number(slider.value) + 10)));
    figure.querySelector('[data-image-fit]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { setScale(100); viewport.scrollTo(0, 0); }));
    figure.querySelector('[data-image-open]').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => openQuestionImage(image)));
    image.addEventListener('dblclick', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => openQuestionImage(image)));
    image.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); openQuestionImage(image); }
    }));
    setScale(100);
  }

  function externalQuestionHtml(question) {
    const safeUrl = value => {
      try { const u = new URL(value); return ['http:', 'https:'].includes(u.protocol) && !u.username && !u.password ? u.href : ''; }
      catch (_) { return ''; }
    };
    const source = safeUrl(question.sourceUrl);
    if (!source || typeof question.stem !== 'string' || !question.stem.trim()) return '';
    const safeImage = value => /^\/resources\/web-question-pdfs\/[a-f0-9]{64}\/(?:page-\d+|question-\d+-\d+)\.png$/.test(value || '') ? value : safeUrl(value);
    const images = (question.images || []).map(item => ({ ...item, url: safeImage(item.url) })).filter(item => item.url);
    if ((question.requiresImage && !images.length) || images.length !== (question.images || []).length) return '';
    const md = text => mdToHtml(text || '', { escapeHtml: true });
    const text = `<div class="web-question__stem">${md(question.stem)}</div>${question.options?.length ? `<ol class="web-question__options">${question.options.map(option => `<li><b>${U.esc(option.label)}.</b><div>${md(option.text)}</div></li>`).join('')}</ol>` : ''}`;
    const pageNumber = Number.isSafeInteger(question.sourcePage) && question.sourcePage > 0 ? question.sourcePage : 0;
    const pdf = pageNumber && images.length;
    const pageSource = new URL(source);
    if (pageNumber) pageSource.hash = 'page=' + pageNumber;
    const figures = images.map(image => `<figure>${questionImageControls()}<div class="web-question__image-viewport"><img data-question-image-src="${U.esc(image.url)}" alt="${U.esc(image.alt || '题目配图')}" tabindex="0" role="button" title="双击查看大图，或按 Enter 打开" aria-label="${U.esc(image.alt || '题目配图')}，双击查看大图" draggable="false" referrerpolicy="no-referrer"></div><figcaption>${U.esc(image.alt || '题目配图')} · 双击查看大图</figcaption></figure>`).join('');
    return `<div class="web-question-wrap" data-web-question-wrap><p class="web-question-state fz-12 t-dim" role="status" ${images.length ? '' : 'hidden'}>正在核对题目配图…</p><article class="web-question${pdf ? ' web-question--pdf' : ''}" ${images.length ? 'hidden' : ''}><header><span class="badge">${pdf ? 'PDF 原题' : '网络题目'}</span><h4>${U.esc(question.title || '练习题')}</h4></header>${pdf ? '' : text}${images.length ? `<div class="web-question__figures">${figures}</div>` : ''}${pdf ? `<details class="web-question__transcript"><summary>文字版题干与选项${question.extractionMethod === 'ocr' ? '（扫描识别，以原图为准）' : ''}</summary>${text}</details>` : ''}${question.answer ? `<details class="web-question__answer"><summary>参考答案与解析</summary>${md(question.answer)}</details>` : ''}<footer>来源：<a class="md-link" href="${U.esc(pageSource.href)}" target="_blank" rel="noopener noreferrer">${U.esc(question.sourceTitle || '查看原题')}${pageNumber ? ` · 第 ${pageNumber} 页` : ''}</a></footer></article></div>`;
  }

  /* ---------- 待批准写操作卡片（P2c）：答疑页与出题页共用同一套渲染与交互 ---------- */

  /** 卡片 HTML：做什么 + 关键参数 + 影响面 + 确认/拒绝 + 状态标签 */
  function confirmCardHtml(c) {
    const status = c.status || 'pending';
    const stateText = { pending: '待批准', executed: '已执行', rejected: '已拒绝' }[status] || status;
    const canAct = status === 'pending';
    return `<div class="confirm-card is-${U.esc(status)}" data-action-id="${U.esc(c.actionId)}">
      <div class="confirm-card__head">${icon('shield')}<b>待你确认的写操作</b>
        <span class="confirm-card__state">${U.esc(stateText)}</span></div>
      <div class="confirm-card__body">
        <div class="confirm-card__what">${U.esc(c.summary || '')}</div>
        ${c.impact ? `<div class="confirm-card__impact">影响：${U.esc(c.impact)}</div>` : ''}
        <div class="confirm-card__tool">工具 <code>${U.esc(c.tool || '')}</code></div>
      </div>
      ${canAct ? `<div class="confirm-card__acts">
        <button class="btn btn--primary btn--sm" data-confirm="approve">确认执行</button>
        <button class="btn btn--outline btn--sm" data-confirm="reject">拒绝</button>
      </div>` : ''}
    </div>`;
  }

  /** 执行结果 → 卡片上那句「发生了什么」（出题写草稿 / 账号录入 / 账号删除 / 其它动作） */
  function _doneText(res) {
    const r = (res && res.result) || {};
    if (r.draft_id) return '已写入草稿（' + U.esc(r.draft_id) + '）';
    if (typeof r.created === 'number') {
      return '已创建 ' + r.created + ' 个账号' + (r.skipped ? '、跳过 ' + r.skipped + ' 个' : '');
    }
    if (typeof r.deleted === 'number') {
      return '已删除 ' + r.deleted + ' 个账号' + (r.refused ? '、被拒 ' + r.refused + ' 个' : '');
    }
    return '已执行';
  }

  /**
   * 复制一条 AI 回答的正文。
   * 取 `.bubble__body` 的 innerText —— 刻意**只复制回答本身**：
   * 不含「思考与工具调用」面板、溯源引用、待批准卡片与建议按钮，也不含自己的提问。
   * 表格在 innerText 里天然是「制表符分列 + 换行分行」，粘进 Excel / 文档仍是表格。
   * 剪贴板 API 在非安全上下文（如 http://局域网IP）不可用，退回 execCommand 兜底。
   */
  function copyUserMessage(btn) {
    const body = btn.closest('.msg')?.querySelector('.msg__user-text');
    const text = body ? body.textContent : '';
    if (!text) { Toast.warn('这条消息没有可复制的文字'); return; }
    const done = () => Toast.ok('已复制', '消息内容已复制到剪贴板');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
        if (_fallbackCopy(text)) done();
        else Toast.err('复制失败', '浏览器拒绝了剪贴板访问，可以手动选择文字复制');
      }));
    } else if (_fallbackCopy(text)) {
      done();
    } else {
      Toast.err('复制失败', '当前环境不支持自动复制，可以手动选择文字复制');
    }
  }

  function copyAnswer(btn) {
    const msg = btn.closest('.msg');
    const body = msg && msg.querySelector('.bubble__body');
    const text = (body ? body.innerText : '').replace(/\n{3,}/g, '\n\n').trim();
    if (!text) { Toast.warn('这条回答没有可复制的文本'); return; }
    const done = () => Toast.ok('已复制', '回答正文已复制到剪贴板');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
        if (_fallbackCopy(text)) done();
        else Toast.err('复制失败', '浏览器拒绝了剪贴板访问，可手动选中文本复制');
      }));
    } else if (_fallbackCopy(text)) {
      done();
    } else {
      Toast.err('复制失败', '当前环境不支持自动复制，可手动选中文本复制');
    }
  }

  /** 老浏览器 / 非 HTTPS 下的复制兜底（隐藏 textarea + execCommand）。 */
  function _fallbackCopy(text) {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;top:-1000px;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (e) {
      return false;
    }
  }

  function _setCardState(card, status, res) {
    card.classList.remove('is-pending', 'is-executed', 'is-rejected');
    card.classList.add('is-' + status);
    const st = U.$('.confirm-card__state', card);
    if (st) st.textContent = { executed: '已执行', rejected: '已拒绝' }[status] || status;
    const acts = U.$('.confirm-card__acts', card);
    if (!acts) return;
    if (status === 'executed') {
      acts.innerHTML = `<span class="confirm-card__done">${icon('shield')} ${_doneText(res)}</span>`;
    } else {
      acts.innerHTML = `<span class="confirm-card__done">已拒绝，未产生任何写入</span>`;
    }
  }

  /**
   * 点击「确认执行 / 拒绝」：只把 actionId 发给后端，参数以服务端落库的那份为准。
   * @param {HTMLElement} btn       被点的按钮
   * @param {Function}    onChange  状态变化后重新绑定按钮（各页面自己的重绑逻辑）
   * @param {object}      apiGroup  该视图的接口组（答疑端 = API.ai，管理员端 = API.adminAgent）；
   *                                不传默认走 API.ai，兼容既有调用方（如教师出题页）
   */
  function resolveConfirm(btn, onChange, apiGroup) {
    const card = btn.closest('.confirm-card');
    if (!card) return;
    const actionId = card.dataset.actionId;
    const kind = btn.dataset.confirm;                 // approve | reject
    const acts = U.$('.confirm-card__acts', card);
    const restore = () => {
      if (acts) {
        acts.innerHTML = `<button class="btn btn--primary btn--sm" data-confirm="approve">确认执行</button>
          <button class="btn btn--outline btn--sm" data-confirm="reject">拒绝</button>`;
      }
      if (onChange) onChange();
    };
    if (acts) acts.innerHTML = `<span class="fz-12 t-dim">${kind === 'approve' ? '执行中…' : '处理中…'}</span>`;
    const A = apiGroup || API.ai;
    const call = kind === 'approve' ? A.approveAction : A.rejectAction;
    call({ actionId }).then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, r => {
      _setCardState(card, kind === 'approve' ? 'executed' : 'rejected', r);
      if (kind === 'approve') {
        const rs = (r && r.result) || {};
        const hint = rs.draft_id ? ('草稿 ' + rs.draft_id + ' 已写入你的草稿箱')
          : (typeof rs.created === 'number'
            ? ('已创建 ' + rs.created + ' 个账号' + (rs.skipped ? '，跳过 ' + rs.skipped + ' 个（重名）' : ''))
            : (typeof rs.deleted === 'number'
              ? ('已删除 ' + rs.deleted + ' 个账号' + (rs.refused ? '，' + rs.refused + ' 个被拒（原因见报告）' : ''))
              : '该动作已执行'));
        Toast.ok('已确认执行', hint);
      } else {
        Toast.info('已拒绝', '没有产生任何写入');
      }
    })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, err => {
      restore();
      Toast.err(kind === 'approve' ? '确认失败' : '拒绝失败', (err && err.message) || '请稍后重试');
    }));
  }

  /** 在 root 内绑定所有确认/拒绝按钮（幂等：dataset.bound 防重复绑定） */
  function bindConfirms(root, onChange, apiGroup) {
    const scope = root || document;
    scope.querySelectorAll('[data-confirm]').forEach(b => {
      if (b.dataset.bound) return;
      b.dataset.bound = '1';
      b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => resolveConfirm(b, onChange, apiGroup)));
    });
  }

  /**
   * 创建一个答疑视图实例。
   * @param {object} config
   *   viewKey      路由键（'ai' / 'chat'），用于 Router.go 与 #view-<key>
   *   containerId  视图容器选择器（'#view-ai'）
   *   badges       顶部徽标 HTML（各端不同）
   *   placeholder  输入框 placeholder
   *   welcomeTitle / welcomeText  新对话中央欢迎标题与说明
   *   applyAction  (action) => boolean      界面动作白名单执行器（各端页面不同）
   */
  function create(config) {
    const cfg = Object.assign({
      viewKey: '',
      containerId: '',
      badges: '',
      placeholder: '输入你的问题',
      welcomeTitle: '今天帮你做些什么？',
      welcomeText: '点加号选择技能或上传文件，或直接写下你的问题。',
      applyAction: () => false,
      // 接口来源：默认走 /ai/*（学生 / 教师答疑）；管理员治理流传 { api: API.adminAgent }
      // 切到 /admin/agent/* —— 事件协议完全一致，只是端点与角色闸门不同。
      api: null,
      // 附件上传：由各端显式开启（学生端「AI 智能答疑」、教师端「智能助手」、
      // 管理端「智能助手」均为 true）。
      // 关闭的端**不渲染**上传按钮，避免出现点了没反应的占位按钮。
      // 上限与后端 services/attachments.py 保持一致。
      allowUpload: false,
      // 加号菜单中的技能。选中后随提问提交 skillId，由后端按角色加载。
      skills: [],
      customSkills: '', // student 加载课程技能；teacher/admin 提供管理入口。
      safeMarkdown: true, // 历史配置兼容字段；正文安全渲染不能由角色配置关闭。
    }, config || {});
    const A = cfg.api || API.ai;   // 本实例使用的接口组（sessions / messages / chatStream / deleteSession）

    const Chat = {
      method: 'guided', busy: false, sessionId: 'new',   // method 字段保留仅为 API 兼容
      pendingDraft: null,   // 其他视图带入的待提问草稿：只填入输入框，绝不自动发送
      pendingFiles: [],     // 待发送附件（File 对象；仅 allowUpload 端会用到）
      activeSkillId: null,  // 输入框当前选中的技能；清空标签或切换会话后复位
      _attachmentRestoreToken: 0,
      _restoringAttachments: false,
      _filePreviewUrls: new WeakMap(),
      _previewUrlSet: new Set(),
      _imagePreviewClose: null,
      _historyCloseTimer: 0,
      _historyKeydown: null,
      _sideWidth: 360,
      _ctrl: null,          // 本轮流式请求的 AbortController（「停止生成」用）
      _stopped: false,      // 用户点了停止 → 收尾时保留「已生成的部分」而不是报错
      _settled: false,      // 本轮是否已收尾（finish/fail），防止 abort 与 done 双重渲染

      render() {
        this._ctrl?.abort();
        this.busy = false;
        this._closePlusMenu();
        this._plusMenuEvents?.abort();
        this._plusMenuEl = null;
        if (this._historyKeydown) document.removeEventListener('keydown', this._historyKeydown);
        this._historyKeydown = null;
        if (this._historyCloseTimer) clearTimeout(this._historyCloseTimer);
        this._historyCloseTimer = 0;
        this._clearPreviewUrls();
        const el = U.$(cfg.containerId);
        if (!el) return;
        el.innerHTML = `
        <div class="chat-shell">
          <div class="card chat chat--empty">
            <div class="chat__method">
              <span class="spacer"></span>
              ${cfg.badges}
              <div class="chat__session-actions" role="group" aria-label="对话操作">
                <button class="btn btn--ghost btn--sm" id="toggleHistoryBtn" aria-controls="chatHistory" aria-expanded="false" title="显示历史对话" aria-label="显示历史对话">${icon('clock')} 历史对话</button>
                <button class="btn btn--primary btn--sm" id="newSessBtn">${icon('plus')} 新建对话</button>
              </div>
            </div>
            <div class="chat__workspace">
              <div class="chat__intro" id="chatIntro">
                <div class="chat__emblem" id="chatEmblem" aria-hidden="true">${assistantMark()}</div>
                <h2 class="typewriter-title" data-text="${U.esc(cfg.welcomeTitle)}">${U.esc(cfg.welcomeTitle)}</h2>
                <p>${U.esc(cfg.welcomeText)}</p>
              </div>
              <div class="chat__log" id="chatLog" hidden></div>
              <div class="chat__input">
                <div class="composer-anchor">
                  <div class="composer">
                    <div class="composer__body">
                      ${cfg.allowUpload ? '<div class="att-tray" id="attTray" hidden></div>' : ''}
                      <div class="skill-chip" id="skillChip" hidden></div>
                      <textarea id="chatInput" rows="3" aria-label="输入你的问题" placeholder="${U.esc(cfg.placeholder)}"></textarea>
                      <div class="composer__acts">
                        ${cfg.allowUpload || cfg.skills.length ? `<button class="composer__upload" id="chatAdd" type="button" title="添加技能或文件" aria-label="添加技能或文件" aria-haspopup="true" aria-controls="chatPlusMenu" aria-expanded="false">${icon('plus')}</button>` : ''}
                        <button class="composer__send" id="chatSend" type="button" aria-label="发送">${icon('arrowUp')}</button>
                      </div>
                    </div>
                  </div>
                  <div class="composer-plus-menu" id="chatPlusMenu" hidden>
                    ${cfg.skills.length ? `<input class="composer-plus-menu__search" id="chatPlusSearch" type="search" placeholder="搜索技能…" aria-label="搜索技能" autocomplete="off">` : ''}
                    <div class="composer-plus-menu__list" id="chatSkillList" role="listbox" aria-label="技能">
                      ${this._skillMenuHtml()}
                    </div>
                    ${cfg.skills.length && cfg.allowUpload ? '<div class="composer-plus-menu__rule"></div>' : ''}
                    ${['teacher', 'admin'].includes(cfg.customSkills) ? `<button class="composer-plus-menu__item" id="chatManageSkills" type="button">${icon('sparkle')}<span class="composer-plus-menu__name">管理定制技能</span><span class="composer-plus-menu__desc">${cfg.customSkills === 'teacher' ? '创建、试用和发布本课程的学生技能' : '查看课程技能并停用'}</span></button>` : ''}
                    ${cfg.allowUpload ? `<button class="composer-plus-menu__item" id="chatUpload" type="button">${icon('paperclip')}<span class="composer-plus-menu__name">上传文件</span><span class="composer-plus-menu__desc">图片、文档随本轮问题发送</span></button>` : ''}
                  </div>
                </div>
                ${cfg.allowUpload ? '<input type="file" id="chatFile" multiple hidden accept=".txt,.md,.csv,.json,.xlsx,.docx,.pdf,.jpg,.jpeg,.png,.gif,.webp,image/jpeg,image/png,image/gif,image/webp">' : ''}
              </div>
            </div>
          </div>

          <div class="chat__resize-handle" id="chatSideResizeHandle" role="separator" aria-label="拖动调整右侧面板宽度" aria-orientation="vertical" aria-valuemin="260" aria-valuemax="1920" aria-valuenow="360" aria-valuetext="360 像素" tabindex="0" hidden></div>
          <aside class="card chat__history" id="chatHistory" aria-label="历史对话" aria-hidden="true" inert hidden>
            <div class="card__head">
              <h3>${icon('clock')} 历史对话</h3>
              <span class="spacer"></span>
              <button class="btn btn--ghost btn--icon btn--sm" id="closeHistoryBtn" title="隐藏扩展栏" aria-label="隐藏扩展栏">${icon('panelRightClose')}</button>
            </div>
            <div class="card__body card__body--flush"><div class="list" id="sessBox"></div></div>
          </aside>
        </div>`;

        this._bindImageZoom(el);

        // 首次进入时只在本次登录没有记录时新开对话；同次登录重绘则恢复上次选中的会话。
        this.loadSession(this._restoreOpenSessionId());

        const sessBox = U.$('#sessBox');
        A.sessions().then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, r => {
          if (U.$('#sessBox') === sessBox) this.renderSessions(r);
        })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (U.$('#sessBox') === sessBox) sessBox.innerHTML = '<p class="chat__history-empty">历史对话加载失败，请重新进入页面。</p>';
        }));

        // 发送 / 停止（主流智能体形态：同一个按钮，生成中变成「停止」）
        const input = U.$('#chatInput');
        const submit = () => {
          if (this._isWorking()) return;    // 聊天或出题生成中按 Enter 不发送（也不会误触停止）
          const v = input.value.trim();
          if (!v) return;
          const question = v;
          input.classList.remove('is-ghost');
          input.value = '';
          input.style.height = 'auto';
          this.ask(question);
        };
        U.$('#chatSend').addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (this._isWorking()) { this.stop(); return; }
          submit();
        }));
        input.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); return; }
          if (!input.classList.contains('is-ghost')) return;
          if (e.key === 'Backspace' || e.key === 'Delete') {
            e.preventDefault();
            this._clearGhost();
            return;
          }
          if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
            e.preventDefault();
            input.classList.remove('is-ghost');
            input.value = e.key;
            input.dispatchEvent(new Event('input'));
          }
        }));
        input.addEventListener('compositionstart', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (!input.classList.contains('is-ghost')) return;
          input.classList.remove('is-ghost');
          input.value = '';
        }));
        input.addEventListener('paste', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (!input.classList.contains('is-ghost')) return;
          e.preventDefault();
          input.classList.remove('is-ghost');
          input.value = (e.clipboardData && e.clipboardData.getData('text')) || '';
          input.dispatchEvent(new Event('input'));
        }));
        if (!this._previewStateListener) {
          this._previewStateListener = () => this._setSendMode(this._isWorking());
          window.addEventListener('agent-preview-state', this._previewStateListener);
        }
        this._setSendMode(this._isWorking()); // 同时恢复智能体及出题任务的停止状态
        input.addEventListener('input', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          input.style.height = 'auto';
          const cap = U.$('.chat')?.classList.contains('chat--empty') ? 148 : 88;
          input.style.height = Math.min(input.scrollHeight, cap) + 'px';
          this._syncSendReady();
        }));

        // 附件上传（仅开启 allowUpload 的端）：选文件 → chips → 随本轮问题提交
        if (cfg.allowUpload) this._bindUpload();
        this._bindPlusMenu(el);
        U.$('#skillChip')?.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (e.target.closest('[data-skill-clear]')) this._clearSkill();
        }));
        this._paintSkill();
        this._loadCourseSkills(el);

        // 新建会话
        U.$('#newSessBtn')?.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          this.loadSession('new');
          U.$$('#sessBox [data-sid]').forEach(x => x.classList.remove('is-active'));
          Toast.info('已创建新会话');
        }));

        // 历史与生成预览共用右侧停靠栏，打开时平滑展开，不在聊天区外形成浮层
        const historyEl = U.$('#chatHistory');
        const resizeHandle = U.$('#chatSideResizeHandle');
        const toggleBtn = U.$('#toggleHistoryBtn');
        const closeBtn = U.$('#closeHistoryBtn');
        const chatShell = el.querySelector('.chat-shell') || el;
        chatShell.style.setProperty('--chat-side-width', `${this._sideWidth}px`);
        const viewportWidth = () => Math.max(320, Math.round(window.innerWidth || document.documentElement.clientWidth || 0));
        const resizeBounds = (rightEdge) => {
          const right = Number.isFinite(rightEdge) ? rightEdge : chatShell.getBoundingClientRect().right;
          return { min: 260, max: Math.max(260, Math.min(viewportWidth(), Math.round(right))) };
        };
        const applySideWidth = (width, bounds = resizeBounds()) => {
          const next = Math.max(bounds.min, Math.min(bounds.max, Math.round(width)));
          this._sideWidth = next;
          chatShell.style.setProperty('--chat-side-width', `${this._sideWidth}px`);
          const paneOpen = chatShell.classList.contains('is-history-open') || chatShell.classList.contains('is-preview-open');
          const fullScreenThreshold = Math.min(Math.round(viewportWidth() * 0.8), bounds.max);
          const fullScreen = paneOpen && next >= fullScreenThreshold;
          chatShell.classList.toggle('is-side-fullscreen', fullScreen);
          resizeHandle?.setAttribute('aria-valuemin', String(bounds.min));
          resizeHandle?.setAttribute('aria-valuemax', String(viewportWidth()));
          resizeHandle?.setAttribute('aria-valuenow', String(fullScreen ? viewportWidth() : this._sideWidth));
          resizeHandle?.setAttribute('aria-valuetext', fullScreen ? '全屏' : `${this._sideWidth} 像素`);
        };
        applySideWidth(this._sideWidth);
        chatShell.addEventListener('agent:sidepane-close', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => applySideWidth(360)));
        if (resizeHandle) {
          let resizing = false;
          let resizeFrame = 0;
          let pointerX = 0;
          let normalRightEdge = 0;
          const applyPointerResize = () => {
            resizeFrame = 0;
            if (!resizing) return;
            const rightEdge = chatShell.classList.contains('is-side-fullscreen') ? viewportWidth() : normalRightEdge;
            applySideWidth(rightEdge - pointerX, resizeBounds(rightEdge));
          };
          const moveResize = event => {
            if (!resizing) return;
            pointerX = event.clientX;
            if (!resizeFrame) resizeFrame = requestAnimationFrame(applyPointerResize);
          };
          const endResize = event => {
            if (!resizing || (event && event.pointerId !== undefined && resizeHandle.hasPointerCapture?.(event.pointerId) === false)) return;
            if (resizeFrame) {
              cancelAnimationFrame(resizeFrame);
              applyPointerResize();
            }
            resizing = false;
            chatShell.classList.remove('is-resizing');
            if (event?.pointerId !== undefined && resizeHandle.hasPointerCapture?.(event.pointerId)) {
              resizeHandle.releasePointerCapture(event.pointerId);
            }
          };
          resizeHandle.addEventListener('pointerdown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
            if (event.button !== undefined && event.button !== 0) return;
            event.preventDefault();
            resizing = true;
            pointerX = event.clientX;
            const normalBoundsElement = chatShell.classList.contains('is-side-fullscreen')
              ? (chatShell.parentElement || chatShell)
              : chatShell;
            normalRightEdge = Math.round(normalBoundsElement.getBoundingClientRect().right);
            chatShell.classList.add('is-resizing');
            resizeHandle.setPointerCapture?.(event.pointerId);
          }));
          resizeHandle.addEventListener('pointermove', moveResize);
          resizeHandle.addEventListener('pointerup', endResize);
          resizeHandle.addEventListener('pointercancel', endResize);
          resizeHandle.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
            event.preventDefault();
            const bounds = resizeBounds();
            const step = event.shiftKey ? 48 : 24;
            const next = event.key === 'Home' ? bounds.min
              : event.key === 'End' ? bounds.max
                : this._sideWidth + (event.key === 'ArrowLeft' ? step : -step);
            applySideWidth(next);
          }));
        }
        let historyOpen = false;
        const finishHistoryClose = () => {
          if (historyOpen || !historyEl) return;
          historyEl.hidden = true;
          if (!chatShell.classList.contains('is-preview-open') && resizeHandle) resizeHandle.hidden = true;
          this._historyCloseTimer = 0;
        };
        const onHistoryKeydown = event => {
          if (event.key === 'Escape' && historyOpen) {
            event.preventDefault();
            _setHistoryOpen(false);
          }
        };
        historyEl?.addEventListener('transitionend', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
          if (event.target === historyEl && event.propertyName === 'transform') finishHistoryClose();
        }));
        const _setHistoryOpen = (open) => {
          const next = !!open;
          if (!historyEl || !toggleBtn || next === historyOpen) return;
          if (next && typeof AgentUI !== 'undefined' && AgentUI.preview) AgentUI.preview.close({ immediate: true });
          historyOpen = next;
          clearTimeout(this._historyCloseTimer);
          this._historyCloseTimer = 0;
          if (next) {
            this._historyKeydown = onHistoryKeydown;
            document.addEventListener('keydown', onHistoryKeydown);
            if (resizeHandle) resizeHandle.hidden = false;
            historyEl.hidden = false;
            historyEl.inert = false;
            historyEl.setAttribute('aria-hidden', 'false');
            requestAnimationFrame(() => {
              if (!historyOpen) return;
              historyEl.classList.add('is-open');
              closeBtn?.focus({ preventScroll: true });
            });
          } else {
            document.removeEventListener('keydown', onHistoryKeydown);
            this._historyKeydown = null;
            chatShell.classList.remove('is-side-fullscreen');
            historyEl.classList.remove('is-open');
            historyEl.inert = true;
            historyEl.setAttribute('aria-hidden', 'true');
            if (historyEl.contains(document.activeElement)) toggleBtn.focus({ preventScroll: true });
            if (!chatShell.classList.contains('is-preview-open') && resizeHandle) resizeHandle.hidden = true;
            // 网格收起动画完成后再隐藏面板，避免立刻切 hidden 导致动画中断。
            this._historyCloseTimer = setTimeout(finishHistoryClose, 320);
          }
          chatShell.classList.toggle('is-history-open', next);
          if (next) applySideWidth(this._sideWidth);
          else chatShell.dispatchEvent(new Event('agent:sidepane-close'));
          toggleBtn.setAttribute('aria-expanded', next ? 'true' : 'false');
          toggleBtn.title = next ? '隐藏历史对话' : '显示历史对话';
          toggleBtn.setAttribute('aria-label', toggleBtn.title);
        };
        toggleBtn?.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => _setHistoryOpen(!historyOpen)));
        closeBtn?.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => _setHistoryOpen(false)));
        historyEl?.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
          if (event.target.closest('#sessBox [data-sid]') && !event.target.closest('[data-del]')) {
            _setHistoryOpen(false);
          }
        }));

        // 其他视图带入的草稿：填入输入框，由用户自行决定是否发送
        this._applyPendingDraft();

        // 打字机效果：欢迎区标题循环播放
        const titleEl = U.$('.typewriter-title');
        if (titleEl) startTypewriter(titleEl);

        // 粒子飞溅：鼠标悬停图标时触发（气泡 <6 个粒子）
        const emblemEl = U.$('#chatEmblem');
        if (emblemEl) {
          emblemEl.style.cursor = 'pointer';
          emblemEl.addEventListener('mouseenter', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => burstParticles(emblemEl)));
        }
      },

      /**
       * 供其他视图调用：跳到答疑页并新建会话，把问题填入输入框（不自动发送）。
       * 取代旧的「Router.go + setTimeout(ask)」模式——那会在用户最近一次会话里
       * 直接发出请求，既打断历史上下文又不符合直觉。
       */
      draft(question) {
        this.pendingDraft = question;
        Router.go(cfg.viewKey);
        // Router.go 会同步完成首次 mount（render 已消费草稿）；
        // 若视图此前已挂载（不会重跑 render），在这里补一次。
        if (U.$('#chatInput')) {
          this.loadSession('new');
          U.$$('#sessBox [data-sid]').forEach(x => x.classList.remove('is-active'));
          this._applyPendingDraft();
        }
      },

      _applyPendingDraft() {
        const t = this.pendingDraft;
        if (!t) return;
        this.pendingDraft = null;
        this.fillInput(t, true);   // 跨页带入：页面切换本身已是反馈，不再额外提示
      },

      /**
       * 把文字填进输入框：不发送、不切换会话、不清空当前对话。
       * silent=true 时不弹提示（用于跨页带入的草稿）。
       */
      fillInput(question, silent) {
        const input = U.$('#chatInput');
        if (!input || !question) return;
        input.value = question;
        input.dispatchEvent(new Event('input'));   // 触发输入框自适应高度
        input.focus();
        if (!silent) Toast.info('已填入输入框', '确认或修改后发送');
      },

      /* ---------- 附件（仅 allowUpload 的端启用；上限与后端 MAX_ATTACH_* 一致） ---------- */

      async editUserMessage(btn) {
        const _requestCurrent = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);

        const messageEl = btn.closest('.msg');
        const body = messageEl && messageEl.querySelector('.msg__user-text');
        const input = U.$('#chatInput');
        if (!messageEl || !body || !input || btn.dataset.loading) return;

        btn.dataset.loading = '1';
        const sessionId = this.sessionId;
        const restoreToken = ++this._attachmentRestoreToken;
        input.value = body.textContent || '';
        input.dispatchEvent(new Event('input'));
        input.focus();

        (this.pendingFiles || []).forEach(file => this._releasePreviewUrl(file));
        this.pendingFiles = [];
        this._renderTray();

        const attachments = Array.isArray(messageEl._chatAttachments) ? messageEl._chatAttachments : [];
        this._restoringAttachments = attachments.length > 0;
        try {
          const results = await chatRequestScope.wait(Promise.all(attachments.map(async attachment => {
            const _requestCurrent = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);

            const name = attachment.name || 'attachment';
            if (attachment.file && typeof File !== 'undefined' && attachment.file instanceof Blob) {
              const source = attachment.file;
              return { file: new File([source], name, {
                type: attachment.mimeType || source.type || 'application/octet-stream',
                lastModified: source.lastModified || Date.now(),
              }) };
            }
            if (!attachment.attachmentId || typeof A.fetchAttachment !== 'function') {
              return { missing: name };
            }
            try {
              const stored = await chatRequestScope.wait(A.fetchAttachment({ sessionId, attachmentId: attachment.attachmentId }), _requestCurrent);
              if (!stored || !stored.blob) return { missing: name };
              const fileName = name || stored.filename || 'attachment';
              return { file: new File([stored.blob], fileName, {
                type: attachment.mimeType || stored.blob.type || 'application/octet-stream',
                lastModified: Date.now(),
              }) };
            } catch (_) { if (!_requestCurrent()) return;
              return { missing: name };
            }
          })), _requestCurrent);

          if (this._attachmentRestoreToken !== restoreToken || this.sessionId !== sessionId || !messageEl.isConnected) return;
          this.pendingFiles = results.filter(result => result.file).map(result => result.file);
          this._renderTray();
          const missing = results.filter(result => result.missing).map(result => result.missing);
          if (missing.length) {
            Toast.warn('问题文字已填入，部分附件未能恢复', missing.join('、') + '：请重新选择后再发送');
          } else if (attachments.length) {
            Toast.info('问题和附件已填入输入框', '确认或修改后发送');
          } else {
            Toast.info('已填入输入框', '确认或修改后发送');
          }
        } catch (_) { if (!_requestCurrent()) return;
          if (this._attachmentRestoreToken === restoreToken && this.sessionId === sessionId && messageEl.isConnected) {
            this.pendingFiles = [];
            this._renderTray();
            Toast.warn('附件恢复失败', '请重新选择附件后再发送');
          }
        } finally { if (!_requestCurrent()) return;
          if (this._attachmentRestoreToken === restoreToken) this._restoringAttachments = false;
          delete btn.dataset.loading;
        }
      },

      _bindUpload() {
        const input = U.$('#chatFile');
        if (!input) return;
        input.addEventListener('change', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          const picked = Array.from(input.files || []);
          input.value = '';
          this._addFiles(picked);
        }));
      },

      _plusMenu() {
        return U.$(cfg.containerId)?.querySelector('#chatPlusMenu');
      },

      _plusMenuOnAssistantPage() {
        const host = U.$(cfg.containerId);
        return !!(host && host.classList.contains('is-active') && (!cfg.viewKey || Router.current === cfg.viewKey));
      },

      _plusMenuOpen() {
        const menu = this._plusMenu();
        return !!(menu && !menu.hidden);
      },

      _closePlusMenu() {
        const root = U.$(cfg.containerId);
        const menu = this._plusMenu();
        const trigger = root?.querySelector('#chatAdd');
        const search = menu?.querySelector('#chatPlusSearch');
        if (menu) {
          menu.hidden = true;
          menu.classList.remove('is-above');
          menu.style.maxHeight = '';
        }
        if (trigger) trigger.setAttribute('aria-expanded', 'false');
        if (search) search.value = '';
        this._filterPlusMenu('');
      },

      _positionPlusMenu() {
        const menu = this._plusMenu();
        const host = U.$(cfg.containerId);
        const composer = host?.querySelector('.composer');
        const chat = host?.querySelector('.chat');
        if (!menu || !composer || menu.hidden) return;
        if (!this._plusMenuOnAssistantPage()) {
          this._closePlusMenu();
          return;
        }
        const rect = composer.getBoundingClientRect();
        const box = (chat || host).getBoundingClientRect();
        const gap = 8;
        const margin = 12;
        const spaceBelow = box.bottom - rect.bottom - gap - margin;
        const spaceAbove = rect.top - box.top - gap - margin;
        const placeBelow = spaceBelow >= 160 || spaceBelow >= spaceAbove;
        menu.classList.toggle('is-above', !placeBelow);
        menu.style.maxHeight = `${Math.max(140, Math.min(280, placeBelow ? spaceBelow : spaceAbove))}px`;
      },

      _openPlusMenu() {
        const root = U.$(cfg.containerId);
        const menu = this._plusMenu();
        const trigger = root?.querySelector('#chatAdd');
        const search = menu?.querySelector('#chatPlusSearch');
        if (!menu || !trigger || !this._plusMenuOnAssistantPage()) return;
        this._loadCourseSkills(root);
        menu.hidden = false;
        trigger.setAttribute('aria-expanded', 'true');
        this._positionPlusMenu();
        this._filterPlusMenu(search ? search.value : '');
        (search || menu.querySelector('[data-skill], #chatUpload'))?.focus();
      },

      _filterPlusMenu(query) {
        const list = this._plusMenu()?.querySelector('#chatSkillList');
        if (!list) return;
        const q = String(query || '').trim().toLowerCase();
        let visible = 0;
        list.querySelectorAll('[data-skill]').forEach(btn => {
          const text = (btn.textContent || '').toLowerCase();
          const show = !q || text.includes(q);
          btn.hidden = !show;
          if (show) visible += 1;
        });
        let empty = list.querySelector('.composer-plus-menu__empty');
        if (!visible && this._availableSkills().length) {
          if (!empty) {
            empty = document.createElement('p');
            empty.className = 'composer-plus-menu__empty';
            empty.textContent = '没有匹配的技能';
            list.appendChild(empty);
          }
          empty.hidden = false;
        } else if (empty) {
          empty.hidden = true;
        }
      },

      _bindPlusMenu(root) {
        const menu = root.querySelector('#chatPlusMenu');
        const trigger = root.querySelector('#chatAdd');
        if (!menu || !trigger) return;
        this._plusMenuEvents = new AbortController();
        const signal = this._plusMenuEvents.signal;
        const search = menu.querySelector('#chatPlusSearch');
        const file = root.querySelector('#chatFile');
        trigger.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          e.stopPropagation();
          if (this._plusMenuOpen()) this._closePlusMenu();
          else this._openPlusMenu();
        }), {signal});
        menu.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          e.stopPropagation();
          if (e.target.closest('#chatManageSkills')) {
            this._closePlusMenu();
            if (this._isWorking()) return Toast.info('请先等待当前回答完成，或停止生成');
            if (typeof CourseSkillManager !== 'undefined') CourseSkillManager.open(cfg.customSkills);
            return;
          }
          if (e.target.closest('#chatUpload')) {
            this._closePlusMenu();
            file?.click();
            return;
          }
          const skillBtn = e.target.closest('[data-skill]');
          if (!skillBtn || skillBtn.hidden) return;
          this._selectSkill(skillBtn.dataset.skill);
          this._closePlusMenu();
        }), {signal});
        search?.addEventListener('input', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => this._filterPlusMenu(search.value)), {signal});
        search?.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            menu.querySelector('[data-skill]:not([hidden]), #chatUpload')?.focus();
          }
        }), {signal});
        window.addEventListener('resize', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => this._positionPlusMenu()), {signal});
        window.addEventListener('scroll', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => this._positionPlusMenu()), {capture: true, signal});
        window.addEventListener('hashchange', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (!this._plusMenuOnAssistantPage()) this._closePlusMenu();
        }), {signal});
        document.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (!this._plusMenuOpen()) return;
          if (e.target.closest('#chatPlusMenu') || e.target.closest('#chatAdd')) return;
          this._closePlusMenu();
        }), {signal});
        document.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (e.key === 'Escape' && this._plusMenuOpen()) {
            e.preventDefault(); e.stopPropagation();
            this._closePlusMenu(); trigger.focus();
          }
        }), {capture: true, signal});
        menu.addEventListener('keydown', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, e => {
          if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
          const buttons = [...menu.querySelectorAll('button:not(:disabled):not([hidden])')];
          if (!buttons.length) return;
          e.preventDefault();
          const index = buttons.indexOf(document.activeElement);
          const next = e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1
            : (index + (e.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length;
          buttons[next].focus();
        }), {signal});
      },

      _addFiles(files) {
        const MAX_N = 5, MAX_MB = 10, MAX_IMAGE_TOTAL_MB = 32;
        const allowed = /\.(txt|md|csv|json|xlsx|docx|pdf|jpe?g|png|gif|webp)$/i;
        const imageExt = /\.(jpe?g|png|gif|webp)$/i;
        for (const f of (files || [])) {
          if (this.pendingFiles.length >= MAX_N) {
            Toast.warn('最多 5 个附件', '请先移除部分附件再继续选择');
            break;
          }
          if (!allowed.test(f.name)) {
            Toast.warn('不支持的附件类型', f.name + '：支持 txt / md / csv / json / xlsx / docx / pdf / jpg / png / gif / webp');
            continue;
          }
          if (f.size > MAX_MB * 1024 * 1024) {
            Toast.warn('附件过大', f.name + ' 超过 10MB');
            continue;
          }
          if (this.pendingFiles.some(x => x.name === f.name && x.size === f.size)) continue;
          if (imageExt.test(f.name)) {
            const imageBytes = this.pendingFiles
              .filter(x => imageExt.test(x.name))
              .reduce((total, x) => total + x.size, 0);
            if (imageBytes + f.size > MAX_IMAGE_TOTAL_MB * 1024 * 1024) {
              Toast.warn('图片总大小超限', '本轮图片总大小不能超过 32MB');
              continue;
            }
          }
          this.pendingFiles.push(f);
        }
        this._renderTray();
      },

      _renderTray() {
        const tray = U.$('#attTray');
        if (!tray) return;
        const list = this.pendingFiles || [];
        if (!list.length) { tray.hidden = true; tray.innerHTML = ''; return; }
        tray.hidden = false;
        tray.innerHTML = list.map((f, i) => {
          const isImage = this._isImageFile(f.name);
          const previewUrl = isImage ? this._previewUrl(f) : '';
          if (isImage) {
            return `<span class="att-chip att-chip--image" title="双击放大查看">
              ${previewUrl ? `<img class="att-chip__thumb" src="${U.esc(previewUrl)}" alt="图片预览">` : '<span class="att-chip__image-fallback">图片</span>'}
              <b class="att-chip__del" data-att-del="${i}" title="移除图片">${icon('x')}</b></span>`;
          }
          return `<span class="att-chip">
            ${icon('file')}<span class="att-chip__name" title="${U.esc(f.name)}">${U.esc(f.name)}</span>
            <b class="att-chip__del" data-att-del="${i}" title="移除">${icon('x')}</b></span>`;
        }).join('');
        U.$$('#attTray [data-att-del]').forEach(b => b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          const [removed] = this.pendingFiles.splice(+b.dataset.attDel, 1);
          if (removed) this._releasePreviewUrl(removed);
          this._renderTray();
        })));
      },

      _bindImageZoom(root) {
        if (!root || root.dataset.agentImageZoomBound) return;
        root.dataset.agentImageZoomBound = 'true';
        root.addEventListener('dblclick', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
          const image = event.target.closest('.att-chip__thumb, .bubble__att-thumb');
          if (!image || !root.contains(image)) return;
          event.preventDefault();
          this._openImagePreview(image.currentSrc || image.src);
        }));
      },

      _openImagePreview(src) {
        if (!src) return;
        if (this._imagePreviewClose) this._imagePreviewClose();

        const modal = Modal.open({
          title: '图片预览',
          size: 'full',
          body: `<div class="att-image-preview"><img src="${U.esc(src)}" alt="图片放大预览"></div>`,
          footer: null,
        });
        const onKeydown = event => {
          if (event.key !== 'Escape') return;
          event.preventDefault();
          close();
        };
        const close = () => {
          document.removeEventListener('keydown', onKeydown);
          if (this._imagePreviewClose === close) this._imagePreviewClose = null;
          modal.close();
        };
        document.addEventListener('keydown', onKeydown);
        modal.el.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, event => {
          if (event.target === modal.el || event.target.closest('[data-close]')) close();
        }));
        this._imagePreviewClose = close;
      },

      _isImageFile(name) {
        return /\.(jpe?g|png|gif|webp)$/i.test(String(name || ''));
      },

      _previewUrl(file) {
        if (!file || !this._isImageFile(file.name) || typeof URL === 'undefined' ||
            typeof URL.createObjectURL !== 'function') return '';
        const existing = this._filePreviewUrls.get(file);
        if (existing) return existing;
        const url = this._createBlobPreviewUrl(file);
        if (!url) return '';
        this._filePreviewUrls.set(file, url);
        return url;
      },

      _createBlobPreviewUrl(blob) {
        if (!blob || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return '';
        try {
          const url = URL.createObjectURL(blob);
          this._previewUrlSet.add(url);
          return url;
        } catch (_) {
          return '';
        }
      },

      _releasePreviewUrl(file) {
        const url = file && this._filePreviewUrls.get(file);
        if (!url) return;
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
          URL.revokeObjectURL(url);
        }
        this._previewUrlSet.delete(url);
        this._filePreviewUrls.delete(file);
      },

      _clearPreviewUrls() {
        if (this._imagePreviewClose) this._imagePreviewClose();
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
          this._previewUrlSet.forEach(url => URL.revokeObjectURL(url));
        }
        this._previewUrlSet.clear();
        this._filePreviewUrls = new WeakMap();
      },

      _loadStoredImagePreviews(root, sessionId) {
        if (!root || typeof A.fetchAttachment !== 'function') return;
        root.querySelectorAll('[data-chat-attachment-preview]').forEach(async placeholder => {
          const _requestCurrent = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);

          const attachmentId = placeholder.dataset.chatAttachmentPreview;
          try {
            const stored = await chatRequestScope.wait(A.fetchAttachment({ sessionId, attachmentId }), _requestCurrent);
            if (!stored || !stored.blob) return;
            const url = this._createBlobPreviewUrl(stored.blob);
            if (!url) return;
            if (!root.contains(placeholder) || this.sessionId !== sessionId) {
              if (typeof URL !== 'undefined' && URL.revokeObjectURL) URL.revokeObjectURL(url);
              this._previewUrlSet.delete(url);
              return;
            }
            placeholder.innerHTML = `<img class="bubble__att-thumb" src="${U.esc(url)}" alt="图片预览" title="双击放大查看">`;
          } catch (_) { if (!_requestCurrent()) return;
            // Keep the attachment placeholder visible if the stored image cannot be loaded.
          }
        });
      },

      /**
       * 一条用户消息上的附件 chips。两个来源：
       * ① 实时轮 —— 发送时直接挂在消息对象上（m.attachments）；
       * ② 历史消息 —— 消息接口不返回 attachments，从随消息落库的 toolLog
       *    （{kind:'attach', files:[...]}）重建（与 suggestCardsOf 同一模式）。
       */
      attachChipsOf(m) {
        if (m && m.attachments && m.attachments.length) return m.attachments;
        const out = [];
        ((m && m.toolLog) || []).forEach(x => {
          if (x && x.kind === 'attach' && Array.isArray(x.files)) {
            x.files.forEach(f => {
              if (!f || !f.name) return;
              out.push({
                name: f.name,
                attachmentId: f.attachmentId || f.attachment_id || '',
                mimeType: f.mimeType || f.mime_type || '',
                size: Number(f.size) || 0,
              });
            });
          }
        });
        return out;
      },

      /**
       * 思考与工具调用折叠面板（模仿常见智能体 UI）。
       * entries 兼容两种格式：
       *   新：{kind:'think', text} / {kind:'tool', name, args, ok}
       *   旧：{name, args, ok}
       */
      toolsPanelHtml(entries, isOpen) {
        // meta 条目是随消息落库的内部标记（如越界判定），不是工具调用，不进面板
        entries = (entries || []).filter(e => e && e.kind !== 'meta' && e.kind !== 'ui_action' && e.kind !== 'web_question' && e.kind !== 'draft_refs' && e.kind !== 'draft_revoke' && e.kind !== 'action');
        if (!entries.length) return '';
        const hasRunning = entries.some(e => (e.kind || (e.text ? 'think' : 'tool')) !== 'think' && (e.ok === undefined || e.ok === null));
        const heading = hasRunning
          ? '<span class="tools__spinner tools__spinner--head" aria-hidden="true"></span><span>\u6b63\u5728\u5904\u7406</span>'
          : icon('bot') + ' \u601d\u8003\u4e0e\u5de5\u5177\u8c03\u7528\uff08' + entries.length + '\uff09';
        // live 标记只允许存在一个（最后一个），避免重复 id="thinkLive" 导致内容写错位置
        const liveIdx = entries.reduce((acc, e, i) => (e.live ? i : acc), -1);
        const rows = entries.map((e, i) => {
          const kind = e.kind || (e.text ? 'think' : 'tool');
          if (kind === 'think') {
            const liveId = i === liveIdx ? ' id="thinkLive"' : '';
            return `<div class="tools__think">${icon('bulb')}<span${liveId}>${U.esc(e.text || '')}</span></div>`;
          }
          const running = e.ok === undefined || e.ok === null;
          const waiting = !running && !!(e.pending || e.needsChoice);           // 写操作被闸门拦下 = 待批准
          const dot = waiting ? 'is-pend' : (e.ok ? 'is-ok' : 'is-bad');
          const indicator = running
            ? '<span class="tools__spinner" aria-hidden="true"></span>'
            : `<span class="tools__dot ${dot}" aria-hidden="true"></span>`;
          const stateText = running ? '运行中…' : (waiting ? (e.needsChoice ? '待选择' : '待批准') : (e.ok ? '完成' : '失败'));
          const args = JSON.stringify(e.args || {});
          const short = args.length > 150 ? args.slice(0, 150) + '…' : args;
          return `<div class="tools__item">
            ${indicator}
            <b>${U.esc(e.name || '工具')}</b>
            <span class="tools__state">${stateText}</span>
            <code class="tools__args" title="${U.esc(args)}">${U.esc(short)}</code>
          </div>`;
        }).join('');
        return `<div class="tools ${isOpen ? 'is-open' : ''}">
          <button type="button" class="tools__head" aria-live="polite">${heading}<span class="caret" style="width:14px;height:14px">${icon('chevronDown')}</span></button>
          <div class="tools__body">${rows}</div>
        </div>`;
      },

      /** 当前登录用户头像（与顶栏 user-chip 同一数据源：Auth.currentUser） */
      _meAvatar() {
        const u = (window.Auth && Auth.currentUser) ? Auth.currentUser() : null;
        return {
          userId: u?.userId || '',
          html: window.Auth && typeof Auth.avatarHtml === 'function' ? Auth.avatarHtml(u) : '我',
          color: (u && u.avatarColor) || ''
        };
      },

      tpl(m) {
        const now = m.time || new Date().toTimeString().slice(0, 5);
        const confirms = this.confirmCardsOf(m);                          // 待批准 / 已处理的写操作
        // 本轮未生成完毕（流式中 / 用户点了停止）不提前给出跳转入口，避免正文还在写就能换页。
        const navReady = m.complete !== false;
        const suggests = navReady ? this.suggestCardsOf(m) : [];
        const uiPlans = navReady ? this.uiCardsOf(m) : [];
        const choices = this.choiceCardsOf(m);
        if (m.role === 'me') {
          const me = this._meAvatar();
          const atts = this.attachChipsOf(m);
          return `<div class="msg msg--me"><div class="msg__av" data-user-avatar="${U.esc(me.userId)}"${me.color ? ` style="background:${U.esc(me.color)}"` : ''}>${me.html}</div>
            <div class="msg__wrap"><div class="bubble"><span class="msg__user-text">${U.esc(m.content)}</span>${atts.length ? `
              <span class="bubble__atts">${atts.map(a => {
                if (this._isImageFile(a.name)) {
                  return a.previewUrl
                    ? `<span class="bubble__att-image"><img class="bubble__att-thumb" src="${U.esc(a.previewUrl)}" alt="图片预览" title="双击放大查看"></span>`
                    : a.attachmentId
                      ? `<span class="bubble__att-image" data-chat-attachment-preview="${U.esc(a.attachmentId)}"><span class="att-chip att-chip--history-image">${icon('file')}<span class="att-chip__name">图片附件</span></span></span>`
                      : `<span class="att-chip att-chip--history-image">${icon('file')}<span class="att-chip__name">图片附件</span></span>`;
                }
                return `<span class="att-chip">${icon('file')}<span class="att-chip__name">${U.esc(a.name || '')}</span></span>`;
              }).join('')}</span>` : ''}</div>
            <div class="msg__meta"><span>${now}</span><span class="msg__acts">
              <button data-user-copy="1" title="复制消息" aria-label="复制消息">${icon('copy')}</button>
              <button data-user-edit="1" title="重新编辑" aria-label="重新编辑">${icon('pencil')}</button>
            </span></div></div></div>`;
        }
        const mName = { lecture: '讲授法', guided: '引导式', case: '案例式', heuristic: '启发式', fun: '趣味式' }[m.method] || '';
        const cites = (m.citations || []);
        const toolLogJson = U.esc(JSON.stringify(m.toolLog || []));
        return `<div class="msg msg--ai" data-tool-log="${toolLogJson}" data-msg-id="${U.esc(m.messageId || '')}"><div class="msg__av msg__av--mark">${assistantMark()}</div>
          <div class="msg__wrap">
            <div class="bubble">${this.toolsPanelHtml(m.toolLog, false)}<div class="bubble__body">${mdToHtml(m.content)}</div>
              ${cites.length ? `
              <div class="cite">
                <button class="cite__head">${icon('shield')} 原文溯源（${cites.length} 处）<span class="caret" style="width:14px;height:14px">${icon('chevronDown')}</span></button>
                <div class="cite__body">
                  ${cites.map(c => `<div class="cite-item">
                    <div class="cite-item__src">${icon('quote')} ${U.esc(c.source)}</div>
                    <blockquote>${U.esc(c.quote)}</blockquote>
                    <div class="cite-item__meta">定位：${U.esc(c.locator)} · 知识点：${U.esc(c.kp)}</div>
                  </div>`).join('')}
                </div>
              </div>` : ''}
              ${this.webQuestionsOf(m).map(externalQuestionHtml).join('')}
              ${confirms.length ? `<div class="msg__confirms">${confirms.map(c => confirmCardHtml(c)).join('')}</div>` : ''}
              ${uiPlans.map(plan => (this._confirmedUiPlans?.has(plan.id) && typeof AgentUI !== 'undefined' && AgentUI.preview && AgentUI.preview.slotHtml)
                ? AgentUI.preview.slotHtml(plan)
                : (plan.target === 'teacher.question.create'
                  ? `<div class="msg__preview-slot" data-preview-job="${U.esc(plan.id)}">${navigationChoiceHtml(plan, 'data-agent-ui')}</div>`
                  : navigationChoiceHtml(plan, 'data-agent-ui'))).join('')}
              ${choices.length ? choices.map(group => `<div class="agent-choices">
                <p class="agent-choices__prompt">${U.esc(group.prompt)}</p>
                <div class="agent-choices__list">${group.options.map(option => `<button type="button" class="agent-choice" data-agent-choice="${U.esc(option.message)}">${U.esc(option.label)}</button>`).join('')}</div>
              </div>`).join('') : ''}
              ${suggests.length ? `
              <div class="msg__agent-acts">
                ${suggests.map(a => navigationChoiceHtml(a, 'data-agent-action')).join('')}
              </div>` : ''}
            </div>
            <div class="msg__meta">
              ${mName ? `<span class="badge badge--outline">${mName}</span>` : ''}
              <span>${now}</span>
              <span class="spacer"></span>
              <span class="msg__acts">
                <button data-fb="up" title="有帮助" aria-label="有帮助">${icon('thumbUp')}</button>
                <button data-fb="down" title="没帮助" aria-label="没帮助">${icon('thumbDown')}</button>
                <button data-copy="1" title="复制回答" aria-label="复制回答">${icon('copy')}</button>
                ${(m.toolLog || []).some(e => e.kind === 'draft_revoke') ? '<span class="fz-12 t-dim">关联草稿已撤销</span>' : ''}
                ${m.canRevokeDrafts && A.revokeDrafts ? `<button data-revoke-drafts="${U.esc(m.messageId)}" title="仅撤销本回答关联的未发布草稿">撤销草稿</button>` : ''}
                <button data-regen="1" title="追加生成新回答，保留历史与已执行动作" aria-label="重新生成">${icon('refresh')}</button>
              </span>
            </div>
          </div></div>`;
      },

      /**
       * 一条 AI 消息里要渲染的「待批准写操作」卡片。
       * 两个来源：① 历史消息 —— 动作随 tool_log 落库（状态是最新的）；
       *          ② 本轮实时 —— action 事件透出的 kind=confirm。
       * 按 actionId 去重后输出。
       */
      confirmCardsOf(m) {
        const out = [];
        const seen = {};
        const push = (c) => {
          if (!c || !c.actionId || seen[c.actionId]) return;
          seen[c.actionId] = 1;
          out.push(c);
        };
        (m.toolLog || []).forEach(x => {
          if (x && x.kind === 'action') {
            push({ actionId: x.action_id, tool: x.tool, summary: x.summary, impact: x.impact, status: x.status });
          }
        });
        (m.actions || []).forEach(a => {
          if (a && a.kind === 'confirm') {
            push({ actionId: a.actionId, tool: a.tool, summary: a.summary, impact: a.impact, status: a.status });
          }
        });
        return out;
      },

      /**
       * 只读建议按钮（`suggest_action` 的结果）。两个来源，按「kind + 目标」去重后输出：
       * ① 历史消息 —— 后端 `/ai/sessions/{id}/messages` **不返回 actions**，所以从 `toolLog` 里
       *    该工具的调用参数重建（与 confirmCardsOf 同一思路：落库的工具日志就是权威来源）；
       *    被拒的调用（ok=false，如 view 不在白名单）不重建，避免渲染出点不动的按钮。
       * ② 本轮实时 —— `action` 事件透出的非 confirm 项。
       */
      suggestCardsOf(m) {
        const out = [];
        const seen = {};
        const push = (a) => {
          if (!a || !a.label || (a.kind !== 'navigate' && a.kind !== 'practice')) return;
          const key = a.kind === 'navigate' ? 'nav:' + a.view : 'prac:' + a.kpId;
          if (seen[key]) return;
          seen[key] = 1;
          out.push(a);
        };
        (m.toolLog || []).forEach(x => {
          if (!x || x.kind !== 'tool' || x.name !== 'suggest_action' || x.ok === false) return;
          const args = x.args || {};
          if (args.kind === 'navigate') {
            push({ kind: 'navigate', label: args.label, view: args.view });
          } else if (args.kind === 'practice') {
            push({ kind: 'practice', label: args.label, kpId: args.kp_id, kpName: args.kp_name || '', mode: args.mode });
          }
        });
        (m.actions || []).forEach(a => {
          if (!a || a.kind === 'confirm') return;
          push({ kind: a.kind, label: a.label, view: a.view, kpId: a.kpId, kpName: a.kpName, mode: a.mode });
        });
        return out;
      },

      uiCardsOf(m) {
        const plans = new Map();
        ((m && m.toolLog) || []).forEach(entry => {
          if (entry && entry.kind === 'ui_action' && entry.plan && entry.plan.id) {
            plans.set(entry.plan.id, { ...entry.plan, sessionId: this.sessionId });
          }
        });
        return Array.from(plans.values());
      },

      webQuestionsOf(m) {
        const questions = new Map();
        (m.toolLog || []).forEach(entry => {
          if (entry?.kind === 'web_question' && entry.question?.id) questions.set(entry.question.id, entry.question);
        });
        return Array.from(questions.values()).slice(0, 3);
      },

      bindQuestionImages() {
        U.$$('[data-web-question-wrap]', U.$('#chatLog')).forEach(wrapper => {
          if (wrapper.dataset.checked) return;
          wrapper.dataset.checked = '1';
          const images = Array.from(wrapper.querySelectorAll('[data-question-image-src]'));
          if (!images.length) return;
          let timer;
          const timeout = new Promise((_, reject) => { timer = setTimeout(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => reject(new Error('image timeout'))), 12000); });
          const loaded = Promise.all(images.map(img => new Promise((resolve, reject) => {
            img.onload = () => img.naturalWidth > 0 ? resolve() : reject(new Error('empty image'));
            img.onerror = () => reject(new Error('image unavailable'));
            img.src = img.dataset.questionImageSrc;
            if (img.complete && img.naturalWidth > 0) resolve();
          })));
          Promise.race([loaded, timeout]).then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            wrapper.querySelector('.web-question').hidden = false;
            wrapper.querySelector('.web-question-state').hidden = true;
            images.forEach(image => bindQuestionImage(image.closest('figure'), image));
          })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            wrapper.querySelector('.web-question')?.remove();
            wrapper.querySelector('.web-question-state').textContent = '已跳过无法完整显示配图的题目。';
          })).finally(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { clearTimeout(timer); }));
        });
      },

      choiceCardsOf(m) {
        const out = [];
        ((m && m.toolLog) || []).forEach(entry => {
          if (!entry || entry.kind !== 'tool' || entry.name !== 'offer_choices' || entry.ok === false) return;
          const args = entry.args || {};
          const options = (Array.isArray(args.options) ? args.options : []).map(item => ({
            label: String((item && item.label) || '').trim(),
            message: String((item && (item.message || item.label)) || '').trim(),
          })).filter(item => item.label && item.message);
          if (args.prompt && options.length >= 2) out.push({ prompt: String(args.prompt), options });
        });
        return out;
      },

      async applyUiPlan(plan, auto = false, fromView = cfg.viewKey, confirmed = false, confirmationGuard = () => true) {
        const routeCurrent = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);
        const historyRevision = this._historyRevision;
        const _requestCurrent = () => routeCurrent() && historyRevision === this._historyRevision;

        if (auto || !confirmed || !confirmationGuard()) return false;
        if (typeof AgentUI === 'undefined') return false;
        const origin = this._openSessionStorageInfo();
        const sourceSession = this.sessionId;
        const navigationRevision = this._uiNavigationRevision || 0;
        const files = [];
        for (const attachment of plan.attachments || []) {
          try {
            const result = await chatRequestScope.wait(A.fetchAttachment({ sessionId: plan.sessionId || this.sessionId, attachmentId: attachment.attachmentId }), _requestCurrent);
            files.push(new File([result.blob], attachment.name, { type: attachment.mimeType || result.blob.type }));
          } catch (_) { if (!_requestCurrent()) return;
            Toast.warn('附件无法读取，请重新上传后准备界面');
            return false;
          }
        }
        const current = this._openSessionStorageInfo();
        if (!confirmationGuard() || sourceSession !== this.sessionId || navigationRevision !== (this._uiNavigationRevision || 0) || (origin && (!current || origin.key !== current.key || origin.loginId !== current.loginId))) return false;
        this._confirmedUiPlans ||= new Set();
        this._confirmedUiPlans.add(plan.id);
        return AgentUI.apply(plan, { confirmed: true, fromView, files, confirmationGuard });
      },

      bindCites() {
        this.bindQuestionImages();
        const confirmationSession = this.sessionId;
        const confirmationOrigin = this._openSessionStorageInfo();
        const stillCurrent = () => {
          const current = this._openSessionStorageInfo();
          return !this._isWorking() && Router.current === cfg.viewKey && this.sessionId === confirmationSession
            && (!confirmationOrigin || (current && current.key === confirmationOrigin.key && current.loginId === confirmationOrigin.loginId));
        };
        U.$$('[data-agent-cancel]', U.$('#chatLog')).forEach(button => {
          if (button.dataset.bound) return;
          button.dataset.bound = '1';
          button.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            const card = button.closest('.agent-navigation-choice');
            if (card) card.dataset.cancelled = '1';
            card?.querySelectorAll('button').forEach(item => { item.disabled = true; });
            if (card) card.querySelector('[data-agent-choice-status]').textContent = '已取消，未执行界面操作。';
          }));
        });
        U.$$('[data-agent-ui]', U.$('#chatLog')).forEach(button => {
          if (button.dataset.bound) return;
          button.dataset.bound = '1';
          button.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, async () => {
            const _requestCurrent = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);

            if (!stillCurrent()) return Toast.info('当前对话或账号已变化，请在当前界面重新确认。');
            let plan;
            try { plan = JSON.parse(button.dataset.agentUi); } catch (_) { if (!_requestCurrent()) return;  return; }
            const card = button.closest('.agent-navigation-choice');
            button.disabled = true;
            try { await chatRequestScope.wait(this.applyUiPlan(plan, false, cfg.viewKey, true, () => card?.dataset.cancelled !== '1'), _requestCurrent); }
            finally { if (!_requestCurrent()) return;  button.disabled = card?.dataset.cancelled === '1'; }
          }));
        });
        U.$$('[data-agent-choice]', U.$('#chatLog')).forEach(button => {
          if (button.dataset.bound) return;
          button.dataset.bound = '1';
          button.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            const text = (button.dataset.agentChoice || '').trim();
            if (!text || this.busy) {
              if (this.busy) Toast.info('正在生成中', '请等待当前回答完成');
              return;
            }
            const group = button.closest('.agent-choices');
            if (group) {
              group.querySelectorAll('.agent-choice').forEach(el => {
                el.disabled = true;
                el.classList.toggle('is-picked', el === button);
              });
            }
            this.ask(text);
          }));
        });
        if (typeof AgentUI !== 'undefined' && AgentUI.preview) {
          U.$$('[data-preview-job]', U.$('#chatLog')).forEach(slot => {
            const job = AgentUI.preview.jobs[slot.getAttribute('data-preview-job')];
            if (job) AgentUI.preview.bindSlot(slot, job);
          });
        }
        U.$$('.cite__head', U.$('#chatLog')).forEach(h => {
          if (h.dataset.bound) return;
          h.dataset.bound = '1';
          h.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => h.closest('.cite').classList.toggle('is-open')));
        });
        // 思考/工具折叠面板（历史消息与最终消息）
        U.$$('.tools__head', U.$('#chatLog')).forEach(h => {
          if (h.dataset.bound) return;
          h.dataset.bound = '1';
          h.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => h.closest('.tools').classList.toggle('is-open')));
        });
        U.$$('[data-fb]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            // 2026-10-15：纯前端点赞状态（不写后端）；互斥：同消息内 up/down 二选一
            const wrap = b.closest('.msg__acts');
            const isUp = b.dataset.fb === 'up';
            const otherSel = isUp ? '[data-fb="down"]' : '[data-fb="up"]';
            const other = wrap && wrap.querySelector(otherSel);
            const wasOn = b.classList.contains('is-on');
            if (wasOn) {
              // 取消点赞/点踩：仅清状态，不打后端、不弹反馈 Toast、内部矩形填充同步回归默认（2026-10-15 用户反馈）
              b.classList.remove('is-on');
              return;
            }
            b.classList.add('is-on');
            if (other) other.classList.remove('is-on');
            // 仍打后端（占位 TODO 端点 + 字段对齐 messageId/feedback）
            const msgEl = b.closest('.msg');
            const mid = msgEl && (msgEl.dataset.msgId || '');
            try {
              API.ai.feedback({ messageId: mid, feedback: isUp ? 1 : -1 });
            } catch (_) { /* 旧占位端点失败不打扰用户 */ }
            // 2026-10-15 调整：反馈 Toast 改为只在「没帮助」时弹出，帮助性反馈不打扰用户
            if (!isUp) {
              Toast.ok('反馈已提交', '将用于 AI 知识库迭代优化');
            }
          }));
        });
        // Regeneration appends another exchange; existing answers and side effects remain.
        U.$$('[data-regen]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            if (this.busy) { Toast.info('正在生成中', '请等待当前回答完成'); return; }
            const aiMsg = b.closest('.msg');
            let userMsg = aiMsg?.previousElementSibling;
            while (userMsg && !userMsg.classList.contains('msg--me')) userMsg = userMsg.previousElementSibling;
            const question = userMsg?.querySelector('.msg__user-text')?.textContent.trim();
            if (!question) { Toast.warn('无法重新生成', '没有找到原问题文本'); return; }
            this.ask(question);
          }));
        });
        U.$$('[data-revoke-drafts]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, async () => {
            const current = chatRequestScope.capture(typeof Router !== 'undefined' ? Router.current : null);
            if (this.busy || !confirm('撤销该回答关联的未发布草稿？已发布题目和历史回答会保留。')) return;
            b.disabled = true;
            try {
              const result = await chatRequestScope.wait(A.revokeDrafts({ messageId: b.dataset.revokeDrafts }), current);
              Toast.ok('草稿已撤销', `本次移除 ${result.revoked.length} 道未发布草稿`);
              this.loadSession(this.sessionId);
            } catch (err) { if (current()) { b.disabled = false; Toast.warn(err.message || '撤销失败，未确认已撤销'); } }
          }));
        });
        // 复制回答（此前是死按钮：渲染了图标但没有任何事件与剪贴板调用）
        U.$$('[data-copy]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => copyAnswer(b)));
        });
        U.$$('[data-user-copy]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => copyUserMessage(b)));
        });
        U.$$('[data-user-edit]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => this.editUserMessage(b)));
        });
        // AI 建议的界面动作（工具 suggest_action 的结果）：白名单校验后才执行
        U.$$('[data-agent-action]', U.$('#chatLog')).forEach(b => {
          if (b.dataset.bound) return;
          b.dataset.bound = '1';
          b.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            if (!stillCurrent()) return Toast.info('当前对话或账号已变化，请在当前界面重新确认。');
            let act = null;
            try { act = JSON.parse(b.dataset.agentAction || 'null'); } catch (e) { act = null; }
            if (!cfg.applyAction(act)) {
              Toast.warn('这个建议暂时无法直接打开', '请从左侧导航手动进入');
            }
          }));
        });
        // 待批准写操作（P2c）：确认 / 拒绝 —— 直接调后端接口，参数以服务端落库的为准。
        // apiGroup 用本实例的接口组：学生/教师走 /agent/actions/*，管理员走 /admin/agent/actions/*。
        bindConfirms(U.$('#chatLog'), () => this.bindCites(), A);
      },

      // 防外部注入：清除 chatLog 内任何不在白名单内的可疑 SVG / 文本水印
      scrubLog(log) {
        if (!log) return;
        const badText = /作曲|编曲|WJCTION|小咪|网易云|netease|cloud-?music/i;
        log.querySelectorAll('img, svg').forEach(el => {
          if (!el.closest('.msg, .callout, .typing')) el.remove();
        });
        log.querySelectorAll('*').forEach(el => {
          if (!el.className && el.childElementCount === 0 && badText.test(el.textContent || '')) el.remove();
        });
      },

      _clearGhost() {
        const input = U.$(cfg.containerId)?.querySelector('#chatInput');
        if (!input || !input.classList.contains('is-ghost')) return;
        input.classList.remove('is-ghost');
        input.value = '';
        input.style.height = 'auto';
        input.dispatchEvent(new Event('input'));
      },

      _loadStarterSuggestion() {
        if (!cfg.starterSuggestion || !API.student || !API.student.starterSuggestion) return;
        const input = U.$(cfg.containerId)?.querySelector('#chatInput');
        if (!input || this.sessionId !== 'new' || this.activeSkillId) return;
        if (input.value && !input.classList.contains('is-ghost')) return;
        const courseId = API.config.activeCourseId;
        const revision = this._starterRequest = (this._starterRequest || 0) + 1;
        API.student.starterSuggestion().then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, data => {
          if (this._starterRequest !== revision || !input.isConnected) return;
          if (this.sessionId !== 'new' || this.activeSkillId || API.config.activeCourseId !== courseId) return;
          if (input.value && !input.classList.contains('is-ghost')) return;
          const text = String((data && data.text) || '').trim();
          if (!text) { this._clearGhost(); return; }
          input.value = text;
          input.classList.add('is-ghost');
          input.dispatchEvent(new Event('input'));
        })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {}));
      },

      scroll() {
        const log = U.$('#chatLog');
        if (log) log.scrollTop = log.scrollHeight;
      },

      _setEmptyState(empty) {
        const root = U.$(cfg.containerId);
        if (!root) return;
        root.querySelector('.chat')?.classList.toggle('chat--empty', empty);
        const intro = root.querySelector('#chatIntro');
        const recommend = root.querySelector('#chatRecommend');
        const log = root.querySelector('#chatLog');
        if (intro) intro.hidden = !empty;
        if (recommend) recommend.hidden = !empty;
        if (log) log.hidden = empty;
        const input = root.querySelector('#chatInput');
        if (input) {
          input.rows = empty ? 3 : 1;
          input.style.height = 'auto';
          if (!empty && input.value) {
            input.style.height = Math.min(input.scrollHeight, 88) + 'px';
          }
        }
      },

      _availableSkills() {
        const custom = this._courseSkillCourse === API.config.activeCourseId ? this._courseSkills || [] : [];
        return [...cfg.skills, ...custom];
      },

      _skillMenuHtml() {
        return this._availableSkills().map((skill, index) => `<button class="composer-plus-menu__item" type="button" role="option" data-skill="${U.esc(skill.id)}" data-tone="${(index % 5) + 1}">${icon(skill.icon || 'sparkle')}<span class="composer-plus-menu__name">${U.esc(skill.label)}</span><span class="composer-plus-menu__desc">${U.esc(skill.desc || skill.hint || '')}</span></button>`).join('');
      },

      _loadCourseSkills(root) {
        if (cfg.customSkills !== 'student' || !root || !API.config.activeCourseId) return;
        const courseId = API.config.activeCourseId;
        const revision = this._courseSkillRequest = (this._courseSkillRequest || 0) + 1;
        API.skills.list(courseId).then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, result => {
          if (this._courseSkillRequest !== revision || API.config.activeCourseId !== courseId || U.$(cfg.containerId) !== root) return;
          this._courseSkillCourse = courseId;
          this._courseSkills = (result.list || []).map(skill => ({ ...skill, icon: 'sparkle' }));
          const list = root.querySelector('#chatSkillList');
          if (list) list.innerHTML = this._skillMenuHtml();
          if (!this._isWorking() && !this._activeSkill()) this.activeSkillId = null;
          this._paintSkill();
          this._filterPlusMenu(this._plusMenu()?.querySelector('#chatPlusSearch')?.value || '');
          this._positionPlusMenu();
        })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (this._courseSkillRequest !== revision || API.config.activeCourseId !== courseId || U.$(cfg.containerId) !== root) return;
          this._courseSkillCourse = courseId;
          this._courseSkills = [];
          const list = root.querySelector('#chatSkillList');
          if (list) list.innerHTML = this._skillMenuHtml() + '<p class="composer-plus-menu__empty">课程定制技能加载失败，重开菜单可重试。</p>';
          if (!this._isWorking() && !this._activeSkill()) this.activeSkillId = null;
          this._paintSkill();
        }));
      },

      _activeSkill() {
        return this._availableSkills().find(s => s.id === this.activeSkillId) || null;
      },

      _selectSkill(id) {
        const skill = this._availableSkills().find(s => s.id === id);
        if (!skill) return;
        this._clearGhost();
        this.activeSkillId = skill.id;
        this._paintSkill();
        U.$('#chatInput')?.focus();
      },

      _clearSkill() {
        this.activeSkillId = null;
        this._paintSkill();
        U.$('#chatInput')?.focus();
      },

      _paintSkill() {
        const skill = this._activeSkill();
        const chip = U.$('#skillChip');
        const input = U.$('#chatInput');
        if (chip) {
          if (!skill) {
            chip.hidden = true;
            chip.innerHTML = '';
          } else {
            chip.hidden = false;
            chip.innerHTML = `<span class="skill-chip__body">${icon(skill.icon)}<span>${U.esc(skill.label)}</span><button type="button" class="skill-chip__x" data-skill-clear title="清除技能" aria-label="清除技能">${icon('x')}</button></span>`;
          }
        }
        if (input) input.placeholder = (skill && skill.hint) || cfg.placeholder;
        if (!skill && this.sessionId === 'new') this._loadStarterSuggestion();
        U.$$('#chatPlusMenu [data-skill]').forEach(btn => {
          btn.classList.toggle('is-active', btn.dataset.skill === (skill && skill.id));
        });
      },

      loadSession(sid) {
        const historyRevision = this._historyRevision = (this._historyRevision || 0) + 1;
        if (this.busy) {
          Toast.info('请先停止当前回答，再切换会话');
          return;
        }
        this._closePlusMenu();
        this._uiNavigationRevision = (this._uiNavigationRevision || 0) + 1;
        this.sessionId = sid || 'new';
        this._attachmentRestoreToken += 1;
        this._restoringAttachments = false;
        this._rememberOpenSessionId();
        // 切换/新建会话时清空待发附件（附件属于当前这次提问，不跨会话携带）
        this._clearPreviewUrls();
        this.pendingFiles = [];
        this._renderTray();
        this._clearGhost();
        this.activeSkillId = null;
        this._paintSkill();
        const log = U.$('#chatLog');
        if (!log) return;
        this._setEmptyState(this.sessionId === 'new');
        U.$$('#sessBox [data-sid]').forEach(item => item.classList.toggle('is-active', item.dataset.sid === this.sessionId));

        // 新对话使用独立欢迎区，发送前不在消息列表里插入欢迎气泡。
        if (!sid || sid === 'new') {
          log.innerHTML = '';
          return;
        }

        log.innerHTML = `<div class="msg msg--ai"><div class="msg__av msg__av--mark">${assistantMark()}</div><div class="msg__wrap"><div class="bubble"><span class="typing"><i></i><i></i><i></i></span> <span class="fz-12 t-dim">加载会话中…</span></div></div></div>`;
        const requestedSessionId = this.sessionId;
        A.messages({ sessionId: sid }).then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, list => {
          if (historyRevision !== this._historyRevision || this.sessionId !== requestedSessionId || U.$('#chatLog') !== log) return;
          if (!list || list.length === 0) {
            log.innerHTML = `<div class="msg msg--ai"><div class="msg__av msg__av--mark">${assistantMark()}</div><div class="msg__wrap"><div class="bubble t-dim">该会话暂无消息，可能已被清理</div></div></div>`;
          } else {
            log.innerHTML = list.map(m => this.tpl(m)).join('');
            Array.from(log.children).forEach((messageEl, index) => {
              const message = list[index];
              if (message && message.role === 'me') {
                messageEl._chatAttachments = this.attachChipsOf(message);
              }
            });
          }
          this.scrubLog(log);
          this.bindCites();
          this._loadStoredImagePreviews(log, requestedSessionId);
          this.scroll();
        })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
          if (historyRevision !== this._historyRevision || this.sessionId !== requestedSessionId || U.$('#chatLog') !== log) return;
          log.innerHTML = `<div class="msg msg--ai"><div class="msg__av msg__av--mark">${assistantMark()}</div><div class="msg__wrap"><div class="bubble t-dim">加载会话失败，请重试</div></div></div>`;
        }));
      },

      _openSessionStorageInfo() {
        const authSession = window.Auth && typeof window.Auth.getSession === 'function'
          ? window.Auth.getSession()
          : null;
        const user = authSession && authSession.user;
        const userId = user && (user.userId || user.id || user.username);
        const loginStartedAt = authSession && authSession.loginStartedAt;
        if (!userId || loginStartedAt == null) return null;

        // 师生会话受课程上下文约束，管理员治理助手使用独立的平台级空间。
        const courseId = cfg.viewKey === 'assistant'
          ? 'platform'
          : ((API.config && API.config.activeCourseId) || 'no-course');
        const key = `course-agent:open-chat:${encodeURIComponent(cfg.viewKey)}:${encodeURIComponent(String(userId))}:${encodeURIComponent(String(courseId))}`;
        return { key, loginId: String(loginStartedAt) };
      },

      _restoreOpenSessionId() {
        const info = this._openSessionStorageInfo();
        if (!info) return 'new';
        try {
          const saved = JSON.parse(window.localStorage.getItem(info.key) || 'null');
          if (saved && saved.loginId === info.loginId && typeof saved.sessionId === 'string') {
            return saved.sessionId || 'new';
          }
          window.localStorage.setItem(info.key, JSON.stringify({ loginId: info.loginId, sessionId: 'new' }));
        } catch (_) {}
        return 'new';
      },

      _rememberOpenSessionId() {
        const info = this._openSessionStorageInfo();
        if (!info) return;
        try {
          window.localStorage.setItem(info.key, JSON.stringify({
            loginId: info.loginId,
            sessionId: this.sessionId || 'new',
          }));
        } catch (_) {}
      },

      startNewSession() {
        this._uiNavigationRevision = (this._uiNavigationRevision || 0) + 1;
        this.sessionId = 'new';
        this._rememberOpenSessionId();
      },

      ask(question) {
        if (Router.current !== cfg.viewKey) Router.go(cfg.viewKey);
        const log = U.$('#chatLog');
        if (this._restoringAttachments) {
          Toast.info('正在恢复附件', '请稍等片刻再发送');
          return;
        }
        if (!log || this.busy) return;
        this._setEmptyState(false);
        // 附件随本轮提交：先快照再清空待发区（发送中的文件列表不随后续选择变化）
        const files = (this.pendingFiles || []).slice();
        this.pendingFiles = [];
        this._renderTray();
        this.busy = true;
        this._acc = ''; this._final = ''; this._cites = []; this._actions = [];
        this._tools = [];          // 思考/工具条目（{kind:'think'|'tool', ...}）
        this._uiPlans = [];
        this._toolsOpen = false;   // 流式期间面板折叠，可点击展开
        // 「停止生成」：本轮一个可中止的信号 + 收尾标记；按钮切成停止态
        this._stopped = false;
        this._settled = false;
        this._ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        this._setSendMode(true);

        log.insertAdjacentHTML('beforeend', this.tpl({
          role: 'me', content: question,
          attachments: files.map(f => ({
            name: f.name,
            previewUrl: this._isImageFile(f.name) ? this._previewUrl(f) : '',
          })),
        }));
        const liveUserMessage = log.lastElementChild;
        if (liveUserMessage) {
          liveUserMessage._chatAttachments = files.map(file => ({
            name: file.name,
            mimeType: file.type || '',
            size: file.size || 0,
            file,
          }));
        }
        // 流式 AI 气泡：可折叠思考/工具面板 + 实时正文
        this.bindCites();
        log.insertAdjacentHTML('beforeend',
          `<div class="msg msg--ai" id="streamMsg"><div class="msg__av msg__av--mark">${assistantMark()}</div><div class="msg__wrap">
            <div class="bubble"><span id="streamPanel"></span><span id="streamText"></span><span class="typing" id="streamCursor"><i></i><i></i><i></i></span></div></div></div>`);
        this.scroll();

        const $id = (id) => U.$('#' + id);
        const setText = (html) => { const t = $id('streamText'); if (t) t.innerHTML = html; };
        const renderPanel = () => {
          const p = $id('streamPanel');
          if (!p) return;
          p.innerHTML = this.toolsPanelHtml(this._tools, this._toolsOpen);
          const head = p.querySelector('.tools__head');
          if (head) head.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            this._toolsOpen = !this._toolsOpen;
            p.querySelector('.tools').classList.toggle('is-open', this._toolsOpen);
          }));
        };
        const appendDelta = (delta) => {
          // Markdown 增量：按累积全文重渲染（约数百字，开销可忽略），保证半截语法也能正常显示
          this._acc += delta;
          setText(mdToHtml(this._acc));
          this.scroll();
        };
        // 编排轮的过渡文本 → 收进折叠面板的"思考"区（模仿智能体行为）
        const flushAccToThink = () => {
          const text = this._acc.trim();
          if (text) {
            this._tools.push({ kind: 'think', text });
            const i = this._acc.lastIndexOf(text);
            this._acc = i >= 0 ? this._acc.slice(0, i) + this._acc.slice(i + text.length) : '';
            setText(mdToHtml(this._acc));
          }
        };

        const finish = (payload) => {
          // 仅回放本轮用户已确认打开的入口（plan.auto）；建议按钮必须等点击。
          // 所有界面计划只呈现确认/取消；旧 auto=true 也不自动执行或启动生成。
          const sm = $id('streamMsg');
          if (sm) sm.remove();
          const cites = (payload.citations || []).map(c => ({
            source: c.source || c.source_id || c.section || '课程资料',
            locator: c.locator || c.section || '',
            quote: c.quote || c.snippet || '',
            kp: c.kp || c.section || ''
          }));
          log.insertAdjacentHTML('beforeend', this.tpl({
            role: 'ai', content: this._final || '',
            citations: cites, outOfScope: payload.outOfScope,
            toolLog: this._tools,
            actions: this._actions || [],
            complete: !payload.stopped,
          }));
          this._acc = ''; this._final = ''; this._tools = []; this._actions = [];
          this.bindCites();
          this.scrubLog(log);
          this.scroll();
          this.busy = false;
          this._settled = true;
          this._ctrl = null;
          this._setSendMode(false);
          this.refreshSessions();
          this.loadSession(this.sessionId);
          this._uiPlans = [];
        };
        const fail = (msg) => {
          const sm = $id('streamMsg');
          if (sm) sm.remove();
          this._acc = ''; this._final = ''; this._tools = []; this._actions = [];
          log.insertAdjacentHTML('beforeend', this.tpl({
            role: 'ai',
            content: `<p>${U.esc(msg || '回答生成失败，请稍后重试')}</p>`, citations: [], outOfScope: false,
          }));
          this.bindCites();
          this.scroll();
          this.busy = false;
          this._settled = true;
          this._ctrl = null;
          this._setSendMode(false);
        };

        // 停止时的收尾：保留「已经生成的部分」，不报错、不提示失败（与主流智能体一致）
        const finishStopped = () => {
          this._stopped = false;
          this._final = this._acc || '';
          const sm = $id('streamMsg');
          if (sm) sm.remove();
          if ((this._final || '').trim() || (this._tools || []).length) {
            this._settled = true;
            finish({ citations: this._cites || [], outOfScope: false, stopped: true });
          } else {
            // 一个字都没生成：不留空气泡，直接回到空闲态
            this._acc = ''; this._final = ''; this._tools = []; this._actions = [];
            this.busy = false;
            this._settled = true;
            this._ctrl = null;
            this._setSendMode(false);
            this.scroll();
          }
        };

        const historyRevision = this._historyRevision;
        const isTurnCurrent = () => historyRevision === this._historyRevision;
        A.chatStream(
          { question, sessionId: this.sessionId, files: files, skillId: this.activeSkillId || undefined },
          {
            onMeta: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              if (d.sessionId && d.sessionId !== this.sessionId) {
                this.sessionId = d.sessionId;
                this._rememberOpenSessionId();
              }
            }),
            onToolStart: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              const c = $id('streamCursor'); if (c) c.remove();
              // 新工具轮开始：结束所有未完成的 think 条目（防止跨轮拼接与重复 id）
              this._tools.forEach(e => { if (e.live) e.live = false; });
              flushAccToThink();
              this._tools.push({ kind: 'tool', name: d.name, args: d.args, ok: null });  // null=运行中
              renderPanel();
              this.scroll();
            }),
            onToolEnd: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              const entry = [...this._tools].reverse().find(x => x.kind === 'tool' && x.name === d.name && x.ok === null);
              if (entry) {
                entry.ok = d.ok === true;
                entry.pending = !!d.preview?.pending;
                entry.needsChoice = !!d.preview?.needsChoice;
              }
              if (d.name === 'prepare_web_question' && d.preview?.ok && d.preview.question) {
                this._tools.push({ kind: 'web_question', question: d.preview.question });
              }
              if (d.name === 'prepare_ui_action' && d.preview && d.preview.ok && d.preview.ui_action) {
                const plan = d.preview.ui_action;
                this._uiPlans.push(plan);
                this._tools.push({ kind: 'ui_action', plan });
              }
              renderPanel();
            }),
            onContent: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              const c = $id('streamCursor'); if (c) c.remove();
              // content 事件 data 为 JSON（{delta}）；兼容潜在的裸文本/解析降级形态
              const delta = typeof d === 'string' ? d : (d && (d.delta != null ? d.delta : d.raw)) || '';
              appendDelta(delta);
            }),
            onThink: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              // 模型内部推理实时流入折叠面板（轻量更新，不整面板重渲染）
              const delta = typeof d === 'string' ? d : (d && (d.delta != null ? d.delta : d.raw)) || '';
              if (!delta) return;
              let entry = this._tools[this._tools.length - 1];
              if (!entry || entry.kind !== 'think' || !entry.live) {
                this._tools.push({ kind: 'think', text: '', live: true });
                renderPanel();
                entry = this._tools[this._tools.length - 1];
              }
              entry.text += delta;
              const span = document.getElementById('thinkLive');
              if (span) span.textContent = entry.text;
              const now = Date.now();
              if (now - (this._lastScroll || 0) > 300) { this._lastScroll = now; this.scroll(); }
            }),
            onCitations: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;  this._cites = (d && d.items) || []; }),
            onAction: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;  this._actions = (d && d.actions) || []; }),
            onLog: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { if (!isTurnCurrent()) return; }),
            onDraft: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { if (!isTurnCurrent()) return; }),
            onError: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => isTurnCurrent() && (fail(d && d.message))),
            onDone: chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (d) => { if (!isTurnCurrent()) return;
              if (this._settled) return;      // 已被「停止」收尾过就不再重复渲染
              this._final = this._acc || '';
              finish({ citations: this._cites || [], outOfScope: !!(d && d.outOfScope) });
            }),
          },
          // 「停止生成」：AbortSignal 交给 fetch，点停止时立即中止并走 finishStopped()
          { signal: this._ctrl ? this._ctrl.signal : undefined }
        ).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (e) => {
          if (!isTurnCurrent()) return;
          if (this._stopped && !this._settled) { finishStopped(); return; }
          if (!this._settled) fail(e && e.message);
        }));
      },

      /**
       * 发送按钮的两种形态（主流智能体形态）：空闲 = 发送，生成中 = 停止。
       * 三端共用（学生 / 教师 / 管理员答疑页都是这一个模块）。
       */
      _syncSendReady() {
        const btn = U.$('#chatSend');
        const input = U.$('#chatInput');
        if (!btn || !input || this._isWorking()) return;
        btn.classList.toggle('is-ready', !!input.value.trim());
      },

      _isWorking() {
        const preview = typeof AgentUI !== 'undefined' && AgentUI.preview;
        return !!(this.busy || (preview && preview.hasActiveGeneration && preview.hasActiveGeneration()));
      },

      _setSendMode(busy) {
        busy = !!(busy || this._isWorking());
        const add = U.$('#chatAdd');
        if (add) add.disabled = !!busy;
        if (busy) this._closePlusMenu();
        const btn = U.$('#chatSend');
        if (!btn) return;
        btn.innerHTML = icon(busy ? 'square' : 'arrowUp');
        btn.title = busy ? '停止生成' : '发送';
        btn.setAttribute('aria-label', btn.title);
        btn.classList.toggle('is-stopping', !!busy);
        if (busy) btn.classList.remove('is-ready');
        else this._syncSendReady();
        const newSession = U.$('#newSessBtn');
        if (newSession) newSession.disabled = !!busy;
      },

      /**
       * 停止当前的聊天回答和教师出题任务：请求服务端取消，再关闭对应的前端 SSE。
       * 出题流由 AgentPreview 单独收尾，已保存的题目草稿继续保留。
       */
      stop() {
        const preview = typeof AgentUI !== 'undefined' && AgentUI.preview;
        const previewBusy = !!(preview && preview.hasActiveGeneration && preview.hasActiveGeneration());
        if (!this.busy && !previewBusy) return;
        if (this.busy) {
          this._stopped = true;
          const sid = this.sessionId;
          if (sid && sid !== 'new' && A.stopChat) {
            // 先请服务端收尾（失败也不阻塞 UI；吞掉 rejection，避免未捕获异常）
            Promise.resolve().then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => A.stopChat({ sessionId: sid }))).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {}));
          }
        }
        if (previewBusy && preview.stopActiveGeneration) preview.stopActiveGeneration();
        if (this.busy && this._ctrl && this._ctrl.abort) {
          try { this._ctrl.abort(); } catch (e) { /* 已结束则忽略 */ }
        }
      },

      /**
       * 渲染右侧历史会话列表（含悬停删除按钮，两次点击确认删除）
       * @param {object} r  A.sessions 的返回 {total, list}
       * @param {boolean} autoSelect  是否自动选中并加载第一个会话（仅首挂载）
       */
      renderSessions(r) {
        const box = U.$('#sessBox');
        if (!box) return;
        const list = (r && r.list) || [];
        box.innerHTML = list.length ? list.map(s => `
          <div class="list__item list__item--clickable ${s.sessionId === this.sessionId ? 'is-active' : ''}" data-sid="${U.esc(s.sessionId)}">
            <div class="list__main"><b class="clamp-2">${U.esc(s.title)}</b>
              <p>${s.time} · ${s.rounds} 轮 · ${U.esc(s.kp)}</p></div>
            <button class="sess-del" data-del="${U.esc(s.sessionId)}" title="删除会话">${icon('trash')}</button>
        </div>`).join('') : '<p class="chat__history-empty">暂无历史对话<br>开始对话后会保存在这里</p>';
        // 打开会话
        U.$$('#sessBox [data-sid]').forEach(item => {
          item.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
            const sid = item.dataset.sid;
            this.loadSession(sid);
          }));
        });
        // 删除（两次点击确认，避免误删）
        U.$$('#sessBox [data-del]').forEach(btn => {
          btn.addEventListener('click', chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, (e) => {
            e.stopPropagation();
            const sid = btn.dataset.del;
            if (!btn.dataset.armed) {
              btn.dataset.armed = '1';
              btn.classList.add('is-arm');
              btn.title = '再次点击确认删除';
              setTimeout(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => { btn.dataset.armed = ''; btn.classList.remove('is-arm'); btn.title = '删除会话'; }), 3000);
              return;
            }
            A.deleteSession({ sessionId: sid }).then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, () => {
              Toast.ok('会话已删除');
              if (sid === this.sessionId) {
                this.loadSession('new');
              }
              A.sessions().then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, r2 => this.renderSessions(r2)));
            })).catch(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, err => Toast.err('删除失败', err && err.message)));
          }));
        });
      },

      refreshSessions() {
        A.sessions().then(chatRequestScope.guard(typeof Router !== 'undefined' ? Router.current : null, r => this.renderSessions(r)));
      }
    };

    return Chat;
  }

  return {
    create: create,
    mdToHtml: mdToHtml,
    // 待批准写操作卡片：出题页（teacher/views/question.js）等其它页面复用同一套渲染与交互
    confirmCardHtml: confirmCardHtml,
    bindConfirms: bindConfirms,
  };
})();
