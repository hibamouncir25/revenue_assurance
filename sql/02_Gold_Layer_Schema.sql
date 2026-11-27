-- Revenue Assurance Gold schema v2.
-- WARNING: this script DROPS the existing Gold tables. Back up the database first.
-- Run only through: python scripts/gold_reconciliation.py --init-db --confirm-destructive

DROP TABLE IF EXISTS reconciliation_audit CASCADE;
DROP TABLE IF EXISTS gold_pipeline_runs CASCADE;
DROP TABLE IF EXISTS fact_reconciliation CASCADE;
DROP TABLE IF EXISTS fact_billing CASCADE;
DROP TABLE IF EXISTS fact_usage CASCADE;
DROP TABLE IF EXISTS dim_customer CASCADE;

CREATE TABLE dim_customer (
    customer_key        BIGINT PRIMARY KEY, -- stable source/customer key from Silver
    crm_customer_id     VARCHAR(100),
    billing_customer_id VARCHAR(100),
    api_key             VARCHAR(128),        -- nullable; never used as the join key
    customer_name       VARCHAR(255),
    country             VARCHAR(80),
    plan                VARCHAR(100),
    customer_status     VARCHAR(50) NOT NULL DEFAULT 'UNKNOWN',
    in_crm              BOOLEAN NOT NULL DEFAULT FALSE,
    in_billing          BOOLEAN NOT NULL DEFAULT FALSE,
    in_usage            BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_dim_customer_api_key ON dim_customer(api_key);
CREATE INDEX ix_dim_customer_crm_id ON dim_customer(crm_customer_id);
CREATE INDEX ix_dim_customer_billing_id ON dim_customer(billing_customer_id);

CREATE TABLE fact_usage (
    customer_key    BIGINT NOT NULL REFERENCES dim_customer(customer_key),
    usage_period    DATE NOT NULL,
    total_units     BIGINT NOT NULL CHECK (total_units >= 0),
    expected_amount NUMERIC(18, 6) NOT NULL,
    PRIMARY KEY (customer_key, usage_period)
);

CREATE TABLE fact_billing (
    invoice_id             VARCHAR(100) PRIMARY KEY,
    customer_key           BIGINT NOT NULL REFERENCES dim_customer(customer_key),
    billing_period         DATE NOT NULL,
    invoice_date           DATE NOT NULL,
    subscription_fee       NUMERIC(18, 6) NOT NULL DEFAULT 0,
    usage_charge_invoiced  NUMERIC(18, 6) NOT NULL DEFAULT 0,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_fact_billing_customer_period ON fact_billing(customer_key, billing_period);

-- One row per customer and commercial usage period. MATCHED rows are retained for
-- control totals, while the UI only displays current non-matched findings.
CREATE TABLE fact_reconciliation (
    reconciliation_id    BIGSERIAL PRIMARY KEY,
    run_id               VARCHAR(80) NOT NULL,
    customer_key         BIGINT NOT NULL REFERENCES dim_customer(customer_key),
    period_start         DATE NOT NULL,
    expected_amount      NUMERIC(18, 6) NOT NULL DEFAULT 0,
    billed_amount        NUMERIC(18, 6) NOT NULL DEFAULT 0,
    discrepancy_amount   NUMERIC(18, 6) NOT NULL DEFAULT 0, -- billed - expected
    discrepancy_reason   VARCHAR(50) NOT NULL,
    defect_classification VARCHAR(50) NOT NULL,
    lifecycle_status     VARCHAR(20) NOT NULL DEFAULT 'open'
                         CHECK (lifecycle_status IN ('open', 'investigating', 'resolved')),
    is_current           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_reconciliation_customer_period UNIQUE (customer_key, period_start)
);

CREATE INDEX ix_reconciliation_current_status
    ON fact_reconciliation(is_current, lifecycle_status, period_start);

CREATE TABLE reconciliation_audit (
    audit_id           BIGSERIAL PRIMARY KEY,
    reconciliation_id  BIGINT NOT NULL REFERENCES fact_reconciliation(reconciliation_id) ON DELETE CASCADE,
    changed_at         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor              VARCHAR(100) NOT NULL DEFAULT 'system',
    from_status        VARCHAR(20),
    to_status          VARCHAR(20) NOT NULL,
    note               TEXT
);

CREATE INDEX ix_reconciliation_audit_finding
    ON reconciliation_audit(reconciliation_id, audit_id);

CREATE TABLE gold_pipeline_runs (
    run_id                   VARCHAR(80) PRIMARY KEY,
    silver_run_id            VARCHAR(80) NOT NULL,
    finished_at              TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    customer_rows            INTEGER NOT NULL,
    usage_rows               INTEGER NOT NULL,
    invoice_rows             INTEGER NOT NULL,
    reconciliation_rows      INTEGER NOT NULL,
    expected_usage_total     NUMERIC(20, 6) NOT NULL,
    invoiced_usage_total     NUMERIC(20, 6) NOT NULL
);
