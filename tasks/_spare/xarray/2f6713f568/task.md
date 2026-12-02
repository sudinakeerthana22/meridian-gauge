- Fixed dask-backed bottleneck rolling reductions declaring a dtype that could
  differ from the dtype returned by the matching numpy-backed bottleneck path,
  notably ``object`` instead of ``float64`` for boolean inputs.
