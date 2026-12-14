"""
Área técnica: notas y archivos internos que no se publican (solo administradores master).

Seguridad:
- Cada pedido exige rol master en la cookie Y que el usuario siga siendo admin master
  en la base: si a alguien le sacan el rol, pierde el acceso en el acto y no recién
  cuando vence su sesión.
- Los adjuntos se guardan en PRIVATE_FOLDER con un nombre aleatorio (nunca el nombre
  que manda el usuario) y solo se descargan por esta API.
- Todo cambio y toda descarga queda en oogsj_data.area_tecnica_historial.
"""
import os
import uuid
from functools import wraps
from pathlib import Path

from flask import Blueprint, g, jsonify, request, send_file
from werkzeug.utils import secure_filename

from config import PRIVATE_ALLOWED_EXT, PRIVATE_FOLDER, PRIVATE_MAX_BYTES
from core_auth import current_user
from db import get_db_connection

tecnica_bp = Blueprint("tecnica", __name__, url_prefix="/api/tecnica")

CATEGORIAS = [
    "Sensores y equipos",
    "Procedimientos",
    "Mantenimiento",
    "Proveedores y contactos",
    "Infraestructura y servidores",
    "Otros",
]


# ── Acceso ────────────────────────────────────────────────────────────────

def master_vigente(fn):
    """Rol master en la cookie y confirmado en la base en este momento."""
    @wraps(fn)
    def _wrap(*args, **kwargs):
        u = current_user()
        if not u or not u["is_admin"] or u.get("admin_role") != "master":
            return jsonify({"error": "Se requiere rol de administrador maestro"}), 403
        conn = get_db_connection()
        try:
            cur = conn.cursor()
            cur.execute("""
                SELECT COALESCE(is_admin, false), admin_role
                FROM oogsj_data."user" WHERE id = %s;
            """, (u["id"],))
            row = cur.fetchone()
            cur.close()
        finally:
            conn.close()
        if not row or not row[0] or row[1] != "master":
            return jsonify({"error": "Se requiere rol de administrador maestro"}), 403
        g.tecnica_user = u
        return fn(*args, **kwargs)
    return _wrap


def _registrar(cur, accion, nota_id=None, nota_titulo=None, detalle=None):
    u = g.tecnica_user
    cur.execute("""
        INSERT INTO oogsj_data.area_tecnica_historial
            (accion, nota_id, nota_titulo, detalle, user_id, user_email)
        VALUES (%s, %s, %s, %s, %s, %s);
    """, (accion, nota_id, nota_titulo, detalle, u["id"], u["email"]))


def _iso(d):
    return d.isoformat() if d else None


def _ruta_privada(storage_name: str) -> Path:
    # storage_name lo genera el servidor (hex + extensión); igual se valida que no salga de la carpeta.
    base = Path(PRIVATE_FOLDER).resolve()
    p = (base / storage_name).resolve()
    if base not in p.parents:
        raise ValueError("ruta inválida")
    return p


# ── Notas ─────────────────────────────────────────────────────────────────

_NOTA_COLS = """
    n.id, n.titulo, n.contenido, n.categoria, n.created_at, n.updated_at,
    TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')),
    TRIM(COALESCE(uu.first_name,'') || ' ' || COALESCE(uu.last_name,''))
"""
_NOTA_FROM = """
    FROM oogsj_data.nota_tecnica n
    LEFT JOIN oogsj_data."user" uc ON uc.id = n.created_by
    LEFT JOIN oogsj_data."user" uu ON uu.id = n.updated_by
"""


def _serialize_nota(r, adjuntos=None, n_adjuntos=None):
    d = {
        "id": r[0], "titulo": r[1], "contenido": r[2], "categoria": r[3],
        "created_at": _iso(r[4]), "updated_at": _iso(r[5]),
        "creado_por": r[6] or None, "editado_por": r[7] or None,
    }
    if adjuntos is not None:
        d["adjuntos"] = adjuntos
    if n_adjuntos is not None:
        d["n_adjuntos"] = n_adjuntos
    return d


def _serialize_adjunto(r):
    return {"id": r[0], "nombre": r[1], "mime": r[2], "size_bytes": r[3],
            "created_at": _iso(r[4]), "subido_por": r[5] or None}


@tecnica_bp.get("/categorias")
@master_vigente
def categorias():
    """
    Categorías del Área técnica (solo master)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Lista de categorías }
      403: { description: Requiere administrador master }
    """
    return jsonify({"categorias": CATEGORIAS})


@tecnica_bp.get("/notas")
@master_vigente
def listar_notas():
    """
    Lista notas técnicas (solo master)
    ---
    tags: [Area tecnica]
    parameters:
      - { name: q, in: query, schema: { type: string }, description: busca en título y contenido }
      - { name: categoria, in: query, schema: { type: string } }
    responses:
      200: { description: Notas, de la más recientemente editada a la más vieja }
      403: { description: Requiere administrador master }
    """
    q = (request.args.get("q") or "").strip()
    categoria = (request.args.get("categoria") or "").strip()
    where, params = [], []
    if q:
        where.append("(n.titulo ILIKE %s OR n.contenido ILIKE %s)")
        params += [f"%{q}%", f"%{q}%"]
    if categoria:
        where.append("n.categoria = %s")
        params.append(categoria)

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT {_NOTA_COLS},
                   (SELECT COUNT(*) FROM oogsj_data.nota_tecnica_adjunto a WHERE a.nota_id = n.id)
            {_NOTA_FROM}
            {"WHERE " + " AND ".join(where) if where else ""}
            ORDER BY n.updated_at DESC;
        """, params)
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()
    return jsonify({"notas": [_serialize_nota(r[:8], n_adjuntos=r[8]) for r in rows]})


def _leer_nota(cur, nota_id):
    cur.execute(f"SELECT {_NOTA_COLS} {_NOTA_FROM} WHERE n.id = %s;", (nota_id,))
    r = cur.fetchone()
    if not r:
        return None
    cur.execute("""
        SELECT a.id, a.nombre_original, a.mime, a.size_bytes, a.created_at,
               TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,''))
        FROM oogsj_data.nota_tecnica_adjunto a
        LEFT JOIN oogsj_data."user" u ON u.id = a.uploaded_by
        WHERE a.nota_id = %s ORDER BY a.created_at;
    """, (nota_id,))
    return _serialize_nota(r, adjuntos=[_serialize_adjunto(a) for a in cur.fetchall()])


@tecnica_bp.get("/notas/<int:nota_id>")
@master_vigente
def ver_nota(nota_id):
    """
    Detalle de una nota con sus adjuntos (solo master)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Nota }
      404: { description: No existe }
    """
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        nota = _leer_nota(cur, nota_id)
        cur.close()
    finally:
        conn.close()
    if not nota:
        return jsonify({"error": "Nota no encontrada"}), 404
    return jsonify(nota)


def _validar_nota(data, parcial=False):
    titulo = data.get("titulo")
    if titulo is not None:
        titulo = titulo.strip()
    if not parcial and not titulo:
        return None, "El título es obligatorio"
    if parcial and titulo is not None and not titulo:
        return None, "El título no puede quedar vacío"
    if titulo and len(titulo) > 300:
        return None, "El título no puede superar 300 caracteres"
    categoria = data.get("categoria")
    if categoria and categoria not in CATEGORIAS:
        return None, "Categoría inválida"
    return {"titulo": titulo, "contenido": data.get("contenido"),
            "categoria": categoria or None}, None


@tecnica_bp.post("/notas")
@master_vigente
def crear_nota():
    """
    Crear nota técnica (solo master)
    ---
    tags: [Area tecnica]
    requestBody:
      required: true
      content:
        application/json:
          schema:
            type: object
            required: [titulo]
            properties:
              titulo:    { type: string }
              contenido: { type: string }
              categoria: { type: string }
    responses:
      201: { description: Nota creada }
      400: { description: Datos inválidos }
    """
    datos, err = _validar_nota(request.get_json(silent=True) or {})
    if err:
        return jsonify({"error": err}), 400
    uid = g.tecnica_user["id"]
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO oogsj_data.nota_tecnica (titulo, contenido, categoria, created_by, updated_by)
            VALUES (%s, %s, %s, %s, %s) RETURNING id;
        """, (datos["titulo"], datos["contenido"] or "", datos["categoria"], uid, uid))
        nota_id = cur.fetchone()[0]
        _registrar(cur, "crear", nota_id, datos["titulo"])
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return jsonify({"ok": True, "id": nota_id}), 201


@tecnica_bp.put("/notas/<int:nota_id>")
@master_vigente
def editar_nota(nota_id):
    """
    Editar nota técnica (solo master)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Nota actualizada }
      400: { description: Datos inválidos }
      404: { description: No existe }
    """
    datos, err = _validar_nota(request.get_json(silent=True) or {}, parcial=True)
    if err:
        return jsonify({"error": err}), 400
    sets, params, cambios = [], [], []
    for campo in ("titulo", "contenido", "categoria"):
        if campo in (request.get_json(silent=True) or {}):
            sets.append(f"{campo} = %s")
            params.append(datos[campo] if campo != "contenido" else (datos[campo] or ""))
            cambios.append(campo)
    if not sets:
        return jsonify({"error": "No hay cambios"}), 400

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(f"""
            UPDATE oogsj_data.nota_tecnica
            SET {", ".join(sets)}, updated_by = %s, updated_at = now()
            WHERE id = %s RETURNING titulo;
        """, (*params, g.tecnica_user["id"], nota_id))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"error": "Nota no encontrada"}), 404
        _registrar(cur, "editar", nota_id, row[0], "cambió: " + ", ".join(cambios))
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return jsonify({"ok": True})


@tecnica_bp.delete("/notas/<int:nota_id>")
@master_vigente
def borrar_nota(nota_id):
    """
    Borrar nota y sus adjuntos (solo master)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Nota borrada }
      404: { description: No existe }
    """
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT storage_name FROM oogsj_data.nota_tecnica_adjunto WHERE nota_id = %s;",
                    (nota_id,))
        archivos = [r[0] for r in cur.fetchall()]
        cur.execute("DELETE FROM oogsj_data.nota_tecnica WHERE id = %s RETURNING titulo;", (nota_id,))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"error": "Nota no encontrada"}), 404
        _registrar(cur, "borrar", nota_id, row[0], f"{len(archivos)} adjunto(s) borrado(s)")
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    # Los archivos se borran recién después del commit: si la base falla, no se pierden.
    for name in archivos:
        try:
            _ruta_privada(name).unlink(missing_ok=True)
        except Exception as exc:
            print(f"⚠️  No se pudo borrar el adjunto {name}: {exc}")
    return jsonify({"ok": True})


# ── Adjuntos ──────────────────────────────────────────────────────────────

@tecnica_bp.post("/notas/<int:nota_id>/adjuntos")
@master_vigente
def subir_adjuntos(nota_id):
    """
    Subir uno o más archivos a una nota (solo master)
    ---
    tags: [Area tecnica]
    requestBody:
      required: true
      content:
        multipart/form-data:
          schema:
            type: object
            properties:
              files: { type: array, items: { type: string, format: binary } }
    responses:
      201: { description: Archivos guardados }
      400: { description: Sin archivos }
      404: { description: La nota no existe }
      413: { description: Archivo demasiado grande }
      415: { description: Tipo de archivo no permitido }
    """
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "No se recibió ningún archivo"}), 400

    preparados = []
    for f in files:
        original = os.path.basename(f.filename.replace("\\", "/"))[:255]
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if ext not in PRIVATE_ALLOWED_EXT:
            return jsonify({"error": f"Tipo de archivo no permitido: {original}"}), 415
        preparados.append((f, original, ext))

    conn = get_db_connection()
    guardados = []
    try:
        cur = conn.cursor()
        cur.execute("SELECT titulo FROM oogsj_data.nota_tecnica WHERE id = %s;", (nota_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Nota no encontrada"}), 404
        titulo = row[0]

        for f, original, ext in preparados:
            storage_name = f"{uuid.uuid4().hex}.{ext}"
            destino = _ruta_privada(storage_name)
            f.save(destino)
            guardados.append(destino)
            size = destino.stat().st_size
            if size > PRIVATE_MAX_BYTES:
                raise _Demasiado(original)
            cur.execute("""
                INSERT INTO oogsj_data.nota_tecnica_adjunto
                    (nota_id, nombre_original, storage_name, mime, size_bytes, uploaded_by)
                VALUES (%s, %s, %s, %s, %s, %s);
            """, (nota_id, original, storage_name, f.mimetype, size, g.tecnica_user["id"]))
            _registrar(cur, "adjuntar", nota_id, titulo, original)

        cur.execute("UPDATE oogsj_data.nota_tecnica SET updated_at = now(), updated_by = %s WHERE id = %s;",
                    (g.tecnica_user["id"], nota_id))
        conn.commit()
        cur.close()
    except _Demasiado as exc:
        conn.rollback()
        for p in guardados:
            p.unlink(missing_ok=True)
        return jsonify({"error": f"Archivo demasiado grande (máx. 50 MB): {exc}"}), 413
    except Exception:
        conn.rollback()
        for p in guardados:
            p.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    return jsonify({"ok": True, "guardados": len(guardados)}), 201


class _Demasiado(Exception):
    pass


@tecnica_bp.get("/adjuntos/<int:adjunto_id>")
@master_vigente
def descargar_adjunto(adjunto_id):
    """
    Descargar un adjunto (solo master; queda registrado)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Archivo }
      404: { description: No existe }
    """
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT a.nombre_original, a.storage_name, a.mime, a.nota_id, n.titulo
            FROM oogsj_data.nota_tecnica_adjunto a
            JOIN oogsj_data.nota_tecnica n ON n.id = a.nota_id
            WHERE a.id = %s;
        """, (adjunto_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"error": "Adjunto no encontrado"}), 404
        nombre, storage_name, mime, nota_id, titulo = row
        ruta = _ruta_privada(storage_name)
        if not ruta.is_file():
            return jsonify({"error": "El archivo no está en el servidor"}), 404
        _registrar(cur, "descargar", nota_id, titulo, nombre)
        conn.commit()
        cur.close()
    finally:
        conn.close()

    resp = send_file(str(ruta), mimetype=mime or "application/octet-stream",
                     as_attachment=True, download_name=secure_filename(nombre) or "archivo")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@tecnica_bp.delete("/adjuntos/<int:adjunto_id>")
@master_vigente
def quitar_adjunto(adjunto_id):
    """
    Borrar un adjunto (solo master)
    ---
    tags: [Area tecnica]
    responses:
      200: { description: Adjunto borrado }
      404: { description: No existe }
    """
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            DELETE FROM oogsj_data.nota_tecnica_adjunto a
            USING oogsj_data.nota_tecnica n
            WHERE a.id = %s AND n.id = a.nota_id
            RETURNING a.storage_name, a.nombre_original, a.nota_id, n.titulo;
        """, (adjunto_id,))
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return jsonify({"error": "Adjunto no encontrado"}), 404
        storage_name, nombre, nota_id, titulo = row
        _registrar(cur, "quitar_adjunto", nota_id, titulo, nombre)
        conn.commit()
        cur.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    _ruta_privada(storage_name).unlink(missing_ok=True)
    return jsonify({"ok": True})


# ── Historial ─────────────────────────────────────────────────────────────

@tecnica_bp.get("/historial")
@master_vigente
def historial():
    """
    Historial de cambios y descargas del Área técnica (solo master)
    ---
    tags: [Area tecnica]
    parameters:
      - { name: limit, in: query, schema: { type: integer, default: 100 } }
      - { name: nota_id, in: query, schema: { type: integer } }
    responses:
      200: { description: Eventos, del más reciente al más viejo }
    """
    try:
        limit = max(1, min(int(request.args.get("limit", 100)), 500))
    except Exception:
        limit = 100
    nota_id = request.args.get("nota_id", type=int)

    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(f"""
            SELECT h.id, h.accion, h.nota_id, h.nota_titulo, h.detalle, h.user_email, h.created_at,
                   TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,''))
            FROM oogsj_data.area_tecnica_historial h
            LEFT JOIN oogsj_data."user" u ON u.id = h.user_id
            {"WHERE h.nota_id = %s" if nota_id else ""}
            ORDER BY h.created_at DESC LIMIT %s;
        """, ((nota_id, limit) if nota_id else (limit,)))
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()
    return jsonify({"eventos": [{
        "id": r[0], "accion": r[1], "nota_id": r[2], "nota_titulo": r[3], "detalle": r[4],
        "usuario": r[7] or r[5], "email": r[5], "fecha": _iso(r[6]),
    } for r in rows]})
