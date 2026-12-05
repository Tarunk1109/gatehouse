"""P4/Addendum B merge contracts, derived from B and PB's four merge items."""
import csv
import io
import json
import time

from conftest import (
    FUTURE_EVENT, assert_error, assert_page, assert_ticket_shape, auth, check_in,
    create_event, create_order, create_team, create_ticket_type, ledger_all,
    lines, owner_with_org, paid_order, public_remaining, publish, reconcile_rows,
    refund_tickets, register_user, remove_team_member, staff_in_teams,
    transfer_ticket, walk_pages,
)
from contract.test_p4_webhooks import add_hook, attempts, receiver, wait_until
from seat_helpers import seat_line, seat_map, seated_type, venue


CSV_COLUMNS = ['ticket_id', 'email', 'name', 'ticket_type', 'seat', 'status', 'checked_in_at']


def event_path(org_id, event_id):
    return f'/api/orgs/{org_id}/events/{event_id}'


def import_rows(client, token, org_id, event_id, rows):
    out = io.StringIO(newline='')
    writer = csv.writer(out)
    writer.writerow(['email', 'name', 'ticket_type'])
    writer.writerows(rows)
    return client.post(event_path(org_id, event_id) + '/attendees/import', headers=auth(token),
                       files={'file': ('guests.csv', out.getvalue().encode(), 'text/csv')})


def attendee_rows(client, token, org_id, event_id, **params):
    return assert_page(client.get(event_path(org_id, event_id) + '/attendees',
                                  headers=auth(token), params=params))['items']


def test_transfer_webhook_subscription_payload_seat(client, receiver):
    base, records = receiver
    owner, oid, eid, tt = venue(client, ['Bal-3'])
    buyer, buyer_token = register_user(client)
    recipient, _ = register_user(client)
    hook = add_hook(client, owner, oid, base + '/transfer', ['ticket.transferred'])
    assert hook['webhook']['events'] == ['ticket.transferred']
    original = paid_order(client, buyer_token, eid, [seat_line(tt, 'BAL-3')])['tickets'][0]
    moved = transfer_ticket(client, buyer_token, original['id'], recipient['email'])
    wait_until(lambda: len(attempts(client, owner, oid, hook['webhook']['id'])) == 1)
    assert len(records) == 1
    payload = json.loads(records[0]['body'])
    assert payload['type'] == 'ticket.transferred'
    assert payload['data'] == {
        'ticket': {k: v for k, v in moved.items() if k != 'code'},
        'from_email': buyer['email'], 'to_email': recipient['email'],
    }
    assert payload['data']['ticket']['seat'] == 'Bal-3'
    for value in (original['code'], moved['code'], hook['secret']):
        assert value.encode() not in records[0]['body']
    assert 'code' not in payload['data']['ticket']
    assert attempts(client, owner, oid, hook['webhook']['id'])[0]['status_code'] == 204


def test_webhook_subscribes_to_all_six_event_types(client, receiver):
    base, _ = receiver
    _, owner, org = owner_with_org(client)
    all_types = ['order.paid', 'order.refunded', 'ticket.checked_in',
                 'waitlist.promoted', 'event.cancelled', 'ticket.transferred']
    hook = add_hook(client, owner, org['id'], base + '/all-types', all_types)
    assert len(hook['webhook']['events']) == 6
    assert set(hook['webhook']['events']) == set(all_types)


def test_transfer_webhooks_follow_lead_scope(client, receiver):
    base, records = receiver
    _, owner, org = owner_with_org(client)
    oid = org['id']
    left, right = create_team(client, owner, oid), create_team(client, owner, oid)
    lead_user, lead = staff_in_teams(client, owner, oid, (left, 'lead'))
    _, other = staff_in_teams(client, owner, oid, (right, 'lead'))
    hooks = {
        'owner': add_hook(client, owner, oid, base + '/owner', ['ticket.transferred']),
        'left': add_hook(client, lead, oid, base + '/left', ['ticket.transferred']),
        'right': add_hook(client, other, oid, base + '/right', ['ticket.transferred']),
    }
    buyer, buyer_token = register_user(client)
    recipient, _ = register_user(client)
    moved_by_event = {}
    for team in (left, right, None):
        event = create_event(client, owner, oid, **FUTURE_EVENT,
                             team_id=team['id'] if team else None)
        tt = seated_type(client, owner, oid, event['id'], ['A1'], price_cents=0)
        publish(client, owner, oid, event['id'])
        ticket = create_order(client, buyer_token, event['id'], [seat_line(tt, 'A1')])['tickets'][0]
        moved_by_event[event['id']] = transfer_ticket(client, buyer_token, ticket['id'], recipient['email'])
    wait_until(lambda: len(attempts(client, owner, oid, hooks['owner']['webhook']['id'])) == 3)
    wait_until(lambda: len(records) >= 5)
    time.sleep(.3)
    by_path = {path: [json.loads(r['body']) for r in records if r['path'] == '/' + path]
               for path in hooks}
    assert {path: len(payloads) for path, payloads in by_path.items()} == {'owner': 3, 'left': 1, 'right': 1}
    event_ids = list(moved_by_event)
    assert by_path['left'][0]['data']['ticket']['event_id'] == event_ids[0]
    assert by_path['right'][0]['data']['ticket']['event_id'] == event_ids[1]
    assert all(p['type'] == 'ticket.transferred' and p['data']['from_email'] == buyer['email']
               and p['data']['to_email'] == recipient['email'] and 'code' not in p['data']['ticket']
               for payloads in by_path.values() for p in payloads)
    # Removing the lead membership stops this existing webhook receiving transfers.
    assert remove_team_member(client, owner, oid, left['id'], lead_user['id']).status_code == 204
    event = create_event(client, owner, oid, **FUTURE_EVENT, team_id=left['id'])
    tt = seated_type(client, owner, oid, event['id'], ['A1'], price_cents=0)
    publish(client, owner, oid, event['id'])
    ticket = create_order(client, buyer_token, event['id'], [seat_line(tt, 'A1')])['tickets'][0]
    transfer_ticket(client, buyer_token, ticket['id'], recipient['email'])
    wait_until(lambda: len(attempts(client, owner, oid, hooks['owner']['webhook']['id'])) == 4)
    time.sleep(.3)
    assert len(records) == 6
    assert len([r for r in records if r['path'] == '/left']) == 1


def test_csv_rejects_seated_rows_and_imports_zero_cost_comp_tickets(client):
    owner, oid, eid, seated = venue(client, ['A1', 'A2'])
    ga = create_ticket_type(client, owner, oid, eid, name='General', quantity=3,
                            price_cents=1000, fee_cents=250)
    r = client.patch(event_path(oid, eid), headers=auth(owner), json={'tax_rate_bps': 1300})
    assert r.status_code == 200, r.text
    rows = [('reserved@example.com', 'Reserved Guest', seated['name']),
            ('first@example.com', 'First Comp', ga['name']),
            ('reserved2@example.com', 'Another Reserved Guest', seated['name']),
            ('second@example.com', 'Second Comp', ga['name'])]
    r = import_rows(client, owner, oid, eid, rows)
    assert r.status_code == 200, r.text
    result = r.json()
    assert result['imported'] == 2
    assert [e['row'] for e in result['errors']] == [1, 3]
    assert all(set(e) == {'row', 'reason'} and isinstance(e['reason'], str) and e['reason']
               for e in result['errors'])
    tickets = attendee_rows(client, owner, oid, eid)
    assert [t['holder_email'] for t in tickets] == ['first@example.com', 'second@example.com']
    for ticket in tickets:
        assert_ticket_shape(ticket)
        assert ticket['order_id'] is None and ticket['seat'] is None
        assert ticket['ticket_type_id'] == ga['id']
        assert [ticket[k] for k in ('price_cents', 'price_paid_cents', 'fee_cents', 'tax_cents')] == [0, 0, 0, 0]
    assert public_remaining(client, eid) == {seated['id']: 2, ga['id']: 1}
    assert all(s['status'] == 'available' for s in seat_map(client, eid, seated['id']))
    entries, summary = ledger_all(client, owner, oid)
    assert entries == []
    assert all(v == 0 for v in summary.values())
    assert reconcile_rows() == []


def test_seated_only_csv_rows_are_errors_even_when_sold_out(client):
    owner, oid, eid, seated = venue(client, ['A1'], price_cents=0)
    _, buyer = register_user(client)
    create_order(client, buyer, eid, [seat_line(seated, 'A1')])
    r = import_rows(client, owner, oid, eid, [('guest@example.com', 'Guest', seated['name'])])
    assert r.status_code == 200, r.text
    assert r.json()['imported'] == 0
    assert [error['row'] for error in r.json()['errors']] == [1]
    assert r.json()['errors'][0]['reason']
    tickets = attendee_rows(client, owner, oid, eid)
    assert len(tickets) == 1 and tickets[0]['seat'] == 'A1' and tickets[0]['order_id'] is not None
    assert public_remaining(client, eid)[seated['id']] == 0
    assert reconcile_rows() == []


def test_import_capacity_atomic_with_seated_row_errors(client):
    owner, oid, eid, seated = venue(client, ['A1'])
    ga = create_ticket_type(client, owner, oid, eid, name='Small', quantity=1,
                            fee_cents=500)
    r = import_rows(client, owner, oid, eid,
                    [('seat@example.com', 'Seated', seated['name']),
                     ('one@example.com', 'One', ga['name']), ('two@example.com', 'Two', ga['name'])])
    assert_error(r, 409, 'sold_out')
    assert attendee_rows(client, owner, oid, eid) == []
    assert public_remaining(client, eid) == {seated['id']: 1, ga['id']: 1}
    assert reconcile_rows() == []


def test_attendee_list_seats_and_current_holder(client):
    owner, oid, eid, seated = venue(client, ['A1', 'Bal-3'])
    ga = create_ticket_type(client, owner, oid, eid, name='General', quantity=2)
    buyer, buyer_token = register_user(client)
    recipient, _ = register_user(client, name='Current Holder')
    paid = paid_order(client, buyer_token, eid, [seat_line(seated, 'A1', 'BAL-3'), *lines((ga, 1))])
    original = next(t for t in paid['tickets'] if t['seat'] == 'A1')
    moved = transfer_ticket(client, buyer_token, original['id'], recipient['email'])
    all_tickets = attendee_rows(client, owner, oid, eid)
    assert len(all_tickets) == 3
    for ticket in all_tickets:
        assert_ticket_shape(ticket)
    by_id = {ticket['id']: ticket for ticket in all_tickets}
    assert by_id[moved['id']] == moved
    assert {t['seat'] for t in all_tickets} == {'A1', 'Bal-3', None}
    assert attendee_rows(client, owner, oid, eid, q=recipient['email'].upper()) == [moved]
    # A transfer clears holder_name (DECISIONS 108, 144), so the account name never matches.
    assert moved['holder_name'] is None
    assert attendee_rows(client, owner, oid, eid, q='CURRENT HOLDER') == []
    previous = attendee_rows(client, owner, oid, eid, q=buyer['email'])
    assert {t['id'] for t in previous} == {t['id'] for t in paid['tickets'] if t['id'] != moved['id']}
    pages = walk_pages(client, event_path(oid, eid) + '/attendees', headers=auth(owner), limit=1)
    assert [t['id'] for page in pages for t in page['items']] == [t['id'] for t in all_tickets]


def test_csv_export_seat_column_current_holder_and_all_statuses(client):
    owner, oid, eid, seated = venue(client, ['A1', 'Bal-3', 'C9'])
    ga = create_ticket_type(client, owner, oid, eid, name='General', quantity=1)
    buyer, buyer_token = register_user(client)
    recipient, _ = register_user(client, name='Current Holder')
    paid = paid_order(client, buyer_token, eid, [seat_line(seated, 'C9', 'A1', 'BAL-3'), *lines((ga, 1))])
    by_seat = {t['seat']: t for t in paid['tickets']}
    moved = transfer_ticket(client, buyer_token, by_seat['A1']['id'], recipient['email'])
    assert check_in(client, owner, oid, eid, by_seat['Bal-3']['code']).status_code == 200
    refund_tickets(client, owner, oid, paid['order']['id'], [by_seat['C9']])
    r = client.get(event_path(oid, eid) + '/attendees.csv', headers=auth(owner))
    assert r.status_code == 200, r.text
    assert r.headers['content-type'].startswith('text/csv')
    reader = csv.DictReader(io.StringIO(r.text, newline=''))
    assert reader.fieldnames == CSV_COLUMNS
    rows = list(reader)
    assert len(rows) == 4 and all(set(row) == set(CSV_COLUMNS) for row in rows)
    exported = {row['ticket_id']: row for row in rows}
    assert exported[moved['id']]['email'] == recipient['email']
    assert exported[moved['id']]['name'] == ''  # holder_name is null after a transfer (DECISIONS 108, 144)
    assert exported[moved['id']]['seat'] == 'A1'
    assert exported[moved['id']]['status'] == 'valid'
    assert exported[by_seat['Bal-3']['id']]['seat'] == 'Bal-3'
    assert exported[by_seat['Bal-3']['id']]['status'] == 'checked_in'
    assert exported[by_seat['Bal-3']['id']]['checked_in_at']
    assert exported[by_seat['C9']['id']]['seat'] == 'C9'
    assert exported[by_seat['C9']['id']]['status'] == 'void'
    assert exported[by_seat[None]['id']]['seat'] == ''
    assert exported[by_seat[None]['id']]['ticket_type'] == ga['name']
    for ticket in [*paid['tickets'], moved]:
        assert ticket['code'] not in r.text
    assert reconcile_rows() == []
