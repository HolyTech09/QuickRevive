import { useCallback, useEffect, useState } from "react";
import { api, type Arranque, type Disco, type Resultado } from "../api";
import Galeria from "./Galeria";
import {
  Grupo, Icono, Segmentado, SelectorCarpeta, TiraAvance, tamLegible, useAjuste, useTrabajo,
} from "../componentes";

type Origen = { disco: Disco } | { imagen: string };

export default function Recuperar({ arranque, visible, ocupada }:
  { arranque: Arranque; visible: boolean; ocupada: (b: boolean) => void }) {
  const g = arranque.ajustes;
  const [filtro, setFiltro] = useAjuste<"todo" | "fotos" | "videos">("recuperar/filtro", "todo", g);
  const [salida, setSalida] = useAjuste("recuperar/salida", "", g);
  const [discos, setDiscos] = useState<Disco[] | null>(null);
  const [origen, setOrigen] = useState<Origen | null>(null);
  const [libre, setLibre] = useState<number | null>(null);
  const [halladas, setHalladas] = useState<Resultado[]>([]);
  const [error, setError] = useState<string | null>(null);
  const { trabajo, activo, empezar, cancelar } = useTrabajo((e) => {
    if (e.tipo === "resultado") setHalladas((h) => [...h, e.resultado]);
  });
  useEffect(() => ocupada(activo), [activo, ocupada]);

  const buscarDiscos = useCallback(async () => {
    setDiscos(null);
    const d = await (await api()).discos();
    setDiscos(d);
    setOrigen((o) => (o && "imagen" in o ? o : d.find((x) => x.removible) ? { disco: d.find((x) => x.removible)! } : null));
  }, []);
  useEffect(() => { if (visible && discos === null) buscarDiscos(); }, [visible]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (salida) api().then((a) => a.espacio_libre(salida)).then(setLibre); }, [salida]);

  const tamOrigen = origen && "disco" in origen ? origen.disco.tam : 0;
  const necesita = tamOrigen * 2;   // la copia de la tarjeta + lo recuperado (en el peor caso)
  const falta = !!(origen && "disco" in origen && libre != null && libre < necesita);
  const listo = !!origen && !!salida && !falta && !activo;

  const lanzar = async () => {
    setHalladas([]);
    const o = origen && "disco" in origen ? origen.disco : { imagen: (origen as { imagen: string }).imagen };
    const e = await empezar("recuperar", { origen: o, salida, filtro });
    if (e) setError(e);
  };
  const fotos = halladas.filter((h) => h.clase === "foto").length;
  const videos = halladas.filter((h) => h.clase === "video").length;

  return (
    <div className="seccion">
      <header className="barra">
        <h1>Recuperar tarjeta</h1>
        <span className="ruta">{halladas.length ? `${fotos} foto${fotos === 1 ? "" : "s"} · ${videos} video${videos === 1 ? "" : "s"} encontrados`
          : "Rescata fotos y videos aunque la tarjeta aparezca dañada o con nombres ilegibles"}</span>
      </header>
      <div className="trabajo-area">
        {halladas.length ? (
          <Galeria piezas={halladas} />
        ) : (
          <div className={activo ? "vacio buscando" : "vacio"}><div>
            <div className="marco-soltar"><Icono n="tarjeta" t={28} /></div>
            <h3>{activo ? "Buscando…" : "Conecta la tarjeta de la cámara"}</h3>
            <p>{activo ? "Las fotos y videos aparecerán aquí en cuanto se guarden."
              : "Primero se copia la tarjeta entera (solo leyendo) y luego se buscan las fotos y videos en la copia, aunque el índice esté dañado."}</p>
          </div></div>
        )}
      </div>
      <aside className="inspector">
        <div className="cuerpo">
          <Grupo titulo="De dónde">
            <div className="origen" role="radiogroup" aria-label="De dónde">
              {discos === null && <span className="aviso"><span className="giro" />Buscando tarjetas…</span>}
              {discos?.map((d) => (
                <button key={d.numero} role="radio" className="origen-item" aria-checked={!!origen && "disco" in origen && origen.disco.numero === d.numero}
                  onClick={() => setOrigen({ disco: d })}>
                  <Icono n={d.removible ? "tarjeta" : "disco"} />
                  <span>{d.nombre}<small>{d.tam_legible} · {d.removible ? "extraíble" : "disco fijo"}</small></span>
                </button>
              ))}
              {discos?.length === 0 && <span className="aviso"><Icono n="info" t={14} />No se ve ninguna tarjeta. Conéctala y pulsa «Volver a buscar».</span>}
              <button role="radio" className="origen-item" aria-checked={!!origen && "imagen" in origen}
                onClick={async () => { const r = await (await api()).elegir_archivos("imagen_disco", false); if (r[0]) setOrigen({ imagen: r[0] }); }}>
                <Icono n="archivo" />
                <span>{origen && "imagen" in origen ? origen.imagen.split(/[\\/]/).pop() : "Una copia guardada (.img)"}
                  <small>{origen && "imagen" in origen ? "copia de una tarjeta" : "por si ya copiaste la tarjeta antes"}</small></span>
              </button>
            </div>
            <button className="boton chico" style={{ justifySelf: "start" }} onClick={buscarDiscos} disabled={activo}>
              <Icono n="actualizar" t={14} /> Volver a buscar</button>
          </Grupo>
          <Grupo titulo="Qué buscar">
            <Segmentado etiqueta="Qué buscar" valor={filtro} cambiar={setFiltro}
              opciones={[["todo", "Todo"], ["fotos", "Fotos"], ["videos", "Videos"]]} />
          </Grupo>
          <Grupo titulo="Guardar en" nota={libre != null && salida ? (
            <span className="mono">libre {tamLegible(libre)}{necesita ? ` · se necesitan ${tamLegible(necesita)}` : ""}</span>) : undefined}>
            <SelectorCarpeta ruta={salida} cambiar={setSalida} vacio="Carpeta para lo recuperado" />
            {falta && <div className="aviso mal"><Icono n="aviso" t={14} />No cabe: libera espacio o elige otro disco.</div>}
          </Grupo>
        </div>
        <div className="pie">
          <div className="aviso"><Icono n="escudo" t={14} />La tarjeta solo se lee: nunca se modifica ni se borra.</div>
          <button className="boton principal" disabled={!listo} onClick={lanzar}>Empezar recuperación</button>
        </div>
      </aside>
      <footer className="franja">
        <TiraAvance t={trabajo} cancelar={cancelar} reposo={error || "Elige la tarjeta y la carpeta, y pulsa «Empezar recuperación»."}
          abrirCarpeta={salida ? async () => { (await api()).abrir(salida); } : undefined} />
      </footer>
    </div>
  );
}
