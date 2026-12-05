from app import serializers
from app.auth import service
from app.auth.schemas import LoginBody, RegisterBody
from app.core.errors import ApiError
from app.core.http import Route, created, no_content, ok
from app.core.security import hash_password
from app.core.validation import normalize_email


def register(ctx):
    body = ctx.json(RegisterBody)
    password_hash = hash_password(body.password)  # before any DB connection is opened
    user = service.create_user(ctx.db, body.email, body.name, password_hash)
    token = service.create_session(ctx.db, user["id"])
    return created({"user": serializers.user(user), "token": token})


def login(ctx):
    body = ctx.json(LoginBody)
    result = service.login(ctx.db, normalize_email(body.email), body.password)
    if isinstance(result, ApiError):
        return result  # commit the recorded failure, then 401
    user, token = result
    return ok({"user": serializers.user(user), "token": token})


def logout(ctx):
    ctx.user()
    service.logout(ctx.db, ctx.token_hash)
    return no_content()


def me(ctx):
    return ok({"user": serializers.user(ctx.user())})


ROUTES = [
    Route("POST", "/auth/register", register),
    Route("POST", "/auth/login", login),
    Route("POST", "/auth/logout", logout),
    Route("GET", "/me", me),
]
