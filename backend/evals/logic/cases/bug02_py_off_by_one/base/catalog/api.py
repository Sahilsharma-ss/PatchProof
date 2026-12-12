from catalog.listing import all_products

def list_products(store):
    return {"items": all_products(store)}
