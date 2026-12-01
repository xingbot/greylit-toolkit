"""Write / read the identity tables next to a corpus."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .resolve import IdentityResult


def write_identities(result: IdentityResult, out_dir: str | Path) -> dict[str, Path]:
    """``authorships.csv``, ``persons.csv``, ``person_candidates.csv``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = {
        "authorships": out / "authorships.csv",
        "persons": out / "persons.csv",
        "person_candidates": out / "person_candidates.csv",
    }
    result.authorships.to_csv(written["authorships"], index=False)
    result.persons.to_csv(written["persons"], index=False)
    result.candidates.to_csv(written["person_candidates"], index=False)
    return written


def read_persons(corpus_dir: str | Path) -> pd.DataFrame | None:
    """The persons table from a previous run, if any (to keep person IDs)."""
    p = Path(corpus_dir) / "persons.csv"
    if not p.exists():
        return None
    return pd.read_csv(p, dtype=str, keep_default_na=False).replace("", None)
