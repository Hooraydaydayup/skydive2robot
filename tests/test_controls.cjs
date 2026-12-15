// Run with "node tests/test_controls.cjs". Only script-labelled MOCK episodes
// created in this temporary directory may be controlled by the test browser.
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const {spawn, spawnSync} = require("child_process");
const bundled = path.join(os.homedir(), ".cache/codex-runtimes/codex-primary-runtime/dependencies/node");
if (parseInt(process.versions.node, 10) < 20) {
  const node = path.join(bundled, "bin/node");
  if (!fs.existsSync(node) || process.execPath === node) throw new Error("Node 20+ required");
  const result = spawnSync(node, [__filename], {stdio:"inherit"});
  if (result.error) throw result.error;
  process.exit(result.status === null ? 1 : result.status);
}

const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");
const {once} = require("node:events");
const {createServer} = require("node:net");
const {setTimeout: wait} = require("node:timers/promises");
const {chromium} = require(require.resolve("playwright", {paths:[__dirname, bundled]}));
const root = path.resolve(__dirname, "..");

async function exercise(browser, work, mode) {
  const probe = createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const port = String(probe.address().port);
  await new Promise(resolve => probe.close(resolve));
  const id = "check_" + randomUUID();
  const url = "http://127.0.0.1:" + port + "/";
  const dir = path.join(work, "results", id);
  const summary = () => JSON.parse(fs.readFileSync(path.join(dir, "summary.json"), "utf8"));
  const rowsOf = table => fs.readFileSync(path.join(dir, table + ".jsonl"), "utf8")
    .trim().split("\n").map(line => JSON.parse(line));
  const commands = () => rowsOf("commands");

  const context = await browser.newContext({viewport:{width:1280, height:800}});
  const child = spawn(path.join(root, ".venv/bin/python"), [
    "-B", "-m", "bridge.server", "--port", port, "--run-id", id, "--backend", "mock",
    "--operator", "script", "--control-mode", mode, "--step-ms", "35"
  ], {cwd:work, stdio:"inherit", env:{...process.env,PYTHONPATH:""}});
  const closed = once(child, "close");
  try {
    const deadline = Date.now() + 15000;
    let health;
    while (!health && Date.now() < deadline && child.exitCode === null) {
      try {
        const response = await context.request.get(url + "health", {timeout:1000});
        health = await response.json();
      } catch { await wait(100); }
    }
    assert.ok(health, "Temporary server did not start");
    assert.equal(health.episode_id, id);
    assert.equal(health.backend, "mock");
    assert.equal(summary().operator, "script");
    assert.equal(summary().control_mode, mode);
    assert.equal(summary().attempts, 0);

    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    const errors = [], sent = [];
    page.on("pageerror", e => errors.push(String(e)));
    page.on("websocket", ws => ws.on("framesent", frame => sent.push(JSON.parse(frame.payload))));
    const key = (name, side) => (side ? page.locator("#panel-" + side) : page)
      .getByRole("button", {name, exact:true});
    const click = (name, side) => key(name, side).click();
    const state = value => page.locator('#status[data-state="' + value + '"]').waitFor();
    const obs = page.locator("#obs");
    const command = async (name, side) => {
      const old = await obs.innerText();
      await click(name, side);
      await obs.filter({hasNotText:old}).waitFor();
      await state("READY");
    };
    const stable = async () => {
      const previous = [await obs.innerText(), await page.locator("#states").innerText(), summary().mock_steps];
      await wait(650); // Longer than the hold lease, after the final READY/PAUSED.
      assert.deepEqual([await obs.innerText(), await page.locator("#states").innerText(), summary().mock_steps],
        previous, "Unexpected motion after release or Stop");
    };
    const tests = [];
    await page.goto(url);
    await state("READY");
    const checkTravel = async (side, enabled) => {
      assert.equal(await key("Travel", side).getAttribute("aria-pressed"), String(enabled));
      for (const size of ["50 mm", "100 mm"]) {
        const preset = key(size, side);
        assert.equal(await preset.isVisible() && await preset.isEnabled(), enabled, side + " " + size);
      }
    };
    const checkDefault = async side => {
      await checkTravel(side, false);
      assert.equal(await key("5 mm", side).getAttribute("aria-pressed"), "true");
      assert.ok(await key("Repeat").isDisabled());
    };
    const tilt = page.locator("#panel-right .tilt");
    const hint = page.locator("#panel-left .gripHint");
    assert.ok(await tilt.isVisible());
    assert.match(await tilt.innerText(), /\b0°/);
    for (const side of ["left", "right"]) {
      assert.ok(await page.locator("#panel-" + side).isVisible());
      for (const name of ["1 mm","5 mm","10 mm","20 mm","Travel","5 degrees"]) {
        assert.equal(await key(name, side).isVisible(), mode === "step", name);
      }
      if (mode === "step") {
        await checkDefault(side);
        assert.equal(await key("5 degrees", side).getAttribute("aria-pressed"), "true");
      }
      for (const name of ["X minus", "Yaw plus", "Open", "Close"]) {
        assert.ok(await key(name, side).isVisible());
      }
    }
    for (const name of ["Pair actions","Repeat"]) {
      assert.equal(await key(name).isVisible(), mode === "step", name);
    }
    assert.equal(await page.locator("#execute").isVisible(),false);
    assert.equal(await key("Pair directions").isVisible(), mode === "hold");
    for (const [width,height] of [[1440,900],[1280,680],[1280,800]]) {
      await page.setViewportSize({width,height});
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth ||
        document.documentElement.scrollHeight > innerHeight ||
        [...document.querySelectorAll("button,figure")].some(el => {
          const r = el.getBoundingClientRect();
          return r.width && (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight);
        }));
      assert.equal(overflow, false, mode + " controls overflow " + width + "×" + height);
    }
    tests.push("mode_controls_and_layout");
    if (mode === "step") {
      assert.ok(await key("Repeat").isDisabled());
      await click("10 mm", "right");
      assert.equal(summary().attempts, 0);
      assert.ok(await key("Repeat").isDisabled());
      const initial = await obs.innerText();
      await key("X minus","right").hover();
      await page.mouse.down();
      await wait(600);
      assert.equal(sent.length, 0, "Step must not turn a held pointer into continuous motion");
      await page.mouse.up();
      await obs.filter({hasNotText:initial}).waitFor();
      await state("READY");
      await stable();
      assert.equal(sent.length,1);
      assert.equal(sent[0].action,"move_relative");
      assert.equal(commands().length,1);
      assert.match(await page.locator("#rightState").innerText(), /X 135\b/);
      await command("Repeat");
      assert.match(await page.locator("#rightState").innerText(), /X 125\b/);
      await click("5 degrees", "left");
      assert.ok(await key("Repeat").isDisabled());
      await command("Yaw plus", "left");
      await command("Repeat");
      await command("Close", "left");
      assert.ok(await key("Repeat").isDisabled());
      assert.ok(await hint.isVisible());
      assert.match(await hint.innerText(), /Check grip/i);
      assert.deepEqual(commands().map(({command:c}) =>
        [c.arm,c.axis || c.action,c.delta_mm || c.delta_deg || c.value]), [
          ["right","x",-10], ["right","x",-10],
          ["left","yaw",5], ["left","yaw",5], ["left","gripper","close"]
        ]);
      tests.push("default_step_5mm_5deg", "press_and_release_only_one_step", "single_click_translation_rotation_grip", "repeat_cleared_on_change_grip");

      await click("Pair actions");
      await click("10 mm", "left");
      await click("X minus", "left");
      assert.ok(await key("Execute").isDisabled());
      await click("X plus", "right");
      assert.ok(await key("Execute").isEnabled());
      await click("Clear", "left");
      assert.ok(await key("Execute").isDisabled());
      assert.equal(await key("X plus","right").getAttribute("aria-pressed"),"true");
      await click("Pair actions");
      assert.equal(commands().length,5);
      assert.ok(await page.locator("#execute").isHidden());
      assert.equal(await key("X plus","right").getAttribute("aria-pressed"),"false");
      await command("X plus", "right");
      assert.equal(commands().at(-1).command.arm, "right");
      assert.match(await page.locator("#leftState").innerText(), /X -145\b/);
      assert.match(await page.locator("#rightState").innerText(), /X 135\b/);
      tests.push("per_panel_clear","leave_pair_discards_selection");

      const start = commands().length;
      await click("Pair actions");
      assert.ok(await key("Repeat").isDisabled());
      await click("X minus", "left");
      await click("X plus", "right");
      assert.equal(commands().length, start);
      await command("Execute");
      const dual = commands().slice(start);
      assert.equal(dual.length, 1);
      assert.equal(dual[0].command.action, "dual");
      assert.equal(dual[0].mock_steps, 2, "Arm motions were serialized");
      assert.deepEqual(dual[0].after.left.xyz, [-155, 0, 130]);
      assert.deepEqual(dual[0].after.right.xyz, [145, 0, 130]);
      assert.equal(dual[0].after.left.opening, 0);
      assert.ok(await key("Execute").isDisabled());
      await command("Repeat");
      const repeated = commands().at(-1);
      assert.equal(repeated.command.action, "dual");
      assert.equal(repeated.mock_steps, 2);
      assert.deepEqual(repeated.after.left.xyz, [-165, 0, 130]);
      assert.deepEqual(repeated.after.right.xyz, [155, 0, 130]);
      tests.push("paired_step_repeat");

      await click("Open", "left");
      await click("Yaw minus", "right");
      await command("Execute");
      const mixed = commands().at(-1);
      assert.equal(mixed.command.action, "dual");
      assert.equal(mixed.after.left.opening, 1);
      assert.doesNotMatch(await hint.textContent(), /Check grip/i);
      assert.notDeepEqual(mixed.after.right.quat, mixed.before.right.quat);
      assert.ok(await key("Repeat").isDisabled());
      tests.push("paired_grip_rotation");

      await click("Travel", "left");
      await checkTravel("left", true);
      await checkTravel("right", false);
      await click("100 mm", "left");
      await click("Y plus", "left");
      await click("Travel", "right");
      await click("100 mm", "right");
      await click("Z plus", "right");
      await click("Execute");
      await state("EXECUTING");
      await wait(150);
      await click("Stop");
      await state("PAUSED");
      const partial = commands().at(-1);
      assert.equal(partial.command.action, "dual");
      assert.equal(partial.outcome, "stopped");
      assert.ok(partial.mock_steps > 0 && partial.mock_steps < 20);
      assert.equal(partial.after.left.xyz[1], 5 * partial.mock_steps);
      assert.equal(partial.after.right.xyz[2], 130 + 5 * partial.mock_steps);
      await click("Resume");
      await state("READY");
      assert.ok(await page.locator("#execute").isHidden());
      assert.equal(await key("Pair actions").getAttribute("aria-pressed"),"false");
      for (const side of ["left", "right"]) await checkDefault(side);
      await stable();
      tests.push("paired_step_stop_resume");

      await click("Travel", "right");
      await click("50 mm", "right");
      await command("Y plus", "right");
      assert.equal(commands().at(-1).command.delta_mm, 50);
      await checkDefault("right");
      await command("Y minus", "right");
      assert.equal(commands().at(-1).command.delta_mm, -5);
      await click("20 mm", "right");
      await command("Y minus", "right");
      assert.equal(commands().at(-1).command.delta_mm, -20);
      await checkDefault("right");
      tests.push("travel_per_arm_reset_and_no_large_repeat");

      await click("90 degrees", "right");
      await command("Pitch minus", "right");
      assert.match(await tilt.innerText(), /\b90°/);
      tests.push("tilt_readout", "closed_grip_hint");
    } else {
      await key("X minus","right").click({button:"right"});
      assert.equal(sent.length, 0, "Secondary click started motion");
      tests.push("ignore_secondary_button");
      async function hold(name, end, side = "right") {
        const pair = side === "pair";
        const button = key(name, pair ? undefined : side);
        const xyz = arm => page.locator("#" + arm + "State code:not(.quat)");
        const reading = name.startsWith("Yaw") ? page.locator("#" + side + "State .quat")
          : xyz(pair ? "right" : side);
        const start = await reading.innerText();
        const leftStart = pair && await xyz("left").innerText();
        const mark = sent.length;
        await button.hover();
        await page.mouse.down();
        // Require actual observed movement while still pressed. The first
        // gesture must also cross a second chunk and need lease renewal.
        try {
          await reading.filter({hasNotText:start}).waitFor();
          if (pair) await xyz("left").filter({hasNotText:leftStart}).waitFor();
        } catch (error) {
          console.error(name, "no live update", await page.locator("#status").innerText(),
            summary(), sent.slice(mark, mark + 3).map(m => m.action), errors);
          throw error;
        }
        if (end === "up") {
          const first = await reading.innerText();
          await reading.filter({hasNotText:first}).waitFor();
        }
        if (end === "up") await page.mouse.up();
        if (end === "leave") await page.mouse.move(10, 10);
        if (end === "cancel") await button.dispatchEvent("pointercancel", {pointerId:1, isPrimary:true});
        if (end === "capture") await button.evaluate(el => el.releasePointerCapture(1));
        if (end === "blur") await page.evaluate(() => window.dispatchEvent(new Event("blur")));
        if (end === "pagehide") await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
        if (end === "stop") await key("Stop").press("Enter");
        await state(end === "stop" ? "PAUSED" : "READY");
        if (end !== "up") await page.mouse.up();
        await stable();
        const gestures = sent.slice(mark);
        const actions = gestures.map(m => m.action);
        assert.equal(actions[0], pair ? "hold_pair" : "hold_start");
        assert.equal(actions.at(-1), end === "stop" ? "stop" : "hold_release", end);
        assert.ok(actions.slice(1,-1).every(a => a === "hold_ping"), "Duplicate start or end");
        for (const packet of gestures.slice(1)) {
          if (packet.action !== "stop") assert.equal(packet.hold_id, gestures[0].command_id);
        }
        const release = rowsOf("events").find(e => end === "stop"
          ? e.event === "stop" && e.command_id === gestures.at(-1).command_id
          : e.event === "hold_release" && e.hold_id === gestures[0].command_id);
        assert.ok(release, "Server did not receive " + end);
        assert.equal(summary().mock_steps, release.step, "Motion continued after " + end);
        const rows = commands().filter(row => row.hold_id === gestures[0].command_id);
        assert.ok(rows.length >= (end === "up" ? 2 : 1), end + " produced too few chunks");
        const [axis, sign] = name.toLowerCase().split(" ");
        for (const row of rows) {
          if (pair) {
            assert.equal(row.command.action, "dual");
            assert.equal(row.command.left.delta_mm, -5);
            assert.equal(row.command.right.delta_mm, 5);
            const distance = 5 * row.mock_steps;
            assert.equal(row.after.left.xyz[0], row.before.left.xyz[0] - distance);
            assert.equal(row.after.right.xyz[0], row.before.right.xyz[0] + distance);
          } else {
            assert.equal(row.command.arm, side);
            assert.equal(row.command.axis, axis);
            const delta = axis === "yaw" ? row.command.delta_deg : row.command.delta_mm;
            assert.equal(delta, sign === "plus" ? 5 : -5);
            const other = side === "left" ? "right" : "left";
            assert.deepEqual(row.after[other], row.before[other]);
          }
        }
        if (end === "up") assert.ok(actions.includes("hold_ping"), "No hold renewal");
        tests.push("hold_" + side + "_" + end);
      }
      await hold("X minus", "up");
      await hold("Yaw plus", "cancel");
      await hold("Y minus", "leave");
      await hold("X plus", "capture");
      await hold("Z plus", "blur");
      await hold("Y plus", "pagehide");
      await hold("Yaw minus", "stop");
      const stopped = await page.locator("#rightState").innerText();
      await click("Resume");
      await state("READY");
      await hold("X plus", "leave", "left");
      assert.equal(await page.locator("#rightState").innerText(), stopped);
      tests.push("stop_resume_other_arm");
      for (const grip of ["Close","Open"]) {
        const count = commands().length;
        await command(grip, "left");
        const fresh = commands().slice(count);
        assert.equal(fresh.length, 1);
        assert.equal(fresh[0].command.action, "gripper");
        assert.equal(fresh[0].command.arm, "left");
        assert.equal(fresh[0].command.value, grip.toLowerCase());
        assert.equal(await page.locator("#leftState meter").getAttribute("value"), grip === "Close" ? "0" : "1");
        if (grip === "Close") assert.ok(await hint.isVisible());
        assert.equal(/Check grip/i.test(await hint.textContent()), grip === "Close");
      }
      tests.push("hold_5mm_5deg", "single_click_gripper", "closed_grip_hint");
      await click("Pair directions");
      for (const end of ["up", "stop"]) {
        assert.equal(await key("Pair directions").getAttribute("aria-pressed"), "true");
        const mark = sent.length;
        await click("X minus", "left");
        assert.ok(await key("Hold together").isDisabled());
        await click("X plus", "right");
        assert.equal(sent.length, mark, "Choosing directions must not move either arm");
        await hold("Hold together", end, "pair");
        if (end === "up") assert.ok(await key("Hold together").isDisabled());
      }
      const pairStopped = await page.locator("#states").innerText();
      await click("Resume");
      await state("READY");
      assert.equal(await key("Pair directions").getAttribute("aria-pressed"), "false");
      assert.equal(await page.locator("#states").innerText(), pairStopped);
      await hold("Y minus", "up", "left");
      tests.push("paired_stop_resume_single_arm");
    }
    await click("Give up");
    await click("End episode");
    await state("ENDED");
    assert.equal(summary().reason, "give_up");
    assert.deepEqual(errors, []);
    return {mode, tests, mock_steps:summary().mock_steps};
  } finally {
    child.kill("SIGTERM");
    const force = setTimeout(() => child.kill("SIGKILL"), 5000);
    await closed;
    clearTimeout(force);
    await context.close();
  }
}

async function main() {
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "skydive-controls-"));
  let browser;
  try {
    for (const name of ["bridge","frontend","mock"]) {
      fs.cpSync(path.join(root,name), path.join(work,name), {recursive:true});
    }
    browser = await chromium.launch({executablePath:process.env.CHROME_BIN || "/usr/bin/google-chrome",
      headless:true, chromiumSandbox:true, args:["--disable-gpu", "--disable-background-networking"]});
    for (const mode of ["step","hold"]) console.log(JSON.stringify(await exercise(browser, work, mode)));
  } finally {
    if (browser) await browser.close();
    fs.rmSync(work, {recursive:true, force:true});
  }
}

main().catch(error => {console.error(error); process.exitCode = 1;});
