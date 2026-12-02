'use strict';

/* 平台运行总览：只展示空转账号、空课、近期无作答、红色预警人数和体检问题。 */
const AdminOverview = {
  data: null,

  load() {
    const box = U.$('#overviewBody');
    if (!box) return;
    box.innerHTML = '<p class="t-dim">正在汇总平台运行情况…</p>';
    API.admin.overview().then(data => {
      if (Router.current !== 'overview') return;
      this.data = data || {};
      this.render();
    }).catch(err => {
      if (U.$('#overviewBody')) {
        U.$('#overviewBody').innerHTML = `<div class="callout callout--warn">${U.esc(err.message || '总览加载失败')}</div>`;
      }
    });
  },

  render() {
    const data = this.data || {};
    const days = data.idleDays || 14;
    const runtime = data.runtime;
    const runtimeHtml = runtime ? `<div class="callout ${runtime.ready ? '' : 'callout--warn'}">服务：${U.esc(runtime.status)} · 数据库 ${runtime.database.ready ? '就绪' : '未就绪'} · 学情调度 ${runtime.scheduler.running ? '运行中' : '未运行'} · 智能体 ${U.esc(runtime.agent.actual)} / ${U.esc(runtime.agent.mode)}${runtime.agent.fallback ? '（SDK 回退）' : ''}${runtime.dependencies.ok ? '' : ' · 依赖需修复'}</div>` : ''; 
    const cards = [
      this.card('未加入课程的学生', data.unboundStudents, '人', item => `${item.name} · ${item.username}`, () => this.openUsers('student', data.unboundStudents, '未加入任何课程的学生')),
      this.card('还没带课的教师', data.unboundTeachers, '人', item => `${item.name} · ${item.username}`, () => this.openUsers('teacher', data.unboundTeachers, '还没有授课课程的教师')),
      this.card('没有已发布题目的课', data.coursesWithoutQuestions, '门', item => item.name, () => this.openCourses(data.coursesWithoutQuestions, '没有已发布题目的课程')),
      this.card('没有学习资源的课', data.coursesWithoutResources, '门', item => item.name, () => this.openCourses(data.coursesWithoutResources, '没有学习资源的课程')),
      this.card(`近 ${days} 天没有作答的课`, data.idleCourses, '门', item => `${item.name} · ${item.studentCount} 名学生${item.lastAnswerAt ? ' · 最近 ' + item.lastAnswerAt : ' · 还没有作答'}`, () => this.openCourses(data.idleCourses, `近 ${days} 天没有作答的课程`)),
      this.card('未处理红色预警', data.redAlerts, '条', item => `${item.name} · ${item.count} 人`, () => this.openCourses(data.redAlerts, '有未处理红色预警的课程')),
    ];
    const issues = (data.issues || []).map(issue =>
      `<div class="callout callout--warn"><div><b>${U.esc(issue.name)}</b><div class="fz-12 t-dim">${U.esc(issue.detail || '')}</div></div></div>`
    ).join('') || '<p class="t-dim">知识库索引和数据体检没有报出需要处理的问题。</p>';
    U.$('#overviewBody').innerHTML = `
      ${runtimeHtml}
      <div class="overview-grid">${cards.join('')}</div>
      <div class="card" style="margin-top:16px">
        <div class="card__head"><h3>索引与数据体检</h3></div>
        <div class="card__body stack" style="gap:10px">${issues}</div>
      </div>`;
    U.$$('[data-overview]', U.$('#overviewBody')).forEach(button => {
      button.addEventListener('click', () => {
        const action = this._actions[button.dataset.overview];
        if (action) action();
      });
    });
  },

  card(title, bucket, unit, line, action) {
    const total = (bucket && bucket.total) || 0;
    const items = (bucket && bucket.items) || [];
    const id = this._remember(action);
    const body = total
      ? items.map(item => `<li>${U.esc(line(item))}</li>`).join('')
      : '<li class="t-dim">没有需要处理的对象</li>';
    const more = total > items.length ? `<p class="fz-12 t-dim">还有 ${total - items.length} ${unit}，点进去查看全部</p>` : '';
    return `
      <button class="overview-card" type="button" data-overview="${id}" ${total ? '' : 'disabled'}>
        <span class="overview-card__num">${total}<small>${unit}</small></span>
        <b>${U.esc(title)}</b>
        <ul>${body}</ul>
        ${more}
      </button>`;
  },

  _actions: {},
  _seq: 0,
  _remember(action) {
    const id = String(++this._seq);
    this._actions[id] = action;
    return id;
  },

  openUsers(role, bucket, label) {
    const ids = (bucket && bucket.ids) || ((bucket && bucket.items) || []).map(item => item.userId);
    AdminUsers.focus = { role, ids, label };
    const roleSelect = U.$('#fRole');
    if (roleSelect) roleSelect.value = role;
    const key = U.$('#fKey');
    if (key) key.value = '';
    Router.go('users');
  },

  openCourses(bucket, label) {
    const ids = (bucket && bucket.ids) || ((bucket && bucket.items) || []).map(item => item.courseId);
    AdminCourses.focus = { ids, label };
    const key = U.$('#fCourse');
    if (key) key.value = '';
    Router.go('courses');
  },
};

Router.register('overview', {
  title: '运行总览',
  mount: () => AdminOverview.load(),
  update: () => AdminOverview.load(),
});
