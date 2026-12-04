# Agudos para sonido de 8 kHz: réplica de banda espectral calibrada frente a excitador armónico

**Español** · [English](../en/05_audio_bandwidth_extension.md)

**Serie técnica QuickRevive, artículo 5**

## Resumen

Muchas cámaras y celulares viejos graban el sonido a 8–16 kHz de muestreo. Eso los deja sin nada por
encima de 4–8 kHz: las voces suenan «de teléfono» y las consonantes (s, f, t) se pierden.
Reponemos esa banda con una **réplica espectral** al estilo SBR (*Spectral Band Replication*):

1. La octava más alta que sí existe se copia hacia arriba, octava por octava, hasta 14 kHz.
2. Cada copia se atenúa con la pendiente que traía el espectro original, sin dejar que suba.
3. Encima se aplica una caída fija de −12 dB por octava.

Comparamos contra el excitador armónico de ffmpeg (`aexciter`). Medimos la correlación, cuadro a
cuadro, entre la energía en 4–8 kHz reconstruida y la del original de banda completa:

| Método | Correlación |
|---|---|
| Réplica | 0,89 |
| `aexciter` | −0,78 |

La correlación de `aexciter` es negativa: sus agudos se mueven al revés que la voz.

El método procesa por bloques de 10 s y no consume memoria aunque el video dure horas. Los agudos
se presentan siempre como **aproximados**: no son los originales.

**Palabras clave:** extensión de ancho de banda, SBR, STFT, restauración de audio, evaluación objetiva.

## 1. Introducción

### 1.1 El problema

Un canal muestreado a `f_s` solo conserva frecuencias por debajo de `f_s/2` (Nyquist). A 8 kHz
queda la banda telefónica, 0–4 kHz. Ahí viven las formantes de las vocales, pero no la fricción
de las consonantes. Si solo se remuestrea a 48 kHz, la banda alta sigue vacía.

### 1.2 Formalización

Dado `y_b(t)`, la versión de banda limitada (≤ `B` Hz) de una señal desconocida `y(t)`, se busca
`ŷ(t)` con dos condiciones:

1. **Consistencia:** `ŷ` filtrado a `B` debe ser igual a `y_b`. La banda que sí existe no se toca.
2. **Plausibilidad:** la energía de `ŷ` en `(B, 14 kHz]` debe seguir la del original en el tiempo,
   subiendo en las consonantes y bajando en los silencios, sin añadir siseo constante.

El problema está mal planteado: muchos `y` comparten el mismo `y_b`. Cualquier solución es una
**estimación**, y así la presenta la aplicación.

### 1.3 Contribuciones

1. Una réplica de banda sencilla y sin aprendizaje, calibrada con dos números (tope de pendiente
   y caída por octava) que se eligieron midiendo con voz sintética y con un video real de una
   cámara vieja.
2. Una métrica que sí distingue métodos (la correlación de la envolvente de energía en 4–8 kHz) y
   la evidencia de por qué la habitual (LSD) no sirve en este caso.
3. Integración en el flujo de mejora de video: modos clásico e IA, por tramos, cancelable y con
   memoria acotada.

## 2. Trabajo relacionado

- **SBR de HE-AAC** (ISO/IEC 14496-3). El codificador envía datos de envolvente para que el
  decodificador reconstruya la banda alta. Aquí no hay esos datos: hay que estimar la envolvente.
- **Excitadores armónicos** (`aexciter` de ffmpeg). Una no linealidad crea armónicos de la banda
  media. Son baratos, pero los armónicos siguen a las vocales, no a las consonantes.
- **Redes neuronales de BWE.** AudioSR (difusión, pesado) y **AP-BWE** (GAN con predicción de
  amplitud y fase, licencia MIT, de tiempo real en CPU) reconstruyen mucho mejor, pero obligan a
  descargar pesos y llevar un modelo más en el instalador. Ver el
  [estado del arte](_investigacion_estado_del_arte.md).

## 3. Método

### 3.1 Cuándo se aplica

`agudos.hace_falta(f)` es verdadero si la frecuencia de muestreo del sonido es ≤ 16 kHz, es
decir, si falta todo lo que está por encima de 8 kHz o menos. Solo se aplica si el usuario dejó
activado «Limpiar el sonido». La interfaz avisa de los agudos en ese mismo interruptor.

### 3.2 Algoritmo

Se trabaja a 48 kHz, en `float32` y por canal:

```
Y ← STFT(y, n=1024, salto=256, ventana de Hann)
k_o ← bin(nyq_o)            // frontera real del original (p. ej. 4000 Hz)
k_1 ← bin(nyq_o / 2)        // una octava por debajo
E_alta ← energía media de |Y| en [k_1, k_o)
E_baja ← energía media de |Y| en [k_1/2, k_1)
pend ← min(1, sqrt(E_alta / E_baja))
para octava j = 1, 2, … mientras nyq_o·2^(j−1) < 14000:
     destino ← [k_o·2^(j−1), k_o·2^j) ∩ [0, bin(14000))
     origen  ← [k_1, k_o) estirado al ancho del destino
     g_j     ← pend^j · 10^(−12·j/20)
     Y[destino] ← g_j · Y[origen]     // magnitud y fase copiadas
ŷ ← ISTFT(Y);   ŷ[≤ nyq_o] ← y[≤ nyq_o]   // la banda original no se toca
```

Notas:

- **Fase.** Se copia la del origen, igual que en SBR. Con un salto de 256 las discontinuidades
  entre cuadros quedan por debajo del umbral audible para voz. No se midió con oyentes.
- **Tope `pend ≤ 1`.** Si la octava alta tiene más energía que la de abajo (ruido o siseo), la
  copia no puede amplificar.
- **Por bloques.** La señal se corta en bloques de 10 s con 2048 muestras de margen a cada lado.
  Cada bloque se procesa y se recorta el margen. La diferencia máxima frente a procesar todo
  junto fue de 3·10⁻⁵ (prueba `test_por_bloques_igual_que_entero`). La memoria queda acotada a
  ~10 s de audio, sin importar la duración del video.

### 3.3 Complejidad

`O(N log n)` por la STFT. El video real de 25 minutos usado en la calibración, con sonido de
8 kHz, tardó **77 s** en total. Ese tiempo incluye decodificar con ffmpeg, procesar y escribir el
WAV.

## 4. Implementación

| Pieza | Dónde |
|---|---|
| Algoritmo | `recuperador/core/agudos.py: extender` |
| Condición | `agudos.py: hace_falta` |
| ffmpeg → f32le a 48 kHz → bloques → WAV de 16 bits; cancelable | `agudos.py: preparar` |
| Modo clásico: `-i sonido.wav -map 0:v:0 -map 1:a:0` | `recuperador/core/mejorar.py` |
| Modo IA: `mejorar(..., sonido=)` con `-map 1:a:0 -shortest` | `recuperador/core/mejorar_ia.py` |
| Aviso en la interfaz | `interfaz/src/Mejorar.tsx` (interruptor Sonido) |

Si se mejora solo un tramo del video, el sonido se prepara con los mismos `-ss/-t`
(`args_tramo(op)`), así que imagen y sonido quedan alineados.

## 5. Evaluación

### 5.1 Preguntas

- P1. ¿Los agudos añadidos siguen a la voz (consonantes) o son ruido?
- P2. ¿Cuánto siseo se añade en el silencio y en la banda de 8–14 kHz?
- P3. ¿Se rompe algo de lo que ya existía (banda original, duración, tramos, IA)?

### 5.2 Métrica

Primero se probó la **LSD** (*log-spectral distance*) entre original y reconstrucción. Daba
valores casi iguales para la réplica, `aexciter` e incluso «no hacer nada». La banda alta pesa
poco frente a la baja, y la LSD castiga igual un agudo mal colocado que uno ausente. Por eso se
**descartó como criterio**.

La métrica elegida es la correlación de Pearson, sobre cuadros de 20 ms, entre la energía en
4–8 kHz del original de banda completa y la de la reconstrucción:

- Si es alta, la banda añadida sube y baja con las consonantes reales.
- Si es negativa, se mueve con las vocales, que es justo al revés.

### 5.3 Datos

- **Sintéticos** (`tests/test_agudos.py:_voz`): una señal tipo voz con vocales (armónicos de
  120 Hz) y ráfagas de fricción en 4–10 kHz que hacen de «consonantes». Se pasa a 8 kHz y se
  reconstruye.
- **Real:** un video de 25 minutos grabado por una cámara compacta vieja, con sonido a 8 kHz. No
  se publica (contenido personal); se usó solo para escuchar y medir niveles por banda.

### 5.4 Resultados

| Variante | Correlación 4–8 kHz (sintético) | Observación en el video real |
|---|---|---|
| Sin agudos | — (banda vacía) | Sonido «de teléfono» |
| `aexciter` | **−0,78** | Agudos que siguen las vocales |
| Réplica sin caída, `pend` sin tope | 0,96 | 8–14 kHz a −12 dB respecto de 1–4 kHz: **siseo** audible |
| Réplica con tope `pend ≤ 0,7` | 0,34 | Agudos apagados |
| **Réplica final** (tope 1,0; −12 dB/oct) | **0,89** | 4–8 kHz a −11 dB y 8–14 kHz a −20 dB respecto de 1–4 kHz; sin siseo |

En el modo IA, con sonido de 8 kHz, la banda reconstruida quedó a −25,8 dB. Hay agudos, pero más
discretos, porque el flujo IA recomprime el sonido.

Pruebas automáticas (`tests/test_agudos.py`, 6 casos):

```
python -m pytest -q tests/test_agudos.py
```

1. Las consonantes aparecen en 4–8 kHz y el silencio sigue en silencio: la fuga queda por debajo
   de 1·10⁻² y de −50 dB.
2. Procesar por bloques da lo mismo que procesar entero.
3. Un video sin sonido no falla.
4. `hace_falta` es verdadero hasta 16 kHz y falso por encima.
5. El flujo completo de mejora con un video de 8 kHz produce agudos.
6. Al mejorar un tramo, el sonido dura lo mismo que el tramo.

## 6. Discusión

### 6.1 Fallos y lecciones

1. **Medir con la métrica equivocada.** La LSD hizo que todo pareciera igual de bueno. *Lección:*
   la métrica tiene que responder la pregunta perceptiva («¿los agudos siguen a las
   consonantes?»), no una distancia genérica.
2. **Optimizar solo con datos sintéticos.** La primera versión (0,96 de correlación) sonaba con
   siseo en el video real: la señal sintética no tenía ruido de fondo y la real sí. *Lección:*
   siempre hace falta al menos un caso real; en este, la métrica sintética bajó de 0,96 a 0,89 a
   cambio de quitar el siseo.
3. **El tope de pendiente demasiado bajo** (0,7) apagaba las consonantes: correlación de 0,34.
   Solo hace falta que la copia no amplifique (tope 1,0).
4. **Detalles de la integración.** El ffmpeg incluido no trae `soxr`, así que se usa el
   remuestreador por defecto con `filter_size=64`. El token de cancelación no es llamable; se usa
   `cancel.comprobar()`.

### 6.2 *Red flags*

- Decir «restaurado» en vez de «aproximado». La aplicación siempre dice que los agudos son
  aproximados.
- Añadir agudos a un sonido que ya los tiene: se aplica solo hasta 16 kHz.
- Agrandar la memoria con la duración: por eso se procesa por bloques.

### 6.3 *Green flags*

- La banda original no se toca (consistencia, §1.2).
- Sin red, sin pesos que descargar y sin GPU.
- Dos parámetros, cada uno justificado con una medición.

### 6.4 Caminos descartados y variantes

- **`aexciter`:** descartado por la correlación negativa.
- **Ruido modelado con la envolvente** (como el «noise filling» de los códecs): más barato, pero
  en la prueba informal sonaba más a siseo que la réplica. No se midió formalmente.
- **AP-BWE (MIT):** la variante natural para un «modo IA» del sonido. Queda en trabajo futuro.

## 7. Amenazas a la validez

- **Un solo caso real** y sin prueba con oyentes (MUSHRA o similar). Las afirmaciones
  perceptivas («sin siseo») son de un solo oyente.
- **Una señal sintética** para la correlación. Música, ruido de viento o varias voces no se
  midieron.
- La correlación mide la forma de la envolvente, no el timbre.

## 8. Trabajo futuro

1. Integrar AP-BWE como opción del modo IA, con la licencia MIT y los pesos en el instalador,
   y compararlo con la réplica usando la métrica de §5.2 más PESQ/ViSQOL.
2. Una prueba de escucha con varios oyentes.
3. Ajustar la caída por octava de forma adaptativa, según la relación señal/ruido de la banda
   original.

## Referencias

- ISO/IEC 14496-3, *Audio*: SBR (HE-AAC).
- Dietz, Liljeryd, Kjörling, Kunz, «Spectral Band Replication, a novel approach in audio coding»,
  AES 112th Convention, 2002.
- Lu, Y.-X. et al., «Towards high-quality and efficient speech bandwidth extension with parallel
  amplitude and phase prediction» (AP-BWE), 2024. <https://github.com/yxlu-0102/AP-BWE>.
- Liu, H. et al., «AudioSR: Versatile audio super-resolution at scale», 2023.
- ffmpeg, filtro `aexciter`: <https://ffmpeg.org/ffmpeg-filters.html#aexciter>.
