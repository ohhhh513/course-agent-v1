'use strict';

  /* ================================================================
     视图 7 · 预警与提醒

     2026-09-24：由「开发中」占位页改为真实页面，数据全部来自已实现的接口：
       GET  /student/alerts            我的预警（含 stats / openStats）
       PUT  /student/alerts/{id}/read  标记已读
       GET  /student/messages          教师私信 / 系统通知
       PUT  /student/messages/{id}/read

     预警口径（backend/app/services/alert_detector.py）：
       按知识点统计「每道题最近一次作答」的正确率（同题去重）；
       <50% 红 / 50%~60% 黄 / ≥60% 达标（达标即自动解除并删除记录）；
       且该知识点至少作答过 2 道不同题才参与判定，避免证据不足误报。
     ================================================================ */
  const Alerts = {
    level: 'all',
    _renderToken: 0,
    _isCurrent: () => true,
    _msgs: [],

    render() {
      const el = U.$('#view-alerts');
      if (!el) return;
      if (!API.config.activeCourseId) {
        if (window.renderStudentNoCourse) window.renderStudentNoCourse(el);
        return;
      }
      const token = ++this._renderToken;
      this._isCurrent = () => token === this._renderToken && !!API.config.activeCourseId;

      el.innerHTML = `
      <div class="grid g-4" style="margin-bottom:16px" id="alStats">${U.skeleton(90)}</div>

      <div class="grid g-21 al-cols">
        <div class="card al-col">
          <div class="card__head">
            <h3>${icon('bell')} 我的预警</h3>
            <span class="spacer"></span>
            <div class="seg" id="alSeg">
              <button data-l="all" class="is-active">全部</button>
              <button data-l="red">红</button>
              <button data-l="yellow">黄</button>
            </div>
            <button class="btn btn--sm" id="alRefresh" type="button">${icon('refresh')} 刷新</button>
          </div>
          <div class="card__body al-scroll" id="alBody">${U.skeleton(220)}</div>
        </div>

        <div class="card al-col">
          <div class="card__head">
            <h3>${icon('message')} 提醒与通知</h3>
            <span class="spacer"></span>
            <span class="badge badge--outline" id="alMsgBadge">—</span>
          </div>
          <div class="card__body card__body--flush al-scroll" id="alMsgList">${U.skeleton(70)}</div>
        </div>
      </div>`;

      U.$$('#alSeg button', el).forEach(b => b.addEventListener('click', RequestScope.guard(Router.current, () => {
        U.$$('#alSeg button', el).forEach(x => x.classList.toggle('is-active', x === b));
        this.level = b.dataset.l || 'all';
        this.loadAlerts();
      })));
      U.$('#alRefresh', el).addEventListener('click', RequestScope.guard(Router.current, () => this.load()));

      this.load();
    },

    load() {
      this.loadAlerts();
      this.loadMessages();
    },

    /** 顶部 4 张统计卡：口径 = 接口返回的 stats / openStats */
    _paintStats(stats, openStats) {
      const box = U.$('#alStats');
      if (!box) return;
      const s = stats || {}, os = openStats || {};
      const cards = [
        { k: '红色预警', v: s.red || 0, u: '条', c: 'var(--danger)', hint: '正确率 < 50%' },
        { k: '黄色预警', v: s.yellow || 0, u: '条', c: 'var(--warn)', hint: '正确率 50%~60%' },
        { k: '待处理', v: (os.red || 0) + (os.yellow || 0), u: '条', c: 'var(--brand-500)', hint: '红 + 黄中尚未处理的' },
        { k: '已忽略', v: s.green || 0, u: '条', c: 'var(--text-3)', hint: '教师判定无需处理' },
      ];
      box.innerHTML = cards.map(c => `
        <div class="stat" style="--_c:${c.c}">
          <div class="stat__label">${c.k}</div>
          <div class="stat__value"><span data-cnt="${c.v}">0</span><small>${c.u}</small></div>
          <div class="stat__hint">${c.hint}</div>
        </div>`).join('');
      U.$$('[data-cnt]', box).forEach(x => U.countUp(x, +x.dataset.cnt, 0));
    },

    loadAlerts() {
      const latestRead = RequestScope.begin('alerts-list');
      const body = U.$('#alBody');
      if (!body) return;
      const isCurrent = this._isCurrent;
      body.innerHTML = `<div class="fz-12 t-dim" style="padding:16px">加载中…</div>`;
      API.student.alerts({ level: this.level }).then(RequestScope.guard(Router.current, r => {
        if (!latestRead()) return;
        if (!isCurrent()) return;
        const list = (r && r.list) || [];
        this._paintStats(r && r.stats, r && r.openStats);
        body.innerHTML = list.length
          ? `<div class="stack" style="gap:12px">${list.map(a => this._card(a)).join('')}</div>`
          : R.empty('当前没有预警', this.level === 'all'
            ? '当你在某个知识点上的作答正确率低于 60%（且至少作答过 2 道不同题）时，这里会出现提醒'
            : '换「全部」看看 —— 当前级别下暂时没有预警', 'checkCircle');
        this._bindCards(body);
      })).catch(RequestScope.guard(Router.current, err => {
        if (!latestRead()) return;
        if (!isCurrent()) return;
        body.innerHTML = `<div class="empty">${icon('alert')}<b>预警加载失败</b><p>${U.esc((err && err.message) || '')}</p></div>`;
      }));
    },

    _card(a) {
      const lv = a.level || 'red';
      const ignored = a.status === 'ignored';
      const cardCls = ignored ? 'alert-card--ignored' : (U.alertCard[lv] || 'alert-card--red');
      const statusText = {
        open: '待处理', read: '已读', reviewed: '教师已复核', ignored: '教师已忽略', closed: '已解除',
      }[a.status] || a.status || '';
      const sugs = (a.suggestions || []).filter(s => s && s.text);
      const sug = sugs[0] || null;
      const actionType = (sug && sug.type) || 'practice';
      const actionKp = (sug && sug.kpId) || a.kpId || '';
      const actionName = (sug && sug.kpName) || a.kp || '';
      const actionLabel = actionType === 'explain' ? '去问助手' : (actionType === 'resource' ? '去看材料' : '去练习');
      return `
      <div class="alert-card ${cardCls}" data-alert="${U.esc(a.alertId)}">
        <div class="alert-card__head">
          <div class="alert-card__ico">${icon(lv === 'red' && !ignored ? 'alert' : ignored ? 'checkCircle' : 'info')}</div>
          <div class="alert-card__body">
            <div class="row">
              <span class="badge ${ignored ? 'badge--ignored' : (U.alertBadge[lv] || 'badge--danger')}">${ignored ? '已忽略' : (U.alertName[lv] || lv)}</span>
              ${a.kp ? `<span class="badge badge--outline">${U.esc(a.kp)}</span>` : ''}
              <span class="spacer"></span>
              <span class="fz-11 t-dim">${U.esc(a.createdAt || '')}</span>
            </div>
            <h4>${U.esc(a.title || '学习预警')}</h4>
            <p>${U.esc(a.desc || '')}</p>
            ${sugs.map(s => `<div class="callout callout--brand" style="margin:8px 0 0;padding:8px 10px">${icon('bulb')}<div>建议：<b>${U.esc(s.text)}</b></div></div>`).join('')}
          </div>
        </div>
        <div class="alert-card__foot">
          <span class="badge ${a.status === 'open' ? 'badge--danger' : 'badge--outline'}">${U.esc(statusText)}</span>
          ${a.trigger ? `<span class="fz-11 t-dim" title="${U.esc(a.trigger)}" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${U.esc(a.trigger)}</span>` : ''}
          <span class="spacer"></span>
          ${actionKp ? `<button class="btn btn--sm btn--primary" data-alert-action="${U.esc(actionType)}" data-practice-kp="${U.esc(actionKp)}" data-practice-name="${U.esc(actionName)}" data-ask="${sug ? U.esc(sug.text) : ''}">${actionLabel}</button>` : ''}
          ${a.status === 'open' ? `<button class="btn btn--sm btn--outline" data-read="${U.esc(a.alertId)}">标记已读</button>` : ''}
        </div>
      </div>`;
    },

    _bindCards(root) {
      U.$$('[data-read]', root).forEach(b => b.addEventListener('click', RequestScope.guard(Router.current, () => {
        b.disabled = true;
        API.student.readAlert({ alertId: b.dataset.read }).then(RequestScope.guard(Router.current, () => {
          Toast.ok('已标记为已读');
          this.loadAlerts();
          if (window.refreshAlertBadge) window.refreshAlertBadge();
        })).catch(RequestScope.guard(Router.current, err => {
          b.disabled = false;
          Toast.err('标记失败', (err && err.message) || '');
        }));
      })));
      // 建议按钮跟着这条建议走：讲解去助手，材料去资源，其余去练习。
      U.$$('[data-alert-action]', root).forEach(b => b.addEventListener('click', RequestScope.guard(Router.current, () => {
        const kind = b.dataset.alertAction || 'practice';
        const kpName = b.dataset.practiceName || '';
        if (kind === 'explain' && typeof Chat !== 'undefined' && Chat.draft) {
          Chat.draft(b.dataset.ask || (kpName ? `请帮我讲清「${kpName}」` : ''));
          return;
        }
        if (kind === 'resource' && typeof ResourceView !== 'undefined') {
          ResourceView._pendingKp = kpName;
          Router.go('resource');
          return;
        }
        if (typeof Practice !== 'undefined') {
          Practice._pendingTarget = { kpId: b.dataset.practiceKp, kpName: kpName };
        }
        Router.go('practice');
      })));
    },

    loadMessages() {
      const box = U.$('#alMsgList');
      if (!box) return;
      const isCurrent = this._isCurrent;
      API.student.messages().then(RequestScope.guard(Router.current, r => {
        if (!isCurrent()) return;
        const list = (r && r.list) || [];
        this._msgs = list;
        const unread = list.filter(m => !m.read).length;
        const badge = U.$('#alMsgBadge');
        if (badge) badge.textContent = unread ? `${unread} 条未读` : `${list.length} 条`;
        box.innerHTML = list.length ? list.map((m, i) => `
          <div class="list__item list__item--clickable ${m.read ? 'is-read' : ''}" data-msg="${i}">
            <span class="list__lead">${icon(m.from === '系统' ? 'info' : 'user')}</span>
            <div class="list__main">
              <b>${U.esc(m.title || '通知')} ${m.read ? '' : '<span class="badge badge--danger">未读</span>'}</b>
              <p class="clamp-2">${U.esc(m.content || '')}</p>
              <p class="fz-11 t-dim">${U.esc(m.fromName || m.from || '系统')} · ${U.esc(m.time || '')}</p>
            </div>
          </div>`).join('') : R.empty('暂无提醒', '教师私信与系统通知会出现在这里', 'message');
        U.$$('[data-msg]', box).forEach(el => el.addEventListener('click', RequestScope.guard(Router.current, () => {
          const m = this._msgs[+el.dataset.msg];
          if (!m) return;
          Modal.open({
            title: U.esc(m.title || '通知'),
            body: `<div class="stack" style="gap:10px">
              <div class="fz-12 t-dim">${U.esc(m.fromName || m.from || '系统')} · ${U.esc(m.time || '')}</div>
              <div style="white-space:pre-wrap;line-height:1.8">${U.esc(m.content || '')}</div>
            </div>`,
            footer: '<button class="btn" data-close>关闭</button>',
          });
          if (!m.read) {
            API.student.readMessage({ msgId: m.msgId }).then(RequestScope.guard(Router.current, () => {
              m.read = true;
              this.loadMessages();
              if (window.refreshMsgBadge) window.refreshMsgBadge();
            })).catch(RequestScope.guard(Router.current, () => {}));
          }
        })));
      })).catch(RequestScope.guard(Router.current, () => {
        if (!isCurrent()) return;
        box.innerHTML = R.empty('提醒加载失败', '', 'alert');
      }));
    },
  };

  // 注册路由：注册 'alerts' 后，侧栏「预警与提醒」与驾驶舱待办「去处理」都能进真实页面
  // （未注册时 Router.go 会静默失败，表现为点击无反应）。
  Router.register('alerts', {
    title: '预警与提醒',
    mount: () => Alerts.render(),
    update: () => Alerts.render(),
    reset: () => { Alerts.level = 'all'; Alerts._msgs = []; },
  });
