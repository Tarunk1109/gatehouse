-- Gatehouse schema, version 004: fees and tax (Addendum B, PB1).
--
-- Prices are fixed per unit on order_items when the order is created and
-- copied onto each ticket at issue. tickets.price_cents is the price paid
-- (after any promo discount). Refunds pay back price + tax, event
-- cancellations price + fee + tax; refunds.fee_cents / tax_cents record the
-- fee and tax parts paid back, for the ledger summary.

ALTER TABLE ticket_types ADD COLUMN fee_cents integer NOT NULL DEFAULT 0
    CHECK (fee_cents BETWEEN 0 AND 100000000);

ALTER TABLE events ADD COLUMN tax_rate_bps integer NOT NULL DEFAULT 0
    CHECK (tax_rate_bps BETWEEN 0 AND 2500);

ALTER TABLE order_items
    ADD COLUMN unit_discount_cents integer NOT NULL DEFAULT 0 CHECK (unit_discount_cents >= 0),
    ADD COLUMN unit_fee_cents      integer NOT NULL DEFAULT 0 CHECK (unit_fee_cents >= 0),
    ADD COLUMN unit_tax_cents      integer NOT NULL DEFAULT 0 CHECK (unit_tax_cents >= 0),
    ADD CONSTRAINT order_items_discount_le_price CHECK (unit_discount_cents <= unit_price_cents);

ALTER TABLE orders
    ADD COLUMN subtotal_cents bigint NOT NULL DEFAULT 0 CHECK (subtotal_cents >= 0),
    ADD COLUMN discount_cents bigint NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    ADD COLUMN fees_cents     bigint NOT NULL DEFAULT 0 CHECK (fees_cents >= 0),
    ADD COLUMN tax_cents      bigint NOT NULL DEFAULT 0 CHECK (tax_cents >= 0);
UPDATE orders SET subtotal_cents = total_cents;
ALTER TABLE orders ADD CONSTRAINT orders_total_breakdown
    CHECK (total_cents = subtotal_cents - discount_cents + fees_cents + tax_cents);

-- Defaults of 0 make complimentary (CSV) tickets cost nothing without code changes.
ALTER TABLE tickets
    ADD COLUMN fee_cents integer NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
    ADD COLUMN tax_cents integer NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
    ADD CONSTRAINT tickets_refund_le_paid
        CHECK (refunded_cents IS NULL OR refunded_cents <= price_cents + fee_cents + tax_cents);

ALTER TABLE refunds
    ADD COLUMN fee_cents bigint NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
    ADD COLUMN tax_cents bigint NOT NULL DEFAULT 0 CHECK (tax_cents >= 0);
