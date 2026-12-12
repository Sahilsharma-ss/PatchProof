from geo.distance import distance

def nearby(origin, places, km):
    return [p for p in places if distance(origin, p) <= km]
