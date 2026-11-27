#!/usr/bin/env bash
# Protección contra uso masivo de la función `turnapp` (denegación de servicio o de billetera).
# Crea: tema SNS, función guardia, 3 alarmas de CloudWatch. Es idempotente y lo llama deploy.sh.
#
#  - Ráfaga:      600 o más invocaciones en 1 minuto           -> apaga la función
#  - Sostenido:   200 o más invocaciones por minuto, 10 min    -> apaga la función
#  - Saturación:  30 o más rechazos por límite de concurrencia -> apaga la función
# "Apagar" = concurrencia reservada 0 solo para `turnapp` (no afecta otras funciones). Reactivar: aws/reactivar.sh
# Variable opcional: ALERT_EMAIL (recibe el aviso; AWS pide confirmar la suscripción desde ese correo).
set -euo pipefail

export AWS_PROFILE="${AWS_PROFILE:-OWN_EC2}" AWS_REGION="${AWS_REGION:-us-east-1}" AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=""
TARGET=turnapp; GUARD=turnapp-guard; GROLE=turnapp-guard-role; TOPIC=turnapp-alertas
HERE="$(cd "$(dirname "$0")" && pwd)"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

# 1) Tema de avisos (y correo opcional)
TOPIC_ARN="$(aws sns create-topic --name "$TOPIC" --query TopicArn --output text)"
if [ -n "${ALERT_EMAIL:-}" ]; then
  aws sns subscribe --topic-arn "$TOPIC_ARN" --protocol email --notification-endpoint "$ALERT_EMAIL" >/dev/null
  echo "Aviso por correo a $ALERT_EMAIL (confirme la suscripción desde su bandeja)."
fi

# 2) Rol mínimo de la guardia: solo puede cambiar la concurrencia de `turnapp`
if ! aws iam get-role --role-name "$GROLE" >/dev/null 2>&1; then
  cat > "$TMP/trust.json" <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF
  cat > "$TMP/policy.json" <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"lambda:PutFunctionConcurrency","Resource":"arn:aws:lambda:$AWS_REGION:$ACCOUNT:function:$TARGET"}]}
EOF
  aws iam create-role --role-name "$GROLE" --assume-role-policy-document "file://$TMP/trust.json" --tags Key=project,Value=turnapp >/dev/null
  aws iam attach-role-policy --role-name "$GROLE" --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  aws iam put-role-policy --role-name "$GROLE" --policy-name turnapp-guard --policy-document "file://$TMP/policy.json"
  echo "Esperando propagación del rol..."; sleep 12
fi

# 3) Función guardia
( cd "$HERE" && cp guard_function.py "$TMP/guard_function.py" && cd "$TMP" && zip -q guard.zip guard_function.py )
if aws lambda get-function --function-name "$GUARD" >/dev/null 2>&1; then
  aws lambda update-function-code --function-name "$GUARD" --zip-file "fileb://$TMP/guard.zip" >/dev/null
  aws lambda wait function-updated-v2 --function-name "$GUARD"
else
  aws lambda create-function --function-name "$GUARD" --runtime python3.12 --handler guard_function.handler \
    --role "arn:aws:iam::$ACCOUNT:role/$GROLE" --zip-file "fileb://$TMP/guard.zip" --timeout 10 --memory-size 128 \
    --environment "Variables={TARGET_FUNCTION=$TARGET}" --tags project=turnapp >/dev/null
  aws lambda wait function-active-v2 --function-name "$GUARD"
fi
GUARD_ARN="arn:aws:lambda:$AWS_REGION:$ACCOUNT:function:$GUARD"
aws lambda add-permission --function-name "$GUARD" --statement-id sns-alarma --action lambda:InvokeFunction \
  --principal sns.amazonaws.com --source-arn "$TOPIC_ARN" >/dev/null 2>&1 || true
aws sns subscribe --topic-arn "$TOPIC_ARN" --protocol lambda --notification-endpoint "$GUARD_ARN" >/dev/null

# 4) Alarmas (las 10 primeras alarmas de CloudWatch son gratuitas)
alarma() {  # nombre métrica período evaluaciones umbral descripción
  aws cloudwatch put-metric-alarm --alarm-name "$1" --alarm-description "$6" --namespace AWS/Lambda --metric-name "$2" \
    --dimensions Name=FunctionName,Value="$TARGET" --statistic Sum --period "$3" --evaluation-periods "$4" --datapoints-to-alarm "$4" \
    --threshold "$5" --comparison-operator GreaterThanOrEqualToThreshold --treat-missing-data notBreaching --alarm-actions "$TOPIC_ARN"
}
alarma turnapp-rafaga     Invocations 60 1  600 "Ráfaga: 600+ invocaciones en 1 minuto. Apaga turnapp."
alarma turnapp-sostenido  Invocations 60 10 200 "Sostenido: 200+ invocaciones por minuto durante 10 minutos. Apaga turnapp."
alarma turnapp-saturacion Throttles   60 1  30  "Saturación: 30+ invocaciones rechazadas por concurrencia en 1 minuto. Apaga turnapp."
echo "Protección activa: 3 alarmas -> tema $TOPIC -> función $GUARD (apaga solo $TARGET)."
