#!/usr/bin/env bash
# Elimina TODOS los recursos de TurnApp creados por deploy.sh (función, URL, rol, tabla y logs).
# No toca ningún otro recurso de la cuenta. Uso:  ./aws/teardown.sh --yes
set -uo pipefail

export AWS_PROFILE="${AWS_PROFILE:-OWN_EC2}" AWS_REGION="${AWS_REGION:-us-east-1}" AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=""
NAME=turnapp; TABLE=turnapp-data; ROLE=turnapp-lambda-role

if [ "${1:-}" != "--yes" ]; then
  echo "Esto borrará la función '$NAME', la tabla '$TABLE' (con todos sus datos) y el rol '$ROLE'."
  echo "Ejecute de nuevo con --yes para confirmar."; exit 1
fi

aws lambda delete-function-url-config --function-name "$NAME" 2>/dev/null && echo "URL eliminada"
aws lambda delete-function --function-name "$NAME" 2>/dev/null && echo "Función eliminada"
aws logs delete-log-group --log-group-name "/aws/lambda/$NAME" 2>/dev/null && echo "Logs eliminados"
aws iam delete-role-policy --role-name "$ROLE" --policy-name turnapp-dynamodb 2>/dev/null
aws iam detach-role-policy --role-name "$ROLE" --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole 2>/dev/null
aws iam delete-role --role-name "$ROLE" 2>/dev/null && echo "Rol eliminado"
aws dynamodb delete-table --table-name "$TABLE" >/dev/null 2>&1 && echo "Tabla eliminada"
aws cloudwatch delete-alarms --alarm-names turnapp-rafaga turnapp-sostenido turnapp-saturacion 2>/dev/null && echo "Alarmas eliminadas"
TOPIC_ARN="$(aws sns list-topics --query "Topics[?contains(TopicArn, ':turnapp-alertas')].TopicArn" --output text 2>/dev/null)"
[ -n "$TOPIC_ARN" ] && aws sns delete-topic --topic-arn "$TOPIC_ARN" && echo "Tema de avisos eliminado"
aws lambda delete-function --function-name turnapp-guard 2>/dev/null && echo "Función guardia eliminada"
aws logs delete-log-group --log-group-name "/aws/lambda/turnapp-guard" 2>/dev/null
aws iam delete-role-policy --role-name turnapp-guard-role --policy-name turnapp-guard 2>/dev/null
aws iam detach-role-policy --role-name turnapp-guard-role --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole 2>/dev/null
aws iam delete-role --role-name turnapp-guard-role 2>/dev/null && echo "Rol de la guardia eliminado"
rm -f "$(dirname "$0")/.deploy-url"
echo "Listo. El archivo aws/.deploy-secrets se conserva por si vuelve a desplegar; bórrelo si ya no lo necesita."
