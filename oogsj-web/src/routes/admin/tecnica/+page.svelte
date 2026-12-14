<script lang="ts">
  import { onMount, onDestroy } from 'svelte';
  import { authStore, type AdminUser } from '$lib/stores/auth';
  import AdminSidebar from '$lib/components/admin/AdminSidebar.svelte';

  type Adjunto = { id: number; nombre: string; mime: string | null; size_bytes: number | null; created_at: string | null; subido_por: string | null };
  type Nota = {
    id: number; titulo: string; contenido: string; categoria: string | null;
    created_at: string | null; updated_at: string | null;
    creado_por: string | null; editado_por: string | null;
    n_adjuntos?: number; adjuntos?: Adjunto[];
  };
  type Evento = { id: number; accion: string; nota_id: number | null; nota_titulo: string | null; detalle: string | null; usuario: string; email: string; fecha: string };

  const CATEGORIAS = ['Sensores y equipos', 'Procedimientos', 'Mantenimiento', 'Proveedores y contactos', 'Infraestructura y servidores', 'Otros'];
  const ACCIONES: Record<string, string> = {
    crear: 'Creó la nota', editar: 'Editó la nota', borrar: 'Borró la nota',
    adjuntar: 'Subió un archivo', quitar_adjunto: 'Quitó un archivo', descargar: 'Descargó un archivo',
  };

  let user: AdminUser | null = null;
  const unsub = authStore.subscribe(s => { user = s.user; });
  $: esMaster = user?.admin_role === 'master';

  let tab: 'notas' | 'historial' = 'notas';
  let notas: Nota[] = [];
  let eventos: Evento[] = [];
  let cargando = true;
  let errorMsg = '';
  let busqueda = '';
  let filtroCat = '';
  let timer: ReturnType<typeof setTimeout>;

  // Modales
  let modal: 'none' | 'ver' | 'crear' | 'editar' | 'borrar' = 'none';
  let actual: Nota | null = null;
  let guardando = false;
  let modalError = '';
  let fTitulo = '', fCategoria = '', fContenido = '';
  let fArchivos: FileList | null = null;
  let inputArchivos: HTMLInputElement;
  let subiendo = false;

  async function api(url: string, init: RequestInit = {}) {
    const res = await fetch(url, { credentials: 'include', ...init });
    if (!res.ok) {
      let msg = 'Error inesperado';
      try { msg = (await res.json()).error ?? msg; } catch {}
      if (res.status === 403) msg = 'Sin acceso: se requiere administrador master.';
      if (res.status === 413) msg = 'El archivo es demasiado grande (máximo 50 MB).';
      throw new Error(msg);
    }
    return res.json();
  }

  async function cargarNotas() {
    cargando = true; errorMsg = '';
    try {
      const qs = new URLSearchParams();
      if (busqueda.trim()) qs.set('q', busqueda.trim());
      if (filtroCat) qs.set('categoria', filtroCat);
      notas = (await api(`/api/tecnica/notas?${qs}`)).notas ?? [];
    } catch (e: any) {
      errorMsg = e.message;
    } finally { cargando = false; }
  }

  async function cargarHistorial() {
    cargando = true; errorMsg = '';
    try { eventos = (await api('/api/tecnica/historial?limit=200')).eventos ?? []; }
    catch (e: any) { errorMsg = e.message; }
    finally { cargando = false; }
  }

  function cambiarTab(t: typeof tab) { tab = t; t === 'notas' ? cargarNotas() : cargarHistorial(); }
  function onBuscar() { clearTimeout(timer); timer = setTimeout(cargarNotas, 300); }

  async function abrirVer(n: Nota) {
    modalError = ''; modal = 'ver'; actual = { ...n, adjuntos: undefined };
    try { actual = await api(`/api/tecnica/notas/${n.id}`); }
    catch (e: any) { modalError = e.message; }
  }

  function abrirCrear() {
    fTitulo = ''; fCategoria = ''; fContenido = ''; fArchivos = null;
    actual = null; modalError = ''; modal = 'crear';
  }

  function abrirEditar() {
    if (!actual) return;
    fTitulo = actual.titulo; fCategoria = actual.categoria ?? ''; fContenido = actual.contenido;
    modalError = ''; modal = 'editar';
  }

  function cerrar() { modal = 'none'; actual = null; modalError = ''; }

  async function subir(notaId: number, files: FileList) {
    const fd = new FormData();
    for (const f of Array.from(files)) fd.append('files', f);
    await api(`/api/tecnica/notas/${notaId}/adjuntos`, { method: 'POST', body: fd });
  }

  async function guardar() {
    if (!fTitulo.trim()) { modalError = 'El título es obligatorio.'; return; }
    guardando = true; modalError = '';
    const body = JSON.stringify({ titulo: fTitulo.trim(), categoria: fCategoria || null, contenido: fContenido });
    try {
      let id: number;
      if (modal === 'editar' && actual) {
        id = actual.id;
        await api(`/api/tecnica/notas/${id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body });
      } else {
        id = (await api('/api/tecnica/notas', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body })).id;
        if (fArchivos?.length) await subir(id, fArchivos);
      }
      await cargarNotas();
      await abrirVer({ id } as Nota);
    } catch (e: any) {
      modalError = e.message;
    } finally { guardando = false; }
  }

  async function agregarArchivos() {
    if (!actual || !inputArchivos?.files?.length) return;
    subiendo = true; modalError = '';
    try {
      await subir(actual.id, inputArchivos.files);
      inputArchivos.value = '';
      actual = await api(`/api/tecnica/notas/${actual.id}`);
      cargarNotas();
    } catch (e: any) { modalError = e.message; }
    finally { subiendo = false; }
  }

  async function quitarAdjunto(a: Adjunto) {
    if (!actual || !confirm(`¿Quitar "${a.nombre}"? El archivo se borra del servidor.`)) return;
    try {
      await api(`/api/tecnica/adjuntos/${a.id}`, { method: 'DELETE' });
      actual = await api(`/api/tecnica/notas/${actual.id}`);
      cargarNotas();
    } catch (e: any) { modalError = e.message; }
  }

  async function eliminar() {
    if (!actual) return;
    guardando = true;
    try {
      await api(`/api/tecnica/notas/${actual.id}`, { method: 'DELETE' });
      cerrar(); await cargarNotas();
    } catch (e: any) { modalError = e.message; }
    finally { guardando = false; }
  }

  function fmtFecha(iso: string | null, hora = false) {
    if (!iso) return '—';
    const o: Intl.DateTimeFormatOptions = { day: '2-digit', month: '2-digit', year: 'numeric' };
    if (hora) Object.assign(o, { hour: '2-digit', minute: '2-digit' });
    return new Date(iso).toLocaleString('es-AR', o);
  }
  function fmtTam(b: number | null) {
    if (b == null) return '';
    return b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`;
  }

  onMount(() => { if (user?.admin_role === 'master') cargarNotas(); else cargando = false; });
  onDestroy(() => { unsub(); clearTimeout(timer); });
</script>

<div class="admin-shell">
  <AdminSidebar {user} />

  <main class="main-content">
    {#if !esMaster}
      <div class="restringido">
        <span>🔒</span>
        <h2>Acceso restringido</h2>
        <p>El Área técnica es solo para administradores con rol master.</p>
      </div>
    {:else}
      <header class="main-header">
        <div>
          <h1>🔒 Área técnica</h1>
          <p>Información interna del observatorio. No se publica: solo la ven los administradores master.</p>
        </div>
        {#if tab === 'notas'}
          <button class="btn-primary" on:click={abrirCrear}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            Nueva nota
          </button>
        {/if}
      </header>

      <div class="tabs">
        <button class:activo={tab === 'notas'} on:click={() => cambiarTab('notas')}>Notas</button>
        <button class:activo={tab === 'historial'} on:click={() => cambiarTab('historial')}>Historial</button>
      </div>

      {#if errorMsg}<div class="error-banner">{errorMsg}</div>{/if}

      {#if tab === 'notas'}
        <div class="filtros">
          <input type="search" placeholder="Buscar en títulos y contenido…" bind:value={busqueda} on:input={onBuscar} />
          <select bind:value={filtroCat} on:change={cargarNotas}>
            <option value="">Todas las categorías</option>
            {#each CATEGORIAS as c}<option value={c}>{c}</option>{/each}
          </select>
        </div>

        {#if cargando}
          <div class="skeletons">{#each Array(4) as _}<div class="skeleton"></div>{/each}</div>
        {:else if notas.length === 0}
          <div class="vacio"><span>🗂️</span><p>{busqueda || filtroCat ? 'No hay notas que coincidan.' : 'Todavía no hay notas técnicas.'}</p></div>
        {:else}
          <div class="cards">
            {#each notas as n (n.id)}
              <button class="card" on:click={() => abrirVer(n)}>
                <div class="card-top">
                  {#if n.categoria}<span class="badge-cat">{n.categoria}</span>{/if}
                  {#if n.n_adjuntos}<span class="badge-adj">📎 {n.n_adjuntos}</span>{/if}
                </div>
                <h3 class="card-titulo">{n.titulo}</h3>
                <p class="card-preview">{n.contenido.slice(0, 160)}{n.contenido.length > 160 ? '…' : ''}</p>
                <span class="card-fecha">Editada {fmtFecha(n.updated_at, true)}{n.editado_por ? ` por ${n.editado_por}` : ''}</span>
              </button>
            {/each}
          </div>
        {/if}
      {:else}
        {#if cargando}
          <div class="skeletons">{#each Array(2) as _}<div class="skeleton"></div>{/each}</div>
        {:else if eventos.length === 0}
          <div class="vacio"><span>🕓</span><p>Sin movimientos todavía.</p></div>
        {:else}
          <div class="tabla-wrap">
            <table class="tabla">
              <thead><tr><th>Fecha</th><th>Usuario</th><th>Acción</th><th>Nota</th><th>Detalle</th></tr></thead>
              <tbody>
                {#each eventos as e (e.id)}
                  <tr>
                    <td class="nowrap">{fmtFecha(e.fecha, true)}</td>
                    <td>{e.usuario}</td>
                    <td><span class="accion accion-{e.accion}">{ACCIONES[e.accion] ?? e.accion}</span></td>
                    <td>{e.nota_titulo ?? '—'}</td>
                    <td class="detalle">{e.detalle ?? ''}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        {/if}
      {/if}
    {/if}
  </main>
</div>

<!-- ══ Ver nota ══ -->
{#if modal === 'ver' && actual}
  <!-- svelte-ignore a11y-click-events-have-key-events a11y-no-static-element-interactions -->
  <div class="dlg-overlay" on:click|self={cerrar}>
    <div class="dlg dlg-lg">
      <div class="dlg-header">
        <div>
          {#if actual.categoria}<span class="badge-cat">{actual.categoria}</span>{/if}
          <h2>{actual.titulo}</h2>
        </div>
        <button class="btn-x" on:click={cerrar} aria-label="Cerrar">✕</button>
      </div>
      {#if modalError}<div class="dlg-error">{modalError}</div>{/if}

      <p class="meta">
        Creada {fmtFecha(actual.created_at, true)}{actual.creado_por ? ` por ${actual.creado_por}` : ''} ·
        editada {fmtFecha(actual.updated_at, true)}{actual.editado_por ? ` por ${actual.editado_por}` : ''}
      </p>
      <div class="contenido">{actual.contenido || 'Sin contenido.'}</div>

      <div class="adjuntos">
        <h3>Archivos adjuntos</h3>
        {#if !actual.adjuntos}
          <p class="meta">Cargando…</p>
        {:else if actual.adjuntos.length === 0}
          <p class="meta">Sin archivos.</p>
        {:else}
          <ul>
            {#each actual.adjuntos as a (a.id)}
              <li>
                <a href="/api/tecnica/adjuntos/{a.id}" class="adj-nombre">📄 {a.nombre}</a>
                <span class="adj-meta">{fmtTam(a.size_bytes)} · {fmtFecha(a.created_at)}{a.subido_por ? ` · ${a.subido_por}` : ''}</span>
                <button class="btn-mini-del" on:click={() => quitarAdjunto(a)}>Quitar</button>
              </li>
            {/each}
          </ul>
        {/if}
        <div class="subir">
          <input type="file" multiple bind:this={inputArchivos} disabled={subiendo} />
          <button class="btn-edit" on:click={agregarArchivos} disabled={subiendo}>
            {subiendo ? 'Subiendo…' : 'Subir archivos'}
          </button>
        </div>
        <small class="ayuda">PDF, imágenes, Office, texto, CSV o ZIP · hasta 50 MB</small>
      </div>

      <div class="dlg-actions">
        <button class="btn-del" on:click={() => { modal = 'borrar'; }}>Eliminar nota</button>
        <button class="btn-cancel" on:click={cerrar}>Cerrar</button>
        <button class="btn-save" on:click={abrirEditar}>Editar</button>
      </div>
    </div>
  </div>
{/if}

<!-- ══ Crear / editar ══ -->
{#if modal === 'crear' || modal === 'editar'}
  <!-- svelte-ignore a11y-click-events-have-key-events a11y-no-static-element-interactions -->
  <div class="dlg-overlay" on:click|self={cerrar}>
    <div class="dlg dlg-lg">
      <div class="dlg-header">
        <h2>{modal === 'crear' ? 'Nueva nota técnica' : 'Editar nota'}</h2>
        <button class="btn-x" on:click={cerrar} aria-label="Cerrar">✕</button>
      </div>
      {#if modalError}<div class="dlg-error">{modalError}</div>{/if}

      <form on:submit|preventDefault={guardar} class="form">
        <label class="field">
          <span>Título <em>*</em></span>
          <input type="text" bind:value={fTitulo} disabled={guardando} maxlength="300" placeholder="Ej.: Calibración del sensor de oleaje de la boya" />
        </label>
        <label class="field">
          <span>Categoría</span>
          <select bind:value={fCategoria} disabled={guardando}>
            <option value="">Sin categoría</option>
            {#each CATEGORIAS as c}<option value={c}>{c}</option>{/each}
          </select>
        </label>
        <label class="field">
          <span>Contenido</span>
          <textarea bind:value={fContenido} disabled={guardando} rows="12" placeholder="Configuración, pasos, números de serie, contactos, observaciones…"></textarea>
        </label>
        {#if modal === 'crear'}
          <label class="field">
            <span>Archivos <small>(opcional · PDF, imágenes, Office, texto, CSV o ZIP · hasta 50 MB)</small></span>
            <input type="file" multiple bind:files={fArchivos} disabled={guardando} />
          </label>
        {/if}
        <div class="dlg-actions">
          <button type="button" class="btn-cancel" on:click={cerrar} disabled={guardando}>Cancelar</button>
          <button type="submit" class="btn-save" disabled={guardando}>
            {#if guardando}<span class="spin"></span> Guardando...{:else}Guardar{/if}
          </button>
        </div>
      </form>
    </div>
  </div>
{/if}

<!-- ══ Confirmar borrado ══ -->
{#if modal === 'borrar' && actual}
  <!-- svelte-ignore a11y-click-events-have-key-events a11y-no-static-element-interactions -->
  <div class="dlg-overlay" on:click|self={cerrar}>
    <div class="dlg dlg-sm">
      <h2>¿Eliminar nota?</h2>
      <p class="confirm-txt">Se borra <strong>"{actual.titulo}"</strong> y todos sus archivos adjuntos. Queda registrado en el historial.</p>
      {#if modalError}<div class="dlg-error">{modalError}</div>{/if}
      <div class="dlg-actions">
        <button class="btn-cancel" on:click={cerrar} disabled={guardando}>Cancelar</button>
        <button class="btn-danger" on:click={eliminar} disabled={guardando}>
          {#if guardando}<span class="spin"></span>{/if} Eliminar
        </button>
      </div>
    </div>
  </div>
{/if}

<style>
  .admin-shell { display: flex; min-height: 100vh; background: #f2f6f9; font-family: system-ui, sans-serif; }
  .main-content { flex: 1; display: flex; flex-direction: column; gap: 1.25rem; padding: 2rem; min-width: 0; }

  .main-header { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: 1rem; }
  .main-header h1 { margin: 0 0 0.2rem; font-size: 1.65rem; color: #09263a; font-weight: 800; }
  .main-header p  { margin: 0; color: #6a8090; font-size: 0.88rem; }

  .restringido { display: flex; flex-direction: column; align-items: center; gap: 0.5rem; padding: 5rem 1rem; color: #4f6575; text-align: center; }
  .restringido span { font-size: 3rem; }
  .restringido h2 { margin: 0; color: #09263a; }

  .btn-primary { display: flex; align-items: center; gap: 0.5rem; padding: 0.55rem 1.1rem; border-radius: 10px; border: none; background: #0d6ea8; color: white; font-size: 0.88rem; font-weight: 700; cursor: pointer; }
  .btn-primary:hover { background: #0a5a8a; }

  .tabs { display: flex; gap: 0.25rem; border-bottom: 2px solid #e1eaf0; }
  .tabs button { background: none; border: none; padding: 0.6rem 1.1rem; font-size: 0.9rem; font-weight: 600; color: #6a8090; cursor: pointer; border-bottom: 2px solid transparent; margin-bottom: -2px; }
  .tabs button.activo { color: #0d6ea8; border-bottom-color: #0d6ea8; }

  .filtros { display: flex; gap: 0.75rem; flex-wrap: wrap; }
  .filtros input, .filtros select { border: 1.5px solid #d4e2ea; border-radius: 10px; padding: 0.55rem 0.85rem; font-size: 0.9rem; background: white; color: #09263a; outline: none; }
  .filtros input { flex: 1; min-width: 220px; }
  .filtros input:focus, .filtros select:focus { border-color: #0d6ea8; }

  .error-banner { background: #fdf0ef; border: 1px solid #f5c6c2; border-radius: 12px; padding: 0.85rem 1.1rem; color: #9b2020; font-size: 0.88rem; }

  .skeletons { display: grid; grid-template-columns: repeat(2, 1fr); gap: 1rem; }
  .skeleton  { height: 150px; border-radius: 16px; background: linear-gradient(90deg, #e8eef2 25%, #f4f8fb 50%, #e8eef2 75%); background-size: 200% 100%; animation: shimmer 1.2s infinite; }
  @keyframes shimmer { 0%{background-position:200% 0} 100%{background-position:-200% 0} }

  .vacio { display: flex; flex-direction: column; align-items: center; gap: 0.75rem; padding: 4rem; color: #6a8090; }
  .vacio span { font-size: 2.5rem; }

  .cards { display: grid; grid-template-columns: repeat(2, 1fr); gap: 1rem; }
  .card { text-align: left; font: inherit; cursor: pointer; background: white; border-radius: 18px; padding: 1.25rem 1.5rem; display: flex; flex-direction: column; gap: 0.6rem; box-shadow: 0 2px 12px rgba(9,38,58,0.06); border: 1.5px solid rgba(9,38,58,0.06); transition: box-shadow 0.2s, border-color 0.2s; }
  .card:hover { box-shadow: 0 6px 20px rgba(9,38,58,0.1); border-color: #b9d6e8; }
  .card-top { display: flex; gap: 0.5rem; flex-wrap: wrap; min-height: 1.2rem; }
  .card-titulo  { margin: 0; font-size: 1rem; font-weight: 700; color: #09263a; line-height: 1.3; }
  .card-preview { margin: 0; font-size: 0.85rem; color: #5a6d7b; line-height: 1.55; flex: 1; white-space: pre-line; }
  .card-fecha { font-size: 0.76rem; color: #9aafba; }

  .badge-cat { display: inline-block; font-size: 0.72rem; font-weight: 700; background: #e8f4fc; color: #0d6ea8; border-radius: 99px; padding: 0.2rem 0.6rem; }
  .badge-adj { font-size: 0.72rem; font-weight: 700; background: #f3eefc; color: #6b3fa0; border-radius: 99px; padding: 0.2rem 0.6rem; }

  .tabla-wrap { background: white; border-radius: 16px; overflow-x: auto; box-shadow: 0 2px 12px rgba(9,38,58,0.06); }
  .tabla { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
  .tabla th { text-align: left; padding: 0.75rem 1rem; color: #6a8090; font-weight: 700; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.03em; border-bottom: 1px solid #e8eef2; }
  .tabla td { padding: 0.65rem 1rem; border-bottom: 1px solid #f0f5f8; color: #2a3f4e; vertical-align: top; }
  .nowrap { white-space: nowrap; }
  .detalle { color: #6a8090; }
  .accion { font-size: 0.75rem; font-weight: 700; border-radius: 99px; padding: 0.15rem 0.55rem; background: #eef3f6; color: #3a5060; white-space: nowrap; }
  .accion-borrar, .accion-quitar_adjunto { background: #fdf0ef; color: #c0392b; }
  .accion-crear, .accion-adjuntar { background: #d4f5e4; color: #1a7a4a; }
  .accion-descargar { background: #fff4d6; color: #8a6100; }

  .dlg-overlay { position: fixed; inset: 0; background: rgba(6,18,29,0.6); display: flex; align-items: center; justify-content: center; z-index: 1000; padding: 1rem; backdrop-filter: blur(2px); }
  .dlg { background: white; border-radius: 20px; padding: 2rem; width: 100%; max-width: 620px; max-height: 90vh; overflow-y: auto; box-shadow: 0 32px 80px rgba(0,0,0,0.3); display: flex; flex-direction: column; gap: 1.1rem; }
  .dlg-lg { max-width: 760px; }
  .dlg-sm { max-width: 440px; }
  .dlg-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 1rem; }
  .dlg h2 { margin: 0.35rem 0 0; font-size: 1.2rem; color: #09263a; font-weight: 700; }
  .btn-x { background: none; border: none; cursor: pointer; color: #8a9ba5; font-size: 1rem; padding: 0.25rem 0.4rem; border-radius: 6px; }
  .btn-x:hover { background: #f0f5f8; color: #09263a; }
  .dlg-error { background: #fdf0ef; border: 1px solid #f5c6c2; border-radius: 10px; padding: 0.7rem 1rem; color: #9b2020; font-size: 0.88rem; }

  .meta { margin: 0; color: #8a9ba5; font-size: 0.8rem; }
  .contenido { white-space: pre-wrap; background: #f8fbfd; border: 1px solid #e6eef3; border-radius: 12px; padding: 1rem 1.1rem; color: #22384a; font-size: 0.92rem; line-height: 1.6; max-height: 45vh; overflow-y: auto; }

  .adjuntos h3 { margin: 0 0 0.5rem; font-size: 0.95rem; color: #09263a; }
  .adjuntos ul { list-style: none; margin: 0 0 0.75rem; padding: 0; display: flex; flex-direction: column; gap: 0.4rem; }
  .adjuntos li { display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; padding: 0.5rem 0.75rem; border: 1px solid #e6eef3; border-radius: 10px; }
  .adj-nombre { color: #0d6ea8; font-weight: 600; font-size: 0.88rem; text-decoration: none; word-break: break-all; }
  .adj-nombre:hover { text-decoration: underline; }
  .adj-meta { color: #8a9ba5; font-size: 0.78rem; }
  .btn-mini-del { margin-left: auto; padding: 0.25rem 0.65rem; border-radius: 7px; border: none; background: #fdf0ef; color: #c0392b; font-size: 0.75rem; font-weight: 600; cursor: pointer; }
  .subir { display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; }
  .subir input { font-size: 0.85rem; }
  .ayuda { color: #8a9ba5; font-size: 0.76rem; }

  .form { display: flex; flex-direction: column; gap: 0.9rem; }
  .field { display: flex; flex-direction: column; gap: 0.35rem; }
  .field span { font-size: 0.82rem; font-weight: 600; color: #3a5060; }
  .field span em { color: #c0392b; font-style: normal; margin-left: 0.15rem; }
  .field small { font-weight: 400; color: #8a9ba5; }
  .field input[type='text'], .field select, .field textarea { border: 1.5px solid #d4e2ea; border-radius: 10px; padding: 0.6rem 0.85rem; font-size: 0.93rem; color: #09263a; outline: none; background: #f8fbfd; font-family: inherit; }
  .field input:focus, .field select:focus, .field textarea:focus { border-color: #0d6ea8; box-shadow: 0 0 0 3px rgba(13,110,168,0.1); background: white; }
  .field textarea { resize: vertical; min-height: 200px; }

  .confirm-txt { margin: 0; color: #4f6575; font-size: 0.93rem; line-height: 1.6; }
  .dlg-actions { display: flex; justify-content: flex-end; gap: 0.75rem; padding-top: 0.75rem; border-top: 1px solid #edf2f5; }
  .btn-cancel { padding: 0.6rem 1.1rem; border-radius: 10px; border: 1.5px solid #c8dce8; background: white; color: #3a5060; font-size: 0.88rem; font-weight: 600; cursor: pointer; }
  .btn-save   { display: flex; align-items: center; gap: 0.5rem; padding: 0.6rem 1.25rem; border-radius: 10px; border: none; background: #0d6ea8; color: white; font-size: 0.88rem; font-weight: 700; cursor: pointer; }
  .btn-save:hover:not(:disabled) { background: #0a5a8a; }
  .btn-edit { padding: 0.45rem 0.9rem; border-radius: 8px; border: none; background: #eef6fb; color: #0d6ea8; font-size: 0.82rem; font-weight: 600; cursor: pointer; }
  .btn-del  { margin-right: auto; padding: 0.6rem 1rem; border-radius: 10px; border: none; background: #fdf0ef; color: #c0392b; font-size: 0.85rem; font-weight: 600; cursor: pointer; }
  .btn-danger { display: flex; align-items: center; gap: 0.5rem; padding: 0.6rem 1.25rem; border-radius: 10px; border: none; background: #e74c3c; color: white; font-size: 0.88rem; font-weight: 700; cursor: pointer; }
  .btn-cancel:disabled, .btn-save:disabled, .btn-danger:disabled, .btn-edit:disabled { opacity: 0.65; cursor: not-allowed; }

  .spin { width: 14px; height: 14px; border: 2px solid rgba(255,255,255,0.35); border-top-color: white; border-radius: 50%; animation: spin 0.7s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  @media (max-width: 900px) { .cards, .skeletons { grid-template-columns: 1fr; } }
  @media (max-width: 700px) { .admin-shell { flex-direction: column; } .main-content { padding: 1rem; } }
</style>
