-- Gatehouse schema, version 007: reserved seats (Addendum B, PB4).
--
-- A seated ticket type has one row per seat; its quantity is the number of
-- seats and its counters move exactly as for unseated types. Seat states change
-- only in app/inventory/service.py, under the ticket type lock (DECISIONS P-10).
-- order_seats records which seats an order bought (never changes); tickets
-- carry their seat. Backstops: a seat has an order iff it is not available, and
-- no two live tickets share a seat.

ALTER TABLE ticket_types ADD COLUMN seated boolean NOT NULL DEFAULT false;

CREATE TABLE seats (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq            bigserial NOT NULL UNIQUE,
    ticket_type_id uuid NOT NULL REFERENCES ticket_types(id),
    label          text NOT NULL CHECK (label ~ '^[A-Za-z0-9-]{1,10}$'),
    label_key      text NOT NULL,   -- upper(label): orders match ignoring case
    state          text NOT NULL DEFAULT 'available' CHECK (state IN ('available', 'held', 'sold')),
    order_id       uuid REFERENCES orders(id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT seats_key_is_upper CHECK (label_key = upper(label)),
    CONSTRAINT seats_order_iff_taken CHECK ((state = 'available') = (order_id IS NULL)),
    UNIQUE (ticket_type_id, label_key)
);
CREATE INDEX seats_tt_seq_idx ON seats (ticket_type_id, seq);
CREATE INDEX seats_tt_available_idx ON seats (ticket_type_id, seq) WHERE state = 'available';
CREATE INDEX seats_order_idx ON seats (order_id) WHERE order_id IS NOT NULL;

CREATE TABLE order_seats (
    order_id       uuid NOT NULL REFERENCES orders(id),
    seat_id        uuid NOT NULL REFERENCES seats(id),
    ticket_type_id uuid NOT NULL REFERENCES ticket_types(id),
    PRIMARY KEY (order_id, seat_id)
);

ALTER TABLE tickets
    ADD COLUMN seat_id    uuid REFERENCES seats(id),
    ADD COLUMN seat_label text,
    ADD CONSTRAINT tickets_seat_pair CHECK ((seat_id IS NULL) = (seat_label IS NULL));
-- A seat is never sold twice.
CREATE UNIQUE INDEX tickets_one_live_per_seat ON tickets (seat_id)
    WHERE seat_id IS NOT NULL AND status <> 'void';
