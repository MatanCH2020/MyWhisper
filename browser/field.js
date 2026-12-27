// Isolated extension world. No DOM inspection until the native app starts dictation.
(() => {
  if (globalThis.myWhisperStop) globalThis.myWhisperStop();
  let target, url, title, session;
  const initialURL = location.href;
  let away = false;
  const blur = () => { away = true; };
  const navigate = () => { session = target = null; };
  const submitting = event => {
    if (target && event.target.contains(target)) navigate();
  };
  const enter = event => {
    if (target?.contains(event.target) && event.key === 'Enter' && !event.shiftKey) navigate();
  };
  document.addEventListener('submit', submitting, true);
  document.addEventListener('keydown', enter, true);
  window.navigation?.addEventListener('currententrychange', navigate);
  window.addEventListener('popstate', navigate);
  window.addEventListener('blur', blur, true);
  function read() {
    if (!target || !document.hasFocus() || document.activeElement !== target ||
        location.href !== url || document.title !== title || !target.isConnected ||
        target.matches(':disabled,[readonly],[aria-disabled="true"],[aria-readonly="true"]') ||
        target.closest('[aria-hidden="true"]') || !target.getClientRects().length) throw new Error();
    if (target instanceof HTMLTextAreaElement) {
      return {text: target.value, start: target.selectionStart, end: target.selectionEnd};
    }
    if (!target.isContentEditable || !target.matches('[role="textbox"],.ProseMirror,[contenteditable="plaintext-only"]'))
      throw new Error();
    const selection = window.getSelection();
    if (!selection.rangeCount || !selection.isCollapsed || !target.contains(selection.anchorNode)) throw new Error();
    // Support only a single, plain text paragraph. Never flatten markup, attachments or mentions.
    // A multi-node composer can accept a final insertion at its verified caret,
    // but rewriting earlier rich text would destroy markup.
    const box = target.children.length === 1 && target.firstElementChild.matches('p') ?
      target.firstElementChild : target;
    if (box.childNodes.length > 1 ||
        (box.firstChild && box.firstChild.nodeType !== Node.TEXT_NODE && box.firstChild.nodeName !== 'BR')) {
      const before = document.createRange();
      before.selectNodeContents(target);
      before.setEnd(selection.anchorNode, selection.anchorOffset);
      const offset = before.toString().length;
      return {text: target.textContent, start: offset, end: offset, insertOnly:true};
    }
    const range = document.createRange();
    range.selectNodeContents(box);
    range.setEnd(selection.anchorNode, selection.anchorOffset);
    const pos = range.toString().length;
    return {text: box.textContent, start: pos, end: pos};
  }
  function handle(cmd) {
    if (cmd.op === 'open') {
      if (initialURL !== location.href) throw new Error();
      target = document.activeElement;
      if (target?.matches('input[type="password"],[autocomplete="one-time-code"],[autocomplete="current-password"],[autocomplete="new-password"]')) {
        navigate();
        return {protected:true};
      }
      url = location.href;
      title = document.title;
      session = cmd.session;
      away = false;
    }
    if (!session || session !== cmd.session) throw new Error();
    if (cmd.op === 'close') {
      session = target = null;
      return {ok: true};
    }
    if (location.href !== url || document.title !== title || !target?.isConnected) {
      // A reused composer after navigation must never be rearmed.
      session = target = null;
      throw new Error();
    }
    const s = read();
    if (s.text.length > 60000 || away) throw new Error();
    if (cmd.op === 'open') {
      const sites = new Map([['mail.google.com','mail'], ['outlook.live.com','mail'],
        ['outlook.office.com','mail'], ['web.whatsapp.com','chat'], ['chatgpt.com','chat'],
        ['web.telegram.org','chat'], ['github.dev','development']]);
      s.profile = sites.get(location.hostname) || 'neutral';
    }
    if (cmd.op !== 'replace') return s;
    const {start, end, value, expected} = cmd;
    if (s.text !== expected.text || s.start !== expected.start || s.end !== expected.end ||
        s.start !== s.end || start < 0 || end < start || end > s.text.length || /[\r\n\0]/.test(value)) throw new Error();
    if (target instanceof HTMLTextAreaElement) {
      target.setRangeText(value, start, end, 'end');
      target.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:value}));
    } else if (s.insertOnly) {
      if (start !== s.start || end !== s.start || !value ||
          !document.execCommand('insertText', false, value)) throw new Error();
    } else {
      const node = target.firstElementChild?.matches('p') ? target.firstElementChild : target;
      const data = node.firstChild?.nodeType === Node.TEXT_NODE ? node.firstChild : node;
      window.getSelection().setBaseAndExtent(data, start, data, end);
      if (!document.execCommand(value ? 'insertText' : 'delete', false, value)) throw new Error();
    }
    return read();
  }
  function receive(message, sender, respond) {
    if (!message.live || sender.id !== chrome.runtime.id) return;
    try { respond(handle(message.live)); } catch { respond({error:true}); }
  }
  chrome.runtime.onMessage.addListener(receive);
  globalThis.myWhisperStop = () => {
    chrome.runtime.onMessage.removeListener(receive);
    window.removeEventListener('blur', blur, true);
    window.navigation?.removeEventListener('currententrychange', navigate);
    window.removeEventListener('popstate', navigate);
    document.removeEventListener('submit', submitting, true);
    document.removeEventListener('keydown', enter, true);
  };
})();
