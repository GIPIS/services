#!/usr/bin/env bash
# Respaldo nocturno de los archivos subidos al sistema (corre en PRODUCCIÓN, desde cron).
#
# Guarda en $DEST/AAAAMMDD_HHMM/:
#   archivos.tar.gz  PDFs de la Biblioteca (web_app/uploads) y adjuntos privados del
#                    Área técnica (web_app/private_uploads)
#   tablas.dump      las tablas que dicen qué es cada archivo (Biblioteca y Área técnica):
#                    sin ellas los adjuntos son archivos con nombre aleatorio
#   base_completa.dump  solo si BACKUP_DB_COMPLETA=1 (toda la base OOGSJ)
# y borra las carpetas de más de $DIAS días. "ultimo" apunta siempre a la más reciente.
#
# cron (root):  10 4 * * * /root/services/scripts/backup/backup_archivos.sh >> /var/log/oogsj-backup.log 2>&1
#
# Restaurar (ejemplo):
#   tar xzf archivos.tar.gz -C /root/services/web_app
#   docker exec -i postgres_db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --data-only' < tablas.dump
set -euo pipefail
umask 077

REPO="${REPO:-/root/services}"
DEST="${DEST:-/root/backups}"
DIAS="${DIAS:-14}"
STAMP="$(date +%Y%m%d_%H%M)"
OUT="$DEST/$STAMP"

TABLAS=(
  oogsj_data.document oogsj_data.author oogsj_data.document_author oogsj_data.document_source
  oogsj_data.nota_tecnica oogsj_data.nota_tecnica_adjunto oogsj_data.area_tecnica_historial
)

echo "=== $(date '+%F %T') respaldo -> $OUT"
mkdir -p "$OUT"

# 1) Archivos (las carpetas que no existan se saltean)
cd "$REPO/web_app"
carpetas=()
for d in uploads private_uploads; do [ -d "$d" ] && carpetas+=("$d"); done
tar czf "$OUT/archivos.tar.gz" "${carpetas[@]}"
echo "archivos: $(du -h "$OUT/archivos.tar.gz" | cut -f1) (${carpetas[*]})"

# 2) Tablas que describen esos archivos
args=()
for t in "${TABLAS[@]}"; do args+=(-t "$t"); done
docker exec postgres_db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc "$@"' _ "${args[@]}" > "$OUT/tablas.dump"
echo "tablas: $(du -h "$OUT/tablas.dump" | cut -f1)"

# 3) Opcional: base completa
if [ "${BACKUP_DB_COMPLETA:-0}" = "1" ]; then
  docker exec postgres_db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$OUT/base_completa.dump"
  echo "base completa: $(du -h "$OUT/base_completa.dump" | cut -f1)"
fi

# 4) Control: el tar y el dump se pueden leer
tar tzf "$OUT/archivos.tar.gz" > /dev/null
docker exec -i postgres_db pg_restore --list < "$OUT/tablas.dump" > /dev/null
touch "$OUT/OK"

# 5) "ultimo" y limpieza de copias viejas (solo carpetas con fecha AAAAMMDD_HHMM)
ln -sfn "$OUT" "$DEST/ultimo"
find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9][01][0-9][0-3][0-9]_[0-9][0-9][0-9][0-9]' \
     -mtime +"$DIAS" -print -exec rm -rf {} +
echo "=== ok"
