const byId = (id) => document.getElementById(id);
const status = byId("status");
const form = byId("connect");
const talk = byId("talk");
const reply = byId("reply");
const enableAudio = byId("enable-audio");
const replayAudio = byId("replay-audio");
const enableReplay = byId("enable-replay");
const screenStatus = byId("screen-status");
const conversation = byId("conversation");
const phase = byId("phase");
const issue = byId("issue");
const issueDetail = byId("issue-detail");
let current = null;

const codeFromLink = new URLSearchParams(location.hash.slice(1)).get("code");
if (codeFromLink) {
  byId("code").value = codeFromLink;
  history.replaceState(null, "", location.pathname);
}

function signal(call, type, values = {}) {
  if (call.socket?.readyState === WebSocket.OPEN) call.socket.send(JSON.stringify({ type, ...values }));
}

function showIssue(label, text) {
  issue.textContent = label;
  issueDetail.textContent = text;
  issue.hidden = false;
}

function showPhase(call, text) {
  if (/^microphone dropout\b/i.test(text)) {
    showIssue("Microphone dropout", text);
    return;
  }
  call.phase = /^Hold|^Listening/i.test(text) ? "Listening"
    : /^(recording|dictating|speech detected)/i.test(text) ? "Recording"
    : /^(transcribing|finishing your transcript|audio buffered)/i.test(text) ? "Transcribing"
    : /^(playing|finishing reply)/i.test(text) ? "Playing"
    : /^(waiting for|receiving|generating|draft ready)/i.test(text) ? "Waiting"
    : "Connecting";
  if (call.phase !== "Listening") stopReplay(call);
  phase.textContent = call.replayUrl && !replayAudio.paused ? "Replaying" : call.phase;
  phase.title = text;
}

function updateElapsed(call) {
  const seconds = Math.max(0, Math.floor((Date.now() - call.startedAt) / 1000));
  const minutes = String(Math.floor(seconds / 60)).padStart(2, "0");
  byId("elapsed").textContent = `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function stopReplay(call) {
  call.replayRequest?.abort();
  call.replayRequest = null;
  if (call.replayUrl) {
    const url = call.replayUrl;
    call.replayUrl = null;
    replayAudio.pause();
    replayAudio.removeAttribute("src");
    replayAudio.load();
    URL.revokeObjectURL(url);
  }
  if (call.replayMutedMic) {
    call.stream.getAudioTracks().forEach((track) => { track.enabled = true; });
    call.replayMutedMic = false;
  }
  enableReplay.hidden = true;
  phase.textContent = call.phase;
}

async function playReplay(call) {
  if (call.phase !== "Listening" || !call.replayUrl) return;
  const url = call.replayUrl;
  if (call.mode === "rtc") {
    call.stream.getAudioTracks().forEach((track) => { track.enabled = false; });
    call.replayMutedMic = true;
  }
  try {
    await replayAudio.play();
    if (current !== call || call.replayUrl !== url) return;
    phase.textContent = "Replaying";
    enableReplay.textContent = "Stop replay";
    enableReplay.hidden = false;
  } catch {
    if (current !== call || call.replayUrl !== url) return;
    if (call.replayMutedMic) {
      call.stream.getAudioTracks().forEach((track) => { track.enabled = true; });
      call.replayMutedMic = false;
    }
    enableReplay.textContent = "Play replay";
    enableReplay.hidden = false;
  }
}

async function requestReplay(call, id) {
  if (current !== call) return;
  if (call.phase !== "Listening" || call.holding || call.finishing) {
    showIssue("Replay waiting", "Choose Replay again when the call is listening.");
    return;
  }
  stopReplay(call);
  const request = new AbortController();
  call.replayRequest = request;
  try {
    const response = await fetch(`/replay/${encodeURIComponent(id)}`, {
      headers: { Authorization: `Bearer ${call.replayKey}` }, cache: "no-store", signal: request.signal,
    });
    if (!response.ok) throw new Error("Replay unavailable");
    const clip = await response.blob();
    if (current !== call || call.replayRequest !== request) return;
    call.replayUrl = URL.createObjectURL(clip);
    replayAudio.src = call.replayUrl;
    await playReplay(call);
  } catch {
    if (current === call && !request.signal.aborted) {
      showIssue("Replay unavailable", "The host no longer has this reply’s audio, or the connection was interrupted.");
    }
  }
}

async function keepScreenAwake(call) {
  if (document.hidden || call.wakePending || (call.wakeLock && !call.wakeLock.released)) return;
  const unavailable = "Keep this page open. The browser could not keep the screen awake.";
  if (!navigator.wakeLock) {
    screenStatus.textContent = unavailable;
    screenStatus.hidden = false;
    return;
  }
  call.wakePending = true;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (current !== call || document.hidden) {
      await lock.release();
      return;
    }
    call.wakeLock = lock;
    screenStatus.textContent = "";
    screenStatus.hidden = true;
    lock.addEventListener("release", () => {
      if (current === call && call.wakeLock === lock) {
        call.wakeLock = null;
        screenStatus.textContent = document.hidden ? "" : unavailable;
        screenStatus.hidden = document.hidden;
      }
    });
  } catch {
    if (current === call && !document.hidden) {
      screenStatus.textContent = unavailable;
      screenStatus.hidden = false;
    }
  } finally {
    call.wakePending = false;
  }
}

function end(call, text) {
  if (current !== call) return;
  current = null;
  clearInterval(call.timer);
  stopReplay(call);
  for (const id of call.replayIds) replayAvailability(call, id, false);
  call.wakeLock?.release().catch(() => {});
  screenStatus.textContent = "";
  screenStatus.hidden = true;
  clearPlayback(call);
  call.socket?.close();
  call.peer?.close();
  call.stream?.getTracks().forEach((track) => track.stop());
  call.context?.close().catch(() => {});
  reply.srcObject = null;
  enableAudio.hidden = true;
  talk.disabled = true;
  talk.textContent = "Hold to talk";
  talk.setAttribute("aria-pressed", "false");
  byId("call").hidden = true;
  form.closest("main").classList.remove("in-call");
  byId("setup-header").hidden = false;
  form.hidden = false;
  byId("start").disabled = false;
  status.textContent = text;
}

function replayAvailability(call, id, available) {
  if (available) call.replayIds.add(id);
  else call.replayIds.delete(id);
  const row = call.messages.get(id);
  if (!row) return;
  const [body, action] = row.children;
  if (available) {
    body.setAttribute("role", "button");
    body.setAttribute("aria-expanded", String(!action.hidden));
    body.tabIndex = 0;
  } else {
    body.removeAttribute("role");
    body.removeAttribute("aria-expanded");
    body.removeAttribute("tabindex");
    action.hidden = true;
  }
}

function transcript(call, message) {
  const follow = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 40;
  let row = call.messages.get(message.id);
  if (!row) {
    row = document.createElement("li");
    const body = document.createElement("div");
    body.className = "message-body";
    body.append(document.createElement("strong"), document.createElement("p"), document.createElement("small"));
    const action = document.createElement("button");
    action.type = "button";
    action.className = "replay-action";
    action.textContent = "Replay";
    action.hidden = true;
    action.addEventListener("click", () => requestReplay(call, message.id));
    const toggle = () => {
      if (current !== call || !call.replayIds.has(message.id)) return;
      action.hidden = !action.hidden;
      body.setAttribute("aria-expanded", String(!action.hidden));
    };
    body.addEventListener("click", toggle);
    body.addEventListener("keydown", (event) => {
      if (call.replayIds.has(message.id) && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        toggle();
      }
    });
    row.append(body, action);
    call.messages.set(message.id, row);
    byId("chat").append(row);
    if (call.messages.size > 100) {
      const first = call.messages.keys().next().value;
      call.messages.get(first).remove();
      call.messages.delete(first);
    }
  }
  const [speaker, text, delivery] = row.firstElementChild.children;
  speaker.textContent = message.speaker;
  text.textContent = message.body;
  delivery.textContent = message.status;
  replayAvailability(call, message.id, call.replayIds.has(message.id));
  if (follow) conversation.scrollTop = conversation.scrollHeight;
}

async function receive(call, data) {
  if (current !== call) return;
  if (data instanceof ArrayBuffer) {
    if (call.mode === "ptt") play(call, data);
    return;
  }
  const message = JSON.parse(data);
  switch (message.type) {
    case "answer":
      await call.peer.setRemoteDescription({ type: "answer", sdp: message.sdp });
      break;
    case "ready":
      talk.disabled = false;
      call.replayKey = message.replay_key;
      call.startedAt = Date.now();
      updateElapsed(call);
      call.timer = setInterval(() => updateElapsed(call), 1000);
      break;
    case "status":
      showPhase(call, message.text);
      if (!call.phase || call.phase === "Connecting") status.textContent = message.text;
      break;
    case "issue":
      showIssue(message.label, message.text);
      break;
    case "replay_available":
    case "replay_evicted":
      replayAvailability(call, message.id, message.type === "replay_available");
      break;
    case "message":
      transcript(call, message);
      break;
    case "flush":
      clearPlayback(call);
      break;
    case "ended":
      end(call, message.text);
      break;
  }
}

function wsConnect(call, offer) {
  const socket = new WebSocket(new URL("/session", location.origin.replace(/^http/, "ws")));
  call.socket = socket;
  socket.binaryType = "arraybuffer";
  socket.onopen = () => signal(call, "call", {
    code: byId("code").value.trim(), mode: call.mode, offer, session: call.session,
  });
  socket.onmessage = ({ data }) => receive(call, data).catch(() => end(call, "Phone audio could not be connected."));
  socket.onclose = () => end(call, "Disconnected from the laptop.");
  socket.onerror = () => end(call, "Could not reach Voice Harness. Check Tailscale and the laptop.");
}

const sessionPicker = byId("saved-session");
const loadSessions = byId("load-sessions");
const pin = byId("code");
pin.addEventListener("input", () => {
  sessionPicker.length = 1;
  sessionPicker.value = "";
});

loadSessions.addEventListener("click", () => {
  if (!pin.reportValidity()) return;
  const code = pin.value.trim();
  const socket = new WebSocket(new URL("/session", location.origin.replace(/^http/, "ws")));
  loadSessions.disabled = true;
  status.textContent = "Loading sessions";
  const timer = setTimeout(() => {
    status.textContent = "Loading sessions timed out.";
    socket.close();
  }, 8000);
  socket.onopen = () => socket.send(JSON.stringify({ type: "sessions", code }));
  socket.onmessage = ({ data }) => {
    if (code !== pin.value.trim()) return;
    const message = JSON.parse(data);
    if (message.type === "sessions") {
      const previous = sessionPicker.value;
      sessionPicker.length = 1;
      for (const row of message.items) sessionPicker.add(new Option(row.title, row.id));
      if (Array.from(sessionPicker.options).some(option => option.value === previous)) {
        sessionPicker.value = previous;
      }
      status.textContent = "Choose a session and start the call.";
    } else if (message.type === "ended") {
      status.textContent = message.text;
    }
  };
  socket.onerror = () => { status.textContent = "Could not load sessions from the laptop."; };
  socket.onclose = () => {
    clearTimeout(timer);
    loadSessions.disabled = false;
  };
});

async function prepareRtc(call) {
  const peer = new RTCPeerConnection({ iceServers: [] });
  call.peer = peer;
  peer.ontrack = ({ track, streams }) => {
    reply.srcObject = streams[0] || new MediaStream([track]);
    reply.play().catch(() => {
      if (current === call) enableAudio.hidden = false;
    });
  };
  peer.onconnectionstatechange = () => {
    if (peer.connectionState === "failed") end(call, "WebRTC failed to connect. Check the laptop’s Tailscale address.");
  };
  peer.addTrack(call.stream.getAudioTracks()[0], call.stream);
  await peer.setLocalDescription(await peer.createOffer());
  // The laptop sends its reachable ICE address. The phone initiates checks from its own network interfaces.
  return peer.localDescription.sdp;
}

async function prepareTalk(call) {
  await call.context.audioWorklet.addModule("/capture.js");
  const capture = new AudioWorkletNode(call.context, "talk-capture", { channelCount: 1, channelCountMode: "explicit" });
  call.capture = capture;
  const mute = call.context.createGain();
  mute.gain.value = 0;
  call.context.createMediaStreamSource(call.stream).connect(capture).connect(mute).connect(call.context.destination);
  capture.port.onmessage = ({ data }) => {
    if (current !== call || call.socket?.readyState !== WebSocket.OPEN) return;
    if (typeof data === "string") {
      signal(call, data);
      call.finishing = false;
    } else if (call.socket.bufferedAmount < 128 * 1024) {
      call.socket.send(data);
    } else {
      end(call, "The connection fell behind. Start a new call when it is stable.");
    }
  };
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (current) return;
  const mode = byId("mode").value;
  const call = {
    mode, session: sessionPicker.value || null, sources: new Set(), messages: new Map(),
    replayIds: new Set(), playAt: 0,
  };
  current = call;
  void keepScreenAwake(call);
  byId("chat").replaceChildren();
  conversation.hidden = false;
  form.closest("main").classList.add("in-call");
  byId("setup-header").hidden = true;
  form.hidden = true;
  issue.hidden = true;
  issueDetail.hidden = true;
  issue.setAttribute("aria-expanded", "false");
  byId("elapsed").textContent = "00:00";
  byId("start").disabled = true;
  byId("call").hidden = false;
  talk.hidden = mode !== "ptt";
  showPhase(call, "Opening microphone");
  try {
    if (mode === "ptt") {
      call.context = new AudioContext({ latencyHint: "interactive" });
      await call.context.resume();
    }
    if (current !== call) return;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
    });
    if (current !== call) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    call.stream = stream;
    stream.getAudioTracks()[0].onended = () => end(call, "The phone microphone ended.");
    showPhase(call, "Connecting to the laptop");
    const offer = mode === "rtc" ? await prepareRtc(call) : await prepareTalk(call);
    if (current === call) wsConnect(call, offer);
  } catch {
    end(call, "Could not open the microphone. Check permission and use the private HTTPS address.");
  }
});

function press() {
  const call = current;
  if (!call || talk.disabled || call.holding || call.finishing) return;
  stopReplay(call);
  call.holding = true;
  talk.textContent = "Release to send";
  talk.setAttribute("aria-pressed", "true");
  signal(call, "press");
  call.capture.port.postMessage("press");
}

function release(type = "release") {
  const call = current;
  if (!call?.holding) return;
  call.holding = false;
  call.finishing = true;
  talk.textContent = "Hold to talk";
  talk.setAttribute("aria-pressed", "false");
  call.capture.port.postMessage(type);
}

talk.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  talk.setPointerCapture(event.pointerId);
  press();
});
talk.addEventListener("pointerup", () => release());
talk.addEventListener("pointercancel", () => release("cancel"));
talk.addEventListener("lostpointercapture", () => release("cancel"));
talk.addEventListener("contextmenu", (event) => event.preventDefault());
talk.addEventListener("keydown", (event) => {
  if (event.key !== " " && event.key !== "Enter") return;
  event.preventDefault();
  press();
});
talk.addEventListener("keyup", (event) => {
  if (event.key !== " " && event.key !== "Enter") return;
  event.preventDefault();
  release();
});
talk.addEventListener("click", (event) => {
  if (event.detail === 0) {
    if (current?.holding) release();
    else press();
  }
});
talk.addEventListener("blur", () => release("cancel"));
reply.addEventListener("playing", () => { enableAudio.hidden = true; });
enableAudio.addEventListener("click", () => {
  reply.play().catch(() => showIssue("Audio blocked", "Check the phone’s browser permissions."));
});
enableReplay.addEventListener("click", () => {
  if (!current) return;
  if (replayAudio.paused) void playReplay(current);
  else stopReplay(current);
});
replayAudio.addEventListener("ended", () => { if (current) stopReplay(current); });
replayAudio.addEventListener("pause", () => {
  if (current?.replayUrl && replayAudio.paused && replayAudio.currentSrc === current.replayUrl) {
    stopReplay(current);
  }
});
issue.addEventListener("click", () => {
  issueDetail.hidden = !issueDetail.hidden;
  issue.setAttribute("aria-expanded", String(!issueDetail.hidden));
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) release("cancel");
  else if (current) void keepScreenAwake(current);
});
byId("stop").addEventListener("click", () => {
  if (!current) return;
  signal(current, "hangup");
  end(current, "Call ended");
});
window.addEventListener("pagehide", () => {
  if (current) end(current, "Call ended");
});
