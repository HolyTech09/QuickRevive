import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Resultado } from "../api";
import { EstadoArchivo, Icono } from "../componentes";

type Filtro = "todo" | "foto" | "video" | "danado";

/** Manda archivos a la sección Mejorar (la escucha Mejorar.tsx). */
export function mandarAMejorar(rutas: string[]) {
  window.dispatchEvent(new CustomEvent("recuperador:mejorar", { detail: rutas }));
  location.hash = "#mejorar";
}

const nombre = (h: Resultado) => (h.salida ? h.salida.split(/[\\/]/).pop()! : h.origen);

/** Galería de lo recuperado: filtros, miniaturas (también de videos) y vista grande con flechas. */
export default function Galeria({ piezas }: { piezas: Resultado[] }) {
  const [filtro, setFiltro] = useState<Filtro>("todo");
  const [abierta, setAbierta] = useState<number | null>(null);
  const cuenta = useMemo(() => ({
    todo: piezas.length,
    foto: piezas.filter((p) => p.clase === "foto").length,
    video: piezas.filter((p) => p.clase === "video").length,
    danado: piezas.filter((p) => p.estado !== "OK").length,
  }), [piezas]);
  const vistas = useMemo(() => piezas.filter((p) =>
    filtro === "todo" ? true : filtro === "danado" ? p.estado !== "OK" : p.clase === filtro), [piezas, filtro]);
  const actual = abierta != null ? vistas[abierta] : undefined;

  const filtros: [Filtro, string][] = [["todo", "Todo"], ["foto", "Fotos"], ["video", "Videos"], ["danado", "Incompletos"]];
  return (
    <div className="galeria-marco">
      <div className="galeria-filtros" role="tablist" aria-label="Mostrar">
        {filtros.map(([f, t]) => (
          <button key={f} role="tab" aria-selected={filtro === f} disabled={!cuenta[f] && f !== "todo"}
            onClick={() => { setFiltro(f); setAbierta(null); }}>{t} <span>{cuenta[f]}</span></button>
        ))}
        <span className="esp" />
        <span className="tenue">Doble clic para verla en grande</span>
      </div>
      <div className="galeria">
        {vistas.map((h, i) => <Pieza key={h.salida ?? h.origen + i} h={h} orden={i} abrir={() => setAbierta(i)} />)}
        {!vistas.length && <p className="tenue">Nada con este filtro.</p>}
      </div>
      {actual && <Grande h={actual} pos={abierta!} total={vistas.length} cerrar={() => setAbierta(null)}
        mover={(d) => setAbierta((a) => (a == null ? a : (a + d + vistas.length) % vistas.length))} />}
    </div>
  );
}

function Pieza({ h, orden, abrir }: { h: Resultado; orden: number; abrir: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [mini, setMini] = useState<string | null>(h.miniatura);
  useEffect(() => {
    // los videos no traen miniatura: se pide cuando la pieza entra a la vista
    if (mini || h.clase !== "video" || !h.salida || !ref.current) return;
    const ob = new IntersectionObserver(async ([e]) => {
      if (!e.isIntersecting) return;
      ob.disconnect();
      setMini(await (await api()).miniatura(h.salida!, 1, 264));
    });
    ob.observe(ref.current);
    return () => ob.disconnect();
  }, [h.salida, h.clase, mini]);
  return (
    <button ref={ref} className="pieza" title={`${nombre(h)}\n${h.detalle}`} onDoubleClick={abrir}
      onKeyDown={(e) => e.key === "Enter" && abrir()}>
      {/* «revelada»: la foto aparece como en el cuarto oscuro; las que llegan juntas (al
          cambiar de filtro) lo hacen escalonadas, sin pasar de medio segundo de espera */}
      <span className={mini ? "im revelada" : "im"} style={{ backgroundImage: mini ? `url(${mini})` : undefined,
        ["--retraso" as string]: `${Math.min(orden, 16) * 30}ms` }}>
        {!mini && <Icono n={h.clase === "video" ? "video" : h.clase === "foto" ? "foto" : "archivo"} t={26} />}
        {h.clase === "video" && mini && <span className="marca-video"><Icono n="video" t={12} /></span>}
        <EstadoArchivo estado={h.estado} />
      </span>
      <span className="n">{nombre(h)}</span>
    </button>
  );
}

function Grande({ h, pos, total, cerrar, mover }:
  { h: Resultado; pos: number; total: number; cerrar: () => void; mover: (d: number) => void }) {
  const [imagen, setImagen] = useState<string | null>(null);
  useEffect(() => {
    let vivo = true;
    setImagen(h.miniatura);
    if (h.salida && h.clase !== "otro")
      api().then((a) => a.miniatura(h.salida!, 1, 1400)).then((m) => { if (vivo && m) setImagen(m); });
    return () => { vivo = false; };
  }, [h]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      if (e.key === "Escape") cerrar();
      if (e.key === "ArrowRight") mover(1);
      if (e.key === "ArrowLeft") mover(-1);
    };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [cerrar, mover]);
  const mejorable = !!h.salida && (h.clase === "foto" || h.clase === "video");
  return (
    <div className="grande-fondo" onClick={cerrar}>
      <div className="grande" role="dialog" aria-modal="true" aria-label={nombre(h)} onClick={(e) => e.stopPropagation()}>
        <div className="grande-imagen">
          {imagen ? <img src={imagen} alt={nombre(h)} /> : <span className="giro" />}
          {total > 1 && <>
            <button className="flecha izq" aria-label="Anterior" onClick={() => mover(-1)}><Icono n="atras" t={18} /></button>
            <button className="flecha der" aria-label="Siguiente" onClick={() => mover(1)}><Icono n="adelante" t={18} /></button>
          </>}
        </div>
        <div className="grande-pie">
          <div className="grande-datos">
            <b className="mono">{nombre(h)}</b>
            <span className="tenue">{h.tipo_llano} · {h.tam_legible} · {pos + 1} de {total}</span>
            <span><EstadoArchivo estado={h.estado} /> {h.detalle}</span>
          </div>
          <div className="botones">
            {h.salida && <button className="boton" onClick={async () => (await api()).abrir(h.salida!)}>
              <Icono n="abrir" t={15} /> Abrir</button>}
            {h.salida && <button className="boton" onClick={async () => (await api()).mostrar_en_carpeta(h.salida!)}>
              Mostrar en la carpeta</button>}
            {mejorable && <button className="boton" onClick={() => { cerrar(); mandarAMejorar([h.salida!]); }}>
              <Icono n="mejorar" t={15} /> Mejorar…</button>}
            <button className="boton" onClick={cerrar}>Cerrar</button>
          </div>
        </div>
      </div>
    </div>
  );
}
