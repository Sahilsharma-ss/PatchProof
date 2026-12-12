class Repo:
    def __init__(self, backend):
        self.backend = backend

    def save(self, item):
        self.backend.write(item.key, item.to_json())
        return True
