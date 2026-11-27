"""Interruptor de emergencia de TurnApp.

Una alarma de CloudWatch publica en un tema SNS cuando el tráfico de la función `turnapp` supera lo normal
(ráfaga, tráfico sostenido o saturación). Este código se suscribe a ese tema y APAGA SOLO LA FUNCIÓN OBJETIVO
poniendo su concurrencia reservada en 0: Lambda rechaza toda invocación nueva sin costo y las demás funciones de la
cuenta no se tocan. Para volver a encenderla: aws/reactivar.sh
"""
import json
import os

import boto3

lambda_client = boto3.client("lambda")
TARGET = os.environ["TARGET_FUNCTION"]


def handler(event, context):
    nombre = "desconocida"
    try:
        nombre = json.loads(event["Records"][0]["Sns"]["Message"]).get("AlarmName", nombre)
    except (KeyError, IndexError, ValueError):
        pass
    lambda_client.put_function_concurrency(FunctionName=TARGET, ReservedConcurrentExecutions=0)
    print(f"Función {TARGET} APAGADA por la alarma {nombre}. Reactivar con aws/reactivar.sh")
    return {"apagada": TARGET, "alarma": nombre}
