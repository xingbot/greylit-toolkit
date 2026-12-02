"""Author identity resolution: from name strings to durable person IDs
(ORCID, OpenAlex, Scopus, Dimensions), on top of a ``greylit.corpus``
document table. See ``greylit.identity.resolve`` for the rules."""

from .io import read_persons, write_identities
from .openalex import OpenAlexClient
from .resolve import (
    ID_NAMESPACES,
    IdentityResult,
    build_authorships,
    name_key,
    resolve_identities,
    resolve_persons,
)

__all__ = [
    "ID_NAMESPACES",
    "IdentityResult",
    "OpenAlexClient",
    "build_authorships",
    "name_key",
    "read_persons",
    "resolve_identities",
    "resolve_persons",
    "write_identities",
]
