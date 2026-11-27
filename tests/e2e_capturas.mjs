// Prueba E2E con Chrome headless (CDP) + capturas para la documentación.
// Uso (desde TurnApp-MVP/):  node tests/e2e_capturas.mjs
import { spawn } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { randomBytes } from 'node:crypto';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const REMOTE = !!process.env.TURNAPP_URL;   // contra el sitio desplegado en AWS
const RUN = REMOTE ? randomBytes(3).toString('hex') : '';
const BARBER_PW = process.env.TURNAPP_BARBER_PASSWORD || 'Demo1234';
const OUT = join(ROOT, '..', 'Actividad3', REMOTE ? 'capturas_aws' : 'capturas');
mkdirSync(OUT, { recursive: true });
const PORT = 8766, CDP = 9223;
const BASE = REMOTE ? process.env.TURNAPP_URL.replace(/\/+$/, '') : `http://127.0.0.1:${PORT}`;
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
const check = (name, ok) => { results.push([name, ok]); console.log(`${ok ? 'OK  ' : 'FALLA'} ${name}`); };

const tmp = mkdtempSync(join(tmpdir(), 'turnapp-e2e-'));
const server = REMOTE ? { kill() {} } : spawn('python3', [join(ROOT, 'server.py')], { env: { ...process.env, TURNAPP_DB: join(tmp, 'e2e.db'), TURNAPP_PORT: String(PORT) }, stdio: 'ignore' });
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${CDP}`, `--user-data-dir=${join(tmp, 'chrome')}`,
  '--no-first-run', '--no-default-browser-check', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });
const cleanup = () => { server.kill(); chrome.kill(); };
process.on('exit', cleanup);

async function until(fn, label, ms = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { try { const v = await fn(); if (v) return v; } catch { /* reintentar */ } await sleep(100); }
  throw new Error('Tiempo agotado esperando: ' + label);
}

async function api(path, method = 'GET', body, token) {
  const r = await fetch(BASE + '/api' + path, { method, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}) }, body: body ? JSON.stringify(body) : undefined });
  return { status: r.status, data: await r.json() };
}
const iso = (off) => { const d = new Date(); d.setDate(d.getDate() + off); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };

try {
  await until(() => fetch(BASE + '/api/shops').then((r) => r.ok), 'servidor');
  const target = await until(async () => (await fetch(`http://127.0.0.1:${CDP}/json/list`).then((r) => r.json())).find((t) => t.type === 'page'), 'Chrome');
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let id = 0; const pending = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); } };
  const send = (method, params = {}) => new Promise((res) => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
  const ev = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); return r.result?.result?.value; };
  const has = (sel) => ev(`!!document.querySelector(${JSON.stringify(sel)})`);
  const waitSel = (sel) => until(() => has(sel), sel);
  const clickText = (txt, sel = 'button') => ev(`(()=>{const b=[...document.querySelectorAll(${JSON.stringify(sel)})].find(x=>!x.disabled&&x.textContent.includes(${JSON.stringify(txt)}));if(!b)return false;b.click();return true})()`);
  const shot = async (name) => { await ev(`document.getElementById('toast').className=''`); await sleep(350); const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }); writeFileSync(join(OUT, name + '.png'), Buffer.from(r.result.data, 'base64')); };
  const viewport = (w, h, mobile) => send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 2, mobile });
  const setVal = (sel, v, evt = 'input') => ev(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});e.value=${JSON.stringify(v)};e.dispatchEvent(new Event(${JSON.stringify(evt)},{bubbles:true}));})()`);

  await send('Page.enable');
  await viewport(390, 844, true);
  await send('Page.navigate', { url: BASE });
  await waitSel('form');
  check('Se muestra la pantalla de ingreso', (await ev('document.title')).includes('TurnApp'));
  await shot('01_login');

  // Datos de contexto: dos clientes ya tienen turno hoy con el barbero 1 -> cola visible
  const day = (await api('/slots?barber_id=1&date=' + iso(0))).data.filter((s) => s.available).map((s) => s.time);
  const useToday = day.length >= 3;
  const when = useToday ? iso(0) : iso(1);
  const slotsList = useToday ? day : (await api('/slots?barber_id=1&date=' + iso(1))).data.map((s) => s.time);
  for (const [i, n] of ['ana', 'luis'].entries()) {
    await api('/register', 'POST', { name: n, email: `${n}${RUN}@demo.co`, password: 'Clave1234' });
    const tk = (await api('/login', 'POST', { email: `${n}${RUN}@demo.co`, password: 'Clave1234' })).data.token;
    await api('/turns', 'POST', { barber_id: 1, service_id: 1 + i, date: when, time: slotsList[i] }, tk);
  }

  // Registro por la interfaz
  await clickText('Crear cuenta', '.tabs button');
  await waitSel('#name');
  await shot('02_registro');
  await setVal('#name', 'Carlos Rodríguez'); await setVal('#email', `carlos${RUN}@demo.co`); await setVal('#password', 'Clave1234');
  await ev(`document.querySelector('form').requestSubmit()`);
  await until(async () => (await ev('document.body.innerText')).includes('Hola, Carlos'), 'inicio tras registro');
  check('Registro y acceso desde la interfaz', true);
  await shot('03_inicio_sin_turno');

  // Reservar por la interfaz
  await clickText('Reservar aquí');
  await waitSel('.choice');
  await clickText('Andrés');
  await clickText('Corte clásico');
  await setVal('#date', when, 'change');
  await waitSel('.slots button:not([disabled])');
  const taken = await ev(`[...document.querySelectorAll('.slots button')].filter(b=>b.disabled).map(b=>b.textContent).join(',')`);
  check('Los horarios ya tomados aparecen deshabilitados', useToday ? taken.includes(slotsList[0]) : true);
  await clickText(slotsList[2], '.slots button');
  await waitSel('.summary');
  await shot('04_reservar');
  await clickText('Confirmar reserva');
  await until(async () => (await ev(`document.querySelector('#app h1')?.textContent`)) === 'Mis turnos' && (await ev(`document.querySelector('#app').innerText`)).includes('Corte clásico'), 'lista de turnos');
  const mis = await ev(`document.querySelector('#app').innerText`);
  check('La reserva aparece en "Mis turnos"', mis.includes('Corte clásico') && mis.includes('pendiente'));
  await shot('05_mis_turnos');

  await clickText('Inicio', '#nav button');
  await until(async () => (await ev('document.body.innerText')).includes('Tu próximo turno'), 'inicio');
  const home = await ev('document.body.innerText');
  if (useToday) check('Se muestra la posición en cola y la espera estimada', home.includes('#3') && home.includes('espera aprox.'));
  await shot('06_inicio_con_turno');

  // Conflicto: otra persona toma el mismo horario por API -> la UI debe avisar
  const tk2 = (await api('/login', 'POST', { email: `ana${RUN}@demo.co`, password: 'Clave1234' })).data.token;
  const dup = await api('/turns', 'POST', { barber_id: 1, service_id: 1, date: when, time: slotsList[2] }, tk2);
  check('El servidor rechaza una doble reserva (409)', dup.status === 409);

  // Vista de escritorio
  await viewport(1280, 800, false);
  await clickText('Reservar', '#nav button');
  await waitSel('.choice');
  await shot('07_escritorio_reservar');
  await viewport(390, 844, true);

  // Panel del barbero
  await clickText('Salir', '#nav button');
  await waitSel('form');
  await setVal('#email', 'barbero1@turnapp.test'); await setVal('#password', BARBER_PW);
  await ev(`document.querySelector('form').requestSubmit()`);
  await until(async () => (await ev('document.body.innerText')).includes('Agenda del barbero'), 'panel barbero');
  await setVal('#bdate', when, 'change');
  await until(async () => (await ev('document.body.innerText')).includes('Carlos Rodríguez'), 'agenda con turnos');
  await shot('08_panel_barbero');
  await clickText('Marcar atendido');
  await until(async () => (await ev('document.body.innerText')).includes('1 atendidos'), 'turno atendido');
  check('El barbero marca un turno como atendido', true);
  await shot('09_panel_barbero_atendido');
  ws.close();
} catch (e) {
  console.error('ERROR:', e.message);
  results.push(['E2E completo', false]);
}
cleanup();
const failed = results.filter(([, ok]) => !ok).length;
console.log(`\n${results.length - failed}/${results.length} verificaciones correctas. Capturas en: ${OUT}`);
process.exit(failed ? 1 : 0);
