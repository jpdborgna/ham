// Test harness injected into the config tool page by ui/server.py (never part of the app).
//   ?shot=NAME  put the page in a state for a one-shot `firefox --screenshot`
//   ?flow=NAME  run a click-through flow (F1..F8) and log CHECK lines
// other params: n=<log name>  fp=<fake bootloader port>  cp=<closed port>
// Everything is logged with POST /log?n=NAME; the runners (shots.py, flows.py) read the files.
const Q = new URLSearchParams(location.search);
const SHOT = Q.get('shot'), FLOW = Q.get('flow');
const N = Q.get('n') || SHOT || FLOW || 'misc';
const FP = Q.get('fp'), CP = Q.get('cp');
const T0 = Date.now();
const tick = (ms) => new Promise(r => setTimeout(r, ms));
const post = (u, body = '') => fetch(u, { method: 'POST', body }).catch(() => {});
const log = (m) => post('/log?n=' + encodeURIComponent(N), ((Date.now() - T0) / 1000).toFixed(2) + 's ' + m);

// Firefox's --screenshot fires when the page has loaded: a script that the server answers only
// after /__release keeps the load event pending until the state is ready.
const HOLD = 'hold-' + N + '-' + T0;
if (SHOT) {
  const s = document.createElement('script');
  s.src = '/__hold?id=' + HOLD;
  document.head.appendChild(s);
}

window.addEventListener('error', e => log('PAGE_ERROR: ' + e.message + ' @' + e.filename + ':' + e.lineno));
window.addEventListener('unhandledrejection', e => log('PAGE_ERROR: unhandledrejection: ' + (e.reason && (e.reason.stack || e.reason.message) || e.reason)));

const vm = document.querySelector('#app').__vue_app__._instance.proxy;
const dlg = () => document.querySelector('dialog.eth-ota-dialog');
const txt = () => dlg().innerText.replace(/\s*\n+\s*/g, ' / ');
const flat = () => dlg().innerText.replace(/\s+/g, ' ');
const btn = (t, root = document) => [...root.querySelectorAll('button')].find(b => b.textContent.replace(/\s+/g, ' ').includes(t));
const hdrBtn = (t) => btn(t, document.querySelector('#app > header'));
const startBtn = () => btn('Start update', dlg()) || btn('Starting', dlg());
const setAddr = async (v) => { const a = document.getElementById('eth-ota-addr'); a.value = v; a.dispatchEvent(new Event('input')); await tick(50); };
const giveFile = async (name, as = 'firmware.zip') => {
  const blob = await (await fetch('/fixtures/' + name + '.zip', { cache: 'no-store' })).blob();
  await vm.onEthOtaFile({ target: { files: [new File([blob], as)], value: '' } });
  await tick(150);
};
const until = async (fn, ms = 30000, step = 25) => {
  const t = Date.now();
  while (Date.now() - t < ms) { if (fn()) return true; await tick(step); }
  return !!fn();
};
const waitState = (st, ms) => until(() => vm.ethOta.state === st, ms);
let failed = 0;
const check = (name, ok, evidence = '') => {
  if (!ok) failed++;
  return log(`CHECK ${ok ? 'PASS' : 'FAIL'} ${name}${evidence ? ' | ' + evidence : ''}`);
};

// ---- dialog watcher: logs each state / text change (digits normalised), samples progress
let last = '', lastProg = 0, sawCancelAsk = false;
(async () => { for (;;) {
  const d = dlg();
  if (d && d.open) {
    if (vm.ethOta.cancelAsk) sawCancelAsk = true;
    const t = txt(), key = vm.ethOta.state + '|' + t.replace(/\d+/g, '#');
    if (key !== last) { last = key; log(`STATE=${vm.ethOta.state} stage=${vm.ethOta.stage} | ${t}`); }
    if (vm.ethOta.state === 'uploading' && Date.now() - lastProg > 2000) {
      lastProg = Date.now();
      log(`PROGRESS ${vm.ethOta.sent}/${vm.ethOta.total} status="${vm.ethOta.status}"`);
    }
  }
  await tick(50);
} })();

const app = vm.app;
app.networkAddress = '192.168.100.123';

// geometry of the dialog, so that a taller-than-the-screen dialog is noticed
const dialogMetrics = () => {
  const d = dlg(), r = d.getBoundingClientRect(), cs = getComputedStyle(d);
  return `dialog top=${Math.round(r.top)} bottom=${Math.round(r.bottom)} height=${Math.round(r.height)} ` +
    `scrollHeight=${d.scrollHeight} clientHeight=${d.clientHeight} overflowY=${cs.overflowY} ` +
    `innerHeight=${innerHeight} fits=${r.top >= 0 && r.bottom <= innerHeight} scrollable=${d.scrollHeight > d.clientHeight} ` +
    `hScroll=${d.scrollWidth > d.clientWidth}`;
};
const headerMetrics = () => {
  const rects = [...document.querySelectorAll('#app > header nav > *')].map(e => {
    const r = e.getBoundingClientRect();
    return `${e.tagName.toLowerCase()}[${(e.innerText || e.className || '').trim().replace(/\s+/g, ' ').slice(0, 24)}] ` +
      `x=${Math.round(r.left)} y=${Math.round(r.top)} w=${Math.round(r.width)} h=${Math.round(r.height)} right=${Math.round(r.right)}`;
  });
  return rects;
};

// ---- connected-device prerequisites (what a successful connect() would have set)
const fakeConnected = (support) => {
  app.connected = true; app.ethernet = true; app.ethOtaSupport = support; app.connectedVia = 'network';
  app.locked = false;
};
const openFlowResume = async (addr) => {
  hdrBtn('Resume update').click();
  await tick(250);
  if (addr) await setAddr(addr);
};

const release = async () => { await tick(400); await post('/__release?id=' + HOLD); };

// ====================================================================== SHOTS
const SHOTS = {
  async 'header-http'() { await headerShot(); },
  async 'header-https'() { await headerShot(); },
  async 'choose-empty'() { fakeConnected('ok'); vm.startEthOTA(); await tick(200); },
  async 'choose-ok'() { fakeConnected('ok'); vm.startEthOTA(); await giveFile('ethernet', 'RAK4631_ethernet_repeater-v1.12.0-firmware.zip'); },
  async 'choose-not-ethernet'() { fakeConnected('ok'); vm.startEthOTA(); await giveFile('plain', 'firmware.zip'); },
  async 'choose-not-ethernet-anyway'() {
    fakeConnected('ok'); vm.startEthOTA(); await giveFile('plain', 'firmware.zip');
    dlg().querySelector('input[type=checkbox]').click(); await tick(100);
  },
  async 'choose-no-ota'() { fakeConnected('ok'); vm.startEthOTA(); await giveFile('no-ota', 'firmware.zip'); },
  async 'choose-bad-file'() { fakeConnected('ok'); vm.startEthOTA(); await giveFile('not-a-zip', 'firmware.zip'); },
  async 'resume-choose'() { await openFlowResume(); },
  async 'uploading'() { await realUpload({ until: 'send' }); },
  async 'uploading-cancel-confirm'() { await realUpload({ until: 'send' }); btn('Cancel', dlg()).click(); await tick(150); },
  async 'done'() { await realUpload({ until: 'done' }); },
  async 'done-unconfirmed'() { await realUpload({ until: 'done' }); },
  async 'failed-erased'() {
    await realUpload({ until: 'send' }); btn('Cancel', dlg()).click(); await tick(150);
    btn('Cancel the update', dlg()).click(); await waitState('failed', 15000);
  },
  async 'failed-cancelled-before-erase'() {
    await openFlowResume('127.0.0.1:' + CP); await giveFile('ethernet');
    startBtn().click(); await until(() => vm.ethOta.state === 'uploading' && /Waiting/.test(vm.ethOta.status), 5000);
    btn('Cancel', dlg()).click(); await waitState('failed', 10000);
  },
  // STATE-INJECTED: the real flow needs the 60 s connect timeout (flow F4 covers the real thing)
  async 'failed-unreachable'() {
    await openFlowResume('127.0.0.1:' + CP); await giveFile('ethernet');
    Object.assign(vm.ethOta, { ip: '127.0.0.1', port: Number(CP), state: 'failed', errorCode: 'unreachable',
      error: `Could not reach the device's update port (127.0.0.1:${CP}). Check that this PC can reach the device's network and that TCP ${CP} isn't blocked. If nothing was uploaded, the device goes back to its current firmware after 5 minutes.` });
  },
  async 'actions-eth-button'() {
    fakeConnected('ok');
    Object.assign(app.device, { version: 'v1.12.0-ethernet', clock: '12:00 - 26/11/2026 UTC', role: 'repeater',
      pubKey: '0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF' });
    await tick(300);
  },
};
// STATE-INJECTED (documented per shot): no-reply and device-error come from a device answering "eth.ota"
const REASONS = ['no-bootloader', 'old-firmware', 'not-connected', 'device-error', 'no-reply', 'page-origin'];
for (const r of REASONS) {
  SHOTS['unavailable-' + r] = async () => {
    fakeConnected(['no-bootloader', 'old-firmware', 'not-connected'].includes(r) ? r : 'ok');
    vm.startEthOTA();            // real path for the first three and page-origin (on /sim-https/)
    await tick(150);
    if (r === 'device-error' || r === 'no-reply') {   // injected: normally set by runEthOta after the device's answer
      vm.ethOta.state = 'unavailable'; vm.ethOta.reason = r;
      vm.ethOta.deviceReply = r === 'device-error' ? 'ERR: no bootloader support (unknown command)' : '';
      vm.ethOtaDialog.show();
    }
    await tick(100);
  };
}

async function headerShot() {
  await tick(300);
  const sw = document.documentElement.scrollWidth;
  const rects = headerMetrics();
  rects.forEach(r => log('HEADER ' + r));
  const buttons = [...document.querySelectorAll('#app > header nav button')].map(b => b.innerText.trim().replace(/\s+/g, ' '));
  log('HEADER buttons=' + JSON.stringify(buttons) + ' input=' + !!document.querySelector('#app > header input'));
  await check('no horizontal overflow', sw <= innerWidth, `scrollWidth=${sw} innerWidth=${innerWidth}`);
  const out = [...document.querySelectorAll('#app > header nav > *')].filter(e => { const r = e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth + 0.5; });
  await check('header items inside viewport', out.length === 0, out.map(e => e.tagName).join(','));
}

// slow/fast real upload through the Resume flow, until stage `until` ('send' with something sent, or 'done')
async function realUpload({ until: what }) {
  await openFlowResume('127.0.0.1:' + FP);
  await giveFile(Q.get('fx') || 'ethernet-big');
  startBtn().click();
  if (what === 'done') await waitState('done', 60000);
  else await until(() => vm.ethOta.state === 'uploading' && vm.ethOta.stage === 'send' && vm.ethOta.erased && vm.ethOta.sent > 40000, 60000);
}

// ====================================================================== FLOWS
const resumeSetup = async (fixture, port, asName) => {
  await openFlowResume('127.0.0.1:' + port);
  await giveFile(fixture, asName);
};

const FLOWS = {
  async F1() {
    await resumeSetup('ethernet', FP);
    await check('Start enabled for an Ethernet package', !startBtn().disabled, `pkg=${vm.ethOta.pkg?.name} ethernet=${vm.ethOta.pkg?.ethernet}`);
    startBtn().click();
    const ok = await waitState('done', 60000);
    await tick(200);
    await check('reaches done', ok, `state=${vm.ethOta.state} error="${vm.ethOta.error}"`);
    await check('confirmed === true', vm.ethOta.confirmed === true, `confirmed=${vm.ethOta.confirmed}`);
    await check('text says "Device programmed"', /Device programmed/.test(flat()), txt());
  },

  async F2() {
    await resumeSetup('ethernet', CP);
    startBtn().click();
    const waiting = await until(() => vm.ethOta.state === 'uploading' && /Waiting for the device/.test(vm.ethOta.status), 5000);
    await check('status "Waiting for the device…" shown', waiting, `status="${vm.ethOta.status}"`);
    btn('Cancel', dlg()).click();
    await tick(30);
    await check('no confirmation shown after Cancel', !/Cancel the update\?/.test(flat()) && !vm.ethOta.cancelAsk, `cancelAsk=${vm.ethOta.cancelAsk}`);
    const ok = await waitState('failed', 10000);
    await tick(200);
    await check('goes straight to failed', ok, `state=${vm.ethOta.state}`);
    await check('error says "Upload cancelled"', /Upload cancelled/.test(flat()), vm.ethOta.error);
    await check('confirmation never appeared', !sawCancelAsk, `sawCancelAsk=${sawCancelAsk}`);
  },

  async F3() {
    await resumeSetup('ethernet-big', FP);
    startBtn().click();
    const reached = await until(() => vm.ethOta.state === 'uploading' && vm.ethOta.erased && vm.ethOta.sent > 20000, 30000);
    await check('upload running past erase', reached, `stage=${vm.ethOta.stage} sent=${vm.ethOta.sent}/${vm.ethOta.total}`);
    btn('Cancel', dlg()).click(); await tick(150);
    await check('confirmation text shown', /Cancel the update\? The old firmware is already erased/.test(flat()), txt());
    const s1 = vm.ethOta.sent; await tick(1500);
    await check('upload keeps going while asking', vm.ethOta.sent > s1 && vm.ethOta.state === 'uploading', `sent ${s1} -> ${vm.ethOta.sent}`);
    btn('Keep uploading', dlg()).click(); await tick(150);
    await check('"Keep uploading" removes the confirmation', !/Cancel the update\?/.test(flat()) && !vm.ethOta.cancelAsk, `cancelAsk=${vm.ethOta.cancelAsk}`);
    const s2 = vm.ethOta.sent; await tick(1000);
    await check('upload continues after "Keep uploading"', vm.ethOta.sent > s2, `sent ${s2} -> ${vm.ethOta.sent}`);
    btn('Cancel', dlg()).click(); await tick(150);
    btn('Cancel the update', dlg()).click();
    const f = await waitState('failed', 15000); await tick(200);
    await check('Cancel the update -> failed', f, `state=${vm.ethOta.state}`);
    await check('failed view: "old firmware is already erased" paragraph', /The old firmware is already erased/.test(flat()), txt());
    await check('failed view: "Retry upload" button', !!btn('Retry upload', dlg()));
    btn('Retry upload', dlg()).click();
    const ok = await waitState('done', 120000); await tick(200);
    await check('Retry completes (done)', ok, `state=${vm.ethOta.state} confirmed=${vm.ethOta.confirmed} error="${vm.ethOta.error}"`);
  },

  async F4() {
    await resumeSetup('ethernet', CP);
    const t = Date.now();
    startBtn().click();
    const ok = await waitState('failed', 90000); await tick(200);
    await check('reaches failed', ok, `after ${((Date.now() - t) / 1000).toFixed(1)} s`);
    await check('text "Could not reach the device\'s update port (127.0.0.1:CP)"',
      flat().includes(`Could not reach the device's update port (127.0.0.1:${CP})`), vm.ethOta.error);
    await check('text mentions "5 minutes"', /5 minutes/.test(flat()), txt());
  },

  async F5() {
    await resumeSetup('plain', FP);
    const cb = () => dlg().querySelector('input[type=checkbox]');
    await check('plain package: ethernet === "no"', vm.ethOta.pkg?.ethernet === 'no', `ethernet=${vm.ethOta.pkg?.ethernet}`);
    await check('warning shown with unchecked "Upload anyway"', /Upload anyway/.test(flat()) && cb() && !cb().checked);
    await check('Start disabled until ticked', startBtn().disabled);
    cb().click(); await tick(100);
    await check('Start enabled after ticking', !startBtn().disabled, `anyway=${vm.ethOta.anyway}`);
    await giveFile('ethernet');
    await check('picking an Ethernet file clears tick and warning', vm.ethOta.anyway === false && !/Upload anyway/.test(flat()) && !dlg().querySelector('.eth-ota-error input'), txt());
    await check('Start enabled for the Ethernet file', !startBtn().disabled);
    await giveFile('no-ota');
    await check('eth.status-only package: warning, Start disabled', vm.ethOta.pkg?.ethernet === 'no-ota' && /without Ethernet update support/.test(flat()) && startBtn().disabled, `ethernet=${vm.ethOta.pkg?.ethernet}`);
    await giveFile('not-a-zip');
    await check('bad file: error text, no package, Start disabled', !vm.ethOta.pkg && !!vm.ethOta.pkgError && startBtn().disabled, `pkgError="${vm.ethOta.pkgError}"`);
  },

  async F6() {
    await resumeSetup('ethernet', FP);
    startBtn().click();
    const ok = await waitState('done', 60000); await tick(200);
    await check('reaches done', ok, `state=${vm.ethOta.state}`);
    await check('confirmed === false', vm.ethOta.confirmed === false, `confirmed=${vm.ethOta.confirmed}`);
    await check('"did not confirm" warning shown', /did not confirm/.test(flat()), txt());
    await check('"Retry upload" offered', !!btn('Retry upload', dlg()));
  },

  async F7() {
    await tick(300);
    const hdr = document.querySelector('#app > header');
    const labels = [...hdr.querySelectorAll('button')].map(b => b.innerText.trim().replace(/\s+/g, ' '));
    log('header buttons=' + JSON.stringify(labels));
    await check('page is the sim-https one', location.pathname.startsWith('/sim-https/'), location.pathname);
    await check('app.networkPage === false', app.networkPage === false);
    await check('no "Network" in header', !/Network/.test(hdr.innerText), JSON.stringify(labels));
    await check('no "Resume update" in header', !/Resume update/.test(hdr.innerText));
    await check('USB button text is exactly "Connect"', labels.length === 1 && labels[0].replace(/^usb\s*/, '') === 'Connect', JSON.stringify(labels));
    await check('no network address input', !hdr.querySelector('input'));
  },

  async F8() {
    let alerted = null;
    window.alert = (m) => { alerted = String(m); };
    const input = document.querySelector('#app > header .network-address input');
    input.value = '127.0.0.1:' + CP; input.dispatchEvent(new Event('input'));
    await tick(50);
    hdrBtn('Network').click();
    const ok = await until(() => alerted !== null, 30000);
    await check('alert shown on connect failure', ok);
    log('ALERT_TEXT_JSON ' + JSON.stringify(alerted));
    await check('page stays disconnected', app.connected === false && app.connecting === false, `connected=${app.connected} connecting=${app.connecting}`);
  },
};

// ====================================================================== run
(async () => {
  log(`START ${SHOT ? 'shot=' + SHOT : 'flow=' + FLOW} url=${location.href} viewport=${innerWidth}x${innerHeight}`);
  try {
    if (SHOT) {
      await (SHOTS[SHOT] || (async () => { await check('known shot', false, SHOT); }))();
      await tick(250);
      if (dlg() && dlg().open) {
        log('SHOT dialog text: ' + txt());
        log('SHOT ' + dialogMetrics());
      } else log('SHOT dialog closed; page-level shot');
      log('SHOT_READY');
      await release();
    } else {
      await (FLOWS[FLOW] || (async () => { await check('known flow', false, FLOW); }))();
      await tick(300);
      log(`FLOW_END failed=${failed}`);
    }
  } catch (e) {
    await check('harness exception', false, e.stack || String(e));
    if (SHOT) await release(); else log(`FLOW_END failed=${failed + 1}`);
  }
})();
