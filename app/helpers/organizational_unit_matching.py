import difflib
import re
import unicodedata

# Known administrative renamings where ProConnect/AgentConnect may still
# send the old acronym for an organization now listed under a new one.
# Keys/values must already be in normalized (lowercase, accent-stripped) form.
ORGANIZATIONAL_UNIT_LABEL_ALIASES = {
    "driea": "drieat",
}


def normalize_organizational_unit_label(label):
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


def _find_contact_for_already_resolved_colleague(organizational_unit):
    """If another controller with the exact same raw AgentConnect claim is
    already resolved (whether by auto-matching or manual selection), reuse
    their contact."""
    from app.models.controller_user import ControllerUser

    resolved_colleague = ControllerUser.query.filter(
        ControllerUser.organizational_unit == organizational_unit,
        ControllerUser.organizational_unit_contact_id.isnot(None),
    ).first()
    return (
        resolved_colleague.organizational_unit_contact
        if resolved_colleague
        else None
    )


def find_matching_organizational_unit_contact(organizational_unit):
    from app.models.organizational_unit_contact import (
        OrganizationalUnitContact,
    )

    if not organizational_unit:
        return None

    colleague_contact = _find_contact_for_already_resolved_colleague(
        organizational_unit
    )
    if colleague_contact is not None:
        return colleague_contact

    normalized_target = normalize_organizational_unit_label(
        organizational_unit
    )
    target_variants = _expand_with_known_aliases(normalized_target)
    matches = [
        contact
        for contact in OrganizationalUnitContact.query.all()
        if any(
            normalize_organizational_unit_label(contact.organizational_unit)
            in variant
            for variant in target_variants
        )
    ]

    # A shorter match can be a substring of a longer match (e.g. "RHONE/DDETS"
    # inside "BOUCHES-DU-RHONE/DDETS") without being a true ambiguity: keep
    # only matches not themselves contained in another match.
    maximal_matches = [
        contact
        for contact in matches
        if not any(
            contact is not other
            and normalize_organizational_unit_label(
                contact.organizational_unit
            )
            in normalize_organizational_unit_label(other.organizational_unit)
            for other in matches
        )
    ]
    return maximal_matches[0] if len(maximal_matches) == 1 else None


def get_unclaimed_organizational_unit_contacts():
    from app.models.controller_user import ControllerUser
    from app.models.organizational_unit_contact import (
        OrganizationalUnitContact,
    )

    claimed_contact_ids = ControllerUser.query.filter(
        ControllerUser.organizational_unit_contact_id.isnot(None)
    ).with_entities(ControllerUser.organizational_unit_contact_id)
    return OrganizationalUnitContact.query.filter(
        ~OrganizationalUnitContact.id.in_(claimed_contact_ids)
    ).all()


def rank_organizational_unit_contact_candidates(
    organizational_unit_claim, candidates
):
    normalized_claim = normalize_organizational_unit_label(
        organizational_unit_claim
    )
    scored = [
        (
            contact,
            difflib.SequenceMatcher(
                None,
                normalized_claim,
                normalize_organizational_unit_label(
                    contact.organizational_unit
                ),
            ).ratio(),
        )
        for contact in candidates
    ]
    return sorted(scored, key=lambda pair: pair[1], reverse=True)
