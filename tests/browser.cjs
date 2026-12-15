// Launch a fresh, temporary headless Chromium profile against a test-only mock run.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "..");
const options = JSON.parse(fs.readFileSync(path.join(root, "runtime/server.json")));
const dir = path.join(root, "results", options.run_id);
const summary = () => JSON.parse(fs.readFileSync(path.join(dir, "summary.json")));
const initial = summary();
assert.equal(initial.backend, "mock");
assert.equal(initial.operator, "script", "Never automate a human or Skydive run");
assert.equal(initial.control_mode, "step");
assert.equal(initial.status, "READY");
assert.equal(initial.attempts, 0);
const url = "http://127.0.0.1:" + options.port + "/";
const errors = [];
const report = {scenario:initial.scenario, run_id: options.run_id, viewports: [], tests:[]};

async function check() {
  const browser = await chromium.launch({executablePath: process.env.CHROME_BIN || "/usr/bin/google-chrome",
    headless: true, chromiumSandbox: true, args: ["--disable-gpu", "--disable-background-networking"]});
  try {
    const context = await browser.newContext({viewport: {width:1280, height:800}});
    const page = await context.newPage();
    const checkHealth = await context.request.get(url + "health");
    assert.equal((await checkHealth.json()).episode_id, options.run_id);
    page.setDefaultTimeout(6000);
    page.on("pageerror", e => errors.push(String(e)));
    page.on("request", req => { if (!req.url().startsWith(url)) errors.push(req.url()); });
    const wait = value => page.locator('#status[data-state="' + value + '"]').waitFor();
    const key = name => page.getByRole("button",{name, exact:true});
    const click = name => key(name).click();
    const select = async (side, labels) => {
      const panel = page.locator("#panel-" + side);
      for (const name of labels) await panel.getByRole("button", {name, exact:true}).click();
    };
    const act = async (side, labels, terminal=false) => {
      assert.equal(await key("Pair actions").getAttribute("aria-pressed"),"false");
      const before = await page.locator("#obs").textContent();
      await select(side, labels);
      await page.waitForFunction(old => document.querySelector("#obs").textContent !== old, before);
      await wait(terminal ? "ENDED" : "READY");
    };
    const checkReset = async side => {
      const panel = page.locator("#panel-" + side);
      assert.equal(await panel.getByRole("button", {name:"5 mm", exact:true}).getAttribute("aria-pressed"), "true");
      assert.equal(await panel.getByRole("button", {name:"Travel", exact:true}).getAttribute("aria-pressed"), "false");
      assert.ok(await key("Repeat").isDisabled());
    };
    await page.goto(url);
    await wait("READY");
    for (const side of ["left", "right"]) assert.ok(await page.locator("#panel-" + side).isVisible());
    assert.equal(await key("Pair actions").getAttribute("aria-pressed"),"false");
    assert.equal(await page.locator("#execute").isVisible(),false);
    for (const [width,height] of [[1280,800],[1440,900],[1280,680]]) {
      await page.setViewportSize({width,height});
      const layout = await page.evaluate(() => ({
        overflow: document.documentElement.scrollHeight > innerHeight || document.documentElement.scrollWidth > innerWidth,
        outside: [...document.querySelectorAll("main button,footer button,figure")].filter(b => {
          const {x,y,right,bottom}=b.getBoundingClientRect();
          return x < 0 || y < 0 || right > innerWidth || bottom > innerHeight;
        }).length,
        images: [...document.images].filter(img => img.complete && img.naturalWidth > 400).length,
        views: new Set([...document.images].map(img => img.src)).size,
      }));
      report.viewports.push({width,height,...layout});
      if(process.argv.includes("--preview")) {
        await page.screenshot({path:path.join(root,"test/general_pickup",options.run_id+"-"+height+".png")});
      }
      assert.deepEqual(layout,{overflow:false,outside:0,images:3,views:3});
    }
    await page.setViewportSize({width:1280,height:800});
    const other = await page.context().newPage();
    await other.goto(url);
    await other.locator("#status[data-state=BUSY]").waitFor();
    await other.close();
    report.tests.push("exclusive_controller");
    if (initial.scenario === "sequence") {
      await act("left", ["20 mm","X plus"]);
      await checkReset("left");
      await act("right", ["15 degrees","Yaw plus"]);
      await act("left", ["Close"]);
      assert.match(await page.locator("#panel-left .gripHint").innerText(), /Check grip/i);
      await act("right", ["10 mm","Z minus"],true);
      assert.equal(summary().reason,"sequence_pass");
      report.tests.push("sequence");
    } else if (initial.scenario === "pickup" && process.argv.includes("--dual")) {
      const before = await page.locator("#obs").textContent();
      await click("Pair actions");
      await select("left", ["20 mm","X minus"]);
      assert.ok(await key("Execute").isDisabled());
      await select("right", ["10 mm","Y plus"]);
      assert.equal(summary().attempts,0);
      await click("Execute");
      await page.waitForFunction(old => document.querySelector("#obs").textContent !== old, before);
      await wait("READY");
      assert.equal(await key("Pair actions").getAttribute("aria-pressed"),"true");
      await checkReset("left");
      assert.equal(summary().attempts,1);
      assert.equal(summary().mock_steps,4);
      assert.match(await page.locator("#leftState").innerText(), /X -165\b/);
      assert.match(await page.locator("#rightState").innerText(), /Y 10\b/);
      await click("Give up"); await click("End episode"); await wait("ENDED");
      assert.equal(summary().reason,"give_up");
      report.tests.push("paired_translation");
    } else if (initial.scenario === "pickup" && process.argv.includes("--interrupt")) {
      await select("right", ["Travel","100 mm","Z minus"]);
      await wait("EXECUTING");
      await page.waitForTimeout(230);
      await click("Stop"); await wait("PAUSED");
      const right = await page.locator("#rightState code:not(.quat)").textContent();
      assert.ok(summary().mock_steps > 0 && summary().mock_steps < 20);
      await click("Resume"); await wait("READY");
      await checkReset("right");
      assert.equal(await page.locator("#execute").isVisible(),false);
      await act("left", ["10 mm","X plus"]);
      assert.equal(await page.locator("#rightState code:not(.quat)").textContent(),right);
      assert.match(await page.locator("#leftState code:not(.quat)").textContent(), /X -135/);
      report.tests.push("stop_resume_other_arm");
      await page.reload();
      await wait("PAUSED");
      await click("Resume"); await wait("READY");
      assert.equal(await page.locator("#rightState code:not(.quat)").textContent(),right);
      report.tests.push("reconnect");
      await click("Give up"); await click("End episode"); await wait("ENDED");
      assert.equal(summary().reason,"give_up");
    } else if (initial.scenario === "pickup") {
      await act("right", ["Travel","100 mm","Z minus"]);
      await checkReset("right");
      await act("right", ["10 mm","Z minus"]);
      await act("right", ["Close"]);
      assert.match(await page.locator("#rightState").textContent(),/40%/);
      await act("right", ["Travel","100 mm","Z plus"]);
      await checkReset("right");
      await act("right", ["10 mm","Z plus"],true);
      assert.equal(summary().reason,"mock_pickup");
      report.tests.push("pickup");
    } else {
      await act("right", ["10 mm","Z minus"]);
      assert.match(await page.locator("#preview").textContent(),/failed|timeout/i);
      assert.equal(summary().mock_steps,0);
      report.tests.push("planner_recovery");
    }
    assert.deepEqual(errors,[]);
    report.mock_steps = summary().mock_steps;
    fs.writeFileSync(path.join(dir,"browser.json"),JSON.stringify(report,null,2)+"\n");
    console.log(JSON.stringify(report));
  } finally { await browser.close(); }
}
check().catch(e => {console.error(e,report,errors); process.exitCode=1});
