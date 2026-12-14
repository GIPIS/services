#!/usr/bin/env bash
# Copia en la oficina de los respaldos de producción (corre en el SERVIDOR DE RESPALDO
# 192.168.88.200, desde cron). Se trae /root/backups de producción con rsync por SSH.
#
# La llave SSH que usa solo puede LEER /root/backups en producción (rrsync -ro en el
# authorized_keys de producción): si alguien la roba, no puede entrar ni borrar nada.
#
# cron (root):  40 5 * * * /opt/services/scripts/backup/traer_backups.sh >> /var/log/oogsj-traer-backups.log 2>&1
set -euo pipefail

PROD="${PROD:-root@200.58.108.178}"
PUERTO="${PUERTO:-2236}"
LLAVE="${LLAVE:-/root/.ssh/oogsj_backup}"
DEST="${DEST:-/opt/backups_prod}"
DIAS="${DIAS:-60}"   # en la oficina se guardan más días que en producción

echo "=== $(date '+%F %T') trayendo respaldos de $PROD"
mkdir -p "$DEST"
# Con rrsync -ro del lado de producción, la ruta remota es relativa a /root/backups.
rsync -a --exclude ultimo \
      -e "ssh -p $PUERTO -i $LLAVE -o BatchMode=yes -o StrictHostKeyChecking=accept-new" \
      "$PROD:/" "$DEST/"

ultimo="$(ls -1d "$DEST"/20*_* 2>/dev/null | tail -1 || true)"
if [ -z "$ultimo" ] || [ ! -f "$ultimo/OK" ]; then
  echo "⚠️  el último respaldo no está completo: ${ultimo:-ninguno}"
  exit 1
fi
echo "último: $ultimo ($(du -sh "$ultimo" | cut -f1))"

find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9][01][0-9][0-3][0-9]_[0-9][0-9][0-9][0-9]' \
     -mtime +"$DIAS" -print -exec rm -rf {} +
echo "=== ok"
