#!/usr/bin/env python3
"""Borra de la tabla turnapp-data los datos creados por las pruebas (correos @test.co y @demo.co).

No toca cuentas reales. Usa la AWS CLI (perfil y región por AWS_PROFILE / AWS_REGION).
Uso:  AWS_PROFILE=OWN_EC2 python3 aws/limpiar_datos_de_prueba.py [--todo]
  --todo   borra TODOS los items de la tabla (usuarios, sesiones y turnos); úselo solo para reiniciar la demo.
"""
import json
import os
import subprocess
import sys

TABLE = "turnapp-data"
ENV = dict(os.environ, AWS_PAGER="", AWS_PROFILE=os.environ.get("AWS_PROFILE", "OWN_EC2"),
           AWS_REGION=os.environ.get("AWS_REGION", "us-east-1"), AWS_DEFAULT_REGION=os.environ.get("AWS_REGION", "us-east-1"))


def aws(*args):
    r = subprocess.run(["aws", *args, "--output", "json"], capture_output=True, text=True, env=ENV)
    if r.returncode:
        sys.exit(r.stderr.strip())
    return json.loads(r.stdout) if r.stdout.strip() else {}


def scan():
    items, start = [], None
    while True:
        cmd = ["dynamodb", "scan", "--table-name", TABLE, "--projection-expression", "pk, sk, #o, email",
               "--expression-attribute-names", '{"#o":"owner"}']
        if start:
            cmd += ["--starting-token", start]
        page = aws(*cmd)
        items += page.get("Items", [])
        start = page.get("NextToken")
        if not start:
            return items


def text(item, key):
    return item.get(key, {}).get("S", "")


def is_test(item):
    blob = " ".join(text(item, k) for k in ("pk", "owner", "email")).lower()
    return "@test.co" in blob or "@demo.co" in blob


def main():
    everything = "--todo" in sys.argv
    items = scan()
    victims = [i for i in items if everything or is_test(i)]
    for i in victims:
        aws("dynamodb", "delete-item", "--table-name", TABLE, "--key",
            json.dumps({"pk": i["pk"], "sk": i["sk"]}))
    print(f"Items en la tabla: {len(items)} · borrados: {len(victims)}")


if __name__ == "__main__":
    main()
