from typing import Annotated

from pydantic import StringConstraints

from app.core.validation import StrictModel, text

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{3,40}$")]
ROLES = frozenset({"owner", "staff"})


class OrgCreateBody(StrictModel):
    name: text(1, 200, strip=True)
    slug: Slug


class MemberAddBody(StrictModel):
    # Shape only here: an unknown email is 404 before the role value is checked (400).
    email: text(1, 1000)
    role: text(0, 50)


class MemberPatchBody(StrictModel):
    role: text(0, 50)
