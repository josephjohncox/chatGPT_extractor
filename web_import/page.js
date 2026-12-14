// Runs only in the isolated world of the ChatGPT tab selected by the user.
globalThis.continuityCleanup?.();
globalThis.continuity = (() => {
  const panel = document.createElement("div");
  panel.style.cssText = "position:fixed;right:18px;top:68px;z-index:2147483647";
  const shadow = panel.attachShadow({mode:"closed"});
  const controls = document.createElement("button");
  controls.style.cssText = "font:14px/1.5 system-ui;background:#123c39;color:white;text-align:left;border:1px solid #628b84;border-radius:14px;padding:12px 18px;box-shadow:0 6px 25px #0003;cursor:pointer;white-space:pre-wrap;max-width:340px";
  controls.title = "Show Continuity controls";
  controls.onclick = () => chrome.runtime.sendMessage({action:"show-controller"}).catch(() => panel.remove());
  shadow.append(controls);

  let label = "";
  let timer;
  function status(message) {
    if (!panel.isConnected) document.documentElement.append(panel);
    clearInterval(timer);
    const start = Date.now();
    const draw = () => {
      controls.textContent = "Continuity · " + label + "\n" + message + " · " +
        Math.floor((Date.now()-start)/1000) + "s\nOpen controls ↗";
    };
    draw();
    if (message.startsWith("Paused") || message === "Reply confirmed") {
      timer = setTimeout(() => panel.remove(), 8000);
    } else {
      timer = setInterval(draw, 1000);
    }
  }
  globalThis.continuityCleanup = () => {
    clearInterval(timer);
    panel.remove();
  };
  const files = [];
  let chunks = [];
  const composer = () => document.querySelector('#prompt-textarea, [data-testid="composer-text-input"][contenteditable="true"], form textarea[placeholder]');
  const text = el => (el?.value || el?.innerText || "").trim();
  const send = () => document.querySelector('button[data-testid="send-button"], button[aria-label="Send prompt"]');
  const stop = () => document.querySelector('button[data-testid="stop-button"], button[aria-label="Stop streaming"]');
  const errors = () => [...document.querySelectorAll('[role="alert"],[data-testid="error-message"]')]
    .some(el => el.getClientRects().length && text(el));
  const scope = () => composer()?.closest('form, [data-type="unified-composer"], [data-testid="composer"], #thread-bottom-container');
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

  async function wait(check, timeout, problem) {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      if (errors()) throw Error("ChatGPT displayed an alert. Inspect the chat tab.");
      const result = check();
      if (result) return result;
      await sleep(500);
    }
    throw Error(problem);
  }

  function assertChat(url) {
    if (location.href !== url || document.querySelector('[data-testid="login-button"]')) {
      throw Error("Unexpected chat or sign-in screen.");
    }
  }

  function checkComposer() {
    const input = composer();
    if (!input || !(input.isContentEditable || input.tagName === "TEXTAREA")) {
      throw Error("No editable chat composer found. Open a new saved chat.");
    }
    if (stop()) throw Error("A response is still generating.");
    if (text(input)) throw Error("The chat has an unsent draft.");
    if (!scope()) throw Error("Composer found, but its upload area was not recognized.");
    if (scope().querySelector('[data-testid*="remove-file"]')) throw Error("A file is already attached.");
    if (errors()) throw Error("Check the alert on the ChatGPT page.");
  }

  function filePicker() {
    return scope()?.querySelector('input[type="file"]:not([accept^="image"])') ||
      document.querySelector('input#upload-files, input[type="file"][multiple]:not([accept])');
  }

  return async function run(action, data) {
    if (action === "inspect") {
      assertChat(data);
      checkComposer();
      return filePicker() ? "Empty composer and file picker detected." :
        "Empty composer detected. File picker absent, so the runner will try paste.";
    }
    if (action === "status") status(data);
    if (action === "ready") {
      label = data.label;
      status("Waiting for the chat composer");
      assertChat(data.url);
      await wait(() => composer()?.isContentEditable || composer()?.tagName === "TEXTAREA",
        45000, "Chat composer unavailable.");
      assertChat(data.url);
      checkComposer();
    }
    if (action === "chunk") {
      chunks.push(Uint8Array.from(atob(data), c => c.charCodeAt(0)));
    }
    if (action === "file") {
      const file = new File(chunks, data.name, {type: data.type});
      chunks = [];
      if (file.size !== data.size) throw Error("Incomplete file transfer.");
      files.push(file);
    }
    if (action === "prepare") {
      assertChat(data.url);
      checkComposer();
      const input = composer();
      if (!files.length) throw Error("Composer changed or files missing.");
      status("Uploading " + files.length + " file(s)");
      const transfer = new DataTransfer();
      for (const file of files) transfer.items.add(file);
      const picker = filePicker();
      if (picker && (picker.multiple || files.length === 1)) {
        picker.files = transfer.files;
        picker.dispatchEvent(new Event("change", {bubbles:true}));
      } else {
        input.dispatchEvent(new ClipboardEvent("paste", {clipboardData:transfer, bubbles:true, cancelable:true}));
      }
      const uploaded = () => {
        const box = scope();
        if (!box || box.querySelector('[role="progressbar"], [aria-busy="true"]')) return false;
        const names = [...box.querySelectorAll("[title],[alt],[aria-label]")].flatMap(el => [el.title, el.alt, el.getAttribute("aria-label")]);
        return files.every(file => box.innerText.includes(file.name) || names.includes(file.name));
      };
      await wait(uploaded, 120000, "Could not confirm each filename. Check attachments in the chat.");
      if (text(composer())) throw Error("Unexpected draft in composer.");
      status("Inserting prompt and waiting for Send");
      composer().focus();
      if (!document.execCommand("insertText", false, data.prompt)) throw Error("Prompt insertion failed.");
      await wait(() => uploaded() && text(composer()).includes(data.marker) && send() && !send().disabled,
        180000, "Send did not become available. Check the upload.");
      assertChat(data.url);
    }
    if (action === "submit") {
      assertChat(data.url);
      if (!text(composer()).includes(data.marker) || !send() || send().disabled || errors()) {
        throw Error("Draft changed before sending.");
      }
      status("Waiting for the reply and receipt");
      const replies = () => document.querySelectorAll('[data-message-author-role="assistant"]');
      const previous = text(replies()[replies().length - 1]);
      let idleSince = 0;
      let lastText = "";
      send().click();
      files.length = 0;
      return await wait(() => {
        const messages = replies();
        const answer = text(messages[messages.length - 1]);
        if (stop() || !answer || answer === previous) {
          idleSince = 0;
          return false;
        }
        if (!answer.split("\n").some(line => line.trim() === data.marker)) {
          if (!idleSince || lastText !== answer) idleSince = Date.now();
          lastText = answer;
          if (Date.now() - idleSince > 20000) {
            throw Error("The reply stopped without a receipt. Verify the chat before retrying.");
          }
          return false;
        }
        if (!/^https:\/\/chatgpt\.com\/c\/[\w-]+$/.test(location.href)) return false;
        if (data.url !== "https://chatgpt.com/" && location.href !== data.url) throw Error("Chat changed.");
        return location.href;
      }, 300000, "No completion marker. Check the reply before resuming.");
    }
    return true;
  };
})();

void 0;
