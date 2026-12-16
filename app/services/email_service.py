import smtplib
from email.message import EmailMessage
from html import escape
from app.core.config import settings
from app.services.order_status import PICKUP_READY
import asyncio
import logging

logger = logging.getLogger(__name__)

class EmailService:
    def send_email_sync(self, to_email: str, subject: str, body: str) -> bool:
        msg = EmailMessage()
        msg['Subject'] = subject
        msg['From'] = f"Miski Wasi <{settings.SMTP_USER}>" # Queda más profesional el remitente
        msg['To'] = to_email
        msg.set_content(body, subtype='html')

        try:
            with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=8) as smtp:
                smtp.login(settings.SMTP_USER, settings.SMTP_PASS)
                smtp.send_message(msg)
        except Exception as e:
            logger.error("Error al enviar correo SMTP (%s)", type(e).__name__)
            return False
        return True

    async def send_order_confirmation(self, order_id: str, customer_email: str, customer_name: str, total: float, *, pickup=False):
        subject = f"¡Recibimos tu pedido! {order_id} - Miski Wasi"
        next_notice = ("Te avisaremos por correo cuando tu pedido esté listo para recojo en nuestro local." if pickup
                       else "Te avisaremos por correo cuando tu pedido esté en camino.")
        
        # Plantilla HTML Profesional
        body = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; border: 1px solid #eaeaea; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 10px rgba(0,0,0,0.05);">
            <div style="background-color: #1a1a1a; padding: 25px; text-align: center;">
                <h1 style="color: #ffffff; margin: 0; font-size: 24px; letter-spacing: 2px;">MISKI WASI</h1>
            </div>
            <div style="padding: 30px; background-color: #ffffff;">
                <h2 style="color: #333333; margin-top: 0; font-size: 22px;">¡Hola {customer_name}! 👋</h2>
                <p style="color: #555555; font-size: 16px; line-height: 1.5;">Tu pedido ha sido recibido con éxito y ya lo estamos procesando.</p>
                
                <div style="background-color: #f8f9fa; padding: 20px; border-left: 5px solid #e67e22; margin: 25px 0; border-radius: 4px;">
                    <p style="margin: 0; font-size: 13px; color: #777; text-transform: uppercase; letter-spacing: 1px;">Código de pedido</p>
                    <p style="margin: 5px 0 0 0; font-size: 22px; font-weight: bold; color: #1a1a1a;">{order_id}</p>
                </div>
                
                <p style="font-size: 18px; color: #333333; margin-bottom: 5px;">Total de tu compra:</p>
                <p style="font-size: 24px; font-weight: 900; color: #e67e22; margin-top: 0;">S/ {total}</p>
                
                <p style="color: #666666; font-size: 15px; margin-top: 30px; line-height: 1.5;">{next_notice}</p>
                
                <hr style="border: 0; border-top: 1px solid #eeeeee; margin: 30px 0;">
                <p style="color: #999999; font-size: 13px; text-align: center; margin: 0;">Gracias por preferir la sazón de Miski Wasi 🍽️</p>
            </div>
        </div>
        """
        if customer_email:
            await asyncio.to_thread(self.send_email_sync, customer_email, subject, body)
        
        admin_subject = f"🔴 NUEVO PEDIDO - {order_id}"
        admin_customer = escape(customer_name) + (f" ({escape(customer_email)})" if customer_email else "")
        admin_body = f"<h2>Nuevo pedido recibido</h2><p>Cliente: {admin_customer}</p><p>Monto: S/ {total}</p><p>Revisa el dashboard para más detalles.</p>"
        await asyncio.to_thread(self.send_email_sync, settings.ADMIN_NOTIFY_EMAIL, admin_subject, admin_body)

    async def send_status_update(self, order_id: str, customer_email: str, customer_name: str, new_status: str, *, pickup=False):
        status_messages = {
            "preparando": ("👨‍🍳 En preparación", "¡Estamos cocinando tu pedido con los mejores ingredientes!"),
            "en_camino": ("🛵 En camino", "¡Tu pedido ya salió de nuestro local! Nuestro repartidor está en ruta."),
            PICKUP_READY: ("Listo para recojo", "Tu pedido ya está listo. Puedes recogerlo en nuestro local."),
            "entregado": ("🍽️ Entregado", "¡Tu pedido ha sido entregado! Esperamos que lo disfrutes mucho."),
            "cancelado": ("❌ Cancelado", "Tu pedido ha sido cancelado. Contáctanos si tienes alguna duda.")
        }
        if pickup:
            status_messages["entregado"] = ("Recogido", "Tu pedido fue recogido en nuestro local. ¡Gracias por tu compra!")
        
        titulo, detalle = status_messages.get(new_status, ("Actualización", f"El estado de tu pedido cambió a: {new_status}"))

        subject = (f"Tu pedido {order_id} está listo para recojo - Miski Wasi" if new_status == PICKUP_READY
                   else f"Actualización de tu pedido {order_id} - Miski Wasi")
        body = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; border: 1px solid #eaeaea; border-radius: 12px; overflow: hidden;">
            <div style="background-color: #1a1a1a; padding: 20px; text-align: center;">
                <h1 style="color: #ffffff; margin: 0; font-size: 20px; letter-spacing: 2px;">MISKI WASI</h1>
            </div>
            <div style="padding: 30px; background-color: #ffffff; text-align: center;">
                <h2 style="color: #333333; margin-top: 0;">¡Hola {customer_name}!</h2>
                <p style="color: #555555; font-size: 16px;">Hay novedades sobre tu pedido <b>{order_id}</b>:</p>
                
                <div style="background-color: #fef5e7; padding: 25px; border-radius: 8px; margin: 25px 0;">
                    <h3 style="color: #e67e22; margin-top: 0; font-size: 22px;">{titulo}</h3>
                    <p style="color: #333333; font-size: 16px; margin-bottom: 0;">{detalle}</p>
                </div>
                
                <hr style="border: 0; border-top: 1px solid #eeeeee; margin: 30px 0;">
                <p style="color: #999999; font-size: 13px;">Miski Wasi - Llevando el mejor sabor a tu mesa.</p>
            </div>
        </div>
        """
        await asyncio.to_thread(self.send_email_sync, customer_email, subject, body)
