"""File I/O helpers supporting CSV and Stata (.dta) formats.

Format is auto-detected from file extensions:
  .dta  → Stata
  anything else → CSV (the default)
"""

from io import BytesIO
from pathlib import Path
from typing import Optional, Union

import pandas as pd

STATA_EXTENSIONS = {".dta"}


def _is_stata(path: Union[str, Path]) -> bool:
    return Path(path).suffix.lower() in STATA_EXTENSIONS


def read_input(path: Union[str, Path], data: Optional[bytes] = None) -> pd.DataFrame:
    """Read a TAXSIM-format input file (CSV or Stata). ``data``, when given,
    is the content of ``path``, already read; the path still says which
    format and compression it is in."""
    source = path if data is None else BytesIO(data)
    if _is_stata(path):
        return pd.read_stata(source)
    if data is None:
        df = pd.read_csv(source)
    else:
        # pandas infers compression from a path's extension, not for a buffer.
        from pandas.io.common import infer_compression

        df = pd.read_csv(source, compression=infer_compression(path, "infer"))
    df.columns = [c.strip() for c in df.columns]
    return df


def write_output(
    df: pd.DataFrame,
    path: Union[str, Path],
    index: bool = False,
) -> None:
    """Write a DataFrame to CSV or Stata based on file extension."""
    if _is_stata(path):
        df.to_stata(path, write_index=index)
    else:
        df.to_csv(path, index=index)
