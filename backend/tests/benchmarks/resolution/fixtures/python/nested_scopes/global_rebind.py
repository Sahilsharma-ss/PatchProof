def handler():
    return 1


def other():
    return 2


def install():
    global handler
    handler = other


def run():
    return handler()  #=> handler | unresolvable rebound | tags=needs_E2
