"use strict";

const byId = id => document.getElementById(id);
const arms = ["left", "right"];
const cameras = ["head", ...arms];
const title = word => word[0].toUpperCase() + word.slice(1);
const panels = {};
const controls = {
  mm: [1, 5, 10, 20, 50, 100],
  deg: [1, 5, 15, 30, 90],
  move: ["x", "y", "z"],
  rotate: ["pitch", "roll", "yaw"]
};
const settled = ["READY", "PAUSED", "ENDED", "ERROR"];
let status = "CONNECTING", episode = "", obs = 0, note = "";
let socket, revision = 0, lastPaint = 0;
let pending = {}, inFlight = null, repeat = null;
let mode = "step", pairing = false, hold = null;
let measured = null, startPose = null;
let stream = null, painted = 0;

const indicator = byId("stream");

async function decodeViews(images) {
  const frames = cameras.map(key => {
    const image = new Image();
    image.src = "data:image/jpeg;base64," + images[key];
    return image;
  });
  await Promise.all(frames.map(image => image.decode()));
  return frames;
}

function gripHint(panel, item) {
  const hint = panel.find(".gripHint");
  hint.textContent = pairing && mode === "hold" ? "Pair mode" : panel.empty ? "0% · Check grip" :
    pairing ? "Check depth in both views" : "Click · Check depth first";
  hint.classList.toggle("caution", panel.empty || item?.cmd.value === "close");
}

// Commit the already decoded images and matching telemetry in the same paint.
// Preview values never become the reference pose for a later command.
function paintViews(frames, states) {
  cameras.forEach((key, i) => {
    const previous = byId(key);
    frames[i].id = key;
    frames[i].alt = previous.alt;
    previous.replaceWith(frames[i]);
  });
  for (const key of arms) {
    const state = states[key], el = byId(key + "State"), panel = panels[key];
    el.querySelector("code").textContent = state.xyz.map((n, i) =>
      "XYZ"[i] + " " + Number(n.toFixed(2))).join("  ") + " mm";
    el.querySelector(".quat").textContent = "Q (wxyz) " + state.quat.map(n => n.toFixed(3)).join(" ");
    el.querySelector("meter").value = state.opening;
    el.querySelector("span").textContent = "Opening " + Math.round(state.opening * 100) + "%";
    const tilt = tiltDegrees(state.quat);
    panel.find(".tilt").textContent = Math.round(tilt) + "° from down";
    panel.find(".tilt").classList.toggle("caution", tilt > 30);
    panel.empty = state.opening < .005;
    gripHint(panel, (hold?.selection || inFlight?.selection || pending)[key]);
  }
}

function hideRate() {
  indicator.textContent = "";
  delete indicator.dataset.fps;
}

function endStream() {
  if (!stream) return;
  cancelAnimationFrame(stream.raf);
  clearTimeout(stream.idle);
  stream.latest = stream.decoded = null;
  stream = null;
  hideRate();
}

function paintPreview(s, time) {
  s.raf = 0;
  if (s !== stream) return;
  if (document.hidden || socket.readyState !== WebSocket.OPEN) {
    s.decoded = null;
    return;
  }
  const {msg, frames} = s.decoded;
  // rAF timestamps may be rounded to a tenth of a millisecond.
  if (time - lastPaint + .15 < 1000 / (msg.display_fps || 30)) {
    s.raf = requestAnimationFrame(t => paintPreview(s, t));
    return;
  }
  s.decoded = null;
  paintViews(frames, msg.arms);
  lastPaint = time;
  s.live = true;
  showStatus();
  indicator.dataset.painted = String(++painted);
  const times = s.times;
  times.push(time);
  while (times.length > 2 && time - times[0] > 1000) times.shift();
  if (times.length < 2) {
    indicator.textContent = "LIVE";
  } else {
    const fps = (1000 * (times.length - 1) / (time - times[0])).toFixed(1);
    indicator.dataset.fps = fps;
    indicator.textContent = "LIVE · " + fps + " FPS";
  }
  clearTimeout(s.idle);
  s.idle = setTimeout(() => {
    if (s !== stream) return;
    times.length = 0;
    hideRate();
  }, 1500);
}

// Keep just the newest incoming and newest decoded set. A faster producer
// cannot invalidate an in-progress decode or starve the scheduled paint.
async function preview(msg) {
  const s = stream;
  if (!s || document.hidden || msg.episode_id !== episode || msg.status !== "EXECUTING") return;
  s.latest = msg;
  if (s.decoding) return;
  s.decoding = true;
  while (s === stream && s.latest) {
    const packet = s.latest;
    s.latest = null;
    let frames;
    try { frames = await decodeViews(packet.images); }
    catch { continue; } // A dropped preview does not invalidate a control observation.
    if (s !== stream || document.hidden) continue;
    s.decoded = {msg: packet, frames};
    if (!s.raf) s.raf = requestAnimationFrame(t => paintPreview(s, t));
  }
  s.decoding = false;
}

function tiltDegrees(q) {
  // q rotates the downward reference to the measured tool orientation.
  return 2 * Math.asin(Math.min(1, Math.hypot(q[1],q[2])/Math.hypot(...q))) * 180 / Math.PI;
}

function checkTranslation(cmd, before, after) {
  const delta = after.xyz.map((n,i) => n - before.xyz[i]);
  const i = "xyz".indexOf(cmd.axis);
  const error = Math.hypot(...delta.map((n,j) => n - (i === j ? cmd.delta_mm : 0)));
  const dot = before.quat.reduce((s,x,j) => s + x * after.quat[j],0);
  const cosine = Math.abs(dot) / (Math.hypot(...before.quat)*Math.hypot(...after.quat));
  const drift = 2 * Math.acos(Math.min(1,cosine)) * 180 / Math.PI;
  return error > 3 || drift > 1.5;
}

function feedback(frame) {
  const alerts = [];
  for (const side of arms) {
    const panel = panels[side], state = frame.arms[side];
    const item = inFlight?.selection[side];
    if (!startPose || !measured || frame.observation_id <= obs || frame.episode_id !== episode) continue;
    const before = startPose[side], delta = state.xyz.map((x,j)=>x-before.xyz[j]);
    if (item || Math.hypot(...delta) >= .1 || Math.abs(before.opening-state.opening) > .01) {
      panel.delta = delta.map((x,i) => "XYZ"[i] + (x>=.05 ? "+" : "") +
        (Math.abs(x)<.05 ? "0" : x.toFixed(1))).join(" ") + " mm";
    }
    if (item?.cmd.action === "move_relative" && inFlight.completed &&
        checkTranslation(item.cmd,before,state)) {
      alerts.push(title(side) + " drift · check pose");
      panel.mm = 5;
    }
  }
  return alerts.join(" / ");
}

function button(parent, label) {
  const b = document.createElement("button");
  b.type = "button";
  b.textContent = label;
  parent.appendChild(b);
  return b;
}

function choose(side, item) {
  if (status !== "READY" || hold) return;
  if (item) pending[side] = item;
  else delete pending[side];
  repeat = null;
  note = "";
  update();
}

// Outside pairing, one click is the entire command. Only a pair can wait for Execute.
function clickAction(event, side, item) {
  if (event.detail > 1 || status !== "READY" || hold) return;
  if (pairing) {
    if (mode === "step" || item.cmd.action !== "gripper") choose(side, item);
  } else if (mode === "step" || item.cmd.action === "gripper") {
    send({...item.cmd, arm: side}, {[side]: item});
  }
}

function ignoreKeyRepeat(event) {
  if (event.repeat) event.preventDefault();
}

function configureDirection(b, side, group, index, sign) {
  const axis = controls[group][index];
  const move = group === "move";
  const name = move ? axis.toUpperCase() : title(axis);
  const direction = sign > 0 ? "+" : "−";
  const hint = move ? (sign > 0 ? ["Right", "Away", "Up"] : ["Left", "Near", "Down"])[index]
                    : (sign > 0 ? "↺ CCW" : "↻ CW");
  const label = name + " " + (move ? "" : "XYZ"[index]) + direction;
  const main = document.createElement("span"), sub = document.createElement("small");
  main.textContent = label;
  sub.textContent = hint;
  b.append(main, sub);
  b.setAttribute("aria-label", name + " " + (sign > 0 ? "plus" : "minus"));

  const vector = {axis, sign};
  const selection = {cmd: vector, source: b, label: label + " " + hint};
  b.onpointerdown = e => {
    if (mode === "hold" && !pairing) beginHold(e, {action: "hold_start", arm: side, ...vector}, {[side]: selection});
  };
  captureEvents(b);
  b.onkeydown = ignoreKeyRepeat;
  b.onclick = e => {
    if (mode === "hold") return clickAction(e, side, selection);
    const {mm, deg} = panels[side];
    const cmd = move ? {action: "move_relative", axis, delta_mm: mm * sign}
                     : {action: "rotate_relative", axis, delta_deg: deg * sign};
    clickAction(e, side, {cmd, source: b, label: name + " " + direction + (move ? mm + " mm" : deg + "°")});
  };
}

for (const side of arms) {
  const root = byId("panel-" + side);
  root.append(byId("panelContents").content.cloneNode(true));
  const find = selector => root.querySelector(selector);
  const panel = panels[side] = {root, find, mm: 5, deg: 5, travel: false, delta: "", empty: false};
  find(".initial").textContent = side[0].toUpperCase();
  find(".armName").textContent = title(side) + " arm";
  find(".clear").onclick = () => choose(side, null);
  for (const unit of ["mm", "deg"]) {
    for (const n of controls[unit]) {
      const b = button(find("." + unit), n + (unit === "deg" ? "°" : ""));
      b.dataset.unit = unit;
      b.dataset.value = n;
      b.setAttribute("aria-label", n + (unit === "deg" ? " degrees" : " mm"));
      b.onclick = () => {
        if (mode !== "step" || status !== "READY") return;
        panel[unit] = n;
        choose(side, null);
      };
    }
  }
  // Larger distances require an explicit, single-use choice for this arm.
  panel.travelButton = button(find(".mm"), "Travel");
  panel.travelButton.className = "travel";
  panel.travelButton.title = "Enable 50 or 100 mm for one action";
  panel.travelButton.onclick = () => {
    if (mode !== "step" || status !== "READY") return;
    panel.travel = !panel.travel;
    panel.mm = 5;
    choose(side, null);
  };
  for (const group of ["move", "rotate"]) {
    for (let i = 0; i < 3; i++) {
      for (const sign of [-1, 1]) configureDirection(button(find("." + group), ""), side, group, i, sign);
    }
  }
  for (const b of find(".grip").children) {
    const value = b.dataset.grip;
    const cmd = {action: "gripper", value};
    const selection = {cmd, source: b, label: title(value)};
    b.onkeydown = ignoreKeyRepeat;
    b.onclick = e => clickAction(e, side, selection);
  }
  const el = document.createElement("div");
  el.className = "readout " + side;
  el.innerHTML = "<div><b>" + title(side) + "</b><meter aria-label='" + title(side) +
    " grip opening' min='0' max='1' value='0'></meter><span>Opening —</span></div>" +
    "<code>Waiting for data</code><code class='quat' aria-label='Orientation w x y z'>Q (wxyz) —</code>";
  el.id = side + "State";
  byId("states").appendChild(el);
}

function describe(selection, compact = false) {
  return arms.filter(side => selection[side]).map(side =>
    (compact ? side[0].toUpperCase() : title(side)) + " " + selection[side].label
  ).join("  ·  ");
}

function canRepeat() {
  return mode === "step" && status === "READY" && !pending.left && !pending.right &&
    repeat !== null && repeat.episode === episode && repeat.obs === obs &&
    socket.readyState === WebSocket.OPEN;
}

function showStatus() {
  // A held gesture can plan and finish many segments without unlocking the UI.
  const shown = stream?.live ? "EXECUTING" : status;
  if (byId("status").dataset.state === shown) return;
  byId("status").textContent = shown === "OBSERVATION_SYNC" ? "SYNCING" : shown;
  byId("status").dataset.state = shown;
}

function update() {
  const online = socket?.readyState === WebSocket.OPEN && Boolean(episode);
  const ready = online && status === "READY", paused = online && status === "PAUSED";
  const active = online && !["ENDED", "ERROR", "OFFLINE", "BUSY"].includes(status);
  const selection = hold?.selection || inFlight?.selection || pending;
  document.body.dataset.pairing = String(pairing);
  showStatus();
  byId("reconnect").hidden = !["OFFLINE", "BUSY", "ERROR"].includes(status);

  for (const side of arms) {
    const panel = panels[side], {root, find} = panel;
    const item = selection[side];
    root.classList.toggle("selected", Boolean(item));
    find(".chosenMM").textContent = panel.mm + " mm";
    find(".chosenDeg").textContent = panel.deg + "°";
    find(".clear").disabled = !ready || !pending[side];
    gripHint(panel, item);
    find(".selection span").textContent = hold || inFlight ? "Motion" :
      !pairing ? "Control" : mode === "step" ? "Pending" : "Direction";
    find(".selection strong").textContent = item?.label ||
      (pairing ? "—" : mode === "step" ? "Click for one step" : "Hold to move");
    const showDelta = !item && !hold && !inFlight && panel.delta && (ready || paused);
    find(".selection strong").classList.toggle("measured", Boolean(showDelta));
    if (showDelta) {
      find(".selection span").textContent = "Last Δ";
      find(".selection strong").textContent = panel.delta;
    }
    for (const b of root.querySelectorAll(".block button")) {
      if (b.dataset.unit === "mm") {
        const n = Number(b.dataset.value);
        b.hidden = panel.travel ? n < 50 : n >= 50;
      }
      // The active pointer target must never be disabled during a hold.
      b.disabled = b !== hold?.source && (!ready || (mode === "hold" && pairing && Boolean(b.dataset.grip)));
      const selected = b === panel.travelButton ? panel.travel : b.dataset.unit ? Number(b.dataset.value) === panel[b.dataset.unit] : b === item?.source;
      b.setAttribute("aria-pressed", selected);
    }
  }

  byId("previewTitle").textContent = hold ? "Holding" : pairing ? "Paired motion" : "Motion";
  byId("preview").textContent = note || describe(selection) ||
    (ready ? (pairing ? (mode === "step" ? "Choose one action per arm, then Execute" : "Choose a direction for each arm") :
      mode === "step" ? "Click a direction to move one step" : "Hold a direction to move") :
    paused ? "Paused · trajectory cleared" : status === "ENDED" ? "Episode ended" :
    status === "BUSY" ? "Another controller is connected" : status === "OFFLINE" ? "Connection lost" :
    status === "ERROR" ? "Check the connection" : "Waiting for observation");
  byId("preview").classList.toggle("warn", Boolean(note));
  const pairReady = ready && pairing && pending.left && pending.right;
  byId("execute").hidden = mode !== "step" || !pairing;
  byId("execute").disabled = mode !== "step" || !pairReady;
  byId("repeat").disabled = !canRepeat();
  byId("repeatLabel").textContent = canRepeat() ? describe(repeat.selection, true) : "";
  byId("pair").disabled = !ready;
  byId("pair").setAttribute("aria-pressed", pairing);
  byId("holdTogether").disabled = hold?.source !== byId("holdTogether") &&
    (mode !== "hold" || !pairReady);
  byId("resume").disabled = !paused;
  byId("stop").disabled = !active || paused;
  byId("giveUp").disabled = !active || !(ready || paused);
}

function transmit(cmd, command_id = crypto.randomUUID()) {
  socket.send(JSON.stringify({...cmd, command_id, episode_id: episode, observation_id: obs}));
}

function clearHold() {
  if (!hold) return;
  const {timer, source, pointerId} = hold;
  hold = null;
  clearInterval(timer);
  if (source.hasPointerCapture(pointerId)) source.releasePointerCapture(pointerId);
}

function releaseHold() {
  if (!hold) return;
  const hold_id = hold.id;
  clearHold();
  send({action: "hold_release", hold_id});
}

function beginHold(e, cmd, selection) {
  if (mode !== "hold" || status !== "READY" || hold || !e.isPrimary || e.button !== 0 ||
      !obs || document.hidden || socket.readyState !== WebSocket.OPEN) return;
  e.preventDefault();
  const source = e.currentTarget;
  try { source.setPointerCapture(e.pointerId); } catch { return; }
  if (!source.hasPointerCapture(e.pointerId)) return;
  const id = crypto.randomUUID();
  hold = {id, source, pointerId: e.pointerId, selection};
  send(cmd, null, id);
  hold.timer = setInterval(() => {
    if (hold?.id !== id) return;
    if (socket.readyState !== WebSocket.OPEN) return clearHold();
    if (document.hidden || !source.hasPointerCapture(hold.pointerId)) return releaseHold();
    transmit({action: "hold_ping", hold_id: id});
  }, 120);
}

function captureEvents(b) {
  b.onlostpointercapture = b.onpointerleave = e => {
    if (hold?.source === b && hold.pointerId === e.pointerId) releaseHold();
  };
  b.oncontextmenu = e => { if (mode === "hold") e.preventDefault(); };
}

for (const type of ["pointerup", "pointercancel"]) {
  window.addEventListener(type, e => { if (e.pointerId === hold?.pointerId) releaseHold(); }, true);
}
window.addEventListener("pointermove", e => {
  if (!hold || e.pointerId !== hold.pointerId) return;
  const rect = hold.source.getBoundingClientRect();
  if (!(e.buttons & 1) || e.clientX < rect.left || e.clientX >= rect.right ||
      e.clientY < rect.top || e.clientY >= rect.bottom) releaseHold();
}, true);
window.addEventListener("blur", releaseHold);
window.addEventListener("pagehide", releaseHold);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) return;
  releaseHold();
  if (stream) {
    endStream();
    stream = {times: []}; // Discard anything queued while this tab was last visible.
  }
});

function send(cmd, selection = null, command_id = crypto.randomUUID()) {
  if (!cmd || socket.readyState !== WebSocket.OPEN || !obs) return;
  if (!["hold_start", "hold_pair"].includes(cmd.action)) clearHold();
  if (["stop", "resume", "give_up"].includes(cmd.action)) pairing = false;
  ++revision;
  endStream();
  if (selection || hold) {
    startPose = measured;
    stream = {times: []};
  }
  transmit(cmd, command_id);
  inFlight = selection ? {id: command_id, episode, obs, cmd, selection, completed: false} : null;
  repeat = null;
  pending = {};
  status = "SENDING";
  note = "";
  update();
}

byId("execute").onkeydown = ignoreKeyRepeat;
byId("execute").onclick = () => {
  if (status !== "READY" || mode !== "step" || !pairing) return;
  const {left, right} = pending;
  if (left && right) send({action: "dual", left: left.cmd, right: right.cmd}, pending);
};
byId("repeat").onkeydown = ignoreKeyRepeat;
byId("repeat").onclick = e => {
  if (e.detail <= 1 && canRepeat()) send(repeat.cmd, repeat.selection);
};
byId("pair").onkeydown = ignoreKeyRepeat;
byId("pair").onclick = e => {
  if (e.detail > 1 || status !== "READY" || hold) return;
  pairing = !pairing;
  repeat = null;
  pending = {};
  note = "";
  update();
};
byId("holdTogether").onpointerdown = e => {
  if (pairing && pending.left && pending.right) {
    beginHold(e, {action: "hold_pair", left: pending.left.cmd, right: pending.right.cmd}, pending);
  }
};
captureEvents(byId("holdTogether"));
byId("stop").onclick = () => send({action: "stop"});
byId("resume").onclick = () => send({action: "resume"});
byId("giveUp").onclick = () => byId("confirm").showModal();
byId("cancel").onclick = () => byId("confirm").close();
byId("end").onclick = () => {
  byId("confirm").close();
  send({action: "give_up"});
};
byId("reconnect").onclick = () => location.reload();

function applyStatus(next) {
  if (settled.includes(next)) {
    endStream();
    clearHold();
  }
  if (["PAUSED", "ERROR", "ENDED"].includes(next)) {
    pairing = false;
    pending = {};
    inFlight = null;
  }
}

async function display(msg) {
  const wasLive = stream?.live;
  endStream();
  const next = msg.control_mode === "hold" ? "hold" : "step";
  if (msg.episode_id !== episode || mode !== next) {
    clearHold();
    inFlight = null;
    pairing = false;
  }
  applyStatus(msg.status);
  mode = next;
  document.body.dataset.controlMode = mode;
  const pairLabel = mode === "step" ? "Pair actions" : "Pair directions";
  byId("pairLabel").textContent = pairLabel;
  byId("pair").setAttribute("aria-label", pairLabel);
  byId("controlMode").textContent = (msg.manual ? "Manual · " : "") +
    (mode === "hold" ? "Hold to move · Release to stop" : "Step · Click once to move");
  const ticket = ++revision;
  status = wasLive ? "EXECUTING" : "OBSERVATION_SYNC";
  pending = {};
  repeat = null;
  update();
  let frames;
  try {
    frames = await decodeViews(msg.images);
  } catch {
    if (ticket === revision) {
      clearHold();
      socket.close();
    }
    return;
  }
  const wait = lastPaint + 1000 / (msg.display_fps || 30) - performance.now();
  if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
  const time = await new Promise(requestAnimationFrame);
  if (ticket !== revision) return;
  lastPaint = time;
  const trackingNote = settled.includes(msg.status) ? feedback(msg) : "";
  if (settled.includes(msg.status)) measured = msg.arms;
  episode = msg.episode_id;
  obs = msg.observation_id;
  const backend = msg.backend === "mock" ? "MOCK" : msg.backend === "robodojo" ? "RoboDojo" : "SIM";
  byId("backend").textContent = backend;
  byId("backend").dataset.backend = msg.backend;
  document.title = "Skydive · " + backend + " robot console";
  byId("obs").textContent = "OBS " + String(obs).padStart(3, "0");
  byId("instruction").textContent = msg.instruction;
  byId("instruction").classList.toggle("long", msg.instruction.length > 115);
  paintViews(frames, msg.arms);
  byId("history").textContent = msg.history.slice().reverse().map(h =>
    h.label + (h.outcome !== "completed" ? " (" + h.outcome + ")" : "")).join("  /  ") || "No commands yet";
  await new Promise(requestAnimationFrame);
  if (ticket !== revision) return;
  note = msg.note || (msg.status === "READY" ? trackingNote : "");
  status = msg.status;
  if (settled.includes(status)) {
    for (const panel of Object.values(panels)) {
      if (panel.travel || panel.mm > 10) panel.mm = 5;
      panel.travel = false;
    }
    startPose = null;
  }
  // Only fully completed directions may be repeated. Never replay a gripper action.
  if (mode === "step" && status === "READY" && !note && inFlight?.completed &&
      inFlight.episode === episode && obs > inFlight.obs &&
      Object.values(inFlight.selection).every(item => item.cmd.action !== "gripper" && Math.abs(item.cmd.delta_mm || 0) <= 10)) {
    repeat = {episode, obs, cmd: inFlight.cmd, selection: inFlight.selection};
  }
  if (settled.includes(status)) inFlight = null;
  if (status === "ENDED" && byId("confirm").open) byId("confirm").close();
  update();
}

function connect() {
  socket = new WebSocket("ws://" + location.host + "/ws");
  socket.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (msg.type === "preview") {
      preview(msg);
    } else if (msg.type === "observation") {
      display(msg);
    } else if (msg.type === "status") {
      applyStatus(msg.status);
      ++revision;
      status = ["READY", "PAUSED"].includes(msg.status) ? "OBSERVATION_SYNC" : msg.status;
      repeat = null;
      update();
    } else if (msg.type === "rejected" || msg.outcome === "rejected") {
      endStream();
      clearHold();
      note = msg.note;
      socket.close();
    } else if (msg.type === "receipt" && inFlight && !msg.duplicate && msg.command_id === inFlight.id) {
      inFlight.completed = msg.outcome === "completed";
    }
  };
  socket.onclose = e => {
    endStream();
    clearHold();
    ++revision;
    pairing = false;
    pending = {};
    repeat = null;
    inFlight = null;
    if (status !== "ENDED") status = e.code === 4009 ? "BUSY" : "OFFLINE";
    if (byId("confirm").open) byId("confirm").close();
    update();
  };
  update();
}
connect();
