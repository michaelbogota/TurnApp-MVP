"""Pruebas de la API de TurnApp. Levanta el servidor con una base temporal.

Ejecutar:  python3 -m unittest tests.test_api -v   (desde TurnApp-MVP/)
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8765
URL = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None, token=None):
    req = urllib.request.Request(URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def new_client(tag):
    email = f"{tag}@test.co"
    call("POST", "/api/register", {"name": f"Cliente {tag}", "email": email, "password": "Clave1234"})
    return call("POST", "/api/login", {"email": email, "password": "Clave1234"})[1]["token"]


class TurnAppApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, TURNAPP_DB=os.path.join(cls.tmp.name, "t.db"), TURNAPP_PORT=str(PORT))
        cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                urllib.request.urlopen(URL + "/api/shops")
                break
            except Exception:
                time.sleep(0.1)
        cls.day = (date.today() + timedelta(days=2)).isoformat()

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.tmp.cleanup()

    def test_01_registro_y_login(self):
        s, _ = call("POST", "/api/register", {"name": "Ana", "email": "ana@test.co", "password": "Clave1234"})
        self.assertEqual(s, 201)
        s, _ = call("POST", "/api/register", {"name": "Ana", "email": "ana@test.co", "password": "Clave1234"})
        self.assertEqual(s, 409)  # correo duplicado
        s, _ = call("POST", "/api/register", {"name": "Bo", "email": "bo@test.co", "password": "corta"})
        self.assertEqual(s, 400)  # contraseña débil
        s, r = call("POST", "/api/login", {"email": "ana@test.co", "password": "Clave1234"})
        self.assertEqual(s, 200)
        self.assertEqual(r["user"]["role"], "cliente")

    def test_02_login_incorrecto_y_bloqueo(self):
        for _ in range(5):
            s, _ = call("POST", "/api/login", {"email": "ana@test.co", "password": "mala"})
            self.assertEqual(s, 401)
        s, _ = call("POST", "/api/login", {"email": "ana@test.co", "password": "Clave1234"})
        self.assertEqual(s, 429)  # bloqueada temporalmente

    def test_03_sin_sesion(self):
        self.assertEqual(call("GET", "/api/turns/mine")[0], 401)
        self.assertEqual(call("POST", "/api/turns", {})[0], 401)

    def test_04_inyeccion_sql_en_login(self):
        s, _ = call("POST", "/api/login", {"email": "' OR '1'='1' --@x.co", "password": "x"})
        self.assertIn(s, (400, 401))

    def test_05_reservar_y_ver(self):
        tk = new_client("reserva")
        s, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "10:00"}, tk)
        self.assertEqual(s, 201)
        s, lst = call("GET", "/api/turns/mine", token=tk)
        self.assertEqual((s, len(lst), lst[0]["status"]), (200, 1, "pendiente"))

    def test_06_servicio_de_otra_barberia(self):
        tk = new_client("cruce")
        s, _ = call("POST", "/api/turns", {"barber_id": 1, "service_id": 5, "date": self.day, "time": "11:00"}, tk)
        self.assertEqual(s, 400)

    def test_07_fecha_hora_invalidas(self):
        tk = new_client("fechas")
        ayer = (date.today() - timedelta(days=1)).isoformat()
        for payload in ({"date": ayer, "time": "10:00"}, {"date": self.day, "time": "03:00"},
                        {"date": "2026-13-45", "time": "10:00"}):
            s, _ = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, **payload}, tk)
            self.assertEqual(s, 400)

    def test_08_doble_reserva_simultanea(self):
        tokens = [new_client(f"carrera{i}") for i in range(6)]
        results = []

        def go(tk):
            results.append(call("POST", "/api/turns", {"barber_id": 2, "service_id": 1, "date": self.day, "time": "14:00"}, tk)[0])

        threads = [threading.Thread(target=go, args=(tk,)) for tk in tokens]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [201] + [409] * 5)  # solo una reserva gana

    def test_09_cancelar_libera_horario(self):
        tk = new_client("cancela")
        s, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "15:00"}, tk)
        self.assertEqual(s, 201)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/cancel", token=tk)[0], 200)
        slot = [x for x in call("GET", f"/api/slots?barber_id=1&date={self.day}")[1] if x["time"] == "15:00"][0]
        self.assertTrue(slot["available"])

    def test_10_no_cancelar_turno_ajeno(self):
        a, b = new_client("duenio"), new_client("intruso")
        _, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "16:00"}, a)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/cancel", token=b)[0], 404)

    def test_11_limite_de_turnos_activos(self):
        tk = new_client("limite")
        codes = [call("POST", "/api/turns", {"barber_id": 5, "service_id": 9, "date": self.day, "time": h}, tk)[0]
                 for h in ("09:00", "09:30", "10:00", "10:30")]
        self.assertEqual(codes, [201, 201, 201, 409])

    def test_12_panel_barbero_y_permisos(self):
        tk = new_client("paraatender")
        _, r = call("POST", "/api/turns", {"barber_id": 1, "service_id": 1, "date": self.day, "time": "17:00"}, tk)
        self.assertEqual(call("GET", "/api/barber/agenda", token=tk)[0], 403)  # un cliente no ve agenda
        bt = call("POST", "/api/login", {"email": "barbero1@turnapp.test", "password": "Demo1234"})[1]["token"]
        s, agenda = call("GET", f"/api/barber/agenda?date={self.day}", token=bt)
        self.assertEqual(s, 200)
        self.assertTrue(any(t["id"] == r["id"] for t in agenda))
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 200)
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 409)

    def test_13_barbero_ajeno_no_modifica(self):
        tk = new_client("otrabarberia")
        _, r = call("POST", "/api/turns", {"barber_id": 5, "service_id": 9, "date": self.day, "time": "12:00"}, tk)
        bt = call("POST", "/api/login", {"email": "barbero1@turnapp.test", "password": "Demo1234"})[1]["token"]
        self.assertEqual(call("POST", f"/api/turns/{r['id']}/status", {"status": "atendido"}, bt)[0], 404)

    def test_14_no_path_traversal_ni_json_roto(self):
        req = urllib.request.Request(URL + "/..%2f..%2fserver.py")
        try:
            urllib.request.urlopen(req)
            self.fail("debió rechazar la ruta")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)
        req = urllib.request.Request(URL + "/api/login", data=b"{no es json", method="POST")
        try:
            urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)


if __name__ == "__main__":
    unittest.main()
