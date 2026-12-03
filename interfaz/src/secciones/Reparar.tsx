import { useCallback, useEffect, useRef, useState } from "react";
import { api, escuchar, type Arranque, type Diagnostico } from "../api";
import { Grupo, Icono, SelectorCarpeta, TiraAvance, useAjuste, useSoltar, useTrabajo, Dialogo } from "../componentes";
import { TablaArchivos, type Fila } from "./ListaArchivos";

export default function Reparar({ arranque, visible, ocupada }:
  { arranque: Arranque; visible: boolean; ocupada: (b: boolean) => void }) {
  const g = arranque.ajustes;
  const [salida, setSalida] = useAjuste("reparar/salida", "", g);
  const [formatoFoto, setFormatoFoto] = useAjuste("reparar/formato_foto", "", g);
  const [formatoVideo, setFormatoVideo] = useAjuste("reparar/formato_video", "", g);
  const [referencia, setReferencia] = useState("");
  const [filas, setFilas] = useState<Fila[]>([]);
  const [aviso, setAviso] = useState<string | null>(null);
  const [revisando, setRevisando] = useState(false);
  const revision = useRef<string | null>(null);
  const hechos = useRef(0);

  const { trabajo, activo, empezar, cancelar } = useTrabajo((e) => {
    if (e.tipo === "resultado") {
      const i = hechos.current++;
      setFilas((fs) => fs.map((f, k) => (k === i ? { ...f, resultado: e.resultado } : f)));
    }
  });
  useEffect(() => ocupada(activo), [activo, ocupada]);

  // la revisión (diagnóstico) es un trabajo ligero aparte: dice qué tiene cada archivo
  useEffect(() => escuchar((e) => {
    if (!revision.current || e.trabajo !== revision.current) return;
    if (e.tipo === "elemento") {
      const [ruta, diag, error] = e.dato as [string, Diagnostico | null, string | null];
      setFilas((fs) => fs.map((f) => (f.ruta === ruta ? { ...f, diag, error: error ?? undefined, revisando: false } : f)));
    }
    if (e.tipo === "fin" || e.tipo === "cancelado" || e.tipo === "fallo") {
      revision.current = null;
      setRevisando(false);
      setFilas((fs) => fs.map((f) => ({ ...f, revisando: false })));
    }
  }), []);

  const agregar = useCallback(async (rutas: string[]) => {
    const a = await api();
    const nuevos = await a.expandir(rutas);
    if (!nuevos.length) return;
    let añadidas: string[] = [];
    setFilas((fs) => {
      const ya = new Set(fs.map((f) => f.ruta));
      const nuevas = nuevos.filter((n) => !ya.has(n.ruta));
      añadidas = nuevas.map((n) => n.ruta);
      return [...fs.map((f) => ({ ...f, resultado: undefined })), ...nuevas.map((n) => ({ ...n, revisando: true }))];
    });
    hechos.current = 0;
    await new Promise((r) => setTimeout(r));
    if (!añadidas.length) return;
    if (revision.current) await a.cancelar(revision.current);
    const r = await a.empezar("revisar", { rutas: añadidas });
    if (r.ok && r.trabajo) { revision.current = r.trabajo; setRevisando(true); }
  }, []);
  const encima = useSoltar(!arranque.administrador && visible && !activo, agregar);

  const lanzar = async () => {
    if (!salida) { setAviso("Elige primero la carpeta donde guardar los archivos reparados."); return; }
    hechos.current = 0;
    setFilas((fs) => fs.map((f) => ({ ...f, resultado: undefined })));
    const entradas = filas.map((f) => ({ ruta: f.ruta, tipo: f.diag && f.diag.tipo_real !== "DESCONOCIDO" ? f.diag.tipo_real : "" }));
    const e = await empezar("reparar", { entradas, salida, formato_foto: formatoFoto || null, formato_video: formatoVideo || null,
      referencia: referencia || null });
    if (e) setAviso(e);
  };
  const dañados = filas.filter((f) => f.diag && !f.diag.sano).length;

  return (
    <div className="seccion">
      <header className="barra">
        <h1>Reparar archivos</h1>
        <span className="ruta">{filas.length ? `${filas.length} archivos · ${dañados} dañados${revisando ? " · revisando…" : ""}`
          : "Arregla fotos y videos que no abren o se cortan"}</span>
      </header>
      <div className={`trabajo-area${encima ? " soltando" : ""}`}>
        {filas.length ? (
          <TablaArchivos filas={filas} mostrarDiagnostico enCurso={activo ? hechos.current : undefined}
            quitar={activo ? undefined : (r) => setFilas((fs) => fs.filter((f) => f.ruta !== r))} />
        ) : (
          <div className="vacio"><div>
            <div className="marco-soltar"><Icono n="reparar" t={28} /></div>
            <h3>{arranque.administrador ? "Agrega las fotos y videos que no abren" : "Arrastra aquí las fotos y videos que no abren"}</h3>
            <p>Se revisa cada uno para decirte qué tiene antes de tocar nada. Los originales solo se leen.</p>
            <button className="boton" onClick={async () => agregar(await (await api()).elegir_archivos("todo"))}>
              <Icono n="mas" t={16} /> Agregar archivos…</button>
          </div></div>
        )}
      </div>
      <aside className="inspector">
        <div className="cuerpo">
          <Grupo titulo="Archivos">
            <button className="boton" onClick={async () => agregar(await (await api()).elegir_archivos("todo"))} disabled={activo}>
              <Icono n="mas" t={15} /> Agregar archivos…</button>
            {filas.length > 0 && !activo && <button className="boton chico" style={{ justifySelf: "start" }} onClick={() => setFilas([])}>Vaciar la lista</button>}
          </Grupo>
          <Grupo titulo="Guardar como">
            <span className="etiqueta-campo">Fotos</span>
            <Desplegable valor={formatoFoto} cambiar={setFormatoFoto} opciones={arranque.formatos_imagen} />
            <span className="etiqueta-campo">Videos</span>
            <Desplegable valor={formatoVideo} cambiar={setFormatoVideo} opciones={arranque.formatos_video} />
          </Grupo>
          <Grupo titulo="Archivo de referencia" nota="Opcional. Un archivo sano de la misma cámara ayuda a rehacer los videos a los que les falta el principio o el final.">
            <div className="archivo-ref">
              <div className="carpeta"><span className={referencia ? "" : "vacia"} title={referencia}>{referencia ? referencia.split(/[\\/]/).pop() : "Ninguno"}</span>
                <button aria-label="Elegir archivo de referencia" onClick={async () => { const r = await (await api()).elegir_archivos("todo", false); if (r[0]) setReferencia(r[0]); }}>
                  <Icono n="archivo" t={15} /></button></div>
              {referencia && <button className="boton solo-icono" aria-label="Quitar referencia" onClick={() => setReferencia("")}><Icono n="x" t={14} /></button>}
            </div>
          </Grupo>
          <Grupo titulo="Guardar en">
            <SelectorCarpeta ruta={salida} cambiar={setSalida} vacio="Carpeta para los reparados" />
          </Grupo>
        </div>
        <div className="pie">
          <div className="aviso"><Icono n="escudo" t={14} />Los originales solo se leen. Nada se sobrescribe.</div>
          <button className="boton principal" disabled={!filas.length || activo} onClick={lanzar}>
            {filas.length ? `Reparar ${filas.length} archivo${filas.length > 1 ? "s" : ""}` : "Reparar"}</button>
        </div>
      </aside>
      <footer className="franja">
        <TiraAvance t={trabajo} cancelar={cancelar} reposo="Agrega archivos, revisa lo que tienen y pulsa «Reparar»."
          abrirCarpeta={salida ? async () => { (await api()).abrir(salida); } : undefined} />
      </footer>
      {aviso && <Dialogo titulo="Atención" texto={aviso} cerrar={() => setAviso(null)} />}
    </div>
  );
}

export function Desplegable({ valor, cambiar, opciones, igual = "El mismo que el original" }:
  { valor: string; cambiar: (v: string) => void; opciones: string[]; igual?: string | null }) {
  return (
    <div className="desplegable">
      <select value={valor} onChange={(e) => cambiar(e.target.value)}>
        {igual !== null && <option value="">{igual}</option>}
        {opciones.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </div>
  );
}
