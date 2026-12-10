# Miski Wasi API

## Subir menú con IA

Configura las variables opcionales en el servidor. Las claves quedan vacías hasta que se habilite el proveedor.

| Variable | Valor por defecto | Uso |
| --- | --- | --- |
| `OPENAI_API_KEY` | vacío | Clave del proveedor principal. |
| `OPENAI_MENU_MODEL` | `gpt-6.1-terra` | Modelo de visión y estructuración de OpenAI. |
| `OPENAI_TRANSCRIBE_MODEL` | `gpt-transcribe` | Modelo de transcripción de OpenAI. |
| `GEMINI_API_KEY` | vacío | Clave del proveedor de respaldo. |
| `GEMINI_MENU_MODEL` | `gemini-3.5-flash-lite` | Modelo de Gemini que procesa fotos y audio. |
| `MENU_AI_FAKE` | `0` | Con `1` simula el volante, la búsqueda y la generación de fotos en el servidor local. |
| `OPENAI_IMAGE_MODEL` | `gpt-image-1` | Modelo de imagen de OpenAI para generación y edición. |
| `GEMINI_IMAGE_MODEL` | `gemini-2.5-flash-image` | Modelo de respaldo para generación con Gemini. |

`POST /api/admin/menu-ai/extract` recibe un archivo multipart en el campo `file`.
Acepta imágenes de hasta 8 MB y audio de hasta 10 MB y aproximadamente tres minutos.
El límite es de 20 intentos por sesión por hora. Los archivos se procesan en memoria.
El orden de lectura es OpenAI y luego Gemini. Si el navegador no convierte HEIC a JPG, el servidor usa Gemini para ese formato.

`POST /api/admin/menu-ai/apply` guarda la revisión para la fecha que se está planificando.
El menú queda inactivo salvo que se envíe `activate: true`. La promoción se guarda como nota informativa y el cobro usa el precio base.
El menú conserva los adicionales del día y el costo de delivery anterior si se omite ese campo.
MongoDB replica set y clúster sharded permiten guardar catálogo, alias y menú en una transacción.
En MongoDB standalone las escrituras se pueden reintentar y el menú se guarda al final.

## Fotos de platos

El panel recibe fotos JPG, PNG y WEBP de hasta 2 MB desde el dispositivo y referencias de generación con el mismo límite.
La generación admite una o dos fotos por solicitud y hasta tres referencias. Intenta OpenAI y usa Gemini como respaldo.
El límite de generación es de 20 solicitudes por hora y sesión.

Los archivos viven en el bucket `dish_images` de GridFS. Las fichas guardan su ruta pública `/api/images/{id}`.
Las fotos seleccionadas al guardar un plato pasan a `used`. La limpieza revisa cada hora las fotos temporales de más de 24 horas.

Para probar con datos, usa `MONGO_DB_NAME=miski_wasi_test` y `MENU_AI_FAKE=1` antes de ejecutar `python -m scripts.seed_carta` y `python -m scripts.seed_tables`.
Las pruebas unitarias se ejecutan con `python -m unittest discover -s tests`.
