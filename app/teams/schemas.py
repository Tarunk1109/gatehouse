"""Team bodies. PATCH fields default to None without validation, so an omitted
field stays None while an explicit `null` for `name` fails strict validation.
`parent_team_id` accepts null (make the team a root). Ids in a body are plain
strings here: a malformed or unknown id is looked up and becomes 404."""
from app.core.validation import StrictModel, text

TeamName = text(1, 200, strip=True)
BodyId = text(0, 200)


class TeamCreateBody(StrictModel):
    name: TeamName
    parent_team_id: BodyId | None = None


class TeamPatchBody(StrictModel):
    name: TeamName = None
    parent_team_id: BodyId | None = None


class TeamMemberAddBody(StrictModel):
    user_id: BodyId
    role: text(0, 200)


TEAM_ROLES = frozenset({"lead", "member"})
