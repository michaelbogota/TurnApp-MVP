# TurnApp MVP

Sistema web para reservar y gestionar turnos en barberías. Corresponde a la Actividad 3 de
Análisis y Diseño de Sistemas (Michael Alfonso, Lauren Caballero).

**Sitio desplegado:** https://c2ekeq5tvj3aajm5k72ntgwesy0mvwnn.lambda-url.us-east-1.on.aws/

## Funcionalidad principal operativa
**Reserva de turnos con cola en tiempo real**: el cliente elige barbería, barbero, servicio, fecha y
hora; el sistema evita la doble reserva, muestra su posición en la cola y la espera estimada, y el
barbero gestiona su agenda del día.

| Rol | Puede hacer |
|-----|-------------|
| Cliente | Registrarse, iniciar sesión, ver barberías con su cola del día, reservar, ver y cancelar sus turnos |
| Barbero | Iniciar sesión, ver su agenda por fecha, marcar turnos como atendidos o cancelarlos |

## Dos formas de ejecutarlo (misma interfaz y misma API)

| | Local | AWS (sitio público) |
|--|-------|---------------------|
| Servidor | `server.py` (Python, biblioteca estándar) | `aws/lambda_function.py` (AWS Lambda con URL de función, HTTPS) |
| Datos | SQLite (`turnapp.db`) | DynamoDB, una tabla (`turnapp-data`) |
| Doble reserva | Índice único parcial | Escritura condicional dentro de una transacción |
| Zona horaria | La del equipo | Colombia (UTC-5) fija en el código |

### Local (sin instalar dependencias, Python 3.9+)
```bash
python3 server.py        # abre http://127.0.0.1:8000
```
Cuentas de **demostración** de barbero en local (solo desarrollo): `barbero1@turnapp.test`,
`barbero2@turnapp.test`, `barbero3@turnapp.test`, contraseña `Demo1234`. Los clientes se registran
desde la interfaz.

### AWS
```bash
ALERT_EMAIL=<correo> AWS_PROFILE=<perfil> ./aws/deploy.sh   # crea o actualiza todo (idempotente), instala la protección y escribe la URL en aws/.deploy-url
AWS_PROFILE=<perfil> ./aws/reactivar.sh     # vuelve a encender el sitio si el interruptor de emergencia lo apagó
AWS_PROFILE=<perfil> ./aws/teardown.sh --yes   # elimina todos los recursos turnapp
python3 aws/limpiar_datos_de_prueba.py [--todo]  # borra datos de pruebas (o toda la tabla con --todo)
```
En AWS la contraseña de las cuentas de barbero se genera al desplegar y queda en `aws/.deploy-secrets`
(no se sube a Git). Recursos creados, todos con prefijo `turnapp`: tabla DynamoDB, rol IAM con permisos
mínimos, función Lambda con su URL, y grupo de logs con retención de 7 días.

**Control de costos.** La tabla usa capacidad aprovisionada (15 RCU y 15 WCU), dentro del cupo gratuito
de DynamoDB de 25 y 25 por región; si se excede, DynamoDB limita las solicitudes en lugar de cobrarlas.
Lambda usa 512 MB y 10 s máximo. Revise su facturación: los límites gratuitos dependen del plan de la
cuenta. Para dejar de pagar cualquier recurso, ejecute `teardown.sh --yes`.

**Protección contra uso masivo (ataques de denegación de servicio o de billetera).**
1. Límite por IP en el código: 60 intentos de ingreso, 30 registros y 600 solicitudes de API por minuto; al excederlo responde 429 sin calcular el hash de contraseñas.
2. Tiempo máximo de 6 s por invocación, reintentos acotados y capacidad aprovisionada de DynamoDB (limita en lugar de cobrar).
3. Interruptor de emergencia: 3 alarmas de CloudWatch (ráfaga de 600 invocaciones por minuto, tráfico sostenido de 200 por minuto durante 10 minutos y saturación de 30 rechazos por minuto) publican en un tema SNS que activa la función `turnapp-guard`, la cual pone la concurrencia de `turnapp` en 0 (solo de ella). El sitio responde 429 hasta ejecutar `./aws/reactivar.sh`. Si se define `ALERT_EMAIL` al desplegar, además se envía un aviso (hay que confirmar la suscripción desde el correo).

Límites conocidos: la alarma tarda entre 1 y 3 minutos en reaccionar; un ataque desde muchas IP lo frena el interruptor, no el límite por IP; el interruptor también deja sin servicio a usuarios legítimos; y la cuota de concurrencia de la cuenta (10) se comparte con las demás funciones de la misma cuenta. Solicitar un aumento de cuota permitiría reservar un tope solo para `turnapp`. Peor caso sin intervención, con 10 ejecuciones saturadas: unos US$7 por día (estimación con precios públicos).

## Estructura
```
server.py              Servidor local: HTTP + API JSON + SQLite
aws/lambda_function.py Misma API en AWS Lambda + DynamoDB (sirve también la carpeta static/)
aws/deploy.sh          Despliegue; teardown.sh lo deshace; proteccion.sh, guard_function.py y reactivar.sh (interruptor); limpiar_datos_de_prueba.py limpia datos
static/                Frontend: index.html, styles.css (guía de estilos), app.js
tests/test_api.py      14 pruebas de la API (local o contra una URL desplegada)
tests/e2e_capturas.mjs Prueba de interfaz con Chrome headless + capturas (Node 22+)
```

## Pruebas
```bash
python3 -m unittest tests.test_api -v          # API contra servidor local con base temporal
node tests/e2e_capturas.mjs                    # interfaz, local (requiere Google Chrome)

# Contra el sitio desplegado (usan correos y fechas únicos por corrida):
export TURNAPP_URL=https://<id>.lambda-url.us-east-1.on.aws
export TURNAPP_BARBER_PASSWORD=<contraseña en aws/.deploy-secrets>
python3 -m unittest tests.test_api -v
node tests/e2e_capturas.mjs
```
Resultado: 14 de 14 pruebas de API y 7 de 7 de interfaz en local; en AWS, 15 de 15 (se suma la prueba del límite por IP, que deja esa IP limitada hasta por un minuto) y 7 de 7.
Diferencia conocida: ante una ruta con `..%2f`, AWS responde 400 en su borde y el servidor local 404;
en ambos casos se rechaza.

## API
`POST /api/register`, `POST /api/login`, `POST /api/logout`, `GET /api/me`, `GET /api/shops`,
`GET /api/slots?barber_id=&date=`, `POST /api/turns`, `GET /api/turns/mine`,
`POST /api/turns/{id}/cancel`, `GET /api/barber/agenda?date=`, `POST /api/turns/{id}/status`.

## Decisiones de seguridad y límites conocidos
- Contraseñas con PBKDF2-SHA256 (200 000 iteraciones, sal aleatoria); tokens de sesión aleatorios,
  guardados solo como hash, con vencimiento de 8 horas.
- Consultas parametrizadas / expresiones de DynamoDB con valores separados; contenido dinámico con
  `textContent` (sin `innerHTML`); cabeceras CSP, X-Frame-Options y nosniff; HTTPS en AWS.
- Bloqueo temporal tras 5 intentos fallidos de ingreso por correo; límite de tamaño de solicitud.
- El registro público siempre crea clientes; las cuentas de barbero existen solo como datos de ejemplo.
- Faltan, para uso real: recuperación de contraseña, verificación de correo, límite de intentos por IP,
  copias de seguridad y un módulo de administración.
- Fuera del alcance del MVP: notificaciones (WhatsApp/push), pagos, bloqueo de horarios y reportes.
- En AWS, un turno cancelado desaparece de la agenda del barbero (el cliente sí lo ve como cancelado).
