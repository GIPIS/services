-- Migración: Área técnica (información interna, solo administradores master)
-- Fecha: 2026-12-14
--
-- nota_tecnica           notas internas (sensores, procedimientos, mantenimiento, proveedores…)
-- nota_tecnica_adjunto   archivos privados de cada nota; el archivo vive en PRIVATE_FOLDER
--                        (fuera de /files, que es público) con un nombre aleatorio
-- area_tecnica_historial quién hizo qué y cuándo. Sin FK a la nota: el historial
--                        se conserva aunque la nota se borre.

CREATE TABLE IF NOT EXISTS oogsj_data.nota_tecnica (
    id          SERIAL PRIMARY KEY,
    titulo      VARCHAR(300) NOT NULL,
    contenido   TEXT NOT NULL DEFAULT '',
    categoria   VARCHAR(100),
    created_by  INT REFERENCES oogsj_data."user"(id) ON DELETE SET NULL,
    updated_by  INT REFERENCES oogsj_data."user"(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS oogsj_data.nota_tecnica_adjunto (
    id               SERIAL PRIMARY KEY,
    nota_id          INT NOT NULL REFERENCES oogsj_data.nota_tecnica(id) ON DELETE CASCADE,
    nombre_original  VARCHAR(255) NOT NULL,
    storage_name     VARCHAR(80)  NOT NULL UNIQUE,
    mime             VARCHAR(150),
    size_bytes       BIGINT,
    uploaded_by      INT REFERENCES oogsj_data."user"(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nota_tecnica_adjunto_nota ON oogsj_data.nota_tecnica_adjunto(nota_id);

CREATE TABLE IF NOT EXISTS oogsj_data.area_tecnica_historial (
    id          SERIAL PRIMARY KEY,
    accion      VARCHAR(30) NOT NULL,   -- crear | editar | borrar | adjuntar | quitar_adjunto | descargar
    nota_id     INT,
    nota_titulo VARCHAR(300),
    detalle     TEXT,
    user_id     INT,
    user_email  VARCHAR(255),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_area_tecnica_historial_fecha ON oogsj_data.area_tecnica_historial(created_at DESC);
