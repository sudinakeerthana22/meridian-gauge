# Weighted variance is wrong for complex data

## What to change
`DataArray.weighted(...).var()`, `.std()` and `.sum_of_squares()` give wrong results for
complex-valued data. For `[1+1j, 3+3j]` with weights `[1, 3]`, the weighted variance should be the
real number 1.5 (the weighted mean of the squared distance from the weighted mean), and the
standard deviation its square root. Instead the results are complex and do not match.

The results for complex input should be real (float), as they are for real input.

## Where
`xarray/computation/weighted.py`

## Details
Real-valued data must keep giving the same results as now.
