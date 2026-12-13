const ui = Object.fromEntries(
  [...document.querySelectorAll("[id]")].map(element => [element.id, element])
);
const sensorKeys = ["air", "far", "plate"];
const series = [];
const historyMs = 120000;
const simulated = { air: 22.7, far: 22.6, plate: 22.7 };
const initial = { pwm: 0, run: false, status: "OK", target: 36.75, cutoff: 37.5 };
let data = { ...initial, ...simulated };
let mode = "demo";
let port, writer, reader, readTask;
let pending = "";
let pendingSince = 0;
let wantsRun = false;
let simulationFault = false;
let emergencyStopped = false;
let lastData = 0;
let closing = false;
const encoder = new TextEncoder();
const themeKey = "incubator-dashboard-theme";

function getTheme() {
  try {
    const saved = localStorage.getItem(themeKey);
    if (saved === "light" || saved === "dark") return saved;
  } catch {
    // Some browser settings disable storage.
  }
  return matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  ui.theme.textContent = theme === "dark" ? "Light mode" : "Dark mode";
  drawChart();
}

function note(text) {
  ui.message.textContent = text;
}

function limits() {
  const target = Math.round(ui.target.valueAsNumber * 100);
  const cutoff = Math.round(ui.cutoff.valueAsNumber * 100);
  const warning = Math.round(ui.warning.valueAsNumber * 100);
  if (!ui.target.validity.valid || !ui.cutoff.validity.valid || !ui.warning.validity.valid ||
      !Number.isInteger(target) || !Number.isInteger(cutoff) ||
      !Number.isInteger(warning) || target < 2000 || cutoff > 3750 ||
      target + 25 > cutoff || warning < target || warning >= cutoff) {
    return null;
  }
  return { target, cutoff };
}

function fresh() {
  return mode === "demo" || (port && lastData > 0 && performance.now() - lastData < 3200);
}

function display() {
  const live = fresh() && data;
  for (const key of sensorKeys) {
    ui[key].textContent = live && Number.isFinite(data[key]) ? data[key].toFixed(2) : "—";
  }
  const pwm = live ? data.pwm : null;
  ui.pwm.textContent = pwm === null ? "—/255" : pwm + "/255";
  ui.duty.value = pwm ?? 0;
  ui.voltage.textContent = pwm === null ? "— V" : (pwm * 12 / 255).toFixed(2) + " V";
  ui.delta.textContent = live && Number.isFinite(data.air) && Number.isFinite(data.far)
    ? Math.abs(data.air - data.far).toFixed(2) + " °C" : "—";
  const fault = live && data.status !== "OK";
  const warning = live && sensorKeys.some(key => data[key] >= ui.warning.valueAsNumber);
  ui.status.classList.toggle("fault", Boolean(fault || emergencyStopped));
  ui.status.textContent = !live ? (port ? "Waiting for data" : "Disconnected")
    : emergencyStopped ? "E-Stop latched" : fault ? "Fault" : pending === "start" ? "Switching on"
    : pending === "stop" ? "Switching off" : data.run ? (warning ? "Temp warning" : "On") : "Off";
  const locked = Boolean(data?.run || pending || wantsRun);
  ui.target.disabled = locked;
  ui.cutoff.disabled = locked;
  ui.warning.disabled = locked;
  const on = Boolean(data?.run || wantsRun);
  ui.power.textContent = on ? "Turn off" : "Turn on";
  ui.power.setAttribute("aria-pressed", String(Boolean(data?.run)));
  ui.power.disabled = closing || Boolean(pending) || (!on && (!live || fault || emergencyStopped));
  ui.estop.disabled = closing || !(mode === "demo" || writer);
  ui.reset.hidden = !emergencyStopped || (mode === "live" && !port);
  ui.reset.disabled = closing || Boolean(pending) || !live;
  ui.mode.textContent = mode === "demo" ? "Simulation" : port ? "Arduino USB" : "Arduino disconnected";
  ui.demo.hidden = mode === "demo";
  ui.demo.disabled = closing;
  ui.connect.textContent = port ? "Disconnect" : "Connect Arduino";
  ui.connect.disabled = closing;
}

function store(sample) {
  data = sample;
  const now = performance.now();
  if (series.length && now - series.at(-1).time > 2500) {
    series.push({ time: now - 1 });
  }
  series.push({ ...sample, time: now });
  while (series.length && now - series[0].time > historyMs) series.shift();
  display();
  drawChart();
}

function drawChart() {
  if (!ui.advanced.open) return;
  const canvas = ui.chart;
  const bounds = canvas.getBoundingClientRect();
  const width = bounds.width;
  const height = bounds.height;
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const styles = getComputedStyle(document.documentElement);
  const plotColors = Object.fromEntries(
    [...sensorKeys, "target", "cutoff", "warning", "muted", "line"]
      .map(key => [key, styles.getPropertyValue("--" + key).trim()])
  );
  const left = 45, right = width - 12, top = 14, bottom = height - 32;
  const now = performance.now();
  const target = data?.run ? data.target : ui.target.valueAsNumber;
  const cutoff = data?.run ? data.cutoff : ui.cutoff.valueAsNumber;
  const minutes = series.filter(sample => now - sample.time <= historyMs);
  const windowSeconds = Math.min(120, Math.max(15, Math.ceil((now - (minutes[0]?.time ?? now)) / 15000) * 15));
  const temperatures = minutes.flatMap(sample => sensorKeys.map(key => sample[key])).filter(Number.isFinite);
  const low = Math.floor(Math.min(20, ...temperatures) / 5) * 5;
  const high = Math.ceil(Math.max(40, ...temperatures) / 5) * 5;
  const step = Math.max(5, Math.ceil((high - low) / 35) * 5);
  const x = time => right - ((now - time) / (windowSeconds * 1000)) * (right - left);
  const y = temperature => bottom - (temperature - low) / (high - low) * (bottom - top);
  ctx.font = "11px system-ui";
  ctx.fillStyle = plotColors.muted;
  ctx.textAlign = "right";
  for (let temperature = low; temperature <= high; temperature += step) {
    const row = y(temperature);
    ctx.strokeStyle = plotColors.line;
    ctx.beginPath();
    ctx.moveTo(left, row);
    ctx.lineTo(right, row);
    ctx.stroke();
    ctx.fillText(temperature + "°", left - 8, row + 4);
  }
  ctx.textAlign = "center";
  for (const fraction of [1, .75, .5, .25, 0]) {
    const seconds = Math.round(windowSeconds * fraction);
    const column = x(now - seconds * 1000);
    ctx.fillText(seconds === 0 ? "Now" : "-" + seconds + "s", column - (seconds === 0 ? 6 : 0), height - 8);
  }
  ctx.save();
  ctx.beginPath();
  ctx.rect(left, top, right - left + 1, bottom - top);
  ctx.clip();
  for (const [key, temperature] of [["target", target], ["warning", ui.warning.valueAsNumber], ["cutoff", cutoff]]) {
    if (!Number.isFinite(temperature)) continue;
    ctx.strokeStyle = plotColors[key];
    ctx.setLineDash(key === "target" ? [5, 6] : [2, 4]);
    ctx.beginPath();
    ctx.moveTo(left, y(temperature));
    ctx.lineTo(right, y(temperature));
    ctx.stroke();
  }
  ctx.setLineDash([]);
  for (const key of sensorKeys) {
    ctx.strokeStyle = plotColors[key];
    ctx.fillStyle = plotColors[key];
    ctx.lineWidth = 2;
    ctx.beginPath();
    let drawing = false;
    for (const sample of minutes) {
      if (!Number.isFinite(sample[key])) {
        drawing = false;
        continue;
      }
      const position = [x(sample.time), y(sample[key])];
      if (drawing) ctx.lineTo(...position);
      else ctx.moveTo(...position);
      drawing = true;
    }
    ctx.stroke();
    const newest = minutes.at(-1);
    if (newest && Number.isFinite(newest[key])) {
      ctx.beginPath();
      ctx.arc(x(newest.time), y(newest[key]), 3, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.restore();
  drawVoltageChart(minutes, now, windowSeconds, plotColors);
}

function drawVoltageChart(samples, now, windowSeconds, plotColors) {
  const canvas = ui.voltageChart;
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const left = 30, right = width - 2, top = 8, bottom = height - 9;
  ctx.font = "11px system-ui";
  ctx.fillStyle = plotColors.muted;
  ctx.strokeStyle = plotColors.line;
  for (const [row, label] of [[top, "12 V"], [bottom, "0 V"]]) {
    ctx.fillText(label, 0, row + 4);
    ctx.beginPath();
    ctx.moveTo(left, row);
    ctx.lineTo(right, row);
    ctx.stroke();
  }
  ctx.strokeStyle = plotColors.air;
  ctx.lineWidth = 2;
  ctx.beginPath();
  let drawing = false;
  for (const sample of samples) {
    if (!Number.isFinite(sample.pwm)) {
      drawing = false;
      continue;
    }
    const x = right - ((now - sample.time) / (windowSeconds * 1000)) * (right - left);
    const y = bottom - sample.pwm / 255 * (bottom - top);
    if (drawing) ctx.lineTo(x, y);
    else ctx.moveTo(x, y);
    drawing = true;
  }
  ctx.stroke();
}

function parseLine(line) {
  if (line === "ACK,START" && pending === "start") {
    note("On command accepted. Waiting for output status.");
    return;
  }
  if (line === "ACK,STOP" && pending === "stop") {
    pending = "";
    data = data && { ...data, pwm: 0, run: false };
    note("Stop confirmed by the Arduino.");
    display();
    return;
  }
  if (line === "ACK,ESTOP" || line === "ACK,RESET_ESTOP") {
    emergencyStopped = line === "ACK,ESTOP";
    pending = "";
    wantsRun = false;
    if (data) data = { ...data, run: false, pwm: 0 };
    note(emergencyStopped ? "E-Stop confirmed. Output is off." : "E-Stop cleared. Output is off.");
    display();
    return;
  }
  if (line.startsWith("ERR,")) {
    pending = "";
    wantsRun = false;
    note(line === "ERR,LINK_TIMEOUT" ? "Link lost. Arduino stopped the output." : "Arduino: " + line.slice(4).replaceAll("_", " "));
    display();
    return;
  }
  const [prefix, air, far, plate, pwm, run, status, target, cutoff, trigger, estop] = line.split(",");
  if (prefix !== "DATA" || !status || !/^(0|1)$/.test(run) ||
      !/^(0|1)$/.test(estop) ||
      !/^\d{1,3}$/.test(pwm) || +pwm > 255 || !Number.isFinite(+target) ||
      !Number.isFinite(+cutoff) || !target || !cutoff) return;
  lastData = performance.now();
  const running = run === "1";
  emergencyStopped = estop === "1";
  if (status !== "OK") {
    wantsRun = false;
    if (pending === "start") pending = "";
    note(status.replaceAll("_", " ") + (trigger ? " · " + trigger : ""));
  } else if (running && pending === "start") {
    pending = "";
    note("Arduino reports the output is on.");
  } else if (!running && !pending && data?.run) {
    wantsRun = false;
    note("Arduino reports outputs stopped.");
  }
  store({ air: Number(air), far: Number(far), plate: Number(plate), pwm: +pwm,
    run: running, status, target: +target, cutoff: +cutoff });
}

function send(command) {
  if (!writer) return Promise.reject(new Error("Serial port closed"));
  return writer.write(encoder.encode(command + "\n"));
}

async function readSerial(activeReader) {
  const decoder = new TextDecoder();
  let input = "";
  try {
    while (true) {
      const { done, value } = await activeReader.read();
      if (done) break;
      input += decoder.decode(value, { stream: true });
      const lines = input.split("\n");
      input = lines.pop();
      for (const line of lines) parseLine(line.trim());
      if (input.length > 1024) input = "";
    }
  } catch (error) {
    if (!closing) note("USB read failed. " + error.message);
  } finally {
    activeReader.releaseLock();
    reader = null;
    if (!closing) void disconnect(false);
  }
}

async function disconnect(graceful = true) {
  if (!port || closing) return;
  closing = true;
  wantsRun = false;
  pending = "";
  display();
  const activePort = port;
  try {
    if (graceful && writer) await send("STOP");
  } catch {
    note("Stop could not be sent. The Arduino link timeout will stop the command.");
  } finally {
    if (reader) await reader.cancel().catch(() => {});
    if (readTask) await readTask;
    if (writer) writer.releaseLock();
    writer = null;
    await activePort.close().catch(() => {});
    port = null;
    data = null;
    lastData = 0;
    closing = false;
    note("Arduino disconnected. The firmware stops after four seconds without a heartbeat.");
    display();
  }
}

ui.connect.addEventListener("click", async () => {
  if (port) {
    await disconnect();
    return;
  }
  if (!navigator.serial) {
    note("USB requires desktop Chrome or Edge on localhost. Simulation is available in this browser.");
    return;
  }
  ui.connect.disabled = true;
  try {
    const selected = await navigator.serial.requestPort();
    await selected.open({ baudRate: 115200 });
    port = selected;
    mode = "live";
    data = null;
    emergencyStopped = false;
    lastData = 0;
    series.length = 0;
    writer = port.writable.getWriter();
    reader = port.readable.getReader();
    readTask = readSerial(reader);
    await send("STOP");
    note("USB connected. Waiting for dashboard firmware at 115200 baud.");
  } catch (error) {
    if (port) await disconnect(false);
    note(error.name === "NotFoundError" ? "No serial port selected." : "Could not open USB. Close Serial Monitor and retry. " + error.message);
  } finally {
    display();
    drawChart();
  }
});

ui.demo.addEventListener("click", async () => {
  await disconnect();
  mode = "demo";
  simulationFault = false;
  emergencyStopped = false;
  Object.assign(simulated, { air: 22.7, far: 22.6, plate: 22.7 });
  series.length = 0;
  store({ ...initial, ...simulated });
  note("Simulation is ready.");
});

function expect(command) {
  pending = command;
  pendingSince = performance.now();
  display();
}

async function turnOff() {
  if (mode === "demo") {
    store({ ...data, run: false, pwm: 0 });
    note("Simulation switched off.");
    return;
  }
  wantsRun = false;
  expect("stop");
  try {
    await send("STOP");
  } catch {
    await disconnect(false);
  }
}

ui.power.addEventListener("click", async () => {
  if (data?.run || wantsRun) {
    await turnOff();
    return;
  }
  const settings = limits();
  if (!settings) {
    note("Use a target of at least 20 °C, a shutdown at least 0.25 °C above target and at most 37.5 °C, and a warning between them.");
    return;
  }
  if (mode === "demo") {
    if (simulationFault || emergencyStopped) return;
    store({ ...data, run: true, target: settings.target / 100, cutoff: settings.cutoff / 100 });
    note("Simulation running.");
    return;
  }
  wantsRun = true;
  expect("start");
  try {
    await send("START " + settings.target + " " + settings.cutoff);
  } catch {
    await disconnect(false);
  }
});

ui.estop.addEventListener("click", async () => {
  if (mode === "demo") {
    emergencyStopped = true;
    store({ ...data, run: false, pwm: 0 });
    note("Simulation E-Stop latched.");
    return;
  }
  wantsRun = false;
  expect("estop");
  try {
    await send("ESTOP");
  } catch {
    await disconnect(false);
  }
});

ui.reset.addEventListener("click", async () => {
  if (mode === "demo") {
    emergencyStopped = false;
    display();
    note("Simulation E-Stop cleared. Output is off.");
    return;
  }
  expect("reset");
  try {
    await send("RESET_ESTOP");
  } catch {
    await disconnect(false);
  }
});

for (const field of [ui.target, ui.cutoff, ui.warning]) {
  field.addEventListener("input", () => { display(); drawChart(); });
}
window.addEventListener("resize", drawChart);
ui.advanced.addEventListener("toggle", drawChart);
ui.theme.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(next);
  try {
    localStorage.setItem(themeKey, next);
  } catch {
    // The current theme still works without storage.
  }
});

setInterval(() => {
  if (mode !== "demo") {
    display();
    if (port && ((wantsRun && !fresh()) || (pending && performance.now() - pendingSince > 3000))) {
      wantsRun = false;
      pending = "";
      note("Command or telemetry timed out. Stop requested.");
      void send("STOP").catch(() => disconnect(false));
    }
    return;
  }
  const pwm = data.run ? Math.round(Math.max(0, Math.min(255, 75 + (data.target - simulated.air) * 40))) : 0;
  simulated.air += .055 * (22.7 + 48 * pwm / 255 - simulated.air);
  simulated.far += .08 * (simulated.air - .12 - simulated.far);
  simulated.plate += .09 * (simulated.air + 1.1 * pwm / 255 - simulated.plate);
  if (data.run && Math.max(...Object.values(simulated)) >= data.cutoff) {
    simulationFault = true;
    note("Simulated shutdown. Reopen the dashboard to reset the simulation.");
  }
  store({ ...data, ...simulated, run: data.run && !simulationFault,
    pwm: simulationFault ? 0 : pwm, status: simulationFault ? "SHUTDOWN_LATCHED" : "OK" });
}, 500);

setInterval(() => {
  if (wantsRun && fresh()) void send("PING").catch(() => disconnect(false));
}, 950);

applyTheme(getTheme());
store(data);
