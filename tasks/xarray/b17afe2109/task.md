- The ``in`` operator on :py:class:`DataTree` now accepts the same unix-like
  paths as indexing, so ``key in tree`` is ``True`` exactly when ``tree[key]``
  succeeds, e.g. ``"group/subgroup" in tree`` or ``"/group/var" in tree``.
  Previously only names in the current node were found (:issue:`9354`, :pull:`11701`).
- Indexing a :py:class:`DataTree` with a path that continues past a variable,
  e.g. ``tree["group/var/x"]``, now raises ``KeyError`` instead of
  ``AttributeError`` (:issue:`9354`, :pull:`11701`).
- :py:class:`DataTree` paths starting with exactly two slashes, e.g.
  ``tree["//a"]``, now refer to the root like ``"/a"`` and ``"///a"`` instead of
  raising ``ValueError`` (:pull:`11701`).
