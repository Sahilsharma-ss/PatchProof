from geo.distance import distance

def nearby(origin, places, km):
    return [p for p in places if distance(origin[0], origin[1], p[0], p[1]) <= km]
