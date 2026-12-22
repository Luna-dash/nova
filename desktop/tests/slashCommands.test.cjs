const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/slashCommands.ts');
const mod = new Module(filename, module); mod.paths = module.paths;
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, filename);
const { commands, parseInput, commandQuery, searchCommands, commandDisabled, dispatchCommand } = mod.exports;
const context = { session: 's', busy: false, stopping: false, pending: false, disconnected: false, hasImages: false };
const handlers = fn => Object.fromEntries(commands.map(c => [c.name, arg => fn(c.name, arg)]));

test('ordinary text is unchanged; // escapes exactly one slash', () => {
 for (const text of ['hello', 'C:/work', '文字 /status', '']) assert.deepEqual(parseInput(text), { kind: 'message', text });
 assert.deepEqual(parseInput('  //status'), { kind: 'message', text: '  /status' });
 assert.deepEqual(parseInput('///path'), { kind: 'message', text: '//path' });
});
test('command parsing normalizes name and preserves internal argument text', () => {
 assert.deepEqual(parseInput(' \n/Rename  两个 单词\n第二行  '), { kind: 'command', name: 'rename', argument: '两个 单词\n第二行' });
 assert.deepEqual(parseInput('/'), { kind: 'command', name: '', argument: '' });
});
test('menu query excludes escaped text and argument editing; searches Chinese', () => {
 assert.equal(commandQuery(' /ST'), 'st');
 for (const text of ['//', '/rename name', '/new ', 'ordinary']) assert.equal(commandQuery(text), null);
 assert.equal(searchCommands('重命名')[0].name, 'rename');
 assert.equal(searchCommands('TOKEN')[0].name, 'usage');
 assert.equal(searchCommands('记忆')[0].name, 'memories');
 assert.equal(searchCommands('tidy')[0].name, 'memory-tidy');
 assert.equal(searchCommands('not-a-command').length, 0);
 assert.equal(new Set(commands.map(c => c.name)).size, commands.length);
});
test('unavailable actions explain all state gates', () => {
 const status = commands.find(c => c.name === 'status'), stop = commands.find(c => c.name === 'stop');
 assert.match(commandDisabled(status, { ...context, session: '' }), /选择会话/);
 assert.match(commandDisabled(status, { ...context, disconnected: true }), /断开/);
 assert.match(commandDisabled(status, { ...context, pending: true }), /等待/);
 assert.match(commandDisabled(status, { ...context, hasImages: true }), /图片/);
 assert.match(commandDisabled(stop, context), /没有正在执行/);
 assert.match(commandDisabled(stop, { ...context, busy: true, stopping: true }), /正在停止/);
 assert.equal(commandDisabled(stop, { ...context, busy: true }), null);
});
test('dispatch invokes only the typed local handler with raw argument', async () => {
 const calls = [];
 await dispatchCommand(parseInput('/rename My new title'), context, handlers((...call) => calls.push(call)));
 assert.deepEqual(calls, [['rename', 'My new title']]);
});
test('unknown command, invalid arguments and disabled actions never dispatch', async () => {
 let calls = 0;
 for (const [text, ctx, message] of [
  ['/unknown', context, /未知命令/], ['/rename', context, /用法/], ['/new extra', context, /不接受参数/],
  ['/stop', context, /没有正在执行/], ['/status', { ...context, hasImages: true }, /图片/],
 ]) await assert.rejects(dispatchCommand(parseInput(text), ctx, handlers(() => { calls++; })), message);
 assert.equal(calls, 0);
});
test('async handlers are awaited and failures propagate to preserve draft', async () => {
 let done = false;
 await dispatchCommand(parseInput('/rename name'), context, handlers(async () => { await Promise.resolve(); done = true; }));
 assert.equal(done, true);
 await assert.rejects(dispatchCommand(parseInput('/rename name'), context, handlers(async () => { throw new Error('offline'); })), /offline/);
});
