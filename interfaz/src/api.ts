// Comunicación con Python (pywebview). Si la página se abre en un navegador normal
// (npm run dev), se usa una versión simulada para poder ver y probar el diseño.

export type Estado = "OK" | "PARCIAL" | "FALLO";
export type Clase = "foto" | "video" | "otro";

export interface Resultado {
  origen: string; salida: string | null; tipo: string; clase: Clase; tipo_llano: string;
  estado: Estado; detalle: string; tam: number; tam_legible: string; miniatura: string | null;
}
export interface Archivo { ruta: string; nombre: string; tam: number; tam_legible: string; clase: Clase }
export interface Disco {
  numero: number; nombre: string; tam: number; tam_legible: string; letras: string[];
  removible: boolean; sistema: boolean;
}
export interface InfoVideo {
  ancho: number; alto: number; fps: number | null; duracion: number | null; codec: string | null;
  sonido: string | null; frecuencia: number; entrelazado: boolean;
}
export interface OpcionesMejora {
  resolucion: "igual" | "1080p" | "4K"; metodo: "clasico" | "ia" | "ia_video";
  limpiar_imagen: boolean; limpiar_sonido: boolean;
}
export interface Vista {
  ok: boolean; mensaje?: string; antes?: string; despues?: string; ancho?: number; alto?: number;
  segundo?: number; duracion?: number; tardo?: number;
  /** tamaño del original (con píxeles cuadrados): si ya llega al tamaño final, no se agranda */
  ancho_original?: number; alto_original?: number;
}
export interface Arranque {
  ia: string; ia_video: string; tarjeta_grafica: boolean;
  formatos_imagen: string[]; formatos_video: string[]; ajustes: Record<string, unknown>;
  /** abierto como administrador: Windows no deja soltar archivos del Explorador */
  administrador: boolean;
}
export interface Diagnostico {
  ruta: string; tipo_real: string; sano: boolean; problemas: string[]; reparable: boolean; sugerencia: string;
}

export type Evento =
  | { trabajo: string; tipo: "progreso"; fraccion: number; texto: string; segundos: number }
  | { trabajo: string; tipo: "resultado"; resultado: Resultado }
  | { trabajo: string; tipo: "elemento"; dato: unknown }
  | { trabajo: string; tipo: "fin"; resumen: string; notas: string[]; segundos: number; valor: unknown }
  | { trabajo: string; tipo: "cancelado"; resumen: string; notas: string[] }
  | { trabajo: string; tipo: "fallo"; mensaje: string; detalle: string; resumen: string; notas: string[] }
  | { trabajo: ""; tipo: "soltar"; rutas: string[] };

export interface Api {
  arranque(): Promise<Arranque>;
  guardar_ajuste(clave: string, valor: unknown): Promise<boolean>;
  elegir_carpeta(inicial?: string): Promise<string | null>;
  elegir_archivos(clase?: "video" | "foto" | "todo" | "imagen_disco", varios?: boolean): Promise<string[]>;
  expandir(rutas: string[]): Promise<Archivo[]>;
  espacio_libre(carpeta: string): Promise<number>;
  abrir(ruta: string): Promise<boolean>;
  mostrar_en_carpeta(ruta: string): Promise<boolean>;
  discos(): Promise<Disco[]>;
  info_video(ruta: string): Promise<InfoVideo | null>;
  miniatura(ruta: string, segundo?: number, ancho?: number): Promise<string | null>;
  vista_previa(ruta: string, opciones: OpcionesMejora, segundo?: number | null): Promise<Vista>;
  empezar(clase: string, datos: Record<string, unknown>): Promise<{ ok: boolean; trabajo?: string; mensaje?: string }>;
  cancelar(trabajo?: string): Promise<boolean>;
}

declare global {
  interface Window {
    pywebview?: { api: Api };
    __recuperador?: (e: Evento) => void;
  }
}

const oyentes = new Set<(e: Evento) => void>();
window.__recuperador = (e) => oyentes.forEach((f) => f(e));
export function escuchar(f: (e: Evento) => void): () => void {
  oyentes.add(f);
  return () => oyentes.delete(f);
}

let lista: Promise<Api> | null = null;
/** La API real cuando pywebview está listo; la simulada si la página no corre en la app. */
export function api(): Promise<Api> {
  if (!lista) {
    lista = new Promise((ok) => {
      if (window.pywebview?.api) return ok(window.pywebview.api);
      let resuelto = false;
      window.addEventListener("pywebviewready", () => { resuelto = true; ok(window.pywebview!.api); });
      setTimeout(() => { if (!resuelto) ok(simulada()); }, 600);
    });
  }
  return lista;
}

// ------------------------------------------------------------------ simulada
function simulada(): Api {
  const espera = (ms: number) => new Promise((r) => setTimeout(r, ms));
  const emitir = (e: Evento) => window.__recuperador?.(e);
  let n = 0;
  const vivos = new Set<string>();
  const ejemplos: Archivo[] = [
    { ruta: "E:\\DCIM\\100NIKON\\nikon_original.avi", nombre: "nikon_original.avi", tam: 8_600_000, tam_legible: "8.2 MB", clase: "video" },
    { ruta: "E:\\DCIM\\100NIKON\\DSCN4037.AVI", nombre: "DSCN4037.AVI", tam: 101_500_000, tam_legible: "96.8 MB", clase: "video" },
    { ruta: "E:\\DCIM\\100NIKON\\DSCN4040.JPG", nombre: "DSCN4040.JPG", tam: 2_600_000, tam_legible: "2.5 MB", clase: "foto" },
  ];
  return {
    async arranque() {
      return { ia: "", ia_video: "", tarjeta_grafica: true, formatos_imagen: ["JPG", "PNG", "TIFF", "WEBP", "BMP"],
        formatos_video: ["MP4", "MKV", "AVI", "MOV"], ajustes: {}, administrador: location.hash.includes("admin") };
    },
    async guardar_ajuste() { return true; },
    async elegir_carpeta() { return "D:\\Videos\\Mejorados"; },
    async elegir_archivos() { return ejemplos.map((e) => e.ruta); },
    async expandir(rutas) {
      return rutas.map((r) => ejemplos.find((e) => e.ruta === r) ??
        { ruta: r, nombre: r.split("\\").pop()!, tam: 3_400_000, tam_legible: "3.2 MB", clase: /\.(jpe?g|png|heic|nef)$/i.test(r) ? "foto" : "video" });
    },
    async espacio_libre() { return 482 * 1024 ** 3; },
    async abrir() { return true; },
    async mostrar_en_carpeta() { return true; },
    async discos() {
      await espera(300);
      return [{ numero: 2, nombre: "Tarjeta SD (E:)", tam: 3_904_000_000, tam_legible: "3.90 GB", letras: ["E:"], removible: true, sistema: false }];
    },
    async info_video(ruta) {
      return ruta.includes("4037")
        ? { ancho: 640, alto: 480, fps: 30, duracion: 72.3, codec: "mjpeg", sonido: "pcm_u8", frecuencia: 8000, entrelazado: false }
        : { ancho: 640, alto: 480, fps: 30, duracion: 9.07, codec: "mjpeg", sonido: "pcm_u8", frecuencia: 8000, entrelazado: false };
    },
    async miniatura() { return "muestra/mini.jpg"; },
    async vista_previa(ruta, op, segundo) {
      await espera(op.metodo === "ia_video" ? 1800 : op.metodo === "ia" ? 900 : 300);
      // una foto simulada de 4000×3000: ya llega a 4K, así que no se agranda
      if (!/\.(avi|mp4|mov|mkv)$/i.test(ruta))
        return { ok: true, antes: "muestra/antes.jpg", despues: "muestra/despues.jpg", ancho: 4000, alto: 3000,
          segundo: 0, duracion: 0, tardo: 3.8, ancho_original: 4000, alto_original: 3000 };
      const alto = op.resolucion === "4K" ? 2160 : op.resolucion === "1080p" ? 1080 : 480;
      return { ok: true, antes: "muestra/antes.jpg", despues: "muestra/despues.jpg", ancho: Math.round(alto * 4 / 3), alto,
        segundo: segundo ?? 3.6, duracion: 9.07, tardo: 1.2, ancho_original: 640, alto_original: 480 };
    },
    async empezar(clase, datos) {
      const id = `${clase}-${++n}`;
      vivos.add(id);
      if (clase === "revisar") {
        (async () => {
          for (const [i, r] of ((datos.rutas as string[]) ?? []).entries()) {
            await espera(250);
            const sano = i % 3 !== 1;
            emitir({ trabajo: id, tipo: "elemento", dato: [r, { ruta: r, tipo_real: /\.(jpe?g)$/i.test(r) ? "JPG" : "AVI", sano,
              problemas: sano ? [] : ["El archivo se corta antes de terminar."], reparable: !sano,
              sugerencia: sano ? "" : "Se puede reparar: se guarda lo que se alcanza a ver." }, null] });
          }
          emitir({ trabajo: id, tipo: "fin", resumen: "", notas: [], segundos: 1, valor: null });
          vivos.delete(id);
        })();
        return { ok: true, trabajo: id };
      }
      (async () => {
        const rutas = (datos.rutas as string[] | undefined) ?? ["cluster 1", "cluster 2", "cluster 3"];
        for (let i = 0; i <= 40 && vivos.has(id); i++) {
          await espera(120);
          emitir({ trabajo: id, tipo: "progreso", fraccion: i / 40, texto: `Trabajando en ${rutas[Math.min(rutas.length - 1, Math.floor(i / 40 * rutas.length))].split("\\").pop()}…`, segundos: i * 0.12 });
          if (i % Math.ceil(40 / rutas.length) === 0 && i > 0) {
            const k = Math.min(rutas.length - 1, Math.floor(i / 40 * rutas.length) - 1);
            emitir({ trabajo: id, tipo: "resultado", resultado: { origen: rutas[k], salida: "D:\\Salida\\x", tipo: "MP4", clase: "video",
              tipo_llano: "Video", estado: k === 1 ? "PARCIAL" : "OK", detalle: k === 1 ? "Faltan 2 s del final: la tarjeta estaba dañada ahí." : "Comprobado: se reproduce entero (0:09).",
              tam: 48_000_000, tam_legible: "45.8 MB", miniatura: null } });
          }
        }
        if (vivos.has(id)) emitir({ trabajo: id, tipo: "fin", resumen: "2 videos mejorados; 1 parcial", notas: [], segundos: 5, valor: null });
        else emitir({ trabajo: id, tipo: "cancelado", resumen: "", notas: [] });
        vivos.delete(id);
      })();
      return { ok: true, trabajo: id };
    },
    async cancelar(t) { if (t) vivos.delete(t); else vivos.clear(); return true; },
  };
}
