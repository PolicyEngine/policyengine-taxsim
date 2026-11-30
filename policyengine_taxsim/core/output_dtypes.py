"""Normalize numeric columns in PolicyEngine and stitched runner tables.

Widening PolicyEngine's float32 results before rounding gives the float64
nearest the half-even cent of the stored float32 value. Existing float64
amounts follow NumPy's rounding for values that can be scaled safely.
Interface formatting and type conversions are separate from the runner dtypes.
"""

import numpy as np
import pandas as pd

IDENTIFIER_COLUMNS = ("taxsimid", "year", "state")
RATE_COLUMNS = ("frate", "srate", "ficar")

_INT64_LIMIT = 2.0**63


def round_float64(values, decimals: int = 2) -> np.ndarray:
    """Widen and round amounts or rates, preserving nonfinite and huge values."""
    values = np.asarray(values, dtype=np.float64)
    with np.errstate(over="ignore"):
        rounded = np.round(values, decimals)
    # NumPy scales before rounding. Keep the input if scaling overflowed,
    # and pass through existing NaNs and infinities.
    return np.where(np.isfinite(rounded), rounded, values)


def identifiers_as_integers(df: pd.DataFrame) -> pd.DataFrame:
    """Convert floating identifier columns to int64 in place when lossless."""
    for column in IDENTIFIER_COLUMNS:
        if column not in df.columns:
            continue
        series = df[column]
        dtype = series.dtype
        if not pd.api.types.is_float_dtype(dtype):
            continue
        # Nullable and sparse floats expose their underlying NumPy dtype.
        numpy_dtype = getattr(dtype, "numpy_dtype", getattr(dtype, "subtype", dtype))
        values = series.to_numpy(dtype=numpy_dtype, na_value=np.nan)
        if not np.isfinite(values).all():
            continue
        # float16 cannot reach either bound. For wider types, both bounds
        # are exact in the source dtype, including extended precision.
        if np.finfo(values.dtype).maxexp > 63:
            limit = values.dtype.type(_INT64_LIMIT)
            if ((values < -limit) | (values >= limit)).any():
                continue
        if (values != np.trunc(values)).any():
            continue
        df[column] = values.astype(np.int64)
    return df
