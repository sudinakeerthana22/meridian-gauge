- Fix :py:meth:`Dataset.sortby` and :py:meth:`DataArray.sortby` placing NaN values
  at the beginning instead of the end when using ``ascending=False`` (:issue:`7358`).
