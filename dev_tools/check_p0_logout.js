'use strict';
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '..');
let release, request;
const storage = new Map([['ca_session', JSON.stringify({token:'Bearer fixture',user:{role:'student'}})]]);
const context = vm.createContext({window:{}, FormData, URLSearchParams, console,
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  fetch:(url,options)=>{request={url,options}; return new Promise(resolve=>{release=()=>resolve({ok:true,json:async()=>({code:0,data:{ok:true}})});});}
});
vm.runInContext(fs.readFileSync(root+'/assets/js/api.js','utf8'),context);
(async()=>{
  const api=context.window.API;
  const promise=api.auth.logout();
  assert.equal(request.url,'/api/v1/auth/logout');
  assert.equal(request.options.method,'POST');
  assert.equal(request.options.headers.Authorization,'Bearer fixture');
  assert.equal(api.config.token,'Bearer fixture','keep local auth until cookie clear completes');
  release(); await promise;
  assert.equal(api.config.token,'Bearer <JWT>');
  assert.equal(JSON.parse(storage.get('ca_session')).token,undefined);
  console.log('PASS P0 logout: call server before clearing local authentication.');
})().catch(error=>{console.error(error);process.exitCode=1;});
