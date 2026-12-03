import { api, type Archivo, type Diagnostico, type Resultado } from "../api";
import { EstadoArchivo, Icono } from "../componentes";

export interface Fila extends Archivo { diag?: Diagnostico | null; error?: string; resultado?: Resultado; revisando?: boolean }

/** Tabla de archivos de Reparar y Convertir: nombre, qué es, estado, detalle y tamaño. */
export function TablaArchivos({ filas, quitar, mostrarDiagnostico, enCurso }:
  { filas: Fila[]; quitar?: (ruta: string) => void; mostrarDiagnostico?: boolean; enCurso?: number }) {
  return (
    <div className="tabla-env">
      <table className="archivos">
        <thead><tr>
          <th>Archivo</th><th>{mostrarDiagnostico ? "Qué tiene" : "Tipo"}</th><th>Estado</th><th>Detalle</th>
          <th className="der">Tamaño</th><th />
        </tr></thead>
        <tbody>
          {filas.map((f, i) => {
            const r = f.resultado;
            const detalle = r?.detalle ?? (f.error ? `No se pudo revisar: ${f.error}` : f.diag
              ? (f.diag.sano ? "Abre sin errores." : [...f.diag.problemas, f.diag.sugerencia].filter(Boolean).join(" ")) : "");
            return (
              <tr key={f.ruta}>
                <td><div className="nom">
                  <span className="mini" style={{ backgroundImage: r?.miniatura ? `url(${r.miniatura})` : undefined }}>
                    {!r?.miniatura && <Icono n={f.clase === "video" ? "video" : f.clase === "foto" ? "foto" : "archivo"} t={16} />}
                  </span>
                  <span title={f.ruta}>{f.nombre}</span>
                </div></td>
                <td className="tenue">{mostrarDiagnostico
                  ? (f.revisando ? <span className="estado curso">Revisando…</span> : f.diag
                    ? `${f.diag.tipo_real === "DESCONOCIDO" ? "No reconocido" : f.diag.tipo_real}${f.diag.sano ? " · sano" : " · dañado"}` : "—")
                  : f.clase === "foto" ? "Foto" : f.clase === "video" ? "Video" : "Otro"}</td>
                <td><EstadoArchivo estado={r?.estado} enCurso={enCurso === i} /></td>
                <td className="detalle">{detalle}</td>
                <td className="der mono tenue">{r?.tam_legible || f.tam_legible}</td>
                <td className="acciones">
                  {r?.salida && <button className="boton chico" onClick={async () => (await api()).abrir(r.salida!)}>Abrir</button>}
                  {!r && quitar && <button className="boton solo-icono" aria-label={`Quitar ${f.nombre}`} onClick={() => quitar(f.ruta)}><Icono n="x" t={14} /></button>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
