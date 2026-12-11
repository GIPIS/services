"""
geonetwork_sync_service.py
==========================
Mantiene las fichas del catálogo GeoNetwork (Nodo GeoNetwork - Agencia Comodoro
Conocimiento) al día con los exports mensuales que genera CSVExportService.

Por cada plataforma de FICHAS:
  1. Lista los exports en disco (EXPORT_DIR/<slug>/<año>/AAAA_MM_<slug>.csv|txt).
  2. Lee la ficha de GeoNetwork (ISO 19115-3) por su API.
  3. Quita de la ficha los enlaces a archivos de datos (.csv / .txt, adjuntos
     viejos o exports anteriores) y agrega un enlace de descarga por mes y
     formato, apuntando a la URL pública /api/exports/download/...
  4. Actualiza el período (gml:TimePeriod) con el primer y último dato de la BD.
  5. Guarda una copia de la ficha original y sube la nueva.

No toca nada más de la ficha (título, resumen, fotos, contactos, palabras
clave, otros enlaces como PDF o servicios).

Variables de entorno:
  GN_URL           URL interna de GeoNetwork  (default http://gn_nginx/geonetwork)
  GN_USER          usuario administrador de GeoNetwork      (obligatoria)
  GN_PASSWORD      contraseña de ese usuario                 (obligatoria)
  GN_GROUP_ID      grupo dueño de las fichas que se crean    (solo para --crear-fichas)
  PUBLIC_BASE_URL  base pública de las descargas (default https://oogsj.gob.ar)
  EXPORT_DIR       carpeta de exports                (default /app/exports)

Uso manual (dentro del contenedor api_ingestor o celery_worker):
  python -m services.geonetwork_sync_service --dry-run           # no sube nada
  python -m services.geonetwork_sync_service --solo boya_cidmar_2
  python -m services.geonetwork_sync_service --crear-fichas      # crea las que falten
  python -m services.geonetwork_sync_service
"""
from __future__ import annotations

import argparse
import copy
import io
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

import psycopg2
import requests

from services.config import DB_CONFIG

GN_URL          = os.environ.get("GN_URL", "http://gn_nginx/geonetwork").rstrip("/")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://oogsj.gob.ar").rstrip("/")
EXPORT_DIR      = Path(os.environ.get("EXPORT_DIR", "/app/exports"))
WORK_DIR        = Path(os.environ.get("GN_SYNC_DIR", "/app/logs/geonetwork_sync"))

NS = {
    "mdb": "http://standards.iso.org/iso/19115/-3/mdb/2.0",
    "mri": "http://standards.iso.org/iso/19115/-3/mri/1.0",
    "mrd": "http://standards.iso.org/iso/19115/-3/mrd/1.0",
    "mcc": "http://standards.iso.org/iso/19115/-3/mcc/1.0",
    "mrl": "http://standards.iso.org/iso/19115/-3/mrl/2.0",
    "cit": "http://standards.iso.org/iso/19115/-3/cit/2.0",
    "gco": "http://standards.iso.org/iso/19115/-3/gco/1.0",
    "gex": "http://standards.iso.org/iso/19115/-3/gex/1.0",
    "gcx": "http://standards.iso.org/iso/19115/-3/gcx/1.0",
    "gml": "http://www.opengis.net/gml/3.2",
    "xlink": "http://www.w3.org/1999/xlink",
}
CODELIST = "http://standards.iso.org/iso/19115/resources/Codelists/cat/codelists.xml"
DATA_FILE_RE = re.compile(r"\.(csv|txt)(\?.*)?$", re.IGNORECASE)
EXPORT_FILE_RE = re.compile(r"^(\d{4})_(\d{2})_.+\.(csv|txt)$")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
         "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]


def _uuid_nuevo(slug: str) -> str:
    """UUID fijo para las fichas que crea este servicio (igual en todos los entornos)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://oogsj.gob.ar/geonetwork/{slug}"))


# ─────────────────────────────────────────────────────────────────────────────
# Plataforma de OOGSJ (slug de exports) → ficha de GeoNetwork
#   plataforma: nombre exacto en oogsj_data.platform (para el período)
#   nombre:     nombre corto que se muestra en cada enlace de descarga
#   crear:      datos para crear la ficha si no existe (ver crear_fichas)
# ─────────────────────────────────────────────────────────────────────────────
FICHAS = {
    "boya_cidmar_2": {
        "uuid": "1ab58acc-c500-4616-ad71-2d83cb6211e8",
        "plataforma": "Boya CIDMAR-2",
        "nombre": "Boya CIDMAR-2",
    },
    "mareografo_puerto_comodoro_rivadavia": {
        "uuid": "2f91b5ae-29ce-4d0b-b6ed-a17f1a6c72e4",
        "plataforma": "Mareógrafo - Puerto Comodoro Rivadavia",
        "nombre": "Mareógrafo Puerto Comodoro Rivadavia",
    },
    "appcr_muelle_cc": {
        "uuid": "87750aa6-1fb6-4386-a8aa-0903d8512aed",
        "plataforma": "APPCR Muelle CC",
        "nombre": "Estación meteorológica Puerto Caleta Córdova",
    },
    "appcr_puerto_cr": {
        "uuid": "4876f465-2a0f-4b97-a6cb-b723f4e7a704",
        "plataforma": "APPCR Puerto CR",
        "nombre": "Estación meteorológica Puerto Comodoro Rivadavia",
    },
    "estacion_emac_caleta_cordova_cmd0": {
        "uuid": "f7d02114-178b-460c-b9ce-aa2efd26e15d",
        "plataforma": "Estación EMAC - Caleta Córdova CMD0",
        "nombre": "EMAC Caleta Córdova (CMD0)",
    },
    "estacion_emac_cmd1": {
        "uuid": _uuid_nuevo("estacion_emac_cmd1"),
        "plataforma": "Estación EMAC - CMD1",
        "nombre": "EMAC CMD1",
        "crear": {
            "plantilla": "f7d02114-178b-460c-b9ce-aa2efd26e15d",
            "titulo": "OOGSJ - Estación Meteorológica Automática Costera EMAC CMD1",
            "alcance": "Serie temporal - EMAC CMD1",
            "lat": -45.831766, "lon": -67.462439,
            "resumen": (
                "Conjunto de datos hidrometeorológicos obtenidos por la estación EMAC CMD1 "
                "(sistema EMAC/CRIBA), ubicada en la costa de Comodoro Rivadavia "
                "(45,8318° S, 67,4624° O), que forma parte del Observatorio Oceanográfico "
                "Golfo San Jorge (OOGSJ), dentro del área temática CID MAR AUSTRAL. "
                "Variables: {variables}. El intervalo de muestreo es de 10 minutos. "
                "Los datos se publican en archivos mensuales CSV y TXT."
            ),
            "proposito": (
                "Proveer información hidrometeorológica y de nivel del mar actualizada para "
                "estudios científicos, monitoreo ambiental costero y gestión de riesgo, "
                "dentro del programa Observatorio Oceanográfico Golfo San Jorge (OOGSJ)."
            ),
            "linaje": (
                "Datos originados por la estación EMAC CMD1 (sistema EMAC/CRIBA), "
                "procesados y publicados mensualmente por el Observatorio Oceanográfico "
                "Golfo San Jorge (OOGSJ)."
            ),
            "kw_plataforma": ["Comodoro Rivadavia", "CMD1"],
            "kw_instrumento": ["Estación meteorológica costera", "Sensor de viento",
                               "Sensor de nivel del agua", "Sensor de temperatura",
                               "Sensor de conductividad"],
            "temas": ["environment", "climatologyMeteorologyAtmosphere", "oceans"],
        },
    },
    "prediccion_de_marea_hidrografia_naval": {
        "uuid": _uuid_nuevo("prediccion_de_marea_hidrografia_naval"),
        "plataforma": "Predicción de Marea - Hidrografía Naval",
        "nombre": "Predicción de marea Puerto Comodoro Rivadavia",
        "crear": {
            "plantilla": "f7d02114-178b-460c-b9ce-aa2efd26e15d",
            "titulo": "OOGSJ - Predicción de marea Puerto Comodoro Rivadavia (Servicio de Hidrografía Naval)",
            "alcance": "Serie temporal - Predicción de marea Puerto Comodoro Rivadavia",
            "bbox": (-67.4729, -67.4541, -45.8662, -45.8584),  # misma zona que el mareógrafo
            "resumen": (
                "Predicción astronómica de mareas para el Puerto de Comodoro Rivadavia "
                "publicada por el Servicio de Hidrografía Naval (SHN) y recopilada por el "
                "Observatorio Oceanográfico Golfo San Jorge (OOGSJ), dentro del área temática "
                "CID MAR AUSTRAL. Contiene los horarios y alturas previstos de pleamares y "
                "bajamares. Variables: {variables}. Son valores pronosticados, no mediciones: "
                "para el nivel del mar medido ver la ficha del mareógrafo del Puerto de "
                "Comodoro Rivadavia. Los datos se publican en archivos mensuales CSV y TXT."
            ),
            "proposito": (
                "Disponer de la predicción oficial de mareas junto a las mediciones del "
                "observatorio, para comparación con el nivel medido, planificación de "
                "actividades portuarias y estudios costeros."
            ),
            "linaje": (
                "Predicciones publicadas por el Servicio de Hidrografía Naval (SHN), "
                "recopiladas automáticamente y publicadas mensualmente por el Observatorio "
                "Oceanográfico Golfo San Jorge (OOGSJ)."
            ),
            "kw_plataforma": ["Puerto de Comodoro Rivadavia", "Predicción de marea",
                              "Servicio de Hidrografía Naval"],
            "kw_instrumento": None,
            "temas": ["oceans", "environment"],
        },
    },
}


# ─────────────────────────────────────────────────────────────────────────────
# Utilidades XML
# ─────────────────────────────────────────────────────────────────────────────

def _q(tag: str) -> str:
    """'cit:linkage' → '{http://...}linkage'."""
    prefix, local = tag.split(":")
    return f"{{{NS[prefix]}}}{local}"


def _parse(xml_text: str) -> ET.Element:
    """Parsea registrando los prefijos del documento, para escribirlo igual."""
    for _event, (prefix, uri) in ET.iterparse(io.StringIO(xml_text), events=("start-ns",)):
        ET.register_namespace(prefix, uri)
    return ET.fromstring(xml_text)


def _to_string(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")


def _char(parent: ET.Element, tag: str, text: str) -> ET.Element:
    el = ET.SubElement(parent, _q(tag))
    ET.SubElement(el, _q("gco:CharacterString")).text = text
    return el


def _set_char(el: ET.Element | None, text: str) -> None:
    if el is None:
        return
    cs = el.find("gco:CharacterString", NS)
    if cs is None:
        cs = ET.SubElement(el, _q("gco:CharacterString"))
    cs.text = text


def _link(url: str, nombre: str, descripcion: str) -> ET.Element:
    online = ET.Element(_q("mrd:onLine"))
    res = ET.SubElement(online, _q("cit:CI_OnlineResource"))
    _char(res, "cit:linkage", url)
    _char(res, "cit:protocol", "WWW:DOWNLOAD")
    _char(res, "cit:name", nombre)
    _char(res, "cit:description", descripcion)
    fn = ET.SubElement(res, _q("cit:function"))
    ET.SubElement(fn, _q("cit:CI_OnLineFunctionCode"),
                  {"codeList": f"{CODELIST}#CI_OnLineFunctionCode", "codeListValue": "download"})
    return online


# ─────────────────────────────────────────────────────────────────────────────
# Datos de OOGSJ: exports en disco y período en la BD
# ─────────────────────────────────────────────────────────────────────────────

def listar_exports(slug: str) -> list[dict]:
    """Exports del slug en orden cronológico (del mes más viejo al más nuevo; CSV antes que TXT).

    El Datahub agrupa las descargas por formato (todos los CSV, después los TXT) y dentro
    de cada formato respeta este orden.
    """
    base = EXPORT_DIR / slug
    files = []
    if base.is_dir():
        for f in base.glob("*/*"):
            m = EXPORT_FILE_RE.match(f.name)
            if f.is_file() and m:
                files.append({"year": int(m.group(1)), "month": int(m.group(2)),
                              "fmt": m.group(3).lower(), "path": f})
    files.sort(key=lambda d: (d["year"], d["month"], d["fmt"]))
    return files


def periodo_y_variables(conn, plataforma: str):
    """(primer dato, último dato, ['Variable [unidad]', ...]) de una plataforma."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT min(m.timestamp), max(m.timestamp)
            FROM oogsj_data.measurement m
            JOIN oogsj_data.sensor s   ON s.id = m.sensor_id
            JOIN oogsj_data.platform p ON p.id = s.platform_id
            WHERE p.name = %s
        """, (plataforma,))
        ini, fin = cur.fetchone()
        cur.execute("""
            SELECT DISTINCT v.name, u.symbol
            FROM oogsj_data.sensor s
            JOIN oogsj_data.platform p ON p.id = s.platform_id
            JOIN oogsj_data.variable v ON v.id = s.variable_id
            JOIN oogsj_data.unit u     ON u.id = s.unit_id
            WHERE p.name = %s
              AND EXISTS (SELECT 1 FROM oogsj_data.measurement m WHERE m.sensor_id = s.id)
            ORDER BY v.name
        """, (plataforma,))
        variables = [f"{n} [{u}]" for n, u in cur.fetchall()]
    return ini, fin, variables


# ─────────────────────────────────────────────────────────────────────────────
# Cliente mínimo de la API de GeoNetwork 4.2
# ─────────────────────────────────────────────────────────────────────────────

class GeoNetworkClient:
    def __init__(self, base_url: str = GN_URL, user: str | None = None, password: str | None = None):
        self.api = f"{base_url}/srv/api"
        self.s = requests.Session()
        user = user or os.environ.get("GN_USER")
        password = password or os.environ.get("GN_PASSWORD")
        if not user or not password:
            raise RuntimeError("Faltan GN_USER / GN_PASSWORD en el entorno.")
        self.s.auth = (user, password)
        # GeoNetwork exige el token XSRF (cookie + header) en toda escritura.
        self.s.get(f"{self.api}/me", headers={"Accept": "application/json"}, timeout=30)
        token = self.s.cookies.get("XSRF-TOKEN")
        if token:
            self.s.headers["X-XSRF-TOKEN"] = token
        me = self.s.get(f"{self.api}/me", headers={"Accept": "application/json"}, timeout=30)
        if me.status_code != 200 or not me.text.strip():
            raise RuntimeError(f"No se pudo iniciar sesión en GeoNetwork ({me.status_code}).")

    def get_xml(self, uuid_: str) -> str | None:
        r = self.s.get(f"{self.api}/records/{uuid_}/formatters/xml",
                       headers={"Accept": "application/xml"}, timeout=60)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        r.encoding = "utf-8"
        return r.text

    def put_xml(self, xml_text: str, uuid_processing: str = "OVERWRITE",
                group: str | None = None) -> dict:
        """Inserta o sobrescribe (misma UUID) una ficha desde su XML."""
        params = {"metadataType": "METADATA", "uuidProcessing": uuid_processing,
                  "rejectIfInvalid": "false", "transformWith": "_none_"}
        if group:
            params["group"] = group
        r = self.s.put(f"{self.api}/records", params=params, data=xml_text.encode("utf-8"),
                       headers={"Content-Type": "application/xml",
                                "Accept": "application/json"}, timeout=300)
        if r.status_code >= 400:
            raise RuntimeError(f"GeoNetwork rechazó la ficha ({r.status_code}): {r.text[:500]}")
        report = r.json()
        errores = report.get("errors") or []
        if errores:
            raise RuntimeError(f"GeoNetwork informó errores: {errores}")
        return report

    def publish(self, uuid_: str) -> None:
        r = self.s.put(f"{self.api}/records/{uuid_}/publish", timeout=300)
        if r.status_code >= 400:
            raise RuntimeError(f"No se pudo publicar {uuid_} ({r.status_code}): {r.text[:300]}")


# ─────────────────────────────────────────────────────────────────────────────
# Transformaciones de la ficha
# ─────────────────────────────────────────────────────────────────────────────

def actualizar_descargas(root: ET.Element, slug: str, nombre: str,
                         exports: list[dict]) -> tuple[int, int]:
    """Reemplaza los enlaces a archivos de datos por los exports. Devuelve (quitados, agregados)."""
    dist_info = root.find("mdb:distributionInfo", NS)
    if dist_info is None:
        dist_info = ET.Element(_q("mdb:distributionInfo"))
        # distributionInfo va antes de dataQualityInfo / resourceLineage / ...
        hijos = list(root)
        pos = len(hijos)
        for i, h in enumerate(hijos):
            if h.tag in {_q("mdb:dataQualityInfo"), _q("mdb:resourceLineage"),
                         _q("mdb:portrayalCatalogueInfo"), _q("mdb:metadataConstraints"),
                         _q("mdb:applicationSchemaInfo"), _q("mdb:metadataMaintenance"),
                         _q("mdb:acquisitionInformation")}:
                pos = i
                break
        root.insert(pos, dist_info)
    dist = dist_info.find("mrd:MD_Distribution", NS)
    if dist is None:
        dist = ET.SubElement(dist_info, _q("mrd:MD_Distribution"))

    quitados = 0
    for opts in dist.findall("mrd:transferOptions/mrd:MD_DigitalTransferOptions", NS):
        for online in opts.findall("mrd:onLine", NS):
            url = online.findtext("cit:CI_OnlineResource/cit:linkage/gco:CharacterString",
                                  default="", namespaces=NS).strip()
            if DATA_FILE_RE.search(url) or "/api/exports/download/" in url:
                opts.remove(online)
                quitados += 1
    # transferOptions que quedaron vacíos
    for to in dist.findall("mrd:transferOptions", NS):
        dto = to.find("mrd:MD_DigitalTransferOptions", NS)
        if dto is None or len(dto) == 0:
            dist.remove(to)

    if not exports:
        return quitados, 0

    to = ET.Element(_q("mrd:transferOptions"))
    dto = ET.SubElement(to, _q("mrd:MD_DigitalTransferOptions"))
    for e in exports:
        url = f"{PUBLIC_BASE_URL}/api/exports/download/{slug}/{e['year']}/{e['path'].name}"
        fmt = e["fmt"].upper()
        # Año-mes adelante: la vista clásica de GeoNetwork ordena las descargas por nombre.
        etiqueta = f"{nombre} - {e['year']}-{e['month']:02d} {MESES[e['month'] - 1]} ({fmt})"
        # El Datahub muestra la descripción como título del enlace: que empiece por el mes.
        mes = f"{MESES[e['month'] - 1]} {e['year']}"
        desc = (f"{mes} - CSV: una fila por valor (variable, unidad, valor, quality_flag)"
                if fmt == "CSV" else
                f"{mes} - TXT: una fila por horario, una columna por variable (TAB)")
        dto.append(_link(url, etiqueta, desc))
    # transferOptions va después de distributionFormat / distributor
    hijos = list(dist)
    pos = 0
    for i, h in enumerate(hijos):
        if h.tag in {_q("mrd:description"), _q("mrd:distributionFormat"), _q("mrd:distributor")}:
            pos = i + 1
    dist.insert(pos, to)
    return quitados, len(exports)


def actualizar_periodo(root: ET.Element, ini: datetime | None, fin: datetime | None) -> bool:
    if ini is None or fin is None:
        return False
    tp = root.find(".//mri:extent/gex:EX_Extent/gex:temporalElement//gml:TimePeriod", NS)
    if tp is None:
        return False
    for tag, valor in (("gml:beginPosition", ini), ("gml:endPosition", fin)):
        el = tp.find(tag, NS)
        if el is None:
            el = ET.SubElement(tp, _q(tag))
        el.attrib.pop("indeterminatePosition", None)
        el.text = valor.strftime("%Y-%m-%d")
    return True


def _armar_ficha_nueva(plantilla_xml: str, slug: str, cfg: dict, variables: list[str]) -> str:
    """Copia la estructura de la ficha plantilla y reemplaza todo lo propio de la estación."""
    c = cfg["crear"]
    uuid_ = cfg["uuid"]
    root = _parse(plantilla_xml)
    ahora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    _set_char(root.find("mdb:metadataIdentifier/mcc:MD_Identifier/mcc:code", NS), uuid_)
    _set_char(root.find("mdb:metadataLinkage/cit:CI_OnlineResource/cit:linkage", NS),
              f"{PUBLIC_BASE_URL}/geonetwork/srv/api/records/{uuid_}")
    _set_char(root.find("mdb:metadataScope/mdb:MD_MetadataScope/mdb:name", NS), c["alcance"])
    for d in root.findall("mdb:dateInfo/cit:CI_Date/cit:date/gco:DateTime", NS):
        d.text = ahora

    ident = root.find("mdb:identificationInfo/mri:MD_DataIdentification", NS)
    cita = ident.find("mri:citation/cit:CI_Citation", NS)
    _set_char(cita.find("cit:title", NS), c["titulo"])
    for d in cita.findall("cit:date/cit:CI_Date/cit:date/gco:DateTime", NS):
        d.text = ahora
    lista_vars = ", ".join(variables) if variables else "ver archivos"
    _set_char(ident.find("mri:abstract", NS), c["resumen"].format(variables=lista_vars))
    _set_char(ident.find("mri:purpose", NS), c["proposito"])
    sup = ident.find("mri:supplementalInformation", NS)
    if sup is not None:
        _set_char(sup, "Archivos mensuales en dos formatos: CSV en formato largo (timestamp, "
                       "variable, unidad, valor, quality_flag, flag_descripcion, "
                       "nivel_procesamiento) y TXT en formato ancho (una columna por variable, "
                       "separador TAB, ausentes como NaN). Se agrega un archivo por mes al "
                       "inicio del mes siguiente.")

    # Temas
    for t in ident.findall("mri:topicCategory", NS):
        ident.remove(t)
    hijos = list(ident)
    pos = next(i for i, h in enumerate(hijos) if h.tag == _q("mri:extent"))
    for tema in reversed(c["temas"]):
        tc = ET.Element(_q("mri:topicCategory"))
        ET.SubElement(tc, _q("mri:MD_TopicCategoryCode")).text = tema
        ident.insert(pos, tc)

    # Ubicación
    if "bbox" in c:
        w, e, s, n = c["bbox"]
    else:
        d = 0.0025
        w, e, s, n = c["lon"] - d, c["lon"] + d, c["lat"] - d, c["lat"] + d
    bb = ident.find(".//gex:EX_GeographicBoundingBox", NS)
    for tag, val in (("gex:westBoundLongitude", w), ("gex:eastBoundLongitude", e),
                     ("gex:southBoundLatitude", s), ("gex:northBoundLatitude", n)):
        bb.find(f"{tag}/gco:Decimal", NS).text = f"{val:.4f}"
    tp = ident.find(".//gml:TimePeriod", NS)
    if tp is not None:
        tp.set(_q("gml:id"), f"TP_{slug}")

    # Sin foto: la de la plantilla es de otra estación
    for g in ident.findall("mri:graphicOverview", NS):
        ident.remove(g)

    # Palabras clave de plataforma e instrumento
    for kws in ident.findall("mri:descriptiveKeywords", NS):
        tipo = kws.find("mri:MD_Keywords/mri:type/mri:MD_KeywordTypeCode", NS)
        tipo = tipo.get("codeListValue") if tipo is not None else None
        nuevas = {"platform": c["kw_plataforma"], "instrument": c["kw_instrumento"]}.get(tipo, "x")
        if nuevas == "x":
            continue
        if not nuevas:
            ident.remove(kws)
            continue
        mk = kws.find("mri:MD_Keywords", NS)
        viejas = mk.findall("mri:keyword", NS)
        pos = list(mk).index(viejas[0]) if viejas else 0
        for k in viejas:
            mk.remove(k)
        for i, texto in enumerate(nuevas):
            k = ET.Element(_q("mri:keyword"))
            ET.SubElement(k, _q("gco:CharacterString")).text = texto
            mk.insert(pos + i, k)

    _set_char(root.find("mdb:resourceLineage/mrl:LI_Lineage/mrl:statement", NS), c["linaje"])

    # Los enlaces los agrega la sincronización
    actualizar_descargas(root, slug, cfg["nombre"], [])
    return _to_string(root)


# ─────────────────────────────────────────────────────────────────────────────
# Orquestación
# ─────────────────────────────────────────────────────────────────────────────

class GeoNetworkSyncService:

    @staticmethod
    def crear_fichas(dry_run: bool = False, solo: str | None = None) -> list[str]:
        """Crea (y publica) las fichas de FICHAS con 'crear' que todavía no existen."""
        group = os.environ.get("GN_GROUP_ID")
        if not group and not dry_run:
            raise RuntimeError("Definí GN_GROUP_ID (grupo dueño de las fichas) para crear fichas.")
        gn = GeoNetworkClient()
        conn = psycopg2.connect(**DB_CONFIG)
        creadas = []
        try:
            for slug, cfg in FICHAS.items():
                if "crear" not in cfg or (solo and slug != solo):
                    continue
                if gn.get_xml(cfg["uuid"]) is not None:
                    print(f"ℹ️  {slug}: la ficha ya existe ({cfg['uuid']})")
                    continue
                plantilla = gn.get_xml(cfg["crear"]["plantilla"])
                if plantilla is None:
                    raise RuntimeError(f"No existe la ficha plantilla {cfg['crear']['plantilla']}")
                _ini, _fin, variables = periodo_y_variables(conn, cfg["plataforma"])
                xml_text = _armar_ficha_nueva(plantilla, slug, cfg, variables)
                WORK_DIR.mkdir(parents=True, exist_ok=True)
                (WORK_DIR / f"nueva_{slug}.xml").write_text(xml_text, encoding="utf-8")
                if dry_run:
                    print(f"🧪 {slug}: ficha nueva armada en {WORK_DIR / f'nueva_{slug}.xml'} (no se subió)")
                    continue
                gn.put_xml(xml_text, uuid_processing="NOTHING", group=group)
                gn.publish(cfg["uuid"])
                print(f"✅ {slug}: ficha creada y publicada ({cfg['uuid']})")
                creadas.append(slug)
        finally:
            conn.close()
        return creadas

    @staticmethod
    def sync_all(dry_run: bool = False, solo: str | None = None, publicar: bool = False) -> list[str]:
        """Actualiza enlaces de descarga y período de todas las fichas (o solo de una).

        publicar=True además las publica (visibles para todos). La tarea mensual no lo usa,
        así no vuelve a publicar una ficha que alguien haya ocultado a propósito.
        """
        gn = GeoNetworkClient()
        conn = psycopg2.connect(**DB_CONFIG)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        (WORK_DIR / "respaldo").mkdir(parents=True, exist_ok=True)
        actualizadas = []
        try:
            for slug, cfg in FICHAS.items():
                if solo and slug != solo:
                    continue
                try:
                    original = gn.get_xml(cfg["uuid"])
                    if original is None:
                        print(f"⚠️  {slug}: no existe la ficha {cfg['uuid']} en GeoNetwork "
                              f"(crearla con --crear-fichas).")
                        continue
                    (WORK_DIR / "respaldo" / f"{slug}_{stamp}.xml").write_text(original, encoding="utf-8")

                    root = _parse(original)
                    exports = listar_exports(slug)
                    quitados, agregados = actualizar_descargas(root, slug, cfg["nombre"], exports)
                    ini, fin, _vars = periodo_y_variables(conn, cfg["plataforma"])
                    periodo = actualizar_periodo(root, ini, fin)
                    nuevo = _to_string(root)
                    (WORK_DIR / f"{slug}.xml").write_text(nuevo, encoding="utf-8")

                    resumen = (f"{slug}: -{quitados} enlaces viejos, +{agregados} exports, "
                               f"período {ini:%Y-%m-%d} a {fin:%Y-%m-%d}" if periodo else
                               f"{slug}: -{quitados} enlaces viejos, +{agregados} exports, "
                               f"período sin cambios")
                    if dry_run:
                        print(f"🧪 {resumen} (no se subió; ver {WORK_DIR / (slug + '.xml')})")
                        continue
                    gn.put_xml(nuevo, uuid_processing="OVERWRITE")
                    if publicar:
                        gn.publish(cfg["uuid"])
                        resumen += ", publicada"
                    print(f"✅ {resumen}")
                    actualizadas.append(slug)
                except Exception as exc:
                    print(f"❌ {slug}: {exc}")
        finally:
            conn.close()
        return actualizadas


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Sincroniza exports de OOGSJ con fichas de GeoNetwork")
    ap.add_argument("--dry-run", action="store_true", help="arma los XML pero no sube nada")
    ap.add_argument("--solo", help="slug de una sola plataforma (ej. boya_cidmar_2)")
    ap.add_argument("--crear-fichas", action="store_true",
                    help="crea las fichas que faltan (EMAC CMD1, predicción de marea)")
    ap.add_argument("--publicar", action="store_true",
                    help="además de actualizar, publica las fichas (visibles para todos)")
    a = ap.parse_args()
    if a.crear_fichas:
        GeoNetworkSyncService.crear_fichas(dry_run=a.dry_run, solo=a.solo)
    else:
        GeoNetworkSyncService.sync_all(dry_run=a.dry_run, solo=a.solo, publicar=a.publicar)
