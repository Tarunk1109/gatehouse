-- Gatehouse schema, version 001.
-- Ids are random uuid4. Every listed table has a `seq bigserial` used for
-- keyset pagination on (scope, seq): rows inserted in one transaction share
-- now(), so (created_at, id) would order a batch randomly.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------- users/auth
CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq           bigserial NOT NULL UNIQUE,
    email         text NOT NULL UNIQUE CHECK (email = lower(email)),
    name          text NOT NULL,
    password_hash text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user_idx ON sessions (user_id);
CREATE INDEX sessions_expires_idx ON sessions (expires_at);

CREATE TABLE login_failures (
    id         bigserial PRIMARY KEY,
    email      text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX login_failures_email_idx ON login_failures (email, created_at);
CREATE INDEX login_failures_created_idx ON login_failures (created_at);

-- ---------------------------------------------------------------- tenancy
CREATE TABLE organizations (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq        bigserial NOT NULL UNIQUE,
    name       text NOT NULL,
    slug       text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
    org_id     uuid NOT NULL REFERENCES organizations(id),
    user_id    uuid NOT NULL REFERENCES users(id),
    seq        bigserial NOT NULL UNIQUE,
    role       text NOT NULL CHECK (role IN ('owner', 'staff')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, user_id)
);
CREATE INDEX memberships_org_seq_idx ON memberships (org_id, seq);
CREATE INDEX memberships_user_seq_idx ON memberships (user_id, seq);

-- ---------------------------------------------------------------- catalogue
CREATE TABLE events (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq             bigserial NOT NULL UNIQUE,
    org_id          uuid NOT NULL REFERENCES organizations(id),
    title           text NOT NULL,
    description     text NOT NULL DEFAULT '',
    timezone        text NOT NULL,
    starts_at_local text NOT NULL,
    ends_at_local   text NOT NULL,
    starts_at       timestamptz NOT NULL,
    ends_at         timestamptz NOT NULL,
    status          text NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'published', 'cancelled')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (ends_at > starts_at)
);
CREATE INDEX events_org_seq_idx ON events (org_id, seq);
CREATE INDEX events_published_seq_idx ON events (seq) WHERE status = 'published';
CREATE INDEX events_org_published_seq_idx ON events (org_id, seq) WHERE status = 'published';

CREATE TABLE event_covers (
    event_id     uuid PRIMARY KEY REFERENCES events(id),
    content_type text NOT NULL CHECK (content_type IN ('image/png', 'image/jpeg')),
    data         bytea NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ticket_types (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq           bigserial NOT NULL UNIQUE,
    event_id      uuid NOT NULL REFERENCES events(id),
    org_id        uuid NOT NULL REFERENCES organizations(id),
    name          text NOT NULL,
    price_cents   integer NOT NULL CHECK (price_cents BETWEEN 0 AND 100000000),
    quantity      integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    max_per_order integer NOT NULL DEFAULT 10 CHECK (max_per_order BETWEEN 1 AND 1000),
    sales_start   timestamptz,
    sales_end     timestamptz,
    sold_count    integer NOT NULL DEFAULT 0 CHECK (sold_count >= 0),
    held_count    integer NOT NULL DEFAULT 0 CHECK (held_count >= 0),
    created_at    timestamptz NOT NULL DEFAULT now(),
    -- Backstop: overselling is impossible even with an application bug.
    CHECK (sold_count + held_count <= quantity)
);
CREATE INDEX ticket_types_event_seq_idx ON ticket_types (event_id, seq);

-- ---------------------------------------------------------------- orders
CREATE TABLE orders (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq             bigserial NOT NULL UNIQUE,
    user_id         uuid NOT NULL REFERENCES users(id),
    event_id        uuid NOT NULL REFERENCES events(id),
    org_id          uuid NOT NULL REFERENCES organizations(id),
    total_cents     bigint NOT NULL CHECK (total_cents >= 0),
    status          text NOT NULL CHECK (status IN
                    ('pending', 'paid', 'cancelled', 'expired', 'partially_refunded', 'refunded')),
    expires_at      timestamptz,
    paid_at         timestamptz,
    card_last4      text CHECK (card_last4 ~ '^[0-9]{4}$'),
    idempotency_key text,
    source          text NOT NULL DEFAULT 'checkout' CHECK (source IN ('checkout', 'waitlist')),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX orders_user_seq_idx ON orders (user_id, seq);
CREATE INDEX orders_org_seq_idx ON orders (org_id, seq);
CREATE INDEX orders_event_idx ON orders (event_id);
CREATE INDEX orders_pending_expiry_idx ON orders (expires_at) WHERE status = 'pending';

CREATE TABLE order_items (
    order_id         uuid NOT NULL REFERENCES orders(id),
    ticket_type_id   uuid NOT NULL REFERENCES ticket_types(id),
    quantity         integer NOT NULL CHECK (quantity > 0),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents >= 0),
    PRIMARY KEY (order_id, ticket_type_id)
);
CREATE INDEX order_items_tt_idx ON order_items (ticket_type_id);

CREATE TABLE refunds (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq          bigserial NOT NULL UNIQUE,
    org_id       uuid NOT NULL REFERENCES organizations(id),
    order_id     uuid NOT NULL REFERENCES orders(id),
    amount_cents bigint NOT NULL CHECK (amount_cents >= 0),
    ticket_ids   uuid[] NOT NULL,
    reason       text NOT NULL CHECK (reason IN ('refund', 'event_cancelled')),
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX refunds_order_idx ON refunds (order_id);

CREATE TABLE tickets (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq            bigserial NOT NULL UNIQUE,
    org_id         uuid NOT NULL REFERENCES organizations(id),
    event_id       uuid NOT NULL REFERENCES events(id),
    ticket_type_id uuid NOT NULL REFERENCES ticket_types(id),
    order_id       uuid REFERENCES orders(id),          -- NULL = complimentary (CSV import)
    refund_id      uuid REFERENCES refunds(id),
    holder_email   text NOT NULL,
    holder_name    text,
    code           text NOT NULL UNIQUE,
    price_cents    integer NOT NULL CHECK (price_cents >= 0),
    status         text NOT NULL DEFAULT 'valid' CHECK (status IN ('valid', 'void', 'checked_in')),
    checked_in_at  timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tickets_event_seq_idx ON tickets (event_id, seq);
CREATE INDEX tickets_order_idx ON tickets (order_id);
CREATE INDEX tickets_holder_seq_idx ON tickets (holder_email, seq);
CREATE INDEX tickets_tt_idx ON tickets (ticket_type_id);

CREATE TABLE idempotency_keys (
    user_id         uuid NOT NULL REFERENCES users(id),
    key             text NOT NULL,
    fingerprint     text NOT NULL,
    response_status integer,
    response_body   jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, key)
);

-- ---------------------------------------------------------------- ledger
CREATE TABLE ledger_entries (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq          bigserial NOT NULL UNIQUE,
    org_id       uuid NOT NULL REFERENCES organizations(id),
    order_id     uuid NOT NULL REFERENCES orders(id),
    refund_id    uuid REFERENCES refunds(id),
    type         text NOT NULL CHECK (type IN ('payment', 'refund')),
    amount_cents bigint NOT NULL CHECK (amount_cents >= 0),
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK ((type = 'refund') = (refund_id IS NOT NULL))
);
CREATE INDEX ledger_org_seq_idx ON ledger_entries (org_id, seq);
CREATE INDEX ledger_org_type_idx ON ledger_entries (org_id, type) INCLUDE (amount_cents);
-- Double payment and double refund are impossible at the DB level.
CREATE UNIQUE INDEX ledger_one_payment_per_order ON ledger_entries (order_id) WHERE type = 'payment';
CREATE UNIQUE INDEX ledger_one_entry_per_refund ON ledger_entries (refund_id) WHERE type = 'refund';

CREATE FUNCTION ledger_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER ledger_no_update_delete
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_append_only();
CREATE TRIGGER ledger_no_truncate
    BEFORE TRUNCATE ON ledger_entries
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_append_only();

-- ---------------------------------------------------------------- waitlist
CREATE TABLE waitlist_entries (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq            bigserial NOT NULL UNIQUE,
    ticket_type_id uuid NOT NULL REFERENCES ticket_types(id),
    user_id        uuid NOT NULL REFERENCES users(id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (ticket_type_id, user_id)
);
CREATE INDEX waitlist_tt_seq_idx ON waitlist_entries (ticket_type_id, seq);

-- ---------------------------------------------------------------- webhooks
CREATE TABLE webhooks (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq         bigserial NOT NULL UNIQUE,
    org_id      uuid NOT NULL REFERENCES organizations(id),
    url         text NOT NULL,
    event_types text[] NOT NULL,
    secret      text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX webhooks_org_seq_idx ON webhooks (org_id, seq);

CREATE TABLE webhook_deliveries (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id        uuid NOT NULL,                       -- payload "id", stable across retries
    webhook_id      uuid NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    org_id          uuid NOT NULL REFERENCES organizations(id),
    type            text NOT NULL,
    payload         jsonb NOT NULL,
    state           text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'delivered', 'failed')),
    attempts        integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    locked_until    timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (event_id, webhook_id)
);
CREATE INDEX webhook_deliveries_due_idx ON webhook_deliveries (next_attempt_at) WHERE state = 'pending';

CREATE TABLE webhook_attempts (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq         bigserial NOT NULL UNIQUE,
    delivery_id uuid NOT NULL REFERENCES webhook_deliveries(id) ON DELETE CASCADE,
    webhook_id  uuid NOT NULL REFERENCES webhooks(id) ON DELETE CASCADE,
    status_code integer,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX webhook_attempts_webhook_seq_idx ON webhook_attempts (webhook_id, seq);
