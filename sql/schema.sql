-- Permit Radar: PostgreSQL schema
--
-- This is the analysis database: clean types (real dates and numbers, not
-- text), one row per permit, and room for several counties. The scraper
-- itself still writes to a small SQLite file; `load-postgres` copies the
-- data here. Safe to run repeatedly: every statement is "IF NOT EXISTS" or
-- "OR REPLACE".

-- One row per county we collect from, with what that county publishes.
-- The dashboard reads the publishes_* flags so it never shows an empty
-- valuation chart as if it were zero.
CREATE TABLE IF NOT EXISTS counties (
    county_id            text PRIMARY KEY,          -- short code, e.g. 'el_dorado'
    county_name          text NOT NULL,             -- 'El Dorado County'
    state                char(2) NOT NULL,
    portal_url           text,
    portal_software      text,
    publishes_valuation  boolean NOT NULL DEFAULT false,
    publishes_contractor boolean NOT NULL DEFAULT false
);

-- Shared categories, so "Roofing" means the same thing in every county.
CREATE TABLE IF NOT EXISTS permit_categories (
    category    text PRIMARY KEY,
    description text
);

-- Each county's own permit-type names, mapped to a shared category.
CREATE TABLE IF NOT EXISTS permit_type_map (
    county_id   text NOT NULL REFERENCES counties,
    permit_type text NOT NULL,
    category    text NOT NULL REFERENCES permit_categories,
    sector      text NOT NULL CHECK (sector IN ('residential', 'commercial', 'public', 'other')),
    PRIMARY KEY (county_id, permit_type)
);

-- The permits themselves. One row per (county, permit number).
CREATE TABLE IF NOT EXISTS permits (
    county_id        text NOT NULL REFERENCES counties,
    permit_no        text NOT NULL,

    permit_type      text NOT NULL,     -- the county's own name for it
    permit_subtype   text,              -- NULL for index-only rows
    status           text,              -- NULL for index-only rows

    applied_date     date,
    approved_date    date,
    issued_date      date,
    finaled_date     date,
    expiration_date  date,

    description      text,
    notes            text,              -- staff log; often the richest detail

    site_address     text,
    site_city        text,
    site_state       char(2),
    site_zip         text,
    site_apn         text,              -- assessor's parcel number
    subdivision      text,
    tract            text,
    block            text,
    lot              text,
    section_twp_rng  text,
    -- El Dorado labels this "Lot Sq. Ft." but the values (0.14, 0.33, 5, 10)
    -- are clearly acres, so it is stored and named as acres.
    lot_acres        numeric(10, 2),
    total_sq_ft      numeric(12, 0),

    valuation        numeric(14, 2),    -- job value; NULL if none on record
    contractor_name  text,
    cslb_license     text,              -- California contractor licence number

    -- 'detail' = read from the permit's own page; 'print' = read from the
    -- public printable permit; 'index' = only the basics from the public
    -- issued-permits list. See README.
    data_level       text NOT NULL CHECK (data_level IN ('detail', 'print', 'index')),
    source_url       text,

    first_seen_at    timestamptz NOT NULL,   -- when the scraper first saw it
    updated_at       timestamptz NOT NULL,   -- when it last changed
    loaded_at        timestamptz NOT NULL DEFAULT now(),

    PRIMARY KEY (county_id, permit_no)
);

-- Added Nov 26, 2026 with the printable permit. Done as ALTERs so that an
-- existing database is upgraded in place; a new one gets the same result.
ALTER TABLE permits ADD COLUMN IF NOT EXISTS contractor_address text;
-- State contractor license, matched from contractor name and address.
ALTER TABLE permits ADD COLUMN IF NOT EXISTS contractor_phone text;
ALTER TABLE permits ADD COLUMN IF NOT EXISTS license_status   text;
ALTER TABLE permits ADD COLUMN IF NOT EXISTS license_classes  text;
ALTER TABLE permits ADD COLUMN IF NOT EXISTS license_expires  date;
ALTER TABLE permits ADD COLUMN IF NOT EXISTS license_match    text;
ALTER TABLE permits DROP CONSTRAINT IF EXISTS permits_data_level_check;
ALTER TABLE permits ADD CONSTRAINT permits_data_level_check
    CHECK (data_level IN ('detail', 'print', 'index'));

CREATE INDEX IF NOT EXISTS ix_permits_issued    ON permits (issued_date);
CREATE INDEX IF NOT EXISTS ix_permits_type      ON permits (county_id, permit_type);
CREATE INDEX IF NOT EXISTS ix_permits_contractor ON permits (cslb_license)
    WHERE cslb_license IS NOT NULL;

-- The view the dashboard and the findings queries read. It adds the shared
-- category, the sector, and the issue month, so every query does not have to
-- repeat the join. Unmapped types fall into 'Other' rather than vanishing.
-- Dropped and rebuilt every load: "p.*" changes shape when a column is added,
-- and CREATE OR REPLACE cannot reorder a view's columns.
DROP VIEW IF EXISTS permits_v;
CREATE VIEW permits_v AS
SELECT
    p.*,
    COALESCE(m.category, 'Other')                 AS category,
    COALESCE(m.sector, 'other')                   AS sector,
    date_trunc('month', p.issued_date)::date      AS issued_month,
    c.county_name
FROM permits p
JOIN counties c USING (county_id)
LEFT JOIN permit_type_map m USING (county_id, permit_type);
