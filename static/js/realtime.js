(() => {
  const delays = [1000, 2000, 5000, 10000];
  const liveSelector = "[data-live-topics]";
  const presence = document.querySelector("[data-presence-topic]");
  if (!window.htmx || !window.WebSocket) return;

  const topics = new Set();
  for (const fragment of document.querySelectorAll(liveSelector)) {
    for (const topic of fragment.dataset.liveTopics.split(" ")) topics.add(topic);
  }
  if (presence) topics.add(presence.dataset.presenceTopic);
  if (!topics.size) return;

  // This tab's id, sent with every htmx request (apps/realtime/origin.py). A change
  // notice that names it came from this tab: the fragment that made the change has
  // already drawn it, so it skips that refresh (other fragments still refresh).
  const clientId = window.crypto?.randomUUID?.() ||
    `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  const OWN_WINDOW = 5000;
  const ownWriteAt = new WeakMap();
  let ownNoticeAt = 0;

  function renderPresence(people) {
    const list = presence.querySelector("[data-presence-people]");
    const avatars = people.map(({name, editing, attendance}) => {
      const label = attendance ? presence.dataset.attendanceLabel : presence.dataset.editingLabel;
      const item = document.createElement("li");
      const avatar = document.createElement("span");
      const initials = name.trim().split(/\s+/).slice(0, 2).map(word => [...word][0]);
      avatar.className = "avatar avatar-sm";
      avatar.textContent = initials.join("").toUpperCase();
      avatar.title = editing ? `${name} ${label}` : name;
      avatar.setAttribute("role", "img");
      avatar.setAttribute("aria-label", avatar.title);
      item.append(avatar);
      return item;
    });
    list.replaceChildren(...avatars);
    presence.hidden = !avatars.length;
  }

  const editingArea = document.querySelector("[data-realtime-edit]")?.dataset.realtimeEdit;
  let editing = false;
  let presenceSocket;
  let stopped = false;
  const sockets = new Set();
  const intentionalCloses = new WeakSet();
  const retryTimers = new Set();
  const pendingWrites = new WeakMap();

  function announceEditing() {
    const focused = document.activeElement;
    const isEditing = Boolean(focused?.closest("[data-realtime-edit]") &&
      focused.matches("input, textarea, select, [contenteditable=true], button, [role=menuitem]") &&
      !focused.matches("[data-live-refresh]"));
    if (isEditing === editing) return;
    editing = isEditing;
    if (presenceSocket?.readyState === WebSocket.OPEN) {
      sendPresence(presenceSocket, editing ? "editing" : "viewing");
    }
  }

  function sendPresence(socket, action) {
    socket.send(JSON.stringify({action, area: editingArea}));
  }

  function connect(topic, attempt = 0, previouslyConnected = false) {
    if (stopped) return;
    const participates = presence?.dataset.presenceTopic === topic;
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(`${scheme}//${location.host}/ws/realtime/${topic}/`);
    sockets.add(socket);
    let heartbeat;
    let opened = false;
    const send = action => socket.send(JSON.stringify({action}));

    socket.addEventListener("open", () => {
      opened = true;
      if (participates) {
        presenceSocket = socket;
        sendPresence(socket, editing ? "editing" : "join");
      }
      if (previouslyConnected) htmx.trigger(document.body, `realtime:${topic}`);
      heartbeat = setInterval(() => {
        if (socket.readyState === WebSocket.OPEN) send("ping");
      }, 25000);
    });
    socket.addEventListener("message", event => {
      const message = JSON.parse(event.data);
      if (message.type === "changed" && message.topic === topic) {
        // Someone else's change always refreshes (or shows the notice) as before.
        ownNoticeAt = message.origin && message.origin === clientId ? Date.now() : 0;
        htmx.trigger(document.body, `realtime:${topic}`);
      } else if (message.type === "presence" && participates) {
        renderPresence(message.people);
      }
    });
    socket.addEventListener("close", event => {
      sockets.delete(socket);
      clearInterval(heartbeat);
      if (presenceSocket === socket) {
        presenceSocket = undefined;
        renderPresence([]);
      }
      if (stopped || intentionalCloses.has(socket) || event.code === 4403) return;
      const step = opened ? 0 : attempt;
      const retry = setTimeout(() => {
        retryTimers.delete(retry);
        connect(topic, step + 1, opened || previouslyConnected);
      }, delays[Math.min(step, delays.length - 1)]);
      retryTimers.add(retry);
    });
  }

  function deferRefresh(fragment, manual) {
    const focused = document.activeElement;
    const busy = fragment.contains(focused) && !(manual && focused.matches("[data-live-refresh]"));
    if (!pendingWrites.get(fragment) && !busy) {
      return false;
    }
    fragment.querySelector("[data-live-notice]").hidden = false;
    return true;
  }

  const liveRequests = new WeakMap();
  const writes = new WeakMap();
  document.body.addEventListener("htmx:configRequest", event => {
    event.detail.headers["X-CRM-Client"] = clientId;
    if (event.detail.elt.matches(liveSelector)) event.detail.headers["X-CRM-Live"] = "1";
  });
  document.body.addEventListener("htmx:beforeRequest", event => {
    const {elt, requestConfig, xhr} = event.detail;
    const fragment = elt.closest(liveSelector);
    if (!fragment) return;
    if (elt === fragment) {
      const manual = requestConfig.triggeringEvent?.type === "realtime-refresh";
      const now = Date.now();
      if (!manual && now - ownNoticeAt < OWN_WINDOW && now - (ownWriteAt.get(fragment) || 0) < OWN_WINDOW) {
        event.preventDefault(); // our own change, already on screen
        return;
      }
      if (deferRefresh(fragment, manual)) event.preventDefault();
      else liveRequests.set(xhr, {fragment, manual});
    } else if (requestConfig.verb !== "get") {
      writes.set(xhr, fragment);
      pendingWrites.set(fragment, (pendingWrites.get(fragment) || 0) + 1);
      ownWriteAt.set(fragment, Date.now()); // the notice may arrive before the answer
    }
  });
  document.body.addEventListener("htmx:afterRequest", event => {
    const fragment = writes.get(event.detail.xhr);
    if (fragment) {
      pendingWrites.set(fragment, pendingWrites.get(fragment) - 1);
      ownWriteAt.set(fragment, Date.now());
    }
  });
  document.body.addEventListener("htmx:beforeSwap", event => {
    const request = liveRequests.get(event.detail.xhr);
    if (request && deferRefresh(request.fragment, request.manual)) event.preventDefault();
  });
  document.body.addEventListener("click", event => {
    const button = event.target.closest("[data-live-refresh]");
    if (button) {
      button.focus();
      htmx.trigger(button.closest(liveSelector), "realtime-refresh");
    }
  });
  document.addEventListener("focusin", announceEditing);
  document.addEventListener("focusout", () => setTimeout(announceEditing, 0));
  window.addEventListener("pagehide", () => {
    stopped = true;
    for (const retry of retryTimers) clearTimeout(retry);
    retryTimers.clear();
    for (const socket of sockets) {
      intentionalCloses.add(socket);
      socket.close();
    }
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) {
      stopped = false;
      for (const topic of topics) connect(topic, 0, true);
    }
  });
  for (const topic of topics) connect(topic);
})();
