// Run only against a fresh script episode: node tests/real_stream.cjs real_<id>
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {setTimeout:delay} = require("node:timers/promises");
const {chromium} = require("playwright");

const id = process.argv[2];
assert(/^real_[0-9a-zA-Z_]+$/.test(id));
const folder = "results/"+id+"/";
const read = name => JSON.parse(fs.readFileSync(folder+name+".json"));
const rows = (name="commands") => fs.readFileSync(folder+name+".jsonl","utf8").trim().split("\n").map(JSON.parse);
const cfg = read("manifest"), hold = cfg.control_mode==="hold";
assert.equal(cfg.operator,"script");
assert.equal(cfg.backend,"robodojo");
assert(hold || cfg.control_mode==="step");
assert.equal(read("summary").native_steps,0);
assert(!fs.existsSync(folder+"stream_check.json"));
const url = "http://127.0.0.1:"+cfg.port;

// Sample decoded, visible images only during execution. Each changed JPEG counts
// at most once per browser animation frame. Nothing retains an image sequence.
function watchViews() {
  const get = id => document.getElementById(id);
  const stream = get("stream"), initial = Number(stream.dataset.painted);
  const views = ["head","left","right"].map(id => ({id, last:get(id).src}));
  const changes = {head:0,left:0,right:0}, recent = [];
  let first, last, maxGap=0, raf, seen=initial, displayedRate;
  function sample(t) {
    raf = requestAnimationFrame(sample);
    const painted=Number(stream.dataset.painted);
    if (painted===seen || get("status").dataset.state !== "EXECUTING" || document.hidden) return;
    seen=painted;
    if (stream.dataset.fps) displayedRate=Number(stream.dataset.fps);
    for (const view of views) {
      const {id}=view, img=get(id); // A commit replaces all three image elements.
      if (!img.complete || !img.naturalWidth || !img.clientWidth || !img.clientHeight) continue;
      const src = img.src;
      if (src===view.last || !src.startsWith("data:image/jpeg;base64,")) continue;
      view.last = src;
      changes[id]++;
      if (id!=="head") continue;
      if (first===undefined) first=t;
      else maxGap=Math.max(maxGap,t-last);
      last=t;
      recent.push(t);
      while (recent[0]<t-1000) recent.shift();
    }
  }
  raf=requestAnimationFrame(sample);
  return () => {
    cancelAnimationFrame(raf);
    const rate = (n,start) => n>1 ? +((n-1)*1000/(last-start)).toFixed(2) : null;
    return {
      preview_commits:Number(stream.dataset.painted)-initial, changed_frames:changes,
      head_span_ms:Math.round(last-first)||0, max_head_gap_ms:Math.round(maxGap),
      head_fps:rate(changes.head,first), recent_head_fps:rate(recent.length,recent[0]),
      ui_recent_fps:displayedRate
    };
  };
}

async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN||"/usr/bin/google-chrome",
    chromiumSandbox:true,headless:true,args:["--disable-gpu","--disable-background-networking"]});
  const report = {id,control_mode:cfg.control_mode,purpose:"motion_stream_ui_only",
    fps_basis:"Changed head JPEGs at browser rAF during EXECUTING, first to last, recent window 1 s"};
  try {
    const ctx = await browser.newContext({viewport:{width:1440,height:900}});
    const health = await (await ctx.request.get(url+"/health")).json();
    assert.equal(health.episode_id,id);
    assert.equal(health.backend,cfg.backend);
    assert.equal(health.control_mode,cfg.control_mode);
    assert.equal(health.status,"READY");
    const page = await ctx.newPage();
    page.setDefaultTimeout(10000);
    page.on("pageerror",error=>console.error(error.message));
    const key = (name,arm) => (arm?page.locator("#panel-"+arm):page).getByRole("button",{name,exact:true});
    const state = goal => page.locator("#status[data-state="+goal+"]").waitFor({timeout:30000});
    const snapshot = () => page.evaluate(() => ({
      state:document.getElementById("status").dataset.state,
      obs:document.getElementById("obs").textContent,
      pose:document.getElementById("states").textContent,
      painted:document.getElementById("stream").dataset.painted
    }));
    const stationary = async () => {
      const before = await snapshot(), steps = read("summary").native_steps;
      assert.equal(before.state,"READY");
      await delay(850);
      assert.deepEqual(await snapshot(),before);
      assert.equal(read("summary").native_steps,steps);
      return steps;
    };
    await page.goto(url);
    await state("READY");
    assert.equal(read("summary").native_steps,0);
    assert.equal(read("summary").attempts,0);
    assert.equal(await page.locator("body").getAttribute("data-control-mode"),cfg.control_mode);

    let done=0;
    async function motion(label,element,ms,stop) {
      await element.hover();
      const before = await snapshot();
      const watch = await page.evaluateHandle(watchViews);
      const timing = {};
      if (hold) {
        await page.mouse.down();
        const start=Date.now();
        try {
          await delay(ms);
          timing.held_ms=Date.now()-start;
          assert.equal((await snapshot()).state,"EXECUTING","Hold ended before release");
          // The pointer stays on Hold together while the keyboard activates Stop.
          if (stop) await key("Stop").press("Enter");
        } finally { await page.mouse.up(); }
      } else {
        await element.click();
        await state("EXECUTING");
        if (stop) {
          await page.waitForFunction(n=>Number(document.getElementById("stream").dataset.painted)>=n+4,
            Number(before.painted));
          await key("Stop").click();
        } else {
          for (const b of [key("X plus","left"),key("Execute"),key("Repeat")]) {
            assert(await b.isDisabled());
            // A normal locator.click waits until READY, then issues a new action.
            const rect=await b.boundingBox();
            await page.mouse.click(rect.x+rect.width/2,rect.y+rect.height/2);
          }
        }
      }
      const end=Date.now();
      await state(stop?"PAUSED":"READY");
      if (hold || stop) timing.settle_ms=Date.now()-end;
      const video = await watch.evaluate(f=>f());
      await watch.dispose();
      const batch=rows().slice(done);
      done+=batch.length;
      report[label]={...video,...timing,commands:batch.length,
        native_steps:batch.reduce((n,r)=>n+r.native_steps,0)};
      console.log(label,report[label]);
      assert.notEqual((await snapshot()).obs,before.obs);
      if (hold) {
        assert(batch[0].hold_id && batch.every(r=>r.hold_id===batch[0].hold_id));
      } else assert.equal(batch.length,1);
      return batch;
    }

    if (!hold) await key("90 degrees","right").click();
    const pitch=key("Pitch minus","right");
    if (!hold) await pitch.click();
    const first=await motion("right_pitch",hold?pitch:key("Execute"),2000,false);
    assert(first.every(({command:c})=>c.arm==="right" && c.axis==="pitch" && c.delta_deg===(hold?-5:-90)));
    const q=first[0].before.right.quat, p=first.at(-1).after.right.quat;
    const cosine=Math.abs(q.reduce((s,x,i)=>s+x*p[i],0))/(Math.hypot(...q)*Math.hypot(...p));
    report.right_pitch.rotation_deg=+(360*Math.acos(Math.min(1,cosine))/Math.PI).toFixed(2);
    if (hold) {
      report.steps_after_release=await stationary();
      await key("Pair directions").click();
      await key("X minus","left").click();
      await key("X plus","right").click();
    } else {
      await key("90 degrees","left").click();
      await key("Pitch minus","left").click();
    }
    const second=await motion("interrupted",key(hold?"Hold together":"Execute"),1600,true);
    const paused=report.steps_paused=read("summary").native_steps;
    await key("Resume").click();
    await state("READY");
    report.steps_after_resume=await stationary();
    assert.equal(report.steps_after_resume,paused);
    if (hold) {
      const delta = side=>+(second.at(-1).after[side].xyz[0]-second[0].before[side].xyz[0]).toFixed(3);
      report.interrupted.delta_x_mm={left:delta("left"),right:delta("right")};
      report.interrupted.simultaneous_steps=second.reduce((s,r)=>s+r.simultaneous_steps,0);
      const prev = await snapshot();
      await key("Close","left").click();
      await page.waitForFunction(obs=>document.getElementById("obs").textContent!==obs,prev.obs);
      await state("READY");
      await stationary();
      const grip=rows().slice(done);
      report.close_count=grip.length;
      assert.equal(grip.length,1);
      assert.equal(grip[0].command.arm,"left");
      assert.equal(grip[0].command.value,"close");
      assert(grip[0].after.left.opening<.1);
    } else {
      report.interrupted.planned_steps=second[0].planned_steps;
      assert(await key("Repeat").isDisabled());
    }
    await key("Give up").click();
    await key("End episode").click();
    await state("ENDED");

    for (const video of [report.right_pitch,report.interrupted]) {
      assert(video.preview_commits>=3 && video.changed_frames.head>=3 && video.head_fps>0,
        "Too few changed head frames during execution");
      assert(video.changed_frames[video===report.right_pitch?"right":"left"]>=2,"Wrist video stalled");
    }
    if (hold) {
      const events=rows("events");
      assert.equal(events.filter(e=>e.event==="hold_release" && e.hold_id===first[0].hold_id).length,1);
      assert(!events.some(e=>e.event==="hold_timeout"));
      assert(first.length>1 && report.right_pitch.rotation_deg>1);
      assert(second.every(r=>r.command.action==="dual"));
      const dx=report.interrupted.delta_x_mm;
      assert(dx.left < -3 && dx.right > 3 && report.interrupted.simultaneous_steps>0);
      assert(report.interrupted.changed_frames.right>=2);
    } else {
      assert.equal(first[0].outcome,"completed");
      assert(report.right_pitch.rotation_deg>75);
      assert.equal(second[0].outcome,"stopped");
      assert(second[0].native_steps>0 && second[0].native_steps<second[0].planned_steps);
    }
    report.passed=true;
  } catch (e) {
    report.passed=false;
    report.error=e.message.slice(0,250);
    throw e;
  } finally {
    await browser.close();
    if (report.right_pitch) fs.writeFileSync(folder+"stream_check.json",JSON.stringify(report,null,2)+"\n",{flag:"wx"});
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
