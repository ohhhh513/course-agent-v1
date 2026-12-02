/* ==========================================================================
   课程智能体系统 · 统一接口层
   --------------------------------------------------------------------------
   1. 所有页面只通过 API.xxx() 取数，不直接访问 MOCK，便于后端联调时零改页面。
   2. API.config.mode = 'mock' 走本地模拟数据；改为 'http' 即请求真实后端。
   3. 每个方法上方注释即为接口契约，与 docs/接口文档.md 一一对应。
   ========================================================================== */
window.API = (function () {

  const config = {
    mode: 'http',                 // 'mock' | 'http'
    baseURL: '/api/v1',
    token: 'Bearer <JWT>',
    activeCourseId: '', // 当前课程上下文；空=未选课（不发 X-Course-Id，后端取用户第一门课或报错）
    latency: [120, 380]           // mock 模拟网络延迟区间(ms)
  };

  /* 从 localStorage 恢复 token 与当前课程（页面刷新后保持） */
  try {
    const s = JSON.parse(localStorage.getItem('ca_session') || 'null');
    if (s && s.token) {
      config.token = s.token.startsWith('Bearer ') ? s.token : ('Bearer ' + s.token);
    }
    if (s && s.activeCourseId) config.activeCourseId = s.activeCourseId;
  } catch (e) {}

  /**
   * 切换当前课程上下文（多课程）。
   * 只更新请求头来源并持久化；调用方负责在切换后刷新当前视图数据。
   */
  function setActiveCourse(courseId) {
    const next = courseId || '';
    if (next !== config.activeCourseId && window.RequestScope) RequestScope.courseChanged();
    config.activeCourseId = next;
    try {
      const s = JSON.parse(localStorage.getItem('ca_session') || 'null') || {};
      s.activeCourseId = config.activeCourseId;
      localStorage.setItem('ca_session', JSON.stringify(s));
    } catch (e) {}
  }

  /* ---------- 底层请求 ---------- */
  function authenticatedFetch(url, options) {
    const sentToken = config.token;
    const sessionToken = () => {
      try { return (JSON.parse(localStorage.getItem('ca_session') || 'null') || {}).token || ''; }
      catch (_) { return ''; }
    };
    const sentSession = sessionToken();
    return fetch(url, options).then(response => {
      // A late 401 from a previous login must not sign out the new account.
      if (response.status === 401 && config.token === sentToken && sessionToken() === sentSession) {
        if (window.Auth && typeof window.Auth.expireSession === 'function') window.Auth.expireSession();
        else {
          config.token = 'Bearer <JWT>';
          config.activeCourseId = '';
          localStorage.removeItem('ca_session');
          if (typeof location !== 'undefined' && !/(?:index|forgot)\.html$/.test(location.pathname)) {
            location.href = 'index.html?reason=expired';
          }
        }
      }
      return response;
    });
  }

  function delay() {
    const [a, b] = config.latency;
    return a + Math.random() * (b - a);
  }

  function ok(data, extra) {
    return Object.assign({ code: 0, message: 'success', data, traceId: 'mock-' + Date.now() }, extra || {});
  }

  /**
   * 统一请求入口
   * @param {'GET'|'POST'|'PUT'|'DELETE'} method
   * @param {string} path      形如 '/student/dashboard'
   * @param {object} payload   GET 为 query，其余为 body
   * @param {function} resolver mock 模式下的数据解析函数
   */
  function request(method, path, payload, resolver, opts) {
    if (config.mode === 'http') {
      const isGet = method === 'GET';
      let url = config.baseURL + path;
      if (isGet && payload) {
        const qs = new URLSearchParams(
          Object.entries(payload).filter(([, v]) => v !== undefined && v !== null && v !== '')
        ).toString();
        if (qs) url += '?' + qs;
      }
      const isFormData = payload instanceof FormData;
      const headers = isFormData
        ? { Authorization: config.token }
        : { 'Content-Type': 'application/json', Authorization: config.token };
      const courseId = (opts && opts.courseId) || config.activeCourseId;
      if (courseId) headers['X-Course-Id'] = courseId;
      return authenticatedFetch(url, {
        method,
        headers,
        body: isGet ? undefined : (isFormData ? payload : JSON.stringify(payload || {}))
      })
        .then(async r => {
          let res;
          try { res = await r.json(); } catch (e) { res = { code: r.status, message: r.statusText }; }
          // FastAPI HTTPException 只有 detail，没有信封
          if (!r.ok || (res && res.detail && res.code === undefined)) {
            const msg = (res && (res.detail || res.message)) || ('HTTP ' + r.status);
            const err = new Error(typeof msg === 'string' ? msg : '接口异常');
            err.status = r.status;
            throw err;
          }
          if (res.code !== 0) throw new Error(res.message || res.detail || '接口异常');
          return res;
        })
        .then(res => {
          // 登录等接口返回 token，自动存进 config + localStorage
          if (res.data && res.data.token) {
            const bearer = res.data.token.startsWith('Bearer ') ? res.data.token : ('Bearer ' + res.data.token);
            config.token = bearer;
            try {
              const s = JSON.parse(localStorage.getItem('ca_session') || 'null') || {};
              s.token = bearer;
              localStorage.setItem('ca_session', JSON.stringify(s));
            } catch (e) {}
          }
          return res.data;
        });
    }
    // mock
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        try { resolve(ok(resolver ? resolver(payload || {}) : null).data); }
        catch (e) { reject(e); }
      }, delay());
    });
  }

  /** 下载二进制文件，返回 { blob, filename }，供报告等导出接口使用。 */
  function download(method, path, payload, resolver) {
    if (config.mode === 'http') {
      const isGet = method === 'GET';
      let url = config.baseURL + path;
      if (isGet && payload) {
        const qs = new URLSearchParams(
          Object.entries(payload).filter(([, v]) => v !== undefined && v !== null && v !== '')
        ).toString();
        if (qs) url += '?' + qs;
      }
      return authenticatedFetch(url, {
        method,
        headers: Object.assign(
          { 'Content-Type': 'application/json', Authorization: config.token },
          config.activeCourseId ? { 'X-Course-Id': config.activeCourseId } : {}
        ),
        body: isGet ? undefined : JSON.stringify(payload || {})
      }).then(async res => {
        const contentType = res.headers.get('content-type') || '';
        const blob = await res.blob();
        if (!res.ok || contentType.includes('application/json')) {
          let message = '文件导出失败';
          try {
            const data = JSON.parse(await blob.text());
            message = data.message || data.detail || (data.data && data.data.error) || message;
          } catch (e) {}
          throw new Error(message);
        }
        const disposition = res.headers.get('content-disposition') || '';
        const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
        const plain = disposition.match(/filename="?([^";]+)"?/i);
        let filename = encoded ? encoded[1] : (plain ? plain[1] : '');
        if (encoded) {
          try { filename = decodeURIComponent(filename); } catch (e) {}
        }
        return { blob, filename };
      });
    }
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        try { resolve(resolver ? resolver(payload || {}) : null); }
        catch (e) { reject(e); }
      }, delay());
    });
  }

  const M = () => window.MOCK;

  function fetchBinary(path) {
    if (config.mode !== 'http') {
      return Promise.reject(new Error('Mock 模式下无法读取已保存的附件'));
    }
    const headers = { Authorization: config.token };
    if (config.activeCourseId) headers['X-Course-Id'] = config.activeCourseId;
    return authenticatedFetch(config.baseURL + path, { method: 'GET', headers }).then(async res => {
      if (!res.ok) {
        let message = '附件读取失败';
        try {
          const data = await res.json();
          message = data.message || data.detail || message;
        } catch (e) {}
        const error = new Error(message);
        error.status = res.status;
        throw error;
      }
      const disposition = res.headers.get('content-disposition') || '';
      if (!disposition) {
        let message = '附件读取失败';
        try {
          const data = await res.clone().json();
          message = data.message || data.detail || message;
        } catch (e) {}
        throw new Error(message);
      }
      const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      const plain = disposition.match(/filename="?([^";]+)"?/i);
      let filename = encoded ? encoded[1] : (plain ? plain[1] : '');
      if (encoded) {
        try { filename = decodeURIComponent(filename); } catch (e) {}
      }
      return { blob: await res.blob(), filename };
    });
  }

  /**
   * SSE 流式请求（fetch + getReader 手动解析，可携带 JWT 头）
   * @param {string} method   一般为 'POST'
   * @param {string} path     形如 '/ai/chat/stream'
   * @param {object} payload  请求体
 * @param {object} handlers 事件回调：{ onMeta, onToolStart, onToolEnd, onContent, onThink,
 *                                   onCitations, onDraft, onAction, onLog, onDone, onError }
   *                           各回调接收解析后的 data 对象
   * @returns {Promise<void>} 流结束后 resolve；HTTP 非 200 时 reject
   */
  function streamRequest(method, path, payload, handlers, opts) {
    const h = handlers || {};
    let url = config.baseURL + path;
    // FormData（带附件上传）：Content-Type 必须交给浏览器自动生成（含 multipart boundary）
    const isForm = (typeof FormData !== 'undefined') && (payload instanceof FormData);
    const headers = { Authorization: config.token, 'X-Course-Id': config.activeCourseId };
    if (!isForm) headers['Content-Type'] = 'application/json';
    return authenticatedFetch(url, {
      method: method || 'POST',
      headers: headers,
      body: isForm ? payload : JSON.stringify(payload || {}),
      // 「停止生成」：调用方传入 AbortSignal，中止时本 Promise 以 AbortError 拒绝
      signal: (opts && opts.signal) || undefined
    }).then(res => {
      if (!res.ok || !res.body) return res.json().then(r => { throw new Error(r.message || ('HTTP ' + res.status)); });
      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buf = '';
      function dispatch(eventName, dataStr) {
        let data;
        try { data = dataStr ? JSON.parse(dataStr) : {}; } catch (e) { data = { raw: dataStr }; }
        switch (eventName) {
          case 'meta':        h.onMeta && h.onMeta(data); break;
          case 'tool_start':  h.onToolStart && h.onToolStart(data); break;
          case 'tool_end':    h.onToolEnd && h.onToolEnd(data); break;
          case 'content':     h.onContent && h.onContent(data); break;
          case 'think':       h.onThink && h.onThink(data); break;
          case 'citations':   h.onCitations && h.onCitations(data); break;
          case 'draft':       h.onDraft && h.onDraft(data); break;
          case 'action':      h.onAction && h.onAction(data); break;
          case 'log':         h.onLog && h.onLog(data); break;
          case 'error':       h.onError && h.onError(data); break;
          case 'done':        h.onDone && h.onDone(data); break;
          default:            h.onEvent && h.onEvent(eventName, data);
        }
      }
      function parseSseBlock(block) {
        let eventName = 'message';
        const dataLines = [];
        block.split(/\r?\n/).forEach(line => {
          if (line.startsWith('event:')) eventName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));  // 仅去掉字段名后的一个空格，保留 delta 内的前导空格
        });
        if (dataLines.length) dispatch(eventName, dataLines.join('\n'));
      }
      function pump() {
        return reader.read().then(({ done, value }) => {
          if (done) return;
          buf += decoder.decode(value, { stream: true });
          // sse_starlette 使用 \r\n 行尾，事件分隔符是 \r\n\r\n（兼容 \n\n）
          let m;
          while ((m = buf.match(/\r?\n\r?\n/))) {
            const block = buf.slice(0, m.index);
            buf = buf.slice(m.index + m[0].length);
            if (block.trim()) parseSseBlock(block);
          }
          return pump();
        });
      }
      return pump();
    });
  }


  /* ---------- 账号表（mock 模式：localStorage 持久化） ---------- */
  const ACCOUNTS_KEY = 'ca_accounts';
  function getAccounts() {
    try { return JSON.parse(localStorage.getItem(ACCOUNTS_KEY)) || []; }
    catch (e) { return []; }
  }
  function saveAccounts(list) {
    try { localStorage.setItem(ACCOUNTS_KEY, JSON.stringify(list)); } catch (e) {}
  }
  /* 账号 → 对外用户信息（剔除密码字段） */
  function toUser(acc) {
    const u = Object.assign({}, acc);
    delete u.password;
    return u;
  }

  /* ======================================================================
     一、认证与公共
     ====================================================================== */
  const admin = {
    /** GET /admin/overview  平台运行总览 */
    overview: () => request('GET', '/admin/overview'),
    /** GET /admin/users  管理员列表账号 params: { role, keyword } */
    listUsers: (p) => request('GET', '/admin/users', p),
    /** POST /admin/users  创建教师/学生账号 */
    createUser: (p) => request('POST', '/admin/users', p),
    /** PUT /admin/users/{userId}  编辑账号（name/username/密码/班级/部门等，角色不可改） */
    updateUser: (userId, p) => request('PUT', `/admin/users/${userId}`, p),
    /** DELETE /admin/users/{userId}  删除账号（级联清理个人数据） */
    deleteUser: (userId, p) => request('DELETE', `/admin/users/${userId}`, p || {}),
    /** POST /admin/users/batch-delete  批量删除账号 {userIds:[]}；逐行结果（成功/被拒/失败） */
    batchDeleteUsers: (p) => request('POST', '/admin/users/batch-delete', p || {}),
    /** GET /admin/users/import/template  下载导入模板（role=student/teacher, format=xlsx/docx） */
    importTemplate: (p) => download('GET', '/admin/users/import/template', p),
    /** POST /admin/users/import/preview  解析校验预览（FormData: file, role, defaultPassword） */
    importPreview: (fd) => request('POST', '/admin/users/import/preview', fd),
    /** POST /admin/users/import/commit  真正落库（FormData: file, role, defaultPassword, rowIndexes?） */
    importCommit: (fd) => request('POST', '/admin/users/import/commit', fd),
    /** 班级管理：成员归属与删除均由服务端按班级校验。 */
    classes: {
      list: (p) => request('GET', '/admin/classes', p),
      create: (p) => request('POST', '/admin/classes', p),
      students: (id) => request('GET', `/admin/classes/${encodeURIComponent(id)}/students`),
      assign: (id, userIds) => request('POST', `/admin/classes/${encodeURIComponent(id)}/students`, { userIds }),
      deleteStudents: (id, userIds) => request('POST', `/admin/classes/${encodeURIComponent(id)}/students/batch-delete`, { userIds }),
      deletePreview: (id) => request('GET', `/admin/classes/${encodeURIComponent(id)}/delete-preview`),
      remove: (id, revision) => request('DELETE', `/admin/classes/${encodeURIComponent(id)}`, { revision }),
    },
    /** GET /admin/courses  课程列表（含成员数、邀请码、实时内容计数） */
    listCourses: () => request('GET', '/admin/courses'),
    /** POST /admin/courses  新建课程 {name, term?, code?, classNo?, teacherUserId} */
    createCourse: (p) => request('POST', '/admin/courses', p),
    /** PUT /admin/courses/{courseId}  修改课程；未传的字段保持不变 */
    updateCourse: (courseId, p) => request('PUT', `/admin/courses/${courseId}`, p),
    /** DELETE /admin/courses/{courseId}  删除课程（课程里还有成员时拒绝）。
     *  删除会一并清掉该课程的题目 / 资源 / 图谱 / 学习记录 / 会话 / 报告，
     *  以及磁盘资源文件与向量库切片，不可恢复。 */
    deleteCourse: (courseId) => request('DELETE', `/admin/courses/${courseId}`),
    /** GET /admin/courses/{courseId}/members  课程成员 */
    courseMembers: (courseId) => request('GET', `/admin/courses/${courseId}/members`),
    /** DELETE /admin/courses/{courseId}/members/{userId}  移出一名成员。
     *  负责人也能移出；若退到课程一个成员都不剩，owner_id 会被置空，
     *  课程变为「无负责人」，此时即可直接删课。 */
    unbindMember: (courseId, userId) => request('DELETE', `/admin/courses/${courseId}/members/${userId}`),
    /** POST /admin/courses/{courseId}/unbind-members  批量移出成员 {userIds:[]} */
    unbindMembers: (courseId, userIds) => request('POST', `/admin/courses/${courseId}/unbind-members`, { userIds }),
    /** GET /admin/courses/{courseId}/classes  按学生班级归组，并标出已在本课的人数 */
    courseClasses: (courseId) => request('GET', `/admin/courses/${courseId}/classes`),
    /** POST /admin/courses/{courseId}/bind-classes  按班级绑定学生 {classKeys:[]} */
    bindClasses: (courseId, p) => request('POST', `/admin/courses/${courseId}/bind-classes`, p),
    /** POST /admin/courses/{courseId}/unbind-classes  按班级移出学生 {classKeys:[]} */
    unbindClasses: (courseId, p) => request('POST', `/admin/courses/${courseId}/unbind-classes`, p),
    /** GET /admin/courses/roster/template  下载选课名单模板 */
    rosterTemplate: () => download('GET', '/admin/courses/roster/template'),
    /** POST /admin/courses/{courseId}/roster/preview  解析选课名单（不写库） */
    rosterPreview: (courseId, fd) => request('POST', `/admin/courses/${courseId}/roster/preview`, fd),
    /** POST /admin/courses/{courseId}/roster/commit  按名单绑定学生 */
    rosterCommit: (courseId, fd) => request('POST', `/admin/courses/${courseId}/roster/commit`, fd),
  };

  // ---- 管理员智能体（平台治理流）：/admin/agent/* ----
  // 与 /ai 的答疑同一套 SSE 事件协议，差异：仅管理员可用、不依赖课程上下文、flow=admin_ops。
  const adminAgent = {
    /**
     * POST /admin/agent/chat/stream  平台治理流式答疑（事件与 ai.chatStream 一致）
     * 带附件时改发 multipart/form-data（question / sessionId / files[]）；
     * 无附件仍是 JSON —— 后端两种形态都收。
     */
    chatStream: (p, handlers, opts) => {
      const files = (p && p.files) || [];
      if (files.length) {
        const fd = new FormData();
        fd.append('question', p.question || '');
        fd.append('sessionId', p.sessionId || 'new');
        if (p.skillId) fd.append('skillId', p.skillId);
        files.forEach(f => fd.append('files', f, f.name));
        return streamRequest('POST', '/admin/agent/chat/stream', fd, handlers, opts);
      }
      return streamRequest('POST', '/admin/agent/chat/stream', p, handlers, opts);
    },
    /** POST /admin/agent/chat/stop  停止平台治理会话正在进行的生成（协作式「停止思考」） */
    stopChat: (p) => request('POST', '/admin/agent/chat/stop', p || {}, () => ({ stopped: true })),
    /** GET /admin/agent/recommendation-context  只返回管理员个性化推荐所需的平台汇总数据 */
    recommendationContext: () => request('GET', '/admin/agent/recommendation-context'),
    /** GET /admin/agent/sessions  当前管理员的治理会话列表（不含课程会话） */
    sessions: () => request('GET', '/admin/agent/sessions'),
    /** GET /admin/agent/sessions/{sessionId}/messages  治理会话消息（含 toolLog） */
    messages: (p) => request('GET', `/admin/agent/sessions/${p.sessionId || 'new'}/messages`),
    fetchAttachment: (p) => fetchBinary(`/admin/agent/sessions/${encodeURIComponent(p.sessionId)}/attachments/${encodeURIComponent(p.attachmentId)}`),
    /** DELETE /admin/agent/sessions/{sessionId}  删除自己的治理会话 */
    deleteSession: (p) => request('DELETE', `/admin/agent/sessions/${p.sessionId}`),
    /**
     * POST /admin/agent/actions/{actionId}/approve  确认执行治理写操作（如账号批量录入；P2c）
     * 参数以服务端落库的那份为准，前端只传 actionId。
     */
    approveAction: (p) => request('POST', `/admin/agent/actions/${p.actionId}/approve`, {},
      () => ({ actionId: p.actionId, status: 'executed', idempotent: false, result: { created: 0 } })),
    /** POST /admin/agent/actions/{actionId}/reject  拒绝治理写操作：只改状态，无副作用 */
    rejectAction: (p) => request('POST', `/admin/agent/actions/${p.actionId}/reject`, {},
      () => ({ actionId: p.actionId, status: 'rejected', idempotent: false })),
  };

  const auth = {
    /** POST /auth/login  账号密码登录，返回 token 与用户信息（mock 模式校验本地账号表） */
    login: (p) => request('POST', '/auth/login', p, (q) => {
      const list = getAccounts();
      const acc = list.find(a => a.username === q.username);
      if (!acc) throw new Error('账号不存在');
      if (acc.password !== q.password) throw new Error('密码错误，请重试');
      config.token = 'Bearer ' + acc.userId + '.' + Date.now();
      return { token: config.token, user: toUser(acc) };
    }),

    /** POST /auth/reset-password  兼容旧入口，验证当前密码后修改本人密码。 */
    resetPassword: (p) => request('POST', '/auth/reset-password', p, (q) => {
      const list = getAccounts();
      const acc = list.find(a => a.username === q.username);
      if (!acc) throw new Error('账号不存在');
      if (!q.currentPassword || acc.password !== q.currentPassword) throw new Error('当前密码不正确');
      if (!q.password || q.password.length < 6) throw new Error('新密码至少 6 位');
      acc.password = q.password;
      saveAccounts(list);
      return { ok: true };
    }),

    /** POST /auth/logout  退出登录（mock 模式重置 token） */
    logout: () => request('POST', '/auth/logout', {}, () => ({ ok: true })).then(result => {
      config.token = 'Bearer <JWT>';
      try {
        const s = JSON.parse(localStorage.getItem('ca_session') || 'null') || {};
        delete s.token;
        localStorage.setItem('ca_session', JSON.stringify(s));
      } catch (e) {}
      return result;
    }),

    /** GET /auth/profile  获取当前登录用户信息（优先取本地会话） */
    profile: () => request('GET', '/auth/profile', {}, () => {
      try {
        const s = JSON.parse(localStorage.getItem('ca_session'));
        if (s && s.user) return s.user;
      } catch (e) {}
      return M().student;
    }),

    /** PUT /auth/profile  保存本人签名及裁剪后头像；FormData，不允许指定其他账号。 */
    saveProfile: form => request('PUT', '/auth/profile', form, () => { throw new Error('个人资料保存需要连接后端'); }),

    /** POST /auth/change-password  验证当前密码后修改本人密码。 */
    changePassword: data => request('POST', '/auth/change-password', data, () => { throw new Error('修改密码需要连接后端'); }),

    /** GET /course/{courseId}  获取课程基本信息 */
    course: (p) => request('GET', '/course/' + (p && p.courseId), p, () => M().course)
  };

  /* ======================================================================
     二、三大课程图谱（师生共用）
     ====================================================================== */
  const graph = {
    /** GET /graph  查询图谱数据  params: { courseId, type: knowledge|problem|goal, userId? } */
    get: (p) => request('GET', '/graph', p, (q) => {
      const map = { knowledge: M().knowledgeGraph, problem: M().problemGraph, goal: M().goalGraph };
      return map[q.type || 'knowledge'];
    }),

    /** GET /graph/kp/{kpId}  知识点详情（含前后置、资源、习题统计、真实学情与课程均值） */
    kpDetail: (p) => request('GET', '/graph/kp/' + p.kpId, p),

    /** GET /graph/path  基于知识图谱前后置关系生成的推荐学习路径 */
    learningPath: (p) => request('GET', '/graph/path', p, () => M().learningPath)
  };

  /* ======================================================================
     三、学生端
     ====================================================================== */
  const stu = {
    /** GET /student/dashboard  学习驾驶舱聚合数据 */
    dashboard: (p) => request('GET', '/student/dashboard', p, () => M().studentDashboard),

    /** GET /student/starter-suggestion  新对话里可回车发送的一句草稿 */
    starterSuggestion: () => request('GET', '/student/starter-suggestion'),

    /**
     * GET /student/study-duration  当天累计学习时长
     * 返回 { todaySeconds, todayMinutes, practiceSeconds, resourceSeconds }
     * 供驾驶舱「今日累计学习时长」轻量轮询刷新（不触发预警重算）
     */
    studyDuration: () => request('GET', '/student/study-duration'),

    /** GET /student/resources  资源中心列表  params: { type, kpId, keyword, page, size } */
    resources: (p) => request('GET', '/student/resources', p, (q) => {
      let list = M().resources.slice();
      if (q.type && q.type !== 'all') list = list.filter(r => r.type === q.type);
      if (q.keyword) {
        const k = q.keyword.toLowerCase();
        list = list.filter(r => (r.title + r.kp + r.source).toLowerCase().includes(k));
      }
      return { total: list.length, list };
    }),

    /** POST /student/resources/{res_id}/view  记录资源查看 */
    resourceView: (p) => request('POST', `/student/resources/${p.resId}/view`, {}, () => ({ views: 0 })),

    /** GET /student/resources/{res_id}/progress  获取资源学习进度（视频：秒；文档：页码/百分比） */
    resourceProgress: (resId) => request('GET', `/student/resources/${resId}/progress`),

    /** POST /student/resources/{res_id}/progress  保存学习进度  body={progress,position} */
    saveResourceProgress: (resId, body) => request('POST', `/student/resources/${resId}/progress`, body),

    /** GET /student/resource-stats  资源学习进度统计 */
    resourceStats: () => request('GET', '/student/resource-stats'),

    /** GET /student/shares  驾驶舱前沿分享。list 为今日（没有则全部近期），history 为今天之前的记录。 */
    shares: () => request('GET', '/student/shares'),

    /** POST /student/shares/{shareId}/read  记录打开一篇分享 */
    readShare: (shareId) => request('POST', `/student/shares/${shareId}/read`, {}),

    /** GET /student/mastery/matrix  知识点掌握矩阵（按章节分组） */
    masteryMatrix: (p) => request('GET', '/student/mastery/matrix', p, () => M().masteryMatrix),

    /** GET /student/ability/radar  能力目标达成度（雷达图） */
    abilityRadar: (p) => request('GET', '/student/ability/radar', p, () => M().abilityRadar),

    /** GET /student/growth  成长轨迹  params: { dimension: week|month } */
    growth: (p) => request('GET', '/student/growth', p, () => M().growthTrack),

    /** GET /student/compare  与班级平均对比 */
    compare: (p) => request('GET', '/student/compare', p, () => M().classCompare),

    /** GET /student/alerts  我的预警列表  params: { level, status } */
    alerts: (p) => request('GET', '/student/alerts', p, (q) => {
      let list = M().studentAlerts.slice();
      if (q.level && q.level !== 'all') list = list.filter(a => a.level === q.level);
      if (q.status && q.status !== 'all') list = list.filter(a => a.status === q.status);
      return { total: list.length, list };
    }),

    /** PUT /student/alerts/{alertId}/read  标记预警已读 */
    readAlert: (p) => request('PUT', `/student/alerts/${p.alertId}/read`, p, () => ({ alertId: p.alertId, read: true })),

    /** GET /student/messages  教师私信 / 系统通知 */
    messages: (p) => request('GET', '/student/messages', p, () => ({ total: M().messages.length, list: M().messages })),

    /** PUT /student/messages/{msgId}/read  标记消息已读 */
    readMessage: (p) => request('PUT', `/student/messages/${p.msgId}/read`, p, () => ({ msgId: p.msgId, read: true })),

    /**
     * 学生自助报告（/student/reports/*）
     * 生成 / 列表 / 详情 / 导出都只作用于**当前登录学生自己**的报告；
     * 与教师端的 report.* 不是同一组接口（教师前缀学生一律 403）。
     */
    report: {
      /** POST /student/reports/generate  AI 分析本人当前课程事实，输出完整六部分报告 */
      generate: () => request('POST', '/student/reports/generate', {}),

      /** GET /student/reports/list  本人 + 当前课程的报告归档 */
      list: (p) => request('GET', '/student/reports/list', p, () => ({ total: 0, list: [] })),

      /** GET /student/reports/{reportId}  报告详情（不是自己的报告返回 403） */
      detail: (p) => request('GET', '/student/reports/' + p.reportId, p),

      /** POST /student/reports/{reportId}/export  导出 pdf | html */
      exportReport: (p) => download('POST', `/student/reports/${p.reportId}/export`, p)
    }
  };

  /* ======================================================================
     四、AI 智能辅导与答疑
     ====================================================================== */
  const ai = {
    revokeDrafts: (p) => request('POST', `/ai/messages/${encodeURIComponent(p.messageId)}/revoke-drafts`),
    /** GET /ai/sessions  历史会话列表 */
    sessions: (p) => request('GET', '/ai/sessions', p, () => ({ total: M().chatHistory.length, list: M().chatHistory })),

    /** GET /ai/sessions/{sessionId}/messages  会话消息（含溯源引用） */
    messages: (p) => request('GET', `/ai/sessions/${p.sessionId || 'new'}/messages`, p, () => M().chatMessages),
    fetchAttachment: (p) => fetchBinary(`/ai/sessions/${encodeURIComponent(p.sessionId)}/attachments/${encodeURIComponent(p.attachmentId)}`),

    /** DELETE /ai/sessions/{sessionId}  删除会话（仅本人会话，含全部消息） */
    deleteSession: (p) => request('DELETE', `/ai/sessions/${p.sessionId}`, p, () => ({ deleted: true })),

    // 「猜你想问」已下线：原 /ai/suggest-questions 接口随该功能一并废弃，API 不再暴露包装方法。

    /**
     * POST /ai/chat  发起提问（真实环境建议用 SSE 流式：POST /ai/chat/stream）
     * body: { sessionId, question, method, kpId?, courseId }
     * 返回: { messageId, content, citations[], method, followUpQuiz? }
     */
    chat: (p) => request('POST', '/ai/chat', p, (q) => mockAnswer(q)),

    /**
     * POST /ai/chat/stream  SSE 流式答疑（真实 token 流）
     * handlers: onMeta({sessionId,messageId}) / onToolStart / onToolEnd /
     *           onContent({delta}) / onCitations({items}) / onDone({outOfScope,demo})
     */
    /**
     * POST /ai/chat/stream  答疑流式（学生 / 教师）
     * 带附件时改发 multipart/form-data（question / sessionId / files[]）；
     * 无附件仍是 JSON —— 后端两种形态都收。
     */
    chatStream: (p, handlers, opts) => {
      const files = (p && p.files) || [];
      if (files.length) {
        const fd = new FormData();
        fd.append('question', p.question || '');
        fd.append('sessionId', p.sessionId || 'new');
        if (p.skillId) fd.append('skillId', p.skillId);
        files.forEach(f => fd.append('files', f, f.name));
        return streamRequest('POST', '/ai/chat/stream', fd, handlers, opts);
      }
      return streamRequest('POST', '/ai/chat/stream', p, handlers, opts);
    },

    /** POST /ai/chat/stop  停止当前会话正在进行的生成（协作式「停止思考」） */
    stopChat: (p) => request('POST', '/ai/chat/stop', p || {}, () => ({ stopped: true })),

    /** GET /agent/status  智能体运行状态（live/demo 与模型信息） */
    agentStatus: (p) => request('GET', '/agent/status', p, () => ({ mode: 'demo' })),

    /**
     * POST /agent/actions/{actionId}/approve  确认执行 Agent 提出的写操作（P2c）
     * 参数以服务端落库的那份为准，前端只传 actionId。
     */
    approveAction: (p) => request('POST', `/agent/actions/${p.actionId}/approve`, {},
      () => ({ actionId: p.actionId, status: 'executed', idempotent: false, result: { draft_id: 'QD-MOCK' } })),

    /** POST /agent/actions/{actionId}/reject  拒绝待批准动作（P2c）：只改状态，无副作用 */
    rejectAction: (p) => request('POST', `/agent/actions/${p.actionId}/reject`, {},
      () => ({ actionId: p.actionId, status: 'rejected', idempotent: false })),

    /** POST /ai/feedback  对回答点赞/点踩，用于知识库迭代
     *  后端 ai.py 的 FeedbackReq 契约：{messageId: str, feedback: 1|-1} */
    feedback: (p) => request('POST', '/ai/feedback', p, () => ({ accepted: true }))
  };

  // ---- mock：根据提问关键词返回带溯源的回答 ----
  function mockAnswer(q) {
    const question = (q.question || '').trim();
    const method = q.method || 'guided';
    const bank = [
      {
        match: /遍历|前序|中序|后序/,
        content: `<p>三种遍历的差别只有<strong>一处</strong>：访问根结点的时机。</p>
          <ol>
            <li><strong>前序</strong>：<code>根 → 左 → 右</code>，先记录根，适合<strong>复制/序列化</strong>一棵树；</li>
            <li><strong>中序</strong>：<code>左 → 根 → 右</code>，在二叉排序树上会得到<strong>递增有序序列</strong>；</li>
            <li><strong>后序</strong>：<code>左 → 右 → 根</code>，根最后访问，适合<strong>释放内存、计算子树聚合值</strong>。</li>
          </ol>
          <p>本质区别在于：<strong>前序自上而下传递信息，后序自下而上汇总信息</strong>，中序则天然对应"有序性"。</p>
          <p>想不想我出 2 道即时小题检验一下？</p>`,
        citations: [
          { source: '第4章 树与二叉树 课堂课件', locator: 'P31 · 遍历定义', quote: '二叉树的遍历是指按某种规律访问树中每个结点且仅访问一次，三种次序的区别仅在于访问根结点的先后。', kp: '二叉树的遍历' },
          { source: '《数据结构（C语言版）》第6章', locator: 'P130 · 性质 6.4', quote: '中序遍历二叉排序树可得到一个关键字递增有序的序列。', kp: '二叉树的遍历' }
        ]
      },
      {
        match: /负权|Dijkstra|dijkstra|最短路/,
        content: `<p>Dijkstra 的正确性建立在一个<strong>贪心假设</strong>上：每次取出 dist 最小的顶点 u 时，dist[u] 就已是最终答案。</p>
          <p>这个假设成立的前提是 <strong>所有边权非负</strong> —— 因为从 u 继续往后走只会让路径变长，不可能再变短。</p>
          <p>一旦出现负权边，"继续走反而更短"就成立了，提前锁定 u 就错了。此时应改用 <strong>Bellman-Ford</strong>（O(VE)，还能检测负权回路）。</p>
          <p>试着自己跑一遍这个反例：A→B 权 1，A→C 权 4，<strong>C→B 权 -3</strong>。</p>`,
        citations: [
          { source: '第5章 图（下）课堂课件', locator: 'P28 · 算法正确性证明', quote: '若图中所有边的权值均为非负值，则每次选取的当前最短路径顶点，其最短路径长度不会因后续松弛而减小。', kp: '最短路径 Dijkstra' },
          { source: '《算法导论》第24章', locator: 'P658 · 定理 24.6', quote: 'Dijkstra 算法要求所有边权非负。存在负权边时需改用 Bellman-Ford 算法。', kp: '最短路径 Dijkstra' }
        ]
      },
      {
        match: /循环队列|判空|判满/,
        content: `<p>先看矛盾：队空和队满时都会出现 <code>rear == front</code>，无法区分。解决办法有三种，课程采用第一种。</p>
          <ol>
            <li><strong>牺牲一个单元</strong>（本课程标准）：队空 <code>rear == front</code>，队满 <code>(rear+1) % MAXSIZE == front</code>，实际可存 MAXSIZE-1 个；</li>
            <li>增设 <code>size</code> 计数变量；</li>
            <li>增设 <code>tag</code> 标记最后一次操作是入队还是出队。</li>
          </ol>
          <p>你上次这题错在把判满写成了 <code>(front+1) % MAXSIZE == rear</code> —— 指针方向反了。记住：<strong>是 rear 追 front</strong>。</p>`,
        citations: [
          { source: '循环队列判空判满专题', locator: '04:12 · 三种解决方案对比', quote: '为区分队空与队满，最常用的方法是少用一个元素空间，约定以队头指针在队尾指针的下一位置作为队满的标志。', kp: '循环队列判空判满' }
        ]
      },
      {
        match: /哈夫曼|WPL|编码|压缩/,
        content: `<p>哈夫曼编码保证前缀码性质的关键：<strong>所有字符都放在叶子结点上</strong>。</p>
          <p>因为任一叶子都不可能是另一叶子的祖先，所以任一编码都不可能是另一编码的前缀 —— 解码时不会产生歧义。</p>
          <p>WPL 计算有两种等价方式，用第二种更不容易错：</p>
          <ol>
            <li>Σ(叶子权值 × 该叶子路径长度)；</li>
            <li><strong>Σ(所有非叶结点的权值)</strong> —— 即每次合并产生的新结点权值之和。</li>
          </ol>`,
        citations: [
          { source: '《数据结构（C语言版）》第6章', locator: 'P152 · 哈夫曼树的构造', quote: '哈夫曼编码是一种前缀编码，因为所有字符均处于叶子结点，任一编码都不是另一编码的前缀。', kp: '哈夫曼树与编码' }
        ]
      }
    ];

    const hit = bank.find(b => b.match.test(question));
    if (hit) {
      return {
        messageId: 'MSG' + Date.now(), method,
        content: hit.content, citations: hit.citations,
        kpId: null, sourceCount: hit.citations.length
      };
    }
    // 未命中课程材料 —— 演示"严格溯源"约束
    return {
      messageId: 'MSG' + Date.now(), method,
      content: `<p>我在本课程的教材、课件与教学视频中<strong>没有检索到能直接支撑该问题的原文</strong>。为避免给你不可靠的答案，我不做推测性回答。</p>
        <p>你可以：</p>
        <ol>
          <li>换一个更贴近课程知识点的问法（例如指定章节或知识点名称）；</li>
          <li>或者从这些和你薄弱点相关的问题开始：<strong>Dijkstra 为什么不能处理负权边</strong>、<strong>循环队列为什么少用一个单元</strong>。</li>
        </ol>`,
      citations: [], outOfScope: true, sourceCount: 0
    };
  }

  /* ======================================================================
     五、练习 / 题库（学生侧）
     ====================================================================== */
  const practice = {
    /** GET /practice/modes  练习模式列表（含推荐题量） */
    modes: (p) => request('GET', '/practice/modes', p, () => M().practiceModes),

    /**
     * GET /practice/kp-pool  各知识点的已发布题量（顺序练习选章节用）
     * 返回 { counts: { kpId: 题数 }, total }；无题的知识点不在 counts 里。
     */
    kpPool: (p) => request('GET', '/practice/kp-pool', p, () => ({ counts: {}, total: 0 })),

    /**
     * POST /practice/sessions  创建练习会话（组卷）
     * body: { mode: weak|order|random|wrong, kpIds?, count, difficulty? }
     */
    create: (p) => request('POST', '/practice/sessions', p, (q) => ({
      sessionId: 'PS' + Date.now(), mode: q.mode, total: q.count || 10,
      questions: M().practiceQuestions
    })),

    /** GET /practice/sessions/current  当前进行中的练习存档（无则 null）  params: { mode } */
    current: (p) => request('GET', '/practice/sessions/current', p, () => null),

    /** GET /practice/sessions/{sessionId}/questions  取题 */
    questions: (p) => request('GET', `/practice/sessions/${p.sessionId}/questions`, p, () => M().practiceQuestions),

    /**
     * POST /practice/answers  提交单题作答，返回即时判分与解析
     * body: { sessionId, qId, answer, durationSeconds }
     */
    submitAnswer: (p) => request('POST', '/practice/answers', p, (q) => {
      const question = M().practiceQuestions.find(x => x.qId === q.qId) || M().practiceQuestions[0];
      const correct = q.answer === question.answer;
      return {
        qId: question.qId, correct, rightAnswer: question.answer,
        analysis: question.analysis, kpPath: question.kpPath,
        classCorrectRate: question.classCorrectRate, avgSeconds: question.avgSeconds,
        masteryDelta: correct ? +2.1 : -1.4
      };
    }),

    /** POST /practice/sessions/{sessionId}/finish  结束练习，返回练习报告 */
    finish: (p) => request('POST', `/practice/sessions/${p.sessionId}/finish`, p, () => M().practiceReport),

    /** GET /practice/wrong-book  错题本  params: { kpId, mastered, page } */
    wrongBook: (p) => request('GET', '/practice/wrong-book', p, (q) => {
      let list = M().wrongBook.slice();
      if (q.mastered === 'false') list = list.filter(w => !w.mastered);
      if (q.mastered === 'true') list = list.filter(w => w.mastered);
      return { total: list.length, list };
    }),

    /** DELETE /practice/wrong-book/{qId}  移出错题本（标记已掌握） */
    removeWrong: (p) => request('DELETE', '/practice/wrong-book/' + p.qId, p, () => ({ qId: p.qId, removed: true })),

    /** GET /practice/wrong-book/{qId}  错题详情（含完整题目、解析、错题历史、相似题、推荐资源） */
    wrongDetail: (p) => request('GET', '/practice/wrong-book/' + p.qId + '/detail', p, (q) => {
      const detail = M().wrongDetail[q.qId];
      if (!detail) return Promise.reject({ code: 404, message: '错题不存在或已移除' });
      return detail;
    }),

    /** GET /practice/exams  当前课程已发布试卷及个人最近成绩 */
    exams: (p) => request('GET', '/practice/exams', p, () => ({ list: [], total: 0 })),

    /** GET /practice/exams/attempts/{attemptId}  本人已完成测验详情 */
    examResult: (p) => request('GET', `/practice/exams/attempts/${encodeURIComponent(p.attemptId)}`, null,
      () => { throw new Error('作答详情需要连接后端'); }),

    /** GET /practice/exams/{paperId}/ranking  当前课程内同班学生成绩排名 */
    examRanking: (p) => request('GET', `/practice/exams/${encodeURIComponent(p.paperId)}/ranking`, null,
      () => { throw new Error('班级排名需要连接后端'); }),

    /** POST /practice/exams/{paperId}/attempts  开始或继续未完成的试卷测验 */
    startExam: (p) => request('POST', `/practice/exams/${encodeURIComponent(p.paperId)}/attempts`, p, () => M().examAttempt),

    /** PUT /practice/exams/attempts/{attemptId}/answers  保存试卷作答草稿 */
    saveExamAnswer: (p) => request('PUT', `/practice/exams/attempts/${encodeURIComponent(p.attemptId)}/answers`, p, () => ({
      itemId: p.itemId, saved: true
    })),

    /** POST /practice/exams/attempts/{attemptId}/finish  交卷并回写正常答题记录 */
    finishExam: (p) => request('POST', `/practice/exams/attempts/${encodeURIComponent(p.attemptId)}/finish`, p, () => M().examResult)
  };

  /* ======================================================================
     六、教师端 · 学情监测
     ====================================================================== */
  const tea = {
    /** GET /teacher/dashboard  教学驾驶舱  params: { classId } */
    dashboard: (p) => request('GET', '/teacher/dashboard', p, () => M().teacherDashboard),

    /** GET /teacher/heatmap  知识点 × 学生 热力图  params: { classId, dimension: day|week|month } */
    heatmap: (p) => request('GET', '/teacher/heatmap', p, () => M().heatmap),

    /** GET /teacher/students  学生列表  params: { classId, alertLevel, keyword, sortBy, page } */
    students: (p) => request('GET', '/teacher/students', p, (q) => {
      let list = M().students.slice();
      if (q.alertLevel && q.alertLevel !== 'all') list = list.filter(s => s.alertLevel === q.alertLevel);
      if (q.keyword) list = list.filter(s => (s.name + s.no).includes(q.keyword));
      if (q.sortBy === 'mastery') list.sort((a, b) => a.mastery - b.mastery);
      if (q.sortBy === 'completion') list.sort((a, b) => a.completion - b.completion);
      return { total: list.length, list };
    }),

    /** GET /teacher/students/{userId}/profile  个体学情详情（画像 + 轨迹 + 答题明细） */
    studentProfile: (p) => request('GET', `/teacher/students/${p.userId}/profile`, p, () => M().studentProfile),

    /** GET /teacher/students/{userId}/wrong-questions  本课程错题详情；kpIds 为逗号分隔的多选知识点。 */
    studentWrongQuestions: (p) => request('GET', `/teacher/students/${encodeURIComponent(p.userId)}/wrong-questions`,
      { kpIds: p.kpIds, page: p.page, size: p.size }),

    /** GET /teacher/alerts  预警列表  params: { classId, level, status, type, kpId, page } */
    alerts: (p) => request('GET', '/teacher/alerts', p, (q) => {
      let list = M().teacherAlerts.slice();
      if (q.level && q.level !== 'all') list = list.filter(a => a.level === q.level);
      if (q.status && q.status !== 'all') list = list.filter(a => a.status === q.status);
      if (q.keyword) list = list.filter(a => (a.student + a.kp + a.type).includes(q.keyword));
      return { total: list.length, list };
    }),

    /**
     * PUT /teacher/alerts/{alertId}/review  人工复核预警
     * body: { action: confirm|ignore|annotate, note? }
     */
    reviewAlert: (p) => request('PUT', `/teacher/alerts/${p.alertId}/review`, p, (q) =>
      ({ alertId: q.alertId, status: q.action === 'ignore' ? 'ignored' : 'reviewed', note: q.note || '' })),

    /** POST /teacher/messages  向学生发送私信（含改进建议） */
    sendMessage: (p) => request('POST', '/teacher/messages', p, (q) =>
      ({ msgId: 'MSG' + Date.now(), to: q.userId, sentAt: new Date().toISOString() })),

    /** GET /teacher/classes  当前教师所带班级（真实数据，来自数据库） */
    classes: () => request('GET', '/teacher/classes'),

    /** GET /teacher/shares  前沿分享列表（含已读人数） */
    shares: () => request('GET', '/teacher/shares'),
    /** POST /teacher/shares  发布分享  body: { title, source, url } */
    createShare: (p) => request('POST', '/teacher/shares', p),
    /** PUT /teacher/shares/{shareId}  编辑分享 */
    updateShare: (shareId, p) => request('PUT', `/teacher/shares/${shareId}`, p),
    /** DELETE /teacher/shares/{shareId}  删除分享 */
    deleteShare: (shareId) => request('DELETE', `/teacher/shares/${shareId}`),
    /** GET /teacher/shares/{shareId}/readers  某篇分享的学生阅读记录 */
    shareReaders: (shareId) => request('GET', `/teacher/shares/${shareId}/readers`),

    /** GET /teacher/resources  教师资源管理列表  params: { keyword } */
    resources: (p) => request('GET', '/teacher/resources', p),

    /** GET /teacher/resources/kps  上传时可选择的知识点（按章节分组）；可传 {courseId} 只读另一门已加入的课 */
    resourceKps: (p) => request('GET', '/teacher/resources/kps', null, undefined, p && p.courseId ? { courseId: p.courseId } : undefined),

    /** POST /teacher/resources/upload  上传资源  body: FormData { file, title, kp, category, tagIds? } */
    uploadResource: (formData) => request('POST', '/teacher/resources/upload', formData),

    /** PUT /teacher/resources/{res_id}  编辑资源（标题/知识点/标签） */
    updateResource: (resId, p) => request('PUT', `/teacher/resources/${resId}`, p),

    /** DELETE /teacher/resources/{res_id}  删除资源 */
    deleteResource: (resId) => request('DELETE', `/teacher/resources/${resId}`),

    /** GET /teacher/tags  当前课程标签列表 */
    tags: () => request('GET', '/teacher/tags'),
    /** POST /teacher/tags  新建（或复用）标签 */
    createTag: (p) => request('POST', '/teacher/tags', p),
    /** DELETE /teacher/tags/{tagId}  删除标签 */
    deleteTag: (tagId) => request('DELETE', `/teacher/tags/${tagId}`),

    /** GET /teacher/resources/{res_id}/rag-status  查询上传后的 RAG 切片进度 */
    resourceRagStatus: (resId) => request('GET', `/teacher/resources/${resId}/rag-status`),

    /** POST /teacher/courses  新建课程（生成邀请码，教师自动成为成员） */
    createCourse: (p) => request('POST', '/teacher/courses', p),

    /** GET /teacher/structure  课程结构（章节树 + 知识点 + 统计） */
    structure: () => request('GET', '/teacher/structure'),
    /** POST /teacher/structure/chapters  新建章节 */
    createChapter: (p) => request('POST', '/teacher/structure/chapters', p),
    /** PUT /teacher/structure/chapters/{id}  改章节（重命名同步章下知识点） */
    updateChapter: (id, p) => request('PUT', `/teacher/structure/chapters/${id}`, p),
    /** DELETE /teacher/structure/chapters/{id}  删空章节 */
    deleteChapter: (id) => request('DELETE', `/teacher/structure/chapters/${id}`),
    /** GET /teacher/graph/kp-detail  知识点详情（结构 + 图谱关系 + 课程学情，全部真实表计算） */
    kpDetail: (p) => request('GET', '/teacher/graph/kp-detail', p),
    /** GET /teacher/graph/kp-topology  知识图谱拓扑（节点=课程KP，边=关系） */
    kpTopology: () => request('GET', '/teacher/graph/kp-topology'),
    /** PUT /teacher/graph/kp-topology  保存坐标与边 */
    saveKpTopology: (p) => request('PUT', '/teacher/graph/kp-topology', p),

    /** POST /teacher/structure/kps  新建知识点（自动重建全员学习路径） */
    createKp: (p) => request('POST', '/teacher/structure/kps', p),
    /** PUT /teacher/structure/kps/{id}  改知识点 */
    updateKp: (id, p) => request('PUT', `/teacher/structure/kps/${id}`, p),
    /** DELETE /teacher/structure/kps/{id}  删知识点（有资源/题目时 400 拒绝） */
    deleteKp: (id) => request('DELETE', `/teacher/structure/kps/${id}`),
    /** GET /teacher/structure/kps/{id}/relations  前置列表 + 候选 */
    kpRelations: (id) => request('GET', `/teacher/structure/kps/${id}/relations`),
    /** PUT /teacher/structure/kps/{id}/relations  覆盖保存前置（环检测） */
    saveKpRelations: (id, p) => request('PUT', `/teacher/structure/kps/${id}/relations`, p),

    /** POST /question/import  批量导入题目（含单题；支持 figure_json 图结构） */
    importQuestionPreview: (fd) => request('POST', '/question/import/preview', fd),
    importQuestions: (p) => request('POST', '/question/import', p),
    /** POST /question/figure  上传题目配图，返回本系统可访问的地址 */
    uploadQuestionFigure: (fd) => request('POST', '/question/figure', fd)
  };

  /* ======================================================================
     七、教师端 · 归因与错题分析
     ====================================================================== */
  const analysis = {
    /** GET /analysis/errors  错题与归因分析  params: { classId, chapter, kpId, timeRange } */
    errors: (p) => request('GET', '/analysis/errors', p, () => M().errorAnalysis),

    /** GET /analysis/weak-chain  知识点关联薄弱链路  params: { classId, kpId } */
    weakChain: (p) => request('GET', '/analysis/weak-chain', p, () => M().errorAnalysis.weakChain),

    /** GET /analysis/causes  AI 归因建议（含教学建议） */
    causes: (p) => request('GET', '/analysis/causes', p, () => M().errorAnalysis.causes)
  };

  /* ======================================================================
     八、教师端 · AI 出题与题库管理
     ====================================================================== */
  const question = {
    exams: {
      list: () => request('GET', '/teacher/exams'),
      detail: (paperId) => request('GET', '/teacher/exams/' + encodeURIComponent(paperId)),
      results: (paperId) => request('GET', '/teacher/exams/' + encodeURIComponent(paperId) + '/results'),
      ranking: (paperId, className) => request('GET', '/teacher/exams/' + encodeURIComponent(paperId) + '/ranking', { className }),
      studentResult: (paperId, studentId) => request('GET', '/teacher/exams/' + encodeURIComponent(paperId) + '/students/' + encodeURIComponent(studentId) + '/result'),
      save: (p) => request(p.paperId ? 'PUT' : 'POST', '/teacher/exams' + (p.paperId ? '/' + encodeURIComponent(p.paperId) : ''), p),
      publish: (p) => request('POST', '/teacher/exams/' + encodeURIComponent(p.paperId) + '/publish', { revision: p.revision }),
    },
    /** GET /question/gen/config  出题配置项（素材、知识点、题型） */
    genConfig: (p) => request('GET', '/question/gen/config', p, () => M().genConfig),

    /** POST /question/materials  上传教材/课件/视频素材，异步解析并挂载知识点 */
    upload: (p) => request('POST', '/question/materials', p, (q) =>
      ({ fileId: 'M' + Date.now(), name: q.name, status: 'parsing', progress: 0 })),

    /**
     * POST /question/gen  AI 生成习题
     * body: { materialIds[], kpIds[], types[], difficulty, count, skillId?, requirement?, taskId? }
     */
    generate: (p) => request('POST', '/question/gen', p, (q) => ({
      taskId: 'GT' + Date.now(), count: q.count || 3,
      questions: M().generatedQuestions, usedSkill: q.skillId || 'SK004', elapsedMs: 4200
    })),

    /**
     * POST /question/gen  SSE 流式智能出题（真实 LLM 生成，草稿只存个人会话历史）
     * handlers: onMeta({batchId,count}) / onDraft({draftId,status,errors,payload}) /
     *           onLog(过程事件) / onDone({batchId,draftIds,count,demo}) / onError
     */
    genStream: (p, handlers, opts) => streamRequest('POST', '/question/gen', p, handlers, opts),

    /** POST /question/gen/stop  停止当前教师发起的智能出题任务 */
    genStop: (p) => request('POST', '/question/gen/stop', { taskId: p && p.taskId }),

    /** GET /agent/ingest/stats  RAG 知识库切片统计（教师） */
    ingestStats: (p) => request('GET', '/agent/ingest/stats', p, () => ({ chunks: 0 })),

    /** GET /question/drafts  我的出题草稿箱  params: { status: draft|published }（2026-09-24 移除 all/invalid） */
    drafts: (p) => request('GET', '/question/drafts', p, () => ({ total: 0, list: [] })),

    /** PUT /question/drafts/{draftId}  编辑草稿（保存时后端重新校验） */
    draftUpdate: (p) => request('PUT', '/question/drafts/' + p.draftId, { payload: p.payload }, () => ({ updated: true })),

    /** DELETE /question/drafts/{draftId}  删除草稿 */
    draftDelete: (p) => request('DELETE', '/question/drafts/' + p.draftId, p, () => ({ deleted: true })),

    /** POST /question/drafts/{draftId}/publish  发布草稿 → 正式题库 */
    draftPublish: (p) => request('POST', '/question/drafts/' + p.draftId + '/publish', p, () => ({ published: true })),

    /** GET /question/bank  题库列表  params: { kpId, chapterId, knowledgeId, knowledgeIds, type, difficulty, keyword, page, sort, dir }
     *  2026-09-24：去掉 status 维度，改为按正确率/难度/知识点/默认 排序（sort=correctRate|difficulty|kp|default, dir=asc|desc）。
     *  chapterId + knowledgeIds 为试卷选题筛选，可组合使用；knowledgeIds 为逗号分隔的知识点并集，兼容原 knowledgeId 单选。
     *  keyword 同时匹配题号、题干、章节与知识点名称。
     *  mock 数据不可用（questionBank 为空数组），仅保留兜底空结果。 */
    bank: (p) => request('GET', '/question/bank', p, () => ({ total: 0, list: [] })),

    /** PUT /question/{qId}  编辑习题（含 figureJson/hasImage/tagIds） */
    update: (p) => request('PUT', '/question/' + p.qId, p, (q) => ({ qId: q.qId, updated: true })),

    /** POST /question/review  批量审核发布  body: { qIds[], action: approve|reject|publish } */
    review: (p) => request('POST', '/question/review', p, (q) =>
      ({ affected: (q.qIds || []).length, action: q.action })),

    /** DELETE /question/{qId}  下架到回收站，7 天内可恢复 */
    remove: (p) => request('DELETE', '/question/' + p.qId, p, () => ({ qId: p.qId, removed: true })),
    recycle: () => request('GET', '/question/recycle', null, () => ({ total: 0, list: [] })),
    restore: (p) => request('POST', '/question/' + p.qId + '/restore', {}, () => ({ qId: p.qId, restored: true })),

    /** POST /question/import  批量导入题目（JSON 数组） */
    importBatch: (p) => request('POST', '/question/import', p, (q) => ({ taskId: 'IMP' + Date.now(), total: (q.questions || []).length, success: (q.questions || []).length, failed: 0 })),

    /**
     * POST /question/packs  生成靶向补练包（针对预警/薄弱点一键出包）
     * body: { kpIds[], userIds[]|classId, count, difficulty }
     */
    createPack: (p) => request('POST', '/question/packs', p, (q) =>
      ({ packId: 'PK' + Date.now(), kpIds: q.kpIds, count: q.count || 6, pushed: true }))
  };

  /* ======================================================================
     九、教师端 · 教学干预与策略
     ====================================================================== */
  const intervention = {
    /** GET /intervention/list  干预建议列表  params: { classId, status, scope } */
    list: (p) => request('GET', '/intervention/list', p, (q) => {
      let list = M().interventions.slice();
      if (q.status && q.status !== 'all') list = list.filter(i => i.status === q.status);
      return { total: list.length, list };
    }),

    /**
     * POST /intervention/{ivId}/confirm  确认执行 / 自定义修改后执行
     * body: { steps?, resources?, note? }
     */
    confirm: (p) => request('POST', `/intervention/${p.ivId}/confirm`, p, (q) =>
      ({ ivId: q.ivId, status: 'running', pushedAt: new Date().toISOString() })),

    /** POST /intervention/{ivId}/reject  忽略该建议 */
    reject: (p) => request('POST', `/intervention/${p.ivId}/reject`, p, () => ({ ivId: p.ivId, status: 'rejected' })),

    /** GET /intervention/{ivId}/effect  干预前后学情对比曲线 */
    effect: (p) => request('GET', `/intervention/${p.ivId}/effect`, p, () => M().interventionEffect),

    /** GET /intervention/templates  策略库模板  params: { scene, keyword } */
    templates: (p) => request('GET', '/intervention/templates', p, () => M().strategyTemplates),

    /** POST /intervention/templates  沉淀新策略模板 */
    saveTemplate: (p) => request('POST', '/intervention/templates', p, (q) =>
      ({ tplId: 'TPL' + Date.now(), name: q.name }))
  };

  /* ======================================================================
     十、教师端 · 学情分析报告
     ====================================================================== */
  const report = {
    /** GET /report/list  历史报告归档  params: { classId, page } */
    list: (p) => request('GET', '/report/list', p, () => ({ total: M().reportList.length, list: M().reportList })),

    /**
     * POST /report/generate  一键生成报告
     * body: { courseId?, title?, chapters[]|chapter?, kpIds?, startDate, endDate }
     * 固定六部分，生成失败不使用模拟报告替代。
     */
    generate: (p) => request('POST', '/report/generate', p),

    /** GET /report/{reportId}  报告详情 */
    detail: (p) => request('GET', '/report/' + p.reportId, p, () => M().reportDetail),

    /** POST /report/{reportId}/export  导出  body: { format: pdf|html } */
    exportReport: (p) => download('POST', `/report/${p.reportId}/export`, p, (q) =>
      ({ url: `/files/report/${q.reportId}.${q.format || 'pdf'}`, format: q.format || 'pdf' }))
  };



  /* ---------- 课程（多课程上下文） ---------- */
  const course = {
    /** GET /course/my  当前用户的课程列表（含 role，课程教师另带 inviteCode） */
    my: () => request('GET', '/course/my'),

    /** POST /course/join  凭邀请码加入课程  body: { inviteCode } */
    join: (p) => request('POST', '/course/join', p),
  };

  const skills = {
    list: courseId => request('GET', '/skills', null, null, { courseId }),
    teacher: {
      list: courseId => request('GET', '/teacher/skills', null, null, { courseId }),
      create: (body, courseId) => request('POST', '/teacher/skills', body, null, { courseId }),
      save: (id, body, courseId) => request('PUT', '/teacher/skills/' + encodeURIComponent(id), body, null, { courseId }),
      trial: (id, body, courseId) => request('POST', '/teacher/skills/' + encodeURIComponent(id) + '/trial', body, null, { courseId }),
      publish: (id, revision, courseId) => request('POST', '/teacher/skills/' + encodeURIComponent(id) + '/publish', { revision }, null, { courseId }),
      disable: (id, revision, courseId) => request('POST', '/teacher/skills/' + encodeURIComponent(id) + '/disable', { revision }, null, { courseId }),
    },
    admin: {
      list: () => request('GET', '/admin/skills'),
      disable: (id, revision) => request('POST', '/admin/skills/' + encodeURIComponent(id) + '/disable', { revision }),
    },
  };

  return { config, request, download, setActiveCourse, course, auth, admin, adminAgent, graph, student: stu, ai, practice, teacher: tea, analysis, question, intervention, report, skills };
})();
