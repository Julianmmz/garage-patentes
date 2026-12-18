# Control de patentes para un garage

Un sistema que lee las patentes de los autos que entran y salen de un garage y
**cruza cada estadía con lo que se cargó en la caja**. Al final del turno muestra
qué autos salieron sin pagar, a cuáles se les cobró de menos y en qué momentos
la cámara estuvo tapada, siempre con la foto que lo respalda.

La idea es que el dueño no dependa solo de lo que anota el sereno: las cámaras
llevan una cuenta independiente y el sistema marca dónde no coincide con la caja.

![Panel del turno](docs/panel.png)

## Cómo funciona

```
cámara entrada ─┐  (RTSP en vivo, video o fotos)                                      ┌─ cobros (caja / CSV / API)
                ├─► detector YOLOv9 ─► OCR ─► votación ─► pasadas ─┐
cámara salida ──┘   (dónde está la patente)  (entre cuadros)       ├─► conciliación ─► panel + alertas
                                                                    │
                         salud de la cámara (cortes, tapada) ───────┘─ abonados
```

1. **Detección**: [`open-image-models`](https://github.com/ankandrew/open-image-models)
   (YOLOv9 en ONNX) encuentra la patente en el cuadro.
2. **Lectura**: [`fast-plate-ocr`](https://github.com/ankandrew/fast-plate-ocr) lee los
   caracteres y devuelve una confianza por carácter. Los dos modelos corren en CPU.
3. **Reglas argentinas**: cada posición del formato es solo letra o solo número
   (`ABC123` viejo, `AB123CD` Mercosur), así que un `0` donde va una letra se corrige a `O`.
   Ver [`app/patentes.py`](app/patentes.py).
4. **Votación entre cuadros**: la cámara ve el mismo auto en varios cuadros. Se vota
   carácter por carácter, pesado por la confianza, y un error suelto en un cuadro borroso
   se cancela. Ver [`app/pasadas.py`](app/pasadas.py).
5. **Salud de la cámara**: un cuadro casi negro o sin contraste cuenta como cámara
   tapada, y un hueco sin imágenes como corte de señal. En vivo, el corte aparece en
   el panel mientras está pasando, no recién cuando la cámara vuelve.
6. **Conciliación**: arma las estadías (entrada + salida), calcula la tarifa y la compara
   con los cobros. Ver [`app/conciliacion.py`](app/conciliacion.py).

### Alertas

| Alerta | Gravedad | Qué significa |
|---|---|---|
| Salió sin cobro | alta | Un cliente salió y no hay ningún cobro cargado para su patente |
| Se cobró de menos | alta | El cobro es menor que la tarifa por el tiempo que estuvo |
| Sin salida y cámara cortada | alta | Entró, no hay salida, y la cámara de salida estuvo tapada en el medio |
| Corte de cámara | alta | Cámara tapada, a oscuras o sin mandar imágenes |
| Abono vencido | media | Un abonado con el abono vencido se cobra como cliente |
| Lectura dudosa | media | La confianza del OCR es baja: hay que mirar la foto |
| Salida sin entrada | media | Pudo entrar antes del período, o la cámara de entrada no lo leyó |
| Cobro sin vehículo | baja | Hay un cobro que no coincide con ningún auto (¿patente mal tipeada?) |

Para no generar falsas alarmas por errores de lectura o de tipeo, dos patentes que
difieren en un carácter parecido (`O`/`D`, `G`/`C`, `8`/`B`...) se consideran el mismo
auto, y se deja una nota para revisar.

**El sistema no acusa a nadie por su cuenta.** El OCR se equivoca, sobre todo de
noche. Cada alerta muestra la foto y el recorte de la patente para que una persona
confirme antes de sacar conclusiones.

## Probarlo

Con Python 3.11 o más nuevo:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m app.cli demo
```

Abrir <http://localhost:8000> y entrar con la clave que se muestra en la terminal al
final del proceso: el usuario `demo` es dueño y el usuario `encargado`, encargado. Para fijar la clave, usar `GARAGE_DEMO_CLAVE`.
La primera vez se descargan los modelos (unos 13 MB).
Los porcentajes de confianza pueden variar un poco entre máquinas. Por eso alguna
lectura que está justo en el límite puede aparecer o no como "lectura dudosa".

Con Docker:

```bash
docker build -t garage-patentes . && docker run -p 8000:8000 garage-patentes
```

### El turno simulado

No hay videos públicos de un garage argentino, así que el demo
([`demo/generar_demo.py`](demo/generar_demo.py)) genera un turno de noche de 20:00 a
08:00. Toma una foto real de un auto, le tapa la patente original y le pega una patente
argentina dibujada, con ruido, desenfoque y poca luz distintos en cada cuadro. Las
imágenes generadas pasan por los modelos reales de detección y OCR. Lo único inventado
es el escenario.

| Patente | Entra | Sale | Caso |
|---|---|---|---|
| JKL983 | — | 20:05 | Entró antes del turno. El OCR la lee mal de noche (TKL983) y queda para revisar |
| AA555ZZ | 20:01 | 07:58 | Vehículo del garage |
| AF482KJ | 20:12 | 22:47 | Cobro correcto |
| HGT872 | 20:30 | 06:55 | Abonado mensual |
| AE905BS | 21:05 | 21:58 | Cobro correcto |
| **KPQ318** | 21:40 | 23:15 | **Sale sin cobro** |
| **AD771PR** | 22:20 | 03:02 | **Se cobró de menos** (4 h 42 min, se cargó 1 h) |
| OIL150 | 23:05 | 00:20 | Lectura difícil: la entrada se lee DIL150 y se empareja igual |
| AC310TG | 23:50 | 01:10 | Error de tipeo en la caja (AC310TC): se asocia con nota |
| **GHJ459** | 01:30 | 03:25 | **Sale con la cámara de salida tapada**, sin cobro |
| AG602LM | 04:10 | 05:05 | Cobro correcto |
| **MNB204** | 05:40 | 07:30 | **Abono vencido** y sin cobro |
| AB123CD | 06:10 | — | Sigue adentro al cierre |

![Línea de tiempo](docs/linea_de_tiempo.png)

## Cámaras en vivo (RTSP)

Casi todas las cámaras IP transmiten por RTSP. Para leerlas en vivo:

```bash
export GARAGE_RTSP_ENTRADA='rtsp://usuario:clave@192.168.0.10:554/stream1'
export GARAGE_RTSP_SALIDA='rtsp://usuario:clave@192.168.0.11:554/stream1'
python -m app.cli usuario crear dueno    # la primera vez: pide una clave
python -m app.cli vivo --panel
```

También se pueden pasar con `--entrada` y `--salida`. Con las variables de entorno, la
clave no queda en el historial de la terminal. En los logs, la clave aparece como `***`.

- **Cada cámara se lee en su propio hilo, que guarda solo el último cuadro.** Si el
  análisis se atrasa, se saltean cuadros en lugar de acumular demora. Se analizan
  2 cuadros por segundo, que alcanzan para un auto que entra despacio.
- **Si la cámara se corta, se reconecta sola.** Reintenta cada 1, 2, 4... hasta 10
  segundos. Si estuvo más de un minuto sin imágenes, el corte queda registrado.
- **El panel muestra el estado de cada cámara** (en vivo, sin señal o tapada) y se
  actualiza solo. Si una cámara está cortada, la alerta aparece en el momento, y los
  autos que entran durante el corte quedan marcados para verificar.
- **Las cámaras se leen por TCP**: por UDP se pierden paquetes y llegan cuadros rotos.
  La cámara tiene que mandar un cuadro completo (keyframe) cada 1 o 2 segundos. Casi
  todas lo hacen de fábrica; si no, se configura como "intervalo de I-frame" o "GOP".

La ruta del stream (`/stream1`, `/h264/ch1/main/av_stream`, etc.) depende de la marca;
suele estar en el manual o en la configuración web de la cámara.

### Probarlo sin cámaras

Con [mediamtx](https://github.com/bluenviron/mediamtx) como servidor RTSP y `ffmpeg`
transmitiendo un video generado, el sistema se comporta igual que con una cámara real:

```bash
python -m demo.video_demo demo/data/entrada.mp4 AF482KJ KPQ318 OIL150
docker run -d --rm --network host bluenviron/mediamtx
ffmpeg -re -stream_loop -1 -i demo/data/entrada.mp4 -c:v libx264 -preset ultrafast \
       -tune zerolatency -g 10 -f rtsp rtsp://localhost:8554/entrada
python -m app.cli vivo --entrada rtsp://localhost:8554/entrada --panel
```

Si cortás `ffmpeg`, en unos 15 segundos el panel muestra la cámara sin señal, y al
volver a lanzarlo se reconecta sola.

Con Docker, la base y las fotos van en un volumen para que no se pierdan:

```bash
docker run -it --rm -v garage-datos:/app/data garage-patentes python -m app.cli usuario crear dueno
docker run -p 8000:8000 -v garage-datos:/app/data \
  -e GARAGE_RTSP_ENTRADA -e GARAGE_RTSP_SALIDA \
  garage-patentes python -m app.cli vivo --panel
```

## Usarlo con datos propios

```bash
# Fotos de las cámaras: <carpeta>/entrada/2026-12-16T21-05-00_0.jpg y <carpeta>/salida/...
python -m app.cli procesar --carpeta /ruta/a/cuadros

# O un video, indicando cámara y hora de inicio
python -m app.cli procesar --video entrada.mp4 --camara entrada --inicio 2026-12-16T20:00

# Cobros (hora, patente, monto, medio, operador) y abonados (patente, nombre, tipo, vence)
python -m app.cli importar --cobros cobros.csv --abonados abonados.csv

python -m app.cli reporte           # en la terminal
uvicorn app.api:app                 # panel web
```

La tarifa y los umbrales están en [`app/config.py`](app/config.py).

## Acceso al panel

El panel pide usuario y clave, y hay dos roles:

| | Dueño | Encargado |
|---|---|---|
| Alertas, estadías, línea de tiempo, fotos y cámaras | ✓ | ✓ |
| Montos: tarifas, lo cobrado, la plata en duda | ✓ | ✓ |
| Cargar cobros (quedan firmados con su usuario) | ✓ | ✓ |
| Crear y borrar usuarios, cambiar roles, tokens de la caja | ✓ | — |

La diferencia es quién administra los accesos: el encargado ve lo mismo que el dueño,
pero no puede crear usuarios, cambiar roles ni manejar los tokens de la caja.

Para cambiar lo que puede hacer cada rol, alcanza con tocar `PERMISOS` en
[`app/auth.py`](app/auth.py). Por ejemplo, si se le saca `ver_plata` al encargado, deja
de ver montos. Ese control se hace en el servidor: la API directamente no le manda las
tarifas, lo cobrado ni los totales.

**Cada cobro guarda quién lo cargó**: el usuario del panel, `token:caja` si vino de la
caja o el archivo si se importó. El dueño lo ve en la tabla "Cobros cargados".

El dueño administra los usuarios desde el panel, o desde la terminal:

```bash
python -m app.cli usuario crear ana                   # el primero es dueño; pide la clave
python -m app.cli usuario crear pedro --rol encargado
python -m app.cli usuario rol pedro --rol dueño
python -m app.cli usuario listar                      # con rol y último ingreso
python -m app.cli usuario borrar pedro
```

- **Siempre queda al menos un dueño**: no se puede borrar ni pasar a encargado al único
  que hay, y nadie puede borrarse a sí mismo desde el panel.
- **Un cambio de rol vale enseguida**, sin que la persona tenga que volver a entrar.
  Borrar un usuario cierra sus sesiones.
- Crear un usuario que ya existe le cambia la clave y cierra sus sesiones abiertas.
- Las bases creadas antes de los roles se actualizan solas: los usuarios que ya
  existían quedan como dueños, porque antes veían todo.

**Historial de usuarios y accesos**: el dueño ve en el panel quién hizo qué y cuándo,
con la IP desde la que entró. Queda registrado:

- altas y bajas de usuarios, cambios de rol y de clave;
- tokens de la caja creados y revocados;
- ingresos al panel e intentos fallidos (se pueden ocultar con una casilla).

Nunca se guardan claves ni tokens. Si alguien intenta entrar con un usuario que no
existe, tampoco se guarda lo que escribió (a veces es una clave tipeada en el campo
equivocado). El encargado no ve el historial, y nadie lo puede editar ni borrar desde
el panel ni la API. Desde la terminal:

```bash
python -m app.cli historial                # últimos 50
python -m app.cli historial --sin-ingresos --limite 200
```

Cada registro lleva un hash encadenado con el anterior. Si alguien edita o borra un
registro tocando la base a mano, el panel y la terminal avisan desde qué registro se
rompió la cadena. Lo que la cadena sola no ve (que borren los últimos registros o que
rehagan todos los hashes) lo detecta la [copia fuera del garage](#copia-fuera-del-garage).

**La caja no usa usuario y clave**: carga cada cobro con un token que solo sirve para
eso, sin acceso al panel ni a las fotos. El dueño los crea y revoca desde el panel, o:

```bash
python -m app.cli token crear caja         # se muestra una sola vez
python -m app.cli token listar
python -m app.cli token borrar <id>
curl -X POST http://localhost:8000/api/cobros \
  -H "Authorization: Bearer gp_..." -H "Content-Type: application/json" \
  -d '{"hora": "2026-12-17T01:30:00", "patente": "AB123CD", "monto": 3000, "operador": "caja"}'
```

Cómo está protegido:

- **Claves con scrypt** y sal propia. En la base no quedan claves, sesiones ni tokens
  en texto plano, solo sus hashes.
- **Sesión en una cookie** `HttpOnly` y `SameSite=Strict`, que vence a las 12 horas.
  Al salir, la sesión se borra también del servidor.
- **Bloqueo por intentos**: después de 5 claves incorrectas, ese usuario queda
  bloqueado 5 minutos. El mensaje de error es el mismo si el usuario no existe.
- **Las fotos también piden sesión**, y no se puede pedir un archivo fuera de su carpeta.
- **Protección contra CSRF**: los pedidos que cambian algo tienen que traer un
  encabezado propio, que un formulario de otro sitio no puede agregar.

**Para usarlo fuera de la red local, servilo por HTTPS** (por ejemplo, detrás de Caddy
o nginx) y poné `GARAGE_COOKIE_SEGURA=1`, para que la cookie no viaje sin cifrar.

## Copia fuera del garage

Las pasadas, los cobros, los cortes de cámara, las fotos y el historial se copian a un
bucket compatible con S3 (AWS S3, Cloudflare R2, Backblaze B2, MinIO) o a una carpeta,
por ejemplo un disco de red en otro lugar. Así, si alguien borra una pasada, baja el
monto de un cobro, borra una foto o toca la base en la computadora del garage, la copia
sigue estando y el dueño se entera.

```bash
export GARAGE_NUBE_BUCKET=mi-garage-copia
export GARAGE_NUBE_ENDPOINT=https://<cuenta>.r2.cloudflarestorage.com   # vacío para AWS
export AWS_ACCESS_KEY_ID=...  AWS_SECRET_ACCESS_KEY=...
# o, en lugar del bucket: export GARAGE_NUBE_CARPETA=/mnt/copia

python -m app.cli nube subir                # una vez
python -m app.cli nube subir --seguir       # cada minuto (GARAGE_NUBE_CADA), como servicio
python -m app.cli nube estado
python -m app.cli nube verificar            # compara el garage con la copia
python -m app.cli nube verificar --dias 7   # solo lo subido en la última semana
python -m app.cli nube verificar --recuperar-fotos
```

Con `vivo` y la copia configurada, se sube sola cada minuto mientras se leen las cámaras.

- **Nunca pisa ni borra lo que subió.** Cada archivo se sube con `If-None-Match: *`: si
  ya existe en la nube, el servidor lo rechaza. Las filas de la base se suben en tandas
  nuevas (`cobros/2026-12-18/0000000001-0000000050.jsonl`), sin reescribir las anteriores.
- **Las fotos se escriben completas antes de subirse** (a un temporal que después se
  renombra), así nunca queda en la nube una foto a medio guardar.
- **Comparar con la copia** (en el panel o con `nube verificar`) muestra las pasadas,
  cobros, cortes y registros del historial borrados o cambiados en el garage, con cómo
  estaban en la copia (por ejemplo: "cobro #3: en la copia $9.000, en el garage $3.000").
  También las fotos borradas o cambiadas, y los registros del historial aunque alguien
  haya rehecho los hashes. El sistema nunca edita ni borra pasadas, cobros ni cortes,
  así que cualquier diferencia es un cambio hecho por fuera.
- **El panel muestra el estado de la copia** solo al dueño: cuándo fue la última, qué
  falta subir y el último error. Si pasan 15 minutos sin copia (por ejemplo, porque
  desenchufaron internet), se pone en rojo.

Para que la copia sirva de verdad, **la clave de acceso que queda en el garage no tiene
que poder borrar**: dale solo permiso para subir (`s3:PutObject`), listar y leer, sin
`s3:DeleteObject`. Mejor todavía, activá el bloqueo de objetos del bucket (Object Lock
en S3 y B2, bloqueo de bucket en R2) por el tiempo que quieras guardar las fotos. Sin
eso, quien tenga esa clave puede borrar la copia.

## Tests

```bash
pip install -r requirements-dev.txt && pytest
```

Cubren las reglas de formato, la votación, el agrupado de cuadros, cada tipo de alerta
de la conciliación, la reconexión de las cámaras, los cortes en curso y el acceso al
panel (login, bloqueo, sesiones vencidas, fotos, token de la caja, roles, migración
de bases viejas e historial: qué se registra, que no se guarden claves y que detecte
registros editados o borrados) y la copia fuera del garage (contra una carpeta y
contra S3 simulado con moto: que no pise nada, que detecte y recupere fotos borradas,
que encuentre pasadas, cobros y cortes borrados o cambiados, y registros del historial
borrados aunque se hayan rehecho los hashes).

## Limitaciones y próximos pasos

- **Lo probé con imágenes sintéticas, no con un garage real.** Con cámaras reales hay
  que medir la tasa de acierto de noche y, probablemente, ajustar el modelo de OCR
  con fotos del lugar.
- **La cámara importa más que el modelo.** Conviene una cámara con infrarrojo, a la
  altura de la patente y donde los autos pasen despacio.
- **La lectura en vivo la probé con un servidor RTSP local**, no con cámaras de una
  marca en particular. Algunas cámaras necesitan ajustes propios (ruta del stream,
  keyframes, resolución del substream).
- **La copia protege lo que ya se subió, no lo que todavía no.** Lo que se borre en el
  garage antes de la siguiente copia (hasta un minuto, o más si se corta internet) se
  pierde. El panel avisa si la copia se atrasa, pero no lo puede evitar.
- **La copia la probé con S3 simulado** (moto), no con una cuenta real de AWS, R2 o B2.
- **La comparación avisa, pero no restaura filas.** Si borran una pasada o un cobro,
  la conciliación de la noche se calcula con lo que quedó en el garage: la diferencia
  se ve al comparar con la copia, no en las alertas. Las fotos sí se pueden recuperar.
- **Los abonados no se copian**: se cargan desde un CSV que el dueño ya tiene.
- **El bloqueo por intentos se guarda en memoria**: se reinicia si se reinicia el
  servidor. Para un panel con pocos usuarios alcanza.
- **Datos personales**: en Argentina rige la Ley 25.326. Hace falta un cartel que
  avise que hay cámaras y una política de cuánto tiempo se guardan las fotos.

## Créditos

- Modelos de detección y OCR: [ankandrew](https://github.com/ankandrew) (licencia MIT).
- La foto base del demo (`demo/assets/auto_base.png`) es la imagen de ejemplo del
  repositorio [fast-alpr](https://github.com/ankandrew/fast-alpr) (licencia MIT).
- Fuentes DejaVu, en `demo/assets/fuentes/` (licencia Bitstream Vera, incluida en esa
  carpeta).
