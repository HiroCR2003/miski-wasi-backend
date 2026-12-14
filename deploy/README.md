# Despliegue de Miski Wasi

Proyecto Google Cloud y Firebase `miski-wasi`, región `us-central1` (Iowa) para el backend y Atlas. Firebase Hosting publica el frontend. Cloud Run sirve la API y WebSocket, usa la identidad `miski-wasi-run` para acceder al bucket y sale a Atlas por Direct VPC egress y Cloud NAT con una IP fija. El bucket de fotos existente sigue en `us-east1` (Carolina del Sur). Las operaciones entre el backend y el bucket generan tráfico entre regiones de EE. UU., con un costo esperado bajo para el volumen de fotos. [Precios de transferencia de Cloud Storage](https://cloud.google.com/storage/pricing#network-pricing)

## Fase 1 local

Los scripts PowerShell 5.1 imprimen el plan si se ejecutan sin `-Apply`. En ese modo funcionan sin autenticación ni CLI de Google Cloud. El comando `migrate_to_atlas.py --help` funciona sin conectarse. El modo `--dry-run` del migrador sí se conecta a ambas bases para contar documentos y se usa en la fase 2.

En Windows PowerShell 5.1, ejecuta los scripts directamente en la terminal, sin agregar `2>&1`. Con `$ErrorActionPreference = 'Stop'`, esa redirección puede convertir el progreso que `gcloud` escribe en stderr en un error que detenga el script, aunque el comando siga funcionando.

Desde el backend puedes probar la imagen con valores ficticios. El endpoint de salud responde sin consultar MongoDB. Las tareas de mantenimiento se cancelan al detener la aplicación.

```powershell
docker build -t miski-wasi-api:local .
docker run --rm -d --name miski-wasi-api-local -p 127.0.0.1:8080:8080 -e ADMIN_TOKEN=test-admin -e SMTP_USER=test@example.com -e SMTP_PASS=test-only -e ADMIN_NOTIFY_EMAIL=admin@example.com miski-wasi-api:local
try {
    # Espera a que arranque el contenedor antes de consultar.
    Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8080/health
} finally {
    docker stop miski-wasi-api-local
}
```

## Fase 2 manual

1. Confirma que tienes acceso de administración a `miski-wasi`, una cuenta de facturación de Google Cloud activa y Firebase Hosting inicializado. Comprueba que el plan de Firebase permite usar el bucket existente. Instala Google Cloud CLI y Node.js y autentícate con `gcloud auth login` y `npx firebase-tools login`. El usuario de despliegue necesita permisos sobre los recursos y permiso para actuar como las cuentas de servicio de Run y Scheduler.
2. Confirma el nombre del bucket en Firebase Storage y defínelo en PowerShell con `$env:FIREBASE_STORAGE_BUCKET = 'nombre-del-bucket'`. Ejecuta `.\deploy\1-setup-gcp.ps1 -Apply`. Habilita las API, prepara Artifact Registry, la identidad de Run, la red, la subred y Cloud NAT. Otorga permisos de objetos a Run solo en el bucket y acceso a cada secreto por separado. Da permiso de escritura en el repositorio de imágenes a la cuenta predeterminada de Cloud Build. Si la organización restringe esa cuenta, comprueba que pueda leer la fuente de Cloud Build y escribir sus registros.
3. Usa el clúster Atlas Flex ya creado en Google Cloud Iowa (`us-central1`) y confirma su medio de pago. Crea un usuario de base de datos con `readWrite` solo sobre la base de Miski Wasi. En **Network Access**, agrega la IP de NAT que imprimió el script con máscara `/32`. Para migrar directamente desde tu PC, agrega temporalmente también su IP pública `/32` y retírala al terminar. La lista final debe quedar con la IP de NAT. [Regiones de Google Cloud en Atlas](https://www.mongodb.com/docs/atlas/reference/google-gcp/)
4. Ejecuta `.\deploy\2-set-secrets.ps1 -Apply`. El script pide los valores de forma oculta y los envía por la entrada estándar de Google Cloud CLI. Pega la URI de Atlas para `MONGO_URI` y usa una contraseña de aplicación de Gmail para `SMTP_PASS`. Si migras personal existente, conserva el valor anterior de `STAFF_PIN_KEY` para mantener los PIN. Para Web Push, conserva el par VAPID o vuelve a suscribir los dispositivos con el nuevo par. Puedes omitir las claves de IA y de Web Push.
5. Detén las escrituras a ambas bases y guarda un respaldo antes de migrar. Desde el backend ejecuta `.\.venv\Scripts\python.exe deploy\migrate_to_atlas.py --dry-run`, revisa los conteos y después repite con `--apply`. La base de origen y la de destino se llaman `miski_wasi` por defecto. Puedes cambiarlas con `--source-db` y `--target-db`. Las URI se solicitan sin eco o se toman de `MONGO_SOURCE_URI` y `MONGO_ATLAS_URI` si ya están en el entorno. Comprueba los conteos y retira la IP temporal de tu PC.
6. Define en la sesión los valores públicos que deban diferir de los predeterminados de `3-deploy-backend.ps1`, como `MONGO_DB_NAME`, `WEB_PUSH_PUBLIC_KEY`, `WEB_PUSH_SUBJECT` y `ADMIN_NOTIFY_EMAIL`. Mantén `FIREBASE_STORAGE_BUCKET` con el valor del paso 2. Ejecuta `.\deploy\3-deploy-backend.ps1 -Apply`. Cloud Build produce una imagen con un tag único y `.gcloudignore` limita los archivos subidos a los de producción. Cloud Run usa 1 vCPU, 512 MiB, facturación por instancia, mínimo 0 y máximo 1, afinidad de sesión, un worker y timeout de 3600 segundos. La revisión fija las versiones de los secretos. Después de una rotación debes desplegar otra revisión para usar las nuevas versiones. Comprueba la URL del servicio y el acceso a Atlas y al bucket antes de publicar el frontend.
7. Ejecuta `.\deploy\4-scheduler.ps1 -Apply`. Crea dos trabajos en `America/Lima`. De lunes a viernes a las 11:40 ponen el mínimo en 1, y todos los días a las 17:00 lo dejan en 0; sábados y domingos el servicio queda dormido. Los trabajos usan OAuth y envían un `PATCH` a `scaling.minInstanceCount`. La cuenta de Scheduler recibe `run.services.update` solo sobre este servicio y `roles/iam.serviceAccountUser` solo sobre la cuenta de ejecución `miski-wasi-run`. Cloud Run comprueba el permiso `iam.serviceAccounts.actAs` sobre esa cuenta al procesar el `PATCH`. Si el permiso se concedió a mano, el script puede volver a aplicar el mismo vínculo.
8. En el frontend copia `.env.production.example` a `.env.production` y configura `VITE_API_BASE_URL` con la URL HTTPS de Cloud Run y el sufijo `/api`. La misma URL permite derivar `wss://`. Conserva `VITE_PUBLIC_URL=https://miski-wasi.web.app` para los QR. Restringe la llave de Maps por referrer a los dominios y a las API que uses. Ejecuta `.\deploy-frontend.ps1 -Apply`. El script compila en modo producción y publica con `npx firebase-tools`. Verifica un enlace QR profundo, el panel de administración, los correos y las fotos.

El migrador descubre las colecciones por nombre, incluidas las de GridFS y los contadores. Copia documentos e índices en colecciones temporales, verifica sus conteos y publica cada colección con un renombrado atómico. Reserva espacio para la copia, especialmente si reemplazas datos en Flex. La publicación de toda la base no es una transacción. Si se interrumpe después de publicar alguna colección, revisa el destino antes de reanudar. `--replace` autoriza sustituir colecciones con datos y requiere `--apply`. Las colecciones internas de MongoDB quedan fuera y los tipos especiales, como series de tiempo, se rechazan antes de escribir. Las fotos existentes en GridFS se copian aunque se use Firebase para las nuevas.

## Sonda de arranque de Cloud Run

Cloud Run consulta `/api/health/ready` en el puerto 8080 cada 2 segundos, con un máximo de 2 segundos por intento. La instancia recibe tráfico tras el primer ping correcto a MongoDB. Si fallan los 60 intentos (unos 120 segundos), Cloud Run detiene el contenedor. `/health` y `/api/health` comprueban que el proceso responde sin consultar MongoDB.

Si la imagen del servicio ya incluye `/api/health/ready`, puedes aplicar la sonda sin volver a compilar ni publicar la imagen. Cloud Run crea una revisión con la configuración actualizada.

```powershell
gcloud run services update miski-wasi-api --project=miski-wasi --region=us-central1 --startup-probe=httpGet.path=/api/health/ready,httpGet.port=8080,periodSeconds=2,timeoutSeconds=2,failureThreshold=60
```

## Comprobar el cierre

1. Después de las 17:00 en Lima, revisa el historial de `miski-wasi-api-close` en Cloud Scheduler y confirma que la última ejecución terminó correctamente. En Cloud Run, comprueba que el mínimo del servicio quedó en 0.
2. Cierra el panel, la vista de mozo y las pestañas que mantengan WebSockets o consulten la API. En **Cloud Run → Métricas → Recuento de instancias**, espera el descenso de instancias activas e inactivas a 0. Cloud Run puede tardar hasta unos 15 minutos de inactividad. Una consulta de salud o un monitor externo también puede iniciar una instancia. [Escalado de Cloud Run](https://docs.cloud.google.com/run/docs/about-instance-autoscaling) · [WebSockets](https://docs.cloud.google.com/run/docs/triggering/websockets)

## Volver a la revisión anterior

Identifica una revisión anterior que haya funcionado y envíale el 100 % del tráfico. Conserva habilitadas las versiones de secretos que usa esa revisión. Si cambió el esquema o los datos de MongoDB, comprueba su compatibilidad antes de dirigir tráfico. Hosting tiene un historial de versiones con rollback independiente en la consola de Firebase.

```powershell
gcloud run revisions list --project=miski-wasi --region=us-central1 --service=miski-wasi-api
gcloud run services update-traffic miski-wasi-api --project=miski-wasi --region=us-central1 --to-revisions=REVISION_ANTERIOR=100
```

## Estimación mensual

- **Cloud Run.** Una instancia de 1 vCPU y 512 MiB durante 5 h 20 min diarios suma unas 160 horas en 30 días. Con las tarifas públicas de referencia da cerca de **USD 11 antes del nivel gratuito**, sin contar actividad fuera de ese horario. [Precios de Cloud Run](https://cloud.google.com/run/pricing)
- **Cloud NAT.** Una IPv4 de NAT a USD 0,005 por hora cuesta unos **USD 3,60 en 30 días**. Se añaden el uso de la puerta de enlace, USD 0,045 por GiB procesado y la transferencia de salida aplicable. El mínimo de Run en 0 no libera la IP. [Precios de Cloud NAT](https://cloud.google.com/nat/pricing)
- **Atlas Flex.** **USD 8 a 30 por 30 días** según el uso, con un máximo de 5 GB de almacenamiento. [Precios de Atlas Flex](https://www.mongodb.com/docs/atlas/billing/atlas-flex-costs/)
- **Otros servicios.** Dos trabajos de Scheduler caben en los tres trabajos gratuitos si la cuenta aún dispone de esa cuota. Pueden aplicar cargos adicionales por compilación, almacenamiento de imágenes y fotos, secretos, registros, tráfico de Hosting y mapas. [Precios de Cloud Scheduler](https://cloud.google.com/scheduler/pricing) · [Precios de Firebase](https://firebase.google.com/pricing)
