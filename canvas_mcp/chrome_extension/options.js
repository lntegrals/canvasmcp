const form = document.querySelector("form");
const originField = document.getElementById("origin");
const codeField = document.getElementById("code");
const status = document.getElementById("status");

chrome.storage.local.get("canvas").then(({canvas}) => {
  if (canvas) {
    originField.value = canvas.origin;
    status.textContent = "Paired. Keep a signed-in Canvas tab open.";
  }
});

function exchange(origin, code) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket("ws://127.0.0.1:47937");
    const timer = setTimeout(() => {
      socket.close();
      reject(new Error("Canvas MCP did not answer. Run the setup command again."));
    }, 5000);
    socket.onopen = () => socket.send(JSON.stringify({role: "pair", origin, key: code}));
    socket.onerror = () => {
      clearTimeout(timer);
      reject(new Error("Canvas MCP did not answer. Run the setup command again."));
    };
    socket.onmessage = (event) => {
      clearTimeout(timer);
      socket.close();
      try {
        const result = JSON.parse(event.data);
        if (!/^[a-f0-9]{64}$/.test(result.key || "")) {
          throw new Error(result.error || "Canvas MCP pairing failed.");
        }
        resolve(result.key);
      } catch (error) {
        reject(error);
      }
    };
  });
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    const address = new URL(originField.value);
    const code = codeField.value.trim().toLowerCase();
    if (address.protocol !== "https:" || address.username || address.password ||
        address.pathname !== "/" || address.search || address.hash || !/^[a-f0-9]{16}$/.test(code)) {
      throw new Error("Enter the Canvas HTTPS origin and a valid pairing code.");
    }
    const origin = address.origin;
    const match = "https://" + address.hostname + "/*";
    if (!await chrome.permissions.request({origins: [match]})) {
      throw new Error("Allow the Canvas site to finish pairing.");
    }
    const prior = (await chrome.storage.local.get("canvas")).canvas;
    const key = await exchange(origin, code);
    await chrome.storage.local.set({canvas: {origin, key}});
    if (prior && new URL(prior.origin).hostname !== address.hostname) {
      await chrome.permissions.remove({origins: ["https://" + new URL(prior.origin).hostname + "/*"]});
    }
    codeField.value = "";
    status.textContent = "Paired. Keep a signed-in Canvas tab open.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
