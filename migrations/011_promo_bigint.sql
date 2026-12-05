-- Gatehouse schema, version 011: promo amounts and redemption limits are any
-- positive integer (Addendum B), so they get bigint storage. The applied
-- discount is still clamped to the ticket price at order time.
ALTER TABLE promo_codes
    ALTER COLUMN discount_value  TYPE bigint,
    ALTER COLUMN max_redemptions TYPE bigint,
    ALTER COLUMN redemptions     TYPE bigint;
