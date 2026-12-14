const tabId = Number(new URL(location.href).searchParams.get("tab"));
const home = "https://chatgpt.com/";
const chatUrl = /^https:\/\/chatgpt\.com\/c\/[\w-]+$/;
const choose = document.querySelector("#choose");
const start = document.querySelector("#start");
const stopButton = document.querySelector("#stop");
const limit = document.querySelector("#limit");
const statusLine = document.querySelector("#status");
const summary = document.querySelector("#summary");
const progress = document.querySelector("#progress");
let root, jobs, journal, journalText, queueFile, stopping;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function getFile(path) {
  const parts = path.split("/");
  let dir = root;
  for (const name of parts.slice(0, -1)) dir = await dir.getDirectoryHandle(name);
  return (await dir.getFileHandle(parts.at(-1))).getFile();
}

async function readJournal() {
  try {
    return await (await getFile("receipts.json")).text();
  } catch (error) {
    if (error.name === "NotFoundError") return "";
    throw error;
  }
}

async function save(keys, value) {
  if (await readJournal() !== journalText) throw Error("Receipts changed. Stop other runners and reopen the queue.");
  if ((await getFile("fast.json")).lastModified !== queueFile.lastModified) throw Error("Queue changed. Reopen it.");
  const next = {...journal};
  for (const key of keys) next[key] = value;
  const handle = await root.getFileHandle("receipts.json", {create:true});
  const writer = await handle.createWritable({mode:"exclusive"});
  const serialized = JSON.stringify(next, null, 2) + "\n";
  await writer.write(serialized);
  await writer.close();
  journal = next;
  journalText = serialized;
}

function pending(job) {
  const values = job.keys.map(key => journal[key]);
  if (values.every(url => url && url === journal[job.thread])) return false;
  if (values.some(v => v !== undefined)) throw Error("Interrupted or partial batch. Check receipts and restage with --fast.");
  return true;
}

async function openChat(url) {
  const before = await chrome.tabs.get(tabId);
  if (!before.url?.startsWith(home)) throw Error("Open Continuity from a signed-in ChatGPT tab.");
  await chrome.tabs.update(tabId, {active:true});
  await chrome.windows.update(before.windowId, {focused:true});
  const [check] = await chrome.scripting.executeScript({
    target:{tabId},
    func: async expected => {
      const end = Date.now() + 30000;
      while (Date.now() < end) {
        if (location.href !== expected) return "ChatGPT tab navigated. Check the selected tab.";
        if (document.querySelector('[data-testid="login-button"]')) return "Sign in to ChatGPT first.";
        if (document.querySelector('[data-testid="stop-button"],button[aria-label="Stop streaming"]')) {
          return "Wait for ChatGPT to finish responding.";
        }
        const el = document.querySelector("#prompt-textarea");
        if (document.hasFocus() && document.visibilityState === "visible" &&
            (el?.isContentEditable || el?.tagName === "TEXTAREA")) {
          const scope = el.closest('form,[data-type="unified-composer"]');
          if ((el.value || el.innerText || "").trim() || scope?.querySelector('[data-testid*="remove-file"]')) {
            return "A draft or attachment is present. Finish it or start from an empty ChatGPT tab.";
          }
          if (scope) return "ready";
        }
        await new Promise(resolve => setTimeout(resolve, 250));
      }
      return document.hasFocus() ? "Chat composer unavailable. Open a new saved chat." :
        "ChatGPT did not receive focus. Keep its window visible during startup.";
    },
    args:[before.url]
  });
  if (check?.result !== "ready") throw Error(check?.result || "ChatGPT tab changed.");
  if (before.url !== url) await chrome.tabs.update(tabId, {url, active:true});
  for (let i = 0; i < 60; i++) {
    await sleep(500);
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === "complete" && !tab.pendingUrl && tab.url === url) {
      const [injection] = await chrome.scripting.executeScript({target:{tabId}, files:["page.js"]});
      const target = {tabId, documentIds:[injection.documentId]};
      return async (action, data) => {
        const [reply] = await chrome.scripting.executeScript({
          target, args:[action, data],
          func: async (action, data) => {
            try {
              return {result:await globalThis.continuity(action, data)};
            } catch (error) {
              return {error:error.message};
            }
          }
        });
        if (!reply?.result?.result) throw Error(reply?.result?.error || "Chat tab changed.");
        return reply.result.result;
      };
    }
  }
  throw Error("Unable to open the expected chat. Check account and tab.");
}

async function transfer(run, descriptor, thread) {
  if (!descriptor.path.startsWith(thread + "/")) throw Error("File is outside the current thread.");
  const file = await getFile(descriptor.path);
  const bytes = new Uint8Array(await file.arrayBuffer());
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const hex = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
  if (hex !== descriptor.sha256) throw Error("Staged file changed. Restage before sending.");
  for (let offset = 0; offset < bytes.length; offset += 524288) {
    const chunk = bytes.subarray(offset, offset + 524288);
    let binary = "";
    for (let i = 0; i < chunk.length; i += 16384) {
      binary += String.fromCharCode(...chunk.subarray(i, i + 16384));
    }
    await run("chunk", btoa(binary));
  }
  await run("file", {name:file.name, type:file.type, size:file.size});
}

async function send(job) {
  const url = job.opening ? home : journal[job.thread];
  if (job.opening ? job.thread in journal : !chatUrl.test(url)) throw Error("Stale chat receipt. Restage the queue.");
  const run = await openChat(url);
  await run("ready", url);
  for (const file of job.files) await transfer(run, file, job.thread);
  const marker = "Receipt" + crypto.randomUUID().replaceAll("-", "");
  const prompt = job.prompt + "\n\nOnly if you successfully read the supplied files and completed this step, end your answer with this exact plain text on its own line: " + marker;
  await run("prepare", {url, prompt, marker});
  await save(job.keys, null);
  const result = await run("submit", {url, marker});
  if (!chatUrl.test(result) || (job.opening && Object.values(journal).includes(result))) {
    throw Error("Unexpected or duplicate destination URL.");
  }
  await save(job.keys, result);
}

choose.onclick = async () => {
  start.disabled = true;
  try {
    root = await window.showDirectoryPicker({mode:"readwrite"});
    queueFile = await getFile("fast.json");
    jobs = JSON.parse(await queueFile.text());
    journalText = await readJournal();
    journal = JSON.parse(journalText || "{}");
    // An interrupted send also blocks later batches in the same chat.
    const held = new Set(jobs.filter(job => job.keys.some(key => journal[key] === null))
      .map(job => job.thread));
    jobs = jobs.filter(job => !held.has(job.thread));
    statusLine.textContent = held.size
      ? held.size + " interrupted threads held. Use --reconcile to review them. Other threads can proceed."
      : "";
    const remaining = jobs.filter(pending);
    const count = new Set(remaining.map(job => job.thread)).size;
    const files = remaining.reduce((sum, job) => sum + job.files.length, 0);
    summary.textContent = root.name + "\n" + count + " threads · " + remaining.length + " messages · " + files + " files pending";
    start.disabled = !count;
  } catch (error) {
    statusLine.textContent = error.message;
  }
};

stopButton.onclick = () => {
  stopping = true;
  statusLine.textContent = "Stopping after the current message.";
};

start.onclick = async () => {
  if (!limit.reportValidity() || !limit.valueAsNumber) return;
  stopping = false;
  choose.disabled = start.disabled = limit.disabled = true;
  stopButton.disabled = false;
  try {
    await navigator.locks.request("continuity", {ifAvailable:true}, async lock => {
      if (!lock) throw Error("Another queue is running.");
      const pendingJobs = jobs.filter(pending);
      const threads = new Set([...new Set(pendingJobs.map(job => job.thread))].slice(0, limit.valueAsNumber));
      const batch = pendingJobs.filter(job => threads.has(job.thread));
      progress.max = batch.length;
      progress.value = 0;
      for (const job of batch) {
        if (stopping) break;
        statusLine.textContent = "Sending message " + (progress.value + 1) + " of " + batch.length;
        await send(job);
        progress.value++;
      }
      statusLine.textContent = progress.value + " messages acknowledged. Check the replies. Choose the folder again to continue.";
    });
    const controller = await chrome.tabs.getCurrent();
    if (controller) await chrome.tabs.update(controller.id, {active:true});
  } catch (error) {
    statusLine.textContent = "Paused. " + error.message + " Check the chat before retrying. Use --reconcile to review interrupted sends.";
  } finally {
    stopButton.disabled = true;
    choose.disabled = limit.disabled = false;
  }
};

if (!tabId) {
  choose.disabled = true;
  statusLine.textContent = "Click the extension from your signed-in ChatGPT tab.";
}
