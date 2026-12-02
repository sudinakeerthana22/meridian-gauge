# Stacking fails when a dimension's name is falsy

## What to change
Stacking dimensions into a MultiIndex fails with a `KeyError` when one of the stacked dimensions
is named `""`, `False` or `0`. These are valid (if unusual) hashable names and should work like
any other name: the MultiIndex levels should keep the original dimension names, and the level
coordinates should be created under those names.

## Where
`xarray/core/indexes.py`, `PandasMultiIndex`

## Details
Levels that really have no name must still get the default `<dim>_level_<i>` name.
