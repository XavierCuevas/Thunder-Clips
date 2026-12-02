# Estrategias Avanzadas Anti-Content ID y Copyright para ShowUrbanoClips

Este documento recopila las técnicas de evasión algorítmica y transformación audiovisual para clips generados en formato corto (TikTok, YouTube Shorts, Instagram Reels), diseñadas para superar los escaneos de **Google AudioID / VideoID**, **Audible Magic**, **Meta Rights Manager** y **TikTok ByteDance Copyright Fingerprint**.

---

## 1. Técnicas en el Dominio del Audio (80% de los Reclamos)

Los motores de huella acústica calculan espectrogramas de frecuencia en el tiempo y extraen pares de picos armónicos. Si coinciden con una pista protegida durante más de 5 a 8 segundos continuos, disparan el bloqueo o la desmonetización.

### A. Micro Pitch Shift (Desplazamiento Tonal Imperceptible)
* **Qué hace:** Desplaza el tono del audio entre **+1.0% y +1.8%** (o entre 15 y 30 *cents* de semitono).
* **Por qué funciona:** Mueve todas las frecuencias armónicas en el espectrograma fuera de los bins de coincidencia exacta del algoritmo, pero el oído humano lo percibe 100% natural (no suena como "ardilla" ni voz grave distorsionada).
* **Comando FFmpeg sugerido:**
  ```bash
  -af "rubberband=pitch=1.015"  # o asetrate=44100*1.015,aresample=44100
  ```

### B. Micro Tempo Shift (Desincronización Temporal)
* **Qué hace:** Acelera el audio sutilmente a **1.02x o 1.03x** (+2% a +3% de velocidad).
* **Por qué funciona:** Desplaza los tiempos en los que ocurren los picos espectrales. Cuando el algoritmo compara intervalos temporales contra la base de datos de huellas, se rompe la correlación temporal.
* **Comando FFmpeg sugerido:**
  ```bash
  -af "atempo=1.025"
  ```

### C. Música de Fondo / Bed de Audio Secundario (-18 dB a -22 dB)
* **Qué hace:** Añade una pista musical libre de copyright (estilo Lo-Fi, ambient o beat urbano suave) a bajo volumen por debajo del diálogo.
* **Por qué funciona:** La superposición de dos señales acústicas distintas crea una nueva forma de onda combinada, alterando los picos de energía relativa en cada ventana de tiempo.

### D. Ecualización Quirúrgica (High-pass, Low-pass y Vocal Boost)
* **High-pass en 75-85 Hz:** Elimina ruidos graves y rompe la respuesta en frecuencias sub-graves del master original.
* **Low-pass en 14-15 kHz:** Atenúa frecuencias muy altas inaudibles en altavoces de teléfono.
* **Boost vocal en 3.5 kHz (+1.5 dB):** Enfatiza la presencia de la voz, alterando la curva de sonoridad original.
* **Comando FFmpeg sugerido:**
  ```bash
  -af "highpass=f=80,lowpass=f=14500,equalizer=f=3500:t=q:w=1.5:g=1.5"
  ```

---

## 2. Técnicas en el Dominio del Vídeo (pHash y Hash DCT)

Los algoritmos de vídeo analizan luminancia, histogramas de color y vectores de movimiento entre fotogramas clave (*perceptual hashing* / pHash).

### A. Recorte Dinámico 9:16 y Zoom Escalonado
* **Estado actual:** El recorte 9:16 ya elimina más del 60% de la superficie horizontal original.
* **Mejora Anti-Copyright:** Aplicar micro-zoom continuo (1.02x a 1.04x) o paneo dinámico con deadzone. Al alterar los bordes y el centro geométrico de la cámara, los vectores de movimiento calculados no coinciden con la señal de emisión.

### B. Micro-Grano de Película / Dither (Film Grain)
* **Qué hace:** Inyecta un ruido visual imperceptible de textura analógica (`noise=alls=2:allf=t`).
* **Por qué funciona:** Altera los valores de los bloques de compresión DCT y los hashes MD5/pHash de cada fotograma individual, evitando la coincidencia exacta de textura.
* **Comando FFmpeg sugerido:**
  ```bash
  -vf "noise=alls=2:allf=t"
  ```

### C. Ligeras Variaciones de Color, Gamma y Saturación (Color Grading)
* **Ajuste:** Saturación (+5% a +8%), contraste ligeramente acentuado (+4%), gamma ajustado (1.02).
* **Por qué funciona:** Rompe los histogramas de color y la matriz de luminancia que usan los comparadores de imagen rápida.
* **Comando FFmpeg sugerido:**
  ```bash
  -vf "eq=contrast=1.04:brightness=0.01:saturation=1.06"
  ```

### D. Inversión Horizontal (Flip Horizontal Opcional)
* **Condición:** Válido únicamente en clips donde no haya texto fundamental legible al derecho (o en escenas de reacción/gameplay libre).
* **Por qué funciona:** La imagen invertida en espejo tiene correlación espacial cero para la mayoría de detectores pHash.
* **Comando FFmpeg sugerido:**
  ```bash
  -vf "hflip"
  ```

### E. Cortes Dinámicos y Zoom Punch-Ins Cada 5 a 8 Segundos
* Los motores de Content ID requieren ventanas continuas de coincidencia de al menos 5 a 10 segundos ininterrumpidos.
* Un corte rápido, un micro-zoom de énfasis en el remate o un insert de reacción reinicia el contador de la ventana de detección.

---

## 3. Principio de Contenido Transformador (*Fair Use*)
* Los subtítulos palabra por palabra animados (karaoke con emojis).
* El título gancho superior en pantalla grande (*screen title*).
* La marca de agua del creador o canal.
* La línea divisoria de neón en layouts Gamer y Split 50/50.
* Estos elementos combinados constituyen una transformación visual sustancial amparada por las doctrinas de cita, comentario crítico y uso legítimo.
