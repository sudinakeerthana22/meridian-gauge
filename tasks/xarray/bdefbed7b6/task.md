# isin returns all False when passed a set

## What to change
`DataArray.isin` and `Dataset.isin` return `False` everywhere when the values to test against are
given as a set (for example `{1, 2}`, a `frozenset`, or `dict.keys()`). A set should give the same
answer as the equivalent list.

## Where
`xarray/core/common.py`, `DataWithCoords.isin`

## Details
Lists, numpy arrays and DataArrays must keep working as now, including with dask.
