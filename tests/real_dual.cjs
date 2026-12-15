// opt-in script-run check of synchronous two-arm UI controls, with no grasp target
"use strict";
const fs = require("node:fs");
const {chromium} = require("playwright");
const {setTimeout:delay} = require("node:timers/promises");
const assert = require("node:assert/strict");
const id = process.argv[2];
assert(/^real_[0-9a-zA-Z_]+$/.test(id));
const folder = "results/"+id+"/";
const read = name => JSON.parse(fs.readFileSync(folder+name+".json"));
const cfg = read("manifest"), hold=cfg.control_mode==="hold";
assert.equal(cfg.operator,"script");
assert.equal(cfg.backend,"robodojo");
assert.equal(read("summary").native_steps,0);
const url = "http://127.0.0.1:"+cfg.port;
async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN||"/usr/bin/google-chrome",
    chromiumSandbox:true,headless:true,args:["--disable-gpu","--disable-background-networking"]});
  try {
    const ctx = await browser.newContext({viewport:{width:1440,height:900}});
    assert.equal((await (await ctx.request.get(url+"/health")).json()).episode_id,id);
    const page = await ctx.newPage();
    page.setDefaultTimeout(8000);
    page.on("pageerror",error=>console.error(error.message));
    const key = (name,arm) => (arm?page.locator("#panel-"+arm):page).getByRole("button",{name,exact:true});
    const state = goal => page.locator("#status[data-state="+goal+"]").waitFor({timeout:20000});
    const rows = () => fs.readFileSync(folder+"commands.jsonl","utf8").trim().split("\n").map(JSON.parse);
    const obs = () => page.locator("#obs").innerText();
    const ready = async () => {await state("READY");console.log(await obs(),await page.locator("#preview").innerText());};
    await page.goto(url);
    await ready();
    const pair = key(hold ? "Pair directions" : "Pair actions");
    await pair.click();
    if (!hold) {
      await key("20 mm","left").click();
      await key("10 mm","right").click();
    }
    await key("X minus","left").click();
    await key("Y plus","right").click();
    assert.equal(read("summary").native_steps,0);
    if (hold) {
      await key("Hold together").hover();
      await page.mouse.down();
      try { await delay(1550); } finally { await page.mouse.up(); }
    } else await key("Execute").click();
    await ready();
    const first=rows();
    console.log(first.map(r=>[r.simultaneous_steps,r.native_steps,r.note]));
    assert(first.every(r=>r.command.action==="dual"));
    if (!hold) assert.equal(first.length,1);
    assert(first.some(r=>r.simultaneous_steps>0));
    const last=first.at(-1), initial=first[0].before;
    assert(last.after.left.xyz[0]<initial.left.xyz[0]-3 && last.after.right.xyz[1]>initial.right.xyz[1]+3);
    assert.equal(await pair.getAttribute("aria-pressed"),"true");
    if (!hold) {
      await key("90 degrees","left").click();
      await key("90 degrees","right").click();
    }
    for(const arm of ["left","right"]) await key("Pitch minus",arm).click();
    if (hold) {await key("Hold together").hover();await page.mouse.down();}
    else await key("Execute").click();
    await state("EXECUTING");
    await delay(485);
    if (hold) {await key("Stop").press("Enter");await page.mouse.up();}
    else await key("Stop").click();
    await state("PAUSED");
    const paused=read("summary").native_steps;
    await key("Resume").click();
    await ready();
    await delay(700);
    const resumed=read("summary").native_steps;
    assert.equal(paused,resumed);
    assert(paused>last.step_end);
    const stopped=rows().at(-1).after;
    assert.equal(await pair.getAttribute("aria-pressed"),"false");
    const beforeGrip = await obs();
    await key("Close","left").click();
    await page.locator("#obs").filter({hasNotText:beforeGrip}).waitFor();
    await ready();
    const check=rows().at(-1);
    assert.equal(check.command.arm,"left");
    assert(check.after.left.opening<.1 && check.after.right.opening>.9);
    const unchanged=Math.hypot(...check.after.right.xyz.map((x,i)=>x-stopped.right.xyz[i]));
    assert(unchanged<3);
    const data={id,control_mode:cfg.control_mode,purpose:"dual_ui_smoke_only",first_command_count:first.length,
      first_native_steps:last.step_end,first_simultaneous_steps:first.reduce((n,r)=>n+r.simultaneous_steps,0),
      first_deltas_mm:{left_x:last.after.left.xyz[0]-initial.left.xyz[0],right_y:last.after.right.xyz[1]-initial.right.xyz[1]},
      paused,resumed,unselected_arm_change_mm:unchanged,after_left_grip:check.step_end};
    await key("Give up").click();
    await key("End episode").click();
    await state("ENDED");
    fs.writeFileSync(folder+"dual_smoke.json",JSON.stringify(data,null,2)+"\n",{flag:"wx"});
    console.log(data);
  } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
