chrome.action.onClicked.addListener(tab => {
  const target = tab.url?.startsWith("https://chatgpt.com/") ? tab.id : "";
  chrome.tabs.create({url: chrome.runtime.getURL("queue.html?tab=" + target)});
});
