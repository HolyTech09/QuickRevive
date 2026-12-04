import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./estilos.css";
import "./cuarto-oscuro.css";

createRoot(document.getElementById("raiz")!).render(<StrictMode><App /></StrictMode>);
