import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Arranque, type InfoVideo, type OpcionesMejora, type Resultado, type Vista } from "../api";
import {
  Dialogo, EstadoArchivo, Grupo, Icono, Interruptor, Opciones, Segmentado, SelectorCarpeta,
  duracion, restante, tiempoLlano, useAjuste, useSoltar, useTrabajo,
} from "../componentes";

interface Clip {
  ruta: string; nombre: string; tam_legible: string; clase: "foto" | "video";
  info?: InfoVideo | null; mini?: string | null; resultado?: Resultado;
  /** solo este pedazo, en segundos (sin tramo = el video entero) */
  tramo?: [number, number] | null;
}
const largo = (c: Clip) => (c.tramo ? c.tramo[1] - c.tramo[0] : c.info?.duracion ?? 0);
// Segundos que tarda una foto de unos 640×480 (con la tarjeta gráfica)
const POR_FOTO: Record<OpcionesMejora["metodo"], number> = { clasico: 1, ia: 4, ia_video: 4 };
const contar = (n: number, una: string, varias: string) => `${n} ${n === 1 ? una : varias}`;

// Veces la duración del video que tarda cada método con una GTX 1650 (medido con video de 640×480 a 4K)
const RITMO: Record<OpcionesMejora["metodo"], number> = { clasico: 0.9, ia: 9, ia_video: 100 };
const CALCULO_VISTA: Record<OpcionesMejora["metodo"], string> = {
  clasico: "Aplicando los filtros…", ia: "La IA está agrandando este cuadro…",
  ia_video: "La IA de video está mirando los cuadros vecinos (unos 20 s)…",
};

export default function Mejorar({ arranque, visible, ocupada }:
  { arranque: Arranque; visible: boolean; ocupada: (b: boolean) => void }) {
  const g = arranque.ajustes;
  const [resolucion, setResolucion] = useAjuste<OpcionesMejora["resolucion"]>("mejorar/resolucion", "4K", g);
  const [metodo, setMetodo] = useAjuste<OpcionesMejora["metodo"]>("mejorar/metodo", "clasico", g);
  const [limpiarImagen, setLimpiarImagen] = useAjuste("mejorar/limpiar_imagen", true, g);
  const [limpiarSonido, setLimpiarSonido] = useAjuste("mejorar/limpiar_sonido", true, g);
  const [salida, setSalida] = useAjuste("mejorar/salida", "", g);
  const [clips, setClips] = useState<Clip[]>([]);
  const [actual, setActual] = useState(0);
  const [segundo, setSegundo] = useState<number | null>(null);
  const [vista, setVista] = useState<Vista | null>(null);
  const [calculando, setCalculando] = useState(false);
  const [aviso, setAviso] = useState<string | null>(null);
  const hechos = useRef(0);

  const opciones: OpcionesMejora = useMemo(() => ({
    resolucion, metodo: (metodo === "ia" && arranque.ia) || (metodo === "ia_video" && arranque.ia_video) ? "clasico" : metodo,
    limpiar_imagen: limpiarImagen, limpiar_sonido: limpiarSonido,
  }), [resolucion, metodo, limpiarImagen, limpiarSonido, arranque]);

  const { trabajo, activo, empezar, cancelar, limpiar } = useTrabajo((e) => {
    if (e.tipo === "resultado") {
      const i = hechos.current++;
      setClips((cs) => cs.map((c, k) => (k === i ? { ...c, resultado: e.resultado } : c)));
    }
  });
  useEffect(() => ocupada(activo), [activo, ocupada]);

  const agregar = useCallback(async (rutas: string[]) => {
    const a = await api();
    const nuevos = (await a.expandir(rutas)).filter((x) => x.clase === "video" || x.clase === "foto");
    if (!nuevos.length) { setAviso("Esos archivos no parecen fotos ni videos."); return; }
    setClips((cs) => {
      const ya = new Set(cs.map((c) => c.ruta));
      return [...cs, ...nuevos.filter((n) => !ya.has(n.ruta)).map((n) => ({ ruta: n.ruta, nombre: n.nombre, tam_legible: n.tam_legible, clase: n.clase as Clip["clase"] }))];
    });
    for (const n of nuevos) {
      const [info, mini] = await Promise.all([n.clase === "video" ? a.info_video(n.ruta) : null, a.miniatura(n.ruta, 1, 336)]);
      setClips((cs) => cs.map((c) => (c.ruta === n.ruta ? { ...c, info, mini } : c)));
    }
  }, []);
  const encima = useSoltar(!arranque.administrador && visible && !activo, agregar);
  // archivos que llegan desde otra sección (la galería de Recuperar)
  useEffect(() => {
    const recibir = (e: Event) => agregar((e as CustomEvent<string[]>).detail);
    window.addEventListener("recuperador:mejorar", recibir);
    return () => window.removeEventListener("recuperador:mejorar", recibir);
  }, [agregar]);

  const clip = clips[actual] as Clip | undefined;
  // vista previa: se recalcula al cambiar de video, de momento o de opciones (la última petición manda)
  const turno = useRef(0);
  useEffect(() => {
    if (!clip || !visible) return;
    const yo = ++turno.current;
    setCalculando(true);
    const t = setTimeout(async () => {
      const v = await (await api()).vista_previa(clip.ruta, opciones, segundo);
      if (yo !== turno.current) return;
      setCalculando(false);
      if (v.ok) setVista(v);
      else { setVista(null); setAviso(v.mensaje || "No se pudo preparar la vista previa."); }
    }, 350);
    return () => clearTimeout(t);
  }, [clip?.ruta, opciones, segundo, visible]); // eslint-disable-line react-hooks/exhaustive-deps

  const totalSeg = clips.reduce((s, c) => s + largo(c), 0);
  const nFotos = clips.filter((c) => c.clase === "foto").length, nVideos = clips.length - nFotos;
  // solo fotos: no hay sonido ni cuadros vecinos, así que esas opciones sobran
  const soloFotos = clips.length > 0 && nVideos === 0;
  // la foto (o el video) ya llega al tamaño final: no se agranda, y sin agrandar la IA no actúa
  const sinAgrandar = !!vista?.ancho_original && !!vista.ancho &&
    vista.ancho_original >= vista.ancho && (vista.alto_original ?? 0) >= (vista.alto ?? 0);
  const estimado = totalSeg * RITMO[opciones.metodo] + nFotos * POR_FOTO[opciones.metodo];
  const queMejorar = [nVideos ? contar(nVideos, "video", "videos") : "", nFotos ? contar(nFotos, "foto", "fotos") : ""].filter(Boolean).join(" y ");
  const quitar = (i: number) => {
    setClips((cs) => cs.filter((_, k) => k !== i));
    setActual((a) => (a >= i && a > 0 ? a - 1 : a));
    setVista(null);
  };

  const lanzar = async () => {
    if (!salida) { setAviso("Elige primero la carpeta donde guardar los videos mejorados."); return; }
    hechos.current = 0;
    setClips((cs) => cs.map((c) => ({ ...c, resultado: undefined })));
    const tramos = Object.fromEntries(clips.filter((c) => c.tramo).map((c) => [c.ruta, c.tramo]));
    const error = await empezar("mejorar", { rutas: clips.map((c) => c.ruta), salida, opciones, tramos });
    if (error) setAviso(error);
  };

  // avance de cada video a partir del avance total (se procesan en orden)
  const n = Math.max(1, clips.length);
  const avanceDe = (i: number) => {
    if (!trabajo) return 0;
    const f = trabajo.final?.tipo === "fin" ? 1 : trabajo.fraccion;
    return Math.min(1, Math.max(0, f * n - i));
  };
  const enCurso = (i: number) => activo && Math.floor((trabajo?.fraccion ?? 0) * n) === i;

  const metodos = [
    { valor: "clasico" as const, titulo: "Clásico", detalle: "Quita ruido y agranda con filtros. No inventa detalle.", dato: "×0.9" },
    { valor: "ia" as const, titulo: "IA", detalle: "Reconstruye bordes y textura cuadro a cuadro.", dato: "×9", desactivada: arranque.ia },
    { valor: "ia_video" as const, titulo: "IA de video", detalle: "Junta cuadros vecinos: recupera caras y letras. La piel puede verse pintada.",
      dato: "×100", desactivada: arranque.ia_video || (soloFotos ? "Solo para videos: una foto no tiene cuadros vecinos." : "") },
  ];

  return (
    <div className="seccion">
      <header className="barra">
        <h1>Mejorar</h1>
        {clip ? <span className="ruta tecnica" title={clip.ruta}>{clip.nombre}{clip.info &&
          ` · ${clip.info.ancho}×${clip.info.alto} · ${(clip.info.codec ?? "").toUpperCase()} · ${duracion(clip.info.duracion)}${clip.info.sonido ? ` · sonido ${Math.round(clip.info.frecuencia / 1000)} kHz` : " · sin sonido"}`}</span>
          : <span className="ruta">Agranda videos y fotos viejos hasta 4K, limpia la imagen y restaura el sonido</span>}
        <span className="esp" />
        {vista?.ancho && <span className="ruta tecnica">salida {vista.ancho}×{vista.alto}</span>}
      </header>

      <div className={`trabajo-area${encima ? " soltando" : ""}`}>
        {clip ? (
          <Visor vista={vista} calculando={calculando} textoCalculo={clip.clase === "foto" ? "Mejorando la foto…" : CALCULO_VISTA[opciones.metodo]}
            metodo={opciones.metodo} sinAgrandar={sinAgrandar} info={clip.info} segundo={segundo} setSegundo={setSegundo}
            tramo={clip.tramo ?? null} bloqueado={activo} esFoto={clip.clase === "foto"}
            setTramo={(tr) => setClips((cs) => cs.map((c, k) => (k === actual ? { ...c, tramo: tr } : c)))} />
        ) : (
          <div className="vacio"><div>
            <div className="marco-soltar"><Icono n="video" t={28} /></div>
            <h3>{arranque.administrador ? "Agrega tus videos y fotos viejos" : "Arrastra aquí tus videos y fotos viejos"}</h3>
            <p>Verás un antes y después ya mejorado, para elegir el método antes de esperar.</p>
            <button className="boton" onClick={async () => agregar(await (await api()).elegir_archivos("todo"))}>
              <Icono n="mas" t={16} /> Agregar videos o fotos…</button>
          </div></div>
        )}
      </div>

      <aside className="inspector">
        <div className="cuerpo">
          <Grupo titulo="Tamaño final">
            <Segmentado etiqueta="Tamaño final" valor={resolucion} cambiar={setResolucion}
              opciones={[["igual", "Igual"], ["1080p", "1080p"], ["4K", "4K"]]} />
          </Grupo>
          <Grupo titulo="Cómo agrandar" nota={sinAgrandar && vista
            ? <span className="nota-aviso"><Icono n="info" t={14} /><span>{clip?.clase === "foto" ? "Esta foto" : "Este video"} ya
              mide {vista.ancho_original}×{vista.alto_original}: {resolucion === "igual" ? "con «Igual»" : `a ${resolucion}`} no se agranda.
              La IA solo actúa al agrandar; aquí solo se quita ruido, por eso el cambio es leve.</span></span>
            : soloFotos ? `Cada foto tarda unos segundos${arranque.tarjeta_grafica ? ", usando tu tarjeta gráfica" : " (sin tarjeta gráfica compatible: irá más lento)"}.`
            : `×N = veces la duración del video que tarda${arranque.tarjeta_grafica ? ", usando tu tarjeta gráfica" : " (sin tarjeta gráfica compatible: irá más lento)"}.`}>
            <Opciones etiqueta="Cómo agrandar" valor={soloFotos && opciones.metodo === "ia_video" ? "ia" : opciones.metodo}
              cambiar={setMetodo} opciones={soloFotos
                ? metodos.map((m) => ({ ...m, dato: m.valor === "ia_video" ? undefined : `~${POR_FOTO[m.valor]} s` })) : metodos} />
          </Grupo>
          <Grupo titulo="Limpiar">
            <Interruptor titulo="Imagen" detalle="Grano, ruido y rayas de entrelazado" activo={limpiarImagen} cambiar={setLimpiarImagen} />
            {!soloFotos && <Interruptor titulo="Sonido" detalle={clip?.info?.sonido && clip.info.frecuencia <= 16000 ? "Siseo, chasquidos y zumbido; volumen parejo; le devuelve agudos (sonido apagado)" : "Siseo, chasquidos y zumbido; volumen parejo"} activo={limpiarSonido} cambiar={setLimpiarSonido} />}
          </Grupo>
          <Grupo titulo="Guardar en">
            <SelectorCarpeta ruta={salida} cambiar={setSalida} vacio="Carpeta para los mejorados" />
          </Grupo>
        </div>
        <div className="pie">
          {activo && trabajo ? (
            <>
              <div className="aviso"><span className="giro" />{trabajo.texto}</div>
              <div className="barrita" style={{ height: 4 }}><b style={{ width: `${Math.round(trabajo.fraccion * 100)}%` }} /></div>
              <div className="aviso mono">{Math.round(trabajo.fraccion * 100)} % · {duracion(trabajo.segundos)}{restante(trabajo) && ` · ${restante(trabajo)}`}</div>
              <button className="boton peligro" onClick={cancelar}>Cancelar</button>
            </>
          ) : (
            <>
              {trabajo?.final && (
                <div className={`aviso${trabajo.final.tipo === "fallo" ? " mal" : ""}`}>
                  <Icono n={trabajo.final.tipo === "fin" ? "escudo" : "aviso"} t={14} />
                  <span>{trabajo.final.tipo === "fin" ? trabajo.final.resumen || "Listo."
                    : trabajo.final.tipo === "cancelado" ? "Cancelado. Lo que no terminó no se guardó." : trabajo.final.mensaje}</span>
                </div>
              )}
              <button className="boton principal" disabled={!clips.length} onClick={lanzar}>
                {clips.length ? `Mejorar ${queMejorar}${estimado ? ` · ~${tiempoLlano(estimado)}` : ""}` : "Mejorar"}
              </button>
              {trabajo?.final && salida && <button className="boton" onClick={async () => { (await api()).abrir(salida); limpiar(); }}>
                <Icono n="abrir" t={15} /> Abrir carpeta</button>}
            </>
          )}
        </div>
      </aside>

      <footer className="franja">
        <div className="cola">
          {clips.map((c, i) => (
            <div key={c.ruta} className="clip" aria-current={i === actual} role="button" tabIndex={0}
              onClick={() => { setActual(i); setSegundo(null); }} onKeyDown={(e) => e.key === "Enter" && setActual(i)}>
              <div className="im" style={{ backgroundImage: c.mini ? `url(${c.mini})` : undefined }}>
                {c.clase === "foto" && <span className="dur">foto</span>}
                {c.info?.duracion != null && <span className={`dur${c.tramo ? " con-tramo" : ""}`}
                  title={c.tramo ? `Solo de ${duracion(c.tramo[0])} a ${duracion(c.tramo[1])}` : undefined}>
                  {c.tramo ? `✂ ${duracion(largo(c))}` : duracion(c.info.duracion)}</span>}
                {!activo && <button className="quitar" aria-label={`Quitar ${c.nombre}`} onClick={(e) => { e.stopPropagation(); quitar(i); }}><Icono n="x" t={13} /></button>}
              </div>
              <span className="nombre" title={c.ruta}>{c.nombre}</span>
              <div className="barrita"><b style={{ width: `${Math.round(avanceDe(i) * 100)}%` }} /></div>
              <span className="sub">
                {c.resultado ? <EstadoArchivo estado={c.resultado.estado} /> : enCurso(i)
                  ? <EstadoArchivo enCurso /> : <span>{c.tam_legible}</span>}
                {c.resultado?.salida && <button className="boton solo-icono" title="Ver el resultado"
                  onClick={async (e) => { e.stopPropagation(); (await api()).abrir(c.resultado!.salida!); }}><Icono n="abrir" t={13} /></button>}
              </span>
            </div>
          ))}
          {!activo && <button className="agregar-clip" onClick={async () => agregar(await (await api()).elegir_archivos("todo"))}>
            <Icono n="mas" /><span>Agregar</span></button>}
        </div>
      </footer>
      {aviso && <Dialogo titulo="Atención" texto={aviso} cerrar={() => setAviso(null)} />}
    </div>
  );
}

// ------------------------------------------------------------------ visor antes / después
function Visor({ vista, calculando, textoCalculo, metodo, sinAgrandar, info, segundo, setSegundo, tramo, setTramo, bloqueado, esFoto }: {
  vista: Vista | null; calculando: boolean; textoCalculo: string; metodo: OpcionesMejora["metodo"]; sinAgrandar: boolean;
  info?: InfoVideo | null; segundo: number | null; setSegundo: (s: number) => void;
  tramo: [number, number] | null; setTramo: (t: [number, number] | null) => void; bloqueado: boolean; esFoto: boolean;
}) {
  const caja = useRef<HTMLDivElement>(null);
  const [tam, setTam] = useState({ w: 0, h: 0 });
  const [corte, setCorte] = useState(0.5);
  const [cien, setCien] = useState(false);
  const [desp, setDesp] = useState({ x: 0, y: 0 });
  const [cursor, setCursor] = useState<number | null>(null);
  // Mantener pulsado (botón o barra espaciadora): se ve la imagen original entera y al soltar
  // vuelve la mejorada. El parpadeo entre las dos delata cambios que la cortina no deja ver.
  const [original, setOriginal] = useState(false);
  useEffect(() => {
    if (!vista?.antes) return;
    // la barra espaciadora sigue pulsando botones y escribiendo donde haya foco
    const escribiendo = (e: KeyboardEvent) => e.target instanceof HTMLElement &&
      (/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(e.target.tagName) || !!e.target.getAttribute("role"));
    const baja = (e: KeyboardEvent) => { if (e.code === "Space" && !escribiendo(e)) { e.preventDefault(); setOriginal(true); } };
    const sube = (e: KeyboardEvent) => { if (e.code === "Space") setOriginal(false); };
    const fuera = () => setOriginal(false);
    window.addEventListener("keydown", baja);
    window.addEventListener("keyup", sube);
    window.addEventListener("blur", fuera);
    return () => { window.removeEventListener("keydown", baja); window.removeEventListener("keyup", sube); window.removeEventListener("blur", fuera); };
  }, [vista?.antes]);
  // Lupa doble: al pasar el ratón, el mismo punto al 100 % en el original y en el mejorado.
  // Ajustada a la ventana, una foto grande se ve varias veces más chica y el detalle no se nota.
  const [lupa, setLupa] = useState(true);
  const [raton, setRaton] = useState<{ x: number; y: number } | null>(null);
  useEffect(() => {
    const el = caja.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setTam({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const iw = vista?.ancho ?? 1, ih = vista?.alto ?? 1;
  const escala = cien ? 1 / (window.devicePixelRatio || 1) : Math.min(tam.w / iw, tam.h / ih) || 0;
  const w = iw * escala, h = ih * escala;
  const limitar = (d: { x: number; y: number }) => ({
    x: w <= tam.w ? (tam.w - w) / 2 : Math.min(0, Math.max(tam.w - w, d.x)),
    y: h <= tam.h ? (tam.h - h) / 2 : Math.min(0, Math.max(tam.h - h, d.y)),
  });
  const pos = cien ? limitar(desp) : { x: (tam.w - w) / 2, y: (tam.h - h) / 2 };
  const xCorte = pos.x + w * corte;

  const alPulsar = (e: React.PointerEvent) => {
    const r = caja.current!.getBoundingClientRect();
    const x0 = e.clientX - r.left;
    const moverCorte = !cien || Math.abs(x0 - xCorte) < 14;
    const inicio = { x: e.clientX, y: e.clientY, d: pos };
    (e.target as Element).setPointerCapture(e.pointerId);
    const mover = (ev: PointerEvent) => {
      if (moverCorte) setCorte(Math.min(1, Math.max(0, (ev.clientX - r.left - pos.x) / w)));
      else setDesp(limitar({ x: inicio.d.x + ev.clientX - inicio.x, y: inicio.d.y + ev.clientY - inicio.y }));
    };
    const soltar = () => { window.removeEventListener("pointermove", mover); window.removeEventListener("pointerup", soltar); };
    window.addEventListener("pointermove", mover);
    window.addEventListener("pointerup", soltar);
    mover(e.nativeEvent);
  };
  const cambiarCien = () => {
    if (!cien) {   // al pasar a 100 %, centrar en el corte
      const e100 = 1 / (window.devicePixelRatio || 1);
      setDesp({ x: tam.w / 2 - iw * e100 * corte, y: tam.h / 2 - ih * e100 / 2 });
    }
    setCien(!cien);
  };
  const dur = info?.duracion ?? vista?.duracion ?? 0;
  const s = cursor ?? segundo ?? vista?.segundo ?? 0;
  const nombre = sinAgrandar ? "SOLO LIMPIEZA" : esFoto ? { clasico: "CLÁSICO", ia: "IA", ia_video: "IA" }[metodo]
    : { clasico: "CLÁSICO", ia: "IA", ia_video: "IA DE VIDEO" }[metodo];
  // la lupa: punto de la imagen bajo el ratón (en píxeles de la imagen final)
  const LADO = 170;
  const e100 = 1 / (window.devicePixelRatio || 1);
  const verLupa = lupa && !cien && !original && !!vista?.antes && !!raton && escala > 0 && escala < e100 * 0.9;
  const px = raton ? (raton.x - pos.x) / escala : 0, py = raton ? (raton.y - pos.y) / escala : 0;
  const fondo = (src: string) => ({
    backgroundImage: `url(${src})`, backgroundSize: `${iw * e100}px ${ih * e100}px`,
    backgroundPosition: `${LADO / 2 - px * e100}px ${LADO / 2 - py * e100}px`,
  });
  const lupaX = raton ? Math.min(tam.w - 2 * LADO - 22, raton.x + 24) : 0;
  const lupaY = raton ? Math.min(tam.h - LADO - 36, Math.max(8, raton.y - LADO / 2)) : 0;
  // tramo: marcar inicio y fin en el momento que se está viendo
  const fijar = (a: number, b: number) => {
    if (b - a < 0.5) return;
    setTramo(a <= 0.05 && b >= dur - 0.05 ? null : [Math.max(0, a), Math.min(dur, b)]);
  };
  const marcarInicio = () => fijar(s, tramo && tramo[1] > s ? tramo[1] : dur);
  const marcarFin = () => fijar(tramo && tramo[0] < s ? tramo[0] : 0, s);

  return (
    <div className="visor">
      <div ref={caja} className={`lienzo${cien ? " al-cien mover" : ""}`} onPointerDown={vista ? alPulsar : undefined}
        onDoubleClick={cambiarCien}
        onPointerMove={(e) => { const r = caja.current!.getBoundingClientRect(); setRaton({ x: e.clientX - r.left, y: e.clientY - r.top }); }}
        onPointerLeave={() => setRaton(null)}>
        {vista?.antes && (
          <div className="imagenes" style={{ width: w, height: h, transform: `translate(${pos.x}px, ${pos.y}px)` }}>
            <img src={vista.antes} alt="Original" />
            <img src={vista.despues} alt="Mejorado" style={{ clipPath: `inset(0 0 0 ${original ? 100 : corte * 100}%)` }} />
          </div>
        )}
        {vista?.antes && !original && <div className="corte" style={{ left: xCorte }} />}
        {vista?.antes && (original ? <span className="rotulo centro">ORIGINAL · suelta para ver {nombre.toLowerCase()}</span>
          : <><span className="rotulo izq">ORIGINAL</span><span className="rotulo der">{nombre}</span></>)}
        {verLupa && px >= 0 && py >= 0 && px <= iw && py <= ih && (
          <div className="lupa" style={{ left: lupaX, top: lupaY }} aria-hidden="true">
            <div><span style={{ ...fondo(vista!.antes!), width: LADO, height: LADO }} /><small>Original</small></div>
            <div><span style={{ ...fondo(vista!.despues!), width: LADO, height: LADO }} /><small>{nombre.charAt(0) + nombre.slice(1).toLowerCase()} · 100 %</small></div>
          </div>
        )}
        {calculando && <div className="calculando"><div><span className="giro" />{textoCalculo}</div></div>}
      </div>
      <div className="controles-visor">
        {esFoto ? <span className="tc esp-flex">foto · {vista ? `${vista.ancho}×${vista.alto} al terminar` : ""}</span> : <>
        <span className="tc">{duracion(s)} / {duracion(dur)}</span>
        <div className="linea-tiempo">
          <input type="range" min={0} max={Math.max(0.1, dur)} step={0.05} value={s} aria-label="Momento del video"
            onChange={(e) => setCursor(Number(e.target.value))}
            onPointerUp={() => { if (cursor != null) { setSegundo(cursor); setCursor(null); } }}
            onKeyUp={(e) => {
              if (cursor != null) { setSegundo(cursor); setCursor(null); }
              if (!bloqueado && (e.key === "i" || e.key === "I")) marcarInicio();
              if (!bloqueado && (e.key === "o" || e.key === "O")) marcarFin();
            }} />
          {tramo && dur > 0 && <div className="tramo-marca" style={{ left: `${(tramo[0] / dur) * 100}%`, width: `${((tramo[1] - tramo[0]) / dur) * 100}%` }} />}
        </div>
        <div className="tramo-botones" role="group" aria-label="Mejorar solo un tramo">
          <button className="boton chico" disabled={bloqueado || !dur} onClick={marcarInicio} title="Empezar aquí (tecla I)">Inicio</button>
          <button className="boton chico" disabled={bloqueado || !dur} onClick={marcarFin} title="Terminar aquí (tecla O)">Fin</button>
          {tramo && <button className="boton chico" disabled={bloqueado} onClick={() => setTramo(null)} title="Mejorar el video entero">Todo</button>}
        </div>
        <span className="tc" title={tramo ? "Solo se mejora este tramo" : "Se mejora el video entero"}>
          {tramo ? `✂ ${duracion(tramo[0])}–${duracion(tramo[1])}` : "video entero"}</span>
        </>}
        <button className={`boton chico mantener${original ? " activo" : ""}`} disabled={!vista?.antes}
          title="Mantén pulsado (o la barra espaciadora) para ver la imagen original entera"
          onPointerDown={(e) => { (e.target as Element).setPointerCapture(e.pointerId); setOriginal(true); }}
          onPointerUp={() => setOriginal(false)} onPointerCancel={() => setOriginal(false)}>
          Mantén para comparar <kbd>espacio</kbd></button>
        <button className="boton solo-icono" aria-pressed={lupa} disabled={cien}
          title={lupa ? "Quitar la lupa" : "Lupa: el punto bajo el ratón al 100 %, original y mejorado"}
          onClick={() => setLupa(!lupa)}><Icono n="lupa" /></button>
        <button className="boton solo-icono" title={cien ? "Ajustar a la ventana" : "Ver al 100 % (doble clic en la imagen)"}
          aria-pressed={cien} onClick={cambiarCien}><Icono n={cien ? "ajustar" : "cien"} /></button>
        {vista?.tardo != null && <span className="tc">vista en {vista.tardo.toFixed(1)} s</span>}
      </div>
    </div>
  );
}
