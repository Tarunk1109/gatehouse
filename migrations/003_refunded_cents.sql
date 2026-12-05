-- Gatehouse schema, version 003: per-ticket refund amounts (prepares Addendum B).
--
-- Every void ticket records refunded_cents, the amount paid back for it (0 for
-- free and complimentary tickets). A refund's amount_cents is the sum of its
-- tickets' refunded_cents, and the ledger's refunded total is reconciled
-- against it. Until Addendum B lands, refunded_cents = price_cents.
ALTER TABLE tickets ADD COLUMN refunded_cents bigint CHECK (refunded_cents >= 0);
ALTER TABLE tickets ADD CONSTRAINT tickets_void_has_refunded_cents
    CHECK ((status = 'void') = (refunded_cents IS NOT NULL));
