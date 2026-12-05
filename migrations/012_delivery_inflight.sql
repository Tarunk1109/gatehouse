-- Per-webhook in-flight check in the delivery lease query.
CREATE INDEX webhook_deliveries_inflight_idx ON webhook_deliveries (webhook_id) WHERE locked_until IS NOT NULL;
