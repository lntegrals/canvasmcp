let socket;
let heartbeat;

async function readInCanvas(origin, path) {
  if (location.origin !== origin) return {error: "The Canvas tab navigated away."};
  const target = new URL(path, origin);
  if (target.origin !== origin || !target.pathname.startsWith("/api/v1/")) {
    return {error: "The requested URL is not on the configured Canvas API."};
  }
  try {
    const response = await fetch(target.href, {
      method: "GET", credentials: "same-origin", redirect: "manual",
      headers: {Accept: "application/json+canvas-string-ids", "X-Requested-With": "XMLHttpRequest"},
      signal: AbortSignal.timeout(17000),
    });
    if (response.type === "opaqueredirect") return {error: "Sign in to Canvas in this Chrome profile."};
    const type = response.headers.get("Content-Type") || "";
    if (!type.toLowerCase().includes("json")) {
      if (!response.ok) return {status: response.status, body: {}};
      return {error: "Canvas did not return JSON. Check your sign-in."};
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const parts = [];
    let size = 0;
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > 8 * 1024 * 1024) {
          await reader.cancel();
          return {error: "The Canvas response exceeded 8 MiB."};
        }
        parts.push(decoder.decode(value, {stream: true}));
      }
    } finally {
      reader.releaseLock();
    }
    parts.push(decoder.decode());
    const body = JSON.parse(parts.join(""));
    return {status: response.status, body, link: response.headers.get("Link") || undefined};
  } catch {
    return {error: "Chrome could not read Canvas. Confirm you are signed in and try again."};
  }
}

async function answer(connection, origin, request) {
  if (!request || !/^[a-f0-9]{32}$/.test(request.id) || typeof request.path !== "string") return;
  let response;
  try {
    const match = "https://" + new URL(origin).hostname + "/*";
    const tabs = (await chrome.tabs.query({url: match}))
      .filter(tab => tab.url && new URL(tab.url).origin === origin);
    const tab = tabs.find(candidate => candidate.active) || tabs[0];
    if (tab?.id == null) {
      response = {error: "Open a signed-in Canvas tab in Chrome."};
    } else {
      const [{result}] = await chrome.scripting.executeScript({
        target: {tabId: tab.id}, func: readInCanvas, args: [origin, request.path],
      });
      response = result;
    }
  } catch {
    response = {error: "Canvas MCP could not access the Canvas tab. Check the extension's site access."};
  }
  if (connection.readyState === WebSocket.OPEN) {
    connection.send(JSON.stringify({id: request.id, ...response}));
  }
}

async function connect() {
  const {canvas} = await chrome.storage.local.get("canvas");
  if (!canvas || socket) return;
  const connection = new WebSocket("ws://127.0.0.1:47937");
  socket = connection;
  connection.onopen = () => {
    connection.send(JSON.stringify({role: "extension", origin: canvas.origin, key: canvas.key}));
    heartbeat = setInterval(() => {
      if (connection.readyState === WebSocket.OPEN) connection.send("{}");
    }, 15000);
  };
  connection.onmessage = (event) => {
    try {
      const message = JSON.parse(event.data);
      if (message.error) connection.close();
      else void answer(connection, canvas.origin, message);
    } catch {
      connection.close();
    }
  };
  connection.onclose = () => {
    clearInterval(heartbeat);
    if (socket === connection) socket = undefined;
  };
}

chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());
chrome.runtime.onStartup.addListener(() => void connect());
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes.canvas) return;
  if (socket) socket.close();
  setTimeout(() => void connect(), 500);
});
chrome.alarms.onAlarm.addListener(({name}) => {
  if (name === "canvas-mcp") void connect();
});
chrome.alarms.create("canvas-mcp", {periodInMinutes: 0.5});
setInterval(() => void connect(), 3000);
void connect();
