#!/usr/bin/env bash
# Despliega TurnApp en AWS (Lambda + URL de función + DynamoDB). Es idempotente: se puede repetir
# para publicar cambios de código. Todos los recursos llevan el prefijo "turnapp".
#
# Uso:  AWS_PROFILE=mi_perfil ./aws/deploy.sh
set -euo pipefail

export AWS_PROFILE="${AWS_PROFILE:-OWN_EC2}"
export AWS_REGION="${AWS_REGION:-us-east-1}"
export AWS_DEFAULT_REGION="$AWS_REGION"
export AWS_PAGER=""

NAME=turnapp
TABLE=turnapp-data
ROLE=turnapp-lambda-role
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

echo "Cuenta $ACCOUNT · región $AWS_REGION · perfil $AWS_PROFILE"

# 1) Contraseña de las cuentas de barbero de demostración (se genera una vez y no se sube a Git)
SECRETS="$HERE/.deploy-secrets"
if [ ! -f "$SECRETS" ]; then
  echo "BARBER_DEMO_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')" > "$SECRETS"
  chmod 600 "$SECRETS"
fi
# shellcheck disable=SC1090
source "$SECRETS"

# 2) Tabla DynamoDB (capacidad APROVISIONADA dentro del cupo gratuito: 25 RCU y 25 WCU por región)
if ! aws dynamodb describe-table --table-name "$TABLE" >/dev/null 2>&1; then
  echo "Creando tabla $TABLE (15 RCU / 15 WCU)..."
  aws dynamodb create-table --table-name "$TABLE" \
    --attribute-definitions AttributeName=pk,AttributeType=S AttributeName=sk,AttributeType=S \
    --key-schema AttributeName=pk,KeyType=HASH AttributeName=sk,KeyType=RANGE \
    --billing-mode PROVISIONED --provisioned-throughput ReadCapacityUnits=15,WriteCapacityUnits=15 \
    --tags Key=project,Value=turnapp >/dev/null
  aws dynamodb wait table-exists --table-name "$TABLE"
  aws dynamodb update-time-to-live --table-name "$TABLE" \
    --time-to-live-specification Enabled=true,AttributeName=ttl >/dev/null
fi
TABLE_ARN="arn:aws:dynamodb:$AWS_REGION:$ACCOUNT:table/$TABLE"

# 3) Rol de ejecución con permisos mínimos (solo esta tabla y sus propios logs)
if ! aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
  echo "Creando rol $ROLE..."
  cat > "$TMP/trust.json" <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF
  cat > "$TMP/policy.json" <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["dynamodb:GetItem","dynamodb:PutItem","dynamodb:UpdateItem","dynamodb:DeleteItem","dynamodb:Query"],"Resource":"$TABLE_ARN"}]}
EOF
  aws iam create-role --role-name "$ROLE" --assume-role-policy-document "file://$TMP/trust.json" \
    --tags Key=project,Value=turnapp >/dev/null
  aws iam attach-role-policy --role-name "$ROLE" \
    --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  aws iam put-role-policy --role-name "$ROLE" --policy-name turnapp-dynamodb --policy-document "file://$TMP/policy.json"
  echo "Esperando propagación del rol..."; sleep 12
fi
ROLE_ARN="arn:aws:iam::$ACCOUNT:role/$ROLE"

# 4) Paquete: handler + interfaz web (carpeta static/)
mkdir -p "$TMP/pkg" && cp "$HERE/lambda_function.py" "$TMP/pkg/" && cp -R "$ROOT/static" "$TMP/pkg/static"
( cd "$TMP/pkg" && find . -name '.DS_Store' -delete && zip -q -r "$TMP/function.zip" . )

# 5) Logs con retención corta (menos almacenamiento)
aws logs create-log-group --log-group-name "/aws/lambda/$NAME" 2>/dev/null || true
aws logs put-retention-policy --log-group-name "/aws/lambda/$NAME" --retention-in-days 7

# 6) Función Lambda
ENVVARS="Variables={TABLE_NAME=$TABLE,BARBER_DEMO_PASSWORD=$BARBER_DEMO_PASSWORD}"
if aws lambda get-function --function-name "$NAME" >/dev/null 2>&1; then
  echo "Actualizando función $NAME..."
  aws lambda update-function-code --function-name "$NAME" --zip-file "fileb://$TMP/function.zip" >/dev/null
  aws lambda wait function-updated-v2 --function-name "$NAME"
  aws lambda update-function-configuration --function-name "$NAME" --environment "$ENVVARS" --timeout 6 >/dev/null
  aws lambda wait function-updated-v2 --function-name "$NAME"
else
  echo "Creando función $NAME..."
  aws lambda create-function --function-name "$NAME" --runtime python3.12 --handler lambda_function.handler \
    --role "$ROLE_ARN" --zip-file "fileb://$TMP/function.zip" --timeout 6 --memory-size 512 \
    --environment "$ENVVARS" --tags project=turnapp >/dev/null
  aws lambda wait function-active-v2 --function-name "$NAME"
fi

# 7) URL pública (HTTPS) de la función
URL="$(aws lambda get-function-url-config --function-name "$NAME" --query FunctionUrl --output text 2>/dev/null || true)"
if [ -z "$URL" ] || [ "$URL" = "None" ]; then
  URL="$(aws lambda create-function-url-config --function-name "$NAME" --auth-type NONE --query FunctionUrl --output text)"
  aws lambda add-permission --function-name "$NAME" --statement-id FunctionURLAllowPublicAccess \
    --action lambda:InvokeFunctionUrl --principal '*' --function-url-auth-type NONE >/dev/null
  aws lambda add-permission --function-name "$NAME" --statement-id FunctionURLInvokeAllowPublicAccess \
    --action lambda:InvokeFunction --principal '*' --invoked-via-function-url >/dev/null || true
fi
echo "$URL" > "$HERE/.deploy-url"

# 8) Protección contra uso masivo (alarmas + interruptor de emergencia). ALERT_EMAIL es opcional.
"$HERE/proteccion.sh"
echo
echo "Listo: $URL"
echo "Cuentas de barbero: barbero1@turnapp.test (también barbero2 y barbero3) · contraseña en aws/.deploy-secrets"
