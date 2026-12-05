-- Gatehouse schema, version 005: promo codes (Addendum B, PB2).
--
-- promo_codes.redemptions and promo_redemptions are written only by
-- app/promos/service.py, under the promo row lock (taken after ticket type
-- locks, DECISIONS P-10). The CHECK and the partial unique index make
-- over-redemption and a double redemption by one user impossible even with a
-- code bug.

CREATE TABLE promo_codes (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq             bigserial NOT NULL UNIQUE,
    org_id          uuid NOT NULL REFERENCES organizations(id),
    event_id        uuid NOT NULL REFERENCES events(id),
    code            text NOT NULL CHECK (code ~ '^[A-Z0-9-]{4,32}$'),
    discount_type   text NOT NULL CHECK (discount_type IN ('percent', 'amount')),
    discount_value  integer NOT NULL CHECK (discount_value >= 1),
    max_redemptions integer CHECK (max_redemptions >= 1),
    redemptions     integer NOT NULL DEFAULT 0 CHECK (redemptions >= 0),
    ticket_type_ids uuid[] NOT NULL DEFAULT '{}',
    starts_at       timestamptz,
    ends_at         timestamptz,
    active          boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT promo_percent_le_100 CHECK (discount_type <> 'percent' OR discount_value <= 100),
    CONSTRAINT promo_within_max CHECK (max_redemptions IS NULL OR redemptions <= max_redemptions),
    CONSTRAINT promo_window CHECK (starts_at IS NULL OR ends_at IS NULL OR ends_at > starts_at),
    UNIQUE (event_id, code)
);
CREATE INDEX promo_codes_event_seq_idx ON promo_codes (event_id, seq);

CREATE TABLE promo_redemptions (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    promo_code_id uuid NOT NULL REFERENCES promo_codes(id),
    user_id       uuid NOT NULL REFERENCES users(id),
    order_id      uuid NOT NULL UNIQUE REFERENCES orders(id),
    active        boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now()
);
-- A user holds at most one live redemption of a code.
CREATE UNIQUE INDEX promo_redemptions_one_live ON promo_redemptions (promo_code_id, user_id)
    WHERE active;

ALTER TABLE orders
    ADD COLUMN promo_code_id uuid REFERENCES promo_codes(id),
    ADD COLUMN promo_code    text,  -- the upper-case code, for order objects
    ADD CONSTRAINT orders_promo_pair CHECK ((promo_code_id IS NULL) = (promo_code IS NULL));
