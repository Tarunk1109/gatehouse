-- Ledger, inventory, order, waitlist and team tree invariants (PLAN §4.7, Addendum A,
-- DECISIONS P-8), plus Addendum B pricing, promo, transfer and seat invariants. Zero rows means healthy. Refunded totals use tickets.refunded_cents
-- (the amount paid back per void ticket), never recomputed prices.
-- Run: docker compose exec -T db psql -U gatehouse -d gatehouse < scripts/reconcile.sql
-- Each row names the violated check and the offending resource.

WITH
tt_actual AS (
    SELECT tt.id,
           tt.quantity,
           tt.sold_count,
           tt.held_count,
           (SELECT count(*) FROM tickets t
             WHERE t.ticket_type_id = tt.id AND t.status <> 'void') AS live_tickets,
           (SELECT coalesce(sum(oi.quantity), 0) FROM order_items oi
              JOIN orders o ON o.id = oi.order_id
             WHERE oi.ticket_type_id = tt.id AND o.status = 'pending') AS pending_qty,
           (SELECT count(*) FROM waitlist_entries w WHERE w.ticket_type_id = tt.id) AS waiting,
           (SELECT e.status = 'published' AND e.starts_at > now()
              FROM events e WHERE e.id = tt.event_id) AS promotable,
           (SELECT e.status FROM events e WHERE e.id = tt.event_id) AS event_status
      FROM ticket_types tt
),
org_ledger AS (
    SELECT o.id AS org_id,
           (SELECT coalesce(sum(amount_cents), 0) FROM ledger_entries l
             WHERE l.org_id = o.id AND l.type = 'payment') AS gross,
           (SELECT coalesce(sum(amount_cents), 0) FROM ledger_entries l
             WHERE l.org_id = o.id AND l.type = 'refund') AS refunded,
           (SELECT coalesce(sum(total_cents), 0) FROM orders x
             WHERE x.org_id = o.id AND x.paid_at IS NOT NULL) AS paid_total,
           (SELECT coalesce(sum(refunded_cents), 0) FROM tickets t
             WHERE t.org_id = o.id AND t.status = 'void') AS refunded_tickets
      FROM organizations o
)
SELECT 'sold_count <> live tickets' AS check, id::text AS subject,
       format('sold=%s tickets=%s', sold_count, live_tickets) AS detail
  FROM tt_actual WHERE sold_count <> live_tickets
UNION ALL
SELECT 'held_count <> pending quantity', id::text,
       format('held=%s pending=%s', held_count, pending_qty)
  FROM tt_actual WHERE held_count <> pending_qty
UNION ALL
SELECT 'waitlist non-empty while units remain (published, not started)', id::text,
       format('remaining=%s waiting=%s', quantity - sold_count - held_count, waiting)
  FROM tt_actual WHERE waiting > 0 AND quantity - sold_count - held_count > 0 AND promotable
UNION ALL
SELECT 'cancelled event with counters, waitlist or live tickets', id::text,
       format('sold=%s held=%s waiting=%s live=%s', sold_count, held_count, waiting, live_tickets)
  FROM tt_actual
 WHERE event_status = 'cancelled' AND (sold_count + held_count + waiting + live_tickets) > 0
UNION ALL
SELECT 'ledger gross <> paid order totals', org_id::text,
       format('gross=%s paid=%s', gross, paid_total)
  FROM org_ledger WHERE gross <> paid_total
UNION ALL
SELECT 'ledger refunded <> sum of refunded_cents over void tickets', org_id::text,
       format('refunded=%s tickets=%s', refunded, refunded_tickets)
  FROM org_ledger WHERE refunded <> refunded_tickets
UNION ALL
SELECT 'paid order without exactly one payment entry', o.id::text,
       format('entries=%s total=%s', count(l.id), o.total_cents)
  FROM orders o
  LEFT JOIN ledger_entries l ON l.order_id = o.id AND l.type = 'payment'
 WHERE o.paid_at IS NOT NULL AND o.total_cents > 0
 GROUP BY o.id, o.total_cents
HAVING count(l.id) <> 1
UNION ALL
SELECT 'payment entry for an unpaid or free order', l.order_id::text,
       format('amount=%s', l.amount_cents)
  FROM ledger_entries l JOIN orders o ON o.id = l.order_id
 WHERE l.type = 'payment' AND (o.paid_at IS NULL OR o.total_cents = 0 OR l.amount_cents <> o.total_cents)
UNION ALL
SELECT 'ticket count <> item quantity on a paid order', oi.order_id::text,
       format('tt=%s quantity=%s tickets=%s', oi.ticket_type_id,  oi.quantity,
              (SELECT count(*) FROM tickets t
                WHERE t.order_id = oi.order_id AND t.ticket_type_id = oi.ticket_type_id))
  FROM order_items oi JOIN orders o ON o.id = oi.order_id
 WHERE o.paid_at IS NOT NULL
   AND oi.quantity <> (SELECT count(*) FROM tickets t
                        WHERE t.order_id = oi.order_id AND t.ticket_type_id = oi.ticket_type_id)
UNION ALL
SELECT 'tickets on an order that was never paid', o.id::text, o.status
  FROM orders o
 WHERE o.paid_at IS NULL AND EXISTS (SELECT 1 FROM tickets t WHERE t.order_id = o.id)
UNION ALL
SELECT 'team depth <> parent depth + 1', c.id::text,
       format('depth=%s parent_depth=%s', c.depth, p.depth)
  FROM teams c JOIN teams p ON p.id = c.parent_team_id
 WHERE c.depth <> p.depth + 1
UNION ALL
SELECT 'team deeper than 5', t.id::text, format('depth=%s', t.depth)
  FROM teams t WHERE t.depth > 5
UNION ALL
SELECT 'void ticket without refunded_cents, or live ticket with it', t.id::text, t.status
  FROM tickets t WHERE (t.status = 'void') <> (t.refunded_cents IS NOT NULL)
UNION ALL
SELECT 'refund amount <> sum of its tickets refunded_cents', r.id::text,
       format('amount=%s tickets=%s', r.amount_cents,
              (SELECT coalesce(sum(t.refunded_cents), 0) FROM tickets t WHERE t.refund_id = r.id))
  FROM refunds r
 WHERE r.amount_cents <> (SELECT coalesce(sum(t.refunded_cents), 0) FROM tickets t WHERE t.refund_id = r.id)
UNION ALL
SELECT 'refund without exactly one matching ledger entry', r.id::text,
       format('amount=%s', r.amount_cents)
  FROM refunds r
 WHERE (SELECT count(*) FROM ledger_entries l
         WHERE l.refund_id = r.id AND l.type = 'refund' AND l.amount_cents = r.amount_cents
           AND l.order_id = r.order_id) <> 1
UNION ALL
SELECT 'order status does not match its tickets', o.id::text,
       format('status=%s live=%s void=%s', o.status,
              count(*) FILTER (WHERE t.status <> 'void'), count(*) FILTER (WHERE t.status = 'void'))
  FROM orders o JOIN tickets t ON t.order_id = o.id
 GROUP BY o.id, o.status
HAVING (o.status = 'paid' AND count(*) FILTER (WHERE t.status = 'void') > 0)
    OR (o.status = 'refunded' AND count(*) FILTER (WHERE t.status <> 'void') > 0)
    OR (o.status = 'partially_refunded' AND (count(*) FILTER (WHERE t.status = 'void') = 0
                                          OR count(*) FILTER (WHERE t.status <> 'void') = 0))
    OR o.status IN ('pending', 'cancelled', 'expired')
UNION ALL
SELECT 'pending order on a cancelled event', o.id::text, o.status
  FROM orders o JOIN events e ON e.id = o.event_id
 WHERE e.status = 'cancelled' AND o.status = 'pending'
-- Addendum B, PB1: fees and tax
UNION ALL
SELECT 'order totals <> sum of its items', o.id::text,
       format('sub=%s disc=%s fees=%s tax=%s total=%s', o.subtotal_cents, o.discount_cents,
              o.fees_cents, o.tax_cents, o.total_cents)
  FROM orders o
  JOIN (SELECT order_id,
               sum(quantity::bigint * unit_price_cents) AS sub,
               sum(quantity::bigint * unit_discount_cents) AS disc,
               sum(quantity::bigint * unit_fee_cents) AS fees,
               sum(quantity::bigint * unit_tax_cents) AS tax
          FROM order_items GROUP BY order_id) i ON i.order_id = o.id
 WHERE (o.subtotal_cents, o.discount_cents, o.fees_cents, o.tax_cents)
       IS DISTINCT FROM (i.sub, i.disc, i.fees, i.tax)
UNION ALL
SELECT 'ticket prices <> its order item unit values', t.id::text,
       format('price=%s fee=%s tax=%s', t.price_cents, t.fee_cents, t.tax_cents)
  FROM tickets t
  JOIN order_items oi ON oi.order_id = t.order_id AND oi.ticket_type_id = t.ticket_type_id
 WHERE (t.price_cents, t.fee_cents, t.tax_cents)
       IS DISTINCT FROM (oi.unit_price_cents - oi.unit_discount_cents, oi.unit_fee_cents,
                         oi.unit_tax_cents)
UNION ALL
SELECT 'complimentary ticket that costs something', t.id::text,
       format('price=%s fee=%s tax=%s', t.price_cents, t.fee_cents, t.tax_cents)
  FROM tickets t
 WHERE t.order_id IS NULL AND (t.price_cents::bigint + t.fee_cents + t.tax_cents) <> 0
UNION ALL
SELECT 'refund fee/tax parts <> its tickets', r.id::text,
       format('reason=%s fee=%s tax=%s', r.reason, r.fee_cents, r.tax_cents)
  FROM refunds r
  CROSS JOIN LATERAL (
       SELECT CASE WHEN r.reason = 'event_cancelled' THEN coalesce(sum(t.fee_cents), 0) ELSE 0 END AS fee,
              coalesce(sum(t.tax_cents), 0) AS tax
         FROM tickets t WHERE t.refund_id = r.id) x
 WHERE r.fee_cents <> x.fee OR r.tax_cents <> x.tax
-- Addendum B, PB2: promo codes
UNION ALL
SELECT 'promo redemptions <> live redemption rows', p.id::text,
       format('redemptions=%s live=%s', p.redemptions,
              (SELECT count(*) FROM promo_redemptions r WHERE r.promo_code_id = p.id AND r.active))
  FROM promo_codes p
 WHERE p.redemptions <> (SELECT count(*) FROM promo_redemptions r
                          WHERE r.promo_code_id = p.id AND r.active)
UNION ALL
SELECT 'live redemption on an order that expired or was cancelled', r.order_id::text, o.status
  FROM promo_redemptions r JOIN orders o ON o.id = r.order_id
 WHERE r.active AND o.status IN ('expired', 'cancelled')
UNION ALL
SELECT 'released redemption on an order that is pending or was paid', r.order_id::text, o.status
  FROM promo_redemptions r JOIN orders o ON o.id = r.order_id
 WHERE NOT r.active AND o.status NOT IN ('expired', 'cancelled')
UNION ALL
SELECT 'order with a promo code but no redemption row', o.id::text, o.promo_code
  FROM orders o
 WHERE o.promo_code_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM promo_redemptions r WHERE r.order_id = o.id)
-- Addendum B, PB4: seat inventory and immutable order allocations.
UNION ALL
SELECT 'seat counts <> seated inventory counters', tt.id::text,
       format('quantity=%s held=%s sold=%s', tt.quantity, tt.held_count, tt.sold_count)
  FROM ticket_types tt LEFT JOIN seats s ON s.ticket_type_id = tt.id
 WHERE tt.seated
 GROUP BY tt.id
HAVING count(s.id) <> tt.quantity
    OR count(*) FILTER (WHERE s.state = 'held') <> tt.held_count
    OR count(*) FILTER (WHERE s.state = 'sold') <> tt.sold_count
    OR count(*) FILTER (WHERE s.state = 'available') <> tt.quantity - tt.held_count - tt.sold_count
UNION ALL
SELECT 'live seated ticket inconsistent with sold seat', t.id::text, t.status
  FROM tickets t JOIN ticket_types tt ON tt.id = t.ticket_type_id
  LEFT JOIN seats s ON s.id = t.seat_id
 WHERE t.status <> 'void' AND tt.seated
   AND (s.id IS NULL OR s.state <> 'sold' OR s.order_id IS DISTINCT FROM t.order_id
        OR s.ticket_type_id <> t.ticket_type_id OR s.label <> t.seat_label)
UNION ALL
SELECT 'seat state inconsistent with order allocation', s.id::text, s.state
  FROM seats s LEFT JOIN orders o ON o.id = s.order_id
 WHERE s.state <> 'available'
   AND (NOT EXISTS (SELECT 1 FROM order_seats os WHERE os.order_id = s.order_id
                     AND os.seat_id = s.id AND os.ticket_type_id = s.ticket_type_id)
        OR (s.state = 'held' AND o.status <> 'pending')
        OR (s.state = 'sold' AND NOT EXISTS
            (SELECT 1 FROM tickets t WHERE t.seat_id = s.id AND t.status <> 'void')))
UNION ALL
SELECT 'seated item quantity <> allocated seats', oi.order_id::text, oi.ticket_type_id::text
  FROM order_items oi JOIN ticket_types tt ON tt.id = oi.ticket_type_id
 WHERE tt.seated AND oi.quantity <> (SELECT count(*) FROM order_seats os
       WHERE os.order_id = oi.order_id AND os.ticket_type_id = oi.ticket_type_id)
UNION ALL
SELECT 'ticket seat type or label inconsistent', t.id::text, t.status
  FROM tickets t JOIN ticket_types tt ON tt.id = t.ticket_type_id
  LEFT JOIN seats s ON s.id = t.seat_id
 WHERE tt.seated <> (t.seat_id IS NOT NULL)
    OR (t.seat_id IS NOT NULL AND (s.ticket_type_id <> t.ticket_type_id OR s.label <> t.seat_label));
