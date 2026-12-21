// Run with Node.js, Playwright and a local Chromium or Edge installation.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(__dirname+'/dashboard141.html','utf8');
(async()=>{
 const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||'msedge',headless:true});
 try {
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:900},timezoneId:'America/New_York'});
  page.setDefaultTimeout(5000);
  const errors=[], unexpected=[];
  page.on('pageerror',e=>errors.push(String(e)));
  let tv={devices:[],keys:['2','4','OK','Lauter','Leiser','Stumm','Sender +','Sender −'],fire:['Home','Zurück','OK'],rev:0,result:'',remaining:0};
  let chatReady=false;
  const servoLimits=new Map(), servoMoves=[], servoLast=new Map();
  let servoCalibrated=false, partialCamera=false;
  let pending=0,maxPending=0, polls=0, writes=0, offline=false, echoTimeout=false, mode='normal';
  const p={profile:'standard',revision:0,settings:{width:640,height:480,fps:20,quality:75,ai_ms:500,paused:false},
    state:'Live',fps:18.9,actual:[640,480],ai_count:0,ai_last_ms:null};
  const powerCalls=[], holdOps=[], driveCommands=[]; let stopTestDrive;
  await page.route('**/*',async r=>{
    const url=new URL(r.request().url());
    if(url.pathname==='/drive/hold'){
      const {op}=r.request().postDataJSON();holdOps.push(op);
      if(op==='release' && stopTestDrive)stopTestDrive();
      return r.fulfill({json:{ok:true,token:'test'}});
    }
    if(url.pathname==='/drive'){
      const command=r.request().postDataJSON();
      driveCommands.push(command);
      if(command.token){
        await new Promise(resolve=>stopTestDrive=resolve);
        return r.fulfill({json:{ok:true}});
      }
      return r.fulfill({json:{ok:true}});
    }
    if(url.pathname.startsWith('/camera-servo/') || url.pathname==='/radar-servo'){
      const tilt=url.pathname.endsWith('/tilt');
      const command=r.request().postDataJSON();
      if(command?.op==='limits')servoLimits.set(url.pathname,{min:command.min,max:command.max});
      const limits=servoLimits.get(url.pathname)??{min:1000,max:2000};
      if(command?.op==='move')servoMoves.push([url.pathname,command.value]);
      let points=tilt?{Mitte:1525}:{};
      let last=command?.op==='move'?command.value:(tilt?1525:null);
      if(servoCalibrated){
        if(command?.op==='move')servoLast.set(url.pathname,command.value);
        last=servoLast.get(url.pathname)??null;
        points=url.pathname==='/radar-servo'?{Links:2500,Mitte:1500,Rechts:500}
          :tilt?{Hoch:2000,Mitte:1500,Runter:1000}:{Links:1000,Mitte:1500,Rechts:2000};
        if(partialCamera && url.pathname.startsWith('/camera-servo/')){
          points=tilt?{}:{Mitte:2550,Rechts:1550};
        }
      }
      return r.fulfill({json:{ok:true,points,last,limits}});
    }
    if(url.pathname==='/motor-bench')return r.fulfill({json:{ok:true,profiles:{M1:{position:'offen',pwm:25,invert:false}}}});
    if(url.pathname==='/')return r.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(url.pathname.startsWith('/v14/power/')){
      powerCalls.push([url.pathname,r.request().postDataJSON().confirm]);
      return r.fulfill({json:powerCalls.length===1?{ok:false,error:'Aufnahme läuft'}:{ok:true}});
    }
    if(url.pathname==='/v171/remote'){
      if(r.request().method()==='GET')return r.fulfill({json:tv});
      const b=r.request().postDataJSON();let reply='Gespeichert';
      if(b.op==='pin_remote')return r.fulfill({json:{pending:!b.key}});
      if(b.op==='apps')return r.fulfill({json:{ok:true,apps:[{id:'com.amazon.firetv.youtube',name:'YouTube'},{id:'com.netflix.ninja',name:'Netflix'}]}});
      if(b.op==='launch'){
        assert.equal(b.package,'com.amazon.firetv.youtube');
        return r.fulfill({json:{ok:true,reply:'YouTube geöffnet'}});
      }
      if(b.op==='add')tv.devices.push({...b,id:'d'+tv.devices.length,keys:[],channels:{}});
      if(b.op==='channel')tv.devices[0].channels[b.name]={number:b.number,ok:b.ok};
      if(b.op==='play')reply=b.key==='tune'?'2 → 4 → OK':b.key;
      tv.rev++;return r.fulfill({json:{ok:true,state:tv,reply}});
    }
    if(url.pathname==='/v170/chat'){
      assert.equal(r.request().headers()['x-smartcar'],'1');
      const body=r.request().postDataJSON();
      return r.fulfill({json:{ok:true,reply:body.mode==='local'?'Abstand 23,8 cm':'<img onerror=alert(1)>Antwort'}});
    }
    if(url.pathname==='/video')return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"/>'});
    if(['/vision/wave','/vision/normal'].includes(url.pathname)){
      assert.equal(r.request().headers()['x-smartcar'],'1');
      mode=url.pathname.split('/').pop();
      return r.fulfill({json:{ok:true}});
    }
    if(url.pathname==='/v142/performance'){
      assert.equal(r.request().headers()['x-smartcar'],'1');
      Object.assign(p.settings,r.request().postDataJSON()); p.revision++;writes++;
      return r.fulfill({json:{ok:true,settings:p.settings}});
    }
    if(url.pathname==='/v142/status'){
      polls++;maxPending=Math.max(maxPending,++pending);
      await new Promise(resolve=>setTimeout(resolve,polls===1?950:40));
      pending--;
      if(offline)return r.fulfill({status:503,json:{ok:false}});
      return r.fulfill({json:{remote:{rev:tv.rev,result:'',remaining:0},chat_ready:chatReady,clock:{local:'2026-12-13T10:16:18.000+01:00',zone:'CET'},sensors:{vision_info:mode==='wave'?'Winken erkannt · links':'Livebild',distance:echoTimeout?null:27,echo_reason:echoTimeout?"Echo länger als 30 ms":"",echo_valid:echoTimeout?29:30,echo_total:30,tracking:[1,0,1],cpu:8,ram:4,temperature:37},
       system:{record:{active:false},color:'red',mode},
       ir:{actions:{none:'Keine'},history:[],mapping:{},revision:0,enabled:false,ready:true,backend:'Test',count:3},
       environment:{online:true,temperature:20.33,pressure:1010,humidity:57,dew_point:11},performance:p}});
    }
    unexpected.push(url.pathname);return r.abort();
  });
  await page.goto('http://smartcar.test/');
  await page.waitForFunction(()=>document.querySelector('#connection').textContent==='Verbunden');
  assert.equal(await page.textContent('#piDate'),'13.12.2026');
  assert.match(await page.textContent('#piTime'),/^10:16:1[89]$/);
  assert.equal(await page.textContent('#piZone'),'Raspberry Pi · MEZ');
  assert.match(await page.getAttribute('#piTime','datetime'),/\+01:00$/);
  if(process.env.PREVIEW)await page.screenshot({path:'clock-'+width+'.png',clip:{x:0,y:0,width,height:width<500?245:145}});
  assert.equal(await page.textContent('#envtemp'),'20,33');
  assert.equal(await page.textContent('#ircount'),'3');
  assert.match(await page.textContent('#echoStatus'),/30 von 30/);
  echoTimeout=true;
  await page.waitForFunction(()=>document.querySelector('#warning').textContent==='Echo länger als 30 ms');
  assert.equal(await page.textContent('#distance'),'—');
  assert.match(await page.textContent('#echoStatus'),/29 von 30/);
  echoTimeout=false;
  await page.waitForFunction(()=>document.querySelector('#distance').textContent==='27');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.equal(await page.locator('#pixels button').count(),128);
  assert.ok(await page.locator('#chatMode option[value=openai]').isDisabled());
  await page.click('#quick button:first-child');
  await page.waitForFunction(()=>document.querySelector('#dialog').textContent.includes('23,8'));
  chatReady=true;
  await page.waitForFunction(()=>!document.querySelector('#chatMode option[value=openai]').disabled);
  await page.selectOption('#chatMode','openai');
  await page.fill('#chatText','Frage');
  await page.press('#chatText','Enter');
  await page.waitForFunction(()=>document.querySelector('#dialog').textContent.includes('<img'));
  assert.equal(await page.locator('#dialog img').count(),0);
  await page.click('#chatClear');
  assert.ok(!(await page.textContent('#dialog')).includes('<img'));
  await page.selectOption('#chatMode','local');
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.click('[data-mode=wave]');
  await page.waitForSelector('#waveHelp:visible');
  assert.deepEqual(await page.locator('.waveLegend span').allTextContents(),['Schulter','Ellenbogen','Handgelenk']);
  assert.match(await page.textContent('#visioninfo'),/links/);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.click('[data-mode=normal]');
  await page.waitForSelector('#waveHelp',{state:'hidden'});
  await page.click('#pauseButton');
  await page.waitForFunction(()=>document.querySelector('#video').hidden);
  assert.equal(p.settings.paused,true);
  await page.waitForFunction(()=>document.querySelector('#pauseButton').textContent.includes('fortsetzen'));
  await page.click('[data-mode=wave]');
  await page.waitForSelector('#waveHelp:visible');
  assert.deepEqual(await page.locator('.waveLegend span').allTextContents(),['Schulter','Ellenbogen','Handgelenk']);
  assert.match(await page.textContent('#visioninfo'),/links/);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.click('[data-mode=normal]');
  await page.waitForSelector('#waveHelp',{state:'hidden'});
  await page.click('#pauseButton');
  await page.waitForFunction(()=>!document.querySelector('#video').hidden);
  await page.selectOption('#resolution','320x240');
  await page.fill('#ai_ms','725');
  await page.click('#perfform button[type=submit]');
  await page.waitForTimeout(300);
  assert.equal(p.settings.width,320);assert.equal(p.settings.ai_ms,725);
  assert.equal(writes,3); assert.equal(maxPending,1);
  await page.evaluate(()=>renderClock({local:'2026-07-31T23:59:59.950+02:00',zone:'CEST'}));
  await page.waitForFunction(()=>document.querySelector('#piDate').textContent==='01.08.2026');
  assert.equal(await page.textContent('#piZone'),'Raspberry Pi · MESZ');
  assert.equal(await page.textContent('#piTime'),'00:00:00');
  offline=true;
  await page.waitForFunction(()=>document.querySelector('#envtemp').textContent==='—');
  assert.equal(await page.textContent('#distance'),'—');
  assert.equal(await page.textContent('#echoStatus'),'');
  assert.equal(await page.textContent('#piTime'),'--:--:--');
  assert.equal(await page.textContent('#piDate'),'—');
  offline=false;
  await page.waitForFunction(()=>document.querySelector('#envtemp').textContent==='20,33');
  assert.equal(await page.textContent('#piDate'),'13.12.2026');
  await page.fill('#tvName','Samsung');await page.click('#tvSetup .primary');
  await page.click('#tvFunctions [data-key="Sender +"]');
  assert.equal(await page.inputValue('#tvKey'),'Sender +');
  assert.equal(await page.locator('#irlearnact').count(),0);
  assert.equal(await page.textContent('#tvModel'),'Samsung');
  await page.fill('#station','ZDF');await page.fill('#slot','24');await page.click('#tvChannel .primary');
  await page.click('#stations button:first-child');
  await page.waitForFunction(()=>document.querySelector('#tvFeedback').textContent.includes('→'));
  await page.click('#newTV');await page.selectOption('#tvKind','fire');
  await page.fill('#tvName','Stick');await page.fill('#tvIP','192.0.2.51');
  await page.click('#tvSetup .primary');await page.click('#pad button:first-child');
  await page.waitForFunction(()=>document.querySelector('#tvFeedback').textContent==='Home');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.click('#appLibrary summary');await page.fill('#findApp','youtu');
  await page.click('#appGrid button');
  await page.waitForFunction(()=>document.querySelector('#appInfo').textContent==='YouTube geöffnet');
  assert.equal(await page.locator('#appGrid button').count(),1);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.click('#pinOpen');await page.click('#pinPad button:first-child');
  await page.waitForFunction(()=>document.querySelector('#pinInfo').textContent.startsWith('Keine PIN'));
  assert.ok(await page.locator('#pinPad button:first-child').isDisabled());
  await page.click('#pinClose');
  await page.click('#toTV');assert.equal(await page.textContent('#tvModel'),'Samsung');
  const buttons=page.locator('[data-power]');
  page.once('dialog',d=>d.dismiss());await buttons.first().click();
  assert.equal(powerCalls.length,0);
  page.once('dialog',d=>d.accept());await buttons.first().click();
  await page.waitForFunction(()=>document.querySelector('#powerInfo').textContent==='Aufnahme läuft');
  page.once('dialog',d=>d.accept());await buttons.last().click();
  await page.waitForFunction(()=>document.querySelector('#powerInfo').textContent.startsWith('Herunterfahren angefordert'));
  assert.ok(await buttons.first().isDisabled());
  assert.deepEqual(powerCalls,[['/v14/power/reboot','reboot'],['/v14/power/poweroff','poweroff']]);
  assert.ok(await page.locator('#mbFwd').isEnabled());
  assert.ok(await page.locator('#mbRev').isEnabled());
  page.once('dialog',d=>d.dismiss());await page.click('#mbFwd');
  assert.equal(await page.locator('#mbReady').isChecked(),false);
  page.once('dialog',d=>d.accept());await page.click('#mbRev');
  await page.waitForFunction(()=>document.querySelector('#mbMsg').textContent.startsWith('Impuls beendet'));
  assert.ok(await page.locator('#mbReady').isChecked());
  await page.selectOption('#servoAxis','tilt');
  await page.waitForFunction(()=>document.querySelector('#cameraPoints').textContent.includes('Hoch') && document.querySelector('#cameraValue').value==='1525');
  await page.fill('#radarStep','120');
  assert.equal(await page.textContent('#radarPlus'),'+120 µs');
  await page.click('#radarPlus');
  await page.waitForFunction(()=>document.querySelector('#radarValue').value==='1620');
  await page.fill('#cameraStep','200');
  await page.click('#cameraMinus');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').value==='1325');
  await page.fill('#cameraValue','1950');
  await page.click('#cameraPlus');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').value==='2000');
  await page.fill('#cameraStep','0');
  await page.click('#cameraMinus');
  assert.match(await page.textContent('#cameraMsg'),/1 bis 500/);
  assert.equal(await page.inputValue('#radarStep'),'120');
  await page.fill('#radarMin','900');
  await page.fill('#radarMax','2100');
  await page.click('#radarLimits');
  await page.waitForFunction(()=>document.querySelector('#radarValue').max==='2100');
  await page.fill('#radarValue','1000');
  await page.click('#radarMinus');
  await page.waitForFunction(()=>document.querySelector('#radarValue').value==='900');
  await page.fill('#radarValue','2000');
  await page.click('#radarPlus');
  await page.waitForFunction(()=>document.querySelector('#radarValue').value==='2100');
  assert.equal(await page.locator('#cameraValue').getAttribute('max'),'2000');
  await page.fill('#cameraMin','875');
  await page.fill('#cameraMax','2250');
  await page.click('#cameraLimits');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').max==='2250');
  await page.fill('#cameraStep','200');
  await page.fill('#cameraValue','2100');
  await page.click('#cameraPlus');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').value==='2250');
  await page.selectOption('#servoAxis','pan');
  await page.waitForFunction(()=>document.querySelector('#cameraMax').value==='2000');
  await page.fill('#cameraMin','200');
  await page.fill('#cameraMax','4000');
  await page.click('#cameraLimits');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').max==='4000');
  await page.selectOption('#servoAxis','tilt');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').min==='875');
  assert.equal(await page.inputValue('#radarMax'),'2100');
  assert.equal(await page.inputValue('#cameraStep'),'200');
  await page.fill('#radarMin','800');
  await page.fill('#radarValue','1000');
  await page.click('#radarMinus');
  await page.waitForFunction(()=>document.querySelector('#radarValue').value==='900');
  assert.equal(await page.inputValue('#radarMin'),'800');
  assert.match(await page.textContent('#radarActiveLimits'),/900–2100/);
  await page.reload();
  await page.waitForFunction(()=>document.querySelector('#radarValue').min==='900');
  assert.equal(await page.inputValue('#radarMin'),'900');
  assert.equal(await page.inputValue('#radarStep'),'120');
  await page.fill('#radarMin','249');
  await page.fill('#radarMax','2751');
  await page.click('#radarLimits');
  assert.match(await page.textContent('#radarLimitsMsg'),/250 und 2750/);
  assert.match(await page.textContent('#radarActiveLimits'),/900–2100/);
  await page.fill('#radarMin','300');
  await page.fill('#radarMax','2600');
  await page.click('#radarLimits');
  await page.waitForFunction(()=>document.querySelector('#radarActiveLimits').textContent.includes('300–2600'));
  await page.selectOption('#servoAxis','tilt');
  await page.waitForFunction(()=>document.querySelector('#cameraValue').max==='2250');
  assert.equal(await page.inputValue('#cameraStep'),'200');


  await page.fill('#driveDuration','870');await page.locator('#driveSpeed').fill('100');
  await page.getByRole('button',{name:'↑ Vorwärts',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Fahrschritt beendet.');
  assert.deepEqual(driveCommands.at(-1),{direction:'vor',speed:100,duration:870});
  assert.match(await page.textContent('#radarPoints'),/Links/);
  await page.check('#driveHold');
  const forward=page.getByRole('button',{name:'↑ Vorwärts',exact:true});
  await forward.focus();await page.keyboard.down('Space');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt aktiv');
  await page.waitForTimeout(330);await page.keyboard.up('Space');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt beendet.');
  assert.equal(holdOps[0],'prepare');assert.ok(holdOps.includes('refresh'));assert.equal(holdOps.at(-1),'release');
  await page.getByRole('navigation',{name:'Dashboardansicht'}).getByRole('button',{name:'Kamera',exact:true}).click();
  assert.ok(await page.locator('#cameraJoystick').isVisible());
  assert.equal(await page.locator('#radarAngle').isVisible(),false);
  const joystick=page.locator('#cameraJoystick');
  const previousMoves=servoMoves.length;
  await joystick.press('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('#joystickStatus').textContent.includes('kalibrieren'));
  assert.equal(servoMoves.length,previousMoves);
  servoCalibrated=true;
  partialCamera=true;
  await joystick.press('ArrowLeft');
  await page.waitForFunction(()=>document.querySelector('#joystickStatus').textContent.includes('Ende des kalibrierten Bereichs'));
  assert.equal(servoMoves.length,previousMoves);
  await joystick.press('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('#joystickStatus').textContent==='Kameraposition angefahren.');
  assert.deepEqual(servoMoves.at(-1),['/camera-servo/pan',2439]);
  partialCamera=false;
  servoLast.clear();
  await page.reload();
  await page.getByRole('navigation',{name:'Dashboardansicht'}).getByRole('button',{name:'Ultraschall',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('#radarAngle').disabled);
  await page.waitForSelector('#video:visible');
  assert.equal(await page.locator('#modes').isVisible(),false);
  assert.ok(await page.locator('#chart').isVisible());
  if(width===390){
    assert.ok((await page.locator('#liveCamera').boundingBox()).y < (await page.locator('#radarPanel').boundingBox()).y);
  }
  assert.equal(await joystick.isVisible(),false);
  await page.fill('#radarAngle','135');
  await page.getByRole('button',{name:'Winkel anfahren'}).click();
  await page.waitForFunction(()=>document.querySelector('#radarAngleStatus').textContent.includes('135°'));
  assert.deepEqual(servoMoves.at(-1),['/radar-servo',1000]);
  if(process.env.CONTROL_PREVIEW && width===1280){
    await page.locator('#radarAngleForm').locator('xpath=..').screenshot({path:process.env.CONTROL_PREVIEW+'/ultraschall-regler.png'});
  }
  await page.locator('#radarAngleSlider').press('Home');
  await page.waitForFunction(()=>document.querySelector('#radarAngleStatus').textContent.includes('0°'));
  assert.deepEqual(servoMoves.at(-1),['/radar-servo',2500]);
  await page.getByRole('navigation',{name:'Dashboardansicht'}).getByRole('button',{name:'Temperatur',exact:true}).click();
  assert.ok(await page.locator('#envpanel').isVisible());
  assert.equal(await page.locator('#radarAngle').isVisible(),false);
  assert.equal(await page.locator('#video').getAttribute('src'),null);
  await page.getByRole('navigation',{name:'Dashboardansicht'}).getByRole('button',{name:'Kamera',exact:true}).click();
  await page.fill('#cameraSensitivity','18');
  await joystick.press('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('#joystickStatus').textContent==='Kameraposition angefahren.');
  assert.deepEqual(servoMoves.at(-1),['/camera-servo/pan',1600]);
  if(process.env.CONTROL_PREVIEW && width===1280){
    await joystick.locator('xpath=..').screenshot({path:process.env.CONTROL_PREVIEW+'/kamera-joystick.png'});
  }
  await joystick.scrollIntoViewIfNeeded();
  const bounds=await joystick.boundingBox();
  await page.mouse.move(bounds.x+bounds.width/2,bounds.y+bounds.height/2);
  await page.mouse.down();
  await page.mouse.move(bounds.x+bounds.width/2+44,bounds.y+bounds.height/2+44);
  await page.mouse.up();
  await page.waitForFunction(()=>!document.querySelector('#cameraJoystick').disabled);
  assert.deepEqual(servoMoves.slice(-2).map(([path])=>path),['/camera-servo/pan','/camera-servo/tilt']);
  await page.getByRole('navigation',{name:'Dashboardansicht'}).getByRole('button',{name:'Übersicht',exact:true}).click();
  assert.ok(await page.locator('#radarAngle').isVisible() && await joystick.isVisible());
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  const driving=page.locator('[data-view="drive"]');
  await driving.click();
  await page.waitForSelector('#video:visible');
  assert.ok(await page.locator('#drivePad').isVisible());
  assert.equal(await page.locator('#modes').isVisible(),false);
  if(width===390){
    assert.ok((await page.locator('#liveCamera').boundingBox()).y < (await page.locator('#drivePanel').boundingBox()).y);
  }
  const initialDriveCount=driveCommands.length;
  const keyboardToggle=page.locator('#driveKeyboard');
  assert.equal(await keyboardToggle.isChecked(),false);
  await page.keyboard.press('ArrowUp');
  assert.equal(driveCommands.length,initialDriveCount);
  await keyboardToggle.check();
  await driving.focus();
  await page.keyboard.press('w');
  await page.keyboard.press('s');
  await page.keyboard.press('a');
  await page.keyboard.press('d');
  assert.equal(driveCommands.length,initialDriveCount);
  await page.locator('#driveDuration').press('ArrowUp');
  assert.equal(driveCommands.length,initialDriveCount);
  await page.locator('#driveDuration').fill('410');
  await page.fill('#driveSpeed','45');
  await page.uncheck('#driveHold');
  await driving.focus();
  await page.keyboard.down('ArrowLeft');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Fahrschritt beendet.');
  await page.keyboard.down('ArrowLeft');
  await page.keyboard.up('ArrowLeft');
  assert.equal(driveCommands.length,initialDriveCount+1);
  assert.deepEqual(driveCommands.at(-1),{direction:'links',speed:45,duration:410});
  await page.check('#driveHold');
  await driving.focus();
  await page.keyboard.down('ArrowUp');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt aktiv');
  await page.keyboard.up('ArrowUp');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt beendet.');
  assert.equal(holdOps.at(-1),'release');
  assert.equal(driveCommands.at(-1).direction,'vor');
  await page.keyboard.press('Escape');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Stopp angefordert.');
  assert.equal(driveCommands.at(-1).direction,'stopp');
  await page.locator('[data-view="overview"]').click();
  const driveCount=driveCommands.length;
  await page.keyboard.press('ArrowUp');
  assert.equal(driveCommands.length,driveCount);
  await page.reload();
  await driving.click();
  assert.ok(await keyboardToggle.isChecked());
  await page.check('#driveHold');
  await driving.focus();
  await page.keyboard.down('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt aktiv');
  await keyboardToggle.uncheck();
  await page.waitForFunction(()=>document.querySelector('#driveMsg').textContent==='Haltefahrt beendet.');
  await page.keyboard.up('ArrowRight');
  await page.reload();
  await driving.click();
  assert.equal(await keyboardToggle.isChecked(),false);
  assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
  console.log({width,polls,maxPending,writes,errors});
  await page.close();
 }
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
