#!/usr/bin/env bash
# Vuelve a encender TurnApp después de que el interruptor de emergencia la apagó.
# Antes de reactivar, revise qué ocurrió (CloudWatch → Logs → /aws/lambda/turnapp) y la facturación.
set -euo pipefail
export AWS_PROFILE="${AWS_PROFILE:-OWN_EC2}" AWS_REGION="${AWS_REGION:-us-east-1}" AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=""
estado="$(aws lambda get-function-concurrency --function-name turnapp --query ReservedConcurrentExecutions --output text 2>/dev/null || true)"
if [ "$estado" = "0" ]; then
  aws lambda delete-function-concurrency --function-name turnapp
  echo "TurnApp reactivada."
else
  echo "TurnApp ya estaba encendida (concurrencia reservada: ${estado:-ninguna})."
fi
