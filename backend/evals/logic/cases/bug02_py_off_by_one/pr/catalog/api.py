from catalog.listing import all_products, page_of

def list_products(store, page=0, size=20):
    return {"items": page_of(all_products(store), page, size), "page": page}
