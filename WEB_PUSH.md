# Avisos de pedidos para mozos

Instala las dependencias de `requirements.txt` y genera un par VAPID con `python -m scripts.generate_push_keys`. Guarda la salida en el entorno privado del backend junto con `WEB_PUSH_SUBJECT=mailto:correo-del-restaurante@ejemplo.com`. Usa un correo operativo del restaurante. Conserva el mismo par entre reinicios y despliegues. Si reemplazas las claves, cada celular debe activar los avisos otra vez. La clave privada solo va en el backend.

Sirve el sitio por HTTPS. En iPhone o iPad, abre `/mozo` en Safari, agrega la página a la pantalla de inicio y ábrela desde el icono. Entra con el PIN de mozo, marca **Sonido y vibración** y acepta el permiso. Una vez activado, el icono junto a la casilla permite **Enviar aviso de prueba**. Cerrar sesión elimina el registro de avisos de ese navegador. Cerrar la página conserva el registro.

Cada pedido nuevo enviado por un cliente desde el QR genera un aviso a los mozos activos que dieron permiso. Incluye la mesa y si el pedido requiere confirmación. Al tocarlo se abre esa mesa. El sonido de un aviso push depende de los ajustes de notificaciones del celular.
