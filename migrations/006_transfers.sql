-- Gatehouse schema, version 006: ticket transfers (Addendum B, PB3).
--
-- A transfer changes holder_email and code and adds 1 to transfer_count (at
-- most 3). holder_email is stored lowercased, so the existing
-- tickets_holder_seq_idx serves holder lookups and /me/tickets.
ALTER TABLE tickets ADD COLUMN transfer_count integer NOT NULL DEFAULT 0
    CHECK (transfer_count BETWEEN 0 AND 3);
