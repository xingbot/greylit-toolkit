"""Dimensions Analytics API: client, config-driven pulls, and the
``dimensions_api`` corpus adapter. See ``greylit.dimensions.client``."""

from .client import DimensionsClient, DimensionsError, find_key
from .pull import check_researchers, run_pulls, where_doi_in, where_researchers_in
from .records import depad_date, from_dimensions_api, record_to_document

__all__ = [
    "DimensionsClient",
    "DimensionsError",
    "check_researchers",
    "depad_date",
    "find_key",
    "from_dimensions_api",
    "record_to_document",
    "run_pulls",
    "where_doi_in",
    "where_researchers_in",
]
