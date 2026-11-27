"""TurnApp en AWS: Lambda (URL de funcion) + DynamoDB (una sola tabla).

Expone la MISMA API que server.py y sirve el MISMO frontend (carpeta static/), de modo que la
interfaz no cambia. Diferencias de implementacion:
  * La doble reserva se evita con una escritura condicional: cada horario ocupado es un item
    unico (pk=BD#barbero#fecha, sk=T#hora) creado en una transaccion junto al turno del cliente.
  * Sesiones, intentos fallidos y turnos viven en DynamoDB (Lambda no conserva memoria).
  * La hora se calcula en zona horaria de Colombia (UTC-5), no en la de Lambda (UTC).
"""
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import time
import traceback
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

TABLE_NAME = os.environ.get("TABLE_NAME", "turnapp-data")
BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
TZ = timezone(timedelta(hours=-5))  # Colombia no tiene horario de verano

SLOTS = [f"{h:02d}:{m:02d}" for h in range(9, 18) for m in (0, 30)]
SESSION_TTL = 8 * 3600
MAX_BODY = 10_000
MAX_ACTIVE_TURNS = 3
CANCEL_MIN_MINUTES = 30
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TURN_ID_RE = re.compile(r"^(\d+)_(\d{4}-\d{2}-\d{2})_(\d{4})_[0-9a-f]{6}$")

# Catalogo fijo (mismos identificadores que el seed de server.py)
SHOPS = {1: ("Barbería El Estilo", "Suba"), 2: ("Fade Masters", "Chapinero"), 3: ("BarberKing", "Kennedy")}
BARBERS = {1: (1, "Andrés"), 2: (1, "Mauricio"), 3: (2, "Felipe"), 4: (2, "Daniel"), 5: (3, "Camilo"), 6: (3, "Jhon")}
_SERVICE_TYPES = [("Corte clásico", 18000, 30), ("Corte + barba", 28000, 45), ("Diseño personalizado", 35000, 60), ("Barba", 15000, 20)]
SERVICES = {}  # id -> (shop_id, name, price, minutes)
for _shop in SHOPS:
    for _i, (_n, _p, _m) in enumerate(_SERVICE_TYPES):
        SERVICES[(_shop - 1) * 4 + _i + 1] = (_shop, _n, _p, _m)
BARBER_ACCOUNTS = {"barbero1@turnapp.test": 1, "barbero2@turnapp.test": 3, "barbero3@turnapp.test": 5}

_dynamo = boto3.resource("dynamodb", config=Config(retries={"max_attempts": 4, "mode": "standard"}))
table = _dynamo.Table(TABLE_NAME)
# Cliente sin reintentos para el contador de solicitudes: si DynamoDB limita, se rechaza al instante (barato)
rate_table = boto3.resource("dynamodb", config=Config(retries={"max_attempts": 1})).Table(TABLE_NAME)
client = _dynamo.meta.client
_barber_hash = None


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def require(cond, status, msg):
    if not cond:
        raise ApiError(status, msg)


def now():
    return datetime.now(TZ).replace(tzinfo=None)


def today():
    return now().date().isoformat()


def clean_text(value, field, lo, hi):
    require(isinstance(value, str), 400, f"{field} inválido")
    value = value.strip()
    require(lo <= len(value) <= hi, 400, f"{field} debe tener entre {lo} y {hi} caracteres")
    return value


def parse_date(value):
    require(isinstance(value, str) and DATE_RE.match(value), 400, "Fecha inválida (use AAAA-MM-DD)")
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "Fecha inválida")


def in_range(d):
    t = now().date()
    return t <= d <= t + timedelta(days=30)


def slot_is_past(d, t):
    return datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M") <= now()


def hash_pw(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"{salt}${digest.hex()}"


def check_pw(password, stored):
    salt, _ = stored.split("$")
    return hmac.compare_digest(hash_pw(password, salt), stored)


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def ttl_for(date_iso):
    return int(datetime.strptime(date_iso, "%Y-%m-%d").replace(tzinfo=TZ).timestamp()) + 7 * 86400


def code_of(e):
    return e.response.get("Error", {}).get("Code", "")


# Límite de solicitudes por IP y por minuto (frena inundaciones desde una sola dirección y el costo del PBKDF2)
RATE_LIMITS = {"login": 60, "register": 30, "api": 600}
RATE_WINDOW = 60


def rate_limit(ip, scope):
    slot = int(time.time() // RATE_WINDOW)
    try:
        res = rate_table.update_item(
            Key={"pk": f"RATE#{scope}#{ip}", "sk": str(slot)}, UpdateExpression="ADD n :one SET #t = :ttl",
            ExpressionAttributeNames={"#t": "ttl"}, ExpressionAttributeValues={":one": 1, ":ttl": (slot + 2) * RATE_WINDOW},
            ReturnValues="UPDATED_NEW")
    except ClientError as e:
        if code_of(e) in ("ProvisionedThroughputExceededException", "ThrottlingException", "RequestLimitExceeded"):
            raise ApiError(429, "Demasiadas solicitudes. Espere un minuto e intente de nuevo")
        raise
    require(int(res["Attributes"]["n"]) <= RATE_LIMITS[scope], 429, "Demasiadas solicitudes. Espere un minuto e intente de nuevo")


# ---------------------------------------------------------------- sesion
def current_user(headers):
    auth = headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None, None
    token = auth[7:]
    item = table.get_item(Key={"pk": f"SESS#{sha(token)}", "sk": "S"}).get("Item")
    if not item or item["expires"] <= time.time():
        return None, token
    return {"email": item["email"], "name": item["name"], "role": item["role"],
            "barber_id": int(item["barber_id"]) if "barber_id" in item else None}, token


# ---------------------------------------------------------------- endpoints
def register(user, body, **_):
    name = clean_text(body.get("name"), "Nombre", 2, 80)
    email = clean_text(body.get("email"), "Correo", 5, 320).lower()
    password = body.get("password")
    require(EMAIL_RE.match(email), 400, "Correo inválido")
    require(isinstance(password, str) and 8 <= len(password) <= 128
            and re.search(r"[A-Za-z]", password) and re.search(r"\d", password),
            400, "La contraseña debe tener 8 o más caracteres, con letras y números")
    require(email not in BARBER_ACCOUNTS, 409, "Ese correo ya está registrado")
    try:
        table.put_item(Item={"pk": f"USER#{email}", "sk": "PROFILE", "name": name, "pw": hash_pw(password), "role": "cliente"},
                       ConditionExpression="attribute_not_exists(pk)")
    except ClientError as e:
        if code_of(e) == "ConditionalCheckFailedException":
            raise ApiError(409, "Ese correo ya está registrado")
        raise
    return 201, {"ok": True}


def login(user, body, **_):
    global _barber_hash
    email = clean_text(body.get("email"), "Correo", 5, 320).lower()
    password = body.get("password")
    require(isinstance(password, str) and 0 < len(password) <= 128, 400, "Contraseña inválida")
    lock_key = {"pk": f"LOCK#{email}", "sk": "L"}
    lock = table.get_item(Key=lock_key).get("Item") or {}
    require(float(lock.get("locked_until", 0)) <= time.time(), 429, "Demasiados intentos. Espere un minuto e intente de nuevo")

    profile = None
    if email in BARBER_ACCOUNTS:
        demo = os.environ.get("BARBER_DEMO_PASSWORD")
        if demo:
            _barber_hash = _barber_hash or hash_pw(demo)
            profile = {"name": f"Barbero Demo {list(BARBER_ACCOUNTS).index(email) + 1}", "pw": _barber_hash,
                       "role": "barbero", "barber_id": BARBER_ACCOUNTS[email]}
    else:
        profile = table.get_item(Key={"pk": f"USER#{email}", "sk": "PROFILE"}).get("Item")

    if not profile or not check_pw(password, profile["pw"]):
        tries = int(lock.get("tries", 0)) + 1
        table.put_item(Item={**lock_key, "tries": tries, "locked_until": int(time.time()) + 60 if tries >= 5 else 0,
                             "ttl": int(time.time()) + 3600})
        raise ApiError(401, "Correo o contraseña incorrectos")
    if lock:
        table.delete_item(Key=lock_key)

    token = secrets.token_urlsafe(32)
    session = {"pk": f"SESS#{sha(token)}", "sk": "S", "email": email, "name": profile["name"], "role": profile["role"],
               "expires": int(time.time()) + SESSION_TTL, "ttl": int(time.time()) + SESSION_TTL}
    if profile["role"] == "barbero":
        session["barber_id"] = int(profile["barber_id"])
    table.put_item(Item=session)
    return 200, {"token": token, "user": {"name": profile["name"], "role": profile["role"]}}


def logout(user, body, token=None, **_):
    if token:
        table.delete_item(Key={"pk": f"SESS#{sha(token)}", "sk": "S"})
    return 200, {"ok": True}


def me(user, body, **_):
    require(user, 401, "Sesión no válida")
    return 200, {"name": user["name"], "role": user["role"]}


def shops(user, body, **_):
    day = today()
    out = []
    for sid, (sname, zone) in SHOPS.items():
        barbers = []
        for bid, (shop_id, bname) in BARBERS.items():
            if shop_id != sid:
                continue
            waiting = table.query(KeyConditionExpression=Key("pk").eq(f"BD#{bid}#{day}"),
                                  FilterExpression=Attr("status").eq("pendiente"), Select="COUNT")["Count"]
            barbers.append({"id": bid, "name": bname, "waiting": waiting})
        services = [{"id": i, "name": n, "price": p, "minutes": m} for i, (s, n, p, m) in SERVICES.items() if s == sid]
        out.append({"id": sid, "name": sname, "zone": zone, "barbers": barbers, "services": services})
    return 200, out


def slots(user, body, query=None, **_):
    barber_id = (query or {}).get("barber_id", "")
    require(barber_id.isdigit() and int(barber_id) in BARBERS, 400, "barber_id inválido")
    d = parse_date((query or {}).get("date", ""))
    require(in_range(d), 400, "Fecha fuera del rango permitido (30 días)")
    res = table.query(KeyConditionExpression=Key("pk").eq(f"BD#{barber_id}#{d.isoformat()}"), ProjectionExpression="sk")
    taken = {i["sk"][2:] for i in res["Items"]}
    return 200, [{"time": t, "available": t not in taken and not slot_is_past(d.isoformat(), t)} for t in SLOTS]


def create_turn(user, body, **_):
    require(user and user["role"] == "cliente", 403, "Solo los clientes pueden reservar")
    barber_id, service_id = body.get("barber_id"), body.get("service_id")
    require(isinstance(barber_id, int) and isinstance(service_id, int), 400, "Barbero o servicio inválido")
    d = parse_date(body.get("date"))
    t = body.get("time")
    require(t in SLOTS, 400, "Hora inválida")
    require(in_range(d), 400, "Fecha fuera del rango permitido (30 días)")
    day = d.isoformat()
    require(not slot_is_past(day, t), 400, "Esa hora ya pasó")
    b, s = BARBERS.get(barber_id), SERVICES.get(service_id)
    require(b and s and b[0] == s[0], 400, "El barbero y el servicio no pertenecen a la misma barbería")
    active = table.query(KeyConditionExpression=Key("pk").eq(f"UT#{user['email']}") & Key("sk").gte(today()),
                         FilterExpression=Attr("status").eq("pendiente"), Select="COUNT")["Count"]
    require(active < MAX_ACTIVE_TURNS, 409, f"Ya tiene {MAX_ACTIVE_TURNS} turnos activos; cancele alguno para reservar otro")

    turn_id = f"{barber_id}_{day}_{t[:2]}{t[3:]}_{secrets.token_hex(3)}"
    common = {"id": turn_id, "date": day, "time": t, "status": "pendiente", "barber_id": barber_id, "barber": b[1],
              "shop": SHOPS[b[0]][0], "service": s[1], "price": s[2], "minutes": s[3], "client": user["name"],
              "owner": user["email"], "ttl": ttl_for(day)}
    try:
        client.transact_write_items(TransactItems=[
            {"Put": {"TableName": TABLE_NAME, "Item": {"pk": f"BD#{barber_id}#{day}", "sk": f"T#{t}", **common},
                     "ConditionExpression": "attribute_not_exists(pk)"}},
            {"Put": {"TableName": TABLE_NAME, "Item": {"pk": f"UT#{user['email']}", "sk": f"{day}#{t}#{turn_id}", **common}}},
        ])
    except ClientError as e:
        if code_of(e) == "TransactionCanceledException":
            raise ApiError(409, "Ese horario acaba de ser tomado. Elija otro")
        raise
    return 201, {"id": turn_id}


def _public(item):
    keys = ("id", "date", "time", "status", "barber_id", "shop", "barber", "service", "price", "minutes", "client")
    return {k: item[k] for k in keys if k in item}


def my_turns(user, body, **_):
    require(user and user["role"] == "cliente", 403, "Solo los clientes tienen turnos propios")
    items = table.query(KeyConditionExpression=Key("pk").eq(f"UT#{user['email']}"), ScanIndexForward=False, Limit=50)["Items"]
    day, out = today(), []
    for it in items:
        row = _public(it)
        if it["status"] == "pendiente" and it["date"] == day:
            ahead = table.query(KeyConditionExpression=Key("pk").eq(f"BD#{it['barber_id']}#{day}") & Key("sk").lt(f"T#{it['time']}"),
                                FilterExpression=Attr("status").eq("pendiente"))["Items"]
            row["position"] = len(ahead) + 1
            row["wait_minutes"] = int(sum(a["minutes"] for a in ahead))
        out.append(row)
    return 200, out


def _parse_turn_id(turn_id):
    m = TURN_ID_RE.match(turn_id or "")
    require(m, 404, "Turno no encontrado")
    hhmm = m.group(3)
    return int(m.group(1)), m.group(2), f"{hhmm[:2]}:{hhmm[2:]}"


def _slot_key(barber_id, day, t):
    return {"pk": f"BD#{barber_id}#{day}", "sk": f"T#{t}"}


def _close_turn(slot, new_status):
    """Cierra un turno pendiente: 'atendido' conserva el horario ocupado; 'cancelado' lo libera."""
    user_key = {"pk": f"UT#{slot['owner']}", "sk": f"{slot['date']}#{slot['time']}#{slot['id']}"}
    names = {"#s": "status"}
    slot_key = _slot_key(slot["barber_id"], slot["date"], slot["time"])
    slot_op = ({"Update": {"TableName": TABLE_NAME, "Key": slot_key, "UpdateExpression": "SET #s = :new",
                           "ConditionExpression": "#s = :pend AND #i = :id",
                           "ExpressionAttributeNames": {**names, "#i": "id"}, "ExpressionAttributeValues": {":new": new_status, ":pend": "pendiente", ":id": slot["id"]}}}
               if new_status == "atendido" else
               {"Delete": {"TableName": TABLE_NAME, "Key": slot_key, "ConditionExpression": "#s = :pend AND #i = :id",
                           "ExpressionAttributeNames": {**names, "#i": "id"}, "ExpressionAttributeValues": {":pend": "pendiente", ":id": slot["id"]}}})
    try:
        client.transact_write_items(TransactItems=[slot_op, {"Update": {
            "TableName": TABLE_NAME, "Key": user_key, "UpdateExpression": "SET #s = :new", "ConditionExpression": "attribute_exists(pk)",
            "ExpressionAttributeNames": names, "ExpressionAttributeValues": {":new": new_status}}}])
    except ClientError as e:
        if code_of(e) == "TransactionCanceledException":
            raise ApiError(409, "El turno ya fue cerrado")
        raise


def cancel_turn(user, body, turn_id=None, **_):
    require(user and user["role"] == "cliente", 403, "No autorizado")
    barber_id, day, t = _parse_turn_id(turn_id)
    slot = table.get_item(Key=_slot_key(barber_id, day, t), ConsistentRead=True).get("Item")
    if not slot or slot["id"] != turn_id or slot["owner"] != user["email"]:
        mine = table.get_item(Key={"pk": f"UT#{user['email']}", "sk": f"{day}#{t}#{turn_id}"}).get("Item")
        require(mine, 404, "Turno no encontrado")
        raise ApiError(409, "Solo se pueden cancelar turnos pendientes")
    require(slot["status"] == "pendiente", 409, "Solo se pueden cancelar turnos pendientes")
    require(datetime.strptime(f"{day} {t}", "%Y-%m-%d %H:%M") - now() >= timedelta(minutes=CANCEL_MIN_MINUTES), 409,
            f"Solo se puede cancelar hasta {CANCEL_MIN_MINUTES} minutos antes del turno")
    _close_turn(slot, "cancelado")
    return 200, {"ok": True}


def barber_agenda(user, body, query=None, **_):
    require(user and user["role"] == "barbero", 403, "No autorizado")
    d = parse_date((query or {}).get("date") or today())
    items = table.query(KeyConditionExpression=Key("pk").eq(f"BD#{user['barber_id']}#{d.isoformat()}"), ConsistentRead=True)["Items"]
    return 200, [_public(i) for i in sorted(items, key=lambda i: i["time"])]


def set_status(user, body, turn_id=None, **_):
    require(user and user["role"] == "barbero", 403, "No autorizado")
    status = body.get("status")
    require(status in ("atendido", "cancelado"), 400, "Estado inválido")
    barber_id, day, t = _parse_turn_id(turn_id)
    require(barber_id == user["barber_id"], 404, "Turno no encontrado")
    slot = table.get_item(Key=_slot_key(barber_id, day, t), ConsistentRead=True).get("Item")
    require(slot and slot["id"] == turn_id, 404, "Turno no encontrado")
    require(slot["status"] == "pendiente", 409, "El turno ya fue cerrado")
    _close_turn(slot, status)
    return 200, {"ok": True}


ROUTES = [
    ("POST", re.compile(r"^/api/register$"), register, False),
    ("POST", re.compile(r"^/api/login$"), login, False),
    ("POST", re.compile(r"^/api/logout$"), logout, False),
    ("GET", re.compile(r"^/api/me$"), me, True),
    ("GET", re.compile(r"^/api/shops$"), shops, False),
    ("GET", re.compile(r"^/api/slots$"), slots, False),
    ("POST", re.compile(r"^/api/turns$"), create_turn, True),
    ("GET", re.compile(r"^/api/turns/mine$"), my_turns, True),
    ("POST", re.compile(r"^/api/turns/(?P<turn_id>[\w-]+)/cancel$"), cancel_turn, True),
    ("POST", re.compile(r"^/api/turns/(?P<turn_id>[\w-]+)/status$"), set_status, True),
    ("GET", re.compile(r"^/api/barber/agenda$"), barber_agenda, True),
]

SECURITY = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                               "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-ancestors 'none'",
}


def _json_default(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    raise TypeError(type(o))


def respond(status, payload):
    return {"statusCode": status, "body": json.dumps(payload, ensure_ascii=False, default=_json_default),
            "headers": {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", **SECURITY}}


def serve_static(path):
    rel = "index.html" if path in ("", "/") else path.lstrip("/")
    full = os.path.realpath(os.path.join(STATIC, rel))
    if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
        return respond(404, {"error": "No encontrado"})
    ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
    if ctype.startswith("text") or ctype.endswith("javascript"):
        ctype += "; charset=utf-8"
    with open(full, "rb") as f:
        data = f.read()
    return {"statusCode": 200, "body": base64.b64encode(data).decode(), "isBase64Encoded": True,
            "headers": {"Content-Type": ctype, "Cache-Control": "no-cache", **SECURITY}}


def handler(event, context):
    http = event["requestContext"]["http"]
    method, path = http["method"], event["rawPath"]
    if not path.startswith("/api/"):
        return serve_static(path) if method in ("GET", "HEAD") else respond(405, {"error": "Método no permitido"})
    for m, pattern, fn, needs_auth in ROUTES:
        match = pattern.match(path)
        if match and m == method:
            break
    else:
        return respond(404, {"error": "Ruta no encontrada"})
    try:
        rate_limit(http.get("sourceIp", "desconocida"), "login" if path == "/api/login" else "register" if path == "/api/register" else "api")
        body = {}
        if method == "POST" and event.get("body"):
            raw = base64.b64decode(event["body"]) if event.get("isBase64Encoded") else event["body"].encode()
            require(len(raw) <= MAX_BODY, 413, "Solicitud demasiado grande")
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ApiError(400, "JSON inválido")
            require(isinstance(body, dict), 400, "JSON inválido")
        headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        user, token = current_user(headers)
        require(user or not needs_auth, 401, "Inicie sesión para continuar")
        status, payload = fn(user, body, token=token, query=event.get("queryStringParameters") or {}, **match.groupdict())
        return respond(status, payload)
    except ApiError as e:
        return respond(e.status, {"error": e.message})
    except Exception:
        print("ERROR interno:", traceback.format_exc())
        return respond(500, {"error": "Error interno del servidor"})
