"""Event-scoped attendees and atomic complimentary-ticket CSV imports."""
import csv
import io
import secrets
from collections import Counter
from pydantic import ValidationError
from starlette.responses import Response
from app import serializers as ser
from app.core import visibility
from app.core.db import all_rows, execute, one
from app.core.errors import validation, too_large, conflict
from app.core.http import Route, ok, SECURITY_HEADERS
from app.core.validation import StrictModel, Email, text
from app.inventory import service as inventory
from app.orders import service as orders

MAX_IMPORT_BYTES = 1048576
# A single over-long field must fail only its own row, never the whole file.
csv.field_size_limit(MAX_IMPORT_BYTES)

class CsvRow(StrictModel):
    email: Email
    name: text(1,200,strip=True)
    ticket_type: text(1,200,strip=True)

def event(ctx):
    ctx.user()
    _, a = visibility.load_access(ctx)
    e = visibility.load_event(ctx,a)
    a.require('attendees')
    return e

def listing(ctx):
    e = event(ctx)
    p = ctx.page()
    q = ctx.query.get('q','')
    if len(q)>10000 or '\x00' in q or any(0xd800<=ord(c)<=0xdfff for c in q):
        raise validation()
    # strpos treats every character literally (including LIKE wildcards).
    rows = all_rows(ctx.db, f"SELECT {orders.TICKET_COLUMNS} FROM tickets WHERE event_id=:ev AND seq>:after AND (strpos(lower(holder_email),lower(:q))>0 OR strpos(lower(coalesce(holder_name,'')),lower(:q))>0) ORDER BY seq LIMIT :lim", ev=e['id'], after=p.after, lim=p.fetch, q=q)
    return ok(p.result(rows,ser.ticket))

def importing(ctx):
    e = event(ctx)
    data = ctx.file()
    if len(data)>MAX_IMPORT_BYTES:
        raise too_large()
    try:
        source = io.StringIO(data.decode('utf-8-sig'), newline='')
        reader = csv.DictReader(source, strict=True)
        if not reader.fieldnames or not {'email','name','ticket_type'}<=set(reader.fieldnames):
            raise validation()
        raw = []
        for row in reader:
            raw.append(row)
            if len(raw)>1000:
                raise too_large()
    except (UnicodeError,csv.Error):
        raise validation() from None
    # Event mutex precedes all ticket type locks.
    locked = one(ctx.db, 'SELECT status FROM events WHERE id=:id AND org_id=:org FOR NO KEY UPDATE', id=e['id'], org=e['org_id'])
    if locked['status']=='cancelled':
        raise conflict('event_cancelled')
    types = all_rows(ctx.db, 'SELECT id,name,seated FROM ticket_types WHERE event_id=:ev ORDER BY seq', ev=e['id'])
    names = {}
    for t in types:
        names.setdefault(t['name'],t)
    valid, errors = [], []
    for i,row in enumerate(raw,1):
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError()
            r = CsvRow.model_validate({k:row.get(k) for k in ('email','name','ticket_type')})
            if r.ticket_type not in names:
                raise ValueError()
            tt = names[r.ticket_type]
            if tt['seated']:
                errors.append({'row':i,'reason':'Ticket type is seated'})
                continue
            valid.append((r,str(tt['id'])))
        except (ValidationError,ValueError):
            errors.append({'row':i,'reason':'Invalid attendee row'})
    counts = dict(Counter(t for _,t in valid))
    tts = inventory.lock_ticket_types(ctx.db, counts)
    inventory.reserve(ctx.db,tts,counts,paid=True)
    for r,t in valid:
        execute(ctx.db, "INSERT INTO tickets (org_id,event_id,ticket_type_id,holder_email,holder_name,code,price_cents,fee_cents,tax_cents,seat_id,seat_label) VALUES (:org,:ev,:tt,:email,:name,:code,0,0,0,NULL,NULL)", org=e['org_id'], ev=e['id'], tt=t, email=r.email, name=r.name, code=secrets.token_urlsafe(24))
    return ok(ser.import_result(len(valid),errors))

def exporting(ctx):
    e = event(ctx)
    rows = all_rows(ctx.db, f"SELECT {orders.prefixed(orders.TICKET_COLUMNS, 't')},tt.name AS ticket_type_name FROM tickets t JOIN ticket_types tt ON tt.id=t.ticket_type_id WHERE t.event_id=:ev ORDER BY t.seq", ev=e['id'])
    out = io.StringIO(newline='')
    # Minimal quoting: the header is plain; `safe` still neutralizes formula cells.
    w = csv.writer(out,quoting=csv.QUOTE_MINIMAL)
    w.writerow(['ticket_id','email','name','ticket_type','seat','status','checked_in_at'])
    for row in rows:
        w.writerow([safe(c) for c in ser.attendee_csv(row)])
    return Response(out.getvalue().encode(),media_type='text/csv',headers=SECURITY_HEADERS)

def safe(value):
    value = str(value or '')
    return "'"+value if value.startswith(('=','+','-','@','\t','\r')) else value

BASE='/orgs/{org_id}/events/{event_id}'
ROUTES=[Route('GET',BASE+'/attendees',listing),Route('POST',BASE+'/attendees/import',importing,max_body=1048576+65536,multipart=True),Route('GET',BASE+'/attendees.csv',exporting)]
