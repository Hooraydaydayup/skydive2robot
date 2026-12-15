// Human-readable inputs for step or hold browser acceptance on a script-labelled episode.
// No page internals or task coordinates. Each line ends by printing the visible readouts.
const { chromium } = require('playwright');
const fs = require('node:fs');
const readline = require('node:readline');
const assert = require('node:assert/strict');
const id = process.argv[2];
assert(/^real_[0-9a-zA-Z_]+$/.test(id));
const config = JSON.parse(fs.readFileSync('results/' + id + '/manifest.json'));
assert.equal(config.operator,'script');
assert.equal(config.backend,'robodojo');
const base = 'http://127.0.0.1:' + config.port;
const out = 'test/general_pickup/' + id;
fs.mkdirSync(out,{recursive:true});
async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN||'/usr/bin/google-chrome', headless:true, chromiumSandbox:true, args:['--disable-gpu','--disable-background-networking']});
  try {
    const context = await browser.newContext({viewport:{width:1440,height:900}});
    assert.equal((await (await context.request.get(base+'/health')).json()).episode_id, id);
    const page = await context.newPage();
    const status = () => page.locator('#status').innerText();
    const button = (name, side) => (side ? page.locator('#panel-' + side) : page)
      .getByRole('button',{name,exact:true});
    const press = (name, side) => button(name, side).click({timeout:3000});
    const wait = () => page.locator('#status:is([data-state=READY],[data-state=PAUSED],[data-state=ERROR],[data-state=ENDED])').waitFor({timeout:150000});
    async function inspect() {
      await wait();
      console.log(await status(),await page.locator('#obs').innerText(),await page.locator('#instruction').innerText());
      console.log(await page.locator('#states').innerText(), await page.locator('#preview').innerText());
      await page.screenshot({path:out+'/console.png'});
      await page.locator('#right').screenshot({path:out+'/wrist.png'});
      console.log('AWAIT');
    }
    await page.goto(base);
    await inspect();
    const input = readline.createInterface({input:process.stdin});
    for await (const line of input) {
      try {
        const parts = line.trim().split(/\s+/);
        if (parts[0]==='quit') {input.close();process.stdin.pause();break;}
        if (parts[0] === 'resume') await press('Resume');
        else if (parts[0] === 'giveup') {await press('Give up');await press('End episode');}
        else if (parts[0] === 'stop') await press('Stop');
        else if (parts[0] !== 'view') {
          assert.equal(await status(),'READY');
          const previous = await page.locator('#obs').innerText();
          if (parts[0]==='repeat') await press('Repeat');
          else {
            const [side, axis, step] = parts;
            assert.ok(['left','right'].includes(side));
            if (config.control_mode === 'step') {
              assert.ok(await button('Execute').isDisabled(), 'Unexpected pending motion');
            }
            if (['open','close'].includes(axis)) await press(axis==='open'?'Open':'Close', side);
            else {
              const rot = ['pitch','roll','yaw'].includes(axis);
              assert.ok(rot || ['x','y','z'].includes(axis));
              const direction = axis[0].toUpperCase()+axis.slice(1)+(Number(step)>0?' plus':' minus');
              if (config.control_mode === 'hold') {
                // Signed duration in milliseconds. No timer or repeats on the gripper.
                const duration = Math.abs(Number(step));
                assert.ok(Number.isInteger(duration) && duration > 0 && duration <= 12000);
                await button(direction, side).hover();
                await page.mouse.down();
                try { await new Promise(resolve=>setTimeout(resolve,duration)); }
                finally { await page.mouse.up(); }
              } else {
                const magnitude = Math.abs(Number(step));
                if (!rot && [50,100].includes(magnitude) &&
                    await button('Travel', side).getAttribute('aria-pressed') !== 'true') {
                  await press('Travel', side);
                }
                await press(magnitude + (rot?' degrees':' mm'), side);
                await press(direction, side);
              }
            }
            if (config.control_mode !== 'hold') {
              console.log('Submitting',await page.locator('#preview').innerText());
              await press('Execute');
            }
          }
          if (config.control_mode !== 'hold') await page.locator('#obs').filter({hasNotText:previous}).waitFor({timeout:150000});
        }
        await inspect();
      } catch (e) {console.error(String(e).slice(0,480)); console.log('AWAIT');}
    }
  } finally {
    await browser.close();
    for(const name of ['console.png','wrist.png']) {
      try { fs.unlinkSync(out+'/'+name); } catch(e){if(e.code!=='ENOENT') throw e;}
    }
  }
}
run().catch(e=>{console.error(e);process.exitCode=1});
