import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Arranque } from "../api";
import { Dialogo, Grupo, Icono, SelectorCarpeta, TiraAvance, useAjuste, useSoltar, useTrabajo } from "../componentes";
import { TablaArchivos, type Fila } from "./ListaArchivos";
import { Desplegable } from "./Reparar";

export default function Convertir({ arranque, visible, ocupada }:
  { arranque: Arranque; visible: boolean; ocupada: (b: boolean) => void }) {
  const g = arranque.ajustes;
  const [salida, setSalida] = useAjuste("convertir/salida", "", g);
  const [formatoFoto, setFormatoFoto] = useAjuste("convertir/formato_foto", "JPG", g);
  const [formatoVideo, setFormatoVideo] = useAjuste("convertir/formato_video", "MP4", g);
  const [filas, setFilas] = useState<Fila[]>([]);
  const [aviso, setAviso] = useState<string | null>(null);
  const cola = useRef<{ rutas: string[]; formato: string }[]>([]);
  const resultadosPorRuta = useRef<string[]>([]);

  const { trabajo, activo, empezar, cancelar } = useTrabajo((e) => {
    if (e.tipo === "resultado") {
      const ruta = resultadosPorRuta.current.shift();
      setFilas((fs) => fs.map((f) => (f.ruta === ruta ? { ...f, resultado: e.resultado } : f)));
    }
    if (e.tipo === "fin") setTimeout(siguiente, 0);    // fotos primero, después videos
  });
  const [encadenando, setEncadenando] = useState(false);
  useEffect(() => ocupada(activo || encadenando), [activo, encadenando, ocupada]);

  const siguiente = async () => {
    const paso = cola.current.shift();
    if (!paso) { setEncadenando(false); return; }
    resultadosPorRuta.current.push(...paso.rutas);
    const e = await empezar("convertir", { rutas: paso.rutas, salida, formato: paso.formato });
    if (e) { setAviso(e); setEncadenando(false); }
  };

  const agregar = useCallback(async (rutas: string[]) => {
    const nuevos = (await (await api()).expandir(rutas)).filter((x) => x.clase !== "otro");
    setFilas((fs) => {
      const ya = new Set(fs.map((f) => f.ruta));
      return [...fs, ...nuevos.filter((n) => !ya.has(n.ruta))];
    });
  }, []);
  const encima = useSoltar(!arranque.administrador && visible && !activo, agregar);

  const fotos = filas.filter((f) => f.clase === "foto");
  const videos = filas.filter((f) => f.clase === "video");
  const lanzar = () => {
    if (!salida) { setAviso("Elige primero la carpeta donde guardar los archivos convertidos."); return; }
    setFilas((fs) => fs.map((f) => ({ ...f, resultado: undefined })));
    resultadosPorRuta.current = [];
    cola.current = [
      ...(fotos.length ? [{ rutas: fotos.map((f) => f.ruta), formato: formatoFoto }] : []),
      ...(videos.length ? [{ rutas: videos.map((f) => f.ruta), formato: formatoVideo }] : []),
    ];
    setEncadenando(true);
    siguiente();
  };
  const hechos = filas.filter((f) => f.resultado).length;

  return (
    <div className="seccion">
      <header className="barra">
        <h1>Convertir</h1>
        <span className="ruta">{filas.length ? `${fotos.length} fotos · ${videos.length} videos` : "Pasa fotos y videos a formatos que abre cualquier equipo"}</span>
      </header>
      <div className={`trabajo-area${encima ? " soltando" : ""}`}>
        {filas.length ? (
          <TablaArchivos filas={filas} enCurso={activo ? filas.findIndex((f) => f.ruta === resultadosPorRuta.current[0]) : undefined}
            quitar={activo ? undefined : (r) => setFilas((fs) => fs.filter((f) => f.ruta !== r))} />
        ) : (
          <div className="vacio"><div>
            <div className="marco-soltar"><Icono n="convertir" t={28} /></div>
            <h3>{arranque.administrador ? "Agrega fotos o videos" : "Arrastra aquí fotos o videos"}</h3>
            <p>Por ejemplo, fotos HEIC del iPhone a JPG, o videos AVI viejos a MP4. Se decide si es foto o video por el contenido, no por el nombre.</p>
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
          <Grupo titulo="Convertir a">
            <span className="etiqueta-campo">Fotos</span>
            <Desplegable valor={formatoFoto} cambiar={setFormatoFoto} opciones={arranque.formatos_imagen} igual={null} />
            <span className="etiqueta-campo">Videos</span>
            <Desplegable valor={formatoVideo} cambiar={setFormatoVideo} opciones={arranque.formatos_video} igual={null} />
          </Grupo>
          <Grupo titulo="Guardar en">
            <SelectorCarpeta ruta={salida} cambiar={setSalida} vacio="Carpeta para los convertidos" />
          </Grupo>
        </div>
        <div className="pie">
          <div className="aviso"><Icono n="escudo" t={14} />Los originales solo se leen. Nada se sobrescribe.</div>
          <button className="boton principal" disabled={!filas.length || activo || encadenando} onClick={lanzar}>
            {filas.length ? `Convertir ${filas.length} archivo${filas.length > 1 ? "s" : ""}` : "Convertir"}</button>
        </div>
      </aside>
      <footer className="franja">
        <TiraAvance t={trabajo} cancelar={() => { cola.current = []; cancelar(); }}
          reposo={filas.length ? `${hechos} de ${filas.length} convertidos.` : "Agrega archivos, elige el formato y pulsa «Convertir»."}
          abrirCarpeta={salida ? async () => { (await api()).abrir(salida); } : undefined} />
      </footer>
      {aviso && <Dialogo titulo="Atención" texto={aviso} cerrar={() => setAviso(null)} />}
    </div>
  );
}
