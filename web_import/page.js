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
  const area = '[data-type="unified-composer"], [data-testid="composer"], #thread-bottom-container, #composer-background';
  const prompt = '#prompt-textarea, [data-testid="composer-text-input"]';
  const visible = el => el.getClientRects().length && el.checkVisibility({visibilityProperty:true, opacityProperty:true}) &&
    !el.closest('[hidden], [inert], [aria-hidden="true"]');

  function composer() {
    // ChatGPT can leave a hidden textarea or put the prompt ID on a wrapper.
    // Re-resolve on each check because hydration and uploads can swap editors.
    const editors = [...document.querySelectorAll("textarea, [contenteditable]")].filter(el => {
      if (el.matches(':disabled, [readonly], [aria-disabled="true"], [aria-readonly="true"]')) return false;
      if (el.tagName !== "TEXTAREA" && (!el.isContentEditable || el.parentElement?.isContentEditable)) return false;
      return visible(el);
    });
    const named = editors.filter(el => el.closest(prompt));
    const candidates = named.length ? named : editors.filter(el =>
      !el.closest('aside, nav, [role="dialog"], [data-message-author-role]') &&
      (el.closest(area) || (el.closest("form") &&
        el.matches('.ProseMirror, [role="textbox"], [data-lexical-editor], textarea[placeholder]'))));
    if (candidates.length > 1) throw Error("Multiple chat editors visible. Close other editors and retry.");
    return candidates[0];
  }

  const text = el => (el?.value ?? el?.innerText ?? "").trim();
  function scope() {
    const editor = composer();
    return editor?.closest("form") || editor?.closest(area);
  }
  function send() {
    const selector = 'button[data-testid="send-button"], button[aria-label="Send prompt"]';
    const buttons = [...document.querySelectorAll(selector)].filter(visible);
    if (buttons.length === 1) return buttons[0];
    const box = scope();
    return buttons.find(button => box?.contains(button));
  }
  const stop = () => [...document.querySelectorAll('button[data-testid="stop-button"], button[aria-label="Stop streaming"]')].find(visible);
  const errors = () => [...document.querySelectorAll('[role="alert"],[data-testid="error-message"]')]
    .some(el => el.getClientRects().length && text(el));
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

  async function wait(check, timeout, problem) {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      if (errors()) throw Error("ChatGPT displayed an alert. Inspect the chat tab.");
      const result = check();
      if (result) return result;
      await sleep(500);
    }
    throw Error(typeof problem === 'function' ? problem() : problem);
  }

  function assertChat(url) {
    if (location.href !== url || document.querySelector('[data-testid="login-button"]')) {
      throw Error("Unexpected chat or sign-in screen.");
    }
  }

  function composerProblem() {
    const editors = [...document.querySelectorAll("textarea, [contenteditable]")].filter(visible);
    return "No writable chat composer detected. Visible editor candidates: " + editors.length +
      ". Prompt container: " + (document.querySelector(prompt) ? "present" : "absent") +
      ". Reload the ChatGPT tab and run Check setup.";
  }

  function checkComposer() {
    const input = composer();
    if (!input) throw Error(composerProblem());
    if (stop()) throw Error("A response is still generating.");
    if (text(input)) throw Error("The chat has an unsent draft.");
    if (!scope()) throw Error("Composer found, but its upload area was not recognized.");
    if (scope().querySelector('[data-testid*="remove-file"]')) throw Error("A file is already attached.");
    if (errors()) throw Error("Check the alert on the ChatGPT page.");
    return input;
  }

  function filePicker() {
    return scope()?.querySelector('input[type="file"]:not([accept^="image"])') ||
      document.querySelector('input#upload-files, input[type="file"][multiple]:not([accept])');
  }

  return async function run(action, data) {
    if (action === "inspect") {
      assertChat(data);
      const input = checkComposer();
      const kind = input.tagName === "TEXTAREA" ? "textarea" : "rich text";
      return "Empty composer (" + kind + "). " + (filePicker() ? "File picker detected." :
        "File picker absent, so the runner will try paste.");
    }
    if (action === "status") status(data);
    if (action === "ready") {
      label = data.label;
      status("Waiting for the chat composer");
      assertChat(data.url);
      await wait(() => {
        assertChat(data.url);
        return composer();
      }, 15000, composerProblem);
      checkComposer();
      status("Chat composer ready");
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
      const input = checkComposer();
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
      assertChat(data.url);
      const editor = composer();
      if (!editor || text(editor)) throw Error("Composer missing or draft changed after upload.");
      status("Inserting prompt and waiting for Send");
      editor.focus();
      if (document.activeElement !== editor) throw Error("Chat editor could not receive focus.");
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
