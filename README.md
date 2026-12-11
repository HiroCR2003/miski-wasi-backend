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
| `MENU_AI_FAKE` | `0` | Con `1` la API devuelve un menú fijo de demostración y simula la generación de fotos. El panel señala el modo de prueba y evita guardar ese menú. |
| `OPENAI_IMAGE_MODEL` | `gpt-image-2.5-flare` | Modelo de imagen de OpenAI para generación y edición. |
| `GEMINI_IMAGE_MODEL` | `gemini-2.5-flash-image` | Modelo de respaldo para generación con Gemini. |

`POST /api/admin/menu-ai/extract` recibe un archivo multipart en el campo `file`.
Acepta imágenes de hasta 8 MB y audio de hasta 10 MB y aproximadamente tres minutos.
El límite es de 20 intentos por sesión por hora. Los archivos se procesan en memoria.
El orden de lectura es OpenAI y luego Gemini. Si el navegador no convierte HEIC a JPG, el servidor usa Gemini para ese formato.
Para leer la imagen o el audio del usuario, configura al menos una clave de proveedor, deja `MENU_AI_FAKE=0` y vuelve a iniciar el backend con esas variables.

`POST /api/admin/menu-ai/apply` guarda la revisión para la fecha que se está planificando.
El menú queda inactivo salvo que se envíe `activate: true`. La promoción se guarda como nota informativa y el cobro usa el precio base.
El menú conserva los adicionales del día y el costo de delivery anterior si se omite ese campo.
MongoDB replica set y clúster sharded permiten guardar catálogo, alias y menú en una transacción.
En MongoDB standalone las escrituras se pueden reintentar y el menú se guarda al final.

## Fotos de platos

El panel recibe fotos JPG, PNG y WEBP de hasta 2 MB desde el dispositivo y referencias de generación con el mismo límite.
La generación admite una o dos fotos por solicitud y hasta tres referencias. Intenta OpenAI y usa Gemini como respaldo.
El límite de generación es de 20 solicitudes por hora y sesión.

Por defecto, los archivos se guardan en GridFS. Las fichas guardan su ruta pública `/api/images/{id}`.
Las fotos seleccionadas al guardar un plato pasan a `used`. La limpieza revisa cada hora las fotos temporales de más de 24 horas.

### Guardar las nuevas fotos en Firebase

1. Crea el bucket en **Firebase → Storage**. Concede a la identidad del backend el rol `roles/storage.objectUser` solo en ese bucket. El bucket puede quedarse privado.
2. Para desarrollo local con Google Cloud CLI, ejecuta `gcloud auth application-default login` con la cuenta que tiene acceso. En producción, usa las credenciales predeterminadas de la identidad del servicio. Si el alojamiento requiere una cuenta de servicio con archivo JSON, guarda el archivo fuera del repositorio y define su ruta con `FIREBASE_STORAGE_CREDENTIALS_FILE`.
3. Instala las dependencias con `python -m pip install -r requirements.txt`. Agrega el nombre del bucket al `.env` del backend y reinicia el servidor.

```dotenv
FIREBASE_STORAGE_BUCKET=miski-wasi.firebasestorage.app
```

Las nuevas fotos subidas y generadas aparecerán en `dish-images/` del bucket. MongoDB conserva la referencia y las fichas siguen usando `/api/images/{id}`. Las fotos guardadas previamente se siguen sirviendo desde GridFS.

Para sembrar datos de prueba, usa `MONGO_DB_NAME=miski_wasi_test` antes de ejecutar `python -m scripts.seed_carta` y `python -m scripts.seed_tables`.
Puedes usar esa base con lectura real. Confirma `MENU_AI_FAKE=0` en el entorno que arranca el backend. Una variable de PowerShell tiene prioridad sobre el valor del archivo `.env`.
Las pruebas unitarias se ejecutan con `python -m unittest discover -s tests`.
