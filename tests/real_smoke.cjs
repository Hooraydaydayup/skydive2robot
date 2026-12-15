// Explicit opt-in smoke test. No contact with an operator episode or grasp policy.
"use strict";
const {chromium} = require("playwright");
const fs = require("node:fs");
const assert = require("node:assert/strict");
const {setTimeout:wait} = require("node:timers/promises");
const id = process.argv[2];
assert(/^real_[0-9a-zA-Z_]+$/.test(id));
const dir = "results/" + id + "/";
const read = file => JSON.parse(fs.readFileSync(dir+file+".json"));
const cfg = read("manifest");
assert.equal(cfg.operator,"script");
assert.equal(cfg.backend,"robodojo");
assert.equal(cfg.control_mode,"step");
assert.equal(read("summary").native_steps,0);
const base = "http://127.0.0.1:" + cfg.port;
async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN||"/usr/bin/google-chrome",
    headless:true, chromiumSandbox:true, args:["--disable-gpu","--disable-background-networking"]});
  try {
    const context = await browser.newContext({viewport:{width:1280,height:800}});
    assert.equal((await (await context.request.get(base+"/health")).json()).episode_id,id);
    const page = await context.newPage();
    const click = (name, side) => (side ? page.locator("#panel-" + side) : page)
      .getByRole("button",{name,exact:true}).click({timeout:4000});
    const state = name => page.locator("#status[data-state="+name+"]").waitFor({timeout:30000});
    const obs = () => page.locator("#obs").innerText();
    const report = {id, purpose:"button_smoke_only", initial_steps:0};
    const move = async (side, size, direction) => {
      const last = await obs();
      if (size) await click(size, side);
      await click(direction, side);
      await click("Execute");
      await page.locator("#obs").filter({hasNotText:last}).waitFor({timeout:15000});
      await state("READY");
      console.log(direction,await obs(),await page.locator("#preview").innerText());
    };
    await page.goto(base);
    await state("READY");
    await wait(1500);
    assert.equal(read("summary").native_steps,0);
    await click("90 degrees", "right");
    await click("Pitch minus", "right");
    await click("Execute");
    await state("EXECUTING");
    await wait(450);
    await click("Stop");
    await state("PAUSED");
    const paused = read("summary").native_steps;
    assert(paused>0);
    await click("Resume");
    await state("READY");
    assert(await page.getByRole("button",{name:"Repeat",exact:true}).isDisabled());
    await wait(1200);
    report.after_resume = read("summary").native_steps;
    report.paused = paused;
    assert.equal(report.after_resume,paused);
    for (const side of ["left", "right"]) {
      const sign = side === "left" ? "plus" : "minus";
      await move(side, "10 mm", "X " + sign);
      await move(side, "5 degrees", "Yaw " + sign);
      await move(side, null, "Close");
      await move(side, null, "Open");
    }
    const rows = fs.readFileSync(dir+"commands.jsonl","utf8").trim().split("\n").map(JSON.parse);
    report.command_count=rows.length;
    report.stop_planned=rows[0].planned_steps;
    report.stop_actual=rows[0].native_steps;
    report.outcomes=rows.map(r=>r.outcome);
    report.measurements=rows.map(r=>{
      const other=r.command.arm==="left"?"right":"left", arm=r.command.arm;
      const delta = side=>r.after[side].xyz.map((n,i)=>+(n-r.before[side].xyz[i]).toFixed(3));
      return {arm,action:r.command.axis || r.command.value,steps:r.native_steps,
        xyz_change_mm:delta(arm),other_xyz_change_mm:delta(other),opening:r.after[arm].opening};
    });
    report.native_steps=read("summary").native_steps;
    await click("Give up");
    await click("End episode");
    await state("ENDED");
    fs.writeFileSync(dir+"smoke.json",JSON.stringify(report,null,2)+"\n",{flag:"wx"});
    assert.equal(rows.length,9);
    assert.equal(rows[0].outcome,"stopped");
    assert(rows.slice(1).every(r=>r.outcome==="completed"));
    assert(rows[0].native_steps < rows[0].planned_steps);
    assert(rows.slice(1,5).every(r=>r.command.arm==="left"));
    assert(rows.slice(5).every(r=>r.command.arm==="right"));
    for (let i of [1,5]) {
      assert(Math.abs(report.measurements[i].xyz_change_mm[0])>5);
      assert(report.measurements[i+2].opening<.1);
      assert(report.measurements[i+3].opening>.9);
    }
    console.log("Smoke complete",report.native_steps);
  } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
