"""C7: two imports compete for the same final unit; no partial tickets."""
from conftest import (auth, owner_with_org, sale_event, run_parallel, new_client,
                      assert_page)


def test_import_capacity_race(client):
    _, token, org = owner_with_org(client)
    event, (tt,) = sale_event(client, token, org['id'], [{'name': 'Only', 'quantity': 1}])
    path = f'/api/orgs/{org["id"]}/events/{event["id"]}/attendees'
    def send(n):
        with new_client() as c:
            return c.post(path + '/import', headers=auth(token),
                          files={'file': ('x.csv', f'email,name,ticket_type\nu{n}@example.com,User,Only\n'.encode(), 'text/csv')})
    responses = run_parallel(send, [(i,) for i in range(8)])
    assert sorted(r.status_code for r in responses) == [200] + [409] * 7
    assert len(assert_page(client.get(path, headers=auth(token)))['items']) == 1
    detail = client.get(f'/api/events/{event["id"]}').json()
    assert detail['ticket_types'][0]['remaining'] == 0
