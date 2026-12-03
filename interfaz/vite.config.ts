import { rmSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const SALIDA = resolve(__dirname, "../recuperador/web/estatico");

// La compilación va directo a la carpeta que sirve la ventana de Python.
// public/muestra solo alimenta al simulado de `npm run dev`: no va en la app.
export default defineConfig({
  plugins: [react(), { name: "sin-muestras", apply: "build", closeBundle() { rmSync(resolve(SALIDA, "muestra"), { recursive: true, force: true }); } }],
  base: "./",
  build: { outDir: SALIDA, emptyOutDir: true, assetsInlineLimit: 0 },
  server: { port: 5173, strictPort: true },
});
