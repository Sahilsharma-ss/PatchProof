def all_products(store):
    return list(store.products)


def page_of(items, page, size):
    """Items of a 0-based page."""
    start = page * size
    return items[start + 1:start + size]
