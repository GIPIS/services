"""
Tests de web_app/blueprints/tecnica_bp.py — Área técnica (solo master).

Lo crítico acá es el acceso: nadie que no sea master vigente (en la cookie Y en la
base) puede leer ni bajar nada, y los adjuntos nunca terminan en la carpeta pública.
"""
import io
from pathlib import Path

import pytest

import config

MASTER_EN_DB = (True, "master")


@pytest.fixture()
def master(client, admin_master_cookie):
    client.set_cookie("auth_token", admin_master_cookie)
    return client


def _patch_db(mocker, conn):
    mocker.patch("blueprints.tecnica_bp.get_db_connection", return_value=conn)


# ── Acceso ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ruta", [
    "/api/tecnica/notas", "/api/tecnica/notas/1", "/api/tecnica/adjuntos/1",
    "/api/tecnica/historial", "/api/tecnica/categorias",
])
def test_sin_cookie_devuelve_403(client, ruta):
    assert client.get(ruta).status_code == 403


def test_usuario_no_admin_devuelve_403(client, non_admin_cookie):
    client.set_cookie("auth_token", non_admin_cookie)
    assert client.get("/api/tecnica/notas").status_code == 403


def test_admin_viewer_devuelve_403(client, admin_viewer_cookie):
    client.set_cookie("auth_token", admin_viewer_cookie)
    assert client.get("/api/tecnica/notas").status_code == 403
    assert client.post("/api/tecnica/notas", json={"titulo": "x"}).status_code == 403


def test_master_en_cookie_pero_degradado_en_db_devuelve_403(master, db_double, mocker):
    """Si le sacaron el rol master, pierde acceso aunque su cookie siga diciendo master."""
    conn, cur = db_double
    cur.fetchone.return_value = (True, "viewer")
    _patch_db(mocker, conn)
    assert master.get("/api/tecnica/notas").status_code == 403


def test_master_borrado_de_la_db_devuelve_403(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = None
    _patch_db(mocker, conn)
    assert master.get("/api/tecnica/notas").status_code == 403


# ── Notas ─────────────────────────────────────────────────────────────────

def test_listar_notas_con_master_vigente(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = MASTER_EN_DB
    cur.fetchall.return_value = [
        (1, "Calibración boya", "texto", "Sensores y equipos", None, None, "Franco G", "", 2),
    ]
    _patch_db(mocker, conn)

    resp = master.get("/api/tecnica/notas?q=boya")
    body = resp.get_json()

    assert resp.status_code == 200
    assert body["notas"][0]["titulo"] == "Calibración boya"
    assert body["notas"][0]["n_adjuntos"] == 2
    sql, params = cur.execute.call_args_list[-1].args
    assert "ILIKE" in sql and params == ["%boya%", "%boya%"]


def test_crear_nota_sin_titulo_devuelve_400(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = MASTER_EN_DB
    _patch_db(mocker, conn)
    assert master.post("/api/tecnica/notas", json={"contenido": "x"}).status_code == 400


def test_crear_nota_con_categoria_invalida_devuelve_400(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = MASTER_EN_DB
    _patch_db(mocker, conn)
    resp = master.post("/api/tecnica/notas", json={"titulo": "x", "categoria": "Inventada"})
    assert resp.status_code == 400


def test_crear_nota_guarda_y_registra_en_historial(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, (7,)]
    _patch_db(mocker, conn)

    resp = master.post("/api/tecnica/notas",
                       json={"titulo": "Acceso al datalogger", "categoria": "Procedimientos"})

    assert resp.status_code == 201
    assert resp.get_json()["id"] == 7
    sqls = [c.args[0] for c in cur.execute.call_args_list]
    assert any("INSERT INTO oogsj_data.nota_tecnica " in s for s in sqls)
    hist = [c for c in cur.execute.call_args_list if "area_tecnica_historial" in c.args[0]]
    assert hist and hist[0].args[1][0] == "crear"
    assert hist[0].args[1][5] == "master@test.com"
    conn.commit.assert_called_once()


def test_editar_nota_inexistente_devuelve_404(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, None]
    _patch_db(mocker, conn)
    assert master.put("/api/tecnica/notas/99", json={"titulo": "x"}).status_code == 404


def test_editar_nota_sin_cambios_devuelve_400(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = MASTER_EN_DB
    _patch_db(mocker, conn)
    assert master.put("/api/tecnica/notas/1", json={}).status_code == 400


# ── Adjuntos ──────────────────────────────────────────────────────────────

def test_subir_adjunto_queda_en_carpeta_privada_no_en_la_publica(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, ("Nota",)]
    _patch_db(mocker, conn)

    resp = master.post(
        "/api/tecnica/notas/1/adjuntos",
        data={"files": (io.BytesIO(b"contenido secreto"), "manual sensor.pdf")},
        content_type="multipart/form-data",
    )

    assert resp.status_code == 201
    insert = next(c for c in cur.execute.call_args_list if "nota_tecnica_adjunto" in c.args[0]
                  and "INSERT" in c.args[0])
    nombre_original, storage_name = insert.args[1][1], insert.args[1][2]
    assert nombre_original == "manual sensor.pdf"
    assert storage_name.endswith(".pdf") and "manual" not in storage_name
    assert (Path(config.PRIVATE_FOLDER) / storage_name).read_bytes() == b"contenido secreto"
    assert not (Path(config.UPLOAD_FOLDER) / storage_name).exists()


def test_subir_adjunto_con_extension_no_permitida_devuelve_415(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.return_value = MASTER_EN_DB
    _patch_db(mocker, conn)
    resp = master.post(
        "/api/tecnica/notas/1/adjuntos",
        data={"files": (io.BytesIO(b"x"), "script.exe")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 415


def test_subir_adjunto_a_nota_inexistente_devuelve_404(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, None]
    _patch_db(mocker, conn)
    resp = master.post(
        "/api/tecnica/notas/99/adjuntos",
        data={"files": (io.BytesIO(b"x"), "a.pdf")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 404


def test_descargar_adjunto_registra_la_descarga(master, db_double, mocker):
    storage = "abc123.txt"
    (Path(config.PRIVATE_FOLDER) / storage).write_bytes(b"hola")
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, ("notas.txt", storage, "text/plain", 1, "Nota")]
    _patch_db(mocker, conn)

    resp = master.get("/api/tecnica/adjuntos/5")

    assert resp.status_code == 200
    assert resp.data == b"hola"
    assert resp.headers["Cache-Control"] == "no-store"
    assert "attachment" in resp.headers["Content-Disposition"]
    hist = [c for c in cur.execute.call_args_list if "area_tecnica_historial" in c.args[0]]
    assert hist and hist[0].args[1][0] == "descargar"


def test_descargar_adjunto_con_storage_name_malicioso_no_sale_de_la_carpeta(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, ("x", "../../etc/passwd", None, 1, "Nota")]
    _patch_db(mocker, conn)
    with pytest.raises(ValueError):
        master.get("/api/tecnica/adjuntos/5")


def test_descargar_adjunto_inexistente_devuelve_404(master, db_double, mocker):
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, None]
    _patch_db(mocker, conn)
    assert master.get("/api/tecnica/adjuntos/5").status_code == 404


def test_borrar_nota_borra_sus_archivos_despues_del_commit(master, db_double, mocker):
    storage = "def456.pdf"
    archivo = Path(config.PRIVATE_FOLDER) / storage
    archivo.write_bytes(b"x")
    conn, cur = db_double
    cur.fetchone.side_effect = [MASTER_EN_DB, ("Nota",)]
    cur.fetchall.return_value = [(storage,)]
    _patch_db(mocker, conn)

    resp = master.delete("/api/tecnica/notas/1")

    assert resp.status_code == 200
    conn.commit.assert_called_once()
    assert not archivo.exists()
