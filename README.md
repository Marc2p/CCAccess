# CCAccess

Aplicación de escritorio para gestionar **contactos** y **calendario** de cualquier servidor **CardDAV/CalDAV** (Nextcloud, Radicale, Baïkal, mailbox.org…) y también de cuentas de **Google** (Contactos y Google Calendar mediante OAuth 2.0). Pensada desde el principio para **lectores de pantalla** usando las pautas **WCAG 2.2** para garantizar accesibilidad.

La idea vino porque uso [DAVx⁵](https://www.davx5.com/) en Android y necesitaba algo accesible que funcionara en el ordenador y que se sincronizara con el servidor.

> Estado: en desarrollo. Se ha probado en Windows 11 con mailbox.org (contactos) y con un servidor Radicale local (contactos y calendario, con crear, editar y borrar). La interfaz se ha revisado manualmente con **NVDA** y no se encontraron problemas. JAWS, Narrator, Orca y VoiceOver no se han probado todavía pero dice la teoría que deberían funcionar.

## Funciones

- Cuenta **CardDAV/CalDAV** (URL, usuario y contraseña) o cuenta de **Google** (inicio de sesión OAuth 2.0 en el navegador del sistema). Contraseñas, secretos y tokens se guardan únicamente en el llavero del sistema.
- **Contactos:** lista con búsqueda, detalles completos, crear, editar y eliminar. En Google se muestra la libreta «Contactos de Google» y tus etiquetas se reflejan y editan en el campo **Categorías**. El editor, en tres pestañas, cubre nombre (prefijo, nombre de pila, segundo nombre, apellidos, sufijo, apodo), organización, cargo, función, teléfonos, correos, direcciones, webs, mensajería, cumpleaños, aniversario, categorías y nota. Los campos repetibles se escriben uno por línea, con tipo opcional: `móvil: 600 000 000`, `trabajo: ana@empresa.com`, `casa: Calle 1; Madrid; Madrid; 28001; España`. Lo que la app no muestra (foto, campos personalizados) se conserva al guardar.
- **Calendario:** agenda agrupada por día (7, 30 o 90 días), con recurrencias expandidas. Crear, editar y eliminar eventos, de hora o de todo el día.
- **Repeticiones:** los eventos pueden repetirse cada día, semana (con los días que quieras, por ejemplo `L X`), mes o año, cada cierto intervalo y hasta una fecha o un número de veces. Al editar o eliminar un evento que se repite, la app pregunta si afecta a **solo ese evento**, a **ese y los siguientes** o a **toda la serie**. Mover la fecha u hora de la serie entera la desplaza completa. Las excepciones (una ocurrencia cambiada o borrada) se guardan como las entienden otros clientes de calendario. Las reglas más complejas (por ejemplo «el primer lunes de cada mes») se muestran, se respetan y se conservan, pero no se editan.
- **Buscar y moverte por la agenda:** el campo **Buscar evento** filtra por título, lugar y descripción sin distinguir mayúsculas ni tildes (`jose` encuentra `José`), dentro del periodo mostrado. **Ir a la fecha** (`dd/mm/aaaa`) lleva la agenda a otro día, pasado o futuro, y **Hoy** vuelve al día actual. La búsqueda de contactos también ignora las tildes.
- **Importar y exportar:** en **Archivo > Importar** y **Archivo > Exportar** (según la pestaña activa). Contactos en `.vcf`: un solo contacto o toda la libreta, y al importar se omiten los que ya existen en la libreta (mismo identificador) y se conservan todos sus campos. Eventos en `.ics`: un evento con toda su serie y sus excepciones, o todos los de un calendario; al importar, los que ya existen se omiten. Sirve para copias de seguridad y para pasar datos de una cuenta a otra. Se leen archivos en UTF-8 y en Windows-1252.
- **Avisos:** cada evento puede llevar un aviso (en el momento, 5, 10, 15 o 30 minutos, 1 o 2 horas, 1 o 2 días, o 1 semana antes). Mientras CCAccess está abierto suena un sonido corto y aparece un diálogo con **Posponer** (5 minutos, 15 minutos, 1 hora o hasta que empiece), **Descartar** y **Ver en la agenda**. Con Esc se pospone 5 minutos. Se vigilan los eventos de los próximos 14 días y se pueden desactivar en **Archivo > Avisos de eventos**. Los avisos de otros clientes del servidor se respetan y no se pierden al editar.
- Detección de cambios en el servidor: si alguien modificó el elemento mientras lo editabas, la app no sobrescribe y te avisa.
- Opción **Archivo > Borrar datos guardados** para quitar del equipo la URL, el usuario y la contraseña.
- Sin caché en disco: contactos y eventos se descargan del servidor y viven solo en memoria.

## Accesibilidad

- Interfaz nativa con Qt (widgets estándar).
- Todo se maneja con teclado. Cada campo tiene su etiqueta asociada y atajos con mnemónicos.
- Los estados y errores se muestran en cuadros de diálogo y se anuncian al lector de pantalla.
- Fechas como `dd/mm/aaaa` y horas como `hh:mm` en campos de texto, porque son más predecibles con lector de pantalla que los selectores de fecha.
- La agenda es un árbol por días, no una cuadrícula dibujada.


### Atajos

| Atajo | Acción |
| --- | --- |
| `Ctrl+1` / `Ctrl+2` | Pestaña de contactos / calendario |
| `Ctrl+N` | Nuevo contacto o evento |
| `Ctrl+E` o `Enter` | Editar el elemento seleccionado |
| `Supr` | Eliminar (pide confirmación) |
| `Ctrl+F` | Ir a la búsqueda de contactos |
| `Ctrl+L` | Ir a la lista de contactos |
| `Ctrl+Shift+F` | Ir a la búsqueda de eventos |
| `Ctrl+G` | Ir a la fecha del calendario |
| `Ctrl+Shift+I` / `Ctrl+Shift+E` | Importar / exportar (contactos o eventos según la pestaña) |
| `F5` | Actualizar |
| `F1` | Ver este manual (menú Ayuda) |
| `Ctrl+Shift+A` | Configurar la cuenta |

Si encuentras algo que no funciona bien con tu lector de pantalla, abre una [incidencia](../../issues) indicando lector, versión y qué anuncia.

## Instalación (Windows)

1. Descarga el ZIP `CCAccess-<versión>-windows.zip` más reciente desde [Releases](../../releases).
2. Descomprímelo y ejecuta `CCAccess.exe`.

El ejecutable no está firmado, así que Windows SmartScreen puede mostrar un aviso la primera vez.

## Actualizaciones

El `.exe` comprueba al arrancar si hay una versión nueva en GitHub y te lo ofrece. También puedes usar **Ayuda > Buscar actualizaciones**. La descarga se verifica con SHA-256 y la app se reinicia sola. Si la carpeta no es escribible, abre la página de descargas.

## Configurar tu cuenta

Abre **Archivo > Cuenta** (`Ctrl+Shift+A`) y elige el **Tipo de cuenta**:

### Servidor CardDAV/CalDAV

- **URL:** la dirección DAV de tu servidor. Para contactos, mailbox.org usa `https://dav.mailbox.org/carddav/`. La de calendario se deduce cambiando `/carddav/` por `/caldav/`; si tu proveedor usa otra dirección para calendarios, escríbela en **URL de calendarios (opcional)**. Si el servidor rechaza la URL, se prueba también `/.well-known/carddav` y `/.well-known/caldav`. **iCloud (sin probar aún):** contactos `https://contacts.icloud.com`, calendarios `https://caldav.icloud.com` (se deduce sola) y una contraseña específica de app generada en appleid.apple.com, no la de tu Apple ID. En Nextcloud suele ser `https://tu-servidor/remote.php/dav`.
- **Usuario y contraseña.** Si tu servidor usa verificación en dos pasos, crea una contraseña de aplicación.

### Cuenta de Google (OAuth 2.0)

Google exige autenticación mediante **OAuth 2.0** (no acepta usuario y contraseña ni contraseñas de aplicación para Contactos y Calendario). CCAccess usa las APIs oficiales (**Google People API** y **Google Calendar API**) con PKCE y redirección local en `127.0.0.1` abriendo tu navegador predeterminado; nunca almacena tu contraseña de Google.

Si la compilación no incluye credenciales oficiales de proyecto, puedes usar tus propias credenciales gratuitas de Google Cloud en unos minutos:

1. Entra en [Google Cloud Console](https://console.cloud.google.com/) y crea un proyecto (por ejemplo `CCAccess`).
2. En **API y servicios > Biblioteca**, busca y habilita **Google People API** y **Google Calendar API**.
3. En **Google Auth Platform** (o **Pantalla de consentimiento de OAuth**):
   - Elige público **Externo**, indica un nombre de app y tu correo.
   - En **Acceso a datos / Permisos (Scopes)**, añade `https://www.googleapis.com/auth/contacts`, `https://www.googleapis.com/auth/calendar` y `https://www.googleapis.com/auth/userinfo.email`.
   - En **Usuarios de prueba**, añade tu cuenta de Google. *(Nota: mientras el proyecto esté en modo «Prueba», Google caduca la sesión cada 7 días; si prefieres no reautorizar cada semana, cambia el estado a «En producción» en tu proyecto personal y acepta la advertencia de app sin verificar la primera vez).*
4. En **Credenciales > Crear credenciales > ID de cliente de OAuth**, elige tipo **Aplicación de escritorio** y descarga el archivo `.json` (o copia el *ID de cliente* y el *Secreto de cliente*).
5. En CCAccess (**Archivo > Cuenta > Cuenta de Google**), pulsa **Cargar archivo JSON de Google…** (o pega ID y Secreto), pulsa **Conectar** y autoriza en el navegador. Si ya estabas conectado y quieres cambiar de cuenta o renovar permisos, pulsa **Volver a autorizar…** (o **Cancelar** para salir sin cambios).

*(Para desarrolladores/mantenedores: también se pueden proporcionar credenciales predeterminadas mediante las variables de entorno `CCACCESS_GOOGLE_CLIENT_ID` y `CCACCESS_GOOGLE_CLIENT_SECRET`, o configurándolas en `ccaccess/google_auth.py` en compilaciones oficiales).*

## Dónde se guardan los datos

| Dato | Windows | Linux | macOS |
| --- | --- | --- | --- |
| Tipo de cuenta, URL, usuario y Client ID de Google | Registro: `HKCU\Software\CCAccess` | `~/.config/CCAccess/` | `~/Library/Preferences/` |
| Contraseña DAV, Client Secret y token OAuth de Google | Administrador de credenciales | Servicio de secretos del escritorio | Llavero |

## Ejecutar desde el código fuente

Requiere Python 3.11 o superior.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_ccaccess.py
```

En Linux y macOS usa `source .venv/bin/activate`. Esas plataformas no se han probado todavía.

Tests:

```powershell
pytest
```

## Crear el ejecutable

```powershell
pip install pyinstaller
.\build.ps1
```

Genera `dist\CCAccess\CCAccess.exe`.

## Publicar una versión

1. Sube `__version__` en `ccaccess/__init__.py` y haz commit.
2. `git tag v0.2.0 && git push origin v0.2.0`

GitHub Actions ejecuta los tests, construye el `.exe`, lo prueba con `--selftest`, y crea la release con el ZIP, `SHA256SUMS.txt` y notas automáticas.

## Limitaciones conocidas

- Solo se ha probado el ejecutable en Windows y con NVDA. Sin probar con JAWS, Narrator, Orca ni VoiceOver.
- Las repeticiones se editan con reglas sencillas (día, semana, mes, año). Las reglas avanzadas se conservan sin poder cambiarse. Al cambiar «este y los siguientes» no se trasladan a la serie nueva las excepciones posteriores.
- No hay tareas ni invitados. Al importar un `.ics`, las tareas se ignoran. La búsqueda de eventos solo mira el periodo mostrado.
- Los avisos solo suenan con CCAccess abierto, y solo se edita un aviso por evento (el primero que cuente desde el inicio); los demás se conservan tal cual. Los pospuestos o descartados se olvidan al cerrar la aplicación.
- Al importar, los repetidos se detectan porque el servidor rechaza un identificador que ya existe (Radicale lo hace). Si tu servidor lo aceptara, importar dos veces el mismo archivo podría duplicar elementos.
- Sin caché: hace falta conexión para ver cualquier dato.
- En Google, los calendarios de solo lectura (por ejemplo festivos o suscritos) se muestran pero no se pueden editar, y las fotos de contacto se conservan sin editarse. Para evitar que Google caduque la sesión cada 7 días con credenciales personales de Google Cloud, el proyecto debe estar en estado «En producción» (o volver a autorizar en **Archivo > Cuenta**).

## Licencia

[MIT](LICENSE)
