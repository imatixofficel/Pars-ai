const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const store = { get(k) { try { return localStorage.getItem(k) } catch { return null } }, set(k, v) { try { localStorage.setItem(k, v) } catch {} } };
let lang = I18N[store.get('lang')] ? store.get('lang') : 'fa', me = null, chat = null, tool = '', file = null, busy = false, chats = [];
const t = k => I18N[lang][k];

function setLang(l) {
  lang = l; store.set('lang', l);
  document.documentElement.lang = l; document.documentElement.dir = ['fa', 'ar'].includes(l) ? 'rtl' : 'ltr';
  $$('[data-t]').forEach(e => e.textContent = t(e.dataset.t));
  $$('.lang').forEach(s => s.value = l);
  $('#text').placeholder = t('ph'); $('#search').placeholder = t('search');
  $('#hello').textContent = t('hello') + '!';
}
function setTheme(v) { document.documentElement.dataset.theme = v; store.set('theme', v) }
$$('.lang').forEach(s => { for (const [k, v] of Object.entries(NAMES)) s.add(new Option(v, k)); s.onchange = () => setLang(s.value) });
$$('.theme').forEach(b => b.onclick = () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
setTheme(store.get('theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));

async function api(url, opt = {}) {
  opt.headers = { 'x-pars': '1', ...opt.headers };
  if (opt.json) { opt.method ||= 'POST'; opt.headers['content-type'] = 'application/json'; opt.body = JSON.stringify(opt.json) }
  const r = await fetch(url, opt);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
  return r;
}
const get = async (u, o) => (await api(u, o)).json();
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e };

/* Messages are built with textContent only, so model output can never inject HTML. */
const FENCE = /^([\w+#.-]*)[ :]+([\w\-./]+\.\w+)$/;
function filesOf(text) {
  const out = [];
  text.split('```').forEach((part, i) => {
    if (!(i % 2)) return;
    const nl = part.indexOf('\n'), m = part.slice(0, nl).trim().match(FENCE);
    if (m) out.push({ path: m[2].replace(/^\.?\//, ''), content: part.slice(nl + 1).replace(/\n$/, '') });
  });
  return out;
}
function htmlOf(text) {
  const f = filesOf(text).find(x => /\.html?$/i.test(x.path));
  if (f) return f.content;
  let found = '';
  text.split('```').forEach((part, i) => { if (i % 2 && !found && part.slice(0, part.indexOf('\n')).trim().toLowerCase() === 'html') found = part.slice(part.indexOf('\n') + 1) });
  return found;
}
function render(box, text, final = false) {
  box.textContent = '';
  text.split('```').forEach((part, i) => {
    if (!(i % 2)) { if (part.trim()) box.append(el('div', 'txt', part.trim())); return }
    const nl = part.indexOf('\n'), head = part.slice(0, nl).trim(), code = part.slice(nl + 1), m = head.match(FENCE);
    const wrap = el('div', 'code'), bar = el('div', 'row'), copy = el('button', 'pill', t('copy'));
    copy.onclick = () => navigator.clipboard.writeText(code);
    bar.append(el('small', '', m ? m[2] : head || 'code'), el('span', 'grow'), copy);
    if ((m ? m[1] : head).toLowerCase() === 'html') { const v = el('button', 'pill', '▶ ' + t('view')); v.onclick = () => preview(code); bar.append(v) }
    wrap.append(bar, el('pre', '', code)); box.append(wrap);
  });
  if (final && box.classList.contains('assistant')) actions(box, text);
}
let apkCtx = null, lastApk = null;
function actions(box, text) {
  const fl = filesOf(text), html = htmlOf(text); if (!fl.length && !html) return;
  const native = fl.length > 0 && fl.every(f => f.path.startsWith('app/src/main/'));
  const bar = el('div', 'acts');
  if (fl.length && !native) {
    const z = el('button', 'pill', '⬇ ' + t('zip'));
    z.onclick = async () => save(await (await api('/api/zip', { json: { mode: 'plain', files: fl } })).blob(), 'project.zip');
    bar.append(z);
  }
  if (native || html) {
    const a = el('button', 'pill', '📱 ' + t('apk'));
    a.onclick = () => { apkCtx = native ? { mode: 'native', files: fl } : { mode: 'web', html }; $('#apkMsg').textContent = ''; $('#buildNow').disabled = !me.build; $('#buildNA').hidden = me.build; $('#apk').showModal() };
    bar.append(a);
  }
  box.append(bar);
}
function save(blob, name) { const a = el('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000) }
let html = '';
function preview(code) { html = code; $('#preview iframe').srcdoc = code; $('#preview').showModal() }
$('#download').onclick = () => { const a = el('a'); a.href = URL.createObjectURL(new Blob([html], { type: 'text/html' })); a.download = 'index.html'; a.click() };
$$('[data-close]').forEach(b => b.onclick = () => b.closest('dialog').close());

function bubble(role, text) {
  const b = el('div', 'msg ' + role); b.dir = 'auto'; render(b, text, role === 'assistant' && text !== '…'); $('#msgs').append(b);
  $('#welcome').hidden = true; $('#msgs').scrollTop = 1e9; return b;
}
function reset() { if (busy) return; chat = null; $('#msgs').textContent = ''; $('#welcome').hidden = false; closePanels() }
function closePanels() { $('#side').classList.remove('open'); $('#hist').classList.remove('open') }
function setTool(v) { tool = v; $$('.nav[data-tool]').forEach(b => b.classList.toggle('on', b.dataset.tool === v)); chips(); closePanels(); $('#text').focus() }
function chips() {
  const c = $('#chips'); c.textContent = '';
  if (tool) { const b = el('button', 'chip', t(tool) + ' ✕'); b.type = 'button'; b.onclick = () => setTool(''); c.append(b) }
  if (file) { const b = el('button', 'chip', '📄 ' + file.name + ' ✕'); b.type = 'button'; b.onclick = () => { file = null; chips() }; c.append(b) }
}
$$('[data-tool]').forEach(b => b.onclick = () => setTool(b.dataset.tool));
$$('.new').forEach(b => b.onclick = reset);
$$('[data-open]').forEach(b => b.onclick = e => { e.stopPropagation(); $('#' + b.dataset.open).classList.toggle('open') });
$('#center').onclick = e => { if (!e.target.closest('[data-open],[data-tool]')) closePanels() };

async function loadModels() {
  const s = $('#model'); s.textContent = '';
  const p = $('#provider').value; store.set('provider', p);
  try {
    const list = await get('/api/models?provider=' + p);
    if (p !== $('#provider').value) return;
    s.textContent = '';
    list.forEach(m => s.add(new Option((m.free ? `🟢 ${t('free')} · ` : '') + m.id, m.id)));
    const saved = store.get('model:' + p); if (list.some(m => m.id === saved)) s.value = saved;
  } catch (e) { s.add(new Option(e.message === 'no_key' ? t('needKey') : t('err'), '')) }
}
$('#provider').onchange = loadModels;
$('#model').onchange = () => store.set('model:' + $('#provider').value, $('#model').value);

async function refreshMe() {
  me = await get('/api/me');
  const s = $('#provider'), cur = s.value || store.get('provider'); s.textContent = '';
  me.providers.forEach(p => s.add(new Option((p.ready ? '● ' : '○ ') + p.name, p.id)));
  s.value = cur || (me.providers.find(p => p.ready) || me.providers[0]).id;
  await loadModels();
}
$('#openKeys').onclick = () => {
  const box = $('#keyrows'); box.textContent = '';
  me.providers.filter(p => p.id !== 'ollama').forEach(p => {
    const row = el('form', 'row'), i = el('input'), b = el('button', 'pill', t('save'));
    i.type = 'password'; i.autocomplete = 'off'; i.placeholder = p.ready ? '••••••••' : 'API key'; i.dir = 'ltr';
    row.append(el('b', '', p.name), i, b);
    row.onsubmit = async e => { e.preventDefault(); try { await api('/api/key', { json: { provider: p.id, key: i.value } }); i.value = ''; b.textContent = t('saved'); await refreshMe() } catch { b.textContent = t('err') } };
    box.append(row);
  });
  closePanels(); $('#keys').showModal();
};

function drawList() {
  const q = $('#search').value.toLowerCase(), l = $('#list'); l.textContent = '';
  chats.filter(c => c.title.toLowerCase().includes(q)).forEach(c => {
    const row = el('div', 'item'), open = el('button', 'open'), del = el('button', 'pill', '✕'); del.title = t('del');
    open.append(el('b', '', c.title), el('small', '', new Date(c.updated * 1000).toLocaleDateString(lang === 'fa' ? 'fa-IR' : lang)));
    open.onclick = async () => { if (busy) return; const m = await get('/api/chats/' + c.id); reset(); chat = c.id; m.forEach(x => bubble(x.role, x.content)) };
    del.onclick = async () => { if (busy) return; await api('/api/chats/' + c.id, { method: 'DELETE' }); if (chat === c.id) reset(); loadChats() };
    row.append(open, del); l.append(row);
  });
}
async function loadChats() { chats = await get('/api/chats'); drawList() }
$('#search').oninput = drawList;

$('#attach').onclick = () => $('#file').click();
$('#file').onchange = async e => {
  const f = e.target.files[0]; if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  try { file = await get('/api/upload', { method: 'POST', body: fd }); chips() } catch (x) { alert(t('err') + ': ' + x.message) }
  e.target.value = '';
};
$('#text').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('#composer').requestSubmit() } };
$('#composer').onsubmit = async e => {
  e.preventDefault();
  const text = $('#text').value.trim(), provider = $('#provider').value, model = $('#model').value;
  if (!text || busy) return;
  if (!model) return alert(t('needModel'));
  busy = true; $('#text').value = '';
  bubble('user', text); const b = bubble('assistant', '…'); let out = '';
  try {
    const r = await api('/api/chat', { json: { chat, provider, model, text, tool, lang, file: file?.text } });
    file = null; chips();
    const rd = r.body.getReader(), dec = new TextDecoder(); let buf = '';
    for (;;) {
      const { value, done } = await rd.read(); if (done) break;
      buf += dec.decode(value, { stream: true }); const lines = buf.split('\n'); buf = lines.pop();
      for (const line of lines) {
        const d = JSON.parse(line);
        if (d.chat) chat = d.chat;
        if (d.delta) out += d.delta;
        if (d.error) out += `\n${t('err')}: ${d.error}`;
      }
      if (out) { render(b, out); $('#msgs').scrollTop = 1e9 }
    }
    if (out) render(b, out, true);
  } catch (x) { render(b, `${t('err')}: ${x.message}`) }
  busy = false; loadChats();
};

/* ---- APK + USB ---- */
const say = (m, bad) => { const p = $('#apkMsg'); p.textContent = m; p.style.color = bad ? '#e5484d' : '' };
const apkBody = () => ({ ...apkCtx, name: $('#apkName').value });
$('#zipGh').onclick = async () => { try { say(t('working')); save(await (await api('/api/zip', { json: apkBody() })).blob(), 'ParsApp.zip'); say(t('done')) } catch (e) { say(t('err') + ': ' + e.message, 1) } };
$('#buildNow').onclick = async () => {
  try {
    say(t('working')); $('#buildNow').disabled = true;
    const blob = await (await api('/api/build', { json: apkBody() })).blob(); lastApk = blob; save(blob, 'app-debug.apk'); say(t('done'));
  } catch (e) { say(t('err') + ': ' + e.message, 1) }
  $('#buildNow').disabled = !me.build;
};
$('#toUsb').onclick = () => { $('#apk').close(); $('#usbd').showModal() };
const ulog = m => { const p = $('#usbLog'); p.textContent += m + '\n'; p.scrollTop = 1e9 };
$('#apkFile').onchange = e => { lastApk = e.target.files[0] || lastApk };
async function viaWebUsb() {
  if (!lastApk) return ulog(t('noApk'));
  if (!navigator.usb) return ulog(t('usbNo'));
  try {
    ulog(t('working'));
    const lib = n => import(`https://cdn.jsdelivr.net/npm/@yume-chan/${n}@2/+esm`);
    const [core, usb, cred, bin] = await Promise.all([lib('adb'), lib('adb-daemon-webusb'), lib('adb-credential-web'), lib('android-bin')]);
    const dev = await usb.AdbDaemonWebUsbDeviceManager.BROWSER.requestDevice();
    if (!dev) return;
    const connection = await dev.connect();
    ulog('USB ✓ ' + dev.serial + ' — ' + t('usbHint'));
    const transport = await core.AdbDaemonTransport.authenticate({ serial: dev.serial, connection, credentialStore: new cred.default() });
    const adb = new core.Adb(transport), pm = new bin.PackageManager(adb);
    const tries = [
      () => pm.install([lastApk.stream()]),
      async () => { const s = await pm.installStream(lastApk.size); await lastApk.stream().pipeTo(s.writable || s) },
      () => pm.installStream(lastApk.size, lastApk.stream()),
    ];
    let err;
    for (const f of tries) { try { await f(); err = null; break } catch (e) { err = e; ulog('… ' + (e?.message || e)) } }
    try { await adb.close() } catch {}
    if (err) throw err;
    ulog('✓ ' + t('installed'));
  } catch (e) { ulog('✗ ' + (e?.message || e)) }
}
async function viaBridge() {
  if (!lastApk) return ulog(t('noApk'));
  const base = 'http://127.0.0.1:8777', h = { 'x-token': $('#bridgeToken').value.trim() };
  try {
    const d = await (await fetch(base + '/devices', { headers: h })).json();
    ulog('adb: ' + (d.devices.join(', ') || d.unauthorized.map(x => x + ' (unauthorized — allow on phone)').join(', ') || 'no device'));
    if (!d.devices.length) return;
    ulog(t('working'));
    const r = await (await fetch(base + '/install', { method: 'POST', headers: { ...h, 'content-type': 'application/octet-stream' }, body: lastApk })).json();
    ulog((r.ok ? '✓ ' + t('installed') : '✗ ') + '\n' + r.output);
  } catch (e) { ulog('✗ bridge: ' + e.message) }
}
$('#webusb').onclick = viaWebUsb; $('#viaBridge').onclick = viaBridge;

(async () => {
  setLang(lang);
  fetch('/static/logo.svg').then(r => r.text()).then(s => { $('#mark').innerHTML = s; $('#splash').classList.add('go') });
  const wait = new Promise(r => setTimeout(r, 4200));
  try { me = await get('/api/me') } catch {}
  await wait;
  $('#app').hidden = false; setLang(lang);
  if (me) { refreshMe(); loadChats() }
  $('#splash').classList.add('out'); setTimeout(() => $('#splash').remove(), 700);
})();
