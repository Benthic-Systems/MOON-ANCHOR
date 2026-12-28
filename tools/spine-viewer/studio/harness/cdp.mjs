import { spawn } from "node:child_process";
import { createServer } from "node:net";

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

function connect(ws) {
  let nextId = 1;
  const pending = new Map();
  const listeners = new Map();
  ws.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      if (message.error) reject(new Error(JSON.stringify(message.error)));
      else resolve(message.result);
      return;
    }
    if (message.method) for (const handler of listeners.get(message.method) ?? []) handler(message.params);
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  send.on = (method, handler) => {
    if (!listeners.has(method)) listeners.set(method, []);
    listeners.get(method).push(handler);
  };
  return send;
}

const DEFAULT_CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";

async function openBrowser({ chrome = process.env.CHROME_PATH ?? DEFAULT_CHROME, url, profile }) {
  const port = await freePort();
  const child = spawn(chrome, [
    "--headless=new", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-extensions", "--user-data-dir=" + profile,
    "--remote-debugging-port=" + port, "about:blank",
  ], { stdio: ["ignore", "ignore", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (chunk) => { stderr += chunk.toString(); });
  const deadline = Date.now() + 30000;
  let page = null;
  let endpointUp = false;
  while (Date.now() < deadline) {
    try {
      const response = await fetch("http://127.0.0.1:" + port + "/json/list");
      if (response.ok) {
        endpointUp = true;
        // The endpoint can answer before the initial page target exists.
        page = (await response.json()).find((target) => target.type === "page") ?? null;
        if (page) break;
      }
    } catch { /* not up yet */ }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  if (!endpointUp) {
    child.kill();
    throw new Error("Chrome DevTools endpoint did not start: " + stderr.slice(-500));
  }
  if (!page) { child.kill(); throw new Error("no page target"); }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  const send = connect(ws);
  await send("Page.enable");
  await send("Runtime.enable");
  if (url) await send("Page.navigate", { url });
  const close = async () => {
    ws.close();
    child.kill();
    await new Promise((resolve) => child.once("exit", resolve));
  };
  return { send, close };
}

/**
 * Drive one page in headless Chrome over CDP, poll until the page publishes
 * window.__SMOKE__, and return it. Avoids virtual-time races with async work
 * such as image decoding.
 */
export async function runPage({
  chrome = process.env.CHROME_PATH ?? DEFAULT_CHROME,
  url,
  profile,
  timeoutMs = 240000,
  pollMs = 250,
} = {}) {
  const { send, close } = await openBrowser({ chrome, url, profile });
  const deadline = Date.now() + timeoutMs;
  try {
    let last = "";
    while (Date.now() < deadline) {
      const result = await send("Runtime.evaluate", {
        expression: "(() => { const el = document.getElementById('result'); return window.__SMOKE__ ? JSON.stringify(window.__SMOKE__) : (el ? el.textContent : 'no-result'); })()",
        returnByValue: true,
      }).catch(() => null);
      const value = result?.result?.value ?? "";
      if (value) last = value;
      if (value.startsWith("{")) return JSON.parse(value);
      await new Promise((resolve) => setTimeout(resolve, pollMs));
    }
    throw new Error("timed out waiting for result; last state: " + last);
  } finally {
    await close();
  }
}

/**
 * Open one page, wait for a readiness expression, then run an async callback
 * with `evaluate` and raw `send` helpers. Used by the interactive Studio tests
 * (DOM geometry, controls, capture, leaks, performance).
 */
export async function withPage({
  chrome = process.env.CHROME_PATH ?? DEFAULT_CHROME,
  url,
  profile,
  timeoutMs = 120000,
  readyExpression = "true",
  pollMs = 100,
}, fn) {
  const { send, close } = await openBrowser({ chrome, url, profile });
  const deadline = Date.now() + timeoutMs;
  const evaluate = async (expression, { awaitPromise = true } = {}) => {
    const result = await send("Runtime.evaluate", {
      expression, awaitPromise, returnByValue: true, userGesture: true,
    });
    if (result.exceptionDetails) {
      const details = result.exceptionDetails;
      throw new Error(details.exception?.description ?? details.text ?? "evaluation failed");
    }
    return result.result.value;
  };
  try {
    let lastError = null;
    let ready = false;
    while (Date.now() < deadline) {
      try {
        if (await evaluate(readyExpression)) { ready = true; break; }
        lastError = null;
      } catch (error) {
        lastError = error; // page may still be loading
      }
      await new Promise((resolve) => setTimeout(resolve, pollMs));
    }
    if (!ready) throw new Error("timed out waiting for ready expression: " + readyExpression + (lastError ? " (" + lastError.message + ")" : ""));
    // Callback errors must propagate unchanged (never be retried as readiness).
    return await fn({ send, evaluate });
  } finally {
    await close();
  }
}