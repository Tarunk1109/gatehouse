"""Database-backed covers; content type comes exclusively from magic bytes."""
from starlette.responses import Response
from app import serializers as ser
from app.core import visibility
from app.core.db import one,execute
from app.core.errors import ApiError,too_large,conflict,not_found
from app.core.http import Route,ok,SECURITY_HEADERS

def upload(ctx):
    ctx.user()
    _,a=visibility.load_access(ctx)
    e=visibility.load_event(ctx,a)
    a.require('covers.upload')
    data=ctx.file()
    if len(data)>5242880:
        raise too_large()
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        mime='image/png'
    elif data.startswith(b'\xff\xd8\xff'):
        mime='image/jpeg'
    else:
        raise ApiError(400,'unsupported_media_type')
    locked=one(ctx.db,'SELECT status FROM events WHERE id=:id AND org_id=:org FOR NO KEY UPDATE',id=e['id'],org=e['org_id'])
    if locked['status']=='cancelled':
        raise conflict('event_cancelled')
    execute(ctx.db,'INSERT INTO event_covers (event_id,content_type,data) VALUES (:id,:mime,:data) ON CONFLICT (event_id) DO UPDATE SET content_type=EXCLUDED.content_type,data=EXCLUDED.data',id=e['id'],mime=mime,data=data)
    return ok(ser.cover_result(e['id']))

def serve(ctx):
    row=one(ctx.db,"SELECT c.content_type,c.data FROM event_covers c JOIN events e ON e.id=c.event_id WHERE e.id=:id AND e.status='published'",id=ctx.path_id('event_id'))
    if row is None:
        raise not_found()
    return Response(bytes(row['data']),media_type=row['content_type'],headers=SECURITY_HEADERS)

ROUTES=[Route('PUT','/orgs/{org_id}/events/{event_id}/cover',upload,max_body=5242880+65536,multipart=True),Route('GET','/events/{event_id}/cover',serve)]
