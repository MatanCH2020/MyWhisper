// Local integration only: a real n8n chat composer, isolated Chrome and a
// Native Messaging transport harness. No user profile, registration or network.
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const assert = require('node:assert/strict');
const root = path.join(__dirname, '..');
const work = path.join(root, 'test-artifacts');
const local = path.join(work, 'browser-' + process.pid);
const { chromium } = require(path.join(work, 'node_modules/playwright-core'));
const channel = path.join(local, 'MatanDigital/MyWhisper/Browser');
const py = process.argv[2];
const env = {...process.env, LOCALAPPDATA: local, HF_HUB_OFFLINE:'1', QT_QPA_PLATFORM:'offscreen', PYTHONIOENCODING:'utf-8'};
fs.mkdirSync(channel, {recursive:true});
fs.writeFileSync(path.join(channel, 'channel'), 'mywhisper-check-' + process.pid);
async function main() {
  const browser = await chromium.launch({channel:'chrome',headless:true});
  let host;
  try {
    const page = await browser.newPage();
    page.on('pageerror',e=>console.log(e.message)); await page.route('**/*', r => r.abort());
    await page.route("http://localhost/", r=>r.fulfill({contentType:"text/html",body:'<html dir="rtl"><meta charset="utf-8"><div id="n8n-chat"></div></html>'}));
    await page.goto('http://localhost/');
    const dist = path.join(work,'node_modules/@n8n/chat/dist');
    await page.addStyleTag({path:path.join(dist,'style.css')});
    await page.addScriptTag({path:path.join(dist,'chat.bundle.umd.js')});
    await page.evaluate(() => {
      window.N8nChat.createChat({webhookUrl:'http://127.0.0.1:1/unused',
          mode:'fullscreen',loadPreviousSession:false,initialMessages:['בדיקת הכתבה מקומית']});
      window.chrome.runtime = {id:'test', onMessage: {addListener: cb => {window.handle = cb;}}};
    });

    const field = page.locator('textarea').first();
    await field.waitFor({timeout:5000});
    await field.fill('שלום ');
    await field.focus();
    await page.addScriptTag({path:path.join(root,'browser/field.js')});
    host = spawn(py, ['-u','scripts/live_browser_host.py'], {cwd:root,env,windowsHide:true});
    host.stderr.pipe(process.stderr);
    let buffer = Buffer.alloc(0);
    host.stdout.on('data', async data => {
      buffer = Buffer.concat([buffer,data]);
      if (buffer.length<4 || buffer.length<buffer.readUInt32LE()+4) return;
      const message = JSON.parse(buffer.subarray(4).toString());
      buffer = Buffer.alloc(0);
      const result = await page.evaluate(cmd => new Promise(resolve => {
        window.handle({live:cmd},{id:'test'},resolve);
      }),message);
      const payload = Buffer.from(JSON.stringify(result));
      const size = Buffer.alloc(4);
      size.writeUInt32LE(payload.length);
      host.stdin.write(Buffer.concat([size,payload]));
    });
    await new Promise(resolve => setTimeout(resolve,800));
    const child = spawn(py,['-c',String.raw`
import sys
sys.path.insert(0,'app')
from PySide6.QtCore import QCoreApplication
from live_field import Draft
from browser_live import BrowserField
app=QCoreApplication([])
guard=type('Guard',(),{'unchanged':lambda self:True})()
field=BrowserField()
d=Draft(field,guard)
assert not d.detached
for text in ('דני','דני ניפגש','דני ניפגש בארבע','דני ניפגש בחמש'):
    d.update(text)
    assert field.snapshot().text=='שלום '+text
d.cancel()
assert field.snapshot().text=='שלום '
d=Draft(field,guard)
d.update('לבדיקת הצ׳אט')
assert not d.detached
field.close()
`],{cwd:root,env,windowsHide:true});
    child.stderr.pipe(process.stderr);
    const [code] = await once(child,'exit');
    assert.equal(code,0);
    assert.equal(await field.inputValue(), 'שלום לבדיקת הצ׳אט');
    if (process.argv[3]) {
      await field.fill('שלום ');
      const pipeline = spawn(py,['scripts/check_live_pipeline.py',process.argv[3]],{cwd:root,env,windowsHide:true});
      pipeline.stdout.pipe(process.stdout);
      pipeline.stderr.pipe(process.stderr);
      assert.equal((await once(pipeline,'exit'))[0], 0);
      assert.ok((await field.inputValue()).startsWith('שלום '));
    }
    await page.screenshot({path:path.join(work,'webchat.png')});
    const results = await page.evaluate(async () => {
      const call = (op, args={}) => new Promise(resolve => {
        window.handle({live:{session:'isolated-test',op,...args}},{id:'test'},resolve);
      });
      const input = document.querySelector('textarea');
      const second = document.body.appendChild(document.createElement('textarea'));
      input.focus();
      const original = await call('open');
      second.focus();
      const blocked = await call('read');
      input.focus();
      const afterReturn = await call('read');
      const check = await call('check');
      const resumed = await call('resume');
      input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',bubbles:true}));
      const afterSend = await call('read');
      const password = document.body.appendChild(document.createElement('input'));
      password.type = 'password';
      password.focus();
      const secure = await call('open');
      const rich = document.body.appendChild(document.createElement('div'));
      rich.contentEditable = 'true';
      rich.setAttribute('role','textbox');
      rich.innerHTML = '<p>דני</p>';
      const selectEnd = () => {
        rich.focus();
        const range = document.createRange();
        range.selectNodeContents(rich.lastChild);
        range.collapse(false);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
      };
      selectEnd();
      let expected = await call('open');
      const changed = await call('replace',{expected,start:0,end:3,value:'דניאל'});
      rich.innerHTML = '<b>דני</b> שלום';
      selectEnd();
      expected = await call('open');
      const insert = await call('replace',{expected,start:expected.start,end:expected.start,value:' מחר'});
      const formatting = rich.querySelector('b')?.textContent;
      history.pushState({},'', '/another-conversation');
      const replaced = await call('read');
      history.back();
      return [afterSend.error,blocked.error,afterReturn.error,check.text===original.text,
        resumed.text===original.text,second.value==='',secure.protected,changed.text==='דניאל',
        expected.insertOnly,insert.text==='דני שלום מחר',formatting==='דני',replaced.error];
    });
    assert.deepEqual(results, Array(12).fill(true));
    console.log('PASS changed field, explicit resume, password exclusion, rich text, navigation.');
    console.log('PASS n8n chat: insert, extend, rewrite time, cancel, preserve prefix, new draft. No send.');
  } finally {
    if (host) host.stdin.end();
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
