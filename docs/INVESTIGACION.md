# Recuperador — investigación de técnicas para casos extremos

Fecha: 2026-11-14. Documento de trabajo para programadores. No cambia el contrato de `DISENO.md`.

## 0. Cómo leer este documento

Cada técnica lleva: **problema**, **cómo funciona**, **dificultad** (baja/media/alta), **impacto**,
**factibilidad** en nuestro stack (Python puro / Pillow / ffmpeg de `imageio-ffmpeg`) y **fuente**.

Marcas de procedencia (importante, no las quites al editar):

- **[V]** Verificado hoy abriendo la fuente citada (la URL se abrió y decía eso).
- **[C]** Conocimiento general mío, **no** verificado hoy contra una fuente. Los offsets marcados [C]
  deben comprobarse con un archivo de muestra antes de darlos por buenos.
- **[P]** Propuesta o diseño propio derivado de lo anterior. No está descrito así en ninguna fuente;
  hay que probarlo.

### Fuentes que NO pude abrir (no las cito como verificadas)

- Garfinkel 2007, PDF original en dfrws.org y en DTIC (`apps.dtic.mil/sti/pdfs/ADA576165.pdf`): HTTP 403.
  Lo que digo de ese artículo viene de fuentes secundarias que sí abrí (Wikipedia y apuntes de UMass).
- Pal/Sencar/Memon 2008 (SmartCarving, PDF en dfrws.org): HTTP 403. Solo fuentes secundarias.
- Manual PDF de JPEG Visual Repair Tool (albmac.github.io): se descargó pero no se pudo leer el texto.
- Especificación exFAT de Microsoft: se abrió, pero el lector solo cubrió hasta la sección 7.2. Los
  offsets de las entradas File / Stream Extension / File Name son [C] (coinciden con lo que ya usa
  `sistema_archivos.py`).
- README de untrunc (ponchio y anthwlock): abiertos, pero **no explican el algoritmo interno**. Las
  opciones sí están verificadas contra `src/main.cpp`. El funcionamiento interno que describo es [C].
- No abrí: código de Scalpel, Foremost, bulk_extractor, TestDisk ni documentación de JpegSnoop.
  Casey y Zoun 2014 y Uzun y Sencar 2015/2020: solo resumen de buscador.

### Estado actual del código (lo que YA hay, para no repetirlo)

Revisado: `recuperador/core/firmas.py`, `recuperador/core/sistema_archivos.py`, `crear_imagen.py`,
`recuperar.py`. Aún **no existen** `discos.py`, `recuperacion.py`, `reparar_imagen.py`,
`reparar_video.py`, `diagnostico.py`, `convertir.py`.

| Pieza | Qué hace ya | Valoración |
|---|---|---|
| `firmas.tam_jpeg` | Recorre segmentos hasta el EOI real, salta miniatura EXIF, entiende progresivo y MPO/MPF | **Bien.** Solo mide; no localiza el punto de rotura dentro de los datos comprimidos (ver 4.1) |
| `firmas.tam_png/gif/bmp` | Recorrido estructural | Bien. PNG no comprueba el CRC de cada bloque (ver 5.6): oportunidad barata |
| `firmas.tam_tiff` | Extensión máxima de IFD, SubIFD, tiras, teselas; lista JPEG embebidos | Bien para NEF/CR2/ARW/DNG. No sigue el MakerNote. **Faltan** RAF, ORF, RW2, PSD (no son `II*\0`) |
| `firmas.tam_riff` | RIFF + trozos AVIX, comprobación de coherencia | Bien |
| `firmas.tam_mp4` | Átomos de primer nivel con lista blanca `_ATOMOS` | **Flojo en dos puntos**: (a) la lista blanca corta el archivo ante un átomo desconocido de fabricante; (b) `mdat` de tamaño 0 o sin `moov` devuelve "sin declarar"/"falta el índice" y ahí se acaba: es justo el caso de video sin finalizar (sección 6) |
| `firmas._tam_ts` | Cuenta paquetes con 0x47 | **Flojo**: se detiene en la primera pérdida de sincronía; un solo sector malo trunca el video (ver 6.9) |
| `sistema_archivos` FAT | Lee FAT12/16/32, usa FAT2 solo si el byte de medio de FAT1 está mal, escaneo de directorios por fuerza bruta en todo el volumen, entradas borradas, LFN | **Bien** el escaneo. **Flojo**: no compara FAT1 con FAT2 entrada por entrada (2.2); `EntradaDir` no lleva fechas (8.2) |
| `sistema_archivos` exFAT | Arranque (y copia en sector 12), entradas 0x85/0xC0/0xC1 y borradas | **Flojo**: ignora el mapa de bits, la bandera `NoFatChain` y la suma `SetChecksum` (2.3). Sin `NoFatChain`, `cadena()` sigue una FAT que para esos archivos no es válida |
| NTFS / ext4 / HFS+ | Nada (`_parametros` devuelve `None` en NTFS) | Carving a 512 bytes. Aceptable para tarjetas; ver 2.4 para discos |
| `crear_imagen.py` | Lectura lineal de 1 MiB; si falla, sector a sector; ceros + log | **Lo más flojo del proyecto.** Sin mapa, sin reanudar, sin saltar zonas malas, sin límite de tiempo, sin manejo de desconexión (sección 1) |
| `recuperar.py` | Firma en inicio de cluster, tamaño RIFF/EOI, FAT como segunda opinión | Bien para archivos contiguos. No trata fragmentación sin FAT (sección 3) |

---

## 1. Lectura de medios inestables

### 1.1 Copia por fases con mapa (estilo ddrescue)

- **Problema:** una tarjeta que muere deja de responder si se insiste en una zona mala. La lectura
  lineal actual gasta la poca vida que queda en los sectores malos antes de salvar los buenos, y si se
  interrumpe hay que empezar de cero.
- **Cómo funciona [V]** (manual de GNU ddrescue). Cada bloque del disco tiene un estado y se procesa
  por fases, de lo fácil a lo difícil:
  1. **Copia** (hasta 4 pasadas), solo zonas no intentadas, en bloques grandes (64 KiB por defecto).
     Pasada 1 hacia delante: si un bloque falla (o es lento) se marca *sin recortar* y **se salta**.
     El salto inicial es `tamaño/32768` (mínimo 64 KiB), **se duplica** en cada error consecutivo
     hasta un máximo del 1 % del disco y vuelve al valor inicial al encontrar datos buenos. Pasada 2
     hacia atrás, delimitando lo saltado. Pasadas 3 y 4 vuelven a los bloques lentos.
  2. **Recorte**: cada bloque *sin recortar* se lee sector a sector desde su borde delantero hasta el
     primer sector malo y luego desde el borde trasero hacia atrás hasta el primer malo. Lo de en
     medio queda *sin raspar*.
  3. **Barrido**: zonas aún no intentadas, sin saltos.
  4. **Raspado**: cada bloque *sin raspar* sector a sector.
  5. **Reintentos**: N pasadas sobre los sectores malos, alternando dirección.
- **Mapa [V]**: archivo de texto compatible con ddrescue. Línea de estado `posición estado pasada` y
  luego una línea por bloque `inicio tamaño estado`, contiguos y sin solaparse. Estados: `?` no
  intentado, `*` falló sin recortar, `/` falló sin raspar, `-` sector malo, `+` terminado. ddrescue lo
  guarda cada 30 s a 5 min y mantiene una copia `.bak`.
- **Pseudocódigo:**
  ```
  mapa = cargar(salida + ".map") o [(0, total, '?')]
  for bloque in zonas(mapa, '?', sentido):            # fase copia
      ok = leer(pos, 64K, limite_tiempo=3s)
      if ok: escribir; marcar '+'; salto = salto_ini
      else:  marcar '*'; pos += salto; salto = min(salto*2, total/100)
  for z in zonas(mapa, '*'): recortar(z)              # sector a sector desde ambos bordes
  for z in zonas(mapa, '/'): raspar(z)
  repetir N: for s in zonas(mapa, '-'): reintentar(s) # alternando sentido
  guardar mapa cada 30 s y al cancelar
  ```
- **Reglas propias [P]:** usar el mismo formato de mapa que ddrescue para que el usuario pueda
  continuar con ddrescue real (o al revés). Escribir la imagen con `seek` (archivo disperso) y no
  rellenar de ceros hasta el final. `crear_imagen` debe devolver además la ruta del mapa.
  **Recuperar en cuanto acabe la fase 1**: con el 99 % leído ya se puede extraer casi todo; las fases
  lentas pueden seguir después y solo re-procesar los archivos que tocan sectores recién leídos.
- **Dificultad:** media. **Impacto:** muy alto (es la diferencia entre salvar el 99 % o colgarse).
- **Factible:** sí, Python puro.
- **Fuente:** https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html [V]

### 1.2 Detalles de Windows para leer el dispositivo crudo [C]

- Abrir `\\.\PhysicalDriveN` con `buffering=0`; posiciones y tamaños **múltiplos del sector**.
  Tamaño real con `IOCTL_DISK_GET_LENGTH_INFO` (ctypes), no con `seek` al final.
- Errores (`OSError.winerror`) y qué hacer:

  | Código | Significado | Acción |
  |---|---|---|
  | 23 (CRC), 27 (sector no hallado), 1117 (error de E/S) | sector malo | marcar, saltar |
  | 121 (tiempo agotado) | lector atascado | marcar bloque lento, saltar, pausa |
  | 21 (no preparado), 55, 1167 (no conectado), 433 | **se desconectó** | cerrar, esperar, reabrir (1.3) |

- Una lectura bloqueada no se puede cancelar desde Python. **Hacer la lectura en un proceso hijo**
  (o un hilo con `CancelIoEx` vía ctypes) con vigilante: si un bloque tarda más de N segundos se mata
  al hijo, se marca el bloque como lento y se relanza. Así la ventana nunca se congela.
- **Dificultad:** media. **Impacto:** alto. **Factible:** sí (ctypes / `multiprocessing`).

### 1.3 Lectores que se desconectan [C][P]

- **Problema:** tarjetas moribundas reinician el controlador; el lector desaparece y reaparece.
- **Cómo:** ante error de dispositivo ausente: guardar mapa, cerrar el manejador, sondear
  `listar_discos()` cada 2 s hasta que reaparezca un disco con **el mismo tamaño y modelo/serie**,
  reabrir y seguir. Tras cada reconexión: reducir bloque (64K → 4K → 512), pausar para enfriar, y si
  la misma zona tira el lector 3 veces, marcarla y pasar a **lectura inversa** desde el final. La opción
  `--reopen-on-error` de ddrescue existe por el mismo motivo [V]. Consejo al usuario en lenguaje llano:
  otro lector, puerto USB 2.0 trasero, sin concentrador.
- **Dificultad:** media. **Impacto:** alto en tarjetas agonizantes. **Factible:** sí.

### 1.4 Tarjetas falsas de capacidad inflada

- **Problema:** tarjeta que dice 128 GB y tiene 8. Lo escrito más allá de la capacidad real **nunca se
  guardó** (o pisó datos anteriores). Hay que detectarlo para no prometer nada.
- **Cómo [V] en general:** f3 lo detecta **escribiendo** datos pseudoaleatorios y releyéndolos
  (`f3write/f3read`, `f3probe` destructivo). **Nosotros no escribimos**, así que hace falta una
  detección solo de lectura **[P]**:
  - *Alias*: tomar 64 muestras de 4 KiB con entropía alta en posiciones altas y buscar si el mismo
    contenido aparece en `pos mod C` para C candidatas (1, 2, 4, 8, 16, 32 GB y cercanas). Varias
    coincidencias exactas = el disco "da la vuelta".
  - *Relleno*: a partir de cierta posición todo es 0x00/0xFF aunque el índice diga que hay archivos.
  - *Coherencia*: entradas de directorio que apuntan a clusters cuyo contenido no casa con la
    extensión, todas por encima de un mismo umbral.
- **Resultado honesto:** "esta tarjeta solo tiene X GB reales; lo grabado después no existe".
- **Dificultad:** baja. **Impacto:** medio (evita falsas esperanzas). **Factible:** sí.
- **Fuente:** https://fight-flash-fraud.readthedocs.io/en/latest/introduction.html [V] (solo el
  método de escritura; los tipos de falsificación y la detección por lectura son [C]/[P]).

---

## 2. Sistemas de archivos: qué sobrevive y cómo usarlo

Regla general ya adoptada (y correcta): el sistema de archivos es **pista**, el contenido manda.

### 2.1 FAT12/16/32: qué queda tras cada desastre [C]

| Suceso | Qué se pierde | Qué sobrevive |
|---|---|---|
| Borrar un archivo | Primer byte del nombre (0xE5); cadena en la FAT puesta a 0 | Resto de la entrada: nombre, tamaño, fechas, cluster inicial; **todos los datos** |
| Formateo rápido | FAT1, FAT2 y directorio raíz | **Subdirectorios** (`DCIM/100NIKON`) con sus entradas intactas en la zona de datos, y los datos |
| Formateo en cámara | Como el rápido; algunas cámaras además borran físicamente (ver 8.5) | Depende de la cámara |

- Entrada de 32 bytes: nombre `0..10`, atributos `11`, hora/fecha creación `14/16`, cluster alto `20`,
  **hora modificación `22`, fecha modificación `24`**, cluster bajo `26`, tamaño `28`.
  Fecha: bits 15-9 año-1980, 8-5 mes, 4-0 día. Hora: 15-11 h, 10-5 min, 4-0 seg/2.
- **Trampa del borrado en FAT32:** algunos sistemas ponen a cero los 16 bits altos del cluster
  inicial al borrar. Si la entrada borrada apunta a un cluster que no empieza con la firma esperada
  para su extensión, probar `cluster + k·65536` para k = 1..(n_clusters/65536) y quedarse con el que
  tenga firma correcta y tamaño medido compatible.
- **Archivo borrado contiguo:** sin cadena FAT, leer `ceil(tam/cluster)` clusters seguidos desde el
  inicial **saltando los que la FAT actual marca como ocupados** por otros archivos (así lo hacen los
  recuperadores clásicos) y validar por contenido.
- El escaneo de directorios por fuerza bruta **ya está** (`Volumen.entradas`). Falta llevar las fechas.
- **Dificultad:** baja. **Impacto:** medio-alto (nombres y fechas originales tras formateo).

### 2.2 FAT1 y FAT2 difieren: voto y coherencia con el contenido [P]

- **Problema:** nuestro caso real: bits volteados en la FAT, 4 saltos falsos. Hoy solo se elige una
  copia entera según el byte de medio.
- **Cómo:** fusionar entrada por entrada. Para cada cluster `c` con valores `a` (FAT1) y `b` (FAT2):
  ```
  if a == b: usar a
  else puntuar cada candidato v en {a, b}:
     +3 si v es fin de cadena, o 2 <= v < fin
     +2 si v == c+1                      # las cámaras escriben seguido
     +2 si nadie más apunta a v          # sin enlaces cruzados
     -5 si v apunta a un cluster que es INICIO de otro archivo (firma)
     +4 si el contenido decodifica al seguir v (JPEG: prueba de 3.2; AVI: bloque RIFF coherente)
  ```
- **Reparación de bit volteado aun con las dos copias iguales o una sola:** si `fat[c] != c+1`, la
  distancia de Hamming entre `fat[c]` y `c+1` es **1 bit** y `c+1` no pertenece a nadie, tratar
  `c+1` como hipótesis preferente y confirmarla con el contenido. Un salto real rara vez difiere en un
  solo bit del consecutivo.
- **Detección de cadenas imposibles:** ciclos, dos cadenas que convergen, cadena que entra en la zona
  de otro archivo validado, longitud de cadena que no cuadra con el tamaño medido por contenido.
- **Dificultad:** baja-media. **Impacto:** medio-alto (es exactamente el caso que originó el proyecto).
- **Factible:** sí, Python puro sobre `array`.

### 2.3 exFAT: mapa de bits, `NoFatChain`, suma de comprobación

- **Problema:** tarjetas SDXC (64 GB o más) usan exFAT. El código actual lee nombres pero sigue
  siempre la FAT, que en exFAT **no es válida** para los archivos contiguos.
- **Estructura:**
  - Tipos de entrada [V]: `0x81` mapa de bits, `0x82` tabla de mayúsculas, `0x83` etiqueta, `0x85`
    archivo, `0xC0` extensión de flujo, `0xC1` nombre. Bit 7 = *en uso*; **borrar = apagar ese bit**
    (0x85→0x05, 0xC0→0x40, 0xC1→0x41), el resto de la entrada queda intacto [V].
  - Entrada `0x81` [V]: `FirstCluster` en +20 (4 bytes), `DataLength` en +24 (8 bytes). El bit *i* del
    mapa corresponde al cluster *i+2*, bit menos significativo primero [C].
  - Entrada `0x85` [C]: `SecondaryCount` +1, `SetChecksum` +2, atributos +4, fechas creación/
    modificación/acceso +8/+12/+16 (formato DOS de 32 bits), décimas +20/+21, desfase UTC +22/+23/+24
    (bit 7 = válido, 7 bits con signo en cuartos de hora).
  - Entrada `0xC0` [C salvo banderas V]: banderas +1 (**bit 0 `AllocationPossible`, bit 1
    `NoFatChain`** [V]), largo del nombre +3, hash +4, `ValidDataLength` +8, `FirstCluster` +20,
    `DataLength` +24.
  - `NoFatChain = 1` [V]: el archivo es **un tramo contiguo** desde `FirstCluster`; sus entradas en la
    FAT no valen y **no deben leerse**. Clusters = `ceil(DataLength / tam_cluster)`.
  - Suma del conjunto [V]:
    ```
    s = 0
    for i, byte in enumerate(entradas[: (SecondaryCount+1)*32]):
        if i in (2, 3): continue
        s = ((0x8000 if s & 1 else 0) + (s >> 1) + byte) & 0xFFFF
    ```
  - Arranque [V]: región principal sectores 0-11, **copia en 12-23**; suma de 32 bits sobre los 11
    primeros sectores excluyendo los bytes 106, 107 y 112, repetida en todo el sector 11 (y 23).
- **Qué implementar:**
  1. Añadir a `EntradaDir`: `contiguo` (NoFatChain), `suma_ok`, `tam_valido`, fechas.
  2. En la recuperación: si `contiguo`, tramo directo; si no, FAT.
  3. **Archivo borrado**: los datos y `FirstCluster`/`DataLength` siguen ahí. Si era contiguo, la
     recuperación es directa y completa (si no se ha reutilizado el espacio). Si estaba fragmentado
     depende de que la FAT conserve la cadena [C: varía según quién borró]; validar por contenido.
  4. `suma_ok` distingue una entrada fiable de una con bits volteados: con suma mala, desconfiar de
     `FirstCluster`/`DataLength` y volver al carving.
  5. El mapa de bits da los clusters libres: zona preferente para buscar borrados y **zona excluida**
     como candidata a continuación de un archivo vivo.
  6. Elegir la región de arranque cuya suma sea correcta (hoy solo se prueba si se parsea).
- **Dificultad:** baja-media. **Impacto:** alto (casi todas las tarjetas modernas de video).
- **Factible:** sí.
- **Fuente:** https://learn.microsoft.com/en-us/windows/win32/fileio/exfat-specification [V parcial]

### 2.4 NTFS (discos y memorias USB) [C]

- **Problema:** hoy NTFS cae a carving ciego. En NTFS el índice (MFT) suele sobrevivir al borrado **y
  al formateo rápido** casi entero, con nombre, fechas y mapa exacto de fragmentos.
- **Estructura:**
  - Arranque: `"NTFS    "` en +3; bytes/sector +0x0B; sectores/cluster +0x0D; cluster de `$MFT` +0x30
    (8 bytes); `$MFTMirr` +0x38; tamaño de registro +0x40 (con signo: si es negativo, `2^|n|` bytes;
    lo normal es 1024). Copia del arranque en el **último sector** del volumen.
  - Registro MFT: firma `"FILE"`; desplazamiento de la tabla de corrección +0x04 y su número +0x06
    (hay que **deshacer la corrección**: los 2 últimos bytes de cada sector del registro se sustituyen
    por los valores guardados); primer atributo +0x14; banderas +0x16 (bit 0 **en uso**, bit 1
    directorio).
  - Atributos (tipo 4 bytes, largo 4 bytes, no residente en +8): `0x10` fechas, `0x30` nombre (padre
    +0, nombre: largo en +0x40, texto UTF-16 en +0x42 del contenido), `0x80` datos. Datos no
    residentes: desplazamiento de la lista de tramos +0x20, tamaño real +0x30.
  - Lista de tramos: byte cabecera (nibble bajo = bytes del largo, nibble alto = bytes del
    desplazamiento), largo sin signo, desplazamiento **con signo y relativo al tramo anterior**; `0x00`
    termina.
- **Cómo:** no fiarse de la posición de la MFT: **barrer todo el disco** buscando `"FILE"` alineado a
  1024 bytes. Borrado = bit *en uso* apagado con tramos intactos. Formateo rápido = MFT nueva que solo
  pisa los primeros registros; el resto de la MFT vieja sigue en el disco. Validar siempre por
  contenido (los clusters pueden haberse reutilizado).
- **Dificultad:** media. **Impacto:** alto para discos duros y USB, nulo para tarjetas de cámara.
- **Factible:** sí.

### 2.5 ext4, HFS+, APFS [C]

- **ext4:** al borrar se vacía el árbol de extensiones del inodo, así que el índice casi no ayuda;
  la bitácora (jbd2) a veces guarda copias viejas de inodos. Superbloque en el byte 1024, mágico
  `0xEF53` en +0x38, bloque de 4096. PhotoRec trata ext2/3/4 como caso aparte [V]. Para nosotros:
  carving con bloque de 4096.
- **HFS+:** catálogo en árbol B; los registros borrados pueden quedar en nodos libres. **APFS:** copia
  al escribir, puntos de control antiguos, a menudo cifrado.
- Las cámaras no usan ninguno (algún grabador externo usa HFS+/exFAT). **Prioridad baja**: detectar,
  avisar con claridad y hacer carving con el tamaño de bloque correcto.
- **Fuente:** https://www.cgsecurity.org/wiki/PhotoRec_Step_By_Step [V]

### 2.6 Tamaño de bloque cuando no hay sistema de archivos

- PhotoRec dedica la "pasada 0" a localizar los 10 primeros archivos y deducir de sus posiciones el
  tamaño de bloque [V]. **[P]** Equivalente nuestro: recoger los desplazamientos de las N primeras
  firmas fuertes, calcular el máximo común divisor de sus diferencias (potencia de dos, 512 o más) y
  el resto común (inicio de la zona de datos). Buscar solo en inicios de bloque reduce falsos
  positivos y acelera 8-64 veces.
- **Dificultad:** baja. **Impacto:** medio. **Factible:** sí.

---

## 3. Carving de archivos fragmentados

### 3.0 Cuánta fragmentación esperar

- Garfinkel midió más de 350 discos: fragmentación global baja, pero alta en lo que importa: **JPEG
  16 %, AVI 22 %** [V vía Wikipedia]. La mayoría de los fragmentados lo están en **dos** trozos y el
  hueco suele ser **potencia de dos** en sectores (un cluster ajeno "en medio") [V vía apuntes UMass].
- En tarjetas de cámara [C]: casi todo es contiguo salvo (a) tarjeta donde se borraron fotos sueltas y
  se siguió disparando (las nuevas rellenan huecos), y (b) **video con dos flujos simultáneos**
  (3.5). Diseñar primero para el caso bifragmento con hueco pequeño.
- **Fuentes:** https://en.wikipedia.org/wiki/File_carving [V],
  https://people.cs.umass.edu/~liberato/courses/2019-spring-compsci590f/lecture-notes/03-carving/ [V]

### 3.1 Carving por hueco de dos fragmentos (Garfinkel)

- **Problema:** archivo con cabecera y final conocidos, partido en dos con clusters ajenos en medio.
- **Cómo [V]:** con cabecera en `s1` y final en `e2`, probar huecos `g = 1, 2, ...`; para cada `g`,
  todas las posiciones del hueco; concatenar lo de antes y lo de después y **validar**; aceptar la
  primera combinación válida. Coste O(n²) por archivo; solo es viable con un validador rápido. Niveles
  de validación descritos: cabecera/final, estructura del contenedor, **descompresión** (JPEG: que los
  símbolos Huffman decodifiquen), semántica, humana.
- **Mejoras propias [P]** para que sea barato:
  1. No probar todas las posiciones del hueco: **localizar primero el punto de rotura** (3.2) y poner
     ahí el inicio del hueco (±1 cluster).
  2. Descartar candidatos por **clasificación de cluster** (3.3) antes de decodificar.
  3. El final se conoce o se estima: si `tam_jpeg` halla un EOI "huérfano" más adelante, el hueco es
     `(clusters entre inicio y EOI) − (clusters que necesita el archivo)`. Si el directorio da el
     tamaño, el número de clusters del archivo es exacto.
  4. Probar huecos en orden de probabilidad: 1, 2, 4, 8, 16... y luego el resto.
- **Dificultad:** media. **Impacto:** alto en tarjetas con borrados intercalados.
- **Factible:** sí, con Pillow como validador (3.2).

### 3.2 Localizar el punto de rotura por decodificación incremental (JPEG) [P]

- **Problema:** saber en qué cluster deja de ser "este JPEG" sin un decodificador propio.
- **Truco con Pillow:** con `ImageFile.LOAD_TRUNCATED_IMAGES = True` y `im.draft("RGB", (w//8, h//8))`
  la decodificación a 1/8 es muy rápida (decenas de ms para 12 MP). Cuando faltan datos la biblioteca
  **rellena de gris** el resto.
  ```
  def filas_buenas(datos):             # nº de filas reales antes del relleno gris
      im = abrir_truncado(datos + b"\xff\xd9"); im.draft(...); im.load()
      return ultima_fila_con_varianza(im)   # desde abajo, primera fila no uniforme

  # 1) fila de rotura r: en la lectura contigua completa, primera fila donde la diferencia con la
  #    fila anterior se dispara (> k veces la mediana) o cambia de golpe el color medio
  # 2) búsqueda binaria en nº de clusters k: mayor k con filas_buenas(prefijo_k) <= r
  #    -> el cluster k+1 es el primero que no pertenece
  ```
- **Elegir la continuación** (idea de SmartCarving, 3.4): para cada cluster candidato `c`:
  `prueba = prefijo_bueno + cluster(c) + EOI`; decodificar; puntuar la **continuidad** entre la
  última fila buena y las filas nuevas (suma de diferencias absolutas entre filas vecinas, normalizada
  por la diferencia típica dentro de la imagen). El mejor candidato, si supera un umbral, se acepta y
  se sigue contiguo desde ahí hasta la siguiente rotura.
- **Oráculo adicional muy fuerte:** la **miniatura EXIF** (160x120) es una copia independiente de toda
  la foto. Reducir las filas nuevas a su escala y compararlas con la franja correspondiente de la
  miniatura distingue la continuación correcta de un trozo de otra foto (ver 7.2).
- **Dificultad:** media-alta. **Impacto:** alto. **Factible:** sí con Pillow; no requiere
  decodificador propio. Limitación: precisión de 1 cluster y sensibilidad a escenas uniformes (cielo).

### 3.3 Clasificación barata de clusters [C][P]

Antes de cualquier decodificación, etiquetar cada cluster libre:

| Prueba | Regla | Descarta |
|---|---|---|
| Vacío | todo 0x00 o todo 0xFF | relleno, zona borrada físicamente |
| Entropía | Shannon por bytes < 7,0 bits | texto, tablas, directorios, FAT |
| **Relleno JPEG** | **todo `FF` va seguido de `00` o `D0..D7`** (o `D9` una vez) | En datos aleatorios hay unos 128 `FF` por cada 32 KiB y solo 9/256 pasarían: separa JPEG de video H.264, ZIP, RAW comprimido casi con certeza |
| Inicio de archivo | `detectar_tipo` da algo | no es continuación de nadie |
| Paquetes TS | 0x47 cada 188/192 con fase coherente | es MTS (6.9) |
| NAL con longitud | cadena de prefijos de 4 bytes plausible (6.2) | es video MP4/MOV |

- La regla del relleno JPEG es además un **validador de continuación**: el cluster correcto la cumple.
  Ojo con AVI MJPEG: sus clusters también la cumplen (son JPEG); por eso se excluyen primero los
  rangos de AVI medidos por RIFF (ya se hace).
- **Dificultad:** baja. **Impacto:** alto como acelerador de 3.1/3.2. **Factible:** sí (`bytes.count`,
  `re`, `collections.Counter`; con memoria compartida cabe en una pasada).

### 3.4 SmartCarving (Pal, Sencar, Memon)

- **Qué es [V]:** tres fases: **preproceso** (descomprimir/descifrar bloques si hace falta),
  **colación** (clasificar bloques por tipo de archivo) y **reensamblado** (ordenarlos). No se limita
  a dos fragmentos. El punto de fragmentación se detecta con **prueba de hipótesis secuencial**: desde
  la cabecera se evalúa bloque a bloque si "pertenece" y se declara rotura cuando uno no pertenece.
  Recuperó todos los JPEG fragmentados menos uno en los retos DFRWS 2006 y 2007. Es la base de Adroit
  Photo Forensics.
- **Lo que no pude verificar:** la métrica exacta y los umbrales (PDF con 403). **[C]** La métrica
  usada para imágenes es la diferencia entre los píxeles del borde ya decodificado y los nuevos, y el
  reensamblado de varios archivos a la vez asigna cada bloque al archivo con el que mejor casa
  ("camino único en paralelo").
- **Para nosotros:** 3.2 + 3.3 **son** una versión simplificada. Añadir el paso en paralelo solo si
  aparecen casos con varios JPEG entrelazados: procesar todos los incompletos a la vez y dar cada
  cluster disputado al que mejor puntúe.
- **Dificultad:** alta (versión completa). **Impacto:** medio sobre lo ya cubierto por 3.1-3.3.
- **Fuentes:** https://en.wikipedia.org/wiki/File_carving [V],
  https://forensics.wiki/file_carving_smartcarving/ [V]

### 3.5 Huella de la cámara: patrones de asignación

- **Problema:** las cámaras de acción y drones graban **dos archivos a la vez** (alta resolución +
  copia de baja: `LRV` en GoPro, `LRF` en DJI [C]) y vacían sus memorias por turnos, así que en la
  tarjeta quedan **bloques alternos** de uno y otro. Además escriben primero los datos y **al parar**
  escriben `ftyp` y `moov` [V]. En disco puede verse
  `<datos intercalados sin cabecera>[ftyp][moov][mdat truncado]`, donde lo intercalado pertenece al
  archivo cuya cabecera aparece **después** [V]. Un carver de cabecera/final mezcla cabeceras de uno
  con datos de otro o corta en el `ftyp` del archivo de baja resolución [V].
- **Cómo lo resuelve una herramienta dedicada [V]:** (1) hallar el tamaño de cluster; (2) localizar
  todos los `ftyp` y, cerca de cada uno, `moov` y `mdat`; (3) asociar cajas a archivos; (4) recolocar
  los datos en el orden que esperan los desplazamientos del `moov`, desenredando ambos flujos. Esa
  herramienta **necesita `ftyp` y `moov`**; no regenera el índice.
- **Nuestro método [P] (reensamblado guiado por el índice):** el `moov` es un validador exacto.
  ```
  de moov: desplaz[i] de cada trozo (stco/co64), muestras por trozo (stsc), tamaños (stsz)
  fisico = inicio_archivo                       # mapa lógico->físico, monótono creciente
  for cada trozo i (en orden de desplazamiento):
      p = fisico + desplaz[i]
      if valida_trozo(p, tamaños):  continuar
      # hay clusters ajenos antes de este trozo
      for d in 1..MAX_HUECO:                    # en clusters
          if valida_trozo(p + d*cs, tamaños): registrar hueco; fisico += d*cs; break
  valida_trozo (H.264/HEVC): en p hay prefijo de 4 bytes; la suma de (4+longitud) de los NAL de la
      muestra == stsz de esa muestra; tipo de NAL válido (6.2). PCM: no validable por contenido;
      se valida por el trozo de video que le sigue.
  ```
  El hueco entre trozos consecutivos del archivo de alta es exactamente el tramo que ocupa el de baja
  y viceversa: resolver uno resuelve el otro.
- **Otras huellas útiles [C]:** GoPro: `GHxxyyyy.MP4` + `GLxxyyyy.LRV` + `.THM` (JPEG pequeño), cortes
  en capítulos de ~4 GB. Canon antiguo: `.THM` junto al video. Sony: `PRIVATE/M4ROOT/CLIP` con `.XML`
  por clip y miniaturas en `THMBNL`. AVCHD: `PRIVATE/AVCHD/BDMV/STREAM/*.MTS`. DJI: `.SRT` con
  telemetría. Los archivos auxiliares pequeños dan fecha, duración y nombre aunque el video esté roto.
- **Dificultad:** alta. **Impacto:** muy alto en GoPro/DJI/Insta360 (el caso que los carvers
  gratuitos no resuelven). **Factible:** sí, Python puro.
- **Fuente:** https://www.disktuna.com/mp4-mov-fragmented-video-recovery [V]

### 3.6 `moov` huérfano en el espacio libre [P]

- **Problema:** el índice de un video sobrevive en un cluster suelto (versión anterior, archivo
  borrado, o `moov` al final separado de su `mdat`).
- **Cómo:** buscar en toda la imagen `moov` con `mvhd` en +8 y tamaño plausible (átomos hijos
  coherentes). Con sus tablas, buscar el inicio del archivo: para cada inicio candidato `S` alineado a
  cluster (antes del `moov` si va al final, después si va al principio), comprobar
  `valida_trozo(S + desplaz[0])` y dos o tres trozos más. El primero que valide fija el archivo.
  untrunc tiene opciones emparentadas: `-lsm` (buscar todos los `mdat`/`moov`) y
  `-u <mdat> <moov>` (unir fragmentos) [V].
- **Dificultad:** media (reusa 3.5). **Impacto:** medio-alto. **Factible:** sí.
- **Fuente:** https://raw.githubusercontent.com/anthwlock/untrunc/master/src/main.cpp [V]

---

## 4. JPEG

### 4.1 Detectar el punto exacto de corrupción (pseudo-decodificador)

- **Problema:** Pillow dice "falla" pero no dónde. Para reparar con precisión (4.2-4.4) hay que saber
  el byte y el MCU donde se rompe.
- **Cómo [C]:** recorrer los datos comprimidos decodificando **solo símbolos Huffman**, sin
  transformada (es lo que JPEG-Repair llama pseudo-decodificador, que usa para mapear cada MCU a su
  posición en el archivo [V]). Señales de rotura:
  1. código Huffman inexistente en la tabla;
  2. categoría de DC > 11, o **DC acumulado fuera de ±2047** (desborde de DC: señal típica unas
     decenas de MCU después del daño);
  3. índice de coeficiente > 63 dentro de un bloque;
  4. marcador distinto de `RSTn` en mitad del escaneo (`FF xx` con xx ≠ 00);
  5. `RSTn` fuera de secuencia (deben ir 0,1,...,7,0...) o que no cae justo cada *intervalo* MCU;
  6. fin de datos antes de completar `MCU_totales`, o datos sobrantes antes del EOI.
  ```
  por cada MCU: por cada componente y bloque (según factores de muestreo del SOF):
      s = huff(DC_tabla); diff = extender(leer_bits(s), s); dc[comp] += diff
      k = 1
      while k < 64: rs = huff(AC_tabla); r, s = rs>>4, rs&15
          if s == 0: if r == 15: k += 16; continue
                     else: break               # fin de bloque
          k += r; leer_bits(s); k += 1
      registrar (nº MCU, posición en bits)
  al llegar a un RST: alinear a byte, dc[*] = 0
  ```
- **Coste:** una foto de 12 MP son varios millones de símbolos: del orden de 5-15 s en Python puro
  con tabla de búsqueda de 16 bits. Usarlo **solo en fotos que fallan**, no en todas.
- **Dificultad:** alta. **Impacto:** medio-alto (habilita 4.2, 4.3 y afina 3.2).
- **Factible:** sí en Python puro (solo JPEG base; progresivo queda fuera).
- **Fuente:** https://www.disktuna.com/jpeg-repair-jpeg-and-repairing-jpeg-using-jpeg-repair/ [V]

### 4.2 Resincronizar con marcadores de reinicio

- **Qué son [V]:** si la cabecera lleva `DRI` (`FF DD`, intervalo de 2 bytes), cada N MCU hay un
  `FF D0..D7`. Tras cada uno el flujo queda **alineado a byte** y el bloque siguiente **no depende del
  anterior** (el DC se guarda como diferencia y se reinicia). Se puede empezar a decodificar en el
  primer marcador que se encuentre.
- **Uso:** tras un error, saltar al siguiente `FF Dn`; los intervalos perdidos son
  `(n − esperado) mod 8` (ambigüedad de 8 intervalos: si el destrozo es mayor, usar la posición en el
  archivo para estimar). Rellenar de gris los MCU perdidos y seguir. **[C]** libjpeg ya hace esto solo
  (`jpeg_resync_to_restart`), así que Pillow con `LOAD_TRUNCATED_IMAGES` recupera gratis las fotos
  con reinicios; el problema son las cámaras que **no** usan `DRI`.
- **Límite [V]:** si no se sabe cuántos bytes se perdieron, no se sabe a qué posición corresponde el
  siguiente marcador; sin marcadores no hay ningún punto de referencia en el flujo.
- **Acción inmediata:** en `diagnostico`, informar si el JPEG tiene `DRI`. Con `DRI`, daño acotado;
  sin `DRI`, todo lo posterior al daño queda desplazado (4.3).
- **Dificultad:** baja (aprovechando libjpeg). **Impacto:** medio. **Factible:** sí.
- **Fuente:** https://people.cs.umass.edu/~liberato/courses/2019-spring-compsci590f/lecture-notes/04-jpeg-recovery [V]

### 4.3 Reparar desplazamiento y cambio de color tras bytes dañados

- **Problema [V]:** tras un tramo corrupto (sector malo relleno de ceros, cluster ajeno), el resto de
  la foto sale **desplazado** y con el **color o brillo cambiados** hasta el final.
- **Por qué [C]:** el decodificador vuelve a engancharse unos bits después, pero (a) ha contado de más
  o de menos MCU, así que todo queda corrido k posiciones; (b) el DC es acumulativo, así que el error
  de DC se arrastra como una constante por componente.
- **Cómo lo hacen las herramientas [V]:** quitar los bytes malos; como quitar bytes desplaza la imagen,
  insertar relleno para compensar (deja franjas grises que luego se retocan); un editor por MCU permite
  añadir/quitar MCU y ajustar color; JPEG Visual Repair Tool **cambia el DC del primer MCU de la zona
  para igualar el color con el MCU de arriba**, y basta corregir el primero porque los demás heredan
  el desfase.
- **Versión nuestra en el dominio de píxeles [P]** (evita reescribir el flujo de bits):
  1. Decodificar con Pillow (truncado permitido) y localizar el MCU de rotura `m0` (4.1, o fila/columna
     por discontinuidad).
  2. Tratar la imagen desde `m0` como una **secuencia de teselas** de tamaño MCU (8x8, 16x8 o 16x16) en
     orden de lectura. Probar desplazamientos `k` en `[-ancho_MCU, +ancho_MCU]`: mover la secuencia `k`
     posiciones y medir la discontinuidad vertical entre cada fila de teselas y la anterior. Elegir el
     `k` mínimo.
  3. Color: convertir a YCbCr; el error es una **constante por canal** en todo lo posterior. Estimarla
     como la mediana de la diferencia entre la primera fila de teselas tras la rotura y la última fila
     buena de arriba (o contra la miniatura EXIF ampliada); restarla.
  4. Guardar como archivo nuevo, marcar `PARCIAL` con "reparada: N % original, zona reconstruida".
  Limitación: los píxeles que saturaron (0 o 255) por el desfase no se recuperan del todo. La
  alternativa exacta es reescribir el flujo (decodificar y recodificar Huffman con el DC corregido),
  que exige 4.1 completo más un codificador: dificultad alta.
- **Dificultad:** media (píxeles) / alta (flujo). **Impacto:** medio-alto en tarjetas con sectores
  malos. **Factible:** sí, Pillow + aritmética de matrices (numpy si se añade; con Pillow puro es
  lento pero posible con `Image.paste`/`ImageChops`).
- **Fuentes:** https://www.disktuna.com/jpeg-repair-manual-types-of-jpeg-corruption/ [V];
  resumen de buscador del manual de JPEG Visual Repair Tool
  (https://albmac.github.io/JPEGVisualRepairTool/RepairingCorruptedJpeg-JVRT.pdf, no legible directamente).

### 4.4 Cabecera donante (y donante automático)

- **Problema [V]:** cabecera rota: sin vista previa, "marcador JPEG inválido"; o cabecera **y** inicio
  de datos dañados ("no se detecta SOS", patrón típico de cierto ransomware). Los datos de imagen
  suelen estar bien.
- **Cómo [V] en general, detalle [C]:** tomar de una foto sana **todo desde `FF D8` hasta el final de
  la cabecera del `SOS`** (tablas de cuantización `DQT`, Huffman `DHT`, `SOF`, `DRI`) y pegarle los
  datos comprimidos de la dañada.
  - Debe coincidir: **misma cámara, misma resolución, misma calidad/compresión**, mismo submuestreo y
    mismo `DRI`. La orientación no importa (va en EXIF).
  - Si las tablas de cuantización difieren (otra calidad), la imagen sale reconocible pero con
    contraste/artefactos raros: marcar `PARCIAL`.
  - Dónde empiezan los datos en la dañada: tras el último `FF DA` + su longitud si existe; si no,
    **misma longitud de cabecera que la donante** (muchas cámaras escriben cabeceras de tamaño fijo por
    modelo) y, si no cuadra, probar desplazamientos alineados a 512 bytes validando con 4.1 o con la
    regla del relleno (3.3).
- **Donante automático [P]:** en una recuperación de tarjeta ya tenemos decenas de fotos sanas de la
  misma cámara. Indexarlas por `(modelo EXIF, ancho, alto, submuestreo, hash de DQT)` y, para cada
  JPEG con cabecera rota, **probar donantes solos** empezando por la foto vecina en la tarjeta. El
  parámetro `referencia` de `reparar_imagen` queda como opción manual para archivos sueltos.
- **Caso "sin SOS" [V]:** añadir una cabecera válida delante permite decodificar los datos restantes.
  Saldrá la parte inferior de la foto: `PARCIAL`.
- **Dificultad:** baja. **Impacto:** medio-alto. **Factible:** sí.
- **Fuente:** https://www.disktuna.com/jpeg-repair-manual-types-of-jpeg-corruption/ [V]

### 4.5 Tablas Huffman dañadas o ausentes [C]

- Casi todas las cámaras usan las **tablas estándar del anexo K** de la norma (no optimizadas). Si el
  `DHT` está corrupto (imagen distorsionada pese a decodificar [V]), sustituirlo por el estándar o por
  el de una foto vecina. Detección: suma de longitudes de códigos ≠ nº de símbolos, o símbolos
  repetidos.
- MJPEG dentro de AVI a menudo **no trae `DHT`** (se asume el estándar): al extraer cuadros sueltos hay
  que insertarlo antes del `SOS`. ffmpeg tiene el filtro de flujo `mjpeg2jpeg` para eso.
- Fragmentos sin cabecera (investigación [V por resumen]): se pueden identificar fragmentos codificados
  con las mismas tablas y construir una pseudo-cabecera; con las tablas conocidas se identifican los
  demás parámetros en fragmentos de 4 KiB o más; lo que falta de una cabecera es tablas Huffman, tablas
  de cuantización y submuestreo, y la fuente natural son **otros JPEG del mismo medio**. Un carver
  académico (Jpg Scraper) recuperó un 24 % más de datos de imagen que las herramientas existentes en
  tarjetas usadas.
- **Dificultad:** baja (sustituir DHT) / alta (fragmentos huérfanos). **Impacto:** bajo-medio.
- **Fuente:** https://people.cs.umass.edu/~liberato/courses/2019-spring-compsci590f/lecture-notes/04-jpeg-recovery [V]

### 4.6 Rescate de vistas previas embebidas

- **Problema:** la foto principal es irrecuperable pero dentro hay copias más pequeñas intactas.
- **Dónde [C salvo CR3 V]:**

  | Contenedor | Vista previa |
  |---|---|
  | JPEG (EXIF) | IFD1: etiquetas `0x0201` (desplazamiento) y `0x0202` (largo), ~160x120 |
  | JPEG (MPF) | `APP2` "MPF\0": imágenes adicionales tras el EOI principal (previas grandes en Nikon, Sony, Fuji...). `tam_jpeg` ya las mide |
  | NEF | SubIFD con JPEG a tamaño completo o casi; otra previa en el MakerNote |
  | CR2 | IFD0: JPEG de previa; IFD1: miniatura |
  | ARW, DNG, PEF, SRW | IFD0/SubIFD con `0x0201/0x0202` o tira con compresión 6/7 |
  | RAF | cabecera: desplazamiento del JPEG en +84 y largo en +88 (orden grande) |
  | RW2 | etiqueta `0x002E` (JPEG completo) |
  | ORF | MakerNote de Olympus |
  | CR3 [V] | `THMB` (160x120) dentro del `uuid` Canon del `moov`; `PRVW` (~1620x1080) en `uuid eaf42b5e…`, JPEG desde +24 con largo en +20; JPEG a tamaño completo en la pista 1 (posición por `co64`, tamaño por `stsz`) |
  | HEIC | elemento con referencia `thmb` (HEVC, no JPEG) |
  | MOV/MP4 | algunas cámaras guardan miniatura JPEG en `udta` |

- **Método universal [P]:** no depender de cada formato: **barrer el archivo dañado buscando
  `FF D8 FF`**, medir con `tam_jpeg`, decodificar con Pillow y quedarse con la mayor que valide.
  Funciona aunque el IFD esté destrozado. `jpegs_embebidos_tiff` ya cubre la vía estructurada.
- Resultado: `PARCIAL`, "se rescató la vista previa de AxB (el original era CxD)".
- **Dificultad:** baja. **Impacto:** alto (convierte muchos `FALLO` en algo que el usuario puede usar).
- **Factible:** sí.
- **Fuente:** https://github.com/lclevy/canon_cr3 [V]

### 4.7 JPEG progresivo truncado [C]

- En progresivo los datos van por pasadas (primero DC, luego refinamientos). Un archivo cortado conserva
  la **imagen completa a menor calidad**. Pillow con `LOAD_TRUNCATED_IMAGES` la entrega. Informar
  `PARCIAL` con "imagen completa pero borrosa (k de n pasadas)" contando los `SOS` presentes.
- Las cámaras casi siempre generan JPEG base; el progresivo viene de móviles, web y editores.
- **Dificultad:** baja. **Impacto:** bajo-medio. **Factible:** sí.

---

## 5. RAW, HEIC y otros formatos de imagen

### 5.1 RAW basados en TIFF (NEF, CR2, ARW, DNG, PEF, SRW) [C]

- **Tamaño:** máximo de `desplazamiento+largo` sobre todos los IFD, SubIFD (`0x014A`), EXIF (`0x8769`),
  tiras (`0x0111/0x0117`), teselas (`0x0144/0x0145`) y JPEG (`0x0201/0x0202`). **Ya implementado** en
  `_recorrer_tiff`. Mejora: seguir también el **MakerNote** (`0x927C` dentro del IFD EXIF; en Nikon
  empieza por `"Nikon\0"` + 4 bytes y luego una cabecera TIFF propia cuyos desplazamientos son
  relativos a ella) por si la previa del MakerNote está más lejos que el resto.
- **CR2:** `II*\0`, desplazamiento, `"CR"` 0x02 0x00 en +8 y desplazamiento del IFD del RAW en +12;
  cuatro IFD; el RAW es un JPEG sin pérdida en una tira.
- **Reparar:** los datos RAW no se reparan con Pillow (no los decodifica). Lo útil: (a) si lo dañado es
  la cabecera, **donante** del mismo modelo: copiar los IFD y ajustar desplazamientos solo si el
  tamaño de cabecera coincide (suele coincidir por modelo); (b) si lo dañado son los datos, **extraer
  el JPEG embebido** (4.6), que en NEF/CR2/ARW suele ser de resolución completa o casi.
- **Validación honesta:** sin decodificador RAW solo podemos decir "estructura completa + previa
  decodifica". Estado máximo recomendable: `OK` solo si además la entropía de la zona de datos RAW es
  alta y uniforme (7.4) y no toca sectores malos; si no, `PARCIAL`.

### 5.2 Formatos con firma propia que hoy NO se detectan [C: verificar con muestras]

| Formato | Firma | Tamaño |
|---|---|---|
| **RAF** (Fuji) | `"FUJIFILMCCD-RAW "` (16 bytes) | Directorio en orden grande: JPEG +84/+88, cabecera CFA +92/+96, datos CFA +100/+104. Tamaño = mayor `desplaz+largo` |
| **ORF** (Olympus) | `IIRO`, `IIRS` o `MMOR` | TIFF con otro número mágico: reutilizar `_recorrer_tiff` aceptando esas firmas |
| **RW2** (Panasonic) | `II` + `0x55 0x00` | Ídem; JPEG en `0x002E` |
| **PSD/PSB** | `8BPS` + versión 1 (PSD) o 2 (PSB) | Ver 5.7 |
| BigTIFF | `II+\0` / `MM\0+` | Desplazamientos de 64 bits; raro en cámaras |

- **Dificultad:** baja. **Impacto:** medio (usuarios Fuji/Olympus/Panasonic hoy recuperan 0 RAW).

### 5.3 CR3 (Canon) [V]

- Contenedor ISO-BMFF: `ftyp` (marca `crx `), `moov` (primer hijo: `uuid` Canon
  `85c0b687-820f-11e0-8111-f4ce462b6a48` con `CMT1..4` y `THMB`), `uuid` con XMP, `uuid` con `PRVW`,
  `mdat`. Pistas: 1 = JPEG a tamaño completo, 2 = imagen CRX pequeña, 3 = RAW CRX, 4 = metadatos
  temporizados. Cada pista localiza sus datos con `stsz` (tamaño) y `co64` (posición).
- **Tamaño:** recorrido de cajas de primer nivel (lo que hace `tam_mp4`) o mayor `desplaz+largo`.
- **Rescate:** JPEG completo de la pista 1 leyendo `co64`/`stsz`; si el `moov` está roto, barrido de
  `FF D8 FF` en el `mdat` (4.6).
- **Fuente:** https://github.com/lclevy/canon_cr3 [V]

### 5.4 HEIC / HEIF / AVIF [C]

- Estructura: `ftyp` (marcas `heic`, `mif1`...), `meta` (con `hdlr`, `pitm` elemento principal, `iinf`
  tipos, `iloc` posiciones, `iprp` propiedades como `hvcC` e `ispe`, `iref` referencias), `mdat`.
- **Tamaño:** recorrido de cajas (ya), y como comprobación el máximo de `iloc`: cabecera con tamaños
  de campo en nibbles (desplazamiento, largo, base y, desde la versión 1, índice); por elemento: id,
  método de construcción (v1+), base y lista de extensiones `(desplazamiento, largo)`.
- **Particularidad:** las fotos de iPhone son una **rejilla de teselas HEVC independientes** (elemento
  `grid` que referencia teselas `hvc1`). Daño parcial = se pierden solo algunas teselas.
- **Reparar:** Pillow no abre HEIC sin un complemento que no está en el stack. ffmpeg reciente sí
  decodifica HEIF con rejilla; **comprobar** qué versión trae `imageio-ffmpeg` (`ffmpeg -version`) antes
  de prometerlo. Si `meta` está roto: donante de `meta` no sirve (los desplazamientos de `iloc`
  cambian en cada foto); queda extraer las teselas HEVC del `mdat` como flujo (6.2) y montar lo que
  salga, de dificultad alta.
- **Dificultad:** media (medir/validar) / alta (reparar). **Impacto:** medio (iPhone).

### 5.5 TIFF [C]

- Tamaño: ya. Reparar: las tiras son independientes; decodificar tira a tira y rellenar las que fallen
  (Pillow con truncado permitido). Con IFD roto y sin compresión, las dimensiones se pueden deducir de
  una donante o por autocorrelación de filas (ancho = desplazamiento que maximiza la similitud).

### 5.6 PNG [C]

- Cada bloque lleva **CRC-32 sobre tipo+datos** (`zlib.crc32`). Esto da:
  - localización exacta del primer bloque dañado;
  - un **validador exacto para carving fragmentado**: si el CRC de un `IDAT` que cruza un límite de
    cluster falla, probar huecos (3.1) hasta que el CRC cuadre. Sin ambigüedad, sin decodificar.
- Reparar truncado: `zlib.decompressobj()` sobre los `IDAT` válidos da las filas recuperables; Pillow
  con truncado permitido hace lo mismo. Reconstruir `IHDR` desde donante si falta (ancho/alto/tipo).
- **Dificultad:** baja. **Impacto:** bajo en cámaras, medio en capturas/móviles.

### 5.7 PSD [C]

- Cabecera de 26 bytes: `8BPS`, versión (2 bytes), 6 ceros, canales (2), alto (4), ancho (4),
  profundidad (2), modo (2). Luego tres secciones con **largo de 4 bytes delante** (datos de modo de
  color, recursos de imagen, capas y máscaras; en PSB el largo de capas es de 8 bytes) y por último los
  datos de imagen: compresión (2 bytes): 0 = crudo → `canales × alto × ancho × profundidad/8`; 1 = RLE
  → tabla de `canales × alto` contadores (2 bytes; 4 en PSB) cuya suma es el tamaño.
- El tamaño es calculable de forma exacta. Reparar: la imagen compuesta final es independiente de las
  capas; si las capas están rotas, extraer solo la compuesta.
- **Dificultad:** baja. **Impacto:** bajo.

### 5.8 WebP, GIF, BMP

- **Ya implementados** y bien (`tam_riff`, `tam_gif`, `tam_bmp`). GIF truncado: Pillow entrega los
  cuadros completos anteriores.

---

## 6. Video

### 6.1 Por qué un MP4/MOV queda sin índice

- La cámara escribe los datos (`mdat`) mientras graba y **al parar** escribe el índice (`moov`) y
  corrige el tamaño del `mdat` [V]. Si se corta la energía o se saca la tarjeta: `ftyp` + `mdat` con
  tamaño 0 o falso y **sin `moov`**. `tam_mp4` lo detecta ("tamaño sin declarar" / "falta el índice")
  pero hoy no se hace nada con ello. Al hacer carving, un archivo así debe extenderse hasta el
  siguiente inicio de archivo o el fin de la zona escrita, no descartarse.
- Lo que hay en `moov/trak/mdia/minf/stbl` y hay que reconstruir [C]:

  | Tabla | Contenido |
  |---|---|
  | `stsd` | Códec y su configuración (`avcC` con SPS/PPS, `hvcC` con VPS/SPS/PPS, `esds` AAC) |
  | `stts` | Duración de cada muestra |
  | `ctts` | Desfase de presentación (cuadros B) |
  | `stss` | Cuadros clave |
  | `stsc` | Muestras por trozo |
  | `stsz` | Tamaño de cada muestra |
  | `stco`/`co64` | Posición de cada trozo |

### 6.2 Técnica untrunc: reconstruir el índice leyendo el flujo

- **Qué hace [V]:** repara mp4/m4v/mov/3gp truncados usando un video sano **de la misma cámara** como
  referencia; sin él "las posibilidades son escasas". El fork de anthwlock añade: saltar bytes
  desconocidos, tolerar longitudes de átomo inválidas, archivos de más de 2 GB, soporte genérico de
  pistas con trozos de ancho fijo (`twos`/`sowt`, es decir, PCM), GoPro y Sony XAVC, Canon HEVC usando
  los índices de muestras `repi` embebidos, y estirar el video para igualar la duración del audio.
- **Opciones relevantes [V]** (`src/main.cpp`): `-s` avanzar por secuencias desconocidas, `-st`
  tamaño de paso, `-k` conservar lo desconocido, `-sm` buscar `mdat` aunque no haya estructura mp4,
  `-dyn` estadísticas dinámicas, `-sv` estirar video a la duración del audio (beta), `-rsv-ben`
  recuperación de archivos RSV de Sony, `-noctts` no restaurar `ctts`, `-lsm` hallar todos los
  `mdat`/`moov`, `-u <mdat> <moov>` unir fragmentos, `-range A:B` rango de datos crudos.
- **Cómo funciona por dentro [C]** (el README no lo explica):
  1. De la referencia se saca `stsd` (códec + SPS/PPS) y el **patrón** de cómo se alternan las pistas
     (cuántos cuadros de video por trozo, cuánto audio después, pistas de telemetría).
  2. Se recorre el `mdat` roto decidiendo, en cada posición, **de qué pista es la muestra y cuánto
     mide**:
     - **H.264 (`avc1`)**: cada unidad NAL lleva delante su longitud en 4 bytes (orden grande). Byte de
       cabecera: bit 7 debe ser 0; `tipo = byte & 0x1F`: 1 corte normal, 5 corte IDR (cuadro clave),
       6 SEI, 7 SPS, 8 PPS, 9 delimitador. Una muestra son varias NAL; **empieza un cuadro nuevo**
       cuando hay delimitador (9) o cuando el corte tiene `first_mb_in_slice = 0`, es decir, el
       **bit más alto del byte siguiente a la cabecera es 1**.
     - **HEVC (`hvc1`/`hev1`)**: cabecera de 2 bytes; `tipo = (byte0 >> 1) & 0x3F`: 0-9 cortes
       normales, 16-21 puntos de acceso (19/20 IDR, 21 CRA = cuadro clave), 32 VPS, 33 SPS, 34 PPS,
       35 delimitador, 39/40 SEI. Cuadro nuevo cuando `first_slice_segment_in_pic_flag` (bit más alto
       del tercer byte) es 1.
     - **PCM (`twos`, `sowt`, `lpcm`)**: sin estructura; el trozo tiene **tamaño fijo** conocido por la
       referencia (o es lo que hay entre el fin de un grupo de cuadros y el siguiente prefijo NAL
       válido).
     - **AAC (`mp4a`)**: los cuadros no llevan cabecera de sincronía dentro de un MP4. untrunc los
       delimita intentando decodificarlos y con estadísticas de los primeros bytes aprendidas de la
       referencia. Es lo más difícil de replicar.
  3. Con la lista (pista, posición, tamaño, clave) se escriben `stsz`, `stco`, `stsc`, `stss`, `stts`
     (duración constante) y un `moov` nuevo.
- **Validador de prefijo NAL (núcleo de todo lo de video):**
  ```
  def cadena_nal(d, p, fin, hevc):
      n = 0
      while p + 5 <= fin:
          L = u32be(d, p)
          if L < 2 or L > 8_000_000 or p + 4 + L > fin: break
          b = d[p+4]
          if b & 0x80: break                       # bit prohibido
          t = (b >> 1) & 0x3F if hevc else b & 0x1F
          if t not in TIPOS_VALIDOS: break
          yield (p, L, t, es_inicio_de_cuadro(d, p, hevc)); p += 4 + L; n += 1
  ```
- **Fuentes:** https://github.com/anthwlock/untrunc [V],
  https://raw.githubusercontent.com/anthwlock/untrunc/master/src/main.cpp [V],
  https://github.com/ponchio/untrunc [V]

### 6.3 Nuestra versión: extraer flujos elementales y dejar que ffmpeg monte [P]

- **Problema:** escribir un `moov` a mano (con `ctts` correcto para cuadros B) es laborioso y frágil.
- **Cómo:** el método de recover_mp4 [V por guías]: extraer el video a un flujo crudo, el audio
  aparte, y **remontar con ffmpeg**:
  1. Recorrer el `mdat` con `cadena_nal`. Para cada NAL de video escribir `00 00 00 01` + NAL
     (formato "Annex B") en `video.h264` / `video.h265`. Anteponer SPS/PPS (y VPS) una vez.
  2. Lo que queda entre grupos de NAL: si la referencia dice PCM → concatenar a un WAV con la
     cabecera adecuada (frecuencia, canales, bits; `twos` es orden grande → invertir bytes).
     Si es telemetría (GoPro `gpmd`, Sony `rtmd`) → descartar.
  3. `ffmpeg -fflags +genpts -r <fps> -i video.h264 -i audio.wav -c copy salida.mp4`
     (orden documentado en guías: `ffmpeg -r 30 -i recovered.h264 -i recovered.aac -bsf:a
     aac_adtstoasc -c:v copy -c:a copy recovered.mp4`).
  4. Validar el resultado (sección 7).
- **De dónde sacar SPS/PPS (en orden):**
  1. dentro del propio flujo (NAL 7/8, o 32/33/34 en HEVC): algunas cámaras los repiten en cada cuadro
     clave;
  2. **otro video sano de la misma tarjeta** grabado en el mismo modo (donante automático: leer su
     `avcC`/`hvcC`). `avcC`: versión, perfil, compatibilidad, nivel, `0xFC | (bytes_longitud−1)`,
     `0xE0 | nº SPS`, [2 bytes largo + SPS]..., nº PPS, [2 bytes largo + PPS]...;
  3. un `moov` huérfano (3.6);
  4. referencia que aporte el usuario (`referencia` de `reparar_video`);
  5. diccionario de parámetros comunes probados uno a uno (6.11).
- **Audio AAC sin referencia:** primera versión: entregar **video sin audio** como `PARCIAL` y decirlo.
  Segunda versión: aprender de un donante los 2-3 primeros bytes típicos de cuadro AAC y su tamaño
  medio para partir los trozos; envolver cada cuadro en cabecera ADTS de 7 bytes y que ffmpeg valide.
- **Dificultad:** media-alta. **Impacto:** **muy alto**: es el fallo más frecuente y más doloroso en
  video (grabación interrumpida) y hoy termina en "falta el índice".
- **Factible:** sí: Python puro para el recorrido (rápido: solo se leen 5 bytes por NAL) + ffmpeg.
- **Fuentes:** https://www.videohelp.com/software/recover-mp4-to-h264 [V por resumen de buscador];
  https://tehnoblog.org/video-repair-guide-corrupted-mp4-avi-h264-file-fix/amp [ídem]

### 6.4 Archivos de recuperación propios de las cámaras

- **Sony `.RSV` [V parcial]:** grabación interrumpida; contiene video y audio pero **le falta el
  contenedor MP4**. Guías: renombrar a `.mp4` y usar untrunc con una referencia de la misma cámara y
  el mismo modo, activando `-s`; untrunc tiene además un modo específico `-rsv-ben`. Existe una
  herramienta gratuita que reconstruye el contenedor leyendo el archivo en local. **No encontré
  documentación pública de la estructura interna del RSV**; tratarlo con 6.3 (XAVC S: H.264/HEVC +
  PCM, con pista de metadatos por cuadro que hay que saltar) y afinarlo con muestras reales. La propia
  cámara puede repararlo ("recuperar base de datos de imágenes") si la tarjeta vuelve a ella: dato útil
  para el usuario, pero **solo sobre una copia**, nunca sobre la tarjeta original dañada.
- **DJI [V]** (djifix): tres patrones: (1) el `mdat` exterior contiene **otro MP4 completo** (`ftyp`,
  `moov`, `mdat` nuevos) → saltar cabeceras exteriores y copiar el resto; (2) sin estructura MP4, solo
  NAL H.264 con tamaño de 4 bytes delante; (3) cabecera válida y cola dañada por no finalizar.
  Solo recupera **video** (sin audio). Pide un "código de formato de video" y si no reproduce hay que
  probar otro: **[deducción mía]** es la elección de SPS/PPS de una tabla por resolución/fps, lo que
  confirma que esos flujos no los llevan dentro. Los últimos segundos antes del corte pueden no haber
  llegado nunca a la tarjeta. Archivos todo-ceros o todo-0xFF son irrecuperables.
- **GoPro [C]:** `mdat` primero, `moov` al final; pista de telemetría `gpmd`; archivo de baja `LRV` y
  miniatura `THM` grabados a la vez (intercalado, 3.5). **Si el `MP4` está perdido pero el `LRV`
  sobrevive, el `LRV` es un MP4 normal de baja resolución: entregarlo como `PARCIAL`** ("copia de baja
  calidad de este video").
- **Canon [V parcial]:** en grabaciones HEVC hay índices de muestras `repi` embebidos que untrunc usa.
  No investigué su formato.
- **Dificultad:** media (reusa 6.3). **Impacto:** alto. **Factible:** sí.
- **Fuentes:** https://djifix.live555.com/ [V];
  https://www.cined.com/rsv-repair-by-ottomatic-introduced-free-recovery-tool-for-sony-rsv-files/ [V];
  https://4ddig.tenorshare.com/video-error/repair-rsv-file.html [resumen de buscador, comercial]

### 6.5 `mdat` fragmentado y `moov` en espacio libre

Ver 3.5 (reensamblado guiado por el índice) y 3.6 (`moov` huérfano). Sin `moov` y fragmentado: usar
`cadena_nal` como prueba de continuidad entre clusters: al final del cluster `c` la NAL en curso tiene
`R` bytes pendientes; en el cluster candidato, en la posición `R` debe empezar un prefijo válido y
encadenar al menos 2-3 NAL. Es un validador fuerte (los 4 bytes de longitud casi siempre empiezan por
`00 00` o `00 0x`).

### 6.6 MP4 fragmentado (fMP4) [C]

- Estructura: `ftyp`, `moov` (con `mvex`, sin tablas de muestras), luego pares **`moof` + `mdat`**;
  cada `moof` lleva `tfhd`/`trun` con tamaños y duraciones de **sus** muestras.
- Ventaja: un corte solo pierde el último fragmento. ffmpeg lo lee truncado sin ayuda. Si falta el
  `moov` inicial: donante (misma app/cámara) + los `moof` propios.
- Carving: `tam_mp4` ya acepta `moof`. Tras un sector malo, **resincronizar** buscando el siguiente
  `moof` (tamaño plausible + hijo `mfhd`) en vez de cortar.
- Lo producen grabadores de pantalla, algunas apps de móvil, cámaras de vigilancia.
- **Dificultad:** baja. **Impacto:** medio.

### 6.7 AVI [C]

- Estructura: `RIFF 'AVI '` → `LIST hdrl` (`avih` de 56 bytes: microsegundos por cuadro +0, total de
  cuadros +16, flujos +24, ancho +32, alto +36; por flujo `LIST strl` con `strh`: tipo `vids`/`auds`,
  códec, escala +20, tasa +24, largo +32; y `strf`) → `LIST movi` (bloques `00dc` video comprimido,
  `00db` sin comprimir, `01wb` audio, `ix00` índices; cada uno: 4 letras, tamaño en orden pequeño,
  datos, relleno a par) → `idx1` (entradas de 16 bytes: id, banderas con `0x10` = cuadro clave,
  desplazamiento relativo a `movi` o absoluto según el grabador, tamaño).
- OpenDML: superíndice `indx` en `strl`, índices `ix##` dentro de `movi`, segmentos `RIFF 'AVIX'`
  (**ya medidos**), total real de cuadros en `dmlh`.
- **Reconstrucción cuando falta `idx1` o hay daño:**
  1. Primero lo barato: `ffmpeg -i roto.avi -c copy nuevo.avi` (ffmpeg recorre los bloques si no hay
     índice).
  2. Si ffmpeg se pierde (sector malo en medio): recorrido propio de `movi` aceptando ids
     `\d\d(dc|db|wb|pc)`, `ix\d\d`, `JUNK`, `LIST rec `; ante un id inválido, **buscar hacia delante** el
     siguiente id plausible con tamaño sensato (en MJPEG: `00dc` + tamaño + `FF D8`); reescribir `idx1`,
     tamaños de `RIFF` y `movi`, `avih.total` y `strh.largo`.
  3. MJPEG (nuestro caso Nikon): cada cuadro es un JPEG independiente → **validación cuadro a cuadro**
     exacta y, en el peor caso, rescatar los cuadros `FF D8…FF D9` y remontar
     (`ffmpeg -f mjpeg -r fps -i cuadros.mjpeg -c copy`), más el audio PCM de los bloques `01wb`.
- **Dificultad:** baja-media. **Impacto:** medio (cámaras compactas antiguas). **Factible:** sí.

### 6.8 MKV / WebM [C]

- Identificadores EBML: cabecera `1A45DFA3`, segmento `18538067`, índice de búsqueda `114D9B74`, info
  `1549A966`, pistas `1654AE6B`, **cluster `1F43B675`**, puntos de acceso `1C53BB6B`; dentro del
  cluster: marca de tiempo `E7`, bloque simple `A3`, grupo `A0`.
- Los clusters son autocontenidos y llevan su tiempo → **resincronizar** buscando `1F 43 B6 75` con
  tamaño plausible seguido de `E7`. Un MKV truncado se reproduce; `ffmpeg -i x.mkv -c copy y.mkv`
  regenera los puntos de acceso. Si se perdió la cabecera (pistas), hace falta donante del mismo
  origen. `tam_mkv` con tamaño desconocido ya avanza por elementos de nivel 1; añadir la búsqueda de
  resincronía para saltar daños.
- **Dificultad:** baja. **Impacto:** bajo en cámaras (OBS, capturadoras, Blackmagic no).

### 6.9 MTS / M2TS / TS [C]

- Paquetes de 188 bytes (TS) o 192 (M2TS: 4 bytes de marca de tiempo delante); byte de sincronía
  `0x47`; identificador de flujo de 13 bits; **contador de continuidad de 4 bits por flujo**; tabla de
  programas en el flujo 0; reloj de referencia (PCR) creciente.
- Es el formato **más robusto**: no hay índice que perder; cualquier trozo se reproduce.
- **Mejoras a `_tam_ts`:**
  1. **Resincronía**: al perder el 0x47 no cortar; buscar en los siguientes N KiB un desplazamiento
     donde haya 5 sincronías seguidas a 188/192 y continuar. Contar los paquetes perdidos.
  2. Cortar solo si tras M KiB no hay sincronía o el PCR salta hacia atrás (empieza otro archivo).
- **Carving fragmentado [P]:** el tamaño de cluster no es múltiplo de 188/192, así que la **fase** de
  los 0x47 al inicio de cada cluster es predecible: `fase = (desplaz_en_archivo) mod 192`. El cluster
  que continúa debe tener (a) sincronías en esa fase, (b) contadores de continuidad que siguen por
  cada flujo, (c) PCR siguiente. Validador casi exacto y muy barato.
- **Dificultad:** baja. **Impacto:** medio (videocámaras AVCHD Sony/Panasonic/Canon).

### 6.10 3GP y códecs con estructura fácil [C]

- **3GP:** mismo contenedor que MP4. Video H.263: inicio de imagen `00 00 80..83` (22 bits
  `0000 0000 0000 0000 1000 00`). Audio AMR-NB: el primer byte de cada cuadro indica el modo y cada
  modo tiene tamaño fijo (13, 14, 16, 18, 20, 21, 27 o 32 bytes): partición determinista.
- **ProRes** (en MOV): cada cuadro empieza con su tamaño (4 bytes, orden grande) + `icpf`. Trivial de
  reindexar.
- **MJPEG** (en MOV/AVI): cuadros `FF D8…FF D9`.
- **DV:** cuadros de tamaño fijo (120 000 bytes en NTSC, 144 000 en PAL a 25 Mb/s), bloques de 80
  bytes; cabecera de cuadro `1F 07 00`.
- En todos, reindexar es más fácil que en H.264: buena relación impacto/esfuerzo si aparece el caso.

### 6.11 Reparar sin referencia: buscar o generar SPS/PPS

- Buscar NAL 7/8 (H.264) o 32/33/34 (HEVC) en **todo el archivo y en toda la tarjeta** (otros videos
  de la misma cámara y modo los comparten).
- Si no existen en ninguna parte [V por resumen]: se puede construir un diccionario de parámetros de
  codificación habituales a partir de muchos videos, generar cabeceras con ellos y probarlas hasta que
  el decodificador acepte el flujo; se acota antes determinando por análisis del flujo el modo de
  codificación entrópica y se leen los mensajes del decodificador para saber qué parámetro falla. En más
  de 55 000 videos se llegó a cabeceras válidas en una media de **11,3 intentos**.
- **Versión nuestra [P]:** guardar en la app un pequeño diccionario `(marca, modelo, resolución, fps) →
  SPS/PPS` que se **alimenta solo** de cada video sano que la app ve (sin red). Probar candidatos con
  `ffmpeg -v error -i prueba.h264 -frames:v 30 -f null -` y elegir el que decodifica 30 cuadros sin
  errores.
- **Dificultad:** media. **Impacto:** medio-alto como último recurso. **Factible:** sí.
- **Fuente:** https://arxiv.org/abs/2104.14522 [V, solo resumen]

### 6.12 Sincronía audio-video [C][P]

- Tras reconstruir: `dur_video = cuadros / fps`, `dur_audio = muestras / frecuencia`. Si difieren más
  de ~0,1 s hay tramos perdidos en una pista.
- Opciones: (a) si se sabe **dónde** se perdieron datos (posición en el archivo de los huecos/sectores
  malos), insertar silencio o repetir cuadro en ese punto: sincronía correcta en todo el video;
  (b) si no se sabe, estirar el video a la duración del audio (lo que hace `-sv` de untrunc [V]):
  sincronía media correcta, deriva local; (c) dejarlo y avisar.
- Como el audio y el video van **intercalados por tiempo** en el archivo, la posición de cada trozo de
  audio respecto a los cuadros vecinos da el tiempo correcto de cada trozo: usarlo en vez de asumir
  continuidad.
- Informar siempre: "posible desfase de sonido de X s".

---

## 7. Validación y honestidad del resultado

Principio del diseño: `OK` solo si se decodificó. Lo que sigue lo convierte en números.

### 7.1 Cruce con el mapa de sectores malos [P]

- **Lo más barato y más valioso.** Cada archivo recuperado conoce sus tramos en la imagen
  (`VistaCadena._tramos`). Si se cruza con el mapa de 1.1: "este archivo contiene N bytes que no se
  pudieron leer (en las posiciones a, b, c)". Con N > 0 el estado **nunca** es `OK`, aunque
  decodifique (libjpeg es tolerante, y un video con un hueco decodifica "bien" con errores ocultos).
- **Dificultad:** baja. **Impacto:** alto. **Factible:** sí.

### 7.2 Fotos: porcentaje bueno medido [P]

1. **Decodificación estricta** (`LOAD_TRUNCATED_IMAGES = False`, `im.load()`): si pasa y 7.1 está
   limpio → `OK`.
2. Si falla: decodificar en modo tolerante y medir:
   - **Relleno gris**: última fila con varianza > 0; `% = filas_buenas / alto`.
   - **Rotura interna**: fila donde la diferencia con la anterior supera k veces la mediana **y** a
     partir de la cual cambian de golpe la media de color o la estadística de bloques (el ruido de
     desincronización tiene saturación y contraste de bloque anormalmente altos).
   - **Comparación con la miniatura EXIF**: reducir la imagen decodificada al tamaño de la miniatura,
     dividir en una rejilla (p. ej. 8x6) y marcar como mala cada celda cuya diferencia media supere
     un umbral (tras igualar brillo global). `% bueno = celdas buenas / total`. Detecta también el
     cambio de color (4.3) que la decodificación sola no ve. Si no hay miniatura, usar la previa MPF.
3. Estado: `OK` = estricto + sin sectores malos + (si hay miniatura) ≥ 98 % de celdas buenas.
   `PARCIAL` con el porcentaje y el motivo. `FALLO` si < ~10 % o no abre.
- Advertencia: la miniatura puede no corresponder (fotos editadas, giradas por software). Si la
  correlación global es baja incluso en la parte alta de la imagen, ignorar este criterio.
- **Dificultad:** baja-media. **Impacto:** alto. **Factible:** sí, Pillow (`ImageStat`, `ImageChops`).

### 7.3 Video: errores por cuadro y cuadros "muertos"

- **Solo tenemos `ffmpeg`** (el paquete `imageio-ffmpeg` no trae `ffprobe`): todo debe salir de
  `ffmpeg` y su salida de errores.
- **Decodificación completa:** `ffmpeg -v error -i f -map 0:v:0 -f null -` y contar líneas de error;
  con `-progress pipe:1` se obtiene el número de cuadros decodificados. Comparar con los esperados
  (`stsz` del índice, o duración × fps).
  - `-err_detect explode` aborta al primer error (útil para saber **dónde** empieza el daño) [V].
  - Otros indicadores verificados [V]: `-err_detect crccheck|bitstream|buffer|careful|compliant|
    aggressive|ignore_err`, `-ec guess_mvs|deblock|favor_inter` (ocultación de errores),
    `-flags +output_corrupt` (entregar cuadros dañados), `-flags2 +showall`.
  - Métrica: `% cuadros sin error = 1 − cuadros_con_error / cuadros_totales`; los mensajes de
    ocultación ("concealing ... errors") cuentan como cuadro dañado [C: el texto exacto depende del
    códec; clasificar por patrones y contar cuadros distintos].
- **Rápido para tarjetas con muchos videos [C]:** decodificar solo cuadros clave
  (`-skip_frame nokey`) como primera criba y dejar la completa para "comprobar a fondo".
- **Cuadros grises/verdes/congelados:** sacar 1 de cada N cuadros a 160 px en gris por tubería
  (`-vf "select=not(mod(n\,N)),scale=160:-1" -f rawvideo -pix_fmt gray -`) y calcular en Python:
  desviación típica < 2 (cuadro liso: gris = falta referencia; verde = datos a cero en YUV), cuadro
  idéntico al anterior (congelado por ocultación). ffmpeg tiene además filtros `blackdetect`,
  `freezedetect` y `signalstats` [C] que hacen parte de esto sin Python.
- **Audio:** `-map 0:a:0 -f null -` y contar errores; comprobar duración frente al video (6.12).
- Estado: `OK` = 100 % de cuadros decodificados sin error, duración coherente, sin sectores malos.
  `PARCIAL` = "se ven bien X de Y segundos; dañado entre mm:ss y mm:ss". Nunca `OK` solo porque el
  contenedor abre.
- **Dificultad:** media. **Impacto:** alto. **Factible:** sí.
- **Fuente:** https://ffmpeg.org/ffmpeg-codecs.html [V]

### 7.4 Entropía y relleno [C]

- Entropía de Shannon por bloque de 4 KiB (`Counter` sobre bytes): datos comprimidos ≈ 7,9 bits/byte.
  Dentro de la zona de datos de un JPEG/RAW/video, un bloque con entropía baja o todo 00/FF es un
  **agujero** (sector no leído, cluster borrado, tarjeta falsa). Reportar "N bloques vacíos dentro del
  archivo". Sirve donde no hay decodificador (RAW, HEIC sin soporte).
- PhotoRec usa una idea emparentada (índice de coincidencia) para separar texto de datos aleatorios [V].
- **Fuente:** https://www.cgsecurity.org/wiki/PhotoRec_Data_Carving [V]

### 7.5 Validación de carving: lo que hacen los demás [V]

- PhotoRec: comprueba el final del JPEG con libjpeg; rechaza por defecto los archivos inválidos
  (opción para conservarlos); tiene un modo de fuerza bruta para JPEG fragmentados "muy costoso en
  CPU"; reconoce que los resultados mejorarían forzando la búsqueda de la posición del fragmento.
  Nuestro diseño (validar siempre, estados con motivo) ya va por delante en honestidad.

---

## 8. Otros

### 8.1 Deduplicación y relaciones padre-hijo [P]

- **Mismo contenido:** hash (BLAKE2b) del archivo final; iguales → uno solo.
- **Hijo dentro de padre:** todo candidato cuyo inicio cae **dentro del rango** de un archivo ya
  validado es un hijo (miniatura EXIF, previa de RAW, cuadro de AVI MJPEG, previa de MOV), no un
  archivo. Hoy se resuelve saltando el AVI entero; generalizarlo con un índice de intervalos. Ofrecer
  "extraer vistas previas" como opción, no por defecto.
- **Misma foto en varias calidades** (previa + original, RAW + JPEG): no son duplicados; agrupar por
  `(fecha EXIF con subsegundos, modelo)` y mostrarlos juntos.
- **Versiones viejas** del mismo archivo en espacio libre: conservar la mayor que valide.
- **Dificultad:** baja. **Impacto:** medio.

### 8.2 Nombres, fechas y orden [C]

- **Fotos:** EXIF `DateTimeOriginal` (0x9003, en el IFD EXIF 0x8769), subsegundos 0x9291, modelo
  0x0110. Pillow: `im.getexif().get_ifd(0x8769)`. Nombre sugerido si el directorio no da el original:
  `AAAAMMDD_HHMMSS_modelo.jpg`.
- **MP4/MOV:** `mvhd` fecha de creación (segundos desde 1904-01-01; muchas cámaras guardan hora local
  aunque la norma diga UTC). **AVI:** bloque `IDIT` en `hdrl`; Nikon añade una lista propia con datos
  de cámara. **MKV:** `DateUTC` (nanosegundos desde 2001-01-01). **MTS:** fecha en los datos de usuario
  del flujo (difícil); usar la del directorio.
- **Directorio:** fecha de modificación de la entrada FAT/exFAT (2.1, 2.3) cuando el cluster inicial o
  el tamaño casan (ya se casa el nombre; añadir la fecha).
- Aplicar la fecha al archivo recuperado con `os.utime` y ordenar la tabla por fecha de captura. La
  numeración original de la cámara (`DSCN0123`) se puede **interpolar** [P]: si dos fotos con nombre
  conocido flanquean a una sin nombre y el orden físico y de fecha coinciden, proponer el número
  intermedio marcándolo como deducido.
- **Dificultad:** baja. **Impacto:** medio-alto para el usuario.

### 8.3 Cifrado y ransomware: qué sí y qué no [C salvo indicación]

- **Sí (parcial):** ransomware que cifra **solo el principio** de cada archivo (o tramos alternos).
  - JPEG: los datos tras la zona cifrada siguen ahí → cabecera donante (4.4, caso "sin SOS" [V]) da la
    parte inferior de la foto; las previas MPF situadas al final pueden estar intactas (4.6).
  - MP4 con `moov` al final: si solo se cifró el inicio, reconstruir `ftyp` + cabecera de `mdat` y casi
    todo el video se recupera; con `moov` al principio (cifrado), aplicar 6.3.
  - Copias sin cifrar: el ransomware suele escribir el archivo cifrado nuevo y borrar el original →
    **carving del espacio libre** puede encontrar originales.
- **No:** archivo cifrado entero con clave desconocida; volumen BitLocker/VeraCrypt sin clave; tarjeta
  SD "adoptada" como almacenamiento interno de Android (cifrada con clave del teléfono).
- **Diagnóstico [P]:** entropía ≈ 8,0 uniforme desde el primer sector, sin ninguna firma en miles de
  clusters → "parece cifrado o borrado de forma segura; no es recuperable sin la clave". No intentar
  nada más ni dar esperanzas.
- **Fuente:** https://www.disktuna.com/jpeg-repair-manual-types-of-jpeg-corruption/ [V]

### 8.4 Advertencias operativas para el usuario [C]

- No aceptar "formatear" ni dejar que Windows "repare" la tarjeta (`chkdsk` reescribe el índice y
  puede trocear archivos en `FOUND.000`). No volver a meter la tarjeta en la cámara. Sacar la imagen
  primero y trabajar siempre sobre ella (ya es regla del diseño).
- Tarjeta que se calienta o tarda: copiar por fases (1.1), no insistir.

### 8.5 TRIM y borrado físico

- **SSD con TRIM [C]:** al borrar o formatear, el sistema avisa al disco de qué bloques quedan libres;
  el disco deja de devolver su contenido (lee ceros) casi de inmediato. **Irrecuperable por software.**
- **Tarjetas SD [V por resumen de buscador, fuentes de laboratorios comerciales]:** la mayoría no
  recibe TRIM en uso normal con FAT32, pero existe la orden de borrado de la tarjeta (CMD38, función
  similar) y **algunas cámaras la envían al formatear** (citado repetidamente para Sony A7): tras eso
  la tarjeta devuelve ceros y no hay nada que hacer. Hay casos documentados de laboratorio con
  formateo en cámara que aplicó ese borrado.
- **Diagnóstico [P]:** si la zona de datos es > 99 % ceros (o 0xFF) y el índice está recién creado →
  "la tarjeta fue borrada físicamente al formatear; no queda nada". Distinguirlo de una tarjeta falsa
  (1.4) y de sectores ilegibles (errores de lectura, no ceros).
- **Fuentes (no abiertas una a una; salieron en la búsqueda):**
  https://datarecovery.com/rd/how-trim-can-make-data-recovery-impossible/ ,
  https://www.gillware.com/digital-forensics/flash-memory-amnesia-resurecting-data-direct-read-nand-memory/

---

## 9. Tabla priorizada: qué implementar primero

Orden por relación impacto/esfuerzo. "Dónde" indica el módulo del contrato.

| # | Técnica | Sección | Impacto | Esfuerzo | Dónde |
|---|---|---|---|---|---|
| 1 | Copia por fases con mapa, reanudable, con salto de zonas malas, límite de tiempo y reconexión | 1.1-1.3 | Muy alto | Medio | `discos.py` |
| 2 | Cruce de cada archivo con el mapa de sectores malos + estados honestos | 7.1 | Alto | Bajo | `recuperacion.py`, `tipos` |
| 3 | Rescate universal de vistas previas embebidas (barrido `FF D8 FF` + la mayor que valide) | 4.6 | Alto | Bajo | `reparar_imagen.py` |
| 4 | exFAT completo: `NoFatChain`, mapa de bits, suma de comprobación, borrados, fechas | 2.3 | Alto | Bajo-medio | `sistema_archivos.py` |
| 5 | Video sin índice: recorrido NAL → flujo crudo + PCM → ffmpeg, con donante automático de SPS/PPS | 6.2, 6.3 | Muy alto | Medio-alto | `reparar_video.py`, `recuperacion.py` |
| 6 | Medición de porcentaje bueno en fotos (relleno gris, rotura, comparación con miniatura) | 7.2 | Alto | Bajo-medio | `diagnostico.py` |
| 7 | Cabecera donante automática entre fotos de la misma tarjeta | 4.4 | Medio-alto | Bajo | `reparar_imagen.py` |
| 8 | Fusión FAT1/FAT2 por entrada + reparación de bit volteado confirmada por contenido | 2.2 | Medio-alto | Bajo-medio | `sistema_archivos.py` |
| 9 | Validación de video por cuadros (errores, cuadros lisos/congelados, duración) | 7.3 | Alto | Medio | `diagnostico.py` |
| 10 | Clasificador de clusters (regla del relleno JPEG, entropía, NAL, TS) | 3.3 | Alto (habilita 11 y 12) | Bajo | `firmas.py` |
| 11 | JPEG fragmentado: punto de rotura por prefijos + carving por hueco | 3.1, 3.2 | Alto | Medio-alto | `recuperacion.py` |
| 12 | Reensamblado de MP4 guiado por el índice (flujos intercalados GoPro/DJI) y `moov` huérfano | 3.5, 3.6 | Muy alto en cámaras de acción | Alto | `recuperacion.py` |
| 13 | Robustez de contenedores: resincronía TS/MTS, AVI sin índice, MKV, `tam_mp4` tolerante a átomos desconocidos | 6.7-6.9 | Medio | Bajo-medio | `firmas.py`, `reparar_video.py` |
| 14 | Firmas y medidores que faltan (RAF, ORF, RW2, PSD), CRC de PNG, fechas/nombres por metadatos, deduplicación padre-hijo | 5.2, 5.6, 5.7, 8.1, 8.2 | Medio | Bajo | `firmas.py`, `recuperacion.py` |
| 15 | Diagnósticos de "no hay nada que hacer": tarjeta falsa, borrado físico, cifrado | 1.4, 8.3, 8.5 | Medio (honestidad) | Bajo | `diagnostico.py` |

Después de estos 15, por orden: pseudo-decodificador JPEG y corrección de desplazamiento/color (4.1,
4.3), barrido de MFT en NTFS (2.4), diccionario de SPS/PPS (6.11), partición de audio AAC (6.3),
SmartCarving en paralelo (3.4), fragmentos JPEG huérfanos (4.5).

Dependencias: 2 necesita 1; 11 necesita 10; 12 necesita el validador NAL de 5; 6 y 9 alimentan los
estados de todo lo demás.

---

## 10. Lo que nadie puede recuperar

Hay que decirlo al usuario con estas palabras llanas, sin rodeos:

1. **Datos sobrescritos.** Si se siguió grabando encima, lo anterior ya no existe. No hay "capas"
   recuperables en memoria flash ni en discos modernos.
2. **Borrado físico (TRIM / borrado de tarjeta).** SSD tras borrar o formatear; tarjetas formateadas
   por cámaras que envían la orden de borrado; formateo completo (no rápido) de Windows, que escribe
   ceros; "formateo con sobrescritura" de la utilidad oficial de tarjetas SD. Se leen ceros: no queda
   nada que analizar.
3. **Lo que nunca llegó a escribirse.** Los últimos segundos de un video cuando se cortó la energía
   (estaban en la memoria de la cámara); lo "grabado" más allá de la capacidad real en una tarjeta
   falsa.
4. **Cifrado sin la clave.** Ransomware que cifra el archivo entero, volúmenes cifrados, tarjeta
   adoptada por Android.
5. **Sectores que el dispositivo no devuelve.** Por software solo se puede reintentar. Si el
   controlador de la tarjeta ha muerto (no aparece, tamaño 0, o tamaño absurdo), solo un laboratorio
   con lectura directa del chip puede intentarlo, y no siempre.
6. **Calidad perdida.** Una vista previa rescatada no vuelve a ser el original; un JPEG con un tramo
   destruido no recupera esa franja; un video al que le faltan cuadros clave tiene tramos que no se
   ven. Se entrega lo que hay y se dice cuánto es.
7. **Video muy fragmentado sin índice y sin estructura reconocible.** Flujos intercalados cuyo `moov`
   no aparece y cuyo códec no permite reconocer cuadros (audio AAC suelto, códecs propietarios): se
   puede salvar el video y perder el audio, o nada.
8. **Certeza absoluta.** Sin decodificador para un formato (RAW, HEIC si ffmpeg no lo soporta) solo se
   puede afirmar "la estructura está completa". Eso debe mostrarse como tal, no como `OK` pleno.

Regla final: ante la duda, `PARCIAL` con el motivo. Un `OK` falso es peor que un `FALLO` honesto.
