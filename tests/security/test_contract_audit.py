"""Regressions for harness/contract-audit.md (the mismatch and the R1, R2, R4 readings
the human chose). Each test pins one rule; the app was fixed, not the test.
"""
import csv
import io

from conftest import (
    DEFAULT_PASSWORD, assert_error, auth, check_in, create_order, fetch_ticket, get_order,
    lines, login, owner_with_org, paid_order, post_refund, post_transfer, refund_tickets,
    register_user, sale_event, unique_email,
)


# --- 1. Transfer response hides the new code from the previous holder (DECISIONS 108)

def test_transfer_response_has_no_code(client):
    _, owner, org = owner_with_org(client)
    event, (tt,) = sale_event(client, owner, org['id'], [{'price_cents': 0, 'quantity': 5}])
    _, b_tok = register_user(client)
    recipient, r_tok = register_user(client)
    (ticket,) = create_order(client, b_tok, event['id'], lines((tt, 1)))['tickets']

    r = post_transfer(client, b_tok, ticket['id'], recipient['email'])
    assert r.status_code == 200, r.text
    moved = r.json()['ticket']
    assert 'code' not in moved
    assert moved['holder_email'] == recipient['email'] and moved['transfer_count'] == 1

    new_code = fetch_ticket(client, r_tok, ticket['id'])['code']
    assert new_code != ticket['code'] and new_code not in r.text
    # The previous holder (the buyer) can't see it on the order either.
    assert new_code not in get_order(client, b_tok, ticket['order_id']).text
    assert check_in(client, owner, org['id'], event['id'], new_code).status_code == 200


# --- 2. Login: 429 only when MORE than 10 failures are recorded (DECISIONS P-2)

def test_login_after_exactly_ten_failures(client):
    email = unique_email('rl-literal')
    register_user(client, email=email)
    for i in range(10):
        assert_error(login(client, email, f'wrong-password-{i:03d}'), 401, 'unauthenticated')
    assert login(client, email, DEFAULT_PASSWORD).status_code == 200
    assert_error(login(client, email, 'wrong-password-010'), 401, 'unauthenticated')
    assert_error(login(client, email, DEFAULT_PASSWORD), 429, 'rate_limited')
    assert_error(login(client, email, 'wrong-password-011'), 429, 'rate_limited')


# --- 3. Refunds: ticket checks run on refunded orders (DECISIONS 73)

def test_refund_of_refunded_ticket_is_already_refunded(client):
    _, owner, org = owner_with_org(client)
    oid = org['id']
    event, (tt,) = sale_event(client, owner, oid, [{'price_cents': 1000, 'quantity': 10}])
    _, b_tok = register_user(client)

    single = paid_order(client, b_tok, event['id'], lines((tt, 1)))
    sid = single['order']['id']
    assert refund_tickets(client, owner, oid, sid, single['tickets'])['order']['status'] == 'refunded'
    assert_error(post_refund(client, owner, oid, sid, single['tickets']), 409, 'already_refunded')

    # A ticket of another order is still 400 first, even on a refunded order.
    other = paid_order(client, b_tok, event['id'], lines((tt, 1)))
    assert_error(post_refund(client, owner, oid, sid, other['tickets']), 400, 'validation_error')

    # Partially refunded: a checked-in ticket is ticket_checked_in, a void one already_refunded.
    pair = paid_order(client, b_tok, event['id'], lines((tt, 2)))
    pid, (t1, t2) = pair['order']['id'], pair['tickets']
    assert refund_tickets(client, owner, oid, pid, [t1])['order']['status'] == 'partially_refunded'
    assert check_in(client, owner, oid, event['id'], t2['code']).status_code == 200
    assert_error(post_refund(client, owner, oid, pid, [t2]), 409, 'ticket_checked_in')
    assert_error(post_refund(client, owner, oid, pid, [t1]), 409, 'already_refunded')


# --- 4. CSV export: plain header, formula cells still neutralized (DECISIONS 128)

def test_csv_header_unquoted_and_formula_prefix_kept(client):
    _, owner, org = owner_with_org(client)
    oid = org['id']
    event, (tt,) = sale_event(client, owner, oid, [{'name': 'GA', 'price_cents': 0, 'quantity': 10}])
    upload = 'email,name,ticket_type\r\na@example.com,=HYPERLINK("x"),GA\r\nb@example.com,"Smith, Jo",GA\r\n'
    r = client.post(f"/api/orgs/{oid}/events/{event['id']}/attendees/import", headers=auth(owner),
                    files={'file': ('a.csv', upload.encode(), 'text/csv')})
    assert r.status_code == 200 and r.json()['imported'] == 2, r.text

    r = client.get(f"/api/orgs/{oid}/events/{event['id']}/attendees.csv", headers=auth(owner))
    assert r.status_code == 200
    assert r.text.split('\r\n', 1)[0] == 'ticket_id,email,name,ticket_type,seat,status,checked_in_at'
    rows = list(csv.DictReader(io.StringIO(r.text, newline='')))
    assert {row['name'] for row in rows} == {'\'=HYPERLINK("x")', 'Smith, Jo'}
    assert all(not v.startswith(('=', '+', '-', '@', '\t', '\r')) for row in rows for v in row.values())
