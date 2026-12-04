- :py:meth:`DataArray.str.replace` now respects ``case=False`` when ``regex=False``;
  the option was silently ignored. :py:meth:`DataArray.str.contains` with
  ``case=False, regex=False`` no longer raises ``AttributeError`` on object-dtype
  or ``StringDType`` arrays (:pull:`11747`).
