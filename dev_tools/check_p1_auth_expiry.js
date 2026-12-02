'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=require('node:path').resolve(__dirname,'..');
const storage=new Map([['ca_session',JSON.stringify({token:'Bearer old',user:{role:'student'}})]]);
let pending=[];
const context=vm.createContext({window:{},FormData,URLSearchParams,console,
  location:{pathname:'/student.html',href:''},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  fetch:()=>new Promise(resolve=>pending.push(resolve))});
vm.runInContext(fs.readFileSync(root+'/assets/js/api.js','utf8'),context);
context.API=context.window.API;
let expired=0;
context.window.Auth={expireSession(){expired++;storage.delete('ca_session');context.API.config.token='Bearer <JWT>';}};
const denied=()=>({ok:false,status:401,json:async()=>({detail:'登录已失效'})});
(async()=>{
  const api=context.API;
  const first=api.auth.profile();
  pending.shift()(denied());
  await assert.rejects(first,/登录已失效/);
  assert.equal(expired,1);assert(!storage.has('ca_session'));
  api.config.token='Bearer before-switch';
  storage.set('ca_session',JSON.stringify({token:'Bearer before-switch'}));
  const oldRequest=api.auth.profile();
  api.config.token='Bearer new-login';
  storage.set('ca_session',JSON.stringify({token:'Bearer new-login'}));
  pending.shift()(denied());
  await assert.rejects(oldRequest,/登录已失效/);
  assert.equal(expired,1,'late 401 must not clear the new login');
  assert.equal(JSON.parse(storage.get('ca_session')).token,'Bearer new-login');
  console.log('PASS P1 auth: current 401 expires the session; a previous login cannot expire its successor.');
})().catch(error=>{console.error(error);process.exitCode=1;});
