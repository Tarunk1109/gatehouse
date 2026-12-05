"""P4 C4-C12: black-box tests derived from SPEC and PLAN sections 4.9/5."""
import csv
import io
import pytest
from conftest import (auth, assert_error, assert_page, owner_with_org, sale_event,
                      create_event, create_ticket_type, publish, new_member,
                      create_team, staff_in_teams, walk_pages)


@pytest.fixture
def edge(client):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'quantity': 20}])
    return token, org['id'], event['id'], tt


def path(edge):
    return f'/api/orgs/{edge[1]}/events/{edge[2]}'


def upload(client, edge, rows):
    out = io.StringIO(newline='')
    writer = csv.writer(out)
    writer.writerow(['email', 'name', 'ticket_type'])
    writer.writerows(rows)
    return client.post(path(edge) + '/attendees/import', headers=auth(edge[0]),
                       files={'file': ('attendees.csv', out.getvalue().encode(), 'text/csv')})


def attendees(client, edge, **params):
    return assert_page(client.get(path(edge) + '/attendees', headers=auth(edge[0]), params=params))


def test_import_valid_and_attendee_search(client, edge):
    names = ['Alice%Test', 'Alice_Test', 'ALICE plain']
    r = upload(client, edge, [(f'a{i}@example.com', n, edge[3]['name']) for i, n in enumerate(names)])
    assert r.status_code == 200, r.text
    assert r.json() == {'imported': 3, 'errors': []}
    all_tickets = attendees(client, edge)['items']
    assert len(all_tickets) == 3
    assert all(t['order_id'] is None and t['price_cents'] == 0 for t in all_tickets)
    assert len(attendees(client, edge, q='aLiCe')['items']) == 3
    assert [t['holder_name'] for t in attendees(client, edge, q='%')['items']] == names[:1]
    assert [t['holder_name'] for t in attendees(client, edge, q='_')['items']] == names[1:2]
    assert len(attendees(client, edge, q='A0@EXAMPLE')['items']) == 1
    pages = walk_pages(client, path(edge) + '/attendees', headers=auth(edge[0]), limit=1)
    assert [t['id'] for p in pages for t in p['items']] == [t['id'] for t in all_tickets]
    detail = client.get(path(edge), headers=auth(edge[0])).json()
    assert detail['ticket_types'][0]['remaining'] == 17
    assert_error(client.get(path(edge) + '/attendees?limit=0', headers=auth(edge[0])), 400, 'validation_error')


def test_import_row_errors(client, edge):
    r = upload(client, edge, [('ok@example.com', 'Good', edge[3]['name']),
                              ('bad-email', 'Bad', edge[3]['name']),
                              ('x@example.com', '', edge[3]['name']),
                              ('x@example.com', 'Unknown', 'No such ticket type')])
    assert r.status_code == 200, r.text
    assert r.json()['imported'] == 1
    assert [e['row'] for e in r.json()['errors']] == [2, 3, 4]
    assert all(isinstance(e['reason'], str) and e['reason'] for e in r.json()['errors'])
    assert len(attendees(client, edge)['items']) == 1
    r = client.post(path(edge) + '/attendees/import', headers=auth(edge[0]),
                    files={'file': ('x.csv', b'email,name\na@example.com,Name\n', 'text/csv')})
    assert_error(r, 400, 'validation_error')


def test_import_sold_out_atomic(client, edge):
    other = create_ticket_type(client, edge[0], edge[1], edge[2], name='Small', quantity=1)
    r = upload(client, edge, [('a@example.com', 'A', edge[3]['name']),
                              ('b@example.com', 'B', other['name']),
                              ('c@example.com', 'C', other['name'])])
    assert_error(r, 409, 'sold_out')
    assert attendees(client, edge)['items'] == []
    detail = client.get(path(edge), headers=auth(edge[0])).json()
    assert [t['remaining'] for t in detail['ticket_types']] == [20, 1]


@pytest.mark.parametrize('data', [b'email,name,ticket_type\n' + b'x' * 1048576,
                                  b'email,name,ticket_type\n' + b'a@b.com,A,X\n' * 1001])
def test_import_limits(client, edge, data):
    r = client.post(path(edge) + '/attendees/import', headers=auth(edge[0]),
                    files={'file': ('x.csv', data, 'text/csv')})
    assert_error(r, 413, 'payload_too_large')
    assert attendees(client, edge)['items'] == []


def test_export_safe(client, edge):
    names = ['=1+1', '+SUM(1)', '-1+1', '@SUM(1)', '\t=1+1', '\r=1+1', 'Ordinary, "Name"']
    assert upload(client, edge, [(f'u{i}@example.com', n, edge[3]['name']) for i, n in enumerate(names)]).status_code == 200
    r = client.get(path(edge) + '/attendees.csv', headers=auth(edge[0]))
    assert r.status_code == 200
    assert r.headers['content-type'].startswith('text/csv')
    rows = list(csv.reader(io.StringIO(r.text, newline='')))
    assert rows[0] == ['ticket_id', 'email', 'name', 'ticket_type', 'seat', 'status', 'checked_in_at']
    assert len(rows) == 8
    for row in rows[1:]:
        assert len(row) == 7
        assert all(not v.startswith(('=', '+', '-', '@', '\t', '\r')) for v in row)
    assert r.text.startswith('"ticket_id","email","name","ticket_type","seat","status","checked_in_at"')
    codes = [t['code'] for t in attendees(client, edge)['items']]
    assert all(code not in r.text for code in codes)


PNG = b'\x89PNG\r\n\x1a\n' + b'example png bytes'
JPEG = b'\xff\xd8\xff\xe0' + b'example jpeg bytes'


def test_cover_sniff_serve_replace(client, edge):
    assert client.get(f'/api/events/{edge[2]}/cover').status_code == 404
    for content, ctype in [(PNG, 'image/png'), (JPEG, 'image/jpeg')]:
        r = client.put(path(edge) + '/cover', headers=auth(edge[0]),
                       files={'file': ('misleading.html', content, 'text/html')})
        assert r.status_code == 200, r.text
        assert r.json() == {'cover_url': f'/api/events/{edge[2]}/cover'}
        got = client.get(r.json()['cover_url'])
        assert got.status_code == 200 and got.content == content
        assert got.headers['content-type'] == ctype
        assert got.headers['x-content-type-options'].lower() == 'nosniff'
        assert client.get(path(edge), headers=auth(edge[0])).json()['event']['cover_url'] == r.json()['cover_url']
    for data in (b'<svg>bad</svg>', b'GIF89a', b''):
        assert_error(client.put(path(edge) + '/cover', headers=auth(edge[0]),
                               files={'file': ('image.png', data, 'image/png')}), 400, 'unsupported_media_type')
    assert client.get(f'/api/events/{edge[2]}/cover').content == JPEG


def test_cover_limit_and_draft_private(client, edge):
    assert_error(client.put(path(edge) + '/cover', headers=auth(edge[0]),
                           files={'file': ('x.png', PNG + b'x' * 5242880, 'image/png')}), 413, 'payload_too_large')
    draft = create_event(client, edge[0], edge[1])
    r = client.put(f'/api/orgs/{edge[1]}/events/{draft["id"]}/cover', headers=auth(edge[0]),
                   files={'file': ('x.png', PNG, 'image/png')})
    assert r.status_code == 200, r.text
    assert_error(client.get(r.json()['cover_url']), 404, 'not_found')


def test_edge_visibility_and_priority(client, edge):
    team = create_team(client, edge[0], edge[1])
    other = create_team(client, edge[0], edge[1])
    _, restricted = staff_in_teams(client, edge[0], edge[1], (other, 'member'))
    hidden = create_event(client, edge[0], edge[1], team_id=team['id'])
    base = f'/api/orgs/{edge[1]}/events/{hidden["id"]}'
    for method, suffix in [('GET', '/attendees'), ('POST', '/attendees/import'), ('GET', '/attendees.csv'), ('PUT', '/cover')]:
        assert_error(client.request(method, base + suffix, content=b'bad'), 401, 'unauthenticated')
        assert_error(client.request(method, base + suffix, headers=auth(restricted), content=b'bad'), 404, 'not_found')


def test_export_all_statuses_and_cancelled_uploads(client, edge):
    assert upload(client, edge, [('a@example.com', 'A', edge[3]['name']),
                                  ('b@example.com', 'B', edge[3]['name'])]).status_code == 200
    tickets = attendees(client, edge)['items']
    r = client.post(path(edge) + '/check-in', headers=auth(edge[0]), json={'code': tickets[0]['code']})
    assert r.status_code == 200, r.text
    response = client.get(path(edge) + '/attendees.csv', headers=auth(edge[0]))
    assert response.status_code == 200, response.text
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [r['status'] for r in rows] == ['checked_in', 'valid']
    assert rows[0]['checked_in_at'] and rows[1]['checked_in_at'] == ''
    assert client.post(path(edge) + '/cancel', headers=auth(edge[0])).status_code == 200
    response = client.get(path(edge) + '/attendees.csv', headers=auth(edge[0]))
    assert response.status_code == 200, response.text
    assert [r['status'] for r in csv.DictReader(io.StringIO(response.text))] == ['void', 'void']
    assert_error(upload(client, edge, [('c@example.com', 'C', edge[3]['name'])]), 409, 'event_cancelled')
    assert_error(client.put(path(edge) + '/cover', headers=auth(edge[0]),
                           files={'file': ('x.png', PNG, 'image/png')}), 409, 'event_cancelled')
