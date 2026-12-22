"""backfill_controller_user_organizational_unit_contact_id

Revision ID: ceeda4939621
Revises: acdb2bdb233c
Create Date: 2026-12-07 10:05:00.000000

"""

import re
import unicodedata

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "ceeda4939621"
down_revision = "acdb2bdb233c"
branch_labels = None
depends_on = None

# Known administrative renamings where ProConnect/AgentConnect may still
# send the old acronym for an organization now listed under a new one.
# Keys/values must already be in normalized (lowercase, accent-stripped) form.
ORGANIZATIONAL_UNIT_LABEL_ALIASES = {
    "driea": "drieat",
}

controller_user_table = sa.table(
    "controller_user",
    sa.column("id", sa.Integer),
    sa.column("organizational_unit", sa.String),
    sa.column("organizational_unit_contact_id", sa.Integer),
)

organizational_unit_contact_table = sa.table(
    "organizational_unit_contact",
    sa.column("id", sa.Integer),
    sa.column("organizational_unit", sa.String),
)


def _normalize(label):
    if not label:
        return ""
    ascii_label = (
        unicodedata.normalize("NFKD", label)
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    return ascii_label.lower()


def _expand_with_known_aliases(normalized_target):
    variants = {normalized_target}
    for old, new in ORGANIZATIONAL_UNIT_LABEL_ALIASES.items():
        aliased = re.sub(rf"\b{old}\b", new, normalized_target)
        if aliased != normalized_target:
            variants.add(aliased)
    return variants


def _find_unique_matching_contact_id(organizational_unit, contacts):
    normalized_target = _normalize(organizational_unit)
    target_variants = _expand_with_known_aliases(normalized_target)
    matches = [
        (contact_id, normalized_label)
        for contact_id, normalized_label in contacts
        if any(normalized_label in variant for variant in target_variants)
    ]

    # A shorter match can be a substring of a longer match (e.g. "RHONE/DDETS"
    # inside "BOUCHES-DU-RHONE/DDETS") without being a true ambiguity: keep
    # only matches not themselves contained in another match.
    maximal_matches = [
        contact_id
        for contact_id, normalized_label in matches
        if not any(
            normalized_label != other_label and normalized_label in other_label
            for _, other_label in matches
        )
    ]
    return maximal_matches[0] if len(maximal_matches) == 1 else None


def upgrade():
    connection = op.get_bind()

    contacts = [
        (contact_id, _normalize(organizational_unit))
        for contact_id, organizational_unit in connection.execute(
            sa.select(
                [
                    organizational_unit_contact_table.c.id,
                    organizational_unit_contact_table.c.organizational_unit,
                ]
            )
        )
    ]

    controllers = connection.execute(
        sa.select(
            [
                controller_user_table.c.id,
                controller_user_table.c.organizational_unit,
            ]
        ).where(
            controller_user_table.c.organizational_unit_contact_id.is_(None)
        )
    )

    for controller_id, organizational_unit in controllers:
        contact_id = _find_unique_matching_contact_id(
            organizational_unit, contacts
        )
        if contact_id is None:
            continue
        connection.execute(
            controller_user_table.update()
            .where(controller_user_table.c.id == controller_id)
            .values(organizational_unit_contact_id=contact_id)
        )


def downgrade():
    connection = op.get_bind()
    connection.execute(
        controller_user_table.update().values(
            organizational_unit_contact_id=None
        )
    )
