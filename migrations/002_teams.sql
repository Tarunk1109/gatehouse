-- Gatehouse schema, version 002: Addendum A (teams).
--
-- Teams nest up to 5 levels. Staff who belong to a team only see events their
-- teams cover; leads get refunds, ledger and webhooks for the events they lead.
-- The one subtree definition and the two visibility predicates live here as SQL
-- functions, so every query uses the same rule without building SQL by
-- concatenation (see app/core/visibility.py).

-- ---------------------------------------------------------------- teams
CREATE TABLE teams (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq            bigserial NOT NULL UNIQUE,
    org_id         uuid NOT NULL REFERENCES organizations(id),
    parent_team_id uuid,
    name           text NOT NULL,
    depth          smallint NOT NULL CHECK (depth BETWEEN 1 AND 5),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, org_id),
    -- A parent is always a team of the same org.
    FOREIGN KEY (parent_team_id, org_id) REFERENCES teams (id, org_id),
    CHECK ((parent_team_id IS NULL) = (depth = 1)),
    CHECK (parent_team_id <> id)
);
CREATE INDEX teams_org_seq_idx ON teams (org_id, seq);
CREATE INDEX teams_parent_idx ON teams (parent_team_id);

CREATE TABLE team_memberships (
    team_id    uuid NOT NULL,
    org_id     uuid NOT NULL,
    user_id    uuid NOT NULL REFERENCES users(id),
    seq        bigserial NOT NULL UNIQUE,
    role       text NOT NULL CHECK (role IN ('lead', 'member')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (team_id, user_id),
    -- Deleting a team removes its memberships.
    FOREIGN KEY (team_id, org_id) REFERENCES teams (id, org_id) ON DELETE CASCADE,
    -- Only org members can be in a team; leaving the org removes all its teams.
    FOREIGN KEY (org_id, user_id) REFERENCES memberships (org_id, user_id) ON DELETE CASCADE
);
CREATE INDEX team_memberships_team_seq_idx ON team_memberships (team_id, seq);
CREATE INDEX team_memberships_org_user_idx ON team_memberships (org_id, user_id);

-- ---------------------------------------------------------------- events, webhooks
ALTER TABLE events ADD COLUMN team_id uuid;
-- Same org, and a team that still has events cannot be deleted (team_not_empty backstop).
ALTER TABLE events ADD CONSTRAINT events_team_fk
    FOREIGN KEY (team_id, org_id) REFERENCES teams (id, org_id);
CREATE INDEX events_team_idx ON events (team_id) WHERE team_id IS NOT NULL;

-- NULL: org-wide webhook (created by an owner). Otherwise the lead who owns it.
ALTER TABLE webhooks ADD COLUMN lead_user_id uuid REFERENCES users(id);

-- ---------------------------------------------------------------- visibility
-- The subtree of a set of teams: the teams themselves plus all descendants.
-- The depth guard is a safety net only; the tree is kept acyclic and at most
-- 5 deep by the application under the org lock and by the CHECKs above.
CREATE FUNCTION team_subtree(p_roots uuid[]) RETURNS SETOF uuid
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE sub(id, n) AS (
        SELECT t.id, 1 FROM teams t WHERE t.id = ANY(p_roots)
        UNION
        SELECT t.id, s.n + 1 FROM teams t JOIN sub s ON t.parent_team_id = s.id WHERE s.n < 5
    )
    SELECT DISTINCT id FROM sub
$$;

-- A caller covers an event if they see every event (p_all), the event has no
-- team, or its team is in the subtree of a team they belong to (p_teams).
CREATE FUNCTION event_covered(p_team uuid, p_all boolean, p_teams uuid[]) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
    SELECT p_all OR p_team IS NULL OR p_team = ANY(p_teams)
$$;

-- A caller leads an event if they lead everything (p_all: owners) or its team
-- is in the subtree of a team they lead (p_teams). Nobody leads a no-team event.
CREATE FUNCTION event_led(p_team uuid, p_all boolean, p_teams uuid[]) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
    SELECT p_all OR coalesce(p_team = ANY(p_teams), false)
$$;
