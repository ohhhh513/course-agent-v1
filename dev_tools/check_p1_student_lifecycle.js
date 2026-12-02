'use strict';
const assert = require('assert'), fs = require('fs'), vm = require('vm');
const panel = { innerHTML: '' }, pending = [], paints = [], warnings = [];
const c = { API: { config: { token: 'token', activeCourseId: 'A' }, graph: {
  kpDetail: () => new Promise((resolve, reject) => pending.push({ resolve, reject }))
}}, Router: { current: 'graph', register() {} },
  localStorage: { getItem: () => '{"token":"token","loginStartedAt":1,"user":{"userId":"S"}}' },
  U: { $: () => panel }, Toast: { err: (...args) => warnings.push(args) }, DOMException };
c.window = c; vm.createContext(c);
for (const file of ['assets/js/shared/request-scope.js', 'assets/js/student/views/graph.js']) {
  vm.runInContext(fs.readFileSync(file, 'utf8'), c);
}
c.paints = paints;
vm.runInContext('GraphView.paintSide = d => paints.push(d.name)', c);
const open = id => vm.runInContext(`GraphView.openNode({id:'${id}',name:'${id}'},{nodes:[],links:[]})`, c);
const flush = () => new Promise(resolve => setImmediate(resolve));
(async () => {
  open('old'); c.RequestScope.courseChanged(); c.API.config.activeCourseId = 'B';
  c.RequestScope.courseChanged(); c.API.config.activeCourseId = 'A';
  pending.shift().resolve({}); await flush(); assert.equal(paints.length, 0);
  open('first'); const first = pending.shift(); open('second'); const second = pending.shift();
  second.resolve({}); await flush(); first.reject(new Error('late error')); await flush();
  assert.deepEqual(paints, ['second']); assert.equal(warnings.length, 0);
  open('leaving'); const leaving = pending.shift();
  c.RequestScope.navigated(); c.Router.current = 'mastery';
  c.RequestScope.navigated(); c.Router.current = 'graph';
  leaving.resolve({}); await flush(); assert.deepEqual(paints, ['second']);
  console.log('P1 actual graph view: course return, stale error, request order and leave/return passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
