# Rescate de WhatsApp Desktop → Android

Recupera el historial que **WhatsApp Desktop para Windows** (la app de Microsoft Store) guarda en tu computadora y llévalo a **WhatsApp en Android**, dentro de tus chats, junto a lo que ya tenías en el celular.

Sirve, por ejemplo, si perdiste el celular sin copia de seguridad reciente pero la computadora seguía vinculada: la computadora tiene semanas o meses de mensajes que el celular nuevo no tiene.

> Herramienta independiente, **no afiliada a WhatsApp ni a Meta**. Úsala solo con tu propia cuenta y tus propios datos. Todo se procesa en tu computadora; nada se sube a ningún servidor (salvo la descarga opcional de adjuntos desde el servidor de medios de WhatsApp, explicada abajo).

*English summary at the end.*

**¿Te sirve esto?** Recuperar chats de WhatsApp sin copia de seguridad · pasar chats de WhatsApp Desktop (PC) al celular · restaurar WhatsApp después de un robo o pérdida del teléfono · celular robado y chats solo en la computadora · unir dos copias de seguridad de WhatsApp · arreglar "Esperando el mensaje. Esto puede tomar tiempo" · descifrar `msgstore.db.crypt15` con la clave de 64 dígitos · exportar WhatsApp Desktop a Android.

## Caso real: así lo usé yo

Me robaron el celular. La última copia de seguridad del teléfono era de hacía meses, pero WhatsApp Desktop seguía abierto en mi laptop con todo lo nuevo.

**Lo que se logró:**
- Copié la laptop antes de registrar el número en el celular nuevo: unos **170.000 mensajes en unas 400 conversaciones**.
- Restauré la copia antigua en el Android y le sumé lo de la laptop: **unos 165.000 mensajes** entraron en sus chats, en orden y con su remitente.
- Las fotos, stickers, audios, videos y documentos aparecen como tales, no como texto. Unos **5.000 archivos** se abren directamente.
- Unas **20.000 respuestas** muestran el mensaje citado. Además, unos **3.700 "Esperando el mensaje"** se convirtieron en el mensaje real.
- WhatsApp aceptó la copia combinada y el celular funciona normal: llegan los mensajes nuevos y los antiguos siguen ahí.

**Lo que no se pudo:**
- **Un hueco de unos dos meses** que no estaba ni en la copia del celular ni en la laptop.
- **Fotos y videos antiguos:** muchos sin archivo, porque la laptop no los guardó y el servidor de WhatsApp ya los había borrado. Aparecen con su botón de descarga.
- **Encuestas y ubicaciones:** entraron como texto.
- **Avisos del sistema y llamadas:** no se incorporaron; siguen en el visor.
- **Mensajes de esa noche:** algunos, enviados mientras reinstalaba, quedaron en "Esperando el mensaje" hasta que el remitente se conectó.

## Qué hace

1. **Copia** de forma segura (solo lectura) los datos de WhatsApp Desktop y **abre su base de mensajes cifrada** con la protección de tu usuario de Windows.
2. Genera un **visor sin conexión** con todas tus conversaciones, fotos, stickers, audios y documentos que la computadora guardaba. Cada copia se suma a la anterior sin borrar nada.
3. Opcionalmente **descarga los adjuntos recientes** que el servidor de WhatsApp todavía conserva (normalmente las últimas 2–4 semanas), verificando cada archivo.
4. Con la **copia cifrada de tu Android** (`msgstore.db.crypt15`, con clave de 64 dígitos) prepara una **copia combinada**:
   - los mensajes de la computadora entran en su chat, en orden, con su remitente y su tipo real (foto, sticker, nota de voz, video, documento, contacto, mensaje eliminado, "ver una vez"…);
   - las respuestas muestran el mensaje citado;
   - los **"Esperando el mensaje"** que la computadora sí tiene se reemplazan por su contenido;
   - los adjuntos con archivo se preparan en una carpeta `Media` lista para el celular; los demás quedan con su clave real de descarga;
   - **los mensajes que ya tenía el celular quedan idénticos** (se comprueba antes de entregar la copia).

## Requisitos

- Windows 10 u 11 con **WhatsApp Desktop de Microsoft Store**, en el **mismo usuario de Windows** donde se usó (la base nativa está protegida con ese usuario y ese equipo).
- La sesión de WhatsApp en la computadora **todavía abierta** (vinculada). Si ya se cerró, solo sirve si antes copiaste la carpeta `AppData\Local\Packages\5319275A.WhatsAppDesktop_…`.
- **WhatsApp Web en el navegador no sirve**: la herramienta lee la app de escritorio de Microsoft Store.
- Python 3.10 o superior **o** el ejecutable `RescateWhatsApp.exe` (no necesita Python).
- Para el paso del celular: Android con WhatsApp y la copia de seguridad cifrada **con clave de 64 dígitos**.

## Uso rápido

```bat
git clone https://github.com/<tu-usuario>/whatsapp-desktop-rescue.git
cd whatsapp-desktop-rescue
iniciar.bat
```

`iniciar.bat` crea un entorno de Python la primera vez, instala las dependencias (`cryptography`, `Pillow`) y abre la interfaz en `http://127.0.0.1:8765`. También puedes usar:

```bat
python -m pip install -r requirements.txt
python -m rescate
```

O crear el ejecutable con `construir-exe.bat` (queda en `dist\RescateWhatsApp.exe`).

Todo se guarda en la carpeta de trabajo (por defecto `Documentos\WhatsApp-Rescate`): `copias\`, `historial.sqlite`, `archivos\`, `visor\` y `para-el-celular\`. La herramienta **siempre trabaja sobre una copia**: nunca modifica la carpeta de WhatsApp Desktop ni tu copia del celular.

## Paso a paso (el orden importa)

**Primero la computadora, después el celular.** Cuando registras tu número en un celular nuevo, o restauras una copia, WhatsApp cierra la sesión de la computadora y **borra lo que guardaba**. Después ya no hay nada que copiar.

### 1. Copia todo lo de WhatsApp Desktop (antes de tocar el celular)

1. Con la sesión de WhatsApp todavía abierta en la computadora, abre la herramienta (`iniciar.bat`) y pulsa **Copiar y leer mis chats**.
   - **Primero se guarda la copia** en `copias\` y después se leen los chats. Si la lectura falla, la copia queda a salvo y puedes reintentar con **Volver a leer las copias guardadas**, aunque la sesión ya se haya cerrado.
   - En la copia se guarda también la **base de mensajes nativa ya abierta**. Su clave depende de ese Windows, así que la copia se sigue pudiendo leer si reinstalas Windows o la llevas a otra PC.
   - Si WhatsApp no deja de escribir durante la copia, se guarda igual y se avisa. Para la copia más limpia, sal de WhatsApp desde el icono junto al reloj (sin cerrar sesión) antes de copiar.
   - Si no hay espacio suficiente en el disco, la herramienta lo dice antes de empezar.
2. Revisa el resultado con **Abrir mis chats**.
3. Opcional: pulsa **Descargar adjuntos recientes** cuanto antes. El servidor de WhatsApp solo conserva las últimas semanas.
4. Puedes repetir la copia cuantas veces quieras; cada una se suma sin borrar nada. Hazla una última vez **justo antes** del paso 2.

> Si la sesión ya se cerró pero tienes una copia de la carpeta `AppData\Local\Packages\5319275A.WhatsAppDesktop_…`, usa **Usar una copia de la carpeta del paquete**, en la misma computadora y el mismo usuario de Windows.

### 2. Prepara WhatsApp en el celular (elige tu caso)

**A. Tienes una copia de seguridad antigua** (de Google Drive o un archivo `msgstore…crypt14`/`crypt15`):
1. Instala WhatsApp y **no lo abras todavía**.
2. Si la copia es un archivo, cópialo al celular en `Android/media/com.whatsapp/WhatsApp/Databases/` con el nombre `msgstore.db.crypt14` (o `.crypt15`). Crea las carpetas si no existen.
3. Abre WhatsApp, verifica tu número y toca **Restaurar**. Comprueba que ves tus chats antiguos.

**B. No tienes ninguna copia antigua** (WhatsApp empieza vacío):
1. Instala WhatsApp, verifica tu número y **omite** la restauración.
2. Usa WhatsApp normalmente unos días: envía y recibe textos, fotos, stickers y notas de voz.
   - La herramienta usa esos mensajes como referencia para que los nuevos queden igual que los que crea WhatsApp.
   - Solo puede añadir mensajes a grupos que **ya existan** en el celular. Un grupo aparece cuando alguien escribe en él. Los chats individuales sí los crea.

### 3. Crea la copia cifrada con clave de 64 dígitos

1. En WhatsApp: **Ajustes → Chats → Copia de seguridad → Copia de seguridad cifrada de extremo a extremo → Activar → Usar clave de cifrado de 64 dígitos**.
2. Anota la clave y guárdala en privado.
3. En **Copia de seguridad**, pon la copia en Google en **Nunca**. Así, al reinstalar, WhatsApp no ofrece la de Google en vez de la tuya.
4. Toca **Guardar** y espera a que termine.
5. Pasa a la computadora el archivo `Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt15`, con cable o por la nube.

### 4. Combina en la computadora

En la herramienta, paso 3: sube el `msgstore.db.crypt15`, escribe la clave y pulsa **Preparar la copia para el celular**. Se crea una carpeta en `para-el-celular\` con:
- `msgstore.db.crypt15`: tus chats del celular más los de la computadora;
- `Media` y `Media.zip`: las fotos, audios, stickers y documentos que se recuperaron;
- `INSTRUCCIONES.html`: los pasos del punto 5.

Si la herramienta avisa que algunos mensajes no entraron porque su grupo aún no existe en el celular, puedes repetir los pasos 3 y 4 más adelante. Lo ya incorporado no se duplica.

### 5. Restaura la copia combinada en el celular

1. **Plan B.** Con la app Archivos, copia a Descargas `Databases/msgstore.db.crypt15` (con otro nombre) y la carpeta `Media` del celular. Con eso vuelves a como estabas si algo falla.
2. **Desinstala WhatsApp.** Al hacerlo se borra su carpeta del celular; por eso existe el plan B.
3. Crea `Android/media/com.whatsapp/WhatsApp/Databases/` y pon ahí el `msgstore.db.crypt15` combinado, con ese nombre exacto.
4. Devuelve tu carpeta `Media` a `Android/media/com.whatsapp/WhatsApp/`.
5. Añade la carpeta `Media` generada por la herramienta en ese mismo lugar. Con cable, Windows pregunta si quieres combinar carpetas: di **Sí**.
6. Instala WhatsApp, verifica tu número, escribe la **clave de 64 dígitos** y toca **Restaurar**.
7. Comprueba un chat reciente y otro antiguo.
   - Los mensajes que te enviaron mientras WhatsApp estaba desinstalado pueden aparecer un rato como "Esperando el mensaje": llegan cuando quien los envió se conecta.
   - Si algo falla, desinstala y restaura la copia del plan B.

## Cómo funciona (resumen técnico)

- **Copia estable:** las bases se copian con lectura compartida y se repite hasta que el conjunto de archivos no cambie, ninguno se modifique durante la copia y todos coincidan por SHA-256 con su origen. Si nunca se estabiliza, se guarda el último intento marcado como no estable: la copia nunca se descarta.
- **Base nativa de WhatsApp Desktop** (`genericStorage.db`): páginas SQLite cifradas con AES-OFB. Cadena de claves: `session.db` (clave derivada con DPAPI-NG `LOCAL=user`) → `clientKey` de la cuenta → PBKDF2 con el identificador del equipo (`GetOfflineDeviceUniqueID`) → clave de `nativeSettings` → claves de mensajes y descargas. Método publicado por el proyecto forense ZAPiXDESK.
- **IndexedDB** (`model-storage`): se lee con `ccl_chromium_reader`, tomando solo la versión vigente de cada registro y corrigiendo el registro de vistas de buffers del deserializador V8. De aquí salen mensajes, chats, contactos y los datos de cada adjunto (clave, ruta, huellas, tamaño, medidas, duración).
- **Adjuntos:** se buscan en las cachés de WhatsApp Desktop y se descifran (HKDF + AES-CBC + HMAC); solo se aceptan si su SHA-256 coincide con el del mensaje.
- **crypt15:** cabecera protobuf + AES-256-GCM (clave derivada de los 64 dígitos con HMAC-SHA256) + MD5. La copia combinada conserva la cabecera del celular y usa un vector inicial nuevo.
- **Fusión en Android:** filas creadas con plantillas de valores que usa la propia WhatsApp en esa base; renumeración por fecha del bloque nuevo (`sort_id = _id`); citas en `message_quoted`; comprobaciones de integridad, duplicados, orden y conservación antes de entregar.

## Limitaciones

- Solo recupera lo que WhatsApp Desktop tenía guardado. Normalmente es desde que se vinculó la computadora.
- **Volver a vincular la computadora no devuelve el historial:** una PC recién vinculada recibe solo una parte de los chats (en una prueba, unos 14.000 mensajes frente a 170.000). Por eso hay que copiar antes de que se cierre la sesión original.
- Encuestas y ubicaciones entran como texto: WhatsApp Desktop guarda sus opciones y coordenadas cifradas con una clave que no queda en la computadora.
- No incorpora avisos del sistema, llamadas, reacciones ni grupos que ya no existan en el celular (siguen en el visor).
- Los adjuntos antiguos sin archivo aparecen con su botón de descarga, pero el servidor de WhatsApp suele haberlos borrado.
- Restaurar una copia reemplaza lo que el celular tenga en ese momento: por eso las instrucciones empiezan con un plan B.
- El caso A (con copia antigua) está probado en un celular real. El caso B (sin copia antigua) sigue la misma lógica, pero todavía no se ha probado de punta a punta. Si lo usas, cuenta tu resultado en un *issue*.

## Privacidad y seguridad

- La interfaz solo escucha en `127.0.0.1` y exige un token de sesión; otras páginas web no pueden usarla.
- La clave de 64 dígitos solo se usa en memoria durante la combinación y no se guarda.
- No subas a GitHub tu carpeta de trabajo ni tus copias de seguridad (el `.gitignore` ya las excluye).

## Créditos y licencias

- Código: MIT (ver `LICENSE`).
- Incluye `ccl_chromium_reader` y `ccl_simplesnappy` de CCL Forensics (MIT), en `rescate/_vendor`.
- Formato crypt15 documentado por el proyecto `wa-crypt-tools`; método de claves de WhatsApp Desktop publicado por ZAPiXDESK; lecciones de fusión inspiradas en el caso documentado `whatsapp-cross-platform-merge-and-recovery`.

## Pruebas

```bat
python -m pip install pytest
python -m pytest tests
```

---

### English summary

Recovers the history stored by **WhatsApp Desktop for Windows** (Microsoft Store app) and merges it into an **Android end-to-end encrypted backup** (`msgstore.db.crypt15`, 64-digit key). Run `iniciar.bat` (or `python -m rescate`) and use the local web UI. It makes a verified read-only copy, decrypts the native database with the Windows user's protection, builds an offline viewer, optionally downloads still-available attachments from WhatsApp's media server, and produces a combined backup where the computer's messages appear in their chats with their real types, quoted replies and attachments, while every message already on the phone is kept byte-for-byte. **Order matters:** copy WhatsApp Desktop first (registering your number on a new phone logs the computer out and deletes its data), then restore your old backup on the phone (or start fresh), create the 64-digit-key backup, combine it here and restore the result. Not affiliated with WhatsApp or Meta; use only with your own account.

**Keywords:** recover WhatsApp chats without backup · WhatsApp Desktop to Android · transfer WhatsApp Windows chats to phone · stolen phone WhatsApp recovery · merge WhatsApp backups · decrypt msgstore.db.crypt15 64-digit key · fix "Waiting for this message" · WhatsApp Desktop IndexedDB / genericStorage.db forensics.
