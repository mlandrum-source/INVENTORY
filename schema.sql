-- ============================================================
-- Vacuum Component Inventory — target schema
-- Replaces AppSheet/Sheets Components + Assets tables.
--
-- Design drivers (from audit of the AppSheet export):
--   1. Serial collisions must be impossible, not merely unlikely.
--   2. Status must live in exactly one place.
--   3. Location must be a controlled vocabulary, not free text.
--   4. Current state must be DERIVED from an append-only event log,
--      so "how did this unit get here" is always answerable.
--   5. Service/calibration is first-class, not a Notes string.
-- ============================================================

CREATE EXTENSION IF NOT EXISTS "pgcrypto";   -- gen_random_uuid()
CREATE EXTENSION IF NOT EXISTS "pg_trgm";    -- fuzzy part-number matching

-- ------------------------------------------------------------
-- Controlled vocabularies
-- ------------------------------------------------------------

-- Replaces the polluted `Type` column, which mixed taxonomy
-- ("Gauge", "Turbo Pump") with model names ("NeoDry 30G").
CREATE TABLE component_class (
    code            text PRIMARY KEY,
    label           text NOT NULL,
    -- Does an instance of this class carry a calibration interval?
    is_calibrated   boolean NOT NULL DEFAULT false,
    -- Does an instance accrue service hours?
    tracks_runtime  boolean NOT NULL DEFAULT false
);

INSERT INTO component_class (code, label, is_calibrated, tracks_runtime) VALUES
    ('GAUGE_CC',    'Cold cathode gauge',        true,  false),
    ('GAUGE_PIRANI','Pirani gauge',              true,  false),
    ('GAUGE_CAP',   'Capacitance manometer',     true,  false),
    ('PUMP_TURBO',  'Turbomolecular pump',       false, true ),
    ('PUMP_DRY',    'Dry / roughing pump',       false, true ),
    ('SENSOR_FLOW', 'Flow sensor',               true,  false);

CREATE TABLE asset_status (
    code  text PRIMARY KEY,
    label text NOT NULL,
    -- Is a unit in this status expected to have a location?
    requires_location boolean NOT NULL DEFAULT true,
    -- Is this a terminal status? (blocks further installs)
    is_terminal boolean NOT NULL DEFAULT false
);

INSERT INTO asset_status (code, label, requires_location, is_terminal) VALUES
    ('IN_STOCK',    'In stock',            true,  false),
    ('INSTALLED',   'Installed / in use',  true,  false),
    ('OUT_SERVICE', 'Out for service',     true,  false),
    ('LOANED',      'Loaned out',          true,  false),
    ('QUARANTINE',  'Quarantined',         true,  false),
    ('RETIRED',     'Retired',             false, true );

-- ------------------------------------------------------------
-- Locations: hierarchical, controlled.
--
-- Two kinds coexist and must not be conflated:
--   STORAGE  — a shelf/cage/dock. Holds spares.
--   BEAMLINE — an LCLS PV-addressable position. Holds one unit.
-- The old schema smeared these together, which is how
-- "Status = In Use, Location = In Stock - Storage" happened.
-- ------------------------------------------------------------
CREATE TABLE location (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind        text NOT NULL CHECK (kind IN ('STORAGE','BEAMLINE','EXTERNAL')),

    -- Canonical name. For BEAMLINE, this is the normalized PV base
    -- in LCLS convention: AREA:SYS:DEV_NN  (colons, uppercase).
    -- e.g. EM2L0:GEM:PRO_30, AT1K0:GAS:PTM_140
    canonical   text NOT NULL,
    label       text,            -- human-friendly display name
    parent_id   uuid REFERENCES location(id),
    active      boolean NOT NULL DEFAULT true,

    CONSTRAINT location_canonical_uniq UNIQUE (canonical),
    -- A beamline slot is a PV path; enforce the shape so
    -- 'Em2lo-gem-ptm-50' (letter O) can never be stored.
    CONSTRAINT beamline_pv_shape CHECK (
        kind <> 'BEAMLINE'
        OR canonical ~ '^[A-Z]{2}[0-9][A-Z][0-9]:[A-Z]{2,4}:[A-Z]{2,4}_[0-9]{1,3}$'
    )
);

-- Every historical spelling maps here, so old exports and
-- future typos resolve to one canonical row instead of
-- creating a 25th variant of "red cage".
CREATE TABLE location_alias (
    alias       text PRIMARY KEY,
    location_id uuid NOT NULL REFERENCES location(id)
);

-- ------------------------------------------------------------
-- Component types (the catalog / vocabulary)
-- ------------------------------------------------------------
CREATE TABLE component (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    class_code      text NOT NULL REFERENCES component_class(code),
    name            text NOT NULL,
    manufacturer    text NOT NULL,

    part_number     text NOT NULL,
    -- Derived, generated: uppercase, strip all non-alphanumerics.
    -- This is the column you match against. Never match raw.
    canonical_pn    text GENERATED ALWAYS AS (
                        upper(regexp_replace(part_number, '[^A-Za-z0-9]', '', 'g'))
                    ) STORED,

    -- Variant flags that were previously buried in the `Type`
    -- column or in the model name. EMT1300MCWB vs EMT1300MRCWB
    -- differ by ONE character and one of them is rad-hard;
    -- that distinction must be queryable, not inferred by eye.
    rad_hardened    boolean NOT NULL DEFAULT false,
    variant_notes   text,

    description     text,
    reorder_level   integer NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
    reference_image text,   -- seed image for vision candidate matching

    -- Calibration interval in days; NULL if not calibrated.
    cal_interval_days integer CHECK (cal_interval_days > 0),

    CONSTRAINT component_pn_uniq UNIQUE (manufacturer, canonical_pn)
);

CREATE INDEX component_canonical_pn_trgm
    ON component USING gin (canonical_pn gin_trgm_ops);

-- ------------------------------------------------------------
-- Assets: one row per PHYSICAL UNIT, forever.
--
-- The single most important line in this file is the UNIQUE
-- constraint below. It is the thing Sheets cannot do, and its
-- absence is why serials 413065 and 413069 each exist twice
-- with contradictory status.
-- ------------------------------------------------------------
CREATE TABLE asset (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    component_id    uuid NOT NULL REFERENCES component(id),

    serial_number   text NOT NULL,
    -- Normalized for comparison: uppercase, alphanumeric only.
    canonical_serial text GENERATED ALWAYS AS (
                        upper(regexp_replace(serial_number, '[^A-Za-z0-9]', '', 'g'))
                     ) STORED,

    -- Locally-applied property tag / DataMatrix payload.
    -- Populated at intake after ONE verified human read of the
    -- vendor serial. Every scan thereafter is deterministic.
    property_tag    text,

    received_on     date,
    -- Denormalized current state, maintained by trigger from the
    -- event ledger. Read this; never write it directly.
    status_code     text NOT NULL REFERENCES asset_status(code)
                        DEFAULT 'IN_STOCK',
    location_id     uuid REFERENCES location(id),
    last_event_at   timestamptz,

    CONSTRAINT asset_serial_uniq UNIQUE (component_id, canonical_serial),
    CONSTRAINT asset_tag_uniq    UNIQUE (property_tag)
);

-- A beamline slot holds at most one asset at a time. This is a
-- real physical constraint and the database should know it.
CREATE UNIQUE INDEX asset_one_per_beamline_slot
    ON asset (location_id)
    WHERE location_id IS NOT NULL
      AND status_code = 'INSTALLED';

-- ------------------------------------------------------------
-- Event ledger: append-only. The source of truth.
--
-- Current stock is COUNT(*) over derived state, not a cell
-- someone edits. Retirement is an EVENT, not a second row —
-- which is the modeling error that produced the duplicates.
-- ------------------------------------------------------------
CREATE TABLE asset_event (
    id              bigserial PRIMARY KEY,
    asset_id        uuid NOT NULL REFERENCES asset(id),
    occurred_at     timestamptz NOT NULL DEFAULT now(),
    recorded_at     timestamptz NOT NULL DEFAULT now(),

    event_type      text NOT NULL CHECK (event_type IN (
                        'RECEIVED','INSTALLED','REMOVED','MOVED',
                        'SENT_SERVICE','RETURNED_SERVICE',
                        'CALIBRATED','LOANED','RETURNED_LOAN',
                        'VENTED_TO_AIR','CONTAMINATED','RETIRED',
                        'CORRECTION'
                    )),

    from_status     text REFERENCES asset_status(code),
    to_status       text REFERENCES asset_status(code),
    from_location   uuid REFERENCES location(id),
    to_location     uuid REFERENCES location(id),

    -- Provenance. Distinguishes a human keystroke from an
    -- AI-proposed write, which is what makes a bad batch
    -- reversible and gives you an eval set.
    source          text NOT NULL DEFAULT 'MANUAL'
                        CHECK (source IN ('MANUAL','SCAN_CODE','VISION_OCR','IMPORT','API')),
    confidence      numeric(4,3) CHECK (confidence BETWEEN 0 AND 1),
    capture_image   text,           -- object-store ref for the photo
    confirmed_by    text NOT NULL,  -- never NULL: a human always confirms
    counterparty    text,           -- replaces free-text 'XPP borrow'
    note            text
);

CREATE INDEX asset_event_asset_time ON asset_event (asset_id, occurred_at DESC);
CREATE INDEX asset_event_source     ON asset_event (source, recorded_at DESC);

-- Calibration is its own record because "due date" drives work.
CREATE TABLE calibration (
    id            bigserial PRIMARY KEY,
    asset_id      uuid NOT NULL REFERENCES asset(id),
    performed_on  date NOT NULL,
    due_on        date NOT NULL,
    performed_by  text,
    certificate   text,
    CONSTRAINT cal_dates CHECK (due_on > performed_on)
);

-- ------------------------------------------------------------
-- Derived views — what the app actually reads
-- ------------------------------------------------------------

-- On-hand count per component. A SUM, not a stored number.
CREATE VIEW v_stock_on_hand AS
SELECT  c.id            AS component_id,
        c.name,
        c.manufacturer,
        c.part_number,
        c.rad_hardened,
        c.reorder_level,
        count(*) FILTER (WHERE a.status_code = 'IN_STOCK')  AS qty_in_stock,
        count(*) FILTER (WHERE a.status_code = 'INSTALLED') AS qty_installed,
        count(*) FILTER (WHERE a.status_code = 'OUT_SERVICE') AS qty_service,
        count(*) FILTER (WHERE a.status_code NOT IN ('RETIRED')) AS qty_active,
        (count(*) FILTER (WHERE a.status_code = 'IN_STOCK')
            < c.reorder_level) AS below_reorder
FROM component c
LEFT JOIN asset a ON a.component_id = c.id
GROUP BY c.id;

-- Calibration due. This is the query that justifies the whole app:
-- not "how many Baratrons do I have" but "which one is overdue".
CREATE VIEW v_calibration_due AS
SELECT  a.id AS asset_id,
        a.serial_number,
        c.name AS component,
        l.canonical AS location,
        cal.due_on,
        cal.due_on - current_date AS days_remaining
FROM asset a
JOIN component c ON c.id = a.component_id
JOIN component_class cc ON cc.code = c.class_code AND cc.is_calibrated
LEFT JOIN location l ON l.id = a.location_id
LEFT JOIN LATERAL (
    SELECT * FROM calibration k
    WHERE k.asset_id = a.id
    ORDER BY k.performed_on DESC LIMIT 1
) cal ON true
WHERE a.status_code <> 'RETIRED';

-- Full provenance for one unit. Answers "how did 413065 get
-- into two contradictory states" — which the old schema cannot.
CREATE VIEW v_asset_history AS
SELECT  a.serial_number,
        c.name AS component,
        e.occurred_at,
        e.event_type,
        e.from_status, e.to_status,
        lf.canonical AS from_location,
        lt.canonical AS to_location,
        e.source, e.confidence, e.confirmed_by, e.note
FROM asset_event e
JOIN asset a ON a.id = e.asset_id
JOIN component c ON c.id = a.component_id
LEFT JOIN location lf ON lf.id = e.from_location
LEFT JOIN location lt ON lt.id = e.to_location
ORDER BY a.serial_number, e.occurred_at;

-- Integrity monitor. Should always return zero rows.
CREATE VIEW v_integrity_violations AS
SELECT a.id, a.serial_number, 'missing_required_location' AS issue
FROM asset a
JOIN asset_status s ON s.code = a.status_code
WHERE s.requires_location AND a.location_id IS NULL
UNION ALL
SELECT a.id, a.serial_number, 'installed_at_storage_location'
FROM asset a
JOIN location l ON l.id = a.location_id
WHERE a.status_code = 'INSTALLED' AND l.kind = 'STORAGE'
UNION ALL
SELECT a.id, a.serial_number, 'no_events_recorded'
FROM asset a
WHERE NOT EXISTS (SELECT 1 FROM asset_event e WHERE e.asset_id = a.id);
