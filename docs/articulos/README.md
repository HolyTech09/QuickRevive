# QuickRevive: serie técnica

Cada parte de QuickRevive se documenta como un artículo científico corto: qué problema
resuelve, cómo lo formalizamos, qué algoritmo usamos y por qué, cómo lo medimos y **qué salió
mal**. La idea es que alguien pueda reproducir cada resultado con el código y las pruebas del
repositorio, y aprender también de los caminos que no funcionaron.

| # | Artículo | Tema |
|---|---|---|
| 0 | [Estado del arte](_investigacion_estado_del_arte.md) | 27 proyectos parecidos: qué hacen, qué tomar, licencias y riesgos |
| 1 | [Recuperación de tarjetas](01_recuperacion_de_tarjetas.md) | Copia sector a sector, FAT dañada y búsqueda por firmas |
| 2 | [Reparación de JPEG](02_reparacion_de_jpeg.md) | Fotos truncadas o sin cabecera: deducir tablas y rescatar lo legible |
| 3 | [MP4/MOV sin «moov» y sin referencia](03_mp4_sin_moov_sin_referencia.md) | Deducir los ajustes de H.264 y el formato del sonido de los propios datos |
| 4 | [Mejora de video y foto](04_mejora_de_video_y_foto.md) | Clásico, Real-ESRGAN y RealBasicVSR: calidad, tiempo y textura |
| 5 | [Agudos para sonido de 8 kHz](05_extension_de_banda_de_audio.md) | Réplica de banda por cuadros frente a excitador armónico |
| 6 | [Ingeniería de la aplicación](06_ingenieria_de_la_aplicacion.md) | Interfaz web local, trabajos, empaquetado, antivirus y lecciones |
| 7 | [Agenda de investigación con optimización](07_agenda_optimizacion_gurobi.md) | Problemas como programación entera (Gurobi); hechos E1 (reensamblado de JPEG) y E3 (segmentación del `mdat`) |
| 8 | [Reensamblado sin marcas que aten los trozos](08_reensamblado_sin_marcas.md) | Trozos que empiezan sin marcador, fotos sin RST (método secuencial) y verificación de empalmes |

## Formato de cada artículo

1. **Resumen** (≤ 200 palabras) y palabras clave.
2. **Introducción**: el problema en términos de usuario y en términos formales; contribuciones.
3. **Trabajo relacionado**: con qué herramientas se compara (ver el artículo 0).
4. **Método**: modelo del dato (formato, estructuras), formalización, algoritmo (pseudocódigo
   cuando ayuda), complejidad y decisiones de diseño.
5. **Implementación**: archivos y funciones del repositorio donde vive cada pieza.
6. **Evaluación**: preguntas, montaje, resultados con números medidos y cómo reproducirlos
   (`python -m pytest tests/...` o el guion indicado).
7. **Discusión**: fallos, lecciones, *red flags*, *green flags*, caminos descartados y variantes.
8. **Amenazas a la validez y limitaciones**.
9. **Trabajo futuro**.
10. **Referencias**.

Reglas: solo se afirma lo que se puede comprobar en el código, en una prueba o en una medición
descrita; lo que no se midió se dice. Ningún dato ni imagen personal: todos los ejemplos son
sintéticos (generados con ffmpeg o en las pruebas).
