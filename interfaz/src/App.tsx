import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, type Arranque } from "./api";
import { Icono } from "./componentes";
import Convertir from "./secciones/Convertir";
import Mejorar from "./secciones/Mejorar";
import Recuperar from "./secciones/Recuperar";
import Reparar from "./secciones/Reparar";

const SECCIONES = [
  { id: "recuperar", nombre: "Recuperar tarjeta", icono: "tarjeta", Comp: Recuperar },
  { id: "reparar", nombre: "Reparar archivos", icono: "reparar", Comp: Reparar },
  { id: "convertir", nombre: "Convertir", icono: "convertir", Comp: Convertir },
  { id: "mejorar", nombre: "Mejorar", icono: "mejorar", Comp: Mejorar },
] as const;
type Id = (typeof SECCIONES)[number]["id"];

export default function App() {
  const [arranque, setArranque] = useState<Arranque | null>(null);
  const [actual, setActual] = useState<Id>(() => {
    const h = location.hash.slice(1);
    return (SECCIONES.some((s) => s.id === h) ? h : "recuperar") as Id;
  });
  const [ocupadas, setOcupadas] = useState<Record<string, boolean>>({});
  useEffect(() => { api().then((a) => a.arranque()).then(setArranque); }, []);
  useEffect(() => { history.replaceState(null, "", `#${actual}`); }, [actual]);
  useEffect(() => {
    const ir = () => { const h = location.hash.slice(1); if (SECCIONES.some((s) => s.id === h)) setActual(h as Id); };
    window.addEventListener("hashchange", ir);
    return () => window.removeEventListener("hashchange", ir);
  }, []);
  const marcar = useCallback((id: string) => (b: boolean) => setOcupadas((o) => (o[id] === b ? o : { ...o, [id]: b })), []);
  const [marcadores] = useState(() => Object.fromEntries(SECCIONES.map((s) => [s.id, marcar(s.id)])));

  // la ficha coral del riel se desliza hasta el botón de la sección elegida (vertical u
  // horizontal según el ancho de la ventana)
  const ficha = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const colocar = () => {
      const f = ficha.current;
      const b = f?.parentElement?.querySelector<HTMLElement>(`[data-seccion="${actual}"]`);
      if (!f || !b) return;
      f.style.transform = `translate(${b.offsetLeft - f.offsetLeft}px, ${b.offsetTop - f.offsetTop}px)`;
    };
    colocar();
    window.addEventListener("resize", colocar);
    return () => window.removeEventListener("resize", colocar);
  }, [actual]);

  return (
    <div className="app">
      <nav className="riel" aria-label="Secciones">
        <div className="marca" title="QuickRevive"><img src="./quickrevive.png" alt="QuickRevive" width={30} height={30} /></div>
        <span className="ficha" aria-hidden="true" ref={ficha} />
        {SECCIONES.map((s) => (
          <button key={s.id} data-seccion={s.id} aria-current={actual === s.id ? "page" : undefined} aria-label={s.nombre} title={s.nombre}
            onClick={() => setActual(s.id)}>
            <Icono n={s.icono} t={20} />
            {ocupadas[s.id] && <span className="punto" title="Trabajando" />}
          </button>
        ))}
        <span className="abajo" title="Tus originales solo se leen: nunca se modifican ni se borran."><Icono n="escudo" t={16} /></span>
      </nav>
      {arranque ? SECCIONES.map(({ id, Comp }) => (
        <div key={id} style={{ display: actual === id ? "contents" : "none" }}>
          <Comp arranque={arranque} visible={actual === id} ocupada={marcadores[id]} />
        </div>
      )) : <div className="vacio"><div><span className="giro" /></div></div>}
    </div>
  );
}
