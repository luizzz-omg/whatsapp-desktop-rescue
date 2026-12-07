const TOKEN = document.querySelector('meta[name=token]').content;
const $ = (id) => document.getElementById(id);
const fmt = (n) => (n ?? 0).toLocaleString('es');
let polling = null;

async function api(path, body) {
  const r = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'X-Token': TOKEN, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok || data.error) throw new Error(data.error || `Error ${r.status}`);
  return data;
}

function render(s) {
  $('carpeta').textContent = s.carpeta;
  const pk = $('paquetes');
  if (!s.windows) {
    pk.innerHTML = '<p class="hint">Esta computadora no es Windows: puedes usar el paso 3 con un historial ya creado.</p>';
  } else if (!s.paquetes.length) {
    pk.innerHTML = '<p class="hint">No se encontró WhatsApp Desktop de Microsoft Store en este usuario. Si tienes una copia de su carpeta (AppData\\Local\\Packages\\5319275A.WhatsAppDesktop_…), usa el segundo botón.</p>';
  } else {
    pk.innerHTML = s.paquetes.map((p) => `<div class="pkg"><span><b>${p.nombre}</b> · ${p.sesion_guardada ? 'sesión guardada' : 'sin sesión'}</span>
      <small>${p.indexeddb_mb} MB · última actividad ${p.ultima_actividad ?? '—'}</small></div>`).join('');
  }
  const h = s.historial;
  const saved = s.copias_guardadas || [];
  const pending = saved.filter((c) => !(h && h.copias.includes(c)));
  $('copiasGuardadas').innerHTML = saved.length
    ? `<b>Copias guardadas: ${saved.length}</b> (la última: ${saved[saved.length - 1]}).` +
      (pending.length ? ` <span class="err">${pending.length} todavía sin leer: usa «Volver a leer las copias guardadas».</span>` : ' Todas leídas.')
    : 'Todavía no hay copias guardadas.';
  $('historial').innerHTML = h
    ? `<div class="stat"><b>${fmt(h.mensajes)}</b>mensajes</div><div class="stat"><b>${fmt(h.conversaciones)}</b>conversaciones</div>
       <div class="stat"><b>${fmt(h.archivos)}</b>archivos</div><div class="stat"><b>${h.ultimo ?? '—'}</b>último mensaje</div>
       <div class="stat"><b>${h.copias.length}</b>copias</div>`
    : '<p class="hint">Todavía no hay copias.</p>';
  const v = $('abrirVisor');
  v.hidden = !s.visor;
  v.href = '/visor/visor/ABRIR.html';
  const busy = s.trabajo && s.trabajo.estado === 'en curso';
  for (const id of ['copiar', 'usarCopia', 'descargar', 'zip', 'combinar', 'cambiarCarpeta', 'releer']) $(id).disabled = busy;
  $('releer').disabled = busy || !saved.length;
  $('descargar').disabled = busy || !h; $('zip').disabled = busy || !h; $('combinar').disabled = busy || !h;
  if (s.trabajo) showJob(s.trabajo);
}

function showJob(j) {
  $('registro').hidden = false;
  $('trabajoNombre').textContent = `${j.nombre} — ${j.estado}`;
  $('log').textContent = j.registro.join('\n') + (j.error ? `\n\nError: ${j.error}` : '');
  $('log').scrollTop = $('log').scrollHeight;
  const bar = $('barra');
  if (j.progreso && j.progreso.total) {
    bar.hidden = false;
    bar.firstElementChild.style.width = `${(100 * j.progreso.hecho) / j.progreso.total}%`;
  } else bar.hidden = true;
  if (j.estado !== 'en curso' && j.nombre.startsWith('Preparar') && j.resultado) showPhone(j.resultado);
}

function showPhone(r) {
  const e = r.estadisticas || {};
  const sinChat = (r.omitidos || {}).chat_sin_correspondencia || 0;
  const aviso = sinChat ? `<p class="hint"><b>${fmt(sinChat)} mensajes no entraron</b> porque su grupo todavía no existe en el celular.
    Cuando alguien escriba en esos grupos, crea otra copia en el celular y repite este paso: lo ya incorporado no se duplica.</p>` : '';
  const links = Object.entries(r.enlaces || {}).map(([n, u]) => `<a class="button" href="${u}?t=${TOKEN}" target="_blank">${n}</a>`).join(' ');
  $('resultado').innerHTML = `<div class="ok"><b>Copia lista y verificada.</b>
    <p>${fmt(e.insertados)} mensajes de la computadora incorporados · ${fmt(e.citas)} respuestas con su cita ·
    ${fmt(e.esperas_reemplazadas)} “Esperando el mensaje” reemplazados · ${fmt(r.archivos_media)} archivos para la carpeta Media.</p>
    <p>Los mensajes que ya tenía el celular quedaron idénticos.</p>${aviso}
    <div class="row">${links}<button class="ghost" id="abrirSalida">Abrir la carpeta</button></div>
    <p class="hint">Sigue los pasos de <b>INSTRUCCIONES.html</b> para restaurarla en el celular.</p></div>`;
  $('abrirSalida').onclick = () => api('/api/abrir', { ruta: r.carpeta });
}

async function refresh() {
  try {
    const s = await api('/api/estado');
    render(s);
    const running = s.trabajo && s.trabajo.estado === 'en curso';
    if (running && !polling) polling = setInterval(refresh, 1500);
    if (!running && polling) { clearInterval(polling); polling = null; }
  } catch (e) { console.error(e); }
}

async function run(path, body) {
  try { await api(path, body || {}); refresh(); polling = polling || setInterval(refresh, 1500); }
  catch (e) { alert(e.message); }
}

$('copiar').onclick = () => run('/api/copiar');
$('usarCopia').onclick = async () => {
  const r = await api('/api/elegir-paquete', {});
  if (r.carpeta) run('/api/copiar', { carpeta: r.carpeta });
};
$('descargar').onclick = () => run('/api/descargar');
$('zip').onclick = () => run('/api/zip');
$('releer').onclick = () => run('/api/releer');
$('cambiarCarpeta').onclick = async () => render(await api('/api/carpeta', {}));
$('abrirCarpeta').onclick = () => api('/api/abrir', {});
$('combinar').onclick = async () => {
  const f = $('archivo').files[0];
  const clave = $('clave').value;
  if (!f) return alert('Elige el archivo msgstore.db.crypt15 del celular.');
  if (clave.replace(/[^0-9a-fA-F]/g, '').length !== 64) return alert('La clave debe tener 64 caracteres (0-9 y a-f).');
  $('combinar').disabled = true;
  $('resultado').innerHTML = '<p class="hint">Subiendo la copia del celular a la herramienta (queda en esta computadora)…</p>';
  try {
    const r = await fetch(`/api/subir?nombre=${encodeURIComponent(f.name)}`, { method: 'POST', headers: { 'X-Token': TOKEN }, body: f });
    const up = await r.json();
    if (!r.ok || up.error) throw new Error(up.error || 'No se pudo subir el archivo');
    $('clave').value = '';
    $('resultado').innerHTML = '';
    await run('/api/celular', { archivo: up.archivo, clave });
  } catch (e) { alert(e.message); $('combinar').disabled = false; }
};
refresh();
