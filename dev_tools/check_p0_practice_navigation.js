'use strict';
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '..');
const calls=[];
const context=vm.createContext({window:{}, clearInterval, calls, U:{$:()=>({}),$$:()=>[]}});
// common.js declares a global lexical const: the actual page has no window.Router.
vm.runInContext("const Router={current:'practice',register(){},go(key){calls.push(key);this.current=key;}};",context);
vm.runInContext(fs.readFileSync(root+'/assets/js/student/views/practice.js','utf8'),context);
const practice=context.window.StudentPractice;
assert.equal(context.window.Router,undefined);
practice.renderSelect=()=>{};
practice.enterQuiz();
assert.deepEqual(calls,['quiz']);
practice.leaveQuiz();
assert.deepEqual(calls,['quiz','practice']);
console.log('PASS P0 practice: enter/leave the visible quiz route with the global lexical Router.');
