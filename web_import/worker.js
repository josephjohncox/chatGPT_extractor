chrome.action.onClicked.addListener(async tab => {
  const target = tab.url?.startsWith("https://chatgpt.com/") ? tab.id : "";
  const url = chrome.runtime.getURL("queue.html?tab=" + target);
  const existing = (await chrome.tabs.query({windowType:"popup"})).find(t => t.url === url);
  if (existing) {
    await chrome.windows.update(existing.windowId, {focused:true});
    return;
  }
  const parent = await chrome.windows.get(tab.windowId);
  await chrome.windows.create({
    type:"popup", url, focused:true,
    width:440, height:560,
    left:Math.round(parent.left + Math.max(0, parent.width - 465)),
    top:Math.round(parent.top + 70)
  });
});
