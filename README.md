# TurnApp MVP

Sistema web para reservar y gestionar turnos en barberías. Corresponde a la Actividad 3 de
Análisis y Diseño de Sistemas (Michael Alfonso, Lauren Caballero).

## Funcionalidad principal operativa
**Reserva de turnos con cola en tiempo real**: el cliente elige barbería, barbero, servicio, fecha y
hora; el sistema evita la doble reserva, muestra su posición en la cola y la espera estimada, y el
barbero gestiona su agenda del día.

| Rol | Puede hacer |
|-----|-------------|
| Cliente | Registrarse, iniciar sesión, ver barberías con su cola del día, reservar, ver y cancelar sus turnos |
| Barbero | Iniciar sesión, ver su agenda por fecha, marcar turnos como atendidos o cancelarlos |

## Ejecutar (sin instalar dependencias)
Requiere Python 3.9 o superior.

```bash
python3 server.py        # abre http://127.0.0.1:8000
```

La base SQLite (`turnapp.db`) se crea sola con 3 barberías, 6 barberos y 12 servicios de ejemplo.

Cuentas de **demostración** para el rol barbero (solo desarrollo; cámbielas antes de cualquier uso real):

| Correo | Contraseña |
|--------|-----------|
| barbero1@turnapp.test | Demo1234 |
| barbero2@turnapp.test | Demo1234 |
| barbero3@turnapp.test | Demo1234 |

Los clientes se registran desde la propia interfaz.

## Estructura
```
server.py          Servidor HTTP + API JSON + SQLite (biblioteca estándar)
static/            Frontend: index.html, styles.css (guía de estilos), app.js
tests/test_api.py  14 pruebas de la API (incluye reserva simultánea y permisos)
tests/e2e_capturas.mjs  Prueba de interfaz con Chrome headless + capturas (Node 22+)
```

## Pruebas
```bash
python3 -m unittest tests.test_api -v   # API
node tests/e2e_capturas.mjs             # interfaz (requiere Google Chrome)
```

## API
`POST /api/register`, `POST /api/login`, `POST /api/logout`, `GET /api/me`, `GET /api/shops`,
`GET /api/slots?barber_id=&date=`, `POST /api/turns`, `GET /api/turns/mine`,
`POST /api/turns/{id}/cancel`, `GET /api/barber/agenda?date=`, `POST /api/turns/{id}/status`.

## Decisiones de seguridad y límites conocidos
- Contraseñas con PBKDF2-SHA256 (200 000 iteraciones, sal aleatoria); tokens de sesión aleatorios,
  guardados solo como hash, con vencimiento de 8 horas.
- Consultas SQL parametrizadas; contenido dinámico insertado con `textContent` (sin `innerHTML`).
- Bloqueo temporal tras 5 intentos fallidos de ingreso; límites de tamaño de solicitud.
- La doble reserva se impide en la base de datos (índice único parcial), no solo en el código.
- Las cuentas de barbero solo existen por datos de ejemplo: el registro público siempre crea clientes.
- El servidor escucha solo en `127.0.0.1`. No está preparado para internet: faltan HTTPS, recuperación
  de contraseña, verificación de correo y límite de intentos por IP.
- Fuera del alcance del MVP: notificaciones (WhatsApp/push), pagos, bloqueo de horarios y reportes.
