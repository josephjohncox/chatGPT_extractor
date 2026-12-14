const tabId = Number(new URL(location.href).searchParams.get("tab"));
const home = "https://chatgpt.com/";
const chatUrl = /^https:\/\/chatgpt\.com\/c\/[\w-]+$/;
const choose = document.querySelector("#choose");
const check = document.querySelector("#check");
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

async function assertCurrent() {
  if (await readJournal() !== journalText) throw Error("Receipts changed. Stop other runners and reopen the queue.");
  if ((await getFile("fast.json")).lastModified !== queueFile.lastModified) throw Error("Queue changed. Reopen it.");
}

async function save(keys, value) {
  await assertCurrent();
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

let phase = "";
let started = 0;

function updateStatus() {
  const elapsed = Math.floor((Date.now() - started) / 1000);
  statusLine.textContent = "Message " + (progress.value + 1) + " of " + progress.max +
    " · " + phase + " · " + elapsed + "s" + (stopping ? " · Stopping after this message" : "");
}

function stage(name) {
  phase = name;
  started = Date.now();
  updateStatus();
}

async function bounded(work, seconds) {
  let timer;
  try {
    return await Promise.race([work, new Promise((_, reject) => {
      timer = setTimeout(() => reject(Error("Timed out during " + phase + ".")), seconds * 1000);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

async function attachController() {
  const [injection] = await bounded(chrome.scripting.executeScript({target:{tabId}, files:["page.js"]}), 15);
  const target = {tabId, documentIds:[injection.documentId]};
  return async (action, data) => {
    const timeout = {ready:50, prepare:315, submit:315}[action] || 30;
    const [reply] = await bounded(chrome.scripting.executeScript({
      target, args:[action, data],
      func: async (action, data) => {
        try {
          return {result:await globalThis.continuity(action, data)};
        } catch (error) {
          return {error:error.message};
        }
      }
    }), timeout);
    if (!reply?.result?.result) throw Error(reply?.result?.error || "Chat tab changed.");
    return reply.result.result;
  };
}

async function openChat(url) {
  stage("Checking the original ChatGPT tab");
  const before = await chrome.tabs.get(tabId);
  if (!before.url?.startsWith(home)) throw Error("Launch Continuity from a signed-in ChatGPT tab.");
  await chrome.tabs.update(tabId, {active:true});
  await chrome.windows.update(before.windowId, {focused:true});
  let run = await attachController();
  const label = "Message " + (progress.value + 1) + " of " + progress.max;
  await run("ready", {url:before.url, label});
  if (before.url === url) return run;
  stage("Opening the destination chat");
  await run("status", phase);
  await chrome.tabs.update(tabId, {url, active:true});
  const deadline = Date.now() + 45000;
  while (Date.now() < deadline) {
    await sleep(300);
    const tab = await chrome.tabs.get(tabId);
    if (!tab.pendingUrl && tab.url === url) {
      run = await attachController();
      await run("ready", {url,label});
      return run;
    }
  }
  throw Error("Unable to open the expected chat. Check the account and tab.");
}

async function verifiedBytes(descriptor, thread) {
  if (!descriptor.path.startsWith(thread + "/")) throw Error("File is outside the current thread.");
  const file = await bounded(getFile(descriptor.path), 20);
  const bytes = new Uint8Array(await bounded(file.arrayBuffer(), 60));
  const hash = new Uint8Array(await bounded(crypto.subtle.digest("SHA-256", bytes), 60));
  const hex = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
  if (hex !== descriptor.sha256) throw Error("Staged file changed. Restage before sending.");
  return {file, bytes};
}

async function transfer(run, descriptor, thread) {
  const {file, bytes} = await verifiedBytes(descriptor, thread);
  for (let offset = 0; offset < bytes.length; offset += 524288) {
    if (offset % (8 * 1024 * 1024) === 0) await run("status", phase + " · " + Math.floor(100 * offset / bytes.length) + "%");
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
  stage("Checking queue and receipts");
  await bounded(assertCurrent(), 15);
  const run = await openChat(url);
  for (const [index,file] of job.files.entries()) {
    stage("Checking file " + (index + 1) + " of " + job.files.length);
    await run("status", phase);
    await transfer(run, file, job.thread);
  }
  const marker = "Receipt" + crypto.randomUUID().replaceAll("-", "");
  const prompt = job.prompt + "\n\nOnly if you successfully read the supplied files and completed this step, end your answer with this exact plain text on its own line: " + marker;
  stage("Uploading attachments and inserting the prompt");
  await bounded(assertCurrent(), 15);
  await run("prepare", {url, prompt, marker});
  await bounded(save(job.keys, null), 30);
  stage("Sending and waiting for ChatGPT");
  const result = await run("submit", {url, marker});
  if (!chatUrl.test(result) || (job.opening && Object.values(journal).includes(result))) {
    throw Error("Unexpected or duplicate destination URL.");
  }
  stage("Recording the chat URL");
  await bounded(save(job.keys, result), 30);
  await run("status", "Reply confirmed").catch(() => {});
}

function refreshSummary() {
  const remaining = jobs.filter(pending);
  const count = new Set(remaining.map(job => job.thread)).size;
  const files = remaining.reduce((sum, job) => sum + job.files.length, 0);
  summary.textContent = root.name + "\n" + count + " threads · " + remaining.length + " messages · " + files + " files pending";
  check.disabled = start.disabled = !count;
}

check.onclick = async () => {
  choose.disabled = check.disabled = start.disabled = true;
  try {
    await navigator.locks.request("continuity", {ifAvailable:true}, async lock => {
      if (!lock) throw Error("Another queue is running.");
      phase = "checking the queue";
      statusLine.textContent = "Checking receipts and the next upload…";
      await bounded(assertCurrent(), 15);
      const next = jobs.find(pending);
      if (!next) throw Error("Queue complete.");
      for (const [i,file] of next.files.entries()) {
        statusLine.textContent = "Verifying file " + (i + 1) + " of " + next.files.length;
        await verifiedBytes(file, next.thread);
      }
      phase = "checking ChatGPT";
      statusLine.textContent = "Checking the ChatGPT composer…";
      const tab = await chrome.tabs.get(tabId);
      if (!tab.url?.startsWith(home)) throw Error("Reopen Continuity from ChatGPT.");
      const run = await attachController();
      const report = await run("inspect", tab.url);
      statusLine.textContent = "Queue and files verified. " + report;
    });
  } catch (error) {
    statusLine.textContent = "Check failed. " + error.message;
  } finally {
    choose.disabled = check.disabled = start.disabled = false;
  }
};

choose.onclick = async () => {
  check.disabled = start.disabled = true;
  choose.disabled = true;
  try {
    statusLine.textContent = "Waiting for a folder";
    root = await window.showDirectoryPicker({mode:"readwrite"});
    statusLine.textContent = "Checking queue and receipts";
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
    refreshSummary();
    progress.value = 0;
  } catch (error) {
    statusLine.textContent = error.message;
  } finally {
    choose.disabled = false;
  }
};

stopButton.onclick = () => {
  stopping = true;
  statusLine.textContent = "Stopping after the current message.";
};

chrome.runtime.onMessage.addListener((message, sender) => {
  if (sender.tab?.id === tabId && message.action === "show-controller") {
    chrome.windows.getCurrent().then(win => chrome.windows.update(win.id, {focused:true}));
  }
});

start.onclick = async () => {
  if (!limit.reportValidity() || !limit.valueAsNumber) return;
  stopping = false;
  choose.disabled = check.disabled = start.disabled = limit.disabled = true;
  stopButton.disabled = false;
  const tick = setInterval(updateStatus, 1000);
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
        await send(job);
        progress.value++;
      }
      refreshSummary();
      statusLine.textContent = progress.value + " messages acknowledged. " + (start.disabled ? "Queue complete." : "Ready for the next batch.");
    });
  } catch (error) {
    clearInterval(tick);
    const interrupted = jobs.some(job => job.keys.some(key => journal[key] === null));
    statusLine.textContent = "Paused during " + phase + ". " + error.message +
      (interrupted ? " Check history and run continuity:threads -- --reconcile." : " Reopen the folder to retry.");
    await bounded(chrome.scripting.executeScript({
      target:{tabId}, func:() => globalThis.continuity?.("status","Paused · open controls for details")
    }), 3).catch(() => {});
  } finally {
    clearInterval(tick);
    stopButton.disabled = true;
    choose.disabled = limit.disabled = false;
    const controller = await chrome.windows.getCurrent();
    await chrome.windows.update(controller.id, {focused:true});
  }
};

if (!tabId) {
  choose.disabled = true;
  statusLine.textContent = "Click the extension from your signed-in ChatGPT tab.";
}
