import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, escuchar, type Estado, type Evento } from "./api";

// ------------------------------------------------------------------ iconos (trazo 1.6, 18 px)
const trazos: Record<string, ReactNode> = {
  tarjeta: <><path d="M6 3h9l3 3v15H6z" /><path d="M9 3v4M12 3v4M15 4v3" /></>,
  reparar: <><path d="M14.5 6.5a4 4 0 0 0-5.3 5.3L4 17l3 3 5.2-5.2a4 4 0 0 0 5.3-5.3l-2.5 2.5-2.5-.5-.5-2.5z" /></>,
  convertir: <><path d="M4 8h13l-3-3M20 16H7l3 3" /></>,
  mejorar: <><path d="M4 18 14 8" /><path d="M14 8l2-2 2 2-2 2z" /><path d="M7 4v3M5.5 5.5h3M18 14v3M16.5 15.5h3" /></>,
  escudo: <><path d="M12 3 5 6v6c0 4.5 3 7.5 7 9 4-1.5 7-4.5 7-9V6z" /><path d="m9 12 2 2 4-4" /></>,
  carpeta: <><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></>,
  mas: <><path d="M12 5v14M5 12h14" /></>,
  x: <><path d="M6 6l12 12M18 6 6 18" /></>,
  video: <><rect x="3" y="6" width="13" height="12" rx="1.5" /><path d="m16 10 5-3v10l-5-3" /></>,
  foto: <><rect x="3" y="5" width="18" height="14" rx="1.5" /><circle cx="9" cy="10" r="1.6" /><path d="m21 16-5-5-8 8" /></>,
  disco: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M7 16h.01M11 16h6" /></>,
  archivo: <><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4" /></>,
  ajustar: <><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" /></>,
  cien: <><path d="M5 9h2v6M10 9h3v6h-3zM16 9h3v6h-3z" /></>,
  abrir: <><path d="M14 4h6v6M20 4l-9 9" /><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" /></>,
  aviso: <><path d="M12 4 2.5 20h19z" /><path d="M12 10v4M12 17h.01" /></>,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></>,
  atras: <><path d="m15 5-7 7 7 7" /></>,
  adelante: <><path d="m9 5 7 7-7 7" /></>,
  lupa: <><circle cx="10.5" cy="10.5" r="6" /><path d="m15 15 5 5" /></>,
  actualizar: <><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 5v6h-6" /></>,
};
export function Icono({ n, t = 18 }: { n: keyof typeof trazos | string; t?: number }) {
  return (
    <svg width={t} height={t} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.6}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{trazos[n]}</svg>
  );
}

// ------------------------------------------------------------------ controles
export function Grupo({ titulo, children, nota }: { titulo: string; children: ReactNode; nota?: ReactNode }) {
  return (
    <section className="grupo">
      <h2>{titulo}</h2>
      {children}
      {nota && <div className="nota">{nota}</div>}
    </section>
  );
}

export function Segmentado<T extends string>({ valor, opciones, cambiar, etiqueta }:
  { valor: T; opciones: [T, string][]; cambiar: (v: T) => void; etiqueta: string }) {
  return (
    <div className="seg" role="group" aria-label={etiqueta}>
      {opciones.map(([v, texto]) => (
        <button key={v} aria-pressed={v === valor} onClick={() => cambiar(v)}>{texto}</button>
      ))}
    </div>
  );
}

export interface Opcion<T> { valor: T; titulo: string; detalle?: string; dato?: string; desactivada?: string }
export function Opciones<T extends string>({ valor, opciones, cambiar, etiqueta }:
  { valor: T; opciones: Opcion<T>[]; cambiar: (v: T) => void; etiqueta: string }) {
  return (
    <div className="opciones" role="radiogroup" aria-label={etiqueta}>
      {opciones.map((o) => (
        <button key={o.valor} role="radio" className="opcion" aria-checked={o.valor === valor}
          disabled={!!o.desactivada} title={o.desactivada || undefined} onClick={() => cambiar(o.valor)}>
          <span className="bola" />
          <span><b>{o.titulo}</b>{o.detalle && <small>{o.detalle}</small>}</span>
          {o.dato && <span className="dato">{o.dato}</span>}
        </button>
      ))}
    </div>
  );
}

export function Interruptor({ activo, cambiar, titulo, detalle }:
  { activo: boolean; cambiar: (v: boolean) => void; titulo: string; detalle?: string }) {
  return (
    <button className="interruptor" role="switch" aria-checked={activo} onClick={() => cambiar(!activo)}>
      <span>{titulo}{detalle && <small>{detalle}</small>}</span>
      <span className="sw" />
    </button>
  );
}

export function SelectorCarpeta({ ruta, cambiar, vacio = "Elige una carpeta" }:
  { ruta: string; cambiar: (r: string) => void; vacio?: string }) {
  const elegir = async () => {
    const r = await (await api()).elegir_carpeta(ruta);
    if (r) cambiar(r);
  };
  return (
    <div className="carpeta">
      {ruta ? <span title={ruta}>{ruta}</span> : <span className="vacia">{vacio}</span>}
      <button onClick={elegir} aria-label="Elegir carpeta"><Icono n="carpeta" t={16} /></button>
    </div>
  );
}

export function EstadoArchivo({ estado, enCurso }: { estado?: Estado; enCurso?: boolean }) {
  if (enCurso) return <span className="estado curso">En curso</span>;
  if (!estado) return <span className="estado">En espera</span>;
  const texto = { OK: "Completo", PARCIAL: "Parcial", FALLO: "No se pudo" }[estado];
  return <span className={`estado ${estado}`}>{texto}</span>;
}

export function Dialogo({ titulo, texto, cerrar, acciones }:
  { titulo: string; texto: string; cerrar: () => void; acciones?: ReactNode }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && cerrar();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [cerrar]);
  return (
    <div className="dialogo-fondo" onClick={cerrar}>
      <div className="dialogo" role="dialog" aria-modal="true" aria-label={titulo} onClick={(e) => e.stopPropagation()}>
        <h3>{titulo}</h3>
        <p>{texto}</p>
        <div className="botones">{acciones}<button className="boton" onClick={cerrar} autoFocus>Cerrar</button></div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ utilidades
export function duracion(seg?: number | null): string {
  if (seg == null || !isFinite(seg)) return "—";
  const s = Math.max(0, Math.round(seg));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}
export function tiempoLlano(seg: number): string {
  if (seg < 90) return `${Math.max(1, Math.round(seg))} s`;
  const min = Math.round(seg / 60);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60), m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}
export function tamLegible(n: number): string {
  if (n < 1024) return `${n} B`;
  const u = ["KB", "MB", "GB", "TB"];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i < 2 ? v.toFixed(i < 1 ? 1 : 0) : v.toFixed(2)} ${u[i]}`;
}

/** Recordar un ajuste en el archivo de ajustes de la app (Python). */
export function useAjuste<T>(clave: string, inicial: T, guardados: Record<string, unknown>): [T, (v: T) => void] {
  const [v, setV] = useState<T>((guardados[clave] as T) ?? inicial);
  const poner = (x: T) => { setV(x); api().then((a) => a.guardar_ajuste(clave, x)); };
  return [v, poner];
}

// ------------------------------------------------------------------ trabajo en curso
export interface Trabajo {
  id: string; fraccion: number; texto: string; segundos: number;
  final?: { tipo: "fin" | "cancelado" | "fallo"; resumen: string; notas: string[]; mensaje?: string; detalle?: string };
}
/** Sigue los eventos de un trabajo: progreso y final. `alEvento` recibe todos (resultados incluidos). */
export function useTrabajo(alEvento?: (e: Evento) => void) {
  const [t, setT] = useState<Trabajo | null>(null);
  const id = useRef<string | null>(null);
  const cb = useRef(alEvento);
  cb.current = alEvento;
  useEffect(() => escuchar((e) => {
    if (!id.current || e.trabajo !== id.current) return;
    cb.current?.(e);
    if (e.tipo === "progreso") setT((x) => x && { ...x, fraccion: e.fraccion, texto: e.texto, segundos: e.segundos });
    if (e.tipo === "fin" || e.tipo === "cancelado" || e.tipo === "fallo") {
      setT((x) => x && { ...x, fraccion: e.tipo === "fin" ? 1 : x.fraccion,
        final: { tipo: e.tipo, resumen: e.resumen, notas: e.notas,
          mensaje: e.tipo === "fallo" ? e.mensaje : undefined, detalle: e.tipo === "fallo" ? e.detalle : undefined } });
      id.current = null;
    }
  }), []);
  const empezar = async (clase: string, datos: Record<string, unknown>) => {
    const r = await (await api()).empezar(clase, datos);
    if (!r.ok || !r.trabajo) return r.mensaje || "No se pudo empezar.";
    id.current = r.trabajo;
    setT({ id: r.trabajo, fraccion: 0, texto: "Empezando…", segundos: 0 });
    return null;
  };
  const cancelar = async () => { if (t && !t.final) await (await api()).cancelar(t.id); };
  const activo = !!t && !t.final;
  return { trabajo: t, activo, empezar, cancelar, limpiar: () => setT(null) };
}

/** Lo que falta, a partir de lo que va hecho (solo cuando hay base suficiente). */
export function restante(t: Trabajo): string {
  if (t.final || t.segundos < 8 || t.fraccion < 0.03) return "";
  const falta = t.segundos / t.fraccion - t.segundos;
  return `faltan unos ${tiempoLlano(falta)}`;
}

export function TiraAvance({ t, cancelar, abrirCarpeta, reposo }:
  { t: Trabajo | null; cancelar: () => void; abrirCarpeta?: () => void; reposo: ReactNode }) {
  if (!t) return <div className="avance"><span className="texto tenue">{reposo}</span><span /></div>;
  const pct = Math.round(t.fraccion * 100);
  const f = t.final;
  return (
    <div className={`avance${f?.tipo === "fin" ? " terminado" : ""}`}>
      <span className="texto">
        {!f ? t.texto : f.tipo === "fin" ? (f.resumen || "Listo.") : f.tipo === "cancelado"
          ? `Cancelado.${f.resumen ? " " + f.resumen + "." : ""}` : f.mensaje}
      </span>
      <span className="cifras">
        {!f && <>{pct} % · {duracion(t.segundos)}{restante(t) && ` · ${restante(t)}`}
          <button className="boton chico peligro" style={{ marginLeft: 12 }} onClick={cancelar}>Cancelar</button></>}
        {f && abrirCarpeta && <button className="boton chico" onClick={abrirCarpeta}>Abrir carpeta</button>}
      </span>
      <div className="barra-larga"><b style={{ width: `${f?.tipo === "fin" ? 100 : pct}%` }} /></div>
      {f && f.notas.length > 0 && <div className="notas">{f.notas.map((n, i) => <span key={i}>{n}</span>)}</div>}
    </div>
  );
}

/** Zona que acepta archivos soltados desde el Explorador (la ruta completa llega desde Python). */
export function useSoltar(activa: boolean, alSoltar: (rutas: string[]) => void) {
  const [encima, setEncima] = useState(false);
  const cb = useRef(alSoltar);
  cb.current = alSoltar;
  useEffect(() => {
    if (!activa) return;
    let cuenta = 0;
    const entra = (e: DragEvent) => { if (e.dataTransfer?.types.includes("Files")) { cuenta++; setEncima(true); e.preventDefault(); } };
    const sobre = (e: DragEvent) => e.preventDefault();
    const sale = () => { cuenta = Math.max(0, cuenta - 1); if (!cuenta) setEncima(false); };
    const suelta = (e: DragEvent) => { e.preventDefault(); cuenta = 0; setEncima(false); };
    const quitar = escuchar((e) => { if (e.tipo === "soltar") cb.current(e.rutas); });
    window.addEventListener("dragenter", entra);
    window.addEventListener("dragover", sobre);
    window.addEventListener("dragleave", sale);
    window.addEventListener("drop", suelta);
    return () => {
      quitar();
      window.removeEventListener("dragenter", entra);
      window.removeEventListener("dragover", sobre);
      window.removeEventListener("dragleave", sale);
      window.removeEventListener("drop", suelta);
    };
  }, [activa]);
  return encima;
}
