/* Every role, live/history renderer and legacy opt-out: raw HTML must stay text. */
'use strict';
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '..');
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const context = vm.createContext({window:{}, URL, console, U:{esc}, API:{ai:{}}, icon:()=>'', assistantMark:()=>''});
const source = fs.readFileSync(root + '/assets/js/shared/agent-chat.js', 'utf8');
vm.runInContext(source, context);
const renderer = context.window.AgentChatView;
const attack = '<img src=x onerror="window.audit=1">\n<script>window.audit=1</script>\n<svg onload="window.audit=1">';
for (const config of [{}, {safeMarkdown:false}, {safeMarkdown:true}]) {
  const chat = renderer.create(config);
  const html = chat.tpl({role:'ai',content:attack,toolLog:[]});
  assert.doesNotMatch(html, /<(?:img src=x|script|svg onload)/i);
  assert.match(html, /&lt;img/);
}
assert.doesNotMatch(renderer.mdToHtml(attack, {escapeHtml:false}), /<(?:img|script|svg)\b/i);
assert.match(renderer.mdToHtml('```html\n<img src=x onerror=bad()>\n```'), /<code>&lt;img/);
const markdown = '# 标题\n\n**加粗** `代码`\n\n> 引用\n\n- 一项\n\n| 项目 | 结果 |\n| --- | --- |\n| A | B |\n\n[课程](https://example.com/?a=1&b=2)';
const html = renderer.mdToHtml(markdown);
for (const tag of ['<strong>加粗</strong>', '<code>代码</code>', '<blockquote', '<ul', '<table', '<a class="md-link"']) assert(html.includes(tag), tag);
assert.doesNotMatch(html, /&lt;(?:strong|table|a class)/);
for (const href of ['javascript:bad()', 'data:text/html,abc', 'file:///secret', 'https://user:pass@example.com/']) {
  assert.doesNotMatch(renderer.mdToHtml(`[链接](${href})`), /<a\b/);
}
assert.match(source, /role: 'ai', content: this\._final \|\| ''/);
assert.doesNotMatch(source, /cfg\.safeMarkdown\s*\?/);
console.log('PASS P0: all-role history and shared live rendering escape HTML; Markdown and safe links remain functional.');
