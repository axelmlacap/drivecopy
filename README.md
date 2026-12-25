# drivecopy

Copia carpetas de Google Drive a un disco externo, reanuda si se corta y verifica que no falte nada.
Usa [rclone](https://rclone.org) con acceso de **solo lectura**: no puede modificar tu Drive.

[Privacy Policy](privacy.md)

## Instalación

Hace falta Linux y [uv](https://docs.astral.sh/uv/).

```bash
git clone git@github.com:axelmlacap/drivecopy.git ~/repos/drivecopy
uv tool install ~/repos/drivecopy
```

Para actualizar: `git -C ~/repos/drivecopy pull && uv tool install --reinstall ~/repos/drivecopy`.

## Preparación (una sola vez)

### 1. Crear tu client ID en Google

El client ID identifica a la aplicación que pide acceso a tu Drive. rclone traía uno compartido, pero
se retira durante 2026, así que necesitás el tuyo. Es gratis.

1. Entrá a la [consola de Google Cloud](https://console.cloud.google.com/) con tu cuenta personal y
   creá un proyecto, por ejemplo `drivecopy`.
2. En **APIs y servicios → Biblioteca**, buscá **Google Drive API** y habilitala.
3. Abrí **Pantalla de consentimiento de OAuth** y tocá **Comenzar**. Poné un nombre para la app y tu
   correo, elegí público **Externo** y terminá.
4. En **Acceso a los datos**, agregá el permiso `https://www.googleapis.com/auth/drive.readonly` y
   guardá.
5. En **Clientes**, creá un cliente de tipo **App de escritorio**. Copiá el **client ID** y el
   **client secret**.
6. En **Público**, tocá **Publicar app**. No te saltees este paso: si la app queda en modo de prueba,
   la autorización vence a los 7 días. No hace falta que Google la verifique.

Si **Publicar app** aparece deshabilitado, completá la página principal y la política de privacidad en
**Desarrollo de la marca**. Los nombres de los menús pueden cambiar; la
[guía de rclone](https://rclone.org/drive/#making-your-own-client-id) se mantiene al día.

### 2. Configurar

Conectá el disco externo y corré:

```bash
drivecopy setup
```

Instala rclone si falta, pide el client ID y el secret, abre el navegador para autorizar tu cuenta y te
hace elegir el disco. Google va a avisar que la app no está verificada: es la tuya. Tocá
**Configuración avanzada** y continuá.

## Uso

```bash
drivecopy ls                             # carpetas de Mi unidad
drivecopy ls --shared                    # Compartido conmigo
drivecopy download "Fotos/2024"          # una carpeta (o varias)
drivecopy download --shared "Obra casa"  # una carpeta de Compartido conmigo
drivecopy download --all                 # todo Mi unidad
drivecopy download --shared --all        # todo Compartido conmigo
drivecopy download --all --dry-run       # qué bajaría y cuánto ocupa, sin escribir
drivecopy verify "Fotos/2024"            # compara la copia con el Drive
```

**Si se corta, repetí el mismo comando.** Baja solo lo que falta. El archivo que estaba a medias empieza
de cero. También podés cortarlo vos con Ctrl+C.

Los archivos quedan en `Drive/Mi unidad/…` y `Drive/Compartido conmigo/…`, con la misma ruta que en el
Drive.

### Perfiles

Para no repetir una lista de carpetas, guardala en `~/.config/drivecopy/config.toml`:

```toml
[profiles.viajes]
my_drive = ["Fotos/Viajes", "Documentos/Viajes"]
shared = ["Fotos de Ana"]        # "all" elige todo
```

```bash
drivecopy download --profile viajes
```

## Qué hace en los casos raros

- **Nombres repetidos.** Drive permite dos carpetas o archivos con el mismo nombre. Se bajan todos, con un
  sufijo: `Fotos (3f2a9c1e)`. Lo mismo si solo cambian las mayúsculas, porque el disco no las distingue.
- **Una ruta que coincide con varias carpetas.** Pregunta si querés todas (Enter) o una. Con `--id` elegís
  directamente.
- **Docs, Sheets y Slides.** Se exportan a docx, xlsx y pptx. Google no publica su checksum, así que
  `verify` solo comprueba que existan.
- **Lo que Google no deja bajar.** Formularios, archivos con la descarga deshabilitada y documentos
  demasiado grandes para exportar se listan aparte.
- **Cambios en el Drive.** Un archivo modificado reemplaza a la copia. Uno borrado se conserva en el disco.
- **Caracteres que Windows no acepta** (`:`, `?`, `"`…). Se reemplazan por otros parecidos.

## Códigos de salida

| Código | Significado |
| --- | --- |
| 0 | Copia completa |
| 3 | Completa, salvo lo que Google no deja bajar |
| 1 | Hubo errores; el mensaje dice qué hacer |
| 2 | Opciones mal usadas |
| 130 | Cancelado con Ctrl+C |

## Dónde guarda las cosas

- `~/.config/drivecopy/config.toml`: disco y perfiles.
- `~/.config/drivecopy/rclone.conf`: credenciales. Solo lo puede leer tu usuario; no lo compartas.
- `~/.local/state/drivecopy/logs/`: un registro por descarga.

Para quitarle el acceso, entrá a [las conexiones de tu cuenta](https://myaccount.google.com/connections).

## Desarrollo

```bash
uv sync
uv run pytest
uv run ruff check
```

El diseño está en `docs/superpowers/specs/`.
