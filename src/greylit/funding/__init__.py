"""Funding-network linkage: grants -> recipient organizations -> affiliated
people, with dates and amounts, and a pre-registrable funded-network roster.
See ``greylit.funding.linkage`` for what a link does and does not claim."""

from .grants import FUNDERS, combine_grants, funder_key, funder_name, load_grants
from .linkage import (
    FundingResult,
    affiliations_from_authorships,
    affiliations_from_people_sheet,
    build_funding_network,
    write_funding,
)
from .orgs import OrgMatcher, is_institution_wide, org_key

__all__ = [
    "FUNDERS",
    "FundingResult",
    "OrgMatcher",
    "affiliations_from_authorships",
    "affiliations_from_people_sheet",
    "build_funding_network",
    "combine_grants",
    "funder_key",
    "funder_name",
    "is_institution_wide",
    "load_grants",
    "org_key",
    "write_funding",
]
