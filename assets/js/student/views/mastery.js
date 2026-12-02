'use strict';

  /* ================================================================
     视图 6 · 我的学情
     ================================================================ */
  const Mastery = {
    render() {
      const el = U.$('#view-mastery');
      el.innerHTML = `
      <div class="grid g-3" id="mStats" style="margin-bottom:16px">${U.skeleton(100)}</div>

      <div class="card" style="margin-bottom:16px">
        <div class="card__head"><h3>${icon('play')} 资源学习进度</h3><span class="spacer"></span><span class="badge badge--outline" id="rsAvgBadge">平均 0%</span></div>
        <div class="card__body" id="rsBody">${U.skeleton(80)}</div>
      </div>

      <div class="card" style="margin-bottom:16px">
        <div class="card__head">
          <h3>${icon('grid')} 知识点学习完成矩阵</h3>
          <span class="spacer"></span>
          <div class="scale">
            ${['excellent', 'good', 'fair', 'weak', 'none'].map(l =>
        `<span class="scale__item"><i class="scale__sw" style="background:${U.levelColor[l]}"></i>${U.levelName[l]}</span>`).join('')}
          </div>
          <button class="btn btn--xs btn--ghost" id="mxToggleAll" type="button">全部折叠</button>
        </div>
        <div class="card__body card__body--flush">
          <div class="mx-head"><span>知识点</span><span>资源完成率</span><span>知识掌握率</span><span>练习情况</span><span>等级</span></div>
          <div class="matrix" id="matrixBox">${U.skeleton(400)}</div>
        </div>
      </div>

      <div class="grid g-2" style="margin-bottom:16px">
        <div class="card">
          <div class="card__head"><h3>${icon('trend')} 成长轨迹</h3><span class="spacer"></span><span class="fz-12 t-dim">只显示有练习的日期</span></div>
          <div class="card__body"><div class="chart" id="growthChart"></div></div>
        </div>
        <div class="card">
          <div class="card__head"><h3>${icon('users')} 班级对比定位</h3><span class="spacer"></span>
            <span class="badge badge--brand" id="rankBadge"></span></div>
          <div class="card__body">
            <div class="chart chart--sm" id="compareChart"></div>
            <div class="tbl-wrap" style="margin-top:10px"><table class="tbl tbl--compact" id="compareTbl"></table></div>
          </div>
        </div>
      </div>`;

      // 指标
      API.student.dashboard().then(RequestScope.guard(Router.current, d => {
        const m = d.coreMetrics;
        const totalKp = m.totalKpCount || 0;
        const masteredKp = m.masteredKpCount || 0;
        const completedKp = m.completedKpCount || 0;
        U.$('#mStats').innerHTML = `
          <div class="stat" style="--_c:var(--brand-500)"><div class="stat__label">知识点完成率</div>
            <div class="stat__value"><span data-cnt="${m.completionRate}">0</span><small>%</small></div>
            <div class="stat__hint">已完成 ${completedKp} / ${totalKp} 个知识点</div></div>
          <div class="stat" style="--_c:var(--ok)"><div class="stat__label">知识点学习完成率</div>
            <div class="stat__value"><span data-cnt="${m.masteryRate}">0</span><small>%</small></div>
            <div class="stat__hint">达标线 60% · 已达标 ${masteredKp} 个</div></div>
          <div class="stat" style="--_c:var(--accent-500)"><div class="stat__label">能力目标达成度</div>
            <div class="stat__value"><span data-cnt="${m.goalAchieveRate}">0</span><small>%</small></div>
            <div class="stat__hint">目标基线 80% · 差距 ${(80 - m.goalAchieveRate).toFixed(1)}pp</div></div>`;
        U.$$('[data-cnt]', el).forEach(s => U.countUp(s, +s.dataset.cnt, 1));

        // 资源学习进度
        API.student.resourceStats().then(RequestScope.guard(Router.current, rs => {
          const typeName = { video: '教学视频', ppt: '教学课件', doc: '教材文献', quiz: '题库' };
          const recent = (Array.isArray(rs.recent) ? rs.recent : []).slice(0, 5);
          U.$('#rsAvgBadge').textContent = `平均 ${rs.avgProgress}%`;
          U.$('#rsBody').innerHTML = `
            <div class="grid g-4" style="margin-bottom:14px">
              <div class="stat stat--sm" style="--_c:var(--brand-500)">
                <div class="stat__label">已学 / 总资源</div>
                <div class="stat__value"><span data-cnt="${rs.started}">0</span><small>/${rs.total}</small></div>
              </div>
              <div class="stat stat--sm" style="--_c:var(--ok)">
                <div class="stat__label">已学完</div>
                <div class="stat__value"><span data-cnt="${rs.completed}">0</span><small>个</small></div>
              </div>
              <div class="stat stat--sm" style="--_c:var(--accent-500)">
                <div class="stat__label">累计观看</div>
                <div class="stat__value"><span>${U.durMin(rs.watchMinutes)}</span><small>时长</small></div>
              </div>
              <div class="stat stat--sm" style="--_c:var(--warn)">
                <div class="stat__label">累计阅读</div>
                <div class="stat__value"><span>${rs.readPages}</span><small>页</small></div>
              </div>
            </div>
            <p class="fz-12 t-dim" style="margin-bottom:4px">最近学习</p>
            <div class="rs-recent-list">
              ${recent.length ? recent.map(r => `
                <div class="rs-recent" data-res="${U.esc(r.resId)}" role="button" tabindex="0" title="打开资源">
                  <span class="badge badge--outline">${typeName[r.type] || r.type}</span>
                  <span class="fz-13 clamp-1 rs-recent__title">${U.esc(r.title)}</span>
                  <span class="rs-recent__bar">${U.bar(Number(r.progress) || 0, (Number(r.progress) || 0) >= 100 ? 'excellent' : 'fair', 'sm')}</span>
                  <span class="mono fz-12" style="min-width:42px;text-align:right">${Number(r.progress) || 0}%</span>
                </div>`).join('')
                : `<div class="empty empty--sm">${icon('play')}<b>暂无学习记录</b><p class="fz-12">去资源中心开始学习，进度会在这里汇总</p></div>`}
            </div>`;
          U.$$('[data-cnt]', U.$('#rsBody')).forEach(s => U.countUp(s, +s.dataset.cnt, 1));
          U.$$('.rs-recent', U.$('#rsBody')).forEach(row => {
            const go = () => {
              ResourceView._pendingResId = row.dataset.res;
              Router.go('resource');
            };
            row.addEventListener('click', RequestScope.guard(Router.current, go));
            row.addEventListener('keydown', RequestScope.guard(Router.current, e => {
              if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
            }));
          });
        })).catch(RequestScope.guard(Router.current, () => {
          U.$('#rsBody').innerHTML = `<div class="empty empty--sm">${icon('alert')}<b>加载失败</b></div>`;
        }));

        // 「薄弱点清单」卡片已于 2026-09-24 移除：同一批薄弱点在练习页（横幅 + 靶向强化建议）
        // 与预警页都已呈现，此处是重复的第三处入口。
      }));

      // 矩阵（按章节可折叠）
      API.student.masteryMatrix().then(RequestScope.guard(Router.current, list => {
        const box = U.$('#matrixBox');
        box.innerHTML = list.map((ch, ci) => `
          <div class="mx-group" data-ch="${ci}">
            <button type="button" class="matrix__chapter mx-toggle" aria-expanded="true">
              <span class="mx-caret">${icon('chevronRight')}</span>
              <span class="mx-ch-name">${U.esc(ch.chapter)}</span>
              <span class="spacer"></span>
              <span class="fz-11 t-dim">章节完成率 <b class="mono">${ch.completionRate}%</b> · 已作答知识点平均正确率 <b class="mono">${ch.quizMasteryRate == null ? '暂无作答' : ch.quizMasteryRate + '%'}</b></span>
            </button>
            <div class="mx-body">
              ${ch.items.map(k => `
                <div class="mx-row" data-kp-id="${U.esc(k.kpId)}" data-kp-name="${U.esc(k.name)}" role="button" tabindex="0">
                  <div class="mx-row__name">
                    <b>${U.esc(k.name)}</b>
                    ${k.isKey ? '<span class="badge badge--warn">◆</span>' : ''}
                  </div>
                  <div class="mx-cell">
                    <div class="mx-cell__top"><span class="t-dim">完成</span><span>${k.completion}%</span></div>
                    ${U.bar(k.completion, k.completion >= 100 ? 'excellent' : k.completion > 0 ? 'fair' : 'none', 'sm')}
                  </div>
                  <div class="mx-cell">
                    <div class="mx-cell__top"><span class="t-dim">答题正确率</span><span>${k.quizMastery == null ? '暂无作答' : k.quizMastery + '%'}</span></div>
                    ${U.bar(k.quizMastery ?? 0, k.quizMastery >= 80 ? 'excellent' : k.quizMastery >= 60 ? 'good' : k.quizMastery >= 40 ? 'fair' : k.quizMastery > 0 ? 'weak' : 'none', 'sm')}
                  </div>
                  <div class="fz-12 t-dim mono" title="${U.esc(k.accuracyBasis || '')}">${k.questions ? '最近答对 ' + k.correct + '/' + k.questions + ' 题' : '暂无作答'}</div>
                  <div><span class="badge ${U.levelBadge[k.level]}">${U.levelName[k.level]}</span></div>
                </div>`).join('')}
            </div>
          </div>`).join('');

        // 逐章折叠 / 展开
        const syncToggleAll = () => {
          const allBtn = U.$('#mxToggleAll');
          if (!allBtn) return;
          const total = U.$$('.mx-group', box).length;
          const collapsed = U.$$('.mx-group.is-collapsed', box).length;
          allBtn.textContent = (collapsed === 0) ? '全部折叠' : '全部展开';
        };
        U.$$('.mx-toggle', box).forEach(btn => btn.addEventListener('click', RequestScope.guard(Router.current, () => {
          const g = btn.closest('.mx-group');
          const isCollapsed = g.classList.toggle('is-collapsed');
          btn.setAttribute('aria-expanded', String(!isCollapsed));
          syncToggleAll();
        })));
        // 全部折叠 / 展开
        const allBtn = U.$('#mxToggleAll');
        if (allBtn) allBtn.addEventListener('click', RequestScope.guard(Router.current, () => {
          const anyExpanded = U.$$('.mx-group:not(.is-collapsed)', box).length > 0;
          U.$$('.mx-group', box).forEach(g => {
            g.classList.toggle('is-collapsed', anyExpanded);
            const t = g.querySelector('.mx-toggle');
            if (t) t.setAttribute('aria-expanded', String(!anyExpanded));
          });
          allBtn.textContent = anyExpanded ? '全部展开' : '全部折叠';
        }));

        // 点击知识点行 → 跳转至学习资源中心并定位到该 KP
        U.$$('.mx-row', box).forEach(row => {
          const go = () => {
            const kpName = row.dataset.kpName;
            if (!kpName) return;
            ResourceView._pendingKp = kpName;
            Router.go('resource');
          };
          row.addEventListener('click', RequestScope.guard(Router.current, go));
          row.addEventListener('keydown', RequestScope.guard(Router.current, e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
          }));
        });
      }));

      // 成长轨迹（「能力目标达成度」雷达卡已于 2026-09-24 移除：目标图谱未实现，
      // 6 个维度恒为 0，只剩硬编码的「目标基线」有值）
      API.student.growth().then(RequestScope.guard(Router.current, d => {
        const box = U.$('#growthChart');
        if (!box) return;
        if (!d || !d.xAxis || !d.xAxis.length) {
          box.innerHTML = '<div class="t-dim fz-13" style="padding:28px 8px">还没有练习记录。完成练习后，这里只显示有作答的日期。</div>';
          return;
        }
        Charts.line('#growthChart', d, { area: true, max: 100, fmt: '{value}%' });
      }));

      // 对比
      API.student.compare().then(RequestScope.guard(Router.current, c => {
        U.$('#rankBadge').textContent = `班级第 ${c.myRank} / ${c.totalStudents} 名（前 ${100 - c.percentile}%）`;
        Charts.groupBar('#compareChart', {
          categories: c.items.slice(0, 4).map(i => i.metric),
          series: [
            { name: '我的', data: c.items.slice(0, 4).map(i => i.mine), color: Charts.tokens().brand },
            { name: '班级平均', data: c.items.slice(0, 4).map(i => i.classAvg), color: Charts.tokens().dim },
            { name: '班级最高', data: c.items.slice(0, 4).map(i => i.classBest), color: Charts.tokens().ok }
          ]
        });
        U.$('#compareTbl').innerHTML = `
          <thead><tr><th>指标</th><th class="t-right">我的</th><th class="t-right">班级平均</th><th class="t-right">差值</th></tr></thead>
          <tbody>${c.items.map(i => `<tr>
            <td>${i.metric}</td>
            <td class="t-right num fw-6">${i.mine}</td>
            <td class="t-right num t-dim">${i.classAvg}</td>
            <td class="t-right num ${i.diff >= 0 ? 't-ok' : 't-danger'}">${i.diff > 0 ? '+' : ''}${i.diff}</td>
          </tr>`).join('')}</tbody>`;
      }));
    }
  };

Router.register('mastery', { title: '我的学情', mount: () => Mastery.render() });
