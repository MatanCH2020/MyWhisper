// Only an explicit toolbar click grants access to this document.
let connection;
chrome.action.onClicked.addListener(async tab => {
  const previous = connection;
  if (previous) {
    previous.port.disconnect();
    connection = null;
    await chrome.action.setBadgeText({text: ''});
    if (previous.id === tab.id) return;
  }
  try {
    const [{documentId}] = await chrome.scripting.executeScript({
      target: {tabId: tab.id}, files: ['field.js']
    });
    if (!documentId) throw new Error();
    const port = chrome.runtime.connectNative('digital.matan.mywhisper');
    connection = {id: tab.id, port};
    port.onDisconnect.addListener(() => {
      const failed = Boolean(chrome.runtime.lastError);
      if (connection?.port === port) {
        connection = null;
        chrome.action.setBadgeText({text: failed ? '!' : ''});
      }
    });
    port.onMessage.addListener(async command => {
      let reply = null;
      try {
        reply = await chrome.tabs.sendMessage(tab.id, {live: command}, {documentId});
      } catch { /* document closed */ }
      if (connection?.port === port) port.postMessage(reply || {error: true});
    });
    await chrome.action.setBadgeText({text: 'ON'});
  } catch {
    await chrome.action.setBadgeText({text: '!'});
  }
});
chrome.tabs.onRemoved.addListener(id => {
  if (connection?.id === id) {
    connection.port.disconnect();
    connection = null;
    chrome.action.setBadgeText({text: ''});
  }
});
