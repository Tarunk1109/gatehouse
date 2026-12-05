from app.core.validation import Email, StrictModel, text


class RegisterBody(StrictModel):
    email: Email
    password: text(10, 1024)
    name: text(1, 200, strip=True)


class LoginBody(StrictModel):
    # Not format-checked: a malformed email simply fails to log in (401).
    email: text(1, 1000)
    password: text(1, 1024)
